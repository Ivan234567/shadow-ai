@echo off
chcp 65001 >nul
title Shadow AI - server
cd /d "%~dp0"

REM DeepSeek key: environment first, otherwise the user registry value.
if not defined DEEPSEEK_API_KEY (
    for /f "tokens=2,*" %%A in ('reg query "HKCU\Environment" /v DEEPSEEK_API_KEY 2^>nul ^| findstr /i DEEPSEEK_API_KEY') do set "DEEPSEEK_API_KEY=%%B"
)
if not defined DEEPSEEK_API_KEY (
    echo [WARN] DEEPSEEK_API_KEY is not set - generation and execution will fail.
    echo        Run:  setx DEEPSEEK_API_KEY "sk-..."   and reopen this window.
    echo.
)

echo Starting Shadow AI on http://127.0.0.1:8765
echo Browser will open in a second. Close this window to stop the server.
echo.

start "" /b cmd /c "timeout /t 2 >nul & start "" http://127.0.0.1:8765"
py -3.11 -u web\server.py --port 8765 --auth on

echo.
echo ============================================
echo Server stopped with code %ERRORLEVEL%
echo ============================================
pause
