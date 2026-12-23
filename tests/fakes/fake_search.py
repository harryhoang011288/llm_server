#!/usr/bin/env python3
"""Fake Brave Search API (/brave, key "good-key", or "urls|<url>|..." to list given pages),
DuckDuckGo HTML (/ddg), result pages (/page1..., /refused, /script, /late) and /redirect?to=<url> for tests.
Usage: fake_search.py <port>
Point the server at it with BRAVE_ENDPOINT=http://127.0.0.1:<port>/brave and
DDG_ENDPOINT=http://127.0.0.1:<port>/ddg."""
import json
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1])


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, body, ctype="text/html", code=200):
        b = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path == "/brave":
            token = self.headers.get("X-Subscription-Token") or ""
            if token.startswith("urls|"):  # key "urls|<url>|<url>": results pointing at these pages
                res = [{"title": f"Listed {i}", "url": x, "description": "listed"}
                       for i, x in enumerate(token.split("|")[1:], 1)]
                return self.send(json.dumps({"web": {"results": res}}), "application/json")
            if token != "good-key":
                return self.send('{"error":"bad key"}', "application/json", 401)
            res = [{"title": f"Brave result {i} for {q['q'][0]}", "url": f"http://127.0.0.1:{PORT}/page{i}",
                    "description": f"<strong>Snippet</strong> {i}"} for i in (1, 2)]
            return self.send(json.dumps({"web": {"results": res}}), "application/json")
        if u.path == "/redirect":  # /redirect?to=<url>
            self.send_response(302)
            self.send_header("Location", q["to"][0])
            self.end_headers()
            return
        if u.path == "/refused":  # as many sites answer programs
            return self.send("<h1>Access denied</h1>" + "<p>Automated requests are not allowed.</p>" * 9, code=403)
        if u.path == "/script":
            return self.send("<html><body>Turn on JavaScript to see this page</body></html>")
        if u.path == "/late":  # the article starts after half a megabyte of code and a long menu
            return self.send("<html><body><style>" + "x{}" * 170_000 + "</style>" + "<div>Menu entry</div>" * 200 +
                             "<main><h1>Late article</h1>" + "<p>The answer is 42.</p>" * 120 +
                             "<p>Last line of the article.</p></main></body></html>")
        if u.path.startswith("/page"):
            return self.send(f"<html><head><style>x{{}}</style></head><body><nav>menu</nav><h1>Page {u.path}</h1>"
                             f"<p>The llama.cpp release b9999 came out today.</p><p>Host {self.headers['Host']}</p>"
                             f"<p>{'It fixes a few bugs. ' * 9}</p><script>bad()</script></body></html>")
        self.send("not found", code=404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        q = urllib.parse.parse_qs(self.rfile.read(n).decode())["q"][0]
        first = 4 if q.startswith("two ") else 1  # a query starting "two " lists other pages (/page4-6)
        rows = "".join(
            f'<div class="result results_links results_links_deep web-result"><h2><a rel="nofollow" class="result__a" '
            f'href="//duckduckgo.com/l/?uddg={urllib.parse.quote(f"http://127.0.0.1:{PORT}/page{first + i - 1}")}'
            f'&amp;rut=x">DDG &amp; result {i}: {q}</a></h2><a class="result__snippet" href="#">ddg <b>snippet</b> {i}</a>'
            '</div>' for i in (1, 2, 3))
        self.send(f"<html><body>{rows}</body></html>")


ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
