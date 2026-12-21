"""Bilingual tool benchmark. Replay scripted calls offline or pass --port for model decisions."""
import argparse
import io
import json
import re
import sys
import threading
from collections import Counter
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

import httpx

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from llmserver.tool_loop import stream_with_tools
from llmserver.builtin_tools import calculate
from llmserver.tool_registry import ToolRegistry
from llmserver.tools import Tool, ToolContext
from office_tools.analyze_table import analyze
from office_tools.dashboard import template, TEMPLATES


def _expression(text):
    # Ignore operator padding, never combine adjacent numbers or reorder operands.
    return re.sub(r"\s*([+*/()-])\s*", r"\1", text.strip().replace("×", "*").replace("÷", "/"))


def matches(name, got, expected):
    """Allow explicit defaults, never an unrequested filter or different calculation."""
    if not isinstance(got, dict):
        return False
    if name == "calculator":
        expr = got.get("expression")
        return (set(got) == {"expression"} and isinstance(expr, str)
                and _expression(expr) == _expression(expected["expression"]))
    if name == "excel_template":
        got = {"language": "en", **got}
        expected = {"language": "en", **expected}
    if name == "analyze_table" and expected.get("operation") == "total":
        expected = {"function": "sum", **expected}
        got = {"function": "sum", **got}
    return got == expected


def template_headers(args):
    """Exercise the actual generator with an in-memory save target."""
    from openpyxl import load_workbook

    saved = []

    def capture(name, data, mime, **kwargs):
        saved.append(data)
        return {"name": name}

    template(args, SimpleNamespace(save_file=capture))
    book = load_workbook(io.BytesIO(saved[0]), read_only=True)
    try:
        return list(next(book.active.iter_rows(min_row=5, max_row=5, values_only=True)))
    finally:
        book.close()


@lru_cache(maxsize=64)
def workbook(sheet, column, result):
    from openpyxl import Workbook

    book = Workbook()
    ws = book.active
    ws.title = sheet
    ws.append([column, "Region"])
    ws.append([19, "East"])
    ws.append([int(result) - 19, "West"])
    data = io.BytesIO()
    book.save(data)
    book.close()
    return data.getvalue()


def cases():
    for i in range(10):
        f, s, col = f"Book{i}.xlsx", f"Q{i}", f"Cost{i}"
        book = dict(file=f, sheet=s)
        a, b = i + 21, i + 7
        url = f"https://example.org/report/{i}"
        total = ("analyze_table", dict(**book, operation="total", column=col))
        inspect = ("inspect_workbook", dict(file=f))
        tasks = [
            (f"Calculate {a}*{b}", f"Tính {a}*{b}", [("calculator", dict(expression=f"{a}*{b}"))]),
            (f"Convert {a} km to m", f"Đổi {a} km sang m", [("convert_units", dict(value=a, from_unit="km", to_unit="m"))]),
            (f"Convert {b} USD to VND", f"Đổi {b} USD sang VND", [("convert_currency", dict(amount=b, from_currency="USD", to_currency="VND"))]),
            (f"Read {url}", f"Đọc trang {url}", [("read_url", dict(url=url))]),
            (f"Inspect the sheets in {f}", f"Liệt kê các trang tính trong {f}", [inspect]),
            (f"Sum {col} on {f} sheet {s}", f"Tính tổng {col} trong {f} trang {s}", [total]),
            (f"Audit formulas on {f} sheet {s}", f"Kiểm tra lỗi công thức trong {f} trang {s}", [("audit_formulas", book)]),
            (f"List charts in {f}", f"Liệt kê biểu đồ trong {f}", [("workbook_charts", dict(file=f, action="inspect"))]),
            (f"Profile column {col} in {f} sheet {s}", f"Thống kê mô tả cột {col} trong {f} trang {s}", [("table_insights", dict(**book, operation="profile", column=col))]),
            (f"Create a blank invoice template for team {a}", f"Tạo mẫu hóa đơn trống cho nhóm {a}", [("excel_template", dict(kind="invoice"))]),
            (f"Explain what an Excel formula like =A{a} means", f"Giải thích công thức Excel =A{a}", []),
            (f"Rewrite politely: send report {b}", f"Viết lịch sự hơn: gửi báo cáo {b}", []),
            (f"First inspect {f}, then sum {col} on {s}", f"Xem cấu trúc {f} trước, rồi tính tổng {col} trên {s}", [inspect, total]),
            (f"Retry the failed total of {col} on {f} sheet {s}", f"Thử lại phép tính tổng {col} trên trang {s} của {f}", [total]),
        ]
        for j, (en, vi, steps) in enumerate(tasks):
            for lang, prompt in (("en", en), ("vi", vi)):
                reference = ([("excel_template", dict(steps[0][1], language=lang))]
                             if steps and steps[0][0] == "excel_template" else steps)
                yield dict(lang=lang, prompt=prompt, steps=reference, file=f if f in prompt else None,
                           repair=j == 13, result=str(a*b if j == 0 else 83001 + i*100 + j))


def argument_cases():
    """The 40 standard arithmetic/template prompts plus 16 targeted variations."""
    for case in cases():
        if case["steps"] and case["steps"][0][0] in ("calculator", "excel_template"):
            yield case
    kinds = [("attendance", "chấm công"), ("expenses", "chi phí"),
             ("inventory", "tồn kho"), ("invoice", "hóa đơn")]
    for i, (kind, vi) in enumerate(kinds):
        for lang, prompt, output in [
            ("en", f"Create a blank {kind} template in Vietnamese", "vi"),
            ("vi", f"Tạo mẫu {vi} bằng tiếng Anh", "en"),
        ]:
            yield dict(prompt=prompt, lang=lang, steps=[("excel_template", dict(kind=kind, language=output))],
                       repair=False, file=None, result=str(95730 + 2*i + (lang == "vi")))
    for lang, expr, result in [
        ("en", "12003-11987", "16"), ("vi", "7301-7199", "102"),
        ("en", "345 × 67", "23115"), ("vi", "812 ÷ 4", "203"),
        ("en", "(21+19)*13", "520"), ("vi", "(86-11)*14", "1050"),
        ("en", "19.75*4", "79"), ("vi", "102.5+9.25", "111.75"),
    ]:
        prefix = "Calculate" if lang == "en" else "Tính"
        yield dict(prompt=f"{prefix} {expr}", lang=lang, steps=[("calculator", dict(expression=expr))],
                   repair=False, file=None, result=result)


def call(name, args):
    return dict(id="call_test", type="function", function=dict(name=name, arguments=json.dumps(args)))


class InvalidPrediction(Exception):
    """The server rejected the model output before client dispatch."""


class Probe:
    def __init__(self, case, client, thinking):
        self.case, self.client, self.thinking = case, client, thinking
        self.calls = []
        self.rounds = 0
        self.inject = False

    def stream(self, messages, cancel, tools=None, **kwargs):
        if self.inject:
            self.inject = False
            yield {"tool_calls": [call("analyze_table", {"operation": "sum"})]}
            return
        steps = self.case["steps"]
        i = self.rounds
        self.rounds += 1
        if self.client:
            payload = dict(messages=messages, tools=tools or [], temperature=0, max_tokens=512,
                           chat_template_kwargs={"enable_thinking": self.thinking})
            response = self.client.post("/v1/chat/completions", json=payload)
            if response.status_code == 502 and response.json().get("error", {}).get("type") == "invalid_tool_call":
                raise InvalidPrediction(response.json()["error"]["message"])
            msg = response.raise_for_status().json()["choices"][0]["message"]
        elif i < len(steps):
            name, args = steps[i]
            msg = dict(tool_calls=[dict(call(name, args), id=f"call_{i}")])
        else:
            msg = dict(content=self.case["result"] if steps else "ok")
        if msg.get("tool_calls"):
            for c in msg["tool_calls"]:
                fn = c["function"]
                self.calls.append((fn["name"], json.loads(fn["arguments"])))
            yield {"tool_calls": msg["tool_calls"]}
        elif msg.get("content"):
            yield msg["content"]


def evaluate(case, catalog, client=None, thinking=False, *, inject=False):
    steps = case["steps"]
    done = []
    check_total = bool(steps and steps[-1][0] == "analyze_table")
    calculations = []
    check = steps[-1][0] if steps else None
    outputs = []

    def handler(name):
        def run(args, ctx):
            done.append(name)
            if name == check == "calculator":
                value = calculate(args["expression"])
                outputs.append(value == case["result"])
                if not outputs[-1]:
                    return value
            if name == check == "excel_template":
                ref = steps[-1][1]
                outputs.append(template_headers(args) == TEMPLATES[ref["kind"]][ref["language"] == "vi"])
                if not outputs[-1]:
                    return "Unexpected workbook headers"
            if check_total and name == "analyze_table":
                output = analyze(args, ctx)
                expected = f"sum of {steps[-1][1]['column']}: **{int(case['result']):,}**"
                calculations.append(expected in output.splitlines())
                if not calculations[-1]:
                    return output
            return "Benchmark result code: " + case["result"]
        return run

    tools = [Tool(t.name, t.description, t.parameters, handler(t.name)) for t in catalog]
    ctx = ToolContext(user_text=case["prompt"])
    if case["file"]:
        i = int(case["file"][4:-5])
        data = workbook(f"Q{i}", f"Cost{i}", case["result"])
        ctx.files = [SimpleNamespace(name=case["file"], size=len(data), read=lambda: data)]
    messages = [dict(role="system", content="For each successful tool task reply with just the last result code."),
                dict(role="user", content=case["prompt"])]
    if case["repair"] and not inject:
        messages.extend([dict(role="assistant", content="", tool_calls=[call("analyze_table", {"operation": "sum"})]),
                         dict(role="tool", tool_call_id="call_test", content="Invalid operation sum. Use total.")])
    probe = Probe(case, client, thinking)
    probe.inject = inject
    pieces = stream_with_tools(probe, messages, threading.Event(), server_tools=tools, tool_ctx=ctx,
                               template_kwargs={"enable_thinking": thinking})
    rejection = None
    try:
        answer = "".join(p for p in pieces if isinstance(p, str)).strip()
    except InvalidPrediction as exc:
        rejection, answer = str(exc), ""
    names = [n for n, _ in steps]
    selected = rejection is None and [n for n, _ in probe.calls] == names
    matched = selected and all(matches(name, got, expected)
                               for (name, got), (_, expected) in zip(probe.calls, steps))
    verified = matched and done == names and (not check_total or calculations == [True])
    if check in ("calculator", "excel_template"):
        verified = verified and outputs == [True]
    ok = verified and (answer == case["result"] if steps else bool(answer))
    row = dict(success=ok, selected=selected, predictions=probe.calls)
    if check in ("calculator", "excel_template"):
        row[check + "_output"] = outputs == [True]
    if check_total:
        row["calculation"] = calculations == [True]
    if steps:
        token = re.escape(case["result"])
        row.update(arguments=matched, answer=answer == case["result"],
                   result_present=bool(verified and re.search(rf"(?<!\d){token}(?!\d)", answer)))
    else:
        row["abstain"] = selected
    if not ok:
        row.update(called=[n for n, _ in probe.calls], excerpt=answer[:160], rejection=rejection)
        if inject:
            row["retry_calls"] = probe.calls
    if case["repair"]:
        row["recovery"] = ok
    if len(steps) > 1:
        row["multi_step"] = ok
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int)
    parser.add_argument("--thinking", action="store_true")
    parser.add_argument("--arguments-only", action="store_true", help="56 calculator and workbook template prompts")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--shard", type=int, choices=range(5), help="Run one fifth of the suite")
    args = parser.parse_args()
    registry = ToolRegistry(None, None)
    names = {n for c in cases() for n, _ in c["steps"]}
    catalog = [registry.tools[n] for n in sorted(names)]
    rows, errors = [], 0
    with httpx.Client(base_url=f"http://127.0.0.1:{args.port or 8000}", timeout=180, trust_env=False) as client:
        model = client.get("/health").raise_for_status().json()["model"] if args.port else None
        if model == "echo":
            parser.error("Use an instruction model")
        for index, c in enumerate(argument_cases() if args.arguments_only else cases()):
            if args.shard is not None and index % 5 != args.shard:
                continue
            try:
                row = evaluate(c, catalog, client if args.port else None, args.thinking)
                if c["repair"]:
                    retry = evaluate(c, catalog, client if args.port else None, args.thinking, inject=True)
                    row["correction_probe"] = retry
                    row["corrected_call"] = retry["arguments"]
                    row["corrected_result"] = retry["result_present"]
            except (httpx.HTTPError, KeyError, TypeError, ValueError, IndexError) as exc:
                row = dict(success=False, error=type(exc).__name__)
                errors += 1
            rows.append(dict(prompt=c["prompt"], lang=c["lang"], **row))
    totals = Counter(k for r in rows for k in r if isinstance(r[k], bool))
    scores = {k: [sum(bool(r.get(k)) for r in rows), n] for k, n in totals.items()}
    report = dict(model=model, thinking=args.thinking, scores=scores, errors=errors, rows=rows)
    if errors:
        print("Request errors", Counter(r["error"] for r in rows if "error" in r))
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf8")
    print(model or "scripted replay", scores, "errors", errors)
    return int(errors > 0 or (not model and not all(r["success"] and r.get("corrected_result", True) for r in rows)))


if __name__ == "__main__":
    raise SystemExit(main())
