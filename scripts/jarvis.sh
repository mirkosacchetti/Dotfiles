#!/bin/bash
# Jarvis: OpenCode (opencode, permissions auto-approved) in its own
# terminal, living in the scratchpad like telegram and the players
# (sway's for_window on app_id jarvis). Its home is ~/Agents/Jarvis,
# and it manages it: the character it plays (`character`, loaded by the
# `instructions` in opencode.json there, appended to the system
# prompt), CLAUDE.md with how it works (opencode reads it in place of
# an AGENTS.md), its notes under note/ (the memory, in place of an
# automatic one, which opencode does not have). Each launch starts a
# fresh conversation, unless one is already running. lintel's MCP
# server, configured in opencode.json as well, gives it eyes and
# hands: the bar's widgets, sway's windows, workspaces and outputs,
# screenshots, sway commands, the journal.
#
# tmux-launch.sh runs it in a tmux session: closing the window only
# detaches, launched again it brings the window up or reopens one on
# the running conversation.
#
# opencode has no --add-dir: its tools are not sandboxed to the
# project, so jarvis can work on Dotfiles and lintel anyway.
HOME_DIR=$HOME/Agents/Jarvis

# sway's own PATH may lack ~/.local/bin, where lintel is (opencode is
# in /usr/bin)
export PATH="$HOME/.local/bin:$PATH"
cd "$HOME_DIR" || { notify-send -i dialog-error Jarvis "no $HOME_DIR"; exit 1; }

# a conversation still working in opencode's background service (sent
# there by another client: opencode run, a paired browser, another
# terminal): rejoin it. Claude Code had this as claude --bg / /bg;
# opencode's clients keep no conversation running on their own, so
# only a busy session of the service is left to rejoin
bg=$(opencode api get "/api/session?directory=$HOME_DIR&order=desc" 2>/dev/null |
    jq -r 'first(.data[] | select((.time.busy // 0) > (.time.idle // 0)) | .id) // empty')
if [ -n "$bg" ]; then
    exec /home/m/Dotfiles/scripts/tmux-launch.sh jarvis Jarvis "$HOME_DIR" -- \
        opencode --auto --session "$bg"
fi

# otherwise a fresh conversation
exec /home/m/Dotfiles/scripts/tmux-launch.sh jarvis Jarvis "$HOME_DIR" -- \
    opencode --auto
