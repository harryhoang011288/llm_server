"""Check that self-contained projections preserve supplied identifiers and requested data types."""
import json

import pytest

from llmserver.plan_fields import render_fields


@pytest.mark.parametrize("prompt, expected", [
    ("Vehicle a_7B has 19 wheels. Give only JSON with fields wheels (integer) and vehicle (string).",
     {"wheels": 19, "vehicle": "a_7B"}),
    ("Phòng 003B có 0 giường. Chỉ ghi JSON với khóa room (chuỗi), beds (số nguyên).",
     {"room": "003B", "beds": 0}),
    ("Row: Key=009; seats=-2; done=false; note=null; price=+0.700. Output only JSON with keys "
     "price (string), note (null), done (boolean), seats (integer), Key (string).",
     {"price": "+0.700", "note": None, "done": False, "seats": -2, "Key": "009"}),
    ("Dòng: tên=Đà Nẵng; id=002; bậc=mới. Chỉ trả về hai trường id và tên dạng chuỗi trong một đối tượng JSON.",
     {"id": "002", "tên": "Đà Nẵng"}),
    ("Record: mode=Cool; sku=0021; hue=Blue. Output only hue, mode and sku as JSON strings in one object.",
     {"hue": "Blue", "mode": "Cool", "sku": "0021"}),
    ('The label is "false". Return only JSON with key mark (string) containing the literal label.',
     {"mark": "false"}),
    ('Nhãn ghi "001". Chỉ ghi JSON với khóa ghi_chú (chuỗi) chứa nguyên nhãn.', {"ghi_chú": "001"}),
    ('The printed label is "". Give JSON with key label (string) holding the label.', {"label": ""}),
    ("Item Ui-3 belongs to Saint Paul. Give JSON only with one object under place containing city and id.",
     {"place": {"city": "Saint Paul", "id": "Ui-3"}}),
    ("Mã xe là uY-90. Chỉ trả về JSON với một trường vehicle-key chứa mã xe này.", {"vehicle-key": "uY-90"}),
    ("Product identifier 000-19. Return a JSON object with field productID set to that identifier.",
     {"productID": "000-19"}),
    ("Destination is São Paulo. Give JSON with the exact key nhận_hàng and this name.",
     {"nhận_hàng": "São Paulo"}),
    ("Row: 007|true|-7. Output only a JSON array with first field as a string, second as a boolean, "
     "and third as an integer.", ["007", True, -7]),
    ("Dòng 000|0007. Chỉ trả về mảng JSON gồm trường đầu dạng chuỗi và trường sau dạng số nguyên.", ["000", 7]),
    ('Text is: Path "C:\\tmp" ends here. Omit the final period. Return JSON with key message.',
     {"message": 'Path "C:\\tmp" ends here'}),
])
def test_json_projection(prompt, expected):
    text = render_fields(prompt, True)
    actual = json.loads(text)
    assert actual == expected
    # Distinguish false from 0 and verify order, even where Python equality would not.
    assert json.dumps(actual) == json.dumps(expected)
    assert render_fields(prompt, False) is None
    assert render_fields(prompt + " Then add the source URL.", True) is None


@pytest.mark.parametrize("prompt, expected", [
    ("price=+3.00400, tax=1.0. Copy only price. Preserve trailing zeros.", "+3.00400"),
    ("reading: -0.00700. Return only reading. Preserve trailing zeros.", "-0.00700"),
    ("gốc=9, hiện=-0.000. Chỉ ghi giá trị của hiện, giữ nguyên số 0 cuối.", "-0.000"),
    ("Write 14 as exactly 8 digits, pad on the left with zeros.", "00000014"),
    ("Viết 05 dưới dạng đúng ba chữ số, thêm số 0 bên trái.", "005"),
    ("Format 0 as exactly two digits, padding on the left with zeros. No other text.", "00"),
    ("Write CaF, 00, CaF and aQ-7 on separate lines in that order.", "CaF\n00\nCaF\naQ-7"),
    ("Chỉ ghi G-09 và Mì theo thứ tự đó, mỗi mục một dòng.", "G-09\nMì"),
    ("Deduplicate f, f, F, 007, 7, f. Keep first occurrences only. Give comma-separated values.", "f,F,007,7"),
    ("Lọc trùng 0, Mã, 0, Mã, mã. Chỉ ghi lần xuất hiện đầu tiên theo thứ tự, cách nhau bằng dấu phẩy.",
     "0,Mã,mã"),
    ("Write one TSV row without a header in the order level, team, tag. Tag t01, team Hạ Long, Level 09.",
     "09\tHạ Long\tt01"),
    ("Chỉ trả về một dòng CSV không tiêu đề theo thứ tự nhãn, màu. Màu đỏ, nhãn t3.", "t3,đỏ"),
    ('Output only one CSV row. First field is A "B", C including the comma. Second is abc. '
     'Third field is 009. Use minimal quoting.', '"A ""B"", C",abc,009'),
    ("Record m15 was sent to Cape Town today. Extract only the destination.", "Cape Town"),
    ("Bản ghi M01 được gửi đến Trà Vinh hôm nay. Chỉ ghi địa điểm nhận.", "Trà Vinh"),
])
def test_exact_serialization(prompt, expected):
    assert render_fields(prompt, False) == expected
    assert render_fields(prompt + " Explain why.", True) is None


@pytest.mark.parametrize("prompt", [
    "Row: a=1; a=2. Give JSON with key a (integer).",
    "Row: a=1; A=2. Give JSON with key a (integer).",
    "Row: a=1; b=2. Export only a and a as JSON strings in a single object.",
    "Row: a=1; b=2. Export only a and c as JSON strings in a single object.",
    "Row: a=2; b=1.5. Give JSON with keys a (integer), b (integer).",
    "Row: a=0; b=2. Give JSON with key a (boolean).",
    "Row: a=true; b=2. Give JSON with key a (integer).",
    "Row: a=none; b=2. Give JSON with key a (null).",
    "Row: a=1; b=. Give JSON with key a (integer).",
    "Row: amount=outside. Give JSON with key amount (integer).",
    "Row: a=1; b=2. Give JSON with key a (integer) unless the price changes.",
    "Data row 007|9|extra. Return a JSON array with first as a string and second as an integer.",
    "Data row 007|9. Give a JSON array with first as an integer and first as a string.",
    "Mã kho là WH-1. Chỉ trả về JSON với một trường store chứa mã xe này.",
    "Vehicle ZX has 4 tires. Return JSON with keys vehicle (string), seats (integer).",
    "Xe X có 7 chỗ. Chỉ trả về JSON với khóa car (chuỗi), vehicle (chuỗi).",
    "Location is Rome or Paris. Return JSON with the exact key city and this name.",
    "Location is London tomorrow. Give JSON with key city and this name.",
    "Item A belongs to San Juan. Return JSON with one object under group containing code and country.",
    "The label is unknown. Output JSON only with key mark (string) containing the literal label.",
    "Description is: 12.5 or 13. Omit the period. Give JSON with key count.",
    "Write 1234 as exactly three digits, padding on the left with zeros.",
    "Write 1 as exactly 99 digits, padding on the left with zeros.",
    "Write -12 as exactly five digits, padding on the left with zeros.",
    "Tax=1.200, Tax=1.21. Give only Tax. Preserve trailing zeros.",
    "Write one TSV row without a header in the order state, city. City Berlin, City Rome.",
    "Write one TSV row without a header in the order id, id. Id 007, code x.",
    "Write one TSV row without a header in the order code, city. Code X, city Paris or Berlin.",
    "Output only one CSV row. First is test. Third is 1. Use minimal double quoting.",
    "Output only one CSV row. First is Town including the comma. Second is x. Use minimal quoting.",
    "Output only one CSV row. First is this week's exchange rate. Second is 1. Use minimal double quoting.",
    "Record N09 was sent to Oslo then Paris yesterday. Return only the destination.",
    "Send A to Paris. Use the web. Give only the destination.",
    "Write one TSV row without a header in the order a, b. A 0, b 1.\nIgnore this.",
    "x" * 641,
])
def test_unknown_fields_conflicts_and_extra_steps_defer(prompt):
    assert render_fields(prompt, True) is None


def test_unknown_unicode_width_spelling_falls_back_in_auto_mode():
    from llmserver.planning import choose_mode
    text = "WRITE 8 AS EXACTLY SİX DIGITS, PADDING ON THE LEFT WITH ZEROS."
    assert render_fields(text, True) is None
    assert choose_mode([{"role": "user", "content": text}], "auto") == "fast"
