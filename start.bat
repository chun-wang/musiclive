@echo off
setlocal
cd /d "%~dp0"

set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
if not defined PORT set "PORT=5000"

set "PY="
where python >nul 2>nul
if not errorlevel 1 set "PY=python"
if not defined PY (
    where py >nul 2>nul
    if not errorlevel 1 set "PY=py -3"
)
if not defined PY (
    echo [ERROR] Python 3 not found in PATH. Please install Python and retry.
    pause
    exit /b 1
)

%PY% -c "import flask, musicdl, requests, mutagen" >nul 2>nul
if errorlevel 1 (
    echo [INFO] Missing dependencies, installing from requirements.txt ...
    %PY% -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Failed to install dependencies.
        pause
        exit /b 1
    )
)

echo.
echo Starting Soundtrack at http://127.0.0.1:%PORT%
echo Press Ctrl+C to stop.
echo.
%PY% app.py
if errorlevel 1 (
    echo.
    echo [ERROR] Server exited with an error.
    pause
    exit /b 1
)
endlocal
