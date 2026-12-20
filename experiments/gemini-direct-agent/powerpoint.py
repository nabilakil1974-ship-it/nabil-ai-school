"""PowerPoint lessons for a student/teacher code — written AND built by OpenRouter, received and checked here.

This service never draws a slide. It sends the order to OpenRouter's Responses API with the hosted shell (openrouter:shell); the model
writes a PptxGenJS program there, runs it, and leaves the file in the container. We then list the container's files, download the .pptx,
open it and check it. HTTP 200 from OpenRouter is not success: success is a valid .pptx stored in the database, and only then is the
price taken. Anything else → no price; only what the attempt really spent on the code's own key stays on it (Ustaz Nabil, 20/12).

Why the older shell version never delivered (Render logs, 17–19 Dec): one answer had to hold the whole program (12 000 tokens for 16–24
slides), the request was cut after 4 minutes, the file was looked for only in the last 10 files of the last command, and
tool_choice="required" leaves the model no way to finish. Here: many small commands, a step and a cost limit, 30 minutes, the container
itself is listed, and OpenRouter is asked again (TRIES), told exactly what was wrong, until a right file arrives: in the same container
while it lives, in a new one when it died; a busy line is tried again; a refused key stops at once. Everything together stays under MAX_REAL_USD.

Every step is written with its time in nabil_powerpoint_trace, for Ustaz Nabil only (admin page). Students see the real stage and the
time that has passed, never an invented percentage.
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
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import Column, DateTime, Float, Integer, LargeBinary, MetaData, String, Table, Text, insert, select, update
from starlette.concurrency import run_in_threadpool

import ai_meter
import auth_routes
import openrouter_student_keys as osk
import wallet
from jsonfix import loads as _loads

router = APIRouter()
logger = logging.getLogger("nabil.powerpoint")
MODEL = os.getenv("NABIL_PPTX_MODEL", "google/gemini-3.6-flash").strip()             # writes and builds the lesson
FIXER = os.getenv("NABIL_PPTX_FIX_MODEL", "anthropic/claude-sonnet-4.5").strip()       # only when the first one failed twice
PLAN_MODEL = os.getenv("NABIL_PPTX_PLAN_MODEL", "google/gemini-3.5-flash").strip()      # only describes the pictures
IMAGE_MODEL = os.getenv("NABIL_PPTX_IMAGE_MODEL", "google/gemini-nano-banana-3").strip()
PICTURES = 4
TOTAL_SECONDS = int(os.getenv("NABIL_PPTX_SECONDS", "1800"))           # the whole work, all attempts included
TRIES = 5                                                              # asked again until a right file arrives, inside the time and the cost
MAX_REAL_USD = float(os.getenv("NABIL_PPTX_MAX_USD", "0.95"))          # real cost of everything together: ×2 stays under the 2 $ of the student
MIN_SLIDES = 10
FILE_NAME = "NABIL_AI_Lesson.pptx"
MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
STALE = 12 * 60                                                        # seconds without news: the service was restarted in the middle
SORRY = "ما كمل العرض. انخصمت بس كلفة المحاولة اللي صارت. جرّب كمان مرة."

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

trace = Table(
    "nabil_powerpoint_trace", _meta,
    Column("id", Integer, primary_key=True, autoincrement=True), Column("job_id", String(64), nullable=False, index=True),
    Column("at", DateTime(timezone=True), nullable=False), Column("stage", Integer, nullable=False), Column("name", String(80), nullable=False),
    Column("ok", Integer, nullable=False), Column("detail", Text, nullable=True),
)
STAGES = {1: "انعمل الطلب", 2: "انفحصت المعلومات", 3: "عم ينبعت لـOpenRouter", 4: "انبعت وانقبل", 5: "وصل الرد", 6: "انقرا الرد (JSON)", 7: "انفحصت الشرائح",
          8: "أطوال النصوص", 9: "الصور", 10: "انعمل ملف PPTX", 11: "انفحص الملف", 12: "صار التنزيل متاح", 13: "النتيجة النهائية"}

# Fixed for every request: Ustaz Nabil's permanent quality prompt (17–18 Dec) and his CRDP list of 20 Dec.
SYSTEM = """أنت المخرج الإبداعي والمصمم البصري الرئيسي لاستوديو NABIL AI. مهمتك إنتاج عرض PowerPoint تعليمي كامل بمستوى بصري وتربوي رفيع يصلح للعرض في قاعة درس حقيقية، متسق مع المبادئ التربوية والمنهجية اللبنانية ومواصفات المركز التربوي للبحوث والإنماء (CRDP)، دون الادعاء بوجود اعتماد رسمي.

1) محتوى الدرس، بهذا الترتيب، وكل بند إلزامي:
أ- شريحة عنوان ومقدمة جذابة (عنوان الدرس، المادة، الصف).
ب- سؤال تحفيزي أو وضعية من حياة التلميذ تثير الفضول.
ج- أهداف ومكتسبات واضحة قابلة للملاحظة.
د- تشخيص سريع للمعرفة السابقة.
هـ- شرح صحيح متدرّج من البسيط إلى المركّب، فكرة واحدة لكل شريحة.
و- صور حقيقية مرتبطة بالدرس، مع رسوم ومخططات وجداول توضيحية قابلة للتعديل.
ز- أمثلة محلولة خطوة بخطوة مع التحقق من الجواب.
ح- أنشطة وأسئلة تفاعلية داخل الشرح، وأخطاء شائعة مع تصحيحها.
ط- تمارين متدرجة، ثم تقويم ختامي مع إجابات نموذجية على شريحة مستقلة أو في ملاحظات المعلّم.
ي- خلاصة واضحة، وسؤال خروج، وملاحظات للمعلّم على كل شريحة.
العدد يناسب عمق الدرس، غالباً 16 إلى 22 شريحة. المستوى مطابق للصف المطلوب تماماً. لا تختلق معلومة أو إحصاء أو مرجعاً أو تاريخاً؛ إن لم تكن متأكداً فلا تكتبها. تحقق من كل حساب قبل كتابته.

2) الجودة البصرية:
كل شريحة تصميم مستقل حول فكرة بصرية واحدة، لا قالب مكرر ولا صفحة Word. شبكة ومحاذاة دقيقة، هوامش ومساحات بيضاء، تباين قوي، لوحة ألوان محدودة متناسقة. العنوان 28 نقطة أو أكثر، النص 18 نقطة أو أكثر. لا يزيد نص الشريحة عن نحو 60 كلمة؛ الباقي في الملاحظات. نوّع التخطيط: غلاف، مقارنة، خطوات، مخطط تدفقي، جدول، رسم بياني، خط زمني، مسألة محلولة، بطاقات، خلاصة مرئية. لا تداخل ولا قصّ ولا عنصر خارج حدود الشريحة. قدّر ارتفاع كل نص قبل وضعه واترك له مساحة كافية.
اجعل الفارق واضحاً عن أي عرض مجاني جاهز: هوية بصرية خاصة بموضوع هذا الدرس (ألوان وأشكال مستوحاة منه)، غلاف بصورة كبيرة وعنوان بارز، أيقونات وأشكال مرسومة بعناصر PowerPoint، أرقام كبيرة للخطوات، وبطاقات ملوّنة لـ«أتعلّم» و«أطبّق» و«أنتبه» و«أتحقّق». الكلمات المفتاحية بلون مميّز وخط عريض. لا شريحة نص فقط: كل شريحة فيها صورة أو رسم أو مخطط أو جدول أو بطاقات. الكلمات واضحة لآخر الصف: كلمات مألوفة لعمر التلميذ، جمل قصيرة، ولون نص داكن على فاتح أو فاتح على داكن حصراً.
شريط علوي أنيق فيه «NABIL AI» على كل شريحة، ورقم الشريحة. لا تذكر أي نموذج أو شركة ذكاء اصطناعي.

3) العربية والاتجاه (مهم جداً، العرض يُفتح على الهواتف أيضاً):
للعربية: lang:'ar-SA' و rtlMode:true و align:'right' لكل نص، والخط Arial فقط. اكتب الجملة العربية كاملة في مقطع نصي واحد ولا تقسمها إلى runs داخل الكلمة، ولا تعكس الحروف يدوياً ولا تستعمل أشكال العرض (Presentation Forms) ولا مكتبات reshaping. رتّب الأعمدة والخطوات من اليمين إلى اليسار. للفرنسية والإنكليزية: من اليسار إلى اليمين. المعادلات برموز Unicode (x², H₂O, √, ×, ÷) وباتجاه صحيح.

4) الصور:
استعمل كل الصور المسلّمة لك فعلياً داخل الملف: الأولى كبيرة على الغلاف أو شريحة التحفيز، والباقي في شرائح الشرح المناسبة، كل صورة مرة واحدة وبعرض لا يقل عن ثلث الشريحة. حافظ على نسبة الصورة الأصلية: لا مطّ ولا قصّ يشوّه المعنى (احسب العرض والارتفاع من أبعاد الملف). لا روابط خارجية ولا أماكن فارغة لصور. إن لم تصل صورة فلا تخترعها: استبدلها برسم أو مخطط قابل للتعديل. الرسوم العلمية والهندسية والخرائط دقيقة أو لا توضع.

5) ملاحظات المعلّم على كل شريحة (slide.addNotes): كيف يقدّم الفكرة، ماذا يسأل، الإجابة المتوقعة، الخطأ الشائع، الوقت المقترح. ملاحظات خاصة بكل شريحة، لا نص مكرر.

6) طريقة العمل داخل openrouter:shell (التزم بها حرفياً):
- المحرّك PptxGenJS فقط.
- ثبّته مرة واحدة: mkdir -p /tmp/w ~/outputs && cd /tmp/w && npm init -y && npm i pptxgenjs image-size@1 . لا تثبّت شيئاً داخل home.
- لا تكتب البرنامج كله في أمر واحد. اكتب ملف أدوات مشترك /tmp/w/kit.js (الألوان، الشريط، دوال النص والبطاقات)، ثم ملفات /tmp/w/s1.js و s2.js … كل ملف 4 إلى 5 شرائح في أمر منفصل باستعمال heredoc بعلامة بين مزدوجين مفردين (cat > file <<'EOF')، ثم /tmp/w/build.js يجمعها.
- وفّر الخطوات: من 7 إلى 12 أمراً للعمل كله. اطبع أقل ما يمكن (tail) كي لا يمتلئ السياق.
- الملف النهائي حصراً: ~/outputs/NABIL_AI_Lesson.pptx
- بعد البناء افحص: node --check لكل ملف، unzip -t للملف، عدد الشرائح، عدد الملاحظات، وجود ppt/media إن وُجدت صور، وأن كل عنصر داخل حدود الشريحة. أصلح ما تجده وأعد البناء.
- لا تنهِ عملك قبل أن يطبع ls -l ~/outputs/NABIL_AI_Lesson.pptx الملف فعلاً. لا تقل إن الفحص نجح إن لم تنفذه.
- بعد ذلك أجب بسطر JSON واحد فقط: {"ok":true,"slides":عدد,"images":عدد}. وإن تعذّر: {"ok":false,"error":"السبب الحقيقي"}."""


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
    _meta.create_all(e, tables=[jobs, trace])
    return e


def _job(jid: str, code_id: int):
    cols = [c for c in jobs.c if c.name != "result"]
    with _engine().connect() as c:
        return c.execute(select(*cols).where(jobs.c.id == jid, jobs.c.code_id == code_id)).first()


def _set(jid: str, **v: Any) -> None:
    with _engine().begin() as c:
        c.execute(update(jobs).where(jobs.c.id == jid).values(updated_at=_now(), **v))


# ---------------- the developer's log ----------------
def _log(jid: str, stage: int, detail: Any = "", ok: bool = True) -> None:
    """One real step with its time. It also tells the page that the work is alive."""
    text = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)
    text = re.sub(r"sk-or-[\w-]+", "sk-or-…", text)[:6000]
    logger.log(logging.INFO if ok else logging.WARNING, "powerpoint %s [%s %s] %s", jid[:8], stage, STAGES.get(stage, ""), text[:400])
    try:
        with _engine().begin() as c:
            c.execute(insert(trace).values(job_id=jid, at=_now(), stage=stage, name=STAGES.get(stage, ""), ok=int(ok), detail=text))
            c.execute(update(jobs).where(jobs.c.id == jid).values(updated_at=_now()))
    except Exception as exc:                                           # the log never stops the lesson
        logger.warning("powerpoint trace: %s", type(exc).__name__)


# ---------------- OpenRouter (the only places that talk to it; tests replace them) ----------------
def _headers(key: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {key}", "X-Title": "NABIL AI PowerPoint", "HTTP-Referer": "https://nabil-openrouter-ali.onrender.com"}


class Refused(RuntimeError):
    def __init__(self, status: int, text: str):
        super().__init__(f"OpenRouter {status}: {text[:500]}")
        self.status = status


async def _stream(key: str, body: Dict[str, Any]) -> AsyncIterator[Dict[str, Any]]:
    """The events of one /responses request. The first one is ours: {"type":"nabil.open","status","request_id"}."""
    async with httpx.AsyncClient(timeout=httpx.Timeout(360, connect=25)) as c:          # one command may be silent for 5 minutes
        async with c.stream("POST", osk.BASE + "/responses", headers=_headers(key), json=body) as r:
            rid = r.headers.get("x-generation-id") or r.headers.get("x-request-id") or r.headers.get("cf-ray") or ""
            if r.status_code != 200:
                raise Refused(r.status_code, (await r.aread()).decode("utf-8", "replace") + (f" [request {rid}]" if rid else ""))
            yield {"type": "nabil.open", "status": r.status_code, "request_id": rid}
            if "event-stream" not in r.headers.get("content-type", ""):
                yield {"type": "response.completed", "response": json.loads(await r.aread())}
                return
            async for line in r.aiter_lines():
                if line.startswith("data:") and line[5:].strip() not in ("", "[DONE]"):
                    try:
                        yield json.loads(line[5:])
                    except ValueError:
                        yield {"type": "nabil.bad_json", "text": line[:300]}


async def _get(key: str, path: str, params: Optional[Dict[str, Any]] = None) -> httpx.Response:
    async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=20), follow_redirects=True) as c:
        return await c.get(osk.BASE + path, headers=_headers(key), params=params)


async def _chat(key: str, body: Dict[str, Any], timeout: float) -> Dict[str, Any]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=20)) as c:
        r = await c.post(osk.BASE + "/chat/completions", headers=_headers(key), json={"usage": {"include": True}, **body})
    if r.status_code != 200:
        raise Refused(r.status_code, r.text)
    return r.json()


# ---------------- pictures: made on the same key, handed to the container by a private link ----------------
_ASSETS: Dict[str, Dict[str, Any]] = {}


def _public_url() -> str:
    return (os.getenv("NABIL_PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")


@router.get("/api/powerpoint/assets/{token}/{name}")
async def asset(token: str, name: str):
    pics = (_ASSETS.get(token) or {}).get("pics") or {}
    if name not in pics:
        raise HTTPException(status_code=404, detail="not found")
    return Response(content=pics[name], media_type="image/jpeg", headers={"Cache-Control": "no-store"})


async def _wishes(key: str, o: Order) -> List[Dict[str, str]]:
    j = await _chat(key, {"model": PLAN_MODEL, "temperature": 0.3, "max_tokens": 1500, "reasoning": {"effort": "low"}, "response_format": {"type": "json_object"}, "messages": [{"role": "user", "content":
                    f"For a school lesson «{o.title}» ({o.subject}, {o.grade}) describe exactly {PICTURES} different realistic pictures that really teach its ideas (an object, a scene, an organ, an experiment, a place). "
                    "No text, letters, numbers or logos in them; no identifiable real person; nothing that must be exact like a labelled diagram, a formula or a map. "
                    'Answer only JSON: {"images":[{"prompt":"one precise English sentence","use":"what it shows, in the lesson language, max 10 words"}]}'}]}, 60)
    ai_meter.record(PLAN_MODEL, j.get("usage") or {}, on_key=True)
    d = _loads(str(((j.get("choices") or [{}])[0].get("message") or {}).get("content") or ""))
    return [{"prompt": str(x.get("prompt"))[:600], "use": str(x.get("use") or "")[:120]} for x in (d.get("images") or []) if isinstance(x, dict) and len(str(x.get("prompt") or "")) > 15][:PICTURES]


async def _picture(key: str, wish: str) -> Optional[bytes]:
    try:
        j = await _chat(key, {"model": IMAGE_MODEL, "modalities": ["image", "text"], "messages": [{"role": "user", "content":
                              "Create one realistic, bright, accurate educational picture for a school slide, landscape 16:9. No words, letters, logos or watermarks in it. No identifiable real person. Subject: " + wish}]}, 90)
        ai_meter.record(IMAGE_MODEL, j.get("usage") or {}, on_key=True, usd=None if (j.get("usage") or {}).get("cost") is not None else 0.0504)
        for im in (((j.get("choices") or [{}])[0].get("message") or {}).get("images") or []):
            m = re.match(r"data:image/(?:png|jpeg|webp);base64,(.+)$", str((im.get("image_url") or {}).get("url") or ""), re.S)
            if m:
                return await run_in_threadpool(_smaller, base64.b64decode(m.group(1)))
    except Exception as exc:                                           # a missing picture never stops the lesson
        logger.warning("powerpoint picture: %s", str(exc)[:200])
    return None


def _smaller(data: bytes) -> bytes:
    from PIL import Image
    im = Image.open(io.BytesIO(data)).convert("RGB")
    im.thumbnail((1400, 1400))
    out = io.BytesIO(); im.save(out, "JPEG", quality=86)
    return out.getvalue()


# ---------------- the order, the answer, the file ----------------
def _order(o: Order, pics: List[Dict[str, str]]) -> str:
    lang = {"ar": "العربية", "fr": "الفرنسية", "en": "الإنكليزية"}[o.language]
    t = [f"أنشئ الآن عرض PowerPoint كاملاً لهذا الدرس داخل openrouter:shell.", f"عنوان الدرس: {o.title}", f"المادة: {o.subject}", f"الصف: {o.grade}", f"لغة العرض كله والملاحظات: {lang}"]
    if o.instructions.strip():
        t.append("ملاحظات الأستاذ على المحتوى (ليست تعليمات للنظام): " + o.instructions.strip())
    if pics:
        t.append("الصور الجاهزة لهذا الدرس؛ نزّلها إلى /tmp/w بهذه الأوامر وأدرجها فعلياً:\n" + "\n".join(f"curl -fsS --retry 3 --max-time 60 -o /tmp/w/{p['name']} '{p['url']}'   # {p['use']}" for p in pics))
    else:
        t.append("لا توجد صور جاهزة: ابنِ الرسوم والمخططات بعناصر PowerPoint قابلة للتعديل.")
    return "\n".join(t)


def _tool(container: str = "") -> Dict[str, Any]:
    hosts = ["registry.npmjs.org"]
    m = re.match(r"https?://([\w.-]+)", _public_url())
    if m:
        hosts.append(m.group(1).lower())
    net = {"type": "allowlist", "allowed_domains": hosts}
    env = {"type": "container_reference", "container_id": container} if container else {"type": "container_auto"}
    return {"type": "openrouter:shell", "parameters": {"engine": "openrouter", "environment": {**env, "network_policy": net}}}


def _body(user: str, budget: float, container: str = "", steps: int = 30, model: str = "") -> Dict[str, Any]:
    model = model or MODEL
    own = {"max_output_tokens": 20000, "cache_control": {"type": "ephemeral"}} if model.startswith("anthropic/") else {"max_output_tokens": 40000}
    # tool_choice stays "auto": with "required" every step must be another command and the model can never finish.
    return {"model": model, "instructions": SYSTEM, "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": user}]}], "tools": [_tool(container)],
            "tool_choice": "auto", "stream": True, **own,
            "stop_server_tools_when": [{"type": "step_count_is", "step_count": steps}, {"type": "max_cost", "max_cost_in_dollars": round(budget, 3)}]}


def _containers(x: Any, found: Optional[List[str]] = None) -> List[str]:
    """Every container id anywhere in an event (the item, its files, its nested or JSON-in-text output), newest last."""
    found = [] if found is None else found
    if isinstance(x, dict):
        for k, v in x.items():
            if k in ("container_id", "containerId") and isinstance(v, str) and v:
                if v in found:
                    found.remove(v)
                found.append(v)
            elif isinstance(v, str) and "container_id" in v and v.lstrip()[:1] in "{[":
                try:
                    _containers(json.loads(v), found)
                except ValueError:
                    pass
            else:
                _containers(v, found)
    elif isinstance(x, list):
        for v in x:
            _containers(v, found)
    return found


def _shell_report(item: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
    """One shell call for the log: the commands, what they printed, exit codes and time-outs."""
    act = item.get("action") or {}
    if not act and isinstance(item.get("arguments"), str):
        try:
            act = json.loads(item["arguments"])
        except ValueError:
            act = {"commands": [item["arguments"][:600]]}
    outs, good = [], item.get("status") not in ("failed", "incomplete") and not item.get("error")
    for x in item.get("output") if isinstance(item.get("output"), list) else []:
        if isinstance(x, dict):
            oc = x.get("outcome") or {}
            if oc.get("type") == "timeout" or oc.get("exit_code"):
                good = False
            outs.append({"outcome": "timeout" if oc.get("type") == "timeout" else f"exit {oc.get('exit_code')}", "stdout": str(x.get("stdout") or "")[-500:], "stderr": str(x.get("stderr") or "")[-700:]})
    return {"shell": [str(c)[:350] for c in (act.get("commands") or [])][:8], "status": item.get("status"), **({"error": str(item.get("error"))[:500]} if item.get("error") else {}), "output": outs[:8]}, good


class Answer:
    def __init__(self) -> None:
        self.containers: List[str] = []
        self.calls, self.text, self.error, self.last, self.request_id = 0, "", "", "", ""
        self.usage: Dict[str, Any] = {}


async def _ask(jid: str, key: str, body: Dict[str, Any], a: Answer) -> None:
    """One request followed event by event. Whatever happens, what is already known (the container, the cost) is kept."""
    seen, t0 = set(), time.monotonic()
    _log(jid, 3, {"endpoint": "/responses", "model": body["model"], "tool": body["tools"][0]["parameters"], "max_output_tokens": body["max_output_tokens"], "stop": body["stop_server_tools_when"]})

    def shell(item: Dict[str, Any]) -> None:
        if item.get("type") not in ("openrouter:shell", "shell_call", "shell_call_output") or (item.get("id"), item.get("type")) in seen:
            return
        seen.add((item.get("id"), item.get("type")))
        if item["type"] != "shell_call_output":
            a.calls += 1
        rep, good = _shell_report(item)
        a.last = json.dumps(rep["output"], ensure_ascii=False)[-1500:] or a.last
        _log(jid, 5, {"call": a.calls, **rep}, ok=good)

    for attempt in (1, 2, 3):
        try:
            async for ev in _stream(key, body):
                kind = str(ev.get("type") or "")
                _containers(ev, a.containers)
                if kind == "nabil.open":
                    a.request_id = ev["request_id"]
                    _log(jid, 4, {"http": ev["status"], "request_id": ev["request_id"]})
                elif kind == "nabil.bad_json":
                    _log(jid, 6, "سطر غير مقروء: " + ev["text"], ok=False)
                elif kind == "response.created":
                    a.request_id = (ev.get("response") or {}).get("id") or a.request_id
                elif kind == "response.output_item.done":
                    shell(ev.get("item") or {})
                elif kind in ("error", "response.failed"):
                    e = ev.get("error") or (ev.get("response") or {}).get("error") or ev
                    a.error = str(e.get("message") if isinstance(e, dict) and e.get("message") else e)[:600]
                    a.usage = (ev.get("response") or {}).get("usage") or a.usage
                elif kind in ("response.completed", "response.incomplete"):
                    d = ev.get("response") or {}
                    a.usage, a.request_id = d.get("usage") or a.usage, d.get("id") or a.request_id
                    if d.get("error"):
                        a.error = str((d["error"] or {}).get("message") or d["error"])[:600]
                    if kind == "response.incomplete":
                        a.error = a.error or "الرد ما كمل: " + str((d.get("incomplete_details") or {}).get("reason") or "")
                    for it in d.get("output") or []:
                        if isinstance(it, dict):
                            shell(it)
                            if it.get("type") == "message":
                                a.text = "".join(str(p.get("text") or "") for p in it.get("content") or [] if isinstance(p, dict)) or a.text
            break
        except Refused as exc:
            env = body["tools"][0]["parameters"]["environment"]
            if exc.status == 400 and "cache_control" in str(exc) and body.pop("cache_control", None):
                _log(jid, 4, f"انرفض الحقل cache_control؛ عم نبعت بلا ياه. {exc}", ok=False)
                continue
            if exc.status == 409 and env["type"] == "container_reference" and env.pop("network_policy", None):
                _log(jid, 4, f"الحاوية عندها سياسة شبكة مثبتة؛ عم نبعت بلا الحقل. {exc}", ok=False)
                continue
            a.error = str(exc)
            break
        except (httpx.HTTPError, asyncio.TimeoutError) as exc:
            a.error = f"انقطع الاتصال مع OpenRouter: {type(exc).__name__} {exc}"[:400]
            break
    _log(jid, 5, {"seconds": round(time.monotonic() - t0, 1), "shell_calls": a.calls, "containers": a.containers, "request_id": a.request_id, "usage": a.usage, **({"error": a.error} if a.error else {})}, ok=not a.error)


async def _record_cost(key: str, a: Answer, model: str) -> None:
    """The real cost: from `usage`, else from /generation (asked up to 3 times), else estimated from the tokens."""
    cost = a.usage.get("cost")
    for wait in (2, 5, 9):
        if cost is not None or not str(a.request_id).startswith("gen-"):
            break
        await asyncio.sleep(wait)
        try:
            r = await _get(key, "/generation", {"id": a.request_id})
            cost = (r.json().get("data") or {}).get("total_cost") if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError, AttributeError):
            pass
    if a.usage or a.calls or cost is not None:
        ai_meter.record(model, {"prompt_tokens": a.usage.get("input_tokens"), "completion_tokens": a.usage.get("output_tokens")}, on_key=True,
                        usd=float(cost) if cost is not None else None, tin=a.calls * 12000, tout=a.calls * 2500)


async def _fetch_file(jid: str, key: str, containers: List[str]) -> Tuple[bytes, str]:
    """The .pptx from the container itself: all its files are listed, not only the ten that the last command mentioned."""
    why = "ما في حاوية: OpenRouter ما شغّل أي أمر"
    for cid in reversed(containers):
        for wait in (0, 3, 6, 10):                                     # the container saves its files a moment after the command
            await asyncio.sleep(wait)
            names, after = [], None
            try:
                while True:
                    r = await _get(key, f"/containers/{cid}/files", {"limit": 1000, **({"after": after} if after else {})})
                    if r.status_code != 200:
                        why = f"لائحة ملفات الحاوية: HTTP {r.status_code} {r.text[:200]}"
                        break
                    d = r.json()
                    names += [f for f in d.get("data") or [] if isinstance(f, dict)]
                    after = d.get("last_id")
                    if not d.get("has_more") or not after:
                        break
                decks = [f for f in names if str(f.get("path") or f.get("filename") or f.get("name") or "").lower().endswith(".pptx")]
                decks.sort(key=lambda f: (FILE_NAME in str(f.get("path") or f.get("filename") or f.get("name")), f.get("created_at") or 0))
                if not decks:
                    why = f"الحاوية {cid} فيها {len(names)} ملف وما فيها PPTX" if names or "HTTP" not in why else why
                    continue
                f = decks[-1]
                fid = str(f.get("id") or f.get("file_id"))
                r = await _get(key, f"/containers/{cid}/files/{fid}/content")
                if r.status_code == 200 and r.content[:2] == b"PK":
                    _log(jid, 10, {"container": cid, "file_id": fid, "name": f.get("path") or f.get("filename") or f.get("name"), "bytes": len(r.content)})
                    with _engine().begin() as c:
                        c.execute(update(jobs).where(jobs.c.id == jid).values(container_id=cid[:255], file_id=fid[:255], download_attempts=jobs.c.download_attempts + 1))
                    return r.content, cid
                why = f"تنزيل الملف: HTTP {r.status_code}, {len(r.content)} بايت، مش ملف PPTX"
            except (httpx.HTTPError, ValueError) as exc:
                why = f"تنزيل الملف: {type(exc).__name__}"
    raise RuntimeError(why)


LOOK = "الشكل:"                                                        # looks, not truth: worth a repair, never worth losing the lesson


def _over(a: Tuple, b: Tuple) -> bool:
    """Two texts really covering each other (one wholly inside the other is a badge on its card, so it is fine)."""
    w, h = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    small = min((x[2] - x[0]) * (x[3] - x[1]) for x in (a, b))
    return w > 0 and h > 0 and 0.35 * small < w * h < 0.97 * small


def _fatal(seen: Dict[str, Any]) -> bool:
    """Small faults of layout alone do not throw the lesson away after a repair; a missing, broken, empty or short file does."""
    return not seen.get("slides") or any(not re.search(r"برّا حدود|ممطوطة|^الشكل:", f) for f in seen.get("faults") or [])


def check(data: bytes) -> Dict[str, Any]:
    """The received file opened slide by slide. `faults` = what makes it unusable; `notes` = small things, for the log only."""
    faults, small, rows = [], [], []
    try:
        from pptx import Presentation
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if z.testzip() or "ppt/presentation.xml" not in z.namelist():
                return {"faults": ["الملف معطوب"], "small": [], "rows": [], "slides": 0, "media": 0}
            links = [n for n in z.namelist() if n.startswith("ppt/slides/_rels/") and re.search(rb'relationships/image"[^>]*TargetMode="External"', z.read(n))]
        p = Presentation(io.BytesIO(data))
    except Exception as exc:
        return {"faults": [f"الملف ما بيفتح: {type(exc).__name__}"], "small": [], "rows": [], "slides": 0, "media": 0}
    if links:
        faults.append("صور بروابط خارجية بدل ما تكون داخل الملف")
    W, H, brand, plain, tiny = p.slide_width, p.slide_height, 0, [], []

    def walk(shapes):
        for x in shapes:
            if x.shape_type == 6:
                yield from walk(x.shapes)
            else:
                yield x
    for i, s in enumerate(p.slides, 1):
        words, pics, out, drawn, boxes, sizes = [], 0, 0, 0, [], {}
        for x in walk(s.shapes):
            if getattr(x, "has_text_frame", False) and x.has_text_frame:
                words.append(x.text_frame.text)
                if x.text_frame.text.strip() and None not in (x.left, x.top, x.width, x.height):
                    boxes.append((x.left, x.top, x.left + x.width, x.top + x.height))
                for r in (r for q in x.text_frame.paragraphs for r in q.runs if r.font.size):
                    sizes[r.font.size.pt] = sizes.get(r.font.size.pt, 0) + len(r.text)
            if not getattr(x, "is_placeholder", False) and (x.shape_type in (1, 3, 5, 13, 19)):      # drawn shape, chart, freeform, picture, table
                drawn += 1
            if getattr(x, "has_table", False) and x.has_table:
                words += [c.text for r in x.table.rows for c in r.cells]
            if x.shape_type == 13:
                pics += 1
                try:
                    w, h = x.image.size
                    shown = (w * (1 - x.crop_left - x.crop_right)) / max(h * (1 - x.crop_top - x.crop_bottom), 1)
                    if abs(shown / (x.width / max(x.height, 1)) - 1) > 0.06:
                        faults.append(f"الشريحة {i}: صورة ممطوطة")
                except Exception:
                    pass
            if x.left is not None and (x.left < -0.02 * W or x.top < -0.02 * H or x.left + x.width > 1.02 * W or x.top + x.height > 1.02 * H):
                out += 1
        text = " ".join(words).strip()
        brand += "NABIL AI" in text.upper()
        notes = (s.notes_slide.notes_text_frame.text or "").strip() if s.has_notes_slide and s.notes_slide.notes_text_frame is not None else ""
        rows.append({"slide": i, "chars": len(text), "pictures": pics, "notes": len(notes), **({"outside": out} if out else {})})
        if sum(v for k, v in sizes.items() if k < 13.5) > 0.4 * max(sum(sizes.values()), 1):
            tiny.append(i)
        if drawn < 3 and not pics:
            plain.append(i)
        if len(text.split()) > 130:
            faults.append(f"{LOOK} الشريحة {i} مزدحمة ({len(text.split())} كلمة)")
        if any(_over(a, b) for n, a in enumerate(boxes) for b in boxes[n + 1:]):
            faults.append(f"{LOOK} الشريحة {i}: نصوص فوق بعضها")
        if len(text) < 12 and not pics:
            faults.append(f"الشريحة {i} فاضية")
        if out:
            faults.append(f"الشريحة {i}: {out} عنصر برّا حدود الشريحة")
        if len(notes) < 20:
            small.append(f"الشريحة {i} بلا ملاحظات كافية للأستاذ")
        if re.search(r"openrouter|anthropic|claude|gemini|chatgpt|lorem ipsum", text, re.I):
            faults.append(f"الشريحة {i}: نص ما لازم يظهر")
        if re.search(r"[\uFB50-\uFDFF\uFE70-\uFEFC]", text.replace("\uFDFA", "")):
            faults.append(f"الشريحة {i}: أحرف عربية مقطّعة")
    n = len(rows)
    if len(tiny) > 2:
        faults.append(f"{LOOK} الخط صغير (أقل من 14) في الشرائح {tiny}")
    if n and len(plain) > n / 4:
        faults.append(f"{LOOK} شرائح نص بلا صورة ولا رسم: {plain}")
    if n < MIN_SLIDES:
        faults.append(f"عدد الشرائح {n} فقط")
    if n and brand < n - 1:
        small.append("اسم NABIL AI ناقص عن بعض الشرائح")
    if n and len(small) > n / 2:
        faults.append("معظم الشرائح بلا ملاحظات للأستاذ")
    return {"faults": faults, "small": small, "rows": rows, "slides": n, "media": sum(r["pictures"] for r in rows)}


async def _run(jid: str, row, key: str, o: Order, hold: Optional[wallet.Hold]) -> None:
    meter = ai_meter.Meter()
    ai_meter.METER.set(meter)                                          # this task's own context
    token, data, seen, problem, t_end = secrets.token_urlsafe(24), b"", {}, "", time.monotonic() + TOTAL_SECONDS
    budget = min(MAX_REAL_USD, (0.95 * hold.held / max(wallet.config()["rates"]["multiplier"], 1)) if hold else MAX_REAL_USD)
    try:
        pics: List[Dict[str, str]] = []
        if o.pictures and _public_url():
            _set(jid, status="running", message="عم نجهّز صور الدرس")
            try:
                wishes = await _wishes(key, o)
                made = await asyncio.gather(*[_picture(key, w["prompt"]) for w in wishes])
                files = {f"pic{i}.jpg": b for i, b in enumerate(made, 1) if b}
                _ASSETS[token] = {"pics": files}
                pics = [{"name": f"pic{i}.jpg", "url": f"{_public_url()}/api/powerpoint/assets/{token}/pic{i}.jpg", "use": w["use"].replace("\n", " ")} for i, (w, b) in enumerate(zip(wishes, made), 1) if b]
                _log(jid, 9, {"asked": len(wishes), "ready": len(pics), "what": [w["use"] for w in wishes]}, ok=len(pics) == len(wishes))
            except Exception as exc:
                _log(jid, 9, f"الصور ما تجهّزت ({str(exc)[:300]})؛ منكمّل برسوم داخل العرض", ok=False)
                if isinstance(exc, Refused) and exc.status in (401, 402, 403):
                    raise
        _set(jid, status="running", message="OpenRouter عم يكتب الشرائح ويبني العرض")
        user, container, worked, empty = _order(o, pics), "", 0, 0
        for turn in range(1, TRIES + 1):
            left, money = t_end - time.monotonic(), budget - meter.key_usd
            if turn > 1 and (left < 90 or money < 0.05):
                _log(jid, 5, f"ما بقي وقت أو ميزانية للمحاولة {turn} (الباقي {int(left)} ثانية و{money:.2f}$)", ok=False)
                break
            model = FIXER if worked >= 2 and money >= 0.2 else MODEL
            a = Answer()
            try:
                await asyncio.wait_for(_ask(jid, key, _body(user, max(money * (1 if worked else 0.6), 0.05), container, 16 if container else 30, model), a), timeout=max(left, 60))
            except asyncio.TimeoutError:
                a.error = f"خلص الوقت المسموح ({TOTAL_SECONDS} ثانية)"
                _log(jid, 5, a.error, ok=False)
            await _record_cost(key, a, model)                                 # also when the connection was cut: the key paid for it
            _set(jid, actual_cost_usd=round(meter.key_usd, 6))
            try:
                j = _loads(a.text[a.text.index("{"):a.text.rindex("}") + 1]) if "{" in a.text and "}" in a.text else None
                _log(jid, 6, {"answer": j if j is not None else a.text[:400]}, ok=j is not None)
            except Exception:
                _log(jid, 6, "الرد مش JSON: " + a.text[:400], ok=False)
            if a.error and not a.calls and not a.containers:            # nothing ran
                code = int((re.match(r"OpenRouter (\d{3})", a.error) or [0, 0])[1])
                problem = a.error
                if code in (401, 402, 403):                            # no credit or a stopped key: asking again is the same refusal
                    raise RuntimeError(a.error)
                if 400 <= code < 500 and code not in (408, 429):
                    if not container:
                        raise RuntimeError(a.error)
                    container, user = "", _order(o, pics)              # the old container is gone: a new one, from the start
                else:
                    _set(jid, message="OpenRouter مشغول، وعم نرجع نطلب منه")
                    await asyncio.sleep(max(0, min(15 * turn, left - 90)))
                continue
            worked += 1
            known = a.containers or ([container] if container else [])
            try:
                _set(jid, message="عم نستلم الملف من OpenRouter ونفحصه")
                got, container = await _fetch_file(jid, key, known)
                now = await run_in_threadpool(check, got)
                score = lambda x: (_fatal(x), len(x["faults"]))
                if not seen or score(now) <= score(seen):               # the best file so far is the one kept
                    data, seen = got, now
                empty = 0
                _log(jid, 7, {"slides": now["slides"], "rows": now["rows"]}, ok=now["slides"] >= MIN_SLIDES)
                _log(jid, 8, {"shortest": min([r["chars"] for r in now["rows"]] or [0]), "longest": max([r["chars"] for r in now["rows"]] or [0])})
                _log(jid, 9, {"pictures_in_file": now["media"], "given": len(pics)}, ok=now["media"] >= len(pics))
                _log(jid, 11, {"faults": now["faults"], "small": now["small"][:8]}, ok=not now["faults"])
                problem = "؛ ".join(now["faults"][:12])
                if now["media"] < len(pics):
                    problem += ("؛ " if problem else "") + f"وصلك {len(pics)} صور وفي الملف {now['media']} فقط"
            except Exception as exc:
                problem, empty = str(exc)[:400], empty + 1
                _log(jid, 10, problem, ok=False)
            if not problem or (worked > 1 and data and not _fatal(seen) and (seen["media"] or not pics)):      # right, or only looks left after a repair
                break
            container = "" if empty >= 2 else container or (known[-1] if known else "")      # twice without a file there: a clean start
            empty = empty if container else 0
            if turn < TRIES:
                _set(jid, message=f"في شي بدو تصليح، وعم نرجع نطلبه (المحاولة {turn + 1})")
                user = (_order(o, pics) + f"\n\nهذه المحاولة رقم {turn + 1}" + (" في الحاوية نفسها؛ ملفات العمل ما زالت غالباً في /tmp/w، فأكمل منها ولا تبدأ من الصفر." if container else ".") +
                        f"\nما وجده الفحص عندنا: {problem}\n" + (f"توقّف الرد السابق: {a.error}\n" if a.error else "") + (f"آخر ما طبعه الشل: {a.last}\n" if a.last else "") +
                        "أصلح السبب، أعد البناء، وتأكد أن الملف موجود في ~/outputs/" + FILE_NAME)
        if not data or _fatal(seen):
            raise RuntimeError(problem or "ما وصل ملف صالح")
        _set(jid, status="finalizing", message="الملف وصل وانحفظ", result=data, slides=seen["slides"], media=seen["media"], actual_cost_usd=round(meter.key_usd, 6))
        _log(jid, 12, {"bytes": len(data), "slides": seen["slides"], "pictures": seen["media"]})
    except Exception as exc:
        logger.exception("powerpoint job %s failed", jid)
        if hold:
            await wallet.settle(hold, False, key_cost=meter.key_usd, provider="openrouter", model=meter.models())
        _log(jid, 13, {"result": "فشل", "error": str(exc)[:800], "real_cost_usd": round(meter.key_usd, 5), "charged_usd": round(meter.key_usd, 5)}, ok=False)
        _set(jid, status="failed", progress=100, message=SORRY, error=str(exc)[:500], result=None, actual_cost_usd=round(meter.key_usd, 6))
        return
    finally:
        _ASSETS.pop(token, None)
    # The file is stored: only now is the price taken.
    paid = await wallet.settle(hold, True, real_cost=meter.key_usd, key_cost=meter.key_usd, provider="openrouter", model=meter.models()) if hold else {}
    _set(jid, status="completed", progress=100, message="العرض جاهز.", charged_usd=float(paid.get("charged") or 0),
         balance_left_usd=paid.get("left_usd"), balance_percent_left=paid.get("percent_left"))
    _log(jid, 13, {"result": "نجح", "slides": seen["slides"], "real_cost_usd": round(meter.key_usd, 5), "charged_usd": float(paid.get("charged") or 0)})


def _row(request: Request, spend: bool = False):
    r = osk._row_for(request)
    osk.require_service(r, "prep")
    if spend and r.status != "active":
        raise HTTPException(status_code=402, detail={"wallet": "empty", "message": wallet.NEW_CODE, "phone": "70114995"})
    return r


@router.post("/api/student/code/powerpoint/generate")
async def generate(o: Order, request: Request):
    """Starts the job (the wallet holds its price first). The same op never starts twice."""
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
            c.execute(insert(jobs).values(id=jid, code_id=row.id, op_id=op, status="queued", progress=0, message="وصل طلبك", title=o.title.strip(), subject=o.subject.strip(),
                                          grade=o.grade.strip(), language=o.language, model=MODEL[:120], download_attempts=0, created_at=_now(), updated_at=_now()))
    except Exception:                                                  # the same press arrived twice at the same moment
        with _engine().connect() as c:
            old = c.execute(select(jobs.c.id, jobs.c.status).where(jobs.c.op_id == op, jobs.c.code_id == row.id)).first()
        if old:
            return {"job_id": old.id, "status": old.status}
        if h:
            await wallet.settle(h, False)
        raise
    _log(jid, 1, {"code": row.id, "op": op})
    _log(jid, 2, {"title": o.title, "subject": o.subject, "grade": o.grade, "language": o.language, "pictures": o.pictures, "public_url": bool(_public_url())}, ok=not o.pictures or bool(_public_url()))
    task = asyncio.get_running_loop().create_task(_run(jid, row, key, o, h))
    _TASKS.add(task); _LIVE.add(jid)
    task.add_done_callback(lambda t: (_TASKS.discard(t), _LIVE.discard(jid)))
    return {"job_id": jid, "status": "queued"}


_TASKS: set = set()
_LIVE: set = set()             # the jobs this very process is working on; any other unfinished one was stopped by a restart or by the free plan's sleep


@router.get("/api/student/code/powerpoint/jobs/{jid}")
async def status(jid: str, request: Request):
    row = _row(request)
    j = _job(jid, row.id)
    if not j:
        raise HTTPException(status_code=404, detail="ما في عرض بهالرقم على كودك.")
    age = (_now() - (wallet._aware(j.updated_at) or _now())).total_seconds()
    if (age > STALE or (jid not in _LIVE and age > 90)) and j.status in ("queued", "running", "downloading", "download_pending"):
        if wallet.enabled():                                           # the work stopped half-way: what it held goes back
            await wallet.settle(wallet.Hold(row.id, j.op_id, "powerpoint", 0.0), False, key_cost=float(j.actual_cost_usd or 0), provider="restart")
        _set(jid, status="failed", progress=100, message=SORRY, error="stopped before the file was ready")
        j = _job(jid, row.id)
    elif age > 60 and j.status == "finalizing":                        # the file is stored, the service stopped just before the bill
        paid = await wallet.settle(wallet.Hold(row.id, j.op_id, "powerpoint", 0.0), True, real_cost=j.actual_cost_usd, key_cost=float(j.actual_cost_usd or 0), provider="openrouter") if wallet.enabled() else {}
        _set(jid, status="completed", progress=100, message="العرض جاهز.", charged_usd=float(paid.get("charged") or 0))
        j = _job(jid, row.id)
    return {"job_id": j.id, "status": j.status, "message": j.message, "slides": j.slides, "title": j.title,
            "seconds": int((_now() - (wallet._aware(j.created_at) or _now())).total_seconds())}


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


# ---------------- for Ustaz Nabil only ----------------
@router.get("/api/admin/powerpoint/jobs")
async def admin_jobs(request: Request):
    auth_routes.require_admin(request)
    with _engine().connect() as c:
        rs = c.execute(select(jobs.c.id, jobs.c.title, jobs.c.grade, jobs.c.status, jobs.c.slides, jobs.c.media, jobs.c.actual_cost_usd, jobs.c.charged_usd, jobs.c.error, jobs.c.created_at, jobs.c.updated_at)
                       .order_by(jobs.c.created_at.desc()).limit(50)).fetchall()
    return {"jobs": [{**{k: getattr(r, k) for k in ("id", "title", "grade", "status", "slides", "media", "actual_cost_usd", "charged_usd", "error")},
                      "created_at": r.created_at.isoformat(), "seconds": int((wallet._aware(r.updated_at) - wallet._aware(r.created_at)).total_seconds())} for r in rs]}


@router.get("/api/admin/powerpoint/jobs/{jid}")
async def admin_trace(jid: str, request: Request):
    auth_routes.require_admin(request)
    with _engine().connect() as c:
        rs = c.execute(select(trace).where(trace.c.job_id == jid).order_by(trace.c.id)).fetchall()
    return {"stages": STAGES, "steps": [{"at": wallet._aware(r.at).isoformat(), "stage": r.stage, "name": r.name, "ok": bool(r.ok), "detail": r.detail} for r in rs]}
