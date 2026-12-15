@echo off
rem nginx-view launcher (Windows). All real logic lives in scripts\boot.py,
rem so this file stays ASCII-only and never breaks on codepages.
setlocal
cd /d "%~dp0"

set "PY="
for %%S in ("py -3.13" "py -3.12" "py -3.11" "py -3" "python" "python3") do call :try %%~S

if not defined PY (
  echo [x] Python 3.11+ not found.
  echo     Options:
  echo       1. Install Python 3.11/3.12/3.13 from python.org and re-run start.bat
  echo       2. Use the packaged binary: dist\nginx-view.exe --port 8000
  echo       3. Use Docker: docker compose up -d
  echo     Run "python scripts\boot.py --doctor" for a detailed report.
  pause
  exit /b 1
)

%PY% "%~dp0scripts\ctl.py" start %*
set "CODE=%ERRORLEVEL%"
if not "%CODE%"=="0" (
  echo.
  echo [x] exited with code %CODE%
  echo     - already running? use reload.bat / stop.bat
  echo     - port busy? try: start.bat --port 8080
  echo     - deps missing? python scripts\vendor.py --platform current
  echo     - details: python scripts\boot.py --doctor
  pause
)
exit /b %CODE%

:try
if defined PY exit /b 0
%* -c "import sys;raise SystemExit(0 if sys.version_info>=(3,11) else 1)" >nul 2>nul
if errorlevel 1 exit /b 0
set "PY=%*"
exit /b 0
