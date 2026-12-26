"""Opt-in workbook reads for binary arithmetic on earlier cells in the same row."""

from decimal import localcontext
import operator
import re

from llmserver.office_base import OfficeError, require
from ._numbers import number
from ._xlsx import Broken, values

CELL = r"[A-Za-z]{1,3}[1-9][0-9]{0,5}"
BINARY = re.compile(rf"=({CELL})\s*([+\-*/])\s*({CELL})")
ARITHMETIC = {"+": operator.add, "-": operator.sub, "*": operator.mul, "/": operator.truediv}


def _compute(row, row_index, column, computed, exclude):
    """References strictly decrease in column number. Resolve each dependency once per row."""
    from openpyxl.utils.cell import coordinate_to_tuple

    require((column, row_index) != exclude, "Formula indirectly refers to its own cell.")
    if column in computed:
        return computed[column]
    cell = row[column - 1]
    if cell.data_type == "f":
        expr = cell.value
        match = (isinstance(expr, str) and len(expr) <= 64 and expr.isprintable()
                 and BINARY.fullmatch(expr))
        require(match, "Use one arithmetic operator on two local cells, or export values.")
        args = []
        for address in (match[1], match[3]):
            r, c = coordinate_to_tuple(address)
            require(r == row_index and 1 <= c < column, "Use earlier cells in the same row.")
            args.append(_compute(row, row_index, c, computed, exclude))
        require(match[2] != "/" or args[1], "Cannot divide by zero.")
        result = ARITHMETIC[match[2]](*args)
        require(not result or -100 <= result.adjusted() <= 100, "Unsupported arithmetic result.")
    else:
        result = number(cell.value) if cell.data_type == "n" and type(cell.value) in (int, float) else None
        require(result is not None, "Arithmetic needs two finite numeric cells.")
    computed[column] = result
    return result


def read_rows(ws, *, min_row, min_col, max_row, max_col, header=False, exclude=None):
    """Read just the requested values and any dependencies to the left of the selection. In a table with a `header`,
    another formula such as the sum of a total row stays without a result."""
    require(1 <= min_col <= max_col <= 100 and 1 <= min_row <= max_row <= 1048576
            and max_row - min_row < 1000 + int(header), "Use the first 100 columns and up to 1,000 data rows.")
    rows = ws.iter_rows(min_col=1, min_row=min_row, max_col=max_col, max_row=max_row)
    for i, row in enumerate(rows, min_row):
        computed = {}
        selected = []
        for j, cell in enumerate(row[min_col - 1:], min_col):
            require(cell.data_type != "e", "Choose cells without errors.")
            if cell.data_type == "f":
                require(not header or i != min_row, "Use literal headers.")
                # Preserve integers across chained calculations within the accepted numeric range.
                try:
                    with localcontext() as ctx:
                        ctx.prec = 110
                        n = _compute(row, i, j, computed, exclude)
                    selected.append(int(n) if n == int(n) else float(n))
                except OfficeError as e:
                    if not header:
                        raise
                    selected.append(Broken(cell.coordinate, str(e)))
            else:
                selected.append(cell.value)
        yield values(selected)


def read_rectangle(ws, bounds, *, exclude=None):
    left, top, right, bottom = bounds
    rows = read_rows(ws, min_col=left, min_row=top, max_col=right, max_row=bottom, exclude=exclude)
    return [value for row in rows for value in row]
