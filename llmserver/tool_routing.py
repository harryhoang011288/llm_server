"""Conservative English/Vietnamese shortlists for bundled tools only."""
import re
import unicodedata


_SHEET = re.compile(r"\.(?:xlsx|xlsm|csv|tsv)\b", re.I)
_BOOK = re.compile(r"\.xlsx\b", re.I)
_EXPORT = re.compile(r"\b(save|export|download|xuất|lưu|tải xuống)\b")
_VIEW = re.compile(r"\b(show|display|list|view|hiển thị|liệt kê|xem)\b")
_FILTER = re.compile(r"\b(filter|lọc)\b")
_EXPLAIN = re.compile(r"^(?:please\s+)?(?:rewrite|rephrase|paraphrase|explain (?:what|how)|"
                      r"viết lại|viết lịch sự|giải thích (?:công thức|cách))\b")
# "Tổng quan", "tổng hợp" and "tổng thống" are an overview, a summary and a president. "Tổng thể tích" is a total volume.
NOT_A_TOTAL = r"tổng (?:quan|quát|kết(?! quả)|hợp(?! đồng)|thể(?! tích)|thống|giám đốc|bí thư|công ty)\b"
SUM = rf"(?!{NOT_A_TOTAL})tổng|sum(?! up\b)"
_TABLE_RULES = (
    (SUM + r"|total|average|count|top \d+|group by|trung bình|đếm|nhóm theo", "analyze_table"),
    (r"outliers?|profile|correlation|trend|pareto|thống kê mô tả|bất thường|xu hướng|tương quan", "table_insights"),
    (r"reconcile|compare|differences|đối chiếu|so sánh", "compare_tables"),
    (r"merge|append|join|combine|gộp|ghép|nối bảng", "merge_tables"),
    (r"validate|validation|missing values|kiểm tra dữ liệu|giá trị thiếu", "validate_table"),
    (r"pivot|bảng chéo", "pivot_table"),
    (r"dashboard|bảng điều khiển", "excel_dashboard"),
    (r"filter|sort|clean|deduplicate|remove duplicates|lọc|sắp xếp|làm sạch|xóa trùng", "transform_table"),
)
_BOOK_RULES = (
    (r"inspect|list (?:the )?(?:sheets|worksheets)|structure|trang tính|cấu trúc", "inspect_workbook"),
    (r"audit|formula errors?|check formulas?|kiểm tra (?:lỗi )?công thức", "audit_formulas"),
    (r"charts?|biểu đồ", "workbook_charts"),
    (r"preserve|retain|keep formulas|giữ nguyên|bảo toàn", "preserve_workbook"),
    (r"update cells?|edit cells?|cập nhật ô|sửa ô", "edit_workbook"),
)


def _latest(messages):
    for msg in reversed(messages):
        if msg.get("role") != "user":
            continue
        body = msg.get("content")
        if isinstance(body, list):
            body = " ".join(p["text"] for p in body if isinstance(p, dict) and isinstance(p.get("text"), str))
        if not isinstance(body, str):
            return ""
        # Chat serializes notes and attachment previews before the actual request.
        body = body.rsplit("\nCurrent conversation:\n", 1)[-1].rsplit("</file>", 1)[-1]
        if len(body) > 8192 or "<file " in body.casefold():
            return ""
        return " ".join(unicodedata.normalize("NFC", body.casefold()).split())
    return ""


def shortlist(plugins, messages, ctx):
    """Only narrow a confident match. Preserve explicit custom and client functions."""
    text = _latest(messages)
    if not text or len(plugins) < 2:
        return plugins
    files = [f.name for f in getattr(ctx, "files", ())]
    sheet = any(_SHEET.search(f) for f in files)
    book = any(_BOOK.search(f) for f in files)
    custom = {n for n, t in plugins.items() if t.source != "built-in"}
    wanted = set()
    if sheet:
        for pattern, name in _TABLE_RULES + (_BOOK_RULES if book else ()):
            if re.search(r"\b(?:" + pattern + r")\b", text):
                wanted.add(name)
        if "preserve_workbook" in wanted:
            wanted.discard("edit_workbook")
        if _FILTER.search(text) and not _EXPORT.search(text):
            # Viewing a subset is read-only. Keep both for ambiguous transformations.
            wanted.add("analyze_table")
            if _VIEW.search(text) and not re.search(
                    r"\b(sort|clean|deduplicate|remove duplicates|sắp xếp|làm sạch|xóa trùng)\b", text):
                wanted.discard("transform_table")
    if re.search(r"\b(template|mẫu)\b", text) and re.search(
            r"\b(invoice|inventory|expenses?|attendance|hóa đơn|tồn kho|chi phí|chấm công)\b", text):
        wanted.add("excel_template")
    if re.search(r"https?://", text) and re.search(r"\b(read|open|summarize|đọc|tóm tắt)\b", text):
        wanted.add("read_url")
    if re.search(r"\b(convert|đổi|quy đổi|chuyển)\b.*\d", text):
        if re.search(r"\b(usd|eur|vnd|jpy|gbp|cny|aud|cad|sgd|thb|currency|đồng|đô la)\b", text):
            wanted.add("convert_currency")
        if re.search(r"\b(km|kg|m|g|cm|mm|ft|lb|miles?|met(?:er|re)s?|lit(?:er|re)s?|lít|mét)\b", text):
            wanted.add("convert_units")
    if re.search(r"\b(what time|current time|today's date|mấy giờ|hôm nay là ngày)\b", text):
        wanted.add("get_datetime")
    # A year and month can look like subtraction or division. Don't mistake
    # the tail of a larger operand (12003-11987) for a year.
    date_like = re.search(r"(?<!\d)\d{4}[-/](?:0?[1-9]|1[0-2])(?!\d)", text)
    if not date_like and re.search(r"\d\s*[-+*/×÷%]\s*\d|\d+\s*%\s*(?:of|của)\s*\d", text):
        wanted.add("calculator")
    if _EXPORT.search(text):
        if not wanted:
            return plugins
        if "make_file" in plugins:
            wanted.add("make_file")
    if _EXPLAIN.search(text) and not files and not wanted and not re.search(
            r"https?://|\b(and|then|also|và|rồi)\b", text):
        return {n: t for n, t in plugins.items() if n in custom}
    if len(wanted) == 1 and re.search(r"\b(then|afterwards|sau đó|rồi)\b", text):
        return plugins
    if not wanted or not wanted.issubset(plugins) or len(wanted) > 3:
        return plugins
    return {n: t for n, t in plugins.items() if n in wanted or n in custom}
