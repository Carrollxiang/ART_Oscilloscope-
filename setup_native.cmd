@echo off
cd /d "%~dp0"
set PYTHONUTF8=1
uv sync --python 3.11 --all-extras
if errorlevel 1 goto failed
uv pip install --python ".venv\Scripts\python.exe" --no-deps -e "..\DDSControl"
if errorlevel 1 goto failed
echo Native simulation environment is ready. Run start_simulation.cmd.
exit /b 0
:failed
echo Environment setup failed. Check that uv and the sibling DDSControl checkout exist.
pause
exit /b 1
