"""Regression coverage for the host's single-turn tool and argument choices."""
import pytest

from llmserver import office_excel, office_intent, office_menu
from test_excel_routing import bound, request_plan
from test_excel_conversation import calculate  # noqa: F401


@pytest.mark.parametrize("prompt", [
    "Can you give me the total Sales by Region where Cost > 8?",
    "Tính giúp mình tổng cột Sales theo từng Region với điều kiện Cost trên 8 nhé.",
    "Tinh tong Sales theo tung Region khi Cost > 8.",
])
def test_grouping_and_condition(calculate, prompt):  # noqa: F811
    result = calculate(prompt)
    assert dict(result["rows"]) == {"West": 30, "East": 10}


@pytest.mark.parametrize("prompt", [
    "In Report.xlsx, can you tell me the average Sales for rows where Region is East?",
    "Trong Report.xlsx, tính giúp mình trung bình cột Sales cho các dòng có Region là East nhé.",
    "Could you calculate the mean of Sales if Region equals East in Report.xlsx?",
])
def test_named_workbook_predicate(calculate, prompt):  # noqa: F811
    args = bound(prompt, "data_analyze", "Other.xlsx", "Report.xlsx")
    assert args["file_id"] == "upload001"
    assert args["analysis"]["filters"] == [{"column": "Region", "operator": "eq", "value": "East"}]
    assert calculate(prompt)["value"] == 15


@pytest.mark.parametrize("prompt", [
    "What's the total of Amount by Department?",
    "Tính tổng cột Amount theo từng Department giúp mình với.",
])
def test_grouped_question_does_not_create_a_file(prompt):
    assert bound(prompt, "data_analyze")["analysis"] == dict(
        kind="sum", column="Amount", group_by=["Department"], arithmetic=True)


@pytest.mark.parametrize("prompt", [
    "From Monthly ledger.xlsx, could you give me the sum of Sales where City is “Huế”?",
    "Trong “Monthly ledger.xlsx”, tính tổng Sales khi City là “Huế” nhé.",
])
def test_only_the_named_attachment(prompt):
    args = bound(prompt, "data_analyze", "Other.xlsx", "Monthly ledger.xlsx")
    assert args["file_id"] == "upload001" and args["analysis"]["filters"][0]["value"] == "Huế"
    for others in [("Other.xlsx",), ("Monthly ledger.xlsx", "Monthly ledger.xlsx")]:
        with pytest.raises(ValueError):
            request_plan(prompt, *others).spec("data_analyze")


@pytest.mark.parametrize("prompt", [
    "In Report.xlsx, what happens to Sales if we raise Cost by 5%?",
    "What is the average of D2:D7 after removing the highest two in Report.xlsx?",
    "Can you total B2:B12 ignoring zeroes and refunds in Report.xlsx?",
    "In Report.xlsx, total Sales when Status is not blank.",
    "In Report.xlsx, sum Sales when Date is after March.",
    "Tính tổng Sales khi Cost trên 3 và Region là East hoặc West nhé.",
    "Tổng B2:B12 trong Report.xlsx, bỏ qua các dòng bị ẩn.",
])
def test_do_not_drop_a_condition(prompt):
    assert office_excel.parse(prompt) is None


@pytest.mark.parametrize("prompt,filename", [
    ('Change every "A" to "B" after I approve it.', "Plan.docx"),
    ('Please put "Hello" in the notes for slide 4 if the speaker approves.', "Plan.pptx"),
    ("Can you export pages 4 through 7 as a PDF after I confirm?", "Plan.pdf"),
    ("In Plan.xlsx, make A1 bold only after approval.", "Plan.xlsx"),
    ("Tô đậm ô B3 trong Plan.xlsx sau khi mình xác nhận.", "Plan.xlsx"),
    ('Doi tat ca "A" thanh "B" sau khi minh dong y.', "Plan.docx"),
])
def test_pending_permission_does_not_offer_an_edit(prompt, filename):
    assert request_plan(prompt, filename) is None
    assert not office_intent.allow_writers(prompt.casefold())
    assert not office_menu.wants_change(prompt.casefold(), attached=True)


@pytest.mark.parametrize("prompt", [
    "Did you check the formula in D5 of Report.xlsx?",
    "Bạn đã kiểm tra công thức ở D2 trong Report.xlsx chưa?",
    "Remind me to check the formula in D5 of Report.xlsx.",
    "Chỉ giải thích cách kiểm tra công thức D2 trong Report.xlsx.",
])
def test_no_unrequested_audit(prompt):
    assert request_plan(prompt) is None


def test_assignment_keeps_its_destination():
    changes = bound("Cho ô D5 là công thức tính tổng D2:D4.", "excel_batch")["changes"]
    assert changes == [dict(kind="formula", cell="D5", formula="=SUM(D2:D4)", arithmetic=True)]


@pytest.mark.parametrize("prompt", [
    "For each Region, what's the lowest Cost?",
    "Với mỗi nhóm Region thì Cost thấp nhất là bao nhiêu?",
])
def test_group_before_the_statistic(calculate, prompt):  # noqa: F811
    assert dict(calculate(prompt)["rows"]) == {"East": 7, "West": 15}


@pytest.mark.parametrize("prompt", [
    "For rows where Region is East, what is the highest Sales?",
    "Chỉ xét các đơn có Region là East thì Sales cao nhất là bao nhiêu?",
])
def test_filter_before_the_statistic(calculate, prompt):  # noqa: F811
    assert calculate(prompt)["value"] == 20


@pytest.mark.parametrize("prompt", [
    "What if we cut Sales by 10% on every order in Report.xlsx?",
    "Nếu cột Sales giảm 10% trong Report.xlsx thì sao?",
])
def test_scenario_target_is_the_changing_field(calculate, prompt):  # noqa: F811
    result = calculate(prompt)
    assert result["column"] == "Sales" and result["projected_total"] == 54


@pytest.mark.parametrize("prompt", [
    "Give me the raw number in C7 without currency formatting.",
    "Cho minh so goc trong o C7, bo qua dinh dang tien te nhe.",
])
def test_raw_value_does_not_format(prompt):
    assert bound(prompt, "excel_read")["cell_range"] == "C7"


@pytest.mark.parametrize("prompt", [
    "What's the total price of the transactions that are still pending in March?",
    "Tìm trung bình cột Price cho các đơn có trạng thái đang xử lý.",
    "Find the average Price for orders with status pending.",
])
def test_unsupported_restrictions_require_clarification(prompt):
    chat = request_plan(prompt)
    assert chat.stages == [("data_analyze",)]
    with pytest.raises(ValueError):
        chat.spec("data_analyze")


@pytest.mark.parametrize("prompt", [
    "Save a PDF version of the attached Word document.",
    "Lưu giúp tôi một bản PDF của văn bản Word đính kèm.",
])
def test_conversion_uses_original_document(prompt):
    args = bound(prompt, "file_convert", "Agreement.docx")
    assert args["file_id"] == "upload000" and args["target"] == "pdf"
