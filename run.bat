@echo off
rem Runs the program from source (no .exe needed). First run sets up a local .venv and installs two small libraries.
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\pythonw.exe" goto :launch

call find_python.bat
if not defined PYEXE goto :nopython

echo Setting up for the first run, please wait...
echo Using: %PYEXE%
if exist ".venv" rmdir /s /q ".venv"
%PYEXE% -m venv .venv
if errorlevel 1 goto :novenv
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :nopip

:launch
start "" ".venv\Scripts\pythonw.exe" main.py
exit /b 0

:nopython
echo.
echo Python 3.9 or newer (with tkinter) was not found on this PC.
echo  - If you just installed it: sign out of Windows and sign in again (or restart), then run this file again.
echo  - Otherwise install it, then run this file again:
echo        winget install -e --id Python.Python.3.12 --scope user
echo.
pause
exit /b 1

:novenv
echo.
echo Python was found but creating the local environment (.venv) failed. See the message above.
pause
exit /b 1

:nopip
echo.
echo Python is fine, but installing pystray and Pillow failed. See the message above.
echo This step needs internet access (a company proxy can block pip). Run this file again after fixing it.
pause
exit /b 1
