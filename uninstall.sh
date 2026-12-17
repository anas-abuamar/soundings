#!/usr/bin/env bash
# Soundings: remove it from this computer (Mac and Linux; on a Mac, double-click uninstall.command).
# It asks before each step:
#   1. the AI models Soundings downloads (embeddinggemma and the gemma4 sizes), which Ollama keeps in ~/.ollama;
#      models you added yourself are left alone and listed;
#   2. this folder: the app, its Python, its own copy of Ollama, and your chats, notebooks and collections.
# Nothing else on the computer is touched.
set -u
cd "$(dirname "$0")"
HERE="$(pwd)"
API="http://${OLLAMA_HOST:-127.0.0.1:11434}"  # Ollama's own setting, if you changed it
MODELS="embeddinggemma gemma4:e2b gemma4:e4b gemma4:26b"

ask() {  # ask "question": true when the answer is yes
  local a
  read -r -p "$1 [yes/no] " a || return 1
  case "$a" in y|Y|yes|Yes|YES) return 0 ;; *) return 1 ;; esac
}
api() { curl -s -m 30 "$@"; }

echo "Remove Soundings from this computer"
echo "==================================="
running_here() {  # is the Soundings of this folder running? (its process works in this folder)
  local pid cwd real
  real="$(pwd -P)"
  for pid in $(pgrep -f "localrag serve" 2>/dev/null); do
    cwd="$(readlink "/proc/$pid/cwd" 2>/dev/null || lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')"
    [ "$cwd" = "$real" ] && return 0
  done
  return 1
}
if running_here; then
  echo "Soundings seems to be running. Close its window (or press Ctrl+C in it) first, then run this again."
  exit 1
fi

# 1. The models -------------------------------------------------------------------------------------------------
OLLAMA=""
for c in "$HERE/.ollama/bin/ollama" "$(command -v ollama 2>/dev/null)" "/Applications/Ollama.app/Contents/Resources/ollama"; do
  if [ -n "$c" ] && [ -x "$c" ]; then OLLAMA="$c"; break; fi
done
STARTED=""
if ! api "$API/api/version" >/dev/null 2>&1 && [ -n "$OLLAMA" ]; then
  "$OLLAMA" serve >/dev/null 2>&1 &
  STARTED=$!
  for _ in $(seq 1 20); do api "$API/api/version" >/dev/null 2>&1 && break; sleep 0.5; done
fi
if api "$API/api/version" >/dev/null 2>&1; then
  INSTALLED="$(api "$API/api/tags" | grep -o '"name":"[^"]*"' | sed 's/"name":"//; s/"$//')"
  FOUND=""
  for m in $MODELS; do
    if printf '%s\n' "$INSTALLED" | grep -qx -e "$m" -e "$m:latest"; then FOUND="$FOUND $m"; fi
  done
  if [ -n "$FOUND" ]; then
    echo
    echo "AI models Soundings downloads, found on this computer:$FOUND"
    echo "(If you used any of these before Soundings, with Ollama or another app, answer no to keep them.)"
    if ask "Remove these models?"; then
      for m in $FOUND; do
        api -X DELETE "$API/api/delete" -d "{\"model\": \"$m\", \"name\": \"$m\"}" >/dev/null && echo "  removed $m"
      done
    fi
  else
    echo "None of the models Soundings downloads are on this computer."
  fi
  OTHERS="$(printf '%s\n' "$INSTALLED" | grep -v -x -e embeddinggemma:latest -e embeddinggemma \
            -e 'gemma4:e2b' -e 'gemma4:e4b' -e 'gemma4:26b' | grep -v '^$')"
  if [ -n "$OTHERS" ]; then
    echo
    echo "Other models stay on this computer (remove them in Ollama if you want):"
    printf '  %s\n' $OTHERS
  fi
else
  echo "Ollama is not available, so the models could not be checked. They are kept in $HOME/.ollama/models."
fi
if [ -n "$STARTED" ]; then kill "$STARTED" 2>/dev/null; wait "$STARTED" 2>/dev/null; fi

# 2. This folder ------------------------------------------------------------------------------------------------
echo
SIZE="$(du -sh "$HERE" 2>/dev/null | cut -f1)"
echo "This folder: $HERE ($SIZE)"
echo "It holds the app, its Python, its own Ollama if it downloaded one, and your chats, notebooks and collections."
if ask "Delete this folder? This cannot be undone."; then
  cd / && rm -rf "$HERE" && echo "Deleted $HERE."
  PARENT="$(dirname "$HERE")"
  [ "$(basename "$PARENT")" = "Soundings" ] && rmdir "$PARENT" 2>/dev/null
else
  echo "Kept the folder."
fi
echo
echo "Done."
