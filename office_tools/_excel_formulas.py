"""Small Excel formula grammar. Only reconstructed local references and typed literals reach XLSX."""
import math
import operator
import re
from decimal import Decimal

from . import _numbers, _xlsx
from ._mcp_tables import require

_COMPARE = {"=": operator.eq, "<>": operator.ne, "<": operator.lt, "<=": operator.le,
            ">": operator.gt, ">=": operator.ge}
_AGGREGATE = {"SUM": sum, "AVERAGE": lambda xs: sum(xs)/len(xs), "MIN": min, "MAX": max, "COUNT": len}
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")
_COMPARISON = r"(>=|<=|<>|>|<|=)"
_CELL = r"[A-Za-z]{1,3}[1-9][0-9]{0,5}"
_BINARY = re.compile(rf"=({_CELL})\s*([+\-*/])\s*({_CELL})")
_ARITHMETIC = {"+": operator.add, "-": operator.sub, "*": operator.mul, "/": operator.truediv}


def _numeric(raw):
    if not re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", raw):
        raise ValueError("Expected a plain dot-decimal number")
    if _numbers.UNCLEAR.fullmatch(raw) and raw.endswith("00"):
        raise ValueError(f"{raw} is unclear. Write {raw.replace('.', '')} or {float(raw):g}")
    n = Decimal(raw)
    if len(raw) > 100 or len(n.as_tuple().digits) > 15 or (n and abs(n) < Decimal("1e-100")):
        raise ValueError("Keep high precision values as text")
    return raw


def _literal(token):
    if _NUMBER.fullmatch(token):
        return Decimal(_numeric(token))
    require(re.fullmatch(r'"(?:[^"\x00-\x1f]|"")*"', token) and len(token) <= 122,
            "Use a short double-quoted string or a plain number.")
    return token[1:-1].replace('""', '"')


def _criterion(token):
    """Reject ambiguous numeric coercion and wildcards rather than simulating Excel incorrectly."""
    value = _literal(token)
    sign = "="
    if isinstance(value, str):
        if match := re.match(_COMPARISON, value):
            sign, value = match[1], value[match.end():]
        require(value.strip() and not re.search(r"[*?~]", value), "Use a nonempty criterion without wildcards.")
        if _NUMBER.fullmatch(value):
            value = Decimal(_numeric(value))
        else:
            require(sign in ("=", "<>") and not re.match(r"[-+.\d=<%>]", value), "Use simple text or numbers.")
            value = value.casefold()
    return sign, value


def _typed(value):
    if isinstance(value, str):
        return value.casefold()
    require(type(value) in (int, float) and math.isfinite(value), "Use literal text or numeric formula inputs.")
    return Decimal(str(value))


def formula(source, cell, sheet=None, *, arithmetic=False, input_counts=None):
    """Return a canonical formula and, when a sheet is given, its independently calculated value."""
    require(isinstance(source, str) and len(source) <= 512 and not re.search(r"[\x00-\x1f]", source),
            "Use a short Excel formula.")
    if binary := _BINARY.fullmatch(source):
        function = binary[2]
        args = [binary[1], binary[3]]
    else:
        match = re.fullmatch(r"=([a-zA-Z]+|_xlfn\.XLOOKUP)\((.+)\)", source)
        require(match, "Use one supported Excel function or a single arithmetic operation on two cells.")
        function = match[1].upper().removeprefix("_XLFN.")
        args = [s.strip() for s in re.split(r',(?=(?:[^"]*"[^"]*")*[^"]*$)', match[2])]
    require(type(arithmetic) is bool and (not arithmetic or binary or function in _AGGREGATE),
            "Arithmetic mode requires a binary expression or one numeric aggregate.")
    _, (cx, cy, _, _) = _xlsx.address(cell, True)
    total = 0
    shapes = set()

    def read(index, single=False):
        nonlocal total
        area, (x, y, u, v) = _xlsx.address(args[index], single)
        args[index] = area
        require(not (x <= cx <= u and y <= cy <= v), "Formula refers to its own cell.")
        total += (u-x+1)*(v-y+1)
        if arithmetic:
            require(u <= 100 and total <= 1000, "Use up to 1,000 arithmetic input cells in the first 100 columns.")
        else:
            require(total <= 5000, "Limit a formula to 5,000 input cells.")
        if not single:
            shapes.add((u-x+1, v-y+1))
        if sheet is None:
            return []
        if arithmetic:
            from ._excel_arithmetic import read_rectangle
            return read_rectangle(sheet, (x, y, u, v), exclude=(cx, cy))
        vals = []
        for row in sheet.iter_rows(min_row=y, max_row=v, min_col=x, max_col=u):
            for c in row:
                require(c.data_type not in {"f", "e"} and c.value not in (None, ""),
                        "Use populated literal input cells without formulas or errors.")
                vals.append(c.value)
        return vals

    computed = None
    if binary:
        left, right = read(0, True), read(1, True)
        if sheet is not None:
            a, b = _typed(left[0]), _typed(right[0])
            require(isinstance(a, Decimal) and isinstance(b, Decimal), "Use two numeric cells.")
            require(function != "/" or b != 0, "Cannot divide by zero.")
            computed = _ARITHMETIC[function](a, b)
    elif function in _AGGREGATE:
        require(len(args) == 1, "Supply one range.")
        values = [_typed(v) for v in read(0)]
        require(all(isinstance(v, Decimal) for v in values), "Use a numeric range.")
        if values:
            computed = _AGGREGATE[function](values)
    elif function == "IF":
        require(len(args) == 3, "IF needs a comparison and two outcomes.")
        test = re.fullmatch(rf"({_CELL})\s*{_COMPARISON}\s*(.+)", args[0])
        require(test and _NUMBER.fullmatch(test[3]), "Compare a single cell with a number.")
        args[0] = test[1]
        value = read(0, True)
        threshold = Decimal(_numeric(test[3]))
        args[0] += test[2] + test[3]
        yes, no = map(_literal, args[1:])
        if value:
            n = _typed(value[0])
            require(isinstance(n, Decimal), "Use a numeric test cell.")
            computed = yes if _COMPARE[test[2]](n, threshold) else no
    elif function == "XLOOKUP":
        require(len(args) == 3, "XLOOKUP needs a key cell, key column and result column.")
        key, labels, results = read(0, True), read(1), read(2)
        require(len(shapes) == 1 and next(iter(shapes))[0] == 1, "Choose two matching columns.")
        if key:
            keys = [_typed(v) for v in labels]
            target = _typed(key[0])
            require(target in keys, "Lookup key not found.")
            computed = results[keys.index(target)]
            _typed(computed)
        function = "_xlfn.XLOOKUP"
    elif function in ("SUMIFS", "COUNTIFS"):
        start = int(function == "SUMIFS")
        require(len(args)-start in (2, 4, 6, 8), "Supply one to four column and criterion pairs.")
        totals = [_typed(v) for v in read(0)] if start else []
        require(all(isinstance(v, Decimal) for v in totals), "Sum numeric cells only.")
        matches = None
        for i in range(start, len(args), 2):
            inputs = [_typed(v) for v in read(i)]
            require(len(shapes) == 1, "Use ranges of identical shape.")
            sign, criterion = _criterion(args[i+1])
            require(all(type(v) is type(criterion) for v in inputs), "Use matching data types for criteria.")
            selected = {i for i, v in enumerate(inputs) if _COMPARE[sign](v, criterion)}
            matches = selected if matches is None else matches & selected
        if sheet is not None:
            computed = sum(totals[i] for i in matches) if start else len(matches)
    else:
        raise ValueError("Use SUM, AVERAGE, MIN, MAX, COUNT, IF, SUMIFS, COUNTIFS or XLOOKUP.")
    if isinstance(computed, Decimal):
        computed = float(computed)
        require(math.isfinite(computed), "The result is outside Excel's supported range.")
    if arithmetic and input_counts is not None:
        input_counts.append(total)
    expression = function.join(args) if binary else f"{function}({','.join(args)})"
    return "=" + expression, computed
