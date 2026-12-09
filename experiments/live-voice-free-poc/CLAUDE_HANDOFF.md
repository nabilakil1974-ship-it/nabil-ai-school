# Claude handoff — NABIL Live Voice free-tier PoC

Work ONLY on branch `feat/nabil-live-voice-free-poc`.

## Goal
Finish and validate the isolated LiveKit Cloud free-tier voice PoC. The owner has only an Android phone, so all setup instructions must be doable from browser dashboards and GitHub UI. Do not require a local computer.

## Non-negotiable boundaries
- Do not merge, push to main, deploy to Render, or modify any production service.
- Do not add paid providers, paid API keys, payment methods, or upgrade plans.
- Do not claim unlimited free service. LiveKit Build currently lists 1,000 agent session minutes/month and 5 concurrent agent sessions; inference credits are finite.
- Never expose LIVEKIT_API_SECRET in HTML or client JS.
- Do not connect the existing NABIL production mind or alter existing lesson engines in this PoC.
- Keep the prerecorded HeyGen/LiveAvatar work untouched. This PoC is audio-only live voice, not a talking avatar.

## Tasks
1. Audit the files in `experiments/live-voice-free-poc/` against current LiveKit Agents and Inference docs. Correct API mismatches.
2. Confirm the selected STT supports Arabic, including the language parameter; if not, choose a supported free-tier Inference model and document the limitation.
3. Verify the Gemma 4 31B LLM and Fish Audio TTS model identifiers and voice ID against current LiveKit Inference model catalogue. Do not silently substitute paid APIs.
4. Ensure the browser page uses a secure, short-lived token from the token service and that CORS is restricted to the exact preview origin.
5. Add a reliable method for agent dispatch when the student joins a room. Document the exact LiveKit Cloud dashboard/CLI steps.
6. Add session usage/error display where the public APIs permit it. Never show secrets.
7. Add tests for token expiry, missing credentials, failed connection, microphone denial, disconnect, and Arabic first response.
8. Document the exact steps the owner can perform from Android only, with screenshots or precise dashboard labels where possible.
9. Test code statically and with available free sandbox/test facilities. Report honestly which tests were run and which require LiveKit account credentials.
10. Do not deploy anything until the owner explicitly approves a separate deployment step.

## Acceptance criteria
- Student opens HTTPS page on Android Chrome, taps one button, grants mic permission, and connects.
- Agent greets the student in Arabic and holds a real-time two-way voice conversation.
- Student can interrupt the agent and ask a follow-up.
- A newly generated answer is spoken; no prerecorded audio or fake transcript.
- No separate Gemini, Claude, OpenAI, or DeepSeek API key is required.
- Usage remains within LiveKit's free Build allowance; the exact remaining minutes/inference credits are checked in the dashboard.
- Clear warning that free quota is finite and that this does NOT prove capacity for 500 concurrent students.

## Required final report
State: code validated / deployed / voice tested (separately); exact model IDs; Arabic quality findings; free-tier quotas; observed latency; concurrency actually tested; remaining blockers. Never mark a check passed without evidence.
