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
