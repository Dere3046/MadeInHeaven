#!/usr/bin/env bash
# Build the single-file MadeInHeaven.sh release artifact.
#
# No arguments: the tools are discovered from the environment and the pinned
# build inputs are downloaded into build/deps/cache on first use, then reused.
#
# Recognized environment:
#   ANDROID_NDK_HOME / ANDROID_NDK_ROOT   NDK override (r27c expected)
#   ANDROID_SDK_ROOT / ANDROID_HOME       SDK override (android-35, build-tools 35)
#   JAVA_HOME                             JDK override (17 expected)
#   MADEINHEAVEN_DEPS_URL                 base URL of the pinned build inputs
#   MADEINHEAVEN_DEPS_PROXY               proxy for the downloads
#   https_proxy / http_proxy / no_proxy   standard proxy variables
#
# Produces dist/MadeInHeaven.sh (Android ARM64 ELF64 PIE).
set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
build=$root/build
dist=$root/dist

die() {
    echo "$*" >&2
    exit 1
}

find_ndk() {
    local candidates=() directory sdk
    candidates+=("${ANDROID_NDK_HOME:-}" "${ANDROID_NDK_ROOT:-}")
    for sdk in "${ANDROID_SDK_ROOT:-}" "${ANDROID_HOME:-}" \
               "$HOME/Android/Sdk" "$HOME/android-sdk" \
               /usr/local/lib/android/sdk /opt/android-sdk /opt/android-sdk-linux \
               /mnt/*/Android/Sdk /mnt/*/android-sdk; do
        [ -n "$sdk" ] || continue
        for directory in "$sdk/ndk/"*; do
            [ -d "$directory" ] && candidates+=("$directory")
        done
    done
    for directory in "$HOME/ndk/"* "$HOME/android-ndk-r27c"; do
        [ -d "$directory" ] && candidates+=("$directory")
    done
    # Prefer NDK 27.x, then any NDK that carries the Android 26 cross compiler.
    for directory in "${candidates[@]}"; do
        if [[ $(basename "$directory") == 27.* ]] &&
           [ -x "$directory/toolchains/llvm/prebuilt/linux-x86_64/bin/aarch64-linux-android26-clang" ]; then
            echo "$directory"
            return 0
        fi
    done
    for directory in "${candidates[@]}"; do
        if [ -x "$directory/toolchains/llvm/prebuilt/linux-x86_64/bin/aarch64-linux-android26-clang" ]; then
            echo "$directory"
            return 0
        fi
    done
    return 1
}

find_sdk() {
    local directory
    for directory in "${ANDROID_SDK_ROOT:-}" "${ANDROID_HOME:-}" \
                     "$HOME/Android/Sdk" "$HOME/android-sdk" \
                     /usr/local/lib/android/sdk /opt/android-sdk /opt/android-sdk-linux \
                     /mnt/*/Android/Sdk /mnt/*/android-sdk; do
        [ -n "$directory" ] || continue
        if [ -f "$directory/platforms/android-35/android.jar" ]; then
            echo "$directory"
            return 0
        fi
    done
    return 1
}

find_d8() {
    local directory
    for directory in "$1/build-tools/35.0.0" "$1/build-tools/"*; do
        if [ -f "$directory/lib/d8.jar" ]; then
            echo "$directory/lib/d8.jar"
            return 0
        fi
    done
    return 1
}

find_tool() {
    local path
    if path=$(command -v "$1" 2>/dev/null); then
        echo "$path"
    elif [ -n "${JAVA_HOME:-}" ] && [ -x "$JAVA_HOME/bin/$1" ]; then
        echo "$JAVA_HOME/bin/$1"
    else
        return 1
    fi
}

python=$(find_tool python3) || die "python3 is required"
javac=$(find_tool javac) || die "javac is required (set JAVA_HOME or add a JDK to PATH)"
java=$(find_tool java) || die "java is required (set JAVA_HOME or add a JDK to PATH)"
ndk=$(find_ndk) || die "No NDK found (set ANDROID_NDK_HOME/ANDROID_NDK_ROOT)"
sdk=$(find_sdk) || die "No SDK with platforms/android-35 found (set ANDROID_SDK_ROOT/ANDROID_HOME)"
d8=$(find_d8 "$sdk") || die "No build-tools with lib/d8.jar found under $sdk"
cc=$ndk/toolchains/llvm/prebuilt/linux-x86_64/bin/aarch64-linux-android26-clang
[ -x "$cc" ] || die "Missing NDK cross compiler: $cc"
android=$sdk/platforms/android-35/android.jar

echo "NDK:    $ndk"
echo "SDK:    $sdk"
echo "Java:   $javac"

mkdir -p "$build/kernel" "$build/ui/classes" "$build/ui/dex" "$build/native" "$dist"

echo "== build inputs =="
"$python" "$root/scripts/build.py" deps --build "$build"

echo "== kernel module =="
"$python" "$root/scripts/build.py" kernel --build "$build" --vdso-shadow

echo "== framework UI =="
overlay=$root/src/ui/java/org/madeinheaven/overlay
classes=$build/ui/classes
dex=$build/ui/dex
"$javac" -encoding UTF-8 -source 8 -target 8 -nowarn -classpath "$android" -d "$classes" \
    "$overlay/Controls.java" "$overlay/LucideIcons.java"
"$java" -cp "$d8" com.android.tools.r8.D8 --min-api 26 --lib "$android" --output "$dex" \
    "$classes"/org/madeinheaven/overlay/*.class
cp "$dex/classes.dex" "$build/ui/madeinheaven-ui-105.dex"
"$cc" -std=c11 -O2 -Wall -Wextra -Werror -fPIC -shared \
    "$root/src/ui/ui_agent.c" -o "$build/ui/libmadeinheaven_ui-105.so" -ldl -llog
"$cc" -std=c11 -O2 -Wall -Wextra -Werror -I "$root/src/ui" -I "$root/src/audio" \
    "$root/src/loader/ui_loader.c" -o "$build/ui/madeinheaven-ui-loader" -ldl
sha256sum "$build/ui/madeinheaven-ui-105.dex" \
    "$build/ui/libmadeinheaven_ui-105.so" "$build/ui/madeinheaven-ui-loader"

echo "== audio bridge =="
"$cc" -std=c11 -O2 -Wall -Wextra -Werror -I "$root/src/audio" \
    "$root/src/loader/audio_loader.c" -o "$build/native/madeinheaven-audio-loader" -ldl
"$cc" -std=c11 -O2 -Wall -Wextra -Werror -DSONIC_INTERNAL -fPIC -c -I "$root" \
    "$root/src/audio/audio_service.c" -o "$build/native/audio_service.o"
"$cc" -std=c11 -O2 -Wall -Wextra -Werror -Wno-unused-parameter -DSONIC_INTERNAL -fPIC -c \
    "$root/third_party/sonic/sonic.c" -o "$build/native/sonic.o"
"$cc" -shared "$build/native/audio_service.o" "$build/native/sonic.o" \
    -o "$build/native/libmadeinheaven_audio-67.so" -ldl -llog -lm

echo "== payload =="
pack=(--kernel "$build/kernel" --ui "$build/ui" --native "$build/native"
      --headers "$build/deps/headers" --out "$dist")
"$python" "$root/scripts/pack_release.py" "${pack[@]}"

echo "== single file =="
"$cc" -std=c11 -O2 -Wall -Wextra -Werror -fPIE -pie -I "$dist" \
    "$root/src/loader/release_loader.c" -o "$dist/MadeInHeaven.sh" -lz
"$python" "$root/scripts/pack_release.py" "${pack[@]}" --elf "$dist/MadeInHeaven.sh"

sha256sum "$dist/MadeInHeaven.sh"
echo "Built: $dist/MadeInHeaven.sh"
