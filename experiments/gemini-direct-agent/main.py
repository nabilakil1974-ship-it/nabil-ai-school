"""Standalone NABIL voice conversation: browser speech recognition -> Gemini streaming -> browser speech."""
from __future__ import annotations

import asyncio
import hmac
import io
import json
import logging
import os
from pathlib import Path
from typing import AsyncIterator, List

from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from google import genai
from google.genai import types

ROOT = Path(__file__).resolve().parent
MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
logger = logging.getLogger("nabil.gemini")
from voice_clone import VoiceAudioError, VoiceConfigurationError, create_replicated_voice, status as voice_status, synthesize_arabic

app = FastAPI(title="NABIL Gemini Direct Voice")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


class Turn(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    text: str = Field(min_length=1, max_length=5000)


class MessageRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2500)
    language: str = Field(default="ar", max_length=12)
    history: List[Turn] = Field(default_factory=list, max_length=8)


class SpeechRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2400)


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
- في هذه النسخة لا تفترض أن لديك وصولاً إلى كتب المنصة أو دروسها أو ملفاتها؛ اعتمد فقط على ما يصل إليك في المحادثة.
- اجعل الردود الصوتية طبيعية ومقسمة إلى جمل واضحة، ولا تقرأ تعليمات التنسيق أو رموز LaTeX حرفياً.
""".strip()


def ndjson(event: dict) -> str:
    return json.dumps(event, ensure_ascii=False) + "\n"


@app.get("/")
async def home():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/health")
async def health():
    return {"ok": True, "service": "nabil-gemini-direct-agent", "configured": bool(API_KEY), "model": MODEL}

@app.get("/api/voice/status")
async def arabic_voice_status():
    return voice_status()


@app.post("/api/voice/clone")
async def clone_arabic_voice(
    source_audio: UploadFile = File(...),
    consent_audio: UploadFile = File(...),
    x_voice_setup_token: str = Header(default=""),
):
    expected = os.getenv("VOICE_SETUP_TOKEN", "")
    if not expected or not hmac.compare_digest(x_voice_setup_token, expected):
        raise HTTPException(status_code=403, detail="Voice setup is not authorized.")
    if source_audio.content_type not in ("audio/wav", "audio/x-wav", "application/octet-stream"):
        raise HTTPException(status_code=400, detail="Reference audio must be a WAV file.")
    if consent_audio.content_type not in ("audio/wav", "audio/x-wav", "application/octet-stream"):
        raise HTTPException(status_code=400, detail="Consent audio must be a WAV file.")
    source = await source_audio.read(20 * 1024 * 1024 + 1)
    consent = await consent_audio.read(20 * 1024 * 1024 + 1)
    try:
        voice_id = await asyncio.to_thread(create_replicated_voice, source, consent)
        # Make the new profile available immediately to this running test instance.
        os.environ["NABIL_VOICE_AR_ID"] = voice_id
        return {"ok": True, "voiceName": "NABIL_VOICE_AR", "voiceId": voice_id, "stored": True}
    except VoiceAudioError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except VoiceConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("Arabic voice replication failed (%s): %s", type(exc).__name__, str(exc)[:1200])
        raise HTTPException(status_code=502, detail="Google could not create the replicated voice. Check project access, consent verification, and Cloud credentials.") from exc
    finally:
        source = b""
        consent = b""


@app.post("/api/voice/tts")
async def arabic_voice_tts(payload: SpeechRequest):
    try:
        audio = await asyncio.to_thread(synthesize_arabic, payload.text)
        return StreamingResponse(
            io.BytesIO(audio),
            media_type="audio/wav",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )
    except VoiceConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("Arabic voice synthesis failed (%s): %s", type(exc).__name__, str(exc)[:1200])
        raise HTTPException(status_code=502, detail="Arabic voice synthesis failed.") from exc


@app.post("/api/chat/stream")
async def chat_stream(payload: MessageRequest):
    if not API_KEY:
        raise HTTPException(status_code=503, detail="GEMINI_API_KEY غير مضبوط على الخدمة.")

    client = genai.Client(api_key=API_KEY)
    contents = []
    for turn in payload.history[-8:]:
        contents.append(types.Content(
            role="user" if turn.role == "user" else "model",
            parts=[types.Part(text=turn.text)],
        ))
    contents.append(types.Content(role="user", parts=[types.Part(text=payload.message.strip())]))

    async def generate() -> AsyncIterator[str]:
        try:
            stream = await client.aio.models.generate_content_stream(
                model=MODEL,
                contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_INSTRUCTIONS,
                    temperature=0.45,
                    max_output_tokens=1400,
                ),
            )
            received = False
            async for chunk in stream:
                piece = getattr(chunk, "text", None)
                if piece:
                    received = True
                    yield ndjson({"type": "delta", "text": piece})
            if not received:
                yield ndjson({"type": "error", "message": "وصل رد فارغ من Gemini. أعد السؤال."})
            else:
                yield ndjson({"type": "done"})
        except Exception as exc:
            # Keep the browser message generic; record a redacted provider diagnostic on Render.
            detail = str(exc).replace(API_KEY, "[REDACTED]") if API_KEY else str(exc)
            logger.error("Gemini request failed (%s): %s", type(exc).__name__, detail[:2000])
            yield ndjson({"type": "error", "message": "تعذّر إكمال الرد الآن. حاول مجدداً بعد قليل."})

    return StreamingResponse(
        generate(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
