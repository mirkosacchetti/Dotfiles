#!/bin/bash
# The Operator (once Jarvis): the Creator's first contact with the
# machine's projects and their teams, in its own terminal living in the
# scratchpad like telegram and the players (sway's for_window on app_id
# operator). Its home is ~/Code/Agents/Operator: the role (AGENTS.md,
# with how it keeps what it knows; agent.toml; read by lintel too), the
# skills (skills/) and its tools (scripts/). No CLAUDE.md: it is told what every agent follows
# (~/Code/Agents/AGENTS.md) and its role here.
# lintel's MCP server gives it eyes and hands on the desktop: the bar's
# widgets, sway's windows, screenshots, sway commands, the journal.
#
#   operator.sh          Claude Code, Opus 5.5 high
#   operator.sh codex    Codex, Astra high: when Anthropic's quota is
#                        spent
# (the models are written here: the role's agent.toml names only its type)
#
# Each launch starts a fresh conversation, unless one is already running:
# tmux-launch.sh runs it in a tmux session, so closing the window only
# detaches, and launched again it brings the window up or reopens one on
# the running conversation. Personal: nothing asks before it acts.
HOME_DIR=$HOME/Code/Agents/Operator
self=$(readlink -f "$0")
LINTEL=$HOME/.local/bin/lintel

# sway's own PATH may lack ~/.local/bin, where lintel and claude are
export PATH="$HOME/.local/bin:$PATH"
cd "$HOME_DIR" || { notify-send -i dialog-error Operator "no $HOME_DIR"; exit 1; }
launch=/home/m/Code/Dotfiles/scripts/tmux-launch.sh

# The session runs this script again (--run HARNESS) to start the
# harness: what it is told (some tens of KB) is read there, inside, since
# tmux refuses a command that long ("command too long").
if [ "$1" = --run ]; then
    # what every agent follows
    common=$(cat ../AGENTS.md)
    case "$2" in
    claude)
        mcp=$(printf '{"mcpServers":{"lintel":{"command":"%s","args":["mcp"]}}}' "$LINTEL")
        exec claude --model claude-opus-5-5 --effort high \
            --permission-mode bypassPermissions --mcp-config "$mcp" \
            --append-system-prompt "$common

$(cat AGENTS.md)"
        ;;
    codex)
        # Codex reads AGENTS.md here (the role) by itself
        json=$(printf '%s' "$common" | jq -Rs .)
        exec codex -C "$HOME_DIR" -m gpt-6.2-astra -c model_reasoning_effort='"high"' \
            --dangerously-bypass-approvals-and-sandbox \
            -c "developer_instructions=$json" \
            -c "mcp_servers.lintel.command=\"$LINTEL\"" -c 'mcp_servers.lintel.args=["mcp"]'
        ;;
    esac
    exit 2
fi

case "${1:-claude}" in
claude | codex)
    exec "$launch" operator Operator "$HOME_DIR" -- "$self" --run "${1:-claude}"
    ;;
*)
    notify-send -i dialog-error Operator "unknown harness: $1 (claude, codex)"
    exit 2
    ;;
esac
