@echo off
setlocal
chcp 65001 > nul
title Digital Oscilloscope [Mock - 30 Workers]
pushd "%~dp0" || exit /b 1

".venv\Scripts\python.exe" -X utf8 main.py --mock --demo-30 %*
set "result=%errorlevel%"
popd

if not "%result%"=="0" (
    echo.
    echo Program exited with code %result%
    pause
)
exit /b %result%
