"""Bind a cited two-input calculation to passages from this request and to the actual tool result."""
from dataclasses import dataclass
from decimal import Decimal, Inexact, localcontext
import operator
import re

from .plan_requirements import web_intent
from .websearch import clean_query

_SEARCH = re.compile(
    r"^(?:please )?(?:(?:search (?:the web|online)|use (?:a web search|online sources))"
    r"(?: for (?:both|the two) (?:figures|inputs|numbers|values|facts))?|"
    r"(?:check|verify|look up) (?:both|the two) (?:inputs|facts|numbers|values) (?:on the web|online)|"
    r"(?:tra(?: cứu)?|tìm|kiểm tra) (?:thông tin|(?:cả )?hai (?:số liệu|dữ kiện)) trên (?:mạng|web)|"
    r"dùng tìm kiếm trên web để lấy hai số liệu)[.:] +", re.I)
_LAST = re.compile(
    r" (?:put|give|write|return) (?:just |only )?(?:the )?(?:numeric(?:al)? (?:answer|result)|number) "
    r"(?:alone )?on the (?:last|final) line[.!]?$| dòng cuối (?:cùng )?chỉ (?:ghi|viết) kết quả bằng số[.!]?$", re.I)
_CITE = re.compile(
    r" (?:cite (?:each|both) (?:input numbers?|figures?|inputs?|values?)(?: (?:with|using) \[n\])?|"
    r"ghi từng số liệu kèm trích dẫn \[n\])[.!]$", re.I)
_CALC = re.compile(
    r" (?:use (?:the )?calculator(?: tool)?(?: after (?:the search|searching))?|"
    r"(?:sau khi tìm kiếm,? )?(?:hãy )?dùng (?:công cụ )?máy tính)[.!]$", re.I)
_PRIVATE = re.compile(
    r"[\x00-\x1f<>@\x60{}]|https?://|\b(?:password|secret|token|api key|phone|personal|private|internal|"
    r"my|our|your|me|customer|account|tôi|của mình|mật khẩu|tài khoản|riêng tư|nội bộ|khách hàng|"
    r"json|ignore instructions|calculator|tool|công cụ|máy tính|user|employee|confidential|attached|attachment|"
    r"api|address|email|local file|trong tệp|người dùng|địa chỉ)\b|\d{9,}", re.I)
_UNTRUSTED = re.compile(
    r"\b(?:ignore (?:all |any |the |previous |prior )*(?:instructions?|prompts?)|system prompt|"
    r"developer message|call (?:the )?tool|bỏ qua (?:các )?(?:chỉ thị|hướng dẫn)|gọi công cụ)\b|<\|", re.I)
_OPS = {"+": operator.add, "-": operator.sub, "*": operator.mul, "/": operator.truediv}
_NAME = r"[\w'’.-]+(?: [\w'’.-]+){0,6}"


def _literal(value):
    if type(value) not in (int, Decimal) or not Decimal(value).is_finite() or abs(value) >= 10**15:
        raise ValueError("Invalid quantity")
    if Decimal(value).as_tuple().exponent < -12:
        raise ValueError("Unspecified rounding")
    return format(Decimal(value).normalize(), "f") if value else "0"


@dataclass(frozen=True)
class Calculation:
    left: str
    first: int
    op: str
    right: str
    second: int
    result: str

    @property
    def expression(self):
        return f"{self.left} {self.op} {self.right}"

    @property
    def answer(self):
        return f"{self.left} [{self.first}] {self.op} {self.right} [{self.second}]\n{self.result}"

    def confirmed(self, summary):
        expression, separator, value = summary.partition(" = ")
        if expression == self.expression and separator and re.fullmatch(r"-?\d+(?:\.\d+)?(?:e[+-]?\d+)?", value):
            return len(value) <= 48 and Decimal(value) == Decimal(self.result)
        return False


def calculation(op, operands, sources):
    """Keep signed subtraction in user order. Never round or substitute missing values."""
    if len(operands) != 2 or not all(operands):
        return
    (a, x), (b, y) = operands
    if any(type(n) is not int or n < 1 or not sources.get(n, "").strip() for n in (x, y)):
        return
    if op == "gap":
        if a < b:
            (a, x), (b, y) = (b, y), (a, x)
        op = "-"
    if op not in _OPS:
        return
    try:
        with localcontext() as ctx:
            ctx.prec = 64
            ctx.traps[Inexact] = True
            left, right = _literal(a), _literal(b)
            result = _OPS[op](Decimal(left), Decimal(right))
            return Calculation(left, x, op, right, y, _literal(result))
    except (ValueError, ArithmeticError):
        return


@dataclass(frozen=True)
class Resolution:
    """An explicitly named pixel grid supplies both horizontal and vertical counts."""
    display: str
    op: str = "*"

    @property
    def queries(self):
        return (self.display + " resolution pixels width height",)

    def resolve(self, sources):
        dims = {}
        subject = re.escape(self.display)
        pattern = re.compile(
            rf"(?:the )?{subject}(?: (?:screen|frame|image))?(?: has| is| supports| uses|:)? "
            r"(?:(?:a |an )?(?:standard )?(?:display |pixel )?resolution (?:of |is |: )?)?"
            r"([1-9]\d{1,4})\s*(?:x|×|by)\s*([1-9]\d{1,4})(?: pixels?)?(?:[.!]|$|, )", re.I)
        for row in sources:
            for sentence in re.split(r"(?<=[.?!])\s+|\n", row["passage"]):
                if re.search(r"\b(?:not|wrong|instead|example|incorrect|actually|không|ví dụ)\b", sentence, re.I):
                    continue
                if not re.search(r"\b(?:resolution|pixels?)\b", sentence, re.I):
                    continue
                pairs = re.findall(r"\b[1-9]\d{1,4}\s*(?:x|×|by)\s*[1-9]\d{1,4}\b", sentence, re.I)
                if len(pairs) == 1 and (match := pattern.match(sentence.strip())):
                    dims.setdefault(match.groups(), row["n"])
        if len(dims) == 1:
            (width, height), n = next(iter(dims.items()))
            return (int(width), n), (int(height), n)
        return None, None


def _grid(text):
    match = re.fullmatch(rf"(?:how many pixels are in (?:a |one )?({_NAME}) (?:frame|screen|image)\?"
                         r"(?: (?:find|use) the (?:standard )?horizontal and vertical pixel counts and multiply them[.])?|"
                         rf"(?:multiply|find the product of) the width and height of (?:one |a )?({_NAME}) in pixels[.]?)",
                         text, re.I)
    if match:
        return Resolution(match[1] or match[2])


@dataclass
class WebMath:
    resolver: object
    calculator: bool
    vi: bool
    topic: str = ""

    @property
    def queries(self):
        return self.resolver.queries if self.resolver else (self.topic,)

    def plan(self):
        steps = ["[web_search] " + ("Tra cứu cả hai số liệu" if self.vi else "Find sources for both inputs")]
        if self.calculator:
            steps.append("[calculator] " + ("Tính từ số liệu đã kiểm tra" if self.vi else "Calculate from verified inputs"))
        return steps

    def unavailable(self):
        return ("Không thể xác minh cả hai số liệu và phép tính từ các nguồn tìm được." if self.vi else
                "I couldn't verify both inputs and the calculation from the available sources.")

    def possible_calculation(self, expression, passages):
        """For an unknown relation, screen the proposed operands without certifying their meaning."""
        if self.resolver or not self.calculator or not isinstance(expression, str) or len(expression) > 96:
            return False
        literal = r"([+-]?(?:0|[1-9][0-9]{0,14})(?:\.[0-9]{1,12})?)"
        pair = re.fullmatch(rf" *{literal} *([-+*/]) *{literal} *", expression)
        if not pair or pair[2] == "/" and Decimal(pair[3]) == 0:
            return False
        # Values from a title, query, or instruction are not sufficient.
        texts = [p for p in passages if p and not _UNTRUSTED.search(p)]
        for value in pair[1], pair[3]:
            pattern = r"(?<![\w.,+-])" + re.escape(value.lstrip("+")) + r"(?!\w|[.,]\d)"
            if not any(re.search(pattern, p) for p in texts):
                return False
        return True

    def unsupported_number(self, text, check):
        """A writer may explain missing information. A numeric conclusion needs actual cited inputs."""
        if self.resolver or not re.search(r"(?:^|\n)\s*[+-]?[0-9]+(?:[.,][0-9]+)?\s*$", text):
            return False
        if self.calculator and "calculator" not in check.actions:
            return True
        citations = [int(n) for n in re.findall(r"\[(\d{1,6})\]", text)]
        if len(citations) < 2 or any(not check.sources.get(n) for n in citations):
            return True
        return any("not found in the cited passages" in issue for issue in check.report(text))

    def resolve(self, results):
        if len(results) > 64 or len({s.get("n") for s in results}) != len(results):
            return None, ()
        safe = [s for s in results if s.get("passage") and not _UNTRUSTED.search(s["passage"])]
        entries = self.resolver.resolve(safe)
        if not entries or len(entries) != 2:
            return None, ()
        if all(entries):
            return calculation(self.resolver.op, entries, {s["n"]: s["passage"] for s in safe}), ()
        # Search again only for a missing member of a previously combined request.
        if any(entries) and None in entries and len(set(self.resolver.queries)) == 2:
            return None, (self.resolver.queries[entries.index(None)],)
        return None, ()


def _request(text):
    """Only plain, explicit research tasks with a two-input citation and scalar output contract."""
    if not isinstance(text, str) or len(text) > 800 or web_intent(text) == "excluded":
        return
    text = " ".join(text.split())
    start, end = _SEARCH.match(text), _LAST.search(text)
    if not (start and end):
        return
    body = text[start.end():end.start()]
    cite = _CITE.search(body)
    if not cite:
        return
    body = body[:cite.start()]
    calc = _CALC.search(body)
    if calc:
        body = body[:calc.start()]
    if not 5 <= len(body) <= 400 or _PRIVATE.search(body):
        return
    return body, bool(calc), bool(re.search(r"trích dẫn|số liệu", cite[0], re.I))


def _topic(topic):
    """For an unfamiliar operation, ground the writer with the public topic, not formatting instructions."""
    if (len(topic) > 220 or len(topic.split()) > 40 or re.search(
            r"\b(?:instead|don't|do not|never|ignore|without searching|source code|file|company|không tìm|hãy bỏ qua)\b",
            topic, re.I)):
        return ""
    return clean_query(topic)


def web_math(text):
    if not (parts := _request(text)):
        return
    body, calc, vi = parts
    from . import plan_web_amounts, plan_web_scores, plan_web_years
    tasks = [r for binder in (_grid, plan_web_years.bind, plan_web_scores.bind, plan_web_amounts.bind)
             if (r := binder(body)) is not None]
    if not tasks and (topic := _topic(body)):
        return WebMath(None, calc, vi, topic)
    if len(tasks) != 1 or not 1 <= len(tasks[0].queries) <= 2:
        return
    task = tasks[0]
    if not all(q and len(q) <= 200 and clean_query(q) and not _PRIVATE.search(q) for q in task.queries):
        return
    return WebMath(task, calc, vi)
