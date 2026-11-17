#!/usr/bin/env bash
# Build the zip to share with the lab:  ./package.sh   ->   ../dist/local-rag-<version>.zip
# It leaves out your collections (their index holds the text of your files), the Python setup (.venv, .uv) and
# caches, so it contains only the program. Bump "version" in pyproject.toml before building a new release.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
NAME="$(basename "$HERE")"
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$HERE/pyproject.toml" | head -1)"
OUT="${1:-$HERE/../dist}"
mkdir -p "$OUT"
ZIP="$(cd "$OUT" && pwd)/local-rag-$VERSION.zip"
rm -f "$ZIP"
cd "$HERE/.."
zip -r -X -q "$ZIP" "$NAME" -x "$NAME/.venv/*" "$NAME/.uv/*" "$NAME/collections/*" "*/__pycache__/*" \
    "$NAME/.pytest_cache/*" "*.DS_Store"
echo "$ZIP ($(du -h "$ZIP" | cut -f1 | tr -d ' '))"
