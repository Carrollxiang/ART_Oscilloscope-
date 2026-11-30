@echo off
REM 激活虚拟环境
cd /d "%~dp0"
call .venv\Scripts\activate.bat
echo 虚拟环境已激活 (uv / Python 3.11)
echo 使用 'deactivate' 退出虚拟环境
