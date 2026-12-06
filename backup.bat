@echo off
setlocal
cd /d "%~dp0"
rem Usage:  backup.bat            (backs up into the backups folder)
rem         backup.bat D:\PestBackup   (backs up to another drive)
python backup.py %*
if errorlevel 1 ( echo. & echo BACKUP FAILED & pause & exit /b 1 )
if "%1"=="" pause
