#!/usr/bin/env bash
# Stops the watchdog, the LLM server and its llama.cpp engines.
#   --all   also stop Caddy (server install)
# Server install with systemd: stops the llm-server service (and llm-caddy with --all). Needs sudo.
set -uo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
DATA="$DIR"
[ -s "$DIR/data-dir.txt" ] && DATA=$(tr -d '\r\n' < "$DIR/data-dir.txt")
ALL=0; [ "${1:-}" = "--all" ] && ALL=1

systemd_on() { [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; }

# Processes started as "<program> ... $2 ..." whose program's name contains $1 (e.g. python, caddy):
# one argument must be exactly $2. Read from /proc, so it works for every user we may stop, and a
# shell or editor that merely mentions the path is never matched.
pids_with() {
    local p args
    for p in /proc/[0-9]*; do
        [ "${p#/proc/}" != "$$" ] || continue
        args=$(tr '\0' '\n' < "$p/cmdline" 2>/dev/null) || continue
        case "$(basename "$(printf '%s\n' "$args" | head -n1)")" in *"$1"*) ;; *) continue ;; esac
        printf '%s\n' "$args" | grep -qxF -- "$2" && echo "${p#/proc/}"
    done
}
# Asks the processes to stop (SIGTERM), waits up to $2 seconds, then forces them.
stop_pids() {
    local pids="$1" wait="${2:-20}"
    [ -n "$pids" ] || return 0
    kill -TERM $pids 2>/dev/null
    for _ in $(seq 1 $((wait * 4))); do
        kill -0 $pids 2>/dev/null || return 0
        sleep 0.25
    done
    kill -KILL $pids 2>/dev/null
}

if [ -f "$DIR/server-mode" ] && [ -f /etc/systemd/system/llm-server.service ] && systemd_on; then
    systemctl stop llm-server.service || echo "Couldn't stop the llm-server service (run with sudo)."
    [ "$ALL" = 0 ] || systemctl stop llm-caddy.service
else
    unit="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/llm-server.service"
    if [ ! -f "$DIR/server-mode" ] && [ -f "$unit" ] && systemctl --user is-active --quiet llm-server.service 2>/dev/null; then
        systemctl --user stop llm-server.service
    fi
fi

# The watchdog first, so it doesn't restart the server we're stopping (it stops the server itself).
stop_pids "$(pids_with python "$DIR/app/supervise.py")" 30
stop_pids "$(pids_with python "$DIR/app/llm_server.py")" 20
# Engines left behind (e.g. after a crash): only ours, by their program's path.
engines=""
for p in /proc/[0-9]*; do
    exe=$(readlink "$p/exe" 2>/dev/null) || continue
    case "$exe" in "$DIR/engine/"*) engines="$engines ${p#/proc/}" ;; esac
done
stop_pids "${engines# }" 5
if [ "$ALL" = 1 ]; then
    stop_pids "$(pids_with caddy "$DIR/caddy/Caddyfile")" 10
    rm -f "$DATA/caddy/caddy.pid"
fi
echo "LLM server stopped."
