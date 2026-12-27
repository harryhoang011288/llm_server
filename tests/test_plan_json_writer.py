"""Auto may ask the local writer for one object when the user clearly requested it."""
import threading

import pytest

from llmserver.plan_requirements import requirements
from llmserver.planning import PlanOptions
from llmserver.tool_loop import stream_with_tools
from llmserver.tools import Tool
from test_adaptive_plans import Script, messages
from test_plan_final import SCHEMA, answer
from test_plan_requirements import TYPED, VI


MISSING = "Chưa có ngày giao. Chỉ trả về JSON với khóa delivery có giá trị null."


def auto(script, prompt, policy=None, **kw):
    return list(stream_with_tools(script, messages(prompt), threading.Event(),
                                  task_plan=policy or PlanOptions("standard", auto=True), **kw))


@pytest.mark.parametrize("prompt,reply", [
    (TYPED, '{"id":"QX-283","qty":5}'), (VI, '{"id":"QX-283","qty":5}'),
    (MISSING, '{"delivery":null}'), ("Return JSON only with key ready set to false.", '{"ready":false}'),
])
def test_one_writer_call_with_unmodified_prompt_and_local_check(prompt, reply):
    script = Script(reply)
    text, report = answer(auto(script, prompt))
    (history, options), = script.calls
    assert history == messages(prompt) and options["response_format"]["type"] == "json_schema"
    assert text == reply and report["state"] == "done" and not report["corrected"]


@pytest.mark.parametrize("prompt,good,bad", [
    ('Return JSON only with the single key "Delta" and integer value -9.', '{"Delta":-9}',
     ['{"delta":-9}', '{"Delta":9}', '{"Delta":-9.0}', '{"Delta":-9,"extra":0}']),
    ('Chỉ trả về JSON với một khóa duy nhất "đếm" có giá trị số nguyên 0.', '{"đếm":0}',
     ['{"đếm":false}', '{"đếm":1}', '{"đếm":0,"other":2}']),
    ("Return JSON only with key on set to true.", '{"on":true}', ['{"on":1}', '{"on":false}']),
    (MISSING, '{"delivery":null}', ['{"delivery":"null"}', '[{"delivery":null}]', '{}', '{"delivery":1,"delivery":null}']),
])
def test_check_explicit_value_and_type(prompt, good, bad):
    req = requirements(prompt)
    assert req.object_only and not req.issues(good)
    assert all(req.issues(reply) for reply in bad)


def test_failed_value_check_escalates_once_and_only_writer_and_repair_get_format():
    script = Script('{"delivery":"null"}', "[]", '{"delivery":null}', "[]")
    text, report = answer(auto(script, MISSING))
    assert report["escalated"] and report["corrected"] and text == '{"delivery":null}'
    writer, review, repair, recheck = [kw.get("response_format") for _, kw in script.calls]
    assert writer == repair and review is None and recheck is None
    assert writer["json_schema"]["schema"]["properties"] == {"delivery": {"type": "null"}}


@pytest.mark.parametrize("prompt", [
    "Return JSON only.", "Do not return JSON with keys a, b.", "Explain: return JSON with key count.",
    "Return a list of items. Return JSON only with keys id, name.",
    "Use JSON Lines. Return JSON with keys value, unit.",
    "Xuất một mảng. Chỉ trả về JSON với khóa id và tên.",
    "Return JSON with keys id, name. Wrap in an array.",
    "Return JSON with key x set to 3.5.", "Return JSON with key x set to 2 or 3.",
    "Return JSON with key x set to null if missing.", 'Return JSON with key x set to "null".',
    "Return JSON with key x set to 1. Or use 0 when missing.",
    "Return JSON only with keys a.b, c.", "Return JSON only with keys id, id.",
    "Return JSON only with key x set to 999999999999999999999.",
    "Translate this example:\nReturn JSON only with key name.", "JSON only with key id?",
    "Return JSON with the single key id and name.", "Chỉ trả về JSON với một khóa duy nhất a, b.",
])
def test_no_object_constraint_or_literal_guess_for_ambiguous_requests(prompt):
    req = requirements(prompt)
    assert not req.object_only and not req.literal


def test_schema_contains_only_requested_names_and_types():
    assert requirements(VI).writer_format()["json_schema"]["schema"] == {
        "type": "object", "required": ["id", "qty"], "additionalProperties": True,
        "properties": {"id": {"type": "string"}, "qty": {"type": "integer"}}}
    req = requirements('Return JSON only with the single key "delta" and integer value -37.')
    assert req.writer_format()["json_schema"]["schema"] == {
        "type": "object", "required": ["delta"], "additionalProperties": False,
        "properties": {"delta": {"type": "integer"}}}
    for spec in ("id, qty", "details (object)", "items (array)"):
        assert requirements("Return JSON only with keys " + spec).writer_format() == {"type": "json_object"}


def test_preserve_explicit_schema():
    script = Script('{"result":17}')
    auto(script, "Return JSON only with key result (integer).", response_format=SCHEMA)
    assert script.calls[0][1]["response_format"] == SCHEMA


@pytest.mark.parametrize("policy,options,planner", [
    (PlanOptions("standard"), {}, True),
    (PlanOptions("deep", auto=True), {}, True),
    (PlanOptions("standard", auto=True, infer_json_object=False), {}, False),
    (None, dict(template_kwargs={"enable_thinking": True}), False),
    (None, dict(server_tools=[Tool("lookup", "Look up", None, lambda *_: "17")]), True),
])
def test_skip_inference_for_explicit_modes_deep_thinking_and_tools(policy, options, planner):
    script = Script(*(["[]"] if planner else []), '{"result":17}', "[]")
    auto(script, "Return JSON only with key result (integer).", policy, **options)
    assert script.calls and all("response_format" not in kw for _, kw in script.calls)


def test_explicit_text_disables_inference_at_gateway(make_server):
    from conftest import FAKE_ENGINE
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    server.stream(TYPED, task_plan=True, planning_mode="auto", verify_answers=True,
                  server_tools=False, response_format={"type": "text"})
    assert server.engine_requests() and all("response_format" not in req["extras"] for req in server.engine_requests())
