@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion

set "PROJECT_DIR=%~dp0"
cd /d "%PROJECT_DIR%"

if not exist ".venv\Scripts\python.exe" (
    echo [JobHunter] Creating virtual environment...
    python -m venv .venv
    call ".venv\Scripts\activate.bat"
    pip install -r requirements.txt
) else (
    call ".venv\Scripts\activate.bat"
)

echo.
echo ========================================================
echo   Job Hunter Agent running at: http://127.0.0.1:8085
echo ========================================================
echo.

start "" "http://127.0.0.1:8085"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8085 --reload
