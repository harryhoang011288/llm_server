#!/usr/bin/env python3
"""Fake Serve CLI. FAKE_TS_FILE makes changes persistent for the next process."""
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
port = os.environ.get("FAKE_TS_PORT", "8000")
site = "gaming-pc.tail1234.ts.net"
address = site + ":443"
file = Path(os.environ["FAKE_TS_FILE"]) if "FAKE_TS_FILE" in os.environ else None
if file:
    config = json.loads(file.read_text()) if file.exists() else {}
else:
    config = {"TCP": {"443": {"HTTPS": True}},
              "Web": {address: {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{port}"}}}}}
if args == ["serve", "status", "--json"]:
    print(json.dumps(config))
elif args == ["status", "--json"]:
    print(json.dumps({"BackendState": os.environ.get("FAKE_TS_STATE", "Running"), "Self": {"DNSName": site + "."}}))
elif file:
    with file.with_suffix(".commands").open("a") as log:
        print(" ".join(args), file=log)
    if os.getenv("FAKE_TS_FAIL"):
        sys.exit("private CLI error details")
    if os.getenv("FAKE_TS_NOOP"):
        sys.exit(0)
    if args[:4] == ["serve", "--bg", "--https=443", "--set-path=/"] and len(args) == 5:
        config.setdefault("TCP", {})["443"] = {"HTTPS": True}
        config.setdefault("Web", {})[address] = {"Handlers": {"/": {"Proxy": args[4]}}}
    elif args == ["serve", "--https=443", "--set-path=/", "off"]:
        handlers = config["Web"][address]["Handlers"]
        del handlers["/"]
        if not handlers:
            del config["Web"][address]
            del config["TCP"]["443"]
    else:
        sys.exit("unexpected arguments")
    file.write_text(json.dumps(config))
else:
    sys.exit(1)
