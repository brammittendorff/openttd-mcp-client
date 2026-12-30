@echo off
rem Stops the bot's game client, and the keeper (bot.cmd watch).
set "PY=%~dp0python\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0trainbot\service.py" stop %*
set "RC=%ERRORLEVEL%"
echo "%cmdcmdline%" | findstr /i /l /c:"%~nx0" >nul && pause
exit /b %RC%
