"""Traceable office drafts. Nothing is sent. Translation is supplied by the calling model."""
import re
import unicodedata
from typing import Annotated

from pydantic import Field

from llmserver.office_base import require, tool
from llmserver.office_excel_language import fold
from . import _numbers
from ._fields import FileId
from ._mcp_ppt import load, save
from ._mcp_review import content, sources
from ._tables import create, data_rows, reader
from ._translate import fill, same_numbers, texts
from ._word import save_word, word

Title = Annotated[str, Field(min_length=1, max_length=150)]
_LABEL = r"action(?: item)?|task(?=\s*[:\-])|todo|follow[- ]up|(?:viec )?can lam|nhiem vu|dau viec|phan cong"
_OWNER = r"owner|assigned to|assignee|(?:nguoi )?phu trach|nguoi thuc hien|giao cho"
# With accents removed, Hân (a name) and hạn (a deadline) are the same word.
_DUE = (r"due(?: date)?|by|deadline|truoc(?: ngay(?=\s+\d))?|thoi han|han (?:chot|nop)|cham nhat|"
        r"(?:han|vao)(?=\s*(?:[:=\d]|(?:thu|ngay|hom|chieu|sang|tuan|chu nhat)\b))")
_PRIORITY = r"priority|(?:muc(?: do)? )?uu tien"
_ASSIGNMENT = (r"will|must|(?<!chia )se|(?<!ben )(?<!phia )(?<!sang )phai|chiu trach nhiem|"
               r"(?<!nguoi )(?<!vien )(?<!can bo )(?<!bo phan )phu trach(?!\s*[:=])")
_DOING = "send|call|write|prepare|check|finish|complete|review|contact|update|share|ask|find|book|order|draft|create|confirm|arrange"
# "Tom to send the quote", but not "How to send it" or "Call to confirm"
_TOLD = (rf"(?!(?:{_DOING}|how|what|when|where|nothing|time|meeting|need|want|plan|able|unable|ready|remember|forgot|failed|tried|"
         rf"agreed|decided|promised)\b)([\w.'-]+(?: and [\w.'-]+)?) to (?:{_DOING})\b")
_CANCELLED = re.compile(r"\b(?:(?:will|must) not|no action|cancelled|canceled|khong (?:can|phai|giao)|se khong|da huy)\b")
_ACTION = re.compile(rf"\b(?:{_LABEL}|{_ASSIGNMENT}|assigned to|giao cho)\b|\b(?:{_OWNER})\s*[:=]|^{_TOLD}")
_TASK_LABEL = re.compile(rf"^(?:{_LABEL})\s*[:\-]\s*")
_STOP = rf"\s+(?:{_DUE}|{_PRIORITY}|{_OWNER})\b|[,;|]|$"
# "Phụ trách: Lan" and "In ấn, phụ trách Lan" have the name after it, "Lan phụ trách in ấn" before it.
_PERSON = re.compile(rf"\bdo ((?:[\w.'-]+ ){{1,4}}?)(?:phu trach|chiu trach nhiem|dam nhan|thuc hien)\b|"
                     rf"\b(?!(?<=[^\W\d_] )phu trach\b\s*[^\s:=])(?:{_OWNER})\b\s*[:=]?\s*([^,;|:]{{1,100}}?)(?={_STOP}|:|\s+-\s+)")
_SUBJECT = re.compile(rf"{_TOLD}|([\w.'-]+(?: [\w.'-]+){{0,4}}?)\s*(?:\b(?:{_ASSIGNMENT})\b|:|\s+-\s+)")
_DEADLINE = re.compile(rf"\b(?:{_DUE})\b\s*[:=]?\s*([^,;|]{{1,100}}?)(?={_STOP})")
_LEVEL = re.compile(rf"\b(?:{_PRIORITY})\s*[:=]?\s*(urgent|high|medium|low|p[0-3]|rat cao|cao|trung binh|thap|khan(?: cap)?|gap)\b"
                    r"|\b(urgent|high|medium|low|p[0-3])\b(?=\s*(?:priority|[,;|.]|$))")
DECISION = re.compile(r"\b(decisions?|decided|agreed|approved|resolved|quyết định|đồng ý|thống nhất|nhất trí|"
                      r"(?:đã|được) (?:thông qua|duyệt)|phê duyệt|chốt)\b", re.I)
QUESTION = re.compile(r"\?|\b(open issue|pending|unresolved|outstanding|chưa (?:rõ|chốt|thống nhất|(?:có )?quyết định)|"
                      r"chờ (?:phê )?duyệt|cần làm rõ)\b", re.I)
VIETNAMESE = {"Meeting minutes": "Biên bản họp", "Discussion": "Nội dung trao đổi", "Decisions": "Quyết định",
              "Actions": "Công việc", "Open questions": "Vấn đề còn mở", "Task": "Công việc", "Owner": "Người phụ trách",
              "Due": "Hạn", "Priority": "Ưu tiên", "Source": "Nguồn"}


def lines(store, fid):
    rows = [(where, line.strip()) for where, paragraph in content(store, fid)
            for line in paragraph.splitlines() if line.strip()]
    require(rows and len(rows) <= 5000, "Use a readable document with up to 5,000 lines.")
    return rows


def headings(rows, *names):
    """These headings in the language of the lines."""
    vietnamese = sum(bool(_numbers.VIETNAMESE.search(line)) for _, line in rows) * 2 >= len(rows)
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
        key = ("Open questions" if QUESTION.search(text) else "Decisions" if DECISION.search(text)
               else "Actions" if is_action(fold(text)) else "Discussion")
        groups[key].append(text)
    for name, items in zip(names, groups.values()):
        if items:
            section(doc, name, items)
    return {**save_word(store, doc, filename), "summary": f'Decisions recorded — {len(groups["Decisions"])}. '
            f'Actions recorded — {len(groups["Actions"])}. Review the minutes before circulation.'}


def is_action(words):
    return "?" not in words and _ACTION.search(words) and not _CANCELLED.search(words)


def tasks(rows):
    """Match folded English or Vietnamese labels. Keep names, relative dates and priorities as written."""
    for where, line in rows:
        line = unicodedata.normalize("NFC", line).lstrip("-• \t")
        words = fold(line)
        if not is_action(words):
            continue
        if prefix := _TASK_LABEL.match(words):
            line, words = line[prefix.end():], words[prefix.end():]
        if not line:
            continue

        def original(match):
            if match:
                start, end = match.span(match.lastindex)
                return line[start:end].strip(" .") or None

        owner = _PERSON.search(words)
        if not owner and not re.match(rf"(?:{_OWNER}|{_DUE}|{_PRIORITY})\b", words):
            owner = _SUBJECT.match(words)
        yield [line, original(owner), original(_DEADLINE.search(words)), original(_LEVEL.search(words)), where]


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
        elif first or is_action(fold(line)):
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
                f"Check segment {n} for a missing translation, or changed numbers or weekdays.")
    fill(file, translations)
    output = (save_word if is_word else save)(store, file, filename)
    return {**output, "summary": f"Translated into {language}. Review wording and layout."}


def table_report(doc, store, fid):
    headers, rows, left_out = data_rows(store, fid)
    require(0 < len(rows) <= 5000 and len(headers) <= 30, "Choose a nonempty summary table up to 5000 × 30.")
    doc.add_paragraph(f"{len(rows)} records" + (f". {left_out}." if left_out else ""))
    for i, header in enumerate(headers):
        if not re.search(r"\b(?:total|revenue|cost|amount|sales|quantity|qty|expense|budget|profit|tong|doanh (?:thu|so)|chi phi|"
                         r"so (?:tien|luong)|thanh tien|ngan sach|loi nhuan)\b", fold(unicodedata.normalize("NFC", header))):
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
            if DECISION.search(line) and not QUESTION.search(line):
                decisions.append(note)
            if is_action(fold(line)) or QUESTION.search(line):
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
