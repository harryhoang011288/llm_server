"""Bounded slide reading, editing and master/layout transfer."""
import datetime as dt
import io
import re
from contextlib import suppress
from pathlib import PurePosixPath
from typing import Annotated
from xml.etree import ElementTree

from pydantic import Field

from llmserver.office_base import check, equal, require, tool
from ._fields import Body, FileId
from ._tables import data_rows, reader
from ._xlsx import package

_DRAWING = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def presentation(raw):
    from pptx import Presentation
    package(raw)
    deck = Presentation(io.BytesIO(raw))
    require(len(deck.slides) <= 300, "Use a deck of at most 300 slides.")
    return deck


def load(store, file_id):
    return presentation(store.read(file_id, {"pptx"}))


def save(store, deck, filename):
    buf = io.BytesIO()
    deck.save(buf)
    presentation(buf.getvalue())
    return store.save(filename, "pptx", buf.getvalue())


def slide_at(deck, slide):
    require(1 <= slide <= len(deck.slides), f"Choose a slide between 1 and {len(deck.slides)}.")
    return deck.slides[slide-1]


def chart_text(chart):
    """The title and the numbers of a chart, one line for each category."""
    if chart.has_title and chart.chart_title.has_text_frame:
        yield chart.chart_title.text_frame.text
    for plot in chart.plots:
        series, across = list(plot.series), plot._element.xpath("(.//c:ser)[1]/c:xVal//c:v")
        names = [v.text for v in across] if across else [str(c) for c in plot.categories]
        if any("y" in f.text.lower() for f in plot._element.xpath("(.//c:ser)[1]/c:cat//c:formatCode")):
            names = [str((dt.datetime(1899, 12, 30) + dt.timedelta(days=float(n))).date()) for n in names]
        yield " | ".join(["", *(s.name for s in series)]).strip()
        values = [list(s.values) for s in series]
        for i in range(min(max(map(len, [names, *values])), 200)):
            yield " | ".join([names[i] if i < len(names) else str(i+1), *("" if i >= len(v) or v[i] is None else f"{v[i]:.15g}" for v in values)])


def diagram_text(shape):
    """The texts of a SmartArt drawing. They are in a part of their own."""
    for ids in shape._element.xpath(".//*[local-name()='relIds']"):
        part = shape.part.related_part(ids.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}dm"))
        for paragraph in ElementTree.fromstring(part.blob).iter(f"{_DRAWING}p"):
            yield "".join(t.text or "" for t in paragraph.iter(f"{_DRAWING}t"))


def shape_text(shapes):
    for shape in shapes:
        if shape.has_text_frame:
            yield shape.text
        elif shape.has_table:
            for row in shape.table.rows:
                yield " | ".join(c.text for c in row.cells)
        elif hasattr(shape, "shapes"):
            yield from shape_text(shape.shapes)
        else:
            with suppress(AttributeError, KeyError, TypeError, ValueError, ElementTree.ParseError):     # a chart of a kind that python-pptx doesn't know
                yield from filter(None, list(chart_text(shape.chart) if shape.has_chart else diagram_text(shape)))


def slide_data(slide):
    notes = slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
    return {"text": "\n".join(shape_text(slide.shapes)), "notes": notes.text if notes else ""}


@tool
def ppt_read(store, file_id: FileId, slide: int = 1, count: int = 1):
    """Read slide text, tables and speaker notes for 1–10 slides starting at slide (1-based)."""
    deck = load(store, file_id)
    slide_at(deck, slide)
    require(1 <= count <= 10, "Read 1–10 slides at a time.")
    return {"total": len(deck.slides), "slides": [
        {"slide": n, **slide_data(deck.slides[n-1])} for n in range(slide, min(slide+count, len(deck.slides)+1))]}


def overwrite(frame, value):
    paragraphs = frame.paragraphs
    lines = value.splitlines()
    for i, text in enumerate(lines):
        p = paragraphs[i] if i < len(paragraphs) else frame.add_paragraph()
        if p.runs:
            p.runs[0].text = text
            for run in p.runs[1:]:
                run.text = ""
        else:
            p.text = text
    for p in paragraphs[len(lines):]:
        p.clear()


def body_placeholder(page):
    from pptx.enum.shapes import PP_PLACEHOLDER as PH
    targets = [s for s in page.placeholders if s.has_text_frame
               and s.placeholder_format.type in (PH.BODY, PH.OBJECT, PH.SUBTITLE)]
    require(len(targets) == 1, "Choose a slide with a single body placeholder.")
    return targets[0]


@tool(writes=True)
def ppt_edit_slide(store, file_id: FileId, slide: int, title: str = "", body: str = "",
                   filename: str = "Edited.pptx", notes: str = "", move_to: int = 0, delete: Annotated[list[int], Field(max_length=100)] | None = None):
    """Edit title or body, optionally notes, or move the slide to a 1-based final position. `delete`: slides to take out instead, -1 for the last."""
    deck = load(store, file_id)
    if delete:
        require(not (title or body or notes or move_to), "Delete slides without another change.")
        for n in sorted(deleted(len(deck.slides), delete), reverse=True):
            _delete_slide(deck, n)
        return save(store, deck, filename)
    page = slide_at(deck, slide)
    require(title.strip() or body.strip() or move_to, "Supply a title, body or destination. Use notes mode for notes alone.")
    require(all(not s or s.strip() for s in (title, body, notes)), "Use nonblank slide text.")
    if title:
        require(page.shapes.title is not None, "Slide has no title placeholder.")
        overwrite(page.shapes.title.text_frame, title)
    if body:
        overwrite(body_placeholder(page).text_frame, body)
    if notes:
        set_notes(page, notes)
    if move_to:
        slide_at(deck, move_to)
        # Keep slide IDs and relationships intact, including speaker notes and linked shapes.
        require(not deck._element.xpath(".//*[local-name()='sectionLst']"), "Move slides in a deck without sections.")
        order = deck.slides._sldIdLst
        item = order[slide-1]
        order.remove(item)
        order.insert(move_to-1, item)
    return save(store, deck, filename)


def deleted(count, numbers):
    """The slides to delete, from 1."""
    found = {n + count + 1 if n < 0 else n for n in numbers}
    require(all(1 <= n <= count for n in found), f"Choose slides from 1 to {count}.")
    require(len(found) < count, "This would delete every slide.")
    return found


def _delete_slide(deck, number):
    item = deck.slides._sldIdLst[number-1]
    # A section and a custom show list their slides, too. PowerPoint would repair a file that names one that is gone.
    for entry in deck._element.xpath(f".//*[local-name()='sldId' and @id='{item.id}']|.//*[local-name()='custShow']//*[local-name()='sld' and @*[local-name()='id']='{item.rId}']"):
        entry.getparent().remove(entry)
    deck.part.drop_rel(item.rId)


def set_notes(page, notes):
    frame = page.notes_slide.notes_text_frame
    require(frame is not None, "Slide has no notes placeholder.")
    frame.text = notes


@tool(writes=True)
def ppt_speaker_notes(store, file_id: FileId, slide: int, notes: Body, filename: str = "Notes.pptx"):
    """Set the speaker notes of a 1-based slide in a PowerPoint copy."""
    deck = load(store, file_id)
    set_notes(slide_at(deck, slide), notes)
    return save(store, deck, filename)


def chart_values(store, file_id):
    """Keep only the two displayed fields. Never embed the original file or active content."""
    headers, rows, _ = data_rows(store, file_id)
    require(len(headers) == 2 and 1 <= len(rows) <= 20, "Use one label and one value column with 1–20 data rows.")
    labels = [str(row[0]) if row[0] is not None else "" for row in rows]
    # python-pptx uses XlsxWriter's write(), which infers formulas and hyperlinks from strings.
    require(all(v.strip() and len(v) <= 80 and not re.match(r"\s*(?:=|\{=|[a-z]+:)", v, re.I)
                and not re.search(r"[\x00-\x1f]", v) for v in [headers[1], *labels]),
            "Choose short plain-text labels without formulas or links.")
    read, note = reader(headers, rows, headers[1])
    values = [read(row[1]) for row in rows]
    require(not note and all(v is not None and len(v.normalize().as_tuple().digits) <= 15 for v in values),
            "Use unambiguous numeric amounts of at most 15 significant figures.")
    return headers[1], labels, [float(v) for v in values]


def verify_native_chart(shape, store, file_id):
    """Check the chart cache and its independently editable workbook after serialization."""
    from openpyxl import load_workbook
    name, labels, values = chart_values(store, file_id)
    chart = shape.chart
    check(len(chart.series) == 1 and chart.series[0].name == name and
          [c.label for c in chart.plots[0].categories] == labels and
          len(chart.series[0].values) == len(values) and
          all(equal(v, n) for v, n in zip(values, chart.series[0].values)), "native chart data")
    data = chart.part.chart_workbook.xlsx_part.blob
    parts = package(data)
    check(not any(b"External" in part for key, part in parts.items() if key.endswith(".rels")), "chart links")
    book = load_workbook(io.BytesIO(data), read_only=True, keep_links=False)
    try:
        sheet = book.active
        check(len(book.worksheets) == 1 and sheet.max_column == 2 and sheet.max_row == len(labels)+1,
              "embedded data dimensions")
        expected = [(None, name), *zip(labels, values)]
        check(all(equal(value, cell.value) and cell.data_type != "f" for row, pair in zip(sheet.rows, expected, strict=True)
                  for cell, value in zip(row, pair)), "embedded chart data")
    finally:
        book.close()


@tool(writes=True)
def ppt_insert_chart(store, file_id: FileId, chart_file_id: FileId, slide: int, filename: str = "Chart.pptx"):
    """Add a PNG, or a native column chart from a two-column table, to a blank or title-only slide."""
    from PIL import Image
    deck = load(store, file_id)
    page = slide_at(deck, slide)
    title = page.shapes.title
    top = title.top + title.height if title is not None else 0
    require(0 <= top < deck.slide_height and all(
        s == title or (s.is_placeholder and s.has_text_frame and not s.text.strip()) for s in page.shapes),
        "Use a blank or title-only slide to avoid obscuring content.")
    if PurePosixPath(store.get(chart_file_id)["name"]).suffix.lower() in {".csv", ".tsv", ".xlsx"}:
        from pptx.chart.data import CategoryChartData
        from pptx.enum.chart import XL_CHART_TYPE
        name, labels, values = chart_values(store, chart_file_id)
        data = CategoryChartData()
        data.categories = labels
        data.add_series(name, values)
        margin = deck.slide_width // 25
        height = deck.slide_height - top - 2*margin
        require(height > margin, "Slide has no room for a chart.")
        page.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, margin, top+margin, deck.slide_width - 2*margin,
                              height, data)
        return save(store, deck, filename)
    raw = store.read(chart_file_id, {"png"})
    with Image.open(io.BytesIO(raw)) as image:
        require(image.format == "PNG" and image.width * image.height <= 12000000, "Choose a small PNG chart.")
        w, h = image.size
        image.verify()
    scale = .92 * min(deck.slide_width/w, (deck.slide_height-top)/h)
    require(scale > 0, "Slide has no room for a chart.")
    width, height = int(w*scale), int(h*scale)
    page.shapes.add_picture(io.BytesIO(raw), (deck.slide_width-width)//2, (deck.slide_height+top-height)//2,
                            width, height)
    return save(store, deck, filename)


@tool(writes=True)
def ppt_apply_template(store, file_id: FileId, template_file_id: FileId, filename: str = "Branded.pptx"):
    """Apply a same-size PPTX template's slide master, theme and matching named layouts. No sample slides copied."""
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    from pptx.opc.packuri import PackURI
    from pptx.oxml.ns import qn
    deck, template = load(store, file_id), load(store, template_file_id)
    require(len(deck.slide_masters) == len(template.slide_masters) == 1, "Use single-master decks.")
    require((deck.slide_width, deck.slide_height) == (template.slide_width, template.slide_height),
            "Choose a template with the same slide size.")
    layouts = {layout.name: layout for layout in template.slide_layouts}
    require(all(s.slide_layout.name in layouts for s in deck.slides), "Use matching layout names.")
    # Import the master's dependency graph under unique part names. Keep each
    # relationship in the same directory so relative media links survive.
    taken = {p.partname for p in deck.part.package.iter_parts()}
    pending = [template.slide_master.part]
    visited = set()
    while pending:
        part = pending.pop()
        if part in visited:
            continue
        visited.add(part)
        path = PurePosixPath(part.partname)
        while str(path) in taken:
            path = path.with_name("template-" + path.name)
        part.partname = PackURI(str(path))
        taken.add(part.partname)
        for rel in part.rels.values():
            require(not rel.is_external and rel.reltype != RT.SLIDE, "Use a template without linked resources.")
            pending.append(rel.target_part)
    for s in deck.slides:
        layout = layouts[s.slide_layout.name]
        s.part.drop_rel(next(r.rId for r in s.part.rels.values() if r.reltype == RT.SLIDE_LAYOUT))
        s.part.relate_to(layout.part, RT.SLIDE_LAYOUT)
    master = deck._element.xpath("./p:sldMasterIdLst/p:sldMasterId")[0]
    deck.part.drop_rel(master.get(qn("r:id")))
    master.set(qn("r:id"), deck.part.relate_to(template.slide_master.part, RT.SLIDE_MASTER))
    return save(store, deck, filename)
