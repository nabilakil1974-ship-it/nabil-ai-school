"""Google Cloud Gemini voice replication and Arabic speech synthesis for NABIL.

The reference and consent recordings are accepted in-memory only. The module never
writes either recording to disk. Voice creation is explicitly gated by a setup token.
"""
from __future__ import annotations

import base64
import io
import json
import os
import wave
from typing import Any

MODEL = os.getenv("NABIL_ARABIC_TTS_MODEL", "gemini-3.8-flash-tts")
VOICE_ENV = "NABIL_VOICE_AR_ID"
MAX_TTS_CHARS = 2400


class VoiceConfigurationError(RuntimeError):
    pass


class VoiceAudioError(ValueError):
    pass


def _client():
    project = (os.getenv("GOOGLE_CLOUD_PROJECT") or os.getenv("GOOGLE_CLOUD_PROJECT_ID") or "").strip()
    if not project:
        raise VoiceConfigurationError("GOOGLE_CLOUD_PROJECT is not configured.")
    try:
        from google import genai
        from google.oauth2 import service_account
        raw = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
        credentials = None
        if raw:
            info = json.loads(raw)
            credentials = service_account.Credentials.from_service_account_info(
                info,
                scopes=["https://www.googleapis.com/auth/cloud-platform"],
            )
        return genai.Client(
            enterprise=True,
            project=project,
            location="global",
            **({"credentials": credentials} if credentials else {}),
        )
    except VoiceConfigurationError:
        raise
    except Exception as exc:
        raise VoiceConfigurationError(
            "Google Cloud authentication is not configured or is invalid."
        ) from exc


def _validate_wav(data: bytes, label: str, *, min_seconds: float = 0.5) -> float:
    if not data or len(data) > 20 * 1024 * 1024:
        raise VoiceAudioError(f"{label}: file is empty or exceeds 20 MB.")
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            channels = wav.getnchannels()
            rate = wav.getframerate()
            width = wav.getsampwidth()
            frames = wav.getnframes()
            duration = frames / float(rate or 1)
            if channels != 1 or rate != 24000 or width != 2:
                raise VoiceAudioError(
                    f"{label}: WAV must be mono, 24 kHz, 16-bit PCM."
                )
            if duration < min_seconds:
                raise VoiceAudioError(f"{label}: recording is too short.")
            return duration
    except VoiceAudioError:
        raise
    except Exception as exc:
        raise VoiceAudioError(f"{label}: invalid WAV file.") from exc


def create_replicated_voice(source_audio: bytes, consent_audio: bytes) -> str:
    source_seconds = _validate_wav(source_audio, "source_audio", min_seconds=55)
    _validate_wav(consent_audio, "consent_audio", min_seconds=2)
    if source_seconds < 59:
        raise VoiceAudioError("Reference recording should be approximately 60 seconds.")
    client = _client()
    source_b64 = base64.b64encode(source_audio).decode("ascii")
    consent_b64 = base64.b64encode(consent_audio).decode("ascii")
    result = client.voices.create(
        store=True,
        voice={
            "type": "VOICE_TYPE_REPLICATED",
            "display_name": "NABIL_VOICE_AR",
            "language_code": "ar",
            "replicated": {
                "source_audio": {"mime_type": "audio/wav", "data": source_b64},
                "consent_audio": {"mime_type": "audio/wav", "data": consent_b64},
            },
        },
        timeout=90,
    )
    voice_id = str(getattr(result, "id", "") or "").strip()
    if not voice_id.startswith("voice_"):
        raise RuntimeError("Google did not return a stored voice ID.")
    return voice_id


def _resolve_voice_id(client) -> str:
    voice_id = (os.getenv(VOICE_ENV) or "").strip()
    if voice_id.startswith("voice_"):
        return voice_id
    try:
        stored = client.voices.list(type_=["replicated"]).voices or []
        for voice in stored:
            if str(getattr(voice, "display_name", "") or "") == "NABIL_VOICE_AR":
                found = str(getattr(voice, "id", "") or "").strip()
                if found.startswith("voice_"):
                    os.environ[VOICE_ENV] = found
                    return found
    except Exception as exc:
        raise VoiceConfigurationError("Could not list stored Google Cloud voices.") from exc
    raise VoiceConfigurationError("NABIL_VOICE_AR has not been created in this Google Cloud project.")


def synthesize_arabic(text: str) -> bytes:
    clean = str(text or "").strip()
    if not clean:
        raise ValueError("text is required")
    if len(clean) > MAX_TTS_CHARS:
        raise ValueError(f"text exceeds {MAX_TTS_CHARS} characters")
    client = _client()
    voice_id = _resolve_voice_id(client)
    response = client.models.generate_content(
        model=MODEL,
        contents=[{
            "role": "user",
            "parts": [{
                "text": clean,
                "speech_metadata": {
                    "style": (
                        "Warm, clear, natural Lebanese Arabic teacher delivery. "
                        "Speak the complete passage smoothly as connected speech; "
                        "do not sound like a sequence of isolated sentence clips."
                    )
                },
            }],
        }],
        config={
            "response_modalities": ["AUDIO"],
            "speech_config": {"voice_config": {"voice": voice_id}},
        },
    )
    for candidate in getattr(response, "candidates", []) or []:
        for part in getattr(getattr(candidate, "content", None), "parts", []) or []:
            inline = getattr(part, "inline_data", None)
            data = getattr(inline, "data", None) if inline else None
            if data:
                audio = bytes(data)
                if audio[:4] == b"RIFF" and audio[8:12] == b"WAVE":
                    return audio
                # Gemini's documented default is WAV; reject unexpected raw PCM rather
                # than mislabeling it and producing a corrupt browser audio stream.
                raise RuntimeError("Gemini TTS returned audio that was not a WAV file.")
    raise RuntimeError("Gemini TTS returned no audio data.")


def status() -> dict[str, Any]:
    return {
        "configured": bool((os.getenv(VOICE_ENV) or "").strip().startswith("voice_")),
        "projectConfigured": bool(
            (os.getenv("GOOGLE_CLOUD_PROJECT") or os.getenv("GOOGLE_CLOUD_PROJECT_ID") or "").strip()
        ),
        "credentialsConfigured": bool(
            os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
            or os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
        ),
        "model": MODEL,
        "voiceName": "NABIL_VOICE_AR",
    }
