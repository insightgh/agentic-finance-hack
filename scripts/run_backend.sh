#!/usr/bin/env bash
# Runs the Rewind API on :8000 (single worker: Cognee's embedded stores hold in-process locks).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/backend"
exec "$ROOT/.venv/bin/uvicorn" app.main:app --host 127.0.0.1 --port "${BACKEND_PORT:-8000}" --workers 1
