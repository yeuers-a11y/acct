"""报表模板的读与改 —— **服务层**。

**为什么这一层存在。** 报表模板能改的东西有十几种（模板名/备注、行、列、
单元格公式、增删行列带来的公式引用改写、列口径与公式取数口径的一致性……），
而它们**只有一份正确实现**：``app/api/reports.py`` 里那些端点里的校验与
改写逻辑。改报表就是改**这张表怎么算账** —— 同一处规则写两遍，迟早有一份
先漂走，而漂走的那份不会报错，只会让报表算出一个「看起来正常」的数字。

所以：**REST（``app/api/reports.py``）与 MCP（``app/mcp/tools/reports.py``）
都调这里**，两边都不再自己实现一遍。REST 那层只剩三件事：HTTP 依赖、
状态码、以及把 ``ReportDesignError`` 翻成 ``HTTPException``。

**领域错误只有一种。** 这一层不抛 ``HTTPException``（那是 HTTP 层的类型，
让服务层依赖它就把两个方向焊死了），而是抛 :class:`ReportDesignError`，
带一个 ``status``：调用方按自己的协议翻它 —— REST 翻成同状态码的
``HTTPException``，MCP 翻成对应 code 的 ``McpError``。**同一句话，两边都
原样回给用户**。

**事务由调用方掌握。** 这里**不 commit** —— 一个批次里的多个动作要么一起
生效、要么一起回滚，边界在调用方（MCP 一次提交一串动作；REST 一个端点一个
动作，各自 commit）。

**归属规则（三种，别混）**：

* **可见**：官方内置基线（``book_id IS NULL``）与本账套自己的模板。别人
  账套的模板**当不存在**（404，不是 403 —— 403 等于告诉对方「这个 id 存在」）。
* **可写**：本账套自己的模板。内置基线**不接受直接写入** —— 它是所有账套共看
  的一份；要改它先 :func:`fork_template`（写时复制）。
* **MCP 的自动写时复制**：agent 说「改资产负债表」时，它不知道也不需要知道
  写时复制这件事。:func:`writable_template` 遇到内置基线会**先复制一份到本
  账套再改** —— 与网页「进入设计模式时先 fork」是同一件事。
"""
from __future__ import annotations

import hashlib
import json
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.accounting.audit_helper import log
from app.accounting.subject_code_locks import lock_subject_code_configuration
from app.accounting.util import constraint_name
from app.core.deps import normalize_role
from app.models import (Book, ReportCell, ReportCol, ReportRow, ReportTemplate,
                        SysUser, UserBook)
from app.reports.evaluate import COL_KINDS, KIND_MEASURES, caliber_conflicts
from app.reports.fields import object_of
from app.reports.formula import (NON_FORMULA_KINDS, FormulaError, Parser,
                                 no_to_col, rewrite_refs)

#: 单次保存公式的单元格数量上限。与模板导入的 ``ImportCell`` 列表同一口径
#: （``app/reports/import_schema.py``：``cells = Field(max_length=16000)``）。
#: 不给上限时，一个请求可以带着几十万条进来，每条一次 SELECT + INSERT，
#: 全在同一个事务里把库按住几分钟，并在 report_cell 灌进永远不会被渲染的垃圾行。
MAX_SAVE_CELLS = 16000


class ReportDesignError(Exception):
    """报表改动失败。

    ``status`` 是 **HTTP 语义的状态码**（400 / 403 / 404），调用方按它翻成
    自己协议的错误。带着它走是为了让 REST 与 MCP 回**同一句话** ——
    「至少要保留一个数值列」这条提示不该在网页上一种说法、在 MCP 里另一种。
    """

    def __init__(self, message: str, *, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass(frozen=True)
class ReportCtx:
    """一次报表改动所处的环境。

    ``reason`` 是**变更依据**（谁/为什么改）。它进审计流水的 detail ——
    报表口径是这家单位「怎么算账」的定义，改了必须能说清为什么改。
    """

    db: Session
    book: Book
    user: SysUser
    reason: str = ""


def _detail(ctx: ReportCtx, text: str) -> str:
    """审计 detail：带上变更依据（给了才带）。"""
    return f"{text}；变更依据：{ctx.reason}" if ctx.reason else text


# --------------------------------------------------------------------- 门禁


def template_write_link(db: Session, user: SysUser, book_id: int | None) -> UserBook:
    """「以谁的身份改这张表」的授权行。查不到就 403 / 400。

    文案与 ``core/deps.py::_link_or_403`` **逐字一致**（「没有该账套的访问
    权限」）—— 同一件事两处措辞不同，调用方就要写两套判断。
    """
    if book_id is None:
        raise ReportDesignError(
            "报表模板归属账套，必须用 book_id 指明你以哪个账套的身份修改",
            status=400)
    link = db.scalar(select(UserBook).where(
        UserBook.user_id == user.id, UserBook.book_id == book_id))
    if link is None:
        raise ReportDesignError("没有该账套的访问权限", status=403)
    return link


def require_template_write(db: Session, user: SysUser, book_id: int | None,
                           *, link: Optional[UserBook] = None) -> UserBook:
    """改报表模板 = 改**本账套**的口径：要求「明确的账套 + 该账套的 OWNER」。

    审计 P1-5：``book_id`` 以前是**可选**查询参数，缺省时条件退化成
    「该用户在任意账套非 VIEWER」。于是「在账套 B 是会计、在账套 A 是只读」
    的人不带 ``book_id`` 调 ``POST /api/reports/templates`` 就能过门禁。
    模板按账套隔离（迁移 0020）之后这条更要说清：**模板不再是全局口径**，
    改的就是当前账套自己那份，所以门禁就该看当前账套的角色。

    两道 fail-closed 的闸：

    1. **必须显式给 book_id**。没有目标账套就没有「以谁的身份改」这件事，
       缺省放行等于把门重新打开。管理员也不例外：目标账套还要进审计
       日志的 ``book_id`` 列。
    2. **要求 OWNER**，不认「不是 VIEWER 就放行」这种黑名单判断。角色认不
       出来一律当拒绝（与 ``frontend/src/stores/session.js::canWrite`` 一致）。

    **角色必须先归一化再比（审计 P3-12）。** 这里原来写的是
    ``link.role != "OWNER"`` —— 大小写敏感的原始字面量，而
    ``app/models/system.py`` 早就写明「大小写归一化交给应用层
    （``deps.normalize_role``）做」。于是同一份角色在
    ``app/api/books.py``（用 ``normalize_role``）放行、在报表侧却被拒：
    ``'owner'`` / ``'OWNER '`` / ``'OWNER\\n'`` 全都判成「不是 OWNER」。
    方向是 fail-closed（是**误拒合法用户**，不是越权），但口径分裂本身就是
    bug —— 一个人换个入口就改了权限。现在与 ``books.py`` / ``printing.py``
    用同一个 ``normalize_role``，三边对同一份数据给出同一个答案。

    **归档闸不在这里**：收着的账套（会话结束）该不该拒，是**网页端**的策略
    —— 网页端在调本函数之后补一道 ``archive.gate``（会话还活着就续期），
    顺序与原来一致（归档先于角色）。MCP 那一侧没有会话，**fail-closed**：
    MCP 的写入口一律拒收起来的账套（提案那边同理，见 ``mcp_proposals.py``）。
    """
    if link is None:
        link = template_write_link(db, user, book_id)
    if user.is_admin:
        return link
    if normalize_role(link.role) != "OWNER":
        raise ReportDesignError(
            "报表公式是本账套的口径，只有账套所有者或管理员可以修改", status=403)
    return link


def visible_template(db: Session, template_id: int, book: Book) -> ReportTemplate:
    """取出「当前账套看得见」的那份模板，否则 404。

    看得见 = 官方基线（``book_id IS NULL``）**或**归属当前账套。别的账套的
    模板一律当不存在 —— 不是 403，是 404：403 等于告诉对方「这个 id 确实
    存在，只是你没权限」，那本身就是信息泄露（能拿它去枚举别的账套
    建过几张报表、改过什么名字）。
    """
    tpl = db.get(ReportTemplate, template_id)
    if tpl is None or (tpl.book_id is not None and tpl.book_id != book.id):
        raise ReportDesignError("报表模板不存在", status=404)
    return tpl


def visible_templates(db: Session, book_id: int) -> list[ReportTemplate]:
    """这个账套看得见的模板：官方基线 + 本账套自己的，**按 code 去重**。

    官方基线（``book_id IS NULL``）和本账套的副本可能同 code 并存 —— 副本就是
    「这个账套改过这张内置表」的产物。按 code 去重时**本账套优先**：用户改过
    的永远是改过那份，没改过的账套看基线。不去重的话，账套 A 改了内置利润表，
    列表里会同时冒出「利润表」和「利润表」两张，用户点开哪张全凭上下顺序。

    顺序按 id（基线先、副本后），与网页端一直看到的顺序一致。
    """
    rows = db.scalars(select(ReportTemplate).where(
        (ReportTemplate.book_id.is_(None)) | (ReportTemplate.book_id == book_id)
    ).order_by(ReportTemplate.id)).all()
    by_code: dict[str, ReportTemplate] = {}
    for t in rows:
        by_code[t.code] = t
    return list(by_code.values())


def resolve_template(db: Session, book_id: int, template_code: str) -> ReportTemplate:
    """按 **code** 解析一张对账套可见的模板（**本账套副本优先**）。

    code 是模板的稳定标识（内置表是 ``BALANCE_SHEET`` / ``INCOME_SHEET``，
    自建表是 ``CUSTOM_xxxx``），比 id 好用：id 是账套内的一串整数，agent
    拿它去调别的账套毫无意义，而 code 在同一份部署里是全局可读的。

    **副本优先**：内置基线与本账套副本可以同 code 并存（副本就是「这个账套
    改过这张内置表」的产物），此时要改的是副本 —— 改了副本，改动只落在本账套。
    """
    rows = db.scalars(
        select(ReportTemplate).where(
            ReportTemplate.code == template_code,
            (ReportTemplate.book_id.is_(None)) | (ReportTemplate.book_id == book_id),
        ).order_by(ReportTemplate.book_id.is_(None))).all()
    if not rows:
        raise ReportDesignError(f"报表模板不存在：{template_code}", status=404)
    # 排序 ``book_id.is_(None)`` 升序 ⇒ False 在前（副本），True 在后（基线）。
    return rows[0]


def writable_template(ctx: ReportCtx, template_code: str) -> tuple[ReportTemplate, bool]:
    """取一张**可写**的模板，并按需做**写时复制**。

    返回 ``(模板, 是否刚复制过)``。

    **遇到官方内置基线时先复制一份到本账套再改。** 内置表是所有账套共看的
    一份，直接改会立刻扩散到别的账套去；而 agent 不知道「写时复制」这件事，
    也不该知道 —— 网页那边是「进入设计模式时自动 fork」，agent 这边是
    「你说改哪张表，我把它变成这张账套自己的那张」。

    这与 REST 的 :func:`fork_template` 是同一套机制的两种触发方式：网页由
    前端显式调 fork，这里由服务层在改动前自动做。
    """
    tpl = resolve_template(ctx.db, ctx.book.id, template_code)
    if tpl.book_id == ctx.book.id:
        return tpl, False
    # 内置基线 ⇒ 复制一份归属本账套。
    forked = fork_template(ctx, tpl.id)
    return ctx.db.get(ReportTemplate, forked["id"]), True


def owned_template(ctx: ReportCtx, template_id: int) -> ReportTemplate:
    """严格归属：必须是**本账套自己那份**模板。

    与读路径最大的不同在这里 —— **官方内置基线（``book_id IS NULL``）
    不接受任何直接写入**。它是所有账套共看的那一份，任何写都会立刻扩散到
    别的账套去。真的要改它，走 :func:`fork_template`：先复制一份归属当前
    账套，改副本。基线因此永远是干净的出厂状态。

    **为什么基线回 400 而不是 404（顺序是刻意的，不是随手排的）。**
    本函数原本先判 ``tpl.book_id != book_id`` 回 404，而 ``book_id`` 已被
    门禁保证非 None，于是「基线」（``book_id IS NULL``）必然先被 404 拦掉 ——
    下面那句解释「怎么改基线」的 400 永远到不了用户面前，只留下一句无从理解
    的「报表模板不存在」。

    把基线提到 404 之前不会重新引入存在性泄露：404 那条要防的是**别的账套
    的私有模板**，403 等于告诉对方「这个 id 确实存在」，能拿它去枚举别人
    建过几张报表、改过什么名字。而基线是**公开的** —— 每个账套的报表列表里
    都列着它们，id 集合根本不是秘密。对一个谁都能看见的东西回一句
    「不能这么改，去设计模式」不泄露任何新信息。
    """
    tpl = ctx.db.get(ReportTemplate, template_id)
    if tpl is None:
        raise ReportDesignError("报表模板不存在", status=404)
    # 基线在 404 之前，理由见 docstring。
    if tpl.book_id is None:
        raise ReportDesignError(
            "系统内置报表是所有账套共用的原版，不能直接改；"
            "进入设计模式后会先复制一份到当前账套，改那份", status=400)
    if tpl.book_id != ctx.book.id:
        # 别人的模板与不存在的模板一样回 404。
        raise ReportDesignError("报表模板不存在", status=404)
    return tpl


# --------------------------------------------------------------------- 结构读取


def design_of(db: Session, tpl: ReportTemplate) -> dict:
    """模板的行 / 列 / 单元格公式结构。

    **行带 ``style``。** 内置资产负债表是**双栏**表，右栏（负债和所有者权益
    那一半）的项目名、行次、缩进、加粗都只存在 ``style`` 里（见
    ``seed/builtin_reports.py``）—— 没有它，agent 看到的就只是半张表。
    """
    rows = db.scalars(select(ReportRow).where(ReportRow.template_id == tpl.id)
                      .order_by(ReportRow.row_no)).all()
    cols = db.scalars(select(ReportCol).where(ReportCol.template_id == tpl.id)
                      .order_by(ReportCol.col_no)).all()
    # 单元格也必须排序。rows / cols 排了、cells 没排，于是同一个模板两次
    # 打开可能给出不同顺序的公式列表 —— 堆顺序一变就变。设计页按地址渲染
    # 不在乎顺序，但这份返回是给调用方的事实描述，顺序不定就没法比对、
    # 没法缓存，写时复制那种「复制前后的结构必须逐条相等」的校验也会
    # 变成随机红。
    cells = db.scalars(select(ReportCell).where(ReportCell.template_id == tpl.id)
                      .order_by(ReportCell.row_no, ReportCell.col_no)).all()
    return {
        "template": {"id": tpl.id, "code": tpl.code, "name": tpl.name,
                     "type": tpl.type, "remark": tpl.remark,
                     "is_builtin": tpl.is_builtin, "book_id": tpl.book_id},
        "rows": [{"row_no": r.row_no, "label": r.label, "indent": r.indent,
                  "bold": r.bold, "hidden": r.hidden, "style": object_of(r.style)}
                 for r in rows],
        "cols": [{"col_no": c.col_no, "label": c.label, "kind": c.kind,
                  "hidden": c.hidden, "width": c.width} for c in cols],
        "cells": [{"row_no": c.row_no, "col_no": c.col_no, "formula": c.formula}
                  for c in cells],
    }


def structure_digest(design: dict) -> str:
    """模板结构的**指纹**（sha256 十六进制）。

    用来做**乐观并发**：调用方读完结构拿到一个指纹，提交改动时带上它，
    服务端比对当前结构 —— 对不上说明**在你读之后有人改过这张表**，
    整批拒绝，而不是把人家的改动盖掉。

    **只覆盖结构**（行/列/单元格公式/模板名与备注），不覆盖审计字段
    （谁改的、什么时候改的）。指纹变了 = 表的**样子或算法**变了。

    **顺序与键序必须固定。** 同一个结构的两次计算要给出同一个指纹，
    否则指纹就白给了 —— 所以行按行号、列按列号排好（``design_of`` 已经
    排过），而 ``style`` 这类字典用 ``sort_keys=True`` 排键。
    """
    payload = {
        "code": design["template"]["code"],
        "name": design["template"]["name"],
        "remark": design["template"]["remark"],
        "rows": [{"row_no": r["row_no"], "label": r["label"], "indent": r["indent"],
                  "bold": r["bold"], "hidden": r["hidden"], "style": r["style"]}
                 for r in design["rows"]],
        "cols": [{"col_no": c["col_no"], "label": c["label"], "kind": c["kind"],
                  "hidden": c["hidden"], "width": c["width"]}
                 for c in design["cols"]],
        "cells": [{"row_no": c["row_no"], "col_no": c["col_no"],
                   "formula": c["formula"]}
                  for c in design["cells"]],
    }
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _lock_template(ctx: ReportCtx, tpl: ReportTemplate) -> ReportTemplate:
    """锁住并刷新模板行，串行化同一张表的全部结构修改。

    写操作不是单条 UPDATE：插一行会移位整段行号并改公式，改单元格会先查
    再决定更新还是插入。各请求若都拿修改前的骨架来写，会撞唯一约束或用旧
    结构覆盖新结构。锁模板行后，后到者拿到锁时重新读一遍现状再决定怎样改；
    别的账套读基线不拿这把锁，不会被编辑阻塞。
    """
    locked = ctx.db.scalar(
        select(ReportTemplate)
        .where(ReportTemplate.id == tpl.id)
        .with_for_update()
        .execution_options(populate_existing=True))
    if locked is None:
        raise ReportDesignError("报表模板不存在", status=404)
    return locked


# --------------------------------------------------------------------- 内部改写


def _check_formula(src: str, row_no: int, col_no: int) -> None:
    """存之前先过一遍**语法**（只解析，不求值，所以不碰数据库）。

    为什么不能只靠渲染期兜底：渲染是**逐格**的，一个语法错的格子只是那一格
    显示一行红字，可它已经把整张表变成「有错」状态；而用户改完公式保存时
    什么提示都没有，第二天才在报表页看到。存的时候拦一下，错误出现在
    **输入的那一刻**，400 + 能照着改的文案。

    只查语法是有意的：``科目("还没建的编码", ...)`` 语法没问题，只是现在
    取不到数 —— 那是求值期的事，拦住它会让「先建公式再补科目」这种正常
    做法没法保存。
    """
    if not (src or "").strip():
        return
    try:
        Parser(src).parse()
    except FormulaError as e:
        raise ReportDesignError(
            f"第 {row_no} 行 / {col_no} 列的公式语法错误：{e}", status=400) from None


#: 行号位移的临时偏移。必须够大，确保搬走的行号不会撞上任何现存行号。
_ROW_SHIFT = 100_000


@contextmanager
def _shift_rows(db: Session, template_id: int, at: int, direction: int):
    """在第 ``at`` 行处插入/删除一行，把后缀整体平移一格。

    ``uq_report_row`` / ``uq_report_cell`` 是**即时**唯一约束，直接把 5 改成 6
    会在中间态与还停在 6 的行撞库（Postgres 不保证 UPDATE 的执行顺序）。
    这里先整体挪到 ``_ROW_SHIFT`` 之外的空档，flush，再落到最终行号。
    """
    rows = list(db.scalars(
        select(ReportRow).where(ReportRow.template_id == template_id)).all())
    cells = list(db.scalars(
        select(ReportCell).where(ReportCell.template_id == template_id)).all())

    moved_rows = [r for r in rows if r.row_no >= at]
    moved_cells = [c for c in cells if c.row_no >= at]

    # 阶段一：整段挪进空档
    for r in moved_rows:
        r.row_no += _ROW_SHIFT
    for c in moved_cells:
        c.row_no += _ROW_SHIFT
    db.flush()

    try:
        yield
        db.flush()
        # 阶段二：先退回空档，再按 direction 落到最终行号。
        # 注意是「-SHIFT + direction」，不能直接 += direction，否则会停在空档里。
        for r in moved_rows:
            r.row_no = r.row_no - _ROW_SHIFT + direction
        for c in moved_cells:
            c.row_no = c.row_no - _ROW_SHIFT + direction
        db.flush()
    except Exception:
        db.rollback()
        raise


@contextmanager
def _shift_cols(db: Session, template_id: int, at: int, direction: int):
    """在第 ``at`` 列处插入/删除一列，把后缀整体平移一格。

    和 :func:`_shift_rows` 同一个理由：``uq_report_col`` / ``uq_report_cell`` 是即时
    唯一约束，直接改列号会在中间态撞库。
    """
    cols = list(db.scalars(
        select(ReportCol).where(ReportCol.template_id == template_id)).all())
    cells = list(db.scalars(
        select(ReportCell).where(ReportCell.template_id == template_id)).all())

    moved_cols = [c for c in cols if c.col_no >= at]
    moved_cells = [c for c in cells if c.col_no >= at]

    for c in moved_cols:
        c.col_no += _ROW_SHIFT
    for c in moved_cells:
        c.col_no += _ROW_SHIFT
    db.flush()

    try:
        yield
        db.flush()
        for c in moved_cols:
            c.col_no = c.col_no - _ROW_SHIFT + direction
        for c in moved_cells:
            c.col_no = c.col_no - _ROW_SHIFT + direction
        db.flush()
    except Exception:
        db.rollback()
        raise


def _rewrite_formulas(db: Session, template_id: int, *, row_shift=None, col_shift=None,
                      drop_row: int | None = None, drop_col: int | None = None
                      ) -> tuple[int, list[dict]]:
    """行列位移后，把整张表的公式引用同步改一遍。

    要改的是**全部**单元格，不只是被挪动的那些：第 5 行的公式完全可能引用
    第 20 行。只改被挪的格子，另一半引用会静默失准。

    ``drop_row`` / ``drop_col`` 是被删掉的那一行/列 —— 指向它的引用按 0
    处理而不是跟着上移（审计 P1-13：以前删第 35 行，引用 ``B35`` 的公式会
    静默指向原第 34 行，报表照常渲染出一个错误的数字）。

    返回 ``(改写条数, 被删行/列牵走的引用清单)``。

    **第二项是给调用方看的**：「哪些格子的公式原来指着被删掉的那一行/列」。
    改写器只给改完的字符串，不说哪几处被动过 —— 而「公式里的一项变成 0」
    是**静默**的：报表照常渲染出一个数，用户看不出来合计少了一块。
    清单里的 ``row_no`` / ``col_no`` 是**改完之后**这张表里的位置，
    ``before`` 里地址用的还是删行之前的编号。
    """
    touched = 0
    dropped: list[dict] = []
    for c in db.scalars(select(ReportCell)
                        .where(ReportCell.template_id == template_id)).all():
        old = c.formula
        new = rewrite_refs(old, row_shift=row_shift, col_shift=col_shift,
                           drop_row=drop_row, drop_col=drop_col)
        if new != old:
            c.formula = new
            touched += 1
        if drop_row is not None or drop_col is not None:
            # 「只位移、不丢弃」会是什么样：那份结果就是审计 P1-13 里的
            # 静默别名（引用被删行 → 指向相邻行）。两边不一样，就说明这一处
            # 原本真的指着被删掉的那一行/列，现在被按 0 处理（区域则是收缩）。
            plain = rewrite_refs(old, row_shift=row_shift, col_shift=col_shift)
            if plain != new:
                dropped.append({"row_no": c.row_no, "col_no": c.col_no,
                                "before": old, "after": new})
    return touched, dropped


def _clone_skeleton(db: Session, src_id: int, dst_id: int) -> None:
    for r in db.scalars(select(ReportRow).where(ReportRow.template_id == src_id)).all():
        db.add(ReportRow(template_id=dst_id, row_no=r.row_no, label=r.label,
                         indent=r.indent, bold=r.bold, hidden=r.hidden,
                         style=object_of(r.style)))
    for c in db.scalars(select(ReportCol).where(ReportCol.template_id == src_id)).all():
        db.add(ReportCol(template_id=dst_id, col_no=c.col_no, label=c.label,
                         kind=c.kind, hidden=c.hidden, width=c.width))
    for c in db.scalars(select(ReportCell).where(ReportCell.template_id == src_id)).all():
        db.add(ReportCell(template_id=dst_id, row_no=c.row_no, col_no=c.col_no,
                          formula=c.formula))


# --------------------------------------------------------------------- 模板


def fork_template(ctx: ReportCtx, template_id: int) -> dict:
    """把一张模板复制一份归属当前账套 —— **写时复制的那一步**。

    * 目标**已经不是**内置基线（``book_id`` 就是当前账套）→ 什么都不做，
      直接返回它自己。反复进设计模式不会复制出一堆副本。
    * 目标是内置基线，而本账套**已有**同 code 的副本 → 返回那个副本。
      第二次改的还是同一份，不会越改越多。
    * 目标是内置基线且本账套没有副本 → 真复制一份（行、列、单元格公式
      整份带走，``_clone_skeleton``），归属当前账套。

    副本的 ``code`` 沿用基线的，``is_builtin`` 为 false（它是账套自己维护的
    表，可以删 —— 删了就回到看基线）。列表按 code 去重时副本优先，于是
    用户改过的那份就是他看到的那份，而别的账套继续看干净的基线。

    为什么不做成「保存时才发现要复制」：那样每个写端点都得在响应里回传
    新 id，前端十几处都要跟着切。现在把复制收在**进入设计模式这一个
    时刻**，写路径就完全不用知道写时复制这件事了。
    """
    lock_subject_code_configuration(ctx.db, int(ctx.book.id))
    src = visible_template(ctx.db, template_id, ctx.book)
    if src.book_id == ctx.book.id:
        return {"id": src.id, "code": src.code, "name": src.name, "forked": False}
    existing = ctx.db.scalar(select(ReportTemplate).where(
        ReportTemplate.book_id == ctx.book.id, ReportTemplate.code == src.code))
    if existing is not None:
        return {"id": existing.id, "code": existing.code, "name": existing.name,
                "forked": False}
    src = _lock_template(ctx, src)
    tpl = ReportTemplate(code=src.code, book_id=ctx.book.id, name=src.name,
                         type=src.type, remark=src.remark, is_builtin=False)
    try:
        with ctx.db.begin_nested():
            ctx.db.add(tpl)
            ctx.db.flush()
            _clone_skeleton(ctx.db, src.id, tpl.id)
            # **必须 flush**：``_clone_skeleton`` 只把行列 ``db.add`` 进去，而本仓的
            # Session 是 ``autoflush=False`` 的 —— 不 flush 就查，**这张副本看起来
            # 是空的**（``SELECT`` 看不到本轮 add 的行）。网页那条路靠路由末尾的
            # commit 兜住了，MCP 那条路是「复制完立刻改这一份」，中间没有 commit，
            # 于是改行会回一句「行不存在」。
            ctx.db.flush()
    except IntegrityError as exc:
        if constraint_name(exc) != "uq_report_template_book_code":
            raise
        existing = ctx.db.scalar(select(ReportTemplate).where(
            ReportTemplate.book_id == ctx.book.id,
            ReportTemplate.code == src.code))
        if existing is None:
            raise
        return {"id": existing.id, "code": existing.code, "name": existing.name,
                "forked": False}
    log(ctx.db, action="FORK_REPORT_TEMPLATE", entity="report_template",
        entity_id=tpl.id, user=ctx.user, book_id=ctx.book.id,
        detail=_detail(ctx, f"复制内置报表 {src.name}（{src.code}）到当前账套"),
        before={"template_id": src.id, "code": src.code, "book_id": src.book_id},
        after={"template_id": tpl.id, "code": tpl.code, "book_id": tpl.book_id})
    return {"id": tpl.id, "code": tpl.code, "name": tpl.name, "forked": True}


def create_template(ctx: ReportCtx, *, name: str, remark: str = "",
                    base_code: Optional[str] = "BALANCE_SHEET") -> dict:
    """新建报表模板：复制一份表结构，财务在此基础上改公式。

    新模板**一出生就归属当前账套**（``book_id``），不是「先全局、再按需
    隔离」。自建模板没有「先让所有人看到一份原版」的必要，留个归属更省心。
    """
    lock_subject_code_configuration(ctx.db, int(ctx.book.id))
    tpl = ReportTemplate(code=f"CUSTOM_{uuid.uuid4().hex[:10].upper()}",
                         book_id=ctx.book.id, name=name, type="CUSTOM",
                         remark=remark, is_builtin=False)
    ctx.db.add(tpl)
    ctx.db.flush()
    # base_code 按 code 找，且**只看当前账套看得见的**：本账套副本优先于
    # 同 code 的官方基线（与列表去重同一个口径，否则「以利润表为基础新建」
    # 可能复制到另一份去）。
    #
    # 排序必须**显式**写死，``.order_by(book_id.desc())`` 是反的：PostgreSQL 的
    # DESC 默认 NULLS FIRST，而官方基线恰恰是 ``book_id IS NULL``，于是
    # db.scalar() 取到的是出厂基线，把上面那句「副本优先」原样反过来 ——
    # 账套 fork 改过的那张利润表完全不影响新建出来的表，用户看着「以我改过
    # 的利润表为基础」得到一份原版，还找不到哪里出了错（本项目 PG 上实测过）。
    #
    # ``book_id IS NULL`` 对 NULL 行算出 true、对本账套行算出 false，ASC 排序下
    # false 在前（PG 的 ASC 默认 NULLS LAST）—— 「先本账套、后基线」由排序保证，
    # 不依赖 id 大小这类偶然。写法与 ``api/printing.py::_template`` 的默认模板
    # 取用同一个先例。后面的 book_id DESC 只用于「同 code 有多份本账套副本」时
    # 取最近建的那张，与列表去重的「副本覆盖基线」口径一致。
    base = ctx.db.scalar(select(ReportTemplate).where(
        ReportTemplate.code == base_code).where(
        (ReportTemplate.book_id.is_(None)) | (ReportTemplate.book_id == ctx.book.id)
    ).order_by(ReportTemplate.book_id.is_(None), ReportTemplate.book_id.desc())) \
        if base_code else None
    if base_code and base is None:
        # 拼错（或指向别的账套的私有表）不能静默建一张 0 行 0 列的空表：
        # 回执说「建好了」，用户打开却是一张什么都没有的表。
        raise ReportDesignError(
            f"没有编码为 {base_code} 的报表，不能以它为底稿新建 —— "
            "先读一次模板清单，按那里列的编码写；要空白表就传 null",
            status=400)
    if base is not None:
        base = _lock_template(ctx, base)
        _clone_skeleton(ctx.db, base.id, tpl.id)
    else:
        # 空白表也要有第 1 列「项目」：它是固定列，而 add_col 拒绝插入第 1 列
        # —— 不给的话这张表永远补不出项目列，一格数都显示不出来。
        ctx.db.add(ReportCol(template_id=tpl.id, col_no=1, label="项目",
                             kind="STATIC", hidden=False, width=260))
    # P3-09：新建一张表 = 这家单位从此多了一张**自己口径**的报表。名字、
    # 参照的是哪张基线、复制过来多少行多少列，都得留痕 —— 否则事后看到
    # 一张凭空出现的表，谁也说不清它是照着哪张改出来的。
    #
    # **必须先 flush**：这个 Session 是 ``autoflush=False`` 的
    # （``app/core/db.py``），而 ``_clone_skeleton`` 只把行列 ``db.add``
    # 进去、没有落库 —— 不 flush 就数，得到的会是 0。
    ctx.db.flush()
    rows_n = ctx.db.scalar(select(func.count()).select_from(ReportRow)
                            .where(ReportRow.template_id == tpl.id)) or 0
    cols_n = ctx.db.scalar(select(func.count()).select_from(ReportCol)
                            .where(ReportCol.template_id == tpl.id)) or 0
    log(ctx.db, action="CREATE_REPORT_TEMPLATE", entity="report_template",
        entity_id=tpl.id, user=ctx.user, book_id=ctx.book.id,
        detail=_detail(ctx, f"新建报表模板 {tpl.name}（{tpl.code}）"),
        after={"name": tpl.name, "code": tpl.code, "type": tpl.type,
               "remark": tpl.remark, "base_code": base_code,
               "rows": rows_n, "cols": cols_n})
    return {"id": tpl.id, "code": tpl.code, "name": tpl.name, "type": tpl.type,
            "rows": rows_n, "cols": cols_n}


def copy_template(ctx: ReportCtx, src: ReportTemplate, name: Optional[str] = None) -> dict:
    """复制模板（含全部公式）到当前账套。改公式前先留底，财务自己就能做。

    源模板必须是当前账套看得见的（官方基线或本账套自己的）；副本一律归属
    当前账套。code 用新的 UUID，所以同一个源可以在不同账套各复制一份而
    不撞唯一索引。
    """
    lock_subject_code_configuration(ctx.db, int(ctx.book.id))
    src = _lock_template(ctx, src)
    tpl = ReportTemplate(code=f"CUSTOM_{uuid.uuid4().hex[:10].upper()}",
                         book_id=ctx.book.id, name=name or f"{src.name} 副本",
                         type="CUSTOM", remark=src.remark, is_builtin=False)
    ctx.db.add(tpl)
    ctx.db.flush()
    _clone_skeleton(ctx.db, src.id, tpl.id)
    # **必须 flush**（理由同 :func:`fork_template`）：``autoflush=False`` 的
    # Session 上，不 flush 就查不到刚复制进来的行列 —— 「复制出来的表是空的」。
    ctx.db.flush()
    # P3-09：复制一张表 = 这张表的**口径**在另一个地方又活了一份。事后
    # 只看审计流水的人，必须能看出「这张新表是从哪张复制来的」。
    log(ctx.db, action="CREATE_REPORT_TEMPLATE", entity="report_template",
        entity_id=tpl.id, user=ctx.user, book_id=ctx.book.id,
        detail=_detail(ctx, f"复制报表模板 {src.name}（{src.code}）为 {tpl.name}"),
        before={"template_id": src.id, "code": src.code, "name": src.name},
        after={"template_id": tpl.id, "code": tpl.code, "name": tpl.name})
    return {"id": tpl.id, "code": tpl.code, "name": tpl.name}


def update_template(ctx: ReportCtx, tpl: ReportTemplate, *, name: Optional[str] = None,
                    remark: Optional[str] = None) -> dict:
    """改模板的名字/备注。

    P3-09：**改名也是改口径**。报表清单、打印抬头、导出文件名都用这个名字，
    改掉它就等于「这张表以后叫什么」变了 —— 审计流水里必须留下改前改后。
    """
    tpl = _lock_template(ctx, tpl)
    before = {"name": tpl.name, "remark": tpl.remark}
    if name is not None:
        tpl.name = name
    if remark is not None:
        tpl.remark = remark
    after = {"name": tpl.name, "remark": tpl.remark}
    if before != after:
        log(ctx.db, action="UPDATE_REPORT_TEMPLATE", entity="report_template",
            entity_id=tpl.id, user=ctx.user, book_id=ctx.book.id,
            detail=_detail(ctx, f"修改报表模板 {tpl.id} 的名称/备注"),
            before=before, after=after)
    return {"id": tpl.id, "code": tpl.code, "name": tpl.name, "remark": tpl.remark}


def delete_template(ctx: ReportCtx, tpl: ReportTemplate) -> dict:
    """删报表。删掉的只能是本账套自己那份；官方内置基线永远留着。

    删掉的是内置表的**副本**时，那个账套就回到看基线的状态 —— 这正是
    「我不想要我的改动」的那条退路，所以副本的 ``is_builtin`` 是 false。

    P3-09：删掉之后**没法还原**（不像公式那样还在单元格里），所以删除
    那一侧的快照必须留着 —— 这与「删科目要留 before」是同一条理由。
    """
    tpl = _lock_template(ctx, tpl)
    # 兜底，不再是主路径：基线（book_id IS NULL）已在 owned_template 里以
    # 400 挡下，走不到这里 —— 留给「book_id 非空却是内置模板」这种
    # 说不清来路的存量/脏数据。留着是因为它便宜且 fail-closed，而删掉它
    # 会让真出现这种数据时直接删掉一张所有账套共看的表。
    if tpl.is_builtin:
        raise ReportDesignError(
            "内置报表模板不允许删除，可以先复制一份再改", status=400)
    # 先把快照取出来：``db.delete`` 之后这行的属性就取不到了。
    #
    # **整张表的结构一起留**（行、列、公式）：删掉之后级联删除，这些内容
    # 一个都还原不出来 —— 而这正是「事后要能回答 AI 到底删掉了什么」的
    # 唯一凭据（P3-09）。只留元数据的话，留下的是「删过一张叫 X 的表」。
    skeleton = design_of(ctx.db, tpl)
    before = {"id": tpl.id, "code": tpl.code, "name": tpl.name, "type": tpl.type,
              "remark": tpl.remark, "is_builtin": tpl.is_builtin,
              "book_id": tpl.book_id,
              "rows": skeleton["rows"], "cols": skeleton["cols"],
              "cells": skeleton["cells"]}
    ctx.db.delete(tpl)
    log(ctx.db, action="DELETE_REPORT_TEMPLATE", entity="report_template",
        entity_id=tpl.id, user=ctx.user, book_id=ctx.book.id,
        detail=_detail(ctx, f"删除报表模板 {before['name']}（{before['code']}）"),
        before=before)
    return {"ok": True, "id": before["id"], "code": before["code"]}


# --------------------------------------------------------------------- 行


def add_row(ctx: ReportCtx, tpl: ReportTemplate, *, row_no: Optional[int] = None,
            label: str = "", indent: int = 0, bold: bool = False,
            hidden: bool = False, style: Optional[dict] = None) -> dict:
    """在指定位置插入一行，下方行的公式单元格整体下移，公式内容不变。

    P3-09：插进来的这一行带着**项目名**，也是报表上印给人看的口径，
    必须留痕（before 为空：这一行原先不存在）。
    """
    tpl = _lock_template(ctx, tpl)
    rows = list(ctx.db.scalars(select(ReportRow).where(ReportRow.template_id == tpl.id)
                               .order_by(ReportRow.row_no)).all())
    # **不用 ``row_no or 末尾``**：``0`` 是假值，会被当成「没给」静默追加到
    # 末尾；行号从 1 开始，0 是写错了，要在下面那把 ``at <= 0`` 里报出来。
    at = (rows[-1].row_no + 1 if rows else 1) if row_no is None else row_no
    if at <= 0:
        raise ReportDesignError("row_no 必须为正整数", status=400)
    row_indent = max(0, min(6, indent))
    row_style = object_of(style)

    with _shift_rows(ctx.db, tpl.id, at, direction=+1):
        ctx.db.add(ReportRow(template_id=tpl.id, row_no=at,
                             label=label,
                             indent=row_indent,
                             bold=bold,
                             hidden=hidden,
                             style=row_style))
    shifted, _dropped = _rewrite_formulas(ctx.db, tpl.id, row_shift=(at, +1))
    # P3-09：插入一行会把下面所有行的公式引用整体挪一格 —— 口径跟着变了，
    # 所以「插了什么进去」必须进审计。
    log(ctx.db, action="UPDATE_REPORT_TEMPLATE_STRUCTURE", entity="report_template",
        entity_id=tpl.id, user=ctx.user, book_id=ctx.book.id,
        detail=_detail(ctx, f"在报表 {tpl.id} 第 {at} 行插入项目「{label}」"),
        before=None,
        after={"row_no": at, "label": label, "indent": row_indent,
               "bold": bold, "hidden": hidden, "style": dict(row_style),
               "formulas_shifted": shifted})
    return {"ok": True, "row_no": at, "formulas_shifted": shifted}


def update_row(ctx: ReportCtx, tpl: ReportTemplate, row_no: int, *,
               label: Optional[str] = None, indent: Optional[int] = None,
               bold: Optional[bool] = None, hidden: Optional[bool] = None,
               style: Optional[dict] = None, style_merge: bool = False) -> dict:
    """改行的标签/缩进/加粗/隐藏/样式。

    只靠插删行拼不出想要的表 —— 「合计行加粗」「几行不打印」「改右栏项目名」
    都得能单独调。

    P3-09：行标签就是这张表上**印出来给人看的项目名**。把它从「未分配
    利润」改成「其他综合收益」，报表照样渲染得出一张「正常的」表，数字
    变了却不出错 —— 没有 before 就无从判断是哪改坏的（与改公式同一条
    理由，见 :func:`set_cells`）。

    **``style`` 也是「印给人看的项目名」，不是装饰字段。** 内置资产负债表
    是**双栏**表，右栏（负债和所有者权益那一半）的项目名就存在
    ``style["label_right"]`` 里（见 ``seed/builtin_reports.py``），
    前端改右栏项目名走的就是这条路。

    所以快照里**必须带上 style**：只改 style 时 if before != after 判不出
    变化 → **一条审计都不落** —— 而报表照样渲染得出一张「正常的」资产负债表，
    右栏的「流动负债：」被换成了「短期借款：」，数字变了却查不出来。

    **``style_merge``：整体替换 vs 逐键合并。** 网页端持有整份 style，
    提交的是**替换**（``row.style = payload.style``）；而只知道自己要改
    ``label_right`` 的调用方（agent）若也走替换，``kind_left`` /
    ``indent_right`` / ``line_right`` 会被**一起抹掉** —— 双栏表右栏的
    缩进与行次就此消失，而报表照样渲染得出来。合并模式下**值为 null 的键
    表示删掉该键**，于是「清空右栏项目名」也表达得出来。
    """
    tpl = _lock_template(ctx, tpl)
    row = ctx.db.scalar(select(ReportRow).where(ReportRow.template_id == tpl.id,
                                                 ReportRow.row_no == row_no))
    if row is None:
        raise ReportDesignError("行不存在", status=404)
    # style 要**拷贝**一份再进快照：``row.style`` 后面会被整体替换，
    # 快照里留的是同一个对象的话 before 会跟着一起变，前后就没有差异了。
    before = {"row_no": row_no, "label": row.label, "indent": row.indent,
              "bold": row.bold, "hidden": row.hidden,
              "style": object_of(row.style)}
    if label is not None:
        row.label = label[:128]
    if indent is not None:
        row.indent = max(0, min(6, indent))
    if bold is not None:
        row.bold = bold
    if hidden is not None:
        row.hidden = hidden
    if style is not None:
        if style_merge:
            merged = object_of(row.style)
            for key, value in object_of(style).items():
                if value is None:
                    merged.pop(key, None)
                else:
                    merged[key] = value
            row.style = merged
        else:
            row.style = object_of(style)
    after = {"row_no": row_no, "label": row.label, "indent": row.indent,
             "bold": row.bold, "hidden": row.hidden,
             "style": object_of(row.style)}
    if before != after:
        # detail 要说清**改的是哪一头**：双栏表的右栏项目名藏在 style 里，
        # 只写「项目「流动负债」」会让人以为改的是左栏那一行。
        changed = []
        if before["label"] != after["label"]:
            changed.append("项目名")
        if before["style"] != after["style"]:
            changed.append("样式（双栏表的右栏项目名/缩进/加粗/横线）")
        if before["indent"] != after["indent"]:
            changed.append("缩进")
        if before["bold"] != after["bold"]:
            changed.append("加粗")
        if before["hidden"] != after["hidden"]:
            changed.append("隐藏")
        log(ctx.db, action="UPDATE_REPORT_TEMPLATE_STRUCTURE", entity="report_template",
            entity_id=tpl.id, user=ctx.user, book_id=ctx.book.id,
            detail=_detail(ctx, (f"修改报表 {tpl.id} 第 {row_no} 行的"
                                 f"「{'、'.join(changed) or '结构'}」")),
            before=before, after=after)
    return {"ok": True, "row_no": row_no}


def delete_row(ctx: ReportCtx, tpl: ReportTemplate, row_no: int) -> dict:
    """删一行。

    P3-09：删掉的项目名与那一行上的公式**都没法还原**了，所以删除侧的
    快照必须留着（与「删科目要留 before」同一条理由）。
    """
    tpl = _lock_template(ctx, tpl)
    row = ctx.db.scalar(select(ReportRow).where(ReportRow.template_id == tpl.id,
                                                 ReportRow.row_no == row_no))
    if row is None:
        raise ReportDesignError("行不存在", status=404)
    # 快照要在删除之前取：``db.delete`` 之后这行的属性就取不到了。
    before = {"row_no": row_no, "label": row.label, "indent": row.indent,
              "bold": row.bold, "hidden": row.hidden,
              "style": object_of(row.style)}
    # 目标行和它的公式单元格必须在位移之前抓住 —— 位移之后它们已经不在 row_no 上了
    doomed = list(ctx.db.scalars(select(ReportCell).where(
        ReportCell.template_id == tpl.id, ReportCell.row_no == row_no)).all())
    # 这一格自己的公式也进快照：删完就再也取不回来了（P3-09）。
    before["cells"] = [{"col_no": c.col_no, "formula": c.formula} for c in doomed]
    with _shift_rows(ctx.db, tpl.id, row_no, direction=-1):
        ctx.db.delete(row)
        for c in doomed:
            ctx.db.delete(c)
    # 删除用 at+1 做位移（被删掉的行号本身不参与映射），同时把 drop_row 交给
    # 改写器：引用被删行的公式按 0 处理，绝不静默别名到相邻行（审计 P1-13）。
    shifted, dropped = _rewrite_formulas(ctx.db, tpl.id, row_shift=(row_no + 1, -1),
                                         drop_row=row_no)
    log(ctx.db, action="UPDATE_REPORT_TEMPLATE_STRUCTURE", entity="report_template",
        entity_id=tpl.id, user=ctx.user, book_id=ctx.book.id,
        detail=_detail(ctx, f"删除报表 {tpl.id} 第 {row_no} 行项目「{before['label']}」"),
        before=before,
        # **被牵走的引用连改前改后的公式一起留**：那些公式改完之后是「0」，
        # 原来指着哪一行**再也还原不出来了**（与「删科目要留 before」同理）。
        after={"deleted_cells": len(doomed), "formulas_shifted": shifted,
               "references_dropped": dropped})
    return {"ok": True, "deleted_cells": len(doomed), "formulas_shifted": shifted,
            "references_dropped": dropped}


# --------------------------------------------------------------------- 列
#
# 「自由可调」不只是改公式：利润表想加一列「上年同期」、资产负债表想多拆一个
# 层级，都得能自己加列。所以列和行一样支持增删改，且同样要同步改写公式引用
# （插一列会让 B 列变成 C 列，公式里的 B10 得跟着走）。


def add_col(ctx: ReportCtx, tpl: ReportTemplate, *, col_no: Optional[int] = None,
            label: Optional[str] = None, kind: Optional[str] = None,
            hidden: bool = False, width: Optional[int] = None) -> dict:
    """在指定位置插入一列。默认沿用左边那一列的取数口径。

    P3-09：**取数口径（``kind``）就是这一列算的是什么数** —— 期末还是期初、
    本期发生额还是本年累计。插一列就是往这张表的口径上加了一列，必须留痕。
    """
    tpl = _lock_template(ctx, tpl)
    cols = list(ctx.db.scalars(select(ReportCol).where(ReportCol.template_id == tpl.id)
                               .order_by(ReportCol.col_no)).all())
    # 同 add_row：``0`` 是假值，不能让它变成「追加到末尾」。
    at = (cols[-1].col_no + 1 if cols else 1) if col_no is None else col_no
    if at <= 1:
        raise ReportDesignError("列号从 2 开始，第 1 列是固定的「项目」列", status=400)

    # 口径默认「沿用左边最近的一个数值列」；左边一个都没有（插在标签列右边，
    # 最常见的用法）就退回整张表的第一个数值列。绝不能继承不带口径的列 ——
    # STATIC 是固定的「项目」标签列，LINE_NO 是「行次」列（资产负债表的
    # 8 列版式里各有一个）。继承它们会造出一个既不显示、也永远算不出数的
    # 幽灵列：看着像插成功了，导出却没有这一列，或者更糟 —— 行次列里的
    # 「1」「31」被当成金额显示出来。
    value_cols = [c for c in cols if c.kind not in NON_FORMULA_KINDS]
    left = [c for c in value_cols if c.col_no < at]
    neighbour = left[-1] if left else (value_cols[0] if value_cols else None)
    col_kind = kind or (neighbour.kind if neighbour else "BALANCE_CLOSING")
    if col_kind in NON_FORMULA_KINDS or col_kind not in COL_KINDS:
        raise ReportDesignError(
            f"未知的取数口径 {col_kind}，可选：{', '.join(sorted(COL_KINDS))}",
            status=400)

    col_label = label or "新列"
    col_width = max(60, min(600, width or 140))
    with _shift_cols(ctx.db, tpl.id, at, direction=+1):
        ctx.db.add(ReportCol(template_id=tpl.id, col_no=at,
                              label=col_label,
                              kind=col_kind,
                              hidden=hidden,
                              width=col_width))
    shifted, _dropped = _rewrite_formulas(ctx.db, tpl.id, col_shift=(at, +1))
    log(ctx.db, action="UPDATE_REPORT_TEMPLATE_STRUCTURE", entity="report_template",
        entity_id=tpl.id, user=ctx.user, book_id=ctx.book.id,
        detail=_detail(ctx, (f"在报表 {tpl.id} 第 {no_to_col(at)} 列插入"
                              f"「{col_label}」（口径 {col_kind}）")),
        before=None,
        after={"col_no": at, "label": col_label, "kind": col_kind, "hidden": hidden,
               "width": col_width, "formulas_shifted": shifted})
    return {"ok": True, "col_no": at, "letter": no_to_col(at),
            "formulas_shifted": shifted}


def update_col(ctx: ReportCtx, tpl: ReportTemplate, col_no: int, *,
               label: Optional[str] = None, kind: Optional[str] = None,
               hidden: Optional[bool] = None, width: Optional[int] = None) -> dict:
    """改一列。

    P3-09：**改 ``kind`` 就是改这一列取数的口径**（期末 → 期初）。页面照样
    渲染出一张「正常的」资产负债表，数字变了却不出错，事后查审计流水却
    没有任何一条指向这次改动 —— 审计报告点名的那条路径。改前的 ``kind``
    与 ``label`` 必须进 before。
    """
    tpl = _lock_template(ctx, tpl)
    col = ctx.db.scalar(select(ReportCol).where(ReportCol.template_id == tpl.id,
                                                 ReportCol.col_no == col_no))
    if col is None:
        raise ReportDesignError("列不存在", status=404)
    before = {"col_no": col_no, "label": col.label, "kind": col.kind,
              "hidden": col.hidden, "width": col.width}
    if kind is not None and kind != col.kind:
        if kind not in COL_KINDS:
            raise ReportDesignError(f"未知的取数口径 {kind}", status=400)
        # 改 kind 只改「这一列声明算什么」，不改公式里的取数口径。两者不一致
        # 时数字与列头提示会对不上（例如列头说「已排除结转」，公式取的却是
        # 含结转的期末余额）。这里在写库前拦下，并指出是第一格对不上。
        conflict = None
        for cell in ctx.db.scalars(select(ReportCell).where(
                ReportCell.template_id == tpl.id,
                ReportCell.col_no == col_no).order_by(ReportCell.row_no)).all():
            bad = caliber_conflicts(cell.formula, kind)
            if bad:
                conflict = (cell.row_no, bad[0])
                break
        if conflict is not None:
            allowed = " / ".join(sorted(KIND_MEASURES[kind]))
            raise ReportDesignError(
                f"第 {conflict[0]} 行这一格用的是「{conflict[1]}」，"
                f"与要改成的口径（{allowed}）不一致。请先把这一列的公式改成"
                f"同一口径，或选择与公式一致的口径。"
                f"若只想先改公式，可先把这一列改成「按单元格公式」（FORMULA）"
                f"解除校验，改完公式再选目标口径。", status=400)
        col.kind = kind
    if label is not None:
        col.label = label[:64]
    if hidden is not None:
        col.hidden = hidden
    if width is not None:
        col.width = max(60, min(600, width))
    after = {"col_no": col_no, "label": col.label, "kind": col.kind,
             "hidden": col.hidden, "width": col.width}
    if before != after:
        log(ctx.db, action="UPDATE_REPORT_TEMPLATE_STRUCTURE", entity="report_template",
            entity_id=tpl.id, user=ctx.user, book_id=ctx.book.id,
            detail=_detail(ctx, (f"修改报表 {tpl.id} 第 {no_to_col(col_no)} 列"
                                  f"「{before['label']}」的口径/名称")),
            before=before, after=after)
    return {"ok": True, "col_no": col_no}


def delete_col(ctx: ReportCtx, tpl: ReportTemplate, col_no: int) -> dict:
    """删一列。

    P3-09：删掉之后列的口径与那一列上的公式**都没法还原**，所以删除侧的
    快照必须留着。
    """
    tpl = _lock_template(ctx, tpl)
    col = ctx.db.scalar(select(ReportCol).where(ReportCol.template_id == tpl.id,
                                                 ReportCol.col_no == col_no))
    if col is None:
        raise ReportDesignError("列不存在", status=404)
    if col.kind in NON_FORMULA_KINDS:
        raise ReportDesignError(
            "「项目」列与「行次」列是固定列，不能删"
            if col.kind == "LINE_NO" else "「项目」列是固定列，不能删", status=400)
    # 快照要在删除之前取：``db.delete`` 之后这行的属性就取不到了。
    before = {"col_no": col_no, "label": col.label, "kind": col.kind,
              "hidden": col.hidden, "width": col.width}
    # 「至少留一个数值列」必须数**真正取数的**列：把 STATIC/LINE_NO 算进去，
    # 会让一张只剩标签列和行次列的表也通过校验 —— 那种表一格数都算不出来，
    # 却能在界面上看着像一张正常的表。
    remaining = ctx.db.scalar(
        select(func.count()).select_from(ReportCol).where(
            ReportCol.template_id == tpl.id, ReportCol.col_no != col_no,
            ReportCol.kind.not_in(tuple(NON_FORMULA_KINDS))))
    if not remaining:
        raise ReportDesignError("至少要保留一个数值列", status=400)

    doomed = list(ctx.db.scalars(select(ReportCell).where(
        ReportCell.template_id == tpl.id, ReportCell.col_no == col_no)).all())
    # 这一列上每一格的公式也进快照：删完就再也取不回来了（P3-09）。
    before["cells"] = [{"row_no": c.row_no, "formula": c.formula} for c in doomed]
    with _shift_cols(ctx.db, tpl.id, col_no, direction=-1):
        ctx.db.delete(col)
        for c in doomed:
            ctx.db.delete(c)
    # 列与行是同一个 bug（审计 P1-13）：删列以前也只做了位移，
    # 引用被删列的公式会静默指向左边挪过来的那一列。
    shifted, dropped = _rewrite_formulas(ctx.db, tpl.id, col_shift=(col_no + 1, -1),
                                         drop_col=col_no)
    log(ctx.db, action="UPDATE_REPORT_TEMPLATE_STRUCTURE", entity="report_template",
        entity_id=tpl.id, user=ctx.user, book_id=ctx.book.id,
        detail=_detail(ctx, (f"删除报表 {tpl.id} 第 {no_to_col(col_no)} 列"
                              f"「{before['label']}」（口径 {before['kind']}）")),
        before=before,
        # 同删行：被牵走的引用连改前改后的公式一起留（P3-09 —— 原来指着哪
        # 一列，还原不出来了）。
        after={"deleted_cells": len(doomed), "formulas_shifted": shifted,
               "references_dropped": dropped})
    return {"ok": True, "deleted_cells": len(doomed), "formulas_shifted": shifted,
            "references_dropped": dropped}


# --------------------------------------------------------------------- 单元格


def set_cells(ctx: ReportCtx, tpl: ReportTemplate,
              cells: list[dict[str, Any]]) -> dict:
    """改单元格公式。

    公式本身先过一遍语法（``_check_formula``）：语法错的公式存不进去，
    而不是存进去、等报表渲染时才在某一格蹦出一行红字。

    **全部校验都在碰数据之前做完**（审计 F10 / F12）：数量上限、同一请求里的
    重复坐标、语法、以及公式取数口径与列口径是否一致。任何一条不过就整批
    失败，一行都不写 —— 半批写入会让「保存失败」变成「保存了一半」，
    而用户无从知道是哪一半。
    """
    lock_subject_code_configuration(ctx.db, int(ctx.book.id))
    tpl = _lock_template(ctx, tpl)
    if len(cells) > MAX_SAVE_CELLS:
        raise ReportDesignError(
            f"一次最多保存 {MAX_SAVE_CELLS} 个单元格公式", status=400)
    # 这一批涉及的列口径。按列号一次取全，不在循环里逐条查。
    col_kinds = {c.col_no: c.kind
                 for c in ctx.db.scalars(select(ReportCol).where(
                     ReportCol.template_id == tpl.id)).all()}
    seen: set[tuple[int, int]] = set()
    for item in cells:
        coord = (item["row_no"], item["col_no"])
        if coord in seen:
            # 同一坐标两条：审计里的 before 会被中间值覆盖，新建时还会撞
            # uq_report_cell（autoflush=False，循环里的 SELECT 看不到本轮 add 的行）。
            raise ReportDesignError(
                f"同一坐标重复提交：第 {item['row_no']} 行 / 第 {item['col_no']} 列",
                status=400)
        seen.add(coord)
        _check_formula(item["formula"], item["row_no"], item["col_no"])
        # 列上的 kind 是「这一列算的是什么」的口径声明；公式里的取数口径是实际
        # 口径。两者不一致时，数字与列头提示（如「已排除结转」）会对不上。
        bad = caliber_conflicts(item["formula"], col_kinds.get(item["col_no"], ""))
        if bad:
            allowed = " / ".join(sorted(KIND_MEASURES[col_kinds[item["col_no"]]]))
            raise ReportDesignError(
                f"第 {item['row_no']} 行 / 第 {item['col_no']} 列的公式用了「{bad[0]}」，"
                f"与这一列的取数口径（{allowed}）不一致。请改公式，"
                f"或先把这一列的口径改成与公式一致。"
                f"若两边都要保留，可先把这一列改成「按单元格公式」（FORMULA）"
                f"解除校验，改完公式再选目标口径。", status=400)

    # P3-10：改公式必须留 before。公式写错一个字符，报表就会悄无声息地
    # 少算一列，而页面照样渲染得出来 —— 没有原公式根本无从判断是哪改坏的。
    #
    # **快照一次性取全量再改**（审计 F12）：逐条 SELECT 在反复提交同一坐标时
    # 会从 identity map 读到刚被本请求改过的对象，before 就不再是「改前」。
    existing = {(c.row_no, c.col_no): c
                for c in ctx.db.scalars(select(ReportCell).where(
                    ReportCell.template_id == tpl.id)).all()}
    before: dict[str, str] = {}
    after: dict[str, str] = {}
    for item in cells:
        key = f"r{item['row_no']}c{item['col_no']}"
        cell = existing.get((item["row_no"], item["col_no"]))
        if cell is not None:
            before[key] = cell.formula
            cell.formula = item["formula"]
        else:
            ctx.db.add(ReportCell(template_id=tpl.id, row_no=item["row_no"],
                                  col_no=item["col_no"], formula=item["formula"]))
        after[key] = item["formula"]
    ctx.db.flush()

    if before or after:
        log(ctx.db, action="UPDATE_REPORT_CELLS", entity="report_template",
            entity_id=tpl.id, user=ctx.user, book_id=ctx.book.id,
            detail=_detail(ctx, f"修改报表 {tpl.id} 的 {len(after)} 个单元格公式"),
            before=before, after=after)
    return {"ok": True, "updated": len(cells)}


__all__ = [
    "MAX_SAVE_CELLS", "ReportCtx", "ReportDesignError", "add_col", "add_row",
    "copy_template", "create_template", "delete_col", "delete_row",
    "delete_template", "design_of", "fork_template", "owned_template",
    "require_template_write", "resolve_template", "set_cells",
    "structure_digest", "template_write_link",
    "update_col", "update_row", "update_template", "visible_template",
    "visible_templates", "writable_template",
]
