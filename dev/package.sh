#!/usr/bin/env bash
# Build the zips to share:
#   dev/package.sh         ->  ../dist/soundings-<version>.zip               the program only
#   dev/package.sh --lab   ->  ../dist/soundings-<version>-blue-economy.zip  the Blue Economy edition: the program plus
#                            the ready-made, already indexed "Maine Blue Economy" and "Maine data library"
#                            collections (built by dev/build_ocean_pack.py from ../maine-ocean-accounts-db if
#                            build/pack does not have them)
# Neither zip holds your own collections, chats or notebooks, the Python setup (.venv, .uv), Ollama (.ollama) or
# git history. Both are public. Bump "version" in pyproject.toml (and in uv.lock) before building a new release.
# The zip's top folder is always local-rag, whatever this folder is called (a worktree, say).
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"  # the repository root (this script is in dev/)
NAME="local-rag"
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$HERE/pyproject.toml" | head -1)"
LAB=0
SUFFIX=""
if [ "${1:-}" = "--lab" ]; then LAB=1; SUFFIX="-blue-economy"; shift; fi
OUT="${1:-$HERE/../dist}"
mkdir -p "$OUT"
ZIP="$(cd "$OUT" && pwd)/soundings-$VERSION$SUFFIX.zip"
PACK="$HERE/build/pack/Maine Blue Economy"
LIBRARY="$HERE/build/pack/Maine data library"
if [ $LAB = 1 ] && { [ ! -f "$PACK/pack.json" ] || [ ! -f "$LIBRARY/pack.json" ]; }; then
  REUSE=()
  [ -f "$HERE/collections/maine-test/index.sqlite" ] && REUSE=(--reuse "$HERE/collections/maine-test/index.sqlite")
  "$HERE/.venv/bin/python" "$HERE/dev/build_ocean_pack.py" "$HERE/../maine-ocean-accounts-db" "$HERE/build/pack" \
    ${REUSE[@]+"${REUSE[@]}"}
fi
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
# Only what people use goes in: no developer files (dev/: tests, this script, the collection builder), no
# install.sh (it is fetched from GitHub), no website (docs/index.html, docs/screenshots), no git settings.
rsync -a --exclude .git --exclude .venv --exclude .uv --exclude .ollama --exclude collections --exclude build \
      --exclude /dev --exclude /install.sh --exclude /docs/index.html --exclude .gitattributes --exclude .gitignore \
      --exclude __pycache__ --exclude .pytest_cache --exclude .DS_Store --exclude docs/screenshots \
      "$HERE/" "$STAGE/$NAME/"
if [ $LAB = 1 ]; then
  mkdir -p "$STAGE/$NAME/collections"
  cp -Rp "$PACK" "$LIBRARY" "$STAGE/$NAME/collections/"   # -p keeps file times: nothing looks changed after unzipping
fi
rm -f "$ZIP"
(cd "$STAGE" && zip -r -X -q "$ZIP" "$NAME")
echo "$ZIP ($(du -h "$ZIP" | cut -f1 | tr -d ' '))"
