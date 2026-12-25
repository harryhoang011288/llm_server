"""A long document must not stop the other replies for long, and `measure` finds the best settings for a computer."""
import subprocess
import sys
from types import SimpleNamespace

import pytest

from conftest import FAKE_ENGINE, SERVER, write_gguf
from llmserver import backends, measure, tuning
from llmserver.accounts import read_json, write_json


@pytest.mark.parametrize("given, steps", [
    ({}, "--batch-size 512 --ubatch-size 512"),
    (dict(gpu_layers=0), "--batch-size 128 --ubatch-size 128"),
    (dict(gpu_layers=0, mmproj="vision.gguf"), "--batch-size 512 --ubatch-size 512"),  # a picture in one step
    (dict(parallel=1), ""),
    (dict(llama_args="-b 1024"), "-b 1024"),
    (dict(llama_args="--ubatch-size 1024 --jinja"), "--ubatch-size 1024 --jinja"),
    (dict(llama_args="--best"), "--best --batch-size 512 --ubatch-size 512"),
    (dict(batch_size=1024, ubatch_size=256), "--batch-size 1024 --ubatch-size 256"),
    (dict(ctx=256), "--batch-size 256 --ubatch-size 256"),
])
def test_small_steps_with_several_replies(monkeypatch, given, steps):
    calls = []
    monkeypatch.setattr(backends, "LlamaServerBackend", lambda exe, model, ctx, layers, extra, *a, **k: calls.append(extra) or SimpleNamespace())
    backends.load_backend(SimpleNamespace(**dict(llama_server="engine", model="main", gpu_layers=-1, parallel=2, ctx=8192, llama_args="",
                                                 log_dir=None, mmproj=None, prompt_cache_mb=0) | given))
    assert calls == [steps]


def test_steps_and_eight_replies_on_a_server(make_server):
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", 8)
    assert server.health["parallel"] == 8 and (server.health["batch_size"], server.health["ubatch_size"]) == (512, 512)
    refused = server.post("/api/settings", json={"parallel": 5})
    assert refused.status_code == 400 and "4, 6 or 8" in refused.json()["detail"]


def test_choices():
    rows = [dict(batch=2048, reading=1000, silence=4), dict(batch=512, reading=950, silence=1), dict(batch=256, reading=800, silence=.5)]
    assert measure.best_batch(rows)["batch"] == 512                                    # 256 reads 20% slower
    speeds = [(1, 60, 60), (2, 45, 90), (4, 30, 120), (6, 21, 126), (8, 9, 160)]
    rows = [dict(count=c, each=e, together=t) for c, e, t in speeds]
    assert measure.best_count(rows)["count"] == 4                                      # 6 add 5%, 8 are too slow to read


def test_measure_saves_what_it_found(tmp_path):
    write_gguf(tmp_path / "m.gguf", size=400 << 20)  # sparse
    write_gguf(tmp_path / "d.gguf", size=50 << 20)
    config = tmp_path / "config.json"
    write_json(config, dict(port=1, ctx=4096, model=str(tmp_path / "m.gguf"), draft_model=str(tmp_path / "d.gguf"),
                            llama_server=str(FAKE_ENGINE), brave_api_key="kept"))

    def run(*options):
        return subprocess.run([sys.executable, str(SERVER), "measure", "--config", str(config), *options],
                              capture_output=True, text=True, timeout=120)

    shown = run()
    assert shown.returncode == 0, shown.stderr
    assert "with the draft model" in shown.stdout and "Now: batch_size automatic" in shown.stdout and "parallel" not in read_json(config)
    saved = run("--save")
    cfg = read_json(config)
    assert "Saved" in saved.stdout and cfg["parallel"] == 8 and cfg["batch_size"] >= cfg["ubatch_size"] and "draft" in cfg
    assert cfg["brave_api_key"] == "kept"


def test_measure_not_next_to_the_server(make_server, tmp_path):
    server, config = make_server(), tmp_path / "other.json"
    write_json(config, dict(port=server.port))
    r = subprocess.run([sys.executable, str(SERVER), "measure", "--config", str(config)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and "server is running" in r.stderr


def test_tuning_table():
    assert tuning.reading_steps(1, False, None) == (None, None)
