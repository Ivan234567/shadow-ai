@echo off
REM ============================================
REM Record-and-Run - Complete Installation
REM Handles systems with no Python/Conda
REM ============================================

echo.
echo ============================================
echo    Record-and-Run Installation Wizard
echo ============================================
echo.
echo This installer will set up everything you need.
echo Please wait...
echo.

REM ============================================
REM Step 1: Check for Conda
REM ============================================
echo [Step 1/4] Checking for Conda installation...

where conda >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    echo Conda found!
    goto :install_app
)

echo Conda not found on your system.
echo.

REM ============================================
REM Step 2: Offer to Install Miniconda
REM ============================================
echo ============================================
echo    Conda Installation Required
echo ============================================
echo.
echo Record-and-Run requires Conda (a Python package manager).
echo.
echo Would you like to install Miniconda now?
echo This will download and install Miniconda (approx. 80MB)
echo.
choice /C YN /M "Install Miniconda automatically"

if %ERRORLEVEL% EQU 2 (
    echo.
    echo Installation cancelled.
    echo.
    echo To install manually:
    echo 1. Download Miniconda from: https://docs.conda.io/en/latest/miniconda.html
    echo 2. Install it
    echo 3. Run this install.bat again
    echo.
    pause
    exit /b 1
)

REM ============================================
REM Step 3: Download and Install Miniconda
REM ============================================
echo.
echo [Step 2/4] Downloading Miniconda installer...
echo Please wait, this may take a few minutes...
echo.

set "MINICONDA_URL=https://repo.anaconda.com/miniconda/Miniconda3-latest-Windows-x86_64.exe"
set "INSTALLER=%TEMP%\miniconda_installer.exe"

REM Download using PowerShell
powershell -Command "& {[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri '%MINICONDA_URL%' -OutFile '%INSTALLER%'}"

if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] Failed to download Miniconda installer.
    echo Please check your internet connection and try again.
    echo.
    pause
    exit /b 1
)

echo Download complete!
echo.
echo [Step 3/4] Installing Miniconda...
echo.
echo IMPORTANT: During installation:
echo - Accept the license agreement
echo - Install for "Just Me" (recommended)
echo - Add Miniconda to PATH when asked
echo.
pause

REM Run installer
start /wait "" "%INSTALLER%" /InstallationType=JustMe /AddToPath=1 /RegisterPython=0 /S /D=%UserProfile%\Miniconda3

if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] Miniconda installation failed.
    echo.
    pause
    exit /b 1
)

echo Miniconda installed successfully!
echo.

REM Clean up installer
del "%INSTALLER%"

REM Add conda to PATH for this session
set "PATH=%UserProfile%\Miniconda3;%UserProfile%\Miniconda3\Scripts;%UserProfile%\Miniconda3\Library\bin;%PATH%"

REM Initialize conda for cmd
call "%UserProfile%\Miniconda3\Scripts\conda.exe" init cmd.exe >nul 2>nul

echo.
echo ============================================
echo Please close this window and run install.bat again
echo to complete installation.
echo ============================================
echo.
pause
exit /b 0

REM ============================================
REM Step 4: Install Record-and-Run
REM ============================================
:install_app

echo.
echo [Step 4/4] Setting up Record-and-Run environment...

REM Check if recordnrun environment exists
conda env list 2>nul | findstr /C:"recordnrun" >nul 2>nul
if %ERRORLEVEL% NEQ 0 (
    echo Creating conda environment 'recordnrun' with Python 3.10...
    call conda create -n recordnrun python=3.10 -y
    if %ERRORLEVEL% NEQ 0 (
        echo [ERROR] Failed to create conda environment
        pause
        exit /b 1
    )
) else (
    echo Environment 'recordnrun' already exists.
)

echo.
echo Activating environment...
call conda activate recordnrun
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] Failed to activate environment
    pause
    exit /b 1
)

echo.
echo Installing core dependencies...
echo This may take a few minutes - please be patient.
echo.
call pip install -e . --progress-bar on
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] Failed to install core dependencies
    pause
    exit /b 1
)

echo.
echo Installing CLI application...
echo.
pushd app
call pip install -e . --progress-bar on
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] Failed to install CLI
    popd
    pause
    exit /b 1
)
popd

echo.
echo Creating data directory...
if not exist "data" mkdir data

echo.
echo ============================================
echo    Installation Complete!
echo ============================================
echo.
echo Record-and-Run is now ready to use!
echo.
echo Next step: Double-click 'run.bat' to launch
echo.
echo ============================================
pause
