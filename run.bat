@echo off
rem micchain - graphical interface.
rem Everything stays local in this folder: .venv, plugins, logs, config.json.
chcp 65001 >nul
setlocal
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [Error] No .venv folder here.
    echo Run setup.bat - it creates the environment and installs the requirements.
    pause
    exit /b 1
)

start "" ".venv\Scripts\pythonw.exe" "gui.py"
exit /b 0