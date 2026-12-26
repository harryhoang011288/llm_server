"""make_file: Word, Excel or PowerPoint files from Markdown, for the user to download.

The model writes the content as Markdown (it is good at that); this tool only turns it into the
chosen format and hands the file to the server, which shows the user a download button.

Needs: python-docx and openpyxl (already used by llm_server) and python-pptx (pip install python-pptx).
Needs a server with file downloads for tools (ctx.save_file).

Safety: Excel cells are written as values, never as formulas taken from the text, so a value
copied from a web page or document can't run in Excel. The only formulas are the Total row's
SUMs, which this tool writes itself. No macro formats.
"""
import datetime as _dt
import io
import math
import re

from office_tools import _details, _numbers, _xlsx

MAX_CONTENT = 300_000        # characters of Markdown
MAX_ROWS = 100_000           # Excel rows over all sheets
MAX_SLIDES = 60
MORE = " (cont.)"            # the title of a slide that goes on with the one before
MIME = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}

# ------------------------------------------------------------------ Markdown blocks

_HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.*?)(?:\s+#+)?\s*$")
_ITEM = re.compile(r"^(\s*)(?:[-*+•]|(\d{1,3})[.)])\s+(.*)$")  # a bullet, or a number
_RULE = re.compile(r"^\s*(?:([-*])(\s*\1){2,}|_(\s*_){2})\s*$")  # a longer row of ____ is a place to sign
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def _split_row(line: str):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells, cur, i = [], "", 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            cur += "|"
            i += 2
            continue
        if s[i] == "|":
            cells.append(cur.strip())
            cur = ""
        else:
            cur += s[i]
        i += 1
    cells.append(cur.strip())
    return cells


def parse_markdown(text: str):
    """Blocks: ('heading', level, text) ('para', text) ('bullet', depth, text) ('number', depth, text, number)
    ('table', [rows]) ('code', text) ('rule',). As in Markdown, a list counts on from its first number."""
    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks, para, i = [], [], 0
    indents = []  # of the lists that are open, from the outermost one
    counts = {}   # depth -> last number of the list that is open there

    def flush():
        """The chat page shows single line breaks (addresses, signatures), so files keep them. Only long lines that
        go on in the middle of a sentence are one paragraph."""
        if para:
            wrapped = all(len(p) >= 60 for p in para[:-1]) and any(p[:1].islower() for p in para[1:])
            blocks.append(("para", (" " if wrapped else "\n").join(para)))
            para.clear()

    while i < len(lines):
        line = lines[i]
        item = None if _RULE.match(line) else _ITEM.match(line)
        if line[:1].strip() and not item:
            indents, counts = [], {}  # text that isn't indented ends the lists
        if line.strip().startswith("```"):
            flush()
            code, i = [], i + 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            blocks.append(("code", "\n".join(code)))
            i += 1
            continue
        if not line.strip():
            flush()
            i += 1
            continue
        m = _HEADING.match(line)
        if m:
            flush()
            blocks.append(("heading", len(m.group(1)), m.group(2).strip()))
            i += 1
            continue
        if "|" in line and i + 1 < len(lines) and _TABLE_SEP.match(lines[i + 1]):
            flush()
            rows = [_split_row(line)]
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append(_split_row(lines[i]))
                i += 1
            blocks.append(("table", rows))
            continue
        if _RULE.match(line):
            flush()
            blocks.append(("rule",))
            i += 1
            continue
        if item:
            flush()
            indent, number, text = item.groups()
            width = len(indent.expandtabs(4))
            while indents and width < indents[-1]:
                indents.pop()
            if not indents or width > indents[-1] + 1:  # models indent by 2, 3 or 4 spaces
                indents.append(width)
            depth = min(len(indents) - 1, 4)
            counts = {d: n for d, n in counts.items() if d < depth or d == depth and number}
            if number:
                counts[depth] = counts.get(depth, int(number) - 1) + 1
                blocks.append(("number", depth, text.strip(), counts[depth]))
            else:
                blocks.append(("bullet", depth, text.strip()))
            i += 1
            continue
        para.append(line.strip().removeprefix(">").strip())
        i += 1
    flush()
    return blocks


# A mark has no space on its inner side ("Name: ____ Date: ____" is a form), and one in a word or number isn't one:
# 60*120*75 cm is a size.
_INLINE = re.compile(r"""
    `(?P<code>[^`]+)`
    |\[(?P<label>[^\[\]]+)\]\((?P<url>(?:[^()\s]|\([^()\s]*\))+)\)
    |\*\*\*(?=\S)(?P<both>[^*]+)(?<=\S)\*\*\*
    |\*\*(?=\S)(?P<bold>[^*]+(?:(?:\*[^*]+\*|(?<=\w)\*(?=\w))[^*]*){0,9}?)(?<=\S)\*\*
    |(?<![\w*])\*(?=\S)(?P<italic>[^*]+(?:\*\*[^*]+\*\*[^*]*){0,9}?)(?<=\S)\*(?![\w*])
    |(?<![\w_])__(?=[^\s_])(?P<bold2>[^_]+?)(?<=\S)__(?![\w_])
    |(?<![\w_])_(?=[^\s_])(?P<italic2>[^_]+?)(?<=\S)_(?![\w_])
    """, re.X)
_ESCAPED = re.compile(r"\\([!-/:-@\[\]^_`{|}~])")  # \* and \$, but not \\: \\server\share is a path
_HIDDEN = {0x10F000 + c: chr(c) for c in range(33, 127)}  # what stands for them while the marks are read
_BREAK = re.compile(r"(?<![ \t])[ \t]*<br\s*/?>[ \t]*\n?", re.I)


def inline_runs(text: str):
    """[(text, bold, italic, code)] for **bold**, *italic*, ***both***, `code`, [link](url), <br> and \\* (a plain *)."""
    out = []

    def add(t, bold, italic):
        out.append((_BREAK.sub("\n", t).translate(_HIDDEN), bold, italic, False))

    def read(part, bold, italic):
        pos = 0
        for m in _INLINE.finditer(part):
            add(part[pos:m.start()], bold, italic)
            pos, kind = m.end(), m.lastgroup
            if kind == "code":  # a backslash in it is a backslash
                out.append((re.sub("[\U0010f021-\U0010f07e]", lambda c: "\\" + c[0], m[kind]).translate(_HIDDEN),
                            bold, italic, True))
            elif kind == "url":
                read(m["label"], bold, italic)
                if m["label"] != m["url"]:
                    add(f" ({m['url']})", bold, italic)
            else:
                read(m[kind], bold or not kind.startswith("italic"), italic or not kind.startswith("bold"))
        add(part[pos:], bold, italic)

    read(_ESCAPED.sub(lambda m: chr(0x10F000 + ord(m[1])), text), False, False)
    return [run for run in out if run[0]] or [("", False, False, False)]


def plain(text: str) -> str:
    return "".join(r[0] for r in inline_runs(str(text)))


def literal(text: str) -> str:
    """Markdown that shows exactly this text."""
    if parse_markdown(text) == [("para", text)] and plain(text) == text:
        return text
    return re.sub(r"[!-/:-@\[\]^_`{|}~]", lambda m: "\\" + m[0], text)


def _same(heading: str, title: str) -> bool:
    return plain(heading).strip().casefold() == title.strip().casefold()


# ------------------------------------------------------------------ Word

def write_blocks(d, blocks):
    """Add the blocks of a text to a Word document."""
    from docx.shared import Pt

    def add_run(p, t, bold, italic, code):
        r = p.add_run(t)
        r.bold, r.italic = bold or None, italic or None
        if code:
            r.font.name = "Consolas"

    def add_runs(p, text):
        for run in inline_runs(text):
            add_run(p, *run)

    def add_paragraphs(text):
        """Short lines stay together (an address, a signature). A long line is a paragraph of its own."""
        long = [len(line) >= 60 for line in plain(text).split("\n")]
        p, line = d.add_paragraph(), 0
        for t, *marks in inline_runs(text):
            for k, part in enumerate(t.split("\n")):
                if k:
                    line += 1
                    if long[line - 1] or long[line]:
                        p = d.add_paragraph()
                    else:
                        part = "\n" + part
                if part:
                    add_run(p, part, *marks)

    def style(name, fallback):
        try:
            d.styles[name]
            return name
        except KeyError:
            return fallback

    counted = {}  # style -> (its list in Word, the last number there)

    def count(p, number):
        """Word counts on within one list, so any other number starts a new one."""
        num, last = counted.get(p.style.name, (None, 0))
        if number != last + 1:
            lists = d.part.numbering_part.element
            num = lists.add_num(lists.num_having_numId(p.style.element.pPr.numPr.numId.val).abstractNumId.val)
            num.add_lvlOverride(ilvl=0).add_startOverride(number)
        if num is not None:
            own = p._p.get_or_add_pPr().get_or_add_numPr()
            own.get_or_add_ilvl().val, own.get_or_add_numId().val = 0, num.numId
        counted[p.style.name] = num, number

    for b in blocks:
        kind = b[0]
        if kind == "heading":
            add_runs(d.add_heading("", level=min(b[1], 4)), b[2])
        elif kind == "para":
            add_paragraphs(b[1])
        elif kind in ("bullet", "number"):
            base = "List Bullet" if kind == "bullet" else "List Number"
            name = base if b[1] == 0 else f"{base} {min(b[1] + 1, 3)}"
            p = d.add_paragraph(style=style(name, base))
            add_runs(p, b[2])
            if kind == "number":
                count(p, b[3])
        elif kind == "table":
            rows = b[1]
            ncol = max(len(r) for r in rows)
            t = d.add_table(rows=len(rows), cols=ncol)
            t.style = style("Table Grid", None)
            for ri, row in enumerate(rows):
                for ci in range(ncol):
                    cell = t.cell(ri, ci)
                    cell.text = ""
                    p = cell.paragraphs[0]
                    add_runs(p, row[ci] if ci < len(row) else "")
                    if ri == 0:
                        for r in p.runs:
                            r.bold = True
            d.add_paragraph()
        elif kind == "code":
            for line in b[1].split("\n"):
                p = d.add_paragraph()
                r = p.add_run(line)
                r.font.name, r.font.size = "Consolas", Pt(9.5)
                p.paragraph_format.space_after = Pt(0)
        elif kind == "rule":
            d.add_paragraph("")


def build_docx(title: str, blocks) -> bytes:
    import docx

    d = docx.Document()
    heads = [b for b in blocks if b[:2] == ("heading", 1)]
    # The text can start with its title, maybe in other words.
    if heads and blocks[0] is heads[0] and (len(heads) == 1 or _same(heads[0][2], title)):
        d.add_heading(plain(heads[0][2]), level=0)
        blocks = blocks[1:]
    elif title and not any(_same(b[2], title) for b in heads):
        d.add_heading(title, level=0)
    write_blocks(d, blocks)
    if title:
        d.core_properties.title = title[:200]
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------ Excel

_NUM = re.compile(r"^[-+]?(\d{1,3}(,\d{3})+|\d{1,3}( \d{3})+|\d+)(\.\d+)?$")
# Codes, not amounts: a leading zero, an international phone number, or more digits than Excel keeps (15).
_CODE = re.compile(r"^[-+]?0\d+$|^\+\d{8,}$|^[-+]?\d{16,}")
_MONEY = "[$€£¥₩₹]"
_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?$")


def cell_value(text, thousands=False):
    """(value, number_format) for one cell's text: numbers, percents, money and ISO dates become
    real values; everything else stays text (also text that starts with '='). `thousands`: dots
    mark thousands in this column, as in 1.234,56."""
    s = plain(str(text)).strip()
    if not s:
        return None, None
    t = re.sub(r"[\u00a0\u202f]", " ", s).replace("\u2212", "-")
    neg = t.startswith("(") and t.endswith(")")
    if neg:
        t = t[1:-1].strip()
    money = re.search(_MONEY, t)
    sign = f'"{money[0]}"' if money else '"₫"' if _numbers.dong(t) else ""
    front = re.match(r"[-+]?\s*" + _MONEY, t)   # $40, -$40, $ -40
    t = _numbers.english(t, thousands)
    if t.endswith("%") and _NUM.match(t[:-1].strip()):
        v = float(re.sub("[, ]", "", t[:-1])) / 100
        return (-v if neg else v), ("0.0%" if "." in t else "0%")
    if _NUM.match(t) and not _CODE.match(re.sub("[, ]", "", t)):
        num = re.sub("[, ]", "", t)
        v = float(num) if "." in num else int(num)
        fmt = "#,##0"
        if front or isinstance(v, float):
            fmt += "." + "0" * max(2, len(num.partition(".")[2]))  # $0.125 isn't $0.13
        fmt = sign + fmt if front else f"{fmt} {sign}" if sign else fmt if "," in t else None
        return (-v if neg else v), fmt
    m = _DATE.match(s)
    if m:
        try:
            y, mo, da, hh, mi, ss = m.groups()
            if hh:
                return _dt.datetime(int(y), int(mo), int(da), int(hh), int(mi), int(ss or 0)), "yyyy-mm-dd hh:mm"
            return _dt.date(int(y), int(mo), int(da)), "yyyy-mm-dd"
        except ValueError:
            pass
    return s, "@text"


def _tables_from_text(content: str):
    """Pipe tables with the heading above each; else the whole text as CSV/TSV."""
    out, heading = [], None
    for b in parse_markdown(content):
        if b[0] == "heading":
            heading = plain(b[2])
        elif b[0] == "table":
            out.append((heading, b[1]))
            heading = None
    if out:
        return out
    import csv
    lines = io.StringIO(str(content), newline=None)  # not splitlines(), as in analyze_table
    first = next((ln for ln in lines if ln.strip()), None)
    if first is None:
        return []
    sep = "\t" if "\t" in first else (";" if first.count(";") > first.count(",") else ",")
    lines.seek(0)
    return [(None, [r for r in csv.reader(lines, delimiter=sep) if len(r) > 1 or "".join(r).strip()])]


def _sheet_name(name, used):
    base = re.sub(r"[\[\]:*?/\\\n]", " ", plain(name or "")).strip()[:31] or f"Sheet{len(used) + 1}"
    n, k = base, 2
    while n.lower() in used:
        suffix = f" ({k})"
        n, k = base[:31 - len(suffix)] + suffix, k + 1
    used.add(n.lower())
    return n


def build_xlsx(title: str, content: str, totals: bool = False):
    """(the file, notes about amounts like 25.000 that were not clear)"""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    tables = _tables_from_text(content)
    if not tables:
        raise ValueError("no table found: write the data as a Markdown table (| a | b |) or as CSV lines")
    if sum(len(t[1]) for t in tables) > MAX_ROWS:
        raise ValueError(f"too many rows (more than {MAX_ROWS:,})")
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    used, notes, results = set(), [], []
    head_fill = PatternFill("solid", fgColor="DDEBF7")
    for idx, (heading, rows) in enumerate(tables):
        name = heading or (title if len(tables) == 1 else None) or f"Sheet{idx + 1}"
        ws = wb.create_sheet(_sheet_name(name, used))
        ncol = max(len(r) for r in rows)
        texts = [[plain(str(row[ci])) if ci < len(row) else "" for ci in range(ncol)] for row in rows]
        dots = _numbers.Dots(texts[0], texts[1:])
        styles = [dots.column(ci) for ci in range(ncol)]
        notes += [note for thousands, note in styles if thousands and note]
        widths = [0] * ncol
        # Amounts in two currencies have no sum.
        mixed = {ci for ci in range(ncol) if len({_numbers.currency_of(row[ci]) for row in texts[1:]} - {""}) > 1}
        body = []       # what each cell adds to a total: its number, or its text
        for ri, row in enumerate(rows, start=1):
            for ci in range(ncol):
                raw = row[ci] if ci < len(row) else ""
                if ri == 1:
                    v, fmt = (plain(raw).strip() or None), "@text"
                else:
                    v, fmt = cell_value(raw, styles[ci][0])
                c = ws.cell(row=ri, column=ci + 1)
                c.value = v
                if isinstance(v, str):
                    c.data_type = "s"           # text stays text, even "=…" (never a formula)
                    if "\n" in v:
                        c.alignment = Alignment(wrap_text=True, vertical="top")
                if fmt and fmt != "@text":
                    c.number_format = fmt
                if ri > 1:
                    counts = not isinstance(v, (int, float)) or "%" not in (fmt or "") and ci not in mixed
                    if not ci:
                        body.append([])
                    body[-1].append(v if counts else str(v))
                widths[ci] = max(widths[ci], min(max(map(len, texts[ri - 1][ci].split("\n"))), 60))
        for ci in range(ncol):
            h = ws.cell(row=1, column=ci + 1)
            h.font, h.fill = Font(bold=True), head_fill
            h.alignment = Alignment(vertical="center", wrap_text=True)
            ws.column_dimensions[get_column_letter(ci + 1)].width = max(8, widths[ci] + 2)
        last = len(rows)
        found = _details.sums(texts[0], body, lambda _, v: v if type(v) in (int, float) else None, totals)
        results.append(_details.put_sums(ws, 2, found) if found else {})
        if found:
            for ref in results[-1]:
                cell = ws[ref]
                cell.number_format = ws.cell(row=2, column=cell.column).number_format
                ws.column_dimensions[cell.column_letter].width += 2     # a sum has more digits
            if not found[1] and found[0] == len(body) - 1:
                last -= 1       # filters leave the table's own total row alone
        ws.freeze_panes = "A2"
        if last > 1:
            ws.auto_filter.ref = f"A1:{get_column_letter(ncol)}{last}"
    if title:
        wb.properties.title = title[:200]
    buf = io.BytesIO()
    wb.save(buf)
    if any(results):
        return _xlsx.pack(_xlsx.with_results(_xlsx.package(buf.getvalue()), map(_xlsx.kept, results))), notes
    return buf.getvalue(), notes


# ------------------------------------------------------------------ PowerPoint

_NOTES = re.compile(r"\s*(?:speaker notes?|notes|ghi chú (?:của |cho )?(?:diễn giả|người (?:nói|trình bày|thuyết trình)))"
                    r"\s*:\s*(.*)", re.I | re.S)


def _slides(title: str, blocks):
    """[(slide title, [items])], items: ('table', rows) ('notes', text) ('text', depth, text, its mark). The mark is a
    number, None for a bullet or "" for plain text."""
    slides, cur = [], None
    for i, b in enumerate(blocks):
        kind = b[0]
        if kind == "heading" and b[1] <= 2:
            b = (b[0], b[1], re.sub(r"(?i)^\s*slide\s*\d+\s*[:.\-–—]\s*", "", b[2]))  # "Slide 2: X" -> "X"
            if b[1] == 1 and cur is None and title:
                if _same(b[2], title):
                    continue
                if blocks[i + 1:i + 2] and blocks[i + 1][0] == "heading":  # the deck's name in other words
                    cur = ("", [("text", 0, b[2], "")])
                    slides.append(cur)
                    continue
            cur = (plain(b[2]), [])
            slides.append(cur)
            continue
        if cur is None:
            cur = ("", [])
            slides.append(cur)
        if kind == "heading":
            cur[1].append(("text", 0, "**" + plain(b[2]) + "**", ""))
        elif kind == "para":
            lines = b[1].split("\n")
            for k, line in enumerate(lines):
                if m := _NOTES.match("\n".join(map(plain, lines[k:]))):
                    cur[1].append(("notes", m[1]))
                    break
                cur[1].append(("text", 0, line, ""))
        elif kind in ("bullet", "number"):
            cur[1].append(("text", b[1], b[2], b[3] if kind == "number" else None))
        elif kind == "table":
            cur[1].append(("table", b[1]))
        elif kind == "code":
            for line in b[1].split("\n"):
                cur[1].append(("text", 0, "`" + line + "`" if line.strip() else "", ""))
    return [s for s in slides if s[0] or s[1]]


def _height(text, size, width):
    """About how many points high a text gets in a box of this width. PowerPoint only shrinks a text that is too long
    once somebody edits it. Calibri's letters are a bit less than half as wide as the font size."""
    letters = max(1, width / (0.48 * size))
    return sum(max(1, math.ceil(len(line) / letters)) for line in plain(text).split("\n")) * 1.22 * size


def _text_fits(items, size):
    return sum(_height(it[2], size, 800) + 0.2 * size for it in items) <= 396


def _table_fits(rows, size):
    width = 871 / max(map(len, rows)) - 15
    return sum(max(_height(cell, size, width) for cell in row) + 7.2 for row in rows) <= 414


def _pages(items, fits, head=(), most=14):
    """Up to 14 lines or rows per slide, fewer long ones"""
    pages = [[]]
    for it in items:
        if pages[-1] and (len(pages[-1]) == most or not fits([*head, *pages[-1], it])):
            pages.append([])
        pages[-1].append(it)
    return [[*head, *page] for page in pages]


def build_pptx(title: str, blocks, dense=False) -> bytes:
    """dense: smaller text rather than another slide, for a deck with a requested number of slides"""
    from pptx import Presentation
    from pptx.oxml.ns import qn
    from pptx.util import Inches, Pt

    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    L_TITLE, L_CONTENT, L_ONLY = prs.slide_layouts[0], prs.slide_layouts[1], prs.slide_layouts[5]
    slides = _slides(title, blocks)

    def fit(shape, top, height):
        shape.left, shape.width = Inches(0.6), Inches(13.333 - 2 * 0.6)
        shape.top, shape.height = Inches(top), Inches(height)

    def heading(shape, name, top, height):
        shape.text = name
        fit(shape, top=top, height=height)
        size = next((n for n in (44, 36, 32, 28, 24) if _height(name, n, 860) <= 72 * height), 20)
        for run in (r for par in shape.text_frame.paragraphs for r in par.runs):
            run.font.size = Pt(size)

    def runs(par, text, size):
        for t, bold, italic, code in inline_runs(text):
            for k, line in enumerate(t.split("\n")):
                if k:
                    par.add_line_break()
                r = par.add_run()
                r.text = line
                r.font.size = Pt(size)
                if bold:
                    r.font.bold = True
                if italic:
                    r.font.italic = True
                if code:
                    r.font.name = "Consolas"

    count = 0
    if title:
        s = prs.slides.add_slide(L_TITLE)
        heading(s.shapes.title, title, 2.2, 1.5)
        sub = s.placeholders[1]
        fit(sub, top=3.9, height=1.2)
        first = slides[0] if slides and not slides[0][0] else None
        if first and first[1] and first[1][0][0] == "text":
            sub.text_frame.text = plain(first[1][0][2])
            first[1].pop(0)
            if not first[1]:
                slides.pop(0)
        else:
            sub.text_frame.text = ""
        count += 1

    def text_slide(name, items, notes):
        s = prs.slides.add_slide(L_CONTENT if items else L_ONLY)
        heading(s.shapes.title, name, 0.35, 1.0)
        if items:
            body = s.placeholders[1]
            fit(body, top=1.45, height=5.6)
            tf = body.text_frame
            tf.word_wrap = True
            size = next((n for n in (24, 20, 18, 16, 14, 12) if _text_fits(items, n)), 10)
        for k, (_, depth, text, mark) in enumerate(items):
            par = tf.paragraphs[0] if k == 0 else tf.add_paragraph()
            par.level = min(depth, 4)
            if mark is not None:
                props = par._p.get_or_add_pPr()
                props.append(props.makeelement(qn("a:buNone"), {}))
                if mark == "":
                    props.set("marL", "0")
                    props.set("indent", "0")
            runs(par, ("" if mark in (None, "") else f"{mark}. ") + text, size - 2 * min(depth, 2))
        if notes:
            s.notes_slide.notes_text_frame.text = "\n".join(notes)

    def table_slide(name, rows, notes):
        s = prs.slides.add_slide(L_ONLY)
        heading(s.shapes.title, name, 0.35, 1.0)
        ncol = max(len(r) for r in rows)
        size = 16 if len(rows) <= 8 and ncol <= 5 and _table_fits(rows, 16) else 12 if _table_fits(rows, 12) else 10
        shape = s.shapes.add_table(len(rows), ncol, Inches(0.6), Inches(1.5), Inches(12.1),
                                   Inches(min(5.6, 0.4 * len(rows))))
        tbl = shape.table
        for ri, row in enumerate(rows):
            for ci in range(ncol):
                tfc = tbl.cell(ri, ci).text_frame
                tfc.text = ""
                runs(tfc.paragraphs[0], (row[ci] if ci < len(row) else ""), size)
        if notes:
            s.notes_slide.notes_text_frame.text = "\n".join(notes)

    for name, items in slides:
        notes = [it[1] for it in items if it[0] == "notes"]
        groups = []
        for it in items:
            if it[0] == "notes":
                continue
            if it[0] == "table":
                groups.append(("table", it[1]))
            elif groups and groups[-1][0] == "text":
                groups[-1][1].append(it)
            else:
                groups.append(("text", [it]))
        if not groups:
            groups = [("text", [])]
        shown, most = name, 99 if dense else 14
        for kind, payload in groups:
            if kind == "text":
                chunks = _pages(payload, lambda part: _text_fits(part, 12 if dense else 14), most=most)
            else:
                chunks = _pages(payload[1:], lambda part: _table_fits(part, 10 if dense else 12), payload[:1], most)
            for chunk in chunks:
                if count >= MAX_SLIDES:
                    raise ValueError(f"more than {MAX_SLIDES} slides; shorten the content")
                (text_slide if kind == "text" else table_slide)(shown, chunk, notes)
                shown, notes, count = (name + MORE).strip(), [], count + 1
    if not len(prs.slides._sldIdLst):
        raise ValueError("nothing to put on slides")
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------ the tool

def file_name(name: str, title: str, fmt: str) -> str:
    base = str(name or title or "document").strip()
    base = re.sub(r"\.(docx?|xlsx?|xlsm|pptx?|pdf|csv|txt|md)$", "", base, flags=re.I)
    base = re.sub(r"[^\w\s().,-]", " ", base, flags=re.UNICODE)
    base = re.sub(r"\s+", " ", base).strip(" .")[:80] or "document"
    return f"{base}.{fmt}"


def summary(fmt: str, title: str, blocks, content: str) -> str:
    if fmt == "xlsx":
        tables = _tables_from_text(content)
        return f"{len(tables)} sheet(s), {sum(max(0, len(t[1]) - 1) for t in tables):,} data rows"
    heads = sum(1 for b in blocks if b[0] == "heading")
    tables = sum(1 for b in blocks if b[0] == "table")
    if fmt == "pptx":
        return f"{len(_slides(title, blocks))} content slide(s)"
    return f"{heads} heading(s), {tables} table(s)"


def make_file(args, ctx):
    fmt = str(args.get("format") or "").lower().strip(". ")
    fmt = {"word": "docx", "doc": "docx", "excel": "xlsx", "xls": "xlsx", "spreadsheet": "xlsx",
           "powerpoint": "pptx", "ppt": "pptx", "slides": "pptx"}.get(fmt, fmt)
    if fmt not in MIME:
        raise ValueError("format must be docx (Word), xlsx (Excel) or pptx (PowerPoint)")
    content = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", str(args.get("content") or ""))  # not allowed in Office files
    if not content.strip():
        raise ValueError("content is empty: write the whole document in the content argument")
    if len(content) > MAX_CONTENT:
        raise ValueError(f"content is longer than {MAX_CONTENT:,} characters")
    title = plain(str(args.get("title") or "")).strip()[:200]
    save = getattr(ctx, "save_file", None)
    if not callable(save):
        raise RuntimeError("this server can't hand files to the user yet (no file downloads for tools)")
    blocks, notes = parse_markdown(content), []
    if fmt == "docx":
        data = build_docx(title, blocks)
    elif fmt == "xlsx":
        data, notes = build_xlsx(title, content, bool(args.get("totals")))
    else:
        data = build_pptx(title, blocks)
    name = file_name(args.get("file_name"), title, fmt)
    info = save(name, data, MIME[fmt]) or {}
    shown = info.get("name", name) if isinstance(info, dict) else name
    return (f"Saved {shown} ({len(data) / 1024:,.0f} KB, {summary(fmt, title, blocks, content)}). The user now sees a "
            "download button for it under your reply. Tell them it's ready in a sentence; don't write a link "
            "or repeat the whole content." + "".join(f" Also tell them that {n}." for n in notes[:3]))


NAME = "make_file"
DESCRIPTION = ("Create a Word (.docx), Excel (.xlsx) or PowerPoint (.pptx) file the user can download. Use it "
               "when the user asks for a document, spreadsheet, table file, report, letter or slides as a file. "
               "Write the complete content in Markdown: # headings, paragraphs, - bullets, 1. numbered lists, "
               "**bold**, and | tables |. For Excel, put the data in Markdown tables (one sheet per table, "
               "a ## heading above a table names its sheet). For PowerPoint, start each slide with ## Slide "
               "title, then bullets; a line 'Notes: ...' becomes speaker notes.")
PARAMETERS = {"type": "object", "properties": {
    "format": {"type": "string", "enum": ["docx", "xlsx", "pptx"],
               "description": "docx = Word, xlsx = Excel, pptx = PowerPoint"},
    "title": {"type": "string", "description": "The document's title"},
    "content": {"type": "string", "description": "The full content in Markdown"},
    "file_name": {"type": "string", "description": "Optional file name without extension"},
    "totals": {"type": "boolean", "description": "Excel only: add a Total row that sums each number column (don't write one yourself)"}},
    "required": ["format", "content"]}
TIMEOUT = 60
MAX_OUTPUT = 600


def run(args, ctx):
    return make_file(args, ctx)
