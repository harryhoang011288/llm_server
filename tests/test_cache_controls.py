"""Settings of the engine's prompt cache: checked before they are saved, and kept."""
import json

from conftest import FAKE_ENGINE, wait_http


def test_cache_settings_are_validated_and_preserved(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    original = s.config.read_bytes()
    for bad in [{"kv_cache": "bad"}, {"prompt_cache_mb": True}, {"prompt_cache_mb": -1},
                {"prompt_cache_mb": 9000}, {"kv_cache": [], "parallel": 1}]:
        assert s.post("/api/settings", json=bad).status_code == 400
    assert s.config.read_bytes() == original
    for kv, mb in [("q4_0", 0), ("q8_0", 512), ("q8_0", None)]:
        assert s.post("/api/settings", json={"kv_cache": kv, "prompt_cache_mb": mb}).status_code == 200
        wait_http(s.url + "/health")
        cfg = json.loads(s.config.read_text())
        assert cfg["kv_cache"] == kv and cfg["prompt_cache_mb"] == mb
        info = s.get("/api/settings").json()
        assert info["kv_cache"] == kv and info["prompt_cache_mb"] == mb
