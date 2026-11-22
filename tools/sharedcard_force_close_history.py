"""把共享卡「截止日之前还没对上」的历史流水与凭证强制并成一组，让它们离开待核对清单。

**为什么直接写核对表**：插件的 ``confirm()`` 凑不出这种组 —— 两侧方向相反
（银行侧全是收入、账面侧全是挂账支出），金额也差着 98,894.42；而用户已确认
2024-12-31 期末余额对平，明确要求「关联不上就算了，不要在待核对列表里碍眼」。
所以这里按 ``tools/sharedcard_apply_v71.py`` 的同一套路，直接写 GROUP / HISTORY / CLAIM。

**为什么 ``diff_cents`` 写 0**：页面上「账面待核对」清单只认这一条 ——
``partialGroup(g)`` 判定「组里差额不为 0」的组，它的分录仍留在清单里（容缺组的设计）。
银行流水只要在组里就出清单；账面分录要出清单，所在组必须差额为 0。
所以这是**强制配对**：组里的两侧金额不等，差额只写在 note 里，不进 ``diff_cents``。

**回滚**：删掉本组的三类行即可（``GROUP`` 行删掉后 ``CLAIM`` 行随外键级联消失），
两侧随即回到待核对清单。备份见 ``/root/sharedcard_backup/``。

用法（生产机上跑，需要工作台模型 JSON 与生产库连接）::

    python3 sharedcard_force_close_history.py plan  --model /root/sc_model.json
    python3 sharedcard_force_close_history.py apply --model /root/sc_model.json
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal

CARD_ID = 3
# 落点账套：卡上流水行归属的那本账（对账单是替优境上传的，银行流水行都在它名下）。
BOOK_ID = 24
RECON = "plugin_275b391c351a_recon"
BACKUP_DIR = "/root/sharedcard_backup"


def yuan(cents):
    return format(Decimal(cents) / 100, ",.2f")


def bank_signature(tx):
    """与插件 ``_bank_signature`` 逐字一致（快照对不上就算「来源已变化」）。"""
    return {key: tx.get(key) for key in (
        "id", "card_id", "tx_date", "tx_time", "direction", "amount_cents", "balance_cents")}


def entry_signature(entry):
    """与插件 ``_entry_signature`` 逐字一致。"""
    return {key: entry.get(key) for key in (
        "id", "book_id", "voucher_id", "voucher_no", "voucher_date", "period",
        "subject_code", "amount_cents", "direction", "summary", "voucher_status")}


def pick(model, cutoff):
    """截止日之前还没进任何有效组的两侧条目。"""
    groups = model.get("groups") or []
    claimed_bank = {key for group in groups for key in group.get("bank") or []}
    claimed_entries = {key for group in groups for key in group.get("entries") or []}
    bank = [tx for tx in model.get("transactions") or []
            if tx.get("tx_date") and tx["tx_date"] <= cutoff and tx["id"] not in claimed_bank]
    entries = [entry for entry in model.get("entries") or []
               if entry.get("voucher_date") and entry["voucher_date"] <= cutoff
               and entry["id"] not in claimed_entries]
    bank.sort(key=lambda tx: (tx["tx_date"], tx["tx_time"]))
    entries.sort(key=lambda entry: (entry["voucher_date"], entry["book_id"], entry["id"]))
    return bank, entries


def build(bank, entries, cutoff):
    key = str(uuid.uuid4())
    root_id = -int(key.replace("-", "")[:13], 16)
    bank_total = sum(tx["amount_cents"] for tx in bank)
    entry_total = sum(entry["amount_cents"] for entry in entries)
    shares = collections.Counter()
    for entry in entries:
        shares[entry["book_id"]] += entry["amount_cents"]
    note = (
        "强制配对（初始状态）：%s 期末余额已对平确认，本组不再逐笔核对。"
        "银行侧 %d 笔未上账收入 %s（%s~%s，账面无对应）；"
        "账面侧 %d 笔未付挂账 %s（%s）。两侧方向相反，差 %s，差额未逐笔解释。"
    ) % (
        cutoff, len(bank), yuan(bank_total), bank[0]["tx_date"], bank[-1]["tx_date"],
        len(entries), yuan(entry_total),
        "、".join("%s %s %s" % (entry.get("book_name") or entry["book_id"], entry["voucher_date"], yuan(entry["amount_cents"]))
                  for entry in entries),
        yuan(bank_total - entry_total),
    )
    return {
        "root_id": root_id, "key": key, "book_id": BOOK_ID,
        "books": [{"book_id": book_id, "amount_cents": amount}
                  for book_id, amount in sorted(shares.items(), key=lambda item: (-item[1], item[0]))],
        "bank": [tx["id"] for tx in bank], "entries": [entry["id"] for entry in entries],
        "amount_cents": bank_total, "entry_amount_cents": entry_total, "diff_cents": 0,
        "note": note[:500], "direction": "MIXED",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "bank_snapshot": [bank_signature(tx) for tx in bank],
        "entry_snapshot": [entry_signature(entry) for entry in entries],
    }


def backup(conn):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = os.path.join(BACKUP_DIR, "recon_card%d_backup_%s.json" % (CARD_ID, stamp))
    with conn.cursor() as cur:
        cur.execute("select id, book_id, card_id, kind, group_key, root_id, bank_row_id,"
                    " entry_id, payload, created_at from %s where card_id=%%s order by id" % RECON,
                    (CARD_ID,))
        rows = [{"id": r[0], "book_id": r[1], "card_id": r[2], "kind": r[3], "group_key": r[4],
                 "root_id": r[5], "bank_row_id": r[6], "entry_id": r[7],
                 "payload": r[8], "created_at": str(r[9])} for r in cur.fetchall()]
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(rows, handle, ensure_ascii=False, indent=1)
    return path, len(rows)


def apply(group, model):
    import psycopg
    from dotenv import load_dotenv
    load_dotenv("/www/wwwroot/acct.xins.live/backend/.env")
    dsn = os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://")
    now = datetime.now(timezone.utc)
    records = [(group["root_id"], BOOK_ID, CARD_ID, "GROUP", group["key"], None, None, None, "{}", now),
               (None, BOOK_ID, CARD_ID, "HISTORY", group["key"], None, None, None,
                json.dumps(group, ensure_ascii=False), now)]
    for tx in model["transactions"]:
        if tx["id"] not in set(group["bank"]):
            continue
        for source in tx.get("sources") or []:
            records.append((None, BOOK_ID, CARD_ID, "CLAIM", group["key"], group["root_id"],
                            source["row_id"], None, "{}", now))
    for entry_id in group["entries"]:
        records.append((None, BOOK_ID, CARD_ID, "CLAIM", group["key"], group["root_id"], None,
                        entry_id, "{}", now))
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("select pg_advisory_xact_lock(hashtext('sharedcard_force_close'))")
            # 占用检查：这些流水行/分录若还被别的组占着，写入会撞唯一约束。
            row_ids = [source["row_id"] for tx in model["transactions"]
                       if tx["id"] in set(group["bank"]) for source in tx.get("sources") or []]
            cur.execute("select id, kind, group_key, bank_row_id, entry_id from %s"
                        " where bank_row_id = any(%%s) or entry_id = any(%%s)" % RECON,
                        (row_ids, group["entries"]))
            busy = cur.fetchall()
            if busy:
                raise SystemExit("以下流水行/分录已被别的核对组占用，本次整组未写入：%r" % busy[:5])
            path, count = backup(conn)
            print("备份 %d 行 → %s" % (count, path))
            for record in records:
                if record[0] is None:
                    record = (-int(uuid.uuid4().hex[:13], 16),) + record[1:]
                cur.execute(
                    "insert into %s (id, book_id, card_id, kind, group_key, root_id,"
                    " bank_row_id, entry_id, payload, created_at)"
                    " values (%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s)" % RECON, record)
        conn.commit()
    write_audit(group, path)
    print("已写入 %d 行（组 %s）" % (len(records), group["key"]))
    print("回滚：delete from %s where group_key = '%s';" % (RECON, group["key"]))


def write_audit(group, backup_path):
    """审计留痕 —— 直写核对表绕过了插件的 ``ctx.audit_write``，自己补一条。"""
    import sys
    from types import SimpleNamespace
    os.chdir("/www/wwwroot/acct.xins.live/backend")
    sys.path.insert(0, "/www/wwwroot/acct.xins.live/backend")
    from app.accounting.audit_helper import log
    from app.core.db import SessionLocal
    from app.models.system import SysUser
    with SessionLocal.begin() as db:
        user = db.get(SysUser, 1)
        log(db, action="plugin.event", entity="plugin", entity_id="com.cwq.sharedcard",
            user=SimpleNamespace(id=user.id, username=user.username),
            after={"plugin_id": "com.cwq.sharedcard", "result": "success",
                   "error_code": "sharedcard_group_force_closed", "card_id": CARD_ID,
                   "group_key": group["key"], "cutoff": "2024-12-31",
                   "bank_rows": len(group["bank"]), "entries": len(group["entries"]),
                   "bank_amount_cents": group["amount_cents"],
                   "entry_amount_cents": group["entry_amount_cents"],
                   "diff_cents": group["diff_cents"], "note": group["note"],
                   "backup": backup_path})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["plan", "apply"])
    parser.add_argument("--model", required=True)
    parser.add_argument("--cutoff", default="2024-12-31")
    args = parser.parse_args()

    model = json.load(open(args.model, encoding="utf-8"))
    bank, entries = pick(model, args.cutoff)
    if not bank and not entries:
        print("截止日之前没有待核对条目，无需处理。")
        return 0
    group = build(bank, entries, args.cutoff)
    print("银行侧 %d 笔 合计 %s" % (len(bank), yuan(group["amount_cents"])))
    for tx in bank:
        print("   %s %s %s %s %s" % (tx["id"], tx["tx_date"], tx["direction"],
                                      yuan(tx["amount_cents"]), tx["purpose"][:24]))
    print("账面侧 %d 笔 合计 %s" % (len(entries), yuan(group["entry_amount_cents"])))
    for entry in entries:
        print("   %s %s %s %s %s %s" % (entry["id"], entry.get("book_name") or entry["book_id"], entry["voucher_date"],
                                       entry["voucher_no"], entry["direction"],
                                       yuan(entry["amount_cents"])))
    print("\n组：落点账套 %s，分账 %s" % (BOOK_ID, group["books"]))
    print("     银行 %s / 账面 %s / diff_cents %s（强制配对）" % (
        yuan(group["amount_cents"]), yuan(group["entry_amount_cents"]), group["diff_cents"]))
    print("     原因：%s" % group["note"])
    if args.command == "apply":
        apply(group, model)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
