@echo off
rem Run ONCE on the lab PC. Creates a Windows scheduled task that backs up every night at 2:00 AM.
rem To back up to another drive, edit run_backup_silent.bat and change "python backup.py" to  python backup.py "D:\PestBackup"
cd /d "%~dp0"
schtasks /Create /F /SC DAILY /ST 02:00 /TN "PestPlantLab nightly backup" /TR "\"%~dp0run_backup_silent.bat\""
if errorlevel 1 ( echo Could not create the task. Try right-click, then Run as administrator. ) else ( echo Done. A backup will run every night at 2:00 AM. )
pause
