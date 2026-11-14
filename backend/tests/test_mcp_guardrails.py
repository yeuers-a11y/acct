"""MCP 的**只读护栏**测试。

这一组盯的是「MCP 永远不能改业务数据」这件事。为什么值得单独一组：

* MCP 的令牌**永不过期** —— 一旦它能写，泄漏的后果从「读了不该读的账」升级
  成「改了账」，而改账会牵动结账、结转、审计快照这一整条链；
* 现有 HTTP 写接口全都有 ``require_book_write`` 这道门，MCP **不经过它**
  （MCP 走自己的鉴权链）—— 所以「MCP 没有业务写能力」不能靠「写接口都挂了
  门禁」来保证，只能靠**工具集里根本没有业务写工具**。

**2026-11-14 的边界调整（方案 §5.1）**：MCP 新增了**两个提案工具**
（``propose_voucher_changes`` / ``get_change_proposal``）。它们写的是**提案
元数据**（一行待审提案），**不是业务数据** —— 凭证、分录、编号、占用、余额
一个都不动，执行只能在网页上由本人复核密码确认。所以护栏按**分类**更新：

* **查询工具（15 个）**：只读、幂等；
* **提案工具（2 个）**：``read_only_hint=False``（它确实落库，谎标只读会让
  客户端不弹写确认），但**不许调用任何业务写路径**。

四种形态的断言仍然保留：

1. **白名单**：工具清单**恰好**是当前定义的 17 个 —— 多一个少一个都红。
   「少一个」也是错：有人悄悄删掉一个工具，agent 的能力就无声地变了。
2. **词汇**：工具名里不出现业务写入动词。
3. **行为**：调用前后对业务表做计数快照，**一个数都不许变**。
4. **结构**：MCP 包的**代码**（去掉字符串与注释）里不引用任何业务写路径。
"""
from __future__ import annotations

import io
import re
import tokenize
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.core.db import SessionLocal
from app.models import Entry, Period, Subject, Voucher

#: 计划 §3.5 定死的查询工具清单。**白名单**。
#:
#: **15 个**：普通账套银行账户与跨账套共享卡共用资金卡发现和银行资金线入口；
#: 共享卡只额外暴露账面线、候选匹配与整体对账。
QUERY_TOOLS = {
    "list_books",
    "list_periods",
    "find_subjects",
    "search_vouchers",
    "latest_payment",
    "check_period_payments",
    "ledger_balance",
    "get_fund_line",
    "income_expense_trend",
    "render_report",
    "accounting_context",
    "list_fund_sources",
    "get_shared_card_ledger_line",
    "get_shared_card_candidates",
    "reconcile_shared_card",
}

#: 提案工具（方案 §5.1）。写的是**提案元数据**，不是业务数据。
PROPOSAL_TOOLS = {
    "propose_voucher_changes",
    "propose_accounting_changes",
    "get_change_proposal",
}

EXPECTED_TOOLS = QUERY_TOOLS | PROPOSAL_TOOLS

#: 业务写入动词。出现在**工具名**里就是写工具。
#:
#: 注意别把**正常词**收进来 —— 第一版收了 ``book``，结果 ``list_books``
#: 被判成写工具。判据要挑**只有写路径才会用**的词。
#:
#: ``propose_voucher_changes`` / ``get_change_proposal`` **不在**这张表里：
#: 提案不是记账，动作名（``create_voucher`` / ``update_voucher``）是**载荷
#: 取值**，不是这个工具在写凭证。
WRITE_VERBS = (
    "create", "insert", "add_", "update", "edit", "modify", "set_",
    "delete", "remove", "drop", "post", "unpost", "close", "unclose",
    "carry", "year_end", "import", "write", "save", "commit", "revoke",
    "issue", "rotate", "adjust", "amend", "void",
)

#: MCP 包里**不允许**出现的**业务写路径**符号。
#:
#: 提案领域层那一侧的 ``create_proposal`` / ``read_proposal`` 不在这张表里 ——
#: 它们写的是提案，不是账。
FORBIDDEN_IMPORTS = (
    "create_voucher", "delete_voucher", "update_voucher", "post_voucher",
    "close_period", "unclose_period", "carry_forward", "year_end",
    "require_book_write", "require_write", "set_openings",
    "apply_organize", "plan_organize", "import_vouchers", "commit_voucher",
)


def _mcp_source_files() -> list[Path]:
    root = Path(__file__).resolve().parents[1] / "app" / "mcp"
    return sorted(p for p in root.rglob("*.py"))


def _code_only(text: str) -> str:
    """把源码里的**字符串与注释**去掉，只留代码。

    判据是「这段代码**引用/调用**了写路径」，不是「这个文件里出现过这个词」。
    提案工具必须把 ``create_voucher`` / ``update_voucher`` 作为**动作取值**
    写进给 agent 看的说明里 —— 那是枚举值，与「调用建凭证函数」是两件事。
    不剥字符串的话，这条护栏会把「写动作名」误判成「MCP 会建凭证」。
    """
    parts: list[str] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type in (tokenize.STRING, tokenize.COMMENT, tokenize.NL,
                            tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT):
                continue
            parts.append(tok.string)
    except (tokenize.TokenError, IndentationError):  # pragma: no cover
        return text  # 解析不了就退回全文扫描 —— 更严，不会放过
    return " ".join(parts)


def _registered_tool_names() -> set[str]:
    import asyncio

    from app.mcp.server import mcp_server

    return {t.name for t in asyncio.run(mcp_server.list_tools())}


# --------------------------------------------------------------------- ① 白名单

def test_工具清单恰好是计划定的那十七个():
    """工具清单**恰好**等于 15 个查询工具 + 2 个提案工具。

    多一个 = 有人加了能力（哪怕是只读的，也要走计划评审）；
    少一个 = 有人悄悄删了能力（agent 的能力就无声地变了）。
    """
    assert _registered_tool_names() == EXPECTED_TOOLS


def test_提案工具按分类标注只读():
    """**只读的标只读，落库的别谎标只读。**

    ``propose_voucher_changes`` 写一行提案记录 —— 它标 ``read_only_hint=True``
    的话，客户端不会弹写操作确认，那是**骗客户端**。反过来，把查询工具标成
    非只读也是错的（会让每一次查询都多一次确认）。
    """
    import asyncio

    from app.mcp.server import mcp_server

    for tool in asyncio.run(mcp_server.list_tools()):
        expected = tool.name not in PROPOSAL_TOOLS
        assert tool.annotations is not None, f"{tool.name} 没有 annotations"
        assert tool.annotations.read_only_hint is expected, (
            f"{tool.name} 的 read_only_hint 应当是 {expected}"
            f"（提案工具落库、查询工具只读）")
        assert tool.annotations.destructive_hint is False
        assert tool.annotations.idempotent_hint is True


def test_MCP端点真的挂上了():
    """``/api/mcp`` 在**路由表**里。

    端点不在表里 ⇒ 请求根本路由不到（404），而外部 agent 看到的只是一句
    「not found」，排查方向会跑偏到「令牌是不是不对」。
    """
    from app.main import app
    from app.mcp.asgi import MCP_PATH

    paths = {getattr(r, "path", None) for r in app.router.routes}
    assert MCP_PATH in paths, f"{MCP_PATH} 不在路由表里：{sorted(p for p in paths if p)}"


def test_启动期自检会在没挂上时拒绝启动():
    """自检本身得**真的会失败** —— 否则它只是一段没人验证过的代码。

    计划 §5.5：「MCP 挂载异常导致 /api/mcp 不可用 ⇒ 启动期就暴露」。
    这里用一个假的 app 对象把两种「没挂上」都跑一遍：路由缺失、端点没就绪。
    """
    from app.main import _assert_mcp_mounted

    class _Fake:
        def __init__(self, paths, endpoint):
            self.router = type("R", (), {"routes": [
                type("R2", (), {"path": p})() for p in paths]})()
            self.state = type("S", (), {"mcp_endpoint": endpoint})()

    # 路由缺失
    with pytest.raises(RuntimeError, match="没有挂上"):
        _assert_mcp_mounted(_Fake([], None))

    # 路由在，但端点里没有就绪的服务（请求会回 503）
    with pytest.raises(RuntimeError, match="没有就绪"):
        _assert_mcp_mounted(_Fake(["/api/mcp"], None))


def test_没有写工具():
    """工具名里不出现**业务写入**动词。

    提案工具也在这条之下 —— ``propose_voucher_changes`` 说的是「提交提案」，
    不是「建凭证」。
    """
    for name in _registered_tool_names():
        lowered = name.lower()
        for verb in WRITE_VERBS:
            assert verb not in lowered, f"工具 {name!r} 看起来像写工具（{verb}）"


# --------------------------------------------------------------------- ③ 行为

def test_MCP调用不产生任何业务表写入(client, auth, admin_user, book, db):
    """调用 MCP 工具**前后**，业务表的行数一个都不许变。

    业务表＝``voucher / entry / subject / period``。这是「只读」最直接的
    证明：不看代码，只看数。

    注意 ``mcp_token.last_used_at`` 与 ``audit_log`` **会**变 —— 那是令牌
    生命周期与读取审计，不是业务数据。审计是「谁在读」的留痕，与「读了
    什么数据」无关。
    """
    from tests.test_mcp_auth import issue, mcp_post

    token = issue(client, auth, admin_user.id)

    def counts() -> dict:
        with SessionLocal() as s:
            return {
                "voucher": s.scalar(select(func.count()).select_from(Voucher)
                                    .where(Voucher.book_id == book.id)) or 0,
                "entry": s.scalar(select(func.count()).select_from(Entry)
                                  .where(Entry.book_id == book.id)) or 0,
                "subject": s.scalar(select(func.count()).select_from(Subject)
                                    .where(Subject.book_id == book.id)) or 0,
                "period": s.scalar(select(func.count()).select_from(Period)
                                   .where(Period.book_id == book.id)) or 0,
            }

    before = counts()

    # 把每个工具都调一遍。调失败也无所谓 —— 这一条断言的是「无论工具
    # 成功还是失败，都没有写入」。
    calls = [
        ("tools/list", {}),
        ("tools/call", {"name": "list_books", "arguments": {}}),
        ("tools/call", {"name": "list_periods", "arguments": {"book_id": book.id}}),
        ("tools/call", {"name": "find_subjects",
                        "arguments": {"book_id": book.id, "keyword": "费"}}),
        ("tools/call", {"name": "search_vouchers",
                        "arguments": {"book_id": book.id}}),
        ("tools/call", {"name": "latest_payment",
                        "arguments": {"book_id": book.id, "subject_keyword": "租金"}}),
        ("tools/call", {"name": "check_period_payments",
                        "arguments": {"book_id": book.id, "period_code": "2026-01"}}),
        ("tools/call", {"name": "ledger_balance",
                        "arguments": {"book_id": book.id, "period_code": "2026-01"}}),
        ("tools/call", {"name": "income_expense_trend",
                        "arguments": {"book_id": book.id, "year": 2026}}),
        ("tools/call", {"name": "render_report",
                        "arguments": {"book_id": book.id, "template_code": "INCOME_SHEET",
                                      "period_code": "2026-01"}}),
        ("tools/call", {"name": "accounting_context",
                        "arguments": {"book_id": book.id}}),
        # 提案工具也在这一遍里：令牌默认**没有**提案能力，所以这两次调用
        # 会被挡下 —— 要证明的正是「无论成功还是被拒，业务表一个数都不变」。
        ("tools/call", {"name": "propose_voucher_changes",
                        "arguments": {"book_id": book.id, "period_code": "2026-01",
                                      "idempotency_key": "guardrail-1",
                                      "operations": [], "reason": "护栏用例"}}),
        ("tools/call", {"name": "propose_accounting_changes",
                        "arguments": {"book_id": book.id,
                                      "idempotency_key": "guardrail-2",
                                      "operations": [], "reason": "护栏用例"}}),
        ("tools/call", {"name": "get_change_proposal",
                        "arguments": {"proposal_id": "not-a-real-proposal"}}),
    ]
    for i, (method, params) in enumerate(calls):
        mcp_post(client, token, method, params, request_id=i + 1)

    after = counts()
    assert after == before, f"MCP 调用前后业务表行数变了：{before} → {after}"


def test_MCP调用不写凭证(client, auth, admin_user, book, db, make_voucher):
    """更具体的一条：调用**明细类**工具后，凭证与分录的**内容**也不许变。

    上面那条比的是行数；这一条比的是**内容摘要**（张数、金额合计）。
    万一某条路径「删一张再插一张」（行数不变、内容变了），上面那条抓不住。
    """
    from tests.test_mcp_auth import issue, mcp_post

    make_voucher("2026-03-08",
                 dr=[("560207", "12800.00", "3月租金")],
                 cr=[("1002", "12800.00", "付租金")])
    token = issue(client, auth, admin_user.id)

    def snapshot() -> tuple:
        with SessionLocal() as s:
            rows = s.execute(
                select(Voucher.voucher_no, Voucher.status, Voucher.remark,
                       Voucher.period_id, Entry.subject_id, Entry.direction,
                       Entry.amount, Entry.summary)
                .join(Entry, Entry.voucher_id == Voucher.id)
                .where(Voucher.book_id == book.id)
                .order_by(Voucher.id, Entry.line_no)
            ).all()
            return tuple(tuple(r) for r in rows)

    before = snapshot()
    for i, (method, params) in enumerate([
        ("tools/call", {"name": "search_vouchers",
                        "arguments": {"book_id": book.id, "keyword": "租金"}}),
        ("tools/call", {"name": "latest_payment",
                        "arguments": {"book_id": book.id, "subject_keyword": "租金"}}),
        ("tools/call", {"name": "check_period_payments",
                        "arguments": {"book_id": book.id, "period_code": "2026-03",
                                      "subject_keyword": "租金"}}),
        ("tools/call", {"name": "ledger_balance",
                        "arguments": {"book_id": book.id, "period_code": "2026-03"}}),
    ]):
        mcp_post(client, token, method, params, request_id=i + 1)

    assert snapshot() == before, "MCP 调用改动了凭证或分录的内容"


# --------------------------------------------------------------------- ④ 结构

def test_MCP包不引用任何写路径():
    """MCP 包的**代码**里**不出现**任何业务写路径的函数名。

    这是结构层面的护栏：行为断言只能覆盖「已经写出来的调用」，这条覆盖
    「将来有人 import 了一个写函数进来」。

    **只看代码，不看字符串**（``_code_only``）：提案工具把
    ``create_voucher`` / ``update_voucher`` 当**动作取值**写进说明，那是
    给 agent 看的枚举值，不是写函数调用。
    """
    offenders = []
    for path in _mcp_source_files():
        code = _code_only(path.read_text(encoding="utf-8"))
        for symbol in FORBIDDEN_IMPORTS:
            if re.search(rf"\b{re.escape(symbol)}\b", code):
                offenders.append(f"{path.name} {symbol}")
    assert not offenders, f"MCP 包引用了业务写路径：{offenders}"


def test_提案工具只走提案领域层():
    """两个提案工具只调用 ``app.accounting.mcp_proposals``。

    **允许落库的只有一种**：提案元数据（``create_proposal`` / ``read_proposal``）。
    它们不改一张凭证 —— 业务写路径仍然一个都不许出现（见上一条）。
    """
    from app.mcp.tools import proposals

    code = _code_only(Path(proposals.__file__).read_text(encoding="utf-8"))
    assert "mcp_proposals" in code, "提案工具没有走提案领域层"
    assert "create_proposal" in code and "read_proposal" in code, (
        "提案工具应当只调用提案领域层的 create_proposal / read_proposal")


def test_MCP包不写业务表():
    """MCP 包里不出现对**业务表**的写操作。

    判据分两层：

    * ``app/mcp/tools/``（工具实现层）**一个写入动作都不许有** ——
      工具只读业务数据，没有任何理由往业务表里写；
    * 整个 ``app/mcp/`` 里**不许出现业务模型的构造**（``Voucher(`` /
      ``Entry(`` / ``Subject(`` / ``Period(``）。

    ``app/mcp/auth.py`` 里有一处 ``db.add(row)`` —— 那是**令牌行**
    （``McpToken``），属于令牌生命周期，不是业务数据；读取审计写
    ``audit_log`` 同理。这两处是被允许的写入，面板上的数字（凭证、分录、
    科目、期间）一个都不许动。
    """
    tool_files = [p for p in _mcp_source_files()
                  if p.parent.name == "tools" and p.name != "base.py"]

    offenders = []
    for path in tool_files:
        text = path.read_text(encoding="utf-8")
        for pattern in (r"\bdb\.add\(", r"\bbulk_save", r"\.delete\(",
                        r"\bVoucher\(", r"\bEntry\(", r"\bSubject\(", r"\bPeriod\("):
            for match in re.finditer(pattern, text):
                line_no = text[: match.start()].count("\n") + 1
                line = text.splitlines()[line_no - 1].strip()
                if line.startswith("#"):
                    continue
                offenders.append(f"{path.name}:{line_no} {pattern}")
    assert not offenders, f"MCP 工具层疑似写业务表：{offenders}"

    # 整个 MCP 包里不许构造业务模型（鉴权层写令牌行不算业务表）
    for path in _mcp_source_files():
        text = path.read_text(encoding="utf-8")
        for pattern in (r"\bVoucher\(", r"\bEntry\(", r"\bSubject\(", r"\bPeriod\("):
            for match in re.finditer(pattern, text):
                line_no = text[: match.start()].count("\n") + 1
                line = text.splitlines()[line_no - 1].strip()
                if line.startswith("#"):
                    continue
                offenders.append(f"{path.name}:{line_no} {pattern}")
    assert not offenders, f"MCP 包疑似构造业务模型：{offenders}"


def test_MCP包的写入只落在令牌与审计上():
    """MCP 包里的 ``db.add(`` 只允许出现在**令牌生命周期**上。

    读审计写 ``audit_log``、令牌签发写 ``mcp_token`` —— 这两处是允许的，
    除此之外的写入都要被这条钉住。
    """
    offenders = []
    for path in _mcp_source_files():
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"\bdb\.add\(", text):
            line_no = text[: match.start()].count("\n") + 1
            context = "\n".join(text.splitlines()[max(0, line_no - 12):line_no])
            if "McpToken(" not in context:
                offenders.append(f"{path.name}:{line_no}")
    assert not offenders, f"MCP 包里出现了非令牌行的写入：{offenders}"


# --------------------------------------------------------------------- 脱敏

def test_MCP错误信息不含库结构(client, auth, admin_user):
    """工具错误里**不出现**表名、列名、约束名。

    MCP 子应用是独立的一层 ASGI 栈，父应用的 ``DBAPIError`` 处理器**覆盖
    不到它** —— 所以脱敏必须由 MCP 自己保证（``app/mcp/errors.py``）。
    """
    from tests.test_mcp_auth import issue, mcp_post

    token = issue(client, auth, admin_user.id)

    # 故意给一堆会触发「查库失败 / 找不到」路径的入参。
    payloads = [
        ("tools/call", {"name": "list_periods", "arguments": {"book_id": 99999999}}),
        ("tools/call", {"name": "find_subjects",
                        "arguments": {"book_id": admin_user.id, "year": 9999}}),
        ("tools/call", {"name": "ledger_balance",
                        "arguments": {"book_id": admin_user.id,
                                      "period_code": "1900-01"}}),
        ("tools/call", {"name": "render_report",
                        "arguments": {"book_id": admin_user.id,
                                      "template_code": "不存在", "period_code": "1900-01"}}),
    ]

    forbidden = (
        "mcp_token", "sys_user", "sys_user_book", "report_template",
        "period_opening", "uq_", "fk_", "ck_", "trg_",
        "duplicate key", "violates", "not null", "null value",
        "relation ", "column ", "pg_catalog", "psycopg",
    )

    for i, (method, params) in enumerate(payloads):
        r = mcp_post(client, token, method, params, request_id=i + 1)
        text = r.text.lower()
        for word in forbidden:
            assert word not in text, (
                f"错误回包里出现了库结构片段 {word!r}：{r.text[:300]}")


def test_查询超时翻成可读提示而不是PG原文():
    """``statement_timeout`` 掐掉的查询 ⇒ ``query_timeout`` + 中文提示。

    计划 §5.3 的一格：「单次调用超时 ⇒ 库层 statement_timeout，超时转成
    可读错误」。PG 抛的是 ``57014``，原文是「canceling statement due to
    statement timeout」并带着具体时长 —— 那是 PG 的话（还泄了服务端配置），
    agent 该知道的是「太慢了，缩小区间再试」。
    """
    from app.mcp.errors import dbapi_to_mcp_error

    class _FakeOrig:
        sqlstate = "57014"

        class diag:  # noqa: N801 - 模拟 psycopg 的 diag
            message_primary = ("canceling statement due to statement timeout "
                               "with statement timeout of 15000ms")

    class _FakeDBAPI(Exception):
        orig = _FakeOrig()

    error = dbapi_to_mcp_error(_FakeDBAPI(), request_id="rid-1")
    assert error.code == "query_timeout", error.code
    assert "缩小查询区间" in error.message, error.message
    # PG 原文（含服务端配置时长）不许出去
    assert "canceling statement" not in error.message
    assert "15000ms" not in error.message


def test_约束违例按sqlstate分流且不泄库结构():
    """约束类 sqlstate 分成「我们写的中文」与「PG 自带的两套话」。

    判据与 ``main.py`` 相同：**文案里有没有汉字**。``db_init.sql`` 里
    ``RAISE EXCEPTION '已记账的凭证不允许删除'`` 是写给人看的提示；PG 自带的
    ``duplicate key value violates unique constraint "uq_..."`` 没有汉字 ——
    里面带的是**库结构**，不能回给 agent。
    """
    from app.mcp.errors import dbapi_to_mcp_error

    class _FakeOrig:
        def __init__(self, sqlstate, message):
            self.sqlstate = sqlstate
            self.diag = type("D", (), {"message_primary": message})()

    class _FakeDBAPI(Exception):
        def __init__(self, sqlstate, message):
            self.orig = _FakeOrig(sqlstate, message)

    # 我们自己写的中文护栏文案 ⇒ 原样回
    own = dbapi_to_mcp_error(
        _FakeDBAPI("23514", "已记账的凭证不允许删除"), request_id="r")
    assert own.code == "constraint_violation"
    assert "已记账的凭证不允许删除" in own.message

    # PG 自带的文案 ⇒ 换成脱敏替身
    pg = dbapi_to_mcp_error(
        _FakeDBAPI("23505", 'duplicate key value violates unique constraint "uq_x"'),
        request_id="r")
    assert pg.code == "constraint_violation"
    assert "uq_x" not in pg.message
    assert "violates" not in pg.message.lower()
    assert "unique" not in pg.message.lower()


def test_无权限时回的是403而不是500(client, auth, admin_user, book):
    """没有账套授权 ⇒ **结构化 403**，不是 500、不是栈。

    文案与 ``core/deps.py`` 的 ``_link_or_403`` **逐字一致** ——
    「没有该账套的访问权限」。同一件事在两个面上说两种话，是排查噩梦。
    """
    from tests.test_mcp_auth import issue, mcp_post

    # 给一个**没有**账套授权的用户签令牌
    staff = type(admin_user)(username="mcp_noauth", password_hash="x",
                             real_name="无授权用户", active=True, is_admin=False)
    with SessionLocal() as s:
        s.add(staff)
        s.commit()
        s.refresh(staff)
        staff_id = staff.id

    token = issue(client, auth, staff_id, name="无授权 agent")
    r = mcp_post(client, token, "tools/call",
                 {"name": "list_periods", "arguments": {"book_id": book.id}})
    assert "403" in r.text or "forbidden" in r.text
    assert "没有该账套的访问权限" in r.text
