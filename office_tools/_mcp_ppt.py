"""Bounded slide reading, editing and master/layout transfer."""
import io
from pathlib import PurePosixPath

from llmserver.office_mcp import tool
from ._mcp_files import FileId
from ._mcp_reports import Body
from ._mcp_tables import require
from ._xlsx import package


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


def shape_text(shapes):
    for shape in shapes:
        if shape.has_text_frame:
            yield shape.text
        elif shape.has_table:
            for row in shape.table.rows:
                yield " | ".join(c.text for c in row.cells)
        elif hasattr(shape, "shapes"):
            yield from shape_text(shape.shapes)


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


@tool(writes=True)
def ppt_edit_slide(store, file_id: FileId, slide: int, title: str = "", body: str = "",
                   filename: str = "Edited.pptx"):
    """Change the title or main body text of a numbered slide, keeping the layout and other shapes."""
    deck = load(store, file_id)
    page = slide_at(deck, slide)
    require(title.strip() or body.strip(), "Supply title or body text.")
    if title:
        require(page.shapes.title is not None, "Slide has no title placeholder.")
        overwrite(page.shapes.title.text_frame, title)
    if body:
        from pptx.enum.shapes import PP_PLACEHOLDER as PH
        targets = [s for s in page.placeholders if s.has_text_frame
                   and s.placeholder_format.type in (PH.BODY, PH.OBJECT, PH.SUBTITLE)]
        require(len(targets) == 1, "Choose a slide with a single body placeholder.")
        overwrite(targets[0].text_frame, body)
    return save(store, deck, filename)


@tool(writes=True)
def ppt_speaker_notes(store, file_id: FileId, slide: int, notes: Body, filename: str = "Notes.pptx"):
    """Set the speaker notes of a 1-based slide in a PowerPoint copy."""
    deck = load(store, file_id)
    frame = slide_at(deck, slide).notes_slide.notes_text_frame
    require(frame is not None, "Slide has no notes placeholder.")
    frame.text = notes
    return save(store, deck, filename)


@tool(writes=True)
def ppt_insert_chart(store, file_id: FileId, chart_file_id: FileId, slide: int, filename: str = "Chart.pptx"):
    """Place a PNG from chart_create below the title on a blank or title-only slide."""
    from PIL import Image
    deck = load(store, file_id)
    page = slide_at(deck, slide)
    raw = store.read(chart_file_id, {"png"})
    with Image.open(io.BytesIO(raw)) as image:
        require(image.format == "PNG" and image.width * image.height <= 12000000, "Choose a small PNG chart.")
        w, h = image.size
        image.verify()
    title = page.shapes.title
    top = title.top + title.height if title is not None else 0
    require(all(s == title or (s.is_placeholder and s.has_text_frame and not s.text.strip()) for s in page.shapes),
            "Use a blank or title-only slide to avoid obscuring content.")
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
