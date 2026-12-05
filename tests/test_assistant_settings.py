# -*- coding: utf-8 -*-
"""助手设置：设置页持久化 / 密钥保护 / 运行时重建 / HTTP 端点。

重点不变量：

- 密钥明文**不出现在** ``assistant.json``、``/api/settings`` 响应、快照 dict；
- 设置页保存后**无需重启**即可重建 provider；
- 非法 URL / 未知字段 / 空请求都返回 400，且不写盘。
"""

from __future__ import annotations

import json
import os

import pytest

from src.application.assistant.config import load_assistant_config
from src.application.assistant.provider import FakeChatProvider
from src.application.assistant.secret_store import default_protector
from src.application.assistant.store import AssistantSettingsStore
from src.application.workspace import Workspace
from src.api.server import create_server

SECRET = "sk-assistant-test-secret-123"


@pytest.fixture
def ws(tmp_path):
    workspace = Workspace(str(tmp_path / "data"))
    try:
        yield workspace
    finally:
        workspace.close()


class TestAssistantSettingsStore:
    def test_defaults_when_missing(self, tmp_path):
        store = AssistantSettingsStore(str(tmp_path))
        settings, notes = store.load()
        assert settings.enabled is None
        assert settings.base_url == ""
        assert settings.model == ""
        assert settings.api_key_sealed == ""
        assert notes == []

    def test_roundtrip_persists_non_secret_fields(self, tmp_path):
        store = AssistantSettingsStore(str(tmp_path))
        updated, _ = store.update(
            enabled=True,
            base_url="https://api.example.invalid/v1",
            model="qwen-local",
            timeout_seconds=45,
            json_mode=False,
        )
        reloaded, notes = AssistantSettingsStore(str(tmp_path)).load()
        assert reloaded.enabled is True
        assert reloaded.base_url == "https://api.example.invalid/v1"
        assert reloaded.model == "qwen-local"
        assert reloaded.timeout_seconds == 45
        assert reloaded.json_mode is False
        assert notes == []
        _ = updated

    def test_api_key_is_sealed_and_not_plaintext_on_disk(self, tmp_path):
        store = AssistantSettingsStore(str(tmp_path))
        updated, _ = store.update(api_key=SECRET)
        raw = open(os.path.join(str(tmp_path), "assistant.json"), encoding="utf-8").read()
        assert SECRET not in raw
        assert updated.api_key_sealed
        assert updated.api_key_scheme == default_protector().scheme
        assert store.unseal_key(updated) == SECRET
        # 同一目录重新打开仍可解出（DPAPI 是用户作用域，不是进程作用域）。
        assert AssistantSettingsStore(str(tmp_path)).unseal_key(updated) == SECRET

    def test_clear_api_key(self, tmp_path):
        store = AssistantSettingsStore(str(tmp_path))
        store.update(api_key=SECRET)
        cleared, _ = store.update(clear_api_key=True)
        assert cleared.api_key_sealed == ""
        assert store.unseal_key(cleared) == ""

    def test_invalid_url_is_value_error_and_does_not_write(self, tmp_path):
        store = AssistantSettingsStore(str(tmp_path))
        with pytest.raises(ValueError):
            store.update(base_url="http://api.example.invalid/v1")
        assert not os.path.exists(os.path.join(str(tmp_path), "assistant.json"))

    def test_corrupt_file_falls_back_with_note(self, tmp_path):
        path = os.path.join(str(tmp_path), "assistant.json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        settings, notes = AssistantSettingsStore(str(tmp_path)).load()
        assert settings.enabled is None
        assert notes


class TestConfigPrecedence:
    def test_persisted_settings_override_environment(self, tmp_path):
        store = AssistantSettingsStore(str(tmp_path))
        settings, _ = store.update(
            enabled=True,
            base_url="https://persisted.example.invalid/v1",
            model="persisted-model",
            timeout_seconds=30,
        )
        cfg = load_assistant_config(
            {"LOOMIND_ASSISTANT_ENABLED": "false", "LOOMIND_ASSISTANT_MODEL": "env-model"},
            persisted=settings,
            persisted_key_present=True,
        )
        assert cfg.enabled is True
        assert cfg.base_url == "https://persisted.example.invalid/v1"
        assert cfg.model == "persisted-model"
        assert cfg.timeout_seconds == 30
        assert cfg.api_key_present is True
        assert cfg.sources["origin"] == "settings"

    def test_explicit_false_overrides_env_true(self, tmp_path):
        store = AssistantSettingsStore(str(tmp_path))
        settings, _ = store.update(enabled=False)
        cfg = load_assistant_config(
            {"LOOMIND_ASSISTANT_ENABLED": "true"}, persisted=settings
        )
        assert cfg.enabled is False

    def test_env_fallback_when_settings_empty(self):
        cfg = load_assistant_config(
            {
                "LOOMIND_ASSISTANT_ENABLED": "true",
                "LOOMIND_ASSISTANT_BASE_URL": "https://env.example.invalid/v1",
                "LOOMIND_ASSISTANT_MODEL": "env-model",
            },
            persisted=None,
        )
        assert cfg.enabled is True
        assert cfg.model == "env-model"


class TestWorkspaceAssistantSettings:
    def test_snapshot_includes_assistant_without_key(self, ws):
        snapshot = ws.settings_snapshot()
        assert "assistant" in snapshot
        assert "api_key_sealed" not in json.dumps(snapshot)
        ws.update_assistant_settings(
            enabled=True,
            base_url="https://api.example.invalid/v1",
            model="qwen",
            api_key=SECRET,
        )
        snapshot = ws.settings_snapshot()
        assert SECRET not in json.dumps(snapshot)
        assert snapshot["assistant"]["api_key_present"] is True

    def test_saving_rebuilds_provider_without_restart(self, ws):
        ws.update_assistant_settings(
            enabled=True,
            base_url="https://api.example.invalid/v1",
            model="qwen-local",
            api_key=SECRET,
        )
        status = ws.assistant_status()
        assert status["enabled"] is True
        assert status["model"] == "qwen-local"
        assert status["provider"] == "assistant-openai-compatible"
        assert ws.assistant_settings_view()["source"].startswith("settings")

    def test_saving_disable_unloads(self, ws):
        ws.update_assistant_settings(
            enabled=True,
            base_url="https://api.example.invalid/v1",
            model="qwen",
        )
        ws.update_assistant_settings(enabled=False)
        assert ws.assistant_status()["enabled"] is False
        with pytest.raises(Exception):
            ws.assistant_chat("hi")

    def test_incomplete_config_is_inactive_with_reason(self, ws):
        ws.update_assistant_settings(enabled=True, base_url="", model="")
        status = ws.assistant_status()
        assert status["enabled"] is False
        assert status["reason"]
        assert ws.assistant_settings_view()["enabled_setting"] is True

    def test_invalid_url_returns_400_path(self, ws):
        with pytest.raises(ValueError):
            ws.update_assistant_settings(base_url="http://remote.example.invalid/v1")

    def test_test_connection_uses_injected_provider(self, ws):
        _ = ws.configure_assistant(
            enabled=True,
            provider=FakeChatProvider([json.dumps({"reply": "pong"})]),
        )
        result = ws.test_assistant_connection()
        assert result["ok"] is True
        assert result["sample"]

    def test_settings_survive_restart(self, tmp_path):
        data = str(tmp_path / "data")
        first = Workspace(data)
        try:
            first.update_assistant_settings(
                enabled=True,
                base_url="https://api.example.invalid/v1",
                model="qwen",
                api_key=SECRET,
            )
        finally:
            first.close()
        second = Workspace(data)
        try:
            view = second.assistant_settings_view()
            assert view["enabled"] is True
            assert view["api_key_present"] is True
            assert view["model"] == "qwen"
            assert SECRET not in json.dumps(second.settings_snapshot())
        finally:
            second.close()


class _Client:
    def __init__(self, url: str) -> None:
        from urllib.parse import urlparse

        parsed = urlparse(url)
        self.host = parsed.hostname or "127.0.0.1"
        self.port = int(parsed.port or 0)

    def _request(self, method: str, path: str, body=None):
        import http.client

        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            payload = None if body is None else json.dumps(body).encode("utf-8")
            headers = {"Content-Type": "application/json"} if payload else {}
            conn.request(method, path, body=payload, headers=headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read().decode("utf-8"))
        finally:
            conn.close()

    def get(self, path):
        return self._request("GET", path)

    def patch(self, path, body):
        return self._request("PATCH", path, body)

    def post(self, path, body=None):
        return self._request("POST", path, body or {})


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


class TestAssistantSettingsApi:
    def test_get_settings_exposes_assistant_block_without_key(self, client):
        workspace, http = client
        workspace.update_assistant_settings(
            enabled=True,
            base_url="https://api.example.invalid/v1",
            model="qwen",
            api_key=SECRET,
        )
        status, payload = http.get("/api/settings")
        assert status == 200
        block = payload["data"]["assistant"]
        assert block["enabled"] is True
        assert block["api_key_present"] is True
        assert SECRET not in json.dumps(payload)

    def test_patch_config_saves_and_reconfigures(self, client):
        workspace, http = client
        status, payload = http.patch(
            "/api/assistant/config",
            {
                "enabled": True,
                "base_url": "https://api.example.invalid/v1",
                "model": "qwen",
                "api_key": SECRET,
                "timeout_seconds": 45,
            },
        )
        assert status == 200
        assert payload["data"]["assistant"]["enabled"] is True
        assert payload["data"]["assistant"]["timeout_seconds"] == 45
        assert workspace.assistant_status()["enabled"] is True
        assert SECRET not in json.dumps(payload)

    def test_patch_config_rejects_unknown_and_invalid(self, client):
        _, http = client
        status, payload = http.patch("/api/assistant/config", {"nonsense": 1})
        assert status == 400
        status, payload = http.patch(
            "/api/assistant/config", {"base_url": "http://remote.example.invalid/v1"}
        )
        assert status == 400
        assert payload["error"]["code"] == "INVALID_INPUT"

    def test_clear_key_over_http(self, client):
        workspace, http = client
        workspace.update_assistant_settings(api_key=SECRET)
        status, payload = http.patch("/api/assistant/config", {"clear_api_key": True})
        assert status == 200
        assert payload["data"]["assistant"]["api_key_present"] is False

    def test_test_endpoint_returns_ok_false_when_disabled(self, client):
        _, http = client
        status, payload = http.post("/api/assistant/test")
        assert status == 200
        assert payload["data"]["ok"] is False
        assert payload["data"]["error"]


class TestAssistantStatusReasons:
    def test_disabled_reason_has_stable_code(self, ws):
        view = ws.assistant_settings_view()
        assert view["enabled"] is False
        assert view["reason_code"] == "disabled"
        assert view["reason"]  # 日志/诊断仍保留原文，但前端用 code 本地化

    def test_incomplete_endpoint_has_stable_code(self, ws):
        ws.update_assistant_settings(enabled=True, base_url="", model="qwen")
        view = ws.assistant_settings_view()
        assert view["reason_code"] == "incomplete_endpoint"

    def test_enabled_clear_reason(self, ws):
        ws.update_assistant_settings(
            enabled=True,
            base_url="https://api.example.invalid/v1",
            model="qwen",
            api_key="sk-test",
        )
        view = ws.assistant_settings_view()
        assert view["enabled"] is True
        assert view["reason_code"] == ""
        assert view["reason"] == ""

    def test_test_endpoint_returns_reason_code_when_disabled(self, ws):
        # 直接调 workspace，HTTP 层已在上一组测试覆盖。
        result = ws.test_assistant_connection()
        assert result["ok"] is False
        assert result["reason_code"] == "disabled"
