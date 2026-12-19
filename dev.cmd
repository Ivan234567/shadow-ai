@echo off
chcp 65001 >nul
title Shadow AI - DEV
cd /d "%~dp0"

set "DEV_PY="
if defined SHADOW_PY set "DEV_PY=%SHADOW_PY%"
if not defined DEV_PY if exist "%~dp0.venv\Scripts\python.exe" set "DEV_PY=%~dp0.venv\Scripts\python.exe"
if not defined DEV_PY if exist "C:\ShadowAI\venv\Scripts\python.exe" set "DEV_PY=C:\ShadowAI\venv\Scripts\python.exe"

if defined DEV_PY (
    "%DEV_PY%" dev.py
) else (
    py -3.11 dev.py
)

echo.
echo ============================================
echo DEV exited with code %ERRORLEVEL%
echo ============================================
pause
