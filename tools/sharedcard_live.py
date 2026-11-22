"""Shared-card live adapter; bundled into the signed plugin by the build tool.

Only calls the host's scoped public API. No SQL, network, files or host imports.
"""
from datetime import datetime, timezone
from uuid import uuid4

RECON_TABLE = "plugin_275b391c351a_recon"


def _recon_rows(ctx, card_id, books=None):
    """这张卡的核对记录 —— **跨账套一次读完**。

    核对组天然跨账套：一组可以含**好几本账**的凭证（2.2.0 起），组的行
    落在其中一本账里，但**读**要读全部账套（撤销要找到那一组、
    stale 判定要看到全部组）。
    """
    return _read_across(ctx, RECON_TABLE, books=books, where={"card_id": int(card_id)})


def _signed_balance(row):
    value = _decimal(row.get("balance"))
    if value is None:
        return None
    return -value if row.get("direction") in ("贷", "CREDIT") else value


def _entry_signature(entry):
    return {key: entry.get(key) for key in (
        "id", "book_id", "voucher_id", "voucher_no", "voucher_date", "period",
        "subject_code", "amount_cents", "direction", "summary", "voucher_status")}


def _bank_signature(tx):
    return {key: tx.get(key) for key in (
        "id", "card_id", "tx_date", "tx_time", "direction", "amount_cents", "balance_cents")}


def _group_books(group):
    """核对组落在哪几本账、各记多少 —— **一组可以跨账套**（1.5.0 起）。

    一段银行到账可以同时对应几本账的凭证（例：门店 A 的美团结算里含着
    门店 B 的刷单收入，账本各自记各的）。因此组里存 ``books``：
    ``[{"book_id": .., "amount_cents": ..}]``，按金额从大到小。

    **老记录从分录快照反推**：1.5.0 之前写下的组只有一个 ``book_id``，
    那时一条核对组只能落一本账，反推出来的就是那一本、全额，与当年
    写下的完全一致 —— 不迁移、不改写历史，读的时候补齐即可。
    """
    books = group.get("books")
    if isinstance(books, list) and books:
        return books
    totals = {}
    for entry in group.get("entry_snapshot") or []:
        if not isinstance(entry, dict):
            continue
        book_id, amount = entry.get("book_id"), entry.get("amount_cents")
        if type(book_id) is not int or type(amount) is not int:
            continue
        totals[book_id] = totals.get(book_id, 0) + amount
    return [{"book_id": book_id, "amount_cents": totals[book_id]}
            for book_id in sorted(totals, key=lambda item: (-totals[item], item))]


def _owner_label(tx, group, names):
    """归属账套 —— **进过核对组的行按组分账显示**，没进过的按归属证据。

    跨账套的组，一段到账同时落在几本账上：只报「落点那本账」，会把另一本账记
    进去的那一份说没看见。单账套的组（季付那一类：一笔付款对连续三个月的凭证）
    就报那一本。**没进核对组的行不动** —— 归属只由归属表或人工指定说了算。
    """
    if group:
        books = [item for item in _group_books(group) if isinstance(item, dict)]
        if len(books) > 1:
            parts = []
            for item in books:
                amount = item.get("amount_cents")
                parts.append("%s %s" % (
                    names.get(item.get("book_id"), {}).get("name", item.get("book_id")),
                    money(amount) if type(amount) is int else ""))
            return " + ".join(parts)
        if books:
            return names.get(books[0].get("book_id"), {}).get("name", "")
    return names.get(tx.get("owner_book_id"), {}).get("name", "")


def _group_view(group, active=True, stale=False):
    """核对组给页面的形状 —— 与工作台 ``groups`` 里的那一份同款。

    页面在「确认核对」之后**不再重拉整个工作台**（那份要 0.9 MB、
    一次往返一秒多），改用这一份直接打补丁；所以这里的字段必须
    和工作台里的完全一致，否则页面上的核对状态会和工作台对不上。
    """
    return {**group, "id": group["root_id"], "active": active, "stale": stale}


def _target_book_hint(payload):
    """从客户端送来的分录快照里取出「这次核对落在哪本账」的提示。

    **这是提示，不是依据**：真正判定靠服务器重算这些账套的分录 ——
    提示指向的账里找不到这些分录就一律 409，页面上选得到、服务器认不出
    的分录照样写不进去。

    快照缺失、或者快照本身指向好几本账（跨账套核对），就返回 ``None``：
    那就不缩小范围，按从前的方式把全部账套重算一遍（行为一模一样，
    只是慢一点）。
    """
    snapshot = payload.get("entry_snapshot")
    if not isinstance(snapshot, list) or not snapshot:
        return None
    books = {item.get("book_id") for item in snapshot if isinstance(item, dict)}
    books.discard(None)
    if len(books) != 1:
        return None
    book_id = books.pop()
    return book_id if type(book_id) is int else None


def _book_period_labels(ctx, visible_books, only_book=None):
    """各成员账套**自己有的会计期间**（月份标签）。

    **为什么不用银行流水的月份**：这张卡没有对账单就没有银行流水 —— 账面侧
    取的是**账上那一本**，它的区间由账上的会计期间决定，不是由银行原件决定。
    """
    labels = set()
    for book in visible_books:
        bid = book["id"]
        if only_book is not None and bid != only_book:
            continue
        try:
            periods = ctx.period_list(bid)
        except HTTPException:
            # 这本账读不了 —— 跳过它，别让整条线都读不出来。
            continue
        for period in periods or []:
            labels.add(_month_label(int(period.get("year") or 0),
                                    int(period.get("month") or 0)))
    return sorted(labels)


def _live_workspace(ctx, card_id, only_book=None, with_ledger=True, book_only=False):
    """取这张卡的工作台模型。

    ``only_book`` —— 只算**这一本账**的账面侧（明细账、余额锚点、分录匹配）。
    单账套的核对只需要这一本；跨账套核对不传，按全部账套算 ——
    传错范围会让「页面选得到的分录服务器认不出」。

    ``with_ledger=False`` —— 账面侧整段不算（只需要银行侧时用）。
    这时核对组的「来源已变化」判定只看银行侧 —— 账面侧没读，
    就没有「分录变没变」的依据，不能凭空说它变了。

    ``book_only=True`` —— **只读账面侧**（银行侧可以没有）。
    这张卡还没上传对账单时，账面那条线照样读得到：期间改由**各成员账套自己的
    会计期间**决定，银行侧空着。
    """
    card = _card(ctx, card_id)
    books = _books(ctx)
    members = [m for m in _members(ctx, card_id, books) if m.get("enabled", True)]
    book_ids = {m["book_id"] for m in members}
    # **先认这本账是不是成员**：不是成员时，没对账单的路会落进「期间算不出来」
    # 那句「先去登记账套与科目」—— 那是另一回事，会把人带偏。
    if only_book is not None and only_book not in book_ids:
        _fail("这本账不是这张卡的成员账套。")
    visible_books = [dict(b) for b in books if b["id"] in book_ids]
    # 对账单、归属、流水行：**跨账套各读一次**。从前是「按账套读一遍再合并」，
    # 读几次随账套数涨；这些表**总共只有一百多行**，读一百多遍同一批数据
    # （见 _read_across）。
    statements = _read_across(ctx, STMT_TABLE, books=books, where={"card_id": int(card_id)})
    allocations = _read_across(ctx, ALLOC_TABLE, books=books, where={"card_id": int(card_id)})
    rows = _stmt_rows_many(ctx, statements, books)
    labels = []
    if rows:
        days = sorted(_text(r.get("tx_date"))[:10] for r in rows if r.get("tx_date"))
        if not days:
            _fail("对账单没有可识别的银行日期，请在原始资料中校正解析。")
        lo = previous_month(days[0][:7])
        hi = days[-1][:7]
        lo_index = int(lo[:4]) * 12 + int(lo[5:]) - 1
        hi_index = int(hi[:4]) * 12 + int(hi[5:]) - 1
        labels = ["%04d-%02d" % (n // 12, n % 12 + 1) for n in range(lo_index, hi_index + 1)]
    elif book_only:
        # **没有对账单也要能读账面侧**：期间来自各成员账套自己的会计期间。
        labels = _book_period_labels(ctx, visible_books, only_book)
    if not labels:
        return {"empty": True, "card": {"id": card["id"], "name": card["name"]},
                "members": members, "books": visible_books, "imports": []}
    # 账簿覆盖哪些月份，由**这张卡的区间**决定：银行流水覆盖的区间（有对账单
    # 时），或各成员账套自己的会计期间（没有对账单时）—— 不由「哪几本账这一年
    # 有余额锚点」决定。否则「只算被选中那本账」的核对路径与「算全部账套」的
    # 工作台会给出不同的分录清单 —— 页面选得到的分录，服务器却认不出来。
    month_gate = sorted(set(labels) | {previous_month(labels[0])})
    entries, anchors, errors = [], [], []
    for book in visible_books:
        bid = book["id"]
        if not with_ledger or (only_book is not None and bid != only_book):
            continue
        try:
            periods = ctx.period_list(bid)
        except HTTPException as exc:
            # 这本账的期间表读不了（归档会话过期、没权限）—— 记下来并跳过，
            # 别让一本账的读错误把整条线都带走。
            errors.append({"book_id": bid, "error": _detail(exc)})
            continue
        by_month = {_month_label(int(p["year"]), int(p["month"])): p for p in periods}
        if periods:
            first = min(periods, key=lambda p: p["ord"])
            book.update(start_year=first["year"], start_month=first["month"])
        roots = sorted({m["subject_code"] for m in members if m["book_id"] == bid})
        roots = [code for code in roots if not any(code != other and code.startswith(other) for other in roots)]
        for year in sorted({int(m[:4]) for m in labels}):
            wanted = [label for label in labels if label.startswith(str(year)) and label in by_month]
            if not wanted:
                continue
            try:
                subjects = ctx.subject_read(bid, year)
                leaf_codes = [s["code"] for s in subjects if s.get("is_leaf") and any(s["code"].startswith(code) for code in roots)]
                if not leaf_codes:
                    errors.append({"book_id": bid, "year": year, "error": "登记范围没有可读的末级科目"})
                    continue
                result = ctx.detail_ledger_read(bid, leaf_codes, by_month[wanted[0]]["id"],
                                                by_month[wanted[-1]]["id"], include_unposted=True)
                leaf_anchors = []
                for subject in result.get("subjects", []):
                    if not subject.get("ok"):
                        errors.append({"book_id": bid, "year": year, "error": subject.get("error")})
                        continue
                    running = None
                    for index, row in enumerate(subject.get("rows", [])):
                        kind = row.get("kind")
                        if kind == "OPENING":
                            running = _signed_balance(row)
                        elif kind == "MONTH_TOTAL":
                            leaf_anchors.append({"book_id": bid, "subject_code": subject["code"],
                                "month": row["period"], "opening": _money(running),
                                "debit": _money(row.get("debit")), "credit": _money(row.get("credit")),
                                "closing": _money(_signed_balance(row)), "status": "OK"})
                            running = _signed_balance(row)
                        elif kind == "ENTRY":
                            debit, credit = _decimal(row.get("debit")), _decimal(row.get("credit"))
                            side = "DEBIT" if debit and not credit else "CREDIT" if credit and not debit else "UNKNOWN"
                            amount = debit if side == "DEBIT" else credit if side == "CREDIT" else None
                            entries.append({"id": -(len(entries) + 1), "book_id": bid,
                                "voucher_id": row.get("voucher_id"), "voucher_no": row.get("voucher_no") or "",
                                "voucher_date": row.get("voucher_date"), "voucher_status": row.get("status"),
                                "year": year, "month": int(row["period"][5:]), "period": row["period"],
                                "subject_code": row.get("subject_code"), "subject_name": row.get("subject_name"),
                                "summary": row.get("summary") or "", "direction": side, "amount": _money(amount),
                                "line_no": index, "reference_ok": False})
                for root in roots:
                    for month in wanted:
                        parts = [a for a in leaf_anchors if a["month"] == month and a["subject_code"].startswith(root)]
                        expected = [code for code in leaf_codes if code.startswith(root)]
                        if len(parts) != len(expected) or not parts or any(cents(a.get(k)) is None for a in parts for k in ("opening", "debit", "credit", "closing")):
                            continue
                        anchors.append({"book_id": bid, "subject_code": root, "month": month, "status": "OK",
                            **{k: money(sum(cents(a[k]) for a in parts)) for k in ("opening", "debit", "credit", "closing")}})
            except HTTPException as exc:
                errors.append({"book_id": bid, "year": year, "error": _detail(exc)})
        # Resolve actual Entry IDs through the host's existing read capability.
        # Buckets with indistinguishable voucher-side lines remain non-confirmable.
        local = [e for e in entries if e["book_id"] == bid and cents(e["amount"]) is not None and cents(e["amount"]) > 0]
        # 按 (凭证, 日期, 金额, 方向) 建一次索引：原来每个桶都要把整个 local
        # 重扫一遍（桶数 × 本账套分录数），大账套上是平方级 —— 本地实测
        # 5,000 条分录时这段就要 1.56s，改成查表后 0.002s。
        local_by_key = defaultdict(list)
        for e in local:
            local_by_key[(int(e["voucher_id"]), str(e["voucher_date"]),
                          cents(e["amount"]), e["direction"])].append(e)
        used_entry_ids = set()
        for start in range(0, len(local), 4000):
            batch = local[start:start + 4000]
            if not batch:
                continue
            matched = ctx.entry_match(bid, roots, [{"id": -e["id"], "seq": n, "tx_date": e["voucher_date"],
                "direction": "IN" if e["direction"] == "DEBIT" else "OUT", "amount": e["amount"]} for n, e in enumerate(batch)],
                date_from=min(e["voucher_date"] for e in batch), date_to=max(e["voucher_date"] for e in batch), primary_days=1, review_days=1)
            pools = defaultdict(list)
            input_map = {-e["id"]: e for e in batch}
            for pair in matched.get("pairs", []):
                if int(pair.get("days_diff") or 0) != 0:
                    continue
                side = input_map.get(pair["row_id"], {}).get("direction")
                key = (int(pair["voucher_id"]), str(pair["voucher_date"]), cents(pair["amount"]), side)
                pools[key].append(int(pair["entry_id"]))
            # 同额重复行（同一凭证、同一科目）在核对上没有区别，但**台账里是两条
            # 独立分录**。摘要不必相同——民宿调账常按对方单位写摘要。只要候选 ID
            # 数量与模型行数一致，就按行号顺序各发一个：一条都不许漏，否则整张凭证
            # 会退化成「无可信分录 ID」，调账行就永远连不上。
            buckets = defaultdict(list)
            for entry in batch:
                buckets[(int(entry["voucher_id"]), str(entry["voucher_date"]),
                         cents(entry["amount"]), entry["direction"])].append(entry)
            for key, group in buckets.items():
                same = local_by_key.get(key, [])
                if len(same) != len(group) or not same:
                    continue
                if len({e["subject_code"] for e in same}) != 1:
                    continue
                candidates = sorted({c for c in pools.get(key, []) if c not in used_entry_ids})
                if len(candidates) != len(group):
                    continue
                for entry, entry_id in zip(sorted(group, key=lambda e: e["line_no"]), candidates):
                    entry["id"] = entry_id
                    entry["reference_ok"] = True
                    used_entry_ids.add(entry_id)
    # Aggregate disjoint registered subject roots once per book. The view shows a
    # single book balance even when that card uses several leaf accounts there.
    combined, projection_members = [], []
    # 锚点按 (账套, 月份) 建索引：原来每个月 × 每本账都把整份锚点清单扫一遍。
    anchors_by_book_month = defaultdict(list)
    for anchor in anchors:
        anchors_by_book_month[(anchor["book_id"], anchor["month"])].append(anchor)
    for book in visible_books:
        bid = book["id"]
        roots = sorted({m["subject_code"] for m in members if m["book_id"] == bid})
        roots = [code for code in roots if not any(code != other and code.startswith(other) for other in roots)]
        projection_members.append({"book_id": bid, "card_id": int(card_id), "subject_code": "", "enabled": True})
        for month in labels:
            parts = anchors_by_book_month.get((bid, month), [])
            row = {"book_id": bid, "subject_code": "", "month": month, "status": "NO_PERIOD"}
            if len(parts) == len(roots) and parts:
                row.update(status="OK", **{k: money(sum(cents(a[k]) for a in parts)) for k in ("opening", "debit", "credit", "closing")})
            combined.append(row)
    snapshot = _jsonable({"cards": [card], "books": visible_books, "members": projection_members,
        "statements": statements, "rows": rows, "allocations": allocations, "entries": entries,
        "ledger_anchors": combined, "ledger_months": month_gate,
        "captured_at": datetime.now(timezone.utc).isoformat(), "source": "宿主实时账簿与银行原件"})
    model = build_model(snapshot, int(card_id), allow_empty_bank=bool(book_only))
    model["members"] = _jsonable(members)
    model["ledger"]["read_errors"] = errors
    if errors:
        model["ledger"]["summary"]["chain_ok"] = False
    records = _recon_rows(ctx, card_id, books)
    overrides = {}
    for row in sorted([r for r in records if r["kind"] == "OWNER"], key=lambda r: r["id"]):
        overrides[row["payload"]["tx_id"]] = row["payload"]
    for tx in model["transactions"]:
        chosen = overrides.get(tx["id"])
        if chosen:
            tx["ownership"] = "MANUAL"
            tx["owner_book_id"] = chosen["book_id"]
            tx["owner_override"] = chosen
    tx_map = {tx["id"]: tx for tx in model["transactions"]}
    entry_map = {e["id"]: e for e in model["entries"]}
    headers = {r["group_key"]: r for r in records if r["kind"] == "GROUP"}
    groups, history = [], []
    for row in records:
        if row["kind"] != "HISTORY":
            continue
        group = dict(row["payload"])
        group.update(id=group["root_id"], active=row["group_key"] in headers)
        group["books"] = _group_books(group)
        history.append(group)
        if not group["active"]:
            continue
        group_books = {item["book_id"] for item in group["books"] if isinstance(item, dict)}
        group_books.add(group["book_id"])
        valid = all(tx_map.get(t["id"]) and _bank_signature(tx_map[t["id"]]) == t
                    and tx_map[t["id"]].get("owner_book_id") in (None, *group_books)
                    and tx_map[t["id"]]["ownership"] != "CONFLICT" for t in group["bank_snapshot"]) \
            and (not with_ledger
                 or all(entry_map.get(e["id"]) and _entry_signature(entry_map[e["id"]]) == e
                        for e in group["entry_snapshot"]))
        group["stale"] = not valid
        groups.append(group)
    model.update(groups=groups, history=history,
        can_write_books=[b["id"] for b in books if b.get("can_write")], empty=False)
    model["summary"]["owner_conflicts"] = sum(t["ownership"] == "CONFLICT" for t in model["transactions"])
    return model


def _protect_statement_matches(ctx, stmt, books):
    raw_ids = {r["id"] for r in _stmt_rows(ctx, stmt["id"], books)}
    for record in _recon_rows(ctx, stmt["card_id"], books):
        if record["kind"] == "CLAIM" and record.get("bank_row_id") in raw_ids:
            _fail("这份原件仍有有效核对关系，请先在对账工作台撤销后再删除或重新解析。", 409)


def _delete_original(ctx, relative_path, book_id):
    """删除宿主 ``shared/`` 里这份对账单的原件（F43）。

    宿主只接受 ``shared/<uuid>.<ext>`` 这个形状并校验账套访问权；插件这边
    只把**自己台账里记着的路径**原样交回去，不拼路径、不收外部输入。
    老宿主没有 ``statement.delete`` 能力时保留文件（不静默删台账之外的东西），
    删除失败只记审计，不让已经完成的行处理回滚。
    """
    path = _text(relative_path)
    if not path.startswith("shared/"):
        return False
    try:
        ctx.statement.delete(path, book_id=int(book_id))
    except AttributeError:
        return False
    except HTTPException:
        ctx.audit_write("statement_original_cleanup_failed")
        return False
    return True


# --------------------------------------------------------------------------
# 2.4.0：给 AI 对账用的两条线与候选匹配
#
# **为什么要有这三段**（而不是让 AI 自己从工作台那份 0.9MB 的模型里刨）：
#
# 1. **工作台那份模型是给屏幕看的**：一次要读十几本账、拼出整个工作台，
#    返回近 1MB。agent 一次对话里翻这个，不是对账，是搬运。
# 2. **余额必须在整条线上算**：分页返回时若拿当前页从零滚，余额就是假的 ——
#    与页面那条线的口径也会分叉。
# 3. **口径只有一份**：这几段读的就是 :func:`build_model` 那份模型，页面与
#    agent 看到的是同一条线、同一个余额、同一个断点。
#
# 三段都是**只读**：不改归属、不落核对、不制证。
# --------------------------------------------------------------------------

#: 一页最多多少行。
#:
#: 为什么卡在 200：宿主那边 ``data.read`` 单次上限 500，而 agent 一次读太多
#: 反而读不完 —— 一页给够判断的量，剩下的靠翻页。
LINE_PAGE_MAX = 200

#: 一页的默认行数。
LINE_PAGE_DEFAULT = 50


def _page_slice(items, page, page_size):
    """切片并返回 ``(当前页, 每页数, 总数)``。

    **余额不在这里算** —— 余额由 :func:`build_model` 在**整条线**上算完，
    这里只切页。切页之后再滚余额就会得到一个假的余额。
    """
    size = max(1, min(int(page_size or LINE_PAGE_DEFAULT), LINE_PAGE_MAX))
    index = max(1, int(page or 1))
    total = len(items)
    begin = (index - 1) * size
    return items[begin:begin + size], index, size, total


def _reconciled_ids(model):
    """已被核对组占用的银行交易 id —— **只算有效的组**。

    撤销过的组不算：撤销之后那笔交易回到「待核对」，AI 也该这么看它。
    """
    ids = set()
    for group in model.get("groups") or []:
        if not group.get("active"):
            continue
        for item in group.get("bank") or []:
            ids.add(item)
    return ids


#: 资金线异常的可读说法。**kind 保持原样**（调用方按它分支），这里只补一句
#: 人话和定位字段 —— 给 MCP 组的 F47 用。
#:
#: kind 用**宿主权威词表**（``fundline._CHAIN_BREAK_KINDS`` /
#: ``_UNVERIFIABLE_KINDS``）：``balance_gap`` → BALANCE_GAP（断链），
#: ``ambiguous_order`` / ``account_conflict`` / ``incomplete_row`` →
#: AMBIGUOUS_ORDER / ACCOUNT_CONFLICT / INCOMPLETE_ROW（不可判定）。
#: 共享卡分支与普通账户分支必须给同一套口径，agent 才不会对同一类问题
#: 在一张卡上说「断链」、在另一张卡上说「正常」。
CHAIN_ISSUE_MESSAGES = {
    "balance_gap": "银行流水余额断开：上一笔余额 {previous_balance}，"
                   "这一笔之前应为 {next_before_balance}，差 {difference}",
    "incomplete_row": "这笔流水缺少足够的银行字段（流水号/时间/方向/金额/余额），"
                      "无法参与余额连续性校验",
    "ambiguous_order": "同一秒内有多笔流水，按余额无法唯一确定先后顺序",
    "account_conflict": "多行流水的银行标识相同，无法判定是否为同一笔",
}


def _chain_issue_view(issue, transactions, row_to_tx):
    """一条链异常 → 可读 message + 按实际可得的定位字段。

    契约（MCP 组 F47 按这个适配）：
      * ``kind`` 原样保留；
      * ``message`` 是中文人话；
      * ``transaction`` 是交易 id（``tx-N``），能定位时给出；
      * ``tx_date`` / ``month``（YYYY-MM）/ ``book_id`` 从对应交易上取，
        取不到就是空串 / None —— 不猜。
    其余原始字段（``previous_balance``、``rows``、``transactions`` …）一并保留。
    """
    view = dict(issue)
    kind = _text(issue.get("kind")) or "unknown"
    tx_id = _text(issue.get("transaction"))
    tx = transactions.get(tx_id)
    if tx is None:
        for candidate in issue.get("transactions") or []:
            if _text(candidate) in transactions:
                tx_id, tx = _text(candidate), transactions[_text(candidate)]
                break
    if tx is None:
        for row_id in issue.get("rows") or []:
            mapped = row_to_tx.get(int(row_id)) if isinstance(row_id, int) else None
            if mapped:
                tx_id, tx = mapped, transactions.get(mapped)
                break
    tx = tx or {}
    template = CHAIN_ISSUE_MESSAGES.get(kind)
    if template:
        message = template.format(
            previous_balance=_text(issue.get("previous_balance")) or "未知",
            next_before_balance=_text(issue.get("next_before_balance")) or "未知",
            difference=_text(issue.get("difference")) or "未知")
    else:
        message = "资金线存在一处未识别的异常（%s）" % kind
    view.update({
        "kind": kind,
        "message": message,
        "transaction": tx_id or None,
        "tx_date": _text(tx.get("tx_date")),
        "month": _text(tx.get("tx_date"))[:7],
        "book_id": tx.get("owner_book_id"),
    })
    return view


def _fund_line_view(model, *, month=None, page=1, page_size=LINE_PAGE_DEFAULT):
    """银行侧连续资金线（整卡合并去重后按银行时间排列的一条线）。

    **这是「银行说的」那一侧**：对账单原件解析出来的流水，多份文件重叠的
    同一笔交易**合并成一笔**（来源仍然保留），按银行时间排列，交易后余额
    保持原值。
    """
    transactions = list(model.get("transactions") or [])
    months = model.get("months") or []
    available = [_text(item.get("month")) for item in months]
    wanted = _text(month)
    if wanted:
        if wanted not in available:
            _fail("这张卡没有 %s 的银行流水（现有月份：%s）。"
                  % (wanted, "、".join(available) if available else "无"))
        transactions = [tx for tx in transactions
                        if _text(tx.get("tx_date"))[:7] == wanted]
    window, index, size, total = _page_slice(transactions, page, page_size)
    reconciled = _reconciled_ids(model)

    if wanted:
        summary = next((item for item in months if _text(item.get("month")) == wanted), {})
        totals = {"income": _money(summary.get("income")), "expense": _money(summary.get("expense")),
                  "opening": _money(summary.get("opening")), "closing": _money(summary.get("closing")),
                  "count": int(summary.get("count") or 0),
                  "raw_row_count": int(summary.get("count") or 0),
                  "statement_count": 0, "merged_source_count": 0}
    else:
        summary = model.get("summary") or {}
        totals = {"income": _money(summary.get("income")), "expense": _money(summary.get("expense")),
                  "opening": _money(summary.get("opening_inferred")), "closing": _money(summary.get("closing_observed")),
                  "count": int(summary.get("transactions") or 0),
                  "raw_row_count": int(summary.get("raw_rows") or 0),
                  "statement_count": int(summary.get("statements") or 0),
                  "merged_source_count": int(summary.get("reused_source_rows") or 0)}

    rows = []
    for tx in window:
        rows.append({
            "id": _text(tx.get("id")),
            "tx_date": _text(tx.get("tx_date")),
            "tx_time": _text(tx.get("tx_time")),
            "direction": _text(tx.get("direction")),
            "amount": _money(tx.get("amount")),
            "balance": _money(tx.get("balance")),
            # before_cents 是**分**，要用 money() 换算成元 —— 直接 _money 会大 100 倍
            "before_balance": money(tx.get("before_cents")),
            "counterparty": _text(tx.get("counterparty")),
            "summary": _text(tx.get("summary")),
            "purpose": _text(tx.get("purpose")),
            # 归属：MANUAL=人工指定 / PRESCREENED=按账上同额分录初筛 /
            # UNASSIGNED=还没归属 / CONFLICT=几本账都像，得人定。
            "ownership": _text(tx.get("ownership")),
            "owner_book_id": tx.get("owner_book_id"),
            "owner_name": _text(tx.get("owner_name")),
            "source_count": len(tx.get("sources") or []),
            "reconciled": _text(tx.get("id")) in reconciled,
        })

    transactions_by_id = {_text(tx.get("id")): tx for tx in model.get("transactions") or []}
    row_to_tx = {}
    for tx in model.get("transactions") or []:
        for source in tx.get("sources") or []:
            row_id = source.get("row_id")
            if isinstance(row_id, int):
                row_to_tx[row_id] = _text(tx.get("id"))
    issues = [_chain_issue_view(issue, transactions_by_id, row_to_tx)
              for issue in model.get("issues") or [] if isinstance(issue, dict)]
    card = model.get("card") or {}
    return {
        "card": {"id": card.get("id"), "name": _text(card.get("name")),
                 "bank_name": _text(card.get("bank_name")),
                 "account_no": _text(card.get("account_no")),
                 "currency": _text(card.get("currency")) or "CNY"},
        "members": [{"book_id": m.get("book_id"), "book_name": _text(m.get("book_name")),
                     "subject_code": _text(m.get("subject_code")),
                     "subject_name": _text(m.get("subject_name"))}
                    for m in (model.get("members") or [])],
        "scope": {"months": available, "month": wanted or None,
                  "from_date": _text((model.get("summary") or {}).get("first_date")),
                  "to_date": _text((model.get("summary") or {}).get("last_date"))},
        "totals": totals,
        "chain": {"ok": bool((model.get("summary") or {}).get("chain_ok")),
                  "issue_count": len(issues),
                  "issues": issues[:50]},
        "rows": rows,
        "page": index, "page_size": size, "total": total,
    }


def _ledger_line_view(model, *, book_id=None, month=None,
                      page=1, page_size=LINE_PAGE_DEFAULT):
    """账面侧资金线（各成员账套登记科目上的逐笔分录与逐期余额）。

    **这是「账上说的」那一侧**：宿主账簿引擎给出的期初、逐笔发生额与期末，
    加上每一笔之后该科目在本账的余额。

    **期初来自宿主，不从零滚**：某本账启用期间之前没有数据，它显示的是宿主
    给的**账套期初接入**（``bridges``），不是银行支出，也不是本卡的余额。
    """
    entries = list(model.get("entries") or [])
    ledger = model.get("ledger") or {}
    periods = ledger.get("months") or []
    wanted_book = int(book_id) if book_id else None
    wanted_month = _text(month)

    if wanted_book:
        members = [m for m in (model.get("members") or []) if int(m.get("book_id") or 0) == wanted_book]
        if not members:
            _fail("这本账不是这张卡的成员账套。")
    if wanted_month:
        available = [_text(item.get("month")) for item in periods]
        if wanted_month not in available:
            _fail("账面资金线没有 %s 这个期间（现有期间：%s）。"
                  % (wanted_month, "、".join(available) if available else "无"))
        entries = [entry for entry in entries if _text(entry.get("period")) == wanted_month]
    if wanted_book:
        entries = [entry for entry in entries if int(entry.get("book_id") or 0) == wanted_book]

    window, index, size, total = _page_slice(entries, page, page_size)
    reconciled = set()
    for group in model.get("groups") or []:
        if not group.get("active"):
            continue
        for item in group.get("entries") or []:
            reconciled.add(item)

    rows = []
    for entry in window:
        rows.append({
            "id": entry.get("id"),
            "book_id": entry.get("book_id"),
            "book_name": _text(entry.get("book_name")),
            "period": _text(entry.get("period")),
            "voucher_date": _text(entry.get("voucher_date")),
            "voucher_no": _text(entry.get("voucher_no")),
            # POSTED=已记账 / 其它=还没记账。**未记账的分录也在这条线上** ——
            # 账面就是账面，只是它还没定稿。
            "posted": _text(entry.get("voucher_status")) == "POSTED",
            "voucher_status": _text(entry.get("voucher_status")),
            "subject_code": _text(entry.get("subject_code")),
            "subject_name": _text(entry.get("subject_name")),
            "summary": _text(entry.get("summary")),
            "direction": _text(entry.get("direction")),
            "amount": _money(entry.get("amount")),
            # 本账余额（该科目在本账的滚动余额）与合计余额（各账套加总后的滚动余额）。
            # 两者都是**分**，统一走 money()（分 → 元）；以前这里用 _money()
            # 当元处理，金额被放大 100 倍。
            "book_balance": money(entry.get("book_balance_cents")),
            # 只看一本账时，「合计」就是这一本 —— 两者取同一个数（F75）。
            "aggregate_balance": money(entry.get("book_balance_cents") if wanted_book
                                       else entry.get("aggregate_balance_cents")),
            "reconciled": entry.get("id") in reconciled,
        })

    period_rows = []
    for item in periods:
        books = item.get("books") or []
        book_item = next((b for b in books
                          if int(b.get("book_id") or 0) == wanted_book), None) if wanted_book else None
        if wanted_book and book_item is None:
            continue
        if wanted_month and _text(item.get("month")) != wanted_month:
            continue
        if wanted_book:
            # F75：单账套视图的金额**已经算在这本账的 books 里**，而顶层四个
            # 金额只有在「全部成员账套都齐」时才填 —— 只查一本账时它们永远是
            # null。这里按该账套投影取值，合计口径也只按这一本算。
            opening = money(book_item.get("opening_cents"))
            debit = money(book_item.get("debit_cents"))
            credit = money(book_item.get("credit_cents"))
            closing = money(book_item.get("closing_cents"))
            complete = bool(book_item.get("valid"))
            coverage, expected = 1, 1
            missing = [wanted_book] if wanted_book in [int(b) for b in item.get("missing") or []] else []
            unopened = [wanted_book] if wanted_book in [int(b) for b in item.get("unopened") or []] else []
        else:
            opening = _money(item.get("opening"))
            debit = _money(item.get("debit"))
            credit = _money(item.get("credit"))
            closing = _money(item.get("closing"))
            complete = bool(item.get("complete"))
            coverage = int(item.get("coverage") or 0)
            expected = int(item.get("expected") or 0)
            missing = [int(b) for b in item.get("missing") or []]
            unopened = [int(b) for b in item.get("unopened") or []]
        period_rows.append({
            "month": _text(item.get("month")),
            "opening": opening,
            "debit": debit,
            "credit": credit,
            "closing": closing,
            "count": int(item.get("count") or 0),
            # complete=False = 这一期的合计**不完整**（有账套缺期初锚点或未启用）
            "complete": complete,
            "coverage": coverage,
            "expected": expected,
            "missing": missing,
            "unopened": unopened,
        })

    card = model.get("card") or {}
    summary = ledger.get("summary") or {}
    issues = list(ledger.get("issues") or [])
    issue_count = int(summary.get("issues") or 0)
    if wanted_book:
        # 单账套视图只报**这一本账**的链异常：别的账套缺锚点是合计口径的事，
        # 不该把「只看这一本」的结论判成断链（F75）。
        #
        # **合计类异常（没有 book_id）也必须排除**：它们说的是「各账套加总
        # 对不上」，不是这一本账的断点；把它算进来会出现
        # chain_ok=false + 一条跟本账无关的 issue（收口核验 D3）。
        issues = [issue for issue in issues
                  if issue.get("book_id") == wanted_book]
        complete_all = bool(period_rows) and all(row["complete"] for row in period_rows)
        summary = {
            "chain_ok": complete_all and not issues,
            "issue_count": len(issues),
            "opening": period_rows[0]["opening"] if period_rows else None,
            "closing": period_rows[-1]["closing"] if period_rows else None,
            "debit": money(sum(cents(row["debit"]) or 0 for row in period_rows)) if complete_all else None,
            "credit": money(sum(cents(row["credit"]) or 0 for row in period_rows)) if complete_all else None,
            "scope_opening": money(sum(int(b.get("amount_cents") or 0)
                                       for b in ledger.get("bridges") or []
                                       if int(b.get("book_id") or 0) == wanted_book)),
            "entry_count": int(summary.get("entry_count") or 0),
            "from_month": period_rows[0]["month"] if period_rows else None,
            "to_month": period_rows[-1]["month"] if period_rows else None,
        }
        issue_count = len(issues)
    return {
        "card": {"id": card.get("id"), "name": _text(card.get("name")),
                 "currency": _text(card.get("currency")) or "CNY"},
        # **银行侧有没有东西** —— 这张卡还没上传对账单时它是 False。
        # 不给这个标志，AI 会把「账面侧读到了」当成「两边对过了」。
        "bank_available": bool((model.get("summary") or {}).get("transactions")),
        "members": [{"book_id": m.get("book_id"), "book_name": _text(m.get("book_name")),
                     "subject_code": _text(m.get("subject_code")),
                     "subject_name": _text(m.get("subject_name"))}
                    for m in (model.get("members") or [])],
        "periods": period_rows,
        "bridges": ledger.get("bridges") or [],
        "summary": {"chain_ok": bool(summary.get("chain_ok")),
                    "issue_count": issue_count,
                    "opening": _money(summary.get("opening")),
                    "closing": _money(summary.get("closing")),
                    "debit": _money(summary.get("debit")),
                    "credit": _money(summary.get("credit")),
                    "scope_opening": _money(summary.get("scope_opening")),
                    "entry_count": int(summary.get("entry_count") or 0),
                    "from_month": _text(summary.get("from_month")),
                    "to_month": _text(summary.get("to_month"))},
        "issues": issues[:50],
        "read_errors": ledger.get("read_errors") or [],
        "rows": rows,
        "page": index, "page_size": size, "total": total,
    }


def _voucher_links_view(model, *, month=None, book_id=None, tx_id=None,
                        voucher_id=None, voucher_no=None, page=1,
                        page_size=LINE_PAGE_DEFAULT):
    """流水 ↔ 凭证的**关联**（只读）—— 一条有效的核对组就是一条关联。

    **一条关联可以连着好几笔流水、好几张凭证**（跨月容缺、跨账套核对都是
    常态）：所以这里按**组**给，不拆成「一笔配一张」—— 组里哪笔流水配哪张
    凭证本来就没有单说过，拆开就等于替人编一个一对一。

    **只给已经记下来的关联**（有效的人工核对组）：不给候选、不给推断 ——
    候选是结论，不是事实。

    两侧都以**组里存下的快照**为准：源文件重新解析之后交易可能已经不在
    资金线上了，但「当初连的是哪几笔」不能因此消失；还在的那一笔顺带补上
    摘要、对方户名、归属这些实时字段。``stale`` 是「这条关联的**来源**在
    建立之后变了」，不是「关联失效」。

    按**流水**查传 ``tx_id``，按**凭证**查传 ``voucher_id``（或 ``book_id`` +
    ``voucher_no``）；``month`` 按**流水月份**筛，``book_id`` 按**凭证在
    哪本账**筛。
    """
    names = _book_names(model.get("books") or [])
    tx_map = {_text(tx.get("id")): tx for tx in model.get("transactions") or []}

    def bank_rows(group):
        rows = []
        for item in group.get("bank_snapshot") or []:
            if not isinstance(item, dict):
                continue
            key = _text(item.get("id"))
            live = tx_map.get(key) or {}
            rows.append({
                "id": key,
                "tx_date": _text(item.get("tx_date")),
                "tx_time": _text(item.get("tx_time")),
                "direction": _text(item.get("direction")),
                "amount": money(item.get("amount_cents")),
                "balance": money(item.get("balance_cents")),
                "counterparty": _text(live.get("counterparty")),
                "summary": _text(live.get("summary")),
                "purpose": _text(live.get("purpose")),
                "ownership": _text(live.get("ownership")),
                "owner_book_id": live.get("owner_book_id"),
                "owner_name": _text(live.get("owner_name")),
            })
        return rows

    def voucher_rows(group):
        rows = []
        for item in group.get("entry_snapshot") or []:
            if not isinstance(item, dict):
                continue
            bid = item.get("book_id")
            rows.append({
                "entry_id": item.get("id"),
                "book_id": bid,
                "book_name": _text(names.get(bid, {}).get("name")),
                "voucher_id": item.get("voucher_id"),
                "voucher_no": _text(item.get("voucher_no")),
                "voucher_date": _text(item.get("voucher_date")),
                "period": _text(item.get("period")),
                "subject_code": _text(item.get("subject_code")),
                "summary": _text(item.get("summary")),
                "direction": _text(item.get("direction")),
                "amount": money(item.get("amount_cents")),
                "voucher_status": _text(item.get("voucher_status")),
            })
        return rows

    wanted_month = _text(month)
    wanted_book = int(book_id) if book_id is not None else None
    wanted_tx = _text(tx_id)
    wanted_voucher = int(voucher_id) if voucher_id is not None else None
    wanted_no = _text(voucher_no)

    picked = []
    for group in model.get("groups") or []:
        bank, vouchers = bank_rows(group), voucher_rows(group)
        if wanted_tx and not any(row["id"] == wanted_tx for row in bank):
            continue
        if wanted_month and not any(row["tx_date"][:7] == wanted_month for row in bank):
            continue
        if wanted_book is not None and not any(row["book_id"] == wanted_book
                                               for row in vouchers):
            continue
        if wanted_voucher is not None and not any(row["voucher_id"] == wanted_voucher
                                                  for row in vouchers):
            continue
        if wanted_no and not any(row["voucher_no"] == wanted_no for row in vouchers):
            continue
        picked.append((group, bank, vouchers))

    window, index, size, total = _page_slice(picked, page, page_size)
    links = []
    for group, bank, vouchers in window:
        links.append({
            "id": group.get("root_id"),
            "stale": bool(group.get("stale")),
            "direction": _text(group.get("direction")),
            "amount": money(group.get("amount_cents")),
            "voucher_amount": money(group.get("entry_amount_cents")),
            "difference": money(group.get("diff_cents")),
            "note": _text(group.get("note")),
            "created_at": _text(group.get("created_at")),
            "books": [{"book_id": item.get("book_id"),
                       "book_name": _text(names.get(item.get("book_id"), {}).get("name")),
                       "amount": money(item.get("amount_cents"))}
                      for item in group.get("books") or [] if isinstance(item, dict)],
            "bank": bank,
            "vouchers": vouchers,
        })

    def _voucher_key(vouchers):
        return {(_text(row["book_id"]), row["voucher_id"] if row["voucher_id"] is not None
                 else row["voucher_no"]) for row in vouchers}

    all_vouchers = set()
    for _group, _bank, vouchers in picked:
        all_vouchers |= _voucher_key(vouchers)
    return {
        "card": {"id": (model.get("card") or {}).get("id"),
                 "name": _text((model.get("card") or {}).get("name")),
                 "currency": _text((model.get("card") or {}).get("currency")) or "CNY"},
        # **银行侧有没有东西** —— 这张卡还没上传对账单时它是 False：
        # 那时没有任何流水可关联，AI 才分得清「没有关联」与「没有流水」。
        "bank_available": bool((model.get("summary") or {}).get("transactions")),
        "members": [{"book_id": m.get("book_id"), "book_name": _text(m.get("book_name")),
                     "subject_code": _text(m.get("subject_code")),
                     "subject_name": _text(m.get("subject_name"))}
                    for m in (model.get("members") or [])],
        # 计数是**全范围**的（不是这一页）：分页里的几个数回答不了
        # 「这张卡一共有多少条关联」。
        "counts": {"links": len(picked),
                   "bank_rows": sum(len(bank) for _g, bank, _v in picked),
                   "vouchers": len(all_vouchers),
                   "stale_links": sum(1 for group, _b, _v in picked if group.get("stale")),
                   "offset_links": sum(1 for _g, bank, _v in picked if not bank)},
        "links": links,
        "page": index, "page_size": size, "total": total,
    }


def register_workspace(registrar, ctx):
    def workspace(card_id: int):
        _require_caps()
        return _live_workspace(ctx, card_id)

    # ---------------------------------------------------------------- 两条线（只读）

    def fund_line(card_id: int, month: str = None, page: int = 1,
                  page_size: int = LINE_PAGE_DEFAULT):
        """银行侧连续资金线（只读）。

        **只读**：不改归属、不落核对、不制证。给 AI 对账用的就是这一段。

        ``month`` 用 ``2026-08`` 这样的月份；不传就是整条已导入的资金线。

        **账面侧不要在这里找** —— 账面侧是另一条线（``/ledger-line``），
        银行侧与账面侧**不能直接相减**：两边的期间范围与口径都不同。
        """
        _require_caps()
        model = _live_workspace(ctx, card_id, with_ledger=False)
        if model.get("empty"):
            _fail("这张卡还没有银行流水可读。")
        return _fund_line_view(model, month=month, page=page, page_size=page_size)

    def ledger_line(card_id: int, book_id: int = None, month: str = None,
                    page: int = 1, page_size: int = LINE_PAGE_DEFAULT):
        """账面侧资金线（只读）。

        ``book_id`` 不传就是**全部成员账套**（各账套的加总），传了就是只看
        那一本账。``month`` 用 ``2026-08`` 这样的期间。

        **期初来自宿主账簿引擎**，不从零滚 —— 某本账在启用期间之前没有数据，
        它显示的是宿主给的**账套期初接入**（``bridges``），不是银行支出。

        **没有对账单也读得到**：账面侧取的是**账上那一本**，与银行原件无关 ——
        没有对账单时，期间来自各成员账套自己的会计期间，银行侧空着。
        """
        _require_caps()
        model = _live_workspace(ctx, card_id, only_book=book_id, book_only=True)
        if model.get("empty"):
            if model.get("members"):
                # 账套登记了、期间却一本都读不到（归档会话过期、没权限）——
                # 话说准，别让人去重登记。
                _fail("这张卡的成员账套读不到会计期间（可能已归档或没有权限），"
                      "账面明细暂时读不出来。")
            _fail("这张卡还没有可读的账面明细 —— 先在「成员账套」里登记账套与科目。")
        return _ledger_line_view(model, book_id=book_id, month=month,
                                 page=page, page_size=page_size)

    def voucher_links(card_id: int, month: str = None, book_id: int = None,
                      tx_id: str = None, voucher_id: int = None,
                      voucher_no: str = None, page: int = 1,
                      page_size: int = LINE_PAGE_DEFAULT):
        """流水 ↔ 凭证的关联（只读）。

        **只给已经记下来的人工核对关系**（有效核对组）—— 不给候选、不给
        推断。一条关联可以连着好几笔流水与好几张凭证（一对多、多对多都
        是常态），所以按**组**给，不拆成一对一。

        两个方向都查得到：按流水传 ``tx_id``（从 ``/fund-line`` 的
        ``rows[].id`` 取），按凭证传 ``voucher_id`` 或 ``book_id`` +
        ``voucher_no``。``month`` 按**流水月份**筛，``book_id`` 按**凭证在
        哪本账**筛。

        **不改任何东西**：不落核对、不改归属、不制证。
        """
        _require_caps()
        model = _live_workspace(ctx, card_id)
        return _voucher_links_view(model, month=month, book_id=book_id,
                                   tx_id=tx_id, voucher_id=voucher_id,
                                   voucher_no=voucher_no, page=page,
                                   page_size=page_size)

    def candidates(card_id: int, tx_id: str = None, book_id: int = None,
                   month: str = None, page: int = 1,
                   page_size: int = LINE_PAGE_DEFAULT):
        """银行流水 ↔ 账面分录的候选匹配（只读）。

        **用的是宿主那把尺子**（``ctx.entry_match``）：金额相等 + 现金侧方向
        对应 + 日期窗口（主窗口 7 天 / 复核窗口 30 天）—— 与页面上「按金额
        初筛」**同一套判据、同一把尺子**。插件不自己写第二把。

        候选分两档，**与宿主那条线同一套说法**：

        * ``in_primary=true`` —— 日期差在主窗口内，宿主判它「已入账」，
          大体就是同一笔；
        * ``in_primary=false`` —— 金额对得上但日期差超了主窗口，**只是像**，
          得人判。

        **候选不是结论**：同一本账里有多笔同额候选、或同一笔分录被多笔流水
        争用时，候选清单会把它们都列出来 —— 争用由人定，不替人定。
        """
        _require_caps()
        if "entry_match" in _SOFT_MISSING:
            _fail("宿主还没有提供「按金额初筛」的能力（%s），请升级宿主后再用。"
                  % "、".join(_SOFT_MISSING), 503)
        model = _live_workspace(ctx, card_id)
        if model.get("empty"):
            _fail("这张卡还没有银行流水可读。")
        transactions = list(model.get("transactions") or [])
        wanted = _text(month)
        if wanted:
            transactions = [tx for tx in transactions
                            if _text(tx.get("tx_date"))[:7] == wanted]
        if _text(tx_id):
            transactions = [tx for tx in transactions
                            if _text(tx.get("id")) == _text(tx_id)]
            if not transactions:
                _fail("找不到这笔交易 —— 它可能已经因为来源变化被合并或移除。")
        if not transactions:
            _fail("这个范围内没有银行交易。")

        codes_by_book = {}
        for member in model.get("members") or []:
            bid = int(member.get("book_id") or 0)
            code = _text(member.get("subject_code"))
            if not code:
                continue
            codes_by_book.setdefault(bid, [])
            if code not in codes_by_book[bid]:
                codes_by_book[bid].append(code)
        names = {int(b.get("id") or 0): _text(b.get("name")) for b in model.get("books") or []}

        payload, tx_by_row = [], {}
        for index, tx in enumerate(transactions, 1):
            payload.append({"id": index, "seq": index,
                            "tx_date": _text(tx.get("tx_date")),
                            "amount": _money(tx.get("amount")),
                            "direction": _text(tx.get("direction"))})
            tx_by_row[index] = tx

        found = defaultdict(list)
        for bid, codes in codes_by_book.items():
            if book_id and bid != int(book_id):
                continue
            matched = ctx.entry_match(bid, codes, payload)
            for pair in (matched or {}).get("pairs") or []:
                tx = tx_by_row.get(int(pair.get("row_id") or 0))
                if not tx:
                    continue
                found[_text(tx.get("id"))].append({
                    "book_id": bid,
                    "book_name": names.get(bid, ""),
                    "entry_id": pair.get("entry_id"),
                    "voucher_id": pair.get("voucher_id"),
                    "voucher_no": _text(pair.get("voucher_no")),
                    "voucher_date": _text(pair.get("voucher_date")),
                    "amount": _money(pair.get("amount")),
                    "days_diff": int(pair.get("days_diff") or 0),
                    "in_primary": bool(pair.get("in_primary")),
                })

        window, index, size, total = _page_slice(transactions, page, page_size)
        reconciled = _reconciled_ids(model)
        rows = []
        for tx in window:
            items = found.get(_text(tx.get("id"))) or []
            items.sort(key=lambda item: (not item["in_primary"], item["days_diff"],
                                         item["book_id"], item["voucher_no"]))
            rows.append({
                "id": _text(tx.get("id")),
                "tx_date": _text(tx.get("tx_date")),
                "direction": _text(tx.get("direction")),
                "amount": _money(tx.get("amount")),
                "counterparty": _text(tx.get("counterparty")),
                "summary": _text(tx.get("summary")),
                "ownership": _text(tx.get("ownership")),
                "owner_book_id": tx.get("owner_book_id"),
                "reconciled": _text(tx.get("id")) in reconciled,
                "candidate_count": len(items),
                "candidates": items[:20],
            })
        # **全范围的计数**（不是这一页的）：「多少笔没配上候选」「多少笔被
        # 多笔候选争用」是整个范围的事 —— 分页里的那几个数回答不了
        # 「这张卡对得平不平」。
        with_candidate = sum(1 for tx in transactions if found.get(_text(tx.get("id"))))
        contested = sum(1 for tx in transactions
                        if len(found.get(_text(tx.get("id"))) or []) > 1)
        card = model.get("card") or {}
        return {
            "card": {"id": card.get("id"), "name": _text(card.get("name"))},
            "books": [{"book_id": b.get("id"), "name": _text(b.get("name"))}
                      for b in model.get("books") or []],
            "window": {"primary_days": PRIMARY_WINDOW_DAYS, "review_days": REVIEW_WINDOW_DAYS},
            "counts": {"total": len(transactions),
                       "with_candidate": with_candidate,
                       "without_candidate": len(transactions) - with_candidate,
                       "contested": contested},
            "rows": rows,
            "page": index, "page_size": size, "total": total,
        }

    def set_owner(card_id: int, payload: dict):
        # 指定归属只看银行侧（这笔交易归哪本账），账面侧整段不必算。
        model = _live_workspace(ctx, card_id, with_ledger=False)
        try:
            bid = int(payload.get("book_id") or 0)
        except (TypeError, ValueError):
            _fail("请选择有效的成员账套。")
        if bid not in model.get("can_write_books", []) or bid not in {m["book_id"] for m in model["members"]}:
            _fail("请选择有写权限的成员账套。", 403)
        tx = next((t for t in model["transactions"] if t["id"] == payload.get("tx_id")), None)
        if not tx:
            _fail("交易不存在或来源已改变，请刷新。", 409)
        if tx.get("has_legacy_voucher") or any(tx["id"] in g["bank"] for g in model["groups"]):
            _fail("这笔交易已有凭证或核对关系，请先核实并撤销关联。", 409)
        ctx.data.insert(RECON_TABLE, {"card_id": int(card_id), "kind": "OWNER", "group_key": str(uuid4()),
            "payload": {"tx_id": tx["id"], "book_id": bid, "prior": tx["allocation_evidence"]}}, book_id=bid)
        ctx.audit_write("sharedcard_owner_confirmed")
        return {"ok": True}

    def _confirm(card_id: int, payload: dict, model=None):
        """确认一条核对组。``model`` 已经读好就**复用它**，不再重建一遍工作台。

        **谁会复用**：``link``（MCP 建关联）先读一份工作台来取签名，再调这里 ——
        原来这里又重建一份，等于同一件事读两遍（那一条路由 2.4s 里有一半在
        重复读）。复用之后只读一遍。

        **复用之后「来源已变化」还灵不灵**：页面那条路（页面送自己的快照来）
        **完全没动** —— 仍然是服务器重读一遍、拿页面那份快照逐字段比。变的是
        MCP 那条路：它的快照本来就是服务器自己刚读出来的（MCP 只送 id），
        所以那份「两个时点比对」防的是**读与写之间那一秒里**数据变了 ——
        复用之后这个窗口没有了，代价是：如果真的在那一秒里有人改了凭证，
        这一组会照当时读到的那份写下去（写进去的快照与校验用的是同一份，
        所以组内自洽；之后它会被「来源已变化」那条标出来）。
        """
        # **一组可以跨账套**（1.5.0 起）：一段银行到账对应几本账的凭证时
        # （共享卡被多个账套共用），只要两侧合计相等就成立。
        #
        # 分录快照只当提示用（见 _target_book_hint）：只有单账套时才能拿它
        # 缩小明细账的读取范围；跨账套就按全部账套重算 —— 判定依据始终是
        # 服务器自己读回来的账，不是页面送来的快照。
        if model is None:
            model = _live_workspace(ctx, card_id, only_book=_target_book_hint(payload))
        if payload.get("group_id") is not None:
            return _top_up(card_id, payload, model)
        tx_map = {t["id"]: t for t in model.get("transactions", [])}
        entry_map = {e["id"]: e for e in model.get("entries", [])}
        tx_ids, entry_ids = payload.get("bank"), payload.get("entries")
        if not isinstance(tx_ids, list) or not isinstance(entry_ids, list) or not entry_ids \
                or len(tx_ids) + len(entry_ids) > 5000 \
                or any(not isinstance(k, str) for k in tx_ids) \
                or any(type(k) is not int for k in entry_ids) \
                or len(set(tx_ids)) != len(tx_ids) or len(set(entry_ids)) != len(entry_ids):
            _fail("请选择不重复的账面分录；银行交易可以留空做账面互抵。")
        bank = [tx_map.get(key) for key in tx_ids]
        entries = [entry_map.get(key) for key in entry_ids]
        if (tx_ids and not all(bank)) or not all(entries) or any(not e.get("reference_ok") for e in entries):
            _fail("来源已变化或无法取得唯一分录标识，请刷新后重选。", 409)
        shares = {}
        for entry in entries:
            book_id = entry["book_id"]
            shares[book_id] = shares.get(book_id, 0) + abs(entry["amount_cents"])
        if any(book_id not in model["can_write_books"] for book_id in shares):
            _fail("没有这本账的写权限。", 403)
        # 组的**落点**仍是一本账（表按账套分范围、占用行按账套级联），
        # 但落点不再是限制：多账套的组记在金额最大那本账上，
        # 各账套分到多少写在组的 ``books`` 里。
        bid = min(shares, key=lambda book_id: (-shares[book_id], book_id))
        if any(t["ownership"] == "CONFLICT" or t.get("has_legacy_voucher")
               or t.get("owner_book_id") not in (None, *shares) for t in bank):
            _fail("请先核实银行交易的归属冲突或既有凭证。", 409)
        if any(t["amount_cents"] is None or t["amount_cents"] <= 0 for t in bank + entries):
            _fail("核对金额必须明确且大于零。")
        if not tx_ids:
            # **账面互抵**（2.9.4 起）：有些调账分录一借一贷、本来就不经过
            # 银行（例如一本账少记、另一本多记，互相抵平）。不选流水的组
            # 必须自己平：借贷都有、合计相等；差额不给写，避免把未平账目
            # 混进来。
            debit = sum(e["amount_cents"] for e in entries if e["direction"] == "DEBIT")
            credit = sum(e["amount_cents"] for e in entries if e["direction"] == "CREDIT")
            if not debit or not credit or debit != credit:
                _fail("账面互抵要求借方合计等于贷方合计，且借贷两方都有分录。")
            amount, entry_amount, diff, direction = 0, debit + credit, 0, "OFFSET"
            note = _text(payload.get("note"))[:500] or "账面互抵：借方 %s，贷方 %s。" % (
                money(debit), money(credit))
        else:
            direction = bank[0]["direction"]
            if direction not in ("IN", "OUT") or any(t["direction"] != direction for t in bank):
                _fail("收入和支出必须分开核对，不能净额抵平。")
            # **分录侧按净额算**（2.9.6 起）：民宿调账常与真实付款同组 ——
            # 一笔付款 298 里银行只认领 177.60，剩下 120.40 由调账分录
            # （反向）抵掉。差额由净额算出，方向与收付相反就是选错了。
            main = "DEBIT" if direction == "IN" else "CREDIT"
            signed = sum(e["amount_cents"] * (1 if e["direction"] == main else -1) for e in entries)
            if signed < 0:
                _fail("所选分录净额与收付方向相反，请核对后再选。")
            amount = sum(t["amount_cents"] for t in bank)
            entry_amount = abs(signed)
            # **容缺对应**（2.9.0 起）：两侧合计可以不相等 —— 提前记账时流水下月
            # 才到、到账时凭证已按月度汇总记过，先把能对上的那一部分连起来，
            # 差额留在这里等后续月份补平。差额照样不许悄悄写进去：必须写原因。
            diff = amount - entry_amount
            note = _text(payload.get("note"))[:500]
            if diff and not note:
                _fail("两侧金额有差额，请写明容缺原因（例如流水次月才到）再确认。")
        if payload.get("bank_snapshot") != [_bank_signature(t) for t in bank] \
                or payload.get("entry_snapshot") != [_entry_signature(e) for e in entries]:
            _fail("所选数据在操作期间发生变化，请刷新核实后重选。", 409)
        # One statement inserts header, immutable evidence and every occupancy row.
        # Negative UUID-derived header IDs cannot collide with the positive sequence.
        key = str(uuid4())
        root_id = -int(key.replace("-", "")[:13], 16)
        group = {"root_id": root_id, "key": key, "book_id": bid,
            "books": [{"book_id": book_id, "amount_cents": shares[book_id]}
                      for book_id in sorted(shares, key=lambda item: (-shares[item], item))],
            "bank": tx_ids, "entries": entry_ids,
            "amount_cents": amount, "entry_amount_cents": entry_amount, "diff_cents": diff,
            "note": note, "direction": direction, "created_at": datetime.now(timezone.utc).isoformat(),
            "bank_snapshot": [_bank_signature(t) for t in bank], "entry_snapshot": [_entry_signature(e) for e in entries]}
        records = [{"id": root_id, "kind": "GROUP", "root_id": None, "bank_row_id": None, "entry_id": None, "payload": {}},
                   {"id": None, "kind": "HISTORY", "root_id": None, "bank_row_id": None, "entry_id": None, "payload": group}]
        # Explicit NULL id would bypass the default. Allocate every row ID from UUIDs.
        for tx in bank:
            for source in tx["sources"]:
                records.append({"id": None, "kind": "CLAIM", "root_id": root_id, "bank_row_id": source["row_id"], "entry_id": None, "payload": {}})
        for entry in entries:
            records.append({"id": None, "kind": "CLAIM", "root_id": root_id, "bank_row_id": None, "entry_id": entry["id"], "payload": {}})
        for record in records:
            if record["id"] is None:
                record["id"] = -int(uuid4().hex[:13], 16)
            record.update(card_id=int(card_id), group_key=key)
        try:
            ctx.data.insert_many(RECON_TABLE, records, book_id=bid)
        except HTTPException:
            _fail("所选银行交易或分录已被另一核对组占用；本次整组未写入，请刷新。", 409)
        ctx.audit_write("sharedcard_group_confirmed")
        # 把这一组原样交回页面：页面在确认之后**不再重拉整个工作台**
        # （那份 0.9 MB，一次往返一秒多），直接用这份打补丁。
        return {"id": root_id, "ok": True, "group": _group_view(group)}

    def confirm(card_id: int, payload: dict):
        """页面那条确认路径：页面送自己的快照来，服务器重读一遍再逐字段比。

        **签名不许改**（宿主按签名重建路由）：要复用工作台模型的是
        ``link``，走的是内部那个 ``_confirm``。
        """
        return _confirm(card_id, payload)

    def link(card_id: int, payload: dict):
        """MCP 建立关联：**快照由服务器自己取**，再走页面那条确认路径。

        页面送快照是为了防「页面上的旧数据」；MCP 没有那份旧数据 ——
        调用方给的就是当下的 id，服务器读回来就是当下的账。所以这里先读
        一次工作台，把两侧签名按读到的内容填好，剩下的校验（金额、方向、
        容缺原因、归属冲突、占用）一条不少地交给 ``_confirm``。

        **这一份工作台直接交给 ``_confirm``，不再重建一遍** —— 原来这里
        读完签名，紧接着确认那条路又把整个工作台重建一次（单账套也是
        读两遍）。复用之后那条路由少读一遍。
        """
        _require_caps()
        model = _live_workspace(ctx, card_id)
        tx_ids = payload.get("bank") or []
        entry_ids = payload.get("entries") or []
        if not isinstance(tx_ids, list) or not isinstance(entry_ids, list):
            _fail("bank 与 entries 都要是列表。")
        tx_map = {t["id"]: t for t in model.get("transactions") or []}
        entry_map = {e["id"]: e for e in model.get("entries") or []}
        bank = [tx_map.get(key) for key in tx_ids]
        entries = [entry_map.get(key) for key in entry_ids]
        if any(item is None for item in bank):
            _fail("所选银行交易不存在或来源已变化，请重新查询后再连。", 409)
        if any(item is None for item in entries):
            _fail("所选账面分录不存在或来源已变化，请重新查询后再连。", 409)
        return _confirm(card_id, {
            "bank": tx_ids, "entries": entry_ids,
            "note": payload.get("note"),
            "bank_snapshot": [_bank_signature(t) for t in bank],
            "entry_snapshot": [_entry_signature(e) for e in entries],
        }, model)

    def _top_up(card_id: int, payload: dict, model: dict):
        """**容缺组补流水**（2.9.7 起）—— 把新到的流水并回**原来那一组**。

        容缺是把**先到账的流水**暂时对上，账面那一头还差一截。等补差的
        流水到了，要能接回原组：撤销重建会把已经对上的那几十笔流水也打回
        待核对，等于白做一遍。

        组还是原来那一组（分录不变），只把新流水加进银行侧，差额随之缩小；
        差额归零，这一组才算真正对上。
        """
        try:
            group_id = int(payload.get("group_id"))
        except (TypeError, ValueError):
            _fail("核对组编号不合法。")
        group = next((g for g in model.get("groups") or []
                      if int(g.get("id")) == group_id), None)
        if not group:
            _fail("这个核对组已撤销或不存在，请刷新后重选。", 409)
        if group.get("stale"):
            _fail("这个核对组的来源已变化，请先核实原组再补流水。", 409)
        gap = group.get("diff_cents")
        if not isinstance(gap, int) or gap == 0:
            _fail("这个核对组没有待补的差额，不需要补流水。")
        if group.get("direction") not in ("IN", "OUT"):
            _fail("只有普通收付的容缺组可以补流水。")
        entry_ids = payload.get("entries")
        if isinstance(entry_ids, list) and entry_ids \
                and not set(entry_ids) <= set(group.get("entries") or []):
            _fail("所选分录不属于这个容缺组。")
        tx_map = {t["id"]: t for t in model.get("transactions", [])}
        tx_ids = payload.get("bank")
        if not isinstance(tx_ids, list) or not tx_ids or len(set(tx_ids)) != len(tx_ids):
            _fail("请选择要补进这个核对组的银行交易。")
        bank = [tx_map.get(key) for key in tx_ids]
        if not all(bank):
            _fail("来源已变化或交易不存在，请刷新后重选。", 409)
        claimed = {key for g in model.get("groups") or [] for key in g.get("bank") or []}
        if any(t["id"] in claimed for t in bank):
            _fail("所选银行交易已被另一核对组占用，请先撤销原核对。", 409)
        if any(t["direction"] != group["direction"] for t in bank):
            _fail("收入和支出必须分开核对，不能净额抵平。")
        shares = [b.get("book_id") for b in group.get("books") or []]
        if any(t["ownership"] == "CONFLICT" or t.get("has_legacy_voucher")
               or t.get("owner_book_id") not in (None, *shares) for t in bank):
            _fail("请先核实银行交易的归属冲突或既有凭证。", 409)
        if any(t["amount_cents"] is None or t["amount_cents"] <= 0 for t in bank):
            _fail("核对金额必须明确且大于零。")
        if payload.get("bank_snapshot") != [_bank_signature(t) for t in bank]:
            _fail("所选数据在操作期间发生变化，请刷新核实后重选。", 409)
        amount = group["amount_cents"] + sum(t["amount_cents"] for t in bank)
        entry_amount = group["entry_amount_cents"]
        diff = amount - entry_amount
        records = _recon_rows(ctx, card_id, _books(ctx))
        header = next((r for r in records
                       if r["kind"] == "GROUP" and int(r["id"]) == group_id), None)
        history = next((r for r in records if r["kind"] == "HISTORY"
                        and header and r.get("group_key") == header.get("group_key")), None)
        if not header or not history:
            _fail("这个核对组已撤销或不存在，请刷新后重选。", 409)
        updated = {**history["payload"],
                   "bank": list(group.get("bank") or []) + list(tx_ids),
                   "bank_snapshot": list(group.get("bank_snapshot") or [])
                   + [_bank_signature(t) for t in bank],
                   "amount_cents": amount, "entry_amount_cents": entry_amount,
                   "diff_cents": diff}
        ctx.data.update(RECON_TABLE, history["id"], {"payload": updated},
                        book_id=history["book_id"])
        claims = []
        for tx in bank:
            for source in tx["sources"]:
                claims.append({"id": -int(uuid4().hex[:13], 16), "kind": "CLAIM",
                               "root_id": group_id, "bank_row_id": source["row_id"],
                               "entry_id": None, "payload": {},
                               "card_id": int(card_id), "group_key": header["group_key"],
                               "book_id": header["book_id"]})
        try:
            ctx.data.insert_many(RECON_TABLE, claims, book_id=header["book_id"])
        except HTTPException:
            _fail("所选银行交易已被另一核对组占用；本次未写入，请刷新。", 409)
        ctx.audit_write("sharedcard_group_topped_up")
        return {"id": group_id, "ok": True, "group": _group_view(updated)}

    def revoke(card_id: int, group_id: int):
        # **卡是私有的**（2.4.0 起）：核对组表是账套表 —— 能访问那本账的人
        # 本来就能找到别人的核对组并撤掉它。不加这一道，撤销就成了跨账号的
        # 写操作。
        _card(ctx, card_id)
        records = _recon_rows(ctx, card_id, _books(ctx))
        header = next((r for r in records if r["kind"] == "GROUP" and r["id"] == int(group_id)), None)
        if not header:
            _fail("此核对组已撤销或不存在。", 409)
        history = next((r for r in records if r["kind"] == "HISTORY"
                        and r.get("group_key") == header.get("group_key")), None)
        ctx.data.delete(RECON_TABLE, header["id"], book_id=header["book_id"])
        ctx.audit_write("sharedcard_group_revoked")
        revoked = None
        if history:
            revoked = {**dict(history["payload"]), "id": int(group_id), "active": False}
        return {"ok": True, "group": revoked}

    def export_view(card_id: int, payload: dict):
        """导出**工作台当前那张表里的行**（Excel）。

        **「当前那张表」= 页面筛选后的全部行，不是这一页的几行**：
        银行交易表按月份 / 方向 / 搜索 / 通道筛，账面表按期间 / 账套 / 搜索筛；
        分页只是看的方式，不是取数的口径 —— 导 8 行出来没有用处。

        **页面只送 id，服务器自己重算这些行**：金额、余额、归属、核对状态
        一律以服务器读回来的账为准 —— 客户端送来的数一个都不信。

        银行侧只算银行（``with_ledger=False``）：那一侧的列里没有账面金额。
        账面侧要算全量：分录本身来自明细账。
        """
        _require_caps()
        if "export_xlsx" in _SOFT_MISSING:
            _fail("宿主还没有提供「导出 Excel」的能力（%s），请升级宿主后再用。"
                  % "、".join(_SOFT_MISSING), 503)
        kind = _text(payload.get("kind"))
        ids = payload.get("ids")
        if kind not in ("bank", "entry"):
            _fail("导出类型不对。")
        if not isinstance(ids, list) or not ids or len(ids) > 20000:
            _fail("请选择要导出的行。")
        if len(set(ids)) != len(ids):
            _fail("导出清单里有重复的行。")
        model = _live_workspace(ctx, card_id, with_ledger=(kind == "entry"))
        names = _book_names(model.get("books") or [])
        groups = model.get("groups") or []
        tx_group, entry_group = {}, {}
        for group in groups:
            for key in group.get("bank") or []:
                tx_group[key] = group
            for key in group.get("entries") or []:
                entry_group[key] = group

        def voucher_label(group):
            """这一组配的是哪几张凭证 —— 「优尚 2024-09 记0002 4201.96」。"""
            if not group:
                return ""
            parts = []
            for item in group.get("entry_snapshot") or []:
                if not isinstance(item, dict):
                    continue
                book = names.get(item.get("book_id"), {}).get("name") or str(item.get("book_id"))
                amount = item.get("amount_cents")
                parts.append("%s %s %s %s" % (
                    book, item.get("period") or "", item.get("voucher_no") or "",
                    money(amount) if type(amount) is int else ""))
            return "；".join(part for part in parts if part.strip())

        def bank_label(group):
            """这一组配的是哪几笔银行流水 —— 「2024-09-12 12:20:46 收入 972.71」。"""
            if not group:
                return ""
            direction_label = {"IN": "收入", "OUT": "支出"}
            parts = []
            for item in group.get("bank_snapshot") or []:
                if not isinstance(item, dict):
                    continue
                amount = item.get("amount_cents")
                parts.append("%s %s %s %s" % (
                    item.get("tx_date") or "", item.get("tx_time") or "",
                    direction_label.get(item.get("direction"), item.get("direction") or ""),
                    money(amount) if type(amount) is int else ""))
            return "；".join(part for part in parts if part.strip())

        def group_amount(group):
            if not group:
                return ""
            books = group.get("books") or []
            if len(books) > 1:
                return "；".join("%s %s" % (names.get(item.get("book_id"), {}).get("name")
                                            or str(item.get("book_id")), money(item.get("amount_cents")))
                                 for item in books)
            return money(group.get("amount_cents"))

        if kind == "bank":
            tx_map = {t["id"]: t for t in model.get("transactions", [])}
            picked = [tx_map[key] for key in ids if key in tx_map]
            if not picked:
                _fail("这些流水已经不在了，请刷新后重试。", 409)
            direction_label = {"IN": "收入", "OUT": "支出"}
            rows = []
            for tx in picked:
                group = tx_group.get(tx["id"])
                rows.append({
                    "tx_date": _text(tx.get("tx_date")),
                    "tx_time": _text(tx.get("tx_time")),
                    "direction": direction_label.get(_text(tx.get("direction")), _text(tx.get("direction"))),
                    # **amount_cents 已经是分** —— 别再过一遍 ``cents()``
                    # （那个函数是把「元」换算成「分」的，过两遍会放大 100 倍）。
                    "amount": float(tx.get("amount_cents") or 0) / 100,
                    "balance": float(tx.get("balance_cents") or 0) / 100,
                    "counterparty": _text(tx.get("counterparty")),
                    "purpose": _text(tx.get("purpose")),
                    "summary": _text(tx.get("summary")),
                    "sources": len(tx.get("sources") or []),
                    "owner": _owner_label(tx, group, names),
                    "ownership": _text(tx.get("ownership")),
                    "reconciled": "已核对" if group else "待核对",
                    "group_amount": group_amount(group),
                    "vouchers": voucher_label(group),
                })
            columns = [
                {"key": "tx_date", "title": "银行日期", "width": 12},
                {"key": "tx_time", "title": "时间", "width": 10},
                {"key": "direction", "title": "方向", "width": 8},
                {"key": "amount", "title": "金额", "width": 14},
                {"key": "balance", "title": "交易后余额", "width": 14},
                {"key": "counterparty", "title": "对方户名", "width": 20},
                {"key": "purpose", "title": "用途", "width": 18},
                {"key": "summary", "title": "摘要", "width": 20},
                {"key": "sources", "title": "来源份数", "width": 10},
                {"key": "owner", "title": "归属账套", "width": 16},
                {"key": "reconciled", "title": "核对状态", "width": 10},
                {"key": "group_amount", "title": "核对金额", "width": 14},
                {"key": "vouchers", "title": "对应凭证", "width": 46},
            ]
            sheet, filename = "银行交易", "%s_银行交易_%d笔.xlsx" % (
                _text((_card(ctx, card_id) or {}).get("name")) or "共享卡", len(rows))
        else:
            entry_map = {e["id"]: e for e in model.get("entries", [])}
            picked = [entry_map[key] for key in ids if key in entry_map]
            if not picked:
                _fail("这些分录已经不在了，请刷新后重试。", 409)
            rows = []
            for entry in picked:
                group = entry_group.get(entry["id"])
                rows.append({
                    "book_name": names.get(entry.get("book_id"), {}).get("name", ""),
                    "voucher_date": _text(entry.get("voucher_date")),
                    "voucher_no": _text(entry.get("voucher_no")),
                    "period": _text(entry.get("period")),
                    "subject_code": _text(entry.get("subject_code")),
                    "summary": _text(entry.get("summary")),
                    "direction": "借方" if entry.get("direction") == "DEBIT" else "贷方",
                    "amount": float(entry.get("amount_cents") or 0) / 100,
                    "voucher_status": "已记账" if entry.get("voucher_status") == "POSTED" else "未记账",
                    "reconciled": "已核对" if group else "待核对",
                    "group_amount": group_amount(group),
                    "bank_rows": bank_label(group),
                })
            columns = [
                {"key": "book_name", "title": "账套", "width": 18},
                {"key": "voucher_date", "title": "凭证日期", "width": 12},
                {"key": "voucher_no", "title": "凭证号", "width": 10},
                {"key": "period", "title": "账面期间", "width": 12},
                {"key": "subject_code", "title": "科目", "width": 10},
                {"key": "summary", "title": "摘要", "width": 26},
                {"key": "direction", "title": "方向", "width": 8},
                {"key": "amount", "title": "金额", "width": 14},
                {"key": "voucher_status", "title": "凭证状态", "width": 10},
                {"key": "reconciled", "title": "核对状态", "width": 10},
                {"key": "group_amount", "title": "核对金额", "width": 14},
                {"key": "bank_rows", "title": "对应银行流水", "width": 46},
            ]
            sheet, filename = "账面分录", "%s_账面分录_%d笔.xlsx" % (
                _text((_card(ctx, card_id) or {}).get("name")) or "共享卡", len(rows))
        for bad in '\\/:*?"<>|':
            filename = filename.replace(bad, "_")
        return ctx.export_xlsx(filename, columns, rows, sheet_name=sheet)

    registrar.get("/cards/{card_id}/workspace", workspace)
    # 2.4.0：两条线与候选匹配的**只读**入口（给 AI 对账用）。
    registrar.get("/cards/{card_id}/fund-line", fund_line)
    registrar.get("/cards/{card_id}/ledger-line", ledger_line)
    # 2.9.9：流水 ↔ 凭证的关联（有效核对组；一对多、多对多都按组给）。
    registrar.get("/cards/{card_id}/voucher-links", voucher_links)
    # 2.9.10：MCP 建立关联（快照由服务器自己取，校验与页面同一条路径）。
    registrar.post("/cards/{card_id}/voucher-links", link)
    registrar.get("/cards/{card_id}/candidates", candidates)
    registrar.post("/cards/{card_id}/ownership", set_owner)
    registrar.post("/cards/{card_id}/reconciliations", confirm)
    registrar.post("/cards/{card_id}/export-view", export_view)
    registrar.add("/cards/{card_id}/reconciliations/{group_id}", revoke, ["DELETE"])
