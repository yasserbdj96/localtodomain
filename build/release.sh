#!/usr/bin/env bash
# Usage: bash build/release.sh 1.1.0
# Sets VERSION, commits, tags v1.1.0 and pushes. GitHub Actions then builds and publishes the release.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."
[[ "${1:-}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "Usage: $0 X.Y.Z"; exit 1; }
echo "$1" > VERSION
git add -A
git commit -m "Release v$1" || true
git tag "v$1"
git push && git push origin "v$1"
