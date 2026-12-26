"""Writes config.json for both installers: `llm_server.py write-settings`. What an update keeps is decided only here.

An installer passes what it knows in environment variables LLM_SET_<NAME>, so a key is in no list of processes and no
shell has to quote a path. Empty or missing means not given; yes and no are 1 and 0. Standard library only."""

import json
import os
import shutil

from .accounts import write_json

PREFIX = "LLM_SET_"
SERVER_ONLY = ("server_mode", "proxy_port", "public_url", "domain", "tls_internal", "acme_email")


def apply(cfg: dict, new: dict):
    """Changes the settings of an earlier install (cfg, {} for a new one) to what the installer found and was asked for (new).
    Everything else stays: password, app keys, search key, chosen model, changes in Settings..."""
    def yes(name):
        return new.get(name) == "1"
    server = yes("server_mode")
    # Behind Caddy the server is never reachable directly.
    cfg["host"] = "127.0.0.1" if server else "0.0.0.0" if yes("listen_all") else cfg.get("host") or "127.0.0.1"
    if "port" in new or "port" not in cfg:
        cfg["port"] = int(new.get("port", 8000))

    # Context and replies at once stay as chosen, unless they are given now. They are sized for the graphics card or the
    # processor, so after a change from one to the other they start again from the recommended values.
    changed = cfg.get("device", "gpu") != new["device"]
    for name in ("ctx", "parallel"):
        if name in new:
            cfg[name] = int(new[name])
        elif changed or name not in cfg:
            cfg[name] = int(new["preset_" + name])
    cfg["device"] = new["device"]
    if "threads" in new:
        cfg["threads"] = int(new["threads"])
    cfg.setdefault("max_tokens", 4096)

    model, mmproj, now = new["model"], new.get("mmproj", ""), cfg.get("model")
    if yes("keep_model") and now and now != model and os.path.isfile(now):
        # Settings switched the model while the installer was downloading.
        model, mmproj = now, cfg.get("mmproj") or ""
        if yes("no_vision") or not os.path.isfile(mmproj):
            mmproj = ""
    cfg.update(llama_server=new["llama_server"], model=model, mmproj=mmproj, embed_model=new.get("embed_model", ""))
    if yes("embed_chosen"):
        cfg["embed_chosen"] = True      # updates never replace it
    if "draft_model" in new:
        cfg["draft_model"] = new["draft_model"]
    if yes("api_key_set") or "api_key" not in cfg:
        cfg["api_key"] = new.get("api_key", "")

    # Daily backups are on unless turned off (""). An update keeps the folder chosen before.
    folder = new.get("backup_dir")
    if folder == "off":
        cfg["backup_dir"] = ""
    elif folder or "backup_dir" not in cfg:
        cfg["backup_dir"] = os.path.abspath(folder or os.path.join(new["data_dir"], "backups"))
    if "backup_keep" in new:
        cfg["backup_keep"] = int(new["backup_keep"])
    cfg.setdefault("backup_keep", 14 if server else 7)
    cfg.setdefault("backup_hour", 3)

    if server:
        cfg.update(server_mode=True, proxy_port=int(new["proxy_port"]), public_url="https://" + new["domain"],
                   domain=new["domain"], start_at_boot=True)
        if "tls_internal" in new:
            cfg["tls_internal"] = yes("tls_internal")
        if "acme_email" in new:
            cfg["acme_email"] = new["acme_email"]
    else:
        for name in SERVER_ONLY:
            cfg.pop(name, None)


def make_backup_folder(folder: str, private: bool):
    try:
        os.makedirs(folder, exist_ok=True)
        if private and os.name == "posix":
            os.chmod(folder, 0o700)
    except OSError as e:
        raise SystemExit(f"The backup folder {folder} isn't available ({e.strerror}). Name another one with "
                         f"{'-BackupDir' if os.name == 'nt' else '--backup-dir'}.")


def main():
    new = {k[len(PREFIX):].lower(): v for k, v in os.environ.items() if k.startswith(PREFIX) and v}
    path = os.path.join(new["data_dir"], "config.json")
    try:
        with open(path, encoding="utf-8-sig") as f:
            cfg = json.load(f)
        if not isinstance(cfg, dict):
            raise ValueError
    except FileNotFoundError:
        cfg = None
    except ValueError:      # never replaced by one without the password and the keys
        raise SystemExit(f"The settings file {path} can't be read (a typo?). Fix it or restore it from a backup, then run this again.")
    update, before = cfg is not None, dict(cfg or {})
    cfg = dict(before)
    apply(cfg, new)
    if cfg["backup_dir"]:
        make_backup_folder(cfg["backup_dir"], private="backup_dir" in new or "backup_dir" not in before)
    if update:
        saved = path + ".before-update"     # tools/rollback.py puts it back if the update fails
        shutil.copy2(path, saved)
        if os.name == "posix":
            os.chown(saved, os.stat(path).st_uid, os.stat(path).st_gid)
            os.chmod(path, 0o600)
    os.umask(0o077)     # for this account only: it holds the password and the keys
    write_json(path, cfg)
    if update and before.get("device", "gpu") != cfg["device"]:
        print(f"    The engine runs on the {'processor' if cfg['device'] == 'cpu' else 'graphics card'} now: context {cfg['ctx']}, "
              f"replies at once {cfg['parallel']} (before: {before.get('ctx')}, {before.get('parallel')}).")
