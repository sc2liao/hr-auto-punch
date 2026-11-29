@echo off
rem Runs the program from source (no .exe needed). First run installs the two small libraries.
setlocal
cd /d "%~dp0"

if not exist .venv\Scripts\pythonw.exe (
  where py >nul 2>nul
  if errorlevel 1 (set "PY=python") else (set "PY=py -3")
  %PY% -m venv .venv
  if errorlevel 1 goto :err
  .venv\Scripts\python.exe -m pip install -r requirements.txt
  if errorlevel 1 goto :err
)
start "" .venv\Scripts\pythonw.exe main.py
exit /b 0

:err
echo Could not set up Python. Install Python 3.9+ from python.org and try again.
pause
exit /b 1
