"""MCP 场景化 Prompts（把老板/非财务用户的常见模糊提问固化成标准查账剧本）。

不新增冗余工具，直接复用已有的 22 个原子工具，通过标准 MCP ``prompts/list`` 与
``prompts/get`` 让外部客户端（Claude Desktop / Cursor / Cherry Studio 等）一键调用。
"""
from __future__ import annotations

from mcp.server.mcpserver.prompts import Prompt


def locate_anything(query: str) -> str:
    """模糊全库寻踪：不知道哪本账、哪一年、藏在科目/凭证/流水还是发票里。"""
    return (
        f"请帮我全库查找与「{query}」有关的全部财务线索。\n"
        "执行步骤：\n"
        f"1. 第一步直接调用 `global_search(query={query!r})`，不要先盲目猜测账套；\n"
        "2. 结合 `book_hits[]`（逐账套×年度凭证分布）、`touched_subjects[]`（摘要/凭证命中的科目及完整路径 path 与 subject_id）、"
        "`subjects[]`、`vouchers[]`、`fund_sources[]`、`bank_hits[]` 和 `invoices[]` 判断核心落点；\n"
        "3. 如果结果为空且 `skipped_archived_count > 0`，补查一次 `include_archived=true`；\n"
        "4. 定位到具体 `book_id` 与科目/年度后，按需下钻 `get_account_ledger_line(from_period_code='earliest', keyword=..., include_counterparty=true)`、"
        "`search_vouchers(include_entries=true, entries_filter='match_only')` / `ledger_balance` / `get_fund_line` 核实细节；\n"
        "5. 用大白话先给业务结论，再列清楚涉及的账套、日期、凭证号、金额与未记账/未入账情况，"
        "严禁把跨账套金额直接相加以集团总额名义报出。"
    )


def cash_overview(period_code: str = "") -> str:
    """全账套货币资金与资金卡总览（「公司现在一共还有多少钱」）。"""
    period_hint = (
        f"指定期间 `{period_code}`"
        if period_code.strip()
        else "各账套当前在记期间（先用 `list_books(include_archived=false)` 确认活跃账套与共同最新期间）"
    )
    return (
        f"请帮我盘点所有活跃账套在 {period_hint} 的货币资金余额（库存现金 1001、银行存款 1002、其他货币资金 1012）。\n"
        "执行步骤：\n"
        "1. 先调 `list_books(include_archived=false)` 获取活跃账套清单；\n"
        "2. 若多本账覆盖同一期间，用 `ledger_balance(book_id=锚点, book_ids=[其余活跃账套], "
        "period_code=共同期间, code_prefixes=['1001','1002','1012'], subject_scope='leaf')` 一次逐本拉出余额；"
        "缺共同期间的账套单独补查其当前期间；\n"
        "3. 按账套逐本列出各现金/银行账户余额、借贷方向、以及是否含未记账凭证（看 `coverage`）；\n"
        "4. 如存在跨账套共享卡，提醒用户账面登记科目与银行侧不能直接相减，勿伪造未经定义的集团合计。"
    )


def check_payment(target: str, book_hint: str = "") -> str:
    """核实某项费用/某笔钱到底付出去没有（已付 / 仅计提 / 内部抵消 / 未记账 / 银行已付未入账）。"""
    scope_hint = f"（账套线索：{book_hint}）" if book_hint.strip() else "（未指定账套，先跨账套定位）"
    return (
        f"请帮我核实「{target}」{scope_hint}到底有没有真正付出去。\n"
        "执行步骤：\n"
        f"1. 先调用 `global_search(query={target!r}"
        + (f", book_keyword={book_hint!r}" if book_hint.strip() else "")
        + ")` 定位涉及的账套、年度、凭证与银行流水；\n"
        "2. 对命中的账套与年度，调用 `search_vouchers(any_keyword=..., include_entries=true, "
        "exclude_carry_forward=true)` 拿到完整分录；\n"
        "3. 严格按以下口径判断：\n"
        "   - 费用借方 + 对方为现金类（`counterparty_cash=true`，1001/1002/1012）⇒ 已付款（按整张凭证合计该科目）；\n"
        "   - 对方为负债类（如应付账款 2202）⇒ 仅计提未付；\n"
        "   - 对方为损益类（内部抵消）或权益类（结转本年利润）⇒ 只动账面不动钱，不是付款依据；\n"
        "   - 凭证 `status=UNPOSTED` ⇒ 有凭证但尚未记账，不能说成已入账付款；\n"
        "   - 账上 0 凭证但 `bank_hits[]` 有对应支出流水 ⇒ 银行已划款但账上尚未入凭证；\n"
        "4. 用大白话先说清结论（付了/仅计提/未记账/未查到），再附日期、凭证号与金额。"
    )


def counterparty_balance(name: str = "") -> str:
    """查往来余额（谁欠我们钱 / 我们欠谁钱 / 某单位欠款明细）。"""
    if name.strip():
        return (
            f"请帮我查清楚与「{name}」有关的往来余额（应收/应付/其他应收/其他应付）。\n"
            "执行步骤：\n"
            f"1. 先调用 `find_subjects(keyword={name!r}, include_balance=true)` 跨全部活跃账套一次查找含「{name}」的科目并带出完整路径 `path` 与最新期末余额；\n"
            f"2. 同时调用 `global_search(query={name!r}, scopes=['vouchers','bank','invoices'])` 查看 `touched_subjects[]`，检查是否有挂在铺位/房号/公共科目摘要里但没单独设个人科目的记录；\n"
            "3. **防共户误判**：若命中科目是按铺位/房号/公共户建树的（同一末级科目可能混有新老租户或多名主体），**禁止直接把末级科目余额当单户余额**，"
            f"必须调用 `get_account_ledger_line(book_id=..., subject_code=..., from_period_code='earliest', keyword={name!r}, include_counterparty=true)` "
            "核对全科目余额（`summary`）与该对象摘要小计（`filtered_summary` / `filtered_balance`；拆户默认省略全口径 `periods`，行数多时可加 `format='tsv'`）；\n"
            "4. 逐账套说明对方欠我们（资产类借方/负债类借方）还是我们欠对方（负债类贷方/资产类贷方），"
            "并注明余额对应的期间与是否含未记账凭证。"
        )
    return (
        "请帮我盘点各活跃账套当前的往来余额（应收账款 1122、其他应收款 1221、应付账款 2202、其他应付款 2241）。\n"
        "执行步骤：\n"
        "1. 先调 `list_books(include_archived=false)` 拿到全部活跃账套 id；\n"
        "2. 任选第一个活跃账套作为锚点 `book_id`，其余活跃账套放入 `book_ids`，并指定共同的 `period_code`（如当前年月 `YYYY-MM`），"
        "调用 `ledger_balance(book_id=锚点id, book_ids=[其余id...], period_code='YYYY-MM', "
        "code_prefixes=['1122','1221','2202','2241'], subject_scope='leaf')` 一次批量拉出各账套往来余额"
        "（若各账套当前期间不同或仅有一本账，可按各账套各自 `book_id` 单独调用 `ledger_balance(book_id, code_prefixes=['1122','1221','2202','2241'], subject_scope='leaf')`）；\n"
        "3. 按「别人欠我们（借方余额）」与「我们欠别人（贷方余额）」分账套按金额从大到小用大白话列出，注明期间与记账状态，不做跨账套合计。"
    )


def boss_monthly_brief(book_hint: str = "", period_code: str = "") -> str:
    """老板一页经营简报（收入、费用、净利润、现金余额、未记账/结账进度）。"""
    target = f"账套「{book_hint}」" if book_hint.strip() else "当前主要活跃账套"
    period_str = f" {period_code} 期" if period_code.strip() else "当前在记期间"
    return (
        f"请为老板生成 {target} 在{period_str}的一页经营简报。\n"
        "执行步骤：\n"
        + (f"1. 用 `list_books(keyword={book_hint!r}, include_archived=false)` 锁定目标账套 `book_id`；\n"
           if book_hint.strip() else "1. 用 `list_books(include_archived=false)` 确认目标账套 `book_id`；\n")
        + "2. 调用 `accounting_context(book_id)` 了解当前在记年度、当前期间、最近结账期与自定义报表模板；\n"
        "3. 调用 `income_expense_trend(book_id, year=...)` 看全年各月收支变化与同比；\n"
        "4. 调用 `render_report(book_id, ...)`（优先用自定义模板 `template_id`，否则内置 `INCOME_SHEET` / `BALANCE_SHEET`），"
        "若触发质量闸报错请如实告知差额与原因，不要绕过；\n"
        "5. 调用 `ledger_balance(book_id, code_prefixes=['1001','1002','1012'], subject_scope='leaf')` 看货币资金余额；\n"
        "6. 用老板听得懂的大白话分 4 块总结：核心经营结果（收入/费用/净额）、现金家底、记账与结账进度（未记账提示）、风险与待办。"
    )


ALL_PROMPTS = (
    (locate_anything, "locate_anything", "模糊全库寻踪",
     "用户没说哪本账、哪一年或不知道在科目/凭证/流水/发票哪一边时，用 global_search 跨全库定位"),
    (cash_overview, "cash_overview", "全账套资金总览",
     "一次盘点全部活跃账套的现金、银行存款与其他货币资金余额"),
    (check_payment, "check_payment", "核实付款状态",
     "核实某项费用或某笔款项到底付出去没有（区分已付/计提/内部抵消/未记账/银行已付未入账）"),
    (counterparty_balance, "counterparty_balance", "往来欠款盘点",
     "查谁欠我们钱、我们欠谁钱，或查询特定往来单位跨账套的应收应付余额"),
    (boss_monthly_brief, "boss_monthly_brief", "老板经营简报",
     "一页看懂指定账套的收支趋势、利润与资产负债概况、货币资金余额与记账进度"),
)


def register(server) -> None:
    """把全部内置场景 Prompts 注册到 MCP 服务上（幂等）。"""
    if getattr(server, "_cwq_prompts_registered", False):
        return
    for fn, name, title, description in ALL_PROMPTS:
        server.add_prompt(
            Prompt.from_function(fn, name=name, title=title, description=description)
        )
    try:
        server._cwq_prompts_registered = True
    except AttributeError:  # pragma: no cover
        pass


__all__ = [
    "ALL_PROMPTS",
    "boss_monthly_brief",
    "cash_overview",
    "check_payment",
    "counterparty_balance",
    "locate_anything",
    "register",
]
