#!/bin/bash
# One command to start everything: the dashboard (opens in your browser) + the background collector.
# Usage (from this folder):  ./start.sh            (first run creates .venv and installs the packages)
cd "$(dirname "$0")" || exit 1
if [ ! -d .venv ]; then
  PY=$(command -v python3 || command -v python)
  if [ -z "$PY" ]; then echo "Python 3 is not installed. Install it from https://www.python.org/downloads/"; exit 1; fi
  echo "Creating a virtual environment in .venv (one time) ..."
  "$PY" -m venv .venv || exit 1
fi
source .venv/bin/activate
if ! python -c "import fastapi, uvicorn, growwapi, pandas, yaml, segno" 2>/dev/null; then
  echo "Installing the required packages (one time) ..."
  python -m pip install -q --upgrade pip >/dev/null 2>&1
  python -m pip install -q -r requirements.txt || exit 1
fi
exec python -m webapp "$@"
