#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$ROOT/../.." && pwd)"

mkdir -p "$REPO_ROOT/.private"
export NABIL_AR_VOICE_REF_PATH="${NABIL_AR_VOICE_REF_PATH:-$REPO_ROOT/.private/nabil_voice_reference.wav}"

if [[ -z "${NABIL_VOICE_ADMIN_TOKEN:-}" ]]; then
  echo "WARNING: NABIL_VOICE_ADMIN_TOKEN is not set; reference upload will return HTTP 503."
fi
if [[ -z "${GEMINI_API_KEY:-}" ]]; then
  echo "WARNING: GEMINI_API_KEY is not set; chat responses will return HTTP 503."
  echo "The standalone SILMA voice test can still be used after installing the model and uploading a reference WAV."
fi

cd "$ROOT"
exec python -m uvicorn main:app --host 0.0.0.0 --port 8000
