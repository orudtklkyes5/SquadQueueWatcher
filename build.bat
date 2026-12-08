@echo off
REM ============================================================
REM  SquadQueueWatcher build script (v1.0.6)
REM  Produces dist\SquadQueueWatcher\SquadQueueWatcher.exe
REM  Run this file in the project root (or Release\).
REM ============================================================
setlocal
cd /d "%~dp0"
chcp 65001 >nul 2>nul

set "PY="
if exist "venv\Scripts\python.exe" set "PY=venv\Scripts\python.exe"
if not defined PY if exist "..\venv\Scripts\python.exe" set "PY=..\venv\Scripts\python.exe"
if not defined PY (
    echo [ERROR] venv not found. Create it first:
    echo         python -m venv venv
    echo         venv\Scripts\python -m pip install -r requirements.txt -r requirements-dev.txt
    pause
    exit /b 1
)

echo [1/3] PyInstaller build...
"%PY%" -m PyInstaller ^
    --noconfirm --clean --onedir --windowed ^
    --name SquadQueueWatcher ^
    --collect-all rapidocr ^
    --collect-all customtkinter ^
    --paths "tools" ^
    --hidden-import find_area ^
    --add-data "config.json;." ^
    app.py
if errorlevel 1 (
    echo [ERROR] PyInstaller failed.
    pause
    exit /b 1
)

echo [2/3] Post-process...
if exist "dist\SquadQueueWatcher\_internal\config.json" del /q "dist\SquadQueueWatcher\_internal\config.json"
if exist "dist\SquadQueueWatcher\config.json" del /q "dist\SquadQueueWatcher\config.json"
if exist "assets" xcopy "assets" "dist\SquadQueueWatcher\assets" /E /I /Y >nul

echo [3/3] Done.
echo Output: %CD%\dist\SquadQueueWatcher\SquadQueueWatcher.exe
pause
endlocal