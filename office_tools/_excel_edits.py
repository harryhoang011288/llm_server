"""Plan one atomic, bounded series of changes to a private workbook copy."""

from contextlib import closing
from datetime import date, time, timedelta
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
import math
import re

from llmserver.office_base import OfficeError, check, require
from . import _excel_layout as layout, _excel_preserve as keep, _excel_rows as rows_, _excel_rules as rules, _xlsx
from ._excel_formulas import formula
from ._tables import put, save_book, worksheet

_FIELDS = {
    "set": ({"cell"}, {"value", "rows"}),
    "append": ({"rows"}, set()),
    "replace": ({"old", "new"}, {"range"}),    # without a range: the whole sheet
    "update_by_key": ({"key", "value", "values"}, set()),
    "formula": ({"cell", "formula"}, {"arithmetic"}),
    "style": (set(), layout.TARGETS | layout.FIELDS),
    "chart": ({"range"}, {"type", "title", "anchor", "headers"}),
    "dashboard": ({"range"}, {"type", "title", "headers"}),
    **rows_.KINDS,
    **rules.KINDS,
}


_LOOKS = {"style", "chart", "dashboard", "mark_cells", "hide_columns", "rename_sheet", *rules.KINDS}
_LOST = {"extLst": "sparklines, slicers or newer formatting rules", "customSheetViews": "custom views"}


def _literal(value):
    if isinstance(value, str):
        require(len(value) <= 32000 and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", value),
                "Invalid or excessive cell text.")
    elif type(value) in (int, float):
        require(abs(value) <= 1e100 and (not value or abs(value) >= 1e-100)
                and len(Decimal(str(value)).as_tuple().digits) <= 15,
                "Use up to 15 significant digits or supply a quoted text value.")
    else:
        require(value is None or isinstance(value, bool), "Use literal cell values.")


def _address(ref, single=False):
    require(isinstance(ref, str), "Use a local A1 address.")
    try:
        return _xlsx.address(ref, single)
    except ValueError as e:
        raise OfficeError("INVALID_ARGUMENT", str(e)) from e


def validate_changes(changes):
    """Preflight before dispatch. Replay these checks in the isolated worker."""
    require(isinstance(changes, list) and 1 <= len(changes) <= 50, "Provide 1–50 Excel changes.")
    touched = work = 0
    arithmetic_inputs = []
    for item in changes:
        require(isinstance(item, dict) and isinstance(item.get("kind"), str) and item["kind"] in _FIELDS,
                "Specify a supported Excel change kind.")
        kind = item["kind"]
        needed, optional = _FIELDS[kind]
        require(needed <= item.keys() <= needed | optional | {"kind"}, f"Check {kind} fields.")
        if kind in rows_.KINDS:
            require(len(changes) == 1, "Make a change to whole rows, columns or sheets on its own.")
            rows_.validate(item)
            continue
        for key in ("cell", "anchor"):
            if key in item:
                _address(item[key], True)
        if "range" in item:
            _, (x, y, u, v) = _address(item["range"])
            work += (u-x+1)*(v-y+1)
        if kind == "set":
            require(("value" in item) != ("rows" in item), "Set one value or a matrix of rows.")
        if "rows" in item:
            rows = item["rows"]
            require(isinstance(rows, list) and 1 <= len(rows) <= 500 and all(
                isinstance(row, list) and 1 <= len(row) == len(rows[0]) <= 100 for row in rows),
                "Use 1–500 rectangular rows of up to 100 cells each.")
            touched += len(rows)*len(rows[0])
            for row in rows:
                for value in row:
                    _literal(value)
        if "value" in item:
            _literal(item["value"])
        if kind == "replace":
            require(isinstance(item["old"], str) and item["old"] and isinstance(item["new"], str),
                    "Specify exact old and new text.")
            _literal(item["new"])
        if kind == "update_by_key":
            values = item["values"]
            require(isinstance(item["key"], str) and item["key"] and item["value"] not in (None, "") and
                    isinstance(values, dict) and 1 <= len(values) <= 100 and item["key"] not in values,
                    "Use a nonblank key and distinct columns to update.")
            for value in values.values():
                _literal(value)
        if kind == "formula":
            try:
                formula(item["formula"], item["cell"], arithmetic=item.get("arithmetic", False),
                        input_counts=arithmetic_inputs)
                require(sum(arithmetic_inputs) <= 1000, "Limit arithmetic formulas to 1,000 combined inputs.")
            except OfficeError:
                raise
            except ValueError as e:
                raise OfficeError("INVALID_ARGUMENT", str(e)) from e
        if kind == "style":
            layout.validate_style(item)
        if kind in rules.KINDS:
            rules.validate(item)
        if kind in ("chart", "dashboard"):
            require(item.get("type", "bar") in ("bar", "column", "line", "pie") and
                    isinstance(item.get("title", ""), str), "Choose bar, column, line or pie with a text title.")
            if "headers" in item:
                headers = item["headers"]
                require(isinstance(headers, list) and len(headers) == 2 and
                        all(isinstance(h, str) and h.strip() for h in headers) and headers[0] != headers[1],
                        "Use two distinct headers in label, metric order.")
        require(touched <= 2000 and work <= 100000, "Limit writes to 2,000 cells and ranges to 100,000 cells.")


def _load(data, parts, changes):
    """Reject features openpyxl cannot reliably preserve on a round trip."""
    from openpyxl import load_workbook

    count = validations = conditions = 0
    for path, content in parts.items():
        if keep.PART.fullmatch(path) or keep.SHEET_RELS.fullmatch(path):
            continue
        require(re.fullmatch(r"(?:\[Content_Types\]\.xml|_rels/\.rels|docProps/(app|core)\.xml|"
                             r"xl/(?:workbook\.xml|_rels/workbook\.xml\.rels|styles\.xml|sharedStrings\.xml|"
                             r"theme/theme\d+\.xml|worksheets/sheet\d+\.xml))", path),
                "Use an XLSX without links, images or embedded objects.")
        if path.startswith(("xl/worksheets/", "xl/workbook.", "xl/sharedStrings.")):
            root = _xlsx.xml(content)
            for node in root.iter():
                tag = node.tag.split("}")[-1]
                if tag == "dataValidation":
                    validations += 1
                if tag == "cfRule":
                    conditions += 1
                if tag in ("dataValidations", "conditionalFormatting"):
                    require(changes[0]["kind"] not in ("sort_rows", "remove_rows", "remove_columns", "rename_sheet"),
                            "Do not move rows or columns or rename sheets containing validation or conditional rules.")
                lost = _LOST.get(tag)
                if tag == "extLst" and (path == "xl/workbook.xml" or all("/mac/excel/" in ext.get("uri", "") for ext in node)):
                    lost = ""       # Excel adds these to every file
                if tag == "f" and node.get("t", "normal") not in ("normal", "shared"):
                    lost = "formulas over several cells"
                if tag == "definedName" and not node.get("name", "").startswith("_xlnm.") and (
                        changes[0]["kind"] in ("remove_rows", "remove_columns", "add_row", "rename_sheet")):
                    lost = "names for its cells"
                require(not lost, f"This workbook has {lost}, which this change would lose or break. Use a copy without them.")
                if tag == "c":
                    count += 1
                if tag == "mergeCell":
                    _, (x, y, u, v) = _address(node.get("ref"))
                    count += (u-x+1)*(v-y+1)
                require(count <= _xlsx.MAX_CELLS, "Edit at most 100,000 populated and merged cells.")
    require(validations + conditions <= 2000, "Use at most 2,000 validation and formatting rules.")
    book = load_workbook(BytesIO(data), keep_links=False, rich_text=True)
    # openpyxl can otherwise warn and silently discard unsupported conditional rules.
    require(validations == sum(len(s.data_validations.dataValidation) for s in book)
            and conditions == sum(len(cf.rules) for s in book for cf in s.conditional_formatting),
            "An existing validation or conditional rule could not be retained.")
    return book


def _key_targets(ws, item):
    found, _ = rows_.find(ws)
    header = dict(zip(found.names, (c+1 for c in found.columns))) if found else {}
    require(len(header) == len(found.names) and "" not in header and
            {item["key"], *item["values"]} <= header.keys(), "Select unique, exact headers of the table.")
    col, top = header[item["key"]], found.top+1
    hits = []
    for (row, c), cell in ws._cells.items():
        if row > top and col == c and cell.value == item["value"] and cell.data_type not in ("f", "e") and (
                isinstance(cell.value, bool) == isinstance(item["value"], bool)):
            hits.append(row)
    require(len(hits) == 1, "The key must match exactly one row.")
    for key, value in item["values"].items():
        yield ws.cell(hits[0], header[key]), value


def _targets(ws, item):
    kind = item["kind"]
    if kind == "replace":
        _, (x, y, u, v) = _address(item["range"])
        # iter_rows creates cells outside the data extent and moves subsequent appends.
        for i in range(y, v+1):
            for j in range(x, u+1):
                cell = ws._cells.get((i, j))
                if cell is not None and cell.data_type == "s" and cell.value == item["old"]:
                    yield cell, item["new"]
    elif kind == "update_by_key":
        yield from _key_targets(ws, item)
    elif kind == "formula":
        yield ws[item["cell"]], formula(item["formula"], item["cell"], arithmetic=item.get("arithmetic", False))[0]
    else:
        if kind == "append":
            x, y = 1, ws.max_row+1
            require(len(item["rows"][0]) == ws.max_column, "Append rows matching the worksheet width.")
        else:
            _, (x, y, _, _) = _address(item["cell"], True)
        rows = item["rows"] if "rows" in item else [[item["value"]]]
        require(x+len(rows[0])-1 <= 256 and y+len(rows)-1 <= 100000, "Write outside supported limits.")
        if kind == "append" and ws.auto_filter.ref:
            from openpyxl.utils import get_column_letter, range_boundaries

            left, top, right, bottom = range_boundaries(ws.auto_filter.ref)
            if bottom == y-1 and right <= len(rows[0]):
                ws.auto_filter.ref = f"{get_column_letter(left)}{top}:{get_column_letter(right)}{bottom+len(rows)}"
        for i, row in enumerate(rows, y):
            for j, value in enumerate(row, x):
                yield ws.cell(i, j), value


def _value(value):
    if value is None or type(value) in (int, float, bool):
        return value
    return str(value)[:100]


def _saved_results(data):
    """A function that gives {(row, column): the result that the file holds} for the formulas of a sheet."""
    def results(ws):
        from openpyxl import load_workbook

        formulas = [at for at, cell in ws._cells.items() if cell.data_type == "f"]
        if not formulas:
            return {}
        with closing(load_workbook(BytesIO(data), keep_links=False, data_only=True)) as book:
            saved = book[ws.title]._cells
            return {at: saved[at].value for at in formulas if at in saved and saved[at].value is not None}
    return results


def _apply(book, sheet, changes, previewing, retained, results):
    from openpyxl.workbook.properties import CalcProperties

    ws = worksheet(book, sheet)
    require(ws.sheet_state == "visible" and ws.max_row <= 100000 and ws.max_column <= 256,
            "Choose a visible sheet within 100,000 rows and 256 columns.")
    require(len(ws.merged_cells.ranges) <= 500, "Too many merged cells.")
    protected = keep.guard_tables(ws, changes)
    seen = set()
    records = []
    samples = []
    if changes[0]["kind"] in rows_.KINDS:
        info = rows_.apply(ws, changes[0], results(ws))
        result = {"note": info.pop("note")}
        records, changes = [{"kind": changes[0]["kind"], **info}], []
    else:
        result = {}
    changes = [dict(item, range=ws.dimensions) if item["kind"] == "replace" and "range" not in item else item
               for item in changes]
    # Apply data first. A formula or chart referencing a later edit must use the final values.
    for item in changes:
        kind = item["kind"]
        info = {"kind": kind}
        records.append(info)
        if kind in rules.KINDS or kind in ("style", "chart", "dashboard"):
            if "range" in item:
                info["range"] = item["range"]
            continue
        before = len(seen)
        for cell, value in _targets(ws, item):
            ref = cell.coordinate
            require(len(seen) < 2000 and ref not in seen, "Repeated destination or more than 2,000 updates.")
            require(ref not in ws.merged_cells and cell.data_type != "f",
                    "Cannot overwrite an existing formula or merged cell.")
            require(not any(l <= cell.column <= r and t <= cell.row <= b for l, t, r, b in protected),
                    "Keep table headings and totals unchanged.")
            seen.add(ref)
            if previewing and len(samples) < 10:
                samples.append({"cell": ref, "before": _value(cell.value), "after": _value(value)})
            if kind == "formula":
                cell.value = value
            else:
                put(ws, [[value]], ref)
        require(len(seen) > before, "No matching cells for the requested edit.")
        info["cells"] = len(seen)-before
    # Resolve all targets before any formatting can expand the worksheet.
    styles = []
    budget = _xlsx.MAX_CELLS
    for item, info in zip(changes, records):
        if item["kind"] in rules.KINDS:
            info.update(rules.apply(ws, item))
        if item["kind"] == "style":
            area = layout.target(ws, item)
            info["range"] = area
            if previewing:
                info["options"] = {k: v for k, v in item.items() if k in layout.FIELDS}
            styles.append(dict(item, range=area))
        if "range" in info or item["kind"] == "replace":
            _, (x, y, u, v) = _address(info.get("range") or item["range"])
            budget -= (u-x+1)*(v-y+1)
            require(budget >= 0, "Limit the combined area to 100,000 cells.")
    for item in styles:
        layout.style(ws, item)
    for item in changes:
        if item["kind"] in ("chart", "dashboard"):
            layout.chart(ws, item)
    book.calculation = book.calculation or CalcProperties()
    book.calculation.fullCalcOnLoad = True
    result.update(sheet=ws.title, changes=records, changed_cells=len(seen))
    calculated = _calculations(ws, changes)
    if previewing:
        result.update(preview=samples, truncated=len(seen) > len(samples),
                      calculated={key: _value(val) for key, val in list(calculated.items())[:10]})
    else:
        result["_expected"] = _fingerprint(book, calculated, retained)
    return result


def _calculations(ws, changes):

    values = {}
    for item in changes:
        if item["kind"] == "formula":
            target = ws[item["cell"]]
            code, result = formula(item["formula"], item["cell"], ws, arithmetic=item.get("arithmetic", False))
            check(target.data_type == "f" and target.value == code, "formula text")
            values[target.coordinate] = result
    return values


def _fingerprint(book, calculated, retained):
    """Compare the reopened values, formulas, styling and layout against in-memory intent."""
    from openpyxl.cell.cell import MergedCell
    from openpyxl.cell.rich_text import CellRichText
    from openpyxl.utils.cell import coordinate_to_tuple
    from openpyxl.utils.datetime import to_excel

    digest = sha256()

    def add(*parts):
        digest.update(repr(parts).encode("utf-8"))

    def color(value):
        return (value.type, value.value, value.tint) if value is not None else None

    # Excel stores 12 and 12.0 as the same number. XLOOKUP can return either.
    add({k: float(v) if type(v) in (int, float) else v for k, v in calculated.items()})
    for ws in book:
        add(ws.title, ws.sheet_state, ws.freeze_panes, ws.auto_filter.ref, sorted(map(str, ws.merged_cells.ranges)))
        for dv in ws.data_validations.dataValidation:
            add(dict(dv), dv.formula1, dv.formula2)
        for cf in ws.conditional_formatting:
            for rule in cf.rules:
                dxf = rule.dxf
                add(str(cf.sqref), rule.type, rule.operator, rule.formula, rule.priority, rule.stopIfTrue,
                    color(dxf.fill.fgColor) if dxf and dxf.fill else None,
                    color(dxf.font.color) if dxf and dxf.font else None)
        for key, col in sorted(ws.column_dimensions.items()):
            add(key, f"{col.width or 13:.10g}", bool(col.hidden))
        for key, row in sorted(ws.row_dimensions.items()):
            if row.height is not None:
                add(key, f"{row.height:.10g}")
        for key, cell in sorted(ws._cells.items()):
            value = cell.value
            if value in (None, "") and not cell.has_style or isinstance(cell, MergedCell):
                continue
            if isinstance(value, CellRichText):
                value = [str(part) for part in value]
            if isinstance(value, (date, time, timedelta)):
                value = to_excel(value, book.epoch)
            if type(value) in (int, float):
                require(math.isfinite(value), "Invalid numeric cell.")
                value = format(value, ".15g")
            add(key, "n" if cell.data_type == "d" else cell.data_type if value not in (None, "") else "",
                None if value == "" else value, cell.number_format.casefold(), cell.font.bold, cell.font.italic,
                cell.font.underline, cell.font.name, cell.font.size, color(cell.font.color), cell.fill.patternType,
                color(cell.fill.fgColor), cell.alignment.horizontal or "general", cell.alignment.vertical or "bottom", bool(cell.alignment.wrap_text),
                cell.alignment.text_rotation, cell.alignment.indent,
                [(side.style, color(side.color)) if side else None for side in (
                    cell.border.top, cell.border.bottom, cell.border.left, cell.border.right)])
        if retained:   # the complete chart XML is checked separately, including unnamed or multi-series charts
            continue
        for graph in ws._charts:
            anchor = graph.anchor
            position = coordinate_to_tuple(anchor) if isinstance(anchor, str) else (
                anchor._from.row + 1, anchor._from.col + 1)
            add(type(graph).__name__, getattr(graph, "barDir", None), position, graph.title.tx.rich.p[0].r[0].t,
                [(s.val.numRef.f, bool(s.cat.strRef), (s.cat.strRef or s.cat.numRef).f) for s in graph.series])
    return digest.hexdigest()


def _prepare(store, file_id, sheet, changes, filename=None):
    validate_changes(changes)
    try:
        data = store.read(file_id, {"xlsx"})
        parts = keep.safe_parts(data)
        retained = keep.inspect(parts, changes)
        with closing(_load(data, parts, changes)) as book:
            result = _apply(book, sheet, changes, filename is None, retained, _saved_results(data))
            # A change of the looks leaves every result as it is.
            steady = all(c["kind"] in _LOOKS for c in changes)
            saved = _xlsx.saved_results(parts) if steady and any(c.data_type == "f" for s in book for c in s._cells.values()) else ()
            if retained:
                raw = keep.restore(book, parts, retained, saved)
                note = "Existing charts and tables retain their ranges. Refresh chart data in Excel."
                result["note"] = (result.get("note", "") + " " + note).strip()
                if filename is not None:
                    result["_retained"] = retained
                    result.update(store.save(filename, "xlsx", raw))
            elif filename is not None:
                result.update(save_book(store, book, filename, *([saved] if any(saved) else [])))
            return result
    except OfficeError:
        raise
    except ValueError as e:
        raise OfficeError("INVALID_ARGUMENT", "Use a supported, unprotected workbook and simple cell values.") from e


def preview(store, file_id, sheet, changes):
    return _prepare(store, file_id, sheet, changes)


def edit(store, file_id, sheet, filename, changes):
    return _prepare(store, file_id, sheet, changes, filename)


def verify_edit(raw, args, result):
    from openpyxl import load_workbook

    retained = result.pop("_retained", None)
    if retained:
        check(keep.signature(_xlsx.package(raw)) == retained, "original charts, drawings and tables")
    with closing(load_workbook(BytesIO(raw), keep_links=False, rich_text=True)) as book:
        # A renamed sheet has its new name in the saved file.
        ws = worksheet(book, result["sheet"])
        calculated = _calculations(ws, args["changes"])
        check(_fingerprint(book, calculated, retained) == result.pop("_expected"), "saved values and layout")
    return "Saved workbook values, layout, chart references and local formulas"


def audit(store, file_id, sheet, cell_range=""):
    """Run the existing static reviewer without executing user-authored expressions."""
    from openpyxl import load_workbook
    from ._excel_audit import MAX_TARGETS, review

    if cell_range:
        _, (left, top, right, bottom) = _address(cell_range)
        require((right-left+1)*(bottom-top+1) <= MAX_TARGETS, f"Choose a formula range of up to {MAX_TARGETS} cells.")
    raw = store.read(file_id, {"xlsx"})
    _xlsx.package(raw)
    with closing(load_workbook(BytesIO(raw), read_only=True, keep_links=False)) as book:
        name = worksheet(book, sheet).title
    try:
        report = review(raw, name, cell_range=cell_range)
    except ValueError as e:
        raise OfficeError("INVALID_ARGUMENT", "Use a smaller sheet with ordinary formulas.") from e
    while len(json.dumps(report, ensure_ascii=False)) > 15000:
        items = report["details"] or report["findings"]
        require(items, "Select fewer cells for the formula report.")
        items.pop()
        report["truncated"] = True
    return report
