@echo off
setlocal
chcp 65001 > nul
title PowerMonitor Simulator [AtomPilot]
pushd "%~dp0" || exit /b 1

if not exist ".venv\Scripts\python.exe" (
    echo.
    echo [ERROR] Python venv interpreter not found: .venv\Scripts\python.exe
    echo Install the project environment before starting the simulator.
    echo.
    popd
    pause
    exit /b 1
)

rem Extra arguments can override the default port or select a fault mode.
".venv\Scripts\python.exe" -X utf8 -m scripts.power_monitor_sim --port 18865 %*
set "result=%errorlevel%"
popd

if not "%result%"=="0" (
    echo.
    echo Simulator exited with code %result%
    pause
)
exit /b %result%
