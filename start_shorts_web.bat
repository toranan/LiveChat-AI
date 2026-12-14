@echo off
cd /d "%~dp0"
start "" http://127.0.0.1:8800
.venv-qwen\Scripts\python.exe scripts\highlights\shorts_web.py --port 8800
