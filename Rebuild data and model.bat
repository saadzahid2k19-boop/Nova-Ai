@echo off
cd /d "%~dp0"
echo Rebuilding the demand table, model and waste test (takes a few minutes)
".venv\Scripts\python.exe" prepare_data.py
pause
