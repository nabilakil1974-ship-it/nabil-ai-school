# NABIL Live Voice — browser speech hybrid test

This isolated branch tests a different audio path while keeping the existing NABIL educational brain:

- Browser/device SpeechRecognition converts the student's speech to text.
- The browser sends only text through the LiveKit room data channel.
- The LiveKit agent forwards the text to the existing NABIL endpoint `/api/voice/ask`, using the room name as the student's session ID.
- The agent returns answer text through the LiveKit data channel.
- Browser/device SpeechSynthesis reads the answer aloud.

## What this test intentionally does not use

- No LiveKit Inference STT.
- No LiveKit Inference LLM.
- No LiveKit Inference TTS.
- No audio track is published by the browser; LiveKit carries text messages only.

LiveKit remains the real-time room and transport layer. The NABIL platform remains responsible for generating educational answers.

## Test notes

- Browser speech recognition support and Arabic/Lebanese recognition quality depend on the browser, device, and its speech service. It is not guaranteed to work offline or be free on every device.
- Browser speech synthesis voices vary by device and installed voices.
- This branch is separate from `feat/nabil-live-voice-free-poc`; do not merge it into the original branch until it passes testing.
- The Render preview service currently has auto-deploy disabled and is configured separately. Deploy this branch to a separate test service or explicitly switch the preview service branch before testing; do not change the existing service as part of this experiment.
- Create a separate LiveKit agent from this branch using the manual **NABIL Live Voice Agent** workflow with operation **create**. This branch has a distinct agent name and intentionally omits the original agent ID. Do not use **deploy**: that could update the original agent.
- Do not add or expose LiveKit secrets in source files.

## Acceptance checks

1. The page connects to LiveKit and joins its own room.
2. Browser speech recognition displays the recognized Arabic text.
3. The recognized text reaches the agent on topic `nabil-user-text`.
4. The agent calls the existing NABIL brain endpoint and returns answer text on `nabil-assistant-text`.
5. Browser speech synthesis reads the returned answer.
6. No LiveKit Inference STT, LLM, or TTS credits are consumed during this test.
