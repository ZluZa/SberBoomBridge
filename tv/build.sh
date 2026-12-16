#!/bin/bash
set -eu
cd "$(dirname "$0")/.."
LLVM=${LLVM:-/opt/homebrew/opt/llvm/bin}
mkdir -p .local/ndk/compat
# The AAudio header only needs clockid_t from time.h.
echo 'typedef int clockid_t;' > .local/ndk/compat/time.h
for abi in arm-linux-androideabi aarch64-linux-android; do
    libs=".local/ndk/lib/$abi/26"
    linker=/system/bin/linker
    target=armv7a-linux-androideabi26
    if [[ "$abi" = aarch64-linux-android ]]; then
        target=aarch64-linux-android26
        linker=/system/bin/linker64
    fi
    "$LLVM/clang" --target="$target" -Oz -std=c11 -ffreestanding -fPIE -fstack-protector-strong \
        -I.local/ndk/compat -I.local/ndk/include '-D__INTRODUCED_IN(api)=' \
        -c tv/player.c -o ".local/ndk/$abi.o"
    "$LLVM/ld.lld" -pie -z relro -z now -z noexecstack -z max-page-size=16384 \
        --dynamic-linker "$linker" "$libs/crtbegin_dynamic.o" ".local/ndk/$abi.o" \
        -L"$libs" -laaudio -lc "$libs/crtend_android.o" -o ".local/player-$abi"
    "$LLVM/llvm-readelf" -d ".local/player-$abi" | grep NEEDED
done
