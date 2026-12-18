"""工具层的公共骨架：会话、主体、审计、错误。

**为什么要有这一层。**
各工具都要做同一串事：拿令牌主体、开数据库会话、判账套权限、翻异常成
结构化错误、写一条读取审计。若在每个工具里各写一遍，行为很容易漂移 ——
而其中任何一处漏掉「脱敏」或「鉴权」，就是一个**数据出口**。

所以这些事收在这里，工具本体只写业务。

**线程模型。**
MCP 的工具函数是**同步**函数，SDK 会在工作线程里跑它们
（``anyio.to_thread.run_sync``）。这正好：数据库是同步的 SQLAlchemy，
在工作线程里跑不占事件循环。

同步也意味着工具函数里可以直接用普通 ``with``，不需要 async/await 的
那一套。上下文用 ``threading.local`` 传 —— 一次工具调用的全部过程都在
同一个工作线程里，线程局部变量是这里最省事也最不会串的方式。

**异常怎么出去。**
工具函数抛出的异常会被 SDK 包成 ``UnexpectedToolError("Error executing tool
X")`` —— **原因不会给模型**。这对「不泄栈」是对的，但对「agent 能自我
修正」不够：agent 拿不到「期间不存在」还是「没有权限」的区别。

所以这里**不抛**：工具函数体里的异常被这一层接住，翻成
``CallToolResult(is_error=True)``，``structured_content`` 与文本内容都是
符合工具出参模型的 ``{caliber: "error", notes: [...], error: {code, message, ...}}``。
于是 agent 拿到的是一条**可自我修正的结构化回执**，而不是一句「执行工具失败」。
"""
from __future__ import annotations

import logging
import threading
import typing
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Annotated, Any, Callable, Iterator, Optional, TypeVar, Union

from mcp.server.mcpserver import Context
from pydantic import BaseModel, BeforeValidator, Field, GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.accounting.util import input_text
from app.core.config import settings
from app.core.db import SessionLocal, begin_repeatable_read
from app.core.deps import DB_INT_MAX

from app.mcp import registry
from app.mcp.audit import Timer
from app.mcp.artifacts import maybe_spill
from app.mcp.auth import McpPrincipal
from app.mcp.errors import McpAuthError, McpError, to_mcp_error
from app.mcp.memo import forget_session_memo
from app.mcp.years import YEAR_MAX, YEAR_MIN

log = logging.getLogger("cwq")

#: 出参模型的类型变量。``envelope`` 用它把「传入的模型类」与「返回的实例」
#: 的类型对上 —— 类型检查器能看出来调用处传错模型。
ModelT = TypeVar("ModelT", bound=BaseModel)


# --------------------------------------------------------------------- 参数契约
#
# 这些别名是**发布给 agent 的 JSON Schema 参数说明**。工具级 description 再详细，
# 调用方组参数时看的仍是字段级 schema；只在 docstring 里写字，客户端看不到。

BookId = Annotated[int, Field(description="账套 id")]
DbId = Annotated[int, Field(ge=1, le=DB_INT_MAX)]
BookRef = Annotated[Union[int, str], Field(
    description="账套 id 或名称/关键词（如 30 或 '星悦荟'）")]
OptionalBookRef = Annotated[Optional[Union[int, str]], Field(
    description="账套 id 或名称/关键词（可选）")]
BookRefs = Annotated[Optional[list[Union[int, str]]], Field(
    description="附加账套 id 或名称列表（逐本返回，不做跨账套合计）")]
SubjectId = Annotated[Optional[int], Field(
    description="科目 id（按会计年度区分，跨年不可混用）")]
class _LooseTextJsonSchema:
    """让 JSON Schema 与 ``BeforeValidator(input_text)`` 的运行时行为一致。

    部分 MCP 网关/客户端会在转发 ``tools/call`` 前按 ``inputSchema`` 校验入参，
    且会将形如数字的字符串（如 ``subject_code="122114"``）自动强转为整数/数字。
    若只挂 ``BeforeValidator`` 而不放开 schema，请求会在网关侧被拦成
    ``got integer``、到不了服务端。这里仅放开对外 JSON Schema 为
    ``string | number``，运行时仍由 ``BeforeValidator(input_text)`` + ``str``
    严格兜底（继续拒绝 ``bool`` / ``NaN`` / ``Inf`` / 数组 / 对象）。
    """

    def __get_pydantic_json_schema__(
        self, core_schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        schema = handler(core_schema)
        if schema.get("type") == "string":
            return {**schema, "type": ["string", "number"]}
        if isinstance(schema.get("type"), list) and "string" in schema["type"]:
            types = list(schema["type"])
            if "number" not in types:
                types.insert(types.index("string") + 1, "number")
            return {**schema, "type": types}
        any_of = schema.get("anyOf")
        if isinstance(any_of, list):
            has_number = any(
                isinstance(b, dict) and b.get("type") == "number"
                for b in any_of
            )
            new_any: list[Any] = []
            for b in any_of:
                new_any.append(b)
                if (
                    not has_number
                    and isinstance(b, dict)
                    and b.get("type") == "string"
                    and set(b.keys()) == {"type"}
                ):
                    new_any.append({"type": "number"})
            return {**schema, "anyOf": new_any}
        return schema


RequiredLooseText = Annotated[str, BeforeValidator(input_text), _LooseTextJsonSchema()]
LooseText = Annotated[Optional[str], BeforeValidator(input_text), _LooseTextJsonSchema()]
SubjectKeyword = Annotated[LooseText, Field(
    description="科目名称/编码子串（多个时自动合并）")]
Period = Annotated[Optional[str], Field(
    description="会计期间 YYYY-MM（如 2026-10）")]
FromPeriod = Annotated[Optional[str], Field(
    description="起始期间 YYYY-MM，或 'earliest'（自动定位账套首期）")]
PeriodCode = Period
DateStr = Annotated[Optional[str], Field(
    description="日期 YYYY-MM-DD")]
Year = Annotated[Optional[int], Field(
    ge=YEAR_MIN, le=YEAR_MAX,
    description="会计年度（默认账套当前在记年度）")]
YearValue = Annotated[int, Field(
    ge=YEAR_MIN, le=YEAR_MAX,
    description="会计年度")]
RequiredYear = Annotated[int, Field(
    ge=YEAR_MIN, le=YEAR_MAX,
    description="会计年度（必填）")]
Page = Annotated[int, Field(
    description="页码（从 1 起）")]
PageSize = Annotated[Optional[int], Field(
    description=f"每页条数（默认 50，上限 {settings.mcp_max_page_size}）")]

#: 明细/检索类工具不传 ``page_size`` 时的页长：只回前 20 条 + 全期 ``summary``，
#: 避免一次调用把上下文撑爆。**默认值写在签名里**（而不是在协议入口偷偷注入），
#: 这样发布出去的 schema 说的就是实际行为，``batch_query`` 也不用再抄一遍。
DETAIL_PAGE_SIZE = 20
DetailPageSize = Annotated[Optional[int], Field(
    description=f"每页条数（默认 {DETAIL_PAGE_SIZE}，上限 {settings.mcp_max_page_size}）")]

#: 协议注解由注册表按工具种类给出（``app/mcp/registry.py``），这里只是转出口。
READ_ONLY_ANNOTATIONS = registry.READ_ONLY_ANNOTATIONS
PROPOSAL_ANNOTATIONS = registry.PROPOSAL_ANNOTATIONS
ACCOUNTING_PROPOSAL_ANNOTATIONS = registry.ACCOUNTING_PROPOSAL_ANNOTATIONS
WRITE_ANNOTATIONS = registry.WRITE_ANNOTATIONS

#: 有些客户端（当前已知 Hermes）会丢掉 initialize 的 instructions，但工具
#: 描述会随 tools/list 一起进入模型上下文。把回答方式挂在这里，才不依赖客户
#: 端是否实现 optional 的 instructions 字段。
#:
#: **为什么要压到这么短。** 这段话从前挂在**每一个**工具的描述尾巴上（20 个
#: 工具就是 19 遍重复）；2026-12-09 起只挂一处（见 :data:`ANSWER_GUIDE_HOST`），
#: 短仍然是美德。完整版留在 ``server.INSTRUCTIONS``
#: 的「回答用户时：口径要用大白话讲」那一节里；这里是给丢 instructions 的
#: 客户端留的兜底，够用即可。
#:
#: **每一句都对应一条实测出来的错话**，删掉任何一句都会让某个已知的错误回答
#: 重新出现。所以压缩只删「同一个意思说了两遍」的部分，不删判据本身：
#: 两轮压缩：先删重复修辞（110KB → 104KB），再把举例与修饰语删掉，
#: 244 → 182 字符（666 → 500 字节）—— 23 份合计每次会话少约 3.8 KB。
#: ``test_mcp_optimizations_2026_12_04`` 逐个钉住六条判据，并锁住长度上限。
AGENT_ANSWER_GUIDE = (
    "【回复】只答所问（单值 1～2 句不画表），原样引述数字/日期/凭证号，不提内部字段名/id；"
    "结果不完整、截断或有口径差异时补一句提醒，带 artifact 时可调 read_artifact 或给链接。"
)

#: 回答要求**只挂在这一个工具**的说明尾巴上（2026-12-09 起）。
#:
#: **为什么不再每个工具挂一份。** 兜底的目的是让丢 ``instructions`` 的客户端
#: 也能看到这段话 —— 而 ``tools/list`` 是**整份**进模型上下文的，挂一份模型就
#: 看得到；挂 20 份只是同一段话重复 20 遍（约 2.6K 字符，工具清单的 8%），还
#: 稀释各工具说明的区分度。尾巴的引导语写明「适用于本服务全部工具」。
#:
#: **为什么挂在 ``global_search``。** 它是只读工具，任何账号、任何写开关组合下
#: 都不会被 ``tools/list`` 隐藏，而且排在清单第一个。
ANSWER_GUIDE_HOST = "global_search"

#: 宿主工具说明与回答要求之间的分隔（测试据此切出工具自己的说明）。
ANSWER_GUIDE_SEP = "\n\n回答要求（适用于本服务全部工具）："


def add_readonly_tool(server, fn, *, name: str, title: str,
                      description: Optional[str] = None) -> None:
    """注册一个只读工具。

    **工具说明只有一个来源：函数自己的 ``__doc__``。**

    ``mcp_tool`` 装饰器把 ``description`` 写进了 ``wrapper.__doc__``，所以
    对外说明就是那段装饰器参数。``description`` 这里只用于**自检**：显式传了
    就必须与 ``fn.__doc__`` 一致，不一致直接报错。

    **为什么必须这么严。** MCP SDK 取说明的规则是
    ``description or fn.__doc__ or ""``（``mcp/server/mcpserver/tools/base.py``）——
    **显式参数优先于 docstring**。所以一旦注册时另传一份说明，那份会**静默
    覆盖**装饰器里写好的说明。这类漂移必须从结构上堵死，不能靠人记得同步。

    **种类以注册表为准**（``app/mcp/registry.py``）：注册表里不是只读的工具
    走这个入口会直接报错 —— 注解、审计、``batch_query`` 白名单都按注册表推，
    注册入口与注册表说法不一，就是一处会被人看漏的分叉。
    """
    _register_tool(server, fn, name=name, title=title, description=description,
                   kinds=(registry.ToolKind.READ,))


def add_proposal_tool(server, fn, *, name: str, title: str,
                      description: Optional[str] = None) -> None:
    """注册一个**提案类**工具（落库提案元数据，或按策略直接执行账务动作）。

    注解按注册表里的种类给：``PROPOSAL`` 非破坏性，``ACCOUNTING`` 破坏性。
    """
    _register_tool(server, fn, name=name, title=title, description=description,
                   kinds=(registry.ToolKind.PROPOSAL, registry.ToolKind.ACCOUNTING))


def add_write_tool(server, fn, *, name: str, title: str,
                   description: Optional[str] = None) -> None:
    """注册一个**直接写业务数据**的工具（不是只读、可能破坏性、不幂等）。"""
    _register_tool(server, fn, name=name, title=title, description=description,
                   kinds=(registry.ToolKind.WRITE,))


def _register_tool(server, fn, *, name: str, title: str,
                   description: Optional[str],
                   kinds: tuple[registry.ToolKind, ...]) -> None:
    """注册工具的共同部分：注册表对账 + 说明同源校验 + 挂上去。"""
    spec = registry.spec_of(name)
    if spec.kind not in kinds:
        raise ValueError(
            f"工具 {name} 在注册表里是 {spec.kind.value}，却走了 "
            f"{'/'.join(k.value for k in kinds)} 的注册入口")
    doc = fn.__doc__ or ""
    if description is not None and description != doc:
        raise ValueError(
            f"工具 {name} 的 description 与函数 docstring 不一致 —— "
            "对外说明只认 docstring（装饰器的 description 参数），"
            "注册时另传一份会静默覆盖它。请两边引用同一个常量。"
        )
    server.add_tool(
        fn, name=name, title=title,
        description=(f"{doc}{ANSWER_GUIDE_SEP}{AGENT_ANSWER_GUIDE}"
                     if name == ANSWER_GUIDE_HOST else doc),
        annotations=registry.annotations_of(name),
    )


#: 一次工具调用期间的上下文。线程局部 —— SDK 在工作线程里跑同步工具，
#: 整个调用过程都在同一个线程内。
_state = threading.local()


@dataclass
class ToolContext:
    """一次工具调用的运行环境。"""

    db: Session
    principal: McpPrincipal
    request_id: str
    tool_name: str
    args: dict = field(default_factory=dict)
    result_count: Optional[int] = None
    elapsed_ms: Optional[int] = None
    #: 这次调用没成功时的错误码（与回给 agent 的 ``error.code`` 同一个）。
    #: 审计靠它回答「哪个工具在什么错误上反复失败」—— 没有它，失败与
    #: 「本来就不返回条数」在审计里长得一样。
    error_code: Optional[str] = None
    #: 失败那次**已经转换好**的错误。``mcp_tool`` 直接复用它回给 agent，
    #: 不再转换第二遍 —— ``to_mcp_error`` 对内部错误会 ``log.exception``
    #: 打一次完整栈，转两遍就是同一次失败打两遍。
    mcp_error: Optional[McpError] = None
    #: 这条会话是不是外层借给本次调用的（``batch_query`` 子调用）—— 借来的
    #: 不归本次调用关，见 :func:`shared_read_session`。
    shared_db: bool = False
    _db_released: bool = False

    def count(self, n: Optional[int]) -> None:
        """记下这次调用返回了多少行（写进审计）。"""
        self.result_count = n

    def release_db(self) -> None:
        """提前归还只读会话到连接池。

        写工具（如 ``modify_report``、共享卡写操作）需要独立写会话提交，
        在开第二条会话前先归还只读会话，避免单 worker 小连接池并发嵌套耗尽。
        """
        if self.shared_db:
            # 借来的会话不归本次调用关（外层整批还要用），但**连接要还**：回滚
            # 结束事务，会话就把连接交回池里，下次用时再取。不还的话，子调用
            # 接着开的写会话就是同一个请求同时攥两条连接（小池子并发会互等）。
            _rollback_shared(self.db, self.request_id, self.tool_name)
            return
        if self._db_released:
            return
        self._db_released = True
        try:
            self.db.rollback()
        except Exception:  # pragma: no cover
            log.warning("MCP 提前回滚只读会话失败 rid=%s tool=%s",
                        self.request_id, self.tool_name, exc_info=True)
        finally:
            self.db.close()


def current_tool_context(ctx: Optional[Context] = None) -> ToolContext:
    """取当前这次工具调用的上下文。

    拿不到 ⇒ 中间件没跑（不该发生）⇒ 当 401 处理。
    """
    tc = getattr(_state, "tc", None)
    if tc is None:
        raise McpAuthError("MCP 令牌无效或已失效")
    return tc


def request_id_of(ctx: Optional[Context]) -> str:
    """这次调用的请求号（与父应用 ``X-Request-ID`` 同一个）。

    父应用的 ``request_id_middleware`` 把号挂在了 ``request.state`` 上，
    而那与 MCP 子应用是**同一个 scope** —— 所以这里读得到。
    """
    if ctx is None:
        return "-"
    try:
        request = ctx.request_context.request
    except Exception:  # pragma: no cover - 防御
        return "-"
    if request is None:
        return "-"
    return getattr(request.state, "request_id", "-") or "-"


def _request_of(ctx: Optional[Context]):
    """取底层 HTTP 请求（工具靠它拿主体）。"""
    if ctx is None:
        return None
    try:
        return ctx.request_context.request
    except Exception:  # pragma: no cover
        return None


def principal_of(ctx: Optional[Context]) -> McpPrincipal:
    """取当前主体（由鉴权中间件挂在 scope 上）。"""
    from app.mcp.asgi import principal_from_request

    request = _request_of(ctx)
    if request is None:
        raise McpAuthError("MCP 令牌无效或已失效")
    return principal_from_request(request)


@contextmanager
def tool_context(ctx: Optional[Context], *, tool_name: str,
                 args: Optional[dict] = None,
                 snapshot: bool = False) -> Iterator[ToolContext]:
    """开一个数据库会话，跑完写审计，最后关会话。

    * 主体从请求的 scope 上取（鉴权中间件已经校验过）；
    * 审计用**独立会话、独立提交**写 —— 工具查询失败（事务已 aborted）
      也照样留痕；
    * 业务会话只读，结束一律回滚关闭，不提交任何业务改动；
    * 审计失败**不能**让整次调用失败：审计是可观测性，不是业务。
    * ``snapshot=True``（只读工具）：整次调用读同一张 REPEATABLE READ 快照，
      见 :func:`_begin_tool_transaction`。
    """
    principal = principal_of(ctx)
    request_id = request_id_of(ctx)

    shared = getattr(_state, "shared_db", None)
    db = shared if shared is not None else SessionLocal()
    tc = ToolContext(db=db, principal=principal, request_id=request_id,
                     tool_name=tool_name, args=dict(args or {}),
                     shared_db=shared is not None)
    timer = Timer()
    try:
        # 借来的会话若还在事务里，快照与超时都已就位（``SET LOCAL`` 管到事务
        # 结束）：整批子调用读的是 batch_query 开的同一张快照。
        if not tc.shared_db or not db.in_transaction():
            _begin_tool_transaction(db, snapshot=snapshot)
        yield tc
    except BaseException as exc:
        # 失败也必须在审计里看得出来。只记**错误码**，不记异常原文：
        # 原文里会夹带 PG 的表名、约束名与重复键的值（见 app/mcp/errors.py）。
        # 非 Exception（客户端中途断开带来的取消异常）没有错误码可言，
        # 单独记 cancelled —— 否则它会被当成一次成功。
        if isinstance(exc, Exception):
            tc.mcp_error = to_mcp_error(exc, request_id=request_id)
            tc.error_code = tc.mcp_error.code
        else:
            tc.error_code = "cancelled"
        raise
    finally:
        tc.elapsed_ms = timer.elapsed_ms
        # 工具只读，什么都不该提交；**先回滚再关闭业务会话**。查询在库层
        # 失败时（例如语句超时）PG 已把事务置为 aborted，回滚把连接恢复
        # 干净，也保证审计拿不到一个可提交的业务事务。
        if tc.shared_db:
            # 借来的会话不关；只在它可能已经「脏了」时回滚，让下一条子调用
            # 拿到干净的事务（见 :func:`_shared_session_tainted`）。
            if tc.error_code is not None or _shared_session_tainted(db):
                _rollback_shared(db, request_id, tool_name)
        elif not tc._db_released:
            tc._db_released = True
            try:
                db.rollback()
            except Exception:  # pragma: no cover - 连接断了也不能拖垮审计
                log.warning("MCP 工具会话回滚失败 rid=%s tool=%s",
                            request_id, tool_name, exc_info=True)
            finally:
                db.close()

        # 审计用**独立 Session/独立提交**（与 app/plugins/audit.py 的做法
        # 一致）。以前审计挂在与工具共用的 Session 上：工具查询一失败，
        # 那个事务已被 PG 置为 aborted，审计 INSERT 必然失败并被 rollback
        # 抹掉 —— 最该留痕的失败路径反而没有痕迹。
        if settings.mcp_audit_reads:
            _write_read_audit(principal, tool_name, tc)


@contextmanager
def shared_read_session(db: Session) -> Iterator[Session]:
    """在这段代码里，嵌套的工具调用**共用** ``db`` 这一条只读会话（``batch_query`` 用）。

    **为什么。** 每条子调用各开一条会话，就各付一遍：连接池取连接时的存活探测、
    ``BEGIN``、``SET LOCAL statement_timeout``、``ROLLBACK`` —— 四次往返；同一本账
    的授权、期间表、当前期间、科目目录版本号，也在每条子调用里各查一遍（会话内
    记忆随会话一起丢）。一批 8 条查同一本账时，这部分往返比查询本身还多。

    **错误隔离不变**：哪条子调用失败（或留下了未提交的改动、或把事务弄成
    aborted），它退出时就把共用会话回滚，下一条拿到干净的事务；回滚时连同会话内
    记忆一起清掉（记忆里的 ORM 对象已被回滚置为过期），之后按需整批重查。

    会话本身归调用方：这里不开也不关。
    """
    prev = getattr(_state, "shared_db", None)
    _state.shared_db = db
    try:
        yield db
    finally:
        _state.shared_db = prev


def _rollback_shared(db: Session, request_id: str, tool_name: str) -> None:
    """回滚共用会话，并丢掉它上面的会话内记忆（回滚把记忆里的 ORM 对象全置过期，
    见 :func:`app.mcp.memo.forget_session_memo`）。"""
    forget_session_memo(db)
    try:
        db.rollback()
    except Exception:  # pragma: no cover
        log.warning("MCP 共用会话回滚失败 rid=%s tool=%s",
                    request_id, tool_name, exc_info=True)


def _shared_session_tainted(db: Session) -> bool:
    """共用会话是否可能把状态带给下一条子调用。

    * 有未刷出的增删改（工具在内存里改了 ORM 对象的属性）—— 下一条子调用会从
      身份映射里拿到被改过的对象；
    * 连接上的事务已是 aborted（工具自己接住了一次库错误）—— 下一条的每条语句
      都会失败。
    """
    if db.new or db.dirty or db.deleted:
        return True
    if not db.in_transaction():
        return False
    try:
        from psycopg import pq

        raw = db.connection().connection.driver_connection
        return raw.info.transaction_status == pq.TransactionStatus.INERROR
    except Exception:  # pragma: no cover - 判不出来就当脏了：多一次回滚而已
        return True


def _write_read_audit(principal, tool_name: str, tc: ToolContext) -> None:
    """写一条 MCP 读取审计（走异步还是同步、撞外键怎么重写，都在 ``app/mcp/audit.py``）。"""
    from app.mcp.audit import record_read_audit

    record_read_audit({
        "request_id": tc.request_id,
        "principal": principal,
        "tool": tool_name,
        "book_id": tc.args.get("book_id"),
        "args": tc.args,
        "result_count": tc.result_count,
        "elapsed_ms": tc.elapsed_ms,
        "error_code": tc.error_code,
    })


def require_book(tc: ToolContext, book_id: int):
    """账套授权 + 账套存在（单次 JOIN 查询）。**每个带 book_id 的工具都要过这一道。**"""
    from app.mcp.auth import require_book as _require_book
    from app.mcp.compact import store_compact_book

    resolved = _require_book(tc.db, tc.principal, book_id)
    store_compact_book(int(resolved.id), getattr(resolved, "name", "") or "")
    return resolved


def resolve_book(tc: ToolContext, book: Union[int, str]):
    """解析账套 id 或名称关键词，并完成账套授权校验。"""
    from app.mcp.compact import store_compact_book
    from app.mcp.params import resolve_book_ref

    resolved = resolve_book_ref(tc.db, tc.principal, book)
    tc.args.setdefault("book_id", int(resolved.id))
    store_compact_book(int(resolved.id), getattr(resolved, "name", "") or "")
    return resolved


def resolve_book_with_link(tc: ToolContext, book: Union[int, str]):
    """解析账套 id 或名称关键词，并以单次授权查询返回 ``(book, link)``。"""
    from app.mcp.compact import store_compact_book
    from app.mcp.params import resolve_book_ref_with_link

    resolved, link = resolve_book_ref_with_link(tc.db, tc.principal, book)
    tc.args.setdefault("book_id", int(resolved.id))
    store_compact_book(int(resolved.id), getattr(resolved, "name", "") or "")
    return resolved, link


def resolve_books(tc: ToolContext, books: Optional[list[Union[int, str]]]):
    """批量解析账套 id 或名称关键词，并逐本完成账套授权校验。"""
    from app.mcp.params import resolve_book_refs

    return resolve_book_refs(tc.db, tc.principal, books)


def require_book_with_link(tc: ToolContext, book_id: int):
    """同 :func:`require_book`，但把授权行（``role``）一并带回。"""
    from app.mcp.auth import require_book_with_link as _require_book_with_link

    return _require_book_with_link(tc.db, tc.principal, book_id)


def _begin_tool_transaction(db: Session, *, snapshot: bool) -> None:
    """开本次工具调用的事务：只读工具带 REPEATABLE READ 快照，再挂语句超时。

    **快照在开事务时一并声明**（``BEGIN ISOLATION LEVEL REPEATABLE READ``），不走
    ``begin_repeatable_read`` 的「先回滚、再 ``SET TRANSACTION``」：会话刚开、还
    没有事务，没有可回滚的东西，那条路每次调用白付两次往返（外加一遍重挂超时）。
    隔离级别是连接上的执行选项，连接归还连接池时由 SQLAlchemy 复位。

    只读工具一次调用要跨科目、期初、分录、模板查好几轮；READ COMMITTED 下并发
    记账可能在两轮之间提交，一份结果里就混进两个时点的数。写工具保留各自的事务
    语义（它们另开写会话，自己决定隔离级别）。
    """
    if snapshot:
        if db.in_transaction():
            begin_repeatable_read(db)
        else:
            db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    _apply_statement_timeout(db)


def _apply_statement_timeout(db: Session) -> None:
    """给这次工具调用设一条**库层**的语句超时。

    为什么要有：agent 可能发出「跨 5 年 + 全科目 + 每页 200 条」这种把库
    跑满的请求。与其让它占住一个 worker 直到 nginx 超时（那是一次 180s/360s
    的连接占用），不如让**库**在服务端就把它掐掉。

    ``SET LOCAL`` 只在当前事务内有效 —— 事务一提交就没了，所以不会污染
    连接池里的下一条语句（连接归还后时区之类的会话状态仍然是我们自己钉的
    那一套，见 ``app/core/db.py``）。

    超时抛的是 PG 的 ``57014``（query_canceled），由
    ``app/mcp/errors.py`` 翻成一句可读的中文，而不是把 PG 原文回给 agent。
    """
    timeout_ms = int(getattr(settings, "mcp_statement_timeout_ms", 0) or 0)
    if timeout_ms <= 0:
        return
    try:
        db.execute(text(f"SET LOCAL statement_timeout = {int(timeout_ms)}"))
    except Exception:  # pragma: no cover - 兜底：设不上不该让整次调用失败
        log.warning("设置 statement_timeout 失败（不影响本次调用）",
                    exc_info=True)


def paging_block(*, page: int, requested: Optional[int], effective: int,
                 returned: int, total: int,
                 capped_by: Optional[str] = None) -> dict[str, Any]:
    """分页自描述（``schemas.Paging``）的一块。

    **为什么不让调用方自己从 page_size 推。** ``page_size`` 是「本页本来装
    多少」，返回体过大时内联列表会被截成前 N 条预览（``artifacts.maybe_spill``）
    —— 只给一个页长，agent 会把「内联 20 条」当成「页长 20」，翻页次数
    多算好几倍，还可能以为后面有一堆页没取。``returned`` 由 spill 那一步
    改成**真正内联的条数**。

    ``requested`` 是调用方给的值；没给时按服务端默认 50 记。
    当 ``requested`` 大于服务端实际采用的 ``effective`` 且未显式指定
    ``capped_by`` 时，自动标成 ``"max_page_size"``，保证所有分页工具口径一致。
    """
    try:
        wanted = int(requested) if requested is not None else 50
    except (TypeError, ValueError, OverflowError):
        wanted = 50
    eff = int(effective)
    if capped_by is None and wanted > eff:
        capped_by = "max_page_size"
    return {
        "page": int(page),
        "page_size_requested": wanted,
        "page_size_effective": eff,
        "returned": int(returned),
        "total": int(total),
        "has_more": int(page) * eff < int(total),
        "capped_by": capped_by,
    }


def envelope(model: type[ModelT], *, caliber: str,
             notes: Optional[list[str]] = None, **fields) -> ModelT:
    """统一的出参外壳，**并按模型校验形状**。

    每个工具的返回体都带 ``caliber``（口径标识）与 ``notes[]``（人话解释），
    让 agent 知道自己手里的数是在哪个口径下取出来的 —— 这两个字段是
    「agent 说错话」与「agent 说对话」的分界线。

    **为什么在这里就校验，而不是等 SDK 回包时再校验。**
    出参模型（``app/mcp/schemas.py``）是这份契约的**唯一**定义：它同时给出
    发布给 agent 的 JSON Schema、返回时的校验、以及 ``structuredContent``。
    校验放在工具内部（本函数），出参形状对不上时抛的是普通异常 ——
    于是被 ``mcp_tool`` 接住、翻成一条结构化错误给 agent；若等 SDK 回包
    那一层才校验，异常会绕过 ``mcp_tool``，变成客户端眼里的「工具崩了」。

    ``currency`` 由模型的默认值给出（``schemas.CURRENCY``），不在这里拼 ——
    「金额单位是什么」是出参契约的一部分，不该散在两个地方各写一遍。
    """
    payload: dict[str, Any] = {"caliber": caliber, "notes": list(notes or [])}
    payload.update(fields)
    return model(**payload)


def _count_of(result: Any) -> Optional[int]:
    """从一个出参里猜出「多少行」，直接读属性不触发整树 model_dump()。"""
    _COUNT_KEYS = ("items", "rows", "sources", "links", "series", "applied", "records")
    if isinstance(result, BaseModel):
        for key in _COUNT_KEYS:
            value = getattr(result, key, None)
            if isinstance(value, list):
                return len(value)
        return None
    if not isinstance(result, dict):
        return None
    for key in _COUNT_KEYS:
        value = result.get(key)
        if isinstance(value, list):
            return len(value)
    return None


def _output_model_of(fn: Callable[..., Any]) -> Optional[type[BaseModel]]:
    """工具的**出参模型**（函数的返回标注）。

    **为什么工具模块不许写 ``from __future__ import annotations``** ——
    有了那条，返回标注会变成字符串，这里就认不出来（`isinstance(ann, type)`
    为假）。出错时要靠它认出 detail 里哪些键是出参同名的诊断字段、该同时
    放到错误回执顶层（``errors.error_payload``）。

    字符串标注仍然尽量还原（``get_type_hints``），还原不了就返回 ``None``
    —— 那时错误回执只是不提升诊断键，信封本身照常。
    """
    ann = getattr(fn, "__annotations__", {}).get("return")
    if isinstance(ann, str):
        try:
            ann = typing.get_type_hints(fn).get("return")
        except Exception:  # pragma: no cover - 还原不了就按「没有出参模型」处理
            return None
    if isinstance(ann, type) and issubclass(ann, BaseModel):
        return ann
    return None


def mcp_tool(*, name: str, description: str = ""):
    """把一个工具函数注册成 MCP 工具。

    **被装饰的函数必须满足两条**：

    1. 有一个**类型标注为 ``Context``** 的参数 —— SDK 靠这个标注把 MCP
       上下文注进来（它不按参数名猜）；
    2. **不要在模块里写 ``from __future__ import annotations``** ——
       那会让注解变成字符串，而 SDK 解析注解时用的是**装饰器所在模块**的
       全局命名空间（``base.py``），不是工具模块的。注解是对象时没有
       这个问题。

    装饰器做四件事：

    * 兜住异常 ⇒ 翻成 ``CallToolResult(is_error=True)`` + 统一错误信封
      （``errors.error_payload``）；
    * 返回体过大时落文件、留预览（``artifacts.maybe_spill``）；
    * 开/关数据库会话、写读取审计；
    * 保留原函数的签名与注解（``functools.wraps``），让 SDK 生成出正确的
      JSON Schema。
    """

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        import functools

        output_model = _output_model_of(fn)

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            ctx = _pick_context(args, kwargs)
            request_id = request_id_of(ctx)
            tc = None
            try:
                with tool_context(ctx, tool_name=name, args=_call_args(kwargs),
                                  snapshot=name not in registry.WRITE_TOOLS) as tc:
                    prev_tc = getattr(_state, "tc", None)
                    _state.tc = tc
                    try:
                        result = fn(*args, **kwargs)
                    finally:
                        _state.tc = prev_tc
                    if tc.result_count is None:
                        tc.result_count = _count_of(result)
                    # maybe_spill 是纯内存序列化 + 磁盘 I/O，提前归还 DB 连接避免占用小连接池。
                    # 借来的会话（batch_query 子调用）不在这里还：下一条子调用接着用它，
                    # 一还就是一次回滚，整批共用的会话内记忆也跟着作废。
                    if not tc.shared_db:
                        tc.release_db()
                    # 返回体过大 ⇒ 落文件、留预览（见 app/mcp/artifacts.py）。
                    # 截断后的行数**不进审计**：审计记的是这次查到了多少行。
                    try:
                        result = maybe_spill(result, ctx=ctx, tool_name=name)
                    except Exception:  # 落盘失败不该把一次成功的查询变成错误
                        log.warning("MCP 大结果落文件失败（保持内联返回）",
                                    exc_info=True)
                    return result
            except Exception as exc:
                # ``tool_context`` 为了把错误码写进审计已经转换过一次，这里
                # 直接复用：再转一遍会让一次内部错误在日志里打两遍完整栈。
                error = ((tc.mcp_error if tc is not None else None)
                         or to_mcp_error(exc, request_id=request_id))
                log.info("MCP 工具失败 rid=%s tool=%s code=%s",
                         request_id, name, error.code)
                return error.to_result(output_model)

        wrapper.__name__ = name
        wrapper.__qualname__ = name
        wrapper.__doc__ = description or fn.__doc__ or ""
        return wrapper

    return decorator



def _pick_context(args: tuple, kwargs: dict) -> Optional[Context]:
    """从调用参数里找出 MCP 的 ``Context``。"""
    candidate = kwargs.get("ctx")
    if isinstance(candidate, Context):
        return candidate
    for value in args:
        if isinstance(value, Context):
            return value
    return None


def _call_args(kwargs: dict) -> dict:
    """工具入参（去掉 SDK 注入的 context）。"""
    return {k: v for k, v in kwargs.items() if k != "ctx"}


__all__ = [
    "ACCOUNTING_PROPOSAL_ANNOTATIONS",
    "AGENT_ANSWER_GUIDE",
    "ANSWER_GUIDE_HOST",
    "ANSWER_GUIDE_SEP",
    "BookId", "BookRef", "BookRefs", "DateStr", "DbId", "FromPeriod", "LooseText",
    "ModelT", "OptionalBookRef",
    "DETAIL_PAGE_SIZE", "DetailPageSize",
    "PROPOSAL_ANNOTATIONS", "Page",
    "PageSize", "Period", "PeriodCode",
    "READ_ONLY_ANNOTATIONS", "RequiredLooseText", "RequiredYear", "SubjectId", "SubjectKeyword",
    "ToolContext", "WRITE_ANNOTATIONS", "Year", "YearValue", "add_proposal_tool",
    "add_readonly_tool", "add_write_tool",
    "current_tool_context",
    "envelope", "mcp_tool", "paging_block", "principal_of", "request_id_of",
    "require_book", "require_book_with_link", "resolve_book", "resolve_book_with_link", "resolve_books",
    "shared_read_session", "tool_context",
]
