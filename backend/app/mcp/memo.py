"""会话内记忆：同一个数据库会话里再问同一个问题，直接拿上次的答案。

**为什么只记一个会话、不跨请求。** 吊销、轮换、停用、加年度、结账之后，下一次
调用**必须**立刻按新状态判 —— 所以绝不做带 TTL 的跨请求缓存。MCP 每次工具调用
开一个会话、用完就关，会话就是这次调用的边界。

**为什么挂在 ``Session.info`` 上。** ``info`` 跟着会话生、跟着会话回收 —— 不需要
模块级字典、``id(db)`` 键、弱引用、全局锁与「超过 N 条清一遍」的阈值。从前
``caliber.all_periods`` 用的就是那一套：值里一度攥着会话的强引用，连调 120 次
字典涨到 120 条、一条都清不掉；改成弱引用后又得靠阈值与硬上限兜底。挂在会话上，
这些问题从结构上就不存在。

键里要带上区分答案的全部维度（主体 id、账套 id……）：同一个会话里问第二个账号、
第二本账，不能命中第一个的答案。``None`` 也是一个结论，同样记住。
"""
from __future__ import annotations

from typing import Callable, Hashable, TypeVar

from sqlalchemy.orm import Session

T = TypeVar("T")

#: ``Session.info`` 里放记忆的键。
SESSION_MEMO_KEY = "mcp_session_memo"


def session_memo(db, key: Hashable, compute: Callable[[], T]) -> T:
    """在 ``db`` 这个会话上记住 ``compute()`` 的结果；不是 ``Session`` 时不记。

    **只认 ``Session``。** ``Connection`` 也有 ``.info``，但它属于池里那条**物理
    连接**，会跟着连接活过一个又一个请求 —— 记在那上面就成了跨请求缓存。
    """
    if not isinstance(db, Session):
        return compute()
    info = db.info
    memo = info.setdefault(SESSION_MEMO_KEY, {})
    if key in memo:
        return memo[key]
    value = compute()
    memo[key] = value
    return value


def forget_session_memo(db) -> None:
    """丢掉 ``db`` 上记住的全部结论。**会话回滚后、还要接着用它时必须调。**

    回滚会把身份映射里的 ORM 对象全部置为过期，而记忆里攥着的正是这些对象
    （期间清单、当前期间……）：不清的话，下一次访问它们的属性会**逐个**回库
    重载 —— 期间清单 60 期就是 60 条 SELECT；其间若有期间被删，还会抛
    ``ObjectDeletedError``，且在这条会话上再也好不了。清掉后下一次按需整批重查。
    """
    if isinstance(db, Session):
        db.info.pop(SESSION_MEMO_KEY, None)


__all__ = ["SESSION_MEMO_KEY", "forget_session_memo", "session_memo"]
