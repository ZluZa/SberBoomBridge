#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
if [[ ! -s .local/panel.sha256 ]]; then
    echo "Create a panel password first. See README.md." >&2
    exit 1
fi
exec .venv/bin/python sberbox.py
