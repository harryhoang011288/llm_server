#!/usr/bin/env bash
# Starts the LLM server (through its watchdog, supervise.py) if it isn't running.
#   Server install with systemd:   sudo ./run.sh   = systemctl start llm-server llm-caddy
#   Server install, no systemd:    sudo ./run.sh   = the same commands as the services, as the
#                                  llmserver / llmcaddy users (e.g. in a container)
#   Desktop install:               ./run.sh        = the systemd user service, or a background process
set -euo pipefail
umask 077      # what the server writes (chats, backups, logs) is for its own account only, as in the systemd units
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
DATA="$DIR"
[ -s "$DIR/data-dir.txt" ] && DATA=$(tr -d '\r\n' < "$DIR/data-dir.txt")
PY="$DIR/venv/bin/python"
PORT=$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1])).get("port", 8000))' "$DATA/config.json" 2>/dev/null || echo 8000)

# During an update the port is open without a server behind it (handover.py): never wait for an answer for long.
up() { [ "${LLM_INSTALL_START:-}" != 1 ] && curl -fsS --max-time 2 -o /dev/null "http://127.0.0.1:$PORT/health" 2>/dev/null; }
systemd_on() { [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; }

if [ -f "$DIR/server-mode" ]; then
    if [ -f /etc/systemd/system/llm-server.service ] && systemd_on; then
        systemctl start llm-server.service llm-caddy.service
    else
        [ "$(id -u)" = 0 ] || { echo "Run it with sudo (server install)." >&2; exit 1; }
        # No systemd: run what the two units run, as the same users, in the background.
        if ! up; then
            touch "$DATA/logs/llmserver-service.log"; chown llmserver:llmserver "$DATA/logs/llmserver-service.log"
            (cd "$DATA" && exec setsid -f setpriv --reuid=llmserver --regid=llmserver --init-groups \
                env -i PATH=/usr/bin:/bin LLM_SERVICE=1 LLM_DATA_DIR="$DATA" HOME="$DATA" PYTHONUNBUFFERED=1 \
                "$PY" "$DIR/app/supervise.py") >> "$DATA/logs/llmserver-service.log" 2>&1 < /dev/null
        fi
        pid=$(cat "$DATA/caddy/caddy.pid" 2>/dev/null || true)
        if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
            (cd "$DATA/caddy" && exec setsid -f setpriv --reuid=llmcaddy --regid=llmcaddy --init-groups \
                --inh-caps=+net_bind_service --ambient-caps=+net_bind_service \
                env -i PATH=/usr/bin:/bin HOME="$DATA/caddy" XDG_DATA_HOME="$DATA/caddy/data" XDG_CONFIG_HOME="$DATA/caddy/config" \
                "$DIR/caddy/caddy" run --config "$DIR/caddy/Caddyfile" --adapter caddyfile --pidfile "$DATA/caddy/caddy.pid") \
                >> "$DATA/caddy/caddy.log" 2>&1 < /dev/null
        fi
    fi
elif ! up; then
    unit="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/llm-server.service"
    if [ -f "$unit" ] && systemctl --user show-environment >/dev/null 2>&1; then
        systemctl --user start llm-server.service
    else
        # A supervisor already running (e.g. started earlier) makes this one exit by itself.
        mkdir -p "$DATA/logs"
        (cd "$DATA" && LLM_DATA_DIR="$DATA" PYTHONUNBUFFERED=1 exec setsid -f "$PY" "$DIR/app/supervise.py") \
            >> "$DATA/logs/supervisor.out.log" 2>&1 < /dev/null
    fi
fi

# The installer checks model readiness itself, including a private handover with no public HTTP yet.
[ "${LLM_INSTALL_START:-}" != 1 ] || exit 0
# The web page comes up in a few seconds; the model keeps loading after that.
for _ in $(seq 1 60); do up && break; sleep 0.5; done
if up; then echo "LLM server is running: http://127.0.0.1:$PORT"
else echo "The LLM server did not start yet. See $DATA/logs (server.err.log, watchdog.log)." >&2; exit 1; fi
