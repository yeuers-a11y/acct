"""税务申报表的存档与解析结果。

**为什么把解析结果也存进库、而不是每次现解。** 一份申报表 PDF 要解析几百个
字符的外框才取得出一行数，一份年报有十几页；打开一次「税务申报比对」页面
就现解全部文件，是把磁盘和 CPU 都花在同一个答案上。解析是确定性的，
存下来就是存答案。

**金额一律是字符串。** ``payload`` 是 JSONB，而 JSON 的数字是浮点 ——
39,883.05 走一趟会变成 39883.049999999996。金额只以字符串进出
（ARCHITECTURE §2），取用时按 :class:`decimal.Decimal` 解析。

**一份申报文件一行。** 一份 PDF 里可能同时有几张表（年报就是 A000000 +
A100000 + …），但只有主表参与比对，所以这里按「文件 × 主表型」落行：
同一份文件里的增值税表和附表合成一行，年度主表与它的明细表合成一行。
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import (Date, ForeignKey, Index, Integer, SmallInteger, String,
                        UniqueConstraint)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

__all__ = ["TaxDeclaration"]


class TaxDeclaration(Base, TimestampMixin):
    __tablename__ = "tax_declaration"
    __table_args__ = (
        # 同一本账里同一份文件只存一次：重复上传直接返回已有那一行。
        # 不是「不允许重传」，而是「同一个文件第二次传等于没传」——
        # 更正申报是**另一份文件**，哈希不同，照常入库。
        UniqueConstraint("book_id", "sha256", "form",
                         name="uq_tax_declaration_book_sha_form"),
        # 「这本账的 2024 年三季度的增值税表」是本表的主要查法。
        Index("ix_tax_declaration_book_period", "book_id", "form", "year", "quarter"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    book_id: Mapped[int] = mapped_column(
        ForeignKey("book.id", ondelete="CASCADE"), nullable=False)

    #: VAT_SME / CIT_PREPAY / CIT_ANNUAL（见 app.taxdecl.forms）
    form: Mapped[str] = mapped_column(String(24), nullable=False)
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    #: 1~4；年报为 NULL（NULL 在唯一索引里不参与去重，这里也不靠它去重）
    quarter: Mapped[int | None] = mapped_column(SmallInteger)
    period_start: Mapped[date | None] = mapped_column(Date)
    period_end: Mapped[date | None] = mapped_column(Date)

    #: 用户上传时的原始文件名（只为显示，不参与任何路径拼接）
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    #: 相对存储根的文件名，形如 ``7/ab/abcd….pdf``（内容寻址）
    stored_name: Mapped[str] = mapped_column(String(255), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)

    taxpayer: Mapped[str | None] = mapped_column(String(128))
    tax_no: Mapped[str | None] = mapped_column(String(32))

    #: ``{code: {"name": str, "current": str|None, "ytd": str|None,
    #: "annual": str|None}}`` —— 金额是字符串，见模块 docstring
    payload: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    #: 解析时没读到的东西（哪一行没找到），原样展示给人看
    warnings: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)

    uploaded_by: Mapped[int | None] = mapped_column(
        ForeignKey("sys_user.id", ondelete="SET NULL"))
