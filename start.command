#!/bin/bash
cd "$(dirname "$0")"
source .venv/bin/activate
MIRA_LOCAL_CALL=1 PYTHONPATH=. python -m streamlit run src/app.py
