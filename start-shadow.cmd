@echo off
chcp 65001 >nul
title Shadow AI - Record and Run
cd /d "%~dp0vendor\record-and-run"

REM DeepSeek key: take it from the environment, otherwise read it from the user registry
REM (Explorer does not pick up setx changes until it restarts).
if not defined DEEPSEEK_API_KEY (
    for /f "tokens=2,*" %%A in ('reg query "HKCU\Environment" /v DEEPSEEK_API_KEY 2^>nul ^| findstr /i DEEPSEEK_API_KEY') do set "DEEPSEEK_API_KEY=%%B"
)
if not defined DEEPSEEK_API_KEY (
    echo [WARN] DEEPSEEK_API_KEY is not set.
    echo        Run:  setx DEEPSEEK_API_KEY "sk-..."   then reopen this window.
    echo.
)

py -3.11 -m app.cli

echo.
echo ============================================
echo Application exited with code %ERRORLEVEL%
echo ============================================
pause
