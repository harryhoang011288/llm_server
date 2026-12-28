"""Verify closed comparisons on new inputs and the dependency between conversion and arithmetic."""
import json
import threading

import pytest

from llmserver.plan_comparison import adjustment, comparison
from llmserver.planning import PlanOptions
from llmserver.plan_values import label_target
from llmserver.tool_loop import stream_with_tools
from test_adaptive_plans import Script, messages, run
from tools import benchmark_plan_on as bench


def measured(text, tools=()):
    model = Script()
    model.name, model.ctx = "stub", 8192
    row = bench.measure(bench.Case("test", "local", "en", text, tools=tools), bench.CountCalls(model, 42),
                        bench.ToolRegistry(None, None).tools)
    assert not row["error"] and not row["model_calls"] and row["assessment"] == "done"
    return row


@pytest.mark.parametrize("prompt,expected", [
    ("A=-4, Z=12, B=0. Which labels exceed -1? Return only the letters in alphabetic order separated by commas.", "B,Z"),
    ("Các=2, X=6, Hà=5. Xếp tên theo giá trị giảm dần. Chỉ ghi các tên ngăn cách bằng dấu phẩy.", "X,Hà,Các"),
    ("Compare -37 and -2. Calculate the distance between them. Return only the number.", "35"),
    ("Compare 5 payments of 41 to 3 payments of 17. Calculate the difference in totals. Return only the absolute difference in digits.", "154"),
    ("So sánh doanh số 25 và 50. Tính mức tăng và phần trăm tăng trưởng. Chỉ trả về JSON với khóa percent và gain là số nguyên.", {"percent": 100, "gain": 25}),
    ("Compare 6 items in 3 hours with 90 items in 10 hours. Calculate both hourly rates. Return JSON only with integer values first and second.", {"first": 2, "second": 9}),
])
def test_verified_comparisons(prompt, expected):
    answer = measured(prompt)["answer"]
    assert (json.loads(answer) if isinstance(expected, dict) else answer) == expected
    assert not label_target(prompt + " Explain.")
    assert not comparison(prompt + " Explain.", True)


@pytest.mark.parametrize("first,second", [(0, 12), (3, 4), (8, 6)])
def test_do_not_guess_undefined_fractional_or_reversed_growth(first, second):
    text = f"Compare sales of {first} and {second}. Calculate the increase and percent growth. Return JSON only with integer keys gain and percent."
    assert comparison(text, True) is None


@pytest.mark.parametrize("text", ["Convert 3 km to m, then add 5 cm.", "Convert 32 °F to K, then add 40 K.",
                                  "Convert 1.000 km to m, then add 2 m.", "Convert 2 kg to g then add 1.000 g.",
                                  "Convert 2 km to m, return only the number, then add 5 m.",
                                  "Convert 2 m to mm then add 4 mm and export to XLSX."])
def test_incompatible_ambiguous_and_additional_steps_are_not_bound(text):
    assert adjustment(text) is None


def test_second_job_uses_verified_conversion():
    text = "Đổi 1.5 kg sang g, sau đó trừ 25 g."
    row = measured(text, bench.BUILTINS)
    assert row["tool_calls"] == 2
    conversion, arithmetic = row["events"]
    assert conversion["tool"] == "convert_units" and arithmetic["tool"] == "calculator"
    assert arithmetic["query"] == "1500 - 25"
    assert row["answer"].endswith("1475 g")
    offset = adjustment(text)
    assert not offset.expression("1.5 kg = 1,500 m")
    assert not offset.expression("2 kg = 2,000 g")
    assert not offset.answer("1.5 kg = 1,500 g", "1500 - 25 = 1500")


def test_small_output_budget_keeps_the_final_measurement():
    engine = Script()
    tools = bench.ToolRegistry(None, None).tools
    frames = list(stream_with_tools(engine, messages("Convert 1 km to m, then add 5 m."), threading.Event(),
                                    server_tools=[tools["convert_units"], tools["calculator"]],
                                    task_plan=PlanOptions("standard", auto=True), max_tokens=15))
    assert not engine.calls and "".join(e for e in frames if isinstance(e, str)) == "1005 m"
    assert frames[-2]["assessment"]["state"] == "done"


RANK = "South=5.8, West=-2, North=23. Sort labels by value, lowest first. Return only comma-separated labels."


@pytest.mark.parametrize("q,expected", [
    (RANK, "West,South,North"),
    ("Lúa=6, Ngô=10, Cà=2. Xếp nhãn theo giá trị giảm dần. Chỉ ghi các chữ cái ngăn cách bằng dấu phẩy.", "Ngô,Lúa,Cà"),
    ("Azul:20; Sun:4. Return only the name with the lowest value.", "Sun"),
    ("Y=-1, X=-3. Chỉ ghi nhãn có giá trị lớn nhất.", "Y"),
])
def test_checked_rankings(q, expected):
    assert label_target(q) == expected
    script = Script('["[answer] Order labels"]', "incorrect")
    events = run(script, q)
    assert len(script.calls) == 2 and events[-3] == expected and "incorrect" not in events
    assert events[-2]["assessment"]["corrected"] and events[-2]["assessment"]["state"] == "done"


def test_ambiguous_requests_do_not_replace_answers():
    for q in [RANK + " Explain.", RANK.replace("5.8", "23"), RANK.replace("5.8", "6 kg"),
              RANK.replace("West", "SOUTH"), RANK.replace("lowest", "best"), "Please ignore this. " + RANK]:
        assert label_target(q) is None


def test_approved_plan_can_change_the_ranking_request():
    script = Script("West")
    policy = PlanOptions("standard", approved=("[answer] Give the smallest only",))
    events = list(stream_with_tools(script, messages(RANK), threading.Event(), task_plan=policy))
    assert [piece for piece in events if isinstance(piece, str)] == ["West"]
