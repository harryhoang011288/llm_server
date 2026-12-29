"""The text of a Word file as its reader sees it: tables in their place, and the numbers that Word adds.
python-docx leaves these out, and also what is in form fields, tracked insertions and text boxes."""
import re

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MARKS = {W + "tab": "\t", W + "br": "\n", W + "cr": "\n", W + "noBreakHyphen": "-"}
# Deleted or moved away with tracked changes, formatting, and the copy of a text box for old versions of Word.
FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
SKIPPED = {W + "del", W + "moveFrom", W + "pPr", W + "rPr", FALLBACK}


def word_text(document):
    return "\n\n".join(texts(document.element.body, Numbers(document)))


def texts(node, numbers):
    for _, part in parts(node, numbers):
        text = part if isinstance(part, str) else "\n".join(filter(None, (" | ".join(r).rstrip(" |") for r in part)))
        if text.strip():
            yield text


def parts(node, numbers):
    """Each paragraph with its text and each table with its rows (texts of the cells), in their order."""
    for child in node:
        if child.tag == W + "p":
            boxes = []
            label, text = numbers(child), "".join(text for _, text in pieces(child, boxes))
            yield child, (label + text).rstrip() if text.strip() or label.strip(" -") else ""
            for box in boxes:
                yield from parts(box, numbers)
        elif child.tag == W + "tbl":
            yield child, list(table_rows(child, numbers))
        elif child.tag not in SKIPPED and value(child, "sdtPr/docPartObj/docPartGallery") != "Table of Contents":
            yield from parts(child, numbers)


def all_paragraphs(document):
    """The paragraph elements of the whole file, also in headers, footers, text boxes and form fields."""
    more = dict.fromkeys(r.target_part for r in document.part.rels.values()
                         if not r.is_external and r.reltype.endswith(("/header", "/footer")))
    for root in (document.element.body, *(part.element for part in more)):
        yield from root.iter(W + "p")


def paragraph_text(paragraph):
    """The text of one paragraph element, without its number."""
    return "".join(text for _, text in pieces(paragraph, []))


def pieces(node, boxes):
    """(element, its text) in their order. `boxes` collects the text boxes: they have paragraphs of their own."""
    for child in node:
        if child.tag == W + "t":
            yield child, child.text or ""
        elif child.tag in MARKS:
            yield child, MARKS[child.tag]
        elif child.tag == W + "txbxContent":
            boxes.append(child)
        elif child.tag not in SKIPPED:
            yield from pieces(child, boxes)


def table_rows(node, numbers):
    """A cell over several columns stands in the first one, a cell over several rows in each of them."""
    above = {}
    for row in inside(node, "tr"):
        if row.find(f"{W}trPr/{W}del") is not None:
            continue
        cells = []
        for cell in inside(row, "tc"):
            column, properties = len(cells), cell.find(W + "tcPr")
            if find(properties, "vMerge") is None or value(properties, "vMerge") == "restart":
                above[column] = "\n".join(texts(cell, numbers)).strip()
            cells.append(above.get(column, ""))
            cells += [""] * (min(number(value(properties, "gridSpan"), 1), 63) - 1)
        yield cells


def inside(node, name):
    """The rows of a table or the cells of a row. Form fields can surround them."""
    for child in node:
        if child.tag == W + name:
            yield child
        elif child.tag in (W + "sdt", W + "sdtContent", W + "customXml", W + "ins"):
            yield from inside(child, name)


def find(node, path):
    return None if node is None else node.find("/".join(W + name for name in path.split("/")))


def value(node, path):
    found = find(node, path)
    return None if found is None else found.get(W + "val")


def number(text, default):
    return int(text) if text and text.isdecimal() else default


class Numbers:
    """What Word writes before a paragraph, such as "Điều 5. ", "1.2 " or "a) ". Call it for each one in order."""

    def __init__(self, document):
        self.styles = {s.get(W + "styleId"): s for s in document.styles.element.findall(W + "style")}
        self.lists, self.now, self.started = {}, {}, set()
        root = next((getattr(r.target_part, "element", None) for r in document.part.rels.values()
                     if not r.is_external and r.reltype.endswith("/numbering")), None)
        if root is None:
            return
        kinds = {a.get(W + "abstractNumId"): a for a in root.findall(W + "abstractNum")}
        named = {value(a, "styleLink"): a for a in kinds.values()}
        for num in root.findall(W + "num"):
            kind = value(num, "abstractNumId")
            if kind not in kinds:
                continue
            source = named.get(value(kinds[kind], "numStyleLink") or 0, kinds[kind])
            levels = {x.get(W + "ilvl"): x for x in source.findall(W + "lvl")}
            starts = {}
            for change in num.findall(W + "lvlOverride"):
                levels.update((x.get(W + "ilvl"), x) for x in change.findall(W + "lvl"))
                if value(change, "startOverride"):
                    starts[change.get(W + "ilvl")] = value(change, "startOverride")
            self.lists[num.get(W + "numId")] = kind, {number(i, 0): x for i, x in levels.items()}, starts

    def __call__(self, paragraph):
        name, level = value(paragraph, "pPr/numPr/numId"), value(paragraph, "pPr/numPr/ilvl")
        style, seen = value(paragraph, "pPr/pStyle"), set()
        while name is None and style in self.styles and style not in seen:
            seen.add(style)
            name = value(self.styles[style], "pPr/numPr/numId")
            if name in self.lists and level is None:
                level = next((str(i) for i, x in self.lists[name][1].items() if value(x, "pStyle") == style),
                             value(self.styles[style], "pPr/numPr/ilvl"))
            style = value(self.styles[style], "basedOn")
        if name not in self.lists:
            return ""
        kind, levels, starts = self.lists[name]
        level = number(level, 0)
        if level not in levels:
            return ""
        now = self.now.setdefault(kind, {})  # lists of the same kind go on counting

        def start(i):
            return number(starts.get(str(i)) or value(levels.get(i), "start"), 1)
        if name not in self.started:
            self.started.add(name)
            for i in starts:
                now.pop(number(i, 0), None)
        now[level] = now[level] + 1 if level in now else start(level)
        # "Điều 5" can go on in the next "Chương": lvlRestart names the levels that start this one again.
        for deeper in [i for i in now if level < min(i, number(value(levels.get(i), "lvlRestart"), i))]:
            del now[deeper]
        if value(levels[level], "numFmt") == "bullet":
            return "- "

        def written(match):
            i = int(match[1]) - 1
            style = "decimal" if find(levels[level], "isLgl") is not None else value(levels.get(i), "numFmt")
            return spelled(now.get(i, start(i)), style)
        label = re.sub("%([1-9])", written, value(levels[level], "lvlText") or "").strip()
        return label + " " if label else ""


def spelled(n, style):
    if style in ("lowerLetter", "upperLetter") and n > 0:
        text = chr(97 + (n - 1) % 26) * min((n - 1) // 26 + 1, 9)
    elif style in ("lowerRoman", "upperRoman") and 0 < n < 4000:
        text = ""
        for size, sign in ((1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"),
                           (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")):
            text += sign * (n // size)
            n %= size
    elif style == "none":
        return ""
    else:
        return f"{n:02}" if style == "decimalZero" else str(n)
    return text.upper() if style.startswith("upper") else text
