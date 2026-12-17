"""MCP 报表模板工具的**行为**测试。

这一组守三件事：

* **写路径的边界**：全局开关关着 / 令牌在轮换宽限期 / 不是账套 OWNER ⇒
  结构化拒绝，**一个字都不改**；
* **规则只有一份**：改报表走的是服务层（``app/reports/design.py``）那一份
  实现 —— 与网页端同一套校验、同一套审计快照、同一套公式引用改写；
* **写时复制与原子性**：内置原版改之前先复制一份到本账套（别的账套看到的
  还是原版）；一批动作有一条不过就**整批都不生效**。

**这些用例打的是 HTTP 层的 MCP 端点**（``tools/call``），不是直接调函数 ——
门禁、鉴权中间件、错误回执的形状都在这条路上，绕过去就测不到。
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import (AuditLog, ReportCell, ReportCol, ReportRow,
                        ReportTemplate, UserBook)

from tests.test_mcp_self_service import call_tool, grant_book, issue_self


# --------------------------------------------------------------------- 夹具


@pytest.fixture
def writes_on(monkeypatch):
    """打开报表改动的全局开关。

    **默认是关的**（发布时所有新写路径都关着），所以要用它就得显式打开。
    """
    monkeypatch.setattr(settings, "mcp_report_writes_enabled", True)


@pytest.fixture
def agent(client, auth, admin_user, writes_on) -> str:
    """一枚管理员令牌（管理员对 ``book`` 是 OWNER 角色）。"""
    from tests.test_mcp_auth import issue

    return issue(client, auth, admin_user.id, name="报表 agent")


# --------------------------------------------------------------------- 助手


def _labels(db, template_id: int) -> dict[int, str]:
    """模板每一行的项目名。"""
    db.expire_all()
    return {r.row_no: r.label for r in db.scalars(
        select(ReportRow).where(ReportRow.template_id == template_id)
        .order_by(ReportRow.row_no)).all()}


def _formulas(db, template_id: int, col_no: int) -> dict[int, str]:
    db.expire_all()
    return {c.row_no: c.formula for c in db.scalars(
        select(ReportCell).where(ReportCell.template_id == template_id,
                                 ReportCell.col_no == col_no)).all()}


def _book_copy(db, book_id: int, code: str = "BALANCE_SHEET"):
    """本账套自己那份（同 code 的副本）。"""
    db.expire_all()
    return db.scalar(select(ReportTemplate).where(
        ReportTemplate.book_id == book_id, ReportTemplate.code == code))


def _baseline(db, code: str = "BALANCE_SHEET"):
    """官方内置基线（``book_id IS NULL``，所有账套共看的那一份）。"""
    db.expire_all()
    return db.scalar(select(ReportTemplate).where(
        ReportTemplate.code == code, ReportTemplate.book_id.is_(None)))


def _error(payload: dict) -> dict:
    return payload.get("error") or {}


# --------------------------------------------------------------------- 读


def test_读结构给出行列公式与指纹(client, agent, book):
    """``get_report_design`` 给的是**结构**：行、列、公式、行上的样式。"""
    status, payload = call_tool(client, agent, "get_report_design", {
        "book_id": book.id, "template_code": "BALANCE_SHEET"})
    assert status == 200, status
    assert payload["caliber"] == "report_design", payload
    assert payload["template"]["code"] == "BALANCE_SHEET"
    assert payload["template"]["book_id"] is None, "内置基线的 book_id 应当是 null"
    assert payload["rows"], "没给出行"
    assert payload["cols"], "没给出列"
    assert payload["structure_digest"], "没给出结构指纹"
    # 列要有字母（公式里用它引用）与取数口径。
    assert payload["cols"][0]["letter"]
    assert payload["cols"][0]["kind"]
    # **行上要带 style**：内置资产负债表是双栏表，右栏的项目名、行次、
    # 缩进只存在 style 里 —— 没有它，agent 看到的就只是半张表。
    assert any(r["style"] for r in payload["rows"]), "行上没有样式（双栏表右栏）"
    # 只读工具不该声称这张表不可改 —— 管理员对账套是 OWNER。
    assert payload["writable"] is True


def test_读不到不存在的模板(client, agent, book):
    """不存在的模板 ⇒ 404（**别的账套的模板也当不存在**，不是 403）。"""
    status, payload = call_tool(client, agent, "get_report_design", {
        "book_id": book.id, "template_code": "根本没有这张表"})
    assert status == 200, status
    assert _error(payload).get("code") == "not_found", payload


@pytest.mark.parametrize(("tool", "extra"), [
    pytest.param("get_report_design", {}, id="get_report_design"),
    pytest.param("render_report", {"period": "2026-01"}, id="render_report"),
])
def test_越界模板编号返回入参错误(client, agent, book, tool, extra):
    """模板 id 超出数据库整数范围 ⇒ 结构化入参错误，不是内部错误。"""
    status, payload = call_tool(client, agent, tool, {
        "book_id": book.id, "template_id": 2147483648, **extra})
    assert status == 200, status
    assert _error(payload).get("code") == "bad_request", payload


@pytest.mark.parametrize(("tool", "extra"), [
    pytest.param("get_report_design", {}, id="get_report_design"),
    pytest.param("render_report", {"period_code": "2026-01"}, id="render_report"),
])
def test_直接调用越界模板编号也返回入参错误(
        db, admin_user, book, tool, extra):
    """绕过入参模型直接调工具 ⇒ 内部守卫仍须返回结构化入参错误。"""
    from tests.mcp_helpers import (McpToolFailure, call_tool as direct_call,
                                   make_principal)

    with pytest.raises(McpToolFailure) as exc_info:
        direct_call(tool, make_principal(user_id=admin_user.id,
                                         username=admin_user.username),
                    book_id=book.id, template_id=2147483648, **extra)
    assert exc_info.value.code == "bad_request"


def test_按模板编号读取设计与渲染(client, agent, book, db):
    """合法的模板编号路径不受范围校验影响。"""
    baseline = _baseline(db)
    status, design = call_tool(client, agent, "get_report_design", {
        "book_id": book.id, "template_id": baseline.id})
    assert status == 200, design
    assert design["template"]["code"] == "BALANCE_SHEET"

    status, report = call_tool(client, agent, "render_report", {
        "book_id": book.id, "template_id": baseline.id, "period": "2026-01"})
    assert status == 200, report
    assert report["template"]["code"] == "BALANCE_SHEET"


# --------------------------------------------------------------------- 写：门禁


def test_开关出厂就是关的():
    """**不写 .env 的部署，MCP 改不了报表。**

    这条钉的是默认值本身（不看当前环境，也不看别人有没有改过全局配置）：
    默认改成 True，新部署一上线就有了一条直接改业务数据的写路径。
    """
    from app.core.config import Settings

    assert Settings.model_fields["mcp_report_writes_enabled"].default is False


def test_全局开关关着时拒绝改报表(client, auth, admin_user, book, db,
                               monkeypatch):
    """开关关着 ⇒ 结构化拒绝，**一个字都不改**。

    开关拒绝的是**写入本身**，不是把工具藏起来。
    """
    monkeypatch.setattr(settings, "mcp_report_writes_enabled", False)
    from tests.test_mcp_auth import issue

    token = issue(client, auth, admin_user.id, name="报表 agent")
    baseline = _baseline(db)
    before = _labels(db, baseline.id)

    status, payload = call_tool(client, token, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "update_row", "template_code": "BALANCE_SHEET",
                        "row_no": 3, "label": "偷偷改的"}],
        "reason": "开关关着",
    })
    assert status == 200, status
    assert _error(payload).get("code") == "forbidden", payload
    assert _labels(db, baseline.id) == before
    assert _book_copy(db, book.id) is None, "拒绝的那次不该复制出副本"


def test_紧急总开关也管报表改动(client, agent, book, db, monkeypatch):
    """``mcp_proposals_kill_switch`` 是「停掉 MCP 全部写入」的总开关。"""
    monkeypatch.setattr(settings, "mcp_proposals_kill_switch", True)
    baseline = _baseline(db)
    before = _labels(db, baseline.id)

    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "update_row", "template_code": "BALANCE_SHEET",
                        "row_no": 3, "label": "总开关关了"}],
        "reason": "总开关",
    })
    assert status == 200, status
    assert _error(payload).get("code") == "forbidden", payload
    assert _labels(db, baseline.id) == before


def test_不是账套所有者改不动(client, plain_user, plain_auth, db, book,
                              writes_on):
    """**会计角色改不动报表模板** —— 与网页端同一套判定（账套 OWNER 或管理员）。

    报表公式是这家单位「怎么算账」的定义，网页端只让所有者改，MCP 也一样。
    """
    grant_book(db, plain_user.id, book.id, role="ACCOUNTANT")
    body = issue_self(client, plain_auth, name="会计 agent")
    baseline = _baseline(db)
    before = _labels(db, baseline.id)

    status, payload = call_tool(client, body["token"], "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "update_row", "template_code": "BALANCE_SHEET",
                        "row_no": 3, "label": "会计改的"}],
        "reason": "会计角色",
    })
    assert status == 200, status
    assert _error(payload).get("code") == "forbidden", payload
    assert "所有者" in _error(payload).get("message", ""), payload
    assert _labels(db, baseline.id) == before


def test_宽限期的旧密钥不能改报表(client, plain_user, plain_auth, auth, db,
                                 book, writes_on):
    """轮换宽限期内只剩**查询**能力 —— 改报表也不行。

    宽限期是「换密钥不中断」的语义：旧密钥还在，但它已经不是本人现在在用
    的那枚凭据了，让它继续能写，等于「换密钥」没有收回写能力。
    """
    grant_book(db, plain_user.id, book.id, role="OWNER")
    body = issue_self(client, plain_auth, name="报表 agent")
    rotated = client.post(f"/api/system/mcp-tokens/{body['id']}/rotate",
                          headers=auth)
    assert rotated.status_code == 200, rotated.text
    baseline = _baseline(db)
    before = _labels(db, baseline.id)

    status, payload = call_tool(client, body["token"], "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "update_row", "template_code": "BALANCE_SHEET",
                        "row_no": 3, "label": "旧密钥改的"}],
        "reason": "宽限期",
    })
    assert status == 200, status
    assert _error(payload).get("code") == "forbidden", payload
    assert "宽限" in _error(payload).get("message", ""), payload
    assert _labels(db, baseline.id) == before


# --------------------------------------------------------------------- 写：落库


def test_账套归档了照样能改报表(client, plain_user, plain_auth, db, book,
                                 writes_on):
    """**归档不再拦写。**

    归档只是界面上的隐藏 —— 数据侧与普通账套一模一样（领导要求）。
    不能因为「它被归档了」就拒绝一切写入：那又是一道数据边界。
    """
    grant_book(db, plain_user.id, book.id, role="OWNER")
    book.internal_group = True
    db.commit()
    body = issue_self(client, plain_auth, name="报表 agent")
    baseline = _baseline(db)
    before = _labels(db, baseline.id)

    status, payload = call_tool(client, body["token"], "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "update_row", "template_code": "BALANCE_SHEET",
                        "row_no": 3, "label": "归档账套改的"}],
        "reason": "归档账套照样改得动",
    })
    assert status == 200, status
    assert not _error(payload), payload
    # 写真的落了账：旧机制下这里是拒绝。
    # 改的是**本账套自己那份副本**（内置原版不动）。
    copy = _book_copy(db, book.id)
    assert copy is not None, "本账套没有副本"
    assert _labels(db, copy.id)[3] == "归档账套改的"
    assert _labels(db, baseline.id) == before, "内置原版不能被改动"


def test_改一行项目名直接落库并留审计(client, agent, db, book):
    """改完**直接落库**（不需要二次审批），审计里带改前改后。

    这是本仓「不需要身份验证的操作，都不需要给用户链接确认」那条口径在
    报表上的落法：报表设计在网页端也是所有者直接改，没有复核密码那一层。
    """
    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "update_row", "template_code": "BALANCE_SHEET",
                        "row_no": 3, "label": "货币资金"}],
        "reason": "按新科目表改名",
    })
    assert status == 200, status
    assert payload["caliber"] == "report_change", payload
    assert payload["error"] is None, payload
    assert payload["applied"][0]["action"] == "update_row"

    # **写时复制**：改的是本账套的副本，内置原版原封不动。
    copy = _book_copy(db, book.id)
    assert copy is not None, "内置原版应当先复制一份到本账套"
    assert _labels(db, copy.id)[3] == "货币资金"
    baseline = _baseline(db)
    assert _labels(db, baseline.id)[3] != "货币资金", "内置原版被改了"

    # 审计：改前改后都要在（否则事后无从判断是哪改坏的）。
    with SessionLocal() as s:
        row = s.scalar(select(AuditLog).where(
            AuditLog.action == "UPDATE_REPORT_TEMPLATE_STRUCTURE",
            AuditLog.entity == "report_template").order_by(AuditLog.id.desc()))
        assert row is not None, "没有留下审计"
        assert row.before["label"] != "货币资金"
        assert row.after["label"] == "货币资金"
        assert "按新科目表改名" in row.detail


def test_插行会把下面的行与引用一起挪(client, agent, db, book):
    """插一行 ⇒ 下面的行整体下移，**公式里的引用跟着改**。

    公式是按地址写的（``合计(C28:C30)``）；不跟着挪，报表会照常算出一个
    「看起来正常」的数字 —— 静默出错比报错危险得多。
    """
    baseline = _baseline(db)
    before_labels = _labels(db, baseline.id)
    before_formulas = _formulas(db, baseline.id, 3)
    at = 5

    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "add_row", "template_code": "BALANCE_SHEET",
                        "row_no": at, "label": "新项目"}],
        "reason": "加一行",
    })
    assert status == 200, status
    receipt = payload["applied"][0]
    assert receipt["row_no"] == at
    assert receipt["formulas_shifted"] > 0, "引用没有被改写"

    copy = _book_copy(db, book.id)
    labels = _labels(db, copy.id)
    formulas = _formulas(db, copy.id, 3)
    # 新行插在 at，原来 at 及以后的行整体下移一格。
    assert labels[at] == "新项目"
    assert labels[at + 1] == before_labels[at]
    # 引用改写：原来指向 at 行的公式，现在指向 at+1。
    moved = [r for r, f in before_formulas.items()
             if r >= at and f and formulas.get(r + 1) != f]
    assert moved, "下面的公式引用没有跟着挪"


def test_删行会把指向它的公式逐格列出来(client, agent, db, book):
    """删掉被公式引用的那一行 ⇒ **逐格列出来**，那一项变成 0。

    「公式里的一项变成 0」是**静默**的：报表照常渲染出一个数，看不出合计
    少了一块。回执必须说出来，agent 才能告诉用户「这几处口径变了」。
    """
    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "delete_row", "template_code": "BALANCE_SHEET",
                        "row_no": 5}],
        "reason": "删掉预付账款",
    })
    assert status == 200, status
    assert payload["error"] is None, payload

    receipt = payload["applied"][0]
    dropped = receipt["references_dropped"]
    assert dropped, "被引用的公式没有列出来"
    for item in dropped:
        assert {"row_no", "col_no", "before", "after"} <= set(item), item

    # 第 5 行被合计行的公式引用过（改前是 C2+C3+C4+C5+…）：
    # 改后**那项**变成 0（下面几项整体上移一格）。
    hit = [d for d in dropped if d["col_no"] == 3 and "+C5+" in d["before"]]
    assert hit, "第 5 行的引用没有被列出来"
    assert "+0+" in hit[0]["after"], hit[0]["after"]

    # **回执里要说出来**：这件事本身是静默的。
    assert any("按 0 计算" in n for n in payload["notes"]), payload["notes"]


def test_删列也会把被牵走的公式列出来(client, agent, db, book):
    """删一列 ⇒ **引用那一列的公式**也要逐格列出来。

    利润表每一列的公式只引用自己那一列，所以先手工写一个跨列的公式
    （把 B 列的数拿到 C 列用），删 B 列时它才会被牵走 —— 走的是列的那条
    路径，与删行不是同一处代码。
    """
    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [
            {"action": "set_cells", "template_code": "INCOME_SHEET",
             "cells": [{"row_no": 8, "col_no": 3, "formula": "B1"}]},
            {"action": "delete_col", "template_code": "INCOME_SHEET", "col_no": 2},
        ],
        "reason": "删掉本期金额列",
    })
    assert status == 200, status
    assert payload["error"] is None, payload
    dropped = payload["applied"][1]["references_dropped"]
    assert dropped, "被删列牵走的公式没有列出来"
    item = dropped[0]
    assert item["before"] == "B1", item
    assert item["after"] == "0", item


def test_改单元格公式落库(client, agent, db, book):
    """``set_cells`` 改公式，审计里带改前的公式。"""
    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "set_cells", "template_code": "BALANCE_SHEET",
                        "cells": [{"row_no": 4, "col_no": 3,
                                   "formula": "科目(\"1002\",\"期末余额\")"}]}],
        "reason": "换成银行存款",
    })
    assert status == 200, status
    assert payload["applied"][0]["updated"] == 1

    copy = _book_copy(db, book.id)
    formulas = _formulas(db, copy.id, 3)
    assert formulas[4] == "科目(\"1002\",\"期末余额\")"


def test_新建一张自己的报表(client, agent, db, book):
    """``create_template`` 出来的表**一出生就归属本账套**。"""
    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "create_template", "name": "我的成本表",
                        "remark": "按月看费用", "base_code": "INCOME_SHEET"}],
        "reason": "新表",
    })
    assert status == 200, status
    receipt = payload["applied"][0]
    code = receipt["code"]
    assert code.startswith("CUSTOM_")
    assert receipt["rows"] > 0, "应当复制了底稿的结构"

    db.expire_all()
    row = db.scalar(select(ReportTemplate).where(
        ReportTemplate.book_id == book.id, ReportTemplate.code == code))
    assert row is not None
    assert row.name == "我的成本表"


# --------------------------------------------------------------------- 写：拒绝


def test_动作里有多余字段就整批拒绝(client, agent, db, book):
    """多一个字段 ⇒ 整批拒绝，**一个字都不改**。

    MCP SDK 构造入参模型时用 ``extra="ignore"`` —— 多传的参数会被**静默
    丢掉**。放过「多出来的字段」的话，agent 写 ``row_nos``（拼错）就会变成
    「什么也没改」，而回执说「改好了」。
    """
    baseline = _baseline(db)
    before = _labels(db, baseline.id)

    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "update_row", "template_code": "BALANCE_SHEET",
                        "row_no": 3, "label": "改了", "row_nos": 5}],
        "reason": "拼错的字段",
    })
    assert status == 200, status
    assert _error(payload).get("code") == "bad_request", payload
    assert "row_nos" in _error(payload).get("message", ""), payload
    assert _labels(db, baseline.id) == before


def test_一条不过整批都不生效(client, agent, db, book):
    """一批动作在**同一个事务**里：有一条不过，前面几条也不生效。"""
    baseline = _baseline(db)
    before = _labels(db, baseline.id)

    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [
            {"action": "update_row", "template_code": "BALANCE_SHEET",
             "row_no": 3, "label": "改了"},
            {"action": "set_cells", "template_code": "BALANCE_SHEET",
             "cells": [{"row_no": 9999, "col_no": 3, "formula": "合计(B2:B3)"}]},
        ],
        "reason": "一半坏掉",
    })
    assert status == 200, status
    assert _error(payload).get("code") == "bad_request", payload
    assert _labels(db, baseline.id) == before, "前一个动作生效了（不该）"
    assert _book_copy(db, book.id) is None


def test_写不到不存在的坐标(client, agent, db, book):
    """坐标必须落在这张表真实存在的行与取值列上。

    写到一个不存在的列上，那一格渲染时根本不会出现 —— **静默无效**。
    """
    baseline = _baseline(db)
    before = _formulas(db, baseline.id, 3)

    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "set_cells", "template_code": "BALANCE_SHEET",
                        "cells": [{"row_no": 4, "col_no": 99,
                                   "formula": "科目(\"1002\",\"期末余额\")"}]}],
        "reason": "写错列号",
    })
    assert status == 200, status
    assert _error(payload).get("code") == "bad_request", payload
    assert "列" in _error(payload).get("message", ""), payload
    assert _formulas(db, baseline.id, 3) == before


def test_结构指纹对不上就整批拒绝(client, agent, db, book):
    """带了过期的指纹 ⇒ 整批拒绝，**不盖掉人家的改动**。

    指纹对不上说明「你读之后有人改过这张表」，这时候把旧结构盖回去就是把
    人家的改动抹了。
    """
    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "update_row", "template_code": "BALANCE_SHEET",
                        "row_no": 3, "label": "照着旧结构改的"}],
        "reason": "过期指纹",
        "expected_digests": {"BALANCE_SHEET": "0" * 64},
    })
    assert status == 200, status
    assert _error(payload).get("code") == "bad_request", payload
    assert "指纹" in _error(payload).get("message", ""), payload
    assert _book_copy(db, book.id) is None


def test_指纹对得上就放行(client, agent, db, book):
    """指纹是**当前**结构的那一份 ⇒ 放行。"""
    status, design = call_tool(client, agent, "get_report_design", {
        "book_id": book.id, "template_code": "BALANCE_SHEET"})
    assert status == 200, status
    digest = design["structure_digest"]

    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "update_row", "template_code": "BALANCE_SHEET",
                        "row_no": 3, "label": "按读到的结构改的"}],
        "reason": "指纹对得上",
        "expected_digests": {"BALANCE_SHEET": digest},
    })
    assert status == 200, status
    assert payload["error"] is None, payload
    copy = _book_copy(db, book.id)
    assert _labels(db, copy.id)[3] == "按读到的结构改的"


def test_不能删内置原版(client, agent, db, book):
    """内置原版是所有账套共看的那一份 —— 删不掉。

    （自动复制再删副本看起来「成功了」，原版却还在 —— 那是最坏的形态。）
    """
    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "delete_template",
                        "template_code": "BALANCE_SHEET"}],
        "reason": "删原版",
    })
    assert status == 200, status
    assert _error(payload).get("code") == "bad_request", payload
    assert _baseline(db) is not None


# --------------------------------------------------- 通道层参数包装（2026-11-19）

def test_行样式被包成item也不会写进item键(client, agent, db, book):
    """``style`` 被通道包成 ``{"item": {...}}`` 时**必须剥掉**。

    不剥就会被当成一个正常的样式对象逐键合并进库 —— 不报错，但那行的样式表
    里多出一个叫 ``item`` 的假键，真正的 ``label_right`` 等键全在它下面，
    页面上什么也看不见。比报错更糟的是回执照样说「改好了」。
    """
    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "update_row", "template_code": "BALANCE_SHEET",
                        "row_no": 3,
                        "style": {"item": {"label_right": "货币资金"}}}],
        "reason": "测试：样式被通道包装",
    })
    assert status == 200, status
    assert payload["error"] is None, payload

    copy = _book_copy(db, book.id)
    assert copy is not None
    row = db.scalar(select(ReportRow).where(ReportRow.template_id == copy.id,
                                            ReportRow.row_no == 3))
    style = (row.style if row else None) or {}
    assert style.get("label_right") == "货币资金", style
    assert "item" not in style, f"通道包装被当成样式键写进了库：{style}"


def test_单元格数组被包装也能落库(client, agent, db, book):
    """单条 ``cells`` 被压成标量、再包一层 ⇒ 照样按一条单元格落库。"""
    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "set_cells", "template_code": "BALANCE_SHEET",
                        "cells": {"item": {"row_no": 4, "col_no": 3,
                                           "formula": '科目("1002","期末余额")'}}}],
        "reason": "测试：单元格数组被通道包装",
    })
    assert status == 200, status
    assert payload["error"] is None, payload
    assert payload["applied"][0]["updated"] == 1, payload["applied"][0]


# --------------------------------------------------------------------- 写：新加的护栏


def test_空cells数组就拒绝(client, agent, db, book):
    """空的 cells 什么也不改，却会先 fork 出一份副本 —— 直接拒掉。"""
    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "set_cells", "template_code": "BALANCE_SHEET",
                        "cells": []}],
        "reason": "空数组",
    })
    assert status == 200, status
    assert _error(payload).get("code") == "bad_request", payload
    assert _book_copy(db, book.id) is None, "被拒的那次不该复制出副本"


def test_只给null不算改(client, agent, db, book):
    """显式传 null 不等于「给了要改的字段」：那样一步什么也没改却报 ok。"""
    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "update_row", "template_code": "BALANCE_SHEET",
                        "row_no": 3, "label": None, "bold": None}],
        "reason": "全 null",
    })
    assert status == 200, status
    assert _error(payload).get("code") == "bad_request", payload
    assert _book_copy(db, book.id) is None


def test_base_code拼错就拒绝(client, agent, db, book):
    """底稿编码写错不能静默建一张 0 行 0 列的空表。"""
    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "create_template", "name": "空表",
                        "base_code": "NOT_A_TEMPLATE"}],
        "reason": "拼错底稿",
    })
    assert status == 200, status
    assert _error(payload).get("code") == "bad_request", payload
    db.expire_all()
    assert db.scalar(select(ReportTemplate).where(
        ReportTemplate.book_id == book.id,
        ReportTemplate.name == "空表")) is None, "被拒的一次不该建出空表"


def test_空白表也带项目列(client, agent, db, book):
    """``base_code=null`` 的空白表必须有第 1 列「项目」。

    第 1 列是固定列，而 add_col 拒绝插入第 1 列 —— 不预置的话这张表永远
    补不出项目列，一格数都显示不出来。
    """
    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "create_template", "name": "白纸表",
                        "base_code": None}],
        "reason": "空白表",
    })
    assert status == 200, status
    assert payload["applied"][0]["cols"] == 1

    db.expire_all()
    tpl = db.scalar(select(ReportTemplate).where(
        ReportTemplate.book_id == book.id, ReportTemplate.name == "白纸表"))
    col = db.scalar(select(ReportCol).where(ReportCol.template_id == tpl.id))
    assert (col.col_no, col.kind) == (1, "STATIC")


def test_删表必须是最后一个动作(client, agent, db, book):
    """删表之后同批的动作作用在已经删掉的那张表上 —— 回执报成功、改动丢掉。"""
    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [
            {"action": "delete_template", "template_code": "BALANCE_SHEET"},
            {"action": "update_row", "template_code": "BALANCE_SHEET", "row_no": 3,
             "label": "删完再改"},
        ],
        "reason": "删表不最后",
    })
    assert status == 200, status
    assert _error(payload).get("code") == "bad_request", payload
    assert "delete_template" in _error(payload).get("message", ""), payload


def test_行号传0就报错(client, agent, db, book):
    """``row_no=0`` 是写错了，不能被当成「没给」静默追加到末尾。"""
    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "add_row", "template_code": "BALANCE_SHEET",
                        "row_no": 0, "label": "第零行"}],
        "reason": "行号 0",
    })
    assert status == 200, status
    assert _error(payload).get("code") == "bad_request", payload
    assert _book_copy(db, book.id) is None


def test_区域引用被删端点时是收缩不是0(client, agent, db, book):
    """区域命中被删的一端 ⇒ **区间收缩**，改完的公式里没有 0。

    回执那条 note 过去一律说「按 0 计算」，与区域收缩的 after 对不上 ——
    两类要能分辨，否则 agent 会照着 0 去找一格根本不存在的公式。
    """
    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "set_cells", "template_code": "BALANCE_SHEET",
                        "cells": [{"row_no": 4, "col_no": 3,
                                   "formula": "合计(C5:C7)"}]}],
        "reason": "先写一个区域公式",
    })
    assert status == 200, status
    assert payload["error"] is None, payload

    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "delete_row", "template_code": "BALANCE_SHEET",
                        "row_no": 7}],
        "reason": "删掉区域的高端点",
    })
    assert status == 200, status
    hit = [d for d in payload["applied"][0]["references_dropped"]
           if d["row_no"] == 4 and d["col_no"] == 3]
    assert hit, payload["applied"][0]["references_dropped"]
    assert hit[0]["after"] == "合计(C5:C6)", hit[0]
    assert "0" not in hit[0]["after"]
    assert any("收缩" in n for n in payload["notes"]), payload["notes"]


def test_改报表记的是mcp_write不是mcp_propose(client, agent, db, book):
    """报表改动**当场就改完了**，审计里不能记成「提议」（审计 §11.15）。"""
    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "update_row", "template_code": "BALANCE_SHEET",
                        "row_no": 3, "label": "审计动作名"}],
        "reason": "动作名",
    })
    assert status == 200, status
    assert payload["error"] is None, payload

    db.expire_all()
    actions = {a.action for a in db.scalars(
        select(AuditLog).where(AuditLog.book_id == book.id)).all()}
    assert "mcp.write" in actions, actions
    assert "mcp.propose" not in actions, actions


def test_别的账套的私有模板当不存在(client, agent, auth, db, book):
    """跨账套 = **404**，与「根本没有这张表」同一句话（不是 403）。"""
    tag = uuid.uuid4().hex[:8]
    r = client.post("/api/books", headers=auth,
                    json={"company_name": f"别家{tag}", "name": f"别家账套{tag}",
                          "start_year": 2026})
    assert r.status_code == 201, r.text
    other = r.json()["id"]

    r = client.post(f"/api/reports/templates?book_id={other}", headers=auth,
                    json={"name": "别家的表", "base_code": "INCOME_SHEET"})
    assert r.status_code == 201, r.text
    code = r.json()["code"]

    status, payload = call_tool(client, agent, "get_report_design", {
        "book_id": book.id, "template_code": code})
    assert status == 200, status
    assert _error(payload).get("code") == "not_found", payload

    before = db.scalar(select(func.count()).select_from(ReportTemplate)
                       .where(ReportTemplate.book_id == book.id))
    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "update_row", "template_code": code,
                        "row_no": 1, "label": "跨账套改"}],
        "reason": "跨账套",
    })
    assert status == 200, status
    assert _error(payload).get("code") == "not_found", payload
    db.expire_all()
    assert (db.scalar(select(func.count()).select_from(ReportTemplate)
                      .where(ReportTemplate.book_id == book.id)) == before), \
        "跨账套的写不能在本账套复制出副本"


def test_带指纹时第二次提交整批拒绝(client, agent, db, book):
    """带了 ``expected_digests`` 就**不会**真的改两次。

    这条保证现在只靠行为与工具说明：说明里写死两种情形（不带指纹改两次、
    带指纹第二次被整批拒绝），回包不再逐次复述一句「防重复已生效」——
    复述与说明原文重复，而**行为**才是要守住的东西。
    """
    status, design = call_tool(client, agent, "get_report_design", {
        "book_id": book.id, "template_code": "BALANCE_SHEET"})
    assert status == 200, status
    digest = design["structure_digest"]

    status, payload = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "update_row", "template_code": "BALANCE_SHEET",
                        "row_no": 3, "label": "带指纹改的"}],
        "reason": "带指纹",
        "expected_digests": {"BALANCE_SHEET": digest},
    })
    assert status == 200, status
    assert payload["error"] is None, payload

    # 同一批再提交一次：指纹已经变了 ⇒ 整批拒绝，一个字都不改。
    status, again = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "update_row", "template_code": "BALANCE_SHEET",
                        "row_no": 3, "label": "带指纹改的"}],
        "reason": "带指纹",
        "expected_digests": {"BALANCE_SHEET": digest},
    })
    assert status == 200, status
    assert _error(again).get("code") == "bad_request", again
    db.expire_all()
    copy = _book_copy(db, book.id)
    assert _labels(db, copy.id)[3] == "带指纹改的", "第二次提交不该生效"


def test_不带指纹时同一批提交两次会改两次(client, agent, db, book):
    """没带 ``expected_digests`` 就是不幂等 —— 用**状态**证明，不靠回包自述。

    同样一条 ``add_row`` 提交两次，报表里就该多出两行。回包说「没有防重复」
    是一种自述；这里要的是它能自述的那件事真的发生了。
    """
    body = {
        "book_id": book.id,
        "operations": [{"action": "add_row", "template_code": "BALANCE_SHEET",
                        "label": "去重测试行"}],
        "reason": "不带指纹",
    }
    for _ in range(2):
        status, payload = call_tool(client, agent, "modify_report", body)
        assert status == 200, status
        assert payload["error"] is None, payload

    copy = _book_copy(db, book.id)
    labels = _labels(db, copy.id)
    assert list(labels.values()).count("去重测试行") == 2, labels


def test_出参省掉恒为默认值的样式键(client, agent, db, book):
    """行上恒为默认值的键不印出来 —— 但**语义一个字节都不能变**。

    实测内置资产负债表 33 行里 ``bold`` 与 ``style.bold_right`` 全部是
    ``false``、``hidden`` 32/33 是 ``false``、``style.line_left`` /
    ``style.line_right`` 有 10 行是 ``null``。这些键逐行重复 33 遍，是这张
    返回体里最大的噪音。

    **省掉是安全的**：写路径逐键合并（``style_merge=True``），回传时没给的键
    保持原值，只有显式给 ``null`` 才是删键。
    """
    status, payload = call_tool(client, agent, "get_report_design", {
        "book_id": book.id, "template_code": "BALANCE_SHEET"})
    assert status == 200, status
    rows = payload["rows"]
    assert rows, "没给出行"

    # 值为 false（默认）的键不该印出来；真为 true 的必须留着。
    assert all(r.get("bold") is not False for r in rows), \
        "bold 为 false 的行不该印出这个键（默认就是不加粗）"
    assert all(r.get("hidden") is not False for r in rows), \
        "hidden 为 false 的行不该印出这个键（默认就是不隐藏）"
    assert all(r.get("style", {}).get("bold_right") is not False for r in rows), \
        "style.bold_right 为 false 的行不该印出这个键"
    # 真有意义的键必须留着（这一行是真的不打印）。
    assert any(r.get("hidden") is True for r in rows), \
        "真的隐藏的行必须留着 hidden=true"
    # 双栏表的右栏项目名不能丢 —— 丢了 agent 看到的就只是半张表。
    assert any(r.get("style", {}).get("label_right") for r in rows), \
        "右栏项目名必须留着"
    # 行号、标签、缩进一个都不能少 —— 公式里引用的就是它们。
    for row in rows:
        assert "row_no" in row and "label" in row and "indent" in row, row


def test_出参压缩不改变结构指纹(client, agent, db, book):
    """指纹必须按**完整**结构算 —— 它是 ``expected_digests`` 的乐观并发判据。

    出参省略默认键只是省字符，不能让指纹跟着变；变了的话 agent 读到的指纹
    与服务端算的对不上，``modify_report`` 会整批拒绝。
    """
    from app.reports import design as design_service
    from app.models import ReportTemplate

    status, payload = call_tool(client, agent, "get_report_design", {
        "book_id": book.id, "template_code": "BALANCE_SHEET"})
    assert status == 200, status

    tpl = db.scalar(select(ReportTemplate).where(
        ReportTemplate.code == "BALANCE_SHEET", ReportTemplate.book_id.is_(None)))
    assert tpl is not None
    full = design_service.design_of(db, tpl)
    assert design_service.structure_digest(full) == payload["structure_digest"], \
        "出参里的指纹必须等于按完整结构算出来的指纹"


def test_照着压缩后的结构回传不改变库(client, agent, db, book):
    """agent 读到省掉默认键的结构、原样回传 style —— 库里一个字节都不变。

    这是「省略默认键」这件事的**安全前提**：写路径逐键合并，没给的键保持
    原值。若哪天改成整体替换，这条测试会立刻红。
    """
    status, payload = call_tool(client, agent, "get_report_design", {
        "book_id": book.id, "template_code": "BALANCE_SHEET"})
    assert status == 200, status
    row = next(r for r in payload["rows"] if r.get("style"))
    before = db.scalar(select(ReportRow).where(
        ReportRow.template_id == _baseline(db).id,
        ReportRow.row_no == row["row_no"]))
    before_style = dict(before.style or {})

    status, out = call_tool(client, agent, "modify_report", {
        "book_id": book.id,
        "operations": [{"action": "update_row",
                        "template_code": "BALANCE_SHEET",
                        "row_no": row["row_no"],
                        "style": row["style"]}],
        "reason": "照着读到的 style 原样回传",
    })
    assert status == 200, status
    assert out["error"] is None, out
    db.expire_all()
    copy = _book_copy(db, book.id)
    after = db.scalar(select(ReportRow).where(
        ReportRow.template_id == copy.id, ReportRow.row_no == row["row_no"]))
    assert dict(after.style or {}) == before_style, (
        "原样回传省掉默认键的 style，库里的 style 应当一个字节都没变")
