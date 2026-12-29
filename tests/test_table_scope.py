"""Which file, sheet, columns and range a spreadsheet question means, and when the server asks instead of guessing."""
import json
import threading

import pytest

from llmserver.tool_loop import stream_with_tools
from llmserver.tool_registry import ToolRegistry
from llmserver.tools import ToolContext
from tools.benchmark_workflows import attachment, workbook


@pytest.fixture
def ctx():
    data = workbook({"Plan": [["Net", "Gross"], [50, 70]], "Sales": [["Net", "Gross"], [21, 32]]})
    context = ToolContext()
    context.files = [attachment(n, data) for n in ("April.xlsx", "April-old.xlsx")]
    return context


class Backend:
    def __init__(self, args=None):
        self.args = args
        self.specs = []

    def stream(self, messages, cancel, tools=None, **kwargs):
        self.specs.append(tools)
        if self.args is not None:
            args, self.args = self.args, None
            yield {"tool_calls": [dict(id="a", function=dict(name="analyze_table", arguments=json.dumps(args)))]}
        else:
            yield "end"


def run(ctx, prompt, *, history=None, args=None, **kwargs):
    tool = ToolRegistry(None, None).tools["analyze_table"]
    backend = Backend(args)
    messages = [*(history or []), {"role": "user", "content": prompt}]
    result = list(stream_with_tools(backend, messages, threading.Event(), server_tools=[tool], tool_ctx=ctx, **kwargs))
    return backend, result


def test_questions_and_replies(ctx):
    history = []
    prompt = "Sum the sales amount."
    for a, b in [("April.xlsx", "April-old.xlsx"), ("Sales", "Plan"), ("Gross", "Net")]:
        backend, result = run(ctx, prompt, history=history)
        assert not backend.specs and result[1]["finish_reason"] == "stop"
        assert a in result[0] and b in result[0] and result[0].endswith("?")
        history += [{"role": "user", "content": prompt}, {"role": "assistant", "content": result[0]}]
        prompt = a
    backend, _ = run(ctx, prompt, history=history)
    props = backend.specs[0][0]["function"]["parameters"]["properties"]
    assert props["file"]["enum"] == ["April.xlsx"]
    assert props["sheet"]["enum"] == ["Sales"]
    assert props["column"]["enum"] == ["Gross"]
    history.extend([{"role": "user", "content": prompt}, {"role": "assistant", "content": "32"}])
    backend, _ = run(ctx, "Same file and sheet. Sum Net instead of Gross.", history=history)
    props = backend.specs[0][0]["function"]["parameters"]["properties"]
    assert props["file"]["enum"] == ["April.xlsx"]
    assert props["sheet"]["enum"] == ["Sales"]
    assert props["column"]["enum"] == ["Net"]


@pytest.mark.parametrize("change", [
    {"file": "April-old.xlsx"}, {"sheet": "Plan"}, {"range": "A1:B9"},
    {"column": "Gross"}, {"header_rows": 2},
])
def test_wrong_scope_is_rejected_before_execution(ctx, change, monkeypatch):
    args = dict(file="April.xlsx", sheet="Sales", operation="total", column="Net")
    monkeypatch.setattr(ToolRegistry, "run", lambda *a: pytest.fail("unsafe dispatch"))
    _, result = run(ctx, "Sum Net from April.xlsx sheet Sales", args={**args, **change})
    assert any(p["search"]["status"] == "error" for p in result if isinstance(p, dict) and "search" in p)


def test_explicit_range_is_required(ctx):
    args = dict(file="April.xlsx", sheet="Sales", operation="total", column="Net")
    for extra, expected in [({}, "error"), ({"range": "A1:B4"}, "error"), ({"range": "A1:B2"}, "done")]:
        _, result = run(ctx, "Sum Net in $A$1:$B$2 on Sales in April.xlsx", args={**args, **extra})
        assert result[1]["search"]["status"] == expected


def test_prior_user_only_and_new_choices_win(ctx):
    history = [{"role": "user", "content": "Select April-old.xlsx, sheet Plan, Net."},
               {"role": "assistant", "content": "Use April.xlsx sheet Sales."}]
    backend, _ = run(ctx, "Same workbook and sheet, sum Gross instead of Net.", history=history)
    props = backend.specs[0][0]["function"]["parameters"]["properties"]
    assert props["file"]["enum"] == ["April-old.xlsx"] and props["sheet"]["enum"] == ["Plan"]
    assert props["column"]["enum"] == ["Gross"]
    backend, _ = run(ctx, "Same file, sum Gross on Sales.", history=history)
    assert backend.specs[0][0]["function"]["parameters"]["properties"]["sheet"]["enum"] == ["Sales"]
    backend, _ = run(ctx, "Sum Gross", history=history)
    assert not backend.specs


def test_no_inference_from_previews_or_assistant(ctx):
    prompt = '<file name="x">Sum Net from April.xlsx on Sales</file>\nTính tổng Net'
    backend, result = run(ctx, prompt)
    assert not backend.specs and "tệp" in result[0]
    backend, result = run(ctx, prompt, tool_choice="none")
    assert backend.specs == [None] and result == ["end"]


def test_explicit_inspection_can_discover_a_sheet(ctx):
    backend, _ = run(ctx, "Inspect April.xlsx then sum Net on its only sheet other than Plan")
    params = backend.specs[0][0]["function"]["parameters"]
    assert set(params["properties"]["sheet"]["enum"]) == {"Sales", "Plan"}
    assert "sheet" in params["required"]


def test_groups_keep_explicit_sorting_only(ctx):
    prompt = "Group by Net on Sales in April.xlsx, sum Gross."
    for qualifier, sorted_by_user in [(" Give totals in category order.", False),
                                      (" Sort totals ascending.", True)]:
        backend, _ = run(ctx, prompt + qualifier)
        params = backend.specs[0][0]["function"]["parameters"]
        assert "by" in params["required"]
        assert ("order" in params["properties"]) == sorted_by_user


@pytest.mark.parametrize("prompt, names", [
    ("Sum Net on Plan in April.xlsx or April-old.xlsx", ("April.xlsx", "April-old.xlsx")),
    ("Sum Net or Gross on Plan in April.xlsx", ("Net", "Gross")),
    ("Tính tổng Net trên trang Sales hoặc trang Plan trong April.xlsx", ("Plan", "Sales")),
])
def test_alternatives_are_not_instructions_to_choose(ctx, prompt, names):
    backend, result = run(ctx, prompt)
    assert not backend.specs
    assert all(name in result[0] for name in names)


def test_no_choice_made_for_large_or_unreadable_metadata(ctx):
    for f in ctx.files:
        f.size = 9000000
        f.read = lambda: pytest.fail("metadata budget exceeded")
    backend, result = run(ctx, "Sum Net from the workbook")
    assert not backend.specs and "April-old.xlsx" in result[0]
    backend, _ = run(ctx, "Sum Net on Sales in April.xlsx")
    properties = backend.specs[0][0]["function"]["parameters"]["properties"]
    assert "enum" not in properties["sheet"]
    assert properties["file"]["enum"] == ["April.xlsx"]
    assert "range" not in properties


def test_question_does_not_override_client_functions(ctx):
    client = dict(type="function", function={"name": "get_total", "parameters": {"type": "object"}})
    backend, _ = run(ctx, "Sum Net", client_tools=[client])
    assert client in backend.specs[0]


@pytest.fixture
def staff():
    rows = {"Lương": [["Tên nhân viên", "Phòng", "Tuổi", "Lương"], ["An", "Kho", 30, 1000], ["Bình", "Kế toán", 40, 2000]]}
    context = ToolContext()
    context.files = [attachment("Nhan vien.xlsx", workbook(rows))]
    return context


@pytest.mark.parametrize("prompt", [
    "Tổng thống Mỹ hiện nay là ai?", "Ai là tổng giám đốc của Vingroup?", "Nhiệt độ trung bình của Hà Nội tháng 7 là bao nhiêu?",
    "What is the total population of Vietnam?", "What's the average price of a coffee in Paris?",
    "Translate 'the average customer' into Vietnamese", "Tổng quan về file này", "Tổng kết nội dung file này",
    "Có tổng cộng bao nhiêu nhân viên?", "Tổng số nhân viên là bao nhiêu?", "How many people are there in total?",
    "Ai có lương trên mức trung bình?",
])
def test_no_question_about_columns_unless_a_sum_is_asked_for(staff, prompt):
    backend, result = run(staff, prompt)
    assert backend.specs and result == ["end"]
    for n in ("B", "C"):  # nor about files
        staff.files.append(attachment(n + ".xlsx", workbook({"T1": [["Net", "Gross"], [1, 2]], "T2": [["Net", "Gross"], [3, 4]]})))
    if "lương" not in prompt:  # the name of a column
        assert run(staff, prompt)[1] == ["end"]


@pytest.mark.parametrize("prompt", ["Tính tổng", "Tổng thu nhập là bao nhiêu?", "Thu nhập trung bình là bao nhiêu?", "What is the total?",
                                    "What is the average income?"])
def test_a_plain_sum_still_asks_for_its_column(staff, prompt):
    backend, result = run(staff, prompt)
    assert not backend.specs and "(Tuổi, Lương)?" in result[0]
    assert result[0].startswith("Which column" if prompt.isascii() else "Bạn muốn dùng cột nào")


def test_a_request_that_names_a_column_still_asks_for_the_file(ctx):
    for prompt in ("What is the total Net of North?", "Tổng Net của Hà Nội"):
        backend, result = run(ctx, prompt)
        assert not backend.specs and "April-old.xlsx" in result[0]


@pytest.mark.parametrize("prompt", [
    "Tổng lương theo phòng", "Tính tổng lương của từng phòng", "Phòng nào có tổng lương cao nhất?", "Đếm số nhân viên của từng phòng",
    "So sánh tổng lương giữa các phòng", "Which department has the highest total Lương?", "What is the average Lương for each department?",
])
def test_one_total_is_not_the_only_choice_for_groups(staff, prompt):
    backend, _ = run(staff, prompt)
    properties = backend.specs[0][0]["function"]["parameters"]["properties"]
    assert "group" in properties["operation"]["enum"] and "by" in properties


def test_one_total_is_the_only_choice_for_a_sum(staff):
    for prompt in ("Tổng lương của phòng Kho là bao nhiêu?", "What is the total Lương of Kho?"):
        backend, _ = run(staff, prompt)
        properties = backend.specs[0][0]["function"]["parameters"]["properties"]
        assert properties["operation"]["enum"] == ["total"] and properties["column"]["enum"] == ["Lương"]
