@echo off
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (
    echo Missing uv environment. Run setup_native.cmd first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m scope.simulation.pd_master
if errorlevel 1 pause
