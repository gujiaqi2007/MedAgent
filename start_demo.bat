@echo off
setlocal EnableExtensions
cd /d "%~dp0"

rem ============================================================
rem  MedAgent one-click demo launcher (Windows)
rem  Usage:  double-click, or  start_demo.bat 8001
rem ============================================================

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PIP_DISABLE_PIP_VERSION_CHECK=1"

if not "%~1"=="" set "MEDAGENT_PORT=%~1"
if "%MEDAGENT_PORT%"=="" set "MEDAGENT_PORT=8000"

rem ---- 1) use existing .venv if it already has the dependencies ----
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import starlette, uvicorn" >nul 2>nul
    if not errorlevel 1 (
        set "VENV_PY=.venv\Scripts\python.exe"
        goto run
    )
    set "VENV_PY=.venv\Scripts\python.exe"
    goto install
)

rem ---- 2) find a Python 3.10+ interpreter ----
set "PY=python"
where python >nul 2>nul
if errorlevel 1 (
    where py >nul 2>nul
    if errorlevel 1 goto no_python
    set "PY=py -3"
)

%PY% -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
if errorlevel 1 goto old_python

echo [1/3] Creating local virtual environment .venv ...
%PY% -m venv ".venv"
if errorlevel 1 goto venv_failed
set "VENV_PY=.venv\Scripts\python.exe"

:install
echo [2/3] Installing dependencies (first run only) ...
"%VENV_PY%" -m pip install -r requirements.txt
if errorlevel 1 (
    echo      Retrying with the Tsinghua mirror ...
    "%VENV_PY%" -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
    if errorlevel 1 goto pip_failed
)
"%VENV_PY%" -c "import starlette, uvicorn" >nul 2>nul
if errorlevel 1 goto pip_failed

:run
echo.
echo ============================================================
echo   MedAgent demo is starting
echo   URL: http://127.0.0.1:%MEDAGENT_PORT%
echo   Login: zhang / zhangson / lidoctor   password: 123456
echo   Keep this window open. Close it (or Ctrl+C) to stop.
echo ============================================================
echo.
"%VENV_PY%" -m app.main
if errorlevel 1 goto run_failed
goto end

:no_python
echo.
echo [ERROR] Python was not found.
echo         Install Python 3.10+ from https://www.python.org/downloads/
echo         and tick "Add python.exe to PATH" during installation.
goto pause_end

:old_python
echo.
echo [ERROR] Python 3.10 or newer is required.
echo         Current version:
%PY% --version
goto pause_end

:venv_failed
echo.
echo [ERROR] Could not create .venv.
echo         Try running this file as administrator, or run manually:
echo         python -m venv .venv
goto pause_end

:pip_failed
echo.
echo [ERROR] Dependency installation failed.
echo         If the network is restricted, try the mirror manually:
echo         .venv\Scripts\python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
goto pause_end

:run_failed
echo.
echo [ERROR] MedAgent exited with an error. Check the messages above.
pause_end:
pause

:end
