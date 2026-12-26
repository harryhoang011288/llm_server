"""The days of the week in a text and in its translation. Vietnamese counts them: "thứ 2" is Monday."""
import re
import unicodedata

# Each name with its Vietnamese number, from "thứ 2" for Monday to "thứ 7" for Saturday. Sunday is 8 here.
_NAMES = {name: n for line in (
    "monday tuesday wednesday thursday friday saturday sunday",
    "lundi mardi mercredi jeudi vendredi samedi dimanche",
    "lunes martes miércoles jueves viernes sábado domingo",
    "montag dienstag mittwoch donnerstag freitag samstag sonntag",
    "월요일 화요일 수요일 목요일 금요일 토요일 일요일", "月曜 火曜 水曜 木曜 金曜 土曜 日曜",
    "星期一 星期二 星期三 星期四 星期五 星期六 星期日") for n, name in enumerate(line.split(), 2)}
_NAME = re.compile("|".join(name if name > "\u3000" else rf"\b{name}s?\b" for name in _NAMES), re.I)
_ENGLISH = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()
_VIETNAMESE = "hai ba tư năm sáu bảy".split()
_NTH = "second third fourth fifth sixth seventh".split()
_ONE = rf"(?:[2-7]|{'|'.join(_VIETNAMESE)})"
# "thứ 2", "thứ hai", "thứ 2/4/6", "thứ 2-6", "thứ 2, 4 và 6 hằng tuần". What follows a list shows that its numbers are days:
# "thứ 2, 3/6/2026", "thứ 2, 3 tháng 6" and "thứ 2, 3 giờ chiều" are one day.
_COUNTED = re.compile(
    rf"\bthứ\s*{_ONE}(?:(?:/{_ONE}){{2,}}(?![\w/])|(?:(?:\s*[-–,&]\s*|\s+(?:và|hoặc|hay|đến|tới)\s+){_ONE})+"
    r"(?=\s*(?:$|(?![/.:]\d|%)[^\w\s]|(?:hằng|hàng|mỗi|lúc|từ|tuần|vào|của|trong|tại|ở|và)\b|\d{1,2}[h:])))?(?!\w)"
    r"|\bch(?:ủ|úa) nhật\b", re.I)


def days(text):
    """The weekdays that a text names for certain, and all that it may mean: "thứ hai" can also be "the second"."""
    named = {_number(name) for name in _NAME.findall(text)}
    short = {n for n, day in enumerate(_ENGLISH, 2) if re.search(rf"\b{day[:3]}(?:s|rs?)?\b", text)}
    short |= {int(n) for found in re.findall(r"\bT[2-7](?:\s*[-–,/&]\s*T?[2-7])*\b", text) for n in re.findall("[2-7]", found)}
    short |= {8} if re.search(r"\bCN\b", text) else set()
    return named, named | short | {n for m in _COUNTED.finditer(text) for n in _numbers(m[0])}


def counts_points(texts):
    """Whether a file counts its points: "Thứ nhất, …", "Thứ hai, …"."""
    return any(re.match("thứ nhất", unicodedata.normalize("NFC", text), re.I) for text in texts)


def about(text, language, points=False):
    """What the weekdays in a text mean, for the model. Small ones take "thứ 2" for Tuesday.
    `points`: the file counts its points, so "Thứ hai, bên thuê phải…" starts the second one."""
    text, means = unicodedata.normalize("NFC", text), {}
    for m in _COUNTED.finditer(text):
        found = _numbers(m[0])
        if points and not m.start() and re.match(r"[,:]\s*[^\W\d]", text[m.end():]):
            means[m[0]] = _NTH[found[0] - 2] + "ly"
            continue
        means[m[0]] = (" to " if len(found) == 2 and re.search("[-–]|đến|tới", m[0]) else ", ").join(
            _ENGLISH[n - 2] for n in found)
        if len(found) == 1 and found != [8] and not re.search(r"\d", m[0]):  # "bên thứ ba" is the third party
            means[m[0]] += " or " + _NTH[found[0] - 2]
    if not means and re.search("vi[eệ]t", language, re.I):
        means = {name: ["thứ " + day for day in _VIETNAMESE][n - 2] if n < 8 else "chủ nhật"
                 for name in _NAME.findall(text) for n in [_number(name)]}
    return " In it, " + ", ".join(f'"{words}" means {day}' for words, day in means.items()) + "." if means else ""


def _number(name):
    return next(n for known, n in _NAMES.items() if name.lower().startswith(known))


def _numbers(words):
    """"thứ 2, 4 và 6" is [2, 4, 6], and "chủ nhật" [8]."""
    if words[0] in "cC":
        return [8]
    return [int(w) if w.isdigit() else _VIETNAMESE.index(w) + 2 for w in re.findall(_ONE, words[3:].lower())]
