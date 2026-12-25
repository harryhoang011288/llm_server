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
from .draft import DRAFT_FILE, DRAFT_REPO, gguf_info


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


def fit_label(size_bytes: int, vram_gb: Optional[float], device: str = "gpu") -> str:
    """Rough guess whether a model file, or it and its vision file, fits in GPU memory (without a GPU: in RAM) with some context."""
    if not vram_gb:
        return "unknown"
    need = size_bytes / 1024**3 + 1.2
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


VISION_FILES = ("mmproj-BF16.gguf", "mmproj-F16.gguf")  # their names in the presets' repositories


def vision_file(model: str) -> Optional[str]:
    """The vision file (mmproj*.gguf) next to this model. One that was made for another model is skipped,
    because the engine doesn't start with it."""
    folder = os.path.dirname(model)
    try:
        names = sorted(n for n in os.listdir(folder) if n.lower().startswith("mmproj") and n.lower().endswith(".gguf"))
    except OSError:
        return None
    for path in (os.path.join(folder, n) for n in names):
        made_for = (gguf_info(path, brief=True) or {}).get("for_width")
        width = made_for and (gguf_info(model, brief=True) or {}).get("width")
        if not width or width == made_for:
            return path
    return None


def vision_urls(model: str, url: str = "") -> List[str]:
    """Where this model's own vision file can be: in the repository it came from. `url`: it was downloaded from
    there just now. Without it, the folder is named after the repository, or a preset has the same file name."""
    folder, name = os.path.split(os.path.abspath(model))
    base = re.match(r"https://huggingface\.co/[^/]+/[^/]+/resolve/[^/]+/", url)
    if url:
        return [base[0] + f for f in VISION_FILES] if base else []
    owner, found, repo = os.path.basename(folder).partition("__")
    repo = f"{owner}/{repo}" if found else next(
        (p["repo"] for *_, p in VRAM_PRESETS + CPU_PRESETS if p["file"] == name), "")
    return [HF_RESOLVE.format(repo=repo, file=f) for f in VISION_FILES] if repo else []


def recommend_cpu_settings(ram_mb: int, cores: int) -> dict:
    """Model, context and replies-at-once for a machine without an NVIDIA GPU."""
    gb = max(0, int(ram_mb)) / 1024
    preset = next(p for floor, c, p in CPU_PRESETS if gb >= floor - 0.5 and max(1, int(cores)) >= c)
    repo = preset["repo"]
    return {"device": "cpu", "ram_gb": round(gb, 1), "cores": int(cores), "label": preset["label"],
            "ctx": preset["ctx"], "parallel": preset["parallel"], "gpu_layers": 0,
            "model_url": HF_RESOLVE.format(repo=repo, file=preset["file"]), "draft_url": "",
            "vision_urls": [HF_RESOLVE.format(repo=repo, file=f) for f in VISION_FILES],
            "fallback_url": HF_RESOLVE.format(repo=CPU_FALLBACK[0], file=CPU_FALLBACK[1])}


def recommend_settings(vram_mb: int) -> dict:
    """Model, context and replies-at-once for a GPU with this much memory (in MB)."""
    gb = max(0, int(vram_mb)) / 1024
    preset = next(p for floor, p in VRAM_PRESETS if gb >= floor - 0.5)  # 16 GB cards report ~15.9
    repo = preset["repo"]
    return {"device": "gpu", "vram_gb": round(gb, 1), "label": preset["label"], "ctx": preset["ctx"],
            "parallel": preset["parallel"], "model_url": HF_RESOLVE.format(repo=repo, file=preset["file"]),
            "draft_url": HF_RESOLVE.format(repo=DRAFT_REPO, file=DRAFT_FILE) if preset.get("draft") else "",
            "vision_urls": [HF_RESOLVE.format(repo=repo, file=f) for f in VISION_FILES],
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


# The llama.cpp release the installers use, and the SHA-256 of its files (from GitHub's release data).
# To move to a newer one: change both, then run the "install tests" workflow.
ENGINE_TAG = "b13528"
ENGINE_CUDA_VERSIONS = {"windows": {13: "13.5", 12: "12.4"}, "linux": {13: "13.5", 12: "12.8"}}
ENGINE_SHA256 = {
    "cudart-llama-b13528-bin-ubuntu-cuda-12.8-x64.tar.gz":
        "54850295f07c2227224543adb049f99194dc799b8a82d18c32520362d9a3f0d3",
    "cudart-llama-b13528-bin-ubuntu-cuda-13.5-arm64.tar.gz":
        "b680107e6d8b4ae5ea0269dffb306f1409199296fc7c9dff7de202281a0fea4e",
    "cudart-llama-b13528-bin-ubuntu-cuda-13.5-x64.tar.gz":
        "f6cf18d0770fab7c9547ba1f4b30537f1acbb1b39db1789f098b3356ad3f81a8",
    "cudart-llama-bin-win-cuda-12.4-x64.zip":
        "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6",
    "cudart-llama-bin-win-cuda-13.5-x64.zip":
        "c2bf4cc202bfbaaa7a0b75f5082457c3811326947bb216059b72839d844e9cba",
    "llama-b13528-bin-ubuntu-arm64.tar.gz":
        "bf8de5c416a922892f3aabaeb83298d42ffd8efcec188ec5e6f6e2583298c34f",
    "llama-b13528-bin-ubuntu-cuda-12.8-x64.tar.gz":
        "27a9953a58448eb29f90c93b334afffb5f8a03f3f850e8e4945cd686641f56db",
    "llama-b13528-bin-ubuntu-cuda-13.5-arm64.tar.gz":
        "bfe3aa8c396f35bcd26007aebeef6b33470db1e13d4a0c0f94c4536ec14d51b3",
    "llama-b13528-bin-ubuntu-cuda-13.5-x64.tar.gz":
        "e419429f83d70f1f743c86435e698fd9cca71373cdd121fdf2ed4a83d393b91f",
    "llama-b13528-bin-ubuntu-x64.tar.gz":
        "c52f2992d66ee6f05624a51817b9b3a0fe8fd9a8f8aaa9bc74cffd34d15804ab",
    "llama-b13528-bin-win-cpu-x64.zip":
        "d8905ace0685b369a556fa16a517b3b4936eaf1bc50df801f40e886eaabe9346",
    "llama-b13528-bin-win-cuda-12.4-x64.zip":
        "bdbbadc356316fdec8b64a5384bc22fc05472c4d20003bff3536c536613b6613",
    "llama-b13528-bin-win-cuda-13.5-x64.zip":
        "63bafdd18c76eb82427114536513541d085ccefc365ea7704c33e4ab4859507a",
}


def engine_for_tag(tag: Optional[str], system: str, device: str, driver_major: int = 0, arch: str = "x64",
                   installed: str = "") -> dict:
    """The files of one engine build: {"tag", "label", "main", "cudart"} (URLs) and their "main_sha256",
    "cudart_sha256" ("" = unknown: a tag given by hand). system: windows | linux; device: gpu | cpu.
    Without a tag: ENGINE_TAG, or the installed build (its label) if that is a newer one this machine can
    run: CPU for CPU, and for a GPU any CUDA version up to the driver's (drivers run older CUDA builds)."""
    cuda = "" if device == "cpu" else ENGINE_CUDA_VERSIONS[system][cuda_major_for_driver(driver_major)]
    kind = f"cuda-{cuda}" if cuda else "cpu"
    pinned = not tag or tag == ENGINE_TAG
    if not tag:
        tag = ENGINE_TAG
        have = re.fullmatch(r"b(\d+) (?:cpu|cuda-(\d+)(?:\.[\d.]+)?)", installed.strip())
        usable = have and (int(have[2]) <= cuda_major_for_driver(driver_major) if have[2] and cuda
                           else not have[2] and not cuda)
        if usable and int(have[1]) > int(ENGINE_TAG[1:]):
            return {"tag": f"b{have[1]}", "label": installed.strip(), "main": "", "cudart": None,
                    "main_sha256": "", "cudart_sha256": ""}
    n = engine_asset_names(tag, system, device, cuda, arch)
    sha = {k: ENGINE_SHA256.get(v, "") if pinned else "" for k, v in n.items()}
    return {"tag": tag, "label": f"{tag} {kind}", "main": ENGINE_DL.format(tag=tag, name=n["main"]),
            "cudart": ENGINE_DL.format(tag=tag, name=n["cudart"]) if n["cudart"] else None,
            "main_sha256": sha["main"], "cudart_sha256": sha["cudart"]}


class ModelManager:
    """Lists, downloads, switches and deletes GGUF models in one folder."""

    def __init__(self, holder: "ModelHolder", models_dir: str, config_path: Optional[str]):
        self.holder = holder
        self.dir = os.path.abspath(models_dir)
        os.makedirs(self.dir, exist_ok=True)
        self.config_path = config_path
        self.downloads = {}
        self._dl_lock = threading.Lock()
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
                    "vision": bool(vision_file(full)),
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
        if self.holder.starting:
            raise ValueError("A model is still loading; try again when it's ready")
        mm = vision_file(full) if self.holder.args.llama_server else None
        self.holder.switch(full, mm)
        self.save_config()

    def delete(self, path: str):
        full = self.safe_path(path)
        if self.can_switch and full == os.path.abspath(self.holder.args.model):
            raise ValueError("Can't delete the model in use; switch to another one first")
        draft = getattr(self.holder.args, "draft_model", None) if self.can_switch else None
        if draft and full == os.path.abspath(draft):
            raise ValueError("Can't delete the draft model in use; choose No draft first")
        if not os.path.isfile(full):
            raise ValueError("Model file not found")
        os.remove(full)
        folder = os.path.dirname(full)
        if folder != self.dir:  # clean up a download folder left with only vision files
            rest = [n for n in os.listdir(folder) if n.lower().endswith(".gguf")
                    and not n.lower().startswith("mmproj")]
            # A .part file: another model is downloading here and needs the vision file too.
            if not rest and not any(n.endswith(".part") for n in os.listdir(folder)):
                for n in os.listdir(folder):
                    if n.lower().endswith(".gguf"):
                        os.remove(os.path.join(folder, n))
                if not os.listdir(folder):
                    os.rmdir(folder)

    # ---- downloads
    @staticmethod
    def local_name(file: str) -> str:
        """The name a repo file gets here. Repos may hold Q4/model.gguf and Q8/model.gguf: keep the folder
        in the name unless the file name says it already. Vision files are found by how their name starts."""
        *folders, name = [p for p in file.replace("\\", "/").split("/") if p]
        if not folders or name.lower().startswith("mmproj") or folders[-1].lower() in name.lower():
            return name
        return os.path.basename("-".join([*folders, name]))  # drops a drive ("C:") as well

    def start_download(self, repo: str, file: str) -> str:
        if (not isinstance(repo, str) or not isinstance(file, str) or not re.fullmatch(r"[\w.\-]+/[\w.\-]+", repo)
                or ".." in file or not file.lower().endswith(".gguf")):
            raise ValueError("Invalid repo or file name")
        folder = self.safe_path(repo.replace("/", "__"))
        name = self.local_name(file)
        dest = os.path.join(folder, name)
        with self._dl_lock:  # two threads must never write the same .part file
            for d in self.downloads.values():
                if d["dest"] == dest and d["thread"].is_alive():
                    if d["cancel"].is_set():
                        raise ValueError("The cancelled download is still stopping; try again in a moment")
                    return d["id"]
            did = uuid.uuid4().hex[:8]
            thread = threading.Thread(target=self._download, args=(did,), daemon=True)
            self.downloads[did] = {"id": did, "repo": repo, "file": file, "dest": dest,
                                   "name": name, "status": "queued",
                                   "done": 0, "total": 0, "speed": 0, "error": None,
                                   "cancel": threading.Event(), "thread": thread}
            thread.start()
        return did

    def _download(self, did: str):
        d = self.downloads[did]
        url = f"{HF_ENDPOINT}/{d['repo']}/resolve/main/{d['file']}"
        part = d["dest"] + ".part"
        os.makedirs(os.path.dirname(d["dest"]), exist_ok=True)
        headers = {"User-Agent": "llm-server"}
        if os.environ.get("HF_TOKEN"):
            headers["Authorization"] = f"Bearer {os.environ['HF_TOKEN']}"
        try:
            d["status"] = "downloading"
            if not self._fetch(d, url, part, headers):  # the partial file is of an older version
                self._drop_part(part)
                self._fetch(d, url, part, headers)
            if d["cancel"].is_set():
                d["status"] = "cancelled"
                return
            with open(part, "rb") as f:
                if f.read(4) != b"GGUF":
                    raise RuntimeError("Downloaded file is not a valid GGUF model")
            os.replace(part, d["dest"])
            self._drop_part(part)
            d["status"], d["done"] = "done", d["total"] or os.path.getsize(d["dest"])
        except Exception as e:
            d["status"], d["error"] = "cancelled" if d["cancel"].is_set() else "error", str(e)
        finally:
            if d["cancel"].is_set():
                self._drop_part(part)

    @staticmethod
    def _drop_part(part: str):
        for path in (part + ".etag", part):
            if os.path.exists(path):
                os.remove(path)

    @staticmethod
    def _fetch(d: dict, url: str, part: str, headers: dict) -> bool:
        """Downloads into part, continuing what is there (a cancel stops it). False if the file changed on
        the server since part was started: joining the two would give a broken model."""
        import httpx
        have = os.path.getsize(part) if os.path.exists(part) else 0
        started = ""  # the version part belongs to; unknown for one an older release left
        if have and os.path.exists(part + ".etag"):
            with open(part + ".etag", encoding="utf-8") as f:
                started = f.read()
        if have:
            headers = {**headers, "Range": f"bytes={have}-"}
        with httpx.stream("GET", url, headers=headers, follow_redirects=True,
                          timeout=httpx.Timeout(60, connect=20)) as r:
            if r.status_code not in (200, 206, 416):
                raise RuntimeError(f"HTTP {r.status_code}")
            # Hugging Face names the version on its own answer, before sending us to its file servers.
            version = next((x.headers["x-linked-etag"] for x in [*r.history, r] if "x-linked-etag" in x.headers),
                           "" if r.history else r.headers.get("etag", ""))
            if r.status_code != 200 and started and version and version != started:
                return False
            if r.status_code == 416:  # already complete, unless the file is another size now
                size = r.headers.get("content-range", "").rpartition("/")[2]
                return not size.isdigit() or int(size) == have
            if r.status_code == 200:
                have = 0  # server ignored the range: start over
            d["total"] = have + int(r.headers.get("content-length", 0))
            d["done"] = have
            t_last, b_last = time.time(), have
            with open(part, "ab" if have else "wb") as f:
                with open(part + ".etag", "w", encoding="utf-8") as v:
                    v.write(version)
                for chunk in r.iter_bytes(1024 * 1024):
                    if d["cancel"].is_set():
                        break
                    f.write(chunk)
                    d["done"] += len(chunk)
                    now = time.time()
                    if now - t_last >= 1:
                        d["speed"] = (d["done"] - b_last) / (now - t_last)
                        t_last, b_last = now, d["done"]
        return True

    def cancel(self, did: str):
        d = self.downloads.get(did)
        if not d or d["status"] == "done":
            return
        with self._dl_lock:
            d["cancel"].set()  # a running download removes its own .part file when it stops
            d["status"] = "cancelled"
            part = d["dest"] + ".part"
            if not any(x["dest"] == d["dest"] and x["thread"].is_alive() for x in self.downloads.values()):
                self._drop_part(part)

    def download_list(self) -> List[dict]:
        return [{k: v for k, v in d.items() if k not in ("cancel", "thread")} for d in list(self.downloads.values())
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
        files.sort(key=lambda f: f["size"])
        mmproj.sort(key=lambda f: (0 if re.search(r"f16", f["path"], re.I) else 1, f["size"]))
        for f in files:
            f["fit"] = fit_label(f["size"], vram, self.device)
            f["fit_vision"] = fit_label(f["size"] + sum(v["size"] for v in mmproj[:1]), vram, self.device)
        cpu = self.device == "cpu"
        return {"repo": repo, "files": files, "mmproj": mmproj[:1], "device": self.device,
                "vram_gb": None if cpu else vram, "ram_gb": vram if cpu else None}
