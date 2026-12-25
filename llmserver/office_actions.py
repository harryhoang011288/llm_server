"""Shortlists and server-side bindings for review, copy and multi-file actions."""
import re
from pathlib import Path

from .extract import TEXT_EXTS
from .office_intent import LITERAL, mask_literals, mentions_file, named_files

LABELS = {
    "word_edit": "Edit the Word copy", "word_compare": "Compare the Word documents",
    "word_find_replace": "Replace text in a copy", "word_mail_merge": "Create personalized letters",
    "word_add_comments": "Add a Word comment", "pdf_split": "Export individual PDF pages",
    "pdf_extract_tables": "Extract a PDF table", "pdf_ocr": "Recognize a scanned page",
    "pdf_fill_form": "Complete the PDF form", "pdf_redact": "Redact a PDF copy",
    "ppt_read": "Read slides and notes", "ppt_edit_slide": "Edit the presentation",
    "ppt_apply_template": "Apply the slide master", "ppt_insert_chart": "Insert the chart",
    "ppt_speaker_notes": "Set speaker notes", "office_search_content": "Search document contents",
    "office_extract_fields": "Extract labelled fields", "office_check_numbers": "Verify report figures",
    "office_check_document": "Check document structure", "office_package_files": "Package selected files",
}
TABLES = {"xlsx", "csv", "tsv"}
DOCUMENTS = {"docx", "pptx", "pdf"} | TEXT_EXTS
WRITERS = {"docx": {"word_edit", "word_find_replace", "word_add_comments", "word_create", "word_apply_template"},
           "pptx": {"ppt_edit_slide", "ppt_apply_template", "ppt_insert_chart", "ppt_speaker_notes", "ppt_create"},
           "pdf": {"file_convert", "pdf_fill_form", "pdf_redact", "pdf_merge"}}


_ORDINAL = "first second third fourth fifth sixth seventh eighth ninth tenth".split()
_CARDINAL = "one two three four five six seven eight nine ten".split()
_VI_NUMBER = "nhất hai ba tư năm sáu bảy tám chín mười".split()
_NUMBERS = {word: n for words in (_ORDINAL, _CARDINAL, _VI_NUMBER) for n, word in enumerate(words, 1)}
_NUMBERS.update({"đầu tiên": 1, "đầu": 1, "một": 1, "bốn": 4})


def positions(text, kind):
    """Return explicit positions, keeping page and slide references separate."""
    noun = r"(?:page|trang(?! (?:chiếu|tính)))" if kind == "page" else r"(?:slide|trang chiếu)"
    pattern = (rf"\b(?:(\d{{1,6}})(?:st|nd|rd|th) {noun}|({'|'.join(_ORDINAL)}) {noun}|"
               rf"{noun}\s*(?:(?:#|no\.?|number|số|thứ)\s*)?(\d{{1,6}})|"
               rf"{noun} (?:number )?({'|'.join(_CARDINAL)})|"
               rf"{noun} (?:thứ ({'|'.join(_VI_NUMBER)}|bốn)|(đầu tiên|đầu)))\b")
    found = []
    for match in re.finditer(pattern, " ".join(text.casefold().split())):
        value = next(v for v in match.groups() if v)
        found.append(int(value) if value.isdecimal() else _NUMBERS[value])
    return found


# Whole-document operations cannot honor exceptions or exclusions.
EXCLUSION = re.compile(
    r"\b(?:except|excluding|exclude|without|skip(?:ping)?|omit(?:ting)?|(?:leave|leaving|left) out|"
    r"(?:leave|leaving) .{1,50} out|apart from|other than|minus|remove|removing|"
    r"trừ|tru|bỏ qua|bỏ đi|loại bỏ|ngoại trừ|không (?:gồm|lấy|bao gồm|tính)|bo qua|ngoai tru)\b")


def page_number(text, default=None):
    pages = set(positions(text, "page"))
    if len(pages) > 1 or re.search(r"\b(?:pages?|trang) (?:số |number |#)?\d+\s*(?:,|-|–|to|through|and|or|đến|và|hoặc)\s*\d+\b", text, re.I):
        raise ValueError("Please specify one page number.")
    return pages.pop() if pages else default


def ordered_pages(instruction):
    """Bind a page sequence without allowing a model to reorder it or treat a rotation as a page."""
    if EXCLUSION.search(instruction):
        raise ValueError("List only the pages to export.")
    instruction = re.sub(r"\b(?:one page (?:per (?:file|pdf)|each)|each page|mỗi trang (?:một|1) (?:tệp|file|pdf))\b",
                         " ", instruction)

    # Convert a counted prefix to an inclusive range. A sequence marker such
    # as "followed by" denotes the listed order, unlike an inclusive "to".
    def prefix(match):
        count = match[1] or match[2]
        return "pages 1-" + (count if count.isdecimal() else str(_NUMBERS[count]))

    instruction = re.sub(r"\b(?:first (\d{1,5}|" + "|".join(_CARDINAL) + r") pages|"
                         r"(\d{1,5}|" + "|".join(_VI_NUMBER[1:]) + r"|bốn) trang đầu(?: tiên)?)\b", prefix, instruction)
    instruction = re.sub(r"(?<=\d),? (?:followed by|then|rồi(?: đến)?|sau đó(?: là)?) (?=(?:page |trang )?\d)",
                         ", ", instruction)
    explicit = positions(instruction, "page")
    if len(explicit) == 1 and not re.search(r"\d|\b(?:and|or|except|excluding|through|hoặc|và|đến|trừ)\b", instruction):
        return explicit
    match = re.search(r"\b(?:pages?|trang) (?:số |number |#)?(\d{1,5}(?:\s*(?:, *(?:and |và )?|and |và |to |through |đến |[-–])\s*"
                      r"(?:(?:page|trang) )?\d{1,5})*)(?!\d)", instruction)
    if not match or re.search(r"\d|\b(?:pages?|trang|except|excluding|or|hoặc|trừ|ngoại trừ)\b",
                              instruction[:match.start()] + " " + instruction[match.end():]):
        raise ValueError("Specify one ordered page list or inclusive page range.")
    numbers = [int(x) for x in re.findall(r"\d+", match[1])]
    if re.search(r"to |through |đến |[-–]", match[1]):
        if len(numbers) != 2 or not 0 <= numbers[1] - numbers[0] < 50:
            raise ValueError("Specify one ascending range of up to 50 pages.")
        numbers = list(range(numbers[0], numbers[1]+1))
    if len(set(numbers)) != len(numbers) or len(numbers) > 50 or min(numbers) < 1:
        raise ValueError("Specify up to 50 distinct pages starting at page 1.")
    if re.search(r"\b(?:in reverse(?: order)?|reverse the order|theo thứ tự (?:đảo )?ngược|đảo (?:ngược )?thứ tự)\b", instruction):
        numbers.reverse()
    elif re.search(r"\b(?:reverse|reorder|ascending|descending|sort|ngược|tăng dần|giảm dần|sắp xếp)\b", instruction):
        raise ValueError("Specify the exact order of the pages.")
    return numbers


def export_requested(text):
    """An explicit export of a Word result, including a translation or a filled template."""
    return bool(re.search(
        r"\b(?:(?:export|convert|save|turn|xuất|chuyển|lưu)\b.{0,50}\bpdf|"
        r"(?:make|create|give me|include|tạo) (?:a |một )?(?:bản )?pdf|"
        r"(?:as|to|sang|thành) (?:a |an )?(?:pdf|plain text|txt|văn bản thuần)|pdf copy)\b", text))


NATIVE_CHART = re.compile(r"\b(?:editable chart|native chart|biểu đồ (?:có thể )?chỉnh sửa được)\b", re.I)
_REQUEST = (r"^(?:(?:please|kindly|(?:could|can|would|will) you|hãy|vui lòng|nhờ bạn|bạn(?: có thể)?) ){0,3}")
_MOVE_SLIDE = re.compile(
    _REQUEST + r"(?:move|reposition|put|bring|di chuyển|chuyển|chuyen|di chuyen|đưa|dời|kéo) (?:the )?slide ([1-9]\d{0,2}) "
    r"(?:(?:up|down|lên|xuống|len|xuong) )?(?!\d)(?:(?:to|into|đến|sang|tới|về|vào|ra|den|toi|ve) )?"
    r"(?:(?:right|immediately|ngay) )?(?:(before|after|trước|sau) )?(?:the )?"
    r"(?:(?:position|slot|slide|vị trí|vi tri) )?([1-9]\d{0,2})")
_STRUCTURE = re.compile(
    _REQUEST + r"(?:set|change|edit|update|replace|make|đặt|đổi|sửa|thay|cập nhật) (?:the )?(?:word )?"
    r"(?:page |phần |nội dung )?(?:(header|footer|đầu trang|chân trang)(?: text)?|"
    r"(?:table|bảng) ([1-9]\d{0,3}),? (?:row|hàng|dòng) ([1-9]\d{0,3}),? (?:column|cột) ([1-9]\d{0,3})) "
    r"(?:to(?: read| say)?|with|read|say|thành|là|bằng)")


def _edit_clause(text, suffix):
    """Normalize polite wrappers and source references, keeping target constraints intact."""
    # Selection masks the last word of a filename. Binding repeats the match with
    # the exact owned filename removed. Quoted sources may leave a bare preposition.
    text = " ".join(text.split())
    text = re.sub(r"\b(?:in|of|on|trong|của|trên) (?:[\w-]+ ){0,5}\." + suffix + r"\b,?", " ", text)
    text = re.sub(r"^(?:in|trong)\s*,\s*", "", text.strip())
    text = re.sub(r"\b(?:in|of|trong|của) (?=(?:to|with|thành|bằng|đến|sang|về)\b)", "", text)
    text = re.sub(r"\b(?:giúp|giup|cho) (?:mình|tôi|minh|toi)\b", "", text)
    text = re.sub(r"(?:,? (?:for me|please|nhé|nhe|nha|được không)){1,3}[.!?]*$", "", text.strip())
    text = re.sub(r"\b(?:number|số|thứ|thu) (?=\d)|#(?=\d)", "", text)
    text = " ".join(text.strip(" .!?").split())
    if suffix == "docx":
        # In the masked instruction the literal precedes the destination.
        text = re.sub(r"\bput (?:in|into|as) (?:the )?(?:page )?(header|footer)$", r"set \1 to", text)
    return text


def _slide_move(text):
    clause = _edit_clause(text, "pptx").replace("trang chiếu", "slide")
    clause = re.sub(r" (?:of (?:the |this )?(?:deck|presentation)|của (?:bài |bản )?(?:trình chiếu|thuyết trình))$",
                    "", clause)
    clause = re.sub(r"\bplace\b", "position", clause)
    clause = re.sub(r"\b(?:(" + "|".join(_ORDINAL) + r")|([1-9]\d{0,2})(?:st|nd|rd|th)) (slide|position)\b",
                    lambda m: m[3] + " " + (m[2] or str(_NUMBERS[m[1]])), clause)
    clause = re.sub(r"\b(slide|vị trí) (?:thứ )?(" + "|".join(_NUMBERS) + r")\b",
                    lambda m: m[1] + " " + str(_NUMBERS[m[2]]), clause)
    clause = re.sub(r"\b(?:the (?:very )?(?:front|beginning|start)|đầu tiên|đầu)\b", "position 1", clause)
    if move := _MOVE_SLIDE.fullmatch(clause):
        source, relation, target = int(move[1]), move[2], int(move[3])
        # The original anchor shifts one place if the source preceded it.
        if relation:
            if source == target:
                return None
            target += int(relation in ("after", "sau")) - int(source < target)
        return source, target


def actions(text, extensions, *, literal=False):
    """Select operations from the unquoted instruction supplied by route()."""

    def has(pattern):
        return bool(re.search(r"\b(?:" + pattern + r")\b", text))

    steps = []
    if has(r"what is|what are|why|describe how|can you explain|là gì"):
        return []
    if (has(r"search|find|locate|tìm") and has(r"across|inside|contents?|within|trong các|nội dung")
            and not has(r"replace|thay thế")):
        return [("office_search_content",)]
    if has(r"check|verify|validate|reconcile|đối chiếu|kiểm tra") and has(r"figures|numbers|amounts|số liệu"):
        return [("office_check_numbers",)]
    if has(r"check|review|audit|kiểm tra") and has(
            r"placeholders?|formatting|headings?|sections?|định dạng|đề mục|giữ chỗ|cấp tiêu đề"):
        return [("office_check_document",)]
    if "docx" in extensions:
        if literal and _STRUCTURE.fullmatch(_edit_clause(text, "docx")):
            return [("word_edit",)]
        if (has(r"compare|diff|so sánh|differences between|what .{0,30}changed between|điểm khác nhau|"
                r"how did .{0,70}change from|thay đổi.{0,50}so với") and has(
                r"word|documents?|versions?|docx|tài liệu|differences between them|điểm khác nhau giữa|bản gốc")
                or has(r"original|bản gốc") and has(r"second|bản sau") and has(
                    r"what .{0,40}(?:add|delete|remove|change)|(?:thêm|bỏ|xóa).{0,40}nào")):
            stages = [("word_compare",)]
            if has(r"add|insert|leave|attach|thêm|để lại") and has(r"comments?|nhận xét|bình luận"):
                stages.append(("word_add_comments",))
            return stages
        if has(r"mail merge|personalized letters|trộn thư") or (
                extensions & TABLES and has(r"personalized invitations?|thư mời riêng")):
            steps.append("word_mail_merge")
        else:
            # Replacing a whole paragraph sets that one target. Replacing a
            # phrase inside it would require a scoped find operation instead.
            paragraph = has(
                r"replace (?:the )?(?:(?:entire|whole) )?(?:(?:" + "|".join(_ORDINAL)
                + r"|\d+(?:st|nd|rd|th)) )?(?:paragraph|section)|(?:thay|đổi) (?:toàn bộ )?đoạn")
            replace = has(r"replace|thay thế") or literal and has(
                r"(?:swap|change) (?:all|every|each)|(?:change|swap) .{0,40}(?:everywhere|throughout)|"
                r"(?:thay|đổi|doi) (?:tất cả|toàn bộ|hết|mọi|cụm|từ|tat ca|toan bo|het|moi)|"
                r"đổi thành (?:ở )?(?:mọi|toàn)")
            if replace and not paragraph and not has(r"template|biểu mẫu"):
                steps.append("word_find_replace")
            if not steps and (paragraph or has(
                    r"edit|update|rewrite|change|set|replace|sửa|viết lại|đổi đoạn|cập nhật đoạn") and has(
                    r"paragraph|section|đoạn|mục")):
                steps.append("word_edit")
            if has(r"add|insert|leave|attach|thêm|để lại") and has(r"comments?|nhận xét|bình luận"):
                steps.append("word_add_comments")
            if steps and export_requested(text):
                steps.append("file_convert")
    image = extensions & {"png", "jpg", "jpeg"} and "pdf" not in extensions
    scan = has(r"scans?|scanned|image[- ]only|bản (?:quét|scan)|đã quét|dạng ảnh|toàn (?:là )?ảnh")
    if (image or "pdf" in extensions) and (
            has(r"ocr|recognize (?:the )?text|text recognition|nhận dạng|nhận diện (?:chữ|văn bản)")
            or (image or scan) and has(r"read|extract|transcribe|copy (?:the )?(?:printed )?text|"
                                       r"(?:get|pull) .{0,35}text|"
                                       r"đọc|chép|trích|lấy (?:phần )?(?:chữ|văn bản)")):
        steps.append("pdf_ocr")
    if "pdf" in extensions:
        if (has(r"fill|complete|populate|điền") and has(r"forms?|fields?|biểu mẫu|vào trường")
                or has(r"set (?:the )?field\b.{0,60}\bto")):
            steps.append("pdf_fill_form")
        # A quoted target and a masking instruction are both required for
        # Vietnamese paraphrases. A question about an earlier edit is read-only.
        if has(r"redact|black out|che thông tin") or (literal and (
                re.match(r"^(?:(?:please|can you|could you|would you) )*mask\b", text) or
                has(r"che|bôi đen|ẩn") and not has(r"(?<!bản )đã|chưa|còn|xem|kiểm tra") and
                has(r"cụm|nội dung|dòng chữ|vị trí|thông tin|mã|để (?:che|xóa)|mọi chỗ|tất cả"))):
            steps.append("pdf_redact")
        pages = has(r"pages?|trang")
        reading = has(r"text|wording|verbatim|contents?|says?|nội dung|nguyên văn|văn bản|chữ|ghi gì|nói gì")
        page_request = pages and not steps and not has(r"tables?|bảng|fields?|trường")
        output = has(r"(?:new|separate|own|single|one) (?:pdfs?|files?)|(?:as|into|to) a pdf|"
                     r"(?:một )?(?:file|tệp|bản|pdf) (?:pdf )?(?:mới|riêng)|(?:ra|thành) (?:một )?(?:bản )?pdf")
        if (has(r"split|tách") and (pages or has(r"pdf"))) or (
                page_request and not reading and (
                    has(r"extract (?:just |only )?(?:the )?pages?|(?:pull|take) (?:out )?(?:just |only )?(?:the )?pages?|"
                        r"trích (?:xuất )?(?:các )?trang|separate (?:the )?(?:pages?|pdfs|files)|as a separate pdf")
                    or output and has(r"save|export|keep|take|extract|pull|lưu|xuất|lấy|giữ|trích"))):
            steps.append("pdf_split")
        elif page_request and reading and has(
                r"extract|read|tell me|show|copy|pull|what|say|đọc|trích|lấy|xem|ghi gì|nói gì"):
            steps.append("pdf_read")
        if has(r"extract|export|convert|pull|take (?:the )?(?:first |second |third )?table|extracted into|"
               r"trích(?! nguyên văn)|xuất|lấy") and has(
                r"tables?|bảng(?! tính)"):
            steps.append("pdf_extract_tables")
    if has(r"extract|pull(?: out)?|identify|get (?:me )?(?:the )?(?:current )?values?|trích (?:xuất|ra|giá trị)|"
           r"lấy ra|(?:lấy|xin) (?:giá trị|thông tin)") and has(r"fields?|labels?|labelled|labeled|trường|nhãn|giá trị sau"):
        steps.append("office_extract_fields")
    if "pptx" in extensions:
        if _slide_move(text):
            return [("ppt_edit_slide",)]
        if has(r"apply|use|áp dụng|dùng") and (has(r"template|theme|master|mẫu") or text.count(".pptx") == 2):
            steps.append("ppt_apply_template")
        if has(r"rename slide \d+|give (?:the )?slide \d+ .{0,80}new title") or has(
                r"edit|rename|retitle|set|change|update|make the title|sửa|đổi|use as (?:the )?new title") and has(
                    r"title|body|heading|tiêu đề|phần nội dung(?! ghi chú)|text of slide|nội dung (?:của )?(?:slide|trang chiếu)"):
            steps.append("ppt_edit_slide")
        if has(r"insert|add|place|put|chèn|thêm|đặt") and has(r"chart|graph|biểu đồ"):
            if (extensions & TABLES and not NATIVE_CHART.search(text)
                    and ("png" not in extensions or has(r"create|make|generate|tạo"))):
                steps.append("chart_create")
            steps.append("ppt_insert_chart")
        literal_notes = literal and has(
            r"use as (?:the )?(?:speaker|presenter) notes?|dùng (?:câu |đoạn |nội dung )?làm ghi chú")
        if literal_notes or has(r"add|set|write|update|replace|insert|put|change (?:the )?(?:speaker|presenter) notes?|"
               r"(?:đổi|thay)(?: thế)? (?:toàn bộ )?(?:phần |nội dung )?ghi chú|"
               r"thêm|chèn|viết(?! gì)|đặt|cập nhật|ghi vào|ghi(?! chú)|sửa|leave") and has(
                r"(?:speaker|presenter)(?:['’]s)? notes?|slide notes?|ghi chú|"
                r"notes? (?:for|on|to|under|of) (?:the )?(?:slide|\w+ slide)|slide \d+ notes?"):
            steps.append("ppt_speaker_notes")
        if not steps and has(r"read|list|show|what|summari[sz]e|quote|transcribe|đọc|xem|viết gì|"
                             r"cho (?:mình|tôi) xin|chép lại|trích nguyên văn") and has(
                r"slides?|presentation|deck|pptx|powerpoint|trang chiếu"):
            steps.append("ppt_read")
    return [(step,) for step in steps]


# An independent trailing archive instruction can otherwise look like part
# of the Excel value. Only consume a reference to the generated copy, never
# a file name, another assignment or a condition.
_COPY = (r"(?:(?:just |only )?(?:(?:the |this |that )?(?:(?:new|edited|updated|modified|resulting|final|saved|revised) )?"
         r"(?:excel )?(?:workbook|file|copy|spreadsheet|result|output|\.xlsx)|it))")
_VI_COPY = (r"(?:(?:chỉ )?(?:bản sao|bản|tệp|file|bảng tính)(?: excel| \.xlsx)?"
            r"(?: (?:vừa|đã))?(?: sửa| cập nhật| chỉnh sửa| đổi| mới| đó| này)?)")
_ARCHIVE_COPY = re.compile(
    r"(?:[.,;!] +| +(?:and|then|và|rồi|sau đó) +)(?:(?:then|please|sau đó|hãy|rồi)[, ]+){0,2}"
    rf"(?:(?:zip|compress|archive) {_COPY}|"
    rf"(?:send|return) (?:me )?{_COPY} (?:back )?(?:as|in|inside) (?:a )?zip(?: file)?|"
    rf"gửi (?:lại |mình |tôi )?{_VI_COPY} (?:dưới dạng|trong) (?:một )?(?:tệp |file )?zip|"
    rf"(?:put|save|package|bundle|compress) {_COPY} (?:in|into|as) (?:an? |one )?(?:zip(?: file| archive)?|archive)|"
    rf"nén(?: {_VI_COPY})?(?: (?:thành|vào) (?:một )?(?:tệp |file )?zip)?|"
    rf"(?:tạo|lưu) (?:một )?(?:tệp |file )?zip(?: (?:chỉ )?chứa {_VI_COPY})?)"
    r"(?: nhé| giúp (?:mình|tôi))?[.!?]?\s*$", re.I)
_REPORT_PAIR = re.compile(
    r"\b(?:zip (?:just |only )?(?:the )?(?:word|docx) and pdf(?: files| reports| copies| versions)?|"
    r"(?:chỉ )?nén (?:cả )?(?:hai )?(?:(?:tệp|bản|file) )?word và pdf)[.!?]?\s*$", re.I)


def edit_before_zip(question):
    """Return just the original assignment if the user also requests its ZIP."""
    # Non-space masking keeps a quoted value out of the separator before
    # "and zip" while retaining offsets into the case-sensitive request.
    masked = LITERAL.sub(lambda m: "·" * len(m[0]), question)
    if match := _ARCHIVE_COPY.search(masked):
        return question[:match.start()].rstrip()


def package_requested(text):
    if _REPORT_PAIR.search(text):
        return True
    text = re.sub(r"\bzip codes?\b", "postal code", text)
    return bool(re.search(r"\b(?:zip (?:all )?(?:the |these |my )?(?:attached )?(?:files|documents|results|outputs|them|"
                          r"letter and (?:its |the )?(?:existing )?pdf copy|"
                          r"(?:two |both |[0-9]+ )?(?:output |finished |resulting )?(?:workbooks|copies|spreadsheets|files|versions)|"
                          r"[\w-]+ word and pdf copies)|"
                          r"(?:save|create|make|put)\b.{0,80}\b(?:zip|archive)|"
                          r"(?:gom|gói)\b.{0,80}\bzip|(?:package|bundle|archive|compress|nén)\b.{0,80}\b"
                          r"(?:zip|archive|files|outputs|documents|results|tệp))\b", text))


def package_only(text):
    """A ZIP as the direct object differs from a final ZIP of generated outputs."""
    return bool(package_requested(text) and re.match(
        r"^(?:(?:please|can you|could you|hãy|vui lòng) )*(?:put .{1,80} (?:into|in) (?:a |one |a single )?zip\b|"
        r"(?:nén|gom|gói)\b|(?:make|create|put together) (?:a |one )?zip\b)", text)
        and not re.search(r"\b(?:then|also|rồi|sau đó|cell|ô|create slides|export|convert|xuất|chuyển)\b", text))


def extension(file):
    return Path(file["name"]).suffix.casefold().lstrip(".")


def template_pair(request, files):
    """Resolve the design source and destination independently of attachment order."""
    candidates = []
    for file in files:
        name = re.escape(file["name"].casefold())
        for found in re.finditer(r'(?<![\w.-])["“‘\x27]?' + name + r'(?:["”’\x27](?!\w))?', request):
            before, after = request[:found.start()], request[found.end():]
            if (re.search(r"\b(?:template|theme|master|mẫu(?: thiết kế)?)\s+(?:(?:from|in|of|của|từ)\s+)?$", before)
                    or re.match(r"\s+(?:as|làm)\s+(?:a |the )?(?:template|theme|master|mẫu)\b", after)
                    or re.search(r"\b(?:apply|áp dụng)\s+(?:the )?$", before)
                    or re.search(r"\b(?:use|dùng)\s+(?:the )?$", before) and
                    re.match(r"(?:['’]s\b|\s+(?:on|for|cho|to|để)\b)", after)):
                candidates.append(file)
                break
    if len(candidates) > 1:
        raise ValueError("Specify a single source for the slide template.")
    return files[::-1] if candidates and candidates[0] == files[0] else files


def bindings(chat, name):
    """Only current-account files and successful outputs may be used as arguments."""
    request = chat.question
    folded = request.casefold()
    # A filename in a source clause is not an edit value. Keep filenames in
    # value positions, e.g. replace "Draft.docx" with "Final.docx".
    names = {file["name"].casefold() for file in chat.files}
    quoted = []
    for match in LITERAL.finditer(request):
        value = match[0][1:-1]
        if value.casefold() in names and re.search(
                r"\b(?:in|on|from|of|file|document|trong|trên|từ|của|tệp|tài liệu)\s*$",
                request[:match.start()], re.I):
            continue
        quoted.append(value)
    instruction = mask_literals(folded)
    if name in ("word_edit", "word_find_replace", "ppt_edit_slide", "ppt_speaker_notes",
                "pdf_split", "pdf_ocr", "pdf_extract_tables"):
        # Filenames can contain numbers or even slide and page references.
        for filename in sorted(names, key=len, reverse=True):
            instruction = re.sub(r"(?<![\w.-])" + re.escape(filename) + r"(?![\w-]|\.\w)",
                                 Path(filename).suffix, instruction)
        instruction = " ".join(instruction.split())
    outputs = list(chat.results.items())

    def selected(formats=None):
        files = [f for f in chat.files if formats is None or extension(f) in formats]
        named = named_files(folded, files)
        if named:
            return named
        if formats and any(re.search(r"\w\." + re.escape(ext) + r"\b", folded) for ext in formats):
            return []
        if re.search(r"\b(latest|last|mới nhất)\b", folded):
            return files[-1:]
        return files

    def one(formats):
        if len(formats) == 1:
            for tool, result in reversed(outputs):
                if (tool in WRITERS.get(next(iter(formats)), ()) or
                        tool == "document_translate" and extension(result) in formats):
                    return result["file_id"]
        files = selected(formats)
        if len(files) != 1:
            raise ValueError("Attach or name one file of type " + ", ".join(sorted(formats)) + ".")
        return files[0]["id"]

    def number(pattern, default=None):
        found = re.search(pattern + r"\s*(?:#|số)?\s*(\d{1,5})\b", instruction)
        return int(found[1]) if found else default

    bound = {}
    if name == "office_package_files":
        if outputs:
            # Package final copies only. Never include a pre-redaction PDF or the source by default.
            generated = {(n if n in ("invoice_extract", "expense_reconcile", "web_extract_table",
                                      "web_save_sources", "extract_action_items", "project_timeline",
                                      "meeting_minutes", "document_translate") else extension(d)): d["file_id"]
                         for n, d in outputs if "file_id" in d}
            ids = list(generated.values())
            if _REPORT_PAIR.search(instruction):
                if not {"docx", "pdf"} <= generated.keys():
                    raise ValueError("Please specify the generated Word and PDF copies to include.")
                ids = [generated["docx"], generated["pdf"]]
        else:
            letter_pair = re.search(r"\bletter and (?:its |the )?(?:existing )?pdf copy\b", instruction)
            formats = set()
            for pattern, types in [(r"workbooks?|excel", {"xlsx"}), (r"spreadsheets?|bảng tính", TABLES),
                                   (r"word|docx|letters?|bức thư", {"docx"}), (r"pdfs?", {"pdf"}),
                                   (r"pptx|powerpoint|presentations?", {"pptx"})]:
                if re.search(r"\b(?:" + pattern + r")\b", instruction):
                    formats.update(types)
            # Explicit filenames take precedence over general format hints.
            files = selected() if any(n in folded for n in names) else selected(formats or None)
            if (letter_pair or _REPORT_PAIR.search(instruction)) and (
                    len(files) != 2 or {extension(f) for f in files} != {"docx", "pdf"}):
                raise ValueError("Name one Word document and its PDF copy.")
            if not chat.attached and not re.search(r"\b(?:attached|đính kèm)\b", folded) and not any(
                    mentions_file(folded, f["name"]) for f in files):
                raise ValueError("Attach or name the files to include in the ZIP.")
            ids = [f["id"] for f in files]
        if not ids:
            raise ValueError("Choose files to package.")
        return {"file_ids": ids}
    if name in ("word_compare", "ppt_apply_template"):
        files = selected({"docx" if name == "word_compare" else "pptx"})
        if len(files) != 2:
            raise ValueError("Attach two files, original first, or name both files in order.")
        key = "other_file_id" if name == "word_compare" else "template_file_id"
        if name == "ppt_apply_template":
            files = template_pair(folded, files)
        elif re.search(r"\b(?:original|bản gốc)\s+[“\"‘']?" + re.escape(files[1]["name"].casefold()), folded):
            files = files[::-1]
        return {"file_id": files[0]["id"], key: files[1]["id"]}
    if name in ("office_search_content", "office_extract_fields"):
        ids = [f["id"] for f in selected(DOCUMENTS | TABLES)]
        if not ids:
            raise ValueError("Attach the documents to read.")
        bound["file_ids"] = ids
        if name == "office_search_content" and len(quoted) == 1:
            bound["query"] = quoted[0]
        elif name == "office_search_content" and getattr(chat, "prior_query", None):
            bound["query"] = chat.prior_query
        if name == "office_extract_fields":
            bound["recognized_text"] = chat.results.get("pdf_ocr", {}).get("text", "")
            if quoted:
                bound["fields"] = quoted
            elif labels := re.search(
                    r"\b(?:values? of (?:the )?([\w-]+) and ([\w-]+) fields|"
                    r"(?:các |hai )?trường ([\w-]+) và ([\w-]+))\b", request, re.I):
                bound["fields"] = [value for value in labels.groups() if value is not None]
        return bound
    if name.startswith("word_"):
        if name == "word_add_comments" and "word_compare" in chat.results:
            clause = re.split(r"\b(?:add|insert|leave|attach|thêm|để lại)\b", folded)[-1]
            targets = [f for f in selected({"docx"}) if mentions_file(clause, f["name"])]
            if len(targets) != 1:
                raise ValueError("Name the Word document to comment on after the comparison.")
            bound["file_id"] = targets[0]["id"]
        else:
            bound["file_id"] = one({"docx"})
        if name == "word_mail_merge":
            bound["data_file_id"] = one(TABLES)
        if name == "word_find_replace":
            if len(quoted) not in (0, 2) or EXCLUSION.search(instruction) or re.search(
                    r"\b(?:headers?|footers?|đầu trang|chân trang|only|except|excluding|chỉ|ngoại trừ|"
                    r"(?:first|last) (?:match|occurrence)|lần đầu|paragraphs?|sections?|pages?|tables?|"
                    r"đoạn|mục|bảng|trang|case[- ]insensitive)\b", instruction):
                raise ValueError("Replacement applies to all matching body text and table cells only.")
            if len(quoted) == 2:
                bound.update(find=quoted[0], replacement=quoted[1])
        if name in ("word_edit", "word_add_comments"):
            if name == "word_edit" and (struct := _STRUCTURE.fullmatch(_edit_clause(instruction, "docx"))):
                if len(quoted) != 1:
                    raise ValueError("Specify one Word target and one quoted text.")
                target = {"đầu trang": "header", "chân trang": "footer"}.get(struct[1], struct[1])
                return {**bound, "target": target or "table:" + ",".join(struct.groups()[1:]),
                        "paragraph": 0, "section": "", "text": quoted[0]}
            if name == "word_edit" and re.search(r"\b(?:header|footer|đầu trang|chân trang|table|bảng)\b", instruction):
                raise ValueError("Specify one Word target and one quoted text.")
            instruction = re.sub(r"\b(\d{1,5})(?:st|nd|rd|th) paragraph\b", r"paragraph \1", instruction)
            indices = re.findall(r"(?:paragraph|đoạn(?: văn)?)\s*(?:#|số|thứ)?\s*(\d{1,5})\b", instruction)
            if name == "word_edit":
                ordinals = re.findall(r"\b(?:(" + "|".join(_ORDINAL) + r") paragraph|đoạn(?: văn)? thứ ("
                                      + "|".join(_VI_NUMBER) + r"|bốn))\b", instruction)
                paired = ("word_add_comments",) in chat.stages
                # A second literal can be the comment, never a second paragraph edit.
                if (EXCLUSION.search(instruction) or len(quoted) > (2 if paired else 1)
                        or len(indices) + len(ordinals) > (2 if paired else 1)
                        or re.search(r"\b(?:paragraphs|các đoạn)\b|\d+\s*(?:[-–,]|and|or|và|hoặc)\s*\d+", instruction)):
                    raise ValueError("Edit one paragraph at a time.")
                if ordinals:
                    if indices:
                        raise ValueError("Specify each paragraph by number.")
                    indices = [_NUMBERS[en or vi] for en, vi in ordinals]
            index = int(indices[-1 if name == "word_add_comments" else 0]) if indices else None
            if index is not None:
                bound["paragraph"] = index
                if name == "word_edit":
                    bound["section"] = ""
            if name == "word_add_comments" and quoted:
                bound["comment"] = quoted[-1]
            if name == "word_edit" and quoted and index is not None:
                bound["text"] = quoted[0]
    elif name.startswith("pdf_"):
        bound["file_id"] = one({"pdf", "png", "jpg", "jpeg"} if name == "pdf_ocr" else {"pdf"})
        if name == "pdf_split":
            bound["single_pdf"] = bool(re.search(
                r"\b(?:(?:one|a) (?:(?:single|new|separate) ){1,2}pdf|one pdf|(?:as|to|into) a pdf|one (?:pdf )?file|"
                r"its own (?:file|pdf)|"
                r"một (?:bản |tệp |file )?pdf|(?:bản |tệp |file )?pdf (?:mới|riêng)|chung một tệp)\b",
                instruction))
            if re.search(r"\b(?:each (?:page )?(?:in|as|to|into)|each page|per page|one page per|"
                         r"separate (?:files|pdfs)|mỗi trang|từng trang|mỗi (?:file|tệp))\b", instruction):
                if re.search(r"\b(?:single pdf|chung một|duy nhất)\b", instruction):
                    raise ValueError("Choose either one combined PDF or one file per page.")
                bound["single_pdf"] = False
            rotation = re.search(r"\b(?:rotate|xoay)(?: them| các trang)?(?: by)? (90|180|270)\b(?:°| degrees| độ)?", instruction)
            if re.search(r"\b(?:rotate|xoay)\b", instruction):
                if (not rotation or len(re.findall(r"\b(?:rotate|xoay)\b", instruction)) != 1
                        or re.search(r"\b(?:counter|anti|left|ngược|trái)", instruction)):
                    raise ValueError("Specify a clockwise rotation of 90, 180 or 270 degrees.")
                bound["rotate"] = int(rotation[1])
            page_text = instruction[:rotation.start()] + instruction[rotation.end():] if rotation else instruction
            bound["pages"] = ordered_pages(page_text)
        if name == "pdf_ocr":
            if re.search(r"\b(?:pages|all (?:the )?pages|whole (?:pdf|document)|each page|every page|last page|"
                         r"các trang|từng trang|mọi trang|trang cuối|toàn bộ (?:tệp|file|pdf))\b", instruction):
                raise ValueError("OCR reads one page at a time. Specify one page number.")
            bound["page_number"] = page_number(instruction, 1)
            languages = [code for code, pattern in (("en", "english|tiếng anh"), ("vi", "vietnamese|tiếng việt"))
                         if re.search(r"\b(?:" + pattern + r")\b", instruction)]
            bound["language"] = "+".join(languages) or "auto"
        if name == "pdf_extract_tables":
            pages = re.search(r"\b(?:pages?|trang) (\d{1,5})\s*(?:to|through|đến|[-–])\s*(\d{1,5})\b", instruction)
            if pages:
                if (re.search(r"\b(?:pages?|trang)\b", instruction[:pages.start()])
                        or re.search(r"\d|\b(?:pages?|trang)\b", instruction[pages.end():])):
                    raise ValueError("Specify a single page range.")
                bound.update(page_number=int(pages[1]), end_page=int(pages[2]))
            else:
                bound["page_number"] = page_number(instruction, 1)
            bound["table_number"] = number(r"(?:table|bảng)", 1)
            ordinals = [("first", "nhất"), ("second", "hai"), ("third", "ba"), ("fourth", "tư"), ("fifth", "năm")]
            for index, (en, vi) in enumerate(ordinals, 1):
                if re.search(r"\b(?:" + en + r" table|bảng thứ " + vi + r")\b", instruction):
                    bound["table_number"] = index
        if name == "pdf_redact" and quoted:
            bound["terms"] = quoted
        if name == "pdf_fill_form":
            pairs = re.findall(r'["“]([^"”]+)["”]\s*(?:=|:|to|with|as)\s*["“]([^"”]+)["”]', request, re.I)
            if pairs:
                bound["fields"] = dict(pairs)
            elif len(quoted) == 2 and re.search(r"\bset\b.*\bfield\b.*\bto\b", instruction):
                bound["fields"] = {quoted[0]: quoted[1]}
            elif len(quoted) == 2 and re.search(r"\bđiền\s+vào trường(?: có tên)?\b", instruction):
                bound["fields"] = {quoted[1]: quoted[0]}
    elif name.startswith("ppt_"):
        bound["file_id"] = one({"pptx"})
        if name == "ppt_edit_slide" and (move := _slide_move(instruction)):
            if quoted:
                raise ValueError("Move one slide without a separate text change.")
            return {**bound, "slide": move[0], "move_to": move[1], "title": "", "body": ""}
        if (name == "ppt_speaker_notes" and re.search(r"\b(?:use as|dùng .{0,20}làm)\b", instruction)
                and (not quoted or EXCLUSION.search(instruction))):
            raise ValueError("Provide one quoted note.")
        if name in ("ppt_edit_slide", "ppt_speaker_notes") and re.search(
                r"\b(?:move|reposition|di chuyển|dời|chuyển slide|chuyen slide)\b", instruction):
            raise ValueError("Specify a single slide move separately from text edits.")
        indices = positions(instruction, "slide")
        paired = ("ppt_edit_slide",) in chat.stages and ("ppt_speaker_notes",) in chat.stages
        if not paired and name in ("ppt_edit_slide", "ppt_speaker_notes") and len(quoted) > 1:
            raise ValueError("Specify one quoted value for this slide.")
        if paired and name in ("ppt_edit_slide", "ppt_speaker_notes"):
            # The host runs the title edit first even when the user mentioned
            # the notes first. Keep the slide number and literal together.
            notes = re.search(r"\b(?:notes?|ghi chú)\b", instruction)
            title = re.search(r"\b(?:title|heading|rename|body|tiêu đề|phần nội dung)\b", instruction)
            if not notes or not title or len(indices) > 2 or len(quoted) == 1 or len(quoted) > 2:
                raise ValueError("Specify each slide and its new text separately.")
            if notes.start() < title.start():
                indices.reverse()
                quoted.reverse()
        index = indices[-1 if name == "ppt_speaker_notes" else 0] if indices else None
        if index is not None:
            bound["slide"] = index
        if name in ("ppt_edit_slide", "ppt_speaker_notes"):
            # A title and its following note can target different slides.
            if (not index or len(set(indices)) > (2 if paired else 1) or
                    re.search(r"\b(?:or|hoặc|hay)\b|\d+\s*(?:[-–]|to|through|and|đến|và|,)\s*\d+", instruction)):
                raise ValueError("Please specify one slide number for the edit.")
        if name == "ppt_read":
            if index is None and re.search(r"\bslides\b", instruction):
                bound.update(slide=1, count=10)
            elif len(set(indices)) == 1 and not re.search(
                    r"\b(?:starting|following|through|onward|từ|đến|tiếp theo|bắt đầu)\b|"
                    r"\d+\s*(?:[-–]|to|and|và|,)\s*\d+", instruction):
                # A request about one slide must not return the adjacent slides' notes.
                bound["count"] = 1
        if name == "ppt_insert_chart":
            if NATIVE_CHART.search(instruction):
                if not index or len(indices) != 1 or re.search(r"\b(?:filter|sort|top|lọc|xếp hạng|tổng)\b", instruction):
                    raise ValueError("Provide one precomputed two-column table and one slide number.")
                bound["chart_file_id"] = one(TABLES)
            else:
                chart = chat.results.get("chart_create")
                bound["chart_file_id"] = chart["file_id"] if chart else one({"png"})
        if name == "ppt_edit_slide" and quoted:
            if re.search(r"\b(title|heading|rename|tiêu đề)\b", instruction):
                bound.update(title=quoted[0], body="")
            elif re.search(r"\b(?:body|text of slide|nội dung)\b", instruction):
                bound.update(title="", body=quoted[0])
        if name == "ppt_speaker_notes" and quoted:
            bound["notes"] = quoted[-1]
    elif name == "office_check_numbers":
        bound.update(file_id=one(DOCUMENTS - TABLES), data_file_id=one(TABLES))
    elif name == "office_check_document":
        bound["file_id"] = one(DOCUMENTS)
        if quoted:
            bound["required_sections"] = quoted
    return bound


def readout(name, data):
    if name == "word_compare":
        return (data["diff"] or "No text differences.") + ("\nDiff truncated." if data["truncated"] else "")
    if name == "pdf_ocr":
        return data["text"] + ("\nText truncated." if data["truncated"] else "") + "\n\nCheck OCR against the original."
    if name == "ppt_read":
        return "\n\n".join(f'Slide {s["slide"]}\n{s["text"]}\nSpeaker notes\n{s["notes"]}' for s in data["slides"])
    if name == "office_search_content":
        text = "\n\n".join(f'{m["file"]} · {m["location"]}\n{m["snippet"]}' for m in data["matches"])
        return (text or "No matches.") + ("\nFirst 25 matches shown." if data["truncated"] else "")
    if name == "office_extract_fields":
        return "\n\n".join(r["file"] + "\n" + "\n".join(f'- {k} — {v or "missing"}' for k, v in r["fields"].items())
                            for r in data["records"])
    if name == "office_check_numbers":
        if not data["checked"]:
            return "No matching labelled rows. No figures were verified."
        mismatch = "mismatch" if data["mismatches"] == 1 else "mismatches"
        return f'{data["checked"]} rows checked, {data["mismatches"]} {mismatch}.\n' + "\n".join(
            f'- {c["location"]} · {c["label"]} reported {", ".join(c["reported"])}, '
            f'expected {", ".join(map(str, c["expected"]))}' for c in data["checks"] if not c["match"])
    if name == "office_check_document":
        return "\n".join(["Missing heading — " + h for h in data["missing_sections"]] + data["issues"]) or (
            "No issues found in the checked headings and placeholders.")
