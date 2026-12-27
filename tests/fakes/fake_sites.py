"""Websites for the crawler's tests: each is a dict of pages on a port of its own, and notes who asked for what."""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Site:
    """pages: {path: HTML, or (status, headers, body)}. A missing /robots.txt answers 404, as on most websites."""

    def __init__(self, pages=None):
        self.pages, self.asked, self.agents = dict(pages or {}), [], set()
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                site.asked.append(self.path)
                site.agents.add(self.headers.get("User-Agent"))
                found = site.pages.get(self.path, (404, {}, "not found"))
                status, headers, body = found if isinstance(found, tuple) else (200, {}, found)
                if headers.get("ETag") and self.headers.get("If-None-Match") == headers["ETag"]:
                    status, body = 304, ""
                body = body if isinstance(body, bytes) else body.encode()
                self.send_response(status)
                for name, value in {"Content-Type": "text/html; charset=utf-8", "Content-Length": str(len(body)), **headers}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.server.server_port}"
        self.url = f"http://{self.host}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def html(title, text="", links=(), head=""):
    """A page with enough text to count as one. links: [(address, words)]."""
    body = text if len(text) > 300 else text + " This page says a little more, so that it counts as a real one." * 6
    return (f"<html lang='en'><head><title>{title}</title>{head}</head><body><nav>{''.join(f'<a href={a!r}>{w}</a>' for a, w in links)}</nav>"
            f"<main><h1>{title}</h1><p>{body}</p></main></body></html>")
