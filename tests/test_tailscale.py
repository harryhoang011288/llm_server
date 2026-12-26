"""The web toggle only changes the local chat's private Tailscale Serve route."""
from contextlib import closing
import json

import pytest

from conftest import FAKES, free_port, set_password
from llmserver import tailscale

EXE = str(FAKES / "fake_tailscale.py")
URL = "https://gaming-pc.tail1234.ts.net"
SITE = URL.split("//")[1] + ":443"
PATH = "/api/connect/tailscale"


def test_private_sharing(make_server, tmp_path):
    file = tmp_path / "serve.json"
    file.write_text(json.dumps({"TCP": {"2222": {"TCPForward": "localhost:22"}}}))
    s = make_server("--model", "echo", env={"LLM_TAILSCALE": EXE, "FAKE_TS_FILE": str(file)})
    assert not s.get("/api/remote").json()["enabled"]
    assert s.post(PATH, json={"enabled": "false"}).status_code == 400
    assert s.post(PATH, json={"enabled": True}).status_code == 400
    set_password(s, "test-admin-secret")
    with closing(s.login("admin", "test-admin-secret")) as remote:
        assert not remote.get("/api/remote").json()["editable"]
        assert remote.get("/api/connect").json()["tailscale"] is None
        assert remote.post(PATH, json={"enabled": True}).status_code == 403
    assert not file.with_suffix(".commands").exists()
    before = s.config.read_bytes()
    for enabled in (True, True, False, False):
        r = s.post(PATH, json={"enabled": enabled})
        assert r.status_code == 200, r.text
        info = s.get("/api/connect").json()
        assert not info["lan_enabled"]
        assert info["tailscale"]["enabled"] == enabled
        assert info["tailscale_url"] == (URL if enabled else None)
        assert s.get("/api/remote").json()["url"] == info["tailscale_url"]
        assert s.config.read_bytes() == before
    assert json.loads(file.read_text())["TCP"] == {"2222": {"TCPForward": "localhost:22"}}
    assert file.with_suffix(".commands").read_text().splitlines() == [
        f"serve --bg --https=443 --set-path=/ http://127.0.0.1:{s.port}",
        "serve --https=443 --set-path=/ off"]
    entries = s.get("/api/users/log").json()["entries"]
    assert {e["about"] for e in entries if e["action"] == "Set network access"} == {
        "Tailscale on", "Tailscale off"}


def test_server_install_no_sharing(make_server, tmp_path):
    file = tmp_path / "serve.json"
    s = make_server("--model", "echo", "--proxy-port", free_port(),
                    env={"LLM_TAILSCALE": EXE, "FAKE_TS_FILE": str(file)})
    assert not s.get("/api/remote").json()["editable"]
    assert s.post(PATH, json={"enabled": True}).status_code == 403
    assert not file.with_suffix(".commands").exists()


@pytest.fixture
def serve(tmp_path, monkeypatch):
    file = tmp_path / "serve.json"
    monkeypatch.setenv("LLM_TAILSCALE", EXE)
    monkeypatch.setenv("FAKE_TS_FILE", str(file))
    return file


@pytest.mark.parametrize("config", [
    {"TCP": {"443": {"TCPForward": "localhost:1234"}}},
    {"TCP": {"443": {"HTTPS": True}}, "Web": {SITE: {"Handlers": {"/": {"Proxy": "http://127.0.0.1:18000"}}}}},
    {"AllowFunnel": {SITE: True}},
    {"Foreground": {"example": {"TCP": {"443": {"HTTPS": True}}}}},
    {"Web": {SITE: {"Handlers": {"/other": {"Proxy": "http://127.0.0.1:8000"}}}}},
])
def test_protect_other_services(serve, config):
    serve.write_text(json.dumps(config))
    for enabled in (True, False):
        with pytest.raises(ValueError):
            tailscale.set_sharing(8000, enabled)
    assert not serve.with_suffix(".commands").exists()
    assert json.loads(serve.read_text()) == config


def test_only_remove_matching_root(serve):
    other = {"Proxy": "http://127.0.0.1:9090"}
    serve.write_text(json.dumps({"TCP": {"443": {"HTTPS": True}}, "Web": {SITE: {"Handlers": {
        "/": {"Proxy": "http://localhost:8000/"}, "/other": other}}}}))
    assert tailscale.remote_info(8000)["url"] == URL
    assert not tailscale.set_sharing(8000, False)["enabled"]
    assert json.loads(serve.read_text())["Web"][SITE]["Handlers"] == {"/other": other}


def test_cli_unavailable_or_signed_out(serve, monkeypatch):
    monkeypatch.setenv("FAKE_TS_STATE", "NeedsLogin")
    with pytest.raises(ValueError, match="sign in"):
        tailscale.set_sharing(8000, True)
    monkeypatch.setattr(tailscale, "tailscale_exe", lambda: None)
    assert not tailscale.remote_info(8000)["installed"]
    with pytest.raises(ValueError, match="Install"):
        tailscale.set_sharing(8000, True)
    assert not serve.with_suffix(".commands").exists()


@pytest.mark.parametrize("flag", ["FAKE_TS_FAIL", "FAKE_TS_NOOP"])
def test_cli_failure_does_not_report_success(serve, monkeypatch, flag):
    monkeypatch.setenv(flag, "1")
    with pytest.raises(ValueError) as error:
        tailscale.set_sharing(8000, True)
    assert "private CLI" not in str(error.value)
    assert not tailscale.remote_info(8000)["enabled"]
