"""Finds the table on a sheet that also has titles above it, signatures below it or empty columns around it."""
from datetime import date
from typing import NamedTuple

from . import _details, _xlsx
from ._numbers import number


class Area(NamedTuple):
    top: int       # the place of its header
    names: list    # the names of its columns, "" for one without a name
    rows: list     # the places of the rows below
    columns: list  # the places of its columns
    note: str = ""


def _size(row):
    return sum(v is not None and str(v).strip() != "" for v in row)


def _number(v):
    n = None if v is None or isinstance(v, bool) else number(v)
    return number(v, True) if n is None and isinstance(v, str) else n


def _is_number(v):
    return isinstance(v, _xlsx.Broken) or _number(v) is not None


def _is_heading(v):
    """Text, a year or a month, as in a header row."""
    return isinstance(v, date) or isinstance(v, str) and not _is_number(v) or _number(v) in range(1990, 2101)


def header(rows):
    """The place of the header row: the first one with mostly text cells and about as many cells as the table has columns.
    Titles above it have fewer."""
    sizes = [_size(row) for row in rows[:50]]
    usual = sorted(sizes)[len(sizes) * 3 // 4] if sizes else 0
    wide = [i for i, n in enumerate(sizes[:20]) if n and n * 5 >= usual * 3]
    return next((i for i in wide if sum(map(_is_heading, rows[i])) * 2 >= sizes[i]), wide[0] if wide else 0)


def _only_table(rows, lines):
    """The rows of the sheet's first table. Blank rows separate it from titles above and signatures below, but they may
    also separate groups of its rows. `lines`: each row's place in the sheet."""
    starts = [k for k, line in enumerate(lines) if not k or line > lines[k - 1] + 1]
    ends = starts[1:] + [len(rows)]
    parts = [rows[a:b] for a, b in zip(starts, ends)]
    if len(parts) < 2 or max(map(len, parts)) == 1:
        return rows
    size = [max(map(_size, part)) for part in parts]
    tables = [k for k, part in enumerate(parts) if len(part) > 1 and size[k] > 1]
    tables = [k for k in tables if any(_is_number(v) for row in parts[k][1:] for v in row)] or tables or [0]
    main = next(k for k in tables if size[k] > 2 or max(size[j] for j in tables) < 4)  # not "Rate | 25400" above it
    keep = list(parts[main])
    amounts = [c for c in range(max(map(len, keep))) if sum(c < len(row) and _is_number(row[c]) for row in keep) * 2 >= len(keep)]

    def cells(row):
        return [row[c] for c in amounts if c < len(row) and _size([row[c]])]

    def belongs(row):
        numbers = [_is_number(v) for v in cells(row)]
        return any(numbers) if _details.names_total(next(v for v in row if _size([v]))) else (
            bool(numbers) and all(numbers) and _size(row) >= max(3, size[main] / 2))

    if main and amounts and all(map(_is_number, cells(keep[0]))):  # a blank row below the column names
        names = cells(parts[main - 1][-1])
        if len(names) == len(amounts) and not any(map(_is_number, names)):
            keep.insert(0, parts[main - 1][-1])
    for part in parts[main + 1:]:
        if not all(map(belongs, part)):
            if any(c < len(row) and _is_number(row[c]) for row in part for c in amounts) if amounts else max(map(_size, part)) > 1:
                break       # another table
            continue
        keep += part
    return keep


def area(rows, merged=()):
    """Where the table of a sheet is, or None for an empty sheet. A first row that names every column is the header of
    all rows below it. `merged`: (left, top, right, bottom) of the sheet's merged cells, counted from 1 as in Excel."""
    filled = [i for i, row in enumerate(rows) if _size(row)]
    if not filled:
        return None

    def used(places):
        found = {c for i in places for c, v in enumerate(rows[i]) if _size([v])}
        return list(range(min(found), max(found) + 1)), found

    def texts(i):
        return [str(rows[i][c]).strip() if c < len(rows[i]) and rows[i][c] is not None else "" for c in columns]

    columns, _ = used(filled)
    names = texts(filled[0])
    if "" not in names and len(set(names)) == len(names):
        return Area(filled[0], names, filled[1:], columns)
    kept = {id(row) for row in _only_table([rows[i] for i in filled], filled)}
    places = [i for i in filled if id(rows[i]) in kept]
    top, *places = places[header([rows[i] for i in places]):]
    columns, found = used([top, *places])
    joined = {c - 1 for a, b, z, d in merged if b <= top + 1 <= d and z > a for c in range(a, z + 1)}
    columns = [c for c in columns if c in found or c not in joined]  # one name for two columns, but only one is in use
    names = texts(top)
    if places and "" in names and all(name or c in joined for name, c in zip(names, columns)):
        # "Số lượng" over "Nhập" and "Xuất": the next row has the names of the columns under a merged cell.
        group, both = "", []
        for name, own in zip(names, texts(places[0])):
            group = name or group
            both.append(f"{group} / {own}" if own and own != group else name)
        if "" not in both and not any(map(_is_number, rows[places[0]])):
            names, places = both, places[1:]
    left_out = [i for i in filled if places and i > places[-1] and _size(rows[i]) > 1 and any(map(_is_number, rows[i]))]
    note = f"Only the table in rows {top + 1}-{places[-1] + 1} was read, not the numbers below it" if left_out else ""
    return Area(top, names, places, columns, note)


def single(rows, found):
    """Whether this area is one table. Below a blank row, area() may also have taken the rows of a second one."""
    places = [found.top, *found.rows]
    return len(_only_table([rows[i] for i in places], places)) == len(places)
