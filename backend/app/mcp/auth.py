"""MCP 令牌鉴权：签发、校验、吊销、轮换，以及账套可见性的解析。

**两条已拍板的语义**（用户 2026-10-21 定）：

1. **令牌绑定一个真实用户；该用户能访问哪些账套，用这个令牌的 agent 就
   只能访问哪些账套。** 令牌**不携带自己的账套范围** —— 可见性 100%
   来自 ``sys_user_book``。
2. **令牌永不过期。** 没有到期时间，不会因为时间自动失效。

合起来的效果是：**令牌 = 绑定用户权限的镜像**。用户侧的任何权限变化
（改角色、撤账套授权、停用账号），agent 侧**立刻同步** —— 因为每次调用
都重新查 ``UserBook`` 与 ``sys_user``，**不做跨请求缓存**（与
``core/deps.py`` 的 ``_link_or_403`` 同一个原则）。

**唯一的例外：「全局只读查询账号」**（``sys_user.is_readonly_all_books``，
2026-12-02 加的）。它可见**全部**账套 —— 包括以后新建的、不需任何设置；
可见性在 :func:`_book_rows` 里按**全集**现算，**不写授权行、不建钩子**。
可见性仍然只有**一个查询实现**，只是那一行的来源不同（不是授权表，是全集）。
它**只能读**：三条写路径共用的那道 fail-closed 前置筛
（:func:`_require_current_token_row`）按**账号类型**就拒了。

**默认只读。** 写入只有三条路：待审提案（``can_propose_*``）；被显式放开的
**报表模板改动**（``require_write_capability`` —— 全局开关 + 令牌是本人当前
那枚 + 账套 OWNER，见 ``app/mcp/tools/reports.py``）；以及被显式放开的
**共享卡核对关联**（同一道 ``require_write_capability``，见
``app/mcp/tools/sharedcard.py``）。

**凭据形态。**
明文 ``mcp_<token_urlsafe(32)>``，库里只存 ``sha256(明文)``。前缀只用于
识别与防呆（避免把登录 JWT 误当令牌），**摘要对完整字符串计算**。

用 SHA-256 而不是 PBKDF2：口令是用户自选的、低熵，必须用慢 KDF 拖慢离线
爆破；令牌是 256 位随机生成的，没有字典可撞，快散列正是正确选择。本仓对
这两类凭据已经区分处理（``core/security.py`` vs ``scheduler/service.py``），
MCP 令牌归入后者。
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import DB_INT_MAX
from app.models import Book, McpToken, SysUser, UserBook

from app.mcp.errors import (McpAuthError, McpBadRequest, McpForbiddenError,
                            McpRateLimited)
from app.mcp.memo import SESSION_MEMO_KEY, session_memo

#: 明文令牌前缀。只用于识别与防呆 —— 避免把登录 JWT 当成 MCP 令牌传进来
#: （那种情况会一路查库查不到，然后回一个「令牌无效」，排查方向全错）。
TOKEN_PREFIX = "mcp_"

#: 未授权时统一回这句。**不区分「不存在」「已吊销」「已过宽限期」「用户被
#: 停用」** —— 能区分的接口就是令牌状态的探测器。
UNAUTHORIZED_MESSAGE = "MCP 令牌无效或已失效"

#: 「全局只读查询账号」在**每一个**账套上的角色。取 ``VIEWER`` 而不是别的值，
#: 是为了让「它在任何账套上都不具写权限」这件事**用同一套既有语义表达**
#: （``core/deps.py::is_read_only`` 的白名单语义），而不是新造一个概念。
#:
#: **它只出现在「看得见哪些账套」的答案里**，不参与任何写入判定 ——
#: 写入那几处各自查 ``UserBook`` 行，查不到就 403（见
#: :func:`require_book_access` 的说明），另外三道写闸门共用的那道
#: fail-closed 前置筛（:func:`_require_current_token_row`）按**账号类型**
#: 拒。所以「只读」不靠这个常量保证，靠的是**标记本身**与**授权表零行**。
READONLY_ALL_BOOKS_ROLE = "VIEWER"


def generate_token() -> str:
    """生成一个新的明文令牌。"""
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def token_digest(value: str) -> str:
    """明文 → 库里存的那一串（``sha256`` 十六进制）。

    与 ``scheduler/service.py::secret_digest`` **同一套做法**。
    """
    return hashlib.sha256(value.encode()).hexdigest()


def digest_matches(value: str, expected: str) -> bool:
    """常数时间比对。"""
    return hmac.compare_digest(token_digest(value), expected or "")


def now_utc() -> datetime:
    """当前时间（带时区）。

    与库里的 ``DateTime(timezone=True)`` 对齐 —— 本项目的连接池把会话
    时区钉死成 UTC，所以从库里读回来的时间戳都是 UTC 的 aware 值。
    """
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------- 限流

#: 每小时调用计数：**每个用户一行**，在 ``mcp_rate_bucket``（UNLOGGED，迁移 0078）。
#:
#: **为什么在库里、不在进程内存里。** 生产多 worker，内存计数是每进程一份：
#: 实际上限是「配置值 × worker 数」，而且连接粘在哪个 worker 上，数出来就不一样
#: （2026-11-29 撞 600 那次，全小时的请求全记在同一个 worker 上）。限流是
#: 「令牌永不过期」前提下唯一的**事前**防线，口径必须只有一份。
#:
#: **为什么键是用户而不是令牌（审查 L-26）。** 键是令牌的话，同一个用户发
#: 10 枚令牌就能拿到 10 倍配额。键是用户：**换令牌不换桶**。
#:
#: **数的不只是工具调用**：协议层往返（``initialize`` / ``tools/list`` /
#: ``ping``）同样过鉴权、同样计一次数 —— 所以上限是 6000 而不是审计里看到的
#: 工具调用数量级。
#:
#: 一条语句完成「新窗口清零 / 同窗口加一」并拿回计数，没有读后写的竞态。
#:
#: **``synchronous_commit`` 也在这条语句里关**（``set_config(..., true)`` =
#: 只对本事务生效，与 ``SET LOCAL`` 同义）：计数行在 UNLOGGED 表里，提交不必
#: 等刷盘。从前是先单发一条 ``SET LOCAL`` 再发 upsert —— 每个请求白多一次往返。
#: CTE 标 ``MATERIALIZED`` 并被 ``FROM`` 引用，保证恰好求值一次、且先于插入。
#:
#: 两处共用这两段：单独计数（:func:`check_rate_limit`）与鉴权合并语句
#: （:data:`_AUTH_BUMP_SQL`）—— 计数口径只写一份。
_RATE_CFG_CTE = "_cfg AS MATERIALIZED (SELECT set_config('synchronous_commit', 'off', true))"
_RATE_UPSERT_TAIL = """
    ON CONFLICT (user_id) DO UPDATE SET
        calls = CASE WHEN mcp_rate_bucket.window_start = EXCLUDED.window_start
                     THEN mcp_rate_bucket.calls + 1 ELSE 1 END,
        window_start = EXCLUDED.window_start
    RETURNING calls"""
_RATE_BUMP_SQL = text(f"""
    WITH {_RATE_CFG_CTE}
    INSERT INTO mcp_rate_bucket (user_id, window_start, calls)
    SELECT :user_id, :window_start, 1 FROM _cfg{_RATE_UPSERT_TAIL}
""")


#: 「一次请求内不会变的结论」记在会话上（``app/mcp/memo.py``）。
#:
#: 一次写类调用里同一枚令牌的时效判据会被问好几遍（前置筛、领域层入口、冻结
#: 出参时各一遍），一次跨账套查询里「是不是全局只读账号」也会被问好几遍；而这些
#: 判据**在同一个事务快照里不可能变**。键里带主体 id。
_SESSION_MEMO_KEY = SESSION_MEMO_KEY
_session_memo = session_memo


def _readonly_flag_cached(db: Session, user_id: int) -> bool:
    """读账号类型标记，**同一次请求内**只查一次库。

    只取这一列：为一个布尔读整行 ``sys_user``（连密码哈希）是白搬数据，而且
    取完就丢的 ORM 对象也留不进身份映射，后面谁 ``db.get`` 照样再查一遍。
    """
    def compute() -> bool:
        return bool(db.scalar(
            select(SysUser.is_readonly_all_books).where(SysUser.id == user_id)
        ))

    return _session_memo(db, ("readonly_all_books", int(user_id)), compute)


def _token_current_cached(db: Session, token_id: Optional[int],
                          owner_user_id: int) -> Optional["McpToken"]:
    """查这枚令牌是不是本人现在在用的那枚，**同一次请求内**只查一次库。"""
    if token_id is None:
        return None
    return _session_memo(
        db, ("token_current", int(token_id), int(owner_user_id)),
        lambda: _token_is_current_uncached(db, token_id, owner_user_id))


def warm_token_current(
    db: Session,
    pairs: Iterable[tuple[Optional[int], int]],
) -> None:
    """一次请求内部批量预热多枚令牌的当前时效判断。

    列表可能引用许多不同来源令牌。逐枚调用 :func:`token_can_propose` 会按
    令牌数各查一次 ``mcp_token`` 与 ``sys_user``；这里只取两张表各一次，再
    用同一个 :func:`_token_is_current_row` 判据填进会话记忆。不跨请求复用，
    下次请求仍按最新库状态重判。
    """
    info = getattr(db, "info", None)
    if not isinstance(info, dict):
        return
    memo = info.setdefault(_SESSION_MEMO_KEY, {})
    pending = sorted({
        (int(token_id), int(owner_user_id))
        for token_id, owner_user_id in pairs
        if token_id is not None
        and ("token_current", int(token_id), int(owner_user_id)) not in memo
    })
    if not pending:
        return
    token_ids = sorted({token_id for token_id, _ in pending})
    tokens = {
        int(row.id): row
        for row in db.scalars(
            select(McpToken)
            .where(McpToken.id.in_(token_ids))
            .execution_options(populate_existing=True)
        ).all()
    }
    user_ids = sorted(
        {owner_user_id for _, owner_user_id in pending}
        | {int(row.user_id) for row in tokens.values()}
    )
    users = {
        int(row.id): row
        for row in db.scalars(
            select(SysUser)
            .where(SysUser.id.in_(user_ids))
            .execution_options(populate_existing=True)
        ).all()
    } if user_ids else {}
    for token_id, owner_user_id in pending:
        memo[("token_current", token_id, owner_user_id)] = _token_is_current_row(
            tokens.get(token_id),
            owner_user_id,
            users.get(owner_user_id),
        )


#: ``mcp_token.last_used_at`` 写库节流间隔（秒）：``unused_days`` 按天统计，
#: 60 秒内重复请求无需反复 UPDATE + COMMIT 同一行，避免并发调用在行锁上串行化。
_LAST_USED_MIN_INTERVAL = timedelta(seconds=60)


def check_rate_limit(user_id: int, limit: Optional[int] = None, *,
                     db: Optional[Session] = None) -> None:
    """每小时调用次数上限。超了抛 ``McpRateLimited``。

    窗口按**自然小时**对齐（``now`` 截断到整点）—— 固定窗口比滑动窗口便宜
    得多，而这里要的只是「一小时里别超过 N 次」这个量级的判断。

    ``db``：在调用方的会话里计数（不另借一条连接：池里只剩一条空闲时，另开
    会话的请求会卡满 ``pool_timeout``）。**计数由调用方提交**；语句内把本事务的
    ``synchronous_commit`` 关掉，提交不等刷盘。不传 ``db`` 时自己开一条短事务。

    鉴权中间件不走这里：它用 :func:`authenticate` 把校验与计数合成一条语句。
    """
    limit = _rate_limit_of(limit)
    if limit <= 0:
        return
    params = {"user_id": int(user_id), "window_start": _rate_window(now_utc())}
    if db is None:
        from app.core.db import SessionLocal

        with SessionLocal.begin() as own:
            count = int(own.execute(_RATE_BUMP_SQL, params).scalar_one())
    else:
        count = int(db.execute(_RATE_BUMP_SQL, params).scalar_one())
    _raise_if_over(count, limit)


def _rate_limit_of(limit: Optional[int]) -> int:
    return int(settings.mcp_max_calls_per_hour if limit is None else limit)


def _rate_window(now: datetime) -> datetime:
    """计数窗口：按自然小时对齐。"""
    return now.replace(minute=0, second=0, microsecond=0)


def _raise_if_over(count: int, limit: int) -> None:
    if count > limit:
        # 桶键恒为用户：换一枚令牌不换桶，所以文案只能是「该用户」。
        raise McpRateLimited(
            f"该用户本小时的调用次数已超过上限（{limit} 次），请稍后再试")


def reset_rate_limits() -> None:
    """清空计数（测试用）。"""
    from app.core.db import SessionLocal

    with SessionLocal.begin() as s:
        s.execute(text("DELETE FROM mcp_rate_bucket"))


# --------------------------------------------------------------------- 主体

@dataclass(frozen=True)
class McpPrincipal:
    """一次调用里的「谁」。"""

    user_id: int
    username: str
    token_id: int
    token_name: str
    #: ``None`` 表示未预取（单测直接构造时回退查库）；``True`` / ``False`` 由 ``verify_token`` 顺手带回。
    is_readonly_all_books: Optional[bool] = None

    def describe(self) -> dict:
        return {
            "user_id": self.user_id,
            "username": self.username,
            "token_id": self.token_id,
            "token_name": self.token_name,
        }


# --------------------------------------------------------------------- 校验

def extract_bearer(headers) -> Optional[str]:
    """从请求头里取出 ``Authorization: Bearer mcp_...`` 的令牌部分。"""
    raw = ""
    try:
        raw = headers.get("authorization") or headers.get("Authorization") or ""
    except AttributeError:  # pragma: no cover - 防御：传进来的不是映射
        return None
    raw = raw.strip()
    if not raw:
        return None
    lowered = raw.lower()
    if lowered.startswith("bearer "):
        raw = raw[7:].strip()
    if not raw:
        return None
    return raw


#: 令牌校验的**唯一一条 SQL**（判据、``last_used_at`` 节流写回都在里面）。
#:
#: 判据与从前的 Python 逐条判断逐字等价：令牌 ``enabled``、用户 ``active``、
#: 未吊销或仍在宽限期（``grace_until > now``；吊销了却没有宽限期 ⇒ NULL ⇒ 不通过）。
#: ``last_used_at`` 的节流写回是同一条语句里的数据修改 CTE —— PG 保证它恰好执行
#: 一次，不论主查询读不读它。
#:
#: **写回是尽力而为的（``SKIP LOCKED``）。** 这个时间戳只给管理面算「多久没用」
#: （按天、60 秒节流），晚一分钟写上无所谓；而鉴权在每个请求上跑。令牌行恰好被
#: 别处锁着时（同一枚令牌的另一个请求正在写回它），这一次直接跳过、不等 ——
#: 否则请求会攥着限流行锁排队，同一用户别的令牌也跟着被堵。限流计数不跳过：
#: 它必须一次不差。
#:
#: **为什么要收成一条。** 鉴权在**每一个** MCP 请求上跑（包括 ``tools/list`` 与
#: ``ping``）。从前是：查令牌 + 用户 → flush ``last_used_at`` → ``SET LOCAL`` →
#: 计数 upsert → 提交，五次往返；鉴权中间件现在在 autocommit 连接上跑
#: :data:`_AUTH_BUMP_SQL` 一条语句，连 ``BEGIN`` / ``COMMIT`` 都省了。
_AUTH_TOKEN_CTES = """
    _tok AS (
        SELECT t.id, t.name, t.user_id, u.username, u.is_readonly_all_books
        FROM mcp_token t JOIN sys_user u ON u.id = t.user_id
        WHERE t.token_hash = :digest AND t.enabled AND u.active
          AND (t.revoked_at IS NULL OR t.grace_until > :now)
    ),
    _touch AS (
        UPDATE mcp_token SET last_used_at = :now
        WHERE id IN (
            SELECT m.id FROM mcp_token m
            WHERE m.id IN (SELECT id FROM _tok)
              AND (m.last_used_at IS NULL OR m.last_used_at <= :touch_before)
            FOR UPDATE OF m SKIP LOCKED)
        RETURNING id
    )"""
_AUTH_SELECT = """
    SELECT _tok.id, _tok.name, _tok.user_id, _tok.username,
           _tok.is_readonly_all_books, {calls} AS calls
    FROM _tok"""

_AUTH_SQL = text(f"WITH {_AUTH_TOKEN_CTES}{_AUTH_SELECT.format(calls='NULL::integer')}")

#: 鉴权 + 限流计数合成一条：只有**通过校验**的令牌才计数（``FROM _tok``，
#: 与从前「先确认令牌是真的，再去数它用了几次」同一顺序）。
_AUTH_BUMP_SQL = text(f"""
    WITH {_AUTH_TOKEN_CTES},
    {_RATE_CFG_CTE},
    _bump AS (
        INSERT INTO mcp_rate_bucket (user_id, window_start, calls)
        SELECT _tok.user_id, :window_start, 1 FROM _tok, _cfg{_RATE_UPSERT_TAIL}
    ){_AUTH_SELECT.format(calls='(SELECT calls FROM _bump)')}
""")


def verify_token(db, raw: str) -> McpPrincipal:
    """校验一个明文令牌，返回调用主体（不计限流次数）。

    校验链（**每次调用都查库**，不做跨请求缓存）：

    1. 取出明文 → ``sha256`` → 按 ``token_hash`` 查 ``mcp_token``；
    2. 命中且 ``enabled`` 且（``revoked_at IS NULL`` 或 ``grace_until > now``）
       ⇒ 通过；否则 401；
    3. 取 ``user_id`` → 查 ``SysUser``：不存在或 ``active=False`` ⇒ 401。
       **用户停用立即作废其全部令牌** —— 这是「永不过期」前提下最不能少
       的一条；
    4. 顺手更新 ``last_used_at``（管理面靠它算 ``unused_days``；60 秒节流）。

    第 3 条是「永不过期」这个产品决定的**必要补偿**：令牌自己没有到期
    时间，那么「人走了、账号停了」这件事就必须由用户状态来表达。

    ``db`` 可以是 ``Session`` 也可以是 ``Connection``；写回 ``last_used_at``
    由调用方提交（autocommit 连接上即时生效）。
    """
    return _authenticate(db, raw, limit=0)


def authenticate(db, raw: str, *, limit: Optional[int] = None) -> McpPrincipal:
    """校验令牌**并**计一次限流（一条语句、一次往返）。鉴权中间件用它。

    超限抛 :class:`McpRateLimited` —— 超限那次同样算一次（与单独计数时一致）。
    ``limit`` 缺省取 ``settings.mcp_max_calls_per_hour``；``<= 0`` 不计数。
    """
    return _authenticate(db, raw, limit=_rate_limit_of(limit))


def _authenticate(db, raw: str, *, limit: int) -> McpPrincipal:
    if not raw or not raw.startswith(TOKEN_PREFIX):
        raise McpAuthError(UNAUTHORIZED_MESSAGE)

    now = now_utc()
    params = {"digest": token_digest(raw), "now": now,
              "touch_before": now - _LAST_USED_MIN_INTERVAL}
    if limit > 0:
        params["window_start"] = _rate_window(now)
        row = db.execute(_AUTH_BUMP_SQL, params).first()
    else:
        row = db.execute(_AUTH_SQL, params).first()
    if row is None:
        raise McpAuthError(UNAUTHORIZED_MESSAGE)
    if limit > 0:
        _raise_if_over(int(row.calls), limit)

    return McpPrincipal(
        user_id=row.user_id,
        username=row.username,
        token_id=row.id,
        token_name=row.name,
        is_readonly_all_books=bool(row.is_readonly_all_books),
    )


# --------------------------------------------------------------------- 账套

def require_book_access(db: Session, principal: McpPrincipal, book_id: int) -> UserBook:
    """这个主体能不能访问这个账套。

    **与业务 API 完全同一套判定**：查 ``UserBook(user_id, book_id)``，没有
    授权 ⇒ 403，文案与 ``core/deps.py`` 的 ``_link_or_403`` **逐字一致**
    （「没有该账套的访问权限」）。

    为什么可以复用同一套：本仓的权限事实只有一处 —— ``sys_user_book``。
    MCP 不另立一套「令牌账套范围」（那会是同一口径两份实现）。

    **每次调用都查**：不做跨请求缓存 —— 用户被撤授权后，agent 下一次调用
    就必须被挡住，不重启、不换令牌。

    **全局只读查询账号没有 ``UserBook`` 行**（它在授权表里一行都没有 ——
    它的可见范围是「全集」，不靠行来表达）。所以这里给它返回一条
    **合成的、不落库的** ``UserBook``：``role=VIEWER``。

    **为什么合成一条而不是返回 ``None``**：调用方要拿 ``link.role``
    （如 ``mcp_proposals.py`` 的提案回读），返回 ``None``
    会让它们各自去判「有没有行」—— 同一件事两处写法。对调用方来说，
    「这个主体在这个账套上是 VIEWER」就是全部事实。

    **合成行不会变成写入的通行证**：提案、账务动作、报表改动这三条写路径
    都**自己**查 ``UserBook``（提案 ``accounting/mcp_proposals.py``、
    账务动作 ``accounting/mcp_actions.py``、报表改动 ``reports/design.py``），
    查不到就 403 —— 那三条拿不到本函数合成的东西。共享卡关联/撤销不走这张
    表（它走 ``sharedcard_access``），所以只靠「零行」挡不住它；挡它的是
    :func:`_require_current_token_row` 那道按**账号类型**拒的前置筛。
    「只读」两道闸，都不依赖本函数放不放行。
    """
    if not 1 <= book_id <= DB_INT_MAX:
        raise McpBadRequest("账套编号超出数据库整数范围")
    if principal.is_readonly_all_books is True:
        book = db.get(Book, book_id)
        if book is None:
            from app.mcp.errors import McpNotFoundError

            raise McpNotFoundError("账套不存在")
        return _synthetic_readonly_link(principal.user_id, book_id)
    link = db.scalar(
        select(UserBook).where(
            UserBook.user_id == principal.user_id,
            UserBook.book_id == book_id,
        )
    )
    if link is None:
        if principal.is_readonly_all_books is None and is_readonly_all_books(db, principal.user_id):
            book = db.get(Book, book_id)
            if book is None:
                from app.mcp.errors import McpNotFoundError

                raise McpNotFoundError("账套不存在")
            return _synthetic_readonly_link(principal.user_id, book_id)
        raise McpForbiddenError("没有该账套的访问权限")
    return link


def _synthetic_readonly_link(user_id: int, book_id: int) -> UserBook:
    """给「全局只读查询账号」造一条**只存在于内存里**的授权行。

    **不落库**（不进 session、不 flush）—— 它只用于回答「这个主体在这个
    账套上是什么角色」，不是一次授权。授权表里始终没有这一行，
    所以任何依赖「授权表里有没有这行」的写入口都会挡住它。
    """
    return UserBook(user_id=user_id, book_id=book_id,
                    role=READONLY_ALL_BOOKS_ROLE)


def require_book_with_link(
    db: Session, principal: McpPrincipal, book_id: int
) -> tuple[Book, UserBook]:
    """账套授权 + 账套存在，**一次 JOIN 同时拿到账套与角色**。

    顺序与 ``core/deps.get_my_book`` 一致。需要 ``role`` 的
    调用方（如 ``accounting_context``）用这一个函数就够了；先
    :func:`require_book` 再 :func:`require_book_access` 会把 ``sys_user_book``
    连查两遍，而两份答案本来就出自同一条授权事实。
    """
    if not 1 <= book_id <= DB_INT_MAX:
        raise McpBadRequest("账套编号超出数据库整数范围")
    if principal.is_readonly_all_books is True:
        book = db.get(Book, book_id)
        if book is None:
            from app.mcp.errors import McpNotFoundError

            raise McpNotFoundError("账套不存在")
        return book, _synthetic_readonly_link(principal.user_id, book_id)
    pair = db.execute(
        select(UserBook, Book)
        .outerjoin(Book, Book.id == UserBook.book_id)
        .where(
            UserBook.user_id == principal.user_id,
            UserBook.book_id == book_id,
        )
    ).first()
    if pair is None:
        # 全局只读查询账号在授权表里没有行，但看得见所有账套。
        if principal.is_readonly_all_books is None and is_readonly_all_books(db, principal.user_id):
            book = db.get(Book, book_id)
            if book is None:
                from app.mcp.errors import McpNotFoundError

                raise McpNotFoundError("账套不存在")
            return book, _synthetic_readonly_link(principal.user_id, book_id)
        raise McpForbiddenError("没有该账套的访问权限")
    link, book = pair
    if book is None:
        from app.mcp.errors import McpNotFoundError

        raise McpNotFoundError("账套不存在")
    return book, link


def require_book(db: Session, principal: McpPrincipal, book_id: int) -> Book:
    """账套授权 + 账套存在（单次 JOIN 查询）。顺序与 ``core/deps.get_my_book`` 一致。"""
    return require_book_with_link(db, principal, book_id)[0]


def accessible_books(db: Session, principal: McpPrincipal) -> list[tuple[Book, str]]:
    """这个主体能访问的账套 + 各自角色。

    签发响应与管理面列表都回带它 —— 绑定一个 OWNER 的令牌意味着 agent
    能读该用户**所有**账套，签发人必须当场知情。
    """
    return _book_rows(db, principal.user_id, readonly_all=principal.is_readonly_all_books)


def _book_rows(db: Session, user_id: int, *, readonly_all: Optional[bool] = None) -> list[tuple[Book, str]]:
    """账套清单的**唯一一条查询**。

    可见性 100% 来自 ``sys_user_book``（见本模块开头的说明），所以
    「这个人能看哪些账套」这个问题只允许有一个查询实现 ——
    令牌签发时回给管理员看的那份、个人资料页回给本人看的那份、
    MCP 工具运行时判权限用的那一份，必须是同一套口径。

    **全局只读查询账号是唯一的例外分支**（``sys_user.is_readonly_all_books``）：
    它的可见账套是**全集**，角色恒为 VIEWER。放在这里而不是散在调用点，
    是为了守住「一个查询实现」这条 —— 分支一散，「谁能看哪些账套」就又变成
    了几份写法，而那次不一致是最难查的形态。

    **为什么全集而不是一张枚举清单**：枚举清单会和授权表形成两套口径，
    迟早对不上（``app/models/mcp.py`` 文件头论证过并否决掉的形状）。全集
    没有第二份清单可以跟它对账，也就没有对不上的可能。
    """
    is_ro = readonly_all if readonly_all is not None else is_readonly_all_books(db, user_id)
    if is_ro:
        books = db.scalars(
            select(Book).order_by(Book.company_name, Book.name)
        ).all()
        return [(book, READONLY_ALL_BOOKS_ROLE) for book in books]
    rows = db.execute(
        select(Book, UserBook.role)
        .join(UserBook, UserBook.book_id == Book.id)
        .where(UserBook.user_id == user_id)
        .order_by(UserBook.sort_order.asc().nulls_last(), Book.company_name, Book.name)
    ).all()
    return [(book, role) for book, role in rows]


def is_readonly_all_books(db: Session, user_id: int) -> bool:
    """这个账号是不是「全局只读查询账号」。

    **每次调用都查库，不做跨请求缓存** —— 与本模块其余判据同一纪律（改密/
    停用/撤授权必须立刻生效）。这一列改成 FALSE 的下一次调用就恢复成
    「按授权表看」。

    **同一次调用内**只查一次（见 :func:`_readonly_flag_cached`）：一次工具调用
    是在**同一个事务快照**里跑的，这个标记在调用中途不可能变，而它会被问
    好几遍（``accessible_books`` 一遍、每个查不到授权行的 ``require_book``
    又一遍）。缓存的作用域是**会话**，不是时间 —— 所以不引入任何「读到旧值」
    的窗口。

    **公开出来**，是因为工具层要**按账号类型说不同的话**：查询专用账号看到的
    是全集，它那句「撤授权后就看不见了」的提示对它是不成立的 ——
    说错的话，agent 会拿它当结论报给用户。
    """
    return _readonly_flag_cached(db, user_id)


def books_of_user(db: Session, user_id: int) -> list[dict]:
    """某个用户能访问的账套 + 各自角色（给界面看的形状）。

    与 :func:`accessible_books` **同一条查询**（见 :func:`_book_rows`）——
    同一口径两份实现迟早对不上，而对不上的那一次是「界面说能看、
    接口说不能」这种最难查的形态。
    """
    return [
        {
            "id": book.id,
            "name": book.name,
            "company_name": book.company_name,
            "role": role,
        }
        for book, role in _book_rows(db, user_id)
    ]


def token_state(row: McpToken) -> dict:
    """这个令牌此刻的状态。

    **界面上要能分开看的三件事**，混成一句「已失效」就没法处置了：

    * ``status == "grace"`` —— 轮换后的**宽限期内**：旧令牌**仍然可用**，
      到期自动失效。把它显示成「已吊销」会让人以为连接已经断了；
    * ``status == "revoked"`` —— 已吊销，下一次调用就 401；
    * ``status == "disabled"`` —— 软开关关着（记录与审计都还在）；
    * ``status == "active"`` —— 能用。

    ``unused_days`` 从来没用过是 ``None``（区别于「用过但很久没用」），
    管理面靠它一眼认出僵尸令牌。
    """
    now = now_utc()
    grace_until = row.grace_until
    in_grace = bool(grace_until is not None and row.revoked_at is not None
                    and grace_until > now)
    if in_grace:
        status = "grace"
    elif row.revoked_at is not None:
        status = "revoked"
    elif not row.enabled:
        status = "disabled"
    else:
        status = "active"
    return {
        "enabled": bool(row.enabled),
        "in_grace": in_grace,
        "status": status,
        "revoked_at": row.revoked_at,
        "grace_until": grace_until,
        "last_used_at": row.last_used_at,
        "unused_days": unused_days(row),
    }


def active_token_count(db: Session, user_id: int) -> int:
    """这个人现在有几枚**还能用**的令牌。

    **宽限期内的那枚算「还能用」** —— 它到宽限期结束才失效，在那之前
    agent 照样能用它调接口。把它漏掉，于是「上限 5 枚」会被宽限期里的
    旧令牌绕过。

    用来给自助签发设上限：令牌**永不过期**，于是「能铸出多少枚永久
    凭据」这件事必须有界 —— 否则一枚被偷走的会话令牌能铸出无穷多枚
    永久读凭据，而审计里只会留下一堆看不出所以然的记录。
    """
    from sqlalchemy import func, or_

    now = now_utc()
    return db.scalar(
        select(func.count()).select_from(McpToken).where(
            McpToken.user_id == user_id,
            McpToken.enabled.is_(True),
            or_(McpToken.revoked_at.is_(None), McpToken.grace_until > now),
        )
    ) or 0


# --------------------------------------------------------------------- 生命周期

def issue_token(db: Session, *, user: SysUser, name: str,
                created_by: str) -> tuple[McpToken, str]:
    """签发一个新令牌，返回 ``(行, 明文)``。

    **明文只在这里出现一次** —— 调用方负责把它回给管理员，之后库里只剩
    摘要，谁都拿不回明文。

    **「全局只读查询账号」的令牌一律没有提案能力。** 它在授权表里零行，
    领域层本来就会拒；但**能力位也要关** —— 两道各管一半：能力位管住
    「令牌自称能写」（签发响应里那句「可提提案」就是它），领域层管住
    「真要写时」。
    """
    plain = generate_token()
    只读账号 = bool(getattr(user, "is_readonly_all_books", False))
    row = McpToken(
        name=name,
        token_hash=token_digest(plain),
        user_id=user.id,
        enabled=True,
        created_by=created_by,
        can_propose_changes=not 只读账号,
        can_propose_accounting_changes=not 只读账号,
    )
    db.add(row)
    db.flush()
    return row, plain


def rotate_token(db: Session, row: McpToken, *,
                 created_by: str) -> tuple[McpToken, str]:
    """轮换一个令牌：签发新令牌，旧令牌进入宽限期。

    旧令牌在**宽限期内仍然可用**，到期自动失效（由 ``verify_token`` 比较
    ``grace_until`` 决定，不需要定时任务去清理）。

    这与 ``scheduler/service.py`` 的 ``rotate_trigger_secret`` 是同一个做法：
    保留 previous 密钥一段时间，避免调用方（这里是外部 agent）换密钥时
    断线。

    **只轮换「当前还能用」的令牌。** 已吊销（含宽限期内）或已停用的令牌
    不能再轮换 —— 否则 ``grace_until`` 一写，``verify_token`` 的两道检查
    全部通过，一枚已经处置掉的凭据就重新有效，吊销这道唯一的安全阀被绕过。
    要恢复访问请签发新令牌。

    **「能不能提提案」的能力位**在这里**显式继承**（方案 §6.1）：轮换换的是
    密钥，不是授权 —— 新密钥**默认只读**，但本人当初显式开过的那一枚的提案
    能力要搬过去，而且是**显式**搬（不是碰巧继承）。反过来，旧令牌进了宽限期
    就**不能再提提案**（见 :func:`require_propose_capability`）—— 宽限期只
    保留**查询**能力。
    """
    if row.revoked_at is not None or not row.enabled:
        raise ValueError("该令牌已吊销或已停用，不能轮换；请直接签发一枚新令牌")
    grace_days = max(0, int(settings.mcp_token_rotate_grace_days))
    row.revoked_at = now_utc()
    row.grace_until = now_utc() + timedelta(days=grace_days)
    db.flush()
    user = db.get(SysUser, row.user_id)
    new_row, plain = issue_token(db, user=user,
                                 name=row.name, created_by=created_by)
    # **显式继承**。``getattr`` 的兜底是「列还没落时按关闭处理」—— 提案能力
    # 默认必须是关的，缺列时静默放行才是事故。
    # **「全局只读查询账号」不带提案能力**：轮换也不能把它带回来。
    只读账号 = bool(getattr(user, "is_readonly_all_books", False))
    new_row.can_propose_changes = (not 只读账号) and bool(
        getattr(row, "can_propose_changes", False))
    new_row.can_propose_accounting_changes = (not 只读账号) and bool(
        getattr(row, "can_propose_accounting_changes", False))
    db.flush()
    return new_row, plain


def _token_is_current_uncached(db: Session, token_id: Optional[int],
                               owner_user_id: int) -> Optional[McpToken]:
    """这枚令牌是不是**本人现在在用的那枚** —— 查库的那一份真身。

    存在、归属本人、未停用、**未被吊销**、**不在轮换宽限期内**，
    且本人仍是有效账号。

    **宽限期只保留查询能力**这条判据只有这一份实现 —— 提案能力
    （:func:`token_can_propose`）与直接写入能力（:func:`token_can_write`）
    都从它这儿派生，不各写一遍；写两遍的话，改口的人只会改一份。
    """
    if token_id is None:
        return None
    row = db.get(McpToken, token_id)
    user = db.get(SysUser, row.user_id) if row is not None else None
    return _token_is_current_row(row, owner_user_id, user)


def _token_is_current_row(
    row: Optional[McpToken],
    owner_user_id: int,
    user: Optional[SysUser],
) -> Optional[McpToken]:
    """已取回令牌与账号行时的唯一时效判据。"""
    if row is None or row.user_id != owner_user_id:
        return None
    if not row.enabled or row.revoked_at is not None or row.grace_until is not None:
        return None
    if user is None or not user.active:
        return None
    return row


def _token_is_current(db: Session, token_id: Optional[int],
                      owner_user_id: int) -> Optional[McpToken]:
    """:func:`_token_is_current_uncached` 的**同一次请求内**缓存外壳。

    判据一个字节都没改 —— 只是同一次调用里问第二遍时不再重查一遍库。
    跨请求一律重查：吊销、轮换、停用必须立刻生效。
    """
    return _token_current_cached(db, token_id, owner_user_id)


def token_can_propose(db: Session, token_id: Optional[int],
                      owner_user_id: int) -> bool:
    """这枚令牌**现在**能不能提修改提案 —— **判据只有这一份**（方案 §6.1）。

    令牌存在、``enabled``、**未被吊销**、**不在轮换宽限期内**、
    ``can_propose_changes`` 为真，**且绑定用户仍是有效账号**。

    比 ``verify_token`` 更严 —— 那个允许轮换后的宽限期令牌继续
    **查询**；但宽限期只保留原查询能力，不能新提案，也不能执行旧提案。

    **为什么连 owner 与用户有效性一起判**：提案是「本人」的事 ——
    令牌易主（换人绑定）或者本人已被停用，都不该再能提、能执行。
    领域层（``accounting/mcp_proposals``）与 MCP 前置筛调的是**同一个**函数。
    """
    row = _token_is_current(db, token_id, owner_user_id)
    return row is not None and bool(getattr(row, "can_propose_changes", False))


def token_can_write(db: Session, token_id: Optional[int],
                    owner_user_id: int) -> bool:
    """这枚令牌**现在**能不能**直接写**业务数据（不走提案、不等审批）。

    与 :func:`token_can_propose` 同一套强谓词（本人当前那枚密钥、没停用、
    没吊销、**不在轮换宽限期内**、本人账号有效），**只少一条能力位**。

    **为什么不看 ``can_propose_changes``。** 那个能力位管的是「能不能提交
    待审提案」；而报表改动**不需要二次审批**（用户 2026-11-19 定的）——
    它不是提案，不该被提案的开关管着。真正拦住它的是另外三道：全局功能
    开关、账套 OWNER 角色、以及这里这一条（**轮换宽限期的旧密钥不写**）。
    """
    return _token_is_current(db, token_id, owner_user_id) is not None


def token_can_propose_accounting(db: Session, token_id: Optional[int],
                                 owner_user_id: int) -> bool:
    """这枚令牌**现在**能不能提第二阶段账务变更提案。

    与 :func:`token_can_propose` 同一套强谓词（经 :func:`_token_is_current`），
    只把能力位换成 ``can_propose_accounting_changes``。两个能力位**互不蕴含**：
    首期凭证提案能力不会隐式扩成第二阶段，只开第二阶段也不会放开首期动作。
    """
    row = _token_is_current(db, token_id, owner_user_id)
    return row is not None and bool(getattr(row, "can_propose_accounting_changes", False))


def _require_current_token_row(
    db: Session,
    principal: McpPrincipal,
    *,
    subject: str,
    capability_attr: Optional[str] = None,
    capability_label: Optional[str] = None,
) -> McpToken:
    """写/提案前置筛的共同路径：分情况给出可读拒绝原因。"""
    # **「全局只读查询账号」一律写不了** —— 这一道**不看它有没有授权行**。
    #
    # 领域层那道结构保证（查 ``sys_user_book``，查不到就 403）的前提是**零行**；
    # 标记若被搬到已有 OWNER 行的账号上，那道就形同虚设 —— 尤其报表改动
    # 这一路**根本不看能力位**（:func:`require_write_capability` 只校验令牌
    # 时效），它认的是授权表里那行 OWNER。所以这里再钉一道，与行数无关：
    # 标记本身就是「写不了」的判据，**不依赖授权表长什么样**。
    if is_readonly_all_books(db, principal.user_id):
        raise McpForbiddenError(
            f"该 MCP 密钥绑定的账号是「全局只读查询账号」，不能{subject}")
    row = db.get(McpToken, principal.token_id)
    if row is not None and row.user_id == principal.user_id:
        if not row.enabled:
            raise McpForbiddenError(f"该 MCP 密钥当前不能{subject}")
        if row.revoked_at is not None or row.grace_until is not None:
            raise McpForbiddenError(
                f"该 MCP 密钥已被吊销或处于轮换宽限期内，不能{subject}")
        if capability_attr and not getattr(row, capability_attr, False):
            raise McpForbiddenError(
                f"该 MCP 密钥没有「{capability_label or subject}」的能力"
                "（请本人在「外部拓展」页为这枚密钥开启）")
    return row


def require_propose_capability(db: Session, principal: McpPrincipal) -> McpToken:
    """这枚令牌**现在**能不能提修改提案。

    **判据只有这一份**（方案 §6.1），实现在 :func:`token_can_propose` ——
    MCP 前置筛与领域层（``accounting/mcp_proposals``）调的是同一个函数，
    不是两份写法相同的代码。

    **为什么宽限期也不行**：宽限期是**轮换**的语义 —— 旧密钥在宽限期内仍可
    **查询**（免得 agent 换密钥时断线），但它已经不是本人现在在用的那枚凭据
    了。让它继续能提提案，等于「换密钥」没有真正收回旧密钥的写能力。

    **为什么放在这里**：MCP 侧要有一道 fail-closed **前置筛** —— 权威判据在
    领域层（``accounting/mcp_proposals``），但前置筛保证「宽限期里的旧令牌」
    在链路最前面就被挡住。
    """
    row = _require_current_token_row(
        db, principal, subject="提出修改提案",
        capability_attr="can_propose_changes",
        capability_label="提出修改提案")
    if not token_can_propose(db, principal.token_id, principal.user_id):
        raise McpForbiddenError("该 MCP 密钥当前不能提出修改提案")
    return row


def require_accounting_propose_capability(db: Session,
                                          principal: McpPrincipal) -> McpToken:
    """MCP 侧对第二阶段账务变更提案的 fail-closed 前置筛。

    权威判据仍在领域层（:func:`token_can_propose_accounting`），这里只是
    在链路最前面给出可读原因。
    """
    row = _require_current_token_row(
        db, principal, subject="提出账务变更提案",
        capability_attr="can_propose_accounting_changes",
        capability_label="提出账务变更提案")
    if not token_can_propose_accounting(db, principal.token_id, principal.user_id):
        raise McpForbiddenError("该 MCP 密钥当前不能提出账务变更提案")
    return row


def require_write_capability(db: Session, principal: McpPrincipal, *,
                             subject: str = "直接写入业务数据") -> McpToken:
    """MCP 侧对**直接写入**（不走提案、不等二次审批）的 fail-closed 前置筛。

    权威判据是 :func:`token_can_write`；这里只是在链路最前面给出**可读的
    原因** —— 「该密钥已被吊销」与「你没开这个功能」对用户是两回事。

    ``subject`` 是「要做什么」的说法，进文案（「该 MCP 密钥当前不能改动
    报表」）。
    """
    row = _require_current_token_row(db, principal, subject=subject)
    if not token_can_write(db, principal.token_id, principal.user_id):
        raise McpForbiddenError(f"该 MCP 密钥当前不能{subject}")
    return row


def revoke_token(db: Session, row: McpToken) -> None:
    """**立即吊销**：下一次调用就失效。

    ``grace_until`` 清空 —— 宽限期是「轮换」的语义，立即吊销不给宽限。
    """
    row.revoked_at = now_utc()
    row.grace_until = None
    row.enabled = False
    db.flush()


def revoke_user_tokens(db: Session, user_id: int) -> int:
    """批量吊销某个用户的全部令牌。返回吊销了几条。

    改密、离职、疑似泄漏时的标准处置。

    **这是管理面那一侧的语义**：吊销 = 标记失效，**记录留着**
    （谁在什么时候吊的，审计里查得到，而且轮换要用到「已吊销但还在宽限期」
    这个状态）。

    本人自助那一侧走的是**物理删除**（:func:`delete_user_tokens`）——
    两个动词、两种语义，不要混用。
    """
    rows = list(db.scalars(
        select(McpToken).where(McpToken.user_id == user_id)
    ).all())
    stamp = now_utc()
    for row in rows:
        row.revoked_at = stamp
        row.grace_until = None
        row.enabled = False
    db.flush()
    return len(rows)


def delete_token(db: Session, row: McpToken) -> None:
    """**物理删除**一枚令牌 —— 这一行从此不存在。

    **与「吊销」的区别**：吊销是**标记失效**（记录留着，审计查得到，
    轮换时旧令牌要靠它进宽限期）；删除是**连记录一起去掉**。

    **删了会怎样**：这枚令牌下一次调用立刻 401（校验链是「按摘要查库」，
    查不到就是查不到）。而**已经发生过的读取痕迹仍在** ——
    ``app/mcp/audit.py`` 的 ``mcp.read`` 审计记的是 ``user_id`` 与
    ``token_id``（字符串列，不随这一行消失），所以「谁读过账」查得到，
    丢的只是「这枚密钥曾经存在、现在被删了」这条管理痕迹。

    **本人自助这一侧就是它**：MCP 密钥是本人的私人凭据，怎么处置是本人的
    事，不留审计痕迹。
    """
    db.delete(row)
    db.flush()


def delete_user_tokens(db: Session, user_id: int) -> int:
    """**物理删除**某个用户的全部令牌。返回删了几条。

    本人自助的「全部删除」走这里。**任何状态的行都删** —— 包括管理员
    吊销过的那几枚：那一行对本人已经没有用处（管理员的吊销动作本身留在
    管理员那条审计里）。
    """
    rows = list(db.scalars(
        select(McpToken).where(McpToken.user_id == user_id)
    ).all())
    for row in rows:
        db.delete(row)
    db.flush()
    return len(rows)


def unused_days(row: McpToken) -> Optional[int]:
    """这个令牌多久没被用了。

    从来没用过 ⇒ ``None``（区别于「用过但很久没用」）。
    """
    if row.last_used_at is None:
        return None
    last = row.last_used_at
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return max(0, (now_utc() - last).days)


__all__ = [
    "McpPrincipal", "TOKEN_PREFIX", "UNAUTHORIZED_MESSAGE", "accessible_books",
    "active_token_count", "books_of_user", "check_rate_limit", "delete_token",
    "delete_user_tokens", "digest_matches", "extract_bearer", "generate_token",
    "issue_token", "is_readonly_all_books", "now_utc",
    "require_accounting_propose_capability",
    "require_book", "require_book_access", "require_book_with_link",
    "require_propose_capability", "require_write_capability",
    "reset_rate_limits", "revoke_token", "revoke_user_tokens", "rotate_token",
    "token_can_propose", "token_can_propose_accounting", "token_can_write",
    "token_digest", "token_state",
    "unused_days", "verify_token",
]
