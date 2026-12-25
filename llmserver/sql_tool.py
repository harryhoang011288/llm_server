"""query_database, the tool for questions to the tables of a SQL Server, as the model is offered it.

It starts with the server, so it doesn't need the Office tools yet. sql_lookup.py answers the calls."""
from . import state as shared
from .sql_server import MOST, SHOWN, Source, short_names
from .tools import Tool

FUNCS = ("sum", "average", "count", "min", "max", "count_distinct")
PERIODS = ("day", "week", "month", "quarter", "year")
SCHEMA_TEXT = 3000        # characters about the tables in the tool's description


def run(args, ctx):
    from .sql_lookup import answer
    return answer(args, ctx)


def in_words(tables):
    """The tables for the tool's description, with their columns as long as that stays short."""
    names, lines = short_names(tables), []
    for t in tables:
        columns = [c.name + ("" if c.kind in ("text", "number") else f" ({c.kind})") for c in t.columns]
        more = f" and {len(columns) - 40} more, see describe" if len(columns) > 40 else ""
        links = Source(t, tables).linked
        lines.append(f"- {names[t.id]}: {', '.join(columns[:40])}{more}" + (f" > {', '.join(links)}" if links else ""))
    text = "\n".join(" ".join(line.split()) for line in lines)
    linked = any(" > " in line for line in lines)
    if len(text) > SCHEMA_TEXT:
        text = "\n".join(f"- {' '.join(names[t.id].split())}" for t in tables) + "\nCall describe first for a table's columns."
    return "Tables:\n" + text + ("\nColumns of the tables after > can be used too, written like Customers.City." if linked else "")


class QueryDatabase(Tool):
    """Its description names the tables that an admin picked, so it changes with them."""

    lane = "database"      # slow questions to the database don't keep the calculator waiting

    def offered(self):
        return bool(shared.DATABASE and shared.DATABASE.ready)

    def spec(self):
        spec = super().spec()
        tables = shared.DATABASE.known if self.offered() else []
        if tables:
            fn = spec["function"]
            names = list(short_names(tables).values())
            table = {**fn["parameters"]["properties"]["table"], "enum": names}
            fn["description"] += "\n" + in_words(tables)
            fn["parameters"] = {**fn["parameters"], "properties": {**fn["parameters"]["properties"], "table": table}}
        return spec


def tool():
    return QueryDatabase(
        "query_database",
        "Look up live figures and rows in the company's database (Microsoft SQL Server), read-only. Use it for every question about "
        "the tables below instead of guessing or adding up rows yourself. operation: total (one figure), group (a figure for each value "
        "of a column, or for each month), top (highest or lowest rows), rows (matching rows), describe (a table's columns with example "
        "values: use it when you are unsure how a value is written).",
        {"type": "object", "properties": {
            "operation": {"type": "string", "enum": ["total", "group", "top", "rows", "describe"]},
            "table": {"type": "string", "description": "The table that has one row for each thing to count or add up"},
            "column": {"type": "string", "description": "total, group: the column to calculate on. top, rows: the column to sort by"},
            "function": {"type": "string", "enum": list(FUNCS), "description": "Default sum, or count without a column"},
            "by": {"type": "string", "description": "group: the column to group by"},
            "period": {"type": "string", "enum": list(PERIODS), "description": "group: when 'by' is a date"},
            "across": {"type": "string", "description": "group: a second column, for a table with its values side by side"},
            "where": {"type": "string", "description": "Optional filter, e.g. Status = Paid and OrderDate >= 2026-01-01. A date can also be a "
                                                       "month (2026-03) or a year. Also contains, in (A, B), is empty"},
            "order": {"type": "string", "enum": ["desc", "asc"]},
            "limit": {"type": "integer", "description": f"Rows or groups to show, default {SHOWN}, at most {MOST}"},
            "columns": {"type": "array", "items": {"type": "string"}, "description": "top, rows: the columns to show"},
            "excel": {"type": "boolean", "description": "true only when the user asks for a file: saves all matching rows as an Excel file "
                                                        "to download. Then don't call make_file"}},
         "required": ["operation", "table"]},
        run, timeout=45, max_output=8000, requires="database")
