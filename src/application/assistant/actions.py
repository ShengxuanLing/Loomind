# -*- coding: utf-8 -*-
"""模型输出解析 (容错但绝不静默放行)。

小模型偶尔会包 ```json``` 代码块、在 JSON 前后加一句寒暄、或把字段名写错。
这里做有限容错 (剥围栏 / 截取最外层对象), 但**不猜测动作名**: 未知动作一律
丢弃并回报 warning, 由 UI 显示给用户。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from src.application.assistant.tools import TOOLS

__all__ = ["ParsedReply", "parse_model_output"]

_FENCE = re.compile(r"^\s*```(?:json|JSON)?\s*|\s*```\s*$")


@dataclass(frozen=True)
class ParsedReply:
    reply: str
    actions: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _truncate(text: str, limit: int) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[:limit] + "…(truncated)"


def _extract_json(text: str) -> Any:
    raw = _FENCE.sub("", str(text or "")).strip()
    try:
        return json.loads(raw)
    except ValueError:
        pass
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object found")
    return json.loads(raw[start : end + 1])


def parse_model_output(
    text: str, *, max_reply_chars: int = 6000, max_actions: int = 8
) -> ParsedReply:
    warnings: list[str] = []
    try:
        payload = _extract_json(text)
    except (ValueError, TypeError):
        return ParsedReply(
            reply=_truncate(text, max_reply_chars) or "（模型返回空内容）",
            warnings=["模型未返回可解析的 JSON，已按原文展示；本次不执行任何动作。"],
        )
    if not isinstance(payload, dict):
        return ParsedReply(
            reply=_truncate(text, max_reply_chars),
            warnings=["模型返回的 JSON 不是对象；本次不执行任何动作。"],
        )

    reply = _truncate(payload.get("reply") or "", max_reply_chars)
    raw_actions = payload.get("actions") or []
    if not isinstance(raw_actions, list):
        warnings.append("actions 字段不是数组，已忽略。")
        raw_actions = []

    actions: list[dict[str, Any]] = []
    for item in raw_actions[:max_actions]:
        if not isinstance(item, dict):
            warnings.append("忽略一个形状错误的动作。")
            continue
        name = str(item.get("action") or "").strip()
        if not name:
            warnings.append("忽略一个没有 action 名称的动作。")
            continue
        if name not in TOOLS:
            warnings.append("模型请求了不存在的动作 %s，已忽略。" % name[:80])
            continue
        args = item.get("args") or {}
        if "args" in item and not isinstance(item["args"], dict):
            warnings.append("动作 %s 的 args 不是对象，已忽略。" % name)
            continue
        actions.append(
            {
                "action": name,
                "args": dict(args),
                "why": _truncate(item.get("why") or "", 300),
                "access": TOOLS[name].access,
            }
        )
    if len(raw_actions) > max_actions:
        warnings.append("动作数量超过上限 %d，多余部分已忽略。" % max_actions)
    if not reply and not actions:
        warnings.append("模型返回空内容。")
    return ParsedReply(reply=reply, actions=actions, warnings=warnings)
