#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

if [ -z "${VIRTUAL_ENV:-}" ] && [ -f "venv/bin/activate" ]; then
  # shellcheck disable=SC1091
  . "venv/bin/activate"
fi

exec python -m uvicorn src.ghsci.api.server:app \
  --host 0.0.0.0 \
  --port 8000 \
  --reload \
  --lifespan on \
  --timeout-keep-alive 2 \
  --timeout-graceful-shutdown 10
