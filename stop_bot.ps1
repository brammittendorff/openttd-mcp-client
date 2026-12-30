# Stops the bot's client of this folder, and the keeper (bot.py watch). -Restart: used by the keeper itself.
param([switch]$Restart)
# The same data folder as in start_bot.ps1.
$envFile = if ($env:BOT_ENV) { $env:BOT_ENV } else { Join-Path $PSScriptRoot '.env' }
$own = if (Test-Path $envFile) { Select-String $envFile -Pattern '^\s*BOT_DATA\s*=\s*"?([^"]+?)"?\s*$' -Encoding UTF8 | Select-Object -Last 1 }
$data = if ($env:BOT_DATA) { $env:BOT_DATA } elseif ($own) { $own.Matches.Groups[1].Value } else { Join-Path $PSScriptRoot 'data' }
$pidFile = Join-Path $data 'bot.pid'; $exe = Join-Path $PSScriptRoot 'build\out\openttd.exe'
if (-not $Restart -and (Test-Path $data)) { New-Item -ItemType File -Force "$data\watch_stop" | Out-Null }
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
