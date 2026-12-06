"""MCP v2 场景化 Prompts（把高频口语财务提问固化为标准查账剧本）。

复用精炼后的 20 个 MCP v2 工具与统一参数语法（``book`` 支持 ID 或名称、统一 ``period`` /
``from_period`` / ``from_date`` / ``to_date``，并充分利用 ``get_book_overview``、
``query_ledger_detail``、``get_fund_line(side='both')`` 与 ``batch_query``）。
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
        "4. 定位到具体账套与科目/年度后，按需下钻 `query_ledger_detail(book=..., subject_code=..., from_period='earliest', keyword=..., include_counterparty=true)`、"
        "`search_vouchers(book=..., include_entries=true, entries_filter='match_only')` / `ledger_balance` / `get_fund_line` 核实细节；\n"
        "5. 用大白话先给业务结论，再列清楚涉及的账套、日期、凭证号与金额，"
        "严禁把跨账套金额直接相加以集团总额名义报出。"
    )


def cash_overview(period: str = "") -> str:
    """全账套货币资金与资金卡总览（「公司现在一共还有多少钱」）。"""
    period_hint = (
        f"指定期间 `{period}`"
        if period.strip()
        else "各账套当前在记期间（先用 `list_books(include_archived=false)` 确认活跃账套与共同最新期间）"
    )
    return (
        f"请帮我盘点所有活跃账套在 {period_hint} 的货币资金余额（库存现金 1001、银行存款 1002、其他货币资金 1012）。\n"
        "执行步骤：\n"
        "1. 先调 `list_books(include_archived=false)` 获取活跃账套清单；\n"
        "2. 若多本账覆盖同一期间，用 `ledger_balance(book=锚点, books=[其余活跃账套], "
        "period=共同期间, code_prefixes=['1001','1002','1012'], subject_scope='leaf')` 一次逐本拉出余额；"
        "缺共同期间的账套可用 `batch_query` 一次补查各自的当前期间；\n"
        "3. 按账套逐本列出各现金/银行账户余额与借贷方向；\n"
        "4. 如存在跨账套共享卡，提醒用户账面登记科目与银行侧不能直接相减，勿伪造未经定义的集团合计。"
    )


def check_payment(target: str, book_hint: str = "") -> str:
    """核实某项费用/某笔钱到底付出去没有（已付 / 仅计提 / 内部抵消 / 银行已付未入账）。"""
    scope_hint = f"（账套线索：{book_hint}）" if book_hint.strip() else "（未指定账套，先跨账套定位）"
    return (
        f"请帮我核实「{target}」{scope_hint}到底有没有真正付出去。\n"
        "执行步骤：\n"
        f"1. 先调用 `global_search(query={target!r}"
        + (f", book_keyword={book_hint!r}" if book_hint.strip() else "")
        + ")` 定位涉及的账套、年度、凭证与银行流水；\n"
        "2. 对命中的账套与年度，调用 `search_vouchers(book=..., any_keyword=..., include_entries=true, "
        "entries_filter='match_only', exclude_carry_forward=true)` 拿到完整分录；\n"
        "3. 严格按以下口径判断：\n"
        "   - 费用借方 + 对方为现金类（`counterparty_cash=true`，1001/1002/1012）⇒ 已付款（按整张凭证合计该科目）；\n"
        "   - 对方为负债类（如应付账款 2202）⇒ 仅计提未付；\n"
        "   - 对方为损益类（内部抵消）或权益类（结转本年利润）⇒ 只动账面不动钱，不是付款依据；\n"
        "   - 账上 0 凭证但 `bank_hits[]` 有对应支出流水 ⇒ 银行已划款但账上尚未入凭证；\n"
        "4. 用大白话先说清结论（付了/仅计提/银行已付未入账/未查到），再附日期、凭证号与金额。"
    )


def counterparty_balance(name: str = "") -> str:
    """查往来余额（谁欠我们钱 / 我们欠谁钱 / 某单位欠款明细）。"""
    if name.strip():
        return (
            f"请帮我查清楚与「{name}」有关的往来余额（应收/应付/其他应收/其他应付）。\n"
            "执行步骤：\n"
            f"1. 用 `batch_query` 一次并行调用 `find_subjects(keyword={name!r}, include_balance=true)` "
            f"与 `global_search(query={name!r}, scopes=['vouchers','bank','invoices'])`，同时拿到科目路径/余额与摘要 `touched_subjects[]` 线索；\n"
            "2. **防共户误判**：若命中科目是按铺位/房号/公共户建树的（同一末级科目可能混有新老租户或多名主体），**禁止直接把末级科目余额当单户余额**，"
            f"必须调用 `query_ledger_detail(book=..., subject_code=..., from_period='earliest', keyword={name!r}, include_counterparty=true)` "
            "核对全科目余额（`summary`）与该对象摘要小计（`filtered_summary` / `filtered_balance`）；\n"
            "3. 逐账套说明对方欠我们（资产类借方/负债类借方）还是我们欠对方（负债类贷方/资产类贷方），"
            "并注明余额对应的期间。"
        )
    return (
        "请帮我盘点各活跃账套当前的往来余额（应收账款 1122、其他应收款 1221、应付账款 2202、其他应付款 2241）。\n"
        "执行步骤：\n"
        "1. 先调 `list_books(include_archived=false)` 拿到全部活跃账套；\n"
        "2. 任选第一个活跃账套作为锚点 `book`，其余活跃账套放入 `books`，指定共同 `period`（如当前年月 `YYYY-MM`），"
        "调用 `ledger_balance(book=锚点, books=[其余...], period='YYYY-MM', "
        "code_prefixes=['1122','1221','2202','2241'], subject_scope='leaf')` 一次拉出各账套往来余额"
        "（各账套当前期间不同时改用 `batch_query` 逐本查询）；\n"
        "3. 按「别人欠我们（借方余额）」与「我们欠别人（贷方余额）」分账套按金额从大到小用大白话列出，注明期间，不做跨账套合计。"
    )


def boss_monthly_brief(book_hint: str = "", period: str = "") -> str:
    """老板一页经营简报（收入、费用、净利润、现金余额、结账进度）。"""
    target = f"账套「{book_hint}」" if book_hint.strip() else "当前主要活跃账套"
    period_str = f" {period} 期" if period.strip() else "当前在记期间"
    book_step = (
        f"1. 直接用 `get_book_overview(book={book_hint!r}, include=['context','periods'])` 一步锁定账套并获取当前年度、结账进度、待处理单据与自定义报表模板；\n"
        if book_hint.strip()
        else "1. 先调 `list_books(include_archived=false)` 确认目标账套，再调 `get_book_overview(book=..., include=['context','periods'])`；\n"
    )
    return (
        f"请为老板生成 {target} 在{period_str}的一页经营简报。\n"
        "执行步骤：\n"
        + book_step
        + "2. 用 `batch_query` 在单轮内一次拉齐：\n"
        "   - `income_expense_trend(book=..., year=...)`（全年收支变化与同比）；\n"
        "   - `render_report(book=..., ...)`（优先用 `builtin=false` 自定义模板 `template_id`，否则 `INCOME_SHEET` / `BALANCE_SHEET`；若触发质量闸报错请如实说明差额与原因，勿绕过）；\n"
        "   - `ledger_balance(book=..., code_prefixes=['1001','1002','1012'], subject_scope='leaf')`（货币资金余额）；\n"
        "3. 用老板听得懂的大白话分 4 块总结：核心经营结果（收入/费用/净额）、现金家底、结账进度、风险与待办。"
    )


def reconcile_bank(book_hint: str = "", period: str = "") -> str:
    """银行与账面双侧对账排查（普通账户与跨账套共享卡统一流程）。"""
    target = f"账套「{book_hint}」" if book_hint.strip() else "指定账套"
    period_str = f" {period} 月" if period.strip() else "指定月份"
    return (
        f"请帮我核对 {target} 在{period_str}的银行流水与账面记录。\n"
        "执行步骤：\n"
        "1. 先调用 `get_book_overview(book=..., include=['fund_sources','periods'])` 查看该账套全部 1002 银行账户与所属共享卡（拿到 `source_id` 与对账单覆盖截止日）；\n"
        "2. 对目标资金源调用 `get_fund_line(source=source_id, period='YYYY-MM', side='both')` 一次拿齐银行侧流水、账面侧分录与双侧原始汇总 `comparison`；\n"
        "3. 若为跨账套共享卡，再调 `get_shared_card_links(card_id=..., period='YYYY-MM')` 查看已确认的人工核对组；\n"
        "4. 严格遵守口径红线：银行与账面期末差额（`closing_diff_book_minus_bank`）仅作待查线索，不直接断定为错账；逐笔列出「银行有、账上未见关联」「账上有、银行未见流水」与异常线索，用大白话给出排查建议。"
    )


ALL_PROMPTS = (
    (locate_anything, "locate_anything", "模糊全库寻踪",
     "用户没说哪本账、哪一年或不知道在科目/凭证/流水/发票哪一边时，用 global_search 跨全库定位"),
    (cash_overview, "cash_overview", "全账套资金总览",
     "一次盘点全部活跃账套的现金、银行存款与其他货币资金余额"),
    (check_payment, "check_payment", "核实付款状态",
     "核实某项费用或某笔款项到底付出去没有（区分已付/计提/内部抵消/银行已付未入账）"),
    (counterparty_balance, "counterparty_balance", "往来欠款盘点",
     "查谁欠我们钱、我们欠谁钱，或查询特定往来单位跨账套的应收应付余额"),
    (boss_monthly_brief, "boss_monthly_brief", "老板经营简报",
     "一页看懂指定账套的收支趋势、利润与资产负债概况、货币资金余额与结账进度"),
    (reconcile_bank, "reconcile_bank", "银行账面双侧对账",
     "一站式拉取普通银行账户或共享卡的银行流水与账面分录双侧对照，定位未对账线索"),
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
    "reconcile_bank",
    "register",
]
