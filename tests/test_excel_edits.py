"""Reopen private Excel exports. A preview or a failed verification cannot publish a file."""
from io import BytesIO

import openpyxl
import pytest

from llmserver.office_mcp import execute, operations
from office_tools import _excel_edits as edits
from office_tools import _mcp_tables as tables


def serialize(book):
    out = BytesIO()
    book.save(out)
    return out.getvalue()


class Store:
    def __init__(self, book):
        self.raw = serialize(book)
        self.outputs = []

    def read(self, file_id, extensions):
        assert file_id == "uploaded" and extensions == {"xlsx"}
        return self.raw

    def save(self, name, ext, raw):
        assert ext == "xlsx"
        self.outputs.append(raw)
        return {"file_id": "edited01", "name": name}

    def run(self, changes, preview=False):
        args = {"file_id": "uploaded", "sheet": "Sales"}
        if preview:
            return execute(operations()["data_analyze"],
                           dict(args, analysis={"kind": "preview", "changes": changes}), self)
        return execute(operations()["excel_batch"], dict(args, changes=changes), self)


@pytest.fixture
def book():
    data = openpyxl.Workbook()
    ws = data.active
    ws.title = "Sales"
    ws.append(["Region", "Sales", "Code"])
    ws.append(["East", 8, "E1"])
    ws.append(["West", 12, "W2"])
    ws.append(["East", 20, "E3"])
    other = data.create_sheet("Summary")
    other["A1"] = "=SUM(Sales!B2:B4)"
    other["B2"] = "unchanged"
    return data


def test_private_copy_updates_by_key_appends_and_preserves_literals(book):
    store = Store(book)
    changes = [
        {"kind": "update_by_key", "key": "Code", "value": "W2", "values": {"Sales": 27}},
        {"kind": "append", "rows": [["East", 30, "0047"]]},
        {"kind": "replace", "range": "A2:A4", "old": "East", "new": "Đông"},
        {"kind": "set", "cell": "D1", "rows": [["Labels"], ["=2+2"], ["0003"]]},
        {"kind": "set", "cell": "F6", "value": True},
    ]
    preview = store.run(changes, preview=True)
    assert preview["success"], preview
    assert preview["data"]["changed_cells"] == 10
    assert preview["data"]["preview"][0] == {"before": 12, "after": 27, "cell": "B3"}
    assert not store.outputs
    reply = store.run(changes)
    assert reply["success"] and reply["verification"], reply
    assert "_expected" not in reply["data"]
    source = openpyxl.load_workbook(BytesIO(store.raw))
    assert source.active["B3"].value == 12 and source.active.max_row == 4
    saved = openpyxl.load_workbook(BytesIO(store.outputs[0]))
    assert saved["Summary"]["A1"].value == "=SUM(Sales!B2:B4)"
    assert saved["Summary"]["B2"].value == "unchanged"
    assert saved.active["A2"].value == saved.active["A4"].value == "Đông"
    assert saved.active["A5"].value == "East" and saved.active["C5"].value == "0047"
    assert saved.active["B3"].value == 27
    assert saved.active["D2"].data_type == "s" and saved.active["D2"].value == "=2+2"
    assert saved.active["F6"].value is True


def test_safe_formulas_check_against_final_values(book):
    store = Store(book)
    inputs = ['=SUM(B2:B4)', '=AVERAGE(B2:B4)', '=COUNTIFS(A2:A4,"East")',
              '=IF(B2>=15,"Đạt","Chưa đạt")', '=XLOOKUP(C3,C2:C4,B2:B4)',
              '=SUMIFS(B2:B4,A2:A4,"East",B2:B4,">=16")', '=MIN(B2:B4)', '=MAX(B2:B4)', '=COUNT(B2:B4)']
    changes = [{"kind": "formula", "cell": f"D{i}", "formula": item} for i, item in enumerate(inputs, 1)]
    changes.append({"kind": "set", "cell": "B2", "value": 16})
    preview = store.run(changes, preview=True)
    assert preview["success"], preview
    assert list(preview["data"]["calculated"].values()) == [48, 16, 2, "Đạt", 12, 36, 12, 20, 3]
    reply = store.run(changes)
    assert reply["success"], reply
    saved = openpyxl.load_workbook(BytesIO(store.outputs[0]))
    assert saved.calculation.fullCalcOnLoad
    assert [c.value for c in saved.active["D"]] == [
        src.replace("=XLOOKUP", "=_xlfn.XLOOKUP") for src in inputs]


@pytest.mark.parametrize("formula", [
    "=SUM(D1:D2)", "=SUM(Other!A1:A2)", "=SUM(A1)+1", "=SUM(B2:B4)+WEBSERVICE(\"x\")",
    "=DDE(A1)", "=SUMIFS(B2:B4,A2:A3,\"West\")", "=COUNTIFS(A2:A4,\"Ea*\")",
    "=IF(B3>0,HYPERLINK(\"x\"),\"ok\")", "=SUM(AA1:BB50000)", "=XLOOKUP(B1,A2:A4,B2:B4)",
    '=IF(B3>0,"yes","no")&"extra"', '=SUM(1:3)', '=COUNTIFS(A2:A4,"=E")&"x"',
])
def test_invalid_unsupported_or_unsafe_formulas_never_saved(book, formula):
    store = Store(book)
    result = store.run([{"kind": "formula", "cell": "D1", "formula": formula}])
    assert not result["success"] and result["error"]["code"] == "INVALID_ARGUMENT", result
    assert not store.outputs


def test_formula_analysis_does_not_execute_formulas(book):
    ws = book.active
    ws["D1"] = "=SUM(B2:B4)"
    ws["D2"] = "=#REF!"
    ws["D3"] = "=D3"
    ws["E2"] = "=B2"
    ws["E3"] = "=C3"
    ws["E4"] = "=B4"
    store = Store(book)
    data = edits.audit(store, "uploaded", "Sales")
    findings = {i[1] for i in data["findings"]}
    assert {"formula error literal", "circular reference", "inconsistent formula"} <= findings
    formula, = edits.audit(store, "uploaded", "Sales", "D1")["details"]
    assert formula["steps"] == ["add numeric inputs"] and formula["decimal_check"] == "40"
    assert formula["formula_as_data"] == "=SUM(B2:B4)"
    assert not store.outputs


@pytest.mark.parametrize("kind", ["bar", "line", "pie"])
def test_dashboard_formats_and_chart_references(book, kind):
    store = Store(book)
    changes = [
        {"kind": "style", "range": "A1:C4", "header": True, "borders": True, "autofit": True,
         "freeze": True, "filter": True, "bands": True},
        {"kind": "style", "range": "B2:B4", "format": "vnd", "conditional": True},
        {"kind": "chart", "range": "A1:B4", "anchor": "G2", "type": kind},
        {"kind": "dashboard", "range": "A1:B4", "title": "Sales review", "type": kind},
    ]
    reply = store.run(changes)
    assert reply["success"], reply
    saved = openpyxl.load_workbook(BytesIO(store.outputs[0]))
    ws = saved["Sales"]
    assert ws["A1"].font.bold and ws["B2"].border.bottom.style == "thin"
    assert "₫" in ws["B3"].number_format and len(ws.conditional_formatting) == 1
    assert ws.freeze_panes == "A2" and ws.auto_filter.ref == "A1:C4"
    assert saved["Dashboard"]["A5"].value == 40
    for tab in (ws, saved["Dashboard"]):
        chart, = tab._charts
        assert type(chart).__name__.lower() == kind+"chart"
        if kind == "bar":
            assert chart.type == "bar"
        assert chart.series[0].val.numRef.f == "'Sales'!$B$2:$B$4"


@pytest.mark.parametrize("extra", [
    {"kind": "set", "cell": "A1", "value": 5},
    {"kind": "set", "cell": "B3", "value": float("inf")},
    {"kind": "set", "cell": "Z1", "rows": [["x"], ["x", "y"]]},
    {"kind": "append", "rows": [[1, 2]]},
    {"kind": "replace", "range": "B2:B3", "old": "missing", "new": "rewritten"},
    {"kind": "update_by_key", "key": "Region", "value": "East", "values": {"Code": "Test"}},
    {"kind": "update_by_key", "key": "Code", "value": "W2", "values": {"Code": "Test"}},
    {"kind": "style", "range": "A1:B2", "header": "false"},
    {"kind": "style", "range": "A1:B2", "url": "external"},
    {"kind": "chart", "range": "A1:C4"},
    {"kind": "formula", "cell": "D2", "formula": "=SUM(D1:D3)"},
])
def test_bad_last_change_aborts_whole_batch(book, extra):
    store = Store(book)
    result = store.run([{"kind": "set", "cell": "A1", "value": "Department"}, extra])
    assert not result["success"], result
    assert not store.outputs


def test_verifier_blocks_corruption_before_publication(book, monkeypatch):
    store = Store(book)
    save = tables.save_book

    def corrupt(pending, output, filename):
        output["Summary"]["B2"] = "unrequested"
        return save(pending, output, filename)
    monkeypatch.setattr(edits, "save_book", corrupt)
    result = store.run([{"kind": "set", "cell": "A2", "value": "Requested"}])
    assert result["error"]["code"] == "VERIFICATION_FAILED"
    assert not store.outputs


@pytest.mark.parametrize("feature", ["protected", "hidden", "external", "merged", "formula"])
def test_refuse_unsafe_or_unpreservable_targets(book, feature):
    sheet = book["Sales"]
    if feature == "protected":
        sheet.protection.sheet = True
    if feature == "hidden":
        sheet.sheet_state = "hidden"
    if feature == "external":
        sheet["A4"].hyperlink = "https://example.org"
    if feature == "merged":
        sheet.merge_cells("A2:A3")
    if feature == "formula":
        sheet["A2"] = "=SUM(B2:B4)"
    store = Store(book)
    for preview in (False, True):
        reply = store.run([{"kind": "set", "cell": "A2", "value": "New"}], preview=preview)
        assert reply["error"]["code"] == "INVALID_ARGUMENT", reply
    assert not store.outputs


def test_numeric_styles_survive_reopen(book):
    store = Store(book)
    result = store.run([{"kind": "style", "range": col, "format": name} for col, name in (
        ("B2", "currency"), ("B3", "percent"), ("B4", "date"))])
    assert result["success"], result
    saved = openpyxl.load_workbook(BytesIO(store.outputs[0]))
    assert "$" in saved.active["B2"].number_format
    assert "%" in saved.active["B3"].number_format
    assert saved.active["B4"].is_date


def test_indirect_cycle_rejected_before_save(book):
    store = Store(book)
    reply = store.run([{"kind": "formula", "cell": "D2", "formula": "=SUM(D3:D4)"},
                       {"kind": "formula", "cell": "D3", "formula": "=COUNT(D1:D2)"}])
    assert reply["error"]["code"] == "INVALID_ARGUMENT", reply
    assert not store.outputs


@pytest.mark.parametrize("changes", [
    [{"kind": "set", "cell": "AAA3", "value": 1}],
    [{"kind": "set", "cell": "A1", "value": 1, "rows": [[1]]}],
    [{"kind": "set", "cell": "A1", "rows": [[1]*100]*21}],
    [{"kind": "style", "range": "A1:Z5000", "bands": True}],
    [{"kind": "set", "cell": "A1", "value": "test"}]*51,
    [{"kind": "formula", "cell": "A1", "formula": "=IF(X2>0,-20,SUM(Y2:Y3))"}],
])
def test_size_and_shape_checks_precede_workspace_access(changes):
    from llmserver.office_mcp import OfficeError, validate_operation
    with pytest.raises(OfficeError, match="."):
        validate_operation("excel_batch", {"file_id": "uploaded", "changes": changes})


def test_public_preview_then_save(book):
    from llmserver.office_mcp import catalog, validate_call
    tools = {tool.name: tool for tool in catalog()}
    store = Store(book)
    changes = [{"kind": "set", "cell": "B3", "value": 48.0},
               {"kind": "formula", "cell": "F1", "formula": "=XLOOKUP(C3,C2:C4,B2:B4)"}]
    for family, variant in (
        ("profile_data", dict(mode="analyze", analysis={"kind": "preview", "changes": changes})),
        ("write_excel", dict(mode="batch", changes=changes)),
    ):
        args = dict(file_id="uploaded", sheet="Sales", **variant)
        validate_call(family, args, tools[family].parameters)
        result = execute(tools[family], args, store)
        assert result["success"], result
        if family == "profile_data":
            assert result["data"]["calculated"] == {"F1": 48} and not store.outputs
    assert len(store.outputs) == 1


def test_replace_does_not_move_append_or_expand_filter_over_blank_rows(book):
    sheet = book.active
    sheet.delete_rows(4)
    sheet.delete_cols(3)
    sheet.auto_filter.ref = "A1:B3"
    store = Store(book)
    changes = [{"kind": "replace", "range": "A2:F100", "old": "East", "new": "Đông"},
               {"kind": "append", "rows": [["0047", 10], ["0058", 11]]}]
    preview = store.run(changes, preview=True)
    assert preview["success"], preview
    assert [c["cell"] for c in preview["data"]["preview"]] == ["A2", "A4", "B4", "A5", "B5"]
    reply = store.run(changes)
    assert reply["success"], reply
    saved = openpyxl.load_workbook(BytesIO(store.outputs[0])).active
    assert saved.max_row == 5 and saved.max_column == 2 and saved.auto_filter.ref == "A1:B5"
    assert saved["A2"].value == "Đông"
    assert saved["A4"].value == "0047" and saved["A4"].data_type == "s"
    assert openpyxl.load_workbook(BytesIO(store.raw)).active.auto_filter.ref == "A1:B3"


@pytest.mark.parametrize("start, end", [("A1:C4", "A1:C5"), ("A1:C2", "A1:C2")])
def test_append_extends_only_adjacent_filter(book, start, end):
    book.active.auto_filter.ref = start
    store = Store(book)
    reply = store.run([{"kind": "append", "rows": [["West", 30, "W4"]]}])
    assert reply["success"], reply
    saved = openpyxl.load_workbook(BytesIO(store.outputs[0])).active
    assert saved.auto_filter.ref == end and saved["C5"].value == "W4"


@pytest.mark.parametrize("headers", [["Sales", "Region"], ["Area", "Sales"], ["Region", "Sales", "Code"],
                                     ["Region"], "Region Sales", ["Region", 1], ["Sales", "Sales"]])
def test_chart_declines_mismatched_headers(book, headers):
    store = Store(book)
    for preview in (True, False):
        reply = store.run([{"kind": "chart", "range": "A1:B4", "headers": headers}], preview=preview)
        assert reply["error"]["code"] == "INVALID_ARGUMENT", reply
    assert not store.outputs


@pytest.mark.parametrize("labels", [["001", "002", "003"], [1, 2, 3]])
def test_chart_headers_and_numeric_string_categories(book, labels):
    for i, label in enumerate(labels, 2):
        book.active.cell(i, 1).value = label
    store = Store(book)
    chart = {"kind": "chart", "range": "A1:B4", "headers": ["Region", "Sales"]}
    reply = store.run([chart])
    assert reply["success"], reply
    saved = openpyxl.load_workbook(BytesIO(store.outputs[0])).active
    cat = saved._charts[0].series[0].cat
    assert (cat.strRef if isinstance(labels[0], str) else cat.numRef).f == "'Sales'!$A$2:$A$4"
    assert [saved.cell(i, 1).value for i in range(2, 5)] == labels
    book.active["B2"] = "001"
    text = Store(book)
    assert text.run([chart])["error"]["code"] == "INVALID_ARGUMENT"
    assert not text.outputs


@pytest.mark.parametrize(("operator", "expected"), [("+", 20), ("-", -4), ("*", 96), ("/", 2/3)])
def test_two_cell_formula_checked_before_and_after_save(book, operator, expected):
    store = Store(book)
    changes = [dict(kind="formula", cell="D2", formula=f"=b2 {operator} B3")]
    preview = store.run(changes, preview=True)
    assert preview["data"]["calculated"]["D2"] == pytest.approx(expected)
    result = store.run(changes)
    assert result["success"] and result["verification"], result
    sheet = openpyxl.load_workbook(BytesIO(store.outputs[0])).active
    assert sheet["D2"].value == f"=B2{operator}B3"


@pytest.mark.parametrize("code", ["=D2+B3", "=B2/C2", "=B2/B5", "=B2+C6", "=B2+B3*C2", "=B2+2",
                                  "=B2/Other!C2", "=B2+SUM(B2:B3)", "=B2**B3", "=2+2"])
def test_arithmetic_refuses_non_literals_zero_and_composite_expressions(book, code):
    book.active["C2"] = "01"
    book.active["B5"] = 0
    store = Store(book)
    changes = [dict(kind="formula", cell="D2", formula=code)]
    for preview in (True, False):
        assert store.run(changes, preview=preview)["error"]["code"] == "INVALID_ARGUMENT"
    assert not store.outputs


def test_arithmetic_cycle_fails_before_save(book):
    store = Store(book)
    result = store.run([dict(kind="formula", cell="D2", formula="=B2+D3"),
                        dict(kind="formula", cell="D3", formula="=D2-B3")])
    assert result["error"]["code"] == "INVALID_ARGUMENT"
    assert not store.outputs


def test_light_blue_header_changes_only_requested_cells(book):
    store = Store(book)
    result = store.run([dict(kind="style", range="B1:C1", light_blue_header=True)])
    assert result["success"], result
    sheet = openpyxl.load_workbook(BytesIO(store.outputs[0])).active
    for cell in (sheet["B1"], sheet["C1"]):
        assert cell.font.bold and cell.fill.patternType == "solid" and cell.fill.fgColor.rgb == "FFADD8E6"
    assert not sheet["A1"].font.bold and not sheet["B2"].font.bold
    assert sheet["B1"].value == "Sales" and sheet["C1"].value == "Code"


def test_range_audit_handles_late_matches_and_absent_cells_with_one_review(book, monkeypatch):
    from office_tools import _excel_audit as audit

    for i in range(1, 41):
        book.active[f"D{i}"] = "=B2-B3"
    store = Store(book)
    review = audit.review
    calls = []

    def record(*args, **kwargs):
        calls.append(kwargs["cell_range"])
        return review(*args, **kwargs)

    monkeypatch.setattr(audit, "review", record)
    result = edits.audit(store, "uploaded", "Sales", "D21:D40")
    assert calls == ["D21:D40"] and result["checked"] == len(result["details"]) == 20
    assert [r["cell"] for r in result["details"]] == [f"D{i}" for i in range(21, 41)]
    assert result["no_formula"] == [] and not result["truncated"]
    answer = edits.audit(store, "uploaded", "Sales", "C2:E2")
    assert answer["no_formula"] == ["C2", "E2"] and answer["checked"] == 1
    detail, = answer["details"]
    assert detail["formula_as_data"] == "=B2-B3" and detail["decimal_check"] == "-4"
    assert "subtract" in detail["steps"][0]
    assert all(f[0] == "D2" for f in answer["findings"])
    with pytest.raises(ValueError, match="200"):
        edits.audit(store, "uploaded", "Sales", "D1:D201")
    assert len(calls) == 2
    legacy = review(store.raw, "Sales")
    assert legacy["checked"] == 40 and len(legacy["details"]) == 12
    assert legacy["truncated"] and "no_formula" not in legacy and not store.outputs


def test_opt_in_uses_local_arithmetic_for_new_formulas_and_reopens(book):
    ws = book.active
    for i in (2, 3, 4):
        ws[f"D{i}"] = f"=B{i}*B{i}"
        ws[f"E{i}"] = f"=D{i}-B{i}"
    store = Store(book)
    expressions = ["=SUM(E2:E4)", "=D2+E3", "=MIN(D2:D4)", "=AVERAGE(D2:D4)", "=COUNT(E2:E4)", "=MAX(E2:E4)"]
    changes = [dict(kind="formula", cell=f"F{i}", formula=expr, arithmetic=True)
               for i, expr in enumerate(expressions, 5)]
    assert not store.run([dict(changes[0], arithmetic=False)])["success"]
    preview = store.run(changes, preview=True)
    assert preview["success"], preview
    assert preview["data"]["calculated"] == {
        "F5": 568, "F6": 196, "F7": 64, "F8": pytest.approx(608 / 3), "F9": 3, "F10": 380}
    assert not store.outputs
    reply = store.run(changes)
    assert reply["success"] and reply["verification"], reply
    saved = openpyxl.load_workbook(BytesIO(store.outputs[0]))
    assert saved.active["F5"].value == "=SUM(E2:E4)"
    assert saved.active["E3"].value == "=D3-B3"


@pytest.mark.parametrize("existing", [
    "=A2+B2", "=B3+B2", "=SUM(B2:B4)", "=B2+1", "=Sales!B2+B2", "=B2/F2", "#DIV/0!",
])
def test_arithmetic_never_follows_cycles_or_untrusted_dependencies(book, existing):
    ws = book.active
    ws["A2"] = 20
    ws["D2"] = existing
    ws["E2"] = "=D2*B2"
    store = Store(book)
    # The first case would loop through A2 -> E2 -> D2 -> A2 after insertion.
    change = dict(kind="formula", cell="A2", formula="=E2+B2", arithmetic=True)
    result = store.run([change])
    assert not result["success"] and result["error"]["code"] == "INVALID_ARGUMENT"
    assert not store.outputs


def test_opt_in_limits_before_access():
    item = dict(kind="formula", cell="F1", formula="=SUM(B1:B600)", arithmetic=True)
    edits.validate_changes([item])
    for changes in ([dict(item, arithmetic=1)], [dict(item, arithmetic="true")], [dict(item, arithmetic=None)],
                    [dict(item, formula="=IF(B2>1,1,0)")], [dict(item, formula="=SUM(B1:B1001)")],
                    [dict(item, formula="=CW1+B2")], [item, dict(item, cell="G1")]):
        with pytest.raises(ValueError):
            edits.validate_changes(changes)


def test_range_audit_counts_all_formulas_with_capped_detail(book):
    import json

    for i in range(2, 122):
        book.active[f"B{i}"] = i
        book.active[f"D{i}"] = f"=B{i}*B{i}"
    store = Store(book)
    result = edits.audit(store, "uploaded", "Sales", "D2:D121")
    assert result["checked"] == 120 and result["no_formula"] == []
    assert len(result["details"]) == 20 and result["truncated"]
    assert len(json.dumps(result, ensure_ascii=False)) <= 15000
    assert not store.outputs
