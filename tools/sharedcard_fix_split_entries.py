"""把被两个核对组同时占用的账面分录「归还」给真正的那一组。

**一次性数据修复工具**，不是插件的运行时代码。

背景（2026-11-15，2.9.7 之后）
--------------------------------
上一轮为了清掉 6 个 stale 组，线上跑了一段 SQL，只把核对组 payload 里的
``entry_snapshot`` 的 ``id`` 换成了新分录 id —— **没换 ``entries`` 数组，
也没动 CLAIM 占用行**。于是同一批分录被两个组同时占着：

* 6 个组的 ``entries`` 数组指向**已不存在的旧 id**（页面上找不到对应分录）；
* 它们的 ``entry_snapshot`` 指向真实 id，而这些真实 id 的 CLAIM 占用行
  却挂在「账面互抵组」名下。

后果正是用户撞上的那个：**容缺组的账面分录在「账面待核对」列表里看不见** ——
前端按 ``entries`` 数组判断「已被占用」，而那些分录被互抵组占了，
于是既不在待核对里、也补不了流水。

为什么这么归
------------
两边都自洽才这么分：

* 那 6 个组各含一条**贷方**调账分录；去掉它，账面净额就不再等于银行金额，
  差额不再是 0 —— 它们正是靠这条分录才闭合的。
* 「账面互抵组」去掉这 7 条之后，借方 143,317.00 仍等于贷方 143,317.00，
  仍然是纯互抵组。

用法（生产机上跑，先备份）::

    pg_dump -d cwq -t plugin_275b391c351a_recon > /root/recon_before.sql
    python tools/sharedcard_fix_split_entries.py          # dry-run
    python tools/sharedcard_fix_split_entries.py --apply

环境变量 ``DATABASE_URL`` 指向生产库。脚本自带幂等保护：目标分录已经被
正确归位时就直接退出，不会重复改。
"""
from __future__ import annotations

import argparse
import json
import os

RECON = "plugin_275b391c351a_recon"
CARD_ID = 3

# 旧 id → 真实 id（上一轮 SQL 换过的那批）
OLD2NEW = {120693: 120788, 120694: 120789, 120695: 120790, 120696: 120791,
           120697: 120792, 120698: 120793, 120699: 120794}

# 真实 id → 归还给哪个组（按「对应民宿 + 对应月份」）
NEW2GROUP = {
    120788: -1278918603797652,   # 流水汇总 DEBIT 201,672.96 → 容缺组
    120789: -3555674692420052,   # 优境4月收入 → 优境 2024-04 记0009
    120790: -1981325665093332,   # 优客4月收入 → 优客 2024-04 记0001
    120791: -4398190229783252,   # 优舍4月收入 → 优舍 2024-04 记0013
    120792: -1068521635479268,   # 优鲤4月收入 → 优鲤 2024-04 记0001
    120793: -4119742838772324,   # 优舍5月收入 → 优舍/优鲤 2024-05 记0001
    120794: -4119742838772324,   # 优鲤5月收入 → 同上
}

OFFSET_GROUP = -2431127867184740   # 「账面互抵组」，占用这 7 条的那个
TARGETS = set(NEW2GROUP.values())


def money(cents: int) -> str:
    return "%d.%02d" % (abs(cents) // 100, abs(cents) % 100)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="真的写库（默认只演练）")
    args = parser.parse_args()

    import psycopg

    dsn = os.environ.get("DATABASE_URL", "").replace("postgresql+psycopg://", "postgresql://")
    if not dsn:
        raise SystemExit("需要 DATABASE_URL")

    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("select pg_advisory_xact_lock(hashtext('sharedcard_fix_split'))")
            cur.execute("select id, group_key, book_id from %s"
                        " where card_id=%%s and kind='GROUP'" % RECON, (CARD_ID,))
            groups = {row[0]: (row[1], row[2]) for row in cur.fetchall()}
            cur.execute("select id, group_key, payload from %s"
                        " where card_id=%%s and kind='HISTORY'" % RECON, (CARD_ID,))
            history = {row[2]["root_id"]: (row[0], row[1], row[2]) for row in cur.fetchall()}
            for gid in list(TARGETS) + [OFFSET_GROUP]:
                if gid not in history or gid not in groups:
                    raise SystemExit("组 %s 不在线上，先核对再跑" % gid)

            cur.execute("select id, root_id, group_key, entry_id from %s"
                        " where card_id=%%s and kind='CLAIM' and entry_id is not null" % RECON, (CARD_ID,))
            claims = cur.fetchall()

            # ---- 幂等检查：已经归位就别再改一遍 ----
            already = all(history[gid][2]["entries"] == [OLD2NEW.get(i, i) for i in history[gid][2]["entries"]]
                          for gid in TARGETS)
            offset_now = history[OFFSET_GROUP][2]
            already = already and not any(i in NEW2GROUP for i in offset_now["entries"])
            if already:
                print("已经是目标状态，无需修改。")
                return

            # ---- 1. 6 个组：entries 数组改成真实 id ----
            for gid in sorted(TARGETS):
                row_id, _key, payload = history[gid]
                ids = list(payload["entries"])
                new_ids = [OLD2NEW.get(i, i) for i in ids]
                snap = [e["id"] for e in payload["entry_snapshot"]]
                if new_ids != snap:
                    raise SystemExit("组 %d 的 entries 与快照对不上：%s vs %s" % (gid, new_ids, snap))
                payload["entries"] = new_ids
                cur.execute("update %s set payload=%%s where id=%%s" % RECON,
                            (json.dumps(payload, ensure_ascii=False), row_id))
                print("组 %d 的 entries 修正为 %s" % (gid, new_ids))

            # ---- 2. 互抵组：去掉这 7 条，重算金额、分账与原因 ----
            row_id, _key, payload = history[OFFSET_GROUP]
            keep_entries = [i for i in payload["entries"] if i not in NEW2GROUP]
            keep_snapshot = [e for e in payload["entry_snapshot"] if e["id"] not in NEW2GROUP]
            if len(keep_snapshot) != len(keep_entries):
                raise SystemExit("互抵组的 entries 与快照条数对不上")
            debit = sum(e["amount_cents"] for e in keep_snapshot if e["direction"] == "DEBIT")
            credit = sum(e["amount_cents"] for e in keep_snapshot if e["direction"] == "CREDIT")
            if debit != credit:
                raise SystemExit("互抵组去掉这 7 条后不再平：借 %s 贷 %s" % (money(debit), money(credit)))
            shares = {}
            for entry in keep_snapshot:
                shares[entry["book_id"]] = shares.get(entry["book_id"], 0) + entry["amount_cents"]
            payload["entries"] = keep_entries
            payload["entry_snapshot"] = keep_snapshot
            payload["entry_amount_cents"] = debit + credit
            payload["books"] = [{"book_id": b, "amount_cents": shares[b]}
                                for b in sorted(shares, key=lambda item: (-shares[item], item))]
            payload["note"] = "账面互抵：借方 %s，贷方 %s。" % (money(debit), money(credit))
            cur.execute("update %s set payload=%%s where id=%%s" % RECON,
                        (json.dumps(payload, ensure_ascii=False), row_id))
            print("互抵组 %d：去掉 7 条后 %d 条，借 %s = 贷 %s"
                  % (OFFSET_GROUP, len(keep_entries), money(debit), money(credit)))
            print("  books:", json.dumps(payload["books"], ensure_ascii=False))

            # ---- 3. CLAIM：删掉指向不存在分录的占用；真实 id 的占用改归各自的组 ----
            cur.execute("delete from %s where card_id=%%s and kind='CLAIM' and entry_id = any(%%s)"
                        % RECON, (CARD_ID, list(OLD2NEW.keys())))
            print("删除 %d 行指向不存在分录的占用" % len(OLD2NEW))
            moved = 0
            for cid, root_id, _ckey, entry_id in claims:
                target = NEW2GROUP.get(entry_id)
                if target is None or root_id != OFFSET_GROUP:
                    continue
                tkey, tbook = groups[target]
                cur.execute("update %s set root_id=%%s, group_key=%%s, book_id=%%s where id=%%s" % RECON,
                            (target, tkey, tbook, cid))
                print("占用 %d → 归还给组 %d（账套 %d）" % (entry_id, target, tbook))
                moved += 1
            if moved != len(NEW2GROUP):
                raise SystemExit("归还的行数不对：%d（应为 %d）" % (moved, len(NEW2GROUP)))

            if args.apply:
                conn.commit()
                print("已提交")
            else:
                conn.rollback()
                print("（dry-run，未提交；加 --apply 才写）")


if __name__ == "__main__":
    main()
