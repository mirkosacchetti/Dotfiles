#!/bin/bash
set -u
state=${XDG_STATE_HOME:-$HOME/.local/state}/lintel-ui
config=${XDG_CONFIG_HOME:-$HOME/.config}
colors=$(dirname "$(realpath "$0")")/../linux

read_mode() {
    mode=dark theme=lintel
    if [[ -f $state/mode && -r $state/mode ]]; then
        read -r mode theme _ < "$state/mode"
    fi
    [[ $mode == light || $mode == dark ]] || { mode=dark; theme=lintel; }
    [[ $theme == nord ]] || theme=lintel
    look=$mode
    [[ $theme == nord ]] && look=nord-$mode
}

case ${1-} in
status)
    read_mode
    on=false info=Off
    if [[ $mode == light ]]; then on=true info=On; fi
    printf '{"on":%s,"info":"%s","theme":"%s"}\n' "$on" "$info" "$theme"
    exit 0 ;;
theme) [[ ${2-} == lintel || ${2-} == nord ]] || exit 2 ;;
toggle|light|dark|again) ;;
*) echo "usage: mode.sh status|toggle|light|dark|theme lintel|nord|again" >&2; exit 2 ;;
esac

failed=()
brief() {
    timeout -k 1 2 "$@"
}

setting() {
    local schema=org.gnome.desktop.interface
    brief gsettings set "$schema" "$1" "$2" &&
        [[ $(brief gsettings get "$schema" "$1") == "'$2'" ]] || failed+=("$1")
}

install_colors() {
    local target=$config/$2 tmp
    brief mkdir -p "${target%/*}" &&
        tmp=$(brief mktemp "$target.XXXXXX") &&
        brief cp "$colors/$1" "$tmp" &&
        brief mv -fT "$tmp" "$target" || failed+=("${1%%/*}")
}

apply() {
    local gtk=Adwaita commands tmp
    read_mode
    case $1 in
        restore) look=dark mode=dark ;;
        toggle) if [[ $mode == light ]]; then mode=dark; else mode=light; fi ;;
        theme) theme=$2 ;;
        dark|light) mode=$1 ;;
    esac
    if [[ $1 != again && $1 != restore ]]; then
        if [[ $theme == nord ]]; then mode+=" nord"; fi
        tmp=$(brief mktemp "$state/mode.XXXXXX") &&
            printf '%s\n' "$mode" > "$tmp" &&
            brief mv -fT "$tmp" "$state/mode" || failed+=('mode file')
        brief lintel-bar refresh mode || failed+=('Control System')
        read_mode
    fi
    [[ $mode == dark ]] && gtk=Adwaita-dark
    setting color-scheme "prefer-$mode"
    setting gtk-theme "$gtk"
    install_colors "alacritty/$look.toml" alacritty/current.toml
    install_colors "btop/themes/$look.theme" btop/themes/current.theme
    install_colors "helix/themes/desktop-$look.toml" helix/themes/current.toml
    install_colors "zathura/colors-$look" zathura/colors-current
    install_colors "sway/colors-$look" sway/colors-current
    commands=$(brief paste -sd ';' "$colors/sway/colors-$look") &&
        brief swaymsg -q "$commands" || failed+=('Sway')
}

if brief mkdir -p "$state" && exec 9>>"$state/desktop.lock" && flock 9; then
    [[ -f $0 ]] || exit 0
    if [[ -e $state/desktop-before/returning ]]; then
        apply restore 9>&-
    else
        apply "$@" 9>&-
    fi
else
    failed+=('mode file')
fi
if ((${#failed[@]})); then
    printf -v steps '%s, ' "${failed[@]}"
    message="Could not update ${steps%, }"
    echo "$message" >&2
    brief notify-send 9>&- 'Desktop colors' "$message"
    exit 1
fi
