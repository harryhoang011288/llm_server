"""The connection to a SQL Server: who may set it up and use it, where its login stays, and what the model is offered.
What a real SQL Server answers is tried in test_sql_server_real.py."""
import datetime as dt
import json
import os
import threading
import zipfile
from decimal import Decimal
from types import SimpleNamespace

import pytest

from conftest import FAKE_ENGINE, FAKES, set_password
from llmserver import office_chat, sql_lookup, sql_server, sql_tool, state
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


@pytest.mark.parametrize("error,tries", [
    ((20002, b"Adaptive Server connection failed"), 2), ((18456, b"Cannot open database \"Shop\" requested by the login."), 2), ((18456, b"Login failed for user"), 1)])
def test_a_connection_that_breaks_off_is_tried_once_more(driver, monkeypatch, error, tries):
    import pymssql
    database, connect, tried = SqlServer(None), pymssql.connect, []
    database.save(GIVEN)

    def broken(**given):
        tried.append(given)
        if len(tried) == 1 or always:
            raise pymssql.OperationalError(error)
        return connect(**given)
    monkeypatch.setattr(pymssql, "connect", broken)
    monkeypatch.setattr(sql_server.time, "sleep", lambda seconds: None)
    for always in (False, True):
        tried.clear()
        try:
            with database.asking():
                assert tries == 2 and not always
        except Unavailable:
            assert tries == 1 or always
        assert len(tried) == tries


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

    s.post("/api/users", json={"username": "maria", "password": "maria-password-1"}).raise_for_status()
    maria = s.login("maria", "maria-password-1")
    assert "query_database" not in maria.get("/api/tools").text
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
    ("Nothing = 1", "no column"), ("Total", "can't read the condition"), ("Total = 1 or Total = 2", "'or' isn't supported"), ("Customers.City in ()", "list the values")])
def test_unclear_filters_are_refused(database, where, problem):
    with pytest.raises(ValueError, match=problem):
        sql_lookup.Lookup(None, [CUSTOMERS, ORDERS], dict(operation="rows", table="Orders", where=where), None)


# ---------------------------------------------------------------- calls as a small model makes them (tools/benchmark_database.py)
class Sent:
    """Takes the place of the database: keeps what is sent, and finds nothing."""

    def __init__(self):
        self.sql = []

    def rows(self, sql, params=()):
        self.sql.append(sql)
        return [(None, 1, 1)] if ",COUNT_BIG(*),COUNT_BIG(v) FROM (" in sql else [(0,)] if sql.startswith("SELECT COUNT_BIG(CASE") else []


def looked_up(**args):
    db = Sent()
    lookup = sql_lookup.Lookup(db, [NAMED_CUSTOMERS, ORDERS], args, None)
    return lookup, lookup.run(), db.sql


NAMED_CUSTOMERS = CUSTOMERS._replace(columns=(*CUSTOMERS.columns, Column("TenKH", "nvarchar")))


@pytest.mark.parametrize("args", [dict(columns=["OrderId", "Total"], function="sum"), dict(columns=["Total"]), dict(function="sum"), dict(column="Total")])
def test_the_amount_can_stand_in_the_wrong_place(args):
    assert "SUM(v)" in looked_up(operation="group", table="Orders", by="CustomerId", **args)[2][0]


def test_a_period_is_not_dropped():
    for operation in ("top", "total", "rows"):
        with pytest.raises(ValueError, match="put it in where, such as \"OrderDate = 20"):
            looked_up(operation=operation, table="Orders", column="Total", function="sum", period="year")
    assert looked_up(operation="top", table="Orders", column="Total", period="year", where="OrderDate = 2026")


@pytest.mark.parametrize("operation", ["top", "total"])
def test_the_best_of_a_group_is_a_group(operation):
    """Asked for the product that sells best, the 4B wrote top with by, and got the largest single line."""
    assert "GROUP BY k ORDER BY f DESC" in looked_up(operation=operation, table="Orders", by="CustomerId", column="Total", limit=1)[2][0]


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


@pytest.mark.parametrize("asked,where,searched", [
    ("What is the salary of Lê Thu Hà?", "TenKH = 'Lê Thu Hà'", False), ("Find Lê Thu Hà on the internet too", "TenKH = 'Lê Thu Hà'", True),
    ("Orders in Huế, and its weather?", "City = Huế", True)])
def test_a_name_from_the_database_stays_inside(database, monkeypatch, asked, where, searched):
    """Asked for a salary that no table holds, the 4B searched the web for the employee."""
    tools, looked = ToolRegistry(None, None), []
    monkeypatch.setattr(state, "TOOLS", tools)
    monkeypatch.setattr("llmserver.lookups.web_search", lambda queries: looked.append(queries) or [{"title": "T", "url": "https://t.example", "snippet": "Found"}])
    monkeypatch.setattr(tools.tools["query_database"], "func", lambda args, ctx: sql_lookup.Lookup(Sent(), [NAMED_CUSTOMERS, ORDERS], args, ctx).head(1))
    script = Script(call("query_database", operation="rows", table="Customers", where=where), call("web_search", queries=["Le Thu Ha salary", "Hue weather"]), "Done.")
    pieces = list(stream_with_tools(script, [{"role": "user", "content": asked}], threading.Event(), server_tools=tools.for_user({"role": "admin"}),
                                    web=True, tool_ctx=ToolContext({"role": "admin"}, None, asked)))
    last = script.calls[-1][0][-1]["content"]
    assert bool(looked) == searched and ("Found" in last if searched else "Not searched: Lê Thu Hà is in the company's database" in last)
    assert "".join(p for p in pieces if isinstance(p, str)) == "Done."


def test_the_benchmark_knows_a_right_answer():
    day = dt.date(2026, 12, 11)
    for text, needed in [("Tổng là **7.722.006.000 VND**.", [7_722_006_000]), ("About 7.72 billion", [7_722_006_000]), ("khoảng 38,3 triệu đồng", [38_325_736]),
                         ("Hanoi has 14", ["Hà Nội", 14]), ("On December 11, 2026", [day]), ("ngày 11/12/2026", [day])]:
        assert benchmark_database.holds(text, needed) == []
    assert benchmark_database.holds("7,000,000 in Huế on 2026-12-01", [7_722_006_000, "Hà Nội", day]) == ["7722006000", "Hà Nội", "2026-12-11"]
    assert benchmark_database.holds("16,096,809,000 in all", [("not", 16_096_809_000)]) and not benchmark_database.holds("7,722,006,000", [("not", 16_096_809_000)])
    assert len(benchmark_database.questions()) == 32
