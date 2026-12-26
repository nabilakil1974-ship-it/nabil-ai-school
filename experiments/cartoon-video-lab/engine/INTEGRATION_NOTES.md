# NABIL Cartoon Studio — integration notes

## Upstream projects evaluated

- **Story Claw** (MIT): https://github.com/ZC89757/story-claw
  - Strong reference for a staged production pipeline: visual direction, reusable character/scene assets, script segmentation, storyboard direction, TTS, music/SFX, clip review, and final rendering.
  - Not imported wholesale because its documented runtime expects external LLM/image/TTS credentials and a self-hosted ComfyUI + MiniMax H3 workflow. The project is useful as a workflow reference, not a zero-configuration free backend.
- **StoryVerse** (MIT): https://github.com/BrutalCaeser/storyverse
  - Closest children's-story reference: character bible, illustrated pages, image-to-video, narration, and MP4 assembly. Its README documents Gemini free-tier use, FLUX, Wan 2.2/SVD, Edge TTS, and a Colab T4 route.
  - Its current design is PDF/TXT page-oriented and depends on external model/runtime availability. NABIL keeps Ollama as the local story director so no student key or paid provider is used.
- **vedGen**: https://github.com/HarisUmer/vedGen
  - Useful reference for premise → storyboard keyframes → per-shot image-to-video → stitched film, with a stated single-GPU target. No code was copied.

## Implemented in this branch

- media_pipeline.py adds stable per-character Arabic voice assignment, separate narrator/dialogue synthesis, optional ComfyUI image-to-video workflow execution, and an FFprobe-based output quality gate.
- app.py now uses those adapters and records render warnings when AI image/video workflows fall back to still-image camera motion.
- config.example.json documents optional ComfyUI image-to-video workflow and node IDs.
- The existing student platform, student credentials, wallet, login, production branch, and Render configuration are untouched.

## Configure real animation

1. Run Ollama locally and install an Arabic-capable model.
2. Run ComfyUI with a compatible text-to-image API workflow for scene images.
3. For actual motion (not zoom/pan on a still), install a compatible ComfyUI image-to-video workflow and model, export it in API format, then set:
   - comfyui_video_workflow
   - comfyui_video_image_node
   - comfyui_video_prompt_node
   - comfyui_video_seed_node
4. Ensure FFmpeg and FFprobe are installed and available on PATH.

The ComfyUI image-to-video workflow is intentionally configurable because Wan, LTX, and other workflows use different node graphs and model dependencies. The engine does not pretend a still-image pan is character animation.

## Remaining production blockers

- No compatible image-to-video workflow/model is bundled; users must provide a local GPU-backed ComfyUI setup.
- Edge TTS is an online Microsoft speech endpoint, not offline TTS. Arabic voice availability and service terms may change.
- Background music/SFX selection and lip-sync are not yet integrated as a complete authored soundtrack pipeline.
- No end-to-end render has been executed in this GitHub-only edit session; this branch must not be described as production-ready until run on a configured machine and the generated MP4 is inspected.


## Character reference consistency

An optional reference-sheet stage can create a single character sheet with the base image workflow. Scene generation can then switch to a separate ComfyUI workflow whose LoadImage node is wired into IP-Adapter or another reference-conditioning chain. This is configurable because node graphs and model files vary; the engine does not claim that a fixed seed or text-only prompt guarantees identity consistency.
