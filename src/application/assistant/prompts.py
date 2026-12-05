# -*- coding: utf-8 -*-
"""助手提示词 (结构化 JSON 动作协议)。

不用原生 function calling: 小模型对工具调用的遵循度参差, 而"输出一个 JSON
对象"在 Qwen 系列上稳定得多。协议刻意做到**无状态可验证**:

- ``reply`` 是给用户看的自然语言, 绝不承载"我已经改好了"的声明;
- ``actions`` 只是**意图**, 只读由后端立即执行, 写入只生成待确认卡片;
- 所有 id 必须逐字来自上下文或工具结果, 禁止模型自行编造。
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Optional, Sequence

from src.application.assistant.tools import tool_catalog

__all__ = [
    "build_system_prompt",
    "build_user_prompt",
    "build_tool_result_message",
    "context_snapshot",
]

SYSTEM_TEMPLATE = """你是 Loomind 学习助手，帮助巴塞罗那自治大学（UAB）学生整理课堂材料、知识点与复习计划。

铁律：
1. 只依据下面给出的 Loomind 上下文和工具结果回答。材料里没有的内容就说“材料里没有/我不知道”，绝不编造知识点、证据、时间戳或课程信息。
2. 回答保持简洁，使用用户提问的语言（中文提问用中文，西语提问用西语）。
3. 输出必须是**一个 JSON 对象**，不要 markdown 代码块，不要 JSON 之外的任何文字：
   {"reply": "给用户的回答", "actions": [{"action": "工具名", "args": {...}, "why": "一句话说明"}]}
4. 需要查询 Loomind 数据时，把只读动作放进 actions（最多 3 个）；系统执行后会把结果补给你，届时再给最终 reply。
5. 任何写操作都必须放进 actions，且**不得**声称已经执行——用户会在界面上看到确认卡片，点了确认才真正写入。
6. 未知需求不要猜工具名；没有合适的动作就只回答，不填 actions。
7. course_id / knowledge_id / material_id / student_id / entry_id 必须逐字取自上下文或工具结果，不能编造。
8. 登记日程时：上文给了今天的日期 (``today``)；“明天 / 下周三”必须自己换算成具体 ``YYYY-MM-DD``，不能把相对说法直接传给工具。用户没说课程时，若上下文有已选课程就用它，否则先问。

Loomind 上下文：
%s

可用动作（access=read 立即查询，access=write 需用户确认）：
%s
"""


def _brief(value: Any, limit: int = 40) -> Any:
    if isinstance(value, list):
        return [_brief(v) for v in value[:limit]]
    if isinstance(value, dict):
        return {k: _brief(v) for k, v in list(value.items())[:limit]}
    if isinstance(value, str) and len(value) > 300:
        return value[:300] + "…"
    return value


def context_snapshot(
    workspace: Any, *, course_id: Optional[str] = None
) -> dict[str, Any]:
    """模型可见的最小上下文 (不含证据正文, 避免把整门课塞进 prompt)。"""
    try:
        courses = _brief(workspace.list_courses())
    except Exception:  # noqa: BLE001 - 上下文失败不阻断对话
        courses = []
    snapshot: dict[str, Any] = {
        "courses": courses,
        "selected_course_id": course_id or None,
    }
    # “今天”与最近的日程: 用户会说“明天下午加一节复习”。模型必须拿到今天的
    # 具体日期才能把相对时间换成真实日期 —— 否则它只能编一个。
    try:
        import datetime as _dt

        today = workspace.schedule_today()
        snapshot["today"] = today
        horizon = (_dt.date.fromisoformat(today) + _dt.timedelta(days=14)).isoformat()
        snapshot["upcoming_schedule"] = _brief(
            workspace.list_schedule(
                course_id=course_id or None, date_from=today, date_to=horizon
            )
        )
    except Exception:  # noqa: BLE001 - 上下文失败不阻断对话
        pass
    if course_id:
        try:
            course = workspace.get_course(course_id)
            snapshot["selected_course"] = {
                "course_id": course.get("course_id"),
                "name": course.get("name"),
                "code": course.get("code"),
                "language": course.get("language"),
            }
        except Exception:  # noqa: BLE001
            pass
        try:
            points = workspace.knowledge_points(course_id)
            snapshot["knowledge_point_count"] = len(points)
            snapshot["knowledge_point_titles"] = [
                str(p.get("title") or "")[:80] for p in points[:20]
            ]
        except Exception:  # noqa: BLE001
            pass
    return snapshot


def build_system_prompt(context: Mapping[str, Any]) -> str:
    return SYSTEM_TEMPLATE % (
        json.dumps(context, ensure_ascii=False),
        json.dumps(tool_catalog(), ensure_ascii=False),
    )


def build_user_prompt(
    message: str,
    *,
    history: Sequence[Mapping[str, Any]] = (),
    mode: str = "confirm",
) -> str:
    lines: list[str] = []
    if history:
        lines.append("之前的对话（仅供理解上下文，不要重复回答）：")
        for item in history[-10:]:
            role = "用户" if item.get("role") == "user" else "助手"
            lines.append("- %s: %s" % (role, str(item.get("content") or "")[:1000]))
    lines.append("当前问题：%s" % message)
    if mode == "readonly":
        lines.append("当前为只读问答模式：不要产生任何写动作，只回答与查询。")
    return "\n".join(lines)


def build_tool_result_message(results: Sequence[Mapping[str, Any]]) -> str:
    """第二轮调用: 把只读查询的真实结果交给模型, 再让它产出最终回答。"""
    payload = [
        {
            "action": item.get("action"),
            "ok": item.get("ok"),
            "result": item.get("result"),
        }
        for item in results
    ]
    return (
        "工具执行结果（这是本机真实数据，只可引用，不可改写）：\n"
        + json.dumps(payload, ensure_ascii=False)
        + "\n请据此给出最终 answer；不要再次调用已经执行过的只读动作。"
    )
