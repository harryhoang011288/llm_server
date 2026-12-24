"""Local, read-only reranking in a shared English/Vietnamese concept space.

Each prototype describes a combination of concepts, independent of word order.
Score the closest compatible prototype per operation. Never rank an edit, a
network operation, or the text of an attachment.
"""
import math
import re

from .extract import TEXT_EXTS
from .office_intent import read_request


# Shared features let the two languages use the same operation profiles.
_CONCEPTS = {
    "inventory": r"saved|stored|recent|uploaded|uploads|on file|đã lưu|đã tải lên|gần đây|hiện có",
    "file": r"files?|documents?|attachments?|tệp|tập tin|tài liệu",
    "name": r"filenames?|file names?|tên (?:tệp|file|tập tin)|trong tên",
    "size": r"bytes?|kilobytes?|megabytes?|kb|mb|how (?:big|large|heavy)|file size|dung lượng|kích (?:cỡ|thước)|nặng",
    "metadata": r"metadata|file details|file type|extension|định dạng|thông tin (?:tệp|file)|đuôi (?:tệp|file)",
    "amount": r"count|how many|how long|number of|total|length|bao nhiêu|mấy|số (?:lượng|trang|slide)|đếm|dài",
    "page": r"pages?|trang(?! tính| chiếu)",
    "slide": r"slides?|deck|presentation|trang chiếu|trình chiếu|thuyết trình",
    "notes": r"(?:speaker|presenter)['’]?s? notes?|notes|ghi chú|lời (?:thuyết trình|dẫn)",
    "sheet": r"tabs?|worksheets?|sheets?|trang tính|trang bảng tính|thẻ",
    "headers": r"headers?|column (?:headings?|labels?|names?|titles?)|fields? available|"
               r"tên (?:các )?cột|tiêu đề (?:các )?cột|cột nào|nhãn cột",
    "address": r"[a-z]{1,3}[1-9]\d{0,6}",
    "cell": r"cells?|range|ô|vùng (?:dữ liệu|từ)",
    "column": r"columns?|cột",
    "missing": r"missing|empty|blanks?|unfilled|nulls?|gaps?|omitted|thiếu|(?:để |bỏ )?trống|chưa có dữ liệu",
    "types": r"numeric|data types?|kiểu dữ liệu|dạng số",
    "location": r"where|occurrences?|mentions?|contains?|matches|matching|locations?|visible|appears?|"
                r"ở đâu|vị trí|chỗ nào|xuất hiện|nhắc (?:đến|tới)|có chứa|nằm ở|có (?:đúng )?cụm từ",
    "fields": r"fields?|trường",
    "value": r"values?|giá trị",
    "excerpt": r"characters?|ký tự|excerpt|trích đoạn",
    "scan": r"scans?|scanned|ocr|bản quét|ảnh quét|nhận dạng",
    "content": r"contents?|text|wording|passage|paragraph|verbatim|say[s]?|written|transcribe|"
               r"nội dung|nguyên văn|văn bản|đoạn|ghi gì|viết gì|nói gì|chép lại",
    "review": r"check|review|audit|flag|look for|rà (?:lại|soát)|kiểm tra|soát (?:lại|xem)",
    "structure": r"placeholders?|headings?|sections?|unreplaced|unresolved|skipped levels?|"
                 r"tiêu đề|đề mục|nhảy cấp|giữ chỗ|chỗ trống|cấu trúc",
    "compare": r"differences?|changed|differs?|revisions?|changed between|khác biệt|khác nhau|thay đổi",
    "versions": r"versions?|two copies|revisions?|between|hai (?:bản|tệp)|phiên bản|giữa",
    "summary": r"recap|summari[sz]e|sum up|main points|gist|tóm (?:tắt|lược)|ý chính|điểm chính",
    "mail": r"emails?|e-mail|inbox|mail thread|thư điện tử|chuỗi thư|luồng thư",
}
_PATTERNS = {key: re.compile(r"\b(?:" + pattern + r")\b") for key, pattern in _CONCEPTS.items()}

# Each group is an alternative prototype. Broad concepts (e.g. "file") cannot
# win on their own. Document content depends on the actual uploaded format.
_TABLES = {"csv", "tsv", "xlsx"}
_TEXT = TEXT_EXTS | {"docx", "pdf", "pptx"}
_PROFILES = {
    "file_info": (None, ("file size", "size", "metadata", "slide amount")),
    "file_list": (None, ("inventory file",)),
    "file_search": (None, ("name literal",)),
    "office_search_content": (_TEXT | _TABLES, ("location literal",)),
    "office_extract_fields": (_TEXT | _TABLES, ("fields literal value",)),
    "excel_inspect": ({"xlsx"}, ("sheet headers", "sheet", "headers")),
    "excel_read": ({"xlsx"}, ("address cell", "address", "content cell")),
    "data_profile": (_TABLES, ("missing column", "missing cell", "missing amount", "types column")),
    "pdf_inspect": ({"pdf"}, ("amount page",)),
    "pdf_read": ({"pdf"}, ("page content", "page position", "content", "excerpt", "summary")),
    "pdf_ocr": ({"pdf"}, ("scan content", "scan page")),
    "ppt_read": ({"pptx"}, ("notes", "slide notes", "slide position", "slide content")),
    "word_read": ({"docx"}, ("content", "excerpt", "summary")),
    "word_compare": ({"docx"}, ("compare versions",)),
    "office_check_document": ({"docx", "pdf", "pptx"}, ("review structure",)),
    "file_read_text": (TEXT_EXTS, ("content", "excerpt content", "summary")),
    "email_summarize_thread": (_TEXT, ("mail summary",)),
}
_PROTOTYPES = {op: tuple(frozenset(p.split()) for p in profiles) for op, (_, profiles) in _PROFILES.items()}

# A plausible read does not authorize dropping an edit or a subsequent step.
_OUT_OF_SCOPE = re.compile(
    r"\b(?:web|online|internet|search engine|trên mạng|trên web|then|sau đó|rồi|"
    r"write|set|edit|rename|make|build|generate|create|export|convert|replace|merge|split|save|"
    r"filter|sort|rank|chart|translate|redact|update|insert|add|change|remove|delete|"
    r"viết(?! gì)|tạo|lập|soạn|sửa|đổi|thay thế|chèn|thêm|xóa|chuyển|xuất(?! hiện)|"
    r"gộp|tách|dịch|biểu đồ|lọc|sắp xếp|xếp hạng|nén|zip)\b")


def read_concepts(text):
    """Return shared bilingual features for a possible local read."""
    if _OUT_OF_SCOPE.search(text):
        return None
    return {key for key, pattern in _PATTERNS.items() if pattern.search(text)}


def rerank(text, extensions, *, literal=False):
    """Return the best local read or None for weak, incompatible or competing evidence."""
    if not (read_request(text) or _PATTERNS["review"].search(text) or _PATTERNS["summary"].search(text)):
        return None
    features = read_concepts(text)
    if not features:
        return None
    if literal:
        features.add("literal")
    if re.search(r"\b(?:page|slide|trang(?: chiếu)?) (?:số )?\d+\b", text):
        features.add("position")
    scores = []
    for name, prototypes in _PROTOTYPES.items():
        formats = _PROFILES[name][0]
        if formats is not None and not extensions.intersection(formats):
            continue
        if name == "file_info" and not extensions:
            continue
        # Cosine similarity on binary features, requiring the whole prototype.
        # Extra unrelated concepts reduce confidence, including in mixed requests.
        coverage = max((len(p) for p in prototypes if p <= features), default=0)
        if coverage:
            scores.append((math.sqrt(coverage / len(features)), name))
    scores.sort(reverse=True)
    if not scores or scores[0][0] < 0.55:
        return None
    if len(scores) > 1 and scores[0][0] - scores[1][0] < 0.12:
        return None
    return scores[0][1]
