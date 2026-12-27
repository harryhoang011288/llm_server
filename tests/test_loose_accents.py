"""Files in which a Vietnamese letter and its accent are two characters ("Unicode tổ hợp"), which look like any other file."""
import io
import unicodedata
import zipfile
from types import SimpleNamespace

import pytest

from llmserver import worker_job
from llmserver.accents import composed
from llmserver.tool_files import FileStore
from office_tools._accents import composed_office
from office_tools._excel_analysis import transform
from office_tools._mcp_files import Store
from office_tools._mcp_reports import word_apply_template
from office_tools._mcp_word import word_find_replace
from office_tools.analyze_table import run

TONES = "\u0300\u0301\u0303\u0309\u0323"
ROWS = [["Mã", "Trạng thái", "Thành phố", "Số tiền"], ["A", "Đã thanh toán", "Huế", 5], ["B", "Chưa thanh toán", "Đà Nẵng", 7], ["C", "Đã thanh toán", "Huế", 9]]


def loose(text):
    """ế as ê and an accent, as Unikey writes it."""
    letters = (unicodedata.normalize("NFD", c) for c in text)
    return "".join(unicodedata.normalize("NFC", "".join(m for m in c if m not in TONES)) + "".join(m for m in c if m in TONES) for c in letters)


def workbook(change=loose):
    from openpyxl import Workbook
    book, out = Workbook(), io.BytesIO()
    for row in ROWS:
        book.active.append([change(c) if isinstance(c, str) else c for c in row])
    book.save(out)
    return out.getvalue()


@pytest.fixture
def store(tmp_path):
    return Store(FileStore(str(tmp_path)), "owner")


def test_one_way_to_write_a_letter():
    for write in (loose, lambda text: unicodedata.normalize("NFD", text)):
        text = "Số tiền ở Huế, đơn Đã thanh toán, ưỡn ngực"
        assert write(text) != text == composed(write(text)) == composed(text)
    assert composed("a\u0338b <\u0338 \u0301x") == "a\u0338b <\u0338 \u0301x"       # nothing else is touched


@pytest.mark.parametrize("name, data", [("a.xlsx", workbook()), ("a.csv", "\n".join(",".join(loose(str(c)) for c in row) for row in ROWS).encode())])
def test_the_table_tool_finds_columns_and_values(name, data):
    """The answer was "no column 'Trạng thái'; columns are: Mã, Trạng thái, …"."""
    chat = SimpleNamespace(files=[dict(name=name, data=data)])
    assert "**14**" in run(dict(operation="total", column="Số tiền", where="Trạng thái = 'Đã thanh toán'"), chat)
    assert "| Huế | 14 | 2 |" in run(dict(operation="group", by="Thành phố", column="Số tiền"), chat)


def test_office_steps(store):
    from docx import Document
    from openpyxl import load_workbook
    file_id = store.files.save("owner", loose("Đơn hàng.xlsx"), workbook(), kind="upload")["id"]
    assert store.get(file_id)["name"] == "Đơn hàng.xlsx" and store.find("đơn hàng", 0, 5)["total"] == 1
    saved = transform(store, file_id, "", "Paid.xlsx", dict(kind="filter", filters=[dict(column="Trạng thái", operator="eq", value="Đã thanh toán")]))
    assert [r[0] for r in load_workbook(io.BytesIO(store.read(saved["file_id"], {"xlsx"}))).active.values] == ["Mã", "A", "C"]
    letter, out = Document(), io.BytesIO()
    letter.add_paragraph(loose("Kính gửi {{Khách hàng}}, địa chỉ Huế"))
    letter.save(out)
    file_id = store.files.save("owner", "Letter.docx", out.getvalue(), kind="upload")["id"]
    filled = word_apply_template(store, file_id, {"Khách hàng": "Lê Hà"})
    moved = word_find_replace(store, filled["file_id"], "Huế", "Đà Nẵng")
    assert Document(io.BytesIO(store.read(moved["file_id"], {"docx"}))).paragraphs[0].text == "Kính gửi Lê Hà, địa chỉ Đà Nẵng"


def test_what_the_chat_gets(tmp_path):
    (tmp_path / "input").write_bytes(workbook())
    assert "Đã thanh toán\tHuế\t5" in worker_job.run(tmp_path, {"filename": "a.xlsx", "index": False})["value"]
    [[(_, _, text)], *_] = worker_job.run(tmp_path, {"filename": "a.xlsx", "index": True})["value"]      # a document of a collection
    assert "Đã thanh toán" in text and "Huế" in text


def test_other_files_stay_as_they_are():
    good = workbook(str)
    assert composed_office(good) is good and composed_office(b"PK no zip") == b"PK no zip"
    for part in ('<?xml version="1.0" encoding="us-ascii"?><t a="1 &#60; 2">Hu&#234;&#769; &#x1F600;</t>'.encode(), "<t>Huế</t>".replace("ế", "e\u0302\u0301").encode(), "<t>Hue\u0301</t>".encode("utf-16")):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as file:
            file.writestr("word/document.xml", part)
            file.writestr("word/media/image1.png", b"\xcc\x81")
        with zipfile.ZipFile(io.BytesIO(composed_office(out.getvalue()))) as file:
            assert file.read("word/media/image1.png") == b"\xcc\x81"
            from xml.etree import ElementTree
            text = ElementTree.fromstring(file.read("word/document.xml"))
            assert text.text in ("Huế 😀", "Huế", "Hue\u0301") and text.get("a") in ("1 < 2", None)
