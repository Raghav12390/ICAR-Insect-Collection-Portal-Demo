@echo off
rem Run this ONCE on the lab PC. It makes the server start automatically
rem every time this user logs in to Windows, and stops the PC from sleeping.
cd /d "%~dp0"
set "STARTUP=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
(
echo @echo off
echo cd /d "%~dp0"
echo start "" /min "%~dp0start_server.bat"
) > "%STARTUP%\PestDB_autostart.bat"
powercfg -change -standby-timeout-ac 0
powercfg -change -hibernate-timeout-ac 0
echo.
echo Done. The server will now start automatically when you log in.
echo Sleep is turned off while plugged in.
pause
