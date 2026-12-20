#!/usr/bin/env python3
"""Fake `tailscale` CLI for tests: reports that this server (port from FAKE_TS_PORT) is shared
over Tailscale Serve at https://gaming-pc.tail1234.ts.net. Use with LLM_TAILSCALE=<this file>."""
import json
import os
import sys

a = sys.argv[1:]
port = os.environ.get("FAKE_TS_PORT", "8000")
if a[:3] == ["serve", "status", "--json"]:
    print(json.dumps({"TCP": {"443": {"HTTPS": True}},
                      "Web": {"gaming-pc.tail1234.ts.net:443": {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{port}"}}}}}))
elif a[:2] == ["status", "--json"]:
    print(json.dumps({"BackendState": "Running", "Self": {"DNSName": "gaming-pc.tail1234.ts.net."}}))
