"""Wikipedia's own notation -> plain text, with the figures of the box beside an article, which its sentences often don't say.

It is made for searching, not for showing: tables become lines, and what only looks nice or proves something (pictures, references,
navigation) is left out."""
import html
import re

MOST = 60_000       # characters of an article
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_GONE = "ref gallery timeline score imagemap math chem templatestyles graph mapframe maplink hiero section references categorytree inputbox indicator".split()
_OPENS, _CLOSES = re.compile(rf"<({'|'.join(_GONE)})\b[^<>]*>", re.I), {name: re.compile(rf"</{name}\s*>", re.I) for name in _GONE}
_BREAK = re.compile(r"<(?:br|hr|p|/p|div|/div|li|tr|/tr|center|/center|blockquote|/blockquote)\b[^<>]*>", re.I)
_TAG = re.compile(r"</?[a-zA-Z][^<>]*>")
_TEMPLATE = re.compile(r"\{\{([^{}]*)\}\}")
_PARAMETER = re.compile(r"\{\{\{[^{}|]*\|?([^{}]*)\}\}\}")
_MAGIC = re.compile(r"__[A-Z]{3,}__")
_INNER_LINK = re.compile(r"\[\[([^\[\]|]*)(?:\|([^\[\]]*))?\]\]")
_OUTER_LINK = re.compile(r"\[(?:https?:|ftp:|mailto:)?//[^\s\]]*(?: ([^\]]*))?\]")
_PLACE = re.compile(r"^\s*:?\s*(?:file|image|media|category|tập tin|tập_tin|hình|thể loại|fichier|datei|archivo|catégorie|kategorie|categoría|"
                    r"[a-z]{2,3}(?:-[a-z]+)?)\s*:(?! )", re.I)
_HEADING = re.compile(r"^\s*(={2,6})\s*(.*?)\s*\1\s*$")
# From here on an article only proves or points elsewhere.
_END = {"references", "notes", "external links", "see also", "further reading", "sources", "bibliography", "citations", "footnotes", "notes and references",
        "other websites", "related pages", "more reading",
        "tham khảo", "chú thích", "liên kết ngoài", "xem thêm", "đọc thêm", "ghi chú", "nguồn", "nguồn tham khảo", "tài liệu tham khảo", "thư mục", "chú giải"}
_BOX = re.compile(r"^(?:infobox|info ?box|hộp thông tin|thông tin|bảng thông tin|tóm tắt|taxobox|speciesbox|automatic taxobox|bảng phân loại|chembox|drugbox|"
                  r"geobox|starbox|planetbox|elementbox|weather box|tiểu sử|nhân vật|quốc gia|đơn vị hành chính)|\binfobox\b", re.I)
_LOOKS = re.compile(r"image|logo|flag|map|caption|colou?r|width|size|style|alt\b|align|footnote|signature|seal|coat|pushpin|file|audio|url|website|^(?:lat|long)[a-z]?\b|\brank$|\bref\b|\bchange$|"
                    r"hình|ảnh|cờ|bản đồ|chú thích|màu|rộng|chữ ký|quốc huy|huy hiệu|trang web|^\d+$", re.I)
_PICTURE = re.compile(r"\.(?:svg|png|jpe?g|gif|ogg|webm|tiff?)\b", re.I)
_WORDS_IN_ONE = re.compile(r"(?<=[a-z])(?=[A-Z])")
_FIRST = {"lang", "nowrap", "nobr", "small", "smaller", "big", "larger", "large", "nbsp", "val", "formatnum", "abbr", "circa", "c.", "ca.", "currency", "transl", "transliteration", "langx",
          "flag", "flagicon", "flagcountry", "flagu", "quote", "cquote", "blockquote", "italic", "bold", "native name", "convert", "cvt", "chuyển", "đổi", "vnd", "increase", "decrease",
          "steady", "sub", "sup", "main", "ill", "interlanguage link", "liên kết đa ngôn ngữ", "tooltip", "chem", "chem2", "ce", "mvar", "math", "angbr", "unbulleted", "coord missing",
          "center", "left", "right", "nihongo", "zh", "vie", "viet", "nôm", "ruby", "us$", "usd", "eur", "gbp", "inr", "to usd", "fact", "sort", "sortname", "hs", "ntsh", "nts", "dts"}
_LISTS = {"ubl", "ublist", "unbulleted list", "plainlist", "flatlist", "hlist", "collapsible list", "bulleted list", "danh sách không dấu đầu dòng"}
_DATES = {"birth date", "birth date and age", "birth-date and age", "death date", "death date and age", "start date", "end date", "start date and age", "film date", "date", "dts",
          "birth year and age", "ngày sinh", "ngày sinh và tuổi", "ngày mất", "ngày mất và tuổi", "ngày bắt đầu", "ngày kết thúc", "bda", "dda", "launch date"}

_DASHES = {**dict.fromkeys(("snd", "sndash", "spnd", "spndash", "spaced ndash", "spaced en dash"), " – "), **dict.fromkeys(("ndash", "en dash", "nd"), "–"),
           **dict.fromkeys(("mdash", "em dash", "emdash"), "—"), "spaced mdash": " — ", "·": " · ", "dot": " · ", "middot": " · ", "bullet": " · "}


def _without(text):
    """The text without the elements whose content isn't said."""
    out, at, open_ended = [], 0, set()
    for m in _OPENS.finditer(text):
        name, end = m[1].lower(), m.end()
        if m.start() < at or name in open_ended:
            continue
        if not m[0].endswith("/>"):
            closing = _CLOSES[name].search(text, end)
            if not closing:
                open_ended.add(name)
                continue
            end = closing.end()
        out.append(text[at:m.start()])
        at = end
    return "".join(out) + text[at:]


def _named(parts):
    return [p for p in parts if "=" in p.partition("[")[0]], [p for p in parts if "=" not in p.partition("[")[0]]


def _template(match, boxes):
    parts = match[1].split("|")
    name = " ".join(parts[0].replace("_", " ").split()).casefold()
    if ":" in name and name.partition(":")[0] in ("formatnum", "lc", "uc", "lcfirst", "ucfirst", "#tag"):
        return parts[0].partition(":")[2] if name[0] != "#" else ""
    named, bare = _named(parts[1:])
    bare = [p.strip() for p in bare if p.strip()]
    if _BOX.search(name) and len(named) > 1:
        for part in named:
            key, _, value = part.partition("=")
            key, value = _WORDS_IN_ONE.sub(" ", key.strip().replace("_", " ")), value.strip()
            if value and not _LOOKS.search(key) and len(value) < 600 and not _PICTURE.search(value):
                boxes.append(f"{key}: {re.sub(chr(10) + '[*# ]*', ', ', value)}")
        return ""
    if name in _DATES:
        numbers = [p for p in bare if re.fullmatch(r"\d{1,4}", p)][:3]
        return "-".join(n.zfill(2) for n in numbers) or (bare[0] if bare else "")
    if name in _DASHES:
        return _DASHES[name]
    if name in _LISTS:
        return ", ".join(re.sub(r"\s*\n\s*[*#]?\s*", ", ", p).strip(", ") for p in bare)
    if name in ("convert", "cvt", "chuyển", "đổi") and len(bare) > 1:
        if bare[1] in ("-", "–", "to", "and", "x", "×", "by") and len(bare) > 3:
            return f"{bare[0]}{bare[1] if bare[1] in '-–' else ' ' + bare[1] + ' '}{bare[2]} {bare[3]}"
        return f"{bare[0]} {bare[1]}"
    if name in ("frac", "sfrac", "fraction") and bare:
        return "/".join(bare[-2:]) if len(bare) < 3 else f"{bare[0]} {bare[1]}/{bare[2]}"
    if name in ("as of", "tính đến", "asof"):
        return ("As of " if name[0] == "a" else "tính đến ") + "-".join(bare)
    if name in ("lang", "langx", "transl", "transliteration", "native name", "zh") and bare:
        return bare[-1]
    if name in _FIRST or name.startswith(("lang-", "lang ")):
        return bare[0] if bare else ""
    return ""


def _link(match):
    target, text = match[1], match[2]
    if _PLACE.match(target):
        return ""
    return (text.rsplit("|", 1)[-1] if text else target.strip().lstrip(":").replace("_", " ")).strip("\n")


def _table(lines):
    """The rows of a table as lines of their cells."""
    out, row = [], []
    for line in lines:
        line = line.strip()
        if line.startswith(("{|", "|}", "|-", "|+")):
            if row:
                out.append(" | ".join(row))
                row = []
            if line.startswith("|+") and line[2:].strip():
                out.append(line[2:].rpartition("|")[2].strip())
        elif line[:1] in "|!" and line:
            for cell in re.split(r"\|\||!!" if line[0] == "!" else r"\|\|", line[1:]):
                before, bar, value = cell.partition("|")
                value = (value if bar and "=" in before else cell).strip()
                if value:
                    row.append(value)
        elif line and row:
            more = line.lstrip("*# ").split("||")
            row[-1] += " " + more[0].strip()
            row += [m.strip() for m in more[1:] if m.strip()]
    if row:
        out.append(" | ".join(row))
    return out


def plain(text: str):
    """The text of an article for the index, and how many characters of it aren't figures of a box."""
    text = _COMMENT.sub("", text[:600_000])
    text = _without(text)
    text = _BREAK.sub("\n", text)
    text = _TAG.sub("", text).replace("&nbsp;", " ")
    boxes = []
    for _ in range(25):     # from the inside out
        text = _PARAMETER.sub(r"\1", text)
        text, links = _INNER_LINK.subn(_link, text)
        text, found = _TEMPLATE.subn(lambda m: _template(m, boxes), text)
        if not found and not links:
            break
    text = _OUTER_LINK.sub(lambda m: m[1] or "", _MAGIC.sub("", text)).replace("'''", "").replace("''", "")
    out, table, size, figures = [], None, 0, []
    for line in html.unescape(text).replace("\xa0", " ").split("\n"):
        start = line.lstrip()
        if start.startswith("{|"):
            if table is None:
                table = []
            table.append(line)
            continue
        if table is not None:
            table.append(line)
            if not start.startswith("|}"):
                if len(table) < 5000:
                    continue
            new, table = _table(table), None
        elif heading := _HEADING.match(line):
            if heading[2].casefold().strip(" :'") in _END:
                break
            new = ["", heading[2]]
        else:
            line = " ".join(line.lstrip("*#:; ").split())
            if not line or re.fullmatch(r"[\W_]*", line) or line.startswith(("{{", "}}", "|", "[[")):
                continue
            new = [line]
        if boxes and new and len(new[0]) > 60:      # the first sentence says what it is about. The figures of the box come next
            figures, boxes = [" ".join(_TAG.sub("", html.unescape(b)).replace("''", "").split()) for b in boxes[:80]], []
            new = [new[0], *figures, *new[1:]]
        out += new
        size += sum(len(x) + 1 for x in new)
        if size > MOST:
            break
    said = size - sum(len(x) + 1 for x in figures)
    text = "\n".join(out)
    # What stood in the brackets behind a name was often only for the eye or the ear.
    text = re.sub(r"\((?:[\s,;:]|or|and|hay|và)*\)", "", re.sub(r"[\s,;:]+\)", ")", re.sub(r"\([\s,;:]+", "(", text)))
    return re.sub(r" +([,.;:)])", r"\1", re.sub(r"[ \t]{2,}", " ", re.sub(r"\n{3,}", "\n\n", text))).strip()[:MOST], said
