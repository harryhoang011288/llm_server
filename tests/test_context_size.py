"""How much the model can read: token estimates, previews, long tool results and the message when it is too much."""
import json
import threading

import pytest

from conftest import FAKE_ENGINE
from llmserver.backends import ContextOverflow, EngineError, refusal
from llmserver.extract import table_preview
from llmserver.tokens import count_tokens, cut_to
from llmserver.tool_loop import stream_with_tools
from llmserver.tools import Tool, ToolContext
from tools.benchmark_workflows import workbook

# (text, tokens the vocabulary of Qwen3.5 gives it)
SAMPLES = {
    "Vietnamese": ("Hợp đồng này được ký kết giữa hai bên vào ngày đầu tiên của tháng và có hiệu lực trong mười hai "
                   "tháng. " * 20, 482),
    "English": ("This contract is signed by both parties on the first day of the month and stays valid for one year. "
                * 20, 421),
    "amounts": ("\n".join(f"SP{i}\t{i * 7919 % 9000 + 1000}.000\t{i * 104729 % 900000 + 100000}" for i in range(100)),
                1989),
    "statement": ("\n".join(f"{i % 28 + 1:02}/03/2026  0123456{i * 7919 % 9000 + 1000}  CK tien hang  "
                            f"{i * 7919 % 900 + 100}.000.000" for i in range(60)), 2459),
    "Chinese": ("本合同由双方在每月第一天签署，有效期为十二个月。" * 20, 240),
    "code": ('def total(rows):\n    return sum(row["amount"] for row in rows if row["paid"])\n' * 20, 440),
}


@pytest.mark.parametrize("kind", SAMPLES)
def test_estimate_is_close(kind):
    text, tokens = SAMPLES[kind]
    assert 0.85 * tokens <= count_tokens(text) <= 1.2 * tokens


def test_estimate_of_odd_text():
    assert count_tokens("") == 1
    assert count_tokens("\ud800 1") >= 1  # half an emoji
    for size in (200, 500):
        short = cut_to("START " + "25.000 " * 2000 + "END", size)
        assert count_tokens(short) <= size + 30 and short.startswith("START") and short.endswith("END")
    assert cut_to("short", 50) == "short"


def table(rows, columns, name="Data"):
    head = "\t".join(["Code", *(f"Month {c + 1}" for c in range(columns))])
    return f"## Sheet: {name}\n" + "\n".join(
        [head, *("\t".join([f"SP{r}", *(str(1_000_000 + 7919 * r * c % 8_999_999) for c in range(columns))])
                 for r in range(rows))])


@pytest.mark.parametrize("text", [
    table(45, 40), table(2000, 31), table(30, 500), table(5, 3) + "\n\n" + table(3000, 12, "Big"),
    "\n\n".join(table(300, 20, f"M{i}") for i in range(12)), "## Sheet: Notes\nText\n" + "word " * 60000])
def test_preview_has_a_size_limit(text):
    preview = table_preview("report.xlsx", text)
    assert count_tokens(preview) < 5000
    assert "The whole file is attached: use the analyze_table tool" in preview
    assert preview.count("## Sheet: ") == text.count("## Sheet: ")  # every sheet with its column names
    if "Code" in text:
        assert preview.count("Code\tMonth 1") == text.count("Code\tMonth 1") and "SP0\t" in preview


def test_small_tables_stay_whole():
    assert not table_preview("a.xlsx", table(20, 5))
    both = table_preview("a.xlsx", table(8, 3, "Small") + "\n\n" + table(400, 12, "Big"))
    assert "SP7\t" in both.split("## Sheet: Big")[0] and "more rows" not in both.split("## Sheet: Big")[0]


def test_uploads_are_counted_by_the_engine(make_server):
    text = "第一天签署" * 300
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    got = s.post("/v1/files/extract", files={"file": ("a.txt", text.encode())}).json()
    assert got["tokens_estimate"] == len(text) / 4  # what the fake engine says
    s = make_server("--model", "echo")
    got = s.post("/v1/files/extract", files={"file": ("a.txt", text.encode())}).json()
    assert got["tokens_estimate"] == count_tokens(text) == 901
    wide = workbook({"Data": [[f"Month {c}" for c in range(40)]] + [[1_234_567 + c for c in range(40)]] * 48})
    got = s.post("/v1/files/extract", files={"file": ("wide.xlsx", wide)}, data={"keep": "true"}).json()
    assert got["preview_tokens"] == count_tokens(got["preview"]) < 5000 < got["tokens_estimate"]


def test_too_long_for_the_model(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--ctx", "4096")
    user = s.post("/api/users", json={"username": "reader", "password": "reader-test-123",
                  "limits": {"tokens_per_day": 60000}}).json()
    key = s.post("/api/keys", json={"name": "reader", "user": user["id"]}).json()["key"]
    long = "word " * 4000
    says = "This is too long for the model: 5,000 tokens, and it can read 4,096 at once."
    with s.remote(headers={"X-API-Key": key}) as c:
        reply = s.chat(long, client=c)
        assert reply.status_code == 400 and reply.json()["error"]["message"].startswith(says)
        assert reply.json()["error"]["code"] == "context_length_exceeded"
        _, events = s.stream(long, client=c)
        assert events[-1]["error"] == reply.json()["error"]
        body = {"messages": [{"role": "user", "content": long}], "stream": False}
        reply = c.post("/api/chat", json=body)
        assert reply.status_code == 400 and reply.json()["error"].startswith(says)
        today = c.get("/api/me").json()["usage_today"]
        assert not today["tokens"] and not today["messages"]  # the engine did nothing
        assert s.chat(client=c).is_success


def test_daily_limit_counts_tokens(make_server):
    """A long question in Vietnamese has far fewer tokens than bytes."""
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    user = s.post("/api/users", json={"username": "reader", "password": "reader-test-123",
                  "limits": {"tokens_per_day": 10000}}).json()
    key = s.post("/api/keys", json={"name": "reader", "user": user["id"]}).json()["key"]
    text = SAMPLES["Vietnamese"][0] * 10
    assert len(text.encode()) > 25000 and count_tokens(text) < 6000
    with s.remote(headers={"X-API-Key": key}) as c:
        assert s.chat(text, client=c, max_tokens=500).is_success
        assert s.chat(text * 3, client=c, max_tokens=500).status_code == 429


def test_refusals():
    body = {"error": {"code": 400, "message": "Failed to load image", "type": "invalid_request_error"}}
    error = refusal(400, json.dumps(body))
    assert str(error) == "engine error 400: Failed to load image" and not isinstance(error, ContextOverflow)
    for text in ("<html>Bad gateway</html>", "", "[]", '{"error": "busy"}', '{"error": {"code": 1}}'):
        assert type(refusal(502, text)) is EngineError and str(refusal(502, text)).startswith("engine error 502")


class SmallEngine:
    """Reads at most `ctx` tokens at once."""
    name, vision, ctx = "small", False, 2000

    def __init__(self, *calls):
        self.calls, self.seen = list(calls), []

    def stream(self, messages, cancel, tools=None, **opts):
        tokens = sum(count_tokens(m.get("content") or "") for m in messages)
        if tokens > self.ctx:
            raise ContextOverflow(400, tokens, self.ctx)
        self.seen.append(messages)
        if self.calls:
            yield {"tool_calls": [{"id": f"c{i}", "function": {"name": name, "arguments": "{}"}}
                                  for i, name in enumerate(self.calls.pop(0))]}
        else:
            yield "It says so."


def tool(name, text):
    return Tool(name, "Reads something", {"type": "object", "properties": {}}, lambda args, ctx: text,
                max_output=20000)


def ask(engine, tools, messages=({"role": "user", "content": "What does it say?"},)):
    return "".join(p for p in stream_with_tools(engine, list(messages), threading.Event(), server_tools=tools,
                                                tool_ctx=ToolContext()) if isinstance(p, str))


def test_long_tool_results_are_shortened():
    long, short = "START " + "25.000 " * 1500 + "END", "Only 17 rows. " * 5
    engine = SmallEngine(["long", "short"])
    assert ask(engine, [tool("long", long), tool("short", short)]).endswith("It says so.")
    results = [m["content"] for m in engine.seen[-1] if m["role"] == "tool"]
    assert short.strip() in results[1] and "left out" not in results[1]
    assert "START" in results[0] and "END" in results[0] and "left out" in results[0]
    assert count_tokens(results[0]) > 500  # half of what fits, as another result follows


def test_the_apps_own_messages_are_never_shortened():
    engine = SmallEngine()
    with pytest.raises(ContextOverflow):
        ask(engine, [tool("other", "")], [{"role": "user", "content": "25.000 " * 1500}])
    history = [{"role": "user", "content": "Read it"},
               {"role": "assistant", "content": None, "tool_calls": [
                   {"id": "app", "type": "function", "function": {"name": "read", "arguments": "{}"}}]},
               {"role": "tool", "tool_call_id": "app", "content": "25.000 " * 1500}]
    with pytest.raises(ContextOverflow):
        ask(engine, [tool("other", "")], history)
    assert not engine.seen
