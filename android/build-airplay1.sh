#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
apt-get update
apt-get install -y --no-install-recommends build-essential autoconf automake libtool pkg-config libconfig-dev libpopt-dev libssl-dev libavcodec-dev libavutil-dev libavformat-dev libswresample-dev
rev=28b969a4137090d59c7fc8c18c2e1665d6ef7822
mkdir -p .local/shairport-sync
cd .local/shairport-sync
git init -q
if ! git cat-file -e "$rev^{commit}" 2>/dev/null; then
    git fetch --depth=1 https://github.com/mikebrady/shairport-sync.git "$rev"
fi
git checkout --detach "$rev"
git diff --quiet "$rev"
autoreconf -fi
./configure --with-ssl=openssl --with-external-mdns --with-stdout --with-ffmpeg
make -j2
./shairport-sync -V
install -m 700 shairport-sync ../airplay1
