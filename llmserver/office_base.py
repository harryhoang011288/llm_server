"""What every Office file may import: the error, the mark on a step's function, checks on a result. Imports no other Office file."""

from decimal import Decimal
import math
import re


class OfficeError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def tool(fn=None, *, writes=False, most=16000):
    """Marks a function as an Office step. office_mcp.operations() makes the tool from its signature and docstring.
    `most`: characters of the result, which a model has to read."""
    def mark(f):
        f.writes, f.most = writes, most
        return f
    return mark(fn) if fn else mark


def is_operation(value):
    return callable(value) and isinstance(getattr(value, "writes", None), bool)


def check(ok, detail):
    if not ok:
        raise OfficeError("VERIFICATION_FAILED", "Output did not pass verification: " + detail)


def equal(a, b):
    if hasattr(b, "moment"):    # a date of an Excel cell, see _tables.Day
        b = b.moment
    if isinstance(a, (float, int)) and isinstance(b, (float, int, Decimal)):
        return math.isclose(a, b, rel_tol=1e-14)
    return a == b or (a is None and b == "")


def artifact_path(data):
    fid = data.get("file_id")
    if not isinstance(fid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", fid):
        return None
    path = "/api/files/" + fid
    return path if data.get("kind") == "made" and data.get("url") == path else None


def require(condition, message):
    if not condition:
        raise OfficeError("INVALID_ARGUMENT", message)
