# -*- coding: utf-8 -*-
"""Loomind 助手: 本地 / 自建 OpenAI-compatible 模型的对话入口。

公开面刻意很小: 配置 -> provider -> service -> Workspace 薄方法 -> HTTP。
写动作一律先出确认令牌, 不经用户点击不落库。
"""

from src.application.assistant.config import (
    AssistantConfig,
    AssistantEnvNames,
    load_assistant_config,
    get_assistant_api_key,
)
from src.application.assistant.provider import (
    ChatCompletionProvider,
    ChatMessage,
    FakeChatProvider,
    AssistantRequestError,
)
from src.application.assistant.service import AssistantService

__all__ = [
    "AssistantConfig",
    "AssistantEnvNames",
    "AssistantRequestError",
    "AssistantService",
    "ChatCompletionProvider",
    "ChatMessage",
    "FakeChatProvider",
    "get_assistant_api_key",
    "load_assistant_config",
]
