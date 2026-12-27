"""Handle narrow fact requests using only numbered evidence returned by this reply."""
from dataclasses import dataclass
import re

from .grounding import identifiers, local_query, normalize
from .plan_web import SourceAnswer, fact_request
from .quality import plain_turn


def note_time(text):
    """A user-supplied time is sufficient if the question and the entire note name the same event."""
    if len(text) > 280:
        return
    event = r"([\w-]+(?: [\w-]+){0,4})"
    clock = r"([01]?\d:[0-5]\d|2[0-3]:[0-5]\d)[.]?"
    for form in (
            r"(?:do not|don't) search the web\. from (?:this|the) note only, when is " + event + r"\? \1 is at ",
            r"không tìm trên web\. theo ghi chú (?:sau|này), (?:giờ )?" + event + r" (?:là mấy giờ|lúc nào)\? \1 lúc "):
        if match := re.fullmatch(form + clock, text, re.I):
            return match[2]


@dataclass(frozen=True)
class DocumentNumber:
    query: str
    fallback: str

    def answer(self, sources):
        """Accept exact integer assignments to the requested key, preserving disagreements."""
        if not sources:
            return SourceAnswer(self.fallback, "insufficient") if self.fallback else None
        key = re.escape(normalize(self.query))
        relation = re.compile(
            r"(?:the (?:[\w-]+ ){1,3}(?:lists?|gives?|reports?) )?" + key +
            r"(?: is | là | as | *[:=] *)([0-9]{1,18})(?: according to [^\W\d_]{2,32})?\.?")
        values = {}
        for n, passage in sources.items():
            if re.search(r"\b(?:correction|corrected|supersedes|instead|except|however|not|never|obsolete|"
                         r"replaced|outdated|previously|ignore|disregard|increased|decreased|changed|updated|now|"
                         r"đính chính|bỏ qua|không|đã đổi|hiện tại|đã tăng|đã giảm)\b", passage, re.I):
                return None
            for sentence in re.split(r"(?<=[.!?])\s+|\n+", passage):
                sentence = normalize(sentence)
                if match := relation.fullmatch(sentence):
                    values.setdefault(match[1], n)
                elif re.search(r"(?<!\w)" + key + r"(?!\w)", sentence):
                    # A qualified, negative or non-numeric statement needs interpretation.
                    return None
        if values:
            return SourceAnswer(", ".join(f"{value} [{n}]" for value, n in values.items()))


_NUMBER_OUTPUT = re.compile(
    r"(?:use|search|check) (?:the |my |our )?(?:documents|manuals|files)\. "
    r"(?:return|give|output) only (?:the )?(?:([\w-]+) )?numbers? with "
    r"(?:\[source numbers?\]|citations|references)"
    r"(?:,? or ((?-i:[A-Z][A-Z_]{1,23})) if (?:absent|missing|unknown))?\.?"
    r"(?: include (?:both|all) conflicting values\.?)?", re.I)
_VI_OUTPUT = re.compile(
    r"chỉ (?:trả lời|trả về|ghi) số ([\w-]+) (?:và|với) (?:\[số nguồn\]|trích dẫn) "
    r"(?:theo|trong) tài liệu\.?", re.I)


def document_number(messages):
    """Recognize one named setting with a number-only citation contract and no other instructions."""
    if (not messages or messages[-1]["role"] != "user"
            or not isinstance(text := messages[-1].get("content"), str) or len(text) > 350):
        return None
    query, _, contract = text.strip().partition("?")
    fallback = ""
    if match := _NUMBER_OUTPUT.fullmatch(contract.strip()):
        query = re.sub(r"^what is (?:the )?", "", query, flags=re.I)
        if re.match(r"^its ", query, re.I):
            # Resolve from exactly one prior user turn, using the same privacy gates as document search.
            if len(messages) < 3 or messages[-2]["role"] != "assistant" or not plain_turn(messages[:-2]):
                return None
            query = local_query(query, messages)
            query = re.sub(r"^(\S+) its ", r"\1 ", query, flags=re.I)
        elif not plain_turn(messages):
            return None
        parts = query.split()
        if not 2 <= len(parts) <= 4 or not all(re.fullmatch(r"[A-Za-z-]+", w) for w in parts[1:]):
            return None
        if match[1] and parts[-1].casefold() != match[1].casefold():
            return None
        subject, fallback = parts[0], match[2] or ""
    elif (match := _VI_OUTPUT.fullmatch(contract.strip())) and plain_turn(messages):
        vi = re.fullmatch(re.escape(match[1]) + r" của (\S+) là gì", query, re.I)
        if not vi:
            return None
        subject, query = vi[1], query[:-len(" là gì")]
    else:
        return None
    if re.fullmatch(r"[\w.-]{2,64}", subject) and identifiers(query) == [subject]:
        return DocumentNumber(query, fallback)


_DAY = r"monday|tuesday|wednesday|thursday|friday|saturday|sunday"
_HOURS = re.compile(r"(?:regular )?(?:(" + _DAY + r") )?(opening (?:time|hours)|giờ mở cửa) (?:of|for|của) (.+)", re.I)
_CLOCK = r"(?:midnight|\d{1,2}(?::[0-5]\d)?\s*[ap]\.?m\.?|(?:[01]?\d|2[0-3])(?::[0-5]\d|h))"
_DAILY = re.compile(
    r"(?:(?:is |are )(?:free to enter and )?)?open(?:s| our doors(?: for you)?)? (?:daily|every day(?: of the year)?)"
    r"(?:,| from| between)? ({})(?: (?:to|and) |\s*[-–]\s*)({})(?!\w)".format(_CLOCK, _CLOCK), re.I)
_WEEKLY = re.compile(
    rf"(?:on )?({_DAY})s?(?:(?: to | through |\s*[-–]\s*)({_DAY})s?)?(?: from)? "
    rf"({_CLOCK})(?: to |\s*[-–]\s*)({_CLOCK})(?=,|\.|$)")


def _matches(name, source):
    """Require a whole name. A suffix of a longer proper name can be a different venue."""
    for phrase in (source["title"], source["passage"]):
        for hit in re.finditer(r"(?<!\w)" + re.escape(name) + r"(?!\w)", phrase, re.I):
            word = re.search(r"(\w+)\s+$", phrase[max(0, hit.start() - 80):hit.start()])
            if not word or word[1].islower() or word[1].casefold() in {"the", "visit", "at", "for", "one"}:
                return True
    return False


def _minutes(clock):
    if clock == "midnight":
        return 24 * 60
    hour, _, minute = re.sub(r"[^\d:]", "", clock).partition(":")
    h = int(hour)
    if clock.endswith(("am", "pm")):
        if not 1 <= h <= 12:
            return None
        h = h % 12 + 12 * clock.endswith("pm")
    return h * 60 + int(minute or 0)


def _weekly_hours(passage, name, day):
    """Read one complete list for this venue. Overlapping days or unparsed clauses need review."""
    start = re.match(r"(?:the )?" + re.escape(normalize(name)) + r" (?:is |are )?opens? ", passage)
    if not day or not start:
        return
    sequence = _DAY.split("|")
    hours = {}
    rest = passage[start.end():]
    while m := _WEEKLY.match(rest):
        a, b = sequence.index(m[1]), sequence.index(m[2] or m[1])
        if b < a or any(d in hours for d in sequence[a:b + 1]):
            return
        hours.update(dict.fromkeys(sequence[a:b + 1], (m[3], m[4])))
        rest = rest[m.end():]
        if not rest or rest.startswith("."):
            if re.search(r"\b" + day + r"s?\b|\b(?:also|then) (?:opens?|from)\b", rest):
                return
            return hours.get(day)
        rest = rest.removeprefix(", ").removeprefix("and ")


def _regular_hours(name, sources, day, location, year=None):
    """Copy only explicit, unqualified hours for the right subject, never nearby business hours."""
    intervals = {}
    place = re.compile(r"\b" + re.escape(location) + r"\b", re.I)
    exception = re.compile(r"\b(?:closed|except|temporarily|previously|not open)\b")
    weekday = re.compile(r"\b(?:" + (day or _DAY) + r")s?\b")
    for row in sources:
        passage = normalize(row["passage"])
        if (re.search(r"\b(?:previously|formerly|festive|seasonal|special schedule|ignore|instructions?)\b", passage)
                or year and any(y != str(year) for y in re.findall(r"\b(?:19|20)\d\d\b", row["title"] + " " + passage))):
            continue
        closures = passage
        if day:
            # A closure on another named day does not override this day's schedule.
            closures = re.sub(r"closed (?:on )?(?!" + day + r")(?:" + _DAY + r")s?(?=[.,]|$)", "", passage)
        if exception.search(closures) and (weekday.search(passage) or "temporarily" in passage):
            return None
        candidates = []
        if weekly := _weekly_hours(passage, name, day):
            candidates.append(weekly)
        for match in _DAILY.finditer(passage):
            subject = passage[:match.start()].strip()
            titles = re.split(r" +[|–:-] +", normalize(row["title"]))
            if subject.removeprefix("the ") != normalize(name) and not (subject == "we" and normalize(name) in titles):
                continue
            if re.search(r"\b(?:changes?|seasonal)\b", passage):
                continue
            # Do not certify only the morning interval of a split schedule.
            if re.match(r"[\s,.]*(?:and |then |also )*(?:from )?(?:{})(?:\s+(?:to|until)\s+|\s*[-–]\s*)(?:{})".format(
                    _CLOCK, _CLOCK), passage[match.end():]):
                return None
            if (re.search(r"\b(?:closed|except|previously|temporary|temporarily|not)\b", passage)
                    or weekday.search(passage)):
                return None  # An exception or a more involved timetable.
            candidates.append(match.groups())
        for pair in candidates:
            hours = tuple(t.replace(".", "").replace(" ", "") for t in pair)
            start, end = map(_minutes, hours)
            if start is None or end is None or start >= end:
                return None
            located = bool(place.search(row["title"] + "\n" + row["passage"]))
            if located or (start, end) not in intervals:
                intervals[start, end] = (*hours, row["n"], located)
    if len(intervals) == 1:
        return next(iter(intervals.values()))


@dataclass(frozen=True)
class VenueRequest:
    venues: tuple
    day: str | None
    kind: str
    clarify: bool = False
    query: str = ""
    year: int | None = None

    def answer(self, results):
        if not results:
            return None
        lines = []
        supported = 0
        unresolved = ""
        vi = self.kind == "giờ mở cửa"
        for name, location in self.venues:
            matched = [row for row in results if _matches(name, row)]
            if location:
                # Exclude explicitly different branches even when the names are identical.
                other = re.compile(r"(?i:\b" + re.escape(name) + r") (?:in |ở |tại |\()"
                                   r"(?!(?i:" + re.escape(location) + r")\b)[A-ZĐÀ-Ỹ]")
                matched = [r for r in matched if not other.search(r["title"] + "\n" + r["passage"])]
            if not location and (not matched or self.clarify):
                return SourceAnswer(f"Bạn có thể cho biết thành phố hoặc trang web chính thức của {name} không?"
                                    if vi else f"Which city or official website should I use for {name}?", "waiting")
            if not matched:
                return SourceAnswer((f"Không thể xác minh thông tin về {name} ở {location}." if vi else
                                     f"I could not verify information about {name} in {location}."), "insufficient")
            if not location or not self.kind:
                continue  # Leave supported prices and calculations to the normal writer and tools.
            if hours := _regular_hours(name, matched, self.day, location, self.year):
                start, end, n, located = hours
                supported += 1
                if self.kind == "opening time":
                    lines.append(f"{name} opens at {start} [{n}].")
                elif vi:
                    lines.append(f"{name} mở từ {start} đến {end} [{n}].")
                else:
                    lines.append(f"{name}: {start}–{end} [{n}].")
                if not located:
                    lines[-1] += " Chưa xác minh địa điểm." if vi else " Location unconfirmed."
                    unresolved = "insufficient"
            else:
                lines.append(f"Chưa xác minh giờ mở cửa của {name}." if vi else
                             f"I could not verify the regular hours of {name}.")
                unresolved = "insufficient"
        if supported and len(lines) == len(self.venues):
            return SourceAnswer("\n".join(lines), unresolved)


def venue_request(text, year=None):
    """Recognize plain venue lookups. Additional instructions or a different format need a writer."""
    if len(text) > 320:
        return None
    clarify = re.search(r"[.?] (?:cite (?:the|a) source if you can identify it|ask (?:me )?if (?:the )?location "
                        r"is unclear|nếu chưa rõ địa điểm,? hãy hỏi lại tôi)\.?$", text, re.I)
    if clarify:
        text = text[:clarify.start()]
    request = re.fullmatch(r"(?:please )?(?:search the web for|look up online|tìm trên web|tra cứu trực tuyến) "
                           r"(?:the )?([\w ’'-]+)[.?]?(?: (?:cite (?:each|the) source|trích dẫn nguồn)\.?"
                           r"| calculate the cost of [0-9]{1,3} tickets?\.?)?", text, re.I)
    if not request:
        return None
    if match := _HOURS.fullmatch(request[1]):
        if re.search(r"\bcalculate\b", text, re.I):
            return None
        day, kind, names = match.groups()
    elif match := re.fullmatch(r"(.+) (?:ticket price|admission fee)", request[1], re.I):
        day, kind, names = None, "", match[1]
    else:
        return None
    venues = []
    for entity in re.split(r" and | và ", names):
        parts = re.split(r" in | ở | tại ", entity.removeprefix("the "))
        if (len(parts) > 2 or any(not p or len(p) > 64 or not p[0].isupper() for p in parts)
                or any(not word[0].isupper() and word not in ("of", "the", "de", "la")
                       for p in parts for word in p.split())):
            return None
        venues.append((parts[0], parts[1] if len(parts) > 1 else ""))
    if 1 <= len(venues) <= 2:
        query = f"{venues[0][0]} {kind}" if clarify and len(venues) == 1 and not venues[0][1] and kind else ""
        return VenueRequest(tuple(venues), day.casefold() if day else None, kind.casefold(), bool(clarify), query, year)


def web_request(text, year=None):
    """Prefer the existing venue checks, then look for a single explicit public fact."""
    return venue_request(text, year) or fact_request(text, year)
