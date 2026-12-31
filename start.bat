@echo off
cd /d %~dp0
call .venv\Scripts\activate
set PYTHONPATH=.
set MIRA_LOCAL_CALL=1
python -m streamlit run src\app.py
pause
