# NABIL Live Voice — Free-tier proof of concept

This is an **isolated experiment**. It does not change the production app, existing AI engines, Render services, or deployment settings.

## What this tests

A real browser microphone/speaker conversation with a server-side NABIL voice agent:

- LiveKit WebRTC transports microphone audio and generated speech.
- LiveKit Agents handles turn-taking and interruptions.
- LiveKit Inference supplies speech-to-text, an LLM, and text-to-speech without separate provider API keys.
- The first test uses Gemma 4 31B as the language model, AssemblyAI realtime STT, and Fish Audio TTS through LiveKit Inference.
- The assistant persona is a preliminary NABIL teacher prompt. The existing NABIL lesson memory/solver is **not yet connected**.

## Important: free, not unlimited

LiveKit's current Build plan advertises:
- $0/month and no credit card required.
- 1,000 agent session minutes per month.
- 5 concurrent agent sessions.
- Included, limited LiveKit Inference credits.

This is enough for a short proof-of-concept, not a promise of permanent unlimited service or 500 simultaneous students. Inference credits and service quotas are finite and may change. This experiment must stop when the free allowance is exhausted; do not add a payment method or upgrade.

Official pricing: https://livekit.com/pricing
Inference models: https://docs.livekit.io/agents/models/inference/
Voice quickstart: https://docs.livekit.io/agents/start/voice-ai/

## Required setup (account owner)

1. Create a free LiveKit Cloud Build project: https://cloud.livekit.io/
2. Deploy this agent as `nabil-live-voice` using LiveKit Cloud agent deployment. Use the included `agent.py` and `requirements.txt`.
3. Set server secrets only:
   - `LIVEKIT_URL`
   - `LIVEKIT_API_KEY`
   - `LIVEKIT_API_SECRET`
4. Host `token_server.py` as a small HTTPS service and set the same three secrets there. It only mints short-lived room tokens; never expose the API secret in browser code.
5. Serve `index.html` over HTTPS and set `TOKEN_ENDPOINT` in its script to the token service URL.
6. Configure the LiveKit agent deployment/dispatch so joining a room starts agent name `nabil-live-voice`.

No provider API keys (Gemini, Claude, OpenAI, DeepSeek) are required for the selected Inference pipeline. LiveKit Cloud itself and its inference credits are the free-tier dependency.

## Acceptance test

On an Android phone in Chrome:
1. Open the HTTPS test page.
2. Tap **Start live conversation** and allow microphone access.
3. Say in Arabic: "أستاذ نبيل، اشرح لي مساحة المعين".
4. Confirm that a newly generated answer is spoken aloud, not prerecorded.
5. Interrupt the answer and ask a follow-up.
6. Confirm the agent hears and responds in the same session.
7. Check LiveKit usage before and after. Record consumed session minutes and inference credits.

Test one session first, then two or three. Do not claim 500-user capacity from this test.

## Honest status

This branch contains the prototype source only. It is **not deployed or connected yet**. A working live voice conversation requires the free LiveKit project, agent deployment, token service, and HTTPS page. No production service has been changed and nothing has been deployed by this commit.
