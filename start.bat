@echo off
setlocal
chcp 65001 > nul
title Digital Oscilloscope
pushd "%~dp0" || exit /b 1

if not exist ".venv\Scripts\python.exe" (
    echo.
    echo [ERROR] Python venv interpreter not found: .venv\Scripts\python.exe
    echo Create and install the project environment first:
    echo     python -m venv .venv
    echo     .venv\Scripts\python.exe -m pip install -e .
    echo.
    popd
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -X utf8 main.py %*
set "result=%errorlevel%"
popd

if not "%result%"=="0" (
    echo.
    echo Program exited with code %result%
    pause
)
exit /b %result%
