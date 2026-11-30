@echo off
chcp 65001 > nul
title Digital Oscilloscope
cd /d "%~dp0"

.venv\Scripts\python.exe main.py

if errorlevel 1 (
    echo.
    echo Program exited with code %errorlevel%
    pause
)
