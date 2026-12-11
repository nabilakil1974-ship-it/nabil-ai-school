# NABIL Gemini Direct Voice (isolated experiment)

A standalone voice conversation test. It does not import or start LiveKit and does not connect to the teaching platform, a board, a database, or external storage.

## Conversation flow

1. Browser SpeechRecognition converts the student's speech to text.
2. The browser sends the text directly to this service.
3. FastAPI calls Gemini directly with the server-side `GEMINI_API_KEY`.
4. Gemini's streaming response is forwarded to the browser as NDJSON chunks.
5. The browser displays incoming text and speaks complete sentences as they arrive.

The current conversation context is kept only in page memory and sent with the next turn. It is not written to a database or browser storage; refreshing the page clears it.

## Local tests

From this directory:

```bash
python -m unittest discover -s tests -v
```

## Run locally

```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
export GEMINI_API_KEY="your-key"
uvicorn main:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000`. The `/health` endpoint reports whether the API key is configured.

## Render configuration (not deployed yet)

- Root directory: `experiments/gemini-direct-agent`
- Build command: `pip install -r requirements.txt`
- Start command: `uvicorn main:app --host 0.0.0.0 --port $PORT`
- Environment variable: `GEMINI_API_KEY` (secret); optional `GEMINI_MODEL` (defaults to `gemini-2.5-flash`).

Do not add LiveKit credentials. Do not connect this experiment to the original agent or any existing NABIL service.

## Arabic voice replication (NABIL_VOICE_AR)

The Arabic TTS path is server-side and uses the replicated speaker voice. French and
English remain on their existing browser voices. Arabic Gemini deltas are buffered into
multi-sentence speech units before synthesis; the browser plays each generated WAV in
order and supports cancellation.

Required Render secrets/settings:

- `GOOGLE_CLOUD_PROJECT`: Google Cloud project with the Gemini 3.8 Flash TTS / Voices API enabled.
- `GOOGLE_SERVICE_ACCOUNT_JSON`: service-account JSON with permission to call the Vertex AI Voices and Gemini TTS APIs. Alternatively configure ADC using `GOOGLE_APPLICATION_CREDENTIALS`.
- `VOICE_SETUP_TOKEN`: a long random setup-only token for the protected one-time clone upload.
- `NABIL_VOICE_AR_ID`: the returned stored voice ID (`voice_...`). The app can also resolve a stored voice named `NABIL_VOICE_AR` from the configured Google Cloud project after a restart.
- Optional `NABIL_ARABIC_TTS_MODEL`, default `gemini-3.8-flash-tts`.

Open `/static/voice-setup.html` on the test service, enter the setup token, upload the
60-second mono 24 kHz 16-bit PCM reference WAV and a separate WAV recording of the
Arabic consent statement below. The setup endpoint sends both recordings directly to
Google Cloud in memory and does not save them to the app filesystem.

Consent statement (must be spoken word-for-word by the same adult speaker):

> أنا صاحب هذا الصوت وقد وافقت على إنشاء نموذج اصطناعي لصوتي باستخدام خدمة جوجل كلاود.

Google's Voices API checks the spoken consent recording. Written consent alone is not
a substitute for this recording. Voice replication is a Google Cloud Preview feature;
project access, billing, quota, and consent verification must all succeed before the
model can be created. The reference and consent audio are not committed to this repo.

Do not deploy this branch until the Cloud project credentials and setup token have
been configured. Do not change the French or English speech path.
