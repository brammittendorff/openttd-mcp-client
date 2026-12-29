# Stops only the bot client that start_bot.ps1 started, and the keeper (bot.py watch). -Restart: used by the keeper itself.
param([switch]$Restart)
$pidFile = Join-Path $PSScriptRoot 'data\bot.pid'; $exe = Join-Path $PSScriptRoot 'build\out\openttd.exe'
if (-not $Restart -and (Test-Path "$PSScriptRoot\data")) { New-Item -ItemType File -Force "$PSScriptRoot\data\watch_stop" | Out-Null }
if (-not (Test-Path $pidFile)) { 'The bot is not running.'; return }
$p = Get-Process -Id (Get-Content $pidFile) -ErrorAction SilentlyContinue
if ($p -and $p.Path -eq $exe) {
    Stop-Process -Id $p.Id -Force
    if (-not $p.WaitForExit(15000)) { throw "The bot (pid $($p.Id)) does not stop." }   # it is really gone when this script ends
    "Stopped the bot (pid $($p.Id))."
} else { 'The bot is not running.' }
Remove-Item $pidFile
