"""What query_database does (sql_tool.py): figures and rows from the live tables of a SQL Server.

The model fills in a form like the one of analyze_table and never writes SQL. The SELECT is put together here, from names
that the database itself gave and with every value as a quoted parameter. So neither the model nor a text inside a table can
make it do anything but read the tables that an admin picked."""
import datetime as dt
import re
import unicodedata
from collections import Counter
from contextlib import suppress
from decimal import Decimal
from types import SimpleNamespace

from office_tools import _numbers
from office_tools._tables import MAX_CELLS, create
from office_tools.analyze_table import _date_span, md_table, parse_where

from . import state as shared
from .sql_server import MOST, SHOWN, Source, folded, people, quoted, short_names

IN_FILE = 50_000          # rows in an Excel file
SAMPLE = 500              # rows and values looked at for examples
ACROSS = 12
CELL, LONG = 200, 4000    # characters of a text in the chat, and in a file
YES_NO = {**dict.fromkeys(("1", "yes", "true", "y", "có", "đúng", "rồi"), 1), **dict.fromkeys(("0", "no", "false", "n", "không", "sai", "chưa"), 0)}
# "Order date between 2026-01-01 and 2026-01-31"
BETWEEN = re.compile(r"(?<![\w.])(\[[^\]]+\]|(?!(?:and|or)\b)[\w.]+(?: (?!(?:and|or)\b)[\w.]+)*?)\s+between\s+(.+?)\s+and\s+(.+?)(?=\s+and\s|;|$)", re.I)
# Whole numbers that name something are written without separators: 2026, not 2,026.
NAMES = re.compile(r"(?:(?<![^\W_])|(?<=[a-z])(?=[A-Z]))(?:id|no|nr|code|year|zip|phone|ma|so|nam|mã|số|năm)(?![^\W\d_])", re.I)
# Where a new line starts in a statement that a person reads, but not inside 'a text' or [a name]
CLAUSE = re.compile(r"'(?:[^']|'')*'|\[(?:[^\]]|\]\])*\]|\s(FROM|(?:LEFT |INNER )?JOIN|WHERE|GROUP BY|ORDER BY)\b")
TONES = "\u0300\u0301\u0303\u0309\u0323"


def legacy(text):
    """The text as Windows' old Vietnamese code page has it: ộ is there an ô and a separate mark."""
    out = []
    for c in unicodedata.normalize("NFC", text):
        try:
            c.encode("cp1258")
        except UnicodeEncodeError:
            parts = unicodedata.normalize("NFD", c)
            tone = "".join(p for p in parts if p in TONES)
            c = unicodedata.normalize("NFC", "".join(p for p in parts if p not in TONES)) + tone
        out.append(c)
    return "".join(out)


def tidy(where):
    """Writes the forms of SQL that models use like the ones that a filter knows."""
    where = re.sub(r"'(?:[^']|'')*'", lambda m: re.sub(r"(?i)\s+(and|or)\s+", "\x01\\1\x01", m[0]), where)  # 'Smith and Sons'
    where = re.sub(r"(?i)\bis\s+not\s+null\b", "is not empty", where)
    where = re.sub(r"(?i)\bis\s+null\b", "is empty", where)
    where = re.sub(r"(?i)\bnot\s+like\s+N?'%([^%_']+)%'", r"not contains '\1'", where)
    where = re.sub(r"(?i)\blike\s+N?'%([^%_']+)%'", r"contains '\1'", where)
    where = re.sub(r"(?i)\blike\s+N?'([^%_']+)%'", r"starts with '\1'", where)
    return BETWEEN.sub(r"\1 >= \2 and \1 <= \3", where)


INNER = re.compile(r"""(?is)(?<![\w.\[\]"])(?!not\b)[\w.\[\]"]+\s+in\s*\(\s*select\s+(?:distinct\s+)?[\w.\[\]"]+\s+from\s+([\w.\[\]"]+)\s+where\s+"""
                   r"""((?:'[^']*'|"[^"]*"|[^()'"])+)\)""")


def linked(where):
    """CustomerId in (select CustomerId from Customers where City = 'Huế') -> Customers.City = 'Huế'."""
    def direct(m):
        table = m[1].rpartition(".")[2].strip('[]"')
        parts = re.split(r"(?i)\s+and\s+(?=[\w.\[\]]+\s*(?:[=<>!]|(?:in|is|like|contains|starts|between)\b))", m[2].strip())
        return " and ".join(f"{table}." + re.sub(rf"(?i)^{re.escape(table)}\.", "", p) for p in parts)
    return INNER.sub(direct, where)


def unjoined(where, tables):
    """Without the likes of HoaDon.MaKH = KhachHang.MaKH, from a query that somebody pasted: how the tables are linked is known."""
    known = {f"{name}.{c.name}".casefold() for t in tables for name in (t.name, t.id) for c in t.columns}

    def drop(m):
        return "" if {re.sub(r"[\[\]]", "", side).casefold() for side in (m[1], m[2])} <= known else m[0]
    return re.sub(r"(?i)^(?:\s*and\b)+\s*|(?:\s+and)+\s*$|\band\s+(?=and\b)", "",
                  JOIN.sub(drop, re.sub(r"(?i)(?<!\S)1\s*=\s*1(?=\s+and\b|\s*$)", "", where)))


def cleaned(value):
    """A value of a filter: without control characters, which would cut the statement short."""
    text = value.replace("\x01", " ").replace("''", "'").strip()
    return unicodedata.normalize("NFC", "".join(c for c in text if unicodedata.category(c) != "Cc"))


def number(text, name):
    bare = _numbers.bare(text)
    if _numbers.UNCLEAR.fullmatch(bare):
        raise ValueError(f"{text} for {name} can be read in two ways. Write {bare.replace('.', '')} or {float(bare):g}")
    found = None if "%" in text else _numbers.number(text, not _numbers.ENGLISH.fullmatch(bare))
    if found is None:
        raise ValueError(f"{name} holds numbers, so compare it with a plain number, not {text!r}")
    return found


def quarter(value):
    """The first moment of 2026-Q2 or quý 2/2026, and that of the next quarter. None for anything else."""
    text = folded(value)
    m = re.fullmatch(r"(?P<y>\d{4})[ /.-]*(?:q|quy|quarter) ?(?P<q>[1-4])", text) or re.fullmatch(r"(?:q|quy|quarter) ?(?P<q>[1-4])[ /.-]*(?P<y>\d{4})", text)
    if not m or not 1 <= (year := int(m["y"])) < 9999:
        return None
    n = int(m["q"])
    return dt.datetime(year, 3 * n - 2, 1), dt.datetime(year + n // 4, 3 * n % 12 + 1, 1)


EXCEL = re.compile(r"\b(?:excel|xlsx)\b", re.I)
COUNTED = {"count", "count(*)", "rows", "row", "number", "all", "1"}        # what models write in column to count rows
JOIN = re.compile(r"((?:\[?\w+\]?\.){1,2}\[?\w+\]?)\s*=\s*((?:\[?\w+\]?\.){1,2}\[?\w+\]?)(?=\s+and\b|\s*$)", re.I)
MEASURE = re.compile(r"\s*(?:sum|avg|average|count|min|max)\s*\((.*)\)\s*", re.I)      # Sum(TongTien) for a column
OWED = re.compile(r"\b(?:overdue|past due|late (?:bills?|invoices?|payments?|payers?)|owed?|owing|outstanding|quá hạn|trễ hạn|nợ|công nợ)\b", re.I)


def vietnamese(typed):
    """Whether somebody writes in Vietnamese, and not in English about Nguyễn Văn An."""
    last = (typed.strip().splitlines() or [""])[-1]
    return bool(_numbers.VIETNAMESE.search(typed)) and not re.search(r"\b(?:the|what|which|who|when|how|show|is|are|was|did|and|of|for|by|from|with)\b", last, re.I)


class Select:
    """One SELECT over a table and the linked tables that it needs."""

    def __init__(self, source):
        self.source, self.aliases, self.joins, self.where, self.params = source, {(): "t0"}, [], [], []

    def column(self, i):
        path, column = self.source.fields[i]
        for n in range(1, len(path) + 1):
            if path[:n] not in self.aliases:
                link, alias = path[n-1], f"t{len(self.aliases)}"
                self.joins.append(f" LEFT JOIN {self.table(self.source.by_id[link.table])} AS {alias}"
                                  f" ON {alias}.{quoted(link.key)}={self.aliases[path[:n-1]]}.{quoted(link.column)}")
                self.aliases[path[:n]] = alias
        return f"{self.aliases[path]}.{quoted(column.name)}"

    @staticmethod
    def table(t):
        return f"{quoted(t.schema)}.{quoted(t.name)}"

    def value(self, i):
        """The column for comparing, sorting and grouping."""
        c, sql = self.source.fields[i].column, self.column(i)
        if c.type == "datetimeoffset":
            return f"CAST({sql} AS datetime2(0))"  # the clock of the place it was written at
        if c.type == "time":
            return f"CONVERT(nvarchar(8),{sql},108)"
        if c.type == "uniqueidentifier":
            return f"CAST({sql} AS nvarchar(36))"
        return f"CAST({sql} AS nvarchar(max))" if c.type in ("text", "ntext", "xml") else sql

    def shown(self, i):
        c, sql = self.source.fields[i].column, self.value(i)
        if c.kind != "text":
            return sql
        # SQL Server knows each column's code page, so it makes the Unicode text.
        return f"CAST(LEFT({sql},{LONG}) AS nvarchar({LONG}))" if c.long else f"CAST({sql} AS nvarchar({LONG}))"

    def body(self):
        return (f" FROM {self.table(self.source.table)} AS t0" + "".join(self.joins)
                + (" WHERE " + " AND ".join(self.where) if self.where else ""))

    def one(self):
        """1 for each row. It names a column, because a login that may read only some of them can't count rows without one."""
        return f"CASE WHEN {self.column(0)} IS NULL THEN 1 ELSE 1 END"

    def param(self, value):
        self.params.append(value)
        return "%s"

    def add(self, i, op, value):
        """A condition of the filter."""
        name, kind, sql = self.source.header[i], self.source.fields[i].column.kind, self.value(i)
        value = cleaned(value)
        if op in ("empty", "notempty"):
            blank = f"({sql} IS NULL OR {sql}=N'')" if kind == "text" else f"{sql} IS NULL"
            self.where.append(blank if op == "empty" else f"NOT ({blank})")
        elif op in ("contains", "ncontains", "starts"):
            text = sql if kind == "text" else f"CONVERT(nvarchar(100),{sql},121)" if kind == "date" else f"CAST({sql} AS nvarchar(100))"
            likes = []
            for form in dict.fromkeys((value, legacy(value))):
                pattern = re.sub(r"([\\%_\[])", r"\\\1", form)
                likes.append(f"{text} LIKE {self.param(('' if op == 'starts' else '%') + pattern + '%')} ESCAPE N'\\'")
            some = f"({' OR '.join(likes)})"
            self.where.append(f"({text} IS NULL OR NOT {some})" if op == "ncontains" else some)
        elif op in ("in", "nin"):
            listed = value[1:-1] if value[:1] + value[-1:] in ("()", "[]") else value
            options = [v.strip().strip("'\"") for v in re.findall(r"'[^']*'|\"[^\"]*\"|[^,]+", listed)]
            some = "(" + " OR ".join(self.equal(name, kind, sql, v) for v in options if v) + ")"
            if some == "()":
                raise ValueError(f"list the values for {name}, like in (A, B)")
            self.where.append(f"({sql} IS NULL OR NOT {some})" if op == "nin" else some)
        elif op == "!=":
            self.where.append(f"({sql} IS NULL OR NOT {self.equal(name, kind, sql, value)})")
        elif op == "=":
            self.where.append(self.equal(name, kind, sql, value))
        elif kind == "date":
            low, high = self.span(name, value)
            # '> 2026-03' is after March, and '<= 2026-03-15' has all of that day.
            self.where.append(f"{sql} {'>=' if op in ('>', '>=') else '<'} {self.moment(high if op in ('>', '<=') else low)}")
        elif kind == "yes/no":
            raise ValueError(f"{name} is yes or no, so use = yes or = no")
        else:
            self.where.append(f"{sql} {op} {self.param(number(value, name) if kind == 'number' else value)}")

    def moment(self, when):
        return f"CAST({self.param(when.isoformat(timespec='seconds'))} AS datetime2(0))"

    @staticmethod
    def span(name, value):
        found = quarter(value) or _date_span(value)
        if not found:
            raise ValueError(f"write dates for {name} as YYYY-MM-DD, or YYYY-MM for a month, YYYY-Q1 for a quarter or YYYY for a year, not {value!r}. "
                             f"One column can't be compared with another. Today is {dt.date.today()}")
        return found

    def equal(self, name, kind, sql, value):
        if kind == "date":
            low, high = self.span(name, value)
            return f"({sql} >= {self.moment(low)} AND {sql} < {self.moment(high)})"
        if kind == "yes/no":
            if value.casefold() not in YES_NO:
                raise ValueError(f"{name} is yes or no, not {value!r}")
            return f"{sql}={YES_NO[value.casefold()]}"
        if kind == "number":
            return f"{sql}={self.param(number(value, name))}"
        return "(" + " OR ".join(f"{sql}={self.param(form)}" for form in dict.fromkeys((value, legacy(value)))) + ")"

    def measure(self, func, i):
        """(what to put in the inner SELECT as v, the function over it)"""
        if i is None or func == "count":
            return (self.one() if i is None else self.value(i)), "COUNT_BIG(v)"
        c, name, sql = self.source.fields[i].column, self.source.header[i], self.value(i)
        if func == "count_distinct":
            return sql, "COUNT_BIG(DISTINCT v)"
        if func in ("sum", "average"):
            if c.kind != "number":
                raise ValueError(f"{name} holds {'dates' if c.kind == 'date' else 'text'}, so there is no {func} of it")
            if c.type.endswith("int"):  # whole numbers would overflow, and lose the decimals of an average
                sql = f"CAST({sql} AS decimal(38,4))"
            return sql, "SUM(v)" if func == "sum" else "AVG(v)"
        return (f"CAST({sql} AS int)" if c.kind == "yes/no" else self.shown(i)), f"{func.upper()}(v)"

    def period(self, i, period):
        if not period:
            return self.shown(i)
        sql = self.value(i)
        if self.source.fields[i].column.kind != "date":
            raise ValueError(f"{self.source.header[i]} isn't a date, so leave period out")
        return {"day": f"CONVERT(char(10),{sql},126)", "month": f"CONVERT(char(7),{sql},126)", "year": f"CONVERT(char(4),{sql},126)",
                "quarter": f"CASE WHEN {sql} IS NOT NULL THEN CONCAT(YEAR({sql}),'-Q',DATEPART(quarter,{sql})) END",
                "week": f"CASE WHEN {sql} IS NOT NULL THEN CONCAT(YEAR(DATEADD(day,26-DATEPART(iso_week,{sql}),{sql})),'-W',"
                        f"RIGHT(CONCAT('0',DATEPART(iso_week,{sql})),2)) END"}[period]


# ------------------------------------------------------------------ what the model reads
def text_of(value, column=None, limit=CELL):
    if value is None:
        return ""
    if isinstance(value, bool) or column and column.kind == "yes/no":
        return "yes" if value else "no"
    if hasattr(value, "strftime"):
        clock = hasattr(value, "hour") and (value.hour, value.minute, value.second) != (0, 0, 0)
        return value.strftime("%Y-%m-%d %H:%M" if clock else "%Y-%m-%d")
    if isinstance(value, (int, float, Decimal)):
        if isinstance(value, int) and (abs(value) < 10_000 or column and (column.key or NAMES.search(column.name))):
            return str(value)
        text = f"{value:,.4f}" if isinstance(value, Decimal) else f"{value:,}" if isinstance(value, int) else f"{value:,.4f}" if abs(value) >= .01 else f"{value:.4g}"
        return text.rstrip("0").rstrip(".") if "." in text and "e" not in text else text
    text = unicodedata.normalize("NFC", str(value))
    return text if len(text) <= limit else text[:limit] + "…"


def cell_of(value, column=None):
    """The value for a cell of an Excel file."""
    if isinstance(value, bool) or isinstance(value, (int, float, Decimal)) and column and column.kind == "yes/no":
        return "yes" if value else "no"
    if isinstance(value, str):
        return "".join(c for c in unicodedata.normalize("NFC", value) if c in "\n\t" or unicodedata.category(c) != "Cc")
    return value


class Lookup:
    """One call of the tool."""

    def __init__(self, db, tables, args, ctx):
        self.db, self.args, self.ctx, self.notes, self.careful, self.meant = db, args, ctx, [], "", None
        self.dots = vietnamese(getattr(ctx, "typed_text", ""))
        if m := MEASURE.fullmatch(str(args.get("across") or "")):
            args = {**args, "across": None, "column": args.get("column") or m[1]}
        if m := MEASURE.fullmatch(str(args.get("column") or "")):
            args = {**args, "column": m[1]}
        if args.get("across") and args["across"] == args.get("by"):
            args = {**args, "across": None}
        self.args = args
        if args["operation"] in ("top", "total") and args.get("by") not in (None, ""):     # the best products, not the largest line of a bill
            self.args = args = {**args, "operation": "group"}
        self.source = source = Source(pick(tables, args.get("table")), tables)
        self.select = Select(source)
        self.conditions = []
        if where := self.whole(unjoined(linked(str(args.get("where") or "").strip()), tables)):
            try:
                self.conditions = parse_where(source, tidy(source.plain(where)))
            except ValueError as exc:
                raise ValueError(str(exc).replace("ambiguous", "unclear")) from None
            for condition in self.conditions:
                self.select.add(*condition)
        self.where = f" where {where}" if self.conditions else ""
        if args["operation"] == "group" and args.get("by") in (None, ""):
            self.args = args = {**args, "by": self.grouping(args)}
        if args.get("across") and args.get("column") in (None, "", "*"):
            with suppress(ValueError):      # side by side are Paid and Unpaid, not a hundred amounts
                if self.amounts([source.find(args["across"])]):
                    self.args = args = {**args, "column": args["across"], "across": None}
        if args.get("function") == "count" and folded(str(args.get("column") or "")) in COUNTED - {folded(h) for h in source.header}:
            self.args = args = {**args, "column": None}
        if args["operation"] in ("total", "group") and args.get("column") in (None, "", "*"):
            self.args = {**args, "column": self.amount(args)}
        if args["operation"] in ("total", "top", "rows") and args.get("period"):
            dates = self.dates()
            if dates and dates[0] not in {c[0] for c in self.conditions}:       # "this year" must not become every year
                raise ValueError(f'period is for group only. For one year or month, put it in where, such as "{self.source.header[dates[0]]} = {dt.date.today().year}"')
        self.limit = max(1, min(int(args.get("limit") or SHOWN), MOST))
        self.file = bool(args.get("excel"))
        self.descending = args.get("order") != "asc"

    def whole(self, where):
        """A filter that is only a year, a month or a quarter is about the date of the table."""
        own = [i for i in self.source.own() if self.source.fields[i].column.kind == "date"]
        return f"[{self.source.header[own[0]]}] = {where}" if own and (quarter(where) or _date_span(where)) else where

    def dates(self):
        """The columns of the filter that hold dates, and then those of the table."""
        fields = self.source.fields
        return [i for i in (*(c[0] for c in self.conditions), *self.source.own()) if fields[i].column.kind == "date"]

    def grouping(self, args):
        """The column to group by, when the model left it out: a date for a period, otherwise the first of columns."""
        if args.get("period") and (found := self.dates()):
            return self.source.header[found[0]]
        for name in args.get("columns") or ():
            with suppress(ValueError):
                column = self.source.fields[i := self.source.find(name)].column
                if column.kind != "number" or column.key:
                    return self.source.header[i]
        raise ValueError(f"by is missing: the column to group by. Columns: {', '.join(self.source.header[:40])}")

    def amounts(self, found):
        return [i for i in found if self.source.fields[i].column.kind == "number" and not self.source.fields[i].column.key]

    def amount(self, args):
        """The column to add up, when the model gave it under columns or not at all. None to count rows."""
        func, source, named = args.get("function"), self.source, []
        for name in args.get("columns") or ():
            with suppress(ValueError):
                named.append(source.find(name))
        groups = [source.find(args[k]) for k in ("by", "across") if args.get(k)]
        named, amounts = [i for i in named if i not in groups], self.amounts
        if func in ("min", "max", "count_distinct") and named:
            return source.header[named[0]]
        if amounts(named) and func != "count":
            return source.header[amounts(named)[0]]
        if func not in ("sum", "average"):
            return None
        own = amounts(source.own())
        if len(own) == 1:
            return source.header[own[0]]
        if own:
            raise ValueError(f'name the amount in column, such as "column": "{source.header[own[0]]}". Amounts: ' + ", ".join(source.header[i] for i in own[:20]))
        raise ValueError(f"{source.name} has no amounts to add up. Tables: " + ", ".join(short_names(source.by_id.values()).values()))

    def label(self, i):
        """What a group is called: a number that stands for a row comes with that row's name, as in Lê Thu Hà (2)."""
        shown, name = self.select.shown(i), self.source.name_of(i)
        if name is None:
            return shown, None
        text = self.select.shown(name)
        return f"CASE WHEN {text} IS NULL THEN CAST({shown} AS nvarchar(100)) ELSE CONCAT({text},N' (',{shown},N')') END", name

    def column(self, key, what=None):
        return self.source.find(self.args[key], what or key) if self.args.get(key) not in (None, "", "*") else None

    def rows(self, sql, params=None):
        return self.db.rows(sql, self.select.params if params is None else params)

    def told(self, sql):
        """The rows that the answer rests on. In SQL mode the page shows the statement, a clause to a line."""
        if getattr(self.ctx, "database_only", False):
            self.ctx.statements.append(CLAUSE.sub(lambda m: "\n" + m[1] if m[1] else m[0], self.db.written(sql, self.select.params))[:6000])
        return self.rows(sql)

    def other_value(self):
        """Asked without accents about "can tho", the 4B once looked for Đà Nẵng. Says so when the question names another value."""
        typed = getattr(self.ctx, "typed_text", "")
        words, last = (re.sub(r"\W+", " ", f" {folded(t)} ") for t in (typed, (typed.strip().splitlines() or [""])[-1]))
        for i, op, value in self.conditions:
            values = self.source.fields[i].column.values
            if op == "=" and f" {folded(cleaned(value))} " not in words and folded(cleaned(value)) in {folded(v) for v in values}:
                if meant := [v for v in values if f" {folded(v)} " in last]:
                    self.notes.append(f"the question names {' and '.join(meant)}, not {cleaned(value)}. Ask again with that in where")

    def file_hint(self):
        """The 4B wrote a table of 40 rows into make_file itself, which took it more than ten minutes."""
        last = (getattr(self.ctx, "typed_text", "").strip().splitlines() or [""])[-1]
        if not self.file and self.args["operation"] in ("group", "top", "rows") and EXCEL.search(last):
            self.notes.append("for the Excel file, make this call again with excel: true. It saves every row, so don't use make_file")

    def run(self):
        if self.owed and self.args["operation"] == "total" and (i := self.status()) is not None:
            # A figure for each status in place of one: small models gave the number of all bills, although told that most are paid.
            own = self.amounts(self.source.own())
            amount = {"column": self.source.header[own[0]], "function": "sum"} if len(own) == 1 and not self.args.get("column") and not self.args.get("function") else {}
            self.args = {**self.args, **amount, "operation": "group", "by": self.source.header[i], "across": None, "period": None}
            self.careful = f"One row for each {self.source.header[i]}. What is paid isn't overdue or owed: answer only with the row for what is not paid."
        text = dict(describe=self.describe, total=self.total, group=self.group, top=self.top, rows=self.listed)[self.args["operation"]]()
        if self.meant:      # Can Tho is written Cần Thơ
            return Lookup(self.db, list(self.source.by_id.values()), {**self.args, "where": self.meant}, self.ctx).run()
        self.file_hint()
        self.other_value()
        if self.careful:        # without the number of all rows
            text = f"{self.source.name}{self.where}\n{self.careful}\n" + text.partition("\n")[2].partition("\n\nAll groups together")[0]
            self.notes = [n for n in self.notes if not n.startswith("showing ")]
        return text + ("\nNote: " + "; ".join(self.notes) + "." if self.notes else "")

    def say(self, value, column=None, limit=CELL):
        """A value as the model reads it. A Vietnamese question gets 344.568.000: the 4B copies that, but made
        344,568,000 a thousand times larger when it changed the commas itself."""
        text = text_of(value, column, limit)
        return text.translate(_numbers.SWAP) if self.dots and isinstance(value, (int, float, Decimal)) else text

    def many(self, count):
        return f"{count:,}".translate(_numbers.SWAP) if self.dots else f"{count:,}"

    def head(self, count):
        if count and hasattr(self.ctx, "inside"):
            self.ctx.inside.update(self.names())
        return f"{self.source.name}{self.where}: {self.many(count)} row{'' if count == 1 else 's'}"

    def names(self):
        """The people and companies that the filter names, maybe by a part of the name. They don't go to a search engine (lookups.WebSearch)."""
        for i, op, value in self.conditions:
            path, column = self.source.fields[i]
            if op in ("=", "contains", "starts") and (column.name,) in people(self.source.by_id[path[-1].table] if path else self.source.table):
                yield cleaned(value)

    def nothing(self):
        """No row fits. Takes the value that differs only in accents or capitals, or shows how the values are really written."""
        for i, op, value in self.conditions[:4]:
            if op in ("=", "in", "contains", "starts") and self.source.fields[i].column.kind == "text":
                select = Select(self.source)
                sql = select.value(i)
                found = [self.say(v, limit=60) for v, in self.rows(
                    f"SELECT DISTINCT TOP ({SAMPLE}) CAST(LEFT({sql},60) AS nvarchar(60)){select.body()}"
                    f"{' AND ' if select.where else ' WHERE '}{sql} IS NOT NULL", ())]
                asked, where = folded(cleaned(value)), str(self.args["where"])
                same = [v for v in found if folded(v) == asked and v != cleaned(value) and len(v) < 60]
                if op == "=" and len(same) == 1 and where.count(cleaned(value)) == 1:
                    self.meant = where.replace(cleaned(value), same[0])
                    return ""
                near = [v for v in found if folded(v) and (folded(v) in asked or asked in folded(v))]
                shown = near or found
                self.notes.append(f"{self.source.header[i]} has {'values like ' if len(shown) > 8 or near else 'only '}" + ", ".join(shown[:8]))
        return f"{self.head(0)}. Tell the user that nothing matches, or correct a value and call once more."

    # -------------------------------------------------------------- operations
    def describe(self):
        source, shown = self.source, list(self.source.own())[:60]
        count = self.rows(f"SELECT COUNT_BIG({self.select.one()}){self.select.body()}")[0][0]
        columns = ",".join(self.select.shown(i) for i in shown)
        rows = self.rows(f"SELECT TOP ({SAMPLE}) {columns}{self.select.body()}")
        out = []
        for n, i in enumerate(shown):
            column, values = source.fields[i].column, [r[n] for r in rows if r[n] not in (None, "")]
            if column.kind in ("number", "date") and values:
                example = f"{self.say(min(values), column)} to {self.say(max(values), column)}"
            else:
                example = ", ".join(v for v, _ in Counter(self.say(v, column, 40) for v in values).most_common(6))
            out.append([source.header[i], column.kind, example])
        if source.linked:
            self.notes.append("columns of " + ", ".join(source.linked) + f" can be used too, such as {source.linked[0]}."
                              + source.header[next(i for i, f in enumerate(source.fields) if f.path)].rpartition(".")[2])
        if len(shown) < len(source.own()):
            self.notes.append(f"{len(source.own()) - len(shown)} more columns: " + ", ".join(source.header[i] for i in source.own()[60:160]))
        return f"{self.head(count)}\n\n" + md_table(["Column", "Kind", f"Examples from {len(rows)} rows"], out)

    def measured(self, func, i):
        """The figure, the number of rows, and how many of them have a value."""
        inner, outer = self.select.measure(func, i)
        return self.told(f"SELECT {outer},COUNT_BIG(*),COUNT_BIG(v) FROM (SELECT {inner} AS v{self.select.body()}) q")[0]

    def total(self):
        func, i = self.args.get("function") or ("sum" if self.args.get("column") else "count"), self.column("column")
        if i is None and func != "count":
            raise ValueError(f"column is missing: which column to {func}? Columns: {', '.join(self.source.header[:40])}")
        value, count, filled = self.measured(func, i)
        if not count:
            return self.nothing()
        if filled < count and func != "count":
            self.notes.append(f"{self.many(count - filled)} rows have no {self.source.header[i]}")
        what = f"{func} of {self.source.header[i]}" if i is not None else "number of rows"
        if i is None:       # sales are the paid and the unpaid bills
            self.shares(True)
        self.bare(func, i)
        text = f"{self.head(count)}\n\n{what}: **{self.figure(func, i, value) or 'none'}**"
        own = self.amounts(self.source.own())
        if i is None and not self.args.get("function") and len(own) == 1:      # asked for "the total" only
            text += f"\nsum of {self.source.header[own[0]]}: **{self.say(self.measured('sum', own[0])[0]) or 'none'}**"
        return text

    @property
    def owed(self):
        """Whether somebody asks for what is overdue or not paid yet."""
        return bool(OWED.search((getattr(self.ctx, "typed_text", "").strip().splitlines() or [""])[-1]))

    def status(self):
        """The column with the few states of a row, such as Paid and Unpaid, if the filter doesn't use it."""
        used = {c[0] for c in self.conditions}
        return next((i for i in self.source.own() if 2 <= len(self.source.fields[i].column.values) <= 4 and i not in used), None)

    def shares(self, always):
        """The rows by their status, if there is one. Asked for the overdue bills, small models forget that most are paid.
        A file gets this only when somebody asks for what is owed."""
        i = self.status()
        if i is not None and self.conditions and (always or self.owed):
            rows = self.rows(f"SELECT TOP (5) k,COUNT_BIG(*) FROM (SELECT {self.select.shown(i)} AS k{self.select.body()}) q GROUP BY k ORDER BY COUNT_BIG(*) DESC")
            if len(rows) > 1:
                split = f"by {self.source.header[i]} these are " + ", ".join(f"{self.many(n)} {self.say(k) or '(empty)'}" for k, n in rows)
                if self.owed:       # above the table: below 40 rows, the 4B didn't heed it
                    self.careful = f"Careful, {split}. What is paid isn't overdue or owed: count only the others. To list them alone, add {self.source.header[i]} to where."
                else:
                    self.notes.append(split + ". If only some of them are meant, add that to where")

    def bare(self, func, i):
        """Says that an amount has no currency. The 4B sometimes puts a $ in front of it, more often when the note names that sign."""
        if func in ("sum", "average", "min", "max") and self.source.fields[i].column.type in ("decimal", "numeric", "money", "smallmoney"):
            self.notes.append("the currency is not known, so write only the number")

    def figure(self, func, i, value):
        column = self.source.fields[i].column if i is not None and func in ("min", "max") else None
        return self.say(value, column)

    def group(self):
        func, i = self.args.get("function") or ("sum" if self.args.get("column") else "count"), self.column("column")
        by, across, period = self.column("by"), self.column("across"), self.args.get("period")
        if i is None and func != "count":
            raise ValueError(f"column is missing: which column to {func}? Columns: {', '.join(self.source.header[:40])}")
        if not period and self.source.fields[by].column.kind == "date":
            period = "day"
        inner, outer = self.select.measure(func, i)
        counted = f"rows of {self.source.name}"
        what = f"{func} of {self.source.header[i]}" if i is not None else counted
        title = self.source.header[by] + (f" ({period})" if period else "")
        label, named = (self.select.period(by, period), None) if period else self.label(by)
        keys = f"{label} AS k"
        key_column = None if period or named is not None else self.source.fields[by].column

        def name(v):
            return self.say(v, key_column and key_column._replace(key=True)) or "(empty)"
        if across is not None:
            return self.pivot(keys, across, inner, outer, func, i, title, name, period)
        # By time, the newest periods in their order. Otherwise the largest first, or the smallest.
        time = bool(period) and self.args.get("order") != "desc"
        order = "k DESC" if time else f"f {'DESC' if self.descending else 'ASC'}, k"
        top = IN_FILE if self.file else self.limit
        every = "SUM(SUM(v)) OVER()" if func == "sum" else "NULL"
        rows = self.told(f"SELECT TOP ({top}) k,{outer} AS f,COUNT_BIG(*),COUNT_BIG(*) OVER(),SUM(COUNT_BIG(*)) OVER(),{every}"
                         f" FROM (SELECT {keys},{inner} AS v{self.select.body()}) q GROUP BY k ORDER BY {order}")
        if not rows:
            return self.nothing()
        rows = rows[::-1] if time else rows
        groups, count, total = rows[0][3], rows[0][4], rows[0][5]
        shown = rows[-self.limit:] if time else rows[:self.limit]
        if self.file:
            self.save([title, what, counted], [[name(r[0]), cell_of(r[1]), r[2]] for r in rows], groups)
        self.cut_off(by, period)
        self.bare(func, i)
        # How many rows is said once, and not for the lines of bills: small models take 370 lines for 370 bills.
        lines = any(self.source.by_id[link.table].links for link in self.source.table.links)
        width = 2 if i is None or lines and func != "average" else 3
        text = f"{self.head(count)}\n\n" + md_table([title, what, counted][:width], [[name(r[0]), self.figure(func, i, r[1]), self.many(r[2])][:width] for r in shown])
        if groups > len(shown):
            self.notes.append(f"showing {len(shown)} of {self.many(groups)} groups")
            if total is not None:       # the total of two years is not the one of the twelve months shown
                part = sum(r[1] for r in shown if r[1] is not None)
                return f"{text}\n\nThese {len(shown)} groups together: {self.say(part)}. All {self.many(groups)} groups together: {self.say(total)}"
        return text + (f"\n\nAll groups together: {self.say(total)}" if total is not None else "")

    def cut_off(self, by, period):
        """Says so when the filter leaves out a part of the first or the last month, quarter or year."""
        if period not in ("month", "quarter", "year"):
            return
        for i, op, value in self.conditions:
            if i != by or op not in ("<", "<=", ">", ">="):
                continue
            low, high = self.select.span(self.source.header[i], cleaned(value))
            edge = high if op in (">", "<=") else low
            whole = edge.day == 1 and edge.time() == dt.time() and (period == "month" or (edge.month - 1) % (3 if period == "quarter" else 12) == 0)
            inside = edge if op[0] == ">" else edge - dt.timedelta(seconds=1)
            if not whole and inside < dt.datetime.now():
                name = {"month": f"{inside:%Y-%m}", "quarter": f"{inside.year}-Q{(inside.month + 2) // 3}", "year": f"{inside.year}"}[period]
                self.notes.append(f"{name} isn't whole, because of where {self.source.header[i]} {op} {value}. For all of it, write {name} there")

    def pivot(self, keys, across, inner, outer, func, i, title, name, period):
        side, named = self.label(across)
        parts = f"(SELECT {keys},{side} AS a,{inner} AS v{self.select.body()}) q"
        found = [a for a, in self.rows(f"SELECT DISTINCT TOP ({ACROSS + 1}) a FROM {parts} ORDER BY a")]
        if not found:
            return self.nothing()
        if len(found) > ACROSS:
            raise ValueError(f"{self.source.header[across]} has more than {ACROSS} different values. Leave across out, or filter it in where")
        rows = self.told(f"SELECT TOP ({IN_FILE}) k,a,GROUPING(a),{outer},COUNT_BIG(*) FROM {parts} GROUP BY GROUPING SETS ((k,a),(k)) ORDER BY k")
        if len(rows) == IN_FILE:
            raise ValueError("too many groups. Filter them in where")
        column, time = None if named is not None else self.source.fields[across].column, bool(period) and self.args.get("order") != "desc"
        heads, lines, count = [self.say(a, column) or "(empty)" for a in found], {}, 0
        for k, a, together, value, n in rows:
            line = lines.setdefault(name(k), {})
            line["All" if together else self.say(a, column) or "(empty)"] = value
            count += n if together else 0
        order = sorted(lines.items(), key=lambda x: (x[1]["All"] is not None, x[1]["All"] or 0), reverse=self.descending) \
            if not time else list(lines.items())
        shown = order[-self.limit:] if time else order[:self.limit]
        columns = [title, *heads, "All"]
        if self.file:
            self.save(columns, [[k, *(cell_of(line.get(h)) for h in columns[1:])] for k, line in order], len(order))
        if len(order) > len(shown):
            self.notes.append(f"showing {len(shown)} of {self.many(len(order))} groups")
        what = f"{func} of {self.source.header[i]}" if i is not None else "number of rows"
        return f"{self.head(count)}\n\n" + md_table(columns, [[k, *(self.figure(func, i, line.get(h)) for h in columns[1:])] for k, line in shown]) + f"\n\n(values: {what})"

    def top(self):
        if self.args.get("column") in (None, ""):
            raise ValueError("column is missing: the column to sort by")
        self.select.where.append(self.select.value(self.column("column")) + " IS NOT NULL")
        return self.listed()

    def listed(self):
        sort = asked = self.column("column", "column to sort by")
        newest = False
        if sort is None and (not self.file or self.args.get("order")):      # so that the last order is among the rows
            sort = next((i for i in self.source.own() if self.source.fields[i].column.kind == "date"), None)
            newest = sort is not None and self.descending
        chosen = list(dict.fromkeys(self.source.find(c) for c in self.args.get("columns") or () if c != "*"))
        cols = chosen or list(self.source.own())[:None if self.file else 8]
        if asked is not None and asked not in cols:
            cols = [asked, *cols[:None if chosen or self.file else 7]]
        own = cols
        # A customer's number says little, so the name goes beside it.
        names = {c: n for c in cols if (n := self.source.name_of(c)) is not None and self.source.fields[n].path != self.source.fields[c].path}
        cols = list(dict.fromkeys(x for c in cols for x in (c, names.get(c, c))))
        order = ""
        if sort is not None:
            order = f" ORDER BY {self.select.value(sort)} {'DESC' if self.descending else 'ASC'}"
        top = min(IN_FILE, MAX_CELLS // len(cols) - 1) if self.file else self.limit
        listed = ",".join(self.select.shown(c) for c in cols)
        count = self.rows(f"SELECT COUNT_BIG({self.select.one()}){self.select.body()}")[0][0]
        if not count:
            return self.nothing()
        rows = self.told(f"SELECT TOP ({top}) {listed}{self.select.body()}{order}")
        columns, header = [self.source.fields[c].column for c in cols], [self.source.header[c] for c in cols]
        if self.file:
            self.save(header, [[cell_of(v, c) for v, c in zip(r, columns)] for r in rows], count)
            if any(isinstance(v, str) and len(v) == LONG for r in rows for v in r):
                self.notes.append(f"texts longer than {self.many(LONG)} characters are cut in the file")
        shown = rows[:min(self.limit, 5) if self.file else self.limit]
        if count > len(shown):
            self.notes.append(f"showing {len(shown)} of {self.many(count)} rows" + (", the newest first" if newest else "" if order else ", in no particular order"))
            self.shares(not self.file)
        self.lead_on(count)
        if not chosen and len(own) < len(self.source.own()):
            self.notes.append("more columns: " + ", ".join(self.source.header[i] for i in self.source.own() if i not in own))
        return f"{self.head(count)}\n\n" + md_table(header, [[self.say(v, c) for v, c in zip(r, columns)] for r in shown])

    def lead_on(self, count):
        """Where to go from a customer to the orders. Small models stop at the first table otherwise."""
        this, own = self.source.table, len(self.source.own())
        behind = [t for t in self.source.by_id.values() if any(link.table == this.id for link in t.links)]
        i, op, value = next(((i, op, value) for i, op, value in self.conditions if i < own), (None, None, None))
        if behind and op in ("=", "contains", "starts", "in"):
            names = short_names(self.source.by_id.values())
            self.notes.append(f"for the {' or '.join(names[t.id] for t in behind)} of {'this row' if count == 1 else 'these rows'}, use that table with "
                              f"where {self.source.name}.{self.source.header[i]} {'starts with' if op == 'starts' else op} {value}")

    def save(self, header, rows, count):
        """The Excel file, with every row and not only those the model sees."""
        def keep(filename, _, data):
            return self.ctx.save_file(filename, data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        name = re.sub(r"[^\w -]+", " ", self.source.name).strip()[:60] or "Data"
        made = create(SimpleNamespace(save=keep), [header, *rows], f"{name} {self.ctx.now():%Y-%m-%d}.xlsx")
        self.notes.append(f"saved {made['name']} with {'all ' if len(rows) == count else f'the first {self.many(len(rows))} of '}{self.many(count)} rows. The user sees "
                          "a download button for it under your reply, so say in a sentence that it's ready and don't call make_file")


def pick(tables, name):
    """The table that the model means."""
    names = short_names(tables)
    asked = re.sub(r"[\[\]\"`]", "", str(name or "")).strip().casefold()
    exact = [t for t in tables if asked in (names[t.id].casefold(), t.id.casefold())]
    squeezed = re.sub(r"[\W_]+", "", asked)
    near = [t for t in tables if squeezed and squeezed in re.sub(r"[\W_]+", "", t.id.casefold())]
    if exact or len(near) == 1:
        return (exact or near)[0]
    raise ValueError(f"no table {str(name or '')[:60]!r}. Tables: " + ", ".join(names.values()))


def answer(args, ctx):
    if args.get("operation") not in ("describe", "total", "group", "top", "rows"):
        raise ValueError("operation must be describe, total, group, top or rows")
    with shared.DATABASE.asking() as (db, tables):
        return Lookup(db, tables, args, ctx).run()
