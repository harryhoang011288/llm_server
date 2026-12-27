#!/usr/bin/env python3
"""Run matched English and Vietnamese cases on a local server with a known answer key.

    python tools/benchmark_plans.py --output plans.json

No search, file writes, or external tools. Requests count toward normal server usage.
"""
import argparse
import json
import re
import sys
from pathlib import Path
from statistics import median
from time import perf_counter

import httpx

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmserver.plan_metrics import Sample, p95


MODES = ("fast", "auto", "standard", "deep")
QUICK = (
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


def extended():
    """Matched prompts with independent answer keys, no grading model or internet."""
    for i, (code, city, quantity, price) in enumerate([
        ("ZT-194", "Huế", 3, 17), ("QX-283", "Hà Nội", 5, 21),
        ("RV-720", "Đà Nẵng", 7, 14), ("BK-065", "Cần Thơ", 8, 12),
    ]):
        def pair(name, english, vietnamese, target):
            return [(f"en-{name}-{i}", english, target), (f"vi-{name}-{i}", vietnamese, target)]
        data = f"A={price}, B={quantity}, C={price + quantity}."
        yield from pair("lookup", f"{data} Return only B.", f"{data} Chỉ trả lời giá trị B.", str(quantity))
        yield from pair("order", f"{data} Sort the labels by value, lowest first. Return only comma-separated letters.",
                        f"{data} Xếp nhãn theo giá trị tăng dần. Chỉ ghi các chữ cái ngăn cách bằng dấu phẩy.", "B,A,C")
        yield from pair("sum", f"{quantity} boxes hold {price} items each. Return only the total number of items.",
                        f"Có {quantity} hộp, mỗi hộp có {price} món. Chỉ ghi tổng số món.", str(quantity * price))
        yield from pair("difference", f"Subtract {quantity} from {price}. Return only the number.",
                        f"Lấy {price} trừ {quantity}. Chỉ ghi kết quả bằng số.", str(price - quantity))
        yield from pair("units", f"Convert {quantity} km to metres. Reply only with the digits.",
                        f"Đổi {quantity} km sang mét. Chỉ trả lời bằng chữ số.", str(quantity * 1000))
        yield from pair("identifier", f"Record {code} was sent to {city}. Extract only the identifier.",
                        f"Bản ghi {code} được gửi đến {city}. Chỉ trả lời bằng mã bản ghi.", code)
        yield from pair("unicode", f"Send {code} to {city}. Copy only the destination, including accents.",
                        f"Gửi {code} đến {city}. Chỉ ghi địa điểm nhận, giữ nguyên dấu.", city)
        yield from pair("replace", f"Old ID {code}. Corrected ID {code}-B. Return only the corrected ID.",
                        f"Mã cũ {code}. Mã đã sửa {code}-B. Chỉ trả lời mã mới.", code + "-B")
        yield from pair("typed", f"{code} has {quantity} units. Return JSON only with keys id (string), qty (integer).",
                        f"{code} có {quantity} đơn vị. Chỉ trả về JSON với khóa id (chuỗi), qty (số nguyên).",
                        {"id": code, "qty": quantity})
        yield from pair("unknown", f"Record {code} has no price. Return JSON only with key price set to null.",
                        f"Mã {code} chưa có giá. Chỉ trả về JSON với khóa price có giá trị null.", {"price": None})
        yield from pair("compare", f"{data} Return only the label with the largest value.",
                        f"{data} Chỉ ghi nhãn có giá trị lớn nhất.", "C")
        yield from pair("drop", f"Calculate the percentage decrease from {price * 5} to {price * 4}. Return only the percentage.",
                        f"Tính phần trăm giảm từ {price * 5} xuống {price * 4}. Chỉ trả lời bằng tỷ lệ phần trăm.", "20%")
        yield from pair("filter", f"{data} Which labels exceed {quantity}? Return only the letters in alphabetic order separated by commas.",
                        f"{data} Nhãn nào lớn hơn {quantity}? Chỉ ghi các chữ cái theo thứ tự bảng chữ cái, cách nhau bằng dấu phẩy.", "A,C")


CASES = (*QUICK, *extended())


# Held separately so the existing 112-case series and its scoring stay comparable.
ROLE_CASES = (
    ("en-change-two", "Compare sales of 320 and 400. Calculate the increase and percent growth. "
     "Return JSON only with integer keys gain and percent.", {"gain": 80, "percent": 25}),
    ("vi-change-two", "So sánh doanh số 320 và 400. Tính mức tăng và phần trăm tăng trưởng. "
     "Chỉ trả về JSON với khóa gain và percent là số nguyên.", {"gain": 80, "percent": 25}),
    ("en-fees", "Compare 3 payments of 42 to 4 payments of 28. Calculate the difference in totals. "
     "Return only the absolute difference in digits.", "14"),
    ("vi-fees", "So sánh 3 lần trả 42 với 4 lần trả 28. Tính chênh lệch giữa hai tổng. "
     "Chỉ ghi số dương.", "14"),
    ("en-rates", "Compare 18 items in 3 hours with 35 items in 5 hours. Calculate both hourly rates. "
     "Return JSON only with integer values first and second.", {"first": 6, "second": 7}),
    ("vi-rates", "So sánh 18 món trong 3 giờ với 35 món trong 5 giờ. Tính số món mỗi giờ. "
     "Chỉ trả về JSON với giá trị số nguyên first và second.", {"first": 6, "second": 7}),
    ("en-delta", "Compare -14 and 9. Calculate the distance between them. Return only the number.", "23"),
    ("vi-delta", "So sánh -14 và 9. Tính khoảng cách giữa chúng. Chỉ ghi số.", "23"),
    ("en-rank", "Blue=3.4, Red=-5, Green=12, Gold=0. Order names by value, highest first. "
     "Output only comma-separated names.", "Green,Blue,Gold,Red"),
    ("vi-rank", "Blue=3.4, Red=-5, Green=12, Gold=0. Xếp tên theo giá trị giảm dần. "
     "Chỉ ghi các tên ngăn cách bằng dấu phẩy.", "Green,Blue,Gold,Red"),
    ("en-min", "North=91, East=11, South=110, West=12. Give only the name with the smallest value.", "East"),
    ("vi-min", "North=91, East=11, South=110, West=12. Chỉ trả về tên có giá trị nhỏ nhất.", "East"),
    ("en-simple", "Reply only with OK.", "OK"),
    ("vi-simple", "Chỉ trả lời OK.", "OK"),
)


def unique_object(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("Duplicate JSON key")
    return result


def correct(answer, expected):
    text = answer.strip()
    if isinstance(expected, dict):
        try:
            data = json.loads(text, object_pairs_hook=unique_object)
            return data == expected and all(type(data[k]) is type(v) for k, v in expected.items())
        except (ValueError, RecursionError):
            return False
    if isinstance(expected, int):
        # A verbal equation is also valid here. Require both exact operands,
        # multiplication, equality and the entire result, or just the result.
        equation = r"17(?:\s*[×*x]\s*|\s+(?:times|multiplied by|nhân(?: với)?)\s+)23"
        equals = r"(?:\s*=\s*|\s+(?:is|equals|là|bằng)\s+)"
        return bool(re.fullmatch(r"(?:" + equation + equals + r")?" + str(expected) + r"\.?", text, re.I))
    if "," in expected:
        return [x.strip() for x in text.split(",")] == expected.split(",")
    return text == expected


def run(client, case, mode, specialists=False, web_chat=False, seed=42):
    name, prompt, expected = case
    body = dict(messages=[{"role": "user", "content": prompt}], stream=True, temperature=0,
                task_plan=True, planning_mode=mode, verify_answers=True, max_tokens=256, plan_specialists=specialists,
                seed=seed, stream_options={"include_usage": True},
                server_tools=["calculator"] if isinstance(expected, int) else False,
                web_search=False, knowledge_base=False, chat_template_kwargs={"enable_thinking": False})
    answer, initial, selected, finish, stages = "", None, None, None, []
    report, roles = {}, []
    sample = Sample(perf_counter())
    url = "/app/v1/chat/completions" if web_chat else "/v1/chat/completions"
    with client.stream("POST", url, json=body) as response:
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
            initial = initial or selected
            sample.observe(event)
            if event.get("specialist"):
                roles.append(event["specialist"] + (" (local)" if event.get("local") else ""))
            if event.get("stage"):
                stages.append(event["stage"])
            report = event.get("assessment", report)
            choice = (event.get("choices") or [{}])[0]
            finish = event.get("finish_reason") or choice.get("finish_reason") or finish
            delta = event.get("text") or choice.get("delta", {}).get("content") or ""
            sample.observe(delta)
            answer += delta
        else:
            raise RuntimeError("Incomplete event stream")
    measured = sample.finish(finish == "stop")
    if not selected or measured["final_ms"] is None or not finish:
        raise RuntimeError(f"Missing mode, answer or finish reason for {name} in {mode}")
    answer = answer.rsplit("</think>", 1)[-1].strip()
    return dict(case=name, mode=mode, specialists=specialists, roles=roles, selected=selected, answer=answer, finish=finish,
                initial_mode=initial, correct=finish == "stop" and correct(answer, expected), stages=stages,
                **{k: measured[k] for k in ("planning_ms", "draft_ms", "final_ms", "first_ms", "total_ms",
                                           "generated_tokens", "escalated", "verdict")},
                assessment=report.get("state"), corrected=report.get("corrected", False))


def summary(rows):
    modes = {}
    for mode in MODES:
        group = [r for r in rows if r["mode"] == mode]
        if not group:
            continue
        stats = modes[mode] = dict(correct=sum(r["correct"] for r in group), cases=len(group),
                                   accuracy=sum(r["correct"] for r in group) / len(group),
                                   escalated=sum(r.get("escalated", 0) for r in group))
        for key in ("planning_ms", "first_ms", "draft_ms", "final_ms", "total_ms", "generated_tokens", "calls"):
            values = [r[key] for r in group if r.get(key) is not None]
            stats[key] = median(values) if values else None
            stats["p95_" + key] = p95(values)
        for lang in ("en", "vi"):
            subset = [r for r in group if r.get("case", "").startswith(lang + "-")]
            if subset:
                stats[lang] = dict(correct=sum(r["correct"] for r in subset), cases=len(subset))
    return modes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--output", type=Path, default=Path("plans.json"))
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--quick", action="store_true", help="Run the original eight prompts")
    group.add_argument("--role-cases", action="store_true", help="Run short specialist tasks with roles off and on")
    group.add_argument("--json-cases", action="store_true", help="Run the 18 tool-free JSON prompts")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--web-chat", action="store_true", help="Measure visible web drafts as well as final text")
    parser.add_argument("--specialists", action="store_true", help="Enable selective roles in the original suites")
    parser.add_argument("--modes", nargs="+", choices=MODES, default=MODES)
    args = parser.parse_args()
    modes = tuple(dict.fromkeys(args.modes))
    rows = []
    cases = ROLE_CASES if args.role_cases else QUICK if args.quick else CASES
    if args.json_cases:
        cases = [case for case in cases if isinstance(case[2], dict)]
    with httpx.Client(base_url=f"http://127.0.0.1:{args.port}", trust_env=False, timeout=180) as client:
        health = client.get("/health").raise_for_status().json()
        if health["status"] != "ok" or health["active"] or health["waiting"]:
            raise RuntimeError("Start with an idle, healthy server")
        for index, case in enumerate(cases):
            # Rotate the first mode so warm-up and prompt caching do not always favor the same one.
            offset = index % len(modes)
            for mode in modes[offset:] + modes[:offset]:
                order = (True, False) if index % 2 else (False, True)
                for enabled in order if args.role_cases else (args.specialists,):
                    row = run(client, case, mode, enabled, args.web_chat, args.seed)
                    rows.append(row)
                    print(row["case"], mode, enabled, row["correct"], row["total_ms"], flush=True)
                    scores = ({k: summary([r for r in rows if r["specialists"] == flag])
                               for k, flag in (("off", False), ("on", True))} if args.role_cases else summary(rows))
                    report = dict(model=health["model"], seed=args.seed, web_chat=args.web_chat, summary=scores, cases=rows)
                    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(scores, indent=2))


if __name__ == "__main__":
    main()
