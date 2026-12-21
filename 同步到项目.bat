@echo off
chcp 65001 >nul
cd /d "%~dp0"
python "%~dp0同步到项目.py"
echo.
pause >nul
