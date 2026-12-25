"""Per-request action dependencies. The backend still chooses all tool arguments."""

from dataclasses import dataclass
from time import perf_counter

from .planning import plan_frame

LOOKUPS = {"web_search", "search_documents", "read_document"}
INPUTS = LOOKUPS | {"inspect_workbook", "analyze_table", "audit_formulas", "table_insights", "get_datetime"}
COMPUTE = {"calculator", "convert_units"}
LOCAL = {"prepare", "answer", "verify"}


def lookup_name(event):
    """The lookup that a search event is about, or None for another tool. Two of them read documents."""
    return {"web": "web_search", "docs": event.get("tool") or "search_documents"}.get(event["kind"])


def level(name):
    if name in INPUTS:
        return 1
    if name in COMPUTE:
        return 2
    return {"prepare": 0, "answer": 4, "verify": 5}.get(name, 3)


def independent(name, plugins):
    return name in LOOKUPS or (name in COMPUTE | {"get_datetime"} and plugins[name].source == "built-in")


def criterion(tool):
    return {
        "prepare": "Identify the inputs and requested outputs.",
        "web_search": "Return at least one usable source with a link.",
        "search_documents": "Find a relevant passage in an accessible document.",
        "read_document": "Read the document to its end.",
        "calculator": "Produce a numeric result for the requested expression.",
        "convert_units": "Match the requested quantity and target unit.",
        "make_file": "Verify a downloadable file in the requested format.",
        "answer": "Address the requested parts and respect the output format.",
        "verify": "Resolve or flag evidence, calculation and coverage issues.",
    }.get(tool, "Return a usable result without an execution error.")


@dataclass
class Step:
    id: str
    tool: str
    label: str
    state: str = "pending"
    attempts: int = 0


class ExecutionPlan:
    """Enforce input → calculation → output even if a revision omits an earlier failure."""

    def __init__(self):
        self.steps = []
        self.serial = 0

    def create(self, tool, label):
        self.serial += 1
        return Step(str(self.serial), tool, label)

    def prerequisites(self, name):
        return [s for s in self.steps if level(s.tool) < level(name)]

    def revise(self, labels):
        frame = plan_frame(labels)
        pool = list(self.steps)
        updated = []
        for tool, label in zip(frame["plan_tools"], frame["plan"]):
            # A changed query can satisfy a failed action. Preserve successful work.
            step = next((s for s in pool if s.tool == tool and s.state != "done"), None)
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
                 "criterion": criterion(s.tool),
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

    def bind(self, name):
        """Reserve an action before dispatch so two concurrent lookups cannot share it."""
        step = next((s for s in self.steps if s.tool == name and s.state in ("pending", "insufficient", "failed")), None)
        if step is None:
            step = self.create(name, "Run " + name.replace("_", " "))
            self.steps.append(step)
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
