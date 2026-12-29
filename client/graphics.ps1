# Downloads the free OpenGFX graphics into a baseset folder. The bot never shows them, but the game does not start without any.
param([string]$Baseset = (Join-Path (Split-Path $PSScriptRoot) 'build\out\baseset'))
$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'
if (Get-ChildItem $Baseset -Filter 'opengfx*.tar') { return }
$zip = Join-Path ([IO.Path]::GetTempPath()) "opengfx-$PID.zip"
Invoke-WebRequest 'https://cdn.openttd.org/opengfx-releases/7.1/opengfx-7.1-all.zip' -OutFile $zip -UseBasicParsing
if ((Get-FileHash $zip -Algorithm SHA256).Hash -ne '928fcf34efd0719a3560cbab6821d71ce686b6315e8825360fba87a7a94d7846') { Remove-Item $zip; throw 'OpenGFX download is not the expected file' }
Expand-Archive $zip $Baseset -Force; Remove-Item $zip
