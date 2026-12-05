# -*- coding: utf-8 -*-
"""日程 (Schedule) 领域模型。

定位
--------------------------------------------------------------------

课堂 (``ClassSession``) 是**事实**: 某天真的上了哪一节课, 由材料 / 转录
支撑; 日程 (``ScheduleEntry``) 是**计划**: 用户打算在什么时候学什么。
两者刻意分开:

- 课堂从材料里长出来, 日程从用户的意图里长出来;
- 删掉一条日程不会影响任何证据链, 而删掉课堂会级联材料;
- 日程允许 "还没发生" 的条目 —— 这正是它的用途。

模型
--------------------------------------------------------------------

一条日程 = 用户的一个时间块: ``date`` + ``start`` + ``end`` + 标题 +
类型 (``class`` 课堂 / ``study`` 自学) + 状态 (``planned`` / ``done`` /
``cancelled``)。``course_id`` 必填: 全项目的数据都以课程为作用域, 一条
"不属于任何课程"的日程既无法关联知识点, 也无法在课程页上被理解。

确定性
--------------------------------------------------------------------

``entry_id`` 是**内容寻址**的: 由 (course_id, date, start, kind, 规范化
标题) 派生。这样助手重复提交同一条日程是幂等的 —— 模型多调一次
``create_schedule_entry`` 不会在库里留下两条一模一样的记录。

注意 ``created_at`` / ``updated_at`` 是运行期元数据, **不参与** identity;
它们由调用方注入的时钟提供, 领域层自己不读墙钟。

标准库 only: 本模块不 import sqlite3、不联网、不读环境变量。
"""

from __future__ import annotations

import datetime as _dt
import hashlib
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional

__all__ = [
    "SCHEDULE_SCHEMA_VERSION",
    "SCHEDULE_KINDS",
    "SCHEDULE_STATUSES",
    "SCHEDULE_SOURCES",
    "KIND_CLASS",
    "KIND_STUDY",
    "STATUS_PLANNED",
    "STATUS_DONE",
    "STATUS_CANCELLED",
    "ScheduleValidationError",
    "ScheduleEntry",
    "normalize_kind",
    "normalize_status",
    "validate_date",
    "validate_time",
    "schedule_entry_id",
    "sort_key",
]

SCHEDULE_SCHEMA_VERSION = 1

KIND_CLASS = "class"
KIND_STUDY = "study"
SCHEDULE_KINDS: tuple[str, ...] = (KIND_CLASS, KIND_STUDY)

STATUS_PLANNED = "planned"
STATUS_DONE = "done"
STATUS_CANCELLED = "cancelled"
SCHEDULE_STATUSES: tuple[str, ...] = (
    STATUS_PLANNED,
    STATUS_DONE,
    STATUS_CANCELLED,
)

#: ``manual`` = 用户自己登记; ``assistant`` = 对话助手登记 (经用户确认)。
SCHEDULE_SOURCES: tuple[str, ...] = ("manual", "assistant")

_TITLE_LIMIT = 200
_NOTES_LIMIT = 2000
_COURSE_LIMIT = 200


class ScheduleValidationError(ValueError):
    """日程字段非法。应用层把它映射为 ``INVALID_INPUT``。"""


def _clean(value: Any, *, field_name: str, limit: int, required: bool = False) -> str:
    if value is None:
        text = ""
    else:
        text = str(value).strip()
    if required and not text:
        raise ScheduleValidationError(f"{field_name} is required")
    if len(text) > limit:
        raise ScheduleValidationError(
            f"{field_name} exceeds {limit} characters"
        )
    return text


def validate_date(value: Any) -> str:
    """``YYYY-MM-DD`` 的**真实**日历日期 (2 月 30 日会被拒)。"""
    text = _clean(value, field_name="date", limit=10, required=True)
    try:
        parsed = _dt.date.fromisoformat(text)
    except ValueError as exc:
        raise ScheduleValidationError(
            f"date must be YYYY-MM-DD, got {text!r}"
        ) from exc
    return parsed.isoformat()


def validate_time(value: Any, *, field_name: str = "time") -> str:
    """``HH:MM`` (24 小时制); 空串表示"未填", 不是错误。"""
    text = _clean(value, field_name=field_name, limit=5)
    if not text:
        return ""
    try:
        parsed = _dt.time.fromisoformat(text)
    except ValueError as exc:
        raise ScheduleValidationError(
            f"{field_name} must be HH:MM, got {text!r}"
        ) from exc
    if parsed.second or parsed.microsecond:
        raise ScheduleValidationError(f"{field_name} must be HH:MM, got {text!r}")
    return text


def normalize_kind(value: Any) -> str:
    text = _clean(value, field_name="kind", limit=20).lower() or KIND_STUDY
    if text not in SCHEDULE_KINDS:
        raise ScheduleValidationError(
            f"kind must be one of {list(SCHEDULE_KINDS)}, got {text!r}"
        )
    return text


def normalize_status(value: Any) -> str:
    text = _clean(value, field_name="status", limit=20).lower() or STATUS_PLANNED
    if text not in SCHEDULE_STATUSES:
        raise ScheduleValidationError(
            f"status must be one of {list(SCHEDULE_STATUSES)}, got {text!r}"
        )
    return text


def _normalize_source(value: Any) -> str:
    text = _clean(value, field_name="source", limit=20).lower() or "manual"
    if text not in SCHEDULE_SOURCES:
        raise ScheduleValidationError(
            f"source must be one of {list(SCHEDULE_SOURCES)}, got {text!r}"
        )
    return text


def schedule_entry_id(
    course_id: str, date: str, start: str, kind: str, title: str
) -> str:
    """内容寻址 ID: 同一条日程重复登记得到同一个 ID (幂等)。"""
    raw = "\x1f".join(
        (
            str(course_id).strip(),
            str(date).strip(),
            str(start).strip(),
            str(kind).strip().lower(),
            " ".join(str(title).strip().split()).casefold(),
        )
    )
    return "sch-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def sort_key(entry: "ScheduleEntry") -> tuple[str, str, str]:
    """确定性全序: (日期, 开始时间, ID)。

    没有开始时间的条目排在当天末尾 (``24:00``), 而不是排在 00:00 之前 ——
    "没写几点"不等于"半夜开始"。
    """
    return (entry.date, entry.start or "24:00", entry.entry_id)


@dataclass
class ScheduleEntry:
    """一条日程 (计划中的时间块)。"""

    entry_id: str = ""
    course_id: str = ""
    title: str = ""
    date: str = ""
    start: str = ""
    end: str = ""
    kind: str = KIND_STUDY
    status: str = STATUS_PLANNED
    notes: str = ""
    source: str = "manual"
    created_at: str = ""
    updated_at: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.course_id = _clean(
            self.course_id, field_name="course_id", limit=_COURSE_LIMIT, required=True
        )
        self.title = _clean(
            self.title, field_name="title", limit=_TITLE_LIMIT, required=True
        )
        self.date = validate_date(self.date)
        self.start = validate_time(self.start, field_name="start")
        self.end = validate_time(self.end, field_name="end")
        self.kind = normalize_kind(self.kind)
        self.status = normalize_status(self.status)
        self.notes = _clean(self.notes, field_name="notes", limit=_NOTES_LIMIT)
        self.source = _normalize_source(self.source)
        self.created_at = str(self.created_at or "")
        self.updated_at = str(self.updated_at or "")
        self.metadata = dict(self.metadata or {})
        if self.start and self.end and self.end <= self.start:
            raise ScheduleValidationError("end must be later than start")
        if not self.entry_id:
            self.entry_id = schedule_entry_id(
                self.course_id, self.date, self.start, self.kind, self.title
            )

    @property
    def duration_minutes(self) -> int:
        """时长 (分钟); 没有起止时间时为 0。只用于展示, 不参与 identity。"""
        if not self.start or not self.end:
            return 0
        try:
            start = _dt.time.fromisoformat(self.start)
            end = _dt.time.fromisoformat(self.end)
        except ValueError:
            return 0
        return max(0, (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute))

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "course_id": self.course_id,
            "title": self.title,
            "date": self.date,
            "start": self.start,
            "end": self.end,
            "kind": self.kind,
            "status": self.status,
            "notes": self.notes,
            "source": self.source,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "duration_minutes": self.duration_minutes,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ScheduleEntry":
        return cls(
            entry_id=str(data.get("entry_id") or ""),
            course_id=str(data.get("course_id") or ""),
            title=str(data.get("title") or ""),
            date=str(data.get("date") or ""),
            start=str(data.get("start") or ""),
            end=str(data.get("end") or ""),
            kind=str(data.get("kind") or KIND_STUDY),
            status=str(data.get("status") or STATUS_PLANNED),
            notes=str(data.get("notes") or ""),
            source=str(data.get("source") or "manual"),
            created_at=str(data.get("created_at") or ""),
            updated_at=str(data.get("updated_at") or ""),
            metadata=dict(data.get("metadata") or {}),
        )


def filter_entries(
    entries: Iterable[ScheduleEntry],
    *,
    course_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    status: Optional[str] = None,
    kind: Optional[str] = None,
) -> list[ScheduleEntry]:
    """按 (课程, 日期区间, 状态, 类型) 过滤, 并按 :func:`sort_key` 排序。

    区间是**闭区间**且按字符串比较 —— ``YYYY-MM-DD`` 的字典序就是日历序,
    不需要解析成日期。空字符串 / None 表示该维不筛。
    """
    wanted_status = normalize_status(status) if status else ""
    wanted_kind = normalize_kind(kind) if kind else ""
    lower = validate_date(date_from) if date_from else ""
    upper = validate_date(date_to) if date_to else ""
    if lower and upper and upper < lower:
        raise ScheduleValidationError("date_to must not be earlier than date_from")
    picked: list[ScheduleEntry] = []
    for entry in entries:
        if course_id and entry.course_id != course_id:
            continue
        if lower and entry.date < lower:
            continue
        if upper and entry.date > upper:
            continue
        if wanted_status and entry.status != wanted_status:
            continue
        if wanted_kind and entry.kind != wanted_kind:
            continue
        picked.append(entry)
    picked.sort(key=sort_key)
    return picked
