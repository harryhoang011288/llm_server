"""Per-request action dependencies shared by literal and model-selected calls."""

from dataclasses import dataclass
import re
from time import perf_counter

from .chat_tools import LOOKUPS, about
from .planning import plan_frame
from .tool_contract import ToolProtocolError

# The steps of a plan that no tool does: their place in it, and what is expected of them.
LOCAL = {"prepare": (0, "Identify the inputs and requested outputs."),
         "answer": (4, "Address the requested parts and respect the output format."),
         "verify": (5, "Resolve or flag evidence, calculation and coverage issues.")}


def level(name):
    return LOCAL[name][0] if name in LOCAL else about(name).stage


def independent(name, plugins):
    return name in LOOKUPS or about(name).parallel and plugins[name].source == "built-in"


def criterion(name):
    return LOCAL[name][1] if name in LOCAL else about(name).goal


_FILLER = set("find search look up check the for and web lookup online retry again please fetch get "
              "tìm kiếm tra cứu và về trên thông tin lại".split())


def subject(text):
    """A conservative key for retries. Preserve names, periods and numbers."""
    words = set(re.findall(r"\b\w+\b", text.casefold())) - _FILLER
    return " ".join(sorted(words)) or text.strip().casefold()


def covers(goal, key):
    """A more specific refresh must still name every original subject term."""
    words = set(key.split())
    return bool(goal) and all(w in words or (len(w) > 4 and w.endswith("s") and w[:-1] in words)
                              for w in goal.split())


def paired_lookup(graph, current, queries, results):
    """Credit a second lookup only when two queries and two URLs cover distinct planned subjects."""
    if len(queries) != 2 or len(results) < 2:
        return None
    other = [s for s in graph.steps if s.tool == "web_search" and s is not current]
    if len(other) != 1 or other[0].state != "pending" or other[0].attempts:
        return None

    def terms(text):
        return set(re.findall(r"\b\w+\b", text.casefold())) - {
            "find", "search", "look", "up", "check", "the", "for", "and", "web", "lookup",
            "tìm", "kiếm", "tra", "cứu", "và", "về", "trên", "thông", "tin",
        }

    a, b = terms(current.label), terms(other[0].label)
    left, right = a - b, b - a
    if not left or not right:
        return None
    q1, q2 = (terms(q["plain"]) for q in queries)
    if not ((left <= q1 - q2 and right <= q2 - q1) or (right <= q1 - q2 and left <= q2 - q1)):
        return None
    hits = [(r["url"], terms(r["title"] + " " + r.get("passage", ""))) for r in results if r.get("url")]
    if any(u != v and left <= x and right <= y for u, x in hits for v, y in hits):
        return other[0]


@dataclass
class Step:
    id: str
    tool: str
    label: str
    state: str = "pending"
    attempts: int = 0
    subject: str = ""
    coverage: dict | None = None


class ExecutionPlan:
    """Enforce input → calculation → output even if a revision omits an earlier failure."""

    def __init__(self):
        self.steps = []
        self.serial = 0
        self.dependency = None

    def create(self, tool, label):
        self.serial += 1
        return Step(str(self.serial), tool, label)

    def prerequisites(self, name):
        return [s for s in self.steps if level(s.tool) < level(name) or self.dependency == (s.tool, name)]

    def revise(self, labels):
        frame = plan_frame(labels)
        pool = list(self.steps)
        updated = []
        for tool, label in zip(frame["plan_tools"], frame["plan"]):
            # A revised search may be a different obligation, even with the same tool.
            step = next((s for s in pool if s.tool == tool and s.state not in ("done", "skipped")
                         and (tool not in LOOKUPS or subject(label) in (subject(s.label), s.subject))), None)
            if not step and tool not in LOCAL and any(s.tool == tool and s.state == "done" and s.label == label
                                                       for s in pool):
                continue
            if step:
                pool.remove(step)
                step.state = "pending"
                step.label = label
            else:
                step = self.create(tool, label)
            if tool == "prepare":
                step.state = "done"
            updated.append(step)
        self.steps = sorted(pool + updated, key=lambda s: level(s.tool))
        return self.frame()

    def frame(self):
        return [{"id": s.id, "tool": s.tool, "label": s.label, "state": s.state,
                 "criterion": criterion(s.tool), **({"coverage": s.coverage} if s.coverage else {}),
                 "depends_on": [p.id for p in self.prerequisites(s.tool)]} for s in self.steps]

    def ready(self, name):
        return all(s.state == "done" for s in self.prerequisites(name))

    def missing(self):
        return [s for s in self.steps if s.tool not in LOCAL and s.state != "done"]

    def recovery_target(self, available, file_requested):
        for step in self.missing():
            if step.attempts or step.tool not in available or not self.ready(step.tool):
                continue
            if step.tool in LOOKUPS or (step.tool == "make_file" and file_requested):
                return step.tool
        return None

    def bind(self, name, query=""):
        """Reserve an action before dispatch so two concurrent lookups cannot share it."""
        pool = [s for s in self.steps if s.tool == name and s.state in ("pending", "insufficient", "failed", "partial")]
        key = subject(query) if name in LOOKUPS and query else ""
        if key:
            if any(s.tool == name and s.state == "skipped" and covers(s.subject or subject(s.label), key)
                   for s in self.steps):
                raise ToolProtocolError("That lookup was cancelled. Review the remaining steps.")
            # Prefer an actual prior query, then an exact label, then the most
            # specific untried label contained in this query. Never erase a
            # failed query just because it was first in the list.
            known = next((s for s in pool if s.subject == key), None)
            matches = [s for s in pool if not s.attempts and covers(s.subject or subject(s.label), key)]
            step = known or max(matches, key=lambda s: len((s.subject or subject(s.label)).split()), default=None)
            if not step and len(pool) == 1 and not pool[0].subject:
                step = pool[0]
        else:
            step = next(iter(pool), None)
        if step is None:
            step = self.create(name, "Run " + name.replace("_", " "))
            self.steps.append(step)
        if key:
            step.subject = key
        step.attempts += 1
        step.state = "active"
        return step


def timed_call(cancel, func, *args):
    """Capture the worker's duration separately from time waiting for ordered delivery."""
    if cancel.is_set():
        return None, None, 0
    start = perf_counter()
    try:
        value, error = func(*args), None
    except Exception as exc:
        value, error = None, exc
    return value, error, round(1000 * (perf_counter() - start), 1)
