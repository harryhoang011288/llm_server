"""Classic Excel issue reports, normalized exports and ordered consolidation of owned tables."""

from decimal import localcontext
import re

from llmserver.office_base import require
from ._excel_columns import MAX_TEXT, Columns, load_source, numeric, plain, typed
from ._tables import MAX_CELLS

_COMMON = {"kind", "header_row", "cell_range"}
_CHECK = {"required", "keys", "total", "numbers", "dates"}
_CLEAN = {"trim", "split", "unique_by", "numbers", "dates"}


def _label(value):
    return isinstance(value, str) and 1 <= len(value) <= 200 and value == value.strip() and not re.search(r"[\x00-\x1f]", value)


def _names(values):
    require(isinstance(values, list) and 1 <= len(values) <= 100 and all(map(_label, values))
            and len(values) == len(set(values)), "Specify distinct, nonempty column names.")


def validate(q):
    if q["kind"] == "consolidate":
        ids = q["file_ids"]
        require(q.keys() <= _COMMON | {"file_ids", "source_column"} and isinstance(ids, list)
                and 1 <= len(ids) <= 19 and all(isinstance(i, str) and re.fullmatch(r"[A-Za-z0-9_-]{8,64}", i) for i in ids)
                and len(ids) == len(set(ids)) and _label(q.get("source_column", "Source")),
                "Use 1–19 additional distinct file IDs and an optional source_column name.")
        return
    allowed = _CHECK if q["kind"] == "validate" else _CLEAN
    require(q.keys() <= _COMMON | allowed | {"locale"} and q.keys() & allowed, "Specify checks or cleaning options.")
    for key in (q.keys() & allowed) - {"total", "split"}:
        _names(q[key])
    numbers = set(q.get("numbers", []))
    if "total" in q:
        total = q["total"]
        require(isinstance(total, dict) and total.keys() == {"column", "parts"} and _label(total["column"]),
                "Specify the total column and a list of component columns.")
        _names(total["parts"])
        require(total["column"] not in total["parts"], "Keep the total separate from its components.")
        numbers.update([total["column"], *total["parts"]])
    require(numbers.isdisjoint(q.get("dates", [])), "A column cannot contain both dates and numbers.")
    if "split" in q:
        split = q["split"]
        require(isinstance(split, dict) and split.keys() == {"column", "separator", "names"}
                and _label(split["column"]) and isinstance(split["separator"], str) and 1 <= len(split["separator"]) <= 50,
                "Specify a split column, a literal separator and new column names.")
        _names(split["names"])
        require(len(split["names"]) >= 2, "Specify at least two new column names.")


def _blank(value):
    return value is None or value == ""


def _text(value):
    return "" if _blank(value) else str(value)


def _columns(headers, names):
    if not isinstance(names, list) or not names or len(names) != len(set(names)):
        raise ValueError("Specify distinct columns")
    return [headers.index(name) for name in names]


def _positions(headers, names):
    require(all(name in headers for name in names), "Select exact source headers for checks and cleaning.")
    return _columns(headers, names) if names else []


def issues(headers, rows, columns, q):
    keys = _positions(headers, q.get("keys", []))
    dates = _positions(headers, q.get("dates", []))
    required = set(_positions(headers, q.get("required", []))) | set(keys)
    numbers = set(_positions(headers, q.get("numbers", [])))
    if "total" in q:
        total = q["total"]
        target, *parts = _positions(headers, [total["column"], *total["parts"]])
        required.update([target, *parts])
        numbers.update([target, *parts])
    styles = {i: columns.style(headers[i]) for i in sorted(numbers)}
    order = {i: columns.dates(headers[i], mixed=True) for i in dates}
    seen, output = {}, []
    key_name = ", ".join(q.get("keys", []))
    # Record numbers exclude blank rows, consistently for CSV and worksheets with leading title rows.
    for line, values in enumerate(rows, 1):
        empty = {i for i, value in enumerate(values) if not _text(value).strip()}
        for i in sorted(required & empty):
            output.append([line, headers[i], "Missing", None, None])
        if keys and empty.isdisjoint(keys):
            key = tuple(_text(values[i]) for i in keys)
            if key in seen:
                output.append([line, key_name, f"Duplicate of record {seen[key]}", None, None])
            else:
                seen[key] = line
        for i in dates:
            if i not in empty:
                try:
                    typed(values[i], "date", order[i])
                except ValueError:
                    output.append([line, headers[i], "Invalid date", None, values[i]])
        amounts = {}
        for i, style in styles.items():
            if i not in empty:
                amount = numeric(values[i], style)
                if amount is None:
                    output.append([line, headers[i], "Invalid number", None, values[i]])
                else:
                    amounts[i] = amount
        if "total" in q and target in amounts and all(i in amounts for i in parts):
            with localcontext() as ctx:
                ctx.prec = 340
                expected = sum(amounts[i] for i in parts)
            if amounts[target] != expected:
                # Keep the exact decimal in the report even when it exceeds Excel's 15 significant digits.
                output.append([line, headers[target], "Incorrect total", str(expected), values[target]])
        require((len(output) + 1) * 5 <= MAX_CELLS, "Too many issues. Use a smaller table.")
    columns.notes.append(f"Checked {len(rows)} nonblank records, found {len(output)} issues")
    return ["Record", "Column", "Problem", "Expected", "Actual"], output


def clean(headers, rows, columns, q):
    names = list(headers)
    rows = [list(row) for row in rows]
    trim = _positions(names, q.get("trim", []))
    for row in rows:
        for i in trim:
            if isinstance(row[i], str):
                row[i] = row[i].strip()
    if "split" in q:
        split = q["split"]
        i, = _positions(names, [split["column"]])
        count = len(split["names"])
        names[i:i+1] = split["names"]
        require(len(names) <= 100 and len(set(names)) == len(names) and (len(rows)+1)*len(names) <= MAX_CELLS,
                "Splitting would duplicate a header or exceed table limits.")
        for row in rows:
            values = _text(row[i]).split(split["separator"], count-1)
            row[i:i+1] = values + [None] * (count - len(values))
    keys = _positions(names, q.get("unique_by", []))
    dates = _positions(names, q.get("dates", []))
    numbers = _positions(names, q.get("numbers", []))
    # The split may have created new columns. Determine numeric conventions on the resulting values.
    parsed = Columns(names, rows, q.get("locale")) if "split" in q else columns
    styles = {i: parsed.style(names[i]) for i in numbers}
    order = {i: parsed.dates(names[i]) for i in dates}
    if parsed is not columns:
        columns.notes.extend(parsed.notes)
    seen, result = set(), []
    for row in rows:
        for i, style in styles.items():
            if not _blank(row[i]):
                amount = numeric(row[i], style)
                require(amount is not None and len(amount.as_tuple().digits) <= 15,
                        "Check number format and precision. Run a validation report first.")
                row[i] = plain(amount)
        for i in dates:
            if not _blank(row[i]):
                row[i] = typed(row[i], "date", order[i]).isoformat()
        if keys:
            require(all(_text(row[i]).strip() for i in keys), "Every deduplication key needs a value.")
            key = tuple(_text(row[i]) for i in keys)
            if key in seen:
                continue
            seen.add(key)
        result.append(row)
    if keys:
        columns.notes.append(f"Kept the first record per key, removed {len(rows)-len(result)} duplicates")
    return names, result


def consolidate(store, file_id, sheet, q):
    require(file_id not in q["file_ids"], "Use each source file only once.")
    label = q.get("source_column")
    names, result, chars = None, [], 0
    seen_names = set()
    for fid in [file_id, *q["file_ids"]]:
        # All lookups, including verification replays, use the current account and recheck file expiry.
        name = store.get(fid)["name"]
        if label:
            require(name not in seen_names, "Choose distinct filenames when recording the source.")
            seen_names.add(name)
        headers, rows, *_ = load_source(store, fid, sheet, q)
        if names is None:
            names = list(headers)
            require(label not in names and len(names) + bool(label) <= 100, "Choose a free source column.")
        require(set(headers) == set(names), "Consolidation requires the same set of column names.")
        order = _columns(headers, names)
        require((len(result)+len(rows)+1) * (len(names) + bool(label)) <= MAX_CELLS, "Too many cells to consolidate.")
        chars += sum(len(v) for r in rows for v in r if isinstance(v, str)) + (len(name)*len(rows) if label else 0)
        require(chars <= MAX_TEXT, "Combined data exceeds the text limit.")
        result.extend([r[i] for i in order] + ([name] if label else []) for r in rows)
    return names + ([label] if label else []), result
