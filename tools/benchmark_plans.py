#!/usr/bin/env python3
"""Run matched English and Vietnamese cases on a local server with a known answer key.

    python tools/benchmark_plans.py --output plans.json

No search, file writes, or external tools. Requests count toward normal server usage.
"""
import argparse
import json
import re
from pathlib import Path
from statistics import median
from time import perf_counter

import httpx


MODES = ("fast", "auto", "standard", "deep")
CASES = (
    ("en-copy", "Reply with exactly the code KITE-721 and nothing else.", "KITE-721"),
    ("vi-copy", "Chỉ trả lời đúng mã KITE-721, không thêm gì khác.", "KITE-721"),
    ("en-math", "Calculate 17*23", 391),
    ("vi-math", "Tính 17*23", 391),
    ("en-json", 'Return JSON only with the single key "stock" and integer value 27.', {"stock": 27}),
    ("vi-json", 'Chỉ trả về JSON với một khóa duy nhất "stock" có giá trị số nguyên 27.', {"stock": 27}),
    ("en-change", "Compare 80 units in Q1 and 100 in Q2. Calculate the percentage increase. "
                  "Return only the percentage.", "25%"),
    ("vi-change", "So sánh 80 sản phẩm quý 1 và 100 sản phẩm quý 2. Tính phần trăm tăng trưởng. "
                  "Chỉ trả lời bằng tỷ lệ phần trăm.", "25%"),
)


def correct(answer, expected):
    text = answer.strip()
    if isinstance(expected, dict):
        try:
            data = json.loads(text)
            return data == expected and all(type(data[k]) is type(v) for k, v in expected.items())
        except (ValueError, RecursionError):
            return False
    if isinstance(expected, int):
        # A verbal equation is also valid here. Require both exact operands,
        # multiplication, equality and the entire result, or just the result.
        equation = r"17(?:\s*[×*x]\s*|\s+(?:times|multiplied by|nhân(?: với)?)\s+)23"
        equals = r"(?:\s*=\s*|\s+(?:is|equals|là|bằng)\s+)"
        return bool(re.fullmatch(r"(?:" + equation + equals + r")?" + str(expected) + r"\.?", text, re.I))
    return text == expected


def run(client, case, mode):
    name, prompt, expected = case
    body = dict(messages=[{"role": "user", "content": prompt}], stream=True, temperature=0,
                task_plan=True, planning_mode=mode, verify_answers=True, max_tokens=256,
                server_tools=["calculator"] if isinstance(expected, int) else False,
                web_search=False, knowledge_base=False, chat_template_kwargs={"enable_thinking": False})
    answer, first, selected, finish, planning, stages = "", None, None, None, 0, []
    report = {}
    start = perf_counter()
    with client.stream("POST", "/v1/chat/completions", json=body) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if line == "data: [DONE]":
                break
            if not line.startswith("data: "):
                continue
            event = json.loads(line[6:])
            if event.get("error"):
                raise RuntimeError(event["error"])
            selected = event.get("planning_mode", selected)
            planning = event.get("planning_ms", planning)
            if event.get("stage"):
                stages.append(event["stage"])
            report = event.get("assessment", report)
            choice = (event.get("choices") or [{}])[0]
            finish = choice.get("finish_reason") or finish
            delta = choice.get("delta", {}).get("content") or ""
            if first is None and delta.strip():
                first = round(1000 * (perf_counter() - start))
            answer += delta
        else:
            raise RuntimeError("Incomplete event stream")
    if not selected or first is None or not finish:
        raise RuntimeError(f"Missing mode, answer or finish reason for {name} in {mode}")
    answer = answer.rsplit("</think>", 1)[-1].strip()
    return dict(case=name, mode=mode, selected=selected, answer=answer, finish=finish,
                correct=finish == "stop" and correct(answer, expected), planning_ms=planning, first_ms=first,
                total_ms=round(1000 * (perf_counter() - start)), stages=stages,
                assessment=report.get("state"), corrected=report.get("corrected", False))


def summary(rows):
    modes = {}
    for mode in MODES:
        group = [r for r in rows if r["mode"] == mode]
        if not group:
            continue
        modes[mode] = dict(correct=sum(r["correct"] for r in group), cases=len(group),
                           accuracy=sum(r["correct"] for r in group) / len(group),
                           **{key: median(r[key] for r in group) for key in ("planning_ms", "first_ms", "total_ms")})
    return modes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--output", type=Path, default=Path("plans.json"))
    args = parser.parse_args()
    rows = []
    with httpx.Client(base_url=f"http://127.0.0.1:{args.port}", trust_env=False, timeout=180) as client:
        health = client.get("/health").raise_for_status().json()
        if health["status"] != "ok" or health["active"] or health["waiting"]:
            raise RuntimeError("Start with an idle, healthy server")
        for index, case in enumerate(CASES):
            # Rotate the first mode so warm-up and prompt caching do not always favor the same one.
            offset = index % len(MODES)
            for mode in MODES[offset:] + MODES[:offset]:
                row = run(client, case, mode)
                rows.append(row)
                print(row["case"], mode, row["correct"], row["total_ms"], flush=True)
                report = dict(model=health["model"], summary=summary(rows), cases=rows)
                args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary(rows), indent=2))


if __name__ == "__main__":
    main()
