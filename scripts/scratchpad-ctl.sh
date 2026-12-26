#!/bin/bash
# Usage: scratchpad-ctl.sh toggle|show CON_ID|hide CON_ID|fit CON_ID|next|prev|close|release|add|move [--else SWAY_COMMAND]
# Scratchpad logic on top of sway's: windows in a fixed order (creation), one
# shown at a time, next/prev swap directly. sway's own `scratchpad show`
# rotates a queue, so which window comes up depends on history, and showing
# one never hides the others; toggle here brings back the last one used.
# With --else, next/prev act only from a focused scratchpad window and run
# SWAY_COMMAND otherwise, so they can share keys with plain focus moves.
# close and release act on the window in front (focused, else the one shown
# on this workspace): close asks it to quit, release tiles it back into the
# workspace, which takes it out of the scratchpad (the inverse of
# `move scratchpad`). add sends the focused window into the scratchpad, move
# does add or release depending on whether the focused window is already a
# scratchpad one. A new app comes up beside one already shown, and hide sends
# back all that are shown here: the scratchpad is one place. fit gives a
# window its size and place again.
# ids, the last one used first
last_file=$XDG_RUNTIME_DIR/scratchpad-last
used() { local rest; rest=$(grep -vx "$1" "$last_file" 2>/dev/null | head -n 30); printf '%s\n' "$1" $rest > "$last_file"; }

# scratchpad windows by creation: "id hidden|here|away focused app_id"
# (hidden = in __i3_scratch, here = shown on the focused workspace)
mapfile -t windows < <(swaymsg -t get_tree | jq -r '
    (first(.. | objects | select(.type? == "workspace" and any(.. | objects; .focused))) | .name) as $cur
    | [.. | objects | select(.type? == "workspace") as $ws | $ws
       | .. | objects | select(.scratchpad_state? and .scratchpad_state != "none")
       | {id, focused, app: (.app_id // ""), where: (if $ws.name == "__i3_scratch" then "hidden"
                               elif $ws.name == $cur then "here" else "away" end)}]
    | sort_by(.id)[] | "\(.id) \(.where) \(.focused) \(.app)"')
ids=() shown=() onhere=() focused= here=
declare -A app
for w in "${windows[@]}"; do
    read -r id where foc name <<< "$w"
    ids+=("$id") app[$id]=$name
    [[ $foc == true ]] && focused=$id
    [[ $where == here ]] && here=$id onhere+=("$id")
    [[ $where != hidden ]] && shown+=("$id")
done
[[ $2 == --else && -z $focused ]] && exec swaymsg "$3" > /dev/null
if [[ $1 == move ]]; then [[ -n $focused ]] && set -- release || set -- add; fi
(( ${#ids[@]} )) || [[ $1 == add ]] || exit 0
last=${ids[0]}
while read -r id; do [[ " ${ids[*]} " == *" $id "* ]] && { last=$id; break; }; done < <(cat "$last_file" 2>/dev/null)

# hide $1 and every other one shown on this workspace, $1 last: the focus then
# goes to the window before and not to another one of the scratchpad
hide() {
    local cmd= id
    for id in "${onhere[@]}"; do [[ $id == "$1" ]] || { used "$id"; cmd+="[con_id=$id] move scratchpad; "; }; done
    used "$1"
    swaymsg "$cmd[con_id=$1] move scratchpad" > /dev/null
}

# show $1 on the focused workspace, sending any other shown one back first;
# resized to 88% of that workspace every time (the SomaFM player has a narrow
# column, so only its height), since a floating window keeps
# the pixel size it got on the output where it was first shown
# the line of one pixel too: a window released and added again has none
show() {
    local cmd= id
    for id in "${shown[@]}"; do
        # already on this workspace: just focus it, no hide/show flicker
        [[ $id == "$1" && $id == "$here" ]] && continue
        cmd+="[con_id=$id] move scratchpad; "
    done
    used "$1"
    swaymsg "$cmd[con_id=$1] focus" > /dev/null
    fit "$1"
}

fit() {
    local size="88 ppt 88 ppt"
    [[ ${app[$1]} == chrome-ligjmebdammehehgjfjfdmibjjkgekfb-Default ]] && size="900 px 88 ppt"
    swaymsg "[con_id=$1] border pixel 1, resize set $size, move position center" > /dev/null
    # the client may answer the resize with a different size (Spotify has a
    # minimum height) after sway already centered the requested one: center
    # again once it has settled
    ( sleep 0.2; swaymsg "[con_id=$1] move position center" > /dev/null ) &
}

# step through ids from the current one (focused, else shown here, else last)
step() {
    local cur=${focused:-${here:-$last}} i n=${#ids[@]}
    for i in "${!ids[@]}"; do [[ ${ids[i]} == "$cur" ]] && break; done
    # nothing up yet: start from the current one instead of skipping it
    [[ -z $focused && -z $here ]] && { show "$cur"; return; }
    show "${ids[(i + $1 + n) % n]}"
}

case $1 in
    toggle)
        # hidden: show it; shown here, focused or not: hide it — a click
        # on the bar never focuses it, so "focused" alone would show it
        # again (resized to this output) instead of hiding it
        if [[ -n ${focused:-$here} ]]; then hide "${focused:-$here}"
        else show "$last"
        fi ;;
    next) step 1 ;;
    prev) step -1 ;;
    show) [[ " ${ids[*]} " == *" $2 "* ]] && show "$2" ;;
    hide) [[ " ${ids[*]} " == *" $2 "* ]] && hide "$2" ;;
    fit) [[ " ${ids[*]} " == *" $2 "* ]] && fit "$2" ;;
    add) if [[ -n $focused ]]; then hide "$focused"
         else
             id=$(swaymsg -t get_tree | jq -r 'first(.. | objects | select(.focused? == true and .type != "workspace") | .id) // empty')
             [[ -z $id ]] || { used "$id"; swaymsg -q "[con_id=$id] move scratchpad"; }
         fi ;;
    close) [[ -n ${focused:-$here} ]] && swaymsg -q "[con_id=${focused:-$here}] kill" ;;
    release) [[ -n ${focused:-$here} ]] && swaymsg -q "[con_id=${focused:-$here}] floating disable, border none" ;;
    *) echo "usage: ${0##*/} toggle|show CON_ID|hide CON_ID|fit CON_ID|next|prev|close|release|add|move [--else SWAY_COMMAND]" >&2; exit 1 ;;
esac
