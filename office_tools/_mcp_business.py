"""Traceable office drafts. Nothing is sent. Translation is supplied by the calling model."""
import re
from typing import Annotated

from pydantic import Field

from llmserver.office_mcp import tool
from . import _details
from ._mcp_files import FileId
from ._mcp_ppt import load, save
from ._mcp_reports import save_word, word
from ._mcp_review import content, sources
from ._mcp_tables import create, details, reader, require, table
from ._translate import fill, same_numbers, texts

Title = Annotated[str, Field(min_length=1, max_length=150)]
ACTION = re.compile(r"\b(action(?: item)?|todo|follow[- ]up|assigned to|will|must|cần làm|nhiệm vụ|sẽ|(?<!không )phải|"
                    r"phụ trách|phân công|giao cho|chịu trách nhiệm)\b|^(?-i:[A-Z])[\w.'-]+ to (?:send|call|write|prepare|"
                    r"check|finish|complete|review|contact|update|share|ask|find|book|order|draft|create|confirm|arrange)\b", re.I)
DECISION = re.compile(r"\b(decisions?|decided|agreed|approved|resolved|quyết định|đồng ý|thống nhất|nhất trí|thông qua|"
                      r"phê duyệt|đã duyệt|chốt)\b", re.I)
QUESTION = re.compile(r"\?|\b(open issue|pending|unresolved|outstanding|chưa rõ|chưa chốt|chưa (?:có )?quyết định|"
                      r"chờ duyệt|cần làm rõ)\b", re.I)
VIETNAMESE = {"Meeting minutes": "Biên bản họp", "Discussion": "Nội dung trao đổi", "Decisions": "Quyết định",
              "Actions": "Công việc", "Open questions": "Vấn đề còn mở", "Task": "Công việc", "Owner": "Người phụ trách",
              "Due": "Hạn", "Priority": "Ưu tiên", "Source": "Nguồn"}


def lines(store, fid):
    rows = [(where, line.strip()) for where, paragraph in content(store, fid)
            for line in paragraph.splitlines() if line.strip()]
    require(rows and len(rows) <= 5000, "Use a readable document with up to 5,000 lines.")
    return rows


def headings(rows, *names):
    """The headings of a file about these lines, in their language."""
    vietnamese = any(_details._VIETNAMESE.search(line) for _, line in rows)
    return [VIETNAMESE[name] if vietnamese else name for name in names]


def draft(title):
    from docx import Document
    from docx.shared import Pt
    doc = Document()
    doc.core_properties.title = title
    doc.styles["Normal"].font.size = Pt(11)
    doc.add_heading(title, 0)
    return doc


def section(doc, title, items):
    doc.add_heading(title, 1)
    for item in items:
        doc.add_paragraph(item, style="List Bullet")


@tool(writes=True)
def meeting_minutes(store, file_id: FileId, filename: str = "Minutes.docx"):
    """Organize meeting notes or a transcript into Word minutes with decisions, actions and open questions."""
    rows = lines(store, file_id)
    groups = {k: [] for k in ("Discussion", "Decisions", "Actions", "Open questions")}
    title, *names = headings(rows, "Meeting minutes", *groups)
    doc = draft(title)
    for where, text in rows:
        key = next((name for name, pat in (("Open questions", QUESTION), ("Decisions", DECISION), ("Actions", ACTION))
                    if pat.search(text)), "Discussion")
        groups[key].append(text)
    for name, items in zip(names, groups.values()):
        if items:
            section(doc, name, items)
    return {**save_word(store, doc, filename), "summary": f'Decisions recorded — {len(groups["Decisions"])}. '
            f'Actions recorded — {len(groups["Actions"])}. Review the minutes before circulation.'}


def tasks(rows):
    for where, line in rows:
        if not ACTION.search(line) or "?" in line:
            continue
        task = re.sub(r"^(?:action(?: item)?|todo|follow[- ]up|nhiệm vụ|việc cần làm|phân công)\s*[:\-]\s*", "", line, flags=re.I)
        person = re.search(r"\b(?:owner|assigned to|assignee)\s*[:=]?\s*([^,;|]+?)(?=\s+(?:due|by|priority)\b|[,;|]|$)", task, re.I)
        if not person:
            person = re.match(r"([\w.'-]+(?: [\w.'-]+){0,4}?)\s*(?:\b(?:will|must|to|sẽ|phải|phụ trách|chịu trách nhiệm)\b|"
                              r":|\s+-\s+)", task, re.I)
        due = re.search(r"\b(?:due(?: date)?|by|deadline|trước|hạn(?: chót| cuối| hoàn thành)?|chậm nhất(?: là)?)\s*[:=]?\s*"
                        r"(?:ngày )?([^,;|]+?)(?=\s+(?:priority|ưu tiên)\b|[,;|]|$)", task, re.I)
        priority = re.search(r"\b(?:priority\s*[:=]?\s*)?(urgent|high|medium|low|P[0-3]|khẩn(?: cấp)?|gấp|"
                             r"(?<=ưu tiên )(?:cao|trung bình|thấp))\b", re.sub(r"(ưu tiên)\s*[:=]\s*", r"\1 ", task), re.I)
        yield [task, person[1].strip() if person else None, due[1].strip(" .") if due else None,
               priority[1] if priority else None, where]


@tool(writes=True)
def extract_action_items(store, file_id: FileId, filename: str = "Actions.xlsx"):
    """Export explicit action lines to Excel with owner, due date, priority and source location when available."""
    found = lines(store, file_id)
    rows = list(tasks(found))
    require(0 < len(rows) <= 500, "Supply 1–500 explicit action lines such as 'Action: Mia will call by Friday'.")
    return {**create(store, [headings(found, "Task", "Owner", "Due", "Priority", "Source"), *rows], filename),
            "summary": f"Action items found — {len(rows)}. Check missing owners and dates."}


@tool(writes=True)
def email_draft(store, subject: Title, body: Annotated[str, Field(min_length=1, max_length=6000)],
                filename: str = "Draft email.txt"):
    """Write the requested professional email draft with a subject and message text. Never send it."""
    require(subject.strip() and body.strip() and "\n" not in subject and "\r" not in subject, "Provide a one-line subject and message.")
    text = "Subject: " + subject + "\n\n" + body.strip()
    return {**store.save(filename, "txt", text.encode()), "summary": "Unsent draft\n" + text}


@tool
def email_summarize_thread(store, file_id: FileId):
    """Summarize a saved email conversation with correspondents, key excerpts, decisions and open questions."""
    rows = lines(store, file_id)
    headers, highlights, decisions, questions = [], [], [], []
    first = True
    for _, line in rows:
        if re.match(r"^(From|Subject|Sent|Date|To):", line, re.I):
            headers.append(line[:150])
            first = True
        elif QUESTION.search(line):
            questions.append(line[:250])
        elif DECISION.search(line):
            decisions.append(line[:250])
        elif first or ACTION.search(line):
            highlights.append(line[:250])
            first = False
    sections = [("Correspondence", headers), ("Highlights", highlights), ("Decisions", decisions),
                ("Questions to review", questions)]
    return {"summary": "\n\n".join(k+"\n"+"\n".join(dict.fromkeys(items[:8]))
                                   for k, items in sections if items),
            "truncated": any(len(items) > 8 for _, items in sections)}


@tool
def contract_review(store, file_id: FileId):
    """Flag payment, deadline, obligation, renewal, liability and penalty language with locations for human review."""
    categories = {
        "Payment": r"pay(?:ment|able|s)?|invoic\w*|fees?|thanh toán",
        "Obligation": r"shall|must|obligat\w*|phải|nghĩa vụ",
        "Deadline": r"within|deadline|due|days?|thời hạn",
        "Penalty": r"penalt\w*|late fee|liquidated damages|phạt",
        "Renewal or termination": r"renew\w*|terminat\w*|cancel\w*|gia hạn|chấm dứt",
        "Liability": r"liabilit\w*|indemn\w*|unlimited|trách nhiệm",
        "Confidentiality": r"confidential\w*|non.disclosure|bảo mật",
    }
    flags = []
    for where, line in lines(store, file_id):
        labels = [k for k, pat in categories.items() if re.search(r"\b(?:"+pat+r")\b", line, re.I)]
        if labels:
            flags.append(dict(location=where, topics=labels, quote=line[:330]))
    return {"summary": f"{len(flags)} matching lines. Keyword review only. Have counsel review the original.",
            "findings": flags[:20], "truncated": len(flags) > 20}


def slide_paragraphs(shapes):
    for shape in shapes:
        if shape.has_text_frame:
            yield from shape.text_frame.paragraphs
        elif shape.has_table:
            for cell in shape.table.iter_cells():
                if not cell.is_spanned:
                    yield from cell.text_frame.paragraphs
        elif hasattr(shape, "shapes"):
            yield from slide_paragraphs(shape.shapes)


def translation_input(store, fid):
    is_word = store.get(fid)["name"].lower().endswith(".docx")
    file = word(store, fid) if is_word else load(store, fid)
    parts = texts(file)
    require(parts, "This file has no text to translate.")
    letters = sum(map(len, parts))
    require(letters <= 40000 and len(parts) <= 800, f"This file has {letters:,} characters in {len(parts):,} parts. "
            "Up to 40,000 characters in 800 parts can be translated at once. Attach it in smaller files.")
    return file, parts, is_word


@tool(writes=True, most=120000)
def document_translate(store, file_id: FileId, language: Title, translations: list[str] | None = None,
                       filename: str = "Translated"):
    """Translate DOCX/PPTX. Omit translations to read segments, then supply one translated string per segment in order."""
    file, parts, is_word = translation_input(store, file_id)
    if translations is None:
        return {"language": language, "segments": parts}
    require(len(parts) == len(translations), "Supply one translated string for every segment.")
    for n, (text, new) in enumerate(zip(parts, translations), 1):
        require(new.strip() and len(new) <= 6000 + 2 * len(text) and same_numbers(text, new),
                f"Check segment {n} for a missing translation or changed numbers.")
    fill(file, translations)
    output = (save_word if is_word else save)(store, file, filename)
    return {**output, "summary": f"Translated into {language}. Review wording and layout."}


def table_report(doc, store, fid):
    headers, rows = table(store, fid)
    require(0 < len(rows) <= 5000 and len(headers) <= 30, "Choose a nonempty summary table up to 5000 × 30.")
    rows, left_out = details(headers, rows)
    doc.add_paragraph(f"{len(rows)} records" + (f". {left_out}." if left_out else ""))
    for i, header in enumerate(headers):
        if not re.search(r"\b(total|revenue|cost|amount|sales|quantity|qty|expense|budget|profit|tổng|doanh (?:thu|số)|chi phí|"
                         r"số (?:tiền|lượng)|thành tiền|ngân sách|lợi nhuận)\b", header, re.I):
            continue
        read, note = reader(headers, rows, header)
        values = [read(r[i]) for r in rows]
        if all(v is not None for v in values):
            doc.add_paragraph(f"{header} total — {sum(values):,}" + (f". {note}." if note else ""))
    grid = doc.add_table(rows=0, cols=min(5, len(headers)))
    grid.style = "Light Shading Accent 1"
    for row in [headers, *rows[:8]]:
        for cell, value in zip(grid.add_row().cells, row[:5]):
            cell.text = "" if value is None else str(value)[:150]
    if len(rows) > 8 or len(headers) > 5:
        doc.add_paragraph("Preview limited to the first 8 rows and 5 columns.")


@tool(writes=True)
def executive_report(store, file_ids: Annotated[list[FileId], Field(max_length=8)], title: Title = "Executive report",
                     filename: str = "Executive report.docx", references: list[dict[str, str]] | None = None):
    """Build a management briefing from documents, spreadsheet metrics and optional attributed web excerpts."""
    refs = references or []
    require((file_ids or refs) and len(refs) <= 5, "Attach a document, table or up to five references.")
    doc = draft(title)
    priorities, decisions = [], []
    for f in sources(store, file_ids):
        doc.add_heading(f["name"], 1)
        if f["name"].lower().endswith((".xlsx", ".csv", ".tsv")):
            table_report(doc, store, f["id"])
            continue
        rows = lines(store, f["id"])
        for where, line in rows:
            note = f'{line[:280]} ({f["name"]}, {where})'
            if DECISION.search(line):
                decisions.append(note)
            if ACTION.search(line) or QUESTION.search(line):
                priorities.append(note)
        for where, line in rows[:4]:
            doc.add_paragraph(f"{line[:350]} ({where})")
    for label, items in [("Key decisions", decisions), ("Follow-up", priorities)]:
        if items:
            section(doc, label, items[:10])
    if refs:
        doc.add_heading("Research sources", 1)
        for i, item in enumerate(refs, 1):
            require(item.get("quote") and item.get("url"), "Every reference needs a quote and URL.")
            doc.add_paragraph(f'[{i}] {item.get("title", "")} ({item.get("kind", "supplied")})')
            doc.add_paragraph(item["quote"][:500])
            doc.add_paragraph(item["url"][:800] + " " + item.get("retrieved", ""))
    return {**save_word(store, doc, filename), "summary": f"Files reviewed — {len(file_ids)}. Web references — {len(refs)}."}
