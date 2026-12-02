@echo off
rem One-click local start (SQLite + in-process cache, no PostgreSQL/Redis).
rem Real logic lives in scripts/local.py; this is only a convenience wrapper.
rem Keep this file ASCII-only with CRLF: cmd.exe reads .cmd line by line and
rem a UTF-8/Chinese or LF-only file breaks silently (window flashes and closes).
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 goto no_python

python "%~dp0scripts\local.py" %*
if errorlevel 1 (
  echo.
  echo Startup failed. See the messages above.
  pause
)
exit /b 0

:no_python
echo.
echo Python was not found.
echo Install it from https://www.python.org/downloads/ and tick
echo "Add python.exe to PATH" during setup, then run this again.
echo.
pause
exit /b 1
