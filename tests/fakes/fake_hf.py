#!/usr/bin/env python3
"""Fake Hugging Face Hub for tests: model search, file tree, and resumable downloads
(slowed down so progress and cancelling can be tested). Usage: fake_hf.py <port>
Point the server at it with HF_ENDPOINT=http://127.0.0.1:<port>."""
import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FILES = {"tester/Tiny-GGUF": {"Tiny-Q4_K_M.gguf": 600_000, "Tiny-Q8_0.gguf": 3_000_000,
                              "mmproj-F16.gguf": 200_000, "big/Tiny-F16-00001-of-00002.gguf": 9}}


def blob(n):
    return b"GGUF" + bytes(n - 4)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj):
        b = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        p = self.path
        if p.startswith("/api/models?"):
            return self._json([{"id": "tester/Tiny-GGUF", "downloads": 12345, "likes": 9},
                               {"id": "other/Nothing-GGUF", "downloads": 10, "likes": 0}])
        m = re.match(r"/api/models/(.+)/tree/main", p)
        if m:
            files = FILES.get(m.group(1), {})
            return self._json([{"type": "file", "path": k, "size": 100, "lfs": {"size": v}} for k, v in files.items()]
                              + [{"type": "file", "path": "README.md", "size": 10}])
        m = re.match(r"/(.+?/.+?)/resolve/main/(.+)", p)
        if m and m.group(2) in FILES.get(m.group(1), {}):
            data, start = blob(FILES[m.group(1)][m.group(2)]), 0
            rng = self.headers.get("Range")
            if rng:
                start = int(re.match(r"bytes=(\d+)-", rng).group(1))
            self.send_response(206 if rng else 200)
            self.send_header("Content-Length", str(len(data) - start))
            self.end_headers()
            try:
                for i in range(start, len(data), 100_000):
                    self.wfile.write(data[i:i + 100_000])
                    time.sleep(0.05)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        self.send_response(404)
        self.end_headers()


ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
