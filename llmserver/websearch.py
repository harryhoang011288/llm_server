"""Web search and safe page fetching (public addresses only).

The server's own index (web_answers.py) answers first. Only when it finds too little is somebody else asked: Brave if a key
is saved, else DuckDuckGo. Admins can turn that backup off."""

import os
import re
import socket
import threading
import time
from typing import Callable, Dict, List, Optional

from . import state as shared
from .grounding import identifiers, normalize, patterns
from .web_text import FULL_PAGE, html_to_text, page_text


BRAVE_ENDPOINT = os.environ.get("BRAVE_ENDPOINT", "https://api.search.brave.com/res/v1/web/search")
DDG_ENDPOINT = os.environ.get("DDG_ENDPOINT", "https://html.duckduckgo.com/html/")

MAX_QUERIES = 2       # searches per web_search call
MAX_RESULTS = 6       # results given to the model per call (both queries together)
READ_PAGES = 3        # so many pages with text are waited for
PAGES_TEXT = 4500     # characters that the model gets of all pages together: the pieces that say most (web_parts.py)
PAGES_WAIT = 6        # seconds to wait for the pages at most
PAGES_GRACE = 2       # seconds that better results still get once READ_PAGES pages are in
FULL_TEXT = 100_000   # characters of a page that are looked through
PDF, PDF_BYTES = re.compile(r"\.pdf(?:$|[?#])", re.I), 10_000_000     # a longer one isn't read
DDG_RETRY_PAUSE = float(os.environ.get("LLM_DDG_RETRY_PAUSE", 1.5))  # seconds before asking again after a bot check
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) llm-server/1.0"}
_certificates = None


def certificates():
    """The trusted certificates, loaded once: httpx loads them again for every new client, 0.4 s each on Windows."""
    global _certificates
    if _certificates is None:
        import httpx
        _certificates = httpx.create_ssl_context()
    return _certificates


# Words that ask for something recent. Such a query gets the month and year added when it has no
# year, so the engine prefers recent pages (small models often leave the date out).
_RECENT = re.compile(
    r"\b(news|headlines?|latest|newest|today'?s?|tonight|yesterday|this (?:week|month|year)|right now|"
    r"breaking|currently|current|recent|recently|upcoming|this weekend)\b"
    r"|tin tức|mới nhất|hôm nay|hôm qua|tuần này|hiện nay|gần đây", re.I)
_YEAR = re.compile(r"\b(?:19|20)\d\d\b")
# Request words around a query ("search the web for ...", "can you look up ..."), not search terms.
_FILLER = re.compile(
    r"^(?:(?:please|hey|ok|okay)[, ]+)?(?:(?:can|could|would) you (?:please )?)?"
    r"(?:(?:do a |run a )?(?:web )?search(?: the web| online| the internet)?(?: for| about)?|look up|google(?! (?:maps?|translate|dịch|drive|docs|sheets|slides|forms|photos|flights|calendar|chrome|play|earth|meet|scholar|classroom|cloud|home|pay|ads|pixel)\b)|"
    r"find(?: me)?(?: out)?|tell me|show me)\s+", re.I)
_SPACES = re.compile(r"\s+")
MAX_QUERY_CHARS = 150


def clean_query(q) -> str:
    """One query as a search engine wants it: no request words, quotes around the whole thing,
    trailing ? or ., extra spaces; at most MAX_QUERY_CHARS (cut at a word)."""
    q = _SPACES.sub(" ", str(q or "")).strip()
    for _ in range(2):  # "please search for ..." needs two passes at most
        q = _FILLER.sub("", q).strip()
    if len(q) > 1 and q[0] in "\"'\u201c" and q[-1] in "\"'\u201d" and q.count('"') <= 2:
        q = q[1:-1].strip()
    q = q.rstrip("?.!;,: ").strip()
    if len(q) > MAX_QUERY_CHARS:
        q = q[:MAX_QUERY_CHARS].rsplit(" ", 1)[0]
    return q


def _current_years(q: str, now, user_text: str = "") -> str:
    """In a query about something recent, an older year the user didn't write is a slip of the
    model (small models often use the year their training ended): it becomes this year. Last
    year stays in January (December's news)."""
    def fix(m):
        y = int(m.group(0))
        if y >= now.year or m.group(0) in user_text or (now.month == 1 and y == now.year - 1):
            return m.group(0)
        return str(now.year)
    return _YEAR.sub(fix, q)


def plan_queries(args: dict, now=None, user_text: str = "") -> List[dict]:
    """The searches for one web_search call: [{"q": query to send, "plain": the same without an
    added date}]. Takes `queries` (a list or a string) and/or `query`; cleans them, drops
    repeats, keeps MAX_QUERIES. A query that asks for something recent gets "Month Year" when
    it names no year, and this year in place of an older one the user didn't write."""
    raw = args.get("queries")
    raw = [raw] if isinstance(raw, str) else list(raw) if isinstance(raw, list) else []
    if args.get("query"):
        raw.insert(0, args["query"])
    out, seen = [], set()
    for x in raw:
        q = clean_query(x) if isinstance(x, (str, int, float)) else ""
        if q and q.lower() not in seen:
            seen.add(q.lower())
            dated = q
            if now is not None and _RECENT.search(q):
                if _YEAR.search(q):
                    q = dated = _current_years(q, now, user_text)
                else:
                    dated = f"{q} {now.strftime('%B')} {now.year}"
            out.append({"q": dated, "plain": q})
        if len(out) >= MAX_QUERIES:
            break
    return out


class NothingToSearch(Exception):
    """The own index is empty or broken, and nobody else may be asked."""


class SearchBlocked(Exception):
    """The search engine answered with a bot check, not results (usually passes on a retry)."""


class Found(list):
    """Results. `missing` says why the backup added nothing, although the own index found too little."""
    missing = ""


def why(error) -> str:
    return "DuckDuckGo turned this search away, because it takes the server for a program" if isinstance(error, SearchBlocked) else "the backup search engine couldn't be asked"


def count(engine, outcome):
    """For Settings and the self-check: how often the backup answers, turns this server away or fails."""
    if shared.OWN_SEARCH:
        shared.OWN_SEARCH.count(engine, outcome)


def search_brave(query: str, key: str, n: int = 5, *, country="", language="") -> List[dict]:
    import httpx
    params = {"q": query, "count": n}
    if country:
        params["country"] = country.upper()
    if language:
        params["search_lang"] = language.lower()
    r = httpx.get(BRAVE_ENDPOINT, params=params,
                  headers={"Accept": "application/json", "X-Subscription-Token": key}, timeout=10,
                  verify=certificates())
    r.raise_for_status()
    return [{"title": x.get("title", ""), "url": x.get("url", ""),
             "snippet": html_to_text(x.get("description", ""))}
            for x in (r.json().get("web") or {}).get("results", [])[:n]]


def search_ddg(query: str, n: int = 5, *, country="", language="") -> List[dict]:
    import httpx
    from urllib.parse import parse_qs, unquote, urlparse
    params = {"q": query}
    if country:
        params["kl"] = country.lower() + "-" + (language or "en").lower()
    r = httpx.post(DDG_ENDPOINT, data=params, headers=UA, timeout=httpx.Timeout(10, connect=5),
                   follow_redirects=True, verify=certificates())
    r.raise_for_status()
    if r.status_code == 202 or "anomaly-modal" in r.text:
        # Now and then DuckDuckGo answers with a "are you a bot" puzzle (HTTP 202) instead of results.
        raise SearchBlocked("DuckDuckGo asked for a human check instead of giving results")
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


class UnknownHost(BlockedAddress):
    """Nobody knows the name, or this server has no connection to ask."""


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
        raise UnknownHost(f"can't resolve {host}: {e}")
    ips = list(dict.fromkeys(i[4][0] for i in infos))
    if not ips:
        raise UnknownHost(f"no address for {host}")
    allowed = _fetch_exceptions()
    for ip in ips:
        key = f"[{ip}]:{port}" if ":" in ip else f"{ip}:{port}"
        if not public_ip(ip) and key.lower() not in allowed:
            raise BlockedAddress(f"{host} is not a public address ({ip})")
    return ips[0]


_META_CHARSET = re.compile(rb"""<meta[^>]{0,200}?charset\s*=\s*["']?\s*([\w-]{2,30})""", re.I)
# As browsers read them: the wider set these names stand for in practice.
_CHARSETS = {"iso-8859-1": "cp1252", "latin1": "cp1252", "us-ascii": "cp1252", "gb2312": "gb18030", "gbk": "gb18030",
             "shift_jis": "cp932", "x-sjis": "cp932", "ks_c_5601-1987": "cp949", "euc-kr": "cp949"}


def page_encoding(data: bytes, cut: bool = False) -> str:
    """The text encoding of a page whose server doesn't name one: UTF-8 if it is valid (cut: the page
    was cut at the size limit, maybe inside a letter), else what its <meta charset> says, else Windows-1252."""
    import codecs
    try:
        codecs.getincrementaldecoder("utf-8")().decode(data, final=not cut)
        return "utf-8"
    except UnicodeDecodeError:
        pass
    m = _META_CHARSET.search(data[:4096])
    name = m[1].decode("ascii", "ignore").lower() if m else ""
    name = _CHARSETS.get(name, name)
    try:
        return "cp1252" if not name or name.startswith("utf") else codecs.lookup(name).name
    except LookupError:
        return "cp1252"


def safe_get(url: str, headers: Optional[dict] = None, timeout: float = 6, max_redirects: int = 5,
             max_bytes: int = 5_000_000, allow: Optional[Callable[[str], bool]] = None):
    """GET for addresses found on the web (search results, links read by a tool). Only public
    addresses are fetched: the name is resolved and checked, then the connection goes to that
    checked address (with the original Host header and TLS name), so DNS can't switch to a
    private address between the check and the connection. Redirects are followed by hand and
    checked the same way. Connects directly (no system proxy): a proxy would connect to the
    address itself. Reads at most max_bytes of the body (the rest is dropped); the response's
    final address is in .url_final. timeout is per read; all of it together may take twice as long,
    so a site that sends a few bytes at a time can't hold a chat's slot. allow: asked before each redirect whether to follow it."""
    import httpx
    deadline = time.monotonic() + 2 * timeout
    with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False, verify=certificates()) as client:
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
                    if allow and not allow(url):
                        raise BlockedAddress(f"it leads to {url[:200]}")
                    continue
                body = bytearray()
                for part in r.iter_bytes():
                    body += part
                    if time.monotonic() > deadline:
                        raise httpx.ReadTimeout(f"{u.host} is too slow")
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
            if not out.charset_encoding:
                out.encoding = page_encoding(out.content, out.truncated)
            return out
    raise BlockedAddress("too many redirects")


def fetch_page_text(url: str) -> str:
    try:
        r = safe_get(url, headers=UA, timeout=6, max_bytes=PDF_BYTES if PDF.search(url) else 2_000_000)
        if r.status_code == 200 and r.content[:5] == b"%PDF-" and not r.truncated:
            from .workers import web_pdf
            return web_pdf(r.content, 5)[1]
        if r.status_code != 200 or "html" not in r.headers.get("content-type", "html"):
            return ""
        return page_text(r.text)
    except Exception:
        return ""


def read_pages(results: list, recent: bool = False) -> Dict[int, str]:
    """`results`: search results, or just addresses. Reads all pages side by side; returns the texts that came in, by position.
    Many sites refuse programs or need JavaScript: the next results stand in for them. Once READ_PAGES pages are in, only
    better-ranked ones are waited for, and only for PAGES_GRACE. A page that didn't really open only counts if there are fewer."""
    results = [{"url": r} if isinstance(r, str) else r for r in results]
    pages, news, own = {}, threading.Condition(), shared.OWN_SEARCH

    def read(i):
        text = ""
        try:
            if not results[i].get("closed"):
                text = own.text(results[i], recent) if results[i].get("source") == "index" else fetch_page_text(results[i]["url"])
        finally:
            with news:
                pages[i] = text
                news.notify()

    def full():
        return [i for i in sorted(pages) if len(pages[i]) >= FULL_PAGE][:READ_PAGES]

    def enough():
        return len(pages) == len(results) or len(full()) == READ_PAGES

    def settled():
        return len(pages) == len(results) or all(i in pages for i in range(full()[-1]))

    for i in range(len(results)):  # daemon: a page that is still loading must not hold up a server stop
        threading.Thread(target=read, args=(i,), daemon=True, name="web-page").start()
    with news:
        if news.wait_for(enough, PAGES_WAIT):
            news.wait_for(settled, PAGES_GRACE)
        for i, r in enumerate(results):     # a slow website: its stored text is better than nothing
            if i not in pages and r.get("page"):
                pages[i] = r["page"]
        best = [i for i in sorted(pages) if len(pages[i]) >= FULL_PAGE]
        best += [i for i in sorted(pages) if pages[i] and i not in best][:max(0, READ_PAGES - len(best))]
        return {i: pages[i][:FULL_TEXT] for i in sorted(best)}


def best_parts(questions: List[str], results: List[dict], texts: Dict[int, str]) -> Dict[int, str]:
    """What the model gets of these pages."""
    from . import web_parts
    parts = web_parts.choose(questions, {i: {"title": results[i]["title"], "text": text, "weight": results[i].get("weight")} for i, text in texts.items()},
                             PAGES_TEXT, web_parts.model())
    return {i: text if len(text) == len(texts[i]) else text.rstrip("0123456789.,") for i, text in parts.items()}     # half a number would be a wrong one


def search_backup(query: str, **region) -> List[dict]:
    """Brave if a key is set (DuckDuckGo if Brave fails), else DuckDuckGo."""
    results, key = [], shared.SETTINGS.get("brave_api_key")
    if key:
        try:
            results = [dict(r, source="brave") for r in search_brave(query, key, **region)]
            count("brave", "answered")
        except Exception as e:
            count("brave", "failed")
            print("Brave search failed, using DuckDuckGo:", e)
    if not results:
        import httpx
        try:
            try:
                results = search_ddg(query, **region)
            except (SearchBlocked, httpx.ConnectError, httpx.ConnectTimeout):
                # A bot check, or a connection that didn't open (about 1 in 7 in testing), usually works
                # a moment later; anything else (a timeout mid-answer, an HTTP error) is reported as is.
                time.sleep(DDG_RETRY_PAUSE)
                results = search_ddg(query, **region)
        except Exception as e:
            count("duckduckgo", "refused" if isinstance(e, SearchBlocked) else "failed")
            raise
        count("duckduckgo", "answered")
        results = [dict(r, source="duckduckgo") for r in results]
    return results


def search_dated(query: str, plain: str = "", **region) -> List[dict]:
    """The backup, and once more without the added month and year if nothing has them."""
    return search_backup(query, **region) or (search_backup(plain, **region) if plain and plain != query else [])


def search_one(query: str, plain: str = "", **region) -> List[dict]:
    """[{title, url, snippet, source}]: from the own index, or from the backup too if that finds too little.
    `plain`: the query without an added month and year, for the own index, which knows the dates of its pages."""
    plain, own, found = plain or query, shared.OWN_SEARCH, None
    if own:
        found = own.find(plain, MAX_RESULTS, recent=plain != query)
        if found.enough:
            return [dict(r, trusted=True) for r in own.in_order(plain, found)]
    if not shared.SETTINGS.get("search_backup", True):
        if not found or found.problem:
            raise NothingToSearch(found.problem if found else "there is no web index, and the backup search engine is turned off")
        return own.in_order(plain, found)
    try:
        others = search_dated(query, plain, **region)
    except Exception as e:
        if not (found and found.results):
            raise
        print("The backup search failed:", e)
        others = Found(own.in_order(plain, found))
        others.missing = why(e)
        return others
    # What the own index found wasn't enough, so it comes after.
    there = {r["url"].rstrip("/") for r in others}
    return others + [r for r in found.results if r["url"].rstrip("/") not in there] if found else others


def not_enough(questions, results, texts, parts) -> bool:
    """Whether the own index was trusted, and what the model would read of its pages now shows that the backup must be asked after all."""
    if not results or not results[0].get("trusted") or not shared.SETTINGS.get("search_backup", True):
        return False
    if 0 not in texts:      # it was only known by a link, and it can't be opened
        return True
    if results[0]["named"] or not all(r.get("trusted") for r in results):
        return False
    return not shared.OWN_SEARCH.answered(questions, [results[i] for i in parts], list(parts.values()))


def web_search(queries) -> List[dict]:
    """Runs one or two searches side by side, merges them (first result of each query, then the
    second of each ..., no address twice, at most MAX_RESULTS) and reads their pages.
    `queries`: a string, or plan_queries() output. Raises if every search failed."""
    from concurrent.futures import ThreadPoolExecutor
    plan = [{"q": queries, "plain": queries}] if isinstance(queries, str) else list(queries)
    plan = [p for p in plan if p.get("q")]
    if not plan:
        return []

    def run(i_p, search=search_one):
        i, p = i_p
        if i:
            time.sleep(0.3 * i)  # two requests at the same instant look more like a bot
        try:
            found = search(p["q"], **({"plain": p["plain"]} if p["plain"] != p["q"] else {}))
            # Stable within each query. No extra requests or historical context.
            exact = patterns(identifiers(normalize(p.get("plain") or p["q"])))
            if exact:
                def relevance(result):
                    title = normalize(result["title"])
                    snippet = normalize(result["snippet"])
                    return sum(2 * bool(pat.search(title)) + bool(pat.search(snippet)) for pat in exact)
                found.sort(key=relevance, reverse=True)
            return found, None
        except Exception as e:
            return [], e

    def together(search):
        with ThreadPoolExecutor(len(plan)) as pool:
            done = list(pool.map(lambda i_p: run(i_p, search), enumerate(plan)))
        errors = [e for _, e in done if e is not None]
        if len(errors) == len(done):
            raise errors[0]
        results, seen = Found(), set()
        results.missing = next((getattr(f, "missing", "") or e and why(e) for f, e in done if e or getattr(f, "missing", "")), "")
        for i in range(max(len(f) for f, _ in done)):
            for f, _ in done:
                if i < len(f) and f[i]["url"] not in seen and len(results) < MAX_RESULTS:
                    seen.add(f[i]["url"])
                    results.append(f[i])
        return results
    results, recent = together(search_one), any(p["q"] != p["plain"] for p in plan)
    texts, questions = read_pages(results, recent), [p["plain"] for p in plan]
    parts = best_parts(questions, results, texts)
    if not_enough(questions, results, texts, parts):
        for i, text in texts.items():
            results[i].update(page=text, fetched=time.time())
        named = [dict(r, closed=0 not in texts) for r in results[:1] if r["named"]]     # the website that was asked for stays the first
        try:
            others = together(search_dated)
            there = {r["url"].rstrip("/") for r in others}
            results = (others + [results[i] for i in texts if results[i]["url"].rstrip("/") not in there])
            results = Found((named + [r for r in results if not named or r["url"] != named[0]["url"]])[:MAX_RESULTS])
            results.missing = others.missing
            texts = read_pages(results, recent)
            parts = best_parts(questions, results, texts)
        except Exception as e:
            print("The backup search failed:", e)
            results.missing = why(e)
    for i, text in parts.items():
        results[i]["text"] = text
        if results[i].get("source") == "index":
            results[i]["snippet"] = ""      # these are parts of the text
    if shared.OWN_SEARCH:
        shared.OWN_SEARCH.remember(results)
    return results
