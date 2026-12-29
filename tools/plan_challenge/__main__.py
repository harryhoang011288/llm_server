"""Run Answer Plan On against reproducible, separately scored scenarios."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from unittest.mock import patch

from llmserver import state
from tools import benchmark_plan_on as bench
from .inventory import SUITES, fingerprint, generate, pack


def run(args, *, factory=None):
    cases = list((factory or generate)(args.suites))
    if args.export:
        with args.export.open("x", encoding="utf-8") as stream:
            for suite, case in cases:
                print(json.dumps(pack(suite, case), ensure_ascii=False), file=stream)
        print(f"Exported {len(cases)} scenarios")
        return
    path = args.output
    completed = {}
    if path.exists():
        if not args.resume:
            raise ValueError("Use a fresh output path or --resume")
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row["name"] in completed:
                raise ValueError(f"Duplicate result for {row['name']}")
            completed[row["name"]] = row
    catalog = bench.ToolRegistry(None, None).tools
    with TemporaryDirectory() as folder, path.open("a", encoding="utf-8") as stream:
        kb = None
        engine = bench.LlamaServerBackend(args.engine, args.model, 8192, 0, threads=args.threads,
                                          cache_ram_mb=0, log_dir=folder)
        try:
            list(engine.stream([dict(role="user", content="Hello")], threading.Event(),
                               max_tokens=8, seed=args.seed, temperature=0))
            profile = dict(model=engine.name, build=engine._build(), threads=args.threads, seed=args.seed,
                           planning_mode="on", context=engine.ctx, seconds=args.seconds, temperature=0, max_tokens=256)
            for i, (suite, case) in enumerate(cases, 1):
                key = fingerprint(suite, case)
                if case.name in completed:
                    old = completed[case.name]
                    if old["input_hash"] != key or profile != old["profile"]:
                        raise ValueError(f"Changed request or configuration for {case.name}")
                    continue
                if case.documents:
                    if kb is None:
                        kb = bench.KnowledgeBase(folder, None)
                    bench.index_documents(kb, case)
                with patch.object(state, "KB", kb):
                    row = bench.measure(case, bench.CountCalls(engine, args.seed), catalog,
                                        seconds=args.seconds, scorer=None)
                row.pop("passed")  # All grading uses the independent challenge contract.
                row.update(profile=profile, input_hash=key, suite=suite, check=case.check, required=case.required,
                           forbidden=case.forbidden, evidence=case.evidence)
                print(json.dumps(row, ensure_ascii=False, allow_nan=False), file=stream, flush=True)
                print(i, suite, case.name, row["metrics"]["total_ms"], row["model_calls"], row["tool_calls"],
                      row["finish"], row["error"] or repr(row["answer"][:55]), flush=True)
        finally:
            engine.close()
            if kb is not None:
                kb.db.close()


def main(*, suites=SUITES, factory=None, description=__doc__):
    p = argparse.ArgumentParser(description=description)
    p.add_argument("--engine")
    p.add_argument("--model")
    p.add_argument("--threads", type=int, default=4)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--seconds", type=int, default=90, help="Time limit per request including retries")
    p.add_argument("--suites", nargs="+", choices=list(suites), default=list(suites))
    p.add_argument("--live-web", action="store_true", help="Permit public searches for the web suite")
    p.add_argument("--resume", action="store_true")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--export", type=Path, help="Save inputs as JSON Lines without starting an engine")
    mode.add_argument("--output", type=Path, help="Append observations to this JSON Lines file")
    args = p.parse_args()
    if args.output and not (args.engine and args.model):
        p.error("--engine and --model are required to run the cases")
    if args.output and "web" in args.suites and not args.live_web:
        p.error("Specify --live-web for public searches or select other suites")
    if not 1 <= args.seconds <= 1800 or args.threads < 1:
        p.error("Use a positive thread count and 1–1800 seconds")
    run(args, factory=factory)


if __name__ == "__main__":
    main()
