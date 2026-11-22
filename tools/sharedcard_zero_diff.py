"""把容缺组（差额不为 0）的差额按「初始状态」清零，让它占着的分录离开待核对清单。

**为什么账面待核对清单还在**：插件 2.9.7 起，容缺组的分录**留在**清单里
（``partialGroup(g) = diff_cents !== 0``）—— 账面还差一笔流水时它没对上，
等补差的流水到了再接回原组。所以「让这批 2024 年的历史分录别再碍眼」，
光把它们并进组不够，还得让所在组的差额归零。

**为什么直接改 payload**：``diff_cents`` 是组的属性，插件没有「关闭容缺组」
这个动作（只有撤销整组，那会把条目退回待核对）。这里只改组的一个字段，
流水、分录、凭证一个都不动。

**只碰截止日之前的组**：组内只要有一条 2025 年之后的分录，就整组跳过 ——
那些组还挂着 2026 年的「美团款未到账」等待补，不在本次范围内。

用法（生产机上跑）::

    python3 sharedcard_zero_diff.py plan  --model /root/sc_model_now.json
    python3 sharedcard_zero_diff.py apply --model /root/sc_model_now.json
"""
from __future__ import annotations

import argparse
import json
import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal

CARD_ID = 3
RECON = "plugin_275b391c351a_recon"
BACKUP_DIR = "/root/sharedcard_backup"
CUTOFF = "2024-12-31"


def yuan(cents):
    return format(Decimal(cents) / 100, ",.2f")


def pick_groups(model, cutoff):
    """组内分录全在截止日之前、且差额不为 0 的组。"""
    entries = {entry["id"]: entry for entry in model.get("entries") or []}
    transactions = {tx["id"]: tx for tx in model.get("transactions") or []}
    picked = []
    for group in model.get("groups") or []:
        diff = group.get("diff_cents")
        if not isinstance(diff, int) or diff == 0:
            continue
        members = [entries[key] for key in group.get("entries") or [] if key in entries]
        if not members or any(entry["voucher_date"] > cutoff for entry in members):
            continue
        bank = [transactions[key] for key in group.get("bank") or [] if key in transactions]
        if any(tx["tx_date"] > cutoff for tx in bank):
            continue
        picked.append(group)
    return picked


def backup(conn, groups):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = os.path.join(BACKUP_DIR, "recon_card%d_diff_%s.json" % (CARD_ID, stamp))
    rows = []
    with conn.cursor() as cur:
        for group in groups:
            cur.execute("select id, group_key, payload, created_at from %s"
                        " where card_id=%%s and kind='HISTORY' and group_key=%%s"
                        " order by id desc limit 1" % RECON, (CARD_ID, group["key"]))
            row = cur.fetchone()
            if row:
                rows.append({"id": row[0], "group_key": row[1], "payload": row[2],
                             "created_at": str(row[3])})
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(rows, handle, ensure_ascii=False, indent=1)
    return path, len(rows)


def apply(groups, model):
    import psycopg
    from dotenv import load_dotenv
    load_dotenv("/www/wwwroot/acct.xins.live/backend/.env")
    dsn = os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("select pg_advisory_xact_lock(hashtext('sharedcard_zero_diff'))")
            path, count = backup(conn, groups)
            print("备份 %d 个组的 payload → %s" % (count, path))
            changes = []
            for group in groups:
                old = group["diff_cents"]
                # 乐观锁：确认库里的差额还是我们看到的那个，再写。
                cur.execute("select id, payload from %s where card_id=%%s and kind='HISTORY'"
                            " and group_key=%%s order by id desc limit 1" % RECON, (CARD_ID, group["key"]))
                row = cur.fetchone()
                if not row:
                    raise SystemExit("组 %s 在库里找不到，整批未写入。" % group["key"])
                payload = row[1] if isinstance(row[1], dict) else json.loads(row[1])
                if payload.get("diff_cents") != old:
                    raise SystemExit("组 %s 的差额已变成 %s（我们看到的是 %s），整批未写入。"
                                     % (group["key"], payload.get("diff_cents"), old))
                payload["diff_cents"] = 0
                payload["note"] = ("%s ｜ %s 强制配对：%s 前余额已对平确认，本组差额按初始状态清零、"
                                   "分录不再逐笔核对；原差额 %s 保留在本说明里。"
                                   % (payload.get("note") or "", datetime.now().strftime("%Y-%m-%d"),
                                      CUTOFF, yuan(old)))[:600]
                cur.execute("update %s set payload=%%s where id=%%s" % RECON,
                            (json.dumps(payload, ensure_ascii=False), row[0]))
                changes.append((group["key"], old))
                print("组 %s 差额 %s → 0" % (group["key"][:8], yuan(old)))
        conn.commit()
    write_audit(changes, path)
    print("已写入 %d 个组" % len(changes))
    print("回滚：见 %s（把 payload 里的 diff_cents 改回原值即可）" % path)


def write_audit(changes, backup_path):
    """审计留痕 —— 直改 payload 绕过了插件的 ``ctx.audit_write``，自己补一条。"""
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
                   "error_code": "sharedcard_group_diff_zeroed", "card_id": CARD_ID,
                   "cutoff": CUTOFF,
                   "groups": [{"group_key": key, "old_diff_cents": old} for key, old in changes],
                   "backup": backup_path})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["plan", "apply"])
    parser.add_argument("--model", required=True)
    parser.add_argument("--cutoff", default=CUTOFF)
    args = parser.parse_args()

    model = json.load(open(args.model, encoding="utf-8"))
    groups = pick_groups(model, args.cutoff)
    if not groups:
        print("截止日之前没有待处理的容缺组。")
        return 0
    entries = {entry["id"]: entry for entry in model.get("entries") or []}
    for group in groups:
        group["cutoff"] = args.cutoff
        print("组 %s  差额 %s 分  银行 %s 分 / 账面 %s 分  %s" % (
            group["key"], group["diff_cents"], group["amount_cents"],
            group["entry_amount_cents"], group.get("note", "")[:60]))
        for entry in [entries[key] for key in group.get("entries") or [] if key in entries]:
            print("    %s %s %s %s %s 分" % (entry.get("book_name"), entry["voucher_date"],
                                            entry["voucher_no"], entry["direction"],
                                            entry["amount_cents"]))
    if args.command == "apply":
        apply(groups, model)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
