#!/usr/bin/env bash
# shellcheck disable=SC2155
#
# LLM Server - one-file installer for Linux (Ubuntu 22.04 / 24.04; other distros with
# Python 3.10+, systemd and glibc should work too). NVIDIA GPU or CPU only.
#
# Two ways to install:
#   * Desktop mode (default): for your own user, no root needed. The server runs as a
#     systemd user service (or with run.sh when there is no systemd). No tray icon on Linux.
#   * Server mode (--server-mode --domain chat.example.com): a cloud VM reached at a public
#     HTTPS address. Run as root (sudo). Installs two systemd services: llm-server (the
#     server and its watchdog) and llm-caddy (HTTPS with automatic certificates).
#
# Installs:
#   * A Python virtual environment with the server's packages (Python 3.10+ from the system)
#   * The official llama.cpp engine (a tested release): the CUDA build with an NVIDIA GPU (CUDA 13 with
#     an R580+ driver, else CUDA 12), the CPU build without one (or with --cpu)
#   * A model picked for the GPU's memory, or for the RAM and cores without a GPU
#     (CPU: Qwen3.5 4B; 2B with little RAM; 9B with 12+ cores and 24 GB+), its vision file
#     and a small embedding model (~140 MB)
#   * Server mode: Caddy (from its GitHub releases, SHA-512 checked), systemd services,
#     system users llmserver / llmcaddy, daily backups, ufw rules for 80/443 if ufw is on
#
# Run it:
#   bash install.sh                                            # desktop mode
#   sudo bash install.sh --server-mode --domain chat.example.com --data-dir /srv/llm-data
#
# Options (all optional):
#   --install-dir <path>   default: ~/.local/share/llm-server (desktop) or /opt/llm-server (server)
#   --data-dir <path>      settings, accounts, models, knowledge base, logs, backups. Default: the
#                          install folder (desktop) or /var/lib/llm-server (server)
#   --port <n>             default 8000 (on a server only reachable from the VM itself)
#   --ctx <n>              context length (default: from GPU memory / RAM; kept on updates)
#   --parallel <1..4|6|8>  replies at once (default: from GPU memory / RAM; kept on updates)
#   --cpu                  run the engine on the processor even if there is an NVIDIA GPU
#   --threads <n>          CPU threads for the engine (default: llama.cpp's choice)
#   --model-url <url>      a different .gguf to download
#   --model-file <path>    use a .gguf you already have (copied into the models folder)
#   --vision-url <url>     vision file to download (repeat for fallbacks)
#   --embed-url <url>      embedding model to download
#   --embed-file <path>    use an embedding .gguf you already have
#   --no-model / --no-vision / --no-embeddings
#   --no-draft             don't download the draft model (GPUs with 12 GB+ get a small one that speeds up replies)
#   --api-key <key>        require this key for the API from other devices
#   --password <pw>        admin sign-in password (12+ characters; or set LLM_PASSWORD).
#                          Server mode asks if none is set.
#   --listen-all           desktop only: allow other devices on your network (set --api-key too!)
#   --no-service           desktop only: don't create the systemd user service (use run.sh)
#   --backup-dir <path>    daily backups (default: <data>/backups, or the folder set before); "off" turns them off
#   --backup-keep <n>      backups to keep, default 14 on a server and 7 on a desktop
#   --no-backup            don't back up the data before an update
#   --engine-tag <bNNNN>   a llama.cpp release tag (default: the tested release)
#   --engine-file <tgz>    use a llama.cpp Linux build you already downloaded (no GitHub needed)
#   --check-only           only check this machine (disk space, ports, downloads...) and change nothing
#   Server mode:
#   --server-mode          systemd services behind Caddy (HTTPS on ports 80/443)
#   --domain <name>        the public name, e.g. chat.example.com (its DNS A record -> this VM)
#   --acme-email <email>   optional: for Let's Encrypt expiry notices
#   --tls-internal         use Caddy's own local certificate authority instead of Let's Encrypt
#                          (testing, or a private network; browsers won't trust it by default)
#   --proxy-port <n>       internal port Caddy forwards to, default 8001 (127.0.0.1 only)
#   --caddy-version <vX>   a Caddy release (default: the latest)
#   --caddy-file <path>    use a caddy binary you already have (no GitHub needed)
#   --no-systemd           don't use systemd even if it is running (start with run.sh)
#
# Running it again updates the server and the engine, and keeps your model and data.
# What it prints is kept in <data>/logs/install.log, without the password and the API key.

set -euo pipefail
umask 022

# ------------------------------------------------------------------ options

SERVER_MODE=0; DOMAIN=""; ACME_EMAIL=""; TLS_INTERNAL=0; PROXY_PORT=8001; PROXY_PORT_SET=0
INSTALL_DIR=""; DATA_DIR=""; PORT=8000; CTX=""; PARALLEL=""; FORCE_CPU=0; THREADS=""
MODEL_URL=""; MODEL_FILE=""; VISION_URLS=(); EMBED_FILE=""
EMBED_URL="https://huggingface.co/hotchpotch/bekko-embedding-v1-a25m-GGUF/resolve/e66a79ccc629ecce20a9c54c55bf3d5a8d7a4b13/bekko-embedding-v1-a25m-Q8_0.gguf"
EMBED_BEFORE="nomic-embed-text-v1.5.Q8_0.gguf"   # the default until December 2026: mainly for English, so an update replaces it
EMBED_URL_SET=0; NO_MODEL=0; NO_VISION=0; NO_DRAFT=0; NO_EMBEDDINGS=0; API_KEY=""; API_KEY_SET=0; PASSWORD="${LLM_PASSWORD:-}"
LISTEN_ALL=0; NO_SERVICE=0; BACKUP_DIR=""; BACKUP_KEEP=""; NO_BACKUP=0; PORT_SET=0
ENGINE_TAG=""; ENGINE_FILE=""; CADDY_VERSION=""; CADDY_FILE=""; NO_SYSTEMD=0; CHECK_ONLY=0
GIVEN=("$@")

usage() { sed -n '2,67p' "$0" 2>/dev/null | sed 's/^# \{0,1\}//'; }

need_value() { [ $# -ge 2 ] && [ -n "$2" ] || { echo "Option $1 needs a value." >&2; exit 2; }; }
while [ $# -gt 0 ]; do
    case "$1" in
        --server-mode) SERVER_MODE=1 ;;
        --domain) need_value "$@"; DOMAIN="$2"; shift ;;
        --acme-email) need_value "$@"; ACME_EMAIL="$2"; shift ;;
        --tls-internal) TLS_INTERNAL=1 ;;
        --proxy-port) need_value "$@"; PROXY_PORT="$2"; PROXY_PORT_SET=1; shift ;;
        --install-dir) need_value "$@"; INSTALL_DIR="$2"; shift ;;
        --data-dir) need_value "$@"; DATA_DIR="$2"; shift ;;
        --port) need_value "$@"; PORT="$2"; PORT_SET=1; shift ;;
        --ctx) need_value "$@"; CTX="$2"; shift ;;
        --parallel) need_value "$@"; PARALLEL="$2"; shift ;;
        --cpu) FORCE_CPU=1 ;;
        --threads) need_value "$@"; THREADS="$2"; shift ;;
        --model-url) need_value "$@"; MODEL_URL="$2"; shift ;;
        --model-file) need_value "$@"; MODEL_FILE="$2"; shift ;;
        --vision-url) need_value "$@"; VISION_URLS+=("$2"); shift ;;
        --embed-url) need_value "$@"; EMBED_URL="$2"; EMBED_URL_SET=1; shift ;;
        --embed-file) need_value "$@"; EMBED_FILE="$2"; shift ;;
        --no-model) NO_MODEL=1 ;;
        --no-vision) NO_VISION=1 ;;
        --no-draft) NO_DRAFT=1 ;;
        --no-embeddings) NO_EMBEDDINGS=1 ;;
        --api-key) need_value "$@"; API_KEY="$2"; API_KEY_SET=1; shift ;;
        --password) need_value "$@"; PASSWORD="$2"; shift ;;
        --listen-all) LISTEN_ALL=1 ;;
        --no-service) NO_SERVICE=1 ;;
        --backup-dir) need_value "$@"; BACKUP_DIR="$2"; shift ;;
        --no-backup) NO_BACKUP=1 ;;
        --backup-keep) need_value "$@"; BACKUP_KEEP="$2"; shift ;;
        --engine-tag) need_value "$@"; ENGINE_TAG="$2"; shift ;;
        --caddy-version) need_value "$@"; CADDY_VERSION="$2"; shift ;;
        --engine-file) need_value "$@"; ENGINE_FILE="$2"; shift ;;
        --caddy-file) need_value "$@"; CADDY_FILE="$2"; shift ;;
        --no-systemd) NO_SYSTEMD=1 ;;
        --check-only) CHECK_ONLY=1 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1 (see --help)" >&2; exit 2 ;;
    esac
    shift
done

# ------------------------------------------------------------------ helpers

TTY=0; [ ! -t 1 ] || TTY=1
if [ "$TTY" = 1 ]; then C_STEP=$'\e[36m'; C_WARN=$'\e[33m'; C_OK=$'\e[32m'; C_ERR=$'\e[31m'; C_OFF=$'\e[0m'
else C_STEP=""; C_WARN=""; C_OK=""; C_ERR=""; C_OFF=""; fi
step() { echo; echo "${C_STEP}==> $*${C_OFF}"; }
info() { echo "    $*"; }
warn() { echo "${C_WARN}    WARNING: $*${C_OFF}"; }
die() { echo; echo "${C_ERR}Installation failed: $*${C_OFF}" >&2
        echo "${C_ERR}Fix the problem above and run the installer again; finished steps are skipped.${C_OFF}" >&2; exit 1; }
trap 'die "a command failed (line $LINENO)"' ERR

is_int() { [[ "$1" =~ ^[0-9]+$ ]]; }
abspath() { case "$1" in /*) printf '%s\n' "$1" ;; *) printf '%s/%s\n' "$(pwd)" "$1" ;; esac; }

# Downloads with resume support; fails if the server says no.
get_file() {
    local url="$1" out="$2" part="$2.part" show="-sS"
    [ "$TTY" = 1 ] && show="--progress-bar"
    if ! curl -L --fail --retry 3 --retry-delay 2 $show -C - -o "$part" "$url"; then
        [ -s "$part" ] || { rm -f "$part"; return 1; }   # nothing came: not available
        info "Download interrupted, retrying from the start..."
        rm -f "$part"
        curl -L --fail --retry 3 --retry-delay 2 $show -o "$part" "$url" || { rm -f "$part"; return 1; }
    fi
    mv -f "$part" "$out"
}

# GitHub: the latest release's tag, from the API or (if the API is rate-limited) the web redirect.
latest_tag() {
    local repo="$1" tag=""
    tag=$(curl -fsSL -H "Accept: application/vnd.github+json" -H "User-Agent: llm-server-installer" \
          "https://api.github.com/repos/$repo/releases/latest" 2>/dev/null \
          | "$SYS_PY" -c 'import json,sys; print(json.load(sys.stdin).get("tag_name",""))' 2>/dev/null) || tag=""
    if [ -z "$tag" ]; then
        tag=$(curl -fsSI "https://github.com/$repo/releases/latest" 2>/dev/null \
              | tr -d '\r' | sed -n 's#^[Ll]ocation: .*/releases/tag/\(.*\)$#\1#p' | tail -n1) || tag=""
    fi
    printf '%s' "$tag"
}

# Stops if a download isn't the file it should be. No hash: a release or file chosen by hand.
check_sha256() {
    [ -n "$2" ] || { info "No known checksum for this engine file; not checked."; return 0; }
    [ "$(sha256sum "$1" | cut -d' ' -f1)" = "$2" ] || die "the engine download failed its checksum; not installing it."
}

gguf_ok() { [ "$(head -c 4 "$1" 2>/dev/null)" = "GGUF" ]; }

# "https://huggingface.co/<owner>/<repo>/resolve/..." -> "<owner>__<repo>" (the model manager's folders)
repo_folder() {
    if [[ "$1" =~ ^https://huggingface\.co/([^/]+)/([^/]+)/resolve/ ]]; then
        printf '%s__%s' "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}"
    fi
}

url_file() { local u="${1%%\?*}"; printf '%s' "${u##*/}"; }

have_systemd() { [ "$NO_SYSTEMD" = 0 ] && [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; }

json_get() {  # json_get <file> <key>  -> value (empty if missing)
    "$SYS_PY" - "$1" "$2" <<'PY' 2>/dev/null || true
import json, sys
try:
    v = json.load(open(sys.argv[1], encoding="utf-8-sig")).get(sys.argv[2])
except Exception:
    v = None
print("" if v is None else (str(v).lower() if isinstance(v, bool) else v))
PY
}

# ------------------------------------------------------------------ install log

# Everything on the screen, with the time and without colors, the password, the API key and what follows "?" in a link.
log_lines() {
    local line secret
    while IFS= read -r line || [ -n "$line" ]; do
        line=${line%$'\r'}; line=${line##*$'\r'}      # a progress bar: only how it ended
        while [[ "$line" =~ $'\e'\[[0-9\;]*m ]]; do line=${line/"${BASH_REMATCH[0]}"/}; done
        for secret in "$PASSWORD" "$API_KEY"; do [ -z "$secret" ] || line=${line//"$secret"/"(hidden)"}; done
        while [[ "$line" =~ (https?://[^[:space:]?]*)\?[^[:space:]]+ ]]; do line=${line/"${BASH_REMATCH[0]}"/"${BASH_REMATCH[1]}"}; done
        printf '%(%H:%M:%S)T %s\n' -1 "$line"
    done
}

# Ctrl+C goes to these programs too, but they have to show and log how the installer cleans up.
log_tee() { trap '' INT TERM HUP; tee >(log_lines >> "$LOG"); wait $!; }

start_log() {
    LOG=$(mktemp /tmp/llmserver-install-XXXXXX)     # only for this user
    local shown=() hide=0 o
    for o in "${GIVEN[@]+"${GIVEN[@]}"}"; do
        if [ "$hide" = 1 ]; then o="(hidden)"; hide=0; fi
        case "$o" in --password|--api-key) hide=1 ;; esac
        shown+=("$o")
    done
    {
        printf '%(%Y-%m-%d)T, %s, %s\nOptions: %s\n' -1 "$(uname -sm)" "$(sed -n 's/^PRETTY_NAME=//p' /etc/os-release 2>/dev/null)" "${shown[*]-}"
        [ ! -f "$0" ] || printf 'Installer SHA-256: %s\n' "$(sha256sum "$0" | cut -d' ' -f1)"
    } | log_lines > "$LOG"
    if [ /dev/fd/1 -ef /dev/fd/2 ]; then exec > >(log_tee) 2>&1; LOG_PIDS=($!)
    else
        exec 2> >(log_tee >&2); LOG_PIDS=($!)
        exec > >(log_tee); LOG_PIDS+=($!)
    fi
}

# Moves the log to the data folder (the last four are kept). Nothing can be printed after this.
finish_log() {
    [ -n "$LOG" ] || return 0
    local dest="$DATA_DIR/logs/install.log" kept="$LOG" i pid
    if [ -n "$STAGE" ] && [ -d "$DATA_DIR/logs" ]; then
        for i in 2 1; do [ ! -f "$dest.$i" ] || mv -f "$dest.$i" "$dest.$((i + 1))"; done
        [ ! -f "$dest" ] || mv -f "$dest" "$dest.1"
        kept="$dest"
    fi
    info "Log of this run: $kept"
    exec >&- 2>&-
    for pid in "${LOG_PIDS[@]}"; do
        for ((i = 0; i < 30; i++)); do kill -0 "$pid" || break; sleep 0.1; done     # the last lines
    done
    if [ "$kept" != "$LOG" ] && cp "$LOG" "$kept"; then
        chmod 600 "$kept"; chown --reference="$DATA_DIR/logs" "$kept"; rm -f "$LOG"
    fi
}
LOG=""; LOG_PIDS=()

# ------------------------------------------------------------------ checks before anything changes

problem() { echo "${C_ERR}    PROBLEM: $*${C_OFF}"; PROBLEMS=$((PROBLEMS + 1)); }

long_enough() { local LC_ALL=C.UTF-8; [ ${#1} -ge 12 ]; }     # characters, not bytes
has_password() { grep -qE '"password_hash": *"[^"]' "$DATA_DIR/config.json" 2>/dev/null; }
has_terminal() { (: < /dev/tty) 2>/dev/null; }

# The folder itself, or the nearest one above it that exists.
existing() { local d="$1"; while [ ! -d "$d" ]; do d=$(dirname "$d"); done; printf '%s' "$d"; }

need_space() {  # need_space <folder> <MB>: adds up per disk
    local disk; disk=$(df --output=target "$(existing "$1")" 2>/dev/null | tail -n1) || return 0
    NEED["$disk"]=$((${NEED["$disk"]:-0} + $2))
}

# "<HTTP status> <bytes>" of a download, 0 where unknown. Status 0: nothing answered.
ask_url() {
    { curl -sIL --max-time 20 --retry 2 --retry-delay 1 "$1" || true; } | tr -d '\r' \
        | awk '/^HTTP/ {c = $2; n = 0} tolower($1) == "content-length:" {n = $2} END {printf "%d %.0f\n", c, n}'
}

# need_file <url> <folder>: 1 if it can't be downloaded, with the reason in WHY
need_file() {
    local file status size have=0; file="$2/$(url_file "$1")"
    [ ! -f "$file" ] || return 0
    read -r status size < <(ask_url "$1")
    case "$status" in
        0) WHY="$(printf '%s' "$1" | cut -d/ -f3) can't be reached from this machine"; return 1 ;;
        401|403|404|410) WHY="${1%%\?*} isn't there (HTTP $status)"; return 1 ;;
    esac
    [ ! -f "$file.part" ] || have=$(stat -c %s "$file.part")
    [ "$size" -gt "$have" ] || return 0
    need_space "$2" $(((size - have) / 1048576)); DOWNLOADS=$((DOWNLOADS + (size - have) / 1048576))
}

# need_port <port> <the running copy's, before this update> <what to do>
need_port() {
    [ "$1" != "$2" ] || return 0
    local busy=""
    if command -v ss >/dev/null 2>&1; then busy=$(ss -Hltnp "sport = :$1" 2>/dev/null | awk 'NR == 1 {print " (" $4, $6 ")"}' || true)
    elif (: < "/dev/tcp/127.0.0.1/$1") 2>/dev/null; then busy=" "; fi
    [ -z "$busy" ] || problem "port $1 is already used by another program${busy% }. $3"
}

# What would only stop the installation after long downloads, or halfway through. Changes nothing.
check_machine() {
    step "Checking this machine"
    PROBLEMS=0; DOWNLOADS=0; declare -gA NEED=()
    local cfg_path="$DATA_DIR/config.json" models="$DATA_DIR/models" d f WHY=""
    local app_mb=300 engine_tmp=700 engine_mb=900     # measured with llama.cpp b13528, rounded up
    [ -x "$INSTALL_DIR/venv/bin/python" ] || app_mb=1000
    [ "$DEVICE" = gpu ] || { engine_tmp=50; engine_mb=100; }

    if [ "$usable" = 0 ]; then
        if [ "$(id -u)" = 0 ] && command -v apt-get >/dev/null 2>&1; then
            info "Setup will install Python 3.10+ and python3-venv (ensurepip) with apt."
        else
            problem "Python 3.10+ with venv and ensurepip is needed. Install python3-venv or use a complete Python in PATH."
        fi
    fi
    # --- Password
    if [ -n "$PASSWORD" ]; then long_enough "$PASSWORD" || problem "--password (or LLM_PASSWORD) needs at least 12 characters."
    elif [ "$SERVER_MODE" = 1 ] && ! has_password && ! has_terminal; then
        problem "no terminal to ask for the admin password: pass --password or set LLM_PASSWORD."
    fi

    # --- Files and folders
    for f in "$MODEL_FILE" "$EMBED_FILE"; do [ -z "$f" ] || gguf_ok "$f" || problem "$f is not a GGUF file."; done
    [ -z "$ENGINE_FILE" ] || [ -f "$ENGINE_FILE" ] || problem "--engine-file $ENGINE_FILE doesn't exist."
    [ -z "$CADDY_FILE" ] || "$CADDY_FILE" version >/dev/null 2>&1 || problem "--caddy-file $CADDY_FILE is not a working caddy binary."
    if [ "$NO_MODEL" = 1 ] && [ -z "$(find "$models" -maxdepth 2 -name '*.gguf' 2>/dev/null | head -n1)" ]; then
        problem "no .gguf model in $models. Copy one there, or leave out --no-model."
    fi
    local backups="$BACKUP_DIR"; [ -n "$backups" ] || backups=$(json_get "$cfg_path" backup_dir)
    if [ -z "$backups" ] || [ "$backups" = off ]; then backups="$DATA_DIR"; else backups=$(abspath "$backups"); fi
    while IFS= read -r d; do
        [ -w "$(existing "$d")" ] || problem "you can't write to $d. Choose another folder, or change who may write there."
    done < <(printf '%s\n' "$INSTALL_DIR" "$DATA_DIR" "$backups" /tmp | sort -u)

    # --- Ports
    local old_port="" old_proxy="" old_web=""
    if [ -x "$INSTALL_DIR/stop.sh" ]; then
        old_port=$(json_get "$cfg_path" port); old_proxy=$(json_get "$cfg_path" proxy_port); old_port=${old_port:-$PORT}
        [ ! -x "$INSTALL_DIR/caddy/caddy" ] || old_web=yes
    fi
    local worker
    worker=$(json_get "$cfg_path" mcp_worker_port); worker=${worker:-${LLM_MCP_WORKER_PORT:-8002}}
    if ! is_int "$worker" || [ "$worker" -gt 65535 ]; then
        problem "The Office worker port must be between 0 and 65535."
    elif [ "$worker" -ne 0 ] && { [ "$worker" -eq "$PORT" ] || { [ "$SERVER_MODE" = 1 ] && [ "$worker" -eq "$PROXY_PORT" ]; }; }; then
        problem "Port $worker is reserved for the Office worker. Choose a different API or proxy port."
    fi
    need_port "$PORT" "$old_port" "Stop it, or choose another port with --port."
    if [ "$SERVER_MODE" = 1 ]; then
        need_port "$PROXY_PORT" "$old_proxy" "Stop it, or choose another port with --proxy-port."
        for d in 80 443; do [ -n "$old_web" ] || need_port "$d" "" "HTTPS (Caddy) needs it: stop that program, e.g. nginx or apache."; done
        if [ "$TLS_INTERNAL" = 0 ] && ! getent ahosts "$DOMAIN" >/dev/null 2>&1; then
            warn "$DOMAIN doesn't resolve yet. Point its DNS A record at this VM's public IP, or HTTPS won't work."
        fi
    fi

    # --- Downloads and disk space
    need_space "$INSTALL_DIR" $((app_mb + engine_mb)); need_space /tmp "$engine_tmp"
    for f in "$MODEL_FILE" "$EMBED_FILE"; do [ ! -f "$f" ] || need_space "$models" $(($(stat -c %s "$f") / 1048576)); done
    if [ -z "$SYS_PY" ]; then info "The downloads aren't checked: Python isn't installed yet."
    else check_downloads; fi
    local disk free
    for disk in "${!NEED[@]}"; do
        free=$(($(df -k --output=avail "$disk" | tail -n1) / 1024))
        if [ "$free" -lt "${NEED[$disk]}" ]; then problem "not enough space on the disk of $disk: ${NEED[$disk]} MB needed, $free MB free."
        else info "Disk $disk: about ${NEED[$disk]} MB needed, $free MB free"; fi
    done
    [ "$DOWNLOADS" = 0 ] || info "Models to download: $DOWNLOADS MB"
    [ "$PROBLEMS" = 0 ] || die "$PROBLEMS problem(s) found (see above). If a server was running, it still is: nothing was changed."
    info "No problems found."
}

# The models: that they are there, and how big they are. The same choices as in main, 3c to 3f.
check_downloads() {
    local dir rec u found="" old_model; old_model=$(json_get "$cfg_path" model)
    if [ "$NO_MODEL$MODEL_FILE" = 0 ] && { [ -n "$MODEL_URL" ] || [ ! -f "$old_model" ]; }; then
        dir=$(mktemp -d /tmp/llmserver-check.XXXXXX); payload | tar -xz -C "$dir"
        if [ "$DEVICE" = cpu ]; then rec=$("$SYS_PY" "$dir/app/llm_server.py" recommend --device cpu --ram-mb "$RAM_MB" --cores "$CORES")
        else rec=$("$SYS_PY" "$dir/app/llm_server.py" recommend --vram-mb "$VRAM_MB"); fi
        rm -rf "$dir"
        rec_list() { printf '%s' "$rec" | "$SYS_PY" -c 'import json,sys; r=json.load(sys.stdin); print(*(u for k in sys.argv[1:] for u in ([r[k]] if isinstance(r[k], str) else r[k]) if u))' "$@"; }
        local models_now vision draft
        read -r -a models_now < <(rec_list model_url fallback_url); read -r -a vision < <(rec_list vision_urls); draft=$(rec_list draft_url)
        if [ -n "$MODEL_URL" ]; then models_now=("$MODEL_URL"); vision=(); draft=""; fi
        [ ${#VISION_URLS[@]} -eq 0 ] || vision=("${VISION_URLS[@]}")
        for u in "${models_now[@]}"; do
            if need_file "$u" "$models/$(repo_folder "$u")"; then found="$u"; break; fi
        done
        if [ -z "$found" ]; then problem "the model can't be downloaded: $WHY."; return 0; fi
        if [ "$NO_VISION" = 0 ]; then
            for u in "${vision[@]+"${vision[@]}"}"; do if need_file "$u" "$models/$(repo_folder "$found")"; then break; fi; done
        fi
        if [ "$NO_DRAFT" = 0 ] && [ -n "$draft" ]; then need_file "$draft" "$models/$(repo_folder "$draft")" || true; fi
    fi
    if [ "$NO_EMBEDDINGS" = 0 ] && [ -z "$EMBED_FILE" ] && [ ! -f "$(json_get "$cfg_path" embed_model)" ]; then
        need_file "$EMBED_URL" "$models/embeddings" || true     # an install goes on without it
    fi
}

# Asked before the downloads, so nobody has to wait for the question.
ask_password() {
    local again
    step "Choose the admin password (you sign in as 'admin' with it)"
    info "At least 12 characters. It isn't shown while you type."
    while true; do
        printf '    New password: '; IFS= read -rs PASSWORD < /dev/tty; echo
        if ! long_enough "$PASSWORD"; then info "Too short, try again."; continue; fi
        printf '    Repeat it: '; IFS= read -rs again < /dev/tty; echo
        [ "$again" != "$PASSWORD" ] || break
        info "They don't match, try again."
    done
}

# ------------------------------------------------------------------ install

main() {
    [ "$CHECK_ONLY" = 1 ] || start_log
    echo "${C_OK}LLM Server installer (Linux)${C_OFF}"
    [ "$(uname -s)" = "Linux" ] || die "this installer is for Linux (use install.ps1 on Windows)."
    case "$(uname -m)" in
        x86_64|amd64) ARCH=x64; CADDY_ARCH=amd64 ;;
        aarch64|arm64) ARCH=arm64; CADDY_ARCH=arm64 ;;
        *) die "unsupported processor $(uname -m) (x86_64 or arm64 needed)." ;;
    esac
    for tool in curl tar base64 sha512sum; do
        command -v "$tool" >/dev/null 2>&1 || die "'$tool' is missing (sudo apt-get install -y curl tar coreutils)."
    done
    if [ -r /etc/os-release ]; then
        # shellcheck disable=SC1091
        . /etc/os-release
        case "${ID:-}:${VERSION_ID:-}" in
            ubuntu:22.04|ubuntu:24.04) ;;
            *) warn "Tested on Ubuntu 22.04 and 24.04; this is ${PRETTY_NAME:-unknown}. Continuing." ;;
        esac
    fi

    # Validate numbers early
    is_int "$PORT" && is_int "$PROXY_PORT" && is_int "${BACKUP_KEEP:-0}" || die "--port, --proxy-port and --backup-keep take numbers."
    [ -z "$CTX" ] || is_int "$CTX" || die "--ctx takes a number."
    [ -z "$THREADS" ] || is_int "$THREADS" || die "--threads takes a number."
    case "$PARALLEL" in ""|1|2|3|4|6|8) ;; *) die "--parallel must be 1, 2, 3, 4, 6 or 8." ;; esac

    # Folders
    if [ -z "$INSTALL_DIR" ]; then
        if [ "$SERVER_MODE" = 1 ]; then INSTALL_DIR=/opt/llm-server
        else INSTALL_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/llm-server"; fi
    fi
    INSTALL_DIR=$(realpath -m -- "$INSTALL_DIR")
    if [ -z "$DATA_DIR" ] && [ -s "$INSTALL_DIR/data-dir.txt" ]; then DATA_DIR=$(tr -d '\r\n' < "$INSTALL_DIR/data-dir.txt"); fi
    if [ -z "$DATA_DIR" ]; then
        if [ "$SERVER_MODE" = 1 ]; then DATA_DIR=/var/lib/llm-server; else DATA_DIR="$INSTALL_DIR"; fi
    fi
    DATA_DIR=$(realpath -m -- "$DATA_DIR")
    [ "$DATA_DIR" != / ] && [ "$INSTALL_DIR" != / ] || die "choose dedicated folders, outside the filesystem root."
    if [ "$DATA_DIR" != "$INSTALL_DIR" ]; then
        case "$DATA_DIR/" in "$INSTALL_DIR/"*) die "choose a data folder outside the install folder." ;; esac
        case "$INSTALL_DIR/" in "$DATA_DIR/"*) die "choose an install folder outside the data folder." ;; esac
    fi

    SYS_PY=""; local usable=0 candidate
    # The system's own Python first (a venv or a Python in someone's home isn't usable by the services).
    for c in /usr/bin/python3 /usr/bin/python3.13 /usr/bin/python3.12 /usr/bin/python3.11 /usr/bin/python3.10 \
             python3 python3.13 python3.12 python3.11 python3.10; do
        if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
            candidate=$(command -v "$c")
            if [ "$SERVER_MODE" = 1 ]; then
                case "$(realpath "$candidate")" in /usr/bin/*|/usr/local/bin/*) ;; *) continue ;; esac
            fi
            [ -n "$SYS_PY" ] || SYS_PY="$candidate"
            if "$candidate" -I -c 'import venv, ensurepip' 2>/dev/null; then SYS_PY="$candidate"; usable=1; break; fi
        fi
    done

    local cfg_path="$DATA_DIR/config.json" earlier_server="" earlier_domain=""
    if [ -f "$cfg_path" ] && [ -n "$SYS_PY" ]; then
        # An update keeps the password, app keys and settings, so it must not go on without them.
        "$SYS_PY" -c 'import json, sys; sys.exit(not isinstance(json.load(open(sys.argv[1], encoding="utf-8-sig")), dict))' "$cfg_path" 2>/dev/null \
            || die "the settings file $cfg_path can't be read (a typo?). Fix it or restore it from a backup, then run this again. Nothing was changed."
        earlier_server=$(json_get "$cfg_path" server_mode); earlier_domain=$(json_get "$cfg_path" domain)
        if [ "$PORT_SET" = 0 ]; then PORT=$(json_get "$cfg_path" port); PORT=${PORT:-8000}; fi
        if [ "$PROXY_PORT_SET" = 0 ]; then PROXY_PORT=$(json_get "$cfg_path" proxy_port); PROXY_PORT=${PROXY_PORT:-8001}; fi
        # An update keeps the earlier HTTPS choices unless given again.
        [ "$TLS_INTERNAL" = 1 ] || [ "$(json_get "$cfg_path" tls_internal)" != "true" ] || TLS_INTERNAL=1
        [ -n "$ACME_EMAIL" ] || ACME_EMAIL=$(json_get "$cfg_path" acme_email)
    fi
    if [ "$earlier_server" = "true" ] && [ "$SERVER_MODE" = 0 ]; then
        die "this is a server install. To update it, run the installer again with --server-mode (as root)."
    fi
    if [ "$SERVER_MODE" = 1 ] && [ -z "$DOMAIN" ]; then DOMAIN="$earlier_domain"; fi

    if [ "$SERVER_MODE" = 1 ]; then
        echo "${C_OK}Server mode: systemd services + HTTPS with Caddy at https://$DOMAIN${C_OFF}"
        [ "$(id -u)" = 0 ] || die "server mode installs system services: run it with sudo."
        [ -n "$DOMAIN" ] || die "server mode needs --domain, e.g. --domain chat.example.com (its DNS must point at this VM)."
        [[ "$DOMAIN" =~ ^([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}$ ]] && [ ${#DOMAIN} -ge 4 ] && [ ${#DOMAIN} -le 253 ] \
            || die "--domain must be a plain host name like chat.example.com (no https://, no port, no path)."
        [ "$LISTEN_ALL" = 0 ] || die "--listen-all isn't used in server mode: Caddy is the only way in from the internet."
        [ "$PROXY_PORT" != "$PORT" ] || die "--proxy-port must differ from --port."
        case "$DATA_DIR/" in "$INSTALL_DIR/"*) die "in server mode the data folder must be outside the install folder." ;; esac
    elif [ "$(id -u)" = 0 ]; then
        warn "Desktop mode as root installs for root only. For a server use --server-mode; for your own account run without sudo."
    fi
    info "Install folder: $INSTALL_DIR"
    info "Data folder:    $DATA_DIR"

    # --- 1. GPU or CPU -------------------------------------------------------------------
    step "Checking for an NVIDIA GPU"
    DEVICE=gpu; VRAM_MB=0; DRIVER_MAJOR=0
    RAM_MB=$(awk '/^MemTotal:/ {print int($2/1024)}' /proc/meminfo)
    CORES=$( (awk -F: '/^physical id/ {p=$2} /^core id/ {print p":"$2}' /proc/cpuinfo | sort -u | wc -l) 2>/dev/null || echo 0)
    [ "${CORES:-0}" -ge 1 ] || CORES=$(nproc)
    if [ "$FORCE_CPU" = 1 ]; then
        DEVICE=cpu; info "--cpu: the engine will run on the processor."
    elif ! command -v nvidia-smi >/dev/null 2>&1 || ! nvidia-smi -L >/dev/null 2>&1; then
        DEVICE=cpu
        warn "No NVIDIA GPU found (nvidia-smi missing or not working): installing the CPU engine. Replies are much slower."
        warn "If this machine has an NVIDIA GPU, install its driver (sudo ubuntu-drivers install) and run this again."
    else
        local gpu; gpu=$(nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader,nounits | head -n1)
        local gpu_name driver
        gpu_name=$(echo "$gpu" | cut -d, -f1 | xargs); driver=$(echo "$gpu" | cut -d, -f2 | xargs)
        VRAM_MB=$(echo "$gpu" | cut -d, -f3 | xargs | cut -d. -f1); DRIVER_MAJOR=${driver%%.*}
        info "$gpu_name, driver $driver, $VRAM_MB MB VRAM"
        [ "$DRIVER_MAJOR" -ge 525 ] || die "your NVIDIA driver ($driver) is too old for CUDA 12. Update it (sudo ubuntu-drivers install), or use --cpu."
        if [ "$VRAM_MB" -lt 7500 ] && [ "$NO_MODEL" = 0 ]; then warn "Less than 8 GB VRAM. The 9B model may not fully fit; it still runs, slower."; fi
    fi
    [ "$DEVICE" = gpu ] || info "CPU: $CORES cores, $RAM_MB MB RAM"

    check_machine
    [ "$CHECK_ONLY" = 0 ] || exit 0
    if [ "$SERVER_MODE" = 1 ] && [ -z "$PASSWORD" ] && ! has_password; then ask_password; fi

    # --- 2. Python ---------------------------------------------------------------------
    step "Checking Python"
    if [ -z "$SYS_PY" ] || ! "$SYS_PY" -c 'import venv, ensurepip' >/dev/null 2>&1; then
        if [ "$(id -u)" = 0 ] && command -v apt-get >/dev/null 2>&1; then
            info "Installing Python's venv support from the Ubuntu archive..."
            DEBIAN_FRONTEND=noninteractive apt-get update -q >/dev/null
            DEBIAN_FRONTEND=noninteractive apt-get install -y -q python3 python3-venv >/dev/null
            SYS_PY=/usr/bin/python3
            local pv; pv=$("$SYS_PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')
            "$SYS_PY" -c 'import ensurepip' 2>/dev/null || DEBIAN_FRONTEND=noninteractive apt-get install -y -q "python$pv-venv" >/dev/null
        else
            die "Python 3.10+ with venv is needed: sudo apt-get install -y python3 python3-venv"
        fi
    fi
    "$SYS_PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || die "Python 3.10 or newer is needed (found $("$SYS_PY" -V))."
    info "Using $SYS_PY ($("$SYS_PY" -V 2>&1))"

    # --- 3. Get everything ready while a running copy keeps working -------------------------
    # Everything slow or likely to fail happens here. A failure leaves the installed server as it was.
    VENV_PY="$INSTALL_DIR/venv/bin/python"
    mkdir -p "$INSTALL_DIR/engine" "$DATA_DIR/models" "$DATA_DIR/logs" "$DATA_DIR/knowledge"
    # Chats, passwords and keys are for nobody else on this machine. (Server mode sets the final permissions at the end.)
    [ "$SERVER_MODE" = 1 ] || umask 077
    if [ "$SERVER_MODE" = 0 ] || [ ! -e "$cfg_path" ]; then
        chmod 700 "$DATA_DIR" 2>/dev/null || warn "$DATA_DIR belongs to another account: others on this machine may be able to read it."
    fi
    STAGE=$(mktemp -d "$INSTALL_DIR/.install-XXXXXXXX")
    payload | tar -xz -C "$STAGE"
    local NEW_APP="$STAGE/app/llm_server.py"
    step "Getting the Python packages"
    if [ -x "$VENV_PY" ] && "$VENV_PY" -c 'import sys' >/dev/null 2>&1; then
        "$VENV_PY" -I "$STAGE/app/packages.py" get || die "the Python packages could not be downloaded."
    else
        info "Creating the Python environment..."
        rm -rf "$INSTALL_DIR/venv"
        "$SYS_PY" -m venv "$INSTALL_DIR/venv"
        "$VENV_PY" -I "$STAGE/app/packages.py" install || die "the Python packages could not be installed."
    fi
    "$VENV_PY" -m compileall -q "$STAGE/app" >/dev/null || true
    "$VENV_PY" -I "$STAGE/rollback.py" --try-staged || die "the new version failed its trial start (see above)."

    # --- 3b. llama.cpp engine ---------------------------------------------------------------
    if [ "$DEVICE" = cpu ]; then step "Getting the llama.cpp CPU engine"; else step "Getting the llama.cpp CUDA engine"; fi
    ENGINE_TMP=$(mktemp -d /tmp/llmserver-install.XXXXXX); local tmp="$ENGINE_TMP"
    local pick="" installed="" engine_dir="$INSTALL_DIR/engine"
    LLAMA_SERVER=$(find "$engine_dir" -name llama-server -type f -perm -u+x 2>/dev/null | head -n1 || true)
    if [ -n "$ENGINE_FILE" ]; then
        [ -f "$ENGINE_FILE" ] || die "--engine-file $ENGINE_FILE doesn't exist."
        pick="{\"label\": \"file $(basename "$ENGINE_FILE")\", \"main\": \"file://$(abspath "$ENGINE_FILE")\", \"cudart\": null}"
    else
        # The tested build, unless --engine-tag names another one or a newer one is already installed.
        [ -z "$LLAMA_SERVER" ] || installed=$(cat "$engine_dir/VERSION.txt" 2>/dev/null || true)
        pick=$("$SYS_PY" "$NEW_APP" engine-pick --tag "$ENGINE_TAG" --installed "$installed" --os linux --device "$DEVICE" --driver-major "$DRIVER_MAJOR" --arch "$ARCH") \
            || die "could not choose an engine build (llm_server.py engine-pick failed)."
    fi
    local wanted main_url cudart_url main_sha cudart_sha
    wanted=$(printf '%s' "$pick" | "$SYS_PY" -c 'import json,sys; print(json.load(sys.stdin)["label"])')
    main_url=$(printf '%s' "$pick" | "$SYS_PY" -c 'import json,sys; print(json.load(sys.stdin)["main"])')
    cudart_url=$(printf '%s' "$pick" | "$SYS_PY" -c 'import json,sys; print(json.load(sys.stdin)["cudart"] or "")')
    main_sha=$(printf '%s' "$pick" | "$SYS_PY" -c 'import json,sys; print(json.load(sys.stdin).get("main_sha256", ""))')
    cudart_sha=$(printf '%s' "$pick" | "$SYS_PY" -c 'import json,sys; print(json.load(sys.stdin).get("cudart_sha256", ""))')
    if [ -n "$LLAMA_SERVER" ] && [ "$(cat "$engine_dir/VERSION.txt" 2>/dev/null)" = "$wanted" ]; then
        info "Engine $wanted is already installed."
    else
        info "Downloading llama.cpp $wanted..."
        if [ -n "$ENGINE_FILE" ]; then cp -f "$ENGINE_FILE" "$tmp/engine.tar.gz"
        else get_file "$main_url" "$tmp/engine.tar.gz" || die "engine download failed: $main_url"; fi
        [ -z "$cudart_url" ] || get_file "$cudart_url" "$tmp/cudart.tar.gz" || die "CUDA runtime download failed: $cudart_url"
        check_sha256 "$tmp/engine.tar.gz" "$main_sha"
        [ -z "$cudart_url" ] || check_sha256 "$tmp/cudart.tar.gz" "$cudart_sha"
        rm -rf "$engine_dir.new"; mkdir -p "$engine_dir.new"
        tar -xzf "$tmp/engine.tar.gz" -C "$engine_dir.new" --strip-components=1
        # CUDA runtime libraries go next to llama-server (it finds them through $ORIGIN)
        [ -z "$cudart_url" ] || tar -xzf "$tmp/cudart.tar.gz" -C "$engine_dir.new" --strip-components=1
        [ -x "$engine_dir.new/llama-server" ] || die "llama-server was not found in the downloaded engine."
        printf '%s\n' "$wanted" > "$engine_dir.new/VERSION.txt"
        LLAMA_SERVER="$engine_dir.new/llama-server"
    fi
    "$LLAMA_SERVER" --version >"$tmp/engine-version.txt" 2>&1 || { cat "$tmp/engine-version.txt"; die "the engine doesn't start on this machine."; }
    info "Engine: $wanted ($(grep -m1 '^version' "$tmp/engine-version.txt" || echo "$wanted"))"

    # --- 3c. Model (picked from GPU memory / RAM unless given) --------------------------------
    local rec models_dir="$DATA_DIR/models"
    if [ "$DEVICE" = cpu ]; then
        rec=$("$SYS_PY" "$NEW_APP" recommend --device cpu --ram-mb "$RAM_MB" --cores "$CORES") || die "could not work out settings (llm_server.py recommend failed)."
    else
        rec=$("$SYS_PY" "$NEW_APP" recommend --vram-mb "$VRAM_MB") || die "could not work out settings (llm_server.py recommend failed)."
    fi
    rec_get() { printf '%s' "$rec" | "$SYS_PY" -c "import json,sys; v=json.load(sys.stdin)$1; print(v if not isinstance(v, list) else chr(10).join(v))"; }
    if [ "$DEVICE" = cpu ]; then info "Settings for $(rec_get '["label"]'): context $(rec_get '["ctx"]'), $(rec_get '["parallel"]') replies at once"
    else info "Settings for a $(rec_get '["label"]') GPU: context $(rec_get '["ctx"]'), $(rec_get '["parallel"]') replies at once"; fi

    local old_model="" old_mmproj="" old_embed=""
    if [ -f "$cfg_path" ]; then
        old_model=$(json_get "$cfg_path" model); old_mmproj=$(json_get "$cfg_path" mmproj); old_embed=$(json_get "$cfg_path" embed_model)
    fi
    MODEL_PATH=""; MMPROJ_PATH=""
    local keep_model=0
    local model_url_now="$MODEL_URL"; [ -n "$model_url_now" ] || model_url_now=$(rec_get '["model_url"]')
    if [ "$NO_MODEL" = 1 ]; then
        step "Skipping model download (--no-model)"
        MODEL_PATH=$(find "$models_dir" -maxdepth 2 -name '*.gguf' ! -name 'mmproj*' ! -path '*/embeddings/*' -printf '%T@ %p\n' 2>/dev/null | sort -rn | cut -d' ' -f2- \
                     | grep -vxF "$(json_get "$cfg_path" draft_model)" | head -n1 || true)   # never the draft model
        [ -n "$MODEL_PATH" ] || die "no .gguf model in $models_dir. Copy one there (or use --model-file) and run this again."
    elif [ -n "$MODEL_FILE" ]; then
        step "Using your model file"
        [ -f "$MODEL_FILE" ] && gguf_ok "$MODEL_FILE" || die "--model-file $MODEL_FILE is not a GGUF file."
        MODEL_PATH="$models_dir/$(basename "$MODEL_FILE")"
        [ "$(abspath "$MODEL_FILE")" = "$MODEL_PATH" ] || cp -f "$MODEL_FILE" "$MODEL_PATH"
    elif [ -z "$MODEL_URL" ] && [ -n "$old_model" ] && [ -f "$old_model" ]; then
        step "Keeping your current model"; keep_model=1
        MODEL_PATH="$old_model"
        [ -n "$old_mmproj" ] && [ -f "$old_mmproj" ] && MMPROJ_PATH="$old_mmproj"
    else
        local tries=("$model_url_now") fb; fb=$(rec_get '["fallback_url"]')
        if [ -z "$MODEL_URL" ] && [ "$fb" != "$model_url_now" ]; then tries+=("$fb"); fi
        local u folder dest
        for u in "${tries[@]}"; do
            folder="$models_dir"; [ -z "$(repo_folder "$u")" ] || folder="$models_dir/$(repo_folder "$u")"
            mkdir -p "$folder"; dest="$folder/$(url_file "$u")"
            step "Getting the model $(url_file "$u")"
            if [ -f "$dest" ]; then info "Already downloaded."
            else
                info "Downloading (several GB; re-run the installer to resume if it stops)..."
                if ! get_file "$u" "$dest"; then
                    rmdir "$folder" 2>/dev/null || true   # don't leave an empty model folder behind
                    if [ "$u" != "${tries[-1]}" ]; then warn "Could not download $u; trying the smaller default model instead."; continue; fi
                    die "model download failed: $u"
                fi
            fi
            gguf_ok "$dest" || { rm -f "$dest"; die "the downloaded model file is not a valid GGUF file. Check --model-url."; }
            MODEL_PATH="$dest"; model_url_now="$u"; break
        done
        [ -n "$MODEL_PATH" ] || die "no model could be downloaded."
    fi
    info "Model: $MODEL_PATH"

    # --- 3d. Vision file, in the model's folder -------------------------------------------------
    if [ "$NO_VISION" = 1 ]; then
        step "Skipping the vision file (--no-vision)"; MMPROJ_PATH=""
    elif [ -z "$MMPROJ_PATH" ]; then
        step "Getting the vision file (lets the model read images)"
        # Only this model's own file: the engine does not start with the one of another model.
        local mfolder own from="$model_url_now"; mfolder=$(dirname "$MODEL_PATH")
        if [ "$NO_MODEL" = 1 ] || [ -n "$MODEL_FILE" ] || [ "$keep_model" = 1 ]; then from=""; fi
        own=$("$SYS_PY" "$NEW_APP" vision --model "$MODEL_PATH" --url "$from") || die "could not look for a vision file (llm_server.py vision failed)."
        MMPROJ_PATH=$(printf '%s' "$own" | "$SYS_PY" -c 'import json,sys; print(json.load(sys.stdin)["file"])')
        local urls=("${VISION_URLS[@]+"${VISION_URLS[@]}"}")
        if [ ${#urls[@]} -eq 0 ]; then
            read -r -a urls < <(printf '%s' "$own" | "$SYS_PY" -c 'import json,sys; print(*json.load(sys.stdin)["urls"])')
        fi
        if [ -n "$MMPROJ_PATH" ]; then info "Already downloaded."
        else
            local v
            for v in "${urls[@]+"${urls[@]}"}"; do
                if get_file "$v" "$mfolder/$(url_file "$v")" 2>/dev/null; then MMPROJ_PATH="$mfolder/$(url_file "$v")"; break
                else info "Not available: $v"; fi
            done
            if [ -n "$from" ] && [ -z "$MMPROJ_PATH" ]; then warn "Could not get a vision file; image input will be off. Everything else works."
            elif [ -z "$MMPROJ_PATH" ]; then info "No vision file for this model, so image input stays off."; fi
        fi
    fi
    [ -z "$MMPROJ_PATH" ] || info "Vision: $MMPROJ_PATH"

    # --- 3e. Draft model (GPU presets with room for it): a small model of the same family guesses a
    # few words ahead and the main model checks them at once, so replies come faster. Only with the
    # preset's own model, and never again once Settings has set or cleared it (draft_model in config).
    DRAFT_PATH=""
    local draft_url draft_known=""; draft_url=$(rec_get '["draft_url"]')
    [ -f "$cfg_path" ] && draft_known=$("$SYS_PY" -c 'import json,sys; print("1" if "draft_model" in json.load(open(sys.argv[1], encoding="utf-8-sig")) else "")' "$cfg_path" 2>/dev/null || true)
    if [ "$NO_DRAFT" != 1 ] && [ -z "$draft_known" ] && [ -n "$draft_url" ] \
       && [ "$(basename "$MODEL_PATH")" = "$(url_file "$(rec_get '["model_url"]')")" ]; then
        step "Getting the draft model (makes replies faster on the GPU)"
        local dfolder="$models_dir"; [ -z "$(repo_folder "$draft_url")" ] || dfolder="$models_dir/$(repo_folder "$draft_url")"
        mkdir -p "$dfolder"
        if [ -f "$dfolder/$(url_file "$draft_url")" ] || get_file "$draft_url" "$dfolder/$(url_file "$draft_url")"; then
            DRAFT_PATH="$dfolder/$(url_file "$draft_url")"; info "Draft model: $DRAFT_PATH"
        else
            rmdir "$dfolder" 2>/dev/null || true
            warn "Could not download the draft model; replies work as before, just without the speed-up."
        fi
    fi

    # --- 3f. Embedding model ----------------------------------------------------------------
    EMBED_PATH=""
    if [ "$NO_EMBEDDINGS" = 1 ]; then
        step "Skipping the embedding model (--no-embeddings)"
    else
        step "Getting the embedding model (for the knowledge base and apps)"
        mkdir -p "$models_dir/embeddings"
        if [ -z "$EMBED_FILE" ] && [ "$EMBED_URL_SET" = 0 ] && [ -n "$old_embed" ] && [ -f "$old_embed" ]; then
            EMBED_PATH="$old_embed"
            local new_embed; new_embed="$models_dir/embeddings/$(url_file "$EMBED_URL")"
            if [ "$(basename "$old_embed")" != "$EMBED_BEFORE" ] || [ "$(json_get "$cfg_path" embed_chosen)" = true ]; then info "Keeping your current embedding model."
            elif [ -f "$new_embed" ] || get_file "$EMBED_URL" "$new_embed"; then
                EMBED_PATH="$new_embed"; info "Changed to one that knows Vietnamese and other languages. Your documents are indexed again by themselves."
            else warn "Could not download the new embedding model; keeping the current one."; fi
        elif [ -n "$EMBED_FILE" ]; then
            [ -f "$EMBED_FILE" ] && gguf_ok "$EMBED_FILE" || die "--embed-file $EMBED_FILE is not a GGUF file."
            EMBED_PATH="$models_dir/embeddings/$(basename "$EMBED_FILE")"
            [ "$(abspath "$EMBED_FILE")" = "$EMBED_PATH" ] || cp -f "$EMBED_FILE" "$EMBED_PATH"
        else
            EMBED_PATH="$models_dir/embeddings/$(url_file "$EMBED_URL")"
            if [ -f "$EMBED_PATH" ]; then info "Already downloaded."
            elif ! get_file "$EMBED_URL" "$EMBED_PATH"; then
                warn "Could not download the embedding model; the knowledge base and /v1/embeddings will be off."; EMBED_PATH=""
            fi
        fi
    fi

    [ "$SERVER_MODE" = 0 ] || get_caddy

    # --- 4. Switch to the new version ------------------------------------------------------
    # From here the server is stopped. If something fails, an update goes back to the version that worked.
    if [ "$NO_BACKUP" = 0 ]; then
        "$SYS_PY" -I "$STAGE/rollback.py" --backup-running "$DATA_DIR" \
            || die "the backup before the update failed (see above). Free some disk space, or use --no-backup."
    fi
    local old_port; old_port=$(json_get "$cfg_path" port); OLD_PORT=${old_port:-$PORT}
    local was_up=0
    # Going back is only possible to the same kind of install with the same data folder.
    local old_data="$INSTALL_DIR" old_mode=0
    [ ! -s "$INSTALL_DIR/data-dir.txt" ] || old_data=$(cat "$INSTALL_DIR/data-dir.txt")
    [ ! -f "$INSTALL_DIR/server-mode" ] || old_mode=1
    # Keep both listeners open, including Caddy's upstream. A failed drain is
    # never permission to fall through to stop_running.
    local kind=desktop
    [ "$SERVER_MODE" = 0 ] || kind=service
    local same_ports=1
    [ "$PORT" = "$OLD_PORT" ] || same_ports=0
    if [ "$SERVER_MODE" = 1 ] && [ "$PROXY_PORT" != "$(json_get "$cfg_path" proxy_port)" ]; then same_ports=0; fi
    if [ "$LISTEN_ALL" = 1 ] && [ "$(json_get "$cfg_path" host)" != 0.0.0.0 ]; then same_ports=0; fi
    if [ "$same_ports" = 1 ] && [ "$SERVER_MODE" = "$old_mode" ] && [ "$old_data" = "$DATA_DIR" ] && [ -x "$INSTALL_DIR/stop.sh" ]; then
        HELD="$DATA_DIR/logs"
        if "$SYS_PY" -I "$STAGE/app/llmserver/handover.py" hold "$HELD" $$ "$kind"; then was_up=1; else HELD=""; fi
    fi
    if [ "$was_up" = 0 ]; then
        "$SYS_PY" -I "$STAGE/rollback.py" --wait-idle "$OLD_PORT" --require-stopped "$old_data/logs" || exit 2
    fi
    SWITCHED=1
    if [ "$was_up" = 1 ] && [ "$old_data" = "$DATA_DIR" ] && [ "$old_mode" = "$SERVER_MODE" ]; then UNDO=1; fi
    stop_running
    [ "$NO_BACKUP" = 1 ] || "$SYS_PY" -I "$STAGE/rollback.py" --backup-stopped "$DATA_DIR" || die "the backup failed (see above)."
    step "Installing the server files"
    "$SYS_PY" -I "$STAGE/rollback.py" --install-staged
    chmod 755 "$INSTALL_DIR"/*.sh
    if [ "$DATA_DIR" != "$INSTALL_DIR" ]; then printf '%s\n' "$DATA_DIR" > "$INSTALL_DIR/data-dir.txt"
    else rm -f "$INSTALL_DIR/data-dir.txt"; fi
    [ "$SERVER_MODE" = 1 ] && touch "$INSTALL_DIR/server-mode" || rm -f "$INSTALL_DIR/server-mode"
    "$VENV_PY" -I "$INSTALL_DIR/app/packages.py" install || die "the Python packages could not be installed."
    APP="$INSTALL_DIR/app/llm_server.py"
    if [ -d "$engine_dir.new" ]; then
        rm -rf "$engine_dir.replaced"
        mv "$engine_dir" "$engine_dir.replaced"; mv "$engine_dir.new" "$engine_dir"
        LLAMA_SERVER="$engine_dir/llama-server"
    fi

    # --- 5. Settings ---------------------------------------------------------------------
    step "Writing settings"
    # Other devices never get in without signing in (a password) or an app key: only this computer has free access.
    if [ "$LISTEN_ALL" = 1 ] && [ -z "$API_KEY" ]; then info "--listen-all: other devices on your network can reach the server once you set a password or create an app key."; fi
    [ "$LISTEN_ALL" = 0 ] || warn "This connection isn't encrypted: use it only in a network you trust."
    # What an update keeps and what it sets again is decided in llmserver/install_settings.py, the same as on Windows.
    # In the environment a key is in no list of processes.
    LLM_SET_DATA_DIR="$DATA_DIR" LLM_SET_SERVER_MODE="$SERVER_MODE" LLM_SET_LISTEN_ALL="$LISTEN_ALL" \
    LLM_SET_DEVICE="$DEVICE" LLM_SET_PRESET_CTX="$(rec_get '["ctx"]')" LLM_SET_PRESET_PARALLEL="$(rec_get '["parallel"]')" \
    LLM_SET_PORT="$([ "$PORT_SET" = 0 ] || echo "$PORT")" LLM_SET_CTX="$CTX" LLM_SET_PARALLEL="$PARALLEL" LLM_SET_THREADS="$THREADS" \
    LLM_SET_LLAMA_SERVER="$LLAMA_SERVER" LLM_SET_MODEL="$MODEL_PATH" LLM_SET_MMPROJ="$MMPROJ_PATH" LLM_SET_KEEP_MODEL="$keep_model" \
    LLM_SET_NO_VISION="$NO_VISION" LLM_SET_DRAFT_MODEL="$DRAFT_PATH" LLM_SET_EMBED_MODEL="$EMBED_PATH" \
    LLM_SET_EMBED_CHOSEN="$([ -z "$EMBED_FILE" ] && [ "$EMBED_URL_SET" = 0 ] || echo 1)" \
    LLM_SET_API_KEY="$API_KEY" LLM_SET_API_KEY_SET="$API_KEY_SET" LLM_SET_BACKUP_DIR="$BACKUP_DIR" LLM_SET_BACKUP_KEEP="$BACKUP_KEEP" \
    LLM_SET_DOMAIN="$DOMAIN" LLM_SET_PROXY_PORT="$PROXY_PORT" LLM_SET_ACME_EMAIL="$ACME_EMAIL" LLM_SET_TLS_INTERNAL="$TLS_INTERNAL" \
    "$VENV_PY" "$APP" write-settings || die "the settings could not be written (see above)."
    PORT=$(json_get "$cfg_path" port); BACKUP_DIR=$(json_get "$cfg_path" backup_dir)
    if [ -n "$PASSWORD" ]; then
        LLM_NEW_PASSWORD="$PASSWORD" "$VENV_PY" "$APP" set-password --config "$cfg_path" >/dev/null
        info "Admin password set."
    fi
    info "Saved $cfg_path (edit it to change settings, then restart the server)"
    rm -rf "$tmp"; ENGINE_TMP=""

    if [ "$SERVER_MODE" = 1 ]; then install_server_parts; else install_desktop_parts; fi
    info "Checking the configured model with a short reply..."
    "$SYS_PY" -I "$STAGE/rollback.py" --wait-healthy "$PORT" --check-model "$DATA_DIR" \
        || die "the model didn't pass its startup check. See $DATA_DIR/logs/server.err.log and watchdog.log."
    UNDO=0
    "$SYS_PY" -I "$STAGE/rollback.py" --finish-staged "$DATA_DIR"
    if [ "$SERVER_MODE" = 1 ]; then show_server_done; else show_desktop_done; fi
}

# Stops the server. In server mode Caddy keeps running: it holds visitors' requests meanwhile.
stop_running() {
    if [ "$SERVER_MODE" = 1 ] && have_systemd && systemctl is-active --quiet llm-server 2>/dev/null; then
        step "Stopping the llm-server service (updating)"; systemctl stop llm-server || true
    fi
    if [ -x "$INSTALL_DIR/stop.sh" ]; then
        step "Stopping the running server (updating)"
        "$INSTALL_DIR/stop.sh" >/dev/null 2>&1 || true
    fi
}

# After a failed update: the app, engine, packages and settings from before it, started again.
undo_update() {
    step "The update failed; going back to the previous version"
    stop_running
    "$SYS_PY" -I "$STAGE/rollback.py" --undo-staged "$DATA_DIR" || { "$INSTALL_DIR/run.sh" >/dev/null; return 1; }
    if [ -f "$STAGE/failed/packages.py" ]; then
        "$VENV_PY" -I "$STAGE/failed/packages.py" restore \
            || warn "The Python packages could not be put back; the previous version runs with the new ones."
    fi
    if [ "$SERVER_MODE" = 1 ]; then chown -R root:root "$INSTALL_DIR"; fi
    LLM_INSTALL_START=1 "$INSTALL_DIR/run.sh" >/dev/null || true
    "$SYS_PY" -I "$STAGE/rollback.py" --wait-healthy "$OLD_PORT" --check-model "$DATA_DIR" --restoring || return 1
    "$SYS_PY" -I "$STAGE/rollback.py" --finish-staged "$DATA_DIR"
}

# Ends the helper that kept the port open: the running server has it now.
release_port() {
    local tool
    [ -n "$HELD" ] || return 0
    for tool in "$STAGE/app/llmserver/handover.py" "$INSTALL_DIR/app/llmserver/handover.py"; do
        [ ! -f "$tool" ] || { "$SYS_PY" -I "$tool" release "$HELD" || true; break; }
    done
    HELD=""
}

# Runs however the installer ends, also after an error or Ctrl+C.
on_exit() {
    local rc=$?
    trap - EXIT ERR
    set +e
    [ -z "$ENGINE_TMP" ] || rm -rf "$ENGINE_TMP"
    if [ "$rc" = 0 ] || [ -z "$STAGE" ]; then release_port; finish_log; exit "$rc"; fi
    if [ "$SWITCHED" = 0 ]; then
        rm -rf "$STAGE" "$INSTALL_DIR/engine.new"
        echo "If a server was running, it still is: nothing was changed." >&2
    elif [ "$UNDO" = 1 ]; then
        if undo_update; then echo "${C_OK}The previous version is running again, with your settings and data.${C_OFF}" >&2
        else echo "${C_ERR}Going back to the previous version didn't work either; its files are in $STAGE. See $DATA_DIR/logs.${C_OFF}" >&2; fi
    fi
    release_port
    finish_log
    exit "$rc"
}
ENGINE_TMP=""; STAGE=""; SWITCHED=0; UNDO=0; OLD_PORT=""; HELD=""
trap on_exit EXIT
trap 'echo; exit 130' INT; trap 'exit 129' HUP     # without these, on_exit sees the last command's 0 and undoes nothing

# ------------------------------------------------------------------ server mode

systemd_major() { systemctl --version 2>/dev/null | awk 'NR==1 {print $2+0}'; }

# Downloads Caddy into the staging folder, before the server stops.
get_caddy() {
    # --- Caddy (HTTPS with automatic certificates) -------------------------------------------
    step "Getting Caddy (HTTPS with automatic certificates)"
    local caddy_dir="$INSTALL_DIR/caddy" new="$STAGE/caddy" tmp; tmp=$(mktemp -d /tmp/llmserver-caddy.XXXXXX)
    local ver="$CADDY_VERSION"
    if [ -z "$CADDY_FILE" ]; then
        [ -n "$ver" ] || ver=$(latest_tag caddyserver/caddy)
        if [ -z "$ver" ] && [ -x "$caddy_dir/caddy" ] && [ -s "$caddy_dir/VERSION.txt" ]; then
            ver=$(cat "$caddy_dir/VERSION.txt")
            warn "Could not look for a newer Caddy (GitHub didn't answer); keeping $ver."
        fi
        [ -n "$ver" ] || die "could not reach GitHub to find Caddy's latest release. Pass --caddy-version vX.Y.Z."
        case "$ver" in v*) ;; *) ver="v$ver" ;; esac
    fi
    local caddy_bin="$caddy_dir/caddy"
    if [ -n "$CADDY_FILE" ]; then
        "$CADDY_FILE" version >/dev/null 2>&1 || die "--caddy-file $CADDY_FILE is not a working caddy binary."
        if ! cmp -s "$CADDY_FILE" "$caddy_bin"; then
            mkdir -p "$new"; install -m 755 "$CADDY_FILE" "$new/caddy"
            "$new/caddy" version | awk '{print $1}' > "$new/VERSION.txt"
        fi
        info "Caddy from --caddy-file"
    elif [ -x "$caddy_bin" ] && [ "$(cat "$caddy_dir/VERSION.txt" 2>/dev/null)" = "$ver" ]; then
        info "Caddy $ver is already installed."
    else
        local n="${ver#v}" base="https://github.com/caddyserver/caddy/releases/download/$ver"
        local tgz="caddy_${n}_linux_${CADDY_ARCH}.tar.gz" sums="caddy_${n}_checksums.txt"
        get_file "$base/$tgz" "$tmp/$tgz" || die "Caddy download failed: $base/$tgz"
        get_file "$base/$sums" "$tmp/sums.txt" || die "Caddy checksum download failed."
        local want got
        want=$(awk -v f="$tgz" '$2 == f {print $1}' "$tmp/sums.txt"); got=$(sha512sum "$tmp/$tgz" | cut -d' ' -f1)
        [ -n "$want" ] && [ "$want" = "$got" ] || die "Caddy download failed its checksum; not installing it."
        tar -xzf "$tmp/$tgz" -C "$tmp" caddy
        mkdir -p "$new"; install -m 755 "$tmp/caddy" "$new/caddy"
        printf '%s\n' "$ver" > "$new/VERSION.txt"
        info "Caddy $ver (checksum ok)"
    fi
    rm -rf "$tmp"
}

install_server_parts() {
    # --- Accounts: the services run as their own system users -----------------------------
    step "Creating the service accounts (llmserver, llmcaddy)"
    local nologin; nologin=$(command -v nologin || echo /usr/sbin/nologin)
    id llmserver >/dev/null 2>&1 || useradd --system --home-dir "$DATA_DIR" --no-create-home --shell "$nologin" --user-group llmserver
    usermod --home "$DATA_DIR" llmserver >/dev/null 2>&1 || true
    id llmcaddy >/dev/null 2>&1 || useradd --system --home-dir "$DATA_DIR/caddy" --no-create-home --shell "$nologin" --user-group llmcaddy
    local gpu_groups=""
    for g in video render; do getent group "$g" >/dev/null && gpu_groups="$gpu_groups $g"; done
    for g in $gpu_groups; do usermod -aG "$g" llmserver >/dev/null 2>&1 || true; done

    # --- Caddy: restarted only if something about it changed ----------------------------------
    step "Setting up HTTPS (Caddy)"
    local caddy_dir="$INSTALL_DIR/caddy" caddy_changed=0
    local caddy_bin="$caddy_dir/caddy"
    mkdir -p "$caddy_dir"
    if [ -f "$STAGE/caddy/caddy" ]; then
        caddy_changed=1
        install -m 755 "$STAGE/caddy/caddy" "$caddy_bin"; cp "$STAGE/caddy/VERSION.txt" "$caddy_dir/VERSION.txt"
    fi

    # Caddyfile: one site, HTTPS only, the server's proxy port behind it.
    local caddyfile="$caddy_dir/Caddyfile"
    {
        printf '{\n\tadmin off\n'
        [ -z "$ACME_EMAIL" ] || printf '\temail %s\n' "$ACME_EMAIL"
        printf '\tservers {\n\t\tprotocols h1 h2\n\t}\n}\n\n'
        printf '%s {\n' "$DOMAIN"
        # Local-only TLS sites should not claim 443 on other interfaces or loopback aliases.
        if [[ "$TLS_INTERNAL" = 1 && "${DOMAIN,,}" == *.localhost ]]; then
            printf '\tbind 127.0.0.1\n'
        fi
        [ "$TLS_INTERNAL" = 0 ] || printf '\ttls internal\n'
        printf '\tencode zstd gzip\n'
        printf '\theader {\n\t\tStrict-Transport-Security "max-age=31536000"\n\t\tX-Content-Type-Options nosniff\n'
        printf '\t\tReferrer-Policy strict-origin-when-cross-origin\n\t\t-Server\n\t}\n'
        # lb_try: during an update or restart visitors wait instead of getting an error
        printf '\treverse_proxy 127.0.0.1:%s {\n\t\theader_up X-Forwarded-For {remote_host}\n\t\tflush_interval -1\n\t\tlb_try_duration 45s\n\t\tlb_try_interval 500ms\n\t}\n}\n' "$PROXY_PORT"
    } > "$STAGE/Caddyfile"
    cmp -s "$STAGE/Caddyfile" "$caddyfile" || { caddy_changed=1; cp "$STAGE/Caddyfile" "$caddyfile"; }
    local caddy_data="$DATA_DIR/caddy"
    mkdir -p "$caddy_data/data" "$caddy_data/config"
    XDG_DATA_HOME="$caddy_data/data" XDG_CONFIG_HOME="$caddy_data/config" \
        "$caddy_bin" validate --config "$caddyfile" --adapter caddyfile >/dev/null 2>&1 \
        || { "$caddy_bin" validate --config "$caddyfile" --adapter caddyfile; die "the Caddyfile is not valid."; }

    # --- Permissions: the program read-only to the services, the data private to them -------
    step "Setting folder permissions"
    chown -R root:root "$INSTALL_DIR"; chmod -R go-w "$INSTALL_DIR"
    chown llmserver:llmserver "$DATA_DIR"      # not caddy/: Caddy may be running
    find "$DATA_DIR" -mindepth 1 -maxdepth 1 ! -name caddy -exec chown -R llmserver:llmserver {} +
    chmod 711 "$DATA_DIR"      # others may pass through to caddy/, but not list or read anything
    find "$DATA_DIR" -mindepth 1 -maxdepth 1 ! -name caddy -exec chmod -R go-rwx {} +
    chown -R llmcaddy:llmcaddy "$caddy_data"; chmod -R go-rwx "$caddy_data"
    if [ -n "$BACKUP_DIR" ]; then case "$BACKUP_DIR/" in "$DATA_DIR/"*) ;; *)
        chown llmserver:llmserver "$BACKUP_DIR"; chmod 700 "$BACKUP_DIR"
        # It may hold other files too: only ours get a new owner.
        local f; for f in "$BACKUP_DIR"/llm-backup-*; do [ ! -e "$f" ] || chown -R llmserver:llmserver "$f"; done ;; esac; fi

    # --- systemd services ------------------------------------------------------------------
    step "Writing the systemd services (llm-server, llm-caddy)"
    local rw="$DATA_DIR" protect_home="ProtectHome=yes" restart_steps=""
    if [ -n "$BACKUP_DIR" ]; then case "$BACKUP_DIR/" in "$DATA_DIR/"*) ;; *) rw="$rw $BACKUP_DIR" ;; esac; fi
    case "$DATA_DIR/ $INSTALL_DIR/ ${BACKUP_DIR:-/x}/" in */home/*|*/root/*) protect_home="ProtectHome=no" ;; esac
    # Same restart policy as the Windows services: after 10 s, then up to 5 min apart; never give up.
    if [ "$(systemd_major)" -ge 254 ] 2>/dev/null; then restart_steps=$'RestartSteps=3\nRestartMaxDelaySec=5min'; fi
    local sup_groups=""; [ -z "$gpu_groups" ] || sup_groups="SupplementaryGroups=${gpu_groups# }"
    cat > /etc/systemd/system/llm-server.service <<UNIT
[Unit]
Description=LLM Server (chat + API) with its llama.cpp engine; watchdog included
Documentation=file://$INSTALL_DIR/README.md
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
User=llmserver
Group=llmserver
$sup_groups
Environment=LLM_SERVICE=1
Environment=LLM_DATA_DIR=$DATA_DIR
Environment=HOME=$DATA_DIR
Environment=PYTHONUNBUFFERED=1
WorkingDirectory=$DATA_DIR
ExecStart=$INSTALL_DIR/venv/bin/python $INSTALL_DIR/app/supervise.py
Restart=on-failure
RestartSec=10s
$restart_steps
# The supervisor gets SIGTERM, stops the server cleanly (which stops its engines); anything left is killed.
KillMode=mixed
KillSignal=SIGTERM
TimeoutStopSec=45s
UMask=0077
LimitNOFILE=65536
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=$rw
$protect_home
PrivateTmp=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes

[Install]
WantedBy=multi-user.target
UNIT
    local old_caddy_unit; old_caddy_unit=$(cat /etc/systemd/system/llm-caddy.service 2>/dev/null || true)
    cat > /etc/systemd/system/llm-caddy.service <<UNIT
[Unit]
Description=LLM Server HTTPS (Caddy) for https://$DOMAIN
Documentation=https://caddyserver.com/docs/
After=network-online.target llm-server.service
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
User=llmcaddy
Group=llmcaddy
Environment=XDG_DATA_HOME=$caddy_data/data
Environment=XDG_CONFIG_HOME=$caddy_data/config
Environment=HOME=$caddy_data
WorkingDirectory=$caddy_data
ExecStart=$caddy_bin run --config $caddyfile --adapter caddyfile
Restart=on-failure
RestartSec=10s
$restart_steps
TimeoutStopSec=10s
LimitNOFILE=1048576
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=$caddy_data
$protect_home
PrivateTmp=yes
ProtectKernelTunables=yes
ProtectControlGroups=yes

[Install]
WantedBy=multi-user.target
UNIT
    sed -i '/^$/N;/^\n$/D' /etc/systemd/system/llm-server.service /etc/systemd/system/llm-caddy.service
    [ "$(cat /etc/systemd/system/llm-caddy.service)" = "$old_caddy_unit" ] || caddy_changed=1

    # --- Firewall: HTTPS (443) and the certificate check (80), nothing else -------------------
    if command -v ufw >/dev/null 2>&1 && grep -q '^Status: active' < <(ufw status 2>/dev/null); then
        step "Opening ports 80 and 443 in ufw (for Caddy)"
        ufw allow 80/tcp comment 'LLM Server (Caddy)' >/dev/null
        ufw allow 443/tcp comment 'LLM Server (Caddy)' >/dev/null
    fi
    info "Also allow TCP 80 and 443 in your cloud provider's firewall, and limit SSH to your own IP."
    if [ "$TLS_INTERNAL" = 0 ]; then
        local ips; ips=$(getent ahostsv4 "$DOMAIN" 2>/dev/null | awk '{print $1}' | sort -u | tr '\n' ' ' || true)
        if [ -n "$ips" ]; then info "$DOMAIN points at: $ips"
        else warn "$DOMAIN doesn't resolve yet. Point its DNS A record at this VM's public IP; Caddy keeps retrying the certificate."; fi
    fi

    # --- Start ---------------------------------------------------------------------------
    step "Starting the services"
    if have_systemd; then
        systemctl daemon-reload
        systemctl enable --now llm-server.service llm-caddy.service >/dev/null 2>&1 || systemctl enable --now llm-server.service llm-caddy.service
        [ "$caddy_changed" = 0 ] || systemctl restart llm-caddy.service
    else
        warn "systemd isn't running here (a container?). The services are written to /etc/systemd/system but"
        warn "not used: starting the same commands with run.sh instead (no restart after a crash or reboot)."
        if [ "$caddy_changed" = 1 ]; then "$INSTALL_DIR/stop.sh" --all >/dev/null 2>&1 || true; fi
        LLM_INSTALL_START=1 "$INSTALL_DIR/run.sh" >/dev/null
    fi
}

show_server_done() {
    local caddy_data="$DATA_DIR/caddy"
    echo
    echo "${C_OK}Done! Chat at https://$DOMAIN  (sign in as 'admin')${C_OFF}"
    info "The first visit can take a minute while Caddy gets the HTTPS certificate."
    [ "$TLS_INTERNAL" = 0 ] || info "--tls-internal: Caddy's own certificate; its root is $caddy_data/data/caddy/pki/authorities/local/root.crt"
    info "The model takes about 1-3 minutes to load after each start (longer on a CPU)."
    info "On this VM itself (SSH): curl http://127.0.0.1:$PORT/health  (admin without signing in, e.g. ssh -L $PORT:127.0.0.1:$PORT)"
    info "API for apps: https://$DOMAIN/v1  (create a key: Settings > Apps and devices)"
    local backups="off"
    [ -z "$BACKUP_DIR" ] || backups="$BACKUP_DIR (daily at 03:00, keeps $(json_get "$DATA_DIR/config.json" backup_keep))"
    info "Data: $DATA_DIR   Backups: $backups"
    info "Services: systemctl status llm-server llm-caddy   (sudo systemctl restart llm-server after editing config.json)"
    info "Logs: journalctl -u llm-server -u llm-caddy, and $DATA_DIR/logs"
}

# ------------------------------------------------------------------ desktop mode

install_desktop_parts() {
    chmod 700 "$DATA_DIR/logs" "$DATA_DIR/knowledge" 2>/dev/null || true
    local unit_dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user" use_unit=0
    if [ "$NO_SERVICE" = 0 ] && have_systemd && systemctl --user show-environment >/dev/null 2>&1; then use_unit=1; fi
    if [ "$use_unit" = 1 ]; then
        step "Creating the systemd user service (starts the server when you log in)"
        mkdir -p "$unit_dir"
        cat > "$unit_dir/llm-server.service" <<UNIT
[Unit]
Description=LLM Server (chat + API) with its llama.cpp engine; watchdog included
StartLimitIntervalSec=0

[Service]
Type=simple
Environment=LLM_DATA_DIR=$DATA_DIR
Environment=PYTHONUNBUFFERED=1
WorkingDirectory=$DATA_DIR
ExecStart=$INSTALL_DIR/venv/bin/python $INSTALL_DIR/app/supervise.py
Restart=on-failure
RestartSec=10s
KillMode=mixed
TimeoutStopSec=45s
UMask=0077

[Install]
WantedBy=default.target
UNIT
        systemctl --user daemon-reload
        systemctl --user enable llm-server.service >/dev/null 2>&1 || true
        info "To keep it running after you log out or before you log in: sudo loginctl enable-linger $USER"
    else
        rm -f "$unit_dir/llm-server.service" 2>/dev/null || true
        [ "$NO_SERVICE" = 1 ] || info "No systemd user session here: start the server with $INSTALL_DIR/run.sh"
    fi
    step "Starting the server"
    LLM_INSTALL_START=1 "$INSTALL_DIR/run.sh" >/dev/null || true   # what went wrong is found out below
}

show_desktop_done() {
    local host; host=$(json_get "$DATA_DIR/config.json" host)
    echo
    echo "${C_OK}Done! Chat at http://127.0.0.1:$PORT${C_OFF}"
    info "The model takes about 10-60 seconds to load (longer on a CPU); the page shows when it's ready."
    info "API for apps: http://127.0.0.1:$PORT/v1  (OpenAI-compatible)"
    [ "$host" != "0.0.0.0" ] || info "Other devices on your network: http://$(hostname -I 2>/dev/null | awk '{print $1}'):$PORT (they need a password or key)"
    info "Start / stop: $INSTALL_DIR/run.sh, $INSTALL_DIR/stop.sh   Password: $INSTALL_DIR/set-password.sh"
    info "Logs: $DATA_DIR/logs   Uninstall: $INSTALL_DIR/uninstall.sh"
    if [ -n "$BACKUP_DIR" ]; then info "Daily backups: $BACKUP_DIR"; else info "Daily backups are off (--backup-dir <folder> turns them on)."; fi
}

# The app files (generated by linux/build.py: a gzip'd tar, base64)
payload() {
    base64 -d <<'__LLM_PAYLOAD__'
__PAYLOAD__
__LLM_PAYLOAD__
}

main
