#!/bin/bash
set -eu
cd "$(dirname "$0")"
pid=$(lsof -nP -t -iTCP@127.0.0.1:5182 -sTCP:LISTEN || true)
if [[ "$pid" =~ ^[0-9]+$ ]] && [[ "$(ps -p "$pid" -o command=)" == *"python"*' bridge.py' || "$(ps -p "$pid" -o command=)" == *"Python"*' bridge.py' ]] && lsof -a -p "$pid" -d cwd -Fn | grep -Fxq "n$PWD"; then
    kill -TERM "$pid"
    echo 'Завершаю SberBoom Bridge'
else
    echo 'Не нашёл работающий сервер из этой папки.'
fi
