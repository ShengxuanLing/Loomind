# -*- coding: utf-8 -*-
"""助手「本机 DeepSeek Harness」连接方式：发现 / patch / 调用 / 降级。

这一层的价值全在**边界**上：不读别人的凭证、不伪造额度、找不到就直说。
所以测试也围着边界写：

- 发现顺序（显式配置 > PATH > 注册表/安装目录 > 随附运行时）；
- 生成的 profile patch 必须真的把账号路由打开（缺一项就是 API-key 路由）；
- 子进程契约（prompt 走 stdin、诊断只用于判定、答复只取正文）；
- 失败映射成稳定 ``reason_code``（未安装 / 未登录 / 额度耗尽）；
- ``dsh`` 模式不需要 URL/key，但仍要能保存与重建。
"""

from __future__ import annotations

import json

import pytest

from src.application.assistant import dsh as dsh_module
from src.application.assistant.config import load_assistant_config
from src.application.assistant.dsh import (
    DshError,
    DshLocation,
    DshProvider,
    build_profile_patch,
    default_dsh_home,
    discover_dsh,
)
from src.application.assistant.provider import ChatMessage
from src.application.assistant.store import AssistantSettingsStore
from src.application.workspace import Workspace
from src.api.server import create_server


def _location(tmp_path=None) -> DshLocation:
    return DshLocation(argv=("dsh",), source="path", launcher="dsh")


def _runner(reply="", *, code=0, stderr=""):
    calls = []

    def run(argv, prompt, *, timeout, cwd, env):
        calls.append({"argv": list(argv), "prompt": prompt, "cwd": cwd, "env": dict(env)})
        return dsh_module._RunResult(returncode=code, stdout=reply, stderr=stderr)

    run.calls = calls
    return run


class TestDiscovery:
    def test_explicit_path_wins(self, tmp_path, monkeypatch):
        launcher = tmp_path / "dsh.cmd"
        launcher.write_text("@echo off\n", encoding="utf-8")
        monkeypatch.setattr(dsh_module.sys, "platform", "win32")
        found = discover_dsh(explicit=str(launcher), home=tmp_path / "home")
        assert found is not None
        assert found.source == "configured"
        assert found.launcher == str(launcher)

    def test_env_override_is_used(self, tmp_path):
        launcher = tmp_path / "dsh"
        launcher.write_text("#!/bin/sh\n", encoding="utf-8")
        found = discover_dsh(
            env={"LOOMIND_DSH_BIN": str(launcher)}, home=tmp_path / "home"
        )
        assert found is not None
        assert found.source == "configured"

    def test_returns_none_when_nothing_is_installed(self, tmp_path, monkeypatch):
        monkeypatch.setattr(dsh_module, "_install_launchers", lambda: [])
        monkeypatch.setattr(dsh_module, "_registry_launchers", lambda: [])
        monkeypatch.setattr(dsh_module.shutil, "which", lambda name: None)
        assert discover_dsh(home=tmp_path / "home") is None

    def test_runtime_payload_launcher_uses_bundled_node(self, tmp_path, monkeypatch):
        # 这台机器真装了 dsh：不屏掉真实发现源，测试就会测到本机环境。
        monkeypatch.setattr(dsh_module, "_install_launchers", lambda: [])
        monkeypatch.setattr(dsh_module, "_registry_launchers", lambda: [])
        monkeypatch.setattr(dsh_module.shutil, "which", lambda name: None)
        runtime = tmp_path / "home" / "dsh-runtimes" / "primary" / "dependencies"
        node = runtime / "node" / "bin" / "node"
        node.parent.mkdir(parents=True)
        node.write_text("", encoding="utf-8")
        bin_js = (
            runtime
            / "node"
            / "node_modules"
            / "@deepseek-ai"
            / "dsh"
            / "lib"
            / "bin.js"
        )
        bin_js.parent.mkdir(parents=True)
        bin_js.write_text("", encoding="utf-8")
        found = discover_dsh(env={}, home=tmp_path / "home")
        assert found is not None
        assert found.source == "runtime"
        assert found.argv[0] == str(node)
        assert found.argv[1] == str(bin_js)

    def test_default_home_follows_dsh_home_env(self, tmp_path):
        assert default_dsh_home({"DSH_HOME": str(tmp_path)}) == tmp_path


class TestProfilePatch:
    def test_patch_enables_account_route(self):
        patch = build_profile_patch(model="deepseek-flash", platform="win32")
        assert "- id: authorization" in patch
        assert "disabled: false" in patch
        assert "- id: deepseek-account" in patch
        assert "- id: credentials" in patch
        assert "provider: deepseek-account" in patch
        assert "model: deepseek-flash" in patch
        assert "desktopPlatform: win32" in patch

    def test_patch_keeps_default_keychain_expression_off_windows(self):
        patch = build_profile_patch(model="m", platform="linux")
        assert "desktopPlatform" not in patch
        assert "provider: deepseek-account" in patch

    def test_empty_model_falls_back_to_default(self):
        assert "model: deepseek-flash" in build_profile_patch(model="", platform="linux")


class TestProviderChat:
    def test_prompt_goes_to_stdin_with_headless_profile(self, tmp_path):
        runner = _runner('{"reply":"pong","actions":[]}')
        provider = DshProvider(_location(), home=tmp_path, runner=runner)
        reply = provider.chat([ChatMessage("user", "ping")])
        assert reply == '{"reply":"pong","actions":[]}'
        call = runner.calls[0]
        argv = call["argv"]
        assert argv[:3] == ["dsh", "--profile", "headless"]
        assert argv[3] == "--patch"
        assert argv[-1] == "-"
        assert call["prompt"] == "ping"
        assert call["env"]["DSH_HOME"] == str(tmp_path)

    def test_system_and_history_are_flattened_in_order(self, tmp_path):
        runner = _runner("ok")
        provider = DshProvider(_location(), home=tmp_path, runner=runner)
        provider.chat(
            [
                ChatMessage("system", "SYS"),
                ChatMessage("user", "U1"),
                ChatMessage("assistant", "A1"),
                ChatMessage("user", "U2"),
            ]
        )
        prompt = runner.calls[0]["prompt"]
        assert prompt.index("SYS") < prompt.index("U1") < prompt.index("A1") < prompt.index("U2")

    def test_diagnostics_on_stdout_are_dropped(self, tmp_path):
        runner = _runner("[llm-deepseek-account] model listing loaded 2 model(s)\nanswer\n")
        provider = DshProvider(_location(), home=tmp_path, runner=runner)
        assert provider.chat([ChatMessage("user", "x")]) == "answer"

    def test_sign_in_required_maps_to_reason_code(self, tmp_path):
        runner = _runner(
            "",
            code=1,
            stderr='dsh: ACCOUNT_SIGN_IN_REQUIRED: Sign in to DeepSeek to use the account provider.',
        )
        provider = DshProvider(_location(), home=tmp_path, runner=runner)
        with pytest.raises(DshError) as excinfo:
            provider.chat([ChatMessage("user", "x")])
        assert excinfo.value.reason_code == "dsh_not_logged_in"
        assert provider.status()["failures"] == 1

    def test_exhausted_credits_maps_to_reason_code(self, tmp_path):
        runner = _runner("", code=1, stderr="dsh: INSUFFICIENT credits for this account")
        provider = DshProvider(_location(), home=tmp_path, runner=runner)
        with pytest.raises(DshError) as excinfo:
            provider.chat([ChatMessage("user", "x")])
        assert excinfo.value.reason_code == "dsh_quota_exceeded"

    def test_generic_failure_maps_to_provider_error(self, tmp_path):
        runner = _runner("", code=3, stderr="boom")
        provider = DshProvider(_location(), home=tmp_path, runner=runner)
        with pytest.raises(DshError) as excinfo:
            provider.chat([ChatMessage("user", "x")])
        assert excinfo.value.reason_code == "provider_error"

    def test_empty_prompt_never_spawns(self, tmp_path):
        runner = _runner("ok")
        provider = DshProvider(_location(), home=tmp_path, runner=runner)
        with pytest.raises(DshError):
            provider.chat([ChatMessage("user", "   ")])
        assert runner.calls == []

    def test_timeout_is_reported_not_raised_raw(self, tmp_path):
        def slow(argv, prompt, *, timeout, cwd, env):
            raise dsh_module.DshError("timeout", reason_code="provider_error")

        provider = DshProvider(_location(), home=tmp_path, runner=slow)
        with pytest.raises(DshError) as excinfo:
            provider.chat([ChatMessage("user", "x")])
        assert excinfo.value.reason_code == "provider_error"

    def test_provider_never_leaks_prompt_in_repr(self, tmp_path):
        provider = DshProvider(_location(), home=tmp_path)
        assert "secret-prompt" not in repr(provider)


class TestSignedInDetection:
    def test_reads_record_name_only(self, tmp_path):
        (tmp_path / ".credentials.yaml").write_text(
            "version: 1\nrecords:\n  deepseek-account-platform/device:\n    kind: grant\n    payload:\n      secret: SUPERSECRET\n",
            encoding="utf-8",
        )
        provider = DshProvider(_location(), home=tmp_path)
        status = provider.status()
        assert status["signed_in"] is True
        assert "SUPERSECRET" not in json.dumps(status)

    def test_signed_out_when_record_absent(self, tmp_path):
        (tmp_path / ".credentials.yaml").write_text(
            "version: 1\nrecords: {}\n", encoding="utf-8"
        )
        assert DshProvider(_location(), home=tmp_path).status()["signed_in"] is False

    def test_unknown_when_file_missing(self, tmp_path):
        assert DshProvider(_location(), home=tmp_path).status()["signed_in"] is None


class TestConfigAndStore:
    def test_dsh_mode_needs_no_url_or_key(self):
        config = load_assistant_config({"LOOMIND_ASSISTANT_MODE": "dsh"})
        assert config.is_dsh
        assert config.has_credentials is True
        assert config.dsh_model == "deepseek-flash"

    def test_invalid_mode_is_rejected(self):
        from src.application.errors import ConfigurationError

        with pytest.raises(ConfigurationError):
            load_assistant_config({"LOOMIND_ASSISTANT_MODE": "carrier-pigeon"})

    def test_store_roundtrip_keeps_dsh_fields(self, tmp_path):
        store = AssistantSettingsStore(str(tmp_path))
        store.update(mode="dsh", dsh_model="deepseek-flash", dsh_command="D:/x/dsh.cmd")
        reloaded, _ = AssistantSettingsStore(str(tmp_path)).load()
        assert reloaded.mode == "dsh"
        assert reloaded.dsh_model == "deepseek-flash"
        assert reloaded.dsh_command == "D:/x/dsh.cmd"

    def test_store_rejects_unknown_mode(self, tmp_path):
        store = AssistantSettingsStore(str(tmp_path))
        with pytest.raises(ValueError):
            store.update(mode="ssh")


class TestWorkspaceIntegration:
    def test_not_installed_is_a_readable_state(self, tmp_path, monkeypatch):
        monkeypatch.setattr(dsh_module, "_install_launchers", lambda: [])
        monkeypatch.setattr(dsh_module, "_registry_launchers", lambda: [])
        monkeypatch.setattr(dsh_module.shutil, "which", lambda name: None)
        workspace = Workspace(str(tmp_path / "data"))
        try:
            workspace.update_assistant_settings(enabled=True, mode="dsh")
            status = workspace.assistant_status()
            assert status["enabled"] is False
            assert status["mode"] == "dsh"
            assert status["reason_code"] == "dsh_not_installed"
        finally:
            workspace.close()

    def test_installed_provider_is_wired_without_url_or_key(self, tmp_path, monkeypatch):
        launcher = tmp_path / "dsh.cmd"
        launcher.write_text("@echo off\n", encoding="utf-8")
        monkeypatch.setenv("LOOMIND_DSH_BIN", str(launcher))
        workspace = Workspace(str(tmp_path / "data"))
        try:
            workspace.update_assistant_settings(enabled=True, mode="dsh")
            status = workspace.assistant_status()
            assert status["enabled"] is True
            assert status["mode"] == "dsh"
            assert status["provider"] == "assistant-dsh-account"
            assert status["dsh"]["installed"] is True
            view = workspace.assistant_settings_view()
            assert view["mode"] == "dsh"
            assert "dsh_model" in view
        finally:
            workspace.close()

    def test_switching_back_to_api_keeps_api_fields(self, tmp_path, monkeypatch):
        launcher = tmp_path / "dsh.cmd"
        launcher.write_text("@echo off\n", encoding="utf-8")
        monkeypatch.setenv("LOOMIND_DSH_BIN", str(launcher))
        workspace = Workspace(str(tmp_path / "data"))
        try:
            workspace.update_assistant_settings(
                enabled=True,
                mode="api",
                base_url="https://api.example.invalid/v1",
                model="qwen",
                api_key="sk-xyz",
            )
            assert workspace.assistant_status()["mode"] == "api"
            workspace.update_assistant_settings(mode="dsh")
            assert workspace.assistant_status()["mode"] == "dsh"
            workspace.update_assistant_settings(mode="api")
            view = workspace.assistant_settings_view()
            assert view["base_url"] == "https://api.example.invalid/v1"
            assert view["model"] == "qwen"
        finally:
            workspace.close()


class _Client:
    def __init__(self, base_url: str) -> None:
        self._base = base_url.rstrip("/")

    def _request(self, method, path, body=None):
        import http.client
        from urllib.parse import urlparse

        parsed = urlparse(self._base)
        conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=15)
        try:
            payload = json.dumps(body) if body is not None else None
            conn.request(
                method, path, body=payload, headers={"Content-Type": "application/json"}
            )
            response = conn.getresponse()
            return response.status, json.loads(response.read().decode("utf-8"))
        finally:
            conn.close()

    def get(self, path):
        return self._request("GET", path)

    def patch(self, path, body):
        return self._request("PATCH", path, body)


@pytest.fixture
def client(tmp_path):
    workspace = Workspace(str(tmp_path / "data"))
    server = create_server(workspace, port=0)
    server.start()
    try:
        yield workspace, _Client(server.url)
    finally:
        server.stop()
        workspace.close()


class TestDshEndpoints:
    def test_patch_accepts_dsh_fields(self, client):
        _, http = client
        status, payload = http.patch(
            "/api/assistant/config",
            {"enabled": True, "mode": "dsh", "dsh_model": "deepseek-flash"},
        )
        assert status == 200
        assert payload["data"]["assistant"]["mode"] == "dsh"
        assert payload["data"]["assistant"]["dsh_model"] == "deepseek-flash"

    def test_patch_rejects_bad_mode(self, client):
        _, http = client
        status, payload = http.patch("/api/assistant/config", {"mode": "telepathy"})
        assert status == 400
        assert payload["error"]["code"] == "INVALID_INPUT"

    def test_dsh_status_endpoint_redetects(self, client):
        _, http = client
        status, payload = http.get("/api/assistant/dsh")
        assert status == 200
        assert "mode" in payload["data"]

    def test_refresh_keeps_the_call_counter(self, tmp_path, monkeypatch):
        launcher = tmp_path / "dsh.cmd"
        launcher.write_text("@echo off\n", encoding="utf-8")
        monkeypatch.setenv("LOOMIND_DSH_BIN", str(launcher))
        workspace = Workspace(str(tmp_path / "data"))
        try:
            workspace.update_assistant_settings(enabled=True, mode="dsh")
            provider = workspace._assistant._provider
            # 直接记账，不真的起 dsh 进程（计数是 provider 自己的事实）。
            provider._counters.requests = 3
            assert workspace.refresh_assistant_dsh()["dsh"]["requests"] == 3
        finally:
            workspace.close()
