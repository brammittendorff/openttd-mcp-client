# Makes the ready-to-use zip from a finished build. Adds the free OpenGFX graphics (GPL v2), so nothing else is needed.
param([string]$Out = 'openttd-trainbot-win64.zip')
$ErrorActionPreference = 'Stop'
$r = $PSScriptRoot; $b = Join-Path $r 'build\out'; $tmp = Join-Path $r 'build\package'; $p = Join-Path $tmp 'openttd-trainbot'
if (-not (Test-Path "$b\openttd.exe")) { throw 'Build the client first: client\build.ps1' }
if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
New-Item -ItemType Directory -Force "$p\build\out" | Out-Null
$files = git -C $r ls-files; if ($LASTEXITCODE) { throw 'git ls-files failed' }   # only files in the repository, so never .env or data
foreach ($f in $files) { $to = Join-Path $p $f; New-Item -ItemType Directory -Force (Split-Path $to) | Out-Null; Copy-Item -LiteralPath (Join-Path $r $f) $to }
Copy-Item "$b\openttd.exe" "$p\build\out"
foreach ($d in 'baseset', 'lang', 'ai', 'game') { if (Test-Path "$b\$d") { Copy-Item "$b\$d" "$p\build\out\$d" -Recurse } }
& "$r\client\graphics.ps1" -Baseset "$p\build\out\baseset"
if (Test-Path "$r\$Out") { Remove-Item "$r\$Out" }
Compress-Archive $p "$r\$Out"
"Made $Out"
