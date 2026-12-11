# NABIL Arabic Voice — Agent Handoff

## Exact source to use

- Repository: `nabilakil1974-ship-it/nabil-ai-school`
- Branch: `feat/nabil-silma-arabic-voice-local`
- Current target: run the isolated FastAPI experiment from this branch only.
- App directory: `experiments/gemini-direct-agent`
- Entry point: `main:app`
- Port: `8000`
- Main test page: `/`
- Health: `/health`
- Voice status: `/api/voice/status`

Do not use `main`, do not merge, do not deploy, and do not change Render. Do not alter English, French, browser microphone / SpeechRecognition, or the existing voice routing.

## Preferred run environment: GitHub Codespaces

This branch includes `.devcontainer/devcontainer.json`. It selects Python 3.11, installs the experiment's requirements, forwards port 8000 privately, and stores the reference WAV under the ignored workspace folder `.private/`.

Create a Codespace from this exact branch:

`https://github.com/codespaces/new?repo=nabilakil1974-ship-it/nabil-ai-school&ref=feat/nabil-silma-arabic-voice-local`

If GitHub presents a paid-usage or billing confirmation, stop and ask Nabil before proceeding. Do not start any paid cloud runtime without his explicit approval.

Once the Codespace is ready, open its terminal and run:

```bash
bash experiments/gemini-direct-agent/run-codespaces.sh
```

Wait for Uvicorn to report that it is listening on port 8000. Open the forwarded port URL from the Codespaces Ports panel. Keep port 8000 private; do not change it to public. The URL is session-specific and is not a permanent production URL.

## Secrets — never commit them

Add these as Codespaces secrets in the GitHub account settings before launching, or set them only in the current terminal session:

- `NABIL_VOICE_ADMIN_TOKEN`: a strong private token. Required to upload the reference WAV.
- `GEMINI_API_KEY`: required only for live Gemini chat responses. The standalone SILMA upload/status/synthesis test does not call Gemini.

Never paste either secret into source files, README files, chat logs, terminal commands that will be committed, or screenshots. Never print their values. If either secret is missing, report that clearly; do not invent or reuse a token.

## Phone test sequence

1. Open the private forwarded port URL on Nabil's phone while signed in to the same GitHub account.
2. Expand **اختبار صوت نبيل — للإدارة فقط**.
3. Enter the admin token and upload Nabil's private WAV reference recording.
4. Press **فحص حالة العينة**. Confirm `reference_uploaded: true`, `size_bytes > 0`, and a valid `sample_rate`.
5. Paste an Arabic continuous text longer than 2,500 characters into the long-text box.
6. Press **توليد الصوت وتشغيله**. Confirm the response is `audio/wav`, note the returned byte size, and listen to the full audio.
7. Only after the Arabic audio test, send English and French chat messages and check the existing microphone / language paths.

## What counts as success

Do not claim that voice cloning works merely because upload succeeds or the model loads. Success requires:
- valid reference file reported by the status endpoint;
- successful synthesis returning a non-empty `audio/wav`;
- the complete long output plays without truncation or broken joins;
- Nabil personally confirms that the spoken Arabic sounds like his own voice and is fluent.

If synthesis fails, capture the HTTP status and safe error text only. Never expose secrets or upload the reference WAV to GitHub.

## Important limits

- The WAV reference is stored in the Codespace workspace under `.private/`, which is gitignored. It is not committed.
- Codespaces is a temporary development environment. Its forwarded URL is not a permanent hosting address, and a stopped Codespace must be restarted.
- SILMA model weights may need to download on first inference; CPU inference may be slow and resource-limited. Do not claim phone-ready latency until measured.
- The existing `/tmp` fallback is intentionally overridden in Codespaces by the ignored workspace path.
- No Render changes, deployment, public port, paid service, main-branch merge, or production changes are authorized by this handoff.
