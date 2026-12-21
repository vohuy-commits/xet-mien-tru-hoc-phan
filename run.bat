@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\streamlit.exe" (
    echo Creating Python virtual environment and installing dependencies...
    python -m venv .venv
    .venv\Scripts\pip install -r requirements.txt
)
echo Starting Streamlit app...
.venv\Scripts\streamlit.exe run app.py
pause
