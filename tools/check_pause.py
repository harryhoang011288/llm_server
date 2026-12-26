#!/usr/bin/env python3
"""Checks with a real engine that replies which outgrow the shared context all get finished: the engine pauses the
newest one and goes on with it later. The install tests on GitHub run this with the engine they installed.

    python tools/check_pause.py --llama-server engine/llama-server --model stories15M-q4_0.gguf
"""
import argparse
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from llmserver.backends import LlamaServerBackend  # noqa: E402
from llmserver.measure import Reply, room  # noqa: E402


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--llama-server", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--ctx", type=int, default=256)
    args = p.parse_args()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as logs:
        engine = LlamaServerBackend(args.llama_server, args.model, args.ctx, 0, parallel=4, log_dir=logs, cache_ram_mb=0)
        try:
            each = min(room(engine), args.ctx) - 40
            replies = [Reply(engine, f"Tell a long story about animal {i}.", each) for i in range(4)]
            for r in replies:
                r.join()
                print(f"{r.usage} longest silence {max((b - a for a, b in zip(r.times, r.times[1:])), default=0):.2f} s {r.error or 'ok'}")
            log = Path(engine.log_path).read_text(encoding="utf-8", errors="replace")
        finally:
            engine.close()
    needed = sum(r.usage.get("total_tokens", 0) for r in replies)
    paused = log.count("pausing the request")
    print(f"the engine says it pauses: {engine.pauses}; {needed} tokens in a context of {args.ctx}; paused {paused} times")
    if any(r.error or not r.usage for r in replies) or not engine.pauses or not paused or needed <= args.ctx:
        sys.exit("FAILED")


if __name__ == "__main__":
    main()
