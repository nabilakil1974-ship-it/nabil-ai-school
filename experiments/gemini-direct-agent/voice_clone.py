"""Private, self-hosted Arabic voice cloning with SILMA TTS.

No external TTS API is used. The reference recording is uploaded once by an
administrator and kept at NABIL_AR_VOICE_REF_PATH. Model weights are loaded
lazily and reused for subsequent Arabic chunks.
"""
from __future__ import annotations

import asyncio
import os
import secrets
import tempfile
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

router = APIRouter()
_REFERENCE_PATH = Path(os.getenv("NABIL_AR_VOICE_REF_PATH", "/tmp/nabil_voice_reference.wav"))
_ADMIN_TOKEN = os.getenv("NABIL_VOICE_ADMIN_TOKEN", "")
_REFERENCE_TEXT = os.getenv("NABIL_AR_VOICE_REF_TEXT", "").strip()
_MAX_REFERENCE_BYTES = 2 * 1024 * 1024
_MAX_TEXT_CHARS = 2500

_tts = None
_tts_lock = asyncio.Lock()
_inference_lock = asyncio.Lock()


class SynthesisRequest(BaseModel):
    text: str = Field(min_length=1, max_length=_MAX_TEXT_CHARS)


def _load_model():
    global _tts
    if _tts is None:
        try:
            from silma_tts.api import SilmaTTS
        except Exception as exc:
            raise RuntimeError(
                "محرك الصوت المحلي غير مثبت. ثبّت حزمة silma-tts ومتطلباتها."
            ) from exc
        _tts = SilmaTTS()
    return _tts


def _save_reference(data: bytes) -> dict:
    if len(data) < 12 or len(data) > _MAX_REFERENCE_BYTES:
        raise ValueError("حجم تسجيل الصوت غير صالح.")
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("يجب إرسال تسجيل WAV صالح.")
    _REFERENCE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp_path = _REFERENCE_PATH.with_suffix(_REFERENCE_PATH.suffix + ".tmp")
    temp_path.write_bytes(data)
    temp_path.replace(_REFERENCE_PATH)
    return {"saved": True, "bytes": len(data)}


def _synthesize(text: str) -> bytes:
    if not _REFERENCE_PATH.is_file():
        raise FileNotFoundError(
            "لم يُرفع تسجيل صوت نبيل بعد إلى خدمة الصوت المحلية."
        )
    model = _load_model()
    fd, output_name = tempfile.mkstemp(prefix="nabil-ar-", suffix=".wav")
    os.close(fd)
    output_path = Path(output_name)
    try:
        model.infer(
            ref_file=str(_REFERENCE_PATH),
            ref_text=_REFERENCE_TEXT or None,
            gen_text=text,
            file_wave=str(output_path),
            seed=42,
            speed=1,
        )
        if not output_path.is_file() or output_path.stat().st_size < 44:
            raise RuntimeError("محرك SILMA لم يُنتج ملفاً صوتياً صالحاً.")
        return output_path.read_bytes()
    finally:
        output_path.unlink(missing_ok=True)


@router.get("/api/voice/status")
async def voice_status():
    return {
        "engine": "silma-tts-local",
        "reference_uploaded": _REFERENCE_PATH.is_file(),
        "model_loaded": _tts is not None,
        "language": "ar",
        "external_tts_api": False,
    }


@router.post("/api/voice/reference")
async def upload_voice_reference(request: Request):
    if not _ADMIN_TOKEN:
        raise HTTPException(
            status_code=503,
            detail="اضبط NABIL_VOICE_ADMIN_TOKEN قبل رفع تسجيل الصوت.",
        )
    supplied = request.headers.get("x-nabil-voice-admin", "")
    if not secrets.compare_digest(supplied, _ADMIN_TOKEN):
        raise HTTPException(status_code=403, detail="غير مخوّل.")
    data = await request.body()
    try:
        result = await run_in_threadpool(_save_reference, data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {**result, "message": "تم حفظ مرجع الصوت محلياً."}


@router.post("/api/voice/synthesize")
async def synthesize_arabic(payload: SynthesisRequest):
    if not payload.text.strip():
        raise HTTPException(status_code=422, detail="النص فارغ.")
    if not _REFERENCE_PATH.is_file():
        raise HTTPException(
            status_code=503,
            detail="تسجيل صوت نبيل غير مهيأ بعد على خدمة الصوت المحلية.",
        )
    try:
        async with _inference_lock:
            audio = await run_in_threadpool(_synthesize, payload.text.strip())
    except FileNotFoundError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        # Keep provider/model diagnostics out of the public response.
        raise HTTPException(
            status_code=503,
            detail="تعذّر توليد الصوت العربي المحلي حالياً.",
        ) from exc
    return Response(
        content=audio,
        media_type="audio/wav",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )
