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


ASKS = [("en", "Export the unpaid orders of An to Excel", lambda r: r[4] == 1 and r[2].endswith(" An")),
        ("vi", "Lọc các đơn từ tháng 3 đến tháng 5 và lưu ra Excel", lambda r: "2026-03" <= r[1] < "2026-06"),
        ("vi", "Lọc các đơn trong quý 2 chưa thanh toán rồi lưu ra Excel", lambda r: "2026-04" <= r[1] < "2026-07" and r[4] == 1),
        ("vi", "loc cac don da huy o Hue luu ra excel", lambda r: r[4] == 2 and r[3] == "Huế"),
        ("en", "Give me a spreadsheet of all orders except those from Huế, largest amount first", lambda r: r[3] != "Huế"),
        ("en", "Save the orders from March and April to Excel", lambda r: "2026-03" <= r[1] < "2026-05"),
        ("vi", "Xuất ra Excel các đơn có số tiền từ 2 đến 5 triệu", lambda r: 2_000_000 <= r[5] <= 5_000_000),
        ("vi", "Cho mình file Excel các đơn của Trần Văn An hoặc Nguyễn Văn An", lambda r: r[2] in ("Trần Văn An", "Nguyễn Văn An")),
        ("vi", "Tạo file Excel chỉ gồm đơn ở Huế, sắp xếp theo ngày mới nhất trước", lambda r: r[3] == "Huế"),
        ("en", "I need the 10 most recent orders as an Excel file", "new10"),
        ("en", "Export every order that isn't cancelled and is below 3 million", lambda r: r[4] != 2 and r[5] < 3_000_000),
        ("vi", "Tách riêng các đơn chưa thanh toán ra một file Excel mới giúp em", lambda r: r[4] == 1),
        ("vi", "Mình cần danh sách đơn trên 8 triệu, xuất Excel nhé", lambda r: r[5] > 8_000_000),
        ("en", "Who hasn't paid yet? Put them in an Excel file", lambda r: r[4] == 1),
        ("vi", "Bỏ các đơn dưới 1 triệu đi rồi lưu lại file Excel", lambda r: r[5] >= 1_000_000),
        ("en", "Export the orders of Lê Đức Huy in the second half of the year to Excel", lambda r: r[2] == "Lê Đức Huy" and r[1] >= "2026-07"),
        ("en", "Make an Excel file with the paid orders from Hà Nội and the unpaid orders from Huế", lambda r: (r[4], r[3]) in ((0, "Hà Nội"), (1, "Huế"))),
        ("vi", "Lưu các đơn tháng 12 ra Excel", lambda r: r[1] >= "2026-12"),
        ("vi", "Xuất đơn chưa thanh toán của khách Võ Gia Hân ra Excel", lambda r: r[4] == 1 and r[2] == "Võ Gia Hân"),
        ("en", "Export the orders dated 2026 with an amount of at least 9,000,000 to Excel", lambda r: r[5] >= 9_000_000)]


def doc(text):
    from docx import Document
    out = io.BytesIO()
    d = Document()
    d.add_heading("Hợp đồng dịch vụ", 1)
    for line in text:
        d.add_paragraph(line)
    d.save(out)
    return out.getvalue()


def pdf():
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    out = io.BytesIO()
    c = canvas.Canvas(out, pagesize=A4)
    for page in range(1, 6):
        c.drawString(72, 760, f"This is page number {page} of the report.")
        if page == 2:
            for i, row in enumerate([("Product", "Sales"), ("Chair", "120"), ("Table", "340"), ("Lamp", "75")]):
                for k, cell in enumerate(row):
                    c.rect(72 + 120 * k, 700 - 20 * i, 120, 20)
                    c.drawString(76 + 120 * k, 706 - 20 * i, cell)
        if page == 4:
            c.drawString(72, 720, "Call Maria at 0901234567 for questions.")
        c.showPage()
    c.save()
    return out.getvalue()


def deck():
    from pptx import Presentation
    out, p = io.BytesIO(), Presentation()
    for title, body in (("Welcome", "Our company"), ("Plan", "Three goals"), ("Prices", "Basic and Pro"), ("Contact", "sales@example.com")):
        s = p.slides.add_slide(p.slide_layouts[1])
        s.shapes.title.text, s.placeholders[1].text = title, body
    p.save(out)
    return out.getvalue()


def words(name, data):
    if name.endswith(".docx"):
        from docx import Document
        return "\n".join(p.text for p in Document(io.BytesIO(data)).paragraphs)
    if name.endswith(".pdf"):
        from pypdf import PdfReader
        return f"[{len(PdfReader(io.BytesIO(data)).pages)} pages, turned {[p.rotation for p in PdfReader(io.BytesIO(data)).pages]}] " + "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(data)).pages)
    if name.endswith(".pptx"):
        from pptx import Presentation
        return "\n---\n".join(" / ".join(x.text_frame.text for x in s.shapes if x.has_text_frame) for s in Presentation(io.BytesIO(data)).slides)
    if name.endswith(".xlsx"):
        from openpyxl import load_workbook
        return "\n".join("\t".join(str(v) for v in r) for r in load_workbook(io.BytesIO(data), data_only=False).active.iter_rows(values_only=True))
    return f"<{len(data)} bytes>"


CONTRACT = ["ACME ký hợp đồng với bà Trần Thị Hoa ngày 5 tháng 3 năm 2026.", "ACME giao hàng trong vòng 10 ngày.", "Thanh toán trong vòng 30 ngày kể từ ngày nhận hàng."]
OTHERS = [("Hợp đồng.docx", "Thay ACME bằng Contoso trong hợp đồng", lambda t: "ACME" not in t and t.count("Contoso") == 2),
          ("Hợp đồng.docx", "Change the company name from ACME to Contoso", lambda t: "ACME" not in t and t.count("Contoso") == 2),
          ("Hợp đồng.docx", "Đổi thời hạn thanh toán từ 30 ngày thành 45 ngày", lambda t: "45 ngày" in t and "30 ngày" not in t),
          ("Hợp đồng.docx", "Thêm vào cuối hợp đồng câu: Hợp đồng có hiệu lực từ ngày ký.", lambda t: t.rstrip().endswith("Hợp đồng có hiệu lực từ ngày ký.")),
          ("Hợp đồng.docx", "Thêm nhận xét vào đoạn về thanh toán: Cần hỏi lại kế toán", lambda t: "ACME" in t),
          ("Report.pdf", "Xóa trang 3", lambda t: "[4 pages" in t and "number 3" not in t), ("Report.pdf", "Remove page 3 from the PDF", lambda t: "[4 pages" in t and "number 3" not in t),
          ("Report.pdf", "Delete the last page", lambda t: "[4 pages" in t and "number 5" not in t), ("Report.pdf", "Che số điện thoại 0901234567 trong file", lambda t: "0901" not in t),
          ("Report.pdf", "Black out the phone number", lambda t: "0901" not in t), ("Report.pdf", "Xoay trang 1 sang phải", lambda t: "[90" in t),
          ("Report.pdf", "Chuyển bảng trong PDF sang Excel", lambda t: "Chair\t120" in t), ("Slides.pptx", "Xóa slide 4", lambda t: "Contact" not in t),
          ("Slides.pptx", "Đổi tiêu đề slide 2 thành Kế hoạch 2027", lambda t: "Kế hoạch 2027" in t and "Three goals" in t), ("Slides.pptx", "Add a slide about our prices: Basic 10, Pro 20", lambda t: t.count("---") == 4),
          ("Orders.xlsx", "Tính tổng số tiền theo thành phố rồi lưu ra Excel", lambda t: len(t.split("\n")) in (5, 6) and "Huế" in t), ("Orders.xlsx", "Vẽ biểu đồ cột tổng số tiền theo thành phố", lambda t: "bytes" in t or "Huế" in t),
          ("Orders.xlsx", "Thêm cột VAT bằng 10% của Số tiền", lambda t: "VAT" in t), ("Orders.xlsx", "Sắp xếp theo số tiền giảm dần và lưu lại", lambda t: [int(x.split("\t")[5]) for x in t.split("\n")[1:]] == sorted((r[5] for r in ROWS), reverse=True)),
          ("Orders.xlsx", "Đổi trạng thái đơn D003 thành Đã hủy", lambda t: "Đã hủy" in next(x for x in t.split("\n") if x.startswith("D003")))]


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
    mine, others = [a for i, a in enumerate(ASKS) if i % 8 == PART], [a for i, a in enumerate(OTHERS) if i % 8 == PART]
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
            elif wanted == "new10":
                expected = {r[0] for r in sorted(ROWS, key=lambda r: r[1])[-10:]}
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
        from llmserver.extract import extract_text
        for name, ask, fits in others:
            if name == "Orders.xlsx":
                book, data = Workbook(), io.BytesIO()
                for row in [VI, *rows("vi")]:
                    book.active.append(row)
                book.save(data)
                data = data.getvalue()
            else:
                data = doc(CONTRACT) if name.endswith("docx") else pdf() if name.endswith("pdf") else deck()
            saved, start = store.save("u", name, data, kind="upload"), time.time()
            messages = [{"role": "user", "content": f'<file name="{name}">\n{extract_text(name, data)}\n</file>\n\n{ask}'}]
            office = OfficeChat.for_request({"id": "u"}, messages, [saved["id"]], False, [SimpleNamespace(name=n) for n in ("make_file", "analyze_table")], [saved])
            if not office:
                print(f"CHAT   {name}: {ask}", flush=True)
                continue
            how, events = "menu" if office.menu else f"rule {office.stages}", list(office.stream(backend, messages, Event(), None, {"max_tokens": 2000}, lambda total, piece: None))
            files = [f for e in events if isinstance(e, dict) for f in e.get("search", {}).get("files", [])]
            said = " ".join("".join(e for e in events if isinstance(e, str)).split())
            if not files:
                print(f"NOFILE {time.time() - start:4.0f} s {how} {name}: {ask} -> {said[:300]}", flush=True)
                continue
            with open(store.get("u", files[-1]["id"])["path"], "rb") as f:
                got = words(files[-1]["name"], f.read())
            right = fits(got)
            good += right
            print(f"{'RIGHT ' if right else 'WRONG '} {time.time() - start:4.0f} s {how} {name}: {ask} -> {files[-1]['name']}: {got[:400]!r} said {said[:240]}", flush=True)
    finally:
        backend.close()
        state.OFFICE_WORKER.close()
    print(f"{CODE.name}: {good} of {len(mine) + len(others)} right")


if __name__ == "__main__":        # the Office worker is a second process that reads this file too
    main()
