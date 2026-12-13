# NABIL Gemini Direct Voice (isolated experiment)

The single NABIL AI assistant. It does not import or start LiveKit. The platform tools of the former LiveKit
agent now run here through Gemini function calling (`nabil_tools.py`), as plain HTTPS calls to the free endpoints
of the tutor service (`NABIL_API_URL`, default `https://nabil-ai-tutor-preview.onrender.com`):

| tool | endpoint | use |
|---|---|---|
| `ask_nabil_brain` | `/api/voice/ask` | regulations 1130/1845/112, school administration, people, platform |
| `ask_nabil_platform` | `/api/ask` | curriculum lessons, exercises, model exams |
| `open_nabil_library` | `/api/voice/library` | a precise official session / model exam / lesson question |
| `open_school_book` | `/api/voice/book` | the pupil's textbook page, exercise or lesson |
| screen context | `/api/voice/screen` | the board/lesson of the platform page (`?room=` in the page URL) |

While a tool runs the page shows its status line ("لحظة، عم افتح كتابك…"). No database or browser storage.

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

## Local Nabil Arabic voice (SILMA TTS)

Arabic speech output is routed to the self-hosted SILMA TTS engine. The browser
microphone / SpeechRecognition path is unchanged. English and French continue
to use their existing browser voices. Arabic does not fall back to the phone's
generic speech voice if the local engine is unavailable.

- Install the open-source engine with `pip install -r requirements.txt`.
- Set `NABIL_VOICE_ADMIN_TOKEN` to a strong secret.
- Set `NABIL_AR_VOICE_REF_PATH` to the private WAV location. The default is
  `/tmp/nabil_voice_reference.wav`; on a host with persistent storage, point it
  to that persistent mount (for example `/var/data/nabil_voice_reference.wav`).
- Optionally set `NABIL_AR_VOICE_REF_TEXT` to the exact words spoken in the
  reference recording. If omitted, SILMA attempts its own reference transcription.
- Upload the reference WAV once per storage lifetime:

```bash
curl -X POST "https://YOUR-SERVICE/api/voice/reference" \
  -H "X-Nabil-Voice-Admin: $NABIL_VOICE_ADMIN_TOKEN" \
  -H "Content-Type: audio/wav" \
  --data-binary @nabil_voice_reference.wav
```

The assistant then calls `POST /api/voice/synthesize` for Arabic answer chunks.
The model is loaded lazily and reused in-process; there is no paid TTS API call.
`GET /api/voice/status` reports whether the reference and model are ready.

**Hosting limitation:** a temporary filesystem such as `/tmp` is cleared when a
service restarts or is redeployed. A truly one-time upload that survives restarts
requires persistent storage on the host. The SILMA model also needs CPU/GPU
memory and inference time; a low-resource free web instance is not guaranteed
to run it responsively. No deployment is performed by these code changes.
