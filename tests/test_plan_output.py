"""Exercise strict value projection and its conservative fallbacks."""
import pytest

from llmserver.plan_output import exact_output, numbered_bullets
from test_adaptive_plans import Script
from tools import benchmark_plan_on as bench


@pytest.mark.parametrize("prompt,answer", [
    ("East=-5.2, West=4. Return only East.", "-5.2"),
    ("Lúa=65; Ngô=3. Chỉ trả lời giá trị Ngô.", "3"),
    ("Gửi AG-3 đến Quảng Ngãi. Chỉ ghi địa điểm nhận.", "Quảng Ngãi"),
    ("Record Ab7 was sent to Delhi. Extract only the identifier.", "Ab7"),
    ("Old code ZX8. Corrected code zx9. Return only the corrected code.", "zx9"),
    ("Có 2 túi, mỗi túi có 17 viên. Chỉ ghi tổng số viên.", "34"),
    ("11 cartons contain 10 bottles each. Give only the total number of bottles.", "110"),
    ("Subtract -42 from 8. Show only the result.", "50"),
    ("Lấy 3 trừ 11. Chỉ ghi kết quả bằng số.", "-8"),
    ('Return only JSON with key sku (string) for the code "0012".', '{"sku": "0012"}'),
    ("21 items remain. Return JSON only with key remaining (integer).", '{"remaining": 21}'),
    ("Return only a JSON array with the strings Cold and Hot.", '["Cold", "Hot"]'),
    ("Record B6 has no size. Return only the size or N/A.", "N/A"),
])
def test_local_projection_without_generation(prompt, answer):
    engine = Script()
    engine.name, engine.ctx = "test", 8192
    case = bench.Case("copy", "format", "en", prompt, tools=("get_datetime",))
    row = bench.measure(case, bench.CountCalls(engine, 42), bench.ToolRegistry(None, None).tools)
    assert not row["error"] and row["assessment"] == "done"
    assert row["answer"] == answer and not row["model_calls"] and not row["tool_calls"]
    assert not exact_output(prompt + " Explain.", True)


@pytest.mark.parametrize("prompt", [
    "A=1, a=2. Return only A.", "East=4, West=2 kg. Return only East.",
    "East=4, West=2. Return only North.", "5 boxes hold 6 apples each. Return only the total number of oranges.",
    "Send A to Paris then London. Copy only the destination.", "Lấy 4 trừ 2. Chỉ ghi lý do.",
    "Record KG-15 was sent to Paris yesterday. Return only the destination.",
    'Return only JSON with key id (string) for the ID "003".',
    "Record B6 has no size. Return only the price or N/A.",
])
def test_unproven_or_disabled_projection(prompt):
    assert exact_output(prompt, False) is None


def test_numbered_bullet_repair_preserves_content_and_rejects_partial_lists():
    assert numbered_bullets("1. A\n2. B", 2) == "- A\n- B"
    assert numbered_bullets("1. A\n3. B", 2) is None
    assert numbered_bullets("1. A\n2. B\nExtra", 2) is None
    engine = Script('["[answer] Give examples"]', "1. Read\n2. Rest")
    engine.name, engine.ctx = "test", 8192
    case = bench.Case("list", "format", "en", "Give 2 bullets.")
    row = bench.measure(case, bench.CountCalls(engine, 42), {})
    assert row["answer"] == "- Read\n- Rest" and row["metrics"]["repairs"] == 1
    assert row["model_calls"] == 2 and row["assessment"] == "done"


@pytest.mark.parametrize("text,value", [
    ("Create initials from “Lê Hiền” using the first letter of each word. Uppercase only, no dots or spaces.", "LH"),
    ("Bỏ dấu tiếng Việt cho “Đỗ Ngọc Ánh”, đổi Đ thành D và giữ nguyên cách viết hoa. Chỉ trả về kết quả.", "Do Ngoc Anh"),
    ("Replace all pipes in “Oak|Elm|Pine|Ash” with line breaks. Return only the 4 lines.", "Oak\nElm\nPine\nAsh"),
    ("Replace both pipes in “Oak|Elm|Pine|Ash” with line breaks. Return only the 4 lines.", None),
    ("Make initials for “Anna-Marie Lee” from the first letter of each word. Uppercase only, no dots or spaces.", None),
])
def test_complete_orthographic_edits(text, value):
    assert exact_output(text, False) == value
