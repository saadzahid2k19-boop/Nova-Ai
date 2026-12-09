@echo off
cd /d "%~dp0"
echo Testing Nova AI with about 30 questions. This takes a few minutes.
".venv\Scripts\python.exe" run_evals.py
pause
