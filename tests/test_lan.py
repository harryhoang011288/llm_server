"""Desktop LAN access from the web chat."""
from contextlib import closing
import json
import socket
from urllib.parse import urlsplit

import httpx
import pytest

from conftest import free_port, set_password


def test_lan_toggle(make_server):
    s = make_server("--model", "echo", config={"keep": 123})
    path = "/api/connect/lan"
    info = s.get("/api/connect").json()
    assert info["lan_editable"] and not info["lan_enabled"]
    assert s.post(path, json={"enabled": True}).status_code == 400
    set_password(s, "admin-password")
    assert s.post(path, json={"enabled": "false"}).status_code == 400
    with closing(s.login("admin", "admin-password")) as remote:
        assert not remote.get("/api/connect").json()["lan_editable"]
        assert remote.post(path, json={"enabled": True}).status_code == 403
    assert s.post(path, json={"enabled": True}).status_code == 200
    info = s.get("/api/connect").json()
    assert info["lan_enabled"]
    assert json.loads(s.config.read_text())["host"] == "0.0.0.0"
    with socket.socket() as peer:
        peer.settimeout(3)
        if info["lan_url"]:
            address = (urlsplit(info["lan_url"]).hostname, s.port)
            peer.connect(address)
            peer.sendall(b"GET / HTTP/1.1\r\nHost: lan\r\n\r\n")
            with peer.makefile("rb") as response:
                assert response.readline().split()[1] in (b"302", b"307")
        assert s.post(path, json={"enabled": False}).status_code == 200
        if info["lan_url"]:
            try:
                while peer.recv(4096):
                    pass
            except ConnectionResetError:
                pass
            with pytest.raises(OSError):
                socket.create_connection(address, timeout=2)
    after = s.get("/api/connect").json()
    assert not after["lan_enabled"] and not after["lan_url"]
    cfg = json.loads(s.config.read_text())
    assert cfg["host"] == "127.0.0.1" and cfg["keep"] == 123
    entries = s.get("/api/users/log").json()["entries"]
    assert [e["about"] for e in entries if e["action"] == "Set network access"] == [
        "Home network off", "Home network on"]


def test_lan_save_failure_restores_listener(make_server):
    s = make_server("--model", "echo")
    set_password(s, "admin-password")
    s.config.write_text("{")
    assert s.post("/api/connect/lan", json={"enabled": True}).status_code == 409
    assert s.config.read_text() == "{"
    # Use a fresh connection to exercise the restored listener.
    assert not httpx.get(s.url + "/api/connect", trust_env=False).json()["lan_enabled"]


def test_no_lan_toggle_behind_proxy(make_server):
    s = make_server("--model", "echo", "--proxy-port", free_port())
    assert not s.get("/api/connect").json()["lan_editable"]
    assert s.post("/api/connect/lan", json={"enabled": True}).status_code == 403
