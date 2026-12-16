#!/bin/bash
# Mount the standalone Python modules without importing Home Assistant's entry point.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p .local/sboom_lan
for module in api _models _tlv _parsers raw_channel const; do
    source="../sboom_ha/custom_components/sboom_ha/$module.py"
    test -f ".local/sboom_lan/$source"
    ln -sfn "$source" ".local/sboom_lan/$module.py"
done
