"""Standalone NABIL voice conversation: browser speech recognition -> Gemini streaming -> browser speech."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import AsyncIterator, List

from fastapi import FastAPI, HTTPException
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


class Turn(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    text: str = Field(min_length=1, max_length=5000)


class MessageRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2500)
    language: str = Field(default="ar", max_length=12)
    history: List[Turn] = Field(default_factory=list, max_length=8)


SYSTEM_INSTRUCTIONS = """
أنت الأستاذ نبيل، معلّم ذكي يتحدث مباشرة مع الطالب في محادثة طبيعية.
أجب بلغة الطالب: العربية المفهومة مع فهم اللهجة اللبنانية، أو الفرنسية، أو الإنجليزية.
كن واضحاً وودوداً، واشرح السبب والخطوات عند الحاجة، ولا تعطِ جواباً مقتضباً إذا طُلب شرح.
لا تخترع معلومات. إذا كان السؤال غير واضح، اسأل سؤالاً واحداً محدداً.
اكتب بأسلوب محادثة طبيعي، بجمل مكتملة وقصيرة نسبياً، من دون عناوين أو تنسيق JSON.
""".strip()


def ndjson(event: dict) -> str:
    return json.dumps(event, ensure_ascii=False) + "\n"


@app.get("/")
async def home():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/health")
async def health():
    return {"ok": True, "service": "nabil-gemini-direct-agent", "configured": bool(API_KEY), "model": MODEL}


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
            yield ndjson({"type": "error", "message": f"تعذّر الاتصال بـ Gemini ({type(exc).__name__})."})

    return StreamingResponse(
        generate(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
