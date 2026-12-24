"""What the installers ask the app: `llm_server.py engine-pick | recommend | hardware | vision`, answered as JSON.
Standard library only, so an installer can ask the new version before its packages are installed."""

import argparse
import json
import os

from .models import (detect_hardware, engine_for_tag, recommend_cpu_settings, recommend_settings, vision_file,
                     vision_urls)

MODES = ("engine-pick", "recommend", "hardware", "vision")


def main(argv):
    p = argparse.ArgumentParser(prog="llm_server.py", description=__doc__)
    p.add_argument("mode", choices=MODES)
    p.add_argument("--device", choices=["gpu", "cpu"], default="gpu")
    p.add_argument("--vram-mb", type=int, default=0, help="recommend: GPU memory in MB")
    p.add_argument("--ram-mb", type=int, default=0, help="recommend --device cpu: RAM in MB")
    p.add_argument("--cores", type=int, default=0, help="recommend --device cpu: physical CPU cores")
    p.add_argument("--tag", default=None, help="engine-pick: this release instead of the tested one")
    p.add_argument("--installed", default="", help="engine-pick: the installed build; a newer one is kept")
    p.add_argument("--os", dest="target_os", choices=["linux", "windows"],
                   default="windows" if os.name == "nt" else "linux", help="engine-pick: for this operating system")
    p.add_argument("--driver-major", type=int, default=0, help="engine-pick: NVIDIA driver major version")
    p.add_argument("--arch", default="x64", help="engine-pick: x64 or arm64")
    p.add_argument("--model", default="", help="vision: the model that needs its vision file")
    p.add_argument("--url", default="", help="vision: where this model was downloaded from just now")
    a = p.parse_args(argv)
    if a.mode == "engine-pick":
        answer = engine_for_tag(a.tag, a.target_os, a.device, a.driver_major, a.arch, a.installed)
    elif a.mode == "hardware":
        answer = detect_hardware()
    elif a.mode == "vision":
        answer = {"file": vision_file(a.model) or "", "urls": vision_urls(a.model, a.url)}
    elif a.device == "cpu":
        hw = detect_hardware()
        answer = recommend_cpu_settings(a.ram_mb or hw["ram_mb"], a.cores or hw["cores"])
    else:
        answer = recommend_settings(a.vram_mb)
    print(json.dumps(answer))
