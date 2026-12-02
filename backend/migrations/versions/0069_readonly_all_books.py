"""全局只读查询账号：给 sys_user 加一列标记。

Revision ID: 0069_readonly_all_books
Revises: 0068_book_aliases
Create Date: 2026-12-02

需求：发一枚「查询专用」的 MCP 密钥，能读**全部**账套（含以后新建的），
且**只读**。用它的人不参与日常记账，只在手机上查账目（给领导用）。

**为什么加在账号上而不是令牌上**
--------------------------------
令牌「不携带自己的账套范围」是本仓的既定决策（``app/models/mcp.py`` 文件头
与 ``app/mcp/auth.py`` 顶部各写了一遍），可见性 100% 来自「令牌绑定的那个
用户是谁」。加在账号上，「全账套只读」就是**一种账号角色**而不是令牌属性 ——
令牌仍然是绑定用户权限的镜像，既有语义一个字没动。

**为什么不是「枚举式账套范围」列**
----------------------------------
那一列会和 ``sys_user_book`` 形成两套可见性口径，迟早对不上（这正是
``app/models/mcp.py`` 文件头论证过并否决掉的形状）。这里的语义是**全集**：
没有第二份清单可以跟它对账，也就没有对不上的可能。

**只读有两道闸，两道都不许少**
--------------------------------
1. **这一列本身**就是「写不了」的判据：MCP 的三条写路径（提案、账务动作、
   报表改动，外加共享卡关联）共用一道 fail-closed 前置筛
   （``app/mcp/auth.py::_require_current_token_row``），标记在就拒。
   它**不依赖任何别的状态** —— 所以「标记被搬到已有 OWNER 授权行的账号
   上」这种破功也堵得住（报表改动尤其险：它不看令牌能力位）。
2. **授权表零行**：**提案、账务动作、报表改动**这三条写路径都要先
   ``select(UserBook)`` 拿到该账号在这个账套的授权行才继续
   （``accounting/mcp_proposals.py``、``accounting/mcp_actions.py``、
   ``reports/design.py``）。查询账号**没有** ``UserBook`` 行 ⇒ 那三条
   一律 403。**共享卡关联/撤销除外** —— 它走另一张授权表
   （``sharedcard_access``），挡它的只有第 1 道。

只有第 1 道的话，一次改库就把只读破掉；只有第 2 道的话，把标记挂到一个
有授权行的人身上就绕过去了。所以这一列回答「看得见哪些账套」**与**「一律
不写」，而「能不能拿到写权限」仍由授权表决定。

只加一列，默认 FALSE，不影响任何已有数据；使用 ``IF NOT EXISTS`` 保证可重放。
"""
from __future__ import annotations

from alembic import op

revision = "0069_readonly_all_books"
down_revision = "0068_book_aliases"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE sys_user "
        "ADD COLUMN IF NOT EXISTS "
        "is_readonly_all_books BOOLEAN NOT NULL DEFAULT FALSE"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE sys_user DROP COLUMN IF EXISTS is_readonly_all_books"
    )
