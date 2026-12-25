"""Preview and reopen live validation and row rules. Preserve original drawings, tables and relationships."""
from datetime import date
from io import BytesIO

import openpyxl
from openpyxl.worksheet.table import Table
import pytest

from llmserver.office_mcp import OfficeError, validate_operation
from office_tools import _excel_edits as edits, _excel_preserve as keep, _xlsx, preserve
from test_excel_edits import Store


@pytest.fixture
def book():
    data = openpyxl.Workbook()
    ws = data.active
    ws.title = 'Sales'
    ws.append(['Region', 'Sales', 'Code'])
    ws.append(['East', 8, 'E1'])
    ws.append(['West', 12, 'W2'])
    ws.append(['East', 20, 'E3'])
    data.create_sheet('Summary')['A1'] = '=SUM(Sales!B2:B4)'
    return data


def dropdown(area="A2:A4"):
    return {"kind": "validation", "range": area, "values": ["Đông", "Tây"]}


def highlight(**opts):
    return {"kind": "highlight_rows", "filters": [{"column": "Region", "operator": "eq", "value": "Đông"},
                                                   {"column": "Sales", "operator": "gte", "value": 12}],
            "color": "red", **opts}


def _saved(store, changes):
    preview = store.run(changes, preview=True)
    assert preview["success"] and not store.outputs, preview
    original = store.raw
    result = store.run(changes)
    assert result["success"] and result["verification"] and store.raw == original, result
    assert not any(k.startswith("_") for k in result["data"])
    return openpyxl.load_workbook(BytesIO(store.outputs[0]))


def test_native_rules_preview_and_reopen(book):
    store = Store(book)
    changes = [dropdown(), {"kind": "validation", "range": "B2:B30", "type": "number", "min": 0, "max": 400},
               {"kind": "validation", "range": "D2:D30", "type": "date", "min": "2024-02-29", "max": "2026-03-15"},
               highlight(), highlight(match="any", color="blue")]
    details = store.run(changes, preview=True)["data"]["changes"]
    assert details[0]["type"] == "list" and details[-1]["range"] == "A2:C4"
    ws = _saved(store, changes).active
    choices, number, day = ws.data_validations.dataValidation
    assert str(choices.sqref) == "A2:A4" and choices.type == "list" and choices.formula1 == '"Đông,Tây"'
    assert choices.showErrorMessage and choices.errorStyle == "stop" and not choices.showDropDown
    assert (number.type, number.operator, number.formula1, number.formula2) == ("decimal", "between", "0", "400")
    assert (day.type, day.formula1, day.formula2) == ("date", "DATE(2024,2,29)", "DATE(2026,3,15)")
    red, blue = ws.conditional_formatting["A2:C4"]
    assert red.formula == ['AND(AND($A2<>"",($A2&"")="Đông"),AND(ISNUMBER($B2),$B2>=12))']
    assert blue.formula[0] == "OR" + red.formula[0][3:]
    assert red.priority == 1 and blue.priority == 2
    assert red.dxf.fill.fgColor.rgb == "FFFF9C9C" and blue.dxf.fill.fgColor.rgb == "FFA9D0F5"
    assert not ws["B3"].fill.patternType


def test_quoted_text_wildcards_identifiers_and_dates(book):
    book.active["D1"], book.active["D2"] = "Start", date(2026, 1, 1)
    store = Store(book)
    change = highlight(filters=[
        {"column": "Code", "operator": "eq", "value": "0047"},
        {"column": "Region", "operator": "contains", "value": 'ABC"*?~'},
        {"column": "Sales", "operator": "blank"},
        {"column": "Start", "operator": "lt", "type": "date", "value": "2026-02-03"}])
    ws = _saved(store, [change]).active
    formula = ws.conditional_formatting["A2:D4"][0].formula[0]
    assert '($C2&"")="0047"' in formula and 'SEARCH("ABC""~*~?~~",$A2)' in formula
    assert '$B2=""' in formula and 'INT($D2)<DATE(2026,2,3)' in formula


@pytest.mark.parametrize("item", [
    dict(dropdown(), values=[]), dict(dropdown(), values=["A", "a"]), dict(dropdown(), values=["a,b"]),
    dict(dropdown(), values=['a"b']), dict(dropdown(), values=["a"] * 51), dict(dropdown(), values=["a"*256]),
    dict(dropdown(), values=["=1+1"]), dict(dropdown(), values=[None]), dict(dropdown(), min=1),
    dict(kind="validation", range="B2", type="date", min="2025-02-29", max="2026-10-01"),
    dict(kind="validation", range="B2", type="number", min=50, max=10),
    dict(kind="validation", range="B2", type="number", min="=SUM(A1)", max=10),
    dict(kind="validation", range="B2", type="number", min=True, max=10),
    dropdown("A1:B100000"), highlight(match="xor"), highlight(filters=[]), highlight(filters=[{}]),
    highlight(filters=[dict(column="Sales", operator="gt", value="abc")]), highlight(color="AABBCC"),
    highlight(filters=[dict(column="Sales", operator="contains", value="?"*250)]),
])
def test_reject_invalid_rule_before_loading(item):
    with pytest.raises(OfficeError):
        validate_operation("excel_batch", {"file_id": "uploaded", "changes": [item]})


@pytest.mark.parametrize("items", [[dropdown(), dropdown("A4:C10")], [highlight(filters=[{"column": "Missing", "operator": "blank"}])]])
def test_unsafe_rule_aborts_all_writes(book, items):
    store = Store(book)
    for preview in (True, False):
        result = store.run([dict(kind="set", cell="C2", value=7), *items], preview=preview)
        assert result["error"]["code"] == "INVALID_ARGUMENT" and not store.outputs


def test_reopen_existing_rules_and_preserve_chart_and_table_parts(book):
    initial = Store(book)
    saved = _saved(initial, [dict(kind="chart", range="A1:B4", type="column"), dropdown(), highlight()])
    saved.active.add_table(Table(displayName="SalesTable", ref="A1:C4"))
    store = Store(saved)
    second = _saved(store, [dict(kind="set", cell="B3", value=250), dict(kind="style", range="B2:B4", format="vnd"),
                            dropdown("D2:D4"), highlight(color="blue")])
    assert keep.signature(_xlsx.package(store.outputs[0])) == keep.signature(_xlsx.package(store.raw))
    ws = second.active
    assert len(ws.data_validations.dataValidation) == 2 and len(ws.conditional_formatting["A2:C4"]) == 2
    assert ws["B3"].value == 250 and "₫" in ws["B2"].number_format
    assert ws.tables["SalesTable"].ref == "A1:C4"
    assert ws._charts[0].series[0].val.numRef.f == "'Sales'!$B$2:$B$4"
    assert second["Summary"]["A1"].value == "=SUM(Sales!B2:B4)"


def test_reopen_dashboard_then_edit_a_source_cell(book):
    store = Store(book)
    _saved(store, [dict(kind="dashboard", range="A1:B4")])
    store.raw, = store.outputs
    store.outputs.clear()
    reopened = _saved(store, [dict(kind="set", cell="B2", value=17)])
    assert reopened["Dashboard"]._charts[0].series[0].val.numRef.f == "'Sales'!$B$2:$B$4"
    assert reopened["Sales"]["B2"].value == 17


@pytest.mark.parametrize("change", [dict(kind="rename_sheet", name="New"), dict(kind="append", rows=[["A", 1, "tag"]]),
                                   dict(kind="set", cell="A1", value="New"), dict(kind="sort_rows", column="Sales"),
                                   dict(kind="remove_rows", rows="duplicate"), dict(kind="set", cell="B4", value=12)])
def test_preserved_table_rejects_structural_or_heading_edits(book, change):
    book.active.add_table(Table(displayName="Data", ref="A1:C4", totalsRowCount=1))
    store = Store(book)
    for preview in (True, False):
        result = store.run([change], preview=preview)
        assert result["error"]["code"] == "INVALID_ARGUMENT" and not store.outputs


def test_existing_validation_and_merged_ranges_cannot_be_overwritten(book):
    store = Store(book)
    saved = _saved(store, [dropdown()])
    saved.active.merge_cells("C3:C4")
    store = Store(saved)
    for change in (dropdown(), dropdown("C3:C4"), dict(kind="rename_sheet", name="New")):
        assert store.run([change])["error"]["code"] == "INVALID_ARGUMENT"
    assert not store.outputs


def test_corrupt_validation_stops_publication(book, monkeypatch):
    store = Store(book)
    save = edits.save_book

    def corrupt(pending, output, filename):
        output.active.data_validations.dataValidation[0].formula1 = '"Other"'
        return save(pending, output, filename)
    monkeypatch.setattr(edits, "save_book", corrupt)
    assert store.run([dropdown()])["error"]["code"] == "VERIFICATION_FAILED"
    assert not store.outputs


def test_corrupt_chart_stops_publication(book, monkeypatch):
    store = Store(book)
    _saved(store, [dict(kind="chart", range="A1:B4")])
    store.raw, = store.outputs
    store.outputs.clear()
    save = keep.restore

    def corrupt(*args):
        parts = _xlsx.package(save(*args))
        parts["xl/charts/chart1.xml"] = parts["xl/charts/chart1.xml"].replace(b"$B$4", b"$B$3")
        return preserve.pack(parts)
    monkeypatch.setattr(keep, "restore", corrupt)
    result = store.run([dict(kind="set", cell="B2", value=50)])
    assert result["error"]["code"] == "VERIFICATION_FAILED" and not store.outputs


def test_row_rules_refuse_mixed_numeric_text_and_excess_ranges(book):
    book.active["B3"] = "1.234,50"
    store = Store(book)
    assert store.run([highlight()])["error"]["code"] == "INVALID_ARGUMENT"
    book.active["D30000"] = 0
    store = Store(book)
    assert store.run([highlight()])["error"]["code"] == "INVALID_ARGUMENT"
    assert not store.outputs


def test_catalog_dropdown_then_multi_condition_row_rule(book):
    from types import SimpleNamespace
    from llmserver.office_catalog import resolve
    from llmserver.office_mcp import operations

    view = SimpleNamespace(user="u", files=SimpleNamespace(get=lambda *_: True))
    store = Store(book)
    for options in (dict(action="dropdown", range="D2:D30", choices=["Đã thanh toán", "Đang chờ"]),
                    dict(action="highlight_rows", where="Region = East và Sales >= 12", color="yellow")):
        op, params = resolve("edit_sheet", dict(file_id="uploaded", sheet="Sales", **options), view, frozenset(operations()))
        assert op == "excel_batch"
        saved = _saved(store, params["changes"])
        store.raw = store.outputs.pop()
    assert saved.active.data_validations.dataValidation[0].formula1 == '"Đã thanh toán,Đang chờ"'
    assert saved.active.conditional_formatting["A2:C4"][0].formula[0].startswith("AND(")
