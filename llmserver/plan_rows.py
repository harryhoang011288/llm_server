"""Compose bounded, typed reads with a verified row metric. Never evaluate spreadsheet text as code."""
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
import json
import re

from .plan_row_scope import Selection, selection
from .tool_schema import _metadata

_NAME = re.compile(r"[\w-]{1,64}")
_LIMIT = 100


def _identifier(value):
    # Preserve textual codes including leading zeroes. Never compare numeric-looking join keys as floats.
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise ValueError("Missing or ambiguous key")
    return value


def _index(rows, key):
    indexed = {_identifier(r[key]): r for r in rows}
    if len(indexed) != len(rows):
        raise ValueError("Multiple records per key")
    return indexed


def _number(value):
    if type(value) not in (Decimal, int) or not Decimal(value).is_finite() or abs(value) >= 10**15:
        raise ValueError("Unsafe projection")
    if not value:
        return "0"
    if Decimal(value).as_tuple().exponent < -15:
        raise ValueError("Excessive precision")
    text = format(value, "f") if isinstance(value, Decimal) else str(value)
    return text.rstrip("0").rstrip(".") if "." in text else text


def _pair(keys, first, value):
    # Preserve the decimal exactly, including in JSON.
    return "{" + json.dumps(keys[0]) + ":" + json.dumps(first) + "," + json.dumps(keys[1]) + ":" + _number(value) + "}"


@dataclass
class RowPlan:
    calls: list
    selection: Selection
    measure: Callable | None
    results: list = field(default_factory=list)

    def _score(self, rows):
        if not rows:
            raise ValueError("Empty selection")
        value = self.measure(rows)
        _number(value)
        return value

    def _rank(self, choices):
        spec = self.selection
        scores = {name: self._score(records) for name, records in choices}
        best = (max if spec.descending else min)(scores.values())
        tied = [name for name in scores if scores[name] == best]
        if len(tied) > 1 and (not spec.tie_break or not all(s.isascii() for s in tied)
                              or len(set(s.casefold() for s in tied)) != len(tied)):
            raise ValueError("Ambiguous tie order")
        return min(tied, key=str.casefold), best

    def _project(self, tables):
        spec = self.selection
        rows = tables[0]
        if spec.sheets:
            return _number(self._score(tables[1]) - self._score(rows))
        if spec.join:
            left, right = (_index(table, spec.join) for table in tables)
            rows = [r | right[k] for k, r in left.items() if k in right]
            for column, op, value in spec.filters:
                rows = [r for r in rows if (_identifier(r[column]).casefold() == value.casefold()) == (op == "=")]
            return _pair(spec.keys, len(rows), self._score(rows))
        if spec.group:
            grouped = defaultdict(list)
            for r in rows:
                grouped[_identifier(r[spec.group])].append(r)
            if len({s.casefold() for s in grouped}) != len(grouped):
                raise ValueError("Inconsistent group capitalization")
            return self._rank(grouped.items())[0]
        if spec.omit:
            indexed = _index(rows, spec.omit)
            name, value = self._rank((k, rows[:i] + rows[i + 1:]) for i, k in enumerate(indexed))
            return _pair(spec.keys, name, value)
        return _number(self._score(rows))

    def answer(self):
        if len(self.results) != len(self.calls) or not self.measure:
            return
        data = []
        for result, args in zip(self.results, self.calls):
            rows = getattr(result, "records", None)
            if (getattr(result, "arguments", None) != args or not rows or len(rows) > _LIMIT
                    or any(list(row) != args["columns"] for row in rows)):
                return
            data.append(rows)
        try:
            return self._project(data)
        except (ArithmeticError, ValueError, TypeError, KeyError):
            return None


def _source(files, name, sheet):
    matches = [f for f in files if f.name.casefold() == name.casefold()]
    if len(matches) != 1 or not 0 < getattr(matches[0], "size", 0) <= 512_000:
        return
    f = matches[0]
    try:
        sheets, headers, _ = _metadata(f, "sheet " + sheet.casefold() if sheet else "")
    except Exception:
        return
    if (not 2 <= len(headers) <= 16 or any(not _NAME.fullmatch(c) for c in headers)
            or len(set(c.casefold() for c in headers)) != len(headers)):
        return
    args = dict(operation="rows", file=f.name, columns=headers, limit=_LIMIT)
    if sheet or sheets:
        choices = [s for s in sheets if not sheet or sheet.casefold() == s.casefold()]
        if len(choices) != 1:
            return
        args["sheet"] = choices[0]
    return args


def _columns(spec, calls):
    columns = calls[0]["columns"]
    if spec.sheets:
        if set(columns) != set(calls[1]["columns"]):
            return
    elif spec.join:
        other = calls[1]["columns"]
        if set(columns) & set(other) != {spec.join}:
            return
        columns = columns + [c for c in other if c != spec.join]
        if len({c.casefold() for c in columns}) != len(columns):
            return
    if any(c and c not in columns for c in (spec.group, spec.omit, *(f[0] for f in spec.filters))):
        return
    return tuple(columns)


def row_plan(text, files, scope):
    if scope and (scope.question or scope.header_hint or scope.ranges):
        return
    spec = selection(text)
    if not spec or len({n.casefold() for n in spec.files}) != len(spec.files):
        return
    sources = [(spec.files[0], s) for s in spec.sheets] or [(name, "") for name in spec.files]
    calls = [_source(files, name, sheet) for name, sheet in sources]
    if not all(calls):
        return
    if scope and any(args[k] not in scope.choices[k] for k in ("file", "sheet") if scope.choices.get(k)
                     for args in calls if k in args):
        return
    columns = _columns(spec, calls)
    if not columns:
        return
    if spec.filters and not spec.join:
        calls[0]["where"] = " and ".join(" ".join(f) for f in spec.filters)
    # Minimal server installations can start without the optional Office package.
    # _metadata has already confirmed the bundled analyzer is available here.
    from . import plan_row_math, plan_row_stats, plan_row_time
    measures = [m for module in (plan_row_math, plan_row_stats, plan_row_time)
                if (m := module.bind(spec.metric, columns)) is not None]
    # Even for an unfamiliar formula, the writer can reason over the actual rows.
    # The result remains unverified unless exactly one checked calculation supports it.
    return RowPlan(calls, spec, measures[0] if len(measures) == 1 else None)
