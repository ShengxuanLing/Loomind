# -*- coding: utf-8 -*-
"""助手编排: 模型输出 -> 只读执行 / 写入待确认 -> 用户确认后落库。

一轮对话最多两次模型调用:

    用户问题
      -> 模型 (上下文 + 工具清单 + 历史)
      -> 若请求了只读动作, 执行并把真实结果回灌
      -> 模型 (带工具结果) 给最终答复
      -> 写动作只生成确认令牌, 不执行

确认令牌单次有效、有 TTL、总数有上限; 拒绝与执行都通过同一个入口,
所以不存在"模型说改了就改了"的旁路。
"""

from __future__ import annotations

import secrets
import threading
import time
from typing import Any, Mapping, Optional, Sequence

from src.application.errors import InvalidInputError, NotFoundError

from src.application.assistant.actions import parse_model_output
from src.application.assistant.config import AssistantConfig
from src.application.assistant.prompts import (
    build_system_prompt,
    build_tool_result_message,
    build_user_prompt,
    context_snapshot,
)
from src.application.assistant.provider import ChatMessage
from src.application.assistant.tools import TOOLS, run_tool

__all__ = ["AssistantService", "MAX_MESSAGE_CHARS", "MAX_HISTORY_ITEMS"]

MAX_MESSAGE_CHARS = 4000
MAX_HISTORY_ITEMS = 20
MAX_PENDING = 50
MAX_WRITE_ACTIONS = 5


def _trim(value: Any, *, limit: int = 60) -> Any:
    if isinstance(value, list):
        return [_trim(v) for v in value[:limit]]
    if isinstance(value, dict):
        return {k: _trim(v) for k, v in list(value.items())[:limit]}
    if isinstance(value, str) and len(value) > 3000:
        return value[:3000] + "…(truncated)"
    return value


class AssistantService:
    """无持久化状态的对话编排 (会话历史由前端持有, 只有待确认项在内存)。"""

    def __init__(
        self,
        workspace: Any,
        *,
        provider: Any,
        config: Optional[AssistantConfig] = None,
        clock: Any = None,
    ) -> None:
        self._workspace = workspace
        self._provider = provider
        self._config = config or AssistantConfig(enabled=True)
        self._time = clock or time.time
        self._pending: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # 查询面
    # ------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        with self._lock:
            pending = len(self._pending)
        return {
            "enabled": True,
            "provider": str(getattr(self._provider, "name", "assistant-provider")),
            "model": str(getattr(self._provider, "model", "") or ""),
            "tools": len(TOOLS),
            "write_tools": sum(1 for t in TOOLS.values() if t.access == "write"),
            "pending": pending,
            "write_policy": "confirm-required",
            "max_history": self._config.max_history,
        }

    def tool_catalog(self) -> list[dict[str, Any]]:
        from src.application.assistant.tools import tool_catalog

        return tool_catalog()

    # ------------------------------------------------------------------
    # 对话
    # ------------------------------------------------------------------

    def chat(
        self,
        message: str,
        *,
        history: Optional[Sequence[Mapping[str, Any]]] = None,
        course_id: Optional[str] = None,
        mode: str = "confirm",
    ) -> dict[str, Any]:
        text = str(message or "").strip()
        if not text:
            raise InvalidInputError("message is required")
        if len(text) > MAX_MESSAGE_CHARS:
            raise InvalidInputError(
                f"message exceeds {MAX_MESSAGE_CHARS} characters"
            )
        mode = str(mode or "confirm").strip().lower()
        if mode not in ("confirm", "readonly"):
            raise InvalidInputError("mode must be 'confirm' or 'readonly'")
        clean_history = self._clean_history(history)

        context = context_snapshot(self._workspace, course_id=course_id)
        system = build_system_prompt(context)
        user_prompt = build_user_prompt(text, history=clean_history, mode=mode)
        messages = [ChatMessage("system", system), ChatMessage("user", user_prompt)]
        first = self._call_model(messages)
        parsed = parse_model_output(first)

        warnings = list(parsed.warnings)
        reads = [a for a in parsed.actions if a["access"] == "read"][
            : max(0, self._config.max_read_actions)
        ]
        writes = [a for a in parsed.actions if a["access"] == "write"][:MAX_WRITE_ACTIONS]
        results: list[dict[str, Any]] = []
        if reads:
            for action in reads:
                results.append(self._execute_read(action))
            second = self._call_model(
                messages + [ChatMessage("user", build_tool_result_message(results))]
            )
            parsed2 = parse_model_output(second)
            warnings.extend(parsed2.warnings)
            if parsed2.reply:
                parsed = parsed2
            if parsed2.actions:
                writes = [a for a in parsed2.actions if a["access"] == "write"][
                    :MAX_WRITE_ACTIONS
                ]

        if mode == "readonly" and writes:
            warnings.append("只读模式下收到的写动作已全部忽略。")
            writes = []

        pending = [self._issue(action) for action in writes]
        return {
            "reply": parsed.reply,
            "pending": pending,
            "tool_results": [
                {"action": r["action"], "ok": r["ok"]} for r in results
            ],
            "warnings": warnings,
            "model": str(getattr(self._provider, "model", "") or ""),
            "mode": mode,
        }

    # ------------------------------------------------------------------
    # 确认
    # ------------------------------------------------------------------

    def confirm(self, token: str, approve: bool) -> dict[str, Any]:
        key = str(token or "").strip()
        with self._lock:
            entry = self._pending.pop(key, None)
            self._expire_locked()
        if entry is None:
            raise NotFoundError("confirmation token is invalid or expired")
        base = {
            "token": key,
            "action": entry["action"],
            "why": entry.get("why", ""),
        }
        if not approve:
            return {**base, "status": "rejected"}
        try:
            result = run_tool(self._workspace, entry["action"], entry["args"])
        except Exception as exc:  # noqa: BLE001 - 结构化错误给用户, 不泄 traceback
            return {
                **base,
                "status": "failed",
                "error": str(exc)[:500],
            }
        return {**base, "status": "executed", "result": _trim(result)}

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    def _clean_history(
        self, history: Optional[Sequence[Mapping[str, Any]]]
    ) -> list[dict[str, str]]:
        if not history:
            return []
        out: list[dict[str, str]] = []
        for item in list(history)[-MAX_HISTORY_ITEMS:]:
            if not isinstance(item, Mapping):
                continue
            role = str(item.get("role") or "")
            if role not in ("user", "assistant"):
                continue
            content = str(item.get("content") or "").strip()
            if content:
                out.append({"role": role, "content": content[:2000]})
        return out[-self._config.max_history :]

    def _call_model(self, messages: Sequence[ChatMessage]) -> str:
        return self._provider.chat(
            list(messages), timeout_seconds=self._config.timeout_seconds
        )

    def _execute_read(self, action: Mapping[str, Any]) -> dict[str, Any]:
        try:
            result = run_tool(self._workspace, str(action["action"]), action.get("args") or {})
            return {"action": action["action"], "ok": True, "result": _trim(result, limit=20)}
        except Exception as exc:  # noqa: BLE001 - 查询失败喂给模型, 不中断对话
            return {
                "action": action["action"],
                "ok": False,
                "error": str(exc)[:500],
            }

    def _expire_locked(self) -> None:
        now = float(self._time())
        ttl = self._config.pending_ttl_seconds
        expired = [k for k, v in self._pending.items() if now - float(v["created"]) > ttl]
        for key in expired:
            self._pending.pop(key, None)

    def _issue(self, action: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._expire_locked()
            while len(self._pending) >= MAX_PENDING:
                oldest = min(self._pending, key=lambda k: self._pending[k]["created"])
                self._pending.pop(oldest, None)
            token = secrets.token_urlsafe(12)
            self._pending[token] = {
                "action": str(action["action"]),
                "args": dict(action.get("args") or {}),
                "why": str(action.get("why") or ""),
                "created": float(self._time()),
            }
        return {
            "token": token,
            "action": action["action"],
            "why": action.get("why", ""),
            **({"schedule": dict(action.get("args") or {})} if action["action"] == "create_schedule_entry" else {}),
            "summary": self._summary(str(action["action"]), action.get("args") or {}),
        }

    @staticmethod
    def _summary(action: str, args: Any) -> str:
        parts = [f"{k}={str(v)[:60]}" for k, v in sorted((args or {}).items())]
        return "%s(%s)" % (action, ", ".join(parts[:5]))
