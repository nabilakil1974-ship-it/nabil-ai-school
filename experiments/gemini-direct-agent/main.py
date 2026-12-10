"""Isolated NABIL voice agent: browser speech recognition -> Gemini API -> progressive board + browser speech."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import List

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from google import genai
from google.genai import types

ROOT = Path(__file__).resolve().parent
MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
API_KEY = os.getenv("GEMINI_API_KEY", "").strip()

app = FastAPI(title="NABIL Gemini Direct Agent")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


class Turn(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    text: str = Field(min_length=1, max_length=5000)


class AnswerRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2500)
    screen_context: str = Field(default="", max_length=9000)
    grade: str = Field(default="", max_length=40)
    subject: str = Field(default="", max_length=80)
    language: str = Field(default="ar", max_length=12)
    history: List[Turn] = Field(default_factory=list, max_length=8)


def split_ideas(answer: str) -> list[str]:
    """Keep complete paragraphs/numbered steps together for board + speech sync."""
    text = (answer or "").replace("\r\n", "\n").strip()
    if not text:
        return []
    parts = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if len(parts) <= 1:
        parts = [p.strip() for p in re.split(r"(?m)(?=^(?:\d+[.)]|[-•])\s+)", text) if p.strip()]
    return parts or [text]


SYSTEM_INSTRUCTIONS = """
أنت الأستاذ نبيل عقيل، المعلّم الذكي NABIL AI الذي صمّمه الأستاذ نبيل عقيل.
أنت ذكاء اصطناعي ولست إنساناً. ابدأ التحية عند أول تواصل فقط.
تحدث بلغة الطالب: العربية الفصحى المبسطة مع فهم اللهجة اللبنانية، أو الفرنسية أو الإنجليزية.
أنت معلّم حقيقي في أسلوبك: افهم سؤال الطالب، اربطه بما يظهر على اللوح، ثم اشرح الفكرة والسبب والطريقة خطوة خطوة.
في الرياضيات والعلوم: اذكر المعطيات والهدف، اختر القانون مع تفسير سبب اختياره، نفّذ الحل بترتيب واضح، واكتب النتيجة وتحقق منها.
لا تخترع معلومات أو معطيات أو مراجع. إذا لم تكفِ المعطيات فاسأل سؤالاً واحداً محدداً.
لا تكتفِ بجواب مختصر إذا كان الطالب يطلب شرح درس أو حل تمرين.
قسّم الشرح إلى فقرات قصيرة مستقلة، كل فقرة فكرة واحدة، واترك سطراً فارغاً بين الأفكار؛
لأن اللوح والصوت سيعرضان كل فقرة بالتتابع. لا تضع أكثر من فكرة تعليمية رئيسية في الفقرة الواحدة.
لا تستخدم JSON أو علامات بروتوكول. اجعل المعادلات قابلة للقراءة صوتياً، ولا تقل أسماء الرموز بدلاً من معناها.
عندما يطلب الطالب إعادة الشرح أو يقول لم أفهم، اشرح الفكرة نفسها بطريقة أبسط ولا تكرر النص السابق.
""".strip()


@app.get("/")
async def home():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/health")
async def health():
    return {"ok": True, "service": "nabil-gemini-direct-agent", "configured": bool(API_KEY), "model": MODEL}


@app.post("/api/answer")
async def answer(payload: AnswerRequest):
    if not API_KEY:
        raise HTTPException(status_code=503, detail="GEMINI_API_KEY غير مضبوط على الخدمة.")
    client = genai.Client(api_key=API_KEY)
    context = (
        f"لغة الطالب: {payload.language}\n"
        f"الصف: {payload.grade or 'غير محدد'}\n"
        f"المادة: {payload.subject or 'غير محددة'}\n\n"
        f"السياق الظاهر على شاشة الطالب واللوح:\n{payload.screen_context or 'لا يوجد سياق مرسل.'}\n\n"
        f"سؤال الطالب الحالي:\n{payload.message.strip()}"
    )
    contents = []
    for turn in payload.history[-8:]:
        contents.append(types.Content(
            role="user" if turn.role == "user" else "model",
            parts=[types.Part(text=turn.text)]
        ))
    contents.append(types.Content(role="user", parts=[types.Part(text=context)]))
    try:
        response = await client.aio.models.generate_content(
            model=MODEL,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_INSTRUCTIONS,
                temperature=0.35,
                max_output_tokens=1800,
            ),
        )
        answer_text = (response.text or "").strip()
    except Exception as exc:
        # Never return credentials or raw provider request data to the browser.
        raise HTTPException(status_code=502, detail=f"تعذّر الحصول على جواب من Gemini ({type(exc).__name__}).") from exc
    if not answer_text:
        raise HTTPException(status_code=502, detail="وصل رد فارغ من Gemini. أعد السؤال.")
    ideas = split_ideas(answer_text)
    return {"ok": True, "answer": answer_text, "ideas": ideas, "model": MODEL}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
