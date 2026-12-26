"""Typed, bounded Excel entry validation and live row highlighting. No free-form formula input."""

from datetime import date
import re

from llmserver.office_base import require
from . import _excel_rows, _xlsx
from ._excel_columns import condition, typed

KINDS = {
    "validation": ({"range"}, {"type", "values", "min", "max"}),
    "highlight_rows": ({"filters", "color"}, {"match"}),
}
_SIGNS = {"eq": "=", "ne": "<>", "lt": "<", "lte": "<=", "gt": ">", "gte": ">="}


def _bound(value, kind):
    if kind == "date":
        require(isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value),
                "Supply dates as YYYY-MM-DD.")
        result = typed(value, "date", None)
        require(result.year >= 1900, "Use dates from 1900 onwards.")
        return result
    require(type(value) in (int, float, str), "Supply a numeric limit.")
    result = typed(value, "number", None)
    require(len(result.as_tuple().digits) <= 15, "Use up to 15 significant digits.")
    return result


def _literal(value):
    if isinstance(value, date):
        return f"DATE({value.year},{value.month},{value.day})"
    return str(value)


def _entry(item):
    kind = item.get("type", "list")
    if kind == "list":
        values = item.get("values")
        require(not item.keys() & {"min", "max"} and isinstance(values, list) and 1 <= len(values) <= 50 and
                all(isinstance(v, str) and v and v == v.strip() and not re.search(r'[,;"\x00-\x1f]|^[=+@]', v)
                    for v in values) and len({v.casefold() for v in values}) == len(values),
                "Supply 1–50 distinct dropdown values without commas, semicolons, quotes or formulas.")
        literal = ",".join(values)
        require(len(literal.encode("utf-16-le")) <= 510, "Dropdown including separators must fit 255 characters.")
        return dict(type="list", formula1=f'"{literal}"')
    require(kind in ("date", "number") and "values" not in item and {"min", "max"} <= item.keys(),
            "Provide min and max for date or number validation.")
    low, high = (_bound(item[key], kind) for key in ("min", "max"))
    require(low <= high, "The lower bound must be at most the upper bound.")
    return dict(type="decimal" if kind == "number" else "date", operator="between",
                formula1=_literal(low), formula2=_literal(high))


def _predicate(clause, ref):
    op = clause["operator"]
    if op in ("blank", "nonblank"):
        return ref + ('=""' if op == "blank" else '<>""')
    value = clause["value"]
    kind = clause.get("type", "text" if op in ("eq", "ne", "contains") else "number")
    if kind != "text":
        expected = _literal(_bound(value, kind))
        lhs = f"INT({ref})" if kind == "date" else ref
        return f"AND(ISNUMBER({ref}),{lhs}{_SIGNS[op]}{expected})"
    text = str(value)
    if op == "contains":
        text = re.sub(r"([~?*])", r"~\1", text)
    require(not re.search(r"[\x00-\x1f]", text) and len(text.encode("utf-16-le")) <= 510,
            "Use a short literal for a text condition.")
    text = '"' + text.replace('"', '""') + '"'
    if op == "contains":
        return f"ISNUMBER(SEARCH({text},{ref}))"
    return f'AND({ref}<>"",({ref}&""){_SIGNS[op]}{text})'


def validate(item):
    if item["kind"] == "validation":
        _entry(item)
        return
    conditions = item["filters"]
    require(isinstance(item["color"], str) and item["color"] in _excel_rows.COLORS and
            isinstance(conditions, list) and 1 <= len(conditions) <= 8 and item.get("match", "all") in ("all", "any"),
            "Choose a color and one to eight row filters with match all or any.")
    for clause in conditions:
        condition(clause, None)
        _predicate(clause, "$A2")


def apply(ws, item):
    """Resolve after data changes and before styling can extend the worksheet's used range."""
    from openpyxl.formatting.rule import FormulaRule
    from openpyxl.styles import PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.cell_range import CellRange
    from openpyxl.worksheet.datavalidation import DataValidation

    if item["kind"] == "validation":
        area = CellRange(item["range"].upper())
        require(all(area.isdisjoint(r) for r in ws.merged_cells.ranges), "Avoid merged cells in validation ranges.")
        require(all(area.isdisjoint(r) for rule in ws.data_validations.dataValidation for r in rule.sqref.ranges),
                "This range already has data validation.")
        rule = DataValidation(**_entry(item), allow_blank=True, showErrorMessage=True, errorStyle="stop")
        rule.add(str(area))
        ws.add_data_validation(rule)
        details = {"choices": len(item["values"])} if "values" in item else {"min": item["min"], "max": item["max"]}
        return {"range": str(area), "type": item.get("type", "list"), **details}

    require(ws.max_row >= 2 and not ws.merged_cells.ranges, "Row highlighting needs unmerged data below row 1.")
    area = f"A2:{get_column_letter(ws.max_column)}{ws.max_row}"
    _xlsx.address(area)
    parts = []
    for clause in item["filters"]:
        index = _excel_rows.Table(ws).column(clause["column"])
        ref = "$" + get_column_letter(index) + "2"
        # Excel compares text and numbers by type. Reject uncertain numeric/date
        # criteria rather than generating a visually plausible but wrong rule.
        if clause.get("type") in ("number", "date") or clause["operator"] in ("lt", "lte", "gt", "gte"):
            for pos in range(2, ws.max_row + 1):
                cell = ws._cells.get((pos, index))
                if cell is None or cell.value in (None, "") or cell.data_type == "f":
                    continue
                date_test = clause.get("type") == "date"
                require(isinstance(cell.value, date) if date_test else type(cell.value) in (int, float),
                        "Use a numeric or date column of the requested type. Normalize text values before highlighting.")
        parts.append(_predicate(clause, ref))
    join = "OR" if item.get("match") == "any" else "AND"
    formula = f"{join}({','.join(parts)})" if len(parts) > 1 else parts[0]
    fill = PatternFill("solid", fgColor="FF" + _excel_rows.COLORS[item["color"]])
    # Imported rules can have gaps in their priorities. Keep their ordering intact,
    # including when a later style change adds a negative-value rule.
    rules = ws.conditional_formatting
    rules.max_priority = max((r.priority for group in rules for r in group.rules), default=0)
    rule = FormulaRule(formula=[formula], fill=fill)
    rules.add(area, rule)
    return {"range": area, "conditions": len(parts), "color": item["color"], "priority": rule.priority}
