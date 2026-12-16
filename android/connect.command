#!/bin/bash
# Keep the forwarding socket on loopback. Do not replace any other adb forward.
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
umask 077
mkdir -p .local
target=${1:-}
if [[ -z "$target" && -f .local/adb-target ]]; then
    target=$(cat .local/adb-target)
fi
if [[ -z "$target" ]]; then
    read -r -p "Адрес SberBox (IPv4:порт ADB) " target
fi
if ! [[ "$target" =~ ^(192\.168|10\.[0-9]{1,3}|172\.(1[6-9]|2[0-9]|3[01]))\.[0-9]{1,3}\.[0-9]{1,3}:[0-9]{1,5}$ ]]; then
    echo "Нужен адрес приставки из домашней сети." >&2
    exit 1
fi
if ! nc -z 127.0.0.1 5038; then
    adb -P 5038 server nodaemon >.local/adb.log 2>&1 &
    server=$!
    for attempt in {1..30}; do
        if nc -z 127.0.0.1 5038; then break; fi
        sleep 0.2
    done
fi
adb -P 5038 connect "$target"
model=$(adb -P 5038 -s "$target" shell getprop ro.product.model | tr -d '\r')
if [[ "$model" != SberBox ]]; then echo "Модель SberBox не подтверждена." >&2; exit 1; fi
if ! adb -P 5038 forward --list | awk -v t="$target" '$1==t && $2=="tcp:15183" && $3=="tcp:15183" {ok=1} END{exit !ok}'; then
    adb -P 5038 -s "$target" forward --no-rebind tcp:15183 tcp:15183
fi
printf '%s\n' "$target" > .local/adb-target
url=http://127.0.0.1:15183/
if ! curl --noproxy '*' -sS -D - -o /dev/null --max-time 8 "$url" | grep -i 'WWW-Authenticate: Basic realm="SberBox Bridge"' >/dev/null; then
    echo 'Запустите Bridge из Termux и откройте http://127.0.0.1:15183/.' >&2
    exit 1
fi
echo "Панель $url · пользователь bridge"
if [[ "${BRIDGE_NO_OPEN:-}" != 1 ]]; then open "$url"; fi
if [[ -n "${server:-}" ]]; then
    echo 'Оставьте это окно открытым на время работы с панелью.'
    wait "$server"
fi
