"""Reads what a website sends, for the server's own web index: a page's title, text, date and links, feeds and sitemaps."""
import html as htmllib
import re
import zlib
from email.utils import parsedate_to_datetime
from datetime import datetime, timedelta, timezone
from typing import NamedTuple, Optional
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit

from . import workers
from .robots import NAME, no_follow
from .websearch import page_text

MAX_URL = 300
MAX_LINKS = 400             # of one page
MAX_TEXT = 100_000          # characters kept of one page
MAX_UNPACKED = 60_000_000   # bytes of a packed sitemap
# Addresses that lead to no page. A PDF does.
_NO_PAGE = re.compile(r"\.(?:jpe?g|png|gif|webp|svg|ico|bmp|tiff?|avif|css|js|mjs|json|xml|rss|atom|gz|zip|7z|rar|tar|tgz|bz2|exe|msi|dmg|"
                      r"apk|iso|deb|rpm|whl|mp3|mp4|m4a|m4v|webm|mov|avi|mkv|wav|ogg|woff2?|ttf|eot|docx?|xlsx?|pptx?|csv|ics|torrent)$", re.I)
# What is added to an address only to count its visitors.
_COUNTERS = re.compile(r"^(?:utm_\w+|fbclid|gclid|dclid|msclkid|yclid|igshid|mc_[ce]id|ref_src|_ga|cmpid|ocid|at_\w+)$", re.I)
# Pages of a site that are for its visitors' accounts, or lists that never end.
_ACCOUNT = re.compile(r"/(?:log-?in|log-?out|sign-?in|sign-?up|register|account|cart|checkout|search|tag/page|calendar|share|print|wp-admin|wp-login\.php|cgi-bin)(?:/|$)", re.I)
# In Wikipedia and other wikis: discussions, users, files, lists of changes. In English and Vietnamese.
_WIKI = re.compile(r"/wiki/(?:[A-Za-z_]*[Tt]alk|User|Wikipedia|WP|File|MediaWiki|Template|Help|Category|Portal|Draft|Module|Special|TimedText|"
                   r"Thảo_luận[^:/]*|Thành_viên|Tập_tin|Bản_mẫu|Trợ_giúp|Thể_loại|Cổng_thông_tin|Mô_đun|Đặc_biệt|Bản_thảo):", re.I)


class Page(NamedTuple):
    title: str = ""
    about: str = ""                     # what it says about itself (<meta name="description">)
    text: str = ""
    published: Optional[float] = None
    canonical: str = ""                 # the address it wants to be known by
    robots: str = ""                    # its <meta name="robots">
    links: tuple = ()                   # ((address, words of the link), ...)
    feeds: tuple = ()
    language: str = ""                  # "vi", as far as the page says it
    adult: bool = False


class Entry(NamedTuple):
    """One line of a feed or a sitemap."""
    url: str
    title: str = ""
    about: str = ""
    published: Optional[float] = None
    changed: Optional[float] = None     # a sitemap says only this, and it can be the day the whole site was built


def clean_url(url: str, base: str = "") -> str:
    """One spelling for an address of a page, or "" if it leads to none."""
    try:
        parts = urlsplit(urljoin(base, url.strip()) if base else url.strip())
        host, port = (parts.hostname or "").rstrip("."), parts.port
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not host or parts.username or not re.fullmatch(r"[\w.-]+", host):
        return ""
    if port and port != (443 if parts.scheme == "https" else 80):
        host += f":{port}"
    path = re.sub(r"/{2,}", "/", parts.path) or "/"
    path = re.sub(r"/(?:index|default)\.(?:html?|php|aspx?)$", "/", path, flags=re.I)
    asked = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _COUNTERS.match(k)]
    out = f"{parts.scheme}://{host}{path}" + ("?" + urlencode(asked) if asked else "")
    steps = [s for s in path.split("/") if s]
    if len(out) > MAX_URL or len(asked) > 2 or _NO_PAGE.search(path) or len(steps) > 12 or any(steps.count(s) > 2 for s in steps):
        return ""   # the last two: calendars and links that go round in circles
    return out


def for_readers(url: str) -> bool:
    """False for pages of an account, a wiki's discussions and the like."""
    path = unquote(urlsplit(url).path)
    return not (_ACCOUNT.search(path) or _WIKI.search(path))


def words_of(url: str) -> str:
    """The words in an address: ".../gia-vang-hom-nay-4823.html" -> "gia vang hom nay"."""
    path = re.sub(r"\.\w{2,5}$", "", unquote(urlsplit(url).path, errors="replace"))
    last = next((s for s in reversed(path.split("/")) if re.search(r"[^\W\d_]{2}", s)), "")
    words = [w for w in re.split(r"[-_+.,\s]+", last) if w and not re.fullmatch(r"(?:\d{5,}|[a-f0-9]{12,}|[a-z]?\d{6,}\w*)", w, re.I)]
    return " ".join(words)[:200]


_ENDINGS = frozenset("www m com co net org gov edu ac go or ne gob gouv mil int info biz".split())


def host_words(host: str) -> str:
    """The name in a host: "www.minhngoc.net.vn" -> "minhngoc", "docs.python.org" -> "docs python"."""
    labels = host.lower().partition(":")[0].split(".")
    names = [x for x in labels[:-1] if x not in _ENDINGS] or labels[:1]
    return " ".join(" ".join(names).split("-"))


# Adult sites aren't added to the wider web: by their names here, or by how their pages label themselves.
_ADULT_HOST = re.compile(r"porn|xxx|x-x-x|xvideo|xnxx|xhamster|hentai|redtube|youjizz|spankbang|chaturbate|stripchat|livejasmin|bongacams|onlyfans|"
                         r"rule34|brazzers|erome|motherless|camgirl|phimsex|vlxx|sextop|sextube|sexviet|sexhd|javhd|javtube|missav|bokep|fuck|pussy|"
                         r"blowjob|nsfw|bdsm|incest|(?:^|[.-])(?:sex|sexy|jav|nudes?|milfs?|erotic|escorts?|boobs)(?:[.-]|\d*\.)|\.(?:tube|xxx|porn|sex|adult)$")
_ADULT_LABEL = re.compile(r"RTA-5042-1996-1400-1577-RTA|<meta[^>]{0,200}name=[\"']rating[\"'][^>]{0,200}content=[\"'](?:adult|mature|restricted)", re.I)

_ADULT_WORDS = re.compile(r"\b(?:porn\w*|xxx|hentai|blowjobs?|milfs?|bokep|phim (?:sex|xxx|cấp 3)|(?:live |free )?sex (?:videos?|tube|movies|clips|cams?)|jav (?:hd|uncensored)|"
                          r"nude girls)\b", re.I)


def adult_host(host: str) -> bool:
    return bool(_ADULT_HOST.search(host.lower().partition(":")[0]))


_SCRIPTS = ((re.compile(r"[\u0400-\u04ff]"), ("ru", "uk", "bg", "sr", "be", "mk", "kk", "mn")), (re.compile(r"[\u3040-\u30ff]"), ("ja",)),
            (re.compile(r"[\uac00-\ud7af]"), ("ko",)), (re.compile(r"[\u4e00-\u9fff]"), ("zh", "ja")), (re.compile(r"[\u0600-\u06ff]"), ("ar", "fa", "ur")),
            (re.compile(r"[\u0900-\u097f]"), ("hi", "mr", "ne")), (re.compile(r"[\u0e00-\u0e7f]"), ("th",)), (re.compile(r"[\u0370-\u03ff]"), ("el",)),
            (re.compile(r"[\u0590-\u05ff]"), ("he",)))


def other_language(page: "Page", languages) -> bool:
    """Whether a page is surely in none of these languages: by what it says, or by its letters."""
    if not languages:
        return False
    if page.language and page.language not in languages:
        return True
    sample = page.text[:3000]
    return any(len(letters.findall(sample)) > len(sample) / 4 and not set(names) & set(languages) for letters, names in _SCRIPTS)


_ZONE = re.compile(r"^([+-])(\d\d):?(\d\d)$")


def when(text) -> Optional[float]:
    """A date as websites write them (ISO, or as in an e-mail), as seconds since 1970. None if there is none, or it's in the future."""
    text = str(text or "").strip()[:40]
    m = re.match(r"(\d{4})-(\d\d)-(\d\d)(?:[T\s]+(\d\d):(\d\d)(?::(\d\d))?(?:\.\d+)?\s*(Z|[+-]\d\d:?\d\d)?)?", text)
    try:
        if m:
            day = datetime(*(int(x or 0) for x in m.groups()[:6]), tzinfo=timezone.utc)
            if zone := _ZONE.match(m[7] or ""):
                day -= (1 if zone[1] == "+" else -1) * timedelta(hours=int(zone[2]), minutes=int(zone[3]))
        else:
            day = parsedate_to_datetime(text)
            day = day if day.tzinfo else day.replace(tzinfo=timezone.utc)
        seconds = day.timestamp()
    except (ValueError, TypeError, IndexError, OverflowError):
        return None
    now = datetime.now(timezone.utc).timestamp()
    return min(seconds, now) if 0 < seconds < now + 2 * 86400 else None


_ATTRIBUTE = re.compile(r"([\w:-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s\"'>]+))")
_LD_DATE = re.compile(r"\"datePublished\"\s*:\s*\"([^\"]{8,40})\"")
_LOOKED_AT = re.compile(r"(?:html|a|title|h1|meta|link|base|time)\b", re.I)
# Words of a link that say nothing about the page behind it.
_EMPTY_WORDS = re.compile(r"(?:read|see|learn|view|show|find out|xem|đọc|tìm hiểu) ?(?:more|all|details|thêm|tiếp|chi tiết|tất cả)?\W*|(?:click )?here|link|more|next|"
                          r"prev(?:ious)?|home(?: ?page)?|trang chủ|tại đây|edit|sửa|share|chia sẻ|reply|comments?|bình luận|\W*|\d+", re.I)


def _attributes(tag):
    return {m[1].lower(): htmllib.unescape(m[2] or m[3] or m[4] or "") for m in _ATTRIBUTE.finditer(tag[:4000])}


def _tidy(text, most):
    return " ".join(htmllib.unescape(re.sub(r"<[^>]{0,2000}>", " ", text)).split())[:most]


def read_page(html: str, url: str) -> Page:
    """One pass over the tags, as html_to_text() does it, so a page of unclosed tags can't hold it up."""
    title = heading = about = robots = canonical = language = ""
    base, published, feeds, links, seen = url, None, [], [], set()
    pos = 0
    while (start := html.find("<", pos)) >= 0:
        if not _LOOKED_AT.match(html, start + 1):
            pos = start + 1
            continue
        end = html.find(">", start)
        if end < 0:
            break
        tag, pos = html[start + 1:end], end + 1
        name = tag.split(None, 1)[0].rstrip("/").lower() if tag.strip() else ""
        if name in ("title", "h1") and not (title if name == "title" else heading):
            close = html.find("</" + name, pos, pos + 3000)
            close = close if close >= 0 else html.find("</" + name.upper(), pos, pos + 3000)
            if close >= 0:
                said = _tidy(html[pos:close], 200)
                title, heading = (said, heading) if name == "title" else (title, said)
        elif name == "meta":
            a = _attributes(tag)
            key, value = (a.get("name") or a.get("property") or a.get("itemprop") or "").lower(), a.get("content", "")
            if key in ("description", "og:description", "twitter:description"):
                about = about or " ".join(value.split())[:500]
            elif key in ("robots", NAME):
                robots += "," + value
            elif key in ("article:published_time", "datepublished", "pubdate", "publishdate", "date", "dc.date", "dc.date.issued"):
                published = published or when(value)
            elif key == "og:title" and not title:
                title = " ".join(value.split())[:200]
        elif name == "link":
            a = _attributes(tag)
            rel = a.get("rel", "").lower().split()
            if "canonical" in rel:
                canonical = canonical or clean_url(a.get("href", ""), base)
            elif "alternate" in rel and a.get("type", "").lower() in ("application/rss+xml", "application/atom+xml") and len(feeds) < 5:
                feeds.append(urljoin(base, a.get("href", "")))
        elif name == "html":
            language = re.split(r"[-_]", _attributes(tag).get("lang", "").strip().lower())[0][:3]
        elif name == "base":
            base = urljoin(url, _attributes(tag).get("href", "")) or url
        elif name == "time" and not published:
            published = when(_attributes(tag).get("datetime"))
        elif name == "a" and len(links) < MAX_LINKS:
            a = _attributes(tag)
            to = clean_url(a.get("href", ""), base) if a.get("href", "")[:1] not in ("", "#") else ""
            if not to or no_follow(a.get("rel", "").replace(" ", ",")) or "sponsored" in a.get("rel", ""):
                continue
            close = html.find("</a", pos, pos + 1500)
            words = _tidy(html[pos:close], 150) if close >= 0 else ""
            words = words or " ".join(a.get("title", "").split())[:150]
            if to not in seen and for_readers(to):
                seen.add(to)
                links.append((to, "" if _EMPTY_WORDS.fullmatch(words) else words))
    if not published and (m := _LD_DATE.search(html)):
        published = when(m[1])
    return Page(title or heading, about, page_text(html)[:MAX_TEXT], published, canonical, robots.strip(","), tuple(links), tuple(feeds),
                language, bool(_ADULT_LABEL.search(html[:20_000]) or _ADULT_WORDS.search(f"{title or heading} {about}")))


def read_pdf(data: bytes) -> Page:
    """A PDF as a page, in a process of its own with little memory and time. Raises extract.FileError."""
    title, text = workers.web_pdf(data)
    return Page(title, "", text[:MAX_TEXT])


def is_pdf(response) -> bool:
    return response.content[:5] == b"%PDF-"


def unpacked(data: bytes) -> bytes:
    """A sitemap may come as .gz. At most MAX_UNPACKED bytes, so a small file can't fill the memory."""
    if data[:2] != b"\x1f\x8b":
        return data
    try:
        return zlib.decompressobj(31).decompress(data, MAX_UNPACKED)
    except zlib.error:
        return b""


def _field(block, *names):
    for name in names:
        m = re.search(rf"<(?:\w+:)?{name}\b[^>]*>(.*?)</(?:\w+:)?{name}\s*>", block, re.S | re.I)
        if m:
            text = m[1].strip()
            if text.startswith("<![CDATA["):
                text = text[9:].partition("]]>")[0]
            return htmllib.unescape(text).strip()
    return ""


_BLOCKS = [(name, re.compile(rf"<(?:\w+:)?{name}(?=[\s>])[^>]*>", re.I), re.compile(rf"</(?:\w+:)?{name}\s*>", re.I))
           for name in ("item", "entry", "url", "sitemap")]


def _blocks(text):
    """The parts of a feed or sitemap, found by their tags alone: XML that is broken in one place loses only that part."""
    for name, start, end in _BLOCKS:
        pos = 0
        while (m := start.search(text, pos)) and (close := end.search(text, m.end())):
            yield name, text[m.end():close.start()]
            pos = close.end()
        if pos:
            return


def read_list(data: bytes, url: str):
    """(entries, sitemaps): a feed's or sitemap's pages, and for a list of sitemaps those with the date of their last change."""
    data = unpacked(data)
    text = data.decode("utf-8", "replace")
    entries, maps = [], []
    if text.lstrip()[:1] != "<":    # a sitemap can be a plain list of addresses
        return [Entry(u) for line in text.splitlines()[:50_000] if (u := clean_url(line))], []
    for name, block in _blocks(text):
        if name == "sitemap":
            maps.append((urljoin(url, _field(block, "loc")), when(_field(block, "lastmod"))))
        elif name == "url":
            if u := clean_url(_field(block, "loc"), url):
                entries.append(Entry(u, _tidy(_field(block, "title"), 200), "", when(_field(block, "publication_date")), when(_field(block, "lastmod"))))
        else:
            link = _field(block, "link")
            if not link:
                links = [_attributes(m[1]) for m in re.finditer(r"<link\b([^>]*)>", block, re.I)]
                link = next((a.get("href", "") for a in links if a.get("rel", "alternate") == "alternate"), "")
            if u := clean_url(link or _field(block, "guid"), url):
                entries.append(Entry(u, _tidy(_field(block, "title"), 200), _tidy(_field(block, "description", "summary"), 500),
                                     when(_field(block, "pubDate", "published", "updated", "date"))))
    return entries, maps
