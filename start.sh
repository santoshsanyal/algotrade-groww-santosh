#!/bin/bash
# One command to start everything: the dashboard (opens in your browser) + the background collector.
# Usage (from this folder):  ./start.sh
cd "$(dirname "$0")"
if [ -d .venv ]; then source .venv/bin/activate; fi
if ! python -c "import fastapi, uvicorn" 2>/dev/null; then
  echo "Installing the new dashboard's packages (one time) ..."
  python -m pip install -q -r requirements.txt || exit 1
fi
exec python -m webapp "$@"
