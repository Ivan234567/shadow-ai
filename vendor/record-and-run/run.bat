@echo off
REM ============================================
REM Record-and-Run - One-Click Launch
REM ============================================

REM Get the directory where this script is located
set "SCRIPT_DIR=%~dp0"

REM Check if conda is available
where conda >nul 2>nul
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] Conda not found!
    echo.
    echo Please run install.bat first.
    echo.
    pause
    exit /b 1
)

REM Activate conda environment and run
call conda activate recordnrun
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] Could not activate 'recordnrun' environment.
    echo.
    echo Please run install.bat first.
    echo.
    pause
    exit /b 1
)

REM Change to the script directory
cd /d "%SCRIPT_DIR%"

REM Launch CLI
python -m app.cli

REM Keep window open if there's an error
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [ERROR] Record-and-Run encountered an error.
    echo.
    pause
)
