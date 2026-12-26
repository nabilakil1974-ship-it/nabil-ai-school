from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

ARABIC_VOICES = (
    "ar-LB-LaylaNeural",
    "ar-LB-RamiNeural",
    "ar-EG-SalmaNeural",
    "ar-EG-ShakirNeural",
    "ar-SA-ZariyahNeural",
    "ar-SA-HamedNeural",
)


def make_voice_map(characters: list[dict[str, Any]]) -> dict[str, str]:
    """Give each character a stable voice for the whole film."""
    result: dict[str, str] = {}
    for index, character in enumerate(characters):
        name = str(character.get("name") or f"character_{index + 1}")
        result[name] = str(character.get("tts_voice") or ARABIC_VOICES[index % len(ARABIC_VOICES)])
    return result


def probe_duration(path: Path) -> float:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True, check=True,
    )
    return max(0.1, float(result.stdout.strip()))


async def render_scene_voice(
    scene: dict[str, Any], out: Path, index: int, voice_map: dict[str, str],
    narrator_voice: str, enabled: bool, target_duration: float,
) -> tuple[Path | None, list[tuple[float, float, str, str]]]:
    """Synthesize narrator and each character separately, then place them in scene order."""
    if not enabled:
        return None, []
    try:
        import edge_tts
    except Exception:
        return None, []

    segments: list[tuple[str, str, str]] = []
    narration = str(scene.get("narration") or "").strip()
    if narration:
        segments.append(("الراوي", narration, narrator_voice))
    for dialogue in scene.get("dialogue") or []:
        text = str(dialogue.get("text") or "").strip()
        if not text:
            continue
        speaker = str(dialogue.get("character") or "الشخصية")
        segments.append((speaker, text, voice_map.get(speaker, narrator_voice)))
    if not segments:
        return None, []

    generated: list[Path] = []
    captions: list[tuple[float, float, str, str]] = []
    cursor = 0.0
    for part, (speaker, text, voice) in enumerate(segments):
        path = out / f"voice_{index:02d}_{part:02d}.mp3"
        try:
            await edge_tts.Communicate(text, voice).save(str(path))
            if not path.is_file() or path.stat().st_size < 500:
                continue
            duration = probe_duration(path)
        except Exception:
            continue
        generated.append(path)
        captions.append((cursor, cursor + duration, speaker, text))
        cursor += duration + 0.18

    if not generated:
        silent = out / f"voice_{index:02d}.mp3"
        subprocess.run(
            ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
             "-t", f"{target_duration:.3f}", "-c:a", "libmp3lame", "-q:a", "5", str(silent)],
            capture_output=True, text=True, check=True,
        )
        return silent, []
    concat_list = out / f"voice_{index:02d}_concat.txt"
    concat_list.write_text(
        "\n".join("file '" + p.as_posix().replace("'", "'\\''") + "'" for p in generated),
        encoding="utf-8",
    )
    raw = out / f"voice_{index:02d}_raw.mp3"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list),
         "-c", "copy", str(raw)],
        capture_output=True, text=True, check=True,
    )
    padded = out / f"voice_{index:02d}.mp3"
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(raw), "-af", "apad", "-t", f"{target_duration:.3f}",
         "-c:a", "libmp3lame", "-q:a", "3", str(padded)],
        capture_output=True, text=True, check=True,
    )
    return padded, captions


async def render_comfy_video(
    image_path: Path, scene: dict[str, Any], out: Path, index: int, cfg: dict[str, Any],
) -> Path | None:
    """Optional ComfyUI image-to-video adapter; workflow node IDs are user-configurable."""
    workflow_name = str(cfg.get("comfyui_video_workflow") or "").strip()
    if not workflow_name:
        return None
    workflow_path = Path(workflow_name).expanduser()
    if not workflow_path.is_absolute():
        workflow_path = Path(__file__).resolve().parent / workflow_path
    if not workflow_path.is_file():
        return None

    import httpx
    workflow = json.loads(workflow_path.read_text("utf-8"))
    image_node = str(cfg.get("comfyui_video_image_node") or "")
    prompt_node = str(cfg.get("comfyui_video_prompt_node") or "")
    seed_node = str(cfg.get("comfyui_video_seed_node") or "")
    if not image_node or image_node not in workflow:
        return None

    async with httpx.AsyncClient(timeout=600) as client:
        with image_path.open("rb") as handle:
            upload = await client.post(
                cfg["comfyui_url"].rstrip("/") + "/upload/image",
                data={"type": "input", "overwrite": "true"},
                files={"image": (image_path.name, handle, "image/png")},
            )
        upload.raise_for_status()
        uploaded = upload.json()
        workflow[image_node]["inputs"]["image"] = uploaded.get("name", image_path.name)
        if prompt_node and prompt_node in workflow:
            workflow[prompt_node]["inputs"]["text"] = str(scene.get("visual_prompt") or "")
        if seed_node and seed_node in workflow:
            workflow[seed_node]["inputs"]["seed"] = 20261226 + index

        queued = await client.post(cfg["comfyui_url"].rstrip("/") + "/prompt", json={"prompt": workflow})
        queued.raise_for_status()
        prompt_id = queued.json().get("prompt_id")
        if not prompt_id:
            return None
        for _ in range(360):
            await asyncio.sleep(2)
            response = await client.get(cfg["comfyui_url"].rstrip("/") + "/history/" + prompt_id)
            response.raise_for_status()
            history = response.json().get(prompt_id, {})
            outputs = history.get("outputs") or {}
            for node_output in outputs.values():
                for kind in ("videos", "gifs"):
                    for item in node_output.get(kind, []):
                        params = {
                            "filename": item.get("filename"),
                            "subfolder": item.get("subfolder", ""),
                            "type": item.get("type", "output"),
                        }
                        media = await client.get(cfg["comfyui_url"].rstrip("/") + "/view", params=params)
                        if media.status_code == 200 and len(media.content) > 2048:
                            suffix = Path(str(item.get("filename") or "clip.mp4")).suffix or ".mp4"
                            saved = out / f"scene_{index:02d}_generated{suffix}"
                            saved.write_bytes(media.content)
                            return saved
            if history.get("status", {}).get("status_str") == "error":
                return None
    return None


def verify_video(path: Path, expected_seconds: float) -> dict[str, Any]:
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    )
    data = json.loads(probe.stdout)
    streams = data.get("streams", [])
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    duration = float(data.get("format", {}).get("duration") or 0)
    if not video or int(video.get("width", 0)) < 720 or int(video.get("height", 0)) < 1280:
        raise RuntimeError("QA failed: expected a vertical video of at least 720x1280")
    if not audio:
        raise RuntimeError("QA failed: an audio stream is required")
    if abs(duration - expected_seconds) > max(3.0, expected_seconds * 0.12):
        raise RuntimeError(f"QA failed: output duration {duration:.1f}s differs from target {expected_seconds}s")
    if not path.is_file() or path.stat().st_size < 100_000:
        raise RuntimeError("QA failed: output MP4 is missing or unexpectedly small")
    return {
        "duration_seconds": round(duration, 2),
        "width": int(video.get("width", 0)),
        "height": int(video.get("height", 0)),
        "has_audio": audio is not None,
        "size_bytes": path.stat().st_size,
    }


def find_sound_effect(sound_cue: str, cfg: dict[str, Any]) -> Path | None:
    """Select a user-supplied, locally licensed effect by filename keyword overlap."""
    import re
    directory = Path(str(cfg.get("sfx_dir") or "")).expanduser()
    if not sound_cue.strip() or not directory.is_dir():
        return None
    files = [p for p in directory.rglob("*") if p.is_file() and p.suffix.lower() in {".wav", ".mp3", ".ogg", ".flac"}]
    cue = set(re.findall(r"[a-z0-9]+", sound_cue.lower()))
    ranked: list[tuple[float, Path]] = []
    for path in files:
        tokens = set(re.findall(r"[a-z0-9]+", path.stem.lower().replace("_", " ").replace("-", " ")))
        if tokens:
            score = len(cue & tokens) / max(1, len(cue | tokens))
            if score > 0:
                ranked.append((score, path))
    if not ranked:
        return None
    ranked.sort(key=lambda item: (-item[0], item[1].name.lower()))
    return ranked[0][1]


def mix_soundtrack(
    voice_path: Path, output_path: Path, duration: float, cfg: dict[str, Any],
    sfx_events: list[tuple[float, Path]],
) -> Path:
    """Mix voice, optional local background music, and locally supplied sound effects."""
    command = ["ffmpeg", "-y", "-i", str(voice_path)]
    filters = ["[0:a]volume=1.0[voice]"]
    labels = ["[voice]"]
    input_index = 1
    music = Path(str(cfg.get("music_file") or "")).expanduser()
    if music.is_file():
        command += ["-stream_loop", "-1", "-i", str(music)]
        volume = float(cfg.get("music_volume", 0.14))
        filters.append(f"[{input_index}:a]volume={volume},atrim=duration={duration:.3f}[music]")
        labels.append("[music]")
        input_index += 1
    for index, (start, effect) in enumerate(sfx_events):
        command += ["-itsoffset", f"{max(0.0, start):.3f}", "-i", str(effect)]
        volume = float(cfg.get("sfx_volume", 0.55))
        filters.append(f"[{input_index}:a]volume={volume},atrim=duration={duration:.3f}[sfx{index}]")
        labels.append(f"[sfx{index}]")
        input_index += 1
    filters.append("".join(labels) + f"amix=inputs={len(labels)}:duration=first:dropout_transition=0,alimiter=limit=0.95[mix]")
    command += [
        "-filter_complex", ";".join(filters), "-map", "[mix]", "-t", f"{duration:.3f}",
        "-c:a", "aac", "-b:a", "192k", str(output_path),
    ]
    subprocess.run(command, capture_output=True, text=True, check=True)
    return output_path
