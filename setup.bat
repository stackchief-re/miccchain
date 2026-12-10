@echo off
rem micchain - create the local environment (.venv) and install the requirements.
rem Installs into this folder only; the system Python is left untouched.
rem The plugins, the VB-Cable installer and the pip wheels are already in the
rem folder, so this works without a network connection (wheels\).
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
if exist "wheels\" (
    echo     Offline install from wheels\ ...
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --no-index --find-links wheels -r requirements.txt
    if errorlevel 1 (
        echo     wheels\ does not cover this Python - trying the network ...
        ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
    )
) else (
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
)
if errorlevel 1 (
    echo.
    echo Install failed. The folder needs wheels\ - committed with the
    echo repository - or an install done offline from another machine:
    echo     .venv\Scripts\python.exe -m pip install --no-index --find-links wheels -r requirements.txt
    pause
    exit /b 1
)

echo.
echo Done. The plugins are already in plugins\, the VB-Cable installer in cable\.
echo Start with run.bat
pause
exit /b 0
