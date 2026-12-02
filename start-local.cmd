@echo off
rem 双击即用：本地形态（SQLite + 内存缓存），不装 PostgreSQL、不装 Redis。
rem 真正的逻辑在 scripts/local.py —— 想用命令行就 `python scripts/local.py`。
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo.
  echo   没找到 Python。去 https://www.python.org/downloads/ 装一个，
  echo   安装时记得勾选 "Add python.exe to PATH"。
  echo.
  pause
  exit /b 1
)

python "%~dp0scripts\local.py" %*
set EXITCODE=%ERRORLEVEL%
if not "%EXITCODE%"=="0" (
  echo.
  echo   启动失败，退出码 %EXITCODE%。上面有原因。
  pause
)
