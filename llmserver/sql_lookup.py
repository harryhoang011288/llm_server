"""query_database: figures and rows from the live tables of a SQL Server (its connection is in sql_server.py).

The model fills in a form like the one of analyze_table and never writes SQL. The SELECT is put together here, from names
that the database itself gave and with every value as a quoted parameter. So neither the model nor a text inside a table can
make it do anything but read the tables that an admin picked."""
import re
import unicodedata
from collections import Counter
from decimal import Decimal
from types import SimpleNamespace
from typing import NamedTuple

from office_tools import _numbers
from office_tools._tables import MAX_CELLS, create
from office_tools.analyze_table import PERIODS, _date_span, find_col, md_table, parse_where

from . import state as shared
from .sql_server import Column, Table
from .tools import Tool

FUNCS = ("sum", "average", "count", "min", "max", "count_distinct")
LINKS = 3                 # Order lines > Orders > Customers > Regions
SHOWN, MOST = 20, 100     # rows and groups in the chat
IN_FILE = 50_000          # rows in an Excel file
SAMPLE = 500              # rows and values looked at for examples
ACROSS = 12
CELL, LONG = 200, 4000    # characters of a text in the chat, and in a file
SCHEMA_TEXT = 3000        # characters about the tables in the tool's description
YES_NO = {**dict.fromkeys(("1", "yes", "true", "y", "có", "đúng", "rồi"), 1), **dict.fromkeys(("0", "no", "false", "n", "không", "sai", "chưa"), 0)}
# "Order date between 2026-01-01 and 2026-01-31"
BETWEEN = re.compile(r"(?<![\w.])(\[[^\]]+\]|(?!(?:and|or)\b)[\w.]+(?: (?!(?:and|or)\b)[\w.]+)*?)\s+between\s+(.+?)\s+and\s+(.+?)(?=\s+and\s|;|$)", re.I)
# Whole numbers that name something are written without separators: 2026, not 2,026.
NAMES = re.compile(r"(?:(?<![^\W_])|(?<=[a-z])(?=[A-Z]))(?:id|no|nr|code|year|zip|phone|ma|so|nam|mã|số|năm)(?![^\W\d_])", re.I)
TONES = "\u0300\u0301\u0303\u0309\u0323"


def quoted(name):
    """A name from the catalog for a SELECT. A percent sign would be a parameter's place otherwise."""
    return "[" + name.replace("]", "]]").replace("%", "%%") + "]"


def short_names(tables):
    """{id: name}, with the schema only where two tables have the same name."""
    times = Counter(t.name.casefold() for t in tables)
    return {t.id: t.name if times[t.name.casefold()] == 1 else t.id for t in tables}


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


def folded(text):
    """Without capitals and accents: people type Ha Noi for Hà Nội."""
    text = unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


class Field(NamedTuple):
    path: tuple           # the links that lead from the table asked about to this column's table
    column: Column


class Source:
    """A table with its own columns and those of the tables it points to, such as Customers.City for Orders."""

    def __init__(self, table: Table, tables):
        self.table, self.by_id = table, {t.id: t for t in tables}
        names = short_names(tables)
        self.name, self.header, self.fields, self.linked = names[table.id], [], [], []
        level, seen = [(table, (), "")], {table.id}
        for depth in range(LINKS + 1):
            for t, path, prefix in level:
                self.header += [prefix + c.name for c in t.columns]
                self.fields += [Field(path, c) for c in t.columns]
            found = [(link, path, prefix) for t, path, prefix in level for link in t.links if link.table not in seen]
            times = Counter(link.table for link, _, _ in found)
            # Two links to one table are told apart by their columns: ShipToId.City and BillToId.City.
            level = [(self.by_id[link.table], (*path, link), (names[link.table] if times[link.table] == 1 else prefix + link.column) + ".")
                     for link, path, prefix in found if depth < LINKS]
            seen |= set(times)
            self.linked += [prefix[:-1] for _, _, prefix in level]

    def own(self):
        return range(len(self.table.columns))

    def find(self, name, what="column"):
        name = self.plain(str(name or ""))
        try:
            return find_col(self, name, what)
        except ValueError as exc:
            if "ambiguous" in str(exc):  # that word keeps the model from trying again
                raise ValueError(str(exc).replace("ambiguous " + what, f"more than one {what} fits", 1)) from None
            raise

    def plain(self, text):
        """Orders.Total -> Total, for the table asked about."""
        names = "|".join(re.escape(n) for n in {self.name, self.table.name, self.table.id})
        return re.sub(rf"(?i)(?<![\w.\]])\[?(?:{names})\]?\.(?=[\w\[])", "", text)


def tidy(where):
    """Writes the forms of SQL that models use like the ones that a filter knows."""
    where = re.sub(r"'(?:[^']|'')*'", lambda m: re.sub(r"(?i)\s+(and|or)\s+", "\x01\\1\x01", m[0]), where)  # 'Smith and Sons'
    where = re.sub(r"(?i)\bis\s+not\s+null\b", "is not empty", where)
    where = re.sub(r"(?i)\bis\s+null\b", "is empty", where)
    where = re.sub(r"(?i)\bnot\s+like\s+N?'%([^%_']+)%'", r"not contains '\1'", where)
    where = re.sub(r"(?i)\blike\s+N?'%([^%_']+)%'", r"contains '\1'", where)
    where = re.sub(r"(?i)\blike\s+N?'([^%_']+)%'", r"starts with '\1'", where)
    return BETWEEN.sub(r"\1 >= \2 and \1 <= \3", where)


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
        found = _date_span(value)
        if not found:
            raise ValueError(f"write dates for {name} as YYYY-MM-DD, or YYYY-MM for a month or YYYY for a year, not {value!r}")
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
        self.db, self.args, self.ctx, self.notes = db, args, ctx, []
        self.source = source = Source(pick(tables, args.get("table")), tables)
        self.select = Select(source)
        self.conditions = []
        if where := str(args.get("where") or "").strip():
            try:
                self.conditions = parse_where(source, tidy(source.plain(where)))
            except ValueError as exc:
                raise ValueError(str(exc).replace("ambiguous", "unclear")) from None
            for condition in self.conditions:
                self.select.add(*condition)
        self.where = f" where {where}" if self.conditions else ""
        self.limit = max(1, min(int(args.get("limit") or SHOWN), MOST))
        self.file = bool(args.get("excel"))
        self.descending = args.get("order") != "asc"

    def column(self, key, what=None):
        return self.source.find(self.args[key], what or key) if self.args.get(key) not in (None, "", "*") else None

    def rows(self, sql, params=None):
        return self.db.rows(sql, self.select.params if params is None else params)

    def run(self):
        text = dict(describe=self.describe, total=self.total, group=self.group, top=self.top, rows=self.listed)[self.args["operation"]]()
        return text + ("\nNote: " + "; ".join(self.notes) + "." if self.notes else "")

    def head(self, count):
        return f"{self.source.name}{self.where}: {count:,} row{'' if count == 1 else 's'}"

    def nothing(self):
        """No row fits. Shows how the values are really written."""
        for i, op, value in self.conditions[:4]:
            if op in ("=", "in", "contains", "starts") and self.source.fields[i].column.kind == "text":
                select = Select(self.source)
                sql = select.value(i)
                found = [text_of(v, limit=60) for v, in self.rows(
                    f"SELECT DISTINCT TOP ({SAMPLE}) CAST(LEFT({sql},60) AS nvarchar(60)){select.body()}"
                    f"{' AND ' if select.where else ' WHERE '}{sql} IS NOT NULL", ())]
                asked = folded(cleaned(value))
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
                example = f"{text_of(min(values), column)} to {text_of(max(values), column)}"
            else:
                example = ", ".join(v for v, _ in Counter(text_of(v, column, 40) for v in values).most_common(6))
            out.append([source.header[i], column.kind, example])
        if source.linked:
            self.notes.append("columns of " + ", ".join(source.linked) + f" can be used too, such as {source.linked[0]}."
                              + source.header[next(i for i, f in enumerate(source.fields) if f.path)].rpartition(".")[2])
        if len(shown) < len(source.own()):
            self.notes.append(f"{len(source.own()) - len(shown)} more columns: " + ", ".join(source.header[i] for i in source.own()[60:160]))
        return f"{self.head(count)}\n\n" + md_table(["Column", "Kind", f"Examples from {len(rows)} rows"], out)

    def total(self):
        func, i = self.args.get("function") or ("sum" if self.args.get("column") else "count"), self.column("column")
        if i is None and func != "count":
            raise ValueError(f"column is missing: which column to {func}? Columns: {', '.join(self.source.header[:40])}")
        inner, outer = self.select.measure(func, i)
        value, count, filled = self.rows(f"SELECT {outer},COUNT_BIG(*),COUNT_BIG(v) FROM (SELECT {inner} AS v{self.select.body()}) q")[0]
        if not count:
            return self.nothing()
        if filled < count and func != "count":
            self.notes.append(f"{count - filled:,} rows have no {self.source.header[i]}")
        what = f"{func} of {self.source.header[i]}" if i is not None else "number of rows"
        return f"{self.head(count)}\n\n{what}: **{self.figure(func, i, value) or 'none'}**"

    def figure(self, func, i, value):
        column = self.source.fields[i].column if i is not None and func in ("min", "max") else None
        return text_of(value, column)

    def group(self):
        func, i = self.args.get("function") or ("sum" if self.args.get("column") else "count"), self.column("column")
        if self.args.get("by") in (None, ""):
            raise ValueError("by is missing: the column to group by")
        by, across, period = self.column("by"), self.column("across"), self.args.get("period")
        if i is None and func != "count":
            raise ValueError(f"column is missing: which column to {func}? Columns: {', '.join(self.source.header[:40])}")
        if not period and self.source.fields[by].column.kind == "date":
            period = "day"
        inner, outer = self.select.measure(func, i)
        what = f"{func} of {self.source.header[i]}" if i is not None else "rows"
        title = self.source.header[by] + (f" ({period})" if period else "")
        keys = f"{self.select.period(by, period)} AS k"
        key_column = None if period else self.source.fields[by].column

        def name(v):
            return text_of(v, key_column and key_column._replace(key=True)) or "(empty)"
        if across is not None:
            return self.pivot(keys, across, inner, outer, func, i, title, name, period)
        # By time, the newest periods in their order. Otherwise the largest first, or the smallest.
        time = bool(period) and not self.args.get("order")
        order = "k DESC" if time else f"f {'DESC' if self.descending else 'ASC'}, k"
        top = IN_FILE if self.file else self.limit
        every = "SUM(SUM(v)) OVER()" if func == "sum" else "NULL"
        rows = self.rows(f"SELECT TOP ({top}) k,{outer} AS f,COUNT_BIG(*),COUNT_BIG(*) OVER(),SUM(COUNT_BIG(*)) OVER(),{every}"
                         f" FROM (SELECT {keys},{inner} AS v{self.select.body()}) q GROUP BY k ORDER BY {order}")
        if not rows:
            return self.nothing()
        rows = rows[::-1] if time else rows
        groups, count, total = rows[0][3], rows[0][4], rows[0][5]
        shown = rows[-self.limit:] if time else rows[:self.limit]
        if self.file:
            self.save([title, what, "rows"], [[name(r[0]), cell_of(r[1]), r[2]] for r in rows], groups)
        text = f"{self.head(count)}\n\n" + md_table([title, what, "rows"], [[name(r[0]), self.figure(func, i, r[1]), f"{r[2]:,}"] for r in shown])
        if groups > len(shown):
            self.notes.append(f"showing {len(shown)} of {groups:,} groups")
        return text + (f"\n\nAll groups together: {text_of(total)}" if total is not None else "")

    def pivot(self, keys, across, inner, outer, func, i, title, name, period):
        parts = f"(SELECT {keys},{self.select.shown(across)} AS a,{inner} AS v{self.select.body()}) q"
        found = [a for a, in self.rows(f"SELECT DISTINCT TOP ({ACROSS + 1}) a FROM {parts} ORDER BY a")]
        if not found:
            return self.nothing()
        if len(found) > ACROSS:
            raise ValueError(f"{self.source.header[across]} has more than {ACROSS} different values. Leave across out, or filter it in where")
        rows = self.rows(f"SELECT TOP ({IN_FILE}) k,a,GROUPING(a),{outer},COUNT_BIG(*) FROM {parts} GROUP BY GROUPING SETS ((k,a),(k)) ORDER BY k")
        if len(rows) == IN_FILE:
            raise ValueError("too many groups. Filter them in where")
        column = self.source.fields[across].column
        heads, lines, count = [text_of(a, column) or "(empty)" for a in found], {}, 0
        for k, a, together, value, n in rows:
            line = lines.setdefault(name(k), {})
            line["All" if together else text_of(a, column) or "(empty)"] = value
            count += n if together else 0
        order = sorted(lines.items(), key=lambda x: (x[1]["All"] is not None, x[1]["All"] or 0), reverse=self.descending) \
            if not period or self.args.get("order") else list(lines.items())
        shown = order[-self.limit:] if period and not self.args.get("order") else order[:self.limit]
        columns = [title, *heads, "All"]
        if self.file:
            self.save(columns, [[k, *(cell_of(line.get(h)) for h in columns[1:])] for k, line in order], len(order))
        if len(order) > len(shown):
            self.notes.append(f"showing {len(shown)} of {len(order):,} groups")
        what = f"{func} of {self.source.header[i]}" if i is not None else "number of rows"
        return f"{self.head(count)}\n\n" + md_table(columns, [[k, *(self.figure(func, i, line.get(h)) for h in columns[1:])] for k, line in shown]) + f"\n\n(values: {what})"

    def top(self):
        if self.args.get("column") in (None, ""):
            raise ValueError("column is missing: the column to sort by")
        self.select.where.append(self.select.value(self.column("column")) + " IS NOT NULL")
        return self.listed()

    def listed(self):
        sort = self.column("column", "column to sort by")
        chosen = list(dict.fromkeys(self.source.find(c) for c in self.args.get("columns") or () if c != "*"))
        cols = chosen or list(self.source.own())[:None if self.file else 8]
        if sort is not None and sort not in cols:
            cols = [sort, *cols[:None if chosen or self.file else 7]]
        order = ""
        if sort is not None:
            order = f" ORDER BY {self.select.value(sort)} {'DESC' if self.descending else 'ASC'}"
        top = min(IN_FILE, MAX_CELLS // len(cols) - 1) if self.file else self.limit
        listed = ",".join(self.select.shown(c) for c in cols)
        count = self.rows(f"SELECT COUNT_BIG({self.select.one()}){self.select.body()}")[0][0]
        if not count:
            return self.nothing()
        rows = self.rows(f"SELECT TOP ({top}) {listed}{self.select.body()}{order}")
        columns, header = [self.source.fields[c].column for c in cols], [self.source.header[c] for c in cols]
        if self.file:
            self.save(header, [[cell_of(v, c) for v, c in zip(r, columns)] for r in rows], count)
            if any(isinstance(v, str) and len(v) == LONG for r in rows for v in r):
                self.notes.append(f"texts longer than {LONG:,} characters are cut in the file")
        shown = rows[:min(self.limit, 5) if self.file else self.limit]
        if count > len(shown):
            self.notes.append(f"showing {len(shown)} of {count:,} rows" + ("" if order else ", in no particular order"))
        if not chosen and len(cols) < len(self.source.own()):
            self.notes.append("more columns: " + ", ".join(self.source.header[i] for i in self.source.own() if i not in cols))
        return f"{self.head(count)}\n\n" + md_table(header, [[text_of(v, c) for v, c in zip(r, columns)] for r in shown])

    def save(self, header, rows, count):
        """The Excel file, with every row and not only those the model sees."""
        def keep(filename, _, data):
            return self.ctx.save_file(filename, data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        name = re.sub(r"[^\w -]+", " ", self.source.name).strip()[:60] or "Data"
        made = create(SimpleNamespace(save=keep), [header, *rows], f"{name} {self.ctx.now():%Y-%m-%d}.xlsx")
        self.notes.append(f"saved {made['name']} with {'all ' if len(rows) == count else f'the first {len(rows):,} of '}{count:,} rows. The user sees "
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


def run(args, ctx):
    if args.get("operation") not in ("describe", "total", "group", "top", "rows"):
        raise ValueError("operation must be describe, total, group, top or rows")
    with shared.DATABASE.asking() as (db, tables):
        lookup = Lookup(db, tables, args, ctx)
        return lookup.run()


# ------------------------------------------------------------------ what the model is offered
def in_words(tables):
    """The tables for the tool's description, with their columns as long as that stays short."""
    names, lines = short_names(tables), []
    for t in tables:
        columns = [c.name + ("" if c.kind in ("text", "number") else f" ({c.kind})") for c in t.columns]
        more = f" and {len(columns) - 40} more, see describe" if len(columns) > 40 else ""
        links = Source(t, tables).linked
        lines.append(f"- {names[t.id]}: {', '.join(columns[:40])}{more}" + (f" > {', '.join(links)}" if links else ""))
    text = "\n".join(" ".join(line.split()) for line in lines)
    linked = any(" > " in line for line in lines)
    if len(text) > SCHEMA_TEXT:
        text, linked = "\n".join(f"- {' '.join(names[t.id].split())}" for t in tables) + "\nCall describe first for a table's columns.", linked
    return "Tables:\n" + text + ("\nColumns of the tables after > can be used too, written like Customers.City." if linked else "")


class QueryDatabase(Tool):
    """Its description names the tables that an admin picked, so it changes with them."""

    lane = "database"      # slow questions to the database don't keep the calculator waiting

    def offered(self):
        return bool(shared.DATABASE and shared.DATABASE.ready)

    def spec(self):
        spec = super().spec()
        tables = shared.DATABASE.known if self.offered() else []
        if tables:
            fn = spec["function"]
            names = list(short_names(tables).values())
            table = {**fn["parameters"]["properties"]["table"], "enum": names}
            fn["description"] += "\n" + in_words(tables)
            fn["parameters"] = {**fn["parameters"], "properties": {**fn["parameters"]["properties"], "table": table}}
        return spec


def tool():
    return QueryDatabase(
        "query_database",
        "Look up live figures and rows in the company's database (Microsoft SQL Server), read-only. Use it for every question about "
        "the tables below instead of guessing or adding up rows yourself. operation: total (one figure), group (a figure for each value "
        "of a column, or for each month), top (highest or lowest rows), rows (matching rows), describe (a table's columns with example "
        "values: use it when you are unsure how a value is written).",
        {"type": "object", "properties": {
            "operation": {"type": "string", "enum": ["total", "group", "top", "rows", "describe"]},
            "table": {"type": "string", "description": "The table that has one row for each thing to count or add up"},
            "column": {"type": "string", "description": "total, group: the column to calculate on. top, rows: the column to sort by"},
            "function": {"type": "string", "enum": list(FUNCS), "description": "Default sum, or count without a column"},
            "by": {"type": "string", "description": "group: the column to group by"},
            "period": {"type": "string", "enum": list(PERIODS), "description": "group: when 'by' is a date"},
            "across": {"type": "string", "description": "group: a second column, for a table with its values side by side"},
            "where": {"type": "string", "description": "Optional filter, e.g. Status = Paid and OrderDate >= 2026-01-01. A date can also be a "
                                                       "month (2026-03) or a year. Also contains, in (A, B), is empty"},
            "order": {"type": "string", "enum": ["desc", "asc"]},
            "limit": {"type": "integer", "description": f"Rows or groups to show, default {SHOWN}, at most {MOST}"},
            "columns": {"type": "array", "items": {"type": "string"}, "description": "top, rows: the columns to show"},
            "excel": {"type": "boolean", "description": "true only when the user asks for a file: saves all matching rows as an Excel file "
                                                        "to download. Then don't call make_file"}},
         "required": ["operation", "table"]},
        run, timeout=45, max_output=8000, requires="database")
