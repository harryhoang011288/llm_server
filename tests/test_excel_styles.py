"""Resolve style selectors on the workbook, preserve unaffected cells and verify the saved copy."""
from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font

from llmserver import office_excel_styles as styles
from llmserver.office_mcp import validate_operation
from office_tools import _excel_edits as edits, _mcp_tables as tables
from test_excel_edits import Store


def sample():
    wb = Workbook()
    ws = wb.active
    ws.title = "Sales"
    ws.append(["Product", "Revenue", "Note", "Doanh thu"])
    ws.append(["Cake", 20, "sweet", 800])
    ws.append(["Tea", -30, "plain", -900])
    ws["A1"].font = Font(name="Tahoma", italic=True, size=10)
    wb.create_sheet("Other")["A1"] = "Unrelated"
    return wb


def parse(prompt):
    name, args, files = styles.parse(prompt)
    assert name == "excel_batch" and not files
    validate_operation(name, dict(file_id="upload000", **args))
    return args


@pytest.mark.parametrize("prompt,col,unit", [
    ("Make the headers bold, freeze the first row, format Revenue as currency and highlight negative values in red.",
     "B", "$"),
    ("In đậm dòng tiêu đề, cố định hàng đầu tiên, định dạng doanh thu theo VND và tô đỏ các giá trị âm.", "D", "₫"),
])
def test_batch_resolves_header_and_named_column(prompt, col, unit):
    store = Store(sample())
    changes = parse(prompt)["changes"]
    response = store.run(changes, preview=True)
    assert response["success"] and not store.outputs
    first, second = response["data"]["changes"]
    assert first["range"] == "A1:D1" and first["options"] == {"freeze": True, "bold": True}
    assert second["range"] == f"{col}2:{col}3"
    response = store.run(changes)
    assert response["success"] and response["verification"], response
    copy = load_workbook(BytesIO(store.outputs[0]))
    ws = copy.active
    assert ws.freeze_panes == "A2" and all(c.font.bold for c in ws[1])
    assert ws["A1"].font.name == "Tahoma" and ws["A1"].font.italic and ws["A1"].font.size == 10
    assert ws["D1"].number_format == ws["B1"].number_format == "General"
    assert unit in ws[f"{col}2"].number_format and unit in ws[f"{col}3"].number_format
    assert ws["D2" if col == "B" else "B2"].number_format == "General"
    cf, = ws.conditional_formatting
    assert str(cf.sqref) == f"{col}2:{col}3"
    rule, = cf.rules
    assert rule.operator == "lessThan" and rule.formula == ["0"]
    assert rule.dxf.fill.fgColor.rgb == "FFFF0000"
    assert not copy["Other"]["A1"].font.bold
    assert list(ws.values) == list(load_workbook(BytesIO(store.raw)).active.values)


@pytest.mark.parametrize("prompt", [
    "Make the header row B1:C1 on Sales bold in the workbook.",
    "Bạn in đậm hàng tiêu đề B1:C1 trên trang Sales trong tệp Excel nhé.",
    "In dam vung B1:C1 tren trang Sales.",
    "Bold Sales!B1:C1.",
])
def test_explicit_header_subset(prompt):
    args = parse(prompt)
    assert args == dict(sheet="Sales", changes=[dict(kind="style", range="B1:C1", bold=True)])
    store = Store(sample())
    assert store.run(args["changes"])["success"]
    ws = load_workbook(BytesIO(store.outputs[0])).active
    assert [c.font.bold for c in ws[1]] == [False, True, True, False]
    assert all(not cell.fill.patternType for cell in ws[1])


@pytest.mark.parametrize("prompt,target,options", [
    ("Make A1:D1 bold with white text on a dark blue background.", {"range": "A1:D1"},
     dict(bold=True, font_color="FFFFFF", fill_color="00008B")),
    ("Đặt độ rộng cột A là 20.", {"columns": "A"}, dict(width=20)),
    ("Set the width of columns A:C to 12.", {"columns": "A:C"}, dict(width=12)),
    ("Can giua va in dam vung A1:D1.", {"range": "A1:D1"}, dict(alignment="center", bold=True)),
    ("Freeze the header row.", {"row": 1}, dict(freeze=True)),
    ("Set the font of A1:C1 to Arial, size 14.", {"range": "A1:C1"}, dict(font_name="Arial", font_size=14)),
    ("Can you format column Revenue as USD, with 2 decimal places?", {"column": "Revenue"},
     dict(format="usd", decimals=2)),
    ("Định dạng các số âm trong cột B bằng chữ đỏ.", {"columns": "B"}, dict(negative_font="FF0000")),
    ("Tô nền vàng và in đậm A1:D1.", {"range": "A1:D1"}, dict(fill_color="FFFF00", bold=True)),
    ("Wrap the text in C2:C3.", {"range": "C2:C3"}, dict(wrap=True)),
    ('Format column "Doanh thu" as VND.', {"column": "Doanh thu"}, dict(format="vnd")),
    ("Auto-fit columns A through D.", {"columns": "A:D"}, dict(autofit=True)),
    ("Chuyển màu chữ vùng B2:B3 sang màu đỏ.", {"range": "B2:B3"}, dict(font_color="FF0000")),
    ("Định dạng ngày cho B2:B3 theo dd/mm/yyyy.", {"range": "B2:B3"}, dict(format="dmy")),
    ("Highlight negative values in red.", {"used": True}, dict(negative_fill="FF0000")),
])
def test_parse_named_options_and_save(prompt, target, options):
    changes = parse(prompt)["changes"]
    assert changes == [dict(kind="style", **target, **options)]
    result = Store(sample()).run(changes)
    assert result["success"] and result["verification"], result


def test_individual_options_on_reopen():
    store = Store(sample())
    changes = [
        dict(kind="style", range="C2:C3", font_name="Arial", font_size=12, font_color="173653", fill_color="75e4b9",
             italic=True, underline=True, bold=True, wrap=True, alignment="right", vertical="center", borders=True),
        dict(kind="style", columns="A:B", width=23),
        dict(kind="style", column="Revenue", format="percent", decimals=1, negative_font="ff0000"),
    ]
    result = store.run(changes)
    assert result["success"], result
    ws = load_workbook(BytesIO(store.outputs[0])).active
    assert ws["B2"].number_format == "0.0%" and ws["B1"].number_format == "General"
    cf, = ws.conditional_formatting
    assert cf.rules[0].dxf.font.color.rgb == "FFFF0000" and not cf.rules[0].dxf.fill
    assert ws.column_dimensions["A"].width == ws.column_dimensions["B"].width == 23
    assert ws.column_dimensions.get("C") is None
    for cell in (ws["C2"], ws["C3"]):
        assert cell.font.name == "Arial" and cell.font.size == 12 and cell.font.bold and cell.font.italic
        assert cell.font.underline == "single" and cell.font.color.rgb == "FF173653"
        assert cell.fill.fgColor.rgb == "FF75E4B9" and cell.border.left.style == "thin"
        assert cell.alignment.wrap_text and cell.alignment.horizontal == "right" and cell.alignment.vertical == "center"
    assert not ws["C1"].font.bold and ws["C1"].alignment.wrap_text is None


@pytest.mark.parametrize("prompt", [
    "Don't make the headers bold.", "Đừng in đậm dòng tiêu đề.", "How do I make headers bold?",
    "Make A1 bold but only if A2 is empty.", "Make A1 bold and delete row 2.",
    "Bold A1 on Sales and B1 on Other.", "Make the header row A2:D2 bold.",
    "Make A1 bold and translate it.", "Format A2 as VND and A2 as USD.",
    'Please explain "Bold A1:A3"', "Bold the headers and set the column widths to something sensible.",
    "Highlight red cells where Cost exceeds 500.", "Apply bold to A1 and B2.",
    "Set A1 to USD.", "Set B1 to Bold.", "Freeze at A1.", "Make it bold and center A1.",
    "Change C2 to blue.", "Freeze row 4.", "In đậm hàng đầu rồi gửi tệp cho anh Minh.",
])
def test_no_partial_execution(prompt):
    assert styles.parse(prompt) is None


@pytest.mark.parametrize("item", [
    {"used": False, "bold": True}, {"row": True, "bold": True}, {"row": 1, "columns": "A", "bold": True},
    {"row": 1, "italic": 1}, {"row": 1, "width": 0}, {"row": 1, "width": 22, "autofit": True},
    {"columns": "D:B", "width": 12}, {"columns": "IW", "italic": True},
    {"row": 1, "font_color": "javascript:red"}, {"row": 1, "font_name": "\nArial"},
    {"row": 1, "font_size": 999}, {"column": "Unknown", "bold": True}, {"row": 99, "wrap": True},
    {"row": 1, "decimals": 3}, {"used": True, "format": "decimal", "decimals": 100},
    {"row": 1, "rotation": 91}, {"row": 1, "height": 500}, {"row": 1, "freeze_at": "A1"},
    {"row": 1, "freeze_at": "Foo"}, {"columns": "D", "format": "decimal", "unit": "W"},
    {"row": 1, "alignment": "foo"}, {"row": 1, "negative_font": ["FF0000"]}, {"row": 1},
])
def test_invalid_style_aborts_all_edits(item):
    store = Store(sample())
    for preview in (False, True):
        result = store.run([dict(kind="set", cell="A2", value="changed"), dict(kind="style", **item)], preview)
        assert result["error"]["code"] == "INVALID_ARGUMENT", result
    assert not store.outputs


def test_duplicate_headers_are_not_guessed():
    wb = sample()
    wb.active["A1"] = "REVENUE"
    store = Store(wb)
    result = store.run([dict(kind="style", column="Revenue", bold=True)])
    assert result["error"]["code"] == "INVALID_ARGUMENT" and not store.outputs


def test_dynamic_area_limit_before_style_materialization():
    wb = sample()
    wb.active["F99999"] = 22
    store = Store(wb)
    result = store.run([dict(kind="style", column="Revenue", bold=True), dict(kind="style", row=1, wrap=True)])
    assert result["error"]["code"] == "INVALID_ARGUMENT" and not store.outputs


def test_wrong_alignment_fails_closed(monkeypatch):
    store = Store(sample())

    def corrupt(pending, output, filename):
        output.active["A2"].alignment = openpyxl_alignment(horizontal="left")
        return tables.save_book(pending, output, filename)

    from openpyxl.styles import Alignment as openpyxl_alignment
    monkeypatch.setattr(edits, "save_book", corrupt)
    result = store.run([dict(kind="style", range="A2", alignment="center")])
    assert not result["success"] and not store.outputs


@pytest.mark.parametrize("prompt", [
    "Freeze at B2 in Sales and apply a light blue fill to A1:C1.",
    "Trong Sales, cố định khung ở B2 rồi tô nền xanh da trời nhạt cho A1:C1.",
])
def test_explicit_pane_and_fill(prompt):
    args = parse(prompt)
    assert args == dict(sheet="Sales", changes=[
        dict(kind="style", range="B2", freeze_at="B2"),
        dict(kind="style", range="A1:C1", fill_color="ADD8E6"),
    ])
    store = Store(sample())
    assert store.run(args["changes"])["success"]
    ws = load_workbook(BytesIO(store.outputs[0])).active
    assert ws.freeze_panes == "B2"
    assert ws["A1"].fill.fgColor.rgb == "FFADD8E6"
    assert not ws["D1"].fill.patternType and not ws["B2"].fill.patternType


def test_borders_alignment_and_custom_format_on_reopen():
    store = Store(sample())
    changes = [
        dict(kind="style", range="A1:C2", border_mode="outline", border_style="thick", border_color="336699"),
        dict(kind="style", row=1, height=32, rotation=45, indent=1),
        dict(kind="style", column="Revenue", format="decimal", unit="km", decimals=1),
    ]
    result = store.run(changes)
    assert result["success"], result
    ws = load_workbook(BytesIO(store.outputs[0])).active
    assert ws["B1"].border.top.style == "thick" and ws["C2"].border.right.color.rgb == "FF336699"
    assert not ws["B1"].border.bottom.style and not ws["C2"].border.left.style
    assert ws.row_dimensions[1].height == 32 and ws["C1"].alignment.text_rotation == 45
    assert ws["C1"].alignment.indent == 1 and ws["C2"].alignment.indent == 0
    assert ws["B2"].number_format == '#,##0.0" km"'
    assert ws["B1"].number_format == ws["C2"].number_format == "General"


@pytest.mark.parametrize("prompt,inside,outline", [
    ("Add medium inside borders and a thick outline to A1:D3.", "medium", "thick"),
    ("Kẻ nét chấm ở bên trong và khung nét liền ở bên ngoài vùng A1:D3.", "dotted", "thin"),
])
def test_complementary_borders(prompt, inside, outline):
    store = Store(sample())
    assert store.run(parse(prompt)["changes"])["success"]
    ws = load_workbook(BytesIO(store.outputs[0])).active
    assert ws["B2"].border.left.style == ws["D3"].border.top.style == inside
    assert ws["A1"].border.top.style == ws["D3"].border.right.style == outline


def test_shared_style_then_qualified_headers():
    args = parse("Center A1:B2 and D1:D3 and make the headings bold.")
    assert args["changes"] == [
        dict(kind="style", range="A1:B2", alignment="center"),
        dict(kind="style", range="D1:D3", alignment="center"),
        dict(kind="style", range="A1:B1", bold=True),
        dict(kind="style", range="D1", bold=True),
    ]


@pytest.mark.parametrize("prompt", [
    "Highlight only unpaid entries in A1:A10 red.",
    "Highlight formula cells in G2:G100 yellow.",
    "Highlight filtered cells in A1:A12 red.",
    "Make the red cells in A2:A10 bold.",
    "Italicize only numbers in B2:B5.",
    "Make the empty cells in A1:A10 bold.",
    "Dừng tô vàng ô B2.", "Dừng in đậm dòng 1.",
    "Tô màu vàng cho ô có dữ liệu trong C2:C9.",
    "Tô đỏ các ô trống trong B2:B5.",
    "Tô màu vàng những ô rỗng trong B2:B5.",
    "To do cac o trong trong B2:B5.",
    "Tô đỏ các ô có số trong B2:B5.",
    "Bold the negative numbers in D2:D20.",
    "In đậm các số âm trong D2:D20.",
    "Center negative values in D2:D20 in red.",
    "Bold and highlight the negative numbers in D2:D20.",
    "Highlight negative numbers in D2:D20 red and bold.",
    "Tô đỏ các số âm trong D2:D20 rồi in đậm.",
    "Bold A1 and highlight only unpaid entries in A1:A10 red.",
])
def test_unsupported_predicate_aborts_entire_batch(prompt):
    assert styles.parse(prompt) is None


@pytest.mark.parametrize("prompt", [
    "Bold B2:B3 and highlight negative values in B2:B3 red.",
    "In đậm B2:B3 và tô đỏ các số âm trong B2:B3.",
    "Highlight negative values in B2:B3 and bold B2:B3.",
])
def test_conditional_and_unconditional_styles_have_separate_targets(prompt):
    assert parse(prompt)["changes"] == [
        dict(kind="style", range="B2:B3", bold=True, negative_fill="FF0000"),
    ]


@pytest.mark.parametrize("prompt", [
    "Bold column ID.", "In đậm cột ID.", 'Bold column "ID".', "Bold the ID column.",
])
def test_short_header_cannot_expand_the_worksheet(prompt):
    wb = sample()
    wb.active["A1"] = "ID"
    store = Store(wb)
    changes = parse(prompt)["changes"]
    info, = store.run(changes, preview=True)["data"]["changes"]
    assert info["range"] == "A2:A3"
    assert store.run(changes)["success"]
    ws = load_workbook(BytesIO(store.outputs[0])).active
    assert ws.max_column == 4 and ws["A2"].font.bold and ws["A3"].font.bold
    assert not ws["A1"].font.bold and not ws["B2"].font.bold


@pytest.mark.parametrize("target", ["A:Z", "X", "ID", "AF:AH"])
def test_unknown_short_label_or_column_span_does_not_expand_sheet(target):
    store = Store(sample())
    result = store.run([dict(kind="style", columns=target, bold=True)])
    assert result["error"]["code"] == "INVALID_ARGUMENT" and not store.outputs


def test_ambiguous_short_header_requires_explicit_target():
    wb = sample()
    wb.active["A1"] = "ID"
    wb.active["ID3"] = "Existing value"
    store = Store(wb)
    result = store.run(parse("Bold column ID.")["changes"])
    assert result["error"]["code"] == "INVALID_ARGUMENT" and not store.outputs
    assert store.run(parse('Bold column "ID".')["changes"])["success"]
    ws = load_workbook(BytesIO(store.outputs[0])).active
    assert ws["A2"].font.bold and not ws["ID3"].font.bold


@pytest.mark.parametrize("prompt", [
    "Set column M width to 38, wrap text and set font size 10 in M2:M51.",
    "Chỉnh cột M ghi chú rộng 38, bật xuống dòng và đặt cỡ chữ 10 trong M2:M51.",
])
def test_column_width_does_not_expand_subsequent_cell_styles(prompt):
    wb = sample()
    wb.active["M1"] = "Notes"
    wb.active["M51"] = "Long note"
    store = Store(wb)
    changes = parse(prompt)["changes"]
    assert changes == [dict(kind="style", columns="M", width=38),
                       dict(kind="style", range="M2:M51", wrap=True, font_size=10)]
    assert store.run(changes)["success"]
    ws = load_workbook(BytesIO(store.outputs[0])).active
    assert ws.column_dimensions["M"].width == 38
    assert not ws["M1"].alignment.wrap_text and ws["M1"].font.size != 10
    assert ws["M2"].alignment.wrap_text and ws["M51"].font.size == 10
