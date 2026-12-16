#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/opt/homebrew/opt/libtool/libexec/gnubin:$PATH"
export PKG_CONFIG_PATH="/opt/homebrew/opt/openssl@3/lib/pkgconfig:${PKG_CONFIG_PATH:-}"
# Use an isolated copy. The normal receiver may be serving live AirPlay.
tree=$(mktemp -d "$PWD/.local/control-build.XXXXXXXX")
git -C .local/shairport-sync archive 28b969a4137090d59c7fc8c18c2e1665d6ef7822 | tar -xf - -C "$tree"
cp airplay_control.h "$tree/"
cd "$tree"
sed -i '' -e '/^int main(int argc, char \*\*argv) {/i\
#include "airplay_control.h"
' -e '/^  atexit(exit_rtsp_listener);/a\
  bridge_remote_loop();
' shairport.c
grep -q 'bridge_remote_loop();' shairport.c
sed -i '' 's/^if USE_REMOTE_CONTROL$/if USE_AIRPLAY_2/' Makefile.am
autoreconf -fi
./configure --with-os=darwin --with-ssl=openssl --with-dns_sd --with-stdout --with-ffmpeg --with-airplay-2 --with-metadata-pipe
make -j4
./shairport-sync -V
mv shairport-sync ../airplay2-control
