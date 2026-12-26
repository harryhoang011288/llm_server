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
_ANALYZE = re.compile(rf"\b(?:{SUM}|total|average|count|top \d+|group by|trung bình|đếm|nhóm theo)\b")
# More than a question about a table: no single tool is sure to fit, so all of them stay on offer.
_REARRANGE = re.compile(r"\b(?:sort|clean|deduplicate|remove duplicates|sắp xếp|làm sạch|xóa trùng)\b")
_TABLE_WORK = re.compile(
    r"\b(?:outliers?|profile|correlation|trend|pareto|thống kê mô tả|bất thường|xu hướng|tương quan|"
    r"reconcile|compare|differences|đối chiếu|so sánh|merge|append|join|combine|gộp|ghép|nối bảng|"
    r"validate|validation|missing values|kiểm tra dữ liệu|giá trị thiếu|pivot|bảng chéo|dashboard|bảng điều khiển)\b")
_BOOK_WORK = re.compile(
    r"\b(?:inspect|list (?:the )?(?:sheets|worksheets)|structure|trang tính|cấu trúc|"
    r"audit|formula errors?|check formulas?|kiểm tra (?:lỗi )?công thức|charts?|biểu đồ|"
    r"preserve|retain|keep formulas|giữ nguyên|bảo toàn|update cells?|edit cells?|cập nhật ô|sửa ô)\b")
_TEMPLATE = re.compile(r"\b(?:template|mẫu)\b")
_FORM = re.compile(r"\b(?:invoice|inventory|expenses?|attendance|hóa đơn|tồn kho|chi phí|chấm công)\b")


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
    # A question that also fits a calculator can still be about the database.
    custom = {n for n, t in plugins.items() if t.source != "built-in" or t.requires == "database"}
    wanted = set()
    if _TEMPLATE.search(text) and _FORM.search(text):
        return plugins
    if sheet:
        rows = _FILTER.search(text) and not _EXPORT.search(text)
        # Rows to look at are a question, a table with fewer rows can be a file.
        if (_REARRANGE.search(text) or _TABLE_WORK.search(text) or book and _BOOK_WORK.search(text)
                or _FILTER.search(text) and not (rows and _VIEW.search(text))):
            return plugins
        if rows or _ANALYZE.search(text):
            wanted.add("analyze_table")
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
