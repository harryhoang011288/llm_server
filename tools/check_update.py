"""Checks on a real install what an update keeps: `check_update.py config.json before`, run the installer with the
processor (--cpu / -Cpu), then `check_update.py config.json after`. Used by .github/workflows/install-tests.yml.

"before" makes it look like an install on a graphics card, with a setting its owner changed."""
import json
import sys

SIZED = {"device": "gpu", "ctx": 32768, "parallel": 4}      # for the graphics card
CHOSEN = {"max_tokens": 1234}


def main(path, step):
    with open(path, encoding="utf-8-sig") as f:
        cfg = json.load(f)
    if step == "before":
        with open(path, "w", encoding="utf-8") as f:    # in place: its owner and permissions stay
            json.dump({**cfg, **SIZED, **CHOSEN}, f)
        return 0
    now = {name: cfg.get(name) for name in (*SIZED, *CHOSEN)}
    ok = (now["device"] == "cpu" and (now["ctx"], now["parallel"]) != (SIZED["ctx"], SIZED["parallel"])
          and now["max_tokens"] == CHOSEN["max_tokens"] and bool(cfg.get("password_hash")))
    print("ok   " if ok else "FAIL ", now)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
