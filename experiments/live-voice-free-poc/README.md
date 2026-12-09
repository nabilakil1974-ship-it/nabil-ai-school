# NABIL Live Voice — isolated proof of concept

This experiment is isolated from every production NABIL service. It uses LiveKit Cloud Build and LiveKit Inference, without separate Gemini, Claude, OpenAI, or DeepSeek API keys.

## Implemented in this branch
- Android-friendly HTTPS page served by Render.
- Short-lived student token minted server-side; the API secret never reaches the browser.
- The token explicitly dispatches the nabil-live-voice agent when the room is created.
- Python LiveKit agent: multilingual Arabic/French/English speech recognition, Gemma 4 31B responses, Arabic-capable speech synthesis.
- Manual-only GitHub Actions workflow to create or deploy the LiveKit agent on this branch. It never runs on push.

## Selected models
- STT: assemblyai/assemblyai-stt-3-7-realtime-agent with automatic language detection and code-switching (Arabic/French/English).
- LLM: google/gemma-4-31b-it.
- TTS: xai/tts-1, voice ara, language auto. Arabic is supported, but the exact Lebanese accent must be judged in the phone test; this is not a clone of the teacher's voice.
The existing NABIL lesson memory and solver are not connected yet.

## Free plan limits
LiveKit Build currently lists 1,000 agent session minutes/month, 5 concurrent agent sessions, and $2.50 of inference credits (about 50 minutes depending on models). This is suitable for a controlled trial, not unlimited free operation or 500 concurrent voice agents. Check https://livekit.com/pricing before use because quotas can change.

## Owner setup — Android only

### A. Create a LiveKit project
1. Open https://cloud.livekit.io/ and sign in or create an account.
2. Create one project on the free Build plan. Do not add a payment method or upgrade.
3. Open the project's Settings / API Keys page. Copy the project URL (starts with wss://), API Key, and API Secret.
4. Treat API Secret like a password. Never put it in chat, HTML, or a GitHub file.

### B. Add GitHub Actions secrets
1. Open https://github.com/nabilakil1974-ship-it/nabil-ai-school/settings/secrets/actions
2. Add repository secrets with these exact names: LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET.
3. Paste the matching values from LiveKit and save each one.

### C. Create the hosted agent
1. Open https://github.com/nabilakil1974-ship-it/nabil-ai-school/actions
2. Select NABIL Live Voice Agent, then Run workflow.
3. Confirm branch feat/nabil-live-voice-free-poc.
4. Choose operation create and run it. Wait for completion. This creates the LiveKit agent and commits its livekit.toml to this experiment branch.
5. Do not run create again. For future code updates, choose deploy.
6. If it fails, share the error text only — never the secrets.

### D. Add credentials to Render
Open https://dashboard.render.com/web/srv-dccruet6e07s73fmporg and select Environment. Add these three variables:
- LIVEKIT_URL = the same project URL
- LIVEKIT_API_KEY = the same API Key
- LIVEKIT_API_SECRET = the same API Secret
Save changes and wait for Render to deploy. The page and token endpoint share one origin, so no CORS setting is required. Never paste the secret into a message.

### E. Test on Android
1. Open https://nabil-live-voice-poc.onrender.com/ in Chrome.
2. Tap ابدأ المحادثة المباشرة and allow microphone access.
3. Ask: مين أنت؟
4. Then ask: اشرح لي مساحة المعين.
5. Interrupt the reply with a follow-up and confirm the agent stops and listens.
6. Check LiveKit session and inference usage after the test.

## Acceptance checks
- Render /health returns configured: true.
- GitHub workflow created the agent and its status is Running.
- Browser connects, publishes microphone audio, and receives generated audio.
- Arabic first response and interruption/follow-up work.
- Actual free usage consumed is checked.
Never describe a green Render page alone as a successful voice test.
