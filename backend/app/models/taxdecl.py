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

__all__ = ["TaxDeclaration", "TaxdeclAccountSetting"]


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


class TaxdeclAccountSetting(Base, TimestampMixin):
    """税务申报比对用的**科目设置**：哪一项比对应该看哪个科目。

    **为什么不写死。** 每本账的科目表是各人自己的：增值税记在「销项税额」
    还是「未交增值税」、附加税记在「税金及附加」还是「应交城市维护建设税」，
    写死的编码一换就整块比不出来 —— 差出来的不是差异，是「压根没比」。
    用户自己设一次，比系统去猜靠得住。

    **一年一套。** 科目表每个会计年度各有一份（``subject.year``），
    编码也可能一年一换（2035、3103 与 4103 并存的账套见过）。
    所以按「账套 + 年度 + 项目」存；``year = 0`` 表示**所有年度通用**
    （用 ``0`` 而不是 NULL：PG 的唯一约束把 NULL 当互不相等，
    通用设置会插出重复行）。

    **存的是编码，不是 id。** 同一编码在 2026 与 2027 是两行不同的记录，
    存 id 就只能管一年。

    **行 = 一个覆盖。** 只有「用户改过的项」才有行；没有行 = 用内置默认。
    用户把某一项清空 = 删掉那些行 = 回到默认，不是「这项不比对」。
    """

    __tablename__ = "taxdecl_account_setting"
    __table_args__ = (
        UniqueConstraint("book_id", "year", "item", "subject_code",
                         name="uq_taxdecl_account_setting"),
        Index("ix_taxdecl_account_setting_book_year", "book_id", "year"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    book_id: Mapped[int] = mapped_column(
        ForeignKey("book.id", ondelete="CASCADE"), nullable=False)

    #: 会计年度；**0 = 所有年度通用**
    year: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    #: 比对项目（见 ``app.taxdecl.settings.ITEMS``）：vat / surcharge / revenue …
    item: Mapped[str] = mapped_column(String(32), nullable=False)
    #: 科目编码（存编码不存 id，见类 docstring）
    subject_code: Mapped[str] = mapped_column(String(32), nullable=False)
