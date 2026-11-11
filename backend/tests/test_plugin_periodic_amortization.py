"""跨期摊销：一笔总额分 N 期。

**摊销的钱必须分毫不差。** 100 元分 3 期，用户期待的是 33.33 / 33.33 / 33.34
—— 尾差落在最后一期，而不是被四舍五入吞掉、也不是甩到中间那期。

**漏掉中间一期也不能把后面的期数带偏。** 每期金额是（总额、期数、期号）的
纯函数，不依赖「已经摊了多少」；那个月结账了没补上，它那一期的份额就原样留在
长期待摊费用上，等反结账后补记。

**同一期只能摊一次。** 手动执行、定时任务与结账补记可能同时命中同一期 ——
幂等靠台账上的唯一约束（先占台账、再建凭证），不靠调用方自觉。
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys
from datetime import date
from decimal import Decimal

import pytest

from tests.plugin_fixtures import plugin_env
from tests.plugin_helpers import real_package

# 加载插件源码时**不要写 .pyc**：插件目录要原样打进 .cwp 安装包，落一个
# __pycache__ 进去会让打包被静态扫描以 RESOURCE_TYPE 拒掉（1.5.0 打包时踩过）。
sys.dont_write_bytecode = True

REPO = pathlib.Path(__file__).resolve().parents[2]
PLUGIN_ROOT = REPO / "plugins/com.cwq.periodic"
PLUGIN_ENTRY = PLUGIN_ROOT / "backend/main.py"

if not PLUGIN_ENTRY.is_file():
    pytest.fail(
        "周期记账插件源码不在仓库里：plugins/com.cwq.periodic 受 git 追踪，"
        "缺失说明 .gitignore 或工作区出了问题 —— 硬失败，不跳过。",
        pytrace=False, allow_module_level=True)


def _plugin():
    spec = importlib.util.spec_from_file_location("cwq_periodic_plugin_amort", PLUGIN_ENTRY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


plugin = _plugin()


# ---------------------------------------------------------------------------
# 每期金额：纯函数
# ---------------------------------------------------------------------------

def test_尾差落在最后一期():
    """100 元分 3 期：前两期各 33.33，最后一期 33.34 —— 加起来正好 100。"""
    assert plugin._amort_amount(Decimal("100"), 3, 1) == Decimal("33.33")
    assert plugin._amort_amount(Decimal("100"), 3, 2) == Decimal("33.33")
    assert plugin._amort_amount(Decimal("100"), 3, 3) == Decimal("33.34")


@pytest.mark.parametrize("total,periods", [
    ("100", 3), ("1000", 7), ("3600", 12), ("0.03", 3), ("100", 6), ("1", 1),
    ("0.06", 4), ("0.13", 12), ("1.50", 100),
])
def test_每一期加起来正好等于总额(total, periods):
    """不管总额与期数怎么取，各期金额之和必须**精确**等于总额。

    四舍五入的尾差只允许出现在最后一期 —— 少一分或多一分都是账做错了。
    """
    amounts = [plugin._amort_amount(Decimal(total), periods, index)
               for index in range(1, periods + 1)]
    assert sum(amounts, Decimal("0")) == Decimal(total)
    assert min(amounts) >= Decimal("0.01")


def test_分不够时不会摊出零元():
    """0.06 元分 4 期：0.015 四舍五入成 0.02，最后一期就成了 0.00。

    宿主只拦「金额为 0 的分录」，这一期会直接报错、计划永远摊不完。
    按分平分是 0.01 / 0.01 / 0.02 / 0.02 —— 每期都摊得出钱。
    """
    amounts = [plugin._amort_amount(Decimal("0.06"), 4, index) for index in range(1, 5)]
    assert amounts == [Decimal("0.01"), Decimal("0.01"), Decimal("0.02"), Decimal("0.02")]


def test_期数很多时最后一期不会变成负数():
    """1.50 元分 100 期：进位成 0.02 后最后一期是 -0.48 元。

    宿主的闸门是「金额是不是 0」，红字不是 0 —— 负数会被**静默**写进凭证。
    """
    amounts = [plugin._amort_amount(Decimal("1.50"), 100, index) for index in range(1, 101)]
    assert min(amounts) == Decimal("0.01")
    assert sum(amounts) == Decimal("1.50")


def test_每期至少一分钱():
    """0.03 元分 3 期就是 0.01 × 3 —— 摊到 0 元的凭证没有意义。"""
    assert plugin._amort_amount(Decimal("0.03"), 3, 1) == Decimal("0.01")
    assert plugin._amort_amount(Decimal("0.03"), 3, 3) == Decimal("0.01")


def test_期数越界没有这一期():
    assert plugin._amort_amount(Decimal("100"), 3, 0) is None
    assert plugin._amort_amount(Decimal("100"), 3, 4) is None
    assert plugin._amort_amount(Decimal("100"), 0, 1) is None


def test_期数为一期时全额摊掉():
    assert plugin._amort_amount(Decimal("88.88"), 1, 1) == Decimal("88.88")


# ---------------------------------------------------------------------------
# 时间表：第 k 期摊在哪个月
# ---------------------------------------------------------------------------

def test_第一期就是起始月():
    assert plugin._amort_period_no((2026, 11), 2026, 11) == 1
    assert plugin._amort_period_no((2026, 11), 2026, 12) == 2
    assert plugin._amort_period_no((2026, 11), 2027, 1) == 3


def test_还没到起始月算第零期():
    assert plugin._amort_period_no((2026, 11), 2026, 10) == 0


def test_第几期落在哪个月跨年也对():
    assert plugin._amort_month_of((2026, 11), 1) == (2026, 11)
    assert plugin._amort_month_of((2026, 11), 3) == (2027, 1)
    assert plugin._amort_month_of((2026, 1), 12) == (2026, 12)


def test_漏掉中间一期不会把后面的期数带偏():
    """3 月那期没摊（结账了），4 月仍然是第 4 期 —— 金额不变。

    每期金额只看（总额、期数、期号），不看「已经摊了多少」。
    """
    assert plugin._amort_amount(Decimal("100"), 3, 3) == Decimal("33.34")
    # 漏掉第 3 期之后，第 4 期（若有）照样是它自己的金额。
    assert plugin._amort_amount(Decimal("100"), 4, 4) == Decimal("25.00")


# ---------------------------------------------------------------------------
# 表单校验
# ---------------------------------------------------------------------------

def _payload(**extra):
    payload = {
        "name": "软件使用费",
        "total_amount": "3600",
        "period_count": 12,
        "start_label": "2026-01",
        "day_of_month": 1,
        "debit_code": "560211",
        "credit_code": "1801",
        "summary": "",
        "remark": "",
        "attachments": 1,
        "enabled": True,
    }
    payload.update(extra)
    return payload


def test_干净的计划收敛成一条完整的记录():
    cleaned = plugin._clean_plan(_payload())
    assert cleaned["name"] == "软件使用费"
    # 金额是**字符串**：在 JSON 里过一遍也不会变成浮点。
    assert cleaned["total_amount"] == "3600.00"
    assert cleaned["period_count"] == 12
    assert cleaned["enabled"] is True


@pytest.mark.parametrize("payload", [
    {"name": ""},
    {"period_count": 0},
    {"period_count": 999},
    {"period_count": "abc"},
    {"total_amount": "0.05", "period_count": 12},
    {"start_label": ""},
    {"day_of_month": 0},
    {"day_of_month": 32},
    {"debit_code": ""},
    {"credit_code": ""},
    {"debit_code": "1801", "credit_code": "1801"},
])
def test_不完整的计划被挡下来(payload):
    with pytest.raises(Exception):
        plugin._clean_plan(_payload(**payload))


def test_停用的计划也是合法的():
    """停用是用户的正常选择 —— 不是错误，只是这一期不摊。"""
    assert plugin._clean_plan(_payload(enabled=False))["enabled"] is False


# ---------------------------------------------------------------------------
# 状态：已摊、剩余、下一期
# ---------------------------------------------------------------------------

def _plan(**extra):
    row = {"id": 1, "name": "软件使用费", "total_amount": "3600.00",
           "period_count": 12, "start_label": "2026-01", "day_of_month": 1,
           "debit_code": "560211", "credit_code": "1801", "enabled": True}
    row.update(extra)
    return row


def test_已摊金额是台账的和而不是另存的一份():
    rows = [{"period_year": 2026, "period_month": 1, "amount": "300.00"},
            {"period_year": 2026, "period_month": 2, "amount": "300.00"}]
    shown = plugin._present_amort(_plan(), rows, set())
    assert shown["amortized"] == "600.00"
    assert shown["remaining"] == "3000.00"
    assert shown["amortized_periods"] == 2


def test_下一期是还没摊的第一期():
    rows = [{"period_year": 2026, "period_month": 1, "amount": "300.00"}]
    shown = plugin._present_amort(_plan(), rows, set())
    assert shown["next"]["label"] == "2026年2月"
    assert shown["next"]["amount"] == "300.00"
    assert shown["missing_count"] == 11


def test_已摊完就没有下一期():
    rows = [{"period_year": 2026, "period_month": month, "amount": "300.00"}
            for month in range(1, 13)]
    shown = plugin._present_amort(_plan(), rows, set())
    assert shown["status"] == "已摊完"
    assert shown["next"] is None
    assert shown["remaining"] == "0.00"


def test_停用的计划状态是停用():
    shown = plugin._present_amort(_plan(enabled=False), [], set())
    assert shown["status"] == "停用"


def test_配置不全的计划不显示成已摊完():
    """起始年月读不出来时也就没有「待摊清单」—— 不能因此说成已摊完。"""
    shown = plugin._present_amort(_plan(start_label=""), [], set())
    assert shown["status"] == "配置不全"


def test_待摊清单标出结账封住的月份():
    """封住的月份写不进凭证 —— 清单上要看得出来，别让用户白点一次。"""
    shown = plugin._present_amort(_plan(), [], {(2026, 1)})
    assert shown["missing"][0]["locked"] is True
    assert shown["next"]["locked"] is True


# ---------------------------------------------------------------------------
# 缺哪几期：时间表是算出来的，不是「上次记到哪儿往后接」
# ---------------------------------------------------------------------------

class _Data:
    def __init__(self, tables=None):
        self.tables = tables or {}

    def read(self, table, book_id=None, limit=None, offset=None, where=None, order_by=None):
        rows = list(self.tables.get(table, []))
        if where:
            rows = [row for row in rows
                    if all(row.get(key) == value for key, value in where.items())]
        rows = sorted(rows, key=lambda row: row.get("id") or 0,
                      reverse=order_by == "id desc")
        start = offset or 0
        return rows[start:start + limit] if limit else rows[start:]


class _Ctx:
    def __init__(self, tables=None):
        self.data = _Data(tables)
        self.written = []

    def audit_write(self, action, **kwargs):
        self.written.append(action)


def test_缺哪几期按时间表算():
    ctx = _Ctx({plugin.AMORT_PLAN_TABLE: [_plan()]})
    missing = plugin._amort_missing(ctx, 1, date(2026, 3, 15), until=(2026, 3))
    # 起始 2026-01，到 2026-03 止，缺 3 期；一次最多补 4 期。
    assert missing == [(1, 2026, 1), (1, 2026, 2), (1, 2026, 3)]


def test_摊过的不再算缺():
    ctx = _Ctx({
        plugin.AMORT_PLAN_TABLE: [_plan()],
        plugin.AMORT_RUN_TABLE: [{"id": 1, "plan_id": 1, "period_year": 2026,
                                   "period_month": 1, "amount": "300.00"}],
    })
    missing = plugin._amort_missing(ctx, 1, date(2026, 3, 15), until=(2026, 3))
    assert missing == [(1, 2026, 2), (1, 2026, 3)]


def test_一次最多补四期():
    ctx = _Ctx({plugin.AMORT_PLAN_TABLE: [_plan()]})
    missing = plugin._amort_missing(ctx, 1, date(2026, 12, 15), until=(2026, 12))
    assert len(missing) == 4
    assert missing[0] == (1, 2026, 1)


def test_停用的计划不算缺():
    ctx = _Ctx({plugin.AMORT_PLAN_TABLE: [_plan(enabled=False)]})
    assert plugin._amort_missing(ctx, 1, date(2026, 3, 15), until=(2026, 3)) == []


def test_已结账的月份不占回补额度():
    """连着 4 个已锁月份不能把后面的月份永远挡在门外。

    先取满 4 期、再由调用方过滤已锁月份的话，第 5 期之后永远轮不到 —— 那笔
    费用一直摊不出去，页面上还看不出为什么。
    """
    ctx = _Ctx({plugin.AMORT_PLAN_TABLE: [_plan()]})
    missing = plugin._amort_missing(
        ctx, 1, date(2026, 12, 15), until=(2026, 12),
        locked={(2026, 1), (2026, 2), (2026, 3), (2026, 4)})
    assert missing == [(1, 2026, 5), (1, 2026, 6), (1, 2026, 7), (1, 2026, 8)]


# ---------------------------------------------------------------------------
# 端到端：装真插件，走 HTTP 建计划、摊销、再摊一次
# ---------------------------------------------------------------------------

def _install(client, plugin_env, auth, admin_user):
    build, restart = plugin_env
    raw, manifest = real_package(build, PLUGIN_ROOT)
    pid = manifest["id"]
    assert client.post("/api/system/plugins/install",
                       files={"file": ("periodic.cwp", raw)},
                       headers=auth).status_code == 200
    restart()
    assert client.post(f"/api/system/plugins/{pid}/users/{admin_user.id}",
                       headers=auth).status_code == 200
    return pid


def test_摊销一次只记一次再点不会多摊(plugin_env, client, auth, admin_user, book):
    """幂等的真正考验：手动执行与「已摊」判定撞在同一期上。"""
    pid = _install(client, plugin_env, auth, admin_user)

    saved = client.post(f"/api/plugins/{pid}/plans", headers=auth, json={
        "book_id": book.id, "name": "软件使用费", "total_amount": "3600",
        "period_count": 12, "start_label": "2026-01", "day_of_month": 1,
        "debit_code": "560211", "credit_code": "1801", "summary": "", "remark": "",
        "attachments": 1, "enabled": True})
    assert saved.status_code == 200, saved.text
    plan = saved.json()
    assert plan["total_amount"] == "3600.00"
    assert plan["period_count"] == 12
    assert plan["amortized"] == "0.00"

    preview = client.post(f"/api/plugins/{pid}/amort/preview", headers=auth,
                          json={"book_id": book.id, "year": 2026, "month": 1})
    assert preview.status_code == 200, preview.text
    rows = preview.json()["plans"]
    assert len(rows) == 1
    assert rows[0]["amount"] == "300.00"
    assert rows[0]["index"] == 1

    first = client.post(f"/api/plugins/{pid}/amort/run", headers=auth,
                        json={"book_id": book.id, "year": 2026, "month": 1})
    assert first.status_code == 200, first.text
    created = first.json()["created"]
    assert len(created) == 1
    assert created[0]["voucher_no"]

    # **再点一次**：这一期已经摊过，不能再摊一张。
    second = client.post(f"/api/plugins/{pid}/amort/run", headers=auth,
                         json={"book_id": book.id, "year": 2026, "month": 1})
    assert second.status_code == 200, second.text
    assert second.json()["created"] == []
    assert second.json()["skipped"], second.json()

    listed = client.get(f"/api/plugins/{pid}/plans", headers=auth,
                        params={"book_id": book.id})
    assert listed.status_code == 200, listed.text
    data = listed.json()
    assert data["plans"][0]["amortized"] == "300.00"
    assert data["plans"][0]["remaining"] == "3300.00"
    assert data["plans"][0]["amortized_periods"] == 1
    assert len(data["runs"]) == 1

    # 已经摊过，就不能再改「这笔钱怎么分」：改了，已摊的那几期就对不上总额。
    frozen = client.post(f"/api/plugins/{pid}/plans", headers=auth, json={
        "book_id": book.id, "id": plan["id"], "name": "软件使用费", "total_amount": "2400",
        "period_count": 12, "start_label": "2026-01", "day_of_month": 1,
        "debit_code": "560211", "credit_code": "1801", "summary": "", "remark": "",
        "attachments": 1, "enabled": True})
    assert frozen.status_code == 422, frozen.text
    assert "摊销总额" in frozen.text
    # 与金额无关的字段照样能改。
    renamed = client.post(f"/api/plugins/{pid}/plans", headers=auth, json={
        "book_id": book.id, "id": plan["id"], "name": "软件使用费（改）",
        "total_amount": "3600", "period_count": 12, "start_label": "2026-01",
        "day_of_month": 1, "debit_code": "560211", "credit_code": "1801",
        "summary": "", "remark": "", "attachments": 1, "enabled": True})
    assert renamed.status_code == 200, renamed.text

    # 撤销台账记录（凭证仍在，由用户自己在凭证页处理）。
    undo = client.post(f"/api/plugins/{pid}/amort/runs/{data['runs'][0]['id']}/undo",
                       headers=auth, json={"book_id": book.id})
    assert undo.status_code == 200, undo.text
    after = client.get(f"/api/plugins/{pid}/plans", headers=auth,
                       params={"book_id": book.id}).json()
    assert after["plans"][0]["amortized"] == "0.00"
    assert after["runs"] == []


def test_摊销凭证的借贷两平且落在目标月(plugin_env, client, auth, admin_user, book):
    """每期一张凭证：借方当期摊销额，贷方把待摊的资产转销掉。"""
    pid = _install(client, plugin_env, auth, admin_user)
    client.post(f"/api/plugins/{pid}/plans", headers=auth, json={
        "book_id": book.id, "name": "软件使用费", "total_amount": "100",
        "period_count": 3, "start_label": "2026-01", "day_of_month": 5,
        "debit_code": "560211", "credit_code": "1801", "summary": "", "remark": "",
        "attachments": 1, "enabled": True})
    done = client.post(f"/api/plugins/{pid}/amort/run", headers=auth,
                       json={"book_id": book.id, "year": 2026, "month": 3})
    assert done.status_code == 200, done.text
    created = done.json()["created"]
    assert len(created) == 1
    # 第三期拿尾差：33.34
    assert created[0]["amount"] == "33.34"
    assert created[0]["voucher_date"] == "2026-03-05"

    from app.models.accounting import Entry, Voucher
    from app.core.db import SessionLocal
    from sqlalchemy import select
    with SessionLocal() as db:
        voucher = db.scalars(select(Voucher).where(Voucher.book_id == book.id)).one()
        entries = db.scalars(select(Entry)
                             .where(Entry.voucher_id == voucher.id)).all()
    assert len(entries) == 2
    assert sum(entry.amount for entry in entries if entry.direction == "DEBIT") == \
        sum(entry.amount for entry in entries if entry.direction == "CREDIT")
    assert {entry.amount for entry in entries} == {Decimal("33.34")}


def test_规则记账走的是同一套幂等引擎(plugin_env, client, auth, admin_user, book):
    """摊销与周期规则共用 ``_claim_and_create`` —— 规则那条路不能因为搬家而变样。"""
    pid = _install(client, plugin_env, auth, admin_user)
    saved = client.post(f"/api/plugins/{pid}/rules", headers=auth, json={
        "book_id": book.id, "name": "办公室租金", "day_of_month": 5,
        "entries": [
            {"code": "560207", "direction": "DEBIT", "summary": "", "amount": "1000"},
            {"code": "1002", "direction": "CREDIT", "summary": "", "amount": "1000"},
        ],
        "remark": "", "attachments": 0, "enabled": True,
        "start_label": "", "end_label": "", "note": ""})
    assert saved.status_code == 200, saved.text

    first = client.post(f"/api/plugins/{pid}/run", headers=auth,
                        json={"book_id": book.id, "year": 2026, "month": 1})
    assert first.status_code == 200, first.text
    assert len(first.json()["created"]) == 1

    # 再点一次：这一期已经记过，凭证只有一张。
    second = client.post(f"/api/plugins/{pid}/run", headers=auth,
                         json={"book_id": book.id, "year": 2026, "month": 1})
    assert second.status_code == 200, second.text
    assert second.json()["created"] == []
    assert second.json()["skipped"]
