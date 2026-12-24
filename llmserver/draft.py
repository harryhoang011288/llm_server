"""Draft model (speculative decoding): a small model of the same family guesses the next few words
and the main model checks them all in one step, which is cheap on a GPU. Accepted guesses come out
together, so replies stream faster; the text is the same as without a draft.

plan() decides at every engine start whether the draft is used, and says why not in plain words
(Settings and the self-check page show it). The engine is started with draft_args()."""

import os
import struct
import threading
from typing import Optional

# Draft settings for llama-server (b8xxx+ flag names). n_max: words guessed per step; p_min: stop
# guessing once the draft is less sure than this. Chosen from measurements (TECHNICAL.md §31).
DRAFT_N_MAX = 16
DRAFT_P_MIN = 0.75
SIZE_RATIO = 4          # the draft must be at most a quarter of the main model's file size
VOCAB_SLACK = 128       # llama.cpp allows this much difference in vocabulary size

# The draft the installers fetch for GPU presets that have room for it (models.VRAM_PRESETS).
DRAFT_REPO, DRAFT_FILE = "unsloth/Qwen3.5-0.8B-GGUF", "Qwen3.5-0.8B-Q8_0.gguf"

_T = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}
_cache, _lock = {}, threading.Lock()


def gguf_info(path: str, brief: bool = False) -> Optional[dict]:
    """What plan() and models.vision_file() need from a GGUF file's header: architecture, tokenizer, experts, size.
    `brief` stops before the tokenizer, which takes nearly all the time.
    None if the file is missing or not a GGUF file. Cached per (path, size, mtime)."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (os.path.abspath(path), st.st_size, st.st_mtime, brief)
    with _lock:
        if key in _cache:
            return _cache[key]
    info = _read_header(path, brief)
    if info is not None:
        info["size"] = st.st_size
    with _lock:
        _cache[key] = info
    return info


def _read_header(path: str, brief: bool = False) -> Optional[dict]:
    def rd(f, fmt):
        n = struct.calcsize("<" + fmt)
        b = f.read(n)
        if len(b) != n:
            raise ValueError("truncated")
        return struct.unpack("<" + fmt, b)

    def rstr(f, keep=True):
        (n,) = rd(f, "Q")
        if n > 1 << 24:
            raise ValueError("bad string")
        if not keep:
            f.seek(n, 1)
            return None
        return f.read(n).decode("utf-8", "replace")

    def rval(f, t):
        if t == 8:
            return rstr(f)
        if t == 9:
            at, n = rd(f, "IQ")
            if at == 8:  # an array of strings (the vocabulary): count it, skip the text
                for _ in range(n):
                    rstr(f, keep=False)
                return ("array", n)
            if at not in _T:
                raise ValueError("bad array")
            f.seek(struct.calcsize("<" + _T[at]) * n, 1)
            return ("array", n)
        if t not in _T:
            raise ValueError("bad type")
        return rd(f, _T[t])[0]

    try:
        with open(path, "rb") as f:
            if f.read(4) != b"GGUF":
                return None
            _ver, _n_tensors, n_kv = rd(f, "IQQ")
            kv = {}
            for _ in range(min(n_kv, 100000)):
                k = rstr(f)
                if brief and k.startswith("tokenizer.") and any(x.endswith(".embedding_length") for x in kv):
                    break
                (t,) = rd(f, "I")
                kv[k] = rval(f, t)
    except (OSError, ValueError, struct.error):
        return None
    arch = kv.get("general.architecture")
    tokens = kv.get("tokenizer.ggml.tokens")
    return {"arch": arch, "name": kv.get("general.name"),
            "tokenizer": (kv.get("tokenizer.ggml.model"), kv.get("tokenizer.ggml.pre"),
                          kv.get("tokenizer.ggml.bos_token_id"), kv.get("tokenizer.ggml.eos_token_id")),
            "vocab": tokens[1] if isinstance(tokens, tuple) else None,
            "experts": kv.get(f"{arch}.expert_count") or 0, "width": kv.get(f"{arch}.embedding_length"),
            # Vision files say which width they were made for (older ones without this type mean something else by it).
            "for_width": kv.get("clip.vision.projection_dim") if kv.get("general.type") == "mmproj" else None}


def plan(model: str, draft: Optional[str], device: str, enabled: bool = True) -> dict:
    """Whether the engine should use this draft model with this main model:
    {"use": bool, "model": draft file name or None, "reason": why not (plain words), or ""}."""
    name = os.path.basename(draft) if draft else None
    off = lambda reason: {"use": False, "model": name, "reason": reason}
    if not draft:
        return off("No draft model is set up.")
    if not enabled:
        return off("Turned off in Settings.")
    if not os.path.isfile(draft):
        return off(f"The draft model file is missing ({name}).")
    if os.path.abspath(draft) == os.path.abspath(model):
        return off("The draft model is the main model itself.")
    d, m = gguf_info(draft), gguf_info(model)
    if not d:
        return off(f"{name} isn't a readable GGUF model file.")
    if not m:
        return off("The main model's file couldn't be read, so the draft can't be checked against it.")
    main = os.path.basename(model)
    if (d["tokenizer"] != m["tokenizer"] or d["vocab"] is None or m["vocab"] is None
            or abs(d["vocab"] - m["vocab"]) > VOCAB_SLACK):
        return off(f"{name} isn't from the same model family as {main} (their vocabularies differ), "
                   "so it can't guess words for it.")
    if d["size"] * SIZE_RATIO > m["size"]:
        return off(f"{name} is too big next to {main} to save time "
                   f"(a draft should be at most a quarter of the main model's size).")
    if m["experts"]:
        return off(f"{main} is a mixture-of-experts model: it already reads only a small part of "
                   "itself for each word, so a draft model doesn't make it faster.")
    if device == "cpu":  # measured: 9B +28% on average, 4B about even; plain prose gets slower (§31)
        return {"use": True, "model": name, "reason": "", "note": "On the processor a draft speeds up code, "
                "lists and tables but slows plain prose a little; compare the speed shown under replies."}
    return {"use": True, "model": name, "reason": ""}


def draft_args(draft: str, kv_cache: str = "f16", gpu: bool = True, depth: int = DRAFT_N_MAX) -> list:
    """llama-server options that turn the draft on (on a GPU it runs fully there; on the processor
    it stays there too), with the same KV cache type as the main model."""
    args = ["-md", draft, "--spec-type", "draft-simple", "-ngld", "99" if gpu else "0",
            "--spec-draft-n-max", str(depth), "--spec-draft-p-min", str(DRAFT_P_MIN)]
    if kv_cache != "f16":
        args += ["-ctkd", kv_cache, "-ctvd", kv_cache]
    return args
