# Stops the bot's client of this folder, and the keeper (bot.py watch). -Restart: used by the keeper itself.
param([switch]$Restart)
$pidFile = Join-Path $PSScriptRoot 'data\bot.pid'; $exe = Join-Path $PSScriptRoot 'build\out\openttd.exe'
if (-not $Restart -and (Test-Path "$PSScriptRoot\data")) { New-Item -ItemType File -Force "$PSScriptRoot\data\watch_stop" | Out-Null }
# The same rule as in start_bot.ps1, so a lost bot.pid does not matter: any client from this folder, but not a server (-D).
$bots = @(Get-CimInstance Win32_Process -Filter "Name='openttd.exe'" | Where-Object { $_.ExecutablePath -eq $exe -and ($_.CommandLine -replace '"[^"]*"') -cnotmatch '\s-D' })
foreach ($b in $bots) {
    $p = Get-Process -Id $b.ProcessId -ErrorAction SilentlyContinue
    if (-not $p) { continue }
    Stop-Process -Id $p.Id -Force
    if (-not $p.WaitForExit(15000)) { throw "The bot (pid $($p.Id)) does not stop." }   # it is really gone when this script ends
    "Stopped the bot (pid $($p.Id))."
}
if (-not $bots) { 'The bot is not running.' }
if (Test-Path $pidFile) { Remove-Item $pidFile }
