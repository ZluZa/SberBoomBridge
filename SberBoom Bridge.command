#!/bin/bash
cd "$(dirname "$0")" || exit 1
export PATH="/opt/homebrew/bin:$HOME/.local/bin:$PATH"
echo 'SberBoom Bridge · для остановки нажмите Control+C'
if [[ ! -x .venv/bin/python || ! -x .local/airplay2 ]]; then
    echo 'Сначала выполните bash setup.sh'
    exit 1
fi
if [[ ! -x .local/SberLogin || SberLogin.swift -nt .local/SberLogin ]]; then
    bash build-login.sh || exit 1
fi
if [[ ! -x .local/RemoteKeys || RemoteKeys.swift -nt .local/RemoteKeys ]]; then
    bash build-keys.sh || exit 1
fi
( for i in {1..20}; do
    if curl --silent --fail http://127.0.0.1:5182/state >/dev/null; then
        open http://127.0.0.1:5182/
        exit
    fi
    sleep 1
done ) &
exec .venv/bin/python bridge.py
