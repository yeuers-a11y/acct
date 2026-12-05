"""2026-12-05 第 5 轮之后补的一处更正 + **返回体压缩**（用户提出）。

触发点是用户的一句追问：「假如 1-6 月没有任何发生额，调用回复会不会把 1-6 月
各月的数据都列一遍，造成只有月份不同，但数据一模一样」。

复核下来是**真的会**，而且比表面更绕：

* ``ledger_balance(group_by_period=true)`` 的逐期行，过滤条件是
  「期初/期末/发生额有没有非零」—— 所以**挂着余额**的科目（押金、应收应付）
  零发生期照样整期出现，实测押金科目 2026 全年 **12 行逐字相同**；
* 而同一工具对收入类科目**不列**零发生期（结转后 closing=0 被过滤掉）——
  同一件事，出不出现在返回里取决于该科目余额是不是 0，没有规律可循；
* 第 4 轮我写进说明的那句「没有分录的期间整期不出现」**是假的**
  （已连同钉住它的用例一起更正）。

这一轮做两件事：

1. **让零发生期可见**：逐期行给 ``entries``（该期该科目的**真实分录条数**）与
   ``zero_activity``；说明改成按实际行为说。
2. **返回体压缩**：新增 ``app/mcp/compress.py``（列式 + 常量折叠 + 科目表 +
   零发生段），实测 107 行逐期行从 28 KB 降到 7~12 KB。

**为什么不做 zip 式压缩** —— 实测：字典化 1.03×（小样本负收益）、游程
1.00×（真实数据里没有相邻完全相同的行），根因是 JSON 的重复不是字节流上的
连续重复，而是「同一列的值在每行重复」—— 该压的是列间重复。
"""
from __future__ import annotations

import pytest

from app.mcp.compress import columnar, compress_rows, normalize_compress
from tests.mcp_helpers import (call_tool, make_principal, period_rows_of,
                               rows_of)


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


# --------------------------------------------------------------------- 1. 零发生期可见


def test_逐期行带真实分录条数与零发生标记(db, book, make_voucher, principal):
    """零发生期照样出现时，要能一眼看出「这期该科目没分录」。

    判据是**真实分录条数**，不是净发生额 —— 红字冲销可能净额为零但有分录。
    """
    make_voucher("2026-03-08", dr=[("5001", "100.00", "收入")],
                 cr=[("1002", "100.00", "收款")], posted=True)
    out = call_tool("ledger_balance", principal, book_id=book.id,
                    from_period_code="2026-01", period_code="2026-12",
                    code_prefix="1002", group_by_period=True)
    rows = period_rows_of(out)
    assert rows, "逐期行不该是空的"
    for row in rows:
        assert "entries" in row, row
        assert "zero_activity" in row, row
        assert isinstance(row["entries"], int)
        # **两者必须一致**：零发生 ⟺ 没有分录
        assert row["zero_activity"] == (row["entries"] == 0), row
    # 3 月有那笔分录 → entries > 0
    march = [r for r in rows if r["period_code"] == "2026-03"]
    assert march and march[0]["entries"] > 0, rows
    # 余额挂着、但没有业务的月 → 照样出现，且标成零发生
    quiet = [r for r in rows if r["period_code"] not in ("2026-03",)]
    assert quiet, "余额挂着的科目，零发生期也应该照样出现"
    for row in quiet:
        assert row["zero_activity"] is True, row
        assert row["entries"] == 0, row


def test_逐期说明说的是真话(db, book, make_voucher, principal):
    """说明不能再承诺「零发生期整期不出现」—— 那是假话。"""
    make_voucher("2026-03-08", dr=[("5001", "100.00", "收入")],
                 cr=[("1002", "100.00", "收款")], posted=True)
    out = call_tool("ledger_balance", principal, book_id=book.id,
                    from_period_code="2026-01", code_prefix="1002",
                    group_by_period=True)
    notes = out["notes"]
    assert not any("整期不出现" in n for n in notes), notes
    assert any("零发生期照样出现" in n for n in notes), notes
    assert any("entries" in n and "zero_activity" in n for n in notes), notes


# --------------------------------------------------------------------- 2. 压缩


def test_compress默认就是full(db, book, make_voucher, principal):
    """**默认档位是 full** —— 返回体默认就是压缩过的。

    默认压缩意味着调用方拿到的不是行数组，而是列式；所以
    ``rows`` / ``period_rows`` 默认是空的，数据在 ``*_compressed`` 里。
    要拿行数组得显式传 ``compress="none"``。
    """
    make_voucher("2026-03-08", dr=[("5001", "100.00", "收入")],
                 cr=[("1002", "100.00", "收款")], posted=True)
    out = call_tool("ledger_balance", principal, book_id=book.id,
                    period_code="2026-03", code_prefix="1002")
    assert not out.get("rows"), "默认压缩后 rows 要清空"
    assert out.get("rows_compressed"), "默认压缩后数据在 rows_compressed"
    # **数据没少**：还原出来的行与不压缩时逐字一致
    plain = call_tool("ledger_balance", principal, book_id=book.id,
                      period_code="2026-03", code_prefix="1002",
                      compress="none")
    assert plain["rows"], "compress=none 才是行数组"
    assert rows_of(out) == plain["rows"]


def test_compress_none才是行数组(db, book, make_voucher, principal):
    """``compress="none"`` = 完全不压缩，行为与加压缩之前一致。"""
    make_voucher("2026-03-08", dr=[("5001", "100.00", "收入")],
                 cr=[("1002", "100.00", "收款")], posted=True)
    out = call_tool("ledger_balance", principal, book_id=book.id,
                    period_code="2026-03", code_prefix="1002",
                    compress="none")
    assert out["rows"], "compress=none 时 rows 是行数组"
    assert not out.get("rows_compressed")


def test_compress列式行数不变字段不少(db, book, make_voucher, principal):
    """列式是**无损**的：行数不变、字段不少，只换排布。"""
    make_voucher("2026-03-08", dr=[("5001", "100.00", "收入")],
                 cr=[("1002", "100.00", "收款")], posted=True)
    plain = call_tool("ledger_balance", principal, book_id=book.id,
                      from_period_code="2026-01", period_code="2026-12",
                      code_prefix="1002", group_by_period=True)
    packed = call_tool("ledger_balance", principal, book_id=book.id,
                       from_period_code="2026-01", period_code="2026-12",
                       code_prefix="1002", group_by_period=True,
                       compress="columns")
    assert packed["rows"] == [], "压缩后 rows 要清空（与 tsv 同一范式）"
    assert not packed.get("period_rows"), "压缩后 period_rows 要清空"
    cols = packed["period_rows_compressed"]["rows"]
    original = period_rows_of(plain)
    # 每一列要么是标量（所有行相同），要么是长度=行数的数组
    for key, value in cols.items():
        if isinstance(value, list):
            assert len(value) == len(original), (key, len(value), len(original))
        else:
            assert all(r.get(key) == value for r in original), key
    # 字段一个不少（除压缩本身带来的两列）
    assert set(cols) >= {k for k in original[0]} - {"code", "name", "path",
                                                       "category", "category_name"}
    # 还原：按列拼回来，金额逐字对得上
    rebuilt = []
    for i in range(len(original)):
        rebuilt.append({k: (v[i] if isinstance(v, list) else v)
                        for k, v in cols.items()})
    for got, want in zip(rebuilt, original):
        for key in ("period_code", "opening", "debit", "credit", "closing"):
            assert got[key] == want[key], (key, got, want)


def test_compress_full行数守恒(db, book, make_voucher, principal):
    """full 档合并了零发生段 —— 必须给行数守恒核对数。"""
    make_voucher("2026-03-08", dr=[("5001", "100.00", "收入")],
                 cr=[("1002", "100.00", "收款")], posted=True)
    plain = call_tool("ledger_balance", principal, book_id=book.id,
                      from_period_code="2026-01", period_code="2026-12",
                      code_prefix="1002", group_by_period=True)
    packed = call_tool("ledger_balance", principal, book_id=book.id,
                       from_period_code="2026-01", period_code="2026-12",
                       code_prefix="1002", group_by_period=True,
                       compress="full")
    block = packed["period_rows_compressed"]
    counts = block["counts"]
    assert counts["total_rows"] == len(period_rows_of(plain))
    assert counts["check"] is True, counts
    assert counts["row_count"] + counts["zero_months"] == counts["total_rows"]
    for run in block["zero_period_runs"]:
        assert run["zero_activity"] is True
        assert run["months"] >= 1
        assert run["from"] <= run["to"]


def test_compress科目表不含随期变化的方向(db, book, make_voucher, principal):
    """``side``（期末余额方向）会随期变 —— 挪进科目表就是静默出错。"""
    make_voucher("2026-03-08", dr=[("5001", "100.00", "收入")],
                 cr=[("1002", "100.00", "收款")], posted=True)
    packed = call_tool("ledger_balance", principal, book_id=book.id,
                       from_period_code="2026-01", period_code="2026-12",
                       code_prefix="1002", group_by_period=True,
                       compress="full")
    block = packed["period_rows_compressed"]
    for meta in block["subject_meta"].values():
        assert "side" not in meta, meta
        assert "closing" not in meta, meta
    # 方向仍在行里（每一期各自的方向）
    assert "side" in block["rows"], block["rows"].keys()


def test_tsv逐期行进period_table(db, book, make_voucher, principal):
    """TSV 模式别把最占体积的逐期行留在 JSON 里。"""
    make_voucher("2026-03-08", dr=[("5001", "100.00", "收入")],
                 cr=[("1002", "100.00", "收款")], posted=True)
    out = call_tool("ledger_balance", principal, book_id=book.id,
                    from_period_code="2026-01", period_code="2026-12",
                    code_prefix="1002", group_by_period=True, format="tsv")
    assert not out.get("period_rows"), "tsv 模式逐期行要进 period_table"
    assert out.get("period_table"), "tsv 模式要有 period_table"
    head = out["period_table"].split("\n")[0]
    assert "period_code" in head and "entries" in head, head


# --------------------------------------------------------------------- 3. 压缩 helper


def test_columnar常量列折叠变标量():
    """所有行相同的列 → 标量；变化的列 → 等长数组。"""
    out = columnar([{"a": 1, "b": 2}, {"a": 1, "b": 3}])
    assert out == {"a": 1, "b": [2, 3]}, out
    assert columnar([]) == {}


def test_normalize_全部合并成零发生段时不崩():
    """**边界**：所有行都被合并时 rows 为空，不能崩（模拟里踩过这个坑）。"""
    rows = [{"subject_id": 1, "period_code": f"2026-{m:02d}",
             "debit": "0.00", "credit": "0.00", "side": "借"}
            for m in range(1, 13)]
    out = normalize_compress(rows, period_key="period_code",
                             amount_keys=("debit", "credit"),
                             normalize=True, merge_zero=True)
    assert out["rows"] == {}
    assert out["counts"]["row_count"] == 0
    assert out["counts"]["zero_months"] == 12
    assert out["counts"]["check"] is True
    assert out["zero_period_runs"][0]["from"] == "2026-01"
    assert out["zero_period_runs"][0]["to"] == "2026-12"


def test_normalize_方向随期变时不进科目表():
    """恒定性是**逐科目核对**的：side 变了就留在行里。"""
    rows = [
        {"subject_id": 1, "period_code": "2026-01", "side": "借",
         "code": "1002", "name": "银行存款"},
        {"subject_id": 1, "period_code": "2026-02", "side": "贷",
         "code": "1002", "name": "银行存款"},
    ]
    out = normalize_compress(rows, period_key="period_code",
                             amount_keys=(), normalize=True, merge_zero=False)
    assert "side" not in out["subject_meta"]["1"]
    assert "side" in out["rows"]
    # code/name 是恒定的 → 进科目表
    assert out["subject_meta"]["1"]["code"] == "1002"
    assert "code" not in out["rows"]


def test_normalize_没有科目键的行不进科目表():
    """单科目明细账的逐期行没有 subject_id —— 不能造出 `None` 之类的假键。"""
    rows = [{"month": "2026-01", "debit": "1.00", "credit": "0.00",
             "count": 1, "zero_activity": False}]
    out = normalize_compress(rows, period_key="month",
                             amount_keys=("debit", "credit"),
                             normalize=True, merge_zero=True)
    assert out["subject_meta"] == {}, out["subject_meta"]
    assert out["counts"]["check"] is True
    assert out["counts"]["row_count"] == 1


def test_compress_rows_档位分层():
    """none / columns / full 三档的形状必须不同且都可还原。"""
    rows = [{"subject_id": 1, "period_code": "2026-01", "debit": "0.00",
             "credit": "0.00"},
            {"subject_id": 1, "period_code": "2026-02", "debit": "10.00",
             "credit": "0.00"}]
    assert compress_rows(rows, mode="none")["rows"] == rows
    cols = compress_rows(rows, mode="columns")["rows"]
    assert cols["period_code"] == ["2026-01", "2026-02"]
    full = compress_rows(rows, mode="full", period_key="period_code",
                         amount_keys=("debit", "credit"))
    assert full["counts"]["check"] is True
    assert full["counts"]["zero_months"] == 1


# --------------------------------------------------------------------- 4. 默认档位钉在 schema 上


def test_压缩默认档位在运行时schema里就是full():
    """**默认档位必须让 agent 看得见** —— 运行时 schema 里写的就是 ``full``。

    只钉住行为还不够：agent 是靠 ``tools/list`` 里的入参 schema 判断
    「不传会怎样」的。schema 里写着「默认 none」而代码其实默认 full，
    agent 就会照旧信息做假设 —— 那正是本轮最典型的「说错话」。
    """
    import asyncio

    from app.mcp.server import mcp_server

    tools = {t.name: t for t in asyncio.run(mcp_server.list_tools())}
    for name in ("ledger_balance", "get_account_ledger_line"):
        prop = tools[name].input_schema["properties"]["compress"]
        assert prop["default"] == "full", (name, prop)
        assert set(prop["enum"]) == {"none", "columns", "full"}, (name, prop)


def test_工具说明里也写明默认是full():
    """说明里不能再留「none（默认）」—— 那是最先被读到的一句。"""
    import asyncio

    from app.mcp.server import mcp_server

    tools = {t.name: t for t in asyncio.run(mcp_server.list_tools())}
    for name in ("ledger_balance", "get_account_ledger_line"):
        description = tools[name].description or ""
        assert "none（默认）" not in description, name
        assert "默认 full" in description or "默认 **full**" in description, name

