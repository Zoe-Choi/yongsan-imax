@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (echo Run start.bat once first. & pause & exit /b 1)
set PYTHONIOENCODING=utf-8
.venv\Scripts\python.exe configure.py
pause
