#
# ~/.bash_profile
#

_read_home_env() {
  local profile conf key value dir paths="$HOME/.local/bin:$PATH"
  local -a dirs
  profile=$(readlink -f "${BASH_SOURCE[0]}")
  conf=${profile%/*}/../environment.d/10-home.conf
  if [[ -f $conf && -r $conf ]]; then
    while IFS='=' read -r key value; do
      case $key in
        ''|[0-9]*|*[!A-Z_0-9]*) continue ;;
      esac
      value=${value//'${HOME}'/"$HOME"}
      value=${value//'${PATH}'/"$PATH"}
      if [[ $key == PATH ]]; then
        paths=$value
      else
        export "$key=$value"
      fi
    done < "$conf"
  fi

  IFS=: read -r -a dirs <<< "$paths"
  PATH=
  for dir in "${dirs[@]}"; do
    [[ :$PATH: == *":$dir:"* ]] || PATH=${PATH:+$PATH:}$dir
  done
  export PATH
}
_read_home_env
unset -f _read_home_env

[[ -f ~/.bashrc ]] && . ~/.bashrc

# Start sway automatically on tty1. With Xwayland disabled sway no longer
# sets DISPLAY, so WAYLAND_DISPLAY is the guard too: without it every login
# shell opened inside the session (bash -l, Claude Code's shell) started a
# nested sway, with its whole exec list.
if [ -z "$DISPLAY" ] && [ -z "$WAYLAND_DISPLAY" ] && [ "$XDG_VTNR" = "1" ]; then
  exec sway 2> ~/.sway.log
fi
