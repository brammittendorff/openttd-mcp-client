# Tests the ready-made zip from start to finish against a throwaway server on this PC (127.0.0.1 only). No other game or server is contacted.
# usage: tests\smoke.ps1 [-Zip openttd-trainbot-win64.zip] [-GamePort 3981] [-LinkPort 47981] [-Keep]
param([string]$Zip = (Join-Path (Split-Path $PSScriptRoot) 'openttd-trainbot-win64.zip'), [int]$GamePort = 3981, [int]$LinkPort = 47981, [int]$Seed = 12345, [switch]$Keep)
$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'
$id = 'smoke-' + [guid]::NewGuid().ToString('N').Substring(0, 12)   # a new folder each time, so it also tells our processes from any other
$dir = Join-Path (Split-Path $PSScriptRoot) "build\$id"; $p = Join-Path $dir 'openttd-trainbot'; $srv = Join-Path $dir 'server'; $exe = Join-Path $p 'build\out\openttd.exe'

function New-Secret { $b = New-Object byte[] 12; $g = [Security.Cryptography.RandomNumberGenerator]::Create(); $g.GetBytes($b); [BitConverter]::ToString($b).Replace('-', '').ToLower() }
function Get-Mine { @(Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and ("$($_.ExecutablePath) $($_.CommandLine)" -like "*$id*") }) }
function Assert([bool]$Ok, [string]$What) { if (-not $Ok) { throw "FAILED: $What" }; "ok    $What" }
# OTTD_GAME_PID=1 never exists, so the live map cannot look at a game the user has open.
function Set-Bot([string]$Password, [int]$Company, [string]$More = '') {
    "OTTD_SERVER=127.0.0.1:$GamePort`r`nOTTD_COMPANY=$Company`r`nOTTD_SERVER_PASSWORD=$Password`r`nOTTD_BOT_NAME=smoketest`r`nOTTD_BRIDGE_PORT=$LinkPort`r`nLIVE_VIEW_PORT=$MapPort`r`nOTTD_GAME_PID=1`r`n$More`r`n" | Out-File "$p\.env" -Encoding ascii
}
# Runs one of the package's commands with a time limit. Output goes to a file: a program it leaves running would keep a pipe open.
function Invoke-Tool([string]$File, [string]$Arguments = '', [int]$Seconds = 60) {
    $out = Join-Path $dir "tool-$([guid]::NewGuid().ToString('N')).txt"
    $q = Start-Process "$env:SystemRoot\System32\cmd.exe" -ArgumentList "/d /c call `"$p\$File`" $Arguments <nul" -WorkingDirectory $p -WindowStyle Hidden -PassThru -RedirectStandardOutput $out -RedirectStandardError "$out.err"
    $null = $q.Handle   # without this Windows PowerShell loses the exit code
    if (-not $q.WaitForExit($Seconds * 1000)) { throw "$File $Arguments did not finish in $Seconds seconds" }
    $text = foreach ($f in $out, "$out.err") { $s = New-Object IO.FileStream($f, 'Open', 'Read', 'ReadWrite'); $t = New-Object IO.StreamReader($s); $t.ReadToEnd(); $t.Dispose() }
    [pscustomobject]@{ Code = $q.ExitCode; Text = ($text -join "`n").Trim() }
}
function Start-Bot { $r = Invoke-Tool 'start.cmd'; if ($r.Code) { throw "start.cmd failed: $($r.Text)" } }
function Stop-Bot {
    $null = Invoke-Tool 'stop.cmd'
    Assert (-not (Get-Client)) 'the client is gone as soon as stop.cmd ends'
    Assert (-not $script:server.HasExited) 'the server keeps running'
    $end = (Get-Date).AddSeconds(15)
    while ((Get-Mine | Where-Object { $_.ProcessId -ne $script:server.Id }) -and (Get-Date) -lt $end) { Start-Sleep -Milliseconds 500 }
    Assert (-not (Get-Mine | Where-Object { $_.ProcessId -ne $script:server.Id })) 'stop.cmd stops the bot and leaves nothing running'
}
function Wait-Status([string]$Pattern, [int]$Seconds = 90) {
    $end = (Get-Date).AddSeconds($Seconds)
    do { Start-Sleep 1; $r = Invoke-Tool 'bot.cmd' 'status' } until ($r.Text -match $Pattern -or (Get-Date) -gt $end)
    $r
}
# Starts one of the package's commands that keeps running, without a window.
function Start-Tool([string]$File, [string]$Arguments = '') {
    $null = Start-Process "$env:SystemRoot\System32\cmd.exe" -ArgumentList "/d /c call `"$p\$File`" $Arguments <nul" -WorkingDirectory $p -WindowStyle Hidden -PassThru -RedirectStandardOutput "$dir\$File.log" -RedirectStandardError "$dir\$File.err"
}
function Get-Client { Get-Mine | Where-Object { $_.Name -eq 'openttd.exe' -and $_.ProcessId -ne $script:server.Id } }
function Send-Page([string]$Action, [string]$Json = '{}', [string]$Key = $script:key) {
    try { (Invoke-WebRequest "$page/do/$Action" -Method Post -Body ([Text.Encoding]::UTF8.GetBytes($Json)) -ContentType 'application/json' -Headers @{ 'X-Page-Key' = $Key; Origin = $page } -UseBasicParsing -TimeoutSec 20).StatusCode }
    catch [Net.WebException] { if ($_.Exception.Response) { [int]$_.Exception.Response.StatusCode } else { throw } }
}
function Wait-Page([scriptblock]$Until, [int]$Seconds = 90) {
    $end = (Get-Date).AddSeconds($Seconds)
    do { Start-Sleep 1; $c = (Invoke-RestMethod "$page/state" -TimeoutSec 20).control } until ((& $Until $c) -or (Get-Date) -gt $end)
    $c
}
function Read-Log([string]$File) { if (Test-Path $File) { $s = New-Object IO.FileStream($File, 'Open', 'Read', 'ReadWrite'); $t = New-Object IO.StreamReader($s); $t.ReadToEnd(); $t.Dispose() } }

$MapPort = $GamePort + 2; $page = "http://127.0.0.1:$MapPort"
$server = $null; $passed = $false
$busy = Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -in $GamePort, $LinkPort, $MapPort }
if ($busy) { throw "Port $($busy[0].LocalPort) is in use; choose others with -GamePort and -LinkPort" }
try {
    New-Item -ItemType Directory -Force $dir, "$srv\scripts" | Out-Null
    & "$env:SystemRoot\System32\tar.exe" -xf (Resolve-Path $Zip).Path -C $dir; if ($LASTEXITCODE) { throw 'Unpacking failed' }
    Assert (-not (Get-ChildItem $p -Recurse -Force -File | Where-Object { $_.Name -match '^(\.env|secrets\.cfg|private\.cfg|openttd\.cfg|.*token.*\.txt|.*\.sav)$' })) 'no settings, keys, tokens or saves in the package'
    foreach ($f in 'OpenTTD-GPL-2.0.md', 'OpenGFX-GPL-2.0.txt', 'Python.txt') { Assert (Test-Path "$p\licences\$f") "licence text $f" }

    # Every library must come from the package or from Windows itself. A build PC has Microsoft's C++ runtime, an ordinary PC may not.
    $code = 'import bot,server,live_view,psutil; print(chr(10).join(m.path for m in psutil.Process().memory_maps() if any(k in m.path.lower() for k in (''vcruntime'',''msvcp1'',''concrt'',''vcomp''))))'
    $runtime = @(& "$p\python\python.exe" -c $code); if ($LASTEXITCODE) { throw 'The bundled Python cannot load the bot' }
    Assert ($runtime.Count -gt 0 -and -not ($runtime | Where-Object { $_ -notlike "*$id*" })) 'bot, MCP server and live map load, with the C++ runtime from the package'

    # ini_version must be there: without it the game ignores private.cfg and secrets.cfg.
    $password = New-Secret; $wrong = New-Secret
    "[network]`r`nserver_password = $password`r`n" | Out-File "$srv\secrets.cfg" -Encoding ascii
    "[network]`r`nserver_name = smoke test`r`nclient_name = server`r`n" | Out-File "$srv\private.cfg" -Encoding ascii
    "[network]`r`nserver_game_type = local`r`nserver_port = $GamePort`r`nserver_admin_port = $($GamePort + 1)`r`nuse_relay_service = never`r`n[game_creation]`r`nmap_x = 8`r`nmap_y = 8`r`nstarting_year = 1950`r`n[difficulty]`r`nnumber_towns = 1`r`nterrain_type = 0`r`n[economy]`r`nlarger_towns = 1`r`ninitial_city_size = 10`r`n[gui]`r`nautosave_interval = 0`r`n[version]`r`nversion_string = 16.0`r`nini_version = 8`r`n" | Out-File "$srv\openttd.cfg" -Encoding ascii
    # The server runs the same openttd.exe as the bot, like a user who hosts with it. The scripts must keep the two apart.
    $env:OTTD_BRIDGE_PORT = '1'   # below 1024 the link stays off; it only makes the game log to a file instead of a console window
    try { $server = Start-Process $exe -WorkingDirectory (Split-Path $exe) -WindowStyle Hidden -PassThru -RedirectStandardOutput "$srv\out.log" -RedirectStandardError "$srv\err.log" -ArgumentList '-D', "127.0.0.1:$GamePort", '-c', "`"$srv\openttd.cfg`"", '-x', '-g', '-G', $Seed, '-d', 'net=1' }
    finally { Remove-Item Env:OTTD_BRIDGE_PORT }
    $end = (Get-Date).AddSeconds(60)
    do { Start-Sleep 1; $listen = Get-NetTCPConnection -State Listen -OwningProcess $server.Id -ErrorAction SilentlyContinue } until ($listen -or $server.HasExited -or (Get-Date) -gt $end)
    Assert ([bool]$listen) 'the server from the package runs'
    Assert (-not ($listen | Where-Object { $_.LocalAddress -ne '127.0.0.1' })) 'the server listens on 127.0.0.1 only'

    Set-Bot $wrong 1; Start-Bot
    $end = (Get-Date).AddSeconds(60)
    do { Start-Sleep 1; $log = Read-Log "$p\data\client.log" } until ($log -match 'Server error' -or (Get-Date) -gt $end)
    Assert ($log -match 'Server error[^\r\n]*[Pp]assword') 'a wrong password is refused by the server'
    $r = Invoke-Tool 'bot.cmd' 'status'
    Assert ($r.Code -ne 0 -and $r.Text -notmatch 'on the server|server_address') "a wrong password does not get in: $($r.Text)"
    Stop-Bot

    # 254 asks the server for a new company, so this also creates the company used below.
    Set-Bot $password 254; Start-Bot
    $r = Wait-Status 'on the server, but not in company'
    Assert ($r.Text -match 'on the server, but not in company') 'the right password gets in'
    $r = Invoke-Tool 'start.cmd'
    Assert ($r.Code -ne 0 -and $r.Text -match 'already runs' -and @(Get-Client).Count -eq 1) 'a second bot is refused'
    $lines = (Get-Mine).CommandLine -join "`n"
    Assert ($lines -match [regex]::Escape("127.0.0.1:$GamePort#") -and $lines -notmatch "$password|$wrong") 'no password on any command line'
    Assert ("$(Read-Log "$p\data\client.log")$(Read-Log "$p\data\client.out")" -notmatch "$password|$wrong") 'no password in the log files'
    Start-Sleep 3; Remove-Item "$p\data\bot.pid"   # a lost pid file must not matter
    Stop-Bot

    # The buttons of the live map: start the bot, price a line, stop the bot.
    Set-Bot $password 1 "BOT_RESERVE=0`r`nBOT_LINE_BUDGET=4000000"; Start-Tool 'map.cmd'
    $end = (Get-Date).AddSeconds(60); $html = ''
    do { Start-Sleep 1; try { $html = (Invoke-WebRequest $page -UseBasicParsing -TimeoutSec 10).Content } catch { } } until ($html -or (Get-Date) -gt $end)
    $key = [regex]::Match($html, 'name="key" content="([^"]+)"').Groups[1].Value
    Assert ($key.Length -gt 20) 'the live map opens'
    Assert ((Send-Page 'start' '{}' 'wrong') -eq 403) 'the live map refuses a button press without its key'
    Assert ((Send-Page 'start') -eq 200) 'the Start button works'
    $c = Wait-Page { param($c) $c.bot.state -eq 'in' -and $c.towns -ge 2 -and -not $c.job }
    Assert ($c.bot.state -eq 'in') 'the bot is allowed back into its company with its own key'
    $t = (Invoke-RestMethod "$page/towns") | Sort-Object { -$_[3] } | ForEach-Object { $_[0] }
    Assert ((Send-Page 'price' (@{ a = $t[0]; b = $t[1]; trains = 1 } | ConvertTo-Json -Compress)) -eq 200) 'the Check price button works'
    $c = Wait-Page { param($c) -not $c.job } 180
    Assert ($c.offer.track -gt 0) "the live map prices a line: $($c.offer.a) - $($c.offer.b), track $($c.offer.track) $($c.offer.reason) $($c.note.text)"
    Assert $c.offer.ok 'the line can be built for this price'
    Assert ((Send-Page 'build' (@{ offer = $c.offer.id } | ConvertTo-Json -Compress)) -eq 200) 'the Build button works'
    $c = Wait-Page { param($c) -not $c.job } 300
    Assert (@($c.queue)[0].kind -eq 'done') "the live map builds the town line: $($c.note.text)"
    Assert ((Send-Page 'stop') -eq 200) 'the Stop button works'
    $c = Wait-Page { param($c) $c.bot.state -eq 'off' -and -not $c.job } 30
    Assert (-not (Get-Client)) 'the Stop button stops the bot'
    foreach ($m in Get-Mine | Where-Object { $_.CommandLine -match 'live_view\.py|map\.cmd' }) { Stop-Process -Id $m.ProcessId -Force -ErrorAction SilentlyContinue }

    Start-Tool 'bot.cmd' 'watch'
    $r = Wait-Status '"company": 0'
    Assert ($r.Code -eq 0 -and $r.Text -match '"company": 0') 'bot.cmd watch brings the bot into its company'
    $r = Invoke-Tool 'bot.cmd' 'towns'
    $towns = @([regex]::Matches($r.Text, '(?m)^\s*\d+  (.+?)  \[') | ForEach-Object { $_.Groups[1].Value })
    Assert ($towns.Count -ge 2) "the bot lists the towns ($($towns.Count))"
    foreach ($t in $towns[1..3]) { $r = Invoke-Tool 'bot.cmd' "add `"$($towns[0])`" `"$t`" 2"; Assert ($r.Text -match 'queued as line') "queued $($towns[0]) - $t" }
    $r = Invoke-Tool 'bot.cmd' 'run' 300; $r.Text
    Assert ($r.Code -eq 0 -and $r.Text -match '(?m) dry run\s*$') 'the planner finds and prices a line'
    Assert ($r.Text -notmatch '"name": "bridge"[^}]*"unknown"') 'the planner uses bridges that exist in this year'
    Assert ((Invoke-Tool 'bot.cmd' 'status').Text -match '"railtypes"' -and $r.Text -notmatch '"dry_run": false' -and $r.Text -notmatch '"built": [1-9]') 'the dry run built nothing'
    # Like a new company in a real game: no limits in .env, so the bot looks at the world, borrows and builds a first line with trains.
    Set-Bot $password 1
    $r = Invoke-Tool 'bot.cmd' 'play' 300; ($r.Text -split "`n" | Select-Object -Last 4) -join "`n"
    Assert ($r.Code -eq 0) 'bot.cmd play says what it would do'
    $r = Invoke-Tool 'bot.cmd' 'play --build --once' 900; ($r.Text -split "`n" | Select-Object -Last 8) -join "`n"
    Assert ($r.Code -eq 0 -and $r.Text -match 'track done' -and $r.Text -match 'trains done') 'bot.cmd play --build builds a line and starts its trains'
    Stop-Bot

    # Start at sign-in: the shortcut goes to a test folder and is started by hand. The bot must come back after a crash.
    $r = Invoke-Tool 'autostart.cmd' "-Folder `"$srv`""
    $link = Get-Item "$srv\*.lnk" -ErrorAction SilentlyContinue
    Assert ($r.Code -eq 0 -and $link) 'autostart.cmd makes a shortcut'
    $s = (New-Object -ComObject WScript.Shell).CreateShortcut($link.FullName)
    Assert ($s.TargetPath -eq (Get-Item "$p\python\pythonw.exe").FullName) 'the shortcut uses the Python from the package'
    $null = Start-Process $s.TargetPath -ArgumentList $s.Arguments -WorkingDirectory $s.WorkingDirectory -WindowStyle Hidden -PassThru
    $r = Wait-Status '"company": 0'; $first = Get-Client
    Assert ($r.Code -eq 0 -and $first) 'the shortcut brings the bot into the game'
    Stop-Process -Id $first.ProcessId -Force
    $end = (Get-Date).AddSeconds(60)
    do { Start-Sleep 1; $again = Get-Client } until (($again -and $again.ProcessId -ne $first.ProcessId) -or (Get-Date) -gt $end)
    $r = Wait-Status '"company": 0'
    Assert ($r.Code -eq 0 -and $again) 'the bot is restarted after a crash'
    $null = Invoke-Tool 'autostart.cmd' "-Remove -Folder `"$srv`""
    Assert (-not (Test-Path $link.FullName)) 'autostart.cmd -Remove removes the shortcut'
    Stop-Bot
    $passed = $true; 'SMOKE TEST PASSED'
} finally {
    if (-not $passed) { foreach ($f in "$p\data\client.log", "$p\data\watch.log", "$p\data\page_script.log", "$p\data\price\page_job.log", "$dir\map.cmd.err", "$dir\bot.cmd.err", "$srv\err.log", "$srv\out.log") { "--- $(Split-Path $f -Leaf)"; $t = Read-Log $f; if ($t) { ($t -split "`n" | Select-Object -Last 30) -join "`n" } } }
    foreach ($m in Get-Mine) { Stop-Process -Id $m.ProcessId -Force -ErrorAction SilentlyContinue }   # only processes from this run's own folder
    Start-Sleep 1
    if (-not $Keep) { Remove-Item $dir -Recurse -Force -ErrorAction SilentlyContinue }
}
