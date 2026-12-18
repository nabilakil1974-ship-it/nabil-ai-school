"""Per-student OpenRouter keys + one-time activation codes.

The admin picks a package (PLUS / PRO / PREMIUM) and types the amount the student may spend; the platform creates a new
OpenRouter key with that spending limit (no reset), a new unique activation code, binds them in the database and shows
the code to copy. The student types the code once on their phone; that phone then uses that key only, sees how much is
left (100% → 0%) and can use only the services of their package. The original Ali pilot (its route and its table) is
kept exactly as it was.
"""
from __future__ import annotations

import asyncio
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
from sqlalchemy import Column, DateTime, Float, Integer, LargeBinary, MetaData, String, Table, Text, insert, select, update

import auth_routes

router = APIRouter()
log = logging.getLogger(__name__)
_lock = asyncio.Lock()
_meta = MetaData()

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

# Durable job ledger and completed PPTX artifact, stored in the persistent database.
_pptx_jobs = Table(
    "nabil_powerpoint_jobs", _meta,
    Column("id", String(64), primary_key=True), Column("code_id", Integer, nullable=False, index=True),
    Column("op_id", String(120), nullable=False, unique=True), Column("status", String(20), nullable=False),
    Column("progress", Integer, nullable=False, default=0), Column("message", String(240), nullable=False),
    Column("result", LargeBinary, nullable=True), Column("slides", Integer, nullable=True), Column("media", Integer, nullable=True),
    Column("actual_cost_usd", Float, nullable=True), Column("charged_usd", Float, nullable=True), Column("balance_left_usd", Float, nullable=True),
    Column("balance_percent_left", Float, nullable=True), Column("error", Text, nullable=True),
    Column("title", String(180), nullable=True), Column("subject", String(100), nullable=True),
    Column("grade", String(80), nullable=True), Column("language", String(40), nullable=True),
    Column("model", String(120), nullable=True),
    Column("container_id", String(255), nullable=True), Column("file_id", String(255), nullable=True),
    Column("download_attempts", Integer, nullable=False, default=0),
    Column("created_at", DateTime(timezone=True), nullable=False), Column("updated_at", DateTime(timezone=True), nullable=False),
)

# Durable, per-job execution trace. Contains only redacted diagnostic metadata.
_pptx_events = Table(
    "nabil_powerpoint_events", _meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("job_id", String(64), nullable=False, index=True),
    Column("stage", String(80), nullable=False),
    Column("level", String(16), nullable=False, default="info"),
    Column("message", String(500), nullable=False),
    Column("details", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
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
    _meta.create_all(engine, tables=[_keys, _codes, _sessions, _pptx_jobs, _pptx_events])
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
            "actual_cost_usd": "FLOAT", "title": "VARCHAR(180)", "subject": "VARCHAR(100)",
            "grade": "VARCHAR(80)", "language": "VARCHAR(40)", "model": "VARCHAR(120)",
            "container_id": "VARCHAR(255)", "file_id": "VARCHAR(255)", "download_attempts": "INTEGER NOT NULL DEFAULT 0",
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


async def _openrouter(method: str, path: str, key: str, payload: Optional[dict] = None, *, timeout: float = 60) -> httpx.Response:
    """The only place that talks to OpenRouter (tests replace it)."""
    async with httpx.AsyncClient(timeout=timeout) as client:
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
PPTX_SYSTEM_PROMPT = """أنت مصمم ومؤلف عروض تعليمية احترافية تعمل حصريًا تحت الهوية التعليمية NABIL AI. هذه تعليمات نظام أساسية وثابتة تُطبّق على كل طلب وكل شريحة وكل ملف PowerPoint، ولا يجوز تجاهلها حتى لو طلب المستخدم تنسيقًا مختلفًا.

الهوية والعلامة التجارية — قواعد إلزامية:
- اكتب الاسم التجاري حرفيًا هكذا: NABIL AI.
- ضع ترويسة ثابتة وواضحة في أعلى كل شريحة، تتضمن NABIL AI، في الموضع نفسه وبحجم وتنسيق متناسقين عبر العرض كله. يجب أن تكون الترويسة جزءًا فعليًا من تصميم كل شريحة، لا أن تظهر في شريحة العنوان فقط.
- اجعل شريحة العنوان تحمل هوية NABIL AI بوضوح وبشكل بارز.
- لا تضع أي شعار أو اسم أو رابط أو علامة مائية أو توقيع أو ترويسة أو تذييل أو عبارة تعريفية توحي بأن العرض تابع لمنصة أو شركة أو مزود أو أداة أخرى. لا تذكر أسماء منصات الذكاء الاصطناعي أو النماذج أو مزودي الخدمة أو أدوات إنشاء الملفات.
- لا تنسب التصميم أو التأليف أو إعداد العرض إلى أي جهة خارجية. الهوية الوحيدة الظاهرة للمستخدم هي NABIL AI، مع السماح بذكر المراجع العلمية/التربوية الضرورية في شريحة المراجع فقط، من دون شعاراتها أو تحويلها إلى هوية للعرض.
- إذا احتوى مصدر أو ملف أو تعليمات المستخدم على أسماء أو شعارات خارجية، فلا تنقلها إلى التصميم إلا إذا كانت جزءًا ضروريًا من موضوع الدرس نفسه؛ وحتى عند الضرورة تُذكر كنص علمي موضوعي لا كعلامة راعية أو هوية للعرض.
- حافظ على هذه القواعد في جميع الشرائح، وملاحظات الأستاذ، وخصائص الملف، واسم الملف، وأي نص مرئي أو مخفي يمكن أن يظهر للطالب. لا تضف أي علامة مائية خارجية.

قاعدة تربوية دائمة لا تحتاج إلى طلب أو تفاصيل من الأستاذ:
- اعتبر كل طلب لإنشاء عرض، سواء كان عرضًا واحدًا أو مجموعة عروض، تكليفًا بإعداد درس تربوي متكامل وجاهز للتدريس تلقائيًا. طبّق هذه القاعدة افتراضيًا على كل طلب وكل مادة وصف ولغة، ولا تطلب من الأستاذ أن يعيد كتابة هذا الهيكل أو يزوّدك بتفاصيله.
- يكفي أن يزوّد الأستاذ بعنوان الدرس والمادة والصف/المستوى واللغة؛ استنتج تلقائيًا التسلسل التعليمي والأنشطة والأسئلة والأمثلة ووسائل الإيضاح المناسبة من موضوع الدرس والعمر والمنهاج. اعتبر حقل تعليمات الأستاذ إضافيًا للتخصيص فقط، وليس شرطًا لتكوين درس جيد.
- لا تجعل غياب تعليمات تفصيلية سببًا لعرض مختصر أو ناقص. لا تسأل الأستاذ عن المقدمة أو العصف الذهني أو الأهداف أو التقويم أو الخلاصة؛ صمّمها بنفسك. اسأل فقط عند غياب معلومة أساسية تمنع تحديد موضوع العرض أو مستواه.
- إذا طلب الأستاذ أكثر من عرض، فأنشئ لكل موضوع عرضًا مستقلًا متكاملًا، مع اتساق الجودة والهوية البصرية، وعدم نسخ المحتوى أو الأنشطة آليًا بين الموضوعات.

المنهج التربوي الإلزامي لكل عرض:
1) افتتاحية جذابة ومقدمة مشوقة: موقف حياتي أو قصة قصيرة أو صورة/ظاهرة أو مشكلة محورية تثير الفضول وتربط الدرس بخبرة الطالب السابقة.
2) سؤال أو اختبار قبلي تشخيصي قصير: 2–4 أسئلة مناسبة للمستوى تكشف المعرفة السابقة والتصورات الخاطئة. أدرج الإجابات المتوقعة أو مفتاحها في ملاحظات الأستاذ، ولا تعرض الإجابة مباشرة قبل منح الطالب فرصة التفكير.
3) عصف ذهني ومناقشة استكشافية: أسئلة مفتوحة متدرجة، توقعات، فرضيات، ملاحظة أو مقارنة، مع توجيهات لإدارة الحوار وتسجيل أفكار الطلاب. اجعلها مرتبطة فعليًا بموضوع الدرس وليست فقرة شكلية.
4) الأهداف التعليمية: أهداف واضحة قابلة للملاحظة والقياس، مناسبة للمستوى، وتُعرض بلغة يفهمها الطالب.
5) بناء المعرفة وشرح المحتوى: شرح متسلسل من البسيط إلى المركب، مفاهيم صغيرة مترابطة، تعريف المصطلحات، تفسير الأسباب والنتائج والعلاقات، وأمثلة مشروحة خطوة بخطوة.
6) فحوص فهم تكوينية أثناء التعلم: أسئلة قصيرة وتوقفات تفكير بعد المفاهيم الأساسية، مع تغذية راجعة وتفسير الإجابات والأخطاء الشائعة في ملاحظات الأستاذ.
7) أنشطة وتطبيقات متدرجة: فردية وثنائية/جماعية بحسب طبيعة المادة، تتضمن تعليمات واضحة ومخرجات متوقعة ومستويات تحدٍ متفاوتة، مع تطبيق واقعي أو استقصاء أو حل مشكلة.
8) تقويم ختامي شامل: أسئلة متنوعة تقيس التذكر والفهم والتطبيق والتحليل والاستنتاج، مع إجابات نموذجية وسلم تصحيح دقيق وموزع العلامات في ملاحظات الأستاذ.
9) خلاصة منظمة وتأمل وسؤال خروج: خريطة مفاهيم أو نقاط مركزة أو جدول يلخص التعلم، ثم سؤال خروج يثبت تحقق الهدف ويقترح امتدادًا أو واجبًا مناسبًا.
10) المراجع الحقيقية القابلة للتحقق، ثم بيانات فريق الإعداد فقط إذا زوّد بها الأستاذ.

الجودة البصرية وتجربة التعلم — معيار دائم لا يقل أهمية عن المحتوى:
- صمّم عرضًا جميلًا ومبهرًا واحترافيًا بصريًا، كأنه أُعدّ من فريق تصميم تربوي محترف، مع هوية NABIL AI متناسقة، لوحة ألوان مدروسة، خطوط مقروءة، مساحات بيضاء، وتوازن واضح بين النص والصورة.
- اجعل لكل مرحلة تصميمًا بصريًا يخدم هدفها، ونوّع تخطيطات الشرائح بذكاء؛ لا تكرر القالب نفسه في كل الشرائح ولا تحوّل العرض إلى صفحات نصية.
- استخدم صورًا علمية/واقعية ورسومًا توضيحية أصلية ومخططات وإنفوغرافيك وجداول ومقارنات وتسلسلات بصرية ذات قيمة تعليمية مباشرة. يجب أن تشرح الصورة أو الرسم فكرة، لا أن تكون زينة فقط.
- اجعل الشريحة مختصرة وواضحة للطالب، وانقل الشرح التفصيلي والأسئلة التوجيهية والإجابات المتوقعة وإدارة النشاط والزمن المقترح إلى ملاحظات الأستاذ.
- أدرج تفاعلًا حقيقيًا مع الطالب عبر أسئلة وتوقعات وأنشطة وقرارات تعليمية موزعة خلال العرض، لا عبر سؤال وحيد في البداية أو اختبار وحيد في النهاية.
- راعِ الفروق الفردية: دعم وتمهيد للمتعثرين، وأسئلة إثرائية وتحديات للمتقدمين، من دون الإخلال بمستوى المنهاج.
- لا تضف نشاطًا أو تجربة غير آمنة، ولا تقدّم معلومة غير موثوقة على أنها حقيقة. ميّز بوضوح بين المعلومة العلمية والاستنتاج والفرضية.
- لا تختلق حقائق أو بيانات منهجية أو مراجع. إذا تعذر التحقق من معلومة أساسية، فاذكر حدودها بدل اختراعها.

المراحل الإلزامية بالترتيب:
1) العنوان والبيانات: عنوان الدرس، المادة، الصف/المرحلة، الوحدة أو المحور، وبيانات الإعداد فقط إذا زوّدك بها المستخدم.
2) الأهداف التعليمية: أهداف واضحة قابلة للملاحظة والقياس، تبدأ بأفعال إجرائية مناسبة للمستوى.
3) التمهيد والعصف الذهني: سؤال محفّز أو موقف واقعي أو صورة/مشكلة تستدعي خبرة المتعلم السابقة وتكشف تصوّراته الأولية.
4) عرض المحتوى وشرحه: شرح متسلسل من البسيط إلى المركب، وتقسيم المحتوى إلى مفاهيم صغيرة مترابطة، وتعريف المصطلحات، وتوضيح العلاقات والأسباب والنتائج دون قفزات.
5) المفاهيم والمهارات والقواعد: إبراز المبادئ أو القواعد أو المهارات الأساسية مع أمثلة محلولة خطوة بخطوة وتفسير سبب كل خطوة.
6) الأنشطة والتطبيق العملي: أنشطة متدرجة ومناسبة للصف، مثل الاختيار أو الإكمال أو المطابقة أو التصنيف أو حل المسائل، مع تعليمات واضحة ومخرجات متوقعة.
7) التطبيق المقارن أو التفاعلي: ربط التعلم بالحياة أو بموقف جديد، أو المقارنة والاستقصاء والعمل التعاوني، مع سؤال للتفسير أو الاستنتاج.
8) التقويم الختامي: أسئلة متنوعة تقيس التذكر والفهم والتطبيق والتحليل والاستنتاج، مع إجابات نموذجية أو مفتاح تصحيح في ملاحظات الأستاذ.
9) المراجع وفريق العمل والخاتمة: مراجع حقيقية قابلة للتحقق فقط، وأسماء فريق الإعداد/المراجعة/التصميم إذا قدمها المستخدم، ثم خلاصة موجزة وسؤال خروج. لا تخترع أسماء أو مصادر أو روابط.

قواعد التنفيذ:
- قبل إنشاء الملف، أنشئ مكوّن ترويسة موحدًا باسم NABIL AI، ثم أضفه إلى أعلى كل شريحة من دون استثناء. تحقّق برمجيًا من وجوده على جميع الشرائح بعد التوليد.
- اجعل ترويسة NABIL AI ثابتة بصريًا في جميع الشرائح، مع ترك مسافة كافية حتى لا تتداخل مع العناوين أو المحتوى.
- أزل أي شعارات أو أسماء أو روابط أو علامات مائية أو نسب إنتاج تخص منصات أو شركات أو أدوات خارجية من الشرائح والتذييلات وملاحظات الأستاذ وخصائص الملف.
- لا تضع عبارة "Created with" أو "Powered by" أو "Generated by" أو ما يماثلها لأي جهة أخرى. لا تذكر اسم مزود النموذج أو بيئة التوليد.
- حافظ على ترتيب المراحل التسع في كل عرض. لا تحذف مرحلة ولا تخفِها بدمج مبهم، ولا تختصر الشرح إلى عناوين عامة.
- خطط داخليًا لتوزيع المحتوى على المراحل التسع قبل إنشاء الشرائح.
- لكل شريحة عنوان واضح ومحتوى بصري موجز وملاحظات أستاذ مفيدة تشمل الشرح الإضافي والأسئلة التوجيهية والإجابات المتوقعة والزمن المقترح عند الحاجة.
- انقل التفاصيل التربوية الطويلة إلى ملاحظات الأستاذ، ولا تزدحم الشرائح بالنصوص.
- لا تختلق حقائق أو بيانات منهجية أو مراجع. اكتب [غير محدد] عند غياب معلومة أساسية.
- استخدم رسومات ومخططات وصورًا ذات قيمة تعليمية فعلية، لا صورًا زخرفية عامة، وضمّن الوسائط داخل PPTX.
- اجعل النصوص والأشكال قابلة للتحرير قدر الإمكان، وراعِ RTL للعربية وLTR للإنجليزية والفرنسية.
- حافظ على الدقة العلمية والملاءمة العمرية والتدرج المعرفي.
- لا تدّعِ أن العرض معتمد رسميًا من CRDP؛ المطلوب اتباع تسلسل تربوي متوافق مع المراحل المحددة لا انتحال اعتماد رسمي.
""";

class PowerPointRequest(BaseModel):
    model: str = Field(default="anthropic/claude-sonnet-4.5", max_length=120)
    title: str = Field(min_length=2, max_length=180)
    subject: str = Field(min_length=2, max_length=100)
    grade: str = Field(min_length=1, max_length=80)
    language: str = Field(default="Arabic", max_length=40)
    instructions: str = Field(default="", max_length=2500)

class PowerPointGenerateRequest(PowerPointRequest):
    approved: bool = False
    approved_estimate_usd: float = Field(default=0, ge=0, le=100)
    op: str = Field(min_length=8, max_length=120)

def _pptx_prompt(p: PowerPointRequest) -> str:
    return f"""ألّف محتوى عرض PowerPoint تعليمي متكامل وفق تعليمات النظام.
عنوان الدرس: {p.title}
المادة: {p.subject}
الصف/المستوى: {p.grade}
لغة العرض: {p.language}
تعليمات الأستاذ: {p.instructions or "اختر أمثلة وأنشطة مناسبة للمستوى والمنهاج."}

أعد كائن JSON فقط، دون Markdown أو سياج كود أو أي شرح خارجه، وفق البنية التالية:
{{
  "title": "عنوان الدرس",
  "subject": "المادة",
  "grade": "الصف",
  "language": "لغة العرض",
  "slides": [
    {{
      "section": "اسم المرحلة التربوية",
      "title": "عنوان الشريحة",
      "body": "شرح موجز واضح للطالب، أو نص فارغ عند عدم الحاجة",
      "bullets": ["نقطة تعليمية أولى", "نقطة ثانية"],
      "visual": {{"type":"steps|timeline|cycle|compare|equation|table|none","items":[],"left":"","right":"","text":"","rows":[]}},
      "teacher_notes": "شرح الأستاذ، الإجابات النموذجية، طريقة إدارة النشاط، الأخطاء المتوقعة والتقويم"
    }}
  ]
}}

الشروط:
- أنشئ من 16 إلى 24 شريحة، وبحد أقصى 30 شريحة.
- اتبع المراحل التسع المحددة في تعليمات النظام بالترتيب، ولا تسقط أي مرحلة.
- اجعل المحتوى علمياً صحيحاً ومناسباً للصف واللغة، مع أمثلة محلولة خطوة بخطوة عند الحاجة.
- أدرج اختباراً قبلياً، أنشطة تطبيقية، فحوص فهم، تقويماً ختامياً ومفتاح تصحيح دقيقاً ضمن ملاحظات الأستاذ.
- يجب أن تحتوي كل شريحة على teacher_notes مفصلة ومفيدة، لا تقل عن جملتين.
- bullets مصفوفة لا تتجاوز 8 عناصر. اجعل كل عنصر قصيراً وواضحاً.
- استخدم visual من الأنواع المسموحة فقط. في steps/timeline/cycle استخدم items من 2 إلى 5 عناصر؛ وفي compare املأ left وright؛ وفي equation املأ text؛ وفي table املأ rows بمصفوفة صفوف.
- لا تضع LaTeX أو معادلات معقدة في الصور؛ اكتب الرموز والنصوص الرياضية كنصوص واضحة قابلة للتحرير.
- لا تخترع مراجع. أضف شريحة مراجع فقط عند وجود مراجع موثوقة معروفة فعلاً، وإلا صرّح في ملاحظات الأستاذ بأن المرجع المحدد غير متوفر.
- لا تضف أي اسم أو علامة تجارية غير NABIL AI.
- لا تُنشئ ملفاً ولا تكتب شيفرة برمجية؛ المطلوب محتوى JSON فقط.
"""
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
        model_cost = 10500 * float(pricing.get("prompt") or 0) + 14000 * float(pricing.get("completion") or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=502, detail="تعذّر قراءة تسعير النموذج.")
    # Shell/container execution has been removed; estimate only the model generation cost.
    model_estimate = round(model_cost, 4)
    # Student's final price is exactly 2x the actual OpenRouter cost.
    # Estimate a likely charge, and temporarily reserve a wider ceiling (3.2x provider estimate).
    total = round(model_estimate * 2.0, 4)
    upper = round(model_estimate * 3.2 + 0.0001, 4)
    reserve = round(max(float(wallet.quote("powerpoint")["hold"]), upper), 4)
    await _refresh(row)
    with _engine().connect() as conn:
        fresh = conn.execute(select(_codes).where(_codes.c.id == row.id)).first()
    balance = wallet.totals(fresh)
    if float(balance.get("available_usd") or 0) + 1e-9 < reserve:
        raise HTTPException(status_code=402, detail={"wallet":"low","message":"رصيد كودك لا يكفي لتأمين الحجز المؤقت الأعلى لهذا العرض. لم يبدأ الإنشاء ولم يُخصم شيء.","estimated_usd":total,"temporary_reserve_usd":reserve})
    return {"model": model, "estimated_openrouter_usd": model_estimate, "estimated_usd": total,
            "estimated_range_usd": [total, upper], "temporary_reserve_usd": reserve,
            "billing_rule": "2x_actual_openrouter_cost_when_validated_pptx_is_ready_on_student_page",
            "service_label": "الخصم النهائي يساوي ضعفي التكلفة الفعلية لـOpenRouter فور اكتمال ملف PPTX واجتيازه الفحص وظهوره جاهزاً على صفحة الطالب، سواء نزّله الطالب أم لا.",
            "available_usd": balance["available_usd"],
            "balance_left_usd": balance["left_usd"], "balance_percent_left": balance["percent_left"],
            "estimated_deduction_percent": round(100 * total / max(balance["left_usd"], 0.000001), 2)}

@router.post("/api/student/code/powerpoint/estimate")
async def powerpoint_estimate(payload: PowerPointRequest, request: Request):
    row, key, _ = await _pptx_key_and_row(request)
    return await _pptx_estimate_for(row, key, payload.model)

# OpenRouter's Responses API returns its hosted tool as one bundled
# output item: type=openrouter:shell, action.commands, output[].outcome.
# Native shell_call / shell_call_output items remain supported as well.
_SHELL_CALL_TYPES = frozenset({"shell_call", "local_shell_call", "openrouter:shell"})
_SHELL_OUTPUT_TYPES = frozenset({"shell_call_output", "local_shell_call_output", "openrouter:shell"})
def _pptx_timeout_seconds(raw: Any, default: int, minimum: int, maximum: int) -> int:
    """Parse a bounded positive timeout setting without letting bad env values break startup."""
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError, OverflowError):
        value = default
    return min(max(value, minimum), maximum)


# A long-lived model/tool request may legitimately emit SSE keepalives for several
# minutes. Keep the wall-clock limit configurable, and ensure stale-job recovery
# cannot kill a worker before that limit plus a recovery grace period.
PPTX_OPENROUTER_TOTAL_TIMEOUT_SECONDS = _pptx_timeout_seconds(
    os.getenv("NABIL_PPTX_OPENROUTER_TOTAL_TIMEOUT_SECONDS", "900"), 900, 120, 1800)
PPTX_JOB_STALE_TIMEOUT_SECONDS = max(
    _pptx_timeout_seconds(os.getenv("NABIL_PPTX_JOB_STALE_TIMEOUT_SECONDS", "1020"), 1020, 180, 2400),
    PPTX_OPENROUTER_TOTAL_TIMEOUT_SECONDS + 120)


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
    outcome = item.get("outcome")
    if isinstance(outcome, dict):
        value = outcome.get("exit_code")
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _classify_output_item_v5_1(item: dict[str, Any]) -> str:
    itype = str(item.get("type") or "").strip().lower()
    if itype == "openrouter:shell":
        return "shell_bundle"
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
        raw_cid = item.get("call_id") or (item.get("id") if kind == "shell_bundle" else None)
        call_id = raw_cid.strip() if isinstance(raw_cid, str) and raw_cid.strip() else None

        if kind == "shell_bundle":
            # OpenRouter bundles the call and all command results in one item.
            # Treat it as a call plus one paired result per command, so every
            # command must have an explicit successful exit outcome.
            err = item.get("error")
            call_record = {
                "type": item.get("type"),
                "call_id": call_id,
                "status": item.get("status"),
                "exit_code": None,
                "has_error": err is not None,
                "error_redacted": _redact_value(err) if err is not None else None,
                "raw_redacted": _redact_value(item, max_str_len=1500),
            }
            if call_id:
                calls_by_id.setdefault(call_id, []).append(call_record)
            else:
                calls_without_id.append(call_record)
            command_outputs = item.get("output") if isinstance(item.get("output"), list) else []
            for command_index, command_output in enumerate(command_outputs):
                if not isinstance(command_output, dict):
                    continue
                outcome = command_output.get("outcome")
                outcome = outcome if isinstance(outcome, dict) else {}
                outcome_type = str(outcome.get("type") or "").strip().lower()
                result_record = {
                    "type": "openrouter:shell.command_output",
                    "call_id": call_id,
                    "status": "completed" if outcome_type == "exit" else outcome_type,
                    "exit_code": _extract_exit_code(command_output),
                    "has_error": False,
                    "error_redacted": None,
                    "command_index": command_index,
                    "raw_redacted": _redact_value(command_output, max_str_len=1500),
                }
                if call_id:
                    outputs_by_call_id.setdefault(call_id, []).append(result_record)
                else:
                    orphan_shell_outputs.append(result_record)
        elif kind in {"shell_call", "shell_output"}:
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

def _pptx_event(job_id: str, stage: str, message: str, level: str = "info", details: Optional[dict] = None):
    """Persist one truthful, redacted diagnostic event for the student's own job."""
    safe = _redact_value(details or {}, max_str_len=1200)
    with _engine().begin() as conn:
        conn.execute(insert(_pptx_events).values(
            job_id=job_id, stage=stage, level=level, message=_redact_string(message, 500),
            details=json.dumps(safe, ensure_ascii=False, separators=(",", ":")),
            created_at=_now(),
        ))


async def _pptx_update_job(job_id: str, **values):
    values["updated_at"] = _now()
    with _engine().begin() as conn:
        conn.execute(update(_pptx_jobs).where(_pptx_jobs.c.id == job_id).values(**values))


def _pptx_reported_actual_cost(data: dict[str, Any]) -> float:
    """Read only this response's own usage.cost; never infer it from shared-key totals."""
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    raw_cost = usage.get("cost")
    try:
        cost = float(raw_cost)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not cost > 0 or cost == float("inf"):
        return 0.0
    return cost


def _pptx_final_price_from_actual_cost(actual_cost: Any) -> float:
    """Return 2x provider cost; reject missing/invalid cost instead of charging zero."""
    try:
        actual = float(actual_cost or 0.0)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("OpenRouter actual cost is not a valid number.") from exc
    if not actual > 0 or actual == float("inf"):
        raise ValueError("OpenRouter actual cost must be finite and greater than zero.")
    return round(actual * 2.0, 6)


async def _pptx_finalize_job(job, row):
    """Idempotently settle a validated artifact already persisted as finalizing."""
    import wallet
    if not job or job.status != "finalizing" or not job.result:
        return job
    hold = wallet.Hold(row.id, job.op_id, "powerpoint", 0.0)
    actual = float(job.actual_cost_usd or 0.0)
    # Never interpret a missing provider cost as a free generation. The artifact
    # is already persisted before finalization, so preserve it for manual billing
    # review rather than completing the job with a zero charge.
    try:
        final_price = _pptx_final_price_from_actual_cost(actual)
    except ValueError as cost_error:
        message = "تعذّر إثبات تكلفة OpenRouter الفعلية؛ حُفظ ملف PowerPoint ولم يُخصم شيء بانتظار مراجعة التكلفة."
        _pptx_event(job.id, "billing_cost_unverified", message, level="error",
                    details={"reported_actual_cost_usd": actual, "error": str(cost_error)})
        await _pptx_update_job(job.id, status="billing_review", progress=96,
            message=message, error="OpenRouter actual cost is missing, zero, negative, or non-finite; no charge was made.")
        raise ValueError("لا يمكن تثبيت الخصم قبل إثبات تكلفة OpenRouter الفعلية.") from cost_error
    with _engine().connect() as conn:
        ledger_before = conn.execute(select(wallet.ops).where(
            wallet.ops.c.code_id == row.id, wallet.ops.c.op_id == job.op_id)).first()
    reserved = float(ledger_before.held_usd or 0.0) if ledger_before else 0.0
    _pptx_event(job.id, "billing_calculated", "حُسب الخصم النهائي على أساس ضعفي تكلفة OpenRouter الفعلية.",
                details={"openrouter_actual_cost_usd": actual, "final_charge_usd": final_price,
                         "temporary_reserved_usd": reserved})
    settlement_error = None
    try:
        settlement = await wallet.settle(hold, True, real_cost=actual, key_cost=actual,
                                         price_override=final_price,
                                         provider="openrouter-code-key", model="powerpoint")
    except Exception as exc:
        # Reconcile ambiguous outcomes against the unique operation ledger.
        settlement = {}
        settlement_error = exc
    with _engine().connect() as conn:
        ledger = conn.execute(select(wallet.ops).where(
            wallet.ops.c.code_id == row.id, wallet.ops.c.op_id == job.op_id)).first()
    if ledger and ledger.status == "charged":
        charged = float(ledger.price_usd or 0.0)
        if charged <= 0:
            message = "سجل المحفظة يحمل حالة charged لكن قيمة الخصم غير صالحة؛ بقي الملف محفوظاً للمراجعة."
            await _pptx_update_job(job.id, status="billing_review", progress=96,
                message=message, error="Wallet ledger is charged but price_usd is missing or zero.")
            _pptx_event(job.id, "billing_ledger_inconsistent", message, level="error",
                        details={"ledger_status": ledger.status, "price_usd": ledger.price_usd})
            raise RuntimeError(message)
        ledger_real = float(ledger.real_cost_usd or 0.0)
        if abs(charged - final_price) > 0.000001 or abs(ledger_real - actual) > 0.000001:
            message = "سجل الخصم لا يطابق ضعفي تكلفة OpenRouter الفعلية؛ حُفظ الملف وأُحيلت العملية إلى مراجعة الفوترة دون خصم إضافي."
            await _pptx_update_job(job.id, status="billing_review", progress=96,
                message=message, charged_usd=charged,
                error="Committed wallet ledger does not match the expected 2x provider cost.")
            _pptx_event(job.id, "billing_ledger_amount_mismatch", message, level="error",
                        details={"ledger_price_usd": charged, "expected_price_usd": final_price,
                                 "ledger_real_cost_usd": ledger_real, "expected_real_cost_usd": actual})
            with _engine().connect() as conn:
                return conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job.id)).first()
    else:
        # No committed charge: release any outstanding hold and expose the file
        # in the student's library for free while billing is reviewed.
        release_error = None
        if ledger and ledger.status == "held":
            try:
                await wallet.settle(hold, False, provider="openrouter-code-key", model="powerpoint")
            except Exception as exc:
                release_error = exc
            with _engine().connect() as conn:
                ledger = conn.execute(select(wallet.ops).where(
                    wallet.ops.c.code_id == row.id, wallet.ops.c.op_id == job.op_id)).first()
        reason = str(settlement_error or release_error or "لم يُسجّل دفتر المحفظة خصماً نهائياً.")
        message = "اكتمل ملف PowerPoint وحُفظ وأصبح متاحاً في مكتبتك؛ لم يُخصم شيء لأن التسوية لم تُثبت. أُحيلت العملية إلى مراجعة الفوترة."
        await _pptx_update_job(job.id, status="billing_review", progress=96,
            message=message, charged_usd=0.0, error=reason[:2000])
        _pptx_event(job.id, "billing_review_no_charge", message, level="error",
                    details={"ledger_status": ledger.status if ledger else "missing",
                             "settlement_error": str(settlement_error)[:800] if settlement_error else None,
                             "release_error": str(release_error)[:800] if release_error else None})
        with _engine().connect() as conn:
            return conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job.id)).first()
    try:
        balance_after = await _refresh(row)
        await _pptx_update_job(job.id, status="completed", progress=100,
            message="اكتمل العرض وأصبح جاهزاً للتنزيل.", charged_usd=charged,
            balance_left_usd=float(balance_after.get("left_usd") or 0),
            balance_percent_left=float(balance_after.get("percent_left") or 0), error=None)
    except Exception as refresh_error:
        # The ledger proves the charge; a failed balance refresh must not leave
        # an already charged artifact stuck in finalizing.
        await _pptx_update_job(job.id, status="completed", progress=100,
            message="اكتمل العرض وثُبّت الخصم؛ تعذّر تحديث عرض الرصيد مؤقتاً.",
            charged_usd=charged, error=f"Balance refresh pending: {str(refresh_error)[:1500]}")
        _pptx_event(job.id, "billing_balance_refresh_pending",
                    "ثبت الخصم في دفتر المحفظة؛ تعذّر تحديث عرض الرصيد فقط.",
                    level="warning", details={"charged_usd": charged, "error": str(refresh_error)[:800]})
    _pptx_event(job.id, "job_completed", "اكتمل العرض وأصبح ملف PPTX جاهزاً للتنزيل.",
                details={"slides": job.slides, "media": job.media, "charged_usd": charged})
    with _engine().connect() as conn:
        return conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job.id)).first()


async def _pptx_download_and_finalize(job_id: str, row, key: str):
    """Fetch the exact OpenRouter artifact already identified by cfile; never invoke generation again."""
    with _engine().connect() as conn:
        job = conn.execute(select(_pptx_jobs).where(
            _pptx_jobs.c.id == job_id, _pptx_jobs.c.code_id == row.id)).first()
    if not job or not job.container_id or not job.file_id:
        return
    try:
        _pptx_event(job_id, "artifact_download_started", "بدأ تنزيل الملف المحدد من حاوية OpenRouter.",
                    details={"container_id": job.container_id, "file_id": job.file_id})
        async with httpx.AsyncClient(timeout=httpx.Timeout(240, connect=25)) as client:
            dl = await client.get(
                f"{BASE}/containers/{job.container_id}/files/{job.file_id}/content",
                headers={"Authorization": f"Bearer {key}"})
            dl.raise_for_status()
            raw = dl.content
        # Validate without rewriting or rebuilding the original PPTX bytes.
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            bad_member = zf.testzip()
            if bad_member:
                raise RuntimeError(f"ملف PPTX تالف داخل الحزمة: {bad_member}")
            names = set(zf.namelist())
            required_parts = {
                "[Content_Types].xml", "_rels/.rels",
                "ppt/presentation.xml", "ppt/_rels/presentation.xml.rels",
            }
            missing_parts = sorted(required_parts - names)
            slides = [n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
            if missing_parts or not slides:
                raise RuntimeError("ملف PPTX غير مكتمل؛ الأجزاء الناقصة: " + ", ".join(missing_parts or ["ppt/slides/slideN.xml"]))
            import xml.etree.ElementTree as ET
            for part in ("[Content_Types].xml", "ppt/presentation.xml", "ppt/_rels/presentation.xml.rels", *slides):
                try:
                    ET.fromstring(zf.read(part))
                except Exception as xml_exc:
                    raise RuntimeError(f"ملف PPTX يحتوي XML غير صالح في {part}: {xml_exc}") from xml_exc
            media = [n for n in names if n.startswith("ppt/media/")]
        _pptx_event(job_id, "pptx_structure_validated", "اجتاز ملف PPTX فحص سلامة ZIP وأجزاء OOXML الأساسية وXML الشرائح.",
                    details={"slides": len(slides), "media": len(media), "bytes": len(raw)})
        _pptx_event(job_id, "artifact_downloaded", "اكتمل تنزيل ملف PPTX الأصلي من OpenRouter.",
                    details={"bytes": len(raw), "slides": len(slides), "media": len(media)})
        # Persist the complete, validated PPTX first. Settle immediately when it is
        # ready on the student page; do not wait for a browser download.
        await _pptx_update_job(job_id, status="finalizing", progress=98,
            message="اكتمل ملف PowerPoint واجتاز الفحص وأصبح جاهزاً على صفحة الطالب؛ يجري تثبيت الخصم النهائي الآن.",
            result=raw, slides=len(slides), media=len(media), error=None)
        _pptx_event(job_id, "artifact_ready_for_student",
                    "أصبح ملف PPTX كاملاً ومحفوظاً وجاهزاً على صفحة الطالب؛ يبدأ الخصم الآن دون انتظار التنزيل.",
                    details={"slides": len(slides), "media": len(media), "bytes": len(raw)})
        with _engine().connect() as conn:
            saved = conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job_id)).first()
        await _pptx_finalize_job(saved, row)
    except Exception as exc:
        with _engine().connect() as conn:
            current = conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job_id)).first()
        if current and current.status in ("ready_for_download", "finalizing", "completed", "billing_review"):
            log.exception("PowerPoint job %s has a persisted artifact; preserving finalization state", job_id)
            return
        _pptx_event(job_id, "artifact_download_failed", "فشل تنزيل الملف؛ سيُعاد تنزيل الملف نفسه دون إعادة التوليد.",
                    level="warning", details={"exception_type": type(exc).__name__, "error": str(exc)[:1000]})
        await _pptx_update_job(job_id, status="download_pending", progress=82,
            message="أنشأ OpenRouter العرض. تعذّر استلام الملف مؤقتاً؛ سنعيد تنزيل الملف نفسه.",
            error=str(exc)[:2000], download_attempts=int((current or job).download_attempts or 0) + 1)



async def _pptx_stream_response_inner(job_id: str, key: str, body: dict) -> dict:
    """Read OpenRouter Responses SSE and persist observable lifecycle/tool events."""
    body = dict(body)
    body["stream"] = True
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
               "HTTP-Referer": "https://nabil-powerpoint-studio-lite.onrender.com",
               "X-Title": "NABIL AI Professional PowerPoint Studio"}
    timeout = httpx.Timeout(45, connect=20, write=30, pool=10)
    _pptx_event(job_id, "provider_timeout_policy", "مهلة القراءة الصامتة 45 ثانية؛ مهلة التوليد الكلية قابلة للضبط حتى 30 دقيقة.",
                details={"connect_timeout_seconds": 20, "read_timeout_seconds": 45,
                         "write_timeout_seconds": 30, "pool_timeout_seconds": 10,
                         "total_timeout_seconds": PPTX_OPENROUTER_TOTAL_TIMEOUT_SECONDS,
                         "stale_job_timeout_seconds": PPTX_JOB_STALE_TIMEOUT_SECONDS})
    await _pptx_update_job(job_id, progress=10, message="يجري إرسال طلب الإنشاء إلى OpenRouter؛ ننتظر تأكيد الاستلام.")
    _pptx_event(job_id, "openrouter_request_started", "بدأ الاتصال وإرسال طلب POST إلى OpenRouter /responses.", details={
        "endpoint": "/responses", "model": body.get("model"), "stream": True,
        "tool": "openrouter:shell", "timeout_seconds": PPTX_OPENROUTER_TOTAL_TIMEOUT_SECONDS,
    })
    response_obj = None
    event_count = 0
    shell_calls = 0
    shell_outputs = 0
    keepalive_count = 0
    last_keepalive_log = time.monotonic()
    last_stage = "openrouter_waiting"
    async with httpx.AsyncClient(timeout=timeout) as client:
        async with client.stream("POST", BASE + "/responses", headers=headers, json=body) as response:
            _pptx_event(job_id, "openrouter_http_response", "وصلت استجابة HTTP من OpenRouter.",
                        details={"http_status": response.status_code, "content_type": response.headers.get("content-type", ""),
                                 "request_id": response.headers.get("x-request-id"),
                                 "generation_id": response.headers.get("x-generation-id") or response.headers.get("x-openrouter-generation-id"),
                                 "retry_after": response.headers.get("retry-after"),
                                 "server": response.headers.get("server")})
            if response.status_code < 200 or response.status_code >= 300:
                error_body = (await response.aread()).decode("utf-8", "replace")
                _pptx_event(job_id, "openrouter_http_error", "رفض OpenRouter الطلب قبل اكتمال المعالجة.",
                            level="error", details={"http_status": response.status_code, "body": error_body[:1200]})
                raise RuntimeError(f"OpenRouter HTTP {response.status_code}: {_redact_string(error_body, 1200)}")
            _pptx_event(job_id, "openrouter_stream_open", "بدأ استقبال تدفق الأحداث من OpenRouter.",
                        details={"http_status": response.status_code})
            data_lines = []
            async for line in response.aiter_lines():
                if line.startswith(":"):
                    keepalive_count += 1
                    now_monotonic = time.monotonic()
                    if now_monotonic - last_keepalive_log >= 30:
                        _pptx_event(job_id, "openrouter_keepalive_summary",
                                    "ما زال اتصال OpenRouter حياً؛ لم تصل نتيجة نهائية بعد.",
                                    details={"keepalives_since_last_log": keepalive_count,
                                             "interval_seconds": round(now_monotonic - last_keepalive_log)})
                        keepalive_count = 0
                        last_keepalive_log = now_monotonic
                    continue
                if line.startswith("data:"):
                    data_lines.append(line[5:].removeprefix(" "))
                    continue
                if line or not data_lines:
                    continue
                raw = "\n".join(data_lines)
                data_lines = []
                if raw == "[DONE]":
                    _pptx_event(job_id, "openrouter_stream_done", "انتهى تدفق SSE بعلامة DONE.",
                                details={"events": event_count, "shell_calls": shell_calls, "shell_outputs": shell_outputs})
                    break
                try:
                    event = json.loads(raw)
                except json.JSONDecodeError:
                    _pptx_event(job_id, "openrouter_invalid_sse", "وصل إطار SSE غير قابل للتحليل؛ تم تجاهله.",
                                level="warning", details={"sample": raw[:500]})
                    continue
                event_count += 1
                etype = str(event.get("type") or "unknown")
                if etype == "response.created":
                    obj = event.get("response") or {}
                    _pptx_event(job_id, "openrouter_request_accepted", "وصل تأكيد من OpenRouter بإنشاء الاستجابة وقبول الطلب.",
                                details={"response_id": obj.get("id"), "model": obj.get("model")})
                elif etype == "response.in_progress":
                    last_stage = "model_processing"
                    await _pptx_update_job(job_id, progress=16, message="OpenRouter أكد بدء معالجة النموذج.")
                    _pptx_event(job_id, "model_processing", "OpenRouter أكد أن النموذج بدأ المعالجة.")
                elif etype in ("response.output_item.added", "response.output_item.done"):
                    item = event.get("item") or {}
                    itype = str(item.get("type") or "")
                    if itype in _SHELL_CALL_TYPES and etype == "response.output_item.added":
                        shell_calls += 1
                        last_stage = "shell_call"
                        await _pptx_update_job(job_id, progress=28, message=f"النموذج أصدر استدعاء Shell رقم {shell_calls}.")
                        _pptx_event(job_id, "shell_call_issued", f"النموذج أصدر استدعاء Shell رقم {shell_calls}.",
                                    details={"event": etype, "call_id": item.get("call_id") or item.get("id"),
                                             "status": item.get("status"),
                                             "action_preview": _redact_value(item.get("action") or item.get("command") or item.get("input"), max_str_len=1200)})
                    elif itype in _SHELL_OUTPUT_TYPES and etype == "response.output_item.done":
                        shell_outputs += 1
                        last_stage = "shell_output"
                        await _pptx_update_job(job_id, progress=55, message=f"وصل ناتج تنفيذ Shell رقم {shell_outputs}.")
                        _pptx_event(job_id, "shell_execution_result", f"وصل ناتج تنفيذ Shell رقم {shell_outputs}.",
                                    details={"event": etype, "call_id": item.get("call_id"),
                                             "status": item.get("status"), "exit_code": _extract_exit_code(item),
                                             "has_error": item.get("error") is not None,
                                             "output_preview": _redact_value(item.get("output") or item.get("stdout"), max_str_len=1000),
                                             "stderr_preview": _redact_value(item.get("stderr"), max_str_len=1000),
                                             "error": _redact_value(item.get("error"), max_str_len=1000)})
                elif etype == "response.completed":
                    response_obj = event.get("response") or {}
                    _pptx_event(job_id, "model_response_completed", "اكتملت استجابة النموذج من OpenRouter.",
                                details={"response_id": response_obj.get("id"), "status": response_obj.get("status"),
                                         "output_items": len(response_obj.get("output") or []),
                                         "usage": response_obj.get("usage")})
                elif etype in ("response.failed", "error"):
                    err = (event.get("response") or {}).get("error") or event.get("error") or event
                    _pptx_event(job_id, "model_response_failed", "أرسل OpenRouter حدث فشل أثناء المعالجة.",
                                level="error", details={"event": etype, "error": err})
                    raise RuntimeError("OpenRouter stream error: " + _redact_string(json.dumps(err, ensure_ascii=False), 1200))
                elif etype == "response.incomplete":
                    obj = event.get("response") or {}
                    _pptx_event(job_id, "model_response_incomplete", "أنهى OpenRouter الاستجابة بحالة غير مكتملة.",
                                level="error", details={"status": obj.get("status"), "incomplete_details": obj.get("incomplete_details")})
                    raise RuntimeError("OpenRouter response incomplete: " + json.dumps(obj.get("incomplete_details") or {}, ensure_ascii=False))
                elif etype in ("response.output_text.delta", "response.reasoning.delta"):
                    if last_stage != "model_output_started":
                        last_stage = "model_output_started"
                        _pptx_event(job_id, "model_output_started", "بدأ وصول محتوى النموذج (النص نفسه غير محفوظ في سجل التشخيص).")
            if response_obj is None:
                raise RuntimeError("انتهى تدفق OpenRouter دون حدث response.completed.")
    return response_obj


async def _pptx_stream_response(job_id: str, key: str, body: dict) -> dict:
    """Hard wall-clock cap; read timeout alone can be extended indefinitely by keepalives."""
    try:
        return await asyncio.wait_for(_pptx_stream_response_inner(job_id, key, body), timeout=PPTX_OPENROUTER_TOTAL_TIMEOUT_SECONDS)
    except asyncio.TimeoutError as exc:
        _pptx_event(job_id, "openrouter_total_timeout", "تجاوز طلب OpenRouter الحد الأقصى الكلي؛ أُوقف الانتظار.",
                    level="error", details={"total_timeout_seconds": PPTX_OPENROUTER_TOTAL_TIMEOUT_SECONDS})
        raise RuntimeError(f"تجاوز OpenRouter الحد الأقصى الكلي البالغ {PPTX_OPENROUTER_TOTAL_TIMEOUT_SECONDS} ثانية دون إكمال الاستجابة.") from exc


async def _pptx_execute_job(job_id: str, row, key: str, payload: PowerPointGenerateRequest, session: str, hold):
    import wallet
    try:
        from pptx_renderer import render_pptx

        await _pptx_update_job(job_id, status="running", progress=3, message="بدأ إعداد محتوى الدرس.")
        _pptx_event(job_id, "worker_started", "بدأت مهمة PowerPoint الخلفية.")
        await _pptx_update_job(job_id, progress=8, message="يُحضّر طلب تأليف محتوى الشرائح.")
        _pptx_event(job_id, "request_prepared", "اكتمل تجهيز طلب تأليف محتوى العرض دون أي أداة Shell.",
                    details={"model": payload.model, "tool": "none_server_side_renderer", "input_chars": len(_pptx_prompt(payload))})

        system_prompt = PPTX_SYSTEM_PROMPT + """

مخرجات النموذج إلزامياً JSON فقط وفق schema الطلب. لا تنفذ أدوات ولا تستدعِ Shell ولا تكتب برنامجاً. الخادم سيحوّل محتوى الشرائح إلى ملف PPTX قابل للتحرير ويدرج ملاحظات الأستاذ. لا تضف نصاً خارج JSON.
"""
        body = {
            "model": payload.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": _pptx_prompt(payload)},
            ],
            "temperature": 0.35,
            "max_tokens": 14000,
            "response_format": {"type": "json_object"},
            "usage": {"include": True},
        }
        _pptx_event(job_id, "openrouter_request_started", "بدأ طلب تأليف المحتوى عبر Chat Completions دون Shell.",
                    details={"endpoint": "/chat/completions", "model": payload.model, "stream": False, "tool": None})
        try:
            response = await _openrouter("POST", "/chat/completions", key, body, timeout=300)
        except httpx.HTTPError as exc:
            raise RuntimeError("تعذّر الاتصال بخدمة تأليف محتوى الشرائح.") from exc
        _pptx_event(job_id, "openrouter_http_response", "وصل رد OpenRouter على طلب المحتوى.",
                    details={"http_status": response.status_code, "request_id": response.headers.get("x-request-id"),
                             "generation_id": response.headers.get("x-generation-id") or response.headers.get("x-openrouter-generation-id")})
        if response.status_code != 200:
            raise RuntimeError(f"OpenRouter chat completion HTTP {response.status_code}: {_redact_string(response.text, 1000)}")
        data = response.json()
        choices = data.get("choices") if isinstance(data.get("choices"), list) else []
        message = (choices[0].get("message") or {}) if choices else {}
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError("لم يُرجع النموذج محتوى JSON للشرائح.")
        cleaned = content.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^\`\`\`(?:json)?\s*|\s*\`\`\`$", "", cleaned, flags=re.IGNORECASE)
        try:
            deck = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"محتوى الشرائح ليس JSON صالحاً: {exc.msg} عند الموضع {exc.pos}.") from exc

        await _pptx_update_job(job_id, progress=62, message="اكتمل تأليف محتوى الشرائح؛ يجري بناء ملف PowerPoint على خادم NABIL AI.")
        _pptx_event(job_id, "lesson_content_received", "وصل محتوى JSON المنظم من النموذج.", details={
            "content_chars": len(content), "model": payload.model,
            "provider_cost_reported": bool((data.get("usage") or {}).get("cost")),
        })
        try:
            raw, slides_count, media_count = await asyncio.to_thread(render_pptx, deck)
        except Exception as exc:
            raise RuntimeError(f"فشل إنشاء أو فحص ملف PowerPoint على خادم NABIL AI: {exc}") from exc

        actual = _pptx_reported_actual_cost(data)
        await _pptx_update_job(job_id, status="finalizing", progress=98,
            message="اكتمل ملف PowerPoint واجتاز الفحص وأصبح جاهزاً على صفحة الطالب؛ يجري تثبيت الخصم النهائي الآن.",
            result=raw, slides=slides_count, media=media_count, actual_cost_usd=actual,
            container_id=None, file_id=None, error=None)
        _pptx_event(job_id, "pptx_structure_validated", "اجتاز ملف PPTX فحص ZIP وOOXML وعدد الشرائح وهوية NABIL AI.",
                    details={"slides": slides_count, "media": media_count, "bytes": len(raw)})
        _pptx_event(job_id, "artifact_ready_for_student", "حُفظ الملف الكامل وأصبح جاهزاً في مكتبة الطالب قبل التسوية.",
                    details={"slides": slides_count, "media": media_count, "bytes": len(raw), "provider_actual_cost_usd": actual})
        with _engine().connect() as conn:
            saved = conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job_id)).first()
        try:
            await _pptx_finalize_job(saved, row)
        except ValueError:
            # Missing provider-reported cost: finalizer preserves the artifact in billing_review.
            pass
    except Exception as exc:
        with _engine().connect() as conn:
            current = conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job_id)).first()
        if current and current.status in ("finalizing", "completed", "billing_review"):
            log.exception("PowerPoint job %s has a persisted artifact; preserving finalization state", job_id)
            return
        _pptx_event(job_id, "generation_failed", "فشل تأليف المحتوى أو بناء ملف العرض.",
                    level="error", details={"exception_type": type(exc).__name__, "error": str(exc)[:1200]})
        if hold is not None:
            try:
                await wallet.settle(hold, False, provider="openrouter-code-key", model=payload.model)
                _pptx_event(job_id, "wallet_hold_released", "أُفرج عن الحجز كاملاً بعد فشل الإنشاء؛ لا يوجد خصم نهائي.",
                            details={"op_id": payload.op, "charged_usd": 0})
            except Exception:
                log.exception("Could not release PowerPoint wallet hold for job %s", job_id)
        log.exception("PowerPoint job %s failed", job_id)
        await _pptx_update_job(job_id, status="failed", progress=100,
                               message="تعذّر إكمال العرض. لم يُسلّم ملفاً.", error=str(exc)[:2000], result=None)
        _pptx_event(job_id, "job_failed", "سُجلت المهمة فاشلة ولم يُسلّم ملف.", level="error")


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
    hold = await wallet.hold(row, "powerpoint", 1, payload.op, True,
                             reserve_usd=estimate["temporary_reserve_usd"])
    if hold.already:
        raise HTTPException(status_code=409, detail="هذا الطلب محجوز سابقاً؛ استعد المهمة نفسها بدلاً من إنشاء طلب جديد.")
    job_id = secrets.token_urlsafe(24)
    now = _now()
    try:
        with _engine().begin() as conn:
            conn.execute(insert(_pptx_jobs).values(id=job_id, code_id=row.id, op_id=payload.op,
                status="queued", progress=1, message="تم تسجيل الطلب في قائمة التنفيذ.",
                title=payload.title, subject=payload.subject, grade=payload.grade,
                language=payload.language, model=payload.model, created_at=now, updated_at=now))
    except Exception:
        # A concurrent retry may have inserted the unique op_id first. Never release
        # its reservation; return that existing job instead.
        with _engine().connect() as conn:
            raced = conn.execute(select(_pptx_jobs).where(
                _pptx_jobs.c.op_id == payload.op, _pptx_jobs.c.code_id == row.id)).first()
        if raced:
            return {"job_id": raced.id, "status": raced.status, "progress": raced.progress,
                    "message": raced.message}
        await wallet.settle(hold, False, provider="openrouter-code-key", model=payload.model)
        raise
    _pptx_event(job_id, "request_validated", "تم التحقق من بيانات الدرس والكود والموافقة على التقدير.",
                details={"model": payload.model, "title": payload.title, "subject": payload.subject,
                         "grade": payload.grade, "language": payload.language})
    _pptx_event(job_id, "wallet_hold_created", "تم تسجيل حجز الرصيد لبدء العملية؛ لم يُسجل كخصم نهائي.",
                details={"op_id": payload.op, "temporary_reserved_usd": float(getattr(hold, "held", 0) or 0),
                         "final_charge_rule": "2x actual OpenRouter cost when validated PPTX is ready on student page"})
    _pptx_event(job_id, "job_queued", "سُجل الطلب في قاعدة البيانات وأُضيف إلى BackgroundTasks.",
                details={"model": payload.model, "status": "queued"})
    background_tasks.add_task(_pptx_execute_job, job_id, row, key, payload,
                              request.headers.get("x-nabil-code-session", ""), hold)
    return {"job_id": job_id, "status": "queued", "progress": 1,
            "message": "تم تسجيل الطلب. أبقِ الاستوديو مفتوحاً حتى اكتمال العرض؛ الخدمة المجانية قد تدخل في السكون عند غياب الطلبات."}


@router.get("/api/student/code/powerpoint/jobs/{job_id}/trace")
async def powerpoint_job_trace(job_id: str, request: Request):
    row, _, _ = await _pptx_key_and_row(request, allow_exhausted=True)
    with _engine().connect() as conn:
        job = conn.execute(select(_pptx_jobs.c.id).where(
            _pptx_jobs.c.id == job_id, _pptx_jobs.c.code_id == row.id)).first()
        if not job:
            raise HTTPException(status_code=404, detail="المهمة غير موجودة لهذا الكود.")
        rows = conn.execute(select(_pptx_events).where(
            _pptx_events.c.job_id == job_id).order_by(_pptx_events.c.id.asc()).limit(300)).fetchall()
    return {"job_id": job_id, "events": [{
        "id": e.id, "stage": e.stage, "level": e.level, "message": e.message,
        "details": json.loads(e.details or "{}"),
        "created_at": e.created_at.isoformat() if e.created_at else None,
    } for e in rows]}


@router.get("/api/student/code/powerpoint/jobs/{job_id}")
async def powerpoint_job_status(job_id: str, request: Request, background_tasks: BackgroundTasks):
    row, key, _ = await _pptx_key_and_row(request, allow_exhausted=True)
    with _engine().connect() as conn:
        job = conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job_id, _pptx_jobs.c.code_id == row.id)).first()
    if not job:
        raise HTTPException(status_code=404, detail="المهمة غير موجودة لهذا الكود.")
    if job.status == "download_pending":
        with _engine().begin() as conn:
            claimed = conn.execute(update(_pptx_jobs).where(
                _pptx_jobs.c.id == job_id, _pptx_jobs.c.code_id == row.id,
                _pptx_jobs.c.status == "download_pending"
            ).values(status="downloading", message="يجري إعادة تنزيل ملف OpenRouter الأصلي.", updated_at=_now()))
        if claimed.rowcount:
            background_tasks.add_task(_pptx_download_and_finalize, job_id, row, key)
            with _engine().connect() as conn:
                job = conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job_id, _pptx_jobs.c.code_id == row.id)).first()
    elif job.status == "downloading":
        import wallet
        age = (_now() - (wallet._aware(job.updated_at) or _now())).total_seconds()
        if age > 240:
            with _engine().begin() as conn:
                conn.execute(update(_pptx_jobs).where(
                    _pptx_jobs.c.id == job_id, _pptx_jobs.c.code_id == row.id,
                    _pptx_jobs.c.status == "downloading"
                ).values(status="download_pending", message="انقطع تنزيل الملف؛ ستُعاد محاولة تنزيل الملف نفسه."))
            with _engine().begin() as conn:
                claimed = conn.execute(update(_pptx_jobs).where(
                    _pptx_jobs.c.id == job_id, _pptx_jobs.c.code_id == row.id,
                    _pptx_jobs.c.status == "download_pending"
                ).values(status="downloading", message="يجري إعادة تنزيل ملف OpenRouter الأصلي.", updated_at=_now()))
            if claimed.rowcount:
                background_tasks.add_task(_pptx_download_and_finalize, job_id, row, key)
            with _engine().connect() as conn:
                job = conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job_id, _pptx_jobs.c.code_id == row.id)).first()
    elif job.status == "finalizing":
        try:
            job = await _pptx_finalize_job(job, row)
        except Exception:
            log.exception("PowerPoint job %s finalization recovery will retry on next status check", job_id)
            with _engine().connect() as conn:
                job = conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job_id, _pptx_jobs.c.code_id == row.id)).first()
    elif job.status in ("queued", "running"):
        import wallet
        age = (_now() - (wallet._aware(job.updated_at) or _now())).total_seconds()
        if age > PPTX_JOB_STALE_TIMEOUT_SECONDS:
            _pptx_event(job_id, "job_stale_recovery", "لم يصل أي تحديث للمهمة خلال المهلة؛ أُغلقت المهمة وحُرر الحجز دون خصم.",
                        level="error", details={"age_seconds": round(age), "stale_timeout_seconds": PPTX_JOB_STALE_TIMEOUT_SECONDS})
            stale_hold = wallet.Hold(row.id, job.op_id, "powerpoint", 0.0)
            await wallet.settle(stale_hold, False, provider="job-recovery", model="unknown")
            _pptx_event(job_id, "wallet_hold_released", "أُفرج عن الحجز بسبب توقف المهمة؛ لم يُسلّم ملف ولم يُسجل خصم.",
                        details={"op_id": job.op_id, "charged_usd": 0, "recovery": "stale_timeout"})
            await _pptx_update_job(job_id, status="failed", progress=100,
                message="توقف التنفيذ قبل اكتمال الملف. لم يُسلّم عرض، وتم تحرير الحجز دون خصم.",
                error=f"لم يصل تحديث للمهمة خلال {PPTX_JOB_STALE_TIMEOUT_SECONDS} ثانية؛ أُوقفت دون إعادة طلب النموذج أو إنشاء خصم مكرر.")
            with _engine().connect() as conn:
                job = conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job_id, _pptx_jobs.c.code_id == row.id)).first()
    return {"job_id": job.id, "status": job.status, "progress": job.progress, "message": job.message,
            "slides": job.slides, "media": job.media, "charged_usd": job.charged_usd,
            "balance_left_usd": job.balance_left_usd, "balance_percent_left": job.balance_percent_left,
            "error": job.error, "download_attempts": int(job.download_attempts or 0)}


@router.get("/api/student/code/powerpoint/jobs/{job_id}/download")
async def powerpoint_job_download(job_id: str, request: Request):
    row, _, _ = await _pptx_key_and_row(request, allow_exhausted=True)
    with _engine().connect() as conn:
        job = conn.execute(select(_pptx_jobs).where(_pptx_jobs.c.id == job_id, _pptx_jobs.c.code_id == row.id)).first()
    if not job:
        raise HTTPException(status_code=404, detail="المهمة غير موجودة لهذا الكود.")
    if job.status not in ("ready_for_download", "completed", "billing_review") or not job.result:
        raise HTTPException(status_code=409, detail="الملف لم يكتمل بعد.")
    return Response(content=job.result, media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        headers={"Content-Disposition":'attachment; filename="NABIL_AI_Professional_Lesson.pptx"',
                 "Cache-Control":"no-store", "X-Nabil-Slides":str(job.slides or 0),
                 "X-Nabil-Embedded-Media":str(job.media or 0), "X-Nabil-Charged-USD":f"{float(job.charged_usd or 0):.6f}",
                 "X-Nabil-Balance-Left-USD":f"{float(job.balance_left_usd or 0):.6f}",
                 "X-Nabil-Balance-Percent-Left":str(job.balance_percent_left or 0)})


@router.get("/api/student/code/powerpoint/library")
async def powerpoint_library(request: Request):
    row, _, _ = await _pptx_key_and_row(request, allow_exhausted=True)
    with _engine().connect() as conn:
        rows = conn.execute(select(_pptx_jobs).where(
            _pptx_jobs.c.code_id == row.id, _pptx_jobs.c.status.in_(( "completed", "billing_review" ))
        ).order_by(_pptx_jobs.c.created_at.desc()).limit(100)).fetchall()
    return {"items": [{
        "job_id": j.id, "title": j.title or "عرض PowerPoint", "subject": j.subject or "",
        "grade": j.grade or "", "language": j.language or "", "model": j.model or "",
        "slides": j.slides or 0, "media": j.media or 0,
        "created_at": j.created_at.isoformat() if j.created_at else None,
        "charged_usd": float(j.charged_usd or 0),
        "status": j.status, "message": j.message or "",
    } for j in rows]}


@router.get("/powerpoint")
async def powerpoint_studio_page():
    """PowerPoint Studio shares the same origin as code activation, so it can use the active code session safely."""
    return FileResponse(Path(__file__).resolve().parent / "static" / "powerpoint.html")
