#!/bin/bash
# Mac: double-click to remove Soundings from this computer. It asks before deleting anything.
cd "$(dirname "$0")" && bash ./uninstall.sh "$@"
echo
read -r -p "Press Return to close this window." _
