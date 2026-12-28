"""Plan and bound a single tool-free writing task with an explicit whole-answer word range."""
import re
import time
from collections import Counter
from dataclasses import dataclass

from .plan_contracts import WritingRequest, writing_request
from .plan_requirements import requirements, web_intent

_EXCLUDE = re.compile(r"\b(?:verbatim|translate|transcribe|lyrics|poem|refrain|csv|json|html|"
                      r"copy exactly|quote exactly|lặp lại|điệp khúc|lời bài hát|nguyên văn|dịch|thơ)\b|"
                      r"\b(?:repeat (?:the|this|each|exactly)|(?:in|as|include|with|write|output) (?:a )?(?:table|code)|"
                      r"(?:dạng|tạo|kèm) bảng)\b|(?:^|[.!?]\s+)repeat\b", re.I)
_END = re.compile(r"""[.!?…。！？][”’"')*]*$""")


def words(text):
    return sum(any(c.isalnum() for c in token) for token in text.split())


def stalled(text):
    """Consecutive repeated paragraphs or heavy phrase reuse with little progress at the tail."""
    paras = [re.sub(r"^\d+[.)]\s+", "", p.strip().casefold()) for p in text[-5000:].splitlines() if p.strip()]
    if len(paras) >= 3 and len(paras[-2]) >= 48 and paras[-3] == paras[-2] == paras[-1]:
        return True
    tokens = re.findall(r"\w+", text[-4000:].casefold())[-240:]
    if len(tokens) < 100:
        return False
    spans = list(zip(*(tokens[i:] for i in range(8))))
    counts = Counter(spans)
    return (len(counts) < len(spans) * .6 and sum(counts[x] > 1 for x in spans[-48:]) >= 40)


@dataclass
class Writing:
    request: WritingRequest
    vi: bool
    started: float = 0

    def plan(self):
        if self.vi:
            return ["[prepare] Phân bổ số từ cho từng phần", "[answer] Viết theo yêu cầu và dữ kiện đã cho"]
        return ["[prepare] Allocate words across the requested sections", "[answer] Write from the supplied brief"]

    def guide(self, messages):
        """Keep the brief at user priority. Explicit headings go on separate lines in the guide."""
        req = self.request
        target = (req.minimum + req.maximum) // 2
        sections = len(req.headings) or 1
        per = target // sections
        headings = "\n".join(req.headings)
        if self.vi:
            note = (f"Viết trực tiếp nội dung hoàn chỉnh, khoảng {target} từ. Bám sát yêu cầu và dữ kiện đã cho. "
                    "Mỗi đoạn phát triển một ý mới. Dành đoạn cuối để kết bài.")
            if headings:
                note += f" Viết khoảng {per} từ mỗi phần. Dùng nguyên các tiêu đề sau, mỗi tiêu đề một dòng.\n{headings}"
        else:
            note = (f"Write the finished piece directly. Aim for {target} words. Stay faithful to the given facts. "
                    "Develop a new point in each paragraph. Reserve the final paragraph for a clear ending.")
            if headings:
                note += f" Aim for {per} words per section. Use exactly these headings on separate lines.\n{headings}"
        return [*messages[:-1], {**messages[-1], "content": messages[-1]["content"] + "\n\n" + note}]

    def start(self):
        self.started = time.monotonic()

    def limit(self, prefix, backend, limit):
        """Leave time for completion. Never override a smaller segment, context or caller cap."""
        if stalled(prefix):
            return 0
        remaining = self.request.maximum - words(prefix)
        if remaining <= 0:
            return 0
        # Shorten segments while more headings are due. Re-evaluate after crossing each section.
        if self.request.headings:
            lines = iter(s.strip(" #*_:\t").casefold() for s in prefix.splitlines())
            due = len(self.request.headings)
            for title in self.request.headings:
                if title.casefold() not in lines:
                    break
                due -= 1
            if due:
                limit = min(limit, max(96, remaining * (3 if self.vi else 2) // due))
        # Allow more tokens for accents and for a final sentence. Check again after every segment.
        limit = min(limit, remaining * (4 if self.vi else 3) + 24)
        deadline = getattr(backend, "deadline", None)
        if deadline is not None and self.started:
            now = time.monotonic()
            # Estimate throughput from the same writer. Underestimate the next round to leave room for prefill.
            rate = words(prefix) / max(.1, now - self.started)
            safe = int((deadline - now - 2) * rate)
            if safe < 16:
                return 0
            limit = min(limit, safe)
        return limit

    def issue(self, text):
        if stalled(text):
            return "The draft repeats earlier passages without making progress."
        if text and not _END.search(text.rstrip()):
            return "The draft may end mid-sentence."
        return self.request.issue(text)


def prose(question):
    req = writing_request(question)
    if (not req or req.maximum > 10000 or _EXCLUDE.search(question) or web_intent(question) == "required"
            or requirements(question).json_output):
        return None
    return Writing(req, bool(re.search(r"\b(?:viết|soạn|tiếng việt)\b", question, re.I)))
