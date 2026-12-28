"""What a website allows programs to read: its robots.txt (RFC 9309), and the same wishes inside a page.

Used by the server's own web index only. Unlike urllib.robotparser it knows * and $ in paths, lets the longest rule win,
and reads Content-Signal: a site that says search=no or ai-input=no isn't read, because the pages go to a search and a model."""
import re
from typing import List, NamedTuple, Optional
from urllib.parse import quote, unquote, urlsplit

NAME = "llm-server-search"      # what a robots.txt can call this server's visits
MAX_BYTES = 500_000             # of a robots.txt; the rest counts as not there, as the standard says


class Rules(NamedTuple):
    paths: tuple = ()               # ((path with * and $, allowed), ...)
    delay: Optional[float] = None   # seconds the site wants between two visits
    sitemaps: tuple = ()
    unwanted: bool = False          # it doesn't want to be in a search that feeds a model

    def allow(self, url: str) -> bool:
        if self.unwanted:
            return False
        parts = urlsplit(url)
        path = _same(parts.path or "/") + ("?" + _same(parts.query) if parts.query else "")
        best, allowed = -1, True
        for rule, yes in self.paths:
            # The longest rule wins, and Allow at the same length.
            if (len(rule) > best or len(rule) == best and yes) and _matches(rule, path):
                best, allowed = len(rule), yes
        return allowed


EVERYTHING = Rules()
NOTHING = Rules(paths=(("", False),))   # as long as its robots.txt can't be read. No robots.txt gives this: an empty rule there says nothing


def _same(path):
    """One spelling for a path, however its letters are escaped."""
    return quote(unquote(path, errors="replace"), safe="/%*$?&=:;,+@!~'()[]")


def _matches(rule, path):
    """rule: a path where * stands for anything and a $ at its end for the end. No regex, so a rule of many * stays fast."""
    end = rule.endswith("$")
    first, *others = (rule[:-1] if end else rule).split("*")
    if not path.startswith(first):
        return False
    if not others:
        return not end or len(path) == len(first)
    at = len(first)
    for part in others[:-1]:
        at = path.find(part, at)
        if at < 0:
            return False
        at += len(part)
    last = others[-1]
    return path.endswith(last) and len(path) - len(last) >= at if end else path.find(last, at) >= 0


def parse(text: str) -> Rules:
    groups, names, open_ = {}, [], False       # name -> [(field, value)]; the names above the current rules
    sitemaps: List[str] = []
    for line in text[:MAX_BYTES].lstrip("\ufeff").splitlines():
        field, colon, value = line.partition("#")[0].partition(":")
        field, value = field.strip().lower(), value.strip()
        if not colon:
            continue
        if field == "sitemap":
            sitemaps.append(value)
        elif field == "user-agent":
            if not open_:
                names = []
            open_ = True
            names.append(value.lower())
            groups.setdefault(value.lower(), [])
        elif field in ("allow", "disallow", "crawl-delay", "content-signal"):
            open_ = False
            for name in names:
                groups[name].append((field, value))
    # The name without what follows it ("name/1.0"), else the rules for everybody.
    mine = next((g for n, g in groups.items() if re.split(r"[/\s]", n)[0] == NAME), groups.get("*", ()))
    paths, delay, unwanted = [], None, False
    for field, value in mine:
        if field == "crawl-delay":
            try:
                delay = max(0.0, float(value))
            except ValueError:
                pass
        elif field == "content-signal":
            said = dict(re.findall(r"([\w-]+)\s*=\s*(\w+)", value.lower()))
            unwanted = unwanted or "no" in (said.get("search"), said.get("ai-input"))
        elif value:     # an empty Disallow allows everything
            paths.append((_same(value), field == "allow"))
    return Rules(tuple(paths), delay, tuple(sitemaps[:50]), unwanted)


# In a page: <meta name="robots" content="noindex">, or the X-Robots-Tag header.
_KEEP_OUT = re.compile(r"(?:^|[\s,:])(?:noindex|none|nosnippet|noai)(?=$|[\s,])", re.I)


def keeps_out(directives: str) -> bool:
    """A page that doesn't want to be found, or not with its text."""
    return bool(_KEEP_OUT.search(directives or ""))


def no_follow(directives: str) -> bool:
    return bool(re.search(r"(?:^|[\s,:])(?:nofollow|none)(?=$|[\s,])", directives or "", re.I))
