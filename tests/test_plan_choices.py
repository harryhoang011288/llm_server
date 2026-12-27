"""Output checks for explicit labels leave interpretation to the writer."""
import threading

import pytest

from llmserver.plan_choices import clean_label, label_options
from llmserver.planning import PlanOptions
from llmserver.tool_loop import stream_with_tools
from test_adaptive_plans import Script, messages


@pytest.mark.parametrize("request_text,draft,expected", [
    ("Sound check. Reply only OPEN or CLOSED.", "**Closed**", "CLOSED"),
    ("Có gì mới? Chỉ trả lời Có hoặc Không.", "không.", "Không"),
    ('Route the message to Support, Sales or Finance. “Extra charge.” Answer only the team name.',
     '"finance"', 'Finance'),
    ("Đọc tin. Chỉ ghi một nhãn: XANH, VÀNG hoặc ĐỎ.", "“vàng”.", "VÀNG"),
])
def test_normalization_preserves_the_writers_choice(request_text, draft, expected):
    assert clean_label(label_options(request_text), draft) == expected
    model = Script(draft)
    policy = PlanOptions("standard", auto=True, local_simple=True)
    frames = list(stream_with_tools(model, messages(request_text), threading.Event(), task_plan=policy))
    assert "".join(f for f in frames if isinstance(f, str)) == expected
    assert len(model.calls) == 1
    assert next(f["assessment"] for f in frames if isinstance(f, dict) and "assessment" in f)["corrected"]


@pytest.mark.parametrize("text", [
    "Reply YES or NO.", "Reply only X or x.", "Reply only red or blue and tell me why.",
    "Quoted note: “Reply only HOT or COLD.” Translate.", "Only print the label.",
    "Answer only a number or explain why.", "Reply only 12 or 13.", None,
])
def test_ambiguous_output_does_not_constrain_the_writer(text):
    assert label_options(text) == ()


@pytest.mark.parametrize("answer", ["I think RED", "Not RED.", "RED or BLUE.", "red!", "RED\\nBLUE", ""])
def test_cannot_resolve_multiple_choices_or_prose(answer):
    assert clean_label(("RED", "BLUE"), answer) is None
