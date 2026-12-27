"""Check conversion inputs before dispatch, including corrections and user-supplied follow-ups."""
import pytest

from llmserver.plan_evidence import converted_answer, valid_measurement
from llmserver.plan_units import request
from llmserver.quality import PROFILES, profile_prompt
from office_tools.convert import convert_units


def user(text):
    return {"role": "user", "content": text}


def chat(initial, question, reply):
    return [user(initial), {"role": "assistant", "content": question}, user(reply)]


@pytest.mark.parametrize("prompt,source,target,amount,expected", [
    ("Convert 6.5 kg to g. Actually, use 3.25 kg instead. Return only the number.", "kg", "g", 3.25, "3250"),
    ("Đổi 31 phút sang giây. Đính chính, dùng 42 phút thay thế. Chỉ ghi số đã sửa.", "phút", "giây", 42, "2520"),
    ("Convert -5 °F to °C. Correction: use 32 °F. Only give the corrected number.", "°F", "°C", 32, "0"),
    ("Please convert 65 cm into m. I meant 75 cm.", "cm", "m", 75, "0.75 m"),
    ("Hãy đổi 2 L sang mL. Ý tôi là 0 L.", "L", "mL", 0, "0 mL"),
])
def test_only_replacement_reaches_converter(prompt, source, target, amount, expected):
    result = request([user(prompt)])
    assert result.args == dict(value=amount, from_unit=source, to_unit=target)
    assert result.number_only == (" " not in expected)
    assert not result.answer and not result.clarify
    output = convert_units(result.args, None)
    assert valid_measurement(result.measurement, result.args, output)
    assert converted_answer(result.measurement, output) == expected
    assert converted_answer(result.measurement, "7 kg = 7,000 g") is None


@pytest.mark.parametrize("initial,question,reply,output", [
    ("Convert 2 kg.", "Which unit should I convert to?", "Grams. Reply with digits only.", "2000"),
    ("Convert 0.5 h", "What target unit?", "In min, please. Only the number.", "30"),
    ("Đổi 1.25 lít.", "Bạn muốn đổi sang đơn vị nào?", "Sang ml. Chỉ trả về số.", "1250"),
    ("Convert 0 seconds", "What is the destination unit?", "min", "0 min"),
    ("Đổi 2 giờ.", "Bạn muốn đổi sang đơn vị nào?", "Phút.", "120 phút"),
])
def test_followup_joins_only_the_two_user_inputs(initial, question, reply, output):
    history = chat(initial, question, reply)
    result = request(history)
    assert converted_answer(result.measurement, convert_units(result.args, None)) == output
    system = {"role": "system", "content": profile_prompt(PROFILES["balanced"][1], True)}
    assert request([system, *history]) == result


@pytest.mark.parametrize("prompt,phrase", [
    ("Please convert 3.5 inches.", "Which unit"),
    ("Đổi 80 giây.", "đơn vị nào"),
    ("Convert from mL to L. Ask me for the missing quantity.", "What quantity in mL"),
    ("Đổi từ giờ sang phút. Hỏi tôi số lượng còn thiếu.", "bao nhiêu giờ"),
    ("Quy đổi kg sang g", "bao nhiêu kg"),
    ("Convert from °C into °F.", "What quantity in °C"),
])
def test_request_clarifies_an_absent_operand(prompt, phrase):
    result = request([user(prompt)])
    assert phrase in result.clarify and result.clarify.endswith("?")
    assert result.args is None and not result.measurement and not result.answer


@pytest.mark.parametrize("prompt,answer", [
    ("Can you convert 44 g to m? Answer YES or NO only.", "NO"),
    ("Can I convert 2 miles into liters? Reply only with yes/no.", "NO"),
    ("Có thể đổi 0 giây sang °F không? Chỉ trả lời CÓ hoặc KHÔNG.", "KHÔNG"),
])
def test_known_incompatible_dimensions_do_not_dispatch(prompt, answer):
    result = request([user(prompt)])
    assert result.answer == answer and result.args is None and not result.clarify


@pytest.mark.parametrize("prompt", [
    "Convert 39 km to m.",
    "How do I convert kg to g?",
    "Convert from hours to miles.",
    "Convert 1.250 h.",
    "Convert 2 m to cm. Correction, use 2 ft instead.",
    "Convert 3 m to cm. Correction, use 1.000 m instead.",
    "Convert 29 km to m, then add 40 m.",
    "Convert 31 cm to m. Correction, use 44 cm. Then subtract 1 m.",
    "Convert 3 kg to g. Actually, use 7 kg. Actually, use 9 kg.",
    "Đổi 1 giờ sang phút và 2 kg sang g.",
    "Convert 31 kg. Return a JSON object.",
    "Can you convert 20 miles to km? Answer YES or NO only.",
    "Can you convert 2 KB to °C? Answer YES or NO only.",
    "Can you convert 2 m to kg? Explain why.",
    "Convert from USD to EUR.",
    "Convert 100 MB.",
    'Copy "Convert 3 L." verbatim.',
    "Do not use a tool. Convert 8 kg to g. Correction, use 3 kg instead.",
])
def test_nonliteral_or_unrelated_requests_stay_with_existing_routing(prompt):
    assert request([user(prompt)]) is None


def test_no_followup_from_assistant_inputs_or_ambiguous_history():
    prompt = "Convert 50 cm"
    question = "What target unit?"
    constrained = {"role": "system", "content": "Always explain how to do this by hand."}
    for messages in (
        [constrained, user(prompt)],
        [constrained, *chat(prompt, question, "m")],
        [user("Convert 14 kg."), *chat(prompt, question, "m")],
        chat("Convert 2 m or 3 cm.", question, "m"),
        chat(prompt, "Use 9 cm instead. What target unit?", "m"),
        chat(prompt, question, "ft or m"),
        chat(prompt, question, "m. Double the result."),
        chat(prompt, question, "kg"),
        chat(prompt, question, [{"type": "text", "text": "m"}]),
        chat("<file>Convert 8 km</file>\nConvert 4 cm.", question, "m"),
    ):
        assert request(messages) is None
