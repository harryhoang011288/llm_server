#!/usr/bin/env bash
# Sets the admin's sign-in password (12+ characters), or another user's: ./set-password.sh --user name
# Server install: run it with sudo (the data belongs to the llmserver user).
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
DATA="$DIR"
[ -s "$DIR/data-dir.txt" ] && DATA=$(tr -d '\r\n' < "$DIR/data-dir.txt")
cmd=("$DIR/venv/bin/python" "$DIR/app/llm_server.py" set-password --config "$DATA/config.json" "$@")
if [ -f "$DIR/server-mode" ]; then
    [ "$(id -u)" = 0 ] || { echo "Run it with sudo (server install)." >&2; exit 1; }
    exec runuser -u llmserver -- "${cmd[@]}"
fi
exec "${cmd[@]}"
