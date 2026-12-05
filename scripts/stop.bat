@echo off
REM Loomind 停止运行中的实例 (Task 46)
chcp 65001 >nul 2>&1

setlocal
set "PYTHON=%~dp0..\Python\pythoncore-3.14-64\python.exe"
if not exist "%PYTHON%" set "PYTHON=python"

cd /d "%~dp0.."
"%PYTHON%" -m src.application.launcher stop %*
set "RC=%errorlevel%"
if not "%RC%"=="0" (
  echo.
  echo [停止失败] 详情见上方；窗口保留以便查看。
  pause
)
exit /b %RC%
