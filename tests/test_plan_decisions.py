"""Exercise bounded comparisons on new labels, orders, quantities and ambiguous instructions."""
import json

import pytest

from llmserver.plan_decisions import decision


@pytest.mark.parametrize("request_text,expected", [
    ("Return just the key with the third-lowest value.", "Q4"),
    ("Chỉ trả về nhãn có điểm thấp thứ tư.", "Sương"),
    ("Give only the name with the score nearest to -4.", "Oak"),
    ("Chỉ ghi tên có giá trị gần số 12 nhất.", "Q4"),
    ("What is the numeric range of the scores? Give just the number.", "25.5"),
    ("Chỉ ghi số chênh lệch giữa điểm cao nhất và thấp nhất.", "25.5"),
    ("Return only the label strictly between -5.5 and 10.", "b-2"),
    ("Chỉ trả về tên có điểm từ 20 trở lên.", "Sương"),
    ("Output only the count of values below -7.", "0"),
    ("Give just the number of scores between 0 and 10 inclusive.", "2"),
    ("Chỉ ghi số lượng giá trị không quá 10.", "3"),
    ("Give only the count of values greater than -5.5 and at most 10.", "2"),
])
def test_unique_name_or_quantity(request_text, expected):
    prompt = "Q4=10, Sương=20, Oak=-5.5, b-2=0. " + request_text
    assert decision(prompt, False) == expected
    assert decision(prompt + " Explain.", True) is None


@pytest.mark.parametrize("rule,expected", [
    ("at most 4", ["Sơn", "Aa", "G7"]),
    ("no more than 4", ["Sơn", "Aa", "G7"]),
    ("above 4", ["Duy"]),
    ("at least 4", ["Sơn", "Duy", "G7"]),
    ("< 4", ["Aa"]),
    ("≥4", ["Sơn", "Duy", "G7"]),
    ("equal to 4", ["Sơn", "G7"]),
    ("not equal to 4", ["Aa", "Duy"]),
    ("strictly between 4 and 6", []),
    ("between 4 and 6, inclusive", ["Sơn", "Duy", "G7"]),
    ("at least 1 and less than 6", ["Sơn", "G7"]),
])
def test_filtered_array_keeps_input_order_and_checks_endpoints(rule, expected):
    text = f"Sơn:4; Aa:-1; Duy:6; G7:4. Give only a JSON array of labels with scores {rule} in original order."
    assert json.loads(decision(text, True)) == expected
    assert decision(text, False) is None


@pytest.mark.parametrize("instruction,expected", [
    ("Order the keys by value, highest first. Preserve input order for ties. Give a JSON array.",
     ["Xan", "Hà", "X2", "b", "Fox"]),
    ("Rank names by increasing score. Keep equal values in original order. JSON array only.",
     ["b", "Fox", "Xan", "Hà", "X2"]),
    ("Sắp xếp nhãn theo điểm giảm dần. Khi bằng nhau giữ nguyên thứ tự ban đầu. Chỉ trả về mảng JSON.",
     ["Xan", "Hà", "X2", "b", "Fox"]),
    ("Chỉ ghi mảng JSON các nhãn có điểm từ -2 trở xuống theo thứ tự nhập.", ["b", "Fox"]),
])
def test_stable_arrays_preserve_case_and_equal_value_order(instruction, expected):
    prompt = "Xan=0, b=-2, Hà=0.00, X2=-0, Fox=-2.0. " + instruction
    assert json.loads(decision(prompt, True)) == expected
    assert decision(prompt, False) is None


@pytest.mark.parametrize("instruction,expected", [
    ("Which labels tie for last place? Give only the names in input order, separated by commas.", "Lộc,Bay"),
    ("Chỉ trả về các nhãn đồng hạng nhất theo thứ tự ban đầu, ngăn cách nhau bằng dấu phẩy.", "pine,Ánh,Cove"),
])
def test_tied_names_include_all_and_only_the_requested_extreme(instruction, expected):
    prompt = "pine:1, Lộc:0, Ánh:1, Bay:0, Cove:1. " + instruction
    assert decision(prompt, False) == expected


@pytest.mark.parametrize("text,expected", [
    ("Option Red has 5 payments of 6.10. Option Blue has 11 payments of 2.75. "
     "Which option is cheaper? Return just the name.", "Blue"),
    ("Gói Bình trả 4 lần, mỗi lần 90. Gói An trả 7 lần, mỗi lần 50. Gói nào đắt hơn? Chỉ ghi tên.", "Bình"),
    ("Plan Eco costs 3 × 0.1. Plan Gold costs 4 × 0.08. Which costs less? Only the name.", "Eco"),
    ("Oak produces 100 items in 6 hours. Ash produces 70 in 4 hours. "
     "Who produces more per hour? Give the name only.", "Ash"),
    ("Lan làm được 19 món trong 3 phút. Khôi làm được 42 món trong 7 phút. "
     "Ai làm ít hơn mỗi phút? Chỉ trả về tên.", "Khôi"),
    ("Maia completes 42 pieces in 2 days. Noor completes 63 pieces in 4 days. "
     "Which has lower output per day? Only the name.", "Noor"),
    ("The spring reading was 4.25 and the autumn reading was -8. "
     "Return only the signed change from autumn to spring as a number.", "12.25"),
    ("Số dư đầu là 58.5, cuối là 42. Chỉ ghi mức thay đổi từ đầu đến cuối.", "-16.5"),
])
def test_compare_full_prices_rates_and_directed_changes(text, expected):
    assert decision(text, False) == expected
    assert decision(text + " Explain in detail.", True) is None


@pytest.mark.parametrize("text", [
    "A:8, B:5, b:3. Give only the name with the second highest score.",
    "A:8, B:8, C:3. Give only the name with the second highest score.",
    "A:7, B:9. Which are tied for first? Print their labels in input order separated by commas only.",
    "A:-4, B:4. Give just the key with the score closest to zero.",
    "A:8 kg, B:5 kg. Return only the label strictly between 7 and 10.",
    "A:1.000, B:5. Give only the count of values above 1.",
    "A:4, B:5. Return only the label between 4 and 5.",
    "A:4, B:5. Return only the label greater than 2.",
    "A:4, B:5. Return only the label below 1.",
    "A:4, B:5. Return a JSON array of names scoring at least 3 in alphabetical order.",
    "A:4, B:4. Sort names by increasing score. JSON array only.",
    "A:4, B:4. Sort names by decreasing score. Break ties alphabetically. JSON array only.",
    "A:4, B:4. Sort names by value oldest first. Keep ties in input order. JSON array only.",
    "A:4, B:4, C:3. Sort names by value highest to highest. Keep ties in input order. JSON array only.",
    "A:4, B:5. Output only the count of values above 2 or less than 3.",
    "Plan Dog costs 2 times 3. Plan Cat costs 3 times 2. Which costs less? Only the name.",
    "Gói Cao trả 3 lần mỗi lần 99. Gói cao trả 2 lần mỗi lần 75. Gói nào rẻ hơn? Chỉ ghi tên.",
    "Min makes 3 units in 0 hours. Max makes 4 units in 2 hours. Who makes more per hour? Only the name.",
    "Bee makes 3 units in 6 hours. Fox makes 1 unit in 2 hours. Who makes more per hour? Only the name.",
    "Bee makes 3 units in 6 days. Fox makes 4 units in 2 hours. Who makes more per hour? Only the name.",
    "Bee makes 3 units in 6 hours. Fox makes 4 pieces in 2 hours. Who makes more per hour? Only the name.",
    "The first score was 6 and the second score was 2. Return only the signed change from second to third as a number.",
    'Translate "A=5, B=4. Give just the label of the second highest score."',
    "A=5, B=4. " + "Score " * 300,
    "",
    None,
])
def test_ties_ambiguous_scales_and_unsupported_requirements_are_left_open(text):
    assert decision(text, True) is None
