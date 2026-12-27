"""Resolve a single conversion correction or clarification from complete, plain user turns."""
from dataclasses import dataclass
import re

from .plan_evidence import _UNIT_GROUPS, conversion_args
from .quality import plain_turn


@dataclass(frozen=True)
class UnitRequest:
    clarify: str = ""
    answer: str = ""
    args: dict | None = None
    number_only: bool = False
    measurement: str = ""  # The effective request for the existing conversion and evidence checks.


_DIMENSION = {unit: i for i, group in enumerate(_UNIT_GROUPS) for unit in group}
_UNIT = r"°?[^\W\d_]{1,16}"
_AMOUNT = r"-?[0-9]{1,9}(?:\.[0-9]{1,6})?"
_COMMAND = r"(?P<verb>(?:please )?convert|(?:hãy )?(?:đổi|chuyển|quy đổi)) "
_INPUT = rf"(?P<amount>{_AMOUNT}) ?(?P<src>{_UNIT})"
_TO = rf" (?:to|into|sang|thành) (?P<dest>{_UNIT})"
_MISSING_TARGET = re.compile(_COMMAND + _INPUT + r"[.?!]?", re.I)
_MISSING_AMOUNT = re.compile(
    _COMMAND + rf"(?:from |từ )?(?P<src>{_UNIT})" + _TO +
    r"(?:[.,] (?:please )?(?:ask me for the (?:missing )?(?:quantity|amount|value)|"
    r"(?:hãy )?hỏi tôi (?:số lượng|giá trị)(?: còn thiếu)?))?[.?!]?", re.I)
_FEASIBLE = re.compile(
    r"(?:can (?:you |i |we )?convert|có thể (?:đổi|chuyển|quy đổi)) " + _INPUT + _TO +
    r"(?: không)?\? (?:(?:answer|reply) (?:only )?(?:with )?(?P<en>yes(?: or |/)no)(?: only)?|"
    r"chỉ trả lời có(?: hoặc |/)không)[.!]?", re.I)
_NUMBER_ONLY = (
    r"(?:[.,?!] (?P<output>(?:only )?(?:give|return|output) (?:only )?(?:the )?(?:corrected )?(?:digits|number)|"
    r"(?:reply|respond) (?:only with |with (?:only )?)(?:the )?(?:digits|number)(?: only)?|"
    r"only (?:the )?(?:digits|number)|(?:digits|number) only|"
    r"chỉ (?:trả về|ghi|trả lời) (?:(?:kết quả )?bằng )?số(?: đã sửa)?))?[.?!]?")
_CORRECTION = re.compile(
    _COMMAND + _INPUT + _TO +
    r"[.,] (?:(?:correction|actually|đính chính)[,:]? (?:use |dùng )?|i meant |ý tôi là )"
    rf"(?P<new>{_AMOUNT}) ?(?P<unit>{_UNIT})(?: instead| thay thế)?" + _NUMBER_ONLY, re.I)
_TARGET_QUESTION = re.compile(
    r"(?:(?:what|which) (?:is the )?(?:target|destination) unit|"
    r"(?:what|which) unit (?:should i|would you like (?:me )?to) convert (?:it )?to|"
    r"bạn muốn (?:đổi|chuyển) sang đơn vị nào)\?", re.I)
_FOLLOWUP = re.compile(rf"(?:to |into |in |sang |thành )?(?P<dest>{_UNIT})(?:,? please)?" + _NUMBER_ONLY, re.I)


def _unit(word):
    # Long unit names may start a sentence. Never lower-case symbols such as K or mL.
    return word.casefold() if len(word) > 2 else word


def _bind(amount, src, dest, output):
    measurement = f"Convert {amount} {_unit(src)} to {_unit(dest)}"
    if output:
        measurement += ". Give only the number."
    if args := conversion_args(measurement):
        return UnitRequest(args=args, number_only=bool(output), measurement=measurement)


def _text(message):
    text = message.get("content")
    return " ".join(text.split()) if isinstance(text, str) and len(text) <= 320 else ""


def request(messages):
    """Only resolve one explicit conversion. Leave compound requests and uncertain units to the writer."""
    if not messages or messages[-1]["role"] != "user" or not (text := _text(messages[-1])):
        return None
    if not plain_turn(messages):
        # Neither the amount nor a unit may come from an assistant response.
        if (len(messages) >= 3 and messages[-2]["role"] == "assistant" and plain_turn(messages[:-2])
                and _TARGET_QUESTION.fullmatch(_text(messages[-2]))
                and (prior := _MISSING_TARGET.fullmatch(_text(messages[-3])))
                and (reply := _FOLLOWUP.fullmatch(text))):
            return _bind(prior["amount"], prior["src"], reply["dest"], reply["output"])
        return None
    if m := _CORRECTION.fullmatch(text):
        # Repeating the source unit identifies the replacement as the input, not the target.
        if _unit(m["src"]) == _unit(m["unit"]):
            return _bind(m["new"], m["unit"], m["dest"], m["output"])
    elif m := _MISSING_TARGET.fullmatch(text):
        if _bind(m["amount"], m["src"], m["src"], False):
            return UnitRequest(clarify="Which unit should I convert to?" if "convert" in m["verb"].casefold()
                               else "Bạn muốn đổi sang đơn vị nào?")
    elif m := _MISSING_AMOUNT.fullmatch(text):
        src, dest = _unit(m["src"]), _unit(m["dest"])
        if src in _DIMENSION and _DIMENSION[src] == _DIMENSION.get(dest):
            return UnitRequest(clarify=f"What quantity in {src} should I convert to {dest}?"
                               if "convert" in m["verb"].casefold() else f"Bạn muốn đổi bao nhiêu {src} sang {dest}?")
    elif m := _FEASIBLE.fullmatch(text):
        src, dest = _unit(m["src"]), _unit(m["dest"])
        if src in _DIMENSION and dest in _DIMENSION and _DIMENSION[src] != _DIMENSION[dest]:
            return UnitRequest(answer="NO" if m["en"] else "KHÔNG")
    return None
