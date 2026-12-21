@echo off
cd /d "%~dp0"
echo Dang xu ly hang cho ho so va gui email ket qua...
.venv\Scripts\python.exe process_queue.py
pause
