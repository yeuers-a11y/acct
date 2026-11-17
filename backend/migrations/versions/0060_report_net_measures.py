"""存量报表公式改为净额口径：本期借/贷 → 本期金额，借/贷累计 → 本年累计。

Revision ID: 0060_report_net_measures
Revises: 0059_mcp_propose_default_on
Create Date: 2026-11-17

用户 2026-11-17 定的：报表公式不再单向取数。本期发生额统一用「本期金额」、
累计发生额统一用「本年累计」（按科目方向取正，且排除结转损益凭证），
存量模板里的公式一并改过来，不留给用户一张要自己逐格改的表。

改三类东西：

1. ``report_cell.formula`` 里**科目取数调用的第二个实参**（完整 ``科目(...)``
   与省掉函数名的简写 ``("编码","口径")`` 两种写法都认）。只改实参位置，
   公式里的文本字面量、地址、期间占位符原样保留 —— 判据是「字符串前面是
   逗号、再前面是科目调用的左括号」，不是全串替换。
2. ``report_col.kind``：``PERIOD_DEBIT`` / ``PERIOD_CREDIT`` → ``PERIOD_AMOUNT``。
   **必须跟着改**：列口径白名单只允许本列出现对应口径，留着旧 kind 的话，
   用户点开这张表改任何一格都会被保存期的一致性校验挡下来。
3. 列名恰好写成旧口径名的（「本期借方」等）一并改成新名 —— 标题写着
   「本期借方」而数已经是净额，正是这张表最容易读错的地方。

**不可逆**：改写后原方向信息就没了（同一列里的「借」与「贷」都会变成净额），
降级无法猜回原样，所以 downgrade 是空操作。
"""
from __future__ import annotations

import re

from alembic import op
from sqlalchemy import text

revision = "0060_report_net_measures"
down_revision = "0059_mcp_propose_default_on"
branch_labels = None
depends_on = None

#: 旧口径 -> 新口径。同一侧的「借」「贷」都落到同一个净额口径。
MEASURE_MAP = {
    "本期借方": "本期金额",
    "本期贷方": "本期金额",
    "借方累计": "本年累计",
    "贷方累计": "本年累计",
}

#: 科目取数的第二个实参。两个分支：
#:   * ``科目("编码","口径"``；
#:   * 省掉函数名的 ``("编码","口径"`` —— 前面不能是标识符字符，
#:     否则 ``IF ("甲","本期借方")`` 的第二个实参也会被当成口径
#:     （``(`` 前隔了空格，正则的后顾做不到「跳过空白再往前看」，所以在
#:     :func:`rewrite_formula` 里按位置判）。
_MEASURE_ARG = re.compile(
    r'(?P<head>(?:科目\s*\(\s*|\(\s*)(?P<q>["\'])[^"\'\\]*(?P=q)\s*,\s*)'
    r'(?P<q2>["\'])(?P<measure>' + "|".join(MEASURE_MAP) + r')(?P=q2)'
)
_IDENT = re.compile(r"[一-鿿A-Za-z0-9_]")

_LABEL_MAP = {"本期借方": "本期金额", "本期贷方": "本期金额",
              "借方累计": "本年累计", "贷方累计": "本年累计"}


def rewrite_formula(formula: str) -> str:
    """只改科目取数的第二个实参；其余逐字保留。"""
    formula = formula or ""

    def repl(match: re.Match) -> str:
        head = match.group("head")
        if not head.startswith("科目"):
            # 简写分支：前面的标识符可能是别的函数名（IF / 合计…），跳过空白看
            i = match.start("head") - 1
            while i >= 0 and formula[i].isspace():
                i -= 1
            if i >= 0 and _IDENT.match(formula[i]):
                return match.group(0)      # 不是科目取数，一个字都不动
        return head + match.group("q2") + MEASURE_MAP[match.group("measure")] + match.group("q2")

    return _MEASURE_ARG.sub(repl, formula)


def apply(conn) -> None:
    """对一条连接做完整改写（迁移与测试共用同一份实现）。"""
    rows = conn.execute(text(
        "SELECT id, formula FROM report_cell WHERE formula ~ :pat"
    ), {"pat": "|".join(MEASURE_MAP)}).fetchall()
    for cell_id, formula in rows:
        new = rewrite_formula(formula)
        if new != formula:
            conn.execute(text("UPDATE report_cell SET formula = :f WHERE id = :i"),
                         {"f": new, "i": cell_id})

    conn.execute(text(
        "UPDATE report_col SET kind = 'PERIOD_AMOUNT' "
        "WHERE kind IN ('PERIOD_DEBIT', 'PERIOD_CREDIT')"
    ))
    for old, new in _LABEL_MAP.items():
        conn.execute(text(
            "UPDATE report_col SET label = :new WHERE label = :old"
        ), {"old": old, "new": new})


def upgrade() -> None:
    apply(op.get_bind())


def downgrade() -> None:
    # 净额已经丢掉了原来的借/贷方向，猜不回去。数据迁移不可逆，明确不做。
    pass
