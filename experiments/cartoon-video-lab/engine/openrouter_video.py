from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx


ALLOWED_ORIGINS = {
    "https://openrouter.ai",
    "https://us.openrouter.ai",
    "https://eu.openrouter.ai",
}


def settings() -> tuple[str, str, str]:
    key = os.getenv("NABIL_VIDEO_OPENROUTER_API_KEY", "").strip()
    origin = os.getenv("NABIL_VIDEO_OPENROUTER_API_ORIGIN", "https://openrouter.ai").rstrip("/")
    story_model = os.getenv("NABIL_VIDEO_STORY_MODEL", "openrouter/auto").strip()
    if origin not in ALLOWED_ORIGINS:
        raise RuntimeError("Invalid OpenRouter API origin")
    if not key:
        raise RuntimeError("OpenRouter video is not connected: add a dedicated NABIL_VIDEO_OPENROUTER_API_KEY secret. Student keys are never used.")
    return key, origin, story_model


def _headers(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}


async def discover_models(client: httpx.AsyncClient, origin: str) -> list[dict[str, Any]]:
    response = await client.get(origin + "/api/v1/videos/models")
    response.raise_for_status()
    payload = response.json()
    return payload.get("data", []) if isinstance(payload, dict) else []


def _supports_audio(model: dict[str, Any]) -> bool:
    if model.get("generate_audio") is True:
        return True
    for output in model.get("output_modalities", []):
        params = output.get("supported_parameters", {})
        if params.get("generate_audio", {}).get("type") == "boolean":
            return True
    return False


def _duration(model: dict[str, Any], target: float) -> int:
    choices = sorted(int(x) for x in model.get("supported_durations", []) if int(x) > 0)
    if not choices:
        raise RuntimeError(f"Video model {model.get('id')} publishes no supported durations")
    # Prefer the longest legal clip no longer than 10 seconds; repeat scene prompts across shots.
    legal = [x for x in choices if x <= 10]
    choices = legal or choices
    return min(choices, key=lambda x: (abs(x - target), -x))


def _price(model: dict[str, Any]) -> float:
    skus = model.get("pricing_skus") or {}
    preferred = "duration_seconds_with_audio" if _supports_audio(model) else "duration_seconds_without_audio"
    for name in (preferred, "duration_seconds_without_audio", "duration_seconds_with_audio"):
        try:
            if skus.get(name) is not None:
                return float(skus[name])
        except (TypeError, ValueError):
            pass
    return float("inf")


def estimate_video_request(models: list[dict[str, Any]], seconds: int, requested: str = "") -> dict[str, Any]:
    model = choose_model(models, requested)
    durations = sorted(int(x) for x in model.get("supported_durations", []) if 0 < int(x) <= 10)
    if not durations:
        raise RuntimeError("Selected video model has no supported clip duration at or below 10 seconds")
    clip_duration = max(durations)
    clip_count = max(1, (int(seconds) + clip_duration - 1) // clip_duration)
    price_per_second = _price(model)
    if price_per_second == float("inf"):
        raise RuntimeError("Selected model does not publish a usable per-second price; refusing unpriced generation")
    if clip_count > 18:
        raise RuntimeError(f"Request requires {clip_count} billable clips; this engine currently caps a film at 18 clips")
    estimated_seconds = clip_count * clip_duration
    return {
        "model": model.get("id"),
        "model_name": model.get("name"),
        "clip_duration_seconds": clip_duration,
        "clip_count": clip_count,
        "estimated_output_seconds": estimated_seconds,
        "price_per_second_usd": price_per_second,
        "estimated_cost_usd": round(estimated_seconds * price_per_second, 4),
        "native_audio": _supports_audio(model),
        "aspect_ratio": "9:16",
    }


def choose_model(models: list[dict[str, Any]], requested: str = "") -> dict[str, Any]:
    candidates = [m for m in models if "9:16" in (m.get("supported_aspect_ratios") or [])]
    if requested:
        match = next((m for m in candidates if m.get("id") == requested), None)
        if not match:
            raise RuntimeError(f"Configured video model '{requested}' is unavailable or does not support 9:16")
        return match
    if not candidates:
        raise RuntimeError("OpenRouter currently lists no video model supporting 9:16 portrait output")
    # Prefer native audio, then the lowest published per-second rate.
    candidates.sort(key=lambda m: (not _supports_audio(m), _price(m), str(m.get("id", ""))))
    return candidates[0]


async def make_story(client: httpx.AsyncClient, key: str, origin: str, story_model: str,
                     prompt: str, seconds: int, audience: str, scene_count: int) -> dict[str, Any]:
    schema = {
        "title": "عنوان",
        "characters": [{"name": "اسم", "description": "ثابت بصريًا: العمر التقريبي كشخصية خيالية، الألوان، الملابس، الملامح"}],
        "scenes": [{
            "duration": 6,
            "location": "المكان",
            "action": "ما يحدث بصريًا",
            "visual_prompt": "Detailed English cinematic 3D cartoon video prompt; preserve character descriptions",
            "narration": "تعليق عربي قصير",
            "dialogue": [{"character": "اسم الشخصية", "text": "جملة عربية قصيرة"}],
            "sound": "sound and ambience"
        }]
    }
    system = (
        "أنت مخرج أفلام رسوم متحركة محترف وكاتب قصص. اكتب قصة عربية متماسكة ذات بداية ومشكلة وذروة وحل وخاتمة. "
        "أعد JSON صالحًا فقط وفق الهيكل المطلوب. اجعل الشخصيات ثابتة بصريًا، وكرر وصفها حرفيًا داخل كل visual_prompt. "
        "اكتب الحوار والتعليق بالعربية، واجعل المشاهد قابلة للتوليد كنص إلى فيديو، وكل مشهد 4 إلى 10 ثوانٍ. "
        f"قسّم القصة إلى {scene_count} مشاهد بالضبط، ولا تضع نصوصًا مكتوبة داخل الصورة."
    )
    user = f"المدة النهائية المطلوبة: {seconds} ثانية. الجمهور: {audience}. فكرة المستخدم: {prompt}\nJSON schema: {json.dumps(schema, ensure_ascii=False)}"
    response = await client.post(
        origin + "/api/v1/chat/completions",
        headers=_headers(key),
        json={
            "model": story_model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"},
            "temperature": 0.7,
        },
        timeout=180,
    )
    response.raise_for_status()
    payload = response.json()
    content = payload["choices"][0]["message"]["content"]
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    story = json.loads(content)
    scenes = story.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        raise RuntimeError("Story director returned no scenes")
    story["_generation"] = "openrouter"
    return story


def _ass_time(seconds: float) -> str:
    hours = int(seconds // 3600)
    minutes = int(seconds % 3600 // 60)
    secs = seconds % 60
    return f"{hours}:{minutes:02d}:{secs:05.2f}"


def _escape_ass(value: str) -> str:
    return value.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")


async def _safe_get(client: httpx.AsyncClient, url: str, key: str, origin: str) -> httpx.Response:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.netloc not in {urlparse(origin).netloc} or not parsed.path.startswith("/api/v1/videos/"):
        raise RuntimeError("OpenRouter returned an unexpected polling/content URL; refusing to send credentials")
    response = await client.get(url, headers=_headers(key), follow_redirects=False, timeout=180)
    response.raise_for_status()
    return response


async def _generate_clip(client: httpx.AsyncClient, key: str, origin: str, model: dict[str, Any],
                         scene: dict[str, Any], character_bible: str, target: float,
                         output: Path, index: int) -> dict[str, Any]:
    model_id = str(model["id"])
    duration = _duration(model, target)
    supported_resolutions = model.get("supported_resolutions") or []
    resolution = "720p" if "720p" in supported_resolutions else model.get("default_resolution")
    if not resolution and supported_resolutions:
        resolution = supported_resolutions[0]
    request_body: dict[str, Any] = {
        "model": model_id,
        "prompt": (
            "Create a polished family-friendly cinematic 3D animated cartoon shot. "
            "Use the exact character appearance consistently: " + character_bible + ". "
            "Scene action: " + str(scene.get("action") or "") + ". "
            "Location: " + str(scene.get("location") or "") + ". "
            "Visual direction: " + str(scene.get("visual_prompt") or "") + ". "
            "Camera: " + str(scene.get("camera") or "cinematic tracking shot") + ". "
            "Spoken dialogue and narration must be in natural Arabic when audio is generated. "
            "No subtitles, no logos, no watermark, no text in the image."
        ),
        "duration": duration,
        "aspect_ratio": "9:16",
        "generate_audio": _supports_audio(model),
    }
    if resolution:
        request_body["resolution"] = resolution
    submit = await client.post(
        origin + "/api/v1/videos",
        headers={**_headers(key), "Idempotency-Key": f"nabil-story-{output.parent.name}-{index}"},
        json=request_body,
        timeout=180,
    )
    submit.raise_for_status()
    receipt = submit.json()
    polling_url = receipt.get("polling_url")
    if not receipt.get("id") or not polling_url:
        raise RuntimeError("OpenRouter did not return a video job ID and polling URL")
    deadline = time.monotonic() + 900
    poll_data: dict[str, Any] = {}
    while time.monotonic() < deadline:
        await asyncio.sleep(15)
        response = await _safe_get(client, polling_url, key, origin)
        poll_data = response.json()
        status = poll_data.get("status")
        if status == "completed":
            break
        if status in {"failed", "cancelled", "expired"}:
            raise RuntimeError(f"OpenRouter video job {receipt['id']} ended as {status}: {poll_data.get('error', 'no details')}")
    else:
        raise TimeoutError(f"OpenRouter video job {receipt['id']} exceeded 15 minutes")
    urls = poll_data.get("unsigned_urls") or []
    if not urls:
        raise RuntimeError("OpenRouter completed the job but returned no authenticated video URL")
    media = await _safe_get(client, urls[0], key, origin)
    if len(media.content) < 2048:
        raise RuntimeError("OpenRouter returned an unexpectedly small video file")
    output.write_bytes(media.content)
    return {
        "job_id": receipt["id"],
        "model": model_id,
        "duration": duration,
        "resolution": resolution,
        "cost": (poll_data.get("usage") or {}).get("cost"),
        "has_audio": _supports_audio(model),
    }


async def build_openrouter_film(job_id: str, req: Any, jobs: dict[str, Any], root: Path,
                                output_dir: str, approved_max_cost: float) -> None:
    key, origin, story_model = settings()
    model_override = os.getenv("NABIL_VIDEO_MODEL", "").strip()
    async with httpx.AsyncClient(timeout=180, follow_redirects=False) as client:
        jobs[job_id].update(status="connecting to OpenRouter", progress=3)
        models = await discover_models(client, origin)
        estimate = estimate_video_request(models, req.seconds, model_override)
        if estimate["estimated_cost_usd"] > approved_max_cost:
            raise RuntimeError("Estimated provider cost exceeds the user's approved spending ceiling")
        model = next(item for item in models if item.get("id") == estimate["model"])
        story = await make_story(client, key, origin, story_model, req.prompt, req.seconds, req.audience, estimate["clip_count"])
        out = root / output_dir / job_id
        out.mkdir(parents=True, exist_ok=True)
        (out / "story.json").write_text(json.dumps(story, ensure_ascii=False, indent=2), "utf-8")
        characters = story.get("characters") or []
        character_bible = "; ".join(
            f"{item.get('name')}: {item.get('description')}" for item in characters
        )
        scenes = story["scenes"]
        # Keep scene count bounded; each provider call is billable.
        if len(scenes) > 18:
            raise RuntimeError("Story director returned too many scenes (maximum 18 billable clips)")
        if len(scenes) != estimate["clip_count"]:
            raise RuntimeError("Story director did not return the approved number of billable scenes; no video jobs were submitted")
        target_per_scene = req.seconds / len(scenes)
        clip_paths: list[Path] = []
        clip_metadata: list[dict[str, Any]] = []
        subtitle_events: list[tuple[float, float, str]] = []
        elapsed = 0.0
        for index, scene in enumerate(scenes):
            jobs[job_id].update(
                status=f"generating video scene {index + 1}/{len(scenes)}",
                progress=10 + int(70 * index / len(scenes)),
                scene=index + 1,
                scenes=len(scenes),
                model=model["id"],
            )
            duration = _duration(model, target_per_scene)
            clip = out / f"openrouter_scene_{index:02d}.mp4"
            metadata = await _generate_clip(
                client, key, origin, model, scene, character_bible,
                target_per_scene, clip, index,
            )
            clip_paths.append(clip)
            clip_metadata.append(metadata)
            actual_cost = sum(float(item["cost"]) for item in clip_metadata if item.get("cost") is not None)
            if actual_cost > approved_max_cost:
                raise RuntimeError("Provider-reported spend exceeded the approved ceiling; remaining scene jobs were stopped")
            caption = str(scene.get("narration") or "").strip()
            dialogue = scene.get("dialogue") or []
            if dialogue:
                caption = "  ".join(
                    f"{line.get('character', '')}: {line.get('text', '')}" for line in dialogue
                ) or caption
            if caption:
                subtitle_events.append((elapsed, elapsed + duration, caption))
            elapsed += duration

        concat_list = out / "openrouter_concat.txt"
        concat_list.write_text(
            "\n".join("file '" + p.as_posix().replace("'", "'\\''") + "'" for p in clip_paths),
            "utf-8",
        )
        raw = out / "openrouter_joined.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list),
             "-c", "copy", str(raw)],
            capture_output=True, text=True, check=True,
        )
        ass = out / "captions.ass"
        lines = [
            "[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            "Style: Default,DejaVu Sans,42,&H00FFFFFF,&H0000FFFF,&H00102030,&H99000000,1,0,1,3,1,2,65,65,170,1",
            "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        ]
        for start, end, text in subtitle_events:
            lines.append(f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Default,,0,0,0,,{_escape_ass(text)}")
        ass.write_text("\n".join(lines), "utf-8")
        final = out / "nabil-cinematic-story.mp4"
        ass_path = ass.resolve().as_posix().replace(":", "\\:")
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(raw), "-vf", f"ass={ass_path}",
             "-c:v", "libx264", "-preset", "medium", "-crf", "20",
             "-c:a", "aac", "-b:a", "192k", str(final)],
            capture_output=True, text=True, check=True,
        )
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(final)],
            capture_output=True, text=True, check=True,
        )
        info = json.loads(probe.stdout)
        video = next((stream for stream in info.get("streams", []) if stream.get("codec_type") == "video"), None)
        audio = next((stream for stream in info.get("streams", []) if stream.get("codec_type") == "audio"), None)
        duration = float((info.get("format") or {}).get("duration") or 0)
        if not video or int(video.get("width", 0)) < 720 or int(video.get("height", 0)) < 1280:
            raise RuntimeError("Final MP4 failed vertical resolution QA")
        if not audio:
            raise RuntimeError("Final MP4 has no audio track")
        if not final.is_file() or final.stat().st_size < 100_000:
            raise RuntimeError("Final MP4 is missing or unexpectedly small")
        (out / "provider-jobs.json").write_text(json.dumps(clip_metadata, ensure_ascii=False, indent=2), "utf-8")
        (out / "quality-report.json").write_text(json.dumps({
            "duration_seconds": round(duration, 2),
            "width": int(video.get("width", 0)),
            "height": int(video.get("height", 0)),
            "has_audio": True,
            "model": model["id"],
            "clip_count": len(clip_paths),
            "estimated_or_reported_cost_usd": sum(float(item["cost"]) for item in clip_metadata if item.get("cost") is not None),
            "approved_max_cost_usd": approved_max_cost,
        }, ensure_ascii=False, indent=2), "utf-8")
        jobs[job_id].update(
            status="complete",
            progress=100,
            video_url=f"/api/jobs/{job_id}/video",
            title=story.get("title", "NABIL Story"),
            quality=json.loads((out / "quality-report.json").read_text("utf-8")),
            provider="OpenRouter",
            video_model=model["id"],
            clip_count=len(clip_paths),
        )


async def list_public_models() -> list[dict[str, Any]]:
    async with httpx.AsyncClient(timeout=60) as client:
        models = await discover_models(client, "https://openrouter.ai")
    return [{
        "id": model.get("id"),
        "name": model.get("name"),
        "durations": model.get("supported_durations", []),
        "resolutions": model.get("supported_resolutions", []),
        "aspect_ratios": model.get("supported_aspect_ratios", []),
        "audio": _supports_audio(model),
        "starting_price_per_second": _price(model) if _price(model) != float("inf") else None,
    } for model in models]


async def estimate_from_api(seconds: int) -> dict[str, Any]:
    _, origin, _ = settings()
    async with httpx.AsyncClient(timeout=60) as client:
        models = await discover_models(client, origin)
    return estimate_video_request(models, seconds, os.getenv("NABIL_VIDEO_MODEL", "").strip())
