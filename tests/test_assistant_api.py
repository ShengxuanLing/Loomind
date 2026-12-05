# -*- coding: utf-8 -*-
"""助手 HTTP 端点: 状态 / 工具清单 / 对话 / 确认。

沿用 tests/test_api_server.py 的 port=0 + try/finally 夹具形状, 不引入
共享 client —— 与仓库既有 API 测试惯例一致。
"""

from __future__ import annotations

import http.client
import json

import pytest

from src.application.assistant.config import AssistantConfig
from src.application.assistant.provider import FakeChatProvider
from src.application.workspace import Workspace
from src.api.server import create_server


class Client:
    def __init__(self, url: str) -> None:
        from urllib.parse import urlparse

        parsed = urlparse(url)
        self.host = parsed.hostname or "127.0.0.1"
        self.port = int(parsed.port or 0)

    def _request(self, method: str, path: str, body=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            payload = None if body is None else json.dumps(body).encode("utf-8")
            headers = {"Content-Type": "application/json"} if payload else {}
            conn.request(method, path, body=payload, headers=headers)
            response = conn.getresponse()
            raw = response.read().decode("utf-8")
            return response.status, json.loads(raw)
        finally:
            conn.close()

    def get(self, path):
        return self._request("GET", path)

    def post(self, path, body):
        return self._request("POST", path, body)


@pytest.fixture
def running(tmp_path):
    workspace = Workspace(str(tmp_path / "data"))
    server = create_server(workspace, port=0)
    server.start()
    try:
        yield workspace, Client(server.url)
    finally:
        server.stop()
        workspace.close()


def _enable(workspace, replies=None):
    workspace.configure_assistant(
        enabled=True,
        provider=FakeChatProvider(replies or []),
        config=AssistantConfig(enabled=True),
    )


def _json(reply, actions=None):
    return json.dumps({"reply": reply, "actions": actions or []}, ensure_ascii=False)


class TestAssistantApi:
    def test_status_reports_disabled_without_error(self, running):
        _, client = running
        status, body = client.get("/api/assistant/status")
        assert status == 200
        assert body["success"] is True
        assert body["data"]["enabled"] is False

    def test_tools_endpoint_is_public(self, running):
        _, client = running
        status, body = client.get("/api/assistant/tools")
        assert status == 200
        assert any(t["access"] == "write" for t in body["data"]["tools"])

    def test_chat_requires_enable(self, running):
        _, client = running
        status, body = client.post("/api/assistant/chat", {"message": "hi"})
        assert status == 400
        assert body["error"]["code"] == "INVALID_INPUT"

    def test_chat_and_confirm_over_http(self, running):
        workspace, client = running
        course = workspace.create_course("HTTP 课程", "H", "es")
        _enable(
            workspace,
            [
                _json("查找", [{"action": "list_courses", "args": {}}]),
                _json(
                    "新增课程",
                    [
                        {
                            "action": "create_course",
                            "args": {"name": "HTTP 新课"},
                            "why": "用户要求",
                        }
                    ],
                ),
            ],
        )
        status, body = client.post(
            "/api/assistant/chat",
            {"message": "帮我加课", "course_id": course["course_id"], "history": []},
        )
        assert status == 200
        assert body["data"]["tool_results"][0]["ok"] is True
        token = body["data"]["pending"][0]["token"]
        status, body = client.post(
            "/api/assistant/confirm", {"token": token, "approve": True}
        )
        assert status == 200
        assert body["data"]["status"] == "executed"
        assert any(c["name"] == "HTTP 新课" for c in workspace.list_courses())

    def test_reject_over_http(self, running):
        workspace, client = running
        _enable(workspace, [_json("ok", [{"action": "create_course", "args": {"name": "NO"}}])])
        _, body = client.post("/api/assistant/chat", {"message": "add"})
        token = body["data"]["pending"][0]["token"]
        status, body = client.post(
            "/api/assistant/confirm", {"token": token, "approve": False}
        )
        assert status == 200
        assert body["data"]["status"] == "rejected"
        assert all(c["name"] != "NO" for c in workspace.list_courses())

    def test_confirm_requires_token(self, running):
        _, client = running
        status, body = client.post("/api/assistant/confirm", {})
        assert status == 400

    def test_bad_history_shape(self, running):
        workspace, client = running
        _enable(workspace)
        status, body = client.post(
            "/api/assistant/chat", {"message": "hi", "history": "not-a-list"}
        )
        assert status == 400
