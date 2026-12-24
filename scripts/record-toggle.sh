#!/bin/bash
# Toggle a wf-recorder region recording.
# The bar shows "rec" while it runs.

if pgrep -x wf-recorder >/dev/null; then
  pkill -INT -x wf-recorder
  sleep 0.3
  lintel-bar refresh recording
  notify-send -a Recording -u low "Video saved in ~/Videos"
else
  SELECTION=$(slurp 2>/dev/null)
  [[ -z $SELECTION ]] && exit 0
  mkdir -p "$HOME/Videos"
  wf-recorder -g "$SELECTION" -f "$HOME/Videos/screencast-$(date +%Y%m%d-%H%M%S).mp4" &
  sleep 0.3
  lintel-bar refresh recording
fi
