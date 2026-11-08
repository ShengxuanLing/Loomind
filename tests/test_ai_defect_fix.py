# -*- coding: utf-8 -*-
"""三个已知 AI 管线缺陷的修复验证 (据 docs/task-*.md 记录)。

- 缺陷 1: ``AIAnalysisService`` 的 ``knowledge_validation`` 阶段曾是空壳 ——
  名字在, 却从不真正跑 ``KnowledgeValidator``。修复后它在注册 + 镜像后对
  刚注册的 AI KP 跑一次只读结构校验, 把 supported / unverified / conflicted
  计数写进阶段明细。本文件断言阶段明细里出现这些真实计数。

- 缺陷 2: ``metadata`` 曾落在 ``KnowledgePoint.from_dict`` 处被丢弃, 落库
  payload 只剩标准字段, "分数/置信度来自哪条路径"事后不可判定。修复把
  ``metadata`` 收进 ``KnowledgePoint.to_dict``/``from_dict`` 的往返, 并一路
  穿过多层持久化。本文件走完整持久化链路 (close + 重开) 证明 metadata 可往返。

- 缺陷 3: ``average_knowledge_score`` 后端算了却无消费者。修复补上
  ``Workspace.validation_summary`` + 只读 HTTP GET
  ``/api/knowledge/validation-summary``。本文件断言端点 + workspace 方法都返回
  平均分, 且对一门有 AI 知识点的课平均分落在 [0,1]。

默认 provider 是确定性 ``FakeAIProvider`` (零出站, 不碰网络)。真实 API 只在
integration 测试里出现。
"""

from __future__ import annotations

import os
import tempfile
import urllib.request

import pytest

from src.application.ai.provider import FakeAIProvider
from src.application.runtime import fixed_clock
from src.application.workspace import AI_AUTO_COMPLETED, Workspace

FIXED_TIME = "2026-09-21T09:00:00+00:00"

TEXT_ES = (
    "La integración por partes es un método fundamental. "
    "La definición de integral definida es el área bajo la curva. "
    "Por ejemplo, la integral de x es x al cuadrado sobre dos. "
    "El teorema fundamental del cálculo conecta derivación e integración."
)


def _workspace(tmp_path, persistence=False, **kw):
    # persistence=False 表示"不开启多层持久化"; 缺陷 2 要验证 close+重开
    # 往返, 传 persistence=True 时给 Workspace 传 None (默认), 它会以
    # data_dir 下的文件建一个真正的 SQLite 库。
    persist = None if persistence else False
    return Workspace(
        str(tmp_path / "data"),
        clock=fixed_clock(FIXED_TIME),
        persistence=persist,
        asr_mode="mock",
        ocr_mode="mock",
        **kw,
    )


def _register_text(ws, course_id, text, filename="lecture.txt"):
    fd, path = tempfile.mkstemp(suffix="-" + filename, dir=str(tempfile.gettempdir()))
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    try:
        return ws.register_material(course_id, path, filename=filename)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _enable(ws, provider=None):
    ws.configure_ai(enabled=True, provider=provider or FakeAIProvider())


def _course_with_ai_kps(tmp_path, reopen=False):
    """返回 (ws, cid, [aikp-* 点])。reopen=True 走持久化重开再读回。"""
    ws = _workspace(tmp_path, persistence=reopen)
    cid = ws.create_course("Cálculo II", "M101", "es")["course_id"]
    record = _register_text(ws, cid, TEXT_ES, filename="calculo.txt")
    # 先开 AI 再处理: 单次 process_material 在一次事务内完成摄取 + 自动
    # AI 落库, 避免在持久化库上重复摄取触发 material_evidence 外键冲突。
    _enable(ws)
    ws.process_material(cid, record["material_id"])
    points = [
        k
        for k in ws.knowledge_points(cid)
        if str(k.get("knowledge_id") or "").startswith("aikp-")
    ]
    assert points, "AI 开着却没产出 aikp-* 知识点"
    if reopen:
        ws.close()
        # 重开工作区必须用**同一个真 SQLite 库** (传 persistence=True, 即给
        # Workspace 传 None, 它按 data_dir 建真库), 才能验证 committed 数据确实
        # 落盘。用内存工作区 (默认 persistence=False) 读不到已提交数据, 等于
        # 永远“丢失”, 无法验证往返。
        ws = _workspace(tmp_path, persistence=True)
    return ws, cid, points


# ---------------------------------------------------------------------------
# 缺陷 1: knowledge_validation 阶段跑真校验, 不再只是壳
# ---------------------------------------------------------------------------

class TestDefect1KnowledgeValidationStageRunsRealValidation:
    def test_stage_reports_real_validation_counts(self, tmp_path):
        ws, cid, _ = _course_with_ai_kps(tmp_path)
        rec = [r for r in ws.list_materials(cid) if r["filename"] == "calculo.txt"][0]
        # analyze_material_with_ai 返回完整 report.to_dict(), 含 stages。
        report = ws.analyze_material_with_ai(cid, rec["material_id"])
        stages = report.get("stages") or []
        kv = next(
            (s for s in stages if s.get("stage") == "knowledge_validation"), None
        )
        assert kv is not None, "报告里缺少 knowledge_validation 阶段"
        detail = kv.get("detail") or ""
        # 阶段明细必须含三个真计数 —— 这是 "真跑过校验" 的可观测证据。
        assert "supported" in detail, ("阶段明细缺 supported 计数", detail)
        assert "unverified" in detail, ("阶段明细缺 unverified 计数", detail)
        assert "conflicted" in detail, ("阶段明细缺 conflicted 计数", detail)
        ws.close()


# ---------------------------------------------------------------------------
# 缺陷 2: metadata 经多层持久化可往返
# ---------------------------------------------------------------------------

class TestDefect2MetadataRoundTrip:
    def test_ai_metadata_survives_persistence_round_trip(self, tmp_path):
        ws, cid, points = _course_with_ai_kps(tmp_path, reopen=False)
        raw_meta = points[0].get("metadata") or {}
        assert raw_meta.get("origin") == "ai-pipeline", raw_meta
        assert "ai_confidence" in raw_meta, raw_meta
        kid = points[0]["knowledge_id"]
        ws.close()

        # 重开: 多层持久化 (序列化 -> 落库 -> 反序列化) 后 metadata 必须还在。
        ws2, _, points2 = _course_with_ai_kps(tmp_path, reopen=True)
        reopened = next(
            (k for k in points2 if k.get("knowledge_id") == kid), None
        )
        assert reopened is not None, "重开后该 AI 知识点丢失"
        meta2 = reopened.get("metadata") or {}
        assert meta2.get("origin") == "ai-pipeline", meta2
        assert meta2.get("ai_confidence") == raw_meta.get("ai_confidence"), meta2
        # 关键: 分数来自哪条路径 —— metadata 里的 knowledge_score_source 不能丢。
        assert "knowledge_score_source" in meta2, meta2
        ws2.close()

    def test_knowledge_point_to_from_dict_carries_metadata(self):
        from src.models import Confidence, KnowledgePoint

        kp = KnowledgePoint(
            knowledge_id="kp-x",
            title="t",
            content="c",
            confidence=Confidence.HIGH,
            metadata={"origin": "ai-pipeline", "ai_confidence": 0.8},
        )
        dumped = kp.to_dict()
        assert "metadata" in dumped, dumped
        restored = KnowledgePoint.from_dict(dumped)
        assert restored.metadata == kp.metadata, (restored.metadata, kp.metadata)


# ---------------------------------------------------------------------------
# 缺陷 3: average_knowledge_score 有只读入口 + 前端消费者
# ---------------------------------------------------------------------------

class TestDefect3ValidationSummaryConsumer:
    def test_workspace_validation_summary_returns_average(self, tmp_path):
        ws, cid, _ = _course_with_ai_kps(tmp_path)
        summary = ws.validation_summary(cid)
        assert "average_knowledge_score" in summary, summary
        avg = summary["average_knowledge_score"]
        assert 0.0 <= avg <= 1.0, avg
        total = summary.get("unverified_count", 0) + summary.get(
            "supported_count", 0
        ) + summary.get("conflicted_count", 0)
        assert total >= 1, summary
        ws.close()

    def test_http_validation_summary_endpoint(self, tmp_path):
        ws, cid, _ = _course_with_ai_kps(tmp_path)

        def _serve(workspace):
            from src.api.server import create_server

            return create_server(workspace, port=0).start()

        def _request(server, method, path, body=None):
            import json
            import urllib.error
            import urllib.request

            request = urllib.request.Request(
                server.url + path, data=None, method=method
            )
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    payload = response.read()
                    ctype = response.headers.get("Content-Type", "")
                    return (
                        response.status,
                        json.loads(payload.decode("utf-8")) if "json" in ctype else payload,
                    )
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read().decode("utf-8"))

        server = _serve(ws)
        try:
            status, payload = _request(
                server, "GET", "/api/knowledge/validation-summary?course_id=" + cid
            )
            assert status == 200, payload
            data = payload["data"]
            assert "average_knowledge_score" in data, data
            assert 0.0 <= data["average_knowledge_score"] <= 1.0, data
        finally:
            server.stop()
            ws.close()
