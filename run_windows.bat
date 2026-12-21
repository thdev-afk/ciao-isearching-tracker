@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo Creating a 64-bit Python 3.12 virtual environment...
  py -3.12 -m venv .venv
  if errorlevel 1 (
    echo Python 3.12 was not found. Install 64-bit Python 3.12 and try again.
    pause
    exit /b 1
  )
)

set "PYTHON=.venv\Scripts\python.exe"
rem Select only the Windows OpenCV camera backend before Kivy starts.
set "KIVY_CAMERA=opencv"
"%PYTHON%" -c "import kivy, bleak" >nul 2>nul
if errorlevel 1 (
  echo Installing Ciao Tracker dependencies for the first run...
  "%PYTHON%" -m pip install --upgrade pip wheel
  "%PYTHON%" -m pip install -r requirements.txt
  if errorlevel 1 (
    echo Dependency installation failed. Check the messages above.
    pause
    exit /b 1
  )
)

rem Existing V1/V1.1 virtual environments may not include OpenCV yet.
"%PYTHON%" -c "import cv2" >nul 2>nul
if errorlevel 1 (
  echo Installing Windows camera support (OpenCV)...
  "%PYTHON%" -m pip install "opencv-python>=4.9,<5"
  if errorlevel 1 (
    echo WARNING: OpenCV could not be installed. Bluetooth tracking will still work, but camera preview will be unavailable.
  )
)

"%PYTHON%" main.py
if errorlevel 1 pause
endlocal
