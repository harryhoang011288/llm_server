"""Clock answers must use exactly the observation made by the real tool."""
from datetime import datetime, timezone
import threading

import pytest

from llmserver.builtin_tools import clock_result
from llmserver.plan_calendar import clock_date, clock_zone
from llmserver.planning import PlanOptions
from llmserver.tool_loop import stream_with_tools
from llmserver.tool_registry import ToolRegistry
from llmserver.tools import ToolContext, zone
from test_adaptive_plans import Script, messages


@pytest.mark.parametrize("name,expected", [("Pacific/Kiritimati", "2028-03-01"), ("America/Toronto", "2028-02-29")])
def test_plan_returns_the_observed_local_date_only(name, expected):
    text = f"Check the date in {name}. Give only the date as YYYY-MM-DD."
    ctx = ToolContext(user_text=text)
    seen = []

    def observe(tz=None):
        if tz is None:
            return datetime(2028, 2, 29, 12, tzinfo=timezone.utc)
        seen.append(tz)
        return datetime(2028, 2, 29, 12, tzinfo=timezone.utc).astimezone(zone(tz))

    ctx.now = observe
    script = Script()
    frames = list(stream_with_tools(script, messages(text), threading.Event(), tool_ctx=ctx,
                                    server_tools=[ToolRegistry(None, None).tools["get_datetime"]],
                                    task_plan=PlanOptions("standard", auto=True)))
    assert seen == [name] and not script.calls
    assert "".join(f for f in frames if isinstance(f, str)) == expected
    events = [e["search"] for e in frames if isinstance(e, dict) and "search" in e]
    assert events[-1]["query"] == name and expected in events[-1]["summary"]
    assert next(f["assessment"] for f in frames if isinstance(f, dict) and "assessment" in f)["state"] == "done"


def test_clock_needs_an_explicit_location_and_date_format():
    assert clock_zone("Kiểm tra ngày tại Asia/Seoul. Chỉ ghi ngày theo mẫu YYYY-MM-DD.") == "Asia/Seoul"
    for prefix in ("Check the date in UTC and Paris", "Check the date in Nowhere/Lost",
                   "Don't use the clock for UTC", "Use the clock for CET", "Check tomorrow's date in America/Lima"):
        assert not clock_zone(prefix + ". Give only the date in ISO 8601.")
    assert not clock_zone("Use the clock in Europe/Oslo. Return both the weekday and date in YYYY-MM-DD.")


def test_name_zone_and_exact_observation_must_agree():
    now = datetime(2027, 11, 7, 1, 15, tzinfo=zone("America/New_York"), fold=1)
    result = clock_result(now, "America/New_York")
    assert clock_date("America/New_York", result) == "2027-11-07"
    assert not clock_date("America/Chicago", result)
    assert not clock_date("America/New_York", result + " 2027")
    assert not clock_date("America/New_York", result.replace("-05:00", "-06:00"))
    assert not clock_date("America/New_York", "ISO 8601: 2027-11-07T11:12:13")
