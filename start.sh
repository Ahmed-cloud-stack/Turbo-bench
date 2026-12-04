#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 is required." >&2
  exit 1
fi

if [ ! -d ".venv" ]; then
  echo "[start.sh] Creating Python virtual environment in .venv..."
  python3 -m venv .venv
fi

# shellcheck disable=SC1091
source .venv/bin/activate

echo "[start.sh] Installing Python dependencies..."
python -m pip install --upgrade pip --quiet
pip install -r requirements.txt --quiet

if [ ! -f ".env" ] && [ -f ".env.example" ]; then
  cp .env.example .env
  echo "[start.sh] Created .env from .env.example (configure API keys in the Control Room UI)."
elif [ ! -f ".env" ]; then
  touch .env
fi

mkdir -p data scratch tasks exports

echo "[start.sh] Launching 24/7 Autopilot Harbor Task-Creator Factory at http://localhost:8000"
exec uvicorn app:app --host 0.0.0.0 --port 8000
