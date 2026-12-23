"""An update that changes neither the model nor how it is started keeps the engines (llama-server) running:
the new server takes them over, so nobody waits for the model to load again. Windows PC mode only.

Windows ends the engines when the last process that has a handle to their job is gone (backends.py). During an
update the port's helper (handover.py) gets one, and passes one on to the new server. So whoever fails on the way,
the engines never stay behind. On Linux they end with the server: its supervisor and systemd see to that.
"""
import functools
import hashlib
import inspect
import os
import subprocess

from . import backends, draft, handover, tuning

SETTINGS = {"chat": ("gpu_layers", "threads", "ctx", "parallel", "kv_cache", "llama_args", "prompt_cache_mb", "draft",
                     "batch_size", "ubatch_size", "auto_batch", "auto_ctx", "adaptive_draft", "first_token_timeout",
                     "idle_timeout", "log_dir"),
            "embed": ("gpu_layers", "threads", "log_dir")}
FILES = {"chat": ("llama_server", "model", "mmproj", "draft_model"), "embed": ("llama_server", "embed_model")}


@functools.lru_cache(1)
def recipe() -> str:
    """Changes with any code that decides how an engine is started, so a new version's changes there take effect."""
    from .embeddings import EmbedHolder
    parts = (backends.LlamaServerBackend.__init__, backends.load_backend, backends.prompt_cache_mb, EmbedHolder._load,
             tuning, draft)
    return hashlib.sha256("".join(map(inspect.getsource, parts)).encode()).hexdigest()


def wish(kind, args) -> dict:
    """What an engine is started for: the settings and the files as they are now."""
    out = {name: getattr(args, name, None) for name in SETTINGS[kind]}
    if kind == "chat":
        out["draft_depth"] = getattr(args, "draft_depth", draft.DRAFT_N_MAX)
    for name in FILES[kind]:
        path = getattr(args, name, None) or None
        try:
            st = os.stat(path) if path else None
        except OSError:
            st = None
        out[name] = [path and os.path.normcase(os.path.abspath(path)), st and st.st_size, st and st.st_mtime_ns]
    return out


def difference(kind, args, engine) -> str:
    """Why this engine isn't what the server would start now; "" if it is."""
    if engine["recipe"] != recipe():
        return "the new version starts it differently"
    now, state = wish(kind, args), engine["state"]
    changed = [k for k in now if now[k] != engine["wish"].get(k)]
    if changed:
        return "changed: " + ", ".join(changed)
    if kind == "chat" and (state["ctx"] != args.ctx or state["kv_cache"] not in (args.kv_cache, "f16")
                           or state["draft"]["use"] != backends.draft_plan(args)["use"]):
        return "it runs with less than the settings ask for"    # memory was short when it started: try again
    # (f16 is what a model gets that doesn't work with a smaller cache; that wouldn't change.)
    return ""


# ------------------------------------------------------------------ the running server
_offered = []


def offer(pid, model, embedder) -> dict:
    """What handover.offer() tells the helper (process `pid`) about the engines."""
    _offered[:] = []
    if os.name != "nt" or not backends._JOB:
        return {}
    found = []
    for kind, holder in (("chat", model), ("embed", embedder)):
        b = getattr(holder, "backend", None)
        if isinstance(b, backends.LlamaServerBackend) and b.wish and b.proc.poll() is None:
            try:
                Process(b.proc.pid, backends._JOB[1])
            except OSError:     # not in the job, so nothing would end it: it ends with this server
                continue
            state = {k: v for k, v in vars(b).items() if not k.startswith("_")
                     and k not in ("proc", "client", "draft_window", "wish", "handed")}
            found.append({"kind": kind, "pid": b.proc.pid, "wish": b.wish, "recipe": recipe(), "state": state,
                          "draft_depth": b.draft_window.depth if b.draft_window else None})
            _offered.append(b)
    try:
        return {"engines": found, "job": handover.give_handle(backends._JOB[1], pid)} if found else {}
    except OSError:     # e.g. the installer runs with fewer rights: the new server loads the model itself
        _offered[:] = []
        return {}


def handed(given):
    """True: the offered engines go on without this server. False: the helper is gone, they end with it again."""
    for b in _offered:
        b.handed = given


# ------------------------------------------------------------------ the new server
class Process:
    """What the server uses of subprocess.Popen, for an engine that another server started."""

    def __init__(self, pid, job):
        import _winapi
        import ctypes
        self.api, self.pid, self.returncode = _winapi, pid, None
        self._handle = _winapi.OpenProcess(0x101001, False, pid)    # wait, query, terminate
        inside = ctypes.c_int()
        ctypes.WinDLL("kernel32").IsProcessInJob(ctypes.c_void_p(self._handle), ctypes.c_void_p(job), ctypes.byref(inside))
        if not inside:  # another program has the number by now
            _winapi.CloseHandle(self._handle)
            raise OSError("not our engine")

    def wait(self, timeout):
        if self.returncode is None:
            if self.api.WaitForSingleObject(self._handle, int(timeout * 1000)):
                raise subprocess.TimeoutExpired("llama-server", timeout)
            self.returncode = self.api.GetExitCodeProcess(self._handle)
        return self.returncode

    def poll(self):
        try:
            return self.wait(0)
        except subprocess.TimeoutExpired:
            return None

    def terminate(self):
        try:
            self.api.TerminateProcess(self._handle, 1)
        except OSError:     # it is ending already
            pass

    kill = terminate


def take(args) -> dict:
    """{"chat": engine, "embed": engine}: those this server would start just the same. The others are ended."""
    ready = {}
    job, engines = handover.take_engines(args.log_dir) if os.name == "nt" and args.log_dir else (None, [])
    if not job:
        return ready
    backends.use_job(job)
    for engine in engines:
        try:
            proc = Process(engine["pid"], job)
        except OSError:
            continue    # it has ended
        try:
            kind = engine["kind"]
            why = difference(kind, args, engine)
            if not why:
                b = backends.LlamaServerBackend.running(engine["state"], proc, engine["draft_depth"])
                b.wish = engine["wish"]
                if b.client.get(b.base + "/health", timeout=5).status_code == 200:
                    ready[kind] = b
                    print("Still loaded from before the update:", b.name)
                    continue
                why = "it doesn't answer"
        except Exception as e:
            why = repr(e)
        print(f"Loading the model again ({why})")
        proc.terminate()
        try:
            proc.wait(10)   # its memory is free then
        except subprocess.TimeoutExpired:
            pass
    return ready
