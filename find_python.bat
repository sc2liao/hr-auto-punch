@echo off
rem Finds a working Python 3.9+ that has tkinter. Sets PYEXE to the command to use, or leaves it empty.
rem It really runs each candidate, so the Microsoft Store "python" placeholder is rejected.
set "PYEXE="
call :try_cmd "py -3"
if not defined PYEXE call :try_cmd "python"
if not defined PYEXE call :try_cmd "python3"
if not defined PYEXE for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if not defined PYEXE call :try_path "%%D\python.exe"
if not defined PYEXE for /d %%D in ("%ProgramFiles%\Python3*") do if not defined PYEXE call :try_path "%%D\python.exe"
if not defined PYEXE for /d %%D in ("%ProgramFiles(x86)%\Python3*") do if not defined PYEXE call :try_path "%%D\python.exe"
exit /b 0

:try_cmd
%~1 -c "import sys, tkinter; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul
if not errorlevel 1 set "PYEXE=%~1"
exit /b 0

:try_path
if not exist "%~1" exit /b 0
"%~1" -c "import sys, tkinter; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul
if not errorlevel 1 set "PYEXE="%~1""
exit /b 0
