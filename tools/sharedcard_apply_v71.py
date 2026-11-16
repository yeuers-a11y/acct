"""按《周宇翔对账_排查用_v71》重建共享卡（card 3）的核对关系。

**一次性数据迁移工具**，不是插件的运行时代码。它做两件事：

1. ``build``：读排查用的 xlsx 与线上工作台模型（``sc_model.json``），
   把「流水行 → 账套/期间/凭证号」整理成核对组，写一份 JSON；
2. ``apply``：在一笔事务里删掉建账前的流水行、撤销现有核对组、
   写入新组（差额与原因一并保存）。

**为什么要按「凭证 + 方向」聚合**：同一张凭证可能有几条 1001 分录
（流水汇总、调平余额那种），收支两条腿不能塞进同一个组 —— 插件本来就
要求一组同收付方向。分组因此按 (凭证, 方向) 建节点，银行行只连
同方向的分录。

**容缺不是猜测**：排查表里标「已对上」的行，按表里的凭证号连；
标「未对上（待核）」的一律不动 —— 差额会留在组里，原因写进 ``note``。

用法::

    python tools/sharedcard_apply_v71.py build \
        --xlsx 周宇翔对账_排查用_v71_2024-04至2026-10.xlsx \
        --model sc_model.json --out groups_v71.json
    python tools/sharedcard_apply_v71.py apply --json groups_v71.json  # 加 --apply 才写
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal

import openpyxl

RECON = "plugin_275b391c351a_recon"
ROW = "plugin_275b391c351a_row"
ALLOC = "plugin_275b391c351a_alloc"
CARD_ID = 3


def money(value):
    return None if value is None else Decimal(str(value).replace(",", "").strip())


def spread(values, size):
    values = [str(v) for v in values]
    return values * size if len(values) == 1 else values


def yuan(cents):
    amount = (Decimal(cents) / 100).quantize(Decimal("0.01"))
    return ("-" if amount < 0 else "") + format(abs(amount), ",.2f")


def build(xlsx_path, model_path, out_path):
    model = json.load(open(model_path, encoding="utf-8"))
    transactions = {t["id"]: t for t in model["transactions"]}
    entries = {e["id"]: e for e in model["entries"]}
    by_voucher = collections.defaultdict(list)
    for entry in entries.values():
        by_voucher[(entry["book_name"], entry["period"], entry["voucher_no"])].append(entry)

    book = openpyxl.load_workbook(xlsx_path, data_only=True)
    rows = list(book["流水明细"].iter_rows(min_row=2, values_only=True))
    matched = [r for r in rows if r[5] == "已对上"]
    pre = [r for r in rows if r[5] and "建账前" in str(r[5])]
    reasons = {}
    for r in book["部分对得上的凭证"].iter_rows(min_row=2, values_only=True):
        reasons[(r[0], r[1], r[2])] = r[8] or ""

    # 两笔「一笔款拆给多张凭证」的流水，排查表已经把份额写进备注，
    # 单靠「账套/期间/凭证号」三列对不上（凭证号比账套多）。
    special = {
        ("2024-06-17", 761600): [("优境（开元寺店）", "2024-05", "记0001"),
                                ("优鲤·裴巷店", "2024-05", "记0001"),
                                ("优舍·钟楼/北门街", "2024-05", "记0001"),
                                ("民宿调账", "2024-06", "记0007")],
        ("2025-03-19", 5290000): [("非常城市", "2025-02", "记0006"),
                                 ("民宿调账", "2025-03", "记0002")],
    }

    def row_need(row):
        """这一行该配哪一侧的分录；负分摊是**净额调账**，方向要反过来。

        排查表用「本次分摊金额」为负数表示这笔流水冲抵了同凭证的另一侧
        （例如分红退款冲减分红支出）。这种行银行方向与分录方向相反，
        但凭证号是用户核对过的，不能因此丢掉。
        """
        need = "DEBIT" if row[1] == "收入" else "CREDIT"
        allocation = money(row[11]) if len(row) > 11 and row[11] not in (None, "") else None
        netting = allocation is not None and allocation < 0
        if netting:
            need = "CREDIT" if need == "DEBIT" else "DEBIT"
        return need, netting

    def voucher_keys(row):
        amount = int(money(row[2]) * 100)
        if (str(row[0]), amount) in special:
            return special[(str(row[0]), amount)]
        books = [b.strip() for b in str(row[6]).split("｜")]
        numbers = [n.strip() for n in str(row[8]).split("｜")]
        periods = spread(str(row[7]).split("｜"), len(numbers))
        faces = [money(v) for v in str(row[10]).split("｜")]
        if len(books) == len(numbers):
            return list(dict.fromkeys(zip(books, periods, numbers)))
        need, _netting = row_need(row)
        items = list(zip(periods, numbers, faces))
        choices = [[b for b in books
                    if any(e["direction"] == need and e["reference_ok"]
                           and e["amount_cents"] == int(face * 100)
                           for e in by_voucher.get((b, period, number), []))]
                   for period, number, face in items]
        found = []

        def walk(index, picked):
            if found:
                return
            if index == len(items):
                found.append(list(picked))
                return
            for candidate in choices[index]:
                picked.append((candidate, items[index][0], items[index][1]))
                walk(index + 1, picked)
                picked.pop()

        walk(0, [])
        if found:
            return found[0]
        # 个别凭证的分录本身没有唯一标识（同额重复行），整笔丢掉会让
        # 其余 17 张凭证也失去银行侧依据 —— 保留能对上的，缺口留给差额。
        return [(choice[0], item[0], item[1])
                for choice, item in zip(choices, items) if choice]

    pool = collections.defaultdict(list)
    for tx in transactions.values():
        pool[(tx["tx_date"], tx["direction"], tx["amount_cents"])].append(tx)
    for key in pool:
        pool[key].sort(key=lambda t: t["id"])
    used_tx, linked, skipped = set(), [], []

    for row in matched:
        amount = money(row[2])
        if amount < 0:
            skipped.append([row[0], row[1], str(amount), "负分摊（收回/冲减）"])
            continue
        need, netting = row_need(row)
        links = []
        for key in voucher_keys(row):
            if any(e["direction"] == need and e["reference_ok"] for e in by_voucher.get(key, [])):
                links.append(key)
            else:
                skipped.append([row[0], row[1], str(amount), "分录无唯一标识 " + " / ".join(key)])
        if not links:
            continue
        candidates = [t for t in pool.get((row[0], "IN" if row[1] == "收入" else "OUT",
                                           int(amount * 100)), []) if t["id"] not in used_tx]
        if not candidates:
            skipped.append([row[0], row[1], str(amount), "找不到未占用的流水"])
            continue
        tx = candidates[0]
        used_tx.add(tx["id"])
        linked.append((row, links, tx))

    parent = {}

    def find(node):
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(left, right):
        left, right = find(left), find(right)
        if left != right:
            parent[left] = right

    for _row, links, tx in linked:
        need, _netting = row_need(_row)
        node = ("V", links[0], need)
        union(tx["id"], node)
        for key in links[1:]:
            union(node, ("V", key, node[2]))

    components = collections.defaultdict(lambda: {"rows": [], "nodes": set()})
    for _row, _links, tx in linked:
        components[find(tx["id"])]["rows"].append((_row, tx))
    for node in list(parent):
        if isinstance(node, tuple) and node[0] == "V":
            components[find(node)]["nodes"].add(node[1:])

    groups, claimed = [], collections.Counter()
    for component in components.values():
        directions = {row[1] for row, _tx in component["rows"]}
        need = next(iter(component["nodes"]))[1]
        mismatched = [row for row, _tx in component["rows"]
                      if (row[1] == "收入") != (need == "DEBIT")]
        if mismatched and not all(row_need(row)[1] for row in mismatched):
            raise SystemExit("核对组混了收付方向且不是净额调账：%s" % directions)
        picked = []
        for key, node_direction in component["nodes"]:
            assert node_direction == need
            picked.extend(e for e in by_voucher[key]
                          if e["direction"] == need and e["reference_ok"])
        for entry in picked:
            claimed[entry["id"]] += 1
        shares = collections.Counter()
        for entry in picked:
            shares[entry["book_id"]] += entry["amount_cents"]
        gross_in = sum(tx["amount_cents"] for _row, tx in component["rows"] if _row[1] == "收入")
        gross_out = sum(tx["amount_cents"] for _row, tx in component["rows"] if _row[1] == "支出")
        bank_total = gross_out - gross_in if need == "CREDIT" else gross_in - gross_out
        entry_total = sum(e["amount_cents"] for e in picked)
        note = ""
        if mismatched:
            note = ("净额调账：收入 %s、支出 %s，银行净额 %s；账面 %s，差额 %s。"
                    % (yuan(gross_in), yuan(gross_out), yuan(bank_total),
                       yuan(entry_total), yuan(bank_total - entry_total)))
        elif bank_total != entry_total:
            note = next((reasons[key] for key, _d in component["nodes"] if key in reasons), "")
            if not note:
                note = "容缺对应：银行侧 %s，账面侧 %s，差额 %s；待后续流水或补记补平。" % (
                    yuan(bank_total), yuan(entry_total), yuan(bank_total - entry_total))
            note = note[:500]
        book_id = min(shares, key=lambda bid: (-shares[bid], bid))
        groups.append({
            "book_id": book_id,
            "books": [{"book_id": bid, "amount_cents": shares[bid]}
                      for bid in sorted(shares, key=lambda bid: (-shares[bid], bid))],
            "bank": [tx["id"] for _row, tx in component["rows"]],
            "entries": [e["id"] for e in picked],
            "amount_cents": bank_total,
            "entry_amount_cents": entry_total,
            "diff_cents": bank_total - entry_total,
            "note": note,
            "direction": "MIXED" if mismatched else ("IN" if need == "DEBIT" else "OUT"),
        })
    duplicates = [entry_id for entry_id, count in claimed.items() if count > 1]
    if duplicates:
        raise SystemExit("同一分录被写进多个组：%s" % duplicates[:5])

    pre_rows = []
    for row in pre:
        amount = int(money(row[2]) * 100)
        direction = "IN" if row[1] == "收入" else "OUT"
        candidates = [t for t in transactions.values()
                      if t["tx_date"] == str(row[0]) and t["direction"] == direction
                      and t["amount_cents"] == amount and t["counterparty"] == str(row[3])]
        if len(candidates) != 1:
            raise SystemExit("建账前流水对不上唯一一笔：%s %s %s（%d 笔）"
                             % (row[0], row[1], row[2], len(candidates)))
        pre_rows.append({"tx_id": candidates[0]["id"],
                         "row_ids": [s["row_id"] for s in candidates[0]["sources"]]})

    payload = {
        "card_id": CARD_ID,
        "built_at": datetime.now(timezone.utc).isoformat(),
        "source": os.path.basename(xlsx_path),
        "groups": groups,
        "delete_statements": pre_rows,
        "skipped": skipped,
    }
    json.dump(payload, open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("组 %d，银行 %d 笔，账面 %d 笔；差额组 %d；建账前 %d 笔；跳过 %d 笔"
          % (len(groups), sum(len(g["bank"]) for g in groups),
             sum(len(g["entries"]) for g in groups),
             sum(1 for g in groups if g["diff_cents"]), len(pre_rows), len(skipped)))


BANK_KEYS = ("id", "card_id", "tx_date", "tx_time", "direction", "amount_cents", "balance_cents")
ENTRY_KEYS = ("id", "book_id", "voucher_id", "voucher_no", "voucher_date", "period",
              "subject_code", "amount_cents", "direction", "summary", "voucher_status")


def apply(json_path, model_path, dry_run):
    import psycopg

    payload = json.load(open(json_path, encoding="utf-8"))
    model = json.load(open(model_path, encoding="utf-8"))
    transactions = {t["id"]: t for t in model["transactions"]}
    entries = {e["id"]: e for e in model["entries"]}
    dsn = os.environ.get("DATABASE_URL", "")
    if not dsn:
        raise SystemExit("需要 DATABASE_URL")
    dsn = dsn.replace("postgresql+psycopg://", "postgresql://")

    groups = payload["groups"]
    for group in groups:
        group["bank_snapshot"] = [{k: transactions[tx][k] for k in BANK_KEYS} for tx in group["bank"]]
        group["entry_snapshot"] = [{k: entries[eid][k] for k in ENTRY_KEYS} for eid in group["entries"]]
        group["key"] = str(uuid.uuid4())
        group["root_id"] = -int(group["key"].replace("-", "")[:13], 16)
        group["created_at"] = datetime.now(timezone.utc).isoformat()

    print("准备写入 %d 组；删除建账前 %d 笔流水" % (len(groups), len(payload["delete_statements"])))
    if dry_run:
        return

    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("select pg_advisory_xact_lock(hashtext('sharedcard_v71'))")
            cur.execute("select count(*) from %s where card_id=%s and kind='GROUP'" % (RECON, CARD_ID))
            print("撤销现有核对组 %d 个（历史保留）" % cur.fetchone()[0])
            cur.execute("delete from %s where card_id=%s and kind='GROUP'" % (RECON, CARD_ID))
            for item in payload["delete_statements"]:
                cur.execute("delete from %s where row_id = any(%%s)" % ALLOC, (item["row_ids"],))
                cur.execute("delete from %s where id = any(%%s)" % ROW, (item["row_ids"],))
            now = datetime.now(timezone.utc)
            for group in groups:
                records = [
                    (group["root_id"], group["book_id"], CARD_ID, "GROUP", group["key"],
                     None, None, None, json.dumps({}), now),
                    (None, group["book_id"], CARD_ID, "HISTORY", group["key"],
                     None, None, None, json.dumps(group, ensure_ascii=False), now),
                ]
                for tx_id in group["bank"]:
                    for source in transactions[tx_id]["sources"]:
                        records.append((None, group["book_id"], CARD_ID, "CLAIM", group["key"],
                                        group["root_id"], source["row_id"], None,
                                        json.dumps({}), now))
                for entry_id in group["entries"]:
                    records.append((None, group["book_id"], CARD_ID, "CLAIM", group["key"],
                                    group["root_id"], None, entry_id,
                                    json.dumps({}), now))
                for record in records:
                    if record[0] is None:
                        record = (-int(uuid.uuid4().hex[:13], 16),) + record[1:]
                    cur.execute(
                        "insert into %s (id, book_id, card_id, kind, group_key, root_id,"
                        " bank_row_id, entry_id, payload, created_at)"
                        " values (%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s)" % RECON, record)
            conn.commit()
    print("完成")


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    build_cmd = sub.add_parser("build")
    build_cmd.add_argument("--xlsx", required=True)
    build_cmd.add_argument("--model", required=True)
    build_cmd.add_argument("--out", required=True)
    apply_cmd = sub.add_parser("apply")
    apply_cmd.add_argument("--json", required=True)
    apply_cmd.add_argument("--model", required=True)
    apply_cmd.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.command == "build":
        build(args.xlsx, args.model, args.out)
    else:
        apply(args.json, args.model, dry_run=not args.apply)


if __name__ == "__main__":
    main()
