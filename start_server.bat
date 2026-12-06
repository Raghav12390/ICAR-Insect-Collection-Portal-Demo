@echo off
setlocal
 title Pest and Plant Image Database - SERVER
cd /d "%~dp0"

 echo.
 echo ============================================================
 echo  PestPlantLab - checking required Python packages
 echo ============================================================

rem Use the SAME Python interpreter to install packages and run app.py.
python -m pip --version >nul 2>&1
if errorlevel 1 (
    echo Python pip is not available. Trying to enable pip...
    python -m ensurepip --upgrade
    if errorlevel 1 (
        echo.
        echo ERROR: Could not enable pip for this Python installation.
        echo Please install Python with the pip option enabled.
        pause
        exit /b 1
    )
)

rem Install all declared dependencies every time; pip skips packages already installed.
python -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
    echo.
    echo ERROR: Required packages could not be installed.
    echo Check your internet connection, then run this file again.
    echo Your database and photographs have not been changed.
    pause
    exit /b 1
)

rem Explicitly verify the Excel library before starting the web app.
python -c "import flask, waitress, segno, openpyxl; print('All required packages are ready. openpyxl', openpyxl.__version__)"
if errorlevel 1 (
    echo.
    echo ERROR: Excel support is still unavailable.
    echo Run: python -m pip install --upgrade openpyxl
    pause
    exit /b 1
)

echo.
echo ============================================================
echo  Pest ^& Plant Image Database is starting...
echo  Do not close this window while using the database.
echo ============================================================
python app.py
if errorlevel 1 (
    echo.
    echo The server stopped because of an error. See logs\error.log if available.
    pause
)
endlocal
