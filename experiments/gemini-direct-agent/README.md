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

## Student accounts, daily quota and the spend cap (trial: SQLite, fake students)

Every question needs a logged-in student (`NABIL_REQUIRE_LOGIN=1`, default) with questions left today, and stays under one
central monthly spend cap. Files: `accounts.py` (database, limits, ledger), `auth_routes.py` (HTTP), tests in `tests/test_accounts.py`.

| setting | default | meaning |
|---|---|---|
| `DATABASE_URL` | – (required) | permanent PostgreSQL (`postgresql://…`, psycopg 3). Without it the service refuses to start, so quotas can never reset with a restart. `NABIL_ALLOW_SQLITE=1` only on a developer's own machine |
| `NABIL_ADMIN_TOKEN` | – | header `X-Nabil-Admin` for the admin routes |
| `NABIL_DAILY_QUESTIONS` | 20 | default questions per student per day (Asia/Beirut) |
| `NABIL_SPEND_CAP_USD` | 25 | monthly cap of money actually spent on AI; never above 30 |
| `GEMINI_BILLING` | free | `free`: nothing is paid, only the estimated cost is recorded; `paid`: actual cost counts against the cap |
| `NABIL_COOKIE_SECURE` | 1 | set 0 only for http://localhost tests |

- Student: `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/me`, `POST /api/auth/change-password`.
- Admin: `POST /api/admin/students` (returns a temporary password), `…/{student_id}/reset-password`, `…/quota`, `…/top-up`, `…/status`, `GET /api/admin/report`.
- Before each answer: one question is taken from today's quota and the worst-case cost is reserved (paid mode), in one
  transaction with conditional updates (no race). After the answer: settled from Gemini's real token counts; a failed
  answer gives the question back. The same `request_id` is never charged twice.
- The student's quota is counted in questions, never in dollars; estimated cost (official paid prices) and actual cost are
  stored separately in `usage_ledger` and `monthly_budget`.

## Free trial service on Render (no SILMA)

- Root directory: `experiments/gemini-direct-agent`, branch `feat/nabil-one-assistant`, plan Free.
- Build: `pip install -r requirements-render.txt` (no `silma-tts`/torch: too big for the free plan).
- Start: `uvicorn main:app --host 0.0.0.0 --port $PORT`
- Environment: `GEMINI_API_KEY`, `GEMINI_BILLING=free`, `NABIL_ADMIN_TOKEN`, `DATABASE_URL` (permanent PostgreSQL),
  `NABIL_DAILY_QUESTIONS`, `NABIL_AR_VOICE=browser`. Student accounts are created by the admin route into that database.
- No payment possible from the key: create `GEMINI_API_KEY` in Google AI Studio in a project with no billing account;
  when its free quota is used up Gemini refuses and Nabil says he is busy. The 25 $ cap in code is a second guard only.
- Arabic is spoken sentence by sentence with the phone's Arabic voice (Lebanese if the phone has one) until Nabil's own
  voice runs on a server; English `en-US` and French `fr-FR` browser voices are unchanged.
- Accounts, quotas and the usage ledger live in `DATABASE_URL`, so a restart or sleep of the free service changes nothing.
