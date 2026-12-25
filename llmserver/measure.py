"""`llm_server.py measure`: how this computer copes with several replies at once, to choose the settings by.

It loads the model of the settings file a few times and has it write made-up text. The server must not run meanwhile,
or both would share the GPU. measure.ps1 and measure.sh stop it before and start it afterwards."""
import contextlib
import copy
import io
import random
import sys
import tempfile
import threading
import time

from .accounts import read_json, update_json
from .backends import load_backend
from .settings import REPLIES

WORDS = ("river stone market yellow window paper garden engine silver morning kitchen harbor letter winter bridge "
         "signal copper forest ticket ladder").split()
READABLE = 10  # tokens a second below which a reply feels slow


def text(tokens, seed):
    rnd = random.Random(seed)
    return " ".join(rnd.choice(WORDS) for _ in range(tokens))


class Reply(threading.Thread):
    """One reply, and when each piece of it arrived."""

    def __init__(self, backend, prompt, tokens):
        super().__init__(daemon=True)
        self.backend, self.prompt, self.tokens = backend, prompt, tokens
        self.times, self.usage, self.error, self.cancel = [], {}, None, threading.Event()
        self.began = time.perf_counter()
        self.start()

    def run(self):
        try:
            for piece in self.backend.stream([{"role": "user", "content": self.prompt}], self.cancel, max_tokens=self.tokens,
                                             template_kwargs={"enable_thinking": False}):
                if isinstance(piece, str):
                    self.times.append(time.perf_counter())
                else:
                    self.usage = piece.get("usage") or self.usage
        except Exception as exc:
            self.error = exc

    def result(self):
        self.join()
        if self.error or not self.times:
            raise RuntimeError(f"A test reply failed: {self.error or 'it was empty'}")
        return self

    @property
    def speed(self):
        """Tokens a second, once it writes. The draft model can bring several with one piece."""
        tokens = self.usage.get("completion_tokens") or len(self.times)
        return (tokens - 1) / max(1e-6, self.times[-1] - self.times[0])


def long_document(backend, tokens):
    """One reply is being written when a long document arrives in another chat."""
    writer = Reply(backend, "Write a long story about a sailor and the sea.", 1500)
    while len(writer.times) < 20 and writer.is_alive():
        time.sleep(.005)
    reader = Reply(backend, text(tokens, 1) + "\nSummarize this in one sentence.", 4).result()
    writer.cancel.set()
    writer.result()
    read = reader.usage.get("prompt_tokens") or tokens
    seconds = reader.times[0] - reader.began
    seen = [t for t in writer.times if t <= reader.times[0]] + [t for t in writer.times if t > reader.times[0]][:1]
    silence = max((b - a for a, b in zip(seen, seen[1:]) if b >= reader.began), default=0)
    return dict(reading=read / max(1e-6, seconds), silence=silence)


def room(backend):
    """The longest chat in tokens. The model's own limit can be below the shared context."""
    try:
        found = backend.client.get(backend.base + "/props", timeout=10).json()["default_generation_settings"]["n_ctx"]
    except Exception:
        return backend.ctx
    return min(backend.ctx, found or backend.ctx)


def at_once(backend, count, tokens=160):
    """`count` replies that begin together."""
    most = room(backend)
    replies = [Reply(backend, text(min(200, most // 8), 10 + i) + f"\nWrite a long story about these words, number {i}.", min(tokens, most // 4))
               for i in range(count)]
    speeds = [r.result().speed for r in replies]
    return dict(count=count, each=min(speeds), together=sum(speeds),
                first=max(r.times[0] - r.began for r in replies))


def best_batch(rows):
    """The shortest silence that costs less than a tenth of the reading speed."""
    fastest = max(row["reading"] for row in rows)
    return min((row for row in rows if row["reading"] >= .9 * fastest), key=lambda row: row["silence"])


def best_count(rows):
    """As many replies as still add something together, while each one is quick enough to read along."""
    best = rows[0]
    for row in rows[1:]:
        if row["each"] >= READABLE and row["together"] >= 1.1 * best["together"]:
            best = row
    return best


def run(args, out=print):
    """Returns the settings that fit this computer best."""
    if not args.llama_server:
        sys.exit("measure needs --config <config.json>, or --llama-server and --model")
    cpu = args.gpu_layers == 0
    sizes = [(2048, 512), (512, 512), (128, 128) if cpu else (256, 256)]
    ctx = max(args.ctx, 8192)

    def load(**changes):
        given = copy.copy(args)
        vars(given).update(dict(auto_batch=False, auto_ctx=False, ctx=ctx, log_dir=logs, mmproj=None) | changes)
        with contextlib.redirect_stdout(io.StringIO()):
            return load_backend(given)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as logs:
        out("\nA long document arrives while another reply is being written")
        rows = []
        for batch, micro in sizes:
            engine = load(parallel=2, batch_size=batch, ubatch_size=micro)
            try:
                at_once(engine, 1, 20)  # the first reply after a start is slower
                row = long_document(engine, min(1500 if cpu else 6000, room(engine) // 3))
            finally:
                engine.close()
            rows.append(dict(row, batch=batch, micro=micro))
            out(f"  steps of {batch}/{micro}: reads {row['reading']:,.0f} tokens/s, the other reply stops for up to {row['silence']:.1f} s")
        steps = best_batch(rows)
        found = dict(batch_size=steps["batch"], ubatch_size=steps["micro"])

        tried = []
        for draft in ((True, False) if args.draft and args.draft_model else (False,)):
            engine = load(parallel=REPLIES[-1], draft=draft, **found)
            try:
                if draft and not engine.draft.get("use"):
                    continue
                out(f"\nReplies at once{', with the draft model' if draft else ', without a draft model' if tried else ''}")
                at_once(engine, 1, 20)
                counts = []
                for count in REPLIES:
                    if count == 3:
                        continue
                    row = at_once(engine, count, 80 if cpu else 160)
                    counts.append(row)
                    out(f"  {count}: {row['each']:.0f} tokens/s each, {row['together']:.0f} together, "
                        f"all have begun after {row['first']:.1f} s")
                tried.append((best_count(counts), draft))
            finally:
                engine.close()
    best, draft = max(tried, key=lambda x: x[0]["together"])
    found["parallel"] = best["count"]
    if len(tried) > 1:
        found["draft"] = draft
    out("\nBest for several people at once: " + ", ".join(f"{k} {str(v).lower()}" for k, v in found.items()))
    return found


def main(args):
    import httpx
    try:
        httpx.get(f"http://127.0.0.1:{args.port}/health", timeout=2, trust_env=False)
        sys.exit("The server is running and uses the same memory. Use measure.ps1 or measure.sh, or stop it first.")
    except httpx.HTTPError:
        pass
    found = run(args)
    if args.save and args.config:
        update_json(args.config, lambda cfg: cfg.update(found))
        print("Saved. They apply when the server starts.")
    elif args.config:
        now = read_json(args.config)
        print("Now: " + ", ".join(f"{k} {str(now.get(k, 'automatic')).lower()}" for k in found)
              + ". Run it again with -Save (measure.ps1) or --save to use the new ones.")
