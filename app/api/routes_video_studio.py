"""NABIL Video Studio: lesson-first, continuous teaching plans.

This API creates a connected lesson timeline for a renderer. Duration is
content-driven: there is no fixed total lesson-length cap. Rendering is separate.
"""
from __future__ import annotations

import math
import os
import re
import urllib.error
import urllib.request
import json as _json
import base64
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

router = APIRouter(prefix="/video-studio", tags=["video-studio"])

# Use the existing NABIL robot artwork already referenced by the lesson UI.
# This is a repository asset, not a generated or human substitute.
NABIL_TEACHER_IDENTITY = {
    "mode": "avatar",
    "identity_key": "nabil-official-teacher",
    "asset_id": "/static/nabil-lesson-avatar.png",
    "asset_selection_required": False,
    "locked_across_all_scenes": True,
    "lip_sync_required": True,
    "no_face_or_wardrobe_drift": True,
}


class Beat(BaseModel):
    id: str = Field(default="", max_length=80)
    concept: str = Field(min_length=1, max_length=180)
    explanation: str = Field(min_length=8, max_length=5000)
    board_action: str = Field(default="", max_length=1200)
    example: str = Field(default="", max_length=2000)
    bridge_from_previous: str = Field(default="", max_length=1000)
    student_prompt: str = Field(default="", max_length=1000)
    estimated_seconds: int | None = Field(default=None, ge=8)


class LessonRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    language: str = Field(default="ar-LB", max_length=20)
    format: str = Field(default="16:9", pattern=r"^16:9$")
    opening: str = Field(default="", max_length=2000)
    closing: str = Field(default="", max_length=2000)
    beats: list[Beat] = Field(min_length=2, max_length=40)


def _estimate_seconds(beat: Beat) -> int:
    spoken = " ".join(filter(None, [
        beat.explanation, beat.bridge_from_previous, beat.student_prompt
    ]))
    words = len(re.findall(r"\S+", spoken))
    narration_seconds = words / (130 / 60)
    board_seconds = 8 if beat.board_action else 3
    example_seconds = 12 if beat.example else 0
    return max(8, math.ceil(narration_seconds + board_seconds + example_seconds))


def _build(payload: LessonRequest) -> dict[str, Any]:
    scenes = []
    for i, beat in enumerate(payload.beats):
        bridge = beat.bridge_from_previous.strip()
        if i and not bridge:
            bridge = (
                f"Continue the same spoken explanation and connect the previous "
                f"idea naturally to {beat.concept}; do not restart the lesson."
            )
        duration_seconds = beat.estimated_seconds or _estimate_seconds(beat)
        scenes.append({
            "id": beat.id.strip() or f"beat-{i + 1}",
            "sequence": i + 1,
            "duration_seconds": duration_seconds,
            "purpose": "continuous-teaching-beat",
            "concept": beat.concept,
            "narration": beat.explanation,
            "teacher_identity": dict(NABIL_TEACHER_IDENTITY),
            "classroom_identity": "same-classroom-throughout",
            "transition": (
                "Teacher introduces the lesson naturally in the classroom."
                if i == 0 else bridge
            ),
            "board": {
                "action": beat.board_action or
                    f"Teacher writes and explains {beat.concept} step by step.",
                "preserve_previous_work": True,
                "example": beat.example,
                "write_in_sync_with_narration": True,
                "scientific_text_must_be_exact": True,
            },
            "student_prompt": beat.student_prompt,
            "avoid": [
                "unrelated title card",
                "hard reset to a new slide",
                "new teacher or classroom",
                "avatar identity drift or unapproved face variation",
                "erasing useful board work without a teaching reason",
            ],
        })
    return {
        "title": payload.title,
        "language": payload.language,
        "format": payload.format,
        "direction": "rtl" if payload.language.lower().startswith("ar") else "auto",
        "intent": "one connected classroom lesson, not a slide presentation",
        "duration_policy": "content-driven-no-fixed-lesson-length",
        "estimated_duration_seconds": sum(scene["duration_seconds"] for scene in scenes),
        "teacher_identity_policy": "platform-wide-fixed-nabil-avatar",
        "teacher_identity": dict(NABIL_TEACHER_IDENTITY),
        "opening": payload.opening or f"نبدأ درسنا: {payload.title}.",
        "closing": payload.closing or
            "نربط الأفكار ونراجع كيف تكمل كل فكرة الفكرة التي سبقتها.",
        "scenes": scenes,
        "continuity_rules": [
            "Narration is one continuous lesson and must not restart at scene boundaries.",
            "Every concept is verbally connected to the previous concept.",
            "Every video requested by any teacher on the platform must use the same locked official NABIL teacher avatar; no per-video teacher substitution.",
            "Keep the same official avatar face, apparent age, wardrobe, classroom, lighting and camera language in every platform video.",
            "Synchronize visible mouth movement to narration when supported; report lip-sync as unverified until reviewed.",
            "Maintain persistent whiteboard state; add, connect, underline or erase with purpose.",
            "Time marker writing to narration; scientific formulas and diagrams must be exact.",
            "Prefer motivated camera movement, teacher gestures and demonstrations over slide transitions.",
            "Examples and questions are taught in context, never as detached presentation cards.",
            "Conclude by synthesizing the whole lesson into one connected mental model.",
            "Never truncate a lesson to meet a preset duration; render until every required teaching beat and the final synthesis are complete.",
        ],
        "forbidden_patterns": [
            "PowerPoint-like sequence of title cards",
            "bullet-only narration",
            "repeated scene introductions",
            "unmotivated scene resets",
        ],
    }


@router.post("/lesson-plan")
def create_lesson_plan(payload: LessonRequest):
    """Return a renderer-ready connected lesson plan; this endpoint does not render MP4."""
    plan = _build(payload)
    if len(plan["scenes"]) < 2 or any(not s["narration"] for s in plan["scenes"]):
        raise HTTPException(422, "LESSON_PLAN_INCOMPLETE")
    return {"ok": True, "render_status": "PLAN_ONLY", "plan": plan}


@router.get("/health")
def video_studio_health():
    import shutil as _shutil
    from app.services.nabil_video_engine import AVATAR as _AVATAR
    renderer_ready = bool(_shutil.which("ffmpeg") and _shutil.which("ffprobe") and _AVATAR.is_file())
    return {
        "ok": renderer_ready,
        "planner": "continuous-lesson-v1",
        "teacher_default": "locked-avatar",
        "renderer": "nabil-chromium-ffmpeg" if renderer_ready else "dependencies-not-ready",
        "mp4_rendering": renderer_ready,
        "render_mode": "standalone-local-engine",
        "audio_source": "automatic-gemini-tts",
        "tts_model": os.getenv("NABIL_TTS_MODEL", "gemini-3.8-flash-tts"),
        "tts_ready": bool(os.getenv("GEMINI_API_KEY")),
        "lip_sync": "not-implemented",
        "duration_policy": "content-driven-no-fixed-lesson-length",
    }


# First-party NABIL Video Studio rendering API.
from pathlib import Path as _Path
from fastapi import File as _File, Form as _Form, UploadFile as _UploadFile
from fastapi.responses import FileResponse as _FileResponse
from app.services.nabil_video_engine import create_render_job, get_job, get_output_path

@router.get("/studio")
def nabil_video_studio_page():
    return _FileResponse(_Path("app/static/nabil-video-studio.html"))

def _generate_narration_wav(plan: dict[str, Any]) -> bytes:
    """Generate one continuous teacher narration directly from the lesson plan."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY_MISSING: configure the existing Gemini API key to enable automatic narration.")
    scenes = plan.get("scenes") or []
    if len(scenes) < 2:
        raise ValueError("LESSON_NEEDS_AT_LEAST_TWO_TEACHING_BEATS")
    scenes[0]["narration"] = " ".join(x for x in (plan.get("opening", ""), scenes[0].get("narration", "")) if x).strip()
    scenes[-1]["narration"] = " ".join(x for x in (scenes[-1].get("narration", ""), plan.get("closing", "")) if x).strip()
    is_arabic = str(plan.get("language", "")).lower().startswith("ar")
    spoken_scenes = []
    for scene in scenes:
        board_action = (scene.get("board") or {}).get("action", "")
        example = (scene.get("board") or {}).get("example", "")
        spoken_parts = [
            scene.get("narration", ""),
            (("وعلى اللوح: " if is_arabic else "On the board: ") + board_action) if board_action else "",
            (("مثال: " if is_arabic else "For example: ") + example) if example else "",
            scene.get("student_prompt", ""),
        ]
        spoken = " ".join(x for x in spoken_parts if x).strip()
        if spoken:
            spoken_scenes.append(spoken)
    transcript = "\\n\\n".join(spoken_scenes)
    if not transcript:
        raise ValueError("LESSON_HAS_NO_NARRATION")
    content = [{
        "type": "text",
        "text": transcript,
        "annotations": [{
            "type": "speech_metadata",
            "style": "A warm, clear, natural classroom teacher. Explain patiently and expressively, with a Lebanese Arabic accent when the text is Arabic. Speak at a measured teaching pace and pronounce scientific terms and formulas clearly."
        }]
    }]
    model = os.getenv("NABIL_TTS_MODEL", "gemini-3.8-flash-tts").strip()
    voice = os.getenv("NABIL_TTS_VOICE", "Sulafat").strip()
    body = {
        "model": model,
        "input": [{"type": "user_input", "content": content}],
        "response_format": {"type": "audio"},
        "generation_config": {"speech_config": [{"voice": voice}]},
    }
    request = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/interactions",
        data=_json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=240) as response:
            result = _json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read(1200).decode("utf-8", "replace")
        raise RuntimeError(f"GEMINI_TTS_HTTP_{exc.code}: {detail}") from exc
    audio_data = None
    for step in result.get("steps", []):
        if step.get("type") == "model_output":
            for part in step.get("content", []):
                if part.get("type") == "audio" and part.get("data"):
                    audio_data = part["data"]
    if not audio_data:
        raise RuntimeError("GEMINI_TTS_RETURNED_NO_AUDIO")
    wav = base64.b64decode(audio_data)
    if not wav.startswith(b"RIFF") or b"WAVE" not in wav[:16]:
        raise RuntimeError("GEMINI_TTS_AUDIO_NOT_WAV")
    return wav


@router.post("/render")
async def render_nabil_lesson_video(lesson: str = _Form(...), audio: _UploadFile | None = _File(None)):
    try:
        payload = LessonRequest.model_validate(_json.loads(lesson))
        plan = _build(payload)
        if audio is not None:
            audio_bytes = await audio.read()
            audio_name = audio.filename or "narration.wav"
            audio_source = "uploaded"
        else:
            audio_bytes = _generate_narration_wav(plan)
            audio_name = "nabil-ai-generated.wav"
            audio_source = "gemini-tts"
        job_id = create_render_job(plan, audio_bytes, audio_name)
        return {"ok": True, "job_id": job_id, "status": "queued", "audio_source": audio_source}
    except Exception as exc:
        raise HTTPException(422, str(exc)) from exc

@router.get("/jobs/{job_id}")
def nabil_video_job_status(job_id: str):
    result = get_job(job_id)
    if result is None: raise HTTPException(404, "VIDEO_JOB_NOT_FOUND")
    return result

@router.get("/jobs/{job_id}/download")
def download_nabil_video(job_id: str):
    path = get_output_path(job_id)
    if path is None: raise HTTPException(404, "VIDEO_NOT_READY")
    return _FileResponse(path, media_type="video/mp4", filename="nabil-lesson.mp4")
