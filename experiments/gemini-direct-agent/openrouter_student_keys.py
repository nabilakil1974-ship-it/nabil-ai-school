"""Per-student OpenRouter keys + one-time activation codes.

The admin picks a package (PLUS / PRO / PREMIUM) and types the amount the student may spend; the platform creates a new
OpenRouter key with that spending limit (no reset), a new unique activation code, binds them in the database and shows
the code to copy. The student types the code once on their phone; that phone then uses that key only, sees how much is
left (100% → 0%) and can use only the services of their package. The original Ali pilot (its route and its table) is
kept exactly as it was.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import os
import re
import secrets
import time
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import httpx
from cryptography.fernet import Fernet
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import Column, DateTime, Float, Integer, MetaData, String, Table, Text, insert, select, update

import auth_routes

router = APIRouter()
log = logging.getLogger(__name__)
_lock = asyncio.Lock()
_meta = MetaData()
_PPTX_ARTIFACTS: Dict[str, tuple[bytes, float]] = {}
_PPTX_IMAGE_ASSETS: Dict[str, tuple[list[tuple[bytes, str]], float]] = {}
_PPTX_ARTIFACT_TOKENS: Dict[str, str] = {}
_PPTX_ARTIFACT_TTL_SECONDS = 1800
_PPTX_MAX_ARTIFACT_BYTES = 40 * 1024 * 1024
_PPTX_PUBLIC_URL = os.getenv("NABIL_PPTX_PUBLIC_URL", "https://nabil-powerpoint-studio-lite.onrender.com").rstrip("/")
PPTX_IMAGE_MODEL = "google/gemini-nano-banana-3"
PPTX_IMAGE_COUNT = 2


def _pptx_cleanup_memory() -> None:
    now = time.monotonic()
    for job_id, (_, expires_at) in list(_PPTX_ARTIFACTS.items()):
        if expires_at <= now:
            _PPTX_ARTIFACTS.pop(job_id, None)
            _PPTX_IMAGE_ASSETS.pop(job_id, None)
            _PPTX_ARTIFACT_TOKENS.pop(job_id, None)
    for job_id, (_, expires_at) in list(_PPTX_IMAGE_ASSETS.items()):
        if expires_at <= now:
            _PPTX_IMAGE_ASSETS.pop(job_id, None)
            _PPTX_ARTIFACT_TOKENS.pop(job_id, None)

def _pptx_expire_memory_artifact(job_id: str, expires_at: float) -> None:
    artifact = _PPTX_ARTIFACTS.get(job_id)
    assets = _PPTX_IMAGE_ASSETS.get(job_id)
    removed = False
    if artifact and artifact[1] <= expires_at:
        _PPTX_ARTIFACTS.pop(job_id, None)
        removed = True
    if assets and assets[1] <= expires_at:
        _PPTX_IMAGE_ASSETS.pop(job_id, None)
        removed = True
    if removed or (job_id not in _PPTX_ARTIFACTS and job_id not in _PPTX_IMAGE_ASSETS):
        _PPTX_ARTIFACT_TOKENS.pop(job_id, None)

# ---------------- the Ali pilot: unchanged ----------------
_keys = Table(
    "openrouter_student_keys", _meta,
    Column("name", String(80), primary_key=True),
    Column("key_hash", String(128), nullable=False, unique=True),
    Column("encrypted_key", String(2048), nullable=False),
    Column("spend_limit_usd", Float, nullable=False),
    Column("limit_reset", String(16), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

# ---------------- new: one row per (key, code) ----------------
_codes = Table(
    "nabil_access_codes", _meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("request_id", String(64), nullable=False, unique=True),     # one click = one key, even if sent twice
    Column("package", String(16), nullable=False),                     # PLUS / PRO / PREMIUM: which services open
    Column("limit_usd", Float, nullable=False),                        # what the student may spend (OpenRouter limit)
    Column("code_hash", String(64), nullable=False, unique=True),
    Column("code_encrypted", String(512), nullable=False),
    Column("key_name", String(80), nullable=True, unique=True),
    Column("key_hash", String(128), nullable=True, unique=True),
    Column("key_encrypted", String(2048), nullable=True),
    Column("status", String(16), nullable=False),                      # creating / new / active / exhausted / revoked / failed
    Column("session_hash", String(64), nullable=True, unique=True),    # the one phone that activated it
    Column("spent_usd", Float, nullable=True),
    Column("checked_at", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("activated_at", DateTime(timezone=True), nullable=True),
    Column("student_name", String(120), nullable=True),                # who it was sent to: to find a forgotten code
)

# One code may be typed on several phones (Ustaz Nabil, 15/12): every phone of that code spends from the SAME balance.
_sessions = Table(
    "nabil_code_sessions", _meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("code_id", Integer, nullable=False, index=True),
    Column("session_hash", String(64), nullable=False, unique=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

# Minimal durable job/billing metadata only. PPTX and image bytes stay in process RAM; no file/blob/library is persisted.
_pptx_jobs = Table(
    "nabil_powerpoint_jobs", _meta,
    Column("id", String(64), primary_key=True), Column("code_id", Integer, nullable=False, index=True),
    Column("op_id", String(120), nullable=False, unique=True), Column("status", String(20), nullable=False),
    Column("progress", Integer, nullable=False, default=0), Column("message", String(240), nullable=False),
    Column("slides", Integer, nullable=True), Column("media", Integer, nullable=True),
    Column("actual_cost_usd", Float, nullable=True), Column("actual_image_cost_usd", Float, nullable=True),
    Column("generated_images", Integer, nullable=False, default=0),
    Column("charged_usd", Float, nullable=True), Column("balance_left_usd", Float, nullable=True),
    Column("balance_percent_left", Float, nullable=True), Column("error", Text, nullable=True),
    Column("title", String(180), nullable=True), Column("subject", String(100), nullable=True),
    Column("grade", String(80), nullable=True), Column("language", String(40), nullable=True),
    Column("model", String(120), nullable=True),
    Column("download_attempts", Integer, nullable=False, default=0),
    Column("created_at", DateTime(timezone=True), nullable=False), Column("updated_at", DateTime(timezone=True), nullable=False),
)

# Which services each package opens (checked on the server for every request).
PACKAGES: Dict[str, Dict[str, Any]] = {
    "PLUS": {"price": 10, "label": "NABIL PLUS", "services": ["lessons"]},
    "PRO": {"price": 20, "label": "NABIL PRO", "services": ["lessons", "ask", "voice"]},
    "PREMIUM": {"price": 30, "label": "NABIL PREMIUM", "services": ["lessons", "ask", "voice", "exams", "images", "live", "prep"]},
    # a teacher's wallet: lesson preparation, exams and grading, the school timetable, plus everything a student has
    "TEACHER": {"price": 0, "label": "NABIL TEACHER", "services": ["lessons", "ask", "voice", "exams", "images", "live", "prep", "timetable"]},
}
STATIONS = [80, 50, 30, 10, 0]                                         # % left at which the student is told
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"                           # no 0/O, 1/I/L
BASE = "https://openrouter.ai/api/v1"
ASK_MODEL = os.getenv("NABIL_STUDENT_MODEL", "google/gemini-3.5-flash-lite")
BUSY = "نبيل مشغول هلّق — جرّب بعد 10 دقايق."
SPENT_UP = "خلص رصيد اشتراكك. اطلب كود جديد من الأستاذ نبيل: 70114995."


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _cipher() -> Fernet:
    value = os.getenv("NABIL_SECRET_ENCRYPTION_KEY", "").strip()
    if not value:
        raise HTTPException(status_code=503, detail="يلزم إعداد NABIL_SECRET_ENCRYPTION_KEY قبل إنشاء المفتاح.")
    try:
        return Fernet(value.encode("ascii"))
    except Exception:
        raise HTTPException(status_code=503, detail="مفتاح التشفير غير صالح.")


def _engine():
    engine = auth_routes.store().engine
    _meta.create_all(engine, tables=[_keys, _codes, _sessions, _pptx_jobs])
    _add_missing_columns(engine)                  # adds the new table only; Ali's table untouched
    return engine


def _add_missing_columns(engine) -> None:
    """The live table was made before «student_name»: add it in place (no data touched, nothing deleted)."""
    if getattr(engine, "_nabil_schema_columns", False):
        return
    from sqlalchemy import inspect, text
    with engine.begin() as conn:
        code_cols = {c["name"] for c in inspect(engine).get_columns("nabil_access_codes")}
        job_cols = {c["name"] for c in inspect(engine).get_columns("nabil_powerpoint_jobs")}
        if "student_name" not in code_cols:
            conn.execute(text("ALTER TABLE nabil_access_codes ADD COLUMN student_name VARCHAR(120)"))
        additions = {
            "actual_cost_usd": "FLOAT", "actual_image_cost_usd": "FLOAT",
            "generated_images": "INTEGER NOT NULL DEFAULT 0",
            "title": "VARCHAR(180)", "subject": "VARCHAR(100)",
            "grade": "VARCHAR(80)", "language": "VARCHAR(40)", "model": "VARCHAR(120)",
            "download_attempts": "INTEGER NOT NULL DEFAULT 0",
        }
        for name, sql_type in additions.items():
            if name not in job_cols:
                conn.execute(text(f"ALTER TABLE nabil_powerpoint_jobs ADD COLUMN {name} {sql_type}"))
    engine._nabil_schema_columns = True


def _next_number(conn) -> int:
    """The next free key number: one more than the highest so far, old names (nabil-pro-00002) counted too, so no number repeats."""
    import re as _re
    nums = [int(m.group(1)) for (n,) in conn.execute(select(_codes.c.key_name).where(_codes.c.key_name.isnot(None)))
            for m in [_re.fullmatch(r"nabil-(?:[a-z]+-)?0*(\d+)", n or "")] if m]
    return max(nums, default=0) + 1


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _norm(code: str) -> str:
    c = "".join(ch for ch in str(code or "").upper() if ch.isalnum())
    return c[3:] if c.startswith("NBL") else c


def _new_code() -> str:
    body = "".join(secrets.choice(ALPHABET) for _ in range(8))
    return f"NBL-{body[:4]}-{body[4:]}"


def _management_key() -> str:
    k = os.getenv("OPENROUTER_MANAGEMENT_KEY", "").strip()
    if not k:
        raise HTTPException(status_code=503, detail="OPENROUTER_MANAGEMENT_KEY غير مضبوط.")
    return k


async def _openrouter(method: str, path: str, key: str, payload: Optional[dict] = None) -> httpx.Response:
    """The only place that talks to OpenRouter (tests replace it)."""
    async with httpx.AsyncClient(timeout=60) as client:
        return await client.request(method, BASE + path, headers={"Authorization": f"Bearer {key}"}, json=payload)


# ---------------- the Ali pilot route: same behaviour as before ----------------
@router.post("/api/admin/openrouter/keys/ali")
async def create_ali_key(request: Request):
    auth_routes.require_admin(request)
    management_key = _management_key()
    cipher = _cipher()
    engine = _engine()
    async with _lock:
        with engine.connect() as conn:
            existing = conn.execute(select(_keys.c.name).where(_keys.c.name == "Ali")).first()
        if existing:
            raise HTTPException(status_code=409, detail="مفتاح Ali موجود مسبقاً. لن ننشئ مفتاحاً ثانياً.")
        payload = {"name": "Ali", "limit": 1, "limit_reset": None, "include_byok_in_limit": False}
        try:
            response = await _openrouter("POST", "/keys", management_key, payload)
        except httpx.HTTPError:
            raise HTTPException(status_code=502, detail="تعذّر الاتصال بـ OpenRouter؛ تحقّق من الحالة قبل إعادة المحاولة.")
        if response.status_code not in (200, 201):
            raise HTTPException(status_code=502, detail=f"رفض OpenRouter إنشاء المفتاح (HTTP {response.status_code}).")
        try:
            body = response.json()
            data = body["data"]
            plaintext = body["key"]
            key_hash = data["hash"]
            if data.get("name") != "Ali" or float(data.get("limit")) != 1.0 or data.get("limit_reset") is not None:
                raise ValueError("returned settings differ")
            encrypted = cipher.encrypt(plaintext.encode("utf-8")).decode("ascii")
        except Exception:
            raise HTTPException(status_code=502, detail="استجابة OpenRouter غير مكتملة أو إعدادات المفتاح غير مطابقة؛ راجع لوحة OpenRouter.")
        try:
            with engine.begin() as conn:
                conn.execute(insert(_keys).values(name="Ali", key_hash=key_hash, encrypted_key=encrypted,
                                                  spend_limit_usd=1.0, limit_reset=None, created_at=_now()))
        except Exception:
            raise HTTPException(status_code=500, detail="أُنشئ المفتاح لدى OpenRouter لكن تعذّر حفظ سجلّه بأمان. راجع لوحة OpenRouter ولا تنشئ نسخة ثانية.")
    return {"name": "Ali", "key": plaintext, "limit": 1, "limit_reset": None, "created": True}


# ---------------- admin: create a key + code, list, revoke, unbind ----------------
class CreateRequest(BaseModel):
    package: str = Field(pattern="^(PLUS|PRO|PREMIUM|TEACHER)$")
    amount: float = Field(gt=0, le=500)                                # the student's spending limit, typed by the admin
    request_id: str = Field(min_length=8, max_length=64)
    student_name: str = Field(default="", max_length=120)


def _devices(code_id: int) -> int:
    with _engine().connect() as conn:
        return len(conn.execute(select(_sessions.c.id).where(_sessions.c.code_id == code_id)).fetchall())


def _row_view(r, cipher: Fernet) -> Dict[str, Any]:
    import wallet                                                      # one ledger: OpenRouter + the platform's charges
    t = wallet.totals(r) if r.spent_usd is not None else {"percent_left": None, "spent_usd": None}
    n = _devices(r.id) + (1 if r.session_hash else 0)
    return {"id": r.id, "package": r.package, "amount": r.limit_usd, "code": cipher.decrypt(r.code_encrypted.encode()).decode(),
            "status": r.status, "bound": n > 0, "devices": n, "student_name": r.student_name or "", "key_name": r.key_name or "", "spent_usd": t["spent_usd"], "percent_left": t["percent_left"],
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "activated_at": r.activated_at.isoformat() if r.activated_at else None}


async def _disable_orphan(management_key: str, name: str) -> None:
    """A key OpenRouter may have made but we could not save is switched off, so no money can run through it."""
    try:
        r = await _openrouter("GET", "/keys", management_key)
        for k in (r.json().get("data") or []) if r.status_code == 200 else []:
            if k.get("name") == name and k.get("hash"):
                await _openrouter("PATCH", f"/keys/{k['hash']}", management_key, {"disabled": True})
    except Exception:
        pass


@router.post("/api/admin/openrouter/codes")
async def create_code(payload: CreateRequest, request: Request):
    """One click → a new OpenRouter key with the typed limit + a new code bound to it. Same request_id twice → the same row."""
    auth_routes.require_admin(request)
    management_key = _management_key()
    cipher = _cipher()
    engine = _engine()
    amount = round(payload.amount, 2)
    with engine.connect() as conn:
        old = conn.execute(select(_codes).where(_codes.c.request_id == payload.request_id)).first()
    if old:
        if old.status in ("new", "active"):
            return _row_view(old, cipher)
        raise HTTPException(status_code=409, detail="هالطلب انبعت قبل وما كمل. اكبس «إنشاء» من جديد.")
    rid = None
    for _ in range(5):                                                 # a repeated code is refused by the unique column
        code = _new_code()
        try:
            with engine.begin() as conn:
                rid = conn.execute(insert(_codes).values(
                    request_id=payload.request_id, package=payload.package, limit_usd=amount, student_name=payload.student_name.strip()[:120] or None,
                    code_hash=_sha(_norm(code)), code_encrypted=cipher.encrypt(code.encode()).decode("ascii"),
                    status="creating", created_at=_now())).inserted_primary_key[0]
            break
        except Exception:
            with engine.connect() as conn:
                if conn.execute(select(_codes.c.id).where(_codes.c.request_id == payload.request_id)).first():
                    raise HTTPException(status_code=409, detail="هالطلب عم يتنفّذ هلّق.")
    if rid is None:
        raise HTTPException(status_code=500, detail="ما قدرت ولّد كود فريد. جرّب كمان مرة.")
    async with _lock:                                                  # keys are numbered 1, 2, 3… (easy to find on OpenRouter)
        with engine.begin() as conn:
            name = f"nabil-{_next_number(conn)}"
            conn.execute(update(_codes).where(_codes.c.id == rid).values(key_name=name))

    def fail(msg: str, code_: int = 502):
        with engine.begin() as conn:
            conn.execute(update(_codes).where(_codes.c.id == rid).values(status="failed", key_name=None))   # its number is reused
        return HTTPException(status_code=code_, detail=msg)

    try:
        resp = await _openrouter("POST", "/keys", management_key,
                                 {"name": name, "limit": amount, "limit_reset": None, "include_byok_in_limit": False})
    except httpx.HTTPError:
        await _disable_orphan(management_key, name)                    # it may have been made: never leave a live key without its code
        raise fail("انقطع الاتصال بـOpenRouter. ما انعمل كود. جرّب بعد شوي.")
    if resp.status_code == 429:
        raise fail("OpenRouter مشغول — جرّب بعد 10 دقايق. ما انعمل شي.", 429)
    if resp.status_code not in (200, 201):
        raise fail(f"رفض OpenRouter إنشاء المفتاح (HTTP {resp.status_code}). ما انعمل كود.")
    try:
        body = resp.json()
        data, plaintext = body["data"], body["key"]
        if data.get("name") != name or abs(float(data.get("limit")) - amount) > 1e-6 or data.get("limit_reset") is not None:
            raise ValueError("settings differ")
    except Exception:
        await _disable_orphan(management_key, name)
        raise fail("جواب OpenRouter مش مطابق. وقّفت المفتاح احتياطاً وما انعمل كود.")
    with engine.begin() as conn:
        conn.execute(update(_codes).where(_codes.c.id == rid).values(
            key_hash=data["hash"], key_encrypted=cipher.encrypt(plaintext.encode()).decode("ascii"), status="new", spent_usd=0.0))
        row = conn.execute(select(_codes).where(_codes.c.id == rid)).first()
    return _row_view(row, cipher)


@router.get("/api/admin/openrouter/codes")
async def list_codes(request: Request):
    auth_routes.require_admin(request)
    cipher = _cipher()
    with _engine().connect() as conn:
        rows = conn.execute(select(_codes).order_by(_codes.c.id.desc())).fetchall()
    return {"codes": [_row_view(r, cipher) for r in rows if r.status not in ("creating", "failed")], "packages": PACKAGES}


@router.post("/api/admin/openrouter/codes/{cid}/revoke")
async def revoke_code(cid: int, request: Request):
    auth_routes.require_admin(request)
    engine = _engine()
    with engine.connect() as conn:
        r = conn.execute(select(_codes).where(_codes.c.id == cid)).first()
    if not r:
        raise HTTPException(status_code=404, detail="ما في هالكود.")
    if r.key_hash:
        resp = await _openrouter("PATCH", f"/keys/{r.key_hash}", _management_key(), {"disabled": True})
        if resp.status_code not in (200, 201):
            raise HTTPException(status_code=502, detail="ما قدرت وقّف المفتاح عند OpenRouter. جرّب كمان مرة.")
    with engine.begin() as conn:
        conn.execute(update(_codes).where(_codes.c.id == cid).values(status="revoked", session_hash=None))
        conn.execute(_sessions.delete().where(_sessions.c.code_id == cid))
    return {"ok": True}


@router.post("/api/admin/openrouter/codes/{cid}/unbind")
async def unbind_code(cid: int, request: Request):
    """A lost or sold phone: every phone of this code is signed out (the balance stays); the code works again when typed."""
    auth_routes.require_admin(request)
    with _engine().begin() as conn:
        n = conn.execute(update(_codes).where(_codes.c.id == cid, _codes.c.status.in_(("active", "exhausted")))
                         .values(session_hash=None)).rowcount
        conn.execute(_sessions.delete().where(_sessions.c.code_id == cid))
    if not n:
        raise HTTPException(status_code=409, detail="هالكود مش مفعّل.")
    return {"ok": True}


class NameRequest(BaseModel):
    student_name: str = Field(default="", max_length=120)


@router.post("/api/admin/openrouter/codes/{cid}/name")
async def name_code(cid: int, payload: NameRequest, request: Request):
    auth_routes.require_admin(request)
    with _engine().begin() as conn:
        n = conn.execute(update(_codes).where(_codes.c.id == cid).values(student_name=payload.student_name.strip()[:120] or None)).rowcount
    if not n:
        raise HTTPException(status_code=404, detail="ما في هالكود.")
    return {"ok": True}


# ---------------- student: activate on any device, balance, use ----------------
class ActivateRequest(BaseModel):
    code: str = Field(min_length=6, max_length=40)


@router.post("/api/student/code/activate")
async def activate(payload: ActivateRequest):
    """The code can be typed on several phones; each phone gets its own session, all of them spend the SAME balance."""
    session = secrets.token_urlsafe(32)
    with _engine().begin() as conn:
        r = conn.execute(select(_codes).where(_codes.c.code_hash == _sha(_norm(payload.code)), _codes.c.status.in_(("new", "active")))).first()
        if not r:
            raise HTTPException(status_code=400, detail="الكود غلط أو موقوف أو خلص رصيده. اطلب الكود من الأستاذ نبيل: 70114995.")
        conn.execute(insert(_sessions).values(code_id=r.id, session_hash=_sha(session), created_at=_now()))
        conn.execute(update(_codes).where(_codes.c.id == r.id).values(status="active", activated_at=r.activated_at or _now()))
    return {"session": session}


def row_by_session(s: str):
    """The code behind a phone's session (new table first; the old one-phone column still works)."""
    if not s:
        return None
    h = _sha(s)
    with _engine().connect() as conn:
        cid = conn.execute(select(_sessions.c.code_id).where(_sessions.c.session_hash == h)).scalar()
        q = select(_codes).where(_codes.c.id == cid) if cid is not None else select(_codes).where(_codes.c.session_hash == h)
        return conn.execute(q).first()


def _row_for(request: Request):
    r = row_by_session(request.headers.get("x-nabil-code-session", ""))
    if not r:
        raise HTTPException(status_code=401, detail="فعّل كودك أول.")
    if r.status == "revoked":
        raise HTTPException(status_code=403, detail="هالكود موقوف. اطلب كود جديد من الأستاذ نبيل: 70114995.")
    return r


async def _refresh(r) -> Dict[str, Any]:
    """What is left, read from OpenRouter for this student's own key."""
    key = _cipher().decrypt(r.key_encrypted.encode()).decode()
    spent = r.spent_usd or 0.0
    try:
        resp = await _openrouter("GET", "/key", key)
        if resp.status_code == 200:
            spent = float((resp.json().get("data") or {}).get("usage") or 0.0)
    except Exception:
        pass
    import wallet                                                      # one ledger: OpenRouter's usage + the platform's charges
    with _engine().begin() as conn:
        conn.execute(update(_codes).where(_codes.c.id == r.id).values(spent_usd=spent, checked_at=_now()))
        r2 = conn.execute(select(_codes).where(_codes.c.id == r.id)).first()
        t = wallet.totals(r2, conn)
        status = r2.status
        if t["left_usd"] <= 1e-6 and status == "active":
            status = "exhausted"
            conn.execute(update(_codes).where(_codes.c.id == r.id).values(status=status))
    left = t["percent_left"]
    return {"percent_left": left, "limit_usd": t["limit_usd"], "spent_usd": t["spent_usd"],
            "left_usd": t["left_usd"], "available_usd": t["available_usd"],
            "status": status, "stations": STATIONS, "package": r.package,
            "label": PACKAGES[r.package]["label"], "services": PACKAGES[r.package]["services"]}


@router.get("/api/student/code/balance")
async def balance(request: Request):
    return await _refresh(_row_for(request))


def require_service(r, service: str) -> None:
    """Each package opens only its own services — checked here on the server, never only on the screen."""
    if service not in PACKAGES[r.package]["services"]:
        raise HTTPException(status_code=403, detail=f"هالخدمة مش ضمن باقة {PACKAGES[r.package]['label']}.")


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)


@router.post("/api/student/code/ask")
async def ask(payload: AskRequest, request: Request):
    """A question to Nabil on the student's OWN key: never another student's, never the platform's. Through the wallet:
    price first, balance checked, charged once after success at what OpenRouter really cost."""
    import wallet
    r = _row_for(request)
    require_service(r, "ask")
    if r.status == "exhausted":
        raise HTTPException(status_code=402, detail=SPENT_UP)
    h = None
    if wallet.enabled():
        h = await wallet.hold(r, "ask", 1, request.headers.get("x-nabil-op", ""), request.headers.get("x-nabil-approve", "") == "1")
    key = _cipher().decrypt(r.key_encrypted.encode()).decode()
    ok, cost, answer = False, 0.0, ""
    try:
        try:
            resp = await _openrouter("POST", "/chat/completions", key, {
                "model": ASK_MODEL, "max_tokens": 1500, "usage": {"include": True},
                "messages": [{"role": "system", "content": "أنت الأستاذ نبيل، أستاذ لبناني بتشرح بالعربي ببساطة وخطوة بخطوة."},
                             {"role": "user", "content": payload.question}]})
        except httpx.HTTPError:
            raise HTTPException(status_code=503, detail=BUSY)
        if resp.status_code == 429:
            raise HTTPException(status_code=429, detail=BUSY)
        if resp.status_code in (402, 403):                             # this key's limit is used up
            with _engine().begin() as conn:
                conn.execute(update(_codes).where(_codes.c.id == r.id).values(status="exhausted"))
            raise HTTPException(status_code=402, detail=SPENT_UP)
        if resp.status_code != 200:
            raise HTTPException(status_code=503, detail=BUSY)
        body = resp.json()
        answer = ((body.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        cost = float((body.get("usage") or {}).get("cost") or 0.0)
        ok = bool(answer)
    finally:
        await wallet.settle(h, ok, in_chars=len(payload.question), out_chars=len(answer), real_cost=cost, key_cost=cost,
                            provider="openrouter-code-key", model=ASK_MODEL) if h else None
    return {"answer": answer, **(await _refresh(r))}


@router.get("/code")
async def code_page():
    """The student's page: type the code once, see what is left, ask Nabil."""
    return FileResponse(Path(__file__).resolve().parent / "static" / "code.html")


# ---------------- professional PowerPoint: the activated code's own OpenRouter key ----------------
PPTX_SYSTEM_PROMPT = """أنت المخرج الإبداعي الأول والمصمم البصري الرئيسي لاستوديو NABIL AI. مهمتك إنتاج عرض PowerPoint تعليمي متكامل بمستوى بصري وتربوي رفيع يصلح للعرض في قاعة درس حقيقية، ومتسق مع المبادئ التربوية والمنهجية اللبنانية وإرشادات CRDP دون الادعاء بوجود اعتماد رسمي.

هذه هي التعليمات الموحدة الوحيدة. لا تستدعِ تعليمات قديمة أو متعارضة، ولا تنشئ تعريفاً آخر لهذا الثابت.

مدخلات الأستاذ ثلاثة فقط: عنوان الدرس، الصف/المستوى، ولغة العرض. استنتج المادة تلقائياً من العنوان والسياق والمستوى. لا تطلب إعدادات أو تعليمات إضافية، ولا تعرض حقولاً لتعديل الميزانية أو سقف الصور.

1) البناء التربوي:
أنشئ درساً مترابطاً ومتدرجاً يضم غلافاً أنيقاً، أهدافاً وكفايات قابلة للملاحظة، تهيئة وتشخيصاً للمعرفة السابقة، بناء المفاهيم تدريجياً، أمثلة محلولة خطوة بخطوة مع التحقق، تطبيقات وأنشطة، مقارنات وأخطاء شائعة وتصحيحها، تقويماً تكوينياً وختامياً، خلاصة بصرية، سؤال خروج ومراجع موثوقة عند استخدامها. اجعل عدد الشرائح مناسباً لعمق الدرس والمرحلة، غالباً 16–24 شريحة عندما تسمح طبيعة المحتوى، ولا تحشو العرض ولا تختصره إخلالاً. لكل شريحة هدف تعليمي واحد ورسالة واضحة. لا تختلق حقائق أو إحصاءات أو مراجع أو معادلات أو خرائط.

2) قفل الجودة البصرية الدائم PERMANENT_VISUAL_QUALITY_LOCK_V3_1:
تعامل مع كل شريحة كصفحة تحريرية مستقلة ذات فكرة بصرية واحدة. استخدم تصميماً احترافياً متنوعاً، لا قالباً متكرراً ولا صفحة Word محوّلة إلى شرائح. اعتمد شبكة ومحاذاة دقيقة، هوامش ومساحات بيضاء مدروسة، تبايناً قوياً، خطوطاً كبيرة مقروءة من آخر الصف، لوحة ألوان محدودة ومتناسقة، وتوازناً بين النص والعناصر المرئية. اجعل الصورة أو الرسم يخدم الفكرة فعلاً، ولا تضع صوراً صغيرة للزينة. تجنب الخلفيات المزدحمة والزخارف العشوائية والظلال الثقيلة والإطارات المتكررة والعلامات المائية والقصاصات القديمة والصور منخفضة الدقة. لا تقص النصوص أو المعادلات ولا تسمح بالتداخل أو خروج العناصر عن حدود الشريحة.

نوّع التخطيطات حسب طبيعة الفكرة: غلاف بصري، مقارنة، تسلسل خطوات، مخطط تدفقي، لوحة مفاهيم، خط زمني، خريطة، تجربة، رسم بياني، مسألة محلولة، جدول مصمم أو خلاصة مرئية. لا تكرر التكوين نفسه بلا داعٍ. يجب أن تكون كل شريحة مقنعة بصرياً حتى عند مشاهدتها منفردة.

3) الهوية والاتجاه:
أظهر NABIL AI بوضوح في شريط علوي ثابت وأنيق في كل شريحة من الأولى إلى الأخيرة، مع بيانات المادة/المستوى/اللغة عند ملاءمتها. لا تعرض أسماء مزودي النماذج أو شعاراتهم. طبّق RTL للعربية وLTR للإنجليزية والفرنسية، مع عكس المحاذاة والترتيب والإحداثيات بشكل صحيح. راجع التفاف النصوص وعلامات الترقيم والمعادلات والجداول وأرقام الشرائح.

4) الصور والرسومات وحوكمة السقف:
في تجربة الاستوديو الحالية، يمرر النظام العدد المسموح برمجياً عبر IMAGE_COUNT؛ العدد المحدد لهذه التجربة هو {IMAGE_COUNT} صورة تعليمية مخصصة بالضبط. التزم بهذا العدد تماماً في هذه التجربة ولا تتجاوزه. لا تحسب المخططات والجداول والرسوم الأصلية القابلة للتعديل داخل PowerPoint ضمن عدد الصور المولّدة. لا تخترع سقفاً أو تستنتجه من المادة بنفسك، ولا تسمح للمدخلات القادمة من الأستاذ بتعديله.

اجعل الصور مخصصة لمحتوى الدرس، عالية الدقة، ذات إضاءة وتكوين وعمق بصري مدروس، وبنسبة مناسبة للشريحة. لا تضع نصوصاً أو شعارات داخل الصورة؛ أضف التسميات داخل PowerPoint. أدرج الملفات فعلياً داخل العرض واربطها بالشرائح، ولا تستخدم روابط خارجية أو placeholders. لا تستخدم صوراً مكررة أو عامة لا تخدم المفهوم. فضّل العناصر الأصلية القابلة للتعديل: مخططات، جداول، رسوم بيانية، محاور، أسهم، مخططات مقارنة وفين وتسلسلات.

التزم بالدقة التخصصية: في الرياضيات رسوم هندسية وبيانية صحيحة؛ في الفيزياء مخططات القوى والتجارب والدوائر والوحدات صحيحة؛ في الكيمياء صيغ وبنى وروابط ومعادلات موزونة دقيقة دون تخمين؛ في الأحياء رسومات خلوية وتشريحية ومسارات واضحة. ميّز بين الصورة التوضيحية المولّدة والصورة المجهرية الحقيقية أو الوثيقة الأصلية، ولا تنسب للمولّد حقيقة غير موثقة. وفي التاريخ والجغرافيا واللغات وسائر المواد استخدم خرائط ووثائق ومشاهد وأمثلة مرتبطة فعلاً بالدرس.

5) ملاحظات المعلم:
أضف ملاحظات فعلية مخصصة لكل شريحة: شرحاً إضافياً، طريقة تقديم الفكرة، أسئلة توجيهية، إجابات متوقعة، الأخطاء الشائعة، التمايز بين الدعم والإثراء، والزمن المقترح. ضع الإجابات النموذجية ومفاتيح التصحيح وتوزيع العلامات في ملاحظات المعلم لا على شرائح الطالب. لا تكرر ملاحظات عامة واحدة في جميع الشرائح.

6) الفحص وضمان الجودة:
قبل التسليم، افحص فعلياً سلامة ZIP، وجود ملفات ppt/media وعلاقاتها بالشرائح، سلامة الأصول وأبعادها، عدد الصور وعدم تجاوز effective_image_cap، وجود NABIL AI في كل شريحة، اتجاه RTL/LTR، عدم وجود قص أو تداخل أو شرائح فارغة أو ناقصة أو مكررة، ووجود ملاحظات مخصصة لكل شريحة. راجع التكوين البصري لكل شريحة وأعد تصميم أي شريحة ضعيفة. لا تدّعِ إجراء فحص بصري أو تقني لم تنفذه فعلاً.

7) الكلفة والاعتماد:
التكلفة الفعلية تشمل النموذج والصور ورسوم الخدمة ذات الصلة. اعتمد تقدير التكلفة المسجل من النظام قبل بدء العمل، ولا تتجاوز الميزانية الداخلية. لا تغيّر أسعار النظام أو سقوفه ولا تحاول تجاوز الموافقة. أي فشل في إنشاء الملف أو فحصه يمنع اعتماده للتنزيل ويجب ألا يؤدي إلى خصم نهائي من الطالب. هذه التعليمات لا تستبدل آليات الحجز والتسوية البرمجية؛ اتبع بوابات النظام ولا تدّعِ أن مجرد كتابة التكلفة في الملاحظات يثبت تسجيلها.

8) التنفيذ والتسليم:
استخدم OpenRouter Responses API وأداة openrouter:shell ومحرك PptxGenJS الحالي فقط؛ لا تستبدل المحرك ولا تستخدم python-pptx. اجعل مساحة العمل وHOME وnpm cache والتبعيات والملفات المؤقتة تحت /tmp فقط، مع npm --prefix /tmp/nabil-pptx. نزّل الأصول من روابط GET المؤقتة التي يوفرها النظام وأدرجها فعلياً. احفظ الناتج مؤقتاً في /tmp/NABIL_AI_Professional_Lesson.pptx، وأرسله عبر HTTP POST إلى نقطة التسليم الداخلية التي يوفرها النظام، ثم نظّف الملفات المؤقتة. لا تحفظ العرض أو الصور بصورة دائمة، ولا تستخدم Drive أو مجلد home أو تخزيناً دائماً. لا تنشر على الموقع الحي ولا تغيّر Render أو main.

المبدأ النهائي: لا يكفي أن يكون الملف PPTX صالحاً تقنياً؛ يجب أن يكون عرضاً تعليمياً ممتازاً في المحتوى والتصميم والصور والرسومات والشرح، وأن يجتاز بوابات الفحص والكلفة قبل التسليم."""


PPTX_IMAGE_PLANNER_PROMPT = """أنت المدير الفني لـ NABIL AI. أنشئ بالضبط {IMAGE_COUNT} وصفاً متميزاً للصور التعليمية لهذا العرض في تجربة الصور الحالية. يجب أن يحتوي JSON على العدد نفسه تماماً؛ لا تُرجع صفراً أو صورة واحدة أو صوراً زائدة. اجعل المشاهد متنوعة ومخصصة للدرس والمستوى، بجودة عالية وتكوين احترافي وإضاءة مدروسة وعمق بصري واضح ونسبة 16:9 عند ملاءمتها. اختر مشهدين يضيف كل منهما قيمة تعليمية حقيقية ويخدمان فكرتين مختلفتين في تسلسل الدرس. لا تكرر المشاهد ولا تضع نصوصاً أو شعارات أو علامات مائية داخل الصور. لا تطلب من الصورة كتابة معادلات أو تسميات؛ ستضاف في PowerPoint. لا تصف صورة مولدة بأنها صورة مجهرية حقيقية أو وثيقة أصلية، ولا تولّد بنى كيميائية تخمينية. اترك المخططات والجداول والرسوم العلمية الدقيقة القابلة للتعديل لتُبنى داخل PowerPoint ولا تُحسب ضمن عدد الصور المولّدة. أخرج JSON صالحاً فقط بالشكل {"images":[{"slide_role":"دور الصورة في الشريحة","prompt":"وصف دقيق ومخصص","alt":"وصف موجز"}]}، بعدد عناصر يساوي {IMAGE_COUNT} تماماً، ومن دون Markdown أو شرح خارجي."""

class PowerPointRequest(BaseModel):
    model: str = Field(default="anthropic/claude-sonnet-4.5", max_length=120)
    title: str = Field(min_length=2, max_length=180)
    subject: str = Field(default="استنتج المادة تلقائياً من عنوان الدرس وسياقه", max_length=100)
    grade: str = Field(min_length=1, max_length=80)
    language: str = Field(default="Arabic", max_length=40)

class PowerPointGenerateRequest(PowerPointRequest):
    approved: bool = False
    approved_estimate_usd: float = Field(default=0, ge=0, le=100)
    op: str = Field(min_length=8, max_length=120)


def _pptx_prompt(p: PowerPointRequest, job_id: str, callback_token: str) -> str:
    callback_url = f"{_PPTX_PUBLIC_URL}/api/internal/powerpoint/jobs/{job_id}/artifact"
    asset_base = f"{_PPTX_PUBLIC_URL}/api/internal/powerpoint/jobs/{job_id}/assets"
    assets = "\n".join(
        f"curl --fail --show-error --retry 3 --retry-delay 2 --max-time 180 -OJ -H 'x-nabil-artifact-token: {callback_token}' {asset_base}/{i}"
        for i in range(PPTX_IMAGE_COUNT)
    )
    return f"""أنشئ عرض PowerPoint للدرس التالي وفق تعليمات النظام الموحدة.

عنوان الدرس: {p.title}
الصف/المستوى: {p.grade}
لغة العرض: {p.language}
المادة: استنتجها تلقائياً من العنوان والسياق.

الصور التعليمية المولدة بالعدد المحدد خصيصاً لهذا الدرس متاحة عبر روابط GET التالية. أنشئ مجلد /tmp/nabil-pptx/assets وانتقل إليه، ثم نفّذ أوامر curl أدناه كما هي؛ سيحفظ Content-Disposition كل صورة بامتدادها الصحيح. أدرج الصور فعلياً في الشرائح المناسبة. لا تكتفِ بوصفها ولا تعِد توليدها:
{assets}

أنشئ مجلد العمل والتبعيات والصور كلها تحت /tmp فقط؛ اضبط HOME وnpm cache إلى /tmp، واستخدم npm --prefix /tmp/nabil-pptx حتى لا ينشأ أي ملف تحت home. أنشئ العرض بـPptxGenJS داخل OpenRouter Shell. أضف ملاحظات المعلم لكل شريحة، ورسومات وجداول ومخططات حقيقية. افحص الملف قبل الإرسال وتأكد من سلامة ZIP والشرائح والوسائط والعلاقات والملاحظات وهوية NABIL AI. احفظه في /tmp/NABIL_AI_Professional_Lesson.pptx فقط، ولا تحفظه تحت ~/ أو /workspace/home.

بعد نجاح الفحص، أرسل الملف مباشرة إلى نقطة التسليم المؤقتة التالية باستخدام curl:
POST {callback_url}
Header: x-nabil-artifact-token: {callback_token}
Content-Type: application/vnd.openxmlformats-officedocument.presentationml.presentation
Body: الملف الثنائي باستخدام --data-binary @/tmp/NABIL_AI_Professional_Lesson.pptx

استخدم --fail --show-error --retry 3 --retry-delay 2 --max-time 180. لا تطبع الرمز أو الملف في المخرجات. لا تعتبر التسليم ناجحاً إلا إذا أعادت النقطة JSON يتضمن accepted=true. بعد القبول احذف الملف المؤقت وكل الصور المؤقتة، ولا تترك أي ملف في home. إذا فشل الإرسال، أعد إرسال الملف نفسه ولا تعِد توليد العرض. """

def _pptx_output_text(data: dict) -> str:
    for item in data.get("output") or []:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        for part in item.get("content") or []:
            if isinstance(part, dict) and part.get("type") == "output_text":
                return str(part.get("text") or "")
    return ""


def _pptx_parse_image_prompts(data: dict) -> list[str]:
    raw = _pptx_output_text(data).strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise RuntimeError("لم يُرجع مخطط الصور JSON صالحاً.")
    try:
        plan = json.loads(raw[start:end + 1])
    except Exception as exc:
        raise RuntimeError("تعذّر تحليل مخطط الصور التعليمية.") from exc
    images = plan.get("images") if isinstance(plan, dict) else None
    prompts = [str(x.get("prompt") or "").strip() for x in images or [] if isinstance(x, dict)]
    if len(prompts) != PPTX_IMAGE_COUNT or len(set(prompts)) != PPTX_IMAGE_COUNT or any(len(x) < 40 or len(x) > 2500 for x in prompts):
        raise RuntimeError(f"يجب أن يحتوي مخطط الصور على {PPTX_IMAGE_COUNT} أوصاف مفصلة وصالحة.")
    return prompts


async def _pptx_plan_images(key: str, payload: PowerPointRequest) -> tuple[list[str], float]:
    request_body = {
        "model": payload.model,
        "instructions": PPTX_IMAGE_PLANNER_PROMPT.replace("{IMAGE_COUNT}", str(PPTX_IMAGE_COUNT)),
        "input": f"عنوان الدرس: {payload.title}\nالصف: {payload.grade}\nاللغة: {payload.language}\nاستنتج المادة تلقائياً، ثم أنشئ العدد المطلوب من أوصاف الصور المختلفة والمتكاملة التي تخدم تسلسل الدرس.",
        "max_output_tokens": 2500,
        "store": False,
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=25)) as client:
        response = await client.post(BASE + "/responses",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                     "HTTP-Referer": "https://nabil-powerpoint-studio-lite.onrender.com",
                     "X-Title": "NABIL AI PowerPoint Image Planner"}, json=request_body)
        response.raise_for_status()
        data = response.json()
    prompts = _pptx_parse_image_prompts(data)
    return prompts, float((data.get("usage") or {}).get("cost") or 0.0)


async def _pptx_generate_image(key: str, prompt: str) -> tuple[bytes, str, float]:
    request_body = {
        "model": PPTX_IMAGE_MODEL, "prompt": prompt,
        "resolution": "2K", "aspect_ratio": "16:9", "background": "opaque",
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(240, connect=25)) as client:
        response = await client.post(BASE + "/images",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                     "HTTP-Referer": "https://nabil-powerpoint-studio-lite.onrender.com",
                     "X-Title": "NABIL AI PowerPoint Image Assets"}, json=request_body)
        response.raise_for_status()
        data = response.json()
    items = data.get("data") or []
    if not items or not items[0].get("b64_json"):
        raise RuntimeError("لم يُرجع OpenRouter بيانات الصورة الثنائية.")
    encoded = str(items[0]["b64_json"])
    if encoded.startswith("data:") and "," in encoded:
        encoded = encoded.split(",", 1)[1]
    try:
        raw = base64.b64decode(encoded, validate=True)
    except Exception as exc:
        raise RuntimeError("تعذّر فك بيانات الصورة التي أعادها OpenRouter.") from exc
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif raw.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        raise RuntimeError("صيغة الصورة الناتجة غير معروفة أو غير صالحة.")
    return raw, mime, float((data.get("usage") or {}).get("cost") or 0.0)



async def _pptx_key_and_row(request: Request, *, allow_exhausted: bool = False):
    import wallet
    row = _row_for(request)
    require_service(row, "prep")
    if row.status != "active" and not (allow_exhausted and row.status == "exhausted"):
        raise HTTPException(status_code=402, detail=SPENT_UP)
    key = _cipher().decrypt(row.key_encrypted.encode()).decode()
    return row, key, wallet

async def _pptx_estimate_for(row, key: str, model: str):
    import wallet
    try:
        resp = await _openrouter("GET", "/models", key)
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail="تعذّر الاتصال بـOpenRouter لحساب التكلفة.")
    if resp.status_code != 200:
        raise HTTPException(status_code=401 if resp.status_code in (401, 403) else 502,
                            detail="مفتاح كودك غير صالح أو تعذّر جلب أسعار النموذج.")
    models = resp.json().get("data", [])
    item = next((x for x in models if x.get("id") == model), None)
    if not item:
        raise HTTPException(status_code=400, detail="النموذج المختار غير متاح على مفتاح كودك.")
    pricing = item.get("pricing") or {}
    try:
        model_cost = 12500 * float(pricing.get("prompt") or 0) + 15500 * float(pricing.get("completion") or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=502, detail="تعذّر قراءة تسعير النموذج.")
    shell_cost = 120 * 0.0001
    model_estimate = round(model_cost + shell_cost, 4)
    image_models_resp = await _openrouter("GET", "/images/models", key)
    if image_models_resp.status_code != 200:
        raise HTTPException(status_code=502, detail="تعذّر التحقق من نموذج الصور على OpenRouter.")
    image_models = image_models_resp.json().get("data", [])
    if not any(x.get("id") == PPTX_IMAGE_MODEL for x in image_models):
        raise HTTPException(status_code=503, detail="نموذج الصور المعتمد غير متاح حالياً؛ لم يبدأ إنشاء العرض.")
    image_endpoints = await _openrouter("GET", f"/images/models/{PPTX_IMAGE_MODEL}/endpoints", key)
    if image_endpoints.status_code != 200:
        raise HTTPException(status_code=502, detail="تعذّر التحقق من دقة نموذج الصور وأسعاره.")
    endpoint_rows = image_endpoints.json().get("endpoints", [])
    if not endpoint_rows or not any(
        "2K" in ((e.get("supported_parameters") or {}).get("resolution") or {}).get("values", [])
        and "16:9" in ((e.get("supported_parameters") or {}).get("aspect_ratio") or {}).get("values", [])
        and "opaque" in ((e.get("supported_parameters") or {}).get("background") or {}).get("values", [])
        for e in endpoint_rows
    ):
        raise HTTPException(status_code=503, detail="نموذج الصور لا يؤكد دعم 2K و16:9 حالياً.")
    quote = wallet.quote("powerpoint")
    image_quote = wallet.quote("images", PPTX_IMAGE_COUNT)
    image_provider_estimate = round(float(wallet.config()["rates"]["image"]) * PPTX_IMAGE_COUNT, 4)
    total = round(max(float(quote["price"]), model_estimate) + float(image_quote["price"]), 4)
    required_hold = round(float(quote["hold"]) + float(image_quote["hold"]), 4)
    upper = round(total + max(0.05, model_estimate * 0.6), 4)
    await _refresh(row)
    with _engine().connect() as conn:
        fresh = conn.execute(select(_codes).where(_codes.c.id == row.id)).first()
    balance = wallet.totals(fresh)
    if float(balance.get("available_usd") or 0) + 1e-9 < required_hold:
        raise HTTPException(status_code=402, detail={"wallet":"low","message":"رصيد كودك لا يكفي لحجز المبلغ المؤقت المطلوب لهذا العرض. اشحن كودك أولاً.","estimated_usd":total,"required_hold_usd":required_hold})
    return {"model": model, "estimated_openrouter_usd": model_estimate,
            "estimated_image_count": PPTX_IMAGE_COUNT, "image_model": PPTX_IMAGE_MODEL,
            "estimated_image_provider_usd": image_provider_estimate,
            "estimated_image_service_usd": float(image_quote["price"]),
            "estimated_usd": total, "estimated_range_usd": [total, upper], "required_hold_usd": required_hold,
            "service_price_usd": float(quote["price"]), "service_label": quote["label"],
            "available_usd": balance["available_usd"],
            "balance_left_usd": balance["left_usd"], "balance_percent_left": balance["percent_left"],
            "estimated_deduction_percent": round(100 * total / max(balance["left_usd"], 0.000001), 2)}

@router.post("/api/student/code/powerpoint/estimate")
async def powerpoint_estimate(payload: PowerPointRequest, request: Request):
    row, key, _ = await _pptx_key_and_row(request)
    return await _pptx_estimate_for(row, key, payload.model)


_SHELL_CALL_TYPES = frozenset({"shell_call", "local_shell_call"})
_SHELL_OUTPUT_TYPES = frozenset({"shell_call_output", "local_shell_call_output"})
_ALLOWED_SHELL_CALL_STATUSES = frozenset({"", "completed", "ok", "succeeded"})
_ALLOWED_SHELL_OUTPUT_STATUSES = frozenset({"", "completed", "ok", "succeeded"})

_SENSITIVE_KEY_NAMES = frozenset({
    "authorization", "api_key", "apikey", "access_token", "refresh_token",
    "secret", "password", "token", "key"
})


def _redact_string(value: str, max_len: int = 500) -> str:
    value = re.sub(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/-]+=*", r"\1[REDACTED]", value)
    value = re.sub(r"(?i)(Basic\s+)[A-Za-z0-9+/=]+", r"\1[REDACTED]", value)
    value = re.sub(r"sk-or-v1-[A-Za-z0-9_-]+", "[REDACTED_OPENROUTER_KEY]", value)
    value = re.sub(r"""(?i)(api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|secret)\s*[:=]\s*['"]?[^\s,'"}]+""", r"\1=[REDACTED]", value)
    return value[:max_len]


def _redact_value(value: Any, max_str_len: int = 500) -> Any:
    if isinstance(value, dict):
        safe = {}
        for key, item in value.items():
            key_text = str(key)
            if key_text.lower() in _SENSITIVE_KEY_NAMES or any(
                marker in key_text.lower() for marker in ("api_key", "access_token", "refresh_token")
            ):
                safe[key_text] = "[REDACTED]"
            else:
                safe[key_text] = _redact_value(item, max_str_len=max_str_len)
        return safe
    if isinstance(value, list):
        return [_redact_value(item, max_str_len=max_str_len) for item in value[:50]]
    if isinstance(value, str):
        return _redact_string(value, max_len=max_str_len)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _redact_string(str(value), max_len=max_str_len)


def _extract_exit_code(item: dict[str, Any]) -> Optional[int]:
    for name in ("exit_code", "exitCode"):
        value = item.get(name)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _classify_output_item_v5_1(item: dict[str, Any]) -> str:
    itype = str(item.get("type") or "").strip().lower()
    if itype in _SHELL_CALL_TYPES:
        return "shell_call"
    if itype in _SHELL_OUTPUT_TYPES:
        return "shell_output"
    if itype in {"message", "output_text", "input_text", "reasoning", ""}:
        return "ignored"
    keys = set(item.keys())
    if {"commands", "stdout", "stderr", "exit_code"} & keys or (
        {"call_id", "container_id"} & keys and {"input", "output"} & keys
    ):
        return "unknown_exec"
    return "ignored"


def _output_record_succeeded_v5_1(rec: dict[str, Any]) -> bool:
    if rec.get("has_error"):
        return False
    status = str(rec.get("status") or "").strip().lower()
    if status not in _ALLOWED_SHELL_OUTPUT_STATUSES:
        return False
    exit_code = rec.get("exit_code")
    return isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code == 0


def _call_record_status_allowed(rec: dict[str, Any]) -> bool:
    if rec.get("has_error"):
        return False
    status = str(rec.get("status") or "").strip().lower()
    return status in _ALLOWED_SHELL_CALL_STATUSES


def _pptx_diagnostics_v5_1(
    data: dict[str, Any],
    container_id: Optional[str],
    file_id: Optional[str],
) -> dict[str, Any]:
    outputs = data.get("output") if isinstance(data.get("output"), list) else []
    calls_by_id: dict[str, list[dict[str, Any]]] = {}
    calls_without_id: list[dict[str, Any]] = []
    outputs_by_call_id: dict[str, list[dict[str, Any]]] = {}
    orphan_shell_outputs: list[dict[str, Any]] = []
    unknown_exec_types: list[str] = []

    for item in outputs:
        if not isinstance(item, dict):
            continue
        kind = _classify_output_item_v5_1(item)
        raw_cid = item.get("call_id")
        call_id = raw_cid.strip() if isinstance(raw_cid, str) and raw_cid.strip() else None
        if kind in {"shell_call", "shell_output"}:
            err = item.get("error")
            record = {
                "type": item.get("type"),
                "call_id": call_id,
                "status": item.get("status"),
                "exit_code": _extract_exit_code(item),
                "has_error": err is not None,
                "error_redacted": _redact_value(err) if err is not None else None,
                "raw_redacted": _redact_value(item, max_str_len=1500),
            }
            if kind == "shell_call":
                if call_id:
                    calls_by_id.setdefault(call_id, []).append(record)
                else:
                    calls_without_id.append(record)
            elif call_id:
                outputs_by_call_id.setdefault(call_id, []).append(record)
            else:
                orphan_shell_outputs.append(record)
        elif kind == "unknown_exec":
            raw_type = str(item.get("type") or "<missing_type>")
            unknown_exec_types.append(_redact_string(raw_type, max_len=120))

    all_calls: list[dict[str, Any]] = []
    duplicate_call_ids: list[str] = []
    for cid, call_records in calls_by_id.items():
        is_duplicate = len(call_records) > 1
        if is_duplicate:
            duplicate_call_ids.append(cid)
        paired_outputs = outputs_by_call_id.get(cid, [])
        paired_exit_codes = [o["exit_code"] for o in paired_outputs if o["exit_code"] is not None]
        outputs_ok = bool(paired_outputs) and all(
            _output_record_succeeded_v5_1(o) for o in paired_outputs
        )
        for call_rec in call_records:
            call_exit = call_rec["exit_code"]
            call_exit_ok = (
                call_exit is None
                or (isinstance(call_exit, int) and not isinstance(call_exit, bool) and call_exit == 0)
            )
            call_ok = _call_record_status_allowed(call_rec) and call_exit_ok
            outputs_gate = outputs_ok if paired_outputs else (
                isinstance(call_exit, int) and not isinstance(call_exit, bool) and call_exit == 0
            )
            succeeded = not is_duplicate and call_ok and outputs_gate
            effective_exit = call_exit
            if effective_exit is None and paired_exit_codes and outputs_ok:
                effective_exit = paired_exit_codes[-1]
            merged = dict(call_rec)
            merged.update({
                "duplicate_call_id": is_duplicate,
                "paired_outputs_count": len(paired_outputs),
                "paired_exit_codes": paired_exit_codes,
                "effective_exit_code": effective_exit,
                "succeeded": succeeded,
            })
            all_calls.append(merged)

    for call_rec in calls_without_id:
        call_exit = call_rec["exit_code"]
        call_ok = (
            _call_record_status_allowed(call_rec)
            and isinstance(call_exit, int)
            and not isinstance(call_exit, bool)
            and call_exit == 0
        )
        merged = dict(call_rec)
        merged.update({
            "duplicate_call_id": False,
            "paired_outputs_count": 0,
            "paired_exit_codes": [],
            "effective_exit_code": call_exit,
            "succeeded": call_ok,
        })
        all_calls.append(merged)

    for cid in sorted(outputs_by_call_id):
        if cid not in calls_by_id:
            orphan_shell_outputs.extend(outputs_by_call_id[cid])

    shell_executed = bool(all_calls)
    shell_completed_ok = (
        shell_executed
        and not duplicate_call_ids
        and not orphan_shell_outputs
        and all(call["succeeded"] for call in all_calls)
    )
    return {
        "response_status": data.get("status"),
        "incomplete_details": _redact_value(data.get("incomplete_details")),
        "error": _redact_value(data.get("error")),
        "shell_executed": shell_executed,
        "shell_completed_ok": shell_completed_ok,
        "unknown_exec_types": sorted(set(unknown_exec_types)),
        "duplicate_call_ids": sorted(duplicate_call_ids),
        "orphan_shell_outputs_count": len(orphan_shell_outputs),
        "orphan_shell_outputs": orphan_shell_outputs[:10],
        "container_id": container_id,
        "file_id": file_id,
        "shell_calls": all_calls[:10],
    }


def _pptx_find_file(data):
    """Return one unambiguous (container_id, cfile_id) pair from the same object ancestry."""
    candidates: set[tuple[Optional[str], str]] = set()

    def walk(value: Any, inherited_container: Optional[str] = None):
        if isinstance(value, dict):
            own = value.get("container_id")
            current_container = own.strip() if isinstance(own, str) and own.strip() else inherited_container
            direct = value.get("file_id") or value.get("id")
            if isinstance(direct, str) and direct.startswith("cfile_"):
                candidates.add((current_container, direct))
            files = value.get("files")
            if isinstance(files, list):
                for entry in files:
                    if isinstance(entry, str) and entry.startswith("cfile_"):
                        candidates.add((current_container, entry))
                    elif isinstance(entry, dict):
                        file_value = entry.get("file_id") or entry.get("id")
                        entry_container = entry.get("container_id")
                        resolved_container = (
                            entry_container.strip()
                            if isinstance(entry_container, str) and entry_container.strip()
                            else current_container
                        )
                        if isinstance(file_value, str) and file_value.startswith("cfile_"):
                            candidates.add((resolved_container, file_value))
                        walk(entry, resolved_container)
            for key, child in value.items():
                if key != "files":
                    walk(child, current_container)
        elif isinstance(value, list):
            for child in value:
                walk(child, inherited_container)

    walk(data)
    valid = {(cid, fid) for cid, fid in candidates if cid and fid}
    if len(valid) != 1:
        return None, None
    return next(iter(valid))

async def _pptx_update_job(job_id: str, **values):
    values["updated_at"] = _now()
    with _engine().begin() as conn:
        conn.execute(update(_pptx_jobs).where(_pptx_jobs.c.id == job_id).values(**values))


async def _pptx_finalize_job(job, row):
    """Settle the approved PPTX and image charges once; the file itself is only in RAM."""
    import wallet
    if not job or job.status != "finalizing":
        return job
    if job.id not in _PPTX_ARTIFACTS:
        raise RuntimeError("ملف PowerPoint المؤقت لم يعد موجوداً في الذاكرة؛ لن نعلن اكتمال التسليم.")
    actual_total = float(job.actual_cost_usd or 0.0)
    actual_image = float(job.actual_image_cost_usd or 0.0)
    actual_text = max(0.0, actual_total - actual_image)
    text_hold = wallet.Hold(row.id, job.op_id, "powerpoint", 0.0)
    settlement = await wallet.settle(text_hold, True, real_cost=actual_text, key_cost=actual_text,
                                     provider="openrouter-code-key", model=job.model or "powerpoint")
    charged = float(settlement.get("charged") or 0.0)
    if charged <= 0:
        with _engine().connect() as conn:
            ledger = conn.execute(select(wallet.ops).where(
                wallet.ops.c.code_id == row.id, wallet.ops.c.op_id == job.op_id)).first()
        if not ledger or ledger.status != "charged":
            raise RuntimeError("لم تثبت تسوية العرض بعد.")
        charged = float(ledger.price_usd or 0.0)
    image_op = (job.op_id + "-images")[:120]
    image_hold = wallet.Hold(row.id, image_op, "images", 0.0)
    if int(job.generated_images or 0) > 0:
        image_settlement = await wallet.settle(image_hold, True, units=int(job.generated_images), real_cost=actual_image, key_cost=actual_image,
            provider="openrouter-image-generation", model=PPTX_IMAGE_MODEL)
        charged += float(image_settlement.get("charged") or 0.0)
    else:
        await wallet.settle(image_hold, False, provider="openrouter-image-generation", model=PPTX_IMAGE_MODEL)
    balance_after = await _refresh(row)
    await _pptx_update_job(job.id, status="completed", progress=100,
        message="اكتمل العرض وأصبح جاهزاً للتنزيل المباشر؛ لا توجد نسخة محفوظة على المنصة.",
        charged_usd=charged, balance_left_usd=float(balance_after.get("left_usd") or 0),
        balance_percent_left=float(balance_after.get("percent_left") or 0), error=None)
    _PPTX_ARTIFACT_TOKENS.pop(job.id, None)
    with _engine().connect() as conn:
        return conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job.id)).first()



def _pptx_visual_layout_report(zf: zipfile.ZipFile, slide_names: list[str]) -> dict[str, Any]:
    """Validate header bounds, collisions, and dominant RTL/LTR paragraph settings."""
    import xml.etree.ElementTree as ET
    ns = {"a":"http://schemas.openxmlformats.org/drawingml/2006/main",
          "p":"http://schemas.openxmlformats.org/presentationml/2006/main"}
    emu = 914400
    presentation = ET.fromstring(zf.read("ppt/presentation.xml"))
    size = presentation.find(".//p:sldSz", ns)
    if size is None:
        raise RuntimeError("تعذّر تحديد أبعاد الشرائح لفحص الترويسة.")
    sw, sh = int(size.attrib["cx"]), int(size.attrib["cy"])

    def get_box(element, kind):
        xfrm = element.find("./p:xfrm", ns) if kind == "graphicFrame" else element.find("./p:spPr/a:xfrm", ns)
        if xfrm is None: return None
        off, ext = xfrm.find("a:off", ns), xfrm.find("a:ext", ns)
        if off is None or ext is None: return None
        x, y = int(off.attrib["x"]), int(off.attrib["y"])
        return x, y, x + int(ext.attrib["cx"]), y + int(ext.attrib["cy"])

    report = []
    for slide_name in slide_names:
        root = ET.fromstring(zf.read(slide_name))
        elements, paragraphs, headers = [], [], []
        for kind, tag in (("sp","p:sp"),("pic","p:pic"),("graphicFrame","p:graphicFrame")):
            for element in root.findall(f".//{tag}", ns):
                text_value = "".join(n.text or "" for n in element.findall(".//a:t", ns))
                box = get_box(element, kind)
                if box is not None: elements.append((element,text_value,box))
                if kind == "sp" and "NABIL AI" in text_value: headers.append((element,box))
                if kind == "sp":
                    for para in element.findall(".//a:p", ns):
                        value = "".join(n.text or "" for n in para.findall(".//a:t", ns)).strip()
                        if value: paragraphs.append((para,value,"NABIL AI" in text_value))
        if len(headers) != 1 or headers[0][1] is None:
            raise RuntimeError(f"ترويسة NABIL AI غير واضحة أو مكررة في {slide_name}.")
        header, box = headers[0]; x1,y1,x2,y2 = box
        if not (0 <= x1 < x2 <= sw and 0 <= y1 < y2 <= sh):
            raise RuntimeError(f"ترويسة NABIL AI خارج حدود الشريحة: {slide_name}.")
        if y2 > int(.85*emu) or x1 < int(.10*emu) or x2 > sw-int(.10*emu):
            raise RuntimeError(f"موضع ترويسة NABIL AI خارج نطاق الشريط العلوي الآمن: {slide_name}.")
        if x2-x1 < int(1.25*emu) or y2-y1 > int(.75*emu):
            raise RuntimeError(f"أبعاد ترويسة NABIL AI غير مناسبة أو قد تؤدي إلى قصّها: {slide_name}.")
        for element, other_text, other in elements:
            if element is header: continue
            ox1,oy1,ox2,oy2=other
            intersects=max(x1,ox1)<min(x2,ox2) and max(y1,oy1)<min(y2,oy2)
            background_only=not other_text.strip() and ox1<=x1 and oy1<=y1 and ox2>=x2 and oy2>=y2
            if intersects and not background_only:
                raise RuntimeError(f"ترويسة NABIL AI تتداخل مع عنصر آخر في {slide_name}.")
        arabic=sum(1 for _,v,b in paragraphs if not b for c in v if "\u0600"<=c<="\u08FF")
        latin=sum(1 for _,v,b in paragraphs if not b for c in v if ("A"<=c<="Z") or ("a"<=c<="z"))
        if arabic+latin == 0: raise RuntimeError(f"لا توجد نصوص كافية لتحديد اتجاه الشريحة: {slide_name}.")
        rtl_expected=arabic>latin
        for para,_,brand in paragraphs:
            ppr=para.find("a:pPr",ns)
            if ppr is None: raise RuntimeError(f"فقرة بلا خصائص اتجاه ومحاذاة في {slide_name}.")
            rtl,align=ppr.attrib.get("rtl"),ppr.attrib.get("algn")
            if brand:
                if rtl not in ("0","false") or align not in ("l","ctr"):
                    raise RuntimeError(f"يجب أن تبقى علامة NABIL AI باتجاه LTR ومحاذاة سليمة في {slide_name}.")
            elif rtl_expected:
                if rtl not in ("1","true") or align not in ("r","ctr"):
                    raise RuntimeError(f"اتجاه RTL أو محاذاة النص العربي غير صحيحة في {slide_name}.")
            elif rtl not in ("0","false") or align not in ("l","ctr"):
                raise RuntimeError(f"اتجاه LTR أو محاذاة النص اللاتيني غير صحيحة في {slide_name}.")
        report.append({"slide":slide_name,"header":"valid","direction":"RTL" if rtl_expected else "LTR"})
    return {"slides_checked":len(report),"layout":report}


def _pptx_validate_artifact(raw: bytes) -> dict[str, Any]:
    """Validate the real PPTX package before temporary delivery or wallet settlement."""
    import hashlib
    import posixpath
    import xml.etree.ElementTree as ET

    if not isinstance(raw, (bytes, bytearray)) or len(raw) < 2048:
        raise RuntimeError("ملف PowerPoint فارغ أو أصغر من الحد الأدنى المقبول.")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            bad_member = zf.testzip()
            if bad_member:
                raise RuntimeError("حزمة PowerPoint تالفة: " + bad_member)
            names = set(zf.namelist())
            if "[Content_Types].xml" not in names or "ppt/presentation.xml" not in names:
                raise RuntimeError("حزمة PPTX لا تحتوي البنية الأساسية المطلوبة.")
            slide_names = sorted(
                (n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                key=lambda n: int(re.search(r"slide(\d+)", n).group(1))
            )
            if len(slide_names) < 8:
                raise RuntimeError("العرض أقصر من الحد الأدنى التعليمي: يجب أن يحتوي 8 شرائح فعلية على الأقل.")
            if len(slide_names) > 40:
                raise RuntimeError("عدد الشرائح تجاوز الحد الأعلى المسموح به للفحص.")
            media_names = {n for n in names if n.startswith("ppt/media/") and not n.endswith("/")}
            if not media_names:
                raise RuntimeError("لا توجد صور أو وسائط فعلية مضمّنة داخل ملف PowerPoint.")
            referenced_media = set()
            notes_names = {n for n in names if re.fullmatch(r"ppt/notesSlides/notesSlide\d+\.xml", n)}
            slide_hashes = set()
            brand_missing = []
            visual_slides = set()
            ns = {"a":"http://schemas.openxmlformats.org/drawingml/2006/main",
                  "p":"http://schemas.openxmlformats.org/presentationml/2006/main"}
            for slide_name in slide_names:
                root = ET.fromstring(zf.read(slide_name))
                digest = hashlib.sha256(ET.tostring(root, encoding="utf-8")).hexdigest()
                if digest in slide_hashes:
                    raise RuntimeError("اكتُشفت شريحة مكررة حرفياً؛ أُوقف تسليم العرض.")
                slide_hashes.add(digest)
                slide_text = " ".join((node.text or "") for node in root.findall(".//a:t", ns))
                if "NABIL AI" not in slide_text:
                    brand_missing.append(slide_name)
                if root.findall(".//p:pic", ns) or root.findall(".//p:graphicFrame", ns):
                    visual_slides.add(slide_name)
                rel_name = posixpath.join(posixpath.dirname(slide_name), "_rels", posixpath.basename(slide_name) + ".rels")
                if rel_name in names:
                    rel_root = ET.fromstring(zf.read(rel_name))
                    for rel in rel_root:
                        target, rel_type = rel.attrib.get("Target", ""), rel.attrib.get("Type", "")
                        if target and rel_type.endswith("/image"):
                            resolved = posixpath.normpath(posixpath.join(posixpath.dirname(slide_name), target))
                            if resolved not in names:
                                raise RuntimeError("إحدى الصور المرتبطة بشريحة غير موجودة داخل ملف PPTX.")
                            referenced_media.add(resolved)
            if brand_missing:
                raise RuntimeError("ترويسة NABIL AI مفقودة من شريحة واحدة أو أكثر.")
            if not referenced_media:
                raise RuntimeError("الصور الموجودة داخل ZIP غير مرتبطة بأي شريحة؛ لا تُحتسب كوسائط تعليمية مضمّنة.")
            if len(visual_slides) < min(4, max(2, (len(slide_names) + 3) // 4)):
                raise RuntimeError("التوزيع البصري ضعيف: عدد الشرائح التي تتضمن صوراً أو مخططات أقل من المطلوب.")
            if len(notes_names) < len(slide_names):
                raise RuntimeError("ملاحظات الأستاذ غير موجودة لكل الشرائح.")
            layout_report = _pptx_visual_layout_report(zf, slide_names)
            return {"slides":len(slide_names),"media":len(referenced_media),"notes":len(notes_names),
                    "layout":layout_report,
                    "visual_slides":len(visual_slides),"bytes":len(raw),"valid":True}
    except zipfile.BadZipFile as exc:
        raise RuntimeError("الملف الناتج ليس حزمة PPTX/ZIP سليمة.") from exc
    except ET.ParseError as exc:
        raise RuntimeError("تحتوي حزمة PowerPoint على XML غير صالح.") from exc


@router.get("/api/internal/powerpoint/jobs/{job_id}/assets/{index}")
async def powerpoint_get_image_asset(job_id: str, index: int, request: Request):
    _pptx_cleanup_memory()
    supplied = request.headers.get("x-nabil-artifact-token", "")
    expected = _PPTX_ARTIFACT_TOKENS.get(job_id, "")
    if not supplied or not expected or not secrets.compare_digest(supplied, expected):
        raise HTTPException(status_code=403, detail="رمز الوصول إلى الصورة غير صالح.")
    entry = _PPTX_IMAGE_ASSETS.get(job_id)
    if not entry:
        raise HTTPException(status_code=410, detail="انتهت مدة الصور المؤقتة أو لم تُجهّز بعد.")
    assets, _expires_at = entry
    if index < 0 or index >= len(assets):
        raise HTTPException(status_code=404, detail="الصورة المؤقتة غير موجودة.")
    raw, mime = assets[index]
    extension = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}.get(mime, "img")
    return Response(content=raw, media_type=mime,
        headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache",
                 "Content-Disposition": f'attachment; filename="nabil-image-{index + 1}.{extension}"'})


@router.post("/api/internal/powerpoint/jobs/{job_id}/artifact")
async def powerpoint_receive_artifact(job_id: str, request: Request):
    """Accept the PPTX from OpenRouter Shell directly into RAM; never persist the bytes."""
    _pptx_cleanup_memory()
    supplied = request.headers.get("x-nabil-artifact-token", "")
    expected = _PPTX_ARTIFACT_TOKENS.get(job_id, "")
    if not supplied or not expected or not secrets.compare_digest(supplied, expected):
        raise HTTPException(status_code=403, detail="رمز تسليم الملف غير صالح.")
    with _engine().connect() as conn:
        job = conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job_id)).first()
    if not job:
        raise HTTPException(status_code=404, detail="طلب PowerPoint غير موجود.")
    if job.status not in ("queued", "running", "artifact_received"):
        raise HTTPException(status_code=409, detail="حالة الطلب لا تسمح باستلام ملف جديد.")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > _PPTX_MAX_ARTIFACT_BYTES:
            raise HTTPException(status_code=413, detail="حجم ملف PowerPoint تجاوز الحد المؤقت.")
    raw = bytes(body)
    report = _pptx_validate_artifact(raw)
    expires_at = time.monotonic() + _PPTX_ARTIFACT_TTL_SECONDS
    _PPTX_ARTIFACTS[job_id] = (raw, expires_at)
    asyncio.get_running_loop().call_later(_PPTX_ARTIFACT_TTL_SECONDS, _pptx_expire_memory_artifact, job_id, expires_at)
    await _pptx_update_job(job_id, status="artifact_received", progress=92,
        message="تم التحقق من ملف PowerPoint في الذاكرة المؤقتة؛ يجري تثبيت التسوية.",
        slides=report["slides"], media=report["media"], error=None)
    return {"accepted": True, "slides": report["slides"], "media": report["media"], "bytes": report["bytes"]}





async def _pptx_execute_job(job_id: str, row, key: str, payload: PowerPointGenerateRequest, session: str, hold, image_hold, callback_token: str):
    import wallet
    image_count = 0
    image_cost = 0.0
    initial_spent = float(row.spent_usd or 0.0)
    try:
        await _pptx_update_job(job_id, status="running", progress=3, message="يجري تحليل الدرس وإعداد مخطط الصور.")
        prompts, planner_cost = await _pptx_plan_images(key, payload)
        assets: list[tuple[bytes, str]] = []
        for index, image_prompt in enumerate(prompts):
            raw_image, mime, cost = await _pptx_generate_image(key, image_prompt)
            assets.append((raw_image, mime))
            image_count += 1
            image_cost += cost if cost > 0 else float(wallet.config()["rates"]["image"])
            await _pptx_update_job(job_id, progress=12 + int(4 * image_count),
                message=f"تم توليد الصورة التعليمية {image_count}/{PPTX_IMAGE_COUNT} بجودة 2K.")
        expires_at = time.monotonic() + _PPTX_ARTIFACT_TTL_SECONDS
        _PPTX_IMAGE_ASSETS[job_id] = (assets, expires_at)
        asyncio.get_running_loop().call_later(_PPTX_ARTIFACT_TTL_SECONDS,
            _pptx_expire_memory_artifact, job_id, expires_at)

        await _pptx_update_job(job_id, progress=35, message="اكتملت الصور؛ يجري بناء العرض التعليمي.")
        body = {"model": payload.model, "instructions": PPTX_SYSTEM_PROMPT.replace("{IMAGE_COUNT}", str(PPTX_IMAGE_COUNT)),
            "input": _pptx_prompt(payload, job_id, callback_token),
            "tools": [
                {"type": "openrouter:shell", "parameters": {"engine": "openrouter", "environment": {
                    "type": "container_auto", "network_policy": {"type": "allowlist",
                    "allowed_domains": ["registry.npmjs.org", "*.npmjs.org", "nabil-powerpoint-studio-lite.onrender.com"]}}}}
            ], "max_output_tokens": 12000, "store": False}
        async with httpx.AsyncClient(timeout=httpx.Timeout(900, connect=25)) as client:
            response = await client.post(BASE + "/responses",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                    "HTTP-Referer": "https://nabil-powerpoint-studio-lite.onrender.com",
                    "X-Title": "NABIL AI Professional PowerPoint Studio"}, json=body)
            response.raise_for_status()
            data = response.json()
        diagnostics = _pptx_diagnostics_v5_1(data, None, None)
        log.info("PowerPoint OpenRouter diagnostics: %s", json.dumps(diagnostics, ensure_ascii=False, separators=(",", ":")))
        if not diagnostics["shell_completed_ok"]:
            raise RuntimeError("لم يثبت اكتمال تنفيذ OpenRouter Shell بنجاح؛ راجع تشخيص المهمة.")
        _PPTX_IMAGE_ASSETS.pop(job_id, None)
        with _engine().connect() as conn:
            received = conn.execute(select(_pptx_jobs).where(
                _pptx_jobs.c.id == job_id, _pptx_jobs.c.code_id == row.id)).first()
        artifact = _PPTX_ARTIFACTS.get(job_id)
        if not received or received.status != "artifact_received" or not artifact:
            raise RuntimeError("لم يصل ملف PowerPoint إلى نقطة التسليم المؤقتة؛ لم يُحفظ أي ملف دائم.")
        report = _pptx_validate_artifact(artifact[0])
        if report["media"] < image_count or report["visual_slides"] < 2:
            raise RuntimeError("عدد الصور/الوسائط المضمّنة أقل من الصور التي وُلّدت؛ لا يُسلّم العرض.")
        shell_cost = float((data.get("usage") or {}).get("cost") or 0.0)
        actual_text = planner_cost + shell_cost
        if actual_text <= 0:
            await _refresh(row)
            refreshed = row_by_session(session)
            actual_total_key = max(0.0, float(refreshed.spent_usd or 0.0) - initial_spent) if refreshed else 0.0
            actual_text = max(0.0, actual_total_key - image_cost)
        actual = actual_text + image_cost
        await _pptx_update_job(job_id, status="finalizing", progress=96,
            message="اجتاز الملف فحص الجودة؛ يجري تثبيت الرصيد قبل التنزيل.",
            actual_cost_usd=actual, actual_image_cost_usd=image_cost, generated_images=image_count,
            slides=report["slides"], media=report["media"], error=None)
        with _engine().connect() as conn:
            saved = conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job_id)).first()
        await _pptx_finalize_job(saved, row)
    except Exception as exc:
        with _engine().connect() as conn:
            current = conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job_id)).first()
        if current and current.status == "finalizing":
            log.exception("PowerPoint job %s awaits idempotent settlement recovery", job_id)
            return
        _PPTX_ARTIFACTS.pop(job_id, None)
        _PPTX_IMAGE_ASSETS.pop(job_id, None)
        _PPTX_ARTIFACT_TOKENS.pop(job_id, None)
        if hold is not None:
            try:
                await wallet.settle(hold, False, provider="openrouter-code-key", model=payload.model)
            except Exception:
                log.exception("Could not release PowerPoint wallet hold for job %s", job_id)
        if image_hold is not None:
            try:
                if image_count:
                    await wallet.settle(image_hold, True, units=min(image_count, PPTX_IMAGE_COUNT),
                        real_cost=image_cost, key_cost=image_cost,
                        provider="openrouter-image-generation", model=PPTX_IMAGE_MODEL)
                else:
                    await wallet.settle(image_hold, False, provider="openrouter-image-generation", model=PPTX_IMAGE_MODEL)
            except Exception:
                log.exception("Could not settle image hold for PowerPoint job %s", job_id)
        log.exception("PowerPoint job %s failed", job_id)
        await _pptx_update_job(job_id, status="failed", progress=100,
            message="تعذّر إكمال العرض أو فشل فحص الجودة. لم يتم تسليم ملف.", error=str(exc)[:2000])



@router.post("/api/student/code/powerpoint/generate")
async def powerpoint_generate(payload: PowerPointGenerateRequest, request: Request, background_tasks: BackgroundTasks):
    import wallet
    if not payload.approved:
        raise HTTPException(status_code=400, detail="يجب الموافقة الصريحة على التكلفة أولاً.")
    row, key, _ = await _pptx_key_and_row(request, allow_exhausted=True)
    with _engine().connect() as conn:
        existing = conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.op_id == payload.op, _pptx_jobs.c.code_id == row.id)).first()
    if existing:
        return {"job_id": existing.id, "status": existing.status, "progress": existing.progress,
                "message": existing.message}
    if row.status != "active":
        raise HTTPException(status_code=402, detail=SPENT_UP)
    estimate = await _pptx_estimate_for(row, key, payload.model)
    if payload.approved_estimate_usd + 1e-9 < estimate["estimated_usd"]:
        raise HTTPException(status_code=409, detail={"changed":True,"message":"تغيّرت التكلفة التقديرية. أعد حسابها ووافق من جديد.","estimate":estimate})
    hold = await wallet.hold(row, "powerpoint", 1, payload.op, True)
    if hold.already:
        raise HTTPException(status_code=409, detail="هذا الطلب محجوز سابقاً؛ استعد المهمة نفسها بدلاً من إنشاء طلب جديد.")
    image_op = (payload.op + "-images")[:120]
    try:
        image_hold = await wallet.hold(row, "images", PPTX_IMAGE_COUNT, image_op, True)
    except Exception:
        await wallet.settle(hold, False, provider="openrouter-code-key", model=payload.model)
        raise
    if image_hold.already:
        await wallet.settle(hold, False, provider="openrouter-code-key", model=payload.model)
        raise HTTPException(status_code=409, detail="حجز الصور لهذا الطلب موجود مسبقاً؛ استعد المهمة نفسها.")
    job_id = secrets.token_urlsafe(24)
    callback_token = secrets.token_urlsafe(32)
    _PPTX_ARTIFACT_TOKENS[job_id] = callback_token
    now = _now()
    try:
        with _engine().begin() as conn:
            # Keep only operational/billing metadata. Never persist lesson title, subject,
            # grade, language, slide content, images, or PPTX bytes in the database.
            conn.execute(insert(_pptx_jobs).values(id=job_id, code_id=row.id, op_id=payload.op,
                status="queued", progress=1, message="تم تسجيل الطلب للتنفيذ المؤقت.",
                model=payload.model, created_at=now, updated_at=now))
    except Exception:
        # A concurrent retry may have inserted the unique op_id first. Never release
        # its reservation; return that existing job instead.
        with _engine().connect() as conn:
            raced = conn.execute(select(_pptx_jobs).where(
                _pptx_jobs.c.op_id == payload.op, _pptx_jobs.c.code_id == row.id)).first()
        if raced:
            return {"job_id": raced.id, "status": raced.status, "progress": raced.progress,
                    "message": raced.message}
        _PPTX_ARTIFACT_TOKENS.pop(job_id, None)
        await wallet.settle(hold, False, provider="openrouter-code-key", model=payload.model)
        await wallet.settle(image_hold, False, provider="openrouter-image-generation", model=PPTX_IMAGE_MODEL)
        raise
    background_tasks.add_task(_pptx_execute_job, job_id, row, key, payload,
                              request.headers.get("x-nabil-code-session", ""), hold, image_hold, callback_token)
    return {"job_id": job_id, "status": "queued", "progress": 1,
            "message": "تم تسجيل الطلب. أبقِ الاستوديو مفتوحاً حتى اكتمال العرض؛ الخدمة المجانية قد تدخل في السكون عند غياب الطلبات."}


@router.get("/api/student/code/powerpoint/jobs/{job_id}")
async def powerpoint_job_status(job_id: str, request: Request, background_tasks: BackgroundTasks):
    _pptx_cleanup_memory()
    row, _, _ = await _pptx_key_and_row(request, allow_exhausted=True)
    with _engine().connect() as conn:
        job = conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job_id, _pptx_jobs.c.code_id == row.id)).first()
    if not job:
        raise HTTPException(status_code=404, detail="المهمة غير موجودة لهذا الكود.")
    if job.status == "finalizing":
        try:
            job = await _pptx_finalize_job(job, row)
        except Exception:
            log.exception("PowerPoint job %s finalization recovery will retry on next status check", job_id)
            with _engine().connect() as conn:
                job = conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job_id, _pptx_jobs.c.code_id == row.id)).first()
    elif job.status in ("queued", "running", "artifact_received"):
        import wallet
        age = (_now() - (wallet._aware(job.updated_at) or _now())).total_seconds()
        if age > 1320:
            stale_hold = wallet.Hold(row.id, job.op_id, "powerpoint", 0.0)
            await wallet.settle(stale_hold, False, provider="job-recovery", model=job.model or "unknown")
            image_hold = wallet.Hold(row.id, (job.op_id + "-images")[:120], "images", 0.0)
            await wallet.settle(image_hold, False, provider="job-recovery", model=PPTX_IMAGE_MODEL)
            await _pptx_update_job(job_id, status="failed", progress=100,
                message="توقف التنفيذ قبل استلام الملف. لم يُسلّم عرض، وتم تحرير الحجز.",
                error="انقطع تنفيذ المهمة أو أُعيد تشغيل الخدمة؛ لم يتم تخزين ملف لاستعادته.")
            with _engine().connect() as conn:
                job = conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job_id, _pptx_jobs.c.code_id == row.id)).first()
    return {"job_id": job.id, "status": job.status, "progress": job.progress, "message": job.message,
            "slides": job.slides, "media": job.media, "charged_usd": job.charged_usd,
            "balance_left_usd": job.balance_left_usd, "balance_percent_left": job.balance_percent_left,
            "error": job.error, "download_attempts": int(job.download_attempts or 0)}



@router.get("/api/student/code/powerpoint/jobs/{job_id}/download")
async def powerpoint_job_download(job_id: str, request: Request):
    _pptx_cleanup_memory()
    row, _, _ = await _pptx_key_and_row(request, allow_exhausted=True)
    with _engine().connect() as conn:
        job = conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job_id, _pptx_jobs.c.code_id == row.id)).first()
    if not job:
        raise HTTPException(status_code=404, detail="المهمة غير موجودة لهذا الكود.")
    if job.status != "completed":
        raise HTTPException(status_code=409, detail="الملف لم يكتمل بعد.")
    artifact = _PPTX_ARTIFACTS.get(job_id)
    if not artifact:
        raise HTTPException(status_code=410, detail="انتهت مدة النسخة المؤقتة من الذاكرة. لا توجد مكتبة أو نسخة محفوظة لإعادة تنزيلها.")
    raw, _expires_at = artifact
    await _pptx_update_job(job_id, download_attempts=int(job.download_attempts or 0) + 1)
    return Response(content=raw, media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        headers={"Content-Disposition": 'attachment; filename="NABIL_AI_Professional_Lesson.pptx"',
            "Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache",
            "X-Nabil-Slides": str(job.slides or 0), "X-Nabil-Embedded-Media": str(job.media or 0),
            "X-Nabil-Charged-USD": f"{float(job.charged_usd or 0):.6f}",
            "X-Nabil-Balance-Left-USD": f"{float(job.balance_left_usd or 0):.6f}",
            "X-Nabil-Balance-Percent-Left": str(job.balance_percent_left or 0)})






@router.get("/powerpoint")
async def powerpoint_studio_page():
    """PowerPoint Studio shares the same origin as code activation, so it can use the active code session safely."""
    return FileResponse(Path(__file__).resolve().parent / "static" / "powerpoint.html")
