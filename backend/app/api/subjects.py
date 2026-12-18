"""科目表。写路径已提取到 ``app.accounting.subjects``，这里只做 HTTP 包装。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from sqlalchemy import and_, any_, delete, func, select
from sqlalchemy.orm import Session

from app.accounting.audit_helper import log
from app.accounting.initialization import init_state, mark_subjects_ready
from app.accounting.subjects import (SubjectWriteError, create_subject as svc_create,
                                     delete_subject as svc_delete,
                                     normalize_code, update_subject as svc_update)
from app.accounting.subject_importer import parse_subject_workbook
from app.api.schemas import DbId, SubjectEditIn, SubjectIn, YearInt
from app.core.db import begin_repeatable_read, get_db
from app.core.deps import get_current_user, get_my_book, require_book_write
from app.core.uploads import UploadTooLarge, read_upload_sync as read_upload
from app.core.version_cache import book_version_stamp, cached_response
from app.ledger.catalog import get_year_catalog
from app.ledger.queries import subject_code_order
from app.models import Book, Entry, Period, Subject, SysUser, UserBook

router = APIRouter(prefix="/api/books/{book_id}/subjects", tags=["科目"])


def _http(exc: SubjectWriteError) -> HTTPException:
    return HTTPException(exc.status_code, exc.message)


def _normalize_code(code: str) -> str:
    """兼容旧调用点 / 旧测试：领域层抛业务异常，HTTP 层映射成 400。"""
    try:
        return normalize_code(code)
    except SubjectWriteError as exc:
        raise _http(exc) from exc


def _tree(rows: list[Subject], current_year_activity: set[int] | None = None) -> list[dict]:
    current_year_activity = current_year_activity or set()
    by_parent: dict[int | None, list[Subject]] = {}
    for s in rows:
        by_parent.setdefault(s.parent_id, []).append(s)
    for lst in by_parent.values():
        lst.sort(key=subject_code_order)

    def build(parent):
        return [
            {
                "id": s.id, "code": s.code, "name": s.name, "level": s.level,
                "category": s.category, "direction": s.direction, "is_leaf": s.is_leaf,
                "carry_forward": s.carry_forward, "active": s.active,
                "qty_calc": s.qty_calc, "aux_calc": s.aux_calc, "fx_calc": s.fx_calc,
                "has_current_year_activity": s.id in current_year_activity,
                "children": build(s.id) if s.id in by_parent else [],
            }
            for s in by_parent.get(parent, [])
        ]

    return build(None)


@router.get("")
def list_subjects(book: Book = Depends(get_my_book), db: Session = Depends(get_db),
                  include_inactive: bool = Query(False),
                  year: YearInt | None = Query(None, description="会计年度；不传取账套当前在记的那一年"),
                  request: Request = None):
    """include_inactive=true 时连停用科目一起返回：编辑老凭证时，
    老凭证上挂的那个科目可能已经停用，不返回的话格子里就空了。"""
    from app.accounting.years import resolve_year

    begin_repeatable_read(db)
    resolved = resolve_year(db, book, year)
    stamp = book_version_stamp(db, book.id, years=[resolved])
    key = (book.id, resolved, include_inactive, stamp)

    def _produce():
        cat = get_year_catalog(db, book.id, resolved, data_version=book.data_version)
        rows = list(cat.items) if include_inactive else [s for s in cat.items if s.active]
        bounds = db.execute(
            select(func.min(Period.ord), func.max(Period.ord))
            .where(Period.book_id == book.id, Period.year == resolved)
        ).first()
        if bounds and bounds[0] is not None and bounds[1] is not None:
            lo, hi = int(bounds[0]), int(bounds[1])
            current_year_activity = set(db.scalars(
                select(Entry.subject_id)
                .where(Entry.book_id == book.id,
                       Entry.period_ord >= lo,
                       Entry.period_ord <= hi,
                       Entry.amount != 0)
                .distinct()
            ).all())
        else:
            current_year_activity = set()
        return _tree(rows, current_year_activity)

    return cached_response(
        "api_subjects_tree",
        key,
        _produce,
        request=request,
        verify_key=lambda: (book.id, resolved, include_inactive,
                            book_version_stamp(db, book.id, years=[resolved])),
    )


@router.get("/flat")
def flat_subjects(book: Book = Depends(get_my_book), db: Session = Depends(get_db),
                  include_parents: bool = Query(
                      False, description="是否连上级科目一起返回。报表公式可以引用"
                                         "上级科目并自动汇总其下所有末级；凭证录入、"
                                         "发票制证这些地方仍然只要末级。"),
                  include_inactive: bool = Query(
                      False, description="是否连停用科目一起返回；历史资金线导出需要。"),
                  year: YearInt | None = Query(None, description="会计年度；不传取账套当前在记的那一年"),
                  request: Request = None):
    from app.accounting.years import resolve_year

    begin_repeatable_read(db)
    resolved = resolve_year(db, book, year)
    dv = int(book.data_version or 0)
    key = (book.id, resolved, include_parents, include_inactive, dv)

    def _produce():
        cat = get_year_catalog(db, book.id, resolved, data_version=dv)
        rows = cat.items if include_parents else cat.flag_leaves
        if not include_inactive:
            rows = [s for s in rows if s.active]
        return [{"id": s.id, "code": s.code, "name": s.name, "direction": s.direction,
                 "level": s.level, "category": s.category, "is_leaf": s.is_leaf,
                 "carry_forward": s.carry_forward, "active": s.active,
                 "qty_calc": s.qty_calc, "aux_calc": s.aux_calc, "fx_calc": s.fx_calc} for s in rows]

    return cached_response("api_subjects_flat", key, _produce, request=request)


@router.get("/frequent")
def frequent_subjects(book: Book = Depends(get_my_book), db: Session = Depends(get_db),
                      limit: int = Query(20, ge=1, le=100),
                      year: YearInt | None = Query(None, description="会计年度；不传取账套当前在记的那一年"),
                      request: Request = None):
    """最常用的末级科目：按这张账里已录入的分录数排。

    凭证录入时同一个科目一天要按几十次，摆在第一屏比让人去搜快得多。
    柠檬云这一栏叫「AI推荐」，我们没有模型，就用真实使用频次顶上 ——
    它比任何推荐算法都更贴近这个人、这套账自己的记账习惯。

    **按年度统计**：分录挂在各年自己的科目上，2026 年用得多的科目
    对 2027 年没有参考价值（那张表可能是新换的）。
    """
    from app.accounting.years import resolve_year

    begin_repeatable_read(db)
    resolved = resolve_year(db, book, year)
    stamp = book_version_stamp(db, book.id, years=[resolved])
    key = (book.id, resolved, limit, stamp)

    def _produce():
        cat = get_year_catalog(db, book.id, resolved, data_version=book.data_version)
        bounds = db.execute(
            select(func.min(Period.ord), func.max(Period.ord))
            .where(Period.book_id == book.id, Period.year == resolved)
        ).first()
        if not bounds or bounds[0] is None or bounds[1] is None:
            return []
        lo, hi = int(bounds[0]), int(bounds[1])
        active_leaf_ids = [s.id for s in cat.items if s.active and s.is_leaf]
        if not active_leaf_ids:
            return []
        rows = db.execute(
            select(Entry.subject_id, func.count().label("n"))
            .where(Entry.book_id == book.id,
                   Entry.subject_id == any_(active_leaf_ids),
                   Entry.period_ord >= lo,
                   Entry.period_ord <= hi)
            .group_by(Entry.subject_id)
            .order_by(func.count().desc(), Entry.subject_id)
            .limit(limit)
        ).all()
        out = []
        for r in rows:
            s = cat.by_id.get(r.subject_id)
            if s is None or not s.active or not s.is_leaf:
                continue   # 只推荐能真正记账的末级科目
            out.append({"id": s.id, "code": s.code, "name": s.name, "category": s.category,
                        "direction": s.direction, "is_leaf": s.is_leaf, "used": r.n})
        return out

    return cached_response("api_subjects_frequent", key, _produce, request=request)


def _subject_import_state(db: Session, book_id: int, year: int) -> dict:
    """能不能覆盖导入**这个年度**的科目表。

    实现搬到了 ``app.accounting.initialization`` —— 初始化状态要用同一份计数，
    两边各查一遍的话，「账套列表说能导入、点进去说不能」这种不一致迟早出现。
    这里保留原名：本文件的调用点与既有测试都按这个名字认它。
    """
    from app.accounting.initialization import subject_import_state

    return subject_import_state(db, book_id, year)


def _import_blockers(state: dict) -> list[str]:
    """覆盖导入被谁挡住 —— **点名到表**（审查 F17）。

    只说「已有业务数据」时，用户看到的是删科目撞 23503 之后那句
    「引用了不存在的关联数据」，既不知道是发票配置还是资金线对账单挡着。
    """
    reasons = []
    if state.get("voucher_count"):
        reasons.append(f"凭证 {state['voucher_count']} 张")
    if state.get("entry_count"):
        reasons.append(f"分录 {state['entry_count']} 条")
    if state.get("invoice_config_count"):
        reasons.append(f"发票配置 {state['invoice_config_count']} 份引用了这些科目")
    if state.get("invoice_rule_count"):
        reasons.append(f"发票科目规则 {state['invoice_rule_count']} 条引用了这些科目")
    if state.get("bank_statement_count"):
        reasons.append(f"资金线对账单 {state['bank_statement_count']} 份引用了这些科目")
    if state.get("bank_statement_rule_count"):
        reasons.append(f"流水科目规则 {state['bank_statement_rule_count']} 条引用了这些科目")
    if state.get("bank_statement_row_subject_count"):
        reasons.append(
            f"流水对方科目 {state['bank_statement_row_subject_count']} 条引用了这些科目")
    return reasons


def _parse_subject_upload(file: UploadFile, data: bytes | None = None) -> tuple[dict, str]:
    filename = file.filename or "未命名科目表"
    suffix = filename.lower()
    if not (suffix.endswith(".xls") or suffix.endswith(".xlsx")):
        raise HTTPException(400, "只支持 .xls 或 .xlsx 格式的科目表")
    try:
        if data is None:
            data = read_upload(
                file,
                label="科目表",
                hint="请拆成更小的文件或删除无关工作表后重试",
            )
        parsed = parse_subject_workbook(data, filename)
    except UploadTooLarge as exc:
        raise HTTPException(413, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return parsed, filename


@router.post("/import/preview")
def preview_subject_import(
    file: UploadFile = File(...),
    book: Book = Depends(get_my_book),
    db: Session = Depends(get_db),
    _link: UserBook = Depends(require_book_write),
    year: YearInt | None = Query(None, description="会计年度；不传取账套当前在记的那一年"),
):
    """解析外部科目表并返回预览，不修改账套。"""
    from app.accounting.years import resolve_year

    try:
        data = read_upload(
            file,
            label="科目表",
            hint="请拆成更小的文件或删除无关工作表后重试",
        )
    except UploadTooLarge as exc:
        raise HTTPException(413, str(exc)) from exc
    parsed, filename = _parse_subject_upload(file, data)
    resolved = resolve_year(db, book, year)
    state = _subject_import_state(db, book.id, resolved)
    # 期初不算「挡路」：它们会按**编码**搬到新科目表上（见 import_subjects）。
    # 凭证、分录与发票/资金线配置才是硬挡 —— 它们按科目 id 指着具体的行，
    # 换表就指空了（配置引用还会撞 RESTRICT 外键）。
    blocked = _import_blockers(state)
    blocked_reason = (
        f"{resolved} 年不能覆盖该年度的科目表：{'、'.join(blocked)}。"
        f"请先处理完这些数据，或换一个还没有数据的年度"
        if blocked else ""
    )
    remap_hint = (
        f"新科目表导入后，{resolved} 年的 {state['opening_count']} 条期初余额"
        f"会按科目编码搬到新科目上；新表里没有的编码若还有余额，导入会被拒绝"
        if state["opening_count"] > 0 else ""
    )
    return {
        "filename": filename,
        "source": "用友科目表" if parsed["file_format"] == "xls" else "Excel 科目表",
        **parsed,
        "current": state,
        "blocked_reason": blocked_reason,
        "remap_hint": remap_hint,
    }


@router.post("/import")
def import_subjects(
    file: UploadFile = File(...),
    book: Book = Depends(get_my_book),
    db: Session = Depends(get_db),
    user: SysUser = Depends(get_current_user),
    _link: UserBook = Depends(require_book_write),
    year: YearInt | None = Query(None, description="会计年度；不传取账套当前在记的那一年"),
):
    """确认覆盖**这个年度**的科目表：重新解析文件，并在一个事务内整表替换。

    **只动这一年的科目。** 别的年度的科目表一行都不碰 —— 这是「每个年度
    有自己的科目表」的全部意义：2027 年换一张科目表，2026 年正在用的
    那些科目、挂在它们上面的凭证与期初，全都原样不动。
    """
    from app.accounting.years import ensure_book_year, resolve_year

    try:
        data = read_upload(
            file,
            label="科目表",
            hint="请拆成更小的文件或删除无关工作表后重试",
        )
    except UploadTooLarge as exc:
        raise HTTPException(413, str(exc)) from exc
    parsed, filename = _parse_subject_upload(file, data)
    if not parsed["ok"]:
        raise HTTPException(400, f"科目表有 {parsed['error_count']} 个问题，请修正后再导入")
    if not parsed["subjects"]:
        raise HTTPException(400, "科目表没有可导入的科目")

    # 覆盖是破坏性操作。锁住账套后再次检查，避免预览与确认之间有人写入凭证。
    locked_book = db.scalar(select(Book).where(Book.id == book.id).with_for_update())
    if locked_book is None:
        raise HTTPException(404, "账套不存在")
    resolved = resolve_year(db, locked_book, year)
    state = _subject_import_state(db, locked_book.id, resolved)
    if not state["can_overwrite"]:
        raise HTTPException(
            409,
            f"{resolved} 年不能覆盖该年度的科目表：{'、'.join(_import_blockers(state))}。"
            f"请先处理完这些数据，或换一个还没有数据的年度",
        )

    old_count = state["subject_count"]
    book_year = ensure_book_year(db, locked_book, resolved)
    old_rule = book_year.subject_code_rule
    try:
        # **本年度的期初先读出来。**
        #
        # 覆盖导入要把本年度的科目整批删掉，而 ``period_opening.subject_id``
        # 的外键是 RESTRICT —— 被期初引用的科目删不掉，导入当场失败。
        #
        # 读的是**编码**而不是科目 id：期初的归属是编码的事，与它挂在哪一行
        # 科目上无关（1002 的期初就是 1002 的期初，哪怕新表里 1002 换了 id）。
        from app.accounting.years import (attach_openings, detach_openings,
                                           opening_code_gaps, openings_of)

        snapshots = openings_of(db, locked_book.id, resolved)

        # **搬不过去的先说清楚，再动任何东西。**
        #
        # 编码在新科目表里没有、而余额非零 → 拒绝，并列出差异。
        # 静默丢弃的后果是「钱没了，而借贷仍然平衡，系统自检不会报错」——
        # 这套系统反复强调的头号风险。所以这个检查必须在删科目**之前**做，
        # 让拒绝发生在零破坏的状态下。
        new_codes = {item["code"] for item in parsed["subjects"]}
        gaps = opening_code_gaps(snapshots, new_codes)
        if gaps:
            detail = "、".join(
                f"{g['code']}（{g['amount']}）" for g in gaps[:10]
            )
            more = f" 等 {len(gaps)} 个编码" if len(gaps) > 10 else ""
            raise HTTPException(
                409,
                f"新科目表里没有这些编码，而 {resolved} 年的期初余额挂在它们上面，"
                f"搬不过去：{detail}{more}。"
                f"请在新科目表里保留这些编码，或先清掉这些期初余额再导入",
            )

        # 期初摘下来：科目要删，期初必须先走（RESTRICT 外键）。
        detach_openings(db, locked_book.id, resolved)

        max_level = db.scalar(
            select(func.max(Subject.level)).where(
                Subject.book_id == locked_book.id, Subject.year == resolved)
        ) or 0
        # 自引用外键要求先删下级，再删上级；逐级删除也让这条路径不依赖数据库的
        # 删除计划，PostgreSQL 和测试数据库的行为保持一致。
        #
        # **只删本年度的**：``Subject.year == resolved`` 那个条件是这次改造的
        # 关键 —— 少了它，「覆盖 2027 的科目表」会顺手把 2026 的科目全删了，
        # 而 2026 的凭证正指着它们（``entry.subject_id`` 外键）。
        for level in range(max_level, 0, -1):
            db.execute(delete(Subject).where(
                Subject.book_id == locked_book.id,
                Subject.year == resolved,
                Subject.level == level,
            ))

        by_code: dict[str, Subject] = {}
        max_import_level = max(item["level"] for item in parsed["subjects"])
        for level in range(1, max_import_level + 1):
            created: list[tuple[dict, Subject]] = []
            for item in parsed["subjects"]:
                if item["level"] != level:
                    continue
                parent = by_code.get(item["parent_code"]) if item["parent_code"] else None
                subject = Subject(
                    book_id=locked_book.id,
                    year=resolved,
                    code=item["code"],
                    name=item["name"],
                    category=item["category"],
                    direction=item["direction"],
                    parent_id=parent.id if parent else None,
                    level=level,
                    is_leaf=item["is_leaf"],
                    carry_forward=item["carry_forward"],
                    qty_calc=item["qty_calc"],
                    aux_calc=item["aux_calc"],
                    fx_calc=item["fx_calc"],
                    sort_no=item["sort_no"],
                    active=True,
                    ext_attrs=item["ext_attrs"],
                )
                db.add(subject)
                created.append((item, subject))
            db.flush()
            for item, subject in created:
                by_code[item["code"]] = subject

        # 编码规则是**年度**的属性：2027 年换了一张结构不同的科目表，
        # 它的接号规则就该跟着换，2026 年正在用的规则不该被带着一起变。
        book_year.subject_code_rule = parsed["code_rule"] or book_year.subject_code_rule
        db.flush()

        # **期初搬回新科目上。**
        #
        # 新科目已经建好（``by_code`` 是「编码 → 新科目行」），期初按编码
        # 挂回去。金额没变，变的只是挂在哪一行上。
        #
        # 挂不上的（编码对不上）已经由 ``opening_code_gaps`` 挡在前面了 ——
        # 到这里还挂不上只剩「金额为零且编码不存在」，那种没有数字要搬，
        # 丢掉它不改变任何金额。
        remapped = attach_openings(db, locked_book.id, snapshots, by_code)

        # 导入科目表就是初始化第 1 步的完成动作 —— 无论这个动作是从初始化
        # 向导里点的，还是从「科目表」页面上点的。与 SET_OPENINGS 的标记
        # 一样放在同一个事务里：状态与数据要么一起成立，要么一起回滚。
        mark_subjects_ready(db, book_year, "IMPORT", refresh_source=True)
        log(
            db,
            action="IMPORT_SUBJECTS",
            entity="book",
            entity_id=locked_book.id,
            user=user,
            book_id=locked_book.id,
            detail=f"覆盖导入 {resolved} 年科目表 {filename}："
                   f"{old_count} → {len(parsed['subjects'])} 个科目"
                   + (f"，期初按编码搬回 {remapped} 条" if remapped else ""),
            before={"subject_count": old_count, "subject_code_rule": old_rule, "year": resolved},
            after={
                "subject_count": len(parsed["subjects"]),
                "subject_code_rule": parsed["code_rule"],
                "filename": filename,
                "file_format": parsed["file_format"],
                "year": resolved,
                "openings_remapped": remapped,
            },
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(locked_book)
    return {
        "ok": True,
        "year": resolved,
        "deleted": old_count,
        "created": len(parsed["subjects"]),
        "code_rule": parsed["code_rule"],
        "filename": filename,
        # 初始化向导等的就是这份「第 1 步已完成」，随响应一起回去，
        # 前端不用再发一次 /init 才把下一步解锁
        "init": init_state(db, locked_book, resolved),
    }


@router.post("", status_code=201)
def create_subject(payload: SubjectIn, book: Book = Depends(get_my_book),
                   db: Session = Depends(get_db), user: SysUser = Depends(get_current_user),
                   _link: UserBook = Depends(require_book_write),
                   year: YearInt | None = Query(None, description="会计年度；不传取账套当前在记的那一年")):
    """在**某个年度**的科目表里新建科目。

    年度从两处取：查询参数优先、请求体兜底。过去只读查询参数，而前端把年度
    放在请求体里，于是年度被静默丢掉，退回「账套当前在记的那一年」——
    2023 年那张科目表上建下级，后端却按 2026 年认父科目。
    """
    from app.accounting.years import resolve_year

    resolved = resolve_year(db, book, year if year is not None else payload.year)
    try:
        s = svc_create(
            db, book=book, year=resolved, code=payload.code, name=payload.name,
            category=payload.category, direction=payload.direction,
            parent_id=payload.parent_id, carry_forward=payload.carry_forward,
            sort_no=payload.sort_no, qty_calc=payload.qty_calc,
            aux_calc=payload.aux_calc, fx_calc=payload.fx_calc,
            user=user, commit=True,
        )
    except SubjectWriteError as exc:
        raise _http(exc) from exc
    return {"id": s.id, "code": s.code, "name": s.name}


@router.patch("/{subject_id}")
def update_subject(subject_id: DbId, payload: SubjectEditIn, book: Book = Depends(get_my_book),
                   db: Session = Depends(get_db), user: SysUser = Depends(get_current_user),
                   _link: UserBook = Depends(require_book_write)):
    try:
        s = svc_update(
            db, book=book, subject_id=subject_id,
            changes=payload.model_dump(exclude_unset=True), user=user, commit=True,
        )
    except SubjectWriteError as exc:
        raise _http(exc) from exc
    return {"id": s.id, "code": s.code, "name": s.name}


@router.delete("/{subject_id}")
def delete_subject(subject_id: DbId, book: Book = Depends(get_my_book),
                   db: Session = Depends(get_db), user: SysUser = Depends(get_current_user),
                   _link: UserBook = Depends(require_book_write)):
    try:
        svc_delete(db, book=book, subject_id=subject_id, user=user, commit=True)
    except SubjectWriteError as exc:
        raise _http(exc) from exc
    return {"ok": True}
