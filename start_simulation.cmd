@echo off
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (
  echo Missing uv environment. Run setup_native.cmd first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -c "from devices.generators.adiclockevals.control_service.native import DdsWindow" >nul 2>&1
if errorlevel 1 (
  echo Missing DDSControl native integration. Run setup_native.cmd first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m scope.simulation.native
if errorlevel 1 pause
