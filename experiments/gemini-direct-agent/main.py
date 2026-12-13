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


@app.get("/api/voice/mode")
async def voice_mode():
    # NABIL_AR_VOICE=silma only on a host that runs the self-hosted Nabil voice; otherwise the phone's Arabic voice.
    return {"arabic": "silma" if os.getenv("NABIL_AR_VOICE", "browser").strip().lower() == "silma" else "browser",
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
        student = await run_in_threadpool(auth_routes.current_student, request)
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
        message += "\n\n[ما على شاشة الطالب الآن في منصة نبيل (اللوح والصفحة): " + screen + "]"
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


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
