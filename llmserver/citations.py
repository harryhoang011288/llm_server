"""Takes the numbers of sources out of an answer that no source has: a small model likes to write "[1]" behind what it remembers."""
import re

_ONE = r"\[\d{1,3}(?: ?, ?\d{1,3})*\]"
# Behind a space, as a citation stands, or behind another one. "row[1]", "[1](address)" and a line that starts with "[1]" are something else.
_CITED = re.compile(rf"(?<=\S)(?P<space>[ \t]*)(?<![\w)\]])(?P<cited>{_ONE}(?:[ \t]*{_ONE})*)(?!\()|(?P<code>```|`)")
_STARTED = re.compile(rf"[ \t]*(?:{_ONE}[ \t]*)*(?:\[[\d ,]*|`{{1,3}})?$")


class RealSources:
    """Goes through a streamed text. highest: the number of the last source that the model was given."""

    def __init__(self, highest: int):
        self.highest, self.buffer, self.code, self.before = highest, "", "", "\n"

    def feed(self, text: str) -> str:
        self.buffer += text
        cut = _STARTED.search(self.buffer).start()
        if len(self.buffer) - cut > 80:     # spaces, not the start of a citation
            cut = len(self.buffer)
        ready, self.buffer = self.buffer[:cut], self.buffer[cut:]
        return self._clean(ready)

    def end(self) -> str:
        rest, self.buffer = self.buffer, ""
        return self._clean(rest)

    def _clean(self, text):
        if not text:
            return ""
        out, at, whole = "", 0, self.before + text      # what stood before decides what a "[" is
        for m in _CITED.finditer(whole, 1):
            if m["code"]:
                self.code = "" if self.code == m["code"] else self.code or m["code"]
            elif not self.code:
                cited = re.findall(_ONE, m["cited"])
                real = [c for c in cited if any(0 < int(n) <= self.highest for n in re.findall(r"\d+", c))]
                if len(real) < len(cited):
                    out, at = out + whole[at:m.start()] + (m["space"] + "".join(real) if real else ""), m.end()
        out += whole[at:]
        self.before = whole[-1]
        return out[1:]


def real_sources(text: str, highest: int) -> str:
    clean = RealSources(highest)
    return clean.feed(text) + clean.end()
