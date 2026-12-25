"""MCP 工具说明的**防漂移**测试。

**这一组守的是什么。**

工具说明是**唯一**稳定进模型上下文的东西 —— 服务端 instructions 有客户端会
丢（``app/mcp/tools/base.py`` 里记着已知会丢 instructions 的客户端），而工具
说明随 ``tools/list`` 一起走。所以它一旦被悄悄改短、被改写、被覆盖，**工具照常
工作、其它测试照常通过**，只有 agent 拿到的是残缺说明。表现出来不是报错，是
**说错话**：把「仅计提」当成「已付」、把单条分录金额当成整张凭证合计、把
「不搜科目名」当成能搜。

**真发生过一次。** 九个工具在注册时另传了一份短说明，把装饰器里写好的长说明
**静默覆盖**掉了 —— SDK 的规则是 ``description or fn.__doc__``（显式参数优先），
于是那九段长说明从未进过模型上下文，而当时没有任何一条测试发现。

所以这里用三道闸门把它钉住：

1. **非占位** —— 有效说明不能短到只剩一句功能罗列；
2. **同源** —— 对外说明必须与工具函数自身的 docstring 逐字一致（不许注册时另写）；
3. **口径在场** —— 几个最容易让 agent 说错话的口径点，必须出现在说明里。

外加两条：入参说明齐全、模板尾巴只挂一次。
"""
from __future__ import annotations

import asyncio

import pytest

from app.mcp.server import mcp_server
from app.mcp.tools import TOOL_MODULES, books
from app.mcp.tools.base import (AGENT_ANSWER_GUIDE, ANSWER_GUIDE_HOST,
                                ANSWER_GUIDE_SEP, add_readonly_tool)


#: MCP v2 工具清单（15 只读 + 6 写入 = 21 工具；与 ``test_mcp_guardrails.py`` 一致）。
EXPECTED_TOOLS = {
    "global_search",
    "list_books", "get_book_overview", "find_subjects", "search_vouchers",
    "ledger_balance", "query_ledger_detail",
    "get_fund_line", "get_shared_card_links",
    "income_expense_trend", "render_report", "get_report_design",
    "get_change_proposal", "read_artifact", "batch_query",
    "update_book_notes", "manage_shared_card_links", "manage_invoice_voucher_links",
    "modify_report", "propose_voucher_changes", "propose_accounting_changes",
}

#: 提案工具的说明里**必须出现**的几件事（方案 §5.1）：它没保存业务数据、
#: 结果不能说已记账、重试要用同一个幂等键。这几件丢了，agent 就会对用户
#: 说「已经记好账了」—— 那是这套功能最严重的一种错。
#:
#: 第二阶段的账务工具多两件：**免身份验证的动作直接执行**（不说清它，
#: agent 会把「已落库」说成「等你确认」，反过来也会把「已落库」说成
#: 「还没改」）；**要验证的动作才有审核链接**。
PROPOSAL_REQUIRED = {
    "propose_voucher_changes": ["尚未", "未锁定", "idempotency_key"],
    "propose_accounting_changes": ["直接执行", "requires_password",
                                    "idempotency_key", "review_url"],
    "get_change_proposal": ["未变", "idempotency_key", "executed_directly"],
}

#: 报表工具的说明里**必须出现**的几件事。这几件丢了，agent 就会说错话：
#:
#: 1. **改完直接落库、不需要二次审批** —— 不然 agent 会说「等你确认」，而
#:    业务数据其实已经变了；
#: 2. **改之前先读结构** —— 不然它会凭记忆写行号列号；
#: 3. **插删行列时公式引用会自动改写** —— 不然它会以为引用错位了；
#: 4. **不幂等** —— 不然它会重试同一批，真的改两次；
#: 5. **被牵走的引用按 0 / 收缩处理** —— 不然它会把「合计少了一块」当成没变。
REPORT_REQUIRED = {
    "get_report_design": ["结构", "structure_digest"],
    "modify_report": ["不需要二次审批", "get_report_design", "formulas_shifted",
                      "不幂等", "按 0 处理", "references_dropped"],
}

#: 发票关联凭证工具的说明里**必须出现**的几件事：当场落库不需要二次审批、
#: 不改凭证分录、系统生成/结转凭证不能关联、先核对金额/摘要。
INVOICE_LINK_REQUIRED = {
    "manage_invoice_voucher_links": [
        "不需要二次审批", "不改凭证分录", "source=INVOICE", "结转损益",
        "voucher_id", "不自动校验金额",
    ],
}

#: 有效说明的字数下限。
#:
#: **为什么是 60 而不是更严。** 现在最短的是 ``list_periods``（70 字）——
#: 那个工具本来就简单，一句话把「期间 code 形如 2026-01、带凭证数与结账状态」
#: 讲完就是完整的，不需要为了凑字数写废话。取 60 是为了留出余量：注册时那套
#: 短说明平均只有 15~30 字，一旦漂移回去会**远低于**这个下限。
MIN_EFFECTIVE_DESC = 60

#: 说明尾巴的分隔符。注册时用它把宿主工具「自己的说明」与「回答风格兜底」
#: 拼在一起；测试用它把前者切出来单独量。
_TAIL_SEP = ANSWER_GUIDE_SEP


def _effective(description: str) -> str:
    """切出工具自己的说明（去掉回答风格兜底尾巴）。"""
    return description.split(_TAIL_SEP)[0]


def _all_tools() -> list:
    """运行时拿到的工具清单 —— 与模型看到的完全同源。"""
    return asyncio.run(mcp_server.list_tools())


def _tool_functions() -> dict:
    """工具名 → 工具函数（``fn.__doc__`` 就是它对外的说明来源）。"""
    found: dict = {}
    for module in TOOL_MODULES:
        for attr in dir(module):
            obj = getattr(module, attr)
            name = getattr(obj, "__name__", "")
            if callable(obj) and name in EXPECTED_TOOLS:
                found[name] = obj
    return found


@pytest.fixture(scope="module")
def tools() -> list:
    return _all_tools()


# --------------------------------------------------------------------- 闸门一


def test_工具清单没缺没多(tools):
    assert {t.name for t in tools} == EXPECTED_TOOLS


def test_每个工具的说明都不是占位句(tools):
    """有效说明（去掉模板尾巴）不能短到只剩一句功能罗列。"""
    for t in tools:
        effective = _effective(t.description or "")
        assert len(effective) >= MIN_EFFECTIVE_DESC, (
            f"工具 {t.name} 的有效说明只有 {len(effective)} 字，像是占位句："
            f"{effective!r} —— 说明被别处覆盖掉了？"
        )


def test_说明尾巴整份清单只挂一次(tools):
    """「回答要求」整份 ``tools/list`` 里只出现一次，挂在宿主工具上。

    丢 ``instructions`` 的客户端靠它兜底 —— 工具清单整份进模型上下文，一份就
    够；每个工具各挂一份只是把同一段话重复 20 遍。
    """
    hosts = [t.name for t in tools if AGENT_ANSWER_GUIDE in (t.description or "")]
    assert hosts == [ANSWER_GUIDE_HOST], hosts
    host = next(t for t in tools if t.name == ANSWER_GUIDE_HOST)
    assert (host.description or "").count(_TAIL_SEP) == 1
    assert (host.description or "").endswith(AGENT_ANSWER_GUIDE), "说明尾巴不是当前版本的模板"
    assert "全部工具" in _TAIL_SEP, "引导语要讲明这段要求对所有工具都适用"
    for t in tools:
        if t.name != ANSWER_GUIDE_HOST:
            assert "回答要求" not in (t.description or ""), t.name


# --------------------------------------------------------------------- 闸门二


def test_对外说明与函数docstring同源(tools):
    """注册时不能另写一份说明 —— 那份会静默覆盖 docstring。

    SDK 取说明的规则是 ``description or fn.__doc__ or ""``（显式参数优先）。
    所以「注册处写了另一段」=「docstring 里那段永远看不到」。这里逐字比对。
    """
    functions = _tool_functions()
    assert set(functions) == EXPECTED_TOOLS, (
        f"没找齐工具函数：缺 {EXPECTED_TOOLS - set(functions)}"
    )
    from app.mcp.compact import rename_output_fields
    from app.mcp.pipeline import compact_enabled

    for t in tools:
        doc = functions[t.name].__doc__ or ""
        # 紧凑格式下 list_tools 会把出参字段名换成紧凑输出里的名字（与 notes 同一张表），
        # 这是出口的确定性改写，不是另写一份说明。
        if compact_enabled():
            doc = rename_output_fields(doc, t.name)
        assert _effective(t.description or "") == doc, (
            f"工具 {t.name} 的对外说明与函数 docstring 不一致 —— "
            f"对外：{_effective(t.description or '')[:60]!r}，"
            f"docstring：{doc[:60]!r}"
        )


def test_注册时另传说明会被拦下():
    """结构性堵死：注册时另写一份说明，**直接报错**，不许静默覆盖。"""

    class _StubServer:
        def __init__(self) -> None:
            self.calls: list = []

        def add_tool(self, fn, **kwargs) -> None:
            self.calls.append((fn, kwargs))

    stub = _StubServer()
    with pytest.raises(ValueError, match="docstring"):
        add_readonly_tool(
            stub, books.list_books, name="list_books", title="列出账套",
            description="一份另写的短说明",
        )
    assert stub.calls == [], "不一致的说明不该走到注册那一步"

    stub2 = _StubServer()
    add_readonly_tool(
        stub2, books.list_books, name="list_books", title="列出账套",
        description=books.list_books.__doc__,
    )
    assert len(stub2.calls) == 1
    assert stub2.calls[0][1]["description"].startswith(books.list_books.__doc__)


# --------------------------------------------------------------------- 闸门三


def test_最容易说错话的口径写进了说明(tools):
    """这些口径点丢了，agent 就会**说错**而不是报错。

    每条都对应一次真实可发生的错：把计提当付款、把科目名当能搜、把分录金额
    当凭证合计、把跨年科目 id 当同一个、把余额方向按自然方向反推。
    """
    from app.mcp.pipeline import compact_enabled

    descriptions = {t.name: _effective(t.description or "") for t in tools}

    required = {
        # 字段名按 agent 实际收到的格式钉（紧凑格式下 items[] → rows[]、
        # counterparty_cash → entries[].cash，见 compact._NOTE_FIELD_NAMES）。
        "search_vouchers": ["不搜科目名", "单条分录", "version",
                            "cash=true", "整张凭证",
                            "rows[]" if compact_enabled() else "items[]",
                            "凭证号", "paging"],
        "ledger_balance": ["符号", "query_ledger_detail", "结转"],
        "query_ledger_detail": ["search_vouchers", "相反", "paging"],
        "find_subjects": ["年度", "分页"],
        # 紧凑格式里这一列叫 year_closed（出参模型里是 year_fully_closed）。
        "list_books": ["year_closed" if compact_enabled() else "year_fully_closed",
                       "has_carry_forward"],
        "get_book_overview": ["1002", "get_fund_line"],
        "get_fund_line": ["BROKEN", "ignored_params"],
        "read_artifact": ["artifact_id", "分页"],
        "batch_query": ["只读"],
    }
    for tool_name, keywords in required.items():
        text = descriptions[tool_name]
        for keyword in keywords:
            assert keyword in text, (
                f"工具 {tool_name} 的说明里没有「{keyword}」—— "
                f"这个口径点丢了 agent 会说错话。当前说明：{text}"
            )


def test_提案工具的说明说清了没有保存业务与同键重试(tools):
    """提案工具的说明必须同时讲清三件事，少一件 agent 就会说错话。

    1. **还没有保存业务数据** —— 不然 agent 会对用户说「已经记好账了」；
    2. **确认后保存的是未记账凭证，不等于已记账** —— 不然会把它当成记账；
    3. **重试要用同一个幂等键** —— 换键重造会真的落两批。

    这三句是本方案安全性的一部分：**AI 说什么取决于它读到了什么**。
    """
    descriptions = {t.name: _effective(t.description or "") for t in tools}
    for tool_name, keywords in PROPOSAL_REQUIRED.items():
        text = descriptions[tool_name]
        for keyword in keywords:
            assert keyword in text, (
                f"提案工具 {tool_name} 的说明里没有「{keyword}」—— "
                f"agent 会把提案当成已保存的业务。当前说明：{text}")


def test_报表工具的说明说清了直接落库与先读结构(tools):
    """报表工具的说明必须讲清三件事，少一件 agent 就会说错话或改错表。

    1. **改完直接落库、不需要二次审批** —— 不然 agent 会说「等你确认」，
       而业务数据其实已经变了；
    2. **改之前先读结构** —— 不然它会凭记忆写行号列号；
    3. **插删行列时公式引用会自动改写** —— 不然它会以为引用错位了。
    """
    descriptions = {t.name: _effective(t.description or "") for t in tools}
    for tool_name, keywords in REPORT_REQUIRED.items():
        text = descriptions[tool_name]
        for keyword in keywords:
            assert keyword in text, (
                f"报表工具 {tool_name} 的说明里没有「{keyword}」—— "
                f"agent 会说错话或改错表。当前说明：{text}")


def test_发票关联凭证工具的说明说清了直接落库与边界(tools):
    """丢了这几句，agent 会说「等你确认」，或把系统生成凭证当成可关联对象。"""
    descriptions = {t.name: _effective(t.description or "") for t in tools}
    for tool_name, keywords in INVOICE_LINK_REQUIRED.items():
        text = descriptions[tool_name]
        for keyword in keywords:
            assert keyword in text, (
                f"工具 {tool_name} 的说明里没有「{keyword}」—— 当前说明：{text}")


def test_服务说明不再声称没有任何写能力(tools):
    """服务说明要按**真实能力**写。

    早先那句「没有任何写能力」不准确了 —— 提案工具确实会写一行提案。改到
    「能改业务数据」也不行：只有**免身份验证的动作**会直接落库，其余仍要
    本人复核密码确认。说明必须把**两种结局**分开讲，否则 agent 会把
    「已落库」说成「等你确认」，或反过来。
    """
    from app.mcp.server import INSTRUCTIONS

    assert "没有任何写能力" not in INSTRUCTIONS, (
        "服务说明还写着「没有任何写能力」，与新增的提案工具矛盾")
    assert "改账：免验证的直接做，要验证的给人看" in INSTRUCTIONS
    assert "提案：能起草，不能执行" not in INSTRUCTIONS, (
        "服务说明还按「一律不能执行」讲，与免身份验证动作直接执行的规则矛盾")
    assert "未锁定状态" in INSTRUCTIONS
    assert "idempotency_key" in INSTRUCTIONS


def test_服务说明的重试口径不能教agent用死键硬试():
    """「同键重试」只对**网络不明**成立，对已失效的提案不成立。

    **曾经的矛盾。** 提案回执那一侧已经按「只有 PENDING 才劝同键」修过，
    服务说明却还写着「提案超时时用同一个 idempotency_key 重试」—— 实测同键
    重试一张过期提案，拿回的仍是那张 EXPIRED 的（can_confirm=false），照着
    说明重试一百次也回不到可确认状态。两条口径打架时，agent 会把一张死提案
    说成「稍后就能审核」。
    """
    from app.mcp.server import INSTRUCTIONS

    assert "换一把新键" in INSTRUCTIONS, "服务说明要讲清失效后必须换新键"
    assert "同键重试拿回的仍是那张死提案" in INSTRUCTIONS
    assert "提案超时时用同一个" not in INSTRUCTIONS, (
        "旧说法还在：过期提案同键重试拿回的是那张死提案，不是新的")


# --------------------------------------------------------------------- 入参

def test_每个入参都有说明(tools):
    """参数说明是 agent 组参数的依据，缺一个就少一个可选项。"""
    for t in tools:
        props = (t.input_schema or {}).get("properties", {})
        missing = [
            name for name, spec in props.items()
            if not (spec.get("description") or "").strip()
        ]
        assert not missing, f"工具 {t.name} 的入参 {missing} 没有说明"


def test_提案入参说明不能与实际语义相反(tools):
    """remark 的说明必须与**真正行为**一致，附单据张数则不该出现在入参里。

    **真错过一次**：入参说明写的是「remark 默认空串，attachments 默认 0」，
    而实际行为是「**不给就沿用原值**」（``ProposalOperationIn`` 里是
    ``Optional[str] = None``）。agent 照着说明做，就会在每张只改金额的提案里
    顺手传一个空 remark —— **原来的备注被悄悄抹掉**，而那是 AI 自己塞进去的，
    页面上只表现为「备注变了」。

    附单据张数不再由 AI 指定（审核页不展示它，小公司也不看）：说明里还留着它
    会诱导 agent 传一个页面上根本没有的值。
    """
    spec = next(t for t in tools if t.name == "propose_voucher_changes")
    props = (spec.input_schema or {}).get("properties", {})
    text = props.get("operations", {}).get("description", "")

    assert "沿用原值" in text, (
        "提案入参说明里没写「不给就沿用原值」—— agent 会以为不传就是清空。"
        f"当前说明：{text}")
    for wrong in ("默认空串", "默认 0", "attachments"):
        assert wrong not in text, (
            f"提案入参说明里还留着「{wrong}」—— 与实际行为相反，"
            f"agent 照着做会把原值抹掉或传一个页面不展示的字段。当前说明：{text}")


def test_金额入参说明不许再说不是数字(tools):
    """金额入参现在**字符串与数字都收** —— 说明不许再劝 agent 别传数字。

    **真错过一次**：说明写的是「amount 是两位小数的字符串（如 1200.00，
    不是数字）」，而客户端会把数字样字符串自动转成 JSON 数字 —— agent
    照说明写字符串，到服务端就是数字，被类型校验先一步拒掉，
    **任何金额都提不了提案**。
    """
    spec = next(t for t in tools if t.name == "propose_voucher_changes")
    props = (spec.input_schema or {}).get("properties", {})
    field_text = props.get("operations", {}).get("description", "")
    tool_text = spec.description or ""

    for text, where in ((tool_text, "工具说明"), (field_text, "入参说明")):
        assert "不是数字" not in text, (
            f"{where}里还写着「不是数字」—— 与实际行为相反：客户端会把"
            f"数字样字符串转成数字，只认字符串会让提案这条路全堵死。"
            f"当前说明：{text}")
        assert "两位小数" in text, f"{where}里没写「两位小数」：{text}"


# --------------------------------------------------------------------- 上限

def _max_items(tool, field: str):
    """JSON Schema 里那个入参的 ``maxItems``（没有就 None）。"""
    spec = (tool.input_schema or {}).get("properties", {}).get(field, {})
    return spec.get("maxItems")


def test_动作数量上限三处是同一个数(tools):
    """**说明里的数字、入参 schema 的上限、实现里的常量 —— 必须是同一个数。**

    这三个数各写一遍的时候，改上限就是一次静默漂移：schema 变成 30、说明还
    写着 50，agent 按说明一次报 50 条，收到的是「最多 30 个」的参数错误，而
    它没有任何办法提前知道。``modify_report`` 的说明现在直接从常量取；另外两
    个提案工具是静态文本（领域层要延迟导入，不在模块顶部取常量），所以这里
    把三处钉在一起。
    """
    from app.accounting import mcp_proposals
    from app.mcp.tools import proposals as proposal_tools, reports

    by_name = {t.name: t for t in tools}

    # 报表改动：常量 → schema
    assert _max_items(by_name["modify_report"], "operations") == reports.MAX_OPERATIONS
    assert f"最多 {reports.MAX_OPERATIONS} 个" in reports._DESC_MODIFY

    # 凭证提案：500 个动作、5000 条分录
    assert _max_items(by_name["propose_voucher_changes"], "operations") \
        == mcp_proposals.MAX_VOUCHER_OPERATIONS
    assert f"最多 {mcp_proposals.MAX_VOUCHER_OPERATIONS} 个" in proposal_tools._DESC_PROPOSE
    assert f"最多 {mcp_proposals.MAX_ENTRIES} 条" in proposal_tools._DESC_PROPOSE

    # 账务变更：20 个动作
    assert _max_items(by_name["propose_accounting_changes"], "operations") \
        == mcp_proposals.MAX_OPERATIONS
    assert f"最多 {mcp_proposals.MAX_OPERATIONS} 个" in proposal_tools._DESC_ACCOUNTING


def test_余额表分页说明与实际默认一致(tools):
    """**ledger_balance 不传 page_size 时返回整张表**，不是 50 行。

    它复用了通用的 ``PageSize`` 注解（写着「不传时按 50」），但实现里
    ``page_size is None`` 走的是「一次返回整张表、受全局行上限保护」。说明与
    行为相反的代价很具体：agent 会以为只拿到前 50 行，进而重复翻页或漏读。
    """
    spec = next(t for t in tools if t.name == "ledger_balance")
    props = (spec.input_schema or {}).get("properties", {})
    text = props.get("page_size", {}).get("description", "")
    assert "整张表" in text, text
    assert "不传时按 50" not in text, text


def test_全局查询发票图片说明不喊格式(tools):
    """global_search 的工具说明与服务说明不出现图片格式名，也不喊禁令。

    格式名与禁令式措辞（严禁/勿/转码/PNG/WebP）都会被模型当成硬规则复述给用户，
    反而每次都提醒一遍图片格式；这里正向锁住「不再出现格式与禁令措辞」。
    """
    from app.mcp.server import INSTRUCTIONS

    spec = next(t for t in tools if t.name == "global_search")
    desc = spec.description or ""
    assert "image_urls" in desc, desc
    assert "image_urls" in INSTRUCTIONS
    for text in (desc, INSTRUCTIONS):
        assert "转码" not in text, text
        assert "PNG" not in text, text
        assert "WebP" not in text, text

    # 格式处理只能是「条件式」的：用户明确提出打不开/不兼容才动手，
    # 不能写成无条件禁令 —— 无条件禁令会被模型复述给用户。
    img_rule = next(
        (ln for ln in INSTRUCTIONS.splitlines() if "image_urls" in ln and "格式" in ln),
        "",
    )
    assert img_rule, INSTRUCTIONS
    assert "用户" in img_rule and "才" in img_rule, img_rule
    assert "严禁" not in img_rule, img_rule

    # 同一条条件式规则也要在 global_search 自己的说明里：丢 initialize.instructions
    # 的客户端（如 Hermes）只看得到工具清单（2026-12-09 用户反馈 AI 仍自作主张转图）。
    desc_rule = next((s for s in desc.split("。") if "打不开" in s), "")
    assert "用户" in desc_rule and "才" in desc_rule, desc
    assert "严禁" not in desc_rule, desc_rule
