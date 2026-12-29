"""Continuation is part of one planned reply, including its review and token budget."""
import json
import threading

import pytest

from llmserver.planning import PlanOptions, choose_mode
from llmserver.quota import QuotaExceeded
from llmserver.tool_loop import stream_with_tools
from llmserver.tools import Tool
from test_adaptive_plans import call, messages


PLAN = ("stop", '["[answer] Explain the deployment process"]')
QUESTION = "Explain the deployment process."
FIRST = "Start with a copy of the current configuration"
NEXT = {"stage": "continuing", "continuation": 1}
LONG = (FIRST, ". Back up the database", ". Check available disk space", ". Validate the release package",
        ". Deploy to the staging environment", ". Run the smoke tests", ". Switch over to production.")


class Segments:
    """One (finish reason, *deltas) entry per backend invocation."""
    ctx = 16384

    def __init__(self, *replies):
        self.replies = replies
        self.calls = []

    def stream(self, history, cancel, **options):
        reason, *pieces = self.replies[len(self.calls)]
        self.calls.append((history, options))
        yield from pieces
        used = options["max_tokens"] if reason == "length" else 4
        yield {"finish_reason": reason, "usage": {"prompt_tokens": 10, "completion_tokens": used,
                                                 "total_tokens": 10 + used}}


def generate(backend, prompt=QUESTION, mode="standard", cancel=None, tokens=None, **opts):
    return stream_with_tools(backend, messages(prompt), cancel or threading.Event(),
                             task_plan=PlanOptions(mode, tokens=tokens), max_tokens=128, **opts)


def text(events):
    return "".join(e for e in events if isinstance(e, str))


@pytest.mark.parametrize("request_text, expected", [
    ("Write a 1,000-word story.", "standard"), ("Viết bài 1200 từ.", "standard"),
    ("Write a detailed guide to chess.", "standard"), ("Write a story in 3 chapters.", "standard"),
    ("Reply in 2 words.", "fast"), ("Dịch 5 từ.", "fast"),
])
def test_auto_recognizes_long_writing_requests(request_text, expected):
    assert choose_mode(messages(request_text), "auto") == expected
    assert choose_mode(messages(request_text), "fast") == "fast"


def test_echoed_boundary_is_removed_but_formatting_survives_without_verification():
    backend = Segments(PLAN, ("length", FIRST), ("stop", "<think>omit</think>", FIRST[-30:], "\n    backup()"))
    events = list(stream_with_tools(backend, messages(QUESTION), threading.Event(),
                                    task_plan=PlanOptions("standard", verify=False), max_tokens=128))
    assert text(events) == FIRST + "\n    backup()"
    assert events[-1]["finish_reason"] == "stop"
    assert not any("assessment" in e for e in events if isinstance(e, dict))


@pytest.mark.parametrize("reply", [
    ("stop", FIRST), ("length", ""), ("stop", "<think>unfinished"), ("error", "invalid"),
    ("stop", "invalid", {"tool_calls": [{"id": "no"}]}),
])
def test_no_progress_or_invalid_segment_keeps_original_partial_answer(reply):
    backend = Segments(PLAN, ("length", FIRST), reply)
    events = list(generate(backend))
    assert text(events) == FIRST and events[-1]["finish_reason"] == "length"
    assert len(backend.calls) == 3 and events[-1]["usage"]["completion_tokens"] > 132


@pytest.mark.parametrize("failure", [TimeoutError, QuotaExceeded])
def test_interrupted_segment_keeps_previous_answer(failure):
    class Interrupted(Segments):
        def stream(self, history, cancel, **options):
            if history[-1]["role"] == "assistant":
                yield "not confirmed"
                raise failure("interrupted")
            yield from super().stream(history, cancel, **options)

    events = list(generate(Interrupted(PLAN, ("length", FIRST))))
    assert text(events) == FIRST and events[-1]["finish_reason"] == "length"


def test_context_can_shrink_or_block_an_extension():
    backend = Segments(PLAN, ("length", FIRST), ("stop", "."))
    backend.ctx = 10 + 128 + 64 + 17
    assert list(generate(backend))[-1]["finish_reason"] == "stop"
    assert backend.calls[-1][1]["max_tokens"] == 17
    backend = Segments(PLAN, ("length", FIRST))
    backend.ctx = 10 + 128 + 64
    events = list(generate(backend))
    assert NEXT not in events and events[-1]["finish_reason"] == "length"


def test_short_replay_is_not_a_complete_answer():
    backend = Segments(PLAN, ("length", "Hello"), ("stop", "Hello"))
    events = list(generate(backend))
    assert text(events) == "Hello" and events[-1]["finish_reason"] == "length"


def test_discarded_thinking_does_not_fill_the_next_context():
    backend = Segments(PLAN, ("length", "<think>notes</think>"), ("stop", "A fresh answer."))
    backend.ctx = 10 + 128 + 64
    events = list(generate(backend))
    assert NEXT in events and events[-1]["finish_reason"] == "stop"
    assert text(events).endswith("A fresh answer.")


def test_native_response_grammar_is_not_restarted_mid_json():
    backend = Segments(PLAN, ("length", '{"partial":'))
    events = list(generate(backend, response_format={"type": "json_object"}))
    assert NEXT not in events and events[-1]["finish_reason"] == "length"


def test_streamed_segments_have_one_plan_one_assessment_and_one_usage_total():
    backend = Segments(PLAN, ("length", FIRST), ("length", ". Then test the rollback procedure"),
                       ("stop", " before deploying."))
    stream = generate(backend)
    assert "plan" in next(stream)
    assert next(stream) == FIRST
    assert next(stream) == NEXT
    assert len(backend.calls) == 2
    rest = list(stream)
    assert FIRST + text(rest) == FIRST + ". Then test the rollback procedure before deploying."
    assert [e["continuation"] for e in rest if isinstance(e, dict) and "continuation" in e] == [2]
    assert not any("plan" in e for e in rest if isinstance(e, dict))
    assert [e["assessment"]["state"] for e in rest if isinstance(e, dict) and "assessment" in e] == ["done"]
    assert [e["finish_reason"] for e in rest if isinstance(e, dict) and "finish_reason" in e] == ["stop"]
    assert rest[-1]["usage"] == {"prompt_tokens": 40, "completion_tokens": 264, "total_tokens": 304}
    assert all(0 < opts["max_tokens"] <= 128 for _, opts in backend.calls[1:])


@pytest.mark.parametrize("content", ["", "First, ", [{"type": "text", "text": "First, "}]])
def test_prefill_grows_in_one_assistant_message_without_replaying_it(content):
    prefill = "First, " if content else ""
    history = [*messages(QUESTION), {"role": "assistant", "content": content, "name": "helper"}]
    first, more = "back up the database", ". Test the backup"
    backend = Segments(("length", "<think>private</think>", first),
                       ("length", prefill + first + more), ("stop", "."))
    events = list(stream_with_tools(backend, history, threading.Event(), max_tokens=32,
                                    task_plan=PlanOptions("standard", local_review=True)))
    assert len(backend.calls) == 3
    for (prompt, options), delta in zip(backend.calls[1:], [first, first + more]):
        assert prompt == [*messages(QUESTION), {"role": "assistant", "content": prefill + delta, "name": "helper"}]
        assert not options["template_kwargs"]["enable_thinking"]
    assert history[-1]["content"] == content
    assert text(events).split("</think>")[-1] == first + more + "."
    assert sum(isinstance(e, dict) and "assessment" in e for e in events) == 1
    assert events[-1]["finish_reason"] == "stop" and events[-1]["usage"]["completion_tokens"] == 68


@pytest.mark.parametrize("tail", [
    {"content": "pending", "tool_calls": call("lookup")["tool_calls"]},
    {"content": [{"type": "image_url", "image_url": {"url": "image"}}]},
    {"content": "<think>private"},
])
def test_non_text_assistant_tail_is_not_rewritten_as_a_prefill(tail):
    backend = Segments(("length", FIRST))
    events = list(stream_with_tools(backend, [*messages(QUESTION), dict(role="assistant", **tail)],
                                    threading.Event(), task_plan=PlanOptions("standard", local_review=True), max_tokens=16))
    assert len(backend.calls) == 1 and text(events) == FIRST and events[-1]["finish_reason"] == "length"


def test_deep_holds_both_parts_and_audits_the_complete_visible_answer_once():
    first = "- Prepare a backup."
    second = "\n- Test the rollback procedure."
    backend = Segments(PLAN, ("length", "<think>", "private note", "</think>", first),
                       ("stop", second), ("stop", "[]"))
    events = list(generate(backend, "Explain deployment in 2 bullets.", mode="deep",
                           template_kwargs={"enable_thinking": True}))
    assert len(backend.calls) == 4
    prefix, options = backend.calls[2]
    assert prefix[-1] == {"role": "assistant", "content": first}
    assert options["template_kwargs"]["enable_thinking"] is False
    assert "private note" not in str(backend.calls[2:])
    review = json.loads(backend.calls[3][0][-1]["content"])
    assert review["answer"] == first + second
    assert events.count({"stage": "checking"}) == 1
    report = next(e["assessment"] for e in events if isinstance(e, dict) and "assessment" in e)
    assert report["state"] == "done" and not report["attempted"]
    checked = events.index({"stage": "checking"})
    assert events.index(NEXT) < checked and not text(events[:checked])
    assert text(events).rsplit("</think>", 1)[-1] == first + second
    assert events[-1]["usage"]["completion_tokens"] == 140


def test_thinking_used_the_first_segment_retry_the_writer_without_a_prefix():
    backend = Segments(PLAN, ("length", "<think>", "private note", "</think>"),
                       ("stop", "Prepare a backup before deploying."), ("stop", "[]"))
    events = list(generate(backend, mode="deep", template_kwargs={"enable_thinking": True}))
    assert NEXT in events and len(backend.calls) == 4
    original, initial_opts = backend.calls[1]
    retry, retry_opts = backend.calls[2]
    assert original == retry == messages(QUESTION)
    assert initial_opts["template_kwargs"]["enable_thinking"] is True
    assert retry_opts["template_kwargs"]["enable_thinking"] is False
    assert "private note" not in str(backend.calls[2:])
    assert text(events).rsplit("</think>", 1)[-1] == "Prepare a backup before deploying."
    assert events[-1]["finish_reason"] == "stop" and events[-1]["usage"]["completion_tokens"] == 140


def test_continuing_a_file_reply_never_repeats_a_write_or_offers_tools():
    writes = []

    def save(args, context):
        writes.append(args)
        context.made.append({"name": "deployment.docx", "url": "/api/files/test"})
        return "Saved deployment.docx"

    tool = Tool("make_file", "Make a file", None, save)
    plan = ("stop", '["[make_file] Create the document", "[answer] Describe the file"]')
    backend = Segments(plan, ("tool_calls", call("make_file")), ("length", "The document contains a checklist"),
                       ("stop", " for the release team."))
    events = list(generate(backend, "Create a DOCX and describe its contents.", server_tools=[tool],
                           web=True, tool_choice="auto", parallel_tool_calls=True))
    assert len(writes) == 1 and len(backend.calls) == 4
    assert sum(1 for e in events if isinstance(e, dict) and e.get("search", {}).get("status") == "done") == 1
    assert NEXT in events and text(events) == "The document contains a checklist for the release team."
    history, options = backend.calls[-1]
    assert history[-1]["role"] == "assistant"
    assert not {"tools", "tool_choice", "parallel_tool_calls"}.intersection(options)
    assert events[-1]["finish_reason"] == "stop"


def test_cancel_at_continuation_prevents_another_generation_or_review():
    cancel = threading.Event()
    backend = Segments(PLAN, ("length", FIRST))
    stream = generate(backend, mode="deep", cancel=cancel)
    for event in stream:
        if event == NEXT:
            cancel.set()
            break
    assert cancel.is_set()
    assert not list(stream) and len(backend.calls) == 2


@pytest.mark.parametrize("remainder", [0, 96])
def test_token_limit_is_shared_with_the_planner_and_every_segment(remainder):
    limit = 4 + 128 + remainder
    backend = Segments(PLAN, ("length", FIRST), ("length", ". Test on a separate machine"))
    events = list(generate(backend, tokens=limit))
    assert len(backend.calls) == (3 if remainder else 2)
    if remainder:
        assert backend.calls[2][1]["max_tokens"] == remainder
    assert events[-2] == {"stage": "budget", "limit": "tokens"}
    assert events[-1]["finish_reason"] == "length"
    assert events[-1]["usage"]["completion_tokens"] == limit
    assert not any("assessment" in e for e in events if isinstance(e, dict))


def long_reply():
    return Segments(PLAN, *(("length", part) for part in LONG[:-1]), ("stop", LONG[-1]))


def test_default_continues_past_three_until_the_writer_stops():
    backend = long_reply()
    events = list(generate(backend))
    assert PlanOptions("standard").continuations is None
    assert len(backend.calls) == len(LONG) + 1
    assert text(events) == "".join(LONG)
    assert [e["continuation"] for e in events if isinstance(e, dict) and "continuation" in e] == list(range(1, len(LONG)))
    assert [e["assessment"]["state"] for e in events if isinstance(e, dict) and "assessment" in e] == ["done"]
    assert events[-1]["finish_reason"] == "stop"
    assert events[-1]["usage"]["completion_tokens"] == 4 + 128 * (len(LONG) - 1) + 4


def test_many_small_segments_and_end_token_at_a_boundary():
    class EndToken(Segments):
        def stream(self, history, cancel, **options):
            if len(self.calls) == 66:  # planner, then 65 text segments
                self.calls.append((history, options))
                yield {"finish_reason": "stop", "usage": {"completion_tokens": 1}}
                return
            yield from super().stream(history, cancel, **options)

    parts = [f"Item {i}. " for i in range(65)]
    backend = EndToken(PLAN, *(("length", part) for part in parts))
    events = list(generate(backend))
    assert text(events) == "".join(parts)
    assert [e["continuation"] for e in events if isinstance(e, dict) and "continuation" in e] == list(range(1, 66))
    assert events[-1]["finish_reason"] == "stop"
    assert events[-1]["usage"]["completion_tokens"] == 4 + len(parts) * 128 + 1
    assert sum(isinstance(e, dict) and "assessment" in e for e in events) == 1


def test_stop_a_stalled_short_answer_before_another_call():
    stalled = "The office opens on Monday at eight. " * 15
    backend = Segments(PLAN, ("length", stalled))
    events = list(generate(backend, "When does the office open?"))
    assert len(backend.calls) == 2 and NEXT not in events
    assert text(events) == stalled and events[-1]["finish_reason"] == "length"
    assert not any("assessment" in event for event in events if isinstance(event, dict))


def test_nonidentical_segments_stop_on_repeated_prose_without_losing_usage():
    first = "Các loại trái cây gồm cam, táo, lê và nhiều loại khác. "
    suffix = "".join("cam vàng " + "vàng " * size + "nhạt, " for size in range(4, 23))
    backend = Segments(PLAN, ("length", first), ("length", suffix))
    events = list(generate(backend, "Viết về trái cây. Các mục: Giá, Nguồn gốc."))
    assert text(events) == first + suffix and events.count(NEXT) == 1
    assert events[-1]["finish_reason"] == "length"
    assert events[-1]["usage"]["completion_tokens"] == 260


@pytest.mark.parametrize("question", ["Write a 1,200-word guide.", "Repeat this sentence 40 times.",
                                       "Dịch nguyên văn bài viết.", "Return a CSV table."])
def test_intentional_repetition_keeps_the_original_allowance(question):
    repeated = "Morning journeys leave at seven. " * 24
    backend = Segments(PLAN, ("length", repeated), ("stop", "Evening journeys leave at eight."))
    events = list(generate(backend, question))
    assert NEXT in events and text(events).endswith("eight.")
    assert events[-1]["finish_reason"] == "stop"


def test_repeated_lines_with_new_values_can_continue():
    detail = "The park is open every day from 9 to 5. " * 12 + "On Friday it closes at 8"
    backend = Segments(PLAN, ("length", detail), ("stop", " pm."))
    events = list(generate(backend, "What are the hours?"))
    assert NEXT in events and text(events) == detail + " pm."


@pytest.mark.parametrize("cycle", [(" wait",), (" go", " back"), (" a", " b", " c", " d")])
def test_repeating_short_segments_stop_without_claiming_completion(cycle):
    parts = cycle * 3
    backend = Segments(PLAN, ("length", FIRST), *(("length", part) for part in parts))
    events = list(generate(backend))
    assert len(backend.calls) == 2 + len(parts)
    assert text(events) == FIRST + "".join(parts[:-1])
    assert events[-1]["finish_reason"] == "length"
    assert not any("assessment" in e for e in events if isinstance(e, dict))


def test_missing_context_size_still_bounds_an_unfinished_answer():
    backend = Segments(PLAN, ("length", "x" * 65536))
    backend.ctx = None
    events = list(generate(backend))
    assert NEXT not in events and events[-1]["finish_reason"] == "length"


@pytest.mark.parametrize("cap", [0, 1, 3, 5, 6, 12])
def test_explicit_cap_limits_extra_calls_only(cap):
    backend = long_reply()
    events = list(stream_with_tools(backend, messages(QUESTION), threading.Event(),
                                    task_plan=PlanOptions("standard", continuations=cap), max_tokens=128))
    written = LONG[:cap + 1]
    assert len(backend.calls) == 1 + len(written)
    assert text(events) == "".join(written)
    assert events[-1]["finish_reason"] == ("stop" if written == LONG else "length")
    if written != LONG:
        assert not any("assessment" in e for e in events if isinstance(e, dict))


def test_cancellation_after_four_extensions_stops_before_the_next_call():
    backend = long_reply()
    cancel = threading.Event()
    stream = generate(backend, cancel=cancel)
    seen = []
    for event in stream:
        if isinstance(event, dict) and event.get("continuation") == 5:
            cancel.set()
            break
        seen.append(event)
    assert cancel.is_set() and not list(stream)
    assert len(backend.calls) == 6 and text(seen) == "".join(LONG[:5])


def test_shared_budget_clips_the_fifth_extension():
    backend = long_reply()
    limit = 4 + 5 * 128 + 73
    events = list(generate(backend, tokens=limit))
    assert len(backend.calls) == 7 and backend.calls[-1][1]["max_tokens"] == 73
    assert text(events) == "".join(LONG[:6])
    assert events[-2] == {"stage": "budget", "limit": "tokens"}
    assert events[-1]["usage"]["completion_tokens"] == limit
    assert events[-1]["finish_reason"] == "length"


def test_unplanned_length_is_returned_unchanged():
    backend = Segments(("length", FIRST))
    events = list(stream_with_tools(backend, messages(QUESTION), threading.Event(), max_tokens=128))
    assert len(backend.calls) == 1
    assert events[0] == FIRST and len(events) == 2 and events[1]["finish_reason"] == "length"


def test_http_planned_continuation_and_opt_out(make_server):
    s = make_server("--model", "echo")
    prompt = "one two three four five six seven eight nine ten"
    opts = dict(task_plan=True, planning_mode="standard", verify_answers=True, max_tokens=10)
    prefix = "You said: one two three four five six seven eight"
    answer, events = s.stream(prompt, **opts)
    assert answer == prefix + "... and that is the rest of the echo."
    assert [e["continuation"] for e in events if e.get("stage") == "continuing"] == [1]
    assert [c["finish_reason"] for e in events for c in e["choices"] if c.get("finish_reason")] == ["stop"]
    short, events = s.stream(prompt, plan_continuations=0, **opts)
    assert short == prefix and not any(e.get("stage") == "continuing" for e in events)
    assert [c["finish_reason"] for e in events for c in e["choices"] if c.get("finish_reason")] == ["length"]
    extended, events = s.stream(prompt, plan_continuations=12, **opts)
    assert extended == answer
    assert [e["continuation"] for e in events if e.get("stage") == "continuing"] == [1]
    for invalid in (-1, True, "2", 1.5):
        assert s.chat(prompt, stream=True, plan_continuations=invalid, **opts).status_code == 422


def test_durable_continuation_saves_one_complete_answer(make_server):
    from test_app_runs import frames, wait_for_result
    s = make_server("--model", "echo")
    url = "/app/v1/conversations/continued"
    data = dict(message="one two three four five six seven eight nine ten", task_plan=True,
                planning_mode="standard", verify_answers=True, max_tokens=10)
    rid = s.post(url + "/runs", json=data).raise_for_status().json()["run_id"]
    assert wait_for_result(s, rid)["status"] == "completed"
    events = frames(s.get(f"/app/v1/runs/{rid}/events"))
    assert [e["continuation"] for e in events if e.get("stage") == "continuing"] == [1]
    assert [e["finish_reason"] for e in events if e["type"] == "answer.finished"] == ["stop"]
    assert events[-1]["type"] == "run.completed"
    saved = s.get(url).raise_for_status().json()["messages"]
    assert [m["role"] for m in saved] == ["user", "assistant"]
    assert saved[-1]["finish"] == "stop"
    assert saved[-1]["answer"] == "You said: one two three four five six seven eight... and that is the rest of the echo."
    assert "".join(e["text"] for e in events if e["type"] == "text.delta") == saved[-1]["answer"]


def bounded(model, text, **overrides):
    policy = PlanOptions("standard", auto=True, local_simple=True, **overrides)
    return list(stream_with_tools(model, messages(text), threading.Event(), task_plan=policy, max_tokens=256))


@pytest.mark.parametrize("question,value,cap", [
    ("Approval needed. Reply only PASS or FAIL.", "FAIL", 32),
    ("Yêu cầu mới. Chỉ trả lời NHẬN hoặc TỪ CHỐI.", "NHẬN", 32),
    ("How many are present? Return only the count.", "8", 48),
    ("Lớp vừa trả hai vé. Chỉ ghi số vé lớp còn giữ.", "3", 48),
])
def test_small_answer_retries_once_without_extending_a_partial_prefix(question, value, cap):
    model = Segments(("length", "Repeated garbage " * 40), ("stop", value))
    events = bounded(model, question)
    assert text(events) == value and NEXT not in events
    assert [kw["max_tokens"] for _, kw in model.calls] == [cap, cap]
    assert all("tools" not in kw for _, kw in model.calls)
    assert question in model.calls[-1][0][-1]["content"]
    assert "Repeated garbage" not in str(model.calls[-1][0])
    assert next(f["assessment"] for f in events if isinstance(f, dict) and "assessment" in f)["corrected"]
    assert events[-1]["usage"]["completion_tokens"] == cap + 4


@pytest.mark.parametrize("reason", ["length", "stop"])
def test_a_second_bad_attempt_cannot_extend_or_mask_the_first_failure(reason):
    model = Segments((reason, "The decision is not clear"), ("stop", "I cannot decide"))
    events = bounded(model, "Is this valid? Reply only YES or NO.")
    assert text(events) == "The decision is not clear" and len(model.calls) == 2
    assert events[-1]["finish_reason"] == reason
    assert not any(f.get("assessment", {}).get("state") == "done" for f in events if isinstance(f, dict))


def test_label_budget_does_not_override_caller_continuations():
    model = Segments(("length", "YE"), ("stop", "S"))
    events = bounded(model, "Is this valid? Reply only YES or NO.", continuations=2)
    assert text(events) == "YES" and NEXT in events
    assert [kw["max_tokens"] for _, kw in model.calls] == [256, 256]


def test_duplicate_top_level_json_stops_without_reporting_completion():
    model = Segments(PLAN, ("length", '{"status":"pending"}\n{"status":"pending"}'))
    events = list(generate(model, "Give only JSON with key status."))
    assert NEXT not in events and events[-1]["finish_reason"] == "length"


@pytest.mark.parametrize("question,body", [
    ("Give only JSON, an array.", '[{"x":1},{"x":1},'),
    ("Write JSON only, one object per line.", '{"x":1}{"x":1}'),
    ("Write a 900 word article. Give only JSON.", '{"x":1}{"x":1}'),
    ("Give an example of repeated values.", '[1,2][1,2]'),
])
def test_boundaries_inside_arrays_or_long_tasks_do_not_end_continuation(question, body):
    from llmserver.plan_continuation import _restarted_json
    assert not _restarted_json(question, body)


def test_word_target_already_exceeded_and_only_list_indices_advance():
    from llmserver.plan_continuation import _numbered_loop
    block = "Monitor the pressure before leaving the station. " * 6
    numbered = "".join(f"{i}. {block}\n" for i in range(8)) + "8. Monitor"
    assert _numbered_loop("Write a 200-word report.", numbered)
    assert not _numbered_loop("Write a 900-word report.", numbered)
    assert not _numbered_loop("Repeat the text to make a 200-word report.", numbered)
    assert not _numbered_loop("Write a 200-word report.", numbered + " the signals")
    assert not _numbered_loop("Write a 200-word report.", numbered.replace("6. Monitor", "6. Track"))
    model = Segments(PLAN, ("length", numbered))
    frames = list(generate(model, "Write a 200-word report."))
    assert frames[-1]["finish_reason"] == "length" and NEXT not in frames and text(frames) == numbered
