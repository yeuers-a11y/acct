"""共享卡对账 —— **宿主原生模块**。

**它解决的是什么问题**

用户有 10 个账套，用的其实是**同一张银行卡**（科目编码还不一样：有的账套记
100203，有的记 100206），而这张卡**只有一份对账单**。宿主那条流水对账线
处理不了这件事：它的对账单绑在「账套 × 科目 × 期间」上，一张卡在 10 个账套
各绑一次，每本账都会拿到**一份完整的流水** —— 用户在每本账各制一遍证，同一
笔钱被记 10 次；宿主余额对账也会拿半本账的账面余额去对整张卡的期末余额，红色
差额；其余账套的凭证在宿主里查无对账单，满屏假「存疑凭证」。

所以共享卡的对账单是**独立实体**：宿主那张表、那套口径、那个页面一行不改，
宿主只贡献**解析器**（列识别、方向判定、自检、PDF 的两路解析与 OCR 兜底），
这里负责跨账套的建模、归属与余额核对。

**它只对账，不制证**

这里做的是**核对**：把一行流水判给哪本账，再看「各账套记到这张卡上的数」
加起来对不对得上对账单。**它不替用户记账** —— 凭证在宿主那边怎么记、记到
哪个对方科目，是用户自己的账务决定；替用户猜一个对方科目记进去，既越权
又危险。所以这里没有「生成凭证」，也没有「对方科目」。

于是「少记了多少」这件事由**核对**来回答，而不是由这里去补：各账套该现金
科目的**本期净发生额**（账上实际动了多少）vs **归属到该账套的流水净额**
（按对账单该记多少），两者一减就是这本账差多少。

**职责边界**

* 这里：把一行流水判给哪本账、给这张卡记多少、在各账套之间怎么合计。
* 宿主：账套权限、凭证校验、事务、去重、来源追溯、解析口径。

**为什么科目存编码不存 id**：科目表每个年度各有一份，跨账套、跨年度的
``subject_id`` 根本不是一回事（迁移 0032）。存编码，各账套各自解析。

**为什么一行整行归属一个账套，不按金额拆**：宿主那条线的拆行（对方科目拆成
多份）是在**一本账内**拆「对方科目」；跨账套拆金额会把「一笔银行流水记到两个
账套」变成常态 —— 那既不可预期，也没法核对。整行归属，各账套记到这张卡上的
数加起来正好等于这张卡。

**它从前是插件**（2026-11-22 内化进宿主）。业务逻辑一行未改，变的是三样：
表名、上下文（``ctx`` 的实现）、路由挂在哪儿。插件平台撤掉之后，这里是宿主
的一部分 —— 宿主核心功能不再建立在一个可以随时被停用的插件上。
"""
from __future__ import annotations

import json
import hashlib
from datetime import date, timedelta
from decimal import Decimal, DecimalException, InvalidOperation
from typing import Annotated, Any

from fastapi import Depends, File, HTTPException, Path, Query, Request, UploadFile
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError

from app.core.business_time import business_today
from app.core.db import begin_repeatable_read
from app.core.deps import DB_INT_MAX
from app.core.money import money_str
from app.core.version_cache import cached_response
from app.accounting.subject_code_locks import lock_subject_code_configuration
from app.sharedcard.ctx import Ctx, ctx_dep
from app.sharedcard.fields import object_of, text_list_of

#: 路径与查询参数里的数据库编号范围。
#:
#: 共享卡路由由 :class:`app.sharedcard.api._Registrar` 动态注册，入口参数若只写
#: ``int``，超范围的整数会一路进 ORM 的 WHERE，PostgreSQL 抛 22003 后落成 500。
#: 用 ``Annotated`` 声明范围，FastAPI 在进入处理函数前就回 422；同时不改变路径
#: 参数「无默认值」的形状，``build_body_payload_wrapper`` 仍能正常分发 POST 请求体。
DbPathId = Annotated[int, Path(ge=1, le=DB_INT_MAX)]
DbQueryId = Annotated[int | None, Query(ge=1, le=DB_INT_MAX)]
#: 流水行分页偏移量允许 0（以及既有负数夹成 0 的兼容口径），但不能超过
#: PostgreSQL INTEGER；越界值若带到 ``OFFSET`` 会以数据库 22003 落成 500。
DbPageOffset = Annotated[int, Query(le=DB_INT_MAX)]
#: 核对组主键由 UUID 派生，是负数 / 正数皆可的 PostgreSQL BIGINT。
#: 不能套 int32，但超出有符号 64 位同样会让查询触发 22003。
DB_BIGINT_MIN = -(1 << 63)
DB_BIGINT_MAX = (1 << 63) - 1
DbGroupId = Annotated[int, Path(ge=DB_BIGINT_MIN, le=DB_BIGINT_MAX)]

CARD_TABLE = "sharedcard_card"
MEMBER_TABLE = "sharedcard_member"
#: **1.2.0 起归属规则整块下线** —— 这张表还在（迁移链不改），但插件不再读写它；
#: 遗留行由 :func:`delete_card` 清理。删卡时顺手清干净，别留孤儿行。
RULE_TABLE = "sharedcard_rule"
STMT_TABLE = "sharedcard_stmt"
ROW_TABLE = "sharedcard_row"
ALLOC_TABLE = "sharedcard_alloc"

#: 归属规则下线后，老页面再调规则接口时回的这一句。
RULES_GONE = ("归属规则这个功能已经下线了（1.2.0 起）："
              "每一行流水都要人工指定归属。")

#: 归属行的状态。
ALLOCATED = "ALLOCATED"        # 已归属（人工指定）
#: **初筛归属**（1.3.0 起）：由「按金额初筛」自动写下的归属。
#:
#: **为什么单独一个状态而不是复用 ``ALLOCATED``**：人工指定的归属是**人的决定**，
#: 初筛的归属是**机器从账上找到的证据**。两者的可信度不同，用户复核时看的
#: 也不一样 —— 前者要问「对不对」，后者要问「准不准」。混成一个状态，界面
#: 上就分不出哪些行还没被人看过。
PRESCREENED = "PRESCREENED"
#: **历史遗留状态**：1.0.0 的插件会制证，制成的行标成这个。
#: 1.1.0 起插件不再制证，但库里可能还有这种行 —— 它们的凭证在宿主那边**真的
#: 存在**，所以凡是会改变这些行归属或内容的动作都要先挡一下。
#: 这不是「另一套制证实现」，只是一道**安全闸**。
LEGACY_VOUCHERED = "VOUCHER_POSTED"

#: 一次读多少行。``ctx.data.read`` 单次上限 500，再多就被夹住。
PAGE = 500

#: ``where`` 里 ``in`` 的集合上限 —— 宿主那侧也是 200，超了直接 400。
IN_CHUNK = 200

#: **匹配月份范围**（1.4.0 起）存在对账单表的哪一列。
#:
#: 存**字符串**（``"2026-08,2026-09"``）而不是 JSON 数组：插件自有表的列
#: 类型在迁移里定死，字符串读出来就是字符串 —— 少一个「驱动有没有把 JSON
#: 反序列化」的不确定性，那类不确定性从来都不是插件该操心的事。
MATCH_MONTHS_COLUMN = "match_months"

#: **宿主那把尺子的两个窗口**（``app.bankstatement.allocate``）。
#:
#: **照抄宿主的默认值，不另设一套**：这两个数是宿主那条线定的
#: （7 天「已入账」/ 30 天「待复核」），插件自己写一份就会漂。
PRIMARY_WINDOW_DAYS = 7
REVIEW_WINDOW_DAYS = 30

#: 宿主能力的缺失清单。宿主还没提供共享卡对账所需的能力时，插件**明确拒绝**
#: 而不是让用户在某个空指针上摸黑。
_MISSING: list[str] = []
#: **可选能力**的缺失清单（1.3.0 起）。
#:
#: 这两条（``entry_match`` 按金额初筛、``export_xlsx`` 导出 Excel）是**后来才
#: 有**的宿主能力 —— 老宿主上没有。它们**不**进 :data:`_MISSING`：缺了它们，
#: 插件的其余功能（上传、归属、核对）全都照常用，只是初筛与导出这两件事
#: 做不了。宿主能力面是**加法**，不是一票否决。
_SOFT_MISSING: list[str] = []


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------

def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _money(value) -> str:
    """金额统一成两位小数的十进制字符串。

    **不用 float**：银行流水是钱的记录，对账要拿金额**相等**去判「是不是同一
    笔钱」，浮点在 0.1 + 0.2 这种地方会露馅。
    """
    value = _decimal(value)
    if value is None:
        return ""
    return money_str(value)


#: 共享卡可读取金额的相对量级上限。``cents()`` 把元乘 100 后限制在 1e30 分，
#: 这里保持同一分界；极端的有限指数即使能构造 Decimal，也不能进入格式化，
#: 否则 ``1e999999999999999999`` 会尝试展开成巨大字符串。
MAX_AMOUNT = Decimal("1e28")


def _decimal(value):
    """把任何进来的金额读成 Decimal；读不出来就返回 None，不猜。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, (int, float)):
        try:
            result = Decimal(str(value))
        except (DecimalException, ValueError, OverflowError):
            return None
    else:
        try:
            raw = _text(value).replace(",", "").replace("，", "")
            raw = raw.replace("¥", "").replace("￥", "").replace("元", "").strip()
            if not raw:
                return None
            result = Decimal(raw)
        except (DecimalException, ValueError, OverflowError):
            return None
    if not result.is_finite() or result > MAX_AMOUNT or result < -MAX_AMOUNT:
        return None
    return result


def _fail(message, status=422):
    raise HTTPException(status, message)


def _db_id(value, label: str = "编号") -> int:
    """把入口编号收在数据库 INTEGER 能表示的范围内。

    路由层已经用 FastAPI 的范围约束挡住越界值；这里兜住服务函数的直接调用方
    （内部桥接、MCP 工具等），避免把超范围整数带进 ORM 查询变成 500。
    """
    if type(value) is not int:
        _fail("%s无效。" % label)
    if not 1 <= value <= DB_INT_MAX:
        _fail("%s超出有效范围。" % label)
    return value


def _group_id(value, label: str = "核对组编号") -> int:
    """校验核对组的 BIGINT 主键范围，保留历史正数编号的兼容性。"""
    if type(value) is not int:
        _fail("%s无效。" % label)
    if not DB_BIGINT_MIN <= value <= DB_BIGINT_MAX:
        _fail("%s超出有效范围。" % label)
    return value


def _db_ids(value, label: str = "编号") -> list[int]:
    """校验请求体里的数据库主键列表，不把非法值带入 ORM 条件。"""
    if not isinstance(value, list) or any(
            type(item) is not int or not 1 <= item <= DB_INT_MAX
            for item in value):
        _fail("%s不合法。" % label)
    return value


def _str_ids(value, label: str = "编号") -> list[str]:
    """校验请求体里的字符串标识列表，避免非法元素在集合/映射处抛异常。"""
    if not isinstance(value, list) or any(
            not isinstance(item, str) for item in value):
        _fail("%s不合法。" % label)
    return value


def _lock_card(ctx: Ctx, card_id: int) -> None:
    """把同一张共享卡上的状态变更排成先后顺序。

    核对组、归属证据、对账单行和归属记录合起来才是一份完整工作台。只靠
    单行唯一约束，可以挡住同一笔流水被两组占用，却挡不住两个请求分别拿
    同一份旧快照改 HISTORY、合并或撤销整组。这里用请求事务级咨询锁，锁住
    从重建工作台到提交的整段判断；不同共享卡互不等待。
    """
    digest = hashlib.blake2b(
        f"sharedcard-card:{_db_id(card_id, '共享卡编号')}".encode("ascii"),
        digest_size=8,
    ).digest()
    key = int.from_bytes(digest, "big", signed=True)
    ctx.db.execute(select(func.pg_advisory_xact_lock(key)))


def _claim_conflict(exc: DBAPIError, message: str) -> None:
    """占用冲突是库里的一条唯一约束（23505），把它翻成 409。

    **只认这一种 sqlstate。** 批插入里任何一条数据库错误都会走到调用方的
    ``except DBAPIError``：把语句超时、连不上库也报成「已被另一核对组占用」，
    用户会去刷新重试，而真实原因一个字都没留下 —— 那是比 500 更坏的形态。
    其它错误原样上抛，交给 ``app/main.py`` 的 DBAPIError 处理器。
    """
    if getattr(exc.orig, "sqlstate", None) != "23505":
        raise exc
    _fail(message, 409)


def _detail(exc) -> str:
    """把宿主的报错翻成一句人话。

    **原话要留着**：宿主说「2026-09 不在本账套的会计期间范围内」，那是用户
    能照着改的话；插件自己改写成「失败了」只会让人再问一轮。
    """
    # **不用 getattr / hasattr**：插件后端既不许用反射原语（"字符串 → 属性
    # 访问"的入口），运行期的沙箱里也没有 hasattr 这个内建。直接取属性，
    # 取不到就走 except —— 这是沙箱里唯一合法的问法。
    try:
        detail = exc.detail
    except AttributeError:
        detail = None
    if detail is None:
        return str(exc)
    if isinstance(detail, dict):
        return _text(detail.get("message")) or str(detail)
    if isinstance(detail, list) and detail:
        first = detail[0]
        if isinstance(first, dict):
            return _text(first.get("msg")) or str(first)
        return str(first)
    return _text(detail) or str(exc)


def _require_caps():
    if _MISSING:
        _fail("宿主尚未提供共享卡对账所需的能力：%s。请升级宿主后再用这个插件。"
              % "、".join(_MISSING), 503)


def _jsonable(value):
    """把解析结果整成**能进 JSON 列**的形状。

    **金额存字符串**：JSON 里没有 Decimal，psycopg 碰到它会直接抛
    ``TypeError: Object of type Decimal is not JSON serializable``。
    存字符串也保住了精度 —— 走 float 会把 1.50 变成 1.5。
    """
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _parse_mapping(raw):
    """把查询参数里的列映射（JSON 文本）读成 ``{列名: 列号}``。

    没给就是 ``None`` —— 「没给映射」与「给了空映射」是两件事：前者用宿主
    的自动识别，后者是「用户说这张表没有可识别的列」。
    """
    if raw is None or raw == "":
        return None
    if isinstance(raw, dict):
        payload = raw
    else:
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            _fail("列映射不是合法的 JSON")
            return None
    if not isinstance(payload, dict) or not payload:
        _fail("列映射的格式不对")
    cleaned = {}
    for key, value in payload.items():
        if not isinstance(key, str) or type(value) is not int or value < 0:
            _fail("列映射的格式不对")
        cleaned[key] = value
    return cleaned


def _iso_date(value):
    raw = _text(value)
    if not raw:
        return None
    if len(raw) != 10 or raw[4] != "-" or raw[7] != "-":
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


# --------------------------------------------------------------------------
# 读插件自有表
# --------------------------------------------------------------------------

def _read_all(ctx, table: str, book_id=None, where=None, order_by=None, across_books=False):
    """把一张插件表读全（``data.read`` 单次上限 500，只能分页）。

    ``across_books`` —— **跨账套读**：范围是「当前用户有授权的全部账套」，
    由宿主按 ``UserBook`` 定死，插件改不掉（宿主 SDK 1.5.0 起有）。

    **只有真跨账套时才把这个参数发出去**：不跨账套的读一个参数都不多带，
    少一个「宿主不认的参数」就少一处出错的地方。
    """
    read_bulk = getattr(ctx.data, "read_bulk", None)
    if read_bulk is not None:
        return read_bulk(table, book_id=book_id, where=where,
                         order_by=order_by, across_books=across_books)
    rows = []
    offset = 0
    while True:
        extra = {"across_books": True} if across_books else {}
        chunk = ctx.data.read(table, book_id=book_id, where=where, order_by=order_by,
                              limit=PAGE, offset=offset, **extra)
        if not chunk:
            break
        rows.extend(chunk)
        offset += len(chunk)
        if len(chunk) < PAGE:
            break
    return rows


#: **跨账套读是宿主 SDK 1.5.0 起的能力**（``data.read(across_books=True)``），
#: 而这个包的 ``api_version`` 已经声明了 ``>=1.5.0``：装不上新宿主的插件，
#: 根本到不了运行期（宿主在**装的时候**就按区间挡了）。
#:
#: 所以这里**不做运行时探测**：那条「探测失败就退回按账套读」的分支在
#: 能装上的宿主上永远走不到 —— 留着就是一条没人走过的路。


def _book_rank(books):
    """账套在用户账套列表里的次序 —— 「从前按账套读一遍」时的那个次序。"""
    return {int(book["id"]): index for index, book in enumerate(books)}


def _book_only_key(books):
    """只按账套次序排（同一账套内部保持读出来的顺序）。"""
    rank = _book_rank(books)
    return lambda row: rank.get(int(row.get("book_id") or 0), len(rank))


def _read_across(ctx, table: str, books=None, where=None, order_by=None, sort_key=None):
    """跨账套读一张插件表。

    **为什么需要它**：插件自有表里，一行落在**某一本账**里（账套级备份才
    覆盖得到）。而跨账套的业务对象（一张共享卡横跨好几本账）只能
    「按账套读一遍再合并」—— 读几次就随账套数线性涨。宿主实测：一次
    工作台请求读 12 本账就是 12 次往返（外加每份对账单再读一遍归属，
    变成 N×M 次），而那些表**总共只有一百多行**。

    跨账套读的范围是「当前用户有授权的全部账套」—— **宿主定的**：
    它按 ``UserBook`` 算，插件既不能指定集合、也不能改写它（过滤条件
    只能在上头再收窄）。

    **顺序**：默认按「账套次序 + 行 id」—— 与从前「逐账套读再合并」逐字
    一致。模型里有些列表的顺序是从这份顺序来的（issue 的先后、归属证据
    的排列），顺序变了，界面上的东西就跟着变。调用方要别的顺序，
    自己传 ``sort_key``。
    """
    if books is None:
        books = _books(ctx)
    rows = _read_all(ctx, table, across_books=True, where=where, order_by=order_by)
    if sort_key is None:
        rank = _book_rank(books)
        sort_key = lambda row: (rank.get(int(row.get("book_id") or 0), len(rank)),
                                int(row.get("id") or 0))
    return sorted(rows, key=sort_key)


def _delete_rows(ctx, table: str, rows) -> int:
    """按账套分组批量删行，兼容没有 ``delete_many`` 的旧上下文。"""
    grouped: dict[int, list[int]] = {}
    for row in rows:
        book_id = int(row.get("book_id") or 0)
        if not book_id:
            continue
        grouped.setdefault(book_id, []).append(int(row["id"]))
    if not grouped:
        return 0
    bulk_delete = getattr(ctx.data, "delete_many", None)
    deleted = 0
    for book_id, ids in grouped.items():
        if bulk_delete is not None:
            result = bulk_delete(table, ids, book_id=book_id)
            deleted += int(result.get("deleted") or 0)
        else:
            for ident in ids:
                result = ctx.data.delete(table, ident, book_id=book_id)
                deleted += int(result.get("deleted") or 0)
    return deleted


def _update_rows(ctx, table: str, updates: list[dict], *, book_id: int) -> int:
    """批量更新流水行，兼容没有 ``update_many`` 的旧上下文。"""
    if not updates:
        return 0
    bulk_update = getattr(ctx.data, "update_many", None)
    if bulk_update is not None:
        result = bulk_update(table, updates, book_id=book_id)
        return int(result.get("updated") or 0)
    updated = 0
    for item in updates:
        payload = {key: value for key, value in item.items() if key != "id"}
        result = ctx.data.update(table, int(item["id"]), payload, book_id=book_id)
        updated += int(result.get("updated") or 0)
    return updated


def _books(ctx):
    """当前用户能访问的账套。

    插件是**用户级**授权，不绑定某一本账 —— 共享卡横跨好几本账，页面上要让
    用户选目标账套，不能只靠宿主顶部当前账套。
    """
    return ctx.book_list()


def _book_names(books):
    return {book["id"]: book for book in books}


def _card(ctx, card_id: int):
    """读一张卡 —— **读得到主人打开了「所有人可见」的卡**。

    卡表是用户作用域的表，宿主读的时候已经按当前用户收窄过了：私有卡与
    「这张卡不存在」是同一件事 —— 不说「这张卡存在但不归你」，免得把别人
    的卡片存在这件事本身也漏出去。

    可见 ≠ 可改：写操作一律走 :func:`_owned_card`，只有主人能动。
    """
    card_id = _db_id(card_id, "共享卡编号")
    rows = ctx.data.read(CARD_TABLE, where={"id": card_id}, limit=1)
    if not rows:
        # **404 而不是 422**：对调用者而言，这张卡**不存在**（他看不见它）。
        # 422 是「你的参数不对」—— 那会让调用方以为换个 id 重试就能拿到。
        _fail("这张共享卡不存在，或不属于你", 404)
    return rows[0]


def _owned_card(ctx, card_id: int):
    """读一张卡，并确认**当前用户是它的主人**（写操作用）。

    「所有人可见」只放开**看**：别人能看到、能对账，但不能改卡、加删成员、
    传拆对账单或改核对结论。这里用 403 而不是 404 —— 这张卡对他**是可见**的，
    说清「能看不能改」比假装它不存在更有用，也没有额外泄露（他本来就看得到）。
    """
    card = _card(ctx, card_id)
    if int(card.get("owner_user_id") or 0) != int(ctx.user.id):
        _fail("这张共享卡由其他人创建，你只能查看，不能修改。", 403)
    return card


def _cards(ctx):
    return ctx.data.read(CARD_TABLE, order_by="name")


def _members(ctx, card_id: int, books=None):
    """这张卡在**各账套**的成员。

    成员表是账套表，一行落在某本账里 —— 从前要**按账套读一遍**，
    读几次随账套数涨。现在跨账套一次读完（宿主不支持时退回按账套读）。

    ``books`` 只用来定**顺序**（与从前一致），不再决定范围。
    """
    return _read_across(ctx, MEMBER_TABLE, books=books, where={"card_id": int(card_id)})


def _ledger_months(ctx, members) -> list:
    """这张卡能导出**账面明细账**的月份 —— 各成员账套真实存在的会计期间。

    **月份只能来自账套自己的期间表**：账面明细账取的是**账上那一本**，与银行
    原件无关。所以一张**没有对账单**的卡照样有月份可导 —— 这一点是对账单那套
    流程给不了的（那份的月份是从对账单上取的）。

    各账套的账期**可以不一样**（有的账套用 4-4-5 财年），所以取**并集**：
    具体某本账缺哪几个月，导出时按那本账自己的期间表跳过并说明。
    """
    months = set()
    for member in members or []:
        if not member.get("enabled", True):
            continue
        book_id = int(member.get("book_id") or 0)
        if not book_id:
            continue
        try:
            periods = ctx.period_list(book_id)
        except HTTPException:
            # 账没了或没权限读了 —— 这一本的月份跳过，不让整张卡读不出来。
            continue
        for period in periods or []:
            months.add(_month_label(int(period.get("year") or 0),
                                    int(period.get("month") or 0)))
    return sorted(months)


def _allocs(ctx, stmt_id: int, books=None):
    """这一份对账单的归属行（跨账套）。

    归属天然跨账套，而归属表是账套表 —— 一行落在**它归属的那本账**里。
    """
    return _read_across(ctx, ALLOC_TABLE, books=books, where={"stmt_id": int(stmt_id)})


def _alloc_index(ctx, books=None):
    """所有归属行，按对账单分组 —— **一次读完**，不是逐份去读。

    **为什么值得单列一个函数**：归属表是账套表，一行落在它归属的那本账里，
    所以「按账套读」躲不掉。但**读几次**是可以选的：逐份对账单去读
    （每份再遍历全部账套）是 **N×M** 次；而这里只读 **M** 次
    （每本账一次），剩下的分组在内存里做。

    实测（生产）：12 份对账单 × 12 本账 = 144 次读，
    而归属表**总共只有 138 行** —— 读了一百多遍同一批数据。

    **语义不变**：这里读的是**每本账的全部归属行**（不带过滤），
    再按 ``stmt_id`` 分组 —— 与「逐份按 ``stmt_id`` 读」的结果**完全一致**，
    少的只是那 N×M 次往返。
    """
    grouped = defaultdict(list)
    for row in _read_across(ctx, ALLOC_TABLE, books=books):
        grouped[int(row["stmt_id"])].append(row)
    return grouped


def _stmt(ctx, stmt_id: int, books=None):
    """找一份对账单 —— **并且确认那张卡在你的可见范围里**（2.4.0 起）。

    它是**为这张共享卡上传的**，但存在**某一本账**的表里（存储位置）——
    所以要在用户能访问的账套里找。

    **为什么找到之后还要过一道「卡是不是你的」**：

    对账单表是**账套表** —— 宿主按「当前用户能访问的账套」过滤它。于是**能访问
    那本账的人**（哪怕不是卡的主人）本来就能读到这份对账单、重新解析它、给它
    做归属 —— 而共享卡从 2.4.0 起默认**私有**（归创建它的账号所有），主人
    也可以开「所有人可见」。不补这一道，「看不见的卡」就漏了后门：卡看不见，
    它挂在卡下的原件却看得见、动得了。

    所以凡是**拿到 stmt 就能做事**的地方（读明细、重新解析、归属、初筛、导出、
    改匹配月份、删除原件），都走这一个函数 —— 判据只有这一份。写操作再加
    一道 :func:`_owned_stmt`，可见不等于可改。
    """
    stmt_id = _db_id(stmt_id, "对账单编号")
    rows = _read_across(ctx, STMT_TABLE, books=books, where={"id": stmt_id})
    if not rows:
        _fail("这份对账单不存在或不在你能访问的账套里")
    stmt = rows[0]
    # 卡不在你的可见范围里 ⇒ 这份对账单也不在（读不到就与「不存在」同形）。
    _card(ctx, int(stmt.get("card_id") or 0))
    return stmt


def _owned_stmt(ctx, stmt_id: int, books=None):
    """找一份对账单，并确认**当前用户是那张卡的主人**（写操作用）。"""
    stmt = _stmt(ctx, stmt_id, books)
    _owned_card(ctx, int(stmt.get("card_id") or 0))
    return stmt


    # **翻页按主键读、按 ``seq`` 排**（2026-11-01）：``seq`` 只在**一份对账单内**
    # 唯一，一次读几十份时同一个 ``seq`` 有几十行并列，并列行的次序由数据库
    # 决定 —— 两次查询可以给出不同顺序，``offset/limit`` 翻页于是重复读到某些行、
    # 又漏掉另一些（行数不变，看着「行数对得上」，实际有重复也有缺失）。
    # 生产实测：30 份对账单 2189 行，按 ``seq`` 翻页 13 行重复、13 行漏掉。
    # 次序仍在 Python 里按 ``seq`` 排，模型看到的顺序与从前一致。
def _stmt_rows(ctx, stmt_id: int, books=None):
    """一份对账单的流水行（按 ``seq`` 排）。

    流水行表没有 ``card_id``，只有 ``stmt_id`` —— 但那不影响范围：
    每一行落在**它那份对账单所在的那本账**里，而 ``stmt_id`` 是主键，
    按它过滤读到的就是这一份的流水。
    """
    return _read_across(ctx, ROW_TABLE, books=books, where={"stmt_id": int(stmt_id)},
                        order_by="id", sort_key=lambda row: int(row.get("seq") or 0))


def _stmt_rows_many(ctx, statements, books=None):
    """若干份对账单的流水行 —— **一次读完**（``in`` 过滤），不是逐份去读。

    顺序与「逐份去读」一致（按对账单、再按 ``seq``）：模型里 issue 的
    先后就是从这份顺序来的，顺序变了界面就跟着变。
    """
    ids = [int(stmt["id"]) for stmt in statements]
    if not ids:
        return []
    if getattr(ctx.data, "read_bulk", None) is not None:
        collected = _read_across(ctx, ROW_TABLE, books=books,
                                 where={"stmt_id": {"in": ids}}, order_by="id",
                                 sort_key=lambda row: int(row.get("seq") or 0))
    else:
        collected = []
        for start in range(0, len(ids), IN_CHUNK):
            chunk = ids[start:start + IN_CHUNK]
            collected.extend(_read_across(ctx, ROW_TABLE, books=books,
                                          where={"stmt_id": {"in": chunk}}, order_by="id",
                                          sort_key=lambda row: int(row.get("seq") or 0)))
    by_stmt = defaultdict(list)
    for row in collected:
        by_stmt[int(row["stmt_id"])].append(row)
    out = []
    for stmt in statements:
        out.extend(by_stmt.get(int(stmt["id"]), []))
    return out


def _cash_prefixes(card) -> list[str]:
    """这张卡允许承载它的**一级科目编码**。

    默认 ``1001``（库存现金）与 ``1002``（银行存款）。

    **名字叫 prefixes，内容是一级科目**：它既是编码前缀（100201 的前缀就是
    1002），也是**该科目的一级科目编码** —— 插件判的是「这个科目的一级科目
    是不是白名单里的那几个」，不是「编码是不是以某个字符串开头」。
    """
    raw = _text(card.get("cash_prefixes")) or "1001,1002"
    return [item.strip() for item in raw.split(",") if item.strip()]


def _subject_roots(subjects) -> list[str]:
    """一份科目表里的**一级科目编码**。

    科目表是**树**（用友 4-2-2 编码：一级 4 位、二级 6 位、三级 8 位），
    但 ``ctx.subject_read`` 不给 ``parent_id`` —— 只有 ``level`` 与 ``code``。
    所以一级科目就是 ``level == 1`` 的那些行。
    """
    roots = []
    for subject in subjects or []:
        try:
            level = int(subject.get("level") or 0)
        except (TypeError, ValueError):
            level = 0
        code = _text(subject.get("code"))
        if level == 1 and code and code not in roots:
            roots.append(code)
    return sorted(roots, key=len, reverse=True)


def _root_subject_code(code: str, roots) -> str:
    """一个科目编码的**一级科目编码**。

    取**最长**的一级科目前缀 —— 4-2-2 编码里「1002」与「100201」不会同时
    是一级科目，但用最长匹配总归是对的。

    一份科目表里压根没有一级科目（导进来的只有末级）时退回「前 4 位」——
    用友的一级科目编码默认就是 4 位，这是唯一的兜底。
    """
    code = _text(code)
    best = ""
    for root in roots or []:
        if code.startswith(root) and len(root) > len(best):
            best = root
    return best or code[:4] or code


def _subject_index(ctx, book_id: int, year: int):
    """账套某年的科目表：编码 → 科目。

    **按年度取**：科目表每个年度各有一份（迁移 0032）—— 拿错年份就是另一
    份科目行，核对时会对不上账上那个科目。
    """
    index = {}
    for subject in ctx.subject_read(book_id, year):
        index[_text(subject.get("code"))] = subject
    return index


def _check_cash_subject(ctx, book_id: int, code: str, prefixes, year: int = None):
    """校验一个成员科目能不能承载这张卡。

    四道：存在、属本账套、末级、启用 —— 与宿主 ``cash_subject()`` 同一组，
    只是**多加一道「一级科目族」**：共享卡允许 1001，宿主那条线只认 1002。

    **第五道按「一级科目」判**：这个科目的一级科目（100201 的一级是 1002）
    要在白名单里 —— 而不是「编码以 1001/1002 开头」。按前缀判会把
    「100101 属于 1001 库存现金」这种**碰巧同前缀**的情形混为一谈，
    而用户要的就是「一级科目是 1001 或 1002」。
    """
    code = _text(code)
    if not code:
        _fail("请填写这个账套用来承载这张卡的现金科目编码")
    year = year or _current_year(ctx, book_id)
    subjects = ctx.subject_read(book_id, year)
    index = {_text(subject.get("code")): subject for subject in subjects}
    subject = index.get(code)
    if subject is None:
        _fail("账套「%s」的 %s 年科目表里没有科目 %s"
              % (_book_title(ctx, book_id), year, code))
    if not subject.get("is_leaf"):
        _fail("科目 %s（%s）不是末级科目，不能记账" % (code, subject.get("name")))
    if not subject.get("active"):
        _fail("科目 %s（%s）已停用" % (code, subject.get("name")))
    if prefixes:
        root = _root_subject_code(code, _subject_roots(subjects))
        if root not in prefixes:
            _fail("科目 %s（%s）的一级科目是 %s，不在这张卡允许的一级科目（%s）里"
                  % (code, subject.get("name"), root, "、".join(prefixes)))
    return subject


def _current_year(ctx, book_id: int):
    """这本账正在记的那一年。

    取科目表里最大的年度 —— 插件拿不到宿主的「当前年度」设置，但科目表
    每年一份，取最大的那一年就是正在用的那一年。
    """
    subjects = ctx.subject_read(book_id, None)
    years = [int(item["year"]) for item in subjects if item.get("year")]
    return max(years) if years else business_today().year


def _book_title(ctx, book_id: int) -> str:
    for book in _books(ctx):
        if book["id"] == book_id:
            return book.get("name") or str(book_id)
    return str(book_id)



def _member_for(members, book_id: int):
    """这个账套承载这张卡用哪个现金科目。

    同账套多个科目是常见做法，界面上会把选中的那个标出来。
    """
    items = [item for item in members if item["book_id"] == book_id and item.get("enabled", True)]
    if not items:
        return None
    return sorted(items, key=lambda item: int(item.get("id") or 0))[0]


def _reject_retired_field(payload: dict, field: str, what: str):
    """下线一个字段时**显式接住它并报错**。

    **为什么不能悄悄丢掉**：插件前端不再传这个字段，老调用方（脚本、别处
    的集成）还在传 —— 悄悄丢掉的话，接口回 200、界面回一句「已保存」，
    而用户以为设的东西根本没生效。「写了却看不见」比直接报错难查得多。
    """
    value = _text((payload or {}).get(field))
    if value:
        _fail("这个插件**只做对账，不制证**，所以没有「%s」这一项 —— "
              "凭证记到哪个对方科目是账务上的事，请直接在账上录。"
              % what)


# --------------------------------------------------------------------------
# 上传与解析
# --------------------------------------------------------------------------

def _owner_book(books, wanted=None, prefer_ids=None):
    """这份对账单**存在哪本账的表里**（存储位置，不是归属）。

    对账单是**为这张共享卡上传的** —— 用户不为它选账套。所以没指定就挑一本
    **这张卡的成员账套**（它本来就用着这张卡，对账单跟它放在一起最说得通）；
    一本都没有（卡还没加成员）才退到第一本**可写**的账套。

    **为什么不能「随便一本」**：账套级备份/导出按账套走，对账单落在哪本账，
    哪本账的备份才覆盖得到它。而宿主 `book_list` 的顺序是
    ``sort_order → company_name → name`` —— **company_name 是用户自己起的名字**，
    所以「第一本」其实是随机的一本。落在哪本账都不能是「碰巧排第一」。

    ``wanted`` 仍然留着：那是 API 层面的存储位置提示（脚本与集成可以指定），
    但界面上不给这个选择 —— 用户眼里没有「替哪本账上传」这回事。
    """
    if wanted:
        for book in books:
            if book["id"] == int(wanted):
                return book
        _fail("指定的那本账套不在你能访问的账套里")
    prefer = {int(item) for item in (prefer_ids or [])}
    for book in books:
        if book["id"] in prefer and book.get("can_write"):
            return book
    for book in books:
        if book.get("can_write"):
            return book
    _fail("你没有可写的账套，无法上传对账单")
    return None


def _find_stmt(ctx, card_id: int, books, period_start, period_end):
    """同一张卡同一期已有的那份对账单（没有就是 ``None``）。

    **重复上传不再挡**：传第二遍时，这份原件按重复忽略，卡上仍旧只有那
    一份、那一套流水。

    **要查所有账套**：同一张卡的对账单可能挂在另一本账下（用户换了一本账
    再上传），只查当前这本会漏掉。
    """
    for row in _read_across(ctx, STMT_TABLE, books=books, where={"card_id": int(card_id)}):
        same = (row.get("period_start") == period_start
                and row.get("period_end") == period_end)
        if same or (period_start is None and row.get("period_start") is None):
            return row
    return None


def _row_payload(row):
    """一行流水 → row 表的列（**不含** stmt_id / book_id / seq）。

    **两种行形状都要能吃**：解析出来的行用 ``counterparty_name`` /
    ``counterparty_account``，从库里读出来的行用 ``cp_name`` / ``cp_account``。
    重新解析要用新解析的行去覆盖库里的旧行，两边列名不一样，形状得先抹平。
    """
    return {
        "tx_date": _iso_date(row.get("tx_date")),
        "tx_time": _text(row.get("tx_time")),
        "direction": _text(row.get("direction")) or "UNKNOWN",
        "amount": _decimal(row.get("amount")),
        "balance": _decimal(row.get("balance")),
        "summary": _text(row.get("summary")),
        "purpose": _text(row.get("purpose")),
        "cp_name": _text(row.get("counterparty_name") or row.get("cp_name")),
        "cp_account": _text(row.get("counterparty_account") or row.get("cp_account")),
        "extra": _jsonable(object_of(row.get("extra"))),
        "problems": text_list_of(row.get("problems")),
    }


def _amount_key(value):
    """金额的可比形式 —— 统一到两位小数。

    不统一就会把同一笔钱看成两笔：库里存的是 ``9780.00``，解析出来的是
    ``9780``，``str`` 一下不相等，「这一行有没有变」就判错了。
    """
    number = _decimal(value)
    if number is None:
        return ""
    return _money(number)


def _row_signature(row):
    """一行的指纹 —— 判断「重新解析之后这一行有没有变」。"""
    payload = _row_payload(row)
    return (
        payload["tx_date"].isoformat() if payload["tx_date"] else "",
        payload["tx_time"],
        payload["direction"],
        _amount_key(payload["amount"]),
        _amount_key(payload["balance"]),
        payload["summary"],
        payload["purpose"],
        payload["cp_name"],
        payload["cp_account"],
        _jsonable(payload["extra"]),
        _jsonable(payload["problems"]),
    )


def _row_identity(row):
    """一行的身份 —— 「是不是同一笔」。

    **判据与宿主一致**：日期 + 金额 + 方向三项合起来在一份对账单里基本唯一
    （见 ``bankstatement.service._match_old_rows``）。少任何一项都会认错行：
    只看日期，一页上好几笔同一天；只看金额，同一天同一笔金额能出现两次。
    """
    payload = _row_payload(row)
    return (payload["tx_date"].isoformat() if payload["tx_date"] else "",
            _amount_key(payload["amount"]),
            payload["direction"])


def _store_rows(ctx, stmt_id: int, book_id: int, rows):
    """把解析出来的行落进插件表（一次插完）。

    ``ctx.data.insert`` 一行一个事务；一份对账单动辄上千行，逐行插入既慢，
    又会在中途失败时留下半批数据。这里用 ``insert_many`` —— 整批一个事务，
    任一行不合法就整批回滚。
    """
    payload = []
    for row in rows:
        payload.append(dict(_row_payload(row),
                            stmt_id=int(stmt_id),
                            seq=int(row.get("seq") or 0)))
    if payload:
        ctx.data.insert_many(ROW_TABLE, payload, book_id=book_id)
    return len(payload)


# --------------------------------------------------------------------------
# 余额核对
# --------------------------------------------------------------------------

def _period_change(row, subject=None) -> Decimal:
    """一个科目在**本期**的净发生额（= 这个科目这一期净增加了多少）。

    **按科目自己的常态方向定符号**：资产类（银行存款、库存现金）的常态方向
    在借方 —— 借方发生额 - 贷方发生额就是它净增加了多少；负债类反过来
    （贷方 - 借方）。

    **不能用余额表那行的 ``direction`` 定符号**：那行给的是「余额现在落在
    借方还是贷方」（银行存款透支时余额落在贷方），拿它定符号会把「本月少了
    30 万」算成「多了 30 万」—— 差个正负号，结论就反了。

    常态方向取科目表的 ``direction``（DEBIT / CREDIT）；取不到时退回借方
    （现金科目都是资产）。
    """
    debit = _decimal(row.get("period_debit")) or Decimal("0")
    credit = _decimal(row.get("period_credit")) or Decimal("0")
    side = _text((subject or {}).get("direction")).upper()
    if side in ("CREDIT", "贷"):
        return credit - debit
    return debit - credit


def _period_for(periods, year, month):
    """某个年月的会计期间。

    期间清单是宿主给的（插件读不到宿主的 period 表）。跨账套的账期**可以
    不一样**（有的账套用 4-4-5 财年），所以每本账各自找。
    """
    for period in periods:
        if int(period.get("year") or 0) == int(year) \
                and int(period.get("month") or 0) == int(month):
            return period
    return None


def _covered_months(start, end):
    """一份对账单覆盖的月份（``[(年, 月), ...]``）。

    对账单一般是**一个月**的银行流水，但用户也可能把 4 月 20 日到 5 月 10 日
    的流水导成一份 —— 那就跨两个月。核对要**按同样的月份比**：账上取这两个
    月的本期发生额，流水也只算这两个月的行。拿一个月去比两个月，差额是假的。
    """
    if start is None and end is None:
        return []
    begin = start or end
    finish = end or start
    months = []
    year, month = begin.year, begin.month
    while (year, month) <= (finish.year, finish.month):
        months.append((year, month))
        month += 1
        if month > 12:
            year += 1
            month = 1
    return months


def _month_label(year: int, month: int) -> str:
    """``(2026, 8)`` → ``"2026-08"``（存库、显示、传输都用它 —— 一个格式）。"""
    return "%04d-%02d" % (int(year), int(month))


def _parse_months(value) -> list:
    """把「匹配月份范围」解析成 ``[(年, 月), ...]``（去重、排序）。

    **存的是字符串**（``"2026-08,2026-09"``）：读出来就是字符串，不用管
    驱动有没有把 JSON 反序列化 —— 少一个能出错的地方。

    **解析不出来就当没有**（返回空列表）：调用方据此回落到默认月份。存坏的
    值不该让整份对账单打不开 —— 它只是「没指定」，不是「数据错了」。
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        parts = [_text(item) for item in value]
    else:
        parts = _text(value).replace("，", ",").replace(";", ",").split(",")
    out = []
    for part in parts:
        raw = _text(part).replace("年", "-").replace("月", "").replace("/", "-")
        pieces = raw.split("-")
        if len(pieces) != 2:
            continue
        try:
            year = int(pieces[0].strip())
            month = int(pieces[1].strip())
        except ValueError:
            continue
        if year < 1970 or year > 2999 or month < 1 or month > 12:
            continue
        item = (year, month)
        if item not in out:
            out.append(item)
    out.sort()
    return out


def _month_bounds(months):
    """一组月份覆盖的日期区间（``(第一天, 最后一天)``）。

    月末**不查表**（插件沙箱里没有 ``calendar``），用「下个月第一天减一天」
    —— 少一个依赖就少一个能出错的地方。
    """
    if not months:
        return None, None
    first_year, first_month = months[0]
    last_year, last_month = months[-1]
    if last_month == 12:
        last_day = date(last_year, 12, 31)
    else:
        last_day = date(last_year, last_month + 1, 1) - timedelta(days=1)
    return date(first_year, first_month, 1), last_day


def _stmt_months(stmt) -> list:
    """这份对账单**自身**覆盖的月份（流水日期落在哪几个月）。"""
    return _covered_months(_iso_date(stmt.get("period_start")),
                            _iso_date(stmt.get("period_end")))


def _match_months(stmt) -> list:
    """这份对账单**要匹配哪些记账月份**。

    **没声明就用它自己的月份**（1.3.0 的老行为）—— 声明是**加法**，不是
    必填项：没声明的对账单照样能用。
    """
    declared = _parse_months(stmt.get(MATCH_MONTHS_COLUMN))
    if declared:
        return declared
    return _stmt_months(stmt)


def _match_window(months, stmt_months):
    """匹配窗口：扫哪一段分录、几天之内算「同一笔」。

    返回 ``(起日, 止日, 主窗口天数, 复核窗口天数)``。起止为 ``None`` 表示
    **按老口径**：以流水行的日期为准，前后各留 30 天。

    **没有声明（声明的月份就是对账单自己的月份）→ 老口径，一字不变。**
    1.3.0 的行为原封不动：候选池是「流水行日期 ± 30 天」，窗口 7 / 30 天。

    **声明了别的月份 → 候选池就是**那几个月**（不多扫一天），窗口按**两个
    区间最远的一对**放大。

    **为什么跨月时窗口要跟着放大**：宿主那把尺子的 30 天是给「流水与记账
    同月」这件事定的。跨月错位时它**根本够不着** —— 9 月 30 日的流水配
    8 月 5 日的凭证差 56 天，压根不会进候选池，看上去就成了「账上没记这笔」。
    放大到「两个区间最远的一对」为止，是**刚好够着**：再多一天，噪声就进来
    了（宿主自己记过：同额同向的候选在 ±60 天有 4 条，±90 天有 6 条）。

    **为什么不扫「声明的月份 ± 30 天」**：那样会把声明之外的月份（10 月）
    也拉进来跟 8 月的账抢同一行流水 —— 用户说的是「去匹配 8 月」，那就只
    扫 8 月。声明的月份**就是**对手方那几个月。
    """
    lo, hi = _month_bounds(months)
    s_lo, s_hi = _month_bounds(stmt_months)
    if lo is None or s_lo is None:
        return None, None, PRIMARY_WINDOW_DAYS, REVIEW_WINDOW_DAYS
    if months == stmt_months:
        # **没声明**（或声明的就是它自己的月份）→ 老口径。
        return None, None, PRIMARY_WINDOW_DAYS, REVIEW_WINDOW_DAYS
    # 两个区间最远的一对：流水行在 s_lo..s_hi，分录在 lo..hi。
    span = max((hi - s_lo).days, (s_hi - lo).days)
    return lo, hi, max(PRIMARY_WINDOW_DAYS, span), max(REVIEW_WINDOW_DAYS, span + 30)


def _entry_match(ctx, book_id, codes, payload, date_from, date_to,
                 primary_days, review_days):
    """调用宿主那把尺子；老宿主不认「按月份扫」这套参数时退回旧口径。

    **老宿主（SDK 1.3.0 及更早）的 ``entry_match`` 不认这些关键字参数** ——
    传过去会抛 ``TypeError``。这里接住它、退回老口径，**并把这件事说给用户
    听**（初筛的返回值里带一句），而不是让用户以为「指定了匹配月份范围，
    但它没生效」。

    **只接「不认识关键字参数」这一种 ``TypeError``**：别的 ``TypeError``
    是真 bug，放过去只会把问题藏起来。
    """
    if date_from is None:
        return ctx.entry_match(book_id, codes, payload), True
    try:
        matched = ctx.entry_match(book_id, codes, payload,
                                  date_from=date_from.isoformat(),
                                  date_to=date_to.isoformat(),
                                  primary_days=primary_days,
                                  review_days=review_days)
    except TypeError as exc:
        # **只接「不认识这几个参数」这一种 ``TypeError``**：别的 ``TypeError``
        # 是真 bug，放过去只会把问题藏起来。
        #
        # 消息有两种说法：进程内直调是 Python 自己的「unexpected keyword
        # argument」，独立进程里是宿主 IPC 代理写的「没有名为 X 的参数」——
        # 两种都要认。
        message = str(exc)
        if not any(token in message for token in
                   ("date_from", "primary_days", "review_days", "keyword")):
            raise
        return ctx.entry_match(book_id, codes, payload), False
    return matched, True


def _cross_month(row, candidate) -> bool:
    """这一对是不是**跨月**的（凭证日期与流水日期不在同一个月）。"""
    tx = _iso_date(row.get("tx_date"))
    voucher = _iso_date(candidate.get("voucher_date"))
    if tx is None or voucher is None:
        return False
    return (tx.year, tx.month) != (voucher.year, voucher.month)


def _expect_sides(rows):
    """一批流水「该记多少」：(收款额, 支出额)。

    **收款记借方、支出记贷方** —— 银行存款收到钱记借方、付出去记贷方。
    分成两侧，是为了核对时能与账上的「本期借方发生额 / 本期贷方发生额」
    一一对应：只看净额的话，一笔 30 万的支出没记，差额就是个负数，界面上
    一句「少记 -30 万」没法读。
    """
    debit = Decimal("0")
    credit = Decimal("0")
    for row in rows:
        amount = _decimal(row.get("amount")) or Decimal("0")
        direction = _text(row.get("direction"))
        if direction == "IN":
            debit += amount
        elif direction == "OUT":
            credit += amount
    return debit, credit


def _net(rows):
    """一批流水的净额（收入减支出）。"""
    total = Decimal("0")
    for row in rows:
        amount = _decimal(row.get("amount")) or Decimal("0")
        if _text(row.get("direction")) == "IN":
            total += amount
        elif _text(row.get("direction")) == "OUT":
            total -= amount
    return total


# --------------------------------------------------------------------------
# 注册
# --------------------------------------------------------------------------

def register(router):
    # 宿主能力的有无 —— **现在恒为「都有」**。
    #
    # 共享卡已经是宿主的一部分，那几项能力（明细账、分录初筛、导出、批量写入）
    # 住在 ``app.accounting.capabilities`` 与 ``ctx.data`` 上，没有「老宿主上没
    # 有这条能力」这回事。判据留着，是为了 ``_require_caps()`` 那句话还有意义。
    _MISSING.clear()
    _SOFT_MISSING.clear()

    # ---------------------------------------------------------------- 账套与卡







    # ---------------------------------------------------------------- 成员




    # ---------------------------------------------------------------- 规则（下线）





    # ---------------------------------------------------------------- 对账单







    # ---------------------------------------------------------------- 归属



    # ---------------------------------------------------------------- 初筛









    # ---------------------------------------------------------------- 余额核对


    # ---------------------------------------------------------------- 路由

    router.get("/catalog", catalog)
    router.get("/cards", list_cards)
    router.post("/cards", create_card)
    router.get("/cards/{card_id}", card_detail)
    router.add("/cards/{card_id}", update_card, ["PATCH"])
    router.add("/cards/{card_id}", delete_card, ["DELETE"])
    router.get("/cards/{card_id}/members", list_members)
    router.post("/cards/{card_id}/members", create_member)
    router.add("/cards/{card_id}/members/{member_id}", delete_member, ["DELETE"])
    # **规则接口只剩墓碑**（1.2.0 起功能下线）：老页面再调会拿到一句
    # 「这个功能没有了，请人工指定归属」，而不是没有信息量的 404。
    router.get("/cards/{card_id}/rules", rules_gone_list)
    router.post("/cards/{card_id}/rules", rules_gone_write)
    router.add("/cards/{card_id}/rules/{rule_id}", rules_gone_update, ["PATCH"])
    router.add("/cards/{card_id}/rules/{rule_id}", rules_gone_delete, ["DELETE"])
    router.get("/cards/{card_id}/statements", list_statements)
    router.post("/cards/{card_id}/statements", upload_statement)
    router.get("/cards/{card_id}/balance", balance)
    router.get("/statements/{stmt_id}", statement_detail)
    router.get("/statements/{stmt_id}/rows", statement_rows)
    router.post("/statements/{stmt_id}/reparse", reparse_statement)
    # 「按规则自动归属」也没了 —— 规则没了，它就没有意义。
    router.post("/statements/{stmt_id}/allocate", allocate_gone)
    router.post("/statements/{stmt_id}/assign", assign)
    # —— 初筛与导出（1.3.0 起）——
    router.post("/statements/{stmt_id}/prescreen", prescreen)
    router.post("/statements/{stmt_id}/prescreen/undo", prescreen_undo)
    router.get("/statements/{stmt_id}/export", export_statement)
    # —— 匹配月份范围（1.4.0 起）：「9 月的对账单去对 8 月的账」——
    router.add("/statements/{stmt_id}/match-months", update_match_months, ["PATCH"])
    # —— 导出账面明细账（1.4.0 起）——
    router.get("/cards/{card_id}/flow-export", export_flow)
    router.get("/cards/{card_id}/ledger-export", export_ledger)
    # **没有 /statements/{id}/vouchers**：1.1.0 起插件不制证。
    router.add("/statements/{stmt_id}", delete_statement, ["DELETE"])
    router.get("/queue", queue)

    register_workspace(router)

# === Shared-card continuity bundle ===
from collections import defaultdict
from datetime import time
import re
def cents(value):
    """金额按分比较；缺数或超出分币精度时拒绝伪造一个金额。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
        if not number.is_finite():
            return None
        scaled = number * 100
        if scaled != scaled.to_integral_value():
            return None
        if abs(scaled) > Decimal("1e30"):
            return None
        return int(scaled)
    except (DecimalException, ValueError, OverflowError):
        return None


def money(value):
    return None if value is None else f"{Decimal(value) / 100:.2f}"


def previous_month(month):
    year, month_number = map(int, month.split("-"))
    index = year * 12 + month_number - 2
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def compatible_names(left, right):
    """完整户名与脱敏户名可以互为来源；两个不同的完整户名不静默合并。"""
    left, right = str(left or "").strip(), str(right or "").strip()
    if left == right:
        return bool(left)
    for masked, other in ((left, right), (right, left)):
        if "*" not in masked and "＊" not in masked:
            continue
        pattern = "^" + ".*".join(re.escape(p) for p in re.split(r"[*＊]+", masked)) + "$"
        if re.fullmatch(pattern, other) and re.sub(r"[*＊]", "", masked):
            return True
    return False


def identity(row, card_id, currency):
    """无银行流水号时的保守复用候选：卡、币种、秒级时间、方向、金额、余额。"""
    amount, balance = cents(row.get("amount")), cents(row.get("balance"))
    try:
        day = date.fromisoformat(str(row.get("tx_date") or ""))
        clock = time.fromisoformat(str(row.get("tx_time") or ""))
    except ValueError:
        return None
    if len(str(row.get("tx_time") or "")) < 8 or amount is None or amount <= 0 \
            or balance is None or row.get("direction") not in ("IN", "OUT"):
        return None
    return (card_id, currency, day.isoformat(), clock.isoformat(),
            row["direction"], amount, balance)


def order_transactions(transactions):
    """同一秒有多笔时按余额前后关系排序，不按原行号或金额猜顺序。"""
    buckets = defaultdict(list)
    for tx in transactions:
        buckets[(tx["tx_date"] or "9999", tx["tx_time"] or "")].append(tx)
    ordered, issues, previous = [], [], None
    for _, bucket in sorted(buckets.items()):
        remaining = sorted(bucket, key=lambda tx: tx["id"])
        if len(remaining) > 1:
            wanted = previous
            if wanted is None or not any(tx["before_cents"] == wanted for tx in remaining):
                ends = {tx["balance_cents"] for tx in remaining if tx["balance_cents"] is not None}
                starts = [tx for tx in remaining if tx["before_cents"] is not None
                          and tx["before_cents"] not in ends]
                wanted = starts[0]["before_cents"] if len(starts) == 1 else None
            picked = []
            while remaining:
                choices = [tx for tx in remaining if wanted is not None
                           and tx["before_cents"] == wanted]
                if len(choices) != 1:
                    issues.append({"kind": "ambiguous_order", "transactions": [tx["id"] for tx in remaining]})
                    picked.extend(remaining)
                    break
                tx = choices[0]
                picked.append(tx)
                remaining.remove(tx)
                wanted = tx["balance_cents"]
            bucket = picked
        else:
            bucket = remaining
        ordered.extend(bucket)
        previous = bucket[-1]["balance_cents"]
    return ordered, issues


def build_ledger_line(snapshot, entries, members, books):
    """只投影宿主引擎的期初/发生额，不把筛选结果从零重新滚动。"""
    anchors = snapshot.get("ledger_anchors") or []
    if not anchors:
        return {"status": "UNAVAILABLE", "months": [], "bridges": [], "issues": [],
                "summary": {"chain_ok": False, "reason": "没有宿主账簿引擎的余额锚点"}}
    requested = {(m["book_id"], m["subject_code"]) for m in members}
    anchors = [dict(a) for a in anchors if (a["book_id"], a["subject_code"]) in requested]
    issues, bridges, periods, previous_by_book = [], [], [], {}
    # 分录按 (账套, 期间) 建索引：原来每个月 × 每本账都把整份分录清单
    # 扫一遍（期间数 × 账套数 × 分录数）。
    entries_by_book_period = defaultdict(list)
    entries_by_period = defaultdict(list)
    for entry in entries:
        entries_by_book_period[(entry["book_id"], entry["period"])].append(entry)
        entries_by_period[entry["period"]].append(entry)
    for month in sorted({a["month"] for a in anchors}):
        current = [a for a in anchors if a["month"] == month]
        covered, absent, unopened = [], [], []
        for book_id, code in sorted(requested):
            found = [a for a in current if a["book_id"] == book_id and a["subject_code"] == code]
            book = books.get(book_id, {})
            start = f"{book.get('start_year', 0):04d}-{book.get('start_month', 1):02d}"
            if len(found) != 1 or found[0].get("status") != "OK":
                if month < start:
                    unopened.append(book_id)
                else:
                    absent.append(book_id)
                    issues.append({"kind": "ledger_anchor_missing", "book_id": book_id, "month": month})
                previous_by_book[book_id] = {"month": month, "status": "NOT_STARTED" if month < start else "MISSING"}
                continue
            anchor = found[0]
            values = {key: cents(anchor.get(key)) for key in ("opening", "debit", "credit", "closing")}
            if any(value is None for value in values.values()):
                absent.append(book_id)
                issues.append({"kind": "ledger_anchor_invalid", "book_id": book_id, "month": month})
                previous_by_book[book_id] = {"month": month, "status": "MISSING"}
                continue
            items = sorted([e for e in entries_by_book_period.get((book_id, month), [])
                            if str(e["subject_code"]).startswith(code)],
                           key=lambda e: (e["voucher_date"], e["voucher_no"], e["line_no"], e["id"]))
            dr = sum(e["amount_cents"] for e in items if e["direction"] == "DEBIT" and e["amount_cents"] is not None)
            cr = sum(e["amount_cents"] for e in items if e["direction"] == "CREDIT" and e["amount_cents"] is not None)
            valid = values["opening"] + values["debit"] - values["credit"] == values["closing"] \
                and dr == values["debit"] and cr == values["credit"] \
                and all(e["amount_cents"] is not None and e["direction"] in ("DEBIT", "CREDIT") for e in items)
            if not valid:
                issues.append({"kind": "ledger_movement_mismatch", "book_id": book_id, "month": month,
                               "source_debit": money(values["debit"]), "entries_debit": money(dr),
                               "source_credit": money(values["credit"]), "entries_credit": money(cr)})
            previous = previous_by_book.get(book_id)
            if previous:
                if previous["status"] == "OK" and previous["closing_cents"] != values["opening"]:
                    issues.append({"kind": "ledger_opening_break", "book_id": book_id, "month": month,
                                   "previous_closing": money(previous["closing_cents"]),
                                   "current_opening": money(values["opening"])})
                elif previous["status"] == "NOT_STARTED" and month == start:
                    bridges.append({"kind": "BOOK_OPENING", "book_id": book_id, "month": month,
                                    "amount_cents": values["opening"], "amount": money(values["opening"]),
                                    "source": "宿主账簿引擎·账套启用期初，不是收支"})
                elif previous["status"] != "OK":
                    issues.append({"kind": "ledger_scope_unknown", "book_id": book_id, "month": month})
            running = values["opening"]
            for entry in items:
                if entry["amount_cents"] is None or entry["direction"] not in ("DEBIT", "CREDIT"):
                    entry["book_balance_cents"] = None
                    continue
                running += entry["amount_cents"] * (1 if entry["direction"] == "DEBIT" else -1)
                entry["book_balance_cents"] = running if valid else None
            covered.append({"book_id": book_id, "subject_code": code, "valid": valid,
                            **{f"{key}_cents": value for key, value in values.items()}})
            previous_by_book[book_id] = {"month": month, "status": "OK" if valid else "MISSING",
                                         "closing_cents": values["closing"]}
        complete = bool(covered) and not absent and all(a["valid"] for a in covered) and len(covered) + len(unopened) == len(requested)
        # 只要当月有可读到锚点的成员账套，就按已覆盖账套照常汇总（部分账套无后续期间时不拖空整月合计）。
        values = {key: sum(a[f"{key}_cents"] for a in covered) if covered else None
                  for key in ("opening", "debit", "credit", "closing")}
        ordered = sorted(entries_by_period.get(month, []),
                         key=lambda e: (e["voucher_date"], e["book_id"], e["voucher_no"], e["line_no"], e["id"]))
        running = values["opening"]
        for entry in ordered:
            if running is not None and entry["amount_cents"] is not None:
                running += entry["amount_cents"] * (1 if entry["direction"] == "DEBIT" else -1)
            else:
                running = None
            entry["aggregate_balance_cents"] = running
        if complete and running != values["closing"]:
            issues.append({"kind": "ledger_aggregate_mismatch", "month": month})
        periods.append({"month": month, "count": len(ordered), "complete": complete,
                        "coverage": len(covered), "expected": len(requested), "unopened": unopened,
                        "missing": absent, "books": covered,
                        **{key: money(value) for key, value in values.items()},
                        "entry_ids": [e["id"] for e in ordered]})
    complete = bool(periods) and all(p["complete"] for p in periods)
    has_totals = bool(periods) and all(
        cents(p["debit"]) is not None and cents(p["credit"]) is not None for p in periods
    )
    summary = {"chain_ok": complete and not issues, "issues": len(issues),
               "opening": periods[0]["opening"] if periods else None,
               "closing": periods[-1]["closing"] if periods else None,
               "debit": money(sum(cents(p["debit"]) for p in periods)) if has_totals else None,
               "credit": money(sum(cents(p["credit"]) for p in periods)) if has_totals else None,
               "scope_opening": money(sum(b["amount_cents"] for b in bridges)),
               "entry_count": len(entries), "anchor_count": sum(len(p["books"]) for p in periods),
               "from_month": periods[0]["month"] if periods else None,
               "to_month": periods[-1]["month"] if periods else None}
    return {"status": "OK" if summary["chain_ok"] else "REVIEW", "months": periods,
            "bridges": bridges, "issues": issues, "summary": summary}


def build_model(snapshot, card_id=None, allow_empty_bank=False, *, include_extras=True):
    """把这张卡的快照算成工作台模型。

    ``allow_empty_bank`` —— **允许银行侧为空**（这张卡还没有对账单）。
    默认关着：没有流水却硬算「资金连续性结论」，算出来的是一句没有依据的话。
    只有「只读账面侧」那条路才打开它 —— 那条路不看银行侧，也就不需要连续性。
    """
    cards = snapshot.get("cards") or []
    if card_id is None:
        if len(cards) != 1:
            raise ValueError("快照包含多张卡或没有卡，请明确 --card-id")
        card_id = cards[0]["id"]
    card = next((item for item in cards if item["id"] == card_id), None)
    if card is None:
        raise ValueError("快照中没有这张共享卡")
    card = {**{key: value for key, value in card.items() if key != "account_no"},
            "last4": str(card.get("last4") or card.get("account_no") or "")[-4:]}
    statements = {s["id"]: s for s in snapshot.get("statements", []) if s["card_id"] == card_id}
    rows = [r for r in snapshot.get("rows", []) if r["stmt_id"] in statements]
    if not rows and not allow_empty_bank:
        raise ValueError("这张卡的快照没有流水，不能建立资金连续性结论")
    members = [m for m in snapshot.get("members", []) if m["card_id"] == card_id and m.get("enabled", True)]
    book_ids = {m["book_id"] for m in members}
    books = {b["id"]: b for b in snapshot.get("books", []) if b["id"] in book_ids}
    allocations = defaultdict(list)
    for alloc in snapshot.get("allocations", []):
        if alloc["card_id"] == card_id:
            allocations[alloc["row_id"]].append(alloc)

    candidates = defaultdict(list)
    for row in rows:
        key = identity(row, card_id, card.get("currency", "CNY"))
        candidates[key if key is not None else ("raw", row["id"])].append(row)
    groups, collision_groups = [], []
    for group in candidates.values():
        distinct_sources = len({r["stmt_id"] for r in group}) == len(group)
        names_agree = all(compatible_names(a.get("cp_name"), b.get("cp_name"))
                          for index, a in enumerate(group) for b in group[index + 1:])
        if len(group) > 1 and (not distinct_sources or not names_agree):
            collision_groups.append([r["id"] for r in group])
            groups.extend([[row] for row in group])
        else:
            groups.append(group)

    transactions, row_to_transaction = [], {}
    for group in groups:
        group.sort(key=lambda row: row["id"])
        row = group[0]
        amount, balance = cents(row.get("amount")), cents(row.get("balance"))
        signed = amount * (1 if row["direction"] == "IN" else -1) \
            if amount is not None and row["direction"] in ("IN", "OUT") else None
        evidence = [alloc for alias in group for alloc in allocations[alias["id"]]]
        owners = {alloc["book_id"] for alloc in evidence}
        owner = next(iter(owners)) if len(owners) == 1 else None
        ownership = "CONFLICT" if len(owners) > 1 else (
            "MANUAL" if any(a["status"] == "ALLOCATED" for a in evidence) else (
                "PRESCREENED" if evidence else "UNASSIGNED"))
        tx_id = f"tx-{row['id']}"
        sources = [{"row_id": alias["id"], "statement_id": alias["stmt_id"],
                    "seq": alias["seq"], "filename": statements[alias["stmt_id"]]["filename"],
                    "counterparty": alias.get("cp_name") or "",
                    "legacy_match_months": statements[alias["stmt_id"]].get("match_months") or ""}
                   for alias in group]
        raw_date = row.get("tx_date")
        tx_date_str = raw_date.isoformat() if isinstance(raw_date, date) else raw_date
        tx = {"id": tx_id, "card_id": card_id, "tx_date": tx_date_str,
              "tx_time": row.get("tx_time"), "direction": row.get("direction"),
              "amount": money(amount), "amount_cents": amount,
              "balance": money(balance), "balance_cents": balance,
              "before_cents": None if balance is None or signed is None else balance - signed,
              "summary": row.get("summary") or "", "purpose": row.get("purpose") or "",
              "counterparty": row.get("cp_name") or "",
              "cp_account": row.get("cp_account") or "", "sources": sources,
              "ownership": ownership, "owner_book_id": owner,
              "owner_name": books.get(owner, {}).get("name", ""),
              "allocation_evidence": evidence,
              "has_legacy_voucher": any(a.get("status") == "VOUCHER_POSTED" for a in evidence),
              "problems": [problem for alias in group
                           for problem in text_list_of(alias.get("problems"))]}
        transactions.append(tx)
        row_to_transaction.update({alias["id"]: tx_id for alias in group})

    transactions, issues = order_transactions(transactions)
    if collision_groups:
        # kind 用宿主权威词表（ACCOUNT_CONFLICT）：共享卡分支与普通账户分支
        # 必须同一异常口径（F47 / 收口核验 D1）。
        issues.extend({"kind": "account_conflict", "rows": group} for group in collision_groups)
    previous = transactions[0]["before_cents"] if transactions else None
    opening = previous
    for tx in transactions:
        if identity({"tx_date": tx["tx_date"], "tx_time": tx["tx_time"],
                     "direction": tx["direction"], "amount": tx["amount"], "balance": tx["balance"]},
                    card_id, card.get("currency", "CNY")) is None:
            # 同上：宿主普通账户分支叫 INCOMPLETE_ROW。
            issues.append({"kind": "incomplete_row", "transaction": tx["id"]})
        if previous is not None and tx["before_cents"] is not None and previous != tx["before_cents"]:
            issues.append({"kind": "balance_gap", "transaction": tx["id"],
                           "previous_balance": money(previous), "next_before_balance": money(tx["before_cents"]),
                           "difference": money(tx["before_cents"] - previous)})
        previous = tx["balance_cents"]

    def total(items, direction):
        return sum(item["amount_cents"] for item in items
                   if item["direction"] == direction and item["amount_cents"] is not None)

    txs_by_month = defaultdict(list)
    for tx in transactions:
        if tx["tx_date"]:
            txs_by_month[str(tx["tx_date"])[:7]].append(tx)
    months = []
    for month in sorted(txs_by_month):
        items = txs_by_month[month]
        months.append({"month": month, "count": len(items),
                       "income": money(total(items, "IN")), "expense": money(total(items, "OUT")),
                       "opening": money(items[0]["before_cents"]), "closing": items[-1]["balance"],
                       "first_date": items[0]["tx_date"], "last_date": items[-1]["tx_date"],
                       "overlap_count": sum(len(tx["sources"]) > 1 for tx in items),
                       "owned": sum(tx["owner_book_id"] is not None for tx in items)})

    # 账簿覆盖哪些月份：快照里显式给出的是**银行流水覆盖的区间**
    # （见 _live_workspace 的 month_gate）。这一项不能省 ——
    # 「只算被选中那本账」的核对路径与「算全部账套」的工作台
    # 必须给出同一份分录清单，否则页面选得到的分录服务器会认不出来。
    ledger_months = set(snapshot.get("ledger_months") or []) \
        | {m["month"] for m in months} | {previous_month(m["month"]) for m in months} \
        | {a["month"] for a in snapshot.get("ledger_anchors", [])}
    entries = []
    for entry in snapshot.get("entries", []):
        period = f"{entry['year']:04d}-{entry['month']:02d}" if "year" in entry and "month" in entry else entry["voucher_date"][:7]
        if entry["book_id"] not in book_ids or period not in ledger_months:
            continue
        if not any(entry["book_id"] == m["book_id"] and str(entry["subject_code"]).startswith(m["subject_code"]) for m in members):
            continue
        item = dict(entry)
        item.update({"book_name": books.get(entry["book_id"], {}).get("name", ""),
                     "period": period, "line_no": entry.get("line_no", 0),
                     "amount_cents": cents(entry["amount"]), "amount": money(cents(entry["amount"]))})
        entries.append(item)
    if include_extras:
        entry_to_transactions = defaultdict(list)
        # **候选分录按 (期间, 金额, 方向) 建索引**：原来每笔流水都把整份分录
        # 清单扫一遍（流水数 × 分录数）—— 生产卡 3 是 2,000 × 1,148 ≈ 230 万次，
        # 单这一段就是工作台 1/7 的时间。索引后与原来逐字等价：命中集合相同，
        # **顺序也相同**（都按 ``entries`` 的原序）。
        candidate_index = defaultdict(list)
        for entry in entries:
            value = entry["amount_cents"]
            if value is not None and value > 0:
                candidate_index[(entry["period"], value, entry["direction"])].append(entry["id"])
        for tx in transactions:
            month = previous_month(tx["tx_date"][:7]) if tx["tx_date"] else ""
            tx["suggested_ledger_month"] = month
            wanted = ("DEBIT" if tx["direction"] == "IN"
                      else "CREDIT" if tx["direction"] == "OUT" else None)
            tx["candidate_entry_ids"] = (candidate_index.get((month, tx["amount_cents"], wanted), [])
                                         if wanted else [])
            for entry_id in tx["candidate_entry_ids"]:
                entry_to_transactions[entry_id].append(tx["id"])
        for tx in transactions:
            tx["candidate_reused"] = any(len(entry_to_transactions[eid]) > 1 for eid in tx["candidate_entry_ids"])
    else:
        for tx in transactions:
            tx["suggested_ledger_month"] = ""
            tx["candidate_entry_ids"] = []
            tx["candidate_reused"] = False
    ledger = build_ledger_line(snapshot, entries, members, books)

    imports, seen = [], set()
    if include_extras:
        def _stmt_date(v):
            return v.isoformat() if isinstance(v, date) else (v or "")
        for statement in sorted(statements.values(), key=lambda s: (_stmt_date(s.get("period_start")), s["id"])):
            source_rows = [r for r in rows if r["stmt_id"] == statement["id"]]
            tx_ids = {row_to_transaction[r["id"]] for r in source_rows}
            new_count, overlap_count = len(tx_ids - seen), len(tx_ids & seen)
            source_ordered = [tx for tx in transactions if tx["id"] in tx_ids]
            prior = [tx for tx in transactions if tx["id"] in seen]
            ps = statement.get("period_start")
            pe = statement.get("period_end")
            imports.append({"id": statement["id"], "filename": statement["filename"],
                            "raw_count": len(source_rows), "new_count": new_count, "overlap_count": overlap_count,
                            "existing_before": len(seen), "after_count": len(seen | tx_ids),
                            "period_start": ps.isoformat() if isinstance(ps, date) else ps,
                            "period_end": pe.isoformat() if isinstance(pe, date) else pe,
                            "declared_match_months": statement.get("match_months") or "",
                            "opening_stated": statement.get("opening_balance"),
                            "closing_stated": statement.get("closing_balance"),
                            "last_observed_balance": source_ordered[-1]["balance"] if source_ordered else None,
                            "before_latest_date": prior[-1]["tx_date"] if prior else None,
                            "before_latest_balance": prior[-1]["balance"] if prior else None,
                            "new_ids": sorted(tx_ids - seen), "transaction_ids": sorted(tx_ids)})
            seen |= tx_ids

    active_allocations = [alloc for row in rows for alloc in allocations[row["id"]]]
    summary = {"raw_rows": len(rows), "transactions": len(transactions), "statements": len(statements),
               "members": len(members), "overlap_transactions": sum(len(tx["sources"]) > 1 for tx in transactions),
               "reused_source_rows": len(rows) - len(transactions),
               "masked_name_variants": sum(len({s["counterparty"] for s in tx["sources"]}) > 1 for tx in transactions),
               "legacy_allocations": len(active_allocations),
               "transactions_with_ownership_evidence": sum(bool(tx["allocation_evidence"]) for tx in transactions),
               "owned_transactions": sum(tx["owner_book_id"] is not None for tx in transactions),
               "manual_owned": sum(tx["ownership"] == "MANUAL" for tx in transactions),
               "prescreen_owned": sum(tx["ownership"] == "PRESCREENED" for tx in transactions),
               "owner_conflicts": sum(tx["ownership"] == "CONFLICT" for tx in transactions),
               "legacy_allocations_without_voucher": sum(not a.get("voucher_id") for a in active_allocations),
               "income": money(total(transactions, "IN")), "expense": money(total(transactions, "OUT")),
               "opening_inferred": money(opening),
               "closing_observed": transactions[-1]["balance"] if transactions else None,
               "first_date": transactions[0]["tx_date"] if transactions else None,
               "last_date": transactions[-1]["tx_date"] if transactions else None,
               "chain_ok": not issues and opening is not None, "chain_issues": len(issues),
               "same_amount_candidate_rows": sum(bool(tx["candidate_entry_ids"]) for tx in transactions),
               "ledger_entries_in_preview": len(entries),
               "ledger_unposted": sum(e.get("voucher_status") != "POSTED" for e in entries)}
    return {"version": 2, "captured_at": snapshot.get("captured_at"), "source": snapshot.get("source"),
            "card": card, "books": list(books.values()), "members": members, "summary": summary,
            "months": months, "transactions": transactions, "entries": entries,
            "imports": imports, "issues": issues, "collision_groups": collision_groups, "ledger": ledger}


"""Shared-card live adapter; bundled into the signed plugin by the build tool.

Only calls the host's scoped public API. No SQL, network, files or host imports.
"""
from datetime import datetime, timezone
from uuid import uuid4

RECON_TABLE = "sharedcard_recon"


def _recon_rows(ctx, card_id, books=None):
    """这张卡的核对记录 —— **跨账套一次读完**。

    核对组天然跨账套：一组可以含**好几本账**的凭证（2.2.0 起），组的行
    落在其中一本账里，但**读**要读全部账套（撤销要找到那一组、
    随账重核也要看到全部组）。
    """
    return _read_across(ctx, RECON_TABLE, books=books, where={"card_id": int(card_id)})


def _iso_scalar(value):
    """JSON 标量可以安全当映射键；对象或数组不行。"""
    return value is None or isinstance(value, (str, int, float, bool))


def _snapshot_list(value):
    """核对快照数组只保留对象元素，并保证标识字段可用于内部映射。"""
    if not isinstance(value, list):
        return []
    cleaned = []
    for item in value:
        if not isinstance(item, dict):
            continue
        if any(not _iso_scalar(item.get(key))
               for key in ("id", "book_id", "voucher_id")):
            continue
        entry = dict(item)
        for key in ("amount_cents", "balance_cents"):
            if key in entry and type(entry[key]) is not int:
                entry[key] = None
        cleaned.append(entry)
    return cleaned


def _share_list(value):
    """核对组的跨账套分摊数组只保留可识别的账套对象。"""
    if not isinstance(value, list):
        return []
    cleaned = []
    for item in value:
        if not isinstance(item, dict):
            continue
        if "book_id" not in item or not _iso_scalar(item["book_id"]):
            continue
        entry = dict(item)
        if "amount_cents" in entry and type(entry["amount_cents"]) is not int:
            entry["amount_cents"] = None
        cleaned.append(entry)
    return cleaned


def _recon_payload(row):
    """核对记录载荷统一按对象读；历史非对象脏数据按空对象。"""
    return object_of(row.get("payload")) if isinstance(row, dict) else {}


def _recon_group_of(group):
    """把核对组对象整理成页面与核对可安全消费的形状。"""
    payload = object_of(group)
    cleaned = dict(payload)
    if "bank" in cleaned:
        value = cleaned["bank"]
        cleaned["bank"] = [item for item in value
                           if isinstance(item, str) and item] \
            if isinstance(value, list) else []
    if "entries" in cleaned:
        value = cleaned["entries"]
        cleaned["entries"] = [item for item in value
                              if type(item) is int] \
            if isinstance(value, list) else []
    for field in ("bank_snapshot", "entry_snapshot"):
        if field in cleaned:
            cleaned[field] = _snapshot_list(cleaned[field])
    if "books" in cleaned:
        cleaned["books"] = _share_list(cleaned["books"])
    for field in ("amount_cents", "entry_amount_cents", "diff_cents",
                  "book_id", "root_id"):
        if field in cleaned and type(cleaned[field]) is not int:
            cleaned[field] = None
    return cleaned


def _recon_group(row):
    """HISTORY / 组快照读取入口：顶层非对象与已知脏数组统一收口。"""
    return _recon_group_of(_recon_payload(row))


def _owner_override(row):
    """有效的人工归属记录；交易编号或账套编号形状不对时忽略。"""
    payload = _recon_payload(row)
    tx_id = payload.get("tx_id")
    if not isinstance(tx_id, str) or not tx_id:
        return None
    if type(payload.get("book_id")) is not int:
        return None
    return tx_id, payload


def _signed_balance(row):
    value = _decimal(row.get("balance"))
    if value is None:
        return None
    return -value if row.get("direction") in ("贷", "CREDIT") else value


def _entry_signature(entry):
    return {key: entry.get(key) for key in (
        "id", "book_id", "voucher_id", "voucher_no", "voucher_date", "period",
        "subject_code", "amount_cents", "direction", "summary", "voucher_status")}


def _bank_signature(tx):
    return {key: tx.get(key) for key in (
        "id", "card_id", "tx_date", "tx_time", "direction", "amount_cents", "balance_cents")}


def _recon_amounts(bank_txs, entries):
    """按当前银行流水与账面分录算核对组的金额与差额；方向不成立返回 ``None``。

    口径与 ``_confirm`` / ``_merge_groups`` 完全一致：银行 IN 正 / OUT 负，
    分录 DEBIT 正 / CREDIT 负。
    """
    if any(e.get("amount_cents") is None for e in entries) \
            or any(t.get("amount_cents") is None for t in bank_txs):
        return None
    debit = sum(e["amount_cents"] for e in entries if e.get("direction") == "DEBIT")
    credit = sum(e["amount_cents"] for e in entries if e.get("direction") == "CREDIT")
    entry_signed = debit - credit
    bank_signed = sum(_signed_tx_cents(t) for t in bank_txs)
    bank_dirs = {t.get("direction") for t in bank_txs}
    if not bank_txs:
        if not entries:
            return None
        if entry_signed == 0:
            return {"amount_cents": 0, "entry_amount_cents": debit + credit,
                    "diff_cents": 0, "direction": "OFFSET"}
        return {"amount_cents": 0, "entry_amount_cents": abs(entry_signed),
                "diff_cents": -abs(entry_signed),
                "direction": "IN" if entry_signed > 0 else "OUT"}
    if not entries:
        if bank_signed != 0 or len(bank_dirs) < 2:
            return None
        return {"amount_cents": 0, "entry_amount_cents": 0,
                "diff_cents": 0, "direction": "MIXED"}
    if bank_signed == 0:
        if entry_signed != 0:
            return None
    else:
        if entry_signed == 0 or (bank_signed > 0) != (entry_signed > 0):
            return None
    return {
        "amount_cents": abs(bank_signed),
        "entry_amount_cents": abs(entry_signed),
        "diff_cents": abs(bank_signed) - abs(entry_signed),
        "direction": next(iter(bank_dirs)) if len(bank_dirs) == 1 else "MIXED",
    }


def _recon_shares(entries, has_bank):
    """按当前分录重算各账套认领金额（与 ``_confirm`` 同口径）。"""
    if not entries:
        return []
    shares = {}
    entry_signed_all = sum(_signed_entry_cents(e) for e in entries)
    if has_bank or entry_signed_all != 0:
        signed = {}
        for entry in entries:
            book_id = entry["book_id"]
            signed[book_id] = signed.get(book_id, 0) + _signed_entry_cents(entry)
        for book_id, value in signed.items():
            shares[book_id] = abs(value)
    else:
        for entry in entries:
            book_id = entry["book_id"]
            shares[book_id] = shares.get(book_id, 0) + abs(entry["amount_cents"])
    return [{"book_id": book_id, "amount_cents": shares[book_id]}
            for book_id in sorted(shares, key=lambda item: (-shares[item], item))]


def _match_group_entries(snaps, entry_by_id, by_voucher):
    """把核对组的分录快照对到当前分录。

    凭证一改，旧分录会被整批删掉重插、id 随之变化。先按 id 直接对；对不上
    的再按同一凭证下的现金分录对 —— 优先同科目同方向同金额，其次同科目同
    方向、同方向，最后取剩下的。若改了凭证后全凭证现金分录的带符号净额没变
    （例如一笔拆成两笔），整张凭证的现金分录都认作这一组。对不上返回 ``None``。
    """
    resolved, unresolved = [], []
    used = set()
    for snap in snaps:
        live = entry_by_id.get(snap.get("id"))
        if live is not None and live["id"] not in used:
            resolved.append(live)
            used.add(live["id"])
        else:
            unresolved.append(snap)
    snap_counts, snap_signed = defaultdict(int), defaultdict(int)
    for snap in snaps:
        key = (snap.get("book_id"), snap.get("voucher_id"))
        snap_counts[key] += 1
        if type(snap.get("amount_cents")) is int and snap.get("direction") in ("DEBIT", "CREDIT"):
            snap_signed[key] += _signed_entry_cents(snap)
    buckets = defaultdict(list)
    for snap in unresolved:
        buckets[(snap.get("book_id"), snap.get("voucher_id"))].append(snap)
    preference = (
        lambda s, e: (s.get("subject_code") == e.get("subject_code")
                      and s.get("direction") == e.get("direction")
                      and s.get("amount_cents") == e.get("amount_cents")),
        lambda s, e: (s.get("subject_code") == e.get("subject_code")
                      and s.get("direction") == e.get("direction")),
        lambda s, e: s.get("direction") == e.get("direction"),
        lambda s, e: True,
    )
    for key, snaps_bucket in buckets.items():
        if key[1] is None:
            return None
        candidates = [e for e in by_voucher.get(key, []) if e["id"] not in used]
        if len(snaps_bucket) == snap_counts[key] and candidates:
            if sum(_signed_entry_cents(e) for e in candidates) == snap_signed[key]:
                for entry in candidates:
                    resolved.append(entry)
                    used.add(entry["id"])
                continue
        pending = list(snaps_bucket)
        for prefer in preference:
            for position, snap in enumerate(list(pending)):
                if snap is None:
                    continue
                for entry in candidates:
                    if entry["id"] in used:
                        continue
                    if prefer(snap, entry):
                        resolved.append(entry)
                        used.add(entry["id"])
                        pending[position] = None
                        break
            if all(snap is None for snap in pending):
                break
        if any(snap is not None for snap in pending):
            return None
    return resolved


def _evaluate_recon_groups(ctx, card_id, active, tx_map, live_entries):
    """按当前账簿与银行流水重核生效组，并落库维护结果。

    ``active`` 里每项是 ``(GROUP 头, HISTORY 行, 组 payload)``。规则：

    * 原本对平（``diff_cents == 0``）的组，改账后不平 → 自动解散；
    * 原本容缺（``diff_cents != 0``）的组，改账后差额变化 → 自动解散；
    * 其余保留，并把快照/分录占用迁到当前分录（改凭证后分录 id 会变）。

    解散只删 GROUP 头（级联释放 CLAIM），HISTORY 留档；不再有「来源已变化」
    这种中间状态。
    """
    entry_by_id = {}
    by_voucher = defaultdict(list)
    for entry in live_entries:
        entry_id = entry.get("id")
        if type(entry_id) is not int or entry_id <= 0:
            continue
        entry_by_id[entry_id] = entry
        if entry.get("voucher_id") is not None:
            by_voucher[(entry.get("book_id"), entry.get("voucher_id"))].append(entry)
    for rows in by_voucher.values():
        rows.sort(key=lambda e: (e.get("line_no") or 0, e["id"]))

    kept, dissolved_keys, dissolves, refreshes = [], set(), [], []
    for header, history, group in active:
        key = header["group_key"]
        group = _recon_group_of(group)
        if group.get("root_id") is None:
            group["root_id"] = header["id"]
        group_books = {item["book_id"] for item in _group_books(group) if isinstance(item, dict)}
        if group.get("book_id") is not None:
            group_books.add(group["book_id"])
        bank_snaps = [t for t in group.get("bank_snapshot") or [] if isinstance(t, dict)]
        entry_snaps = [e for e in group.get("entry_snapshot") or [] if isinstance(e, dict)]
        live_bank = []
        ok = True
        for snap in bank_snaps:
            tx = tx_map.get(snap.get("id"))
            if tx is None or tx.get("ownership") == "CONFLICT":
                ok = False
                break
            if entry_snaps and tx.get("owner_book_id") not in (None, *group_books):
                ok = False
                break
            live_bank.append(tx)
        matched = _match_group_entries(entry_snaps, entry_by_id, by_voucher) if ok else None
        if ok and matched is None:
            ok = False
        computed = _recon_amounts(live_bank, matched) if ok else None
        stored_diff = group.get("diff_cents")
        if ok:
            if computed is None or type(stored_diff) is not int:
                ok = False
            elif stored_diff == 0:
                ok = computed["diff_cents"] == 0
            else:
                ok = computed["diff_cents"] == stored_diff
        if not ok:
            dissolved_keys.add(key)
            dissolves.append({"header_id": header["id"],
                              "header_book_id": header["book_id"], "group_key": key})
            continue
        updated = dict(group)
        updated["bank"] = [tx["id"] for tx in live_bank]
        updated["entries"] = [entry["id"] for entry in matched]
        updated["bank_snapshot"] = [_bank_signature(tx) for tx in live_bank]
        updated["entry_snapshot"] = [_entry_signature(entry) for entry in matched]
        updated.update(computed)
        if matched:
            updated["books"] = _recon_shares(matched, bool(live_bank))
        updated["books"] = _group_books(updated)
        changed = any(updated.get(field) != group.get(field) for field in (
            "bank", "entries", "bank_snapshot", "entry_snapshot",
            "amount_cents", "entry_amount_cents", "diff_cents", "direction", "books"))
        if changed:
            payload = {k: v for k, v in _jsonable(updated).items()
                       if k not in ("id", "active", "stale")}
            refreshes.append({
                "header_id": header["id"], "header_book_id": header["book_id"],
                "history_id": history["id"], "history_book_id": history["book_id"],
                "group_key": key, "root_id": group.get("root_id") or header["id"],
                "payload": payload, "entry_ids": updated["entries"],
            })
        kept.append((header["group_key"], updated))
    maintain = getattr(ctx.data, "maintain_recon_groups", None)
    if maintain is not None and (dissolves or refreshes):
        maintain(int(card_id), dissolves=dissolves, refreshes=refreshes)
    return kept, dissolved_keys


def _live_entries_for_groups(ctx, members, book_ids, groups, fallback_entries=None):
    """取生效核对组涉及分录（含同凭证重建后的新分录）的实时字段。

    不按月份收窄：凭证改期后分录仍在同一本账里，差额没变就该保留关联。
    """
    entry_ids, voucher_ids = [], []
    for group in groups:
        for snap in _recon_group_of(group).get("entry_snapshot") or []:
            if not isinstance(snap, dict):
                continue
            if type(snap.get("id")) is int:
                entry_ids.append(snap["id"])
            if snap.get("voucher_id") is not None:
                voucher_ids.append(snap["voucher_id"])
    fetch = getattr(ctx, "entries_for_recon", None)
    if fetch is None:
        rows = list(fallback_entries or [])
    elif entry_ids or voucher_ids:
        rows = list(fetch(sorted(set(entry_ids)), set(book_ids),
                          sorted(set(voucher_ids))).values())
    else:
        rows = []
    out = []
    for entry in rows:
        if not any(entry.get("book_id") == m["book_id"]
                   and str(entry.get("subject_code") or "").startswith(m.get("subject_code") or "")
                   for m in members):
            continue
        out.append(entry)
    return out


def _group_books(group):
    """核对组落在哪几本账、各记多少 —— **一组可以跨账套**（1.5.0 起）。

    一段银行到账可以同时对应几本账的凭证（例：门店 A 的美团结算里含着
    门店 B 的刷单收入，账本各自记各的）。因此组里存 ``books``：
    ``[{"book_id": .., "amount_cents": ..}]``，按金额从大到小。

    **老记录从分录快照反推**：1.5.0 之前写下的组只有一个 ``book_id``，
    那时一条核对组只能落一本账，反推出来的就是那一本、全额，与当年
    写下的完全一致 —— 不迁移、不改写历史，读的时候补齐即可。
    """
    group = _recon_group_of(group)
    books = group.get("books")
    if isinstance(books, list) and books:
        return books
    totals = {}
    for entry in group.get("entry_snapshot") or []:
        if not isinstance(entry, dict):
            continue
        book_id, amount = entry.get("book_id"), entry.get("amount_cents")
        if type(book_id) is not int or type(amount) is not int:
            continue
        totals[book_id] = totals.get(book_id, 0) + amount
    return [{"book_id": book_id, "amount_cents": totals[book_id]}
            for book_id in sorted(totals, key=lambda item: (-totals[item], item))]


def _owner_label(tx, group, names):
    """归属账套 —— **进过核对组的行按组分账显示**，没进过的按归属证据。

    跨账套的组，一段到账同时落在几本账上：只报「落点那本账」，会把另一本账记
    进去的那一份说没看见。单账套的组（季付那一类：一笔付款对连续三个月的凭证）
    就报那一本。**没进核对组的行不动** —— 归属只由归属表或人工指定说了算。
    """
    if group:
        books = [item for item in _group_books(group) if isinstance(item, dict)]
        if len(books) > 1:
            parts = []
            for item in books:
                amount = item.get("amount_cents")
                parts.append("%s %s" % (
                    names.get(item.get("book_id"), {}).get("name", item.get("book_id")),
                    money(amount) if type(amount) is int else ""))
            return " + ".join(parts)
        if books:
            return names.get(books[0].get("book_id"), {}).get("name", "")
    return names.get(tx.get("owner_book_id"), {}).get("name", "")


def _signed_tx_cents(tx):
    """银行流水按资金方向取带符号分值：IN 为正，OUT 为负。"""
    return tx["amount_cents"] * (1 if tx.get("direction") == "IN" else -1)


def _signed_entry_cents(entry):
    """账面分录按银行存款口径取带符号分值：借方 DEBIT 为正，贷方 CREDIT 为负。"""
    return entry["amount_cents"] * (1 if entry.get("direction") == "DEBIT" else -1)


def _group_view(group, active=True):
    """核对组给页面的形状 —— 与工作台 ``groups`` 里的那一份同款。

    页面在「确认核对」之后**不再重拉整个工作台**（那份要 0.9 MB、
    一次往返一秒多），改用这一份直接打补丁；所以这里的字段必须
    和工作台里的完全一致，否则页面上的核对状态会和工作台对不上。
    """
    cleaned = _recon_group_of(group)
    return {**cleaned, "id": cleaned.get("root_id"), "active": active}


def _target_book_hint(payload):
    """从客户端送来的分录快照里取出「这次核对落在哪本账」的提示。

    **这是提示，不是依据**：真正判定靠服务器重算这些账套的分录 ——
    提示指向的账里找不到这些分录就一律 409，页面上选得到、服务器认不出
    的分录照样写不进去。

    快照缺失、或者快照本身指向好几本账（跨账套核对），就返回 ``None``：
    那就不缩小范围，按从前的方式把全部账套重算一遍（行为一模一样，
    只是慢一点）。
    """
    snapshot = payload.get("entry_snapshot")
    if not isinstance(snapshot, list) or not snapshot:
        return None
    books = set()
    for item in snapshot:
        if not isinstance(item, dict):
            continue
        book_id = item.get("book_id")
        if type(book_id) is int and 1 <= book_id <= DB_INT_MAX:
            books.add(book_id)
    if len(books) != 1:
        return None
    return next(iter(books))


def _book_period_labels(ctx, visible_books, only_book=None):
    """各成员账套**自己有的会计期间**（月份标签）。

    **为什么不用银行流水的月份**：这张卡没有对账单就没有银行流水 —— 账面侧
    取的是**账上那一本**，它的区间由账上的会计期间决定，不是由银行原件决定。
    """
    labels = set()
    for book in visible_books:
        bid = book["id"]
        if only_book is not None and bid != only_book:
            continue
        try:
            periods = ctx.period_list(bid)
        except HTTPException:
            # 这本账读不了 —— 跳过它，别让整条线都读不出来。
            continue
        for period in periods or []:
            labels.add(_month_label(int(period.get("year") or 0),
                                    int(period.get("month") or 0)))
    return sorted(labels)


def _live_workspace(ctx, card_id, only_book=None, with_ledger=True, book_only=False,
                    *, include_history=True, include_extras=True,
                    skip_bank=False, skip_recon=False, only_months=None):
    """取这张卡的工作台模型。

    ``only_book`` —— 只算**这一本账**的账面侧（明细账、余额锚点、分录匹配）。
    单账套的核对只需要这一本；跨账套核对不传，按全部账套算 ——
    传错范围会让「页面选得到的分录服务器认不出」。

    ``with_ledger=False`` —— 账面侧整段不算（只需要银行侧时用）。
    这时没有「分录变没变」的依据，核对组原样带出，不做自动解散。

    ``book_only=True`` —— **只读账面侧**（银行侧可以没有）。
    这张卡还没上传对账单时，账面那条线照样读得到：期间改由**各成员账套自己的
    会计期间**决定，银行侧空着。
    """
    card = _card(ctx, card_id)
    books = _books(ctx)
    members = [m for m in _members(ctx, card_id, books) if m.get("enabled", True)]
    book_ids = {m["book_id"] for m in members}
    # **先认这本账是不是成员**：不是成员时，没对账单的路会落进「期间算不出来」
    # 那句「先去登记账套与科目」—— 那是另一回事，会把人带偏。
    if only_book is not None and only_book not in book_ids:
        _fail("这本账不是这张卡的成员账套。")
    visible_books = [dict(b) for b in books if b["id"] in book_ids]
    bank_row_count = 0
    if skip_bank:
        statements, allocations, rows = [], [], []
        labels = []
        bank_span_fn = getattr(ctx.data, "bank_date_span", None)
        if bank_span_fn is not None:
            bank_row_count, raw_min, raw_max = bank_span_fn(int(card_id))
            min_d = raw_min.isoformat() if isinstance(raw_min, date) else (_text(raw_min) if raw_min else "")
            max_d = raw_max.isoformat() if isinstance(raw_max, date) else (_text(raw_max) if raw_max else "")
            if min_d and max_d:
                lo = previous_month(min_d[:7])
                hi = max_d[:7]
                lo_index = int(lo[:4]) * 12 + int(lo[5:]) - 1
                hi_index = int(hi[:4]) * 12 + int(hi[5:]) - 1
                labels = ["%04d-%02d" % (n // 12, n % 12 + 1) for n in range(lo_index, hi_index + 1)]
            elif bank_row_count > 0:
                _fail("对账单没有可识别的银行日期，请在原始资料中校正解析。")
        if not labels and book_only:
            labels = _book_period_labels(ctx, visible_books, only_book)
    else:
        # 对账单、归属、流水行：**跨账套各读一次**。从前是「按账套读一遍再合并」，
        # 读几次随账套数涨；这些表**总共只有一百多行**，读一百多遍同一批数据
        # （见 _read_across）。
        statements = _read_across(ctx, STMT_TABLE, books=books, where={"card_id": int(card_id)})
        allocations = _read_across(ctx, ALLOC_TABLE, books=books, where={"card_id": int(card_id)})
        rows = _stmt_rows_many(ctx, statements, books)
        labels = []
        if rows:
            days = sorted(_text(r.get("tx_date"))[:10] for r in rows if r.get("tx_date"))
            if not days:
                _fail("对账单没有可识别的银行日期，请在原始资料中校正解析。")
            lo = previous_month(days[0][:7])
            hi = days[-1][:7]
            lo_index = int(lo[:4]) * 12 + int(lo[5:]) - 1
            hi_index = int(hi[:4]) * 12 + int(hi[5:]) - 1
            labels = ["%04d-%02d" % (n // 12, n % 12 + 1) for n in range(lo_index, hi_index + 1)]
        elif book_only:
            # **没有对账单也要能读账面侧**：期间来自各成员账套自己的会计期间。
            labels = _book_period_labels(ctx, visible_books, only_book)
    if not labels:
        # 空模型也带上**完整的卡行**：MCP 让 ``get_fund_line`` 在「没有可读流水」
        # 时降级成一条空线（而不是报错），那条线仍要说出银行名与账号尾号 ——
        # 只给 id 与 name 的话，agent 分不清自己问的是哪张卡。
        return {"empty": True, "card": card,
                "members": members, "books": visible_books, "imports": []}
    all_labels = list(labels)
    if only_months:
        query_labels = [m for m in labels if m in only_months] or list(labels)
    else:
        query_labels = list(labels)
    # 账簿覆盖哪些月份，由**这张卡的区间**决定：银行流水覆盖的区间（有对账单
    # 时），或各成员账套自己的会计期间（没有对账单时）—— 不由「哪几本账这一年
    # 有余额锚点」决定。否则「只算被选中那本账」的核对路径与「算全部账套」的
    # 工作台会给出不同的分录清单 —— 页面选得到的分录，服务器却认不出来。
    month_gate = sorted(set(query_labels) | {previous_month(query_labels[0])})
    entries, anchors, errors = [], [], []
    batch_ledger_fn = getattr(ctx, "batch_live_ledger", None)
    if with_ledger and batch_ledger_fn is not None:
        raw_entries, raw_leaf_anchors, errors = batch_ledger_fn(
            visible_books, members, query_labels, only_book=only_book,
        )
        for item in raw_entries:
            item["amount"] = _money(item.get("amount"))
            entries.append(item)
        for item in raw_leaf_anchors:
            anchors.append({
                "book_id": item["book_id"],
                "subject_code": item["subject_code"],
                "month": item["month"],
                "status": item["status"],
                **{k: _money(item[k]) for k in ("opening", "debit", "credit", "closing")},
            })
    elif with_ledger:
        for book in visible_books:
            bid = book["id"]
            if only_book is not None and bid != only_book:
                continue
            try:
                periods = ctx.period_list(bid)
            except HTTPException as exc:
                # 这本账的期间表读不了（归档会话过期、没权限）—— 记下来并跳过，
                # 别让一本账的读错误把整条线都带走。
                errors.append({"book_id": bid, "error": _detail(exc)})
                continue
            by_month = {_month_label(int(p["year"]), int(p["month"])): p for p in periods}
            if periods:
                first = min(periods, key=lambda p: p["ord"])
                book.update(start_year=first["year"], start_month=first["month"])
            roots = sorted({m["subject_code"] for m in members if m["book_id"] == bid})
            roots = [code for code in roots if not any(code != other and code.startswith(other) for other in roots)]
            for year in sorted({int(m[:4]) for m in query_labels}):
                wanted = [label for label in query_labels if label.startswith(str(year)) and label in by_month]
                if not wanted:
                    continue
                try:
                    subjects = ctx.subject_read(bid, year)
                    leaf_codes = [s["code"] for s in subjects if s.get("is_leaf") and any(s["code"].startswith(code) for code in roots)]
                    if not leaf_codes:
                        errors.append({"book_id": bid, "year": year, "error": "登记范围没有可读的末级科目"})
                        continue
                    result = ctx.detail_ledger_read(bid, leaf_codes, by_month[wanted[0]]["id"],
                                                    by_month[wanted[-1]]["id"], include_unposted=True)
                    leaf_anchors = []
                    for subject in result.get("subjects", []):
                        if not subject.get("ok"):
                            errors.append({"book_id": bid, "year": year, "error": subject.get("error")})
                            continue
                        running = None
                        for index, row in enumerate(subject.get("rows", [])):
                            kind = row.get("kind")
                            if kind == "OPENING":
                                running = _signed_balance(row)
                            elif kind == "MONTH_TOTAL":
                                leaf_anchors.append({"book_id": bid, "subject_code": subject["code"],
                                    "month": row["period"], "opening": _money(running),
                                    "debit": _money(row.get("debit")), "credit": _money(row.get("credit")),
                                    "closing": _money(_signed_balance(row)), "status": "OK"})
                                running = _signed_balance(row)
                            elif kind == "ENTRY":
                                debit, credit = _decimal(row.get("debit")), _decimal(row.get("credit"))
                                side = "DEBIT" if debit and not credit else "CREDIT" if credit and not debit else "UNKNOWN"
                                amount = debit if side == "DEBIT" else credit if side == "CREDIT" else None
                                entries.append({"id": -(len(entries) + 1), "book_id": bid,
                                    "voucher_id": row.get("voucher_id"), "voucher_no": row.get("voucher_no") or "",
                                    "voucher_date": row.get("voucher_date"), "voucher_status": row.get("status"),
                                    "entry_id": row.get("entry_id"),
                                    "year": year, "month": int(row["period"][5:]), "period": row["period"],
                                    "subject_code": row.get("subject_code"), "subject_name": row.get("subject_name"),
                                    "summary": row.get("summary") or "", "direction": side, "amount": _money(amount),
                                    "line_no": index, "reference_ok": False})
                    for root in roots:
                        for month in wanted:
                            parts = [a for a in leaf_anchors if a["month"] == month and a["subject_code"].startswith(root)]
                            expected = [code for code in leaf_codes if code.startswith(root)]
                            if len(parts) != len(expected) or not parts or any(cents(a.get(k)) is None for a in parts for k in ("opening", "debit", "credit", "closing")):
                                continue
                            anchors.append({"book_id": bid, "subject_code": root, "month": month, "status": "OK",
                                **{k: money(sum(cents(a[k]) for a in parts)) for k in ("opening", "debit", "credit", "closing")}})
                except HTTPException as exc:
                    errors.append({"book_id": bid, "year": year, "error": _detail(exc)})
    for book in visible_books:
        bid = book["id"]
        if not with_ledger or (only_book is not None and bid != only_book):
            continue
        # Resolve actual Entry IDs through the host's existing read capability.
        # Buckets with indistinguishable voucher-side lines remain non-confirmable.
        local = [e for e in entries if e["book_id"] == bid and cents(e["amount"]) is not None and cents(e["amount"]) > 0]
        # 按 (凭证, 日期, 金额, 方向) 建一次索引：原来每个桶都要把整个 local
        # 重扫一遍（桶数 × 本账套分录数），大账套上是平方级 —— 本地实测
        # 5,000 条分录时这段就要 1.56s，改成查表后 0.002s。
        local_by_key = defaultdict(list)
        for e in local:
            local_by_key[(int(e["voucher_id"]), str(e["voucher_date"]),
                          cents(e["amount"]), e["direction"])].append(e)
        used_entry_ids = set()
        for start in range(0, len(local), 4000):
            batch = local[start:start + 4000]
            if not batch:
                continue
            # **分录 id 直接从明细账行里拿**（宿主那条能力带上来的）。
            #
            # 以前这里是「把整批分录再喂回宿主 entry_match、按 days_diff==0
            # 反查 id」—— 每次工作台 10 轮调用、30 条 SQL、约 102 ms，全花在
            # 问宿主「我刚给你的这批分录，它们各自的 id 是多少」。
            pools = defaultdict(list)
            for entry in batch:
                key = (int(entry["voucher_id"]), str(entry["voucher_date"]),
                       cents(entry["amount"]), entry["direction"])
                pools[key].append(int(entry["entry_id"]))
            # 同额重复行（同一凭证、同一科目）在核对上没有区别，但**台账里是两条
            # 独立分录**。摘要不必相同——民宿调账常按对方单位写摘要。只要候选 ID
            # 数量与模型行数一致，就按行号顺序各发一个：一条都不许漏，否则整张凭证
            # 会退化成「无可信分录 ID」，调账行就永远连不上。
            buckets = defaultdict(list)
            for entry in batch:
                buckets[(int(entry["voucher_id"]), str(entry["voucher_date"]),
                         cents(entry["amount"]), entry["direction"])].append(entry)
            for key, group in buckets.items():
                same = local_by_key.get(key, [])
                if len(same) != len(group) or not same:
                    continue
                if len({e["subject_code"] for e in same}) != 1:
                    continue
                candidates = sorted({c for c in pools.get(key, []) if c not in used_entry_ids})
                if len(candidates) != len(group):
                    continue
                for entry, entry_id in zip(sorted(group, key=lambda e: e["line_no"]), candidates):
                    entry["id"] = entry_id
                    entry["reference_ok"] = True
                    used_entry_ids.add(entry_id)
    # Aggregate disjoint registered subject roots once per book. The view shows a
    # single book balance even when that card uses several leaf accounts there.
    combined, projection_members = [], []
    # 锚点按 (账套, 月份) 建索引：原来每个月 × 每本账都把整份锚点清单扫一遍。
    anchors_by_book_month = defaultdict(list)
    for anchor in anchors:
        anchors_by_book_month[(anchor["book_id"], anchor["month"])].append(anchor)
    for book in visible_books:
        bid = book["id"]
        roots = sorted({m["subject_code"] for m in members if m["book_id"] == bid})
        roots = [code for code in roots if not any(code != other and code.startswith(other) for other in roots)]
        projection_members.append({"book_id": bid, "card_id": int(card_id), "subject_code": "", "enabled": True})
        for month in query_labels:
            parts = anchors_by_book_month.get((bid, month), [])
            row = {"book_id": bid, "subject_code": "", "month": month, "status": "NO_PERIOD"}
            if len(parts) == len(roots) and parts:
                row.update(status="OK", **{k: money(sum(cents(a[k]) for a in parts)) for k in ("opening", "debit", "credit", "closing")})
            combined.append(row)
    snapshot = {"cards": [card], "books": visible_books, "members": projection_members,
        "statements": statements, "rows": rows, "allocations": allocations, "entries": entries,
        "ledger_anchors": combined, "ledger_months": month_gate,
        "captured_at": datetime.now(timezone.utc).isoformat(), "source": "宿主实时账簿与银行原件"}
    model = build_model(snapshot, int(card_id), allow_empty_bank=bool(book_only or skip_bank),
                        include_extras=include_extras)
    if only_months is not None:
        model["_all_months"] = all_labels
    if skip_bank and bank_row_count > 0:
        model["summary"]["transactions"] = bank_row_count
    model["members"] = _jsonable(members)
    model["ledger"]["read_errors"] = errors
    if errors:
        model["ledger"]["summary"]["chain_ok"] = False
    if skip_recon:
        if not skip_bank:
            owner_rows = _read_across(ctx, RECON_TABLE, books=books,
                                      where={"card_id": int(card_id), "kind": "OWNER"})
            overrides = {}
            for row in sorted(owner_rows, key=lambda r: r["id"]):
                override = _owner_override(row)
                if override is not None:
                    overrides[override[0]] = override[1]
            for tx in model["transactions"]:
                chosen = overrides.get(tx["id"])
                if chosen:
                    tx["ownership"] = "MANUAL"
                    tx["owner_book_id"] = chosen["book_id"]
                    tx["owner_override"] = chosen
        groups, history = [], []
    else:
        read_active = getattr(ctx.data, "read_active_recon", None)
        if read_active is not None:
            records = read_active(int(card_id), include_history_all=include_history)
        else:
            records = _recon_rows(ctx, card_id, books)
        overrides = {}
        for row in sorted([r for r in records if r["kind"] == "OWNER"], key=lambda r: r["id"]):
            override = _owner_override(row)
            if override is not None:
                overrides[override[0]] = override[1]
        for tx in model["transactions"]:
            chosen = overrides.get(tx["id"])
            if chosen:
                tx["ownership"] = "MANUAL"
                tx["owner_book_id"] = chosen["book_id"]
                tx["owner_override"] = chosen
        tx_map = {tx["id"]: tx for tx in model["transactions"]}
        headers = {r["group_key"]: r for r in records if r["kind"] == "GROUP"}
        active_rows = []
        for row in records:
            if row["kind"] != "HISTORY" or row["group_key"] not in headers:
                continue
            active_rows.append((headers[row["group_key"]], row, _recon_group(row)))
        updated_active, dissolved = {}, set()
        if active_rows and with_ledger:
            live_entries = _live_entries_for_groups(
                ctx, members, book_ids, [group for _h, _r, group in active_rows],
                fallback_entries=model["entries"])
            kept, dissolved = _evaluate_recon_groups(
                ctx, card_id, active_rows, tx_map, live_entries)
            updated_active = {key: group for key, group in kept}
        elif active_rows:
            for _header, _row, group in active_rows:
                group["books"] = _group_books(group)
                updated_active[_header["group_key"]] = group
        groups, history = [], []
        for row in records:
            if row["kind"] != "HISTORY":
                continue
            group_key = row["group_key"]
            active = group_key in headers
            if active and group_key in dissolved:
                active = False
                if not include_history:
                    continue
            if active and group_key in updated_active:
                group = dict(updated_active[group_key])
            else:
                group = _recon_group(row)
                if group.get("root_id") is None and group_key in headers:
                    group["root_id"] = headers[group_key]["id"]
            group.update(id=group.get("root_id"), active=active)
            group["books"] = _group_books(group)
            history.append(group)
            if active:
                groups.append(group)
    model.update(groups=groups, history=history,
        can_write_books=[b["id"] for b in books if b.get("can_write")], empty=False)
    model["summary"]["owner_conflicts"] = sum(t["ownership"] == "CONFLICT" for t in model["transactions"])
    return model


def _protect_statement_matches(ctx, stmt, books):
    raw_ids = {r["id"] for r in _stmt_rows(ctx, stmt["id"], books)}
    for record in _recon_rows(ctx, stmt["card_id"], books):
        if record["kind"] == "CLAIM" and record.get("bank_row_id") in raw_ids:
            _fail("这份原件仍有有效核对关系，请先在对账工作台撤销后再删除或重新解析。", 409)


def _delete_original(ctx, relative_path, book_id, *, after_commit=False):
    """删除宿主 ``shared/`` 里这份对账单的原件（F43）。

    宿主只接受 ``shared/<uuid>.<ext>`` 这个形状并校验账套访问权；插件这边
    只把**自己台账里记着的路径**原样交回去，不拼路径、不收外部输入。
    老宿主没有 ``statement.delete`` 能力时保留文件（不静默删台账之外的东西），
    删除失败只记审计，不让已经完成的行处理回滚。
    """
    path = _text(relative_path)
    if not path.startswith("shared/"):
        return False
    try:
        ctx.statement.delete(path, book_id=int(book_id), defer=after_commit)
    except AttributeError:
        return False
    except HTTPException:
        ctx.audit_write("statement_original_cleanup_failed")
        return False
    return True


# --------------------------------------------------------------------------
# 2.4.0：给 AI 对账用的两条线与候选匹配
#
# **为什么要有这三段**（而不是让 AI 自己从工作台那份 0.9MB 的模型里刨）：
#
# 1. **工作台那份模型是给屏幕看的**：一次要读十几本账、拼出整个工作台，
#    返回近 1MB。agent 一次对话里翻这个，不是对账，是搬运。
# 2. **余额必须在整条线上算**：分页返回时若拿当前页从零滚，余额就是假的 ——
#    与页面那条线的口径也会分叉。
# 3. **口径只有一份**：这几段读的就是 :func:`build_model` 那份模型，页面与
#    agent 看到的是同一条线、同一个余额、同一个断点。
#
# 三段都是**只读**：不改归属、不落核对、不制证。
# --------------------------------------------------------------------------

#: 一页最多多少行。
#:
#: 为什么卡在 200：宿主那边 ``data.read`` 单次上限 500，而 agent 一次读太多
#: 反而读不完 —— 一页给够判断的量，剩下的靠翻页。
LINE_PAGE_MAX = 200

#: 一页的默认行数。
LINE_PAGE_DEFAULT = 50


def _page_slice(items, page, page_size):
    """切片并返回 ``(当前页, 每页数, 总数)``。

    **余额不在这里算** —— 余额由 :func:`build_model` 在**整条线**上算完，
    这里只切页。切页之后再滚余额就会得到一个假的余额。
    """
    size = max(1, min(int(page_size or LINE_PAGE_DEFAULT), LINE_PAGE_MAX))
    index = max(1, int(page or 1))
    total = len(items)
    begin = (index - 1) * size
    return items[begin:begin + size], index, size, total


def _reconciled_ids(model):
    """已被核对组占用的银行交易 id —— **只算有效的组**。

    撤销过的组不算：撤销之后那笔交易回到「待核对」，AI 也该这么看它。
    """
    ids = set()
    for group in model.get("groups") or []:
        if not group.get("active"):
            continue
        for item in group.get("bank") or []:
            ids.add(item)
    return ids


#: 资金线异常的可读说法。**kind 保持原样**（调用方按它分支），这里只补一句
#: 人话和定位字段 —— 给 MCP 组的 F47 用。
#:
#: kind 用**宿主权威词表**（``fundline._CHAIN_BREAK_KINDS`` /
#: ``_UNVERIFIABLE_KINDS``）：``balance_gap`` → BALANCE_GAP（断链），
#: ``ambiguous_order`` / ``account_conflict`` / ``incomplete_row`` →
#: AMBIGUOUS_ORDER / ACCOUNT_CONFLICT / INCOMPLETE_ROW（不可判定）。
#: 共享卡分支与普通账户分支必须给同一套口径，agent 才不会对同一类问题
#: 在一张卡上说「断链」、在另一张卡上说「正常」。
CHAIN_ISSUE_MESSAGES = {
    "balance_gap": "银行流水余额断开：上一笔余额 {previous_balance}，"
                   "这一笔之前应为 {next_before_balance}，差 {difference}",
    "incomplete_row": "这笔流水缺少足够的银行字段（流水号/时间/方向/金额/余额），"
                      "无法参与余额连续性校验",
    "ambiguous_order": "同一秒内有多笔流水，按余额无法唯一确定先后顺序",
    "account_conflict": "多行流水的银行标识相同，无法判定是否为同一笔",
}


def _chain_issue_view(issue, transactions, row_to_tx):
    """一条链异常 → 可读 message + 按实际可得的定位字段。

    契约（MCP 组 F47 按这个适配）：
      * ``kind`` 原样保留；
      * ``message`` 是中文人话；
      * ``transaction`` 是交易 id（``tx-N``），能定位时给出；
      * ``tx_date`` / ``month``（YYYY-MM）/ ``book_id`` 从对应交易上取，
        取不到就是空串 / None —— 不猜。
    其余原始字段（``previous_balance``、``rows``、``transactions`` …）一并保留。
    """
    view = dict(issue)
    kind = _text(issue.get("kind")) or "unknown"
    tx_id = _text(issue.get("transaction"))
    tx = transactions.get(tx_id)
    if tx is None:
        for candidate in issue.get("transactions") or []:
            if _text(candidate) in transactions:
                tx_id, tx = _text(candidate), transactions[_text(candidate)]
                break
    if tx is None:
        for row_id in issue.get("rows") or []:
            mapped = row_to_tx.get(int(row_id)) if isinstance(row_id, int) else None
            if mapped:
                tx_id, tx = mapped, transactions.get(mapped)
                break
    tx = tx or {}
    template = CHAIN_ISSUE_MESSAGES.get(kind)
    if template:
        message = template.format(
            previous_balance=_text(issue.get("previous_balance")) or "未知",
            next_before_balance=_text(issue.get("next_before_balance")) or "未知",
            difference=_text(issue.get("difference")) or "未知")
    else:
        message = "资金线存在一处未识别的异常（%s）" % kind
    view.update({
        "kind": kind,
        "message": message,
        "transaction": tx_id or None,
        "tx_date": _text(tx.get("tx_date")),
        "month": _text(tx.get("tx_date"))[:7],
        "book_id": tx.get("owner_book_id"),
    })
    return view


def _fund_line_view(model, *, month=None, page=1, page_size=LINE_PAGE_DEFAULT,
                    order="asc", keyword=None, direction=None,
                    min_amount=None, max_amount=None, reconciled_override=None):
    """银行侧连续资金线（整卡合并去重后按银行时间排列的一条线）。"""
    transactions = list(model.get("transactions") or [])
    # **改动前的原样**只用来回答「银行侧到底有没有东西」：下面的 direction /
    # keyword / 金额筛选会把 ``transactions`` 换成子集，用子集判就会把
    # 「筛出来是空的」说成「这张卡没有流水」。
    bank_available = bool(transactions)
    months = model.get("months") or []
    available = [_text(item.get("month")) for item in months]
    wanted = _text(month)
    if wanted:
        if wanted not in available:
            _fail("这张卡没有 %s 的银行流水（现有月份：%s）。"
                  % (wanted, "、".join(available) if available else "无"))
        transactions = [tx for tx in transactions
                        if _text(tx.get("tx_date"))[:7] == wanted]
    if direction:
        want_dir = str(direction).strip().upper()
        transactions = [tx for tx in transactions if _text(tx.get("direction")).upper() == want_dir]
    if keyword:
        kw = str(keyword).strip().casefold()
        transactions = [
            tx for tx in transactions
            if kw in _text(tx.get("summary")).casefold()
            or kw in _text(tx.get("purpose")).casefold()
            or kw in _text(tx.get("counterparty")).casefold()
        ]
    if min_amount is not None or max_amount is not None:
        filtered = []
        for tx in transactions:
            try:
                amt = Decimal(str(tx.get("amount") or "0"))
            except Exception:
                continue
            if min_amount is not None and amt < min_amount:
                continue
            if max_amount is not None and amt > max_amount:
                continue
            filtered.append(tx)
        transactions = filtered
    if order == "desc":
        transactions.reverse()
    window, index, size, total = _page_slice(transactions, page, page_size)
    reconciled = reconciled_override if reconciled_override is not None else _reconciled_ids(model)

    if wanted:
        summary = next((item for item in months if _text(item.get("month")) == wanted), {})
        totals = {"income": _money(summary.get("income")), "expense": _money(summary.get("expense")),
                  "opening": _money(summary.get("opening")), "closing": _money(summary.get("closing")),
                  "count": int(summary.get("count") or 0),
                  "raw_row_count": int(summary.get("count") or 0),
                  "statement_count": 0, "merged_source_count": 0}
    else:
        summary = model.get("summary") or {}
        totals = {"income": _money(summary.get("income")), "expense": _money(summary.get("expense")),
                  "opening": _money(summary.get("opening_inferred")), "closing": _money(summary.get("closing_observed")),
                  "count": int(summary.get("transactions") or 0),
                  "raw_row_count": int(summary.get("raw_rows") or 0),
                  "statement_count": int(summary.get("statements") or 0),
                  "merged_source_count": int(summary.get("reused_source_rows") or 0)}
    if not bank_available:
        # 一条流水都没有时合计就是 0（不是「未知」）：留空串会让上层做
        # 「收入 - 支出」时撞上 Decimal("") —— 空线自己先给对。
        totals["income"], totals["expense"] = "0.00", "0.00"

    rows = []
    for tx in window:
        rows.append({
            "id": _text(tx.get("id")),
            "tx_date": _text(tx.get("tx_date")),
            "tx_time": _text(tx.get("tx_time")),
            "direction": _text(tx.get("direction")),
            "amount": _money(tx.get("amount")),
            "balance": _money(tx.get("balance")),
            # before_cents 是**分**，要用 money() 换算成元 —— 直接 _money 会大 100 倍
            "before_balance": money(tx.get("before_cents")),
            "counterparty": _text(tx.get("counterparty")),
            "summary": _text(tx.get("summary")),
            "purpose": _text(tx.get("purpose")),
            # 归属：MANUAL=人工指定 / PRESCREENED=按账上同额分录初筛 /
            # UNASSIGNED=还没归属 / CONFLICT=几本账都像，得人定。
            "ownership": _text(tx.get("ownership")),
            "owner_book_id": tx.get("owner_book_id"),
            "owner_name": _text(tx.get("owner_name")),
            "source_count": len(tx.get("sources") or []),
            "reconciled": _text(tx.get("id")) in reconciled,
        })

    transactions_by_id = {_text(tx.get("id")): tx for tx in model.get("transactions") or []}
    row_to_tx = {}
    for tx in model.get("transactions") or []:
        for source in tx.get("sources") or []:
            row_id = source.get("row_id")
            if isinstance(row_id, int):
                row_to_tx[row_id] = _text(tx.get("id"))
    issues = [_chain_issue_view(issue, transactions_by_id, row_to_tx)
              for issue in model.get("issues") or [] if isinstance(issue, dict)]
    broken_total = sum(1 for item in issues if _text(item.get("severity")) == "error")
    unverifiable_total = len(issues) - broken_total
    card = model.get("card") or {}
    return {
        "card": {"id": card.get("id"), "name": _text(card.get("name")),
                 "bank_name": _text(card.get("bank_name")),
                 "account_no": _text(card.get("account_no") or card.get("last4")),
                 "currency": _text(card.get("currency")) or "CNY"},
        # 与账面侧那两个视图同一个键、同一个含义：这张卡**有没有可读的流水**。
        "bank_available": bank_available,
        "members": [{"book_id": m.get("book_id"), "book_name": _text(m.get("book_name")),
                     "subject_code": _text(m.get("subject_code")),
                     "subject_name": _text(m.get("subject_name"))}
                    for m in (model.get("members") or [])],
        "scope": {"months": available, "month": wanted or None,
                  "from_date": _text((model.get("summary") or {}).get("first_date")),
                  "to_date": _text((model.get("summary") or {}).get("last_date"))},
        "totals": totals,
        "chain": {"ok": bool((model.get("summary") or {}).get("chain_ok")),
                  "issue_count": len(issues),
                  "broken_count": broken_total,
                  "unverifiable_count": unverifiable_total,
                  "issues": issues[:50]},
        "rows": rows,
        "page": index, "page_size": size, "total": total,
    }


def _ledger_line_view(model, *, book_id=None, month=None,
                      page=1, page_size=LINE_PAGE_DEFAULT,
                      reconciled_filter=None, posted_filter=None, direction=None,
                      reconciled_override=None, all_months=None):
    """账面侧资金线（各成员账套登记科目上的逐笔分录与逐期余额）。"""
    entries = list(model.get("entries") or [])
    ledger = model.get("ledger") or {}
    periods = ledger.get("months") or []
    wanted_book = int(book_id) if book_id else None
    wanted_month = _text(month)

    if wanted_book:
        members = [m for m in (model.get("members") or []) if int(m.get("book_id") or 0) == wanted_book]
        if not members:
            _fail("这本账不是这张卡的成员账套。")
    if wanted_month:
        available = list(all_months) if all_months is not None else [_text(item.get("month")) for item in periods]
        if wanted_month not in available:
            _fail("账面资金线没有 %s 这个期间（现有期间：%s）。"
                  % (wanted_month, "、".join(available) if available else "无"))
        entries = [entry for entry in entries if _text(entry.get("period")) == wanted_month]
    if wanted_book:
        entries = [entry for entry in entries if int(entry.get("book_id") or 0) == wanted_book]

    # 按过滤后（但未按行级 reconciled/posted/direction 筛前）的分录统计每期笔数，修正单账套期间 count。
    scoped_entry_count = len(entries)
    scoped_month_counts: dict[str, int] = {}
    for entry in entries:
        m = _text(entry.get("period"))
        scoped_month_counts[m] = scoped_month_counts.get(m, 0) + 1

    if reconciled_override is not None:
        reconciled = reconciled_override
    else:
        reconciled = set()
        for group in model.get("groups") or []:
            if not group.get("active"):
                continue
            for item in group.get("entries") or []:
                reconciled.add(item)

    if reconciled_filter is not None:
        want_rec = bool(reconciled_filter)
        entries = [e for e in entries if (e.get("id") in reconciled) is want_rec]
    if posted_filter is not None:
        want_posted = bool(posted_filter)
        entries = [e for e in entries if (_text(e.get("voucher_status")) == "POSTED") is want_posted]
    if direction:
        want_dir = str(direction).strip().upper()
        entries = [e for e in entries if _text(e.get("direction")).upper() == want_dir]

    window, index, size, total = _page_slice(entries, page, page_size)

    rows = []
    for entry in window:
        rows.append({
            "id": entry.get("id"),
            "voucher_id": entry.get("voucher_id"),
            "book_id": entry.get("book_id"),
            "book_name": _text(entry.get("book_name")),
            "period": _text(entry.get("period")),
            "voucher_date": _text(entry.get("voucher_date")),
            "voucher_no": _text(entry.get("voucher_no")),
            "posted": _text(entry.get("voucher_status")) == "POSTED",
            "voucher_status": _text(entry.get("voucher_status")),
            "subject_code": _text(entry.get("subject_code")),
            "subject_name": _text(entry.get("subject_name")),
            "summary": _text(entry.get("summary")),
            "direction": _text(entry.get("direction")),
            "amount": _money(entry.get("amount")),
            "book_balance": money(entry.get("book_balance_cents")),
            "aggregate_balance": money(entry.get("book_balance_cents") if wanted_book
                                       else entry.get("aggregate_balance_cents")),
            "reconciled": entry.get("id") in reconciled,
        })

    period_rows = []
    for item in periods:
        books = item.get("books") or []
        book_item = next((b for b in books
                          if int(b.get("book_id") or 0) == wanted_book), None) if wanted_book else None
        if wanted_book and book_item is None:
            continue
        m_code = _text(item.get("month"))
        if wanted_month and m_code != wanted_month:
            continue
        if wanted_book:
            opening = money(book_item.get("opening_cents"))
            debit = money(book_item.get("debit_cents"))
            credit = money(book_item.get("credit_cents"))
            closing = money(book_item.get("closing_cents"))
            complete = bool(book_item.get("valid"))
            coverage, expected = 1, 1
            missing = [wanted_book] if wanted_book in [int(b) for b in item.get("missing") or []] else []
            unopened = [wanted_book] if wanted_book in [int(b) for b in item.get("unopened") or []] else []
            m_count = scoped_month_counts.get(m_code, 0)
        else:
            opening = _money(item.get("opening"))
            debit = _money(item.get("debit"))
            credit = _money(item.get("credit"))
            closing = _money(item.get("closing"))
            complete = bool(item.get("complete"))
            coverage = int(item.get("coverage") or 0)
            expected = int(item.get("expected") or 0)
            missing = [int(b) for b in item.get("missing") or []]
            unopened = [int(b) for b in item.get("unopened") or []]
            m_count = int(item.get("count") or 0)
        period_rows.append({
            "month": m_code,
            "opening": opening,
            "debit": debit,
            "credit": credit,
            "closing": closing,
            "count": m_count,
            "complete": complete,
            "coverage": coverage,
            "expected": expected,
            "missing": missing,
            "unopened": unopened,
        })

    card = model.get("card") or {}
    summary = ledger.get("summary") or {}
    issues = list(ledger.get("issues") or [])
    issue_count = int(summary.get("issues") or 0)
    if wanted_book or wanted_month:
        if wanted_book:
            issues = [issue for issue in issues if issue.get("book_id") == wanted_book]
        if wanted_month:
            issues = [issue for issue in issues
                      if not issue.get("month") or _text(issue.get("month")) == wanted_month]
        complete_all = bool(period_rows) and all(row["complete"] for row in period_rows)
        has_totals = bool(period_rows) and all(
            cents(row["debit"]) is not None and cents(row["credit"]) is not None
            for row in period_rows
        )
        scope_bridges = [
            b for b in (ledger.get("bridges") or [])
            if (not wanted_book or int(b.get("book_id") or 0) == wanted_book)
            and (not wanted_month or _text(b.get("month")) == wanted_month)
        ]
        summary = {
            "chain_ok": complete_all and not issues,
            "issue_count": len(issues),
            "opening": period_rows[0]["opening"] if period_rows else None,
            "closing": period_rows[-1]["closing"] if period_rows else None,
            "debit": money(sum(cents(row["debit"]) or 0 for row in period_rows)) if has_totals else None,
            "credit": money(sum(cents(row["credit"]) or 0 for row in period_rows)) if has_totals else None,
            "scope_opening": money(sum(int(b.get("amount_cents") or 0) for b in scope_bridges)),
            "entry_count": scoped_entry_count,
            "from_month": period_rows[0]["month"] if period_rows else None,
            "to_month": period_rows[-1]["month"] if period_rows else None,
        }
        issue_count = len(issues)
    return {
        "card": {"id": card.get("id"), "name": _text(card.get("name")),
                 "bank_name": _text(card.get("bank_name")),
                 "account_no": _text(card.get("account_no") or card.get("last4")),
                 "currency": _text(card.get("currency")) or "CNY"},
        # **银行侧有没有东西** —— 这张卡还没上传对账单时它是 False。
        # 不给这个标志，AI 会把「账面侧读到了」当成「两边对过了」。
        "bank_available": bool((model.get("summary") or {}).get("transactions")),
        "members": [{"book_id": m.get("book_id"), "book_name": _text(m.get("book_name")),
                     "subject_code": _text(m.get("subject_code")),
                     "subject_name": _text(m.get("subject_name"))}
                    for m in (model.get("members") or [])],
        "periods": period_rows,
        "bridges": ledger.get("bridges") or [],
        "summary": {"chain_ok": bool(summary.get("chain_ok")),
                    "issue_count": issue_count,
                    "opening": _money(summary.get("opening")),
                    "closing": _money(summary.get("closing")),
                    "debit": _money(summary.get("debit")),
                    "credit": _money(summary.get("credit")),
                    "scope_opening": _money(summary.get("scope_opening")),
                    "entry_count": int(summary.get("entry_count") or 0),
                    "from_month": _text(summary.get("from_month")),
                    "to_month": _text(summary.get("to_month"))},
        "issues": issues[:50],
        "read_errors": ledger.get("read_errors") or [],
        "rows": rows,
        "page": index, "page_size": size, "total": total,
    }


def _voucher_links_view(model, *, month=None, book_id=None, tx_id=None,
                        voucher_id=None, voucher_no=None, page=1,
                        page_size=LINE_PAGE_DEFAULT):
    """流水 ↔ 凭证的**关联**（只读）—— 一条有效的核对组就是一条关联。

    **一条关联可以连着好几笔流水、好几张凭证**（跨月容缺、跨账套核对都是
    常态）：所以这里按**组**给，不拆成「一笔配一张」—— 组里哪笔流水配哪张
    凭证本来就没有单说过，拆开就等于替人编一个一对一。

    **只给已经记下来的关联**（有效的人工核对组）：不给候选、不给推断 ——
    候选是结论，不是事实。

    改账后仍成立的组会在读取时把快照迁到当前分录；差额变化或由平变不平
    的组则已经自动解散（只留 HISTORY），因此这里只给仍然有效的关联。

    按**流水**查传 ``tx_id``，按**凭证**查传 ``voucher_id``（或 ``book_id`` +
    ``voucher_no``）；``month`` 按**流水月份**筛，``book_id`` 按**凭证在
    哪本账**筛。
    """
    names = _book_names(model.get("books") or [])
    tx_map = {_text(tx.get("id")): tx for tx in model.get("transactions") or []}

    def bank_rows(group):
        rows = []
        for item in group.get("bank_snapshot") or []:
            if not isinstance(item, dict):
                continue
            key = _text(item.get("id"))
            live = tx_map.get(key) or {}
            rows.append({
                "id": key,
                "tx_date": _text(item.get("tx_date")),
                "tx_time": _text(item.get("tx_time")),
                "direction": _text(item.get("direction")),
                "amount": money(item.get("amount_cents")),
                "balance": money(item.get("balance_cents")),
                "counterparty": _text(live.get("counterparty")),
                "summary": _text(live.get("summary")),
                "purpose": _text(live.get("purpose")),
                "ownership": _text(live.get("ownership")),
                "owner_book_id": live.get("owner_book_id"),
                "owner_name": _text(live.get("owner_name")),
            })
        return rows

    def voucher_rows(group):
        rows = []
        for item in group.get("entry_snapshot") or []:
            if not isinstance(item, dict):
                continue
            bid = item.get("book_id")
            rows.append({
                "entry_id": item.get("id"),
                "book_id": bid,
                "book_name": _text(names.get(bid, {}).get("name")),
                "voucher_id": item.get("voucher_id"),
                "voucher_no": _text(item.get("voucher_no")),
                "voucher_date": _text(item.get("voucher_date")),
                "period": _text(item.get("period")),
                "subject_code": _text(item.get("subject_code")),
                "summary": _text(item.get("summary")),
                "direction": _text(item.get("direction")),
                "amount": money(item.get("amount_cents")),
                "voucher_status": _text(item.get("voucher_status")),
            })
        return rows

    wanted_month = _text(month)
    wanted_book = int(book_id) if book_id is not None else None
    wanted_tx = _text(tx_id)
    wanted_voucher = int(voucher_id) if voucher_id is not None else None
    wanted_no = _text(voucher_no)

    picked = []
    for group in model.get("groups") or []:
        group = _recon_group_of(group)
        bank, vouchers = bank_rows(group), voucher_rows(group)
        if wanted_tx and not any(row["id"] == wanted_tx for row in bank):
            continue
        if wanted_month and not any(row["tx_date"][:7] == wanted_month for row in bank):
            continue
        if wanted_book is not None and not any(row["book_id"] == wanted_book
                                               for row in vouchers):
            continue
        if wanted_voucher is not None and not any(row["voucher_id"] == wanted_voucher
                                                  for row in vouchers):
            continue
        if wanted_no and not any(row["voucher_no"] == wanted_no for row in vouchers):
            continue
        picked.append((group, bank, vouchers))

    window, index, size, total = _page_slice(picked, page, page_size)
    links = []
    for group, bank, vouchers in window:
        links.append({
            "id": group.get("root_id"),
            "direction": _text(group.get("direction")),
            "amount": money(group.get("amount_cents")),
            "voucher_amount": money(group.get("entry_amount_cents")),
            "difference": money(group.get("diff_cents")),
            "note": _text(group.get("note")),
            "created_at": _text(group.get("created_at")),
            "books": [{"book_id": item.get("book_id"),
                       "book_name": _text(names.get(item.get("book_id"), {}).get("name")),
                       "amount": money(item.get("amount_cents"))}
                      for item in group.get("books") or [] if isinstance(item, dict)],
            "bank": bank,
            "vouchers": vouchers,
        })

    def _voucher_key(vouchers):
        return {(_text(row["book_id"]), row["voucher_id"] if row["voucher_id"] is not None
                 else row["voucher_no"]) for row in vouchers}

    all_vouchers = set()
    for _group, _bank, vouchers in picked:
        all_vouchers |= _voucher_key(vouchers)
    return {
        "card": {"id": (model.get("card") or {}).get("id"),
                 "name": _text((model.get("card") or {}).get("name")),
                 "currency": _text((model.get("card") or {}).get("currency")) or "CNY"},
        # **银行侧有没有东西** —— 这张卡还没上传对账单时它是 False：
        # 那时没有任何流水可关联，AI 才分得清「没有关联」与「没有流水」。
        "bank_available": bool((model.get("summary") or {}).get("transactions")),
        "members": [{"book_id": m.get("book_id"), "book_name": _text(m.get("book_name")),
                     "subject_code": _text(m.get("subject_code")),
                     "subject_name": _text(m.get("subject_name"))}
                    for m in (model.get("members") or [])],
        # 计数是**全范围**的（不是这一页）：分页里的几个数回答不了
        # 「这张卡一共有多少条关联」。
        "counts": {"links": len(picked),
                   "bank_rows": sum(len(bank) for _g, bank, _v in picked),
                   "vouchers": len(all_vouchers),
                   "offset_links": sum(
                       1 for group, bank, _v in picked
                       if group.get("direction") == "OFFSET"
                       or (not bank and not group.get("diff_cents"))
                   )},
        "links": links,
        "page": index, "page_size": size, "total": total,
    }


def register_workspace(router):

    # ---------------------------------------------------------------- 两条线（只读）












    router.get("/cards/{card_id}/workspace", workspace)
    # 2.4.0：两条线与候选匹配的**只读**入口（给 AI 对账用）。
    router.get("/cards/{card_id}/fund-line", fund_line)
    router.get("/cards/{card_id}/ledger-line", ledger_line)
    # 2.9.9：流水 ↔ 凭证的关联（有效核对组；一对多、多对多都按组给）。
    router.get("/cards/{card_id}/voucher-links", voucher_links)
    # 2.9.10：MCP 建立关联（快照由服务器自己取，校验与页面同一条路径）。
    router.post("/cards/{card_id}/voucher-links", link)
    router.get("/cards/{card_id}/candidates", candidates)
    router.post("/cards/{card_id}/ownership", set_owner)
    router.post("/cards/{card_id}/reconciliations", confirm)
    router.post("/cards/{card_id}/export-view", export_view)
    router.add("/cards/{card_id}/reconciliations/{group_id}", update_reconciliation, ["PATCH"])
    router.add("/cards/{card_id}/reconciliations/{group_id}", revoke, ["DELETE"])

# -------------------------------------------------------------------------
# 路由处理函数（模块级）
# -------------------------------------------------------------------------

def catalog(ctx: Ctx = Depends(ctx_dep), request: Request = None):
    """账套与科目候选。

    前端要能选「这张卡在哪个账套、用哪个科目」，候选必须来自**那本账
    真实的科目表** —— 插件不替用户猜科目编码。

    **每个科目带上一级科目编码（``root_code``）**：前端要按「一级科目是
    1001 或 1002」筛现金科目 —— 这条规则**只有一份实现**（后端算好
    ``root_code``），前端不再自己拿编码前缀猜。
    """
    db = getattr(ctx, "db", None)
    if db is not None:
        begin_repeatable_read(db)
    _require_caps()
    books_list = _books(ctx)
    batch_years_fn = getattr(ctx, "batch_books_and_years", None)
    if batch_years_fn is not None:
        if not books_list:
            return cached_response("api_sharedcard_catalog", (int(ctx.user.id), ()), lambda: {"books": []}, request=request)
        from app.ledger.catalog import get_year_catalogs_batch

        bids = [int(b["id"]) for b in books_list]
        years_map, versions_map = batch_years_fn(bids)
        key = (
            int(ctx.user.id),
            tuple(
                (
                    int(b["id"]),
                    bool(b.get("can_write")),
                    b.get("name") or "",
                    b.get("company_name") or "",
                    years_map.get(int(b["id"])),
                    versions_map.get(int(b["id"])),
                )
                for b in books_list
            ),
        )

        def _produce_catalog():
            pairs = [(int(b["id"]), years_map[int(b["id"])]) for b in books_list]
            catalogs = get_year_catalogs_batch(ctx.db, pairs, versions=versions_map)
            books = []
            for book in books_list:
                bid = int(book["id"])
                resolved_year = years_map[bid]
                cat = catalogs.get((bid, resolved_year))
                subj_dicts = (
                    [
                        {
                            "code": s.code,
                            "name": s.name,
                            "level": s.level,
                            "is_leaf": bool(s.is_leaf),
                            "active": bool(s.active),
                        }
                        for s in cat.items_by_category_code
                    ]
                    if cat is not None
                    else []
                )
                year = resolved_year if subj_dicts else business_today().year
                roots = _subject_roots(subj_dicts)
                books.append({
                    "id": bid,
                    "name": book.get("name") or "",
                    "company_name": book.get("company_name") or "",
                    "can_write": bool(book.get("can_write")),
                    "year": year,
                    "roots": roots,
                    "subjects": [
                        {
                            "code": _text(item["code"]),
                            "name": _text(item["name"]),
                            "level": item["level"],
                            "is_leaf": True,
                            "active": True,
                            "root_code": _root_subject_code(_text(item["code"]), roots),
                        }
                        for item in subj_dicts
                        if item["is_leaf"] and item["active"]
                    ],
                })
            return {"books": books}

        return cached_response("api_sharedcard_catalog", key, _produce_catalog, request=request)

    books = []
    for book in books_list:
        year = _current_year(ctx, book["id"])
        subjects = ctx.subject_read(book["id"], year)
        roots = _subject_roots(subjects)
        books.append({
            "id": book["id"], "name": book.get("name") or "",
            "company_name": book.get("company_name") or "",
            "can_write": bool(book.get("can_write")),
            "year": year,
            "roots": roots,
            "subjects": [{"code": _text(item.get("code")), "name": _text(item.get("name")),
                          "level": item.get("level"), "is_leaf": bool(item.get("is_leaf")),
                          "active": bool(item.get("active")),
                          "root_code": _root_subject_code(_text(item.get("code")), roots)}
                         for item in subjects if item.get("is_leaf") and item.get("active")],
        })
    return {"books": books}

def _cards_snapshot(ctx: Ctx, *, review_counts: bool, statements: bool = True):
    """卡列表。

    每张卡带上：成员数、最近一份对账单的收支与待复核数。

    **每张账套表只读一遍**（读完在内存里按 card_id 分组），不是「每张卡
    × 每本账」各读一遍 —— 卡一多，读取次数就成倍涨，而插件是在**宿主进程
    内**跑的：每一次读表都是同步发生在 worker 事件循环里的，读几十次就是
    把整个宿主拖慢（宿主一卡，别的接口跟着卡）。

    ``review_counts=False`` 时**不读归属表**：工作台要的「已归属 / 待复核」
    角标对 MCP 的资金卡清单没有意义，而归属行往往比卡本身多两个数量级。

    ``statements=False`` 时**连对账单表也不读**，``summary`` 恒为空：只要卡与
    成员的调用方（MCP 全局检索按卡名/成员定位资金卡）用不上「最近一份对账单」，
    而为了挑出那一份要把每张卡的**全部**对账单行读回来。
    """
    _require_caps()
    books = _books(ctx)
    names = _book_names(books)
    cards = _cards(ctx)
    members_by_card = {}
    stmts_by_card = {}
    for row in _read_across(ctx, MEMBER_TABLE, books=books):
        members_by_card.setdefault(int(row.get("card_id") or 0), []).append(row)
    for row in (_read_across(ctx, STMT_TABLE, books=books, order_by="period_end desc",
                             sort_key=_book_only_key(books)) if statements else ()):
        stmts_by_card.setdefault(int(row.get("card_id") or 0), []).append(row)
    # 每张卡最近的一份对账单（**跨账套**按 period_end 取最大 —— 不是取
    # 第一本账的那一份）。
    latest_by_card = {}
    for card_id, rows in stmts_by_card.items():
        best = None
        for row in rows:
            if best is None or _text(row.get("period_end")) > _text(best.get("period_end")):
                best = row
        latest_by_card[card_id] = best
    # 归属行按「要查的那几份对账单」一次性读回来（in 过滤），
    # 而不是每张卡各读一遍。
    allocs_by_stmt = {}
    if review_counts:
        wanted = [int(item["id"]) for item in latest_by_card.values() if item.get("id")]
        for start in range(0, len(wanted), IN_CHUNK):
            chunk = wanted[start:start + IN_CHUNK]
            for row in _read_across(ctx, ALLOC_TABLE, books=books,
                                    where={"stmt_id": {"in": chunk}}):
                allocs_by_stmt.setdefault(int(row.get("stmt_id") or 0), []).append(row)
    out = []
    for card in cards:
        card_id = int(card["id"])
        members = members_by_card.get(card_id, [])
        latest = latest_by_card.get(card_id)
        summary = {}
        if latest is not None:
            total_rows = int(latest.get("row_count") or 0)
            summary = {
                "statement_id": latest.get("id"),
                "period_start": _text(latest.get("period_start")),
                "period_end": _text(latest.get("period_end")),
                "income_total": _money(latest.get("income_total")),
                "expense_total": _money(latest.get("expense_total")),
                "closing_balance": _money(latest.get("closing_balance")),
                "row_count": total_rows,
            }
            if review_counts:
                allocs = allocs_by_stmt.get(int(latest.get("id") or 0), [])
                assigned = {alloc["row_id"] for alloc in allocs}
                summary["assigned"] = len(assigned)
                summary["pending"] = max(0, total_rows - len(assigned))
        out.append({
            "id": card.get("id"),
            "name": _text(card.get("name")),
            "bank_name": _text(card.get("bank_name")),
            "account_no": _text(card.get("account_no")),
            "currency": _text(card.get("currency")) or "CNY",
            "cash_prefixes": _cash_prefixes(card),
            "note": _text(card.get("note")),
            "status": _text(card.get("status")) or "ACTIVE",
            "visible_to_all": bool(card.get("visible_to_all")),
            "is_owner": int(card.get("owner_user_id") or 0) == int(ctx.user.id),
            # 归属（2.4.0 起）：卡归建它的人所有。列表里只会有自己的卡，
            # 以及主人打开「所有人可见」后、拥有全部成员账套的人的卡。
            # 这一列是为了让页面能说清「这张卡归我」，以及给将来「转移
            # 归属」留一个入口 —— 现在只读。
            "owner_user_id": card.get("owner_user_id"),
            "members": [{"book_id": item["book_id"],
                         "book_name": names.get(item["book_id"], {}).get("name") or str(item["book_id"]),
                         "subject_code": _text(item.get("subject_code")),
                         "subject_name": _text(item.get("subject_name")),
                         "enabled": bool(item.get("enabled", True))}
                        for item in members],
            # 1.2.0 起没有「规则数」了 —— 这个功能整块下线。
            "summary": summary,
        })
    return {"cards": out}


def cards_for_book_with_statements(book_id: int, ctx: Ctx) -> dict[str, Any]:
    """某本账的可见共享卡及其全部对账单，卡、成员、对账单各一次批量读。

    流水对账页只需要对账单的文件名、期间与合计，不读归属行与待复核数。
    本函数与 ``list_statements`` 使用同一卡可见范围与账套权限判据，但把
    「每张卡各读一遍成员/对账单」收成固定几次查询，供请求快照内复用。
    """
    _require_caps()
    target_book_id = int(book_id)
    books = _books(ctx)
    members_by_card: dict[int, list[dict]] = defaultdict(list)
    for row in _read_across(ctx, MEMBER_TABLE, books=books):
        if int(row.get("book_id") or 0) != target_book_id:
            continue
        if not row.get("enabled", True):
            continue
        members_by_card[int(row.get("card_id") or 0)].append(row)

    cards: list[dict[str, Any]] = []
    wanted: set[int] = set()
    for card in _cards(ctx):
        card_id = int(card.get("id") or 0)
        members = members_by_card.get(card_id)
        if not members:
            continue
        wanted.add(card_id)
        cards.append({
            "id": card.get("id"),
            "name": _text(card.get("name")),
            "bank_name": _text(card.get("bank_name")),
            "account_no": _text(card.get("account_no")),
            "members": members,
        })
    statements_by_card: dict[int, list[dict[str, Any]]] = {}
    if wanted:
        for row in _read_across(
            ctx, STMT_TABLE, books=books, order_by="period_end desc",
            sort_key=_book_only_key(books),
        ):
            card_id = int(row.get("card_id") or 0)
            if card_id not in wanted:
                continue
            statements_by_card.setdefault(card_id, []).append({
                "id": row.get("id"),
                "filename": _text(row.get("filename")),
                "period_start": _text(row.get("period_start")),
                "period_end": _text(row.get("period_end")),
                "closing_balance": _money(row.get("closing_balance")) or None,
                "income_total": _money(row.get("income_total")) or None,
                "expense_total": _money(row.get("expense_total")) or None,
                "row_count": int(row.get("row_count") or 0),
            })
        for rows in statements_by_card.values():
            rows.sort(key=lambda item: _text(item.get("period_end")), reverse=True)
    return {"cards": cards, "statements": statements_by_card}


def list_cards(ctx: Ctx = Depends(ctx_dep)):
    """卡列表（工作台用：带已归属 / 待复核角标）。"""
    return _cards_snapshot(ctx, review_counts=True)


def list_cards_for_mcp(ctx: Ctx, *, statements: bool = True):
    """卡列表（MCP 用：只要卡、启用成员与「有没有对账单」）。

    MCP 的 ``list_fund_sources`` 每次会话都会调一次；它不展示待复核角标，
    所以不必读归属表（那是这个查询里最大的一组行）。``statements=False``
    连「最近一份对账单」也不要（见 ``_cards_snapshot``）。
    """
    return _cards_snapshot(ctx, review_counts=False, statements=statements)


def create_card(payload: dict, ctx: Ctx = Depends(ctx_dep)):
    """建卡。

    **卡归建它的人**（2.4.0 起）：卡表是**用户作用域**的表，宿主在写入时
    把归属盖成当前用户、读取时只给他自己的行 —— 所以建卡不再需要管理员，
    别的用户也看不见这张卡。

    从前卡住在**全局表**里，写入要管理员、读取所有人可见。那条规矩是给
    「公司层面的配置」定的，而共享卡是**某个用户自己的一笔业务**：他建了
    一张卡，挂上自己那几本账，别人不该看见也不该改。

    归属由宿主钉死，插件给不了 —— ``owner_user_id`` 不在插件能写的字段里
    （宿主盖上，写别的值会被拒）。
    """
    _require_caps()
    name = _text(payload.get("name"))
    if not name:
        _fail("请给这张卡起个名字")
    if len(name) > 120:
        _fail("卡名最多 120 字")
    prefixes = payload.get("cash_prefixes")
    if isinstance(prefixes, list):
        prefixes = ",".join(_text(item) for item in prefixes if _text(item))
    prefixes = _text(prefixes) or "1001,1002"
    card = ctx.data.insert(CARD_TABLE, {
        "name": name,
        "bank_name": _text(payload.get("bank_name"))[:64],
        "account_no": _text(payload.get("account_no"))[:64],
        "currency": (_text(payload.get("currency")) or "CNY")[:8],
        "cash_prefixes": prefixes[:64],
        "note": _text(payload.get("note")),
        "status": "ACTIVE",
    })
    ctx.audit_write("card_created")
    return {"card": card}

def card_detail(card_id: DbPathId, ctx: Ctx = Depends(ctx_dep)):
    """卡详情：卡本身 + 成员 + 最近一份对账单的状态。

    **带上这张卡能导出账面明细账的月份**（``ledger_months``）：那些月份来自
    各成员账套自己的期间表，所以**没有对账单也有** —— 界面据此给出期间选择。
    """
    _require_caps()
    books = _books(ctx)
    names = _book_names(books)
    card = _card(ctx, card_id)
    members = _members(ctx, card_id, books)
    statements = _read_across(ctx, STMT_TABLE, books=books,
                              where={"card_id": int(card_id)},
                              order_by="period_end desc",
                              sort_key=_book_only_key(books))
    statements.sort(key=lambda item: _text(item.get("period_end")), reverse=True)
    return {
        "id": card.get("id"),
        "name": _text(card.get("name")),
        "bank_name": _text(card.get("bank_name")),
        "account_no": _text(card.get("account_no")),
        "currency": _text(card.get("currency")) or "CNY",
        "cash_prefixes": _cash_prefixes(card),
        "note": _text(card.get("note")),
        "status": _text(card.get("status")) or "ACTIVE",
        "visible_to_all": bool(card.get("visible_to_all")),
        "is_owner": int(card.get("owner_user_id") or 0) == int(ctx.user.id),
        "owner_user_id": card.get("owner_user_id"),
        "ledger_months": _ledger_months(ctx, members),
        "members": [{
            "id": item.get("id"), "book_id": item["book_id"],
            "book_name": names.get(item["book_id"], {}).get("name") or str(item["book_id"]),
            "subject_code": _text(item.get("subject_code")),
            "subject_name": _text(item.get("subject_name")),
            "enabled": bool(item.get("enabled", True)),
        } for item in members],
        "statements": [{
            "id": item.get("id"), "book_id": item["book_id"],
            "book_name": names.get(item["book_id"], {}).get("name") or "",
            "filename": _text(item.get("filename")),
            "period_start": _text(item.get("period_start")),
            "period_end": _text(item.get("period_end")),
            "row_count": int(item.get("row_count") or 0),
            "income_total": _money(item.get("income_total")),
            "expense_total": _money(item.get("expense_total")),
            "closing_balance": _money(item.get("closing_balance")),
            "via_ocr": bool(item.get("via_ocr")),
            "status": _text(item.get("status")),
        } for item in statements],
    }

def update_card(card_id: DbPathId, payload: dict, ctx: Ctx = Depends(ctx_dep)):
    _require_caps()
    _lock_card(ctx, card_id)
    card = _owned_card(ctx, card_id)
    values = {}
    for key, limit in (("name", 120), ("bank_name", 64), ("account_no", 64),
                       ("currency", 8), ("cash_prefixes", 64), ("note", 1000)):
        if key in payload:
            values[key] = _text(payload.get(key))[:limit]
    if "status" in payload:
        values["status"] = _text(payload.get("status"))[:16] or "ACTIVE"
    if "visible_to_all" in payload:
        flag = payload.get("visible_to_all")
        if not isinstance(flag, bool):
            _fail("「所有人可见」只能是打开或关闭。")
        values["visible_to_all"] = flag
    if values:
        ctx.data.update(CARD_TABLE, card["id"], values)
        ctx.audit_write("card_updated")
    return {"card": _card(ctx, card_id)}

def delete_card(card_id: DbPathId, ctx: Ctx = Depends(ctx_dep)):
    """删卡。

    连同它的成员、对账单与流水行一起删 —— 留着孤儿行毫无意义，
    而它们会被别的卡列表读到。

    **只有卡的主人能删**（2.4.0 起）：卡表是用户作用域的表，宿主在删除
    时按当前用户过滤，别人的卡在这儿根本不存在（``_card`` 先挡一道）。
    从前这里要探一次管理员权限 —— 那是因为卡住在全局表里，而全局表的
    写入只放行管理员。现在不需要了：归属就是权限。
    """
    _require_caps()
    _lock_card(ctx, card_id)
    card = _owned_card(ctx, card_id)
    books = _books(ctx)
    if _recon_rows(ctx, card_id, books):
        _fail("这张卡已有核对或归属历史，请保留卡片及原始证据。", 409)
    # 读一次跨账套的，删的时候**用每一行自己的 book_id** —— 写必须点名账套，
    # 这一点插件改不掉（宿主会按那一本账再查一次写权限）。
    members = _read_across(
        ctx, MEMBER_TABLE, books=books, where={"card_id": int(card_id)})
    rules = _read_across(
        ctx, RULE_TABLE, books=books, where={"card_id": int(card_id)})
    statements = _read_across(
        ctx, STMT_TABLE, books=books, where={"card_id": int(card_id)})
    statement_ids = [int(stmt["id"]) for stmt in statements]
    allocs = _read_across(
        ctx, ALLOC_TABLE, books=books,
        where={"stmt_id": {"in": statement_ids}}) if statement_ids else []
    rows = _read_across(
        ctx, ROW_TABLE, books=books,
        where={"stmt_id": {"in": statement_ids}}) if statement_ids else []
    _delete_rows(ctx, MEMBER_TABLE, members)
    _delete_rows(ctx, RULE_TABLE, rules)
    _delete_rows(ctx, ALLOC_TABLE, allocs)
    _delete_rows(ctx, ROW_TABLE, rows)
    _delete_rows(ctx, STMT_TABLE, statements)
    for stmt in statements:
        _delete_original(ctx, stmt.get("file_path"), stmt["book_id"],
                         after_commit=True)
    ctx.data.delete(CARD_TABLE, card["id"])
    ctx.audit_write("card_deleted")
    return {"deleted": True}

def list_members(card_id: DbPathId, ctx: Ctx = Depends(ctx_dep)):
    _require_caps()
    # **卡是私有的**（2.4.0 起）：成员表是账套表，不加这一道，能访问那本
    # 账的人就能读出别人那张卡的成员与登记科目。
    _card(ctx, card_id)
    books = _books(ctx)
    names = _book_names(books)
    return {"members": [{
        "id": item.get("id"), "book_id": item["book_id"],
        "book_name": names.get(item["book_id"], {}).get("name") or str(item["book_id"]),
        "subject_code": _text(item.get("subject_code")),
        "subject_name": _text(item.get("subject_name")),
        "enabled": bool(item.get("enabled", True)),
    } for item in _members(ctx, card_id, books)]}

def create_member(card_id: DbPathId, payload: dict, ctx: Ctx = Depends(ctx_dep)):
    """加成员：这张卡在某个账套用哪个科目承载。

    科目要过四道校验（存在、属本账套、末级、启用）外加一道「属这张卡
    允许的**一级科目**」—— 拿一个 2202 应付账款来承载银行卡，余额永远
    对不上。
    """
    _require_caps()
    target_book = _db_id(payload.get("book_id"), "账套编号")
    lock_subject_code_configuration(ctx.db, target_book)
    _lock_card(ctx, card_id)
    card = _owned_card(ctx, card_id)
    books = _books(ctx)
    book_id = target_book
    book = next((item for item in books if item["id"] == book_id), None)
    if book is None:
        _fail("选中的账套不在你能访问的账套里")
    if not book.get("can_write"):
        _fail("账套「%s」是只读的，不能认领这张卡" % book.get("name"))
    _reject_retired_field(payload, "counterparty_code", "默认对方科目")
    subject = _check_cash_subject(ctx, book_id, _text(payload.get("subject_code")),
                                  _cash_prefixes(card))
    member = ctx.data.insert(MEMBER_TABLE, {
        "card_id": int(card_id),
        "subject_code": _text(subject.get("code")),
        "subject_name": _text(subject.get("name")),
        # 这一列是 1.0.0 留下的（默认对方科目），1.1.0 起不再有意义 ——
        # 保留列（不改迁移）但恒为空。
        "counterparty_code": "",
        "enabled": True,
    }, book_id=book_id)
    ctx.audit_write("member_added")
    return {"member": member}

def delete_member(card_id: DbPathId, member_id: DbPathId,
                  ctx: Ctx = Depends(ctx_dep)):
    _require_caps()
    # **卡是私有的**（2.4.0 起）：能访问那本账的人不该能拆掉别人那张卡的成员。
    _lock_card(ctx, card_id)
    _owned_card(ctx, card_id)
    books = _books(ctx)
    for item in _read_across(ctx, MEMBER_TABLE, books=books, where={"id": int(member_id)}):
        if int(item["card_id"]) != int(card_id):
            _fail("这个成员不属于这张卡。", 404)
        book_id = int(item["book_id"])
        # 组里可能**跨账套**（2.2.0 起）：这本账只要出现在任一生效组的
        # ``books`` 里，删掉成员都会让那组的分录快照失真 —— 一并挡住。
        for record in _recon_rows(ctx, card_id, books):
            if record["kind"] != "GROUP":
                continue
            if record["book_id"] == book_id:
                _fail("这本账仍有有效核对组，请先核实并撤销关联。", 409)
            payload = record.get("payload")
            if not isinstance(payload, dict):
                # 载荷损坏时无法确认这一组是否还跨到了待删成员账套，
                # 宁可保守挡住，也不能直接放行后留下失真的核对关系。
                _fail("这本账仍有有效核对组，请先核实并撤销关联。", 409)
            shares = payload.get("books")
            if shares is None:
                continue
            if not isinstance(shares, list):
                _fail("这本账仍有有效核对组，请先核实并撤销关联。", 409)
            for share in shares:
                if not isinstance(share, dict):
                    _fail("这本账仍有有效核对组，请先核实并撤销关联。", 409)
                if share.get("book_id") == book_id:
                    _fail("这本账仍有有效核对组，请先核实并撤销关联。", 409)
        ctx.data.delete(MEMBER_TABLE, item["id"], book_id=book_id)
        ctx.audit_write("member_removed")
        return {"deleted": True}
    _fail("这个成员不存在")

def rules_gone_list(card_id: DbPathId, ctx: Ctx = Depends(ctx_dep)):
    """**归属规则已经下线**（1.2.0 起）。

    整块功能去掉：页签、表单、规则接口与「按规则自动归属」都没了。每一行
    流水由**人工指定**归属 —— 插件不替用户猜把钱记到哪本账上。

    **为什么留一个接口专门说「没了」**：老页面（还没刷新的浏览器标签）会
    继续调这些接口。直接删掉路由的话它收到的是一句没有信息量的 404，
    用户只会以为插件坏了；这里明确说清「这个功能没有了，请人工指定」，
    才是同一件事的两种说法。

    下面几个函数是同一件事的**四种调用形状**（签名必须与原路由一致，
    否则宿主按 FastAPI 的规则绑定参数时会自己先炸）。
    """
    _fail(RULES_GONE, 422)

def rules_gone_write(card_id: DbPathId, payload: dict,
                     ctx: Ctx = Depends(ctx_dep)):
    _fail(RULES_GONE, 422)

def rules_gone_update(card_id: DbPathId, rule_id: DbPathId, payload: dict,
                      ctx: Ctx = Depends(ctx_dep)):
    _fail(RULES_GONE, 422)

def rules_gone_delete(card_id: DbPathId, rule_id: DbPathId,
                      ctx: Ctx = Depends(ctx_dep)):
    _fail(RULES_GONE, 422)

def list_statements(card_id: DbPathId, ctx: Ctx = Depends(ctx_dep)):
    _require_caps()
    # **卡默认私有**（2.4.0 起，主人可开「所有人可见」）：对账单表是账套表
    # —— 不加这一道，能访问那本账的人就能列出别人那张卡的对账单。
    _card(ctx, card_id)
    books = _books(ctx)
    names = _book_names(books)
    # **归属一次读完**：逐份去读是「对账单份数 × 账套数」次往返。
    alloc_index = _alloc_index(ctx, books)
    out = []
    for row in _read_across(ctx, STMT_TABLE, books=books,
                            where={"card_id": int(card_id)},
                            order_by="period_end desc",
                            sort_key=_book_only_key(books)):
        book_id = int(row["book_id"])
        allocs = alloc_index.get(int(row["id"]), [])
        assigned = {alloc["row_id"] for alloc in allocs}
        out.append({
            "id": row.get("id"), "book_id": book_id,
            "book_name": names.get(book_id, {}).get("name") or "",
                "filename": _text(row.get("filename")),
                "period_start": _text(row.get("period_start")),
                "period_end": _text(row.get("period_end")),
                "row_count": int(row.get("row_count") or 0),
                "income_total": _money(row.get("income_total")),
                "expense_total": _money(row.get("expense_total")),
                "closing_balance": _money(row.get("closing_balance")),
                "via_ocr": bool(row.get("via_ocr")),
                "via_merge": bool(row.get("via_merge")),
                "status": _text(row.get("status")),
                "assigned": len(assigned),
                "pending": max(0, int(row.get("row_count") or 0) - len(assigned)),
                "diagnosis": text_list_of(row.get("diagnosis")),
                "match_months": [_month_label(y, m) for (y, m)
                                 in _parse_months(row.get(MATCH_MONTHS_COLUMN))],
                "match_months_effective": [_month_label(y, m) for (y, m)
                                           in _match_months(row)],
                "created_at": _text(row.get("created_at")),
            })
    out.sort(key=lambda item: _text(item.get("period_end")), reverse=True)
    return {"statements": out}

def upload_statement(card_id: DbPathId, files: list[UploadFile] = File(...),
                     book_id: DbQueryId = None, column_mapping: str = None,
                     ctx: Ctx = Depends(ctx_dep)):
    """**为这张共享卡**上传它唯一的那一份对账单。

    解析交给**宿主的解析器**（``ctx.statement.parse``）—— 插件自己再写
    一份解析器，就会出现两套口径：同一份文件，两个答案，各自对上一半，
    而用户看到的是「有时候对有时候不对」。

    **``book_id`` 只是存储位置**（存在哪本账的表里），不是「替谁上传」——
    界面不再让用户选它；不传就由后端挑第一本可写的账套。
    """
    _require_caps()
    _lock_card(ctx, card_id)
    _owned_card(ctx, card_id)
    books = _books(ctx)
    # 存储位置：优先这张卡的**成员账套**（它本来就用着这张卡）。
    member_ids = [int(item["book_id"]) for item in _members(ctx, card_id, books)]
    owner = _owner_book(books, book_id, member_ids)
    mapping = _parse_mapping(column_mapping)
    payload = ctx.upload_read(files[0])
    data = payload["content"]
    if not data:
        _fail("这个文件是空的")
    result = ctx.statement.parse(data, book_id=owner["id"], column_mapping=mapping)
    # F43：parse 已经落了一份原件。后面任何一步失败（重复期间、写行失败）
    # 都要把它收回，否则 shared/ 只增不减。
    new_path = _text((result.get("file") or {}).get("relative_path"))
    if new_path:
        from app.bankstatement import storage as bs_storage

        ctx.on_rollback(lambda path=new_path: bs_storage.delete(path))
    try:
        period_start = _iso_date(result.get("period_start"))
        period_end = _iso_date(result.get("period_end"))
        existing = _find_stmt(ctx, card_id, books, period_start, period_end)
        if existing is not None:
            # **同一份对账单传第二遍：不报错，也不再收一遍。**
            # 卡上那一份、那一套流水原样返回；刚解析出来的原件收回。
            _delete_original(ctx, new_path, owner["id"])
            return {
                "statement_id": existing["id"],
                "book_id": int(existing.get("book_id") or owner["id"]),
                "rows": int(existing.get("row_count") or 0),
                "container": _text(existing.get("container")),
                "fingerprint": _text(existing.get("fingerprint")),
                "header_cells": [],
                "header_row": -1,
                "column_mapping": object_of(existing.get("column_mapping")),
                "diagnosis": text_list_of(existing.get("diagnosis")),
                # 重复上传的响应用不到这两样，给空值让老前端照常渲染。
                "via_ocr": bool(existing.get("via_ocr")),
                "via_merge": bool(existing.get("via_merge")),
                "merge_conflicts": [],
                "period_start": _text(existing.get("period_start"))[:10],
                "period_end": _text(existing.get("period_end"))[:10],
                "income_total": _money(existing.get("income_total")),
                "expense_total": _money(existing.get("expense_total")),
                "closing_balance": _money(existing.get("closing_balance")),
                "file_path": _text(existing.get("file_path")),
                "duplicate": True,
                "rows_received": len(result.get("rows") or []),
            }
        meta = result.get("meta") or {}
        stmt = ctx.data.insert(STMT_TABLE, {
            "card_id": int(card_id),
            "period_start": period_start,
            "period_end": period_end,
            "filename": _text(payload.get("filename"))[:256],
            "container": _text(result.get("container"))[:8],
            "sha256": _text((result.get("file") or {}).get("sha256"))[:64],
            "file_path": _text((result.get("file") or {}).get("relative_path"))[:512],
            "fingerprint": _text(result.get("fingerprint"))[:32],
            "column_mapping": _jsonable(result.get("column_mapping")) or {},
            "meta": _jsonable(meta),
            "diagnosis": _jsonable(result.get("diagnosis")) or [],
            "opening_balance": _decimal(meta.get("opening_balance")),
            "closing_balance": _decimal(meta.get("closing_balance")),
            "income_total": _decimal(result.get("income_total")),
            "expense_total": _decimal(result.get("expense_total")),
            "row_count": len(result.get("rows") or []),
            "via_ocr": bool(result.get("via_ocr")),
            "via_merge": bool(result.get("via_merge")),
            "status": "PARSED",
            "parse_message": "",
        }, book_id=owner["id"])
        stored = _store_rows(ctx, stmt["id"], owner["id"], result.get("rows") or [])
    except Exception:
        _delete_original(ctx, new_path, owner["id"])
        raise
    ctx.audit_write("statement_uploaded")
    return {
        "statement_id": stmt["id"], "book_id": owner["id"], "rows": stored,
        "container": _text(result.get("container")),
        "fingerprint": _text(result.get("fingerprint")),
        "header_cells": list(result.get("header_cells") or []),
        "header_row": int(result.get("header_row") or -1),
        "column_mapping": result.get("column_mapping") or {},
        "diagnosis": result.get("diagnosis") or [],
        "via_ocr": bool(result.get("via_ocr")),
        "via_merge": bool(result.get("via_merge")),
        "merge_conflicts": list(result.get("merge_conflicts") or []),
        "period_start": period_start.isoformat() if period_start else "",
        "period_end": period_end.isoformat() if period_end else "",
        "income_total": _money(result.get("income_total")),
        "expense_total": _money(result.get("expense_total")),
        "closing_balance": _money(meta.get("closing_balance")),
        "file_path": _text((result.get("file") or {}).get("relative_path")),
    }

def reparse_statement(stmt_id: DbPathId, files: list[UploadFile] = File(...),
                      column_mapping: str = None,
                      ctx: Ctx = Depends(ctx_dep)):
    """按人工指定的列映射重新解析这一份对账单。

    **原件读不回来，所以这一步要用户再传一次同一个文件** —— 宿主把原件
    留在磁盘上，但插件没有读回原字节的能力（``statement:source`` 那条
    能力还没开）。让用户再传一次，比插件读一份它存不下来的字节更诚实。

    **行按 ``seq``（第几行）对回去，归属一行都不动**：重新解析同一份
    文件，行数不变时「第几行」是稳定的锚。归属是**用户做的决定**
    （归到哪本账），一次重新解析把它冲回去，等于把
    用户的手工活白做了。

    **所以行 id 也不动**：同一个 ``seq`` 的行**就地改内容**，不删了重插
    —— 行 id 一变，归属就得跟着改指向新行，一来一回最容易串行；而且
    row 表上有 ``(book_id, stmt_id, seq)`` 唯一约束，删了重插还可能撞。

    **账上已经有凭证的行要先对回去才动手**：1.0.0 的插件会制证，那些凭证
    **真的在宿主那边存在** —— 那一行必须还是那一行，判据是宿主那套
    「日期 + 金额 + 方向」三项一致
    （``bankstatement.service._match_old_rows``）。对不上就**整次拒绝**：
    宁可不做，也不能把凭证挂到别的行上。

    **行数变了就不结转归属**：行数变了说明「第几行」这个锚本身动了
    （比如表头认错），按位置结转会把归属挂到别的行上 —— 这时宁可
    拒绝，也不要让钱记到别的账上。
    """
    _require_caps()
    books = _books(ctx)
    stmt = _owned_stmt(ctx, stmt_id, books)
    _lock_card(ctx, int(stmt["card_id"]))
    stmt = _owned_stmt(ctx, stmt_id, books)
    _protect_statement_matches(ctx, stmt, books)
    book_id = int(stmt["book_id"])
    mapping = _parse_mapping(column_mapping)
    payload_file = ctx.upload_read(files[0])
    data = payload_file["content"]
    if not data:
        _fail("这个文件是空的")
    result = ctx.statement.parse(data, book_id=book_id,
                                 column_mapping=mapping)
    # F43：parse 落了新原件；下面任何一步失败都收回它。
    new_path = _text((result.get("file") or {}).get("relative_path"))
    if new_path:
        from app.bankstatement import storage as bs_storage

        ctx.on_rollback(lambda path=new_path: bs_storage.delete(path))
    try:
        new_rows = result.get("rows") or []
        old_rows = _stmt_rows(ctx, stmt_id, books)
        allocs = _allocs(ctx, stmt_id, books)
        old_by_seq = {int(row.get("seq") or 0): row for row in old_rows}
        new_by_seq = {int(row.get("seq") or 0): row for row in new_rows}
        alloc_by_row = {int(alloc["row_id"]): alloc for alloc in allocs}

        # ── 1. 历史遗留：1.0.0 装过、那几行在账上已经有凭证 ──
        #    插件自己不再制证，但那些凭证**真的在宿主那边存在** —— 把它们
        #    对应的行改掉，账上的凭证就挂到了别的行上。所以先确认「还是那一行」，
        #    对不上就整次拒绝。
        posted = [alloc for alloc in allocs
                  if _text(alloc.get("status")) == LEGACY_VOUCHERED]
        for alloc in posted:
            old_row = next((row for row in old_rows
                            if int(row["id"]) == int(alloc["row_id"])), None)
            seq = int(old_row.get("seq") or 0) if old_row is not None else 0
            new_row = new_by_seq.get(seq)
            if old_row is None or new_row is None \
                    or _row_identity(new_row) != _row_identity(old_row):
                _fail("第 %d 行在账上已经有凭证（凭证号 %s），重新解析之后对不回去了 —— "
                      "新解析出来的行里没有同一天、同金额、同方向的那一行。"
                      "不能硬挂：挂错了等于把这笔钱的金额记到别的行上。"
                      "请把这份对账单删掉重新上传，或者先把对应的凭证删掉。"
                      % (seq, _text(alloc.get("voucher_no")) or "?"))

        # ── 2. 行数变了就别按位置结转归属 ──
        pending = [alloc for alloc in allocs
                   if _text(alloc.get("status")) != LEGACY_VOUCHERED]
        if pending and len(new_by_seq) != len(old_by_seq):
            _fail("重新解析出来的行数与原来不一样（原来 %d 行，现在 %d 行），"
                  "而这份对账单里还有 %d 行已经归属。按「第几行」结转"
                  "这些归属会把钱挂到别的行上，所以这次不结转："
                  "请把这份对账单删掉重新上传（归属要重来），"
                  "或者把列映射改对再来。"
                  % (len(old_by_seq), len(new_by_seq), len(pending)))

        # ── 3. 消失的行：有归属的不能删（删了归属就悬空了）──
        names = _book_names(books)
        for seq, old_row in sorted(old_by_seq.items()):
            if seq in new_by_seq:
                continue
            alloc = alloc_by_row.get(int(old_row["id"]))
            if alloc is not None:
                owner = names.get(int(alloc.get("book_id") or 0), {})
                _fail("第 %d 行已经归到账套「%s」，但重新解析之后它不在流水里了。"
                      "删掉这行会让那本账少一笔，留着这条归属又变成悬空 —— "
                      "这次先不动它：请把这份对账单删掉重新上传，"
                      "或者把列映射改对再来。"
                      % (seq, owner.get("name") or "?"))

        # ── 4. 同 seq 的行就地改内容（行 id 不变 → 归属不用动）──
        updates: list[dict] = []
        unchanged = 0
        for seq, new_row in sorted(new_by_seq.items()):
            old_row = old_by_seq.get(seq)
            if old_row is None:
                continue
            if _row_signature(old_row) == _row_signature(new_row):
                unchanged += 1
                continue
            updates.append({
                "id": int(old_row["id"]),
                **_row_payload(new_row),
            })
        refreshed = _update_rows(ctx, ROW_TABLE, updates, book_id=book_id)
        if refreshed != len(updates):
            _fail("重新解析期间流水行发生了变化，请刷新后重试。", 409)

        # ── 5. 新增的行：一次事务插完 ──
        # （这些 seq 在旧行里不存在，撞不上 ``(book_id, stmt_id, seq)`` 唯一约束）
        added = []
        for seq, new_row in sorted(new_by_seq.items()):
            if seq in old_by_seq:
                continue
            payload = _row_payload(new_row)
            payload["stmt_id"] = int(stmt_id)
            payload["seq"] = seq
            added.append(payload)
        if added:
            ctx.data.insert_many(ROW_TABLE, added, book_id=book_id)

        # ── 6. 消失的行：删掉（上面已经确认过它们没有归属）──
        doomed_rows = [
            old_row for seq, old_row in sorted(old_by_seq.items())
            if seq not in new_by_seq
        ]
        removed = _delete_rows(ctx, ROW_TABLE, doomed_rows)

        meta = result.get("meta") or {}
        ctx.data.update(STMT_TABLE, stmt["id"], {
            "period_start": _iso_date(result.get("period_start")),
            "period_end": _iso_date(result.get("period_end")),
            "filename": _text(payload_file.get("filename"))[:256],
            "container": _text(result.get("container"))[:8],
            "sha256": _text((result.get("file") or {}).get("sha256"))[:64],
            "fingerprint": _text(result.get("fingerprint"))[:32],
            "file_path": _text((result.get("file") or {}).get("relative_path"))[:512],
            "column_mapping": _jsonable(result.get("column_mapping")) or {},
            "meta": _jsonable(meta),
            "diagnosis": _jsonable(result.get("diagnosis")) or [],
            "opening_balance": _decimal(meta.get("opening_balance")),
            "closing_balance": _decimal(meta.get("closing_balance")),
            "income_total": _decimal(result.get("income_total")),
            "expense_total": _decimal(result.get("expense_total")),
            "row_count": len(new_by_seq),
            "via_ocr": bool(result.get("via_ocr")),
            "via_merge": bool(result.get("via_merge")),
            "parse_message": "",
        }, book_id=book_id)
    except Exception:
        _delete_original(ctx, new_path, book_id)
        raise
    # 新原件已写进台账，旧原件不再被引用。
    if _text(stmt.get("file_path")) != new_path:
        _delete_original(ctx, stmt.get("file_path"), book_id, after_commit=True)
    ctx.audit_write("statement_reparsed")
    return {"rows": len(new_by_seq), "refreshed": refreshed,
            "unchanged": unchanged, "added": len(added), "removed": removed,
            "carried": len(allocs), "frozen": len(posted),
            "diagnosis": result.get("diagnosis") or [],
            "column_mapping": result.get("column_mapping") or {},
            "period_start": _text(result.get("period_start")),
            "period_end": _text(result.get("period_end"))}

def delete_statement(stmt_id: DbPathId, ctx: Ctx = Depends(ctx_dep)):
    """删除一份对账单（连同它的流水行与归属）。

    **账上已经有凭证的不许删**：那些凭证已经在宿主那边了，删掉台账只会
    让账与流水对不上，而凭证得用户自己在账上处理。
    """
    _require_caps()
    books = _books(ctx)
    stmt = _owned_stmt(ctx, stmt_id, books)
    _lock_card(ctx, int(stmt["card_id"]))
    stmt = _owned_stmt(ctx, stmt_id, books)
    _protect_statement_matches(ctx, stmt, books)
    allocs = _allocs(ctx, stmt_id, books)
    posted = [alloc for alloc in allocs
              if _text(alloc.get("status")) == LEGACY_VOUCHERED]
    if posted:
        _fail("这份对账单有 %d 行在账上已经有凭证，删台账会让账与流水对不上。"
              "请先在账上处理掉这些凭证。" % len(posted))
    _delete_rows(ctx, ALLOC_TABLE, allocs)
    _delete_rows(ctx, ROW_TABLE, _stmt_rows(ctx, stmt_id, books))
    ctx.data.delete(STMT_TABLE, stmt["id"], book_id=stmt["book_id"])
    _delete_original(ctx, stmt.get("file_path"), stmt["book_id"],
                     after_commit=True)
    ctx.audit_write("statement_deleted")
    return {"deleted": True}

def statement_detail(stmt_id: DbPathId, ctx: Ctx = Depends(ctx_dep)):
    """一份对账单的详情：期间、合计、诊断、进度。"""
    _require_caps()
    books = _books(ctx)
    stmt = _stmt(ctx, stmt_id, books)
    allocs = _allocs(ctx, stmt_id, books)
    assigned = {alloc["row_id"] for alloc in allocs}
    names = _book_names(books)
    per_book = {}
    for alloc in allocs:
        entry = per_book.setdefault(alloc["book_id"], {
            "book_id": alloc["book_id"],
            "book_name": names.get(alloc["book_id"], {}).get("name") or str(alloc["book_id"]),
            "count": 0})
        entry["count"] += 1
    card_id = int(stmt.get("card_id") or 0)
    # **成员账套**：这张卡在哪些账套用着。
    #
    # 界面上「人工归到」那个下拉**只该列这些** —— 列全部账套，用户就会
    # 挑到一个根本不属于这张卡的账套，然后被后端一句「这张卡还没有登记在
    # 账套 X 名下」顶回来。选项本来就该是**做得成的事**。
    members = []
    for member in _members(ctx, card_id, books):
        book_id = int(member.get("book_id") or 0)
        members.append({
            "book_id": book_id,
            "book_name": names.get(book_id, {}).get("name") or str(book_id),
            "subject_code": _text(member.get("subject_code")),
            "subject_name": _text(member.get("subject_name")),
            "can_write": bool(names.get(book_id, {}).get("can_write")),
        })
    # **匹配月份范围**（1.4.0 起）：声明的、实际生效的、对账单自己的 ——
    # 三份都给，界面上才说得清「现在按哪几个月对账」。
    declared = _parse_months(stmt.get(MATCH_MONTHS_COLUMN))
    stmt_months = _stmt_months(stmt)
    effective = _match_months(stmt)
    return {
        "id": stmt.get("id"), "book_id": stmt["book_id"],
        "card_id": stmt.get("card_id"),
        "members": members,
        "match_months": [_month_label(y, m) for (y, m) in declared],
        "match_months_effective": [_month_label(y, m) for (y, m) in effective],
        "statement_months": [_month_label(y, m) for (y, m) in stmt_months],
        "match_months_customized": bool(declared),
        "filename": _text(stmt.get("filename")),
        "container": _text(stmt.get("container")),
        "period_start": _text(stmt.get("period_start")),
        "period_end": _text(stmt.get("period_end")),
        "row_count": int(stmt.get("row_count") or 0),
        "income_total": _money(stmt.get("income_total")),
        "expense_total": _money(stmt.get("expense_total")),
        "opening_balance": _money(stmt.get("opening_balance")),
        "closing_balance": _money(stmt.get("closing_balance")),
        "fingerprint": _text(stmt.get("fingerprint")),
        "column_mapping": object_of(stmt.get("column_mapping")),
        "diagnosis": text_list_of(stmt.get("diagnosis")),
        "via_ocr": bool(stmt.get("via_ocr")),
        "via_merge": bool(stmt.get("via_merge")),
        "file_path": _text(stmt.get("file_path")),
        "assigned": len(assigned),
        "prescreened": len([alloc for alloc in allocs
                            if _text(alloc.get("status")) == PRESCREENED]),
        "pending": max(0, int(stmt.get("row_count") or 0) - len(assigned)),
        "per_book": list(per_book.values()),
    }

def statement_rows(stmt_id: DbPathId, offset: DbPageOffset = 0, limit: int = 50,
                   ctx: Ctx = Depends(ctx_dep)):
    """流水行（一页），每行带上它的归属。

    归属来自 alloc 行 —— 那是**用户手工指定**的结果（1.2.0 起没有规则
    自动判定了），所以这里没有任何「命中/冲突」这类现算的结论。
    """
    _require_caps()
    books = _books(ctx)
    stmt = _stmt(ctx, stmt_id, books)
    offset = max(0, int(offset or 0))
    limit = max(1, min(int(limit or 50), 200))
    rows = ctx.data.read(ROW_TABLE, book_id=stmt["book_id"],
                         where={"stmt_id": int(stmt_id)},
                         order_by="seq", limit=limit, offset=offset)
    row_ids = [int(row["id"]) for row in rows]
    allocs = {}
    if row_ids:
        for alloc in _read_across(ctx, ALLOC_TABLE, books=books,
                                  where={"row_id": {"in": row_ids}}):
            allocs[int(alloc["row_id"])] = alloc
    names = _book_names(books)
    out = []
    for row in rows:
        alloc = allocs.get(int(row["id"]))
        out.append({
            "id": row.get("id"), "seq": int(row.get("seq") or 0),
            "tx_date": _text(row.get("tx_date")), "tx_time": _text(row.get("tx_time")),
            "direction": _text(row.get("direction")),
            "amount": _money(row.get("amount")),
            "balance": _money(row.get("balance")),
            "summary": _text(row.get("summary")),
            "purpose": _text(row.get("purpose")),
            "cp_name": _text(row.get("cp_name")),
            "cp_account": _text(row.get("cp_account")),
            "extra": object_of(row.get("extra")),
            "problems": text_list_of(row.get("problems")),
            "alloc": None if alloc is None else {
                "id": alloc.get("id"), "book_id": alloc["book_id"],
                "book_name": names.get(alloc["book_id"], {}).get("name") or str(alloc["book_id"]),
                "status": _text(alloc.get("status")),
                "reason": _text(alloc.get("reason")),
                "subject_code": _text(alloc.get("subject_code")),
                "cash_subject_code": _text(alloc.get("cash_subject_code")),
                "voucher_no": _text(alloc.get("voucher_no")),
                "error": _text(alloc.get("error")),
            },
        })
    total = ctx.data.count(ROW_TABLE, book_id=stmt["book_id"], where={"stmt_id": int(stmt_id)})
    return {"rows": out, "total": int(total or 0), "offset": offset, "limit": limit}

def allocate_gone(stmt_id: DbPathId, ctx: Ctx = Depends(ctx_dep)):
    """**「按规则自动归属」已经下线**（1.2.0 起）。

    它存在的唯一理由是「按规则判」，规则没了它就没有意义了 —— 每一行
    流水由人工指定归属。留着接口只为把这件事说清楚，而不是回一句 404。
    """
    _fail("按规则自动归属已经下线了（1.2.0 起）：每一行流水都要人工指定归属。",
          422)

def assign(stmt_id: DbPathId, payload: dict, ctx: Ctx = Depends(ctx_dep)):
    """人工指定归属。

    **一行整行归属一个账套**：不做按金额拆分。

    改归属时若那一行在账上已经有凭证，**不自动删凭证**（越权），而是
    明确告诉用户「这张凭证得先删掉」—— 账上的东西不该被插件悄悄抹掉。
    """
    _require_caps()
    books = _books(ctx)
    stmt = _owned_stmt(ctx, stmt_id, books)
    card_id = int(stmt.get("card_id"))
    _lock_card(ctx, card_id)
    stmt = _owned_stmt(ctx, stmt_id, books)
    card_id = int(stmt.get("card_id"))
    book_id = _db_id(payload.get("book_id"), "账套编号")
    members = _members(ctx, card_id, books)
    book = next((item for item in books if item["id"] == book_id), None)
    if book is None:
        _fail("选中的账套不在你能访问的账套里")
    if not book.get("can_write"):
        _fail("账套「%s」是只读的，不能把流水归给它" % book.get("name"))
    enabled_members = [
        item for item in members
        if int(item.get("book_id") or 0) == book_id
        and item.get("enabled", True)
    ]
    if not enabled_members:
        _fail("这张卡还没有登记在账套「%s」名下，先加一个成员" % book.get("name"))
    requested_code = _text(payload.get("cash_subject_code"))
    if requested_code:
        member = next((item for item in enabled_members
                       if _text(item.get("subject_code")) == requested_code), None)
        if member is None:
            _fail("所选现金科目没有登记在这张卡的账套「%s」名下"
                  % book.get("name"))
    elif len(enabled_members) == 1:
        member = enabled_members[0]
    else:
        _fail("账套「%s」在这张卡上登记了多个现金科目，请明确选择科目"
              % book.get("name"))
    row_ids = payload.get("rows")
    if not isinstance(row_ids, list) or not row_ids:
        _fail("请选择要指定归属的流水行")
    if len(row_ids) > 2000:
        _fail("一次最多指定 2000 行")
    wanted = set(_db_ids(row_ids, "流水行编号"))
    if any(r["kind"] == "CLAIM" and r.get("bank_row_id") in wanted for r in _recon_rows(ctx, stmt["card_id"], books)):
        _fail("所选交易已有核对关系，请先在工作台撤销。", 409)
    cash_code = _text(member.get("subject_code"))
    reason = _text(payload.get("reason")) or "人工指定"
    existing = {}
    for alloc in _allocs(ctx, int(stmt_id), books):
        existing[int(alloc["row_id"])] = alloc
    rows = {int(row["id"]): row for row in _stmt_rows(ctx, int(stmt_id), books)}
    blocked = []
    to_insert = []
    for row_id in wanted:
        row = rows.get(row_id)
        if row is None:
            continue
        old = existing.get(row_id)
        if old is not None and _text(old.get("status")) == LEGACY_VOUCHERED:
            blocked.append({"row_id": row_id, "seq": int(row.get("seq") or 0),
                            "voucher_no": _text(old.get("voucher_no"))})
            continue
        to_insert.append(row)
    if blocked:
        _fail("有 %d 行在账上已经有凭证，改归属要先把这些凭证删掉：%s"
              % (len(blocked), "、".join("第 %d 行（凭证号 %s）"
                                    % (item["seq"], item["voucher_no"] or "?")
                                    for item in blocked[:10])))
    replaced = [
        alloc for row_id, alloc in existing.items()
        if row_id in wanted and _text(alloc.get("status")) != LEGACY_VOUCHERED
    ]
    _delete_rows(ctx, ALLOC_TABLE, replaced)
    values = []
    for row in to_insert:
        values.append({
            "card_id": card_id,
            "stmt_id": int(stmt_id),
            "row_id": int(row["id"]),
            "seq": int(row.get("seq") or 0),
            "status": ALLOCATED,
            "reason": reason[:400],
            "rule_id": None,
            "cash_subject_code": cash_code,
            # 对方科目：1.0.0 留下的列，1.1.0 起插件不制证，恒为空。
            "subject_code": "",
            "voucher_id": None,
            "voucher_no": "",
            "error": "",
        })
    if values:
        ctx.data.insert_many(ALLOC_TABLE, values, book_id=book_id)
    ctx.audit_write("rows_assigned")
    return {"assigned": len(values), "book_id": book_id}

def _prescreen_candidates(ctx, stmt, books, members, rows):
    """每一行流水在**各成员账套**的账上找到的同额分录。

    返回 ``{行 id: [候选...]}``。候选里带凭证号、凭证日期、日期差，以及
    它算不算「主窗口内」（主窗口内 = 宿主那条线判的「已入账」）。

    **为什么要问每一本成员账套**：归属要回答的是「记在哪本账上」，而证据
    在各本账自己的账上 —— 一笔 2,829.58 的收款如果已经记在某本账的银行
    存款上，那它就是那本账的。

    **只问成员账套**：不是这张卡的账，钱记在那本账上与这张卡无关；把
    无关账套的同额分录拉进来，只会让「两本账都像」这种待复核情形凭空
    多出一堆。

    **只问可写的账套**：归属要落到那本账的表里，只读的账套接不住归属
    （人工指定时也是这么挡的）。
    """
    names = _book_names(books)
    codes_by_book = {}
    for member in members:
        if not member.get("enabled", True):
            continue
        book_id = int(member.get("book_id") or 0)
        code = _text(member.get("subject_code"))
        if not code:
            continue
        codes_by_book.setdefault(book_id, [])
        if code not in codes_by_book[book_id]:
            codes_by_book[book_id].append(code)

    payload = [{"id": int(row["id"]),
                "seq": int(row.get("seq") or 0),
                "tx_date": _text(row.get("tx_date")),
                "amount": _money(row.get("amount")),
                "direction": _text(row.get("direction"))} for row in rows]

    # **匹配窗口**：扫哪一段账、几天之内算「同一笔」。
    #
    # 没声明匹配月份时是老口径（流水行日期 ± 30 天、窗口 7/30 天）；
    # 声明了就是「只扫那几个月，窗口按两个区间最远的一对放大」。
    months = _match_months(stmt)
    stmt_months = _stmt_months(stmt)
    date_from, date_to, primary_days, review_days = _match_window(months, stmt_months)
    window_applied = date_from is not None

    candidates = {}
    for book_id, codes in codes_by_book.items():
        book = next((item for item in books if item["id"] == book_id), None)
        if book is None:
            continue
        # **只读的账套也要问**：它账上的分录同样是**证据**。
        #
        # 曾经这里把只读的账套整本跳过（问都不问），后果是：一笔金额在
        # 只读书与可写账上各有一笔时，只读书那份证据被藏起来 → 可写账成了
        # **唯一**的强候选 → 那一行被静悄悄地归到了可写账 —— 而它真正的
        # 来处是只读书。那正是「初筛不猜错」这条主线要避免的事。
        #
        # 现在：证据照常收，只是**归属落不到只读账套那儿** —— 那一条会进
        # 待复核，由人定。
        can_write = bool(book.get("can_write"))
        matched, applied = _entry_match(ctx, book_id, codes, payload,
                                        date_from, date_to, primary_days, review_days)
        window_applied = window_applied and applied
        for pair in (matched or {}).get("pairs") or []:
            candidates.setdefault(int(pair["row_id"]), []).append({
                "book_id": book_id,
                "book_name": names.get(book_id, {}).get("name") or str(book_id),
                "can_write": can_write,
                "voucher_no": _text(pair.get("voucher_no")),
                "voucher_date": _text(pair.get("voucher_date")),
                "amount": _money(pair.get("amount")),
                "subject_code": _text(pair.get("subject_code")),
                "days_diff": int(pair.get("days_diff") or 0),
                "in_primary": bool(pair.get("in_primary")),
            })
    for items in candidates.values():
        items.sort(key=lambda item: (not item["in_primary"], item["days_diff"],
                                     item["book_id"], item["voucher_no"]))
    return candidates, months, window_applied

def prescreen(stmt_id: DbPathId, ctx: Ctx = Depends(ctx_dep)):
    """**按金额初筛归属**：拿账上已经记过的钱去认领这些流水行。

    **为什么这件事做得成**：归属要回答的是「这一行记在哪本账上」，而唯一
    能回答的证据在**账上已经记过的分录**里 —— 一笔 2,829.58 的收款如果
    已经记在某本账的银行存款上，它就是那本账的。插件自己读不到宿主业务
    表，所以由宿主那把尺子来配对（``ctx.entry_match`` 内部就是宿主流水
    对账那条线用的 ``app.bankstatement.allocate`` —— 金额相等 + 现金侧
    方向对应 + 日期窗口 + 一对一分配）。

    **三档结果**（与宿主那条线同一套判据）：

    * **命中**（日期差在主窗口内，且只有一本账像）→ **自动归属**；
    * **待复核**（两本账都像，或金额对得上但日期差超了主窗口）→ 报给
      用户，**不替他定**；
    * **没配上**（账上根本没有这笔钱）→ 留在队列里由人工指定。

    **为什么「命中」可以直接落库**：这不是猜，证据是账本身。那笔钱已经
    记在那本账上，把它归到那本账，「该记的」与「账上的」正好抵掉，核对
    结论才是真的。**猜错的后果也不隐蔽**：归错账套会让**那本账**多出一笔
    「少记」，用户一眼看得见 —— 它不会变成一笔看不见的错账。

    **只动还没归属的行**：人工指定过的归属不被初筛覆盖。重新跑一次初筛
    是安全的（幂等）：已归属的行不再参与，已归属的行占着的账上分录
    也不会被别的行抢走（一对一是在**全部行**上算的）。
    """
    _require_caps()
    if "entry_match" in _SOFT_MISSING:
        _fail("宿主还没有提供「按金额初筛」的能力（%s），请升级宿主后再用。"
              % "、".join(_SOFT_MISSING), 503)
    books = _books(ctx)
    stmt = _owned_stmt(ctx, stmt_id, books)
    card_id = int(stmt.get("card_id"))
    _lock_card(ctx, card_id)
    stmt = _owned_stmt(ctx, stmt_id, books)
    card_id = int(stmt.get("card_id"))
    members = _members(ctx, card_id, books)
    allocs = _allocs(ctx, stmt_id, books)
    assigned = {int(alloc["row_id"]) for alloc in allocs}
    rows = _stmt_rows(ctx, stmt_id, books)
    pending = [row for row in rows if int(row["id"]) not in assigned]
    if not pending:
        return {"assigned": 0, "review": 0, "unmatched": 0,
                "review_rows": [], "note": "这份对账单没有待归属的流水行。"}

    candidates, months, window_applied = _prescreen_candidates(ctx, stmt, books, members, rows)

    hits = []
    review = []
    unmatched = 0
    cross_month = 0
    for row in pending:
        row_id = int(row["id"])
        items = candidates.get(row_id) or []
        strong = [item for item in items if item["in_primary"]]
        if strong:
            hit_books = {item["book_id"] for item in strong}
            if len(hit_books) == 1:
                best = strong[0]
                if best.get("can_write"):
                    hits.append((row, best))
                    # **跨月对上的**：凭证日期与流水日期不在同一个月。
                    #
                    # 这一档只有用户**明确指定了匹配月份范围**时才可能出现
                    # （没指定时窗口还是宿主那把尺子的 7/30 天，跨月压根
                    # 够不着）。用户既然点了「这份 9 月的对账单去对 8 月的
                    # 账」，跨月就是**他说的** —— 所以这些行可以自动归属，
                    # 但**必须报个数给他看**：同额同向的候选在 ±60 天有
                    # 4 条（宿主自己量过），多看一眼比事后发现错账便宜。
                    if _cross_month(row, best):
                        cross_month += 1
                    continue
                # **唯一像的那本账是只读的**：归属落不进去（只读书套的表
                # 不接归属），所以**不自动归属** —— 报出来让人定。
                # 悄悄归到别的账去才是「初筛猜错」的那种错。
                review.append({
                    "row_id": row_id, "seq": int(row.get("seq") or 0),
                    "tx_date": _text(row.get("tx_date")),
                    "amount": _money(row.get("amount")),
                    "direction": _text(row.get("direction")),
                    "why": "唯一像的那本账是只读的 —— 归属落不进去，得你来定",
                    "candidates": items,
                })
                continue
            review.append({
                "row_id": row_id, "seq": int(row.get("seq") or 0),
                "tx_date": _text(row.get("tx_date")),
                "amount": _money(row.get("amount")),
                "direction": _text(row.get("direction")),
                "why": "这几本账上都有同额的记录，得你来定是哪一本",
                "candidates": items,
            })
            continue
        if items:
            review.append({
                "row_id": row_id, "seq": int(row.get("seq") or 0),
                "tx_date": _text(row.get("tx_date")),
                "amount": _money(row.get("amount")),
                "direction": _text(row.get("direction")),
                "why": "金额对得上，但日期差超过 7 天",
                "candidates": items,
            })
            continue
        unmatched += 1

    values_by_book = {}
    for row, best in hits:
        member = _member_for(members, best["book_id"])
        registered_codes = {
            _text(item.get("subject_code")) for item in members
            if int(item.get("book_id") or 0) == int(best["book_id"])
            and item.get("enabled", True)
        }
        matched_code = _text(best.get("subject_code"))
        cash_code = matched_code if matched_code in registered_codes else (
            _text(member.get("subject_code")) if member else "")
        reason = "按账上同额分录初筛（凭证 %s，日期差 %d 天）" % (
            best["voucher_no"] or "?", best["days_diff"])
        values_by_book.setdefault(best["book_id"], []).append({
            "card_id": card_id,
            "stmt_id": int(stmt_id),
            "row_id": int(row["id"]),
            "seq": int(row.get("seq") or 0),
            "status": PRESCREENED,
            "reason": reason[:400],
            "rule_id": None,
            "cash_subject_code": cash_code,
            "subject_code": "",
            "voucher_id": None,
            "voucher_no": "",
            "error": "",
        })
    for book_id, values in values_by_book.items():
        ctx.data.insert_many(ALLOC_TABLE, values, book_id=book_id)
    if values_by_book:
        ctx.audit_write("rows_prescreened")
    note = ""
    if not window_applied:
        note = ("宿主还没支持「按匹配月份范围找账」，这一趟用的是老口径"
                "（流水日期前后各 30 天）—— 升级宿主后这个设置才会生效。")
    return {
        "assigned": len(hits),
        "review": len(review),
        "unmatched": unmatched,
        "review_rows": review,
        "cross_month": cross_month,
        "months": [_month_label(year, month) for (year, month) in months],
        "window_applied": window_applied,
        "note": note,
    }

def prescreen_undo(stmt_id: DbPathId, ctx: Ctx = Depends(ctx_dep)):
    """**撤销这份对账单上的初筛归属**（人工指定的不动）。

    **为什么需要**：初筛是机器按证据认领的，认错了用户要有退路 —— 而且
    是**一键**退路，不是让用户把几十行一行行改回去。只撤初筛（状态是
    ``PRESCREENED``）的行，人工指定过的归属原样保留。
    """
    _require_caps()
    books = _books(ctx)
    stmt = _owned_stmt(ctx, stmt_id, books)
    _lock_card(ctx, int(stmt["card_id"]))
    stmt = _owned_stmt(ctx, stmt_id, books)
    allocs = _allocs(ctx, stmt_id, books)
    doomed = [
        alloc for alloc in allocs
        if _text(alloc.get("status")) == PRESCREENED
    ]
    removed = _delete_rows(ctx, ALLOC_TABLE, doomed)
    if removed:
        ctx.audit_write("prescreen_undone")
    return {"removed": removed}

def update_match_months(stmt_id: DbPathId, payload: dict,
                        ctx: Ctx = Depends(ctx_dep)):
    """**改这份对账单的匹配月份范围**。

    「9 月的对账单去对 8 月的账」—— 流水日期是**银行记账日**，记账日期是
    **实际发生日**，两者差一个月是常事（8 月的费用 9 月初才从卡上扣）。
    插件给候选、宿主那把尺子配对，**范围只是告诉它们该扫哪一段**。

    **不给月份就是回到默认**（跟着这份对账单自己的月份走）—— 声明是
    **加法**，不是必填项。

    **月份写错要当场说清**（``2026-08`` / ``2026年8月`` 都认），别把一份
    对账单改成「按一个不存在的月份对账」—— 那会让初筛一根候选都找不到，
    而用户会以为「账上真没记」。
    """
    _require_caps()
    books = _books(ctx)
    stmt = _owned_stmt(ctx, stmt_id, books)
    _lock_card(ctx, int(stmt["card_id"]))
    stmt = _owned_stmt(ctx, stmt_id, books)
    raw = payload.get("months")
    if raw is None:
        raw = []
    if not isinstance(raw, (list, tuple)):
        _fail("月份清单格式不对 —— 传一个数组，每个元素写成 2026-08。")
    months = []
    for item in raw:
        label = _text(item)
        parsed = _parse_months(label)
        if not parsed:
            _fail("月份「%s」看不出来 —— 要写成 2026-08 这样。" % label)
        for one in parsed:
            if one not in months:
                months.append(one)
    months.sort()
    ctx.data.update(STMT_TABLE, stmt["id"], {
        MATCH_MONTHS_COLUMN: ",".join(_month_label(y, m) for (y, m) in months),
    }, book_id=stmt["book_id"])
    ctx.audit_write("statement_match_months_updated")
    stmt_months = _stmt_months(stmt)
    effective = months if months else stmt_months
    return {
        "match_months": [_month_label(y, m) for (y, m) in months],
        "match_months_effective": [_month_label(y, m) for (y, m) in effective],
        "statement_months": [_month_label(y, m) for (y, m) in stmt_months],
        "match_months_customized": bool(months),
    }

def export_statement(stmt_id: DbPathId, ctx: Ctx = Depends(ctx_dep)):
    """导出这份对账单的流水行（Excel），供人工复核后**向出纳询问**。

    **导出的是「问事的表」，不是「存档的表」**：每一行都带上现在的归属、
    归属依据、初筛候选，另外留两列**空的**（「待出纳确认」「备注」）——
    出纳填完发回来，就是一份答复。

    **金额列给数字，不给字符串**：出纳要拿它求和；给文本他就得先改格式。
    """
    _require_caps()
    if "export_xlsx" in _SOFT_MISSING:
        _fail("宿主还没有提供「导出 Excel」的能力（%s），请升级宿主后再用。"
              % "、".join(_SOFT_MISSING), 503)
    books = _books(ctx)
    stmt = _stmt(ctx, stmt_id, books)
    card_id = int(stmt.get("card_id"))
    members = _members(ctx, card_id, books)
    names = _book_names(books)
    allocs = _allocs(ctx, stmt_id, books)
    alloc_by_row = {int(alloc["row_id"]): alloc for alloc in allocs}
    rows = _stmt_rows(ctx, stmt_id, books)

    candidates = {}
    if "entry_match" not in _SOFT_MISSING:
        candidates = _prescreen_candidates(ctx, stmt, books, members, rows)[0]

    direction_label = {"IN": "收入", "OUT": "支出"}
    out_rows = []
    for row in rows:
        row_id = int(row["id"])
        alloc = alloc_by_row.get(row_id)
        book_name = ""
        reason = ""
        if alloc is not None:
            book_name = names.get(int(alloc.get("book_id") or 0), {}).get("name") \
                or str(alloc.get("book_id"))
            reason = _text(alloc.get("reason"))
        hints = candidates.get(row_id) or []
        hint = "；".join([
            "%s（凭证 %s，差 %d 天）" % (item["book_name"], item["voucher_no"] or "?",
                                      item["days_diff"])
            for item in hints]) if not alloc else ""
        amount = _decimal(row.get("amount"))
        out_rows.append({
            "seq": int(row.get("seq") or 0),
            "tx_date": _text(row.get("tx_date")),
            "direction": direction_label.get(_text(row.get("direction")),
                                            _text(row.get("direction"))),
            "amount": _money(amount) if amount is not None else "",
            "cp_name": _text(row.get("cp_name")),
            "cp_account": _text(row.get("cp_account")),
            "summary": _text(row.get("summary")),
            "purpose": _text(row.get("purpose")),
            "book_name": book_name,
            "reason": reason,
            "hint": hint,
            "to_confirm": "",
            "note": "",
        })

    columns = [
        {"key": "seq", "title": "行号", "width": 6},
        {"key": "tx_date", "title": "日期", "width": 12},
        {"key": "direction", "title": "方向", "width": 8},
        {"key": "amount", "title": "金额", "width": 14, "numeric": True},
        {"key": "cp_name", "title": "对方户名", "width": 22},
        {"key": "cp_account", "title": "对方账号", "width": 22},
        {"key": "summary", "title": "摘要", "width": 20},
        {"key": "purpose", "title": "用途", "width": 18},
        {"key": "book_name", "title": "归属账套", "width": 26},
        {"key": "reason", "title": "归属依据", "width": 30},
        {"key": "hint", "title": "初筛候选（疑似）", "width": 30},
        {"key": "to_confirm", "title": "待出纳确认", "width": 20},
        {"key": "note", "title": "备注", "width": 20},
    ]
    card_name = _text((_card(ctx, card_id) or {}).get("name")) or "共享卡"
    filename = "%s_%s_%s.xlsx" % (card_name,
                                  _text(stmt.get("period_start")),
                                  _text(stmt.get("period_end")))
    for bad in '\\/:*?"<>|':
        filename = filename.replace(bad, "_")
    return ctx.export_xlsx(filename, columns, out_rows, sheet_name="流水明细")

def export_ledger(card_id: DbPathId, stmt_id: DbQueryId = None, months: str = None,
                  ctx: Ctx = Depends(ctx_dep)):
    """导出**共享卡在账面上的明细账**（Excel）。

    **导的是账上那一本**：各成员账套那张现金科目的明细账 —— 但**只导逐笔**
    （凭证号 / 日期 / 摘要 / 借方 / 贷方 / 余额），期初、本月合计、累计那些
    **汇总行不导**。

    **列就这九列**：账套、期间、日期、凭证号、摘要、借方、贷方、方向、余额。
    导出件是给**人拿着对账单一行一行核**用的 —— 列一多，核的人要先在
    十几列里找「哪几列是要的」，反而更容易看漏；余额是按用户 2026-11-08
    的要求补的（**这张卡**的余额，不是某一本账上科目的余额）。方向是
    明细账的通用读法（借 / 贷 / 平），放在余额前一列 —— 余额正好落在
    I 列。

    **行序按时间，同一天再按账套**（用户 2026-11-08 定口径）：以前外层
    循环是账套，导出来一本账一段，日期是跳的。现在按凭证日期排，同一天
    再按用户账套列表的次序 —— 拿着对账单逐行核，日期是一路向前的。

    **余额是整张卡的滚动余额**：各成员账套登记科目的期初合计，加上此前
    每一笔的借贷发生额（按上面的行序滚）。它**不是**某一本账上那个科目
    的余额。任何一本账的明细账取不全，余额就不成立 —— 这时余额列留空并
    在说明里讲清楚，不拿缺一本账的数充数。

    **借贷两列都要**：卡片收进来的钱记借方、付出去的记贷方 —— 只留一列，
    支出那一侧就只剩一句摘要、**金额没了**，核账时看不出差多少。

    **取数走宿主那本明细账**（``ctx.detail_ledger_read``），不是插件自己
    拼的：屏幕上的明细账与这份文件必须是**同一本账**。

    **每行都带账套**：这张卡横跨多本账，导出件里没有账套就分不清哪几行
    是哪本账的。

    **月份**：默认取这张卡最新一份对账单的匹配月份范围（也就是用户刚
    认定的那几个月）；也可以用 ``months=2026-08,2026-09`` 指定。

    **指定了月份就不需要对账单**：账面明细账取的是**账上那一本**，与银行
    原件无关 —— 一张**没有上传过对账单**的卡，只要登记了成员账套与科目，
    照样能导出账面明细账。
    """
    _require_caps()
    if "export_xlsx" in _SOFT_MISSING:
        _fail("宿主还没有提供「导出 Excel」的能力（%s），请升级宿主后再用。"
              % "、".join(_SOFT_MISSING), 503)
    if "detail_ledger_read" in _SOFT_MISSING:
        _fail("宿主还没有提供「读明细账」的能力（%s），请升级宿主后再用。"
              % "、".join(_SOFT_MISSING), 503)
    books = _books(ctx)
    card = _card(ctx, card_id)
    # **停用的成员不导**：工作台那边也只算启用的成员（口径只有一份），
    # 两边不一致会让「页面上没登记的科目」出现在导出件里。
    members = [m for m in _members(ctx, card_id, books) if m.get("enabled", True)]
    names = _book_names(books)
    if not members:
        _fail("这张卡还没有登记成员账套 —— 先在「成员账套」里登记账套与科目。")

    # ── 这张卡的对账单：月份范围的来处 ──
    statements = _read_across(ctx, STMT_TABLE, books=books,
                              where={"card_id": int(card_id)})
    stmt = None
    if stmt_id:
        stmt = next((item for item in statements
                      if int(item["id"]) == int(stmt_id)), None)
        if stmt is None:
            _fail("这份对账单不属于这张卡")
    elif statements:
        stmt = sorted(statements,
                      key=lambda item: _text(item.get("period_end")))[-1]

    selected = _parse_months(months)
    if not selected and stmt is not None:
        selected = _match_months(stmt)
    if not selected:
        _fail("没定月份 —— 请选一个期间区间，或用 months=2026-08 这样的参数指定。")

    months_effective = selected

    out_rows = []
    entries = []
    running = {}
    started = {}
    balance_known = True
    rank = _book_rank(books)
    notes = []
    last_selected = max(y * 12 + m for (y, m) in months_effective)
    for member_index, member in enumerate(members):
        book_id = int(member.get("book_id") or 0)
        code = _text(member.get("subject_code"))
        book = next((item for item in books if item["id"] == book_id), None)
        if book is None or not code:
            continue
        book_name = names.get(book_id, {}).get("name") or str(book_id)
        periods = ctx.period_list(book_id)
        picked = []
        missing = []
        for (m_year, m_month) in months_effective:
            period = _period_for(periods, m_year, m_month)
            if period is None:
                missing.append(_month_label(m_year, m_month))
                continue
            picked.append(period)
        if missing:
            notes.append("账套「%s」没有 %s 这几个会计期间（已跳过）"
                         % (book_name, "、".join(missing)))
        if not picked:
            # 账套在本次区间**之后**才启用：这一段里它还没有余额，算 0；
            # 其它「缺期」都可能藏着一笔余额 —— 余额列不填，别猜。
            first_period = min(periods, key=lambda item: int(item.get("ord") or 0)) \
                if periods else None
            if (first_period is None
                    or int(first_period.get("year") or 0) * 12
                    + int(first_period.get("month") or 0) <= last_selected):
                balance_known = False
            continue
        first = min(picked, key=lambda item: int(item.get("ord") or 0))
        last = max(picked, key=lambda item: int(item.get("ord") or 0))
        ledger = ctx.detail_ledger_read(book_id, [code], int(first["id"]),
                                        int(last["id"]), include_unposted=True)
        opening = None
        for item in (ledger or {}).get("subjects") or []:
            if not item.get("ok"):
                notes.append("账套「%s」的科目 %s：%s"
                             % (book_name, code, _text(item.get("error"))))
                balance_known = False
                continue
            rows = item.get("rows") or []
            # 第一行是**这个登记科目（连下级）的期初** —— 卡级余额从这里起滚。
            if opening is None:
                opening_row = next((row for row in rows
                                    if _text(row.get("kind")) == "OPENING"), None)
                if opening_row is not None:
                    opening = _signed_balance(opening_row)
            for line in rows:
                kind = _text(line.get("kind"))
                # **只导逐笔**：期初、本月合计、累计都是**汇总行** ——
                # 混在逐笔里，核账的人分不清哪一行是「真的一笔」，
                # 汇总行的借方加起来还会跟逐笔对不上。
                if kind != "ENTRY":
                    continue
                debit = _decimal(line.get("debit"))
                credit = _decimal(line.get("credit"))
                entries.append({
                    "book_id": book_id,
                    "book_name": book_name,
                    "period": _text(line.get("period")),
                    "voucher_date": _text(line.get("voucher_date")),
                    "voucher_no": _text(line.get("voucher_no")),
                    "summary": _text(line.get("summary")),
                    "debit": debit,
                    "credit": credit,
                    "movement": (debit or Decimal("0")) - (credit or Decimal("0")),
                })
        if opening is None:
            balance_known = False
        else:
            running[member_index] = opening
            # 这本账从**哪一期**起有余额：它在这之前还没启用，卡级余额
            # 不能把它的期初算进更早的那些行（2.5.0 的「账套期初接入」）。
            started[member_index] = (int(first.get("year") or 0) * 12
                                     + int(first.get("month") or 0))

    if not entries:
        _fail("这几本账上取不到逐笔明细 —— 也许这几个月的现金科目上一笔都没有。")

    # **时间优先，同一天再按账套**；同一账套同一天内保持明细账自己的
    # 逐笔顺序（列表排序是稳定的）。
    entries.sort(key=lambda item: (item["voucher_date"],
                                   rank.get(int(item["book_id"]), len(rank))))
    movements = Decimal("0")
    for entry in entries:
        if balance_known:
            movements += entry["movement"]
            entry_month = (int(entry["period"][:4]) * 12 + int(entry["period"][5:])
                           if len(entry["period"]) >= 7 else last_selected + 1)
            opening_total = sum((opening for index, opening in running.items()
                                 if started[index] <= entry_month), Decimal("0"))
            total = opening_total + movements
            if total > 0:
                side, amount = "借", total
            elif total < 0:
                side, amount = "贷", -total
            else:
                side, amount = "平", Decimal("0")
            entry["direction"] = side
            entry["balance"] = _money(amount)
        else:
            entry["direction"] = ""
            entry["balance"] = ""
        out_rows.append({
            "book_name": entry["book_name"],
            "period": entry["period"],
            "voucher_date": entry["voucher_date"],
            "voucher_no": entry["voucher_no"],
            "summary": entry["summary"],
            "debit": _money(entry["debit"]) if entry["debit"] is not None else "",
            "credit": _money(entry["credit"]) if entry["credit"] is not None else "",
            "direction": entry["direction"],
            "balance": entry["balance"],
        })
    if not balance_known:
        notes.append("余额列留空：这张卡的余额要把每本账的明细账合起来算，"
                     "有一本取不全就不成立 —— 不拿缺一本账的数充数。")

    columns = [
        {"key": "book_name", "title": "账套", "width": 24},
        {"key": "period", "title": "期间", "width": 10},
        {"key": "voucher_date", "title": "日期", "width": 12},
        {"key": "voucher_no", "title": "凭证号", "width": 14},
        {"key": "summary", "title": "摘要", "width": 26},
        {"key": "debit", "title": "借方", "width": 14, "numeric": True},
        {"key": "credit", "title": "贷方", "width": 14, "numeric": True},
        {"key": "direction", "title": "方向", "width": 8},
        {"key": "balance", "title": "余额", "width": 14, "numeric": True},
    ]
    card_name = _text((card or {}).get("name")) or "共享卡"
    label = "、".join(_month_label(y, m) for (y, m) in months_effective)
    filename = "%s_账面明细账_%s.xlsx" % (card_name, label)
    for bad in '\\/:*?"<>|':
        filename = filename.replace(bad, "_")
    result = ctx.export_xlsx(filename, columns, out_rows, sheet_name="账面明细账")
    if notes:
        # **有话要说就说在文件名旁边**：界面上另有一行放这些说明。
        result = dict(result) if isinstance(result, dict) else result
        result["notes"] = notes
    return result

def export_flow(card_id: DbPathId, months: str = None,
                ctx: Ctx = Depends(ctx_dep)):
    """导出这张卡在指定月份内的**连续银行资金线**（Excel）。

    对账单文件会带上月初的重叠行；这里不按文件切开，也不把原始行直出，
    而是复用工作台那条连续资金线：同一交易的多份来源合并成一笔，按银行
    时间排列，金额与交易后余额保留原值。工作簿由**流水对账页同一个生成器**
    落盘：收入 / 支出分列，标题、说明、列宽和余额断行标红都一致，收件人
    不必拿两份导出件对着找差异。

    ``months`` 用逗号分隔（``2026-08,2026-09``）；不传就是整条已导入
    资金线。界面弹窗总会传选定期间。
    """
    _require_caps()
    if "export_xlsx" in _SOFT_MISSING:
        _fail("宿主还没有提供「导出 Excel」的能力（%s），请升级宿主后再用。"
              % "、".join(_SOFT_MISSING), 503)
    books = _books(ctx)
    card = _card(ctx, card_id)
    if card is None:
        _fail("这张共享卡不存在。", 404)
    statements = _read_across(ctx, STMT_TABLE, books=books,
                              where={"card_id": int(card_id)})
    rows = _stmt_rows_many(ctx, statements, books) if statements else []
    if not rows:
        _fail("这张卡还没有银行流水可导出。")
    allocations = _read_across(ctx, ALLOC_TABLE, books=books,
                               where={"card_id": int(card_id)})
    members = _members(ctx, card_id, books)

    # 导出与工作台共用同一条去重、排序和余额承接口径，避免两处各算一套。
    model = build_model(_jsonable({
        "cards": [card], "books": books, "members": members,
        "statements": statements, "rows": rows, "allocations": allocations,
        "entries": [],
    }), int(card_id))

    selected = _parse_months(months)
    if _text(months) and not selected:
        _fail("期间格式不对 —— 用 2026-08,2026-09 这样的月份。")
    wanted = {_month_label(year, month) for (year, month) in selected} if selected else None

    transactions = []
    income_cents = 0
    expense_cents = 0
    opening = None
    for tx in model.get("transactions") or []:
        period = _text(tx.get("tx_date"))[:7]
        if wanted is not None and period not in wanted:
            continue
        if not transactions:
            opening = tx.get("before_cents")
        amount_cents = tx.get("amount_cents")
        if amount_cents is not None and _text(tx.get("direction")) == "IN":
            income_cents += int(amount_cents)
        elif amount_cents is not None and _text(tx.get("direction")) == "OUT":
            expense_cents += int(amount_cents)
        transactions.append({
            "tx_date": _text(tx.get("tx_date")),
            "tx_time": _text(tx.get("tx_time")),
            "direction": _text(tx.get("direction")),
            "amount": tx.get("amount"),
            "balance": tx.get("balance"),
            "counterparty_name": _text(tx.get("counterparty")),
            "counterparty_account": _text(tx.get("cp_account")),
            "summary": _text(tx.get("summary")),
            "purpose": _text(tx.get("purpose")),
        })

    if not transactions:
        _fail("选定的期间没有银行流水 —— 请调整起止期间。")

    card_name = _text(card.get("name")) or "共享卡"
    last = transactions[-1]
    span = "%s-%s" % (
        transactions[0]["tx_date"].replace("-", ""),
        last["tx_date"].replace("-", ""),
    )
    filename = "-".join([
        card_name,
        _text(card.get("bank_name")) or "银行账户",
        span,
    ]) + ".xlsx"
    for bad in '\\/:*?"<>|':
        filename = filename.replace(bad, "_")
    account_no = _text(card.get("account_no"))
    line = {
        "account_code": account_no,
        "account_name": card_name,
        "bank_name": _text(card.get("bank_name")),
        "bank_account_no": account_no,
        "transactions": transactions,
        "summary": {
            "opening_balance": money(opening) if opening is not None else None,
            "income_total": money(income_cents),
            "expense_total": money(expense_cents),
            "closing_balance": last.get("balance"),
        },
    }
    try:
        return ctx.export_xlsx(filename, [], [], fund_line=line)
    except TypeError as exc:
        if "fund_line" not in str(exc):
            raise

    # 老宿主没有 ``fund_line`` 参数：仍按同一组列导出，只是没有宿主那份版式。
    columns = [
        {"key": "seq", "title": "序号", "width": 8},
        {"key": "tx_date", "title": "日期", "width": 12},
        {"key": "tx_time", "title": "时间", "width": 10},
        {"key": "income", "title": "收入", "width": 14, "numeric": True},
        {"key": "expense", "title": "支出", "width": 14, "numeric": True},
        {"key": "balance", "title": "余额", "width": 14, "numeric": True},
        {"key": "counterparty_name", "title": "对方户名", "width": 20},
        {"key": "counterparty_account", "title": "对方账号", "width": 22},
        {"key": "summary", "title": "摘要", "width": 28},
        {"key": "purpose", "title": "用途", "width": 24},
    ]
    out_rows = []
    for index, tx in enumerate(transactions, start=1):
        amount = tx["amount"]
        out_rows.append({
            **tx,
            "seq": index,
            "income": amount if tx["direction"] == "IN" else "",
            "expense": amount if tx["direction"] == "OUT" else "",
        })
    return ctx.export_xlsx(filename, columns, out_rows, sheet_name="资金流水")

def queue(card_id: DbQueryId = None, ctx: Ctx = Depends(ctx_dep)):
    """复核队列：还没归属的行。

    「还没归属」= 没有 alloc 行 —— 那些行还没人工指定归属。

    **给卡名，不给「归属账套」**：``book_name`` 说的是这份对账单存在**哪本账
    的表里**（存储位置），而「归属」是用户人工指定的事 —— 两者混在一列里，
    用户会以为归属是插件定的。
    """
    _require_caps()
    books = _books(ctx)
    names = _book_names(books)
    # **只列你看得见的卡的对账单**（2.4.0 起卡默认私有，主人可开「所有人可见」）。
    #
    # 对账单表是**账套表**：宿主按「当前用户能访问的账套」过滤它。于是**能
    # 访问那本账的人**本来就能扫到别人的对账单 —— 而卡默认归创建者所有，
    # 没对你看开的卡不该在这里露出名字、期间与待复核笔数。
    #
    # 所以这里以**你看得见的卡**为集合：从这些卡里找对账单。
    my_cards = {int(item["id"]): _text(item.get("name"))
                for item in _cards(ctx)}
    if card_id and int(card_id) not in my_cards:
        _fail("这张共享卡不存在，或不属于你", 404)
    # **归属一次读完**：逐份去读是「对账单份数 × 账套数」次往返。
    alloc_index = _alloc_index(ctx, books)
    out = []
    for stmt in _read_across(ctx, STMT_TABLE, books=books):
        if int(stmt.get("card_id") or 0) not in my_cards:
            continue
        if card_id and int(stmt.get("card_id") or 0) != int(card_id):
            continue
        book_id = int(stmt["book_id"])
        allocs = alloc_index.get(int(stmt["id"]), [])
        assigned = {int(alloc["row_id"]) for alloc in allocs}
        total = int(stmt.get("row_count") or 0)
        pending = total - len(assigned)
        if pending <= 0:
            continue
        out.append({
            "statement_id": stmt.get("id"), "book_id": book_id,
            "book_name": names.get(book_id, {}).get("name") or "",
                "card_id": stmt.get("card_id"),
                "card_name": my_cards.get(int(stmt.get("card_id") or 0), ""),
                "filename": _text(stmt.get("filename")),
                "period_start": _text(stmt.get("period_start")),
                "period_end": _text(stmt.get("period_end")),
                "pending": max(0, pending),
            })
    out.sort(key=lambda item: int(item.get("pending") or 0), reverse=True)
    return {"queue": out}

def _cached_card_endpoint(
    ctx: Ctx,
    cache_name: str,
    card_id: int,
    args_key: tuple,
    producer,
    *,
    include_books: bool = True,
    request=None,
):
    db = getattr(ctx, "db", None)
    if db is not None:
        begin_repeatable_read(db)
    fp_fn = getattr(ctx, "card_version_fingerprint", None)
    if fp_fn is None:
        return producer()
    books = _books(ctx)
    book_ids = [int(b["id"]) for b in books]
    fp = fp_fn(int(card_id), book_ids, include_books=include_books)
    if fp is None:
        return producer()
    books_sig = tuple(
        (int(b["id"]), bool(b.get("can_write")), b.get("name") or "", b.get("company_name") or "")
        for b in books
    )
    key = (int(ctx.user.id), books_sig, args_key, fp)
    return cached_response(cache_name, key, producer, request=request)


def balance(card_id: DbPathId, stmt_id: DbQueryId = None, ctx: Ctx = Depends(ctx_dep),
            request: Request = None):
    """卡级余额核对：**各账套该科目的本期发生额 vs 归属到该账套的流水**。

    **为什么这么比**：插件**不制证** —— 账上的凭证是用户自己录的。所以核对
    要回答的不是「余额对不对得上」（那要期末余额，而对账单常常不写期末
    余额），而是**「这本账少记了多少」**。

    **分借贷两侧比**，不比净额：

    * **该记的**：按对账单，这本账该有**多少收款**（借方发生额）与
      **多少支出**（贷方发生额）；
    * **账上的**：这个现金科目这一期实际的借方发生额与贷方发生额
      （余额表的本期发生额，含未过账的凭证，与宿主对账口径一致）。

    两侧一减就是**少记了多少**（少了收款 / 少了支出，各自一笔账）。

    **为什么不能只比净额**：净额是「收入 - 支出」，一笔 30 万的支出没记，
    净额差就是负的 —— 界面上一句「少记 -30 万」没法读。分两侧比，
    「少记了 30 万的支出」是一句没有歧义的话，而且**方向错了也能看出来**
    （把收款记成贷方，会变成「少记收款、多记支出」）。

    **按同样的月份比**：对账单跨了几个月，账上就取这几个月的本期发生额，
    流水也只算这几个月的行 —— 拿一个月比两个月，差额是假的。

    **没归属的行算不到任何账套头上**：它们单独列出来（笔数 + 收款/支出
    金额），否则「各账套加起来」会比对账单少一块，而用户不知道少在哪。
    """
    _require_caps()

    def _produce_balance():
        books = _books(ctx)
        _card(ctx, card_id)
        members = _members(ctx, card_id, books)
        statements = _read_across(ctx, STMT_TABLE, books=books,
                                  where={"card_id": int(card_id)})
        if not statements:
            _fail("这张卡还没有上传过对账单")
        stmt = None
        if stmt_id:
            stmt = next((item for item in statements if int(item["id"]) == int(stmt_id)), None)
            if stmt is None:
                _fail("这份对账单不属于这张卡")
        else:
            stmt = sorted(statements, key=lambda item: _text(item.get("period_end")))[-1]
        period_start = _iso_date(stmt.get("period_start"))
        period_end = _iso_date(stmt.get("period_end"))
        months = _match_months(stmt)
        year = months[-1][0] if months else (period_end.year if period_end else None)

        allocs = _allocs(ctx, stmt["id"], books)
        rows = {int(row["id"]): row for row in _stmt_rows(ctx, stmt["id"], books)}
        groups = {}
        assigned_ids = set()
        for alloc in allocs:
            row = rows.get(int(alloc["row_id"]))
            if row is None:
                continue
            assigned_ids.add(int(row["id"]))
            book_id = int(alloc.get("book_id") or 0)
            member = _member_for(members, book_id)
            code = _text(alloc.get("cash_subject_code")) \
                or _text(member.get("subject_code") if member else "")
            entry = groups.setdefault((book_id, code), {"book_id": book_id, "code": code,
                                                       "rows": []})
            entry["rows"].append(row)
        unassigned = [row for row in rows.values() if int(row["id"]) not in assigned_ids]

        pairs = []
        for book in books:
            member = _member_for(members, book["id"])
            codes = []
            if member is not None:
                default_code = _text(member.get("subject_code"))
                if default_code:
                    codes.append(default_code)
            for (group_book, code) in groups:
                if group_book == book["id"] and code and code not in codes:
                    codes.append(code)
            for code in codes:
                pairs.append((book, code))

        book_rows = []
        short = []
        missing_period = []
        total_book_debit = Decimal("0")
        total_book_credit = Decimal("0")
        total_expect_debit = Decimal("0")
        total_expect_credit = Decimal("0")

        batch_mov_fn = getattr(ctx, "batch_period_subject_movements", None)
        if batch_mov_fn is not None and pairs:
            codes_by_book: dict[int, list[str]] = {}
            for book, code in pairs:
                codes_by_book.setdefault(int(book["id"]), []).append(code)
            book_years, period_by_ym, catalogs, movements = batch_mov_fn(
                list(codes_by_book.keys()), codes_by_book, months, year=year,
            )
        else:
            book_years = period_by_ym = catalogs = movements = None

        for (book, code) in pairs:
            entry = groups.get((book["id"], code)) or {"rows": []}
            expect_debit, expect_credit = _expect_sides(entry["rows"])
            book_debit = Decimal("0")
            book_credit = Decimal("0")
            reason = ""
            period_labels = []
            subject_name = ""
            if book_years is not None:
                bid = int(book["id"])
                book_year = year or book_years.get(bid, business_today().year)
                cat_b = catalogs.get((bid, int(book_year)))
                subject_meta = cat_b.by_code.get(code) if cat_b is not None else None
                subject_name = _text(subject_meta.name if subject_meta is not None else "")
                if subject_meta is None:
                    reason = "账套「%s」的 %s 年科目表里没有科目 %s" % (
                        book.get("name") or book["id"], book_year, code)
                elif not months:
                    reason = "这份对账单没有解析出期间，取不到账上的本期发生额"
                else:
                    hit = 0
                    for (m_year, m_month) in months:
                        if (bid, int(m_year), int(m_month)) not in period_by_ym:
                            missing_period.append("%s（%d-%02d）" % (
                                book.get("name") or book["id"], m_year, m_month))
                            continue
                        hit += 1
                        period_labels.append("%d-%02d" % (m_year, m_month))
                        cat_m = catalogs.get((bid, int(m_year)))
                        if cat_m is None or int(subject_meta.id) not in cat_m.by_id:
                            reason = "账套「%s」的科目余额表里没有科目 %s" % (
                                book.get("name") or book["id"], code)
                            continue
                        m_debit, m_credit = movements.get(
                            (bid, int(m_year), int(m_month), int(subject_meta.id)),
                            (Decimal("0"), Decimal("0")),
                        )
                        book_debit += m_debit
                        book_credit += m_credit
                    if not hit and not reason:
                        reason = "账套「%s」没有覆盖这份对账单期间的会计期间" % (
                            book.get("name") or book["id"])
            else:
                book_year = year or _current_year(ctx, book["id"])
                index = _subject_index(ctx, book["id"], book_year)
                subject = index.get(code)
                subject_name = _text((subject or {}).get("name"))
                if subject is None:
                    reason = "账套「%s」的 %s 年科目表里没有科目 %s" % (
                        book.get("name") or book["id"], book_year, code)
                elif not months:
                    reason = "这份对账单没有解析出期间，取不到账上的本期发生额"
                else:
                    periods = ctx.period_list(book["id"])
                    hit = 0
                    for (m_year, m_month) in months:
                        period = _period_for(periods, m_year, m_month)
                        if period is None:
                            missing_period.append("%s（%d-%02d）" % (
                                book.get("name") or book["id"], m_year, m_month))
                            continue
                        hit += 1
                        period_labels.append("%d-%02d" % (m_year, m_month))
                        balance_rows = ctx.ledger_read(book["id"], period["id"],
                                                       include_unposted=True)
                        found = next((item for item in (balance_rows.get("rows") or [])
                                      if int(item.get("subject_id") or 0)
                                      == int(subject["id"])), None)
                        if found is None:
                            reason = "账套「%s」的科目余额表里没有科目 %s" % (
                                book.get("name") or book["id"], code)
                            continue
                        book_debit += _decimal(found.get("period_debit")) or Decimal("0")
                        book_credit += _decimal(found.get("period_credit")) or Decimal("0")
                    if not hit and not reason:
                        reason = "账套「%s」没有覆盖这份对账单期间的会计期间" % (
                            book.get("name") or book["id"])
            short_debit = expect_debit - book_debit
            short_credit = expect_credit - book_credit
            missing = (short_debit if short_debit > 0 else Decimal("0")) \
                + (short_credit if short_credit > 0 else Decimal("0"))
            over = (-short_debit if short_debit < 0 else Decimal("0")) \
                + (-short_credit if short_credit < 0 else Decimal("0"))
            total_book_debit += book_debit
            total_book_credit += book_credit
            total_expect_debit += expect_debit
            total_expect_credit += expect_credit
            book_rows.append({
                "book_id": book["id"],
                "book_name": book.get("name") or "",
                "subject_code": code,
                "subject_name": subject_name,
                "period": "、".join(period_labels),
                "book_debit": _money(book_debit),
                "book_credit": _money(book_credit),
                "expect_debit": _money(expect_debit),
                "expect_credit": _money(expect_credit),
                "short_debit": _money(short_debit if short_debit > 0 else Decimal("0")),
                "short_credit": _money(short_credit if short_credit > 0 else Decimal("0")),
                "missing": _money(missing),
                "over": _money(over),
                "diff": _money((book_debit - book_credit)
                               - (expect_debit - expect_credit)),
                "rows": len(entry["rows"]),
                "reason": reason,
            })
            if missing > 0:
                short.append({
                    "book_id": book["id"],
                    "book_name": book.get("name") or "",
                    "subject_code": code,
                    "subject_name": subject_name,
                    "missing": _money(missing),
                    "short_debit": _money(short_debit if short_debit > 0 else Decimal("0")),
                    "short_credit": _money(short_credit if short_credit > 0 else Decimal("0")),
                    "rows": len(entry["rows"]),
                })
        unassigned_debit, unassigned_credit = _expect_sides(unassigned)
        return {
            "card_id": int(card_id),
            "statement_id": stmt.get("id"),
            "period_start": _text(stmt.get("period_start")),
            "period_end": _text(stmt.get("period_end")),
            "months": ["%d-%02d" % (m_year, m_month) for (m_year, m_month) in months],
            "statement_debit": _money(stmt.get("income_total")),
            "statement_credit": _money(stmt.get("expense_total")),
            "books": book_rows,
            "short": short,
            "missing_period": missing_period,
            "totals": {
                "book_debit": _money(total_book_debit),
                "book_credit": _money(total_book_credit),
                "expect_debit": _money(total_expect_debit),
                "expect_credit": _money(total_expect_credit),
                "missing": _money(sum((Decimal(item["missing"]) for item in short),
                                      Decimal("0"))),
                "over": _money(sum((Decimal(item["over"]) for item in book_rows),
                                   Decimal("0"))),
                "diff": _money((total_book_debit - total_book_credit)
                               - (total_expect_debit - total_expect_credit)),
            },
            "unassigned": {
                "count": len(unassigned),
                "debit": _money(unassigned_debit),
                "credit": _money(unassigned_credit),
            },
        }

    return _cached_card_endpoint(
        ctx, "api_sharedcard_balance", card_id, (stmt_id,), _produce_balance, request=request,
    )

def workspace(card_id: DbPathId, ctx: Ctx = Depends(ctx_dep), request: Request = None):
    _require_caps()
    return _cached_card_endpoint(
        ctx,
        "api_sharedcard_workspace",
        card_id,
        (),
        lambda: _live_workspace(ctx, card_id, book_only=True),
        request=request,
    )


def fund_line(card_id: DbPathId, month: str = None, page: int = 1,
              page_size: int = LINE_PAGE_DEFAULT, ctx: Ctx = Depends(ctx_dep),
              *, order: str = "asc", keyword: str = None, direction: str = None,
              min_amount=None, max_amount=None, allow_empty: bool = False,
              request: Request = None):
    """银行侧连续资金线（只读）。

    ``allow_empty`` —— 这张卡**还没有可读流水**时不报错，回一条空线
    （``bank_available=false``、``total=0``、``rows=[]``、``chain=UNVERIFIABLE``）。

    **为什么要有这条岔路。** 页面那边「没有流水」是一句要用户去导入的提示，
    报错是对的；但 MCP 的调用方是 agent，它拿到的 ``is_error=true`` 会让它把
    「这张卡还没导入对账单」说成「查询失败」，而**普通账户路径在同样的情况下
    回的是一条带说明的空线** —— 同一个工具、同一种事实，两种形状。
    """
    _require_caps()
    args_key = (
        month, page, page_size, order, keyword, direction,
        str(min_amount) if min_amount is not None else None,
        str(max_amount) if max_amount is not None else None,
        bool(allow_empty),
    )

    def _produce_fund_line():
        read_claimed = getattr(ctx.data, "read_claimed_ids", None)
        if read_claimed is not None:
            model = _live_workspace(ctx, card_id, with_ledger=False,
                                    include_history=False, include_extras=False,
                                    skip_recon=True)
        else:
            model = _live_workspace(ctx, card_id, with_ledger=False)
        if model.get("empty"):
            if allow_empty:
                return _fund_line_view(
                    model, month=None, page=page, page_size=page_size, order=order,
                    keyword=keyword, direction=direction,
                    min_amount=min_amount, max_amount=max_amount,
                    reconciled_override=set() if read_claimed is not None else None)
            _fail("这张卡还没有银行流水可读。")
        reconciled_override = None
        if read_claimed is not None:
            claimed_rows = read_claimed(int(card_id), column="bank_row_id")
            reconciled_override = {
                _text(tx.get("id")) for tx in (model.get("transactions") or [])
                if any(s.get("row_id") in claimed_rows for s in (tx.get("sources") or []))
            }
        return _fund_line_view(
            model, month=month, page=page, page_size=page_size, order=order,
            keyword=keyword, direction=direction,
            min_amount=min_amount, max_amount=max_amount,
            reconciled_override=reconciled_override)

    return _cached_card_endpoint(
        ctx, "api_sharedcard_fund_line", card_id, args_key, _produce_fund_line, request=request,
    )


def ledger_line(card_id: DbPathId, book_id: DbQueryId = None, month: str = None,
                page: int = 1, page_size: int = LINE_PAGE_DEFAULT, ctx: Ctx = Depends(ctx_dep),
                *, reconciled: bool = None, posted: bool = None, direction: str = None,
                request: Request = None):
    """账面侧资金线（只读）。"""
    _require_caps()
    args_key = (book_id, month, page, page_size, reconciled, posted, direction)

    def _produce_ledger_line():
        read_claimed = getattr(ctx.data, "read_claimed_ids", None)
        bank_span = getattr(ctx.data, "bank_date_span", None)
        if read_claimed is not None and bank_span is not None:
            wanted_m = _text(month)
            only_months = None
            if wanted_m and len(wanted_m) == 7 and wanted_m[4] == "-" and wanted_m[:4].isdigit() and wanted_m[5:].isdigit():
                only_months = {previous_month(wanted_m), wanted_m}
            model = _live_workspace(ctx, card_id, only_book=book_id, book_only=True,
                                    include_history=False, include_extras=False,
                                    skip_bank=True, skip_recon=True,
                                    only_months=only_months)
            if model.get("empty"):
                if model.get("members"):
                    _fail("这张卡的成员账套读不到会计期间（可能已归档或没有权限），"
                          "账面明细暂时读不出来。")
                _fail("这张卡还没有可读的账面明细 —— 先在「成员账套」里登记账套与科目。")
            reconciled_override = read_claimed(int(card_id), column="entry_id")
            return _ledger_line_view(
                model, book_id=book_id, month=month, page=page, page_size=page_size,
                reconciled_filter=reconciled, posted_filter=posted, direction=direction,
                reconciled_override=reconciled_override,
                all_months=model.get("_all_months"))
        model = _live_workspace(ctx, card_id, only_book=book_id, book_only=True)
        if model.get("empty"):
            if model.get("members"):
                _fail("这张卡的成员账套读不到会计期间（可能已归档或没有权限），"
                      "账面明细暂时读不出来。")
            _fail("这张卡还没有可读的账面明细 —— 先在「成员账套」里登记账套与科目。")
        return _ledger_line_view(
            model, book_id=book_id, month=month, page=page, page_size=page_size,
            reconciled_filter=reconciled, posted_filter=posted, direction=direction)

    return _cached_card_endpoint(
        ctx, "api_sharedcard_ledger_line", card_id, args_key, _produce_ledger_line, request=request,
    )


def voucher_links(card_id: DbPathId, month: str = None, book_id: DbQueryId = None,
                  tx_id: str = None, voucher_id: DbQueryId = None,
                  voucher_no: str = None, page: int = 1,
                  page_size: int = LINE_PAGE_DEFAULT, ctx: Ctx = Depends(ctx_dep),
                  request: Request = None):
    """流水 ↔ 凭证的关联（只读）。

    **只给已经记下来的人工核对关系**（有效核对组）—— 不给候选、不给
    推断。一条关联可以连着好几笔流水与好几张凭证（一对多、多对多都
    是常态），所以按**组**给，不拆成一对一。

    两个方向都查得到：按流水传 ``tx_id``（从 ``/fund-line`` 的
    ``rows[].id`` 取），按凭证传 ``voucher_id`` 或 ``book_id`` +
    ``voucher_no``。``month`` 按**流水月份**筛，``book_id`` 按**凭证在
    哪本账**筛。

    **不改凭证与账面数字**：不落新核对、不改归属、不制证。核对组本身会随
    当前账簿维护 —— 差额变化或由平变不平的组自动解散，仍成立的组把快照
    迁到当前分录。
    """
    _require_caps()
    args_key = (month, book_id, tx_id, voucher_id, voucher_no, page, page_size)

    def _produce_voucher_links():
        read_active = getattr(ctx.data, "read_active_recon", None)
        fetch_entries = getattr(ctx, "entries_for_recon", None)
        bank_span_fn = getattr(ctx.data, "bank_date_span", None)
        if read_active is not None and fetch_entries is not None and bank_span_fn is not None:
            card = _card(ctx, card_id)
            books = _books(ctx)
            members = [m for m in _members(ctx, card_id, books) if m.get("enabled", True)]
            book_ids = {m["book_id"] for m in members}
            visible_books = [dict(b) for b in books if b["id"] in book_ids]
            records = read_active(int(card_id), include_history_all=False)
            headers = {r["group_key"]: r for r in records if r["kind"] == "GROUP"}
            active_hist = [r for r in records if r["kind"] == "HISTORY" and r.get("group_key") in headers]
            bank_row_count, _raw_min, _raw_max = bank_span_fn(int(card_id))
            need_bank = any(_recon_group(r).get("bank_snapshot") for r in active_hist)
            transactions = []
            tx_map = {}
            if need_bank and bank_row_count > 0:
                statements = _read_across(ctx, STMT_TABLE, books=books, where={"card_id": int(card_id)})
                allocations = _read_across(ctx, ALLOC_TABLE, books=books, where={"card_id": int(card_id)})
                rows = _stmt_rows_many(ctx, statements, books)
                projection_members = [
                    {"book_id": b["id"], "card_id": int(card_id), "subject_code": "", "enabled": True}
                    for b in visible_books
                ]
                bank_snap = {"cards": [card], "books": visible_books, "members": projection_members,
                             "statements": statements, "rows": rows, "allocations": allocations,
                             "entries": [], "ledger_anchors": [], "ledger_months": []}
                bank_model = build_model(bank_snap, int(card_id), allow_empty_bank=True, include_extras=False)
                overrides = {}
                for row in sorted([r for r in records if r["kind"] == "OWNER"], key=lambda r: r["id"]):
                    override = _owner_override(row)
                    if override is not None:
                        overrides[override[0]] = override[1]
                for tx in bank_model["transactions"]:
                    chosen = overrides.get(tx["id"])
                    if chosen:
                        tx["ownership"] = "MANUAL"
                        tx["owner_book_id"] = chosen["book_id"]
                        tx["owner_override"] = chosen
                transactions = bank_model["transactions"]
                tx_map = {tx["id"]: tx for tx in transactions}
            active_rows = [(headers[row["group_key"]], row, _recon_group(row))
                           for row in active_hist]
            live_entries = _live_entries_for_groups(
                ctx, members, book_ids,
                [group for _h, _r, group in active_rows]) \
                if active_rows else []
            kept, _dissolved = _evaluate_recon_groups(
                ctx, card_id, active_rows, tx_map, live_entries)
            groups = []
            for _key, group in kept:
                group = dict(group)
                group.update(id=group.get("root_id"), active=True)
                group["books"] = _group_books(group)
                groups.append(group)
            light_model = {
                "card": card, "books": visible_books, "members": members,
                "transactions": transactions, "groups": groups,
                "summary": {"transactions": bank_row_count},
            }
            return _voucher_links_view(light_model, month=month, book_id=book_id,
                                       tx_id=tx_id, voucher_id=voucher_id,
                                       voucher_no=voucher_no, page=page,
                                       page_size=page_size)
        model = _live_workspace(ctx, card_id, book_only=True)
        return _voucher_links_view(model, month=month, book_id=book_id,
                                   tx_id=tx_id, voucher_id=voucher_id,
                                   voucher_no=voucher_no, page=page,
                                   page_size=page_size)

    return _cached_card_endpoint(
        ctx, "api_sharedcard_voucher_links", card_id, args_key, _produce_voucher_links, request=request,
    )

def candidates(card_id: DbPathId, tx_id: str = None, book_id: DbQueryId = None,
               month: str = None, page: int = 1,
               page_size: int = LINE_PAGE_DEFAULT, ctx: Ctx = Depends(ctx_dep)):
    """银行流水 ↔ 账面分录的候选匹配（只读）。

    **用的是宿主那把尺子**（``ctx.entry_match``）：金额相等 + 现金侧方向
    对应 + 日期窗口（主窗口 7 天 / 复核窗口 30 天）—— 与页面上「按金额
    初筛」**同一套判据、同一把尺子**。插件不自己写第二把。

    候选分两档，**与宿主那条线同一套说法**：

    * ``in_primary=true`` —— 日期差在主窗口内，宿主判它「已入账」，
      大体就是同一笔；
    * ``in_primary=false`` —— 金额对得上但日期差超了主窗口，**只是像**，
      得人判。

    **候选不是结论**：同一本账里有多笔同额候选、或同一笔分录被多笔流水
    争用时，候选清单会把它们都列出来 —— 争用由人定，不替人定。
    """
    _require_caps()
    if "entry_match" in _SOFT_MISSING:
        _fail("宿主还没有提供「按金额初筛」的能力（%s），请升级宿主后再用。"
              % "、".join(_SOFT_MISSING), 503)
    model = _live_workspace(ctx, card_id)
    if model.get("empty"):
        _fail("这张卡还没有银行流水可读。")
    transactions = list(model.get("transactions") or [])
    wanted = _text(month)
    if wanted:
        transactions = [tx for tx in transactions
                        if _text(tx.get("tx_date"))[:7] == wanted]
    if _text(tx_id):
        transactions = [tx for tx in transactions
                        if _text(tx.get("id")) == _text(tx_id)]
        if not transactions:
            _fail("找不到这笔交易 —— 它可能已经被合并或移除。")
    if not transactions:
        _fail("这个范围内没有银行交易。")

    codes_by_book = {}
    for member in model.get("members") or []:
        bid = int(member.get("book_id") or 0)
        code = _text(member.get("subject_code"))
        if not code:
            continue
        codes_by_book.setdefault(bid, [])
        if code not in codes_by_book[bid]:
            codes_by_book[bid].append(code)
    names = {int(b.get("id") or 0): _text(b.get("name")) for b in model.get("books") or []}

    payload, tx_by_row = [], {}
    for index, tx in enumerate(transactions, 1):
        payload.append({"id": index, "seq": index,
                        "tx_date": _text(tx.get("tx_date")),
                        "amount": _money(tx.get("amount")),
                        "direction": _text(tx.get("direction"))})
        tx_by_row[index] = tx

    found = defaultdict(list)
    for bid, codes in codes_by_book.items():
        if book_id and bid != int(book_id):
            continue
        matched = ctx.entry_match(bid, codes, payload)
        for pair in (matched or {}).get("pairs") or []:
            tx = tx_by_row.get(int(pair.get("row_id") or 0))
            if not tx:
                continue
            found[_text(tx.get("id"))].append({
                "book_id": bid,
                "book_name": names.get(bid, ""),
                "entry_id": pair.get("entry_id"),
                "voucher_id": pair.get("voucher_id"),
                "voucher_no": _text(pair.get("voucher_no")),
                "voucher_date": _text(pair.get("voucher_date")),
                "amount": _money(pair.get("amount")),
                "days_diff": int(pair.get("days_diff") or 0),
                "in_primary": bool(pair.get("in_primary")),
            })

    window, index, size, total = _page_slice(transactions, page, page_size)
    reconciled = _reconciled_ids(model)
    rows = []
    for tx in window:
        items = found.get(_text(tx.get("id"))) or []
        items.sort(key=lambda item: (not item["in_primary"], item["days_diff"],
                                     item["book_id"], item["voucher_no"]))
        rows.append({
            "id": _text(tx.get("id")),
            "tx_date": _text(tx.get("tx_date")),
            "direction": _text(tx.get("direction")),
            "amount": _money(tx.get("amount")),
            "counterparty": _text(tx.get("counterparty")),
            "summary": _text(tx.get("summary")),
            "ownership": _text(tx.get("ownership")),
            "owner_book_id": tx.get("owner_book_id"),
            "reconciled": _text(tx.get("id")) in reconciled,
            "candidate_count": len(items),
            "candidates": items[:20],
        })
    # **全范围的计数**（不是这一页的）：「多少笔没配上候选」「多少笔被
    # 多笔候选争用」是整个范围的事 —— 分页里的那几个数回答不了
    # 「这张卡对得平不平」。
    with_candidate = sum(1 for tx in transactions if found.get(_text(tx.get("id"))))
    contested = sum(1 for tx in transactions
                    if len(found.get(_text(tx.get("id"))) or []) > 1)
    card = model.get("card") or {}
    return {
        "card": {"id": card.get("id"), "name": _text(card.get("name"))},
        "books": [{"book_id": b.get("id"), "name": _text(b.get("name"))}
                  for b in model.get("books") or []],
        "window": {"primary_days": PRIMARY_WINDOW_DAYS, "review_days": REVIEW_WINDOW_DAYS},
        "counts": {"total": len(transactions),
                   "with_candidate": with_candidate,
                   "without_candidate": len(transactions) - with_candidate,
                   "contested": contested},
        "rows": rows,
        "page": index, "page_size": size, "total": total,
    }

def set_owner(card_id: DbPathId, payload: dict, ctx: Ctx = Depends(ctx_dep)):
    _lock_card(ctx, card_id)
    _owned_card(ctx, card_id)
    bid = _db_id(payload.get("book_id"), "账套编号")
    # 指定归属只看银行侧（这笔交易归哪本账），账面侧整段不必算。
    model = _live_workspace(ctx, card_id, with_ledger=False)
    if bid not in model.get("can_write_books", []) or bid not in {m["book_id"] for m in model["members"]}:
        _fail("请选择有写权限的成员账套。", 403)
    tx = next((t for t in model["transactions"] if t["id"] == payload.get("tx_id")), None)
    if not tx:
        _fail("交易不存在，请刷新。", 409)
    if tx.get("has_legacy_voucher") or any(tx["id"] in g["bank"] for g in model["groups"]):
        _fail("这笔交易已有凭证或核对关系，请先核实并撤销关联。", 409)
    ctx.data.insert(RECON_TABLE, {"card_id": int(card_id), "kind": "OWNER", "group_key": str(uuid4()),
        "payload": {"tx_id": tx["id"], "book_id": bid, "prior": _jsonable(tx["allocation_evidence"])}}, book_id=bid)
    ctx.audit_write("sharedcard_owner_confirmed")
    return {"ok": True}

def _confirm(ctx: Ctx, card_id: int, payload: dict, model=None):
    """确认一条核对组。``model`` 已经读好就**复用它**，不再重建一遍工作台。

    **谁会复用**：``link``（MCP 建关联）先读一份工作台来取签名，再调这里 ——
    原来这里又重建一份，等于同一件事读两遍（那一条路由 2.4s 里有一半在
    重复读）。复用之后只读一遍。

    **复用之后组内仍然自洽**：页面那条路（页面送自己的快照来）仍然由服务器
    重读一遍、拿页面那份快照逐字段比；MCP 那条路的快照本来就是服务器自己
    刚读出来的，写进去的快照与校验用的是同一份。之后再改账时，核对组会按
    当前账簿重核：差额变了或由平变不平就自动解散，没变就把快照迁到新分录。
    """
    _lock_card(ctx, card_id)
    # **一组可以跨账套**（1.5.0 起）：一段银行到账对应几本账的凭证时
    # （共享卡被多个账套共用），只要两侧合计相等就成立。
    #
    # 分录快照只当提示用（见 _target_book_hint）：只有单账套时才能拿它
    # 缩小明细账的读取范围；跨账套就按全部账套重算 —— 判定依据始终是
    # 服务器自己读回来的账，不是页面送来的快照。
    if payload.get("group_id") is not None and payload.get("merge_group_ids") is not None:
        _fail("不能同时指定 group_id 与 merge_group_ids。")
    if model is None:
        # 补流水或合并容缺组时，原组可能跨账套，不能用客户端送来的分录快照提示缩小读取范围，
        # 否则只读一本账会把其余账套的分录误判为已失效。
        only_book = (
            None
            if payload.get("group_id") is not None or payload.get("merge_group_ids") is not None
            else _target_book_hint(payload)
        )
        model = _live_workspace(ctx, card_id, only_book=only_book, book_only=True)
    if payload.get("merge_group_ids") is not None:
        return _merge_groups(ctx, card_id, payload, model)
    if payload.get("group_id") is not None:
        return _top_up(ctx, card_id, payload, model)
    tx_map = {t["id"]: t for t in model.get("transactions", [])}
    entry_map = {e["id"]: e for e in model.get("entries", [])}
    tx_ids, entry_ids = payload.get("bank"), payload.get("entries")
    if not isinstance(tx_ids, list) or not isinstance(entry_ids, list) \
            or (not tx_ids and not entry_ids) \
            or len(tx_ids) + len(entry_ids) > 5000 \
            or any(not isinstance(k, str) for k in tx_ids) \
            or len(set(tx_ids)) != len(tx_ids):
        _fail("请选择不重复的银行交易或账面分录。")
    entry_ids = _db_ids(entry_ids, "账面分录编号")
    if len(set(entry_ids)) != len(entry_ids):
        _fail("请选择不重复的银行交易或账面分录。")
    bank = [tx_map.get(key) for key in tx_ids]
    entries = [entry_map.get(key) for key in entry_ids]
    if (tx_ids and not all(bank)) or (entry_ids and not all(entries)) \
            or any(not e.get("reference_ok") for e in entries):
        _fail("无法取得唯一分录标识，请刷新后重选。", 409)
    if any(t["amount_cents"] is None or t["amount_cents"] <= 0 for t in bank + entries):
        _fail("核对金额必须明确且大于零。")
    if any(t.get("direction") not in ("IN", "OUT") for t in bank):
        _fail("含收付方向不明的银行交易，请先核实原始流水。")
    if any(e.get("direction") not in ("DEBIT", "CREDIT") for e in entries):
        _fail("含借贷方向不明的账面分录，请先核实凭证。")
    shares = {}
    if entries:
        entry_signed_all = sum(_signed_entry_cents(e) for e in entries)
        if tx_ids or entry_signed_all != 0:
            book_signed = {}
            for entry in entries:
                book_id = entry["book_id"]
                book_signed[book_id] = book_signed.get(book_id, 0) + _signed_entry_cents(entry)
            for book_id, val in book_signed.items():
                shares[book_id] = abs(val)
        else:
            for entry in entries:
                book_id = entry["book_id"]
                shares[book_id] = shares.get(book_id, 0) + abs(entry["amount_cents"])
        if any(book_id not in model["can_write_books"] for book_id in shares):
            _fail("没有这本账的写权限。", 403)
        # 组的**落点**仍是一本账（表按账套分范围、占用行按账套级联），
        # 但落点不再是限制：多账套的组记在金额最大那本账上，
        # 各账套分到多少写在组的 ``books`` 里。
        bid = min(shares, key=lambda book_id: (-shares[book_id], book_id))
    else:
        bank_owner_books = {}
        for tx in bank:
            ob = tx.get("owner_book_id")
            if ob is not None:
                bank_owner_books[ob] = bank_owner_books.get(ob, 0) + abs(tx["amount_cents"])
        if any(book_id not in model["can_write_books"] for book_id in bank_owner_books):
            _fail("没有这本账的写权限。", 403)
        if not model["can_write_books"]:
            _fail("没有这本账的写权限。", 403)
        if bank_owner_books:
            bid = min(bank_owner_books, key=lambda book_id: (-bank_owner_books[book_id], book_id))
        else:
            member_writable = [m["book_id"] for m in model.get("members") or []
                               if m["book_id"] in model["can_write_books"]]
            bid = member_writable[0] if member_writable else model["can_write_books"][0]
    if any(t["ownership"] == "CONFLICT" or t.get("has_legacy_voucher")
           or (entries and t.get("owner_book_id") not in (None, *shares)) for t in bank):
        _fail("请先核实银行交易的归属冲突或既有凭证。", 409)
    if not tx_ids:
        debit = sum(e["amount_cents"] for e in entries if e["direction"] == "DEBIT")
        credit = sum(e["amount_cents"] for e in entries if e["direction"] == "CREDIT")
        entry_signed = debit - credit
        if entry_signed == 0:
            # **账面互抵**（2.9.4 起）：有些调账分录一借一贷、本来就不经过
            # 银行（例如一本账少记、另一本多记，互相抵平），借贷相等直接成组。
            amount, entry_amount, diff, direction = 0, debit + credit, 0, "OFFSET"
            note = _text(payload.get("note"))[:500] or "账面互抵：借方 %s，贷方 %s。" % (
                money(debit), money(credit))
        else:
            # **账面侧容缺核对**（无银行流水）：先把一批凭证归入同一个核对组
            # 占位（银行侧暂为 0，差额为负的账面净额），后续银行流水到账后直接
            # 「补流水」并入原组抵平。差额非零，必须写明容缺原因。
            note = _text(payload.get("note"))[:500]
            if not note:
                _fail("未选银行流水且借贷净额不为零：账面互抵要求借贷相等；"
                      "若做账面容缺核对，请写明容缺原因（例如流水尚未到账）再确认。")
            direction = "IN" if entry_signed > 0 else "OUT"
            amount = 0
            entry_amount = abs(entry_signed)
            diff = -entry_amount
    elif not entry_ids:
        # **银行收支自平**：例如银行误扣后冲正退回、未入账的收付对冲，
        # 收入与支出等额抵平，不涉及账面分录。
        bank_dirs = {t["direction"] for t in bank}
        bank_signed = sum(_signed_tx_cents(t) for t in bank)
        if len(bank_dirs) < 2:
            _fail("未选账面分录时，银行流水须包含等额的收入与支出以收支抵平；否则请至少选择一笔账面分录。")
        if bank_signed != 0:
            _fail("未选账面分录时，所选银行流水的收入与支出必须等额抵平（否则请至少选择一笔账面分录）。")
        in_total = sum(t["amount_cents"] for t in bank if t["direction"] == "IN")
        out_total = sum(t["amount_cents"] for t in bank if t["direction"] == "OUT")
        amount, entry_amount, diff, direction = 0, 0, 0, "MIXED"
        note = _text(payload.get("note"))[:500] or "银行收支互抵：收入 %s，支出 %s。" % (
            money(in_total), money(out_total))
    else:
        # **双侧按净额配平**（支持收支混合与调账分录同组抵平）：
        # 银行侧 IN 为正、OUT 为负；账面侧 DEBIT 为正、CREDIT 为负。
        # 无论单向收付还是退款/扣费/冲正混合场景，只要净额同向且（精确相等
        # 或写明容缺原因）即可成组。
        bank_dirs = {t["direction"] for t in bank}
        bank_signed = sum(_signed_tx_cents(t) for t in bank)
        entry_signed = sum(_signed_entry_cents(e) for e in entries)
        if bank_signed == 0:
            if entry_signed != 0:
                _fail("所选银行流水收支相抵后净额为零，无法与非零账面分录配对，请核对后再选。")
        else:
            if entry_signed == 0:
                _fail("所选账面分录借贷抵平后净额为零，无法与非零银行净额配对（若为账面互抵请不要勾选银行流水）。")
            if (bank_signed > 0) != (entry_signed > 0):
                _fail("所选分录净额与收付方向相反，请核对后再选。")
        direction = next(iter(bank_dirs)) if len(bank_dirs) == 1 else "MIXED"
        amount = abs(bank_signed)
        entry_amount = abs(entry_signed)
        # **容缺对应**（2.9.0 起）：两侧净额可以不相等 —— 提前记账时流水下月
        # 才到、或先多付/多收等后续退款抵平，先把能对上的连起来，差额留在这里
        # 等后续流水补平。差额照样不许悄悄写进去：必须写原因。
        diff = amount - entry_amount
        note = _text(payload.get("note"))[:500]
        if diff and not note:
            _fail("两侧金额有差额，请写明容缺原因（例如流水次月才到）再确认。")
    if payload.get("bank_snapshot") != [_bank_signature(t) for t in bank] \
            or payload.get("entry_snapshot") != [_entry_signature(e) for e in entries]:
        _fail("所选数据在操作期间发生变化，请刷新核实后重选。", 409)
    # One statement inserts header, immutable evidence and every occupancy row.
    # Negative UUID-derived header IDs cannot collide with the positive sequence.
    key = str(uuid4())
    root_id = -int(key.replace("-", "")[:13], 16)
    group = {"root_id": root_id, "key": key, "book_id": bid,
        "books": [{"book_id": book_id, "amount_cents": shares[book_id]}
                  for book_id in sorted(shares, key=lambda item: (-shares[item], item))],
        "bank": tx_ids, "entries": entry_ids,
        "amount_cents": amount, "entry_amount_cents": entry_amount, "diff_cents": diff,
        "note": note, "direction": direction, "created_at": datetime.now(timezone.utc).isoformat(),
        "bank_snapshot": [_bank_signature(t) for t in bank], "entry_snapshot": [_entry_signature(e) for e in entries]}
    records = [{"id": root_id, "kind": "GROUP", "root_id": None, "bank_row_id": None, "entry_id": None, "payload": {}},
               {"id": None, "kind": "HISTORY", "root_id": None, "bank_row_id": None, "entry_id": None, "payload": group}]
    # Explicit NULL id would bypass the default. Allocate every row ID from UUIDs.
    for tx in bank:
        for source in tx["sources"]:
            records.append({"id": None, "kind": "CLAIM", "root_id": root_id, "bank_row_id": source["row_id"], "entry_id": None, "payload": {}})
    for entry in entries:
        records.append({"id": None, "kind": "CLAIM", "root_id": root_id, "bank_row_id": None, "entry_id": entry["id"], "payload": {}})
    for record in records:
        if record["id"] is None:
            record["id"] = -int(uuid4().hex[:13], 16)
        record.update(card_id=int(card_id), group_key=key)
    try:
        ctx.data.insert_many(RECON_TABLE, records, book_id=bid)
    except HTTPException:
        _fail("所选银行交易或分录已被另一核对组占用；本次整组未写入，请刷新。", 409)
    except DBAPIError as exc:
        _claim_conflict(exc, "所选银行交易或分录已被另一核对组占用；本次整组未写入，请刷新。")
    ctx.audit_write("sharedcard_group_confirmed")
    # 把这一组原样交回页面：页面在确认之后**不再重拉整个工作台**
    # （那份 0.9 MB，一次往返一秒多），直接用这份打补丁。
    return {"id": root_id, "ok": True, "group": _group_view(group)}

def confirm(card_id: DbPathId, payload: dict, ctx: Ctx = Depends(ctx_dep)):
    """页面那条确认路径：页面送自己的快照来，服务器重读一遍再逐字段比。

    **签名不许改**（宿主按签名重建路由）：要复用工作台模型的是
    ``link``，走的是内部那个 ``_confirm``。
    """
    _lock_card(ctx, card_id)
    _owned_card(ctx, card_id)
    return _confirm(ctx, card_id, payload)

def link(card_id: DbPathId, payload: dict, ctx: Ctx = Depends(ctx_dep)):
    """MCP 建立关联：**快照由服务器自己取**，再走页面那条确认路径。

    页面送快照是为了防「页面上的旧数据」；MCP 没有那份旧数据 ——
    调用方给的就是当下的 id，服务器读回来就是当下的账。所以这里先读
    一次工作台，把两侧签名按读到的内容填好，剩下的校验（金额、方向、
    容缺原因、归属冲突、占用）一条不少地交给 ``_confirm``。

    **这一份工作台直接交给 ``_confirm``，不再重建一遍** —— 原来这里
    读完签名，紧接着确认那条路又把整个工作台重建一次（单账套也是
    读两遍）。复用之后那条路由少读一遍。
    """
    _require_caps()
    _lock_card(ctx, card_id)
    _owned_card(ctx, card_id)
    tx_ids = payload.get("bank")
    entry_ids = payload.get("entries")
    if tx_ids is None:
        tx_ids = []
    if entry_ids is None:
        entry_ids = []
    if not isinstance(tx_ids, list) or not isinstance(entry_ids, list):
        _fail("bank 与 entries 都要是列表。")
    tx_ids = _str_ids(tx_ids, "银行交易编号")
    entry_ids = _db_ids(entry_ids, "账面分录编号")
    is_plain_link = payload.get("group_id") is None and payload.get("merge_group_ids") is None
    if is_plain_link and not entry_ids:
        model = _live_workspace(ctx, card_id, with_ledger=False, book_only=True,
                                include_history=False, include_extras=False)
    elif is_plain_link and getattr(ctx, "entry_book_ids", None) is not None:
        allowed_books = {m["book_id"] for m in _members(ctx, card_id, _books(ctx)) if m.get("enabled", True)}
        e_books = ctx.entry_book_ids(entry_ids, allowed_books)
        only_b = next(iter(e_books)) if len(e_books) == 1 else None
        model = _live_workspace(ctx, card_id, only_book=only_b, book_only=True,
                                include_history=False, include_extras=False)
    else:
        model = _live_workspace(ctx, card_id, book_only=True,
                                include_history=False, include_extras=False)
    tx_map = {t["id"]: t for t in model.get("transactions") or []}
    entry_map = {e["id"]: e for e in model.get("entries") or []}
    bank = [tx_map.get(key) for key in tx_ids]
    entries = [entry_map.get(key) for key in entry_ids]
    if any(item is None for item in bank):
        _fail("所选银行交易不存在，请重新查询后再连。", 409)
    if any(item is None for item in entries):
        _fail("所选账面分录不存在，请重新查询后再连。", 409)
    confirm_payload = {
        "bank": tx_ids, "entries": entry_ids,
        "note": payload.get("note"),
        "bank_snapshot": [_bank_signature(t) for t in bank],
        "entry_snapshot": [_entry_signature(e) for e in entries],
    }
    if payload.get("group_id") is not None:
        confirm_payload["group_id"] = payload.get("group_id")
    if payload.get("merge_group_ids") is not None:
        confirm_payload["merge_group_ids"] = payload.get("merge_group_ids")
    return _confirm(ctx, card_id, confirm_payload, model)

def _top_up(ctx: Ctx, card_id: int, payload: dict, model: dict):
    """**容缺组补流水**（2.9.7 起）—— 把新到的流水并回**原来那一组**。

    容缺是把**先到账的流水**暂时对上，账面那一头还差一截。等补差的
    流水到了，要能接回原组：撤销重建会把已经对上的那几十笔流水也打回
    待核对，等于白做一遍。

    组还是原来那一组（分录不变），只把新流水加进银行侧，差额随之缩小；
    差额归零，这一组才算真正对上。
    """
    group_id = _group_id(payload.get("group_id"))
    group = next((g for g in model.get("groups") or []
                  if int(g.get("id")) == group_id), None)
    if not group:
        _fail("这个核对组已撤销或不存在，请刷新后重选。", 409)
    group = _recon_group_of(group)
    gap = group.get("diff_cents")
    if not isinstance(gap, int) or gap == 0:
        _fail("这个核对组没有待补的差额，不需要补流水。")
    if group.get("direction") not in ("IN", "OUT", "MIXED") or not group.get("entry_snapshot"):
        _fail("只有含账面分录的容缺组可以补流水。")
    entry_ids = payload.get("entries")
    if entry_ids is not None:
        entry_ids = _db_ids(entry_ids, "账面分录编号")
        if entry_ids and not set(entry_ids) <= set(group.get("entries") or []):
            _fail("所选分录不属于这个容缺组。")
    tx_map = {t["id"]: t for t in model.get("transactions", [])}
    tx_ids = payload.get("bank")
    if not isinstance(tx_ids, list) or not tx_ids:
        _fail("请选择要补进这个核对组的银行交易。")
    tx_ids = _str_ids(tx_ids, "银行交易编号")
    if len(set(tx_ids)) != len(tx_ids):
        _fail("请选择要补进这个核对组的银行交易。")
    bank = [tx_map.get(key) for key in tx_ids]
    if not all(bank):
        _fail("交易不存在，请刷新后重选。", 409)
    claimed = {key for g in model.get("groups") or [] for key in g.get("bank") or []}
    if any(t["id"] in claimed for t in bank):
        _fail("所选银行交易已被另一核对组占用，请先撤销原核对。", 409)
    if any(t.get("direction") not in ("IN", "OUT") for t in bank):
        _fail("含收付方向不明的银行交易，请先核实原始流水。")
    group_book_ids = {b.get("book_id") for b in group.get("books") or [] if isinstance(b, dict)}
    if group.get("book_id") is not None:
        group_book_ids.add(group.get("book_id"))
    group_book_ids.discard(None)
    if any(bid not in model["can_write_books"] for bid in group_book_ids):
        _fail("没有这本账的写权限。", 403)
    if any(t["ownership"] == "CONFLICT" or t.get("has_legacy_voucher")
           or t.get("owner_book_id") not in (None, *group_book_ids) for t in bank):
        _fail("请先核实银行交易的归属冲突或既有凭证。", 409)
    if any(t["amount_cents"] is None or t["amount_cents"] <= 0 for t in bank):
        _fail("核对金额必须明确且大于零。")
    if payload.get("bank_snapshot") != [_bank_signature(t) for t in bank]:
        _fail("所选数据在操作期间发生变化，请刷新核实后重选。", 409)
    old_bank_signed = sum(
        _signed_tx_cents(t)
        for t in (group.get("bank_snapshot") or [])
        if isinstance(t, dict) and type(t.get("amount_cents")) is int
    )
    entry_signed = sum(
        _signed_entry_cents(e)
        for e in (group.get("entry_snapshot") or [])
        if isinstance(e, dict) and type(e.get("amount_cents")) is int
    )
    add_bank_signed = sum(_signed_tx_cents(t) for t in bank)
    new_bank_signed = old_bank_signed + add_bank_signed
    if new_bank_signed == 0 or (entry_signed != 0 and (new_bank_signed > 0) != (entry_signed > 0)):
        _fail("补入流水后银行净额与账面方向相反或为零，请核对后再选。")
    all_dirs = {t.get("direction") for t in (group.get("bank_snapshot") or []) if isinstance(t, dict)} \
        | {t["direction"] for t in bank}
    new_direction = next(iter(all_dirs)) if len(all_dirs) == 1 else "MIXED"
    amount = abs(new_bank_signed)
    entry_amount = abs(entry_signed)
    diff = amount - entry_amount
    books = _books(ctx)
    header_rows = _read_across(ctx, RECON_TABLE, books=books,
                               where={"card_id": int(card_id), "kind": "GROUP", "id": group_id})
    header = header_rows[0] if header_rows else None
    history = None
    if header and header.get("group_key"):
        hist_rows = _read_across(ctx, RECON_TABLE, books=books,
                                 where={"card_id": int(card_id), "kind": "HISTORY",
                                        "group_key": header["group_key"]})
        history = hist_rows[0] if hist_rows else None
    if not header or not history:
        _fail("这个核对组已撤销或不存在，请刷新后重选。", 409)
    updated = {**_recon_group(history),
               "direction": new_direction,
               "bank": list(group.get("bank") or []) + list(tx_ids),
               "bank_snapshot": list(group.get("bank_snapshot") or [])
               + [_bank_signature(t) for t in bank],
               "amount_cents": amount, "entry_amount_cents": entry_amount,
               "diff_cents": diff}
    if type(updated.get("root_id")) is not int:
        updated["root_id"] = header["id"]
    updated["books"] = _group_books(updated)
    claims = []
    for tx in bank:
        for source in tx["sources"]:
            claims.append({"id": -int(uuid4().hex[:13], 16), "kind": "CLAIM",
                           "root_id": group_id, "bank_row_id": source["row_id"],
                           "entry_id": None, "payload": {},
                           "card_id": int(card_id), "group_key": header["group_key"],
                           "book_id": header["book_id"]})
    # 占用行与 HISTORY 快照**同一事务**：并发撤销/合并时要么全落、要么全不落，
    # 不会留下「占用已落、快照没更新」的半组。
    try:
        ctx.data.top_up_recon_group(
            RECON_TABLE,
            header_book_id=header["book_id"],
            history_book_id=history["book_id"],
            history_id=history["id"],
            claims=claims, payload=updated)
    except HTTPException:
        raise
    except DBAPIError as exc:
        _claim_conflict(exc, "所选银行交易已被另一核对组占用；本次未写入，请刷新。")
    ctx.audit_write("sharedcard_group_topped_up")
    return {"id": group_id, "ok": True, "group": _group_view(updated)}

def _merge_groups(ctx: Ctx, card_id: int, payload: dict, model: dict):
    """**容缺组合并** —— 把多个容缺组（及可选的新分录/新流水）原子合并为一个更大的核对组。

    合并后的新组既可以直接核平（diff=0，或借贷自平转为 OFFSET），也可以继续保持容缺状态
    （diff≠0），后续照常支持补流水或再次合并。旧组的 GROUP 头与 CLAIM 在同一事务里删掉，
    HISTORY 快照原样留档。
    """
    raw_ids = payload.get("merge_group_ids")
    if not isinstance(raw_ids, list) or not raw_ids or len(raw_ids) > 200 \
            or any(type(item) is not int
                   or not DB_BIGINT_MIN <= item <= DB_BIGINT_MAX
                   for item in raw_ids) \
            or len(set(raw_ids)) != len(raw_ids):
        _fail("请提供不重复的待合并容缺组编号列表。")
    merge_ids = list(raw_ids)
    group_by_id = {int(g.get("id")): g for g in (model.get("groups") or []) if g.get("id") is not None}
    merge_groups = []
    for gid in merge_ids:
        group = group_by_id.get(gid)
        if not group:
            _fail("待合并的核对组已撤销或不存在，请刷新后重选。", 409)
        gap = group.get("diff_cents")
        if not isinstance(gap, int) or gap == 0:
            _fail("只有未核平的容缺组可以合并。")
        if group.get("direction") not in ("IN", "OUT", "MIXED") or not group.get("entry_snapshot"):
            _fail("只有含账面分录的容缺组可以合并。")
        merge_groups.append(group)

    tx_ids = payload.get("bank") if payload.get("bank") is not None else []
    entry_ids = payload.get("entries") if payload.get("entries") is not None else []
    if not isinstance(tx_ids, list) or not isinstance(entry_ids, list) \
            or any(not isinstance(k, str) for k in tx_ids) \
            or len(set(tx_ids)) != len(tx_ids):
        _fail("请选择不重复的银行交易或账面分录。")
    entry_ids = _db_ids(entry_ids, "账面分录编号")
    if len(set(entry_ids)) != len(entry_ids):
        _fail("请选择不重复的银行交易或账面分录。")

    existing_bank_ids: list[str] = []
    seen_bank: set[str] = set()
    existing_entry_ids: list[int] = []
    seen_entries: set[int] = set()
    for group in merge_groups:
        for tid in group.get("bank") or []:
            if tid not in seen_bank:
                seen_bank.add(tid)
                existing_bank_ids.append(tid)
        for eid in group.get("entries") or []:
            if eid not in seen_entries:
                seen_entries.add(eid)
                existing_entry_ids.append(eid)

    new_entry_ids = [eid for eid in entry_ids if eid not in seen_entries]
    new_tx_ids = list(tx_ids)

    if len(merge_ids) == 1 and not new_entry_ids:
        if not new_tx_ids:
            _fail("请选择至少两个容缺组，或同时勾选要并入的新凭证/银行流水。")
        return _top_up(ctx, card_id, {**payload, "group_id": merge_ids[0]}, model)

    tx_map = {t["id"]: t for t in model.get("transactions", [])}
    entry_map = {e["id"]: e for e in model.get("entries", [])}
    merge_id_set = set(merge_ids)
    claimed_bank = {key for g in (model.get("groups") or []) for key in (g.get("bank") or [])}
    claimed_other_entries = {
        key for g in (model.get("groups") or [])
        if int(g.get("id")) not in merge_id_set
        for key in (g.get("entries") or [])
    }

    new_bank = [tx_map.get(key) for key in new_tx_ids]
    if new_tx_ids and not all(new_bank):
        _fail("交易不存在，请刷新后重选。", 409)
    if any(t["id"] in claimed_bank for t in new_bank):
        _fail("所选银行交易已被另一核对组占用，请先撤销原核对。", 409)

    new_entries = [entry_map.get(key) for key in new_entry_ids]
    if new_entry_ids and (not all(new_entries) or any(not e.get("reference_ok") for e in new_entries)):
        _fail("无法取得唯一分录标识，请刷新后重选。", 409)
    if any(e["id"] in claimed_other_entries for e in new_entries):
        _fail("所选账面分录已被另一核对组占用，请先撤销原核对。", 409)

    if "bank_snapshot" in payload and payload.get("bank_snapshot") != [_bank_signature(t) for t in new_bank]:
        _fail("所选数据在操作期间发生变化，请刷新核实后重选。", 409)
    if "entry_snapshot" in payload:
        payload_entries = [entry_map.get(key) for key in entry_ids]
        if not all(payload_entries) or payload.get("entry_snapshot") != [_entry_signature(e) for e in payload_entries]:
            _fail("所选数据在操作期间发生变化，请刷新核实后重选。", 409)

    existing_bank = [tx_map.get(key) for key in existing_bank_ids]
    existing_entries = [entry_map.get(key) for key in existing_entry_ids]
    if (existing_bank_ids and not all(existing_bank)) or not all(existing_entries) \
            or any(not e.get("reference_ok") for e in existing_entries):
        _fail("待合并的容缺组已失效，请刷新后重选。", 409)

    all_bank = existing_bank + new_bank
    all_entries = existing_entries + new_entries
    all_bank_ids = existing_bank_ids + new_tx_ids
    all_entry_ids = existing_entry_ids + new_entry_ids
    if len(all_bank) + len(all_entries) > 5000:
        _fail("合并后的核对组条目过多（超过 5000 项）。")
    if any(t["amount_cents"] is None or t["amount_cents"] <= 0 for t in all_bank + all_entries):
        _fail("核对金额必须明确且大于零。")
    if any(t.get("direction") not in ("IN", "OUT") for t in all_bank):
        _fail("含收付方向不明的银行交易，请先核实原始流水。")
    if any(e.get("direction") not in ("DEBIT", "CREDIT") for e in all_entries):
        _fail("含借贷方向不明的账面分录，请先核实凭证。")

    shares = {}
    entry_signed_all = sum(_signed_entry_cents(e) for e in all_entries)
    if all_bank or entry_signed_all != 0:
        book_signed = {}
        for entry in all_entries:
            book_id = entry["book_id"]
            book_signed[book_id] = book_signed.get(book_id, 0) + _signed_entry_cents(entry)
        for book_id, val in book_signed.items():
            shares[book_id] = abs(val)
    else:
        for entry in all_entries:
            book_id = entry["book_id"]
            shares[book_id] = shares.get(book_id, 0) + abs(entry["amount_cents"])

    required_books = set(shares.keys())
    for group in merge_groups:
        if group.get("book_id") is not None:
            required_books.add(int(group["book_id"]))
        for item in group.get("books") or []:
            if isinstance(item, dict) and item.get("book_id") is not None:
                required_books.add(int(item["book_id"]))
    if any(book_id not in model["can_write_books"] for book_id in required_books):
        _fail("没有这本账的写权限。", 403)
    bid = min(shares, key=lambda book_id: (-shares[book_id], book_id))

    if any(t["ownership"] == "CONFLICT" or t.get("has_legacy_voucher")
           or t.get("owner_book_id") not in (None, *shares) for t in all_bank):
        _fail("请先核实银行交易的归属冲突或既有凭证。", 409)

    inherited_notes: list[str] = []
    for group in merge_groups:
        text = _text(group.get("note"))
        if text and text not in inherited_notes:
            inherited_notes.append(text)
    inherited_note = "；".join(inherited_notes)[:500]
    user_note = _text(payload.get("note"))[:500]

    if not all_bank:
        debit = sum(e["amount_cents"] for e in all_entries if e["direction"] == "DEBIT")
        credit = sum(e["amount_cents"] for e in all_entries if e["direction"] == "CREDIT")
        entry_signed = debit - credit
        if entry_signed == 0:
            amount, entry_amount, diff, direction = 0, debit + credit, 0, "OFFSET"
            note = user_note or "账面互抵：借方 %s，贷方 %s。" % (money(debit), money(credit))
        else:
            note = user_note or inherited_note
            if not note:
                _fail("合并后仍有容缺差额，请写明容缺原因再确认。")
            direction = "IN" if entry_signed > 0 else "OUT"
            amount, entry_amount, diff = 0, abs(entry_signed), -abs(entry_signed)
    else:
        bank_dirs = {t["direction"] for t in all_bank}
        bank_signed = sum(_signed_tx_cents(t) for t in all_bank)
        entry_signed = sum(_signed_entry_cents(e) for e in all_entries)
        if bank_signed == 0:
            if entry_signed != 0:
                _fail("合并后银行流水收支相抵净额为零，无法与非零账面分录配对，请核对后再选。")
        else:
            if entry_signed == 0:
                _fail("合并后账面分录借贷抵平净额为零，无法与非零银行净额配对。")
            if (bank_signed > 0) != (entry_signed > 0):
                _fail("合并后银行净额与账面净额方向相反，请核对后再选。")
        direction = next(iter(bank_dirs)) if len(bank_dirs) == 1 else "MIXED"
        amount = abs(bank_signed)
        entry_amount = abs(entry_signed)
        diff = amount - entry_amount
        note = user_note or inherited_note
        if diff and not note:
            _fail("合并后仍有容缺差额，请写明容缺原因再确认。")

    books = _books(ctx)
    header_rows = _read_across(ctx, RECON_TABLE, books=books,
                               where={"card_id": int(card_id), "kind": "GROUP",
                                      "id": {"in": merge_ids}})
    headers_by_id = {int(r["id"]): r for r in header_rows}
    keys = [r["group_key"] for r in header_rows if r.get("group_key")]
    hist_rows = (_read_across(ctx, RECON_TABLE, books=books,
                              where={"card_id": int(card_id), "kind": "HISTORY",
                                     "group_key": {"in": keys}})
                 if keys else [])
    history_by_key = {r.get("group_key"): r for r in hist_rows}
    delete_headers: list[tuple[int, int]] = []
    archived_groups: list[dict] = []
    for gid in merge_ids:
        header = headers_by_id.get(gid)
        if not header:
            _fail("待合并的核对组已撤销或不存在，请刷新后重选。", 409)
        delete_headers.append((int(header["id"]), int(header["book_id"])))
        hist = history_by_key.get(header.get("group_key"))
        if hist:
            archived_groups.append({**_recon_group(hist), "id": gid, "active": False})

    key = str(uuid4())
    root_id = -int(key.replace("-", "")[:13], 16)
    group = {
        "root_id": root_id, "key": key, "book_id": bid,
        "books": [{"book_id": book_id, "amount_cents": shares[book_id]}
                  for book_id in sorted(shares, key=lambda item: (-shares[item], item))],
        "bank": all_bank_ids, "entries": all_entry_ids,
        "amount_cents": amount, "entry_amount_cents": entry_amount, "diff_cents": diff,
        "note": note, "direction": direction, "created_at": datetime.now(timezone.utc).isoformat(),
        "merged_from": merge_ids,
        "bank_snapshot": [_bank_signature(t) for t in all_bank],
        "entry_snapshot": [_entry_signature(e) for e in all_entries],
    }
    records = [
        {"id": root_id, "kind": "GROUP", "root_id": None, "bank_row_id": None, "entry_id": None, "payload": {}},
        {"id": None, "kind": "HISTORY", "root_id": None, "bank_row_id": None, "entry_id": None, "payload": group},
    ]
    for tx in all_bank:
        for source in tx["sources"]:
            records.append({"id": None, "kind": "CLAIM", "root_id": root_id,
                            "bank_row_id": source["row_id"], "entry_id": None, "payload": {}})
    for entry in all_entries:
        records.append({"id": None, "kind": "CLAIM", "root_id": root_id,
                        "bank_row_id": None, "entry_id": entry["id"], "payload": {}})
    for record in records:
        if record["id"] is None:
            record["id"] = -int(uuid4().hex[:13], 16)
        record.update(card_id=int(card_id), group_key=key)

    try:
        ctx.data.replace_recon_groups(delete_headers, records, book_id=bid)
    except HTTPException:
        raise
    except DBAPIError as exc:
        _claim_conflict(exc, "所选银行交易或分录已被另一核对组占用；本次合并未写入，请刷新。")
    ctx.audit_write("sharedcard_groups_merged")
    return {
        "id": root_id,
        "ok": True,
        "group": _group_view(group),
        "replaced_group_ids": merge_ids,
        "archived_groups": archived_groups,
    }

def update_reconciliation(card_id: DbPathId, group_id: DbGroupId, payload: dict,
                          ctx: Ctx = Depends(ctx_dep)):
    """修改（添加 / 编辑 / 清空）生效核对组的说明。

    只更新 HISTORY 快照中的 ``note`` 字段，不改动金额、占用与分录/流水快照；
    返回更新后的核对组对象供页面原地打补丁，无需重拉整个工作台。
    """
    _require_caps()
    group_id = _group_id(group_id)
    _lock_card(ctx, card_id)
    _owned_card(ctx, card_id)
    if not isinstance(payload, dict) or "note" not in payload:
        _fail("请提供 note 字段。")
    raw_note = payload.get("note")
    if raw_note is not None and not isinstance(raw_note, str):
        _fail("说明必须是文本。")
    note = _text(raw_note)[:500]
    books = _books(ctx)
    found_group = _read_across(
        ctx, RECON_TABLE, books=books,
        where={"card_id": int(card_id), "kind": "GROUP", "id": int(group_id)},
    )
    header = found_group[0] if found_group else None
    if not header:
        _fail("此核对组已撤销或不存在。", 409)
    history = None
    if header.get("group_key"):
        found_hist = _read_across(
            ctx, RECON_TABLE, books=books,
            where={"card_id": int(card_id), "kind": "HISTORY",
                   "group_key": header["group_key"]},
        )
        history = found_hist[0] if found_hist else None
    if not history:
        _fail("此核对组已撤销或不存在。", 409)
    existing = _recon_group(history)
    group_book_ids = {
        int(b.get("book_id"))
        for b in (existing.get("books") or [])
        if isinstance(b, dict) and b.get("book_id") is not None
    }
    if existing.get("book_id") is not None:
        group_book_ids.add(int(existing["book_id"]))
    if header.get("book_id") is not None:
        group_book_ids.add(int(header["book_id"]))
    if history.get("book_id") is not None:
        group_book_ids.add(int(history["book_id"]))
    writable_books = {int(b["id"]) for b in books if b.get("can_write")}
    if any(bid not in writable_books for bid in group_book_ids):
        _fail("没有这本账的写权限。", 403)
    updated = {**existing, "note": note}
    if type(updated.get("root_id")) is not int:
        updated["root_id"] = int(group_id)
    updated["books"] = _group_books(updated)
    ctx.data.update(
        RECON_TABLE, history["id"], {"payload": updated},
        book_id=history["book_id"],
    )
    ctx.audit_write("sharedcard_group_note_updated")
    return {"id": int(group_id), "ok": True, "group": _group_view(updated)}

def revoke(card_id: DbPathId, group_id: DbGroupId, ctx: Ctx = Depends(ctx_dep)):
    _lock_card(ctx, card_id)
    _owned_card(ctx, card_id)
    group_id = _group_id(group_id)
    books = _books(ctx)
    # 跨账套精准按 id / group_key 查 2 行，替代全表扫描整张 sharedcard_recon。
    found_group = _read_across(
        ctx, RECON_TABLE, books=books,
        where={"card_id": int(card_id), "kind": "GROUP", "id": int(group_id)},
    )
    header = found_group[0] if found_group else None
    if not header:
        _fail("此核对组已撤销或不存在。", 409)
    history = None
    if header.get("group_key"):
        found_hist = _read_across(
            ctx, RECON_TABLE, books=books,
            where={"card_id": int(card_id), "kind": "HISTORY",
                   "group_key": header["group_key"]},
        )
        history = found_hist[0] if found_hist else None
    ctx.data.delete(RECON_TABLE, header["id"], book_id=header["book_id"])
    ctx.audit_write("sharedcard_group_revoked")
    revoked = None
    if history:
        revoked = {**_recon_group(history), "id": int(group_id), "active": False}
    return {"ok": True, "group": revoked}

def export_view(card_id: DbPathId, payload: dict, ctx: Ctx = Depends(ctx_dep)):
    """导出**工作台当前那张表里的行**（Excel）。

    **「当前那张表」= 页面筛选后的全部行，不是这一页的几行**：
    银行交易表按月份 / 方向 / 搜索 / 通道筛，账面表按期间 / 账套 / 搜索筛；
    分页只是看的方式，不是取数的口径 —— 导 8 行出来没有用处。

    **页面只送 id，服务器自己重算这些行**：金额、余额、归属、核对状态
    一律以服务器读回来的账为准 —— 客户端送来的数一个都不信。

    银行侧只算银行（``with_ledger=False``）：那一侧的列里没有账面金额。
    账面侧要算全量：分录本身来自明细账。
    """
    _require_caps()
    if "export_xlsx" in _SOFT_MISSING:
        _fail("宿主还没有提供「导出 Excel」的能力（%s），请升级宿主后再用。"
              % "、".join(_SOFT_MISSING), 503)
    kind = _text(payload.get("kind"))
    ids = payload.get("ids")
    if kind not in ("bank", "entry"):
        _fail("导出类型不对。")
    if not isinstance(ids, list) or not ids or len(ids) > 20000:
        _fail("请选择要导出的行。")
    if kind == "entry":
        ids = _db_ids(ids, "账面分录编号")
    else:
        ids = _str_ids(ids, "银行交易编号")
    if len(set(ids)) != len(ids):
        _fail("导出清单里有重复的行。")
    model = _live_workspace(ctx, card_id, with_ledger=(kind == "entry"), book_only=(kind == "entry"))
    names = _book_names(model.get("books") or [])
    groups = model.get("groups") or []
    tx_group, entry_group = {}, {}
    for group in groups:
        for key in group.get("bank") or []:
            tx_group[key] = group
        for key in group.get("entries") or []:
            entry_group[key] = group

    def voucher_label(group):
        """这一组配的是哪几张凭证 —— 「优尚 2024-09 记0002 4201.96」。"""
        if not group:
            return ""
        if not (group.get("entry_snapshot") or []) and group.get("direction") == "MIXED":
            return "银行收支互抵"
        parts = []
        for item in group.get("entry_snapshot") or []:
            if not isinstance(item, dict):
                continue
            book = names.get(item.get("book_id"), {}).get("name") or str(item.get("book_id"))
            amount = item.get("amount_cents")
            parts.append("%s %s %s %s" % (
                book, item.get("period") or "", item.get("voucher_no") or "",
                money(amount) if type(amount) is int else ""))
        return "；".join(part for part in parts if part.strip())

    def bank_label(group):
        """这一组配的是哪几笔银行流水 —— 「2024-09-12 12:20:46 收入 972.71」。"""
        if not group:
            return ""
        if not (group.get("bank_snapshot") or []):
            if group.get("direction") == "OFFSET":
                return "账面互抵"
            if group.get("diff_cents"):
                return "账面容缺（待补流水）"
        direction_label = {"IN": "收入", "OUT": "支出"}
        parts = []
        for item in group.get("bank_snapshot") or []:
            if not isinstance(item, dict):
                continue
            amount = item.get("amount_cents")
            parts.append("%s %s %s %s" % (
                item.get("tx_date") or "", item.get("tx_time") or "",
                direction_label.get(item.get("direction"), item.get("direction") or ""),
                money(amount) if type(amount) is int else ""))
        return "；".join(part for part in parts if part.strip())

    def group_amount(group):
        if not group:
            return ""
        books = group.get("books") or []
        if len(books) > 1:
            return "；".join("%s %s" % (names.get(item.get("book_id"), {}).get("name")
                                        or str(item.get("book_id")), money(item.get("amount_cents")))
                             for item in books)
        return money(group.get("amount_cents"))

    if kind == "bank":
        tx_map = {t["id"]: t for t in model.get("transactions", [])}
        picked = [tx_map[key] for key in ids if key in tx_map]
        if not picked:
            _fail("这些流水已经不在了，请刷新后重试。", 409)
        direction_label = {"IN": "收入", "OUT": "支出"}
        rows = []
        for tx in picked:
            group = tx_group.get(tx["id"])
            rows.append({
                "tx_date": _text(tx.get("tx_date")),
                "tx_time": _text(tx.get("tx_time")),
                "direction": direction_label.get(_text(tx.get("direction")), _text(tx.get("direction"))),
                # **amount_cents 已经是分** —— 别再过一遍 ``cents()``
                # （那个函数是把「元」换算成「分」的，过两遍会放大 100 倍）。
                "amount": money(tx.get("amount_cents") or 0),
                "balance": money(tx.get("balance_cents") or 0),
                "counterparty": _text(tx.get("counterparty")),
                "purpose": _text(tx.get("purpose")),
                "summary": _text(tx.get("summary")),
                "sources": len(tx.get("sources") or []),
                "owner": _owner_label(tx, group, names),
                "ownership": _text(tx.get("ownership")),
                "reconciled": "已核对" if group else "待核对",
                "group_amount": group_amount(group),
                "vouchers": voucher_label(group),
            })
        columns = [
            {"key": "tx_date", "title": "银行日期", "width": 12},
            {"key": "tx_time", "title": "时间", "width": 10},
            {"key": "direction", "title": "方向", "width": 8},
            {"key": "amount", "title": "金额", "width": 14, "numeric": True},
            {"key": "balance", "title": "交易后余额", "width": 14, "numeric": True},
            {"key": "counterparty", "title": "对方户名", "width": 20},
            {"key": "purpose", "title": "用途", "width": 18},
            {"key": "summary", "title": "摘要", "width": 20},
            {"key": "sources", "title": "来源份数", "width": 10},
            {"key": "owner", "title": "归属账套", "width": 16},
            {"key": "reconciled", "title": "核对状态", "width": 10},
            {"key": "group_amount", "title": "核对金额", "width": 14},
            {"key": "vouchers", "title": "对应凭证", "width": 46},
        ]
        sheet, filename = "银行交易", "%s_银行交易_%d笔.xlsx" % (
            _text((_card(ctx, card_id) or {}).get("name")) or "共享卡", len(rows))
    else:
        entry_map = {e["id"]: e for e in model.get("entries", [])}
        picked = [entry_map[key] for key in ids if key in entry_map]
        if not picked:
            _fail("这些分录已经不在了，请刷新后重试。", 409)
        rows = []
        for entry in picked:
            group = entry_group.get(entry["id"])
            rows.append({
                "book_name": names.get(entry.get("book_id"), {}).get("name", ""),
                "voucher_date": _text(entry.get("voucher_date")),
                "voucher_no": _text(entry.get("voucher_no")),
                "period": _text(entry.get("period")),
                "subject_code": _text(entry.get("subject_code")),
                "summary": _text(entry.get("summary")),
                "direction": "借方" if entry.get("direction") == "DEBIT" else "贷方",
                "amount": money(entry.get("amount_cents") or 0),
                "voucher_status": "已记账" if entry.get("voucher_status") == "POSTED" else "未记账",
                "reconciled": "已核对" if group else "待核对",
                "group_amount": group_amount(group),
                "bank_rows": bank_label(group),
            })
        columns = [
            {"key": "book_name", "title": "账套", "width": 18},
            {"key": "voucher_date", "title": "凭证日期", "width": 12},
            {"key": "voucher_no", "title": "凭证号", "width": 10},
            {"key": "period", "title": "账面期间", "width": 12},
            {"key": "subject_code", "title": "科目", "width": 10},
            {"key": "summary", "title": "摘要", "width": 26},
            {"key": "direction", "title": "方向", "width": 8},
            {"key": "amount", "title": "金额", "width": 14, "numeric": True},
            {"key": "voucher_status", "title": "凭证状态", "width": 10},
            {"key": "reconciled", "title": "核对状态", "width": 10},
            {"key": "group_amount", "title": "核对金额", "width": 14},
            {"key": "bank_rows", "title": "对应银行流水", "width": 46},
        ]
        sheet, filename = "账面分录", "%s_账面分录_%d笔.xlsx" % (
            _text((_card(ctx, card_id) or {}).get("name")) or "共享卡", len(rows))
    for bad in '\\/:*?"<>|':
        filename = filename.replace(bad, "_")
    return ctx.export_xlsx(filename, columns, rows, sheet_name=sheet)

