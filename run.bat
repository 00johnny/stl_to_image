@echo off
rem Start the web app on Windows: finds Python, then run.py does the rest.
setlocal
cd /d "%~dp0"

rem Each candidate is actually run, because "python" can be a Microsoft Store
rem placeholder that exists but does not work.
set "CHECK=import sys; sys.exit(sys.version_info[:2] < (3, 9))"
set "PYTHON="
py -3 -c "%CHECK%" >nul 2>&1 && set "PYTHON=py -3"
if not defined PYTHON python -c "%CHECK%" >nul 2>&1 && set "PYTHON=python"
if not defined PYTHON python3 -c "%CHECK%" >nul 2>&1 && set "PYTHON=python3"

if not defined PYTHON (
    echo ERROR: Python 3.9 or newer was not found.
    echo Install it from https://www.python.org/downloads/ and run this again.
    pause
    exit /b 1
)

%PYTHON% run.py
rem Keep the window open on failure so the message can be read.
if errorlevel 1 pause
