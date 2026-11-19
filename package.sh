#!/usr/bin/env bash
# Build the zips to share:
#   ./package.sh         ->  ../dist/local-rag-<version>.zip       the program only
#   ./package.sh --lab   ->  ../dist/local-rag-<version>-lab.zip   the program plus the ready-made, already indexed
#                            "Maine Ocean Accounts" collection (built by tools/build_ocean_pack.py from
#                            ../maine-ocean-accounts-db if build/pack does not have it yet)
# Neither zip holds your own collections, chats or notebooks, the Python setup (.venv, .uv), Ollama (.ollama) or
# git history. The lab zip holds NOEP (E16) tables: attach it only to the PRIVATE GitHub release, never share it
# publicly. Bump "version" in pyproject.toml before building a new release.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
NAME="$(basename "$HERE")"
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$HERE/pyproject.toml" | head -1)"
LAB=0
SUFFIX=""
if [ "${1:-}" = "--lab" ]; then LAB=1; SUFFIX="-lab"; shift; fi
OUT="${1:-$HERE/../dist}"
mkdir -p "$OUT"
ZIP="$(cd "$OUT" && pwd)/local-rag-$VERSION$SUFFIX.zip"
PACK="$HERE/build/pack/Maine Ocean Accounts"
if [ $LAB = 1 ] && [ ! -f "$PACK/pack.json" ]; then
  REUSE=()
  [ -f "$HERE/collections/maine-test/index.sqlite" ] && REUSE=(--reuse "$HERE/collections/maine-test/index.sqlite")
  "$HERE/.venv/bin/python" "$HERE/tools/build_ocean_pack.py" "$HERE/../maine-ocean-accounts-db" "$HERE/build/pack" \
    ${REUSE[@]+"${REUSE[@]}"}
fi
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
rsync -a --exclude .git --exclude .venv --exclude .uv --exclude .ollama --exclude collections --exclude build \
      --exclude __pycache__ --exclude .pytest_cache --exclude .DS_Store --exclude docs/screenshots \
      "$HERE/" "$STAGE/$NAME/"
if [ $LAB = 1 ]; then
  mkdir -p "$STAGE/$NAME/collections"
  cp -Rp "$PACK" "$STAGE/$NAME/collections/"   # -p keeps file times, so nothing looks changed after unzipping
fi
rm -f "$ZIP"
(cd "$STAGE" && zip -r -X -q "$ZIP" "$NAME")
echo "$ZIP ($(du -h "$ZIP" | cut -f1 | tr -d ' '))"
