#!/bin/bash
set -eu
cd "$(dirname "$0")/.local/shairport-sync"
export PATH="/opt/homebrew/bin:/opt/homebrew/opt/libtool/libexec/gnubin:$PATH"
export PKG_CONFIG_PATH="/opt/homebrew/opt/openssl@3/lib/pkgconfig:${PKG_CONFIG_PATH:-}"
autoreconf -fi
./configure --with-os=darwin --with-ssl=openssl --with-dns_sd --with-stdout --with-ffmpeg "$@"
make -j4
./shairport-sync -V
