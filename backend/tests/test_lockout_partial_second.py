"""锁定倒计时不能在最后不足一秒时提前归零。"""
from datetime import datetime, timedelta
from types import SimpleNamespace

from app.core import lockout


def test_partial_second_left_keeps_account_locked(monkeypatch):
    now = datetime(2026, 12, 17, 12, 0, 0)
    monkeypatch.setattr(lockout, "utcnow", lambda: now)
    user = SimpleNamespace(locked_until=now + timedelta(milliseconds=500))

    assert lockout.lock_left_seconds(user) == 1
    assert lockout.is_locked(user) is True


def test_expired_partial_second_reports_zero(monkeypatch):
    now = datetime(2026, 12, 17, 12, 0, 0)
    monkeypatch.setattr(lockout, "utcnow", lambda: now)
    user = SimpleNamespace(locked_until=now - timedelta(milliseconds=500))

    assert lockout.lock_left_seconds(user) == 0
    assert lockout.is_locked(user) is False
