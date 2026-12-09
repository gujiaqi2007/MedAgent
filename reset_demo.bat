@echo off
setlocal
cd /d "%~dp0"

echo ============================================================
echo   Reset MedAgent demo data
echo   This deletes data\medagent.db and rebuilds the 18-month
echo   demo database (accounts, metrics, events, memories).
echo ============================================================
echo.
choice /c YN /n /m "Continue? [Y/N] "
if errorlevel 2 goto cancel

if exist "data\medagent.db" del /q /f "data\medagent.db"
if exist "data\medagent.db-wal" del /q /f "data\medagent.db-wal"
if exist "data\medagent.db-shm" del /q /f "data\medagent.db-shm"

echo.
echo Demo database removed. Starting MedAgent to rebuild it ...
echo.
call "%~dp0start_demo.bat" %1
exit /b 0

:cancel
echo Cancelled.
pause
