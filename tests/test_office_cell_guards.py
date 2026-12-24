"""Keep worksheet qualifiers and reply formatting separate from cell assignments."""

import pytest

from llmserver import office_cells


@pytest.mark.parametrize("question", [
    "On the Cold Storage tab, replace the entry in C8 with -12.",
    "Ở thẻ Cold Storage, thay giá trị trong ô C8 bằng -12.",
    "Put -12 in C8 on the Cold Storage worksheet in Parts.xlsx.",
    "Đặt ô C8 trên trang tính Cold Storage của Parts.xlsx thành -12.",
    "Set C8 on the 'Cold Storage' tab to -12.",
    "Set C8 on sheet 'Cold Storage' to -12.",
    "Set 'Cold Storage'!C8 to -12.",
])
def test_whole_worksheet_name(question):
    sheet, cleaned = office_cells.sheet_reference(question, "Parts.xlsx", True)
    assert sheet == "Cold Storage"
    assert "Cold" not in cleaned and "Storage" not in cleaned
    assert office_cells.ranges(cleaned) == ["C8"]
    assert "-12" in cleaned


@pytest.mark.parametrize("question", [
    "Put 7 in C8 on the Cold Storage tab.",
    "Set C8 on the Cold Storage tab to 7.",
    "Nhập 7 vào ô C8 ở thẻ Cold Storage.",
])
def test_name_cannot_consume_destination(question):
    args = office_cells.bindings(question, "Parts.xlsx", True, None, {})
    assert args == {"sheet": "Cold Storage", "start_cell": "C8", "rows": [[7]]}


def test_worksheet_name_is_not_a_source_workbook():
    question = 'Put 7 in C8 on the "Cold.xlsx" tab in Parts.xlsx.'
    source = office_cells.source_text(question)
    assert "Cold.xlsx" not in source and "Parts.xlsx" in source


@pytest.mark.parametrize("question", [
    "Set North Park!C8 to Paid.",
    "Set East+North!C8 to Paid.",
    "Put 7 in C8 on sheet East.North.",
    "Put 7 in C8 on the East or West tab.",
    "Nhập 7 vào ô C8 ở thẻ Đỏ hoặc Xanh.",
    "Put 7 in C8 on sheet East and on sheet West.",
    "Put 7 in C8 on the East tab in Missing.xlsx.",
    "Put 7 in C8 on Sheet2 and on Sheet3.",
])
def test_ambiguous_qualifiers_cannot_default_to_another_sheet(question):
    with pytest.raises(ValueError, match="specify one"):
        office_cells.bindings(question, "Parts.xlsx", True, None, {})


@pytest.mark.parametrize("question", [
    "Read C8. Write the answer in parentheses.",
    "Show C8:D9. Put each value in brackets.",
    "Read C8:D9 and write each result next to its address.",
    "Đọc C8. Đặt câu trả lời trong ngoặc đơn.",
    "Cho tôi biết giá trị C8:D9. Ghi địa chỉ ô bên cạnh mỗi kết quả.",
])
def test_formatting_in_the_reply_is_a_lookup(question):
    assert office_cells.lookup(question)


@pytest.mark.parametrize("question", [
    "Read C8 and put the value in D8.",
    "Read C8. Write the answer in North!D8 in parentheses.",
    "Đọc C8 rồi đặt ô D8 bằng 5.",
    "Đọc C8 và ghi kết quả trong ngoặc đơn vào ô D8.",
])
def test_destination_makes_a_mixed_instruction_unsafe(question):
    assert not office_cells.lookup(question)
    with pytest.raises(ValueError, match="specify one"):
        office_cells.bindings(question, "Parts.xlsx", True, None, {})
