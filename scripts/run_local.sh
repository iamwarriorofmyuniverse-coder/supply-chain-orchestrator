#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [ ! -d ".venv" ]; then
  python3 -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -r requirements.txt
fi

if [ ! -s "data/enterprise.db" ]; then
  .venv/bin/python scripts/seed_db.py
fi

cd "$ROOT_DIR/frontend"
if [ ! -d "node_modules" ]; then
  npm ci
fi
if [ ! -d ".next" ]; then
  npm run build
fi

cd "$ROOT_DIR"
BACKEND_PORT="${BACKEND_PORT:-8000}"
FRONTEND_PORT="${FRONTEND_PORT:-3000}"

.venv/bin/uvicorn api.main:app --host 127.0.0.1 --port "$BACKEND_PORT" &
BACKEND_PID=$!

cleanup() {
  kill "$BACKEND_PID" >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

for _ in $(seq 1 30); do
  if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:${BACKEND_PORT}/health', timeout=1)" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

cd "$ROOT_DIR/frontend"
export BACKEND_INTERNAL_URL="http://127.0.0.1:${BACKEND_PORT}"
npm run start -- -H 127.0.0.1 -p "$FRONTEND_PORT"
