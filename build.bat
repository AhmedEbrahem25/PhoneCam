@echo off
title PhoneCam - build
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -3 -m venv .venv 2>nul || python -m venv .venv || goto :nopython
)
echo Installing build tools...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt pyinstaller || goto :fail
echo ok> ".venv\installed.txt"

echo Building PhoneCam.exe...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --log-level WARN --windowed --name PhoneCam ^
  --icon assets\icon.ico --add-data "static;static" --add-data "assets;assets" ^
  --hidden-import pystray._win32 --exclude-module cv2 --exclude-module tkinter ^
  app.py || goto :fail

set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%ISCC%" (
  echo Building the installer...
  "%ISCC%" /Q installer.iss || goto :fail
  echo.
  echo Done: dist\PhoneCam-Setup.exe  ^(installer^)  and  dist\PhoneCam\PhoneCam.exe
) else (
  echo.
  echo Done: dist\PhoneCam\PhoneCam.exe
  echo Install Inno Setup 6 to also get dist\PhoneCam-Setup.exe.
)
if /i not "%~1"=="--no-pause" pause
exit /b 0

:nopython
echo Python 3 is not installed. Get it from https://www.python.org/downloads/ and run this again.
pause
exit /b 1

:fail
echo Build failed, see the messages above.
pause
exit /b 1
