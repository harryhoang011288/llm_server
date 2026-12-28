"""The readable text of a web page."""
import html as htmllib
import re

from .web_scripts import text_in_scripts

FULL_PAGE = 200         # characters; a page with less didn't really open ("turn on JavaScript"): used if nothing better is there
ENOUGH = 1500           # characters after the title: its menus, which stand before it, aren't needed
ROW = 5000              # characters of HTML: a longer table row is the layout of a page, not data
_TAG_NAME = re.compile(r"/?[a-z][a-z0-9]*", re.I)
_SKIPPED = {name: re.compile(f"</{name}\\s*>", re.I) for name in
            ("script", "style", "noscript", "svg", "head", "nav", "footer", "form", "select")}
_HEADING = re.compile(r"<h1\b", re.I)
_NEW_LINE = re.compile(r"br|/(?:p|div|li|h\d)", re.I)
_ROLE_MAIN = re.compile(r"\srole\s*=\s*[\"']?main\b", re.I)


def page_text(html: str) -> str:
    """The text of a page from where its content starts, or what its scripts hold if it is put together by JavaScript."""
    text = html_to_text(html, main=True)
    hidden = text_in_scripts(html) if len(text) < FULL_PAGE else ""
    return f"{text}\n{hidden}".strip() if hidden else text


def html_to_text(html: str, main: bool = False) -> str:
    """The readable text of a page, with each row of a table on a line of its own ("1 | Hanoi | 31°"); with main, only from where its
    content starts: at the title (<h1>), or else at the marked main part (menus come before them).
    One pass, never searching the same part twice: a regex such as <form.*?</form> takes minutes on a
    page of unclosed tags, and stops every other request meanwhile."""
    def tidy(parts):
        text = re.sub(r"[ \t\r\f\v]+", " ", htmllib.unescape("".join(parts)))
        return re.sub(r"\n\s*\n+", "\n", re.sub(r"\n ?\| ", "\n", text)).strip()

    out, pos, unclosed, begin, title, row = [], 0, set(), 0, 0, 0
    while (start := html.find("<", pos)) >= 0:
        end = html.find(">", start)
        if end < 0:
            break
        out.append(html[pos:start].replace("\n", " ") if start < row else html[pos:start])
        m = _TAG_NAME.match(html, start + 1, end)
        name = m.group().lower() if m else ""
        pos = end + 1
        if main and not begin and (name in ("main", "article") or _ROLE_MAIN.search(html, start, end)):
            begin, title = len(out), 0  # a heading further up is the site's name
        elif main and not title and name == "h1":
            title = len(out)
        if name in _SKIPPED and name not in unclosed:
            close = _SKIPPED[name].search(html, pos)
            if close and not (name == "form" and (close.start() - pos > len(html) / 3 or _HEADING.search(html, pos, close.start()))):
                pos = close.end()
            else:       # it never ends, or all of the page is in this form, as ASP.NET makes them
                unclosed.add(name)
        if name == "tr" or name == "/tr":
            out.append("\n")
            row = html.find("</tr", pos, pos + ROW) if name == "tr" else 0
        elif start < row:
            out.append(" | " if name in ("td", "th") else " ")
        else:
            out.append("\n" if _NEW_LINE.fullmatch(name) else " ")
    out.append(html[pos:])
    for start, least in ((title, ENOUGH), (begin, FULL_PAGE)):
        if start and len(text := tidy(out[start:])) >= least:
            return text
    return tidy(out)
