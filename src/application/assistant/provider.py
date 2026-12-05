# -*- coding: utf-8 -*-
"""对话模型 provider: OpenAI-compatible ``/chat/completions`` (标准库实现)。

与 ``src/application/ai/provider.py`` 刻意分开:

- AI 抽取管线要的是"一条 prompt -> JSON 文本", 且不允许 HTTP loopback;
- 助手要的是"system + 多轮 history -> JSON 文本", 本机小模型常常就跑在
  ``http://127.0.0.1:<port>/v1``, 所以这里放宽 **仅 loopback** 的 http。

两者共用同一条供应链形状 (urllib + 有界重试 + 密钥只从环境取), 但互不
依赖, 改一个不会让另一条链路红。

安全边界:

- 明文 key 只经构造参数进入 ``_post_json`` 的 header, 绝不进 repr / 异常 /
  日志 / 返回值; 异常 detail 只有 host/model/http_status。
- 请求体只有 ``model/messages`` (+ 可选 ``response_format``), 没有任何本机
  路径、数据库内容或用户原文以外的东西 —— 上下文由 service 层显式构造。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import urlparse

from src.application.errors import ConfigurationError, ProcessingError

__all__ = [
    "ChatMessage",
    "ChatCompletionProvider",
    "FakeChatProvider",
    "AssistantRequestError",
    "CHAT_PROVIDER_NAME",
    "FAKE_CHAT_PROVIDER_NAME",
]

CHAT_PROVIDER_NAME = "assistant-openai-compatible"
FAKE_CHAT_PROVIDER_NAME = "assistant-fake"


class AssistantRequestError(ProcessingError):
    """模型请求失败 (超时 / 4xx / 5xx / 网络错误 / 畸形响应)。

    ``detail`` 只含 host/model/http_status 形状, 绝无 key 与正文。
    """

    def __init__(self, message: str, detail: Optional[Mapping[str, Any]] = None) -> None:
        super().__init__(message, detail=dict(detail) if detail else None)


@dataclass(frozen=True)
class ChatMessage:
    role: str
    content: str

    def to_dict(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content}


class FakeChatProvider:
    """确定性测试替身 (零出站)。

    不是模型: 输出固定声明"本地 fixture", 并可按 ``replies`` 逐条回放,
    让动作协议测试不依赖真实网络。
    """

    name = FAKE_CHAT_PROVIDER_NAME

    def __init__(self, replies: Optional[Sequence[str]] = None) -> None:
        self._replies = list(replies or [])
        self.calls: list[list[ChatMessage]] = []

    @property
    def model(self) -> str:
        return "fake-chat"

    def chat(
        self, messages: Sequence[ChatMessage], *, timeout_seconds: int = 60
    ) -> str:
        self.calls.append(list(messages))
        if self._replies:
            reply = self._replies.pop(0)
        else:
            reply = json.dumps(
                {"reply": "【本地 fixture 回复 —— 未调用模型】", "actions": []},
                ensure_ascii=False,
            )
        _ = timeout_seconds
        return reply


class ChatCompletionProvider:
    """OpenAI-compatible chat provider。

    ``base_url`` 由 ``AssistantConfig`` 校验过 (https 任意 host / http 仅
    loopback), 这里再校验一次是为了防止绕过配置直接构造。
    """

    name = CHAT_PROVIDER_NAME

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: Optional[str] = None,
        timeout_seconds: int = 60,
        max_retries: int = 1,
        json_mode: bool = True,
    ) -> None:
        from src.application.assistant.config import validate_base_url

        self._base_url = validate_base_url(base_url)
        self._host = str(urlparse(self._base_url).hostname or "")
        if not isinstance(model, str) or not model.strip():
            raise ConfigurationError("assistant model must be a non-empty string")
        self._model = model.strip()
        self._api_key = (api_key or "").strip()
        self._timeout = int(timeout_seconds)
        self._max_retries = max(0, int(max_retries))
        self._json_mode = bool(json_mode)
        # 远程 host 没有 key 时不发请求: 与 config.has_credentials 同一口径。
        if self._api_key or not self._loopback:
            if not self._api_key:
                raise ConfigurationError(
                    "assistant API key is required for a non-loopback endpoint"
                )

    @property
    def _loopback(self) -> bool:
        return self._host.lower() in ("localhost", "127.0.0.1", "::1", "[::1]")

    @property
    def model(self) -> str:
        return self._model

    @property
    def api_host(self) -> str:
        return self._host

    def describe(self) -> dict[str, Any]:
        return {
            "provider": self.name,
            "model": self._model,
            "host": self._host,
            "api_key_present": bool(self._api_key),
        }

    def __repr__(self) -> str:
        return "%s(host=%r, model=%r, api_key=<redacted>)" % (
            type(self).__name__,
            self._host,
            self._model,
        )

    def chat(
        self, messages: Sequence[ChatMessage], *, timeout_seconds: Optional[int] = None
    ) -> str:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": [m.to_dict() for m in messages],
        }
        if self._json_mode:
            payload["response_format"] = {"type": "json_object"}
        return self._post_json(payload, int(timeout_seconds or self._timeout))

    def _post_json(self, payload: Mapping[str, Any], timeout_seconds: int) -> str:
        url = self._base_url + "/chat/completions"
        body = json.dumps(dict(payload), ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = "Bearer " + self._api_key
        attempts = 1 + self._max_retries
        last_error: Optional[BaseException] = None
        for attempt in range(attempts):
            request = urllib.request.Request(
                url, data=body, headers=headers, method="POST"
            )
            try:
                with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
                    raw = response.read().decode("utf-8", "replace")
                parsed = json.loads(raw)
                content = parsed["choices"][0]["message"]["content"]
                if not isinstance(content, str):
                    raise TypeError("message.content is not a string")
                return content
            except urllib.error.HTTPError as exc:
                last_error = exc
                try:
                    status = int(exc.code)
                except (TypeError, ValueError):
                    status = 0
                detail = {"host": self._host, "model": self._model, "http_status": status}
                if status in (401, 403):
                    raise AssistantRequestError(
                        "assistant model authentication failed; check the configured key",
                        detail=detail,
                    ) from exc
                if status == 429 or 500 <= status <= 599:
                    if attempt < attempts - 1:
                        time.sleep(min(2.0, 0.5 * (2**attempt)))
                        continue
                    raise AssistantRequestError(
                        "assistant model is unavailable after bounded retries "
                        "(HTTP %d)" % status,
                        detail=detail,
                    ) from exc
                raise AssistantRequestError(
                    "assistant model request failed (HTTP %d)" % status, detail=detail
                ) from exc
            except (TimeoutError, OSError) as exc:
                last_error = exc
                if attempt < attempts - 1:
                    time.sleep(min(2.0, 0.5 * (2**attempt)))
                    continue
            except (ValueError, KeyError, IndexError, TypeError) as exc:
                raise AssistantRequestError(
                    "assistant model returned a malformed response",
                    detail={"host": self._host, "model": self._model},
                ) from exc
        raise AssistantRequestError(
            "assistant model request failed; check the endpoint and timeout",
            detail={"host": self._host, "model": self._model},
        ) from last_error
