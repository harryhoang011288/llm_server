#!/usr/bin/env bash
# Measures how many replies at once this computer can write well, and how a long document holds up the others.
# Takes a few minutes. The server is stopped meanwhile and started again afterwards.
#   --save   use the settings it finds, without it they are only shown
# Server install: run it with sudo.
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
DATA="$DIR"
[ -s "$DIR/data-dir.txt" ] && DATA=$(tr -d '\r\n' < "$DIR/data-dir.txt")
cmd=("$DIR/venv/bin/python" "$DIR/app/llm_server.py" measure --config "$DATA/config.json" "$@")
if [ -f "$DIR/server-mode" ]; then
    [ "$(id -u)" = 0 ] || { echo "Run it with sudo (server install)." >&2; exit 1; }
    cmd=(runuser -u llmserver -- "${cmd[@]}")
fi
trap '"$DIR/run.sh"' EXIT
"$DIR/stop.sh"
"${cmd[@]}"
