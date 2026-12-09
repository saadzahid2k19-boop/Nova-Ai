@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" prepare_github.py
pause
