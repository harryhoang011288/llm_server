"""Explicit output requirements shared by the public plan and the local reviewer."""
from dataclasses import dataclass
import json
import re


_NO_WEB = re.compile(r"\b(?:(?:do not|don['’]t|never) (?:search(?: the web| online)?|look up online|use the web)|"
                     r"no web(?: search)?|without (?:web(?: search)?|search(?:ing the web)?)|"
                     r"không (?:tìm(?: kiếm)?|tra cứu) (?:trên web|trực tuyến))\b", re.I)
_WEB = re.compile(r"\b(?:search the web|look up online|online research|tìm trên web|tra cứu trực tuyến)\b", re.I)


def web_intent(text):
    if _NO_WEB.search(text):
        return "excluded"
    return "required" if _WEB.search(text) else "allowed"


def routing_text(text):
    return _NO_WEB.sub(" ", text).casefold()


_JSON = re.compile(
    r"\b(?:json only|only (?:valid )?json|(?:return|give|output|produce|write|reply|respond) "
    r"(?:(?:in|with|as) )?(?:valid )?json(?=\s*(?:[.!?,:]|$|with\b|only\b))|"
    r"(?:chỉ (?:trả về |ghi |xuất )?|đúng |hợp lệ )json|json hợp lệ)\b", re.I)
_KEYS = re.compile(
    r"(?: only)?\s+(?:with|với) (?:the |các )?(?P<exact>only |exactly |single |duy nhất |chính xác )?"
    r"(?:the |these |following |các )?(?:keys?|fields?|khóa|trường):?\s+"
    r"(?P<spec>[^.?!\n]{1,360})(?:[.?!](?=\s|$)|\n|$)", re.I)
_FIELD = re.compile(
    r"""(["'`]?)([^\W\d][\w-]{0,39})\1(?:\s*\((string|integer|number|boolean|array|object|null|"""
    r"chuỗi|số nguyên|số|mảng|đối tượng)\))?", re.I)
_TYPES = {"string": (str,), "integer": (int,), "number": (int, float), "boolean": (bool,),
          "array": (list,), "object": (dict,), "null": (type(None),)}
_VI_TYPES = {"chuỗi": "string", "số nguyên": "integer", "số": "number", "mảng": "array", "đối tượng": "object"}
_BULLETS = re.compile(r"\b([1-9][0-9]?)\s+(?:bullet(?:s| points?)?|gạch đầu dòng)\b", re.I)
_SECTIONS = re.compile(r"\b(?:sections?|headings?|các mục|tiêu đề)\s*:\s*([^\n.!?]{1,220})(?=[\n.!?]|$)", re.I)
_PARTS = re.compile(r"(?m)^[ \t]*(?:[-*•+]|[0-9]{1,2}[.)])[ \t]+(\S[^\n]*)$")
_FENCE = re.compile(r"`{3}.*?(?:`{3}|\Z)", re.S)


def _fields(text, match):
    """Read a whole, simple field list or abstain. Never infer values from examples."""
    keys = _KEYS.match(text, match.end())
    if not keys:
        return (), False
    items = re.split(r"\s*,\s*(?:(?:and|và)\s+)?|\s+(?:and|và)\s+", keys["spec"].strip(), flags=re.I)
    if not 1 <= len(items) <= 12:
        return (), False
    fields = {}
    for item in items:
        field = _FIELD.fullmatch(item)
        if not field or field[2] in fields:
            return (), False
        kind = (field[3] or "").casefold()
        fields[field[2]] = _VI_TYPES.get(kind, kind)
    return tuple(fields.items()), bool(keys["exact"])


def _reject_constant(value):
    raise ValueError("Non-JSON number")


class _DuplicateKey(ValueError):
    pass


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise _DuplicateKey
    return obj


def strict_json(text):
    return json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_unique_object)


# Validate a bounded structural subset locally. Never resolve references, execute
# caller-supplied regular expressions or expand recursive/combinatorial schemas.
_STRUCTURAL = frozenset("title description type enum const properties required additionalProperties "
                        "minProperties maxProperties items minItems maxItems minLength maxLength "
                        "minimum maximum exclusiveMinimum exclusiveMaximum".split())


def _structural(schema, depth=0):
    if isinstance(schema, bool):
        return True
    if depth > 16 or not isinstance(schema, dict) or schema.keys() - _STRUCTURAL:
        return False
    properties = schema.get("properties", {})
    return (isinstance(properties, dict) and all(_structural(v, depth + 1) for v in properties.values())
            and all(_structural(schema[k], depth + 1) for k in ("items", "additionalProperties") if k in schema))


def format_validator(fmt):
    if not fmt or fmt.get("type") == "text":
        return None
    if fmt.get("type") == "json_object":
        return lambda obj: isinstance(obj, dict)
    schema = fmt.get("json_schema", {}).get("schema")
    try:
        if _structural(schema) and len(json.dumps(schema)) <= 16384:
            from jsonschema import Draft202012Validator, SchemaError
            try:
                Draft202012Validator.check_schema(schema)
            except SchemaError:
                return None
            return Draft202012Validator(schema).is_valid
    except (ImportError, RecursionError, ValueError):
        pass
    return None


@dataclass(frozen=True)
class Requirements:
    json_output: bool = False
    fields: tuple = ()
    exact: bool = False
    bullets: int = 0
    sections: tuple = ()
    parts: tuple = ()
    part_count: int = 0

    def json_issues(self, text):
        try:
            data = strict_json(text)
        except _DuplicateKey:
            return ["Use each JSON key only once per object."]
        except (ValueError, RecursionError):
            return ["The response is not valid JSON."]
        if not self.fields:
            return []
        if not isinstance(data, dict):
            return ["Return a JSON object with the requested fields."]
        issues = []
        for i, (name, kind) in enumerate(self.fields, 1):
            if name not in data:
                issues.append(f"Requested JSON field {i} is missing.")
            elif kind and type(data[name]) not in _TYPES[kind]:
                issues.append(f"Requested JSON field {i} must have type {kind}.")
        if self.exact and data.keys() - dict(self.fields).keys():
            issues.append("Remove unrequested JSON fields.")
        return issues

    def issues(self, text):
        if self.json_output:
            return self.json_issues(text)
        notes = []
        if self.bullets or self.sections:
            text = _FENCE.sub("", text)
        if self.bullets:
            count = len(re.findall(r"(?m)^[ \t]*[-*•+][ \t]+\S", text))
            if count != self.bullets:
                notes.append(f"Use exactly {self.bullets} bullet point" + ("s." if self.bullets > 1 else "."))
        if self.sections:
            # Accept plain, numbered and Markdown headings and short inline sections.
            lines = [re.sub(r"^(?:\d+[.)]|[-•+])\s+", "", line.strip(" *#_\t")).strip(" *_").casefold()
                     for line in text.splitlines()]
            for i, label in enumerate(self.sections, 1):
                if not any(line == label or line.partition(":")[0].rstrip(" *_") == label for line in lines):
                    notes.append(f"Requested section {i} is missing.")
        return notes


def set_bullets(text, count):
    """Replace the one explicit count, leaving examples in code fences alone."""
    if not count or not requirements(text).bullets:
        return text
    spans = [m.span() for m in _FENCE.finditer(text)]
    for match in _BULLETS.finditer(text):
        if not any(a <= match.start() < b for a, b in spans):
            return text[:match.start(1)] + str(count) + text[match.end(1):]
    return text


def requirements(prompt):
    text = _FENCE.sub("", prompt.rsplit("</file>", 1)[-1])
    rows = tuple(_PARTS.findall(text))
    if rows and re.search(r"\b(?:choose|pick|select|chọn) (?:only |just |đúng )?(?:one|một|1)\b", text, re.I):
        rows = ()
    # Keep long lists on Deep without running partial coverage checks or renumbering the parts.
    parts = rows if 2 <= len(rows) <= 12 and all(len(r) <= 150 for r in rows) else ()
    match = _JSON.search(text)
    if match:
        fields, exact = _fields(text, match)
        return Requirements(True, fields, exact, parts=parts, part_count=len(rows))
    sections = ()
    headings = _SECTIONS.search(text)
    if headings:
        labels = tuple(s.strip(" *#_\t") for s in re.split(
            r"[,;]\s*(?:(?:and|và)\s+)?|\s+(?:and|và)\s+", headings[1].casefold()))
        if 2 <= len(labels) <= 8 and all(labels):
            sections = labels
    counts = list(_BULLETS.finditer(text))
    bullets = 0
    if len(counts) == 1:
        m = counts[0]
        # A range, minimum, maximum or per-section count is not an exact total.
        if not (re.search(r"(?:\d\s*(?:[-–]|to|đến)|\b(?:at least|at most|up to|no more than|about|"
                          r"tối đa|ít nhất|khoảng))\s*$", text[:m.start()], re.I)
                or re.match(r"\s+(?:per|each|for each|mỗi|cho mỗi)\b", text[m.end():], re.I)):
            bullets = int(m[1])
    return Requirements(bullets=bullets, sections=sections, parts=parts, part_count=len(rows))
