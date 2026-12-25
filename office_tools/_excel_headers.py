"""Conservative bilingual header fallback for read-only table answers."""

import unicodedata

from llmserver.office_base import require
from ._tables import index


def _fold(text):
    text = unicodedata.normalize("NFD", text.strip().casefold().replace("đ", "d"))
    return "".join(c for c in text if not unicodedata.combining(c))


# Only direct translations. Never strip units, use substring matches or guess between related metrics.
_PAIRS = (
    ("Revenue", "Doanh thu"), ("Cost", "Chi phí"), ("Quantity", "Số lượng"),
    ("Profit", "Lợi nhuận"), ("Unit price", "Đơn giá"), ("Amount", "Số tiền"),
    ("Customer", "Khách hàng"), ("Product", "Sản phẩm"), ("Region", "Khu vực"),
    ("Date", "Ngày"), ("Status", "Trạng thái"), ("Department", "Phòng ban"),
)
_ALIAS = {_fold(a): _fold(b) for pair in _PAIRS for a, b in (pair, pair[::-1])}


def resolve(headers, query, notes):
    """Return a new query. Never rewrite the original used for replay or a subsequent export."""
    def column(name):
        if name in headers:
            return name
        # Preserve existing case-insensitive matching and its ambiguity check.
        if len(name) > 200 or any(h.casefold() == name.strip().casefold() for h in headers):
            return headers[index(headers, name)]
        key = _fold(name)
        matches = [h for h in headers if len(h) <= 200 and _fold(h) in (key, _ALIAS.get(key))]
        if not key or len(matches) != 1:
            return headers[index(headers, name)]  # Standard COLUMN_NOT_FOUND, with exact header choices.
        notes.append(f"Matched {name!r} to column {matches[0]!r}")
        return matches[0]

    q = dict(query)
    for field in ("column", "total_column", "cost_column", "sort_by"):
        if field in q:
            q[field] = column(q[field])
    if "filters" in q:
        q["filters"] = [dict(rule, column=column(rule["column"])) for rule in q["filters"]]
    if "group_by" in q:
        groups = q["group_by"] = [column(name) for name in q["group_by"]]
        require(len(groups) == len(set(groups)), "Choose distinct grouping columns.")
    if "cost_column" in q:
        require(q["cost_column"] != q["column"], "Choose a separate column for fixed costs.")
    return q
