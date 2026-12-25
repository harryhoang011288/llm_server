#!/usr/bin/env bash
# Removes LLM Server: services, firewall rules and the program folder.
# Asks before deleting your data (settings, accounts, chats, models, knowledge base, backups).
#   --yes-delete-data   delete the data too without asking
set -uo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
DATA="$DIR"
[ -s "$DIR/data-dir.txt" ] && DATA=$(tr -d '\r\n' < "$DIR/data-dir.txt")
SERVER=0; [ -f "$DIR/server-mode" ] && SERVER=1
DELETE=""; [ "${1:-}" = "--yes-delete-data" ] && DELETE=y
if [ "$SERVER" = 1 ] && [ "$(id -u)" != 0 ]; then echo "Run it with sudo (server install)." >&2; exit 1; fi

BACKUPS=$("$DIR/venv/bin/python" -c 'import json,sys; print(json.load(open(sys.argv[1])).get("backup_dir") or "")' "$DATA/config.json" 2>/dev/null || true)

"$DIR/stop.sh" --all >/dev/null 2>&1
if [ "$SERVER" = 1 ]; then
    if [ -d /run/systemd/system ]; then systemctl disable --now llm-server.service llm-caddy.service >/dev/null 2>&1; fi
    rm -f /etc/systemd/system/llm-server.service /etc/systemd/system/llm-caddy.service
    [ -d /run/systemd/system ] && systemctl daemon-reload
    if command -v ufw >/dev/null 2>&1; then
        ufw delete allow 80/tcp >/dev/null 2>&1; ufw delete allow 443/tcp >/dev/null 2>&1
    fi
else
    unit="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/llm-server.service"
    if [ -f "$unit" ]; then
        systemctl --user disable --now llm-server.service >/dev/null 2>&1
        rm -f "$unit"; systemctl --user daemon-reload >/dev/null 2>&1
    fi
fi
echo "Services removed."

if [ -z "$DELETE" ]; then
    if [ -t 0 ]; then
        read -r -p "Also delete your data in $DATA${BACKUPS:+ and $BACKUPS} (settings, accounts, chats, models, backups)? [y/N] " DELETE
    else DELETE=n; fi
fi

# A separate data or backup folder can be any folder the user named, so only our own names go. If the
# data folder holds other things, "models" or "files" may be theirs: those are left and listed.
delete_data() {
    local p n shared="" left=""
    if [ -n "$BACKUPS" ]; then
        rm -f "$BACKUPS"/llm-backup-*.zip "$BACKUPS"/llm-backup-*.zip.part
        rm -rf "$BACKUPS/llm-backup-documents"
        rmdir "$BACKUPS" 2>/dev/null
    fi
    if [ "$DATA" = "$DIR" ]; then rm -rf "$DATA"; echo "Data deleted."; return; fi
    for p in "$DATA"/* "$DATA"/.[!.]*; do
        n=${p##*/}
        case "$n" in
            config.json|config.json.*|accounts.db|accounts.db-*|before-restore-*) rm -rf "$p" ;;
            models|knowledge|logs|tools|files|caddy|backups|.cache|.config|.local|.nv|lost+found) ;;
            *) if [ -e "$p" ] || [ -L "$p" ]; then shared=1; fi ;;
        esac
    done
    for n in models knowledge logs tools files caddy backups .cache .config .local .nv; do
        [ -e "$DATA/$n" ] || continue
        if [ -z "$shared" ]; then rm -rf "${DATA:?}/$n"; else left="$left $DATA/$n"; fi
    done
    rmdir "$DATA" 2>/dev/null
    echo "Data deleted."
    [ -z "$left" ] || echo "$DATA also holds other files, so these were left for you to check and delete:$left"
}

if [ "$DATA" != "$DIR" ]; then
    rm -rf "$DIR"
else  # one folder for both: keep the data files, remove the program
    rm -rf "$DIR/app" "$DIR/app.previous" "$DIR/rollback.py" "$DIR/venv" "$DIR"/engine* "$DIR"/.install-* "$DIR/caddy" "$DIR"/*.sh "$DIR/server-mode" "$DIR/data-dir.txt"
fi
case "$DELETE" in
    y|Y|yes) delete_data ;;
    *) echo "Your data is kept in $DATA${BACKUPS:+ (backups: $BACKUPS)}." ;;
esac
if [ "$SERVER" = 1 ]; then
    case "$DELETE" in
        y|Y|yes) userdel llmserver >/dev/null 2>&1; userdel llmcaddy >/dev/null 2>&1 ;;
        *) echo "The llmserver and llmcaddy system users are kept (they own the data). Remove them with userdel." ;;
    esac
fi
echo "LLM Server uninstalled."
