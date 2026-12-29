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
from office_tools import _question
from office_tools._tables import MAX_CELLS, create
from office_tools.analyze_table import PERIODS, _date_span, listed, md_table, parse_where, ungrouped

from . import sql_turn, state as shared
from .sql_server import MOST, SHOWN, Source, folded, naming, people, quoted, short_names

IN_FILE = 50_000          # rows in an Excel file
SAMPLE = 500              # rows and values looked at for examples
ACROSS = 12
CELL, LONG = 200, 4000    # characters of a text in the chat, and in a file
YES_NO = {**dict.fromkeys(("1", "yes", "true", "y", "có", "đúng", "rồi"), 1), **dict.fromkeys(("0", "no", "false", "n", "không", "sai", "chưa"), 0)}
# "Order date between 2026-01-01 and 2026-01-31"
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


INNER = re.compile(r"""(?is)(?<![\w.\[\]"])(?!not\b)[\w.\[\]"]+\s+in\s*\(\s*select\s+(?:distinct\s+)?[\w.\[\]"]+\s+from\s+([\w.\[\]"]+)\s+where\s+"""
                   r"""((?:'[^']*'|"[^"]*"|[^()'"])+)\)""")


CALENDAR = re.compile(r"\s*(?:(day|month|quarter|year)\s*\(|date(?:part|name)\s*\(\s*(day|week|month|quarter|year)\s*,)\s*([^()]+?)\s*\)\s*", re.I)
PERIOD_NAMES = dict(day="day", ngay="day", week="week", tuan="week", month="month", thang="month", quarter="quarter", quy="quarter", year="year", nam="year")


def dated(where):
    """What SQL calculates from a date, as a filter knows it. YEAR(OrderDate) = 2026 and MONTH(OrderDate) = 3 -> OrderDate = 2026-03,
    DATEADD(month, -3, GETDATE()) -> 2026-09-26."""
    today, day = dt.date.today(), r"(\d{4}-\d\d-\d\d)"

    def moved(m):
        n, date = int(m[2]), dt.date.fromisoformat(m[3])
        if m[1].lower() in ("day", "week"):
            return str(date + dt.timedelta(days=n * (7 if m[1].lower() == "week" else 1)))
        months = date.year * 12 + date.month - 1 + n * dict(month=1, quarter=3, year=12)[m[1].lower()]
        first = dt.date(months // 12, months % 12 + 1, 1)
        return str(min(first + dt.timedelta(days=date.day - 1), (first + dt.timedelta(days=31)).replace(day=1) - dt.timedelta(days=1)))
    where = re.sub(r"(?i)\b(?:(?:getdate|getutcdate|sysdatetime|sysutcdatetime|current_date|curdate|now)\s*\(\s*\)|current_timestamp\b|current_date\b)", str(today), where)
    where = re.sub(rf"(?i)\b(?:cast\s*\(\s*{day}\s+as\s+\w+(?:\(\d\))?\s*\)|convert\s*\(\s*\w+(?:\(\d+\))?\s*,\s*{day}\s*(?:,\s*\d+\s*)?\))", lambda m: m[1] or m[2], where)
    with suppress(OverflowError, ValueError):
        where = re.sub(rf"(?i)\bdateadd\s*\(\s*(day|week|month|quarter|year)\s*,\s*(-?\d{{1,4}})\s*,\s*{day}\s*\)", moved, where)
    where = re.sub(rf"(?i)\byear\s*\(\s*{day}\s*\)(?:\s*([-+])\s*(\d{{1,2}})\b)?", lambda m: str(int(m[1][:4]) + int((m[2] or "+") + (m[3] or "0"))), where)
    where = re.sub(rf"(?i)\bmonth\s*\(\s*{day}\s*\)(?!\s*[-+])", lambda m: m[1][5:7], where)
    years = {m[1].casefold(): m[2] for m in re.finditer(r"(?i)\byear\s*\(\s*([^()]+?)\s*\)\s*=\s*'?(\d{4})\b", where)}

    def month(m):
        year = years.get(m[1].casefold())
        if not year:
            raise ValueError(f"write a month with its year in where, such as {m[1]} = {today:%Y-%m}")
        return f"{m[1]} = {year}-{int(m[2]):02}"
    where = re.sub(r"(?i)\bmonth\s*\(\s*([^()]+?)\s*\)\s*=\s*'?(\d{1,2})\b'?", month, where)
    return re.sub(r"(?i)\byear\s*\(\s*([^()]+?)\s*\)(?=\s*(?:[=<>!]|in\b|between\b))", r"\1", where)


def linked(where):
    """CustomerId in (select CustomerId from Customers where City = 'Huế') -> Customers.City = 'Huế'."""
    def direct(m):
        table = m[1].rpartition(".")[2].strip('[]"')
        parts = re.split(r"(?i)\s+and\s+(?=[\w.\[\]]+\s*(?:[=<>!]|(?:in|is|like|contains|starts|between)\b))", m[2].strip())
        return " and ".join(f"{table}." + re.sub(rf"(?i)^{re.escape(table)}\.", "", p) for p in parts)
    return INNER.sub(direct, where)


def unjoined(where, tables):
    """Without the likes of HoaDon.MaKH = KhachHang.MaKH, from a query that somebody pasted: how the tables are linked is known."""
    where = re.sub(r"(?i)(?<!\S)1\s*=\s*1(?=\s+and\b|\s*$)", "", where)
    if not JOIN.search(where):
        return re.sub(r"(?i)^\s*and\b|\band\s*$", "", where).strip()
    names = short_names(tables)
    known = {f"{name}.{c.name}".casefold(): (t.id, c.name) for t in tables for name in (names[t.id], t.id) for c in t.columns}
    links = {frozenset(((t.id, link.column), (link.table, link.key))) for t in tables for link in t.links}

    def drop(m):
        pair = frozenset(known.get(side.replace("[", "").replace("]", "").casefold()) for side in (m[1], m[2]))
        if None in pair:
            return m[0]
        if pair not in links:
            raise ValueError("where cannot compare two columns. Use a column and a value")
        return ""
    return re.sub(r"(?i)^(?:\s*and\b)+\s*|(?:\s+and)+\s*$|\band\s+(?=and\b)", "",
                  JOIN.sub(drop, where))


def cleaned(value):
    """A value of a filter: without control characters, which would cut the statement short."""
    text = value.replace("''", "'").strip()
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
MEASURE = re.compile(r"\s*(sum|avg|average|count|min|max)\s*\(([^()]+)\)\s*", re.I)      # Sum(TongTien) for a column
OWED = re.compile(r"\b(?:overdue|past due|late (?:bills?|invoices?|payments?|payers?)|ow(?:e[sd]?|ing)|debts?|outstanding|quá hạn|trễ hạn|nợ|(?:qua|tre) han|(?:dang|con|cong) no)\b", re.I)
SENT = re.compile(r"\b(?:deliver\w*|ship\w*|giao)\b", re.I)      # what is overdue then is no payment
# The words for what is paid, without accents: as a value of a status, and as the name of a column with yes and no
SETTLED = re.compile(r"(?:da |fully )?(?:paid(?: in full)?|settled|(?:thanh toan|tra|tat toan)(?: (?:du|het|xong|no))*)")
VOID = re.compile(r"cancell?ed|void(?:ed)?|refunded|written off|(?:da |bi )?huy(?: (?:bo|don))?|(?:da )?hoan tien")      # nobody owes these
PAID = re.compile(r"(?:is|da)?(?:fully)?(?:paid|settled|thanhtoan|tattoan|tra(?:no|du|het))|datra")
STATE = re.compile(r"pay|paid|status|state|debt|trang ?thai|tinh ?trang|thanh ?toan|cong ?no")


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
            some = "(" + " OR ".join(self.equal(name, kind, sql, v) for v in listed(value)) + ")"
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
        found = quarter(value) or _date_span(re.sub(r"(\d{4})([01]\d)([0-3]\d)", r"\1-\2-\3", value) if re.fullmatch(r"\d{8}", value) else value)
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
        self.db, self.args, self.ctx, self.notes, self.careful, self.meant, self.conditions = db, args, ctx, [], "", None, []
        self.dots, self.asked = sql_turn.vietnamese(getattr(ctx, "typed_text", "")), _question.last(ctx)
        for key in ("across", "column"):
            if m := MEASURE.fullmatch(str(args.get(key) or "")):
                func, column = m[1].casefold(), m[2].strip()
                func = "average" if func == "avg" else func
                if (args.get("function") not in (None, func) or key == "across" and args.get("column") not in (None, "", column)
                        or args["operation"] not in ("total", "group") or not column):
                    raise ValueError("Conflicting aggregate. Give the column and its function separately")
                args = {**args, key: None, "column": column, "function": func}
        if args.get("across") and args["across"] == args.get("by"):
            args = {**args, "across": None}
        self.source = source = Source(pick(tables, args.get("table")), tables)
        self.args = args = self.grouped(args)
        if args["operation"] == "top" and args.get("by") in source.header and not args.get("column") and not args.get("period"):
            # Some models put the ranking measure under by. Only reinterpret it if the question names the grouping.
            measure = source.find(args["by"])
            if self.amounts([measure]) and self.best_of({**args, "column": args["by"]}):
                self.args = args = {**args, "by": None, "column": args["by"]}
        if args["operation"] == "top" and args.get("by") in (None, "") and (grouping := self.best_of(args)):
            args = {**args, **grouping, "function": _question.added(args.get("function"))}
            self.notes.append(f"added up for each {grouping.get('period') or grouping['by']}. For single rows of {source.name}, use operation rows")
        elif args["operation"] == "group" and args.get("function") in ("min", "max") and args.get("by") and self.best_of(args):
            # The product that sold least isn't the one with the smallest line
            self.args = args = {**args, "function": "sum"}
            self.notes.append(f"added up for each {args['by']}, because the question asks which one had the most or the least")
        if args["operation"] in ("top", "total") and args.get("by") not in (None, ""):     # the best products, not the largest line of a bill
            self.args = args = {**args, "operation": "group"}
        if args["operation"] == "group" and (period := self.calendar(args.get("by"))):
            self.args = args = {**args, "by": period[0], "period": args.get("period") or period[1]}
        self.select = Select(source)
        if where := self.whole(unjoined(linked(dated(ungrouped(str(args.get("where") or "").strip()))), tables)):
            try:
                self.conditions = parse_where(source, source.plain(where))
            except ValueError as exc:
                raise ValueError(str(exc).replace("ambiguous", "unclear")) from None
            if right := self.right_quarter(args):
                self.args = args = right
                where = " and ".join(f"{source.header[i]} {op} {' or '.join(v) if isinstance(v, (list, tuple)) else v}" for i, op, v in self.conditions)
            for condition in self.conditions:
                self.select.add(*condition)
        self.where = f" where {where}" if self.conditions else ""
        self.settle(args)
        if args["operation"] == "group" and args.get("by") in (None, ""):
            by = self.grouping(args)
            # "group" with only a figure and a filter, such as the revenue of one quarter, is a total
            self.args = args = {**args, "by": by} if by else {**args, "operation": "total", "limit": None}
        if args.get("across") and args.get("column") in (None, "", "*"):
            with suppress(ValueError):      # side by side are Paid and Unpaid, not a hundred amounts
                if self.amounts([source.find(args["across"])]):
                    self.args = args = {**args, "column": args["across"], "across": None}
        if args.get("function") == "count" and folded(str(args.get("column") or "")) in COUNTED - {folded(h) for h in source.header}:
            self.args = args = {**args, "column": None}
        if args["operation"] in ("total", "group") and args.get("function") in ("sum", "average") and args.get("column") not in (None, "", "*"):
            with suppress(ValueError):      # no date can be added up
                if source.fields[source.find(args["column"])].column.kind == "date":
                    self.args = args = {**args, "column": None}
        if args["operation"] in ("total", "group"):
            self.args = args = self.linked_count(args)
            if args.get("column") in (None, "", "*"):
                self.args = {**args, "column": self.amount(args)}
        if args["operation"] in ("total", "top", "rows") and args.get("period"):
            dates = self.dates()
            if dates and dates[0] not in {c[0] for c in self.conditions}:       # "this year" must not become every year
                raise ValueError(f'period is for group only. For one year or month, put it in where, such as "{self.source.header[dates[0]]} = {dt.date.today().year}"')
        self.limit = max(1, min(int(args.get("limit") or SHOWN), MOST))
        self.file = bool(args.get("excel"))
        self.request = getattr(ctx, "sql_request", None)
        if self.request is None:
            self.request = self.asked.casefold()
        self.file_limit = None
        if self.file:
            self.check_export()
            self.file_limit = sql_turn.export_limit(self.request, args, self.limit)
            if self.file_limit == 0:
                raise ValueError("An export limit must be positive")
        self.descending = self.ranked(args)

    def linked_count(self, args):
        """Count the named customers once even if a customer has several orders."""
        if args.get("function") not in (None, "count", "count_distinct") or not _question.counts(self.asked):
            return args
        column, columns = args.get("column"), args.get("columns") or []
        # A buyer can have multiple invoices. Infer the missing key only for one explicitly named relation.
        if (args["operation"] == "total" and not column and not columns and not args.get("across")
                and not args.get("period") and not _question.counts_of(self.asked, self.source.table.name)
                and not re.search(r"\bselect\b", self.asked, re.I)):
            keys = [link.column for link in self.source.table.links if link.table in self.source.by_id
                    and _question.counts_of(self.asked, self.source.by_id[link.table].name)]
            if len(keys) > 1:
                raise ValueError("Specify which linked key to count in column")
            if keys:
                return {**args, "column": keys[0], "function": "count_distinct"}
        if args.get("function") == "count":
            return args
        # A distinct key in by can only give its place to a date actually named in the filter.
        misplaced = (not column and not columns and args.get("function") == "count_distinct"
                     and args.get("period") and not args.get("across") and args["operation"] == "group")
        key = args.get("by") if misplaced else column or (columns[0] if len(columns) == 1 else None)
        if not key:
            return args
        for link in self.source.table.links:
            if (link.table in self.source.by_id and key.casefold() == link.column.casefold()
                    and _question.counts_of(self.asked, self.source.by_id[link.table].name)):
                if misplaced:
                    dates = {i for i, _, _ in self.conditions if self.source.fields[i].column.kind == "date"}
                    if len(dates) != 1:
                        raise ValueError("Give the date filter in where and the key to count in column")
                    args = {**args, "by": self.source.header[dates.pop()]}
                return {**args, "column": key, "function": "count_distinct"}
        return args

    def grouped(self, args):
        """What to group by can stand under across or column: "column": "OrderDate", "period": "month", "columns": ["Total"].
        What stands under by or period can be a year or a quarter, and under by the customers to count."""
        by, period = str(args.get("by") or "").strip(), str(args.get("period") or "").strip()
        if period and period not in PERIODS:
            if not (named := PERIOD_NAMES.get(folded(period))) and not quarter(period) and not _date_span(period):
                raise ValueError(f"period is {', '.join(PERIODS)}, not {period!r}. For one of them, put it in where, such as 2026-Q2")
            args = {**args, "period": named} if named else {**args, "period": None, "where": f"{args['where']} and {self.whole(period)}" if args.get("where") else period}
        if by and not re.search(r"[^\W\d_]{3}", by) and (quarter(by) or _date_span(by)):
            args = {**args, "by": None, "where": f"{args['where']} and {self.whole(by)}" if args.get("where") else by}
        elif by and args["operation"] == "group" and args.get("function") == "count_distinct" and args.get("column") in (None, "", "*") and not args.get("period"):
            return {**args, "operation": "total", "column": by, "by": None, "across": None}
        if args.get("by") in (None, "") and args["operation"] in ("group", "total"):
            if args.get("across") not in (None, ""):
                return {**args, "by": args["across"], "across": None}
            if args["operation"] == "group" and args.get("function") not in ("min", "max", "count_distinct"):
                with suppress(ValueError):
                    if self.source.fields[self.source.find(args.get("column"))].column.kind == "date":
                        return {**args, "by": args["column"], "column": None}
        return args

    def ranked(self, args):
        """Whether the highest or the newest comes first."""
        if args["operation"] == "rows" and args.get("column") in (None, ""):        # sorted by date
            return (args.get("order") or ("asc" if _question.oldest(self.asked) else "desc")) != "asc"
        i = self.source.find(args["column"]) if args["operation"] in ("rows", "top") and args.get("column") else None
        return _question.ranked(self.asked, args.get("order"), args.get("limit"), time=i is not None and self.source.fields[i].column.kind == "date")

    def best_of(self, args):
        """What to add up the rows for: Products.Name when somebody asks which product sold most, for the lines of the orders. The
        largest single line would be the wrong answer. None if the question is about the rows themselves."""
        source = self.source
        with suppress(ValueError):
            i = source.find(args.get("column"))
            c = source.fields[i].column
            if i not in source.own() or c.kind != "number" or c.key or _question.rows(self.asked) or _question.rate(c.name):
                return None
            names = [[f.column.name] if f.column.kind == "text" and not f.column.key and not f.column.long else [] for f in source.fields]
            for n, f in enumerate(source.fields):       # "which product" is Products.Name, or OrderLines.ProductId without such a name
                table = source.by_id[f.path[-1].table] if f.path else None
                link = None if f.path else next((source.by_id[x.table] for x in source.table.links if x.column == f.column.name), None)
                if table and f.column == naming(table) or link and not naming(link):
                    names[n].append((table or link).name)
            found = _question.which(self.asked, [[source.table.name], *names])       # 0: "which order line" is a row itself
            if found:
                return dict(by=source.header[found - 1])
            if found is None and (period := _question.period(self.asked)) and (dates := self.dates()):
                return dict(by=source.header[dates[0]], period=period)

    def calendar(self, by):
        """(the date, the period) when a group is by "quarter" or YEAR(OrderDate), which is no column."""
        by = str(by or "")
        if m := CALENDAR.fullmatch(by):
            return m[3], (m[1] or m[2]).lower()
        period = PERIOD_NAMES.get(folded(by))
        if period and folded(by) not in {folded(h) for h in self.source.header}:
            return None, period

    def whole(self, where):
        """A filter that is only a year, a month or a quarter is about the date of the table."""
        dates = self.dates()
        # "2026 and OrderDate >= ..." can only qualify the explicit calendar column. Keep both predicates.
        if self.args.get("period") and self.args.get("by") and (m := re.match(r"(?i)^(\d{4})\s+and\s+([\w.]+)\s*[<>=]", where)):
            by = self.source.find(self.args["by"])
            if by in dates and m[2].casefold() == self.source.header[by].casefold():
                return f"[{self.source.header[by]}] = {where}"
        return f"[{self.source.header[dates[0]]}] = {where}" if dates and (quarter(where) or _date_span(where)) else where

    def dates(self):
        """The columns of the filter that hold dates, and then those of the table. The lines of a bill have the bill's."""
        fields = self.source.fields
        held = [i for i, f in enumerate(fields) if f.column.kind == "date"]
        # Lines point to a product too, and that one's date is another matter. The bill is the one that points on to a customer.
        linked = sorted(held, key=lambda i: (len(fields[i].path), not (fields[i].path and self.source.by_id[fields[i].path[-1].table].links)))
        return [c[0] for c in self.conditions if c[0] in held] + ([i for i in held if i in self.source.own()] or linked)

    def grouping(self, args):
        """The column to group by, when the model left it out: a date for a period, otherwise the first of columns. None for a total."""
        if args.get("period") and (found := self.dates()):
            return self.source.header[found[0]]
        amount = args.get("column")
        for name in args.get("columns") or ():
            with suppress(ValueError):
                column = self.source.fields[i := self.source.find(name)].column
                if column.kind != "number" or column.key:
                    return self.source.header[i]
                amount = name
        if amount and self.conditions and not args.get("across"):
            return None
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
        own = amounts(source.own())
        meant = _question.amount(self.asked, [source.fields[i].column.name for i in own])
        if not func and args["operation"] == "group" and meant is not None and not _question.counts(self.asked):
            return source.header[own[meant]]        # the revenue by month, not the number of bills
        if func not in ("sum", "average"):
            return None
        if len(own) == 1 or meant is not None:
            return source.header[own[meant or 0]]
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

    def namesakes(self, i):
        """The number behind a name in a linked table: two customers called Nguyễn Văn An are two customers. None for any other column."""
        path, column = self.source.fields[i]
        if path and column == naming(self.source.by_id[path[-1].table]):
            return next((n for n, f in enumerate(self.source.fields) if f.path == path and f.column.name == path[-1].key), None)

    def apart(self, names):
        """{Nguyễn Văn An (12): what to write}. The number is only needed where two have the same name."""
        short = {n: n.rpartition(" (")[0] or n for n in names}
        times = Counter(short.values())
        return {n: s if times[s] == 1 else n for n, s in short.items()}

    def column(self, key, what=None):
        return self.source.find(self.args[key], what or key) if self.args.get(key) not in (None, "", "*") else None

    def rows(self, sql, params=None):
        return self.db.rows(sql, self.select.params if params is None else params)

    def told(self, sql):
        """The rows that the answer rests on. In SQL mode the page shows the statement, a clause to a line."""
        result = self.rows(sql)
        if getattr(self.ctx, "database_only", False):
            self.ctx.statements.append(CLAUSE.sub(lambda m: "\n" + m[1] if m[1] else m[0], self.db.written(sql, self.select.params))[:6000])
        return result

    def other_value(self):
        """Asked without accents about "can tho", the 4B once looked for Đà Nẵng. Says so when the question names another value."""
        typed = getattr(self.ctx, "typed_text", "")
        words, last = (re.sub(r"\W+", " ", f" {folded(t)} ") for t in (typed, self.asked))
        for i, op, value in self.conditions:
            values = self.source.fields[i].column.values
            if op == "=" and f" {folded(cleaned(value))} " not in words and folded(cleaned(value)) in {folded(v) for v in values}:
                if meant := [v for v in values if f" {folded(v)} " in last]:
                    self.notes.append(f"the question names {' and '.join(meant)}, not {cleaned(value)}. Ask again with that in where")

    def once(self):
        """The answer from the table that an amount belongs to. The lines of a bill all lead to the same bill, so adding up
        HoaDon.TongTien for them counted it once for each line. None if the amount is the table's own."""
        operation, func = self.args["operation"], self.args.get("function") or "sum"
        if operation not in ("total", "group", "top") or self.args.get("column") in (None, "") or func not in ("sum", "average"):
            return None
        path, column = self.source.fields[self.source.find(self.args["column"])]
        if not path or column.kind != "number" or column.key:
            return None
        table = self.source.by_id[path[-1].table]
        key = self.select.value(next(i for i, f in enumerate(self.source.fields) if f.path == path and f.column.name == path[-1].key))
        rows, different = self.rows(f"SELECT COUNT_BIG({key}),COUNT_BIG(DISTINCT {key}){self.select.body()}")[0]
        if rows == different:
            return None
        name = short_names(self.source.by_id.values())[table.id]
        with suppress(ValueError):
            return Lookup(self.db, list(self.source.by_id.values()), {**self.args, "table": name}, self.ctx).run()
        own = [self.source.header[i] for i in self.amounts(self.source.own())]
        if func == "sum":
            raise ValueError(f"{column.name} belongs to {name}, and several rows of {self.source.name} share one, so it would be counted more than once. "
                             + (f"Use a column of {self.source.name}: {', '.join(own[:10])}" if own else f"Use table {name}"))
        self.notes.append(f"a row of {name} counts once for each of its {self.source.name}")

    def file_hint(self):
        """The 4B wrote a table of 40 rows into make_file itself, which took it more than ten minutes."""
        if not self.file and self.args["operation"] in ("group", "top", "rows") and EXCEL.search(self.asked):
            self.notes.append("for the Excel file, make this call again with excel: true. It saves every row, so don't use make_file")

    def run(self):
        if self.owed and self.args["operation"] == "total" and (i := self.status()) is not None:
            # A figure for each status in place of one: small models gave the number of all bills, although told that most are paid.
            own = self.amounts(self.source.own())
            amount = {"column": self.source.header[own[0]], "function": "sum"} if len(own) == 1 and not self.args.get("column") and not self.args.get("function") else {}
            self.args = {**self.args, **amount, "operation": "group", "by": self.source.header[i], "across": None, "period": None}
            self.careful = f"One row for each {self.source.header[i]}. What is paid isn't overdue or owed: answer only with the row for what is not paid."
        if (once := self.once()) is not None:
            return once
        text = dict(describe=self.describe, total=self.total, group=self.group, top=self.top, rows=self.listed)[self.args["operation"]]()
        if self.meant:      # Can Tho is written Cần Thơ
            return Lookup(self.db, list(self.source.by_id.values()), {**self.args, "where": self.meant}, self.ctx).run()
        self.file_hint()
        self.other_value()
        if self.careful:        # without the number of all rows
            if getattr(self.ctx, "database_only", False):
                self.ctx.sql_answer = None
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
        if (getattr(self.ctx, "database_only", False) and self.args["operation"] == "rows"
                and re.search(r"^when\b|\b(?:khi nao|bao gio|ngay nao)\b", folded(self.asked))
                and not self.dates() and any(self.names())):
            # An empty name lookup in a directory cannot establish when someone last ordered.
            raise ValueError(f"{self.source.name} has no date column. Use the table with the requested date and filter by the linked name")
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
        if getattr(self.ctx, "database_only", False):
            self.ctx.sql_answer = sql_turn.Answer("Không có dòng nào phù hợp." if self.dots else "No matching rows.")
        return f"{self.head(0)}. Tell the user that nothing matches, or correct a value and call once more."

    # -------------------------------------------------------------- operations
    def describe(self):
        source, shown = self.source, list(self.source.own())[:60]
        count = self.told(f"SELECT COUNT_BIG({self.select.one()}){self.select.body()}")[0][0]
        columns = ",".join(self.select.shown(i) for i in shown)
        rows = self.told(f"SELECT TOP ({SAMPLE}) {columns}{self.select.body()}")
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
        if func == "count_distinct" and (behind := self.namesakes(i)) is not None:
            i = behind
        inner, outer = self.select.measure(func, i)
        return self.told(f"SELECT {outer},COUNT_BIG(*),COUNT_BIG(v) FROM (SELECT {inner} AS v{self.select.body()}) q")[0]

    def total(self):
        func, i = self.args.get("function") or ("sum" if self.args.get("column") else "count"), self.column("column")
        if i is None and func != "count":
            raise ValueError(f"column is missing: which column to {func}? Columns: {', '.join(self.source.header[:40])}")
        own = self.amounts(self.source.own())
        meant = _question.amount(self.asked, [self.source.fields[n].column.name for n in own])
        # A row count plus a single unambiguous amount share one query even when the model omitted the function.
        if (getattr(self.ctx, "database_only", False) and i is None and func == "count" and meant is not None
                and _question.counts(self.asked) and re.search(r"\b(?:and|va)\b.*\b(?:how much|sum|total|tong|bao nhieu tien)\b", folded(self.asked))):
            func, i = "sum", own[meant]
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
        if i is None and not self.args.get("function") and (len(own) == 1 or meant is not None):      # asked for "the total" only
            text += f"\nsum of {self.source.header[own[meant or 0]]}: **{self.say(self.measured('sum', own[meant or 0])[0]) or 'none'}**"
        if direct := self.numeric(func, i, value, count, filled):
            self.ctx.sql_answer = direct
        return text

    def numeric(self, func, i, value, count, filled=None):
        """Format a count or measure with its scope. Keep the validated arguments for a month-only change."""
        if (getattr(self.ctx, "database_only", False) and not self.careful and value is not None
                and (i is not None or func == "count" and self.args.get("function")) and isinstance(value, (int, float, Decimal))):
            label = {"sum": "Tổng", "count": "Số lượng", "average": "Trung bình", "min": "Nhỏ nhất",
                     "max": "Lớn nhất", "count_distinct": "Số giá trị khác nhau"}[func] if self.dots else func.replace("_", " ").capitalize()
            column = self.source.header[i] if i is not None else None
            target = self.source.name + ("." + column if column else "")
            unit = "dòng" if self.dots else "row" if count == 1 else "rows"
            detail = f"{self.many(count)} {unit}" if i is not None else ""
            if filled is not None and filled < count and i is not None:
                detail += f", {self.many(count - filled)} NULL"
            scope = self.where.removeprefix(" where ")
            caption = " · ".join(x for x in (target, scope, detail) if x).replace("`", "'")
            direct = f"{label} **{self.figure(func, i, value)}**\n\n`{caption}`"
            repeat = dict(operation="total", table=self.source.name, function=func, where=scope)
            if column:
                repeat["column"] = column
            return sql_turn.Answer(direct, sql_turn.monthly(repeat, self.source, self.conditions))

    @property
    def owed(self):
        """Whether somebody asks for what is overdue or not paid yet."""
        return bool(OWED.search(self.asked)) and not SENT.search(self.asked)

    def settle(self, args):
        """Leaves out what is paid when somebody asks for what is overdue or owed. Told that most bills are paid, small models
        still gave the number of all of them."""
        if not self.owed or args["operation"] == "describe":
            return
        paid = False
        for i in self.source.own():
            column = self.source.fields[i].column
            settled = ["yes"] if column.kind == "yes/no" and PAID.fullmatch(re.sub(r"[\W_]+", "", folded(column.name))) else [
                v for v in column.values if SETTLED.fullmatch(folded(v))]
            settled = [] if paid else settled       # one column says what is paid, though a second may say what was cancelled
            paid = paid or bool(settled)
            if STATE.search(folded(f"{column.name} {' '.join(column.values)}")):        # Huy is a first name too
                settled = settled + [v for v in column.values if VOID.fullmatch(folded(v))]
            if settled:
                name = self.source.header[i]
                named = any(folded(str(args.get(k) or "")) == folded(name) for k in ("by", "across"))
                if not named and i not in {c[0] for c in self.conditions} and (column.kind == "yes/no" or len(settled) < len(column.values)):
                    for value in settled:
                        self.conditions.append((i, "!=", value))
                        self.select.add(i, "!=", value)
                    left_out = " and ".join(f"{name} != {value}" for value in settled)
                    self.where += f" and {left_out}" if self.where else f" where {left_out}"
                    self.notes.append(f"the question is about what is not paid, so the rows with {name} {' or '.join(settled)} are left out")

    def status(self):
        """The column with the few states of a row, such as Paid and Unpaid, if the filter doesn't use it."""
        used = {c[0] for c in self.conditions}
        return next((i for i in self.source.own() if 2 <= len((c := self.source.fields[i].column).values) <= 4 and i not in used
                     and (not self.owed or STATE.search(folded(f"{c.name} {' '.join(c.values)}")))), None)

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
        behind = None if period else self.namesakes(by)
        label, named = (self.select.period(by, period), None) if period else self.label(by if behind is None else behind)
        keys = f"{label} AS k"
        key_column = None if period or named is not None else self.source.fields[by].column

        def name(v):
            return self.say(v, key_column and key_column._replace(key=True)) or "(empty)"
        if across is not None:
            return self.pivot(keys, across, inner, outer, func, i, title, name, period, behind is not None)
        order = "f DESC, k" if self.descending else f"CASE WHEN {outer} IS NULL THEN 1 ELSE 0 END, f, k"
        top = IN_FILE if self.file or period else self.limit
        every = "SUM(SUM(v)) OVER()" if func == "sum" else "NULL"
        rows = self.told(f"SELECT TOP ({top}) k,{outer} AS f,COUNT_BIG(*),COUNT_BIG(*) OVER(),SUM(COUNT_BIG(*)) OVER(),{every}"
                         f" FROM (SELECT {keys},{inner} AS v{self.select.body()}) q GROUP BY k ORDER BY {order}")
        if not rows:
            return self.nothing()
        groups, count, total = rows[0][3], rows[0][4], rows[0][5]
        if behind is not None:
            plain = self.apart([r[0] for r in rows if r[0]])
            rows = [(plain.get(r[0]), *r[1:]) for r in rows]
        shown = rows[:self.limit]
        if period:
            rows, shown, notes = _question.arrange(rows, self.asked, self.args, period)
            self.notes += notes
        if self.file:
            self.save([title, what, counted], [[name(r[0]), cell_of(r[1]), r[2]] for r in rows], groups)
        self.cut_off(by, period)
        self.bare(func, i)
        if not period and len(shown) > 2 and _question.order(self.asked) == ("desc" if self.descending else "asc") and shown[0][1] is not None:
            self.notes.append(f"the {'highest' if self.descending else 'lowest'} is {name(shown[0][0])}, {self.figure(func, i, shown[0][1])}")      # it stands first, but the 4B once took the eighth
        # How many rows is said once, and not for the lines of bills: small models take 370 lines for 370 bills.
        lines = any(self.source.by_id[link.table].links for link in self.source.table.links)
        width = 2 if i is None or lines and func != "average" else 3
        header = [title, what, counted][:width]
        cells = [[name(r[0]), self.figure(func, i, r[1]), self.many(r[2])][:width] for r in shown]
        text = f"{self.head(count)}\n\n" + md_table(header, cells)
        if getattr(self.ctx, "database_only", False) and not self.file and not self.careful and groups == len(shown):
            # A month filtered and grouped by that same date is still one monthly measure.
            single = None
            if period == "month" and groups == 1 and by in {c[0] for c in self.conditions}:
                single = self.numeric(func, i, shown[0][1], count)
            if single and single.repeat:
                self.ctx.sql_answer = single
            elif all(isinstance(r[1], (int, float, Decimal)) for r in shown):
                # Table and column names and the group labels are data, never Markdown.
                def literal(label):
                    return "`" + str(label).replace("`", "'").replace("\r", " ").replace("\n", " ") + "`"
                table = md_table([literal(h) for h in header], [[literal(k), *values] for k, *values in cells])
                self.ctx.sql_answer = sql_turn.Answer(literal(self.source.name + self.where) + "\n\n" + table, grouped=True)
        if groups > len(shown):
            self.notes.append(f"showing {len(shown)} of {self.many(groups)} groups")
            if total is not None:       # the total of two years is not the one of the twelve months shown
                part = sum(r[1] for r in shown if r[1] is not None)
                return f"{text}\n\nThese {len(shown)} groups together: {self.say(part)}. All {self.many(groups)} groups together: {self.say(total)}"
        # Small models count a list of thirteen customers as twelve.
        return text + (f"\n\nAll groups together: {self.say(total)}" if total is not None else "") + ("" if period or groups < 4 else f"\n{self.many(groups)} different {title}")

    def right_quarter(self, args):
        """Asked for the second quarter in Vietnamese, the 4B wrote June to September, and gave that figure. Told about it, it
        sometimes gave up. So the months are put right here: the call to go on with, or None if nothing was wrong."""
        text = folded(self.asked)
        asked = {int(q) for q in re.findall(r"\b(?:quy|quarter|q) ?([1-4])\b", text) + re.findall(r"\b(?:quy|quarters?|q) ?[1-4] ?(?:va|and|&|,|voi|vs) ?([1-4])\b", text)}
        if not asked or re.search(r"\b(?:truoc|sau|previous|last|next)\b", text):
            return
        least = 75 if re.search(r"\b(?:thang|tuan|ngay|months?|weeks?|days?)\b", text) else 45      # one month at a time is fine, May and June aren't
        for i in {c[0] for c in self.conditions if self.source.fields[c[0]].column.kind == "date"}:
            low, high = None, None
            for op, value in [c[1:] for c in self.conditions if c[0] == i and c[1] in ("<", "<=", ">", ">=")]:
                span = self.select.span(self.source.header[i], cleaned(value))
                low, high = (span[op == ">"], high) if op[0] == ">" else (low, span[op == "<="])
            for value in [c[2] for c in self.conditions if c[0] == i and c[1] == "in"]:     # June, July, ..., November
                spans = [self.select.span(self.source.header[i], v) for v in listed(value)]
                low, high = min((s[0] for s in spans), default=None), max((s[1] for s in spans), default=None)
            if low and high and least < (high - low).days < 367 and (low.day, high.day) == (1, 1) and (
                    not all(any(low <= dt.datetime(year, 3 * q - 2, 1) < high for year in (low.year, low.year + 1)) for q in asked) if (high - low).days > 125 else
                    low.month not in {3 * q - 2 for q in asked} or not 89 < (high - low).days < 93):
                years = {int(y) for y in re.findall(r"\b20\d\d\b", text)} or {low.year}
                by = args.get("by") in (None, "")
                with suppress(ValueError):
                    by = by or self.source.find(args["by"]) == i
                if len(years) == 1 and (len(asked) == 1 or by and args["operation"] in ("total", "group")):
                    name, year, first, last = self.source.header[i], min(years), min(asked), max(asked)
                    self.conditions = [c for c in self.conditions if c[0] != i] + (
                        [(i, "=", f"{year}-Q{first}")] if first == last else [(i, ">=", f"{year}-Q{first}"), (i, "<=", f"{year}-Q{last}")])
                    self.notes.append("the months in where were of another quarter, so they were put right: " + ", ".join(f"{year}-Q{q}" for q in sorted(asked)))
                    return args if first == last else {**args, "operation": "group", "by": name, "period": "quarter"}
                month = "January April July October".split() + "March June September December".split()
                quarters = "; ".join(f"quarter {q} is {month[q - 1]} to {month[q + 3]}, written {self.source.header[i]} = {low.year if len(years) == 1 else 'YYYY'}-Q{q}" for q in sorted(asked))
                raise ValueError(f"these are the wrong months: {quarters}. Correct where")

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

    def pivot(self, keys, across, inner, outer, func, i, title, name, period, people):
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
        column = None if named is not None else self.source.fields[across].column
        heads, lines, count = [self.say(a, column) or "(empty)" for a in found], {}, 0
        for k, a, together, value, n in rows:
            line = lines.setdefault(name(k), {})
            line["All" if together else self.say(a, column) or "(empty)"] = value
            count += n if together else 0
        order, shown, notes = _question.arrange([(k, line["All"], line) for k, line in lines.items()], self.asked, self.args, period)
        self.notes += notes
        if people:
            plain = self.apart(list(lines))
            order, shown = ([(plain[k], *more) for k, *more in some] for some in (order, shown))
        columns = [title, *heads, "All"]
        if self.file:
            self.save(columns, [[k, *(cell_of(line.get(h)) for h in columns[1:])] for k, _, line in order], len(order))
        if len(order) > len(shown):
            self.notes.append(f"showing {len(shown)} of {self.many(len(order))} groups")
        what = f"{func} of {self.source.header[i]}" if i is not None else "number of rows"
        return f"{self.head(count)}\n\n" + md_table(columns, [[k, *(self.figure(func, i, line.get(h)) for h in columns[1:])] for k, _, line in shown]) + f"\n\n(values: {what})"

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
        if self.file_limit:
            top = min(top, self.file_limit)
        listed = ",".join(self.select.shown(c) for c in cols)
        count = self.told(f"SELECT COUNT_BIG({self.select.one()}){self.select.body()}")[0][0]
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

    def check_export(self):
        if not sql_turn.wants_file(self.request):
            raise ValueError("Excel requires an explicit file request in this message")
        if self.args["operation"] not in ("rows", "top", "group"):
            raise ValueError("Only rows, top or group can export a workbook")

    def save(self, header, rows, count):
        """The display limit does not truncate an explicit request for all matches."""
        self.check_export()
        if self.file_limit:
            rows = rows[:self.file_limit]
        def keep(filename, _, data):
            return self.ctx.save_file(filename, data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        name = re.sub(r"[^\w -]+", " ", self.source.name).strip()[:60] or "Data"
        made = create(SimpleNamespace(save=keep), [header, *rows], f"{name} {self.ctx.now():%Y-%m-%d}.xlsx")
        if getattr(self.ctx, "database_only", False):
            size = self.many(len(rows)) if len(rows) == count else f"{self.many(len(rows))}/{self.many(count)}"
            reply = f"Tệp Excel đã sẵn sàng với {size} dòng." if self.dots else f"The Excel workbook is ready with {size} rows."
            self.ctx.sql_answer = sql_turn.Answer(reply)
        self.notes.append(f"saved {made['name']} with {'all ' if len(rows) == count else f'the first {self.many(len(rows))} of '}{self.many(count)} rows. The user sees "
                          "a download button for it under your reply, so say in a sentence that it's ready and don't call make_file")


def pick(tables, name):
    """The table that the model means."""
    names = short_names(tables)
    asked = re.sub(r"[\[\]\"`]", "", str(name or "")).strip().casefold()
    if len(parts := asked.split()) > 1 and not any(asked in (names[t.id].casefold(), t.id.casefold()) for t in tables) and re.fullmatch(r"(?:as )?\w{1,3}", " ".join(parts[1:])):
        asked = parts[0]        # HoaDon AS h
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
