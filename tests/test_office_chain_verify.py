"""A downstream step must preserve its inputs and publish trustworthy metadata."""
from io import BytesIO

import pytest
from docx import Document
from openpyxl import load_workbook
from pptx import Presentation

from llmserver.office_mcp import OfficeError, operations
from llmserver.office_verify import Pending, run


class Files(dict):
    def get(self, fid):
        return {"name": fid}

    def read(self, fid, extensions):
        assert fid.rsplit(".", 1)[-1] in extensions
        return self[fid]


def serialize(doc):
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def checked(files, name, **params):
    pending = Pending(files)
    result = operations()[name].func(params, pending)
    return result, pending.output[-1]


def reject(files, name, params, result, ext, raw):
    def faulty(store, **args):
        store.save("copy", ext, raw)
        return result

    faulty.__name__ = name
    pending = Pending(files)
    with pytest.raises(OfficeError) as exc:
        run(faulty, pending, operations()[name].validate(params).model_dump(), True)
    assert exc.value.code == "VERIFICATION_FAILED"
    assert pending.output is None


@pytest.mark.parametrize("field", ["rows", "columns", "sheet", "preview_truncated", "groups"])
def test_ranking_preview_agrees_with_source_and_saved_file(field):
    files = Files({"sales.csv": ("Office,Amount\n" + "".join(f"Office {n},{n}\n" for n in range(13))).encode()})
    params = dict(file_id="sales.csv", group_by="Office", column="Amount", limit=11)
    result, raw = checked(files, "data_aggregate", **params)
    assert result["groups"] == 13 and result["saved_rows"] == 11 and len(result["rows"]) == 10
    if field == "rows":
        result["rows"][0][1] = 999
    elif field == "columns":
        # The preview and workbook can agree with each other and still be wrong.
        book = load_workbook(BytesIO(raw))
        book.active["B1"] = result["columns"][1] = "Mean of Amount"
        raw = serialize(book)
    else:
        result[field] = dict(sheet="Missing", preview_truncated=False, groups=11)[field]
    reject(files, "data_aggregate", params, result, "xlsx", raw)


def test_filtered_headers_used_by_chart():
    files = Files({"sales.csv": b"Office,Amount\nWest,10\nEast,20\n"})
    params = dict(file_id="sales.csv", column="Amount", operation="gt", value=5)
    result, raw = checked(files, "data_filter", **params)
    result["columns"].reverse()
    reject(files, "data_filter", params, result, "xlsx", raw)


@pytest.mark.parametrize("fault", ["wrong_target", "old_comment", "lost_comment", "lost_edit"])
def test_review_keeps_edited_body_and_anchors_new_comment(fault):
    doc = Document()
    doc.add_paragraph("Lịch họp")
    doc.add_paragraph("Thứ hai")
    doc.add_comment(doc.paragraphs[0].runs, "Kiểm tra")
    files = Files({"draft.docx": serialize(doc)})
    _, files["edited.docx"] = checked(files, "word_edit", file_id="draft.docx", paragraph=2, text="Thứ tư")
    params = dict(file_id="edited.docx", paragraph=1, comment="Kiểm tra")
    _, raw = checked(files, "word_add_comments", **params)
    if fault == "wrong_target":
        _, raw = checked(files, "word_add_comments", **dict(params, paragraph=2))
    elif fault == "old_comment":
        raw = files["edited.docx"]
    elif fault == "lost_comment":
        reviewed = Document(BytesIO(raw))
        next(iter(reviewed.comments)).paragraphs[0].text = ""
        raw = serialize(reviewed)
    else:
        _, raw = checked(files, "word_add_comments", **dict(params, file_id="draft.docx"))
    reject(files, "word_add_comments", params, {}, "docx", raw)


@pytest.mark.parametrize("fault", ["title", "notes", "slide"])
def test_speaker_notes_keep_edited_slides(fault):
    deck = Presentation()
    deck.slides.add_slide(deck.slide_layouts[5]).shapes.title.text = "Budget"
    slide = deck.slides.add_slide(deck.slide_layouts[5])
    slide.notes_slide.notes_text_frame.text = "Keep these notes."
    files = Files({"deck.pptx": serialize(deck)})
    _, files["edited.pptx"] = checked(files, "ppt_edit_slide", file_id="deck.pptx", slide=1, title="Kế hoạch")
    params = dict(file_id="edited.pptx", slide=1, notes="Báo cáo")
    _, raw = checked(files, "ppt_speaker_notes", **params)
    deck = Presentation(BytesIO(raw))
    if fault == "title":
        deck.slides[0].shapes.title.text = "Budget"
    elif fault == "notes":
        deck.slides[1].notes_slide.notes_text_frame.text = ""
    else:
        deck.slides.add_slide(deck.slide_layouts[5])
    reject(files, "ppt_speaker_notes", params, {}, "pptx", serialize(deck))


def test_insert_chart_keeps_slide_title():
    deck = Presentation()
    deck.slides.add_slide(deck.slide_layouts[5]).shapes.title.text = "Sales"
    files = Files({"deck.pptx": serialize(deck), "sales.csv": b"Office,Amount\nWest,10\nEast,20\n"})
    _, files["chart.png"] = checked(files, "chart_create", file_id="sales.csv", title="Sales")
    params = dict(file_id="deck.pptx", slide=1, chart_file_id="chart.png")
    _, raw = checked(files, "ppt_insert_chart", **params)
    deck = Presentation(BytesIO(raw))
    deck.slides[0].shapes.title.text = "Expenses"
    reject(files, "ppt_insert_chart", params, {}, "pptx", serialize(deck))
