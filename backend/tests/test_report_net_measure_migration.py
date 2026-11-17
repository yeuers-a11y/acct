"""存量报表公式改净额口径的迁移（0060）。

真正的风险不在「字符串换不换」，而在**换错了地方**：公式里还有文本字面量、
单元格地址、期间占位符，只该动科目取数的第二个实参。这里钉住边界。
"""
from __future__ import annotations

import importlib.util
import pathlib

from sqlalchemy import select

from app.models import ReportCell, ReportCol, ReportTemplate

MIGRATION = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0060_report_net_measures.py"


def _module():
    spec = importlib.util.spec_from_file_location("rev_0060", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_只改科目取数的第二个实参():
    rewrite = _module().rewrite_formula

    assert rewrite('科目("5001","本期贷方",{{本期}})') == '科目("5001","本期金额",{{本期}})'
    assert rewrite('科目("5602","本期借方",{{本期}})') == '科目("5602","本期金额",{{本期}})'
    assert rewrite('科目("5001","贷方累计",{{本期}})') == '科目("5001","本年累计",{{本期}})'
    assert rewrite('科目("5602","借方累计",{{本期}})') == '科目("5602","本年累计",{{本期}})'
    # 省掉函数名的简写写法
    assert rewrite('("1001","本期借方")') == '("1001","本期金额")'
    # 公式引擎两种引号都认，迁移也要认
    assert rewrite("科目('5001','本期贷方')") == "科目('5001','本期金额')"
    # 合计、单元格引用、文本比较、文本结果都不是科目取数，原样保留
    assert rewrite("C2+D2") == "C2+D2"
    assert rewrite('IF(名称="本期借方",1,0)') == 'IF(名称="本期借方",1,0)'
    assert rewrite('IF(1>0,"本期贷方","")') == 'IF(1>0,"本期贷方","")'
    assert rewrite('IF ("甲","本期借方",0)') == 'IF ("甲","本期借方",0)'
    # 没有旧口径的公式一个字不动
    assert rewrite('科目("5001","本期金额",{{本期}})') == '科目("5001","本期金额",{{本期}})'
    assert rewrite("") == ""


def test_迁移会改写公式并把列口径与列名一起改掉(db):
    module = _module()

    template = ReportTemplate(code="NET_MIGRATION_TEST", name="净额迁移", type="INCOME_SHEET",
                              remark="", is_builtin=False)
    db.add(template)
    db.flush()
    db.add_all([
        ReportCol(template_id=template.id, col_no=1, label="项目", kind="STATIC",
                  width=100, hidden=False),
        ReportCol(template_id=template.id, col_no=2, label="本期借方", kind="PERIOD_DEBIT",
                  width=100, hidden=False),
        ReportCol(template_id=template.id, col_no=3, label="本年累计", kind="YTD_AMOUNT",
                  width=100, hidden=False),
    ])
    db.add_all([
        ReportCell(template_id=template.id, row_no=1, col_no=2,
                   formula='科目("5401","本期借方",{{本期}})+科目("5602","本期借方",{{本期}})'),
        ReportCell(template_id=template.id, row_no=1, col_no=3,
                   formula='科目("5401","借方累计",{{本期}})'),
    ])
    db.flush()

    module.apply(db.connection())
    db.expire_all()

    cells = {c.col_no: c.formula for c in db.scalars(
        select(ReportCell).where(ReportCell.template_id == template.id))}
    assert cells[2] == '科目("5401","本期金额",{{本期}})+科目("5602","本期金额",{{本期}})'
    assert cells[3] == '科目("5401","本年累计",{{本期}})'

    cols = {c.col_no: (c.label, c.kind) for c in db.scalars(
        select(ReportCol).where(ReportCol.template_id == template.id))}
    # 列口径必须跟着改，否则保存期的一致性校验会挡下用户的所有编辑
    assert cols[2] == ("本期金额", "PERIOD_AMOUNT")
    # 没有旧口径的列不动
    assert cols[3] == ("本年累计", "YTD_AMOUNT")
