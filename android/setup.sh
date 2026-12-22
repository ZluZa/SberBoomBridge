#!/bin/bash
# Run in Debian trixie (ARMv7) in the private storage of Termux.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
mkdir -p .local
# CFFI wheels are not consistently available for armhf. Use Debian's matching
# cryptography and CFFI builds. Preserve dependencies in an existing venv.
if ! python3 -c 'from cryptography.hazmat.primitives.ciphers.aead import AESGCM' 2>/dev/null; then
    apt-get update
    apt-get install -y --no-install-recommends python3-cryptography
fi
if [[ ! -x .venv/bin/python ]]; then
    python3 -m venv --system-site-packages .venv
elif ! .venv/bin/python -c 'from cryptography.hazmat.primitives.ciphers.aead import AESGCM' 2>/dev/null; then
    python3 -m venv --without-pip --system-site-packages .venv
fi
.venv/bin/python -m pip install --only-binary=:all: --no-cache-dir -r android/requirements.txt
.venv/bin/python -m pip check
fetch_module() {
    local dir=".local/$1" repo="$2" rev="$3"
    if [[ ! -d "$dir/.git" ]]; then git init -q "$dir"; fi
    if ! git -C "$dir" cat-file -e "$rev^{commit}" 2>/dev/null; then
        git -C "$dir" fetch --no-tags --depth=1 "https://github.com/$repo.git" "$rev"
    fi
    git -C "$dir" checkout -q --detach "$rev"
    test "$(git -C "$dir" rev-parse HEAD)" = "$rev"
    git -C "$dir" diff --quiet HEAD
}
fetch_module ha-sberhome dzerik/ha-sberhome 0839ccef4eabb9e8f42b6944a5d05644ad1361f1
fetch_module sboom_ha TohaRG2/sboom_ha 06d9d733c5e054e28b6055b1268d75fc431e5fa3
ln -sfn ha-sberhome/custom_components/sberhome/aiosber .local/aiosber
bash prepare-lan.sh
.venv/bin/python -c 'import sberbox, av, sys, jwt; assert jwt.algorithms.has_crypto; print("Bridge imports OK", sys.version.split()[0], "PyAV", av.__version__)'
