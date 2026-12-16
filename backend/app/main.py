"""FastAPI 入口。"""
from __future__ import annotations

import logging
import re
import sys
import time
import uuid
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler as fastapi_http_exception_handler
from fastapi.exception_handlers import (
    request_validation_exception_handler as fastapi_request_validation_handler)
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import Route

from app.api import (auth, bank_statements, books, dashboard, invoices, ledger,
                     mcp_admin, mcp_artifacts, mcp_proposals, mcp_tokens,
                     print_assets, print_invoice_assets, printing, reports,
                     scheduler, subjects, system, vouchers, warnings)
from app.core import warnlog
from app.core.config import detect_env, settings
from app.core.cors import cors_middleware_options
from app.core.db import get_db
from app.core.schema_version import assert_schema_ready
from app.periodic import api as periodic_api
from app.sharedcard import api as sharedcard_api
from app.taxdecl import api as taxdecl_api

log = logging.getLogger("cwq")

# PostgreSQL 的并发冲突与显式超时。它们表示这次事务没有做成、稍后可能成功，
# 不是服务端缺陷；对写请求也不能由基础设施偷偷重放，只能把「可重试」告诉
# 调用方，由用户或带幂等键的客户端决定是否再次提交。
_TRANSIENT_DB_SQLSTATES = frozenset({"40001", "40P01", "55P03", "57014"})


def configure_logging() -> None:
    """把日志级别钉在配置上，不看进程外面怎么配（审计 P3-14）。

    以前这里只有一句 ``log = logging.getLogger("cwq")``：级别完全由外部
    环境决定，而 root 上没有 handler 时 logging 的兜底是 WARNING ——
    于是 INFO 及以下全部静默丢弃。审计点名的「护栏 4xx 零日志」（P2-24）
    就是这么来的：那条日志不是没写，是写了也被级别过滤掉了。

    ``basicConfig`` 单独用是不够的：**root 上已经有 handler 时它是空操作**
    （gunicorn、uvicorn、systemd 都会先加），此时只有 level 参数被应用上，
    格式不生效、level 也常常不是我们想要的那一档。所以两件事都显式做。
    """
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        stream=sys.stderr,
    )
    logging.getLogger().setLevel(settings.log_level)

    # **再把格式钉到 root 已有的每一个 handler 上。**
    #
    # ``basicConfig`` 只在「root 一个 handler 都没有」时才按 ``format`` 建
    # handler；root 上已经有 handler 时它是**空操作**（只应用 level）。
    # 而本项目里 root 的那个 handler 是**别人装的**：MCP SDK 的
    # ``configure_logging()`` 调 ``basicConfig(format="%(message)s",
    # handlers=[...])``（``mcp/server/mcpserver/utilities/logging.py``），
    # 它发生在 ``app.main`` 的 import 链里、**早于本函数** ——
    # 于是这里的 format 从来没生效过。
    #
    # **后果（实测于 2026-11-24 的生产机）**：``api.err.log`` 里
    # **一行都没有时间戳**（``grep -c '^2026-'`` 是 0），整份日志没法按
    # 时间排。而「用户提示」这类留痕行的价值恰恰在于「什么时候发生的」——
    # 没有时间戳，下次复现了只能猜。
    fmt = logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
    for handler in logging.getLogger().handlers:
        handler.setFormatter(fmt)


configure_logging()


def api_docs_urls(env: str | None = None) -> dict[str, str | None]:
    """按环境决定要不要挂接口文档。**生产默认关**（审计 P1-7）。

    ``/openapi.json`` 不是一张无害的静态图片，它是一份完整的路由表 +
    每个接口的请求模型 + 每个字段的约束 —— 等于主动告诉未授权方
    「这个系统有哪些入口、各自要什么、哪些参数能传」。
    配合越权或鉴权漏挂，一份 schema 足以把「哪些接口没挂鉴权依赖」
    变成一条可批量自动化探测的清单。``/docs`` 还额外挂着 CDN 上的
    Swagger UI 资源，等于往外发请求。

    只用 ``detect_env`` 判定，与启动校验 / 健康检查同一个口径 ——
    出现「校验说你是 prod、文档却开着」这种自相矛盾的配置最难排查。
    写成「默认开、显式关」的话，默认值自己给自己开了免检（本项目
    在 JWT_SECRET 上已经吃过一次这个亏，见 app_env 字段注释）。
    """
    if detect_env(settings, env) in ("dev", "test"):
        return {"docs_url": "/docs", "redoc_url": "/redoc",
                "openapi_url": "/openapi.json"}
    return {"docs_url": None, "redoc_url": None, "openapi_url": None}


@asynccontextmanager
async def _lifespan(application: FastAPI):
    """应用的生命周期。

    **为什么从 ``@app.on_event`` 改成 lifespan。**
    ``on_event`` 在新版 FastAPI 已废弃，而 MCP 的 session manager **必须**
    在 lifespan 里进入：Starlette **不会**为被挂载的子应用跑它自己的
    lifespan（只有顶层 app 的 lifespan 会被执行），少了这一步，MCP 的第一个
    请求就会报「Task group is not initialized」。

    **顺序不能颠倒。**
    启动：配置校验 → schema 校验 → 插件运行时 → MCP session manager；
    关闭严格逆序：先停 MCP，再停插件。

    为什么配置校验必须先于碰库（P3-04）：反过来的话，进程会先把 schema
    建好、种子数据灌进去，再因为配置不合格退出 —— 库已经被改动过了，
    而运维看到的是「启动失败」。

    为什么 schema 只校验版本不执行 DDL（P3-01）：建表、改表的职责已经移交
    Alembic，版本对不上就拒绝启动，并打印该执行哪条命令。
    """
    from app.core.config import validate_production_settings

    validate_production_settings(settings)
    assert_schema_ready()

    # 后台解析任务随进程消失。启动时把上一进程遗留的「解析中」批次收尾成
    # 失败，用户能看到真实结果，而不是永远等一个已经不存在的任务。
    from app.invoice import service as invoice_service
    invoice_service.fail_interrupted_parses()
    try:
        from app.invoice import storage as invoice_storage

        invoice_storage.prune_stale_temps()
    except Exception:                       # noqa: BLE001 - 清理失败不挡启动
        log.warning("启动时清理过期发票临时文件失败（已忽略，不影响启动）",
                    exc_info=True)

    # **启动时先清一次日志类表。**
    #
    # 平时的清理由应用内调度器的 tick 驱动（见 app/maintenance.py）。但 tick
    # 需要外部调度服务每分钟调一次 `/api/scheduler/tick` —— 没配触发密钥的
    # 部署（应用调度器压根没启用）就永远没有 tick，于是那些表只增不减。
    # 启动时清一次保证「至少不无限长」。
    #
    # 放在 ``assert_schema_ready()`` 之后：表还不存在时清理只会报错，
    # 而那正是「schema 版本不对」该被启动自检挡下的场景。
    try:
        from app.maintenance import prune_log_tables_standalone

        pruned = prune_log_tables_standalone()
        if any(pruned.values()):
            log.info("启动时清理过期日志记录：%s",
                     {k: v for k, v in pruned.items() if v})
    except Exception:                       # noqa: BLE001 - 清理失败不挡启动
        log.warning("启动时清理过期日志记录失败（已忽略，不影响启动）", exc_info=True)

    stack = AsyncExitStack()
    try:
        endpoint = getattr(application.state, "mcp_endpoint", None)
        if endpoint is not None:
            # **每次启动都新建一套 MCP 服务。**
            # session manager（StreamableHTTPSessionManager）一个实例只能
            # run() 一次，lifespan 跑第二次就会抛「can only be called once
            # per instance」。生产里 uvicorn 的 reload 与 --workers 都是
            # 新进程（各自导入一次模块），不受影响；测试里每个 TestClient
            # 一次 lifespan，就会踩到 —— 把这条做成「每次建一套新的」，
            # 测试与生产就是同一条路径。
            from app.mcp.server import build_app

            mcp_server, mcp_asgi = build_app()
            application.state.mcp_server = mcp_server
            endpoint.set(mcp_asgi)
            await stack.enter_async_context(mcp_server.session_manager.run())
            _assert_mcp_mounted(application)
        yield
    finally:
        # 逆序关闭：先停 MCP 端点。
        endpoint = getattr(application.state, "mcp_endpoint", None)
        if endpoint is not None:
            endpoint.clear()
        await stack.aclose()


def _assert_mcp_mounted(application: FastAPI) -> None:
    """启动期自检：MCP 端点**真的挂上了**。

    计划 §5.5 建议的一条：挂载异常要在**启动期**暴露，而不是等外部 agent
    第一次调用时才发现 404 / 503 —— 那种故障的现场早就过去了（谁在什么时候
    用的哪个令牌都查不回来），而这里只要一行断言。

    「挂上了」有两层，缺一不可：

    1. ``/api/mcp`` 在路由表里（否则请求根本路由不到）；
    2. 端点里已经有一套**就绪**的 MCP 服务（否则回 503「服务尚未就绪」）。

    只在 MCP 启用时检查 —— ``MCP_ENABLED=false`` 时端点**本就不该存在**，
    那是配置意图，不是故障。
    """
    from app.mcp.asgi import MCP_PATH

    paths = {getattr(r, "path", None) for r in application.router.routes}
    if MCP_PATH not in paths:
        raise RuntimeError(
            f"MCP 端点没有挂上：{MCP_PATH} 不在路由表里。"
            "MCP_ENABLED 为 true 时它必须存在 —— 查 app.mcp.server.build_app "
            "是不是抛了异常，或 _mount_mcp 是不是没跑到。")
    endpoint = getattr(application.state, "mcp_endpoint", None)
    if endpoint is None or not endpoint.ready:
        raise RuntimeError(
            "MCP 端点没有就绪：lifespan 没有把 MCP 服务塞进端点，"
            "此时所有请求都会回 503「服务尚未就绪」。")


app = FastAPI(
    title="财务记账系统 API",
    description="多账套云财务记账系统。核心原则：唯一事实来源是凭证与分录，"
                "余额 / 账簿 / 报表 / 打印全部由同一套聚合引擎派生。",
    version="0.1.0",
    lifespan=_lifespan,
    **api_docs_urls(),
)

# CORS 的装配口径全在 app/core/cors.py 里（抽成纯函数是为了能单独测）。
# 这里只负责「算出来的参数装上去 / 不装」。
#
# 一句话版：**同源部署不装（默认）；前端放到别的源上时配 CORS_ALLOW_ORIGINS
# 才装。** 详细的为什么见 app/core/cors.py。
_cors_opts = cors_middleware_options(settings)
if _cors_opts is not None:
    app.add_middleware(CORSMiddleware, **_cors_opts)
    log.info("CORS 中间件已启用：allow_origins=%s", _cors_opts.get("allow_origins") or "（仅正则）")
else:
    # 生产：前端与 API 同源（都经 nginx 转发），不需要 CORS。
    # 留空而不是「装一个空白名单的中间件」—— 后者仍会让浏览器多跑一轮预检。
    log.info("CORS 中间件未启用（环境=%s）：生产应由 nginx 同源提供前后端；"
             "前端要放到别的源上时设 CORS_ALLOW_ORIGINS", detect_env(settings))


# 外部请求号原样透传，只认这几种字符、限长 64。
#
# 透传而不是一律自造：前端 / 网关 / 采集链路已经把同一条链路的请求串起来了，
# 后端再另起一个号，前端报障时两边对不上号。过滤是为了不让任意长、任意字符的
# 头进日志 —— 它是**要被人读、被人搜、可能被人抄进工单**的字段。
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _request_id(request: Request) -> str:
    rid = request.headers.get("x-request-id", "")
    if _REQUEST_ID_RE.match(rid):
        return rid
    return uuid.uuid4().hex[:16]


from app.api import bootstrap as bootstrap_api


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    """给每个请求发一个号，并贯穿到响应头与日志（审计 P2-24）。

    为什么必须有号：一次 500 之后，用户手里只有一句「页面打不开」，
    服务端日志里是几百上千行并发请求 —— 没有号根本对不上是哪一行。
    有了号，用户截图里的那串字符就能在日志里定位到唯一一条。

    ``request.state`` 落在 scope 上，所以中间件里写的号，异常处理器里读得到
    （异常处理器与路由共享同一个 Request scope）。
    """
    rid = _request_id(request)
    request.state.request_id = rid
    scheduler_tick = request.scope.get("path", "").rstrip("/") == "/api/scheduler/tick"
    if scheduler_tick:
        token = request.query_params.get("key", "")
        request.state.scheduler_token = token if len(token) <= 256 else ""
        # The trigger credential is accepted in the URL for external cron services,
        # but must not be retained in ASGI access logs or downstream request metadata.
        request.scope["query_string"] = b""
        request.__dict__.pop("_url", None)
        request.__dict__.pop("_query_params", None)
    started = time.perf_counter()
    response = await call_next(request)
    response.headers["X-Request-ID"] = rid
    if scheduler_tick:
        response.headers["Cache-Control"] = "no-store"
    # 慢请求留痕（2026-11-08）。**没有这一行，「流畅」就没法回答** ——
    # 服务是 ``--no-access-log`` 起的，nginx 的 log_format 里也没有
    # ``$request_time``，于是一次 3 秒的请求和一次 30 毫秒的请求在日志里
    # 长得一模一样。生产上那次「点保存卡十几秒」最后只能靠时间戳猜。
    #
    # 只记路径不记查询串（令牌在那个 tick 端点里走 query，已在上面抹掉）。
    # 阈值而不是全量：全量会让日志从「查问题时有用」变成「平时没人看」。
    #
    # **这不含排队时间**：``--limit-concurrency`` 排在上游，请求进到进程
    # 才开始计时。所以它是「处理慢」的判据，不是「用户等了多久」的判据。
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    if elapsed_ms >= settings.slow_request_ms:
        log.warning("慢请求 %.0fms %s %s id=%s", elapsed_ms,
                    request.method, request.scope.get("path", ""), rid)
    return response

for r in (auth.router, system.router, scheduler.router, books.router, subjects.router, vouchers.router, invoices.router,
          ledger.router, dashboard.router, reports.router, printing.router, print_assets.router,
          print_invoice_assets.router, mcp_admin.router,
          mcp_tokens.router, mcp_proposals.router, mcp_artifacts.router,
          bank_statements.router, bank_statements.rules_router,
          bank_statements.profiles_router, bank_statements.config_router,
          sharedcard_api.router, periodic_api.router, taxdecl_api.router,
          bootstrap_api.router, warnings.router):
    app.include_router(r)


def _mount_mcp(application: FastAPI) -> None:
    """把 MCP 只读服务挂到 ``/api/mcp``。

    **为什么用 ``Route`` 而不是 ``app.mount("/api/mcp", ...)``。**
    Starlette 的 ``Mount`` 要求路径带尾斜杠：``/api/mcp`` 本身**不匹配**，
    会落到 ``redirect_slashes`` 变成 307。对 MCP 客户端来说，一次 POST 的
    307 跳转是「能不能跟上取决于这个客户端的实现」的赌注。所以这里用一条
    精确的 ``Route("/api/mcp")``，路径改写交给 ``app/mcp/asgi.py`` 的适配器。

    **为什么端点必须在 ``/api/`` 前缀下。**
    ``deploy/nginx/cwq.conf`` 的 ``location /`` 是前端回退
    （``try_files … /index.html``）—— 端点挂在 ``/api/`` 外面会被回退成
    HTML，故障表现是「协议解析失败」而不是 404，排查成本高。

    **挂载失败要当场暴露。**
    建子应用时出错（工具签名有问题、SDK 接口对不上）会让启动期直接失败，
    而不是留一个「服务起来了但 MCP 500」的半死状态。
    """
    if not settings.mcp_enabled:
        log.info("MCP 只读服务未启用（MCP_ENABLED=false）：%s 不存在", "/api/mcp")
        return

    from app.mcp.asgi import MCP_PATH, McpEndpoint

    # 挂的是**可换代的壳**：lifespan 每次启动时新建一套 MCP 服务塞进去。
    # （session manager 一个实例只能 run() 一次，理由见 _lifespan 的注释。）
    endpoint = McpEndpoint()
    application.state.mcp_endpoint = endpoint
    application.router.routes.append(Route(MCP_PATH, endpoint=endpoint))
    log.info("MCP 只读服务已挂载：%s（stateless Streamable HTTP）", MCP_PATH)


_mount_mcp(app)


def _is_own_guardrail_text(message: str) -> bool:
    """这句违例文案是不是**我们自己写的中文护栏文案**。

    **两个条件都要满足**（审查 L-01）：

    1. **里面有没有汉字** —— 我们写的护栏（``db_init.sql`` 里的
       ``RAISE EXCEPTION '已记账的凭证不允许删除'``）是中文；PG 自带的
       违例文案是英文的，里面带的是**表名与约束名**，是库结构。
    2. **里面有没有 PG 自己的话术**（``violates`` / ``duplicate key
       value`` / ``DETAIL:`` / ``Key (`` …）—— **这一条是补上的漏洞**。

    为什么第 1 条单独不够：PG 的违例文案里**会夹带数据**，而数据可能是
    中文的 —— 最典型的就是凭证号：

        duplicate key value violates unique constraint "uq_voucher_period_no"
        DETAIL:  Key (period_id, voucher_no)=(1, 记0001) already exists.

    这里面的「记0001」**有汉字**，于是「有没有汉字」这个判据会说「这是我们
    自己写的护栏」—— 于是表名、约束名与**重复键的值**被原样回给了客户端。

    所以第 2 条是必须的：**我们自己写的护栏是完整的一句话（中文散文），
    不含 PG 的话术**；PG 的话术则是固定的几套英文模板。两边都判，才不会
    被数据里的汉字骗过去。

    为什么不用「sqlstate 白名单」：sqlstate 是有限的几个，而**文案来源**
    才是真正要管的东西（我们写的 vs PG 写的）。文案判据在新增一条约束时
    不需要同步维护一张表 —— 忘了维护，就会重新开始泄露。
    """
    if not any("一" <= ch <= "鿿" for ch in message):
        return False
    lowered = message.lower()
    return not any(marker in lowered for marker in _PG_VIOLATION_MARKERS)


#: PG 自己的违例话术。**只要命中一条，就不是「我们自己写的中文护栏」** ——
#: 哪怕它夹带了中文数据（凭证号、摘要都会是中文）。
#:
#: 这些是 PG 固定的几套英文模板（唯一/外键/非空/CHECK/超长），不是我们写
#: 的散文，所以判据是稳定的。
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


def _generic_constraint_detail(sqlstate: str | None) -> str:
    """PG 自带违例文案的**脱敏替身**：只说「哪一类问题」，不说库结构。"""
    return {
        "23505": "数据已存在或被引用（违反唯一性约束），请检查是否重复提交。",
        "23503": "引用了不存在的关联数据，请检查所选科目/账套是否仍然有效。",
        "23502": "必填字段缺失（违反非空约束）。",
        "23514": "数据不满足数据库层的业务约束，请检查输入内容。",
        "22001": "提交的内容超出了字段允许的长度，请缩短后再试。",
    }.get(sqlstate or "", "数据不满足数据库层的约束，请检查输入内容。")


@app.exception_handler(HTTPException)
async def logged_http_exception_handler(request, exc: HTTPException):
    """**每一条后端产生的提示都在这里留痕**（用户 2026-11-24 的要求）。

    用户反馈：「使用过程中莫名其妙弹警告：会计期间不存在、科目不存在
    之类的警告，但完全没影响使用」。这类提示的前身就是这里的
    ``HTTPException(400, "会计期间不存在")`` —— 前端把它弹成一条红字，
    页面上其它一切照常，于是它既不在审计表里，也不在日志里。

    **为什么挂在这个位置**：所有「接口拒绝」都从这里出去 ——
    业务层抛的 ``ValueError``、``SubjectWriteError``、``ProposalInvalid``
    最终都在各 API 里被转成 ``HTTPException``。挂在这里，一处覆盖全部，
    而且拿得到**完整的业务上下文**：请求号、接口路径、是谁触发的。
    （这比让前端把文案报上来强：前端只知道「屏幕上出现了这句话」。）

    **响应体一个字节都没改**：记完日志就交还给 FastAPI 自己的处理器
    （``fastapi_http_exception_handler``），语义与从前完全一致。
    """
    warnlog.log_notice_safe(
        kind="接口拒绝",
        detail=exc.detail,
        source="后端",
        request=request,
        trigger=f"HTTP {exc.status_code}",
    )
    return await fastapi_http_exception_handler(request, exc)


@app.exception_handler(StarletteHTTPException)
async def logged_starlette_http_exception_handler(request, exc: StarletteHTTPException):
    """同上，但管的是 **Starlette 抛的** 4xx（典型的是「路径没这个接口」）。

    **两条都要挂**：FastAPI 的 ``HTTPException`` 是 Starlette 那个的子类，
    查找处理器时按继承链从近到远找 —— 只挂 FastAPI 的那条，
    「访问了一个不存在的地址」这种 404 就漏了。

    交给 FastAPI 自己的处理器收尾（它注册在 Starlette 那个键上），
    所以响应体与从前逐字一致。
    """
    warnlog.log_notice_safe(
        kind="接口拒绝",
        detail=exc.detail,
        source="后端",
        request=request,
        trigger=f"HTTP {exc.status_code}",
    )
    return await fastapi_http_exception_handler(request, exc)


@app.exception_handler(RequestValidationError)
async def logged_request_validation_handler(request, exc: RequestValidationError):
    """请求体/查询参数不合规（422）—— 前端会把第一条 msg 弹成红字。

    它在界面上和别的提示长得一模一样，所以也要留痕；
    否则「弹了个红字但查不到」的那一类就永远查不到。
    """
    warnlog.log_notice_safe(
        kind="参数不合规",
        detail=exc.errors(),
        source="后端",
        request=request,
        trigger="HTTP 422",
    )
    return await fastapi_request_validation_handler(request, exc)


@app.exception_handler(DBAPIError)
async def dbapi_error_handler(request, exc: DBAPIError):
    """把数据库护栏抛出的错误翻译成用户能看懂的中文提示。

    会计护栏全部落在 PostgreSQL 触发器里，psycopg 抛的是通用异常；
    这里取 diag.message_primary —— 那正是 RAISE EXCEPTION 里的原文。

    分两种回法（P2-24）：

    * **约束类 4xx**：把 message_primary 回给客户端 —— **但只在它是
      「我们自己写的中文护栏文案」时**。``db_init.sql`` 里那些
      ``RAISE EXCEPTION`` 写的是中文（"已记账的凭证不允许删除"之类），
      本来就是要给人看的；400 不是「出事了」，是「你这次请求不合法」。
    * **其它（500）**：**不回原文**。``str(orig)`` 里是表名、列名、约束名、
      有时还有数据片段（唯一冲突会把重复键的值带出来）—— 把它回给调用方
      等于把库结构抄送给未授权方。改成一句脱敏提示 + 请求号：
      排查靠服务端日志（那里有完整异常栈），用户那边有可报障的凭据。

    **但「4xx 就回原文」这条曾经漏了半边**（2026-10-20 修）：PG **自己**的
    约束违例文案是英文的，里面带着**表名与约束名** ——
    ``insert or update on table "entry" violates foreign key constraint
    "fk_entry_subject"``、``duplicate key value violates unique constraint
    "uq_invoice_record_book_no"``。那不是我们写的中文文案，是**库结构**，
    回给客户端等于把结构抄送出去。

    所以判据不能是「是不是约束错误」，而必须是「**这句文案是不是我们自己
    写的**」。我们写的中文护栏文案里必然有汉字，PG 自带的英文文案里没有 ——
    用这一点区分，比维护一张 sqlstate 白名单可靠（sqlstate 是有限的，
    而文案来源才是真正要管的东西）。

    两条路都要**记日志**。护栏被绕过（有人绕过 API 直接改库、或有 bug
    打到了不该打的地方）是最该留痕的路径之一，过去它一条日志都不产生 ——
    唯一能看见的痕迹是用户截图里的那句报错。
    """
    orig = exc.orig
    sqlstate = getattr(orig, "sqlstate", None)
    diag = getattr(orig, "diag", None)
    message = (getattr(diag, "message_primary", None) or str(orig)).strip()
    rid = getattr(request.state, "request_id", "-")
    where = f"rid={rid} {request.method} {request.url.path}"

    if sqlstate in ("23514", "23505", "23503", "23502", "22001"):
        # **判据必须用「原始文案」**（审查 L-01 的连带修复）。
        #
        # 原来这条判断发生在**加了中文前缀之后**：23505 的文案被拼成
        # 「数据已存在或被引用，违反唯一约束：duplicate key value violates
        # unique constraint "uq_voucher_period_no" DETAIL: Key (period_id,
        # voucher_no)=(1, 记0001) already exists.」—— 于是「有没有汉字」
        # 这个判据**永远为真**，PG 自带的英文原文（表名、约束名、**重复键的值**）
        # 就被当成「我们自己写的中文护栏」原样回给了客户端。
        #
        # 加前缀只是为了日志好读，**不该影响「这句文案是谁写的」这个判断** ——
        # 所以判断必须在加前缀**之前**做。
        own_guardrail_text = _is_own_guardrail_text(message)
        if sqlstate == "23505":
            message = f"数据已存在或被引用，违反唯一约束：{message}"
        elif sqlstate == "22001":
            # **值太长**（string_data_right_truncation）。PG 的原文是
            # "value too long for type character varying(64)" —— 它带着**列宽**，
            # 同样属于库结构，不回给客户端。
            message = "提交的内容超出了字段允许的长度"
        # 护栏拒绝也要留痕：谁、在什么时候、想干什么被挡下来了。
        # 日志里不记 message 全文（可能含重复键的值），只记状态码与截断摘要。
        log.warning("数据库约束拒绝 %s sqlstate=%s %s", where, sqlstate, message[:200])
        # **只有我们自己写的中文文案才回给客户端**（见 docstring）。
        # PG 自带的英文违例文案里带着表名与约束名 —— 那是库结构，不是提示。
        detail = message[:500] if own_guardrail_text else _generic_constraint_detail(sqlstate)
        # 这条拒绝**用户看得见**（400 + detail 被前端弹成红字），
        # 所以也按统一格式留一行「用户提示」，好让它能和其它提示一起 grep。
        warnlog.log_notice_safe(
            kind="库护栏拒绝",
            detail=detail,
            source="后端",
            request=request,
            trigger=f"数据库约束 sqlstate={sqlstate}",
        )
        return JSONResponse(status_code=400,
                            content={"detail": detail},
                            headers={"X-Request-ID": rid})

    if sqlstate in _TRANSIENT_DB_SQLSTATES:
        detail = f"数据库正忙，本次操作未完成，请稍后重试（请求号 {rid}）"
        log.warning(
            "数据库瞬时冲突 %s sqlstate=%s：%s",
            where, sqlstate, str(orig)[:500],
        )
        warnlog.log_notice_safe(
            kind="系统繁忙",
            detail=f"数据库并发冲突或超时（请求号 {rid}）",
            source="后端",
            request=request,
            trigger=f"数据库瞬时错误 sqlstate={sqlstate}（503）",
        )
        return JSONResponse(
            status_code=503,
            content={"detail": detail},
            headers={"X-Request-ID": rid, "Retry-After": "2"},
        )

    log.exception("数据库异常 %s sqlstate=%s：%s", where, sqlstate, str(orig)[:500])
    warnlog.log_notice_safe(
        kind="服务端错误",
        detail=f"数据库内部错误（请求号 {rid}）",
        source="后端",
        request=request,
        trigger=f"数据库异常 sqlstate={sqlstate}",
    )
    return JSONResponse(
        status_code=500,
        content={"detail": f"数据库内部错误（请求号 {rid}），请联系管理员并提供该请求号"},
        headers={"X-Request-ID": rid},
    )


@app.exception_handler(PoolTimeoutError)
async def pool_timeout_handler(request, exc: PoolTimeoutError):
    """连接池排空 → 503 + Retry-After，**不是 500**。

    ``DB_POOL_TIMEOUT``（5 秒）到点时 SQLAlchemy 抛的是
    ``sqlalchemy.exc.TimeoutError`` —— 它不是 ``DBAPIError``，上面那个处理器
    接不住，落到 Starlette 的兜底就是 500「服务器错误」。

    而这里的事实是「**现在忙，过两秒再来**」：库没坏、数据没坏、SQL 没错。
    两者的用户体感差得很远 —— 500 是「系统坏了」，503 是「等一下」；
    前者会让人以为刚记的账丢了。``Retry-After`` 让浏览器/代理知道该等多久，
    而不是立刻重试把池子压得更狠。
    """
    rid = getattr(request.state, "request_id", "-")
    log.warning("连接池超时 %s %s rid=%s", request.method, request.url.path, rid)
    warnlog.log_notice_safe(
        kind="系统繁忙",
        detail=f"系统繁忙，请稍后重试（请求号 {rid}）",
        source="后端",
        request=request,
        trigger="数据库连接池排空（503）",
    )
    return JSONResponse(
        status_code=503,
        content={"detail": f"系统繁忙，请稍后重试（请求号 {rid}）"},
        headers={"X-Request-ID": rid, "Retry-After": "2"},
    )


@app.get("/api/health")
def health():
    # 与启动校验共用 detect_env，避免出现「校验说 prod、健康检查说 dev」。
    #
    # **这是存活探针，不是就绪探针** —— 它故意不碰数据库。
    # 混用会有两个后果：数据库抖动一下，所有实例的 health 一起变红，
    # 编排器把**全部**实例摘掉再拉起（重启风暴）；而真正的就绪信息
    # 一点也没多。要查库的那个是 `/api/ready`。
    return {"ok": True, "service": "cwq-accounting", "env": detect_env(settings)}


@app.get("/api/ready")
def ready(request: Request, db: Session = Depends(get_db)):
    """就绪探针：**真的去查库**，并核对 schema 版本。

    为什么必须和 `/api/health` 分开（而不是合并成一个）：

    * 存活 = 进程还在不在。就绪 = 现在能不能接活。两者在
      「数据库连不上」时结论完全不同 —— 进程好好地活着，但一单都接不了。
    * 负载均衡器该用的是就绪。健康检查被数据库抖动带崩会造成全体重启，
      而这恰恰是最不该重启的时候。

    为什么这里只回一句话、不把异常原文吐出去：异常里可能带连接串、表名，
    也就是库结构。排查靠服务端日志（有完整栈），调用方拿到的是可报障的凭据。
    与 `dbapi_error_handler` 的脱敏口径一致（§11.5）。

    **schema 版本也要查**：迁移没跑完时进程是能起来的（`assert_schema_ready`
    只在启动时拦），此时所有写接口都会撞「列不存在」。只看 `SELECT 1` 会把
    这种状态报成健康。
    """
    rid = getattr(request.state, "request_id", "-")
    try:
        db.execute(text("SELECT 1"))
        assert_schema_ready()
    except Exception:
        # 分开记：查库不通与 schema 不符是两回事，处置动作也不同
        # （前者查网络/库进程，后者去跑 alembic upgrade head）。
        log.exception("就绪探针失败 rid=%s：数据库不可达或 schema 版本不符", rid)
        raise HTTPException(
            503, f"服务未就绪（请求号 {rid}），请稍后重试或联系管理员")
    return {"ok": True, "service": "cwq-accounting", "env": detect_env(settings)}
