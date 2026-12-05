# -*- coding: utf-8 -*-
"""Loomind 助手: 配置 / 协议 / 工具白名单 / 确认流程。

全部走 FakeChatProvider (零出站)。写操作必须经 ``confirm()`` 才落库这条
不变量用真实 Workspace + 临时目录验证, 不靠 mock 自我证明。
"""

from __future__ import annotations

import json

import pytest

from src.application.assistant.actions import parse_model_output
from src.application.assistant.config import (
    AssistantConfig,
    AssistantEnvNames,
    get_assistant_api_key,
    load_assistant_config,
)
from src.application.assistant.provider import (
    ChatCompletionProvider,
    FakeChatProvider,
)
from src.application.assistant.service import AssistantService
from src.application.assistant.tools import TOOLS, tool_catalog, validate_args
from src.application.errors import ConfigurationError, InvalidInputError, NotFoundError
from src.application.workspace import Workspace

SECRET = "sk-should-never-appear-in-logs"


@pytest.fixture
def ws(tmp_path):
    workspace = Workspace(str(tmp_path / "data"))
    try:
        yield workspace
    finally:
        workspace.close()


def _enable(workspace, replies=None, *, config=None):
    config = config or AssistantConfig(enabled=True)
    workspace.configure_assistant(
        enabled=True, provider=FakeChatProvider(replies), config=config
    )
    return workspace


def _json(reply, actions=None):
    return json.dumps(
        {"reply": reply, "actions": actions or []}, ensure_ascii=False
    )


# ------------------------------------------------------------------ config

class TestAssistantConfig:
    def test_defaults_are_off_and_safe(self):
        cfg = load_assistant_config({})
        assert cfg.enabled is False
        assert cfg.base_url is None
        assert cfg.api_key_present is False
        assert cfg.model is None
        assert cfg.pending_ttl_seconds >= 30

    def test_env_fallback_chain(self):
        env = {
            AssistantEnvNames.ENABLED: "true",
            AssistantEnvNames.FALLBACK_BASE_URL: "https://api.example.invalid/v1",
            AssistantEnvNames.FALLBACK_API_KEY: SECRET,
            AssistantEnvNames.FALLBACK_MODEL_3: "qwen-local",
        }
        cfg = load_assistant_config(env)
        assert cfg.enabled is True
        assert cfg.base_url == "https://api.example.invalid/v1"
        assert cfg.model == "qwen-local"
        assert cfg.api_key_present is True
        assert SECRET not in repr(cfg)
        assert SECRET not in str(cfg.describe())

    def test_loopback_http_allowed_without_key(self):
        cfg = load_assistant_config(
            {
                AssistantEnvNames.BASE_URL: "http://127.0.0.1:11434/v1",
                AssistantEnvNames.MODEL: "qwen",
            }
        )
        assert cfg.has_credentials is True
        assert cfg.base_url == "http://127.0.0.1:11434/v1"

    def test_remote_http_rejected(self):
        with pytest.raises(ConfigurationError):
            load_assistant_config(
                {AssistantEnvNames.BASE_URL: "http://api.example.invalid/v1"}
            )

    def test_secret_only_read_from_environment(self, monkeypatch):
        monkeypatch.setenv(AssistantEnvNames.API_KEY, SECRET)
        assert get_assistant_api_key() == SECRET
        assert load_assistant_config().api_key_present is True

    def test_bad_numbers_are_rejected(self):
        with pytest.raises(ConfigurationError):
            load_assistant_config({AssistantEnvNames.TIMEOUT: "abc"})
        with pytest.raises(ConfigurationError):
            load_assistant_config({AssistantEnvNames.MAX_HISTORY: "0"})


# ------------------------------------------------------------------ parser

class TestOutputParsing:
    def test_fenced_json(self):
        parsed = parse_model_output(
            '```json\n{"reply":"你好","actions":[{"action":"today","args":{}}]}\n```'
        )
        assert parsed.reply == "你好"
        assert parsed.actions[0]["action"] == "today"
        assert parsed.warnings == []

    def test_json_with_surrounding_chatter(self):
        parsed = parse_model_output(
            '好的。\n{"reply":"ok","actions":[]}\n希望有帮助。'
        )
        assert parsed.reply == "ok"

    def test_unknown_action_is_dropped_with_warning(self):
        parsed = parse_model_output(
            _json("x", [{"action": "delete_everything", "args": {}}])
        )
        assert parsed.actions == []
        assert any("delete_everything" in w for w in parsed.warnings)

    def test_unparseable_output_keeps_text_but_no_actions(self):
        parsed = parse_model_output("模型崩了，没有 JSON")
        assert parsed.reply == "模型崩了，没有 JSON"
        assert parsed.actions == []
        assert parsed.warnings

    def test_args_must_be_object(self):
        parsed = parse_model_output(
            _json("x", [{"action": "list_courses", "args": []}])
        )
        assert parsed.actions == []


# ------------------------------------------------------------------ tools

class TestToolRegistry:
    def test_catalog_exposes_read_and_write(self):
        catalog = tool_catalog()
        assert any(t["access"] == "read" for t in catalog)
        assert any(t["access"] == "write" for t in catalog)
        assert TOOLS["create_course"].access == "write"
        assert TOOLS["list_courses"].access == "read"

    def test_unknown_parameter_rejected(self):
        with pytest.raises(InvalidInputError):
            validate_args(TOOLS["create_course"], {"name": "x", "drop_all": True})

    def test_required_parameter_rejected(self):
        with pytest.raises(InvalidInputError):
            validate_args(TOOLS["create_course"], {})

    def test_wrong_type_rejected(self):
        with pytest.raises(InvalidInputError):
            validate_args(TOOLS["create_course"], {"name": 123})

    def test_length_cap(self):
        with pytest.raises(InvalidInputError):
            validate_args(TOOLS["create_course"], {"name": "x" * 500})


# ------------------------------------------------------------------ service

class TestAssistantService:
    def test_disabled_workspace_rejects_chat(self, ws):
        with pytest.raises(InvalidInputError):
            ws.assistant_chat("你好")
        assert ws.assistant_status()["enabled"] is False

    def test_empty_message_rejected(self, ws):
        _enable(ws)
        with pytest.raises(InvalidInputError):
            ws.assistant_chat("   ")

    def test_read_action_runs_and_feeds_second_call(self, ws):
        course = ws.create_course("数学", "MAT", "es")
        replies = [
            _json("先查一下", [{"action": "list_courses", "args": {}}]),
            _json("课程有：%s" % course["name"]),
        ]
        _enable(ws, replies)
        out = ws.assistant_chat("有哪些课程？")
        assert course["name"] in out["reply"]
        assert out["pending"] == []
        assert out["tool_results"] == [{"action": "list_courses", "ok": True}]

    def test_write_action_is_pending_until_confirmed(self, ws):
        replies = [
            _json(
                "我来新增课程",
                [
                    {
                        "action": "create_course",
                        "args": {"name": "新课", "code": "NEW"},
                        "why": "用户要求新增",
                    }
                ],
            )
        ]
        _enable(ws, replies)
        before = [c["name"] for c in ws.list_courses()]
        out = ws.assistant_chat("帮我新增一门课")
        assert len(out["pending"]) == 1
        assert out["pending"][0]["action"] == "create_course"
        assert [c["name"] for c in ws.list_courses()] == before

        token = out["pending"][0]["token"]
        done = ws.assistant_confirm(token, True)
        assert done["status"] == "executed"
        assert any(c["name"] == "新课" for c in ws.list_courses())

        with pytest.raises(NotFoundError):
            ws.assistant_confirm(token, True)

    def test_reject_does_not_write(self, ws):
        _enable(
            ws,
            [
                _json(
                    "ok",
                    [{"action": "create_course", "args": {"name": "不该出现"}}],
                )
            ],
        )
        out = ws.assistant_chat("加课")
        assert ws.assistant_confirm(out["pending"][0]["token"], False)["status"] == "rejected"
        assert all(c["name"] != "不该出现" for c in ws.list_courses())

    def test_readonly_mode_drops_writes(self, ws):
        _enable(
            ws,
            [
                _json(
                    "ok",
                    [{"action": "create_course", "args": {"name": "只读模式"}}],
                )
            ],
        )
        out = ws.assistant_chat("加课", mode="readonly")
        assert out["pending"] == []
        assert any("只读" in w for w in out["warnings"])

    def test_unknown_action_only_warns(self, ws):
        _enable(ws, [_json("ok", [{"action": "wipe_database", "args": {}}])])
        out = ws.assistant_chat("hi")
        assert out["pending"] == []
        assert any("wipe_database" in w for w in out["warnings"])

    def test_tool_failure_is_reported_not_raised(self, ws):
        _enable(
            ws,
            [
                _json(
                    "查一下",
                    [{"action": "get_course", "args": {"course_id": "no-such"}}],
                ),
                _json("查不到"),
            ],
        )
        out = ws.assistant_chat("有没有这门课")
        assert out["tool_results"][0]["ok"] is False

    def test_knowledge_point_write_persists_across_restart(self, tmp_path):
        path = str(tmp_path / "data")
        first = Workspace(path)
        try:
            course = first.create_course(" persists", "P", "es")
            _enable(
                first,
                [
                    _json(
                        "新增",
                        [
                            {
                                "action": "register_knowledge_point",
                                "args": {
                                    "course_id": course["course_id"],
                                    "title": "极限",
                                    "content": "极限是…",
                                },
                            }
                        ],
                    )
                ],
            )
            out = first.assistant_chat("加知识点")
            result = first.assistant_confirm(out["pending"][0]["token"], True)
            assert result["status"] == "executed"
            point = first.knowledge_point(course["course_id"], result["result"]["knowledge_id"])
            assert point["needs_verification"] is True
            assert point["validation_status"] == "unverified"
        finally:
            first.close()

        second = Workspace(path)
        try:
            titles = [p["title"] for p in second.knowledge_points(course["course_id"])]
            assert "极限" in titles
        finally:
            second.close()

    def test_invalid_mode(self, ws):
        _enable(ws)
        with pytest.raises(InvalidInputError):
            ws.assistant_chat("hi", mode="auto")

    def test_status_and_catalog_are_public(self, ws):
        _enable(ws)
        status = ws.assistant_status()
        assert status["write_policy"] == "confirm-required"
        assert status["tools"] == len(TOOLS)
        assert len(ws.assistant_tools()) == len(TOOLS)


# ------------------------------------------------------------------ provider

class TestProviderSafety:
    def test_key_never_in_repr_or_errors(self):
        provider = ChatCompletionProvider(
            base_url="https://api.example.invalid/v1",
            model="qwen",
            api_key=SECRET,
        )
        assert SECRET not in repr(provider)
        assert SECRET not in str(provider.describe())

    def test_remote_requires_key(self):
        with pytest.raises(ConfigurationError):
            ChatCompletionProvider(
                base_url="https://api.example.invalid/v1", model="qwen"
            )

    def test_fake_provider_is_deterministic(self):
        provider = FakeChatProvider([_json("one"), _json("two")])
        assert provider.chat([]) == _json("one")
        assert provider.chat([]) == _json("two")
        assert provider.chat([]).startswith("{")


def test_service_is_stateless_for_history(ws):
    """历史由前端持有; 同一 service 不应把上一条消息偷偷带进下一次请求。"""
    provider = FakeChatProvider([_json("第一"), _json("第二")])
    service = AssistantService(ws, provider=provider, config=AssistantConfig(enabled=True))
    service.chat("第一问")
    service.chat("第二问")
    second_prompt = provider.calls[1][1].content
    assert "第一问" not in second_prompt
    assert "第二问" in second_prompt
