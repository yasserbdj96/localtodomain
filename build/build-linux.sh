#!/usr/bin/env bash
# Builds dist/localtodomain (one file, no Python needed to run it).
# Build on the oldest Linux you want to run it on. Needs python3 and python3-venv.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."
python3 -m venv build/.venv-linux
build/.venv-linux/bin/pip install -q -r client/requirements.txt pyinstaller
DATA=()
for f in VERSION REPO; do [ -f "$f" ] && DATA+=(--add-data "$PWD/$f:."); done
build/.venv-linux/bin/pyinstaller --onefile --noconfirm --name localtodomain \
  --collect-submodules websockets --collect-submodules httpx "${DATA[@]}" \
  --distpath dist --workpath build/.work --specpath build/.work client/localtodomain.py
echo "Built: dist/localtodomain"
