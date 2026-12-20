"""PowerPoint lessons for a student/teacher code.

The AI writes the lesson as plain data on the code's OWN OpenRouter key; the .pptx itself is built here (pptx_deck.py), so there is
nothing left to fetch from anybody and nothing to lose on the way. Money: the price is approved first and held; it is taken only when
the finished file has been opened again, checked and stored in the database. Anything else → nothing is taken, and what the AI already
spent on the key is given back on the ledger. A stored file can be downloaded again at any time, free.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import Column, DateTime, Float, Integer, LargeBinary, MetaData, String, Table, Text, insert, select, update
from starlette.concurrency import run_in_threadpool

import ai_meter
import openrouter_student_keys as osk
import pptx_deck
import wallet
from jsonfix import loads as _loads

router = APIRouter()
logger = logging.getLogger("nabil.powerpoint")
MODELS = [x.strip() for x in os.getenv("NABIL_PPTX_MODELS", "google/gemini-3.5-flash").split(",") if x.strip()]
IMAGE_MODEL = os.getenv("NABIL_PPTX_IMAGE_MODEL", "google/gemini-nano-banana-3").strip()
PICTURES = 3
MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
STALE = 12 * 60                                                        # seconds without news: the service was restarted in the middle
SORRY = "ما كمل العرض، وما انخصم شي من رصيدك. جرّب كمان مرة."

# The same table as the first PowerPoint version, so the presentations already paid for stay in their owners' library.
_meta = MetaData()
jobs = Table(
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

SYSTEM = """You are Ustaz Nabil's lesson designer. Write ONE complete, ready-to-teach lesson as data for a slide deck. Output a single JSON object, nothing else.
The whole deck is in the language asked for (every value, the notes too). Content is right for the exact grade, scientifically correct, and concrete: real numbers, real examples, real contexts from the pupils' life in Lebanon where they fit. Never invent references, never mention AI tools, models, companies or any brand; never claim an official approval.
Plain text only: no Markdown, no LaTeX. Maths and chemistry with Unicode: x², H₂O, √(…), ×, ÷, ≤, →, 3/4, Δ, °C.
SHORT on the slide, RICH in the notes: "notes" = what the teacher says and asks, the expected answers and the usual mistakes, the time (2-5 sentences on every slide).

{"title","subtitle","notes","objectives":[3-5, each starts with an action verb],"objectives_notes","slides":[…14 to 18 slides…],"summary":[4-6 short sentences worth copying],"exit_question","summary_notes"}
Slide types (use at least 6 different ones; never the same type three times in a row):
{"type":"question","title","text":a question or situation that makes them curious,"hint","image","notes"}
{"type":"concept","title","text":the idea in 1-2 sentences,"items":[2-4 short points],"figure"?,"image"?,"notes"}
{"type":"steps","title","steps":[{"title":1-3 words,"text":one sentence}] 3-4 steps,"notes"}
{"type":"compare","title","a":{"title","items":[3-4]},"b":{"title","items":[3-4]},"notes"}
{"type":"table","title","columns":[2-5],"rows":[[…]] 3-6 rows,"notes"}
{"type":"chart","title","kind":"bar"|"line"|"pie","categories":[…],"values":[numbers],"unit","text":what it shows,"notes"} only with well-known or clearly computed numbers
{"type":"timeline","title","events":[{"date","text":max 12 words}] 3-5,"notes"} for history, biographies, stages
{"type":"example","title","problem","steps":[3-5 lines, one operation or reason each],"answer","figure"?,"notes"}
{"type":"quiz","title","text","options":[3-4],"answer":index of the right one starting at 0,"why","notes"} the answer is shown on its own slide automatically
{"type":"activity","title","text":clear instructions,"materials":[…],"minutes":"10","result":what they hand in,"notes"}
"figure" (only when the lesson needs it; it is computed and checked, so it must be exact): {"kind":"plot","expr":"x**2-3*x","xmin":-1,"xmax":4,"xlabel","ylabel"} | {"kind":"geometry","points":{"A":[0,0],"B":[4,0],"C":[0,3]},"segments":[["A","B"],["B","C"],["C","A"]],"right_angles":[["B","A","C"]]} | {"kind":"molecule","smiles":"CCO","name":"ethanol"}
"image": for at most 4 slides, in English, one sentence describing a realistic picture that teaches the idea (a scene, an organ, an object, an experiment; no text in it).
Order: a "question" slide that opens with a real situation; a "quiz" on what they already know; then the explanation from simple to complex with its examples, a quick "quiz" after each important idea, one "activity", an application to real life, and a last harder "quiz" or "example". At least 3 quizzes and, in maths and sciences, at least 2 worked examples."""


class Order(BaseModel):
    title: str = Field(min_length=2, max_length=180)
    subject: str = Field(min_length=2, max_length=100)
    grade: str = Field(min_length=1, max_length=80)
    language: str = Field(default="ar", pattern="^(ar|fr|en)$")
    instructions: str = Field(default="", max_length=2500)
    pictures: bool = True


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _engine():
    e = osk._engine()
    _meta.create_all(e, tables=[jobs])
    return e


def _job(jid: str, code_id: int):
    cols = [c for c in jobs.c if c.name != "result"]
    with _engine().connect() as c:
        return c.execute(select(*cols).where(jobs.c.id == jid, jobs.c.code_id == code_id)).first()


def _set(jid: str, **v: Any) -> None:
    with _engine().begin() as c:
        c.execute(update(jobs).where(jobs.c.id == jid).values(updated_at=_now(), **v))


async def _chat(key: str, body: Dict[str, Any], timeout: float) -> Dict[str, Any]:
    """The only place that asks OpenRouter (tests replace it)."""
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=20)) as c:
        r = await c.post(osk.BASE + "/chat/completions", headers={"Authorization": f"Bearer {key}", "X-Title": "NABIL AI"}, json={"usage": {"include": True}, **body})
    if r.status_code != 200:
        raise RuntimeError(f"openrouter {r.status_code}: {r.text[:200]}")
    return r.json()


async def _write(key: str, o: Order) -> Tuple[Dict[str, Any], float]:
    """The lesson as checked data, and what the attempt that worked cost. A deck with a hole in it is asked for once more."""
    ask = f"LESSON: {o.title}\nSUBJECT: {o.subject}\nGRADE: {o.grade}\nLANGUAGE OF THE WHOLE DECK: {({'ar': 'Arabic', 'fr': 'French', 'en': 'English'})[o.language]}\n" + \
        (f"THE TEACHER ALSO ASKS (wishes about the content only): {o.instructions.strip()}" if o.instructions.strip() else "")
    last: Exception = RuntimeError("no model")
    for model in (MODELS * 2)[:max(2, len(MODELS))]:
        try:
            j = await _chat(key, {"model": model, "temperature": 0.4, "max_tokens": 24000, "reasoning": {"effort": "low"}, "response_format": {"type": "json_object"},
                                  "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": ask}]}, 200)
            cost = ai_meter.record(model, j.get("usage") or {}, on_key=True)
            text = str(((j.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
            return pptx_deck.clean(_loads(text), o.language), cost
        except Exception as exc:
            last = exc
            logger.warning("powerpoint: %s did not give a full lesson: %s", model, str(exc)[:200])
            if "openrouter 402" in str(exc) or "openrouter 403" in str(exc):
                break
    raise last


async def _picture(key: str, wish: str) -> Tuple[Optional[bytes], float]:
    try:
        j = await _chat(key, {"model": IMAGE_MODEL, "modalities": ["image", "text"], "messages": [{"role": "user", "content":
                              "Create one realistic, bright, accurate educational picture for a school slide, square. No words, letters, logos or watermarks in it. No identifiable real person. Subject: " + wish[:600]}]}, 90)
        cost = ai_meter.record(IMAGE_MODEL, j.get("usage") or {}, on_key=True, usd=None if (j.get("usage") or {}).get("cost") is not None else 0.035)
        for im in (((j.get("choices") or [{}])[0].get("message") or {}).get("images") or []):
            m = re.match(r"data:image/(?:png|jpeg|webp);base64,(.+)$", str((im.get("image_url") or {}).get("url") or ""), re.S)
            if m:
                return _smaller(base64.b64decode(m.group(1))), cost
        return None, 0.0
    except Exception as exc:                                           # a missing picture never stops the lesson, and is not paid
        logger.warning("powerpoint picture: %s", str(exc)[:200])
        return None, 0.0


def _smaller(data: bytes) -> bytes:
    import io
    from PIL import Image
    im = Image.open(io.BytesIO(data)).convert("RGB")
    im.thumbnail((1100, 1100))
    out = io.BytesIO(); im.save(out, "JPEG", quality=86)
    return out.getvalue()


async def _run(jid: str, row, key: str, o: Order, hold: Optional[wallet.Hold]) -> None:
    meter = ai_meter.Meter()
    ai_meter.METER.set(meter)                                          # this task's own context
    try:
        _set(jid, status="running", progress=10, message="نبيل عم يكتب الدرس: الشرح والأمثلة والأسئلة…")
        deck, cost = await _write(key, o)
        _set(jid, actual_cost_usd=round(meter.key_usd, 6))             # known even if the service is restarted from here on
        pics: Dict[int, bytes] = {}
        if o.pictures:
            _set(jid, progress=55, message="عم نحضّر الصور…")
            wishes = pptx_deck.picture_wishes(deck, PICTURES)
            for (i, _), (data, c) in zip(wishes, await asyncio.gather(*[_picture(key, w) for _, w in wishes])):
                if data:
                    pics[i] = data
                    cost += c
        _set(jid, progress=80, message="عم نركّب الشرائح ونفحص الملف…")
        data = await run_in_threadpool(pptx_deck.build, deck, {"subject": o.subject, "grade": o.grade}, pics)
        seen = await run_in_threadpool(pptx_deck.check, data)
        _set(jid, status="finalizing", progress=95, message="الملف جاهز ومحفوظ.", result=data, slides=seen["slides"], media=seen["media"], actual_cost_usd=round(meter.total_usd, 6))
    except Exception as exc:
        logger.exception("powerpoint job %s failed", jid)
        if hold:
            await wallet.settle(hold, False, key_cost=meter.key_usd, provider="openrouter", model=meter.models())
        _set(jid, status="failed", progress=100, message=SORRY, error=str(exc)[:500], result=None)
        return
    # The file is stored: only now is the price taken — 2 × the work that is in the file (a failed first attempt is on us).
    paid = await wallet.settle(hold, True, real_cost=cost, key_cost=meter.key_usd, provider="openrouter", model=meter.models()) if hold else {}
    _set(jid, status="completed", progress=100, message="العرض جاهز.", charged_usd=float(paid.get("charged") or 0),
         balance_left_usd=paid.get("left_usd"), balance_percent_left=paid.get("percent_left"))
    logger.info("powerpoint %s: %s slides, %s pictures, %.4f $ spent, %.4f $ charged", jid, seen["slides"], seen["media"], meter.total_usd, float(paid.get("charged") or 0))


def _row(request: Request, spend: bool = False):
    r = osk._row_for(request)
    osk.require_service(r, "prep")
    if spend and r.status != "active":
        raise HTTPException(status_code=402, detail={"wallet": "empty", "message": wallet.NEW_CODE, "phone": "70114995"})
    return r


@router.post("/api/student/code/powerpoint/generate")
async def generate(o: Order, request: Request):
    """First call → 409 with the price in dollars; the same call again after «موافق» → the job. The same op never starts twice."""
    row = _row(request, spend=True)
    op = (request.headers.get("x-nabil-op", "") or secrets.token_hex(12))[:120]
    with _engine().connect() as c:
        old = c.execute(select(jobs.c.id, jobs.c.status).where(jobs.c.op_id == op, jobs.c.code_id == row.id)).first()
    if old:
        return {"job_id": old.id, "status": old.status}
    if not row.key_encrypted:
        raise HTTPException(status_code=409, detail="هالكود بلا مفتاح. تواصل مع الأستاذ نبيل.")
    key = osk._cipher().decrypt(row.key_encrypted.encode()).decode()
    h = await wallet.hold(row, "powerpoint_pics" if o.pictures else "powerpoint", 1, op, request.headers.get("x-nabil-approve", "") == "1") if wallet.enabled() else None
    jid = secrets.token_urlsafe(24)
    try:
        with _engine().begin() as c:
            c.execute(insert(jobs).values(id=jid, code_id=row.id, op_id=op, status="queued", progress=3, message="وصل طلبك.", title=o.title.strip(), subject=o.subject.strip(),
                                          grade=o.grade.strip(), language=o.language, model=MODELS[0][:120], download_attempts=0, created_at=_now(), updated_at=_now()))
    except Exception:                                                  # the same press arrived twice at the same moment
        with _engine().connect() as c:
            old = c.execute(select(jobs.c.id, jobs.c.status).where(jobs.c.op_id == op, jobs.c.code_id == row.id)).first()
        if old:
            return {"job_id": old.id, "status": old.status}
        if h:
            await wallet.settle(h, False)
        raise
    task = asyncio.get_running_loop().create_task(_run(jid, row, key, o, h))
    _TASKS.add(task); task.add_done_callback(_TASKS.discard)
    return {"job_id": jid, "status": "queued"}


_TASKS: set = set()


@router.get("/api/student/code/powerpoint/jobs/{jid}")
async def status(jid: str, request: Request):
    row = _row(request)
    j = _job(jid, row.id)
    if not j:
        raise HTTPException(status_code=404, detail="ما في عرض بهالرقم على كودك.")
    age = (_now() - (wallet._aware(j.updated_at) or _now())).total_seconds()
    if age > STALE and j.status in ("queued", "running", "downloading", "download_pending"):
        if wallet.enabled():                                           # the work stopped half-way: what it held goes back
            await wallet.settle(wallet.Hold(row.id, j.op_id, "powerpoint", 0.0), False, key_cost=float(j.actual_cost_usd or 0), provider="restart")
        _set(jid, status="failed", progress=100, message=SORRY, error="stopped before the file was ready")
        j = _job(jid, row.id)
    elif age > 60 and j.status == "finalizing":                        # the file is stored, the service stopped just before the bill
        paid = await wallet.settle(wallet.Hold(row.id, j.op_id, "powerpoint", 0.0), True, real_cost=j.actual_cost_usd, key_cost=float(j.actual_cost_usd or 0), provider="openrouter") if wallet.enabled() else {}
        _set(jid, status="completed", progress=100, message="العرض جاهز.", charged_usd=float(paid.get("charged") or 0))
        j = _job(jid, row.id)
    return {"job_id": j.id, "status": j.status, "progress": j.progress, "message": j.message, "slides": j.slides, "charged_usd": j.charged_usd, "title": j.title}


@router.get("/api/student/code/powerpoint/jobs/{jid}/download")
async def download(jid: str, request: Request):
    row = _row(request)
    with _engine().connect() as c:
        j = c.execute(select(jobs.c.result, jobs.c.status).where(jobs.c.id == jid, jobs.c.code_id == row.id)).first()
    if not j:
        raise HTTPException(status_code=404, detail="ما في عرض بهالرقم على كودك.")
    if j.status != "completed" or not j.result:
        raise HTTPException(status_code=409, detail="الملف لسا ما جهز.")
    return Response(content=j.result, media_type=MIME, headers={"Content-Disposition": 'attachment; filename="NABIL_AI_Lesson.pptx"', "Cache-Control": "no-store"})


@router.get("/api/student/code/powerpoint/library")
async def library(request: Request):
    row = _row(request)
    with _engine().connect() as c:
        rs = c.execute(select(jobs.c.id, jobs.c.title, jobs.c.subject, jobs.c.grade, jobs.c.slides, jobs.c.created_at).where(
            jobs.c.code_id == row.id, jobs.c.status == "completed").order_by(jobs.c.created_at.desc()).limit(100)).fetchall()
    return {"items": [{"job_id": r.id, "title": r.title or "عرض", "subject": r.subject or "", "grade": r.grade or "", "slides": r.slides or 0,
                       "created_at": r.created_at.isoformat() if r.created_at else None} for r in rs]}


@router.get("/powerpoint")
async def page():
    return FileResponse(Path(__file__).resolve().parent / "static" / "powerpoint.html")
