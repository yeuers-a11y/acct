"""MCP v2 科目余额表工具：ledger_balance（与界面同源引擎，支持区间、逐期展开与多账套逐本对比）。"""
from decimal import Decimal
from typing import Annotated, Any, Iterable, Literal, Optional

from mcp.server.mcpserver import Context
from pydantic import Field
from sqlalchemy import any_, func, select

from app.accounting.years import subjects_of
from app.core.config import settings
from app.ledger.engine import LedgerEngine, display_side
from app.ledger.queries import balance_sheet_of_accounts, filter_balance_rows, subjects_for_periods
from app.mcp.caliber import (
    CATEGORY_CN,
    McpPeriodError,
    all_periods,
    build_subject_paths,
    build_subject_paths_from_loaded,
    check_enum,
    check_range,
    clamp_page,
    clamp_page_size,
    clause_matches_text,
    current_period,
    decompose_search_clauses,
    find_period_by_code,
    get_subject_catalogs,
    money_str,
    split_keywords,
    split_keywords_with_overflow,
)
from app.mcp.compress import columnar, compress_rows
from app.mcp.coverage import coverage_note, voucher_coverage
from app.mcp.errors import McpBadRequest, no_periods_error
from app.mcp.schemas import LedgerBalanceResult
from app.mcp.tools._detail_common import (
    MAX_PERIOD_EXPAND,
    _ZERO,
    _carry_forward_amounts,
    _codes_with_descendants,
    _cross_year_subject_error,
    _filtered_totals,
    _fold_amounts,
    _has_amount,
    _max_subjects,
    _money_view,
    _resolve_period,
    _signed_balance,
    _subject_map,
    _without_carry_forward,
)
from app.mcp.tools.base import (
    BookRef,
    BookRefs,
    DbId,
    FromPeriod,
    LooseText,
    Page,
    RequiredLooseText,
    add_readonly_tool,
    current_tool_context,
    envelope,
    mcp_tool,
    paging_block,
    resolve_book,
    resolve_books,
)
from app.models import Entry, Period as PeriodModel, Subject

Period = PeriodModel

_DESC_BALANCE = (
    "科目余额表（与界面同源实现），默认隐藏全 0 行（include_zero=true 看全表）。"
    "rows[] 每行的余额方向看 side（借/贷/平）；opening 为查询起始期的期初（=上一期期末），不是年初余额；"
    "本期列为 period_debit/period_credit，本年累计为 ytd_debit/ytd_credit。"
    "check 恒为全账簿末级试算合计（不受过滤影响）；本次过滤后的末级合计看顶层 filtered（勿把父科目行 included_in_totals=false 重复相加）。"
    "exclude_carry_forward 默认 false（含结转，与 query_ledger_detail prefix 模式相反）：损益类统计收入/费用或与利润表勾稽请显式传 true。"
    "支持 code_prefixes 批量查多前缀（如 ['1001','1002','1012']）、group_by_period=true 逐期展开（period_rows 带符号+side+entries）、"
    "books 跨多账套逐本查（须传共同 period，不做集团合计）。"
    "余额表为科目级口径；共户科目拆单户余额或查逐笔明细请改用 query_ledger_detail。"
)

def _period_entry_counts(db, book_id: int, window_periods,
                          subjects_by_year: dict) -> dict[tuple[str, str], int]:
    """窗口内每个 (期间, 科目) 的**真实分录条数**（含向父科目编码向上汇总）。

    **为什么不用净发生额判「零发生」。** 红字冲销可能让某期的借贷净额为零，
    但那期**是有分录的** —— 用 ``debit == 0 and credit == 0`` 判，会把它
    错标成「这期没有业务」。所以判据取真实条数。

    键是 **(期间编码, 科目编码)**：科目 id 是**年度专属**的（同一编码跨年是
    两个 id），用编码才跨年稳定。
    """
    if not window_periods:
        return {}
    by_id: dict[int, Subject] = {}
    for subs in subjects_by_year.values():
        for s in subs:
            by_id[int(s.id)] = s
    ords = [int(p.ord) for p in window_periods]
    stmt = (
        select(Entry.period_ord, Entry.subject_id, func.count(Entry.id))
        .where(
            Entry.book_id == book_id,
            Entry.period_ord == any_(ords),
        )
        .group_by(Entry.period_ord, Entry.subject_id)
    )
    period_by_ord = {int(p.ord): p.code for p in window_periods}
    out: dict[tuple[str, str], int] = {}
    for ord_, sid, n in db.execute(stmt).all():
        subj = by_id.get(int(sid))
        if subj is None:
            continue
        p_code = period_by_ord.get(int(ord_), "")
        count_n = int(n)
        cur: Optional[Subject] = subj
        seen_ids: set[int] = set()
        while cur is not None and int(cur.id) not in seen_ids:
            seen_ids.add(int(cur.id))
            out[(p_code, cur.code)] = out.get((p_code, cur.code), 0) + count_n
            cur = by_id.get(int(cur.parent_id)) if cur.parent_id is not None else None
    return out



@mcp_tool(name="ledger_balance", description=_DESC_BALANCE)
def ledger_balance(
    ctx: Context,
    book: BookRef,
    period: Annotated[Optional[str], Field(description="截止期间 YYYY-MM（不传取账套当前期）")] = None,
    from_period: FromPeriod = None,
    period_id: Annotated[Optional[DbId], Field(description="期间 id（与 period 二选一，id 优先）")] = None,
    subject_scope: Annotated[str, Field(
        description="科目范围：all/top/leaf（默认 all）",
        json_schema_extra={"enum": ["all", "top", "leaf"]},
    )] = "all",
    subject_ids: Annotated[Optional[list[DbId]], Field(
        max_length=settings.mcp_max_subjects,
        description=f"限定本年度科目 id 列表（最多 {settings.mcp_max_subjects} 个）",
    )] = None,
    keyword: Annotated[LooseText, Field(description="科目编码/全路径关键词（空格 AND）")] = None,
    code_prefix: Annotated[LooseText, Field(description="单个科目编码前缀（如 '1002'）")] = None,
    code_prefixes: Annotated[Optional[list[RequiredLooseText]], Field(description="多个编码前缀并集（如 ['1001','1002','1012']）")] = None,
    books: BookRefs = None,
    category: Annotated[Optional[str], Field(description="科目类别：ASSET/LIABILITY/EQUITY/COST/PROFIT 或中文")] = None,
    include_zero: Annotated[bool, Field(description="是否含全 0 科目行（默认 false）")] = False,
    exclude_carry_forward: Annotated[bool, Field(description="损益类剔除结转分录（默认 false；查收入/费用传 true）")] = False,
    group_by_period: Annotated[bool, Field(description="true=按期间展开 period_rows（最多 24 期，连续零发生期自动折叠）")] = False,
    page: Page = 1,
    page_size: Annotated[Optional[int], Field(
        description=f"每页行数；不传一次返回整张表（上限 {settings.mcp_max_page_size} 行）"
    )] = None,
) -> LedgerBalanceResult:
    tc = current_tool_context(ctx)
    resolved_book = resolve_book(tc, book)
    book_id = resolved_book.id
    period_code = period
    from_period_code = from_period
    db = tc.db

    notes: list[str] = []
    period = _resolve_period(db, book_id, period_code, period_id)
    if period is None:
        period = current_period(db, book_id)
        if period is None:
            raise no_periods_error()
        notes.append(f"未指定期间，取账套当前在记的那一期 {period.code}。")

    from_period_obj = None
    if from_period_code:
        if str(from_period_code).strip().lower() == 'earliest':
            all_p_early = all_periods(db, book_id)
            if all_p_early:
                from_period_obj = all_p_early[0]
                notes.append(f"from_period='earliest'：已自动定位到账套首期 {from_period_obj.code}。")
        else:
            from_period_obj = find_period_by_code(db, book_id, from_period_code)
        if from_period_obj is not None:
            check_range(from_period_obj, period)
    from_period = from_period_obj

    # **枚举参数要校验，不能让它落到「值错了就当 all」。**
    # 以前非法值被悄悄当成 all，调用方拿到一份多行的表还以为是自己要的。
    subject_scope = check_enum(subject_scope, ("all", "top", "leaf"), "subject_scope")

    # 「父科目行不计入合计、行之和 ≠ 合计」是静态口径，写在工具说明与
    # subject_scope 的入参说明里；默认档位（all）也要说的事不放进每次回包。
    if from_period is not None:
        notes.append(
            f"本次是**区间查询**（{from_period.code} ~ {period.code}）："
            f"期初取 {from_period.code} 那一期的期初余额，与单期查询同一口径；"
            f"本期借/贷列装的是**区间**发生额。")

    # 先校验入参（subject_ids / category），再执行余额引擎计算，避免无效请求白跑全表。
    book_periods = all_periods(db, book_id)
    requested_codes: Optional[set[str]] = None
    requested_ids = [int(value) for value in (subject_ids or []) if value is not None]
    win_start_ord = (from_period or period).ord
    scope_years = sorted({
        p.year for p in book_periods
        if win_start_ord <= p.ord <= period.ord
    })
    if len(requested_ids) > _max_subjects():
        raise McpBadRequest(
            f"这次传了 {len(requested_ids)} 个科目，超过单次上限 "
            f"{_max_subjects()} 个")
    want_category: Optional[str] = None
    if category is not None and str(category).strip():
        raw_cat = str(category).strip()
        cat_map = {
            "ASSET": "ASSET", "资产": "ASSET", "资产类": "ASSET",
            "LIABILITY": "LIABILITY", "负债": "LIABILITY", "负债类": "LIABILITY",
            "EQUITY": "EQUITY", "权益": "EQUITY", "权益类": "EQUITY", "所有者权益": "EQUITY",
            "COST": "COST", "成本": "COST", "成本类": "COST",
            "PROFIT": "PROFIT", "损益": "PROFIT", "损益类": "PROFIT",
        }
        want_category = cat_map.get(raw_cat.upper()) or cat_map.get(raw_cat)
        if not want_category:
            raise McpBadRequest(
                f"不支持的科目类别「{category}」；可用：ASSET/LIABILITY/EQUITY/COST/PROFIT 或中文名")
    clean_prefixes: list[str] = []
    if code_prefix and str(code_prefix).strip():
        clean_prefixes.append(str(code_prefix).strip())
    if code_prefixes is not None:
        if not code_prefixes:
            raise McpBadRequest("code_prefixes 不要传空数组；不按前缀过滤请省略该参数")
        for raw_p in code_prefixes:
            p_str = str(raw_p).strip()
            if p_str and p_str not in clean_prefixes:
                clean_prefixes.append(p_str)

    # 跨账套附加成员校验与预鉴权（支持 ID 或账套名，任一无权整次 403）
    extra_books: list[tuple[int, Any]] = []
    if books is not None:
        if not books:
            raise McpBadRequest("books 不要传空数组；查单账套请省略这个参数")
        resolved_extra = resolve_books(tc, books)
        dedup_extra = [b for b in resolved_extra if b.id != book_id]
        max_cross = max(1, int(getattr(settings, "mcp_max_cross_books", 20)))
        if len(dedup_extra) > max_cross:
            raise McpBadRequest(
                f"books 附加账套数 {len(dedup_extra)} 超过单次上限 {max_cross}；请分批查询")
        if dedup_extra:
            if period_id is not None:
                raise McpBadRequest("跨账套查余额不能传账套内 period_id，请改用共同的 period")
            if requested_ids:
                raise McpBadRequest("跨账套查余额不能传账套内 subject_ids，请改用 code_prefix / code_prefixes / keyword / category")
            if not period_code:
                raise McpBadRequest("跨账套查余额必须显式传入共同的 period（如 2026-06）")
            for b_obj in dedup_extra:
                extra_books.append((b_obj.id, b_obj))

    subjects = subjects_for_periods(
        db, book_id, [from_period, period] if from_period else [period])
    if requested_ids:
        chosen = _subject_map(db, requested_ids)
        for subject_id in requested_ids:
            subject = chosen.get(subject_id)
            if subject is None or subject.book_id != book_id:
                raise McpBadRequest(
                    f"科目 {subject_id} 不存在或不属于该账套；请先用 find_subjects 确认")
            if subject.year not in scope_years:
                raise _cross_year_subject_error(subject, scope_years)
        requested_codes = _codes_with_descendants(subjects, chosen.values())
        if len(requested_codes) > len(chosen):
            notes.append(
                f"传入的科目里有非末级科目，已连同其下级一起返回"
                f"（{len(chosen)} 个 → {len(requested_codes)} 个编码）；"
                "只要某一个编码那一行，请用 keyword 精确过滤编码。")

    from app.ledger.engine import LedgerEngine
    eng = LedgerEngine.for_ledger(db, book_id, True)
    rows, check = balance_sheet_of_accounts(
        db, book_id, subjects, period, True,
        from_period=from_period, eng=eng)
    rows = filter_balance_rows(rows, subject_scope)
    path_by_sid = build_subject_paths_from_loaded(subjects)
    kw_tokens = split_keywords(keyword)
    kw_clauses, _kw_decomposed = decompose_search_clauses(kw_tokens)

    def _keep_row(row: dict, path_map: dict[int, str]) -> bool:
        """这一行要不要留（科目过滤 + 编码前缀 + 类别 + 全路径关键字过滤）。"""
        if requested_codes and row["code"] not in requested_codes:
            return False
        if clean_prefixes and not any(str(row.get("code") or "").startswith(p) for p in clean_prefixes):
            return False
        if want_category and row.get("category") != want_category:
            return False
        if kw_clauses:
            code_str = str(row.get("code") or "")
            path_str = path_map.get(int(row["subject_id"]), str(row.get("name") or ""))
            hay = f"{code_str} {path_str}"
            if not all(clause_matches_text(hay, c) for c in kw_clauses):
                return False
        return True

    rows = [row for row in rows if _keep_row(row, path_by_sid)]

    window_first_ord = (from_period or period).ord
    period_ords = {p.ord for p in book_periods
                   if p.year == period.year}
    year_first_ord = min(period_ords) if period_ords else period.ord
    window_years = (
        {p.year for p in book_periods if window_first_ord <= p.ord <= period.ord}
        if group_by_period
        else {period.year}
    )
    cf_first_ord = min(
        [window_first_ord, year_first_ord]
        + [p.ord for p in book_periods if p.year in window_years]
    )
    # 仅在过滤结果里确实含损益类科目时才扫结转分录，查资产/负债/往来时省掉 LIKE 全扫。
    has_profit_rows = any(r.get("category") == "PROFIT" for r in rows)
    cf_subjects = (
        subjects_for_periods(db, book_id, [p for p in book_periods if p.year in window_years])
        if (has_profit_rows and group_by_period and len(window_years) > 1)
        else subjects
    )
    cf_amounts = (
        _carry_forward_amounts(
            db, book_id, cf_first_ord, period.ord,
            cf_subjects)
        if has_profit_rows else {}
    )
    cf_window = _fold_amounts(cf_amounts, window_first_ord, period.ord) if cf_amounts else {}
    cf_ytd = _fold_amounts(cf_amounts, year_first_ord, period.ord) if cf_amounts else {}

    adjusted: list[dict] = []
    for row in rows:
        debit, credit = cf_window.get(row["code"], (_ZERO, _ZERO))
        ytd_debit, ytd_credit = cf_ytd.get(row["code"], (_ZERO, _ZERO))
        is_profit = row.get("category") == "PROFIT"
        # **标记看「这一行的数里有没有结转」**：本期窗口有结转、或本年累计
        # 里有更早月份的结转，都算（9 月结转、11 月查：本期是 0，但 ytd 里
        # 仍带着 9 月那笔结转）。只判窗口会让 agent 把被污染的本年累计
        # 当干净数用。
        has_cf = bool(is_profit and (debit or credit or ytd_debit or ytd_credit))
        if exclude_carry_forward and has_cf:
            row = _without_carry_forward(
                row, debit, credit, ytd_debit, ytd_credit)
            # 剔掉之后这一行的数里**已经没有结转**了 —— 标记跟着变成 false，
            # 否则「这一行含结转」与「这一行已剔除结转」同时成立。
            row["contains_carry_forward"] = False
        else:
            row["contains_carry_forward"] = has_cf
        adjusted.append(row)
    rows = adjusted

    if exclude_carry_forward:
        notes.append(
            "已剔除结转：这些行不含结转，期末是**结转前**余额；"
            "check 合计仍是账簿口径（含结转），与行之和不再相等。")

    # **全 0 的科目行默认不返回。** 一个科目下 219 个末级、真正有数的一百来行
    # 里只有几十行非 0 —— 全给出来就是 9 页 0.00，把要看的那几行淹掉。
    # 过滤只作用在行上；total 与 check 合计按过滤后的全部科目算（合计不变）。
    zero_keys = ("opening", "period_debit", "period_credit",
                 "ytd_debit", "ytd_credit", "closing")
    matched_before_zero = len(rows)
    hidden_zero_rows: list[dict] = []
    if not include_zero:
        kept_rows: list[dict] = []
        for row in rows:
            if _has_amount(row, zero_keys):
                kept_rows.append(row)
            else:
                hidden_zero_rows.append(row)
        rows = kept_rows
    hidden_zero = matched_before_zero - len(rows)

    total = len(rows)
    # **过滤后的全部行（未分页）**：filtered_totals 要按这一份算，
    # 而不是当前页 —— 否则「本次查到的这些科目合计」会随翻页变数。
    filtered_rows = list(rows)
    current_page = clamp_page(page)
    # 不传页长时尽量一次返回完整余额表（仍受全局 200 行上限保护）；
    # 传了页长才显式分页。这样小表不改变原有形状，大表也不会无限膨胀。
    max_rows = max(1, int(settings.mcp_max_page_size))
    size = ((min(total, max_rows) if total else max_rows)
            if page_size is None else clamp_page_size(page_size))
    start = (current_page - 1) * size
    rows = rows[start:start + size]
    if hidden_zero:
        # 被省略的行要**点名**：只说「省略了 2 行」时，调用方分不清
        # 「这两个科目余额是 0」和「这两个科目根本没查到」。
        shown = "、".join(
            f"{r.get('code')} {r.get('name')}" for r in hidden_zero_rows[:10])
        more = f" 等 {hidden_zero} 行" if hidden_zero > 10 else ""
        notes.append(
            f"省略了 {hidden_zero} 行全为 0 的科目（合计仍覆盖全部末级科目）：{shown}{more}；"
            "要看它们请传 include_zero=true。")
    if requested_codes or keyword or total > size:
        notes.append(
            f"过滤后共 {total} 行余额，本次返回第 {current_page} 页的 "
            f"{len(rows)} 行（每页最多 {size} 行，"
            f"另有 {total - len(rows)} 行未返回）；试算合计仍覆盖全部末级科目。")

    numeric_out = False
    natural = {s.id: s for s in subjects}
    out_rows = []
    for row in rows:
        subject = natural.get(row["subject_id"])
        out_rows.append({
            "subject_id": row["subject_id"],
            "code": row["code"],
            "name": row["name"],
            # subject_code / subject_name 是 code / name 的别名：
            # 其它工具（分录、科目表）的主键字段名是 subject_code / subject_name，
            # 按那边命名取余额行会拿到 undefined。
            "subject_code": row["code"],
            "subject_name": row["name"],
            "path": path_by_sid.get(int(row["subject_id"]), row["name"]),
            "category": row["category"],
            "category_name": CATEGORY_CN.get(row["category"] or "",
                                            row["category"]),
            "direction": (subject.direction if subject is not None else None),
            # 期初/期末余额都是**绝对值**（引擎给的是绝对额 + 方向），
            # 方向分别放在 opening_side / side 里 —— 只给绝对值看不出
            # 「期初借方、期末贷方」这种翻转。
            "opening_side": row.get("opening_direction"),
            "opening": _money_view(row["opening"], numeric_out),
            "period_debit": _money_view(row["period_debit"], numeric_out),
            "period_credit": _money_view(row["period_credit"], numeric_out),
            "ytd_debit": _money_view(row["ytd_debit"], numeric_out),
            "ytd_credit": _money_view(row["ytd_credit"], numeric_out),
            "closing": _money_view(row["closing"], numeric_out),
            # 这一列就是 ``display_side`` 的结果（引擎按符号判定），
            # **不是** subject.direction 的反推 —— 早期版本按自然方向判，
            # 会把「短期借款 −1000」显示成「借 1000」。
            "side": row["direction"],
            # **这一行计不计入 check 合计**。合计恒按末级科目算（否则
            # 父级汇总行会重复计数），所以父科目行是 false ——
            # 「显示行之和 ≠ 合计」这件事必须显式可见，否则调用方
            # 手动加总会得到一个偏大的数，还以为账不平。
            "included_in_totals": bool(row.get("is_leaf")),
            "contains_carry_forward": bool(
                row.get("contains_carry_forward")),
        })

    out_check = {}
    for key, value in check.items():
        out_check[key] = (_money_view(value, numeric_out)
                          if isinstance(value, Decimal) else value)
    # **合计的口径必须写在合计自己身上。** 只在 notes 里说一句，调用方
    # 照样会把「全账簿末级科目合计」读成「本次查到的这些科目的合计」。
    out_check["scope"] = ("全部末级科目（不受本次任何过滤影响：category / "
                          "code_prefixes / subject_ids / keyword / include_zero）")
    # **「本次查到的这些科目合计」单独一块**：check 是全账簿口径（试算平衡
    # 恒按全部末级科目算，不随返回档位变），两件事不能混在一块里。
    filtered_block = _filtered_totals(filtered_rows, numeric_out)

    table = None
    returned_count = len(out_rows)

    # ----------------------------------------------------------------- 逐期
    #
    # **「这个科目每个月进出多少」不该要人按 12 次单期查询拼。**
    #
    # 数字**逐期**用同一份余额引擎算（``balance_sheet_of_accounts``），
    # 所以每一期都与「单独查那一期」逐字一致 —— 这里不另写一套聚合
    # （同一个口径有两份实现，就是「导出和页面显示对不上」的根子）。
    #
    # **区间要有界**：期数与行数都受闸门管住，否则一次展开几千行，
    # 返回体就把 agent 的上下文吃光了。
    period_rows: list[dict] = []
    period_total = 0
    if group_by_period:
        if from_period is not None:
            window_periods = [p for p in book_periods
                              if from_period.ord <= p.ord <= period.ord]
        else:
            # 没给 from_period_code：覆盖**该年度首期至本期**（一年 12 期）。
            window_periods = [p for p in book_periods
                              if p.year == period.year and p.ord <= period.ord]
        if len(window_periods) > MAX_PERIOD_EXPAND:
            fit_from = window_periods[-MAX_PERIOD_EXPAND].code
            raise McpBadRequest(
                f"group_by_period=true 要展开 {len(window_periods)} 期，"
                f"超过单次上限 {MAX_PERIOD_EXPAND} 期；"
                f"请用 from_period 缩小区间后重试（如 from_period='{fit_from}'）。",
                detail={"retry_with": [{
                    "arguments": {"from_period": fit_from, "period": period.code},
                    "why": f"只展开最近 {MAX_PERIOD_EXPAND} 期（{fit_from} ~ {period.code}）",
                }]})
        expected = total * len(window_periods)
        if expected > max_rows:
            # 给出两条**直接能跑通**的改法，而不是只说「缩小范围」让 agent 去猜：
            # 收窄起始期间到放得下的期数；或只看一级科目合计。
            retry: list[dict[str, Any]] = []
            fit_periods = max_rows // max(1, total)
            if 1 <= fit_periods < len(window_periods):
                fit_from = window_periods[-fit_periods].code
                retry.append({
                    "arguments": {"from_period": fit_from, "period": period.code},
                    "why": f"{total} 个科目 × 最近 {fit_periods} 期（{fit_from} ~ {period.code}）在上限内",
                })
            top_count = sum(
                1 for r in filtered_rows
                if (natural.get(r["subject_id"]) is not None
                    and natural[r["subject_id"]].level == 1))
            if subject_scope != "top" and 1 <= top_count < total:
                # 只看一级科目也可能放不下（一级科目本身就很多）：
                # 放不下全区间时连同起始期间一起收窄，保证建议本身能跑通。
                fit_top = max_rows // top_count
                if fit_top >= len(window_periods):
                    retry.append({
                        "arguments": {"subject_scope": "top"},
                        "why": f"只展开 {top_count} 个一级科目的逐期合计",
                    })
                elif fit_top >= 1:
                    top_from = window_periods[-fit_top].code
                    retry.append({
                        "arguments": {"subject_scope": "top", "from_period": top_from,
                                      "period": period.code},
                        "why": f"{top_count} 个一级科目 × 最近 {fit_top} 期的逐期合计",
                    })
            raise McpBadRequest(
                f"group_by_period=true 会展开 {expected} 行"
                f"（{len(window_periods)} 期 × {total} 个科目），"
                f"超过单次上限 {max_rows} 行；"
                "请用 subject_ids 或 keyword 缩小到具体科目，或收窄 from_period。",
                detail={"retry_with": retry} if retry else None)
        # **逐期行的 subject_id 必须是那一期所属年度的科目 id。**
        # 跨年区间里同一编码在两个年度是**两行、两套 id**；引擎按编码归并后
        # 给的是其中一张（通常止期那年的），拿它去查止期以前的分录会被
        # 「科目属于别的年度」挡下。逐期行按期自己的年度取。
        subject_by_year_code = {
            (s.year, s.code): s.id for s in subjects}
        # 每年首期的 ord（本年累计的起点，逐期算结转要用）
        first_ord_of_year: dict[int, int] = {}
        for p in book_periods:
            if p.year not in first_ord_of_year or p.ord < first_ord_of_year[p.year]:
                first_ord_of_year[p.year] = p.ord
        # 结转分录按科目归拢（逐期算「本年累计到这一期」的结转要用）
        cf_by_code: dict[str, list[tuple[int, Decimal, Decimal]]] = {}
        for (code, ord_), (d, c) in cf_amounts.items():
            cf_by_code.setdefault(code, []).append((ord_, d, c))
        for items in cf_by_code.values():
            items.sort()

        def _cf_ytd_upto(code: str, p: Period) -> tuple[Decimal, Decimal]:
            """本年度到这一期为止的结转发生额（借, 贷）。"""
            start = first_ord_of_year.get(p.year, p.ord)
            debit = credit = _ZERO
            for ord_, d, c in cf_by_code.get(code, ()):
                if start <= ord_ <= p.ord:
                    debit += d
                    credit += c
            return debit, credit

        # 按年度分组科目表并复用已预热的 eng：
        # 1) 修复跨年逐期时误把早一年科目传进后一年期间导致漏算期初的 Bug；
        # 2) 复用单一 LedgerEngine，避免循环最多 24 次重建引擎。
        subjects_by_year: dict[int, list[Subject]] = {}
        for s in subjects:
            subjects_by_year.setdefault(s.year, []).append(s)
        path_map_by_year: dict[int, dict[int, str]] = {}

        # 按年度缓存「满足本次过滤条件的科目子集」，避免逐期把整张 1,500+ 科目表传进
        # balance_sheet_of_accounts 反复拼行再丢弃（eng 已预热至止期，check 不会被使用）。
        filtered_subs_by_year: dict[int, list[Subject]] = {}

        def _keep_subject(s: Subject, path_map: dict[int, str]) -> bool:
            if subject_scope == "top" and s.level != 1:
                return False
            if subject_scope == "leaf" and not s.is_leaf:
                return False
            if requested_codes and s.code not in requested_codes:
                return False
            if clean_prefixes and not any((s.code or "").startswith(pref) for pref in clean_prefixes):
                return False
            if want_category and s.category != want_category:
                return False
            if kw_clauses:
                hay = f"{s.code or ''} {path_map.get(int(s.id), s.name or '')}"
                if not all(clause_matches_text(hay, c) for c in kw_clauses):
                    return False
            return True

        for p in window_periods:
            year_subs = subjects_by_year.get(p.year)
            if year_subs is None:
                year_subs = subjects_of(db, book_id, p.year)
                subjects_by_year[p.year] = year_subs
            year_path_map = path_map_by_year.get(p.year)
            if year_path_map is None:
                year_path_map = build_subject_paths_from_loaded(year_subs)
                path_map_by_year[p.year] = year_path_map
            target_subs = filtered_subs_by_year.get(p.year)
            if target_subs is None:
                target_subs = [s for s in year_subs if _keep_subject(s, year_path_map)]
                filtered_subs_by_year[p.year] = target_subs
            if not target_subs:
                continue
            prows, _ = balance_sheet_of_accounts(
                db, book_id, target_subs, p, True, eng=eng)
            for row in prows:
                debit, credit = cf_amounts.get(
                    (row["code"], p.ord), (_ZERO, _ZERO))
                ytd_debit, ytd_credit = _cf_ytd_upto(row["code"], p)
                is_profit = row.get("category") == "PROFIT"
                # 与主行同一判据：本期窗口或本年累计里有结转都算 ——
                # 逐期行的 closing 是累计值，会被更早月份的结转污染。
                contains_cf = bool(
                    is_profit and (debit or credit or ytd_debit or ytd_credit))
                if exclude_carry_forward and is_profit and (
                        debit or credit or ytd_debit or ytd_credit):
                    row = _without_carry_forward(
                        row, debit, credit, ytd_debit, ytd_credit)
                    contains_cf = False
                if not include_zero and not _has_amount(
                        row, ("opening", "period_debit", "period_credit",
                              "closing")):
                    continue
                p_sid = subject_by_year_code.get(
                    (p.year, row["code"]), row["subject_id"])
                period_rows.append({
                    "period_code": p.code,
                    "subject_id": p_sid,
                    "code": row["code"],
                    "name": row["name"],
                    "path": year_path_map.get(int(p_sid), row["name"]),
                    "category": row["category"],
                    "category_name": CATEGORY_CN.get(row["category"] or "",
                                                    row["category"]),
                    # **余额带符号（借正贷负）**：逐期看下来方向会变，
                    # 只给绝对值就看不出「3 月还是借方、4 月变贷方」。
                    "opening": _money_view(_signed_balance(
                        row["opening"], row.get("opening_direction")),
                        numeric_out),
                    "debit": _money_view(row["period_debit"], numeric_out),
                    "credit": _money_view(row["period_credit"], numeric_out),
                    "side": display_side(
                        None, _signed_balance(
                            row["closing"], row.get("direction")))[0],
                    "closing": _money_view(_signed_balance(
                        row["closing"], row.get("direction")), numeric_out),
                    "contains_carry_forward": contains_cf,
                })
        period_total = len(period_rows)
        # **每期每科目的真实分录条数**：零发生期要能分辨「没有分录」和
        # 「有发生额但净额为零」—— 红字冲销可能净额为零但有分录，
        # 所以判据是**真实条数**，不是净发生额。
        entry_counts = _period_entry_counts(
            db, book_id, window_periods, subjects_by_year)
        for row in period_rows:
            n = entry_counts.get((row["period_code"], row["code"]), 0)
            row["entries"] = n
            row["zero_activity"] = (n == 0)
        notes.append(
            f"group_by_period=true：period_rows 给出 {window_periods[0].code} ~ "
            f"{window_periods[-1].code} 里**每一期**的期初/借方/贷方/期末"
            "（余额带符号：借正贷负），每一期都与单独查那一期一致。"
            "**period_rows 里出现的每一期都是该期有数的**（include_zero=false 时，"
            "期初/借方/贷方/期末全为 0 的期不出现）；"
            "**挂着余额的科目（押金、应收应付等）零发生期照样出现** —— "
            "余额与上期相同，因为该期没有业务；用行上的 `entries`"
            "（该期该科目的分录条数，0 = 这期没分录）分辨；"
            "那不是「数据缺失」，也**不等于**「这期没记账」"
            "（期数够不够看 get_book_overview(include=['periods'])）。")
        if from_period is None:
            notes.append(
                f"未指定 from_period，本次逐期覆盖该年度首期至 "
                f"{period.code}。")

    # 期末余额依赖账套首期以来的全部发生额；coverage 覆盖首期至本期。
    window = [p for p in book_periods if p.ord <= period.ord]
    coverage = voucher_coverage(db, book_id, window)
    if window:
        notes.append(
            f"coverage 覆盖 {window[0].code} ~ {window[-1].code}"
            "（期末余额依赖首期以来的全部发生额，不只是本期）。")
    cov_note = coverage_note(coverage)
    if cov_note:
        notes.insert(0, cov_note)

    # ----------------------------------------------------------------- 跨账套附加成员
    extra_results: Optional[list[dict[str, Any]]] = None
    if extra_books:
        from app.mcp.caliber import McpPeriodError as _McpPeriodError

        extra_results = []
        notes.append(
            f"本次为跨账套余额查询（附加 {len(extra_books)} 本账，逐本独立放在 books[]）；"
            "**不给跨账套合计** —— 各账套科目表与覆盖度不同，不要直接相加。")
        for m_bid, m_book in extra_books:
            m_notes: list[str] = []
            try:
                m_period = find_period_by_code(db, m_bid, period_code)
                if from_period_code and str(from_period_code).strip().lower() == "earliest":
                    m_all_p = all_periods(db, m_bid)
                    if not m_all_p:
                        raise _McpPeriodError("该账套还没有任何会计期间")
                    m_from = m_all_p[0]
                    m_notes.append(f"from_period='earliest'：已自动定位到账套首期 {m_from.code}。")
                else:
                    m_from = find_period_by_code(db, m_bid, from_period_code) if from_period_code else None
                if m_from is not None:
                    check_range(m_from, m_period)
            except _McpPeriodError as exc:
                extra_results.append({
                    "book_id": m_bid, "book_name": m_book.name, "company_name": m_book.company_name,
                    "status": "NO_PERIOD", "period": period_code, "from_period": from_period_code,
                    "total": 0, "rows": [], "check": None, "coverage": None,
                    "notes": ["该账套缺少目标期间，余额为未知（不是 0）。"],
                    "error": {"code": "no_period", "message": exc.message},
                })
                continue

            m_subjects = subjects_for_periods(
                db, m_bid, [m_from, m_period] if m_from else [m_period])
            if not m_subjects:
                extra_results.append({
                    "book_id": m_bid, "book_name": m_book.name, "company_name": m_book.company_name,
                    "status": "NO_CHART", "period": m_period.code,
                    "from_period": m_from.code if m_from else None,
                    "total": 0, "rows": [], "check": None, "coverage": None,
                    "notes": ["该账套该年度还没有科目表，余额为未知（不是 0）。"],
                    "error": {"code": "no_chart", "message": f"该账套 {m_period.year} 年没有科目表"},
                })
                continue

            m_eng = LedgerEngine.for_ledger(db, m_bid, True)
            m_rows, m_check = balance_sheet_of_accounts(
                db, m_bid, m_subjects, m_period, True,
                from_period=m_from, eng=m_eng)
            m_path_map = build_subject_paths_from_loaded(m_subjects)
            m_rows = [r for r in filter_balance_rows(m_rows, subject_scope) if _keep_row(r, m_path_map)]

            m_periods = all_periods(db, m_bid)
            m_win_first = (m_from or m_period).ord
            m_yr_ords = {p.ord for p in m_periods if p.year == m_period.year}
            m_yr_first = min(m_yr_ords) if m_yr_ords else m_period.ord
            m_has_profit = any(r.get("category") == "PROFIT" for r in m_rows)
            m_cf = (
                _carry_forward_amounts(
                    db, m_bid, min(m_win_first, m_yr_first), m_period.ord,
                    m_subjects)
                if m_has_profit else {}
            )
            m_cf_win = _fold_amounts(m_cf, m_win_first, m_period.ord) if m_cf else {}
            m_cf_ytd = _fold_amounts(m_cf, m_yr_first, m_period.ord) if m_cf else {}
            m_adj: list[dict] = []
            for r in m_rows:
                d_cf, c_cf = m_cf_win.get(r["code"], (_ZERO, _ZERO))
                yd_cf, yc_cf = m_cf_ytd.get(r["code"], (_ZERO, _ZERO))
                has_cf = bool(r.get("category") == "PROFIT" and (d_cf or c_cf or yd_cf or yc_cf))
                if exclude_carry_forward and has_cf:
                    r = _without_carry_forward(r, d_cf, c_cf, yd_cf, yc_cf)
                    r["contains_carry_forward"] = False
                else:
                    r["contains_carry_forward"] = has_cf
                m_adj.append(r)
            if not include_zero:
                m_adj = [r for r in m_adj if _has_amount(r, zero_keys)]
            m_total = len(m_adj)
            m_nat = {s.id: s for s in m_subjects}
            m_out_rows = []
            for r in m_adj[:max_rows]:
                subj = m_nat.get(r["subject_id"])
                m_out_rows.append({
                    "subject_id": r["subject_id"],
                    "code": r["code"],
                    "name": r["name"],
                    "subject_code": r["code"],
                    "subject_name": r["name"],
                    "path": m_path_map.get(int(r["subject_id"]), r["name"]),
                    "category": r["category"],
                    "category_name": CATEGORY_CN.get(r["category"] or "", r["category"]),
                    "direction": (subj.direction if subj is not None else None),
                    "opening_side": r.get("opening_direction"),
                    "opening": _money_view(r["opening"], numeric_out),
                    "period_debit": _money_view(r["period_debit"], numeric_out),
                    "period_credit": _money_view(r["period_credit"], numeric_out),
                    "ytd_debit": _money_view(r["ytd_debit"], numeric_out),
                    "ytd_credit": _money_view(r["ytd_credit"], numeric_out),
                    "closing": _money_view(r["closing"], numeric_out),
                    "side": r["direction"],
                    "included_in_totals": bool(r.get("is_leaf")),
                    "contains_carry_forward": bool(r.get("contains_carry_forward")),
                })
            m_out_check = {
                k: (_money_view(v, numeric_out) if isinstance(v, Decimal) else v)
                for k, v in m_check.items()
            }
            m_out_check["scope"] = ("全部末级科目（不受本次任何过滤影响："
                                  "category / code_prefixes / subject_ids / keyword / "
                                  "include_zero）")
            if m_total > len(m_out_rows):
                m_notes.append(
                    f"books[] 里这本账的余额行只内联前 {len(m_out_rows)} 行"
                    f"（共 {m_total} 行；books[] 没有分页字段）。"
                    "要逐页取请按 book_id 单独查。")
            m_filtered = _filtered_totals(m_adj, numeric_out)
            m_cov_periods = [p for p in m_periods if p.ord <= m_period.ord]
            m_cov = voucher_coverage(db, m_bid, m_cov_periods)
            m_cov_note = coverage_note(m_cov)
            if m_cov_note:
                m_notes.append(m_cov_note)
            extra_results.append({
                "book_id": m_bid, "book_name": m_book.name, "company_name": m_book.company_name,
                "status": "OK", "period": m_period.code,
                "from_period": m_from.code if m_from else None,
                "total": m_total, "rows": m_out_rows, "check": m_out_check,
                "filtered": m_filtered,
                "coverage": m_cov, "notes": m_notes, "error": None,
            })

    # **含结转时，损益科目的期末余额是被冲平的。** 实测子代理差点把
    # 「收入科目 closing=0.00」读成「没有收入」—— 那是结转凭证把它冲掉了。
    cf_rows = [r for r in out_rows if r.get("contains_carry_forward")]
    if cf_rows and not exclude_carry_forward:
        notes.append(
            f"本次是**含结转**的账簿口径：有 {len(cf_rows)} 个损益科目的期末余额已被"
            "「期间损益结转」冲平（收入科目的 closing 常是 0.00）—— 那不是「没有收入」。"
            "看当月数用 period_debit / period_credit，看本年累计用 ytd_debit / ytd_credit；"
            "要剔除结转请传 exclude_carry_forward=true。")

    # 默认即最优解：主行直接走紧凑传输管道表（免冗余列式往返），逐期行遇零发生期自动折叠零发生段。
    rows_compressed = None
    period_rows_compressed = None
    if period_rows and any(r.get("zero_activity") for r in period_rows):
        period_rows_compressed = compress_rows(
            period_rows,
            mode="full",
            subject_key="subject_id",
            period_key="period_code",
            amount_keys=("debit", "credit"),
        )
        period_rows = []
    period_table = None

    return envelope(
        LedgerBalanceResult,
        caliber="ledger",
        notes=notes,
        book_id=book_id,
        year=period.year,
        carry_forward_excluded=exclude_carry_forward,
        period=period.code,
        from_period=(from_period.code if from_period is not None else None),
        total=total,
        page=current_page,
        page_size=size,
        paging=paging_block(
            page=current_page,
            requested=(page_size if page_size is not None else size),
            effective=size,
            returned=returned_count,
            total=total,
        ),
        rows=out_rows,
        check=out_check,
        filtered=filtered_block,
        totals_scope="leaf",
        coverage=coverage,
        group_by_period=group_by_period,
        period_rows=period_rows,
        period_total=period_total,
        table=table,
        books=extra_results,
        rows_compressed=rows_compressed,
        period_rows_compressed=period_rows_compressed,
        period_table=period_table,
    )



def register(server) -> None:
    add_readonly_tool(server, ledger_balance, name="ledger_balance", title="科目余额表")


__all__ = ["_DESC_BALANCE", "ledger_balance", "register"]
