#!/bin/bash

ICON=/home/m/Code/Dotfiles/applications/icons/timer.png
STATE=$(lintel-bar get stopwatch)
STATUS=$(jq -r .state <<< "$STATE")
ELAPSED=$(jq -r .elapsed_ms <<< "$STATE")
LINES=()
case $STATUS in
    running) LINES+=($'Cronometro: pausa\tlintel-bar stopwatch pause' $'Cronometro: lap\tlintel-bar stopwatch lap' $'Cronometro: stop\tlintel-bar stopwatch stop') ;;
    paused) LINES+=($'Cronometro: riprendi\tlintel-bar stopwatch resume' $'Cronometro: stop\tlintel-bar stopwatch stop' $'Cronometro: reset\tlintel-bar stopwatch reset') ;;
    stopped)
        if ((ELAPSED > 0)); then
            LINES+=($'Cronometro: ricomincia\tlintel-bar stopwatch start' $'Cronometro: reset\tlintel-bar stopwatch reset')
        else
            LINES+=($'Cronometro: avvia\tlintel-bar stopwatch start')
        fi
        ;;
esac

CHOICE=$(for l in "${LINES[@]}"; do
    printf '%s\0icon\x1f%s\n' "${l%%$'\t'*}" "$ICON"
done | lintel-bar pick stopwatch Cronometro) || exit 0

for l in "${LINES[@]}"; do
    [[ ${l%%$'\t'*} == "$CHOICE" ]] && exec ${l#*$'\t'}
done
