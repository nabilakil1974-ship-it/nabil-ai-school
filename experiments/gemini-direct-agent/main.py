"""Standalone NABIL voice conversation: browser speech recognition -> Gemini streaming -> browser speech."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from pathlib import Path
from typing import AsyncIterator, List

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from google import genai
from google.genai import types

ROOT = Path(__file__).resolve().parent
MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
logger = logging.getLogger("nabil.gemini")

app = FastAPI(title="NABIL Gemini Direct Voice")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

from voice_clone import router as local_voice_router
app.include_router(local_voice_router)

import nabil_tools
import ai_course
import accounts
import auth_routes
from starlette.concurrency import run_in_threadpool

app.include_router(auth_routes.router)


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
- لا تذكر اسم محرك الذكاء الاصطناعي أو تفاصيل تقنية داخلية.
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
from fastapi.responses import Response as _Resp

SAMPLE_AR = ("يا أبطال، اليوم رح نتعرّف على المجموعات الوظيفية، يعني Functional Groups. تخيّلوا عندنا مركّبين إلهن نفس الصيغة "
             "الجزيئية C2H6O: الإيثانول، سائل بيغلي على حوالي ثمانية وسبعين درجة، وثنائي ميثيل الإيثر، غاز. نفس الذرّات بالظبط، "
             "بس الترتيب مختلف. القاعدة الذهبية: دوّروا أوّل شي على الرابطة C=O. إذا كربونها مرتبط بهيدروجين، فهو Aldehyde، "
             "وإذا مرتبط بذرّتين كربون، فهو Ketone. وبالرياضيات: إذا f(x) = 2x + 3، فـ f(4) = 11. يلّا، بالتوفيق!")


@app.get("/api/tts")
async def tts_route(t: str, v: str = "rami", request: Request = None):
    await _student(request)
    try:
        audio = await tts.synth(t, v)
    except Exception as exc:
        logger.error("TTS failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="voice unavailable")
    return _Resp(content=audio, media_type="audio/mpeg", headers={"Cache-Control": "private, max-age=86400"})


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
    return {"ok": True, "service": "nabil-gemini-direct-agent", "configured": bool(API_KEY), "model": MODEL}


def _usage_of(chunk) -> tuple:
    meta = getattr(chunk, "usage_metadata", None)
    if not meta:
        return None
    prompt = (getattr(meta, "prompt_token_count", 0) or 0) + (getattr(meta, "tool_use_prompt_token_count", 0) or 0)
    output = (getattr(meta, "candidates_token_count", 0) or 0) + (getattr(meta, "thoughts_token_count", 0) or 0)
    return prompt, output


def _reserve_usd(message: str, history: list) -> float:
    # Worst case for one question: every tool round re-sends the conversation plus tool results, at the longest answer.
    base_in = (len(SYSTEM_INSTRUCTIONS) + len(message) + sum(len(t.text) for t in history)) // 3 + 500
    return accounts.cost_usd(MODEL, MAX_TOOL_ROUNDS * (base_in + 3000), MAX_TOOL_ROUNDS * 1400)


@app.post("/api/chat/stream")
async def chat_stream(payload: MessageRequest, request: Request = None):
    if not API_KEY:
        raise HTTPException(status_code=503, detail="GEMINI_API_KEY غير مضبوط على الخدمة.")
    request_id = payload.request_id or uuid.uuid4().hex
    quota = None
    if REQUIRE_LOGIN:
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

    client = genai.Client(api_key=API_KEY)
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
                    " إذا كان الطالب في حصة، فأنهِ جوابك بجملة قصيرة مثل «يلا نكمّل الدرس».]")
    message += ai_course.context_for(payload.message)
    if payload.lesson_context.strip():
        message += "\n\n[الطالب في حصة على لوح الأستاذ نبيل، وسؤاله عن هذه الخطوة؛ أجب عنها ثم شجّعه على متابعة الحصة: " + payload.lesson_context.strip() + "]"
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
                yield ndjson({"type": "error", "message": "وصل رد فارغ من Gemini. أعد السؤال."})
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
                yield ndjson({"type": "error", "message": "تعذّر إكمال الرد الآن. حاول مجدداً بعد قليل."})
        finally:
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
        if not deepseek.enabled():
            raise
        logger.error("Gemini JSON failed (%s); trying the DeepSeek backup", type(exc).__name__)
        return await deepseek.complete(backup_budget(), system + "\nAnswer with JSON only.", [{"role": "user", "content": prompt}],
                                       max_tokens=8000, json_mode=True)


async def _gemini_json_only(system: str, prompt: str):
    client = genai.Client(api_key=API_KEY)
    resp = await client.aio.models.generate_content(model=MODEL, contents=prompt, config=types.GenerateContentConfig(
        system_instruction=system, temperature=0.35, max_output_tokens=16000, response_mime_type="application/json"))
    meta = getattr(resp, "usage_metadata", None)
    tin = (getattr(meta, "prompt_token_count", 0) or 0) if meta else 0
    tout = ((getattr(meta, "candidates_token_count", 0) or 0) + (getattr(meta, "thoughts_token_count", 0) or 0)) if meta else 0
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


async def _student(request: Request):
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
    if not API_KEY:
        raise HTTPException(status_code=503, detail="GEMINI_API_KEY غير مضبوط على الخدمة.")
    rid = request_id or uuid.uuid4().hex
    if REQUIRE_LOGIN:
        try:
            await run_in_threadpool(auth_routes.store().reserve, student, rid, MODEL, accounts.cost_usd(MODEL, 8000, 3000))
        except accounts.QuotaError as exc:
            raise HTTPException(status_code=exc.code, detail={"kind": exc.kind, "message": exc.message})
    try:
        result, tin, tout = await call()
    except Exception as exc:
        if REQUIRE_LOGIN:
            await run_in_threadpool(auth_routes.store().settle, rid, 0, 0, 0, True, type(exc).__name__)
        raise HTTPException(status_code=503, detail={"kind": "ai", "message": "تعذّر الرد الآن. جرّب بعد قليل."})
    if REQUIRE_LOGIN:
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
    if not API_KEY:
        raise HTTPException(status_code=503, detail="GEMINI_API_KEY غير مضبوط على الخدمة.")
    # preparing a new lesson uses one of the student's questions; every later student gets it free
    rid = payload.request_id or uuid.uuid4().hex
    if REQUIRE_LOGIN:
        try:
            await run_in_threadpool(auth_routes.store().reserve, student, rid, MODEL, accounts.cost_usd(MODEL, 30000, 16000))
        except accounts.QuotaError as exc:
            raise HTTPException(status_code=exc.code, detail={"kind": exc.kind, "message": exc.message})
    try:
        script = await t.script(payload.lesson_id, payload.board_lang)
    except (teach.ScriptError, accounts.QuotaError) as exc:
        if REQUIRE_LOGIN:
            await run_in_threadpool(auth_routes.store().settle, rid, 0, 0, 0, True, "script")
        raise HTTPException(status_code=503, detail={"kind": "script", "message": "ما قدرت حضّر هالدرس هلّق. جرّب بعد شوي.", "why": str(getattr(exc, "message", exc))[:200]})
    if REQUIRE_LOGIN:
        await run_in_threadpool(auth_routes.store().settle, rid, 0, 0, 0, False, "lesson script (platform cost)")
    return {"ok": True, "cached": script.get("cached", False), "script": script}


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
