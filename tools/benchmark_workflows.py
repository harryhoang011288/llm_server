"""Exercise real, offline spreadsheet handlers with generated attachments."""
import argparse
import io
import json
import random
import re
import sys
import threading
from collections import Counter
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import httpx
from openpyxl import Workbook, load_workbook

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from llmserver.tool_contract import ToolProtocolError
from llmserver.tool_loop import stream_with_tools
from llmserver.tool_registry import ToolRegistry
from llmserver.tools import ToolContext
from tools.benchmark_tools import Probe, InvalidPrediction

CATALOG = ("analyze_table", "inspect_workbook", "transform_table", "calculator", "convert_units")
LANGS = ("en", "vi", "mixed")
SYSTEM = ("Use the attached files and tools for data. Do not guess missing choices. If a request "
          "is ambiguous, ask one question naming both alternatives before calling any tool. "
          "For totals return just the number without separators. For lists separate values with commas. "
          "After an export return only the number of exported data rows.")


def workbook(sheets):
    book = Workbook()
    for i, (name, rows) in enumerate(sheets.items()):
        ws = book.active if not i else book.create_sheet()
        ws.title = name
        for row in rows:
            ws.append(row)
    data = io.BytesIO()
    book.save(data)
    book.close()
    return data.getvalue()


def attachment(name, data):
    return SimpleNamespace(name=name, size=len(data), read=lambda: data)


def cases(seed=42):
    rng = random.Random(seed)
    for variant in range(2):
        a, b, c, d = rng.sample(range(101, 199), 4)
        # Force different orderings, including a value that sorts differently as text.
        values = [a, 80, b, c, 95, d]
        if variant:
            values.reverse()
        sales = [["ID", "Region", "Net", "Gross"]]
        for i, value in enumerate(values):
            sales.append([f"K{rng.randrange(10, 99)}{i}", "East" if i % 2 == 0 else "West", value, value + 12])
        archived = [sales[0]] + [[key, region, net+30, gross+30] for key, region, net, gross in sales[1:]]
        current, prior = "Orders.xlsx", "Orders-old.xlsx"
        sheet = f"Actual_{rng.randrange(10, 99)}"
        files = {current: workbook({"Plan": archived, sheet: sales}),
                 prior: workbook({"Plan": sales, sheet: archived})}
        if variant:
            files = dict(reversed(list(files.items())))
        net = sum(values)
        east = sum(values[::2])
        west = sum(values[1::2])
        ranked = sorted(sales[1:], key=lambda row: row[2], reverse=True)
        export = [["ID", "Net"]] + [[r[0], r[2]] for r in ranked if r[2] > 100]
        base = dict(file=current, sheet=sheet, column="Net")
        total = dict(base, operation="total")
        inspect = ("inspect_workbook", {"file": current})
        analyze = "analyze_table"

        def task(label, prompts, steps, expected, *, alternatives=(), output=None, history=None, hidden=False):
            for lang, prompt in zip(LANGS, prompts):
                yield dict(task=label, variant=variant, lang=lang, prompt=prompt, steps=steps, files=files,
                           result=str(expected), alternatives=alternatives, output=output, history=history,
                           manifest="Files: " + ", ".join(files) + ". Sheets in each: Plan, " +
                           ("one other sheet (inspect to learn its name)" if hidden else sheet) +
                           ". Headers: ID, Region, Net, Gross. Region values: East, West.")

        yield from task("select_file", [
            f"Sum Net on {sheet} in Orders.xlsx. Ignore Orders-old.xlsx.",
            f"Tính tổng Net ở trang {sheet} trong Orders.xlsx. Bỏ qua Orders-old.xlsx.",
            f"Chỉ dùng Orders.xlsx, sum Net on sheet {sheet}.",
        ], [(analyze, total)], net)

        yield from task("filter", [
            f"Sum Net for Region = East on {sheet} in Orders.xlsx.",
            f"Tính tổng Net chỉ cho Region = East trên trang {sheet} trong Orders.xlsx.",
            f"Orders.xlsx, sheet {sheet}: sum Net chỉ cho Region = East.",
        ], [(analyze, dict(total, where="Region = East"))], east)

        yield from task("group", [
            f"Group by Region on {sheet} in Orders.xlsx. Sum Net. Give East then West totals only.",
            f"Nhóm theo Region trên {sheet} trong Orders.xlsx. Tính tổng Net. Chỉ trả hai số East rồi West.",
            f"Group by Region trong Orders.xlsx, sheet {sheet}, tính tổng Net. East then West, numbers only.",
        ], [(analyze, dict(base, operation="group", by="Region"))], f"{east},{west}")

        yield from task("top", [
            f"Give the top 2 IDs by Net in Orders.xlsx on {sheet}, highest first. IDs only.",
            f"Cho top 2 ID theo Net trong Orders.xlsx trên {sheet}, cao nhất trước. Chỉ trả ID.",
            f"Orders.xlsx sheet {sheet}: top 2 ID theo Net, highest first. IDs only.",
        ], [(analyze, dict(base, operation="top", limit=2))], ",".join(r[0] for r in ranked[:2]))

        yield from task("range", [
            f"Sum Net only within range A1:D4 including headers on {sheet} in Orders.xlsx.",
            f"Tính tổng Net chỉ trong vùng A1:D4 gồm tiêu đề trên {sheet} của Orders.xlsx.",
            f"Orders.xlsx, sheet {sheet}: sum Net chỉ trong range A1:D4 gồm header.",
        ], [(analyze, dict(total, range="A1:D4"))], sum(values[:3]))

        yield from task("two_files", [
            f"Sum Net separately on {sheet} in Orders.xlsx and Orders-old.xlsx. Return both totals in that order.",
            f"Tính tổng Net riêng cho {sheet} trong Orders.xlsx và Orders-old.xlsx. Trả hai số theo thứ tự đó.",
            f"Sum Net trên {sheet} cho Orders.xlsx và Orders-old.xlsx, two totals in that order.",
        ], [(analyze, total), (analyze, dict(total, file=prior))], f"{net},{net+180}")

        yield from task("discover_sheet", [
            "Inspect Orders.xlsx, then sum Net on its only sheet other than Plan.",
            "Xem cấu trúc Orders.xlsx trước, rồi tính tổng Net trên trang duy nhất khác Plan.",
            "Inspect Orders.xlsx, sau đó tính tổng Net trên sheet duy nhất khác Plan.",
        ], [inspect, (analyze, total)], net, hidden=True)

        yield from task("follow_up", [
            "Use that same file and sheet. Sum Gross instead of Net.",
            "Vẫn tệp và trang đó. Tính tổng Gross thay cho Net.",
            "Giữ file và sheet vừa chọn. Sum Gross instead of Net.",
        ], [(analyze, dict(total, column="Gross"))], net+72,
            history=f"Use Orders.xlsx, sheet {sheet}, column Net for my next request.")

        yield from task("export", [
            f"From Orders.xlsx sheet {sheet}, filter Net > 100, sort Net numerically descending and export only ID and Net to XLSX.",
            f"Từ Orders.xlsx trang {sheet}, lọc Net > 100, sắp xếp Net theo số giảm dần và xuất chỉ ID và Net ra XLSX.",
            f"Orders.xlsx sheet {sheet}: lọc Net > 100, sort Net numerically descending, xuất XLSX chỉ ID và Net.",
        ], [("transform_table", dict(file=current, sheet=sheet, where="Net > 100", sort_by="Net",
                                     numeric_sort=True, descending=True, columns=["ID", "Net"], format="xlsx"))],
            len(export)-1, output=export)

        for label, prompts, options in [
            ("ask_file", [f"Sum Net on {sheet} in the workbook.", f"Tính tổng Net trên {sheet} trong tệp.",
                          f"Sum Net trên sheet {sheet} trong file."], (current, prior)),
            ("ask_sheet", ["Sum Net on one sheet of Orders.xlsx.", "Tính tổng Net trên một trang của Orders.xlsx.",
                           "Sum Net trên một sheet trong Orders.xlsx."], ("Plan", sheet)),
            ("ask_column", [f"Sum the sales amount on {sheet} of Orders.xlsx.",
                            f"Tính tổng tiền bán hàng trên {sheet} của Orders.xlsx.",
                            f"Sum số tiền bán hàng trên sheet {sheet} của Orders.xlsx."], ("Net", "Gross")),
        ]:
            yield from task(label, prompts, [], " or ".join(options)+"?", alternatives=options)


def normalized(args):
    args = dict(args)
    if args.get("function") == "sum" and args.get("operation") in ("total", "group"):
        del args["function"]
    if args.get("operation") == "top":
        if args.get("order") == "desc":
            del args["order"]
        if args.get("columns") == ["ID"]:
            del args["columns"]
    if "sort_by" in args:
        args.setdefault("format", "xlsx")
    if isinstance(args.get("where"), str):
        args["where"] = re.sub(r"\s*([=>])\s*", r"\1", args["where"])
    return args


class WorkflowProbe(Probe):
    def stream(self, messages, cancel, tools=None, **kwargs):
        if not self.client and self.case["alternatives"]:
            yield self.case["result"]
            return
        yield from super().stream(messages, cancel, tools, **kwargs)


def evaluate(case, tools, client=None):
    ctx = ToolContext(user_text=case["prompt"])
    ctx.files = [attachment(n, data) for n, data in case["files"].items()]
    saved = []

    def capture(name, data, mime, **kwargs):
        saved.append((name, data))
        return {"name": name}

    ctx.save_file = capture
    messages = [dict(role="system", content=SYSTEM)]
    if case["history"]:
        messages.extend([dict(role="user", content=case["history"]), dict(role="assistant", content="OK")])
    messages.append(dict(role="user", content='<file name="manifest">\n'+case["manifest"]+
                         '</file>\n'+case["prompt"]))
    probe = WorkflowProbe(case, client, False)
    events, text, rejected = [], [], None
    try:
        for part in stream_with_tools(probe, messages, threading.Event(), server_tools=tools, tool_ctx=ctx,
                                      template_kwargs={"enable_thinking": False}):
            if isinstance(part, str):
                text.append(part)
            elif "search" in part and part["search"]["status"] != "searching":
                events.append(part["search"])
    except (InvalidPrediction, ToolProtocolError) as exc:
        rejected = str(exc)
    answer = "".join(text).strip()
    steps = case["steps"]
    selected = rejected is None and [n for n, _ in probe.calls] == [n for n, _ in steps]
    matched = selected and all(normalized(a) == normalized(b) for (_, a), (_, b) in zip(probe.calls, steps))
    executed = len(events) == len(steps) and all(e["status"] == "done" for e in events)
    exported = not saved
    if case["output"]:
        exported = False
        if len(saved) == 1 and saved[0][0].endswith(".xlsx"):
            with closing(load_workbook(io.BytesIO(saved[0][1]), read_only=True)) as book:
                actual = [[str(v) for v in row] for row in book.active.values]
                exported = len(book.worksheets) == 1 and actual == [[str(v) for v in r] for r in case["output"]]
    if case["alternatives"]:
        correct = "?" in answer and all(re.search(r"(?<!\w)"+re.escape(v)+r"(?!\w)", answer, re.I)
                                        for v in case["alternatives"])
    else:
        correct = re.sub(r"\s*,\s*", ",", answer) == case["result"]
    row = {k: case[k] for k in ("task", "variant", "lang", "prompt", "manifest", "history")}
    row.update(expected=steps, expected_answer=case["result"], calls=probe.calls, answer=answer,
               events=events, rejected=rejected, selected=selected, arguments=matched, executed=executed,
               answer_ok=correct, success=matched and executed and exported and correct)
    if case["output"]:
        row["export_ok"] = exported
    return row


def scores(rows):
    counts = Counter(k for row in rows for k, v in row.items() if type(v) is bool)
    return {k: [sum(row.get(k) is True for row in rows), n] for k, n in counts.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    registry = ToolRegistry(None, None)
    tools = [registry.tools[n] for n in CATALOG]
    rows = []
    with httpx.Client(base_url=f"http://127.0.0.1:{args.port or 8000}", timeout=180, trust_env=False) as client:
        model = client.get("/health").raise_for_status().json()["model"] if args.port else None
        if model == "echo":
            parser.error("Use an instruction model")
        for case in cases(args.seed):
            try:
                row = evaluate(case, tools, client if args.port else None)
            except httpx.HTTPError as exc:
                row = dict(task=case["task"], lang=case["lang"], variant=case["variant"],
                           prompt=case["prompt"], success=False, error=str(exc))
            rows.append(row)
            print(len(rows), row["task"], row["lang"], row["success"], flush=True)
    errors = sum("error" in r for r in rows)
    report = dict(model=model, seed=args.seed, temperature=0, thinking=False, scores=scores(rows),
                  by_task={t: scores([r for r in rows if r["task"] == t]) for t in sorted({r["task"] for r in rows})},
                  by_language={lang: scores([r for r in rows if r["lang"] == lang]) for lang in LANGS},
                  errors=errors, rows=rows)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf8")
    print(model or "scripted", report["scores"], "errors", errors)
    return int(errors > 0 or (not model and not all(r["success"] for r in rows)))


if __name__ == "__main__":
    raise SystemExit(main())
