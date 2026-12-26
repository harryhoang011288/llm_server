"""The results of formulas in an Excel file. openpyxl saves formulas without them, and then a phone, a mail preview or
Excel's Protected View shows empty cells in an edited workbook. So a copy keeps each result whose inputs stay the same and
gets new ones for sums and ordinary arithmetic. Excel calculates all of them again when it opens the file."""
import re
from bisect import bisect_left, insort
from datetime import date, time, timedelta
from functools import lru_cache

from . import _xlsx

_RELATION = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
LAST = 1048576  # the last row of a sheet
# A cell or an area in a formula, or a text in quotes, which holds none.
REF = re.compile(r'''"[^"]*"|(?<![\w.$!'])(?P<sheet>(?:'(?:[^']|'')+'|[^\W\d][\w.]*)!)?'''
                 r'''(?P<col>\$?[A-Za-z]{1,3})(?P<fix>\$?)(?P<row>[1-9]\d*)'''
                 r'''(?::(?P<col2>\$?[A-Za-z]{1,3})(?P<fix2>\$?)(?P<row2>[1-9]\d*))?(?![\w(!.])''')
_COLUMNS = re.compile(r'''(?<![\w.$!'])(?P<sheet>(?:'(?:[^']|'')+'|[^\W\d][\w.]*)!)?'''
                      r'''(?P<col>\$?[A-Za-z]{1,3}):(?P<col2>\$?[A-Za-z]{1,3})(?![\w(!.$])''')
_NAME = re.compile(r"(?<![\w.!'])[^\W\d][\w.]*(?![\w.(!'])")
_ANYWHERE = re.compile(r"\b(?:INDIRECT|OFFSET)\(|\$?\b\d+:\$?\d+\b", re.I)
_TOKEN = re.compile(rf'''\s*(?:(?P<text>"(?:[^"]|"")*")|(?P<ref>{REF.pattern.partition("|")[2].replace("?P<", "?P<t_")}|'''
                    rf'''{_COLUMNS.pattern.replace("?P<", "?P<c_")})|(?P<number>\d+(?:\.\d*)?(?:[eE][-+]?\d+)?|\.\d+)|'''
                    r'''(?P<name>[A-Za-z][A-Za-z.]*)(?=\()|(?P<sign><=|>=|<>|[-+*/(),%=<>]))''')
# The order of the rows does not matter to these.
_UNORDERED = frozenset("SUM AVERAGE MIN MAX COUNT COUNTA COUNTBLANK SUMIF SUMIFS COUNTIF COUNTIFS AVERAGEIF AVERAGEIFS MAXIFS "
                       "MINIFS MEDIAN SUBTOTAL SUMPRODUCT RANK LARGE SMALL STDEV VAR IF IFERROR AND OR NOT ROUND ABS INT".split())


class Unknown(ValueError):
    """A formula beyond sums and ordinary arithmetic, or one of its inputs."""


def sheet_name(prefix, own):
    """'My Sheet'! -> My Sheet"""
    return prefix[:-1].strip("'").replace("''", "'") if prefix else own


@lru_cache(4096)
def _number(column):
    from openpyxl.utils import column_index_from_string
    return column_index_from_string(column.strip("$"))


def _area(m, own):
    """(sheet, first column, last column, first row, last row) of a match of REF or _COLUMNS"""
    group = m.groupdict()
    top, left, right = int(group.get("row") or 1), _number(m["col"]), _number(m["col2"] or m["col"])
    return sheet_name(m["sheet"], own).casefold(), left, right, top, int(group.get("row2") or group.get("row") or LAST)


def _saved(parts):
    """((sheet, row, column), (type, text)) of the formulas that have a result, as the file writes it"""
    from openpyxl.utils.cell import coordinate_to_tuple
    paths = {r.get("Id"): r.get("Target") for r in _xlsx.xml(parts["xl/_rels/workbook.xml.rels"])}
    for sheet in _xlsx.xml(parts["xl/workbook.xml"]).iter(_xlsx.MAIN + "sheet"):
        path = paths.get(sheet.get(_RELATION), "")
        raw = parts.get(path.lstrip("/") if path.startswith("/") else "xl/" + path)
        for cell in _xlsx.xml(raw).iter(_xlsx.MAIN + "c") if raw else ():
            value, kind = cell.findtext(_xlsx.MAIN + "v"), cell.get("t", "n")
            if cell.find(_xlsx.MAIN + "f") is not None and cell.get("r") and (value or kind == "str"):
                yield (sheet.get("name"), *coordinate_to_tuple(cell.get("r"))), (kind, value or "")


def _kept(value):
    """A result as a file writes it"""
    if type(value) is bool:
        return "b", str(int(value))
    return ("str", value) if isinstance(value, str) else ("n", f"{float(value):.15g}")


class Results:
    """The results of the formulas in a workbook while it changes. Tell it before rows go or move, and after new values."""

    def __init__(self, book, parts):
        self.book = book
        formulas = self._formulas()
        self.known = {at: result for at, result in _saved(parts) if at in formulas}

    def _formulas(self):
        return {(ws.title, r, c): cell.value for ws in self.book.worksheets for (r, c), cell in ws._cells.items()
                if cell.data_type == "f" and isinstance(cell.value, str)}

    def set(self, ws, cell, value):
        self.known[ws.title, cell.row, cell.column] = _kept(value)

    def forget(self, ws, cells):
        """Drop the results that depend on these (row, column), directly or through other formulas."""
        stale = {}
        for r, c in cells:
            stale.setdefault((ws.title.casefold(), c), []).append(r)
        for rows in stale.values():
            rows.sort()
        names = {name.casefold(): text.attr_text for names in (self.book.defined_names, *(
            sheet.defined_names for sheet in self.book.worksheets)) for name, text in names.items()}
        waiting = {at: self._uses(text, at[0], names) for at, text in sorted(self._formulas().items()) if at in self.known}
        found = bool(stale)
        while found:    # one round follows a chain of formulas down a column
            found = False
            for at, areas in list(waiting.items()):
                if areas is None or any(title == sheet and left <= c <= right and
                                        (i := bisect_left(rows, top)) < len(rows) and rows[i] <= bottom
                                        for sheet, left, right, top, bottom in areas for (title, c), rows in stale.items()):
                    del waiting[at], self.known[at]
                    insort(stale.setdefault((at[0].casefold(), at[2]), []), at[1])
                    found = True

    @staticmethod
    def _uses(text, own, names):
        """The areas that a formula reads, or None if they can be anywhere."""
        areas, todo = [], [text]
        for text in todo:
            areas += [_area(m, own) for m in REF.finditer(text) if m["row"]]
            rest = REF.sub(" ", text)
            areas += [_area(m, own) for m in _COLUMNS.finditer(rest)]
            rest = _COLUMNS.sub(" ", rest)
            words = {w.casefold() for w in _NAME.findall(rest)} - {"true", "false"}
            if _ANYWHERE.search(rest) or not words <= names.keys() or len(todo) > 20:
                return None
            todo += [names[w] for w in words]
        return areas

    def shuffle(self, ws, first, last):
        """The rows first to last get another order: a formula such as INDEX over them can show something else."""
        for (title, r, c), text in self._formulas().items():
            if (title, r, c) in self.known and any(
                    sheet == ws.title.casefold() and top < bottom and top <= last and bottom >= first
                    for sheet, _, _, top, bottom in self._uses(text, title, {}) or ()) and not (
                    set(re.findall(r"([A-Z][A-Z.\d]*)\(", REF.sub(" ", text.upper()))) <= _UNORDERED):
                del self.known[title, r, c]
                self.forget(self.book[title], [(r, c)])

    def move(self, ws, place):
        """`place(row, column)`: the new row of a cell, None if it is gone. Call this before the cells move."""
        moved = {}
        for (title, r, c), result in self.known.items():
            new = place(r, c) if title == ws.title else r
            if new and (new == r or "ROW(" not in ws._cells[r, c].value.upper()):
                moved[title, new, c] = result
        self.known = moved

    def rename(self, old, new):
        self.known = {(new if title == old else title, r, c): result for (title, r, c), result in self.known.items()}

    def _calculate(self):
        """Find the results that are missing, as far as possible."""
        formulas = self._formulas()
        cells = _Cells(self.book, self.known, formulas)
        for at in formulas:
            if at not in self.known:
                try:
                    cells.get(*at)
                except (Unknown, ArithmeticError, RecursionError):
                    cells.open.clear()

    def sheets(self):
        """[{cell: (type, text)} for each worksheet], also for new formulas"""
        from openpyxl.utils import get_column_letter
        self._calculate()
        found = {ws.title: {} for ws in self.book.worksheets}
        for (title, r, c), result in self.known.items():
            found[title][f"{get_column_letter(c)}{r}"] = result
        return list(found.values())

    def rows(self, ws):
        """The rows of a sheet as Excel shows them, with formulas as their results, like _mcp_tables.saved_rows."""
        from openpyxl.utils.datetime import from_excel
        from ._mcp_tables import Day, values
        from .analyze_table import Broken
        self._calculate()
        shown = {}
        for (r, c), cell in ws._cells.items():
            value = cell.value
            if cell.data_type == "f":
                kind, text = self.known.get((ws.title, r, c), ("", ""))
                if not kind:
                    value = Broken(_xlsx.UNKNOWN)
                    value.at = cell.coordinate
                else:
                    value = text == "1" if kind == "b" else text if kind != "n" else float(text)
                    if kind == "n":
                        value = from_excel(value, self.book.epoch) if cell.is_date else int(value) if value.is_integer() else value
            if isinstance(value, (date, time, timedelta)):
                day = Day(*values([value]))
                day.value, day.format = value, cell.number_format
                value = day
            elif isinstance(value, list):   # a text with several fonts
                value = str(value)
            if value not in (None, ""):
                shown[r, c] = value
        height, width = max((r for r, _ in shown), default=0), max((c for _, c in shown), default=0)
        return [[shown.get((r, c)) for c in range(1, width + 1)] for r in range(1, height + 1)]


class _Cells:
    """The values of a workbook's cells. A formula without a result is calculated."""

    def __init__(self, book, known, formulas):
        self.sheets = {ws.title.casefold(): ws for ws in book.worksheets}
        self.epoch, self.known, self.formulas = book.epoch, known, formulas
        self.open, self.budget = set(), 2_000_000

    def get(self, title, r, c):
        from openpyxl.utils.datetime import to_excel
        ws = self.sheets.get(title.casefold())
        self.budget -= 1
        if ws is None or self.budget < 0:
            raise Unknown(title)
        at = ws.title, r, c
        if at in self.formulas:
            if at not in self.known:
                if at in self.open:
                    raise Unknown("a circle")
                self.open.add(at)
                self.known[at] = _kept(_Formula(self, *at).result())
                self.open.discard(at)
            kind, text = self.known[at]
            if kind == "e":
                raise Unknown(text)
            return float(text) if kind == "n" else text == "1" if kind == "b" else text
        cell = ws._cells.get((r, c))
        v = cell.value if cell is not None else None
        if v is not None and cell.data_type in ("e", "f"):
            raise Unknown(str(v))
        if isinstance(v, (date, time, timedelta)):
            return to_excel(v, self.epoch)
        return v if v is None or type(v) in (int, float, bool) else str(v)


class _Formula:
    """Numbers, cells, + - * / %, comparisons, IF, ROUND, ABS, ROW and the usual sums. All else is Unknown."""

    def __init__(self, cells, title, r, c):
        self.cells, self.title, self.row, text = cells, title, r, cells.formulas[title, r, c][1:].rstrip()
        self.tokens, at = [], 0
        while at < len(text):
            m = _TOKEN.match(text, at)
            if not m:
                raise Unknown(text[at:])
            kind = next(k for k in ("text", "ref", "number", "name", "sign") if m[k] is not None)
            self.tokens.append((kind, m[kind]))
            at = m.end()

    def result(self):
        found = self.compared()
        if self.tokens:
            raise Unknown(self.tokens[0][1])
        return 0 if found is None else found

    def next(self, *signs):
        if self.tokens and self.tokens[0][0] == "sign" and self.tokens[0][1] in signs:
            return self.tokens.pop(0)[1]

    def expect(self, sign):
        if not self.next(sign):
            raise Unknown(sign)

    @staticmethod
    def number(v):
        if v is None:
            return 0
        if type(v) not in (int, float):
            raise Unknown("text in a calculation")
        return v

    def compared(self):
        left = self.sum()
        while sign := self.next("=", "<>", "<", ">", "<=", ">="):
            right = self.sum()
            if isinstance(left, str) or isinstance(right, str):     # an empty cell equals ""
                left, right = ("" if v is None else v for v in (left, right))
                if not (isinstance(left, str) and isinstance(right, str)):
                    if sign not in ("=", "<>"):
                        raise Unknown("text and a number")
                    left = sign == "<>"
                    continue
                left, right = left.casefold(), right.casefold()
            else:
                left, right = (0 if v is None else v for v in (left, right))
            left = {"=": left == right, "<>": left != right, "<": left < right, ">": left > right,
                    "<=": left <= right, ">=": left >= right}[sign]
        return left

    def sum(self):
        left = self.product()
        while sign := self.next("+", "-"):
            right = self.number(self.product())
            left = self.number(left) + (right if sign == "+" else -right)
        return left

    def product(self):
        left = self.part()
        while sign := self.next("*", "/"):
            left, right = self.number(left), self.number(self.part())
            left = left * right if sign == "*" else left / right
        return left

    def part(self):
        if sign := self.next("-", "+"):
            n = self.number(self.part())
            return -n if sign == "-" else n
        if self.next("("):
            v = self.compared()
            self.expect(")")
        elif not self.tokens or self.tokens[0][0] == "sign":
            raise Unknown("the end")
        else:
            kind, text = self.tokens.pop(0)
            if kind == "name":
                v = self.function(text.upper())
            elif kind == "ref":
                area = self.area(text)
                if len(area) > 1:
                    raise Unknown("an area")
                v = area[0]
            else:
                v = text[1:-1].replace('""', '"') if kind == "text" else float(text)
        while self.next("%"):
            v = self.number(v) / 100
        return v

    def area(self, text):
        title, left, right, top, bottom = _area(REF.fullmatch(text) or _COLUMNS.fullmatch(text), self.title)
        if title not in self.cells.sheets:
            raise Unknown(title)
        if bottom == LAST:
            bottom = self.cells.sheets[title].max_row
        return [self.cells.get(title, r, c) for r in range(top, bottom + 1) for c in range(left, right + 1)]

    def function(self, name):
        self.expect("(")
        if name in ("SUM", "AVERAGE", "MIN", "MAX", "COUNT"):
            numbers = []
            while True:
                if len(self.tokens) > 1 and self.tokens[0][0] == "ref" and self.tokens[1][1] in (",", ")"):
                    # Texts and empty cells of an area do not count.
                    numbers += [v for v in self.area(self.tokens.pop(0)[1]) if type(v) in (int, float)]
                else:
                    numbers.append(self.number(self.compared()))
                if not self.next(","):
                    break
            self.expect(")")
            if name == "AVERAGE":
                return sum(numbers) / len(numbers)
            return {"SUM": sum, "COUNT": len, "MIN": lambda n: min(n, default=0), "MAX": lambda n: max(n, default=0)}[name](numbers)
        if name == "IF":
            test = self.compared()
            branches = [self.branch()]
            if self.tokens and self.tokens[0][1] == ",":
                branches.append(self.branch())
            self.expect(")")
            if test is not None and type(test) not in (bool, int, float):
                raise Unknown("no comparison")
            if not test and len(branches) == 1:
                return False
            rest, self.tokens = self.tokens, branches[0 if test else 1]
            v = self.result()
            self.tokens = rest
            return v
        if name == "ROW" and self.next(")"):
            return self.row
        if name not in ("ROUND", "ABS"):
            raise Unknown(name)
        v = self.number(self.compared())
        if name == "ROUND":
            self.expect(",")
            digits = int(self.number(self.compared()))
            v = (1 if v > 0 else -1) * int(abs(v) * 10 ** digits + 0.5 + 1e-9) / 10 ** digits     # Excel rounds 2.5 to 3
        self.expect(")")
        return abs(v) if name == "ABS" else v

    def branch(self):
        """The tokens of one side of an IF. Only the side that applies is calculated."""
        self.expect(",")
        depth, taken = 0, []
        while self.tokens and (depth or self.tokens[0] not in (("sign", ","), ("sign", ")"))):
            token = self.tokens.pop(0)
            depth += (token == ("sign", "(")) - (token == ("sign", ")"))
            taken.append(token)
        return taken
