#!/bin/bash
# Rebuild in-place on an Apple Silicon Mac with Homebrew.
set -euo pipefail
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:$HOME/.local/bin:$PATH"
mkdir -p .local
chmod 700 .local
bash build-login.sh
bash build-keys.sh
for formula in uv python@3.12 autoconf automake libtool pkgconf libconfig popt libplist libsodium libgcrypt ffmpeg librespot openssl@3; do
    if [[ "$formula" == uv ]] && command -v uv >/dev/null; then continue; fi
    if ! brew list --versions "$formula" >/dev/null; then brew install "$formula"; fi
done
checkout_dependency() {
    local path=".local/$1" repo="https://github.com/$2.git" rev="$3"
    if [[ ! -d "$path" ]]; then
        git init -q "$path"
        git -C "$path" fetch --depth=1 "$repo" "$rev"
        git -C "$path" checkout --detach FETCH_HEAD
    fi
    [[ "$(git -C "$path" rev-parse HEAD)" == "$rev" ]] || { echo "Проверьте версию $path"; exit 1; }
}
checkout_dependency ha-sberhome dzerik/ha-sberhome 0839ccef4eabb9e8f42b6944a5d05644ad1361f1
checkout_dependency sboom_ha TohaRG2/sboom_ha 06d9d733c5e054e28b6055b1268d75fc431e5fa3
bash prepare-lan.sh
checkout_dependency shairport-sync mikebrady/shairport-sync 28b969a4137090d59c7fc8c18c2e1665d6ef7822
checkout_dependency nqptp mikebrady/nqptp ab8fb67483411640fd7f1e193889482f2421c37c
if [[ ! -L .local/aiosber ]]; then ln -s ha-sberhome/custom_components/sberhome/aiosber .local/aiosber; fi
if [[ ! -x .venv/bin/python ]]; then uv venv .venv --python 3.12; fi
uv pip install --python .venv/bin/python httpx==0.29.0 websockets==15.0.1 av==19.1.0 aiohttp==3.14.5 aiomqtt==2.4.0 zeroconf==0.154.1
(cd .local/nqptp && autoreconf -fi && ./configure && make -j4)
bash build-receiver.sh
cp .local/shairport-sync/shairport-sync .local/airplay1
bash build-receiver.sh --with-airplay-2
cp .local/shairport-sync/shairport-sync .local/airplay2
bash build-airplay-control.sh
.venv/bin/python -m unittest -v
