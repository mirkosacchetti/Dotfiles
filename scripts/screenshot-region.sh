#!/bin/bash
# Copy a slurp-selected region to the clipboard.

SELECTION=$(slurp 2>/dev/null)
[[ -z $SELECTION ]] && exit 0

grim -g "$SELECTION" - | wl-copy || exit 1
notify-send -a Screenshot -u low "Region copied to clipboard"
