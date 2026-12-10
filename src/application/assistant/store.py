# -*- coding: utf-8 -*-
"""助手设置的持久化真相源（``<data_dir>/assistant.json``）。

为什么不塞进 ``settings.json``：

- ``UserSettings`` 的字段白名单与端点测试逐键钉死（三个开关），加键会扰动
  既有门禁；
- 助手配置是**独立生命周期**（可整体重置 / 迁移），且包含敏感字段，放在单独
  文件里更容易做"密钥加密、其余明文"的分层。

字段语义（``None`` = 从未设置 = 跟随环境默认）：

- ``enabled``: 助手开关；
- ``mode``: 连接方式 ``api`` / ``dsh``（``dsh`` = 本机 DeepSeek Harness 账号额度）；
- ``base_url`` / ``model`` / ``timeout_seconds`` / ``json_mode``: ``api`` 连接参数；
- ``dsh_model`` / ``dsh_command``: ``dsh`` 模式的模型别名与可选可执行文件路径；
- ``api_key_sealed`` + ``api_key_scheme``: 经 ``secret_store`` 保护的密钥，
  明文**从不**落盘、从不回传前端。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from typing import Any, Mapping, Optional

from src.application.assistant.config import normalize_mode, validate_base_url
from src.application.assistant.secret_store import SecretProtector, default_protector
from src.application.data_dirs import atomic_write_bytes
from src.application.errors import ConfigurationError

__all__ = ["ASSISTANT_SETTINGS_FILENAME", "AssistantSettings", "AssistantSettingsStore"]

ASSISTANT_SETTINGS_FILENAME = "assistant.json"


def _optional_bool(value: Any, field: str) -> Optional[bool]:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1", "yes", "on"):
            return True
        if text in ("false", "0", "no", "off"):
            return False
    raise ValueError(f"assistant setting {field!r} must be a boolean")


def _optional_int(value: Any, field: str, *, minimum: int, maximum: int) -> Optional[int]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"assistant setting {field!r} must be an integer") from exc
    if not (minimum <= parsed <= maximum):
        raise ValueError(
            f"assistant setting {field!r} must be between {minimum} and {maximum}"
        )
    return parsed


def _validated_url(value: str) -> str:
    """把配置层的 ConfigurationError 收敛成 ValueError。

    store 的约定是“非法字段 -> ValueError（端点层 -> 400）”，而
    ``validate_base_url`` 为复用同一份校验逻辑抛的是 ConfigurationError。
    不转换的话，用户输错 URL 会得到 500（CONFIGURATION_ERROR 的映射），
    且损坏的配置文件会让启动期 load() 抛异常。
    """
    try:
        return validate_base_url(value)
    except ConfigurationError as exc:
        raise ValueError(str(exc)) from exc


def _text(value: Any, field: str, *, maximum: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"assistant setting {field!r} must be a string")
    text = value.strip()
    if len(text) > maximum:
        raise ValueError(f"assistant setting {field!r} is too long")
    return text


@dataclass(frozen=True)
class AssistantSettings:
    enabled: Optional[bool] = None
    base_url: str = ""
    model: str = ""
    timeout_seconds: Optional[int] = None
    json_mode: Optional[bool] = None
    mode: str = ""
    dsh_model: str = ""
    dsh_command: str = ""
    api_key_sealed: str = ""
    api_key_scheme: str = ""

    def to_dict(self) -> dict[str, Any]:
        key_block: Optional[dict[str, str]] = None
        if self.api_key_sealed:
            key_block = {"scheme": self.api_key_scheme or "unknown", "value": self.api_key_sealed}
        return {
            "version": 1,
            "enabled": self.enabled,
            "base_url": self.base_url,
            "model": self.model,
            "timeout_seconds": self.timeout_seconds,
            "json_mode": self.json_mode,
            "mode": self.mode,
            "dsh_model": self.dsh_model,
            "dsh_command": self.dsh_command,
            "api_key": key_block,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AssistantSettings":
        if not isinstance(data, Mapping):
            raise ValueError("assistant settings must be a JSON object")
        values: dict[str, Any] = {}
        if "enabled" in data:
            values["enabled"] = _optional_bool(data["enabled"], "enabled")
        if "base_url" in data:
            values["base_url"] = _text(data["base_url"], "base_url", maximum=500)
            if values["base_url"]:
                values["base_url"] = _validated_url(values["base_url"])
        if "model" in data:
            values["model"] = _text(data["model"], "model", maximum=200)
        if "timeout_seconds" in data:
            values["timeout_seconds"] = _optional_int(
                data["timeout_seconds"], "timeout_seconds", minimum=1, maximum=600
            )
        if "json_mode" in data:
            values["json_mode"] = _optional_bool(data["json_mode"], "json_mode")
        if "mode" in data:
            values["mode"] = _text(data["mode"], "mode", maximum=20).lower()
            if values["mode"]:
                try:
                    normalize_mode(values["mode"])
                except ConfigurationError as exc:
                    raise ValueError(str(exc)) from exc
        if "dsh_model" in data:
            values["dsh_model"] = _text(data["dsh_model"], "dsh_model", maximum=200)
        if "dsh_command" in data:
            values["dsh_command"] = _text(data["dsh_command"], "dsh_command", maximum=1000)
        key_block = data.get("api_key")
        if isinstance(key_block, Mapping):
            value = key_block.get("value")
            scheme = key_block.get("scheme")
            if value:
                if not isinstance(value, str) or not isinstance(scheme, str):
                    raise ValueError("assistant api_key block is malformed")
                values["api_key_sealed"] = value
                values["api_key_scheme"] = scheme
        elif key_block is not None:
            raise ValueError("assistant api_key must be an object or null")
        return cls(**values)


class AssistantSettingsStore:
    def __init__(self, data_dir: str, *, protector: Optional[SecretProtector] = None) -> None:
        self._path = os.path.join(os.path.abspath(data_dir), ASSISTANT_SETTINGS_FILENAME)
        self._protector = protector or default_protector()

    @property
    def path(self) -> str:
        return self._path

    @property
    def protection_scheme(self) -> str:
        return self._protector.scheme

    def load(self) -> tuple[AssistantSettings, list[str]]:
        if not os.path.isfile(self._path):
            return AssistantSettings(), []
        try:
            with open(self._path, "rb") as handle:
                payload = json.loads(handle.read().decode("utf-8"))
            return AssistantSettings.from_dict(payload), []
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            return AssistantSettings(), [
                "assistant settings unreadable, using defaults: %s" % exc
            ]

    def save(self, settings: AssistantSettings) -> None:
        text = json.dumps(settings.to_dict(), ensure_ascii=False, sort_keys=True, indent=2)
        atomic_write_bytes(self._path, (text + "\n").encode("utf-8"))

    def update(self, **patch: Any) -> tuple[AssistantSettings, list[str]]:
        current, notes = self.load()
        merged = current
        if "enabled" in patch:
            merged = replace(merged, enabled=_optional_bool(patch["enabled"], "enabled"))
        if "base_url" in patch:
            url = _text(patch["base_url"], "base_url", maximum=500)
            if url:
                _validated_url(url)
            merged = replace(merged, base_url=url)
        if "model" in patch:
            merged = replace(merged, model=_text(patch["model"], "model", maximum=200))
        if "timeout_seconds" in patch:
            merged = replace(
                merged,
                timeout_seconds=_optional_int(
                    patch["timeout_seconds"],
                    "timeout_seconds",
                    minimum=1,
                    maximum=600,
                ),
            )
        if "json_mode" in patch:
            merged = replace(
                merged, json_mode=_optional_bool(patch["json_mode"], "json_mode")
            )
        if "mode" in patch:
            raw_mode = _text(patch["mode"], "mode", maximum=20).lower()
            if raw_mode:
                try:
                    normalize_mode(raw_mode)
                except ConfigurationError as exc:
                    raise ValueError(str(exc)) from exc
            merged = replace(merged, mode=raw_mode)
        if "dsh_model" in patch:
            merged = replace(
                merged, dsh_model=_text(patch["dsh_model"], "dsh_model", maximum=200)
            )
        if "dsh_command" in patch:
            merged = replace(
                merged,
                dsh_command=_text(patch["dsh_command"], "dsh_command", maximum=1000),
            )
        if patch.get("clear_api_key"):
            merged = replace(merged, api_key_sealed="", api_key_scheme="")
        elif "api_key" in patch:
            plaintext = str(patch.get("api_key") or "").strip()
            if plaintext:
                try:
                    sealed = self._protector.seal(plaintext)
                except Exception as exc:  # noqa: BLE001 - 系统加密失败 -> 400
                    raise ValueError("could not protect the API key on this system") from exc
                merged = replace(
                    merged,
                    api_key_sealed=sealed,
                    api_key_scheme=self._protector.scheme,
                )
        self.save(merged)
        return merged, notes

    def unseal_key(self, settings: AssistantSettings) -> str:
        if not settings.api_key_sealed:
            return ""
        try:
            return self._protector.unseal(settings.api_key_sealed)
        except Exception:  # noqa: BLE001 - 换机器/换用户后旧密文解不开
            return ""
