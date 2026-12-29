@echo off
rem Starts the bot at every sign-in, without a window. Undo: autostart.cmd -Remove
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0autostart.ps1" %*
set "RC=%ERRORLEVEL%"
echo "%cmdcmdline%" | findstr /i /l /c:"%~nx0" >nul && pause
exit /b %RC%
