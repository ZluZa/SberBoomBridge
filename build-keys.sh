#!/bin/bash
set -eu
cd "$(dirname "$0")"
mkdir -p .local
/usr/bin/swiftc -module-cache-path "$PWD/.local/swift-cache" RemoteKeys.swift -o .local/RemoteKeys
