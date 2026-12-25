"""What the server knows about each of its chat tools, one row a tool. Plans, checks, retries, saved plans and the tool
registry read it here. How the model sees a tool and what runs it is in lookups.py for the tools that find sources, and in
builtin_tools.py and office_tools/ for the others. CLAUDE.md has a how-to."""
from math import inf
from typing import NamedTuple

LOOK, COMPUTE, ACT = 1, 2, 3    # a step of a plan waits for all steps of a lower stage


class About(NamedTuple):
    stage: int = ACT
    goal: str = "Return a usable result without an execution error."    # what a plan expects of a step with it
    kind: str = "tool"         # "web" and "docs" find sources that the answer cites: see lookups.py
    parallel: bool = False     # calls of one round may run side by side
    summary: bool = False      # the plan shows its result
    reuse: float = inf         # seconds for which a paused plan may use a result again
    saves: bool = False        # it saves a file: only offered when somebody asks for one
    export: bool = False       # a call that brings no file has failed, and it doesn't run a second time


OTHER = About()                # plugins from the tools folder, and the tools of an app
TOOLS = {
    "web_search": About(LOOK, "Return at least one usable source with a link.", "web", parallel=True, reuse=300),
    "search_documents": About(LOOK, "Find a relevant passage in an accessible document.", "docs", parallel=True, reuse=300),
    "read_document": About(LOOK, "Read the document to its end.", "docs", parallel=True, reuse=300),
    "read_url": About(LOOK, reuse=300),
    "get_datetime": About(LOOK, parallel=True, reuse=0),
    "calculator": About(COMPUTE, "Produce a numeric result for the requested expression.", parallel=True, summary=True),
    "convert_units": About(COMPUTE, "Match the requested quantity and target unit.", parallel=True, summary=True),
    "convert_currency": About(COMPUTE, reuse=300),
    "make_file": About(goal="Verify a downloadable file in the requested format.", saves=True, export=True),
    # attached spreadsheets
    "analyze_table": About(LOOK, summary=True),
    "audit_formulas": About(LOOK),
    "inspect_workbook": About(LOOK),
    "table_insights": About(LOOK),
    "compare_tables": About(saves=True),
    "merge_tables": About(saves=True),
    "pivot_table": About(saves=True),
    "transform_table": About(saves=True),
    "validate_table": About(saves=True),
    "edit_workbook": About(saves=True, export=True),
    "excel_dashboard": About(saves=True, export=True),
    "excel_template": About(saves=True, export=True),
    "preserve_workbook": About(saves=True, export=True),
    "workbook_charts": About(saves=True, export=True),
}
LOOKUPS = frozenset(name for name, row in TOOLS.items() if row.kind != "tool")


def about(name) -> About:
    return TOOLS.get(name, OTHER)


def reads(name):
    """Whether a call changes nothing, so that it may run again."""
    return about(name).stage < ACT


def exact(name):
    """Whether the same call always gives the same result, so that the result may be kept."""
    return about(name).stage == COMPUTE and about(name).reuse == inf


def lookup_name(event):
    """The lookup that a search event is about, or None for another tool. The two searches don't give their name."""
    if event["kind"] == "tool":
        return None
    return event.get("tool") or {"web": "web_search", "docs": "search_documents"}.get(event["kind"])
