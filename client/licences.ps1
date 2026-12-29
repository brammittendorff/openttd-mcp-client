# Collects the licence texts of everything that is compiled into openttd.exe. build.ps1 calls it.
param([Parameter(Mandatory)][string]$Source, [Parameter(Mandatory)][string]$Vcpkg, [Parameter(Mandatory)][string]$Out)
$ErrorActionPreference = 'Stop'
if (Test-Path $Out) { Remove-Item $Out -Recurse -Force }
New-Item -ItemType Directory -Force $Out | Out-Null
$files = [ordered]@{
    'OpenTTD-GPL-2.0.md' = "$Source\COPYING.md"; 'OpenTTD-README.md' = "$Source\README.md"; 'OpenTTD-CREDITS.md' = "$Source\CREDITS.md"
    'OpenTTD-font.md' = "$Source\media\baseset\OpenTTD-font.md"
}
$t = "$Source\src\3rdparty"
$files += [ordered]@{
    'fmt.txt' = "$t\fmt\LICENSE.rst"; 'icu.txt' = "$t\icu\LICENSE"; 'monocypher.md' = "$t\monocypher\LICENCE.md"; 'nlohmann-json.txt' = "$t\nlohmann\LICENSE.MIT"
    'social-integration-api.txt' = "$t\openttd_social_integration_api\LICENSE"; 'squirrel.txt' = "$t\squirrel\COPYRIGHT"; 'md5.txt' = "$t\md5\md5.h"; 'opengl.txt' = "$t\opengl\khrplatform.h"
}
foreach ($p in 'zlib', 'liblzma', 'libpng', 'lzo') { $files["$p.txt"] = "$Vcpkg\installed\x64-windows-static\share\$p\copyright" }
foreach ($f in $files.Keys) { Copy-Item -LiteralPath $files[$f] "$Out\$f" }   # a missing file is an error: never ship without the text
