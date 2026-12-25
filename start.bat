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

rem Default: RPyC feedback service listens on all NICs, port 18864 (plaintext, no token; trusted LAN only).
rem Extra arguments are appended, so passing e.g. --rpyc-host 127.0.0.1 overrides these defaults.
".venv\Scripts\python.exe" -X utf8 main.py --rpyc-host 0.0.0.0 --rpyc-port 18864 %*
set "result=%errorlevel%"
popd

if not "%result%"=="0" (
    echo.
    echo Program exited with code %result%
    pause
)
exit /b %result%
