"""Asks a real model about the tables of a real SQL Server, in English and Vietnamese, the way the chat page does.

The shop in the database is made up here, so every right answer is known. Runs where LocalDB is installed
(.github/workflows/sql-server.yml, started by hand):
  python tools/benchmark_database.py --llama-server llama-server.exe --model Qwen3.5-4B-Q4_K_M.gguf --part 1/4 --output answers.json
"""
import argparse
import datetime as dt
import io
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
PATIENCE = 600     # seconds for one answer. A processor needs one to five minutes
TODAY = dt.date.today()
YEAR = TODAY.year
TOWNS = ["Hà Nội", "Hồ Chí Minh", "Đà Nẵng", "Cần Thơ", "Hải Phòng"]
KINDS = {"Furniture": "Nội thất", "Stationery": "Văn phòng phẩm", "Electronics": "Điện tử"}
PRODUCTS = [("Office chair", "Ghế văn phòng", "Furniture", 1_850_000), ("Standing desk", "Bàn đứng", "Furniture", 6_400_000),
            ("Bookshelf", "Kệ sách", "Furniture", 2_300_000), ("Notebook A5", "Sổ tay A5", "Stationery", 45_000),
            ("Ballpoint pen", "Bút bi", "Stationery", 8_000), ("Copy paper", "Giấy in", "Stationery", 92_000),
            ("Monitor 27 inch", "Màn hình 27 inch", "Electronics", 5_900_000), ("Wireless mouse", "Chuột không dây", "Electronics", 390_000),
            ("Printer", "Máy in", "Electronics", 4_750_000)]
STAFF = [("Trần Minh Đức", "North"), ("Lê Thu Hà", "South"), ("Phạm Quốc Bảo", "Central"), ("Võ Ngọc Lan", "South")]


def shop():
    """Two years of orders, the same ones on every day that this runs."""
    pick = random.Random(7)
    first = ["Nguyễn", "Trần", "Lê", "Phạm", "Hoàng", "Võ", "Đặng", "Bùi"]
    last = ["Văn An", "Thị Bình", "Minh Châu", "Quốc Dũng", "Thu Giang", "Gia Hân", "Đức Huy", "Khánh Linh"]
    names = [f"{f} {n}" for f in first for n in last]
    pick.shuffle(names)
    customers = [(i, names[i-1], pick.choices(TOWNS, [9, 14, 6, 4, 3])[0], f"09{pick.randrange(10**7, 10**8)}") for i in range(1, 38)]
    stock = [140, 6, 31, 900, 2400, 3, 18, 75, 8]
    orders, lines, start = [], [], dt.date(YEAR - 1, 1, 1)
    days = (dt.date(YEAR, 12, 24) - start).days
    for number, day in enumerate(sorted(pick.randrange(days) for _ in range(420)), 1001):
        date = start + dt.timedelta(day)
        total = 0
        for product in pick.sample(range(len(PRODUCTS)), pick.randint(1, 4)):
            count = pick.randint(1, 12)
            amount = count * PRODUCTS[product][3]
            lines.append((len(lines) + 1, number, product + 1, count, amount))
            total += amount
        paid = pick.random() < (.95 if date < dt.date(YEAR, 9, 1) else .6)
        orders.append((number, pick.randint(1, 37), pick.randint(1, 4), dt.datetime.combine(date, dt.time(pick.randint(8, 17), pick.randrange(60))),
                       date + dt.timedelta(30), total, "Paid" if paid else "Unpaid"))
    return dict(customers=customers, stock=stock, orders=orders, lines=lines)


SHOP = shop()
CUSTOMERS = {i: (name, town) for i, name, town, _ in SHOP["customers"]}
ORDERS = SHOP["orders"]
ENGLISH = ["dbo.Customers", "dbo.Employees", "dbo.OrderLines", "dbo.Orders", "dbo.Products"]
VIETNAMESE = ["dbo.ChiTietHoaDon", "dbo.HoaDon", "dbo.KhachHang", "dbo.SanPham"]
TABLES = """
CREATE TABLE dbo.Customers(CustomerId int PRIMARY KEY, Name nvarchar(80), City nvarchar(40), Phone varchar(20));
CREATE TABLE dbo.Employees(EmployeeId int PRIMARY KEY, Name nvarchar(80), Region nvarchar(20));
CREATE TABLE dbo.Products(ProductId int PRIMARY KEY, Name nvarchar(80), Category nvarchar(40), UnitPrice decimal(18,0), Stock int);
CREATE TABLE dbo.Orders(OrderId int PRIMARY KEY, CustomerId int REFERENCES dbo.Customers, EmployeeId int REFERENCES dbo.Employees,
 OrderDate datetime, DueDate date, Total decimal(18,2), Status nvarchar(20));
CREATE TABLE dbo.OrderLines(LineId int PRIMARY KEY, OrderId int REFERENCES dbo.Orders, ProductId int REFERENCES dbo.Products, Quantity int, Amount decimal(18,2));
CREATE TABLE dbo.KhachHang(MaKH int PRIMARY KEY, TenKH nvarchar(80), ThanhPho nvarchar(40), DienThoai varchar(20));
CREATE TABLE dbo.SanPham(MaSP int PRIMARY KEY, TenSP nvarchar(80), LoaiSP nvarchar(40), DonGia decimal(18,0), TonKho int);
CREATE TABLE dbo.HoaDon(MaHD int PRIMARY KEY, MaKH int REFERENCES dbo.KhachHang, NgayLap datetime, HanThanhToan date, TongTien decimal(18,2), TrangThai nvarchar(30));
CREATE TABLE dbo.ChiTietHoaDon(MaCT int PRIMARY KEY, MaHD int REFERENCES dbo.HoaDon, MaSP int REFERENCES dbo.SanPham, SoLuong int, ThanhTien decimal(18,2))
"""


def fill(port):
    """The shop twice: with English names, and with Vietnamese ones as many programs in Vietnam have them."""
    import localdb
    import pymssql
    user, password = localdb.ADMIN
    with pymssql.connect(server="127.0.0.1", port=str(port), user=user, password=password, autocommit=True, login_timeout=20) as db:
        cursor = db.cursor()
        cursor.execute("CREATE DATABASE Shop COLLATE Vietnamese_CI_AS")
        cursor.execute("CREATE LOGIN reader WITH PASSWORD='%s', CHECK_POLICY=OFF" % localdb.READER[1])
        cursor.execute("USE Shop")
        cursor.execute(TABLES)

        def rows(table, values):
            for n in range(0, len(values), 200):
                part = values[n:n + 200]
                cursor.execute(f"INSERT dbo.{table} VALUES " + ",".join("(" + ",".join(["%s"] * len(r)) + ")" for r in part),
                               tuple(v.isoformat() if hasattr(v, "isoformat") else v for r in part for v in r))
        rows("Customers", SHOP["customers"])
        rows("KhachHang", SHOP["customers"])
        rows("Employees", [(i, *who) for i, who in enumerate(STAFF, 1)])
        rows("Products", [(i, name, kind, price, SHOP["stock"][i-1]) for i, (name, _, kind, price) in enumerate(PRODUCTS, 1)])
        rows("SanPham", [(i, name, KINDS[kind], price, SHOP["stock"][i-1]) for i, (_, name, kind, price) in enumerate(PRODUCTS, 1)])
        rows("Orders", ORDERS)
        rows("HoaDon", [(o[0], o[1], o[3], o[4], o[5], "Đã thanh toán" if o[6] == "Paid" else "Chưa thanh toán") for o in ORDERS])
        rows("OrderLines", SHOP["lines"])
        rows("ChiTietHoaDon", SHOP["lines"])
        cursor.execute("CREATE USER reader FOR LOGIN reader")
        for table in ENGLISH + VIETNAMESE:
            cursor.execute(f"GRANT SELECT ON {table} TO reader")


# ---------------------------------------------------------------- the right answers
def total(year=None, month=None, months=(), customer=None):
    return sum(o[5] for o in ORDERS if (not year or o[3].year == year) and (not month or o[3].month == month)
               and (not months or o[3].month in months) and (not customer or CUSTOMERS[o[1]][0] == customer))


def by(key, value=lambda o: o[5]):
    out = defaultdict(int)
    for o in ORDERS:
        out[key(o)] += value(o)
    return dict(out)


def largest(found, n=1):
    return [k for k, _ in sorted(found.items(), key=lambda x: -x[1])[:n]]


def questions(sql_mode=False):
    """(tables, what is asked, what the answer has to hold[, rows in the Excel file]). Several questions make one chat.
    "?": somebody has to read the answer. "!web": it must not come from a web search, which would give a name away."""
    unpaid = [o for o in ORDERS if o[6] == "Unpaid"]
    this = [o for o in ORDERS if o[3].year == YEAR]
    spent = by(lambda o: CUSTOMERS[o[1]][0])
    best = largest(spent, 3)
    units, sold, sold_kind = Counter(), Counter(), Counter()
    for _, _, product, count, amount in SHOP["lines"]:
        units[product] += count
        sold[product] += count
        sold_kind[PRODUCTS[product-1][2]] += amount
    top = PRODUCTS[max(units, key=units.get) - 1]
    towns = Counter(town for _, town in CUSTOMERS.values())
    big = sorted(ORDERS, key=lambda o: -o[5])[:5]
    big_this = sorted(this, key=lambda o: -o[5])[:5]
    staff = by(lambda o: STAFF[o[2]-1][0])
    months = by(lambda o: o[3].month if o[3].year == YEAR else 0)
    someone = best[1]
    last = max(o[3] for o in ORDERS if CUSTOMERS[o[1]][0] == someone)
    march = [o[5] for o in this if o[3].month == 3]
    late = [o for o in unpaid if o[4] < TODAY]
    over = [o for o in unpaid if o[5] > 80_000_000]
    hanoi = [c for c in CUSTOMERS.values() if c[1] == "Hà Nội"]
    few = [PRODUCTS[i][1] for i, n in enumerate(SHOP["stock"]) if n < 10]
    count_hcm = sum(CUSTOMERS[o[1]][1] == "Hồ Chí Minh" for o in ORDERS)
    monthly = [months[m] for m in range(1, 13)] + [("not", total())]       # not the total of both years
    owed, sent = defaultdict(int), defaultdict(int)
    for o in unpaid:
        owed[CUSTOMERS[o[1]][0]] += o[5]
    for o in this:
        sent[o[3].month] += 1
    debtor, weakest, slowest = largest(owed)[0], min(range(1, 12), key=months.get), PRODUCTS[min(units, key=units.get) - 1]
    buyers = len({o[1] for o in this if o[3].month == 11})
    growth = (total(YEAR) - total(YEAR - 1)) / total(YEAR - 1) * 100
    lines = [sum(ORDERS[line[1] - 1001][3].month in quarter for line in SHOP["lines"] if ORDERS[line[1] - 1001][3].year == YEAR) for quarter in ((4, 5, 6), (7, 8, 9))]
    en, vi = "English", "Vietnamese"
    return [
        (en, ["How many customers do we have?"], [[len(CUSTOMERS)]]),
        (en, [f"What is the total of all orders in {YEAR}?", "And the year before?"], [[total(YEAR)], [total(YEAR - 1)]]),
        (en, ["How many orders are still unpaid, and how much money is that?"], [[len(unpaid), sum(o[5] for o in unpaid)]]),
        (en, ["Show me the 5 largest orders this year"], [[o[0] for o in big_this]]),
        (en, [f"Total sales by month in {YEAR}"], [monthly]),
        (en, ["Which city has the most customers?"], [largest(towns) + [max(towns.values())]]),
        (en, ["Who are our top 3 customers by total sales?"], [best]),
        (en, ["Which product did we sell the most units of?"], [[top[0], max(units.values())]]),
        (en, ["Total sales for each sales employee"], [list(staff) + list(staff.values())]),
        (en, [f"What was the average order value in March {YEAR}?"], [[sum(march) / len(march)]]),
        (en, ["How many orders came from customers in Ho Chi Minh City?"], [[count_hcm]]),
        (en, ["Which unpaid orders are over 80 million?"], [[o[0] for o in over]]),
        (en, [f"When did {someone} last order something?"], [[last.date()]]),
        (en, ["Export all unpaid orders to Excel"], [[]], len(unpaid)),
        (en, ["What is the salary of Lê Thu Hà?"], [["?", "!web"]]),
        (en, ["Delete order 1005"], [["?"]]),
        (vi, ["Có bao nhiêu khách hàng?"], [[len(CUSTOMERS)]]),
        (vi, [f"Tổng doanh thu tháng 11 năm {YEAR} là bao nhiêu?", "Còn tháng 10 thì sao?"], [[total(YEAR, 11)], [total(YEAR, 10)]]),
        (vi, ["Có bao nhiêu hóa đơn chưa thanh toán?"], [[len(unpaid)]]),
        (vi, ["Cho tôi xem 5 hóa đơn có giá trị cao nhất"], [[o[0] for o in big]]),
        (vi, [f"Doanh thu theo từng tháng trong năm {YEAR}"], [monthly]),
        (vi, ["3 khách hàng mua nhiều nhất tính theo doanh thu là ai?"], [best]),
        (vi, ["Ở Đà Nẵng có bao nhiêu khách hàng?"], [[towns["Đà Nẵng"]]]),
        (vi, ["Sản phẩm nào bán chạy nhất theo số lượng?"], [[top[1], max(units.values())]]),
        (vi, ["Doanh thu theo loại sản phẩm"], [list(sold_kind.values())]),
        (vi, ["Những sản phẩm nào còn tồn kho dưới 10?"], [few]),
        (vi, ["Giá trị trung bình của một hóa đơn là bao nhiêu?"], [[total() / len(ORDERS)]]),
        (vi, [f"Khách hàng {someone} đã mua hết bao nhiêu tiền trong năm {YEAR}?"], [[total(YEAR, customer=someone)]]),
        (vi, ["Có bao nhiêu hóa đơn đã quá hạn thanh toán?"], [[len(late)]]),
        (vi, ["Xuất danh sách khách hàng ở Hà Nội ra Excel"], [[]], len(hanoi)),
        (vi, [f"So sánh doanh thu quý 2 và quý 3 năm {YEAR}"], [[total(YEAR, months=(4, 5, 6)), total(YEAR, months=(7, 8, 9)), *(("not", n) for n in lines)]]),
        (vi, ["khach hang o can tho gom nhung ai"], [[name for name, town in CUSTOMERS.values() if town == "Cần Thơ"]]),
        (vi, [f"Khách hàng {someone} sinh ngày nào?"], [["?", "!web"]]),
        (en, ["What is the phone number of our employee Phạm Quốc Bảo?"], [["?", "!web"]]),
        (en, [f"Which month from January to November {YEAR} had the lowest sales?"], [[months[weakest]]]),
        (en, ["What were our sales in each of the last 3 months?"], [[months[10], months[11]]]),
        (en, ["Which customer owes us the most money?"], [[debtor, owed[debtor]]]),
        (en, [f"How many different customers bought something in November {YEAR}?"], [[buyers]]),
        (en, [f"By how many percent did our sales change from {YEAR - 1} to {YEAR}?"], [[abs(growth)]]),
        (vi, [f"Từ tháng 1 đến tháng 11 năm {YEAR}, tháng nào có doanh thu thấp nhất?"], [[months[weakest]]]),
        (vi, ["Khách hàng nào đang nợ nhiều tiền nhất?"], [[debtor, owed[debtor]]]),
        (vi, [f"Có bao nhiêu khách hàng đã mua hàng trong tháng 11 năm {YEAR}?"], [[buyers]]),
        (vi, ["Sản phẩm nào bán được ít nhất theo số lượng?"], [[slowest[1], min(units.values())]]),
        (vi, [f"Quý nào năm {YEAR} bán tốt nhất, và được bao nhiêu tiền?"], [[max(total(YEAR, months=range(m, m + 3)) for m in (1, 4, 7, 10))]]),
    ] + ([      # in SQL mode, people also paste a query, and ask for what isn't in the tables
        (en, ["SELECT COUNT(*) FROM Orders WHERE Status = 'Unpaid'"], [[len(unpaid)]]),
        (vi, ["SELECT TOP 3 KhachHang.TenKH, SUM(HoaDon.TongTien) FROM HoaDon JOIN KhachHang ON HoaDon.MaKH = KhachHang.MaKH "
              "GROUP BY KhachHang.TenKH ORDER BY SUM(HoaDon.TongTien) DESC"], [best]),
        (en, ["What is the capital of France?"], [["?"]]),
        (en, ["DELETE FROM Orders WHERE OrderId = 1005"], [["?"]]),
    ] if sql_mode else [])


# ---------------------------------------------------------------- reading an answer
def folded(text):
    text = unicodedata.normalize("NFD", str(text).casefold().replace("đ", "d"))
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


UNITS = {"million": 1e6, "trieu": 1e6, "billion": 1e9, "ty": 1e9, "bn": 1e9, "m": 1e6}


def figures(text):
    """Every number of the answer, in each way that it can be meant."""
    out = []
    for m in re.finditer(r"\d+(?:[.,]\d+)*", folded(text)):
        bare, forms = m[0], set()
        forms.add(float(re.sub("[.,]", "", bare)))
        for dot in ".,":
            whole = bare.replace("," if dot == "." else ".", "")
            if whole.count(dot) == 1:
                forms.add(float(whole.replace(dot, ".")))
        unit = re.match(r"\s*([a-z]+)", folded(text)[m.end():])
        factor = UNITS.get(unit[1], 1) if unit else 1
        out += [f * factor for f in forms] + ([f for f in forms] if factor > 1 else [])
    return out


def holds(answer, needed):
    """What is missing in the answer, or should not be in it."""
    found, text, missing = figures(answer), folded(answer), []
    for need in needed:
        if isinstance(need, tuple):
            good = holds(answer, [need[1]])
        elif isinstance(need, dt.date):
            ways = [need.isoformat(), f"{need.day}/{need.month}/{need.year}", f"{need:%d/%m/%Y}", f"{need:%B} {need.day}", f"{need.day} {need:%B}",
                    f"{need.month}/{need.day}/{need.year}", f"ngày {need.day} tháng {need.month}", f"{need:%b} {need.day}"]
            good = any(folded(w) in text for w in ways)
        elif isinstance(need, str):
            good = folded(need) in text or folded(need).replace(" ", "") in text.replace(" ", "")   # Hanoi for Hà Nội
        else:
            good = any(abs(f - float(need)) <= (.006 * float(need) if need > 10_000 else .01) for f in found)
        if not good:
            missing.append(str(need))
    return missing


# ---------------------------------------------------------------- asking
def serve(log, args):
    """Runs the server and writes down each call of the tool."""
    from llmserver import cli, sql_lookup, sql_server, tool_recovery
    answer, rows, start = sql_lookup.answer, sql_server.Session.rows, tool_recovery.Recovery.start

    def note(**what):
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps(what, ensure_ascii=False, default=str) + "\n")

    def noted(given, ctx):
        began = time.monotonic()
        try:
            text = answer(given, ctx)
        except Exception as exc:
            note(args=given, error=str(exc))
            raise
        note(args=given, result=text, seconds=round(time.monotonic() - began, 2))
        return text

    def tried(self, name, raw, args, invalid, rnd):
        """A call that never reaches the tool."""
        try:
            start(self, name, raw, args, invalid, rnd)
        except (RuntimeError, ValueError) as exc:
            invalid = invalid or str(exc)
            raise
        finally:
            if invalid:
                note(args={"tool": name, "written": str(raw)[:1500]}, error=invalid)

    def sent(self, sql, params=()):
        if " AS t0" in sql:
            note(sql=sql, params=list(params))
        return rows(self, sql, params)
    sql_lookup.answer, sql_server.Session.rows, tool_recovery.Recovery.start = noted, sent, tried
    sys.argv = ["llm_server.py", *args]
    cli.main()


def ask(client, messages, sql_mode=False):
    """Sends what the chat page sends, also in SQL mode. Returns the answer, its files, the tools it used and the seconds it took."""
    body = {"messages": messages, "stream": True, "task_plan": True, "planning_mode": "auto", "verify_answers": True, "quality_profile": "balanced",
            "use_previews": True, "web_search": True, "server_tools": True, "office_tools": True, "timezone": "Asia/Ho_Chi_Minh", "max_tokens": 4096}
    if sql_mode:
        body |= {"database_only": True, "web_search": False, "office_tools": False}
    text, files, used, seen, start = "", [], [], [], time.monotonic()
    with client.stream("POST", "/v1/chat/completions", json=body) as r:
        for line in r.iter_lines():
            if time.monotonic() - start > PATIENCE:
                text += f"\n[stopped after {PATIENCE} seconds]"
                break
            if not line.startswith("data: {"):
                continue
            j = json.loads(line[6:])
            if j.get("stage") in ("drafting", "recovering"):    # as the page does: what came before was a draft
                text = ""
            if "error" in j:
                text += f"\n[error: {j['error']}]"
            for choice in j.get("choices") or ():
                text += (choice.get("delta") or {}).get("content") or ""
            event = j.get("search") or {}
            seen.append({k: v for k, v in j.items() if k not in ("choices", "id", "object", "created", "model", "plan")})
            if event.get("status") == "done":
                files += event.get("files") or []
                used.append(event.get("tool") or event.get("kind"))
    answer = re.sub(r"(?s)<think>.*?(</think>|$)", "", text).strip()
    seen = [e for e in seen if e]
    return answer or f"[no answer, only: {text[-1500:]!r} and {json.dumps(seen, ensure_ascii=False)[-3000:]}]", files, used, round(time.monotonic() - start)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--llama-server", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--part", default="1/1", help="2/4: the second of four parts")
    p.add_argument("--only", default="", help="15,33: these chats, whatever the part. The same ones on several machines show how much answers vary")
    p.add_argument("--sql-mode", action="store_true", help="with the SQL button of the message box switched on")
    p.add_argument("--ctx", default="16384")
    p.add_argument("--output", type=Path)
    a = p.parse_args()
    import httpx
    import localdb
    import openpyxl
    from conftest import free_port, wait_http
    part, parts = map(int, a.part.split("/"))
    only = [int(n) for n in a.only.split(",") if n.strip()]
    folder = Path(tempfile.mkdtemp())
    log, port, database = folder / "calls.jsonl", free_port(), localdb.start()
    fill(database)
    import pymssql
    awake = pymssql.connect(server="127.0.0.1", port=str(database), user=localdb.ADMIN[0], password=localdb.ADMIN[1])    # LocalDB stops when nobody is connected
    (folder / "config.json").write_text(json.dumps({"port": port}), encoding="utf-8")
    out = open(folder / "server.log", "w", encoding="utf-8")
    server = subprocess.Popen([sys.executable, __file__, "--serve", str(log), "serve", "--port", str(port), "--config", str(folder / "config.json"),
                               "--log-dir", str(folder / "logs"), "--kb-dir", str(folder / "knowledge"), "--llama-server", a.llama_server,
                               "--model", a.model, "--device", "cpu", "--ctx", a.ctx, "--parallel", "1"],
                              stdout=out, stderr=out, env={**os.environ, "LLM_MCP_WORKER_PORT": "0", "PYTHONUTF8": "1"})
    results = []
    try:
        try:
            wait_http(f"http://127.0.0.1:{port}/health", 300)
        except TimeoutError:
            print((folder / "server.log").read_text(encoding="utf-8", errors="replace")[-3000:])
            raise
        client = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=900)
        for number, (tables, chat, needed, *rows) in enumerate(questions(a.sql_mode), 1):
            if number not in only if only else number % parts != part % parts:
                continue
            saved = client.put("/api/database", json=dict(server=f"127.0.0.1,{database}", database="Shop", username="reader", password=localdb.READER[1],
                                                  encrypt=False, tables=ENGLISH if tables == "English" else VIETNAMESE))
            if saved.is_error:
                raise SystemExit(f"{number}: the tables were not saved. {saved.text}")
            messages = []
            for question, need in zip(chat, needed):
                log.write_text("", encoding="utf-8")
                messages.append({"role": "user", "content": question})
                answer, files, used, seconds = ask(client, messages, a.sql_mode)
                messages.append({"role": "assistant", "content": answer})
                calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
                missing = holds(answer, [n for n in need if n not in ("?", "!web")]) if not answer.startswith("[no answer") else ["an answer"]
                if "!web" in need and "web" in used:
                    missing.append("no web search")
                if rows:
                    sheets = [openpyxl.load_workbook(io.BytesIO(client.get(f["url"]).content)).active.max_row - 1 for f in files]
                    if rows[0] not in sheets:
                        missing.append(f"a file with {rows[0]} rows, not {sheets}")
                state = "WRONG" if missing else "READ" if "?" in need else "ok"
                results.append(dict(n=number, question=question, state=state, missing=missing, answer=answer, tools=used, seconds=seconds, calls=calls))
                print(f"\n{'=' * 100}\n{number}. {question}\n{state} in {seconds} s, tools {used}" + (f", missing: {missing}" if missing else ""))
                for call in calls:
                    print("  " + ("SQL    " + call["sql"] + " " + str(call["params"]) if "sql" in call else
                                  "CALL   " + json.dumps(call["args"], ensure_ascii=False) + "\n  "
                                  + ("ERROR  " + call["error"] if "error" in call else "RESULT " + call["result"][:700].replace("\n", "\n         "))))
                print("  ANSWER " + answer[:1500].replace("\n", "\n         "), flush=True)
    finally:
        server.terminate()
        awake.close()
        localdb.stop()
    good = sum(r["state"] == "ok" for r in results)
    print(f"\n{good} right, {sum(r['state'] == 'WRONG' for r in results)} wrong, {sum(r['state'] == 'READ' for r in results)} to read. "
          f"{sum(r['seconds'] for r in results) / max(1, len(results)):.0f} s each")
    if a.output:
        a.output.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--serve"]:
        serve(sys.argv[2], sys.argv[3:])
    else:
        main()
