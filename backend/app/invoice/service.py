"""发票批次解析、规则匹配与自动凭证预览/提交。"""
from __future__ import annotations

import logging
import re
import unicodedata
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable

from sqlalchemy import Integer, and_, case, column, delete, func, or_, select, update, values
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.attributes import set_committed_value

from app.accounting import vouchers as voucher_service
from app.accounting.vouchers import VoucherNumberAllocator
from app.accounting.audit_helper import log
from app.accounting.util import constraint_name, find_period, money, period_label
from app.accounting.years import SubjectYearCache
from app.core.business_time import BUSINESS_TZ
from app.core.config import settings
from app.core.deps import DB_INT_MAX
from app.core.system_settings import ocr_config
from app.invoice import duplicates, storage
from app.invoice.payload import object_of, objects_of, page_span_of, text_list_of
from app.invoice.parser import invoice_dict, parse_pdf_with_fallback
from app.invoice.text_parser import (
    extract_pages_text, merge_invoice_pages, page_count, parse_page,
)
from app.models import (
    InvoiceBatch,
    InvoiceConfig,
    InvoiceRecord,
    InvoiceRule,
    Subject,
    SysUser,
    Voucher,
)

logger = logging.getLogger("cwq")

#: **行政区划用字**。票面上的单位名带不带「市」「区」不一定 ——
#: 「泉州市锦基电子商务有限公司」与「泉州锦基电子商务有限公司」是同一家，
#: 规则只写了其中一种 → 另一张就匹配不上，票被卡住。比对时把这些字去掉
#: 再比一次，两边才是同一个名字。
_ADMIN_CHARS = "省市区县"

#: 去掉行政区划之后，关键词至少要剩这么多字才拿来比 —— 「市区」去掉「区」
#: 只剩「区」，那不是关键词，是个通配符。
_LOOSE_KEYWORD_MIN = 4

class ConfigVersionConflict(ValueError):
    """自动制证配置的版本号对不上：别的页签/设备/人在这期间保存过。

    单独一个类型是为了让接口层能翻成 **409**（冲突）而不是 400：
    用户发来的内容本身没问题，只是它基于的那份配置已经过期了。
    """


class LinkTargetNotFound(ValueError):
    """关联对象（发票记录或凭证）不在本账套里 —— 接口层翻成 404。"""


class BatchConflict(ValueError):
    """批次状态冲突：同一个批次的第二次「确认生成」，或发票已被别的批次认领。

    单独一个类型是为了让接口层能翻成 **409**（冲突）而不是 400
    （请求不合法）—— 同一个批次的第二次确认是**正常的并发行为**
    （用户双击了按钮、网络重试），不是用户的请求有问题。
    """


#: 发票号码在账套内唯一的那个约束。并发上传同一份发票时撞的是它。
#:
#: 约束名**只用来判断**「这是不是重复上传」，**绝不进响应** ——
#: 约束名属于库结构，回给客户端等于抄送内部数据模型。
INVOICE_NO_UNIQUE_CONSTRAINT = "uq_invoice_record_book_no"

#: 后台解析的会话级 advisory lock 命名空间。进程崩溃时连接断开，锁自动释放；
#: 启动收尾只会处理**拿得到锁**的批次，不会误杀另一个 worker 正在解析的任务。
PARSE_LOCK_NAMESPACE = 0x43575149


def _try_parse_lock(db: Connection, batch_id: int) -> bool:
    return bool(db.scalar(select(func.pg_try_advisory_lock(
        PARSE_LOCK_NAMESPACE, batch_id))))


def _release_parse_lock(db: Connection, batch_id: int) -> None:
    db.scalar(select(func.pg_advisory_unlock(PARSE_LOCK_NAMESPACE, batch_id)))


# 账套配置里可指定科目的那几个字段。**刻意不带默认值。**
#
# 原来这里按科目编码预填 2221 / 1001，省掉一次选择。但预填意味着「用户没想过，
# 系统替他想了」：一家公司可能把预付款挂在别的科目、把税额记在 2221 的另一个
# 明细上，而界面上一个绿框似的已选项不会提醒任何人去核对 —— 生成出来的凭证
# 科目错了，得等总账对不上才发现。空着就是「还没配」，预览时明确报
# 「未配置税额科目」，比猜一个像样的强。
CONFIG_SUBJECT_KEYS = (
    "output_tax_subject_id",
    "input_credit_subject_id",
    "output_debit_subject_id",
    # 兜底科目也在这张表里：它同样要校验「属于本账套、末级、启用」，
    # 校验漏了就会把发票记到一个停用科目上。
    "input_fallback_subject_id",
    "output_fallback_subject_id",
)

# 并发首次保存发票配置时由这个约束串行化，不能把所有 IntegrityError 都当成它。
INVOICE_CONFIG_UNIQUE_CONSTRAINT = "uq_invoice_config_book"


def _money(value: Any) -> Decimal:
    if value in (None, ""):
        return Decimal("0.00")
    try:
        return money(value)
    except ValueError:
        raise ValueError(f"金额 {value!r} 无法解析")


def _text(value: Any) -> str:
    return str(value or "").strip()


def _date(value: Any) -> date | None:
    text = _text(value)
    if not text:
        return None
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _payload(record: InvoiceRecord) -> dict[str, Any]:
    return object_of(record.payload)


def _meta(record: InvoiceRecord) -> dict[str, Any]:
    return object_of(_payload(record).get("meta"))


def _lines(record: InvoiceRecord) -> list[dict[str, Any]]:
    return objects_of(_payload(record).get("lines"), keep_index=True)


def _resolution(record: InvoiceRecord) -> dict[str, Any]:
    return object_of(_payload(record).get("resolution"))


def counterparty(meta: dict[str, Any], invoice_type: str) -> str:
    """这张票的**对方单位**：进项是销方（供应商），销项是购方（客户）。

    公开是因为发票检索页也要显示同一列 —— 「对方是谁」这条口径不许在两处
    各写一遍（改了其中一处，另一处就会对不上）。
    """
    return _text(meta.get("seller_name") if invoice_type == "INPUT" else meta.get("buyer_name"))


def _year_of(db: Session, book_id: int, when: date | None) -> int:
    """某个日期落进哪个会计年度。

    找不到期间（那一天所在的年度还没开）时退回**账套当前在记的那一年** ——
    生成凭证那一步会自己报「会计期间不存在」，这里只管把科目搬到
    哪张表上去，不越权替它判对错。
    """
    from app.accounting.periods import current_accounting_year
    from app.accounting.util import find_period
    from app.models import Book

    if when is not None:
        period = find_period(db, book_id, when)
        if period is not None:
            return period.year
    book = db.get(Book, book_id)
    return current_accounting_year(db, book) if book is not None else 0


class _BookPeriodCache:
    """按年月复用期间，避免同一批发票逐张查询同一个期间。"""

    def __init__(self, db: Session, book_id: int) -> None:
        self.db = db
        self.book_id = book_id
        self._by_month: dict[tuple[int, int], Any] = {}

    def get(self, when: date | None):
        if when is None:
            return None
        key = (when.year, when.month)
        if key not in self._by_month:
            try:
                period = find_period(self.db, self.book_id, when)
            except ValueError:
                period = None
            self._by_month[key] = period
        return self._by_month[key]


def _resolve_book_date(db: Session, book_id: int, issue_date: date | None,
                       override: dict[str, Any],
                       periods: _BookPeriodCache | None = None
                       ) -> tuple[date | None, str, list[str], Any]:
    """这张发票**实际入账**的日期、界面上的模式、要报的问题、那天的期间。

    默认是**开票日期** —— 跟过去完全一样（制证时凭证日期就是开票日期）。
    人工在预览里改过就按改的来：跨月收付款时，账要记在钱动的那天。

    期间不存在或已结账的，在这里报出来。等到「确认生成」才炸的话，
    ``create_voucher`` 抛的是「会计期间不存在」/「已结账」，而那是**整批
    回滚** —— 几十张本来没问题的凭证陪着这一张白干。

    返回的 ``period`` 是那天的会计期间（没有就是 ``None``）：调用方要拿它
    的年度去搬科目 —— 科目表每个年度各有一份，跨年时得搬到入账那一年。
    """
    mode = _text(override.get("book_date_mode"))
    raw = _text(override.get("book_date"))
    if raw:
        when = _date(raw)
        if when is None:
            return issue_date, mode or "CUSTOM", ["入账时间不是有效日期"], None
    else:
        # 没指定就是开票时间。模式可以是「自定义但还没挑日子」——
        # 那种情况界面要把日期选择器摆出来，日期本身先空着。
        when = issue_date
    if when is None:
        return None, mode or "ISSUE", [], None
    if periods is None:
        try:
            period = find_period(db, book_id, when)
        except ValueError:
            period = None
    else:
        period = periods.get(when)
    problems: list[str] = []
    if period is None:
        problems.append(f"入账时间 {when} 不在本账套的会计期间范围内")
    elif period.locked:
        problems.append(f"{period.code} 已结账，不能入账")
    return when, mode or ("CUSTOM" if raw else "ISSUE"), problems, period


def _safe_year_of(db: Session, book_id: int, when: date | None) -> int:
    """某个日期落进哪个会计年度 —— 那天不在任何期间里就退回当前年度。

    与 :func:`_year_of` 的区别只在一处：找不到期间时**不抛**。
    发票的入账日期落在没开立的月份（或已结账）时，那一张已经标了红，
    不该再让整批预览炸掉 —— 那是几十张本来没问题的票陪着白干。
    """
    from app.accounting.periods import current_accounting_year
    from app.models import Book

    try:
        return _year_of(db, book_id, when)
    except ValueError:
        book = db.get(Book, book_id)
        return current_accounting_year(db, book) if book is not None else 0


def _book_date(record: InvoiceRecord) -> date | None:
    """这张发票**实际入账**的日期（预览算出来的那一个）。

    预览过的发票都有；没有就退回开票日期 —— 跟过去完全一样。
    """
    resolution = _resolution(record)
    return _date(resolution.get("book_date")) or record.issue_date


def _remap_to_year(db: Session, book_id: int, year: int,
                   subject_ids: Iterable[int]) -> tuple[dict[int, int], list[str]]:
    """把科目按**编码**搬到目标年度的科目表上。

    返回 (旧 id -> 新 id 的映射, 搬不过去的科目描述)。

    ---- 为什么发票要按编码搬 --------------------------------------------
    发票配置与规则是**账套级**的，里面存的是一个科目 id；而科目表
    **每个年度各有一份**（迁移 0032），2026 的 2221 和 2027 的 2221
    是两行不同的记录。于是「配好的科目」与「这张发票要记的那一年」
    天生可能对不上。

    对不上就按**编码**搬 —— 编码是同一个会计科目在两张科目表之间
    唯一稳定的对应关系（id 跨年根本不是一回事）。搬不动（新年度的
    科目表里没有这个编码）就把科目名报出来，让用户去把配置改掉；
    **绝不静默把账记到别的年度的科目上**。

    已经是目标年度的科目原样返回，映射是恒等的。
    """
    return SubjectYearCache(db, book_id).remap(year, subject_ids)


def _ensure_leaf_subjects(db: Session, book_id: int, ids: list[int | None], label: str) -> dict[int, Subject]:
    wanted: set[int] = set()
    for value in ids:
        if value is None:
            continue
        subject_id = _dirty_subject_id(value)
        if subject_id is None:
            raise ValueError(f"{label}包含无效的科目编号")
        wanted.add(subject_id)
    if not wanted:
        return {}
    rows = db.scalars(select(Subject).where(Subject.book_id == book_id, Subject.id.in_(wanted))).all()
    by_id = {row.id: row for row in rows}
    missing = wanted - set(by_id)
    if missing:
        raise ValueError(f"{label}包含不属于本账套的科目：{sorted(missing)}")
    inactive = [f"{row.code} {row.name}" for row in rows if not row.active]
    if inactive:
        raise ValueError(f"{label}包含已停用科目：{'、'.join(inactive)}")
    non_leaf = [f"{row.code} {row.name}" for row in rows if not row.is_leaf]
    if non_leaf:
        raise ValueError(f"{label}必须选择末级科目：{'、'.join(non_leaf)}")
    return by_id


def _dirty_subject_id(value: Any) -> int | None:
    """快照里的科目编号：非有限、非法或超出数据库整数范围的脏值当没配。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        ident = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return ident if 1 <= ident <= DB_INT_MAX else None


def subjects_by_id(db: Session, book_id: int, records: Iterable[InvoiceRecord]) -> dict[int, Subject]:
    """把一批记录里用到的科目 id 一次性查出来。

    为什么要有：界面上「凭证预览」要显示「借 6602 管理费用 12.00」这样
    的话，光有 ``subject_id`` 不够 —— 得把编码和名称一起带出去。

    以前只有 ``_build_preview`` 内部那条路径带着科目表，批次详情接口
    (``GET /batches/{id}``) 和预览接口的返回没带，于是界面上那串科目名
    一直是空的，看着像「这笔钱没记到科目上」。

    一次查完，不按记录逐个查 —— 一个批次几百张发票，逐个查就是几百次
    数据库往返。
    """
    wanted: set[int] = set()
    for record in records:
        resolution = _resolution(record)
        for item in (objects_of(resolution.get("entries"))
                     + objects_of(resolution.get("line_resolution"))):
            subject_id = _dirty_subject_id(item.get("subject_id"))
            if subject_id is not None:
                wanted.add(subject_id)
    if not wanted:
        return {}
    rows = db.scalars(select(Subject).where(Subject.book_id == book_id, Subject.id.in_(wanted))).all()
    return {row.id: row for row in rows}


def subject_for_id(subjects: dict[int, Subject], value: Any) -> Subject | None:
    """从已取好的科目表里安全取一条；脏的科目 id 当没配。"""
    subject_id = _dirty_subject_id(value)
    return subjects.get(subject_id) if subject_id is not None else None


def _default_config(db: Session, book_id: int) -> dict[str, Any]:
    """尚未配置时的形态：**科目一律为空**，只带上身份信息。

    以前会按科目编码去查 2221 / 1001 并预填。现在不预填（见 CONFIG_SUBJECT_KEYS），
    这里也就不必再查库。
    """
    return {
        "id": None,
        "book_id": book_id,
        "taxpayer_id": "",
        "version": None,
        **{key: None for key in CONFIG_SUBJECT_KEYS},
    }


def get_config(db: Session, book_id: int) -> dict[str, Any]:
    config = db.scalar(select(InvoiceConfig).where(InvoiceConfig.book_id == book_id))
    if config is None:
        return _default_config(db, book_id)
    return {
        "id": config.id,
        "book_id": config.book_id,
        "taxpayer_id": config.taxpayer_id,
        "version": config.version,
        "output_tax_subject_id": config.output_tax_subject_id,
        "input_credit_subject_id": config.input_credit_subject_id,
        "output_debit_subject_id": config.output_debit_subject_id,
        "input_fallback_subject_id": config.input_fallback_subject_id,
        "output_fallback_subject_id": config.output_fallback_subject_id,
    }


def save_config(db: Session, book_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    # 存的就是界面上选的，**不回填任何默认值**。留空就是留空 —— 回填会让
    # 「我把这一项清掉了」变成「怎么又变回 1001 了」。
    values = {key: payload.get(key) for key in CONFIG_SUBJECT_KEYS}
    _ensure_leaf_subjects(db, book_id, list(values.values()), "发票默认科目")

    # 乐观并发：前端把读到的版本号一起发回（没有配置行时发 0）。
    # 不传 = 老客户端/脚本，维持原来的整包覆盖语义，不拦。
    expected = payload.get("expected_version")
    if expected is not None:
        try:
            expected = int(expected)
        except (TypeError, ValueError):
            raise ValueError("配置版本号无效")
        if expected < 0:
            raise ValueError("配置版本号无效")

    def check_version(target: InvoiceConfig | None) -> None:
        if expected is None:
            return
        current = target.version if target is not None else 0
        if expected != current:
            raise ConfigVersionConflict("自动制证配置已在其他页面被修改，请刷新页面后再改")

    def apply(target: InvoiceConfig) -> None:
        target.taxpayer_id = _text(payload.get("taxpayer_id"))
        for key, value in values.items():
            setattr(target, key, value)

    # 锁行再核对版本：两个请求同时读到版本 1 时，后拿到锁的那个必须看到 2
    # 并回 409，否则两边都「核对通过」、后提交的仍然覆盖先提交的。
    config = db.scalar(
        select(InvoiceConfig).where(InvoiceConfig.book_id == book_id).with_for_update())
    created = False
    if config is None:
        check_version(None)
        candidate = InvoiceConfig(book_id=book_id, version=1)
        apply(candidate)
        try:
            with db.begin_nested():
                db.add(candidate)
                db.flush()
            config = candidate
            created = True
        except IntegrityError as exc:
            if constraint_name(exc) != INVOICE_CONFIG_UNIQUE_CONSTRAINT:
                raise
            config = db.scalar(
                select(InvoiceConfig)
                .where(InvoiceConfig.book_id == book_id)
                .with_for_update())
            if config is None:
                raise
    if not created:
        check_version(config)
        apply(config)
        config.version = (config.version or 1) + 1
    # 必须 commit，不能只 flush。
    #
    # get_db() 只是 close 掉会话，不会替我们提交（app/core/db.py）。只 flush 的
    # 后果是：保存接口当场回读，界面显示「已保存」，**但事务从未落库** ——
    # 刷新一次（或换一个请求）就回到没配过的样子。get_config 在同一会话里读
    # 得到自己刚 flush 的内容，所以当场看不出任何异常。
    #
    # 这个 bug 一直存在，只是被默认预填盖住了：以前每次打开界面都会补上
    # 2221/1001，「像是有值」，没人发现那行数据其实从没写进去。
    db.commit()
    return get_config(db, book_id)


def serialize_rule(rule: InvoiceRule, subject: Subject | None = None) -> dict[str, Any]:
    return {
        "id": rule.id,
        "match_type": rule.match_type,
        "invoice_type": rule.invoice_type,
        "keyword": rule.keyword,
        "subject_id": rule.subject_id,
        "subject_code": subject.code if subject else "",
        "subject_name": subject.name if subject else "",
        "priority": rule.priority,
        "active": rule.active,
    }


def list_rules(db: Session, book_id: int) -> list[dict[str, Any]]:
    rows = db.scalars(select(InvoiceRule).where(InvoiceRule.book_id == book_id).order_by(InvoiceRule.priority.desc(), InvoiceRule.id)).all()
    subjects = _ensure_leaf_subjects(db, book_id, [row.subject_id for row in rows], "发票规则")
    return [serialize_rule(row, subjects.get(row.subject_id)) for row in rows]


def create_rule(db: Session, book_id: int, user: SysUser, payload: dict[str, Any]) -> dict[str, Any]:
    subject = _ensure_leaf_subjects(db, book_id, [payload.get("subject_id")], "发票规则科目")
    keyword = _text(payload.get("keyword"))
    if not keyword:
        raise ValueError("规则关键词不能为空")
    rule = InvoiceRule(
        book_id=book_id,
        match_type=payload["match_type"],
        invoice_type=payload.get("invoice_type", "BOTH"),
        keyword=keyword,
        subject_id=int(payload["subject_id"]),
        priority=int(payload.get("priority", 0)),
        active=bool(payload.get("active", True)),
        created_by=user.username,
    )
    db.add(rule)
    db.flush()
    log(db, action="CREATE_INVOICE_RULE", entity="invoice_rule", entity_id=rule.id,
        user=user, book_id=book_id, detail=f"新增发票科目规则：{keyword}",
        after=serialize_rule(rule, subject.get(rule.subject_id)))
    db.commit()
    return serialize_rule(rule, subject.get(rule.subject_id))


def update_rule(db: Session, book_id: int, rule_id: int, user: SysUser, payload: dict[str, Any]) -> dict[str, Any]:
    rule = db.get(InvoiceRule, rule_id)
    if rule is None or rule.book_id != book_id:
        raise ValueError("发票规则不存在")
    changes = {key: value for key, value in payload.items() if value is not None}
    if "keyword" in changes:
        changes["keyword"] = _text(changes["keyword"])
        if not changes["keyword"]:
            raise ValueError("规则关键词不能为空")
    if "subject_id" in changes:
        _ensure_leaf_subjects(db, book_id, [changes["subject_id"]], "发票规则科目")
    before = serialize_rule(rule)
    for key, value in changes.items():
        setattr(rule, key, value)
    db.flush()
    subjects = _ensure_leaf_subjects(db, book_id, [rule.subject_id], "发票规则科目")
    after = serialize_rule(rule, subjects.get(rule.subject_id))
    log(db, action="UPDATE_INVOICE_RULE", entity="invoice_rule", entity_id=rule.id,
        user=user, book_id=book_id, detail=f"修改发票科目规则：{rule.keyword}", before=before, after=after)
    db.commit()
    return after


def delete_rule(db: Session, book_id: int, rule_id: int, user: SysUser) -> None:
    rule = db.get(InvoiceRule, rule_id)
    if rule is None or rule.book_id != book_id:
        raise ValueError("发票规则不存在")
    db.delete(rule)
    log(db, action="DELETE_INVOICE_RULE", entity="invoice_rule", entity_id=rule.id,
        user=user, book_id=book_id, detail=f"删除发票科目规则：{rule.keyword}")
    db.commit()


def _rule_matches(rule: InvoiceRule, invoice_type: str, counterparty: str, item: str,
                  aliases: Iterable[str] = ()) -> bool:
    if not rule.active or rule.invoice_type not in ("BOTH", invoice_type):
        return False
    if rule.match_type == "SELLER":
        # 对方单位可能**同一个税号印着不同的名字**（「福建嗨嗨信息科技
        # 有限公司」与「漳州嗨嗨信息科技有限公司」是同一家）—— 规则只写了
        # 其中一个名字时，另一个名字也要能配上（见 :func:`_counterparty_aliases`）。
        return any(_name_matches_keyword(rule.keyword, name)
                   for name in (counterparty, *aliases))
    return bool(item) and _rule_match_text(rule.keyword) in _rule_match_text(item)


def _name_matches_keyword(keyword: str, name: str) -> bool:
    """关键词是不是命中了这个单位名。

    命中有两种：原样命中，以及**去掉行政区划用字之后**命中 ——
    票面上的单位名带不带「市」「区」不一定（规则写「泉州市锦基电子商务
    有限公司」、票上印「泉州锦基电子商务有限公司」），差一个字就配不上。
    """
    if not name:
        return False
    key = _rule_match_text(keyword)
    if key and key in _rule_match_text(name):
        return True
    loose = _rule_match_text_loose(keyword)
    # 去掉行政区划之后至少要剩几个字 —— 「市区」去掉「区」只剩「区」，
    # 那不是关键词，是个通配符。
    return len(loose) >= _LOOSE_KEYWORD_MIN and loose in _rule_match_text_loose(name)


def _rule_match_text(value: str) -> str:
    """消除 OCR/PDF 的大小写、全半角和空白差异后再做关键词匹配。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", _text(value))).casefold()


def _rule_match_text_loose(value: str) -> str:
    """再宽松一档：把行政区划用字（省/市/区/县）也去掉。

    票面上的单位名带不带「市」不一定，规则写的是一种、票上印的是另一种，
    差一个字就匹配不上 —— 去掉这些字之后两边才是同一个名字。
    """
    return re.sub(f"[{_ADMIN_CHARS}]", "", _rule_match_text(value))


def _resolve_rule(rules: list[InvoiceRule], invoice_type: str, counterparty: str, item: str,
                  aliases: Iterable[str] = ()) -> tuple[int | None, str | None, str]:
    """按规则给一个发票项目找科目。

    返回 ``(科目 id, 原因, 命中类型)``，命中类型只有三种：

    * ``matched`` —— 命中了规则，科目就是规则里配的那个；
    * ``unmatched`` —— 一条规则都没命中（**可以走兜底科目**）；
    * ``conflict`` —— 命中了多条同优先级规则，且它们指向不同科目。

    「没匹配上」与「冲突」必须分开。没匹配上是**用户还没配**，可以兜底；
    冲突是**规则配重了**（同一个关键词两个科目），兜底会把配错悄悄盖住，
    用户永远不知道自己写重了。所以冲突仍然报错。
    """
    matched = [r for r in rules if _rule_matches(r, invoice_type, counterparty, item, aliases)]
    if not matched:
        return None, "没有命中科目规则", "unmatched"
    matched.sort(key=lambda rule: (rule.priority, len(rule.keyword)), reverse=True)
    top = matched[0]
    tied = [rule for rule in matched if (rule.priority, len(rule.keyword)) == (top.priority, len(top.keyword))]
    subject_ids = {rule.subject_id for rule in tied}
    if len(subject_ids) > 1:
        return None, "多条同优先级规则命中不同科目：" + "、".join(rule.keyword for rule in tied), "conflict"
    return top.subject_id, None, "matched"


def _counterparty_aliases(db: Session, book_id: int) -> dict[str, set[str]]:
    """**税号 → 这个税号在票面上出现过的其他名称**。

    税号是单位的唯一身份。同一个税号印出来的名字可能不一样 —— 生产上
    「福建嗨嗨信息科技有限公司」与「漳州嗨嗨信息科技有限公司」是同一个
    税号（91350626MADY3CR617），规则只写了其中一个名字，另一张票就
    匹配不上，整批被卡住。

    这里从本账套已有的发票里把见过的名字记下来：匹配不上时，拿同一个税号
    的其他名字再试一次。
    """
    rows = db.execute(
        select(
            InvoiceRecord.payload["meta"]["buyer_tax_id"].as_string(),
            InvoiceRecord.payload["meta"]["buyer_name"].as_string(),
            InvoiceRecord.payload["meta"]["seller_tax_id"].as_string(),
            InvoiceRecord.payload["meta"]["seller_name"].as_string(),
        ).where(InvoiceRecord.book_id == book_id)
    ).all()
    aliases: dict[str, set[str]] = {}
    for buyer_tax, buyer_name, seller_tax, seller_name in rows:
        for tax, name in ((buyer_tax, buyer_name), (seller_tax, seller_name)):
            key = _norm_tax_id(tax or "")
            label = _text(name)
            if key and label:
                aliases.setdefault(key, set()).add(label)
    return aliases


def _party_aliases(aliases: dict[str, set[str]], meta: dict[str, Any],
                   invoice_type: str, party: str) -> list[str]:
    """对方单位在**同一个税号**下出现过的其他名字（不含它自己）。"""
    tax = _norm_tax_id(
        meta.get("seller_tax_id") if invoice_type == "INPUT" else meta.get("buyer_tax_id"))
    if not tax:
        return []
    return [name for name in aliases.get(tax, ()) if name != party]


def _counterparty_accounts(db: Session, book_id: int) -> dict[tuple[str, str], list[Subject]]:
    """对方单位名 → 账套里**同名**的往来科目（按科目方向分）。

    账套的科目表里已经写着「哪个客户记到哪个收入科目」（500101xx 一个客
    户一个科目），而科目规则是另一遍手抄的活 —— 用户常常先建了科目、
    忘了建规则，那张票就「匹配不到规则」卡住整批。

    这里用**同名**把两边对上：对方单位的名字与某个往来科目一字不差，
    就用它。方向也要对得上 —— 销项找收入类（损益且贷方），进项找费用类
    （损益且借方）。
    """
    rows = db.scalars(select(Subject).where(
        Subject.book_id == book_id,
        Subject.is_leaf.is_(True),
        Subject.active.is_(True),
        Subject.category == "PROFIT",
    )).all()
    index: dict[tuple[str, str], list[Subject]] = {}
    for subject in rows:
        name = _rule_match_text_loose(subject.name)
        if name:
            index.setdefault((subject.direction, name), []).append(subject)
    return index


def _account_by_counterparty(accounts: dict[tuple[str, str], list[Subject]],
                             invoice_type: str, party: str,
                             aliases: Iterable[str] = ()) -> Subject | None:
    """对方单位名对应的往来科目（认不准就返回 None）。

    同名科目**跨年度各有一份**（2026 与 2027 是两行），那不算歧义 ——
    按编码搬年度就行（见 :func:`_remap_to_year`）。真歧义是**同一个名字
    对着好几个编码**（两个不同的科目用了同一个名字），那种不猜 ——
    宁可不配，等用户配规则。

    **别名也认**：同一个税号在票面上印过几个名字（规则写「福建嗨嗨」、
    票上印「漳州嗨嗨」），科目是按其中一个名字建的 —— 只认票面那个名字
    就找不到它。名字相近但**税号不同**的单位不许互相配上：别名表是按
    税号建的（见 :func:`_counterparty_aliases`）。
    """
    direction = "CREDIT" if invoice_type == "OUTPUT" else "DEBIT"
    names = {_rule_match_text_loose(party)}
    names.update(_rule_match_text_loose(alias) for alias in aliases if _text(alias))
    candidates: list[Subject] = []
    for name in names:
        candidates.extend(accounts.get((direction, name), []))
    if len({subject.code for subject in candidates}) != 1:
        return None
    return candidates[0]


def _persisted_overrides(record: InvoiceRecord) -> dict[str, Any]:
    """这张发票**上次落库**的人工覆盖项。

    存在 ``payload.resolution.overrides`` 里 —— 预览算完时一起写进去的，
    所以它是「用户上次做好的决定」的存根。
    """
    resolution = _resolution(record)
    saved = resolution.get("overrides")
    return dict(saved) if isinstance(saved, dict) else {}


def _subject_ids_in(override: dict[str, Any]) -> list[int | None]:
    """一份覆盖项里用到的**科目 id**。

    三个位置：税额科目、结算科目、逐项科目（``line_subjects`` 的每个值）。
    """
    ids: list[int | None] = [
        override.get("tax_subject_id"),
        override.get("settlement_subject_id"),
    ]
    lines = override.get("line_subjects")
    if isinstance(lines, dict):
        ids.extend(lines.values())
    return ids


def _usable_subject_ids(db: Session, book_id: int, ids: Iterable[int | None]) -> set[int]:
    """这些 id 里，哪些是**现在还能用**的科目。

    「能用」= 属于本账套 + 启用 + 末级 —— 与 ``_ensure_leaf_subjects`` 的
    判据逐字一致，区别只在于：那边遇到不能用的会**抛错**，这里把不能用的
    **剔掉**。两处判据必须一致，否则会出现「这里放过去了、那边又炸了」。
    """
    wanted = {
        subject_id for value in ids
        if (subject_id := _dirty_subject_id(value)) is not None
    }
    if not wanted:
        return set()
    rows = db.scalars(
        select(Subject).where(Subject.book_id == book_id, Subject.id.in_(wanted))
    ).all()
    return {row.id for row in rows if row.active and row.is_leaf}


def _sanitize_saved_override(override: dict[str, Any], usable: set[int]) -> dict[str, Any]:
    """把「落库的覆盖项」里指向**已不可用科目**的部分剔掉。

    为什么要剔：落库的覆盖项是**历史**。用户上次挑的科目，今天可能已经
    停用或不再是末级了。照用的话，预览会直接报错
    （``_ensure_leaf_subjects`` 见到停用科目会抛「人工覆盖科目包含已停用科目」），
    **整个批次都打不开** —— 一张票的历史决定拖垮了另外几十张。

    剔掉之后，那一项回落规则/配置科目；界面上「结算科目来源」会从
    「人工指定」变回「配置科目」，用户看得见，不是悄悄换的。
    """
    out = dict(override)
    for key in ("tax_subject_id", "settlement_subject_id"):
        value = out.get(key)
        subject_id = _dirty_subject_id(value)
        if value is not None and (subject_id is None or subject_id not in usable):
            out.pop(key)
    lines = out.get("line_subjects")
    if isinstance(lines, dict):
        kept = {
            key: value for key, value in lines.items()
            if value is None
            or (subject_id := _dirty_subject_id(value)) is not None
            and subject_id in usable
        }
        if kept:
            out["line_subjects"] = kept
        else:
            out.pop("line_subjects")
    return out


def _excluded_line_indexes(override: dict[str, Any]) -> set[int]:
    """人工排除的明细行号；非数字、Unicode 数字与超长串一律忽略。"""
    raw = override.get("exclude_lines")
    if not isinstance(raw, (list, tuple)):
        return set()
    out: set[int] = set()
    for index in raw:
        text = str(index)
        if not text.isdigit():
            continue
        try:
            out.add(int(text))
        except (ValueError, OverflowError):
            continue
    return out


def _saved_overrides_by_record(db: Session, book_id: int,
                               records: list[InvoiceRecord]) -> dict[int, dict[str, Any]]:
    """每张发票**落库的**人工覆盖项（已剔掉指向不可用科目的那些）。

    一次查完所有科目，别按记录逐个查 —— 一个批次几百张发票，逐个查就是
    几百次数据库往返。
    """
    saved: dict[int, dict[str, Any]] = {}
    wanted: list[int | None] = []
    for record in records:
        item = _persisted_overrides(record)
        if not item:
            continue
        saved[record.id] = item
        wanted.extend(_subject_ids_in(item))
    usable = _usable_subject_ids(db, book_id, wanted)
    return {rid: _sanitize_saved_override(item, usable) for rid, item in saved.items()}


def _override(record: InvoiceRecord, overrides: dict[str, dict],
              saved: dict[str, Any] | None = None) -> dict[str, Any]:
    """这一张的人工覆盖项：**落库的**与**这次传进来的**合并。

    落库的垫底（那是用户上次做好的决定），这次传进来的盖在上面
    （那是用户刚做的决定，更近）。

    **为什么不能只用传进来的。**

    前端只在用户**动过**某一行时才有那一行的覆盖项 —— 它不知道用户
    在上一次会话里改过什么。于是刷新页面、或从历史里重开一个批次时，
    一次「重新计算预览」就会把用户人工改过的科目、发票类型**全部冲掉**，
    悄悄按规则重算一遍。页面上看着像「改过」，账上记的却是另一个科目。

    这跟「忽略是结论、不是待算的草稿」是同一条道理
    （见 :func:`_is_ignored`）：人工改过的地方是**结论**，
    重算是拿草稿去盖结论。

    ``line_subjects`` 是**逐项**的字典，要合而不是整个换 ——
    否则新传进来的 ``{1: X}`` 会把落库的 ``{0: Y}`` 顶掉。
    """
    persisted = saved if saved is not None else _persisted_overrides(record)
    incoming = overrides.get(str(record.id)) or {}
    incoming_lines = incoming.get("line_subjects")
    if incoming_lines is not None and not isinstance(incoming_lines, dict):
        raise ValueError("逐项覆盖项（line_subjects）必须是对象")
    persisted_lines = persisted.get("line_subjects")
    if not isinstance(persisted_lines, dict):
        persisted_lines = {}
    merged = {**persisted, **incoming}
    lines = {
        **persisted_lines,
        **(incoming_lines or {}),
    }
    if lines:
        merged["line_subjects"] = lines
    return merged


def _is_ignored(record: InvoiceRecord, override: dict[str, Any]) -> bool:
    """这一张现在算不算「已被点名忽略」。

    判定顺序和前端的 ``isIgnoredRow`` 一致：

    1. 覆盖项里**明确**写了 ignored —— 照它走（True 是点名忽略，
       False 是取消忽略）；
    2. 覆盖项没提 —— 回落到**已经落库的状态**。

    第 2 条是「重新计算预览不该抹掉已忽略」的关键。以前这里只认覆盖项：
    从历史里重开一个批次、点一次「重新计算预览」，那些早就点名忽略的
    发票就被重新算成「可生成」—— 用户已经做好的决定，被一次重算悄悄
    抹掉。忽略是**结论**，不是待算的草稿，草稿才会被下一次重算盖掉。

    注意覆盖项优先于落库状态：用户点「取消忽略」时前端会明确发
    ``ignored=False``，那一条必须能盖过库里记着的「已忽略」。
    """
    flag = override.get("ignored")
    if flag is True:
        return True
    if flag is False:
        return False
    if record.status == "IGNORED":
        return True
    return bool(_resolution(record).get("ignored"))


def _norm_tax_id(value: str) -> str:
    """税号比对的键：去空白 + 小写。"""
    return re.sub(r"\s+", "", _text(value)).casefold()


def _own_tax_ids(taxpayer_id: str) -> set[str]:
    """账套配置里的**本方税号**（可以填多个）。

    一个账套里可能有多个主体开票（母子公司、关联公司共用一本账）。只填一个
    时，另一家的票一律判不出进项/销项 —— 整批卡在「无法根据账套税号判断
    进项/销项」上，只能一张张手选。

    **分隔符只用标点**，不用空白：税号里带空格（``91350626 MADY3CR617``）
    是常见写法，按空白切会把一个税号切成两半碎片，谁都配不上。空白交给
    :func:`_norm_tax_id` 去 —— 它本来就去掉所有空白。
    """
    ids: set[str] = set()
    for part in re.split(r"[,;、，；]+", _text(taxpayer_id)):
        key = _norm_tax_id(part)
        if key:
            ids.add(key)
    return ids


def _type_from_taxpayer(meta: dict[str, Any], taxpayer_id: str,
                        own_names: Iterable[str] = ()) -> str:
    """判断这张票是进项还是销项。

    进项 = 我方是购方；销项 = 我方是销方。判据按可靠程度排：

    1. **税号** —— 票上的购方/销方税号等于账套配置的本方税号（可以配多个）；
    2. **单位名称** —— 税号对不上（对方是另一家关联公司开的票，或票面税号
       解析错了），但票面上的名字就是账套自己的名字。

    两个判据都判不出来才返回 UNKNOWN —— 那是真的看不出来，交给用户选，不猜。
    """
    invoice_type, _ = _detect_invoice_type(meta, taxpayer_id, own_names)
    return invoice_type


def _detect_invoice_type(meta: dict[str, Any], taxpayer_id: str,
                         own_names: Iterable[str] = ()) -> tuple[str, str]:
    """判断方向，**并说明凭什么判的**。

    返回 ``(方向, 依据)``，依据是给界面看的：

    * ``TAX_ID`` —— 票上的税号是账套配置的本方税号；
    * ``NAME`` —— 税号对不上，但票面上的名字就是账套自己的名字；
    * ``UNKNOWN`` —— 真的看不出来。

    **方向是自动判出来的，界面必须告诉用户依据** —— 判错了用户得能看出来，
    也得能自己改（人工指定的依据是 ``MANUAL``，见 :func:`_build_preview`）。
    """
    own_ids = _own_tax_ids(taxpayer_id)
    buyer = _norm_tax_id(meta.get("buyer_tax_id"))
    seller = _norm_tax_id(meta.get("seller_tax_id"))
    if buyer and buyer in own_ids:
        return "INPUT", "TAX_ID"
    if seller and seller in own_ids:
        return "OUTPUT", "TAX_ID"
    names = {_rule_match_text_loose(name) for name in own_names if _text(name)}
    if names:
        if _rule_match_text_loose(meta.get("buyer_name")) in names:
            return "INPUT", "NAME"
        if _rule_match_text_loose(meta.get("seller_name")) in names:
            return "OUTPUT", "NAME"
    return "UNKNOWN", "UNKNOWN"


def _own_names(db: Session, book_id: int) -> list[str]:
    """账套自己的单位名 —— 税号认不出本方时，用它认「这是我方的票」。"""
    from app.models import Book

    book = db.get(Book, book_id)
    if book is None:
        return []
    return [book.company_name, book.name]


def _counterparty_role(rules: list[InvoiceRule], subjects: dict[int, Subject],
                       name: str) -> str:
    """对方单位在这个账套里是**客户**还是**供应商**（看不出来就返回空串）。

    判据是「对方单位命中的那条 SELLER 规则指向什么」：

    * 规则写明了 ``invoice_type``（OUTPUT/INPUT）—— 那是用户自己说的；
    * 规则是 BOTH —— 看科目：收入类（损益且贷方）是客户，费用类（损益且借方）
      是供应商；既不是收入也不是费用的（资产、负债）说明不了角色。

    **只用 SELLER 规则**：项目规则（ITEM）指向费用科目是常事，从它推出
    「对方是供应商」会把销项票判成进项。
    """
    label = _text(name)
    if not label:
        return ""
    roles: set[str] = set()
    for rule in rules:
        if rule.match_type != "SELLER" or not rule.active:
            continue
        if not _name_matches_keyword(rule.keyword, label):
            continue
        if rule.invoice_type == "OUTPUT":
            roles.add("CUSTOMER")
        elif rule.invoice_type == "INPUT":
            roles.add("SUPPLIER")
        else:
            subject = subjects.get(rule.subject_id)
            if subject is None or subject.category != "PROFIT":
                continue
            roles.add("CUSTOMER" if subject.direction == "CREDIT" else "SUPPLIER")
    return roles.pop() if len(roles) == 1 else ""


def _type_from_counterparty(rules: list[InvoiceRule], subjects: dict[int, Subject],
                            meta: dict[str, Any],
                            own_names: Iterable[str] = ()) -> str:
    """税号认不出本方时，用**对方单位的角色**反推方向。

    对方单位命中了指向收入科目的规则 ⇒ 对方是客户 ⇒ 我方是销方 ⇒ 销项；
    命中了指向费用科目的规则 ⇒ 对方是供应商 ⇒ 我方是购方 ⇒ 进项。

    两边都像（买的是客户、卖的又是供应商）说明这张票两边都不是我方，
    判不出来就还是 UNKNOWN。

    **只拿「对方」的规则当证据。** 规则关键词命中**我方**单位名的那条，
    说的是我方自己是谁，不能拿来反推 —— 否则我方自己被判成「客户」，
    销项票会被推成进项（借成本费用、贷结算科目），方向直接反。
    """
    own = [name for name in own_names if _text(name)]
    usable = [rule for rule in rules
              if not any(_name_matches_keyword(rule.keyword, name) for name in own)]
    buyer_role = _counterparty_role(usable, subjects, meta.get("buyer_name"))
    seller_role = _counterparty_role(usable, subjects, meta.get("seller_name"))
    if buyer_role == "CUSTOMER" and seller_role != "SUPPLIER":
        return "OUTPUT"
    if seller_role == "SUPPLIER" and buyer_role != "CUSTOMER":
        return "INPUT"
    return "UNKNOWN"


def _resolve_invoice_type(
    record: InvoiceRecord,
    override: dict[str, Any],
    meta: dict[str, Any],
    config: dict[str, Any],
    rules: list[InvoiceRule],
    subjects: dict[int, Subject],
    own_names: Iterable[str],
) -> tuple[str, str]:
    """这张发票的进项/销项方向，以及该方向的判定依据。

    方向优先级是「人工指定 > 上次判定 > 自动判定」；自动判定按
    税号 → 单位名称 → 对方单位角色逐级回落。
    """
    manual = _text(override.get("invoice_type"))
    if manual not in ("INPUT", "OUTPUT"):
        manual = ""
    stored = str(record.invoice_type or "UNKNOWN")
    stored_source = str(_resolution(record).get("direction_source") or "")
    detected, source = _detect_invoice_type(
        meta, config.get("taxpayer_id", ""), own_names)
    if detected == "UNKNOWN":
        detected = _type_from_counterparty(rules, subjects, meta, own_names)
        source = "COUNTERPARTY" if detected != "UNKNOWN" else "UNKNOWN"
    if manual:
        return manual, "MANUAL"
    if stored in ("INPUT", "OUTPUT"):
        if stored_source == "COUNTERPARTY" and detected != "UNKNOWN":
            return detected, source
        if detected == "UNKNOWN" or detected != stored:
            return stored, "SAVED"
        return stored, source
    return detected, source


def _decimal_string(value: Decimal) -> str:
    from app.core.money import quantize_money

    return format(quantize_money(value), "f")


# ----------------------------------------------------------------------
# 结算科目：对账单识别
# ----------------------------------------------------------------------


def _release_statement_claims(db: Session, batch: InvoiceBatch,
                               record_rows: list[InvoiceRecord],
                               only_ids: set[str] | None) -> None:
    """重算预览之前，把「本批次里还没提交的发票」占用的流水放掉。

    只重算一张（``only_ids``）时只放那一张的 —— 别的发票占着的流水不能动，
    那是真的有主了。

    **已提交的发票不放**：它们的凭证已经在账上，放掉会让同一条流水
    再被一张新发票认领一次。

    **例外是「孤儿」**：状态还停在「已生成」、可凭证已经被删了的那种 ——
    它的凭证不在账上，放掉它占着的流水是放回一张本来就空着的位置。
    """
    from app.bankstatement import matching

    targets = [
        row for row in record_rows
        if not (row.status == "COMMITTED" and row.voucher_id is not None)
        and (only_ids is None or str(row.id) in only_ids)
    ]
    if not targets:
        return
    matching.release_claims(db, [row.id for row in targets])


def _statement_settlement(db: Session, book_id: int, total: Decimal,
                           invoice_type: str, claimed_rows: set[int],
                           candidates: list[dict[str, Any]] | None = None,
                           accounts: dict[int, Subject] | None = None,
                           ) -> tuple[dict[str, Any] | None, str]:
    """按「金额 + 收支方向」去对账单里找这条发票的结算账户。

    返回 ``(命中的流水, 提示语)``。命中不了时提示语说明为什么 ——
    「多账户同额」与「没命中」在界面上要显示成不同的两句话，因为用户
    要做的动作不一样（一个要去指定账户，一个去确认钱还没到账）。

    **命中不到就回落配置科目，绝不猜。** 猜出来的结算科目会让凭证上的
    银行账户是错的，而那种错要等到对不上账时才发现。
    """
    from app.bankstatement import matching

    direction = matching.direction_for_invoice(invoice_type)
    if not direction or total == 0:
        return None, ""
    if candidates is None:
        candidates = matching.candidates_for(db, book_id, total, direction)
    candidates = [
        item for item in candidates if item["row_id"] not in claimed_rows]
    if not candidates:
        return None, ""
    hit, hint = matching.pick(candidates)
    if hit is None:
        return None, hint
    # 命中的那个科目必须是**本账套的末级启用科目** —— 对账单可以是别的
    # 账套传进来的（跨账套共享一个网银账户的情况），那种科目不能拿来记账。
    account_subject_id = int(hit["account_subject_id"])
    subject = (
        accounts.get(account_subject_id)
        if accounts is not None
        else db.get(Subject, account_subject_id)
    )
    if subject is None or subject.book_id != book_id:
        return None, "命中的账户科目不属于本账套，需人工指定"
    if not subject.is_leaf:
        return None, "命中的账户科目不是末级科目，需人工指定"
    if not subject.active:
        return None, "命中的账户科目已停用，需人工指定"
    return hit, ""


def _statement_account_subjects(
    db: Session,
    statement_candidates: dict[tuple[str, Decimal], list[dict[str, Any]]],
) -> dict[int, Subject]:
    """一次取回候选流水引用的账户科目，供整批发票共用。"""
    ids = sorted({
        int(item["account_subject_id"])
        for candidates in statement_candidates.values()
        for item in candidates
    })
    if not ids:
        return {}
    return {
        int(row.id): row
        for row in db.scalars(select(Subject).where(Subject.id.in_(ids))).all()
    }


def _prefetch_statement_candidates(
    db: Session,
    book_id: int,
    record_rows: list[InvoiceRecord],
    rules: list[InvoiceRule],
    config: dict[str, Any],
    subjects: dict[int, Subject],
    own_names: Iterable[str],
    overrides: dict[str, dict],
    saved_overrides: dict[int, dict],
    only_ids: set[str] | None,
) -> dict[tuple[str, Decimal], list[dict[str, Any]]]:
    """按整批发票的金额预取对账单候选，避免每张发票各查一次。"""
    from app.bankstatement import matching

    requests: list[tuple[Decimal, str]] = []
    for record in record_rows:
        if only_ids is not None and str(record.id) not in only_ids:
            continue
        if record.status == "COMMITTED" and record.voucher_id is not None:
            continue
        override = _override(record, overrides, saved_overrides.get(record.id))
        if _is_ignored(record, override) or override.get("settlement_subject_id"):
            continue
        invoice_type, _ = _resolve_invoice_type(
            record, override, _meta(record), config, rules, subjects, own_names)
        direction = matching.direction_for_invoice(invoice_type)
        if direction is None:
            continue
        excluded = _excluded_line_indexes(override)
        _, _, total = _booked_totals(_meta(record), _lines(record), excluded)
        if total == 0:
            continue
        requests.append((total, direction))
    if not requests:
        return {}
    return matching.candidates_for_many(db, book_id, requests)


def _booked_totals(meta: dict[str, Any], lines: list[dict[str, Any]],
                   excluded: set[int]) -> tuple[Decimal, Decimal, Decimal]:
    """这张发票**实际入账**的不含税额、税额与价税合计。

    人工排除的明细行不入账，票面合计里属于它的部分也要扣掉 —— 只剔除明细、
    仍按票面全额记结算分录的话，借方少了被排除的行，借贷必然不平（审查 F24）。
    """
    base = _money(meta.get("total_excl_tax"))
    tax = _money(meta.get("total_tax"))
    total = _money(meta.get("total_incl_tax"))
    excluded_amount = sum(
        (_money(lines[index].get("amount")) for index in excluded if index < len(lines)),
        Decimal("0"))
    excluded_tax = sum(
        (_money(lines[index].get("tax")) for index in excluded if index < len(lines)),
        Decimal("0"))
    has_base = base != 0
    has_tax = tax != 0
    if has_base:
        base -= excluded_amount
    elif lines:
        base = sum((_money(line.get("amount")) for index, line in enumerate(lines)
                    if index not in excluded), Decimal("0"))
    if has_tax:
        tax -= excluded_tax
    elif lines:
        tax = sum((_money(line.get("tax")) for index, line in enumerate(lines)
                   if index not in excluded), Decimal("0"))
    if total:
        total -= excluded_amount + excluded_tax
    else:
        total = base + tax
    return base, tax, total


def _plan_statement_settlements(
    db: Session,
    book_id: int,
    record_rows: list[InvoiceRecord],
    rules: list[InvoiceRule],
    config: dict[str, Any],
    subjects: dict[int, Subject],
    own_names: Iterable[str],
    overrides: dict[str, dict],
    saved_overrides: dict[int, dict],
    only_ids: set[str] | None,
) -> tuple[
    dict[int, tuple[dict[str, Any] | None, str]],
    dict[int, Subject],
]:
    """先按页序选定流水，再批量认领。

    候选流水已经整批预取，但认领原先仍逐张 UPDATE。这里把两件事分开：
    先在内存里按「同批次先到先得」确定每张发票最多认领哪一行，再调用
    :func:`matching.claim_many` 一次写入。条件更新仍由数据库判断，预取后
    被别人占用或已经入账的行不会成功；失败的那张按原口径回落配置科目，
    并保留「流水已被占用」的提示。
    """
    from app.bankstatement import matching

    statement_candidates = _prefetch_statement_candidates(
        db, book_id, record_rows, rules, config, subjects, own_names,
        overrides, saved_overrides, only_ids)
    statement_accounts = _statement_account_subjects(db, statement_candidates)
    planned: dict[int, tuple[dict[str, Any] | None, str]] = {}
    claimed_rows: set[int] = set()
    assignments: list[tuple[int, int]] = []
    for record in record_rows:
        if only_ids is not None and str(record.id) not in only_ids:
            continue
        if record.status == "COMMITTED" and record.voucher_id is not None:
            continue
        meta = _meta(record)
        lines = _lines(record)
        override = _override(record, overrides, saved_overrides.get(record.id))
        if _is_ignored(record, override) or override.get("settlement_subject_id"):
            continue
        invoice_type, _ = _resolve_invoice_type(
            record, override, meta, config, rules, subjects, own_names)
        direction = matching.direction_for_invoice(invoice_type)
        if direction is None:
            continue
        excluded = _excluded_line_indexes(override)
        _, _, total = _booked_totals(meta, lines, excluded)
        if total == 0:
            continue
        matched, hint = _statement_settlement(
            db, book_id, total, invoice_type, claimed_rows,
            candidates=statement_candidates.get((direction, total), []),
            accounts=statement_accounts)
        planned[record.id] = (matched, hint)
        if matched is not None:
            row_id = int(matched["row_id"])
            claimed_rows.add(row_id)
            assignments.append((row_id, int(record.id)))

    if assignments:
        claimed = matching.claim_many(db, assignments)
        for record_id, (matched, hint) in list(planned.items()):
            if matched is None or int(matched["row_id"]) in claimed:
                continue
            planned[record_id] = (
                None, "流水已被其他操作占用或已入账，需人工指定")
    return planned, statement_accounts


def _build_preview(
    db: Session,
    batch: InvoiceBatch,
    rules: list[InvoiceRule],
    config: dict[str, Any],
    overrides: dict[str, dict],
    only_ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], int, int]:
    """重算预览。

    ``only_ids`` 给定时**只重算这几张**：其余记录的落库状态原样保留。
    「忽略这一张」走的就是这条路 —— 别的记录上还没点「重新计算预览」的
    改动不跟着落库（点一下忽略封面页，不该顺手把用户还没确认的科目
    改动一起存了）。
    """
    record_rows = sorted(batch.invoices, key=lambda row: row.page_index)
    # **重算之前先放掉「本批次里还没提交的发票」占用的流水。**
    #
    # 用户在预览里把一张发票的金额改了之后，原来占着的那条流水应当重新
    # 变成「没人用」—— 否则改完之后：那条流水永远显示「已被发票占用」，
    # 而真正该占它的发票（金额改过的那张）反而匹配不上，回落到配置科目。
    #
    # **已提交的发票不放**：它们的凭证已经在账上，放掉会让同一条流水
    # 再被一张新发票认领一次。
    _release_statement_claims(db, batch, record_rows, only_ids)
    default_ids = [config.get(key) for key in CONFIG_SUBJECT_KEYS]
    subjects = _ensure_leaf_subjects(db, batch.book_id, default_ids, "发票默认科目")
    subjects.update(_ensure_leaf_subjects(
        db, batch.book_id, [rule.subject_id for rule in rules], "发票规则科目"))
    # **落库的**人工覆盖项：先剔掉指向已不可用科目的那些，再垫在这次
    # 传进来的覆盖项底下（见 :func:`_override` 的说明）。
    #
    # 这一步与下面那句严格校验是**两件事**：下面校验的是用户**刚点**的
    # （选错了要当场报错），这里处理的是**历史**（科目可能已经停用，
    # 历史不该拖垮整个批次）。
    saved_overrides = _saved_overrides_by_record(db, batch.book_id, record_rows)
    # 人工覆盖的科目不一定出现在默认配置或规则里，预览前统一加载并校验，
    # 这样前端选择合法末级科目后不会被误报为「无效科目」。
    #
    # **落库的覆盖项也要一起加载**：用户上次挑的逐项科目不在这次请求里，
    # 漏了它，下面按「在不在 subjects 里」判定就会判成无效科目、整批被拦
    # （审查 F21）。
    override_subject_ids: list[int | None] = []
    for override in [*overrides.values(), *saved_overrides.values()]:
        override_subject_ids.extend(_subject_ids_in(override))
    subjects.update(_ensure_leaf_subjects(db, batch.book_id, override_subject_ids, "人工覆盖科目"))

    # 对方单位在同一个税号下出现过的其他名字 —— 规则只写了其中一个名字
    # 时，靠它把另一个名字的票也配上（见 :func:`_counterparty_aliases`）。
    aliases = _counterparty_aliases(db, batch.book_id)
    # 账套自己的单位名 —— 税号认不出本方时，用它认「这是我方的票」。
    own_names = _own_names(db, batch.book_id)
    # 与对方单位**同名**的往来科目 —— 规则没配、但科目早建好了的那种。
    accounts = _counterparty_accounts(db, batch.book_id)
    subject_years = SubjectYearCache(
        db,
        batch.book_id,
        [
            *subjects.values(),
            *(subject for rows in accounts.values() for subject in rows),
        ],
    )
    periods = _BookPeriodCache(db, batch.book_id)

    previews: list[dict[str, Any]] = []
    ready = 0
    errors = 0
    # 先确定整批发票各用哪条流水并一次认领，循环里不再逐张 UPDATE。
    planned_settlements, statement_accounts = _plan_statement_settlements(
        db, batch.book_id, record_rows, rules, config, subjects, own_names,
        overrides, saved_overrides, only_ids)
    for record in record_rows:
        if only_ids is not None and str(record.id) not in only_ids:
            continue
        if record.status == "COMMITTED" and record.voucher_id is not None:
            # **已入账的不重算。**
            #
            # 重新预览是为了改**还没入账**的那些发票。把已入账的也算一遍，
            # 它的状态会被改回「可生成」，下一次确认就**又生成一张凭证** ——
            # 同一张发票入两次账，账上凭空多一笔，还查不出是哪张干的。
            #
            # 所以这里只把它原样带出去（界面上还要显示它已经生成了），
            # 不重算、不改状态、不动它的 payload。
            previews.append(serialize_record(record, subjects))
            continue
        # **孤儿记录**（状态还停在「已生成」、可凭证已经被删了）落到下面
        # 按正常记录重算：科目重新解析、状态回到「可生成」，用户就能重新
        # 生成一张凭证。
        #
        # 上面那条「已入账的不重算」对它**不成立** —— 它的凭证已经不在账上了。
        # 不当孤儿处理，它就永远变不回「可生成」：服务端跳过重算，
        # 「确认生成」也只认「可生成」的那几张。
        meta = _meta(record)
        lines = _lines(record)
        override = _override(record, overrides, saved_overrides.get(record.id))
        if _is_ignored(record, override):
            # 用户点名「这张不算发票」：合并 PDF 里的封面、装订页、重复扫描页。
            # 不给它编造科目，也不把它算进可生成/有问题 —— 两头都不该拦下整批。
            record.status = "IGNORED"
            record.errors = []
            record.payload = {
                **_payload(record),
                "resolution": {**_resolution(record), "ignored": True},
            }
            previews.append(serialize_record(record, subjects))
            continue
        # 方向：**人工指定 > 上次判定的 > 自动判出来的**。
        #
        # 「上次判定的」是这张票上一次的结论 —— 解析时按税号判的，或上一次
        # 预览判出来的。它优先于自动判定：用户觉得方向不对，可以在预览里
        # 改，改完存成人工指定；不该由系统在背后悄悄翻回去。
        #
        # **但「上次」里有一种不算数：猜的。** 上一次是对方角色的推断
        # （COUNTERPARTY）、这一次税号或单位名能判 —— 用这一次的。否则
        # 上一次猜错之后，用户把「单位税号」填对了，方向也纠不回来。
        #
        # 自动判定按可靠程度排三档：税号 → 单位名称 → 对方单位角色。
        # 判出来是什么依据要**记下来** —— 用户得看得出这个方向是凭什么
        # 判的，判错了才改得动。
        invoice_type, source = _resolve_invoice_type(
            record, override, meta, config, rules, subjects, own_names)
        problems: list[str] = []
        issue_date = _date(meta.get("issue_date"))
        invoice_no = _text(meta.get("invoice_no"))
        if not invoice_no:
            problems.append("缺少发票号码")
        if issue_date is None:
            problems.append("缺少或无法识别开票日期")
        if invoice_type not in ("INPUT", "OUTPUT"):
            problems.append("无法根据账套税号判断进项/销项，请在预览中选择")
        if record.parse_warning:
            problems.append(record.parse_warning)
        # **入账时间**：默认开票时间（跟过去完全一样），人工改过就按改的来。
        book_date, book_mode, book_problems, book_period = _resolve_book_date(
            db, batch.book_id, issue_date, override, periods)
        problems.extend(book_problems)

        party = counterparty(meta, invoice_type)
        # 兜底科目分进项/销项：进项兜底记成本费用、销项兜底记收入，
        # 混用必有一边记错。UNKNOWN 不给兜底 —— 那张发票本来就要人工判定
        # 进项/销项，判定完自然会走对应的那一列。
        fallback_subject_id = None
        if invoice_type == "INPUT":
            fallback_subject_id = config.get("input_fallback_subject_id")
        elif invoice_type == "OUTPUT":
            fallback_subject_id = config.get("output_fallback_subject_id")
        line_subjects: dict[int, int] = {}
        line_resolution: list[dict[str, Any]] = []
        excluded = _excluded_line_indexes(override)
        for index, line in enumerate(lines):
            if index in excluded:
                line_resolution.append({"line_index": index, "excluded": True, "subject_id": None, "reason": "人工排除"})
                continue
            forced = (override.get("line_subjects") or {}).get(str(index))
            fallback = False
            if forced is not None:
                subject_id = int(forced)
                if subject_id not in subjects:
                    problems.append(f"第 {index + 1} 行指定了无效科目")
                    continue
                reason = "人工指定"
            else:
                party_aliases = _party_aliases(aliases, meta, invoice_type, party)
                subject_id, reason, kind = _resolve_rule(
                    rules, invoice_type, party, _text(line.get("name")),
                    party_aliases)
                if subject_id is None and kind == "unmatched":
                    # 规则没配上，先看账套的科目表里有没有一个与对方单位
                    # **同名**的往来科目（客户收入科目）—— 那是用户早就建好的
                    # 对应关系，不必再配一遍规则。
                    named = _account_by_counterparty(accounts, invoice_type, party,
                                                     party_aliases)
                    if named is not None:
                        subjects[named.id] = named
                        subject_id = named.id
                        reason = "同名往来科目"
                    elif fallback_subject_id:
                        # 配不出规则的项目落到兜底科目，不再报错。
                        #
                        # 以前这里是**整张发票作废**：一个没见过的怪项目就把这批
                        # 发票全堵住，而用户除了「给每个项目名都配一条规则」之外
                        # 没有第二条路。兜底让它们先记着 —— 但要在预览里标出来，
                        # 这些行是「等人回头核对」，不是「已经对了」。
                        subject_id = int(fallback_subject_id)
                        reason = "兜底科目"
                        fallback = True
            if subject_id is None:
                problems.append(f"第 {index + 1} 行「{_text(line.get('name')) or '未命名项目'}」{reason or '没有科目'}")
            else:
                line_subjects[index] = subject_id
            line_resolution.append({
                "line_index": index,
                "excluded": False,
                "subject_id": subject_id,
                "reason": reason or "规则命中",
                "fallback": fallback,
            })

        base, tax, total = _booked_totals(meta, lines, excluded)
        if total != base + tax:
            problems.append(f"金额校验不一致：不含税 {base} + 税额 {tax} != 价税合计 {total}")
        # **结算科目的取值序：人工指定 > 对账单识别 > 自动制证配置。**
        #
        # 为什么要有对账单这一层：发票上不写「从哪个账户付的钱」，
        # 而对账单知道。用户在「流水对账」里把网银导出的对账单绑到
        # 具体的 1002 子科目上之后，这张发票的结算科目就该自动跟过去，
        # 不用每张发票手工选一次 —— 尤其是一笔发票对应一个专用账户时。
        #
        # 命中不唯一（多账户同额）或者压根没命中时，**一律回落配置科目**，
        # 并在 ``settlement_source``/``settlement_note`` 里说清为什么 ——
        # 绝不猜。
        settlement_source = ""
        settlement_note = ""
        settlement_subject_id = override.get("settlement_subject_id")
        if settlement_subject_id:
            settlement_source = "MANUAL"
        else:
            matched, hint = planned_settlements.get(record.id, (None, ""))
            if matched is not None:
                settlement_subject_id = matched["account_subject_id"]
                settlement_source = "STATEMENT"
                settlement_note = (
                    f"命中流水：{matched['filename']} 第 {matched['seq']} 行"
                    f"（{matched['tx_date']}，{matched['account_subject_code']}"
                    f" {matched['account_name']}）")
                account_subject = statement_accounts.get(
                    int(settlement_subject_id))
                if account_subject is not None:
                    subjects[account_subject.id] = account_subject
            if matched is None:
                settlement_subject_id = config.get(
                    "input_credit_subject_id" if invoice_type == "INPUT"
                    else "output_debit_subject_id")
                settlement_source = "CONFIG"
                if not settlement_note:
                    settlement_note = hint
        # 只有销项需要税额科目。小微企业不做进项抵扣（用户约定），进项的税额
        # 直接计入成本费用，不落到任何应交税费明细科目上。
        tax_subject_id = None
        if invoice_type == "OUTPUT":
            tax_subject_id = override.get("tax_subject_id") or config.get("output_tax_subject_id")
            if not tax_subject_id:
                problems.append("未配置税额科目")
        if not settlement_subject_id:
            problems.append("未配置结算科目")
        if tax_subject_id and int(tax_subject_id) not in subjects:
            subjects.update(_ensure_leaf_subjects(db, batch.book_id, [int(tax_subject_id)], "税额科目"))
        if settlement_subject_id and int(settlement_subject_id) not in subjects:
            subjects.update(_ensure_leaf_subjects(db, batch.book_id, [int(settlement_subject_id)], "结算科目"))

        # 一张发票一张凭证，**按项目列支**：发票上每个项目一行借方（销项是
        # 贷方），不再按科目合并。
        #
        # 原来同一科目的几行会并成一条借方。合并之后凭证上看不见这张发票
        # 买了哪几样东西，摘要也只能写「发票 XXXXX」—— 摘要里没有项目名，
        # 翻凭证时认不出是哪笔。逐项列支的代价是凭证长几行，换来的是
        # 「凭证上逐项对得上发票」。
        items: list[dict[str, Any]] = []
        item_index: list[int] = []
        for index, subject_id in line_subjects.items():
            line = lines[index]
            items.append({
                "subject_id": subject_id,
                "amount": _money(line.get("amount")),
                # 摘要 = 发票上印的项目名。``display_name`` 是干净的那个
                # （规格型号被 PDF 文字层粘在项目名后面，见 text_parser），
                # 没有就退回原名。
                "summary": _text(line.get("display_name")) or _text(line.get("name")) or "未命名项目",
            })
            item_index.append(index)

        # **各项目的金额必须加总成发票的金额。**
        #
        # 凭证的借方是逐项列的、贷方是发票的价税合计，两边必须相等 ——
        # 不相等的话这张凭证**借贷不平**，而用户在预览页看不出来，只在点
        # 「确认生成」时才炸（那时整批回滚，白忙一场）。
        #
        # 差的**几分钱**（发票自己就这么印的）落到最后一项上：金额以发票
        # 的合计为准，明细是它的拆解。差得多（超过 5 分）就不是舍入，
        # 是**少解析了一项** —— 那时不能替用户编一个金额出来，让它当
        # 异常报出去，那张发票会被标成红字等人核对。
        rounding = Decimal("0")
        if items:
            line_sum = sum((item["amount"] for item in items), Decimal("0"))
            diff = (total - tax) - line_sum
            if diff != 0:
                if abs(diff) <= Decimal("0.05"):
                    # 落到**最后一个非零**明细行上。
                    #
                    # 原来是无条件落 ``items[-1]`` —— 但最后一行可能是净额
                    # 抵成 0 的那种（整额折扣，见 ``_net_items``）。那行最后
                    # 不生成分录，差的几分钱就跟着它一起蒸发了：借方少了几
                    # 分、贷方没少，这张票照样过不去 —— 而且错得没头没脑。
                    #
                    # 同样不能选「加上差值正好抵成 0」的行：那行本来有数，
                    # 抵成 0 之后它也被剔掉，几分钱还是没了。
                    target = next(
                        (item for item in reversed(items)
                         if item["amount"] != 0 and item["amount"] + diff != 0),
                        None,
                    )
                    if target is None:
                        problems.append(
                            f"各项目金额合计 {line_sum} 与发票金额 {total - tax} 不一致"
                            f"（差 {diff}），请核对发票明细")
                    else:
                        target["amount"] += diff
                        rounding = diff
                else:
                    problems.append(
                        f"各项目金额合计 {line_sum} 与发票金额 {total - tax} 不一致"
                        f"（差 {diff}），请核对发票明细")
        entries: list[dict[str, Any]] = []
        summary = f"发票 {invoice_no or '未识别'}"
        # **科目没配齐就不生成分录。**
        #
        # 少了结算科目（或销项少了税额科目），这里以前是 ``int(None)`` ——
        # 直接抛 TypeError，接口层翻成 500，用户看到的是「服务器错误」，
        # 而真正的原因（「未配置结算科目」）就写在上面那行 ``problems`` 里，
        # 永远轮不到显示。改成：科目不齐就**不生成分录**，让上面那句
        # 「未配置结算科目」变成界面上看得见的红字。
        if invoice_type == "INPUT" and settlement_subject_id:
            entries = _input_entries(items, tax, int(settlement_subject_id), total, summary)
        elif invoice_type == "OUTPUT" and settlement_subject_id and tax_subject_id:
            entries = _output_entries(items, tax, int(tax_subject_id),
                                      int(settlement_subject_id), total, summary)

        # 科目表每个年度各有一份 —— 配置里存的科目 id 可能属于别的年度，
        # 而这张发票记在哪一年由**开票日期**决定。所以按编码把科目搬到
        # 目标年度的科目表上；搬不过去的当场报出来。
        #
        # 这一步放在这里而不是等生成凭证时：预览页要显示的就是最终会
        # 记到哪个科目上，两边不一致的话用户核对的是一张不存在的凭证。
        if entries:
            # 目标年度按**入账日期**算：跨年时，科目要搬到入账那一年去。
            #
            # 入账时间不在任何期间里（用户把日期选到了没开立的月份）时，
            # 退回开票日期那一年 —— 这一张已经标了红，不该再让整批预览炸掉。
            target_year = (book_period.year if book_period is not None
                           else _safe_year_of(db, batch.book_id, issue_date))
            mapping, missing = subject_years.remap(
                target_year, [int(e["subject_id"]) for e in entries])
            if missing:
                problems.append(
                    f"这些科目在 {target_year} 年度的科目表里不存在，"
                    f"无法入账：{'、'.join(missing)}。"
                    f"请在发票设置里改成本年度的科目")
            else:
                entries = [
                    {**e, "subject_id": mapping.get(int(e["subject_id"]), int(e["subject_id"]))}
                    for e in entries
                ]

        # **借贷必须平**，而且要在这里平，不是等到「确认生成」才平。
        #
        # 平不了的情况是有的：整张票的明细净额全被折扣抵成 0（借方一条都
        # 不成行），或者票面金额是 0。这类票在预览页就该标红等人看，
        # 留到「确认生成」才炸的话，那一下是**整批回滚** —— 几十张本来
        # 没问题的凭证陪着一张有问题的票一起白干。
        if entries:
            debit = sum((_money(e["amount"]) for e in entries
                         if e["direction"] == "DEBIT"), Decimal("0"))
            credit = sum((_money(e["amount"]) for e in entries
                          if e["direction"] == "CREDIT"), Decimal("0"))
            if debit != credit:
                problems.append(f"分录借贷不平：借 {debit} / 贷 {credit}")
        if total == 0:
            problems.append("发票金额为 0，无法生成凭证")
        if not items:
            problems.append("没有可入账的发票明细")
        if problems:
            record.status = "REJECTED"
            errors += 1
        else:
            record.status = "READY"
            ready += 1
        record.invoice_type = invoice_type
        record.invoice_no = invoice_no or None
        record.issue_date = issue_date
        record.errors = problems
        record.payload = {
            **_payload(record),
            "resolution": {
                "invoice_type": invoice_type,
                # 方向**凭什么判的**：MANUAL 人工指定 / TAX_ID 按税号 /
                # NAME 按单位名称 / COUNTERPARTY 按对方单位科目推断 /
                # SAVED 沿用上次判定。界面上要标出来 —— 自动判的方向用户
                # 得看得出依据。
                "direction_source": source,
                # **实际入账的日期**（默认开票时间）与界面上的模式。
                # 凭证日期就是它 —— 「确认生成」那一步照着它记账。
                "book_date": book_date.isoformat() if book_date else "",
                "book_date_mode": book_mode,
                # 结算科目**从哪来**：MANUAL 人工指定 / STATEMENT 对账单识别 /
                # CONFIG 自动制证配置。界面上要给用户看这三个标签。
                "settlement_source": settlement_source,
                "settlement_note": settlement_note,
                "line_resolution": line_resolution,
                "counterparty": party,
                "base": _decimal_string(base),
                "tax": _decimal_string(tax),
                "total": _decimal_string(total),
                # 各行**实际入账**的金额。与 payload 里的 lines（发票上印的
                # 原数）可能差那几分钱 —— 前端要显示的是这个，不是原数。
                "line_amounts": {
                    str(index): _decimal_string(item["amount"])
                    for index, item in zip(item_index, items)
                },
                # 末项为对齐发票合计而调整的金额（0 表示没调整）。
                "rounding": _decimal_string(rounding) if rounding else "",
                # 净额抵成 0 的明细行（整额折扣）。这些行**不生成分录** ——
                # 前端要标出来，不然用户看见「凭证预览」里没有这一项，
                # 会以为漏记了。
                "zero_lines": [
                    index for index, item in zip(item_index, items)
                    if item["amount"] == 0
                ],
                "entries": entries,
                "overrides": override,
            },
        }
        previews.append(serialize_record(record, subjects))
    if only_ids is None:
        # 只重算了几张的时候，ready/errors 只是那几张的张数 —— 回写到批次表上
        # 会把整批的快照写坏。这种情况下批次表那两列由调用方按现算结果更新。
        batch.ready_count = ready
        batch.error_count = errors
    return previews, ready, errors


def _net_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把**净额抵成 0** 的明细行剔掉。

    发票上常见「整额折扣」：一行商品原价 2.04，紧跟着一行 -2.04 的折扣行，
    净额正好抵成 0（超市的买一送一、满减就是这么印的）。解析器把折扣行并进
    商品行，于是这行的金额是 0。

    这一行**不该**变成一条 0 金额的分录：凭证上凭空多一行 0、报表上多一行
    没有金额的格子，数据库的 ``ck_entry_amount_nonzero`` 也会拦下来 ——
    拦下来的后果是「确认生成」时整批回滚，61 张凭证一张都生成不出来。

    剔掉它**不影响恒等式**：0 加进任何和里都不变，Σ明细 仍等于 Σ可入账明细，
    借方合计仍等于价税合计。发票上这一项照样列在预览的明细表里（金额 0.00），
    用户看得见它被抵掉了，只是不进凭证。
    """
    return [item for item in items if item["amount"] != 0]


def _input_entries(
    items: list[dict[str, Any]],
    tax: Decimal,
    settlement_subject_id: int,
    total: Decimal,
    summary: str,
) -> list[dict[str, Any]]:
    """进项发票的分录：**每个项目一行借方**，结算贷记价税合计。

    ``items`` 是发票明细逐项摊开的入账行，每项一个科目、一个金额、一个摘要
    （摘要 = 发票上印的项目名）。**不按科目合并** —— 合并之后凭证上看不见
    这张发票买了哪几样东西，摘要里也没有项目名。

    **进项税额不单列。** 用户是小微企业，不做进项抵扣，所以发票上的税额没有
    对应的资产 —— 按用户约定整笔并入**第一条明细行**，即价税合计直接进成本费用。

    **摘要就是发票上印的项目名，不自动加「（含税）」**（用户口径：2026-10-24）。
    摘要要回答的是「这笔钱买了什么」，往里塞系统自己加的标记，核对发票时
    反而对不上 —— 发票上印的项目名没有这几个字。税额并到了哪一行，从明细表的
    「税额」列和贷方价税合计看得出来。

    三条容易写错的：

    1. 「第一条」是**第一条非零明细行** —— 它按发票明细的行序排，与科目无关。
       合并过科目时第一条的科目可能重复出现，税额就会落错行。
    2. 税额只加一次：只有第 0 项加，后面各项都不加。
    3. 净额抵成 0 的行不进分录（``_net_items``）。所以「第一条」得在剔掉
       净零行**之后**数 —— 否则税额会落在一个根本不会成行的 0 元行上，
       那张票的借方就永远少一笔，凭证直接不成立。

    借贷恒等：借方合计 = Σ明细 + 税额 = 价税合计 = 贷方，全程 Decimal 不经过
    float，不会出现差一分。
    """
    entries: list[dict[str, Any]] = []
    for position, item in enumerate(_net_items(items)):
        # 税额只加在第一条**非零**明细行上（见上面的第 3 条）。
        takes_tax = bool(tax) and position == 0
        amount = item["amount"] + tax if takes_tax else item["amount"]
        entries.append({
            "subject_id": item["subject_id"],
            "direction": "DEBIT",
            "amount": _decimal_string(amount),
            # 摘要原样用发票上的项目名 —— 不追加「（含税）」之类系统标记。
            "summary": item["summary"],
        })
    entries.append({
        "subject_id": settlement_subject_id,
        "direction": "CREDIT",
        "amount": _decimal_string(total),
        "summary": summary,
    })
    return entries


def _output_entries(
    items: list[dict[str, Any]],
    tax: Decimal,
    tax_subject_id: int,
    settlement_subject_id: int,
    total: Decimal,
    summary: str,
) -> list[dict[str, Any]]:
    """销项发票的分录：结算借记价税合计，**每个项目一行贷方**，税额单列。

    销项税额**照旧单列** —— 那是向对方收的钱，要交出去，和进项不是一回事，
    不能跟着一起并进收入。

    明细行的摘要与进项同口径：**发票上印的项目名**，这样一张凭证的贷方
    逐行对得上发票上的每一项。
    """
    entries: list[dict[str, Any]] = [{
        "subject_id": settlement_subject_id,
        "direction": "DEBIT",
        "amount": _decimal_string(total),
        "summary": summary,
    }]
    # 净额抵成 0 的明细行不成行（``_net_items``）—— 0 金额的分录不让存。
    credited_items = _net_items(items)
    for item in credited_items:
        entries.append({
            "subject_id": item["subject_id"],
            "direction": "CREDIT",
            "amount": _decimal_string(item["amount"]),
            "summary": item["summary"],
        })
    if tax:
        # 销项税额也是贷方分录，摘要沿用这张发票的项目名，不重复写发票号。
        # 多项目税额是一笔汇总，按出现顺序列出不重复的项目名。
        tax_summary = "、".join(dict.fromkeys(
            str(item.get("summary") or "").strip()
            for item in credited_items
            if str(item.get("summary") or "").strip()
        )) or summary
        entries.append({
            "subject_id": tax_subject_id,
            "direction": "CREDIT",
            "amount": _decimal_string(tax),
            "summary": tax_summary,
        })
    return entries


def serialize_record(record: InvoiceRecord, subjects: dict[int, Subject] | None = None) -> dict[str, Any]:
    payload = _payload(record)
    meta = object_of(payload.get("meta"))
    lines = objects_of(payload.get("lines"), keep_index=True)
    resolution = object_of(payload.get("resolution"))
    subjects = subjects or {}
    entries = []
    for entry in objects_of(resolution.get("entries")):
        subject = subject_for_id(subjects, entry.get("subject_id"))
        entries.append({**entry, "subject_code": subject.code if subject else "", "subject_name": subject.name if subject else ""})
    # 逐项的科目也要带上编码和名称：界面上「入账科目」那一列显示的是
    # **最终记到哪个科目**，已入账的发票不再能改，只能显示结果。
    line_resolution = []
    for item in objects_of(resolution.get("line_resolution"), keep_index=True):
        subject = subject_for_id(subjects, item.get("subject_id"))
        line_resolution.append({**item, "subject_code": subject.code if subject else "", "subject_name": subject.name if subject else ""})
    resolved = {**resolution, "entries": entries}
    if "line_resolution" in resolution:
        resolved["line_resolution"] = line_resolution
    return {
        "id": record.id,
        "page_index": record.page_index,
        # 这张发票跨了几页（分页票合成后 >1）。界面上的「页码」列据此显示
        # 成「1-3」—— 只给起始页的话，用户会以为第 2、3 页没被读进来。
        "page_span": page_span_of(payload),
        "source_file": _text(payload.get("source_file")),
        "invoice_no": record.invoice_no or _text(meta.get("invoice_no")),
        "issue_date": record.issue_date.isoformat() if record.issue_date else _text(meta.get("issue_date")),
        "invoice_type": record.invoice_type,
        "status": record.status,
        "parse_warning": record.parse_warning,
        "errors": text_list_of(record.errors),
        "meta": meta,
        "lines": lines,
        "resolution": resolved,
        "voucher_id": record.voucher_id,
        # 「可能重复记账」的提示。**默认没有** —— 有没有要看账上同月有没有
        # 同额分录，那要查库，由 :func:`serialize_records` 填。
        "duplicate_warning": None,
    }


def duplicate_warnings(db: Session, batch: InvoiceBatch,
                       records: list[InvoiceRecord]) -> dict[str, dict[str, Any]]:
    """每张发票的「可能重复记账」提示（按记录 id 索引）。

    **口径见** :mod:`app.invoice.duplicates` 的模块说明：同月、同额、同向、
    同结算科目。**只提示，不拦** —— 发票号码才是这张票的唯一身份，金额
    相同不代表是同一笔（2026-10-22 的教训：管理费每月同额，两张票不是
    重复）。

    **已经生成过凭证的不提示**：它已经在账上了，再说「可能重复」是废话。
    """
    wanted = [record for record in records if not record.voucher_id]
    if not wanted:
        return {}
    # 期间按**入账日期**算：凭证记在哪个月，就该在那个月的账上找同一笔。
    # 入账时间默认就是开票日期，所以默认口径与过去完全一样。
    ords = duplicates.period_ords(db, batch.book_id,
                                  [_book_date(record) for record in wanted])
    probes: list[tuple[InvoiceRecord, duplicates.Probe]] = []
    for record in wanted:
        resolution = _resolution(record)
        total = _money(resolution.get("total"))
        if total <= 0:
            continue
        direction = duplicates.settlement_direction(record.invoice_type)
        if not direction:
            continue
        subject_id = _settlement_subject_id(resolution, direction, total)
        if subject_id is None:
            continue
        when = _book_date(record)
        if when is None:
            continue
        period_ord = ords.get((when.year, when.month))
        if period_ord is None:
            # 那天不在本账套的会计期间里 —— 这张票本来就入不了账，
            # 不该由这里报「可能重复」。
            continue
        probes.append((record, duplicates.Probe(
            period_ord=period_ord, direction=direction,
            amount=total, subject_id=subject_id)))
    if not probes:
        return {}
    # **本批次自己生成的凭证不算**：同一批里两张金额相同的发票是两张票，
    # 拿自己刚生成的凭证去提示自己是噪声。
    own_vouchers = {record.voucher_id for record in records if record.voucher_id}
    hits = duplicates.find_matches(db, batch.book_id,
                                   [probe for _, probe in probes], own_vouchers)
    warnings: dict[str, dict[str, Any]] = {}
    for record, probe in probes:
        matched = hits.get(probe.key) or []
        if not matched:
            continue
        warnings[record.id] = {
            "period": period_label(when.year, when.month),
            "amount": _decimal_string(probe.amount),
            "direction": probe.direction,
            "matches": matched,
        }
    return warnings


def _settlement_subject_id(resolution: dict[str, Any], direction: str,
                            total: Decimal) -> int | None:
    """这张发票将来那条**结算分录**用的科目 id。

    就是那条「结算方向 + 金额等于价税合计」的分录（进项的贷方结算行、
    销项的借方结算行）。判重要跟**将来真正写进账里的那一条**对齐 ——
    对不上号，比出来的就是另一笔。
    """
    for entry in objects_of(object_of(resolution).get("entries")):
        if entry.get("direction") != direction:
            continue
        if _money(entry.get("amount")) != total:
            continue
        subject_id = entry.get("subject_id")
        subject_id = _dirty_subject_id(subject_id)
        if subject_id is None:
            continue
        return subject_id
    return None


def serialize_records(db: Session, batch: InvoiceBatch, records: list[InvoiceRecord],
                       subjects: dict[int, Subject] | None = None) -> list[dict[str, Any]]:
    """序列化一批记录，并带上「可能重复记账」的提示。

    **为什么提示在这里算，而不是预览时算完存进 payload。**

    账上的分录是**会变的** —— 用户在导入这批票之后又手工记了一笔账，
    预览时算出来的提示就过期了。而提示过期比没有提示更糟：用户看着
    「可能重复记账」以为已经确认过其实没有。去查一次账（两次查询，与
    发票张数无关）换来的是**每次打开都是当下那一刻的账**。
    """
    rows = [serialize_record(record, subjects) for record in records]
    voucher_ids = {row["voucher_id"] for row in rows if row.get("voucher_id")}
    vouchers: dict[int, Voucher] = {}
    if voucher_ids:
        vouchers = {
            voucher.id: voucher
            for voucher in db.scalars(
                select(Voucher).where(Voucher.id.in_(voucher_ids))
            ).all()
        }
    for row in rows:
        voucher = vouchers.get(row.get("voucher_id"))
        row["voucher_no"] = voucher.voucher_no if voucher else ""
        row["voucher_source"] = voucher.source if voucher else ""
    warnings = duplicate_warnings(db, batch, records)
    for row in rows:
        row["duplicate_warning"] = warnings.get(row["id"])
    return rows


def is_pdf(name: str) -> bool:
    return str(name or "").lower().endswith(".pdf")


def skip_note(skipped: list[str]) -> str:
    """被忽略的非 PDF 要留下名字，不能无声消失。"""
    if not skipped:
        return ""
    head = "、".join(skipped[:5])
    more = f" 等 {len(skipped)} 个" if len(skipped) > 5 else ""
    return f"已忽略 {len(skipped)} 个非 PDF 文件：{head}{more}"


def batch_label(names: list[str]) -> str:
    """批次标题：一份就写原名，多份写成「首个文件名 等 N 个文件」。

    历史列表与确认页都用它当标题，所以要短、要能认出是哪批。全量文件名
    只在提醒里出现（几十个名字铺满一列反而认不出哪批）。
    """
    if len(names) == 1:
        return names[0]
    return f"{names[0]} 等 {len(names)} 个文件"


def _page_sources(names: list[str], relatives: list[str]) -> list[tuple[str, int, int]]:
    """算出每个源文件在合并后 PDF 里的页码区间 ``(文件名, 起页, 止页)``。

    合并之后原件字节流已经不按文件分开了，但「这张发票来自哪个文件」在核对
    时必须能说出来（哪个文件有问题、重传哪一份）。所以合并前先把每份的页数
    读出来，按选择顺序累加成区间。

    **只要名字**：页数是从磁盘上那份文件读出来的（``storage.path_for``），
    字节流本身在这里没有用处 —— 所以这一层只接名字，不接字节。
    """
    spans: list[tuple[str, int, int]] = []
    cursor = 0
    for name, relative in zip(names, relatives):
        count = page_count(str(storage.path_for(relative)))
        spans.append((name, cursor, cursor + count))
        cursor += count
    return spans


def _source_of_page(spans: list[tuple[str, int, int]], page_index: int) -> str:
    for name, start, end in spans:
        if start <= page_index < end:
            return name
    return spans[-1][0] if spans else ""


def _duplicate_detail(spans: list[tuple[str, int, int]], pages: list[int],
                      numbers: list[str], wanted: list[str]) -> str:
    """重复发票说明里带上「号码（来自哪几个文件）」。

    批量上传时重复可能跨文件，只给号码的话用户要在几十个文件里自己找是哪
    两张。点名的是**刚传上来的**这份清单里的文件 —— 用户手里只有这批。
    """
    detail = []
    for number in wanted:
        sources = {_source_of_page(spans, index) for index, no in zip(pages, numbers) if no == number}
        detail.append(f"{number}（{'、'.join(sorted(sources))}）")
    return "、".join(detail)


def _dedupe_note(spans: list[tuple[str, int, int]], pages: list[int],
                 numbers: list[str], skipped: list[tuple[int, str]]) -> str:
    """把这次自动跳过的重复发票说清楚，而不是悄悄少几张。"""
    if not skipped:
        return ""
    wanted = sorted({number for _, number in skipped if number})
    detail = _duplicate_detail(spans, pages, numbers, wanted)
    note = f"已自动去重 {len(skipped)} 张重复发票"
    return f"{note}：{detail}" if detail else note


def _existing_invoice_numbers(db: Session, book_id: int, numbers: set[str]) -> set[str]:
    """这个账套里已经存在的发票号码（已作废的批次不算）。

    只认「还会变成凭证」的那些：待确认的（PENDING）和已确认的（COMMITTED）
    都算已有，已**作废**的批次不算 —— 用户点「作废批次」的意思就是
    「这批不要」，转头上传同一份 PDF 不该继续被当成重复。
    上传导入时命中这些号码只会跳过对应发票，不再阻塞整批；commit_batch 仍会
    在确认时再看一次已入账号码，防止并发下重复生成凭证。
    """
    if not numbers:
        return set()
    return {
        number for number in db.scalars(
            select(InvoiceRecord.invoice_no)
            .join(InvoiceBatch, InvoiceBatch.id == InvoiceRecord.batch_id)
            .where(
                InvoiceRecord.book_id == book_id,
                InvoiceRecord.invoice_no.in_(numbers),
                InvoiceBatch.status != "DISCARDED",
            )
        ).all() if number
    }


def create_batch(db: Session, book_id: int, user: SysUser, files: list[tuple[str, bytes]]) -> InvoiceBatch:
    """一次上传 1..N 个文件，落成一个批次；非 PDF 在这里被忽略。

    **字节入口**（既有契约，测试与内部调用走这里）。
    字节先落成临时源文件，再走 :func:`_create_batch` —— **同一份实现**，
    不写第二遍，免得两条路漂移。

    想让内存里不放大头，走 :func:`create_batch_from_staged`；HTTP 上传再往前
    一步，走 :func:`stage_batch_from_staged` + :func:`process_batch` 异步解析。
    """
    staged: list[tuple[str, str]] = []
    skipped: list[str] = []
    for name, data in files:
        if is_pdf(name):
            staged.append((name, storage.stage_temp_bytes(data)))
        else:
            skipped.append(name)
    return _create_batch(db, book_id, user, staged, skipped)


def create_batch_from_staged(db: Session, book_id: int, user: SysUser,
                             staged: list[tuple[str, str]],
                             skipped: list[str]) -> InvoiceBatch:
    """**已落盘**的源文件入口：``staged`` 是 ``(用户文件名, 临时相对路径)``。

    这是同步内部入口；HTTP 上传走 :func:`stage_batch_from_staged` + 后台解析。
    """
    return _create_batch(db, book_id, user, staged, skipped)


def stage_batch_from_staged(db: Session, book_id: int, user: SysUser,
                            staged: list[tuple[str, str]],
                            skipped: list[str]
                            ) -> InvoiceBatch:
    """登记这批上传，返回待后台解析的批次。

    这一步故意**不合并也不解析**：上传请求只做落盘与建行，响应发出后，
    合并、文字提取 / OCR、字段解析都在后台任务里跑（用户 2026-11-03：
    「合并也挪进后台任务，彻底消除上传后的被迫等待时间」）。
    """
    batch = _stage_batch(db, book_id, user, staged, skipped)
    try:
        db.commit()
    except Exception:
        db.rollback()
        if batch.file_path:
            storage.delete(batch.file_path)
        storage.discard_sources(batch.id)
        raise
    db.refresh(batch)
    return batch


def _create_batch(db: Session, book_id: int, user: SysUser,
                  staged: list[tuple[str, str]], skipped: list[str]) -> InvoiceBatch:
    """同步建批次：保存原件后在**当前事务**里立即解析。

    保留这条入口是为了内部调用与既有测试；HTTP 上传不再走它，否则用户仍要
    等整批解析完才能拿到响应。
    """
    batch = _stage_batch(db, book_id, user, staged, skipped)
    spans: list[tuple[str, int, int]] = []
    saved_path = ""
    try:
        spans = _ensure_merged(db, batch)
        saved_path = batch.file_path
        _parse_staged(db, batch, spans)
        db.commit()
    except Exception:
        db.rollback()
        if saved_path:
            storage.delete(saved_path)
        raise
    db.refresh(batch)
    return batch


def _stage_batch(db: Session, book_id: int, user: SysUser,
                 staged: list[tuple[str, str]], skipped: list[str]
                 ) -> InvoiceBatch:
    """把已落盘源文件登记成批次；**不在这里合并**，不解析，不提交。

    单份：原文件原样落盘（改名不改内容），没有可合并的。
    多份：每份改成 ``batch_{id}_srcN.pdf``，并把「原文件名 ↔ 暂存文件」
    写进一份小清单 —— 后台任务照单合并、算页码来源、合并完删清单。
    """
    names = [name for name, _ in staged]
    if not staged:
        detail = f"，本次 {len(skipped)} 个文件都不是 PDF：{'、'.join(skipped[:5])}" if skipped else ""
        raise ValueError(f"没有可解析的 PDF 文件{detail}")
    message = skip_note(skipped)
    filename = batch_label(names)
    batch = InvoiceBatch(book_id=book_id, filename=filename, created_by=user.username,
                         status="PARSING", message=message)
    db.add(batch)
    staged_paths: list[str] = []
    temps = [relative for _, relative in staged]
    try:
        db.flush()
        if len(staged) == 1:
            # 单份：原文件原样落盘，**不重写**（改名不改内容）。
            batch.file_path = storage.promote(temps[0], f"batch_{batch.id}.pdf")
        else:
            staged_paths = [
                storage.promote(temp, f"batch_{batch.id}_src{index}.pdf")
                for index, temp in enumerate(temps, start=1)
            ]
            storage.write_sources(batch.id, list(zip(names, staged_paths)))
        db.flush()
        return batch
    except Exception:
        for relative in staged_paths:
            storage.delete(relative)
        # promote 改的是名字不是复制：源文件列表也清一遍，避免半路失败留下暂存件。
        for relative in temps:
            storage.delete(relative)
        # 单份那一份已经被改名成 batch_N.pdf（上面那句 delete 删的是旧名，删不到它）。
        if batch.file_path:
            storage.delete(batch.file_path)
        storage.discard_sources(batch.id)
        db.rollback()
        raise


def _ensure_merged(db: Session, batch: InvoiceBatch) -> list[tuple[str, int, int]]:
    """把批次原件准备好，返回页码来源（每个源文件在合并后各占哪几页）。

    单份文件在登记时就已就位；多份文件到这里才合并 —— 合并是**上传请求
    返回之后**才发生的事，用户不必站在那儿等。
    """
    if batch.file_path:
        return _page_sources([batch.filename], [batch.file_path])
    sources = storage.read_sources(batch.id)
    if not sources:
        raise ValueError("这批上传的源文件不在了，无法合并，请重新上传")
    saved = ""
    try:
        # 先合并再数页：坏文件在 merge_pdfs 里会变成一句点名的人话，
        # 而数页抛的是 pdfium 的原始异常（用户看不懂，也不知道是哪个文件）。
        saved = storage.merge_pdfs([(relative, name) for name, relative in sources], batch.id)
        spans = _page_sources([name for name, _ in sources],
                              [relative for _, relative in sources])
        batch.file_path = saved
        db.flush()
        return spans
    except Exception:
        # 合并成功后若算页码或 flush 失败，调用方还不知道这个路径，
        # 必须在这里删掉，否则会在磁盘上留下没有引用的合并件。
        if saved:
            storage.delete(saved)
        raise
    finally:
        # 合成功合失败都不留源文件：失败时这一批已经没法解析了。
        storage.discard_sources(batch.id)


def _parse_staged(db: Session, batch: InvoiceBatch,
                  spans: list[tuple[str, int, int]]) -> None:
    """解析批次原件并把发票记录放进**当前事务**，不提交。"""
    if not batch.file_path:
        raise ValueError("这个批次没有留下原始文件，无法解析")
    pdf_path = storage.path_for(batch.file_path)
    if not pdf_path.exists():
        raise ValueError("这个批次的原始文件已经不在了，无法解析")

    book_id = batch.book_id
    # 凭据从系统配置解析（库里优先、.env 兜底），解析层只负责执行。
    ocr = ocr_config(db)
    invoices, ocr_used = parse_pdf_with_fallback(str(pdf_path), ocr)
    if not invoices:
        # 全空白 PDF / 全是无文字页：不能静默产出一个 0 条记录的「成功」批次。
        raise ValueError("PDF 未解析出任何发票：页面为空或没有可识别的内容")
    config = get_config(db, book_id)
    # 账套自己的单位名 —— 税号认不出本方时，用它认「这是我方的票」
    # （见 :func:`_detect_invoice_type`）。
    own_names = _own_names(db, book_id)
    rules = db.scalars(select(InvoiceRule).where(
        InvoiceRule.book_id == book_id, InvoiceRule.active.is_(True))).all()

    invoice_numbers = [
        _text((invoice_dict(invoice).get("meta") or {}).get("invoice_no"))
        for invoice in invoices
    ]
    page_of_invoice = [invoice.page_index for invoice in invoices]
    # 一次查完本账套已存在的号码。这是无锁的先读后写：并发上传可能同时
    # 通过这里，所以下面逐条写入时仍用 SAVEPOINT 接住唯一约束。
    existing_numbers = _existing_invoice_numbers(
        db, book_id, {number for number in invoice_numbers if number})
    seen_numbers: set[str] = set()
    skipped_duplicates: list[tuple[int, str]] = []
    records: list[InvoiceRecord] = []
    for invoice, invoice_no in zip(invoices, invoice_numbers):
        # 同一份 PDF 可能有多张发票，也可能把同一张票印了两遍；已经存在或
        # 本次已经留下过同号记录的，只跳过这一张，后面的新票继续导入。
        if invoice_no and (invoice_no in existing_numbers or invoice_no in seen_numbers):
            skipped_duplicates.append((invoice.page_index, invoice_no))
            continue
        if invoice_no:
            seen_numbers.add(invoice_no)
        payload = {**invoice_dict(invoice),
                   "source_file": _source_of_page(spans, invoice.page_index)}
        meta = payload.get("meta") or {}
        record = InvoiceRecord(
            batch_id=batch.id,
            book_id=book_id,
            page_index=invoice.page_index,
            invoice_no=invoice_no or None,
            issue_date=_date(meta.get("issue_date")),
            invoice_type=_type_from_taxpayer(meta, config.get("taxpayer_id", ""), own_names),
            parse_warning=payload.get("parse_warning", ""),
            payload=payload,
        )
        try:
            # ``add`` 必须放进 SAVEPOINT：否则并发撞号时整个事务会先被
            # PostgreSQL 标成失败，后面那些不重复的发票也就落不进去了。
            with db.begin_nested():
                db.add(record)
                db.flush()
        except IntegrityError as exc:
            if constraint_name(exc) != INVOICE_NO_UNIQUE_CONSTRAINT:
                raise
            # 保存点回滚后，失败对象不应留在 session 里；清掉它再继续。
            if record in db:
                db.expunge(record)
            skipped_duplicates.append((invoice.page_index, invoice_no))
            continue
        records.append(record)

    dedupe_note = _dedupe_note(
        spans, page_of_invoice, invoice_numbers, skipped_duplicates)
    if dedupe_note:
        batch.message = "；".join(
            part for part in (batch.message, dedupe_note) if part)

    # ``total`` 只数本批实际留下的记录：重复项没有 InvoiceRecord，不能让它
    # 既不计入任何状态又出现在总数里。全部重复时这里就是 0，批次仍可正常
    # 打开/作废，不会变成「解析失败」。
    batch.total = len(records)
    batch.ocr_used = ocr_used
    # 解析只写暂存记录；预览完成后再把批次交还给用户确认。
    batch.status = "PENDING"


def _mark_batch_failed(db: Session, batch_id: int, message: str) -> None:
    """把仍处于解析中的批次标成失败，并清掉不可能再用的原件。"""
    batch = db.get(InvoiceBatch, batch_id)
    if batch is None or batch.status != "PARSING":
        return
    saved_path = batch.file_path
    batch.status = "FAILED"
    batch.file_path = ""
    batch.message = message
    db.commit()
    if saved_path:
        try:
            storage.delete(saved_path)
        except OSError:
            pass
    # 还没合并完的源文件（合并本身就失败的那一种）：一并清掉，别占着磁盘。
    storage.discard_sources(batch_id)


def process_batch(batch_id: int) -> None:
    """后台合并并解析一个已保存批次；HTTP 响应早已发出，不占用请求等待。"""
    from app.core.db import SessionLocal, engine

    # 锁必须钉在一条**独占借出**的连接上。业务 Session 会 commit / 换事务，
    # 不能拿它持有会话级 advisory lock。
    with engine.connect() as lock_conn:
        if not _try_parse_lock(lock_conn, batch_id):
            return
        try:
            with SessionLocal() as db:
                batch = db.get(InvoiceBatch, batch_id)
                if batch is None or batch.status != "PARSING":
                    return
                book_id = batch.book_id
                spans: list[tuple[str, int, int]] = []
                try:
                    spans = _ensure_merged(db, batch)
                    # 合并结果**先落库**：解析失败时 _mark_batch_failed 要靠
                    # 这一行找到并删掉合并出来的原件。
                    db.commit()
                    db.refresh(batch)
                    _parse_staged(db, batch, spans)
                    # 在同一个事务里先算好预览，再提交。用户轮询到 PENDING 时，
                    # 拿到的已经是可确认的结果，而不是还要再等一次预览。
                    # 预览入口要拿批次行锁并刷新数据库里的权威状态；本事务刚
                    # 解析出的状态和记录必须先 flush，否则刷新会把它们读回
                    # 旧的 PARSING。
                    db.flush()
                    preview_batch(db, batch)
                except (ValueError, RuntimeError) as exc:
                    db.rollback()
                    logger.warning("发票批次后台解析失败 batch=%s: %s", batch_id, exc)
                    _mark_batch_failed(db, batch_id, f"解析失败：{exc}")
                except Exception:
                    db.rollback()
                    logger.exception("发票批次后台解析异常 batch=%s", batch_id)
                    _mark_batch_failed(db, batch_id, "解析失败：后台任务异常，请重新上传")
        finally:
            try:
                _release_parse_lock(lock_conn, batch_id)
                lock_conn.commit()
            except Exception:
                logger.exception("释放发票解析锁失败 batch=%s", batch_id)


def fail_interrupted_parses() -> None:
    """启动时收尾上一个进程留下的「解析中」批次。

    后台任务只在当前进程内有意义；进程重启时它已经丢了。把状态标成失败
    并清掉原件，用户能看见真实结果，也不会永远卡在「解析中」。
    """
    from app.core.db import SessionLocal, engine

    with SessionLocal() as db, engine.connect() as lock_conn:
        rows = db.scalars(select(InvoiceBatch).where(
            InvoiceBatch.status == "PARSING")).all()
        if not rows:
            return
        locked = []
        paths = []
        for row in rows:
            # 另一个 worker 正握着锁：它还在解析，不能碰。
            if not _try_parse_lock(lock_conn, row.id):
                continue
            locked.append(row.id)
            paths.append(row.file_path)
            row.status = "FAILED"
            row.file_path = ""
            row.message = "解析被服务重启中断，请重新上传"
        try:
            db.commit()
        finally:
            for batch_id in locked:
                _release_parse_lock(lock_conn, batch_id)
            lock_conn.commit()
        for path in paths:
            if not path:
                continue
            try:
                storage.delete(path)
            except OSError:
                pass
        for batch_id in locked:
            # 中断在「合并还没做完」的批次：源文件与清单也得清掉。
            storage.discard_sources(batch_id)
        if locked:
            logger.warning("已收尾 %s 个中断的发票解析批次", len(locked))


def batch_sources(db: Session, batch_id: int) -> list[str]:
    """这一批是**几个来源文件**拼起来的。

    界面上「来源文件」那一列只在**多于一个来源文件**时才摆出来
    （一个文件时那列是废话）。而那一列摆不摆得出来，看的是这份名单 ——
    所以凡是返回批次详情的地方都得带上它。

    以前只有预览接口（``_preview_payload``）带了，批次详情接口
    （``GET /batches/{id}``）没带：于是用户打开批次页时那一列是空的，
    得点一次「重新计算预览」才看见 —— 像是这列数据要算出来才有，
    其实它一直都在库里。
    """
    rows = db.scalars(
        select(InvoiceRecord.payload).where(InvoiceRecord.batch_id == batch_id)
    ).all()
    return sorted({_text(object_of(row).get("source_file")) for row in rows} - {""})


def _lock_batch(db: Session, batch_id: int) -> InvoiceBatch:
    batch = db.scalar(
        select(InvoiceBatch)
        .where(InvoiceBatch.id == batch_id)
        .with_for_update()
        .execution_options(populate_existing=True)
        .options(selectinload(InvoiceBatch.invoices))
    )
    if batch is None:
        raise ValueError("发票批次不存在")
    return batch


def _lock_batch_record(
    db: Session, batch: InvoiceBatch, record: InvoiceRecord,
) -> tuple[InvoiceBatch, InvoiceRecord]:
    batch = _lock_batch(db, batch.id)
    current = next((item for item in batch.invoices if item.id == record.id), None)
    if current is None:
        raise ValueError("这张发票不在这个批次里")
    return batch, current


def preview_batch(db: Session, batch: InvoiceBatch, overrides: dict[str, dict] | None = None) -> dict[str, Any]:
    # **已生成过的批次也允许重新预览。**
    #
    # 现实里很常见：20 张发票，先确认了 10 张，剩下 10 张当时点的是「忽略」。
    # 第二天发现那 10 张其实要入账 —— 得能把它们取消忽略、重新预览、然后
    # 补一张凭证出来。以前这里直接拒掉（"该批次已是 COMMITTED 状态"），
    # 用户就只能把整批重新传一遍，而重传会被查重拦下（号码已经入过账）。
    #
    # 安全性靠的是 ``_build_preview`` 里那条规矩：**已入账的记录不重算**，
    # 所以重新预览不会把它们变回「可生成」，也就不会生成第二张凭证。
    batch = _lock_batch(db, batch.id)
    if batch.status not in ("PENDING", "REJECTED", "COMMITTED"):
        raise ValueError(f"该批次已是「{batch.status}」状态，不能重新预览")
    config = get_config(db, batch.book_id)
    rules = db.scalars(select(InvoiceRule).where(InvoiceRule.book_id == batch.book_id, InvoiceRule.active.is_(True))).all()
    _, ready, errors = _build_preview(db, batch, rules, config, overrides or {})
    db.commit()
    return _preview_payload(db, batch, ready=ready, errors=errors)


def _preview_payload(
    db: Session,
    batch: InvoiceBatch,
    ready: int | None = None,
    errors: int | None = None,
) -> dict[str, Any]:
    """预览/忽略接口的返回体。

    ``ready``/``errors`` 是**这一轮重算**数出来的张数；不给就按落库的
    状态现算（``status_counts``）。整批重算时两者是一回事，只重算一张
    时只有现算才对 —— 那时 ``_build_preview`` 的计数器只覆盖那一张。
    """
    records = db.scalars(select(InvoiceRecord).where(InvoiceRecord.batch_id == batch.id).order_by(InvoiceRecord.page_index)).all()
    sources = batch_sources(db, batch.id)
    subjects = subjects_by_id(db, batch.book_id, records)
    counts = status_counts(db, [batch.id]).get(batch.id, {})
    return {
        # 键是 ``id``，和 batch_summary / GET /batches/{id} 一致。
        #
        # 原来这里叫 ``batch_id``，前端拿到上传结果后却按 ``batch.id`` 去
        # commit/recalculate/discard —— 于是「上传完直接点确认生成」必然
        # POST /batches/undefined，422。上传是主路径，这条路却从来没通过。
        "id": batch.id,
        "filename": batch.filename,
        "status": batch.status,
        "message": batch.message,
        "total": batch.total,
        "ready_count": counts.get("READY", 0) if ready is None else ready,
        "error_count": counts.get("REJECTED", 0) if errors is None else errors,
        "ignored_count": counts.get("IGNORED", 0),
        # 已入账的张数。补生成（取消忽略后再确认）之后，界面要能说清
        # 「这一批一共生成了多少张」，而不是让人拿两轮的数字自己加。
        "committed_count": batch.committed_count or 0,
        "ocr_used": batch.ocr_used,
        "sources": sources,
        # 带上「可能重复记账」的提示：这张发票的金额在同月账上是不是已经
        # 有对应的分录（见 ``serialize_records``）。
        "invoices": serialize_records(db, batch, records, subjects),
    }


def set_record_ignored(
    db: Session,
    batch: InvoiceBatch,
    record: InvoiceRecord,
    ignored: bool,
    overrides: dict[str, dict] | None = None,
) -> dict[str, Any]:
    """点名忽略（或取消忽略）一张发票，**立刻落库**。

    为什么不能只在前端记一个本地标记：那样「状态」那一列永远停在
    「可生成」/「有问题」，用户得再点一次「重新计算预览」才看得出改动。
    而忽略是**用户已经做好的决定** —— 合并件里的封面页、装订页、重复
    扫描页，一眼就知道不是发票。不该逼着人再点一次才能看到结果。

    只重算**这一张**（``_build_preview(only_ids=...)``）：别的记录上还没
    点「重新计算预览」的改动不跟着落库。点一下忽略封面页，不该顺手把
    用户还没确认的科目改动一起存了。

    取消忽略时这一张要**重新算一遍**：它从「已忽略」回到正常的科目解析
    与金额校验，该报的问题要重新报出来（当年没配置的结算科目、缺发票号
    这些，得让人重新处理，而不是无声地变成「可生成」）。
    """
    batch, record = _lock_batch_record(db, batch, record)
    if record.status == "COMMITTED":
        raise ValueError("已生成凭证的发票不能忽略")
    if batch.status not in ("PENDING", "REJECTED", "COMMITTED"):
        raise ValueError(f"该批次已是「{batch.status}」状态，不能改忽略状态")
    # 这一张自己的覆盖项：取消忽略时要把它一起重算，用户在这张上改过
    # 的发票类型和科目要跟着生效。别的记录的覆盖项不参与。
    row_override = {**((overrides or {}).get(str(record.id)) or {})}
    row_override["ignored"] = bool(ignored)
    _repreview_record(db, batch, record, {str(record.id): row_override})
    db.commit()
    return _preview_payload(db, batch)


def _locked_record_for_link(
    db: Session, book_id: int, record_id: int,
) -> tuple[InvoiceBatch, InvoiceRecord]:
    """按「批次锁 → 记录」的固定顺序取记录，供手工关联/取消关联使用。"""
    record = db.get(InvoiceRecord, record_id)
    if record is None or record.book_id != book_id:
        raise LinkTargetNotFound("发票记录不存在")
    batch = _lock_batch(db, record.batch_id)
    current = next((item for item in batch.invoices if item.id == record.id), None)
    if current is None:
        raise LinkTargetNotFound("这张发票不在这个批次里")
    return batch, current


def _sync_batch_committed(db: Session, batch: InvoiceBatch) -> None:
    """关联/取消关联后重算批次的已入账张数与状态。"""
    db.flush()
    committed = db.scalar(
        select(func.count(InvoiceRecord.id)).where(
            InvoiceRecord.batch_id == batch.id,
            InvoiceRecord.status == "COMMITTED",
            InvoiceRecord.voucher_id.is_not(None),
        )
    ) or 0
    batch.committed_count = committed
    if committed and batch.status in ("PENDING", "REJECTED"):
        batch.status = "COMMITTED"
    elif not committed and batch.status == "COMMITTED":
        batch.status = "PENDING"


def link_record_to_voucher(
    db: Session,
    book_id: int,
    record_id: int,
    voucher_id: int,
    user: SysUser,
) -> dict[str, Any]:
    """把一张未入账的发票关联到**已存在**的凭证上。

    实际入账时可能先手工录了凭证、后补传发票；这张发票不该再生成一张
    重复凭证，而应把已有凭证作为它的入账依据。关联后这张记录按
    「已入账」对待（``status=COMMITTED`` 且 ``voucher_id`` 非空），
    与生成凭证走同一条不变式；取消关联或删除凭证时回到「可生成」。
    """
    batch, record = _locked_record_for_link(db, book_id, record_id)
    if batch.status not in ("PENDING", "REJECTED", "COMMITTED"):
        raise ValueError(f"该批次已是「{batch.status}」状态，不能关联凭证")
    if record.status == "IGNORED":
        raise ValueError("这张发票已忽略，请先取消忽略再关联凭证")
    if record.voucher_id is not None:
        raise ValueError("这张发票已关联凭证，请先取消关联后再重新关联")
    voucher = db.scalar(
        select(Voucher)
        .where(Voucher.id == voucher_id, Voucher.book_id == book_id)
        .with_for_update()
    )
    if voucher is None:
        raise LinkTargetNotFound("凭证不存在")
    if voucher.source == "INVOICE":
        raise ValueError("这张凭证由系统按发票生成，不能再关联其他发票")
    if voucher.source == "CARRY_FORWARD":
        raise ValueError("结转损益凭证不能关联发票")
    record.status = "COMMITTED"
    record.voucher_id = voucher.id
    # 预览时可能替这张票认领过对账单流水；它现在走已有凭证入账，
    # 流水不该继续被这张未生成凭证的发票占着。
    from app.bankstatement import matching

    matching.release_claims(db, [record.id])
    _sync_batch_committed(db, batch)
    log(
        db,
        action="LINK_INVOICE_VOUCHER",
        entity="invoice_record",
        entity_id=record.id,
        user=user,
        book_id=book_id,
        detail=f"发票 {record.invoice_no or record.id} 关联到已有凭证 {voucher.voucher_no}",
        after={"voucher_id": voucher.id, "voucher_no": voucher.voucher_no},
    )
    db.commit()
    return {
        "ok": True,
        "record_id": record.id,
        "status": record.status,
        "voucher_id": voucher.id,
        "voucher_no": voucher.voucher_no,
        "voucher_source": voucher.source,
    }


def unlink_record_from_voucher(
    db: Session,
    book_id: int,
    record_id: int,
    user: SysUser,
) -> dict[str, Any]:
    """取消一张发票与已有凭证的关联，把它放回「可生成」。"""
    batch, record = _locked_record_for_link(db, book_id, record_id)
    if record.voucher_id is None:
        raise ValueError("这张发票没有关联凭证")
    voucher = db.scalar(
        select(Voucher)
        .where(Voucher.id == record.voucher_id, Voucher.book_id == book_id)
        .with_for_update()
    )
    if voucher is not None and voucher.source == "INVOICE":
        raise ValueError(
            "这张凭证由系统按发票生成，不能单独取消关联；"
            "如要撤销，请删除该凭证（发票会自动回到可生成）"
        )
    voucher_no = voucher.voucher_no if voucher else ""
    voucher_id = record.voucher_id
    from app.invoice.release import release_records

    release_records(db, [record], batch_message="发票已取消关联凭证")
    log(
        db,
        action="UNLINK_INVOICE_VOUCHER",
        entity="invoice_record",
        entity_id=record.id,
        user=user,
        book_id=book_id,
        detail=f"发票 {record.invoice_no or record.id} 取消关联凭证 {voucher_no}",
        before={"voucher_id": voucher_id, "voucher_no": voucher_no},
    )
    db.commit()
    return {"ok": True, "record_id": record.id, "status": record.status, "voucher_id": None}


def _repreview_record(db: Session, batch: InvoiceBatch, record: InvoiceRecord,
                      overrides: dict[str, dict]) -> None:
    """重算**这一张**并把结果刷进库（还没提交事务）。

    只重算这一张：别的记录上还没点「重新计算预览」的改动不跟着落库 ——
    点一下「忽略这张」，不该顺手把用户还没确认的科目改动一起存了。
    """
    config = get_config(db, batch.book_id)
    rules = db.scalars(select(InvoiceRule).where(
        InvoiceRule.book_id == batch.book_id, InvoiceRule.active.is_(True))).all()
    _build_preview(db, batch, rules, config, overrides, only_ids={str(record.id)})
    # 先把状态刷进库，再按现算的分布回写批次表上那两列快照 —— 那两列是
    # 预览那一刻的快照，只重算一张时不能拿那一张的张数去覆盖整批。
    db.flush()
    counts = status_counts(db, [batch.id]).get(batch.id, {})
    batch.ready_count = counts.get("READY", 0)
    batch.error_count = counts.get("REJECTED", 0)


def preview_record(db: Session, batch: InvoiceBatch, record: InvoiceRecord,
                   overrides: dict[str, dict] | None = None) -> dict[str, Any]:
    """重算**这一张**发票并立刻落库（改「入账时间」走这条路）。

    为什么要有这条路：改入账时间是用户**已经做好的决定** —— 改完就该按
    新日期生成凭证，不能还等用户再点一次「重新计算预览」。跟「忽略这张」
    同一条道理：立刻落库、只重算这一张。
    """
    batch, record = _lock_batch_record(db, batch, record)
    if record.status == "COMMITTED" and record.voucher_id is not None:
        raise ValueError("已生成凭证的发票不能改入账时间")
    if batch.status not in ("PENDING", "REJECTED", "COMMITTED"):
        raise ValueError(f"该批次已是「{batch.status}」状态，不能改入账时间")
    row_override = dict((overrides or {}).get(str(record.id)) or {})
    _repreview_record(db, batch, record, {str(record.id): row_override})
    db.commit()
    return _preview_payload(db, batch)


def reparse_record(
    db: Session,
    batch: InvoiceBatch,
    record: InvoiceRecord,
    overrides: dict[str, dict] | None = None,
) -> dict[str, Any]:
    """把一张**解析失败的**发票重新解析一次。

    为什么要有这个按钮：解析是在**上传那一刻**跑的，而解析器会认不出一些
    票面写法（PDF 把汉字拆成独立一格、明细表头少一列…）。解析器后来修好了，
    可这批票已经躺在库里了 —— 让用户把整个批次重新传一遍，等于让他白干一遍
    （几百张票重传一次要几分钟，还可能撞上重复上传的拦截）。

    重新解析走的是**原文件**：批次存的那份 PDF 还在（只有「作废批次」才会
    删掉它），于是只重跑那一页的文字提取与解析，别的记录一根汗毛都不动。

    **判重没有被放宽**：重新解析出来的号码照样要跟批次里别的记录、跟账上
    已有的对一遍 —— 撞了就报错，不悄悄写进去。

    重新解析可能把一页认出**多张**发票（比如原来那几页其实是三张票）。
    那就一张一张建出来，而不是只留第一张把另外两张丢掉 —— 丢掉了用户就
    永远不知道自己少了两张票。
    """
    # **已生成过的批次也允许重新解析** —— 与「重新预览」「补生成」同一条口径。
    #
    # 现实里的样子（2026-11-10 线上批次 31）：18 张票先确认了 13 张，另外 5 张
    # 因为解析器认不出那种版式被点了「忽略」。解析器修好之后要救这 5 张，以前
    # 这里拿批次状态一刀切（"该批次已是「COMMITTED」状态"），用户又只能回到
    # 「整批重传」那条路 —— 而重传会被查重拦下（号码已经入过账）。
    #
    # 安全性靠的是**这一张票有没有凭证**，不是批次的状态：重新解析换掉的是
    # 记录本身，凭证不会跟着重算。已经入过账的那张若被静默换掉，账上的旧数字
    # 就再也没人管了 —— 那种要先删凭证（删了它自己回到「可生成」）。
    # 没凭证的那些（可生成 / 已忽略 / 凭证已删）换掉是安全的，换完走
    # 「确认生成」补一张凭证即可。
    incoming_voucher_id = record.voucher_id
    batch, record = _lock_batch_record(db, batch, record)
    if batch.status not in ("PENDING", "REJECTED", "COMMITTED"):
        raise ValueError(f"该批次已是「{batch.status}」状态，不能重新解析")
    if record.voucher_id is not None or incoming_voucher_id is not None:
        raise ValueError("这张发票已经生成过凭证：先在凭证页删掉那张凭证（删掉后它回到「可生成」），再来重新解析")
    if not batch.file_path:
        raise ValueError("这个批次没有留下原始文件，无法重新解析")
    pdf_path = storage.path_for(batch.file_path)
    if not pdf_path.exists():
        raise ValueError("这个批次的原始文件已经不在了，无法重新解析")

    texts = extract_pages_text(str(pdf_path))
    start = max(0, int(record.page_index))
    span = page_span_of(record.payload)
    pages = texts[start:start + span]
    if not pages:
        raise ValueError("原文件里找不到这一页")

    invoices = merge_invoice_pages(
        [parse_page(start + offset, text) for offset, text in enumerate(pages)]
    )
    if not invoices:
        raise ValueError("这一页仍然解析不出发票")

    numbers = [_text((invoice_dict(inv).get("meta") or {}).get("invoice_no")) for inv in invoices]
    wanted = {number for number in numbers if number}
    # 批次里**别的**记录占着的号码
    same_batch = {
        _text(other.invoice_no) for other in batch.invoices
        if other.id != record.id and _text(other.invoice_no)
    }
    # 账上已有的（作废的批次不算，与上传那条路径同一口径）
    existing = _existing_invoice_numbers(db, batch.book_id, wanted)
    own = _text(record.invoice_no)
    clash = sorted((wanted & (same_batch | existing)) - {own})
    if clash:
        raise ValueError("重新解析出来的发票号码与已有的重复：" + "、".join(clash))

    config = get_config(db, batch.book_id)
    # 来源文件沿用旧记录的那一个：重新解析的是**同一页**，它原来是从哪个
    # 文件来的还是哪个文件（批次里的「来源文件」列不能凭空变个名字）。
    source_file = _text(_payload(record).get("source_file"))
    # 人工改过的东西（选过的进项/销项、手工挑过的科目）要**跟着搬到新记录上** ——
    # 重新解析换掉的是记录（新的记录新的 id），用户改过的那张发票还是那张，
    # 不能让他的修改跟着旧记录一起消失。
    overrides = dict(overrides or {})
    # **落库的人工决定也要跟着搬**（审查 F22）：刷新页面后这次请求里没有
    # 它们，只搬请求值的话，用户上次选的进项/销项与逐项科目会静默丢失 ——
    # 销项票按进项记账，借贷方向整体颠倒。落库那份先按「现在还能用的科目」
    # 剔一遍，与预览里的历史处理同一口径。
    saved = _saved_overrides_by_record(db, batch.book_id, [record])
    carried = _override(record, overrides, saved.get(record.id))
    db.delete(record)
    db.flush()
    for invoice, number in zip(invoices, numbers):
        payload = {**invoice_dict(invoice), "source_file": source_file}
        meta = payload.get("meta") or {}
        new_record = InvoiceRecord(
            batch=batch,
            book_id=batch.book_id,
            page_index=invoice.page_index,
            invoice_no=number or None,
            issue_date=_date(meta.get("issue_date")),
            invoice_type=_type_from_taxpayer(meta, config.get("taxpayer_id", ""),
                                             _own_names(db, batch.book_id)),
            parse_warning=payload.get("parse_warning", ""),
            payload=payload,
        )
        db.add(new_record)
        db.flush()
        if carried:
            overrides[str(new_record.id)] = dict(carried)
    # 关系集合要重新读一遍：刚删掉的那条还在 batch.invoices 里挂着，
    # 后面 _build_preview 拿到的就会是**旧的**那一份。
    db.expire(batch, ["invoices"])
    return preview_batch(db, batch, overrides)


_COMMIT_CLAIM_BATCH_SIZE = 500


def _claim_records_for_commit(db: Session, records: list[InvoiceRecord]) -> None:
    """整批认领待生成凭证的发票记录。

    批次行锁已经串行化正常确认路径；这里的条件更新仍是第二道兜底。
    认领与后续凭证生成在同一事务里，任何一张不满足条件都会使整批回滚。
    """
    ids = sorted(record.id for record in records)
    if not ids:
        return
    claimed: set[int] = set()
    for start in range(0, len(ids), _COMMIT_CLAIM_BATCH_SIZE):
        chunk = ids[start:start + _COMMIT_CLAIM_BATCH_SIZE]
        rows = db.scalars(
            update(InvoiceRecord)
            .where(
                InvoiceRecord.id.in_(chunk),
                or_(
                    InvoiceRecord.status == "READY",
                    and_(
                        InvoiceRecord.status == "COMMITTED",
                        InvoiceRecord.voucher_id.is_(None),
                    ),
                ),
            )
            .values(status="COMMITTED", voucher_id=None)
            .returning(InvoiceRecord.id)
            .execution_options(synchronize_session=False)
        ).all()
        claimed.update(int(record_id) for record_id in rows)
    if claimed != set(ids):
        raise BatchConflict("该发票已被其它批次确认，不能重复生成凭证")
    for record in records:
        set_committed_value(record, "status", "COMMITTED")
        set_committed_value(record, "voucher_id", None)


def _link_vouchers_for_commit(
    db: Session,
    links: list[tuple[InvoiceRecord, int]],
) -> None:
    """把本批新凭证 id 批量写回发票记录，避免 ORM 逐行 UPDATE。"""
    if not links:
        return
    ordered = sorted((record.id, int(voucher_id)) for record, voucher_id in links)
    for start in range(0, len(ordered), _COMMIT_CLAIM_BATCH_SIZE):
        chunk = ordered[start:start + _COMMIT_CLAIM_BATCH_SIZE]
        pending = values(
            column("record_id", Integer),
            column("voucher_id", Integer),
            name="links",
        ).data(chunk)
        rows = db.execute(
            update(InvoiceRecord)
            .where(
                InvoiceRecord.id == pending.c.record_id,
                InvoiceRecord.status == "COMMITTED",
            )
            .values(voucher_id=pending.c.voucher_id)
            .returning(InvoiceRecord.id)
            .execution_options(synchronize_session=False)
        ).all()
        if len(rows) != len(chunk):
            raise BatchConflict("发票记录状态已变化，不能写入凭证关联")
    for record, voucher_id in links:
        set_committed_value(record, "voucher_id", int(voucher_id))


def commit_batch(db: Session, batch: InvoiceBatch, user: SysUser) -> dict[str, Any]:
    """把批次里通过校验的发票生成凭证。

    **锁顺序：批次锁 → 记录锁。** 服务入口自己重新锁批次并刷新状态，不能只
    依赖某个路由先替它加锁；直接调用或将来新增入口同样要满足这一不变量。
    锁一直持有到本函数末尾的 ``db.commit()``；失败路径上的 ``db.rollback()``
    会随事务回滚把锁释放掉。

    顺序是**写死的**：先锁批次行，再锁记录行（下面那条条件写 UPDATE 会取到
    记录行的行锁）。将来若有人在别的路径上按**相反**顺序加锁
    （先记录后批次），两个事务各持一把锁、互相等对方 —— 死锁。
    要在这条路上加锁的，请照这个顺序来。

    为什么需要它（审计 P0-1）：原来这里三道检查全是「先读后写」的**无锁读**
    （``batch.status``、``existing`` 判重、``create_voucher`` 取号），两个并发的
    「确认生成」各自读到「还没人提交过」，于是双双建了一套凭证 —— 同一张
    发票的费用/收入被**重复入账**，而批次摘要还少报一张、发票侧只追溯得到
    第 2 张，三处都看不出异常。
    """
    # 这一条读的是**锁内**的状态：后到的那个请求会阻塞到前一个提交完，
    # 锁释放时重新读到 COMMITTED，于是确定性地失败（而不是各建一套）。
    #
    # **COMMITTED 的批次还能再确认一次** —— 那是「补生成」：上一次确认时
    # 有一批发票被点了「忽略」，后来又取消忽略要入账。那些发票还在批次里，
    # 状态是 READY，照样该能生成凭证。
    #
    # 以前这里一律拒掉，用户看到的提示是「该批次已是 COMMITTED 状态，
    # 不能确认」—— 一个也不说错的状态，却把人堵死了：唯一的出路是把
    # 整批重新传一遍，而重传会被查重拦下（号码已经入过账）。
    #
    # 补生成**不会**重复入账：targets 只取 READY 的记录，已经 COMMITTED
    # 的那些压根不在里面（见下面 targets 那一行）。
    batch = _lock_batch(db, batch.id)
    if batch.status not in ("PENDING", "COMMITTED"):
        raise BatchConflict(f"该批次已是「{batch.status}」状态，不能确认")
    records = db.scalars(select(InvoiceRecord).where(InvoiceRecord.batch_id == batch.id).order_by(InvoiceRecord.page_index)).all()
    if not records:
        raise ValueError("批次没有发票")
    # IGNORED 是用户点名不要的（封面页之类），既不该被拦下，也不该生成凭证。
    # COMMITTED 是已经入账的（补生成时它们还在批次里），也不能再生成一次。
    if any(record.status not in ("READY", "IGNORED", "COMMITTED") for record in records):
        raise ValueError("仍有发票未通过校验，请处理红色异常后再确认")
    # **目标 = 「可生成」的 + 「孤儿」的。**
    #
    # 孤儿是那种状态还写着「已生成」、可凭证已经被删掉的记录：它其实**不在
    # 账上**，那就该能重新生成一张。只按状态取目标的话，它永远进不来，
    # 用户删了凭证之后就再也用这张发票生成不了凭证。
    targets = [
        record for record in records
        if record.status == "READY"
        or (record.status == "COMMITTED" and record.voucher_id is None)
    ]
    # **重复提交**要挡回去。
    #
    # 补生成的前提是「还有没生成的发票」。一件都没有还来确认，那是双击、
    # 并发、重试 —— 不是补生成。那种情况按老规矩给 409（冲突），
    # 而不是回一个「成功生成了 0 张」：后者会让界面弹一句「凭证已生成」，
    # 用户以为生成了，其实什么也没发生。
    #
    # 注意这跟「并发只生成一张凭证」是同一条保障：第二个请求拿到锁之后
    # 读到的记录已经是 COMMITTED，没有 READY，于是这里 409 把它挡回去。
    if batch.status == "COMMITTED" and not targets:
        raise BatchConflict(f"该批次已是「{batch.status}」状态，没有待生成的发票")
    # 判重**在锁内**重读一次（第二道兜底）。第一道是批次锁本身：
    # 同一张发票若已被**别的**批次确认过，这里会挡住。
    #
    # **判据是「有凭证」**：凭证已经被删掉的那几张不算「已入账」——
    # 它们本来就是要重新生成一票的，别自己把自己挡住。
    numbers = {record.invoice_no for record in targets if record.invoice_no}
    existing: set[str] = set()
    if numbers:
        existing = {
            value for value in db.scalars(select(InvoiceRecord.invoice_no).where(
                InvoiceRecord.book_id == batch.book_id,
                InvoiceRecord.invoice_no.is_not(None),
                InvoiceRecord.invoice_no.in_(sorted(numbers)),
                InvoiceRecord.status == "COMMITTED",
                InvoiceRecord.voucher_id.is_not(None),
            )).all() if value
        }
    duplicate = sorted(numbers & existing)
    if duplicate:
        raise ValueError(f"发票已存在，不能重复生成凭证：{'、'.join(duplicate)}")
    subject_years = SubjectYearCache(db, batch.book_id)
    subject_years.preload(
        int(entry["subject_id"])
        for record in targets
        for entry in objects_of(_resolution(record).get("entries"))
        if entry.get("subject_id") is not None
    )
    periods = _BookPeriodCache(db, batch.book_id)
    number_allocator = VoucherNumberAllocator(db)
    created = 0
    voucher_links: list[tuple[InvoiceRecord, int]] = []
    try:
        # 一次 UPDATE 认领整批记录，避免几十上百张发票各打一条同形语句。
        # 条件仍是「READY」或「COMMITTED 且 voucher_id 为空」，校验与后续
        # 生成同事务；少认领一张就以冲突回滚，不会留下半批状态。
        _claim_records_for_commit(db, targets)
        for record in targets:
            resolution = _resolution(record)
            entries = objects_of(resolution.get("entries"))
            # **凭证日期 = 入账时间**（默认就是开票日期，与过去一致）。
            book_date = _book_date(record)
            if book_date is None:
                raise ValueError(
                    f"发票 {record.invoice_no or '未识别'} 缺少入账日期")
            # **0 金额的分录不让存**（数据库的 ck_entry_amount_nonzero 也会拦）。
            #
            # 净额抵成 0 的明细行（整额折扣）在预览时就已经不生成分录了，
            # 这里再滤一道是给**旧预览**兜底：这个批次可能是上一版代码算
            # 出来的，那一版还会把抵成 0 的行变成一条 0 元的分录，点「确认
            # 生成」就整批回滚 —— 几十张本来没问题的凭证陪着一张有问题的
            # 票一起白干。
            #
            # 滤掉它不改变合计：0 加进任何和里都不变，借贷照样平。
            entries = [e for e in entries if _money(e.get("amount")) != 0]
            if not entries:
                raise ValueError(
                    f"发票 {record.invoice_no or '未识别'} 没有可入账的分录")
            # **再搬一次**：科目表每个年度各有一份，而这张凭证要记在
            # 开票日期所在的那一年。预览时已经搬过一次，这里是权威的一遍 ——
            # 预览到确认之间可能隔着一次年度结转，那之后科目表就不是同一张了。
            if entries:
                target_period = periods.get(book_date)
                target_year = (target_period.year if target_period is not None
                               else _year_of(db, batch.book_id, book_date))
                mapping, missing = subject_years.remap(
                    target_year, [int(e["subject_id"]) for e in entries])
                if missing:
                    raise ValueError(
                        f"这些科目在 {target_year} 年度的科目表里不存在，"
                        f"无法生成凭证：{'、'.join(missing)}。"
                        f"请在发票设置里改成本年度的科目")
                entries = [
                    {**e, "subject_id": mapping.get(int(e["subject_id"]), int(e["subject_id"]))}
                    for e in entries
                ]
            # **借贷必须平**，而且报错要**点名是哪张发票**。
            #
            # 不点名的话，用户看到的是「自动生成凭证失败，已整体回滚：借贷
            # 不平衡：借 179.65 / 贷 197.24」—— 一张几十张的批次里挑不出
            # 哪张票有问题，只能把整批重传一遍。
            debit = sum((_money(e["amount"]) for e in entries
                         if e["direction"] == "DEBIT"), Decimal("0"))
            credit = sum((_money(e["amount"]) for e in entries
                          if e["direction"] == "CREDIT"), Decimal("0"))
            if debit != credit:
                raise ValueError(
                    f"发票 {record.invoice_no or '未识别'} 的分录借贷不平："
                    f"借 {debit} / 贷 {credit}")
            voucher = voucher_service.create_voucher(
                db,
                book_id=batch.book_id,
                user=user,
                voucher_date=book_date,
                entries=entries,
                remark=f"发票 {record.invoice_no}",
                attachments=1,
                source="INVOICE",
                commit=False,
                period_id=target_period.id if target_period is not None else None,
                preloaded_subjects=subject_years.subjects,
                number_allocator=number_allocator,
            )
            voucher_links.append((record, voucher.id))
            created += 1
        _link_vouchers_for_commit(db, voucher_links)
    except BatchConflict:
        db.rollback()
        raise
    except (ValueError, ArithmeticError) as exc:
        # 这里是**业务**异常（ValueError / Decimal 异常族）：文案是应用自己
        # 写的（「凭证号已经有一张了」之类），可以给人看。数据库异常走下面
        # 单独一条原样抛出去，不会混进响应。
        db.rollback()
        raise ValueError(f"自动生成凭证失败，已整体回滚：{exc}") from exc
    except IntegrityError:
        # 数据库异常**原样抛出去**：接口层会把它翻成脱敏的 500（带请求号）。
        # 它的 str() 里有整条 SQL 与绑定参数（科目、金额、摘要、发票号码），
        # 拼进给人看的文案等于把账务数据抄送给调用方（审计 P1-2）。
        db.rollback()
        raise
    # 汇总数是「当前有几张带凭证的已入账记录」，不能靠历史值加减。删凭证、
    # 补生成、旧数据留下的孤儿记录都可能让历史值漂移；这里在批次锁内按
    # 真实记录重算一次，批次摘要与发票状态就只有一个答案。
    db.flush()
    batch.committed_count = db.scalar(
        select(func.count(InvoiceRecord.id)).where(
            InvoiceRecord.batch_id == batch.id,
            InvoiceRecord.status == "COMMITTED",
            InvoiceRecord.voucher_id.is_not(None),
        )
    ) or 0
    batch.status = "COMMITTED"
    # 「可生成」的张数要跟着实际状态走：确认完就没有待生成的了。
    #
    # 不改的话，界面上会一直显示「确认生成 21 张凭证」—— 那 21 张早就入账了，
    # 点下去只会得到一句「该批次已是 COMMITTED 状态，没有待生成的发票」；
    # 概要那一行还会自相矛盾：「21 张可生成，21 张已入账」（可 23 张发票）。
    batch.ready_count = 0
    batch.error_count = sum(1 for record in records if record.status == "REJECTED")
    batch.committed_at = datetime.now(timezone.utc)
    batch.committed_by = user.username
    # 「已忽略」要**数忽略的那几张**，不能拿「总数减掉这次生成的」——
    # 补生成时那个减法会把已经入账的那些也算成「已忽略」。
    ignored = sum(1 for record in records if record.status == "IGNORED")
    batch.message = (f"成功生成 {created} 张凭证" + (f"，{ignored} 张已忽略" if ignored else ""))
    log(db, action="IMPORT_INVOICES", entity="invoice_batch", entity_id=batch.id,
        user=user, book_id=batch.book_id, detail=f"发票导入生成凭证 {created} 张（{batch.filename}）",
        after={"batch_id": batch.id, "created": created})
    db.commit()
    return {"ok": True, "created": created, "message": batch.message}


def discard_batch(db: Session, batch: InvoiceBatch, user: SysUser) -> None:
    batch = _lock_batch(db, batch.id)
    if batch.status not in ("PENDING", "FAILED"):
        raise ValueError(f"该批次已是「{batch.status}」状态，不能作废")
    saved_path = batch.file_path
    batch.status = "DISCARDED"
    batch.message = "已作废"
    batch.file_path = ""
    # **发票记录与原件文件一起删掉。**
    #
    # 为什么要删：一张几十页的合并 PDF 就有好几 MB，解析出来的 payload 更是
    # 每页一整段原文（JSONB）。用户传错、作废、再传 —— 这些东西没人再要，
    # 却一直占着磁盘和库。作废就是「这批不要」，留着才是浪费。
    #
    # 删掉记录之后，「号码要让出来给人重传」这件事**自动成立**：
    # ``uq_invoice_record_book_no`` 是 book_id + invoice_no 上的唯一约束，
    # 记录都没了，同一个号码自然能再传（原来要专门把 invoice_no 置空）。
    #
    # 批次行本身留着 —— 历史里还看得见「什么时候传过什么、被作废了」，
    # 删掉的是**发票记录**和**原件**。
    for record in list(batch.invoices):
        db.delete(record)
    log(db, action="DISCARD_INVOICES", entity="invoice_batch", entity_id=batch.id,
        user=user, book_id=batch.book_id,
        detail=f"作废发票批次并删除记录与原件（{batch.filename}）")
    db.commit()
    # 文件删除不可回滚，必须排在数据库提交之后；提交失败时批次和记录仍在，
    # 原件也保留，用户还能再点一次作废。
    if saved_path:
        try:
            storage.delete(saved_path)
        except OSError:
            pass
    storage.discard_sources(batch.id)


def effective_status(status: str, voucher_id: int | None) -> str:
    """这张票**实际上**是什么状态。

    **判据是「有没有凭证」，不是状态写的什么。**

    凭证被删掉之后，数据库的外键 ``ON DELETE SET NULL`` 会把
    ``voucher_id`` 清空，而 ``status`` 还停在「COMMITTED」——
    那条记录其实**已经不在账上了**，却会被算进「已入账」那一格。
    后果是界面上「可生成」永远是 0、「确认生成 N 张凭证」那个按钮
    永远是灰的：用户明明有一张没入账的票，却再也点不动它。

    **这是「有效状态」的唯一出处**：``status_counts`` 用的是同一规则的
    SQL 版本（``case()`` —— 分组统计要下推到数据库才快），要拿单条记录
    算的时候用这个函数。两处都指着这一段说明。
    """
    if status == "COMMITTED" and not voucher_id:
        return "READY"
    return status or ""


def status_counts(db: Session, batch_ids: list[int]) -> dict[int, dict[str, int]]:
    """一批批次的各状态张数，按批次 id 归拢。

    状态记在 invoice_record.status 上，**不回写批次表**，所以重开一个批次
    （GET /batches/{id}、历史列表）时必须现算。少算一格，用户看到的就是
    「共 3 张发票：2 张可生成」—— 第 3 张既不在可生成里也不在异常里，
    像是凭空多出来的一页。

    「可生成」「有问题」这两格更要现算：批次表里那两列是**预览那一刻**的
    快照，确认之后就没再更新过。不现算的话，界面会显示
    「共 23 张发票，23 张可生成，23 张已入账」—— 一共才 23 张，自相矛盾；
    那个「确认生成 23 张凭证」按钮也是亮的，点下去只会得到一句
    「该批次已是 COMMITTED 状态，没有待生成的发票」。
    """
    if not batch_ids:
        return {}
    # **「已生成」的判据是「有凭证」，不是「状态写着已生成」。**
    #
    # 凭证被删掉之后，数据库的外键 ``ON DELETE SET NULL`` 会把
    # ``voucher_id`` 清空，而 ``status`` 还停在「COMMITTED」——
    # 那条记录其实**已经不在账上了**，却会被算进「已入账」那一格。
    #
    # 后果是界面上「可生成」永远是 0、「确认生成 N 张凭证」那个按钮
    # 永远是灰的：用户明明有一张没入账的票，却再也点不动它。
    #
    # 所以这里按「有没有凭证」来分类：没有凭证的「已生成」一律算「可生成」。
    #
    # **这条规则的出处是 :func:`effective_status`** —— 这里的 ``case()`` 是
    # 它的 SQL 版（分组统计要下推到数据库才快），两处必须同时改。
    effective = case(
        (
            and_(InvoiceRecord.status == "COMMITTED", InvoiceRecord.voucher_id.is_(None)),
            "READY",
        ),
        else_=InvoiceRecord.status,
    )
    rows = db.execute(
        select(InvoiceRecord.batch_id, effective.label("status"), func.count(InvoiceRecord.id))
        .where(InvoiceRecord.batch_id.in_(batch_ids))
        .group_by(InvoiceRecord.batch_id, effective)
    ).all()
    out: dict[int, dict[str, int]] = {}
    for batch_id, status, count in rows:
        out.setdefault(batch_id, {})[status] = count
    return out


def batch_summary(batch: InvoiceBatch, counts: dict[str, int] | None = None) -> dict[str, Any]:
    counts = counts or {}
    return {
        "id": batch.id,
        "filename": batch.filename,
        "status": batch.status,
        "total": batch.total,
        # 现算的状态张数；批次表里那两列是预览那一刻的快照，确认后就是旧的。
        "ready_count": counts.get("READY", 0),
        "error_count": counts.get("REJECTED", 0),
        "ignored_count": counts.get("IGNORED", 0),
        "committed_count": batch.committed_count,
        "ocr_used": batch.ocr_used,
        "created_by": batch.created_by,
        "created_at": batch.created_at.isoformat() if batch.created_at else None,
        "message": batch.message,
    }


def _period_date_bounds(
    year: int, month: int
) -> tuple[date, date | None]:
    """某个期间的起日与下一期间起日；9999-12 没有可表示的下一边界。"""
    start = date(year, month, 1)
    if year == date.max.year and month == 12:
        return start, None
    return start, date(year + month // 12, month % 12 + 1, 1)


def _period_bounds(
    year: int, month: int
) -> tuple[datetime, datetime | None]:
    """某个会计期间在东八区里的起止时刻（含头不含尾）。"""
    start_date, end_date = _period_date_bounds(year, month)
    start = datetime(
        start_date.year, start_date.month, start_date.day, tzinfo=BUSINESS_TZ
    )
    end = (
        datetime(end_date.year, end_date.month, end_date.day, tzinfo=BUSINESS_TZ)
        if end_date is not None else None
    )
    return start, end


def list_batches(db: Session, book_id: int, *, year: int | None = None,
                 month: int | None = None, limit: int = 100) -> list[InvoiceBatch]:
    """账套的批次，按上传顺序倒序（新的在前）。

    ``year``/``month`` 都给时只取**该会计期间相关**的 —— 处理历史不再把
    十几个月的批次摊在眼前。归属口径见 :func:`batches_in_period`。
    """
    if year and month:
        return batches_in_period(db, book_id, year, month, limit=limit)
    stmt = select(InvoiceBatch).where(InvoiceBatch.book_id == book_id)
    return list(db.scalars(stmt.order_by(InvoiceBatch.id.desc()).limit(limit)).all())


def batches_in_period(db: Session, book_id: int, year: int, month: int,
                      limit: int = 100) -> list[InvoiceBatch]:
    """**该会计期间相关**的批次。

    口径：**批次归到它那些票的期间**，不是归到「哪个月上传的」。

    为什么不是上传时间（2026-11-17 线上实测改的）：10 月的票常常是 11 月
    中才传的 —— 生产实测就是「10 月的票 11-17 传，顶栏停在 10 月」，按
    上传月过滤的话这条批次在 10 月一屏都不显示，用户会以为没传上来。
    记账的人认的是「这几张票是几月的」，不是「我哪天按的上传」。

    判据两条，取并集：

    1. 批次里**有发票的开票日期**落在该期间 —— 这个批次就是这期的；
    2. 批次里的发票**一张都没有日期**（解析失败、票面没有日期）—— 那它
       本来就没法归期，退回「上传时间落在该期间」，至少还能找到它。

    一张票都没有日期的批次**不**算进别的期间：它没有可归期的依据，硬按
    上传月算就是猜。
    """
    start_date, end_date = _period_date_bounds(year, month)
    dated_stmt = select(InvoiceRecord.batch_id).where(
        InvoiceRecord.book_id == book_id,
        InvoiceRecord.issue_date >= start_date,
    )
    if end_date is not None:
        dated_stmt = dated_stmt.where(InvoiceRecord.issue_date < end_date)
    dated = db.scalars(dated_stmt.distinct()).all()
    start_ts, end_ts = _period_bounds(year, month)
    undated_stmt = select(InvoiceBatch.id).where(
        InvoiceBatch.book_id == book_id,
        InvoiceBatch.created_at >= start_ts,
        ~select(InvoiceRecord.id).where(
            InvoiceRecord.batch_id == InvoiceBatch.id,
            InvoiceRecord.issue_date.is_not(None),
        ).exists(),
    )
    if end_ts is not None:
        undated_stmt = undated_stmt.where(InvoiceBatch.created_at < end_ts)
    undated = db.scalars(undated_stmt).all()
    ids = list(dict.fromkeys([*dated, *undated]))
    if not ids:
        return []
    rows = db.scalars(select(InvoiceBatch).where(
        InvoiceBatch.id.in_(ids)).order_by(InvoiceBatch.id.desc()).limit(limit)).all()
    return list(rows)


def unmatched_invoices(db: Session, book_id: int, year: int, month: int) -> list[dict[str, Any]]:
    """该会计期间**相关**的批次里，**匹配不到科目规则**的发票。

    「科目规则」页的「新建科目」按钮与弹窗都用它：按钮显不显示看它空不空，
    弹窗列什么也是它。

    期间归属见 :func:`batches_in_period`（按票的日期，不是按上传时间）。

    **按当前规则现算，不读落库的 resolution。** 落库的结论停在上次预览
    那一刻；规则后来配好了，照旧数据列会把已经配得上的发票又摆出来，
    用户建完规则保存后却看到它还在。

    口径与 :func:`_build_preview` 的兜底分支逐字一致：命中规则的、被
    「同名往来科目」接住的不算；人工指定过科目、人工排除、已忽略、
    已生成凭证（或孤儿记录除外）、方向判不出（UNKNOWN）的也不算。
    剩下的两种都算：配了兜底科目的落到兜底，没配的直接报错 ——
    后者同样「匹配不上」，而且连兜底都没有，更该被看见。

    粒度与规则的匹配对象一致：进项按发票项目（一行一条，一个关键词盖不住
    多个项目），销项按供应商/客户（一张票一条）。

    期间范围也落到**票**上：同一批次可能跨月，清单只列本期的票；没有日期
    的票不知道属于哪期，跟着批次走 —— 看得见总比看不见强。
    """
    batches = [b for b in list_batches(db, book_id, year=year, month=month)
               if b.status != "DISCARDED"]
    if not batches:
        return []
    by_id = {batch.id: batch for batch in batches}
    config = get_config(db, book_id)
    rules = db.scalars(select(InvoiceRule).where(
        InvoiceRule.book_id == book_id, InvoiceRule.active.is_(True))).all()
    aliases = _counterparty_aliases(db, book_id)
    accounts = _counterparty_accounts(db, book_id)
    fallback_ids = {
        "INPUT": config.get("input_fallback_subject_id"),
        "OUTPUT": config.get("output_fallback_subject_id"),
    }
    wanted = [int(v) for v in fallback_ids.values() if v]
    subject_rows = db.scalars(select(Subject).where(
        Subject.book_id == book_id, Subject.id.in_(wanted))).all() if wanted else []
    fallback_subjects = {row.id: row for row in subject_rows}
    start_date, end_date = _period_date_bounds(year, month)
    date_filter = InvoiceRecord.issue_date >= start_date
    if end_date is not None:
        date_filter = and_(date_filter, InvoiceRecord.issue_date < end_date)
    records = db.scalars(select(InvoiceRecord).where(
        InvoiceRecord.batch_id.in_(list(by_id)),
        InvoiceRecord.status.notin_(("IGNORED",)),
        # 已生成凭证的不算；状态还停在「已生成」但凭证已被删掉的孤儿记录要算 ——
        # 判据与 :func:`effective_status` 一致。
        or_(InvoiceRecord.status != "COMMITTED", InvoiceRecord.voucher_id.is_(None)),
        # 批次可能跨月：只列本期的票。
        or_(InvoiceRecord.issue_date.is_(None),
            date_filter),
    ).order_by(InvoiceRecord.batch_id.desc(), InvoiceRecord.page_index)).all()
    saved_overrides = _saved_overrides_by_record(db, book_id, list(records))

    rows: list[dict[str, Any]] = []
    for record in records:
        override = _override(record, {}, saved_overrides.get(record.id))
        if _is_ignored(record, override):
            continue
        invoice_type = _text(override.get("invoice_type")) or record.invoice_type
        if invoice_type not in ("INPUT", "OUTPUT"):
            continue
        meta = _meta(record)
        party = counterparty(meta, invoice_type)
        party_aliases = _party_aliases(aliases, meta, invoice_type, party)
        if _account_by_counterparty(accounts, invoice_type, party, party_aliases) is not None:
            # 同名往来科目已经接住 —— 不是「没配规则」（用户定的口径不含这一类）。
            continue
        manual = override.get("line_subjects") or {}
        excluded = _excluded_line_indexes(override)
        misses: list[tuple[int, str]] = []
        for index, line in enumerate(_lines(record)):
            if index in excluded or str(index) in manual:
                continue
            _, _, kind = _resolve_rule(rules, invoice_type, party,
                                       _text(line.get("name")), party_aliases)
            if kind != "unmatched":
                continue
            misses.append((index, _text(line.get("display_name"))
                           or _text(line.get("name")) or "未命名项目"))
        if not misses:
            continue
        fallback = fallback_subjects.get(int(fallback_ids[invoice_type])) if fallback_ids[invoice_type] else None
        base = {
            "batch_id": record.batch_id,
            "batch_filename": by_id[record.batch_id].filename,
            "record_id": record.id,
            "invoice_no": record.invoice_no or _text(meta.get("invoice_no")),
            "invoice_type": invoice_type,
            "issue_date": record.issue_date.isoformat() if record.issue_date else _text(meta.get("issue_date")),
            "party": party,
            "fallback_subject_id": fallback.id if fallback else None,
            "fallback_subject_code": fallback.code if fallback else "",
            "fallback_subject_name": fallback.name if fallback else "",
            "unmatched_count": len(misses),
            "item_names": [name for _, name in misses],
        }
        if invoice_type == "OUTPUT":
            rows.append({**base, "match_type": "SELLER", "keyword": party,
                         "line_index": None, "item_name": ""})
        else:
            for index, name in misses:
                rows.append({**base, "match_type": "ITEM", "keyword": name,
                             "line_index": index, "item_name": name})
    return rows
