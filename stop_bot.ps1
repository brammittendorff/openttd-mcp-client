# Stops only the bot client that start_bot.ps1 started.
$pidFile = Join-Path $PSScriptRoot 'data\bot.pid'; $exe = Join-Path $PSScriptRoot 'build\out\openttd.exe'
if (-not (Test-Path $pidFile)) { 'The bot is not running.'; return }
$p = Get-Process -Id (Get-Content $pidFile) -ErrorAction SilentlyContinue
if ($p -and $p.Path -eq $exe) { Stop-Process -Id $p.Id -Force; "Stopped the bot (pid $($p.Id))." } else { 'The bot is not running.' }
Remove-Item $pidFile
