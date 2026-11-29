@echo off
rem micchain - create the local environment (.venv) and install the requirements.
rem Installs into this folder only; the system Python is left untouched.
chcp 65001 >nul
setlocal
set "PYTHONUTF8=1"
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo Python 3.10+ was not found in PATH.
    echo Install Python from python.org ^(tick "Add python.exe to PATH"^) and retry.
    pause
    exit /b 1
)

python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"
if errorlevel 1 (
    echo Python 3.10 or newer is required. This machine has:
    python --version
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/2] Creating .venv ...
    python -m venv .venv
    if errorlevel 1 (
        echo Could not create the environment.
        pause
        exit /b 1
    )
)

echo [2/2] Installing requirements ...
if exist "requirements.txt" (
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
) else (
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check minihost pystray pillow pycaw
)
if errorlevel 1 (
    echo.
    echo Install failed. If a "wheels" folder exists, try offline:
    echo     .venv\Scripts\python.exe -m pip install --no-index --find-links wheels -r requirements.txt
    pause
    exit /b 1
)

echo.
echo Done. Start with run.bat
pause
exit /b 0