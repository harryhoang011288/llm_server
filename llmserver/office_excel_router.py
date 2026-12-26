"""Resolve the requested Excel operation separately from its arguments.

A formatting request with an unknown color still needs the batch editor. The
host must ask for missing details before calling it, never write a cell instead.
"""
import re

from .office_excel_language import fold, intent_words, read_clause, spoken_range
from .office_intent import mask_literals

_ADDRESS = re.compile(r"(?<!\w)[a-z]{1,3}[1-9]\d{0,6}\b")
_FORMULA = re.compile(r"=\s*(?:[a-z]+\s*\(|[a-z]{1,3}\d+ *[-+*/])")
_ADVICE = re.compile(
    r"\b(?:how to|how (?:do|would|should|can|could) (?:i|we|you)|what formula|which formula|what does .{0,40} mean|"
    r"teach|lesson|instructions?|tutorial|advice|in general|conceptually|example|shortcut|help me understand how to|"
    r"show me how|what should|would you recommend|supposed to|could i use|should i|can i use|should we|"
    r"bo qua (?:file|tep)|tung buoc|tu nghi ra|chi minh cach|steps (?:for|to)|explain (?:how to|the difference)|huong dan|chi (?:toi|minh) cach|lam the nao|"
    r"lam sao|vi du|minh hoa|nen dung|nen (?:tao|chen)|phim tat|cong thuc nao|cac buoc|noi chung|"
    r"do not (?:open|read|access|use|touch)|don['’]t (?:open|read|access|touch|use)|without (?:opening|accessing|using)|"
    r"no (?:access|file access|workbook lookup)|ignore|never mind|cancel|scratch that|do nothing|hold off|"
    r"skip the (?:change|file)|keep .{0,25}closed|stop here|disregard|no further action|only asking|"
    r"dung (?:mo|doc|dong vao|lam|truy cap)|khong (?:can |duoc )?(?:doc|mo|truy cap)|(?<!tung )khoan|"
    r"huy|bo qua yeu cau|khong lam nua|dung lai|dung thao tac|chua duoc|chua can|hoi ly thuyet)\b")
_STYLE = re.compile(
    r"\b(?:bold(?:face)?|italic(?:s|i[sz]e)?|underline|font|typeface|shad(?:e|ing)|background|fill colou?r|"
    r"colou?r|(?:green|red|blue|yellow|orange|pink) fill|highlight|freeze|frozen|pane[s]?|pin (?:row|column|the)|wrap(?:ping)?|"
    r"auto[ -]?fit|width|height|widen|resize|align(?:ment)?|cent(?:er|re)|borders?|outline|"
    r"number format|format(?:ting)?|currency|percentages?|decimal places?|rotate|text rotation|"
    r"in dam|boi dam|dam chu|in nghieng|chu nghieng|gach chan|(?<!du lieu )mau|phong chu|co chu|font chu|nen (?:xanh|vang|do|trang)|"
    r"to (?:do|vang|xanh|nen|dam|sang)|(?<!so )co dinh|ghim|dong bang|ngat dong|xuong dong|can (?:giua|trai|phai|le)|"
    r"canh (?:giua|trai|phai)|do rong|rong cot|chieu cao|duong vien|ke (?:vien|khung|bang)|dong khung|"
    r"dinh dang|kieu tien|chu so thap phan|xoay chu|to dam)\b")
# Require an action and target for styling. "Show negatives in red" may
# qualify an earlier formatting instruction; "show me the red cells" is a read.
_FORMAT_ACTION = re.compile(
    r"\b(?:format(?! (?:of|in the answer))|apply|widen|resize|right-align|center|centre|align|bold|wrap|"
    r"shade|highlight|freeze|change the (?:width|height)|make .{1,45} (?:wide|bold)|use thousands separators|"
    r"dinh dang|can (?:trai|phai|giua)|chinh do rong|dat do rong|in dam|to mau|ke vien|xuong dong)\b")
_CALC_QUESTION = re.compile(
    r"\b(?:standard deviation|percentile|variance|shortfall|how (?:big|wide) is the gap|"
    r"how much (?:did|do|have|are|was|were|would|will|went)|how many of .{1,25} (?:are|have) missing|"
    r"(?:ngay|thang|nam|nhom|nguoi) nao .{1,35} nhat|nhieu (?:tien|don hang|giao dich|chuyen) nhat|tinh chung ca bang|"
    r"(?:what|which|who) .{0,32}(?:most|least|highest|lowest)|"
    r"how many .{1,42}(?:above|below|over|under|more than|exceed|negative|positive)|"
    r"share of|percentage (?:change|increase|decrease)|what percent|more than once|"
    r"phan vi|do lech chuan|phuong sai|chenh lech|(?:doanh thu|chi phi|loi nhuan) .{0,36}bao nhieu|"
    r"bao nhieu .{1,32}(?:cao hon|thap hon|vuot|duoi|tren|am|duong)|"
    r"tang truong|xuat hien nhieu lan|tong cong|phan tram (?:tang|giam))\b")
_FORMAT_TARGET = re.compile(
    r"\b(?:columns?|rows?|headers?|heading|cell[s]?|range|cot|hang|dong|tieu de|gia tri am|negative values|vung)\b")
_STAT = re.compile(
    r"\b(?:sum|subtotal|total(?:s)?|average|median|mean|mean value|add (?:up|together)|combined|altogether|"
    r"min(?:imum)?|max(?:imum)?|highest|lowest|largest|smallest|shortest|longest|biggest|how far|"
    r"occur on more than one|distinct|unique|duplicates?|deduplicated|repeated|reused|more than once|twice|no repeats|most often|"
    r"fraction|percentage of|how many|how much|how (?:high|low)|count|"
    r"tong(?! quan)|cong (?:[a-z]{1,3}[0-9]+|ca|lai|het|don|cot|vung|giup|tat ca)|trung binh|binh quan|trung vi|"
    r"thap nhat|cao nhat|nho nhat|lon nhat|ngan nhat|dai nhat|nhieu nhat|it nhat|"
    r"co may|re nhat|cong (?!thuc)|lap|lap lai|khac nhau|khong trung|trung lap|bi trung|nhieu hon mot|hai lan|trung du|bao nhieu|dem|ti le|ty le|bao nhieu phan tram)\b")
_CALC = re.compile(r"\b(?:how many (?!rows?|columns?|sheets?|tabs?|records?)\w+ (?:did|have|are|do)|"
                   r"total|sum|average|median|maximum|minimum|grand total|trung binh|trung vi|tong (?!quan)|"
                   r"highest|lowest|shortest|longest|smallest|largest|how many .{1,30} (?:in|have|are|were)|"
                   r"(?:count|dem) .{1,40} (?:where|co|if)|fraction of|percentage of|"
                   r"distinct|unique|most often|deduplicated|subtract|recur|duplicates?|lap lai|duy nhat|trung lap|"
                   r"khac nhau|khong trung|bi trung|bi lap|hai lan|cao nhat|thap nhat|re nhat|lon nhat|nho nhat|"
                   r"ngan nhat|dai nhat|cong .{1,40} theo|co (?:may|bao nhieu) .{1,30} (?:am|hon|bi|co|lap)|"
                   r"bao nhieu phan tram|moi .{1,30} co may|nhieu (?:lop|don|lan) nhat|trung du)\b")
_AUDIT = re.compile(r"\b(?:formulas?|formulae|cong thuc|broken references?|reversed subtraction|"
                    r"tham chieu|trace (?:its|the) inputs|lan nguoc|phep tru)\b")
_PROJECT = re.compile(r"\b(?:if|hypothetically|what[- ]if|suppose|project(?:ed)?|projection|imagine|forecast|would|considering|du kien|dang tinh|"
                      r"simulate|model|estimate|preview|gia su|gia dinh|du bao|neu|xem truoc|tinh thu|mo phong|uoc tinh)\b")
_PROJECTION = re.compile(r"\d+(?:[.,]\d+)? *(?:%|percent\b|phan tram\b)")
_FILE = re.compile(r"\b(?:xlsx|new (?:workbook|spreadsheet|file)|separate (?:workbook|spreadsheet|file)|"
                   r"excel (?:file|workbook|extract|download|export)|file excel|bang excel|xuat ra excel|tep excel|tep rieng|file rieng|bang tinh moi|second workbook)\b")
_EXPORT = re.compile(r"\b(?:save|export|extract|make|create|give me|pull|send me|i (?:need|want)|i['’]d like|copy|"
                     r"giu lai|(?<!san )xuat|luu|tach|trich|loc|tao|cho (?:toi|minh)|lay|(?:toi|minh) can)\b")
_CONDITION = re.compile(r"[<>]|\b(?:where|with (?:only|just)|only|matching|between|above|below|filter|equal|dated .{1,45} through|"
                        r"at (?:most|least)|whose|greater|less|over|under|trong khoang|loc|chi (?:gom|lay|giu)|"
                        r"lon hon|nho hon|tren|duoi|it nhat|toi da|cac (?:dong|hang)|bang|vuot|tu .{1,40} den)\b")
_INSPECT = re.compile(r"\b(?:used (?:area|range)|dimensions|last used (?:row|column)|"
                      r"column (?:labels|letters|headings)|sheet tabs|number of worksheets|"
                      r"tieu de (?:cac )?cot|ten (?:cot|cac trang|trang tinh)|kich thuoc|vung (?:da dung|du lieu)|"
                      r"chu cai tung cot|cot cuoi|dong cuoi cung|cac tab|bao nhieu (?:trang tinh|sheet))\b")
_READ = re.compile(r"\b(?:show|read|tell|paste|quote|what|which|transcribe|look at|displayed|"
                   r"xem|doc|chep|cho (?:minh|toi)|hien thi|ghi gi|noi dung|gia tri)\b")
_NO_OUTPUT = re.compile(r"\b(?:do not|don't|don’t|without|khong (?:can |duoc )?(?:sua|tao|ghi|luu|xuat)|"
                        r"dung (?:sua|tao|ghi|luu|xuat)|no edits|no changes|in chat|trong chat|preview|xem truoc)\b")


def calculated_values(text):
    """Only an explicit request for values opts in to reading supported arithmetic as numbers."""
    words = fold(mask_literals(text))
    return (not re.search(r"\b(?:formulas?|cong thuc|verbatim|nguyen van|as written|literal)\b", words)
            and bool(re.search(r"\b(?:computed (?:values?|results?)|calculated values?|values from|"
                               r"(?:value|figure) (?:currently )?displayed|displayed (?:figure|value)|"
                               r"(?:chep|dan) (?:lan luot |lai )?(?:cac )?gia tri|gia tri (?:dang )?hien thi)\b", words)))


def read_only(text):
    """An example expression or requested answer format never authorizes a workbook edit."""
    if len(text) > 1800:
        return
    words = fold(mask_literals(text))
    if re.search(r"\b(?:export|save|create|write (?:to|into)|insert|replace|put|update|enter|set|fill down|"
                 r"tao|chen|dat|dien|nhap|ghi vao|xuat (?!hien)|luu|cap nhat|sua)\b", words):
        return
    if _FORMULA.search(words) and re.search(
            r"\b(?:review|audit|check|explain|verify|is this|is it|kiem tra|xem giup|ra soat|"
            r"giai thich|dung khong|co dung|dung hay sai)\b", words):
        return "data_analyze"
    if re.search(r"\b(?:sum|total|tong)\b.{1,55}\b(?:divided by|over|chia cho)\b.{0,15}\b(?:sum|total|tong)\b", words):
        return "data_analyze"
    if not _ADDRESS.search(words):
        return
    if (re.search(r"\b(?:raw|unformatted|original) (?:value|number|text)|\b(?:so|gia tri) (?:goc|tho)\b", words)
            and re.search(r"\b(?:without|ignoring|ignore|bo qua|khong can)\b.{0,40}\b(?:format(?:ting)?|dinh dang)\b", words)):
        return "excel_read"
    if (_READ.search(words) and re.search(
            r"\b(?:(?:include|including|keep|retain|giu|ke ca) .{0,40}(?:duplicates?|repeated|repeats|bi lap|trung lap)|"
            r"ghi (?:kem|ro) (?:ca )?(?:dia chi|ten o)|with (?:their|the) (?:cell )?addresses)\b", words)):
        return "excel_read"


_REVIEW = re.compile(
    r"\b(?:formulas?|references?|cong thuc|tham chieu)\b")
_REVIEW_VERB = re.compile(
    r"\b(?:check|trace|review|audit|explain|verify|spot|drifted|discrepancy|"
    r"kiem tra|doi chieu|giai thich|sai|lech|do cac|khong khop)\b")
_BUSINESS_QUESTION = re.compile(
    r"\b(?:break[ -]even|projected|forecast|projections?|estimate|how many more|how much \w+ do|"
    r"(?:work out|calculate) .{0,60}(?:per|each)|how many .{1,60} should we|"
    r"when (?:do|will) we .{0,40}(?:below|above|reach)|"
    r"du kien|uoc tinh|hoa von|tiet kiem|ngan sach|von|chi phi .{0,40}(?:moi|tung)|"
    r"bao nhieu (?:ve|tien|von|nguoi)|(?:vuot|du|con|duoc|khoang) bao nhieu|trung vi)\b")
_FILE_CHANGE = re.compile(
    r"\b(?:export|save|download|create|edit|update|insert|enter|put|set|write|replace|change|add|format|"
    r"filter|sort|rank|top|xuat (?!hien)|luu|tao|chen|dien|nhap|dat|ghi vao|cap nhat|thay doi|dinh dang|"
    r"loc|sap xep|xep hang|bieu do|chart|pivot|pdf|docx|pptx|csv|other file)\b")


def workbook_question(text):
    """Recognize an audit or forecast about a named workbook even in a hypothetical question."""
    words = fold(mask_literals(re.sub(r"\b(?:khoản|khoảng|giá nhập|xuất hóa đơn|dùng số liệu)\b", " ", text)))
    if (_FILE_CHANGE.search(words) or _ADVICE.search(words) or re.search(
            r"\b(?:how to|how do i|example|can i|should i|walk me through how|explain how to|"
            r"ignore|without|closed|never|do not|don't|tips|guide|tutorial|cach|nen|khong can|"
            r"instructions|possible|instead of|file size|verbatim|nguyen van|as written|chinh xac)\b", words)):
        return False
    return bool((_REVIEW.search(words) and _REVIEW_VERB.search(words) and re.search(
        r"\b(?:check|audit|trace|review|verify|spot|kiem tra|xem|doi chieu|do cac)\b", words))
        or (_BUSINESS_QUESTION.search(words) and re.search(
            r"\b(?:how many|how much|when|what|calculate|work out|tinh|bao nhieu|may|nao)\b", words)))


def _batch_request(words, cell):
    """Select the editor for a requested rule or layout. Binding still requires a complete change."""
    if re.search(r"\b(?:so co dinh|current value|in (?:my|the|your) (?:answer|reply|response)|"
                 r"xuong dong sau|khi tra loi|tra loi|co nhung gi|trong chat|in chat|as displayed|as shown)\b", words):
        return False
    if not (cell or _FORMAT_TARGET.search(words) or "xlsx" in words):
        return False
    return bool(
        re.search(r"\b(?:drop[ -]?downs?|pick ?lists?|data validation|only accepts?|danh sach (?:chon|tha xuong)|"
                  r"menu xo xuong|xac thuc du lieu|chi nhan|chi chon duoc)\b", words)
        and re.search(r"\b(?:add|give|turn|make|insert|create|apply|set|lam|tao|chen|them|dat|thiet lap)\b", words)
        or re.search(r"\b(?:add|fill|insert|enter|place|put|write|make|set|chen|them|dat|dien|nhap)\b"
                     r".{0,100}\b(?:formulas?|cong thuc)\b", words)
        and not re.search(r"\b(?:as text|literal|check|review|explain|kiem tra|chuoi|giai thich)\b", words)
        or re.search(r"\b(?:format|apply|change|freeze|wrap|bold|shade|set up|dinh dang|to mau|co dinh|"
                     r"xuong dong|in dam|can giua)\b", words)
        and re.search(r"\b(?:conditional formatting|freeze|wrap|bold|italics?|fill|decimals|currency|"
                      r"dinh dang co dieu kien|xuong dong|in dam|in nghieng|nen|co dinh)\b", words))


def classify(text, ordinary):
    """Prefer unambiguous task words over generic cell, chart, or new file cues."""
    if len(text) > 1800 or len(ordinary) > 1 and ordinary != [("excel_inspect",), ("data_aggregate",)]:
        return
    words = intent_words(mask_literals(spoken_range(text)))
    if _ADVICE.search(words) or re.search(r"\b(?:chart|bieu do|pivot|dashboard|docx|pptx|pdf|web|"
                                         r"rank|xep hang|summarize by|gop theo|top \d+|data profile)\b", words):
        return
    # Grouping language and a source ending in .xlsx are not output instructions.
    # An explicit ranked report, grouping command or save request keeps the existing workflow.
    if (re.search(r"\b(?:xuat|luu|export|save)\b", words) and not _NO_OUTPUT.search(words)
            and re.search(r"\b(?:nhung dong co|rows where|rows marked)\b", words)
            and _FILE.search(words) and not re.search(r"\b(?:rank|sort|sap xep|xep hang|nhom|group)\b", words)):
        return "data_filter"
    if not _FILE_CHANGE.search(words):
        if (ordinary == [("office_search_content",)] and re.search(
                r"\b(?:average|mean|median|minimum|maximum|trung binh|trung vi)\b", words)
                and re.search(r"\b(?:for (?:orders|rows|records) with|cho (?:cac|nhung) (?:dong|don|hang) co)\b", words)):
            return "data_analyze"
        if re.search(r"\b(?:list each once|each value once|moi gia tri .{0,12}mot lan)\b", words):
            return "data_analyze"
        if re.search(r"\b(?:sum|total|average|median|mean|minimum|maximum|tong(?! quan)|trung binh|trung vi|lon nhat|nho nhat)\b", words) and re.search(
                r"\b(?:break out|breakdown of|broken down by|per order by|theo tung|trong tung|cho tung)\b", words):
            return "data_analyze"
    if ordinary in ([("excel_create",)], [("excel_inspect",), ("data_aggregate",)]):
        from .office_intent import read_request
        if ((read_request(text) or re.search(r"\b(?:who|ai)\b", words)) and (_STAT.search(words) or _CALC.search(words))
                and not re.search(r"\b(?:export|save|download|create|make|build|prepare|generate|new|separate|"
                                  r"rank|ranking|top|bottom|group by|aggregate|sort|report|summary table|"
                                  r"luu|xuat (?!hien)|tai ve|tao|lap bang|rieng|xep hang|nhom theo|sap xep|"
                                  r"bang tong hop|bao cao|(?:tep|file|bang tinh) moi)\b", words)):
            return "data_analyze"
    cell = _ADDRESS.search(words)
    if not _NO_OUTPUT.search(words) and not re.search(
            r"\b(?:what|which|how|why|did|does|is there|can i|(?<!to )read|show me|quote|verbatim|exactly|"
            r"nguyen van|trong cau tra loi|doc|xem|nhu the nao|co phai|giu nguyen dinh dang)\b", words):
        if _batch_request(words, cell):
            return "excel_batch"
        if (cell or _FORMAT_TARGET.search(words)) and (
                _FORMAT_ACTION.search(words) and re.search(
                    r"\b(?:number format|decimal places?|width|height|wrapping|borders?|thousands separators|"
                    r"(?:navy|blue|yellow|pink|green|red) fill|do rong|chieu cao|hang nghin|dinh dang co dieu kien|"
                    r"can (?:trai|phai|giua)|duong vien|ngat dong)\b", words)):
            return "excel_batch"
        if cell and _AUDIT.search(words) and re.search(
                r"\b(?:insert|enter|place|write|put|set|add|chen|nhap|viet|dat|dien|ghi) "
                r"(?:.{0,32} )?(?:formulas?|cong thuc)\b", words) and not re.search(
                    r"\b(?:check|audit|review|inspect|verify|explain|as text|literal|kiem tra|giai thich|chuoi)\b", words):
            return "excel_batch"
    if cell and ordinary and ordinary[0][0] in ("excel_read", "excel_write") and (
            re.search(r"\b(?:chinh xac|exactly|as written|verbatim|as is|nguyen van)\b", words)
            or re.search(r"\b(?:nhap|enter|replace|update|set|ghi chu|cap nhat)\b", words)
            and mask_literals(text) != text and not _FORMULA.search(words)):
        return
    span = bool(cell and ":" in words)
    if unrelated_percentage(words):
        return
    if re.search(r"\b(?:chi dung|only use|just use|these numbers|how many days does|just these)\b", words):
        return
    if not re.search(r"\b(?:save|export|write|set|insert|enter|replace|(?<!did we )make|create|rank|sort|filter|"
                     r"luu|xuat (?!hien)|chen|ghi vao|tao|thay|sua|loc|sap xep|xep hang|copy|paste|verbatim|"
                     r"nguyen van|exactly|no calculation|do not calculate|khong tinh|column names|ten cot|used range|"
                     r"(?:worksheet|sheet|tab)s? (?:has|contains|are)|(?:may|bao nhieu) (?:tab|sheet|trang tinh)s?)\b", words):
        if (not cell or span) and _CALC_QUESTION.search(words) and not re.search(r"\b(?:price of|in cell|gia tri o)\b", words):
            return "data_analyze"
        if _AUDIT.search(words) and (cell or _FORMAT_TARGET.search(words)) and re.search(
                r"\b(?:broken references?|investigate|audit|mistakes?|errors?|trace|ra soat|nham|sai dong|de len|tham chieu loi)\b", words):
            return "data_analyze"
    if ordinary == [("data_profile",)] and re.search(
            r"\b(?:sum|total|mean|average|median|tong|trung binh|trung vi)\b.{1,60}\b(?:where|when|khi|voi dieu kien)\b", words):
        return "data_analyze"
    if ordinary == [("data_profile",)] and not re.search(r"\b(?:distinct|unique|khac nhau|subtract|tru tong)\b", words):
        return
    if not cell and re.search(r"\b(?:vung da su dung|may hang va cot|each numeric column|how many tabs|tong so trang tinh|co may the|tung cot|"
                              r"ten cac tab|sheet count|number of tabs|bao nhieu tab)\b", words):
        return
    if ordinary == [("excel_inspect", "excel_read", "data_profile")]:
        ordinary = [("excel_inspect",)]
    if ordinary == [("excel_read",)] and _AUDIT.search(words) and not (_PROJECT.search(words) or _FORMULA.search(words)):
        if not re.search(r"\b(?:check|audit|why|review|explain|trace|doi chieu|kiem tra|giai thich|sai|nham|loi)\b", words):
            return
    if ordinary == [("file_info",)] and _INSPECT.search(words) and not cell:
        return "excel_inspect"
    if not cell and (ordinary == [("excel_inspect",)] and _INSPECT.search(words) or re.search(
            r"\b(?:how many (?:of the )?(?:work)?sheets?|(?:work)?sheet (?:names|count)|number of tabs|"
            r"(?:may|bao nhieu) (?:tab|trang tinh)|ten (?:tung tab|cac cot)|bao nhieu trang tinh)\b", words)):
        return
    if ordinary == [("excel_write",)] and re.search(r"\b(?:cap nhat|dat o|set|enter|replace|change)\b", words):
        if not _STYLE.search(words) and not _FORMULA.search(words):
            return
    saving = bool(_EXPORT.search(words) and _FILE.search(words))
    if _FORMULA.search(words) and cell and not _NO_OUTPUT.search(words) and not re.search(
            r"\b(?:as text|literal|exact text|verbatim|chuoi|van ban|nguyen van|did|has|if i|whether|if you)\b", words):
        if re.search(r"\b(?:add|set|make|enter|write|insert|put|use|place|need|apply|fill|"
                     r"create|have|want|i[’\x27]d like|save|tao|nhap|chen|dat|dien|ghi|viet|luu|them|dung|cho|gan)\b", words):
            return "excel_batch"
    if re.search(r"\b(?:column|cot) [a-z]\b", words) and re.search(r"\b(?:distinct|different|khac nhau)\b", words):
        return "data_analyze"
    if cell and span and re.search(r"\b(?:count|dem)\b.{0,48}\b(?:zero|bang 0|equal to 0)\b", words):
        return "data_analyze"
    if cell and re.search(r"\b(?:ghi ten gi|ngay ghi tai|ghi gi vay)\b", words) and not re.search(
            r"\b(?:sua|doi|thay|luu|xuat|ghi vao|cap nhat)\b", words):
        return "excel_read"
    if re.search(r"\b(?:answer|reply|show|read|tell me|give me|what|i see|cho minh xem|xem|tra loi|hien thi)\b", words) and (
            ordinary and ordinary[0][0] in ("excel_read", "excel_inspect", "data_profile")):
        if not _STAT.search(words) and not _AUDIT.search(words) and not _PROJECTION.search(words):
            return
    if saving and re.search(r"\bpull out .{1,100} and save\b", words) and not _NO_OUTPUT.search(words):
        return "data_filter"
    if (saving and _CONDITION.search(words) and not _NO_OUTPUT.search(words)
            and not re.search(r"\b(?:sort|sap xep|profile|pivot|group by|aggregate|nhom theo|theo tung|blanks?|missing|check)\b", words)):
        return "data_filter"
    if (_PROJECT.search(words) or re.search(r"\b(?:du kien|thi sao|se la|ke hoach)\b", words)) and _PROJECTION.search(words):
        return "data_analyze"
    if _STYLE.search(words) and (cell or _FORMAT_TARGET.search(words)) and not _NO_OUTPUT.search(words):
        if not re.search(r"\b(?:what|which|explain|does|did|how|why|as (?:shown|displayed)|dung hay sai|"
                         r"show|nguyen van|cho minh xem|xem cac|outline the structure|round|trong cau tra loi|xuong dong sau|"
                         r"ghi duoi dang|giu nguyen dinh dang|giu dung|theo dinh dang|dang co|co phai|chua)\b", words):
            return "excel_batch"
    if re.search(r"\b(?:correct|change|overwrite|revise|fix|amend|edit|chinh lai|chinh sua)\b", words):
        return
    # In-chat computations must never silently become file-producing grouping or filtering calls.
    explicit_output = re.search(r"\b(?:export|save|as (?:a |an )?(?:new )?(?:excel|xlsx)|create|file excel|"
                                r"xuat (?!hien)|luu|tao|ghi vao|xep hang|rank|sap xep|sort|group by|nhom theo)\b", words)
    if (_CALC.search(words) or re.search(r"\b(?:loc trung|add .{1,30} together|occur on more than one)\b", words)) and (
            not explicit_output and not re.search(
                r"\b(?:chart|top|make|build|prepare|filter|save|tach|where .{1,40} into|worksheet names|columns|"
                r"blank|missing|sheet names|rows and columns|heading|tieu de|ten cot|used range|dimensions|"
                r"cong thuc|formulas?|nguyen van|verbatim|exactly|do not calculate|trong file moi)\b", words)):
        if (ordinary == [("excel_inspect",), ("data_aggregate",)] and re.search(
                r"\b(?:in chat|only|here|in the conversation|as text|trong chat|tra loi|cuoc tro chuyen|"
                r"theo cot|per (?:litre|unit|trip)|divided by|bang .{1,30} moi so)\b", words)
                or ordinary == [("data_filter",)] and re.search(r"\b(?:loc trung|deduplicated)\b", words)
                or ordinary in ([], [("excel_read",)], [("excel_inspect",)], [("data_profile",)]) and (
                    not cell or span or re.search(r"\b(?:where|cac dong .{1,25} bang)\b", words))):
            return "data_analyze"
    if re.search(r"\b(?:how many (?:sheets|columns|tabs)|how many rows and columns|ten cac cot|bao nhieu cot)\b", words):
        return
    if saving or re.search(r"\b(?:save|export|filter|loc|xuat (?!hien)|luu|create|update|enter|put|replace|"
                           r"set|nhap|thay|sua|dat|dien|set|format|change)\b", words):
        return
    if cell and _AUDIT.search(words) and re.search(
            r"\b(?:check|explain|compare|verify|trace|audit|review|inspect|references?|doing|uses?|contribute|"
            r"reversed|pattern|understand|kiem tra|ra|soat|so sanh|xem lai|doi chieu|giai thich|tham chieu|tinh gi|sai|loi|lan nguoc)\b", words):
        if not re.search(r"\b(?:exactly|as written|verbatim|nguyen van|chinh xac|hien nguyen|if any)\b", words):
            return "data_analyze"
    if not cell and _INSPECT.search(words) and (not ordinary or ordinary == [("file_info",)]):
        return "excel_inspect"
    if ordinary == [("excel_write",)] and cell and re.search(
            r"\b(?:ghi (?:ten .{1,40} nao|ten ai|mon gi)|doc dung ngay ghi)\b", words):
        return "excel_read"
    if not cell and not ordinary and not _CALC.search(words) and not re.search(
            r"\b(?:cot|column|range|rows|vung|gia tri|dong|hang|cells|values)\b", words):
        return
    if _STAT.search(words) and not re.search(
            r"\b(?:used range|how many (?:columns|rows|sheets|tabs|records)|header|heading|title|"
            r"number of rows|tong quan|bao nhieu (?:dong|hang|cot|trang|sheet)|tieu de|nguyen van|"
            r"copy|paste|verbatim|exactly|do not calculate|paper exercise|da dem|i counted)\b", words):
        if (span or (not cell and (not ordinary or ordinary in ([("excel_read",)], [("excel_inspect",)]))
                     and not re.search(r"\b(?:column names|names of the sheets|ten (?:cac )?trang|no need to)\b", words))
                or ordinary == [("excel_inspect",), ("data_aggregate",)] and re.search(
                    r"\b(?:in chat|only|here|in the conversation|as text|trong chat|tra loi)\b", words)):
            return "data_analyze"
    if cell and not ordinary and _READ.search(words) and not re.search(
            r"\b(?:fix|edit|sua|update|place|apply|type|write|lua chon|what if|yesterday|hom qua)\b", words):
        return "excel_read"


def unrelated_percentage(words):
    # Self-contained arithmetic in a chat with unrelated attachments needs no file access.
    return (_PROJECTION.search(words) and re.search(r"\d", _PROJECTION.sub("", words))
            and not (_ADDRESS.search(words) or re.search(r"\b(?:column|cot|range|sheet|file|workbook|vung|attached|xlsx|bang tinh|du lieu|dinh kem)\b", words)))


def read_exception(text):
    """A trailing no-edit clause or conditional projection may be an explicit request to calculate."""
    if not text or len(text) > 1800:
        return False
    words = intent_words(mask_literals(text))
    if unrelated_percentage(words) or _ADVICE.search(words) or re.search(
            r"\b(?:not now|ignore|cancel|never|do not (?!edit|save|apply|update|modify|change|fix)|"
            r"don['’]t (?!edit|update|save|apply|modify|change|fix|subtract|round)|without (?!edit|chang|sav|modif)|"
            r"skip the (?!header)|hold off|not yet|no analysis|no (?:access|lookup)|"
            r"khong (?:can |duoc |muon )?(?:doc|mo|tinh|phan tich|kiem tra|ra soat|xem|truy cap)|"
            r"dung (?:tinh|xem|kiem tra|mo|phan tich|doc|dung)|khong lam|khoi (?:doc|mo|kiem tra|tinh))\b", words):
        return False
    if _PROJECTION.search(words) and _PROJECT.search(words) and not re.search(r"\b(?:chi dung|only use|just use|these numbers)\b", words):
        return bool(re.search(r"\b(?:what|how|model|estimate|project|forecast|show|compare|preview|simulate|"
                              r"tong|bao nhieu|may|nao|ra sao|thi sao|uoc tinh|du bao|tinh|xem|so sanh|du kien|du phong)\b", words))
    if _AUDIT.search(words) and _ADDRESS.search(words) and not _FORMULA.search(words):
        if re.search(r"\bcho (?:o )?[a-z]{1,3}\d+ la cong thuc\b", words):
            return False
        return classify(read_clause(text), []) == "data_analyze"
    return False
