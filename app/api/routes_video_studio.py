"""NABIL Video Studio: lesson-first, continuous teaching plans.

This API creates a connected lesson timeline for a renderer. It keeps narration,
teacher identity, classroom and board state continuous. Rendering is separate.
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

router = APIRouter(prefix="/video-studio", tags=["video-studio"])


class Beat(BaseModel):
    id: str = Field(default="", max_length=80)
    concept: str = Field(min_length=1, max_length=180)
    explanation: str = Field(min_length=8, max_length=5000)
    board_action: str = Field(default="", max_length=1200)
    example: str = Field(default="", max_length=2000)
    bridge_from_previous: str = Field(default="", max_length=1000)
    student_prompt: str = Field(default="", max_length=1000)
    estimated_seconds: int = Field(default=18, ge=8, le=300)


class LessonRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    language: str = Field(default="ar-LB", max_length=20)
    format: str = Field(default="16:9", pattern=r"^(16:9|9:16|1:1)$")
    teacher_mode: Literal["avatar", "photo", "footage"] = "avatar"
    teacher_description: str = Field(
        default="Use one consistent approved NABIL teacher avatar throughout the entire lesson.",
        max_length=1000,
    )
    avatar_asset_id: str = Field(default="", max_length=200)
    lock_teacher_identity: bool = True
    require_lip_sync: bool = True
    opening: str = Field(default="", max_length=2000)
    closing: str = Field(default="", max_length=2000)
    beats: list[Beat] = Field(min_length=2, max_length=40)


def _build(payload: LessonRequest) -> dict[str, Any]:
    scenes = []
    for i, beat in enumerate(payload.beats):
        bridge = beat.bridge_from_previous.strip()
        if i and not bridge:
            bridge = (
                f"Continue the same spoken explanation and connect the previous "
                f"idea naturally to {beat.concept}; do not restart the lesson."
            )
        scenes.append({
            "id": beat.id.strip() or f"beat-{i + 1}",
            "sequence": i + 1,
            "duration_seconds": beat.estimated_seconds,
            "purpose": "continuous-teaching-beat",
            "concept": beat.concept,
            "narration": beat.explanation,
            "teacher_identity": {
                "mode": payload.teacher_mode,
                "description": payload.teacher_description,
                "asset_id": payload.avatar_asset_id,
                "locked_across_all_scenes": payload.lock_teacher_identity,
                "lip_sync_required": payload.require_lip_sync,
                "no_face_or_wardrobe_drift": True,
            },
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
        "teacher_mode": payload.teacher_mode,
        "teacher_description": payload.teacher_description,
        "avatar_asset_id": payload.avatar_asset_id,
        "lock_teacher_identity": payload.lock_teacher_identity,
        "require_lip_sync": payload.require_lip_sync,
        "opening": payload.opening or f"نبدأ درسنا: {payload.title}.",
        "closing": payload.closing or
            "نربط الأفكار ونراجع كيف تكمل كل فكرة الفكرة التي سبقتها.",
        "scenes": scenes,
        "continuity_rules": [
            "Narration is one continuous lesson and must not restart at scene boundaries.",
            "Every concept is verbally connected to the previous concept.",
            "Use one locked teacher identity and one approved avatar asset across the full lesson by default.",
            "Keep the same face, apparent age, wardrobe, classroom, lighting and camera language.",
            "Synchronize visible mouth movement to narration when supported; report lip-sync as unverified until reviewed.",
            "Maintain persistent whiteboard state; add, connect, underline or erase with purpose.",
            "Time marker writing to narration; scientific formulas and diagrams must be exact.",
            "Prefer motivated camera movement, teacher gestures and demonstrations over slide transitions.",
            "Examples and questions are taught in context, never as detached presentation cards.",
            "Conclude by synthesizing the whole lesson into one connected mental model.",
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
    return {
        "ok": True,
        "planner": "continuous-lesson-v1",
        "teacher_default": "locked-avatar",
        "renderer": "not-connected-yet",
        "mp4_rendering": False,
    }
