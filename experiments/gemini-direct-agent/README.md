# NABIL Gemini Direct Agent (isolated experiment)

This folder is a separate voice-agent prototype. It does not import or start LiveKit and does not modify the original Claude/LiveKit agent.

## Flow
1. Browser SpeechRecognition converts the student's speech to text.
2. The browser sends the text and optional visible lesson/board context to this service.
3. The FastAPI backend calls the Gemini API directly with the server-side `GEMINI_API_KEY`.
4. Gemini returns the complete answer. The service separates it into teaching ideas.
5. The browser appends one idea to the board and speaks that same idea before moving to the next one.

This progressive board behavior begins after Gemini's complete response arrives; it does not claim Gemini token streaming.

## Local test
From this directory:
```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
export GEMINI_API_KEY="your-key"
uvicorn main:app --host 0.0.0.0 --port 8000
```
Open `http://localhost:8000`.

## Render configuration (only after code tests pass)
- Root directory: `experiments/gemini-direct-agent`
- Build command: `pip install -r requirements.txt`
- Start command: `uvicorn main:app --host 0.0.0.0 --port $PORT`
- Environment: `GEMINI_API_KEY` (secret), optional `GEMINI_MODEL` (defaults to `gemini-2.5-flash`).

Do not copy LiveKit credentials into this service. No LiveKit dependency is installed or imported here.
