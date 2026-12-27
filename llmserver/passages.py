"""Splits a document into the passages the knowledge base searches.

A passage says by itself what it is about: it keeps the file's name and the headings above it, and the
rows of a table keep the column names. Tables stay where they are in the text and are cut between rows."""
import re
from collections import Counter
from itertools import groupby

from .accents import composed
from .extract import FileError, MAX_ROWS, PICTURE_EXTS, extract_text, open_word, pdf_pages, sheet_rows
from .raw_files import TEXT_EXTS, decode_text

LAYOUT = 1       # raise it when passages change: documents split by an older version are indexed again at start
SIZE = 900       # characters in a passage
OVERLAP = 150    # repeated from the passage before
JOIN = 400       # short sections next to each other share a passage up to this size
HEADING = 120    # characters of one heading that are kept
RULED_SECONDS = 20   # for finding tables in a PDF; the worker has 60 for the whole file
CODE_EXTS = TEXT_EXTS - {"txt", "md", "markdown", "rst", "csv", "tsv", "html", "htm", "log"}


# ---------------------------------------------------------------- headings
_LABEL = re.compile(r"(?:(?P<part>phần|part)|(?P<annex>phụ lục|appendix|annex)|(?P<chapter>chương|chapter)|(?P<section>mục|section)"
                    r"|(?P<article>điều|article))\s+(?:\d{1,3}|[IVXLC]{1,6}|[A-Z])(?:\s*[.:)–—-]\s*|\s+|$)(?P<title>.*)", re.I)
_LEVELS = {"part": 2, "annex": 2, "chapter": 3, "section": 4, "article": 5}
_NUMBER = re.compile(r"(\d{1,2}(?:\.\d{1,2}){0,3})[.)]?\s+([^\W\d_].*)")
_MOTTO = re.compile(r"cộng hòa xã hội|độc lập\s*[-–]\s*tự do", re.I)   # stands above every official letter
CAPITALS, BOLD = 1, 9


def label(line, after=""):
    """(level, text) if this line is a heading by its words: "Điều 5. Nghỉ phép", "2.1 Payment", "PRICE LIST"."""
    if len(line) > HEADING or _MOTTO.search(line):
        return None
    if m := _LABEL.match(line):
        title = m["title"].rstrip(". ")
        if title[:1].islower() or ". " in title or title.endswith((",", ";")):
            return None   # the start of a sentence: "Section 3 describes ..."
        return next(level for name, level in _LEVELS.items() if m[name]), line
    if line[-1] in ".,;:":
        return None
    if m := _NUMBER.match(line):
        short = len(m[2]) <= 80 and m[2][0].isupper()
        listed = _NUMBER.match(after)   # the next line has a number too: steps of a list
        return (5 + m[1].count(".") + 1, line) if short and not listed else None
    letters = sum(c.isalpha() for c in line)
    if line.isupper() and letters >= 6 and " " in line and letters * 2 > len(line):
        return CAPITALS, line
    return None


def _lines(text, look=None):
    """Headings and paragraphs of plain text. A PDF has no empty lines between them, but look(line) gives the
    rank of a line that is printed larger or bolder than the text around it: 0 for the largest."""
    lines = [line.strip() for line in text.split("\n")]
    held, numbered, i = [], False, 0

    def heading(k):
        after = next((x for x in lines[k + 1:k + 4] if x), "")
        found = label(lines[k], after) if lines[k] else None
        rank = look(lines[k]) if look and lines[k] else None
        if rank is None:
            return found and (found[0] + 100, found[1])   # below all that stand out
        return rank * 10 + (found[0] if found else BOLD), lines[k]

    while i < len(lines):
        found, i = heading(i), i + 1
        if not found or found[0] == CAPITALS + 100 and numbered:   # below "Điều 5", capitals are only loud text
            held.append(lines[i - 1])
            continue
        level, title = found
        numbered |= level % 100 != CAPITALS
        following = heading(i) if i < len(lines) and lines[i] else None
        bare = _LABEL.match(title)
        if i < len(lines) and lines[i] and len(title) + len(lines[i]) < HEADING and not _LABEL.match(lines[i]) and (
                following and following[0] == level or bare and not bare["title"] and lines[i][0].isupper() and lines[i][-1] not in ".,;:"):
            title, i = f"{title.rstrip('.: ')}{'. ' if bare else ' '}{lines[i]}", i + 1   # it goes on on the next line
        if any(held):
            yield "text", "\n".join(held)
        held = []
        yield "heading", (level, title)
    if any(held):
        yield "text", "\n".join(held)


# ---------------------------------------------------------------- what a file is made of
def _word(data):
    from docx.table import Table
    d = open_word(data)
    letterhead = dict.fromkeys(p.text.strip() for s in d.sections for p in s.header.paragraphs if p.text.strip())
    if letterhead:
        yield "text", "\n".join(letterhead)

    def outline(p):
        """The heading level a paragraph has by its style, or None."""
        style = p.style
        while style is not None:
            if m := re.fullmatch(r"(?:heading (\d)|(title))", style.name or "", re.I):
                return int(m[1] or 0)
            style = style.base_style
        return None

    items = list(d.iter_inner_content())
    styled = any(outline(p) for p in items if not isinstance(p, Table) and p.text.strip())
    held = []
    for i, p in enumerate(items):
        if isinstance(p, Table):
            rows = []
            for row in p.rows:
                cells, seen = [], None
                for c in row.cells:   # a merged cell comes once per column
                    cells.append("" if c._tc is seen else " ".join(c.text.split()))
                    seen = c._tc
                rows.append(cells)
            if held:
                yield "text", "\n\n".join(held)
                held = []
            yield "table", rows
            continue
        text = p.text.strip()
        if not text:
            continue
        level = outline(p)
        found = (level, text) if level is not None else None
        if found is None and not styled:
            after = items[i + 1].text.strip() if i + 1 < len(items) and not isinstance(items[i + 1], Table) else ""
            found = "\n" not in text and label(text, after)
            runs = [r for r in p.runs if r.text.strip()]
            if not found and runs and all(r.bold for r in runs) and len(text) <= HEADING and text[-1] not in ".,;" \
                    and not _MOTTO.search(text):
                found = BOLD, text.rstrip(":")
        if not found:
            held.append(text)
            continue
        if held:
            yield "text", "\n\n".join(held)
            held = []
        yield "heading", found
    if held:
        yield "text", "\n\n".join(held)


def _ruled(data, pages):
    """{page index: its parts} for the PDF pages with tables drawn in lines. Reading those is slower, so it stops
    after RULED_SECONDS; the pages left are read as plain text."""
    import io
    import time
    import pdfplumber
    end, out, last = time.monotonic() + RULED_SECONDS, {}, None   # last: the table that ends the page before
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for i, page in enumerate(pdf.pages):
            before, last = last, None
            if i >= len(pages) or time.monotonic() > end:
                break
            if not pages[i] or len(page.lines) + len(page.rects) < 6:
                page.close()
                continue
            parts, top = [], 0
            for t in sorted(page.find_tables(), key=lambda t: t.bbox[1]):
                rows = [[" ".join((c or "").split()) for c in row] for row in t.extract()]
                if t.bbox[1] < top or len(rows) < 2 or max(sum(map(bool, r)) for r in rows) < 2:
                    continue
                parts += [("lines", page.crop((0, top, page.width, t.bbox[1]), strict=False).extract_text()), ("table", rows)]
                top = t.bbox[3]
            if parts:
                parts.append(("lines", page.crop((0, top, page.width, page.height), strict=False).extract_text() if top < page.height else ""))
                first, tail = parts[1][1], parts[-1][1]
                if before and len(before) == len(first[0]) and first[0] != before and len(parts[0][1]) < 200:
                    first.insert(0, before)   # the table goes on from the page before, which has the column names
                    before = first[0]
                last = parts[-2][1][0] if len(tail) < 200 else None
                out[i] = parts
            page.close()
    return out


def _standing_out(pieces):
    """{(page, line without spaces): rank} for the lines printed larger or bolder than most of the text."""
    lines, sizes = [], Counter()
    for page, printed in groupby(pieces, key=lambda piece: piece[0]):
        text, looks = "", Counter()
        for _, piece, size, bold in (*printed, (page, "\n", 0, False)):
            for k, part in enumerate(piece.split("\n")):
                if k:
                    if text.strip():
                        lines.append((page, text.strip(), looks))
                        sizes.update(looks)
                    text, looks = "", Counter()
                text += part
                looks[round(size, 1), bold] += len(part.strip())
    if not sizes:
        return {}
    (usual, heavy), _ = sizes.most_common(1)[0]
    found = {}
    for page, text, looks in lines:
        (size, bold), n = looks.most_common(1)[0]
        if (size > usual * 1.07 or bold and not heavy and size > usual * .93) and n * 10 >= 9 * sum(looks.values()) \
                and len(text) <= HEADING and text[-1] not in ".,;" and sum(map(str.isalpha, text)) > 2 and not _MOTTO.search(text):
            found[page, "".join(text.split())] = -size, not bold
    if len(found) * 3 > len(lines):   # most of it stands out: a poster or a form
        return {}
    ranks = {look: min(i, 9) for i, look in enumerate(sorted(set(found.values())))}
    return {key: ranks[look] for key, look in found.items()}


def _pdf(data, read):
    pieces, scans = [], []
    pages = pdf_pages(data, lambda *piece: pieces.append(piece), scans)
    pages = [read.get(number, text) for number, text in enumerate(pages, 1)]
    ranks = _standing_out(pieces)
    try:
        ruled = _ruled(data, pages)
    except Exception:   # a page it can't handle: all pages as plain text
        ruled = {}

    def edges(text):
        """The two lines at the top and at the bottom of a page: {place: line}. The numbers in "Page 3 of 9" don't count."""
        lines = [line.strip() for line in text.split("\n") if line.strip()]
        lines = [re.sub(r"\d+", "#", x) if len(re.findall(r"\d+", x)) < 3 else x for x in lines]
        return {**dict(zip((0, 1), lines)), **dict(zip((-1, -2), lines[:1:-1]))}

    # Such lines on most pages (a letterhead, a page number) are kept once and are no headings.
    often = Counter(place for text in pages for place in edges(text).items())
    repeated = {line for (_, line), n in often.items() if n >= 3 and n * 2 > len(pages)}
    for number, text in enumerate(pages, 1):
        if number - 1 in scans and number not in read:
            yield "scan", number
        if not text:
            continue
        yield "page", number
        spare = {place: line for place, line in edges(text).items() if line in repeated}
        for kind, value in ruled.get(number - 1) or [("lines", text)]:
            if kind == "table":
                yield kind, value
                continue
            lines, kept = value.split("\n"), []
            for i, line in enumerate(lines):
                mask = next((m for m in (re.sub(r"\d+", "#", line.strip()), line.strip()) if m in spare.values()), None)
                if mask and (i < 4 or i >= len(lines) - 4):
                    kept.append(line.strip())
                    lines[i] = ""
            if kept and number == 1:
                yield "text", "\n".join(kept)
            if number in read:
                yield from _markdown("\n".join(lines))
            else:
                yield from _lines("\n".join(lines), lambda line: ranks.get((number - 1, "".join(line.split()))))


def _slides(data):
    from office_tools._mcp_ppt import presentation, slide_data
    for number, slide in enumerate(presentation(data).slides, 1):
        info, title = slide_data(slide), slide.shapes.title
        name = " ".join(title.text.split()) if title is not None and title.has_text_frame else ""
        yield "page", number
        if name:
            yield "heading", (0, name)
        text = "\n".join(x for x in (info["text"], info["notes"]) if x.strip())
        if text.strip() and text.strip() != name:
            yield "text", text


def _markdown(text):
    held, rows, code = [], [], False
    for line in [*text.split("\n"), None]:
        cells = line is not None and not code and re.fullmatch(r"\s*\|(.+)\|\s*", line)
        if rows and not cells:
            yield "table", rows
            rows = []
        mark = line is not None and not code and re.match(r"(#{1,6})\s+(.+?)\s*#*$", line)
        if (cells or mark or line is None) and any(held):
            yield "text", "\n".join(held)
            held = []
        if line is None:
            return
        code ^= line.lstrip().startswith("```")
        if mark:
            yield "heading", (len(mark[1]), mark[2])
        elif cells:
            row = [c.strip() for c in cells[1].split("|")]
            if not all(re.fullmatch(r":?-+:?", c) for c in row):   # the line under the column names
                rows.append(row)
        else:
            held.append(line)


_BLOCKS = {"p", "div", "section", "article", "main", "ul", "ol", "dl", "table", "pre", "blockquote"}


def _html(data):
    from bs4 import BeautifulSoup, Comment
    soup, held, out = BeautifulSoup(data, "html.parser"), [], []
    for tag in soup(["script", "style", "noscript", "svg", "template", "nav", "form"]):
        tag.decompose()

    def flush():
        text = re.sub(r"\n\s*\n+", "\n\n", re.sub(r"[^\S\n]+", " ", "".join(held))).strip()
        held.clear()
        if text:
            out.append(("text", text))

    def walk(node):
        for child in node.children:
            name = getattr(child, "name", None)
            if name is None:
                if not isinstance(child, Comment):
                    held.append(re.sub(r"\s+", " ", str(child)))
            elif re.fullmatch(r"h[1-6]|title", name):
                flush()
                if title := " ".join(child.get_text(" ").split()):
                    out.append(("heading", (int(name[1]) if name != "title" else 0, title)))
            elif name == "table" and not child.find("table"):
                flush()
                out.append(("table", [[" ".join(c.get_text(" ").split()) for c in row(["td", "th"])] for row in child("tr")]))
            else:
                gap = "\n\n" if name in _BLOCKS else "\n" if name in ("br", "li", "tr", "dt", "dd") else ""
                held.append(gap)
                walk(child)
                held.append(gap)
    walk(soup)
    flush()
    return out


def _csv(text):
    import csv
    import io
    from office_tools._numbers import separator
    return "table", list(csv.reader(io.StringIO(text, newline=None), delimiter=separator(text)))


def _workbook(data):
    for title, rows, cut in sheet_rows(data):
        if cut:
            yield "note", f"Only the first {MAX_ROWS:,} rows of the sheet “{title}” can be found. Totals use all of them."
        if any(rows):
            yield "heading", (0, title)
            yield "table", rows


def blocks(filename, data, read=None):
    """The parts of a file in reading order: ("page", number), ("heading", (level, text)), ("text", text), ("table", rows)
    ("scan", number) for a page that is a picture, and ("note", text) for something that is left out. `read`: {page: its text in Markdown} for those already read."""
    read = read or {}
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    readers = {"docx": _word, "pdf": lambda data: _pdf(data, read), "xlsx": _workbook, "xlsm": _workbook, "pptx": _slides}
    if ext in PICTURE_EXTS:
        return list(_markdown(read[1])) if 1 in read else [("scan", 1)]
    if ext in readers:
        return list(readers[ext](data))
    if ext in ("html", "htm"):
        try:
            return _html(data)
        except RecursionError:   # thousands of tags inside each other
            from .websearch import html_to_text
            return [("text", html_to_text(decode_text(data)))]
    text = extract_text(filename, data) if ext not in TEXT_EXTS else decode_text(data)
    if ext in ("csv", "tsv"):
        try:
            return [_csv(text)]
        except Exception:   # not a table after all, e.g. a quote that never ends
            return [("text", text)]
    if ext in ("md", "markdown"):
        return list(_markdown(text))
    return [("text", text)] if ext in CODE_EXTS or ext == "log" else list(_lines(text))


# ---------------------------------------------------------------- passages
def pack(text, size=SIZE, overlap=OVERLAP):
    """Paragraphs put together into pieces of at most `size` characters. A long one is cut after a line or a
    sentence, or else between words. The end of a piece is repeated at the start of the next."""
    out, cur = [], ""
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        while len(para) > size:
            limit = min(size, len(para) - overlap)  # never leave a few words behind on their own
            cut = max(para.rfind(end, limit // 2, limit) for end in ("\n", ". ", "! ", "? ", "; "))
            if cut < 0:
                cut = para.rfind(" ", limit // 2, limit)
            cut = cut + 1 if cut > 0 else limit
            piece, para = para[:cut].strip(), para[cut:].strip()
            if cur:
                out.append(cur)
                cur = ""
            out.append(piece)
        if not para:
            continue
        if cur and len(cur) + len(para) + 2 > size:
            out.append(cur)
            tail = cur[-overlap:]
            cur = tail[tail.find(" ") + 1:] + "\n\n" + para if " " in tail else para
        else:
            cur = f"{cur}\n\n{para}" if cur else para
    return out + [cur] if cur else out


def _is_number(cell):
    from office_tools._numbers import plain
    return bool(re.match(r"\d{4}-\d\d-\d\d|\d{1,2}/\d{1,2}/\d{2,4}", cell)) or plain(cell.rstrip("% ")) is not None


def _tables(rows):
    """[(titles, column names or None, rows)]. A row with a single cell is a title: of the table when it stands
    above the column names, of the rows below it when it stands between them."""
    rows = [[" ".join(str(c).split()) for c in row] for row in rows]
    width = max((sum(map(bool, r)) for r in rows), default=0)
    out, head, body, above, group = [], None, [], [], None

    def names(i):
        """Whether row i holds column names: words only, with rows below it."""
        return len([c for c in rows[i] if c]) > 1 and not any(_is_number(c) for c in rows[i] if c) and any(map(any, rows[i + 1:i + 2]))

    i = 0
    while i < len(rows):
        row = rows[i]
        while row and not row[-1]:
            row = row[:-1]
        filled = [c for c in row if c]
        i += 1
        if not filled:
            continue
        gap = i > 1 and not any(rows[i - 2])
        if width > 1 and len(filled) == 1:
            if body:
                out.append((above + [group] * bool(group), head, body))
                body = []
            if head is None or gap and i < len(rows) and any(rows[i]) and names(i):   # a new table starts
                above, head, group = (above if head is None else []) + [filled[0]], None, None
            else:
                group = filled[0]
            continue
        if (head is None and not body or gap and body and any(_is_number(c) for r in body[:5] for c in r)) and names(i - 1):
            if body:
                out.append((above + [group] * bool(group), head, body))
                body, group, above = [], None, []
            head = row
            # Two rows of names: "Quarter 1" over "Plan" and "Actual".
            if i < len(rows) and "" in row[1:] and names(i) and not any(_is_number(c) for c in rows[i]):
                over, top = [], ""
                for k in range(max(len(row), len(rows[i]))):
                    top = (row[k] if k < len(row) else "") or top
                    low = rows[i][k] if k < len(rows[i]) else ""
                    over.append(" ".join(x for x in ((row[k] if k < len(row) else "") if not low else top, low) if x))
                head, i = over, i + 1
            continue
        body.append(row)
    if body or not out and (above or head):
        out.append((above + [group] * bool(group), head, body))
    return out


def _table(head, rows, size=SIZE):
    """The rows of a table as passages, each with the column names. A table too wide for that gets one line per
    cell, "name: value", and every passage of a row starts with the row's first cell."""
    top = " | ".join(head) if head else ""
    lines = [" | ".join(r) for r in rows]
    if not lines:
        return [top] if top else []
    out, cur = [], ""
    if len(top) + 1 + max(map(len, lines)) <= size:
        for line in lines:
            if cur and len(cur) + 1 + len(line) > size:
                out.append(cur)
                cur = ""
            cur = f"{cur}\n{line}" if cur else (f"{top}\n{line}" if top else line)
        return out + [cur]
    for row in rows:
        cells = [f"{head[k]}: {c}" if head and k < len(head) and head[k] else c for k, c in enumerate(row) if c]
        first, cur = cells[0][:200], cells[0]
        for cell in cells[1:]:
            for piece in pack(cell, size - len(first) - 1, 0):
                if len(cur) + 1 + len(piece) > size:
                    out.append(cur)
                    cur = first
                cur += "\n" + piece
        out += pack(cur, size, 0) if len(cur) > size else [cur]
    return out


def _path(titles, stem):
    """The headings above a passage in one line, without repeats and the file's own name."""
    kept = []
    for t in titles:
        t = " ".join(t.split())
        t = t if len(t) <= HEADING else t[:HEADING].rsplit(" ", 1)[0] + "…"
        if t and t.casefold() != stem.casefold() and t not in kept:
            kept.append(t)
    while len(kept) > 1 and sum(map(len, kept)) > 2 * HEADING:
        kept.pop(0)
    return " > ".join(kept)


def split(filename, parts, size=SIZE, overlap=OVERLAP):
    """[(page, headings, text)] for the parts that `blocks` found."""
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    sections, path, page = [], [], None   # a section: page, headings above it, its texts and tables
    for kind, value in parts:
        if kind == "page":
            page = value
        elif kind == "heading":
            level, title = value
            path = [p for p in path if p[0] < level] + [(level, title)]
            sections.append((page, [t for _, t in path], []))
        else:
            if not sections or sections[-1][0] != page or [t for _, t in path] != sections[-1][1]:
                sections.append((page, [t for _, t in path], []))
            sections[-1][2].append((kind, value))
    out, held = [], []   # held: short sections that may share a passage

    def release():
        if not held:
            return
        common = held[0][1]
        for _, titles, _ in held[1:]:
            n = next((k for k, (a, b) in enumerate(zip(common, titles)) if a != b), min(len(common), len(titles)))
            common = common[:n]
        if len(held) == 1 and not held[0][2]:
            common = common[:-1]
        lines = [x for _, titles, text in held for x in (*titles[len(common):], text) if x]
        if lines:
            out.append((held[0][0], _path(common, stem), "\n".join(lines)))
        held.clear()

    for k, (page, titles, content) in enumerate(sections):
        text = "\n\n".join(v.strip("\n") for kind, v in content if kind == "text").strip()
        plain = all(kind == "text" for kind, _ in content)
        if not content:   # a heading with sections below it is in their headings already
            below = sections[k + 1][1] if k + 1 < len(sections) else []
            if len(below) > len(titles) and below[:len(titles)] == titles:
                continue
        if plain and len(text) + len(titles[-1] if titles else "") <= JOIN:
            total = sum(len(t) + len(text) + 2 for _, ts, text in held for t in ts[-1:] or [""])
            if held and (held[0][0] != page or total + len(text) + len(titles[-1] if titles else "") > JOIN):
                release()
            held.append((page, titles, text))
            continue
        release()
        for kind, value in content:
            if kind == "text":
                out += [(page, _path(titles, stem), t) for t in pack(value, size, overlap)]
                continue
            if max((len([c for c in r if c]) for r in value), default=0) <= 1 or len(value) == 1:   # a frame around text
                text = "\n".join(" | ".join(c for c in r if c) for r in value if any(r))
                out += [(page, _path(titles, stem), t) for t in pack(text, size, overlap)]
                continue
            for names, head, rows in _tables(value):
                out += [(page, _path([*titles, *names], stem), t) for t in _table(head, rows, size)]
    release()
    # Skip bare page numbers and lines of dashes, unless the document has nothing else ("PIN: 4821" is kept).
    return [p for p in out if len(p[2]) >= 20 or re.search(r"[^\W\d_]", p[2])] or out


def passages(filename, data, read=None):
    return index(filename, data, read)[0]


def index(filename, data, read=None):
    """(its passages, the numbers of the scanned pages that are not in `read`, what else is left out)"""
    try:
        parts = blocks(filename, data, read)
        found = split(filename, [p for p in parts if p[0] not in ("scan", "note")])
        return ([(page, composed(headings), composed(text)) for page, headings, text in found], [number for kind, number in parts if kind == "scan"],
                " ".join(text for kind, text in parts if kind == "note"))
    except FileError:
        raise
    except Exception as exc:
        raise FileError(f"Could not read {filename}: {exc}") from exc
