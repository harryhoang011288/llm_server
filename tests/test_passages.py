"""What the knowledge base searches: every passage says which file, heading and column it belongs to."""
import io
import time

import docx
import openpyxl
import pytest

from llmserver.passages import SIZE, _tables, label, pack, passages, split


def saved(thing):
    out = io.BytesIO()
    thing.save(out)
    return out.getvalue()


def word(*parts, styled=True):
    d = docx.Document()
    for part in parts:
        if isinstance(part, list):
            t = d.add_table(rows=0, cols=len(part[0]))
            for row in part:
                for cell, text in zip(t.add_row().cells, row):
                    cell.text = text
        elif part.startswith("#"):
            level, _, text = part.partition(" ")
            if styled:
                d.add_heading(text, len(level))
            else:
                d.add_paragraph().add_run(text).bold = True
        else:
            d.add_paragraph(part)
    return d


def workbook(*rows, title="Bảng giá"):
    wb = openpyxl.Workbook()
    wb.active.title = title
    for row in rows:
        wb.active.append(row)
    return saved(wb)


LONG = "Đơn phải gửi trước ít nhất năm ngày và được quản lý trực tiếp đồng ý bằng văn bản. " * 6


@pytest.mark.parametrize("styled", [True, False])
def test_word_sections_and_tables_stay_together(styled):
    d = word("# Điều 1. Giá", "Bên B giao hàng theo bảng dưới đây.", [["Mã", "Giá"], ["TB-1", "3.750.000"], ["TB-2", "5.000.000"]],
             "# Điều 2. Nghỉ phép", LONG, "# Điều 3. Bảo hành", "Thời hạn là 24 tháng.", styled=styled)
    d.sections[0].header.paragraphs[0].text = "Hợp đồng số 128/2026"
    out = passages("Hợp đồng.docx", saved(d))
    assert (None, "", "Hợp đồng số 128/2026") in out
    assert (None, "Điều 1. Giá", "Mã | Giá\nTB-1 | 3.750.000\nTB-2 | 5.000.000") in out
    assert [h for _, h, t in out if "trước ít nhất năm ngày" in t] == ["Điều 2. Nghỉ phép"]
    assert [h for _, h, t in out if "24 tháng" in t] == ["Điều 3. Bảo hành"]


def test_long_section_keeps_its_heading_in_every_passage():
    d = word("# Quy chế", "## Nhân viên thử việc", LONG * 4, "## Quản lý", LONG)
    out = passages("Quy chế.docx", saved(d))
    assert len(out) >= 4 and all(len(t) <= SIZE for *_, t in out)
    assert {h for _, h, _ in out} == {"Nhân viên thử việc", "Quản lý"}   # the file's own name isn't repeated


def test_merged_cells_and_layout_tables():
    d = word([["Quý 1", "", "Quý 2"], ["Kế hoạch", "Thực tế", "Kế hoạch"], ["10", "12", "14"]],
             [["ĐẠI DIỆN BÊN A", "ĐẠI DIỆN BÊN B"]])
    d.tables[0].cell(0, 0).merge(d.tables[0].cell(0, 1))
    out = [t for *_, t in passages("a.docx", saved(d))]
    assert out == ["Quý 1 Kế hoạch | Quý 1 Thực tế | Quý 2 Kế hoạch\n10 | 12 | 14", "ĐẠI DIỆN BÊN A | ĐẠI DIỆN BÊN B"]


def test_every_part_of_a_sheet_has_the_column_names():
    rows = [[f"SP{1000 + i}", f"Ống nhựa phi {i}", 45000 + i, 41000 + i] for i in range(200)]
    out = passages("Giá.xlsx", workbook(["BẢNG GIÁ THÁNG 12"], [], ["Mã hàng", "Tên hàng", "Giá bán lẻ", "Giá đại lý"], *rows))
    assert len(out) > 5 and {h for _, h, _ in out} == {"Bảng giá > BẢNG GIÁ THÁNG 12"}
    assert all(t.startswith("Mã hàng | Tên hàng | Giá bán lẻ | Giá đại lý\nSP") and len(t) <= SIZE for *_, t in out)
    found = [line for *_, t in out for line in t.split("\n")[1:]]
    assert found == [f"SP{1000 + i} | Ống nhựa phi {i} | {45000 + i} | {41000 + i}" for i in range(200)]   # none cut or lost


def test_titles_inside_a_sheet_and_a_second_table():
    out = passages("Kho.xlsx", workbook(["Mã", "Tồn"], ["Miền Bắc"], ["A1", 5], ["Miền Nam"], ["A2", 7], [],
                                        ["Tên", "Điện thoại", "Phòng"], ["Lan", 901, "Kho"], title="Kho"))
    assert out == [(None, "Miền Bắc", "Mã | Tồn\nA1 | 5"), (None, "Miền Nam", "Mã | Tồn\nA2 | 7"),
                   (None, "", "Tên | Điện thoại | Phòng\nLan | 901 | Kho")]


def test_a_table_wider_than_a_passage():
    head = [f"Cột số {i} có tên rất dài" for i in range(60)]
    out = [t for *_, t in passages("Rộng.xlsx", workbook(head, [f"giá trị {i}" for i in range(60)], ["khóa 2"] + [None] * 58 + ["cuối"]))]
    assert all(len(t) <= SIZE for t in out)
    assert all(t.startswith("Cột số 0 có tên rất dài: giá trị 0") for t in out[:-1]) and "Cột số 41 có tên rất dài: giá trị 41" in "\n".join(out)
    assert out[-1] == "Cột số 0 có tên rất dài: khóa 2\nCột số 59 có tên rất dài: cuối"


def test_table_without_names_or_rows():
    assert _tables([["1", "2"], ["3", "4"]]) == [([], None, [["1", "2"], ["3", "4"]])]
    assert _tables([["Tên", "Giá"]]) == [([], None, [["Tên", "Giá"]])]
    assert passages("a.csv", "Tên;Giá\nBơm;1.250.000\n".encode()) == [(None, "", "Tên | Giá\nBơm | 1.250.000")]
    assert passages("a.csv", b"just one line") == [(None, "", "just one line")]


@pytest.mark.parametrize("line, level", [
    ("Điều 5. Nghỉ phép hằng năm", 5), ("Chương II: Quy định chung", 3), ("Phụ lục A", 2), ("Article 12 Payment", 5), ("2.1 Payment terms", 7),
    ("BẢNG GIÁ THÁNG 12", 1), ("Điều 5 của Luật này quy định", None), ("Section 3 describes the rest.", None), ("12.500 đồng", None),
    ("Cộng hòa xã hội chủ nghĩa Việt Nam".upper(), None), ("Độc lập - Tự do - Hạnh phúc", None), ("ABC-123", None), ("Xin chào", None),
    ("Điều 7. Người lao động được nghỉ. Đơn gửi trước năm ngày.", None),
])
def test_headings_by_their_words(line, level):
    assert (label(line) or [None])[0] == level


def test_steps_of_a_list_are_no_headings():
    text = "1. Open the door\n2. Press the start button\n3. Wait for the lamp\n"
    assert passages("Steps.txt", text.encode()) == [(None, "", text.strip())]


def test_pdf_headings_reach_the_next_page():
    from unittest.mock import patch
    pages = ["CÔNG TY ABC\nChương I\nQUY ĐỊNH CHUNG\nĐiều 1. Phạm vi\n" + "Quy chế này áp dụng cho mọi nhân viên. " * 12 + "\nTrang 1",
             "CÔNG TY ABC\n" + "Nhân viên thời vụ cũng làm theo quy chế này. " * 12 + "\nTrang 2",
             "CÔNG TY ABC\nĐiều 2. Giờ làm việc\n" + "Giờ làm việc bắt đầu lúc tám giờ sáng. " * 12 + "\nTrang 3"]
    with patch("llmserver.passages.pdf_pages", return_value=pages):
        out = passages("Quy chế 2026.pdf", b"")
    where = {page: h for page, h, t in out if len(t) > 100}
    assert where == {1: "Chương I. QUY ĐỊNH CHUNG > Điều 1. Phạm vi", 2: "Chương I. QUY ĐỊNH CHUNG > Điều 1. Phạm vi",
                     3: "Chương I. QUY ĐỊNH CHUNG > Điều 2. Giờ làm việc"}
    text = "\n".join(t for *_, t in out)
    assert out[0] == (1, "", "CÔNG TY ABC\nTrang 1") and "Trang 2" not in text and "Trang 3" not in text


def test_pdf_headings_and_tables_as_printed(tmp_path):
    """Headings by their size and weight, and a table that goes on on the next page."""
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table
    look, out = getSampleStyleSheet(), io.BytesIO()
    table = Table([["Code", "Price"], *([f"SP{i}", f"{i}50"] for i in range(80))], repeatRows=0, style=[("GRID", (0, 0), (-1, -1), 1, colors.black)])
    SimpleDocTemplate(out).build([Paragraph("Price list", look["Title"]), Paragraph("Pumps", look["Heading2"]), Paragraph("Valid in 2027. " * 20, look["Normal"]),
                                  table, Paragraph("Delivery", look["Heading2"]), Paragraph("We deliver within ten days. " * 20, look["Normal"])])
    found = passages("Prices.pdf", out.getvalue())
    assert {h for *_, h, t in found if "Valid in" in t} == {"Price list > Pumps"} and {h for *_, h, t in found if "ten days" in t} == {"Price list > Delivery"}
    rows = [(p, h, t) for p, h, t in found if "SP" in t]
    assert {p for p, *_ in rows} == {1, 2, 3} and all(t.startswith("Code | Price\nSP") and h == "Price list > Pumps" for _, h, t in rows)
    assert [line for *_, t in rows for line in t.split("\n")[1:]] == [f"SP{i} | {i}50" for i in range(80)]


def test_markdown_html_and_slides():
    md = "# Guide\n\n## Prices\n\n| Item | Price |\n|---|---:|\n| Pump | 40 |\n\n```\n# not a heading\n```\n" + "Text about delivery. " * 30
    out = passages("Guide.md", md.encode())
    assert (None, "Prices", "Item | Price\nPump | 40") in out and "# not a heading" in out[1][2]
    page = ("<html><head><title>Shop</title><style>a{}</style></head><body><nav>Home</nav><h2>Bảo hành</h2><p>Hai năm cho mọi bộ phận.</p>"
            "<table><tr><th>Mã</th><th>Giá</th></tr><tr><td>A1</td><td>50</td></tr></table><script>var x = 1;</script></body></html>")
    out = passages("Trang.html", page.encode())
    assert out == [(None, "Shop > Bảo hành", "Hai năm cho mọi bộ phận."), (None, "Shop > Bảo hành", "Mã | Giá\nA1 | 50")]
    from pptx import Presentation
    deck = Presentation()
    for title, body in (("Kế hoạch", "Ra mắt vào tháng ba."), ("Chi phí", "Khoảng 40 triệu đồng.")):
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text, slide.placeholders[1].text = title, body
    out = passages("Kế hoạch 2026.pptx", saved(deck))
    assert [(p, h) for p, h, _ in out] == [(1, "Kế hoạch"), (2, "Chi phí")] and "40 triệu" in out[1][2]


def test_deep_or_broken_html_is_still_read():
    assert "cuối cùng" in passages("a.html", ("<div>" * 5000 + "cuối cùng").encode())[0][2]
    assert passages("a.html", b"<p>One<p>Two <b>three")[0][2].split() == ["One", "Two", "three"]


def test_passages_keep_every_word():
    assert passages("a.txt", b"Door PIN: 4821") == [(None, "", "Door PIN: 4821")] and passages("a.txt", b"4821") == [(None, "", "4821")]
    assert passages("a.txt", b" \n ") == [] and passages("a.txt", b"ANNEX B LIST\n\n17") == [(None, "ANNEX B LIST", "17")]
    for n in range(150, 700, 7):
        words = [f"w{i}" for i in range(n)]
        out = pack(" ".join(words))
        assert " ".join(out).split() == words and max(map(len, out)) <= SIZE
    text = "\n\n".join(f"Sentence number {i} is here." for i in range(80))
    out = split("a.pdf", [("page", 1), ("text", text), ("page", 2), ("text", "Short tail paragraph.")], size=300, overlap=50)
    assert {p for p, *_ in out} == {1, 2} and all(len(t) <= 300 for *_, t in out) and out[-1] == (2, "", "Short tail paragraph.")
    assert out[0][2][-20:].split()[-1] in out[1][2]       # overlap between neighbours
    assert pack("One two three. " * 100)[0].endswith("three.")   # cut after a sentence


def test_index_keeps_headings_apart_and_renews_old_documents(tmp_path):
    from llmserver.knowledge import KnowledgeBase

    def settled(kb):
        end = time.time() + 30
        while time.time() < end and any(d["status"] != "ready" for d in kb.docs()):
            time.sleep(.05)
        return kb
    kb = KnowledgeBase(tmp_path, None)
    kb.create_collection("Work")
    same = "Thời hạn áp dụng là 24 tháng."
    kb.add_file("Work", "Hợp đồng 7.docx", saved(word("# Bảo hành", same, LONG, "# Bảo mật", same, LONG)))
    kb.add_file("Work", "Bản sao.docx", saved(word("# Bảo hành", same, LONG, "# Bảo mật", same, LONG)))
    settled(kb)
    found = kb.search("thời hạn bảo mật của hợp đồng 7")
    assert (found[0]["name"], found[0]["heading"]) == ("Hợp đồng 7.docx", "Bảo mật")
    assert len({(f["heading"], f["text"]) for f in found}) == len(found)   # copies of a file count once
    # As an older version left it: no headings, and words indexed without them.
    with kb.lock:
        kb.db.execute("DELETE FROM chunks")
        kb.db.execute("INSERT INTO chunks (doc_id, collection, text) SELECT id, collection, 'old text' FROM docs")
        kb.db.execute("UPDATE docs SET layout = NULL")
        kb.db.commit()
    assert kb.search("old text")[0]["heading"] == ""
    kb.db.close()
    kb = KnowledgeBase(tmp_path, None)
    end = time.time() + 30
    while time.time() < end and kb.search("old text"):
        time.sleep(.05)
    settled(kb)
    assert kb.search("bảo mật")[0]["heading"] == "Bảo mật" and not kb.search("old text")
    kb.db.close()


class Vectors:
    """An embedding engine that knows a few words, in as many numbers as asked for."""
    status = "ok"

    def __init__(self, name, size):
        self.name, self.size, self.seen = name, size, []

    def embed(self, texts):
        self.seen += texts
        words = ("nghỉ phép", "holiday", "bảo hành", "warranty")
        return [[1.0 if words[i % 4] in t.casefold() else 0.01 for i in range(self.size)] for t in texts]


def test_vietnamese_typed_without_accents(tmp_path):
    from llmserver.knowledge import KnowledgeBase
    kb = KnowledgeBase(tmp_path, None)
    kb.create_collection("Work")
    kb.add_file("Work", "Hợp đồng.txt", ("Điều kiện đổi trả: đơn hàng được đổi trong bảy ngày.\n\n" + LONG * 3).encode())
    kb.add_file("Work", "Khác.txt", ("Đường đi đến kho hàng ở Đà Nẵng.\n\n" + LONG * 3).encode())
    until_ready(kb)
    for query in ("dieu kien doi tra don hang", "Điều kiện đổi trả đơn hàng", "ĐIỀU KIỆN ĐỔI TRẢ"):
        assert "bảy ngày" in kb.search(query)[0]["text"], query
    assert kb.search("duong di Da Nang")[0]["name"] == "Khác.txt" and kb.search("đổi")[0]["name"] == "Hợp đồng.txt"
    # An index from an older version has the words with đ. It is built again at start.
    with kb.lock:
        kb.db.executescript("""INSERT INTO chunks_fts(chunks_fts) VALUES ('delete-all');
            INSERT INTO chunks_fts(rowid, text) SELECT id, text FROM chunks; PRAGMA user_version = 0;""")
    assert not kb.search("dieu")
    kb.db.close()
    kb = KnowledgeBase(tmp_path, None)
    assert kb.search("dieu")[0]["name"] == "Hợp đồng.txt" and kb.db.execute("PRAGMA user_version").fetchone()[0]
    kb.delete_collection("Work")   # what is deleted leaves nothing in the words index
    assert not kb.db.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH 'dieu OR hang'").fetchone()[0]
    kb.db.close()


def until_ready(kb):
    end = time.time() + 30
    while time.time() < end and any(d["status"] != "ready" for d in kb.docs()):
        time.sleep(.05)


def test_changing_the_embedding_model_keeps_search_working(tmp_path, capsys):
    from llmserver.knowledge import KnowledgeBase
    kb = KnowledgeBase(tmp_path, Vectors("nomic-embed-text-v1.5.Q8_0.gguf", 8))
    kb.create_collection("Work")
    a = kb.add_file("Work", "Phép.txt", "Nghỉ phép hằng năm là mười hai ngày.".encode())
    kb.add_file("Work", "Hạn.txt", "Bảo hành kéo dài hai năm cho mọi bộ phận.".encode())
    until_ready(kb)
    assert all(t.startswith("search_document: ") for t in kb.embedder.seen)
    kb.embedder = Vectors("bekko-embedding-v1-a25m-Q8_0.gguf", 4)   # vectors of another size
    kb._invalidate("Work")
    kb.reindex(a)
    until_ready(kb)
    assert kb.search("nghỉ phép")[0]["name"] == "Phép.txt" and kb.embedder.seen[-1] == "nghỉ phép"
    assert kb.search("bảo hành")[0]["name"] == "Hạn.txt"   # not indexed again yet: found by its words
    assert "failed" not in capsys.readouterr().out
    kb.db.close()


def test_what_embedding_models_expect():
    from llmserver.embeddings import prefixes
    assert prefixes("/models/nomic-embed-text-v2-moe.Q8_0.gguf") == ("search_query: ", "search_document: ")
    assert prefixes("multilingual-e5-small-q8_0.gguf") == ("query: ", "passage: ")
    assert prefixes("bekko-embedding-v1-a25m-Q8_0.gguf") == prefixes("bge-m3-Q8_0.gguf") == prefixes("") == ("", "")


def test_words_and_meaning_are_weighed():
    from llmserver.knowledge import _word_weight
    text = ["Điều kiện đổi trả đơn hàng"]
    assert _word_weight(["dieu", "kien", "doi", "tra"], text) == 3   # typed without accents
    assert _word_weight(["điều", "kiện", "đổi", "trả"], text) == 1.5
    assert _word_weight(["return", "conditions"], text) == .3        # another language


def test_text_is_clipped_around_words_without_accents():
    from llmserver.grounding import excerpt, unaccented
    text = "Mở đầu. " * 100 + "Thời hạn bảo hành là 24 tháng. " + "Kết thúc. " * 100
    assert "24 tháng" in excerpt(text, 300, ["hanh"]) and "24 tháng" in excerpt(text, 300, ["hành"])
    assert unaccented("Điều khoản ưỡn ệ ABC-1") == "Dieu khoan uon e ABC-1"
