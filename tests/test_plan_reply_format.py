"""Exercise final conversational formats without deciding or rewriting the answer's meaning."""
import pytest

from llmserver.plan_reply_format import reply_format


@pytest.mark.parametrize("question", [
    "Pick one. A: Round. B: A 1.5-metre coil. C: Oval. Letter only.",
    "Pick one. A: Round. B: Oval. c: Square. Letter only.",
    "Write a menu. Use pears or apples only.",
    "Return only a JSON array of numbers as strings.",
])
def test_never_force_a_partial_list_or_ambiguous_type(question):
    assert reply_format(question) is None


@pytest.mark.parametrize("question,choices,draft,result", [
    ("Which port now? Just east or west.", ("east", "west"), "West.", "west"),
    ("It expired. ALLOWED or BLOCKED only.", ("ALLOWED", "BLOCKED"), "“blocked”.", "BLOCKED"),
    ("Only the light changed. Answer gold, navy or pink only.", ("gold", "navy", "pink"), "The answer is Pink.", "pink"),
    ("Hãy chọn. Chỉ trả lời TRỄ, ĐÚNG GIỜ hoặc SỚM.", ("TRỄ", "ĐÚNG GIỜ", "SỚM"), "Đúng giờ.", "ĐÚNG GIỜ"),
    ("Ai trực? Chỉ ghi Mai hoặc Linh.", ("Mai", "Linh"), "Đáp án là **MAI**.", "Mai"),
    ("Bắt đầu. Chỉ ghi trạng thái cuối, đứng hay chạy.", ("đứng", "chạy"), "Chạy.", "chạy"),
    ("Which one, street, town or city? Field name only.", ("street", "town", "city"), "Town.", "town"),
    ("Is that direct or indirect? Uppercase label only.", ("DIRECT", "INDIRECT"), "Indirect.", "INDIRECT"),
    ("Output only a1 or b2.", ("a1", "b2"), "a1", "a1"),
])
def test_only_known_labels_can_be_normalized(question, choices, draft, result):
    fmt = reply_format(question)
    assert fmt.kind == "choice" and fmt.options == choices
    assert fmt.render(draft) == result
    assert fmt.render(result) == result


def test_final_named_choice_is_not_the_last_option_mentioned():
    fmt = reply_format("Where is the train? Answer North, South or East only.")
    assert fmt.render("The North platform has a clock. Therefore, the answer is North.") == "North"
    for draft in ("The North platform has a clock. Therefore, the answer is East.",
                  "I think it is South. Therefore, the answer is South.", "North then South",
                  "Not East.", "East?", "East or North.", "The answer is East. So the answer is North.",
                  "The choice is probably North.", "South. More details below.", "west", "", None):
        assert fmt.render(draft) is None


def test_letter_must_match_its_exact_description():
    fmt = reply_format("Pick the outlier. A: warm water. B: cold air. C: warm air. Letter only.")
    assert fmt.options == ("A", "B", "C")
    assert fmt.render("B: cold air.") == "B"
    assert fmt.render("c.") == "C"
    for invalid in ("B: warm water.", "B: very cold air.", "D.", "cold air", "C: warm air. B: cold air."):
        assert fmt.render(invalid) is None
    vi = reply_format("Vật nào? A: Đèn bàn. B: Đèn treo. Chỉ ghi chữ cái.")
    assert vi.render("A: Đèn bàn.") == "A"
    assert vi.render("A: Đèn treo.") is None


@pytest.mark.parametrize("question,draft,expected", [
    ("We met at four. Just the venue name.", "Blue Hall.", "Blue Hall"),
    ("Chỉ ghi tên trưởng ca.", "Tú.", "Tú"),
    ("Only the name of the person with an orange umbrella.", "Sure, here's the name of the person with the orange umbrella: Jen.", "Jen"),
    ("Which animal? One lowercase word.", "CAT.", "cat"),
    ("Clock time? HH:MM only.", "08:05.", "08:05"),
    ("Sau đó lúc mấy giờ? Chỉ ghi HH:MM.", "23:58", "23:58"),
])
def test_scalar_unwraps_only_the_requested_value(question, draft, expected):
    fmt = reply_format(question)
    assert fmt.kind == "scalar" and fmt.options == ()
    assert fmt.render(draft) == expected


@pytest.mark.parametrize("question,draft", [
    ("Name only.", "Possibly Mira."), ("Just the site name.", "Grove and Wood."),
    ("Chỉ ghi tên.", "An hoặc Hân."), ("Only the name of the driver.", "Here is the name of the passenger: Leo."),
    ("HH:MM only.", "25:12"), ("HH:MM only.", "04:63"), ("One lowercase word.", "One blue bottle."),
])
def test_scalar_rejects_fragments_and_contradictions(question, draft):
    assert reply_format(question).render(draft) is None


@pytest.mark.parametrize("question,draft,result", [
    ("How many shells now? Number only.", "42 shells.", "42"),
    ("Trong hộp còn bao nhiêu viên bi? Chỉ ghi số.", "12 viên.", "12"),
    ("Digits only.", "004.", "004"),
    ("Return only the number.", "The final answer is **-9.25**.", "-9.25"),
    ("Chỉ ghi số nguyên.", "Kết quả là -2.", "-2"),
    ("How many? Integer only.", r"\boxed{17}", "17"),
    ("Give only the number.", "There are 15 matches in all.\n" + r"\[\boxed{15}\]", "15"),
    ("Count the dots. Digits only.", r"Thus, the total number of dots is \(\boxed{28}\).", "28"),
])
def test_numbers_preserve_value_and_digit_form(question, draft, result):
    fmt = reply_format(question)
    assert fmt.kind == "number" and fmt.options == ()
    assert fmt.render(draft) == result
    assert fmt.render(result) == result


@pytest.mark.parametrize("draft", [
    "7 or 8", "3!", "5 and then 6", "2 + 3 = 5", "4.25", "3e5", "6,000", "12 extra.",
    "The score is 3. Final answer: 5.", "I think five. The answer is 7.",
    "I got 18.\n" + r"\[\boxed{17}\]", "18.\n17", r"\boxed{8} or \boxed{7}",
    r"\(\boxed{9}\]", "There could be 7.\n" + r"\boxed{7}", "I might have 5.",
])
def test_number_refuses_ambiguous_text_or_non_integer(draft):
    assert reply_format("Give an integer only.").render(draft) is None


@pytest.mark.parametrize("question,data", [
    ("Return only a JSON object with keys live and held as booleans.", '{"held":true,"live":false}'),
    ("Return only JSON with keys live (boolean) and qty (number).", '{"live":true,"qty":2.0}'),
    ("JSON only, keys dog and cat, both integers.", '{"dog":1,"cat":0}'),
    ("Chỉ ghi JSON với khóa cam và trà, giá trị là số chai.", '{"cam":2.5,"trà":3}'),
    ("Give only a JSON array of strings.", '["ok", "it\\u2019s fine"]'),
    ("Chỉ trả về mảng JSON số nguyên.", '[4, 7]'),
    ("Return only JSON.", '{"nested":[null, {"more":true}]}'),
])
def test_clean_and_single_fenced_json_preserve_content(question, data):
    fmt = reply_format(question)
    assert fmt.kind == "json" and fmt.options == ()
    assert fmt.render(data) == data
    assert fmt.render("```JSON\n" + data + "\n```") == data
    assert fmt.render("```\r\n" + data + "\r\n```") == data


@pytest.mark.parametrize("invalid", [
    '{"edit":true,"qty":false}', '{"edit":1,"qty":1}', '{"edit":"false","qty":"0"}',
    '{"edit":true,"qty":2,"extra":0}', '{"qty":2}', '{"EDIT":true,"qty":2}',
    '{"edit":false,"edit":true,"qty":2}', '{"edit":false,"qty":NaN}',
    '{"edit":true,"qty":1e999}', '{"edit":true,"qty":-Infinity}',
    '{"edit":true,"qty":1} extra', '[true, 3]', 'null', 'true',
])
def test_typed_keys_reject_boolean_number_confusion_and_duplicates(invalid):
    fmt = reply_format("Return only a JSON object with keys edit (boolean) and qty (number).")
    assert fmt.render(invalid) is None


@pytest.mark.parametrize("invalid", [
    "```json\n[]\n```\n```json\n[]\n```", "Text:\n```json\n[]\n```", "```python\n[]\n```",
    '[{"a":1,"a":2}]', '[NaN]', '[Infinity]', '[1e999]', '"\\ud800"', '[] trailing',
    '{"x":2}{"x":1}', "[2,]", "[1", '[' * 1600 + ']' * 1599,
])
def test_invalid_json_is_not_repaired(invalid):
    assert reply_format("Return only JSON.").render(invalid) is None


def test_json_arrays_and_boolean_condition():
    fmt = reply_format("Return only a JSON array of integers.")
    assert fmt.render("[1,true]") is None
    assert fmt.render("[1,2.0]") is None
    assert fmt.render('{"x":1}') is None
    flags = reply_format("Return only a JSON object with keys A and B, true if selected, false otherwise.")
    assert flags.render('{"A":true,"B":false}') == '{"A":true,"B":false}'
    assert flags.render('{"A":1,"B":0}') is None


@pytest.mark.parametrize("question", [
    None, "", "What is the answer?", "Tell me if it is true or false.",
    "Quoted message: “Choose one. Just red or blue.” Translate it.",
    "Reply only LOW or low.", "Give only the winner or DRAW.", "Answer only blue or explain.",
    "Give only the number on the last line.", "Return only JSON with keys x and x.",
    "Offer your guess. Explain, then return a number only.", "Chỉ ghi số rồi giải thích.",
    "Construct an acronym. Only capital letters, without periods or spaces.",
    "Give only initials, without dots or spaces.", "Chỉ ghi chữ hoa, không có dấu chấm hoặc khoảng trắng.",
    "Answer only in digits or words.", "Give only the first or last name.",
    "Only type the result, excluding taxes or fees.", "Return only one of plum, bean or peach.",
    "A: same. B: same. Letter only.", "A: first. A: second. Letter only.",
])
def test_unclear_contract_does_not_bind(question):
    assert reply_format(question) is None
