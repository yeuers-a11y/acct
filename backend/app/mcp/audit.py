"""MCP 读取审计。

**为什么需要它。**
现有 HTTP 读接口**一律不写审计** —— 这在本仓是有意的（审计表存的是被删/
被改凭证的完整快照，读操作不进那里）。但外部 agent 批量拉取账套数据，
在现有审计体系里**完全不可见**：谁在拉、拉了什么、什么时候拉的，一概没有。

令牌**永不过期** ⇒ 泄漏窗口是无限的 ⇒ 吊销是唯一的事后手段，而审计是
唯一能看出「谁在用、查了什么」的线索。所以 MCP 读调用**全部留痕**。

**只记标识与结果，不记数据本体。**
形态参照 ``app/plugins/audit.py``：记 token / 用户 / 账套 / 工具名 / 关键
入参 / 结果行数 / 耗时 / 成功与否与错误码。**不记返回的金额、科目名、凭证内容** ——
审计表会被备份、被运维看，而 MCP 拉回来的正是账套数据本身。

写审计用独立提交（``app/plugins/audit.py`` 的 ``failure`` 同样如此），
不能被业务操作的 rollback 吞掉。
"""
from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings

from app.mcp import registry
from app.mcp.auth import McpPrincipal

_AUDIT_BOOK_FK = "audit_log_book_id_fkey"


def is_missing_book_fk(exc: IntegrityError) -> bool:
    """只把「审计引用了不存在的账套」认成可清空外键的那一种错误。"""
    from app.accounting.util import constraint_name

    return constraint_name(exc) == _AUDIT_BOOK_FK

#: ``log_read`` 的 ``book_id_in_row`` 缺省值 —— 用来区分「没传」（跟
#: ``book_id`` 一样）与「显式置空」（审计行不挂账套）。
_SAME = object()

#: 允许记进审计的关键入参。**白名单**，不是黑名单 ——
#: 白名单之外的键一律不记，将来给工具加参数时不会顺手把内容带进审计。
AUDITABLE_ARGS = (
    "book", "books", "book_id", "book_ids", "book_keyword", "year", "years", "all_years",
    "period", "from_period", "period_code", "period_id",
    "from_period_code", "to_period_code", "date_from", "date_to",
    "from_date", "to_date", "subject_id", "subject_ids", "subject_code", "exact_code",
    "code_prefix", "code_prefixes", "path_prefix", "parent_code", "max_level",
    "only_leaf", "active_only", "brief", "include", "side", "source", "source_id",
    "keyword", "subject_keyword",
    "any_keyword", "query", "amount", "min_amount", "max_amount",
    "match_abs_amount", "scopes", "include_balance",
    "status", "row_status", "reconciled",
    "exclude_carry_forward", "group_by", "group_by_period",
    "group_scope", "entries_filter", "include_entries", "include_counterparty",
    "direction", "voucher_ids", "sort", "order", "fields",
    "granularity", "categories", "category", "template_code", "template_id",
    "allow_degraded", "page", "page_size", "limit", "offset", "as_of",
    "lookback_months", "subject_scope", "proposal_id",
    "card_id", "month", "tx_id", "tx_ids", "voucher_id", "voucher_no",
    "entry_ids", "group_id", "merge_group_ids", "action", "artifact_id", "field",
)

#: 入参值的最大长度。超长的一律截断 —— 入参是外部 agent 给的，
#: 不设上限就等于给审计表开了一个「往里塞大字符串」的口子。
MAX_VALUE_LEN = 120

#: 会**改数据**的工具（提议，或直接执行）。审计里它们不能自称「读取」——
#: 审计员按「谁让 AI 动过账」筛写类 action 时，靠的就是这一条
#: （业务动作本身另有 ``MCP_PROPOSE`` / ``MCP_EXECUTE`` 两条，
#: 与提案行同一个事务）。集合与 action 都由注册表推出（``app/mcp/registry.py``）。
WRITE_TOOLS = registry.WRITE_TOOLS


def _safe_args(args: Optional[dict]) -> dict:
    """挑出可以记的关键入参，并截断。"""
    if not args:
        return {}
    out: dict[str, Any] = {}
    for key in AUDITABLE_ARGS:
        if key not in args:
            continue
        value = args[key]
        if value is None or isinstance(value, (int, float, bool)):
            out[key] = value
            continue
        if isinstance(value, (list, tuple)):
            out[key] = [str(v)[:MAX_VALUE_LEN] for v in value][:20]
            continue
        out[key] = str(value)[:MAX_VALUE_LEN]
    return out


def log_read(db: Session, *, principal: McpPrincipal, tool: str,
             book_id: Optional[int] = None, args: Optional[dict] = None,
             result_count: Optional[int] = None,
             elapsed_ms: Optional[int] = None,
             error_code: Optional[str] = None,
             book_id_in_row: Any = _SAME) -> None:
    """记一条 MCP 读取审计。

    ``mcp_audit_reads`` 关掉时**什么都不做**（连事务都不开）。

    ``error_code`` 是失败那次调用回给 agent 的 ``error.code``；``None``
    表示这次成功了。审计里落成 ``ok`` + ``error_code`` 两个字段 ——
    「哪个工具在什么错误上反复失败」是改工具面时最硬的依据，而此前
    失败与否在审计里看不出来（``result_count`` 缺省也可能是一次正常的结果）。

    ``book_id_in_row`` 是**审计行那一列外键**要写的值，缺省与 ``book_id``
    一样；显式传 ``None`` 就是「这条审计不挂账套」。

    **为什么这两个值要分开。**
    ``audit_log.book_id`` 是指向 ``book.id`` 的外键，而 MCP 的 ``book_id``
    是 **agent 传进来的** —— 它可能是一个库里根本不存在的账套 id。
    撞外键时 INSERT 整条审计写不进去，**最该留痕的失败路径反而没有痕迹**。
    所以「请求里那个 id」与「外键列上那个 id」必须能分开：
    请求里那个 id 始终留在 ``after`` 里（JSON 列，没有外键），
    外键列则可以在必要时置空。
    """
    if not settings.mcp_audit_reads:
        return

    from app.accounting.audit_helper import log as audit_log

    user = SimpleNamespace(id=principal.user_id, username=principal.username)
    row_book_id = book_id if book_id_in_row is _SAME else book_id_in_row
    # 外键列是整型：agent 传了非整数的 book_id 时不能往这一列塞。
    if isinstance(row_book_id, bool) or not isinstance(row_book_id, int):
        row_book_id = None
    after = {
        "tool": tool,
        "book_id": book_id,
        "ok": error_code is None,
        "result_count": result_count,
        "elapsed_ms": elapsed_ms,
        "args": _safe_args(args),
    }
    if error_code is not None:
        after["error_code"] = error_code
    audit_log(
        db,
        action=registry.audit_action(tool),
        entity="mcp_token",
        entity_id=principal.token_id,
        user=user,
        book_id=row_book_id,
        # 说「写入调用」而不是「提议写入」：免身份验证的动作**当场就改了账**，
        # 这一条审计若写成「提议」，就等于把一次落库记成了没落库。
        detail=(f"MCP 写入调用：{tool}" if tool in WRITE_TOOLS
                else f"MCP 读取：{tool}"),
        after=after,
    )


class Timer:
    """量一次工具调用花了多久。

    用 ``time.perf_counter`` 而不是 ``time.time``：后者会被系统时钟调整
    （NTP 校时、夏令时）带着走，算出来的耗时可能是负的。
    """

    def __init__(self) -> None:
        self._start = time.perf_counter()

    @property
    def elapsed_ms(self) -> int:
        return int((time.perf_counter() - self._start) * 1000)


# --------------------------------------------------------------------- 异步批量读取审计
#
# 每次 MCP 只读调用都同步开事务 + WAL fsync 会在高并发下额外增加 2~10ms 延迟与连接池争抢。
# 这里提供轻量后台批处理线程：按批次（最多 32 条或 0.5 秒）在单事务里落库；
# 队列满时自动回退同步写，撞外键（IntegrityError）时按单条置空 book_id 重试，不丢审计。

import atexit
import logging
import queue
import threading

from sqlalchemy.exc import IntegrityError

from app.core.db import SessionLocal

_audit_log = logging.getLogger("cwq")
_AUDIT_QUEUE_MAX = 4096
_AUDIT_BATCH_SIZE = 32
_AUDIT_FLUSH_INTERVAL_S = 0.5

_audit_queue: "queue.Queue[Optional[dict[str, Any]]]" = queue.Queue(maxsize=_AUDIT_QUEUE_MAX)
_audit_worker_lock = threading.Lock()
_audit_worker_thread: Optional[threading.Thread] = None


def write_read_audit_sync(payload: dict[str, Any]) -> None:
    """同步写入单条 MCP 读取审计（撞 book_id 外键时置空重试一次）。"""
    request_id = payload.get("request_id", "-")
    kwargs = {
        "principal": payload["principal"],
        "tool": payload["tool"],
        "book_id": payload.get("book_id"),
        "args": payload.get("args"),
        "result_count": payload.get("result_count"),
        "elapsed_ms": payload.get("elapsed_ms"),
        "error_code": payload.get("error_code"),
    }
    try:
        with SessionLocal.begin() as audit_db:
            log_read(audit_db, **kwargs)
        return
    except IntegrityError as exc:
        if is_missing_book_fk(exc):
            _audit_log.warning(
                "MCP 读取审计的 book_id 在库里不存在，外键列置空重写 "
                "rid=%s tool=%s book_id=%s",
                request_id, kwargs["tool"], kwargs["book_id"],
            )
        else:
            _audit_log.exception(
                "MCP 读取审计写入撞到非账套外键约束 rid=%s tool=%s",
                request_id, kwargs["tool"],
            )
            return
    except Exception:  # pragma: no cover - 审计不该拖垮业务
        _audit_log.exception(
            "MCP 读取审计写入失败 rid=%s tool=%s", request_id, kwargs["tool"]
        )
        return

    try:
        with SessionLocal.begin() as audit_db:
            log_read(audit_db, book_id_in_row=None, **kwargs)
    except Exception:  # pragma: no cover - 审计不该拖垮业务
        _audit_log.exception(
            "MCP 读取审计写入失败（book_id 置空后仍失败）rid=%s tool=%s",
            request_id, kwargs["tool"],
        )


def _flush_batch(batch: list[dict[str, Any]]) -> None:
    if not batch:
        return
    if len(batch) == 1:
        write_read_audit_sync(batch[0])
        return
    try:
        with SessionLocal.begin() as audit_db:
            for item in batch:
                log_read(
                    audit_db,
                    principal=item["principal"],
                    tool=item["tool"],
                    book_id=item.get("book_id"),
                    args=item.get("args"),
                    result_count=item.get("result_count"),
                    elapsed_ms=item.get("elapsed_ms"),
                    error_code=item.get("error_code"),
                )
        return
    except IntegrityError as exc:
        if not is_missing_book_fk(exc):
            _audit_log.exception(
                "MCP 读取审计批量落库撞到非账套外键约束（批大小=%d）",
                len(batch),
            )
            return
        # 批次里有无效 book_id 时退回逐条写入，保证同批其余正常审计不丢失。
        for item in batch:
            write_read_audit_sync(item)
    except Exception:  # pragma: no cover
        _audit_log.exception("MCP 读取审计批量落库失败（批大小=%d）", len(batch))


def _audit_worker_loop() -> None:
    while True:
        # 空闲时阻塞等第一条，不轮询（从前每 0.5 秒空醒一次）；攒批的时限
        # 从拿到第一条开始算。
        first = _audit_queue.get()
        if first is None:
            _audit_queue.task_done()
            return
        batch = [first]
        deadline = time.monotonic() + _AUDIT_FLUSH_INTERVAL_S
        while len(batch) < _AUDIT_BATCH_SIZE:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                nxt = _audit_queue.get(timeout=remaining)
            except queue.Empty:
                break
            if nxt is None:
                _flush_batch(batch)
                for _ in batch:
                    _audit_queue.task_done()
                _audit_queue.task_done()
                return
            batch.append(nxt)
        try:
            _flush_batch(batch)
        finally:
            for _ in batch:
                _audit_queue.task_done()


def _ensure_audit_worker() -> None:
    global _audit_worker_thread
    if _audit_worker_thread is not None and _audit_worker_thread.is_alive():
        return
    with _audit_worker_lock:
        if _audit_worker_thread is not None and _audit_worker_thread.is_alive():
            return
        t = threading.Thread(
            target=_audit_worker_loop,
            name="mcp-read-audit-worker",
            daemon=True,
        )
        t.start()
        _audit_worker_thread = t


def enqueue_read_audit(payload: dict[str, Any]) -> None:
    """将一条 MCP 读取审计推入后台批处理队列；队列满时同步落库防丢。"""
    _ensure_audit_worker()
    try:
        _audit_queue.put_nowait(payload)
    except queue.Full:
        _audit_log.warning("MCP 读取审计队列已满，退回同步写入 tool=%s", payload.get("tool"))
        write_read_audit_sync(payload)


def record_read_audit(payload: dict[str, Any]) -> None:
    """记一条 MCP 读取审计：开关、走异步队列还是同步直写，只在这里判。

    工具（``tools/base.py``）与资源（``resources.py``）都从这里进。生产默认异步
    批量落库；单测环境（``PYTEST_CURRENT_TEST``）同步直写，保证审计查询用例即时可见。
    ``mcp_audit_reads`` 关掉时什么都不做。
    """
    if not settings.mcp_audit_reads:
        return
    import os

    if (bool(getattr(settings, "mcp_audit_reads_async", True))
            and not os.environ.get("PYTEST_CURRENT_TEST")):
        enqueue_read_audit(payload)
    else:
        write_read_audit_sync(payload)


def flush_read_audit(timeout: float = 5.0) -> None:
    """等待后台队列中的审计全部落库（用于进程退出或单测显式同步）。"""
    deadline = time.monotonic() + max(0.0, float(timeout))
    while _audit_queue.unfinished_tasks > 0 and time.monotonic() < deadline:
        time.sleep(0.01)


atexit.register(flush_read_audit)


__all__ = [
    "AUDITABLE_ARGS", "Timer", "WRITE_TOOLS",
    "enqueue_read_audit", "flush_read_audit", "log_read", "record_read_audit",
    "write_read_audit_sync",
]
