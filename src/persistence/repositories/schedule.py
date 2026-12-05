# -*- coding: utf-8 -*-
"""ScheduleEntryRepository (m006)。

“规范列 + 权威 payload”表: 查询用的列 (课程 / 日期 / 开始时间) 写进真实列
并建索引, 而领域对象本身仍然整份存在 ``payload`` 里。两处来自同一个对象,
因此不可能不一致。

过滤为什么在领域层
--------------------------------------------------------------------

状态 / 类型 / 闭区间的过滤语义属于 ``src.schedule.filter_entries`` —— 把同一条
规则抄在仓储里两处, 迟早有一处漂移。仓储只负责按确定性顺序读写整行。
"""

from __future__ import annotations

from typing import Optional

from src.persistence.repositories.base import DocumentRepository
from src.schedule import ScheduleEntry

__all__ = ["ScheduleEntryRepository"]


class ScheduleEntryRepository(DocumentRepository):
    """日程仓储。"""

    table = "schedule_entries"

    # ------------------------------------------------------------------

    def save(self, entry: ScheduleEntry) -> None:
        if not isinstance(entry, ScheduleEntry):
            raise TypeError(
                f"expected ScheduleEntry, got {type(entry).__name__}"
            )
        self.put(
            {
                "entry_id": entry.entry_id,
                "course_id": entry.course_id,
                "date": entry.date,
                "start_time": entry.start,
                "end_time": entry.end,
                "kind": entry.kind,
                "status": entry.status,
                "title": entry.title,
            },
            entry,
        )

    # ------------------------------------------------------------------

    def load(self, entry_id: str) -> Optional[ScheduleEntry]:
        payload = self.get(entry_id)
        if payload is None:
            return None
        return ScheduleEntry.from_dict(payload)

    def load_all(self) -> list[ScheduleEntry]:
        return [ScheduleEntry.from_dict(p) for p in self.all()]

    def delete_entry(self, entry_id: str) -> bool:
        return self.delete(entry_id)

    def entry_ids(self) -> list[str]:
        return list(self.keys())
