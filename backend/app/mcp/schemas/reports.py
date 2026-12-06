"""报表模板设计与编辑出参模型。"""
from __future__ import annotations
from typing import Any, Optional
from pydantic import Field, model_serializer
from app.mcp.schemas.common import McpResult, _Row


class DesignTemplate(_Row):
    """报表模板（设计态）。"""

    id: int = Field(description="模板 id（**账套内**编号，跨账套无意义）")
    code: str = Field(description="模板编码（稳定标识：内置表是 BALANCE_SHEET / "
                                   "INCOME_SHEET，自建表是 CUSTOM_xxxxxxxxxx）")
    name: str = Field(description="模板名（报表清单、打印抬头、导出文件名都用它）")
    type: str = Field(description="模板类型：BALANCE_SHEET / INCOME_SHEET / CUSTOM"
                                   "（是不是内置原版看 is_builtin，不看这里）")
    remark: str = Field(default="", description="备注")
    is_builtin: bool = Field(description="是不是系统内置的**原版**"
                                    "（所有账套共看的那一份）")
    book_id: Optional[int] = Field(default=None, description="归属账套；"
                                                     "内置原版为 null")

class DesignRow(_Row):
    """设计态的一行。"""

    row_no: int = Field(description="行号（公式里引用的就是这个号）")
    label: str = Field(description="项目名（**印在报表上给人看的**）")
    indent: int = Field(default=0, description="缩进层级")
    bold: bool = Field(default=False, description="是否加粗")
    hidden: bool = Field(default=False, description="是否隐藏（不打印）")
    style: dict[str, Any] = Field(
        default_factory=dict,
        description="行的样式。**双栏表（资产负债表）的右栏项目名、行次、缩进"
                    "就存在这里**（label_right / kind_left / kind_right / "
                    "indent_right / bold_right / line_left / line_right / "
                    "source_row_no）—— 只看 label 会以为右栏是空的")

    @model_serializer(mode="wrap")
    def _omit_default_flags(self, handler):
        """``bold`` / ``hidden`` 为默认的 ``False`` 时不印出来。

        **为什么省。** 实测内置资产负债表 33 行里 ``bold`` 全部是 ``false``、
        ``hidden`` 32/33 是 ``false`` —— 这两个键逐行重复 33 遍，是这张
        返回体里最没信息量的一部分。默认就是「不加粗、不隐藏」，不印等于
        同一个意思。

        **为什么省掉不改变语义。** 写路径是**逐键合并**（``style_merge=True``，
        见 ``reports/design.py::update_row``）：回传时没给的键保持原值，只有
        显式给 ``null`` 才是删键。所以 agent 读到一份省掉默认键的结构、再原样
        回传，库里一个字节都不会变。真为 ``true`` 的行照旧印出来。

        **``structure_digest`` 不受影响** —— 指纹按完整结构算（见
        ``reports.py::_design_payload``），``expected_digests`` 的判据没变。
        """
        data = handler(self)
        for key in ("bold", "hidden"):
            if data.get(key) is False:
                data.pop(key, None)
        return data

class DesignCol(_Row):
    """设计态的一列。"""

    col_no: int = Field(description="列号（从 1 起；第 1 列通常为固定「项目」列，数值列从 2 起）")
    letter: str = Field(description="列字母（B、C…），公式里用它引用")
    label: str = Field(description="列标题")
    kind: str = Field(description="这一列算的是什么数：FORMULA（按单元格公式）/ "
                                  "BALANCE_CLOSING（期末余额）/ BALANCE_OPENING（期初余额）/ "
                                  "PERIOD_AMOUNT（本期发生额）/ YTD_AMOUNT（本年累计）/ "
                                  "PERIOD_DEBIT（本期借方）/ PERIOD_CREDIT（本期贷方）")
    hidden: bool = Field(default=False, description="是否隐藏")
    width: Optional[int] = Field(default=None, description="列宽")

class DesignCell(_Row):
    """设计态的一个单元格（只有公式，没有数）。"""

    row_no: int = Field(description="行号")
    col_no: int = Field(description="列号")
    formula: str = Field(description="公式；空串表示这一格不取数")

class ReportDesignResult(McpResult):
    """``get_report_design`` 的出参：一张报表模板的**结构**。"""

    template: DesignTemplate = Field(description="模板信息")
    rows: list[DesignRow] = Field(default_factory=list, description="行（按行号排）")
    cols: list[DesignCol] = Field(default_factory=list, description="列（按列号排）")
    cells: list[DesignCell] = Field(
        default_factory=list, description="单元格公式（按行号、列号排）")
    structure_digest: str = Field(
        description="结构指纹（sha256）。**改表时带上它**：服务端会比对，"
                    "对不上说明你读完之后有人改过这张表，整批拒绝，不会盖掉人家的改动")
    writable: bool = Field(description="当前身份能不能改这张表（账套 OWNER 或管理员）")

class ReportModifyResult(McpResult):
    """``modify_report`` 的出参：一批改动**已经落库**。"""

    applied: list[dict[str, Any]] = Field(
        default_factory=list,
        description="逐个动作的回执：{action, ok, ...}。action 是动作名；"
                    "create_template / copy_template 的回执里带新模板的 code 与 id；"
                    "插删行列的回执里带 formulas_shifted（公式引用被改写的条数）")
    structure_digests: dict[str, str] = Field(
        default_factory=dict,
        description="本次修改后各模板的最新结构指纹（template_code -> sha256），"
                    "后续连续改表可直接带入 expected_digests，无需再调一次 get_report_design")

    @model_serializer(mode="wrap")
    def _omit_empty_digests(self, handler):
        data = handler(self)
        if not data.get("structure_digests"):
            data.pop("structure_digests", None)
        return data
