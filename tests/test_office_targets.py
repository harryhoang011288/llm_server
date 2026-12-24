"""Check routing, exact arguments and literal answers together, without a model."""
import json

import pytest

from llmserver.office_chat import OfficeChat
from llmserver.office_mcp import operations


def plan(question, *names):
    files = [dict(name=name, id=f"source{i:03}") for i, name in enumerate(names)]
    return OfficeChat.from_inputs([dict(role="user", content=question)], operations(), files, False)


def binding(chat, operation):
    assert chat.stages == [(operation,)]
    spec, args = chat.spec(operation)
    assert not spec["function"]["parameters"]["properties"]
    return args


def answer(chat, **data):
    chat.results[chat.stages[0][0]] = data
    return "".join(chat.answer(None, [], None, {}, None, {}))


@pytest.mark.parametrize("question", [
    "Could you give me the full text of the fourth page?",
    "Please quote page #4 verbatim.",
    "Read the 4th page word for word.",
    "Bạn chép lại nguyên văn toàn bộ nội dung trang thứ tư nhé.",
    "Cho mình xin nguyên văn trang số 4.",
])
def test_literal_page(question):
    chat = plan(question, "Guide.pdf")
    assert not chat.only_asks()
    assert binding(chat, "pdf_read")["page_number"] == 4
    assert answer(chat, text="Order #17\n37.50") == "Order #17\n37.50"


@pytest.mark.parametrize("question", [
    "What do the presenter notes on the sixth slide say?",
    "Read the speaker notes on slide number 6.",
    "Cho tôi xin nguyên văn ghi chú của người thuyết trình ở trang chiếu thứ sáu.",
    "Chép lại ghi chú của slide thứ 6 nhé.",
])
def test_one_slide(question):
    chat = plan(question, "Workshop.pptx")
    assert not chat.only_asks()
    args = binding(chat, "ppt_read")
    assert (args["slide"], args["count"]) == (6, 1)


@pytest.mark.parametrize("question", [
    "Replace the presenter’s notes on the fifth slide with “Mention slide 8”.",
    "Hãy thay toàn bộ ghi chú của người thuyết trình ở slide thứ năm bằng “Mention slide 8”.",
])
def test_literal_note_ignores_embedded_target(question):
    args = binding(plan(question, "Workshop.pptx"), "ppt_speaker_notes")
    assert (args["slide"], args["notes"]) == (5, "Mention slide 8")


def test_distinct_title_and_note_targets_survive_chaining():
    chat = plan('Rename the title on the second slide to "Scope". Add speaker notes "Review" on slide 9.',
                "Workshop.pptx")
    assert chat.stages == [("ppt_edit_slide",), ("ppt_speaker_notes",)]
    assert chat.spec("ppt_edit_slide")[1]["slide"] == 2
    chat.results["ppt_edit_slide"] = dict(file_id="revised1", name="Revision.pptx")
    notes = chat.spec("ppt_speaker_notes")[1]
    assert (notes["file_id"], notes["slide"], notes["notes"]) == ("revised1", 9, "Review")


@pytest.mark.parametrize("question", [
    'Add speaker notes "Review" on the fifth slide. Rename the title on the second slide to "Scope".',
    'Thêm ghi chú “Review” vào slide thứ năm. Đổi tiêu đề slide thứ hai thành “Scope”.',
])
def test_notes_before_title_keep_their_own_value_and_slide(question):
    chat = plan(question, "Workshop.pptx")
    title = chat.spec("ppt_edit_slide")[1]
    notes = chat.spec("ppt_speaker_notes")[1]
    assert (title["slide"], title["title"]) == (2, "Scope")
    assert (notes["slide"], notes["notes"]) == (5, "Review")


@pytest.mark.parametrize("question", [
    "In Q3.xlsx, what are the exact values of the cells $F$6 : G7 on the Stock tab?",
    "Show me F6 through G7 on the Stock sheet in Q3.xlsx.",
    "Cho tôi xin giá trị chính xác của từng ô từ F6 đến G7 ở trang tính Stock trong Q3.xlsx.",
])
def test_exact_cells_are_returned_without_transcription(question):
    chat = plan(question, "Q3.xlsx")
    args = binding(chat, "excel_read")
    assert (args["sheet"], args["cell_range"]) == ("Stock", "F6:G7")
    rows = [[12, "007"], [None, "Xà lách"]]
    assert json.loads(answer(chat, rows=rows)) == rows


@pytest.mark.parametrize("question, name, operation", [
    ("Read page 2 and page 8.", "Guide.pdf", "pdf_read"),
    ("Show cells A3 and D7.", "Log.xlsx", "excel_read"),
    ("Put 10 in cell A3 and 20 in D7.", "Log.xlsx", "excel_write"),
    ("Put 34 in cell D7 on the Stock sheet and 36 in D7 on the Sales sheet.", "Log.xlsx", "excel_write"),
    ("Put 34 in cell D7 and 36 in C7!", "Log.xlsx", "excel_write"),
    ("Put 10 in cell A3 through D7.", "Log.xlsx", "excel_write"),
    ("Set the speaker notes on slide 2 and slide 6 to 'Soon'.", "Workshop.pptx", "ppt_speaker_notes"),
])
def test_disjoint_targets_never_silently_select_one(question, name, operation):
    chat = plan(question, name)
    with pytest.raises(ValueError, match="specify one"):
        chat.spec(operation)


def test_revision_question_is_a_comparison_in_original_order():
    question = "Các đoạn văn trong bản sửa đổi New.docx có gì thay đổi so với bản gốc Old.docx?"
    args = binding(plan(question, "New.docx", "Old.docx"), "word_compare")
    assert (args["file_id"], args["other_file_id"]) == ("source001", "source000")


@pytest.mark.parametrize("question", [
    'A colleague plans to replace the phrase “West Pier” next month. Where exactly does it appear in Port.docx and Bay.pdf?',
    'Tuần sau Mai định thay cụm từ “West Pier”. Trong Port.docx và Bay.pdf, cụm này xuất hiện ở những chỗ nào?',
])
def test_location_lookup_only_inherits_the_term(question):
    chat = plan(question, "Port.docx", "Bay.pdf", "Other.pdf")
    assert not chat.only_asks()
    args = binding(chat, "office_search_content")
    assert args == {"query": "West Pier", "file_ids": ["source000", "source001"]}
