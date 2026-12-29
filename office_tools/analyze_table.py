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

from llmserver.raw_files import MAX_FILE_BYTES, MAX_FILE_MB, check_zip, decode_text
from office_tools import _area, _dates, _details, _numbers, _question, _xlsx
from office_tools._accents import composed_office
from office_tools._order import groups as same_names, letters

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
        self.days = {}  # column of dates written as text -> (the day comes first, note)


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
            out.append((name, composed_office(data) if _ext(name) in ("xlsx", "xlsm") else data, None))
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


# The note the server puts under the first rows of a big spreadsheet it kept for this tool.
_PREVIEW_NOTE = re.compile(r"^\.\.\. \((at least )?[\d,]+ more rows not shown here")
PREVIEW_ONLY = ("the original file is no longer kept and the chat holds only the first rows of this sheet, "
                "so results cover those rows only; attach the file again for the whole sheet")


def _sheets(name, data, text, area=None, selected=None):
    """[(sheet name, rows, note)] from a file's bytes or its extracted text."""
    ext = _ext(name)
    if data is not None:
        if len(data) > MAX_FILE_BYTES:
            raise ValueError(f"{name} is larger than {MAX_FILE_MB} MB")
        if ext in ("xlsx", "xlsm"):
            import openpyxl
            check_zip(name, data)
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
                    flags=_xlsx.markers(wb._archive,ws._worksheet_path)
                    ws.reset_dimensions()
                    rows,problems,every=[],[],[]
                    gap=ambiguous=False
                    cached=0
                    for i,record in enumerate(ws.iter_rows(**bounds),1):
                        cells+=len(record)
                        if i>MAX_ROWS+1 or cells>MAX_CELLS:
                            raise ValueError("Table exceeds analysis limits")
                        row=[]
                        for cell in record:
                            coord=getattr(cell,"coordinate",None)
                            mark=flags.get(coord)
                            if mark and (mark!=_xlsx.CACHED or cell.value is None):
                                problems.append(coord)
                                row.append(mark if mark!=_xlsx.CACHED else _xlsx.UNKNOWN)
                            else:
                                cached+=bool(mark)
                                row.append(_xlsx.displayed(cell))
                        every.append(row)
                        if any(v is not None and str(v).strip() for v in row):
                            if gap and len(rows)>1 and sum(v not in ("",None) for v in row)>=2:
                                ambiguous=True
                            gap=False
                            rows.append(row)
                        elif rows:
                            gap=True
                    note="Saved formula values may be stale. Verify in Excel." if cached else ""
                    if not area and ambiguous:      # titles above the table, or a second table
                        found=_area.area(every,_xlsx.merged(wb._archive.read(ws._worksheet_path)))
                        if found.top and found.rows and "" not in found.names and not found.note:
                            rows=[found.names]+[[every[i][c] if c<len(every[i]) else None for c in found.columns] for i in found.rows]
                            ambiguous=False
                    if not area and ambiguous:
                        note="INCOMPLETE: separated tables. Select one explicit range."
                    if problems:
                        note="INCOMPLETE: unavailable formula result or Excel error at "+", ".join(problems[:8])+". Recalculate in Excel or narrow the range."
                    out.append((ws.title,rows,note))
            finally:
                wb.close()
            return out
        rows, eu = _rows_from_csv(decode_text(data))
        return [("", rows, "eu" if eu else "")]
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
                    rows.append(line.split("\t"))
            out.append((title.strip(), rows, note))
        return out
    lines = text.split("\n")
    preview = bool(lines) and _PREVIEW_NOTE.match(lines[-1])
    rows, eu = _rows_from_csv("\n".join(lines[:-1]) if preview else text)
    return [("", rows, ";".join(x for x in ("eu" if eu else "", PREVIEW_ONLY if preview else "") if x))]


def _header(rows):
    """Index of the header row: the first row in the top 10 with mostly text cells."""
    for i, row in enumerate(rows[:10]):
        vals = [v for v in row if v is not None and str(v).strip() != ""]
        if vals and sum(1 for v in vals if isinstance(v, str) and _num(v) is None) * 2 >= len(vals) \
                and len(vals) >= max(1, len([v for v in (rows[i + 1] if i + 1 < len(rows) else []) if v not in (None, "")]) // 2):
            return i
    return 0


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
    if any(isinstance(v,str) and ("[formula result unavailable]" in v or "[Excel error]" in v) for r in data for v in r):
        note="INCOMPLETE: missing calculation or Excel error. "+note
    if len([sh for sh in sheets if len(sh[1])>1])>1 and not sheet:
        raise ValueError("Multiple worksheets with data. Specify sheet.")
    dots, styles = _numbers.Dots(header, data, hint), {}
    days, written = _dates.Order(header, data), {}
    for i in range(width):
        strs = [r[i].strip() for r in data
                if isinstance(r[i], str) and r[i].strip()]
        if not strs:
            continue
        if re.fullmatch(r"(?i)(id|code|phone|sku|mã|sđt|mst|tax id|.*[ _]id|mã .*)",header[i]) or any(re.fullmatch(r"0[0-9]+|[0-9]{16,}",v) for v in strs):
            for r in data:
                if r[i] is not None:
                    r[i]=Identifier(str(r[i]))
            continue
        if style := _written_dates(data, i, strs, days):
            written[i] = style
        else:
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
    t.days = written
    return t


# ------------------------------------------------------------------ values

_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?")


class Identifier(str):
    pass


class Written(_dt.datetime):
    """A date that the file holds as text, such as 5/1/2026."""
    text = ""


def _written_dates(rows, i, texts, days):
    """Turn a column of dates like 5/1/2026 into real ones. Returns how it writes them, None if it holds something else."""
    for some in texts[:50], texts:  # most columns hold something else, which a few cells show
        if sum(_dates.read(v) is not None or _dates.read(v, False) is not None for v in some) * 10 < len(some) * (8 if some is texts else 5):
            return None
    day_first, note = days.column(i)
    if day_first is None:
        return None
    for r in rows:
        if isinstance(r[i], str) and (d := _dates.read(r[i], day_first)):
            text, r[i] = r[i], Written(d.year, d.month, d.day, d.hour, d.minute, d.second)
            r[i].text = text.strip()
    return day_first, note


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
    t, neg, pct = _numbers.parts(v)
    x = _numbers.plain(t, eu) if t else None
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


def _mistyped(name, header):
    """Whether one can be the other with a typing mistake. The column 2025 isn't 2026, and Order ID no Order date."""
    ours, theirs = (re.findall(r"[^\W\d_]+|\d+", re.sub(r"(?<=[^\W\d_A-Z])(?=[A-Z])", " ", text)) for text in (name, header))
    if [w for w in ours if w.isdigit()] != [w for w in theirs if w.isdigit()]:
        return False
    return len(ours) != len(theirs) or all(difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio() >= .6 for a, b in zip(ours, theirs))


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
    close = [h for h in difflib.get_close_matches(name.lower(), lower, n=6, cutoff=0.75) if _mistyped(name, t.header[lower.index(h)])][:2]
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


_NOT = {"=": "!=", "in": "nin", "contains": "ncontains", "empty": "notempty", ">": "<=", "<": ">="}
_NOT |= {b: a for a, b in _NOT.items()}
_QUOTED = r"""(?<![\w'"])(?:'(?:[^']|'')*'|"[^"]*")(?!\w)"""


_BETWEEN = re.compile(r"(?<![\w.])(\[[^\]]+\]|(?!(?:and|or)\b)[\w.]+(?: (?!(?:and|or)\b)[\w.]+)*?)\s+between\s+(.+?)\s+and\s+(.+?)(?=\s+and\s|;|$)", re.I)


def _tidied(where):
    """The forms of SQL that models use, written like the ones that a filter knows."""
    where = re.sub(r"(?i)(?:\bis\s+not|(?:!=|<>))\s+null\b", " is not empty", where)
    where = re.sub(r"(?i)(?:\bis|=)\s+null\b", " is empty", where)
    where = re.sub(r"(?i)\bnot\s+like\s+N?'%([^%_']+)%'", r"not contains '\1'", where)
    where = re.sub(r"(?i)\blike\s+N?'%([^%_']+)%'", r"contains '\1'", where)
    where = re.sub(r"(?i)\blike\s+N?'([^%_']+)%'", r"starts with '\1'", where)
    for m in [*_BETWEEN.finditer(_masked(where))][::-1]:        # not the one in 'between 5 and 6'
        name, low, high = (where[slice(*m.span(n))] for n in (1, 2, 3))
        where = f"{where[:m.start()]}{name} >= {low} and {name} <= {high}{where[m.end():]}"
    return where


_EITHER = re.compile(r"(?i)(?:(?<=\()|^)\s*([^\s()=<>!\x02]+|\[[^\]]+\])\s*=\s*(?:\x02+|[^\s()]+)(?:\s+or\s+\1\s*=\s*(?:\x02+|[^\s()]+))+\s*(?=\)|$)")


def _masked(where):
    return re.sub(_QUOTED, lambda m: "\x02" * len(m[0]), where)


def ungrouped(where):
    """(Status = 'Paid') and (Total > 5) -> Status = 'Paid' and Total > 5. The conditions all have to hold, so brackets around
    them say nothing. Those of a list, of a name or behind a quotation mark stay."""
    where = re.sub(r"(?i)^\s*where\s+(?=\S+\s*[=<>!(])", "", re.sub(rf"{_QUOTED}|(?<![\w'])N(?=')", lambda m: "" if m[0] == "N" else m[0], where))      # N'Huế'
    for m in [*_EITHER.finditer(_masked(where))][::-1]:     # Status = 'Paid' or Status = 'Open' -> Status in ('Paid', 'Open')
        either = where[m.start():m.end()]
        values = [either[slice(*v.span(1))] for v in re.finditer(r"=\s*(\x02+|[^\s()]+)", _masked(either))]
        where = f"{where[:m.start()]}{either[slice(*(m.start(1) - m.start(), m.end(1) - m.start()))]} in ({', '.join(values)}){where[m.end():]}"
    masked = _masked(where)
    opened, gone = [], set()
    for i, c in enumerate(masked):
        if c == "(":
            opened.append((i, re.search(r"(?i)(?:^|\(|;|&&|\b(?:and|or|not))\s*$", masked[:i])))
        elif c == ")" and opened:
            start, before = opened.pop()
            if before:
                if re.search(r"(?i)\bnot\s*$", before[0]) and re.search(r"(?i)\s(?:and|or)\s", masked[start:i]):
                    raise ValueError("not (... and ...) isn't supported in where; write the conditions that hold")
                gone |= {start, i}
    return "".join(" " if i in gone else c for i, c in enumerate(where)).strip() if gone else where


def parse_where(t: Table, where):
    """'Region = North and Amount > 1000' -> [(col, op, value)]."""
    if not where:
        return []
    if isinstance(where, list):
        parts = [_tidied(ungrouped(str(p))) for p in where]
    else:
        whole, parts, start = _tidied(ungrouped(str(where))), [], 0
        for m in re.finditer(r"(?i)\s+and\s+|;|&&", _masked(whole)):       # not the one in 'Smith and Sons'
            parts.append(whole[start:m.start()])
            start = m.end()
        parts.append(whole[start:])
    conds = []
    for part in parts:
        p = part.strip()
        if not p:
            continue
        if re.search(r"(?i)\s+or\s+", _masked(p)) and not re.search(r"(?i)\s+in\s+", p):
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
            raise ValueError(f"can't read the condition {p!r}; write it like 'Region = North' or 'Amount > 1000', and a name with 'and' in it in quotation marks")
        *_, k, text, op = min(hits)
        name = p[:k].strip()
        if (negated := re.match(r"(?i)not\s+(?=\S)", name)) and name.strip("'\"`[]").lower() not in names:      # not Status = 'Paid'
            if op not in _NOT:
                raise ValueError(f"can't read the condition {p!r}; write it without not")
            name, op = name[negated.end():], _NOT[op]
        col = find_col(t, name.strip("'\"`[]"), "the column in where")
        val = p[k + len(text):].strip()
        val = val if op in ("in", "nin") else val[1:-1].replace("''", "'") if re.fullmatch(r"'(?:[^']|'')*'", val) else val.strip("'\"`")
        conds.append((col, op, val))
    return conds


def listed(val):
    """The values of in ('Smith, John', 'An'), in A, B and in [5, 7]. A comma between quotation marks belongs to the name."""
    val = val[1:-1] if val[:1] + val[-1:] in ("()", "[]") else val
    found = [m[1].strip() for m in re.finditer(rf"\s*({_QUOTED}|[^,]+)", val) if m[1].strip()]
    return [v[1:-1].replace("''", "'") if re.fullmatch(_QUOTED, v) else v.strip("'\"") for v in found]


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
    if ctype == "text" and op in _ORDER and re.match(r"\d{4}[-/.]\d", val) and _date_span(val):
        raise ValueError(f"{name} can't be compared with {val!r}: it holds other text than dates, or some of its dates "
                         "have the day first and others the month. Tell the user")


def _number(val, eu=False):
    return _num(val, _numbers.typed(val, eu))


def _match(cell, op, val, ctype, number):
    s = _text(cell)
    seen = (s, cell.text) if isinstance(cell, Written) else (s,)  # '/2026' finds 5/1/2026 as well
    if op == "empty":
        return s == ""
    if op == "notempty":
        return s != ""
    if op == "contains":
        return any(val.lower() in x.lower() for x in seen)
    if op == "ncontains":
        return not any(val.lower() in x.lower() for x in seen)
    if op == "starts":
        return any(x.lower().startswith(val.lower()) for x in seen)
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
    sl, vl = (" ".join(x.lower().split()) for x in (s, val))
    return {"=": sl == vl, "!=": sl != vl, ">": sl > vl, "<": sl < vl, ">=": sl >= vl, "<=": sl <= vl}[op]


def _tests(t: Table, conds, types):
    """What to compare each cell with: [(column, operator, value, the value as a number)]. For a list, the value is a test for each of its values."""
    tests = []
    for c, op, v in conds:
        if op in ("in", "nin"):
            tests.append((c, op, _tests(t, [(c, "=", one) for one in listed(v)], types), None))
            continue
        if c in t.days and op not in ("contains", "ncontains", "starts"):
            v = _dates.iso(v, t.days[c][0])  # a date in the request is written like the file's
        _check_value(t.header[c], op, v, types[c])
        if c not in t.dots:  # the column's own numbers don't show what a dot means
            style = _numbers.Dots(t.header, t.rows, t.eu).column(c, v)
            if style[1] is not None:
                t.dots[c] = style
        tests.append((c, op, v, _number(v, t.dots.get(c, (False,))[0])))
    return tests


def apply_where(t: Table, conds):
    if not conds:
        return t.rows
    types = {c: _col_type([r[c] for r in t.rows]) for c, _, _ in conds}

    def hit(row, test):
        c, op, v, n = test
        return any(hit(row, one) for one in v) == (op == "in") if op in ("in", "nin") else _match(row[c], op, v, types[c], n)
    tests = _tests(t, conds, types)
    return [r for r in t.rows if all(hit(r, test) for test in tests)]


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
        return len(set(same_names([_text(v) for v in values if _text(v) != ""])))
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

def _best_of(question, t, rows, args):
    """What to add up the rows for, when the call asks for the single largest ones but the question for the best product or
    month. None if it's about the rows themselves."""
    if args.get("by"):
        extreme = args.get("function") in ("min", "max") and args.get("column") and _best_of(question, t, rows, {**args, "by": None})
        return dict(by=args["by"], function="sum" if extreme else args.get("function") or "sum")
    column = find_col(t, args.get("column"), "column to sort by")
    if _question.rows(question) or _question.rate(t.header[column]) or _col_type([r[column] for r in rows]) != "number":
        return None
    kinds = {i: _col_type([r[i] for r in rows]) for i in range(len(t.header)) if i != column}
    names = [[h] if kinds.get(i, "number") != "number" else [] for i, h in enumerate(t.header)]
    found, period = _question.which(question, names), _question.period(question)
    if found is None and period:
        found = next((i for i, kind in kinds.items() if kind == "date"), None)
    if found is None:
        return None
    period = period if kinds[found] == "date" else None
    groups = {_period(r[found], period) for r in rows} if period else set(same_names([_text(r[found]) for r in rows]))
    if len(groups) < len(rows):       # Otherwise every row is a product of its own
        return dict(by=t.header[found], period=period, function=_question.added(args.get("function")))


class Computed(str):
    """Keep typed values for local checks without rounding or parsing untrusted Markdown."""


def analyze(args, ctx):
    computed = records = None
    op = str(args.get("operation") or "describe").lower().strip()
    t = load_table(ctx, args.get("file"), args.get("sheet"),args.get("range"),int(args.get("header_rows",1)))
    if t.note.startswith("INCOMPLETE"):
        return t.note + " No complete result can be reported."
    conds = parse_where(t, args.get("where"))
    data, totals = _details.split(t.rows, lambda _, v: None if isinstance(v, (bool, _dt.date)) else _num(v))
    if totals and not any(_details.asked(v, totals) for _, _, val in conds for v in (val if isinstance(val, (list, tuple)) else [val])):
        t.rows, t.note = data, "; ".join(filter(None, (_details.note(totals, t.header), t.note)))
    rows = apply_where(t, conds)
    limit = max(1, min(int(args.get("limit") or (20 if op != "rows" else 30)), 100))
    where_txt = f" where {args.get('where')}" if conds else ""
    head = f"{t.file}" + (f", sheet {t.sheet}" if t.sheet else "") + \
           f": {len(t.rows):,} rows" + (f", {len(rows):,} match{where_txt}" if conds else "")
    notes, read = [], [c for c, _, _ in conds]  # read: the columns this result comes from
    question = _question.last(ctx)
    if op == "group" and args.get("function") in ("min", "max") and args.get("by") and _best_of(question, t, rows, args)["function"] == "sum":
        args = {**args, "function": "sum"}
        notes.append(f"added up for each {args['by']}, because the question asks which one had the most or the least")
    if op == "top" and (grouping := _best_of(question, t, rows, args)):
        op, args = "group", {**args, **grouping}
        notes.append(f"added up for each {args.get('period') or args['by']}. For single rows, use operation rows with this column")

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
        if func == "sum" and col is not None and t.header[col] == args.get("column"):
            computed = res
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
        col = find_col(t, args.get("column")) if args.get("column") else None
        if col is None and func not in ("count",):
            raise ValueError(f"column is missing: which column to {func}? Columns: {', '.join(t.header)}")
        across = find_col(t, args.get("across"), "across") if args.get("across") else None
        read += [by, col, across]
        if col is not None and func not in ("count", "count_distinct"):
            skipped = sum(1 for r in rows if _num(r[col]) is None)
            if skipped:
                notes.append(f"{skipped:,} rows had no number in {t.header[col]} and were skipped")
        groups = {}
        for r, k in zip(rows, [_period(r[by], period) for r in rows] if period else same_names([_text(r[by]) for r in rows])):
            groups.setdefault(k, []).append(r)
        if across is None:
            res = [(k, aggregate([r[col] for r in g] if col is not None else [1] * len(g), func), len(g))
                   for k, g in groups.items()]
            _, shown, more = _question.arrange(res, question, args, period)
            notes += more
            vname = f"{func} of {t.header[col]}" if col is not None else "rows"
            text = head + "\n\n" + md_table([t.header[by] + (f" ({period})" if period else ""), vname, "rows"],
                                            [[k, _fmt(v), f"{n:,}"] for k, v, n in shown])
            if (func == "sum" and t.header[col] == args.get("column") and t.header[by] == args.get("by")
                    and all(str(row[by]).strip() == _text(row[by]) for row in rows)):
                computed = [(k, v) for k, v, _ in shown]
            if len(res) > len(shown):
                notes.append(f"showing {len(shown)} of {len(res):,} groups")
            if func in ("sum", "count"):
                total = aggregate([r[col] for r in rows] if col is not None else [1] * len(rows), func)
                text += f"\n\nAll groups together: {_fmt(total)}"
        else:
            side = dict(zip(map(id, rows), same_names([_text(r[across]) for r in rows])))
            cols = sorted(set(side.values()), key=letters)
            if len(cols) > 12:
                raise ValueError(f"{t.header[across]} has {len(cols)} different values; pivot needs 12 or fewer")
            body = []
            for k, g in groups.items():
                cells = []
                for c in cols:
                    sub = [r for r in g if side[id(r)] == c]
                    v = aggregate([r[col] for r in sub] if col is not None else [1] * len(sub), func) if sub else None
                    cells.append(v)
                tot = aggregate([r[col] for r in g] if col is not None else [1] * len(g), func)
                body.append((k, cells, tot))
            _, shown, more = _question.arrange([(k, tot, cells) for k, cells, tot in body], question, args, period)
            notes += more
            text = head + "\n\n" + md_table([t.header[by]] + cols + ["All"],
                                            [[k] + [_fmt(v) for v in cells] + [_fmt(tot)] for k, tot, cells in shown])
            text += f"\n\n(values: {func} of {t.header[col] if col is not None else 'rows'})"
            if len(body) > len(shown):
                notes.append(f"showing {len(shown)} of {len(body):,} rows of the pivot")
    elif op in ("top", "rows"):
        cols = [find_col(t, c) for c in (args.get("columns") or [])] or list(range(len(t.header)))[:8]
        sel = rows
        if op == "top" or args.get("column"):
            col = find_col(t, args.get("column"), "column to sort by")
            if col not in cols:
                cols = [col] + cols[:7]
            ct = _col_type([r[col] for r in rows])
            desc = _question.ranked(question, args.get("order"), args.get("limit"), time=ct == "date")
            if ct == "number":
                sel = sorted([r for r in rows if _num(r[col]) is not None], key=lambda r: _num(r[col]), reverse=desc)
            else:
                sel = sorted(rows, key=lambda r: letters(_text(r[col])), reverse=desc)
        read += cols
        shown = sel[:limit]
        text = head + "\n\n" + md_table([t.header[c] for c in cols], [[_fmt(_num(r[c])) if isinstance(r[c], (int, float)) else _text(r[c]) for c in cols] for r in shown])
        if (op == "rows" and len(rows) == len(cols) == 1 and args.get("columns") == [t.header[cols[0]]]):
            computed = _num(shown[0][cols[0]])
        if (op == "top" and ct == "number" and len(rows) == len(sel) and len(cols) == 2 and not notes
                and t.header[col] == args.get("column") and args.get("columns") == [t.header[cols[1]]]
                and desc and (len(sel) <= limit or _num(sel[limit][col]) != _num(sel[limit - 1][col]))):
            computed = [str(row[cols[1]]).strip() if isinstance(row[cols[1]], str) else _text(row[cols[1]])
                        for row in shown]
        if op == "rows" and conds and not rows:
            notes.append("No matching record was found. The file row count is not a matching value")
        # Bind complete typed rows separately from scalar lookups. Do not parse rounded Markdown.
        if (op == "rows" and not args.get("column") and len(t.header) > 1 and args.get("columns") == t.header
                and len(shown) == len(rows) and rows and all(op_ in ("=", "!=") for _, op_, _ in conds)
                and all(isinstance(row[c], str) and (row[c].strip().casefold() == val.casefold()) == (op_ == "=")
                        for c, op_, val in conds for row in rows)):
            records = [dict(zip(t.header, row)) for row in shown]
        if len(sel) > len(shown):
            notes.append(f"showing {len(shown)} of {len(sel):,} rows")
        if len(t.header) > len(cols) and not args.get("columns"):
            notes.append("more columns: " + ", ".join(h for i, h in enumerate(t.header) if i not in cols))
    else:
        raise ValueError("operation must be describe, total, group, top or rows")
    unclear = list(dict.fromkeys(style[c][1] for c in read for style in (t.dots, t.days) if c in style and style[c][1]))
    if unclear:
        more = f"; {len(unclear) - 3} more columns are like this" if len(unclear) > 3 else ""
        notes.append("tell the user that " + "; ".join(unclear[:3]) + more)
    if args.get("range"):
        text+="\nRange: "+args["range"]
    if t.note:
        text=t.note+"\n"+text
    if not notes and (not t.note or t.note.startswith("other sheets:")):
        text+="\nServer computed over the selected rows. Check exact scope before reporting."
    if notes:
        text += "\nNote: " + "; ".join(notes) + "."
    if (records and not t.note and not unclear and not notes and t.file == args.get("file")
            and t.sheet == (args.get("sheet") or "")):
        result = Computed(text)
        result.arguments, result.records = args, records
        return result
    if (computed is not None and not t.note and not unclear and (not notes or op == "top")
            and all(op_ == "=" and all(str(row[c]).strip().casefold() == str(val).casefold() for row in rows)
                    for c, op_, val in conds)
            and t.file == args.get("file") and t.sheet == (args.get("sheet") or "")):
        result = Computed(text)
        result.arguments, result.values = args, computed
        return result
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
