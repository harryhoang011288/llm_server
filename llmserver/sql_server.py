"""The connection to a Microsoft SQL Server whose tables the chat may read: its address, its login and its columns.

sql_lookup.py turns a question into one SELECT. Nothing else is ever sent but the fixed queries below, which read the names
of the tables and what the login may do. A login that can change something is turned down, also when it gets that right
later, and whatever a question does is rolled back."""
import os
import re
import threading
import time
import unicodedata
from collections import Counter
from contextlib import contextmanager, suppress
from typing import NamedTuple

from .accounts import read_json, write_json

FILE = "sql_server.json"     # beside config.json. It holds the login, and backups.py leaves it out
MAX_TABLES = 40
LOGIN_SECONDS, QUERY_SECONDS = 8, 20
HOPS = 3                     # Order lines > Orders > Customers > Regions
SHOWN, MOST = 20, 100        # rows and groups in the chat
FEW = 6                      # A column with so few texts, such as a status, is described with them
PLAIN = re.compile(r"[^\W_][\w .+&-]{0,23}")
NAMED = re.compile(r"name|title|label|desc|^ten|_ten|hoten|^mo ?_?ta", re.I)
# Tables and columns with people and companies, as programs name them in English and Vietnamese, without accents, spaces and _
PEOPLE = re.compile(r"customer|client|employee|staff|person|people|contact|member|patient|student|teacher|supplier|vendor|partner|accountobject|users?$|"
                    r"fullname|khachhang|nhanvien|nhansu|nhacungcap|doitac|doituong|nguoi|hocsinh|sinhvien|benhnhan|giaovien|thanhvien|lienhe|congnhan|"
                    r"hoten|hovaten|dmdt$|(?:^|dm|ten)(?:kh|nv|ncc)$")
SORTS = re.compile(r"group|type|categor|segment|status|level|role|nhom|loai")      # customer groups aren't customers
THINGS = re.compile(SORTS.pattern + r"|title|city|country|province|region|district|street|address|bank|product|item|department|position|filename|"
                    r"tinh$|tinhthanh|thanhpho|quanhuyen|phuongxa|diachi|phongban|chucvu|nganhang|sanpham|khuvuc")
CALLED = re.compile(r"names?$|^ten|ten$|hovaten")
HALVES = (("firstname", "lastname"), ("ten", "ho"), ("ten", "hodem"), ("ten", "holot"))
LOOSE, EXACT = "Latin1_General_100_CI_AI", "Latin1_General_100_BIN2"     # compares without capitals and accents, and byte by byte
KINDS = {
    **dict.fromkeys("bigint int smallint tinyint decimal numeric money smallmoney float real".split(), "number"),
    **dict.fromkeys("date datetime datetime2 smalldatetime datetimeoffset".split(), "date"),
    **dict.fromkeys("char varchar nchar nvarchar text ntext uniqueidentifier xml time".split(), "text"), "bit": "yes/no"}
# Every other right can change something, or run a procedure that does.
READING = re.compile(r"(?:CONNECT|SELECT|VIEW|SHOWPLAN|UNMASK|REFERENCES)\b.*")
VERSIONS = {17: 2025, 16: 2022, 15: 2019, 14: 2017, 13: 2016, 12: 2014, 11: 2012}
NO_DRIVER = "The SQL Server driver isn't installed. Run the newest installer once, which brings it."
ELSEWHERE = "The company database can't be asked right now. An admin can look at Settings > SQL Server."

# A question waits 5 seconds for a table that is being changed, and gives way to other programs when two block each other.
SESSION = """SET ANSI_NULLS ON; SET ANSI_PADDING ON; SET ANSI_WARNINGS ON; SET ARITHABORT ON; SET CONCAT_NULL_YIELDS_NULL ON;
SET QUOTED_IDENTIFIER ON; SET NUMERIC_ROUNDABORT OFF; SET TEXTSIZE 2147483647; SET LOCK_TIMEOUT 5000; SET DEADLOCK_PRIORITY LOW;"""
OBJECT = "QUOTENAME(s.name)+'.'+QUOTENAME(o.name)"
READABLE = f"HAS_PERMS_BY_NAME({OBJECT},'OBJECT','SELECT',QUOTENAME(c.name),'COLUMN')=1"
OBJECTS = "FROM sys.objects o JOIN sys.schemas s ON s.schema_id=o.schema_id"
CHOSEN = "o.type IN ('U','V') AND o.is_ms_shipped=0 AND s.name+'.'+o.name IN %s"
TABLES = f"""SELECT s.name, o.name, o.type {OBJECTS} WHERE o.type IN ('U','V') AND o.is_ms_shipped=0
AND EXISTS (SELECT 1 FROM sys.columns c WHERE c.object_id=o.object_id AND {READABLE}) ORDER BY s.name, o.name"""
COLUMNS = f"""SELECT o.object_id, s.name, o.name, o.type, c.column_id, c.name, TYPE_NAME(c.system_type_id), c.max_length,
(SELECT COUNT(*) FROM sys.index_columns k JOIN sys.indexes i ON i.object_id=k.object_id AND i.index_id=k.index_id
 WHERE i.is_primary_key=1 AND k.object_id=c.object_id AND k.column_id=c.column_id)
{OBJECTS} JOIN sys.columns c ON c.object_id=o.object_id WHERE {CHOSEN} AND {READABLE} ORDER BY s.name, o.name, c.column_id"""
# Foreign keys of one column. Each points to one row at most, so following them never counts a row twice.
LINKS = """SELECT k.parent_object_id, k.parent_column_id, k.referenced_object_id, k.referenced_column_id
FROM sys.foreign_key_columns k WHERE NOT EXISTS (SELECT 1 FROM sys.foreign_key_columns x
WHERE x.constraint_object_id=k.constraint_object_id AND x.constraint_column_id>1) ORDER BY k.parent_object_id, k.parent_column_id"""
RIGHTS = """SELECT permission_name, '' FROM fn_my_permissions(NULL,'SERVER')
UNION SELECT permission_name, '' FROM fn_my_permissions(NULL,'DATABASE')"""
TABLE_RIGHTS = f"""SELECT p.permission_name, s.name+'.'+o.name {OBJECTS}
CROSS APPLY fn_my_permissions({OBJECT},'OBJECT') p WHERE {CHOSEN}"""


class QueryTimeout(ValueError):
    """A read exceeded the statement timeout. A smaller scope would change the question."""


class Unavailable(RuntimeError):
    """The database can't be asked. The text goes to everybody in the chat, `detail` only to an admin: it can name the server."""

    def __init__(self, detail, text=ELSEWHERE):
        super().__init__(text)
        self.detail = detail


class Column(NamedTuple):
    name: str
    type: str
    long: bool = False    # may hold more than 4,000 characters
    key: bool = False     # a number that names a row. It is written without separators
    values: tuple = ()    # the texts in it, if they are few

    @property
    def kind(self):
        return KINDS[self.type]


class Link(NamedTuple):
    column: str
    table: str            # the id of the table it points to
    key: str


class Table(NamedTuple):
    schema: str
    name: str
    columns: tuple
    links: tuple = ()

    @property
    def id(self):
        return f"{self.schema}.{self.name}"


def short_names(tables):
    """{id: name}, with the schema only where two tables have the same name."""
    times = Counter(t.name.casefold() for t in tables)
    return {t.id: t.name if times[t.name.casefold()] == 1 else t.id for t in tables}


class Field(NamedTuple):
    path: tuple           # the links that lead from the table asked about to this column's table
    column: Column


def quoted(name):
    """A name from the catalog for a SELECT. A percent sign would be a parameter's place otherwise."""
    return "[" + name.replace("]", "]]").replace("%", "%%") + "]"


def folded(text):
    """Without capitals and accents: people type Ha Noi for Hà Nội."""
    text = unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


def naming(table):
    """The column that says in words what a row is, such as Name or TenKH. None without one."""
    return next((c for c in table.columns if c.kind == "text" and not c.long and NAMED.search(folded(c.name))), None)


def people(table):
    """The columns that name a person or a company: [("TenKH",)], or [("FirstName", "LastName"), ("LastName", "FirstName")]."""
    def plain(name):
        return re.sub(r"[\W_]+", "", folded(name))
    about = PEOPLE.search(plain(table.name)) and not SORTS.search(plain(table.name))
    texts = {plain(c.name): c.name for c in table.columns if c.kind == "text" and not c.long}
    halves = [(texts[a], texts[b]) for a, b in HALVES if a in texts and b in texts]
    part = {"firstname", "lastname", "middlename"} | {n.casefold() for pair in halves for n in pair}       # half a name fits too many people
    return [(name,) for p, name in texts.items() if CALLED.search(p) and not THINGS.search(p) and (about or PEOPLE.search(p))
            and p not in part and name.casefold() not in part] + halves + [(b, a) for a, b in halves]


def words(text):
    return set(re.findall(r"\w+", folded(text)))


class Source:
    """A table with its own columns and those of the tables it points to, such as Customers.City for Orders."""

    def __init__(self, table: Table, tables):
        self.table, self.by_id = table, {t.id: t for t in tables}
        names = short_names(tables)
        self.name, self.header, self.fields, self.linked = names[table.id], [], [], []
        level, seen = [(table, (), "")], {table.id}
        for depth in range(HOPS + 1):
            for t, path, prefix in level:
                self.header += [prefix + c.name for c in t.columns]
                self.fields += [Field(path, c) for c in t.columns]
            found = [(link, path, prefix) for t, path, prefix in level for link in t.links if link.table not in seen]
            times = Counter(link.table for link, _, _ in found)
            # Two links to one table are told apart by their columns: ShipToId.City and BillToId.City.
            level = [(self.by_id[link.table], (*path, link), (names[link.table] if times[link.table] == 1 else prefix + link.column) + ".")
                     for link, path, prefix in found if depth < HOPS]
            seen |= set(times)
            self.linked += [prefix[:-1] for _, _, prefix in level]

    def own(self):
        return range(len(self.table.columns))

    def find(self, name, what="column"):
        from office_tools.analyze_table import find_col
        name = self.plain(str(name or ""))
        try:
            return find_col(self, name, what)
        except ValueError as exc:
            if "ambiguous" in str(exc):  # that word keeps the model from trying again
                raise ValueError(str(exc).replace("ambiguous " + what, f"more than one {what} fits", 1)) from None
            raise

    def name_of(self, i):
        """The column that names what a number stands for: Employees.Name for EmployeeId. None if there is none."""
        path, column = self.fields[i]
        table = self.by_id[path[-1].table] if path else self.table
        link = next((x for x in table.links if x.column == column.name), None)
        target = (self.by_id[link.table], (*path, link)) if link else (table, path) if column.key else None
        name = target and naming(target[0])
        return next((n for n, f in enumerate(self.fields) if name and f == (target[1], name)), None)

    def plain(self, text):
        """Orders.Total -> Total, for the table asked about, and c.Name -> Customers.Name, as in a query that somebody pasted."""
        names = "|".join(re.escape(n) for n in {self.name, self.table.name, self.table.id})
        text = re.sub(rf"(?i)(?<![\w.\]])\[?(?:{names})\]?\.(?=[\w\[])", "", text)
        return re.sub(r"'(?:[^']|\'\')*'|(?<![\w.\]])\[?([^\W\d]\w{0,4})\]?\.\[?([^\W\d]\w*)\]?(?![\w.])", self.aliased, text)

    def aliased(self, m):
        """Customers.Name for c.Name. As it is, if that fits no column, or more than one table."""
        if not m[1] or any(h.casefold().startswith(m[1].casefold() + ".") for h in self.header):
            return m[0]
        hits = [i for i, f in enumerate(self.fields) if f.column.name.casefold() == m[2].casefold()]
        if len(hits) > 1:
            tables = {i: self.by_id[self.fields[i].path[-1].table] if self.fields[i].path else self.table for i in hits}
            initials = [i for i in hits if m[1].casefold() == "".join(re.findall(r"[A-Z]", tables[i].name)).casefold()]
            hits = initials or [i for i in hits if tables[i].name.casefold().startswith(m[1].casefold())]
        return self.header[hits[0]] if len(hits) == 1 else m[0]


def address(text):
    """(server, port) of 'server', 'server\\instance', 'server,1433' or 'tcp:server:1433'."""
    m = re.fullmatch(r"(?:tcp:)?\s*([\w.()-]+)(?:\\([\w$#-]+))?\s*(?:[:,]\s*(\d{1,5}))?", str(text or "").strip(), re.I | re.A)
    if not m or m[3] and not 0 < int(m[3]) < 65536:
        raise ValueError("Write the address like server, server\\instance or server,1433")
    # With a port, nothing has to look up where the instance listens.
    return m[1] + (f"\\{m[2]}" if m[2] and not m[3] else ""), m[3] or "1433"


def error_of(exc):
    """(number, text) of an error from the driver, without the driver's own remarks."""
    args = exc.args[0] if exc.args and isinstance(exc.args[0], tuple) else exc.args
    number = args[0] if args and isinstance(args[0], int) else 0
    text = args[1] if len(args) > 1 else ""
    text = text.decode("utf-8", "replace") if isinstance(text, bytes) else str(text)
    return number, " ".join(text.partition("DB-Lib error")[0].split())[:300]


def refused(exc, server):
    """Why no connection came about, for the admin."""
    number, text = error_of(exc)
    if number == 18456:
        return ("The SQL Server refused the sign-in. Check the login, the password and the name of the database, and that the server "
                "accepts SQL logins and not only Windows accounts.")
    if number == 20009:
        return (f"No SQL Server answers at {server}. Check the address, that TCP/IP is switched on in SQL Server Configuration "
                "Manager, and that the firewall lets port 1433 through.")
    if number == 20002:
        return ("The connection broke off during the sign-in. If this SQL Server can't encrypt, switch Encrypted connection off, "
                "but only inside your own network.")
    return text or f"The address {server} wasn't found."


class Session:
    """One connection for one question. It only takes SELECT."""

    def __init__(self, connection, literal):
        self.connection, self.literal = connection, literal     # literal(value) writes a value the way SQL wants it

    def written(self, sql, params=()):
        """The statement with its values. The driver fills in %s too, but it also takes the start of a column like [%discount] for a place."""
        values = iter(params)
        return re.sub("%[%s]", lambda m: "%" if m[0] == "%%" else self.literal(next(values)), sql)

    def rows(self, sql, params=()):
        if not sql.startswith("SELECT "):
            raise RuntimeError("Only SELECT may be sent")
        sql = self.written(sql, params)
        cursor = self.connection.cursor()
        try:
            cursor.execute(sql)
            return cursor.fetchall()
        except Exception as exc:
            number, text = error_of(exc)
            if number in (20003, 20047):
                raise QueryTimeout(f"the database needed longer than {QUERY_SECONDS} seconds. Ask for less, such as a shorter "
                                 "period in where") from None
            if number in (1205, 1222):
                raise Unavailable(text, "Another program is changing this table right now. Try again in a moment.") from None
            raise Unavailable(text or type(exc).__name__) from None

    def writes(self, chosen=()):
        """What this login could change, "" if nothing."""
        found = self.rows(RIGHTS) + (self.rows(TABLE_RIGHTS, (list(chosen),)) if chosen else [])
        found = sorted({(where, right) for right, where in found if not READING.fullmatch(right)})
        if not found:
            return ""
        some = ", ".join(right + (f" on {where}" if where else "") for where, right in found[:4])
        return (f"This login can do more than read: {some}{' and more' if len(found) > 4 else ''}. Use one that may only read, "
                "made with the script under Make a read-only login.")

    def tables(self, chosen):
        ids, names, found, links = {}, {}, {}, {}
        for oid, schema, table, _, cid, column, kind, length, key in self.rows(COLUMNS, (list(chosen),)):
            ids[oid] = f"{schema}.{table}"
            names[oid, cid] = column
            if kind in KINDS:
                found.setdefault((oid, schema, table), []).append(
                    Column(column, kind, length < 0 or kind in ("text", "ntext", "xml"), bool(key)))
        for oid, column, other, key in self.rows(LINKS):
            if (oid, column) in names and (other, key) in names:
                links.setdefault(oid, []).append(Link(names[oid, column], ids[other], names[other, key]))
        out = []
        for (oid, schema, table), columns in found.items():
            own = {link.column for link in links.get(oid, ())}
            out.append(Table(schema, table, tuple(c._replace(key=c.key or c.name in own) for c in columns), tuple(links.get(oid, ()))))
        return out

    def names_in(self, tables, text):
        """The people and companies of these tables that a text names, with their full names of two words or more."""
        def whole(columns):     # as Unicode, whatever the columns are, and compared byte by byte, which is faster
            both = ",N' ',".join(f"CAST({quoted(c)} AS nvarchar(2000)) COLLATE {EXACT}" for c in columns)
            return f"LTRIM(RTRIM({both if len(columns) == 1 else f'CONCAT({both})'}))"
        found = []
        for t in tables:
            for columns in people(t):
                name = whole(columns)
                # To a collation, đ is a letter of its own and not a d with an accent. The text comes without accents already.
                found.append(f"SELECT DISTINCT TOP (50) {name} AS n FROM {quoted(t.schema)}.{quoted(t.name)} WHERE LEN({name}) BETWEEN 5 AND 200 AND CHARINDEX(N' ',{name})>0"
                             + "".join(f" AND LEN({quoted(c)})>0" for c in columns) +
                             f" AND CHARINDEX(REPLACE(REPLACE({name},N'đ',N'd'),N'Đ',N'd') COLLATE {LOOSE},CAST(%s AS nvarchar(2000)) COLLATE {LOOSE})>0")
        return [n for n, in self.rows(f"SELECT n FROM ({' UNION '.join(found)}) q", [folded(text)] * len(found))] if found else []

    def described(self, tables):
        """The tables with the few texts that a column holds, such as Paid and Unpaid. A filter is right more often with them."""
        end, out = time.monotonic() + 2 * QUERY_SECONDS, []
        for t in tables:
            texts = [c for c in t.columns if c.kind == "text" and not c.long and not c.key]
            keys = [c for c in t.columns if c.key][:1]
            rows = []
            if texts and time.monotonic() < end:
                order = f" ORDER BY {quoted(keys[0].name)} DESC" if keys else ""       # the newest rows, most of the time
                with suppress(ValueError, Unavailable):     # a slow view goes without
                    rows = self.rows(f"SELECT TOP (2000) {','.join(f'CAST({quoted(c.name)} AS nvarchar(100))' for c in texts)}"
                                     f" FROM {quoted(t.schema)}.{quoted(t.name)}{order}")
            few = {}
            for n, c in enumerate(texts):
                found = Counter(unicodedata.normalize("NFC", r[n]).strip() for r in rows if r[n])
                if 0 < len(found) <= FEW and len(rows) >= 3 * len(found) and all(PLAIN.fullmatch(v) for v in found):
                    few[c.name] = tuple(v for v, _ in found.most_common())
            out.append(t._replace(columns=tuple(c._replace(values=few.get(c.name, ())) for c in t.columns)))
        return out


class SqlServer:
    """The saved connection. There is none until an admin has picked tables under Settings > SQL Server."""

    def __init__(self, folder):
        self.path = os.path.join(folder, FILE) if folder else None
        self.lock = threading.Lock()
        self.monthly = {}             # recent monthly query arguments for SQL mode follow-ups
        self.settings = read_json(self.path)
        self.known = self._known()     # the tables as they were last seen, for the tool's description
        self.quiet_until = 0           # after a question that got no answer in time, web searches don't wait for one (lookups.py)

    def _known(self):
        try:
            return [Table(schema, name, tuple(Column(*c[:4], tuple(c[4]) if len(c) > 4 else ()) for c in columns), tuple(Link(*x) for x in links))
                    for schema, name, columns, links in self.settings.get("known", ())]
        except (TypeError, ValueError):
            return []

    @property
    def ready(self):
        return bool(self.known)

    def public(self):
        """For the page. The password never leaves the server."""
        s = self.settings
        return {"set_up": self.ready, "server": s.get("server", ""), "database": s.get("database", ""), "username": s.get("username", ""),
                "encrypt": s.get("encrypt", True), "password_set": bool(s.get("password")), "tables": s.get("tables", [])}

    def complete(self, given):
        """The settings from the page. The saved password is used again only for the same login on the same server."""
        s = {k: str(given.get(k) or "").strip() for k in ("server", "database", "username")}
        address(s["server"])
        if not s["database"]:
            raise ValueError("Which database? Enter its name")
        s["encrypt"] = given.get("encrypt") is not False
        password = given.get("password")
        if password is not None and not isinstance(password, str):
            raise ValueError("The password must be text")
        old = self.settings
        if not password and s["username"] and all(s[k] == old.get(k) for k in ("server", "username")):
            password = old.get("password")
        if s["username"] and not password:
            raise ValueError("Enter the login's password")
        s["password"] = password if s["username"] else ""
        return s

    @contextmanager
    def open(self, settings, patience=12):
        """A session. SQL Server Express closes a database that nobody uses, and refuses those who come back until it is open
        again. So a connection that breaks off is tried again for so many seconds, which is once more if nothing answered."""
        try:
            import pymssql
        except ImportError:
            raise Unavailable(NO_DRIVER) from None
        server, port = address(settings["server"])
        start, pauses = time.monotonic(), [1, 2, 4]
        while True:
            try:
                # Without a login, Windows signs in with the account that this server runs under.
                connection = pymssql.connect(
                    server=server, port=port, database=settings["database"], user=settings["username"] or None,
                    password=settings["password"] or None, encryption="require" if settings["encrypt"] else "request",
                    login_timeout=LOGIN_SECONDS, timeout=QUERY_SECONDS, appname="llm_server", conn_properties=SESSION)
                break
            except Exception as exc:
                number, text = error_of(exc)
                if not pauses or time.monotonic() - start > patience or number == 18456 and "open database" not in text:      # a wrong password twice could lock the login
                    raise Unavailable(refused(exc, settings["server"])) from None  # the driver's own error can hold the login
                time.sleep(pauses.pop(0))
        try:
            yield Session(connection, lambda value: pymssql._mssql.substitute_params("%s", (value,), "UTF-8").decode())
        finally:
            with suppress(Exception):
                connection.rollback()
            with suppress(Exception):
                connection.close()

    def check(self, given):
        """Tries a connection and lists the tables that its login may read."""
        with self.open(self.complete(given), patience=7) as db:     # a wrong address answers slowly, and once is enough
            version, login = db.rows("SELECT CAST(SERVERPROPERTY('ProductMajorVersion') AS int), SUSER_SNAME()")[0]
            found, problem = db.rows(TABLES), db.writes()
        return {"version": f"SQL Server {VERSIONS.get(version, '')}".strip(), "login": login, "problem": problem,
                "tables": [{"id": f"{schema}.{name}", "view": kind.strip() == "V"} for schema, name, kind in found]}

    def save(self, given):
        chosen = given.get("tables")
        if not isinstance(chosen, list) or not all(isinstance(t, str) for t in chosen) or not 0 < len(set(chosen)) <= MAX_TABLES:
            raise ValueError(f"Pick between 1 and {MAX_TABLES} tables")
        s = self.complete(given)
        chosen = sorted(set(chosen))
        with self.open(s, patience=7) as db:
            if problem := db.writes(chosen):
                raise ValueError(problem)
            tables = db.tables(chosen)
            if missing := set(chosen) - {t.id for t in tables}:
                raise ValueError("This login can't read " + ", ".join(sorted(missing)))
            tables = db.described(tables)
        self._keep({**s, "tables": chosen}, tables)

    def _keep(self, settings, tables):
        with self.lock:
            self.monthly.clear()
            self.settings, self.known, self.quiet_until = {**settings, "known": tables}, tables, 0
            if self.path:
                if not os.path.exists(self.path):  # write_json keeps these rights
                    os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))
                write_json(self.path, self.settings)

    def forget(self):
        with self.lock:
            self.monthly.clear()
            self.settings, self.known = {}, []
            if self.path:
                with suppress(FileNotFoundError):
                    os.remove(self.path)

    @contextmanager
    def asking(self):
        """(session, tables) for one question. The rights and the columns are read again, since both can have changed."""
        s, known = self.settings, self.known
        if not known:
            raise Unavailable("No tables have been picked yet.")
        with self.open(s) as db:
            if problem := db.writes(s["tables"]):
                raise Unavailable(problem)
            tables = db.tables(s["tables"])
            if not tables:
                raise Unavailable("The login can't read any of the picked tables any more.")
            if tables == [t._replace(columns=tuple(c._replace(values=()) for c in t.columns)) for t in known]:
                tables = known      # with the few values of a column
            else:
                tables = db.described(tables)
                if self.settings is s:
                    self._keep(s, tables)
            yield db, tables

    def knows(self, search, question):
        """The person or company of the picked tables that a web search would give away, None if there is none."""
        if not any(map(people, self.known)):
            return None
        text = f"{search} {question}"[:2000]
        with self.asking() as (db, tables):
            for name in db.names_in(tables, text):
                parts = words(name)     # most of a name gives it away too: "Bãi Bằng Paper" of a company called Bãi Bằng Paper Ltd
                if parts <= words(text) and len(parts & words(search)) > max(1, len(parts) / 2):
                    return name
        return None

    def status(self):
        """For the self-check: what is wrong with the connection, "" if nothing."""
        try:
            with self.asking() as (db, tables):
                s = self.settings
                tables = db.described(tables)       # new values since the tables were picked
                if self.settings is s and self.ready:
                    self._keep(s, tables)
                return ""
        except (Unavailable, ValueError) as exc:
            return getattr(exc, "detail", str(exc))
