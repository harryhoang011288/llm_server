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
import re

from office_tools import _details, _numbers, _xlsx

MAX_CONTENT = 300_000        # characters of Markdown
MAX_ROWS = 100_000           # Excel rows over all sheets
MAX_SLIDES = 60
MIME = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}

# ------------------------------------------------------------------ Markdown blocks

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_ITEM = re.compile(r"^(\s*)(?:[-*+•]|(\d{1,3})[.)])\s+(.*)$")  # a bullet, or a number
_RULE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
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
    counts = {}  # depth -> last number of the list that is open there

    def flush():
        if para:
            blocks.append(("para", " ".join(p.strip() for p in para)))
            para.clear()

    while i < len(lines):
        line = lines[i]
        item = None if _RULE.match(line) else _ITEM.match(line)
        if line[:1].strip() and not item:
            counts = {}  # text that isn't indented ends the lists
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
            depth = min((len(indent.replace("\t", "    ")) + 1) // 3, 4)
            counts = {d: n for d, n in counts.items() if d < depth or d == depth and number}
            if number:
                counts[depth] = counts.get(depth, int(number) - 1) + 1
                blocks.append(("number", depth, text.strip(), counts[depth]))
            else:
                blocks.append(("bullet", depth, text.strip()))
            i += 1
            continue
        if line.lstrip().startswith(">"):
            line = line.lstrip()[1:]
        para.append(line)
        i += 1
    flush()
    return blocks


_INLINE = re.compile(r"(\*\*[^*]+?\*\*|__[^_]+?__|`[^`]+?`|\*[^*\s][^*]*?\*|\[[^\]]+?\]\([^)\s]+?\))")


def inline_runs(text: str):
    """[(text, bold, italic, code)] for **bold**, *italic*, `code` and [link](url)."""
    out, pos = [], 0
    for m in _INLINE.finditer(text):
        if m.start() > pos:
            out.append((text[pos:m.start()], False, False, False))
        t = m.group(0)
        if t.startswith(("**", "__")):
            out.append((t[2:-2], True, False, False))
        elif t.startswith("`"):
            out.append((t[1:-1], False, False, True))
        elif t.startswith("["):
            label, url = re.match(r"\[([^\]]+)\]\(([^)]+)\)", t).groups()
            out.append((label if label == url else f"{label} ({url})", False, False, False))
        else:
            out.append((t[1:-1], False, True, False))
        pos = m.end()
    if pos < len(text):
        out.append((text[pos:], False, False, False))
    return out or [("", False, False, False)]


def plain(text: str) -> str:
    return "".join(r[0] for r in inline_runs(str(text)))


# ------------------------------------------------------------------ Word

def build_docx(title: str, blocks) -> bytes:
    import docx
    from docx.shared import Pt

    d = docx.Document()
    first_h1 = next((b for b in blocks if b[0] == "heading"), None)
    if title and not (first_h1 and first_h1[1] == 1 and plain(first_h1[2]).strip() == title.strip()):
        d.add_heading(title, level=0)

    def add_runs(p, text):
        for t, bold, italic, code in inline_runs(text):
            r = p.add_run(t)
            r.bold, r.italic = bold or None, italic or None
            if code:
                r.font.name = "Consolas"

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
            lvl = b[1]
            if lvl == 1 and title and plain(b[2]).strip() == title.strip() and not d.paragraphs:
                d.add_heading(plain(b[2]), level=0)
            else:
                p = d.add_heading("", level=min(lvl, 4))
                add_runs(p, b[2])
        elif kind == "para":
            add_runs(d.add_paragraph(), b[1])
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
    money = re.search(_MONEY, t) or _numbers.dong(t)
    cents = re.match(r"[-+]?\s*" + _MONEY, t)   # $40, -$40, $ -40
    t = _numbers.english(t, thousands)
    if t.endswith("%") and _NUM.match(t[:-1].strip()):
        v = float(re.sub("[, ]", "", t[:-1])) / 100
        return (-v if neg else v), ("0.0%" if "." in t else "0%")
    if _NUM.match(t) and not _CODE.match(re.sub("[, ]", "", t)):
        num = re.sub("[, ]", "", t)
        v = float(num) if "." in num else int(num)
        fmt = ("#,##0.00" if cents or isinstance(v, float) else "#,##0") if money or "," in t else None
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
    base = re.sub(r"[\[\]:*?/\\]", " ", plain(name or "")).strip()[:31] or f"Sheet{len(used) + 1}"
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
                if fmt and fmt != "@text":
                    c.number_format = fmt
                if ri > 1:
                    counts = not isinstance(v, (int, float)) or "%" not in (fmt or "") and ci not in mixed
                    if not ci:
                        body.append([])
                    body[-1].append(v if counts else str(v))
                widths[ci] = max(widths[ci], min(len(str(raw)), 60))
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

def _slides(title: str, blocks):
    """[(slide title, [items])], items: ('text', depth, text, number or None) ('table', rows) ('notes', text)."""
    slides, cur = [], None
    for b in blocks:
        kind = b[0]
        if kind == "heading" and b[1] <= 2:
            b = (b[0], b[1], re.sub(r"(?i)^\s*slide\s*\d+\s*[:.\-–—]\s*", "", b[2]))  # "Slide 2: X" -> "X"
            if b[1] == 1 and not slides and cur is None and title and plain(b[2]).strip() == title.strip():
                continue
            cur = (plain(b[2]), [])
            slides.append(cur)
            continue
        if cur is None:
            cur = ("", [])
            slides.append(cur)
        if kind == "heading":
            cur[1].append(("text", 0, "**" + plain(b[2]) + "**", None))
        elif kind == "para":
            m = re.match(r"^\s*(speaker notes|notes)\s*:\s*(.*)$", plain(b[1]), re.I)
            if m:
                cur[1].append(("notes", m.group(2)))
            else:
                cur[1].append(("text", 0, b[1], None))
        elif kind in ("bullet", "number"):
            cur[1].append(("text", b[1], b[2], b[3] if kind == "number" else None))
        elif kind == "table":
            cur[1].append(("table", b[1]))
        elif kind == "code":
            for line in b[1].split("\n"):
                cur[1].append(("text", 0, "`" + line + "`" if line.strip() else "", None))
    return [s for s in slides if s[0] or s[1]]


def build_pptx(title: str, blocks) -> bytes:
    from pptx import Presentation
    from pptx.util import Inches, Pt

    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    L_TITLE, L_CONTENT, L_ONLY = prs.slide_layouts[0], prs.slide_layouts[1], prs.slide_layouts[5]
    slides = _slides(title, blocks)

    def fit(shape, top, height):
        shape.left, shape.width = Inches(0.6), Inches(13.333 - 2 * 0.6)
        shape.top, shape.height = Inches(top), Inches(height)

    def runs(par, text, size):
        for t, bold, italic, code in inline_runs(text):
            r = par.add_run()
            r.text = t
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
        s.shapes.title.text = title
        fit(s.shapes.title, top=2.2, height=1.5)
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
        s = prs.slides.add_slide(L_CONTENT)
        s.shapes.title.text = name
        fit(s.shapes.title, top=0.35, height=1.0)
        body = s.placeholders[1]
        fit(body, top=1.45, height=5.6)
        tf = body.text_frame
        tf.word_wrap = True
        n = len(items)
        size = 24 if n <= 5 else 20 if n <= 8 else 16 if n <= 12 else 14
        for k, it in enumerate(items):
            par = tf.paragraphs[0] if k == 0 else tf.add_paragraph()
            par.level = min(it[1], 4)
            runs(par, ("" if it[3] is None else f"{it[3]}. ") + it[2], size - 2 * min(it[1], 2))
        if notes:
            s.notes_slide.notes_text_frame.text = "\n".join(notes)
        return s

    def table_slide(name, rows, notes):
        s = prs.slides.add_slide(L_ONLY)
        s.shapes.title.text = name
        fit(s.shapes.title, top=0.35, height=1.0)
        ncol = max(len(r) for r in rows)
        size = 16 if len(rows) <= 8 and ncol <= 5 else 12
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
        for kind, payload in groups:
            if kind == "text":
                chunks = [payload[i:i + 14] for i in range(0, max(1, len(payload)), 14)]
            else:
                head, body = payload[:1], payload[1:]
                chunks = [head + body[i:i + 14] for i in range(0, max(1, len(body)), 14)]
            for k, chunk in enumerate(chunks):
                if count >= MAX_SLIDES:
                    raise ValueError(f"more than {MAX_SLIDES} slides; shorten the content")
                shown = name if k == 0 else (name + " (cont.)").strip()
                (text_slide if kind == "text" else table_slide)(shown, chunk, notes)
                notes, count = [], count + 1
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


def summary(fmt: str, blocks, content: str) -> str:
    if fmt == "xlsx":
        tables = _tables_from_text(content)
        return f"{len(tables)} sheet(s), {sum(max(0, len(t[1]) - 1) for t in tables):,} data rows"
    heads = sum(1 for b in blocks if b[0] == "heading")
    tables = sum(1 for b in blocks if b[0] == "table")
    if fmt == "pptx":
        return f"{len(_slides('', blocks))} content slide(s)"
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
    return (f"Saved {shown} ({len(data) / 1024:,.0f} KB, {summary(fmt, blocks, content)}). The user now sees a "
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
    "totals": {"type": "boolean", "description": "Excel only: add a Total row that sums each number column"}},
    "required": ["format", "content"]}
TIMEOUT = 60
MAX_OUTPUT = 600


def run(args, ctx):
    return make_file(args, ctx)
