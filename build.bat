@echo off
rem Builds the portable program:  dist\HRAutoPunch\HRAutoPunch.exe  and  dist\HRAutoPunch-portable.zip
rem Needs Python 3.9+ for Windows (python.org). Run this file by double-clicking it.
setlocal
cd /d "%~dp0"

call find_python.bat
if not defined PYEXE goto :nopython

%PYEXE% -m venv .venv
if errorlevel 1 goto :err
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt pyinstaller
if errorlevel 1 goto :err

pyinstaller --noconfirm --clean --windowed --name HRAutoPunch --hidden-import pystray._win32 main.py
if errorlevel 1 goto :err

copy /y README.md dist\HRAutoPunch\ >nul
powershell -NoProfile -Command "Compress-Archive -Path 'dist\HRAutoPunch\*' -DestinationPath 'dist\HRAutoPunch-portable.zip' -Force"
echo.
echo Done.
echo   Program : dist\HRAutoPunch\HRAutoPunch.exe
echo   Download: dist\HRAutoPunch-portable.zip  (unzip anywhere and run HRAutoPunch.exe)
exit /b 0

:nopython
echo.
echo Python 3.9 or newer (with tkinter) was not found. Install it (winget install -e --id Python.Python.3.12 --scope user),
echo sign out and in again, then run this file again.
pause
exit /b 1

:err
echo.
echo Build failed. See the messages above.
pause
exit /b 1
