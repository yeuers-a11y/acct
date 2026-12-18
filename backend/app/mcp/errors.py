"""MCP 层的错误：分类、脱敏、以及给 agent 的结构化回执。

**为什么 MCP 层要自己写一套脱敏。**
父应用 ``main.py`` 的 ``dbapi_error_handler`` **不覆盖** MCP 子应用 ——
子应用是独立的一层 ASGI 栈，异常处理器是挂在父应用 ``app`` 上的，
父应用的处理器看不到子应用里冒出来的异常。于是 DB 异常原文（表名、列名、
约束名、重复键的值）会一路走到 agent 面前。

这份模块复刻 ``main.py`` 的同一套判据：

* **我们自己写的中文文案** ⇒ 可以回给 agent（那是给人看的提示）；
* **PG 自带的英文违例文案** ⇒ 换成一句脱敏提示（那是库结构）；
* **其它异常** ⇒ 一句「内部错误（请求号 X）」，原文只进服务端日志。

判据是「**有汉字、且不是 PG 的固定话术**」，而不是维护一张 sqlstate 白名单 ——
理由与 ``main.py`` 相同：sqlstate 是有限的几个，而**文案来源**才是真正
要管的东西。

**为什么"只看有没有汉字"不够**（审查补漏）：PG 的违例原文里会夹带中文
**数据**（重复键的值可能是凭证号「记0001」）。只判汉字的话，带着中文数据的
23505 原文（表名、约束名、**重复键的值**）会被当成自家提示原样回给 agent。
所以除了汉字，还要排除 PG 那几套固定英文模板（``_PG_VIOLATION_MARKERS``）。

**错误的形状。**
工具出错时回 ``CallToolResult(is_error=True)``，``structured_content``
是统一错误信封（:func:`error_payload`）：

* ``error.code``：机器可读的短标识（``forbidden`` / ``not_found`` / …），
  agent 可以据此分支；
* ``error.message``：中文、面向人、不含库结构；
* ``error.detail``：原始异常的摘要（类型名 + 消息 + 上下文），让「为什么
  出错」在回执里就看得到；
* ``caliber="error"`` + ``notes=[message]``：让回执**同时**满足
  「机器读 ``error``」与「人读 ``notes``」。

紧凑格式（默认）下出口再把它渲染成紧凑错误 JSON，并按错误类型补合法取值、
示例与可直接调用的 ``next``（``compact._render_error``）。

这样 agent 拿到的是一个**可自我修正**的结构化回执，而不是一段 500 或
一句堆栈。
"""
from __future__ import annotations

import json
import logging
import os
import traceback
from typing import Any, Optional

from fastapi import HTTPException
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, ValidationError

log = logging.getLogger("cwq")


class McpError(Exception):
    """MCP 工具错误。``code`` 给机器，``message`` 给人。"""

    code = "error"
    status_code = 400

    def __init__(self, message: str, *, code: Optional[str] = None,
                 status_code: Optional[int] = None, detail: Optional[dict] = None):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        self.detail = detail or {}

    def to_result(self, output_model: Optional[type[BaseModel]] = None) -> CallToolResult:
        """出错时的回执：``is_error=True``，结构体见 :func:`error_payload`。

        ``content`` 文本段放同一份 JSON，兼容不读 structuredContent 的客户端
        （紧凑格式下出口会把它换成紧凑错误 JSON，见 ``compact._render_error``）。
        ``output_model`` 只用来认出哪些 detail 键该同时放到顶层。
        """
        structured = error_payload(output_model, self.code, self.message, self.detail)
        return CallToolResult(
            # 只读取 content 的客户端也能拿到同一份结构化错误。
            # ``default=str``：错误路径**不能再抛** —— 载荷里万一有
            # 不可序列化的值，这里也要出得来。
            content=[TextContent(type="text",
                                 text=json.dumps(structured, ensure_ascii=False,
                                                default=str))],
            structured_content=structured,
            is_error=True,
        )


class McpAuthError(McpError):
    """令牌缺失/无效/已吊销/已过宽限期/用户停用。

    **不区分具体原因** —— 「不存在」「已吊销」「已过宽限期」回一样的文案，
    否则一个能猜的接口就成了令牌状态的探测器。
    """

    code = "unauthorized"
    status_code = 401


class McpForbiddenError(McpError):
    """没有该账套的访问权限。文案与 ``core/deps.py`` 逐字一致。"""

    code = "forbidden"
    status_code = 403


class McpNotSupportedError(McpError):
    code = "not_supported"
    status_code = 503


class McpNotFoundError(McpError):
    code = "not_found"
    status_code = 404


def no_periods_error() -> McpNotFoundError:
    """这本账**一个会计期间都没有** —— 是事实，不是调用方的参数错误。

    同一个事实有好几个出口（余额表、月度明细、明细账、收支趋势），从前各有
    各的写法：三处 ``bad_request``、一处 ``not_found``。``bad_request`` 会让
    agent 以为「换个参数就能查到」而去重试、去猜期间 —— 而这里根本没有期间
    可猜。
    """
    return McpNotFoundError(
        "该账套还没有会计期间：这本账还没有可查的账期，换参数也查不到"
        "（不是请求写法的问题）。")


class McpBadRequest(McpError):
    """入参不合法：格式不对、区间超限、科目跨年、枚举取值不在表里……

    **与 :class:`McpNotFoundError` 的分界是「换个参数有没有用」。**

    * ``bad_request`` —— 有可改的方向，文案就该给出那个方向：问的期间**不在
      账套的期间范围里**（那会列出「现有期间 X ~ Y」）、年度超出范围、区间
      超限、枚举取值打错。这些都是「换个参数再试」就能对的。
    * ``not_found`` —— 换参数也没用，账上就是没有：**整本账一个期间都没有**
      （见 :func:`no_periods_error`）、科目不存在、期间 id 不属于这本账。

    两边都用 ``bad_request`` 教过 agent 去重试一个根本不存在的东西 ——
    「这个账套还没有会计期间」从前就是 ``bad_request``。
    """

    code = "bad_request"
    status_code = 400


class McpRateLimited(McpError):
    code = "rate_limited"
    status_code = 429


class McpInternalError(McpError):
    code = "internal_error"
    status_code = 500


class McpTimeoutError(McpError):
    code = "query_timeout"
    status_code = 504


# --------------------------------------------------------------------- 出参形状

#: 出错时 ``caliber`` 填什么。
#:
#: 口径标识的语义是「这个数是在哪套口径下取出来的」。出错时根本没有数，
#: 所以填 ``error`` —— 这是一个**诚实**的值，而不是把某套口径的名字
#: 挂在一个没有数据的回执上。
ERROR_CALIBER = "error"


def error_payload(model_cls: Optional[type[BaseModel]], code: str, message: str,
                  detail: Optional[dict] = None) -> dict[str, Any]:
    """错误回执的结构体：``caliber="error"`` + ``notes=[message]`` + ``error={code,message,detail}``。

    ``detail`` 里与出参模型**同名**的键（``render_report`` 的 quality/checks/coverage）
    同时放到顶层 —— 顶层与 detail 说的是同一件事，读顶层的客户端也看得到诊断。

    **不再按出参模型给每个必填字段造占位值。** 那一套是为了让错误回执通过
    客户端按 outputSchema 做的校验（否则 ``-32602`` 吞掉真正的错误）；
    outputSchema 自 2026-11-18 起不随 ``tools/list`` 发布，没有客户端再拿它校验，
    而那些「类型对得上、值无害」的空串和 0 只会让人误以为是一份数据。
    """
    err: dict[str, Any] = {"code": code, "message": message}
    if detail:
        err["detail"] = detail
    payload: dict[str, Any] = {"caliber": ERROR_CALIBER, "notes": [message], "error": err}
    fields = getattr(model_cls, "model_fields", None) or {}
    for key, value in (detail or {}).items():
        if key in fields and key not in payload:
            payload[key] = value
    return payload


# --------------------------------------------------------------------- 脱敏

#: PG 自带约束违例的 sqlstate → 中文脱敏提示。
#:
#: 与 ``main.py`` 的 ``_generic_constraint_detail`` **同一张表、同一批文案** ——
#: 两处各写一份的话，改了一处忘了另一处，泄露就从那一处回来。
_GENERIC_CONSTRAINT_DETAIL = {
    "23505": "数据已存在或被引用（违反唯一性约束），请检查是否重复提交。",
    "23503": "引用了不存在的关联数据，请检查所选科目/账套是否仍然有效。",
    "23502": "必填字段缺失（违反非空约束）。",
    "23514": "数据不满足数据库层的业务约束，请检查输入内容。",
    "22001": "提交的内容超出了字段允许的长度，请缩短后再试。",
}

#: sqlstate → 4xx 的集合。与 ``main.py`` 同一份。
_CONSTRAINT_SQLSTATES = ("23514", "23505", "23503", "23502", "22001")

#: PG 的「语句超时」sqlstate。
#:
#: 工具调用设了 ``statement_timeout``（``mcp_statement_timeout_ms``），慢
#: 查询会在**库层**被掐掉。PG 抛的是 ``57014``（query_canceled），原文是
#: 「canceling statement due to statement timeout」—— 那是 PG 的话，而且
#: 带上了具体时长；这里换成一句中文，让 agent 知道是「太慢了，缩小区间
#: 再试」而不是「系统出错了」。
_QUERY_CANCELED = "57014"


#: PG 自己的违例话术。**只要命中一条，就不是「我们自己写的中文护栏」** ——
#: 哪怕它夹带了中文**数据**（凭证号「记0001」、摘要都会是中文）。
#:
#: 这些是 PG 固定的几套英文模板（唯一/外键/非空/CHECK/超长），不是我们写的
#: 散文，所以判据是稳定的。
#:
#: **为什么不能只看「有没有汉字」**（审查补漏）：PG 的违例原文里会夹带中文
#: **数据**，于是「含中文 ⇒ 是我们写的」这个判据会被骗过 —— 带着中文数据的
#: 23505 原文（表名、约束名、**重复键的值**）会被当成自家提示原样回给 agent。
#: 与 ``main.py`` 的同一套判据保持一致。
_PG_VIOLATION_MARKERS = (
    "violates",                 # violates unique/foreign key/check/not-null constraint
    "duplicate key value",      # 23505
    "detail:",                  # PG 的 DETAIL 行
    "key (",                    # DETAIL 里的 Key (col)=(val)
    "is not present in table",  # 23503
    "null value in column",     # 23502
    "value too long for type",  # 22001
    "row for relation",         # 23514
)


def _is_own_guardrail_text(message: str) -> bool:
    """这句违例文案是不是**我们自己写的中文护栏文案**。

    判据：**有汉字**（我们自己写的提示都是中文）**且不是 PG 的固定话术**。

    ``db_init.sql`` 里的 ``RAISE EXCEPTION '已记账的凭证不允许删除'`` 有汉字
    ⇒ 是写给人看的提示；PG 自带的 ``duplicate key value violates unique
    constraint "uq_..."`` 没有汉字 ⇒ 里面带的是**库结构**，不能回给 agent。

    **但 PG 的原文里也会夹带中文数据**（重复键的值可能是凭证号「记0001」），
    所以光看"有没有汉字"不够 —— 还要排除 PG 那几套**固定英文模板**。
    """
    if not any("一" <= ch <= "鿿" for ch in message):
        return False
    lowered = message.lower()
    return not any(marker in lowered for marker in _PG_VIOLATION_MARKERS)


def _generic_constraint_detail(sqlstate: str | None) -> str:
    return _GENERIC_CONSTRAINT_DETAIL.get(
        sqlstate or "", "数据不满足数据库层的约束，请检查输入内容。")


def dbapi_to_mcp_error(exc: Exception, *, request_id: str = "-") -> McpError:
    """把数据库异常翻成一条**不含库结构**的 MCP 错误。

    与 ``main.py`` 的 ``dbapi_error_handler`` 同一个分流：

    * 约束类 sqlstate 且文案是**我们自己写的中文** ⇒ 400 + 原文；
    * 约束类 sqlstate 但文案是 PG 自带的 ⇒ 400 + 脱敏替身；
    * 其它 ⇒ 500 + 请求号，**不回原文**。
    """
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None)
    diag = getattr(orig, "diag", None)
    message = (getattr(diag, "message_primary", None) or str(orig)).strip()

    if sqlstate in _CONSTRAINT_SQLSTATES:
        log.warning("MCP 数据库约束拒绝 rid=%s sqlstate=%s %s",
                    request_id, sqlstate, message[:200])
        detail = (message[:500] if _is_own_guardrail_text(message)
                  else _generic_constraint_detail(sqlstate))
        return McpBadRequest(detail, code="constraint_violation")
    if sqlstate == _QUERY_CANCELED:
        log.warning("MCP 查询超时 rid=%s sqlstate=%s", request_id, sqlstate)
        return McpTimeoutError(
            "这次查询太慢，已经被服务端中止；请缩小查询区间或减少返回条数后重试",
            code="query_timeout")
    return internal_error(exc, request_id=request_id)


#: SQLAlchemy 的 DBAPIError 家族。判据用**类名**而不是 ``isinstance`` ——
#: 这一层刻意不 import sqlalchemy（工具模块要在没有 DB 依赖的环境里也能 import）。
_DBAPI_ERROR_NAMES = frozenset({
    "DBAPIError", "IntegrityError", "OperationalError", "ProgrammingError",
    "DataError", "InterfaceError", "InternalError", "NotSupportedError",
    "StatementError",
})


def _is_dbapi_error(exc: Exception) -> bool:
    return exc.__class__.__name__ in _DBAPI_ERROR_NAMES


def _exception_summary(exc: Exception) -> str:
    """一句「原始异常」摘要：类型 + 消息 + 末尾几帧栈。

    **给的是能定位问题的信息，不是库结构。** 具体说：

    * **类型名**永远给（``ValidationError`` / ``KeyError`` / …）——它就是
      「哪一坏」的答案；
    * **消息**只在**不是数据库异常**时给 —— DB 异常的消息里含表名、列名、
      约束名，那是要脱敏的（见本模块 docstring）；
    * **栈**给末尾三帧，且**只给文件名**（不带绝对路径）—— 路径是部署
      细节，不该回给外部调用方，而「哪个文件第几行」已经足够定位。
    """
    parts = [type(exc).__name__]
    if _is_dbapi_error(exc):
        orig = getattr(exc, "orig", None)
        sqlstate = getattr(orig, "sqlstate", None)
        parts.append(f"sqlstate={sqlstate}" if sqlstate else "数据库异常")
    else:
        message = str(exc).strip()
        if message:
            parts.append(message[:500])
    frames = traceback.extract_tb(exc.__traceback__)
    if frames:
        parts.append("at " + " ← ".join(
            f"{os.path.basename(f.filename)}:{f.lineno} {f.name}"
            for f in frames[-3:]))
    return " | ".join(parts)


def internal_error(exc: Exception, *, request_id: str = "-") -> McpError:
    """兜底：一句脱敏提示 + 请求号。

    **服务端日志留全文；回给调用方的是「可定位」的摘要** ——
    异常类型、消息（非数据库异常时）与末尾几帧栈。

    为什么不给全文：数据库异常的原文含库结构，不能出站（见本模块
    docstring）。为什么不能什么都不给：只回一句「服务内部错误」的话，
    调用方（以及接这个接口的 agent）连「哪一坏」都不知道 —— 那正是
    ``-32602`` 吞掉原始异常之后最难受的地方。
    """
    log.exception("MCP 内部异常 rid=%s：%s", request_id, str(exc)[:500])
    return McpInternalError(
        f"服务内部错误（请求号 {request_id}），请联系管理员并提供该请求号",
        detail={"exception": _exception_summary(exc), "request_id": request_id},
    )


def _format_loc(loc: tuple) -> str:
    """把 Pydantic 的 loc 元组格式化成可读路径（如 operations[0].entries[1].amount）。"""
    parts: list[str] = []
    for seg in loc:
        if isinstance(seg, int):
            if parts:
                parts[-1] = f"{parts[-1]}[{seg}]"
            else:
                parts.append(f"[{seg}]")
        else:
            s = str(seg)
            # 跳过 Pydantic discriminated union 的内部模型名（如 DeleteVoucherOp）
            if s.endswith("Op") and s[0:1].isupper():
                continue
            parts.append(s)
    return ".".join(parts)


def _format_validation_error(exc: ValidationError) -> str:
    """把 Pydantic ValidationError 整理成简洁可读的中文入参提示（去掉英文 URL 噪音）。"""
    lines: list[str] = []
    errs = exc.errors()
    for err in errs[:12]:
        loc = _format_loc(err.get("loc") or ())
        etype = err.get("type") or ""
        msg = str(err.get("msg") or "")
        if msg.startswith("Value error, "):
            msg = msg[len("Value error, "):]
        if etype == "extra_forbidden":
            text = "不允许出现多余字段"
        elif etype == "missing":
            text = "缺少必填字段"
        elif etype == "union_tag_invalid":
            ctx = err.get("ctx") or {}
            text = (f"action={ctx.get('tag')!r} 不是可用动作，可选：{ctx.get('expected_tags')}"
                    if ctx.get("expected_tags") else f"无法识别的动作类型（{msg}）")
        elif etype == "union_tag_not_found":
            text = "缺少 action 字段（每个动作都要写明 action）"
        elif etype == "string_pattern_mismatch":
            last = str((err.get("loc") or ("",))[-1])
            if "period" in last:
                text = "须为 YYYY-MM（如 2026-09）"
            else:
                pattern = (err.get("ctx") or {}).get("pattern")
                text = f"格式不对（应匹配 {pattern}）" if pattern else msg
        elif etype == "literal_error":
            expected = (err.get("ctx") or {}).get("expected")
            text = f"取值不合法，允许：{expected}" if expected else msg
        elif etype == "list_type":
            text = "必须是数组"
        elif etype == "dict_type":
            text = "必须是对象"
        elif etype in ("int_parsing", "int_type"):
            text = "必须是整数"
        elif etype in ("float_parsing", "float_type", "decimal_parsing", "decimal_type"):
            text = "必须是合法数字"
        elif etype in ("bool_parsing", "bool_type"):
            text = "必须是布尔值（true/false）"
        elif etype == "string_type":
            text = "必须是字符串"
        elif etype == "string_too_short":
            min_len = (err.get("ctx") or {}).get("min_length")
            text = f"长度不能少于 {min_len} 个字符" if min_len is not None else "内容过短"
        elif etype == "string_too_long":
            max_len = (err.get("ctx") or {}).get("max_length")
            text = f"长度不能超过 {max_len} 个字符" if max_len is not None else "内容过长"
        elif etype == "greater_than_equal":
            ge = (err.get("ctx") or {}).get("ge")
            text = f"不能小于 {ge}" if ge is not None else msg
        elif etype == "greater_than":
            gt = (err.get("ctx") or {}).get("gt")
            text = f"必须大于 {gt}" if gt is not None else msg
        elif etype == "less_than_equal":
            le = (err.get("ctx") or {}).get("le")
            text = f"不能大于 {le}" if le is not None else msg
        elif etype == "less_than":
            lt = (err.get("ctx") or {}).get("lt")
            text = f"必须小于 {lt}" if lt is not None else msg
        elif etype in ("date_from_datetime_parsing", "date_parsing", "date_type"):
            text = "日期格式不正确，应为 YYYY-MM-DD"
        else:
            text = msg
        lines.append(f"{loc}：{text}" if loc else text)
    if len(errs) > 12:
        lines.append(f"……另有 {len(errs) - 12} 处参数校验错误")
    return "入参校验未通过：" + "；".join(lines) if len(lines) == 1 else (
        "入参校验未通过：\n" + "\n".join(f"- {line}" for line in lines)
    )


def to_mcp_error(exc: Exception, *, request_id: str = "-") -> McpError:
    """把**任何**异常映射成一条 MCP 错误。

    映射表：

    ==========================  ==========================================
    异常                        结果
    ==========================  ==========================================
    ``McpError``                原样（我们自己抛的，已经是脱敏过的）
    ``McpPeriodError``          400 + 原文（``caliber`` 抛的「期间/年度层面
                               的输入问题」，文案本身就是给人看的）
    ``HTTPException``           按状态码映射；``detail`` 是我们自己写的中文
    ``ValueError``              400 + 原文（``find_period`` / ``money``
                               / ``merge_by_code`` 抛的都是我们写的中文）
    ``DBAPIError``              走 ``dbapi_to_mcp_error``
    其它                        500 + 请求号
    ==========================  ==========================================

    **``McpPeriodError`` 为什么在这里收口。** ``caliber`` 里
    ``find_period_by_code`` / ``check_range`` / ``parse_date`` 抛的都是它，
    文案是「这个账套从 2026-03 起才有会计期间」这种**对 agent 有用**的话。
    不认它的话，一次「期间不存在」会变成 500 —— agent 拿到的只是一句
    「服务内部错误」，什么也改不了，只能重试或者放弃。
    """
    if isinstance(exc, McpError):
        return exc
    # **延迟导入**：``caliber`` 与本模块互不依赖模块级引用（``caliber`` 只在
    # 方法体里 ``from app.mcp.errors import McpBadRequest``），这里若改成
    # 模块级导入就多出一条环来的可能 —— 而它只在**运行时**需要一次。
    from app.mcp.caliber import McpPeriodError

    if isinstance(exc, McpPeriodError):
        # **带上原始异常**：``McpPeriodError`` 自己只存了文案，异常类型与
        # 抛出位置就丢了。调用方（尤其是 agent）看到「期间不存在」时需要能
        # 知道是哪个口径层的校验拦下来的 —— 那在 ``content`` 文本段里。
        err = exc.to_error()
        err.detail = {**(err.detail or {}),
                      "exception": _exception_summary(exc)}
        return err
    if isinstance(exc, HTTPException):
        detail = exc.detail if isinstance(exc.detail, str) else "请求不被允许"
        code = {
            401: "unauthorized",
            403: "forbidden",
            404: "not_found",
            400: "bad_request",
            409: "conflict",
            429: "rate_limited",
        }.get(exc.status_code or 400, "error")
        cls = {
            401: McpAuthError,
            403: McpForbiddenError,
            404: McpNotFoundError,
            429: McpRateLimited,
        }.get(exc.status_code or 400, McpBadRequest)
        return cls(detail, code=code, status_code=exc.status_code or 400)
    if isinstance(exc, ValidationError):
        friendly = _format_validation_error(exc)
        return McpBadRequest(friendly, detail={"exception": friendly})
    if isinstance(exc, ValueError):
        # **ValueError 的消息是我们自己写的中文**（``find_period_by_code`` /
        # ``merge_by_code``），可以原样回给调用方。
        detail = {"exception": _exception_summary(exc)}
        return McpBadRequest(str(exc), detail=detail)
    # SQLAlchemy 的 DBAPIError 家族。
    if _is_dbapi_error(exc):
        return dbapi_to_mcp_error(exc, request_id=request_id)
    return internal_error(exc, request_id=request_id)


__all__ = [
    "ERROR_CALIBER", "McpAuthError", "McpBadRequest", "McpError",
    "McpForbiddenError", "McpInternalError", "McpNotFoundError", "McpNotSupportedError", "McpTimeoutError",
    "McpRateLimited", "dbapi_to_mcp_error", "error_payload", "no_periods_error",
    "internal_error", "to_mcp_error",
]
