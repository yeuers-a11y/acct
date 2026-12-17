"""税务申报比对的**科目设置**：哪一项比对该看哪个科目。

**为什么不写死。** 每本账的科目表是各人自己的：增值税记在「销项税额」
还是「未交增值税」、附加税记在「税金及附加」还是「应交城市维护建设税」，
编码一换就整块比不出来 —— 差出来的不是差异，是「压根没比」。用户自己设
一次，比系统去猜靠得住。

**两档设置 + 一档默认**（谁说了算的顺序）：

1. 该会计年度的设置；
2. 「所有年度通用」的设置（``year = 0``）；
3. 内置默认科目（本模块的 :data:`ITEMS`）。

**一行 = 一个覆盖。** 没有行 = 用默认；清空某一项 = 删掉那些行 = 回默认。
这样「默认」永远有地方可退，不会被一条写错的设置永久盖住。

**取数口径（三类，不一样）：**

* **损益项**（收入、成本、费用）：**净额** —— 按科目自身的方向取正数后
  相加（贷方科目取贷−借，借方科目取借−贷）。收入要冲减退回，所以是净额。
* **增值税**：**科目余额** —— 取期末余额，包含期初余额和本期借贷方发生额；
  比较时贷方余额为正、借方余额为负，缴纳或转出等借方发生额也会参与。
* **附加税**：**计提数** —— 取科目「计提那一侧」的**单边**发生额：
  应交类取本期**贷方**发生额，损益类取本期**借方**发生额。计提是单向的，
  贷记应交税费是计提，借记是缴纳或转出，都不算计提。
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import Book, Subject, TaxdeclAccountSetting
from app.accounting.subject_code_locks import lock_subject_code_configuration

__all__ = ["ITEMS", "ITEM_BY_KEY", "GENERIC_YEAR", "ItemSpec", "resolve",
           "codes_for", "load", "save", "known_codes", "known_years"]


#: 「所有年度通用」那档设置的 year 取值。
#:
#: **用 0 而不是 NULL**：PG 的唯一约束把 NULL 当互不相等，通用设置会插出
#: 一堆重复行（每插一行都不跟别人冲突）。
GENERIC_YEAR = 0


@dataclass(frozen=True)
class ItemSpec:
    """一个可比对的科目口径项。"""

    #: 稳定的键（存进库的就是它）
    key: str
    #: 展示名
    name: str
    #: 内置默认科目编码
    default_codes: tuple[str, ...]
    #: 一句话说清这项该选哪个科目
    hint: str = ""
    #: 取数口径：``net`` 净额 / ``accrual`` 计提 / ``balance`` 科目余额
    caliber: str = "net"


#: 口径项目录。**前端也按这一份渲染**（见 ``/api/taxdecl/settings``），
#: 两边各写一份必然漂。
ITEMS: tuple[ItemSpec, ...] = (
    ItemSpec(
        "vat", "增值税", ("22210106",),
        "账上记应交增值税的科目。取期末科目余额（贷方为正、借方为负），"
        "包含期初余额和本期借贷方发生额。",
        caliber="balance"),
    ItemSpec(
        "surcharge", "附加税", ("5403",),
        "账上记城建税等附加税的科目。取本期借方发生额（税金及附加这类损益科目），"
        "或者应交税费里的应交城建税（贷方）。",
        caliber="accrual"),
    ItemSpec(
        "revenue", "营业收入", ("5001", "5051"),
        "与增值税申报表的销售额比。取净额（贷−借）。"),
    ItemSpec(
        "cost", "营业成本", ("5401", "5402"), "与所得税申报表的营业成本比。"),
    ItemSpec(
        "tax_surcharge", "税金及附加", ("5403",), "与所得税年报的税金及附加比。"),
    ItemSpec(
        "selling", "销售费用", ("5601",), "与所得税年报的销售费用比。"),
    ItemSpec(
        "admin", "管理费用", ("5602",), "与所得税年报的管理费用比。"),
    ItemSpec(
        "finance", "财务费用", ("5603",), "与所得税年报的财务费用比。"),
    ItemSpec(
        "invest", "投资收益", ("5111",), "与所得税年报的投资收益比。"),
    ItemSpec(
        "non_op_income", "营业外收入", ("5301",), "与所得税年报的营业外收入比。"),
    ItemSpec(
        "non_op_expense", "营业外支出", ("5711",), "与所得税年报的营业外支出比。"),
)

ITEM_BY_KEY: dict[str, ItemSpec] = {item.key: item for item in ITEMS}


def _rows(db: Session, book_id: int) -> list[TaxdeclAccountSetting]:
    return list(db.scalars(
        select(TaxdeclAccountSetting).where(
            TaxdeclAccountSetting.book_id == book_id)
    ).all())


def resolve(db: Session, book_id: int) -> dict[int, dict[str, tuple[str, ...]]]:
    """这本账的设置，按年度分组。

    返回 ``{year: {item: (编码, …)}}``；``year = 0`` 那组是通用设置。
    某项在某组里**没有** = 那档没覆盖它（回落下一档）。
    """
    out: dict[int, dict[str, tuple[str, ...]]] = {}
    for row in _rows(db, book_id):
        bucket = out.setdefault(row.year, {})
        bucket[row.item] = bucket.get(row.item, ()) + (row.subject_code,)
    return out


def codes_for(overrides: dict[int, dict[str, tuple[str, ...]]],
              year: int, item: str) -> tuple[str, ...]:
    """某年某项实际生效的科目编码。

    顺序：本年设置 → 通用设置 → 内置默认。
    """
    per_year = overrides.get(year) or {}
    if item in per_year:
        return per_year[item]
    generic = overrides.get(GENERIC_YEAR) or {}
    if item in generic:
        return generic[item]
    spec = ITEM_BY_KEY.get(item)
    return spec.default_codes if spec else ()


def load(db: Session, book_id: int, year: int) -> list[dict]:
    """给页面看的：每一项当前生效的科目、来源、以及默认是什么。"""
    overrides = resolve(db, book_id)
    out = []
    for spec in ITEMS:
        # 看通用档（year=0）时，本年度设置一律不参与 —— 否则页面上会把
        # 通用档显示成「本年度」，用户以为改的是当年。
        per_year = {} if year == GENERIC_YEAR else (overrides.get(year) or {})
        generic = overrides.get(GENERIC_YEAR) or {}
        if spec.key in per_year:
            source = "year"
        elif spec.key in generic:
            source = "generic"
        else:
            source = "default"
        out.append({
            "key": spec.key,
            "name": spec.name,
            "hint": spec.hint,
            "caliber": spec.caliber,
            "default_codes": list(spec.default_codes),
            "codes": list(codes_for(overrides, year, spec.key)),
            "source": source,
        })
    return out


def known_codes(db: Session, book_id: int) -> set[str]:
    """这本账**所有年份**的科目编码集合。"""
    rows = db.execute(
        select(Subject.code).where(Subject.book_id == book_id)).all()
    return {code for (code,) in rows}


def known_years(db: Session, book_id: int) -> list[int]:
    """这本账有科目表的年份（升序）。设置页要按年切，科目表是按年各有一份。"""
    rows = db.execute(
        select(Subject.year).where(Subject.book_id == book_id)
        .group_by(Subject.year).order_by(Subject.year)).all()
    return sorted({int(year) for (year,) in rows})


def save(db: Session, book_id: int, year: int,
         items: dict[str, list[str]]) -> None:
    """覆盖式保存：``items`` 里给了哪些项就改哪些项，没给的项不动。

    每项给的科目列表**就是**这一项的全部科目（不是往里加）：列表为空 =
    删掉这一项的设置 = 回默认。

    校验三条，都是「设了也用不了」的情况：

    * 项目键不认识 —— 挡住拼错的键，免得写进去一行永远没人读的配置；
    * 科目编码在这本账的任何一年里都不存在 —— 拿一个不存在的编码去比，
      结果永远是 0，比出来的是假的「一致」；
    * 同一项里同一个编码写了两遍 —— 重复的科目会把数算两遍。
    """
    lock_subject_code_configuration(db, book_id)
    year = int(year)
    if year < 0:
        raise ValueError("年度不合法")
    for key in items:
        if key not in ITEM_BY_KEY:
            raise ValueError(f"没有这一项：{key}")

    known = known_codes(db, book_id)
    for key, codes in items.items():
        seen: set[str] = set()
        for raw in codes:
            code = (raw or "").strip()
            if not code:
                continue
            if code in seen:
                raise ValueError(f"{ITEM_BY_KEY[key].name}：科目 {code} 重复了")
            seen.add(code)
            if code not in known:
                raise ValueError(f"这本账的科目表里没有编码 {code} 的科目")

    # 覆盖式保存是“删旧行、插新行”。同一账套的两个保存若穿插执行，可能
    # 同时留下对方删过的旧行，或在同一个科目上撞唯一约束。锁账套行让整个
    # 覆盖过程串行，后提交的一份完整生效，不做两边的混合结果。
    db.execute(select(Book.id).where(Book.id == book_id).with_for_update())
    for key in items:
        db.execute(delete(TaxdeclAccountSetting).where(
            TaxdeclAccountSetting.book_id == book_id,
            TaxdeclAccountSetting.year == year,
            TaxdeclAccountSetting.item == key))
    for key, codes in items.items():
        for raw in codes:
            code = (raw or "").strip()
            if code:
                db.add(TaxdeclAccountSetting(
                    book_id=book_id, year=year, item=key, subject_code=code))
