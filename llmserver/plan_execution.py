"""Per-request action dependencies. The backend still chooses all tool arguments."""

from dataclasses import dataclass
from time import perf_counter

from .chat_tools import LOOKUPS, about
from .planning import plan_frame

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
