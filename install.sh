#!/usr/bin/env bash
# Soundings, Blue Economy edition: install and start it with one command (Mac and Linux).
#
#     curl -fsSL https://raw.githubusercontent.com/anas-abuamar/soundings/main/install.sh | bash
#
# It downloads the newest Blue Economy edition into ~/Soundings/local-rag and starts it. A download made this way is
# not marked as "from the internet", so macOS shows no security warning. Next time, double-click
# ~/Soundings/local-rag/start.command, or run this command again. To remove it all, double-click uninstall.command
# in the same folder (or run: bash ~/Soundings/local-rag/uninstall.sh).
# Put it somewhere else with: curl -fsSL ... | SOUNDINGS_DIR=~/Documents/Soundings bash
set -euo pipefail
DEST="${SOUNDINGS_DIR:-$HOME/Soundings}"
URL="${SOUNDINGS_URL:-https://github.com/anas-abuamar/soundings/releases/latest/download/soundings-blue-economy.zip}"

if [ "$(uname)" = "Linux" ] && ! command -v ollama >/dev/null 2>&1; then
  echo "Soundings needs Ollama, which runs the AI models. Install it first, then run this again:"
  echo "    curl -fsSL https://ollama.com/install.sh | sh"
  exit 1
fi
if [ -f "$DEST/local-rag/start.sh" ]; then
  echo "Soundings is already in $DEST/local-rag: starting it. When a newer version is out, the app offers to update."
else
  command -v unzip >/dev/null 2>&1 || { echo "Please install unzip first (for example: sudo apt install unzip)."; exit 1; }
  mkdir -p "$DEST"
  TMP="$(mktemp -d)"
  echo "Downloading Soundings, Blue Economy edition (about 17 MB) ..."
  curl -fL --progress-bar -o "$TMP/soundings.zip" "$URL"
  unzip -q "$TMP/soundings.zip" -d "$DEST"
  rm -rf "$TMP"
  echo "Installed in $DEST/local-rag."
fi
echo "Starting it. The first time it downloads what it needs (about 5 GB); keep the browser page open."
echo "To stop Soundings, close this window or press Ctrl+C."
cd "$DEST/local-rag"
exec bash ./start.sh "$@" </dev/null
