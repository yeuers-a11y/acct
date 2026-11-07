"""周期记账插件的三条发现：F73（科目按哪一年的表解析）、F74（钩子/定时任务
把失败吞掉）、F76（执行台账只读得到最早 500 行）。

**纯函数用例**：这里用假 ctx 跑，不需要数据库。
"""
from __future__ import annotations

import importlib.util
import pathlib

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
PLUGIN_ENTRY = REPO / "plugins" / "com.cwq.periodic" / "backend" / "main.py"


def _plugin():
    spec = importlib.util.spec_from_file_location("cwq_periodic_plugin", PLUGIN_ENTRY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


plugin = _plugin()


class _Data:
    """假的 ``ctx.data``：记下每次读参数的形状，按 where 过滤。"""

    def __init__(self, tables=None):
        self.tables = tables or {}
        self.calls = []

    def read(self, table, book_id=None, limit=None, offset=None, where=None, order_by=None):
        self.calls.append({"table": table, "limit": limit, "offset": offset,
                           "where": where, "order_by": order_by})
        rows = list(self.tables.get(table, []))
        if where:
            rows = [row for row in rows
                    if all(row.get(key) == value for key, value in where.items())]
        rows = sorted(rows, key=lambda row: row.get("id") or 0,
                      reverse=order_by == "id desc")
        start = offset or 0
        return rows[start:start + limit] if limit else rows[start:]


class _Ctx:
    def __init__(self, tables=None, subjects=None, periods=None):
        self.data = _Data(tables)
        self.subjects = subjects or {}
        self.subject_calls = []
        self.periods = periods or []
        self.written = []

    def subject_read(self, book_id, year=None):
        self.subject_calls.append((book_id, year))
        return self.subjects.get(year, [])

    def period_list(self, book_id):
        return self.periods

    def book_write(self, book_id):
        return {"id": book_id}

    def book_read(self, book_id):
        return {"id": book_id}

    def audit_write(self, action, **kwargs):
        self.written.append(action)


# --------------------------------------------------------------------------- F73 · 科目按目标年度解析


def test_科目按目标年度解析而不是当前年度():
    """科目表每个年度各有一份。补记往年、或者新年度还没有任何凭证时，
    按「当前在记的那一年」取 id 会拿到别的年度的科目，那个月永远生成不了。"""
    ctx = _Ctx(subjects={
        2026: [{"code": "1001", "id": 11, "name": "库存现金", "active": True, "is_leaf": True}],
        2027: [{"code": "1001", "id": 22, "name": "库存现金", "active": True, "is_leaf": True}],
    })
    rules = [{"id": 1, "entries": [{"code": "1001"}]}]
    resolved, problems = plugin._resolve_subjects(ctx, 7, rules, 2027)
    assert ctx.subject_calls == [(7, 2027)], ctx.subject_calls
    assert resolved == {"1001": 22}, resolved
    assert problems == [], problems


def test_科目不在目标年度_说的是目标年度():
    ctx = _Ctx(subjects={
        2026: [{"code": "1001", "id": 11, "name": "库存现金", "active": True, "is_leaf": True}],
    })
    resolved, problems = plugin._resolve_subjects(ctx, 7, [{"id": 1, "entries": [{"code": "1001"}]}], 2027)
    assert resolved == {}, resolved
    assert problems and "不存在" in problems[0], problems


# --------------------------------------------------------------------------- F76 · 台账读全


def _runs(n: int) -> list[dict]:
    return [{"id": i + 1, "rule_id": (i % 3) + 1, "period_year": 2026,
             "period_month": (i % 12) + 1, "voucher_no": "记%04d" % (i + 1)}
            for i in range(n)]


def test_台账超过500行_按页读全():
    ctx = _Ctx(tables={plugin.RUN_TABLE: _runs(1200)})
    rows = plugin._read_runs(ctx, 7)
    assert len(rows) == 1200, len(rows)
    offsets = [call["offset"] for call in ctx.data.calls]
    assert offsets == [0, 500, 1000], offsets


def test_目标月份_按年月收窄读取():
    """目标月份明确时把年月放进 where：一个月最多几十行，不必翻页。"""
    ctx = _Ctx(tables={plugin.RUN_TABLE: _runs(1200)})
    plugin._runs_of(ctx, 7, year=2026, month=3)
    first = ctx.data.calls[0]
    assert first["where"] == {"period_year": 2026, "period_month": 3}, first


def test_执行记录列表_取最近的一页():
    """页面要看到的是**最近**的记录，不是最早 500 行。"""
    ctx = _Ctx(tables={plugin.RUN_TABLE: _runs(1200)})
    registrar = _Registrar()
    plugin.register(registrar, ctx)
    data = registrar.routes[("GET", "/rules")](7)
    call = [c for c in ctx.data.calls if c["table"] == plugin.RUN_TABLE][0]
    assert call["order_by"] == "id desc", call
    assert call["limit"] == 500, call
    assert len(data["runs"]) == 500, len(data["runs"])
    assert data["runs"][0]["id"] == 1200, data["runs"][0]


# --------------------------------------------------------------------------- F74 · 失败不再被吞掉


class _Registrar:
    """按 (方法, 路径) 存路由 —— 同一个路径上 GET/POST 各有一个入口。"""

    def __init__(self):
        self.routes = {}
        self.hooks = {}
        self.tasks = {}

    def get(self, path, endpoint):
        self.routes[("GET", path)] = endpoint

    def post(self, path, endpoint):
        self.routes[("POST", path)] = endpoint

    def hook(self, name, handler):
        self.hooks[name] = handler

    def task(self, name, handler):
        self.tasks[name] = handler


def test_结账钩子失败_抛出而不是静默(monkeypatch):
    """钩子失败要靠宿主那条 HOOK_EXECUTION_FAILED 审计留痕，
    静默吞掉的话，用户以为账补齐了，其实没有。"""
    ctx = _Ctx(periods=[{"year": 2026, "month": 1, "locked": True},
                        {"year": 2026, "month": 2, "locked": False}])
    registrar = _Registrar()
    plugin.register(registrar, ctx)
    hook = registrar.hooks["on_period_close"]

    called = []

    def fake_missing(ctx_, book_id, today, until=None, max_months=4):
        return [(1, 2026, 1), (1, 2026, 2)]

    def fake_execute(ctx_, book_id, year, month, only=None, source=None):
        called.append((year, month))
        return {"created": 0, "failed": [{"id": 1, "name": "办公室租金",
                                          "reason": "凭证没有生成"}], "problems": []}

    monkeypatch.setattr(plugin, "_missing_months", fake_missing)
    monkeypatch.setattr(plugin, "_execute", fake_execute)

    with pytest.raises(RuntimeError) as exc:
        hook({"book_id": 7})
    assert called == [(2026, 2)], called          # 锁着的月份不试
    assert "办公室租金" in str(exc.value), str(exc.value)


def test_结账钩子不锁月份_没有失败就不抛(monkeypatch):
    ctx = _Ctx(periods=[{"year": 2026, "month": 1, "locked": False}])
    registrar = _Registrar()
    plugin.register(registrar, ctx)
    hook = registrar.hooks["on_period_close"]

    monkeypatch.setattr(plugin, "_missing_months",
                        lambda *a, **k: [(1, 2026, 1)])
    monkeypatch.setattr(plugin, "_execute",
                        lambda *a, **k: {"created": 1, "failed": [], "problems": []})
    assert hook({"book_id": 7}) is None
