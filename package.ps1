# Makes the ready-to-use zip from a finished build: the client, OpenGFX, a private Python with all libraries, and every licence text.
# Needs Git and any Python 3 with pip on the PC that makes the zip. The PC that uses the zip needs nothing.
param([string]$Out = 'openttd-trainbot-win64.zip')
$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'
$r = $PSScriptRoot; $b = Join-Path $r 'build\out'; $tmp = Join-Path $r 'build\package'; $p = Join-Path $tmp 'openttd-trainbot'
$pyVersion = '3.13.17'; $pySha = '9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38'
if (-not (Test-Path "$b\openttd.exe") -or -not (Test-Path "$b\licences")) { throw 'Build the client first: client\build.ps1' }
if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
New-Item -ItemType Directory -Force "$p\build\out" | Out-Null

# This project: only files in the repository, so never .env or data.
$files = git -C $r ls-files; if ($LASTEXITCODE) { throw 'git ls-files failed' }
foreach ($f in $files | Where-Object { $_ -notlike '.git*' }) { $to = Join-Path $p $f; New-Item -ItemType Directory -Force (Split-Path $to) | Out-Null; Copy-Item -LiteralPath (Join-Path $r $f) $to }

# The client and its graphics.
Copy-Item "$b\openttd.exe" "$p\build\out"
foreach ($d in 'baseset', 'lang', 'ai', 'game') { Copy-Item "$b\$d" "$p\build\out\$d" -Recurse }
& "$r\client\graphics.ps1" -Baseset "$p\build\out\baseset"
Copy-Item "$b\licences" "$p\licences" -Recurse
& "$env:SystemRoot\System32\tar.exe" -xf (Get-Item "$p\build\out\baseset\opengfx*.tar").FullName -C $tmp; if ($LASTEXITCODE) { throw 'Unpacking OpenGFX failed' }
Copy-Item "$tmp\opengfx-*\license.txt" "$p\licences\OpenGFX-GPL-2.0.txt"
Copy-Item "$tmp\opengfx-*\readme.txt" "$p\licences\OpenGFX-readme.txt"

# A private Python: nothing is installed on the PC. The libraries keep their licence texts in python\Lib\site-packages\*.dist-info.
$zip = Join-Path $tmp 'python.zip'; $site = "$p\python\Lib\site-packages"
Invoke-WebRequest "https://www.python.org/ftp/python/$pyVersion/python-$pyVersion-embed-amd64.zip" -OutFile $zip -UseBasicParsing
if ((Get-FileHash $zip -Algorithm SHA256).Hash -ne $pySha) { throw 'The Python download is not the expected file' }
Expand-Archive $zip "$p\python"
Copy-Item "$p\python\LICENSE.txt" "$p\licences\Python.txt"
# Fixed search path. No "import site": that would mix in libraries the user installed for another Python.
('python313.zip', '.', '..\trainbot', 'Lib\site-packages', 'Lib\site-packages\win32', 'Lib\site-packages\win32\lib' -join "`r`n") | Out-File "$p\python\python313._pth" -Encoding ascii -NoNewline
python -m pip install --quiet --disable-pip-version-check --no-compile --no-deps --ignore-installed --only-binary ':all:' --platform win_amd64 --python-version 3.13 --target $site -r "$r\requirements-package.txt"
if ($LASTEXITCODE) { throw 'Installing the Python libraries failed' }
foreach ($x in 'bin', 'pythonwin', 'PyWin32.chm') { if (Test-Path "$site\$x") { Remove-Item "$site\$x" -Recurse -Force } }   # launchers with the build PC's paths, and an editor
# numba needs Microsoft's C++ runtime, which a fresh Windows does not have. NumPy ships the same file under another name.
Copy-Item (Get-Item "$site\numpy.libs\msvcp140-*.dll")[0].FullName "$p\python\msvcp140.dll"
Copy-Item "$site\pywin32_system32\*.dll" "$p\python"
& "$p\python\python.exe" -B -c 'import bot, server, live_view, service, link_game, win32api, pythoncom, win32job'; if ($LASTEXITCODE) { throw 'The bundled Python cannot load the bot' }
foreach ($x in "$p\data", "$p\.env") { if (Test-Path $x) { Remove-Item $x -Recurse -Force } }

$bad = Get-ChildItem $p -Recurse -Force -File | Where-Object { $_.Name -match '^(\.env|\.env\.(?!example$).*|secrets\.cfg|private\.cfg|openttd\.cfg|\.mcp\.json|queue\.json|.*token.*\.txt|.*\.sav|.*\.log|.*\.pdb)$' }
if ($bad) { throw "These files must not be in the package: $($bad.FullName -join ', ')" }
if (Test-Path "$r\$Out") { Remove-Item "$r\$Out" }
& "$env:SystemRoot\System32\tar.exe" -a -cf "$r\$Out" -C $tmp openttd-trainbot; if ($LASTEXITCODE) { throw 'Making the zip failed' }
"Made $Out ($([math]::Round((Get-Item "$r\$Out").Length / 1MB)) MB)"
