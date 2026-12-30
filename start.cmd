@echo off
rem Starts the bot's game client.
set "PY=%~dp0python\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0trainbot\service.py" start %*
set "RC=%ERRORLEVEL%"
echo "%cmdcmdline%" | findstr /i /l /c:"%~nx0" >nul && pause
exit /b %RC%
