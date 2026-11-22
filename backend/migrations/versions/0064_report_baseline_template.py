"""报表打印模板基线：把设计器里调好的那份报表版式内置为系统基线（2026-11-22）

Revision ID: 0064_report_baseline_template
Revises: 0063_plugin_platform_removal
Create Date: 2026-11-22

**为什么要有这一条。** 报表（资产负债表 / 利润表 …）一直**没有**基线模板：
「科目余额表 / 报表还没有基线模板」在前端 ``showBuiltinTemplate`` 里写着，
出厂的报表版式只存在于后端 ``DEFAULT_TEMPLATES["REPORT"]`` 那份硬编码里。
于是用户在设计器里调好的版式（现在这张：横向 A4、上边距 10、标题 21pt、
不重复表头、页眉只印「单位名称 / 期末日期 / 单位」）只活在那一个账套里 ——
换个账套、换台机器、重新初始化，报表又回到出厂那份纵向的小标题版式。

所以这份内容以 ``book_id IS NULL AND user_id IS NULL`` 落库，成为**系统基线**：
每个账套都看得见、都默认用它。与凭证基线（0022）同一套层级语义 —— 谁改了它，
改动落成 ``user_id = 当前用户`` 的私有副本，基线本身一个字节都不动。

**只补缺，不覆盖；能在原地提升就不新建。** 三条按顺序：

1. 已经有同名的全局报表基线 → 整条跳过（存量库里那份可能是用户后来又调过的，
   按回出厂值就是一次静默丢数据）；
2. 有同名的账套级报表模板 → **原地提升成基线**（``book_id = NULL``），
   而不是再插一行 —— 否则设计器下拉里会出现两个同名同内容的「默认模板」，
   用户得分清用哪个。提升时**不改内容**：那正是用户调好的那一份，
   这里的内置内容只用于全新安装（第 3 条）；
3. 都没有 → 插入。

``form_no`` 不再写进基线：渲染器已经不读它了（用户 2026-11-22 要求去掉纸上的
「会小企01表」，见 ``printing/template.py::_form_header_html``）。
"""
import json

import sqlalchemy as sa
from alembic import op

revision = "0064_report_baseline_template"
down_revision = "0063_plugin_platform_removal"
branch_labels = None
depends_on = None

#: 基线名。沿用用户在设计器里那份的名字 —— 提升之后下拉里还是这一条，
#: 只是层级从「本账套」变成了「系统基线」。
NAME = "默认模板"

#: 报表版式（2026-11-22 用户在本地设计器里调好的那一份）。
#:
#: **必须与 ``app.printing.template.DEFAULT_TEMPLATES["REPORT"]`` 一模一样**
#: —— 两边各说各话的话，同一张报表换个环境（有没有基线行）就变了样。
#: ``tests/test_print_report_baseline.py`` 钉着这一条。
#:
#: 列是占位：报表真正的列由报表模板的列决定（见 ``api/printing.py`` 的
#: REPORT 分支），这里只留一列占位让 ``validate_template`` 有东西可归一化。
CONTENT = r"""
{
  "paper": "A4",
  "orientation": "landscape",
  "margins": {"top": 10, "right": 12, "bottom": 15, "left": 12},
  "title": {"text": "财务报表", "size": 21, "bold": true, "align": "center"},
  "subtitle": {"text": " ", "size": 11, "align": "center"},
  "font": {"family": "宋体", "size": 10},
  "show": {"period": true, "page_no": true},
  "columns": [{"key": "label", "label": "项　目", "width": 100, "align": "left"}],
  "header": {"unit_label": "单位名称", "unit": "单位：元"},
  "meta": {"company": false, "book": false, "period": false, "remark": false,
           "cashier": false, "checker": false, "date": false,
           "accountant": false, "voucher_no": false, "attachments": false},
  "footer": {"text": "", "show_page_no": true,
             "format": "第 {page} 页　共 {total} 页"},
  "body": {"repeat_header": false, "border": true}
}
"""

CONTENT_JSON = json.dumps(json.loads(CONTENT), ensure_ascii=False)


def upgrade():
    bind = op.get_bind()
    # 1. 已有同名全局基线：什么都不做。
    if bind.execute(sa.text(
            "SELECT 1 FROM print_template "
            "WHERE scope = 'REPORT' AND name = :name AND book_id IS NULL"),
            {"name": NAME}).first():
        return
    # 2. 同名账套级模板：原地提升（只取一行，免得多个账套各提升一条）。
    #    内容一个字不动 —— 那就是用户调好的版式；本文件里的 CONTENT 只给
    #    全新安装（第 3 条）用。
    promoted = bind.execute(sa.text(
        "UPDATE print_template SET book_id = NULL, user_id = NULL, "
        "       is_default = TRUE, updated_at = now() "
        "WHERE id = (SELECT id FROM print_template "
        "            WHERE scope = 'REPORT' AND name = :name "
        "              AND book_id IS NOT NULL "
        "            ORDER BY id LIMIT 1) "
        "RETURNING id"), {"name": NAME}).first()
    if promoted:
        print(f"0064: 报表模板「{NAME}」提升为系统基线（id={promoted[0]}）")
        return
    # 3. 都没有：插入。
    bind.execute(sa.text(
        "INSERT INTO print_template "
        "(book_id, scope, name, paper, content, is_default, remark, "
        " created_at, updated_at) "
        "VALUES (NULL, 'REPORT', :name, 'A4', CAST(:content AS jsonb), "
        "        TRUE, '', now(), now())"),
        {"name": NAME, "content": CONTENT_JSON})
    print(f"0064: 补上报表基线模板「{NAME}」")


def downgrade():
    bind = op.get_bind()
    # 只删「还是出厂内容」的那一行：被人改过的那份属于用户。
    bind.execute(sa.text(
        "DELETE FROM print_template "
        "WHERE scope = 'REPORT' AND name = :name AND book_id IS NULL "
        "AND content = CAST(:content AS jsonb)"),
        {"name": NAME, "content": CONTENT_JSON})
