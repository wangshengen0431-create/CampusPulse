@echo off
cd /d "%~dp0"
echo [CampusPulse 校园脉冲] Starting FastAPI server on http://127.0.0.1:8001 ...
start "" http://127.0.0.1:8001
python main.py
pause
