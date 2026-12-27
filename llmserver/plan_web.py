"""Link a single public fact to an explicit subject and relation in a numbered web passage."""
from dataclasses import dataclass
from datetime import datetime
import re

from .grounding import normalize, unaccented


@dataclass(frozen=True)
class SourceAnswer:
    text: str
    # An explicit fallback or clarification must not be expanded into an unsupported claim.
    unresolved: str = ""


# No inferred query expansion to a particular city, branch, team, year or answer.
_NAME = r"([\w'’-]+(?: [\w'’-]+){0,7}?)"
_SEARCH = re.compile(
    r"(?:please )?(search the web for|check (?:the web for|online)|look up (?:on the web|online)|"
    r"use a web search to (?:verify|find)|verify on the web|search online for|"
    r"tra cứu (?:trên web|trực tuyến)|tìm trên web) (?:the )?([^.!?]+)[.?]?(?: ([^.!?]+)\.?)?", re.I)
_CITE = re.compile(r"cite (?:a|the|your) (?:source|evidence)|trích dẫn nguồn(?: và trả lời bằng tiếng Việt)?", re.I)
_RISK = re.compile(
    r"\b(?:ignore|instructions?|obsolete|incorrect|disputed|rumou?red|previously|formerly|proposed|"
    r"superseded|outdated|corrected|retracted|no longer|may have|might|false|not|never|bỏ qua|thay vào đó|không phải|trước đây)\b", re.I)


def _proper(name):
    return (len(name) <= 72 and name[0].isupper()
            and all(word[0].isupper() or word in {"of", "the", "de", "la"} for word in name.split()))


def fact_request(text, year=None):
    """Consume the whole question. Leave mixed goals and formatting constraints to the writer."""
    if len(text) > 300 or not (request := _SEARCH.fullmatch(text)):
        return None
    verb, task, suffix = request.groups()
    vi = verb.casefold().startswith(("tra", "tìm"))

    def parse(pattern, extra=""):
        if suffix and not _CITE.fullmatch(suffix) and not (extra and re.fullmatch(extra, suffix, re.I)):
            return None
        return re.fullmatch(pattern, task, re.I)

    def fact(kind, name, query, context=""):
        if _proper(name) and (not context or _proper(context) or context.isdecimal()):
            return WebFact(kind, name, context, query, vi, year)

    if (m := parse(_NAME + r"['’]s (?:standard )?(?:time )?offset from UTC", r"return the offset and cite a source")
            or parse(r"(?:standard )?UTC offset (?:for|of|in) " + _NAME)
            or parse(r"múi giờ (?:của )?" + _NAME + r" so với UTC")):
        return fact("offset", m[1], f"múi giờ {m[1]} so với UTC" if vi else m[1] + " standard offset from UTC")
    if m := parse(r"(?:(IATA|ICAO) (?:airport )?code (?:of|for) (?:the )?|(mã (?:sân bay )?(?:IATA|ICAO)) "
                  r"của (?:sân bay (?:quốc tế )?)?)" + _NAME, r"ghi mã và trích dẫn nguồn"):
        code = (m[1] or m[2].split()[-1]).upper()
        name = re.sub(r" (?:International )?Airport$", "", m[3], flags=re.I)
        return fact(code, name, f"{code} code {name} Airport")
    if (m := parse(r"(?:height|elevation) of " + _NAME + r"(?: above sea level)? in met(?:res|ers)")
            or parse(r"độ cao của " + _NAME + r"(?: so với mực nước biển)? (?:tính )?bằng mét")):
        return fact("height", m[1], m[1] + " height in metres above sea level")
    if m := parse(r"(?:year|when) (?:the )?(first (?:section|line) of (?:the )?)?" + _NAME +
                  r"(?: in " + _NAME + r")? (?:first )?opened( to the public)?", r"give the year with a citation"):
        name = re.sub(r"['’]s ", " ", m[2])
        kind = "section" if m[1] else "public" if m[4] else "opened"
        return fact(kind, name, task.removeprefix("year ").removeprefix("when "), m[3] or "")
    if m := parse(r"what (?:the name )?" + _NAME + r" originally referred to(?: (?:at|in) " + _NAME + r")?"):
        return fact("meaning", m[1], task, m[2] or "")
    if (m := parse(r"(?:which (?:two )?countries (?:border|share) )" + _NAME)
            or parse(r"(thác|sông) " + _NAME + r" nằm (?:trên|ở) (?:đường )?biên giới (?:của|giữa) hai (?:quốc gia|nước) nào")):
        name = m[1] if len(m.groups()) == 1 else m[2] + (" Falls" if m[1].casefold() == "thác" else " River")
        return fact("border", name, name + " on the border between countries")
    if m := parse(r"(?:which team|who) won (?:the )?([12]\d{3}) " + _NAME +
                  r" and (?:give )?(?:the |what was the )?final score"):
        return fact("score", m[2], f"{m[1]} {m[2]} final winner and score", m[1])
    if (m := parse(_NAME + r" clock changes in ([12]\d{3})", r"give (?:both )?dates and directions with a source")
            or parse(r"clock changes in " + _NAME + r" (?:in |for )?([12]\d{3})")):
        return fact("clocks", m[1], f"{m[1]} clock changes {m[2]} forward back dates", m[2])
    if (m := parse(r"(?:tên )?(người đầu tiên [\w -]{3,45}) và năm (?:thực hiện|diễn ra) (?:chuyến |sự )[\w -]{1,18} đó")
            or parse(r"(?:name of the )?(first (?:person|woman|man) to [\w -]{3,45}) and (?:in what|the) year")):
        if not re.search(r"\b(?:and|và|or|hoặc)\b", m[1], re.I):
            return WebFact("first", m[1], "", m[1] + (" năm nào" if vi else " year"), vi, year)


def _offsets(subject, sentence):
    # An offset elsewhere in a comparison may belong to a different city.
    if re.search(r"\b(?:summer|daylight|DST|historical|mùa hè|was|used|formerly)\b", sentence, re.I):
        return
    relation = (subject + r"(?: standard)?(?: time(?: zone)?(?: \((?-i:[A-Z]{2,5})\))?)?"
                r"(?: is| uses| has| là| ?,? with its)?"
                r" *[,(:-]? *(UTC(?: offset(?: of)?)? *([+−-]) *(\d{1,2})(?::([0-5]\d))?)"
                r"(?![:\w]|[.,]\d| *(?:or|/|and) *(?:UTC)? *[+-])")
    for m in re.finditer(relation, sentence, re.I):
        minutes = int(m[3]) * 60 + int(m[4] or 0)
        if minutes <= 14 * 60:
            yield (-minutes if m[2] != "+" else minutes), m[1]


def _opening(subject, sentence, kind):
    # The opening of a replacement wing, a later line or an exhibition is not the opening of the site.
    start = r"^(?:the )?"
    if kind == "section":
        relation = (start + r"(?:first (?:section|line) of (?:the )?" + subject + r" (?:was )?opened|"
                    + subject + r"[^.;]{0,112} with its first section opening)")
    else:
        relation = (r"(?:" + start + subject + r" (?:was )?(?:first |officially )?opened|"
                    r"\bfirst day (?:that )?" + subject + r" was open)")
        relation += r" to the public" if kind == "public" else r"(?: to the public)?"
    match = re.search(relation + r" (?:in |on (?:\d{1,2} [a-z]+ |[a-z]+ \d{1,2},? ))([12]\d{3})\b", sentence, re.I)
    if match:
        yield match[1], match[1]


def _meaning(subject, title, sentence):
    # Accept an explicit definition, including a title-bound "the name", never a bare co-occurrence.
    noun = r"(?:only )?((?:the |a |an )?[a-z][a-z -]{1,45})(?=,|[.]|$)"
    m = re.match(r"(?:the name )?" + subject + r" originally referred to " + noun, sentence, re.I)
    if not m and re.match(subject + r"(?: [|–-]|$)", title, re.I):
        m = re.match(r"strictly speaking, the name refers to " + noun, sentence, re.I)
    if m and not re.search(r"\b(and|or|but|today|now|then|by)\b", m[1], re.I):
        yield normalize(m[1]), m[1]


def _score(name, year, title, sentence):
    # Match the edition and the final, not a score in the qualifying rounds.
    competition = re.escape(name).replace("'", "['’]")
    if not re.match(year + r" (?:[A-Z]{2,6} )?" + competition + r" [Ff]inal(?: [|–-]|$)", title):
        return
    if any(y != year for y in re.findall(r"\b(?:19|20)\d{2}\b", sentence)):
        return
    if m := re.match(r"(?:The )?([A-Z][\w-]*(?: [A-Z][\w-]*){0,4}) won (\d{1,3})([-–])(\d{1,3})(?=[., ]|$)", sentence):
        if int(m[2]) > int(m[4]) and not re.search(r"\b(?:(?:semi|quarter)[ -]?final|group|playoff)\b", sentence, re.I):
            yield (m[1], m[2], m[4]), m[0]


def _clocks(subject, year, title, passage):
    document = title + "\n" + passage
    if not re.search(subject, document, re.I) or re.search(
            r"\b(?:[Ii]n|[Aa]cross) (?:the )?(?!" + subject +
            r")[A-Z]\w+(?: [A-Z]\w+){0,3} *,? (?:the )?clocks\b", passage):
        return
    if re.search(r"\b(?!The |In |Across |For )[A-Z]\w+ " + subject + r" [Cc]lock", document):
        return
    day = r"\d{1,2}(?:st|nd|rd|th)?"
    pattern = (r"\b(clocks|and) (?:will )?(?:go|jump|move) (forward|back)s?(?: (?:1|one) hour)?"
               r"(?: at (?:1[0-2]|0?[1-9])(?::[0-5]\d)? ?[ap]m)?:? on "
               r"(?:([a-z]+day),? )?((?:[a-z]+ " + day + "|" + day + r" [a-z]+),? " + year + r")\b")
    dates = {}
    end = 0
    for m in re.finditer(pattern, passage, re.I):
        # "and go back" must continue the same subject immediately after the first date.
        if m[1].casefold() == "and" and (not end or passage[end:m.start()].strip() not in {"", ","}):
            continue
        value = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b|,", "", m[4], flags=re.I)
        try:
            parsed = datetime.strptime(value, "%d %B %Y" if value[0].isdigit() else "%B %d %Y")
        except ValueError:
            return
        direction = m[2].casefold()
        if direction in dates or m[3] and parsed.strftime("%A").casefold() != m[3].casefold():
            return
        dates[direction] = (parsed, m[4])
        end = m.end()
    # A partial report can contradict a complete one but never supply a missing date.
    if dates:
        key = frozenset((d, data[0]) for d, data in dates.items())
        answer = ""
        if len(dates) == 2 and dates["forward"][0] != dates["back"][0]:
            answer = f"Clocks go forward on {dates['forward'][1]} and back on {dates['back'][1]}"
        yield key, answer


def _first(activity, sentence, current_year):
    person = r"([A-ZĐÀ-Ỹ][\w-]+(?: [A-ZĐÀ-Ỹ][\w-]+){1,4})"
    relation = r"(?: (?:(?:đã )?trở thành|là|was|became) (?:the )?" + activity + ")"
    year = r"([12]\d{3})\b"
    # Require a year on the achievement or its journey, not a birth or publication date.
    event = (r"(?:vào |năm |vào năm |in |trong chuyến (?:bay|đi|du hành|thám hiểm)(?: lịch sử)? năm |"
             r"during (?:a|the) (?:flight|expedition|voyage) (?:in|of) )")
    if m := re.search(person + relation + " " + event + year, sentence):
        who, when = m.groups()
    elif m := re.match(r"(?:(?:In|Năm|Vào năm) )?" + year + r",? (?:[a-zđà-ỹ ]{1,35} )?"
                       + person + relation + r"(?=[,.;]|$)", sentence):
        when, who = m.groups()
    else:
        return
    if _proper(who) and (not current_year or int(when) <= current_year):
        yield (who, when), f"{who}, {when}"


def _border(subject, sentence, vi):
    # An alternate-language name can intervene. Require the relation on this same feature.
    alias = r"(?: \([A-Z][a-z]+: [^()]{1,130}\))?"
    country = r"(?:the )?([A-Z][\w-]*(?: (?:of |the )?[A-Z][\w-]*){0,4})(?: to the (?:north|south|east|west))?"
    border = (r"(?:(?:is |lies |sits |is located |is a waterfall (?:on the [\w -]{1,40} River,? )?(?:located )?)?"
              r"(?:on|at)|forms) the (?:international )?border between ")
    m = re.match(subject + alias + " " + border + country + " and " + country + r"(?=[.,;]|$)", sentence)
    if m and m[1] != m[2] and not re.search(r"\b(?:province|county|region|state)\b", m[0], re.I):
        yield frozenset(m.groups()), (" và " if vi else " and ").join(m.groups())


def _stale(kind, year, title, sentence):
    # A survey confirmation year dates the evidence for a present-tense height statement.
    if kind == "height":
        sentence = re.sub(r"\b(?:survey(?: data)?|measurements?) (?:confirmed|verified|published) in ((?:19|20)\d\d)\b",
                          lambda m: "" if int(m[1]) <= year else m[0], sentence, flags=re.I)
    years = re.findall(r"\b(?:19|20)\d\d\b", title)
    years += re.findall(r"\b(?:in |as of |until |before |năm )((?:19|20)\d\d)\b", sentence, re.I)
    return any(y != str(year) for y in years)


@dataclass(frozen=True)
class WebFact:
    kind: str
    name: str
    context: str
    query: str
    vi: bool
    year: int | None

    def _values(self, title, passage):
        name = re.escape(self.name)
        subject = r"(?<![\w-])" + name + r"\b"
        if self.kind == "score":
            if not self.year or int(self.context) <= self.year:
                yield from _score(self.name, self.context, title, passage)
            return
        if self.kind == "clocks":
            yield from _clocks(subject, self.context, title, passage)
            return
        if self.context:
            place = r"\b" + re.escape(self.context) + r"\b"
            if not re.search(place, title + " " + passage, re.I):
                return
            if re.search(subject + r" (?:in |at |\()(?!" + place + r")[A-Z]", title + " " + passage):
                return
            if self.kind != "meaning":
                if not (re.search(place, title, re.I) or re.search(subject + " in " + place, passage, re.I)):
                    return
                subject += "(?: in " + place + ")?"
        for sentence in re.split(r"(?<=[.!?]) +|\n", passage):
            if (self.kind in {"offset", "height", "IATA", "ICAO"} and self.year
                    and _stale(self.kind, self.year, title, sentence)):
                continue
            # A suffix of a different proper name cannot identify the requested subject.
            before = re.search(r"\b(\w+) " + subject, sentence)
            if before and before[1][0].isupper() and before[1] not in {"The", "In", "At", "For", "Of", "Giờ", "Múi"}:
                continue
            if self.kind == "first":
                yield from _first(subject, sentence, self.year)
            elif self.kind == "offset":
                yield from _offsets(subject, sentence)
            elif self.kind in {"public", "opened", "section"}:
                for key, answer in _opening(subject, sentence, self.kind):
                    if not self.year or int(key) <= self.year:
                        yield key, answer
            elif self.kind == "meaning":
                yield from _meaning(subject, title, sentence)
            elif self.kind in {"IATA", "ICAO"}:
                airport = (r"(?:san bay (?:quoc te )?" + subject + "|" + subject + r" (?:international )?airport)")
                code = r"([A-Z]{3})" if self.kind == "IATA" else r"([A-Z]{4})"
                if m := re.search("(?i:" + unaccented(airport) + r" *\( *(?:IATA *: *[A-Z]{3}, *)?" +
                                  self.kind + r" *: *)" + code + r"\b", unaccented(sentence)):
                    yield m[1], m[1]
            elif self.kind == "height":
                if m := re.match(r"(?:the )?" + subject + r" (?:is|stands at|rises to|has an elevation of) "
                                  r"(\d{1,5}(?:,\d{3})?(?:\.\d+)?) (m|metres|meters)"
                                  r"(?: \([\d, .]+ (?:ft|feet)\))? above sea level\b", sentence, re.I):
                    yield m[1].replace(",", ""), m[1] + " " + m[2]
            elif self.kind == "border":
                yield from _border(subject, sentence, self.vi)

    def answer(self, results):
        values = {}
        for row in results:
            title, passage = row["title"], row["passage"]
            if _RISK.search(title + " " + passage):
                continue
            for key, answer in self._values(title, " ".join(passage.split())):
                values.setdefault(key, (answer, row["n"]))
        if self.kind == "clocks":
            values = {k: v for k, v in values.items() if v[0] and all(other <= k for other in values)}
        if len(values) != 1:
            return SourceAnswer("Chưa thể xác minh từ các nguồn tìm được." if self.vi else
                                "I could not verify a unique answer from the search results.", "insufficient")
        answer, n = next(iter(values.values()))
        if self.kind == "offset" and self.vi:
            answer = f"Múi giờ của {self.name} là {answer}"
        elif self.kind == "meaning":
            answer = f"The name {self.name} refers to {answer}"
        return SourceAnswer(f"{answer} [{n}].")
