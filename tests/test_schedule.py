# -*- coding: utf-8 -*-
"""日程 (Schedule) —— 领域 / 持久化 / HTTP / 助手。

这条功能的两半都要有测试:

- **计划可见**: 用户自己登记的课堂 / 自学时间块能落库、跨重启、按区间查;
- **助手可登记, 但必须经确认**: 模型产生的写动作只签确认令牌, 用户点确认
  才真正落库, 且落库后 ``source == "assistant"`` (界面能看出是谁放的)。

测试用真实 Workspace + 临时数据目录 + 真实 HTTP 服务器, 不 mock 存储。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from src.application.assistant.config import AssistantConfig
from src.application.assistant.provider import FakeChatProvider
from src.application.assistant.service import AssistantService
from src.application.assistant.tools import TOOLS, run_tool
from src.application.errors import InvalidInputError, NotFoundError
from src.application.runtime import fixed_clock
from src.application.workspace import Workspace
from src.api.server import create_server
from src.schedule import (
    KIND_CLASS,
    KIND_STUDY,
    STATUS_DONE,
    STATUS_PLANNED,
    ScheduleEntry,
    ScheduleValidationError,
    filter_entries,
    schedule_entry_id,
)

TODAY = "2026-10-20"
CLOCK = "2026-10-01T09:00:00+00:00"


# ---------------------------------------------------------------- fixtures


@pytest.fixture
def ws(tmp_path):
    workspace = Workspace(
        str(tmp_path / "data"), clock=fixed_clock(CLOCK), today=lambda: TODAY
    )
    try:
        yield workspace
    finally:
        workspace.close()


@pytest.fixture
def course(ws):
    return ws.create_course("Álgebra Lineal", "ALG", "es")


def _entry(course_id: str, **kw):
    base = dict(
        course_id=course_id,
        title="Repaso",
        date="2026-10-21",
        start="18:00",
        end="19:30",
        kind=KIND_STUDY,
    )
    base.update(kw)
    return base


def _body(course_id: str, **kw):
    """Workspace.create_schedule_entry 的 course_id 是位置参数, 不重复传。"""
    body = _entry(course_id, **kw)
    body.pop("course_id")
    return body


def _create(target, course_id: str, **kw):
    return target.create_schedule_entry(course_id, **_body(course_id, **kw))


# ======================================================================
# 1. 领域层
# ======================================================================


class TestDomain:
    def test_entry_id_is_content_addressed(self):
        """同一条日程重复登记得到同一个 ID (助手重放是幂等的)。"""
        first = schedule_entry_id("course-1", "2026-10-21", "18:00", "study", "Repaso")
        second = schedule_entry_id("course-1", "2026-10-21", "18:00", "study", "  repaso ")
        assert first == second
        assert first.startswith("sch-") and len(first) == 20

    def test_different_content_gets_different_ids(self):
        base = schedule_entry_id("course-1", "2026-10-21", "18:00", "study", "Repaso")
        assert base != schedule_entry_id(
            "course-1", "2026-10-21", "19:00", "study", "Repaso"
        )
        assert base != schedule_entry_id(
            "course-1", "2026-10-21", "18:00", "class", "Repaso"
        )
        assert base != schedule_entry_id(
            "course-2", "2026-10-21", "18:00", "study", "Repaso"
        )

    def test_impossible_calendar_date_is_rejected(self):
        with pytest.raises(ScheduleValidationError):
            ScheduleEntry(**_entry("course-1", date="2026-02-30"))
        with pytest.raises(ScheduleValidationError):
            ScheduleEntry(**_entry("course-1", date="2026/10/21"))

    def test_end_must_be_later_than_start(self):
        with pytest.raises(ScheduleValidationError):
            ScheduleEntry(**_entry("course-1", start="19:00", end="19:00"))
        with pytest.raises(ScheduleValidationError):
            ScheduleEntry(**_entry("course-1", start="20:00", end="19:00"))

    def test_open_ended_time_is_allowed(self):
        """时间可以留空 —— “当天，具体时间未定”是合法计划。"""
        entry = ScheduleEntry(**_entry("course-1", start="", end=""))
        assert entry.start == "" and entry.end == ""
        assert entry.duration_minutes == 0

    def test_title_is_required(self):
        with pytest.raises(ScheduleValidationError):
            ScheduleEntry(**_entry("course-1", title="   "))

    def test_kind_and_status_are_normalized(self):
        entry = ScheduleEntry(**_entry("course-1", kind="CLASS", status="DONE"))
        assert entry.kind == KIND_CLASS
        assert entry.status == STATUS_DONE
        with pytest.raises(ScheduleValidationError):
            ScheduleEntry(**_entry("course-1", kind="exam"))
        with pytest.raises(ScheduleValidationError):
            ScheduleEntry(**_entry("course-1", status="finished"))

    def test_roundtrip_and_duration(self):
        entry = ScheduleEntry(**_entry("course-1", notes="cap 3"))
        again = ScheduleEntry.from_dict(entry.to_dict())
        assert again.to_dict() == entry.to_dict()
        assert again.duration_minutes == 90

    def test_filter_is_closed_range_and_sorted(self):
        entries = [
            ScheduleEntry(**_entry("c1", date="2026-10-22", start="09:00")),
            ScheduleEntry(**_entry("c1", date="2026-10-20", start="")),
            ScheduleEntry(**_entry("c1", date="2026-10-21", start="18:00")),
            ScheduleEntry(**_entry("c2", date="2026-10-21", start="08:00")),
        ]
        picked = filter_entries(entries, course_id="c1", date_from="2026-10-20",
                                date_to="2026-10-21")
        assert [entry.date for entry in picked] == ["2026-10-20", "2026-10-21"]
        # 没有开始时间的条目排在当天末尾 (不是半夜)。
        assert picked[0].start == ""
        with pytest.raises(ScheduleValidationError):
            filter_entries(entries, date_from="2026-10-22", date_to="2026-10-21")


# ======================================================================
# 2. Workspace / 持久化
# ======================================================================


class TestWorkspace:
    def test_create_and_list(self, ws, course):
        dto = _create(ws, course["course_id"], **_body(course["course_id"]))
        assert dto["kind"] == KIND_STUDY
        assert dto["status"] == STATUS_PLANNED
        assert dto["source"] == "manual"
        assert dto["created_at"] == CLOCK
        listed = ws.list_schedule(course_id=course["course_id"])
        assert [item["entry_id"] for item in listed] == [dto["entry_id"]]

    def test_create_is_idempotent(self, ws, course):
        first = _create(ws, course["course_id"])
        second = _create(ws, course["course_id"])
        assert first["entry_id"] == second["entry_id"]
        assert len(ws.list_schedule()) == 1

    def test_unknown_course_is_not_found(self, ws):
        with pytest.raises(NotFoundError):
            _create(ws, "course-nope")

    def test_invalid_fields_map_to_invalid_input(self, ws, course):
        with pytest.raises(InvalidInputError):
            _create(ws, course["course_id"], title="", date="2026-10-21")
        with pytest.raises(InvalidInputError):
            _create(ws, 
                course["course_id"], title="x", date="2026-02-30"
            )

    def test_update_status_and_fields(self, ws, course):
        dto = _create(ws, course["course_id"], **_body(course["course_id"]))
        updated = ws.set_schedule_status(dto["entry_id"], STATUS_DONE)
        assert updated["status"] == STATUS_DONE
        assert updated["entry_id"] == dto["entry_id"]
        assert updated["updated_at"] == CLOCK

        renamed = ws.update_schedule_entry(dto["entry_id"], title="Repaso cap. 4")
        assert renamed["title"] == "Repaso cap. 4"
        assert renamed["status"] == STATUS_DONE

    def test_update_rejects_unknown_field_and_empty_patch(self, ws, course):
        dto = _create(ws, course["course_id"], **_body(course["course_id"]))
        with pytest.raises(InvalidInputError):
            ws.update_schedule_entry(dto["entry_id"], colour="red")
        with pytest.raises(InvalidInputError):
            ws.update_schedule_entry(dto["entry_id"])

    def test_update_validates_like_create(self, ws, course):
        dto = _create(ws, course["course_id"], **_body(course["course_id"]))
        with pytest.raises(InvalidInputError):
            ws.update_schedule_entry(dto["entry_id"], end="17:00")
        with pytest.raises(InvalidInputError):
            ws.update_schedule_entry(dto["entry_id"], kind="seminar")

    def test_delete(self, ws, course):
        dto = _create(ws, course["course_id"], **_body(course["course_id"]))
        assert ws.delete_schedule_entry(dto["entry_id"])["deleted"] is True
        assert ws.list_schedule() == []
        with pytest.raises(NotFoundError):
            ws.delete_schedule_entry(dto["entry_id"])
        with pytest.raises(NotFoundError):
            ws.get_schedule_entry(dto["entry_id"])

    def test_course_isolation(self, ws, course):
        other = ws.create_course("Geometría", "GEO", "es")
        _create(ws, course["course_id"], **_body(course["course_id"]))
        _create(ws, other["course_id"], **_body(other["course_id"]))
        assert len(ws.list_schedule()) == 2
        assert len(ws.list_schedule(course_id=course["course_id"])) == 1
        assert ws.list_schedule(course_id=other["course_id"])[0]["course_id"] == (
            other["course_id"]
        )

    def test_range_and_status_filters(self, ws, course):
        cid = course["course_id"]
        _create(ws, cid, **_body(cid, title="A", date="2026-10-19"))
        b = _create(ws, cid, **_body(cid, title="B", date="2026-10-21"))
        _create(ws, cid, **_body(cid, title="C", date="2026-10-25"))
        ws.set_schedule_status(b["entry_id"], STATUS_DONE)
        ranged = ws.list_schedule(
            course_id=cid, date_from="2026-10-20", date_to="2026-10-24"
        )
        assert [item["title"] for item in ranged] == ["B"]
        assert [item["title"] for item in ws.list_schedule(status="done")] == ["B"]
        assert [item["title"] for item in ws.list_schedule(kind=KIND_CLASS)] == []
        with pytest.raises(InvalidInputError):
            ws.list_schedule(date_from="2026-10-25", date_to="2026-10-20")

    def test_schedule_today_uses_the_injected_provider(self, ws):
        assert ws.schedule_today() == TODAY

    def test_restart_persists_entries(self, tmp_path):
        data_dir = str(tmp_path / "restart")
        first = Workspace(data_dir, clock=fixed_clock(CLOCK), today=lambda: TODAY)
        try:
            created = first.create_course("Álgebra Lineal", "ALG", "es")
            dto = _create(first, 
                created["course_id"], **_body(created["course_id"], notes="cap 3")
            )
            first.set_schedule_status(dto["entry_id"], STATUS_DONE)
        finally:
            first.close()

        second = Workspace(data_dir, today=lambda: TODAY)
        try:
            entries = second.list_schedule()
            assert len(entries) == 1
            entry = entries[0]
            assert entry["entry_id"] == dto["entry_id"]
            assert entry["status"] == STATUS_DONE
            assert entry["notes"] == "cap 3"
            assert second.get_schedule_entry(dto["entry_id"])["title"] == "Repaso"
        finally:
            second.close()

    def test_pure_memory_mode_works(self, tmp_path):
        """``persistence=False`` 是受支持的测试模式, 日程不能因此崩掉。"""
        workspace = Workspace(
            str(tmp_path / "memory"), persistence=False, today=lambda: TODAY
        )
        try:
            created = workspace.create_course("Álgebra", "ALG", "es")
            dto = _create(workspace, 
                created["course_id"], **_body(created["course_id"])
            )
            assert workspace.list_schedule()[0]["entry_id"] == dto["entry_id"]
            workspace.delete_schedule_entry(dto["entry_id"])
            assert workspace.list_schedule() == []
        finally:
            workspace.close()


# ======================================================================
# 3. 助手: 读立即可用, 写必须确认
# ======================================================================


def _assistant(workspace, replies):
    service = AssistantService(
        workspace,
        provider=FakeChatProvider(replies),
        config=AssistantConfig(enabled=True),
        clock=lambda: 1000.0,
    )
    return service


class TestAssistant:
    def test_read_tool_defaults_to_today(self, ws, course):
        _create(ws, 
            course["course_id"],
            **_body(course["course_id"], title="Hoy", date=TODAY),
        )
        _create(ws, 
            course["course_id"],
            **_body(course["course_id"], title="Lejos", date="2027-01-01"),
        )
        result = run_tool(ws, "list_schedule", {})
        assert result["today"] == TODAY
        assert [item["title"] for item in result["entries"]] == ["Hoy"]
        assert result["range"] == [TODAY, "2026-11-02"]

    def test_tool_catalog_exposes_the_schedule_tools(self):
        names = {
            "list_schedule",
            "create_schedule_entry",
            "update_schedule_entry",
            "delete_schedule_entry",
        }
        assert names <= set(TOOLS)

    def test_context_includes_today_and_upcoming_schedule(self, ws, course):
        from src.application.assistant.prompts import context_snapshot

        _create(ws, 
            course["course_id"],
            **_body(course["course_id"], title="Repaso", date=TODAY),
        )
        snapshot = context_snapshot(ws, course_id=course["course_id"])
        assert snapshot["today"] == TODAY
        assert [item["title"] for item in snapshot["upcoming_schedule"]] == ["Repaso"]

    def test_chat_only_offers_a_pending_card_until_confirmed(self, ws, course):
        reply = json.dumps(
            {
                "reply": "He preparado una entrada; confirma para guardarla.",
                "actions": [
                    {
                        "action": "create_schedule_entry",
                        "args": {
                            "course_id": course["course_id"],
                            "title": "Repaso integrales",
                            "notes": "Tema 2",
                            "date": "2026-10-22",
                            "start": "19:00",
                            "end": "20:30",
                            "kind": "study",
                        },
                        "why": "El usuario pidió repasar integrales mañana.",
                    }
                ],
            },
            ensure_ascii=False,
        )
        service = _assistant(ws, [reply])
        result = service.chat("Mañana repaso integrales de 19 a 20:30")
        assert ws.list_schedule() == [], "写动作在确认前不能落库"
        assert len(result["pending"]) == 1
        assert result["pending"][0]["schedule"] == json.loads(reply)["actions"][0]["args"]
        token = result["pending"][0]["token"]

        confirmed = service.confirm(token, True)
        assert confirmed["status"] == "executed"
        entries = ws.list_schedule()
        assert [entry["title"] for entry in entries] == ["Repaso integrales"]
        assert entries[0]["source"] == "assistant"
        # 令牌单次有效。
        with pytest.raises(NotFoundError):
            service.confirm(token, True)

    def test_rejecting_the_card_writes_nothing(self, ws, course):
        reply = json.dumps(
            {
                "reply": "OK",
                "actions": [
                    {
                        "action": "create_schedule_entry",
                        "args": {
                            "course_id": course["course_id"],
                            "title": "Repaso",
                            "date": "2026-10-22",
                        },
                    }
                ],
            }
        )
        service = _assistant(ws, [reply])
        token = service.chat("repaso")["pending"][0]["token"]
        assert service.confirm(token, False)["status"] == "rejected"
        assert ws.list_schedule() == []

    def test_readonly_mode_discards_schedule_writes(self, ws, course):
        reply = json.dumps(
            {
                "reply": "Solo consulta.",
                "actions": [
                    {
                        "action": "create_schedule_entry",
                        "args": {
                            "course_id": course["course_id"],
                            "title": "Repaso",
                            "date": "2026-10-22",
                        },
                    }
                ],
            }
        )
        service = _assistant(ws, [reply])
        result = service.chat("repaso", mode="readonly")
        assert result["pending"] == []
        assert any("只读" in warning for warning in result["warnings"])
        assert ws.list_schedule() == []

    def test_write_tools_validate_required_fields(self, ws):
        with pytest.raises(InvalidInputError):
            run_tool(ws, "create_schedule_entry", {"title": "x", "date": "2026-10-22"})
        with pytest.raises(InvalidInputError):
            run_tool(ws, "delete_schedule_entry", {})


# ======================================================================
# 4. HTTP API (真实服务器)
# ======================================================================


class _Client:
    def __init__(self, base: str) -> None:
        self.base = base

    def request(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(self.base + path, method=method, data=data)
        if body is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, body=None):
        return self.request("POST", path, body)

    def patch(self, path, body=None):
        return self.request("PATCH", path, body)

    def delete(self, path):
        return self.request("DELETE", path)


@pytest.fixture
def api(tmp_path):
    workspace = Workspace(
        str(tmp_path / "api"), clock=fixed_clock(CLOCK), today=lambda: TODAY
    )
    instance = create_server(workspace, port=0)
    instance.start()
    try:
        yield _Client(instance.url), workspace
    finally:
        instance.stop()
        workspace.close()


class TestApi:
    def _course(self, client):
        status, payload = client.post("/api/courses", {"name": "Álgebra", "code": "ALG"})
        assert status == 201
        return payload["data"]

    def test_create_list_and_today(self, api):
        client, _ = api
        course = self._course(client)
        status, payload = client.post(
            "/api/schedule",
            {
                "course_id": course["course_id"],
                "title": "Repaso",
                "date": TODAY,
                "start": "19:00",
                "end": "20:00",
                "kind": "study",
            },
        )
        assert status == 201, payload
        entry = payload["data"]
        assert entry["title"] == "Repaso"

        status, listed = client.get(
            "/api/schedule?from=%s&to=%s" % (TODAY, TODAY)
        )
        assert status == 200
        assert listed["data"]["today"] == TODAY
        assert listed["data"]["count"] == 1
        assert listed["data"]["entries"][0]["entry_id"] == entry["entry_id"]

        # 重复登记: 幂等 (200, 同一 ID)。
        status, again = client.post(
            "/api/schedule",
            {
                "course_id": course["course_id"],
                "title": "Repaso",
                "date": TODAY,
                "start": "19:00",
                "end": "20:00",
                "kind": "study",
            },
        )
        assert status == 200
        assert again["data"]["entry_id"] == entry["entry_id"]

    def test_create_requires_course_and_valid_date(self, api):
        client, _ = api
        status, _ = client.post("/api/schedule", {"title": "x", "date": TODAY})
        assert status == 400
        course = self._course(client)
        status, _ = client.post(
            "/api/schedule",
            {"course_id": course["course_id"], "title": "x", "date": "2026-02-30"},
        )
        assert status == 400
        status, _ = client.post(
            "/api/schedule",
            {"course_id": "course-nope", "title": "x", "date": TODAY},
        )
        assert status == 404

    def test_patch_marks_done_and_reopens(self, api):
        client, _ = api
        course = self._course(client)
        _, payload = client.post(
            "/api/schedule",
            {"course_id": course["course_id"], "title": "Repaso", "date": TODAY},
        )
        entry_id = payload["data"]["entry_id"]
        status, patched = client.patch(
            "/api/schedule/" + entry_id, {"status": "done"}
        )
        assert status == 200
        assert patched["data"]["status"] == "done"
        status, reopened = client.patch(
            "/api/schedule/" + entry_id, {"status": "planned", "title": "Repaso 2"}
        )
        assert status == 200
        assert reopened["data"]["status"] == "planned"
        assert reopened["data"]["title"] == "Repaso 2"

    def test_delete_removes_the_entry(self, api):
        client, workspace = api
        course = self._course(client)
        _, payload = client.post(
            "/api/schedule",
            {"course_id": course["course_id"], "title": "Repaso", "date": TODAY},
        )
        entry_id = payload["data"]["entry_id"]
        status, deleted = client.delete("/api/schedule/" + entry_id)
        assert status == 200
        assert deleted["data"]["deleted"] is True
        status, missing = client.get("/api/schedule/" + entry_id)
        assert status == 404
        assert missing["error"]["code"] == "NOT_FOUND"

    def test_unknown_entry_is_404(self, api):
        client, _ = api
        status, payload = client.patch("/api/schedule/sch-nope", {"status": "done"})
        assert status == 404
        assert payload["error"]["code"] == "NOT_FOUND"
