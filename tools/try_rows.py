"""Only for a trial on GitHub, never merged: which rows end up in the new file when somebody asks for some rows of a table."""
import io
import random
import sys
import tempfile
import time
from pathlib import Path
from threading import Event
from types import SimpleNamespace

CODE, ENGINE, MODEL, PART = Path(sys.argv[1]).resolve(), sys.argv[2], sys.argv[3], int(sys.argv[4])
sys.path[:0] = [str(CODE), str(CODE / "tests")]
random.seed(7)
VI = ["Mã", "Ngày", "Khách hàng", "Thành phố", "Trạng thái", "Số tiền"]
EN = ["Code", "Date", "Customer", "City", "Status", "Amount"]
TOWNS = ["Hà Nội", "Huế", "Đà Nẵng", "Cần Thơ"]
STATES = dict(en=["Paid", "Unpaid", "Cancelled"], vi=["Đã thanh toán", "Chưa thanh toán", "Đã hủy"])
NAMES = ["Lê Đức Huy", "Võ Gia Hân", "Trần Văn An", "Phạm Thu Giang", "Đặng Thị Bình", "Nguyễn Văn An"]
ROWS = [(f"D{i:03}", f"2026-{random.randint(1, 12):02}-{random.randint(1, 28):02}", random.choice(NAMES), random.choice(TOWNS), random.choice([0, 0, 0, 1, 1, 2]),
         random.randint(10, 9999) * 1000) for i in range(1, 61)]


def rows(lang):
    return [[*r[:4], STATES[lang][r[4]], r[5]] for r in ROWS]


ASKS = [("en", "Export the unpaid orders to Excel", lambda r: r[4] == 1), ("en", "Remove the cancelled orders and save to Excel", lambda r: r[4] != 2),
        ("en", "Drop the rows where Status is Cancelled and save the rest to Excel", lambda r: r[4] != 2), ("en", "Exclude Huế and export to Excel", lambda r: r[3] != "Huế"),
        ("en", "Filter out the cancelled orders and save to Excel", lambda r: r[4] != 2), ("en", "Keep only the 5 largest orders and save to Excel", "top5"),
        ("en", "Save the orders of Trần Văn An to a new Excel file", lambda r: r[2] == "Trần Văn An"), ("en", "Export the orders from Hà Nội to Excel", lambda r: r[3] == "Hà Nội"),
        ("vi", "Lọc các đơn chưa thanh toán và lưu ra Excel", lambda r: r[4] == 1), ("vi", "Lọc các dòng có Trạng thái chưa thanh toán rồi lưu ra Excel", lambda r: r[4] == 1),
        ("vi", "Bỏ các đơn đã hủy rồi lưu ra Excel", lambda r: r[4] != 2), ("vi", "Xuất các đơn ở Huế ra Excel", lambda r: r[3] == "Huế"),
        ("vi", "Lọc 5 đơn có số tiền cao nhất rồi lưu ra Excel", "top5"), ("vi", "Loại bỏ đơn của Trần Văn An và lưu ra Excel", lambda r: r[2] != "Trần Văn An"),
        ("en", "Give me an Excel file with the unpaid orders", lambda r: r[4] == 1), ("vi", "Tạo file Excel gồm các đơn đã hủy", lambda r: r[4] == 2),
        ("en", "Export the orders that are not yet paid to Excel", lambda r: r[4] == 1), ("en", "Remove the customers from Huế and Cần Thơ, save the others to Excel", lambda r: r[3] not in ("Huế", "Cần Thơ")),
        ("en", "Save only the paid orders to a new workbook", lambda r: r[4] == 0), ("en", "Export the orders over 5,000,000 to Excel", lambda r: r[5] > 5_000_000),
        ("vi", "Lọc các đơn đã hủy và lưu ra Excel", lambda r: r[4] == 2), ("vi", "Lọc các đơn chưa được thanh toán ra file Excel", lambda r: r[4] == 1),
        ("vi", "Xóa các đơn bị hủy rồi lưu lại", lambda r: r[4] != 2), ("vi", "Lấy các đơn trên 5 triệu lưu ra file Excel", lambda r: r[5] > 5_000_000),
        ("vi", "Lưu các đơn của Phạm Thu Giang ra file Excel mới", lambda r: r[2] == "Phạm Thu Giang"), ("vi", "Lấy 3 đơn nhỏ nhất lưu ra file Excel", "low3"),
        ("vi", "Lọc các đơn từ tháng 7 trở đi và lưu ra Excel", lambda r: r[1] >= "2026-07"), ("en", "Export the orders of the first quarter to Excel", lambda r: r[1] < "2026-04"),
        ("en", "Remove the unpaid orders from Huế and save to Excel", lambda r: not (r[4] == 1 and r[3] == "Huế")), ("vi", "Xuất các đơn đã hủy ở Hà Nội ra Excel", lambda r: r[4] == 2 and r[3] == "Hà Nội"),
        ("en", "Export the unpaid orders over 5 million to Excel", lambda r: r[4] == 1 and r[5] > 5_000_000), ("vi", "Lọc các đơn chưa thanh toán trên 5 triệu và lưu ra Excel", lambda r: r[4] == 1 and r[5] > 5_000_000),
        ("en", "Keep the 3 smallest orders, save as Excel", "low3"), ("vi", "xuat cac don chua thanh toan ra excel", lambda r: r[4] == 1),
        ("en", "Export the unpaid orders or the ones over 5 million to Excel", lambda r: r[4] == 1 or r[5] > 5_000_000), ("en", "Export the orders between 2 and 5 million to Excel", lambda r: 2_000_000 <= r[5] <= 5_000_000),
        ("en", "Export orders after 2026-06-30 to Excel", lambda r: r[1] > "2026-06-30"), ("en", "Export the unpaid orders before 1 July 2026 to Excel", lambda r: r[4] == 1 and r[1] < "2026-07"),
        ("en", "Keep the orders over 5 million but not the cancelled ones, save to Excel", lambda r: r[4] != 2 and r[5] > 5_000_000), ("vi", "Lọc các đơn ở Huế và Hà Nội trên 5 triệu ra Excel", lambda r: r[3] in ("Huế", "Hà Nội") and r[5] > 5_000_000),
        ("en", "Remove the orders under 1 million and over 9 million, save to Excel", lambda r: 1_000_000 <= r[5] <= 9_000_000), ("vi", "Lọc các đơn của Võ Hân trên 5 triệu ra Excel", lambda r: False),
        ("en", "Export the paid orders over 5 million to Excel", lambda r: r[4] == 0 and r[5] > 5_000_000)]


def main():
    from openpyxl import Workbook, load_workbook
    from llmserver import state
    from llmserver.backends import LlamaServerBackend
    from llmserver.office_chat import OfficeChat
    from llmserver.office_mcp import operations
    from llmserver.office_worker import OfficeWorker
    from llmserver.tool_files import FileStore
    folder = tempfile.mkdtemp()
    state.FILES = store = FileStore(folder)
    state.TOOLS = SimpleNamespace(office_operations=lambda user: dict(operations()))
    state.OFFICE_WORKER = OfficeWorker(0, store)
    state.OFFICE_WORKER.start()
    while state.OFFICE_WORKER.snapshot()["status"] != "ok":
        time.sleep(.5)
    backend = LlamaServerBackend(ENGINE, MODEL, 8192, 0, log_dir=folder, parallel=1, threads=0)
    good = 0
    mine = [a for i, a in enumerate(ASKS) if i % 8 == PART]
    try:
        for lang, ask, wanted in mine:
            head, table = dict(en=EN, vi=VI)[lang], rows(lang)
            book, data = Workbook(), io.BytesIO()
            for row in [head, *table]:
                book.active.append(row)
            book.save(data)
            saved = store.save("u", "Orders.xlsx", data.getvalue(), kind="upload")
            text = '<file name="Orders.xlsx">\n## Sheet: Sheet\n' + "\n".join("\t".join(map(str, r)) for r in [head, *table]) + "\n</file>\n\n" + ask
            messages, start = [{"role": "user", "content": text}], time.time()
            office = OfficeChat.for_request({"id": "u"}, messages, [saved["id"]], False, [SimpleNamespace(name=n) for n in ("make_file", "analyze_table")], [saved])
            if wanted == "top5":
                expected = {r[0] for r in sorted(ROWS, key=lambda r: -r[5])[:5]}
            elif wanted == "low3":
                expected = {r[0] for r in sorted(ROWS, key=lambda r: r[5])[:3]}
            else:
                expected = {r[0] for r in ROWS if wanted(r)}
            if not office:
                print(f"CHAT   {ask}", flush=True)
                continue
            how, events = "menu" if office.menu else f"rule {office.stages}", list(office.stream(backend, messages, Event(), None, {"max_tokens": 2000}, lambda total, piece: None))
            files = [f for e in events if isinstance(e, dict) for f in e.get("search", {}).get("files", [])]
            said = " ".join("".join(e for e in events if isinstance(e, str)).split())
            if not files:
                print(f"NOFILE {time.time() - start:4.0f} s {how} {ask} -> {said[:200]}", flush=True)
                continue
            with open(store.get("u", files[0]["id"])["path"], "rb") as f:
                got = {str(r[0]) for r in load_workbook(io.BytesIO(f.read())).active.iter_rows(values_only=True) if r and r[0] and str(r[0]).startswith("D")}
            right = got == expected
            good += right
            print(f"{'RIGHT ' if right else 'WRONG '} {time.time() - start:4.0f} s {how} {ask} -> {len(got)} rows, {len(expected)} expected, {len(got - expected)} too many. {said[:240]}", flush=True)
    finally:
        backend.close()
        state.OFFICE_WORKER.close()
    print(f"{CODE.name}: {good} of {len(mine)} right")


if __name__ == "__main__":        # the Office worker is a second process that reads this file too
    main()
