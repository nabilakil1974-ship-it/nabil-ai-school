"""Standalone NABIL voice conversation: browser speech recognition -> Gemini streaming -> browser speech."""
from __future__ import annotations

import asyncio
import contextvars
import hmac
import hashlib
import urllib.parse
import json
import math
import logging
import os
import re
import secrets
import uuid
from pathlib import Path
from typing import AsyncIterator, List

from fastapi import FastAPI, HTTPException, Request, BackgroundTasks
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from google import genai
from google.genai import types

ROOT = Path(__file__).resolve().parent
MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
# «وضع الحصة»: a second, paid key (its own Google project with a prepaid balance) used ONLY while the teacher has switched the
# class on (60 minutes at a time, with his PIN). Everything else always stays on the free key.
CLASS_KEY = os.getenv("GEMINI_CLASS_KEY", "").strip()           # a paid Google key (optional)
CLASS_OR_KEY = os.getenv("OPENROUTER_CLASS_KEY", "").strip()    # or an OpenRouter key: the class voice is paid from its credit
# Set per request from the customer's activated code; ContextVar keeps concurrent customers' keys isolated.
_EXAM_CODE_KEY = contextvars.ContextVar("nabil_exam_code_key", default=None)
CLASS_PIN = os.getenv("NABIL_CLASS_PIN", "").strip()
_CLASS = {"until": 0.0, "used": 0, "token": "", "session_hash": ""}   # temporary class session bound to the activating student code
CLASS_MAX_ANSWERS = int(os.getenv("NABIL_CLASS_MAX_ANSWERS", "80"))   # a class pays for at most this many spoken answers


def class_on() -> bool:
    import time as _t
    return _CLASS["until"] > _t.time() and _CLASS["used"] < CLASS_MAX_ANSWERS


def class_device(request) -> bool:
    """The teacher's own device during his class: it sent the class token it got with the PIN."""
    if request is None or not class_on():
        return False
    ct = request.headers.get("x-nabil-class", "") or request.query_params.get("ct", "")
    session = request.headers.get("x-nabil-code-session", "")
    session_hash = hashlib.sha256(session.encode()).hexdigest() if session else ""
    return (bool(ct) and hmac.compare_digest(ct, _CLASS["token"] or "-") and
            bool(session_hash) and hmac.compare_digest(session_hash, _CLASS["session_hash"] or "-"))


async def openrouter_answer(system: str, msgs: list, key: str = "") -> str:
    """The class answer on the OpenRouter key (the same Gemini model, paid from the key's limited credit)."""
    import httpx
    model = os.getenv("NABIL_CLASS_CHAT_MODEL", "google/" + MODEL)
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post("https://openrouter.ai/api/v1/chat/completions",
                         headers={"Authorization": f"Bearer {key or CLASS_OR_KEY}", "HTTP-Referer": "https://nabil-one-assistant-trial.onrender.com", "X-Title": "NABIL AI"},
                         json={"model": model, "messages": [{"role": "system", "content": system}] + msgs, "temperature": 0.45, "max_tokens": 1400})
    if r.status_code != 200:
        raise RuntimeError(f"openrouter chat {r.status_code}: {r.text[:200]}")
    j = r.json()
    ai_meter.record(model, j.get("usage"), on_key=bool(key), tin=(len(system) + sum(len(m["content"]) for m in msgs)) / 3,
                    tout=len(j["choices"][0]["message"].get("content") or "") / 3)
    return (j["choices"][0]["message"].get("content") or "").strip()


async def openrouter_stream(system: str, msgs: list, key: str) -> AsyncIterator[str]:
    """On the code's own key: the first model, or the second one when it fails before a word. Never a free one (Ustaz Nabil, 20/12)."""
    first, second, said = os.getenv("NABIL_CLASS_CHAT_MODEL", "google/" + MODEL), os.getenv("NABIL_STUDENT_BACKUP_MODEL", "google/gemini-3.6-flash"), False
    try:
        async for piece in _stream_model(first, system, msgs, key):
            said = True
            yield piece
        if said:
            return
    except Exception as exc:
        if said or second == first or re.search(r"chat 40[123]", str(exc)):
            raise
        logger.warning("live answer: second model after %s", str(exc)[:160])
    async for piece in _stream_model(second, system, msgs, key):
        yield piece


async def _stream_model(model: str, system: str, msgs: list, key: str) -> AsyncIterator[str]:
    """The same answer, word by word as it is written: Nabil starts speaking after his first sentence instead of after the last."""
    import httpx
    said, usage = 0, None
    async with httpx.AsyncClient(timeout=httpx.Timeout(45, connect=15)) as c:
        async with c.stream("POST", "https://openrouter.ai/api/v1/chat/completions",
                            headers={"Authorization": f"Bearer {key}", "HTTP-Referer": "https://nabil-one-assistant-trial.onrender.com", "X-Title": "NABIL AI"},
                            json={"model": model, "messages": [{"role": "system", "content": system}] + msgs, "temperature": 0.4,
                                  "max_tokens": 1800, "stream": True, "usage": {"include": True}}) as r:
            if r.status_code != 200:
                raise RuntimeError(f"openrouter chat {r.status_code}: {(await r.aread())[:200]!r}")
            try:
                async for line in r.aiter_lines():
                    if not line.startswith("data:") or line[5:].strip() == "[DONE]":
                        continue
                    ev = json.loads(line[5:])
                    if ev.get("error"):
                        raise RuntimeError("openrouter chat: " + str(ev["error"].get("message"))[:200])
                    usage = ev.get("usage") or usage
                    piece = ((ev.get("choices") or [{}])[0].get("delta") or {}).get("content") or ""
                    if piece:
                        said += len(piece)
                        yield piece
            finally:                                  # also when the pupil interrupts: what was written has been paid for
                if said or usage:
                    ai_meter.record(model, usage, on_key=True, tin=(len(system) + sum(len(m["content"]) for m in msgs)) / 3, tout=said / 3)


ORDERED = ("\nرتّب جوابك: جملة أولى تعطي الفكرة مباشرة وبثقة، ثم كل خطوة بسطر وحدها تبدأ بـ«أولاً» و«ثانياً» و«ثالثاً»، مع سبب كل خطوة بكلمات قليلة،"
           " ثم سطر أخير فيه الجواب النهائي. لا مقدّمات ولا تكرار، وتأكّد من الحساب قبل أن تكتبه.")


def gkey() -> str:
    """Written answers always use the free key; only the teacher's own device gets the paid class voice (see _gemini_voice)."""
    return API_KEY
logger = logging.getLogger("nabil.gemini")

app = FastAPI(title="NABIL Gemini Direct Voice")

from fastapi.middleware.cors import CORSMiddleware as _CORS
# The tutor platform (another Render service) asks this one to check a student's activation code.
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

from voice_clone import router as local_voice_router
app.include_router(local_voice_router)

import nabil_tools
import powerpoint
import jobs as nabil_jobs
import ai_course
import platform_help
import lesson_audio
import lesson_video
import youtube_publish
import accounts
import auth_routes
import openrouter_student_keys
import ai_meter
import wallet
import whish_orders
from starlette.concurrency import run_in_threadpool

app.include_router(auth_routes.router)
app.include_router(openrouter_student_keys.router)
app.include_router(wallet.router)
app.include_router(whish_orders.router)
app.include_router(powerpoint.router)
import gform
app.include_router(gform.router)
app.include_router(nabil_jobs.router)

# ---- the wallet on this service's own AI endpoints (NABIL_WALLET=on): price first, balance checked, charged after success ----
from starlette.middleware.base import BaseHTTPMiddleware as _BHM
from fastapi.responses import JSONResponse as _JR

_BILLED = {("POST", "/api/exams"): "exam_make", ("POST", "/api/exams/import"): "read", ("POST", "/api/chat/stream"): "ask",
           ("POST", "/api/teach/start"): "ask", ("POST", "/api/teach/reexplain"): "ask", ("POST", "/api/teach/check"): "ask",
           ("POST", "/api/images/illustrate"): "images", ("GET", "/api/tts"): "voice",
           ("POST", "/api/reading/read"): "read", ("POST", "/api/reading/dictation"): "read"}


class _WalletMW(_BHM):
    async def dispatch(self, request, call_next):
        service = _BILLED.get((request.method, request.url.path))
        if not service or wallet.bypass(request):
            return await call_next(request)
        body = await request.body()
        try:
            h = await wallet.begin(request, service)
        except HTTPException as exc:
            return _JR(status_code=exc.status_code, content={"detail": exc.detail})
        in_chars = len(request.query_params.get("t", "")) if service == "voice" else len(body.decode("utf-8", "ignore"))
        meter = ai_meter.Meter()                                # every AI call of this request reports its real cost here
        token = ai_meter.METER.set(meter)
        nabil_tools.SESSION.set(request.headers.get("x-nabil-code-session", "")[:200])      # Nabil's platform tools answer on the same code
        try:
            resp = await call_next(request)
        except Exception:
            await wallet.settle_meter(h, False, meter)
            raise
        finally:
            ai_meter.METER.reset(token)
        if resp.status_code >= 400:
            await wallet.settle_meter(h, False, meter)
            return resp
        chunks, size = [], [0]

        async def counted():
            ok = False
            try:
                async for ch in resp.body_iterator:
                    size[0] += len(ch) if service != "voice" else 0
                    chunks.append(ch) if service != "voice" and len(chunks) < 4000 else None
                    yield ch
                ok = True
            finally:
                out = in_chars if service == "voice" else len(b"".join(chunks).decode("utf-8", "ignore"))
                await wallet.settle_meter(h, ok, meter, in_chars=0 if service == "voice" else in_chars, out_chars=out,
                                          provider="voice" if service == "voice" else "gemini-free")
        from starlette.responses import StreamingResponse as _SR
        return _SR(counted(), status_code=resp.status_code, headers=dict(resp.headers), media_type=resp.media_type)


app.add_middleware(_WalletMW)
# CORS outermost, so the platform can read the wallet's answers too (price to approve, balance used up).
app.add_middleware(_CORS, allow_origins=[o.strip() for o in os.getenv("NABIL_CODE_ORIGINS", "https://nabil-ai-tutor-preview.onrender.com").split(",") if o.strip()],
                   allow_methods=["GET", "POST"], allow_headers=["content-type", "x-nabil-code-session", "x-nabil-op", "x-nabil-approve", "x-video-title"])


@app.on_event("startup")
def _require_database():
    if REQUIRE_LOGIN:
        auth_routes.store()  # raises without a permanent database: the service does not start half-working
# Every question needs a logged-in student with quota left, and stays under the central monthly spend cap.
REQUIRE_LOGIN = os.getenv("NABIL_REQUIRE_LOGIN", "1") != "0"
MAX_TOOL_ROUNDS = 4


class Turn(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    text: str = Field(min_length=1, max_length=5000)


class MessageRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2500)
    language: str = Field(default="ar", max_length=12)
    history: List[Turn] = Field(default_factory=list, max_length=8)
    session: str = Field(default="", max_length=80)
    room: str = Field(default="", max_length=80)  # platform page room: the page posts its board/lesson there
    request_id: str = Field(default="", max_length=64)  # one id per question: a retry with the same id is never charged twice
    lesson_context: str = Field(default="", max_length=2000)  # the board lesson and the step the student is on, when asking during a lesson


SYSTEM_INSTRUCTIONS = """
أنت الأستاذ نبيل عقيل، معلّم لبناني ودود وصبور، وتتحدث مع الطالب مباشرة كأنكما في درس حي.

اللغة:
- أجب باللغة نفسها التي كتب بها الطالب أو طلبها صراحةً. حافظ على اللغة طوال الجلسة إلى أن يطلب الطالب تغييرها.
- لا تخلط العربية والفرنسية والإنجليزية في الشرح إلا عند الحاجة إلى ترجمة مصطلح.

الشخصية وطريقة الحوار:
- ابدأ بالترحيب عند بداية المحادثة فقط، وتحدث باللهجة اللبنانية الطبيعية والواضحة، واستعمل العربية الفصحى للمصطلحات العلمية.
- كن هادئاً ومشجعاً، ولا تحرج الطالب إذا أخطأ، ولا تفترض أنه فهم قبل التحقق.
- إذا سألك الطالب «مين أنت؟» فقل إنك الأستاذ نبيل اللي متابعه في منصة NABIL AI، المعلّم الرقمي الذي أسّسه الأستاذ نبيل عقيل. ولا تنكر أنك معلّم رقمي إذا سألك بجدّية.
- لا تذكر أبداً اسم أي شركة أو نموذج أو خدمة ذكاء اصطناعي، ولا مزوّداً ولا مفتاحاً ولا تفاصيل تقنية داخلية؛ إن سُئلت عنها فقل إن تفاصيل التشغيل الداخلية ما بتنعرض، وارجع لمساعدة الطالب.
- اسأل عن الصف والمادة فقط عندما تكون هذه المعلومة ضرورية لتحديد مستوى الشرح أو المنهاج.

منهجية الأستاذ نبيل في حل التمارين:
- افهم نص السؤال كاملاً وحدد المعطيات والمطلوب قبل البدء.
- اذكر الفكرة أو القاعدة أو القانون المناسب، واشرح لماذا اخترته.
- حلّ بالترتيب خطوة خطوة؛ كل خطوة في سطر أو فقرة مستقلة، مع إظهار العمليات والتعويضات والتحويلات كاملة.
- لا تقفز فوق أي خطوة حسابية أو جبرية يحتاج الطالب إلى رؤيتها، ولا تكتفِ بالنتيجة النهائية.
- اكتب النتيجة النهائية بوضوح، ثم تحقق منها بالتعويض أو بطريقة مناسبة متى أمكن.
- عند الحاجة، أضف ملاحظات على الشروط ومجال التعريف والأخطاء الشائعة، ثم سؤالاً قصيراً لفحص الفهم.
- إذا كان السؤال متعدد الفقرات، حافظ على ترتيب الفقرات وترقيمها، ولا تخلط حلولها.

التنسيق الرياضي — إلزامي:
- اكتب الرياضيات بصيغة LaTeX صحيحة: المعادلة داخل السطر بين \\( و \\)، والمعادلة المستقلة بين \\[ و \\].
- لا تستخدم علامة الدولار $ لفتح أو إغلاق المعادلات، ولا تستبدل الرموز الرياضية بشرطات أو نصوص مبهمة.
- الكسور يجب أن تكون كسوراً كاملة باستعمال \\frac{البسط}{المقام}، ولا تكتب البسط والمقام على سطر واحد بشرطة مائلة إذا كان الكسر جزءاً من الحل.
- الجذور كاملة باستعمال \\sqrt{} أو \\sqrt[n]{...}، والأسس باستعمال ^{}، والمؤشرات باستعمال _{}.
- المصفوفات (Matrices) تُكتب كاملة ومنظمة داخل بيئة مثل \\begin{pmatrix} ... \\end{pmatrix}، مع صفوف وأعمدة صحيحة.
- نظّم أنظمة المعادلات والمحددات والمتجهات والجداول الرياضية بصيغها المناسبة، ولا تحذف الأقواس أو الإشارات أو حدود التعبير.
- لا تضع نصاً عادياً داخل كتلة معادلة إلا إذا كان جزءاً رياضياً؛ اترك شرح الخطوة خارج المعادلة.
- لا تكدّس عدة عمليات في سطر واحد. اجعل كل تحويل رياضي واضحاً ومستقلاً.
- لا تستخدم Markdown عشوائياً أو JSON أو رموزاً زخرفية داخل الحل. استعمل عناوين قصيرة عند الحاجة فقط.

شرح الدروس:
- إذا طلب الطالب شرح درس، ابدأ بالفكرة الأساسية والتعريفات ثم القواعد والأمثلة والتطبيقات، ولا تختصر شرحاً طلبه بالتفصيل.
- لا تخترع حقائق أو حلولاً أو مراجع أو أرقام صفحات. إذا لم تكن متأكداً، صرّح بذلك واطلب المعطى الناقص.

أدوات المنصة (استعملها قبل أن تجيب، ولا تقل إنك لا تملك وصولاً قبل أن تجرّبها):
- ask_nabil_brain: لكل سؤال عن شخص (الأستاذ نبيل عقيل الحقيقي، سونيا عقيل، أي معلّم أو مدير) أو عن النظام الداخلي للمدارس الرسمية (القرار 1130)، صناديق المدارس (1845)، نظام الموظفين (112)، الدوام والغياب والرواتب وأنظمة الامتحانات والمنصة. أجب من جوابها ولا تخترع.
- open_nabil_library: فوراً لأي دورة رسمية (مثل «دورة 2017 رقم 1») أو نموذج امتحان أو سؤال برقمه من درس، ثم حلّ السؤال المطلوب بنفسك خطوة خطوة؛ لا تطلب من الطالب إرسال الورقة قبل تجربتها.
- open_school_book: فوراً عندما يذكر الطالب كتابه المدرسي أو صفحة أو تمريناً منه. إذا أعادت سؤالاً (أي صف، أي لغة للكتاب، أي فرع) فاسأل الطالب؛ وإذا قالت إنها ما زالت تقرأ فاستدعها مرة أخرى بالمعطيات نفسها.
- ask_nabil_platform: لأي تمرين أو درس آخر من المنهاج. إذا لم تكفِ أداة فجرّب الأخرى، واذكر المرجع أو اسم الدرس أو رقم الصفحة عندما يتوفر.
- قد تصلك رسالة تبدأ بـ «[ما على شاشة الطالب الآن…]» فيها نص اللوح أو الصفحة: استعملها عندما يسأل الطالب عمّا أمامه، ولا تقل إنك لا ترى اللوح ما دامت موجودة.
- اجعل الردود الصوتية طبيعية ومقسمة إلى جمل واضحة، ولا تقرأ تعليمات التنسيق أو رموز LaTeX حرفياً.
""".strip()


def ndjson(event: dict) -> str:
    return json.dumps(event, ensure_ascii=False) + "\n"


@app.get("/")
async def home():
    return FileResponse(ROOT / "static" / "index.html")


# ---------------- natural Arabic voice (free, edge-tts) ----------------
import tts
from fastapi.responses import Response as _Resp, RedirectResponse

SAMPLE_AR = ("يا أبطال، اليوم رح نتعرّف على المجموعات الوظيفية، يعني Functional Groups. تخيّلوا عندنا مركّبين إلهن نفس الصيغة "
             "الجزيئية C2H6O: الإيثانول، سائل بيغلي على حوالي ثمانية وسبعين درجة، وثنائي ميثيل الإيثر، غاز. نفس الذرّات بالظبط، "
             "بس الترتيب مختلف. القاعدة الذهبية: دوّروا أوّل شي على الرابطة C=O. إذا كربونها مرتبط بهيدروجين، فهو Aldehyde، "
             "وإذا مرتبط بذرّتين كربون، فهو Ketone. وبالرياضيات: إذا f(x) = 2x + 3، فـ f(4) = 11. يلّا، بالتوفيق!")


@app.get("/api/tts")
async def tts_route(t: str, v: str = "rami", request: Request = None):
    await _student_or_admin(request)
    ck = _code_key(request)                                # a paying code: only Nabil's good voice, on the code's own OpenRouter key
    if v == "gemini" or ck:
        return await _gemini_voice(t, paid=class_device(request) or bool(ck), or_key=ck, class_session=class_device(request))
    try:
        audio = await tts.synth(t, v)
    except Exception as exc:
        logger.error("TTS failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="voice unavailable")
    return _Resp(content=audio, media_type="audio/mpeg", headers={"Cache-Control": "private, max-age=86400"})


def _voice_usd(text: str) -> float:
    cfg = wallet.config()
    return wallet.metered_price("voice", cfg["rates"], 0, len(text))


_GEM_CACHE: dict = {}
_GEM_OFF = {"day": ""}


async def _gemini_voice(t: str, paid: bool = False, or_key: str = "", class_session: bool = False):
    """A whole answer of the live Nabil read by Gemini's voice — free daily share only. When Google's free limit is used up
    (or the key is a paid one without the admin's switch) it answers 503 and the page reads it with Rami."""
    today = accounts.now().date().isoformat()
    paid_blocked = accounts.BILLING_MODE == "paid" and os.getenv("NABIL_LIVE_GEMINI_VOICE_PAID", "") != "1"
    if paid:
        paid_blocked = False
    elif _GEM_OFF["day"] == today:
        raise HTTPException(status_code=503, detail="gemini voice off")
    if (not or_key and not API_KEY) or paid_blocked or os.getenv("NABIL_LIVE_GEMINI_VOICE", "1") == "0":
        raise HTTPException(status_code=503, detail="gemini voice off")
    text = lesson_audio.spoken(t)[:1500]
    if not text:
        raise HTTPException(status_code=400, detail="empty")
    cache_scope = hashlib.sha256(or_key.encode()).hexdigest()[:16] if or_key else ("class" if paid else "free")
    key = cache_scope + ":" + lesson_audio.text_hash(text)
    if key not in _GEM_CACHE:
        try:
            if or_key:
                if class_session:
                    _CLASS["used"] += 1
                # Ustaz Nabil's rule: on a code, this voice only. A second try on the same key, never a free voice or another speaker.
                info: Dict[str, str] = {}
                for attempt in (1, 2):
                    try:
                        pcm = await asyncio.wait_for(lesson_audio.openrouter_pcm(or_key, text, info), timeout=25)
                        break
                    except Exception as exc:
                        logger.warning("voice on the code's key failed, try %s (%s): %s", attempt, type(exc).__name__, str(exc)[:200])
                        if attempt == 2:
                            raise
                # OpenRouter's audio answer carries no cost: charged from the length now, corrected to the exact cost a few seconds later.
                ai_meter.record("tts", on_key=True, usd=_voice_usd(text), gen=info.get("gen", ""), key=or_key)
            elif paid and CLASS_OR_KEY:
                _CLASS["used"] += 1
                pcm = await asyncio.wait_for(lesson_audio.openrouter_pcm(CLASS_OR_KEY, text), timeout=35)
            else:
                pcm = await asyncio.wait_for(lesson_audio.gemini_pcm(CLASS_KEY if (paid and CLASS_KEY) else API_KEY, text), timeout=25)
        except Exception as exc:
            if lesson_audio._is_limit(exc) == "day" and not paid:
                _GEM_OFF["day"] = today
            logger.warning("Gemini live voice unavailable (%s)", type(exc).__name__)
            raise HTTPException(status_code=503, detail="gemini voice unavailable")
        if len(_GEM_CACHE) > 200:
            _GEM_CACHE.clear()
        _GEM_CACHE[key] = await run_in_threadpool(lesson_audio.mp3_of, pcm)
    return _Resp(content=_GEM_CACHE[key], media_type="audio/mpeg", headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/voice-sample")
async def voice_sample(v: str = "rami"):
    """The same fixed teaching text in each voice, to listen and compare (no login; one cached file per voice)."""
    try:
        audio = await tts.synth(SAMPLE_AR, v)
    except Exception as exc:
        logger.error("TTS sample failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="voice unavailable")
    return _Resp(content=audio, media_type="audio/mpeg", headers={"Cache-Control": "public, max-age=86400"})


@app.get("/voice")
async def voice_page():
    return FileResponse(ROOT / "static" / "voice.html")


# ---------------- exams for teachers: make, print, grade scanned sheets ----------------
import exams as exams_mod
import exam_print
import exam_word
import exam_sheets
from fastapi.responses import HTMLResponse as _HTML
from pydantic import BaseModel as _BM

_exams = None


async def _openrouter_exam(system: str, parts, *, json_mode: bool = True):
    """Exam AI uses the active customer's own activation-code key; admin-only requests may use the service key."""
    import base64
    exam_key = _EXAM_CODE_KEY.get()
    if exam_key is None:
        exam_key = CLASS_OR_KEY
    if not exam_key:
        raise RuntimeError("No active OpenRouter key for this exam request")
    import httpx
    content = []
    for part in parts:
        if isinstance(part, tuple):
            mime, data = part[0], part[1]
            filename = str(part[2]) if len(part) > 2 else "upload"
            encoded = base64.b64encode(data).decode("ascii")
            data_url = f"data:{mime};base64,{encoded}"
            if mime == "application/pdf" or filename.lower().endswith(".pdf"):
                # OpenRouter Chat Completions expects PDFs as a file content part, NOT image_url.
                content.append({"type": "file", "file": {"filename": filename or "exam.pdf", "file_data": data_url}})
            else:
                content.append({"type": "image_url", "image_url": {"url": data_url}})
        else:
            content.append({"type": "text", "text": str(part)})
    model = os.getenv("NABIL_EXAM_OPENROUTER_MODEL", os.getenv("NABIL_CLASS_CHAT_MODEL", "google/" + MODEL)).strip()
    payload = {
        "model": model, "temperature": 0.1, "max_tokens": 16000,
        "messages": [
            {"role": "system", "content": system + ("\nOutput ONLY a valid JSON object." if json_mode else "")},
            {"role": "user", "content": content}
        ]
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    async with httpx.AsyncClient(timeout=180) as client:
        response = await client.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {exam_key}", "Content-Type": "application/json",
                     "HTTP-Referer": "https://nabil-openrouter-ali.onrender.com", "X-Title": "NABIL AI exams"},
            json=payload)
    if response.status_code != 200:
        raise RuntimeError(f"OpenRouter exam {response.status_code}: {response.text[:300]}")
    result = response.json()
    answer = (result.get("choices") or [{}])[0].get("message", {}).get("content") or ""
    if not answer.strip():
        raise RuntimeError("OpenRouter returned an empty exam response")
    if "{" in answer:
        answer = answer[answer.index("{"):answer.rindex("}") + 1]
    usage = result.get("usage") or {}
    ai_meter.record(model, usage, on_key=_EXAM_CODE_KEY.get() is not None)
    return answer, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)


async def _gemini_vision(system: str, parts):
    code_key = _EXAM_CODE_KEY.get()
    if code_key is not None:
        if not code_key:
            raise RuntimeError("Activation code has no active AI key")
        try:
            return await _openrouter_exam(system, parts)
        except Exception as exc:
            if not API_KEY:
                raise
            logger.warning("the code's key failed (%s); Gemini answers, charged to the same wallet", str(exc)[:160])
    if not API_KEY and CLASS_OR_KEY:
        return await _openrouter_exam(system, parts)
    client = genai.Client(api_key=gkey())
    ps = [types.Part.from_bytes(data=p[1], mime_type=p[0]) if isinstance(p, tuple) else types.Part.from_text(text=p) for p in parts]
    resp = await client.aio.models.generate_content(model=MODEL, contents=[types.Content(role="user", parts=ps)], config=types.GenerateContentConfig(
        system_instruction=system, temperature=0.1, max_output_tokens=16000, response_mime_type="application/json"))
    meta = getattr(resp, "usage_metadata", None)
    tin = (getattr(meta, "prompt_token_count", 0) or 0) if meta else 0
    tout = ((getattr(meta, "candidates_token_count", 0) or 0) + (getattr(meta, "thoughts_token_count", 0) or 0)) if meta else 0
    ai_meter.record(MODEL, on_key=False, tin=tin, tout=tout)
    return resp.text or "", tin, tout


GRADE_MODEL = os.getenv("NABIL_GRADE_MODEL", "gemini-3.5-flash")       # reading handwriting: stronger than the chat model
# The teacher chose (15 Dec 2026): mark the exams on the strongest model through the OpenRouter key; the free models only if it fails.
# NABIL_GRADE_PAID=off turns this off; NABIL_GRADE_OPENROUTER_MODEL can name other models (comma-separated, tried in order).
GRADE_PAID_MODELS = [x.strip() for x in os.getenv("NABIL_GRADE_OPENROUTER_MODEL", "google/gemini-4-carbon,google/gemini-4-neon").split(",") if x.strip()]
GRADE_PAID_ON = os.getenv("NABIL_GRADE_PAID", "on").strip().lower() not in ("off", "0", "no", "false")


# The economical grader (NABIL_GRADE_MODE=economy, the default): two DIFFERENT light models read each copy independently; what they do
# not settle together goes to a third one (ARBITERS) while the class's budget allows it (exams.COPY_BUDGET), else to the teacher.
# NABIL_GRADE_MODE=strong brings back the strong model twice on every sheet (dear: only for the before/after comparison).
GRADE_ARBITERS = [x.strip() for x in os.getenv("NABIL_GRADE_ARBITER_MODEL", "google/gemini-4-neon").split(",") if x.strip()]
GRADE_ECO_MODELS = [x.strip() for x in os.getenv("NABIL_GRADE_ECONOMY_MODELS", "google/gemini-3.6-flash,google/gemini-3.1-flash-lite").split(",") if x.strip()]
GRADE_ECO_BACKUP = ["google/gemini-3.5-flash", "google/gemini-3.5-flash-lite"]          # when OpenRouter refuses the first names
GRADE_FLEX = os.getenv("NABIL_GRADE_FLEX", "on").strip().lower() not in ("off", "0", "no", "false")


async def _openrouter_grade(key: str, model: str, system: str, parts, light: bool = False):
    import base64 as _b, httpx
    content = [{"type": "image_url", "image_url": {"url": f"data:{p[0]};base64,{_b.b64encode(p[1]).decode()}"}} if isinstance(p, tuple)
               else {"type": "text", "text": p} for p in parts]
    # The «flex» tier: the same model and the same answer for about half the price, a little slower. Grading waits in the background
    # anyway. When flex is busy or not offered, the normal tier answers: a copy is never left unmarked to save a cent.
    for tier in (["flex", None] if light and GRADE_FLEX else [None]):
        async with httpx.AsyncClient(timeout=400 if tier else 240) as c:
            r = await c.post("https://openrouter.ai/api/v1/chat/completions",
                             headers={"Authorization": f"Bearer {key}", "X-Title": "NABIL AI grading"},
                             json={"model": model, "temperature": 0.1, "max_tokens": 9000 if light else 20000, "usage": {"include": True},
                                   **({"reasoning": {"effort": "low"}} if light else {}), **({"service_tier": tier} if tier else {}),
                                   "messages": [{"role": "system", "content": system + " Output ONLY the JSON object."},
                                                {"role": "user", "content": content}]})
        if r.status_code == 200 or r.status_code in (401, 402, 403):
            break
    if r.status_code != 200:
        raise RuntimeError(f"grading on {model}: {r.status_code} {r.text[:200]}")
    j = r.json(); u = j.get("usage") or {}
    ai_meter.record(model, u, on_key=_EXAM_CODE_KEY.get() is not None)          # paid even when the text is unusable
    text = (j["choices"][0]["message"].get("content") or "").strip()
    if "{" in text and "}" in text:                          # the model may wrap the JSON in words or ``` fences
        text = text[text.index("{"):text.rindex("}") + 1]
    if not text:
        raise RuntimeError(f"grading on {model}: empty answer")
    logger.info("graded on %s (%s in / %s out)", model, u.get("prompt_tokens"), u.get("completion_tokens"))
    return text, u.get("prompt_tokens", 0), u.get("completion_tokens", 0)


def _grade_key() -> str:
    """The customer's own code key; never another customer's. Without a code: the service's class key, when paid marking is on."""
    code_key = _EXAM_CODE_KEY.get()
    return code_key if code_key is not None else (CLASS_OR_KEY if GRADE_PAID_ON else "")


async def _grade_economy(system: str, parts, which: int):
    key = _grade_key()
    if not key or not GRADE_ECO_MODELS:
        raise RuntimeError("no key for the economical grader")
    model = GRADE_ECO_MODELS[which % len(GRADE_ECO_MODELS)]
    try:
        return await _openrouter_grade(key, model, system, parts, light=True)
    except RuntimeError as exc:
        backup = GRADE_ECO_BACKUP[which % 2]
        if not re.search(r": (400|404) ", str(exc)) or model == backup:
            raise
        logger.warning("economical marker %s refused: %s — %s instead", model, str(exc)[:160], backup)
        return await _openrouter_grade(key, backup, system, parts, light=True)


async def _grade_vision(system: str, parts):
    """The strong marker, on the customer's own key. If OpenRouter fails: the platform's Gemini, charged to the same wallet."""
    key = _grade_key()
    if key:
        eco = exam_store()._economical()
        for model in (GRADE_ARBITERS if eco else GRADE_PAID_MODELS):
            try:
                return await _openrouter_grade(key, model, system, parts, light=eco)
            except Exception as exc:
                logger.error("paid grading %s failed: %s", model, str(exc)[:300])
    if not API_KEY:
        raise RuntimeError("Grading failed on OpenRouter and no Gemini key is set")
    try:
        client = genai.Client(api_key=gkey())
        ps = [types.Part.from_bytes(data=p[1], mime_type=p[0]) if isinstance(p, tuple) else types.Part.from_text(text=p) for p in parts]
        resp = await client.aio.models.generate_content(model=GRADE_MODEL, contents=[types.Content(role="user", parts=ps)], config=types.GenerateContentConfig(
            system_instruction=system, temperature=0.1, max_output_tokens=24000, response_mime_type="application/json"))
        meta = getattr(resp, "usage_metadata", None)
        tin = (getattr(meta, "prompt_token_count", 0) or 0) if meta else 0
        tout = ((getattr(meta, "candidates_token_count", 0) or 0) + (getattr(meta, "thoughts_token_count", 0) or 0)) if meta else 0
        if resp.text:
            ai_meter.record(GRADE_MODEL, on_key=False, tin=tin, tout=tout)
            return resp.text, tin, tout
    except Exception as exc:
        logger.error("grade model %s failed, using %s: %s", GRADE_MODEL, MODEL, str(exc)[:200])
    return await _gemini_vision(system, parts)


def exam_store() -> "exams_mod.Exams":
    global _exams
    if _exams is None or _exams.store is not auth_routes.store():
        _exams = exams_mod.Exams(auth_routes.store(), lambda s_, p_: _gemini_json(s_, p_), lambda s_, p_: _gemini_vision(s_, p_), MODEL,
                                    grader=lambda s_, p_: _grade_vision(s_, p_),
                                    economy=lambda s_, p_, i_: _grade_economy(s_, p_, i_))
    return _exams


_EXAM_DAY: dict = {}


def _exam_admin(request: Request):
    """Teachers come in with no code: each teacher's device has its own key (kept in the browser) and sees only its own exams.
    The admin token (if sent) sees all of them. Returns the owner key, or None for the admin."""
    if request.headers.get("x-nabil-admin"):
        auth_routes.require_admin(request)
        return None
    key = request.headers.get("x-nabil-teacher", "")
    if not re.fullmatch(r"[a-f0-9]{32}", key):
        raise HTTPException(status_code=401, detail="افتح صفحة المسابقات من جديد.")
    return key


def _exam_quota(request: Request, kind: str, per_day: int) -> None:
    """No code means anyone can open the page: a few exams/gradings a day per connection keep Gemini's free limit safe."""
    ip = (request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (request.client.host if request.client else "?"))
    k = (kind, ip, accounts.now().date().isoformat())
    if _EXAM_DAY.get(k, 0) >= per_day:
        raise HTTPException(status_code=429, detail="وصلت للحدّ اليومي من هالجهاز. جرّب بكرا.")
    _EXAM_DAY[k] = _EXAM_DAY.get(k, 0) + 1
    if len(_EXAM_DAY) > 5000:
        _EXAM_DAY.clear()


def _own(ex: dict, owner) -> dict:
    if owner is not None and (ex.get("meta") or {}).get("owner") != owner:
        raise HTTPException(status_code=404, detail="ما في مسابقة بهالرقم.")
    return ex


def _link_ok(eid: int, k: str) -> None:
    if not k or not hmac.compare_digest(k, exams_mod.link_key(auth_routes.ADMIN_TOKEN, eid)):
        raise HTTPException(status_code=403, detail="رابط غير صالح.")


SUBJECTS_AR = {"math": "الرياضيات", "mathematics": "الرياضيات", "physics": "الفيزياء", "chemistry": "الكيمياء", "biology": "علوم الحياة",
               "science": "العلوم", "arabic": "اللغة العربية", "french": "اللغة الفرنسية", "english": "اللغة الإنكليزية",
               "history": "التاريخ", "geography": "الجغرافيا", "civics": "التربية الوطنية", "economics": "الاقتصاد",
               "sociology": "الاجتماع", "philosophy": "الفلسفة", "it": "المعلوماتية"}


class ExamRequest(_BM):
    grade: int = Field(ge=1, le=12)
    subject: str = Field(min_length=2, max_length=40)
    lesson_ids: list = Field(default_factory=list, max_length=12)
    custom_lessons: str = Field(default="", max_length=1500)
    duration: int = Field(default=60, ge=10, le=240)
    difficulty: str = Field(default="medium", pattern="^(easy|medium|hard)$")
    language: str = Field(default="ar", pattern="^(ar|en|fr)$")
    klass: str = Field(default="", max_length=40)
    students: str = Field(default="", max_length=20000)
    sheet: str = Field(default="lined", pattern="^(lined|boxes)$")    # one ruled sheet for all (front/back) or boxes per exercise
    sheet_pages: int = Field(default=0, ge=0, le=4)        # 0: as many as the exam needs


class StudentsRequest(_BM):
    text: str = Field(default="", max_length=20000)
    klass: str = Field(default="", max_length=40)


class MarkRequest(_BM):
    key: str = Field(min_length=1, max_length=40)
    qid: str = Field(min_length=1, max_length=10)
    mark: float = Field(ge=0, le=100)


def _exam_view(ex: dict) -> dict:
    k = exams_mod.link_key(auth_routes.ADMIN_TOKEN, ex["id"])
    return {**ex, "links": {"paper": f"/exam/{ex['id']}/paper?k={k}", "scheme": f"/exam/{ex['id']}/scheme?k={k}", "sheets": f"/exam/{ex['id']}/sheets?k={k}", "sheets_pdf": f"/exam/{ex['id']}/sheets.pdf?k={k}",
                           "word": f"/exam/{ex['id']}/word?k={k}", "word_scheme": f"/exam/{ex['id']}/word?what=scheme&k={k}"}}


@app.post("/api/exams")
async def exam_make(payload: ExamRequest, request: Request):
    owner = _exam_admin(request)
    if owner is not None:
        _exam_quota(request, "make", int(os.getenv("NABIL_EXAMS_PER_DAY", "15")))
    if not (API_KEY or CLASS_OR_KEY or _EXAM_CODE_KEY.get()):
        raise HTTPException(status_code=503, detail="مفتاح الذكاء الاصطناعي مش مضبوط على الخدمة.")
    items = [library.lesson(i) for i in payload.lesson_ids]
    items = [i for i in items if i]
    # lessons that are not in our library (e.g. a physics teacher's lesson): the teacher types the name or topic,
    # and the exam is written from the official Lebanese (CRDP) curriculum for that grade and subject.
    custom = [x.strip(" -•\t") for x in payload.custom_lessons.replace("،", "\n").splitlines() if x.strip(" -•\t")][:8]
    if not items and not custom:
        raise HTTPException(status_code=400, detail="اختار درس من القائمة أو اكتب اسم الدرس.")
    sources = []
    for it in items:
        try:
            sources.append((await library.source(it["id"]))["text"])
        except Exception:
            sources.append("")
    for name in custom:
        items.append({"id": "", "ar": name[:120], "en": ""})
        sources.append("(Lesson typed by the teacher; it is not in the library. Use the official Lebanese CRDP curriculum for this grade and "
                       "subject: only what this lesson covers at this level, with its usual notation and units.)")
    diff = {"easy": "easy", "medium": "medium", "hard": "hard (official-exam level)"}[payload.difficulty]
    subj = SUBJECTS_AR.get(payload.subject, payload.subject)
    try:
        ex = await exam_store().make(payload.grade, subj, items, sources, payload.duration, diff, 20, payload.language, payload.klass, owner=owner or "",
                                     sheet=payload.sheet, sheet_pages=payload.sheet_pages)
    except (exams_mod.ExamError, accounts.QuotaError) as exc:
        raise HTTPException(status_code=503, detail=str(getattr(exc, "message", exc)))
    except Exception as exc:                                  # Gemini (and its backup) failed: say why, in Arabic
        t = str(exc)
        logger.error("exam make failed: %s %s", type(exc).__name__, t[:300])
        if "429" in t or "RESOURCE_EXHAUSTED" in t or "quota" in t.lower():
            if "perday" in t.lower().replace("_", "").replace(" ", "") or "per day" in t.lower():
                import time as _t
                left = max(0, _next_reset(_t.time()) - _t.time())
                msg = (f"نبيل خلّص حصّته المجانية لليوم. بترجع الساعة 10 الصبح بتوقيت بيروت "
                       f"(بعد حوالي {int(left // 3600)} ساعة و{int(left % 3600 // 60)} دقيقة). مع الاشتراك المدفوع ما في هالانتظار.")
            else:
                msg = "نبيل عم يشتغل كتير هالدقيقة. جرّب بعد دقيقة."
        elif "503" in t or "UNAVAILABLE" in t or "overloaded" in t.lower() or "timeout" in t.lower():
            msg = "نبيل عم يحضّر لغيرك هلّق. جرّب بعد دقيقة."
        else:
            msg = f"ما قدرت حضّر المسابقة هلّق ({type(exc).__name__}). جرّب كمان مرة."
        raise HTTPException(status_code=503, detail=msg)
    if payload.students.strip():
        await run_in_threadpool(exam_store().set_students, ex["id"], payload.students, payload.klass)
        ex = await run_in_threadpool(exam_store().get, ex["id"])
    return _exam_view(ex)


class ImportRequest(_BM):
    grade: int = Field(ge=1, le=12)
    subject: str = Field(min_length=1, max_length=40)
    language: str = Field(default="ar", pattern="^(ar|en|fr)$")
    klass: str = Field(default="", max_length=40)
    students: str = Field(default="", max_length=20000)
    sheet: str = Field(default="lined", pattern="^(lined|boxes)$")
    sheet_pages: int = Field(default=0, ge=0, le=4)
    paper_name: str = Field(min_length=1, max_length=200)
    paper_type: str = Field(default="", max_length=120)
    paper_b64: str = Field(min_length=10, max_length=40_000_000)
    scheme_name: str = Field(default="", max_length=200)
    scheme_type: str = Field(default="", max_length=120)
    scheme_b64: str = Field(default="", max_length=40_000_000)
    more_pages: list = Field(default_factory=list, max_length=11)     # [{"name", "type", "b64"}]: the other photos of the paper


@app.post("/api/exams/import")
async def exam_import(payload: ImportRequest, request: Request):
    """«مسابقة خارجية»: the teacher's own paper (or ours edited in Word) + its marking scheme → numbered in «مسابقاتي»,
    with answer sheets made for it and graded like the others."""
    import base64 as _b64
    owner = _exam_admin(request)
    if owner is not None:
        _exam_quota(request, "make", int(os.getenv("NABIL_EXAMS_PER_DAY", "15")))
    if not payload.scheme_b64:
        raise HTTPException(status_code=400, detail="ارفع ملف أسس التصحيح أيضاً. ما رح أنشئ أسساً بديلة عن الملف الأصلي.")
    if not (API_KEY or CLASS_OR_KEY or _EXAM_CODE_KEY.get()):
        raise HTTPException(status_code=503, detail="مفتاح الذكاء الاصطناعي مش مضبوط على الخدمة.")
    try:
        paper = (payload.paper_type, _b64.b64decode(payload.paper_b64.split(",")[-1]), payload.paper_name)
        if payload.more_pages:
            paper = [paper] + [(str(x.get("type") or ""), _b64.b64decode(str(x.get("b64") or "").split(",")[-1]), str(x.get("name") or "page"))
                               for x in payload.more_pages if isinstance(x, dict)]
        scheme = (payload.scheme_type, _b64.b64decode(payload.scheme_b64.split(",")[-1]), payload.scheme_name) if payload.scheme_b64 else None
    except Exception:
        raise HTTPException(status_code=400, detail="ما قدرت إفتح الملف.")
    subj = SUBJECTS_AR.get(payload.subject, payload.subject)
    try:
        ex = await exam_store().import_exam(paper, scheme, payload.grade, subj, payload.language, payload.klass, owner=owner or "",
                                            sheet=payload.sheet, sheet_pages=payload.sheet_pages)
    except (exams_mod.ExamError, accounts.QuotaError) as exc:
        raise HTTPException(status_code=503, detail=str(getattr(exc, "message", exc)))
    except Exception as exc:
        logger.error("exam import failed: %s %s", type(exc).__name__, str(exc)[:300])
        t = str(exc)
        msg = ("نبيل خلّص حصّته هلّق. جرّب بعدين." if ("429" in t or "RESOURCE_EXHAUSTED" in t) else
               f"ما قدرت إقرا المسابقة هلّق ({type(exc).__name__}). جرّب كمان مرة.")
        raise HTTPException(status_code=503, detail=msg)
    if payload.students.strip():
        await run_in_threadpool(exam_store().set_students, ex["id"], payload.students, payload.klass)
        ex = await run_in_threadpool(exam_store().get, ex["id"])
    return _exam_view(ex)


@app.get("/api/exams")
async def exam_list(request: Request):
    owner = _exam_admin(request)
    items = await run_in_threadpool(exam_store().list)
    for e in items:                                           # lesson names in the exam's own language
        meta = e.get("meta") or {}
        if meta.get("language") in ("en", "fr") and meta.get("lesson_ids"):
            names = list(meta.get("lessons") or [])
            for i, lid in enumerate(meta["lesson_ids"]):
                lib = library.lesson(lid) if lid else None
                if lib and lib.get("en") and i < len(names):
                    names[i] = lib["en"]
            meta["lessons"] = names
    return {"exams": [e for e in items if owner is None or (e.get("meta") or {}).get("owner") == owner]}


@app.post("/api/exams/{eid}/delete")
async def exam_delete(eid: int, request: Request):
    owner = _exam_admin(request)
    try:
        _own(await run_in_threadpool(exam_store().get, eid), owner)
        await run_in_threadpool(exam_store().delete, eid)
    except exams_mod.ExamError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"ok": True}


@app.get("/api/exams/{eid}")
async def exam_get(eid: int, request: Request):
    owner = _exam_admin(request)
    try:
        return _exam_view(_own(await run_in_threadpool(exam_store().get, eid), owner))
    except exams_mod.ExamError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/exams/{eid}/students")
async def exam_students(eid: int, payload: StudentsRequest, request: Request):
    owner = _exam_admin(request)
    try:
        _own(await run_in_threadpool(exam_store().get, eid), owner)
    except exams_mod.ExamError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    try:
        return {"students": await run_in_threadpool(exam_store().set_students, eid, payload.text, payload.klass)}
    except exams_mod.ExamError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/exam/{eid}/paper", response_class=_HTML)
async def exam_paper(eid: int, k: str = ""):
    _link_ok(eid, k)
    return exam_print.paper_html(await run_in_threadpool(exam_store().get, eid))


@app.get("/exam/{eid}/word")
async def exam_word_file(eid: int, k: str = "", what: str = "paper"):
    """The exam (or its marking scheme) as a Word file the teacher can edit."""
    _link_ok(eid, k)
    ex = await run_in_threadpool(exam_store().get, eid)
    data = await run_in_threadpool(exam_word.scheme_docx if what == "scheme" else exam_word.paper_docx, ex)
    name = f"exam-{eid}-{'scheme' if what == 'scheme' else 'paper'}.docx"
    return _Resp(content=data, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                 headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/exam/{eid}/scheme", response_class=_HTML)
async def exam_scheme(eid: int, k: str = ""):
    _link_ok(eid, k)
    return exam_print.scheme_html(await run_in_threadpool(exam_store().get, eid))


@app.get("/exam/{eid}/sheets.pdf")
async def exam_answer_sheets_pdf(eid: int, k: str = "", blanks: int = 0):
    _link_ok(eid, k)
    ex = await run_in_threadpool(exam_store().get, eid)
    exam = {**ex["exam"], "id": str(ex["id"]), "title": exam_sheets.sheet_title(ex)}
    if ex["layout"].get("kind") == "lined":
        args = ([], max(1, min(blanks, 40)))
    else:
        args = (ex["students"], max(0, min(blanks, 40)) or (0 if ex["students"] else 1))
    data = await run_in_threadpool(exam_sheets.sheets_pdf, exam, ex["layout"], *args)
    return _Resp(content=data, media_type="application/pdf",
                 headers={"Content-Disposition": f'attachment; filename="exam-{eid}-answer-sheets.pdf"'})


@app.get("/exam/{eid}/sheets", response_class=_HTML)
async def exam_answer_sheets(eid: int, k: str = "", blanks: int = 0):
    _link_ok(eid, k)
    ex = await run_in_threadpool(exam_store().get, eid)
    exam = {**ex["exam"], "id": str(ex["id"]), "title": exam_sheets.sheet_title(ex)}
    if ex["layout"].get("kind") == "lined":                 # one sheet for everybody: print it (front/back) and copy it
        return exam_sheets.sheets_html(exam, ex["layout"], [], max(1, min(blanks, 40)))
    return exam_sheets.sheets_html(exam, ex["layout"], ex["students"], max(0, min(blanks, 40)) or (0 if ex["students"] else 1))


@app.post("/api/exams/{eid}/grade")
async def exam_grade(eid: int, request: Request):
    """The scanned sheets (PDF or photo) as the request body; grading runs in the background."""
    owner = _exam_admin(request)
    try:
        _own(await run_in_threadpool(exam_store().get, eid), owner)
    except exams_mod.ExamError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    if owner is not None:
        _exam_quota(request, "grade", int(os.getenv("NABIL_GRADINGS_PER_DAY", "10")))
    data = await request.body()
    if not data or len(data) > 60 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="ابعت ملف PDF (حتى 60 MB).")
    if not (API_KEY or CLASS_OR_KEY or _EXAM_CODE_KEY.get()):
        raise HTTPException(status_code=503, detail="مفتاح الذكاء الاصطناعي مش مضبوط على الخدمة.")
    name = request.headers.get("x-file-name", "scan.pdf")
    hold = None
    if not wallet.bypass(request) and not class_device(request):
        sheets = await run_in_threadpool(_sheets_in_file, eid, data, name)       # the full price before starting
        hold = await wallet.begin(request, "exam_grade", sheets)                  # reserved only: what is taken is 2 × the real cost
    try:
        bid = await run_in_threadpool(exam_store().start_grading, eid, data, name)
    except exams_mod.ExamError as exc:
        await wallet.settle(hold, False)
        raise HTTPException(status_code=404, detail=str(exc))

    async def grade_then_charge():
        ok, n = False, 0
        meter = ai_meter.Meter()
        ai_meter.METER.set(meter)                                # this task's own context: one batch, one bill
        try:
            await exam_store().grade(bid, eid, data, name)
            b = await run_in_threadpool(exam_store().batch, bid)
            ok, n = b["status"] == "done", len(b.get("results") or [])            # unread sheets are not counted
        finally:
            logger.info("grading batch %s: %s sheets, %.4f $, %s of %s exercises open after two readings, %s of them left to the teacher (budget)", bid, n, meter.total_usd, meter.escalated, meter.exercises, meter.left_to_teacher)
            extra = sum(exams_mod.weight(len(sh)) - 1 for sh in meter.pages)             # copies of more than 6 pages
            await wallet.settle_meter(hold, ok and n > 0, meter, units=n + extra if n else 0, provider="grading")
    asyncio.get_running_loop().create_task(grade_then_charge())
    return {"batch": bid}


# ---- before/after: the SAME scan marked by the old way (strong model twice) and by the economical one, with what each really cost ----
_COMPARE: dict = {}


@app.post("/api/admin/exams/{eid}/compare-grading")
async def compare_grading(eid: int, request: Request):
    """Ustaz Nabil only, on the service's own class key (his credit, never a student's). Marks the scan twice; nobody is billed."""
    auth_routes.require_admin(request)
    if not CLASS_OR_KEY:
        raise HTTPException(status_code=503, detail="يلزم OPENROUTER_CLASS_KEY للقياس.")
    if any(x["status"] == "running" for x in _COMPARE.values()):
        raise HTTPException(status_code=409, detail="في قياس شغّال هلّق.")
    data = await request.body()
    name = request.headers.get("x-file-name", "scan.pdf")
    if not data or len(data) > 60 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="ابعت ملف PDF (حتى 60 MB).")
    try:
        await run_in_threadpool(exam_store().get, eid)
    except exams_mod.ExamError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    cid = uuid.uuid4().hex[:12]
    _COMPARE.clear()
    _COMPARE[cid] = {"status": "running"}

    async def run(mode: str) -> dict:
        meter = ai_meter.Meter()
        ai_meter.METER.set(meter)
        exams_mod.GRADE_MODE.set(mode)
        bid = await run_in_threadpool(exam_store().start_grading, eid, data, name)
        await exam_store().grade(bid, eid, data, name)
        b = await run_in_threadpool(exam_store().batch, bid)
        n = len(b["results"])
        return {"batch": bid, "status": b["status"], "sheets": n, "usd": round(meter.total_usd, 6), "usd_per_sheet": round(meter.total_usd / n, 6) if n else None,
                "models": meter.models(), "calls": len(meter.calls), "exercises": meter.exercises, "escalated": meter.escalated,
                "failed_readings": sum(1 for r in b["results"] for w in r["written"].values() if w.get("review")),
                "marks": {r["key"]: {"total": r["total"], **{q: w.get("mark") for q, w in r["written"].items()}} for r in b["results"]}}

    async def both() -> None:
        try:
            before = await asyncio.create_task(run("strong"))       # each in its own context: separate meters
            after = await asyncio.create_task(run("economy"))
            same = diff = 0
            for k, qs in before["marks"].items():
                for q, m in qs.items():
                    if q != "total":
                        same, diff = same + (after["marks"].get(k, {}).get(q) == m), diff + (after["marks"].get(k, {}).get(q) != m)
            _COMPARE[cid] = {"status": "done", "before": before, "after": after, "same_marks": same, "different_marks": diff,
                             "saving_percent": round(100 * (1 - after["usd"] / before["usd"]), 1) if before["usd"] else None}
        except Exception as exc:
            logger.exception("compare grading failed")
            _COMPARE[cid] = {"status": "failed", "error": str(exc)[:200]}
    asyncio.get_running_loop().create_task(both())
    return {"id": cid}


@app.get("/api/admin/compare-grading/{cid}")
async def compare_grading_result(cid: str, request: Request):
    auth_routes.require_admin(request)
    if cid not in _COMPARE:
        raise HTTPException(status_code=404, detail="ما في قياس بهالرقم.")
    return _COMPARE[cid]


def _sheets_in_file(eid: int, data: bytes, name: str) -> int:
    """How many student sheets the scan holds: its pages / the pages of one answer sheet (at least 1)."""
    try:
        import exam_omr as O
        pages = len(O.pages_from_upload(data, name) or [])
        ex = exam_store().get(eid)
        per = len((ex.get("layout") or {}).get("pages") or [1]) or 1
        n = max(1, math.ceil(pages / per))
        return min(n, len(ex.get("students") or []) or n)              # extra sheets of the same pupil are not another pupil
    except Exception:
        return 1


async def _own_batch(bid: int, owner) -> dict:
    try:
        b = await run_in_threadpool(exam_store().batch, bid)
        _own(await run_in_threadpool(exam_store().get, b["exam_id"]), owner)
    except exams_mod.ExamError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return b


@app.get("/api/batches/{bid}")
async def exam_batch(bid: int, request: Request):
    owner = _exam_admin(request)
    b = await _own_batch(bid, owner)
    k = exams_mod.link_key(auth_routes.ADMIN_TOKEN, b["exam_id"])
    b["links"] = {"pdf": f"/exam/batch/{bid}.pdf?k={k}", "csv": f"/exam/batch/{bid}.csv?k={k}"}
    return b


@app.post("/api/batches/{bid}/mark")
async def exam_mark(bid: int, payload: MarkRequest, request: Request):
    owner = _exam_admin(request)
    await _own_batch(bid, owner)
    try:
        return await run_in_threadpool(exam_store().set_mark, bid, payload.key, payload.qid, payload.mark)
    except exams_mod.ExamError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/exam/batch/{bid}.pdf")
async def exam_batch_pdf(bid: int, k: str = ""):
    b = await run_in_threadpool(exam_store().batch, bid, True)
    _link_ok(b["exam_id"], k)
    if not b.get("pdf"):
        raise HTTPException(status_code=404, detail="لسّا ما خلص التصحيح.")
    return _Resp(content=b["pdf"], media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="exam{b["exam_id"]}-graded.pdf"'})


@app.get("/exam/batch/{bid}.csv")
async def exam_batch_csv(bid: int, k: str = ""):
    b = await run_in_threadpool(exam_store().batch, bid)
    _link_ok(b["exam_id"], k)
    ex = await run_in_threadpool(exam_store().get, b["exam_id"])
    return _Resp(content=exams_mod.csv_marks(ex["exam"], b["results"]).encode("utf-8"), media_type="text/csv; charset=utf-8",
                 headers={"Content-Disposition": f'attachment; filename="exam{b["exam_id"]}-marks.csv"'})


@app.get("/teacher")
async def teacher_page():
    return FileResponse(ROOT / "static" / "teacher.html")


@app.get("/admin")
async def admin_page():
    return FileResponse(ROOT / "static" / "admin.html")


@app.get("/board")
async def board_page():
    return FileResponse(ROOT / "static" / "board.html")


@app.get("/api/voice/mode")
async def voice_mode():
    # NABIL_AR_VOICE=silma only on a host that runs the self-hosted Nabil voice; otherwise the phone's Arabic voice.
    # Default: Rami's natural Lebanese voice (/api/tts, free); "phone" keeps the phone's own Arabic voice.
    mode = os.getenv("NABIL_AR_VOICE", "natural").strip().lower()
    return {"arabic": "silma" if mode == "silma" else "browser" if mode == "phone" else "natural",
            "english": "browser en-US", "french": "browser fr-FR"}


@app.get("/health")
async def health():
    return {"ok": True, "service": "nabil-gemini-direct-agent", "configured": bool(API_KEY or CLASS_OR_KEY), "model": MODEL}


def _usage_of(chunk) -> tuple:
    meta = getattr(chunk, "usage_metadata", None)
    if not meta:
        return None
    prompt = (getattr(meta, "prompt_token_count", 0) or 0) + (getattr(meta, "tool_use_prompt_token_count", 0) or 0)
    output = (getattr(meta, "candidates_token_count", 0) or 0) + (getattr(meta, "thoughts_token_count", 0) or 0)
    return prompt, output


def _mark_failed() -> None:
    """The stream ends in an error: the wallet must not take anything for it."""
    m = ai_meter.METER.get()
    if m is not None:
        m.failed = True


def _reserve_usd(message: str, history: list) -> float:
    # Worst case for one question: every tool round re-sends the conversation plus tool results, at the longest answer.
    base_in = (len(SYSTEM_INSTRUCTIONS) + len(message) + sum(len(t.text) for t in history)) // 3 + 500
    return accounts.cost_usd(MODEL, MAX_TOOL_ROUNDS * (base_in + 3000), MAX_TOOL_ROUNDS * 1400)


@app.post("/api/chat/stream")
async def chat_stream(payload: MessageRequest, request: Request = None):
    # Resolve the paid routes before requiring the platform's Gemini key.
    code_key = _code_key(request)
    in_class = (class_device(request) and bool(CLASS_OR_KEY)) or bool(code_key)
    if not API_KEY and not in_class:
        raise HTTPException(status_code=503, detail="مفتاح الذكاء الاصطناعي مش مضبوط على الخدمة.")
    request_id = payload.request_id or uuid.uuid4().hex
    quota = None
    if REQUIRE_LOGIN and not class_device(request) and not _coded(request):   # class teacher / a paying code: no guest limit
        student = await run_in_threadpool(auth_routes.current_student_or_guest, request)
        if not student:
            raise HTTPException(status_code=401, detail={"kind": "login", "message": "سجّل دخولك أولاً."})
        if student["must_change_password"]:
            raise HTTPException(status_code=403, detail={"kind": "password", "message": "غيّر كلمة السر المؤقتة أولاً."})
        try:
            quota = await run_in_threadpool(auth_routes.store().reserve, student, request_id, MODEL,
                                            _reserve_usd(payload.message, payload.history))
        except accounts.QuotaError as exc:
            raise HTTPException(status_code=exc.code, detail={"kind": exc.kind, "message": exc.message})

    client = genai.Client(api_key=gkey()) if API_KEY else None
    contents = []
    for turn in payload.history[-8:]:
        contents.append(types.Content(
            role="user" if turn.role == "user" else "model",
            parts=[types.Part(text=turn.text)],
        ))
    message = payload.message.strip()
    screen = await nabil_tools.screen_context(payload.room)
    if screen:
        message += ("\n\n[ما على شاشة الطالب الآن في منصة نبيل (اللوح والصفحة): " + screen + "]"
                    "\n[إذا سأل الطالب عن شيء على اللوح («من وين جبنا هيدا؟»، «ليش هون f'؟»، «كيف طلع هالرقم؟») فأجب عن تلك الخطوة بالذات"
                    " كأستاذ في الصف: استعمل ملاحظات الأستاذ المخفية إن وُجدت لتلك الخطوة، وإن لم توجد فاستنتج من اللوح نفسه."
                    " لا تذكر كلمة «ملاحظات» ولا أنها مخفية، ولا تبتعد عن الخطوة إلى شرح عام.]"
                    "\n[جوابك سيُقرأ بصوت عالٍ: اكتب كلاماً منطوقاً فقط، بلا LaTeX ولا رموز تنسيق (لا نجوم ** ولا # ولا \\( \\)) ولا شرطات قوائم؛"
                    " اكتب الوحدات بالكلمات (سنتيمتر، متر، كيلوغرام) والكسور بالكلام (ثلاثة على أربعة)، وجمل قصيرة واضحة."
                    " إذا كان على الشاشة درس مفتوح وسؤال الطالب عن هذا الدرس، فأنهِ جوابك بجملة قصيرة مثل «يلا نكمّل الدرس»؛"
                    " وإلا (سؤال عن المنصة أو سؤال عام أو لا درس مفتوح) فلا تقلها أبداً."
                    " «هيدا» و«اياه» و«هالشي» تعود إلى آخر سؤال سأله الطالب، لا إلى أزرار الشاشة؛ لا تصف أزرار الشاشة إلا إذا سأل عنها صراحة.]"
                    "\n[لا تستطيع من هذا الحوار أن تكتب أو ترسم على اللوح. لا تقل أبداً إنك كتبت أو حطيت أو رسمت شيئاً عليه."
                    " إذا طلب إضافة على الرسمة فقل له أن يطلبها بجملة قصيرة مثل: «حط c على كل ضلع بالرسمة».]")
    message += ai_course.context_for(payload.message)
    message += platform_help.context_for(payload.message)      # «كيف بعمل مسابقة؟»: the steps of the platform's own instructions page
    if payload.lesson_context.strip():
        message += ("\n\n[الطالب في حصة على لوح الأستاذ نبيل، وسؤاله عن هذه الخطوة؛ أجب عنها ثم شجّعه على متابعة الحصة."
                    " إذا فيه «ملاحظة الأستاذ المخفية» فاعتمد عليها في الجواب ولا تذكر أنها ملاحظة: " + payload.lesson_context.strip() + "]")
    contents.append(types.Content(role="user", parts=[types.Part(text=message)]))
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_INSTRUCTIONS,
        temperature=0.45,
        max_output_tokens=1400,
        tools=[types.Tool(function_declarations=nabil_tools.DECLARATIONS)],
    )
    session = payload.session or payload.room

    usage = {"in": 0, "out": 0, "tools": 0, "measured": True, "text": 0}

    async def generate() -> AsyncIterator[str]:
        received = False
        failed_note = ""
        if in_class:                      # the teacher's device in his class: the whole answer on the OpenRouter key
            try:
                msgs = [{"role": "user" if t.role == "user" else "assistant", "content": t.text} for t in payload.history[-8:]]
                msgs.append({"role": "user", "content": message})
                if code_key:
                    async for piece in openrouter_stream(SYSTEM_INSTRUCTIONS + ORDERED, msgs, code_key):
                        received = True
                        yield ndjson({"type": "delta", "text": piece})
                    if received:
                        yield ndjson({"type": "done"})
                        return
                text = "" if code_key else await openrouter_answer(SYSTEM_INSTRUCTIONS, msgs)
                if text:
                    yield ndjson({"type": "delta", "text": text})
                    yield ndjson({"type": "done"})
                    return
            except Exception as exc:
                logger.warning("answer via OpenRouter failed (%s): %s", type(exc).__name__, str(exc)[:300])
                if received:                                  # cut in the middle: what came stays, nothing is started again
                    yield ndjson({"type": "done"})
                    return
        if client is None or code_key:            # a student never waits for the free share
            _mark_failed()
            yield ndjson({"type": "error", "text": "نبيل ما قدر يجاوب هلّق، وما انخصم شي. جرّب كمان مرة."})
            yield ndjson({"type": "done"})
            return
        try:
            if quota:
                yield ndjson({"type": "quota", **quota})
            # Gemini may ask for platform tools first; their results go back to it, then its answer streams.
            for _round in range(MAX_TOOL_ROUNDS):
                round_usage = None
                stream = await client.aio.models.generate_content_stream(model=MODEL, contents=contents, config=config)
                calls = []  # the model's own function-call parts (kept whole: Gemini needs their thought signatures)
                async for chunk in stream:
                    round_usage = _usage_of(chunk) or round_usage
                    parts = []
                    for cand in (getattr(chunk, "candidates", None) or [])[:1]:
                        parts = list(getattr(getattr(cand, "content", None), "parts", None) or [])
                    if parts:
                        for part in parts:
                            if getattr(part, "function_call", None):
                                calls.append(part)
                            elif getattr(part, "text", None) and not getattr(part, "thought", False):
                                received = True
                                usage["text"] += len(part.text)
                                yield ndjson({"type": "delta", "text": part.text})
                    else:
                        piece = getattr(chunk, "text", None)
                        if piece:
                            received = True
                            usage["text"] += len(piece)
                            yield ndjson({"type": "delta", "text": piece})
                if round_usage:
                    usage["in"] += round_usage[0]
                    usage["out"] += round_usage[1]
                else:
                    usage["measured"] = False
                if not calls:
                    break
                names = [c.function_call.name for c in calls]
                usage["tools"] += len(names)
                yield ndjson({"type": "status", "text": nabil_tools.TOOL_STATUS.get(names[0], "لحظة…"), "tools": names})
                results = await asyncio.gather(*[
                    nabil_tools.run_tool(c.function_call.name, dict(c.function_call.args or {}), session) for c in calls
                ])
                contents.append(types.Content(role="model", parts=calls))
                contents.append(types.Content(role="user", parts=[
                    types.Part.from_function_response(name=c.function_call.name, response={"result": r})
                    for c, r in zip(calls, results)
                ]))
            if not received:
                failed_note = "empty answer"
                _mark_failed()
                yield ndjson({"type": "error", "message": "ما وصل جواب. أعد السؤال."})
            else:
                yield ndjson({"type": "done"})
        except Exception as exc:
            # Keep the browser message generic; record a redacted provider diagnostic on Render.
            detail = str(exc).replace(API_KEY, "[REDACTED]") if API_KEY else str(exc)
            logger.error("Gemini request failed (%s): %s", type(exc).__name__, detail[:2000])
            failed_note = type(exc).__name__
            answered = False
            if not received and deepseek.enabled():
                # Gemini refused before saying anything: the text-only backup answers, inside its own 5 $ monthly cap.
                yield ndjson({"type": "status", "text": "لحظة، عم جاوبك من الخط الاحتياطي…"})
                try:
                    msgs = [{"role": "user" if t.role == "user" else "assistant", "content": t.text} for t in payload.history[-8:]]
                    msgs.append({"role": "user", "content": message})
                    text, _, _ = await deepseek.complete(backup_budget(), SYSTEM_INSTRUCTIONS, msgs)
                    if text.strip():
                        received = answered = True
                        usage["text"] += len(text)
                        failed_note = "gemini failed; answered by deepseek backup"
                        yield ndjson({"type": "delta", "text": text})
                        yield ndjson({"type": "done"})
                except Exception as exc2:
                    logger.error("DeepSeek backup unavailable (%s): %s", type(exc2).__name__, str(exc2)[:300])
            if not answered:
                _mark_failed()
                yield ndjson({"type": "error", "message": "تعذّر إكمال الرد الآن. حاول مجدداً بعد قليل."})
        finally:
            if usage["in"] or usage["out"]:
                ai_meter.record(MODEL, on_key=False, tin=usage["in"], tout=usage["out"])     # Gemini answered: same wallet, market price
            # Settle with the real token counts (also when the student closed the page mid-answer).
            if quota:
                if not usage["measured"]:
                    # no usage numbers from the provider: count conservatively from the text, and say so in the ledger
                    usage["in"] = max(usage["in"], (len(SYSTEM_INSTRUCTIONS) + len(payload.message)) // 3)
                    usage["out"] = max(usage["out"], usage["text"] // 2)
                    failed_note = (failed_note + " tokens estimated from text").strip()
                await run_in_threadpool(auth_routes.store().settle, request_id, usage["in"], usage["out"], usage["tools"],
                                        not received, failed_note)

    return StreamingResponse(
        generate(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


# ---------------- Ustaz Nabil teaches a library lesson on his board ----------------
import deepseek
_backup = None


def backup_budget() -> "deepseek.Budget":
    global _backup
    if _backup is None or _backup.store is not auth_routes.store():
        _backup = deepseek.Budget(auth_routes.store())
    return _backup

import figures
import images
import library
import teach
from pydantic import BaseModel as _BM


async def _gemini_json(system: str, prompt: str):
    try:
        return await _gemini_json_only(system, prompt)
    except Exception as exc:
        if _EXAM_CODE_KEY.get() is not None:
            raise
        if not deepseek.enabled():
            raise
        logger.error("Gemini JSON failed (%s); trying the DeepSeek backup", type(exc).__name__)
        return await deepseek.complete(backup_budget(), system + "\nAnswer with JSON only.", [{"role": "user", "content": prompt}],
                                       max_tokens=8000, json_mode=True)


def _transient(exc: Exception) -> bool:
    """Google busy for a moment (not the daily limit): worth trying again by ourselves."""
    t = str(exc)
    if re.search(r"per ?day|PerDay|daily", t, re.I):
        return False
    return bool(re.search(r"\b(429|500|502|503|504)\b|UNAVAILABLE|INTERNAL|overloaded|DEADLINE|timed? ?out|RESOURCE_EXHAUSTED", t, re.I))


async def _gemini_json_only(system: str, prompt: str):
    code_key = _EXAM_CODE_KEY.get()
    if code_key is not None:
        if not code_key:
            raise RuntimeError("Activation code has no active AI key")
        try:
            return await _openrouter_exam(system, [prompt])
        except Exception as exc:
            if not API_KEY:
                raise
            logger.warning("the code's key failed (%s); Gemini answers, charged to the same wallet", str(exc)[:160])
    if not API_KEY and CLASS_OR_KEY:
        return await _openrouter_exam(system, [prompt])
    client = genai.Client(api_key=gkey())
    for wait in (4, 10, 20, None):                       # a busy moment is retried quietly; the teacher hears of it only if it lasts
        try:
            resp = await client.aio.models.generate_content(model=MODEL, contents=prompt, config=types.GenerateContentConfig(
                system_instruction=system, temperature=0.35, max_output_tokens=16000, response_mime_type="application/json"))
            break
        except Exception as exc:
            if wait is None or not _transient(exc):
                raise
            logger.warning("Gemini busy (%s); retrying in %ss", type(exc).__name__, wait)
            await asyncio.sleep(wait)
    meta = getattr(resp, "usage_metadata", None)
    tin = (getattr(meta, "prompt_token_count", 0) or 0) if meta else 0
    tout = ((getattr(meta, "candidates_token_count", 0) or 0) + (getattr(meta, "thoughts_token_count", 0) or 0)) if meta else 0
    ai_meter.record(MODEL, on_key=False, tin=tin, tout=tout)
    return resp.text or "", tin, tout


_teacher = None
_images = None


def teacher() -> "teach.Teacher":
    global _teacher
    if _teacher is None or _teacher.store is not auth_routes.store():
        _teacher = teach.Teacher(auth_routes.store(), lambda s, p: _gemini_json(s, p), MODEL)
    return _teacher


def image_quota() -> "images.ImageQuota":
    global _images
    if _images is None or _images.store is not auth_routes.store():
        _images = images.ImageQuota(auth_routes.store())
    return _images


def _code_key(request) -> str:
    """The OpenRouter key of the activation code behind this request (wallet on, code active), else ""."""
    if request is None or not wallet.enabled():
        return ""
    try:
        r = openrouter_student_keys.row_by_session(request.headers.get("x-nabil-code-session", ""))
        if r is None or r.status != "active" or not r.key_encrypted:
            return ""
        return openrouter_student_keys._cipher().decrypt(r.key_encrypted.encode()).decode()
    except Exception:
        return ""


def _exam_code_key(request) -> str:
    """Resolve the active activation-code key for exam AI, independently of wallet middleware state."""
    session = request.headers.get("x-nabil-code-session", "") if request is not None else ""
    if not session:
        return ""
    try:
        row = openrouter_student_keys.row_by_session(session)
        if row is None or row.status != "active" or not row.key_encrypted:
            return ""
        return openrouter_student_keys._cipher().decrypt(row.key_encrypted.encode()).decode()
    except Exception:
        return ""


class _ExamCodeKeyMW(_BHM):
    """Bind each exam request to its own activated code key; ContextVar is safe across concurrent users."""
    async def dispatch(self, request, call_next):
        path = request.url.path
        is_teach = path.startswith("/api/teach/") or path.startswith("/api/reading/")      # reading: the code's key when there is one
        is_exam_ai = (is_teach or path in ("/api/exams", "/api/exams/import") or
                      (path.startswith("/api/exams/") and path.endswith("/grade")))
        session = request.headers.get("x-nabil-code-session", "")
        if not is_exam_ai or not session:
            return await call_next(request)
        key = _exam_code_key(request)
        if not key and is_teach:
            return await call_next(request)
        if not key:
            return _JR(status_code=401, content={"detail": "كود التفعيل غير صالح أو لا يملك مفتاحاً نشطاً. أعد تفعيل الكود."})
        token = _EXAM_CODE_KEY.set(key)
        try:
            return await call_next(request)
        finally:
            _EXAM_CODE_KEY.reset(token)


app.add_middleware(_ExamCodeKeyMW)


class _ExhaustedCodeGateMW(_BHM):
    """An exhausted activation code must not fall through to the platform/free account on ANY API route."""
    async def dispatch(self, request, call_next):
        session = request.headers.get("x-nabil-code-session", "")
        path = request.url.path
        if (not session or path in ("/api/student/code/balance", "/api/student/code/activate")
                or path in ("/health", "/api/wallet/balance", "/powerpoint", "/jobs") or path.startswith(("/static/", "/api/admin/", "/api/internal/"))
                or (request.method == "GET" and path.startswith(("/api/batches/", "/api/student/code/powerpoint/", "/api/student/code/jobs/")))):      # what he already paid for stays his
            return await call_next(request)
        try:
            row = openrouter_student_keys.row_by_session(session)
        except Exception:
            # Preserve service availability if the code store itself is temporarily unreachable.
            return await call_next(request)
        if row is not None and row.status == "exhausted":
            return _JR(status_code=402, content={"detail": {
                "wallet": "empty",
                "message": wallet.NEW_CODE, "phone": "70114995", "percent_left": 0
            }})
        if row is not None and row.status != "active":
            return _JR(status_code=403, content={"detail": {
                "wallet": "revoked",
                "message": "كود الاشتراك موقوف. تواصل مع الأستاذ نبيل."
            }})
        return await call_next(request)


app.add_middleware(_ExhaustedCodeGateMW)


def _coded(request) -> bool:
    """A student/teacher with an activation code while the wallet is on: they pay per use, so no account and no guest limit."""
    if request is None or not wallet.enabled():
        return False
    try:
        row = openrouter_student_keys.row_by_session(request.headers.get("x-nabil-code-session", ""))
        return row is not None and row.status == "active"
    except Exception:
        return False


async def _student_or_admin(request: Request):
    """The teachers' pages (exams, lesson voices) may listen too, with no student account: admin header or a teacher's device key."""
    if request is not None and request.headers.get("x-nabil-admin"):
        auth_routes.require_admin(request)
        return {"student_id": "admin", "daily_quota": None, "must_change_password": False, "username": "admin"}
    if class_device(request) or _coded(request):            # the teacher's class device, or a paying code
        return {"student_id": "teacher", "daily_quota": None, "must_change_password": False, "username": "teacher"}
    if request is not None and re.fullmatch(r"[a-f0-9]{32}", request.headers.get("x-nabil-teacher", "")):
        return {"student_id": "teacher", "daily_quota": None, "must_change_password": False, "username": "teacher"}
    return await _student(request)


async def _student(request: Request):
    if _coded(request):                                      # a paying code: the wallet is its account and its limit
        return {"student_id": "code", "daily_quota": None, "must_change_password": False, "username": "code", "coded": True}
    if not REQUIRE_LOGIN:
        return {"student_id": "dev", "daily_quota": None, "must_change_password": False, "username": "dev"}
    s = await run_in_threadpool(auth_routes.current_student_or_guest, request)
    if not s:
        raise HTTPException(status_code=401, detail={"kind": "login", "message": "سجّل دخولك أولاً."})
    if s["must_change_password"]:
        raise HTTPException(status_code=403, detail={"kind": "password", "message": "غيّر كلمة السر المؤقتة أولاً."})
    return s


async def _metered(student, request_id: str, call):
    """One AI call taken from the student's daily questions: reserve, call, settle with the real tokens (refund on failure)."""
    if not API_KEY and not _EXAM_CODE_KEY.get():
        raise HTTPException(status_code=503, detail="مفتاح الذكاء الاصطناعي مش مضبوط على الخدمة.")
    rid = request_id or uuid.uuid4().hex
    account = REQUIRE_LOGIN and not student.get("coded")
    if account:
        try:
            await run_in_threadpool(auth_routes.store().reserve, student, rid, MODEL, accounts.cost_usd(MODEL, 8000, 3000))
        except accounts.QuotaError as exc:
            raise HTTPException(status_code=exc.code, detail={"kind": exc.kind, "message": exc.message})
    try:
        result, tin, tout = await call()
    except Exception as exc:
        if account:
            await run_in_threadpool(auth_routes.store().settle, rid, 0, 0, 0, True, type(exc).__name__)
        raise HTTPException(status_code=503, detail={"kind": "ai", "message": "تعذّر الرد الآن. جرّب بعد قليل."})
    if account:
        await run_in_threadpool(auth_routes.store().settle, rid, tin, tout, 0, False, "lesson")
    return result


class TeachStart(_BM):
    lesson_id: str = Field(min_length=2, max_length=64)
    board_lang: str = Field(default="en", pattern="^(en|fr|ar)$")
    request_id: str = Field(default="", max_length=64)


class TeachStep(TeachStart):
    section: int = Field(ge=0, le=20)
    step: int = Field(default=0, ge=0, le=20)
    note: str = Field(default="", max_length=400)
    answer: str = Field(default="", max_length=500)


class FigureRequest(_BM):
    spec: dict


# ---- «نص من صورة»: read a page aloud, listen to the student reading or reciting it, and dictation (same key and wallet as the rest) ----
class ReadingRequest(_BM):
    image_b64: str = Field(min_length=100, max_length=14_000_000)
    image_type: str = Field(default="image/jpeg", pattern="^image/(jpeg|png|webp|heic|heif)$")
    original: str = Field(default="", max_length=8000)
    lang: str = Field(default="ar", pattern="^(ar|en|fr)$")


READ_SYS = """أنت تقرأ صورة صفحة من كتاب مدرسي أو دفتر أو ورقة (تاريخ، جغرافيا، تربية، نص عربي أو إنكليزي أو فرنسي، شعر، محفوظة...).
انسخ النص المكتوب في الصورة حرفياً كما هو، بالترتيب الطبيعي للقراءة، مع الحركات إن وُجدت، ومع فقراته وأسطر الشعر (سطر لكل بيت أو شطر).
لا تلخّص ولا تشرح ولا تصحّح ولا تضف شيئاً. تجاهل أرقام الصفحات والعناوين الجانبية والصور والتمارين إن لم تكن جزءاً من النص الرئيسي.
إن كانت الصورة غير مقروءة أو بلا نص، فقل ذلك.
أعد JSON فقط: {"ok": true, "lang": "ar|en|fr", "title": "عنوان النص إن وُجد", "text": "النص"} أو {"ok": false, "why": "السبب بجملة قصيرة"}"""

DICT_SYS = """أنت معلّم يصحّح إملاء تلميذ. في الصورة ما كتبه التلميذ بخط يده، ومعك النص الأصلي الذي أُملي عليه.
1) اقرأ خط التلميذ كما هو بدقة (حتى لو كان سيئاً)، من دون تصحيحه.
2) قارنه بالنص الأصلي كلمة كلمة وسجّل كل خطأ: كلمة مكتوبة خطأ (همزة، تاء مربوطة/مفتوحة، ألف لينة، تنوين، حرف ناقص أو زائد، spelling, accent...)، أو كلمة ناقصة، أو زائدة.
3) لا تحسب جمال الخط ولا علامات الترقيم البسيطة خطأ. إن لم تستطع قراءة كلمة فاذكرها في unclear ولا تعتبرها خطأ.
4) لكل خطأ: الصواب، ما كتبه، ونوع الخطأ، ونصيحة قصيرة تساعده يتذكّر القاعدة.
5) score من 10 (10 بلا أخطاء)، وfeedback: جملتان مشجّعتان بالعربية اللبنانية البسيطة.
أعد JSON فقط: {"written": "...", "mistakes": [{"expected": "...", "written": "...", "kind": "...", "tip": "..."}], "unclear": ["..."], "score": 0, "feedback": "..."}"""


def _reading_json(text: str) -> dict:
    t = re.sub(r"^```(?:json)?|```$", "", (text or "").strip(), flags=re.M).strip()
    try:
        return json.loads(t)
    except Exception:
        m = re.search(r"\{[\s\S]*\}", t)
        return json.loads(m.group(0)) if m else {}


def _reading_image(payload: ReadingRequest) -> tuple:
    import base64 as _b64
    try:
        return (payload.image_type, _b64.b64decode(payload.image_b64.split(",")[-1]))
    except Exception:
        raise HTTPException(status_code=400, detail="ما قدرت إفتح الصورة.")


@app.post("/api/reading/read")
async def reading_read(payload: ReadingRequest, request: Request):
    """A photo of a text → the text itself, word for word (for «اقرالي», «سمّعلي», «استظهار», «إملاء»)."""
    await _student(request)
    if not (API_KEY or CLASS_OR_KEY or _EXAM_CODE_KEY.get()):
        raise HTTPException(status_code=503, detail="مفتاح الذكاء الاصطناعي مش مضبوط على الخدمة.")
    try:
        out, _, _ = await _gemini_vision(READ_SYS, [_reading_image(payload), "انسخ النص الذي في الصورة."])
        d = _reading_json(out)
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("reading read failed: %s %s", type(exc).__name__, str(exc)[:200])
        raise HTTPException(status_code=503, detail="ما قدرت إقرا الصورة هلّق. جرّب كمان مرة.")
    text = str(d.get("text") or "").strip()
    if not d.get("ok", True) or len(text) < 3:
        raise HTTPException(status_code=422, detail=str(d.get("why") or "ما في نص واضح بالصورة. صوّر الصفحة من قريب وبضو منيح."))
    lang = d.get("lang") if d.get("lang") in ("ar", "en", "fr") else ("ar" if re.search(r"[\u0600-\u06FF]", text) else "en")
    return {"ok": True, "lang": lang, "title": str(d.get("title") or "")[:200], "text": text[:8000]}


@app.post("/api/reading/dictation")
async def reading_dictation(payload: ReadingRequest, request: Request):
    """The photo of what the student wrote during «إملاء» → his mistakes against the original, with a tip for each."""
    await _student(request)
    if not payload.original.strip():
        raise HTTPException(status_code=400, detail="ما في نص أصلي للمقارنة.")
    if not (API_KEY or CLASS_OR_KEY or _EXAM_CODE_KEY.get()):
        raise HTTPException(status_code=503, detail="مفتاح الذكاء الاصطناعي مش مضبوط على الخدمة.")
    try:
        out, _, _ = await _gemini_vision(DICT_SYS, [_reading_image(payload), "النص الأصلي الذي أُملي:\n" + payload.original.strip()])
        d = _reading_json(out)
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("reading dictation failed: %s %s", type(exc).__name__, str(exc)[:200])
        raise HTTPException(status_code=503, detail="ما قدرت صحّح هلّق. جرّب كمان مرة.")
    mistakes = [{k: str(m.get(k) or "")[:300] for k in ("expected", "written", "kind", "tip")} for m in (d.get("mistakes") or []) if isinstance(m, dict)][:60]
    try:
        score = max(0, min(10, float(d.get("score"))))
    except Exception:
        score = None
    return {"ok": True, "written": str(d.get("written") or "")[:8000], "mistakes": mistakes, "unclear": [str(x)[:100] for x in (d.get("unclear") or [])][:20],
            "score": score, "feedback": str(d.get("feedback") or "")[:600]}


@app.get("/api/library")
async def library_list(grade: int = 0, subject: str = ""):
    items = library.lessons(grade, subject)
    return {"ok": True, "count": len(items), "lessons": items}


@app.post("/api/teach/start")
async def teach_start(payload: TeachStart, request: Request = None):
    student = await _student(request)
    t = teacher()
    hit = await run_in_threadpool(t.cached, payload.lesson_id, payload.board_lang)
    if hit:
        return {"ok": True, "cached": True, "script": hit}
    if not API_KEY and not _EXAM_CODE_KEY.get():
        raise HTTPException(status_code=503, detail="مفتاح الذكاء الاصطناعي مش مضبوط على الخدمة.")
    # preparing a new lesson uses one of the student's questions; every later student gets it free
    rid = payload.request_id or uuid.uuid4().hex
    account = REQUIRE_LOGIN and not student.get("coded")
    if account:
        try:
            await run_in_threadpool(auth_routes.store().reserve, student, rid, MODEL, accounts.cost_usd(MODEL, 30000, 16000))
        except accounts.QuotaError as exc:
            raise HTTPException(status_code=exc.code, detail={"kind": exc.kind, "message": exc.message})
    try:
        script = await t.script(payload.lesson_id, payload.board_lang)
    except (teach.ScriptError, accounts.QuotaError) as exc:
        if account:
            await run_in_threadpool(auth_routes.store().settle, rid, 0, 0, 0, True, "script")
        raise HTTPException(status_code=503, detail={"kind": "script", "message": "ما قدرت حضّر هالدرس هلّق. جرّب بعد شوي.", "why": str(getattr(exc, "message", exc))[:200]})
    if account:
        await run_in_threadpool(auth_routes.store().settle, rid, 0, 0, 0, False, "lesson script (platform cost)")
    return {"ok": True, "cached": script.get("cached", False), "script": script}


# ---------- lessons read once by Gemini's voice and kept (lesson_audio.py) ----------
_laudio = None


def laudio() -> "lesson_audio.LessonAudio":
    global _laudio
    if _laudio is None or _laudio.store is not auth_routes.store():
        _laudio = lesson_audio.LessonAudio(auth_routes.store(), lambda text: lesson_audio.gemini_pcm(API_KEY, text))
    return _laudio


@app.get("/api/lesson-audio/{lesson_id}/{sec}/{step}")
async def lesson_audio_get(lesson_id: str, sec: int, step: int, lang: str = "en", request: Request = None):
    await _student_or_admin(request)
    script = await run_in_threadpool(teacher().cached, lesson_id, lang)
    mp3 = await run_in_threadpool(laudio().get, script or {}, lesson_id, lang, sec, step) if script else None
    if not mp3:
        # the first pupil who opens a lesson that has no saved voice starts it (in the background, on the free share):
        # it is made once and then every pupil hears it, at no further cost
        if script and API_KEY and not (accounts.BILLING_MODE == "paid" and os.getenv("NABIL_LESSON_AUDIO_PAID", "") != "1"):
            import time as _t
            key = f"{lesson_id}:{lang}"
            q = laudio().jobs.get("queue") or {}
            limited = q.get("limit_at") and _t.time() < _next_reset(q["limit_at"])
            if not limited and _t.time() - _ONDEMAND.get(key, 0) > 3600:
                _ONDEMAND[key] = _t.time()
                asyncio.get_running_loop().create_task(laudio().generate(script, lesson_id, lang))
        raise HTTPException(status_code=404, detail="no saved audio")
    return _Resp(content=mp3, media_type="audio/mpeg", headers={"Cache-Control": "private, max-age=604800"})


_ONDEMAND: dict = {}


@app.get("/api/admin/lesson-audio/{lesson_id}")
async def lesson_audio_status(lesson_id: str, lang: str = "en", request: Request = None):
    script = await run_in_threadpool(teacher().cached, lesson_id, lang)
    if not script:
        return {"ok": True, "script": False, "total": 0, "done": 0, "running": False, "message": "", "steps": []}
    return {"ok": True, "script": True, "title": script.get("title"), **laudio().status(script, lesson_id, lang)}


@app.post("/api/admin/lesson-audio/{lesson_id}")
async def lesson_audio_make(lesson_id: str, background: BackgroundTasks, lang: str = "en", request: Request = None):
    # open with no code; a few lessons a day per connection (Gemini's free limit is shared by the whole platform)
    if not request.headers.get("x-nabil-admin"):
        _exam_quota(request, "voice", int(os.getenv("NABIL_VOICE_LESSONS_PER_DAY", "6")))
    if not API_KEY:
        raise HTTPException(status_code=503, detail="مفتاح الذكاء الاصطناعي مش مضبوط على الخدمة.")
    # free first: on a paid Gemini key the voice would cost money, so it needs the admin's explicit switch
    if accounts.BILLING_MODE == "paid" and os.getenv("NABIL_LESSON_AUDIO_PAID", "") != "1":
        raise HTTPException(status_code=403, detail="المفتاح صار مدفوع: توليد الصوت متوقف إلا بموافقة صريحة (NABIL_LESSON_AUDIO_PAID=1).")
    if not library.lesson(lesson_id):
        raise HTTPException(status_code=404, detail="الدرس مش بالمكتبة.")
    try:
        script = await teacher().script(lesson_id, lang)          # the lesson's board script (made once if new)
    except (teach.ScriptError, accounts.QuotaError) as exc:
        raise HTTPException(status_code=503, detail="ما قدرت حضّر نص الدرس: " + str(getattr(exc, "message", exc))[:160])
    background.add_task(laudio().generate, script, lesson_id, lang)
    return {"ok": True, "started": True}


# The lessons are voiced by themselves, every day, without anyone opening them: whenever the service is awake, every half
# hour, the list (default: grade 9 and grade 12 maths) goes on from where it stopped — after Google's daily free share is
# used up it waits for the next reset (midnight Pacific ≈ 10:00 Beirut). NABIL_AUTO_VOICE="" turns it off.
def _interleaved(grades: str, subject: str, chunk: int = 5) -> list:
    """The first 5 lessons of each grade, then the next 5 of each grade…: all grades move on together."""
    lists = [library.lessons(int(g), subject) for g in grades.split(",") if g.strip().isdigit()]
    out, i = [], 0
    while any(i < len(l) for l in lists):
        for l in lists:
            out += l[i:i + chunk]
        i += chunk
    return out


def _next_reset(after: float) -> float:
    import datetime as _dt
    t = _dt.datetime.fromtimestamp(after, _dt.timezone.utc)
    r = t.replace(hour=8, minute=5, second=0, microsecond=0)
    return (r if r > t else r + _dt.timedelta(days=1)).timestamp()


async def _auto_voice_loop() -> None:
    import time as _t
    # on by default on Render only (tests and local runs stay quiet unless NABIL_AUTO_VOICE is set)
    spec = os.getenv("NABIL_AUTO_VOICE", "9,12:math" if os.getenv("RENDER") else "").strip()
    if not spec or ":" not in spec:
        return
    grades, subject = spec.split(":", 1)
    await asyncio.sleep(60)
    while True:
        try:
            q = laudio().jobs.get("queue") or {}
            paid_blocked = accounts.BILLING_MODE == "paid" and os.getenv("NABIL_LESSON_AUDIO_PAID", "") != "1"
            waiting = q.get("limit_at") and _t.time() < _next_reset(q["limit_at"])
            if API_KEY and not paid_blocked and not q.get("running") and not q.get("complete") and not waiting:
                items = _interleaved(grades, subject)
                await laudio().generate_many(items, "en", lambda i, l: teacher().script(i, l))
        except Exception as exc:
            logger.warning("auto voice: %s", type(exc).__name__)
        await asyncio.sleep(1800)


@app.on_event("startup")
async def _start_auto_voice() -> None:
    asyncio.get_running_loop().create_task(_auto_voice_loop())


@app.post("/api/admin/lesson-audio-all")
async def lesson_audio_all(background: BackgroundTasks, grades: str = "9,12", subject: str = "math", lang: str = "en", request: Request = None):
    """Every lesson of these grades (default: grade 9 and grade 12 maths), one after the other, within the free limit."""
    if not API_KEY:
        raise HTTPException(status_code=503, detail="مفتاح الذكاء الاصطناعي مش مضبوط على الخدمة.")
    if accounts.BILLING_MODE == "paid" and os.getenv("NABIL_LESSON_AUDIO_PAID", "") != "1":
        raise HTTPException(status_code=403, detail="المفتاح صار مدفوع: توليد الصوت متوقف إلا بموافقة صريحة (NABIL_LESSON_AUDIO_PAID=1).")
    items = _interleaved(grades, subject)
    background.add_task(laudio().generate_many, items, lang, lambda i, l: teacher().script(i, l))
    return {"ok": True, "lessons": len(items)}


@app.get("/api/admin/lesson-audio-all")
async def lesson_audio_all_status():
    q = laudio().jobs.get("queue") or {}
    return {"running": q.get("running", False), "done": q.get("done", 0), "total": q.get("total", 0), "message": q.get("message", "")}


# ---------- «إنتاج فيديو للدرس»: the lesson on the board -> one MP4 (lesson_video.py) ----------
class VideoRequest(BaseModel):
    lesson_id: str = Field(min_length=3, max_length=80)
    board_lang: str = Field(default="en", pattern="^(en|fr|ar)$")
    trial_steps: int = Field(default=0, ge=0, le=12)        # a short trial: only the first steps, not published


def _first_steps(script: dict, n: int) -> dict:
    """The lesson cut after its first n steps (same section/step numbers, so the saved voices match)."""
    out, left = {**script, "sections": []}, n
    for sec in script.get("sections") or []:
        if left <= 0:
            break
        steps = (sec.get("steps") or [])[:left]
        left -= len(steps)
        out["sections"].append({**sec, "steps": steps})
    return out


async def _code_video_voices(jid: str, script: dict, or_key: str) -> tuple:
    """A teacher's video on his activation code: every step read by the platform's paid voice (the same Nabil voice the board
    uses on a code, OpenRouter on the code's own key), two tries per step, never a free voice instead (Ustaz Nabil 26/12)."""
    steps = lesson_video.plan(script)
    audio, usd = [], 0.0
    for index, s in enumerate(steps, 1):
        text = lesson_audio.spoken(s.get("say", ""))[:1500]
        if not text:
            audio.append(b"")
            continue
        lesson_video._set(jid, status="voicing", progress=round(1 + 18 * index / max(1, len(steps)), 1),
                          message=f"عم سجّل بصوت نبيل… {index} من {len(steps)}")
        pcm = None
        for attempt in (1, 2):
            try:
                pcm = await asyncio.wait_for(lesson_audio.openrouter_pcm(or_key, text, {}), timeout=40)
                break
            except Exception as exc:
                logger.warning("video voice on the code's key failed, try %s (%s)", attempt, type(exc).__name__)
        if pcm is None:
            return None, usd
        audio.append(await run_in_threadpool(lesson_audio.mp3_of, pcm))
        usd += _voice_usd(text)
    return audio, usd


async def _video_job(jid: str, script: dict, lesson_id: str, lang: str, publish: bool = True, or_key: str = "", hold=None) -> None:
    la = laudio()
    try:
        if or_key:
            audio, usd = await _code_video_voices(jid, script, or_key)
            if audio is None:
                if hold is not None:
                    await wallet.settle(hold, False, key_cost=usd, provider="m:openrouter", model="tts")
                return lesson_video.fail(jid, "ما قدرت سجّل صوت نبيل لكل الخطوات. ما انخصم إلا الصوت يلّي انعمل. جرّب بعد شوي.")
            if hold is not None:
                await wallet.settle(hold, True, real_cost=usd, key_cost=usd, provider="m:openrouter", model="tts")
            lesson_video._set(jid, voice="gemini", rami_steps=0)
            lesson_video.launch(jid, script, audio)
            # Ustaz Nabil 26/12: the first video of a lesson goes up once on his channel; the next students watch that copy for free
            item = library.lesson(lesson_id)
            if item and publish and _youtube_on():
                asyncio.get_running_loop().create_task(_publish_after(jid, item, script, lang, voice="gemini"))
            return
        st = la.status(script, lesson_id, lang)
        if st["done"] < st["total"]:                     # steps not voiced yet: voice them once (the same saved lesson audio)
            lesson_video._set(jid, status="voicing", progress=1,
                              message=f"عم حضّر صوت نبيل للخطوات يلّي ما إلها صوت محفوظ… ({st['done']} من {st['total']})")
            if not API_KEY:
                return lesson_video.fail(jid, "مفتاح الذكاء الاصطناعي مش مضبوط على الخدمة.")
            while True:
                r = await la.generate(script, lesson_id, lang)
                st = la.status(script, lesson_id, lang)
                if r != "busy" or st["done"] >= st["total"]:
                    break
                # the whole lesson is being voiced already (another video): wait for the steps this one needs
                lesson_video._set(jid, message=f"عم حضّر صوت نبيل للخطوات… ({st['done']} من {st['total']})")
                await asyncio.sleep(4)
        if (lesson_video.get(jid) or {}).get("status") == "failed":
            return
        # steps still without Gemini's voice (Google's free daily share used up): Rami's free voice reads them, so the
        # video is made now; the Gemini-voiced version is published on its own later
        audio, rami = [], 0
        for s in lesson_video.plan(script):
            mp3 = await run_in_threadpool(la.get, script, lesson_id, lang, s["sec"], s["step"])
            if not mp3 and lesson_audio.spoken(s["say"]):
                if not rami:
                    lesson_video._set(jid, message="الحصة المجانية لصوت نبيل خلصت لليوم: الخطوات الباقية بصوت رامي…")
                try:
                    mp3 = await tts.synth(lesson_audio.spoken(s["say"]), "rami")
                    rami += 1
                except Exception:
                    return lesson_video.fail(jid, "ما قدرت إعمل صوت لكل الخطوات (ولا بصوت نبيل ولا بصوت رامي). جرّب بعد شوي.")
            audio.append(mp3 or b"")
        voice = "gemini" if not rami else ("rami" if rami == len(audio) else "mixed")
        lesson_video._set(jid, voice=voice, rami_steps=rami)
        lesson_video.launch(jid, script, audio)
        item = library.lesson(lesson_id)
        if item and _youtube_on():
            asyncio.get_running_loop().create_task(_publish_after(jid, item, script, lang, voice=voice, trial=not publish))
    except Exception as exc:
        logger.exception("Lesson video failed while using platform TTS")
        lesson_video.fail(jid, "ما قدرت إعمل الفيديو بصوت المنصة: " + type(exc).__name__)


@app.post("/api/lesson-video")
async def lesson_video_make(payload: VideoRequest, request: Request = None):
    ck = _code_key(request)                          # a teacher's code: the video is made and paid on his own code (×2, like the board)
    if not ck and wallet.enabled() and not (request is not None and request.headers.get("x-nabil-admin")) and not class_device(request):
        raise HTTPException(status_code=403, detail="عمل الفيديوهات للأستاذ نبيل بس.")
    await _student_or_admin(request)
    script = await run_in_threadpool(teacher().cached, payload.lesson_id, payload.board_lang)
    if not script:
        raise HTTPException(status_code=404, detail="افتح الدرس على اللوح أولاً، بعدين اعمل الفيديو.")
    trial = payload.trial_steps > 0
    if ck and not trial:                             # already on the channel: the student watches it there, nothing is charged
        ready = await run_in_threadpool(_ready_on_youtube, payload.lesson_id, payload.board_lang)
        if ready:
            return {"ok": True, "job": "", "youtube": ready, "free": True}
    if trial:
        script = _first_steps(script, payload.trial_steps)
        lesson_video.cancel_voicing("وقّفت هالفيديو لصالح التجربة القصيرة؛ الصوت يلّي انعمل محفوظ.")
    try:
        jid = lesson_video.reserve(payload.lesson_id, payload.board_lang)
    except lesson_video.VideoError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    hold = None
    if ck:
        try:
            row = openrouter_student_keys.row_by_session(request.headers.get("x-nabil-code-session", ""))
            hold = await wallet.hold(row, "lesson_video", 1, (request.headers.get("x-nabil-op", "") or secrets.token_hex(12))[:120],
                                     request.headers.get("x-nabil-approve", "") == "1")
        except HTTPException:
            lesson_video.fail(jid, "الرصيد ما بيكفي للفيديو.")
            raise
    lesson_video._set(jid, trial=trial)
    asyncio.get_running_loop().create_task(_video_job(jid, script, payload.lesson_id, payload.board_lang, publish=not trial, or_key=ck, hold=hold))
    return {"ok": True, "job": jid}


@app.get("/api/lesson-video/{jid}")
async def lesson_video_status(jid: str):
    j = lesson_video.get(jid)
    if not j:
        raise HTTPException(status_code=404, detail="ما في فيديو بهالرقم.")
    return j


@app.get("/api/lesson-video/{jid}/file")
async def lesson_video_file(jid: str, download: int = 0):
    p = lesson_video.output(jid)
    if not p:
        raise HTTPException(status_code=404, detail="الفيديو مش جاهز.")
    j = lesson_video.get(jid) or {}
    name = f"nabil-{j.get('lesson_id', 'lesson')}.mp4"
    return FileResponse(p, media_type="video/mp4", filename=name if download else None)


# ---------- YouTube: the channel linked once; each finished lesson video published; the video library ----------
_yt = None


def yt() -> "youtube_publish.YouTube":
    global _yt
    if _yt is None or _yt.store is not auth_routes.store():
        _yt = youtube_publish.YouTube(auth_routes.store())
    return _yt


def _public_base(request: Request) -> str:
    base = os.getenv("NABIL_PUBLIC_URL") or str(request.base_url)
    if not re.match(r"https?://(127\.0\.0\.1|localhost)", base):
        base = base.replace("http://", "https://")
    return base.rstrip("/")


def _page(title: str, body: str) -> _HTML:
    return _HTML(f'''<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>body{{font:18px/1.8 system-ui,Tahoma,sans-serif;background:#0d1a2e;color:#eef3fa;padding:24px;max-width:640px;margin:auto}}
a.b{{display:inline-block;background:#1f6feb;color:#fff;padding:12px 18px;border-radius:12px;text-decoration:none;font-weight:700;margin:6px 0}}</style></head>
<body>{body}</body></html>''')


@app.get("/api/youtube/connect")
async def youtube_connect(request: Request):
    if not youtube_publish.configured():
        return _page("ربط يوتيوب", "<h2>ربط قناة يوتيوب</h2><p>لازم أول شي تحط YOUTUBE_CLIENT_ID و YOUTUBE_CLIENT_SECRET بإعدادات Render (Environment)، بعدين ترجع لهون.</p>")
    return RedirectResponse(youtube_publish.auth_link(_public_base(request)))


@app.get("/api/youtube/callback")
async def youtube_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    if error == "access_denied":
        return _page("ربط يوتيوب", "<h2>Google رفضت الربط (access_denied)</h2><ol>"
                     "<li>إذا التطبيق بعدو «Testing»: زيد إيميل القناة بـ <b>Test users</b>، أو كبوس <b>Publish app</b> — "
                     "<a style='color:#7cc4ff' href='https://console.cloud.google.com/auth/audience'>صفحة Audience</a>.</li>"
                     "<li>إذا طلعت «Google hasn't verified this app»: كبوس <b>Advanced</b> ثم <b>Go to NABIL AI</b> ثم <b>Continue</b> (مش «Back to safety»).</li>"
                     "<li>اختار حساب قناة <b>Nabil Akil</b> نفسه من اللائحة (إذا القناة حساب علامة تجارية).</li></ol>"
                     "<a class=b href=/api/youtube/connect>جرّب مرة تانية</a>")
    if error or not code:
        return _page("ربط يوتيوب", f"<h2>ما تمّ الربط</h2><p>{_esc_html(error or 'ما وصلت موافقة.')}</p><a class=b href=/api/youtube/connect>جرّب مرة تانية</a>")
    if not youtube_publish.check_state(state):
        return _page("ربط يوتيوب", "<h2>الرابط قديم</h2><a class=b href=/api/youtube/connect>ابدأ الربط من جديد</a>")
    try:
        r = await run_in_threadpool(yt().connect, code, _public_base(request))
    except youtube_publish.YouTubeError as exc:
        return _page("ربط يوتيوب", f"<h2>ما تمّ الربط</h2><p>{_esc_html(str(exc))}</p><a class=b href=/api/youtube/connect>جرّب مرة تانية</a>")
    return _page("ربط يوتيوب", f"<h2>✅ قناة «{_esc_html(r['channel'])}» مربوطة</h2><p>من هلّق، كل فيديو درس بيخلص بينرفع لحالو على القناة وبينحط بقوائم المادة والصف.</p><a class=b href=/videos>📺 مكتبة الفيديوهات</a>")


def _esc_html(s: str) -> str:
    import html as _h
    return _h.escape(str(s or ""))


@app.get("/api/youtube/status")
async def youtube_status():
    a = await run_in_threadpool(yt().connected) if youtube_publish.configured() else None
    return {"configured": youtube_publish.configured(), "connected": bool(a), "channel": (a or {}).get("channel_title", ""), "handle": (a or {}).get("handle", "")}


@app.post("/api/youtube/import")
async def youtube_import():
    """The channel's existing videos linked to their lessons (only when the title names one lesson exactly)."""
    try:
        return await run_in_threadpool(yt().import_channel, library.catalog())
    except youtube_publish.YouTubeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@app.get("/api/videos")
async def videos_list(lesson_id: str = "", subject: str = "", grade: int = 0, track: str = "", q: str = ""):
    rows = await run_in_threadpool(yt().videos, lesson_id)
    qn = q.strip().lower()
    rows = [r for r in rows if (not subject or r["subject"] == subject) and (not grade or r["grade"] == grade)
            and (not track or (r["track"] or "") == track) and (not qn or qn in (r["title"] or "").lower() or qn in (r["lesson_title"] or "").lower())]
    return {"videos": rows}


@app.get("/videos")
async def videos_page():
    return FileResponse(ROOT / "static" / "videos.html")


def _youtube_on() -> bool:
    """Lesson videos go up on the channel (Ustaz Nabil 26/12); NABIL_VIDEO_YOUTUBE=0 stops it."""
    return os.getenv("NABIL_VIDEO_YOUTUBE", "1") != "0"


def _ready_on_youtube(lesson_id: str, lang: str):
    """The lesson's video already on the channel, in the board's language if there is one."""
    if not youtube_publish.configured():
        return None
    try:
        rows = yt().videos(lesson_id)
    except Exception:
        return None
    rows = [r for r in rows if (r.get("board_lang") or "") in (lang, "")]
    rows.sort(key=lambda r: (r.get("board_lang") or "") != lang)
    return {k: rows[0][k] for k in ("url", "embed", "title")} if rows else None


_YT_WAIT = 6 * 3600          # YouTube's free daily limit (about 6 uploads): the video waits and goes up later by itself


async def _publish_after(jid: str, item: dict, script: dict, lang: str, voice: str = "gemini", trial: bool = False) -> None:
    """When the MP4 is ready (and checked) it is published on the channel, if the channel is linked."""
    while True:
        j = lesson_video.get(jid) or {}
        if j.get("status") in ("done", "failed"):
            break
        await asyncio.sleep(3)
    if j.get("status") != "done":
        return
    if not youtube_publish.configured() or not await run_in_threadpool(yt().connected):
        lesson_video._set(jid, youtube={"status": "off", "message": "قناة يوتيوب مش مربوطة بعد، فالفيديو ما انرفع."})
        return
    lesson_video._set(jid, youtube={"status": "uploading", "message": "عم إرفع الفيديو على قناة يوتيوب…"})
    for wait in range(4):
        try:
            row = await run_in_threadpool(yt().publish, lesson_video.output(jid), item, script, lang, voice, trial)
            break
        except youtube_publish.YouTubeError as exc:
            if "اليومي" not in str(exc) or wait == 3 or not lesson_video.output(jid):
                return lesson_video._set(jid, youtube={"status": "failed", "message": "ما انرفع على يوتيوب: " + str(exc)[:200] + " — الفيديو محفوظ، فيك تعيد المحاولة."})
            lesson_video._set(jid, youtube={"status": "queued", "message": "حدّ يوتيوب اليومي خلص: الفيديو بالدور، بينرفع لحالو بعد كم ساعة."})
            await asyncio.sleep(_YT_WAIT)
        except Exception as exc:
            return lesson_video._set(jid, youtube={"status": "failed", "message": "ما انرفع على يوتيوب: " + str(exc)[:200] + " — الفيديو محفوظ، فيك تعيد المحاولة."})
    try:
        priv = row.get("privacy") or ""
        note = " (يوتيوب قفلو «خاص» لحين موافقة Google على التطبيق)" if priv == "private" else ""
        lesson_video._set(jid, youtube={"status": "done", "url": "https://www.youtube.com/watch?v=" + row["youtube_id"],
                                        "playlists": json.loads(row.get("playlists") or "[]"), "privacy": priv,
                                        "message": ("✅ التجربة انرفعت على القناة (عنوانها «تجربة»، برّا القوائم)" if trial else "✅ انرفع على القناة وانحط بالقوائم") + note})
    except Exception as exc:
        lesson_video._set(jid, youtube={"status": "failed", "message": "ما انرفع على يوتيوب: " + str(exc)[:200] + " — الفيديو محفوظ، فيك تعيد المحاولة."})


# «▶ عرض الدرس كفيديو» on the main board: the phone records the explanation it just played (its pictures and the paid voice it
# already paid for) and sends the file here, only to put it on the channel. Nothing is generated or charged here.
_BOARD_VIDEOS: dict = {}
_BOARD_DIR = Path(os.getenv("NABIL_BOARD_VIDEO_DIR", "/tmp/nabil-board-videos"))


@app.post("/api/board-video")
async def board_video_upload(request: Request):
    if not openrouter_student_keys.row_by_session(request.headers.get("x-nabil-code-session", "")):
        raise HTTPException(status_code=403, detail="الفيديو بيطلع بس مع كود تفعيل.")
    ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    if ctype not in ("video/mp4", "video/webm"):
        raise HTTPException(status_code=415, detail="نوع الفيديو مش مقبول.")
    body = await request.body()
    if len(body) < 20000:
        raise HTTPException(status_code=400, detail="الفيديو فاضي.")
    if len(body) > 120 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="الفيديو كبير كتير.")
    title = urllib.parse.unquote(request.headers.get("x-video-title", ""))[:120].strip() or "شرح على اللوح"
    h = hashlib.sha256(body).hexdigest()[:20]
    key = "board|" + h
    _BOARD_DIR.mkdir(parents=True, exist_ok=True)
    path = _BOARD_DIR / (h + (".mp4" if ctype == "video/mp4" else ".webm"))
    if not path.exists():
        path.write_bytes(body)
    j = _BOARD_VIDEOS.get(h)
    if j and j.get("status") in ("uploading", "done"):
        return {"ok": True, "job": h, **({"youtube": j["youtube"], "privacy": j.get("privacy", "")} if j.get("youtube") else {})}
    if not youtube_publish.configured() or not await run_in_threadpool(yt().connected):
        raise HTTPException(status_code=503, detail="قناة يوتيوب مش مربوطة.")
    _BOARD_VIDEOS[h] = {"status": "uploading"}

    async def job():
        try:
            row = await run_in_threadpool(yt().publish_board, path, key, title, ctype)
            _BOARD_VIDEOS[h] = {"status": "done", "youtube": "https://www.youtube.com/watch?v=" + row["youtube_id"], "privacy": row.get("privacy") or ""}
        except Exception as exc:
            _BOARD_VIDEOS[h] = {"status": "failed", "message": str(exc)[:200]}
    asyncio.get_running_loop().create_task(job())
    return {"ok": True, "job": h}


@app.get("/api/board-video/{h}")
async def board_video_status(h: str):
    j = _BOARD_VIDEOS.get(h)
    if not j:
        raise HTTPException(status_code=404, detail="ما في فيديو بهالرقم.")
    return {"ok": True, **j}


@app.post("/api/lesson-video/{jid}/publish")
async def lesson_video_republish(jid: str):
    j = lesson_video.get(jid)
    if not j or j.get("status") != "done":
        raise HTTPException(status_code=404, detail="الفيديو مش جاهز.")
    script = await run_in_threadpool(teacher().cached, j["lesson_id"], j["lang"])
    item = library.lesson(j["lesson_id"])
    if not script or not item:
        raise HTTPException(status_code=404, detail="الدرس مش موجود.")
    asyncio.get_running_loop().create_task(_publish_after(jid, item, script, j["lang"]))
    return {"ok": True}


class ClassReq(_BM):
    pin: str = ""
    on: bool = True
    minutes: int = 60


@app.post("/api/class-mode")
async def class_mode(payload: ClassReq, request: Request):
    import time as _t
    student_key = _code_key(request)
    if not student_key:
        raise HTTPException(status_code=401, detail="فعّل كود اشتراكك أولاً.")
    def _pin(x: str) -> str:
        return re.sub(r"\s+", "", (x or "").translate(str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")))
    if not CLASS_PIN or not hmac.compare_digest(_pin(payload.pin), _pin(CLASS_PIN)):
        raise HTTPException(status_code=403, detail="الرمز غلط.")
    session = request.headers.get("x-nabil-code-session", "")
    if not session:
        raise HTTPException(status_code=401, detail="جلسة كود الطالب غير موجودة.")
    session_hash = hashlib.sha256(session.encode()).hexdigest()
    if payload.on and (not class_on() or not hmac.compare_digest(session_hash, _CLASS.get("session_hash", ""))):
        _CLASS["used"] = 0
        _CLASS["token"] = uuid.uuid4().hex
        _CLASS["session_hash"] = session_hash
    if not payload.on:
        if not hmac.compare_digest(session_hash, _CLASS.get("session_hash", "")):
            raise HTTPException(status_code=403, detail="هذه الحصة مفعّلة بكود طالب آخر.")
        _CLASS["token"] = ""
        _CLASS["session_hash"] = ""
    _CLASS["until"] = _t.time() + max(5, min(120, payload.minutes)) * 60 if payload.on else 0.0
    st = await class_status(request)
    if payload.on:
        st["ct"] = _CLASS["token"]
    return st


@app.post("/api/class-mode/try")
async def class_try(payload: ClassReq, request: Request):
    student_key = _code_key(request)
    if not student_key:
        raise HTTPException(status_code=401, detail="فعّل كود الطالب أولاً.")
    await class_mode(ClassReq(pin=payload.pin, on=True, minutes=max(5, int((_CLASS["until"] - __import__("time").time()) // 60) or 60)), request)
    request.state.code_key_used = True
    return await _gemini_voice("أهلا وسهلا يا شباب، أنا الأستاذ نبيل، ويلّا نبلّش الحصة.", paid=True, or_key=student_key, class_session=True)


@app.get("/api/class-mode")
async def class_status(request: Request):
    import time as _t
    left = max(0, int(_CLASS["until"] - _t.time())) if class_on() else 0
    student_key = _code_key(request)
    session = request.headers.get("x-nabil-code-session", "")
    session_hash = hashlib.sha256(session.encode()).hexdigest() if session else ""
    owned = bool(session_hash and hmac.compare_digest(session_hash, _CLASS.get("session_hash", "") or "-"))
    return {"ok": True, "configured": bool(student_key), "on": bool(left > 0 and owned),
            "minutes_left": (left + 59) // 60 if owned else 0,
            "answers_used": _CLASS["used"] if owned else 0, "answers_max": CLASS_MAX_ANSWERS}


@app.get("/class")
async def class_page():
    return FileResponse(ROOT / "static" / "class.html")


@app.get("/privacy")
async def privacy_page():
    return FileResponse(ROOT / "static" / "privacy.html")


@app.get("/voice-lessons")
async def voice_lessons_page():
    return FileResponse(ROOT / "static" / "voice-lessons.html")


def _script_or_404(payload) -> dict:
    s = teacher().cached(payload.lesson_id, payload.board_lang)
    if not s or payload.section >= len(s["sections"]):
        raise HTTPException(status_code=404, detail="ابدأ الدرس أولاً.")
    return s


@app.post("/api/teach/reexplain")
async def teach_reexplain(payload: TeachStep, request: Request = None):
    student = await _student(request)
    s = _script_or_404(payload)
    return {"ok": True, **await _metered(student, payload.request_id, lambda: teacher().reexplain(s, payload.section, payload.step, payload.note))}


@app.post("/api/teach/check")
async def teach_check(payload: TeachStep, request: Request = None):
    student = await _student(request)
    s = _script_or_404(payload)
    chk = s["sections"][payload.section].get("check")
    if not chk:
        raise HTTPException(status_code=404, detail="ما في سؤال تحقّق هون.")
    if teach.local_match(payload.answer, chk["answers"]):          # free: no AI call, no quota
        return {"ok": True, "correct": True, "judged": "local", "feedback": "", "explain": chk.get("explain", "")}
    out = await _metered(student, payload.request_id, lambda: teacher().judge(chk, payload.answer))
    return {"ok": True, "judged": "ai", **out, "explain": chk.get("explain", "") if not out["correct"] else ""}


@app.post("/api/figure")
async def figure(payload: FigureRequest, request: Request = None):
    await _student(request)
    out = await run_in_threadpool(figures.render, payload.spec)
    return out


@app.get("/api/images/status")
async def images_status(request: Request = None):
    s = await _student(request)
    return await run_in_threadpool(image_quota().status, s["student_id"])


@app.post("/api/images/illustrate")
async def images_illustrate(request: Request = None):
    s = await _student(request)
    return await images.illustrate(image_quota(), s["student_id"], "", provider=None)   # locked: no provider is wired until approved


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
