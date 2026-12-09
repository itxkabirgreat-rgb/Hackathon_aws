@echo off
REM One-click launcher for Trackify on Windows. Double-click this file.
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo Python is not installed. Install Python 3.11+ from https://www.python.org/downloads/
    echo During install, tick "Add Python to PATH". Then run this file again.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment...
    python -m venv .venv || goto :error
)

echo Installing dependencies (first run takes a minute)...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || goto :error

if not exist ".env" copy ".env.example" ".env" >nul

echo Preparing database...
".venv\Scripts\python.exe" manage.py migrate --noinput || goto :error

echo.
echo ============ DEMO LOGINS (new passwords each launch) ============
".venv\Scripts\python.exe" manage.py seed_demo || goto :error
echo =================================================================
echo.
echo Opening http://127.0.0.1:8000/  (refresh the page if it is blank)
echo Close this window to stop the server.
start "" http://127.0.0.1:8000/
".venv\Scripts\python.exe" manage.py runserver 127.0.0.1:8000
pause
exit /b 0

:error
echo.
echo Something failed. Copy the error above and send it over.
pause
exit /b 1
