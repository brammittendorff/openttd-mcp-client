# Starts the bot's own invisible game client and joins the server from .env. It builds nothing by itself.
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot; $envFile = if ($env:BOT_ENV) { $env:BOT_ENV } else { Join-Path $root '.env' }; $exe = Join-Path $root 'build\out\openttd.exe'
if (-not (Test-Path $envFile)) { throw 'Copy .env.example to .env and fill it in first.' }
if (-not (Test-Path $exe)) { throw 'Build the client first: client\build.ps1' }
$set = @{}
foreach ($line in Get-Content $envFile -Encoding UTF8) { if ($line -match '^\s*([A-Z_]+)\s*=\s*(.*?)\s*$') { $set[$Matches[1]] = $Matches[2].Trim('"') } }
$data = if ($env:BOT_DATA) { $env:BOT_DATA } elseif ($set.BOT_DATA) { $set.BOT_DATA } else { Join-Path $root 'data' }
if (-not $set.OTTD_SERVER) { throw 'OTTD_SERVER is empty in .env' }
if ($set.OTTD_COMPANY -notmatch '^\d+$') { throw 'OTTD_COMPANY must be the company number' }
$port = if ($set.OTTD_BRIDGE_PORT) { $set.OTTD_BRIDGE_PORT } else { '47990' }
$pidFile = Join-Path $data 'bot.pid'
# Any client from this folder is the bot, also when bot.pid is gone. A server that somebody hosts with it (-D) is not.
$old = Get-CimInstance Win32_Process -Filter "Name='openttd.exe'" | Where-Object { $_.ExecutablePath -eq $exe -and ($_.CommandLine -replace '"[^"]*"') -cnotmatch '\s-D' } | Select-Object -First 1
if ($old) { throw "The bot already runs (pid $($old.ProcessId))." }
New-Item -ItemType Directory -Force "$data\client" | Out-Null

$tokenFile = Join-Path $data 'bridge_token.txt'
function New-HexKey { $b = New-Object byte[] 32; $rng = [Security.Cryptography.RandomNumberGenerator]::Create(); $rng.GetBytes($b); [BitConverter]::ToString($b).Replace('-', '') }
if (-not (Test-Path $tokenFile)) { New-HexKey | Out-File $tokenFile -Encoding ascii -NoNewline }
# The bot's own player key. It is kept, so a company has to allow the bot only once.
$keyFile = Join-Path $data 'client\secrets.cfg'
if (-not (Test-Path $keyFile)) { "[network]`r`nclient_secret_key = $(New-HexKey)`r`n" | Out-File $keyFile -Encoding ascii }
$cfg = Join-Path $data 'client\openttd.cfg'
if (-not (Test-Path $cfg)) { "[gui]`r`nautosave_interval = 0`r`n[version]`r`nversion_string = 16.0`r`nini_version = 8`r`n" | Out-File $cfg -Encoding ascii }
# A normal name in the language of the game, chosen once and then kept. OTTD_BOT_NAME in .env wins.
function New-PlayerName {
    $game = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'OpenTTD\openttd.cfg'
    $lang = if (Test-Path $game) { (Select-String $game -Pattern '^\s*language\s*=\s*"?([^"]+)' | Select-Object -First 1).Matches.Groups[1].Value }
    if (-not $lang) { $lang = (Get-Culture).Name }
    if ($lang -match '^(dutch|nl)') {
        $first = 'Anna', 'Bram', 'Daan', 'Eva', 'Femke', 'Hugo', 'Jasper', 'Lotte', 'Maud', 'Pieter', 'Sanne', 'Willem'
        $last = 'Bakker', 'de Boer', 'Dekker', 'Jansen', 'Kuiper', 'Meijer', 'Mulder', 'Smit', 'van Dijk', 'Visser', 'de Vries', 'Vos'
    } else {
        $first = 'Alice', 'Arthur', 'Charlie', 'Edith', 'Emma', 'George', 'Grace', 'Harry', 'Lucy', 'Oliver', 'Rose', 'Thomas'
        $last = 'Baker', 'Bennett', 'Carter', 'Clarke', 'Cooper', 'Fletcher', 'Harris', 'Mason', 'Palmer', 'Turner', 'Walker', 'Wright'
    }
    "$(Get-Random $first) $(Get-Random $last)"
}
$private = Join-Path $data 'client\private.cfg'
$kept = if (Test-Path $private) { (Select-String $private -Pattern '^\s*client_name\s*=\s*"?([^"]+)' | Select-Object -First 1).Matches.Groups[1].Value }
$name = if ($set.OTTD_BOT_NAME) { $set.OTTD_BOT_NAME } elseif ($kept -and $kept -ne 'trainbot') { $kept.Trim() } else { New-PlayerName }
"[network]`r`nclient_name = $name`r`n" | Out-File "$data\client\private.cfg" -Encoding ascii

$vars = @{ OTTD_BRIDGE_PORT = $port; OTTD_BRIDGE_TOKEN = (Get-Content $tokenFile -Raw).Trim(); OTTD_ENV_FILE = $envFile }
if ($set.OTTD_IDENTITY_FILE) { if (-not (Test-Path $set.OTTD_IDENTITY_FILE)) { throw 'OTTD_IDENTITY_FILE does not exist' }; $vars.OTTD_IDENTITY_FILE = $set.OTTD_IDENTITY_FILE }
$argv = '-c', "`"$cfg`"", '-x', '-v', 'null:ticks=0', '-s', 'null', '-m', 'null', '-d', 'net=1', '-n', "$($set.OTTD_SERVER)#$($set.OTTD_COMPANY)"
try {
    foreach ($k in $vars.Keys) { Set-Item "Env:$k" $vars[$k] }
    $p = Start-Process $exe -WorkingDirectory (Split-Path $exe) -WindowStyle Hidden -PassThru -ArgumentList $argv -RedirectStandardError "$data\client.log" -RedirectStandardOutput "$data\client.out"
} finally { foreach ($k in $vars.Keys) { Remove-Item "Env:$k" -ErrorAction SilentlyContinue } }
$p.Id | Out-File $pidFile -Encoding ascii
"Bot started as $name (pid $($p.Id)). Check it with: bot.cmd status"
