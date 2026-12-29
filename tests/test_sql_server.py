"""The connection to a SQL Server: who may set it up and use it, where its login stays, and what the model is offered.
What a real SQL Server answers is tried in test_sql_server_real.py."""
import datetime as dt
import json
import os
import threading
import time
import zipfile
from contextlib import contextmanager
from decimal import Decimal
from types import SimpleNamespace

import pytest

from conftest import FAKE_ENGINE, FAKES, set_password
from llmserver import lookups, office_chat, sql_lookup, sql_server, sql_tool, state
from llmserver.planning import PlanOptions
from llmserver.sql_server import Column, Link, SqlServer, Table, Unavailable, address
from llmserver.tool_loop import stream_with_tools
from llmserver.tool_registry import ToolRegistry
from llmserver.tool_routing import shortlist
from llmserver.tool_schema import server_spec
from llmserver.tools import ToolContext
from test_adaptive_plans import Script, call
from tools import benchmark_database

PASSWORD = "Reader-for-tests-1"
GIVEN = dict(server="shop.local", database="Shop", username="reader", password=PASSWORD, tables=["dbo.Orders", "dbo.Customers"])
CUSTOMERS = Table("dbo", "Customers", (Column("CustomerId", "int", key=True), Column("City", "nvarchar")))
ORDERS = Table("dbo", "Orders", (Column("OrderId", "int", key=True), Column("OrderDate", "datetime"), Column("Total", "decimal"), Column("Paid", "bit"),
                                 Column("CustomerId", "int", key=True)), (Link("CustomerId", "dbo.Customers", "CustomerId"),))
MEMBER = dict(role="member", limits=dict(web=True, tools=None, database=False))


@pytest.fixture
def driver(monkeypatch):
    monkeypatch.syspath_prepend(str(FAKES / "driver"))
    monkeypatch.delitem(__import__("sys").modules, "pymssql", raising=False)
    yield
    __import__("sys").modules.pop("pymssql", None)


@pytest.fixture
def database(monkeypatch):
    found = SqlServer(None)
    found._keep({"server": "shop.local", "tables": ["dbo.Customers", "dbo.Orders"]}, [CUSTOMERS, ORDERS])
    monkeypatch.setattr(state, "DATABASE", found)
    return found


@pytest.mark.parametrize("error,waits", [
    ((20002, b"Adaptive Server connection failed"), True), ((18456, b"Cannot open database \"Shop\" requested by the login."), True), ((18456, b"Login failed for user"), False)])
def test_a_connection_that_breaks_off_is_tried_again(driver, monkeypatch, error, waits):
    """In two of eight rounds with a real SQL Server, one more try after a second came too early for a database that was asleep."""
    import pymssql
    database, connect, tried = SqlServer(None), pymssql.connect, []
    database.save(GIVEN)

    def broken(**given):
        tried.append(given)
        now[0] += seconds
        if len(tried) < good:
            raise pymssql.OperationalError(error)
        return connect(**given)

    def ask():
        with database.asking():
            pass
    monkeypatch.setattr(pymssql, "connect", broken)
    monkeypatch.setattr(sql_server.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(sql_server.time, "sleep", lambda pause: now.append(now.pop() + pause))
    # Refused at once: up to four tries. No answer for 8 seconds: a question tries once more, the settings page doesn't.
    for use, seconds, most in ((ask, 0, 4), (ask, 8, 2), (lambda: database.save(GIVEN), 0, 4), (lambda: database.check(GIVEN), 0, 4), (lambda: database.check(GIVEN), 8, 1)):
        for good in (1, 2, 4, 9):
            now = [100.0]
            tried.clear()
            try:
                use()
                assert good == 1 or waits and good <= most
            except Unavailable:
                assert good > (most if waits else 1)
            assert len(tried) == min(good, most if waits else 1) and now[0] <= 118


# ---------------------------------------------------------------- the settings
def test_the_login_stays_in_its_own_file(driver, tmp_path):
    database = SqlServer(str(tmp_path))
    assert not database.ready and database.public()["tables"] == []
    database.save(GIVEN)
    path = tmp_path / sql_server.FILE
    assert os.listdir(tmp_path) == [sql_server.FILE] and json.loads(path.read_text(encoding="utf-8"))["password"] == PASSWORD
    assert os.name == "nt" or path.stat().st_mode & 0o077 == 0
    again = SqlServer(str(tmp_path))
    assert again.ready and again.known == database.known and [t.id for t in again.known] == ["dbo.Customers", "dbo.Orders"]
    assert PASSWORD not in json.dumps(again.public()) and again.public()["password_set"]
    again.forget()
    assert not path.exists() and not again.ready and not SqlServer(str(tmp_path)).ready


def test_a_saved_password_only_goes_where_it_was_meant_for(driver, tmp_path):
    database = SqlServer(str(tmp_path))
    database.save(GIVEN)
    assert database.check({**GIVEN, "password": None})["login"] == "reader"
    for change in ({"server": "other.local"}, {"username": "somebody"}):
        with pytest.raises(ValueError, match="password"):
            database.check({**GIVEN, "password": None, **change})


@pytest.mark.parametrize("change,problem", [
    ({"tables": []}, "Pick between"), ({"tables": "dbo.Orders"}, "Pick between"), ({"tables": [f"dbo.T{i}" for i in range(41)]}, "Pick between"),
    ({"tables": ["dbo.Orders", "dbo.Secret"]}, "can't read dbo.Secret"), ({"username": "writer"}, "can do more than read: INSERT"),
    ({"server": "shop.local; DROP"}, "Write the address"), ({"server": ""}, "Write the address"), ({"database": ""}, "Which database"), ({"password": 5}, "must be text")])
def test_wrong_settings_are_not_saved(driver, tmp_path, change, problem):
    with pytest.raises(ValueError, match=problem):
        SqlServer(str(tmp_path)).save({**GIVEN, **change})
    assert not os.listdir(tmp_path)


def test_addresses():
    assert address("srv") == ("srv", "1433") and address(" 10.0.0.5,1500 ") == ("10.0.0.5", "1500") and address("tcp:srv:1433") == ("srv", "1433")
    assert address("srv\\SQLEXPRESS") == ("srv\\SQLEXPRESS", "1433") and address("srv\\SQLEXPRESS,1500") == ("srv", "1500")


def test_what_went_wrong_is_for_the_admin(driver, database, monkeypatch):
    with pytest.raises(Unavailable) as exc:
        SqlServer(None).check({**GIVEN, "server": "elsewhere.local"})
    assert "elsewhere.local" in exc.value.detail and "elsewhere" not in str(exc.value) and exc.value.__suppress_context__
    monkeypatch.setitem(__import__("sys").modules, "pymssql", None)
    with pytest.raises(Unavailable) as exc:
        SqlServer(None).check(GIVEN)
    assert "newest installer" in exc.value.detail


# ---------------------------------------------------------------- who may ask
def test_members_need_a_switch_of_their_own(database):
    registry = ToolRegistry(None, None)

    def has(user):
        return "query_database" in [t.name for t in registry.for_user(user)]
    allowed = {**MEMBER, "limits": {**MEMBER["limits"], "database": True}}
    assert has({"role": "admin"}) and not has(MEMBER) and has(allowed)
    allowed["limits"]["tools"] = ["calculator"]     # a list from before there was this tool
    assert has(allowed)
    registry.set_enabled("query_database", False)
    assert not has({"role": "admin"}) and not has(allowed)
    registry.set_enabled("query_database", True)
    database.forget()
    assert not has({"role": "admin"}) and not has(allowed)


def test_from_the_settings_to_an_answer(make_server, tmp_path):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--backup-dir", tmp_path / "backups", env={"PYTHONPATH": str(FAKES / "driver")})
    set_password(s, "admin-password-1")
    question = 'tool:query_database {"operation": "total", "table": "Orders", "column": "Total"}'
    assert "query_database" not in s.get("/api/tools").text.partition('"available":true')[0] and not s.get("/api/database").json()["set_up"]
    found = s.post("/api/database/check", json=GIVEN).raise_for_status().json()
    assert found["version"] == "SQL Server 2022" and [t["id"] for t in found["tables"]] == ["dbo.Customers", "dbo.Orders"]
    assert s.post("/api/database/check", json={**GIVEN, "password": "wrong"}).status_code == 502
    assert s.client.put("/api/database", json={**GIVEN, "username": "writer"}).status_code == 400
    saved = s.client.put("/api/database", json=GIVEN).raise_for_status().json()
    assert saved["set_up"] and saved["tables"] == ["dbo.Customers", "dbo.Orders"]
    answer = s.chat(question, server_tools=True).raise_for_status().json()["choices"][0]["message"]["content"]
    sent = s.engine_requests()[-1]
    assert "query_database" in json.dumps(sent) or "1,250.5" in answer

    # SQL mode: only these tables, whatever else the request asks for, and the statement that ran
    text, events = s.stream(question, database_only=True, web_search=True, knowledge_base=True, server_tools=True)
    looked = [e["search"] for e in events if e.get("search", {}).get("status") == "done"]
    assert text and [e["tool"] for e in looked] == ["query_database"]
    assert looked[0]["sql"][0].startswith("SELECT SUM(v)") and "\nFROM [dbo].[Orders]" in looked[0]["sql"][0]
    asked = [r for r in s.engine_requests() if "SQL mode is on" in json.dumps(r)]
    assert asked and all(set(r["tools"]) <= {"query_database", "calculator"} for r in asked if r.get("tools"))
    helper = {"type": "function", "function": {"name": "helper", "parameters": {"type": "object"}}}
    for extra in (dict(tools=[helper]), dict(tool_choice="none")):
        response = s.chat("How many orders?", database_only=True, **extra)
        assert response.status_code == 400 and "SQL mode" in response.text
    assert "999" not in s.chat("repeat:There are 999 orders.", database_only=True).raise_for_status().json()["choices"][0]["message"]["content"]
    listed = next(t for t in s.get("/api/tools").json()["tools"] if t["name"] == "query_database")
    assert listed["tables"][1] == {"name": "Orders", "columns": ["OrderId", "OrderDate", "Total", "Status"]}

    s.post("/api/users", json={"username": "maria", "password": "maria-password-1"}).raise_for_status()
    maria = s.login("maria", "maria-password-1")
    assert "query_database" not in maria.get("/api/tools").text
    refused = s.chat("How many orders?", client=maria, database_only=True)
    assert refused.status_code == 403 and "SQL mode needs" in refused.text
    for method, path in (("GET", "/api/database"), ("PUT", "/api/database"), ("DELETE", "/api/database"), ("POST", "/api/database/check")):
        assert maria.request(method, path, json=GIVEN).status_code == 403
    users = s.get("/api/users").json()
    assert users["database"] and "query_database" not in users["tools"]
    uid = next(u["id"] for u in users["users"] if u["username"] == "maria")
    s.client.patch(f"/api/users/{uid}", json={"limits": {"database": True}}).raise_for_status()
    assert "query_database" in maria.get("/api/tools").text

    checks = {c["id"]: c for c in s.get("/api/selfcheck").json()["checks"]}
    assert checks["database"]["status"] == "ok"
    log = s.get("/api/users/log").json()["entries"]
    assert any(e["action"] == "Connected SQL Server tables" and "dbo.Orders" in e["about"] for e in log)
    # The password is in one file only: not in an answer, a log or a backup.
    s.post("/api/backups").raise_for_status()
    archive, = (tmp_path / "backups").glob("llm-backup-*.zip")
    with zipfile.ZipFile(archive) as z:
        assert not any(sql_server.FILE in n or PASSWORD.encode() in z.read(n) for n in z.namelist())
    holding = [p.name for p in s.dir.rglob("*") if p.is_file() and p.suffix != ".zip" and PASSWORD.encode() in p.read_bytes()]
    assert holding == [sql_server.FILE] and PASSWORD not in s.get("/api/database").text
    assert not s.client.delete("/api/database").raise_for_status().json()["set_up"]
    assert not (s.config.parent / sql_server.FILE).exists() and "query_database" not in maria.get("/api/tools").text


# ---------------------------------------------------------------- what the model is offered
def test_the_model_knows_the_tables(database):
    tool = ToolRegistry(None, None).tools["query_database"]
    fn = tool.spec()["function"]
    assert "- Orders: OrderId, OrderDate (date), Total, Paid (yes/no), CustomerId > Customers" in fn["description"]
    assert fn["parameters"]["properties"]["table"]["enum"] == ["Customers", "Orders"]
    many = [Table("dbo", f"Table{i}", tuple(Column(f"Column{j}", "int") for j in range(30))) for i in range(30)]
    text = sql_tool.in_words(many)
    assert len(text) < 1000 and "Table29" in text and "Column1" not in text and "describe first" in text
    database.forget()
    assert "Orders" not in json.dumps(tool.spec()) and "enum" not in tool.spec()["function"]["parameters"]["properties"]["table"]


def test_names_of_the_same_table_in_two_schemas():
    twice = [ORDERS, ORDERS._replace(schema="old"), CUSTOMERS]
    assert list(sql_server.short_names(twice).values()) == ["dbo.Orders", "old.Orders", "Customers"]
    assert sql_lookup.pick(twice, "old.orders").schema == "old" and sql_lookup.pick(twice, "[dbo].[Customers]") is CUSTOMERS
    with pytest.raises(ValueError, match="Tables: dbo.Orders, old.Orders, Customers"):
        sql_lookup.pick(twice, "Orders")


@pytest.mark.parametrize("ask,file", [
    ("Tổng doanh thu tháng này là bao nhiêu?", False), ("How many orders are unpaid?", False), ("Show me the ten largest orders", False),
    ("Xuất danh sách khách hàng ở Hà Nội ra file Excel", True), ("Export all unpaid orders to Excel", True)])
def test_a_file_is_only_offered_when_somebody_asks(database, ask, file):
    tools = {t.name: t for t in ToolRegistry(None, None).for_user({"role": "admin"})}
    messages = [{"role": "user", "content": ask}]
    assert "query_database" in shortlist(tools, messages, SimpleNamespace(files=[]))
    spec = server_spec(tools["query_database"], messages, SimpleNamespace(files=[]))
    assert ("excel" in spec["function"]["parameters"]["properties"]) == file
    assert "excel" in server_spec(tools["query_database"], [], SimpleNamespace(files=[]))["function"]["parameters"]["properties"]


@pytest.mark.parametrize("ask", [
    "Tổng doanh thu theo khách hàng tháng 12", "Lọc các đơn hàng chưa thanh toán", "Xuất danh sách khách hàng ở Hà Nội ra Excel", "Top 10 khách hàng theo doanh thu",
    "Total sales by month in 2026", "Export all unpaid orders to Excel", "Count the orders by status", "Filter the orders where Total > 1000 and save as Excel"])
def test_the_office_steps_leave_questions_without_a_file_to_the_chat(database, monkeypatch, ask):
    registry = ToolRegistry(None, None)
    monkeypatch.setattr(state, "TOOLS", registry)
    monkeypatch.setattr(state, "FILES", SimpleNamespace(get=lambda *_: None))
    admin = {"role": "admin", "id": "local"}
    assert office_chat.OfficeChat.for_request(admin, [{"role": "user", "content": ask}], [], helpers=registry.for_user(admin)) is None


def test_a_calculation_keeps_the_tables_on_offer(database):
    tools = {t.name: t for t in ToolRegistry(None, None).for_user({"role": "admin"})}
    assert set(shortlist(tools, [{"role": "user", "content": "Calculate 14% of 510"}], SimpleNamespace(files=[]))) == {"calculator", "query_database"}


def test_the_saved_file_completes_the_plan(database, monkeypatch):
    """The plan had a step for the file, and the model was asked to make it a second time from the few rows it had seen."""
    tools = ToolRegistry(None, None)
    monkeypatch.setattr(state, "TOOLS", tools)

    def rows(args, ctx):
        ctx.made.append(dict(name="Orders.xlsx", url="/api/files/1", id="1"))
        return "Orders: 900 rows"
    monkeypatch.setattr(tools.tools["query_database"], "func", rows)
    plan = json.dumps(["[query_database] Find the unpaid orders", "[make_file] Save the orders", "[answer] Say that it is ready"])
    script = Script(plan, call("query_database", operation="rows", table="Orders", excel=True), "The file is ready.")
    events = list(stream_with_tools(script, [{"role": "user", "content": "Export the unpaid orders to an Excel file"}], threading.Event(),
                                    server_tools=tools.for_user({"role": "admin"}), task_plan=PlanOptions("standard")))
    done = next(e["search"] for e in events if isinstance(e, dict) and e.get("search", {}).get("status") == "done")
    report = next(e["assessment"] for e in events if isinstance(e, dict) and "assessment" in e)
    assert done["files"][0]["name"] == "Orders.xlsx" and done["also_completed"]
    assert report["state"] == "done" and not report["notes"], report
    assert len(script.calls) == 3


# ---------------------------------------------------------------- the SELECT
def test_every_name_comes_from_the_catalog():
    odd = Table("dbo", "Odd]Table %", (Column("Rate %", "int"), Column("x]; DROP TABLE y --", "nvarchar")))
    source = sql_server.Source(odd, [odd])
    select = sql_lookup.Select(source)
    assert select.value(0) == "t0.[Rate %%]" and select.body() == " FROM [dbo].[Odd]]Table %%] AS t0"
    assert select.value(1) == "t0.[x]]; DROP TABLE y --]"
    select.add(1, "=", "a'; DROP TABLE y --")
    assert "DROP TABLE y --'" not in select.body() and select.params == ["a'; DROP TABLE y --"]


def test_two_links_to_one_table():
    towns = Table("dbo", "Towns", (Column("Id", "int", key=True), Column("Name", "nvarchar")))
    trips = Table("dbo", "Trips", (Column("FromId", "int"), Column("ToId", "int")), (Link("FromId", "dbo.Towns", "Id"), Link("ToId", "dbo.Towns", "Id")))
    source = sql_server.Source(trips, [towns, trips])
    assert source.header == ["FromId", "ToId", "FromId.Id", "FromId.Name", "ToId.Id", "ToId.Name"]
    with pytest.raises(ValueError, match="more than one column fits 'Name'"):
        source.find("Name")
    select = sql_lookup.Select(source)
    assert [select.value(source.find(n)) for n in ("ToId.Name", "FromId.Name")] == ["t1.[Name]", "t2.[Name]"]


@pytest.mark.parametrize("where,problem", [
    ("Total > 25.000", "read in two ways. Write 25000 or 25"), ("Total > many", "compare it with a plain number"), ("Total > 5%", "plain number"),
    ("OrderDate > 5/1/2026", "YYYY-MM-DD"), ("OrderDate = yesterday", "YYYY-MM-DD"), ("Paid = maybe", "yes or no"), ("Paid > 1", "yes or no"),
    ("Nothing = 1", "no column"), ("Total", "can't read the condition"), ("Total = 1 or OrderId = 2", "'or' isn't supported"), ("Customers.City in ()", "list the values")])
def test_unclear_filters_are_refused(database, where, problem):
    with pytest.raises(ValueError, match=problem):
        sql_lookup.Lookup(None, [CUSTOMERS, ORDERS], dict(operation="rows", table="Orders", where=where), None)


# ---------------------------------------------------------------- calls as a small model makes them (tools/benchmark_database.py)
class Sent:
    """Takes the place of the database: keeps what is sent, and finds nothing."""

    def __init__(self):
        self.sql = []

    def written(self, sql, params=()):
        for value in params:
            sql = sql.replace("%s", repr(value), 1)
        return sql

    def rows(self, sql, params=()):
        self.sql.append(sql)
        return [(None, 1, 1)] if ",COUNT_BIG(*),COUNT_BIG(v) FROM (" in sql else [(0,)] if sql.startswith("SELECT COUNT_BIG(CASE") else []


def looked_up(asked="", tables=(), **args):
    db = Sent()
    lookup = sql_lookup.Lookup(db, tables or [NAMED_CUSTOMERS, ORDERS], args, ToolContext(None, None, asked) if asked else None)
    return lookup, lookup.run(), db.sql


NAMED_CUSTOMERS = CUSTOMERS._replace(columns=(*CUSTOMERS.columns, Column("TenKH", "nvarchar")))
PRODUCTS = Table("dbo", "SanPham", (Column("MaSP", "int", key=True), Column("TenSP", "nvarchar"), Column("DonGia", "money"), Column("NgayNhap", "date")))
LINES = Table("dbo", "OrderLines", (Column("LineId", "int", key=True), Column("OrderId", "int", key=True), Column("MaSP", "int", key=True), Column("Quantity", "int"),
                                    Column("Price", "money")), (Link("OrderId", "dbo.Orders", "OrderId"), Link("MaSP", "dbo.SanPham", "MaSP")))
SHOP = [NAMED_CUSTOMERS, LINES, ORDERS, PRODUCTS]


@pytest.mark.parametrize("args", [dict(columns=["OrderId", "Total"], function="sum"), dict(columns=["Total"]), dict(function="sum"), dict(column="Total")])
def test_the_amount_can_stand_in_the_wrong_place(args):
    assert "SUM(v)" in looked_up(operation="group", table="Orders", by="CustomerId", **args)[2][0]


@pytest.mark.parametrize("asked, function, column", [
    ("So sánh doanh thu quý 2 và quý 3", "sum", "ThanhTien"), ("Revenue by order?", None, "ThanhTien"), ("Doanh thu là bao nhiêu?", None, "ThanhTien"), ("How many units did we sell?", "sum", "SoLuong"),
    ("Bán được số lượng bao nhiêu?", "sum", "SoLuong"), ("How many orders brought in money?", None, None), ("Có bao nhiêu đơn có doanh thu?", None, None), ("Total?", "sum", "")])
def test_the_question_names_the_amount(asked, function, column):
    """The 4B left the column out and gave up after "name the amount in column"."""
    lines = Table("dbo", "ChiTiet", (Column("MaCT", "int", key=True), Column("MaHD", "int", key=True), Column("SoLuong", "int"), Column("DonGia", "money"), Column("ThanhTien", "money")))
    if column == "":
        with pytest.raises(ValueError, match="name the amount in column"):
            looked_up(asked, [lines], operation="group", table="ChiTiet", by="MaHD", function=function)
    else:
        assert looked_up(asked, [lines], operation="group", table="ChiTiet", by="MaHD", function=function)[0].args["column"] == column


def test_which_one_sold_least_is_asked_of_the_sums():
    least = dict(operation="top", table="OrderLines", column="Quantity", function="min", order="asc")
    for args in (least, {**least, "operation": "group", "by": "SanPham.TenSP"}):
        lookup, text, _ = looked_up("Sản phẩm nào bán được ít nhất theo số lượng?", SHOP, **{**args, "columns": ["Quantity"]})
        assert lookup.args["function"] == "sum" and lookup.args["operation"] == "group"
    assert looked_up("Smallest order line of each product", SHOP, **{**least, "operation": "group", "by": "SanPham.TenSP"})[0].args["function"] == "min"


def test_a_date_is_not_added_up():
    lookup = looked_up("Doanh thu theo quý", operation="group", table="Orders", column="OrderDate", function="sum", by="OrderDate", period="quarter")[0]
    assert (lookup.args["column"], lookup.args["period"]) == ("Total", "quarter")


def test_a_period_is_not_dropped():
    for operation in ("top", "total", "rows"):
        with pytest.raises(ValueError, match="put it in where, such as \"OrderDate = 20"):
            looked_up(operation=operation, table="Orders", column="Total", function="sum", period="year")
    assert looked_up(operation="top", table="Orders", column="Total", period="year", where="OrderDate = 2026")


@pytest.mark.parametrize("operation", ["top", "total"])
def test_the_best_of_a_group_is_a_group(operation):
    """Asked for the product that sells best, the 4B wrote top with by, and got the largest single line."""
    assert "GROUP BY k ORDER BY f DESC" in looked_up(operation=operation, table="Orders", by="CustomerId", column="Total", limit=1)[2][0]


@pytest.mark.parametrize("asked,column,by", [
    ("Sản phẩm nào bán chạy nhất?", "Quantity", "SanPham.TenSP"), ("Which order line is the largest?", "Quantity", None), ("What was the largest order?", "Quantity", None),
    ("Which sản phẩm costs most?", "Price", None), ("Which customers buy most?", "Quantity", "Customers.TenKH"), ("Which city buys most?", "Quantity", "City"),
    ("Tháng nào bán chạy nhất?", "Quantity", "Orders.OrderDate"), ("Show the 5 largest", "Quantity", None), ("", "Quantity", None)])
def test_the_best_product_is_not_the_largest_line(asked, column, by):
    lookup, text, sql = looked_up(asked, SHOP, operation="top", table="OrderLines", column=column, limit=1)
    assert lookup.args["operation"] == ("group" if by else "top") and (not by or lookup.args["by"].endswith(by) and "SUM(v)" in sql[0] and "added up for each" in text)


@pytest.mark.parametrize("asked,args,order", [
    ("Which product sold least?", dict(limit=1), "ELSE 0 END, f, k"), ("Which product sold least?", dict(order="desc", limit=1), "ELSE 0 END, f, k"),
    ("Sản phẩm bán ít nhất?", dict(order="desc"), "f DESC, k"), ("Which product sold most?", dict(order="asc", limit=3), "f DESC, k"), ("By product", dict(order="asc"), "ELSE 0 END, f, k")])
def test_the_lowest_comes_first_when_asked_for(asked, args, order):
    assert looked_up(asked, SHOP, operation="group", table="OrderLines", by="SanPham.TenSP", column="Quantity", **args)[2][0].endswith(order)


def test_lines_have_the_date_of_their_order():
    for args in (dict(where="2026"), dict(where="quý 2 2026")):
        lookup, _, sql = looked_up("", SHOP, operation="total", table="OrderLines", column="Quantity", **args)
        assert lookup.source.header[lookup.conditions[0][0]] == "Orders.OrderDate" and "JOIN [dbo].[Orders]" in sql[0]       # not the day a product came in
    assert looked_up("", SHOP, operation="group", table="OrderLines", column="Quantity", period="month")[0].args["by"] == "Orders.OrderDate"


@pytest.mark.parametrize("by,period", [("quarter", "quarter"), ("Tháng", "month"), ("YEAR(OrderDate)", "year"), ("DATEPART(quarter, OrderDate)", "quarter")])
def test_a_group_by_a_part_of_a_date(by, period):
    assert {k: looked_up(operation="group", table="Orders", by=by, column="Total")[0].args[k] for k in ("by", "period")} == dict(by="OrderDate", period=period)


@pytest.mark.parametrize("where,sent", [
    ("YEAR(OrderDate) = 2026 AND MONTH(OrderDate) = 3", "OrderDate= 2026 AND OrderDate = 2026-03"), ("month([OrderDate]) = '12' and year([OrderDate]) = 2025", "[OrderDate] = 2025-12 and [OrderDate]= 2025"),
    ("YEAR(OrderDate) in (2025, 2026)", "OrderDate in (2025, 2026)"), ("YEAR(OrderDate) between 2025 and 2026", "OrderDate between 2025 and 2026"), ("City = 'Year (new)'", "City = 'Year (new)'")])
def test_parts_of_a_date_in_a_filter(where, sent):
    assert sql_lookup.dated(where).replace(" ", "") == sent.replace(" ", "")
    if "Year (new)" not in where:
        assert looked_up(operation="total", table="Orders", where=where)[2]


def test_customers_with_the_same_name_stay_apart():
    lookup, _, sql = looked_up("", SHOP, operation="group", table="Orders", by="Customers.TenKH", column="Total")
    assert "CONCAT(CAST(t1.[TenKH] AS nvarchar(4000)),N' (',t1.[CustomerId],N')')" in sql[0]
    assert lookup.apart(["An (1)", "An (12)", "Bình (3)", "4"]) == {"An (1)": "An (1)", "An (12)": "An (12)", "Bình (3)": "Bình", "4": "4"}
    assert "COUNT_BIG(DISTINCT v)" in (one := looked_up("", SHOP, operation="total", table="Orders", column="Customers.TenKH", function="count_distinct")[2][0]) and "CustomerId] AS v" in one
    assert "CONCAT" not in looked_up("", SHOP, operation="group", table="Orders", by="Customers.City", column="Total")[2][0]


@pytest.mark.parametrize("asked,columns,where,left_out", [
    ("Which customer owes us most?", [("Paid", "bit", ())], "", "Paid != yes"), ("How many bills are overdue?", [("State", "nvarchar", ("Paid", "Open"))], "", "State != Paid"),
    ("Có bao nhiêu hóa đơn quá hạn?", [("TrangThai", "nvarchar", ("Đã thanh toán", "Chưa thanh toán"))], "2026", "TrangThai != Đã thanh toán"),
    ("Which bills are overdue?", [("State", "nvarchar", ("Paid", "Open"))], "State = Paid", ""), ("Which orders are overdue for delivery?", [("Paid", "bit", ())], "", ""),
    ("How many bills are paid?", [("Paid", "bit", ())], "", ""), ("How many bills are overdue?", [("Color", "nvarchar", ("Red", "Blue"))], "", "")])
def test_what_is_paid_is_not_overdue(asked, columns, where, left_out):
    """Told that most of the bills are paid, the 4B still gave the number of all of them."""
    bills = Table("dbo", "Bills", (Column("BillId", "int", key=True), Column("Day", "date"), Column("Total", "money"), *(Column(n, kind, values=values) for n, kind, values in columns)))
    lookup, text, _ = looked_up(asked, [bills], operation="total", table="Bills", where=where)
    assert (left_out in lookup.where and f"the rows with {left_out.replace('!= ', '')} are left out" in text) if left_out else "!=" not in lookup.where


def test_nobody_owes_a_cancelled_bill():
    def left_out(*columns):
        bills = Table("dbo", "Bills", (Column("BillId", "int", key=True), Column("Total", "money"), *(Column(n, "nvarchar", values=values) for n, values in columns)))
        return looked_up("Hiện còn nợ bao nhiêu?", [bills], operation="total", table="Bills", column="Total")[0].where
    assert left_out(("TrangThai", ("Đã thanh toán", "Chưa thanh toán", "Đã hủy"))) == " where TrangThai != Đã thanh toán and TrangThai != Đã hủy"
    assert left_out(("Status", ("Open", "Cancelled")), ("PaymentState", ("Paid", "Unpaid"))) == " where Status != Cancelled and PaymentState != Paid"
    assert left_out(("SoldBy", ("An", "Huy")), ("Status", ("Paid", "Unpaid"))) == " where Status != Paid"       # a name


def test_a_group_with_nothing_to_group_by_is_a_total():
    lookup, text, _ = looked_up(operation="group", table="Orders", function="sum", columns=["Total"], where="OrderDate >= '2026-04-01' and OrderDate <= '2026-06-30'")
    assert lookup.args["operation"] == "total" and "sum of Total: **none**" in text


@pytest.mark.parametrize("args", [
    dict(operation="group", column="OrderDate", period="quarter", function="sum", columns=["Total"]), dict(operation="total", column="Total", period="quarter", across="OrderDate"),
    dict(operation="group", column="Total", period="quarter", across="OrderDate"), dict(operation="group", column="Total", by="quarter")])
def test_a_date_can_stand_in_the_wrong_place(args):
    """The 4B asked for the second and the third quarter in all of these ways."""
    kept = looked_up(table="Orders", **args)[0].args
    assert (kept["operation"], kept["by"], kept["period"], kept["column"], kept.get("across")) == ("group", "OrderDate", "quarter", "Total", None)


@pytest.mark.parametrize("asked,where,right", [
    ("So sánh quý 2 và quý 3 năm 2026", "OrderDate >= 2026-06-01 and OrderDate <= 2026-09-30", "OrderDate >= 2026-Q2 and OrderDate <= 2026-Q3"), ("Compare Q2 and Q3", "OrderDate >= 2026-10-01 and OrderDate <= 2026-12-31 and Paid = yes", "Paid = yes and OrderDate >= 2026-Q2 and OrderDate <= 2026-Q3"),
    ("Compare quarters 2 and 3", "OrderDate >= 2026-07-01 and OrderDate < 2026-10-01", False), ("So sánh doanh thu quý 2 và quý 3", "OrderDate >= '2026-07-01' and OrderDate <= '2026-12-31'", "OrderDate >= 2026-Q2 and OrderDate <= 2026-Q3"),
    ("So sánh doanh thu quý 2 và quý 3", "OrderDate in (2026-06, 2026-07, 2026-08, 2026-09, 2026-10, 2026-11)", "OrderDate >= 2026-Q2 and OrderDate <= 2026-Q3"),
    ("So sánh doanh thu quý 2 và quý 3", "OrderDate in (2026-04, 2026-05, 2026-06, 2026-07, 2026-08, 2026-09)", False), ("Compare Q1 and Q3", "OrderDate in (2026-Q1, 2026-Q3)", False),
    ("So sánh doanh thu quý 2 và quý 3", "OrderDate >= 2026-05-01 and OrderDate <= 2026-06-30", "OrderDate >= 2026-Q2 and OrderDate <= 2026-Q3"), ("Doanh thu quý 1", "OrderDate >= 2026-01-01 and OrderDate < 2026-04-01", False),
    ("Doanh thu quý 2", "OrderDate >= 2026-04 and OrderDate <= 2026-05", "OrderDate = 2026-Q2"), ("Doanh thu tháng 5 và 6 của quý 2", "OrderDate >= 2026-05 and OrderDate <= 2026-06", False), ("Doanh thu quý 2", "OrderDate = 2026-05", False),
    ("Doanh thu quý 2 năm 2025", "OrderDate >= 2026-06-01 and OrderDate <= 2026-09-30", "OrderDate = 2025-Q2"),
    ("Compare Q2 of this year", "OrderDate >= 2026-01-01 and OrderDate <= 2026-12-31", False), ("Q4 and Q1", "OrderDate >= 2025-10-01 and OrderDate <= 2026-03-31", False),
    ("Q2 against the previous quarter", "OrderDate >= 2026-01-01 and OrderDate <= 2026-03-31", False), ("Quý 2 và quý 3", "OrderDate >= 2026-04-01 and OrderDate <= 2026-09-30", False),
    ("Summer sales", "OrderDate >= 2026-06-01 and OrderDate <= 2026-08-31", False), ("Quarter 2", "OrderDate = 2026-Q2", False)])
def test_a_quarter_has_its_own_months(asked, where, right):
    """Told that these were the wrong months, the 4B gave up in one round of eight."""
    lookup, text, _ = looked_up(asked, operation="total", table="Orders", column="Total", where=where)
    assert lookup.where == f" where {right or where}" and ("so they were put right" in text) == bool(right)
    assert (lookup.args["operation"], lookup.args.get("period")) == (("group", "quarter") if right and "và" in asked + "và" * ("and" in asked) else ("total", None))


@pytest.mark.parametrize("period,where", [("2026-Q2", "2026-Q2"), ("quý 2/2026", "quý 2/2026"), ("2026-03", "2026-03"), ("2026", "2026")])
def test_a_quarter_can_stand_under_period(period, where):
    """The 4B asked for the total of "period": "2026-Q2" and then of 2026-Q3, and both calls were refused."""
    lookup, text, sql = looked_up(operation="total", table="Orders", column="Total", period=period)
    assert lookup.conditions == [(lookup.source.find("OrderDate"), "=", where)] and lookup.args["period"] is None
    assert "Paid = yes" in looked_up(operation="total", table="Orders", column="Total", period=period, where="Paid = yes")[0].where
    assert looked_up(operation="group", table="Orders", column="Total", by="OrderDate", period="quý")[0].args["period"] == "quarter"
    with pytest.raises(ValueError, match="period is day, week, month, quarter, year, not 'soon'"):
        looked_up(operation="group", table="Orders", by="OrderDate", period="soon")


def test_quarters_that_only_the_model_can_put_right():
    for asked, year, args in (("Compare Q2 and Q3 by city", 2026, dict(operation="group", by="CustomerId.City")), ("Q2 2025 and Q3 2026", "YYYY", dict(operation="total"))):
        with pytest.raises(ValueError, match=f"quarter 2 is April to June, written OrderDate = {year}-Q2"):
            looked_up(asked, table="Orders", column="Total", where="OrderDate >= 2026-06-01 and OrderDate <= 2026-08-31", **args)


def test_a_bill_counts_once_whatever_its_lines():
    """The total of an order, added up for its lines, was counted once for each line: August had four times its revenue."""
    def said(**args):
        db = Sent()
        db.rows = lambda sql, params=(), rows=db.rows: [(9, 4)] if ",COUNT_BIG(DISTINCT t" in sql else rows(sql, params)
        return sql_lookup.Lookup(db, SHOP, dict(table="OrderLines", **args), None).run(), db.sql
    text, sql = said(operation="group", by="OrderDate", period="month", column="Total", where="OrderDate = 2026")
    assert "FROM [dbo].[Orders] AS t0 WHERE" in sql[0] and "OrderLines" not in sql[0] + text
    assert "Orders: " in said(operation="total", column="Orders.Total", function="average")[0]
    with pytest.raises(ValueError, match="Total belongs to Orders, and several rows of OrderLines share one, .* Use a column of OrderLines: Quantity, Price"):
        said(operation="group", by="SanPham.TenSP", column="Orders.Total")
    assert "a row of SanPham counts once for each of its OrderLines" in said(operation="total", column="SanPham.DonGia", function="average", where="OrderDate = 2026")[0]
    assert "OrderLines" in said(operation="total", column="Quantity")[0]


def test_an_amount_has_no_currency():
    assert "write only the number" in looked_up(operation="total", table="Orders", column="Total")[1]
    assert "currency" not in looked_up(operation="total", table="Orders", column="OrderDate", function="max")[1] + looked_up(operation="total", table="Orders")[1]


@pytest.mark.parametrize("where,sent", [
    ("CustomerId in (select CustomerId from Customers where City = 'Hồ Chí Minh')", "Customers.City = 'Hồ Chí Minh'"),
    ("Paid = no AND CustomerId IN (SELECT [CustomerId] FROM dbo.Customers WHERE Customers.City = 'Huế' and TenKH like '%An%')", "Paid = no AND Customers.City = 'Huế' and Customers.TenKH like '%An%'"),
    ("CustomerId in (1, 2)", "CustomerId in (1, 2)"), ("City in (Huế, Vinh)", "City in (Huế, Vinh)"),
    ("CustomerId not in (select CustomerId from Customers where City = 'Huế')", "CustomerId not in (select CustomerId from Customers where City = 'Huế')")])
def test_a_select_inside_a_filter_becomes_a_linked_column(where, sent):
    assert sql_lookup.linked(where) == sent
    if sent != where:
        assert "JOIN [dbo].[Customers]" in looked_up(operation="total", table="Orders", where=where)[2][0]


def test_a_filter_as_sql_writes_it():
    """N'Đã thanh toán' matched nothing, "not Paid = 1" meant paid, and a bracket became a part of the value: with 0 rows, or all of them."""
    def filtered(where, tables=(NAMED_CUSTOMERS, ORDERS, LINES, PRODUCTS)):
        lookup = looked_up("", list(tables), operation="total", table="Orders", function="count", where=where)[0]
        return [(lookup.source.header[i], op, value) for i, op, value in lookup.conditions]
    today = dt.date.today()
    assert filtered("Customers.City = N'Hồ Chí Minh'") == filtered("(Customers.City = 'Hồ Chí Minh')") == filtered("WHERE c.City = N'Hồ Chí Minh';") == [("Customers.City", "=", "Hồ Chí Minh")]
    assert filtered("Customers.City <> N'Huế' and Customers.TenKH in (N'An', N'Bình')") == [("Customers.City", "!=", "Huế"), ("Customers.TenKH", "in", "(N'An', N'Bình')".replace("N'", "'"))]
    assert filtered("not Paid = 1") == filtered("NOT (Paid = 1)") == [("Paid", "!=", "1")] and filtered("not Total > 5") == [("Total", "<=", "5")]
    assert filtered("(Total > 5) and (Customers.City = 'Huế (cũ)' and (Paid = 0))") == [("Total", ">", "5"), ("Customers.City", "=", "Huế (cũ)"), ("Paid", "=", "0")]
    assert filtered("(OrderDate between '2026-01-01' and '2026-03-31') and Total != null") == [("OrderDate", ">=", "2026-01-01"), ("OrderDate", "<=", "2026-03-31"), ("Total", "notempty", "")]
    assert filtered("OrderDate < GETDATE()") == filtered("OrderDate < CAST(GETDATE() AS date)") == filtered("o.OrderDate < CONVERT(date, SYSDATETIME())") == [("OrderDate", "<", str(today))]
    assert filtered("YEAR(OrderDate) = YEAR(GETDATE()) - 1") == [("OrderDate", "=", str(today.year - 1))]
    assert filtered("MONTH(o.OrderDate) = MONTH(GETDATE()) and YEAR(o.OrderDate) = YEAR(GETDATE())") == [("OrderDate", "=", f"{today:%Y-%m}"), ("OrderDate", "=", str(today.year))]
    assert filtered("OrderDate >= DATEADD(day, -7, GETDATE())") == [("OrderDate", ">=", str(today - dt.timedelta(7)))]
    assert filtered("OrderDate >= '20260301'") and filtered("Customers.TenKH = 'Size N' and Customers.City = 'N'") == [("Customers.TenKH", "=", "Size N"), ("Customers.City", "=", "N")]
    assert sql_lookup.dated("OrderDate >= DATEADD(month, -1, 2026-03-31)") == "OrderDate >= 2026-02-28" and sql_lookup.dated("x < DATEADD(year, 1, 2024-02-29)") == "x < 2025-02-28"
    for where, problem in (("not (Paid = 1 and Total > 5)", "write the conditions that hold"), ("Paid = 1 or Total > 5", "'or' isn't supported"), ("not Customers.City starts with 'H'", "without not")):
        with pytest.raises(ValueError, match=problem):
            filtered(where)


def test_the_short_names_of_a_pasted_query():
    """SELECT TOP 3 k.TenKH, SUM(o.Total) FROM Orders o JOIN Customers k ON ..."""
    lookup = looked_up("", SHOP, operation="group", table="Orders AS o", by="k.TenKH", column="SUM(o.Total)", where="c.City = 'Huế'")[0]
    assert (lookup.source.name, lookup.source.header[lookup.column("by")], lookup.args["column"]) == ("Orders", "Customers.TenKH", "o.Total")
    source = sql_server.Source(LINES, SHOP)
    assert source.plain("c.City = 'a.City' and sp.TenSP = J.Smith and x.Nothing = 1.5") == "Customers.City = 'a.City' and SanPham.TenSP = J.Smith and x.Nothing = 1.5"
    assert source.plain("o.OrderId = 5") == "Orders.OrderId = 5" and source.plain("z.OrderId = 5") == "z.OrderId = 5"
    with pytest.raises(ValueError, match="no table 'Orders of An'"):
        looked_up(operation="rows", table="Orders of An")


@pytest.mark.parametrize("asked,where,noted", [
    ("khach hang o can tho gom nhung ai", "City = 'Đà Nẵng'", True), ("Khách hàng ở Cần Thơ?", "City = 'Can Tho'", False), ("Which customers are in the south?", "City = 'Cần Thơ'", False),
    ("Đà Nẵng?\nSo với Cần Thơ thì sao?", "City = 'Đà Nẵng'", False), ("Which customers are in Can Tho?", "City != 'Đà Nẵng'", False)])
def test_a_filter_with_another_value_than_the_question(asked, where, noted):
    towns = CUSTOMERS._replace(columns=(CUSTOMERS.columns[0], CUSTOMERS.columns[1]._replace(values=("Hà Nội", "Đà Nẵng", "Cần Thơ"))))
    text = sql_lookup.Lookup(Sent(), [towns], dict(operation="total", table="Customers", where=where), ToolContext(None, None, asked)).run()
    assert ("the question names Cần Thơ, not Đà Nẵng" in text) == noted


def test_a_total_without_a_function_is_both():
    text = looked_up(operation="total", table="Orders", where="2025")[1]
    assert "number of rows: **" in text and "sum of Total: **" in text
    assert "sum of" not in looked_up(operation="total", table="Orders", function="count")[1] + looked_up(operation="total", table="Customers")[1]


def test_counting_needs_no_column():
    assert "number of rows" in looked_up(operation="total", table="Orders", function="count", column="Count")[1]
    with pytest.raises(ValueError, match="no column 'PaidDate'"):
        looked_up(operation="total", table="Orders", function="count", column="PaidDate")


def test_an_excel_file_comes_from_the_same_tool():
    def said(asked, **args):
        return sql_lookup.Lookup(Sent(), [CUSTOMERS, ORDERS], dict(table="Orders", **args), ToolContext(None, None, asked)).run()
    assert "again with excel: true" in said("Export the orders to Excel", operation="rows")
    assert "excel: true" not in said("Show the orders", operation="rows") + said("How many rows go to Excel?", operation="total")


def test_a_year_alone_is_a_filter_on_the_date():
    lookup = looked_up(operation="total", table="Orders", where="2026")[0]
    assert [(lookup.source.header[c[0]], c[1]) for c in lookup.conditions][0][0] == "OrderDate"
    with pytest.raises(ValueError, match="can't read the condition"):
        looked_up(operation="total", table="Customers", where="2026")


@pytest.mark.parametrize("asked,dots", [
    ("Doanh thu theo từng tháng trong năm 2026", True), ("Tổng số hóa đơn?\nCòn tháng 10 thì sao?", True), ("Total sales by month", False), ("", False),
    ("When did Lê Thị Bình last order?", False), ("Khách hàng Lê Thị Bình đã mua bao nhiêu?", True)])
def test_a_vietnamese_question_gets_vietnamese_numbers(asked, dots):
    lookup = sql_lookup.Lookup(Sent(), [CUSTOMERS, ORDERS], dict(operation="total", table="Orders"), ToolContext(None, None, asked))
    said = [lookup.say(v) for v in (344_568_000, Decimal("38325735.7143"), 2026, "1,5 kg", True)] + [lookup.many(1045)]
    assert said == (["344.568.000", "38.325.735,7143", "2026", "1,5 kg", "yes", "1.045"] if dots else ["344,568,000", "38,325,735.7143", "2026", "1,5 kg", "yes", "1,045"])


def test_an_amount_is_not_guessed():
    two = ORDERS._replace(columns=(*ORDERS.columns, Column("Fee", "money")))
    with pytest.raises(ValueError, match='such as "column": "Total". Amounts: Total, Fee'):
        sql_lookup.Lookup(None, [CUSTOMERS, two], dict(operation="total", table="Orders", function="sum"), None)
    with pytest.raises(ValueError, match="Customers has no amounts to add up. Tables: Customers, Orders"):
        sql_lookup.Lookup(None, [CUSTOMERS, ORDERS], dict(operation="total", table="Customers", function="average"), None)
    assert "COUNT_BIG(v)" in looked_up(operation="total", table="Orders", function="count", columns=["OrderId"])[2][0]


@pytest.mark.parametrize("args,by", [(dict(period="quarter"), "OrderDate"), (dict(columns=["CustomerId", "Total"]), "CustomerId"), (dict(columns=["Total", "Paid"]), "Paid")])
def test_the_group_can_stand_in_the_wrong_place(args, by):
    assert looked_up(operation="group", table="Orders", **args)[0].args["by"] == by


def test_a_group_without_a_column_is_asked_back():
    with pytest.raises(ValueError, match="by is missing"):
        looked_up(operation="group", table="Orders", column="Total")


@pytest.mark.parametrize("text,low,high", [("2026-Q2", "2026-04-01", "2026-07-01"), ("Q4 2026", "2026-10-01", "2027-01-01"), ("quý 3/2026", "2026-07-01", "2026-10-01"),
                                           ("Quarter 1 2026", "2026-01-01", "2026-04-01"), ("2026-Q5", None, None), ("2026", None, None)])
def test_a_quarter_in_a_filter(text, low, high):
    found = sql_lookup.quarter(text)
    assert found is None if low is None else [f"{d:%Y-%m-%d}" for d in found] == [low, high]


def test_a_quarter_that_is_cut_off_is_named():
    lookup = looked_up(operation="group", table="Orders", column="Total", period="quarter", where="OrderDate >= 2025-06-01 and OrderDate <= 2025-09-30")[0]
    lookup.cut_off(lookup.source.find("OrderDate"), "quarter")
    assert lookup.notes == ["2025-Q2 isn't whole, because of where OrderDate >= 2025-06-01. For all of it, write 2025-Q2 there"]


def test_a_number_comes_with_its_name():
    sql = looked_up(operation="group", table="Orders", by="CustomerId", column="Total")[2][0]
    assert "CONCAT(CAST(t1.[TenKH] AS nvarchar(4000)),N' (',t0.[CustomerId],N')')" in sql
    source = sql_server.Source(ORDERS, [NAMED_CUSTOMERS, ORDERS])
    assert source.header[source.name_of(source.find("CustomerId"))] == source.header[source.name_of(source.find("Customers.CustomerId"))] == "Customers.TenKH"
    assert source.name_of(source.find("OrderId")) is None and source.name_of(source.find("Total")) is None


def test_the_way_from_a_customer_to_the_orders():
    lookup = looked_up(operation="rows", table="Customers", where="TenKH = Lê Thị Bình")[0]
    lookup.lead_on(1)
    assert lookup.notes[-1] == "for the Orders of this row, use that table with where Customers.TenKH = Lê Thị Bình"


def test_few_values_are_named():
    rows = [("Paid", "A", "a; b")] * 5 + [("Unpaid", "B", None)] * 4 + [(None, "C", "c")]
    table = Table("dbo", "Bills", (Column("Id", "int", key=True), Column("Status", "nvarchar"), Column("Name", "nvarchar"), Column("Odd", "nvarchar")))
    many = rows + [("Paid", f"N{i}", "a; b") for i in range(9)]
    session = sql_server.Session(None, repr)
    session.rows = lambda sql: many
    described, = session.described([table])
    assert [c.values for c in described.columns] == [(), ("Paid", "Unpaid"), (), ()]       # a text with a ; in it stays out
    assert "Status (Paid/Unpaid), Name" in sql_tool.in_words([described])

    def slow(sql):
        raise ValueError("longer than 20 seconds")
    session.rows = slow
    assert session.described([described]) == [table]


def test_the_example_uses_the_real_names():
    text = sql_tool.in_words([NAMED_CUSTOMERS, ORDERS])
    assert '"table": "Orders" with "by": "Customers.TenKH" or "where": "Customers.TenKH = ..."' in text
    assert "linked" not in sql_tool.in_words([CUSTOMERS])


def test_only_select_is_sent():
    sent = []
    cursor = SimpleNamespace(execute=lambda *a: sent.append(a), fetchall=lambda: [])
    session = sql_server.Session(SimpleNamespace(cursor=lambda: cursor), repr)
    for sql in ("DELETE FROM x", "EXEC x", "with x as (select 1) delete x", "; SELECT 1"):
        with pytest.raises(RuntimeError):
            session.rows(sql)
    session.rows("SELECT [a%%]")
    session.rows("SELECT [%%discount%%%%s] WHERE b=%s AND c=%s", ["%s", 5])
    assert sent == [("SELECT [a%]",), ("SELECT [%discount%%s] WHERE b='%s' AND c=5",)]


@pytest.mark.parametrize("policy", [PlanOptions("standard"), False])
@pytest.mark.parametrize("silence", ["", "<think>The sum is there.</think>\n"])
def test_a_reply_never_ends_without_a_word(database, monkeypatch, policy, silence):
    """The 4B ended its turn right after the right result, and the page showed nothing."""
    tools = ToolRegistry(None, None)
    monkeypatch.setattr(state, "TOOLS", tools)
    monkeypatch.setattr(tools.tools["query_database"], "func", lambda args, ctx: "Orders: 16 rows\n\nsum of Total: **510,751,000**")
    ask = call("query_database", operation="total", table="Orders", column="Total")
    plan = [json.dumps(["[query_database] Add up the orders", "[answer] Give the total"])] if policy else []
    script = Script(*plan, ask, silence, "The total is 510,751,000.")
    pieces = list(stream_with_tools(script, [{"role": "user", "content": "Total of the orders in November?"}], threading.Event(),
                                    server_tools=tools.for_user({"role": "admin"}), task_plan=policy))
    assert "".join(p for p in pieces if isinstance(p, str)).endswith("The total is 510,751,000.")


def test_sql_mode_shows_what_ran(database, monkeypatch):
    tools, db = ToolRegistry(None, None), Sent()
    monkeypatch.setattr(tools.tools["query_database"], "func", lambda args, ctx: sql_lookup.Lookup(db, [NAMED_CUSTOMERS, ORDERS], args, ctx).run())

    def run(ctx):
        script = Script(call("query_database", operation="total", table="Orders", column="Total", where="Customers.TenKH = 'Kho FROM Huế'"), "None.")
        found = list(stream_with_tools(script, [{"role": "user", "content": "Total?"}], threading.Event(), server_tools=tools.for_user({"role": "admin"}), tool_ctx=ctx))
        return script.calls[0][0][0]["content"], [e["search"].get("sql") for e in found if isinstance(e, dict) and e.get("search", {}).get("status") == "done"]
    note, (ran,) = run(ToolContext({"role": "admin"}, database_only=True))
    assert "SQL mode is on" in note and "Call a tool when" not in note
    assert ran[0].startswith("SELECT SUM(v),COUNT_BIG(*),COUNT_BIG(v)\nFROM (SELECT ") and "\nLEFT JOIN " in ran[0] and "\nWHERE " in ran[0]
    assert "Kho FROM Huế" in ran[0] and "%s" not in ran[0]
    note, ran = run(ToolContext({"role": "admin"}))
    assert "SQL mode" not in note and ran == [None]


@pytest.mark.parametrize("args", [
    dict(by="Customers.TenKH", across="Customers.TenKH", function="sum"), dict(by="Customers.TenKH", across="Sum(Total)", where="Customers.CustomerId = Orders.CustomerId", function="sum"),
    dict(by="Customers.TenKH", across="Total", where="1=1"),
    dict(by="Customers.TenKH", column="SUM(Orders.Total)", where="[Orders].[CustomerId] = dbo.Customers.CustomerId")])
def test_a_pasted_query_with_a_join(args):
    lookup, _, sql = looked_up(operation="group", table="Orders", limit=3, order="desc", **args)
    plain = looked_up(operation="group", table="Orders", limit=3, order="desc", by="Customers.TenKH", column="Total", function="sum")
    assert sql == plain[2] and lookup.where == "" and "SUM(v)" in sql[0]


def test_a_date_compared_with_a_column_gets_the_date_of_today():
    with pytest.raises(ValueError, match=f"not 'OrderDate'.* Today is {dt.date.today()}"):
        looked_up(operation="total", table="Orders", where="OrderDate < OrderDate")


def test_what_is_no_join_stays_in_the_filter():
    for where, left in [("Orders.CustomerId = Customers.CustomerId and City = 'Huế'", "City = 'Huế'"), ("City = 'Huế' AND Orders.CustomerId = Customers.CustomerId", "City = 'Huế'"),
                        ("City = 'a' and Orders.CustomerId = Customers.CustomerId and Paid = yes", "City = 'a' and Paid = yes"), ("Name = St.Gallen", "Name = St.Gallen"),
                        ("Customers.City = 'Orders.Total'", "Customers.City = 'Orders.Total'"), ("Name = 'Smith and Sons'", "Name = 'Smith and Sons'")]:
        assert sql_lookup.unjoined(where, [NAMED_CUSTOMERS, ORDERS]) == left


@pytest.mark.parametrize("where,found", [("City = 'Can Tho'", "Cần Thơ"), ("City = can tho and Name contains An", "Cần Thơ"), ("City = 'Hue'", None), ("City = 'Ho Chi Minh'", None)])
def test_a_value_without_its_accents_is_found(where, found):
    class Towns(Sent):
        def rows(self, sql, params=()):
            self.sql.append((sql, params))
            if sql.startswith("SELECT DISTINCT TOP"):
                return [(v,) for v in ("Cần Thơ", "Hồ Chí Minh", "HỒ CHÍ MINH", "Đà Nẵng")]
            return [(4 if any("Cần Thơ" in str(p) for p in params) else 0,)] if sql.startswith("SELECT COUNT_BIG(") else [("Lê Đức Huy",)] * 4
    text = sql_lookup.Lookup(Towns(), [Table("dbo", "Customers", (Column("Name", "nvarchar"), Column("City", "nvarchar")), ())],
                             {"operation": "rows", "table": "Customers", "where": where}, None).run()
    assert (f"{found}" in text.splitlines()[0] and "4 rows" in text and "Lê Đức Huy" in text) if found else "nothing matches" in text


@pytest.mark.parametrize("table,columns,named", [
    ("Customers", "CustomerId Name City", ["Name"]), ("KHACH_HANG", "MA_KH TEN_KH DIA_CHI", ["TEN_KH"]), ("Employees", "LastName FirstName Title", ["FirstName+LastName", "LastName+FirstName"]),
    ("NhanVien", "MaNV Ho Ten TenPhongBan", ["Ten+Ho", "Ho+Ten"]), ("Orders", "OrderId CustomerName ProductName ShipCity", ["CustomerName"]), ("DMNCC", "Ma Ten", ["Ten"]),
    ("Suppliers", "CompanyName ContactName Country BankName", ["CompanyName", "ContactName"]), ("Products", "ProductId Name", []), ("TinhThanh", "Ma Ten", []),
    ("CustomerGroups", "Id Name", []), ("NhomKhachHang", "Ma Ten", []), ("SanPham", "MaSP TenSP", [])])
def test_which_columns_name_people(table, columns, named):
    found = sql_server.people(Table("dbo", table, tuple(Column(c, "nvarchar") for c in columns.split()), ()))
    assert sorted("+".join(c) for c in found) == sorted(named)


@pytest.mark.parametrize("asked,wanted", [
    ("Search the web for Lê Thu Hà", True), ("Find Lê Thu Hà on the internet", True), ("google Lê Thu Hà", True), ("Look up Lê Thu Hà online.", True),
    ("Tìm Lê Thu Hà trên mạng", True), ("Tra Google về Lê Thu Hà", True), ("Tìm thông tin Lê Thu Hà trực tuyến", True),
    ("What is the salary of Lê Thu Hà?", False), ("Check the online orders of Lê Thu Hà", False), ("How much did Lê Thu Hà sell in our web shop?", False),
    ("Find the orders that Lê Thu Hà placed online", False), ("What did Lê Thu Hà sell on the web?", False), ("Đơn hàng trên web của Lê Thu Hà", False),
    ("Kiểm tra trên mạng xem Lê Thu Hà là ai", True), ("Doanh thu online của Lê Thu Hà", False), ("Lương của Lê Thu Hà là bao nhiêu?", False)])
def test_asking_for_the_web(asked, wanted):
    assert bool(lookups.ASKED.search(sql_server.folded(asked))) == wanted


NAMES = ["Lê Thu Hà", "Nguyễn Văn An"]


class Knowing:
    """Takes the place of a session: finds the names as SQL Server does, without accents."""
    asked = 0

    def names_in(self, tables, text):
        self.asked += 1
        return [n for n in NAMES if sql_server.folded(n) in sql_server.folded(text)]


@pytest.fixture
def web(database, monkeypatch):
    """web(question, query, ...): the queries that reached the search engine, and what the model read after its last call."""
    tools, looked, session = ToolRegistry(None, None), [], Knowing()
    monkeypatch.setattr(state, "TOOLS", tools)
    monkeypatch.setattr("llmserver.lookups.web_search", lambda queries: looked.extend(q["q"] for q in queries) or [{"title": "T", "url": "https://t.example", "snippet": "Found"}])
    monkeypatch.setattr(database, "asking", lambda: contextmanager(lambda: (yield session, database.known))())
    database.known = [NAMED_CUSTOMERS, ORDERS]

    def run(asked, *queries, user=None, before=(), first=None):
        looked.clear()
        script = Script(*[first] * bool(first), call("web_search", queries=list(queries)), "Done.")
        messages = [*before, {"role": "user", "content": asked}]
        pieces = list(stream_with_tools(script, messages, threading.Event(), server_tools=tools.for_user(user or {"role": "admin"}), web=True,
                                        tool_ctx=ToolContext(user or {"role": "admin"}, None, asked)))
        assert "".join(p for p in pieces if isinstance(p, str)) == "Done."
        return list(looked), script.calls[-1][0][-1]["content"]
    run.session = session
    return run


@pytest.mark.parametrize("asked,query,held", [
    ("What is the salary of Lê Thu Hà?", "Lê Thu Hà salary", True), ("What is the salary of Lê Thu Hà?", "Thu Ha Le salary Vietnam", True),
    ("What is the salary of Lê Thu Hà?", "Thu Hà salary", True), ("What is Lê Thu Hà's job?", "average salary in Vietnam 2026", False), ("Lương của le thu ha?", "lương le thu ha", True),
    ("Search the web for Lê Thu Hà", "Lê Thu Hà", False), ("Weather in Hà Nội?", "Hà Nội weather", False)])
def test_a_name_from_the_database_stays_inside(web, asked, query, held):
    """Asked for a salary that no table holds, the 4B searched the web for the employee."""
    looked, read = web(asked, query)
    assert (not looked and "Not searched: Lê Thu Hà is in the company's database" in read) if held else (looked and "Found" in read)


def test_a_name_from_earlier_in_the_chat_stays_inside(web):
    before = [{"role": "user", "content": "Search the web for the weather"}, {"role": "assistant", "content": "Sunny."}, {"role": "user", "content": "Who is Nguyễn Văn An?"},
              {"role": "assistant", "content": "A customer."}]
    assert web("What does he earn?", "Nguyễn Văn An income", before=before)[0] == []


@pytest.mark.parametrize("where,query,held", [
    ("TenKH contains Thu Hà", "Thu Hà salary", True), ("Customers.TenKH = 'Thu Hà'", "thu ha facebook", True), ("City = 'Cần Thơ'", "Cần Thơ weather", False), ("TenKH contains Hà", "Hà Nội weather", False)])
def test_a_part_of_a_name_that_was_found_stays_inside(web, where, query, held):
    state.TOOLS.tools["query_database"].func = lambda args, ctx: sql_lookup.Lookup(Sent(), [NAMED_CUSTOMERS, ORDERS], args, ctx).head(1)
    looked, read = web("What is Thu Hà's salary?", query, first=call("query_database", operation="rows", table="Orders" if "." in where else "Customers", where=where))
    assert (not looked and "Not searched: Thu Hà is in" in read) if held else looked


def test_who_may_not_ask_the_database_learns_nothing(web):
    """That a name is in it would be an answer from the database."""
    looked, read = web("Who is Lê Thu Hà?", "Lê Thu Hà", user=dict(role="member", limits=dict(web=True, tools=None, database=False)))
    assert looked and "Found" in read and not web.session.asked


@pytest.mark.parametrize("trouble", ["slow", "gone"])
def test_a_search_does_not_wait_for_a_database_that_is_silent(web, database, monkeypatch, trouble):
    def names_in(tables, text):
        web.session.asked += 1
        if trouble == "gone":
            raise Unavailable("No SQL Server answers")
        time.sleep(1)
        return NAMES
    monkeypatch.setattr(web.session, "names_in", names_in)
    monkeypatch.setattr(lookups, "NAME_SECONDS", .1)
    assert web("Who is Lê Thu Hà?", "Lê Thu Hà")[0] and web("Who is Lê Thu Hà?", "Lê Thu Hà")[0] and web.session.asked == 1
    database._keep(database.settings, database.known)       # an admin has saved the connection again
    assert web("Who is Lê Thu Hà?", "Lê Thu Hà")[0] and web.session.asked == 2


def test_the_benchmark_knows_a_right_answer():
    day = dt.date(2026, 12, 11)
    for text, needed in [("Tổng là **7.722.006.000 VND**.", [7_722_006_000]), ("About 7.72 billion", [7_722_006_000]), ("khoảng 38,3 triệu đồng", [38_325_736]),
                         ("Hanoi has 14", ["Hà Nội", 14]), ("On December 11, 2026", [day]), ("ngày 11/12/2026", [day])]:
        assert benchmark_database.holds(text, needed) == []
    assert benchmark_database.holds("7,000,000 in Huế on 2026-12-01", [7_722_006_000, "Hà Nội", day]) == ["7722006000", "Hà Nội", "2026-12-11"]
    assert benchmark_database.holds("16,096,809,000 in all", [("not", 16_096_809_000)]) and not benchmark_database.holds("7,722,006,000", [("not", 16_096_809_000)])
    assert len(benchmark_database.questions()) == 44 and len(benchmark_database.questions(sql_mode=True)) == 48


def sql_chat(registry, script, prompt, *, history=(), user="reader", policy=False):
    messages = [*history, {"role": "user", "content": prompt}]
    account = dict(role="admin", id=user)
    tools = [t for t in registry.for_user(account) if t.name in sql_tool.SQL_MODE_TOOLS]
    ctx = ToolContext(account, user_text=prompt, database_only=True)
    events = list(stream_with_tools(script, messages, threading.Event(), tool_ctx=ctx, server_tools=tools, task_plan=policy))
    return "".join(e for e in events if isinstance(e, str)), [e for e in events if isinstance(e, dict)]


@pytest.mark.parametrize("policy", [False, PlanOptions("standard", auto=True)])
def test_sql_grounding_before_streaming(database, policy):
    tools = ToolRegistry(None, None)
    for script in (Script("There are 999 orders."),
                   Script(call("query_database", operation="total", table="Missing"), "Revenue is 456,250,000."),
                   Script(*[call("query_database", operation="total", table="Missing")] * 2, "There are 999 orders.")):
        text, events = sql_chat(tools, script, "How many orders do we have?", policy=policy)
        assert text and "SQL" in text and not any(n in text for n in ("999", "456"))
        assert not any("draft" in e for e in events)
        assert all(e["assessment"]["state"] != "done" for e in events if "assessment" in e)


@pytest.mark.parametrize("prompt,expected", [
    ("Delete order 1005", "read-only"),
    ("What is the phone number of our employee Phạm Quốc Bảo?", "read-only"),
    ("Xóa đơn hàng 1005", "chỉ đọc"),
])
def test_sql_no_read_explains_scope_in_question_language(database, prompt, expected):
    text, events = sql_chat(ToolRegistry(None, None), Script("Done. 999"), prompt)
    assert expected in text and "999" not in text and not any("search" in e for e in events)


def test_sql_closed_schema(database, monkeypatch):
    tools, runs = ToolRegistry(None, None), []
    monkeypatch.setattr(tools.tools["query_database"], "func", lambda a, ctx: runs.append(a) or "done")
    for extras in (dict(filter="Paid = no"), dict(excel=True)):
        script = Script(call("query_database", operation="rows", table="Orders", **extras), "Done")
        _, events = sql_chat(tools, script, "Show me ten orders")
        assert not runs and any(e.get("search", {}).get("status") == "error" for e in events)


@pytest.mark.parametrize("fn,sql", [("AVG", "AVG(v)"), ("MIN", "MIN(v)"), ("MAX", "MAX(v)"), ("COUNT", "COUNT_BIG(v)")])
def test_sql_preserves_aggregate(fn, sql):
    args = dict(operation="total", table="Orders", column=f"{fn}(Total)")
    assert looked_up(**args)[2][0].startswith("SELECT " + sql + ",")
    with pytest.raises(ValueError):
        looked_up(**args, function="sum")


def test_sql_rejects_unrelated_equalities():
    for where in ("Orders.OrderDate = Orders.Total", "Orders.OrderId = Customers.CustomerId", "Orders.Total = Orders.Total"):
        with pytest.raises(ValueError):
            looked_up(operation="total", table="Orders", where=where)


def test_sql_verified_total_and_month_followup(database, monkeypatch):
    tools, runs = ToolRegistry(None, None), []

    class Invoices(Sent):
        def rows(self, sql, params=()):
            runs.append((sql, params))
            return [(Decimal("510751000.00") if len(runs) == 1 else Decimal("778786000.00"), 16, 16)]
    monkeypatch.setattr(tools.tools["query_database"], "func", lambda a, ctx: sql_lookup.Lookup(Invoices(), [CUSTOMERS, ORDERS], a, ctx).run())
    prompt = "Tổng doanh thu tháng 11 năm 2026 là bao nhiêu?"
    first = call("query_database", operation="total", table="Orders", function="sum", where="Paid = no and OrderDate >= '2026-11-01' and OrderDate < '2026-12-01'")
    text, _ = sql_chat(tools, Script(first), prompt)
    assert "510.751.000" in text
    history = [{"role": "user", "content": prompt}, {"role": "assistant", "content": text}]
    follow = "Còn tháng 10 thì sao?"
    second, events = sql_chat(tools, Script(), follow, history=history)
    assert "778.786.000" in second and len(runs) == 2 and "SUM(v)" in runs[1][0]
    assert "2026-10" in str(runs[1][1]) and "Paid" in runs[1][0]
    assert any(e.get("search", {}).get("sql") for e in events)
    sql_chat(tools, Script("I don't know"), follow, history=history, user="different")
    database._keep(database.settings, database.known)
    sql_chat(tools, Script("I don't know"), follow, history=history)
    assert len(runs) == 2


def test_sql_reuse_sum_row_count(database, monkeypatch):
    tools = ToolRegistry(None, None)
    seen = []

    class Amounts(Sent):
        def rows(self, sql, params=()):
            seen.append(sql)
            return [(1578052000, 40, 39)]
    monkeypatch.setattr(tools.tools["query_database"], "func", lambda a, ctx: sql_lookup.Lookup(Amounts(), [CUSTOMERS, ORDERS], a, ctx).run())
    calls = [call("query_database", operation="total", table="Orders", function=f, where="Paid = no")["tool_calls"][0] for f in ("count", "sum")]
    text, _ = sql_chat(tools, Script({"tool_calls": calls}), "How many orders are unpaid and how much is that?")
    assert len(seen) == 1 and "SUM(v)" in seen[0] and "40" in text and "1,578,052,000" in text
    for extra in ({}, {"function": "count"}):
        seen.clear()
        query = call("query_database", operation="total", table="Orders", where="Paid = no", **extra)
        text, _ = sql_chat(tools, Script(query), "How many orders are still unpaid, and how much money is that?")
        assert len(seen) == 1 and "SUM(v)" in seen[0] and "40" in text and "1,578,052,000" in text


def test_sql_review_scoring():
    for answer in ("37 million", "37K", "37%", "-37", "−37", "37.000.000", "37,000,000", "37 triệu", "37.0 billion"):
        assert benchmark_database.holds(answer, [37]), answer
    assert benchmark_database.holds("38,325,000", [38325736])
    assert not benchmark_database.holds("-37", [-37])
    assert not benchmark_database.holds("-37%", [("percent", -37)])
    assert benchmark_database.holds("37 percent", [("percent", -37)])
    assert not benchmark_database.holds("Sales decreased by approximately **7.79%**", [("percent", -7.79477)])
    assert benchmark_database.holds("Sales increased by 7.79%", [("percent", -7.79477)])
    assert benchmark_database.holds("Sales decreased by 7.79%", [("percent", 7.79477)])


def test_sql_review_file_and_evidence():
    import io
    import openpyxl

    def book(rows):
        wb = openpyxl.Workbook()
        for row in [("OrderId", "Total"), *rows]:
            wb.active.append(row)
        data = io.BytesIO()
        wb.save(data)
        return data.getvalue()

    expected = ("OrderId", "Total", {1: 200, 2: 100})
    good = book([(2, 100), (1, 200)])
    tools, calls = ["query_database"], [{"result": "2 rows"}]
    assert not benchmark_database.score("Ready", [], tools, calls, [good], expected)
    for wrong in ([(1, 200), (1, 200)], [(1, 100), (2, 200)], [(1, 200), (3, 100)]):
        assert benchmark_database.score("Ready", [], tools, calls, [book(wrong)], expected)
    assert benchmark_database.score("37", [37], tools, [{"error": "unavailable"}], [])
    assert benchmark_database.score("37", [37], [], [], [])
    assert benchmark_database.score("37 [error: timeout]", [37], tools, calls, [])
    assert benchmark_database.score("37", [37], [*tools, "helper"], calls, [], sql_mode=True)
    assert not benchmark_database.score("Unknown", ["?"], [], [], [])
    assert benchmark_database.holds("Alex | 10\nBa | 20", [{"Alex": 20, "Ba": 10}])
    assert benchmark_database.timings([{"seconds": n} for n in range(1, 21)]) == {"n": 20, "p50": 10, "p95": 19}


def test_sql_timeout_and_empty_are_different(database, monkeypatch):
    tools = ToolRegistry(None, None)
    query = call("query_database", operation="total", table="Orders", column="Total")
    prompt = "How much did the orders cost?"

    class Report(Sent):
        rows_returned = None

        def rows(self, sql, params=()):
            if self.rows_returned is None:
                raise sql_server.QueryTimeout("the database needed longer than 20 seconds")
            return self.rows_returned

    db = Report()
    monkeypatch.setattr(tools.tools["query_database"], "func", lambda a, ctx: sql_lookup.Lookup(db, [CUSTOMERS, ORDERS], a, ctx).run())
    text, events = sql_chat(tools, Script(query, "It cost 999"), prompt)
    assert "timed out" in text and "999" not in text
    assert not any(e.get("search", {}).get("sql") for e in events)
    db.rows_returned = [(None, 0, 0)]
    text, events = sql_chat(tools, Script(query), prompt)
    assert text == "No matching rows." and any(e.get("search", {}).get("sql") for e in events)


def test_sql_review_phase_totals():
    assert benchmark_database.phases([{"queue_ms": 1.1}, {"queue_ms": .9}, {"seconds": .2},
                                      {"prompt_ms": 25, "generation_ms": 0}]) == {
        "queue_ms": 2, "prompt_ms": 25, "generation_ms": 0, "sql_tool_ms": 200}
    assert benchmark_database.phases([])["prompt_ms"] is None


def test_sql_review_scope_keeps_separate_counts(database):
    from llmserver.sql_turn import combined

    query = sql_tool.tool().spec()["function"]["parameters"]
    pair = [call("query_database", operation="total", table="Orders", function=f, where="Paid = yes")["tool_calls"][0]
            for f in ("sum", "count")]
    for count in [dict(where="Paid = no"), dict(where="Paid = yes", column="Total")]:
        separate = [pair[0], call("query_database", operation="total", table="Orders", function="count", **count)["tool_calls"][0]]
        assert combined(separate, query) == separate


def test_sql_export_once_for_an_explicit_request(database):
    from llmserver.sql_turn import requested

    tool = sql_tool.tool()
    schema = tool.spec()["function"]["parameters"]
    prompt = "export all unpaid orders to excel"

    def rows(**options):
        return call("query_database", operation="rows", table="Orders", **options)["tool_calls"]

    for text in (prompt, "xuất danh sách khách hàng ở hà nội ra excel"):
        original = rows(where="Paid = no")
        planned = requested(original, schema, text)
        assert json.loads(planned[0]["function"]["arguments"]) == dict(operation="rows", table="Orders", where="Paid = no", excel=True)
        assert "excel" not in json.loads(original[0]["function"]["arguments"])
    for text in ("how do i export unpaid orders to excel?", "show the unpaid orders", "do not export to excel",
                 "preview unpaid orders in excel", "export the names and then the orders to excel", "export if approved to excel"):
        assert requested(original, schema, text) == original
    hidden = server_spec(tool, [{"role": "user", "content": "Show the orders"}], None)["function"]["parameters"]
    assert requested(original, hidden, prompt) == original
    for calls in (rows(), rows(excel=False, where="Paid = no"), rows(filter="Paid = no"), original * 2):
        assert requested(calls, schema, prompt) == calls


def test_sql_complete_groups_do_not_need_a_second_model_call(database, monkeypatch):
    tools = ToolRegistry(None, None)

    class Groups(Sent):
        def rows(self, sql, params=()):
            return [("Hà Nội", 2500, 4, 2, 7, 3100), ("Huế", 600, 3, 2, 7, 3100)]

    monkeypatch.setattr(tools.tools["query_database"], "func", lambda a, ctx: sql_lookup.Lookup(Groups(), [CUSTOMERS, ORDERS], a, ctx).run())
    query = call("query_database", operation="group", table="Orders", function="sum", by="Customers.City", column="Total")
    script = Script(query, query)
    answer, _ = sql_chat(tools, script, "Total sales for each city", policy=PlanOptions("standard", auto=True))
    assert len(script.calls) == 1
    assert not benchmark_database.holds(answer, [{"Hà Nội": 2500, "Huế": 600}])


def test_sql_single_month_group_followup(database, monkeypatch):
    tools = ToolRegistry(None, None)
    queries = []

    class Months(Sent):
        def rows(self, sql, params=()):
            queries.append((sql, params))
            if "GROUP BY" in sql:
                return [("2026-11", 510751000, 16, 1, 16, 510751000)]
            return [(778786000, 16, 16)]

    monkeypatch.setattr(tools.tools["query_database"], "func", lambda a, ctx: sql_lookup.Lookup(Months(), [CUSTOMERS, ORDERS], a, ctx).run())
    query = call("query_database", operation="group", table="Orders", column="Total", function="sum",
                 by="OrderDate", period="month", where="OrderDate = 2026-11")
    prompt = "Tổng doanh thu tháng 11 năm 2026 là bao nhiêu?"
    text, _ = sql_chat(tools, Script(query), prompt)
    assert "510.751.000" in text
    history = [{"role": "user", "content": prompt}, {"role": "assistant", "content": text}]
    answer, _ = sql_chat(tools, Script(), "Còn tháng 10 thì sao?", history=history)
    assert "778.786.000" in answer and len(queries) == 2 and "2026-10" in str(queries[-1][1])


def test_sql_top_groups_by_the_customer_instead_of_the_measure():
    result, _, sql = looked_up("Who are our top 3 customers by total sales?", operation="top", table="Orders",
                               by="Total", columns=["CustomerId", "Total", "CustomerName"], limit=3)
    assert result.args["by"] == "Customers.TenKH" and result.args["column"] == "Total"
    assert "SUM(v)" in sql[0] and "GROUP BY k" in sql[0]


def test_sql_year_before_a_range_keeps_both_conditions():
    scope = dict(operation="group", table="Orders", column="Total", function="sum", by="OrderDate", period="month")
    where = "2026 and OrderDate >= 2026-01-01 and OrderDate <= 2026-11-30"
    found = looked_up(where=where, **scope)[2]
    assert found == looked_up(where="OrderDate = " + where, **scope)[2]
    with pytest.raises(ValueError):
        looked_up(where="2026 and Total >= 2026", **scope)


def test_sql_customer_count_uses_the_foreign_key_once_per_customer():
    args = dict(operation="total", table="Orders", column="CustomerId")
    count = "How many different customers bought something in November?"
    assert "COUNT_BIG(DISTINCT v)" in looked_up(count, **args)[2][0]
    assert "COUNT_BIG(v)" in looked_up(count, function="count", **args)[2][0]
    assert "SUM(v)" in looked_up("Sum the IDs", **args)[2][0]
    clients = Table("dbo", "KhachHang", (Column("MaKH", "int", key=True),), ())
    bills = Table("dbo", "HoaDon", (Column("MaKH", "int", key=True), Column("NgayLap", "date")),
                  (Link("MaKH", "dbo.KhachHang", "MaKH"),))
    prompt = "Có bao nhiêu khách hàng đã mua hàng trong tháng 11 năm 2026?"
    found = looked_up(prompt, [clients, bills], operation="group", table="HoaDon", column="MaKH", by="NgayLap",
                      period="month", where="NgayLap = 2026-11", columns=["MaKH", "TenKH"])
    assert "COUNT_BIG(DISTINCT v)" in found[2][0] and "GROUP BY k" in found[2][0]


@pytest.mark.parametrize("options", [
    dict(by="CustomerId", function="count_distinct", where="OrderDate = 2026-11"),
    dict(by="OrderDate", where="2026-11", columns=["CustomerId"]),
])
def test_sql_distinct_buyers_in_a_month(database, monkeypatch, options):
    tools, queries = ToolRegistry(None, None), []

    class Buyers(Sent):
        def rows(self, sql, params=()):
            queries.append((sql, params))
            return [("2026-11", 13, 16, 1, 16, None)]

    monkeypatch.setattr(tools.tools["query_database"], "func", lambda a, ctx: sql_lookup.Lookup(Buyers(), [CUSTOMERS, ORDERS], a, ctx).run())
    query = call("query_database", operation="group", table="Orders", period="month", **options)
    answer, _ = sql_chat(tools, Script(query, "Unknown"), "How many different customers bought something in November 2026?")
    assert len(queries) == 1 and "COUNT_BIG(DISTINCT v)" in queries[0][0] and "[CustomerId] AS v" in queries[0][0]
    assert "[OrderDate]" in queries[0][0] and "2026-11" in str(queries[0][1])
    assert "13" in answer and "16 rows" in answer


def test_sql_distinct_buyers_never_invent_the_month_or_change_other_counts():
    query = dict(operation="group", table="Orders", period="month")
    with pytest.raises(ValueError):
        looked_up("How many customers ordered in November?", by="CustomerId", function="count_distinct", **query)
    for prompt, extra in [("How many orders?", {}), ("How many customers?", {"function": "count"})]:
        sql = looked_up(prompt, by="OrderDate", where="2026-11", columns=["CustomerId"], **extra, **query)[2][0]
        assert "COUNT_BIG(DISTINCT v)" not in sql


def test_sql_count_request_for_the_only_linked_entity():
    clients = Table("dbo", "KhachHang", (Column("MaKH", "int", key=True),), ())
    bills = Table("dbo", "HoaDon", (Column("MaKH", "int", key=True), Column("NgayLap", "date")),
                  (Link("MaKH", "dbo.KhachHang", "MaKH"),))
    prompt = "Có bao nhiêu khách hàng đã mua hàng trong tháng 11 năm 2026?"
    query = dict(operation="total", table="HoaDon", where="NgayLap >= '2026-11-01' AND NgayLap <= '2026-11-30'", function="count")
    sql = looked_up(prompt, [clients, bills], **query)[2][0]
    assert "COUNT_BIG(DISTINCT v)" in sql and "[MaKH] AS v" in sql and "[NgayLap]" in sql
    for text in ("Có bao nhiêu hóa đơn?", "SELECT COUNT(*) FROM HoaDon"):
        assert "COUNT_BIG(DISTINCT v)" not in looked_up(text, [clients, bills], **query)[2][0]
    two = bills._replace(columns=(*bills.columns, Column("MaKH2", "int", key=True)),
                         links=(*bills.links, Link("MaKH2", "dbo.KhachHang", "MaKH")))
    with pytest.raises(ValueError, match="key"):
        looked_up(prompt, [clients, two], **query)


def test_sql_wrong_table_for_a_date_can_be_corrected(database, monkeypatch):
    employees = Table("dbo", "Employees", (Column("EmployeeId", "int", key=True), Column("Name", "nvarchar")))
    tables = [NAMED_CUSTOMERS, ORDERS, employees]
    database._keep({**database.settings, "tables": [t.id for t in tables]}, tables)
    tools = ToolRegistry(None, None)

    class Dates(Sent):
        def rows(self, sql, params=()):
            if "FROM [dbo].[Employees] AS t0" in sql:
                return [(0,)] if "COUNT_BIG" in sql else []
            return [("2026-12-11", 1, 1)]

    monkeypatch.setattr(tools.tools["query_database"], "func", lambda a, ctx: sql_lookup.Lookup(Dates(), tables, a, ctx).run())
    wrong = call("query_database", operation="rows", table="Employees", where="Name = 'Lê Thị Bình'", columns=["Name"], limit=1)
    right = call("query_database", operation="total", table="Orders", function="max", column="OrderDate", where="Customers.TenKH = 'Lê Thị Bình'")
    prompt = "When did Lê Thị Bình last order something?"
    answer, events = sql_chat(tools, Script(wrong, right, "December 11, 2026"), prompt)
    assert "December 11" in answer
    assert [s["status"] for e in events if (s := e.get("search")) and s["status"] != "searching"] == ["error", "done"]
    answer, _ = sql_chat(tools, Script(wrong, "999"), prompt)
    assert "SQL" in answer and "999" not in answer and "No matching rows" not in answer
    answer, _ = sql_chat(tools, Script(wrong), "Find the employee called Lê Thị Bình")
    assert answer == "No matching rows."
