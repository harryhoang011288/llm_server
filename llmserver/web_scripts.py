"""The text of a page that is only put together by JavaScript. Nothing is run: many such pages carry their text as data for their
own program (JSON for search engines, the state of Next.js, Nuxt, Angular and others), or in <noscript>."""
import html as htmllib
import json
import re

MOST = 60_000               # characters
_SCRIPT = re.compile(r"<script\b([^>]*)>", re.I)
_CLOSE = re.compile(r"</script\s*>", re.I)
_DATA = re.compile(r"json|__NEXT_DATA__|__NUXT|ng-state|state|data-", re.I)     # what the tag of such a script says
_STATE = re.compile(r"__next_f|__NUXT__|__INITIAL|__PRELOADED|__APOLLO|__STATE|__DATA|INITIAL_STATE|initialState|ytInitial|window\.\w*(?:data|state|store)\w*\s*=", re.I)
_STRING = re.compile(r'"((?:[^"\\\\]|\\\\.){24,20000})"')
_LD_TEXT = ("headline", "name", "description", "articleBody", "text", "recipeInstructions", "abstract")
_NOSCRIPT, _NOSCRIPT_ENDS = re.compile(r"<noscript\b[^>]*>", re.I), re.compile(r"</noscript\s*>", re.I)
_NO_WORDS = re.compile(r"[{}\\<>;=|_*]|https?://|^\s*[/.#@]|\b(?:function|return|const|webkit|px)\b")
_ENABLE = re.compile(r"javascript|cookies?\b|trình duyệt|browser", re.I)


def _says(text) -> bool:
    """Whether this is a sentence for people, not a class name, an address or a piece of program."""
    words = text.split()
    return len(words) >= 5 and len(text) / len(words) < 14 and len(_NO_WORDS.findall(text)) <= len(text) / 300 and sum(c.isalpha() or c == " " for c in text) > .75 * len(text)


def _plain(text) -> str:
    text = htmllib.unescape(text)
    if "<" in text:
        text = htmllib.unescape(re.sub(r"<[^<>]{0,2000}>", " ", re.sub(r"<(?:br|/p|/li|/h\d|/div)\b[^<>]*>", "\n", text, flags=re.I)))
    return "\n".join(line for part in text.split("\n") if (line := " ".join(part.split())))


def _values(found, depth=0):
    """The texts of the JSON that websites write for search engines, in their order."""
    if depth > 12:
        return
    if isinstance(found, list):
        for x in found[:200]:
            yield from _values(x, depth + 1)
    elif isinstance(found, dict):
        for key in (*[k for k in _LD_TEXT if k in found], *[k for k in found if k not in _LD_TEXT]):
            value = found[key]
            if isinstance(value, str):
                if key in _LD_TEXT:
                    yield value
            else:
                yield from _values(value, depth + 1)


def text_in_scripts(html: str) -> str:
    """What such a page would say, as far as its data has it. "" if there is nothing."""
    out, seen, size = [], set(), 0

    def add(text):
        nonlocal size
        for line in _plain(text).split("\n"):
            mark = line[:200].casefold()
            if line and mark not in seen and size < MOST:
                seen.add(mark)
                out.append(line)
                size += len(line) + 1
    pos = 0
    while (m := _SCRIPT.search(html, pos)) and size < MOST:
        close = _CLOSE.search(html, m.end())
        if not close:
            break
        body, pos = html[m.end():close.start()], close.end()
        if "ld+json" in m[1].lower():
            try:
                for value in _values(json.loads(body)):
                    if len(value) >= 24:
                        add(value)
            except (ValueError, RecursionError):
                pass
        elif _DATA.search(m[1]) or _STATE.search(body[:3000]):
            if "__next_f" in body[:200]:        # its strings are pieces of a text that has strings of its own
                body = body.replace('\\\\"', "\\0").replace('\\"', '"').replace("\\0", '\\"')
            for found in _STRING.finditer(body):
                try:
                    said = _plain(json.loads(f'"{found[1]}"', strict=False))
                except ValueError:
                    continue
                for line in said.split("\n"):
                    if _says(line):
                        add(line)
    pos = 0
    while (m := _NOSCRIPT.search(html, pos)) and (close := _NOSCRIPT_ENDS.search(html, m.end())):
        text, pos = _plain(html[m.end():close.start()]), close.end()
        if _says(text) and not (len(text) < 400 and _ENABLE.search(text)):
            add(text)
    return "\n".join(out)[:MOST]
