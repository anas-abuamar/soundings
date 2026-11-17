#!/usr/bin/env bash
# Local RAG: one-click start for Mac and Linux (on a Mac, double-click start.command, which runs this file).
# The first run sets up Python 3.12 and four small packages inside this folder (.venv/, plus .uv/ if you do not
# already have uv, a Python manager). Delete the folder and it is all gone. Then it opens the app in your browser.
# Options go to the app: ./start.sh --port 9000   or   ./start.sh --no-browser
set -euo pipefail
cd "$(dirname "$0")"
HERE="$(pwd)"
if command -v uv >/dev/null 2>&1; then
  UV="$(command -v uv)"
else
  export UV_INSTALL_DIR="$HERE/.uv/bin" UV_NO_MODIFY_PATH=1 UV_PYTHON_INSTALL_DIR="$HERE/.uv/python" \
         UV_CACHE_DIR="$HERE/.uv/cache"
  UV="$UV_INSTALL_DIR/uv"
  if [ ! -x "$UV" ]; then
    echo "Getting uv, a small Python manager (kept in .uv/) ..."
    if command -v curl >/dev/null; then curl -LsSf https://astral.sh/uv/0.13.5/install.sh | sh >/dev/null
    else wget -qO- https://astral.sh/uv/0.13.5/install.sh | sh >/dev/null; fi
  fi
fi
echo "Checking Python and packages (the first time takes a minute or two) ..."
"$UV" sync --frozen --no-dev --quiet
if ! command -v ollama >/dev/null 2>&1 && [ ! -d /Applications/Ollama.app ]; then
  echo
  echo "  Ollama is not installed yet. It runs the AI models on this computer."
  echo "  Get it free from https://ollama.com/download, open it once, then start Local RAG again."
  echo
fi
exec .venv/bin/python -m localrag serve "$@"
