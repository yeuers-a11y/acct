"""静态检查发现的未定义名称必须在对应分支里真正可解析。"""
from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import get_type_hints

from app.accounting import dashboard
from app.accounting import mcp_actions as svc
from app.sharedcard import service as sharedcard_service


class _BrokenSessionFactory:
    def begin(self):
        raise RuntimeError("audit db unavailable")


def test_直接执行失败审计写入异常不抛未定义名称(monkeypatch, caplog):
    failure = {
        "id": "proposal-failed-audit",
        "book_id": 1,
        "action_family": "SUBJECT",
        "actions": ["create_subject"],
        "reason": "测试失败审计",
    }
    principal = SimpleNamespace(user_id=1, username="tester")
    monkeypatch.setattr(svc, "SessionLocal", _BrokenSessionFactory())

    with caplog.at_level(logging.WARNING, logger="cwq.mcp_actions"):
        svc._audit_direct_failure(principal, failure, RuntimeError("boom"))

    assert "直接执行失败审计写入失败" in caplog.text
    assert "proposal-failed-audit" in caplog.text


def test_看板与共享卡辅助函数的类型注解可解析():
    assert get_type_hints(dashboard._leaf_subjects)
    assert get_type_hints(dashboard._split_totals)
    assert get_type_hints(sharedcard_service.cards_for_book_with_statements)
