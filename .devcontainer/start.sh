#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

mkdir -p logs data
if [ ! -s "data/enterprise.db" ]; then
  .venv/bin/python scripts/seed_db.py
fi

if ! python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=1)" >/dev/null 2>&1; then
  nohup .venv/bin/uvicorn api.main:app --host 127.0.0.1 --port 8000 \
    </dev/null >logs/backend.log 2>&1 &
  for _ in $(seq 1 30); do
    if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=1)" >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done
fi

if ! python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:3000', timeout=1)" >/dev/null 2>&1; then
  cd "$ROOT_DIR/frontend"
  export BACKEND_INTERNAL_URL="http://127.0.0.1:8000"
  nohup npm run start -- -H 0.0.0.0 -p 3000 \
    </dev/null >"$ROOT_DIR/logs/frontend.log" 2>&1 &
  for _ in $(seq 1 20); do
    if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:3000', timeout=1)" >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done
fi
