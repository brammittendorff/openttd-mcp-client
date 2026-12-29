@echo off
rem bot.cmd status / towns / add / run: uses the bundled Python when there is one.
set "PY=%~dp0python\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0trainbot\bot.py" %*
