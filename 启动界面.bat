@echo off
cd /d "%~dp0"

where pythonw >nul 2>nul
if errorlevel 1 (
    echo.
    echo   [!] 没有找到 pythonw，请先安装 Python 3.10 或更高版本
    echo       安装时务必勾选 "Add python.exe to PATH"
    echo       下载地址：https://www.python.org/downloads/
    echo.
    pause
    exit /b 1
)

start "" pythonw "%~dp0app.py"
