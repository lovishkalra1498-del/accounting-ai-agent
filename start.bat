@echo off
cd /d %~dp0
call .venv\Scripts\activate
set PYTHONPATH=.
python -m streamlit run src\app.py
pause
