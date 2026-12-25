"""Conservative, opt-in decisions for the next engine start. No prompt content is stored."""
from collections import deque
import threading

from .draft import DRAFT_N_MAX
from .models import recommend_settings

IDLE_SECONDS = 60
COOLDOWN_SECONDS = 15 * 60
MIN_REPLIES = 8
MIN_GUESSES = 512


def reading_steps(parallel, cpu, vision):
    """How much of a prompt the engine reads in one step, if nothing else is set: (logical, physical) batch.

    Every other reply gets one token per step, so with the engine's own 2,048 they stop while a long document is read.
    Measured on a CPU with 2,600 tokens: silences of 7.1 s with 2048/512, 3.0 s with 512/512 and 0.8 s with 128/128,
    all at the same reading speed. A GPU needs physical steps of 512 to read fast, and some models read a picture in
    one step."""
    if parallel < 2:
        return None, None
    return (128, 128) if cpu and not vision else (512, 512)


def gpu_batches(parallel, sample, reduced=False):
    """Startup policy only. Keep native batches for light loads with ample VRAM."""
    if reduced:
        return 256, 64
    free = sample["total_mib"] - sample["used_mib"] if sample else None
    if parallel >= 4 or (free is not None and free < 8192):
        return 512, 128
    return None, None


def fit_context(requested, sample):
    """Use the existing VRAM presets as a ceiling based on free memory at load time."""
    if not sample or requested <= 0:
        return requested
    free = sample["total_mib"] - sample["used_mib"]
    return min(requested, recommend_settings(free)["ctx"])


class DraftWindow:
    """One window per loaded engine. Parallel completions contribute once, in completion order."""

    def __init__(self, depth):
        self.depth = depth
        self._recent = deque(maxlen=32)
        self._lock = threading.Lock()
        self._drafted = self._accepted = 0

    def record(self, counts):
        if self.depth == 0:
            counts = (0, 0)  # count plain replies until it is time to probe again
        elif not counts:
            return
        n, accepted = counts
        if type(n) is not int or type(accepted) is not int or not 0 <= accepted <= n or (self.depth and not n):
            return
        with self._lock:
            self._recent.append((n, accepted))
            self._drafted += n
            self._accepted += accepted

    def snapshot(self):
        with self._lock:
            recent = list(self._recent)
            drafted, accepted = self._drafted, self._accepted
        total = sum(n for n, _ in recent)
        ratio = sum(a for _, a in recent) / total if total else None
        target = self.depth
        if not self.depth:
            if len(recent) == 32:
                target = 4
        elif len(recent) >= MIN_REPLIES and total >= MIN_GUESSES:
            if ratio < 0.15:
                target = 0
            elif ratio < 0.35:
                target = self.depth // 2 if self.depth > 4 else 0
            elif ratio >= 0.65:
                target = min(DRAFT_N_MAX, self.depth * 2)
        return {"drafted": drafted, "accepted": accepted, "depth": self.depth,
                "recent_acceptance": ratio, "next_depth": target}
