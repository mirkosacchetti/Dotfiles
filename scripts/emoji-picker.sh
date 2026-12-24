#!/bin/bash
# Pick an emoji with the bar's picker and copy it to the clipboard.

LINE=$(lintel-bar pick emoji Emoji < "$HOME/Code/Dotfiles/scripts/emoji.txt") || exit 0
[[ -z $LINE ]] && exit 0
printf '%s' "${LINE%% *}" | wl-copy
notify-send -a Emoji -u low "${LINE%% *} copied to clipboard"
