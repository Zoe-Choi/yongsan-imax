@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist .venv\Scripts\python.exe (
  .venv\Scripts\python.exe -c "import sys; sys.exit(sys.version_info[:2] < (3, 15))" || (echo Old Python venv found, recreating with 3.15 & rmdir /s /q .venv)
)
if not exist .venv\Scripts\python.exe (
  py -3.15 -m venv .venv || (echo Python 3.15 is required: https://www.python.org/downloads/ & pause & exit /b 1)
)
.venv\Scripts\python.exe -c "import selenium, tzdata" 2>nul || .venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe start.py
pause
