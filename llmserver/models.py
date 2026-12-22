"""Hardware detection, VRAM/CPU presets, llama.cpp release picking, ModelManager."""

import os
from pathlib import Path
import re
import subprocess
import threading
import time
import uuid
from typing import TYPE_CHECKING, List, Optional

from .accounts import update_json
from .draft import DRAFT_FILE, DRAFT_REPO


if TYPE_CHECKING:  # only named in a quoted type hint
    from .backends import ModelHolder


HF_ENDPOINT = os.environ.get("HF_ENDPOINT", "https://huggingface.co").rstrip("/")
_SPLIT = re.compile(r"-\d{5}-of-\d{5}\.gguf$", re.I)


def gpu_memory():
    """(used_gb, total_gb) of the first NVIDIA GPU, or None."""
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, creationflags=flags).stdout
        used, total = [float(x) for x in out.strip().splitlines()[0].split(",")]
        return round(used / 1024, 1), round(total / 1024, 1)
    except Exception:
        return None


def system_memory() -> Optional[float]:
    """Total RAM in GB (Linux and Windows), or None."""
    try:
        if os.name == "nt":
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = MEMORYSTATUSEX()
            m.dwLength = ctypes.sizeof(m)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
                return round(m.ullTotalPhys / 1024**3, 1)
            return None
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return round(int(line.split()[1]) / 1024**2, 1)
    except Exception:
        pass
    return None


def physical_cores() -> int:
    """CPU cores without hyper-threading twins (what llama.cpp uses by default), at least 1."""
    try:
        if os.name != "nt":
            seen = set()
            core = phys = None
            with open("/proc/cpuinfo") as f:
                for line in f:
                    if line.startswith("physical id"):
                        phys = line.split(":")[1].strip()
                    elif line.startswith("core id"):
                        core = line.split(":")[1].strip()
                    elif not line.strip() and core is not None:
                        seen.add((phys, core))
                        core = phys = None
            if core is not None:
                seen.add((phys, core))
            if seen:
                return len(seen)
    except OSError:
        pass
    n = os.cpu_count() or 2
    return max(1, n // 2 if n > 2 else n)


def cpu_thread_limit(root=Path("/sys/fs/cgroup"), membership=Path("/proc/self/cgroup")) -> int:
    """Cap automatic CPU inference under Linux quotas. Zero leaves llama.cpp in charge."""
    if not hasattr(os, "sched_getaffinity"):
        return 0
    cores = physical_cores()
    limits = [cores]
    try:
        limits.append(len(os.sched_getaffinity(0)))
    except OSError:
        pass
    # A cgroup namespace may expose only its root. Also check visible v2
    # ancestors since a child can say "max" while its parent throttles it.
    group = root
    try:
        for line in membership.read_text().splitlines():
            if line.startswith("0::/"):
                relative = Path(line[4:])
                if not relative.is_absolute() and ".." not in relative.parts:
                    group = root / relative
                break
    except (OSError, UnicodeError):
        pass
    while True:
        try:
            quota, period = (group / "cpu.max").read_text().split()
            if quota != "max" and int(quota) > 0 and int(period) > 0:
                limits.append(max(1, int(quota) // int(period)))
        except (OSError, ValueError):
            pass
        if group == root:
            break
        group = group.parent
    cap = min(limits)
    return cap if 0 < cap < cores else 0


def detect_hardware() -> dict:
    """What the installers use to pick defaults: NVIDIA GPU memory if there is one, else the CPU."""
    gpu = gpu_memory()
    return {"device": "gpu" if gpu else "cpu", "vram_mb": int(gpu[1] * 1024) if gpu else 0,
            "ram_mb": int((system_memory() or 0) * 1024), "cores": physical_cores(),
            "logical_cpus": os.cpu_count() or 1}


def fit_label(size_bytes: int, vram_gb: Optional[float], vision: bool = False, device: str = "gpu") -> str:
    """Rough guess whether a model file fits in GPU memory (or, without a GPU, in RAM) with some context."""
    if not vram_gb:
        return "unknown"
    need = size_bytes / 1024**3 + 1.2 + (0.9 if vision else 0)
    if device == "cpu":  # RAM: leave room for the system, the server and the embedding model
        budget = vram_gb - 2.5
        if need <= budget * 0.85:
            return "fits"
        return "tight" if need <= budget else "too big"
    if need <= vram_gb:
        return "fits"
    if need <= vram_gb + 2.5:
        return "tight"  # works with some layers on the CPU, slower
    return "too big"


# Starting points chosen from the GPU's memory (used by the installer; its own options win).
# Cloud GPUs are usually 16 GB (T4, V100) or 24 GB (L4, A10G, A10); a home RTX 3070 has 8 GB.
# Qwen3.5 mixes full attention with linear attention, so its KV cache is small for the context
# (f16 per token: 9B 32 KiB, 27B 64 KiB, 35B-A3B 20 KiB), and it is kept at 8 bits (q8_0, about half),
# so the presets above 8 GB hold twice the context they did with f16 in the same memory. 8 GB stays
# at 16K: the 9B with its vision file was already tight there; q8_0 gives it some room instead.
# "draft": the installer also fetches the draft model (draft.py, ~0.8 GB) where there is room for it:
# not on 8 GB (the 9B model and its vision file nearly fill it) and not for the 35B-A3B MoE model.
HF_RESOLVE = "https://huggingface.co/{repo}/resolve/main/{file}"
VRAM_PRESETS = [  # (minimum VRAM in GB, preset); the first that fits wins
    (36, {"label": "40 GB or more", "repo": "unsloth/Qwen3.5-35B-A3B-GGUF",
          "file": "Qwen3.5-35B-A3B-Q4_K_M.gguf", "ctx": 131072, "parallel": 4}),
    (22, {"label": "24 GB", "repo": "unsloth/Qwen3.5-27B-GGUF",
          "file": "Qwen3.5-27B-Q4_K_M.gguf", "ctx": 65536, "parallel": 4, "draft": True}),
    (15, {"label": "16 GB", "repo": "unsloth/Qwen3.5-9B-GGUF",
          "file": "Qwen3.5-9B-Q8_0.gguf", "ctx": 65536, "parallel": 4, "draft": True}),
    (11, {"label": "12 GB", "repo": "unsloth/Qwen3.5-9B-GGUF",
          "file": "Qwen3.5-9B-Q4_K_M.gguf", "ctx": 65536, "parallel": 2, "draft": True}),
    (0, {"label": "8 GB", "repo": "unsloth/Qwen3.5-9B-GGUF",
         "file": "Qwen3.5-9B-Q4_K_M.gguf", "ctx": 16384, "parallel": 2}),
]


# Without an NVIDIA GPU the engine runs on the CPU: speed (tokens per second) is roughly memory
# bandwidth / model size, so small models are the sensible default. Picked from RAM and cores.
CPU_PRESETS = [  # (minimum RAM in GB, minimum physical cores, preset); the first that fits wins
    (24, 12, {"label": "CPU, 24 GB+ RAM, 12+ cores", "repo": "unsloth/Qwen3.5-9B-GGUF",
              "file": "Qwen3.5-9B-Q4_K_M.gguf", "ctx": 16384, "parallel": 2}),
    (12, 4, {"label": "CPU, 12 GB+ RAM", "repo": "unsloth/Qwen3.5-4B-GGUF",
             "file": "Qwen3.5-4B-Q4_K_M.gguf", "ctx": 16384, "parallel": 2}),
    (6, 1, {"label": "CPU, 6 GB+ RAM", "repo": "unsloth/Qwen3.5-4B-GGUF",
            "file": "Qwen3.5-4B-Q4_K_M.gguf", "ctx": 8192, "parallel": 1}),
    (0, 1, {"label": "CPU, small RAM", "repo": "unsloth/Qwen3.5-2B-GGUF",
            "file": "Qwen3.5-2B-Q4_K_M.gguf", "ctx": 8192, "parallel": 1}),
]
CPU_FALLBACK = ("unsloth/Qwen3.5-2B-GGUF", "Qwen3.5-2B-Q4_K_M.gguf")


def recommend_cpu_settings(ram_mb: int, cores: int) -> dict:
    """Model, context and replies-at-once for a machine without an NVIDIA GPU."""
    gb = max(0, int(ram_mb)) / 1024
    preset = next(p for floor, c, p in CPU_PRESETS if gb >= floor - 0.5 and max(1, int(cores)) >= c)
    repo = preset["repo"]
    return {"device": "cpu", "ram_gb": round(gb, 1), "cores": int(cores), "label": preset["label"],
            "ctx": preset["ctx"], "parallel": preset["parallel"], "gpu_layers": 0,
            "model_url": HF_RESOLVE.format(repo=repo, file=preset["file"]), "draft_url": "",
            "vision_urls": [HF_RESOLVE.format(repo=repo, file=f) for f in ("mmproj-BF16.gguf", "mmproj-F16.gguf")],
            "fallback_url": HF_RESOLVE.format(repo=CPU_FALLBACK[0], file=CPU_FALLBACK[1])}


def recommend_settings(vram_mb: int) -> dict:
    """Model, context and replies-at-once for a GPU with this much memory (in MB)."""
    gb = max(0, int(vram_mb)) / 1024
    preset = next(p for floor, p in VRAM_PRESETS if gb >= floor - 0.5)  # 16 GB cards report ~15.9
    repo = preset["repo"]
    return {"device": "gpu", "vram_gb": round(gb, 1), "label": preset["label"], "ctx": preset["ctx"],
            "parallel": preset["parallel"], "model_url": HF_RESOLVE.format(repo=repo, file=preset["file"]),
            "draft_url": HF_RESOLVE.format(repo=DRAFT_REPO, file=DRAFT_FILE) if preset.get("draft") else "",
            "vision_urls": [HF_RESOLVE.format(repo=repo, file=f) for f in ("mmproj-BF16.gguf", "mmproj-F16.gguf")],
            "fallback_url": HF_RESOLVE.format(repo="unsloth/Qwen3.5-9B-GGUF", file="Qwen3.5-9B-Q4_K_M.gguf")}


# Official llama.cpp release builds (github.com/ggml-org/llama.cpp/releases). Not every bNNNN tag
# has a release with files, so the installers pick from the release list (or use the latest release).
ENGINE_DL = "https://github.com/ggml-org/llama.cpp/releases/download/{tag}/{name}"


def engine_asset_names(tag: str, system: str, device: str, cuda: str = "", arch: str = "x64") -> dict:
    """File names of one engine build: {"main": ..., "cudart": ... or None}."""
    if system == "windows":
        if device == "cpu":
            return {"main": f"llama-{tag}-bin-win-cpu-{arch}.zip", "cudart": None}
        return {"main": f"llama-{tag}-bin-win-cuda-{cuda}-{arch}.zip", "cudart": f"cudart-llama-bin-win-cuda-{cuda}-{arch}.zip"}
    if device == "cpu":
        return {"main": f"llama-{tag}-bin-ubuntu-{arch}.tar.gz", "cudart": None}
    return {"main": f"llama-{tag}-bin-ubuntu-cuda-{cuda}-{arch}.tar.gz",
            "cudart": f"cudart-llama-{tag}-bin-ubuntu-cuda-{cuda}-{arch}.tar.gz"}


def cuda_major_for_driver(driver_major: int) -> int:
    """CUDA 13 builds need an R580+ driver; older drivers get the CUDA 12 build."""
    return 13 if driver_major >= 580 else 12


def pick_engine(releases: list, system: str, device: str, driver_major: int = 0, arch: str = "x64") -> Optional[dict]:
    """Newest release with the right build: {"tag", "label", "main", "cudart"} (URLs), or None.
    system: windows | linux; device: gpu | cpu. GPU builds: the newest CUDA version with the
    driver's major (13 or 12), else the newest 12.x; each needs its CUDA runtime file too."""
    plat = "win" if system == "windows" else "ubuntu"
    ext = r"\.zip" if system == "windows" else r"\.tar\.gz"
    vkey = lambda v: tuple(int(x) for x in v.split("."))
    for rel in releases:
        if rel.get("draft"):  # (llama.cpp marks every build as a pre-release, so those count)
            continue
        assets = {a.get("name", ""): a.get("browser_download_url", "") for a in rel.get("assets", [])}
        tag = rel.get("tag_name", "")
        if device == "cpu":
            name = engine_asset_names(tag, system, "cpu", arch=arch)["main"]
            if name in assets:
                return {"tag": tag, "label": f"{tag} cpu", "main": assets[name], "cudart": None}
            continue
        found = []
        for name in assets:
            m = re.match(rf"^llama-(b\d+)-bin-{plat}-cuda-(?:cu)?(\d+(?:\.\d+)+)-{arch}{ext}$", name)
            if not m:
                continue
            ver = m.group(2)
            cud = next((n for n in assets if re.match(
                rf"^cudart-.*{plat}-cuda-(?:cu)?{re.escape(ver)}-{arch}{ext}$", n)), None)
            if cud:
                found.append({"tag": tag, "ver": ver, "main": assets[name], "cudart": assets[cud]})
        for major in (cuda_major_for_driver(driver_major), 12):
            same = sorted((f for f in found if f["ver"].split(".")[0] == str(major)),
                          key=lambda f: vkey(f["ver"]), reverse=True)
            if same:
                f = same[0]
                return {"tag": tag, "label": f"{tag} cuda-{f['ver']}", "main": f["main"], "cudart": f["cudart"]}
    return None


# Used when the GitHub API can't be reached (e.g. rate limits): known CUDA versions per platform.
ENGINE_CUDA_VERSIONS = {"windows": {13: "13.5", 12: "12.4"}, "linux": {13: "13.5", 12: "12.8"}}


def engine_for_tag(tag: str, system: str, device: str, driver_major: int = 0, arch: str = "x64") -> dict:
    """The same result as pick_engine for a release tag given by hand (no API needed)."""
    if device == "cpu":
        n = engine_asset_names(tag, system, "cpu", arch=arch)
        label = f"{tag} cpu"
    else:
        cuda = ENGINE_CUDA_VERSIONS[system][cuda_major_for_driver(driver_major)]
        n = engine_asset_names(tag, system, "gpu", cuda, arch)
        label = f"{tag} cuda-{cuda}"
    return {"tag": tag, "label": label, "main": ENGINE_DL.format(tag=tag, name=n["main"]),
            "cudart": ENGINE_DL.format(tag=tag, name=n["cudart"]) if n["cudart"] else None}


class ModelManager:
    """Lists, downloads, switches and deletes GGUF models in one folder."""

    def __init__(self, holder: "ModelHolder", models_dir: str, config_path: Optional[str]):
        self.holder = holder
        self.dir = os.path.abspath(models_dir)
        os.makedirs(self.dir, exist_ok=True)
        self.config_path = config_path
        self.downloads = {}
        self._vram = None

    # ---- helpers
    @property
    def device(self) -> str:
        args = getattr(self.holder, "args", None)
        return "cpu" if getattr(args, "gpu_layers", -1) == 0 else "gpu"

    @property
    def vram_total(self):
        """GPU memory in GB, or RAM when the engine runs on the CPU (what models must fit in)."""
        if self._vram is None:
            if self.device == "cpu":
                self._vram = system_memory() or 0
            else:
                m = gpu_memory()
                self._vram = m[1] if m else 0
        return self._vram or None

    def safe_path(self, path: str) -> str:
        full = os.path.abspath(os.path.join(self.dir, path))
        if os.path.commonpath([full, self.dir]) != self.dir:
            raise ValueError("Path is outside the models folder")
        return full

    @staticmethod
    def find_mmproj(folder: str) -> Optional[str]:
        try:
            names = sorted(n for n in os.listdir(folder)
                           if n.lower().startswith("mmproj") and n.lower().endswith(".gguf"))
        except OSError:
            return None
        return os.path.join(folder, names[0]) if names else None

    @property
    def can_switch(self) -> bool:
        return self.holder.args.model != "echo"

    # ---- local models
    def local_models(self) -> List[dict]:
        active = os.path.abspath(self.holder.args.model) if self.can_switch else None
        dm = getattr(self.holder.args, "draft_model", None) if self.can_switch else None
        draft = os.path.abspath(dm) if dm else None
        out = []
        for root, dirs, files in os.walk(self.dir):
            dirs[:] = [d for d in dirs if d.lower() != "embeddings"]  # not chat models
            if os.path.relpath(root, self.dir).count(os.sep) >= 1:
                dirs[:] = []  # at most one folder level deep
            for n in files:
                low = n.lower()
                if not low.endswith(".gguf") or low.startswith("mmproj"):
                    continue
                if _SPLIT.search(n) and not re.search(r"-00001-of-\d{5}\.gguf$", n, re.I):
                    continue
                full = os.path.join(root, n)
                out.append({
                    "path": os.path.relpath(full, self.dir).replace(os.sep, "/"),
                    "name": n,
                    "folder": os.path.relpath(root, self.dir).replace(os.sep, "/"),
                    "size": os.path.getsize(full),
                    "active": full == active,
                    "draft": full == draft,  # the draft model (draft.py), if set
                    "vision": bool(self.find_mmproj(root)),
                })
        return sorted(out, key=lambda m: (not m["active"], m["name"].lower()))

    def save_config(self):
        if not self.config_path:
            return
        update_json(self.config_path, lambda cfg: cfg.update(model=os.path.abspath(self.holder.args.model),
                                                             mmproj=self.holder.args.mmproj or ""))

    def activate(self, path: str):
        if not self.can_switch:
            raise ValueError("Switching isn't available in echo mode")
        full = self.safe_path(path)
        if not os.path.isfile(full):
            raise ValueError("Model file not found")
        if self.holder.status == "loading":
            raise ValueError("A model is still loading; try again when it's ready")
        mm = self.find_mmproj(os.path.dirname(full)) if self.holder.args.llama_server else None
        self.holder.switch(full, mm)
        self.save_config()

    def delete(self, path: str):
        full = self.safe_path(path)
        if self.can_switch and full == os.path.abspath(self.holder.args.model):
            raise ValueError("Can't delete the model in use; switch to another one first")
        if not os.path.isfile(full):
            raise ValueError("Model file not found")
        os.remove(full)
        folder = os.path.dirname(full)
        if folder != self.dir:  # clean up a download folder left with only vision files
            rest = [n for n in os.listdir(folder) if n.lower().endswith(".gguf")
                    and not n.lower().startswith("mmproj")]
            if not rest:
                for n in os.listdir(folder):
                    os.remove(os.path.join(folder, n))
                os.rmdir(folder)

    # ---- downloads
    def start_download(self, repo: str, file: str) -> str:
        if not re.fullmatch(r"[\w.\-]+/[\w.\-]+", repo) or ".." in file or not file.lower().endswith(".gguf"):
            raise ValueError("Invalid repo or file name")
        folder = self.safe_path(repo.replace("/", "__"))
        dest = os.path.join(folder, os.path.basename(file))
        for d in self.downloads.values():
            if d["dest"] == dest and d["status"] in ("queued", "downloading"):
                return d["id"]
        did = uuid.uuid4().hex[:8]
        self.downloads[did] = {"id": did, "repo": repo, "file": file, "dest": dest,
                               "name": os.path.basename(file), "status": "queued",
                               "done": 0, "total": 0, "speed": 0, "error": None,
                               "cancel": threading.Event()}
        threading.Thread(target=self._download, args=(did,), daemon=True).start()
        return did

    def _download(self, did: str):
        import httpx
        d = self.downloads[did]
        url = f"{HF_ENDPOINT}/{d['repo']}/resolve/main/{d['file']}"
        part = d["dest"] + ".part"
        os.makedirs(os.path.dirname(d["dest"]), exist_ok=True)
        headers = {"User-Agent": "llm-server"}
        if os.environ.get("HF_TOKEN"):
            headers["Authorization"] = f"Bearer {os.environ['HF_TOKEN']}"
        have = os.path.getsize(part) if os.path.exists(part) else 0
        if have:
            headers["Range"] = f"bytes={have}-"
        try:
            d["status"] = "downloading"
            with httpx.stream("GET", url, headers=headers, follow_redirects=True,
                              timeout=httpx.Timeout(60, connect=20)) as r:
                if r.status_code == 416:  # already complete
                    pass
                elif r.status_code not in (200, 206):
                    raise RuntimeError(f"HTTP {r.status_code}")
                else:
                    if r.status_code == 200:
                        have = 0  # server ignored the range: start over
                    d["total"] = have + int(r.headers.get("content-length", 0))
                    d["done"] = have
                    t_last, b_last = time.time(), have
                    with open(part, "ab" if have else "wb") as f:
                        for chunk in r.iter_bytes(1024 * 1024):
                            if d["cancel"].is_set():
                                d["status"] = "cancelled"
                                return
                            f.write(chunk)
                            d["done"] += len(chunk)
                            now = time.time()
                            if now - t_last >= 1:
                                d["speed"] = (d["done"] - b_last) / (now - t_last)
                                t_last, b_last = now, d["done"]
            with open(part, "rb") as f:
                if f.read(4) != b"GGUF":
                    raise RuntimeError("Downloaded file is not a valid GGUF model")
            os.replace(part, d["dest"])
            d["status"], d["done"] = "done", d["total"] or os.path.getsize(d["dest"])
        except Exception as e:
            d["status"], d["error"] = "error", str(e)

    def cancel(self, did: str):
        d = self.downloads.get(did)
        if d:
            d["cancel"].set()
            part = d["dest"] + ".part"
            if d["status"] in ("queued", "downloading", "error"):
                d["status"] = "cancelled"
                threading.Timer(1.5, lambda: os.path.exists(part) and os.remove(part)).start()

    def download_list(self) -> List[dict]:
        return [{k: v for k, v in d.items() if k != "cancel"} for d in self.downloads.values()
                if d["status"] != "cancelled"]

    # ---- Hugging Face
    async def hf_get(self, path: str, params=None):
        import httpx
        headers = {"User-Agent": "llm-server"}
        if os.environ.get("HF_TOKEN"):
            headers["Authorization"] = f"Bearer {os.environ['HF_TOKEN']}"
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as c:
            r = await c.get(HF_ENDPOINT + path, params=params, headers=headers)
            r.raise_for_status()
            return r.json()

    async def hf_search(self, q: str) -> List[dict]:
        data = await self.hf_get("/api/models", {"search": q, "filter": "gguf", "sort": "downloads",
                                                 "direction": "-1", "limit": "25"})
        return [{"id": m.get("id") or m.get("modelId"), "downloads": m.get("downloads", 0),
                 "likes": m.get("likes", 0)} for m in data]

    async def hf_files(self, repo: str) -> dict:
        if not re.fullmatch(r"[\w.\-]+/[\w.\-]+", repo):
            raise ValueError("Invalid repo name")
        items = await self.hf_get(f"/api/models/{repo}/tree/main", {"recursive": "true"})
        vram = self.vram_total
        files, mmproj = [], []
        for it in items:
            p = it.get("path", "")
            if it.get("type") != "file" or not p.lower().endswith(".gguf"):
                continue
            size = (it.get("lfs") or {}).get("size") or it.get("size") or 0
            if os.path.basename(p).lower().startswith("mmproj"):
                mmproj.append({"path": p, "size": size})
            elif not _SPLIT.search(p):
                files.append({"path": p, "size": size})
        for f in files:
            f["fit"] = fit_label(f["size"], vram, device=self.device)
        files.sort(key=lambda f: f["size"])
        mmproj.sort(key=lambda f: (0 if re.search(r"f16", f["path"], re.I) else 1, f["size"]))
        cpu = self.device == "cpu"
        return {"repo": repo, "files": files, "mmproj": mmproj[:1], "device": self.device,
                "vram_gb": None if cpu else vram, "ram_gb": vram if cpu else None}
