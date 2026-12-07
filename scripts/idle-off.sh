#!/bin/sh
# swayidle's timeout: the displays off after the idle time, unless an
# external output is on (only the laptop's panel is put to sleep alone).
swaymsg -t get_outputs -r \
  | jq -e 'any(.[]; .active and (.name | startswith("eDP") | not))' >/dev/null && exit 0
swaymsg 'output * power off'
