"""analyze_table: exact totals, averages, group-by, top N and filters over an attached Excel or CSV file.

The server does the arithmetic, so the numbers are exact even for sheets far bigger than the
model's context. Read-only: the file is never changed.

Where the file comes from:
- ctx.files, the originals attached in this chat (servers with file support for tools), or
- the text of files the web client put into the chat (<file name="...">...</file>), which works
  on any server; Excel files sent that way hold at most their first 5,000 rows per sheet.

Needs: openpyxl (already used by llm_server).
"""
import csv
import datetime as _dt
import difflib
import io
import itertools
import math
import re
import statistics
from typing import NamedTuple

from llmserver.extract import _decode_text
from office_tools import _details, _numbers

MAX_BYTES = 30_000_000
MAX_UNZIPPED = 200 * 1024 * 1024  # an .xlsx is a zip: refuse ones that unpack to more (zip bombs)
MAX_XML_PART = 50 * 1024 * 1024   # parts openpyxl reads whole (shared strings, styles); sheets are streamed
MAX_ROWS = 500_000
MAX_CELLS = 5_000_000
TABLE_EXTS = ("xlsx", "xlsm", "csv", "tsv", "txt")
FUNCS = ("sum", "average", "count", "min", "max", "median", "count_distinct")
PERIODS = ("day", "week", "month", "quarter", "year")

# ------------------------------------------------------------------ reading files


class Table:
    def __init__(self, file, sheet, header, rows, note=""):
        self.file, self.sheet, self.header, self.rows, self.note = file, sheet, header, rows, note
        self.dots, self.eu = {}, False  # column -> (dots mark thousands, note), and the file's likely answer
        self.every, self.totals = rows, []  # with the table's own total rows, and those rows


class Broken(str):
    """An Excel error, or a formula the file holds no result for."""
    at = ""


def _ext(name):
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def _attached(ctx):
    """[(name, bytes or None, text or None)], oldest first."""
    out = []
    for f in getattr(ctx, "files", None) or []:
        if isinstance(f, dict):
            name, data = f.get("name") or "", f.get("data")
            if data is None and callable(f.get("read")):
                data = f["read"]()
        else:
            name = getattr(f, "name", "") or ""
            data = f.read() if callable(getattr(f, "read", None)) else getattr(f, "data", None)
        if data is not None:
            out.append((name, data, None))
    if out:
        return out
    text = getattr(ctx, "user_text", "") or ""
    for m in re.finditer(r'<file name="([^"]*)">\n?(.*?)\n?</file>', text, re.S):
        out.append((m.group(1), None, m.group(2)))
    return out


def _rows_from_csv(text):
    """(rows, decimal comma likely): a ';' separator usually means numbers like 1.234,56."""
    # Not splitlines(): it also ends a line at characters such as U+2028, and a quoted cell may hold several lines.
    lines = io.StringIO(text, newline=None)
    sample = "".join(itertools.islice(lines, 20))
    lines.seek(0)
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delim = dialect.delimiter
    except csv.Error:
        delim = "\t" if "\t" in sample else ("," if "," in sample else ";")
    return list(csv.reader(lines, delimiter=delim)), delim == ";"


def _check_zip(name, data):
    """Refuses a workbook that would unpack to more than MAX_UNZIPPED (checked before unpacking)."""
    import zipfile
    try:
        infos = zipfile.ZipFile(io.BytesIO(data)).infolist()
    except (zipfile.BadZipFile, ValueError) as e:
        raise ValueError(f"Could not read {name}: {e}")
    if (len(infos) > 10_000 or sum(i.file_size for i in infos) > MAX_UNZIPPED
            or any(i.file_size > MAX_XML_PART and not i.filename.startswith("xl/worksheets/") for i in infos)):
        raise ValueError(f"{name} unpacks to more than {MAX_UNZIPPED // 1048576} MB; it can't be analyzed here")


# The note the server puts under the first rows of a big spreadsheet it kept for this tool.
_PREVIEW_NOTE = re.compile(r"^\.\.\. \((?:(?:at least )?[\d,]+ more rows|more columns) not shown here")
PREVIEW_ONLY = ("the original file is no longer kept and the chat holds only the first rows of this sheet, "
                "so results cover those rows only; attach the file again for the whole sheet")


def _sheets(name, data, text, area=None, selected=None):
    """[(sheet name, rows, note)] from a file's bytes or its extracted text."""
    ext = _ext(name)
    if data is not None:
        if len(data) > MAX_BYTES:
            raise ValueError(f"{name} is larger than 30 MB")
        if ext in ("xlsx", "xlsm"):
            import openpyxl
            _check_zip(name, data)
            from office_tools import _xlsx as x
            from openpyxl.utils import range_boundaries
            bounds = {}
            if area:
                if not re.fullmatch(r"[A-Za-z]{1,3}[1-9]\d{0,6}:[A-Za-z]{1,3}[1-9]\d{0,6}",area):
                    raise ValueError("Specify a rectangular A1 range including headers")
                left,top,right,bottom=range_boundaries(area)
                if not (left<=right<=16384 and top<bottom<=1048576) or (right-left+1)*(bottom-top+1)>MAX_CELLS:
                    raise ValueError("Invalid or oversized range")
                bounds=dict(min_row=top,max_row=bottom,min_col=left,max_col=right)
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
            out, cells = [], 0
            try:
                if area and len(wb.worksheets)>1 and not selected:
                    raise ValueError("Specify sheet with range")
                for ws in wb.worksheets:
                    if selected and ws.title!=selected:
                        continue
                    flags=x.markers(wb._archive,ws._worksheet_path)
                    ws.reset_dimensions()
                    rows,lines=[],[]
                    cached=0
                    for i,record in enumerate(ws.iter_rows(**bounds),1):
                        cells+=len(record)
                        if i>MAX_ROWS+1 or cells>MAX_CELLS:
                            raise ValueError("Table exceeds analysis limits")
                        row=[]
                        for cell in record:
                            coord=getattr(cell,"coordinate",None)
                            mark=flags.get(coord)
                            if mark and (mark!=x.CACHED or cell.value is None):
                                row.append(Broken(mark if mark!=x.CACHED else x.UNKNOWN))
                                row[-1].at=coord
                            else:
                                cached+=bool(mark)
                                row.append(x.displayed(cell))
                        if any(v is not None and str(v).strip() for v in row):
                            rows.append(row)
                            lines.append(i)
                    note="Saved formula values may be stale. Verify in Excel." if cached else ""
                    if not area:
                        rows,found=_only_table(rows,lines)
                        note=found if found.startswith("INCOMPLETE") else " ".join(filter(None,(note,found)))
                    out.append((ws.title,rows,note))
            finally:
                wb.close()
            return out
        rows, eu = _rows_from_csv(_decode_text(data))
        rows, note = _csv_table(rows)
        return [("", rows, ";".join(filter(None, ("eu" if eu else "", note))))]
    # extracted text, as the web client attaches it
    if ext in ("xlsx", "xlsm") or text.startswith("## Sheet: "):
        out = []
        for part in re.split(r"(?m)^## Sheet: ", text):
            if not part.strip():
                continue
            title, _, body = part.partition("\n")
            note = ""
            rows = []
            for line in body.split("\n"):
                if line.startswith("... (more rows not included)"):
                    note = ("only the first 5,000 rows of this sheet were attached, so results cover those rows "
                            "only")
                    continue
                if _PREVIEW_NOTE.match(line):
                    note = PREVIEW_ONLY
                    continue
                if line.strip():
                    rows.append([v.removesuffix(" [saved formula result]") for v in line.split("\t")])
            out.append((title.strip(), rows, note))
        return out
    lines = text.split("\n")
    preview = bool(lines) and _PREVIEW_NOTE.match(lines[-1])
    rows, eu = _rows_from_csv("\n".join(lines[:-1]) if preview else text)
    rows, note = _csv_table(rows)
    return [("", rows, ";".join(filter(None, ("eu" if eu else "", PREVIEW_ONLY if preview else note))))]


def _size(row):
    return sum(v is not None and str(v).strip() != "" for v in row)


def _is_number(v):
    return _num(v) is not None or _num(v, True) is not None


def _is_heading(v):
    """Text, a year or a month, as in a header row."""
    return isinstance(v, _dt.date) or isinstance(v, str) and not _is_number(v) or _num(v) in range(1990, 2101)


def _header(rows):
    """Index of the header row: the first one with mostly text cells and about as many cells as the table has columns.
    Titles above it have fewer."""
    sizes = [_size(row) for row in rows[:50]]
    usual = sorted(sizes)[len(sizes) * 3 // 4] if sizes else 0
    wide = [i for i, n in enumerate(sizes[:20]) if n and n * 5 >= usual * 3]
    return next((i for i in wide if sum(map(_is_heading, rows[i])) * 2 >= sizes[i]), wide[0] if wide else 0)


def _only_table(rows, lines, first=False):
    """(the rows of the sheet's table, a note). Blank rows separate it from titles above and signatures below, but they
    may also separate groups of its rows. `lines`: each row's number in the sheet. `first`: of several tables take
    the first one, for a file that has no ranges to choose from."""
    starts = [k for k, line in enumerate(lines) if not k or line > lines[k - 1] + 1]
    ends = starts[1:] + [len(rows)]
    parts = [rows[a:b] for a, b in zip(starts, ends)]
    if len(parts) < 2 or max(map(len, parts)) == 1:
        return rows, ""
    size = [max(map(_size, part)) for part in parts]
    tables = [k for k, part in enumerate(parts) if len(part) > 1 and size[k] > 1]
    tables = [k for k in tables if any(_is_number(v) for row in parts[k][1:] for v in row)] or tables or [0]
    main = next(k for k in tables if size[k] > 2 or max(size[j] for j in tables) < 4)  # not "Rate | 25400" above it
    keep, begin, end = list(parts[main]), main, main
    amounts = [c for c in range(max(map(len, keep))) if sum(c < len(row) and _is_number(row[c]) for row in keep) * 2 >= len(keep)]

    def cells(row):
        return [row[c] for c in amounts if c < len(row) and _size([row[c]])]

    def belongs(row):
        numbers = [_is_number(v) for v in cells(row)]
        return any(numbers) if _details.names_total(next(v for v in row if _size([v]))) else (
            bool(numbers) and all(numbers) and _size(row) >= max(3, size[main] / 2))

    if main and amounts and all(map(_is_number, cells(keep[0]))):  # a blank row below the column names
        names = cells(parts[main - 1][-1])
        if len(names) == len(amounts) and not any(map(_is_number, names)):
            keep, begin = [parts[main - 1][-1]] + keep, main - 1
    for k in range(main + 1, len(parts)):
        if all(map(belongs, parts[k])):
            keep, end = keep + parts[k], k
        elif any(c < len(row) and _is_number(row[c]) for row in parts[k] for c in amounts) if amounts else size[k] > 1:
            if first:
                break
            return rows, "INCOMPLETE: separated tables. Select one explicit range."
    if len(keep) == len(rows):
        return rows, ""
    top = ends[begin] - 1 if begin < main else starts[main]
    return keep, f"Only the table in rows {lines[top]}-{lines[ends[end] - 1]} was read"


class Area(NamedTuple):
    top: int       # the place of its header
    names: list    # the names of its columns, "" for one without a name
    rows: list     # the places of the rows below
    columns: list  # the places of its columns


def area(rows, merged=()):
    """Where the table of a sheet is, or None for an empty sheet. A first row that names every column is the header of
    all rows below it. Else the sheet has titles above the header, signatures below or empty columns around the table.
    `merged`: (left, top, right, bottom) of its merged cells, counted from 1 as in Excel."""
    filled = [i for i, row in enumerate(rows) if _size(row)]
    if not filled:
        return None

    def used(places):
        found = {c for i in places for c, v in enumerate(rows[i]) if _size([v])}
        return list(range(min(found), max(found) + 1)), found

    def texts(i):
        return [str(rows[i][c]).strip() if c < len(rows[i]) and rows[i][c] is not None else "" for c in columns]

    columns, _ = used(filled)
    names = texts(filled[0])
    if "" not in names and len(set(names)) == len(names):
        return Area(filled[0], names, filled[1:], columns)
    kept = {id(row) for row in _only_table([rows[i] for i in filled], filled, first=True)[0]}
    places = [i for i in filled if id(rows[i]) in kept]
    top, *places = places[_header([rows[i] for i in places]):]
    columns, found = used([top, *places])
    joined = {c - 1 for a, b, z, d in merged if b <= top + 1 <= d and z > a for c in range(a, z + 1)}
    columns = [c for c in columns if c in found or c not in joined]  # one name for two columns, but only one is in use
    names = texts(top)
    if places and "" in names and all(name or c in joined for name, c in zip(names, columns)):
        # "Số lượng" over "Nhập" and "Xuất": the next row has the names of the columns under a merged cell.
        group, both = "", []
        for name, own in zip(names, texts(places[0])):
            group = name or group
            both.append(f"{group} / {own}" if own and own != group else name)
        if "" not in both and not any(map(_is_number, rows[places[0]])):
            names, places = both, places[1:]
    return Area(top, names, places, columns)


def _csv_table(rows):
    lines = [i for i, row in enumerate(rows, 1) if _size(row)]
    return _only_table([rows[i - 1] for i in lines], lines, first=True)


def load_table(ctx, file=None, sheet=None, area=None, header_rows=1) -> Table:
    files = _attached(ctx)
    tables = [f for f in files if _ext(f[0]) in TABLE_EXTS or (f[2] or "").startswith("## Sheet: ")]
    if not tables:
        names = ", ".join(f[0] for f in files) or "none"
        raise ValueError("no Excel or CSV file is attached to this chat (attached: " + names + "). "
                         "Ask the user to attach the spreadsheet.")
    choices=[f for f in tables if file is None or f[0]==file]
    if len(choices)!=1:
        raise ValueError("Select one upload by exact filename")
    chosen=choices[0]
    if area and (chosen[1] is None or _ext(chosen[0]) not in ("xlsx","xlsm")):
        raise ValueError("Range requires an original Excel upload")
    sheets = [s for s in _sheets(*chosen,area=area,selected=sheet) if s[1]]
    if not sheets:
        raise ValueError(f"{chosen[0]} has no data for the selected sheet or range")
    if sheet:
        match = [s for s in sheets if s[0].lower() == str(sheet).lower()] or \
                [s for s in sheets if str(sheet).lower() in s[0].lower()]
        if not match:
            raise ValueError(f"no sheet {sheet!r} in {chosen[0]}; sheets: {', '.join(s[0] for s in sheets)}")
        s = match[0]
    else:
        s = sheets[0]
    rows = s[1]
    h = 0 if area else _header(rows)
    if header_rows not in (1,2,3) or h+header_rows>len(rows):
        raise ValueError("Use 1–3 header rows")
    if header_rows>1:
        layers=[]
        for row in rows[h:h+header_rows]:
            values=[]
            for value in row:
                values.append(str(value).strip() if value is not None else (values[-1] if values else ""))
            layers.append(values)
        h+=header_rows-1
        raw_header=[" / ".join(dict.fromkeys(r[i] for r in layers if i<len(r) and r[i])) for i in range(max(map(len,layers)))]
    else:
        raw_header = rows[h]
    width = max(len(r) for r in rows[h:])
    if width*len(rows)>MAX_CELLS+width:
        raise ValueError("Sparse range too large")
    header, seen = [], set()
    for i in range(width):
        v = raw_header[i] if i < len(raw_header) else None
        name = str(v).strip() if v is not None and str(v).strip() else f"Column {i + 1}"
        base, k = name, 2
        while name.lower() in seen:
            name, k = f"{base} ({k})", k + 1
        seen.add(name.lower())
        header.append(name)
    data = [[(r[i] if i < len(r) else None) for i in range(width)] for r in rows[h + 1:]]
    repeated = [r for r in data if [str(v).strip() for v in r]==header]
    if repeated:
        data=[r for r in data if [str(v).strip() for v in r]!=header]
    hint = s[2] == "eu" or s[2].startswith("eu;")  # "eu": decimal commas likely; anything else is a note
    note = s[2][3:] if s[2].startswith("eu;") else "" if s[2] == "eu" else s[2]
    if not area and any(all(r[j] in ("",None) for r in data) and not raw_header[j] for j in range(1,len(raw_header)-1)):
        note="INCOMPLETE: possible adjacent tables. Select an explicit range. "+note
    if repeated:
        note+=f" Removed {len(repeated)} repeated headers."
    if chosen[1] is None:
        note+=" Extracted text only. Formula status unverified."
    if len([sh for sh in sheets if len(sh[1])>1])>1 and not sheet:
        raise ValueError("Multiple worksheets with data. Specify sheet.")
    dots, styles = _numbers.Dots(header, data, hint), {}
    for i in range(width):
        strs = [r[i].strip() for r in data
                if isinstance(r[i], str) and r[i].strip()]
        if not strs:
            continue
        if re.fullmatch(r"(?i)(id|code|phone|sku|mã|sđt|mst|tax id|.*[ _]id|mã .*)",header[i]) or any(re.fullmatch(r"0[0-9]+|[0-9]{16,}",v) for v in strs):
            for r in data:
                if r[i] is not None and not isinstance(r[i], Broken):
                    r[i]=Identifier(str(r[i]))
            continue
        styles[i] = dots.column(i)
    for i, (eu, _) in styles.items():  # text numbers -> numbers, with the column's own decimal style
        for r in data:
            if isinstance(r[i], str):
                x = _num(r[i], eu)
                if x is not None:
                    r[i] = x
    if len(sheets) > 1 and not sheet:
        note = (note + "; " if note else "") + "other sheets: " + ", ".join(x[0] for x in sheets[1:])
    t = Table(chosen[0], s[0], header, data, note)
    t.dots, t.eu = {i: style for i, style in styles.items() if style[1] is not None}, hint
    t.dots.update(_read_dates(header, data))
    t.rows, t.totals = _details.split(data, lambda i, v: _num(v))
    return t


# ------------------------------------------------------------------ values

_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?")


class Identifier(str):
    pass


def _num(v, eu=False):
    """A cell as a number, or None. `eu`: dots mark thousands, as in 1.234.567,89."""
    if isinstance(v,Identifier):
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return None if isinstance(v, float) and math.isnan(v) else v
    if not isinstance(v, str):
        return None
    t = v.strip().replace("\u00a0", "")
    if not t:
        return None
    neg = t.startswith("(") and t.endswith(")")
    if neg:
        t = t[1:-1]
    t = t.strip()
    pct = t.endswith("%")
    x = _numbers.plain(t[:-1] if pct else t, eu)
    if x is None:
        return None
    x = float(x) / 100 if pct else float(x)
    return -x if neg else x


def _date(v):
    if isinstance(v, _dt.datetime):
        return v
    if isinstance(v, _dt.date):
        return _dt.datetime(v.year, v.month, v.day)
    if isinstance(v, str):
        m = _ISO.match(v.strip())
        if m:
            y, mo, d, hh, mi, ss = m.groups()
            try:
                return _dt.datetime(int(y), int(mo), int(d), int(hh or 0), int(mi or 0), int(ss or 0))
            except ValueError:
                return None
    return None


_DMY = re.compile(r"(\d{1,2})([/.-])(\d{1,2})\2(\d{4}|(?<=/)\d\d)(?:,? +(\d{1,2}):(\d\d)(?::(\d\d))?)?")


def _read_dates(header, rows):
    """Turns text like 31/01/2026 into dates. Returns {column: (False, a note if 05/01/2026 could be 1 May)}, like dots."""
    found, day_first = {}, {}
    for i in range(len(header)):
        if not any(type(row[i]) is str and _DMY.fullmatch(row[i].strip()) for row in rows[:1000]):
            continue
        cells = [(row, m) for row in rows if type(row[i]) is str and (m := _DMY.fullmatch(row[i].strip()))]
        dates = sum(isinstance(row[i], _dt.date) for row in rows)
        if (len(cells) + dates) * 10 >= sum(_size([row[i]]) for row in rows) * 8:
            found[i] = cells
            day, month = any(int(m[1]) > 12 for _, m in cells), any(int(m[3]) > 12 for _, m in cells)
            if day != month:
                day_first[i] = day
    shown, notes = set(day_first.values()), {}
    for i, cells in found.items():
        first = day_first.get(i, shown == {True} or len(shown) != 1)
        example = None
        for row, m in cells:
            day, month = (int(m[1]), int(m[3])) if first else (int(m[3]), int(m[1]))
            if month > 12:
                day, month = month, day
            year = int(m[4]) + (2000 if len(m[4]) == 2 else 0)
            text = row[i]
            try:
                row[i] = _dt.datetime(year, month, day, *(int(g or 0) for g in m.group(5, 6, 7)))
            except ValueError:
                continue
            if example is None and day <= 12 and day != month:
                example = f'"{text.strip()}" in {" ".join(header[i].split())[:60]} was read as {day} {row[i]:%B %Y}'
        if example and i not in day_first and len(shown) != 1:
            notes[i] = False, example + ". If the month comes first, the dates are wrong"
    return notes


def _text(v):
    if v is None:
        return ""
    d = _date(v)
    if d is not None and not isinstance(v, (int, float)):
        return d.strftime("%Y-%m-%d") if (d.hour, d.minute, d.second) == (0, 0, 0) else d.strftime("%Y-%m-%d %H:%M")
    if isinstance(v, float) and v == int(v) and abs(v) < 1e15:
        return str(int(v))
    return str(v).strip()


def _fmt(x):
    if x is None:
        return ""
    if isinstance(x, float):
        if math.isnan(x):
            return ""
        if x == int(x) and abs(x) < 1e15:
            return f"{int(x):,}"
        return f"{x:,.2f}" if abs(x) >= 1 else f"{x:.4g}"
    if isinstance(x, int):
        return f"{x:,}"
    return str(x)


def _col_type(values):
    vals = [v for v in values if v is not None and str(v).strip() != ""]
    if not vals:
        return "empty"
    n = sum(1 for v in vals[:2000] if _num(v) is not None)
    d = sum(1 for v in vals[:2000] if _date(v) is not None and not isinstance(v, (int, float)))
    k = len(vals[:2000])
    return "number" if n * 10 >= k * 8 else "date" if d * 10 >= k * 8 else "text"


# ------------------------------------------------------------------ columns and filters

def _norm(s):
    return re.sub(r"[\W_]+", "", str(s).lower(), flags=re.UNICODE)


def find_col(t: Table, name, what="column"):
    if name is None or str(name).strip() == "":
        raise ValueError(f"{what} is missing; columns: {', '.join(t.header)}")
    name = str(name).strip()
    for i, h in enumerate(t.header):
        if h.lower() == name.lower():
            return i
    def unique(hits):
        if len(hits) > 1:
            choices = ", ".join(t.header[i] for i in hits[:12])
            raise ValueError(f"ambiguous {what} {name!r}; choose an exact column: {choices}")
        return hits[0] if hits else None

    normalized = unique([i for i, h in enumerate(t.header) if _norm(h) == _norm(name)])
    if normalized is not None:
        return normalized
    # "Amount" for "Amount (USD)": the header without its bracketed part, or the only header
    # that starts with / contains the name
    bare = [_norm(re.sub(r"\(.*?\)|\[.*?\]", "", h)) for h in t.header]
    hits = [i for i, b in enumerate(bare) if b == _norm(name)]
    if hits:
        return unique(hits)
    for test in (lambda h: h.startswith(_norm(name)), lambda h: _norm(name) in h):
        hits = [i for i, h in enumerate(t.header) if _norm(name) and test(_norm(h))]
        if hits:
            return unique(hits)
    lower = [h.lower() for h in t.header]
    close = difflib.get_close_matches(name.lower(), lower, n=2, cutoff=0.75)
    if close:
        return unique([lower.index(h) for h in close])
    m = re.fullmatch(r"(?i)column\s*([a-z]{1,2}|\d+)", name)
    if m:
        g = m.group(1)
        idx = int(g) - 1 if g.isdigit() else (ord(g[-1].upper()) - 65 + (26 * (ord(g[0].upper()) - 64) if len(g) == 2 else 0))
        if 0 <= idx < len(t.header):
            return idx
    raise ValueError(f"no column {name!r}; columns are: {', '.join(t.header)}")


_OPS = [("is not empty", "notempty"), ("is empty", "empty"), ("not contains", "ncontains"),
        ("contains", "contains"), ("starts with", "starts"), (" not in ", "nin"), (" in ", "in"),
        (">=", ">="), ("<=", "<="), ("!=", "!="), ("<>", "!="), ("==", "="), ("=", "="), (">", ">"), ("<", "<")]


def parse_where(t: Table, where):
    """'Region = North and Amount > 1000' -> [(col, op, value)]."""
    if not where:
        return []
    if isinstance(where, list):
        parts = [str(p) for p in where]
    else:
        parts = re.split(r"(?i)\s+and\s+|;|&&", str(where))
    conds = []
    for part in parts:
        p = part.strip()
        if not p:
            continue
        if re.search(r"(?i)\s+or\s+", p) and not re.search(r"(?i)\s+in\s+", p):
            raise ValueError("'or' isn't supported in where; use 'Column in A, B' or call the tool twice")
        low = p.lower()
        names = {h.lower() for h in t.header}
        # The operator after the longest full column name, else the first one ('Amount in stock > 5'
        # has two); of those starting at the same place the longest ('>=' before '>').
        hits = []
        for text, op in _OPS:
            for m in re.finditer(re.escape(text), low):
                k = m.start()
                if k > 0:
                    named = low[:k].strip(" '\"`[]") in names
                    hits.append((not named, -k if named else k, -len(text), k, text, op))
        if not hits:
            raise ValueError(f"can't read the condition {p!r}; write it like 'Region = North' or 'Amount > 1000'")
        *_, k, text, op = min(hits)
        col = find_col(t, p[:k].strip().strip("'\"`[]"), "the column in where")
        val = p[k + len(text):].strip().strip("'\"`")
        conds.append((col, op, val))
    return conds


_ORDER = (">", "<", ">=", "<=")


def _date_span(val):
    """(start, end) of the year, month, day or minute a filter names; None if it isn't a date."""
    m = re.fullmatch(r"(\d{4})(?:[-/.](\d{1,2})(?:[-/.](\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?)?)?", val.strip())
    if not m:
        return None
    y, mo, d, hh, mi, ss = (int(g) if g else None for g in m.groups())
    try:
        start = _dt.datetime(y, mo or 1, d or 1, hh or 0, mi or 0, ss or 0)
        if mo is None:
            return start, _dt.datetime(y + 1, 1, 1)
        if d is None:
            return start, _dt.datetime(y + mo // 12, mo % 12 + 1, 1)
        return start, start + _dt.timedelta(**({"days": 1} if hh is None else {"minutes": 1} if ss is None
                                               else {"seconds": 1}))
    except (ValueError, OverflowError):
        return None


def _check_value(name, op, val, ctype):
    """Refuses a filter value that can't be compared, instead of quietly matching nothing."""
    if ctype == "number" and op in _ORDER and _number(val) is None:
        raise ValueError(f"{name} holds numbers, so compare it with a number, not {val!r}")
    if ctype == "date" and _date_span(val) is None and (
            op in _ORDER or op in ("=", "!=") and re.fullmatch(r"\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}", val)):
        raise ValueError(f"write dates for {name} as YYYY-MM-DD (or YYYY-MM, YYYY), not {val!r}")


def _number(val, eu=False):
    return _num(val, _numbers.typed(val, eu))


def _match(cell, op, val, ctype, number):
    s = _text(cell)
    if op == "empty":
        return s == ""
    if op == "notempty":
        return s != ""
    if op in ("in", "nin"):
        opts = {x.strip().strip("'\"").lower() for x in val.split(",")}
        return (s.lower() in opts) == (op == "in")
    if op == "contains":
        return val.lower() in s.lower()
    if op == "ncontains":
        return val.lower() not in s.lower()
    if op == "starts":
        return s.lower().startswith(val.lower())
    if op in _ORDER and s == "":
        return False                        # an empty cell is neither above nor below anything
    if ctype == "date":
        d, span = _date(cell), _date_span(val)
        if d is not None and span:          # '> 2026-03' is after March; '<= 2026-03-15' has all of that day
            lo, hi = span
            return {"=": lo <= d < hi, "!=": not lo <= d < hi, ">": d >= hi, "<": d < lo,
                    ">=": d >= lo, "<=": d < hi}[op]
    else:
        a, b = _num(cell), number
        if a is not None and b is not None:
            return {"=": a == b, "!=": a != b, ">": a > b, "<": a < b, ">=": a >= b, "<=": a <= b}[op]
    if ctype in ("number", "date") and op in _ORDER:
        return False                        # "n/a" in a number or date column
    sl, vl = s.lower(), val.lower()
    return {"=": sl == vl, "!=": sl != vl, ">": sl > vl, "<": sl < vl, ">=": sl >= vl, "<=": sl <= vl}[op]


def apply_where(t: Table, conds):
    if not conds:
        return t.rows
    types = {c: _col_type([r[c] for r in t.rows]) for c, _, _ in conds}
    tests = []
    for c, op, v in conds:
        _check_value(t.header[c], op, v, types[c])
        if c not in t.dots:  # the column's own numbers don't show what a dot means
            style = _numbers.Dots(t.header, t.rows, t.eu).column(c, v)
            if style[1] is not None:
                t.dots[c] = style
        tests.append((c, op, v, _number(v, t.dots.get(c, (False,))[0])))
    return [r for r in t.rows if all(_match(r[c], op, v, types[c], n) for c, op, v, n in tests)]


def _period(v, period):
    d = _date(v)
    if d is None:
        return _text(v) or "(empty)"
    if period == "day":
        return d.strftime("%Y-%m-%d")
    if period == "week":
        y, w, _ = d.isocalendar()
        return f"{y}-W{w:02d}"
    if period == "month":
        return d.strftime("%Y-%m")
    if period == "quarter":
        return f"{d.year}-Q{(d.month - 1) // 3 + 1}"
    return str(d.year)


def aggregate(values, func):
    if func == "count":
        return sum(1 for v in values if _text(v) != "")
    if func == "count_distinct":
        return len({_text(v).lower() for v in values if _text(v) != ""})
    nums = [x for x in (_num(v) for v in values) if x is not None]
    if not nums:
        return None
    if func == "sum":
        return math.fsum(nums)
    if func == "average":
        return math.fsum(nums) / len(nums)
    if func == "min":
        return min(nums)
    if func == "max":
        return max(nums)
    if func == "median":
        return statistics.median(nums)
    raise ValueError(f"function must be one of {', '.join(FUNCS)}")


def md_table(header, rows):
    esc = lambda s: str(s).replace("|", "\\|").replace("\n", " ")
    out = ["| " + " | ".join(esc(h) for h in header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(esc(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


# ------------------------------------------------------------------ operations

def _broken(rows, columns):
    """Names the cells of these columns that hold an Excel error or no result, or "" if there are none."""
    cells = [getattr(v, "at", "") for row in rows for c in columns - {None}
             if isinstance(v := row[c], str) and ("[formula result unavailable]" in v or "[Excel error]" in v)]
    if not cells:
        return ""
    at = " at " + ", ".join(cells[:8]) if cells[0] else ""
    return f"INCOMPLETE: unavailable formula result or Excel error{at}."


def analyze(args, ctx):
    op = str(args.get("operation") or "describe").lower().strip()
    if op in ("total", "top") and args.get("by"):  # small models ask for a total "by" a column
        op = "group"
    t = load_table(ctx, args.get("file"), args.get("sheet"),args.get("range"),int(args.get("header_rows",1)))
    if t.note.startswith("INCOMPLETE"):
        return t.note + " No complete result can be reported."
    conds = parse_where(t, args.get("where"))
    if any(_details.asked(x, t.totals) for _, op_, v in conds if op_ in ("=", "in", "contains", "starts")
           for x in (v.split(",") if op_ == "in" else [v])):
        t.rows, t.totals = t.every, []
    rows = apply_where(t, conds)
    limit = max(1, min(int(args.get("limit") or (20 if op != "rows" else 30)), 100))
    desc = str(args.get("order") or "desc").lower() != "asc"
    where_txt = f" where {args.get('where')}" if conds else ""
    head = f"{t.file}" + (f", sheet {t.sheet}" if t.sheet else "") + \
           f": {len(t.rows):,} rows" + (f", {len(rows):,} match{where_txt}" if conds else "")
    notes, read = [], [c for c, _, _ in conds]  # read: the columns this result comes from
    sort = None

    if op == "describe":
        read += range(len(t.header))
        out = []
        for i, h in enumerate(t.header):
            vals = [r[i] for r in rows]
            ct = _col_type(vals)
            filled = sum(1 for v in vals if _text(v) != "")
            if ct == "number":
                nums = [x for x in (_num(v) for v in vals) if x is not None]
                info = f"min {_fmt(min(nums))}, max {_fmt(max(nums))}, sum {_fmt(math.fsum(nums))}"
            elif ct == "date":
                ds = sorted(_text(v) for v in vals if _date(v) is not None)
                info = f"{ds[0]} to {ds[-1]}" if ds else ""
            else:
                distinct = {}
                for v in vals:
                    s = _text(v)
                    if s:
                        distinct[s] = distinct.get(s, 0) + 1
                top = sorted(distinct.items(), key=lambda x: -x[1])[:5]
                info = f"{len(distinct):,} different; most common: " + ", ".join(f"{k} ({n})" for k, n in top)
            out.append([h, ct, f"{filled:,}", info])
        sample = [[_text(c) for c in r] for r in rows[:3]]
        text = head + "\n\n" + md_table(["Column", "Type", "Filled", "Values"], out)
        if sample:
            text += "\n\nFirst rows:\n" + md_table(t.header, sample)
    elif op == "total":
        func = str(args.get("function") or "sum").lower()
        col = find_col(t, args.get("column")) if func != "count" or args.get("column") else None
        read.append(col)
        vals = [r[col] for r in rows] if col is not None else [1 for _ in rows]
        res = aggregate(vals, func) if col is not None else len(rows)
        label = f"{func} of {t.header[col]}" if col is not None else "number of rows"
        text = f"{head}\n\n{label}{where_txt}: **{_fmt(res) if res is not None else 'no numbers in that column'}**"
        if col is not None and func not in ("count", "count_distinct"):
            used = sum(1 for v in vals if _num(v) is not None)
            if used < len(vals):
                notes.append(f"{len(vals) - used:,} rows had no number in {t.header[col]} and were skipped")
    elif op == "group":
        func = str(args.get("function") or "sum").lower()
        by = find_col(t, args.get("by"), "by")
        period = str(args.get("period") or "").lower() or None
        if period and period not in PERIODS:
            raise ValueError(f"period must be one of {', '.join(PERIODS)}")
        if period and rows and not any(_date(r[by]) for r in rows):
            raise ValueError(f"{t.header[by]} holds no dates, so it can't be grouped by {period}")
        col = find_col(t, args.get("column")) if args.get("column") else None
        if col is None and func not in ("count",):
            raise ValueError(f"column is missing: which column to {func}? Columns: {', '.join(t.header)}")
        across = find_col(t, args.get("across"), "across") if args.get("across") else None
        read += [by, col, across]
        if col is not None and func not in ("count", "count_distinct"):
            skipped = sum(1 for r in rows if _num(r[col]) is None)
            if skipped:
                notes.append(f"{skipped:,} rows had no number in {t.header[col]} and were skipped")
        key = (lambda r: _period(r[by], period)) if period else (lambda r: _text(r[by]) or "(empty)")
        groups = {}
        for r in rows:
            k = key(r)
            groups.setdefault(k, []).append(r)
        if across is None:
            res = [(k, aggregate([r[col] for r in g] if col is not None else [1] * len(g), func), len(g))
                   for k, g in groups.items()]
            if period:
                res.sort(key=lambda x: x[0], reverse=False if not args.get("order") else desc)
            else:
                res.sort(key=lambda x: (x[1] is None, -(x[1] or 0) if desc else (x[1] or 0)))
            shown = res[:limit] if not period else res[-limit:] if len(res) > limit and not args.get("order") else res[:limit]
            vname = f"{func} of {t.header[col]}" if col is not None else "rows"
            text = head + "\n\n" + md_table([t.header[by] + (f" ({period})" if period else ""), vname, "rows"],
                                            [[k, _fmt(v), f"{n:,}"] for k, v, n in shown])
            if len(res) > len(shown):
                notes.append(f"showing {len(shown)} of {len(res):,} groups")
            if func in ("sum", "count"):
                total = aggregate([r[col] for r in rows] if col is not None else [1] * len(rows), func)
                text += f"\n\nAll groups together: {_fmt(total)}"
        else:
            cols = sorted({_text(r[across]) or "(empty)" for r in rows})
            if len(cols) > 12:
                raise ValueError(f"{t.header[across]} has {len(cols)} different values; pivot needs 12 or fewer")
            body = []
            for k, g in groups.items():
                cells = []
                for c in cols:
                    sub = [r for r in g if (_text(r[across]) or "(empty)") == c]
                    v = aggregate([r[col] for r in sub] if col is not None else [1] * len(sub), func) if sub else None
                    cells.append(v)
                tot = aggregate([r[col] for r in g] if col is not None else [1] * len(g), func)
                body.append((k, cells, tot))
            body.sort(key=lambda x: x[0] if period else (-(x[2] or 0) if desc else (x[2] or 0)))
            shown = body[:limit]
            text = head + "\n\n" + md_table([t.header[by]] + cols + ["All"],
                                            [[k] + [_fmt(v) for v in cells] + [_fmt(tot)] for k, cells, tot in shown])
            text += f"\n\n(values: {func} of {t.header[col] if col is not None else 'rows'})"
            if len(body) > len(shown):
                notes.append(f"showing {len(shown)} of {len(body):,} rows of the pivot")
    elif op in ("top", "rows"):
        cols = [find_col(t, c) for c in (args.get("columns") or [])] or list(range(len(t.header)))[:8]
        sel = rows
        if op == "top" or args.get("column"):
            col = sort = find_col(t, args.get("column"), "column to sort by")
            if col not in cols:
                cols = [col] + cols[:7]
            ct = _col_type([r[col] for r in rows])
            if ct == "number":
                sel = sorted([r for r in rows if _num(r[col]) is not None], key=lambda r: _num(r[col]), reverse=desc)
            else:
                sel = sorted(rows, key=lambda r: _text(r[col]).lower(), reverse=desc)
        read += cols
        shown = sel[:limit]
        text = head + "\n\n" + md_table([t.header[c] for c in cols], [[_fmt(_num(r[c])) if isinstance(r[c], (int, float)) else _text(r[c]) for c in cols] for r in shown])
        if len(sel) > len(shown):
            notes.append(f"showing {len(shown)} of {len(sel):,} rows")
        if len(t.header) > len(cols) and not args.get("columns"):
            notes.append("more columns: " + ", ".join(h for i, h in enumerate(t.header) if i not in cols))
    else:
        raise ValueError("operation must be describe, total, group, top or rows")
    # A list shows such cells as they are, but a calculation can't leave them out quietly.
    bad = _broken(t.rows, {c for c, _, _ in conds}) or _broken(rows, {sort} if op in ("top", "rows") else set(read))
    if bad:
        if op != "describe":
            return bad + " Recalculate in Excel or narrow the range. No complete result can be reported."
        notes.append(bad.rstrip("."))
    if t.totals:
        notes.append(_details.note(t.totals, t.header).replace("Left", "left", 1))
    unclear = list(dict.fromkeys(t.dots[c][1] for c in read if c in t.dots and t.dots[c][1]))
    if unclear:
        more = f"; {len(unclear) - 3} more columns are like this" if len(unclear) > 3 else ""
        notes.append("tell the user that " + "; ".join(unclear[:3]) + more)
    if args.get("range"):
        text+="\nRange: "+args["range"]
    if t.note:
        text=t.note+"\n"+text
    if not notes and re.fullmatch(r"(?:Only the table in rows \S+ was read)?(?:; )?(?:other sheets: .*)?", t.note, re.S):
        text+="\nServer computed over the selected rows. Check exact scope before reporting."
    if notes:
        text += "\nNote: " + "; ".join(notes) + "."
    return text


NAME = "analyze_table"
DESCRIPTION = ("Analyze selected rows from an Excel or CSV file the user attached: totals, averages, counts, "
               "min/max, group-by (also by month or year), pivots, top N and filtered rows. Use it for any "
               "number taken from an attached spreadsheet instead of adding up rows yourself. "
               "operation: describe (columns and types: start here if unsure of column names), total, group, "
               "top, rows.")
PARAMETERS = {"type": "object", "properties": {
    "operation": {"type": "string", "enum": ["describe", "total", "group", "top", "rows"]},
    "range":{"type":"string","description":"A1 rectangle with headers, e.g. B4:E99"},
    "header_rows":{"type":"integer","minimum":1,"maximum":3},
    "column": {"type": "string", "description": "Column to calculate on (or to sort by for top)"},
    "function": {"type": "string", "enum": list(FUNCS), "description": "Default sum"},
    "by": {"type": "string", "description": "group: the column to group by"},
    "period": {"type": "string", "enum": list(PERIODS), "description": "group: when 'by' is a date column"},
    "across": {"type": "string", "description": "group: second column for a pivot table (optional)"},
    "where": {"type": "string", "description": "Optional filter, e.g. Region = North and Amount > 1000; "
                                               "also contains, in (A, B), is empty"},
    "order": {"type": "string", "enum": ["desc", "asc"]},
    "limit": {"type": "integer", "description": "Rows or groups to show, default 20"},
    "columns": {"type": "array", "items": {"type": "string"}, "description": "rows/top: columns to show"},
    "file": {"type": "string", "description": "File name, if several are attached"},
    "sheet": {"type": "string", "description": "Sheet name; default the first"}},
    "required": ["operation"]}
TIMEOUT = 60
MAX_OUTPUT = 8000


def run(args, ctx):
    return analyze(args, ctx)
