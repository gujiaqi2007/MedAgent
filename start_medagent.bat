@echo off
setlocal
cd /d "%~dp0"

rem ---- select interpreter: bundled venv first, then system python ----
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

rem ---- optional port argument: start_medagent.bat 8001 ----
if not "%~1"=="" set "MEDAGENT_PORT=%~1"

if "%MEDAGENT_PORT%"=="" set "MEDAGENT_PORT=8000"

echo ============================================
echo   Health Guardian MedAgent
echo   URL: http://127.0.0.1:%MEDAGENT_PORT%
echo   Close this window (or Ctrl+C) to stop.
echo ============================================
echo.

"%PY%" -m app.main

if errorlevel 1 (
  echo.
  echo [ERROR] MedAgent exited unexpectedly. Check the messages above.
  pause
)
