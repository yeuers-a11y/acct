"""发票检索：按发票号、对方单位、项目、凭证号、含税金额找回一张发票。

**为什么要有这个。** 批次页只管**当前打开的那一批**。用户手上拿着一张纸质
发票，或收到一条「那张 1234.56 的票入账了吗」的消息时，他不知道那张票在哪一批
里 —— 找一张票要翻十几个批次的「处理历史」，翻到了算运气，翻不到就以为系统里
根本没有这张票。这里给的是**跨批次**的检索。

**三条口径（别自创第四条）**

* 发票号、对方单位、项目、凭证号：**子串**匹配 —— 号码常常只记得尾几位。
* 含税金额：**数值相等**。金额做前缀匹配会命中一堆无关的票（1234 命中
  12345.67），宁可搜不到也不给错答案。
* 几个条件之间是**并且**：填哪个按哪个筛，一个都不填就是列出全部。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, NamedTuple

from sqlalchemy import Numeric, and_, case, cast, column, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.invoice.payload import object_of, objects_of, page_span_of
from app.invoice.service import counterparty, subject_for_id, subjects_by_id
from app.models import InvoiceBatch, InvoiceRecord, Voucher


class _SearchRecord(NamedTuple):
    id: int
    batch_id: int
    page_index: int
    invoice_no: str | None
    issue_date: date | None
    invoice_type: str
    status: str
    voucher_id: int | None
    payload: dict[str, Any]


def _like(text: str) -> str:
    return f"%{text.strip()}%"


#: 发票快照金额转 SQL ``NUMERIC`` 的文本长度上限。
#:
#: PostgreSQL 的 ``NUMERIC`` 最多接受约 13 万位整数；超长纯数字即使形状合法，
#: 也会在 ``CAST`` 时抛 22003。正常金额远短于该上限，这里只挡不可能表示成
#: 账务金额的异常快照。
NUMERIC_TEXT_MAX_LEN = 256


def safe_numeric_text_expr(column_expr):
    """把 JSON 文本安全转成 SQL ``NUMERIC``；形状不符或超长一律按空值。"""
    return case(
        (and_(
            func.char_length(column_expr) <= NUMERIC_TEXT_MAX_LEN,
            column_expr.regexp_match(r"^-?\d+(\.\d+)?$"),
        ), cast(column_expr, Numeric)),
        else_=None,
    )


def _amount_eq(column_expr, amount: Decimal):
    """JSONB 里存成**文本**的金额 == 传入的金额。

    金额在 payload 里是十进制字面量（解析器按文本存，见 ``text_parser._jsonable``），
    所以比大小之前得先转成数值。转之前先看它是不是数字：脏数据（空串、脏字符）
    转数值会**炸掉整个查询**（invalid input syntax for type numeric），而 CASE
    只在条件成立时才算那一支 —— 脏数据因此只是「不匹配」，不是 500。
    """
    return safe_numeric_text_expr(column_expr) == amount


def _item_clause(keyword: str):
    """发票项目名（票面那一行）命中关键词。

    只看 ``lines`` 里的**项目名**两列（``name`` 是带规格型号的原文，
    ``display_name`` 是票面上印的干净名字），不看整段 payload —— 否则
    买卖方名称、金额、备注里出现同一个词时，这条发票会被误命中。

    ``jsonb_array_elements`` 对 NULL 是**严格**的（返回空集），所以没有明细的
    记录不会让查询报错；``jsonb_typeof`` 那道闸是防 payload 里 ``lines`` 不是
    数组的脏数据（那会让函数直接抛错，整页查不出来）。
    """
    lines = InvoiceRecord.payload["lines"]
    element = func.jsonb_array_elements(lines).table_valued(column("value", JSONB))
    like = _like(keyword)
    # **这里必须 select(1)，不能 select(count(*))**：聚合函数在没有命中行时
    # 照样返回**一行**（count = 0），于是 ``EXISTS`` 恒为真 —— 搜什么都是
    # 全部命中。（这个错很安静：结果集看着「多了几条」，不报错。）
    return select(1).where(
        func.jsonb_typeof(lines) == "array",
        or_(
            element.c.value["name"].astext.ilike(like),
            element.c.value["display_name"].astext.ilike(like),
        ),
    ).exists()


def _counterparty_clause(keyword: str):
    """这张票的**对方单位**命中关键词。

    与 :func:`app.invoice.service.counterparty` **同一个口径**：进项看销方、
    销项看购方 —— 表格里那一列显示的就是这个值，搜的必须是同一个值，
    否则用户会看到「列里写着某某公司，搜某某公司却搜不到」。
    """
    meta = InvoiceRecord.payload["meta"]
    name = case(
        (InvoiceRecord.invoice_type == "INPUT", meta["seller_name"].astext),
        else_=meta["buyer_name"].astext,
    )
    return name.ilike(_like(keyword))


def _text(value: Any) -> str:
    return str(value or "").strip()


def _serialize(record: _SearchRecord | InvoiceRecord, subjects: dict[int, Any],
               voucher_no: str, batch_filename: str,
               voucher_source: str = "") -> dict[str, Any]:
    """一条检索结果。**只带检索页要显示的东西**。

    不复用 ``service.serialize_record``：那个是批次预览用的，一条里带着整份
    分录、结算科目来源、逐项科目 —— 一页 50 条就是几千个字段，检索页用不上。
    """
    payload = object_of(record.payload)
    meta = object_of(payload.get("meta"))
    resolution = object_of(payload.get("resolution"))
    line_resolution = objects_of(
        resolution.get("line_resolution"), keep_index=True)
    lines = objects_of(payload.get("lines"), keep_index=True)
    items = []
    for index, line in enumerate(lines):
        hit = line_resolution[index] if index < len(line_resolution) else {}
        subject = subject_for_id(subjects, hit.get("subject_id"))
        items.append({
            "name": _text(line.get("display_name")) or _text(line.get("name")),
            "amount": _text(line.get("amount")),
            "tax": _text(line.get("tax")),
            "subject_code": subject.code if subject else "",
            "subject_name": subject.name if subject else "",
            "excluded": bool(hit.get("excluded")),
        })
    return {
        "id": record.id,
        "batch_id": record.batch_id,
        "batch_filename": batch_filename,
        "page_index": record.page_index,
        "page_span": page_span_of(payload),
        "invoice_no": record.invoice_no or _text(meta.get("invoice_no")),
        "issue_date": (record.issue_date.isoformat() if record.issue_date
                       else _text(meta.get("issue_date"))),
        "invoice_type": record.invoice_type,
        "status": record.status,
        "counterparty": counterparty(meta, record.invoice_type),
        "total_incl_tax": _text(meta.get("total_incl_tax")),
        "voucher_id": record.voucher_id,
        "voucher_no": voucher_no,
        "voucher_source": voucher_source,
        "items": items,
    }


def search_records(
    db: Session,
    book_id: int,
    *,
    invoice_no: str | None = None,
    counterparty: str | None = None,
    item: str | None = None,
    voucher_no: str | None = None,
    amount: Decimal | None = None,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    """跨批次检索本账套的发票。

    **只查本账套**（``book_id``）—— 检索页是账套内的一张表，不该看见别家账套
    的票。凭证号那一条也是（子查询里带着 ``book_id``）。
    """
    stmt = select(
        InvoiceRecord.id,
        InvoiceRecord.batch_id,
        InvoiceRecord.page_index,
        InvoiceRecord.invoice_no,
        InvoiceRecord.issue_date,
        InvoiceRecord.invoice_type,
        InvoiceRecord.status,
        InvoiceRecord.voucher_id,
        InvoiceRecord.payload["meta"],
        InvoiceRecord.payload["lines"],
        InvoiceRecord.payload["resolution"]["line_resolution"],
        InvoiceRecord.payload["page_span"],
    ).where(InvoiceRecord.book_id == book_id)

    if invoice_no:
        stmt = stmt.where(InvoiceRecord.invoice_no.ilike(_like(invoice_no)))
    if counterparty:
        stmt = stmt.where(_counterparty_clause(counterparty))
    if item:
        stmt = stmt.where(_item_clause(item))
    if voucher_no:
        stmt = stmt.where(InvoiceRecord.voucher_id.in_(
            select(Voucher.id).where(
                Voucher.book_id == book_id,
                Voucher.voucher_no.ilike(_like(voucher_no)),
            )
        ))
    if amount is not None:
        # 票面印的价税合计（``meta.total_incl_tax``）与实际入账的合计
        # （``resolution.total``）**任一**对上就算 —— 人工排除过明细行的票，
        # 这两个数会差开，而用户手里的纸发票上印的是前者。
        stmt = stmt.where(or_(
            _amount_eq(InvoiceRecord.payload["meta"]["total_incl_tax"].astext, amount),
            _amount_eq(InvoiceRecord.payload["resolution"]["total"].astext, amount),
        ))

    rows = db.execute(
        stmt.add_columns(func.count().over().label("_total"))
        .order_by(
            InvoiceRecord.issue_date.desc().nullslast(),
            InvoiceRecord.id.desc(),
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    if rows:
        total = int(rows[0][-1] or 0)
    else:
        count_stmt = stmt.with_only_columns(
            InvoiceRecord.id, maintain_column_froms=True
        )
        total = db.scalar(
            select(func.count()).select_from(count_stmt.subquery())
        ) or 0

    records: list[_SearchRecord] = []
    for (
        record_id,
        batch_id,
        page_index,
        invoice_no,
        issue_date,
        invoice_type,
        status,
        voucher_id,
        raw_meta,
        raw_lines,
        raw_line_resolution,
        raw_page_span,
        _total,
    ) in rows:
        meta = raw_meta if isinstance(raw_meta, dict) else {}
        lines = raw_lines if isinstance(raw_lines, list) else []
        line_resolution = (
            raw_line_resolution if isinstance(raw_line_resolution, list) else []
        )
        records.append(_SearchRecord(
            id=record_id,
            batch_id=batch_id,
            page_index=page_index,
            invoice_no=invoice_no,
            issue_date=issue_date,
            invoice_type=invoice_type,
            status=status,
            voucher_id=voucher_id,
            payload={
                "meta": meta,
                "lines": lines,
                "resolution": {"line_resolution": line_resolution},
                "page_span": raw_page_span,
            },
        ))

    # 凭证号与批次名一次取好：逐条查就是每页几百次数据库往返
    # （与 vouchers 那边「科目一次取好」同一个道理）。
    vouchers: dict[int, tuple[str, str]] = {}
    voucher_ids = {row.voucher_id for row in records if row.voucher_id}
    if voucher_ids:
        vouchers = {
            voucher_id: (voucher_no or "", source or "")
            for voucher_id, voucher_no, source in db.execute(
                select(Voucher.id, Voucher.voucher_no, Voucher.source)
                .where(Voucher.id.in_(voucher_ids))
            ).all()
        }
    batch_ids = {row.batch_id for row in records}
    batch_names = dict(db.execute(
        select(InvoiceBatch.id, InvoiceBatch.filename)
        .where(InvoiceBatch.id.in_(batch_ids))
    ).all())
    subjects = subjects_by_id(db, book_id, records)

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": [
            _serialize(row, subjects, vouchers.get(row.voucher_id, ("", ""))[0],
                       batch_names.get(row.batch_id, ""),
                       vouchers.get(row.voucher_id, ("", ""))[1])
            for row in records
        ],
    }
