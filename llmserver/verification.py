"""Bounded checks on visible answers. Never execute model-produced code."""
import re
import unicodedata
from decimal import Decimal

from .builtin_tools import calculate


def arithmetic(prompt):
    if not isinstance(prompt, str) or len(prompt) > 180:
        return None
    match = re.fullmatch(r"(?:what is |calculate |compute |tính |kết quả của )?([0-9. ()+*/×÷−-]+)"
                         r"(?: bằng bao nhiêu)?[?=]?", unicodedata.normalize("NFC", prompt.strip()).casefold())
    if not match or not re.search(r"[\d)]\s*[-+*/×÷−]", match[1]) or "**" in match[1]:
        return None
    if re.fullmatch(r"\d{4}[-/]\d\d?([-/]\d\d?)?", match[1].strip()):
        return None
    try:
        return calculate(match[1].strip())
    except (ValueError, SyntaxError, ArithmeticError, TypeError):
        return None


def clarification(prompt):
    if not isinstance(prompt, str) or len(prompt) > 180:
        return None
    match = re.fullmatch(r"(convert|đổi|chuyển|quy đổi)\s+\d+(?:[.,]\d+)?\s+"
                         r"(kg|g|m|km|cm|lb|ft|liters?|miles?|mét|lít)[?.]?", prompt.strip(), re.I)
    if match:
        return ("Which unit should I convert to?" if match[1].casefold() == "convert"
                else "Bạn muốn đổi sang đơn vị nào?")


class AnswerCheck:
    def __init__(self, prompt, calculator):
        self.expected = arithmetic(prompt) if calculator else None
        self.sources = {}
        self.looked = False
        self.text = []
        self.remaining = 48000

    def add(self, piece):
        if isinstance(piece, str):
            if self.remaining > 0 and piece:
                self.text.append(piece[:self.remaining])
                self.remaining -= len(piece)
            return
        event = piece.get("search", {})
        if event.get("kind") in ("docs", "web"):
            self.looked = True
            for row in event.get("results") or []:
                self.sources[row["n"]] = row.get("passage", "")

    def report(self):
        if self.remaining < 0:
            return ["Verification skipped for this long response."]
        text = "".join(self.text).rsplit("</think>", 1)[-1]
        if "<think>" in text:
            return []
        text = re.sub(r"\x60{3}.*?\x60{3}|\x60[^\x60\n]*\x60", "", text, flags=re.S)
        notes = []
        if self.expected is not None:
            nums = re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?(?:[eE][+-]?\d{1,4})?(?!\w)", text)
            if len(nums) == 1 and len(nums[0]) < 80 and Decimal(nums[0]) != Decimal(self.expected):
                notes.append(f"Calculation mismatch. The calculator gives {self.expected}.")
            else:
                notes.append(f"Calculator result: {self.expected}")
        if not self.looked:
            return notes
        if not self.sources:
            return notes + ["No sources were retrieved. Check factual claims independently."]
        cited = False
        for line in text.splitlines():
            ids = {int(i) for i in re.findall(r"\[(\d{1,6})\]", line)}
            if not ids:
                continue
            cited = True
            if ids - self.sources.keys():
                notes.append("A citation does not match any returned source.")
                continue
            if not all(self.sources[i] for i in ids):
                continue
            claim = re.sub(r"\[\d+\]", "", line)
            nums = set(re.findall(r"\b\d+(?:[.,]\d+)*\b", claim))
            evidence = {n for i in ids for n in re.findall(r"\b\d+(?:[.,]\d+)*\b", self.sources[i])}
            if nums - evidence:
                notes.append("A number was not found in the cited passages. Check the source or calculation.")
        if not cited:
            notes.append("Sources were retrieved but this reply has no inline references.")
        return list(dict.fromkeys(notes))
