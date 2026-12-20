"""Web search (Brave or DuckDuckGo) and safe page fetching (public addresses only)."""

import os
import re
import socket
from typing import List, Optional

from . import state as shared


BRAVE_ENDPOINT = os.environ.get("BRAVE_ENDPOINT", "https://api.search.brave.com/res/v1/web/search")
DDG_ENDPOINT = os.environ.get("DDG_ENDPOINT", "https://html.duckduckgo.com/html/")

WEB_TOOL = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": (
            "Search the web. Use it when the question needs current or specific facts you may "
            "not know or that may have changed: news, prices, versions, releases, events, people, "
            "opening hours, sports results. Don't use it for general knowledge, math, coding, "
            "writing or chit-chat."),
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string",
                                     "description": "A short search query, as typed into a search engine"}},
            "required": ["query"],
        },
    },
}
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) llm-server/1.0"}


def html_to_text(html: str) -> str:
    import html as htmllib
    html = re.sub(r"(?is)<(script|style|noscript|svg|head|nav|footer|form)[^>]*>.*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h\d>", "\n", html)
    text = htmllib.unescape(re.sub(r"<[^>]+>", " ", html))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def search_brave(query: str, key: str, n: int = 5) -> List[dict]:
    import httpx
    r = httpx.get(BRAVE_ENDPOINT, params={"q": query, "count": n},
                  headers={"Accept": "application/json", "X-Subscription-Token": key}, timeout=10)
    r.raise_for_status()
    return [{"title": x.get("title", ""), "url": x.get("url", ""),
             "snippet": html_to_text(x.get("description", ""))}
            for x in (r.json().get("web") or {}).get("results", [])[:n]]


def search_ddg(query: str, n: int = 5) -> List[dict]:
    import httpx
    from urllib.parse import parse_qs, unquote, urlparse
    r = httpx.post(DDG_ENDPOINT, data={"q": query}, headers=UA, timeout=10, follow_redirects=True)
    r.raise_for_status()
    out = []
    blocks = re.split(r'class="result results_links', r.text)[1:]
    for b in blocks:
        m = re.search(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', b, re.S)
        if not m:
            continue
        href = m.group(1).replace("&amp;", "&")
        if "uddg=" in href:  # DuckDuckGo redirect link
            href = unquote(parse_qs(urlparse(href).query).get("uddg", [href])[0])
        if href.startswith("//"):
            href = "https:" + href
        if "duckduckgo.com/y.js" in href:  # ad
            continue
        s = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', b, re.S)
        out.append({"title": html_to_text(m.group(2)), "url": href,
                    "snippet": html_to_text(s.group(1)) if s else ""})
        if len(out) >= n:
            break
    return out


class BlockedAddress(Exception):
    """A page address that web search must not fetch (this PC, the home network, ...)."""


def public_ip(ip: str) -> bool:
    """True only for addresses on the public internet. Refuses loopback, private (LAN),
    link-local, CGNAT/Tailscale (100.64.0.0/10), multicast, reserved and unspecified
    addresses, also when wrapped in IPv6 (IPv4-mapped, NAT64, 6to4, Teredo)."""
    import ipaddress
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return False
    if a.version == 6:
        inner = []
        if a.ipv4_mapped:
            inner.append(a.ipv4_mapped)
        if a in ipaddress.ip_network("64:ff9b::/96") or a in ipaddress.ip_network("64:ff9b:1::/48"):
            inner.append(ipaddress.IPv4Address(int(a) & 0xFFFFFFFF))
        if a.sixtofour:
            inner.append(a.sixtofour)
        if a.teredo:
            inner.extend(a.teredo)
        if inner:
            return all(public_ip(str(x)) for x in inner)
    if (a.is_loopback or a.is_private or a.is_link_local or a.is_multicast or a.is_reserved
            or a.is_unspecified or (a.version == 6 and a.is_site_local)):
        return False
    if a.version == 4 and a in ipaddress.ip_network("100.64.0.0/10"):
        return False
    return a.is_global


def _fetch_exceptions() -> set:
    """Test-only: 'ip:port' pairs that may be fetched although not public (LLM_FETCH_ALLOW_PRIVATE,
    comma-separated). Unset in normal use, so every non-public address is refused."""
    return {x.strip().lower() for x in os.environ.get("LLM_FETCH_ALLOW_PRIVATE", "").split(",") if x.strip()}


def resolve_public(host: str, port: int) -> str:
    """Resolves host and returns one address to connect to. Raises BlockedAddress if any of
    its addresses isn't public, so a name can't mix a public and a private answer."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as e:
        raise BlockedAddress(f"can't resolve {host}: {e}")
    ips = list(dict.fromkeys(i[4][0] for i in infos))
    if not ips:
        raise BlockedAddress(f"no address for {host}")
    allowed = _fetch_exceptions()
    for ip in ips:
        key = f"[{ip}]:{port}" if ":" in ip else f"{ip}:{port}"
        if not public_ip(ip) and key.lower() not in allowed:
            raise BlockedAddress(f"{host} is not a public address ({ip})")
    return ips[0]


def safe_get(url: str, headers: Optional[dict] = None, timeout: float = 6, max_redirects: int = 5,
             max_bytes: int = 5_000_000):
    """GET for addresses found on the web (search results, links read by a tool). Only public
    addresses are fetched: the name is resolved and checked, then the connection goes to that
    checked address (with the original Host header and TLS name), so DNS can't switch to a
    private address between the check and the connection. Redirects are followed by hand and
    checked the same way. Connects directly (no system proxy): a proxy would connect to the
    address itself. Reads at most max_bytes of the body (the rest is dropped); the response's
    final address is in .url_final."""
    import httpx
    with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as client:
        for _ in range(max_redirects + 1):
            u = httpx.URL(url)
            if u.scheme not in ("http", "https") or not u.host:
                raise BlockedAddress(f"not a web address: {url[:100]}")
            port = u.port or (443 if u.scheme == "https" else 80)
            ip = resolve_public(u.host, port)
            h = dict(headers or {})
            h["Host"] = u.netloc.decode("ascii")
            ext = {"sni_hostname": u.host} if u.scheme == "https" else {}
            req = client.build_request("GET", u.copy_with(host=ip), headers=h, extensions=ext)
            r = client.send(req, stream=True)
            try:
                if r.is_redirect and r.headers.get("location"):
                    url = str(u.join(r.headers["location"]))
                    continue
                body = bytearray()
                for part in r.iter_bytes():
                    body += part
                    if len(body) >= max_bytes:
                        del body[max_bytes:]
                        break
            finally:
                r.close()
            # A plain response with the (already decoded) body, so .text/.content work as usual.
            hdrs = [(k, v) for k, v in r.headers.multi_items()
                    if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")]
            out = httpx.Response(r.status_code, headers=hdrs, content=bytes(body), request=r.request)
            out.url_final = str(u)
            out.truncated = len(body) >= max_bytes
            return out
    raise BlockedAddress("too many redirects")


def fetch_page_text(url: str, limit: int = 1500) -> str:
    try:
        r = safe_get(url, headers=UA, timeout=6)
        if r.status_code != 200 or "html" not in r.headers.get("content-type", "html"):
            return ""
        return html_to_text(r.text[:400_000])[:limit]
    except Exception:
        return ""


def web_search(query: str) -> List[dict]:
    """Searches (Brave if a key is set, else DuckDuckGo) and reads the top pages."""
    from concurrent.futures import ThreadPoolExecutor
    results, key = [], shared.SETTINGS.get("brave_api_key")
    if key:
        try:
            results = search_brave(query, key)
        except Exception as e:
            print("Brave search failed, using DuckDuckGo:", e)
    if not results:
        results = search_ddg(query)
    with ThreadPoolExecutor(3) as pool:
        texts = list(pool.map(fetch_page_text, [r["url"] for r in results[:3]]))
    for r, t in zip(results, texts):
        r["text"] = t
    return results
