"""Recompute spreadsheet keys from the exported files, independently of the scenario builders."""
from collections import Counter
import csv
from datetime import date, timedelta
from fractions import Fraction
from io import BytesIO, StringIO
from math import ceil, comb, floor
from statistics import mean
from types import SimpleNamespace

import openpyxl
import pytest

from llmserver.tool_contract import validate
from llmserver.tool_registry import ToolRegistry
from llmserver.tool_schema import analysis_scope, server_spec
from llmserver.tools import ToolContext
from office_tools.analyze_table import analyze
from tools.benchmark_workflows import attachment
from tools.plan_holdout.inventory import generate, shape


def _decode(case):
    for name, content in case.files:
        if name.endswith(".csv"):
            data = content.decode("utf-8")
            rows = list(csv.reader(StringIO(data), delimiter=";" if ";" in data else ","))
            yield name, None, [[int(v) if v.isdecimal() else v for v in row] for row in rows]
        else:
            book = openpyxl.load_workbook(BytesIO(content), read_only=True, data_only=True)
            try:
                for sheet in book.worksheets:
                    yield name, sheet.title, list(sheet.values)
            finally:
                book.close()


@pytest.fixture(scope="module")
def fixtures():
    return [(case, list(_decode(case))) for _, case in generate(["sheets"])]


def test_inventory_and_source_diversity(fixtures):
    cases = [case for case, _ in fixtures]
    assert len(cases) == len({shape(c.prompt) for c in cases}) == 250
    assert len({c.group for c in cases}) == 50
    assert Counter(c.lang for c in cases) == {"en": 125, "vi": 125}
    assert Counter(c.check for c in cases) == {"exact": 50, "number": 100, "json": 100}
    assert sum(len(c.files) == 2 for c in cases) == 50
    assert sum(len(c.files) == 1 and len(tables) > 1 for c, tables in fixtures) == 50
    # Compare cell contents without file names, headers, sheet names or row/column order.
    grids = set()
    for c, tables in fixtures:
        assert c.name not in c.prompt and c.required == ("analyze_table",)
        assert not c.history and not c.web and not c.documents
        for _, _, grid in tables:
            assert len(grid[0]) == len(set(grid[0])) <= 8
            assert all(len(row) == len(grid[0]) for row in grid)
            grids.add(tuple(sorted(tuple(sorted(map(str, r))) for r in grid[1:])))
    assert len(grids) == 350


def _streak(flags):
    best = length = 0
    for flag in flags:
        length = length + 1 if flag else 0
        best = max(best, length)
    return best


def _recalculate(group, records):
    """Use exported column labels. Small grids allow exhaustive checks of optima and overlaps."""
    rows = [SimpleNamespace(**r) for r in records]
    if hasattr(rows[0], "Desks"):
        debt = [max(0, r.Desks * r.Rate - r.Paid) for r in rows]
        billed = sum(r.Desks * r.Rate for r in rows)
        return {
            "unpaid": sum(debt),
            "collection": floor(Fraction(billed - sum(debt), billed) * 100),
            "arrears": sum(r.Desks for d, r in zip(debt, rows) if d and r.Lag >= 8),
            "penalties": sum(3 for d, r in zip(debt, rows) if d for cutoff in [0, 7, 14, 21] if r.Lag > cutoff),
            "deposit": max(ceil(d / r.Desks) for d, r in zip(debt, rows)),
        }[group]
    if hasattr(rows[0], "StartMin"):
        active, timeline = [], Counter()
        for r in rows:
            end = r.EndMin if r.EndMin > r.StartMin else 1440 + r.EndMin
            timeline.update(range(r.StartMin, end))
            active.append(end - r.StartMin - r.Pause)
        assert min(active) > 0
        return {
            "night-work": sum(v for r, v in zip(rows, active) if r.StartMin > r.EndMin),
            "hourly-yield": floor(sum(r.Pieces for r in rows) / Fraction(sum(active), 60)),
            "idle-blocks": 15 * sum(ceil(v / 15) for v in active) - sum(active),
            "slow-pieces": sum(r.Pieces for r, v in zip(rows, active) if v / r.Pieces > 4),
            "concurrency": max(timeline.values()),
        }[group]
    if hasattr(rows[0], "Feed"):
        changes = [r.Feed - r.Draw + r.Return - r.Loss for r in rows]
        levels = [sum(changes[:i]) for i in range(len(rows)+1)]
        carry, discarded = 45, 0
        for r in rows:
            incoming = r.Feed + r.Return
            accepted = min(110 - carry, incoming)
            discarded += incoming - accepted
            carry = max(carry + accepted - r.Draw - r.Loss, 0)
        return {
            "initial-stock": abs(min(levels)),
            "storage-swing": max(abs(a - b) for a in levels for b in levels),
            "drawdown": max(max(levels[:i+1]) - v for i, v in enumerate(levels)),
            "drain-streak": _streak(v < 0 for v in changes),
            "spill": discarded,
        }[group]
    if hasattr(rows[0], "Pages"):
        assert all(r.Colour <= r.Pages for r in rows)
        copies = [r for r in rows for _ in range(r.Copies)]
        binding = sum(r.Binding for r in copies)
        return {
            "duplex": sum(ceil(r.Pages / 2) for r in copies),
            "blank-pages": sum(16 * ceil(r.Pages / 16) - r.Pages for r in copies),
            "colour-bill": binding + sum(r.Pages - r.Colour + 3 * r.Colour for r in copies),
            "volume-credit": sum(r.Pages - r.Colour for r in rows for _ in range(10, r.Copies)),
            "binding-switch": binding - sum(min(75, r.Binding * r.Copies) for r in rows),
        }[group]
    if hasattr(rows[0], "JudgeA"):
        votes = [[r.JudgeA, r.JudgeB, r.JudgeC, r.JudgeD] for r in rows]
        sums = sorted(sum(v[i] for v in votes) for i in range(4))
        return {
            "trimmed-panel": sum(sum(v) - min(v) - max(v) for v in votes),
            "quorum": sum(all(x >= 45 for x in v) and sum(x >= 70 for x in v) >= 3 for v in votes),
            "judge-gap": sums[-1] - sums[0],
            "double-weight": floor(mean(x for v in votes for x in [*v, v[2]])),
            "pair-disputes": sum(x - y >= 25 for v in votes for x in v for y in v),
        }[group]
    if hasattr(rows[0], "Rider"):
        riders = {r.Rider for r in rows}
        visits = [[r for r in rows if r.Rider == key] for key in riders]
        scans = Counter((r.Rider, r.Gate, r.Channel) for r in rows)
        return {
            "multi-channel": sum(len({r.Channel for r in group}) >= 2 for group in visits),
            "gate-pairs": sum(comb(len({r.Gate for r in group}), 2) for group in visits),
            "fare-cap": sum(r.Fare for r in rows) - sum(min(40, sum(r.Fare for r in v)) for v in visits),
            "repeat-scans": sum(n - 1 for n in scans.values()),
            "payment-changes": sum(a.Channel != b.Channel for v in visits for a, b in zip(v, v[1:])),
        }[group]
    if hasattr(rows[0], "RainMM"):
        pairs = list(zip(rows, rows[1:]))
        return {
            "degree-days": int(2 * sum(max(0, (r.MinC + r.MaxC)/2 - 20) for r in rows)),
            "storm-run": _streak(r.RainMM > 4 and r.WindKph > 24 for r in rows),
            "thermal-shock": max(abs(b.MaxC - a.MaxC) for a, b in pairs),
            "wind-quantile": sorted(r.WindKph for r in rows)[ceil(.8 * len(rows))-1],
            "wet-front": max(a.RainMM + b.RainMM for a, b in pairs),
        }[group]
    if hasattr(rows[0], "Measured"):
        errors = [r.Measured - r.Target for r in rows]
        return {
            "excess": sum(abs(e - min(r.Above, max(-r.Below, e))) for r, e in zip(rows, errors)),
            "square-error": floor(mean(x*x for x in errors)),
            "shared-offset": min(sum(abs(e - x) for e in errors) for x in range(min(errors), max(errors)+1)),
            "tighter-spec": sum(-r.Below <= e <= r.Above and not -r.Below < e < r.Above
                                for r, e in zip(rows, errors)),
            "calibration-span": max(abs(a - b) for a in errors for b in errors),
        }[group]
    if hasattr(rows[0], "Width"):
        panels = [{(i, j) for i in range(r.X, r.X + r.Width) for j in range(r.Y, r.Y + r.Height)} for r in rows]
        paint = Counter(p for panel in panels for p in panel)
        edges = set()
        for x, y in paint:
            edges.symmetric_difference_update({("h", x, y), ("h", x, y+1), ("v", x, y), ("v", x+1, y)})
        return {
            "union": len(paint),
            "recoat": sum(n - 1 for n in paint.values()),
            "bounding-box": (max(x for x, y in paint) - min(x for x, y in paint) + 1)
                            * (max(y for x, y in paint) - min(y for x, y in paint) + 1),
            "panel-overlap": sum(bool(a & b) for i, a in enumerate(panels) for b in panels[i+1:]),
            "edging": len(edges),
        }[group]
    days, rolls, late, carried = 0, 0, 0, 0
    active = Counter()
    for r in rows:
        start, due, close = map(date.fromisoformat, (r.Opened, r.Due, r.Closed))
        late += max(0, (close - due).days) * r.Bond
        if (close.year, close.month) != (start.year, start.month):
            carried += r.Bond
        while due.isoweekday() > 5:
            rolls += 1
            due += timedelta(days=1)
        while start < close:
            active[start] += r.Bond
            start += timedelta(days=1)
            days += start.isoweekday() <= 5
    return {"workdays": days, "weekend-roll": rolls, "bond-days": late, "month-carry": carried,
            "bond-peak": max(active.values())}[group]


def _expected(case, sources):
    key_fields = {"Invoice": "Campus", "Run": "Fleet", "Step": "Circuit", "Edition": "Press",
                  "Entry": "Round", "Scan": "Concourse", "Reading": "Ridge", "Gauge": "Bench",
                  "Panel": "Deck", "Permit": "Desk"}
    tables = {tab or name: [dict(zip(grid[0], line)) for line in grid[1:]] for name, tab, grid in sources}
    records = next(iter(tables.values()))
    key, = key_fields.keys() & records[0].keys()
    category = key_fields[key]
    assert all(len({r[key] for r in table}) == len(table) for table in tables.values())

    def evaluate(rows):
        return _recalculate(case.group, sorted(rows, key=lambda r: r[key]))

    if len(case.files) == 2:
        left, right = ({r[key]: r for r in table} for table in tables.values())
        assert left.keys() - right.keys() and right.keys() - left.keys()
        joined = [left[k] | right[k] for k in left.keys() & right.keys()]
        selected = [r for r in joined if r["Status"] == "Posted"]
        return {"matched": len(selected), "value": evaluate(selected)}
    if len(tables) == 2:
        return evaluate(tables["Trial"]) - evaluate(tables["Prior"])
    if "Status" in records[0]:
        excluded, = {r[category] for r in records if r[category] in case.prompt}
        posted = [r for r in records if r["Status"] == "Posted"]
        result = evaluate([r for r in posted if r[category] != excluded])
        assert result not in (evaluate(records), evaluate(posted), evaluate([r for r in records if r[category] != excluded]))
        return result
    if category in records[0]:
        groups = {r[category] for r in records}
        assert len(groups) == 3
        low = "lowest result" in case.prompt or "kết quả thấp nhất" in case.prompt
        assert low or "highest result" in case.prompt or "kết quả cao nhất" in case.prompt
        return min(groups, key=lambda g: ((1 if low else -1)*evaluate([r for r in records if r[category] == g]), g))
    high = "Choose the largest result" in case.prompt or "Chọn kết quả lớn nhất" in case.prompt
    assert high or "Choose the smallest result" in case.prompt or "Chọn kết quả nhỏ nhất" in case.prompt
    direction = -1 if high else 1
    value, code = min((direction*evaluate([other for other in records if other is not r]), r[key]) for r in records)
    return {"omit": code, "after": direction*value}


def test_every_key_against_the_supplied_cells(fixtures):
    for case, sources in fixtures:
        assert case.expected == _expected(case, sources), case.name


def test_all_data_can_be_read_by_the_offered_tool(fixtures):
    tool = ToolRegistry(None, None).tools["analyze_table"]
    for case, sources in fixtures:
        ctx = ToolContext(user_text=case.prompt)
        ctx.files = [attachment(*f) for f in case.files]
        messages = [{"role": "user", "content": case.prompt}]
        scope = analysis_scope(messages, ctx)
        assert not scope or not scope.question, case.name
        schema = server_spec(tool, messages, ctx, scope)["function"]["parameters"]
        trace = []
        for name, sheet, grid in sources:
            args = {"file": name, "operation": "rows"}
            if len(case.files) == 1 and len(sources) > 1:
                args["sheet"] = sheet
            validate(args, schema, case.name)
            output = analyze(args, ctx)
            assert "INCOMPLETE" not in output and f"{len(grid)-1} rows" in output
            assert all(label in output for label in grid[0]), case.name
            trace.append(output[:350])
        assert all(term in "\n".join(trace) for term in case.evidence), case.name
