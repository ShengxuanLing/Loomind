# -*- coding: utf-8 -*-
"""助手动作注册表 (读操作即时执行, 写操作必须先经用户确认)。

这里是助手能碰到 Loomind 数据的**唯一白名单**。模型只能在提示词里看到
本表列出的名字与参数; service 层执行前再用同一张表校验, 因此:

- 模型编造的工具名不会被执行 (直接丢弃并回报 warning);
- 写操作不会因为"模型说已经做了"而绕过确认令牌;
- 参数形状错在落库前就被拒, 不会把 TypeError 变成 500。

写操作全部落在既有 Workspace 方法上 (课程/课堂/知识点审核/学生/材料删除/
日程)。日程是唯一自带持久化表的写入动作 (m006); 其余工具仍然只调用已有
业务方法, 不另开写入路径。手工新建的知识点默认 ``unverified`` +
``needs_verification=True``, 与 Evidence-first 原则一致: 没有证据就不能
冒充"已验证"。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

from src.application.errors import InvalidInputError

__all__ = ["Tool", "TOOLS", "tool_catalog", "validate_args", "run_tool"]

_READ = "read"
_WRITE = "write"


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    access: str
    params: Mapping[str, Mapping[str, Any]]
    runner: Callable[[Any, Mapping[str, Any]], Any]


def _p(kind: str = "string", *, required: bool = False, description: str = "",
       max_length: Optional[int] = None) -> dict[str, Any]:
    out: dict[str, Any] = {"type": kind, "required": required, "description": description}
    if max_length is not None:
        out["maxLength"] = max_length
    return out


def _trim(value: Any, *, limit: int = 40) -> Any:
    """压缩返回给模型的结果 (工具结果只用于回答, 不是完整导出)。"""
    if isinstance(value, list):
        return [_trim(item, limit=limit) for item in value[:limit]]
    if isinstance(value, dict):
        return {key: _trim(item, limit=limit) for key, item in list(value.items())[:limit]}
    if isinstance(value, str) and len(value) > 4000:
        return value[:4000] + "…(truncated)"
    return value


# ---------------------------------------------------------------- read

def _r_list_courses(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.list_courses())


def _r_get_course(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.get_course(a["course_id"]))


def _r_list_sessions(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.list_sessions(a["course_id"]))


def _r_get_session(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.get_session(a["session_id"]))


def _r_list_materials(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.list_materials(a["course_id"]))


def _r_get_material(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.get_material(a["course_id"], a["material_id"]))


def _r_knowledge_points(ws: Any, a: Mapping[str, Any]) -> Any:
    points = ws.knowledge_points(
        a["course_id"], search=a.get("search") or None
    )
    if a.get("status"):
        wanted = str(a["status"]).lower()
        points = [
            p for p in points
            if wanted == str(p.get("review_status") or "").lower()
            or wanted == str(p.get("validation_status") or "").lower()
        ]
    return _trim(points[: int(a.get("limit", 30))])


def _r_get_knowledge_point(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.knowledge_point(a["course_id"], a["knowledge_id"]))


def _r_knowledge_evidence(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.knowledge_evidence(a["course_id"], a["knowledge_id"]))


def _r_knowledge_trace(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.knowledge_trace(a["course_id"], a["knowledge_id"]))


def _r_dashboard(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.dashboard(a.get("course_id") or None))


def _r_today(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.today())


def _r_my_courses(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.my_courses(lang=str(a.get("lang") or "zh")))


def _r_course_summary(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.course_summary(a["course_id"], lang=str(a.get("lang") or "zh")))


def _r_knowledge_map(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.knowledge_map(a["course_id"]))


def _r_review_candidates(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.review_candidates(a["course_id"]))


def _r_list_students(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.list_students(a["course_id"]))


def _r_student_state(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.student_state(a["course_id"], a["student_id"]))


def _r_list_exercises(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.list_exercises(a["course_id"]))


def _r_study_plan(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.study_plan(a["course_id"], a["student_id"]))


def _r_health(ws: Any, a: Mapping[str, Any]) -> Any:
    return _trim(ws.health())


def _r_list_schedule(ws: Any, a: Mapping[str, Any]) -> Any:
    """日程查询 (读)。

    默认区间是“今天起 14 天”: 用户问“明天下午有什么”时模型不需要自己
    知道今天几号 —— 上下文里也给了 ``today``, 但工具自身的默认值仍然是
    完整的, 单靠工具也能用。
    """
    import datetime as _dt

    today = ws.schedule_today()
    date_from = str(a.get("date_from") or today)
    date_to = str(a.get("date_to") or "")
    if not date_to:
        date_to = (
            _dt.date.fromisoformat(date_from) + _dt.timedelta(days=13)
        ).isoformat()
    entries = ws.list_schedule(
        course_id=a.get("course_id") or None,
        date_from=date_from,
        date_to=date_to,
        status=a.get("status") or None,
        kind=a.get("kind") or None,
    )
    return {"today": today, "range": [date_from, date_to], "entries": entries}


# ---------------------------------------------------------------- write

def _w_create_course(ws: Any, a: Mapping[str, Any]) -> Any:
    return ws.create_course(
        a["name"], code=str(a.get("code") or ""), language=a.get("language") or None
    )


def _w_update_course(ws: Any, a: Mapping[str, Any]) -> Any:
    fields = {
        key: a[key]
        for key in ("name", "code", "language")
        if key in a
    }
    if not fields:
        raise InvalidInputError("update_course needs at least one field to change")
    if "code" in fields:
        fields["code"] = str(fields["code"])
    return ws.update_course(a["course_id"], **fields)


def _w_create_session(ws: Any, a: Mapping[str, Any]) -> Any:
    return ws.create_session(
        a["course_id"],
        session_number=int(a.get("session_number", 0)),
        date=str(a.get("date") or ""),
        title=str(a.get("title") or ""),
    )


def _w_register_kp(ws: Any, a: Mapping[str, Any]) -> Any:
    """新增或修改知识点 (同 knowledge_id 幂等覆盖)。"""
    refs = [str(ref) for ref in (a.get("evidence_refs") or []) if str(ref)]
    payload: dict[str, Any] = {
        "knowledge_id": str(a.get("knowledge_id") or "").strip(),
        "title": str(a["title"]).strip(),
        "content": str(a["content"]).strip(),
        "importance": str(a.get("importance") or "medium").strip().lower(),
        "original_terms": [str(t) for t in (a.get("original_terms") or []) if str(t)],
        "related_points": [str(t) for t in (a.get("related_points") or []) if str(t)],
        "evidence_refs": refs,
        # 手工创建没有证据支撑 -> 明确标成待验证, 绝不冒充已核验事实。
        "needs_verification": True if not refs else bool(a.get("needs_verification", True)),
        "validation_status": "unverified",
        "review_status": "pending",
        "knowledge_score": 0.0,
        "confidence": "medium",
        "metadata": {
            "origin": "assistant",
            "knowledge_score_source": {
                "formula": "knowledge_score_from_counts",
                "formula_version": "evidence-support-v1",
                "support_count": len(refs),
                "conflict_count": 0,
            },
        },
    }
    if not payload["knowledge_id"]:
        from src.models import KnowledgePoint

        payload["knowledge_id"] = "akp-" + KnowledgePoint().knowledge_id[:16]
    # 有证据时按既有确定性公式算分 (与 AI 路径同一真源)。
    if refs:
        from src.knowledge_validation import knowledge_score_from_counts

        score = knowledge_score_from_counts(len(refs))
        payload["knowledge_score"] = score
        payload["metadata"]["knowledge_score_source"]["value"] = score
    ctx = ws.context(a["course_id"])
    stored = ctx.workflow.register_knowledge_point(payload)
    # 写入必须两边都改: org 是权威, processing.structure 是重启恢复的载体。
    from src.models import KnowledgePoint as _KP

    ctx.processing.structure.add_knowledge_point(_KP.from_dict(dict(payload)))
    ws._flush_knowledge(a["course_id"])
    return _trim(stored)


def _w_review_confirm(ws: Any, a: Mapping[str, Any]) -> Any:
    kw: dict[str, Any] = {}
    if a.get("note"):
        kw["note"] = str(a["note"])
    if a.get("evidence_ids"):
        kw["selected_evidence_ids"] = [str(e) for e in a["evidence_ids"]]
    return ws.review_confirm(a["course_id"], a["knowledge_id"], **kw)


def _w_review_reject(ws: Any, a: Mapping[str, Any]) -> Any:
    return ws.review_reject(
        a["course_id"], a["knowledge_id"], note=str(a.get("note") or "") or None
    )


def _w_review_keep(ws: Any, a: Mapping[str, Any]) -> Any:
    return ws.review_keep_unverified(
        a["course_id"], a["knowledge_id"], note=str(a.get("note") or "") or None
    )


def _w_resolve_conflict(ws: Any, a: Mapping[str, Any]) -> Any:
    return ws.review_resolve_conflict(
        a["course_id"],
        a["knowledge_id"],
        selected_evidence_ids=[str(e) for e in (a.get("evidence_ids") or [])],
        note=str(a.get("note") or "") or None,
    )


def _w_create_student(ws: Any, a: Mapping[str, Any]) -> Any:
    return ws.create_student(
        a["course_id"], a["student_id"], a.get("display_name") or None
    )


def _w_delete_material(ws: Any, a: Mapping[str, Any]) -> Any:
    return ws.delete_material(a["course_id"], a["material_id"])


def _w_create_schedule(ws: Any, a: Mapping[str, Any]) -> Any:
    return ws.create_schedule_entry(
        a["course_id"],
        a["title"],
        a["date"],
        start=str(a.get("start") or ""),
        end=str(a.get("end") or ""),
        kind=str(a.get("kind") or "study"),
        notes=str(a.get("notes") or ""),
        # 助手登记必须可识别: 用户在日程页能看出“这条是谁放的”。
        source="assistant",
    )


def _w_update_schedule(ws: Any, a: Mapping[str, Any]) -> Any:
    fields = {
        key: a[key]
        for key in (
            "course_id",
            "title",
            "date",
            "start",
            "end",
            "kind",
            "notes",
            "status",
        )
        if key in a
    }
    return ws.update_schedule_entry(a["entry_id"], **fields)


def _w_delete_schedule(ws: Any, a: Mapping[str, Any]) -> Any:
    return ws.delete_schedule_entry(a["entry_id"])


_COURSE = _p(required=True, description="课程 ID (逐字取自上下文或 list_courses)",
             max_length=200)
_KP = _p(required=True, description="知识点 ID", max_length=200)

TOOLS: dict[str, Tool] = {}


def _register(
    name: str,
    description: str,
    access: str,
    params: Mapping[str, Mapping[str, Any]],
    runner: Callable[[Any, Mapping[str, Any]], Any],
) -> None:
    TOOLS[name] = Tool(name, description, access, dict(params), runner)


_register("list_courses", "列出全部课程 (id / 名称 / 代码)", _READ, {}, _r_list_courses)
_register("get_course", "查看一门课程的详情", _READ, {"course_id": _COURSE}, _r_get_course)
_register("list_sessions", "列出课程的课堂", _READ, {"course_id": _COURSE}, _r_list_sessions)
_register("get_session", "查看一节课堂的详情", _READ,
          {"session_id": _p(required=True, description="课堂 ID", max_length=200)}, _r_get_session)
_register("list_materials", "列出课程的材料及处理状态", _READ,
          {"course_id": _COURSE}, _r_list_materials)
_register("get_material", "查看一份材料的详情", _READ,
          {"course_id": _COURSE,
           "material_id": _p(required=True, description="材料 ID", max_length=200)}, _r_get_material)
_register("list_knowledge_points", "列出课程知识点，可按关键词或状态筛选", _READ,
          {"course_id": _COURSE,
           "search": _p(description="标题/内容关键词"),
           "status": _p(description="review_status 或 validation_status"),
           "limit": _p("integer", description="最多返回条数 (默认 30, 上限 100)")},
          _r_knowledge_points)
_register("get_knowledge_point", "查看一个知识点的完整字段", _READ,
          {"course_id": _COURSE, "knowledge_id": _KP}, _r_get_knowledge_point)
_register("knowledge_evidence", "查看知识点挂接的原始证据", _READ,
          {"course_id": _COURSE, "knowledge_id": _KP}, _r_knowledge_evidence)
_register("knowledge_trace", "查看知识点的完整溯源链", _READ,
          {"course_id": _COURSE, "knowledge_id": _KP}, _r_knowledge_trace)
_register("dashboard", "概览页指标 (课程健康度 / 证据支持度)", _READ,
          {"course_id": _p(description="可选；不填为全部课程", max_length=200)}, _r_dashboard)
_register("today", "今天的课堂与待办", _READ, {}, _r_today)
_register("my_courses", "全部课程的逐课程总览", _READ,
          {"lang": _p(description="zh/es/ca，默认 zh", max_length=8)}, _r_my_courses)
_register("course_summary", "一门课程的汇总", _READ,
          {"course_id": _COURSE,
           "lang": _p(description="zh/es/ca，默认 zh", max_length=8)}, _r_course_summary)
_register("knowledge_map", "课程知识地图与证据回溯", _READ,
          {"course_id": _COURSE}, _r_knowledge_map)
_register("review_candidates", "待人工审核的知识点", _READ,
          {"course_id": _COURSE}, _r_review_candidates)
_register("list_students", "列出课程学生", _READ, {"course_id": _COURSE}, _r_list_students)
_register("student_state", "查看学生学习状态", _READ,
          {"course_id": _COURSE,
           "student_id": _p(required=True, description="学生 ID", max_length=200)},
          _r_student_state)
_register("list_exercises", "列出课程练习", _READ, {"course_id": _COURSE}, _r_list_exercises)
_register("study_plan", "学生的复习计划", _READ,
          {"course_id": _COURSE,
           "student_id": _p(required=True, description="学生 ID", max_length=200)},
          _r_study_plan)
_register("health", "系统健康状态与运行模式", _READ, {}, _r_health)
_register("list_schedule", "查看日程 (默认今天起 14 天)，可按课程 / 日期区间 / 状态筛选", _READ,
          {"course_id": _p(description="可选；不填为全部课程", max_length=200),
           "date_from": _p(description="起始日期 YYYY-MM-DD (默认今天)", max_length=10),
           "date_to": _p(description="结束日期 YYYY-MM-DD (默认起始 +13 天)", max_length=10),
           "status": _p(description="planned / done / cancelled", max_length=20),
           "kind": _p(description="class / study", max_length=20)}, _r_list_schedule)

_register("create_course", "新建课程", _WRITE,
          {"name": _p(required=True, description="课程名称", max_length=200),
           "code": _p(description="课程代码", max_length=100),
           "language": _p(description="es/ca/zh", max_length=8)}, _w_create_course)
_register("update_course", "修改课程的名称 / 代码 / 语言", _WRITE,
          {"course_id": _COURSE,
           "name": _p(description="新名称", max_length=200),
           "code": _p(description="新代码", max_length=100),
           "language": _p(description="新语言", max_length=8)}, _w_update_course)
_register("create_session", "新增一节课堂", _WRITE,
          {"course_id": _COURSE,
           "session_number": _p("integer", description="课次序号"),
           "date": _p(description="日期 YYYY-MM-DD", max_length=40),
           "title": _p(description="课堂标题", max_length=300)}, _w_create_session)
_register("register_knowledge_point", "新增或修改知识点；传 knowledge_id 时为修改", _WRITE,
          {"course_id": _COURSE,
           "knowledge_id": _p(description="修改时必填；新增时留空自动生成", max_length=200),
           "title": _p(required=True, description="知识点标题", max_length=300),
           "content": _p(required=True, description="知识点内容", max_length=4000),
           "importance": _p(description="high/medium/low", max_length=20),
           "evidence_refs": _p("array", description="真实存在的证据 ID 数组"),
           "original_terms": _p("array", description="原文术语"),
           "related_points": _p("array", description="相关知识点 ID")}, _w_register_kp)
_register("review_confirm", "确认一个待审核知识点", _WRITE,
          {"course_id": _COURSE, "knowledge_id": _KP,
           "evidence_ids": _p("array", description="冲突时选择信任的证据 ID"),
           "note": _p(description="审核备注", max_length=1000)}, _w_review_confirm)
_register("review_reject", "拒绝一个待审核知识点", _WRITE,
          {"course_id": _COURSE, "knowledge_id": _KP,
           "note": _p(description="审核备注", max_length=1000)}, _w_review_reject)
_register("review_keep_unverified", "保留知识点的未验证状态", _WRITE,
          {"course_id": _COURSE, "knowledge_id": _KP,
           "note": _p(description="审核备注", max_length=1000)}, _w_review_keep)
_register("review_resolve_conflict", "解决知识点冲突 (必须选择证据侧)", _WRITE,
          {"course_id": _COURSE, "knowledge_id": _KP,
           "evidence_ids": _p("array", description="信任的证据 ID (非空)"),
           "note": _p(description="审核备注", max_length=1000)}, _w_resolve_conflict)
_register("create_student", "新增学生", _WRITE,
          {"course_id": _COURSE,
           "student_id": _p(required=True, description="学生 ID", max_length=200),
           "display_name": _p(description="显示名", max_length=200)}, _w_create_student)
_register("delete_material", "删除一份材料及其级联证据/知识点", _WRITE,
          {"course_id": _COURSE,
           "material_id": _p(required=True, description="材料 ID", max_length=200)},
          _w_delete_material)
_register("create_schedule_entry", "登记一条日程 (课堂 / 自学时间块)", _WRITE,
          {"course_id": _COURSE,
           "title": _p(required=True, description="日程标题", max_length=200),
           "date": _p(required=True, description="日期 YYYY-MM-DD (必须是具体日期)", max_length=10),
           "start": _p(description="开始时间 HH:MM", max_length=5),
           "end": _p(description="结束时间 HH:MM", max_length=5),
           "kind": _p(description="class (课堂) / study (自学)，默认 study", max_length=20),
           "notes": _p(description="备注", max_length=2000)}, _w_create_schedule)
_register("update_schedule_entry", "修改一条日程 (改期 / 改标题 / 标记完成)", _WRITE,
          {"entry_id": _p(required=True, description="日程 ID (逐字取自 list_schedule)", max_length=200),
           "course_id": _p(description="改到哪门课", max_length=200),
           "title": _p(description="新标题", max_length=200),
           "date": _p(description="新日期 YYYY-MM-DD", max_length=10),
           "start": _p(description="新开始时间 HH:MM", max_length=5),
           "end": _p(description="新结束时间 HH:MM", max_length=5),
           "kind": _p(description="class / study", max_length=20),
           "status": _p(description="planned / done / cancelled", max_length=20),
           "notes": _p(description="新备注", max_length=2000)}, _w_update_schedule)
_register("delete_schedule_entry", "删除一条日程", _WRITE,
          {"entry_id": _p(required=True, description="日程 ID", max_length=200)},
          _w_delete_schedule)


_TYPES = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "array": list,
    "object": dict,
}


def validate_args(tool: Tool, args: Any) -> dict[str, Any]:
    """执行前的最后一道闸门: 形状 / 必填 / 长度 / 未知字段。"""
    if not isinstance(args, Mapping):
        raise InvalidInputError(f"args for {tool.name} must be an object")
    unknown = sorted(set(str(k) for k in args) - set(tool.params))
    if unknown:
        raise InvalidInputError(
            f"unknown parameter(s) for {tool.name}: {', '.join(unknown)}"
        )
    cleaned: dict[str, Any] = {}
    for name, spec in tool.params.items():
        if name not in args:
            if spec.get("required"):
                raise InvalidInputError(f"{tool.name}.{name} is required")
            continue
        value = args[name]
        expected = _TYPES.get(str(spec.get("type")), str)
        if expected is bool:
            ok = isinstance(value, bool)
        else:
            ok = isinstance(value, expected) and not isinstance(value, bool)
        if not ok:
            raise InvalidInputError(
                f"{tool.name}.{name} must be {spec.get('type')}"
            )
        cap = spec.get("maxLength")
        if isinstance(value, str) and cap and len(value) > int(cap):
            raise InvalidInputError(f"{tool.name}.{name} exceeds {cap} characters")
        if isinstance(value, list) and len(value) > 100:
            raise InvalidInputError(f"{tool.name}.{name} exceeds 100 items")
        if isinstance(value, (dict, list)) and len(json.dumps(value, ensure_ascii=False)) > 8000:
            raise InvalidInputError(f"{tool.name}.{name} payload is too large")
        cleaned[name] = value
    if "limit" in cleaned:
        cleaned["limit"] = max(1, min(100, int(cleaned["limit"])))
    return cleaned


def tool_catalog() -> list[dict[str, Any]]:
    """发给模型的紧凑工具清单 (只含公开形状, 不含 runner)。"""
    return [
        {
            "name": tool.name,
            "access": tool.access,
            "description": tool.description,
            "params": {
                name: {k: v for k, v in spec.items() if k != "required"}
                for name, spec in tool.params.items()
            },
            "required": [
                name for name, spec in tool.params.items() if spec.get("required")
            ],
        }
        for tool in TOOLS.values()
    ]


def run_tool(workspace: Any, name: str, args: Any) -> Any:
    tool = TOOLS.get(str(name or ""))
    if tool is None:
        raise InvalidInputError(f"unknown assistant action: {name!r}")
    return tool.runner(workspace, validate_args(tool, args))
