"""MCP 报表模板工具：读表结构、改表结构。

**这一组是 MCP 上第二条「直接改业务数据、且不需要二次审批」的写路径**
（第一条是 2026-11-14 起的免验证账务动作；本条按用户 2026-11-19 定的口径：
报表的改动不需要做二次审批）。它写的是**报表模板**
—— 这张账「怎么算账」的定义：模板名与备注、行、列、单元格公式。

**为什么不走提案那一套。** 提案是给「改账」用的：那些动作动的是凭证与科目，
错了要人来看一眼。报表设计是**这家单位自己这张表长什么样**（加一行「其他
应收款」、把「期末余额」列改成「期初余额」），它本来就不需要身份验证 ——
网页端的报表设计页也是账套所有者直接改，没有复核密码那一层。按本仓
「不需要身份验证的操作，都不需要给用户链接确认」这条口径（2026-11-14
用户定的），它**直接落库**。

**那还剩什么拦着。** 三道，缺一道都不放行：

* **全局开关** ``mcp_report_writes_enabled``（默认关）—— 新写路径默认关闭、
  显式灰度，是本仓一贯的分寸；
* **令牌是本人现在在用的那枚**（:func:`app.mcp.auth.require_write_capability`）
  —— 吊销的、轮换宽限期里的旧密钥不写；
* **账套 OWNER 或管理员**（:func:`app.reports.design.require_template_write`）
  —— 与网页端**同一套**角色判定，不另立一套。

**写时复制。** 内置报表的原版是所有账套共看的一份，直接改会立刻扩散到别的
账套去。agent 不知道「写时复制」这件事，也不该知道 —— 网页那边是「进入设计
模式时自动 fork」，这边是「你说改哪张表，我把它变成这本账自己的那张」。
（服务层 :func:`app.reports.design.writable_template` 干的这件事。）

**一批动作要么全成要么全不成。** 全部动作跑在**一个事务**里：有一条不过，
整批都不生效 —— 半批生效会让「保存失败」变成「保存了一半」，而调用方无从
知道是哪一半。

**字段校验放在这一层，不放服务层。** MCP SDK 构造工具入参模型时用的是
``extra="ignore"`` —— **多传的参数会被静默丢掉**。所以「多一个字段」必须
在这里挡下来：agent 写 ``row_nos``（拼错）时若放过，回执会说「改好了」，
而其实什么也没改。服务层那侧是网页编辑器驱动的，坐标必然存在，不存在
「行不存在」这种输入 —— 所以「坐标必须存在」这条检查留在 MCP 这一侧，
不进服务层（进了会改变网页端现有行为）。

**说明文字只有一个来源**（函数自己的 docstring，即装饰器上的常量），
不在注册处另写 —— 理由见 ``tools/base.py::add_readonly_tool``。

**本模块刻意不写 ``from __future__ import annotations``**：MCP SDK 解析工具
注解时用的是装饰器所在模块的全局命名空间，注解一旦变成字符串就解析不到。
"""
from typing import Annotated, Any, Optional

from mcp.server.mcpserver import Context
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import Book, ReportCol, ReportRow, ReportTemplate, SysUser
from app.mcp.auth import require_write_capability
from app.mcp.errors import (McpBadRequest, McpError, McpForbiddenError,
                            McpNotFoundError)
from app.mcp.params import unwrap_item, unwrap_item_list
from app.mcp.schemas import ReportDesignResult, ReportModifyResult
from app.mcp.tools.base import (BookId, _apply_statement_timeout, add_readonly_tool,
                                add_write_tool, current_tool_context, envelope,
                                mcp_tool, require_book)
from app.reports import design as design_service
from app.reports.formula import NON_FORMULA_KINDS, no_to_col

#: 一次提交最多几个动作。**不是防「改太多」**（改多少张表是用户的事），
#: 是防「一个动作列表塞进几万条，事务大到锁表」。
MAX_OPERATIONS = 50

#: 每个动作**允许出现**的字段（``action`` 本身除外）。
#:
#: 多一个字段就整批拒绝 —— 理由见模块 docstring（MCP SDK 会静默忽略
#: 未知的参数）。
_OP_FIELDS: dict[str, tuple[str, ...]] = {
    "create_template": ("name", "remark", "base_code"),
    "copy_template": ("template_code", "name"),
    "fork_template": ("template_code",),
    "update_template": ("template_code", "name", "remark"),
    "delete_template": ("template_code",),
    "add_row": ("template_code", "row_no", "label", "indent", "bold", "hidden",
                "style"),
    "update_row": ("template_code", "row_no", "label", "indent", "bold",
                   "hidden", "style"),
    "delete_row": ("template_code", "row_no"),
    "add_col": ("template_code", "col_no", "label", "kind", "hidden", "width"),
    "update_col": ("template_code", "col_no", "label", "kind", "hidden",
                   "width"),
    "delete_col": ("template_code", "col_no"),
    "set_cells": ("template_code", "cells"),
}

#: 每个动作**必填**的字段。
_OP_REQUIRED: dict[str, tuple[str, ...]] = {
    "create_template": ("name",),
    "copy_template": ("template_code",),
    "fork_template": ("template_code",),
    "update_template": ("template_code",),
    "delete_template": ("template_code",),
    "add_row": ("template_code",),
    "update_row": ("template_code", "row_no"),
    "delete_row": ("template_code", "row_no"),
    "add_col": ("template_code",),
    "update_col": ("template_code", "col_no"),
    "delete_col": ("template_code", "col_no"),
    "set_cells": ("template_code", "cells"),
}

#: 「改了东西」的动作 —— 至少要给一个要改的字段。
#:
#: 不给就是「什么也没改」，而回执会说「改好了」。让调用方知道自己漏了
#: 什么，比事后发现没改强。
_OP_CHANGE_FIELDS: dict[str, tuple[str, ...]] = {
    "update_template": ("name", "remark"),
    "update_row": ("label", "indent", "bold", "hidden", "style"),
    "update_col": ("label", "kind", "hidden", "width"),
}

_DESC_GET = (
    "读一张报表模板的**结构**：模板名与备注、每一行（行号、项目名、缩进、"
    "加粗、隐藏、样式）、每一列（列号、列字母、标题、**这一列算的是什么数**）、"
    "每个单元格的公式。**改表之前的必读一步** —— 公式里引用的行号与列号"
    "要以这里读到的为准。"
    "内置报表的原版（所有账套共看的那一份）也能读；改它的时候服务端会**先复制"
    "一份到本账套**再改，别的账套看到的还是原版。"
    "template_code 用 accounting_context 里列出的编码：内置表是 BALANCE_SHEET / "
    "INCOME_SHEET，自建表是 CUSTOM_xxxxxxxxxx。"
    "返回的 structure_digest 是这张表结构的指纹：**改表时带上它**，服务端会比对 "
    "—— 对不上说明你读完之后有人改过这张表，整批拒绝，不会盖掉人家的改动。"
    "**返回体形状（键名以这里为准）**：行在 `rows[]`、列在 `cols[]`、单元格公式在 `cells[]`。"
)

_DESC_MODIFY = (
    "改报表模板：模板的属性（名称、备注）、行（增删改：项目名、缩进、加粗、"
    "隐藏、样式）、列（增删改：标题、**这一列算的是什么数**）、单元格公式，"
    "以及新建 / 复制 / 删除整张模板。"
    "**改完直接落库，不需要二次审批**（报表改动本来就不需要身份验证）—— "
    "业务数据已经变了，**没有审核链接**，也不需要用户确认。"
    # 上限**从常量取**，不写死一个 50：写死的话，改上限那天说明会静默地
    # 继续告诉 agent 旧数字（``_resolve_period`` 记过的同一类病：说明与实现
    # 各说各话，工具照常工作、只有 agent 拿到的是错的）。
    f"operations 是动作列表（最多 {MAX_OPERATIONS} 个），每个动作一个对象，字段如下："
    "create_template（name 必填；remark；base_code —— 以哪张表为底稿，默认 "
    "BALANCE_SHEET，给 null 表示空白模板）；"
    "copy_template（template_code 必填，复制哪张；name）；"
    "fork_template（template_code 必填，把内置原版复制一份到本账套）；"
    "update_template（template_code 必填；name；remark —— **不给就沿用原值**）；"
    "delete_template（template_code 必填 —— **只能删本账套自己那张**，内置原版删不掉）；"
    "改内置原版时会**先复制一份到本账套**再改（回执 forked=true），别的账套不受影响；"
    "add_row（template_code 必填；row_no 不给就插到最后；label；indent；bold；"
    "hidden；style）；"
    "update_row（template_code、row_no 必填；label；indent；bold；hidden；style）；"
    "delete_row（template_code、row_no 必填）；"
    "add_col（template_code 必填；col_no 不给就加到最后；label；kind；hidden；width）；"
    "update_col（template_code、col_no 必填；label；kind；hidden；width）；"
    "delete_col（template_code、col_no 必填）；"
    "set_cells（template_code 必填；cells 是数组，每条 {row_no, col_no, formula}）。"
    "**不允许出现上面这些字段以外的任何字段**（多一个字段就整批拒绝）。"
    "style 是**逐键合并**（只改你给的键，其它键原样保留；值给 null 表示删掉这个键）"
    "—— 双栏表（资产负债表）的**右栏项目名就在 style.label_right 里**，只改它不会"
    "把右栏的缩进与行次一起抹掉。"
    "**行号与列号以 get_report_design 读到的为准**；插行会让下面的行整体下移、"
    "插列会让右边的列整体右移，**公式里的引用会自动跟着改**（回执里的 "
    "formulas_shifted 是被改写的公式条数）；**删行 / 删列时指向它的引用按 0 处理**"
    "（区域引用则是区间收缩，例如 B2:B8 → B2:B7），不会静默指向相邻的行；"
    "**被牵走的引用会在回执的 references_dropped 里逐格列出来**"
    "（每一处给改前改后的公式）—— 公式变了是静默的，别当成「合计没变」。"
    "**动作按顺序执行，行号/列号是每一步执行到它时那张表上的编号**：同一批里"
    "先删行再改后面的行，后面的编号要按删除之后的写；插删与改写混在一起时，"
    "拿不准就分两次提交、中间重读一次。"
    "**delete_template 必须是最后一个动作**（删掉的表后面没有可改的东西了）。"
    "kind 是这一列算的是什么数：FORMULA（按单元格公式）/ BALANCE_CLOSING（期末余额）/ "
    "BALANCE_OPENING（期初余额）/ PERIOD_AMOUNT（本期发生额）/ YTD_AMOUNT（本年累计）/ "
    "PERIOD_DEBIT（本期借方）/ PERIOD_CREDIT（本期贷方）；改 kind 要与这一列的"
    "公式口径一致，不一致会被拒。"
    "reason 是你给出的变更依据（会进审计流水）。"
    "expected_digests 可选：{模板编码: 你读到的 structure_digest}，带上就逐个比对，"
    "对不上整批拒绝。"
    "**这一批动作在同一个事务里**：有一条不过，整批都不生效。"
    "**这个工具不幂等**（没有幂等键）：不带 expected_digests 时同一批动作提交"
    "两次会改两次。要防重复提交，就把读到的 structure_digest 填进 "
    "expected_digests —— 第二次会被指纹守卫整批拒绝（结构已经变了）。"
    "**expected_digests 只保护「改已有模板」的动作**：create_template 没有 "
    "template_code、copy_template 比对的是**源模板**（它没被改过），所以重试这两类"
    "动作会各留下第二张表 —— 新建表要么只提交一次，要么先读回模板列表确认。"
)


# --------------------------------------------------------------------- 校验


def _domain_error(exc: design_service.ReportDesignError) -> McpError:
    """服务层的领域错误 → MCP 错误。**同一句话，两边都原样回给用户。**"""
    cls = {400: McpBadRequest, 403: McpForbiddenError,
           404: McpNotFoundError}.get(exc.status, McpBadRequest)
    return cls(exc.message, status_code=exc.status)


def _check_op(index: int, op: Any) -> dict:
    """校验一个动作对象：**多一个字段、少一个字段都拒绝**。

    为什么这么严：MCP SDK 构造工具入参模型时用 ``extra="ignore"`` ——
    **多传的参数会被静默丢掉**。放过「多出来的字段」的话，agent 写
    ``row_nos``（拼错）就会变成「什么也没改」，而回执说「改好了」。
    """
    if not isinstance(op, dict):
        raise McpBadRequest(f"第 {index + 1} 个动作不是一个对象")
    action = op.get("action")
    if not isinstance(action, str) or action not in _OP_FIELDS:
        raise McpBadRequest(
            f"第 {index + 1} 个动作的 action 取值不对：{action!r}。"
            f"可选：{', '.join(sorted(_OP_FIELDS))}")
    allowed = set(_OP_FIELDS[action]) | {"action"}
    extra = sorted(set(op) - allowed)
    if extra:
        raise McpBadRequest(
            f"第 {index + 1} 个动作（{action}）里有多余的字段：{', '.join(extra)}。"
            f"只允许：{', '.join(sorted(allowed))}")
    missing = [f for f in _OP_REQUIRED[action] if f not in op]
    if missing:
        raise McpBadRequest(
            f"第 {index + 1} 个动作（{action}）缺少必填字段：{', '.join(missing)}")
    change_fields = _OP_CHANGE_FIELDS.get(action)
    # 显式给 null 不算「给了」：update_row 里所有字段都是 None 时什么也不改，
    # 但回执照样报 ok —— 而且改内置表时那一步已经先 fork 出副本了。
    if change_fields and all(op.get(f) is None for f in change_fields):
        raise McpBadRequest(
            f"第 {index + 1} 个动作（{action}）没有给出任何要改的字段"
            f"（至少给一个：{', '.join(change_fields)}）")
    return op


def _as_int(op: dict, key: str, index: int, *, default: Any = None) -> Any:
    """取一个整数字段。**布尔不算整数**（Python 里 ``True`` 是 ``int``）。"""
    value = op.get(key, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise McpBadRequest(
            f"第 {index + 1} 个动作的 {key} 必须是整数（收到 {value!r}）")
    return value


def _as_bool(op: dict, key: str, index: int, *, default: Any = None) -> Any:
    value = op.get(key, default)
    if value is None:
        return None
    if not isinstance(value, bool):
        raise McpBadRequest(
            f"第 {index + 1} 个动作的 {key} 必须是 true 或 false（收到 {value!r}）")
    return value


def _as_str(op: dict, key: str, index: int, *, default: Any = None) -> Any:
    value = op.get(key, default)
    if value is None:
        return None
    if not isinstance(value, str):
        raise McpBadRequest(
            f"第 {index + 1} 个动作的 {key} 必须是文本（收到 {value!r}）")
    return value


def _as_style(op: dict, index: int) -> Optional[dict]:
    """``style`` 必须是一个对象（逐键合并用的键值对）。

    **先剥通道层多包的 ``{"item": {...}}``**：剥不掉的话它会被当成一个正常
    的样式对象逐键合并进库里，写进去一个叫 ``item`` 的键 —— 不报错、结果错。
    """
    value = unwrap_item(op.get("style"))
    if value is None:
        return None
    if not isinstance(value, dict):
        raise McpBadRequest(
            f"第 {index + 1} 个动作的 style 必须是一个对象（收到 {value!r}）")
    return value


def _check_cells(op: dict, index: int) -> list[dict]:
    """``cells`` 的形状校验：每条 {row_no, col_no, formula}。

    坐标必须是**这张表上真实存在的行与列**，且列得是**取值列** ——
    「项目」列与「行次」列上写公式没有意义，而写到一个不存在的列上，
    渲染时那一格根本不会出现（**静默无效**）。
    """
    cells = unwrap_item_list(op.get("cells"))
    if not isinstance(cells, list):
        raise McpBadRequest(
            f"第 {index + 1} 个动作的 cells 必须是一个数组")
    # 空数组什么也不改却回一条 ok —— 更糟的是，改内置表时这一步已经先
    # fork 出副本了：回执说「改好了」，账套里却多出一张没用的复印件。
    if not cells:
        raise McpBadRequest(
            f"第 {index + 1} 个动作的 cells 是空的 —— 没有要改的公式就"
            "不要提交这个动作")
    out: list[dict] = []
    for pos, cell in enumerate(cells):
        if not isinstance(cell, dict):
            raise McpBadRequest(
                f"第 {index + 1} 个动作的第 {pos + 1} 条 cell 不是一个对象")
        extra = sorted(set(cell) - {"row_no", "col_no", "formula"})
        if extra:
            raise McpBadRequest(
                f"第 {index + 1} 个动作的第 {pos + 1} 条 cell 里有多余的字段："
                f"{', '.join(extra)}。只允许：row_no、col_no、formula")
        for key in ("row_no", "col_no"):
            value = cell.get(key)
            if isinstance(value, bool) or not isinstance(value, int):
                raise McpBadRequest(
                    f"第 {index + 1} 个动作的第 {pos + 1} 条 cell 的 {key} 必须是整数")
        formula = cell.get("formula")
        if not isinstance(formula, str):
            raise McpBadRequest(
                f"第 {index + 1} 个动作的第 {pos + 1} 条 cell 的 formula 必须是文本")
        out.append({"row_no": cell["row_no"], "col_no": cell["col_no"],
                    "formula": formula})
    return out


def _check_coordinates(ctx: design_service.ReportCtx, tpl, cells: list[dict]) -> None:
    """坐标必须落在这张表真实存在的行与取值列上。

    **为什么在 MCP 这一侧查，服务层不查**：网页端是人在编辑器里点格子，
    坐标必然存在；agent 是凭上一条工具的输出写坐标，写错了要有话说。
    不写进服务层，是不想改变网页端现有行为（那边现在允许写到不存在的坐标）。
    """
    rows = {r.row_no for r in ctx.db.scalars(
        select(ReportRow).where(ReportRow.template_id == tpl.id)).all()}
    cols = {c.col_no: c.kind for c in ctx.db.scalars(
        select(ReportCol).where(ReportCol.template_id == tpl.id)).all()}
    for cell in cells:
        if cell["row_no"] not in rows:
            raise McpBadRequest(
                f"第 {cell['row_no']} 行不存在这张表上 —— "
                "先读一次表结构，按读到的行号写")
        kind = cols.get(cell["col_no"])
        if kind is None:
            raise McpBadRequest(
                f"第 {cell['col_no']} 列不存在这张表上 —— "
                "先读一次表结构，按读到的列号写")
        if kind in NON_FORMULA_KINDS:
            raise McpBadRequest(
                f"第 {cell['col_no']} 列是「{'行次' if kind == 'LINE_NO' else '项目'}」列，"
                "不是取值列，不能写公式")


# --------------------------------------------------------------------- 读


#: ``style`` 里**省略**的键 —— 它们的值是「默认」，印在返回体里只是占地方。
#:
#: **为什么敢省。** 实测内置资产负债表 33 行里 ``style.bold_right`` **全部**是
#: ``false``、``style.line_left`` / ``style.line_right`` 有 10 行是 ``null``。
#: 这些键在 ``rows`` 里逐行重复 33 遍，是这张返回体里最大的噪音。
#:
#: **为什么省掉不改变语义。** 写路径是**逐键合并**（``style_merge=True``，
#: 见 ``design_service.update_row``）：回传时**没给的键保持原值**，只有显式
#: 给 ``null`` 才是删键。所以 agent 读到一份省掉默认键的结构、再原样回传，
#: 库里一个字节都不会变。
#:
#: **为什么 ``structure_digest`` 不受影响。** 指纹是在**压缩之前**按完整结构
#: 算的（见 :func:`_design_payload`），``expected_digests`` 的判据一个字节都没变。
#:
#: 行顶层的 ``bold`` / ``hidden`` 由 :class:`DesignRow` 的序列化器省（那是
#: 带默认值的 Pydantic 字段，在这一层省会被序列化补回来）。
_OMITTED_ROW_STYLE_KEYS = frozenset({"bold_right", "line_left", "line_right"})


def _slim_row(row: dict) -> dict:
    """出参用的行：**省掉 ``style`` 里恒为默认值的键**，其余逐字保留。

    ``style`` 是自由字典（``dict[str, Any]``），没有 Pydantic 默认值兜底，
    所以在这一层省。
    """
    style = row.get("style") or {}
    if not style:
        return dict(row)
    out = dict(row)
    out["style"] = {k: v for k, v in style.items()
                    if not (k in _OMITTED_ROW_STYLE_KEYS
                            and (v is None or v is False))}
    return out


def _design_payload(db: Session, tpl, *, include_empty: bool = False) -> dict:
    """模板结构 → 出参形状（带列字母与结构指纹）。

    **两处压缩**（都不改变任何语义）：默认省略空公式格；行上恒为默认值的
    样式键不印出来（见 :data:`_OMITTED_ROW_STYLE_KEYS`）。
    """
    design = design_service.design_of(db, tpl)
    # 指纹必须按**完整**结构算 —— 它是 expected_digests 的判据。
    digest = design_service.structure_digest(design)
    cells = design["cells"] if include_empty else [
        c for c in design["cells"] if (c.get("formula") or "").strip()
    ]
    return {
        "template": design["template"],
        "rows": [_slim_row(r) for r in design["rows"]],
        "cols": [{**c, "letter": no_to_col(c["col_no"])} for c in design["cols"]],
        "cells": cells,
        "structure_digest": digest,
    }


def _may_write(db: Session, user: SysUser, book_id: int) -> bool:
    """当前身份能不能改这张表（账套 OWNER 或管理员，且账套未收起）。"""
    try:
        link = design_service.require_template_write(db, user, book_id)
        return not getattr(link, "archived", False)
    except design_service.ReportDesignError:
        return False


@mcp_tool(name="get_report_design", description=_DESC_GET)
def get_report_design(
    ctx: Context,
    book_id: BookId,
    template_code: Annotated[Optional[str], Field(
        description="模板编码（accounting_context 的「报表模板」里能看到）："
                    "内置表 BALANCE_SHEET / INCOME_SHEET，"
                    "自建表 CUSTOM_xxxxxxxxxx；与 template_id 二选一",
        min_length=1, max_length=64)] = None,
    template_id: Annotated[Optional[int], Field(
        description="报表模板 id（与 template_code 二选一，优先匹配 id）")] = None,
    include_empty: Annotated[bool, Field(
        description="是否返回空公式单元格；默认 false（只返回写了公式的格，结构指纹仍按整表算）")] = False,
) -> ReportDesignResult:
    """读一张报表模板的结构。

    对外说明见装饰器上的 ``_DESC_GET``（它才是发布给 agent 的那一份）。
    """
    tc = current_tool_context(ctx)
    book = require_book(tc, book_id)
    if template_id is not None:
        tpl = tc.db.get(ReportTemplate, template_id)
        if tpl is None or (tpl.book_id is not None and tpl.book_id != book.id):
            raise McpNotFoundError(f"报表模板不存在：{template_id}")
    elif template_code:
        try:
            tpl = design_service.resolve_template(tc.db, book.id, template_code)
        except design_service.ReportDesignError as exc:
            raise _domain_error(exc) from None
    else:
        raise McpBadRequest("必须指定 template_code（如 BALANCE_SHEET）或 template_id")
    user = tc.db.get(SysUser, tc.principal.user_id)
    payload = _design_payload(tc.db, tpl, include_empty=include_empty)
    writable = bool(user is not None and _may_write(tc.db, user, book.id))
    write_blocked = None
    if writable:
        # **三道闸都要算进来**：角色能改 ≠ 现在能改 —— 全局开关关着、或这枚
        # 令牌不可写时，writable=true 会让 agent 直接撞 403。
        try:
            _require_writes_enabled()
            require_write_capability(tc.db, tc.principal, subject="改动报表")
        except McpError as exc:
            write_blocked = exc.message
            writable = False
    notes = [
        "这是**结构**（这张表怎么算），不是算出来的数 —— "
        "要数用 render_report。",
    ]
    if tpl.book_id is None:
        notes.append(
            "这次读的是**内置报表的原版**（还没复制到本账套）。")
    if not writable:
        if write_blocked:
            notes.append(
                f"当前身份**可以改**这张表（账套所有者/管理员），但 MCP 改报表现在"
                f"不可用：{write_blocked}")
        else:
            notes.append(
                "当前身份**不能改**这张表（改报表模板要求账套所有者或管理员），"
                "这里只能读。")
    return envelope(ReportDesignResult, caliber="report_design", notes=notes,
                    writable=writable, **payload)


# --------------------------------------------------------------------- 写


def _require_writes_enabled() -> None:
    """全局开关。**默认关** —— 新写路径显式灰度。

    紧急总开关 ``mcp_proposals_kill_switch`` 也管这里：那是一个「停掉 MCP
    全部写入」的开关，只停提案不停报表改动，就不是总开关了。
    """
    if settings.mcp_proposals_kill_switch:
        raise McpForbiddenError("MCP 写入已被紧急关闭（总开关已打开），现在不能改报表")
    if not settings.mcp_report_writes_enabled:
        raise McpForbiddenError(
            "MCP 改报表功能当前未开启（需要 MCP_REPORT_WRITES_ENABLED=true）")


def _apply_op(ctx: design_service.ReportCtx, op: dict, index: int) -> dict:
    """执行一个动作，返回回执。

    每个动作都走**服务层**（``app/reports/design.py``）—— 那里是这些规则
    的唯一一份实现（校验、审计快照、公式引用改写）。
    """
    action = op["action"]
    service = design_service

    if action == "create_template":
        name = _as_str(op, "name", index)
        if not name or not name.strip():
            raise McpBadRequest(
                f"第 {index + 1} 个动作的 name 不能为空 —— "
                "它是这张表印在报表清单与打印抬头上的名字")
        result = service.create_template(
            ctx, name=name,
            remark=_as_str(op, "remark", index, default="") or "",
            base_code=op.get("base_code", "BALANCE_SHEET"))
        return {"action": action, "ok": True, **result}

    if action == "copy_template":
        src = service.resolve_template(ctx.db, ctx.book.id, op["template_code"])
        result = service.copy_template(ctx, src, name=_as_str(op, "name", index))
        return {"action": action, "ok": True, **result}

    if action == "fork_template":
        src = service.resolve_template(ctx.db, ctx.book.id, op["template_code"])
        result = service.fork_template(ctx, src.id)
        return {"action": action, "ok": True, **result}

    if action == "delete_template":
        # **不自动 fork**：删内置原版是做不到的事（它是所有账套共看的那一份）。
        # 自动 fork 反而会「复制一份再删掉副本」，看起来成功了，原版还在。
        tpl = service.resolve_template(ctx.db, ctx.book.id, op["template_code"])
        if tpl.book_id != ctx.book.id:
            raise service.ReportDesignError(
                "系统内置报表是所有账套共用的原版，不能删除；"
                "可以先复制一份到当前账套再改", status=400)
        result = service.delete_template(ctx, tpl)
        return {"action": action, "ok": True, **result}

    # 下面这些动作改的是**某张表**：取那张可写的表（内置原版 ⇒ 先复制一份）。
    tpl, forked = service.writable_template(ctx, op["template_code"])

    if action == "update_template":
        result = service.update_template(
            ctx, tpl, name=_as_str(op, "name", index),
            remark=_as_str(op, "remark", index))
        return {"action": action, "ok": True, "forked": forked, **result}

    if action == "add_row":
        indent = _as_int(op, "indent", index, default=0)
        result = service.add_row(
            ctx, tpl, row_no=_as_int(op, "row_no", index),
            label=_as_str(op, "label", index, default="") or "",
            indent=0 if indent is None else indent,
            bold=_as_bool(op, "bold", index, default=False),
            hidden=_as_bool(op, "hidden", index, default=False),
            style=_as_style(op, index))
        return {"action": action, "ok": True, "forked": forked, **result}

    if action == "update_row":
        result = service.update_row(
            ctx, tpl, _as_int(op, "row_no", index),
            label=_as_str(op, "label", index),
            indent=_as_int(op, "indent", index),
            bold=_as_bool(op, "bold", index),
            hidden=_as_bool(op, "hidden", index),
            style=_as_style(op, index),
            # **合并**而不是整体替换：调用方只知道自己要改哪几个键，
            # 整体替换会把双栏表右栏的缩进、行次一起抹掉（那些键在
            # style 里，而调用方看不见它们）。
            style_merge=True)
        return {"action": action, "ok": True, "forked": forked, **result}

    if action == "delete_row":
        result = service.delete_row(ctx, tpl, _as_int(op, "row_no", index))
        return {"action": action, "ok": True, "forked": forked, **result}

    if action == "add_col":
        result = service.add_col(
            ctx, tpl, col_no=_as_int(op, "col_no", index),
            label=_as_str(op, "label", index),
            kind=_as_str(op, "kind", index),
            hidden=_as_bool(op, "hidden", index, default=False),
            width=_as_int(op, "width", index))
        return {"action": action, "ok": True, "forked": forked, **result}

    if action == "update_col":
        result = service.update_col(
            ctx, tpl, _as_int(op, "col_no", index),
            label=_as_str(op, "label", index),
            kind=_as_str(op, "kind", index),
            hidden=_as_bool(op, "hidden", index),
            width=_as_int(op, "width", index))
        return {"action": action, "ok": True, "forked": forked, **result}

    if action == "delete_col":
        result = service.delete_col(ctx, tpl, _as_int(op, "col_no", index))
        return {"action": action, "ok": True, "forked": forked, **result}

    if action == "set_cells":
        cells = _check_cells(op, index)
        _check_coordinates(ctx, tpl, cells)
        result = service.set_cells(ctx, tpl, cells)
        return {"action": action, "ok": True, "forked": forked, **result}

    # _check_op 已经把 action 限死在 _OP_FIELDS 里，走不到这里。
    raise McpBadRequest(f"不认识的动作：{action}")  # pragma: no cover


def _check_digests(ctx: design_service.ReportCtx, ops: list[dict],
                   expected: Optional[dict]) -> None:
    """结构指纹比对 —— **对不上整批拒绝**。

    比对的是「你读到的那张表」与「现在这张表」：不一致说明**在你读之后有人
    改过它**，这时候把旧结构盖回去就是把人家的改动抹了。

    **在任何动作执行之前比**：一批动作要么全成要么全不成，比对放在最后
    就成了「前几个动作已经改了，发现指纹对不上才反悔」。
    """
    if not expected:
        return
    if not isinstance(expected, dict):
        raise McpBadRequest("expected_digests 必须是一个对象：{模板编码: 指纹}")
    for code in sorted({op["template_code"] for op in ops
                        if op.get("template_code")}):
        wanted = expected.get(code)
        if wanted is None:
            continue
        tpl = design_service.resolve_template(ctx.db, ctx.book.id, code)
        actual = design_service.structure_digest(
            design_service.design_of(ctx.db, tpl))
        if actual != wanted:
            raise McpBadRequest(
                f"报表 {code} 在你读取之后被改过了（结构指纹对不上），"
                "这一批没有执行。请重新读一次表结构（get_report_design）"
                "再提交。")


@mcp_tool(name="modify_report", description=_DESC_MODIFY)
def modify_report(
    ctx: Context,
    book_id: BookId,
    operations: Annotated[list[dict[str, Any]], Field(
        description=("动作列表（最多 50 个）。每个动作一个对象："
                     "action 取 create_template / copy_template / fork_template / "
                     "update_template / delete_template / add_row / update_row / "
                     "delete_row / add_col / update_col / delete_col / set_cells；"
                     "字段见工具说明。**不允许出现这些字段以外的任何字段**。"),
        min_length=1, max_length=MAX_OPERATIONS)],
    reason: Annotated[str, Field(
        description="变更依据（你给出的说明，不是系统校验结论）。",
        min_length=1, max_length=500)],
    expected_digests: Annotated[Optional[dict[str, str]], Field(
        description=("可选的结构指纹表：{模板编码: 你读到的 structure_digest}。"
                     "带上就逐个比对 —— 对不上说明你读完之后有人改过这张表，"
                     "整批拒绝，不会盖掉人家的改动。"),
        default=None)] = None,
) -> ReportModifyResult:
    """改报表模板。

    改完**直接落库**，不需要二次审批。对外说明见装饰器上的 ``_DESC_MODIFY``。
    """
    tc = current_tool_context(ctx)
    book = require_book(tc, book_id)
    # 三道闸：全局开关 → 令牌是本人现在在用的那枚 → 账套 OWNER 角色。
    _require_writes_enabled()
    require_write_capability(tc.db, tc.principal, subject="改动报表")
    user = tc.db.get(SysUser, tc.principal.user_id)
    if user is None:  # pragma: no cover - 令牌校验时已确认用户存在
        raise McpNotFoundError("账套不存在")
    # 角色门禁与网页端**同一套**判定（服务层那一份），在**写事务内**判 ——
    # 免得「判的时候有权限、写的時候没有」这种两套读数。
    # 动作校验在碰库之前做完（字段、多余字段、必填字段）。
    ops = [_check_op(i, op) for i, op in enumerate(operations)]

    # 先归还 tool_context 的只读连接，再开独立写会话，避免单 worker 小连接池嵌套耗尽。
    target_book_id = book.id
    target_user_id = user.id
    tc.release_db()

    db = SessionLocal()
    structure_digests: dict[str, str] = {}
    try:
        _apply_statement_timeout(db)
        book_row = db.get(Book, target_book_id)
        user_row = db.get(SysUser, target_user_id)
        if book_row is None or user_row is None:  # pragma: no cover - 防御
            raise McpNotFoundError("账套不存在")
        design_ctx = design_service.ReportCtx(db=db, book=book_row,
                                               user=user_row, reason=reason)
        link = design_service.require_template_write(db, user_row, book_row.id)
        if getattr(link, "archived", False):
            raise McpForbiddenError("该账套已收起，MCP 不提供改报表入口")
        _check_digests(design_ctx, ops, expected_digests)
        for i, op in enumerate(ops):
            if op.get("action") == "delete_template" and i != len(ops) - 1:
                raise McpBadRequest(
                    f"第 {i + 1} 个动作是 delete_template，后面不能再有动作 —— "
                    "删表请单独提交一次，后面的动作按新表重新读一次再发")
        applied = [_apply_op(design_ctx, op, i) for i, op in enumerate(ops)]
        # 计算本次改动后各存续模板的最新结构指纹，方便连续改表直接带入 expected_digests。
        deleted_codes = {
            (op.get("template_code") or r.get("template_code") or r.get("code"))
            for op, r in zip(ops, applied) if r.get("action") == "delete_template"
        }
        touched_codes: list[str] = []
        for op, r in zip(ops, applied):
            code = r.get("template_code") or r.get("code") or op.get("template_code")
            if code and code not in deleted_codes and code not in touched_codes:
                touched_codes.append(code)
        for code in touched_codes:
            try:
                tpl = design_service.resolve_template(db, book_row.id, code)
                structure_digests[code] = design_service.structure_digest(
                    design_service.design_of(db, tpl))
            except design_service.ReportDesignError:
                continue
        db.commit()
    except design_service.ReportDesignError as exc:
        db.rollback()
        raise _domain_error(exc) from None
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    forked = [r for r in applied if r.get("forked")]
    # 「已落库、同一事务」是**静态口径**，工具说明里写着；``notes`` 只留这次
    # 调用特有的事实 —— 复制了哪几张内置表、牵走了哪几处公式引用。
    notes: list[str] = []
    if forked:
        notes.append(
            f"本次有 {len(forked)} 张内置表先复制到本账套再改（forked=true），"
            "别的账套仍是原版。")
    # 「公式被改了」是**静默**的：报表照常渲染出一个数，看不出合计少了一块。
    # 所以有几处被牵走，必须在这里说出来（审计 P1-13 的尾巴）。
    dropped = [item for r in applied for item in (r.get("references_dropped") or [])]
    if dropped:
        notes.append(
            f"**有 {len(dropped)} 处公式原本指向被删掉的行/列，公式已经跟着改了**"
            "（单地址 ⇒ 按 0 计算；区域 ⇒ 区间收缩，改完的公式里不会有 0）—— "
            "逐格列在 applied[].references_dropped 里，照着 before/after 看；"
            "row_no/col_no 是**那一步动作之后**的位置，一批里还有插删时以最后"
            "重读到的为准。**这些合计的口径变了，请向用户说明并复核。**")
    tc.count(len(applied))
    return envelope(ReportModifyResult, caliber="report_change", notes=notes,
                    applied=applied, structure_digests=structure_digests)


def register(server) -> None:
    """把这一组工具注册到 MCP 服务上。

    **说明文字一律取函数 docstring**（装饰器上的常量）—— 不在这里另写一份。
    """
    add_readonly_tool(server, get_report_design, name="get_report_design",
                      title="读报表结构")
    add_write_tool(server, modify_report, name="modify_report",
                   title="改报表")


__all__ = ["get_report_design", "modify_report", "register"]
