"""What kind of thing a question wants to know (a price, a year, a temperature), and whether a text says one near the question's words.

A page can be about the subject and still not say it. Then the server's own index isn't enough, and somebody else is asked."""
import re
from typing import Dict, Iterable, List, NamedTuple, Optional, Tuple

from .grounding import unaccented
from .web_ranking import read_query, tokens, windows

_ONE = r"(?:\d|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifty|mot|hai|ba|bon|nam|sau|bay|tam|chin|muoi)\b)"
_SUM = r"\d{1,3}(?:[.,]\d{3})+\b|\d{5,}|\b(?!19|20)\d{4}\b"      # not a year
_MONEY = rf"[$€£¥₫] ?\d|\d ?(?:dong|vnd|d\b|trieu|ty\b|nghin|ngan|k\b|usd|eur|euros?|dollars?|pounds?|gbp|yen|baht|cents?\b)|{_SUM}"
_PERCENT = r"\d ?(?:%|percent\b|per cent\b|phan tram)"
_LENGTH = r"\d ?(?:m\b|km\b|cm\b|mm\b|met\b|meters?\b|metres?\b|kilom|feet|foot|ft\b|inch|miles?\b|cay so)"
_PERIOD = r"\d ?(?:ngay|thang|nam|gio|phut|tuan|days?|weeks?|months?|years?|hours?|minutes?)\b"
_DATE = (r"\b\d{1,2} ?[/.-] ?\d{1,2}\b|\bngay (?:\d|cuoi|mung)|\bthang \d|\blast day\b|"
         r"\b(?:january|february|march|april|may|june|july|august|september|october|november|december) \d|\d (?:january|february|march|april|may|june|july|august|september|october|november|december)")
# A question, as it is written with accents -> what its answer has, without them. The first that fits counts.
_KINDS = [(re.compile(asked), re.compile(needed), daily) for asked, needed, daily in (
    (r"\b(?:weather|forecast|thời tiết)\b", r"\d ?(?:°|º|˚|do\b|degrees|celsius|fahrenheit|c\b|f\b)", True),
    (r"\b(?:temperature|nhiệt độ|boiling point|melting point)\b", r"\d ?(?:°|º|˚|do\b|degrees|celsius|fahrenheit|kelvin|c\b|f\b|k\b)", False),
    (r"\b(?:tỷ giá|tỉ giá|exchange rate|(?:usd|eur|gbp|jpy|vnd|sgd|aud|cny) (?:to|sang|in) [a-z]{3})\b", r"\d[.,]\d{2}", True),
    (r"\b(?:phần trăm|thuế suất|lãi suất|lạm phát|per ?cent(?:age)?|(?:interest|tax|inflation|vat) rate)\b|%", _PERCENT, False),
    (r"\b(?:năm nào|năm bao nhiêu(?! (?:ngày|tháng|tiền))|(?:what|which) year|when (?:was|were|did))\b", r"\b[12]\d{3}\b", False),
    (r"\b(?:dân số|population|how many people|bao nhiêu (?:người|dân))\b", rf"{_SUM}|\d ?(?:million|billion|bn\b|m\b|trieu|ty\b|nghin|thousand)", False),
    (r"\b(?:price|prices|cost|costs|how much (?:is|are|does)|giá(?! trị))\b", _MONEY, None),
    (r"\b(?:lương|học phí|lệ phí|phí|mức phạt|tiền phạt|bị phạt|trợ cấp|giảm trừ|mức đóng|wage|wages|salary|fee|fees|fine for)\b", rf"{_MONEY}|{_PERCENT}", False),
    (r"\b(?:thời hạn|hạn nộp|hạn chót|deadline|ngày nào|ngày mấy|ngày bao nhiêu|khi nào|bao giờ|what date|when (?:is|are|does|do))\b", f"{_DATE}|{_PERIOD}", False),
    (r"\bhow long (?:does|do|did|will|can|should|to)\b|\bbao lâu\b", _PERIOD, False),
    (r"\b(?:how (?:tall|high|far|deep|wide|long)|height|distance|cao bao nhiêu|dài bao nhiêu|sâu bao nhiêu|cách .* bao (?:nhiêu|xa)|bao xa)\b", _LENGTH, False),
    (r"\b(?:how (?:much|big|large|old|fast|heavy|hot|cold)|diện tích|area of|speed of|bao nhiêu tuổi|size limit)\b", r"\d", False))]
_HOW_MANY = re.compile(r"\b(?:how many|bao nhiêu|mấy)\s+([^\W\d_]+)")
_HOW_TO = re.compile(r"^(?:cách|how (?:to|do|can)|điều kiện|thủ tục)\b")
# A price that is another one every day, or is asked for today.
_TODAY = re.compile(r"\b(?:hôm nay|hiện nay|bây giờ|today|now|current|vàng|bạc|xăng|dầu|gold|silver|oil|petrol|gas|bitcoin|coin|cổ phiếu|stock)\b")
# Typed without accents, "gia" is a price, but also a part of many other words.
_NO_PRICE = re.compile(r"\bgia (?:dinh|canh|nhap|lam|lai|tri|su|vi|toc|han)\b|\b(?:quoc|tham|chuyen|gia) gia\b")

# What a question about the weather says besides the place.
_WEATHER, _WARMTH = _KINDS[0][0], _KINDS[1][0]
_NOT_A_PLACE = frozenset(tokens("""weather forecast rain rainy sunny temperature today tomorrow tonight now current this next week weeks weekend day days hour hourly morning evening
    january february march april may june july august september october november december monday tuesday wednesday thursday friday saturday sunday in at on for of the
    thời tiết dự báo nhiệt độ mưa nắng hôm nay ngày mai mốt kia tối sáng trưa chiều đêm tuần này tới sau cuối đầu thứ hai ba tư năm sáu bảy chủ nhật tháng giờ tại ở"""))

# A price in a table can be far from the words above it. Any other number must stand this close to so much of the question, by the weight of its
# words: "population" and "Singapore" within these characters. Else it is a number about something else.
NEAR, SHARE = 200, .75


class Wanted(NamedTuple):
    needed: "re.Pattern"        # in a text without accents
    daily: bool                 # it is another one every day: the weather, the price of gold


class Said(NamedTuple):
    """A text that the model gets."""
    text: str
    weight: Dict[str, float]    # the question's words, and how rare they are
    published: Optional[float]


def wanted(question: str) -> Optional[Wanted]:
    """What the answer has. None if that can't be told, such as for "who" and "how to"."""
    asked = question.casefold()
    typed = asked == unaccented(asked)      # without accents: then the rules lose theirs, too
    if typed:
        asked = _NO_PRICE.sub(" ", asked)

    def has(pattern):
        return re.search(unaccented(pattern.pattern) if typed else pattern, asked)
    if has(_HOW_TO):
        return None
    for pattern, needed, daily in _KINDS:
        if has(pattern):
            return Wanted(needed, daily is True or daily is None and bool(has(_TODAY)))
    if m := has(_HOW_MANY):
        thing = re.escape(unaccented(m[1]))
        return Wanted(re.compile(rf"{_ONE}[^.\n]{{0,25}}\b{thing}\b|\b{thing}\b ?[:=(] ?\d"), False)
    return None


def elsewhere(question: str, title: str) -> bool:
    """Whether a page with this title and address is about the weather of another place. The one of Phú Thọ has a menu with all the others."""
    asked, query, said = question.casefold(), read_query(question), tokens(title)
    if not any(p.search(asked) or re.search(unaccented(p.pattern), asked) for p in ((_WEATHER, _WARMTH) if query.recent else (_WEATHER,))):
        return False
    return any(w not in said for w in query.words if w not in _NOT_A_PLACE and not w.isdigit())


def says(question: str, texts: Iterable[Said], since: float = 0) -> bool:
    """Whether one of these has what the question wants near its words. since: for the price or the weather of today, older texts don't count."""
    want = wanted(question)
    if not want:
        return True
    parts: List[Tuple[float, str]] = []
    size, least = (700, 0.0) if want.daily else (NEAR, SHARE)
    for said in texts:
        if want.daily and since and said.published and said.published < since:
            continue
        text = unaccented(said.text.casefold())[:40_000]
        for i in range(0, len(text), size // 2):
            part = text[i:i + size]
            parts.append((windows(tokens(part), said.weight)[0], part))
    best = max((share for share, _ in parts), default=0)
    return any(want.needed.search(part) for share, part in parts if share >= max(.8 * best, least))
