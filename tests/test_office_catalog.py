"""The tools that /mcp lists (llmserver/office_catalog.py): each one leads to the right operation, with today's permissions,
and the older names keep working."""
import asyncio
from types import SimpleNamespace

import pytest

import mcp_requests as cases
from llmserver import office_catalog as catalog, office_mcp as mcp
from llmserver.office_pool import AREAS, FAMILIES, PUBLIC
from llmserver.tool_files import FileStore
from office_tools._mcp_files import Store
from test_office_mcp import connect, sales, server, upload   # noqa: F401 (server is a fixture)

NOT_RUN = {op for op in PUBLIC if op.startswith("web_")} | {"pdf_ocr"}     # need the internet or Tesseract
ALL = frozenset(PUBLIC)


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    store = Store(FileStore(str(tmp_path_factory.mktemp("files"))), "u")
    for name, data in cases.build().items():
        store.files.save("u", name, data, kind="upload")
    return store


def with_ids(value, store):
    """The arguments with real file IDs in place of "@Sales.xlsx"."""
    if isinstance(value, dict):
        return {k: with_ids(v, store) for k, v in value.items()}
    if isinstance(value, list):
        return [with_ids(v, store) for v in value]
    if isinstance(value, str) and value.startswith("@"):
        return next(m["id"] for m in store.files.list("u") if m["name"] == value[1:])
    return value


@pytest.mark.parametrize("request_", cases.REQUESTS, ids=lambda r: r[1][:60])
def test_every_request_has_a_call_that_does_it(files, request_):
    *_, fits, check, (name, args) = request_
    op, params = catalog.resolve(name, with_ids(args, files), files, ALL)
    assert op in fits
    mcp.validate_operation(op, params)
    data = {} if op in NOT_RUN else mcp.operations()[op].func(dict(params), files)
    fields = mcp.operations()[op].parameters["properties"]
    defaults = {k: v["default"] for k, v in fields.items() if "default" in v}
    assert check(cases.Call(op, {**defaults, **params}, data, files)), (op, params, data)


def test_few_flat_explained_tools():
    tools = catalog.offered(ALL)
    fields = [(t.name, k, f) for t in tools for k, f in t.parameters["properties"].items()]
    assert len(tools) == len(catalog.TOOLS) <= 22 and len(fields) <= 125
    assert not [(name, key) for name, key, f in fields if key != "offset" and not f.get("description")]
    # Nothing in a field is left for the model to guess, except the names of a form's own fields.
    assert not [(name, key) for name, key, f in fields if f.get("type") == "object" and key != "values"]
    assert not {key for _, key, _ in fields} & {"mode", "kind", "analysis", "query_kind", "changes", "detail"}
    assert set().union(*(entry.ops for entry in catalog.TOOLS.values())) == ALL
    for name, entry in catalog.TOOLS.items():
        needs = {need for needs in entry.ops.values() for need in needs}
        known = {f"{k}={v}" for k, f in entry.fields.items() for v in f.get("enum", ())} | entry.fields.keys()
        assert needs <= known and set(entry.required) <= entry.fields.keys(), name


@pytest.mark.parametrize("op", sorted(PUBLIC))
def test_one_permission_is_enough_for_its_tool(op):
    """A member allowed one old operation still sees a tool for it, without the fields and choices of the others."""
    tools = catalog.offered({op})
    assert tools and all(t.ops == {op} for t in tools)
    assert all(t.writes == mcp.operations()[op].writes for t in tools)
    assert all((t.requires == "web") == op.startswith("web_") for t in tools)


@pytest.mark.parametrize("text, filters", [
    ("Units > 20", [("Units", "gt", 20)]),
    ("Units >= 2.5 and Status = Paid", [("Units", "gte", 2.5), ("Status", "eq", "Paid")]),
    ('"Status" == "Not paid"', [("Status", "eq", "Not paid")]),
    ("Mã = 0047", [("Mã", "eq", "0047")]),
    ("Email is blank", [("Email", "blank", None)]),
    ("Email is not empty", [("Email", "nonblank", None)]),
    ("City contains Ha", [("City", "contains", "Ha")]),
    ("Date >= 2026-03-01", [("Date", "gte", "2026-03-01")]),
    ("City = Huế và Units ≤ 5", [("City", "eq", "Huế"), ("Units", "lte", 5)]),
    ("Price > 25.000", [("Price", "gt", "25.000")]),       # read like the column: 25 thousand or 25
    ("Team = Research and Development and Units > 5", [("Team", "eq", "Research and Development"), ("Units", "gt", 5)]),
    ('Name = "Salt and Pepper = Spice"', [("Name", "eq", "Salt and Pepper = Spice")]),
])
def test_conditions(text, filters):
    found = catalog.conditions(text)["filters"]
    assert [(f["column"], f["operator"], f.get("value")) for f in found] == filters
    assert [f.get("type") for f in found] == ["date" if "Date" in f[0] else None for f in filters]


def test_conditions_with_or_and_errors():
    assert catalog.conditions("City = Hue or City = Hanoi")["match"] == "any"
    for text in ("Units", "> 20", "Units >", "A = 1 and B = 2 or C = 3", "City = Hue or Hanoi"):
        with pytest.raises(mcp.OfficeError):
            catalog.conditions(text)


STORE = SimpleNamespace(user="u", get=lambda fid: {"name": fid},
                        files=SimpleNamespace(get=lambda user, fid: {"id": fid}))     # every name is an ID


@pytest.mark.parametrize("name, args, op, params", [
    ("query_table", dict(file_id="A.xlsx", calculate="Average", column="Cost"), "data_analyze",
     dict(file_id="A.xlsx", analysis=dict(kind="mean", column="Cost"))),
    ("query_table", dict(file_id="A.xlsx", sort_by="Cost", descending="true", limit="3", sheet=""), "data_filter",
     dict(file_id="A.xlsx", query=dict(kind="filter", sort_by="Cost", sort="desc", limit=3))),
    ("query_table", dict(file_id="A.xlsx", column="Cost", descending=True, limit=3), "data_filter",
     dict(file_id="A.xlsx", query=dict(kind="filter", sort_by="Cost", sort="desc", limit=3))),
    ("query_table", dict(file_id="A.xlsx", calculate="min", column="Cost", limit=3, where="true"), "data_filter",
     dict(file_id="A.xlsx", query=dict(kind="filter", sort_by="Cost", sort="asc", limit=3))),
    ("query_table", dict(file_id="A.xlsx", calculate="missing", column="Email"), "data_filter",
     dict(file_id="A.xlsx", query=dict(kind="filter", filters=[dict(column="Email", operator="blank")]))),
    ("query_table", dict(file_id="A.xlsx", calculate="count", where="City = Hue"), "data_analyze",
     dict(file_id="A.xlsx", analysis=dict(kind="count", column="City", filters=[dict(column="City", operator="eq", value="Hue")]))),
    ("query_table", dict(file_id="A.xlsx", calculate="count", group_by="City"), "data_analyze",
     dict(file_id="A.xlsx", analysis=dict(kind="count", column="City", group_by=["City"]))),
    ("create_file", dict(type="DOCX", title="T", content="Text"), "word_create", dict(title="T", content="Text", filename="T")),
    ("combine_files", dict(file_ids=["A.pdf", "B.pdf"], into="PDF"), "pdf_merge", dict(file_ids=["A.pdf", "B.pdf"])),
    ("edit_pdf", dict(file_id="A.pdf", black_out="secret"), "pdf_redact", dict(file_id="A.pdf", terms=["secret"])),
    ("edit_pdf", dict(file_id="A.pdf", keep_pages=[-3]), "pdf_split", dict(file_id="A.pdf", pages=[3], single_pdf=True, save="others")),
    ("edit_slides", dict(file_id="A.pptx", slide=4, move_to=0), "ppt_edit_slide", dict(file_id="A.pptx", slide=4, delete=[4])),
    ("edit_word", dict(file_id="A.docx", text="Thank you.", target="end"), "word_edit", dict(file_id="A.docx", text="Thank you.", target="end")),
    ("edit_sheet", dict(file_id="A.xlsx", action="add_column", name="VAT", calculation="Amount * 10%"), "excel_batch",
     dict(file_id="A.xlsx", changes=[dict(kind="add_column", name="VAT", left="Amount", operator="*", right=.1)])),
    ("edit_sheet", dict(file_id="A.xlsx", action="add_column", name="Net", calculation="Gross-pay - Tax"), "excel_batch",
     dict(file_id="A.xlsx", changes=[dict(kind="add_column", name="Net", left="Gross-pay", operator="-", right="Tax")])),
    ("edit_sheet", dict(file_id="A.xlsx", action="format", column="Cost", where="Cost > 10", color="red"), "excel_batch",
     dict(file_id="A.xlsx", changes=[dict(kind="mark_cells", column="Cost", operator="gt", value=10, color="red")])),
    ("read_file", dict(file_id="A.csv", page=None), "file_read_text", dict(file_id="A.csv")),
])
def test_near_misses_are_read_as_meant(name, args, op, params):
    assert catalog.resolve(name, args, STORE, ALL) == (op, params)


@pytest.mark.parametrize("name, args, says", [
    ("edit_word", dict(file_id="A.docx", replace="x"), "edit_word has no field replace. Its fields: file_id, find"),
    ("convert_file", dict(file_id="A.docx"), "convert_file.to is required"),
    ("query_table", dict(file_id="A.xlsx", calculate="mode", column="B"), "'sum', 'mean'"),
    ("query_table", dict(file_id="A.xlsx", calculate="sum"), "Name the column"),
    ("query_table", dict(file_id="A.xlsx", where="big ones"), "Units > 20"),
    ("write_cells", dict(file_id="A.xlsx", value=3), "Name the cell"),
    ("edit_sheet", dict(file_id="A.xlsx", action="sort"), "sort needs column"),
    # Without these, the call would do more than what was asked and look right.
    ("edit_sheet", dict(file_id="A.xlsx", action="remove_empty_rows", where="City = Hue"), "works on every row"),
    ("edit_sheet", dict(file_id="A.xlsx", action="highlight", where="City = Hue and Cost > 5"), "one condition"),
    ("query_table", dict(file_id="A.xlsx", calculate="mean", column="B", sort_by="B", descending=True, limit=5), "limit needs group_by"),
])
def test_errors_say_what_to_change(name, args, says):
    with pytest.raises(mcp.OfficeError) as exc:
        catalog.resolve(name, args, STORE, ALL)
    assert exc.value.code == "INVALID_ARGUMENT" and says in str(exc.value)


@pytest.mark.parametrize("where, rows", [("", 4), ("Status = Unpaid", 2), ("Status = Unpaid or City = Hanoi", 4), ("Status is blank", 0),
                                         ("Revenue > 1000 and City = Hue", 1)])
def test_counting_rows_needs_no_column(files, where, rows):
    op, params = catalog.resolve("query_table", with_ids(dict(file_id="@Sales.xlsx", sheet="Sales", calculate="count", where=where), files), files, ALL)
    mcp.validate_operation(op, params)
    found = mcp.operations()[op].func(params, files)
    assert found["matched_rows"] == rows and found.get("value", rows) == rows


def test_a_slip_in_a_file_id_or_a_file_name_still_finds_the_file(tmp_path):
    store = Store(FileStore(str(tmp_path)), "u")
    sales, plan = (store.files.save("u", n, b"a,b", kind="upload")["id"] for n in ("Sales.csv", "Plan.csv"))
    other = FileStore(str(tmp_path)).save("someone", "Secret.csv", b"a,b")["id"]

    def read(fid):
        return catalog.resolve("read_file", dict(file_id=fid), store, ALL)[1]["file_id"]
    assert read(sales) == read("sales.CSV") == read(sales[:9] + "~" + sales[10:]) == read(sales[:-1]) == sales
    assert catalog.resolve("combine_files", dict(file_ids=["Plan.csv", sales], into="zip"), store, ALL)[1]["file_ids"] == [plan, sales]
    store.files.save("u", "Sales.csv", b"a,b")      # now the name could mean two files
    for unclear in ("Sales.csv", "Secret.csv", other, "/etc/passwd", "x" * 22):
        with pytest.raises(mcp.OfficeError) as exc:
            read(unclear)
        assert exc.value.code == "FILE_NOT_FOUND"


def test_older_calls_to_a_shared_name_keep_their_meaning():
    shared = catalog.TOOLS.keys() & FAMILIES.keys()
    assert shared >= {"find_files", "read_file", "convert_file", "edit_word", "web_research"}
    for name, args in [("find_files", {"mode": "list"}), ("read_file", {"file_id": "a", "cell_range": "A1"}),
                       ("convert_file", {"file_id": "a"}), ("convert_file", {"file_id": "a", "target": "txt"}),
                       ("edit_word", {"file_id": "a", "mode": "replace", "find": "x", "replacement": "y"}),
                       ("web_research", {"query": "x", "mode": "news", "days": 3}), ("write_excel", {"rows": [["A"]]})]:
        assert not catalog.takes(name, args), name
    # A wrong call gets the errors of the listed tool, not of the older one.
    assert catalog.takes("edit_word", {"file_id": "a", "swap": "x"})


def test_what_an_app_can_ask_for():
    names = lambda *asked: [t.name for t in catalog.offered(ALL, catalog.selected(asked))]
    assert names() == list(catalog.TOOLS)
    assert names("pdf") == ["fill_template", "edit_pdf", "convert_file", "combine_files"]
    assert names("query_table,read_file") == ["read_file", "query_table"]
    assert names("create_report") == ["create_file", "summarize_files"]     # an older name: the tools that do it now
    assert all(names(area) for area in AREAS)
    assert catalog.selected(["classic"]).classic
    with pytest.raises(ValueError, match="pdfs"):
        catalog.selected(["pdfs"])


def test_over_the_wire(server):      # noqa: F811
    fid = upload(server, "sales.xlsx", sales())

    async def workflow():
        async with connect(server) as s:
            tools = {t.name: t for t in (await s.list_tools()).tools}
            assert list(tools) == list(catalog.TOOLS)
            assert tools["read_file"].annotations.read_only_hint and not tools["edit_sheet"].annotations.read_only_hint
            assert not [n for n, t in tools.items() if {"allOf", "anyOf", "oneOf", "if"} & t.input_schema.keys()]
            total = (await s.call_tool("query_table", dict(file_id=fid, calculate="sum", column="revenue"))).structured_content
            assert total["data"]["value"] == 7220
            top = dict(file_id=fid, calculate="sum", column="Revenue", group_by="Department", sort_by="Revenue", descending=True, limit=2)
            ranked = (await s.call_tool("query_table", top)).structured_content["data"]
            assert ranked["rows"] == [["Design", 1900], ["Sales", 1700]] and ranked["file_id"]
            wrong = await s.call_tool("edit_word", dict(file_id=fid, replace="x"))
            assert wrong.is_error and "Its fields" in wrong.structured_content["error"]["message"]
            assert not (await s.call_tool("query_data", dict(file_id=fid, group_by="Department", metric="Revenue"))).is_error
        async with connect(server, query="?tools=pdf") as s:
            for name, args in (("query_table", dict(file_id=fid, calculate="sum", column="Revenue")), ("find_files", {}), ("file_list", {})):
                assert (await s.call_tool(name, args)).structured_content["error"]["code"] == "PERMISSION_DENIED"
        async with connect(server, query="?tools=classic") as s:
            assert {t.name for t in (await s.list_tools()).tools} == FAMILIES.keys()
    asyncio.run(workflow())
