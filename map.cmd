@echo off
rem The live map, on http://127.0.0.1:8765 unless .env says otherwise. Close this window to stop it.
set "PY=%~dp0python\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0trainbot\live_view.py" %*
if errorlevel 1 pause
