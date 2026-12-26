"""Select research and professional workflows. Models never choose file IDs or arbitrary links."""
import re

from .office_actions import DOCUMENTS, export_requested, extension, package_requested
from .office_intent import LINK, LITERAL, mask_literals, named_files
from .office_scope import request_for
from .office_steps import STEPS, TABLES
from office_tools._translate import same_numbers
from office_tools import _weekdays

LOOKUPS = {"web_search_advanced", "web_search_documents", "web_search_news", "web_research"}
SINGLE = {"web_monitor_changes", "web_extract_table"}
TRANSLATION = re.compile(r"\b(?:(?:need|want|prepare|make|provide|get) (?:a |an )?([\w-]+) translation|"
                         r"(?:cần|muốn|tạo|làm) (?:một )?bản dịch (tiếng [\w-]+))\b", re.I)
# A part of a document gets translated in the chat. The step makes a copy of the whole file.
_PART = re.compile(r"\b(?:(?:first|second|third|fourth|fifth|last|next|\d+(?:st|nd|rd|th)) (?:\w+ ){0,2}?"
                   r"(?:paragraph|sentence|line|page|section|slide|chapter|article|clause|part)s?|"
                   r"(?:paragraph|sentence|line|page|section|slide|chapter|article|clause|part)s? (?:no\.? |number )?\d+|"
                   r"(?:đoạn|câu|trang|mục|phần|chương|điều|khoản|slide|dòng) (?:văn |chiếu )?(?:đầu|cuối|thứ|số|mở đầu|kết luận|\d+)|"
                   r"(?:translate|dịch) (?:(?:only|just|the|this|chỉ|riêng|phần|đoạn) )*(?:title|headings?|summary|abstract|"
                   r"introduction|conclusion|tiêu đề|tóm tắt|mở đầu|kết luận))\b", re.I)

# The email itself gets written, not an email address, signature or campaign.
_WRITE = "draft|compose|write|prepare|soạn"
_SAYING = r"(?: (?!marketing)\w+ing\b.*)?"  # "an email confirming the date"
EMAIL = request_for(r"(?<!địa chỉ )e-?mails?(?: (?:reply|response|message|draft))?" + _SAYING,
                    r"thư điện tử|e-?mails?(?= (?:xin|hỏi|báo|mời|cảm ơn|gửi|nhắc|xác nhận|thông báo|trả lời|phản hồi))",
                    _WRITE)
REPLY = request_for(r"(?:reply|replies|response|answer)" + _SAYING, r"(?:thư |câu )?(?:trả lời|phản hồi)", _WRITE)


def actions(text, extensions, *, urls, local=False):
    def has(pat):
        return bool(re.search(r"\b(?:" + pat + r")\b", text))

    steps = []
    if has(r"what is|what are|why|describe how|can you explain|là gì|without|avoid|do not|don't|don’t"):
        return []
    find = has(r"find|search|look up|get|gather|collect|tìm|tra cứu|tra (?:tin|trên)")
    public = has(r"web|online|internet|public(?:ly)?|published|trên mạng|trên web|công khai")
    if has(r"research|investigate online|nghiên cứu|tìm hiểu trên web|look up on the public web|tra cứu trên mạng chủ đề") and not has(
            r"research papers?|research documents?|bài nghiên cứu"):
        if has(r"web research|online|on the (?:public )?web|public sources|research on|nghiên cứu|tìm hiểu trên web|"
               r"tra cứu trên mạng") or re.match(
                r"^(?:please |can you |could you )?(?:research|investigate online)\b", text):
            steps.append("web_research")
    elif find and has(r"news|headlines|(?<!tập )tin mới(?: nhất)?|tin tức"):
        steps.append("web_search_news")
    elif find and has(r"pdfs?|research papers?|public documents?|manuals?|regulations?|bài nghiên cứu") and (
            public or has(r"research papers?|site")):
        steps.append("web_search_documents")
    elif find and has(r"advanced (?:web )?search|site|domain|only on|tìm kiếm nâng cao|"
                       r"(?:web|online).{0,100}(?:\.\w{2,6}|after|before|since|language|country|official)"):
        steps.append("web_search_advanced")
    if local or extensions and steps and not public and has(r"attached|documents?|these files|my files|uploads?|đính kèm"):
        steps.clear()
    if local:
        urls = []
    if urls:
        if has(r"monitor|watch|snapshot|check (?:for )?changes|changed|theo dõi|(?:có|đã)(?: gì)? thay đổi|thay đổi gì"):
            steps.append("web_monitor_changes")
        if has(r"extract|export|download|save|copy|trích|xuất|lưu") and has(r"table|bảng"):
            steps.append("web_extract_table")
        elif has(r"extract|collect|pull|trích") and has(r"fields?|data|prices?|values?|trường"):
            steps.append("web_extract_data")
    if urls or steps:
        if has(r"compare|contrast|so sánh") and "web_monitor_changes" not in steps:
            steps.append("web_compare_sources")
        if has(r"verify|fact.check|xác minh") or has(r"check|confirm") and has(r"claims?|statements?|assertions?"):
            steps.append("web_verify_claims")
        # Exporting a report based on sources does not request a separate source workbook.
        if has(r"(?:save|archive|export|spreadsheet of) (?:the |all |a |these |list of )*"
               r"(?:(?:\d+|two|three|four|five) )?(?:sources?|references?|citations?)|"
               r"(?:lưu|xuất|ghi lại) (?:danh sách |các |tất cả )*(?:(?:\d+|hai|ba|bốn|năm) )?nguồn"):
            steps.append("web_save_sources")
    if steps and has(r"create|generate|make|build|prepare|turn .{1,55} into|use .{1,50} for|tạo|"
                     r"(?<!việc )làm (?:một )?(?:bài thuyết trình|bản trình chiếu|powerpoint)") and has(
            r"presentation|powerpoint|slide deck|trình chiếu|bài thuyết trình"):
        steps.append("ppt_create")
    if extensions:
        if has(r"meeting minutes|minutes (?:of|for|from)|(?:into|official|formal|the|word) minutes|biên bản") and has(
                r"create|prepare|draft|make|turn|generate|write|produce|compile|record|tạo|soạn|lập"):
            steps.append("meeting_minutes")
        # A task list can be the input to a schedule. Require a separate
        # extraction request before producing an intermediate workbook.
        timeline = has(r"gantt|project timeline|project schedule|tiến độ dự án")
        tasks = has(r"action items?|action list|task list|assigned tasks|follow[- ]?up (?:tasks?|items?|actions?)|"
                    r"đầu việc|việc cần làm|nhiệm vụ|công việc được giao|việc được giao")
        # A commitment in a transcript can be phrased without the word 'task'.
        # Require meeting context and an explicit request for an extracted list.
        meeting = has(r"meetings?|transcript|minutes|call|standup|cuộc họp|buổi họp|biên bản|bản chép lời")
        if meeting and has(r"tasks|next steps|to[- ]?dos?|follow[- ]?ups?|promised to|agreed to|"
                           r"who (?:owns|does|will|is responsible)|"
                           r"ai (?:làm|phụ trách|đảm nhận|nhận)|việc .{0,40}(?:hứa|cam kết|đã nhận)|công việc"):
            tasks = True
        # Tasks described as part of the minutes are not a second export.
        if (tasks and not has(r"(?:have|had|sent|wrote|received) (?:a |the )?(?:task )?list of|"
                              r"(?:có|đã lập|đã nhận) (?:một )?danh sách")
                and ("meeting_minutes" not in steps or has(
                    r"extract|identify|list|pull|spreadsheet|export|trích|liệt kê|danh sách|xuất|bảng tính"))
                and (not timeline or has(r"extract|identify|trích|liệt kê")) and has(
                r"identify|list|extract|export|create|find|pull|make|compile|collect|gather|put together|"
                r"give (?:me|us) (?:a |the )?(?:list|checklist|table|spreadsheet|follow[- ]?ups?|action items?)|"
                r"trích(?! nguyên văn)|lọc ra|liệt kê|xuất|tổng hợp|gom|lập bảng(?: tính)?|"
                r"danh sách|turn .{1,90} into|chuyển .{1,90} thành")):
            steps.append("extract_action_items")
        if has(r"e-?mails?|mail thread|thư điện tử") and has(r"summarize|summarise|recap|summary|sum up|catch me up|tóm tắt"):
            steps.append("email_summarize_thread")
        if has(r"contract|agreement|lease|hợp đồng") and has(r"review|flag|check|analy[sz]e|audit|rà soát|kiểm tra"):
            if has(r"sections?|headings?|placeholders?|đề mục"):
                steps.append("office_check_document")
            steps.append("contract_review")
        if has(r"invoices?|hóa đơn") and extensions & {"pdf", "jpg", "png", "jpeg"} and (
                has(r"extract|capture|pull (?:the )?invoice details|trích(?! nguyên văn)|lấy thông tin hóa đơn")
                or has(r"read") and has(r"into (?:a |an )?(?:spreadsheet|excel)")):
            steps.append("invoice_extract")
        if has(r"reconcile|match|đối chiếu|đối soát") and has(r"expenses?|receipts?|invoices?|payments?|chi phí|thanh toán|hóa đơn"):
            steps.append("expense_reconcile")
        notes = "pptx" in extensions and has(r"speaker notes?|presenter notes?|slide notes?|ghi chú") and has(
            r"add|write|set|put|insert|thêm|viết|ghi vào")
        if (extensions & {"docx", "pptx"} and (has(r"translate|(?<!bản )dịch") or TRANSLATION.search(text))
                and (notes or not _PART.search(text))):  # with notes, the slide number says where they go
            steps.append("document_translate")
            if notes:
                steps.append("ppt_speaker_notes")
        if timeline and has(
                r"create|make|build|draw|generate|prepare|turn|produce|export|tạo|vẽ|lập"):
            steps.append("project_timeline")
    if has(EMAIL) or has(REPLY) and has(r"e-?mails?|thư điện tử"):
        steps.append("email_draft")
    if (extensions or steps) and has(r"executive (?:summary|brief(?:ing)?|report)|management (?:briefing|report)|"
                                    r"báo cáo (?:tóm tắt )?(?:cho ban )?(?:điều hành|lãnh đạo)"):
        steps.append("executive_report")
    if not steps:
        return []
    if (set(steps) & {"executive_report", "meeting_minutes"} or
            "document_translate" in steps and "docx" in extensions) and export_requested(text):
        steps.append("file_convert")
    if package_requested(text):
        steps.append("office_package_files")
    return [(step,) for step in steps]


def references(results):
    return {s["url"]: s for data in results.values() for s in data.get("sources", [])}


def links(text):
    """The links in a request, without the punctuation of the sentence around them. A closing bracket
    stays when the link opened it: .../wiki/Python_(programming_language)"""
    out = []
    for url in LINK.findall(text):
        while url[-1] in ".,;:!?" or url[-1] == ")" and url.count(")") > url.count("("):
            url = url[:-1]
        out.append(url)
    return list(dict.fromkeys(out))


def web_bindings(chat, name, quoted):
    request = chat.question
    urls = links(request)
    prior = references(chat.results)
    chat.store.evidence = prior
    text = mask_literals(request.casefold())
    bound = {}
    if name in LOOKUPS:
        limit = re.search(r"\b(?:top |at most |up to )?(\d+)\s+(?:results?|sources?|nguồn)\b", text)
        bound["max_results"] = int(limit[1][:3]) if limit else 5
        if quoted:
            bound["query"] = quoted[0]
        if name in ("web_search_advanced", "web_search_documents"):
            domain = re.search(r"(?:\b(?:site|domain|on|from|within|to)\s*:?\s*)([a-z0-9.-]+\.\w+)\b", text)
            bound["domain"] = domain[1] if domain else ""
        if name == "web_search_advanced":
            bound.update(after="", before="", country="", language="", file_type="",
                         source_type="official" if re.search(r"\bofficial\b", text) else "any")
            for language, code in (("english", "en"), ("vietnamese", "vi"), ("french", "fr"), ("german", "de")):
                if re.search(r"\bin "+language+r"\b", text):
                    bound["language"] = code
            if "html" in text:
                bound["file_type"] = "html"
            for key, pat in [("after", "(?:after|since)"), ("before", "before")]:
                day = re.search(r"\b"+pat+r"\s+(\d{4}-\d\d-\d\d)", text)
                if day:
                    bound[key] = day[1]
            for key in ("country", "language"):
                code = re.search(r"\b"+key+r"\s*[:=]?\s*([a-z]{2})\b", text)
                if code:
                    bound[key] = code[1]
        if name == "web_search_news":
            days = re.search(r"(\d{1,4}) (?:days?|ngày)\b", text)
            bound["days"] = int(days[1]) if days else 30
        return bound
    if name in SINGLE:
        if len(urls) != 1:
            raise ValueError("Paste one public URL in the request.")
        bound["url"] = urls[0]
        if name == "web_extract_table":
            table = re.search(r"(?:table|bảng)\s*#?(\d{1,3})", text)
            bound["table_number"] = int(table[1]) if table else 1
    else:
        # Never take a link from file content, model arguments or other web pages.
        bound["urls"] = urls or list(prior)[:5]
        if not bound["urls"]:
            raise ValueError("Give public links or request a search first.")
    if name == "web_compare_sources" and quoted:
        bound["field"] = quoted[-1]
    if name == "web_verify_claims" and quoted:
        bound["claims"] = quoted[1:] if any(k in LOOKUPS for k in chat.results) and len(quoted) > 1 else quoted
    if name == "web_extract_data" and quoted:
        bound["fields"] = quoted
    return bound


def bindings(chat, name):
    request = chat.question
    quoted = [match[0][1:-1] for match in LITERAL.finditer(request)]
    if name.startswith("web_"):
        return web_bindings(chat, name, quoted)

    def files(types):
        available = [f for f in chat.files if extension(f) in types]
        named = named_files(request, available)
        if named:
            return named
        if any(re.search(r"\w\." + re.escape(ext) + r"\b", request, re.I) for ext in types):
            raise ValueError("Please attach the named file.")
        return available

    if name == "executive_report":
        refs = list(references(chat.results).values())[:5]
        ids = [f["id"] for f in files(DOCUMENTS | TABLES)] if not refs or chat.attached else []
        ids.extend(r["file_id"] for k, r in chat.results.items() if k in ("web_extract_table", "expense_reconcile"))
        return {"file_ids": ids, "references": refs, "title": "Executive report"}
    if name == "email_draft":
        confirm = re.search(r"\bconfirm(?:ing)? (?:that )?([^\n]+?)(?:[.!?]?$)", request, re.I)
        if confirm:
            fact = confirm[1].strip()
            return {"body": f"Hello,\n\nI’m writing to confirm that {fact}.\n\nBest regards"}
        return {}
    if name == "invoice_extract":
        return {"file_ids": [f["id"] for f in files({"pdf", "png", "jpg", "jpeg"})]}
    if name == "expense_reconcile":
        sheets = files(TABLES)
        if "invoice_extract" in chat.results and len(sheets) == 1:
            left, right = chat.results["invoice_extract"]["file_id"], sheets[0]["id"]
        elif len(sheets) == 2:
            if re.search(r"payment|paid", sheets[0]["name"], re.I):
                sheets.reverse()
            left, right = (s["id"] for s in sheets)
        else:
            raise ValueError("Attach an expense table and a payment table, or extract invoices first.")
        split = bool(re.search(r"\b(?:combine (?:the )?(?:split|partial) payments|allow split payments|"
                               r"gộp (?:các )?(?:khoản|lần) thanh toán)\b", request, re.I))
        return {"expense_file_id": left, "payment_file_id": right, "split_payments": split}
    formats = {"project_timeline": TABLES, "document_translate": {"pptx", "docx"}}.get(name, DOCUMENTS-TABLES)
    selected = files(formats)
    if len(selected) != 1:
        raise ValueError("Please attach or name one source document for this step.")
    bound = {"file_id": selected[0]["id"]}
    if name == "document_translate":
        explicit = TRANSLATION.search(request)
        language = re.search(r"\b(?:into|to|sang)\s+(?!a |an |the |pdf\b|plain text|txt\b)"
                             r"((?:tiếng )?(?:tây ban nha|bồ đào nha|hàn quốc|trung quốc|nhật bản|[\w-]+))",
                             request, re.I)
        if explicit:
            bound["language"] = explicit[1] or explicit[2]
        elif language:
            bound["language"] = language[1]
    return bound


def text(value):
    """Display untrusted excerpts as plain text, not Markdown links, images or counterfeit citations."""
    return re.sub(r"([\\\[\]!*<>#_\x60|])", r"\\\1", str(value))


def readout(results):
    refs = references(results)
    ids = {url: i for i, url in enumerate(refs, 1)}
    for name, data in results.items():
        if STEPS[name].rules != "office_workflows":
            continue
        if data.get("summary"):
            yield text(data["summary"])
        sources = data.get("sources", [])
        if name in LOOKUPS:
            for s in sources:
                label = s["published"] or s["kind"]
                yield f'[{ids[s["url"]]}] {text(s["title"])} ({text(label)}) — {text(s["quote"])}'
        for field in ("values", "records"):
            for s, value in zip(sources, data.get(field, [])):
                if isinstance(value, dict):
                    value = ", ".join(f'{k} = {v or "missing"}' for k, v in value.items())
                yield f'[{ids[s["url"]]}] {text(value or "missing")}'
        for check in data.get("checks", []):
            evidence = " ".join(f'[{ids[sources[n-1]["url"]]}]' for n in check["quoted_by"])
            yield text(check["claim"]) + " — " + (evidence or "Exact statement not found")
            for diff in check["different_numbers"]:
                n = ids[sources[diff["source"]-1]["url"]]
                yield f'Different figure [{n}] — {text(diff["quote"])}'
        for finding in data.get("findings", []):
            yield text(f'{finding["location"]} — {", ".join(finding["topics"])} — {finding["quote"]}')
        for line in data.get("changes", []):
            yield text(line)
        if data.get("truncated"):
            yield "Showing a selection of the matching excerpts."


def translate_segments(parts, args, backend, cancel, opts, charge):
    """Translate worker-extracted segments with ordinary, metered inference. Yields how many are done.
    Returns those that stay as they were, because the model left them out or changed their numbers or weekdays."""
    cache, kept, points = {}, [], _weekdays.counts_points(parts)
    for done, text in enumerate(parts):
        yield done
        if text in cache:
            continue
        target = args["language"]
        prompt = [{"role": "system", "content": "You are a professional translator. Return only translated text, no commentary."},
                  {"role": "user", "content": f"Translate the following text to {target}. Return only its translation."
                                              f"{_weekdays.about(text, target, points)}\n{text}"}]
        tokens = min(opts.get("max_tokens") or 1024, max(64, 2*len(text)+32), 2048)
        for attempt in range(2):
            if cancel.is_set():
                return kept
            output, cut = [], False
            for piece in backend.stream(prompt, cancel, temperature=0, max_tokens=tokens,
                                        template_kwargs={"enable_thinking": False}):
                if isinstance(piece, dict):
                    charge(piece)
                    cut |= piece.get("finish_reason") == "length"
                elif isinstance(piece, str):
                    output.append(piece)
            cache[text] = "".join(output).strip()
            if cache[text] and not cut and same_numbers(text, cache[text]):
                break
            prompt[0]["content"] += (" Keep every number exactly as written, in order, and every day of the week. "
                                     "Provide a nonempty translation.")
        else:
            cache[text] = text
            kept.append(text)
    if len(kept) == len(cache):
        raise ValueError("Translation missing, or changed numbers or weekdays. Review the source text.")
    args["translations"] = [cache[text] for text in parts]
    return kept
