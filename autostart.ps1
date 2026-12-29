# Opt-in: starts the keeper (bot.py watch) when you sign in to Windows, without a window. Undo it with: .\autostart.ps1 -Remove
# It is one shortcut in your own Startup folder; nothing else is changed.
param([switch]$Remove, [string]$Folder = [Environment]::GetFolderPath('Startup'))
$ErrorActionPreference = 'Stop'
$link = Join-Path $Folder 'OpenTTD train bot.lnk'
if ($Remove) {
    if (Test-Path $link) { Remove-Item $link; 'The bot no longer starts at sign-in.' } else { 'The bot was not set to start at sign-in.' }
    return
}
if (-not (Test-Path (Join-Path $PSScriptRoot '.env'))) { throw 'Copy .env.example to .env and fill it in first.' }
$py = Join-Path $PSScriptRoot 'python\python.exe'; if (-not (Test-Path $py)) { $py = 'python' }   # the zip brings its own Python
$python = & $py -c 'import sys, psutil, numba; print(sys.executable)'
if ($LASTEXITCODE -or -not $python) { throw 'Python with the packages from requirements.txt was not found.' }
$pythonw = Join-Path (Split-Path $python) 'pythonw.exe'
if (-not (Test-Path $pythonw)) { throw "Not found: $pythonw" }
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
$s.TargetPath = $pythonw
$s.Arguments = "`"$(Join-Path $PSScriptRoot 'trainbot\bot.py')`" watch"
$s.WorkingDirectory = $PSScriptRoot
$s.Description = 'Keeps the OpenTTD train bot in the game'
$s.Save()
'The bot now starts when you sign in. Undo: .\autostart.ps1 -Remove'
