@echo off
title OBS Auto-Broadcast + MCP Setup
cd /d "%~dp0"

where python >nul 2>nul
if %errorlevel% neq 0 (
    echo Python was not found in PATH!
    echo Please install Python 3.11 or 3.12 (64-bit) from https://www.python.org/downloads/windows/
    echo and check "Add Python to PATH".
    pause
    exit /b 1
)

python setup_obs.py
echo.
pause
