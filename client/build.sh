#!/bin/bash
# Builds the bot's OpenTTD client on Linux (x64) or macOS from the official 16.0 source plus our patch, and gets its graphics.
# Needs a C++20 compiler, CMake, Ninja, Git, curl and vcpkg. The libraries are linked in, so the result runs without installing anything.
# usage: client/build.sh /path/to/vcpkg [jobs]
set -euo pipefail
[ $# -ge 1 ] || { echo "usage: client/build.sh /path/to/vcpkg [jobs]" >&2; exit 1; }
vcpkg=$(cd "$1" && pwd); jobs=${2:-2}
here=$(cd "$(dirname "$0")" && pwd); build=$(dirname "$here")/build; src=$build/src; out=$build/out
mkdir -p "$build"

# get FILE URL SHA256
get() {
    [ -f "$1" ] || curl --fail --silent --show-error --location --retry 3 --output "$1" "$2"
    if command -v sha256sum >/dev/null; then sum=$(sha256sum "$1"); else sum=$(shasum -a 256 "$1"); fi
    [ "${sum%% *}" = "$3" ] || { rm -f "$1"; echo "$(basename "$1") is not the expected file" >&2; exit 1; }
}

if [ ! -f "$src/CMakeLists.txt" ]; then
    get "$build/openttd-16.0-source.tar.xz" https://cdn.openttd.org/openttd-releases/16.0/openttd-16.0-source.tar.xz d4eb1bd9cc1ad433b08c3098e6b45c99651f8c2547fc8c2264648379170df783
    tar -xf "$build/openttd-16.0-source.tar.xz" -C "$build"
    (cd "$build/openttd-16.0" && GIT_CEILING_DIRECTORIES="$build" git apply --ignore-whitespace "$here/openttd-16.0.patch")
    mv "$build/openttd-16.0" "$src"
fi
cp "$here"/*.cpp "$here"/*.h "$src/src/"

extra=()
if [ "$(uname -s)" = Darwin ]; then
    base=$([ "$(uname -m)" = arm64 ] && echo arm64-osx || echo x64-osx)
    triplet=$base-trainbot; mkdir -p "$build/triplets"
    { cat "$vcpkg/triplets/$base.cmake"; echo 'set(VCPKG_OSX_DEPLOYMENT_TARGET 14.0)'; } > "$build/triplets/$triplet.cmake"   # the oldest macOS our Python libraries run on
    extra+=("-DVCPKG_OVERLAY_TRIPLETS=$build/triplets")
else
    triplet=x64-linux
    extra+=("-DCMAKE_EXE_LINKER_FLAGS=-static-libstdc++ -static-libgcc")
fi
[ -x "$vcpkg/vcpkg" ] || "$vcpkg/bootstrap-vcpkg.sh" -disableMetrics
mkdir -p "$build/triplets"
"$vcpkg/vcpkg" install --classic --overlay-triplets="$build/triplets" --triplet "$triplet" zlib liblzma libpng lzo
# Nothing that happens to be on this computer: the client only needs what is above.
for p in CURL SDL2 Allegro Freetype Fontconfig Harfbuzz ICU Fluidsynth OpusFile Soxr unofficial-breakpad OpenGL; do extra+=("-DCMAKE_DISABLE_FIND_PACKAGE_$p=ON"); done
cmake -G Ninja -S "$src" -B "$out" -DCMAKE_BUILD_TYPE=RelWithDebInfo -DVCPKG_MANIFEST_MODE=OFF "-DVCPKG_TARGET_TRIPLET=$triplet" \
    "-DCMAKE_TOOLCHAIN_FILE=$vcpkg/scripts/buildsystems/vcpkg.cmake" "${extra[@]}"
cmake --build "$out" --target openttd -j "$jobs"
if [ "$(uname -s)" = Darwin ]; then otool -L "$out/openttd"; else ldd "$out/openttd"; fi

# The free OpenGFX graphics. The bot never shows them, but the game does not start without any.
if ! ls "$out"/baseset/opengfx*.tar >/dev/null 2>&1; then
    get "$build/opengfx-7.1-all.zip" https://cdn.openttd.org/opengfx-releases/7.1/opengfx-7.1-all.zip 928fcf34efd0719a3560cbab6821d71ce686b6315e8825360fba87a7a94d7846
    unzip -q -o "$build/opengfx-7.1-all.zip" -d "$out/baseset"
fi

# The licence texts of everything that is compiled into the client. A missing file is an error: never ship without the text.
lic=$out/licences; rm -rf "$lic"; mkdir -p "$lic"
cp "$src/COPYING.md" "$lic/OpenTTD-GPL-2.0.md"; cp "$src/README.md" "$lic/OpenTTD-README.md"; cp "$src/CREDITS.md" "$lic/OpenTTD-CREDITS.md"
cp "$src/media/baseset/OpenTTD-font.md" "$lic/OpenTTD-font.md"
third=$src/src/3rdparty
cp "$third/fmt/LICENSE.rst" "$lic/fmt.txt"; cp "$third/icu/LICENSE" "$lic/icu.txt"; cp "$third/monocypher/LICENCE.md" "$lic/monocypher.md"
cp "$third/nlohmann/LICENSE.MIT" "$lic/nlohmann-json.txt"; cp "$third/openttd_social_integration_api/LICENSE" "$lic/social-integration-api.txt"
cp "$third/squirrel/COPYRIGHT" "$lic/squirrel.txt"; cp "$third/md5/md5.h" "$lic/md5.txt"; cp "$third/opengl/khrplatform.h" "$lic/opengl.txt"
for p in zlib liblzma libpng lzo; do cp "$vcpkg/installed/$triplet/share/$p/copyright" "$lic/$p.txt"; done
echo "Built $out/openttd"
