# -*- coding: utf-8 -*-
"""Loomind 助手配置 (本地 / 自建 OpenAI-compatible chat 模型)。

与 ``src/application/ai/config.py`` 保持同一套**安全口径**, 但用途不同:

- ``ai/config.py`` 服务材料语义抽取 (一条 prompt -> 结构化 JSON);
- 本模块服务**对话式助手** (system + 多轮 history -> JSON 动作协议)。

因此这里单独开 ``LOOMIND_ASSISTANT_*`` 变量, 未配置时逐层回落
``LOOMIND_AI_*`` -> ``LOOMIND_LLM_*``, 用户只需配一次服务地址。

环境变量 (全部可选)::

    LOOMIND_ASSISTANT_ENABLED=true|false             (默认 false)
    LOOMIND_ASSISTANT_BASE_URL=<URL>                 (https 任意 host; http 仅 loopback)
    LOOMIND_ASSISTANT_API_KEY=<KEY>                  (可空: loopback 本地模型)
    LOOMIND_ASSISTANT_MODEL=<MODEL>
    LOOMIND_ASSISTANT_TIMEOUT_SECONDS=60
    LOOMIND_ASSISTANT_MAX_RETRIES=1
    LOOMIND_ASSISTANT_JSON_MODE=true|false           (默认 true)
    LOOMIND_ASSISTANT_MAX_HISTORY=20                 (最多回传多少条历史)
    LOOMIND_ASSISTANT_MAX_READ_ACTIONS=3             (每轮最多执行几个只读查询)
    LOOMIND_ASSISTANT_PENDING_TTL_SECONDS=900        (确认令牌有效期)
    LOOMIND_ASSISTANT_MODE=api|dsh                   (默认 api)
    LOOMIND_ASSISTANT_DSH_MODEL=<MODEL>              (dsh 模式下的模型别名)
    LOOMIND_DSH_BIN=<PATH>                           (dsh 可执行文件, 可选覆盖)

连接方式 (``mode``) 有两种:

- ``api``: 自建 / 云端 OpenAI-compatible 接口, 要 ``base_url`` + ``api_key``;
- ``dsh``: 本机 DeepSeek Harness, 用**它的账号登录与额度** —— 不需要
  base_url 与 api_key, 也不需要把账号凭证交给 Loomind (见 ``dsh.py``)。

密钥规则 (与全项目一致): 明文只在 ``get_assistant_api_key()`` 里从进程环境
取出, 绝不写文件 / 数据库 / 日志 / UI; ``describe()`` / ``repr`` 只有"有/无"。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional
from urllib.parse import urlparse

from src.application.errors import ConfigurationError

__all__ = [
    "AssistantEnvNames",
    "AssistantConfig",
    "load_assistant_config",
    "get_assistant_api_key",
    "normalize_mode",
    "DEFAULT_ASSISTANT_TIMEOUT_SECONDS",
    "CONNECTION_MODES",
    "MODE_API",
    "MODE_DSH",
    "DEFAULT_DSH_MODEL",
]

DEFAULT_ASSISTANT_TIMEOUT_SECONDS = 60


class AssistantEnvNames:
    ENABLED = "LOOMIND_ASSISTANT_ENABLED"
    BASE_URL = "LOOMIND_ASSISTANT_BASE_URL"
    API_KEY = "LOOMIND_ASSISTANT_API_KEY"
    MODEL = "LOOMIND_ASSISTANT_MODEL"
    TIMEOUT = "LOOMIND_ASSISTANT_TIMEOUT_SECONDS"
    MAX_RETRIES = "LOOMIND_ASSISTANT_MAX_RETRIES"
    JSON_MODE = "LOOMIND_ASSISTANT_JSON_MODE"
    MAX_HISTORY = "LOOMIND_ASSISTANT_MAX_HISTORY"
    MAX_READ_ACTIONS = "LOOMIND_ASSISTANT_MAX_READ_ACTIONS"
    PENDING_TTL = "LOOMIND_ASSISTANT_PENDING_TTL_SECONDS"
    MODE = "LOOMIND_ASSISTANT_MODE"
    DSH_MODEL = "LOOMIND_ASSISTANT_DSH_MODEL"
    DSH_BIN = "LOOMIND_DSH_BIN"

    FALLBACK_BASE_URL = "LOOMIND_AI_BASE_URL"
    FALLBACK_API_KEY = "LOOMIND_AI_API_KEY"
    FALLBACK_MODEL = "LOOMIND_AI_MODEL"
    FALLBACK_MODEL_2 = "LOOMIND_AI_TEXT_MODEL"
    FALLBACK_BASE_URL_2 = "LOOMIND_LLM_API_BASE"
    FALLBACK_API_KEY_2 = "LOOMIND_LLM_API_KEY"
    FALLBACK_MODEL_3 = "LOOMIND_LLM_MODEL"


MODE_API = "api"
MODE_DSH = "dsh"
CONNECTION_MODES = (MODE_API, MODE_DSH)
DEFAULT_DSH_MODEL = "deepseek-flash"


_TRUE = frozenset({"1", "true", "yes", "on", "y", "t"})
_FALSE = frozenset({"0", "false", "no", "off", "n", "f"})


def _bool(value: Any, *, default: bool = False, key: str) -> bool:
    if value is None or not str(value).strip():
        return default
    text = str(value).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    raise ConfigurationError(f"{key} must be a boolean (true/false)", detail={"key": key})


def _int(value: Any, *, default: int, key: str, minimum: int) -> int:
    raw = str(value or "").strip()
    if not raw:
        return default
    try:
        parsed = int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{key} must be an integer", detail={"key": key}) from exc
    if parsed < minimum:
        raise ConfigurationError(
            f"{key} must be >= {minimum}", detail={"key": key, "minimum": minimum}
        )
    return parsed


def _first(*values: Optional[str]) -> Optional[str]:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _is_loopback(host: str) -> bool:
    return host.lower() in ("localhost", "127.0.0.1", "::1", "[::1]")


def normalize_mode(value: Any) -> str:
    """连接方式只接受 ``api`` / ``dsh``; 空值回落 ``api``。"""
    text = str(value or "").strip().lower()
    if not text:
        return MODE_API
    if text not in CONNECTION_MODES:
        raise ConfigurationError(
            "assistant connection mode must be 'api' or 'dsh'",
            detail={"key": AssistantEnvNames.MODE},
        )
    return text


def validate_base_url(url: str) -> str:
    """https 任意 host; http 仅允许本机回环地址。

    禁止把明文 URL 写进异常 detail (host 可能是内部域名), 只回显形状。
    """
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme == "https" and parsed.hostname:
        return str(url).strip().rstrip("/")
    if parsed.scheme == "http" and parsed.hostname and _is_loopback(parsed.hostname):
        return str(url).strip().rstrip("/")
    raise ConfigurationError(
        "assistant base_url must be https, or http on localhost/127.0.0.1",
        detail={"key": AssistantEnvNames.BASE_URL, "shape": "<redacted-url>"},
    )


@dataclass(frozen=True)
class AssistantConfig:
    enabled: bool = False
    base_url: Optional[str] = None
    model: Optional[str] = None
    timeout_seconds: int = DEFAULT_ASSISTANT_TIMEOUT_SECONDS
    max_retries: int = 1
    json_mode: bool = True
    max_history: int = 20
    max_read_actions: int = 3
    pending_ttl_seconds: int = 900
    api_key_present: bool = False
    mode: str = MODE_API
    dsh_model: str = DEFAULT_DSH_MODEL
    dsh_command: str = ""
    sources: Mapping[str, str] = field(default_factory=dict, compare=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "sources", dict(self.sources or {}))

    @property
    def is_dsh(self) -> bool:
        return self.mode == MODE_DSH

    @property
    def has_credentials(self) -> bool:
        """``dsh`` 模式不需要 URL/key (账号在 dsh 那边)。

        自建接口: 本地 loopback 无需 key; 远程 host 必须有 key。
        """
        if self.is_dsh:
            return True
        if not self.base_url:
            return False
        host = urlparse(self.base_url).hostname or ""
        return bool(self.api_key_present or _is_loopback(host))

    def describe(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "base_url_configured": bool(self.base_url),
            "api_key_present": self.api_key_present,
            "mode": self.mode,
            "dsh_model": self.dsh_model,
            "dsh_command_configured": bool(self.dsh_command),
            "model": self.model,
            "timeout_seconds": self.timeout_seconds,
            "max_retries": self.max_retries,
            "json_mode": self.json_mode,
            "max_history": self.max_history,
            "max_read_actions": self.max_read_actions,
            "pending_ttl_seconds": self.pending_ttl_seconds,
            "sources": dict(self.sources),
        }

    def __repr__(self) -> str:
        # 即使将来新增了明文字段, repr 也只展示 describe() 的白名单。
        return "AssistantConfig(%s)" % ", ".join(
            f"{k}={v!r}" for k, v in self.describe().items() if k != "sources"
        )


def load_assistant_config(
    env: Optional[Mapping[str, str]] = None,
    *,
    persisted: Optional[Any] = None,
    persisted_key_present: bool = False,
) -> AssistantConfig:
    """合并三层配置（优先级从高到低）:

    1. 设置页保存的 ``assistant.json``（``persisted``）;
    2. ``LOOMIND_ASSISTANT_*`` 环境变量;
    3. ``LOOMIND_AI_*`` / ``LOOMIND_LLM_*`` 回落。

    ``None`` / 空字符串表示"该项未设置"，继续向下回落；显式 ``False`` 的
    ``enabled`` 会覆盖环境默认。``persisted_key_present`` 只表达"有密文"，
    明文永远不经过本函数。
    """
    source: Mapping[str, str] = os.environ if env is None else env
    get = lambda name: source.get(name) if isinstance(source, Mapping) else None
    n = AssistantEnvNames

    env_enabled = _bool(get(n.ENABLED), key=n.ENABLED)
    enabled = env_enabled
    if persisted is not None and getattr(persisted, "enabled", None) is not None:
        enabled = bool(persisted.enabled)

    raw_url = _first(
        get(n.BASE_URL), get(n.FALLBACK_BASE_URL), get(n.FALLBACK_BASE_URL_2)
    )
    persisted_url = str(getattr(persisted, "base_url", "") or "") if persisted else ""
    base_url = validate_base_url(persisted_url or raw_url) if (persisted_url or raw_url) else None

    model = _first(
        get(n.MODEL), get(n.FALLBACK_MODEL), get(n.FALLBACK_MODEL_2), get(n.FALLBACK_MODEL_3)
    )
    if persisted is not None and getattr(persisted, "model", ""):
        model = str(persisted.model)

    key = _first(get(n.API_KEY), get(n.FALLBACK_API_KEY), get(n.FALLBACK_API_KEY_2))

    mode = normalize_mode(get(n.MODE))
    if persisted is not None and getattr(persisted, "mode", ""):
        mode = normalize_mode(persisted.mode)
    dsh_model = str(get(n.DSH_MODEL) or "").strip() or DEFAULT_DSH_MODEL
    if persisted is not None and getattr(persisted, "dsh_model", ""):
        dsh_model = str(persisted.dsh_model).strip() or DEFAULT_DSH_MODEL
    dsh_command = _first(str(get(n.DSH_BIN) or "")) or ""
    if persisted is not None and getattr(persisted, "dsh_command", ""):
        dsh_command = str(persisted.dsh_command).strip()

    timeout = _int(
        get(n.TIMEOUT),
        default=DEFAULT_ASSISTANT_TIMEOUT_SECONDS,
        key=n.TIMEOUT,
        minimum=1,
    )
    json_mode = _bool(get(n.JSON_MODE), default=True, key=n.JSON_MODE)
    if persisted is not None:
        if getattr(persisted, "timeout_seconds", None) is not None:
            timeout = int(persisted.timeout_seconds)
        if getattr(persisted, "json_mode", None) is not None:
            json_mode = bool(persisted.json_mode)

    origins = []
    if persisted is not None and any(
        [
            getattr(persisted, "enabled", None) is not None,
            bool(getattr(persisted, "base_url", "")),
            bool(getattr(persisted, "model", "")),
            bool(getattr(persisted, "timeout_seconds", None) is not None),
            bool(persisted_key_present),
            bool(getattr(persisted, "mode", "")),
            bool(getattr(persisted, "dsh_model", "")),
            bool(getattr(persisted, "dsh_command", "")),
        ]
    ):
        origins.append("settings")
    if enabled and not origins:
        origins.append("environment")

    return AssistantConfig(
        enabled=enabled,
        base_url=base_url,
        model=model,
        timeout_seconds=timeout,
        max_retries=_int(get(n.MAX_RETRIES), default=1, key=n.MAX_RETRIES, minimum=0),
        json_mode=json_mode,
        max_history=_int(get(n.MAX_HISTORY), default=20, key=n.MAX_HISTORY, minimum=1),
        max_read_actions=_int(
            get(n.MAX_READ_ACTIONS), default=3, key=n.MAX_READ_ACTIONS, minimum=0
        ),
        pending_ttl_seconds=_int(
            get(n.PENDING_TTL), default=900, key=n.PENDING_TTL, minimum=30
        ),
        api_key_present=bool(key) or bool(persisted_key_present),
        mode=mode,
        dsh_model=dsh_model,
        dsh_command=dsh_command,
        sources={"origin": "+".join(origins) if origins else "defaults"},
    )


def get_assistant_api_key(env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """只在发起网络调用前一刻取明文 key; 调用方不得记录 / 透传。"""
    source: Mapping[str, str] = os.environ if env is None else env
    n = AssistantEnvNames
    read = lambda name: source.get(name) if isinstance(source, Mapping) else None
    return _first(
        read(n.API_KEY), read(n.FALLBACK_API_KEY), read(n.FALLBACK_API_KEY_2)
    )
