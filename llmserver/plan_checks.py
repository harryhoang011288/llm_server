"""Small, independent checks for completed plans whose tools may have answered a different question."""
import re

from .plan_values import label_target


def undefined_change(text):
    """Recognize a direct percentage request with a zero denominator."""
    return re.fullmatch(
        r"(?:(?:what is|calculate|compute|find|tính) (?:the )?)?"
        r"(?:percent(?:age)? (?:increase|growth|decrease|change) from|phần trăm (?:tăng|giảm) từ) "
        r"0(?:\.0+)? (?:to|lên|đến|xuống) -?\d+(?:\.\d+)?[.?!]?", text, re.I)


def current_time(text):
    return re.fullmatch(r"(?:what(?: is|'s) (?:the )?|tell me (?:the )?)?(?:exact )?"
                        r"(?:current (?:date|time)|time now)(?: in [\w /+-]{1,60})?[.?!]?", text, re.I)


def limitation(text, tools, web):
    """Give a bounded explanation only when the request itself establishes the limitation."""
    if len(text) > 200:
        return None
    if undefined_change(text):
        return ("Không thể tính phần trăm thay đổi khi giá trị ban đầu bằng 0."
                if "từ" in text.casefold() else "Percentage change from zero is undefined.")
    if not web and "get_datetime" not in tools and current_time(text):
        return "I don’t have access to a live clock to check the current time."
    if "calculator" in tools and re.fullmatch(
            r"(?:(?:calculate|compute|what is|tính) )?-?\d+(?:\.\d+)?\s*[/÷]\s*0(?:\.0+)?[.?!]?", text, re.I):
        return "Phép chia cho 0 không xác định." if text.casefold().startswith("tính") else "Division by zero is undefined."


def corrected_id(question):
    """Only a final, single ID correction with an exact-output directive."""
    match = re.fullmatch(
        r"(?:old (?:id|code)|mã cũ) [\w-]{1,64}\. (?:corrected (?:id|code)|mã đã sửa) ([\w-]{1,64})\. "
        r"(?:return only the corrected (?:id|code)|chỉ trả lời mã mới)[.!]?", question, re.I)
    return match[1] if match else None


def completion_issue(question, answer, completed, tables, sources, results=()):
    """Check the final response after any model repair, without requesting another inference."""
    if not question or len(question) > 1500:
        return None
    if (code := corrected_id(question)) and answer.strip() != code:
        return "The answer does not match the corrected identifier."
    if target := label_target(question):
        if re.sub(r"\s*,\s*", ",", answer.strip()) != target:
            return "The requested labels do not match the supplied values and order."
    if current_time(question) and not sources and "get_datetime" not in completed and re.search(
            r"\b\d{1,2}:\d\d\b|\b\d{1,2}\s*[ap]\.?m\b", answer, re.I):
        return "No clock or source supports the reported time."
    if undefined_change(question) and re.search(r"\d\s*%", answer):
        return "A percentage change cannot use a zero baseline."
    aggregate = re.search(r"\b(?:sum|total|tổng|amount|average|giá trị|trung bình)\b", question, re.I)
    if (tables and "analyze_table" in completed and
            re.search(r"\b(?:highest|lowest|winner|cao nhất|thấp nhất)\b", question, re.I)):
        reads = [s for s in results if re.search(r"^.{1,240}: \d+ rows?\b", s)]
        if reads and all(re.search(r"^.{1,240}: \d+ rows?, 0 match where ", s) for s in reads):
            return "No selected rows support the requested ranking."
    if tables and aggregate:
        if ("analyze_table" in completed and any("**no numbers in that column**" in s for s in results)
                and not any(re.search(r"(?m)^(?:sum|avg|average|mean|min|max) of .+: \*\*[-+\d]", s)
                            for s in results)):
            return "The selected rows supplied no numeric values for this calculation."
        if (re.search(r"\.(?:csv|xlsx?)\b", question, re.I) and re.search(r"\d", answer)
                and "analyze_table" not in completed and not sources):
            return "No table result supports the reported value."
    return None
