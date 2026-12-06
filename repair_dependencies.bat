@echo off
setlocal
cd /d "%~dp0"
echo Installing PestPlantLab requirements using this Python installation...
python -m ensurepip --upgrade
python -m pip install --upgrade -r requirements.txt
if errorlevel 1 (
  echo.
  echo INSTALL FAILED. Check internet access and Python installation, then retry.
  pause
  exit /b 1
)
python -c "import openpyxl; print('Excel support ready:', openpyxl.__version__)"
if errorlevel 1 (
  echo Excel library verification failed. Try: python -m pip install --upgrade openpyxl
  pause
  exit /b 1
)
echo.
echo Dependencies are ready. Start the app using start_server.bat.
pause
