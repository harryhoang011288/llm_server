"""Which Office steps a chat request asks for, by its words. The rules know common English and Vietnamese requests.
Requests that no rule knows can still reach the menu of office_menu.py."""
import re
from pathlib import Path

from . import office_actions, office_cells, office_excel, office_excel_router, office_queries, office_scope, office_semantics, office_workflows
from .office_comparisons import PICKS_ROWS, TAKES_OUT
from .raw_files import TEXT_EXTS
from .office_intent import ANALYZE_ONLY, LITERAL, action_text, cell_edit, mask_literals, request_parts, selection_text
from .office_mcp import operations
from .office_steps import TABLES

# The files in this account, not files in general as in "list files with Python".
_SAVED_FILES = (r"my|our|saved|stored|uploaded|uploads?|attached|attachments?|(?:i|we|you) (?:have|sent|gave|shared)|"
                r"did (?:i|we) \w+|contain(?:s|ing)?|names?|named|called|matching|"
                r"của (?:tôi|mình|em)|lưu|tải lên|đính kèm|tên|chứa|có chữ|"
                r"(?:files|documents|tệp|tập tin|here|there|available)(?=[\s.?!]*$)")
# A complete declaration can go directly to the worker. Other XLSX requests
# still need inspection to resolve the sheet and constrain header choices.
COLUMN_PAIR = re.compile(
    r"\b(?:columns?(?: are)?|(?:hai )?cột(?: là)?)\s*:?\s+([\w-]+)\s+(?:and|và)\s+([\w-]+)"
    r"(?=\s*(?:$|[.?!;]|(?:in|trong|của)\b))", re.I)


def ext(file):
    return Path(file["name"]).suffix.lower().lstrip(".")


def local_scope(text):
    """A filename is never a public domain or an implicit search query."""
    intent = office_workflows.LINK.sub(" ", text)
    return bool(re.search(r"\b(?:inside|within|in|trong)\s+(?:the |my |this |these )?(?:files?|documents?|attachments?)\b|"
                          r"\b(?:inside|in|trong)\s+[\w-]+\.[\w]{2,8}\b|"
                          r"\.(?:docx?|xlsx?|pptx?|csv|tsv|pdf|txt|md|rtf|json|log)\b|"
                          r"\b(?:attached|uploaded|uploads?|attachments?|my files?|these files|"
                          r"(?:this|the|my) (?:word |excel )?(?:file|document|workbook|spreadsheet|pdf)|"
                          r"đính kèm|tài liệu này|tập tin (?:mới nhất|của tôi|đã lưu))\b", intent, re.I))


def prior_phrase(history, current):
    """Resolve one quoted search term for a location lookup, never a past operation."""
    quotes = LITERAL.findall(history)
    if len(quotes) != 1 or LITERAL.search(current):
        return
    text = current.casefold()
    if re.search(r"\b(?:that exact phrase|đúng cụm đó)\b", text) or (
            re.search(r"\b(?:phrase|word|term|text|cụm(?: từ)?|từ khóa)\b", mask_literals(history), re.I)
            and re.search(r"\b(?:where|ở đâu|chỗ nào|vị trí nào)\b", text)
            and re.search(r"\b(?:it|that phrase|cụm(?: từ)? (?:đó|này))\b", text)
            and re.search(r"\b(?:occur[s]?|appear[s]?|xuất hiện|nằm)\b", text)):
        return quotes[0][1:-1]


def declared_columns(question):
    text = mask_literals(question)
    if re.search(r"\b(?:sheets?|worksheets?|tabs?|trang tính|inspect|filter|lọc|kiểm tra)\b", text, re.I):
        return ()
    pairs = COLUMN_PAIR.findall(text)
    if len(pairs) == 1 and pairs[0][0].casefold() != pairs[0][1].casefold():
        return pairs[0]
    return ()


def route(text, extensions, workflow_extensions=None):
    """Ordered stages, with alternatives within a stage. Only explicit writes may create files."""
    active = selection_text(action_text(text))
    if not active:
        return []
    if active == ANALYZE_ONLY:
        return [("data_analyze",)] if extensions == {"xlsx"} else []
    history, original = request_parts(text)
    if history:
        # A follow-up may refer implicitly to the previous subject. Keep the
        # type for lookup without restoring past operations or quoted values.
        if extensions and prior_phrase(history, original) and not office_scope.change_request(active):
            return [("office_search_content",)]
        history = mask_literals(history)
        if ("docx" in extensions and extensions & TABLES and re.search(r"\b(?:figures|numbers|totals|số liệu|tổng)\b", history)
                and re.search(r"\b(?:check|verify|đối chiếu|kiểm tra)\b", active)):
            active += " figures"
        if re.search(r"\b(?:e-?mail|thư điện tử)\b", history):
            if re.search(r"\b(?:catch me up|summari[sz]e|tóm tắt)\b", active):
                active += " email"
        if "pptx" in extensions and re.search(r"\b(?:slide|trang chiếu)\b", history) and re.search(
                r"\b(?:what (?:it says|they say)|tiêu đề|notes|ghi chú)\b", active):
            active += " slide"
    if extensions == {"xlsx"} and (reader := office_excel_router.read_only(original)):
        return [(reader,)]
    advanced = office_excel.parse(original, xlsx="xlsx" in extensions) if extensions & TABLES else None
    if advanced and (advanced[0] not in ("excel_batch", "excel_inspect") or "xlsx" in extensions):
        stages = [(advanced[0],)]
    else:
        stages = _select(original, active, extensions, workflow_extensions)
        if extensions == {"xlsx"} and (intent := office_excel_router.classify(original, stages or [])):
            stages = [(intent,)]
    if stages == [("data_filter",)] and not advanced and _removes_something(text):
        return []
    if len(stages) == 1 and stages[0][0] in ("pdf_read", "ppt_read") and office_actions.leaves_pages_out(active):
        return []
    if stages:
        catalog = operations()
        writes = {name for group in stages for name in group if catalog[name].writes}
        if writes and office_scope.PREVIEW.search(mask_literals(text)):
            return []
        export = bool(advanced and advanced[0] == "data_filter" and advanced[1].get("query", {}).get("kind") == "filter")
        if not office_scope.permits_edits(active, writes, parsed_export=export):
            return []
    return stages


def _removes_something(text):
    """Rows should go, but not by a rule that can be read: "remove the cancelled orders". The menu has an action for that."""
    masked = mask_literals(text).casefold()
    if not re.search(rf"\b(?:{TAKES_OUT})\b", masked) or re.search(r"\b(?:sort|sorted|sắp xếp)\b", masked):
        return False
    try:
        return not office_queries.row_comparison(text)
    except ValueError:
        return False


def _select(original, text, extensions, workflow_extensions):
    def has(pattern):
        return bool(re.search(r"\b(?:" + pattern + r")\b", text))

    # Resolve scope before masking so quoted filenames still prevent web fallback.
    local = local_scope(original)
    quoted_types = {Path(s[1:-1]).suffix.lstrip(".") for s in LITERAL.findall(original)} if local else set()
    urls = office_workflows.LINK.findall(original)
    # Normalize aliases only for selection, leaving the full request available
    # for binding values and any subsequent export or packaging stages.
    if "xlsx" in extensions and has(r"(?:apply|make) (?:that|this) correction"):
        return [("excel_write",)]
    if "xlsx" in extensions and office_cells.lookup(text):
        return [("excel_read",)]
    if "xlsx" in extensions and (cell_edit(original) or office_cells.requested_write(text) or (
            has(r"put|enter|paste|type|write|set|update|change|edit|correct|fill|make (?:the )?cell|"
                r"amend|revise|overwrite|assign|reset|mark|điều chỉnh|thay nội dung|"
                r"save as the (?:\w+ ){1,3}in|lưu (?:\w+ ){0,3}vào ô|"
                r"give (?:the )?cell|make [a-z]{1,3}\d+ .{0,50}read|"
                r"record|replace (?:the )?(?:entry|value)|thay giá trị|"
                r"nhập|ghi|đặt|điền|gõ|sửa|đổi|cập nhật")
            and office_cells.ranges(text) and not has(r"chart|biểu đồ|slide|trang chiếu|create a new"))):
        archive = office_actions.edit_before_zip(original) or office_actions.package_requested(text)
        return [("excel_write",)] + ([("office_package_files",)] if archive else [])
    if extensions & TABLES and (read := office_queries.metadata(text, "xlsx" in extensions)):
        return [(read,)]
    # A total can be evidence in a comparison or a count of missing entries.
    # Neither by itself authorizes a new spreadsheet or chart.
    sources = workflow_extensions or extensions
    if extensions & TABLES and has(
            r"missing (?:values?|entries)|(?:missing|blank|empty|numeric) cells?|(?:values|entries) (?:are )?(?:blank|missing)|"
            r"ô (?:bị )?(?:bỏ )?trống|ô (?:bị )?thiếu|ô (?:chứa|có) số|giá trị (?:bị )?thiếu") and has(
            r"columns?|numeric|numbers|cột|kiểu dữ liệu") and not has(
            r"export|save|filter|remove|sort|fill in|xuất|lưu|lọc|sắp xếp|xóa"):
        return [("data_profile",)]
    if "xlsx" in extensions and has(r"used range|vùng đã (?:sử )?dùng|vùng đã sử dụng") and has(
            r"dimensions|how many|rows|columns|kích thước|bao nhiêu") and not has(
                r"change|update|save|filter|lưu|lọc|sửa|đổi"):
        return [("excel_inspect",)]
    if "xlsx" in extensions and has(r"tiêu đề (?:của )?(?:các )?cột|cột (?:có )?tiêu đề|tên (?:các )?cột|"
                                    r"các cột .{1,60}có (?:tên|tiêu đề)") and has(
            r"gì|nào|liệt kê|cho (?:tôi|mình)|xem|đọc|chép") and not has(
                r"tạo|đổi|sửa|thay|cập nhật|xếp hạng|sau đó|rồi|lọc|sắp xếp"):
        return [("excel_inspect",)]
    if "xlsx" in extensions and has(r"(?:names? of (?:all )?(?:the )?|which )(?:work)?sheets?|"
                                    r"(?:work)?sheet names?|(?:những |các )?trang tính nào") and not has(
            r"create|save|export|update|change|tạo|lưu|xuất|đổi|sửa|cập nhật"):
        return [("excel_inspect",)]
    if "docx" in extensions and has(r"swap (?:each|every|all) (?:for|with)") and len(LITERAL.findall(original)) == 2:
        text = re.sub(r"\bswap\b", "replace", text, count=1)
    if ("docx" in extensions and has(r"thay (?!(?:đổi|vì|thế)\b)(?:[\w ]{1,100} )?(?:bằng|thành)")
            and len(LITERAL.findall(original)) == 2):
        text = re.sub(r"\bthay\b", "thay thế", text, count=1)
    if "docx" in extensions and len(LITERAL.findall(original)) == 2 and (
            has(r"change (?:each|every|all) (?:instances?|occurrences?) of") or
            has(r"throughout") and has(r"change to")):
        text = re.sub(r"\bchange\b", "replace", text, count=1)
    if (extensions and not urls and not has(r"web|online|internet|trên mạng") and LITERAL.search(original)
            and (has(r"where|ở đâu|chỗ nào|vị trí nào") and has(r"appear|occurs?|xuất hiện|nằm")
                 or has(r"(?:chỉ|tìm) (?:ra |tất cả )?(?:những |các )?chỗ có cụm"))):
        return [("office_search_content",)]
    # Reading a previously generated document must not re-run its creation workflow.
    if not has(r"then|also|and (?:create|make|write|export)|sau đó|rồi|và (?:tạo|lập|xuất)"):
        if "pdf" in extensions and has(r"pdf") and has(r"how many pages|page count|bao nhiêu trang|số trang"):
            return [("pdf_inspect",)]
        if has(r"read|show|(?<!không thể )đọc|xem") and has(
                r"executive (?:summary|briefing|report)|management (?:report|briefing)|biên bản|báo cáo điều hành"):
            if "pdf" in extensions and (has(r"pdf|page \d+") or extensions == {"pdf"}):
                return [("pdf_read",)]
            if "docx" in extensions:
                return [("word_read",)]
        if "pptx" in extensions and has(r"slides?|trang chiếu") and has(
                r"what (?:is|are)|what['’]s|là gì|nói gì|what it says") and has(
                    r"notes?|title|tiêu đề|ghi chú|what it says"):
            return [("ppt_read",)]
        # A literal lookup may be phrased as "give me" or "cho mình xin".
        # Resolve the requested content before considering a new document.
        if has(r"give me|let me see|quote|transcribe|paste|cho (?:mình|tôi) xin|chép(?: lại)?|"
               r"trích nguyên văn") and not has(r"create|write|export|save|insert|put|translate|ocr|"
                                               r"tạo|viết(?! gì)|lưu|chèn|dịch|xuất(?! hiện)|đổi|thay"):
            if "pdf" in extensions and office_actions.positions(text, "page") and has(
                    r"wording|text|verbatim|transcribe|nguyên văn|nội dung|chép"):
                return [("pdf_read",)]
            if "pptx" in extensions and office_actions.positions(text, "slide") and has(
                    r"notes?|title|wording|text|ghi chú|tiêu đề|nguyên văn|nội dung"):
                return [("ppt_read",)]
            if "xlsx" in extensions and has(r"values?|contents?|giá trị|nội dung") and office_cells.ranges(text):
                return [("excel_read",)]
    if (has(r"find|show|list|locate|search|which|look through|tìm|liệt kê|xem|tệp nào|tên tệp nào")
            and has(r"files?|filenames?|uploads?|documents|tệp|tập tin")
            and has(r"(?:file)?names? (?:contain|include|match)s?|in (?:the |their )?(?:file)?names?|trong tên|"
                    r"tên (?:tệp nào )?(?:có|chứa)")):
        return [("file_search",)]
    if not has(r"replace|thay thế|find (?:the )?(?:top|bottom|highest|lowest)|rà soát hợp đồng|có thể tìm kiếm") and has(
            r"find|search|locate|look up the (?:exact )?phrase|tìm") and (
            extensions and has(r"that exact phrase|đúng cụm đó") or
            local and has(r"in|inside|within|across|contents?|trong") or
            extensions and has(r"inside|within|across|trong") and not has(r"web|online|domain|site")):
        return [("office_search_content",)]
    if "pptx" in extensions and has(r"slides?|trang chiếu") and has(r"how many|number of|slide count|bao nhiêu"):
        return [("file_info",)]
    if "docx" in extensions and "{{" in text and "}}" in text and has(r"create|make|tạo") and has(
            r"template|mẫu|ở chỗ"):
        return [("word_apply_template",)]
    # In a standalone archive request, the listed documents are inputs.
    if office_actions.package_only(text):
        return [("office_package_files",)]
    workflow = office_workflows.actions(text, workflow_extensions or extensions, urls=urls, local=local)
    if workflow:
        return workflow
    if sources & TABLES and sources & (office_actions.DOCUMENTS - TABLES) and has(
            r"figures?|numbers?|amounts?|totals?|subtotals?|counts?|số liệu|con số|tổng|số tiền|số lượng") and has(
            r"match|agree|consistent|line up|check|compare|verify|khớp|kiểm tra|đối chiếu|so sánh|trùng"):
        return [("office_check_numbers",)]
    if has(r"search the web|web search|tìm trên web"):
        return []
    # A chart may need a named table and a deck referenced only by format.
    if (workflow_extensions and "pptx" in workflow_extensions and has(r"slides?|trang chiếu") and
            has(r"chart|graph|biểu đồ") and has(r"insert|add|place|put|chèn|thêm|đặt")):
        extensions = extensions | {"pptx"}
        if not extensions & (TABLES | {"png"}) and has(r"csv|xlsx|tsv|table|bảng tính"):
            extensions |= workflow_extensions & TABLES
    stages = office_actions.actions(text, extensions, literal=bool(LITERAL.search(original)))
    if ("chart_create",) in stages and ("ppt_insert_chart",) in stages and ("pdf_extract_tables",) not in stages:
        # Preserve an explicitly requested filter or ranking before chart insertion.
        table_steps = basic_actions(extensions & TABLES, has, quoted_types, inserting=True)
        if ("chart_create",) in table_steps:
            at = stages.index(("chart_create",))
            stages[at:at+1] = table_steps[:table_steps.index(("chart_create",))+1]
    if not stages:
        stages = basic_actions(extensions, has, quoted_types)
    # Use concepts only to disambiguate broad reads or recover an unrecognized
    # local request. Do not substitute a different source for a named file.
    if not urls and (not stages or len(stages) == 1 and stages[0][0] in {
            "file_read_text", "word_read", "pdf_read", "excel_inspect", "ppt_read"}):
        mentioned = (quoted_types - {""}) | set(re.findall(r"\.(docx?|xlsx?|pptx?|pdf|csv|tsv|txt|md)\b", text))
        if not (mentioned - extensions):
            name = office_semantics.rerank(text, extensions, literal=bool(LITERAL.search(original)))
            if name:
                tool = operations().get(name)
                if tool and not tool.writes and tool.requires != "web":
                    return [(name,)]
    if stages == [("word_apply_template",)] and office_actions.export_requested(text):
        stages.append(("file_convert",))
    if stages[:2] == [("excel_inspect",), ("data_aggregate",)] and declared_columns(original):
        stages.pop(0)
    if not stages and not urls and extensions in ({"txt"}, {"md"}) and has(r"which|where|when|what|khi nào|ở đâu"):
        if not has(r"web|online|internet|search|create|write|tạo|tìm"):
            return [("file_read_text",)]
    if stages and stages[0] == ("data_filter",) and has(
            r"create|prepare|make|generate|write|draft|include|tạo|lập|viết|soạn|đưa"):
        if has(r"word report|report in word|báo cáo (?:bằng )?word") and ("word_create",) not in stages:
            stages.append(("word_create",))
            if has(r"pdf"):
                stages.append(("file_convert",))
    if (("pdf_extract_tables",) in stages and ("chart_create",) not in stages
            and has(r"chart|graph|plot|biểu đồ") and has(r"create|make|draw|plot|then chart|use (?:it|that) for|turn it into|tạo|vẽ")):
        at = stages.index(("ppt_insert_chart",)) if ("ppt_insert_chart",) in stages else len(stages)
        stages.insert(at, ("chart_create",))
    if office_actions.package_requested(text) and (not stages or stages[-1][0] in {
        "file_convert", "word_edit", "word_find_replace", "word_add_comments", "word_create",
        "ppt_create", "ppt_apply_template", "ppt_insert_chart", "ppt_speaker_notes", "ppt_edit_slide",
        "chart_create", "excel_write", "excel_create", "pdf_fill_form", "pdf_redact", "pdf_extract_tables",
        "pdf_merge", "data_aggregate", "data_filter", "word_apply_template",
    }):
        stages.append(("office_package_files",))
    return stages


def basic_actions(extensions, has, quoted_types, *, inserting=False):
    # Vietnamese "làm" can describe someone's job. Require a concrete output
    # before treating it as a request to create a document.
    create = has(r"create|generate|prepare|build|make|write|draft|export|save|produce|give me|put together|"
                 r"turn .{1,80} into (?:a |an )?(?:\w+ )?chart|"
                 r"tạo|lập|xuất(?! hiện)|soạn|viết(?! gì)|(?<!đã )(?<!đang )lưu|"
                 r"làm (?:(?:giúp|cho) (?:tôi|mình) )?(?:một )?(?:bảng tính|báo cáo|tài liệu|bản trình chiếu|"
                 r"biểu đồ|tệp|file|slide|(?:(?:bản|bài) )?powerpoint|bài thuyết trình)")
    new_file = create and has(office_scope.NEW_FILE)
    word = has(r"docx|word (?:document|file|report|template|doc|memo|(?:welcome )?letter|proposal)|"
               r"(?<!\d )(?<!\d-)word (?:notice|announcement)|"
               r"(?:in|to|as|microsoft|báo cáo|thông báo|tài liệu|văn bản|tệp|bằng) word")
    pdf = has(r"pdfs?")
    convert = has(r"convert|export|save (?:.{1,55} )?as|turn .{0,55}into|chuyển|đổi|xuất(?! hiện)|lưu .{1,55} thành|"
                  r"(?:get|give me|make|create|need|want|save) a pdf (?:copy|version) of|"
                  r"(?:cần|muốn|lưu(?: giúp (?:mình|tôi))?) (?:một )?bản pdf của|"
                  r"can (?:mot )?ban pdf cua|chuyen|xuat|"
                  r"(?:give me|make|create|need|want|get|provide) (?:a |one )?(?:single |printable )?pdf (?:of|from)|"
                  r"(?:would like|['’]d like|want|need) .{1,60} converted (?:to|into)")
    table = bool(TABLES & extensions)
    chart = has(r"chart|graph|plot|visuali[sz]e|biểu đồ|đồ thị")
    rank = has(r"rank|ranking|top|bottom|group(?:ed)? by|aggregate|highest|lowest|xếp hạng|nhóm theo|cao nhất|thấp nhất")
    read = has(r"read|show|inspect|summari[sz]e|extract|display|list|check|what|which|how many|tell me|let me see|page count|"
               r"cho (?:mình|tôi) biết|mấy trang|"
               r"quote|đọc|xem|viết gì|nội dung gì|tóm tắt|trích xuất|trích nguyên văn|liệt kê|kiểm tra|bao nhiêu")
    reference = has(r"files?|uploads?|attachments?|attached|uploaded|this|it|document|tệp|tập tin|đính kèm|tài liệu")
    if extensions and not create and has(r"file size|file info|metadata|how big|kích thước|dung lượng|thông tin tệp|size of"):
        return [("file_info",)]
    if has(r"files?|uploads?|attachments?|documents|tệp|tập tin") and not create and has(_SAVED_FILES):
        if has(r"find|search|named|containing|matching|tìm"):
            return [("file_search",)]
        if has(r"(?:list|show|which|what|liệt kê|xem).{0,35}(?:files|uploads|documents|các tệp|tập tin)|"
               r"(?:những |các )?tệp nào đã lưu|(?:đang|đã) lưu (?:những |các )?tệp nào"):
            return [("file_list",)]
    if (pdf or "pdf" in extensions and (reference or "pdf" in quoted_types)) and has(
            r"merge|combine|join|concatenate|gộp|ghép|nối"):
        return [("pdf_merge",)]
    if "docx" in extensions and has(r"fill|populate|template|điền|biểu mẫu") and has(r"fill|populate|apply|điền|áp dụng"):
        return [("word_apply_template",)]
    # When the requested output is a new report, conversion consumes that report,
    # even if there is an unrelated Word attachment.
    report = table and (rank or has(r"filter|lọc")) and has(r"report|báo cáo")
    if (extensions in ({"xlsx"}, {"pptx"}) and pdf and convert and not report and not chart and not rank
            and not has(r"filter|selected|selection|only|range|sheet (?!hiện tại\b)[\w-]+|slides? \d+|lọc|chỉ|vùng|trang chiếu \d+")
            and has(r"(?:as|to|into|sang|thành|ra|thanh) (?:a |one |một |mot )?(?:single |bản |ban |file |tệp )?pdf|"
                    r"pdf (?:(?:copy|version) )?(?:of|from)|(?:bản|ban) pdf (?:của|cua)")):
        return [("file_convert",)]
    if convert and not report and (("docx" in extensions and pdf) or
                                   (extensions & {"docx", "pdf"} and has(r"txt|plain text|văn bản thuần"))):
        return [("file_convert",)]
    if new_file and not inserting and has(r"powerpoint|pptx?|slide deck|presentation|slides|trình chiếu|bài thuyết trình"):
        return [("ppt_create",)]
    grouping = has(r"by|per|for each|theo|groups?|grouped|cho từng|mỗi")
    metric = r"sum|total|add up|average|mean|count|maximum|minimum|tổng|cộng|trung bình|đếm|lớn nhất|nhỏ nhất"
    aggregate = has(metric)
    subset = table and office_queries.filtered_rows(has, create)
    sort = has(r"sort|sorted by|alphabetically by|sắp xếp")
    if table and office_queries.in_reply(has) and (
            subset or sort or rank or aggregate or has(r"filter|lọc|keep|only|chỉ giữ")):
        return []
    if chart and not rank and has(r"rows total|already (?:aggregated|totaled|summed)|đã (?:được )?tính tổng"):
        aggregate = False
    if chart and not rank and has(r"(?:chart|graph|plot|biểu đồ(?: cột| thanh)?) "
                                  r"(?:(?:of|showing|thể hiện) )?(?:total|count|average|sum|tổng) (?:by|theo)"):
        # In "chart Total by Region", Total is a column and there is no aggregation instruction.
        aggregate = False
    grouped = has(r"group(?:ed)? by|nhóm theo|aggregate") or aggregate and has(
        rf"(?:by|theo) (?:{metric})|(?:{metric}) (?:.{{1,60}} )?(?:by|theo|per|for each|cho từng)")
    if table and not grouped and (sort or subset and not rank):
        return [("data_filter",)] + ([("chart_create",)] if chart else [])
    if table and (rank and (grouping or chart or has(
            r"aggregate|xếp hạng|group by|table|workbook|spreadsheet|highest average|lowest average")) or
                  aggregate and (grouping or rank and has(r"which|nào"))):
        stages = [("excel_inspect",)] if "xlsx" in extensions else []
        stages.append(("data_aggregate",))
        if chart:
            stages.append(("chart_create",))
        if (create or has(r"put|include|insert|đưa|chèn") and has(r"report|báo cáo")) and (
                word or pdf or has(r"report|báo cáo")):
            stages.append(("word_create",))
            if pdf:
                stages.append(("file_convert",))
        return stages
    if chart and table and (create or has(r"plot|visuali[sz]e|draw|vẽ|show|(?:would like|['’]d like|want) an?")):
        return [("chart_create",)]
    if new_file and (word or pdf and has(r"report|document|báo cáo|tài liệu")):
        return [("word_create",)] + ([("file_convert",)] if pdf else [])
    if "xlsx" in extensions and has(r"write|set|update|edit|change|đặt (?:giá trị )?ô|nhập|gõ|dán|"
                                    r"correct (?:the )?cell [a-z]{1,3}\d+ .{0,60}\bto|"
                                    r"ghi|sửa|cập nhật|đổi (?:giá trị )?ô") and has(
            r"cells?|[a-z]{1,3}\d+|ô"):
        return [("excel_write",)]
    if table and has(r"profile|missing values?|values (?:are )?missing|data types|missing data|kiểu dữ liệu|"
                     r"(?:blank|empty) cells|cells (?:are )?(?:blank|empty)|"
                     r"(?:dữ liệu|giá trị) (?:bị )?thiếu|thiếu (?:dữ liệu|giá trị)|ô (?:bị )?(?:bỏ )?trống|"
                     r"trống (?:bao nhiêu|mấy) ô"):
        return [("data_profile",)] + ([("excel_create",)] if create and has(r"export|save|xuất|lưu") else [])
    if (new_file and has(r"excel|xlsx|workbook|spreadsheet|bảng tính")
            or has(r"(?:start|set up) (?:a )?(?:new|fresh) (?:excel|xlsx|workbook|spreadsheet|bảng tính)")):
        # "Export the unpaid orders to Excel" is about the attached rows, and the model would have to type them all again.
        rows = table and (has(TAKES_OUT) or has(PICKS_ROWS) and not has(r"create|make|generate|build|headers?|with (?:the )?columns|tạo|lập|làm|soạn"))
        return [] if rows else [("excel_create",)]
    # Only a matching quoted filename is a read reference. Local scope alone
    # must never authorize using a different attachment or merging old PDFs.
    reference = reference or bool(extensions & quoted_types)
    if "xlsx" in extensions and (read or has(r"range|cells?|sheets?|worksheets?|headers?|trang tính|ô")):
        # Metadata cannot answer a request for cell values and a range read
        # cannot enumerate sheets. Keep alternatives for broad workbook questions.
        if has(r"[a-z]{1,3}\d+|range|cells?|ô"):
            return [("excel_read",)]
        if has(r"sheets?|worksheets?|headers?|column (?:headings?|titles?|names?)|structure|inspect|trang tính|cấu trúc|tiêu đề"):
            return [("excel_inspect",)]
        if has(r"excel|workbook|xlsx|spreadsheet|bảng tính") or reference and len(extensions) == 1:
            return [("excel_inspect", "excel_read", "data_profile")]
    if "pdf" in extensions and (pdf or len(extensions) == 1 and (reference or has(r"pages?|trang"))) and read:
        if has(r"(?:page|trang) (?:số )?\d+"):
            return [("pdf_read",)]
        if has(r"how many|number of pages|page count|inspect|bao nhiêu|số trang|mấy trang"):
            return [("pdf_inspect",)]
        if has(r"read|extract|summari[sz]e|đọc|trích xuất|tóm tắt"):
            return [("pdf_read",)]
        return [("pdf_read", "pdf_inspect")]
    if "docx" in extensions and read and (word or reference and len(extensions) == 1):
        return [("word_read",)]
    if extensions & TEXT_EXTS and read and (has(r"text file|txt|markdown|log file|csv|tsv|tệp văn bản")
                                            or reference and len(extensions) == 1):
        return [("file_read_text",)]
    return []
