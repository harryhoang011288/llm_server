"""Ordered flat-list transformations and their ambiguity boundaries."""
import json

import pytest

from llmserver.plan_lists import list_answer


@pytest.mark.parametrize("text,expected", [
    ("Swap first and last names in Iris, Luna, Marta, Sun. Give a JSON array.", ["Sun", "Luna", "Marta", "Iris"]),
    ("Reverse order of entries in X, X, Y. Output a JSON array only.", ["Y", "X", "X"]),
    ("Remove the last occurrence of P from list P, Q, P. Give only a JSON array.", ["P", "Q"]),
    ("Danh sách gồm “Bắc”, “Nam”. Chèn “Tây” sau “Bắc”. Trả về mảng JSON.", ["Bắc", "Tây", "Nam"]),
    ("Lịch là “làm”, “ăn”, “ngủ”. Chuyển “ăn” xuống cuối. Chỉ ghi mảng JSON.", ["làm", "ngủ", "ăn"]),
    ("Labels: k, X, k, Y. Keep the last occurrence of each label and return a JSON array.", ["X", "k", "Y"]),
    ("Names: m, m, M, m. Keep the first occurrence of each name and output a JSON array.", ["m", "M"]),
    ("A can offer X, Y or Z. B can offer Z or X. Give only shared options in B's order as a JSON array.", ["Z", "X"]),
    ("Will can use B or C. Max can use X or Y. Give only shared options in Max's order as a JSON array.", []),
])
def test_ordered_operations(text, expected):
    assert json.loads(list_answer(text)) == expected


@pytest.mark.parametrize("text", [
    "Remove the first occurrence of M from list X, Y. Give a JSON array.",
    "Danh sách gồm “Bắc”, “Bắc”. Chèn “Tây” sau “Bắc”. Trả về mảng JSON.",
    "Swap first and last names in blue, green, yellow. Give a JSON array. Then translate it.",
    "Reverse order of items in X, Y. Give a CSV row.",
    "Reverse order of items in X, Y, or Z. Give a JSON array.",
    "A can offer X or Y. B can offer x or Y. Give only shared options in B's order as a JSON array.",
    "A can offer X or Y. B can offer X or Y. Give only shared options in C's order as a JSON array.",
])
def test_unclear_order_or_reference_uses_normal_path(text):
    assert list_answer(text) is None


@pytest.mark.parametrize("text,expected", [
    ("Only accepted students receive badges. Students in input order: Ian accepted, Em pending, Ti accepted. "
     "Give eligible names in input order as a JSON array only.", ["Ian", "Ti"]),
    ("Cần mua sữa, chuối, bánh, trà. Đã có chuối và trà. Chỉ ghi mảng JSON các món còn thiếu theo thứ tự nhập.",
     ["sữa", "bánh"]),
    ("Nhóm A có Lan, Vũ. Nhóm B có Hà, Lan. Ai tham gia đúng một nhóm? "
     "Trả về mảng JSON tên theo thứ tự xuất hiện lần đầu.", ["Vũ", "Hà"]),
])
def test_positive_and_exclusive_membership(text, expected):
    assert json.loads(list_answer(text)) == expected


def test_no_filter_on_unresolved_member_identity():
    assert list_answer("Only active employees receive badges. Employees in input order: A active, A off. "
                       "Give eligible names in input order as a JSON array only.") is None
    assert list_answer("Cần mua Giấy, hồ. Đã có giấy và bánh. Chỉ ghi mảng JSON các món còn thiếu theo thứ tự nhập.") is None
