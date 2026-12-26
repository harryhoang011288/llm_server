"""The two-slot Caddy switch keeps long streams alive and refuses a broken destination."""
import json
import os
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from conftest import FAKE_ENGINE, free_port
from tools import blue_green


def replica(make_server, name):
    proxy = free_port()
    return make_server("--llama-server", FAKE_ENGINE, "--model", name + ".gguf", "--proxy-port", proxy, name=name,
                       config={"model": name + ".gguf", "proxy_port": proxy, "host": "127.0.0.1", "api_key": "test-only"})


def test_unready_or_unsafe_target_does_not_change_route(tmp_path, make_server):
    blue = replica(make_server, "blue")
    green = replica(make_server, "green")
    routes = tmp_path / "routes"
    args = blue.dir, green.dir, routes
    blue_green.switch("init", *args)
    with pytest.raises(ValueError, match="non-nested"):
        blue_green.replicas(blue.dir, blue.dir, routes)
    cfg = json.loads(green.config.read_text())
    green.config.write_text(json.dumps({**cfg, "proxy_port": blue.port}))
    with pytest.raises(ValueError, match="different"):
        blue_green.switch("green", *args)
    green.config.write_text(json.dumps({**cfg, "model": "missing.gguf"}))
    with pytest.raises(ValueError, match="not ready"):
        blue_green.switch("green", *args)
    assert not (routes / "green.live").exists()
    green.config.write_text(json.dumps(cfg))
    blue_green.switch("green", *args)
    assert (routes / "green.live").is_file()
    blue_green.switch("blue", *args)
    assert not (routes / "green.live").exists()


@pytest.mark.skipif(not shutil.which("caddy"), reason="requires Caddy")
def test_switch_preserves_stream_and_authentication(tmp_path, make_server):
    blue, green = replica(make_server, "blue"), replica(make_server, "green")
    routes = tmp_path / "routes"
    args = blue.dir, green.dir, routes
    blue_green.switch("init", *args)
    site = tmp_path / "Caddyfile"
    base = f"http://127.0.0.1:{free_port()}"
    site.write_text('{\n    admin off\n}\n' + base + ' {\n    bind 127.0.0.1\n    import "routes/inference.caddy"\n}\n')
    proc = subprocess.Popen(["caddy", "run", "--config", str(site)], cwd=tmp_path,
                            env={**os.environ, "XDG_DATA_HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path)})
    try:
        with httpx.Client(base_url=base, headers={"Authorization": "Bearer test-only"}, timeout=15) as c:
            def model():
                return c.get("/v1/models").raise_for_status().json()["data"][0]["id"]
            until = time.monotonic() + 5
            while True:
                try:
                    assert model() == "blue.gguf"
                    break
                except httpx.ConnectError:
                    assert proc.poll() is None and time.monotonic() < until
                    time.sleep(0.05)
            assert httpx.get(base + "/v1/models").status_code == 401
            assert c.get("/api/me").status_code == 404
            body = {"stream": True, "messages": [{"role": "user", "content": "pause:3"}]}
            with ThreadPoolExecutor(1) as pool, c.stream("POST", "/v1/chat/completions", json=body) as r:
                lines = r.iter_lines()
                assert any("started," in line for line in lines)
                pending = pool.submit(blue_green.switch, "green", *args)
                until = time.monotonic() + 5
                while model() != "green.gguf":
                    if pending.done():
                        pending.result()
                    assert time.monotonic() < until
                    time.sleep(0.05)
                assert not pending.done()
                rest = list(lines)
                assert any("finished" in line for line in rest)
                assert "data: [DONE]" in rest and not any('"error"' in line for line in rest)
                pending.result(timeout=5)
            blue_green.switch("blue", *args)
            assert model() == "blue.gguf"
    finally:
        proc.terminate()
        proc.wait(10)
