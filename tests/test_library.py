"""Whole documents of the knowledge base in a chat: read_document, and exact figures from its spreadsheets."""
import io
import json
import threading

import pytest
from openpyxl import Workbook

from conftest import FAKE_ENGINE
from llmserver import library, lookups, state
from llmserver.backends import ContextOverflow
from llmserver.grounding import evidence_budget
from llmserver.knowledge import KnowledgeBase
from llmserver.library import Library, flowing, portions
from llmserver.tokens import count_tokens
from llmserver.chat_tools import lookup_name
from llmserver.tool_loop import stream_with_tools
from llmserver.tool_registry import ToolRegistry
from llmserver.tools import ToolContext
from test_search_models_kb import upload, wait_indexed

CONTRACT = "\n".join(f"Điều {n}. Khoản số {n}\n\nBên B trả {n}00 đồng trong vòng {n} ngày, theo biên bản mà hai bên cùng ký. " + "Mỗi bên giữ một bản. " * 25 + "\n"
                     for n in range(1, 9))


def sheet(*rows):
    book, out = Workbook(), io.BytesIO()
    for row in rows:
        book.active.append(row)
    book.save(out)
    return out.getvalue()


@pytest.fixture(scope="module")
def kb(tmp_path_factory):
    kb = KnowledgeBase(tmp_path_factory.mktemp("kb"), None)
    for name in ("Kho", "Riêng"):
        kb.create_collection(name)
    kb.add_file("Kho", "Hợp đồng 128.txt", CONTRACT.encode())
    kb.add_file("Kho", "Bảng giá.xlsx", sheet(["Mã hàng", "Giá đại lý", "Kho"], *([f"SP{n}", n * 1000, "Huế" if n % 3 else "Vinh"] for n in range(1, 201))))
    kb.add_file("Kho", "Nội quy.md", "# Giờ làm\n\nKho mở cửa lúc 7 giờ.\n\n# Nghỉ phép\n\nMỗi năm 12 ngày.".encode())
    kb.add_file("Riêng", "Lương.txt", "Lương của giám đốc là 90 triệu.".encode())
    kb.queue.join()
    assert all(d["status"] == "ready" for d in kb.docs())
    yield kb
    kb.db.close()


class Model:
    """Calls the given tools, one a round, then answers. Keeps what it was asked."""
    name, ctx, ends = "qwen-9b.gguf", 16384, "stop"

    def __init__(self, *calls, ctx=16384, notes="Ghi chú."):
        self.calls, self.ctx, self.notes, self.rounds, self.read = list(calls), ctx, notes, [], []

    def stream(self, messages, cancel, tools=None, **opts):
        if str(messages[0].get("content")).startswith("Part "):   # makes notes on a part of a long document
            self.read.append((messages, opts))
            yield self.notes(len(self.read)) if callable(self.notes) else self.notes
            yield {"finish_reason": self.ends, "usage": {"prompt_tokens": 1000, "completion_tokens": 5, "total_tokens": 1005}}
            return
        self.rounds.append(({t["function"]["name"]: t["function"] for t in tools or []}, messages))
        if self.calls:
            name, args = self.calls.pop(0)
            yield {"tool_calls": [{"id": "a", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}
        else:
            yield "Xong [1]."
        yield {"finish_reason": "stop", "usage": {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11}}


def ask(kb, monkeypatch, model, text="Tóm tắt hợp đồng 128", collections=("Kho",), **kw):
    monkeypatch.setattr(state, "KB", kb)
    monkeypatch.setattr(state, "TOOLS", ToolRegistry(None, None))
    ctx = kw.pop("tool_ctx", None) or ToolContext(user_text=text)
    out = list(stream_with_tools(model, [{"role": "user", "content": text}], threading.Event(), kb_collections=list(collections),
                                 tool_ctx=ctx, max_tokens=kw.pop("max_tokens", 1000), **kw))
    results = [m["content"] for m in model.rounds[-1][1] if m["role"] == "tool"]
    return results, [p["search"] for p in out if isinstance(p, dict) and "search" in p], out[-1]


def test_what_a_chat_is_offered(kb, monkeypatch):
    model = Model()
    ask(kb, monkeypatch, model)
    tools = model.rounds[0][0]
    assert list(tools) == ["search_documents", "read_document", "analyze_table"]
    assert tools["read_document"]["parameters"]["properties"]["document"]["enum"] == ["Bảng giá.xlsx", "Hợp đồng 128.txt", "Nội quy.md"]
    table = tools["analyze_table"]
    assert "Bảng giá.xlsx: Mã hàng, Giá đại lý, Kho." in table["description"] and "Lương" not in json.dumps(tools, ensure_ascii=False)
    assert table["parameters"]["properties"]["file"]["enum"] == ["Bảng giá.xlsx"] and "file" in table["parameters"]["required"]
    assert "range" not in table["parameters"]["properties"] and "call read_document" in model.rounds[0][1][0]["content"]
    # A table attached to the chat comes first.
    model = Model()
    ask(kb, monkeypatch, model, text='<file name="Mine.csv">a,b\n1,2</file>\nSum b')
    assert list(model.rounds[0][0]) == ["search_documents", "read_document"]
    # An app's own function with that name stays the app's.
    model = Model()
    ask(kb, monkeypatch, model, client_tools=[{"type": "function", "function": {"name": "read_document", "parameters": {"type": "object", "properties": {}}}}])
    assert "enum" not in json.dumps(model.rounds[0][0]["read_document"])


def test_a_whole_document(kb, monkeypatch):
    results, events, _ = ask(kb, monkeypatch, Model(("read_document", {"document": "hop dong 128"})))
    text = results[0]
    assert text.startswith("[1] Hợp đồng 128.txt (Kho), the whole document:\n")
    for n in range(1, 9):
        assert text.count(f"Điều {n}. Khoản số {n}") == 1 and text.count(f"trả {n}00 đồng") == 1
    done = events[-1]
    assert done["status"] == "done" and done["kind"] == "docs" and done["tool"] == "read_document" and done["query"] == "hop dong 128"
    assert done["results"][0]["n"] == 1 and done["results"][0]["title"] == "Hợp đồng 128.txt"
    assert done["results"][0]["url"].startswith("/api/kb/file/")


def test_a_document_longer_than_the_context(kb, monkeypatch):
    model = Model(("read_document", {"document": "Hợp đồng 128.txt"}), ctx=3000, notes=lambda n: "NOTHING" if n == 2 else f"- Điều {n}: 100 đồng")
    results, events, last = ask(kb, monkeypatch, model)
    parts = [e["part"] for e in events if e.get("part")]
    assert len(parts) >= 2 and parts[-1] == f"{len(parts)} of {len(parts)}" and len(model.read) == len(parts)
    assert f"notes from all {len(parts)} parts" in results[0] and "Part 1:\n- Điều 1: 100 đồng" in results[0]
    assert "Part 2: nothing about the request." in results[0]
    said = "\n".join(m[1]["content"] for m, _ in model.read)   # nothing is left out
    assert all(f"trả {n}00 đồng" in said for n in range(1, 9)) and "Tóm tắt hợp đồng 128" in model.read[0][0][0]["content"]
    assert last["usage"]["prompt_tokens"] == 1000 * len(parts) + 20   # the notes count as usage
    # Notes that got too long end after a line, and say so.
    model = Model(("read_document", {"document": "Hợp đồng 128.txt"}), ctx=3000, notes="- one\n- tw")
    model.ends = "length"
    assert "- one\n(These notes end here. There is more in this part.)" in ask(kb, monkeypatch, model)[0][0]
    # When the time is up, the reply says how far it came, and the model can go on from there.
    monkeypatch.setattr(lookups, "READ_SECONDS", 0)
    model = Model(("read_document", {"document": "Hợp đồng 128.txt"}), ("read_document", {"document": "Hợp đồng 128.txt", "from_part": 2}), ctx=3000)
    results, _, _ = ask(kb, monkeypatch, model)
    assert "notes from parts 1 to 1 of" in results[0] and "from_part=2" in results[0] and "notes from parts 2 to 2 of" in results[1]


class Strict(Model):
    """Refuses more than fits, as the engine does."""

    def stream(self, messages, cancel, tools=None, **opts):
        tokens = sum(count_tokens(str(m.get("content") or "")) for m in messages)
        if tokens > self.ctx:
            raise ContextOverflow(400, tokens, self.ctx)
        yield from super().stream(messages, cancel, tools=tools, **opts)


@pytest.mark.parametrize("lines, ctx", [(400, 8192), (100, 8192), (400, 4096)])
def test_a_document_full_of_numbers(tmp_path, monkeypatch, lines, ctx):
    """The model counts each digit as a token, so such a page is four times as long for it as a page of prose."""
    statement = "\n".join(f"{n % 28 + 1:02}/03/2026 0123456{1000 + n} {n * 7919 % 900 + 100}.000.000 {n * 104729 % 900000 + 100000}.000"
                          for n in range(lines))
    kb = KnowledgeBase(tmp_path, None)
    kb.create_collection("Kho")
    kb.add_file("Kho", "Sao kê.txt", statement.encode())
    kb.queue.join()
    model = Strict(("read_document", {"document": "Sao kê.txt"}), ctx=ctx, notes="- 5 khoản")
    results, events, _ = ask(kb, monkeypatch, model, text="Tóm tắt sao kê")
    if lines == 100:
        assert "the whole document:" in results[0] and "0123456" + str(1000 + lines - 1) in results[0]
    else:
        said = "\n".join(m[1]["content"] for m, _ in model.read)
        assert len(model.read) > 1 and all(f"0123456{1000 + n}" in said for n in range(lines))
    kb.db.close()


def test_figures_from_a_spreadsheet(kb, monkeypatch):
    calls = (("analyze_table", {"file": "Bảng giá", "operation": "total", "column": "Giá đại lý"}),
             ("analyze_table", {"file": "Bảng giá.xlsx", "operation": "group", "by": "Kho", "function": "count"}))
    results, events, _ = ask(kb, monkeypatch, Model(*calls), text="Tổng giá đại lý?")
    assert "20,100,000" in results[0] and results[0].startswith("[1] Bảng giá.xlsx") and "134" in results[1]
    assert events[-1]["results"][0]["title"] == "Bảng giá.xlsx" and events[-1]["tool"] == "analyze_table"
    # Reading it whole: small tables as they are, long ones by their first lines.
    results, _, _ = ask(kb, monkeypatch, Model(("read_document", {"document": "Bảng giá"})))
    assert results[0].count("Mã hàng | Giá đại lý | Kho") == 1 and "SP200 | 200000 | Huế" in results[0]
    results, _, _ = ask(kb, monkeypatch, Model(("read_document", {"document": "Bảng giá"}), ctx=3000))
    assert "a table of about 20" in results[0] and "Use analyze_table" in results[0] and "SP200" not in results[0]


def test_reading_does_not_count_as_a_search(kb, monkeypatch):
    calls = (("read_document", {"document": "Nội quy.md"}), ("search_documents", {"query": "nghỉ phép"}),
             ("analyze_table", {"file": "Bảng giá.xlsx", "operation": "describe"}))
    _, events, _ = ask(kb, monkeypatch, Model(*calls))
    done = [e for e in events if e["status"] == "done"]
    assert [lookup_name(e) for e in done] == ["read_document", "search_documents", None]   # what the plan statistics learn from
    assert lookup_name({"kind": "web"}) == "web_search"


def test_documents_are_found_by_name(kb):
    lib = Library(kb, ["Kho", "Riêng"])
    assert lib.find("HỢP ĐỒNG 128.TXT") == lib.find("hop dong") == lib.find("Hợp đồng 128") == lib.find("hop dong 12") == "Hợp đồng 128.txt"
    with pytest.raises(ValueError, match="Several documents fit this name: .*Lương|There is no document"):
        lib.find("báo cáo thuế")
    with pytest.raises(ValueError, match="The names are: Bảng giá.xlsx; Hợp đồng 128.txt; Nội quy.md."):
        Library(kb, ["Kho"]).find("Lương.txt")   # not one that this account may read


def test_unknown_document(kb, monkeypatch):
    results, events, _ = ask(kb, monkeypatch, Model(("read_document", {"document": "Lương.txt"}), ("read_document", {"document": "Nội quy.md"})))
    assert results[0].startswith("There is no document with this name.") and "Giờ làm\nKho mở cửa" in results[1]
    assert [e["status"] for e in events if e["status"] != "searching"] == ["error", "done"]


def test_names_with_two_places(tmp_path):
    kb = KnowledgeBase(tmp_path, None)
    for name in ("A", "B"):
        kb.create_collection(name)
        kb.add_file(name, "Plan.txt", f"The plan of team {name} is ready.".encode())
    kb.queue.join()
    lib = Library(kb, ["A", "B"])
    assert list(lib.docs) == ["Plan.txt (A)", "Plan.txt (B)"] and lib.read({"document": "Plan (B)"}).parts[0][2].startswith("The plan of team B")
    with pytest.raises(ValueError, match="Several documents fit this name: Plan.txt .A.; Plan.txt .B."):
        lib.find("plan")
    kb.db.close()


def test_more_passages_with_much_context(kb, monkeypatch):
    asked = []
    monkeypatch.setattr(kb, "search", lambda q, colls, k=5, min_similarity=None: asked.append(k) or [])
    for ctx in (16384, 65536):
        ask(kb, monkeypatch, Model(("search_documents", {"query": "x"}), ctx=ctx))
    assert asked == [5, 10]
    assert evidence_budget(16384, [], 1000) == 4500 and evidence_budget(65536, [], 1000) == 9000


def test_passages_flow_again():
    parts = [(1, "A > B", "one\n\ntwo two"), (2, "A > B", "two two\n\nthree"), (2, "A > C", "x | y\n1 | 2"), (3, "A > C", "x | y\n3 | 4"), (3, "", "end")]
    flow = flowing(parts)
    assert [t for _, t in flow] == ["## A\n## B\none\n\ntwo two", "three", "## C\nx | y\n1 | 2", "3 | 4", "end"]
    assert portions(flow, 40) == [(1, 2, "## A\n## B\none\n\ntwo two\n\nthree"), (2, 3, "## C\nx | y\n1 | 2\n\n3 | 4\n\nend")]
    assert library.pages(None, None) == "" and library.pages(2, 2) == ", page 2" and library.pages(1, 3) == ", pages 1 to 3"


def test_through_the_server(make_server, docs):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "main.gguf")
    s.post("/api/kb/collections", json={"name": "Work"})
    upload(s, "Work", docs["handbook.txt"])
    wait_indexed(s)
    assert s.chat('tool:read_document {"document":"handbook"}', knowledge_base=True).is_success
    first, last = s.engine_requests()[-2:]
    assert first["tools"][:2] == ["search_documents", "read_document"] and "the whole document:" in last["tool_text"]
    s.chat("hello", knowledge_base=False)
    assert "read_document" not in s.engine_requests()[-1]["tools"]
