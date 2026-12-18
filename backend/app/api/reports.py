"""报表：模板列表、求值、单元格公式编辑。

**这一层只做 HTTP 的事**：依赖注入、状态码、把请求体翻成服务层的入参。
**报表模板怎么改只有一份实现** —— 在 ``app/reports/design.py``（服务层）。
REST 与 MCP（``app/mcp/tools/reports.py``）都调它，两边不会各写一套规则。

所以这一层里那些「加一行要连带改写全表公式引用」「列的口径与公式取数口径
必须一致」的长注释都在服务层；这里保留的是**只有 HTTP 才有**的问题：
门禁在依赖图里的位置、状态码的顺序、以及请求体校验。
"""
from __future__ import annotations

import re
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, insert, select
from sqlalchemy.orm import Session

from app.accounting import archive
from app.accounting.audit_helper import log
from app.accounting.subject_code_locks import lock_subject_code_configuration
from app.api.schemas import CellIn, DbId, DbInt, YearInt
from app.core import warnlog
from app.core.db import get_db
from app.core.deps import (get_current_user, get_my_book, require_book_write)
from app.core.uploads import UploadTooLarge, read_upload_sync as read_upload
from app.models import (Book, Period, ReportCell, ReportCol, ReportResult, ReportRow,
                         ReportTemplate, Subject, SysUser, UserBook)
from app.reports import design as design_service
from app.reports.design import MAX_SAVE_CELLS, ReportCtx, ReportDesignError
# ``app.reports.importer`` 在模块级 ``import olefile``，而实测
# olefile + openpyxl + lxml + xlrd 合计 18.7 MB / worker。报表模板导入是
# 偶发操作，不该让每个常驻 worker 为它付这份常驻内存，所以整行搬进用到它的
# 两个函数（``preview_template_import`` / ``import_templates``）。
# 写法沿用 app/api/books.py 里已有的先例。
from app.reports.formula import FormulaError, NON_FORMULA_KINDS, replace_subject_codes
from app.reports.import_schema import ImportTemplates

router = APIRouter(prefix="/api/reports", tags=["报表"])

SaveCellsIn = Annotated[list[CellIn], Field(max_length=MAX_SAVE_CELLS)]


def _fail(exc: ReportDesignError) -> HTTPException:
    """服务层的领域错误 → HTTP 状态码。

    **状态码在服务层定（``ReportDesignError.status``）**，这一层只翻译 ——
    于是 REST 与 MCP 回的是同一句话、同一个语义（404 = 不存在/不是你的，
    403 = 没权限，400 = 说得不对）。
    """
    return HTTPException(exc.status, exc.message)


def require_report_reader(
    db: Session = Depends(get_db),
    user: SysUser = Depends(get_current_user),
) -> SysUser:
    """读报表模板：**登录 + 至少对一个账套有授权**（审计 P2-13）。

    以前只要求登录，于是自助注册出来的空账号（一个账套都没有）能把
    ``/templates`` 和 ``/{id}/design`` 全读一遍 —— 资产负债表的科目排列
    和取数公式就等于把这家单位怎么算账公开了。

    fail-closed：没有任何账套授权的账号对模板**没有正当需求**，一律拒绝，
    不做「模板是全局的所以谁都能看」的放行。管理员放行（系统管理员本来就能
    从 ``/api/system/*`` 看到全部账套）。

    仍然挂 ``get_current_user``（作为依赖被它链进来），所以
    ``tests/test_report_design_auth.py::test_报表接口全部要求登录``
    那条静态守卫照旧成立。
    """
    if user.is_admin:
        return user
    if db.scalar(select(UserBook.id).where(UserBook.user_id == user.id).limit(1)) is None:
        raise HTTPException(403, "还没有任何账套授权，无法查看报表模板")
    return user


@router.get("/templates")
def templates(book_id: Optional[DbId] = None, db: Session = Depends(get_db),
              user: SysUser = Depends(require_report_reader),
              book: Book = Depends(get_my_book)):
    """报表模板列表：**官方内置基线 + 当前账套自己的**，按 code 去重。

    审计 P3-09 原判 C 级「待产品确认」，理由是模板跨账套共享。这里的结论
    是「跨账套共享」≠「对外部公开」：

    * 共享指的是同一次部署内多个账套复用同一套模板，背后还是同一批会计；
    * 模板的行、列、单元格公式就是这套单位怎么算账，属于内部经营信息；
    * 前端不存在合法的匿名消费方 —— 报表设计页在应用外壳内，必然已登录。

    所以仍然要求「登录 + 至少一个账套授权」（``require_report_reader``）。

    **去重是这一条的核心**（规则在服务层 ``design.visible_templates``）：
    官方基线（``book_id IS NULL``）和本账套的副本可能同 code 并存 —— 副本就是
    「这个账套改过这张内置表」的产物。按 code 去重时**本账套优先**：用户改过
    的永远是改过那份，没改过的账套看基线。不去重的话，账套 A 改了内置利润表，
    列表里会同时冒出「利润表」和「利润表」两张，用户点开哪张全凭上下顺序。
    """
    _ = user
    return [{"id": t.id, "code": t.code, "name": t.name, "type": t.type,
             "is_builtin": t.is_builtin, "remark": t.remark,
             "book_id": t.book_id}
            for t in design_service.visible_templates(db, book.id)]


# ===================================================================== 门禁进依赖图
#
# **为什么门禁不能只写在函数体第一行（审计 P3-13）。**
#
# FastAPI 的处理顺序是「**先解依赖，再校验请求体**」—— 所以门禁写在函数体
# 第一行时，一个请求的**实际顺序**是：
#
#     1. FastAPI 校验请求体字段    → 字段不对 ⇒ 422
#     2. 进入函数体，执行门禁      → 角色不对 ⇒ 403
#
# 于是「只读账号 + 一个畸形请求体」拿到的是 **422** 而不是 403。这是一条
# **授权状态码探针**：调用方能靠状态码区分「我这个身份被拒了」与「我的
# 请求体写错了」，而它本来连自己有没有权限都不该知道。
#
# 仓库自订的标准写在 ``app/api/system.py:49-64``：「门禁进依赖图之后，
# FastAPI 在**校验请求体之前**就会先求依赖」。下面这两个依赖就是把
# 服务层的门禁挂进依赖图。
#
# **函数体里的那一句保留**（与 ``system.py`` 同一个做法）：它是第二层 ——
# 有人在依赖注入上做了手脚时仍然有效，而且它让每条路由**自己**说清
# 「这条要门禁」。两处的判据是同一个函数，语义不会分叉。
#
# 挂 ``require_owned_template`` 的那些路由**也要**有这第二层 —— 那个依赖
# 自己会调一次门禁，但依赖图那一层是可以被绕开的（审计用例
# ``tests/test_audit_fix_report_input_types.py`` 盯着这件事）。


def require_template_write(book_id: Optional[DbId] = None,
                            db: Session = Depends(get_db),
                            user: SysUser = Depends(get_current_user)) -> None:
    """依赖图里的「改报表模板」门禁（审计 P3-13）。

    判据全部来自 ``design.require_template_write``，这里只负责把它**提前**到
    请求体校验之前：``book_id`` 是查询参数、``db`` 与 ``user`` 各走各的
    依赖，与路由自己声明的那几个同名参数读的是同一个来源。
    """
    _require_template_write(db, user, book_id)


def _require_template_write(db: Session, user: SysUser, book_id: Optional[int]) -> None:
    """写路径的门禁：**归档闸 + 角色闸**（顺序与改造前一致）。

    * **归档闸在前**：收着的账套（会话结束）连管理员也不给改 —— 它是
      网页端的会话策略（会话还活着就续期）。MCP 那一侧没有会话，
      **fail-closed**：MCP 的写入口一律拒收起来的账套（见
      ``app/mcp/tools/reports.py::modify_report``）。
    * **角色闸在后**：判据只有服务层那一份（``design.require_template_write``）。
    """
    try:
        link = design_service.template_write_link(db, user, book_id)
    except ReportDesignError as exc:
        raise _fail(exc) from None
    try:
        design_service.require_template_write(db, user, book_id, link=link)
    except ReportDesignError as exc:
        raise _fail(exc) from None


def require_owned_template(template_id: DbId, book_id: Optional[DbId] = None,
                            db: Session = Depends(get_db),
                            user: SysUser = Depends(get_current_user)) -> ReportCtx:
    """依赖图里的「改这张模板」门禁（审计 P3-13）。

    ``template_id`` 是**路径参数**，依赖照样能拿到 —— FastAPI 从
    ``request.path_params`` 里取，与路由自己声明的那个是同一个值。

    判据（含「内置基线回 400、别人的模板回 404」）全部来自服务层
    ``design.owned_template``，这里不重写一遍，免得两处口径分叉。
    """
    _require_template_write(db, user, book_id)
    ctx = _ctx(db, user, book_id)
    try:
        design_service.owned_template(ctx, template_id)
    except ReportDesignError as exc:
        raise _fail(exc) from None
    return ctx


def _ctx(db: Session, user: SysUser, book_id: Optional[int],
         reason: str = "") -> ReportCtx:
    """把 HTTP 层的三样东西（会话、用户、账套）拼成服务层的 ``ReportCtx``。"""
    book = db.get(Book, book_id) if book_id is not None else None
    if book is None:
        raise HTTPException(404, "账套不存在")
    return ReportCtx(db=db, book=book, user=user, reason=reason)


@router.post("/templates/{template_id}/fork", status_code=201)
def fork_template(template_id: DbId, book_id: Optional[DbId] = None,
                  user: SysUser = Depends(get_current_user), db: Session = Depends(get_db),
                  book: Book = Depends(get_my_book),
                  _gate: None = Depends(require_template_write)):
    """把一张模板复制一份归属当前账套 —— **写时复制的那一步**。

    进入设计模式时前端先调这里，于是「改内置表」的实际动作落在副本上。
    规则本身在服务层 ``design.fork_template``（MCP 那边改内置表时会自动做
    同一件事，agent 不需要知道写时复制）。
    """
    try:
        _require_template_write(db, user, book_id)
        ctx = _ctx(db, user, book_id)
        result = design_service.fork_template(ctx, template_id)
    except ReportDesignError as exc:
        raise _fail(exc) from None
    db.commit()
    return result


@router.get("/{template_id}/design")
def design(template_id: DbId, db: Session = Depends(get_db), book_id: Optional[DbId] = None,
           user: SysUser = Depends(require_report_reader), book: Book = Depends(get_my_book)):
    """模板的行 / 列 / 单元格公式结构。

    要求登录、至少一个账套授权（理由同 ``templates``），以及**这张模板对
    当前账套可见**。这里返回的是取数公式本身 —— 比报表名和科目名更能说明
    一家单位怎么算账，别的账套的模板不该流到这儿。

    **行带 ``style``**（服务层 ``design.design_of``）：双栏资产负债表右栏的
    项目名、行次、缩进、加粗都只存在 ``style`` 里，没有它就只给了半张表。
    """
    from app.core.db import begin_repeatable_read

    _ = user
    begin_repeatable_read(db)
    try:
        tpl = design_service.visible_template(db, template_id, book)
    except ReportDesignError as exc:
        raise _fail(exc) from None
    return design_service.design_of(db, tpl)


@router.get("/{template_id}/render")
def render(template_id: DbId, book_id: DbId, period_id: DbId, request: Request,
           db: Session = Depends(get_db),
           book: Book = Depends(get_my_book), include_unposted: bool = Query(True)):
    from app.core.db import begin_repeatable_read
    from app.reports.evaluate import evaluate

    # 求值、缓存时间和告警诊断都看同一个账面时点，不能跨两次提交。
    begin_repeatable_read(db)
    # **默认含未记账凭证**（2026-12-08 用户拍板）：与总账/明细账/科目余额表
    # 三页的默认一致，也与 MCP 那一侧一致。显式传 ``false`` 仍可回到老口径。
    # 求值前先确认这张模板对当前账套可见：别的账套的公式不该在这里被算出来。
    try:
        design_service.visible_template(db, template_id, book)
    except ReportDesignError as exc:
        raise _fail(exc) from None
    period = db.get(Period, period_id)
    if period is None or period.book_id != book.id:
        raise HTTPException(404, "会计期间不存在")
    data = evaluate(db, template_id, book, period, include_unposted)

    data["cached_at"] = db.scalar(
        select(func.max(ReportResult.created_at)).where(
            ReportResult.template_id == template_id,
            ReportResult.book_id == book.id,
            ReportResult.period_id == period.id,
        )
    )
    # **报表页的常驻黄条也要留痕**（用户 2026-11-24 的要求）：
    # 「模板引用的编码在本科目表里不存在，公式按 0 计算」这一条是
    # 接口正常返回 200、带一条 notice —— 不走异常处理器，所以要在这里自己记。
    # 它是用户**看得见**的告警（页面顶上那条黄条），却完全不影响数字，
    # 正是「莫名其妙但没影响」的那一类。
    for notice in data.get("notices") or []:
        if notice.get("level") == "warning":
            warnlog.log_notice_safe(
                kind="报表告警",
                detail=notice.get("text") or notice.get("code"),
                source="后端",
                request=request,
                book=book.id,
                trigger=f"报表模板 {template_id} 求值（期间 {period_id}）",
            )
    return data


@router.put("/{template_id}/cells")
def save_cells(template_id: DbId, payload: SaveCellsIn, db: Session = Depends(get_db),
               book_id: Optional[DbId] = None, user=Depends(get_current_user),
               _gate: ReportCtx = Depends(require_owned_template)):
    """改单元格公式。

    规则全在服务层 ``design.set_cells``：数量上限、同一请求里的重复坐标、
    公式语法、以及公式取数口径与列口径是否一致 —— **全部校验都在碰数据
    之前做完**，任何一条不过就整批 400，一行都不写。
    """
    ctx = _gate
    try:
        _require_template_write(db, user, book_id)
        tpl = design_service.owned_template(ctx, template_id)
        result = design_service.set_cells(
            ctx, tpl, [{"row_no": c.row_no, "col_no": c.col_no,
                        "formula": c.formula} for c in payload])
    except ReportDesignError as exc:
        raise _fail(exc) from None
    db.commit()
    return result


@router.post("/{template_id}/persist")
def persist(template_id: DbId, book_id: DbId, period_id: DbId, db: Session = Depends(get_db),
            book: Book = Depends(get_my_book),
            _link: UserBook = Depends(require_book_write)):
    """把一次求值结果落库，便于导出和排查。"""
    from app.reports.evaluate import evaluate

    # 先确认这张报表对当前账套可见，**再**碰期间与求值：``template_id`` 是
    # 前端传来的任意整数，只判「存在」的话，任何账套都能拿着别人的 id 在自己
    # 账套里落一份别人口径的报表结果（落库的行/列/公式全是那家的）。
    # 顺序与同文件的 ``render`` 一致；不存在与不是你的落在同一句 404 上，
    # 这条接口才不是跨账套的存在性探测器。
    try:
        design_service.visible_template(db, template_id, book)
    except ReportDesignError as exc:
        raise _fail(exc) from None
    period = db.get(Period, period_id)
    if period is None or period.book_id != book.id:
        raise HTTPException(404, "会计期间不存在")

    # 落库是“删掉这份报表在本期的旧结果，再插一整份新结果”。两个保存
    # 同时跨过删除时，谁都看不到对方尚未提交的行，后插的一方就会撞唯一
    # 约束；没有冲突的新行也可能两边各留一部分。锁住期间，让整份结果按
    # 提交顺序覆盖，最终只保留最后完成的一次完整快照。
    locked_period = db.scalar(
        select(Period)
        .where(Period.id == period.id, Period.book_id == book.id)
        .with_for_update()
        .execution_options(populate_existing=True))
    if locked_period is None:
        raise HTTPException(404, "会计期间不存在")
    period = locked_period
    # 求值必须发生在锁内：账务写路径也按期间行锁串行化。先求值再等锁时，
    # 后到者会拿着锁前的旧账面覆盖刚刚提交的新结果；求值过程中别的凭证
    # 也可能穿插提交，让一次快照混入两个时点。
    data = evaluate(db, template_id, book, period, True)

    db.query(ReportResult).filter(
        ReportResult.template_id == template_id, ReportResult.book_id == book.id,
        ReportResult.period_id == period.id
    ).delete(synchronize_session=False)

    from decimal import Decimal

    # **落库前先量化**：``report_result.value`` 是 ``Numeric(20,2)``，不能把
    # 未量化的原值交给数据库静默处理。报表展示与导出已经统一使用
    # ``core.money`` 的 HALF_UP 口径；这里必须沿用它，否则公式算出 x.xx5
    # 时页面显示一个数、落库保存的却是另一个数。量完仍交给 ``util.money``
    # 做有限数、量级与两位小数的统一校验，避免超范围值落到数据库才报错。
    from app.accounting.util import money
    from app.core.money import quantize_money

    records: list[dict[str, object]] = []
    for row in data["rows"]:
        for idx, cell in enumerate(row["cells"]):
            col_no = data["cols"][idx]["col_no"]
            raw = cell["value"]
            try:
                value = money(quantize_money(Decimal(raw))) if raw else None
            except ValueError as exc:
                # 公式能算出超量级/非法的数（``money`` 会拒）—— 那时候给
                # 一句人话，而不是让数据库抛 ``NumericValueOutOfRange``。
                raise HTTPException(
                    400,
                    f"报表结果落库失败：{row['label']}（第{row['row_no']}行 "
                    f"第{col_no}列）{exc}")
            records.append({
                "template_id": template_id,
                "book_id": book.id,
                "period_id": period.id,
                "row_no": row["row_no"],
                "col_no": col_no,
                "formula": cell["formula"],
                "value": value,
                "error": cell["error"],
            })
    if records:
        db.execute(insert(ReportResult).inline(), records)
    db.commit()
    return {"saved": True, "errors": data["errors"]}


# ===================================================================== 外部模板迁移


def _template_year(db: Session, book_id: int, year: int | None) -> int:
    """模板导入时用哪一年的科目表来校验公式里的科目编码。

    科目表每个年度各有一份，而报表公式里写的是**编码**（``科目("1002")``）。
    校验就得对着某一份具体的表 —— 默认用账套当前在记的那一年。
    """
    from app.accounting.years import resolve_year
    from app.models import Book

    book = db.get(Book, book_id)
    if book is None:
        raise HTTPException(404, "账套不存在")
    return resolve_year(db, book, year)


@router.post("/templates/import/preview")
def preview_template_import(file: UploadFile = File(...), book_id: Optional[DbId] = None,
                            user: SysUser = Depends(get_current_user), db: Session = Depends(get_db),
                            year: Optional[YearInt] = Query(None, description="会计年度；不传取账套当前在记的那一年"),
                            _gate: None = Depends(require_template_write)):
    """只解析、检查当前账套科目，不创建模板。"""
    try:
        _require_template_write(db, user, book_id)
    except ReportDesignError as exc:
        raise _fail(exc) from None
    # 必须在 try **之前**导入：``except TemplateImportError`` 子句要用的名字
    # 得先在作用域内就位，否则真正走到这条异常路径时会先撞 NameError。
    from app.reports.importer import (MAX_TEMPLATE_BYTES, TemplateImportError,
                                      parse_ufo_report)
    try:
        raw = read_upload(file, limit=MAX_TEMPLATE_BYTES, label="报表模板", hint="单个模板最大 5 MB")
        parsed = parse_ufo_report(raw, file.filename or "")
    except UploadTooLarge as exc:
        raise HTTPException(413, str(exc)) from exc
    except TemplateImportError as exc:
        raise HTTPException(400, str(exc)) from exc
    resolved = _template_year(db, book_id, year)
    book_subjects = list(db.scalars(select(Subject).where(
        Subject.book_id == book_id, Subject.year == resolved).order_by(Subject.code)))
    by_code = {subject.code: subject for subject in book_subjects}
    existing = db.scalar(select(ReportTemplate).where(
        ReportTemplate.book_id == book_id,
        ReportTemplate.code == f"IMPORTED_{parsed['source']['fingerprint']}"))
    document = {key: parsed[key] for key in ("name", "type", "source", "rows", "cols", "cells", "issues")}
    return {
        "document": document, "stats": parsed["stats"], "warnings": parsed["warnings"],
        "subjects": [{"code": code, "name": by_code[code].name if code in by_code else "",
                      "matched": code in by_code} for code in parsed["subject_codes"]],
        "available_subjects": [{"code": subject.code, "name": subject.name} for subject in book_subjects],
        "existing": {"id": existing.id, "name": existing.name} if existing else None,
    }


@router.post("/templates/import", status_code=201)
def import_templates(payload: ImportTemplates, book_id: Optional[DbId] = None,
                     user: SysUser = Depends(get_current_user), db: Session = Depends(get_db),
                     year: Optional[YearInt] = Query(None, description="会计年度；不传取账套当前在记的那一年"),
                     _gate: None = Depends(require_template_write)):
    """先校验整批，再在一个事务内新建模板；不覆盖内置或已有报表。"""
    try:
        _require_template_write(db, user, book_id)
    except ReportDesignError as exc:
        raise _fail(exc) from None
    lock_subject_code_configuration(db, int(book_id or 0))
    from app.reports.importer import subject_codes, validate_formula
    resolved = _template_year(db, book_id, year)
    book_codes = set(db.scalars(select(Subject.code).where(
        Subject.book_id == book_id, Subject.year == resolved)))
    validated = []
    seen_codes: set[str] = set()
    for item in payload.templates:
        code = f"IMPORTED_{item.source.fingerprint}"
        if code in seen_codes:
            raise HTTPException(409, "同一批次包含重复模板，请只选择 .rep / .rbk 中的一份")
        seen_codes.add(code)
        # 判重按**账套**：code 是文件内容指纹，隔离之前整个系统只能导一次，
        # 现在每个账套各导各的互不冲突（这正是部分唯一索引
        # UNIQUE(book_id, code) 解开的那个老限制）。
        if db.scalar(select(ReportTemplate.id).where(
                ReportTemplate.book_id == book_id, ReportTemplate.code == code)):
            raise HTTPException(409, f"「{item.name}」已经导入，请打开已有模板")
        row_numbers = {row.row_no for row in item.rows}
        col_numbers = {col.col_no for col in item.cols}
        if row_numbers != set(range(1, len(item.rows) + 1)) or col_numbers != set(range(1, len(item.cols) + 1)):
            raise HTTPException(400, "模板的行列编号必须连续且不能重复")
        if item.cols[0].kind != "STATIC":
            raise HTTPException(400, "模板第一列必须是项目列")
        mapping = item.subject_mapping
        for original, target in mapping.items():
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", original) or target not in book_codes:
                raise HTTPException(400, f"科目映射 {original} → {target} 无效")
        cells, seen_cells = [], set()
        fixed_cols = {col.col_no for col in item.cols if col.kind in NON_FORMULA_KINDS}
        for cell in item.cells:
            coord = (cell.row_no, cell.col_no)
            if coord in seen_cells or cell.row_no not in row_numbers or cell.col_no not in col_numbers or cell.col_no in fixed_cols:
                raise HTTPException(400, "模板单元格重复、越界或位于固定列")
            seen_cells.add(coord)
            formula = replace_subject_codes(cell.formula, mapping)
            try:
                validate_formula(formula, row_numbers, col_numbers)
            except FormulaError as exc:
                raise HTTPException(400, f"「{item.name}」第 {cell.row_no} 行 / {cell.col_no} 列：{exc}") from exc
            cells.append({"row_no": cell.row_no, "col_no": cell.col_no, "formula": formula})
        missing = sorted(set(subject_codes(cells)) - book_codes)
        if (item.issues or missing) and not payload.accept_warnings:
            raise HTTPException(400, "模板仍有待配置公式或未匹配科目，请先核对并确认提示")
        validated.append((item, code, cells, missing))

    created = []
    for item, code, cells, missing in validated:
        notes = [f"导入自 {item.source.format}：{item.source.filename}"]
        if item.issues:
            notes.append(f"{len(item.issues)} 个金额格待配置公式")
        if missing:
            notes.append(f"{len(missing)} 个科目待匹配")
        template = ReportTemplate(code=code, book_id=book_id, name=item.name, type=item.type,
                                  remark="；".join(notes), is_builtin=False)
        db.add(template)
        db.flush()
        db.add_all([ReportRow(template_id=template.id, **row.model_dump()) for row in item.rows])
        db.add_all([ReportCol(template_id=template.id, **col.model_dump()) for col in item.cols])
        db.add_all([ReportCell(template_id=template.id, **cell) for cell in cells])
        db.flush()
        log(db, action="IMPORT_REPORT_TEMPLATE", entity="report_template", entity_id=template.id,
            user=user, book_id=book_id, detail=template.remark,
            after={"name": template.name, "rows": len(item.rows), "cols": len(item.cols),
                   "formulas": len(cells), "pending_formulas": len(item.issues),
                   "missing_subjects": missing, "subject_mapping": item.subject_mapping})
        created.append({"id": template.id, "name": template.name, "type": template.type,
                        "pending_formulas": len(item.issues), "missing_subjects": len(missing)})
    db.commit()
    return {"created": created, "count": len(created)}


# ===================================================================== 模板管理

class ReportTemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    remark: str = ""
    # 从哪个内置模板复制行列骨架；为空则建一张空白表
    base_code: Optional[str] = "BALANCE_SHEET"


class ReportTemplatePatch(BaseModel):
    name: Optional[str] = Field(default=None, max_length=128)
    remark: Optional[str] = None


class ReportRowPatch(BaseModel):
    label: Optional[str] = Field(default=None, max_length=128)
    indent: Optional[int] = None
    bold: Optional[bool] = None
    hidden: Optional[bool] = None
    style: Optional[dict] = None


class ReportColPatch(BaseModel):
    label: Optional[str] = Field(default=None, max_length=64)
    kind: Optional[str] = None
    hidden: Optional[bool] = None
    width: Optional[int] = None


class ReportRowAddIn(BaseModel):
    """加行的入参（审计 P3-10）。

    **以前这里是裸 ``dict``。** 那意味着请求体**没有任何字段级校验**：
    ``indent="abc"`` 会一路走到 ``int(payload.get("indent", 0) or 0)``，
    抛出一个没人接的 ``ValueError`` —— 而 ``app/main.py`` 只注册了
    ``DBAPIError`` 处理器，于是回一句**脱敏的 500**：明明是参数写错，
    却告诉调用方「服务器坏了」。同文件的 ``update_row`` 用带类型的
    ``ReportRowPatch``，畸形字段回的是 422 —— 现在加行也一样。

    字段名与语义保持原样（前端 ``ReportView.vue`` 只发
    ``{row_no, label}``），只是把「谁来保证它是整数」从运行期的
    ``int()`` 挪到了请求体校验这一层。
    """

    #: 插在第几行。不给就插到最后一行之后（与原来 ``payload.get("row_no")
    #: or 默认值`` 的口径一致：0 也当没给）。
    row_no: Optional[DbInt] = None
    label: Optional[str] = Field(default=None, max_length=128)
    indent: int = 0
    bold: bool = False
    hidden: bool = False
    style: Optional[dict] = None


class ReportColAddIn(BaseModel):
    """加列的入参（审计 P3-10）。理由与 :class:`ReportRowAddIn` 相同。

    ``kind`` 不给时沿用左边那一列的取数口径（见 ``add_col`` 里的注释），
    ``width`` 不给时用默认列宽 140。
    """

    col_no: Optional[DbInt] = None
    label: Optional[str] = Field(default=None, max_length=64)
    #: 取数口径。不给就沿用左边最近的那个数值列。
    kind: Optional[str] = None
    hidden: bool = False
    width: Optional[int] = None


@router.post("/templates", status_code=201)
def create_template(payload: ReportTemplateIn, book_id: Optional[DbId] = None,
                    user: SysUser = Depends(get_current_user), db: Session = Depends(get_db),
                    book: Book = Depends(get_my_book),
                    _gate: None = Depends(require_template_write)):
    """新建报表模板：复制一份表结构，财务在此基础上改公式。

    新模板**一出生就归属当前账套**（``book_id``），不是「先全局、再按需
    隔离」。自建模板没有「先让所有人看到一份原版」的必要，留个归属更省心。

    **依赖顺序是刻意的。** ``get_my_book`` 挂在 ``require_template_write``
    **前面**：``book_id`` 缺省时由 ``get_my_book`` 先回 422（它把 book_id
    声明成必填查询参数），门禁那道带解释文案的 400 依旧走不到 —— 与门禁
    进依赖图之前的行为一致，不因为这次调整改掉一个已有的状态码。
    """
    try:
        _require_template_write(db, user, book_id)
        ctx = _ctx(db, user, book_id)
        result = design_service.create_template(
            ctx, name=payload.name, remark=payload.remark,
            base_code=payload.base_code)
    except ReportDesignError as exc:
        raise _fail(exc) from None
    db.commit()
    return result


@router.post("/templates/{template_id}/copy")
def copy_template(template_id: DbId, name: Optional[str] = None, book_id: Optional[DbId] = None,
                  user: SysUser = Depends(get_current_user), db: Session = Depends(get_db),
                  book: Book = Depends(get_my_book),
                  _gate: None = Depends(require_template_write)):
    """复制模板（含全部公式）到当前账套。改公式前先留底，财务自己就能做。

    源模板必须是当前账套看得见的（官方基线或本账套自己的）；副本一律归属
    当前账套。code 用新的 UUID，所以同一个源可以在不同账套各复制一份而
    不撞唯一索引。
    """
    try:
        _require_template_write(db, user, book_id)
        ctx = _ctx(db, user, book_id)
        src = design_service.visible_template(db, template_id, book)
        result = design_service.copy_template(ctx, src, name)
    except ReportDesignError as exc:
        raise _fail(exc) from None
    db.commit()
    return result


@router.patch("/templates/{template_id}")
def update_template(template_id: DbId, payload: ReportTemplatePatch,
                    book_id: Optional[DbId] = None, user: SysUser = Depends(get_current_user),
                    db: Session = Depends(get_db),
                    _gate: ReportCtx = Depends(require_owned_template)):
    """改模板的名字/备注。

    P3-09：**改名也是改口径**。报表清单、打印抬头、导出文件名都用这个名字，
    改掉它就等于「这张表以后叫什么」变了 —— 审计流水里必须留下改前改后。
    """
    ctx = _gate
    try:
        _require_template_write(db, user, book_id)
        tpl = design_service.owned_template(ctx, template_id)
        result = design_service.update_template(
            ctx, tpl, name=payload.name, remark=payload.remark)
    except ReportDesignError as exc:
        raise _fail(exc) from None
    db.commit()
    return result


@router.delete("/templates/{template_id}")
def delete_template(template_id: DbId, book_id: Optional[DbId] = None,
                    user: SysUser = Depends(get_current_user), db: Session = Depends(get_db),
                    _gate: ReportCtx = Depends(require_owned_template)):
    """删报表。删掉的只能是本账套自己那份；官方内置基线永远留着。

    删掉的是内置表的**副本**时，那个账套就回到看基线的状态 —— 这正是
    「我不想要我的改动」的那条退路，所以副本的 ``is_builtin`` 是 false。

    P3-09：删掉之后**没法还原**（不像公式那样还在单元格里），所以删除
    那一侧的快照必须留着 —— 这与「删科目要留 before」是同一条理由。
    """
    ctx = _gate
    try:
        _require_template_write(db, user, book_id)
        tpl = design_service.owned_template(ctx, template_id)
        result = design_service.delete_template(ctx, tpl)
    except ReportDesignError as exc:
        raise _fail(exc) from None
    db.commit()
    return result


@router.patch("/templates/{template_id}/rows/{row_no}")
def update_row(template_id: DbId, row_no: DbId, payload: ReportRowPatch, book_id: Optional[DbId] = None,
               user: SysUser = Depends(get_current_user), db: Session = Depends(get_db),
               _gate: ReportCtx = Depends(require_owned_template)):
    """改行的标签/缩进/加粗/隐藏/样式。

    只靠插删行拼不出想要的表 —— 「合计行加粗」「几行不打印」「改右栏项目名」
    都得能单独调。规则与快照在服务层 ``design.update_row``。
    """
    ctx = _gate
    try:
        _require_template_write(db, user, book_id)
        tpl = design_service.owned_template(ctx, template_id)
        result = design_service.update_row(
            ctx, tpl, row_no, label=payload.label, indent=payload.indent,
            bold=payload.bold, hidden=payload.hidden, style=payload.style)
    except ReportDesignError as exc:
        raise _fail(exc) from None
    db.commit()
    return result


@router.post("/templates/{template_id}/rows")
def add_row(template_id: DbId, payload: ReportRowAddIn, book_id: Optional[DbId] = None,
            user: SysUser = Depends(get_current_user), db: Session = Depends(get_db),
            _gate: ReportCtx = Depends(require_owned_template)):
    """在指定位置插入一行，下方行的公式单元格整体下移，公式内容不变。

    P3-09：插进来的这一行带着**项目名**，也是报表上印给人看的口径，
    必须留痕（before 为空：这一行原先不存在）。
    """
    ctx = _gate
    try:
        _require_template_write(db, user, book_id)
        tpl = design_service.owned_template(ctx, template_id)
        result = design_service.add_row(
            ctx, tpl, row_no=payload.row_no, label=payload.label or "",
            indent=payload.indent, bold=payload.bold, hidden=payload.hidden,
            style=payload.style)
    except ReportDesignError as exc:
        raise _fail(exc) from None
    db.commit()
    return result


@router.delete("/templates/{template_id}/rows/{row_no}")
def delete_row(template_id: DbId, row_no: DbId, book_id: Optional[DbId] = None,
               user: SysUser = Depends(get_current_user), db: Session = Depends(get_db),
               _gate: ReportCtx = Depends(require_owned_template)):
    """删一行。

    P3-09：删掉的项目名与那一行上的公式**都没法还原**了，所以删除侧的
    快照必须留着（与「删科目要留 before」同一条理由）。
    """
    ctx = _gate
    try:
        _require_template_write(db, user, book_id)
        tpl = design_service.owned_template(ctx, template_id)
        result = design_service.delete_row(ctx, tpl, row_no)
    except ReportDesignError as exc:
        raise _fail(exc) from None
    db.commit()
    return result


# --------------------------------------------------------------------- 列
#
# 「自由可调」不只是改公式：利润表想加一列「上年同期」、资产负债表想多拆一个
# 层级，都得能自己加列。所以列和行一样支持增删改，且同样要同步改写公式引用
# （插一列会让 B 列变成 C 列，公式里的 B10 得跟着走）。


@router.post("/templates/{template_id}/cols", status_code=201)
def add_col(template_id: DbId, payload: ReportColAddIn, book_id: Optional[DbId] = None,
            user: SysUser = Depends(get_current_user), db: Session = Depends(get_db),
            _gate: ReportCtx = Depends(require_owned_template)):
    """在指定位置插入一列。默认沿用左边那一列的取数口径。

    P3-09：**取数口径（``kind``）就是这一列算的是什么数** —— 期末还是期初、
    本期发生额还是本年累计。插一列就是往这张表的口径上加了一列，必须留痕。
    """
    ctx = _gate
    try:
        _require_template_write(db, user, book_id)
        tpl = design_service.owned_template(ctx, template_id)
        result = design_service.add_col(
            ctx, tpl, col_no=payload.col_no, label=payload.label, kind=payload.kind,
            hidden=payload.hidden, width=payload.width)
    except ReportDesignError as exc:
        raise _fail(exc) from None
    db.commit()
    return result


@router.patch("/templates/{template_id}/cols/{col_no}")
def update_col(template_id: DbId, col_no: DbId, payload: ReportColPatch, book_id: Optional[DbId] = None,
               user: SysUser = Depends(get_current_user), db: Session = Depends(get_db),
               _gate: ReportCtx = Depends(require_owned_template)):
    """改一列。

    P3-09：**改 ``kind`` 就是改这一列取数的口径**（期末 → 期初）。页面照样
    渲染出一张「正常的」资产负债表，数字变了却不出错，事后查审计流水却
    没有任何一条指向这次改动 —— 审计报告点名的那条路径。改前的 ``kind``
    与 ``label`` 必须进 before。
    """
    ctx = _gate
    try:
        _require_template_write(db, user, book_id)
        tpl = design_service.owned_template(ctx, template_id)
        result = design_service.update_col(
            ctx, tpl, col_no, label=payload.label, kind=payload.kind,
            hidden=payload.hidden, width=payload.width)
    except ReportDesignError as exc:
        raise _fail(exc) from None
    db.commit()
    return result


@router.delete("/templates/{template_id}/cols/{col_no}")
def delete_col(template_id: DbId, col_no: DbId, book_id: Optional[DbId] = None,
               user: SysUser = Depends(get_current_user), db: Session = Depends(get_db),
               _gate: ReportCtx = Depends(require_owned_template)):
    """删一列。

    P3-09：删掉之后列的口径与那一列上的公式**都没法还原**，所以删除侧的
    快照必须留着。
    """
    ctx = _gate
    try:
        _require_template_write(db, user, book_id)
        tpl = design_service.owned_template(ctx, template_id)
        result = design_service.delete_col(ctx, tpl, col_no)
    except ReportDesignError as exc:
        raise _fail(exc) from None
    db.commit()
    return result
