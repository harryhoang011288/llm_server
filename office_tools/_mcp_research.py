"""Read public sources using the server's pinned fetcher. No page can trigger another action."""
import difflib
import hashlib
import io
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal
from urllib.parse import urldefrag, urlsplit

from pydantic import Field

from llmserver import websearch
from llmserver.office_base import OfficeError, tool
from ._mcp_tables import create, require

Url = Annotated[str, Field(min_length=8, max_length=800)]
Urls = Annotated[list[Url], Field(min_length=1, max_length=5)]
MaxResults = Annotated[int, Field(ge=1, le=5)]
Query = Annotated[str, Field(min_length=2, max_length=200)]
Fields = Annotated[list[Annotated[str, Field(min_length=1, max_length=70)]], Field(min_length=1, max_length=10)]


def address(url):
    try:
        u = urlsplit(url)
        if (u.scheme in ("https", "http") and u.hostname and u.username is None and len(url) <= 800
                and not re.search(r'[\s\\<>"\x00-\x1f]', url)):
            return u.hostname.lower()
    except ValueError:
        pass
    raise OfficeError("INVALID_ARGUMENT", "Use a public HTTP or HTTPS URL without credentials.")


def clean(text):
    return " ".join(str(text).split())


def iso(value):
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        return ""


def read(url):
    """Bound both the download and the extracted representation. Never run scripts or load subresources."""
    from bs4 import BeautifulSoup
    address(url)
    try:
        r = websearch.safe_get(url, headers=websearch.UA, timeout=5, max_redirects=3, max_bytes=3_000_000)
        r.raise_for_status()
        address(r.url_final)
        mime = r.headers.get("content-type", "text/html").lower()
        info = dict(url=r.url_final, title="", published="", language="", kind="page",
                    retrieved=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        tables = []
        if "pdf" in mime or r.content.startswith(b"%PDF"):
            from pypdf import PdfReader
            require(not r.truncated, "Choose a PDF under 3 MB.")
            reader = PdfReader(io.BytesIO(r.content))
            require(not reader.is_encrypted and 0 < len(reader.pages) <= 100, "Use a public PDF up to 100 pages.")
            info.update(kind="pdf", title=str((reader.metadata or {}).get("/Title") or "")[:150])
            text = "\n".join(p.extract_text()[:25000] for p in reader.pages[:6])
        elif "html" in mime:
            require(not r.truncated and len(r.content) <= 1_500_000, "Use a smaller HTML page.")
            soup = BeautifulSoup(r.text, "html.parser")
            info["title"] = clean(soup.title.get_text(" "))[:150] if soup.title else ""
            info["language"] = str(soup.html.get("lang", "") if soup.html else "").lower().split("-")[0]
            meta = soup.find("meta", property="article:published_time") or soup.find(
                "meta", attrs={"name": re.compile("^(date|datePublished|pubdate)$", re.I)}) or soup.find("time", datetime=True)
            if meta:
                info["published"] = iso(meta.get("content") or meta.get("datetime"))
            for tag in soup.select("script, style, nav, form, noscript, svg, head, footer"):
                tag.decompose()
            for grid in soup.find_all("table", limit=20):
                rows = []
                for row in grid.find_all("tr", limit=501):
                    cells = row.find_all(["th", "td"], recursive=False, limit=51)
                    if cells:
                        rows.append([clean(c.get_text(" ")) for c in cells])
                tables.append(rows)
            for tag in soup.find_all(["p", "div", "br", "li", "tr", "h1", "h2", "h3", "dd"]):
                tag.insert_after("\n")
            text = soup.get_text(" ")
        else:
            require("text/plain" in mime, "Use an HTML page, text or PDF.")
            text = r.text
        text = "\n".join(s for line in text.splitlines() if (s := clean(line)))
        require(text and len(text) <= 200000, "Use a readable page up to 200,000 characters.")
        return info, text, tables
    except OfficeError:
        raise
    except websearch.BlockedAddress as exc:
        raise OfficeError("BLOCKED_URL", "Cannot resolve this URL to a public address.") from exc
    except Exception as exc:
        raise OfficeError("FETCH_FAILED", "Could not read a public page. Check the link and try again.") from exc


def excerpt(text, topic):
    words = set(re.findall(r"\w{2,}", topic.casefold())) - {"the", "for", "and", "from"}
    parts = re.split(r"\n+|(?<=[.!?])\s+", text)
    best = max(parts, key=lambda s: len(words.intersection(re.findall(r"\w+", s.casefold()))))
    return best[:420]


def evidence(info, text, topic=""):
    return {**info, "quote": excerpt(text, topic)}


def pages(urls):
    require(len(urls) == len(set(urls)), "Use distinct links.")
    with ThreadPoolExecutor(max_workers=3) as pool:
        return list(pool.map(read, urls))


def search(query, *, domain="", after="", before="", country="", language="", file_type="", follow=False,
           news=False, source_type="any", max_results=5):
    topic = websearch.clean_query(query)
    require(len(topic) >= 2, "Give a public search topic.")
    domain = domain.lower().strip(".")
    require(not domain or re.fullmatch(r"[\w.-]{1,120}", domain), "Use a domain without a path.")
    require(file_type in ("", "pdf", "html"), "Choose pdf or html.")
    require(all(not x or re.fullmatch("[a-zA-Z]{2}", x) for x in (country, language)), "Use two-letter region codes.")
    require(all(not x or (len(x) == 10 and iso(x)) for x in (after, before))
            and (not after or not before or after <= before), "Give a valid ISO date interval.")
    filters = (" site:"+domain if domain else "") + (" filetype:pdf" if file_type == "pdf" else "")
    filters += (" after:"+after if after else "") + (" before:"+before if before else "")
    if source_type == "official":
        filters += " official"
    terms = [topic + (" news" if news else "") + filters]

    def lookup(q):
        try:
            return websearch.search_one(q, country=country, language=language)
        except Exception:
            return None
    batches = [lookup(terms[0])]
    if follow:
        # Refine based on coverage, without ever sending the provider words taken from a web page.
        domains = set()
        for hit in batches[0] or []:
            try:
                domains.add(address(hit.get("url", "")))
            except ValueError:
                continue
        refinement = " official report data" if len(domains) < 2 else " primary sources statistics"
        terms.append(topic + refinement)
        batches.append(lookup(terms[-1]))
    if all(batch is None for batch in batches):
        raise OfficeError("SEARCH_UNAVAILABLE", "Search provider unavailable. Retry later.")
    candidates = {}
    for i in range(5):
        for batch in batches:
            if not batch or i >= len(batch):
                continue
            hit = batch[i]
            try:
                url = urldefrag(hit["url"]).url
                host = address(url)
            except (KeyError, ValueError, TypeError):
                continue
            if not domain or host == domain or host.endswith("."+domain):
                candidates.setdefault(url, hit)

    def inspect(url):
        hit = candidates[url]
        try:
            info, body, _ = read(url)
            host = address(info["url"])
            if domain and host != domain and not host.endswith("."+domain):
                return
            if not info["title"]:
                info["title"] = clean(hit.get("title", ""))[:150]
        except OfficeError as exc:
            if exc.code == "BLOCKED_URL":
                return
            body = clean(hit.get("snippet", ""))
            info = dict(url=url, title=clean(hit.get("title", ""))[:150], published="", language="",
                        kind="snippet", retrieved=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        day = info["published"]
        if (not body or (after and day < after) or (before and (not day or day > before))
                or (language and language.lower() != info["language"])
                or (file_type == "html" and info["kind"] != "page")
                or (file_type == "pdf" and info["kind"] != "pdf"
                    and not (info["kind"] == "snippet" and urlsplit(url).path.lower().endswith(".pdf")))):
            return
        return evidence(info, body, topic)
    with ThreadPoolExecutor(max_workers=3) as pool:
        hits = [x for x in pool.map(inspect, list(candidates)[:6]) if x]
    hits.sort(key=lambda s: s["published"] if news else s["kind"] != "snippet", reverse=True)
    seen, sources = set(), []
    for item in hits:
        key = item["quote"].casefold() if news else item["url"]
        if key not in seen:
            seen.add(key)
            sources.append(item)
    if not sources:
        raise OfficeError("NO_EVIDENCE", "No matching evidence. Check the filters or try a different source.")
    sources = sources[:max_results]
    summary = "Matching sources"
    if follow:
        pages_read = sum(s["kind"] != "snippet" for s in sources)
        sites = len({address(s["url"]) for s in sources})
        summary = f"Research findings across {len(sources)} results. Page text available for {pages_read}."
        if sites == 1:
            summary += " All results are from one domain. Seek independent confirmation."
        if pages_read != len(sources):
            summary += " Check the original pages for results marked snippet."
    return {"queries": terms, "sources": sources, "summary": summary}


@tool
def web_research(store, query: Query, max_results: MaxResults = 5):
    """Research a public topic using two complementary searches. Return deduplicated, attributed extracts."""
    return search(query, follow=True, max_results=max_results)


@tool
def web_search_advanced(store, query: Query, domain: str = "", after: str = "", before: str = "",
                        country: str = "", language: str = "", file_type: str = "",
                        source_type: Literal["any", "official"] = "any", max_results: MaxResults = 5):
    """Search a domain with optional ISO dates, two-letter country preference and language, or pdf/html type."""
    return search(query, domain=domain, after=after, before=before, country=country, language=language,
                  file_type=file_type.lower(), source_type=source_type, max_results=max_results)


@tool
def web_search_news(store, query: Query, days: Annotated[int, Field(ge=1, le=365)] = 30, max_results: MaxResults = 5):
    """Find dated news on a topic within the last N days. Return unique excerpts, newest first."""
    today = datetime.now(timezone.utc).date()
    return search(query, after=(today-timedelta(days=days-1)).isoformat(), before=today.isoformat(), news=True,
                  max_results=max_results)


@tool
def web_search_documents(store, query: Query, domain: str = "", max_results: MaxResults = 5):
    """Find public PDF documents, including reports, papers, manuals or regulations."""
    return search(query, domain=domain, file_type="pdf", max_results=max_results)


@tool(writes=True)
def web_extract_table(store, url: Url, table_number: int = 1, filename: str = "Web table.xlsx"):
    """Save a rectangular HTML table as Excel. Table numbers start at 1. Imported text stays literal."""
    info, text, tables = read(url)
    require(1 <= table_number <= len(tables), f"Found {len(tables)} HTML tables.")
    rows = tables[table_number-1]
    require(rows and len(rows) <= 500 and 1 <= len(rows[0]) <= 50 and all(len(r) == len(rows[0]) for r in rows),
            "Use a rectangular table up to 500 rows and 50 columns.")
    return {**create(store, rows, filename), "sources": [evidence(info, text)], "row_count": len(rows)}


def extract(text, tables, fields):
    pairs = {}
    for line in text.splitlines():
        pieces = re.split(r"\s*[:=]\s*", line, maxsplit=1)
        if len(pieces) == 2:
            pairs.setdefault(pieces[0].casefold(), pieces[1][:150])
    for grid in tables:
        for row in grid:
            if len(row) == 2:
                pairs.setdefault(row[0].rstrip(":").casefold(), row[1][:150])
    return {f: pairs.get(f.casefold()) for f in fields}


@tool
def web_extract_data(store, urls: Urls, fields: Fields):
    """Read named fields from labelled lines or two-column tables on public pages. Missing values are null."""
    sources, records = [], []
    for info, text, tables in pages(urls):
        sources.append(evidence(info, text, " ".join(fields)))
        records.append(extract(text, tables, fields))
    return {"records": records, "sources": sources, "summary": "Extracted fields"}


@tool
def web_compare_sources(store, urls: Urls, field: Query):
    """Compare one labelled fact across two or more sources. Flag different values for review."""
    require(len(urls) >= 2, "Give at least two URLs to compare.")
    sources, values = [], []
    for info, text, tables in pages(urls):
        sources.append(evidence(info, text, field))
        values.append(extract(text, tables, [field])[field])
    distinct = {v.casefold() for v in values if v}
    status = "Different values" if len(distinct) > 1 else "Incomplete evidence" if not all(values) else "Same value"
    return {"values": values, "sources": sources, "summary": status + " for " + field}


@tool
def web_verify_claims(store, urls: Urls, claims: Annotated[list[Query], Field(min_length=1, max_length=5)]):
    """Check for literal statements in public sources. A match establishes a quotation, not factual truth."""
    docs = pages(urls)
    checks = []
    for claim in claims:
        needle = clean(claim).rstrip(".!?").casefold()
        require(len(needle) >= 2, "Supply a statement to check.")
        matches, differences = [], []
        pattern = re.sub(r"\d+(?:[.,]\d+)*", "#", needle)
        for n, (_, text, _) in enumerate(docs, 1):
            for sentence in re.split(r"\n+|(?<=[.!?])\s+", text):
                normalized = clean(sentence).rstrip(".!?").casefold()
                if normalized == needle:
                    if n not in matches:
                        matches.append(n)
                elif (pattern != needle and re.sub(r"\d+(?:[.,]\d+)*", "#", normalized) == pattern
                      and len(differences) < 3):
                    differences.append({"source": n, "quote": sentence[:160]})
        checks.append({"claim": claim, "quoted_by": matches, "different_numbers": differences})
    return {"checks": checks, "sources": [evidence(i, t, " ".join(claims)) for i, t, _ in docs],
            "summary": "Exact statement check. A quotation alone cannot establish truth."}


@tool(writes=True)
def web_save_sources(store, urls: Urls, filename: str = "Sources.xlsx"):
    """Archive titles, source links, publication dates, UTC retrieval times and excerpts in Excel."""
    # Reuse the exact passage and timestamp shown in this chat, including on plan resume.
    cached = getattr(store, "evidence", {})
    missing = [u for u in urls if u not in cached]
    sources = dict(cached)
    for url, (info, text, _) in zip(missing, pages(missing)):
        sources[url] = evidence(info, text)
    rows = [["Title", "URL", "Published", "Retrieved UTC", "Evidence type", "Excerpt"]]
    for url in urls:
        s = sources[url]
        rows.append([s[k] for k in ("title", "url", "published", "retrieved", "kind", "quote")])
    return {**create(store, rows, filename), "count": len(urls), "sources": [sources[u] for u in urls]}


@tool(writes=True)
def web_monitor_changes(store, url: Url):
    """Save a text snapshot and compare with the last retained snapshot of this URL for this account."""
    info, text, _ = read(url)
    filename = "Snapshot-" + hashlib.sha256(url.encode()).hexdigest()[:16] + ".txt"
    previous = next((m for m in reversed(store.files.list(store.user))
                     if m["name"] == filename and m["kind"] == "made"), None)
    changes = []
    status = "Baseline saved"
    if previous:
        try:
            old = json.loads(store.read(previous["id"], {"txt"}))
            require(old["url"] == url and isinstance(old["text"], str), "Invalid previous snapshot.")
        except (ValueError, TypeError, KeyError) as exc:
            raise OfficeError("BAD_SNAPSHOT", "Cannot compare the previous snapshot.") from exc
        status = "No changes" if old["text"] == text else "Page changed"
        if old["text"] != text:
            require(len(old["text"]) <= 200000 and max(old["text"].count("\n"), text.count("\n")) < 5000,
                    "Choose pages with fewer than 5,000 lines.")
            diff = difflib.unified_diff(old["text"].splitlines(), text.splitlines(), n=0, lineterm="")
            from itertools import islice
            changes = [s[:220] for s in islice(diff, 2, 18)]
    raw = json.dumps(dict(url=url, retrieved=info["retrieved"], text=text), ensure_ascii=False).encode()
    return {**store.save(filename, "txt", raw), "summary": status, "changes": changes,
            "sources": [evidence(info, text)]}
