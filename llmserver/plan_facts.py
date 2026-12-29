"""Which questions the server looks up on the web before the model says a word.

Asked who composed a song or what the tax allowance is this year, a small model often answers from memory, and wrongly. For a short,
complete question about a fact the server doesn't leave it that choice. Everything else is still the model's own decision: how to do
something, opinions, writing, code, and whatever is about the person, their files or their company."""
import re

from .grounding import unaccented

LONGEST = 200
# "Can you tell me ...?" says nothing about the question itself. This and "ạ" go before the rest is looked at.
_POLITE = re.compile(
    r"^(?:(?:hi|hello|hey|please|ok|so|chào|xin chào|dạ)[ ,.!]+)*"
    r"(?:(?:can|could|would) you (?:please )?(?:tell me|look up|check|find(?: out)?)|(?:please )?tell me|do you know|"
    r"(?:cho|xin|cho phép) (?:mình |tôi |em |anh |chị |tớ )?hỏi(?: là| rằng)?|(?:hãy )?cho (?:mình |tôi |em |anh |chị )?biết(?: là| rằng)?|"
    r"(?:bạn )?có biết|(?:mình |tôi |em )?muốn (?:hỏi|biết)(?: là| rằng)?)[ ,:]+", re.I)
_ENDING = re.compile(r"(?:\s+(?:please|vậy|thế|ạ|nhỉ|không ạ|vậy ạ|thế ạ))*[\s?.!]*$", re.I)
# A complete output instruction is separate from the question. Never send a
# second question, a suggested answer or arbitrary trailing text to search.
_ONE_WORD = re.compile(
    r"[?!.;,]\s+(?:(?:(?:answer|respond|reply|give|return|output)(?: only)?(?: in| with)? |in )?"
    r"(?:(?:just|only|exactly) )?(?:one|1|a single) word(?: only)?|"
    r"(?:chỉ )?(?:trả lời|ghi|trả về)(?: bằng)? (?:một|1) từ)[.!]?$", re.I)
# About the people who talk, something that was shown or said before, or a job to do.
_NOT = re.compile(
    r"\b(?:i|i'?m|i'?ve|me|my|mine|we|us|our|ours|you|your|yours|yourself|he|she|they|him|her|his|their|them|it|its|this(?! (?:week|weekend|month|year)\b)|that|these|those|above|below|"
    r"should|opinion|think|better|best|worth|recommend|suggest|"
    r"write|rewrite|translate|summari[sz]e|explain|compare|calculate|compute|convert|solve|draw|draft|create|generate|make|build|design|plan|list|"
    r"code|function|script|query|regex|formula|error|exception|bug|file|document|attached|spreadsheet|table|column|image|picture|photo|poem|story|essay|email|button|settings?|"
    r"sales|customers?|clients?|invoices?|orders?|revenue|employees?|staff|inventory|doanh (?:thu|số)|khách hàng|nhân viên|đơn hàng|tồn kho|công nợ|"
    r"how much is \d|plus|minus|multiplied by|divided by|what time is|today'?s date|(?:day|date) is today|thứ mấy|mấy giờ rồi|bây giờ là|hôm nay (?:là )?ngày|"
    r"tôi|mình|em|chị|bạn|tớ|chúng ta|chúng tôi|họ|nó|này|kia|ở trên|bên dưới|vừa rồi|nên|hay hơn|tốt nhất|tốt hơn|ý kiến|"
    r"đặt|hẹn|nhắc|gửi|remind|book|schedule|send|viết|dịch|tóm tắt|giải thích|so sánh|tính (?!từ)|soạn|vẽ|lập trình|mã nguồn|hàm|câu lệnh|công thức|lỗi|sửa|tệp|tập tin|đính kèm|bảng tính|hình ảnh|bài thơ|bài văn)\b"
    r"|\b(?:ông|bà|anh|cô) (?:ấy|ta)\b|(?<!nước )(?<!tiếng )(?<!quốc )(?<!người )\banh (?=có|là|thích|muốn|nghĩ)|[`{}<>=]|```", re.I)
_FACT = (r"capital|population|area|height|elevation|length|width|depth|distance|weight|mass|size|speed|temperature|density|currency|colou?r|"
         r"(?:boiling|melting|freezing) point|atomic (?:number|weight|mass)|date|year|name|nationality|birthday|birthplace|age|author|writer|composer|inventor|founder|"
         r"director|president|prime minister|king|queen|mayor|ceo|chairman|price|cost|fee|salary|minimum wage|tax rate|exchange rate|interest rate|rate|deadline|"
         r"time zone|time difference|area code|zip code|postal code|phone number|address|opening hours|official language|national (?:anthem|animal|flower|day)|"
         r"record|score|result|winner|version|release date")
_ENGLISH = re.compile(
    r"^(?:who|whom|whose|when|where)(?:'s)?\b(?! to\b)|^(?:in |on |at |from |to |by )?(?:what|which) (?:year|day|date|month|century|country|countries|city|state|continent|team|"
    r"river|mountain|ocean|sea|lake|planet|language|currency|company|president|king|queen|person|woman|man|time zone|animal|element|colou?r)\b|"
    r"^which\b.{3,80}\b(?:most|\w+est|first|last|largest|won|wins|has|have|is|are|was|were)\b|"
    r"^how (?:many|much|tall|high|long|old|big|large|deep|fast|far|heavy|hot|cold|wide|often)\b(?! (?:to|can)\b)|"
    r"^what(?:'s| is| are| was| were) (?:the |a )?(?:current |latest |new |average |total |official |exact |full |first |last )*(?:" + _FACT + r"|\w+est|most \w+)\b|"
    r"^what do(?:es)? .{1,60} (?:stand for|cost|weigh|mean in)\b|"
    r"^(?:the )?(?:current |latest |official )?(?:" + _FACT + r") (?:of|for|in|between)\b|^(?:the )?(?:largest|smallest|biggest|longest|tallest|highest|deepest|oldest|fastest|first|most \w+)\b.{3,80}\b(?:in|of|to|on)\b|"
    r"\b(?:latest|newest|current) .{0,40}\b(?:version|release|update|model|price|news|score|standings)\b|^(?:latest|newest)\b|"
    r"\bweather\b|\bforecast\b|\bexchange rate\b|\b(?:price|cost) (?:of|today|now)\b|\b(?:today|tomorrow|tonight|yesterday|this (?:week|month|year)|right now)$", re.I)
_VIETNAMESE = re.compile(
    r"\b(?:khi nào|bao giờ|lúc nào|(?:năm|ngày|tháng|thế kỷ|nước|quốc gia|tỉnh|thành phố|châu lục|con sông|ngọn núi|đội|hãng|công ty|vị vua|triều đại) nào|ở đâu|bao nhiêu|bao xa|bao lâu|"
    r"mấy (?:nước|quốc gia|tỉnh|thành phố|người|tuổi|năm|tháng|ngày|giờ|km|mét|bang|đảo|huyện|quận|phường|loại|chương|điều)|được mấy|"
    r"là ngày (?:nào|bao nhiêu|mấy)|còn (?:có )?(?:tên|gọi) (?:gì|là gì)|tên (?:thật |đầy đủ )?là gì|viết tắt của|"
    r"thủ đô|dân số|diện tích|chiều cao|độ cao|màu gì|đơn vị tiền tệ|tác giả|nhạc sĩ nào|(?:lớn|cao|dài|nhỏ|sâu|rộng|đông|đông dân|giàu|nghèo|nhiều|ít|cổ|lâu đời) nhất (?:ở |của )?(?:việt nam|thế giới|châu|đông nam á|nước)|"
    r"lương tối thiểu|lương cơ sở|mức (?:lương|phạt|đóng|hưởng|giảm trừ|thuế|phí|trợ cấp)|thuế suất|lãi suất|lệ phí|học phí|phạt nguội|"
    r"thời hạn|hạn nộp|điều kiện hưởng|hồ sơ (?:thành lập|xin|đăng ký)|thủ tục|số ngày nghỉ|nghỉ (?:phép|thai sản)|làm thêm giờ|thử việc|bảo hiểm (?:xã hội|y tế|thất nghiệp)|thuế (?:thu nhập|gtgt|giá trị gia tăng)|hóa đơn điện tử|nghị định|thông tư|bộ luật|theo luật|quy định (?:về|của|mới)|"
    r"tỷ giá|tỉ giá|giá (?:vàng|xăng|dầu|usd|điện|nước|vé|nhà|đất|bạc|cà phê|tiêu|lúa|gạo|heo|lợn|iphone|samsung|bitcoin)|thời tiết|dự báo|nhiệt độ|"
    r"mới nhất|hôm nay|ngày mai|hôm qua|hiện nay|hiện tại|tuần này|tháng này|năm nay|lịch (?:nghỉ|thi đấu|thi|chiếu|âm)|kết quả (?:xổ số|bóng đá|trận)|bảng xếp hạng|"
    r"số điện thoại|giờ mở cửa|địa chỉ|triệu chứng|nguyên liệu|cách nấu)\b", re.I)
_AI = re.compile(r"(?:^Ai|\bai)(?= (?!cập\b|cũng\b)\w)|\bai$")     # who, not AI
# Typed without accents, only what can't be English or something else.
_PLAIN = re.compile(
    r"\b(?:khi nao|bao gio|nam nao|ngay nao|nuoc nao|o dau|bao nhieu|thu do|dan so|dien tich|luong toi thieu|lai suat|ty gia|ti gia|gia (?:vang|xang|dau|usd)|"
    r"thoi tiet|moi nhat|hom nay|ngay mai|lich nghi|ket qua xo so|cach nau|nghi dinh|thue suat)\b")
_DATED = re.compile(r"\b20[2-9]\d\b")


# What nobody asks their company's database.
_PUBLIC = re.compile(
    r"\b(?:weather|forecast|exchange rate|capital|population|currency|president|prime minister|king|queen|speed of (?:light|sound)|(?:boiling|melting) point|"
    r"invented|discovered|painted|composed|wrote|minimum wage|tax rate|world cup|olympics?|"
    r"thời tiết|dự báo|tỷ giá|tỉ giá|giá (?:vàng|xăng|dầu|usd|điện|bitcoin)|thủ đô|dân số|đơn vị tiền tệ|lương tối thiểu|lương cơ sở|mức (?:phạt|đóng|giảm trừ|trợ cấp)|"
    r"thuế suất|nghị định|thông tư|bộ luật|theo luật|bảo hiểm (?:xã hội|y tế|thất nghiệp)|nghỉ (?:phép|thai sản)|làm thêm giờ|thử việc|sáng tác|phát minh|"
    r"lịch nghỉ|xổ số|bảng xếp hạng|cách nấu)\b", re.I)


def one_word_request(text):
    return len(text) <= LONGEST and _ONE_WORD.search(text.strip()) is not None


def fact_question(text: str, company: bool = False) -> str:
    """The question to look up, without its polite words, or "" if the model should decide.
    company: the company's database can be asked too, so only what can't be in there counts."""
    text = text.strip()
    if len(text) > LONGEST or "\n" in text:
        return ""
    asked = _ONE_WORD.sub("", text).strip()
    while (shorter := _POLITE.sub("", asked, count=1)) != asked:
        asked = shorter
    asked = _ENDING.sub("", asked).strip()
    if not 2 <= len(asked.split()) <= 30 or re.search(r"[?!.;]\s+\S", asked) or _NOT.search(asked.replace("’", "'")):
        return ""       # nothing, or more than one sentence, or about something that only the model can see
    if company:
        return asked if _PUBLIC.search(asked) else ""
    if (_ENGLISH.search(asked) or _VIETNAMESE.search(asked) or _AI.search(asked) or _DATED.search(asked)
            or asked.isascii() and _PLAIN.search(unaccented(asked.casefold()))):
        return asked
    return ""


_WORD = re.compile(r"[^\W_]+(?:[-'’][^\W_]+)*")


def single_word(text):
    """Allow a terminal period or emphasis, but never pick a word out of a list."""
    value = text.strip().removesuffix(".").rstrip()
    if value.startswith("**") and value.endswith("**"):
        value = value[2:-2]
    if _WORD.fullmatch(value):
        return value


def stated_value(question, text):
    """Extract one explicit value for the exact subject, never an unrelated bold word."""
    subject = re.fullmatch(r"what (?:colou?r )?(is|are) (.+)", question, re.I)
    if not subject or len(text) > 500:
        return None
    statement = re.fullmatch(re.escape(subject[2]) + " " + subject[1] +
                             r" (?:(?:typically|usually|generally|commonly) )?(.+)", text.strip(), re.I)
    if statement:
        value = single_word(statement[1])
        if value and value.casefold() not in ("not", "unknown", "uncertain", "unclear"):
            return value
