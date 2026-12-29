# Builds the bot's OpenTTD client from the official 16.0 source plus our patch. Needs Visual Studio Build Tools (C++), CMake, Ninja, Git and vcpkg.
# usage: client\build.ps1 -Vcpkg C:\vcpkg [-Source C:\openttd-16.0]
param([Parameter(Mandatory)][string]$Vcpkg, [string]$Source, [int]$Jobs = 6)
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot; $build = Join-Path (Split-Path $here) 'build'; $src = Join-Path $build 'src'
New-Item -ItemType Directory -Force $build | Out-Null
if (-not (Test-Path "$src\CMakeLists.txt")) {
    if ($Source) { Copy-Item $Source $src -Recurse }
    else {
        $tar = Join-Path $build 'openttd-16.0-source.tar.xz'
        Invoke-WebRequest 'https://cdn.openttd.org/openttd-releases/16.0/openttd-16.0-source.tar.xz' -OutFile $tar
        if ((Get-FileHash $tar -Algorithm SHA256).Hash -ne 'd4eb1bd9cc1ad433b08c3098e6b45c99651f8c2547fc8c2264648379170df783') { throw 'The downloaded source is not the file this patch was made for.' }
        & "$env:SystemRoot\System32\tar.exe" -xf $tar -C $build; if ($LASTEXITCODE) { throw 'Unpacking failed' }
        Rename-Item (Join-Path $build 'openttd-16.0') 'src'
    }
    Push-Location $src
    try { & git apply --ignore-whitespace --directory= "$here\openttd-16.0.patch"; if ($LASTEXITCODE) { throw 'The patch does not fit' } } finally { Pop-Location }
}
Copy-Item "$here\autolink.cpp", "$here\autolink.h" "$src\src" -Force
$vs = & "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe" -products * -latest -property installationPath
if (-not $vs) { throw 'Visual Studio Build Tools not found' }
$tools = @"
@echo off
call "$vs\VC\Auxiliary\Build\vcvars64.bat" >nul || exit /b 1
set "PATH=%PATH%;$vs\Common7\IDE\CommonExtensions\Microsoft\CMake\Ninja;$vs\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin"
if not exist "$Vcpkg\installed\x64-windows-static\lib" "$Vcpkg\vcpkg.exe" install --classic --triplet x64-windows-static zlib liblzma libpng lzo || exit /b 1
cmake -G Ninja -S "$src" -B "$build\out" -DCMAKE_BUILD_TYPE=RelWithDebInfo -DVCPKG_MANIFEST_MODE=OFF -DVCPKG_TARGET_TRIPLET=x64-windows-static "-DCMAKE_TOOLCHAIN_FILE=$Vcpkg/scripts/buildsystems/vcpkg.cmake" || exit /b 1
cmake --build "$build\out" --target openttd -j $Jobs || exit /b 1
"@
$tools | Out-File "$build\build.bat" -Encoding ascii
& cmd /c "$build\build.bat"; if ($LASTEXITCODE) { throw 'Build failed' }
& "$here\licences.ps1" -Source $src -Vcpkg $Vcpkg -Out "$build\out\licences"
"Built $build\out\openttd.exe"
