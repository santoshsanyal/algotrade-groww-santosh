#!/bin/bash
# One command to start everything: dashboard + live collector.
# Usage (from this folder):  ./start.sh
cd "$(dirname "$0")"
if [ -d .venv ]; then source .venv/bin/activate; fi
exec python -m streamlit run dashboard/app.py
