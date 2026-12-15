@echo off
rem nginx-view reload (Windows) = nginx -s reload: rebuild config snapshot, keep connections.
setlocal
cd /d "%~dp0"

set "PY="
for %%S in ("py -3.13" "py -3.12" "py -3.11" "py -3" "python" "python3") do call :try %%~S

if not defined PY (
  echo [x] Python 3.11+ not found; cannot send reload.
  pause
  exit /b 1
)

%PY% "%~dp0scripts\ctl.py" reload %*
set "CODE=%ERRORLEVEL%"
if not "%CODE%"=="0" (
  echo.
  echo [x] exited with code %CODE%
  pause
)
exit /b %CODE%

:try
if defined PY exit /b 0
%* -c "import sys;raise SystemExit(0 if sys.version_info>=(3,11) else 1)" >nul 2>nul
if errorlevel 1 exit /b 0
set "PY=%*"
exit /b 0
