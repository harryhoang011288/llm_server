"""Generate, verify and export the challenge inputs without running inference."""
import base64
import hashlib
import io
import json
import re
import unicodedata
from dataclasses import asdict
from importlib import import_module
from zipfile import ZipFile

from tools.benchmark_plan_on import SUITES as ORIGINAL


SUITES = {
    "math": ("numerical", "calculations", 180),
    "comparison": ("numerical", "comparisons", 100),
    "formats": ("formats", "cases", 140),
    "workflow": ("workflows", "cases", 60),
    "conversation": ("conversation", "cases", 200),
    "tables": ("tables", "cases", 180),
    "documents": ("sources", "documents", 120),
    "web": ("sources", "web", 20),
}


def normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def generate(suites=SUITES):
    seen = {normalized(c.prompt): c.name for suite in ORIGINAL.values() for c in suite()}
    ids = set(seen.values())
    for suite in suites:
        module, factory, count = SUITES[suite]
        cases = list(getattr(import_module(f".{module}", __package__), factory)())
        if len(cases) != count:
            raise ValueError(f"{suite}: expected {count} cases, found {len(cases)}")
        for c in cases:
            key = normalized(c.prompt)
            if not key or key in seen:
                raise ValueError(f"Repeated prompt {c.name}: {seen.get(key)}")
            if c.name in ids or not re.fullmatch("[a-z0-9-]{1,48}", c.name):
                raise ValueError(f"Invalid or duplicate name: {c.name}")
            if not (c.rubric if c.check == "review" else c.expected is not None):
                raise ValueError(f"Missing answer key or rubric for {c.name}")
            if c.web and suite != "web":
                raise ValueError(f"Web access outside web suite: {c.name}")
            seen[key] = c.name
            ids.add(c.name)
            yield suite, c


def pack(suite, case):
    record = dict(suite=suite, **asdict(case))
    record["files"] = [(name, base64.b64encode(data).decode("ascii")) for name, data in case.files]
    return record


def fingerprint(suite, case):
    """Hash inputs including fixtures. Ignore ZIP timestamps and workbook authoring metadata."""
    record = pack(suite, case)
    files = []
    for name, data in case.files:
        if name.lower().endswith((".xlsx", ".xlsm")):
            with ZipFile(io.BytesIO(data)) as z:
                digest = [(k, hashlib.sha256(z.read(k)).hexdigest())
                          for k in sorted(z.namelist()) if k != "docProps/core.xml"]
        else:
            digest = hashlib.sha256(data).hexdigest()
        files.append((name, digest))
    record["files"] = files
    return hashlib.sha256(json.dumps(record, sort_keys=True, allow_nan=False).encode()).hexdigest()
