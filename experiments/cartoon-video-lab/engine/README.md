# NABIL Cartoon Story Engine — local-first

This is an independent, no-paid-API engine. It does not touch the student platform, student keys, wallet, login, or Render.

## Free local components
- Ollama: local story director (install a multilingual model such as qwen2.5:7b or another Arabic-capable model).
- ComfyUI: local image generation server and a user-provided API workflow JSON. No hosted generation API is called.
- edge-tts: network TTS client using Microsoft's public speech endpoint; it is free to use but is not an offline model and availability/terms can change.
- FFmpeg: MP4 assembly, motion, audio mix, and subtitles.
- FastAPI: local orchestration API.

## Start
1. Install Python 3.11+, FFmpeg, Ollama, and (optionally) ComfyUI.
2. Pull an Arabic-capable Ollama model: `ollama pull qwen2.5:7b`.
3. Copy `config.example.json` to `config.json` and set your ComfyUI API workflow plus node IDs if you want AI-generated scene art. Export the same values as environment variables or edit the config.
4. From this directory: `python -m venv .venv`, activate it, `pip install -r requirements.txt`, then `uvicorn app:app --host 127.0.0.1 --port 8765`.
5. Open `http://127.0.0.1:8765/docs`. POST `/api/generate` with `{"prompt":"قصة عن ذئب يساعد خروفًا على الرحيل","seconds":45}`.

The engine creates a job folder under `outputs/` and returns its status. When ComfyUI is not configured, it uses a built-in vector-art renderer so the entire story-to-MP4 path remains runnable, but the result is not equivalent to AI-generated cinematic artwork. The AI-art route requires a compatible ComfyUI workflow and local GPU/VRAM; no hardware is bundled.

## Important limits
- "Free" means free/open-source software and local execution; a capable GPU/computer and electricity are still needed for high-quality image generation.
- edge-tts requires internet access and uses an external speech service; it is not guaranteed permanent or offline. Disable it to use a silent render.
- This initial engine makes cinematic motion from scene images (camera moves, transitions, sound design, captions). It does not claim full character animation, frame-accurate lip-sync, or text-to-video generation.
- Never put student API keys or paid platform credentials here.
