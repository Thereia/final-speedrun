@echo off
cd /d "%~dp0"
where pwsh >nul 2>nul
if errorlevel 1 goto use_powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\dev.ps1"
goto done
:use_powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\dev.ps1"
:done
echo.
echo Services stopped.
pause
