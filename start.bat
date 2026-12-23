@echo off
title PhoneCam
cd /d "%~dp0"
call :setup || exit /b 1
".venv\Scripts\python.exe" app.py %*
if errorlevel 1 pause
exit /b

:setup
if not exist ".venv\Scripts\python.exe" (
  echo First run: setting up PhoneCam, this takes a minute...
  py -3 -m venv .venv 2>nul || python -m venv .venv || goto :nopython
)
if not exist ".venv\installed.txt" (
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || goto :fail
  echo ok> ".venv\installed.txt"
)
exit /b 0

:nopython
echo Python 3 is not installed. Get it from https://www.python.org/downloads/ and run this again.
pause
exit /b 1

:fail
echo Installing requirements failed. Check your internet connection and run this again.
pause
exit /b 1
