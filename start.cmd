@echo off
rem Starts the bot's game client. Works on PCs where running .ps1 files is blocked.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_bot.ps1" %*
set "RC=%ERRORLEVEL%"
echo "%cmdcmdline%" | findstr /i /l /c:"%~nx0" >nul && pause
exit /b %RC%
