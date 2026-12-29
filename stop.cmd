@echo off
rem Stops the bot's game client.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop_bot.ps1" %*
set "RC=%ERRORLEVEL%"
echo "%cmdcmdline%" | findstr /i /l /c:"%~nx0" >nul && pause
exit /b %RC%
