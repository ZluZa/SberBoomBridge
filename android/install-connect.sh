#!/bin/bash
# Debian trixie / armhf. No system-wide Raspotify service or Avahi daemon.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
test "$(dpkg --print-architecture)" = armhf
mkdir -p .local/connect
root="$PWD/.local/connect"
tmp="$(mktemp -d)"
cd "$tmp"
apt-get update
apt-get install -y --no-install-recommends curl ca-certificates libpulse0 libasound2t64
curl -fLSs -o player.deb https://github.com/dtcooper/raspotify/releases/download/0.48.4/raspotify_0.48.4.librespot.v0.8.0-99b6088_armhf.deb
echo '47cc9b1d1e75e583a7eb45c2fa24b38cf6ed92f3231443d37f9b2477e32be59b  player.deb' | sha256sum -c -
dpkg-deb -x player.deb player
mkdir deps
cd deps
apt-get download dbus-daemon dbus-session-bus-common dbus-bin libapparmor1 libaudit1 libcap-ng0 libexpat1 libdbus-1-3
for package in *.deb; do dpkg-deb -x "$package" "$root"; done
export LD_LIBRARY_PATH="$root/usr/lib/arm-linux-gnueabihf"
mkdir -p /var/lib/dbus
"$root/usr/bin/dbus-uuidgen" --ensure
"$root/usr/bin/dbus-daemon" --version
binary="$(find ../player -type f -name librespot)"
test -x "$binary"
"$binary" --version
install -m 700 "$binary" /usr/local/bin/librespot
