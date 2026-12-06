"""「查询专用账号」：看得见**全部**账套（含以后新建的）、写不了任何账套。

需求（用户 2026-12-02）：发一枚 MCP 密钥给领导，在手机上查账目。

这一组钉的是**产品口径**，不是实现细节：

* **全部账套** —— 包括**签发之后才新建**的账套，而且**不需要任何额外设置**。
  这正是「不写授权行、在查询时算全集」这个形状的理由：枚举式清单必然漏，
  而漏的那一本就是「新建的账套看不见」。
* **只读** —— 不是「我们检查了角色所以没写」，而是**结构上写不了**：查询账号
  在 ``sys_user_book`` 里一行都没有，而每条写路径都自己查这张表、查不到就 403。
* **只读 ≠ 功能没开** —— 写路径的拒绝理由必须是「这个账号是只读查询账号」，
  而不是「受控写入功能已关闭」。后者的测试会因为开关关着而假通过。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.accounting.periods import create_periods
from app.accounting.years import ensure_book_year
from app.core.config import settings
from app.models import AuditLog, Book, McpToken, SysUser, UserBook
from app.seed.chart_of_accounts import install_chart
from tests.test_mcp_self_service import call_tool, grant_book, issue_self


# --------------------------------------------------------------------- 助手

@pytest.fixture(autouse=True)
def _站点根地址(monkeypatch):
    """管理面要把**站点根地址**拼进手机接入说明，而它只认配置里的
    ``MCP_REVIEW_BASE_URL``（且必须 HTTPS，或本机明文）。
    """
    monkeypatch.setattr(settings, "mcp_review_base_url",
                        "https://acct.example.com")


def _issue_query_key(client, auth, **payload) -> dict:
    """走管理面建「查询专用账号」并签发密钥，返回响应体。"""
    body = {"name": "领导手机"}
    body.update(payload)
    r = client.post("/api/system/mcp-tokens/query", json=body, headers=auth)
    assert r.status_code == 201, f"建查询密钥失败：{r.status_code} {r.text}"
    return r.json()


def _make_book(db, admin_user) -> Book:
    """再造一本账（与 conftest 的 ``book`` 夹具同款）。"""
    tag = uuid.uuid4().hex[:8]
    b = Book(company_name=f"后建公司{tag}", name=f"后建账套{tag}",
             start_year=2026, start_month=1)
    db.add(b)
    db.flush()
    create_periods(db, b)
    install_chart(db, b.id)
    by = ensure_book_year(db, b, 2026)
    by.init_subjects_at = datetime.now(timezone.utc)
    by.init_subjects_source = "CHART"
    db.add(UserBook(user_id=admin_user.id, book_id=b.id, role="OWNER"))
    db.commit()
    db.refresh(b)
    return b


def _account_of(db, body) -> SysUser:
    account = db.scalar(select(SysUser).where(SysUser.username == body["user_name"]))
    assert account is not None, "查询账号没有落库"
    return account


# --------------------------------------------------------------------- 建号

def test_一步建号并签发密钥(client, auth, admin_user, db, book):
    body = _issue_query_key(client, auth, real_name="领导")

    assert body["token"].startswith("mcp_"), "明文的前缀不对"
    assert body["name"] == "领导手机"
    assert body["readonly_all_books"] is True

    account = _account_of(db, body)
    assert account.is_readonly_all_books is True
    assert account.is_admin is False, "查询账号不该是管理员"
    assert account.active is True

    # **授权表里一行都没有** —— 这就是「写不了」的结构性保证。
    rows = db.scalars(select(UserBook).where(UserBook.user_id == account.id)).all()
    assert rows == [], "查询账号不该有授权行"


def test_建号要留痕(client, auth, admin_user, db, book):
    """建号与签发**都要写审计** —— 「谁给谁开了一枚全账套只读密钥」是
    事后一定要答得出的问题。"""
    body = _issue_query_key(client, auth)
    account = _account_of(db, body)

    动作 = [r.action for r in db.scalars(select(AuditLog)).all()]
    assert "CREATE_USER" in 动作, 动作
    assert "mcp.token.issue" in 动作, 动作

    建号 = db.scalar(select(AuditLog).where(
        AuditLog.action == "CREATE_USER", AuditLog.entity_id == str(account.id)))
    assert 建号 is not None, "建号没有落审计"
    assert (建号.after or {}).get("readonly_all_books") is True


def test_用户名留空自动生成(client, auth, admin_user, db, book):
    body = _issue_query_key(client, auth)
    assert body["user_name"].startswith("query_"), body["user_name"]


def test_用户名撞车直接拒绝(client, auth, admin_user, db, book):
    r = client.post("/api/system/mcp-tokens/query",
                    json={"name": "撞名", "username": admin_user.username},
                    headers=auth)
    assert r.status_code == 400, r.text
    assert "已存在" in r.json().get("detail", ""), r.text


def test_非管理员不能建查询密钥(client, plain_user, plain_auth, db):
    r = client.post("/api/system/mcp-tokens/query",
                    json={"name": "越权"}, headers=plain_auth)
    assert r.status_code == 403, r.text


# --------------------------------------------------------------------- 看得见

def test_看得见全部账套(client, auth, admin_user, db, book):
    body = _issue_query_key(client, auth)

    status, payload = call_tool(client, body["token"], "list_books")
    assert status == 200, payload
    ids = [b["id"] for b in payload["items"]]
    assert book.id in ids, payload
    # 全集上的角色恒为 VIEWER —— 它在每一本账上都只能读。
    assert {b["role"] for b in payload["items"]} == {"VIEWER"}, payload


def test_以后新建的账套自动可见(client, auth, admin_user, db, book):
    """**这条是需求的核心**：签发之后新建的账套，不做任何授权设置就能看见。

    如果实现是「枚举式清单」，这一条必然红 —— 清单里没有那本新账。
    """
    body = _issue_query_key(client, auth)

    # 签发**之后**再建一本账：不给查询账号任何授权。
    新账 = _make_book(db, admin_user)

    status, payload = call_tool(client, body["token"], "list_books")
    assert status == 200, payload
    ids = [b["id"] for b in payload["items"]]
    assert 新账.id in ids, "新建的账套没有自动出现在查询密钥的可见范围里"


def test_普通账号的可见性不受影响(client, plain_user, plain_auth, db, book,
                                  admin_user):
    """多了一个「查询专用账号」这个形状之后，**普通用户**的可见性一个字没变。

    **要再造一本不给它授权的账**：库里只有一本账时，「只看到授权账套」
    与「看到全部账套」两种行为都会让断言通过。
    """
    grant_book(db, plain_user.id, book.id, role="VIEWER")
    别人的账 = _make_book(db, admin_user)
    body = issue_self(client, plain_auth)

    status, payload = call_tool(client, body["token"], "list_books")
    assert status == 200, payload
    ids = [b["id"] for b in payload["items"]]
    assert ids == [book.id], payload
    assert 别人的账.id not in ids, "普通账号看到了没授权的账"


def test_账套清单不重复解释字段含义(client, auth, admin_user, db, book):
    """``years[]`` / ``init`` 每个字段在出参 schema 里已经写清楚了。

    从前每次返回都再印 126 字解释「total 期间总数 / closed 已结账期数 / …」，
    与 schema 的字段描述**逐字重复** —— 那是给 agent 的噪音，不是信息。
    该说的那句（按账号类型说不同的话）一个字都没动。
    """
    body = _issue_query_key(client, auth)
    status, payload = call_tool(client, body["token"], "list_books")
    assert status == 200, payload
    notes = "".join(payload["notes"])
    assert "years[] 是该账各年度的结账进度" not in notes, notes
    assert "init 是当前在记那一年的初始化进度" not in notes, notes
    # 按账号类型说的那句话还在。
    assert "全局只读查询账号" in notes, notes


def test_带账套id的读工具也放行(client, auth, admin_user, db, book):
    """**领导真正在用的读工具**走的是 ``require_book``，不是 ``_book_rows``。

    ``list_periods`` / ``search_vouchers`` / ``ledger_balance`` 这些带
    ``book_id`` 的工具，入口都是 ``auth.require_book`` —— 它在授权表里查
    不到行时，也要对查询账号放行。这条兜底删掉的话，上面那些
    ``list_books`` 用例照样全绿，而领导一查期间就是 403。
    """
    body = _issue_query_key(client, auth)
    status, payload = call_tool(client, body["token"], "get_book_overview",
                                {"book": book.id, "include": ["periods"]})
    assert status == 200, payload
    assert payload.get("error") is None, payload
    assert payload["book"]["id"] == book.id, payload
    assert len(payload["periods"]) >= 1, payload


def test_账套概览里的角色是VIEWER不是空串(client, auth, admin_user, db, book):
    """``accounting_context`` 的 role 取自授权表 —— 而查询专用账号在那张表里
    没有行，手工查会得到空串。

    空串读起来像「没有权限」，而事实是「全部账套都能读」—— agent 拿着它
    会跟用户说「这本账你没权限」。
    """
    body = _issue_query_key(client, auth)
    status, payload = call_tool(client, body["token"], "get_book_overview",
                                {"book_id": book.id})
    assert status == 200, payload
    assert payload["book"]["role"] == "VIEWER", payload["book"]


def test_账套清单的说明按账号类型说话(client, auth, admin_user, db, book):
    """「撤授权后就看不见了」这句对查询专用账号**不成立**。

    说错的话，agent 会拿它当结论报给用户（「这本账你看不到」）——
    而它明明看得到。
    """
    body = _issue_query_key(client, auth)
    status, payload = call_tool(client, body["token"], "list_books")
    assert status == 200, payload
    说明 = " ".join(payload["notes"])
    assert "全局只读查询账号" in 说明, payload["notes"]
    assert "撤授权" not in 说明, payload["notes"]


# --------------------------------------------------------------------- 写不了

def test_写路径一律挡下(client, auth, admin_user, db, book, monkeypatch):
    """把写入口的总开关**都打开**。

    不打开的话这条用例会因为「受控写入功能已关闭」而假通过 ——
    证明不了「它写不了」，只证明「功能没开」。
    """
    monkeypatch.setattr(settings, "mcp_write_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://acct.example.com")

    body = _issue_query_key(client, auth)
    status, payload = call_tool(client, body["token"], "propose_voucher_changes", {
        "book_id": book.id, "period_code": "2026-03",
        "idempotency_key": "readonly-check", "reason": "只读账号不该能提提案",
        "operations": [{
            "action": "create_voucher", "voucher_date": "2026-03-15",
            "entries": [{"subject_id": 1, "direction": "DEBIT",
                         "amount": "100.00", "summary": "只读测试"}],
        }],
    })
    assert status == 200, payload
    error = payload.get("error") or {}
    assert error.get("code") == "forbidden", payload
    assert "只读查询账号" in error.get("message", ""), error


def test_就算能力位被打开也写不进去(client, auth, admin_user, db, book,
                                  monkeypatch):
    """**能力位不是判据**：手工把它打开（模拟有人直接改库），照样写不进去。

    判据是**账号类型**（「这是只读查询账号」），与令牌能力位、授权表长什么样
    都无关 —— 这道闸在 ``app/mcp/auth.py::_require_current_token_row``，
    是三条写路径（提案 / 账务动作 / 报表改动）共用的前置筛。
    """
    monkeypatch.setattr(settings, "mcp_write_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://acct.example.com")

    body = _issue_query_key(client, auth)
    account = _account_of(db, body)
    row = db.scalar(select(McpToken).where(McpToken.user_id == account.id))
    row.can_propose_changes = True
    db.commit()

    status, payload = call_tool(client, body["token"], "propose_voucher_changes", {
        "book_id": book.id, "period_code": "2026-03",
        "idempotency_key": "readonly-structural", "reason": "结构性的那一道",
        "operations": [{
            "action": "create_voucher", "voucher_date": "2026-03-15",
            "entries": [{"subject_id": 1, "direction": "DEBIT",
                         "amount": "100.00", "summary": "只读测试"}],
        }],
    })
    assert status == 200, payload
    error = payload.get("error") or {}
    assert error.get("code") == "forbidden", payload
    assert "只读查询账号" in error.get("message", ""), error


def test_标记账号即便有OWNER授权也写不进去(client, plain_user, plain_auth, db,
                                           book, monkeypatch):
    """**最容易被忽略的那种破功**：标记被搬到**已有 OWNER 授权行**的账号上。

    只读还成立吗？成立 —— 判据是账号类型，不是「授权表里有没有行」。

    这一条尤其险的是报表改动那条路：``require_write_capability``
    **根本不看令牌能力位**（它只校验令牌时效），认的是授权表里那行 OWNER。
    只靠「授权表零行」这道结构保证的话，这一步就绕过去了。
    """
    monkeypatch.setattr(settings, "mcp_write_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://acct.example.com")

    grant_book(db, plain_user.id, book.id, role="OWNER")
    plain_user.is_readonly_all_books = True
    db.commit()

    body = issue_self(client, plain_auth)
    status, payload = call_tool(client, body["token"], "propose_voucher_changes", {
        "book_id": book.id, "period_code": "2026-03",
        "idempotency_key": "readonly-with-owner", "reason": "有OWNER行也写不了",
        "operations": [{
            "action": "create_voucher", "voucher_date": "2026-03-15",
            "entries": [{"subject_id": 1, "direction": "DEBIT",
                         "amount": "100.00", "summary": "只读测试"}],
        }],
    })
    assert status == 200, payload
    error = payload.get("error") or {}
    assert error.get("code") == "forbidden", payload
    assert "只读查询账号" in error.get("message", ""), error


def test_账务提案也写不进去(client, auth, admin_user, db, book, monkeypatch):
    """第二条写路径 —— 而且是**最危险**的一条：免二次验证的动作**当场落库**。

    凭证提案最坏也只是多一张待审提案；账务变更里的「记账 / 结转 / 结账」
    是**当场改账**，没有审核链接、没有密码。所以这条要单独钉。
    """
    monkeypatch.setattr(settings, "mcp_accounting_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://acct.example.com")

    body = _issue_query_key(client, auth)
    account = _account_of(db, body)
    row = db.scalar(select(McpToken).where(McpToken.user_id == account.id))
    row.can_propose_accounting_changes = True
    db.commit()

    status, payload = call_tool(client, body["token"], "propose_accounting_changes", {
        "book_id": book.id, "reason": "只读账号不该能提账务变更",
        "operations": [{"action": "create_subject", "year": 2026,
                        "code": "9902", "name": "只读账号建不出来的科目",
                        "category": "ASSET"}],
    })
    assert status == 200, payload
    error = payload.get("error") or {}
    assert error.get("code") == "forbidden", payload
    assert "只读查询账号" in error.get("message", ""), error


def test_共享卡关联也写不进去(client, auth, admin_user, db, book, monkeypatch):
    """第三条写路径：共享卡的流水↔凭证关联。

    它写的是**核对记录**、不动凭证与账上的数，但仍是写 —— 只读账号一概不给。
    """
    monkeypatch.setattr(settings, "mcp_sharedcard_writes_enabled", True)

    body = _issue_query_key(client, auth)
    status, payload = call_tool(client, body["token"], "manage_shared_card_links", {
        "card_id": 1, "action": "link", "tx_ids": ["t1"], "entry_ids": [1],
    })
    assert status == 200, payload
    error = payload.get("error") or {}
    assert error.get("code") == "forbidden", payload
    assert "只读查询账号" in error.get("message", ""), error


def test_报表改动也挡下(client, auth, admin_user, db, book, monkeypatch):
    """报表模板是**直接写入**（不走提案、不等二次审批）—— 这条路径也要挡。"""
    monkeypatch.setattr(settings, "mcp_report_writes_enabled", True)

    body = _issue_query_key(client, auth)
    status, payload = call_tool(client, body["token"], "modify_report", {
        "book_id": book.id, "reason": "只读账号不该能改报表",
        "operations": [{"action": "create_template", "name": "只读账号不该建得出来"}],
    })
    assert status == 200, payload
    error = payload.get("error") or {}
    assert error.get("code") == "forbidden", payload
    assert "只读查询账号" in error.get("message", ""), error


def test_账套口径备忘写入也挡下(client, auth, admin_user, db, book):
    """全局只读查询账号也不能通过 update_book_notes 写账套口径备忘。"""
    body = _issue_query_key(client, auth)
    status, payload = call_tool(client, body["token"], "update_book_notes", {
        "book_id": book.id,
        "accounting_notes": "只读账号不该写得进去",
    })
    assert status == 200, payload
    error = payload.get("error") or {}
    assert error.get("code") == "forbidden", payload
    assert "只读查询账号" in error.get("message", ""), error


# --------------------------------------------------------------------- 处置

def test_停用查询账号密钥立刻失效(client, auth, admin_user, db, book):
    """**安全阀**：账号一停用，密钥下一次调用就 401。"""
    body = _issue_query_key(client, auth)
    assert call_tool(client, body["token"], "list_books")[0] == 200

    account = _account_of(db, body)
    account.active = False
    db.commit()

    assert call_tool(client, body["token"], "list_books")[0] == 401


def test_回带手机接入说明(client, auth, admin_user, db, book):
    """响应里直接带上手机端的接入说明 —— 省得管理员自己拼 URL 与请求头。"""
    body = _issue_query_key(client, auth)
    assert body["mcp_url"].endswith("/api/mcp"), body["mcp_url"]
    assert body["mcp_url"] in body["config_prompt"], body["config_prompt"]
    assert body["token"] in body["config_prompt"], body["config_prompt"]
    assert "Bearer" in body["config_prompt"], body["config_prompt"]


def test_回带收回方式(client, auth, admin_user, db, book):
    """这枚密钥**不会过期** —— 收回只有两个阀门，写在响应里。

    管理面没有令牌界面（前端这一轮没做），管理员手上唯一的凭据就是
    这段文字；不告诉他怎么收回，等于「发出去就收不回来」。

    **两个阀门的二次验证要求不一样**，写错会误导管理员：
    吊销**不挂**二次验证（紧急时能立刻用的安全阀），停用账号要挂。
    """
    body = _issue_query_key(client, auth)
    hint = body["revoke_hint"]
    assert f"/api/system/mcp-tokens/{body['id']}" in hint, hint
    assert body["user_name"] in hint, hint
    assert "active" in hint, hint
    assert "不需要" in hint, hint


def test_没配站点根地址就不发密钥(client, auth, admin_user, db, book, monkeypatch):
    """没配 ``MCP_REVIEW_BASE_URL`` ⇒ **不发这枚密钥**（fail-closed）。

    这段基址带着**永不过期的明文令牌**进响应，管理员再粘到领导手机上。
    不拿请求的 ``base_url`` 兜底：它出自 ``Host`` 头，伪造一下就能把令牌
    发到攻击者的地址上；退回 ``http://testserver`` 也只是个连不上的地址。

    而且它必须发生在**任何写库之前** —— 不留半个账号下来。
    """
    monkeypatch.setattr(settings, "mcp_review_base_url", "")
    r = client.post("/api/system/mcp-tokens/query",
                    json={"name": "没配地址"}, headers=auth)
    assert r.status_code == 400, r.text
    assert "mcp_review_base_url" in r.json().get("detail", ""), r.text

    账号 = db.scalars(
        select(SysUser).where(SysUser.is_readonly_all_books.is_(True))).all()
    assert 账号 == [], "没配地址就不该留下账号"


def test_配置的站点地址不可信也不发密钥(client, auth, admin_user, db, book,
                                        monkeypatch):
    """配置本身就写错了（明文站点）⇒ 同样不发 —— 不能因为「配过了」
    就信它。"""
    monkeypatch.setattr(settings, "mcp_review_base_url", "http://acct.example.com")
    r = client.post("/api/system/mcp-tokens/query",
                    json={"name": "配错了"}, headers=auth)
    assert r.status_code == 400, r.text
    assert "可信" in r.json().get("detail", ""), r.text


# --------------------------------------------------------------------- 三道加固
#
# 查询账号写不了，靠的是**账号类型**本身（app/mcp/auth.py 里三个写闸门
# 共用的那道前置筛）：标记在，就写不了 —— 与能力位、授权表都无关。
#
# 但**授权表里零行**这道结构保证还得守住：它是「查询账号看不出自己在
# 哪本账上有权」的另一道护栏，也是领域层（提案 / 账务动作 / 报表改动）
# 自己查的那张表。往里插一行，等于给「零行即只读」的结构开一个口子，
# 而令牌能力位默认开着，所以这三道不堵，「授权 + 能力位」就等于给了写权限。

def test_令牌不带提案能力(client, auth, admin_user, db, book):
    body = _issue_query_key(client, auth)
    assert body["can_propose_changes"] is False, "查询密钥不该能提提案"
    assert body["can_propose_accounting_changes"] is False, body


def test_轮换也不带提案能力(client, auth, admin_user, db, book):
    """轮换换的是密钥、不是授权 —— 但**不能把提案能力带回来**。

    **源令牌先手工把两个能力位打开**：不打开的话，新令牌本来就是 False，
    去掉守卫也测不出来（假通过）。真实的破功场景是「账号被标记之前就签发
    的旧令牌」—— 那一枚的位是真的开着的。
    """
    body = _issue_query_key(client, auth)
    account = _account_of(db, body)
    row = db.scalar(select(McpToken).where(McpToken.user_id == account.id))
    row.can_propose_changes = True
    row.can_propose_accounting_changes = True
    db.commit()

    r = client.post(f"/api/system/mcp-tokens/{body['id']}/rotate", headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["can_propose_changes"] is False, r.text
    assert r.json()["can_propose_accounting_changes"] is False, r.text


def test_不能给它授权账套(client, auth, admin_user, db, book):
    """管理员在用户管理页给它保存一次账套授权 ⇒ 必须被挡。

    不挡的话，授权表里就有了它的一行 —— 那道「零行即只读」的结构保证
    当场失效，而令牌能力位默认开着。
    """
    body = _issue_query_key(client, auth)
    account = _account_of(db, body)

    r = client.put(f"/api/system/users/{account.id}/books",
                   json=[{"book_id": book.id, "role": "OWNER"}], headers=auth)
    assert r.status_code == 400, r.text
    assert "查询专用账号" in r.json().get("detail", ""), r.text

    rows = db.scalars(select(UserBook).where(UserBook.user_id == account.id)).all()
    assert rows == [], "授权表里不该出现查询账号的行"


def test_撤光授权是空操作不挡人(client, auth, admin_user, db, book):
    """传**空列表**不是「授权」—— 它本来就一行都没有，撤光是空操作。

    不挡它的理由很实在：管理员改个姓名、改个备注，也要走这条路；
    挡了就是「这个账号除了创建以外什么都不许动」。
    """
    body = _issue_query_key(client, auth)
    account = _account_of(db, body)

    r = client.put(f"/api/system/users/{account.id}/books", json=[], headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["books"] == [], r.text


def test_它不能建账套(client, auth, admin_user, db, book):
    """建账的人自动成为 OWNER —— 那就是给自己插了一行授权。

    它的口令随机生成、无人知晓，平时走不到这里；但管理员重置口令之后
    它就能登进网页，所以这一道要为那个「之后」留着。
    """
    from app.core.security import hash_password

    body = _issue_query_key(client, auth)
    account = _account_of(db, body)
    # 模拟「管理员重置了口令」：让它能登进网页。
    account.password_hash = hash_password("Query-Only-2026!")
    db.commit()

    r = client.post("/api/auth/login",
                    json={"username": account.username, "password": "Query-Only-2026!"})
    assert r.status_code == 200, r.text
    登录头 = {"Authorization": f"Bearer {r.json()['access_token']}"}

    r = client.post("/api/books", json={
        "company_name": "它建的账", "name": "它建的账",
        "start_year": 2026, "start_month": 1,
    }, headers=登录头)
    assert r.status_code == 403, r.text
    assert "查询专用账号" in r.json().get("detail", ""), r.text


# ---------------------------------------------------------------------
# 账号类型标记：同一次调用只查一次库，跨调用立刻生效
# ---------------------------------------------------------------------


def test_账号类型标记同一次调用只查一次库(db, admin_user, monkeypatch):
    """一次工具调用里 ``is_readonly_all_books`` 会被问好几遍。

    标记在**同一个事务快照**里不可能变，所以同一次调用内只该查一次库 ——
    否则「跨账套查 3 本账」会把同一行 ``sys_user`` 读 4 遍。
    """
    from sqlalchemy import event

    from app.core.db import engine as app_engine
    from app.mcp.auth import is_readonly_all_books

    seen = {"n": 0}

    def before(conn, cursor, statement, params, context, executemany):
        if "sys_user.username" in statement:
            seen["n"] += 1

    event.listen(app_engine, "before_cursor_execute", before)
    try:
        for _ in range(5):
            assert is_readonly_all_books(db, admin_user.id) is False
    finally:
        event.remove(app_engine, "before_cursor_execute", before)
    # **至多一次**。0 次也是对的：``db.get(SysUser)`` 会先命中身份映射，
    # 该行已经在会话里时根本不发 SQL。不缓存的话这里会是 5 次。
    assert seen["n"] <= 1, f"同一次调用里查了 {seen['n']} 次 sys_user"


def test_账号类型标记改动后立即生效(db, admin_user):
    """标记被改之后，**下一次调用**必须按新类型判 —— 不许有 TTL 窗口。"""
    from sqlalchemy import update

    from app.core.db import SessionLocal
    from app.mcp.auth import is_readonly_all_books
    from app.models import SysUser

    with SessionLocal() as first:
        assert is_readonly_all_books(first, admin_user.id) is False

    db.execute(update(SysUser).where(SysUser.id == admin_user.id)
               .values(is_readonly_all_books=True))
    db.commit()
    with SessionLocal() as second:
        assert is_readonly_all_books(second, admin_user.id) is True, (
            "改成只读账号后，下一次调用必须立刻按只读判")

    db.execute(update(SysUser).where(SysUser.id == admin_user.id)
               .values(is_readonly_all_books=False))
    db.commit()
    with SessionLocal() as third:
        assert is_readonly_all_books(third, admin_user.id) is False, (
            "改回去之后，下一次调用必须立刻按授权表判")
