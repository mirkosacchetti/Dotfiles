#!/bin/bash
# Timer, for the launcher entry, in the bar's picker. Type a countdown and
# Enter: "7" (minutes), "90s", "1h30m", then a label if wanted ("25 Tea";
# the label is the countdown's key, "Countdown" without one). Or pick a
# line: the pomodoro's commands for the state it is in, and the running
# countdowns to stop. The bar shows the pomodoro and the countdowns while
# they run.

ICON=/home/m/Code/Dotfiles/applications/icons/timer.png

# "text<TAB>command"
LINES=()
case $(lintel-bar get pomodoro | jq -r .state) in
    stopped) LINES+=($'Pomodoro: start\tlintel pomodoro start') ;;
    paused) LINES+=($'Pomodoro: resume\tlintel pomodoro resume' $'Pomodoro: skip\tlintel pomodoro skip' $'Pomodoro: stop\tlintel pomodoro stop') ;;
    *) LINES+=($'Pomodoro: pause\tlintel pomodoro pause' $'Pomodoro: skip\tlintel pomodoro skip' $'Pomodoro: stop\tlintel pomodoro stop') ;;
esac
while IFS= read -r label; do
    [[ $label ]] && LINES+=("Stop: $label"$'\t'"lintel-bar timer stop $label")
done < <(lintel-bar get timer | jq -r '.items[].label')

CHOICE=$(for l in "${LINES[@]}"; do
    printf '%s\0icon\x1f%s\n' "${l%%$'\t'*}" "$ICON"
done | lintel-bar pick timer Timer --text) || exit 0

for l in "${LINES[@]}"; do
    [[ ${l%%$'\t'*} == "$CHOICE" ]] && exec ${l#*$'\t'}
done

# typed: a duration, then the label
read -r duration label <<< "$CHOICE"
[[ $duration =~ ^[0-9]+$ ]] && duration+=m
exec lintel-bar timer "$duration" "${label:-Countdown}"
