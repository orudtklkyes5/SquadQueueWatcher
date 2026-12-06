@echo off
cd /d "%~dp0.."
"%~dp0..\venv\Scripts\python.exe" squad_queue_watcher.py
pause
