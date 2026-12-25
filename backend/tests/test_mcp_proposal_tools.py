"""MCP 提案工具的**行为**测试。

**这一组守的是「提案不是凭证」。**

提案工具是 MCP 里唯一会写库的两个工具，而它们写的必须是**提案元数据**：
提交提案前后，凭证、分录、凭证号、占用与科目余额**一个数都不许变**。
业务数据只有本人网页确认后才变 —— 那条路在 Web API 那一侧，不在这里。

**因此这里有一条最关键的断言**：``propose_voucher_changes`` 成功返回之后，
业务表（voucher / entry）的行数与内容仍然是原样。它不是靠「工具名里没有
写动词」证明的，是**数出来的**。

其余几条钉的是方案 §5.1/§7.3 的硬要求：

* 令牌没有提案能力 / 全局开关关着 ⇒ **结构化拒绝**，不落提案；
* 同一幂等键重试 ⇒ **同一张**提案（不是第二张）；同键不同载荷 ⇒ 自动换键新建提案；
* 操作里出现多余字段 ⇒ 拒绝（严格模型）；
* 别人的提案查不到（``not_found``）；
* 凭证日期跨出声明期间 ⇒ 拒绝。
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import Entry, McpProposal, McpToken, Voucher

from tests.test_mcp_auth import issue
from tests.test_mcp_self_service import call_tool


# --------------------------------------------------------------------- 夹具

@pytest.fixture
def proposals_on(monkeypatch):
    """打开全局提案开关，并给一个可信的审核站点地址。

    全局开关**默认是关的**（发布时所有能力都关着），所以要用它就得显式打开。
    ``review_url`` 由配置拼出来 —— 不接受请求 Host，也不接受模型给的 URL。
    """
    monkeypatch.setattr(settings, "mcp_write_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://books.example.com")


@pytest.fixture
def proposal_token(client, auth, admin_user, proposals_on) -> str:
    """一枚管理员令牌（管理员对 ``book`` 有 OWNER 角色）。

    提案能力**默认就开着**，签发后不必再改库（用户 2026-11-14 定的）。
    """
    token = issue(client, auth, admin_user.id, name="提案 agent")
    with SessionLocal() as s:
        row = s.scalar(select(McpToken).where(
            McpToken.user_id == admin_user.id, McpToken.name == "提案 agent"))
        assert row is not None, "刚签发的令牌查不到"
        assert row.can_propose_changes, "新签发的令牌应当默认能提提案"
    return token


def _payload(book, subjects, **over) -> dict:
    """一份最小的「新增一张未记账凭证」提案载荷。"""
    body = {
        "book_id": book.id,
        "period_code": "2026-03",
        "idempotency_key": f"case-{uuid.uuid4().hex[:10]}",
        "reason": "测试：3 月的房租记成 1200（由测试用例提交）",
        "operations": [{
            "action": "create_voucher",
            "voucher_date": "2026-03-08",
            "remark": "提案测试",
            "entries": [
                {"subject_id": subjects["560207"].id, "direction": "DEBIT",
                 "amount": "1200.00", "summary": "3月房租"},
                {"subject_id": subjects["1002"].id, "direction": "CREDIT",
                 "amount": "1200.00", "summary": "付3月房租"},
            ],
        }],
    }
    body.update(over)
    return body


def _business_counts(book_id: int) -> tuple[int, int, str]:
    """业务表的**行数与内容摘要**（凭证数、分录数、凭证号+金额串）。"""
    with SessionLocal() as s:
        vouchers = s.scalar(
            select(func.count()).select_from(Voucher)
            .where(Voucher.book_id == book_id)) or 0
        entries = s.scalar(
            select(func.count()).select_from(Entry)
            .where(Entry.book_id == book_id)) or 0
        digest = "|".join(
            f"{no}:{amount}"
            for no, amount in s.execute(
                select(Voucher.voucher_no, Entry.amount)
                .join(Entry, Entry.voucher_id == Voucher.id)
                .where(Voucher.book_id == book_id)
                .order_by(Voucher.id, Entry.line_no)
            ).all())
    return vouchers, entries, digest


def _error(payload) -> dict:
    error = (payload or {}).get("error")
    assert error, f"回执里没有 error 段：{payload}"
    return error


# --------------------------------------------------------------------- 权限

@pytest.mark.parametrize("period", ["0000-01", "1899-12", "2026-13"])
def test_提案期间守卫拒绝非法年月(
        client, book, subjects, proposal_token, period):
    body = _payload(book, subjects)
    body.pop("period_code")
    body["period"] = period

    status, payload = call_tool(
        client, proposal_token, "propose_voucher_changes", body)

    assert status == 200, status
    assert _error(payload)["code"] == "bad_request", payload


def test_能力位被置回关闭时拒绝且不落提案(client, auth, admin_user, book,
                                      subjects, proposals_on):
    """能力位仍是服务端的一道闸：被置回 ``FALSE`` 的令牌 ⇒ ``forbidden``，
    业务表不变。

    新签发的令牌**默认就开着**（用户 2026-11-14 定的，页面也不再有关闭开关），
    所以这条只覆盖「运维手工置回 / 宽限期旧密钥」这类兜底路径。
    """
    token = issue(client, auth, admin_user.id, name="只读 agent")
    with SessionLocal() as s:
        row = s.scalar(select(McpToken).where(
            McpToken.user_id == admin_user.id, McpToken.name == "只读 agent"))
        assert row is not None, "刚签发的令牌查不到"
        row.can_propose_changes = False
        s.commit()
    before = _business_counts(book.id)

    status, payload = call_tool(client, token, "propose_voucher_changes",
                                _payload(book, subjects))
    assert status == 200, status
    error = _error(payload)
    assert error["code"] == "forbidden", error
    assert "提案" in error["message"]
    assert _business_counts(book.id) == before, "被拒绝的提案改动了业务数据"


def test_全局开关关着时拒绝(client, auth, admin_user, book, subjects, monkeypatch):
    """全局紧急开关关着 ⇒ 即使令牌能力开着也提不了提案。

    **开关拒绝的是提案本身，不只是把工具藏起来**（方案 §10 阶段 C）。
    """
    monkeypatch.setattr(settings, "mcp_write_proposals_enabled", False)
    token = issue(client, auth, admin_user.id, name="提案 agent")
    with SessionLocal() as s:
        row = s.scalar(select(McpToken).where(
            McpToken.user_id == admin_user.id, McpToken.name == "提案 agent"))
        row.can_propose_changes = True
        s.commit()

    before = _business_counts(book.id)
    status, payload = call_tool(client, token, "propose_voucher_changes",
                                _payload(book, subjects))
    assert status == 200, status
    assert _error(payload)["code"] in ("not_supported", "forbidden", "bad_request")
    assert _business_counts(book.id) == before


# --------------------------------------------------------------------- 提案

def test_提交提案不改动任何业务数据(client, book, subjects, proposal_token):
    """**最关键的一条**：提案成功返回时，业务表一个数都没变。

    返回里要能看见：提案号、审核链接、预览摘要、状态、能不能确认，
    以及原值/拟保存值的对照（``operations[].before/after``）。
    """
    before = _business_counts(book.id)
    body = _payload(book, subjects)

    status, payload = call_tool(client, proposal_token,
                                "propose_voucher_changes", body)
    assert status == 200, status
    assert "error" not in (payload or {}) or payload["error"] is None, payload

    proposal = payload["proposal"]
    assert proposal["id"], "提案没有提案号"
    assert proposal["book_id"] == book.id
    assert proposal["period_code"] == "2026-03"
    assert proposal["status"] == "PENDING", proposal["status"]
    assert proposal["can_confirm"] is True, proposal.get("blocked_reason")
    assert proposal["preview_digest"], "提案没有预览摘要"
    assert proposal["expires_at"], "提案没有过期时刻"
    # 审核链接由配置拼出来，只定位不授权
    assert proposal["review_url"].startswith("https://books.example.com/#/mcp-review/")
    assert proposal["id"] in proposal["review_url"]
    assert f"book_id={book.id}" in proposal["review_url"]
    # 余额不变 —— 这是本工具存在的全部意义
    assert _business_counts(book.id) == before, "提交提案改动了业务数据"

    op = proposal["operations"][0]
    assert op["action"] == "create_voucher"
    assert op["before"] is None, "新增动作的 before 必须是 null（不能画成空白）"
    after = op["after"]
    assert after["voucher_date"] == "2026-03-08"
    assert after["remark"] == "提案测试"
    assert after["attachments"] == 0, "AI 不能指定附单据张数，新增一律 0"
    assert after["debit"] == "1200.00" and after["credit"] == "1200.00"
    codes = {e["subject_code"] for e in after["entries"]}
    assert codes == {"560207", "1002"}
    # 科目年度也带出来（科目表每年一份，跨年不能混）
    assert all(e["subject_year"] == 2026 for e in after["entries"])
    # 金额是字符串，不是浮点
    assert all(isinstance(e["amount"], str) for e in after["entries"])

    # 出参外壳：口径 + 人话说明（必须说清「尚未保存业务数据」）
    assert payload["caliber"] == "proposal"
    assert payload["currency"] == "CNY"
    assert any("尚未保存" in note for note in payload["notes"]), payload["notes"]


def test_金额写成数字也能提交提案(client, book, subjects, proposal_token):
    """客户端把「数字样字符串」转成 JSON 数字 —— 这条路不能因此全堵死。

    写成 ``"12.78"`` 的金额到了服务端就是 float ``12.78``；归一成两位
    小数字符串后照常提案，业务数据仍然一个数都不变。
    """
    body = _payload(book, subjects)
    for entry in body["operations"][0]["entries"]:
        entry["amount"] = 1200.00        # 客户端转过来的那个数字

    before = _business_counts(book.id)
    status, payload = call_tool(client, proposal_token,
                                "propose_voucher_changes", body)
    assert status == 200, status
    assert "error" not in (payload or {}) or payload["error"] is None, payload

    after = payload["proposal"]["operations"][0]["after"]
    assert after["debit"] == "1200.00" and after["credit"] == "1200.00"
    assert all(e["amount"] == "1200.00" for e in after["entries"])
    assert _business_counts(book.id) == before, "提交提案改动了业务数据"


def test_超过两位小数的金额被拒且不落提案(client, book, subjects, proposal_token):
    """数字形态**不放松**精度：12.678 这类写法一律拒，不静默四舍五入。

    悄悄改掉一分的账比报错糟得多 —— 拒了调用方能看见，能改。
    """
    body = _payload(book, subjects)
    body["operations"][0]["entries"][0]["amount"] = 1200.005

    before = _business_counts(book.id)
    status, payload = call_tool(client, proposal_token,
                                "propose_voucher_changes", body)
    assert status == 200, status
    error = _error(payload)
    assert error["code"] == "bad_request", error
    assert "两位小数" in error["message"], error["message"]
    assert _business_counts(book.id) == before, "被拒绝的提案改动了业务数据"


def test_同幂等键返回同一张提案(client, book, subjects, proposal_token):
    """同一幂等键 + 同一载荷 ⇒ **同一张**提案（不是第二张）。

    超时后 agent 会重试；这条保证重试不会造出两批业务。
    """
    body = _payload(book, subjects)
    _, first = call_tool(client, proposal_token, "propose_voucher_changes", body)
    _, second = call_tool(client, proposal_token, "propose_voucher_changes", body)
    assert first["proposal"]["id"] == second["proposal"]["id"]


def test_同幂等键金额写成数字仍返回同一张提案(client, book, subjects, proposal_token):
    """字符串写法与数字写法**算出同一个摘要** ⇒ 同一张提案，不是冲突。

    摘要算在归一**之后**。要是算在之前，同一笔业务换个写法就会被判成
    「同键不同载荷」而报冲突 —— agent 重试时反而拿到错误，账就少不掉了。
    """
    body = _payload(book, subjects)
    _, first = call_tool(client, proposal_token, "propose_voucher_changes", body)

    same_business = _payload(book, subjects)
    same_business["idempotency_key"] = body["idempotency_key"]
    for entry in same_business["operations"][0]["entries"]:
        entry["amount"] = 1200.00        # 客户端转过来的那个数字

    status, second = call_tool(client, proposal_token,
                               "propose_voucher_changes", same_business)
    assert status == 200, status
    assert "error" not in (second or {}) or second["error"] is None, second
    assert second["proposal"]["id"] == first["proposal"]["id"]


def test_纯数字幂等键也能用(client, book, subjects, proposal_token):
    """幂等键也会被客户端转成数字 —— **同一个成因，同一条路**。

    纯数字的键（时间戳、计数）到了服务端就是 int。若只认字符串，那把键会
    在类型校验那一步被拒，而 agent 改不掉（它写的本来就是数字）。

    服务端把它归一成字符串，于是**同一把键的两种写法算出同一个摘要** ——
    重试不会造出第二张提案，也不会报成「同键不同载荷」的冲突。
    """
    body = _payload(book, subjects)
    body["idempotency_key"] = 1735689600        # 客户端转过来的那个数字

    status, payload = call_tool(client, proposal_token,
                                "propose_voucher_changes", body)
    assert status == 200, status
    assert "error" not in (payload or {}) or payload["error"] is None, payload
    pid = payload["proposal"]["id"]

    # 存下来的是字符串形态（归一在摘要之前）
    with SessionLocal() as s:
        row = s.get(McpProposal, pid)
        assert row is not None
        assert row.idempotency_key == "1735689600"

    # 同一把键写成字符串重试 ⇒ 同一张提案
    again = _payload(book, subjects)
    again["idempotency_key"] = "1735689600"
    status2, second = call_tool(client, proposal_token,
                                "propose_voucher_changes", again)
    assert status2 == 200, status2
    assert "error" not in (second or {}) or second["error"] is None, second
    assert second["proposal"]["id"] == pid


def test_同幂等键不同载荷自动换键新建提案(client, book, subjects, proposal_token):
    """同键不同载荷 ⇒ 按新内容自动换键新建一张（2026-12-25 起不再硬拒）。

    从前这里报冲突、叫 agent「换一个键」；笨 agent 不换键会原地重试到轮次
    耗尽。现在服务端替它换键，并在回执里点名旧键、新键与旧提案状态 ——
    既不能悄悄返回旧的那张，也不能每重试一次就多落一张。
    """
    body = _payload(book, subjects)
    _, first = call_tool(client, proposal_token, "propose_voucher_changes", body)
    old_id = first["proposal"]["id"]

    changed = dict(body)
    changed["operations"] = [{
        **body["operations"][0],
        "entries": [
            {"subject_id": subjects["560207"].id, "direction": "DEBIT",
             "amount": "1300.00", "summary": "3月房租"},
            {"subject_id": subjects["1002"].id, "direction": "CREDIT",
             "amount": "1300.00", "summary": "付3月房租"},
        ],
    }]
    status, payload = call_tool(client, proposal_token,
                                "propose_voucher_changes", changed)
    assert status == 200, status
    assert not (payload or {}).get("error"), payload
    assert payload["proposal"]["id"] != old_id, "同键异内容仍拿回了旧提案"
    new_key = payload["proposal"]["idempotency_key"]
    assert new_key != body["idempotency_key"]
    head = payload["notes"][0]
    assert body["idempotency_key"] in head and new_key in head, head
    assert "不要再用旧键" in head, head


def test_多余字段被拒绝(client, book, subjects, proposal_token):
    """严格模型：操作里出现没声明的字段 ⇒ 拒绝。

    AI 不能借一个自造字段塞「内部豁免」「系统来源」「确认状态」这类东西。
    """
    body = _payload(book, subjects)
    body["operations"][0]["is_system_approved"] = True
    status, payload = call_tool(client, proposal_token,
                                "propose_voucher_changes", body)
    assert status == 200, status
    assert _error(payload)["code"] == "bad_request", payload
    assert "is_system_approved" in _error(payload)["message"]


def test_凭证日期跨出声明期间被拒绝(client, book, subjects, proposal_token):
    """期间是提案的硬边界：4 月的凭证不能塞进 3 月的提案。

    「只锁提案期间、实际按载荷日期写进别期」是方案 §7.1 明令禁止的形态。
    """
    body = _payload(book, subjects)
    body["operations"][0]["voucher_date"] = "2026-04-08"
    status, payload = call_tool(client, proposal_token,
                                "propose_voucher_changes", body)
    assert status == 200, status
    assert _error(payload)["code"] == "bad_request", payload


# --------------------------------------------------------------------- 查询

def test_查提案拿回同一张_and_别人的提案查不到(client, auth, admin_user, book,
                                            subjects, proposal_token, db):
    """本人能查自己的提案；换成别人的令牌 ⇒ 查不到（不给存在性）。"""
    _, created = call_tool(client, proposal_token, "propose_voucher_changes",
                           _payload(book, subjects))
    pid = created["proposal"]["id"]

    status, payload = call_tool(client, proposal_token, "get_change_proposal",
                                {"proposal_id": pid})
    assert status == 200, status
    assert payload["proposal"]["id"] == pid
    assert payload["proposal"]["status"] == "PENDING"
    # 「还没保存业务」这句话在查询回执里也要有
    assert any("尚未保存" in note or "未变" in note for note in payload["notes"])

    # 另一个用户（有账套授权）的令牌查不到这张提案
    from app.models import SysUser, UserBook

    other = SysUser(username=f"other_{uuid.uuid4().hex[:8]}", password_hash="x",
                    real_name="别人", active=True, is_admin=False)
    db.add(other)
    db.flush()
    db.add(UserBook(user_id=other.id, book_id=book.id, role="OWNER"))
    db.commit()
    other_token = issue(client, auth, other.id, name="别人的 agent")

    status2, payload2 = call_tool(client, other_token, "get_change_proposal",
                                  {"proposal_id": pid})
    assert status2 == 200, status2
    assert _error(payload2)["code"] in ("not_found", "forbidden"), payload2


def test_提案工具走读上下文不提交业务事务():
    """结构断言：提案工具自己**不碰**业务会话的提交。

    这条是给「将来有人在工具里顺手 ``db.commit()``」留的锚 —— 提交必须发生在
    提案领域层自己的事务里，而不是只读的 tool_context 会话。
    """
    from pathlib import Path

    from app.mcp.tools import proposals as module

    code = Path(module.__file__).read_text(encoding="utf-8")
    for forbidden in ("db.commit(", "db.flush(", "db.add("):
        assert forbidden not in code, (
            f"提案工具里出现了 {forbidden} —— 提案要走领域层自己的事务，"
            "不能在只读的工具会话里写库")


# ----------------------------------------------------------- 优化项回归用例


def test_省略idempotency_key自动兜底生成(client, book, subjects, proposal_token):
    """省略 idempotency_key 时服务端自动兜底生成，不再硬报缺参错误。"""
    body = _payload(book, subjects)
    body.pop("idempotency_key")
    status, payload = call_tool(client, proposal_token, "propose_voucher_changes", body)
    assert status == 200, status
    assert "error" not in (payload or {}) or payload["error"] is None, payload
    assert payload["proposal"]["id"]
    assert payload["proposal"]["status"] == "PENDING"


def test_不传proposal_id列出本人近期提案并按账套与状态过滤(
        client, auth, admin_user, book, subjects, proposal_token, db):
    """get_change_proposal 省略 proposal_id 时返回本人名下近期提案列表，并隔离其他用户。"""
    _, p1 = call_tool(client, proposal_token, "propose_voucher_changes",
                      _payload(book, subjects))
    _, p2 = call_tool(client, proposal_token, "propose_voucher_changes",
                      _payload(book, subjects))
    id1, id2 = p1["proposal"]["id"], p2["proposal"]["id"]

    status, listed = call_tool(client, proposal_token, "get_change_proposal", {
        "book_id": book.id, "status": "PENDING", "limit": 10,
    })
    assert status == 200, status
    assert "items" in listed
    ids = [item["id"] for item in listed["items"]]
    assert id1 in ids and id2 in ids

    # 另一个用户即使有该账套权限也看不到别人的提案
    from app.models import SysUser, UserBook

    other = SysUser(username=f"listother_{uuid.uuid4().hex[:8]}", password_hash="x",
                    real_name="别人2", active=True, is_admin=False)
    db.add(other)
    db.flush()
    db.add(UserBook(user_id=other.id, book_id=book.id, role="OWNER"))
    db.commit()
    other_token = issue(client, auth, other.id, name="别人的列表 agent")
    _, other_list = call_tool(client, other_token, "get_change_proposal",
                              {"book_id": book.id})
    assert other_list["items"] == []


def test_入参校验失败返回友好中文路径不含英文链接(client, book, subjects, proposal_token):
    """Pydantic ValidationError 应转成中文结构化错误，不把英文 pydantic URL 甩给 AI。"""
    body = _payload(book, subjects)
    body["operations"][0]["entries"][0]["direction"] = "SIDEWAYS"
    status, payload = call_tool(client, proposal_token, "propose_voucher_changes", body)
    assert status == 200, status
    err = _error(payload)
    assert err["code"] == "bad_request"
    assert "errors.pydantic.dev" not in err["message"]
    assert "入参校验未通过" in err["message"]
    assert "operations[0].entries[0].direction" in err["message"], err["message"]


def test_search_vouchers输出非空aux_ref(client, book, subjects, admin_user, proposal_token, db):
    """search_vouchers 分录带非空 aux_ref 时原样返回，空时不冗余输出。"""
    from datetime import date
    from app.accounting.vouchers import create_voucher

    create_voucher(
        db, book_id=book.id, user=admin_user, voucher_date=date(2026, 3, 8),
        entries=[
            {"subject_id": subjects["1001"].id, "direction": "DEBIT",
             "amount": "50.00", "summary": "带辅核", "aux_ref": {"project": "项目X"}},
            {"subject_id": subjects["1002"].id, "direction": "CREDIT",
             "amount": "50.00", "summary": "无辅核"},
        ],
        remark="辅核查证", commit=True,
    )
    status, res = call_tool(client, proposal_token, "search_vouchers", {
        "book_id": book.id, "period_code": "2026-03",
        "include_entries": True,
    })
    assert status == 200, status
    entries = res["items"][0]["entries"]
    assert entries[0].get("aux_ref") == {"project": "项目X"}
    assert "aux_ref" not in entries[1]


def test_过期提案的回执不再自相矛盾(client, book, subjects, admin_user,
                             proposal_token, db):
    """已失效的提案**不能**再劝 agent「用同一个键重试」。

    **曾经的真缺陷。** 回执末尾无条件追加一句「同一个请求重试请用同一个
    idempotency_key」，而 EXPIRED / REJECTED / STALE 状态下**上面刚说过**
    「请更换一个新的 idempotency_key」—— 两条直接打架，agent 读完不知道该
    用哪个键。实测同键重试一张过期提案，拿回来的仍是那张 EXPIRED 的老提案
    （can_confirm=false），照着「用同一个键」重试一百次也还是这张死提案。
    """
    from datetime import timedelta

    from app.accounting import mcp_proposals as api

    payload = _payload(book, subjects)
    status, first = call_tool(client, proposal_token, "propose_voucher_changes", payload)
    assert status == 200, first
    pid = first["proposal"]["id"]

    # 把这张提案改到已过期。
    with SessionLocal() as s:
        row = s.get(McpProposal, pid)
        row.expires_at = api._now() - timedelta(minutes=1)
        s.commit()

    status, out = call_tool(client, proposal_token, "get_change_proposal",
                            {"proposal_id": pid})
    assert status == 200, out
    assert out["proposal"]["status"] == "EXPIRED", out
    notes = "".join(out["notes"])
    assert "请更换一个新的 idempotency_key" in notes, notes
    assert "用同一个 idempotency_key" not in notes, (
        f"已失效的提案不该再劝「用同一个键」——那与「换新键」自相矛盾：{notes}")

    # 换新键才拿得到能用的提案。
    status, again = call_tool(client, proposal_token, "propose_voucher_changes",
                              {**payload, "idempotency_key": f"new-{uuid.uuid4().hex[:8]}"})
    assert status == 200, again
    assert again["proposal"]["status"] == "PENDING", again
    assert again["proposal"]["id"] != pid, again
    # 还能用的提案照旧说「用同一个键」。
    assert "用同一个 idempotency_key" in "".join(again["notes"]), again["notes"]


# --------------------------------------------------- 列表摘要：便宜、够用、不冒充详情

#: 摘要**只该有**这些键。清单之外的东西（动作对照、回执、预览摘要、相近提案
#: 提示、密码原因……）属于详情，塞进列表就是让 agent 为没人看的内容付上下文。
_SUMMARY_KEYS = {
    "id", "book_id", "book_name", "company_name", "period_code", "periods",
    "action_family", "status", "can_confirm", "blocked_reason",
    "executed_directly", "review_url", "created_at", "expires_at",
    "reason", "operation_count", "error",
}


def _sql_count(fn):
    """跑一次调用，数它打了多少条 SQL。"""
    from sqlalchemy import event

    from app.core.db import engine

    seen: list[str] = []

    def before(conn, cursor, statement, params, context, executemany):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", before)
    try:
        return fn(), len(seen)
    finally:
        event.remove(engine, "before_cursor_execute", before)


def test_列表摘要的查询数不随提案张数增长(client, db, book, subjects, proposal_token):
    """一屏提案的代价必须是常数级 —— 摘要只回答「找得到 + 状态对不对」。

    **曾经的缺陷。** 列表对每个 PENDING 项都跑一次 ``serialize(validate=True)``，
    那是把凭证、科目、期间、余额按当前库整个预演一遍（``organize_vouchers`` /
    ``close_period`` 这类动作还要把整期凭证读进来）。实测 20 张 = 102 条 SQL，
    而 ``limit`` 上限是 50 —— 一次纯读的列表能打出两百多条查询，挂在
    ``statement_timeout`` 边上。审核页的同类接口本来只做粗判，两条路自相矛盾。
    """
    for _ in range(12):
        status, out = call_tool(client, proposal_token, "propose_voucher_changes",
                                _payload(book, subjects))
        assert status == 200, out

    (_code, small), sql_small = _sql_count(
        lambda: call_tool(client, proposal_token, "get_change_proposal", {"limit": 1}))
    (_code, big), sql_big = _sql_count(
        lambda: call_tool(client, proposal_token, "get_change_proposal", {"limit": 12}))
    assert len(small["items"]) == 1, small
    assert len(big["items"]) == 12, big
    # 12 张 vs 1 张：只许差出零星几条（令牌/开关这类一次性的），不许按张数涨。
    assert sql_big - sql_small <= 3, (
        f"列表查询随张数线性增长：1 张 {sql_small} 条，12 张 {sql_big} 条")


def test_列表摘要不含动作回执等明细字段(client, db, book, subjects, proposal_token):
    """摘要的字段清单是**契约**：多出来的键就是噪音。

    ``operations`` / ``result`` / ``preview_digest`` / ``similar_proposals``
    这些是「打开详情才看」的东西 —— 列表里它们要么是空数组占位，要么是
    只有确认时才用得上的摘要，纯粹浪费 agent 的上下文。
    """
    status, out = call_tool(client, proposal_token, "propose_voucher_changes",
                            _payload(book, subjects))
    assert status == 200, out

    status, listed = call_tool(client, proposal_token, "get_change_proposal",
                               {"limit": 5})
    assert status == 200, listed
    item = listed["items"][0]
    assert set(item) <= _SUMMARY_KEYS, f"摘要多出了明细字段：{set(item) - _SUMMARY_KEYS}"
    for noise in ("operations", "result", "preview_digest", "similar_proposals",
                  "password_reason", "token_name", "requires_password"):
        assert noise not in item, f"{noise} 不该出现在摘要里"
    assert item["operation_count"] == 1, item
    assert item["status"] == "PENDING", item
    assert item["can_confirm"] is True, item
    # 可确认的条目不该带一个空的 blocked_reason。
    assert "blocked_reason" not in item, item


def test_打开详情仍然完整且带相近提案提示(client, db, book, subjects, proposal_token):
    """列表瘦身不能瘦到详情上：对照、摘要与「刚提过一份一样的」都还在。"""
    payload = _payload(book, subjects)
    status, first = call_tool(client, proposal_token, "propose_voucher_changes", payload)
    assert status == 200, first
    # 同一份内容换个幂等键再提一次：内容摘要相同，第二张的详情该看见第一张。
    status, second = call_tool(client, proposal_token, "propose_voucher_changes",
                               {**payload, "idempotency_key": f"dup-{uuid.uuid4().hex[:8]}"})
    assert status == 200, second

    status, detail = call_tool(client, proposal_token, "get_change_proposal",
                               {"proposal_id": second["proposal"]["id"]})
    assert status == 200, detail
    proposal = detail["proposal"]
    assert proposal["operations"] and proposal["operations"][0]["after"], proposal
    assert proposal["preview_digest"], proposal
    assert proposal["password_reason"], proposal
    assert [p["id"] for p in proposal["similar_proposals"]] == [first["proposal"]["id"]], (
        proposal["similar_proposals"])


def test_按状态筛选不会被最近的若干条淹没(client, db, book, admin_user, proposal_token):
    """status 过滤必须在**库里**做，LIMIT 才对得上真正的目标。

    **曾经的缺陷。** 列表先取最近 200 条、再在内存里按状态筛：一个提案多的
    人只要最近 200 条全是 APPLIED，那张还在等确认的老提案就永远查不到 ——
    agent 于是告诉用户「没有待审提案」，转过头又用同一把幂等键提一遍，拿回
    的还是那张老提案。过滤下推之后，LIMIT 只截真正要的那几条。
    """
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    base = dict(book_id=book.id, owner_user_id=admin_user.id, source_token_id=None,
                source_token_name="x", request_digest="d", reason="",
                operations=[], dependencies={}, preview_digest="p", result=[])
    with SessionLocal() as s:
        s.add_all([
            McpProposal(
                id=f"applied-{i}", idempotency_key=f"k-applied-{i}",
                status="APPLIED", expires_at=now + timedelta(days=1),
                # 全部比下面那两张「老提案」新：它们会把扫描窗口占满。
                created_at=now - timedelta(minutes=30) + timedelta(seconds=i),
                **base,
            ) for i in range(205)
        ])
        s.add_all([
            McpProposal(
                id="old-pending", idempotency_key="k-old-pending", status="PENDING",
                expires_at=now + timedelta(days=1), created_at=now - timedelta(days=2),
                **base,
            ),
            McpProposal(
                id="old-expired", idempotency_key="k-old-expired", status="PENDING",
                expires_at=now - timedelta(days=1), created_at=now - timedelta(days=3),
                **base,
            ),
        ])
        s.commit()

    status, listed = call_tool(client, proposal_token, "get_change_proposal",
                               {"status": "PENDING", "limit": 5})
    assert status == 200, listed
    assert [i["id"] for i in listed["items"]] == ["old-pending"], listed["items"]
    assert listed["items"][0]["status"] == "PENDING"

    status, listed = call_tool(client, proposal_token, "get_change_proposal",
                               {"status": "EXPIRED", "limit": 5})
    assert status == 200, listed
    assert [i["id"] for i in listed["items"]] == ["old-expired"], listed["items"]
    # 过期是**算出来的**有效状态，行上的 status 仍是 PENDING。
    assert listed["items"][0]["status"] == "EXPIRED"
    assert listed["items"][0]["can_confirm"] is False


def test_提案提交瞬时故障不被误报成幂等冲突():
    """死锁/超时应当走 503；不能回滚后再查不到提案，就说「换个键重试」。"""
    import types

    from sqlalchemy.exc import OperationalError

    from app.accounting.mcp_actions import _commit_or_conflict

    class FakeDb:
        rolled_back = False

        def commit(self):
            raise OperationalError("COMMIT", {}, RuntimeError("deadlock detected"))

        def rollback(self):
            self.rolled_back = True

        def scalar(self, *_args, **_kwargs):
            raise AssertionError("非幂等故障不应进入幂等键查询")

    db = FakeDb()
    with pytest.raises(OperationalError):
        _commit_or_conflict(db, types.SimpleNamespace(token_id=1), "key", "digest")
    assert db.rolled_back


def test_非幂等唯一约束也不伪装成提案幂等冲突():
    import types

    from sqlalchemy.exc import IntegrityError

    from app.accounting.mcp_actions import _commit_or_conflict

    orig = RuntimeError("other constraint")
    orig.diag = types.SimpleNamespace(constraint_name="ck_not_proposal_idempotency")

    class FakeDb:
        rolled_back = False

        def commit(self):
            raise IntegrityError("COMMIT", {}, orig)

        def rollback(self):
            self.rolled_back = True

        def scalar(self, *_args, **_kwargs):
            raise AssertionError("别的约束违反不应进入幂等键查询")

    db = FakeDb()
    with pytest.raises(IntegrityError):
        _commit_or_conflict(db, types.SimpleNamespace(token_id=1), "key", "digest")
    assert db.rolled_back
