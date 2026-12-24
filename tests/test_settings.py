"""Each setting is defined once (llmserver/settings.py) and reaches everything that needs it."""
import argparse
import inspect

import pytest

from llmserver import cli, settings, takeover


def given(argv, monkeypatch, **env):
    for name in settings.SETTINGS:
        monkeypatch.delenv("LLM_" + name.name.upper(), raising=False)
    for name, value in env.items():
        monkeypatch.setenv("LLM_" + name, value)
    parser = argparse.ArgumentParser()
    settings.add_options(parser)
    return parser.parse_args(argv)


def example(s):
    if s.choices:
        return s.choices[-1]
    return (not s.default) if s.kind is bool else {int: 3, float: 2.5, str: "text"}[s.kind]


def test_every_setting_of_config_json_reaches_the_server(monkeypatch, tmp_path):
    (tmp_path / "file.gguf").write_bytes(b"x")
    cfg = {s.name: str(tmp_path / "file.gguf") if s.file else example(s) for s in settings.SETTINGS if s.config}
    args = vars(given(settings.options(cfg), monkeypatch))
    assert {name: args[name] for name in cfg} == cfg


def test_an_installed_server_without_settings_uses_its_own_defaults(monkeypatch):
    args = given(settings.options({}), monkeypatch, HOST="0.0.0.0", PORT="9")
    assert (args.host, args.port, args.max_tokens, args.ctx, args.parallel) == ("127.0.0.1", 8000, 4096, 16384, 2)


def test_unusable_values_stay_out(monkeypatch):
    cmd = settings.options({"mmproj": "/gone.gguf", "backup_dir": "", "draft": "yes", "batch_size": 512, "api_key": None, "ctx": 8192.0,
                            "log_dir": "/elsewhere", "unknown": 1})
    assert "--ctx" in cmd and "8192" in cmd
    assert not {"--mmproj", "--backup-dir", "--draft", "--no-draft", "--batch-size", "--api-key", "--log-dir"} & set(cmd)
    # A value that starts with a dash would read as an option of its own.
    assert given(settings.options({"llama_args": "--flash-attn on"}), monkeypatch).llama_args == "--flash-attn on"


def test_the_environment_sets_defaults(monkeypatch):
    args = given(["--port", "81"], monkeypatch, CTX="4096", AUTO_CTX="yes", ADAPTIVE_GPU="0", PORT="82", IDLE_TIMEOUT="")
    assert args.ctx == 4096 and args.auto_ctx is True and args.adaptive_gpu is False and args.port == 81
    assert args.idle_timeout is None
    with pytest.raises(SystemExit):
        given([], monkeypatch, CTX="many")


def test_what_restarts_an_engine_comes_from_the_table():
    """An engine keeps running through an update only while every setting it was started with is the same."""
    from llmserver import backends
    source = inspect.getsource(backends.load_backend)
    chat = set(takeover.SETTINGS["chat"])
    used = {s.name for s in settings.SETTINGS if f"args.{s.name}" in source or f'"{s.name}"' in source}
    assert used - chat <= set(takeover.FILES["chat"]) | {"device", "adaptive_gpu", "host", "port", "config"}, used - chat
    assert {"ctx", "parallel", "kv_cache", "draft", "prompt_cache_mb"} <= set(settings.PAGE)


def test_the_command_line_still_refuses_values_that_do_not_fit(monkeypatch, capsys):
    for argv in (["--batch-size", "512"], ["--shutdown-grace", "99"], ["--idle-timeout", "nan"], ["--kv-cache", "q2"]):
        with pytest.raises(SystemExit):
            cli.parse(["serve", *argv])
    assert cli.parse(["serve", "--device", "cpu", "--gpu-layers", "9"])[0].gpu_layers == 0
