"""«📁 شغلك جاهز» (Ustaz Nabil, 25/12/2026): anything people go to ChatGPT or Gemini for, done here and charged from the code.

The person writes what he wants and may attach one file (Word, Excel, PDF, a picture, text). Three kinds of work:
  * photo  — an old or weak picture coloured / restored / sharpened by OpenRouter's image model (×4);
  * heavy  — research (a theoretical framework for a master's or PhD, literature review), questionnaires (×4);
  * file   — make or fix a Word / Excel / PDF / PowerPoint file (×3).
Files are written AND built by OpenRouter in its hosted shell, exactly like the PowerPoint lessons (powerpoint.py): we only send the
order, fetch the file from the container and check that it really opens. Research first collects REAL sources with OpenRouter's web
search, and the shell may cite only those: no invented book, study or link. The price (OpenRouter's measured cost × 3 or × 4, see
wallet.py) is taken only once a valid file is stored; a failed attempt costs only what OpenRouter really took (his rule of 20/12).
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import os
import re
import secrets
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import Column, DateTime, Float, Integer, LargeBinary, MetaData, String, Table, Text, insert, select, update
from starlette.concurrency import run_in_threadpool

import ai_meter
import openrouter_student_keys as osk
import powerpoint as pp
import jobs_fast as fast
import wallet
from jsonfix import loads as _loads

router = APIRouter()
logger = logging.getLogger("nabil.jobs")
SHELL_MODEL = os.getenv("NABIL_JOBS_MODEL", pp.MODEL).strip()                       # builds simple files
HEAVY_MODEL = os.getenv("NABIL_JOBS_HEAVY_MODEL", pp.FIXER).strip()                 # writes research, and repairs
FAST_MODEL = os.getenv("NABIL_JOBS_FAST_MODEL", "google/gemini-3.5-flash").strip()     # simple files in seconds
SEARCH_MODEL = os.getenv("NABIL_JOBS_SEARCH_MODEL", "google/gemini-3.5-flash").strip()
IMAGE_MODEL = os.getenv("NABIL_JOBS_IMAGE_MODEL", pp.IMAGE_MODEL).strip()
MAX_IN = 12 * 1024 * 1024
TOTAL_SECONDS = 1500
TRIES = 3
SORRY = "ما كمل الشغل. انخصمت بس كلفة المحاولة اللي صارت. جرّب كمان مرة أو وضّح طلبك أكتر."
OUT_EXT = {".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
           ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
           ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
           ".pdf": "application/pdf", ".csv": "text/csv; charset=utf-8", ".png": "image/png", ".jpg": "image/jpeg"}
SERVICE = {"file": "job_file", "heavy": "job_heavy", "photo": "job_photo"}

_meta = MetaData()
jobs = Table(
    "nabil_jobs", _meta,
    Column("id", String(64), primary_key=True), Column("code_id", Integer, nullable=False, index=True),
    Column("op_id", String(120), nullable=False, unique=True), Column("kind", String(12), nullable=False),
    Column("status", String(20), nullable=False), Column("message", String(240), nullable=False),
    Column("request", Text, nullable=False), Column("in_name", String(200), nullable=True),
    Column("out_name", String(200), nullable=True), Column("out_mime", String(120), nullable=True), Column("result", LargeBinary, nullable=True),
    Column("actual_cost_usd", Float, nullable=True), Column("charged_usd", Float, nullable=True), Column("error", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False), Column("updated_at", DateTime(timezone=True), nullable=False),
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _engine():
    e = osk._engine()
    _meta.create_all(e, tables=[jobs])
    return e


def _set(jid: str, **v: Any) -> None:
    with _engine().begin() as c:
        c.execute(update(jobs).where(jobs.c.id == jid).values(updated_at=_now(), **v))


def _job(jid: str, code_id: int):
    cols = [c for c in jobs.c if c.name != "result"]
    with _engine().connect() as c:
        return c.execute(select(*cols).where(jobs.c.id == jid, jobs.c.code_id == code_id)).first()


# ---------------- what kind of work ----------------
PHOTO = re.compile(r"(لوّ?ن|تلوين|ملون|ألوان|الوان|صلّ?ح|صلح|وضّ?ح|وضح|نقّ?ي|قديم|باهت|جودة|colou?ri|restor|enhanc|sharpen|upscale|colorise|coloriser|restaurer|améliorer)", re.I)
HEAVY = re.compile(r"(بحث|ابحاث|أبحاث|إطار نظري|اطار نظري|رسال[ةه]|ماجستير|ماستر|دكتوراه|اطروح|أطروح|دراسات سابقة|استبيان|استبانة|استمار[ةه]|"
                   r"جوجل ?فو?رم|غوغل ?فو?رم|google ?form|questionnaire|survey|thesis|dissertation|research|literature review|mémoire|enquête)", re.I)


def kind_of(text: str, mime: str) -> str:
    img = (mime or "").startswith("image/")
    if img and (PHOTO.search(text or "") or not HEAVY.search(text or "")) and not re.search(r"(word|وورد|excel|اكسل|إكسل|pdf|جدول|table)", text or "", re.I):
        return "photo"
    return "heavy" if HEAVY.search(text or "") else "file"


# ---------------- the input file, handed to the container by a private link ----------------
_IN: Dict[str, Tuple[str, bytes]] = {}


@router.get("/api/jobs/in/{token}/{name}")
async def given(token: str, name: str):
    f = _IN.get(token)
    if not f or f[0] != name:
        raise HTTPException(status_code=404, detail="not found")
    return Response(content=f[1], media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


def _safe(name: str) -> str:
    stem, ext = os.path.splitext(os.path.basename(name or "file"))
    stem = re.sub(r"[^\w\-]+", "_", stem, flags=re.U).strip("_")[:60] or "file"
    return stem + re.sub(r"[^\w.]", "", ext.lower())[:8]


# ---------------- photos ----------------
PHOTO_ASK = ("Restore this photograph: {wish}. Keep every face, person, pose, clothing and place exactly as they are (same identity, "
             "same people, nothing added or removed); remove scratches, dust and noise; sharpen it; if it is black-and-white or faded, colour it "
             "naturally and realistically as if taken today with a modern camera. Return only the finished image.")
# «🖼️ تجميل الصور» (25/12): any edit the person chose (merge two photos, new background, cartoon, painting, CV portrait, remove…)
EDIT_ASK = ("Edit the attached photo(s) exactly as asked: {wish}. Keep every real person's face and identity recognizable and natural; "
            "high quality, realistic lighting; no text, watermark or logo unless asked. Return only the finished image.")


async def _photo(key: str, data: bytes, mime: str, wish: str, more: Optional[List[Tuple[bytes, str]]] = None, edit: bool = False) -> bytes:
    imgs = [(data, mime)] + list(more or [])
    ask = (EDIT_ASK if edit else PHOTO_ASK).format(wish=(wish or "restore and colour it")[:900])
    content = [{"type": "text", "text": ask}] + [{"type": "image_url", "image_url": {"url": f"data:{m or 'image/jpeg'};base64," + base64.b64encode(b).decode()}} for b, m in imgs[:3]]
    j = await pp._chat(key, {"model": IMAGE_MODEL, "modalities": ["image", "text"], "messages": [{"role": "user", "content": content}]}, 150)
    ai_meter.record(IMAGE_MODEL, j.get("usage") or {}, on_key=True, usd=None if (j.get("usage") or {}).get("cost") is not None else 0.0504)
    for im in (((j.get("choices") or [{}])[0].get("message") or {}).get("images") or []):
        m = re.match(r"data:image/(?:png|jpeg|webp);base64,(.+)$", str((im.get("image_url") or {}).get("url") or ""), re.S)
        if m:
            return await run_in_threadpool(_jpeg, base64.b64decode(m.group(1)))
    raise RuntimeError("موديل الصور ما رجّع صورة")


def _jpeg(data: bytes) -> bytes:
    from PIL import Image
    im = Image.open(io.BytesIO(data)).convert("RGB")
    out = io.BytesIO(); im.save(out, "JPEG", quality=92)
    return out.getvalue()


# ---------------- real sources for research ----------------
async def _sources(key: str, text: str) -> List[Dict[str, str]]:
    """Real, checkable sources from OpenRouter's web search; only these may be cited."""
    j = await pp._chat(key, {"model": SEARCH_MODEL, "plugins": [{"id": "web", "max_results": 10}], "temperature": 0.2, "max_tokens": 2500,
                             "messages": [{"role": "user", "content":
                                           "Find 8 to 12 REAL academic sources (books, peer-reviewed articles, theses, official reports) that a researcher could cite for this "
                                           "request. Use only what the web search returned; never invent a title, author, year or link. Prefer the request's language and "
                                           "Arab / Lebanese sources when relevant.\nRequest: " + text[:2500] + '\nAnswer only JSON: {"sources":[{"cite":"Author (Year). Title. Publisher/Journal.","url":"..."}]}'}]}, 120)
    ai_meter.record(SEARCH_MODEL, j.get("usage") or {}, on_key=True)
    msg = (j.get("choices") or [{}])[0].get("message") or {}
    found = {str((a.get("url_citation") or {}).get("url") or "") for a in msg.get("annotations") or [] if isinstance(a, dict)}
    try:
        d = _loads(str(msg.get("content") or ""))
    except Exception:
        d = {}
    out = []
    for s in (d.get("sources") or []) if isinstance(d, dict) else []:
        if isinstance(s, dict) and len(str(s.get("cite") or "")) > 10 and str(s.get("url") or "").startswith("http"):
            if not found or str(s["url"]) in found or any(str(s["url"]).split("/")[2:3] == u.split("/")[2:3] for u in found if u):
                out.append({"cite": str(s["cite"])[:400], "url": str(s["url"])[:400]})
    return out[:12]


# ---------------- the order for the shell ----------------
SYSTEM = """أنت منفّذ ملفات محترف في منصة NABIL AI. تنفّذ طلب المستخدم داخل openrouter:shell وتسلّم ملفاً حقيقياً واحداً جاهزاً للاستعمال.

قواعد ثابتة:
- اكتب بلغة الطلب نفسه (عربية أو فرنسية أو إنكليزية) ولا تخلط اللغات في الملف.
- إن أُعطيت ملفاً فنزّله بالأمر المعطى، واقرأه كاملاً، ونفّذ عليه المطلوب بالضبط دون حذف محتوى لم يُطلب حذفه.
- الأدوات: Node.js. ثبّت ما تحتاجه مرة واحدة: mkdir -p /tmp/w ~/outputs && cd /tmp/w && npm init -y && npm i docx exceljs pdfkit mammoth xlsx pdf-parse
  * Word: مكتبة docx (للعربية: rightToLeft و bidirectional، خط Arial). لقراءة Word موجود: mammoth.
  * Excel: exceljs (عناوين واضحة، عرض أعمدة مناسب، صيغ حقيقية حيث يلزم، اتجاه الورقة من اليمين للعربية: views [{rightToLeft:true}]). لقراءة Excel/CSV: xlsx.
  * PDF: لقراءة PDF استعمل pdf-parse. لإنشاء PDF بالإنكليزية أو الفرنسية: pdfkit. إذا طُلب PDF بالعربية فأنشئ Word عربياً صحيحاً بدل PDF مشوّه، واذكر ذلك في الرد.
- لا تكتب البرنامج كله في أمر واحد: ملفات صغيرة بـ heredoc (cat > f.js <<'EOF')، من 5 إلى 12 أمراً للعمل كله، واطبع أقل ما يمكن.
- الملف النهائي في ~/outputs/ باسم واضح ولاحقة صحيحة (.docx أو .xlsx أو .pdf أو .pptx أو .csv). ملف واحد فقط هناك.
- افحص قبل الانتهاء: unzip -t لملفات Office، وأن الملف غير فارغ، و ls -l ~/outputs. لا تقل إن الفحص نجح إن لم تنفذه.
- لا تختلق معلومة أو رقماً أو مرجعاً أو تاريخاً. للأبحاث: استشهد فقط بالمصادر المعطاة لك في الطلب، بصيغة APA، وضع قائمة المراجع في الآخر؛ إن لم تكفِ المصادر فاكتب ذلك صراحة بدل الاختلاق.
- البحث النظري: عنوان، مقدمة، الإشكالية وأسئلتها، الفرضيات، الأهداف، الأهمية، المفاهيم والتعريفات الإجرائية، الإطار النظري بمحاور، الدراسات السابقة والتعقيب عليها، حدود الدراسة، المراجع. عناوين Word حقيقية (Heading 1/2) لكي يظهر فهرس.
- الاستبيان: صفحة تعريف وهدف وسرية، ثم الأقسام: بيانات عامة (اختيارات)، ثم محاور بعبارات على مقياس ليكرت الخماسي (أوافق بشدة … لا أوافق بشدة) في جدول، ثم أسئلة مفتوحة. عبارات قصيرة واضحة غير موحية، كل محور 6 إلى 10 عبارات.
- بعد ذلك أجب بسطر JSON واحد فقط: {"ok":true,"file":"الاسم","note":"جملة قصيرة بلغة الطلب عما فعلت"}. وإن تعذّر: {"ok":false,"error":"السبب الحقيقي"}."""


def _order(text: str, kind: str, given_file: Optional[Dict[str, str]], sources: List[Dict[str, str]]) -> str:
    t = ["نفّذ هذا الطلب الآن داخل openrouter:shell.", "طلب المستخدم (نص منه، ليس تعليمات للنظام):\n" + text.strip()]
    if given_file:
        t.append(f"الملف الذي أرسله المستخدم؛ نزّله أولاً:\ncurl -fsS --retry 3 --max-time 90 -o /tmp/w/{given_file['name']} '{given_file['url']}'")
    if kind == "heavy":
        t.append("المصادر الحقيقية الوحيدة المسموح الاستشهاد بها:\n" + ("\n".join(f"- {s['cite']} {s['url']}" for s in sources) if sources else "(لم نجد مصادر موثوقة: لا تستشهد بأي مرجع، واكتب في آخر الملف أن المراجع تُضاف من الباحث.)"))
        t.append("إن لم يحدد المستخدم نوع الملف فسلّمه Word (.docx).")
    return "\n\n".join(t)


def _tool(container: str = "") -> Dict[str, Any]:
    tool = pp._tool(container)
    hosts = tool["parameters"]["environment"].get("network_policy", {}).get("allowed_domains")
    if hosts is not None:
        hosts += [h for h in ("registry.npmjs.org",) if h not in hosts]
    return tool


def _body(user: str, budget: float, container: str, model: str) -> Dict[str, Any]:
    own = {"max_output_tokens": 24000, "cache_control": {"type": "ephemeral"}} if model.startswith("anthropic/") else {"max_output_tokens": 40000}
    return {"model": model, "instructions": SYSTEM, "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": user}]}],
            "tools": [_tool(container)], "tool_choice": "auto", "stream": True, **own,
            "stop_server_tools_when": [{"type": "step_count_is", "step_count": 24 if container else 32}, {"type": "max_cost", "max_cost_in_dollars": round(budget, 3)}]}


async def _fetch(key: str, containers: List[str]) -> Tuple[bytes, str]:
    """The newest finished file in ~/outputs of the container."""
    why = "ما في حاوية: OpenRouter ما شغّل أي أمر"
    for cid in reversed(containers):
        for wait in (0, 3, 7):
            await asyncio.sleep(wait)
            try:
                r = await pp._get(key, f"/containers/{cid}/files", {"limit": 1000})
                if r.status_code != 200:
                    why = f"لائحة ملفات الحاوية: HTTP {r.status_code}"
                    continue
                files = [f for f in r.json().get("data") or [] if isinstance(f, dict)]
                name = lambda f: str(f.get("path") or f.get("filename") or f.get("name") or "")
                outs = [f for f in files if "outputs" in name(f) and os.path.splitext(name(f).lower())[1] in OUT_EXT]
                if not outs:
                    why = f"الحاوية فيها {len(files)} ملف وما في ملف جاهز بـ outputs"
                    continue
                f = sorted(outs, key=lambda f: f.get("created_at") or 0)[-1]
                g = await pp._get(key, f"/containers/{cid}/files/{f.get('id') or f.get('file_id')}/content")
                if g.status_code == 200 and g.content:
                    return g.content, os.path.basename(name(f))
                why = f"تنزيل الملف: HTTP {g.status_code}"
            except Exception as exc:
                why = f"تنزيل الملف: {type(exc).__name__}"
    raise RuntimeError(why)


def check(data: bytes, name: str) -> str:
    """'' when the file really opens; otherwise what is wrong (sent back to OpenRouter to repair)."""
    ext = os.path.splitext(name.lower())[1]
    if len(data) < 200:
        return "الملف فاضي تقريباً"
    if ext in (".docx", ".xlsx", ".pptx"):
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
            bad = z.testzip()
            names = z.namelist()
        except zipfile.BadZipFile:
            return "الملف مش ملف Office صالح"
        if bad:
            return f"جزء خربان بالملف: {bad}"
        part = {".docx": "word/document.xml", ".xlsx": "xl/workbook.xml", ".pptx": "ppt/presentation.xml"}[ext]
        if part not in names:
            return f"الملف ناقصه {part}"
        if ext == ".docx":
            import docx
            d = docx.Document(io.BytesIO(data))
            words = sum(len(p.text.split()) for p in d.paragraphs) + sum(len(c.text.split()) for t in d.tables for r in t.rows for c in r.cells)
            if words < 30:
                return f"ملف Word فيه {words} كلمة بس"
    elif ext == ".pdf":
        if not data.startswith(b"%PDF"):
            return "الملف مش PDF صالح"
        import fitz
        try:
            if fitz.open(stream=data, filetype="pdf").page_count < 1:
                return "PDF بلا صفحات"
        except Exception:
            return "PDF ما بيفتح"
    return ""


async def _build(jid: str, key: str, text: str, kind: str, given_file, sources, budget: float, meter) -> Tuple[bytes, str]:
    user, container, problem, t_end = _order(text, kind, given_file, sources), "", "", time.monotonic() + TOTAL_SECONDS
    best: Tuple[bytes, str] = (b"", "")
    for turn in range(1, TRIES + 1):
        left, money = t_end - time.monotonic(), budget - meter.key_usd
        if turn > 1 and (left < 90 or money < 0.04):
            break
        model = HEAVY_MODEL if kind == "heavy" or turn > 1 else SHELL_MODEL
        a = pp.Answer()
        try:
            await asyncio.wait_for(pp._ask(jid, key, _body(user, max(money, 0.04), container, model), a), timeout=max(left, 60))
        except asyncio.TimeoutError:
            a.error = "خلص الوقت"
        await pp._record_cost(key, a, model)
        _set(jid, actual_cost_usd=round(meter.key_usd, 6))
        if a.error and not a.calls and not a.containers:
            code = int((re.match(r"OpenRouter (\d{3})", a.error) or [0, 0])[1])
            problem = a.error
            if code in (401, 402, 403) or (400 <= code < 500 and code not in (408, 429)):
                raise RuntimeError(a.error)
            await asyncio.sleep(min(10 * turn, max(0, left - 90)))
            continue
        known = a.containers or ([container] if container else [])
        try:
            data, name = await _fetch(key, known)
            problem = await run_in_threadpool(check, data, name)
            if not problem:
                return data, name
            best = best if best[0] else (data, name)
        except Exception as exc:
            problem = str(exc)[:300]
        container = known[-1] if known else ""
        _set(jid, message=f"في شي بدّو تصليح، عم نرجع نطلبه (المحاولة {turn + 1})")
        user = (_order(text, kind, given_file, sources) + f"\n\nهذه المحاولة رقم {turn + 1}" + (" في الحاوية نفسها؛ أكمل من /tmp/w." if container else ".")
                + f"\nما وجده الفحص عندنا: {problem}\n" + (f"آخر ما طبعه الشل: {a.last}\n" if a.last else "") + "أصلح السبب وتأكد أن الملف في ~/outputs/")
    raise RuntimeError(problem or "ما وصل ملف صالح")


class Ask(Exception):
    """The request is not clear: the question goes back to the person (only what OpenRouter took is charged)."""


async def _fast(key: str, text: str, kind: str, fname: str, fdata: bytes, fmime: str, sources: List[Dict[str, str]]) -> Tuple[bytes, str]:
    model = HEAVY_MODEL if kind == "heavy" else FAST_MODEL
    parts = ["طلب المستخدم:\n" + text.strip()]
    got = fast.text_of(fdata, fname, fmime) if fdata else ""
    if got:
        parts.append(f"محتوى الملف الذي أرسله ({fname}):\n" + got)
    if kind == "heavy":
        parts.append("المصادر الحقيقية الوحيدة المسموح الاستشهاد بها (APA، وقائمة مراجع في الآخر):\n" + ("\n".join(f"- {x['cite']} {x['url']}" for x in sources) if sources else "(لا توجد: لا تستشهد بأي مرجع، واكتب أن المراجع يضيفها الباحث)"))
    j = await pp._chat(key, {"model": model, "temperature": 0.2, "max_tokens": 16000 if kind == "heavy" else 8000, "response_format": {"type": "json_object"},
                             "messages": [{"role": "system", "content": fast.SPEC}, {"role": "user", "content": "\n\n".join(parts)}]}, 170)
    ai_meter.record(model, j.get("usage") or {}, on_key=True)
    spec = _loads(str(((j.get("choices") or [{}])[0].get("message") or {}).get("content") or ""))
    if not isinstance(spec, dict):
        raise RuntimeError("الجواب مش JSON")
    if spec.get("question") and not (spec.get("sheets") or spec.get("blocks")):
        raise Ask(str(spec["question"])[:300])
    data, name = await run_in_threadpool(fast.build, spec)
    bad = await run_in_threadpool(check, data, name)
    if bad:
        raise RuntimeError(bad)
    return data, name


async def _run(jid: str, key: str, text: str, kind: str, fname: str, fdata: bytes, fmime: str, hold: Optional[wallet.Hold],
               more: Optional[List[Tuple[bytes, str]]] = None, edit: bool = False) -> None:
    meter = ai_meter.Meter()
    ai_meter.METER.set(meter)
    token = secrets.token_urlsafe(24)
    cfg = wallet.config()
    mult = wallet._mult(cfg["prices"][SERVICE[kind]], cfg["rates"])
    budget = (0.95 * hold.held / mult) if hold else 1.0
    try:
        if kind == "photo":
            _set(jid, status="running", message="نبيل عم يلوّن ويصلّح الصورة")
            data, name = await _photo(key, fdata, fmime, text, more, edit), "NABIL_AI_" + os.path.splitext(_safe(fname))[0] + ("_edit.jpg" if edit else "_restored.jpg")
        else:
            given_file = None
            if fdata:
                if not pp._public_url():
                    raise RuntimeError("NABIL_PUBLIC_URL مش مضبوط: ما فينا نسلّم الملف لـOpenRouter")
                _IN[token] = (_safe(fname), fdata)
                given_file = {"name": _safe(fname), "url": f"{pp._public_url()}/api/jobs/in/{token}/{_safe(fname)}"}
            sources: List[Dict[str, str]] = []
            if kind == "heavy":
                _set(jid, status="running", message="نبيل عم يدوّر على مراجع حقيقية")
                try:
                    sources = await _sources(key, text)
                except Exception as exc:
                    logger.warning("jobs sources: %s", str(exc)[:200])
            _set(jid, status="running", message="نبيل عم يكتب ويبني الملف")
            data = b""
            if fast.fits(text, fname, fmime):                  # seconds: one answer, the file drawn here
                try:
                    data, name = await _fast(key, text, kind, fname, fdata, fmime, sources)
                except Ask:
                    raise
                except Exception as exc:
                    logger.warning("jobs fast road: %s", str(exc)[:200])
            if not data:                                       # PowerPoint, PDF, or the fast road failed: the shell
                data, name = await _build(jid, key, text, kind, given_file, sources, budget, meter)
        ext = os.path.splitext(name.lower())[1]
        _set(jid, status="finalizing", message="الملف وصل وانحفظ", result=data, out_name=name[:200], out_mime=OUT_EXT.get(ext, "application/octet-stream"),
             actual_cost_usd=round(meter.total_usd, 6))
    except Ask as q:
        if hold:
            await wallet.settle(hold, False, key_cost=meter.key_usd, provider="openrouter", model=meter.models())
        _set(jid, status="failed", message="نبيل بدّو يعرف: " + str(q), error="question", actual_cost_usd=round(meter.total_usd, 6))
        return
    except Exception as exc:
        logger.exception("job %s failed", jid)
        if hold:
            await wallet.settle(hold, False, key_cost=meter.key_usd, provider="openrouter", model=meter.models())
        _set(jid, status="failed", message=SORRY, error=str(exc)[:500], actual_cost_usd=round(meter.total_usd, 6))
        return
    finally:
        _IN.pop(token, None)
    paid = await wallet.settle(hold, True, real_cost=meter.total_usd, key_cost=meter.key_usd, provider="openrouter", model=meter.models()) if hold else {}
    _set(jid, status="completed", message="جاهز! نزّل الملف.", charged_usd=float(paid.get("charged") or 0))


# ---------------- endpoints ----------------
class Order(BaseModel):
    request: str = Field(min_length=3, max_length=6000)
    file_name: str = Field(default="", max_length=200)
    file_mime: str = Field(default="", max_length=120)
    file_b64: str = Field(default="", max_length=17_000_000)
    file2_mime: str = Field(default="", max_length=120)           # a second photo (merging two photos)
    file2_b64: str = Field(default="", max_length=17_000_000)
    mode: str = Field(default="", max_length=20)                  # "photo": the photo studio (any edit), else decided from the words


_TASKS: set = set()
_LIVE: set = set()


async def _spawn(jid: str, work) -> None:
    """The job runs in the background of this process (tests replace this to run it at once)."""
    task = asyncio.get_running_loop().create_task(work)
    _TASKS.add(task); _LIVE.add(jid)
    task.add_done_callback(lambda t: (_TASKS.discard(t), _LIVE.discard(jid)))


@router.post("/api/student/code/jobs")
async def start(o: Order, request: Request):
    row = osk._row_for(request)
    if row.status != "active":
        raise HTTPException(status_code=402, detail={"wallet": "empty", "message": wallet.NEW_CODE, "phone": "70114995"})
    data = b""
    if o.file_b64:
        try:
            data = base64.b64decode(o.file_b64.split(",", 1)[-1], validate=False)
        except ValueError:
            raise HTTPException(status_code=400, detail="الملف ما انقرا. جرّب ترفعه كمان مرة.")
        if len(data) > MAX_IN:
            raise HTTPException(status_code=413, detail="الملف أكبر من 12 ميغا.")
    kind = kind_of(o.request, o.file_mime if data else "")
    more: List[Tuple[bytes, str]] = []
    if o.mode == "photo":
        if not data or not (o.file_mime or "").startswith("image/"):
            raise HTTPException(status_code=400, detail="ارفع الصورة أول شي.")
        kind = "photo"
        if o.file2_b64:
            try:
                more = [(base64.b64decode(o.file2_b64.split(",", 1)[-1], validate=False), o.file2_mime or "image/jpeg")]
            except ValueError:
                raise HTTPException(status_code=400, detail="الصورة التانية ما انقرت.")
            if len(more[0][0]) > MAX_IN:
                raise HTTPException(status_code=413, detail="الصورة التانية أكبر من 12 ميغا.")
    if kind == "photo" and not data:
        kind = "file"
    op = (request.headers.get("x-nabil-op", "") or secrets.token_hex(12))[:120]
    with _engine().connect() as c:
        old = c.execute(select(jobs.c.id, jobs.c.status).where(jobs.c.op_id == op, jobs.c.code_id == row.id)).first()
    if old:
        return {"job_id": old.id, "status": old.status, "kind": kind}
    if not row.key_encrypted:
        raise HTTPException(status_code=409, detail="هالكود بلا مفتاح. تواصل مع الأستاذ نبيل.")
    key = osk._cipher().decrypt(row.key_encrypted.encode()).decode()
    h = await wallet.hold(row, SERVICE[kind], 1, op, request.headers.get("x-nabil-approve", "") == "1") if wallet.enabled() else None
    jid = secrets.token_urlsafe(24)
    with _engine().begin() as c:
        c.execute(insert(jobs).values(id=jid, code_id=row.id, op_id=op, kind=kind, status="queued", message="وصل طلبك", request=o.request.strip()[:6000],
                                      in_name=(o.file_name or "")[:200] or None, created_at=_now(), updated_at=_now()))
    await _spawn(jid, _run(jid, key, o.request, kind, o.file_name, data, o.file_mime, h, more, o.mode == "photo"))
    return {"job_id": jid, "status": "queued", "kind": kind}


@router.get("/api/student/code/jobs/{jid}")
async def status(jid: str, request: Request):
    row = osk._row_for(request)
    j = _job(jid, row.id)
    if not j:
        raise HTTPException(status_code=404, detail="ما في شغل بهالرقم على كودك.")
    age = (_now() - (wallet._aware(j.updated_at) or _now())).total_seconds()
    if j.status in ("queued", "running") and (age > TOTAL_SECONDS + 180 or (jid not in _LIVE and age > 90)):   # a long shell answer is silent for minutes: only a restart or the whole time limit stops it
        if wallet.enabled():
            await wallet.settle(wallet.Hold(row.id, j.op_id, SERVICE[j.kind], 0.0), False, key_cost=float(j.actual_cost_usd or 0), provider="restart")
        _set(jid, status="failed", message=SORRY, error="stopped before the file was ready")
        j = _job(jid, row.id)
    elif j.status == "finalizing" and age > 60:
        paid = await wallet.settle(wallet.Hold(row.id, j.op_id, SERVICE[j.kind], 0.0), True, real_cost=j.actual_cost_usd, key_cost=float(j.actual_cost_usd or 0), provider="openrouter") if wallet.enabled() else {}
        _set(jid, status="completed", message="جاهز! نزّل الملف.", charged_usd=float(paid.get("charged") or 0))
        j = _job(jid, row.id)
    return {"job_id": j.id, "status": j.status, "message": j.message, "kind": j.kind, "file": j.out_name,
            "seconds": int((_now() - (wallet._aware(j.created_at) or _now())).total_seconds())}


@router.get("/api/student/code/jobs/{jid}/download")
async def download(jid: str, request: Request):
    row = osk._row_for(request)
    with _engine().connect() as c:
        j = c.execute(select(jobs.c.result, jobs.c.status, jobs.c.out_name, jobs.c.out_mime).where(jobs.c.id == jid, jobs.c.code_id == row.id)).first()
    if not j:
        raise HTTPException(status_code=404, detail="ما في شغل بهالرقم على كودك.")
    if j.status not in ("completed", "finalizing") or not j.result:
        raise HTTPException(status_code=409, detail="الملف لسّا ما جهز.")
    name = _safe(j.out_name or "NABIL_AI_file")
    return Response(content=j.result, media_type=j.out_mime or "application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@router.get("/api/student/code/jobs")
async def mine(request: Request):
    row = osk._row_for(request)
    with _engine().connect() as c:
        rs = c.execute(select(jobs.c.id, jobs.c.kind, jobs.c.request, jobs.c.out_name, jobs.c.created_at).where(
            jobs.c.code_id == row.id, jobs.c.status == "completed").order_by(jobs.c.created_at.desc()).limit(50)).fetchall()
    return {"items": [{"job_id": r.id, "kind": r.kind, "request": (r.request or "")[:120], "file": r.out_name,
                       "created_at": r.created_at.isoformat() if r.created_at else None} for r in rs]}


@router.get("/jobs")
async def page():
    return FileResponse(Path(__file__).resolve().parent / "static" / "jobs.html", headers={"Cache-Control": "no-store"})   # a phone never keeps an old copy
