"""返回体压缩：把「同形数组」压成**列式**（CSV 的 JSON 版）。

**为什么不做 zip 式压缩。**
实测（2026-12-05，租金账 1002 前缀 107 条逐期行，返回体 34 KB）：

* 字符串字典化：**1.03×**（更小的样本上还是**负收益** —— 字典本身的开销大于收益）；
* 游程（相邻行**完全**相同）：**1.00×** —— 真实数据里压根没有相邻完全相同的行；
* 游程（除一个键外全同）：**1.00×** —— 逐期行按「期 → 科目」排，
  同一个科目的相邻月份**不相邻**，游程抓不到。

根因：JSON 的重复**不是字节流上的连续重复**（那是 LZ77 的前提），
而是「**同一列的值在每一行里重复出现**」。该压的是列间重复，
不是「删掉看起来重复的行」。

所以这里做的是**列式存储**（把每一列的值排在一起），不是 zip。
这个思路代码库里本来就有 —— ``format="tsv"`` 是它的文本版，
本模块是它的 JSON 版。

**三条性质（压缩不能破坏的东西）。**

1. **无损**：行数不变、字段一个不少，常量列折叠成标量而不是删掉。
2. **无索引歧义**：每列都带自己的名字，agent 读 ``rows.opening[3]``
   就是「第 4 行的期初」，不会像裸数组那样串列。
3. **零解码步骤**：不需要执行任何还原程序就能读懂 —— 还原公式写在
   ``counts`` 里，是给人看的核对数，不是给机器执行的指令。

**三层可逐层关掉**（``compress`` 参数）：

* ``columns`` —— 列式 + 常量列折叠。
* ``normalize`` —— 科目级**恒定**属性（code / name / path / category /
  category_name）只存一份，按 subject_id 索引。**注意 ``side`` 不是恒定
  属性** —— 期末余额方向会随期变化（银行存款从借方变贷方是常态），
  把它挪进科目表就会静默出错，所以恒定性是**逐科目核对**的，
  不恒定的字段自动留在行里。
* ``merge_zero`` —— 连续的零发生期压成一段 ``{from, to, months}``。
  **实测叠在科目表之上是负收益**（107 行：+81 B —— 删行省下的字节 ≈
  描述这些段本身的字节），而且多一个还原步骤；保留它是因为
  「一句话说清这 12 个月没动」比 12 行一模一样的噪音**更好读**，而不是更省。

**默认三层全开**（``compress="full"``）。三档实测（逐期块，紧凑 JSON）：

* 107 条逐期行：行数组 35,347 B → ``columns`` 14,708 B（2.40×）→
  ``full`` **9,771 B（3.62×）**；
* 押金单科目 12 期全零：行数组 4,081 B → ``columns`` 460 B（8.87×）→
  ``full`` **429 B（9.51×）**。

**``full`` 反而比 ``columns`` 更小** —— 省体积的大头是 ``normalize``
（科目级属性只存一份），不是 ``merge_zero``。要**行数组原样**用
``compress="none"``。
"""
from __future__ import annotations

from typing import Any, Optional, Sequence

__all__ = [
    "COMPRESS_MODES",
    "DEFAULT_ATTR_KEYS",
    "columnar",
    "compress_rows",
    "normalize_compress",
]

#: ``compress`` 参数的合法取值。
COMPRESS_MODES = ("full", "columns", "none")

#: 科目级属性的默认字段（**不含 side** —— 方向会随期变）。
DEFAULT_ATTR_KEYS = ("code", "name", "path", "category", "category_name")


def _is_zero(value: Any) -> bool:
    """金额是不是 0（字符串、Decimal、数字都认）。"""
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    try:
        from decimal import Decimal, InvalidOperation

        return Decimal(str(value)) == 0
    except (InvalidOperation, ValueError, ArithmeticError):
        return False


def columnar(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """把一列行压成列式：每列要么是标量，要么是等长数组。

    ``[{a:1,b:2},{a:1,b:3}]`` → ``{"a": 1, "b": [2, 3]}``
    （``a`` 这一列所有行相同 → 折叠成标量；``b`` 变化 → 数组）。

    空输入返回空字典；**行数不变、字段不少** —— 这是无损压缩的前提。
    """
    if not rows:
        return {}
    out: dict[str, Any] = {}
    for key in rows[0].keys():
        values = [row.get(key) for row in rows]
        first = values[0]
        # **值本身是列表的列不折叠成标量** —— 那样「这一列是数组」和
        # 「这一列的值是个列表」就分不清了（对手方科目列就是这种：
        # counterparty_subjects 每行是一个列表）。折叠只对**标量**列做，
        # 这样格式才是无歧义的：标量列 = 一个值，数组列 = 长度=行数的数组。
        if (not isinstance(first, (list, tuple))
                and all(value == first for value in values)):
            out[key] = first
        else:
            out[key] = values
    return out


def _row_is_zero(row: dict[str, Any], amount_keys: Sequence[str]) -> bool:
    if row.get("zero_activity") is False:
        return False
    if "entries" in row and int(row.get("entries") or 0) > 0:
        return False
    if "count" in row and int(row.get("count") or 0) > 0:
        return False
    return all(_is_zero(row.get(key)) for key in amount_keys)


def _zero_run_payload(subject_id: Any, rows: Sequence[dict[str, Any]],
                      period_key: str) -> dict[str, Any]:
    """连续零发生期压成一段。调用方保证 rows 已按科目分组且组内按期序排好。"""
    payload: dict[str, Any] = {
        "from": rows[0].get(period_key),
        "to": rows[-1].get(period_key),
        "months": len(rows),
        "zero_activity": True,
    }
    if subject_id is not None:
        payload["subject_id"] = subject_id
    # **期初/期末余额**：零发生期的余额与上一期相同 —— 写进去，
    # 免得调用方以为「这段没有数」。
    for key in ("opening", "closing", "side"):
        if key in rows[0]:
            payload[key] = rows[0][key]
    return payload


def normalize_compress(
    rows: Sequence[dict[str, Any]],
    *,
    subject_key: str = "subject_id",
    period_key: Optional[str] = None,
    amount_keys: Sequence[str] = (),
    attr_keys: Sequence[str] = DEFAULT_ATTR_KEYS,
    normalize: bool = False,
    merge_zero: bool = False,
) -> dict[str, Any]:
    """把一组行压成「列式 + 科目表 + 零发生段」的可还原结构。

    返回::

        {
          "rows": {列名: 标量|数组},          # 列式（merge_zero 时只含有发生的期）
          "subject_meta": {subject_id: {...}}, # normalize 时才有
          "zero_period_runs": [ {...} ],       # merge_zero 时才有
          "counts": {total_rows, row_count, zero_months, subjects, check},
        }

    ``counts.check`` 是**行数守恒核对**：``row_count + zero_months == total_rows``。
    它是给人看的 —— 展开零发生段之后行数必须对得上，对不上说明读错了。

    **恒定性逐科目核对**：某个属性在这个科目自己的行里恒定，才挪进科目表；
    否则留在行里。（``side`` 就会这样 —— 余额方向会随期变。）
    """
    total_rows = len(rows)
    result: dict[str, Any] = {
        "rows": {},
        "subject_meta": {},
        "zero_period_runs": [],
        "counts": {
            "total_rows": total_rows,
            "row_count": total_rows,
            "zero_months": 0,
            "subjects": 0,
            "check": True,
        },
    }
    if not rows:
        return result

    subject_meta: dict[str, Any] = {}
    stable_attrs: dict[str, set] = {}
    row_keys: list[str] = []
    seen_keys: set = set()

    groups: dict[Any, list[dict[str, Any]]] = {}
    for row in rows:
        sid = row.get(subject_key)
        groups.setdefault(sid, []).append(row)
        for key in row.keys():
            if key not in seen_keys:
                seen_keys.add(key)
                row_keys.append(key)

    # **逐科目核对属性恒定性** —— 恒定的进科目表，不恒定的留在行里。
    for sid, group in groups.items():
        attrs: dict[str, Any] = {}
        stable: set = set()
        for key in attr_keys:
            if key not in group[0]:
                continue
            values = [row.get(key) for row in group]
            if all(value == values[0] for value in values):
                stable.add(key)
            attrs[key] = group[0].get(key)
        # **没有科目键的行**（单科目明细账的逐期行就是这种）不进科目表 ——
        # 否则会造出一个 `None` 之类的假键。分组仍然保留，零发生段照样能合。
        if sid is not None:
            subject_meta[str(sid)] = attrs
        stable_attrs[str(sid)] = stable

    kept: list[dict[str, Any]] = list(rows)
    runs: list[dict[str, Any]] = []
    if merge_zero and period_key and amount_keys:
        kept = []
        for sid, group in groups.items():
            ordered = sorted(group, key=lambda r: str(r.get(period_key) or ""))
            i = 0
            while i < len(ordered):
                is_zero = _row_is_zero(ordered[i], amount_keys)
                j = i + 1
                while j < len(ordered):
                    if _row_is_zero(ordered[j], amount_keys) != is_zero:
                        break
                    j += 1
                if is_zero:
                    runs.append(_zero_run_payload(sid, ordered[i:j], period_key))
                else:
                    kept.extend(ordered[i:j])
                i = j

    # 行里要留哪些字段：全部字段，减去被规范化进科目表的恒定属性。
    keep_keys: list[str] = []
    for key in row_keys:
        if normalize and key in attr_keys:
            # 只有**每个科目都恒定**的属性才整体挪走；否则留在行里。
            if all(key in stable_attrs.get(str(sid), set()) for sid in groups):
                continue
        keep_keys.append(key)

    result["rows"] = columnar([{k: row.get(k) for k in keep_keys} for row in kept])
    if normalize:
        result["subject_meta"] = subject_meta
    result["zero_period_runs"] = runs
    zero_months = sum(int(run.get("months") or 0) for run in runs)
    result["counts"] = {
        "total_rows": total_rows,
        "row_count": len(kept),
        "zero_months": zero_months,
        "subjects": len(groups),
        "check": len(kept) + zero_months == total_rows,
    }
    return result


def compress_rows(
    rows: Sequence[dict[str, Any]],
    *,
    mode: str = "full",
    subject_key: str = "subject_id",
    period_key: Optional[str] = None,
    amount_keys: Sequence[str] = (),
    attr_keys: Sequence[str] = DEFAULT_ATTR_KEYS,
) -> dict[str, Any]:
    """按 ``mode`` 选层，产出可还原的压缩结构。

    * ``full`` —— 列式 + 规范化 + 零发生段（默认；实测比 ``columns`` **更小**）
    * ``columns`` —— 只列式（没有还原步骤，但少了科目表这一层压缩）
    * ``none`` —— 不压缩，返回原样的行数组
    """
    if mode == "none":
        return {"rows": list(rows)}
    if mode == "columns":
        return {"rows": columnar(rows)}
    return normalize_compress(
        rows,
        subject_key=subject_key,
        period_key=period_key,
        amount_keys=amount_keys,
        attr_keys=attr_keys,
        normalize=True,
        merge_zero=True,
    )
