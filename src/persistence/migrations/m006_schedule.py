# -*- coding: utf-8 -*-
"""Migration 006 — schedule_entries (日程)。

一条日程是**用户计划**里的一个时间块, 不是从材料里长出来的事实, 因此它
独立成表, 不挂在 ``sessions`` 上:

- ``sessions`` 的每一行都必须能被材料 / 证据解释;
- ``schedule_entries`` 允许“还没发生”, 删除它也不影响任何证据链。

列名用 ``start_time`` / ``end_time`` 而不是 ``start`` / ``end``: ``END`` 是
SQL 的关键字 (``CASE ... END``), 不引用就能用, 但一旦哪天需要引用, 同一张表
里就会同时出现两种写法。避开它比记住它便宜。

``course_id`` 有外键: 全项目的数据都以课程为作用域, 一条指向不存在课程的
日程是坏数据 —— 让数据库拒绝它, 而不是等到界面上渲染出一个空课程名。
"""

from __future__ import annotations

from src.persistence.migrations import Migration

MIGRATION_006 = Migration(
    version=6,
    name="schedule_entries",
    statements=(
        """
        CREATE TABLE schedule_entries (
            entry_id        TEXT PRIMARY KEY,
            course_id       TEXT NOT NULL,
            date            TEXT NOT NULL,
            start_time      TEXT NOT NULL DEFAULT '',
            end_time        TEXT NOT NULL DEFAULT '',
            kind            TEXT NOT NULL DEFAULT 'study',
            status          TEXT NOT NULL DEFAULT 'planned',
            title           TEXT NOT NULL,
            payload         TEXT NOT NULL,
            payload_version INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY (course_id) REFERENCES courses(course_id) ON DELETE CASCADE
        )
        """,
        # 日程页 / 助手的默认查询: "某门课 (或全部课程) 在某段日期里有什么"。
        "CREATE INDEX idx_schedule_entries_course_date "
        "ON schedule_entries(course_id, date, start_time, entry_id)",
        "CREATE INDEX idx_schedule_entries_date "
        "ON schedule_entries(date, start_time, entry_id)",
    ),
)
