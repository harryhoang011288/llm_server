import asyncio, glob, os, subprocess, sys, threading, time, traceback
import pymssql

def sh(*a):
    r = subprocess.run(a, capture_output=True, text=True, errors="replace"); print("$", *a, "->", r.returncode, r.stdout.strip()[:1500], r.stderr.strip()[:500]); return r.stdout

exe = None
for p in glob.glob(r"C:\Program Files\Microsoft SQL Server\*\Tools\Binn\SqlLocalDB.exe"):
    print("found", p); exe = p
sh(exe, "versions"); sh(exe, "create", "llmtest", "-s"); out = sh(exe, "info", "llmtest")
pipe = next(l.split(":", 1)[1].strip()[3:] for l in out.splitlines() if "np:" in l)
print("pipe", pipe)

class Side(asyncio.Protocol):
    def __init__(self): self.other = None; self.wait = []
    def connection_made(self, t): self.t = t
    def data_received(self, d):
        if self.other: self.other.write(d)
        else: self.wait.append(d)
    def connection_lost(self, e):
        if self.other: self.other.close()

def relay():
    loop = asyncio.ProactorEventLoop(); asyncio.set_event_loop(loop)
    class Front(Side):
        def connection_made(self, t):
            super().connection_made(t); loop.create_task(self.open())
        async def open(self):
            try: tr, back = await loop.create_pipe_connection(Side, pipe)
            except BaseException as e: print('relay', repr(e)); self.t.close(); return
            back.other = self.t; self.other = tr
            for d in self.wait: tr.write(d)
    async def main():
        s = await loop.create_server(Front, "127.0.0.1", 11433); ready.set(); await s.serve_forever()
    loop.run_until_complete(main())
ready = threading.Event(); threading.Thread(target=relay, daemon=True).start(); ready.wait(10)

def con(user=None, password=None, db="master", **k):
    k = {"encryption": "request", "login_timeout": 10, "timeout": 20, **k}
    return pymssql.connect(server="127.0.0.1", port="11433", user=user, password=password, database=db, **k)
def q(c, sql, *p):
    cur = c.cursor(); cur.execute(sql, p or None)
    try: return cur.fetchall()
    except pymssql.OperationalError as e: return "no rows"
def show(title, f):
    try: print("==", title, "->", repr(f())[:1500])
    except BaseException as e: print("==", title, "-> ERR", type(e).__name__, repr(e)[:700])

sqlcmd = next(iter(glob.glob(r"C:\Program Files\Microsoft SQL Server\Client SDK\ODBC\*\Tools\Binn\SQLCMD.EXE")), "sqlcmd")
LDB = r"(localdb)\llmtest"
sh(sqlcmd, "-S", LDB, "-Q", "CREATE LOGIN boss WITH PASSWORD='Bs!12345678x', CHECK_POLICY=OFF; ALTER SERVER ROLE sysadmin ADD MEMBER boss; SELECT SERVERPROPERTY('IsIntegratedSecurityOnly')")
for enc in ("require",):
    os.environ["TDSDUMP"] = f"dump-{enc}.txt"
    show("boss " + enc, lambda: q(con("boss", "Bs!12345678x", encryption=enc), "SELECT SUSER_SNAME()"))
    print("\n".join(l.rstrip() for l in open(f"dump-{enc}.txt", errors="replace") if any(w in l.lower() for w in ("encr", "tls", "ssl", "error", "detected flag")))[:3000])
del os.environ["TDSDUMP"]
import functools
con = functools.partial(con)
a = con("boss", "Bs!12345678x", autocommit=True)
show("windows sign-in", lambda: q(a, "SELECT SUSER_SNAME(), @@VERSION, SERVERPROPERTY('IsIntegratedSecurityOnly'), (SELECT encrypt_option FROM sys.dm_exec_connections WHERE session_id=@@SPID), DB_NAME()"))
for s in ["CREATE DATABASE Shop COLLATE Vietnamese_CI_AS", "CREATE LOGIN reader WITH PASSWORD='Rd!12345678x', CHECK_POLICY=OFF", "CREATE LOGIN writer WITH PASSWORD='Wr!12345678x', CHECK_POLICY=OFF"]:
    show(s[:30], lambda: q(a, s))
b = con("boss", "Bs!12345678x", db="Shop", autocommit=True)
setup = """
CREATE TABLE dbo.Customers(CustomerId int IDENTITY PRIMARY KEY, Name nvarchar(80) NOT NULL, City varchar(40) NULL, Utf varchar(80) COLLATE Latin1_General_100_CI_AS_SC_UTF8 NULL, Latin varchar(40) COLLATE SQL_Latin1_General_CP1_CI_AS NULL, Salary money NULL)
CREATE TABLE dbo.Orders(OrderId int IDENTITY(10248,1) PRIMARY KEY, CustomerId int NOT NULL REFERENCES dbo.Customers(CustomerId), OrderDate datetime NOT NULL, Shipped date NULL, At2 datetime2 NULL, Offs datetimeoffset NULL, T time NULL, Total decimal(18,2) NULL, M money NULL, F float NULL, Paid bit NULL, G uniqueidentifier NULL, X xml NULL, B varbinary(10) NULL, H hierarchyid NULL, [Ngày đặt] date NULL, [Weird]]Name] int NULL, Long nvarchar(max) NULL, Old ntext NULL)
CREATE TABLE dbo.Secret(Id int, Pin nvarchar(20))
CREATE TABLE dbo.Lines(LineId int IDENTITY PRIMARY KEY, OrderId int REFERENCES dbo.Orders(OrderId), Qty int)
INSERT dbo.Customers(Name,City,Utf,Latin,Salary) VALUES (N'Nguyễn Văn Ánh',N'Hà Nội',N'Nguyễn đ ₫ 🙂',N'café',12.5),(N'Trần Thị B',N'Đà Nẵng',N'x',N'O''Brien',7)
INSERT dbo.Orders(CustomerId,OrderDate,Shipped,At2,Offs,T,Total,M,F,Paid,G,X,B,H,[Ngày đặt],[Weird]]Name],Long,Old) VALUES (1,'2026-01-05T23:59:59.997','2026-01-06','2026-01-05T10:11:12.1234567','2026-01-05T23:30:00+07:00','10:11:12',1234567890123456.78,99.9999,0.1,1,NEWID(),N'<a>đ</a>',0x0102,'/1/','2026-02-03',5,REPLICATE(CAST(N'đ' AS nvarchar(max)),9000),N'cũ'),(2,'2026-02-01',NULL,NULL,NULL,NULL,NULL,NULL,NULL,0,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL)
INSERT dbo.Lines(OrderId,Qty) VALUES (10248,3),(10248,4),(10249,5)
"""
show("setup", lambda: q(b, setup))
show("view", lambda: q(b, "CREATE VIEW dbo.Sales AS SELECT c.Name, o.Total FROM dbo.Orders o JOIN dbo.Customers c ON c.CustomerId=o.CustomerId"))
show("proc", lambda: q(b, "CREATE PROCEDURE dbo.Boom AS DELETE dbo.Lines"))
show("users", lambda: q(b, "CREATE USER reader FOR LOGIN reader; CREATE USER writer FOR LOGIN writer; GRANT SELECT ON dbo.Orders TO reader; GRANT SELECT ON dbo.Customers(CustomerId,Name,City,Utf,Latin) TO reader; GRANT SELECT ON dbo.Sales TO reader; GRANT SELECT, INSERT ON dbo.Orders TO writer; ALTER ROLE db_datareader ADD MEMBER writer"))
show("reader login", lambda: q(con("reader", "Rd!12345678x", "Shop"), "SELECT SUSER_SNAME(), (SELECT net_transport FROM sys.dm_exec_connections WHERE session_id=@@SPID)"))
show("reader login plain", lambda: q(con("reader", "Rd!12345678x", "Shop"), "SELECT SUSER_SNAME(), USER_NAME()"))
show("wrong password", lambda: con("reader", "nope", "Shop"))
show("wrong db", lambda: con("reader", "Rd!12345678x", "Nope"))
show("no server", lambda: pymssql.connect(server="127.0.0.1", port="1", user="x", password="y", login_timeout=5))
show("no host", lambda: pymssql.connect(server="nohost.invalid", port="1433", user="x", password="y", login_timeout=5))
for who, pw in (("reader", "Rd!12345678x"), ("writer", "Wr!12345678x")):
    r = con(who, pw, "Shop")
    show(who + " db perms", lambda: q(r, "SELECT permission_name FROM fn_my_permissions(NULL,'DATABASE')"))
    show(who + " server perms", lambda: q(r, "SELECT permission_name FROM fn_my_permissions(NULL,'SERVER')"))
    show(who + " objects", lambda: q(r, "SELECT s.name,o.name,o.type,HAS_PERMS_BY_NAME(QUOTENAME(s.name)+'.'+QUOTENAME(o.name),'OBJECT','SELECT'),HAS_PERMS_BY_NAME(QUOTENAME(s.name)+'.'+QUOTENAME(o.name),'OBJECT','INSERT') FROM sys.objects o JOIN sys.schemas s ON s.schema_id=o.schema_id WHERE o.type IN ('U','V') AND o.is_ms_shipped=0"))
    show(who + " columns", lambda: q(r, "SELECT o.name,c.name,TYPE_NAME(c.system_type_id),c.max_length,HAS_PERMS_BY_NAME(QUOTENAME(s.name)+'.'+QUOTENAME(o.name),'OBJECT','SELECT',c.name,'COLUMN'),HAS_PERMS_BY_NAME(QUOTENAME(s.name)+'.'+QUOTENAME(o.name),'OBJECT','SELECT',QUOTENAME(c.name),'COLUMN') FROM sys.columns c JOIN sys.objects o ON o.object_id=c.object_id JOIN sys.schemas s ON s.schema_id=o.schema_id WHERE o.type IN ('U','V') AND o.is_ms_shipped=0 ORDER BY o.name,c.column_id"))
    show(who + " fks", lambda: q(r, "SELECT OBJECT_NAME(parent_object_id),OBJECT_NAME(referenced_object_id),parent_column_id,referenced_column_id FROM sys.foreign_key_columns"))
    show(who + " pk", lambda: q(r, "SELECT OBJECT_NAME(ic.object_id),ic.column_id FROM sys.index_columns ic JOIN sys.indexes i ON i.object_id=ic.object_id AND i.index_id=ic.index_id WHERE i.is_primary_key=1"))
r = con("reader", "Rd!12345678x", "Shop")
show("types", lambda: q(r, "SELECT OrderDate,Shipped,At2,Offs,T,Total,M,F,Paid,G,X,B,LEN(Long),Old,[Ngày đặt],[Weird]]Name] FROM dbo.Orders"))
show("text raw", lambda: q(r, "SELECT Name,City,Utf,Latin FROM dbo.Customers"))
show("text cast", lambda: q(r, "SELECT CAST(Name AS nvarchar(4000)),CAST(City AS nvarchar(4000)),CAST(Utf AS nvarchar(4000)),CAST(Latin AS nvarchar(4000)) FROM dbo.Customers"))
import unicodedata as u
for v in ("Hà Nội", "Đà Nẵng"):
    for f in ("NFC", "NFD"):
        show(f"cp1258 = {v} {f}", lambda: q(r, "SELECT COUNT(*) FROM dbo.Customers WHERE City=%s", u.normalize(f, v)))
        show(f"cp1258 LIKE {v} {f}", lambda: q(r, "SELECT COUNT(*) FROM dbo.Customers WHERE City LIKE %s", "%" + u.normalize(f, v)[2:] + "%"))
        show(f"cp1258 IN {v} {f}", lambda: q(r, "SELECT COUNT(*) FROM dbo.Customers WHERE City IN %s", (u.normalize(f, v), "x")))
show("nvarchar =", lambda: q(r, "SELECT COUNT(*) FROM dbo.Customers WHERE Name=%s", "nguyễn văn ánh"))
show("quote", lambda: q(r, "SELECT Name FROM dbo.Customers WHERE Latin=%s", "O'Brien"))
show("quote2", lambda: q(r, "SELECT %s", "'; SELECT 1 --\u02bc\u2019\x00z"))
show("salary denied", lambda: q(r, "SELECT Salary FROM dbo.Customers"))
show("secret denied", lambda: q(r, "SELECT * FROM dbo.Secret"))
show("lines denied", lambda: q(r, "SELECT * FROM dbo.Lines"))
show("write denied", lambda: q(r, "DELETE dbo.Orders"))
show("proc denied", lambda: q(r, "EXEC dbo.Boom"))
show("view ok", lambda: q(r, "SELECT * FROM dbo.Sales"))
def slow():
    t = time.time()
    c = con("reader", "Rd!12345678x", "Shop", timeout=3)
    try: return q(c, "SELECT COUNT_BIG(*) FROM sys.all_columns a, sys.all_columns b, sys.all_columns c, sys.all_columns d")
    finally: print("   took", round(time.time() - t, 1))
show("timeout", slow)
time.sleep(1)
show("still running?", lambda: q(a, "SELECT COUNT(*) FROM sys.dm_exec_requests r JOIN sys.dm_exec_sessions s ON s.session_id=r.session_id WHERE s.login_name='reader'"))
def locked():
    w = con("boss", "Bs!12345678x", db="Shop"); q(w, "UPDATE dbo.Orders SET Total=1")
    c = con("reader", "Rd!12345678x", "Shop"); q(c, "SET LOCK_TIMEOUT 2000")
    t = time.time()
    try: return q(c, "SELECT * FROM dbo.Orders")
    finally: print("   took", round(time.time() - t, 1)); w.rollback()
show("locked", locked)
show("iso", lambda: q(r, "SELECT CONVERT(char(7),OrderDate,126),CONVERT(char(10),OrderDate,126),CONCAT(YEAR(DATEADD(day,26-DATEPART(iso_week,OrderDate),OrderDate)),'-W',RIGHT(CONCAT('0',DATEPART(iso_week,OrderDate)),2)) FROM dbo.Orders"))
show("money math", lambda: q(r, "SELECT SUM(Total),SUM(CAST(M AS decimal(38,4))),AVG(CAST(CustomerId AS decimal(38,10))),SUM(F),SUM(SUM(Total)) OVER(),COUNT(*) OVER() FROM dbo.Orders GROUP BY CustomerId"))
show("grouping", lambda: q(r, "SELECT k,a,GROUPING(a),SUM(v),COUNT_BIG(*) FROM (SELECT CONVERT(char(7),t0.OrderDate,126) AS k, t1.City AS a, t0.Total AS v FROM dbo.Orders AS t0 LEFT JOIN dbo.Customers AS t1 ON t1.CustomerId=t0.CustomerId) q GROUP BY GROUPING SETS ((k,a),(k))"))
show("text group", lambda: q(r, "SELECT k, COUNT_BIG(*), COUNT(DISTINCT k) FROM (SELECT CAST(Long AS nvarchar(max)) AS k FROM dbo.Orders) q GROUP BY k"))
show("rowcount set", lambda: q(r, "SET LOCK_TIMEOUT 5000; SET DEADLOCK_PRIORITY LOW"))
show("two statements", lambda: q(r, "SELECT 1; SELECT 2"))
show("bad column", lambda: q(r, "SELECT Nope FROM dbo.Orders"))
show("divide", lambda: q(r, "SELECT CAST('x' AS int)"))
show("accent", lambda: q(r, "SELECT COUNT(*) FROM dbo.Customers WHERE Name COLLATE Latin1_General_100_CI_AI LIKE %s", "%nguyen van%"))
show("compat", lambda: q(r, "SELECT compatibility_level, collation_name FROM sys.databases WHERE name=DB_NAME()"))
for enc in ("off", "request", "require"):
    show("encryption " + enc, lambda: q(con("boss", "Bs!12345678x", db="master", encryption=enc), "SELECT encrypt_option FROM sys.dm_exec_connections WHERE session_id=@@SPID"))
open("ftds.conf", "w").write("[global]\n\tca file = system\n\tcheck certificate hostname = yes\n")
os.environ["FREETDSCONF"] = os.path.abspath("ftds.conf")
show("checked certificate", lambda: q(con("reader", "Rd!12345678x", "Shop"), "SELECT 1"))
sys.stdout.flush(); os._exit(0)
