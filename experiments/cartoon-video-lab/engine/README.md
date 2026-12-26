# NABIL Cartoon Story Engine — local-first

This is an independent, no-paid-API engine. It does not touch the student platform, student keys, wallet, login, or Render.

## Free local components
- Ollama: local story director (install a multilingual model such as qwen2.5:7b or another Arabic-capable model).
- ComfyUI: local image generation server and a user-provided API workflow JSON. No hosted generation API is called.
- edge-tts: network TTS client using Microsoft's public speech endpoint; it is free to use but is not an offline model and availability/terms can change.
- FFmpeg/FFprobe: MP4 assembly, scene motion, audio mix, subtitles, and final technical QA.
- FastAPI: local orchestration API.
- media_pipeline.py: stable Arabic voice assignment per character, separate narrator/dialogue speech synthesis, optional ComfyUI image-to-video workflow adapter, and MP4 QA.

## Start
1. Install Python 3.11+, FFmpeg, Ollama, and (optionally) ComfyUI.
2. Pull an Arabic-capable Ollama model: `ollama pull qwen2.5:7b`.
3. Copy `config.example.json` to `config.json` and set your ComfyUI API workflow plus node IDs if you want AI-generated scene art. Export the same values as environment variables or edit the config.
4. From this directory: `python -m venv .venv`, activate it, `pip install -r requirements.txt`, then `uvicorn app:app --host 127.0.0.1 --port 8765`.
5. Open `http://127.0.0.1:8765/docs`. POST `/api/generate` with `{"prompt":"قصة عن ذئب يساعد خروفًا على الرحيل","seconds":45}`.

The engine creates a job folder under `outputs/` and returns its status. When ComfyUI is not configured, it uses a built-in vector-art renderer so the entire story-to-MP4 path remains runnable, but the result is not equivalent to AI-generated cinematic artwork. The AI-art route requires a compatible ComfyUI workflow and local GPU/VRAM; no hardware is bundled.

## Important limits
- "Free" means free/open-source software and local execution; a capable GPU/computer and electricity are still needed for high-quality image generation.
- edge-tts requires internet access and uses an external speech service; it is not guaranteed permanent or offline. The final quality gate requires a speech/audio track, so disabling TTS is for debugging only and will not produce a passing final render.
- Without a configured ComfyUI image-to-video workflow, scenes still use camera motion on generated still images; that is not character animation. Actual motion requires a compatible local ComfyUI I2V workflow/model and GPU.
- Narrator and character dialogue are synthesized as separate Arabic voice segments. Edge TTS remains online, not offline, and voice availability can change.
- Frame-accurate lip-sync and automatic music/SFX generation are not complete. Optional background music and sound effects can be mixed from local files that the operator has rights to use.
- Never put student API keys or paid platform credentials here.


## Optional image-to-video setup

The default workflow only creates scene images. To generate actual moving clips, configure a compatible ComfyUI API-format image-to-video workflow in config.json:

- comfyui_video_workflow: path to the API workflow JSON
- comfyui_video_image_node: node ID for the LoadImage input
- comfyui_video_prompt_node: optional text prompt node ID
- comfyui_video_seed_node: optional seed node ID

Node graphs differ between Wan, LTX, and other video models, so no incompatible workflow is assumed or bundled. See INTEGRATION_NOTES.md for the upstream project evaluation and exact limitations.


## Optional local soundtrack

- Set music_file to a locally licensed music file (WAV/MP3/OGG/FLAC).
- Set sfx_dir to a folder of locally licensed effects. Effect filenames should include simple English keywords matching the scene sound cue (for example: wind.wav, footsteps.wav, birds.wav).
- music_volume and sfx_volume control the mix. No copyrighted audio is downloaded automatically.


## Optional character-reference consistency

For workflows that support IP-Adapter/ControlNet-style image references, configure:
- comfyui_reference_workflow: a ComfyUI API workflow containing the image-reference conditioning chain
- comfyui_reference_node: the LoadImage node ID connected to that conditioning chain
- comfyui_reference_input: normally image

When enabled, the engine first creates a character reference sheet using the regular text-to-image workflow, then uploads that sheet to the reference node for each scene. The workflow must already contain the appropriate reference-conditioning nodes; a plain SDXL workflow will not gain IP-Adapter behavior merely by setting these values.
