"""Compare Auto planner variants with one local CPU model. Run from the repository root.

python -m tools.compare_json_plans --engine .../llama-server --model .../model.gguf
"""
import argparse
import json
from pathlib import Path
import platform
from tempfile import TemporaryDirectory
import threading
from time import perf_counter

from llmserver.backends import LlamaServerBackend
from llmserver.plan_metrics import Sample
from llmserver.plan_runtime import Strategies, task_type
from llmserver.planning import PlanOptions, choose_mode
from llmserver.tool_loop import stream_with_tools
from llmserver.verification import visible_answer
from tools.benchmark_plans import CASES, correct, summary


class CountCalls:
    def __init__(self, engine, seed):
        self.engine, self.seed = engine, seed
        self.name, self.ctx, self.calls = engine.name, engine.ctx, 0

    def stream(self, messages, cancel, **options):
        self.calls += 1
        return self.engine.stream(messages, cancel, **{**options, "seed": self.seed})


def measure(engine, case, seed, local, history=None, *, constrained=True):
    name, text, expected = case
    backend = CountCalls(engine, seed)
    messages = [{"role": "user", "content": text}]
    key = ("benchmark", engine.name, task_type(text))
    mode = choose_mode(messages, "auto")
    if history:
        mode, _, _ = history.recommend(key, mode, True)
    policy = PlanOptions(mode, auto=True, specialists=True, local_json=local, infer_json_object=constrained)
    sample, answer, finish = Sample(perf_counter(), mode), [], None
    for piece in stream_with_tools(backend, messages, threading.Event(), task_plan=policy, temperature=0,
                                   template_kwargs={"enable_thinking": False}, max_tokens=256):
        sample.observe(piece)
        if isinstance(piece, str):
            answer.append(piece)
        elif piece.get("finish_reason"):
            finish = piece["finish_reason"]
    data = sample.finish(finish == "stop")
    if history and finish == "stop" and sample.checked and not sample.waiting:
        history.remember(key, mode, not sample.incomplete and not sample.escalated, data["total_ms"], [])
    answer = visible_answer("".join(answer))
    return dict(data, case=name, mode="auto", calls=backend.calls, local=local, constrained=constrained, answer=answer,
                correct=finish == "stop" and correct(answer, expected))


def compare(engine, seed, learned=False, writer=False):
    histories = {flag: Strategies() if learned else None for flag in (False, True)}
    rows = []
    cases = [case for case in CASES if isinstance(case[2], dict)]
    for i, case in enumerate(cases):
        for enabled in ((True, False) if i % 2 else (False, True)):
            local, constrained = (True, enabled) if writer else (enabled, True)
            row = measure(engine, case, seed, local, histories[enabled], constrained=constrained)
            rows.append(row)
            print(row["case"], enabled, row["initial_mode"], row["calls"], row["correct"], row["final_ms"], flush=True)
    return comparison(rows, learned, writer)


def comparison(rows, learned, writer=False):
    variant = "constrained" if writer else "local"
    off, on = ([r for r in rows if r[variant] == flag] for flag in (False, True))
    before, after = summary(off)["auto"], summary(on)["auto"]
    eligible = sum(row["initial_mode"] == "standard" for row in off)
    gates = dict(
        faster=all(r["final_ms"] is not None for r in rows) and after["final_ms"] < before["final_ms"],
        tail=all(r["final_ms"] is not None for r in rows) and after["p95_final_ms"] <= before["p95_final_ms"]
             and after["p95_total_ms"] <= before["p95_total_ms"],
        accuracy=all(after[lang]["correct"] >= before[lang]["correct"] for lang in ("en", "vi")))
    pairs = list(zip(off, on, strict=True))
    if writer:
        # Fewer escalations can change which mode the next request starts in.
        gates["no_extra_calls"] = all(a["case"] == b["case"] and b["calls"] <= a["calls"] for a, b in pairs)
        gates["improved"] = after["correct"] > before["correct"] and all(
            not a["correct"] or b["correct"] for a, b in pairs)
    else:
        gates["one_less_call"] = bool(eligible) and all(
            a["case"] == b["case"] and a["initial_mode"] == b["initial_mode"]
            and a["calls"] - b["calls"] == int(a["initial_mode"] == "standard") for a, b in pairs)
    return dict(variant=variant, learned=learned, eligible=eligible, off=before, on=after, gates=gates, cases=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--learned", action="store_true", help="Use a separate rolling history for each variant")
    parser.add_argument("--writer", action="store_true", help="Toggle native JSON constraints with local labels on both sides")
    parser.add_argument("--output", type=Path, default=Path("comparison.json"))
    args = parser.parse_args()
    with TemporaryDirectory() as logs:
        engine = LlamaServerBackend(args.engine, args.model, 4096, 0, threads=args.threads, cache_ram_mb=0, log_dir=logs)
        try:
            list(engine.stream([{"role": "user", "content": "Hello"}], threading.Event(), max_tokens=8, seed=args.seed))
            result = compare(engine, args.seed, args.learned, args.writer)
            result.update(model=engine.name, build=engine._build(), machine=platform.machine(),
                          threads=args.threads, seed=args.seed, context=engine.ctx)
            args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({k: v for k, v in result.items() if k != "cases"}, indent=2))
        finally:
            engine.close()


if __name__ == "__main__":
    main()
