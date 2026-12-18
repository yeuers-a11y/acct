"""发票识别的三处修复：方向判定、科目规则匹配、解析层的公司名提取。

生产上两批导入出过两类问题：①「没有命中科目规则」；②「无法根据账套税号判断
进项/销项」。排查下来是三处缺陷：

1. **方向只认一个税号精确相等**。
   一个账套里可能有多个主体开票（母公司与子公司共用一本账），配置里只填一个
   税号时，另一家的票一律判不出方向，整批卡在「无法根据账套税号判断进项/销项」
   上，只能一张张手选；票面税号解析错了也一样。现在按可靠程度排三档：
   **税号（可配多个）→ 单位名称（账套自己的名字）→ 对方单位在这个账套里的角色**。
   三档都判不出来才 UNKNOWN —— 那是真的看不出来，交给用户选，**不猜**。
   角色那一档只看**对方单位命中的 SELLER 规则指向什么科目**：指向收入类科目
   ⇒ 对方是客户 ⇒ 我方是销方（销项）；指向费用类科目 ⇒ 对方是供应商 ⇒ 我方是
   购方（进项）。**ITEM 规则不参与** —— 项目指向费用科目是常事，从它推出
   「对方是供应商」会把销项票判成进项。
2. **规则匹配是纯名字子串匹配**。票面上的单位名带不带「市」「区」不一定，
   同一个税号在不同票上印的名字也不一定。现在加两条兜底：去掉行政区划用字
   再比一次，以及拿**同一个税号**在票面上出现过的其他名字（别名）再试一次。
   别名是**按税号**建的 —— 名字相近但税号不同的两个单位不许互相配上。
3. **解析层把栏目标题当成了公司名**。「统一社会信用代码」「纳税人识别号」这两行
   常卡在税号行上面，被当成公司名候选，真正的公司名反而被挤掉（生产上 661 张里
   有 18 张的对方单位变成了这一串标签）。同时「名称：某某有限公司」的前缀要被
   剥掉 —— 前缀不是名字的一部分。

判据都写在这里了：改的时候别把「判不出就不猜」「别名按税号建」这两条改了。
"""
from __future__ import annotations

import pytest

from app.invoice import service
from app.invoice.text_parser import extract_meta
from app.models import InvoiceBatch, InvoiceRecord, InvoiceRule

#: 本方的税号。**第一个**是配置里常用的那个，第二个是同一个账套里的另一个主体。
#:
#: 两个 18 位税号加一个逗号是 37 位 —— ``invoice_config.taxpayer_id`` 那一列
#: 原来只有 32 位，**存不进去**（迁移 0052 放宽到 128 位了）。
OWN_TAX_ID = "91420100MA1234567X"
SECOND_TAX_ID = "91420100MA7654321Y"
#: 对方（跟我方没关系）的税号。
OTHER_TAX_ID = "91310000MA0000000X"
#: 第三个既不是我方、也不是配置里那两个主体的税号 —— 用来验证「认得出哪些」。
THIRD_TAX_ID = "91310000MA9999999Z"
#: 名字相近但**税号不同**的两个单位（防误配那条用）。
JINJI_A_TAX_ID = "91350100MA1111111X"
JINJI_B_TAX_ID = "91350100MA2222222Y"
#: 同一个税号在票面上印过的两个名字（别名那条用）。
HAIHI_TAX_ID = "91350626MADY3CR617"


def _config(db, book, subjects, **overrides):
    payload = {
        "taxpayer_id": OWN_TAX_ID,
        "output_tax_subject_id": subjects["22210106"].id,
        "input_credit_subject_id": subjects["1002"].id,
        "output_debit_subject_id": subjects["1002"].id,
    }
    payload.update(overrides)
    return service.save_config(db, book.id, payload)


def _make_record(db, book, *, lines, invoice_no="24417000000099999999",
                 invoice_type="UNKNOWN", buyer="某购买方有限公司", buyer_tax=OTHER_TAX_ID,
                 seller="某销售方有限公司", seller_tax=OTHER_TAX_ID,
                 total="106.00", base="100.00", tax="6.00", page_index=0, batch=None):
    """造一张发票记录。

    ``invoice_type`` 默认给 **UNKNOWN** —— 方向要交给**自动判定**去判，
    预置一个方向就等于把要测的那一步绕过去了。
    """
    if batch is None:
        batch = InvoiceBatch(book_id=book.id, filename="造出来的.pdf", file_path="",
                              status="PENDING", total=1, created_by="tester")
        db.add(batch)
        db.flush()
    record = InvoiceRecord(
        batch_id=batch.id, book_id=book.id, page_index=page_index,
        invoice_no=invoice_no, invoice_type=invoice_type, status="PENDING",
        payload={
            "meta": {
                "invoice_no": invoice_no, "issue_date": "2026-10-01",
                "seller_name": seller, "seller_tax_id": seller_tax,
                "buyer_name": buyer, "buyer_tax_id": buyer_tax,
                "total_excl_tax": base, "total_tax": tax, "total_incl_tax": total,
            },
            "lines": lines,
        },
    )
    db.add(record)
    db.flush()
    return batch, record


def _line(name, amount, tax="0.00", display=None):
    return {"name": name, "display_name": display if display is not None else name,
            "amount": amount, "tax": tax, "tax_rate": "6%"}


def _rule(db, book, admin_user, **payload):
    service.create_rule(db, book.id, admin_user, payload)
    return db.query(InvoiceRule).all()


def _preview(db, book, batch, rules=()):
    return service._build_preview(db, batch, list(rules),
                                  service.get_config(db, book.id), {})


def _entries(preview):
    return preview["resolution"]["entries"]


@pytest.mark.parametrize("dirty_payload", [
    "不是对象",
    {
        "meta": "不是对象",
        "lines": "不是数组",
        "resolution": "不是对象",
    },
])
def test_快照结构脏数据预览能重算(db, book, dirty_payload):
    """打开批次会自动重算预览；损坏快照要按空内容收口，不能再 500。"""
    batch, record = _make_record(
        db, book, lines=[_line("*办公用品*打印纸", "100.00", "6.00")])
    record.payload = dirty_payload
    db.flush()

    previews, _ready, _errors = _preview(db, book, batch)

    assert len(previews) == 1, previews
    assert previews[0]["meta"] == {}, previews[0]
    assert previews[0]["lines"] == [], previews[0]
    assert previews[0]["resolution"]["entries"] == [], previews[0]


# ------------------------------------------------- 一、方向：多个本方税号 / 名称


def test_配了两个本方税号_第二个主体的销项票也判成销项(db, book, subjects, admin_user):
    """一个账套里两个主体开票，只配一个税号时另一家的票判不出方向。

    这里配置里填两个税号（逗号分隔），第二个主体的**销方**是本方 ⇒ 销项。
    """
    _config(db, book, subjects, taxpayer_id=f"{OWN_TAX_ID},{SECOND_TAX_ID}")
    # 用 ITEM 规则配项目 —— ITEM 规则**不参与**方向反推，所以这里判成销项
    # 只可能是因为税号认出了本方。
    rules = _rule(db, book, admin_user, match_type="ITEM", invoice_type="BOTH",
                  keyword="房屋租赁", subject_id=subjects["5001"].id, priority=0, active=True)
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000001",
        buyer="某客户有限公司", buyer_tax=OTHER_TAX_ID,
        seller="母公司有限公司", seller_tax=SECOND_TAX_ID,
        lines=[_line("*生产生活服务*房屋租赁", "100.00", "6.00")])

    previews, ready, errors = _preview(db, book, batch, rules)

    assert previews[0]["invoice_type"] == "OUTPUT", previews[0]
    assert ready == 1 and errors == 0, previews[0]["errors"]
    # 销项才有税额科目 —— 判成进项就不会有这一条贷方。
    assert any(e["subject_id"] == subjects["22210106"].id and e["direction"] == "CREDIT"
               for e in _entries(previews[0])), _entries(previews[0])


def test_配了两个本方税号_第三个税号仍然判不出方向(db, book, subjects, admin_user):
    """认的是**配了的**那两个税号，不是「看着像税号就认」。"""
    _config(db, book, subjects, taxpayer_id=f"{OWN_TAX_ID},{SECOND_TAX_ID}")
    rules = _rule(db, book, admin_user, match_type="ITEM", invoice_type="BOTH",
                  keyword="房屋租赁", subject_id=subjects["5001"].id, priority=0, active=True)
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000002",
        buyer="某客户有限公司", buyer_tax=OTHER_TAX_ID,
        seller="第三方有限公司", seller_tax=THIRD_TAX_ID,
        lines=[_line("*生产生活服务*房屋租赁", "100.00", "6.00")])

    previews, _, _ = _preview(db, book, batch, rules)

    assert previews[0]["invoice_type"] == "UNKNOWN", previews[0]
    assert any("无法根据账套税号判断进项/销项" in e for e in previews[0]["errors"]), \
        previews[0]["errors"]


def test_税号认不出_票面名字是账套自己_判成进项(db, book, subjects, admin_user):
    """税号对不上（关联公司开的票、票面税号解析错了），但名字是账套自己的。

    名字是判据 —— 不然这类票只能一张张手选方向。
    """
    _config(db, book, subjects)
    rules = _rule(db, book, admin_user, match_type="ITEM", invoice_type="BOTH",
                  keyword="办公用品", subject_id=subjects["560201"].id, priority=0, active=True)
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000003",
        buyer=book.company_name, buyer_tax=OTHER_TAX_ID,
        seller="某供应商有限公司", seller_tax=THIRD_TAX_ID,
        lines=[_line("*办公用品*打印纸", "100.00", "6.00")])

    previews, ready, errors = _preview(db, book, batch, rules)

    assert previews[0]["invoice_type"] == "INPUT", previews[0]
    assert ready == 1 and errors == 0, previews[0]["errors"]
    debit = next(e for e in _entries(previews[0]) if e["direction"] == "DEBIT")
    assert debit["subject_id"] == subjects["560201"].id, _entries(previews[0])


def test_税号认不出_票面名字是账套自己_判成销项(db, book, subjects, admin_user):
    """同一条判据的另一半：我方是销方 ⇒ 销项。"""
    _config(db, book, subjects)
    rules = _rule(db, book, admin_user, match_type="ITEM", invoice_type="BOTH",
                  keyword="房屋租赁", subject_id=subjects["5001"].id, priority=0, active=True)
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000004",
        buyer="某客户有限公司", buyer_tax=OTHER_TAX_ID,
        seller=book.company_name, seller_tax=THIRD_TAX_ID,
        lines=[_line("*生产生活服务*房屋租赁", "100.00", "6.00")])

    previews, ready, errors = _preview(db, book, batch, rules)

    assert previews[0]["invoice_type"] == "OUTPUT", previews[0]
    assert ready == 1 and errors == 0, previews[0]["errors"]
    credit = next(e for e in _entries(previews[0])
                  if e["direction"] == "CREDIT" and e["subject_id"] == subjects["5001"].id)
    assert credit["amount"] == "100.00", _entries(previews[0])


# --------------------------------------------- 二、方向：按对方单位在账套里的角色


def test_对方命中收入类科目且是购方_判成销项(db, book, subjects, admin_user):
    """对方单位命中的 SELLER 规则指向**收入类科目**（损益且贷方）⇒ 对方是客户。

    对方是客户 ⇒ 我方是销方 ⇒ 销项。
    """
    _config(db, book, subjects)
    # 5001 主营业务收入：category=PROFIT、direction=CREDIT —— 收入类。
    rules = _rule(db, book, admin_user, match_type="SELLER", invoice_type="BOTH",
                  keyword="某客户有限公司", subject_id=subjects["5001"].id,
                  priority=0, active=True)
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000005",
        buyer="某客户有限公司", buyer_tax=OTHER_TAX_ID,
        seller="某供应商有限公司", seller_tax=THIRD_TAX_ID,
        lines=[_line("*生产生活服务*房屋租赁", "100.00", "6.00")])

    previews, ready, errors = _preview(db, book, batch, rules)

    assert previews[0]["invoice_type"] == "OUTPUT", previews[0]
    assert ready == 1 and errors == 0, previews[0]["errors"]
    revenue = next(e for e in _entries(previews[0])
                   if e["direction"] == "CREDIT" and e["subject_id"] == subjects["5001"].id)
    assert revenue["summary"] == "*生产生活服务*房屋租赁", revenue


def test_对方命中费用类科目且是销方_判成进项(db, book, subjects, admin_user):
    """对方单位命中的 SELLER 规则指向**费用类科目**（损益且借方）⇒ 对方是供应商。

    对方是供应商 ⇒ 我方是购方 ⇒ 进项。
    """
    _config(db, book, subjects)
    # 560201 开办费：category=PROFIT、direction=DEBIT —— 费用类。
    rules = _rule(db, book, admin_user, match_type="SELLER", invoice_type="BOTH",
                  keyword="某供应商有限公司", subject_id=subjects["560201"].id,
                  priority=0, active=True)
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000006",
        buyer="某客户有限公司", buyer_tax=OTHER_TAX_ID,
        seller="某供应商有限公司", seller_tax=THIRD_TAX_ID,
        lines=[_line("*办公用品*打印纸", "100.00", "6.00")])

    previews, ready, errors = _preview(db, book, batch, rules)

    assert previews[0]["invoice_type"] == "INPUT", previews[0]
    assert ready == 1 and errors == 0, previews[0]["errors"]
    cost = next(e for e in _entries(previews[0])
                if e["direction"] == "DEBIT" and e["subject_id"] == subjects["560201"].id)
    assert cost["amount"] == "106.00", _entries(previews[0])


def test_项目规则不能反推方向_仍然是未知(db, book, subjects, admin_user):
    """**ITEM 规则不参与方向反推**（防回归：把销项票判成进项）。

    对方单位的名字里带着项目关键词（「…服务…」「…咨询…」），而这两个关键词
    各自有一条指向费用/收入科目的 ITEM 规则。若 ITEM 规则也参与角色推断，
    这张票就会被判成进项（费用那条）或销项（收入那条）—— 两边都是猜的。
    """
    _config(db, book, subjects)
    rules = _rule(db, book, admin_user, match_type="ITEM", invoice_type="BOTH",
                  keyword="服务", subject_id=subjects["560201"].id, priority=0, active=True)
    rules = _rule(db, book, admin_user, match_type="ITEM", invoice_type="BOTH",
                  keyword="咨询", subject_id=subjects["5001"].id, priority=0, active=True)
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000007",
        buyer="泉州客户服务有限公司", buyer_tax=OTHER_TAX_ID,
        seller="某设备租赁有限公司", seller_tax=THIRD_TAX_ID,
        lines=[_line("*电信服务*月租", "100.00", "6.00")])

    previews, _, _ = _preview(db, book, batch, rules)

    assert previews[0]["invoice_type"] == "UNKNOWN", previews[0]
    assert any("无法根据账套税号判断进项/销项" in e for e in previews[0]["errors"]), \
        previews[0]["errors"]


def test_项目规则指向收入类也不能反推方向_仍然是未知(db, book, subjects, admin_user):
    """同上，但对方命中的是指向**收入类**科目的 ITEM 规则 —— 也不能反推成销项。"""
    _config(db, book, subjects)
    rules = _rule(db, book, admin_user, match_type="ITEM", invoice_type="BOTH",
                  keyword="咨询", subject_id=subjects["5001"].id, priority=0, active=True)
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000008",
        buyer="泉州企业管理咨询有限公司", buyer_tax=OTHER_TAX_ID,
        seller="某设备租赁有限公司", seller_tax=THIRD_TAX_ID,
        lines=[_line("*管理咨询*顾问费", "100.00", "6.00")])

    previews, _, _ = _preview(db, book, batch, rules)

    assert previews[0]["invoice_type"] == "UNKNOWN", previews[0]
    assert any("无法根据账套税号判断进项/销项" in e for e in previews[0]["errors"]), \
        previews[0]["errors"]


def test_两边都判不出_仍然是未知并报错(db, book, subjects, admin_user):
    """税号、名字、角色都判不出来 ⇒ UNKNOWN，预览里仍然**明说**判不出来。

    不能悄悄猜一个方向 —— 猜错了整张凭证的方向就反了。
    """
    _config(db, book, subjects)
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000009",
        buyer="某购买方有限公司", buyer_tax=OTHER_TAX_ID,
        seller="某销售方有限公司", seller_tax=THIRD_TAX_ID,
        lines=[_line("*办公用品*打印纸", "100.00", "6.00")])

    previews, ready, errors = _preview(db, book, batch)

    assert previews[0]["invoice_type"] == "UNKNOWN", previews[0]
    assert ready == 0 and errors == 1
    assert any("无法根据账套税号判断进项/销项，请在预览中选择" in e
               for e in previews[0]["errors"]), previews[0]["errors"]


# --------------------------------------------------- 三、规则匹配：名字 / 别名


def test_规则带市而票上不带_也能配上同一个科目(db, book, subjects, admin_user):
    """行政区划用字（省/市/区/县）带不带都一样 —— 去掉之后再比一次。

    两个方向各来一张票：规则带「市」票上不带、规则不带票上带，配的都是同一个科目。
    """
    _config(db, book, subjects)
    rules = _rule(db, book, admin_user, match_type="SELLER", invoice_type="BOTH",
                  keyword="泉州市锦基电子商务有限公司", subject_id=subjects["5001"].id,
                  priority=0, active=True)
    rules = _rule(db, book, admin_user, match_type="SELLER", invoice_type="BOTH",
                  keyword="泉州锦基物业管理有限公司", subject_id=subjects["5001"].id,
                  priority=0, active=True)
    batch = InvoiceBatch(book_id=book.id, filename="造出来的.pdf", file_path="",
                          status="PENDING", total=2, created_by="tester")
    db.add(batch)
    db.flush()
    # 规则带「市」、票上不带。
    _make_record(db, book, batch=batch, page_index=0, invoice_no="24417000000090000010",
                 buyer="泉州锦基电子商务有限公司", buyer_tax=OTHER_TAX_ID,
                 seller=book.company_name, seller_tax=THIRD_TAX_ID,
                 lines=[_line("*生产生活服务*房屋租赁", "100.00", "6.00")])
    # 规则不带「市」、票上带。
    _make_record(db, book, batch=batch, page_index=1, invoice_no="24417000000090000011",
                 buyer="泉州市锦基物业管理有限公司", buyer_tax=OTHER_TAX_ID,
                 seller=book.company_name, seller_tax=THIRD_TAX_ID,
                 lines=[_line("*生产生活服务*房屋租赁", "100.00", "6.00")])

    previews, ready, errors = _preview(db, book, batch, rules)

    assert ready == 2 and errors == 0, [p["errors"] for p in previews]
    for preview in previews:
        assert preview["invoice_type"] == "OUTPUT", preview
        assert any(e["subject_id"] == subjects["5001"].id and e["direction"] == "CREDIT"
                   for e in _entries(preview)), _entries(preview)


def test_同一个税号的另一个名字_靠别名也配得上同一个科目(db, book, subjects, admin_user):
    """同一个税号在不同票上印了不同的名字，规则只写了其中一个。

    别名表是**按税号**从本账套已有的发票里扫出来的 —— 所以先放一条历史发票：
    对方名称与待测记录不同、**税号相同**。
    """
    _config(db, book, subjects)
    rules = _rule(db, book, admin_user, match_type="SELLER", invoice_type="BOTH",
                  keyword="漳州嗨嗨信息科技有限公司", subject_id=subjects["560201"].id,
                  priority=0, active=True)
    # 历史发票：同一个税号，另一个名字（挂同一个账套，别名表是按账套扫的）。
    _make_record(db, book, invoice_no="24417000000090000012",
                 buyer=book.company_name, buyer_tax=OWN_TAX_ID,
                 seller="漳州嗨嗨信息科技有限公司", seller_tax=HAIHI_TAX_ID,
                 lines=[_line("*技术服务*服务费", "100.00", "6.00")])
    db.flush()
    # 待测发票：同一个税号，**另一个**名字。
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000013",
        buyer=book.company_name, buyer_tax=OWN_TAX_ID,
        seller="福建嗨嗨信息科技有限公司", seller_tax=HAIHI_TAX_ID,
        lines=[_line("*技术服务*服务费", "100.00", "6.00")])

    previews, ready, errors = _preview(db, book, batch, rules)

    assert previews[0]["invoice_type"] == "INPUT", previews[0]
    assert ready == 1 and errors == 0, previews[0]["errors"]
    cost = next(e for e in _entries(previews[0])
                if e["direction"] == "DEBIT" and e["subject_id"] == subjects["560201"].id)
    assert cost["amount"] == "106.00", _entries(previews[0])


def test_名字相近但税号不同_不得互相配上(db, book, subjects, admin_user):
    """反向防误配：名字相近的**两个单位**，税号不同就不许互相配上。

    「泉州锦基电子商务有限公司」与「泉州锦基物业管理有限公司」只差三个字 ——
    别名表是**按税号**建的，所以两者不会互相污染。
    """
    _config(db, book, subjects)
    rules = _rule(db, book, admin_user, match_type="SELLER", invoice_type="BOTH",
                  keyword="泉州锦基电子商务有限公司", subject_id=subjects["5001"].id,
                  priority=0, active=True)
    # 历史发票：规则里那个单位，税号是 JINJI_A。
    _make_record(db, book, invoice_no="24417000000090000014",
                 buyer="泉州锦基电子商务有限公司", buyer_tax=JINJI_A_TAX_ID,
                 seller="泉州锦基物业管理有限公司", seller_tax=JINJI_B_TAX_ID,
                 lines=[_line("*生产生活服务*房屋租赁", "100.00", "6.00")])
    db.flush()
    # 待测发票：名字相近的**另一个**单位，税号 JINJI_B。
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000015",
        buyer="泉州锦基物业管理有限公司", buyer_tax=JINJI_B_TAX_ID,
        seller=book.company_name, seller_tax=THIRD_TAX_ID,
        lines=[_line("*生产生活服务*房屋租赁", "100.00", "6.00")])

    previews, _, errors = _preview(db, book, batch, rules)

    assert previews[0]["invoice_type"] == "OUTPUT", previews[0]
    assert any("没有命中科目规则" in e for e in previews[0]["errors"]), previews[0]["errors"]
    assert not any(e["subject_id"] == subjects["5001"].id for e in _entries(previews[0])), \
        _entries(previews[0])


def test_规则冲突仍然是冲突_不是没命中(db, book, subjects, admin_user):
    """同优先级两个规则指向不同科目是**配错了**，不能被兜底科目悄悄盖住。

    配了兜底科目也照样报冲突 —— 兜底只兜「用户还没配」，不兜「配重了」。
    """
    _config(db, book, subjects, input_fallback_subject_id=subjects["560207"].id)
    rules = _rule(db, book, admin_user, match_type="SELLER", invoice_type="BOTH",
                  keyword="某供应商有限公司", subject_id=subjects["560201"].id,
                  priority=0, active=True)
    rules = _rule(db, book, admin_user, match_type="SELLER", invoice_type="BOTH",
                  keyword="某供应商有限公司", subject_id=subjects["560202"].id,
                  priority=0, active=True)
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000016",
        buyer=book.company_name, buyer_tax=OWN_TAX_ID,
        seller="某供应商有限公司", seller_tax=THIRD_TAX_ID,
        lines=[_line("*办公用品*打印纸", "100.00", "6.00")])

    previews, ready, errors = _preview(db, book, batch, rules)

    assert ready == 0 and errors == 1
    assert any("多条同优先级规则命中不同科目" in e for e in previews[0]["errors"]), \
        previews[0]["errors"]
    assert not any("没有命中科目规则" in e for e in previews[0]["errors"]), previews[0]["errors"]
    # 兜底没有顶上来：这一行既没有科目，也不是「兜底科目」。
    line = previews[0]["resolution"]["line_resolution"][0]
    assert line["subject_id"] is None and line["fallback"] is False, line


# ------------------------------------------------------- 四、解析层：公司名提取

#: 版式：栏目标题「统一社会信用代码 ：」「纳税人识别号 ：」各占一行，
#: 且**卡在税号行上面** —— 它们离税号比公司名更近，不剔掉就会把公司名挤掉。
#: 「名称：」前缀也要剥掉。
LABEL_PAGE_TEXT = """电子发票（普通发票） 发票号码：
开票日期：
购
买
方
信
息
统一社会信用代码/纳税人识别号：
销
售
方
信
息
统一社会信用代码/纳税人识别号：
名称： 名称：
项目名称 规格型号 单 位 数 量 单 价 金 额 税率/征收率 税 额
合 计
价税合计（大写） （小写）
备
注
开票人：
26357000000144463158
2026年05月08日
名称：测试购买方有限公司
统一社会信用代码 ：
91420100MA1234567X
名称：测试电信服务有限公司
纳税人识别号 ：
9135050075736499XL
¥199.50 *
壹佰玖拾玖圆伍角整 ¥199.50
张三
张三
*电信服务*电信服务 无 项 1 199.5 199.50 * *
"""


def test_栏目标题行不当成公司名_名称前缀被剥掉():
    """「统一社会信用代码 ：」「纳税人识别号 ：」不得被当成公司名。

    这两行卡在税号行上面，离税号比公司名更近 —— 当成公司名候选的话，
    对方单位就变成了这一串标签（生产上 661 张里有 18 张）。
    """
    meta = extract_meta(LABEL_PAGE_TEXT)

    assert meta.buyer_name == "测试购买方有限公司", meta.buyer_name
    assert meta.seller_name == "测试电信服务有限公司", meta.seller_name
    assert "统一社会信用代码" not in meta.buyer_name, meta.buyer_name
    assert "纳税人识别号" not in meta.seller_name, meta.seller_name


def test_标签和公司名挤在一行_名字也保得住():
    """「XX公司 统一社会信用代码 ：」挤在一行时，标签之前的那一段要保住。"""
    text = LABEL_PAGE_TEXT.replace(
        "名称：测试购买方有限公司\n统一社会信用代码 ：",
        "名称：测试购买方有限公司 统一社会信用代码 ：")

    meta = extract_meta(text)

    assert meta.buyer_name == "测试购买方有限公司", meta.buyer_name


# --------------------------------------------------- 五、方向的优先级：谁说了算


def test_上次判定的方向不被自动判定盖掉(db, book, subjects, admin_user):
    """记录里存着 OUTPUT（税号说「我方是购方」），**存着的那个赢**。

    用户在预览里判过、改过的方向，系统不悄悄翻回去 —— 要改就人工改，
    改完存成人工指定（那条优先级最高）。
    """
    _config(db, book, subjects)
    rules = _rule(db, book, admin_user, match_type="SELLER", invoice_type="OUTPUT",
                  keyword="某客户有限公司", subject_id=subjects["5001"].id,
                  priority=0, active=True)
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000017", invoice_type="OUTPUT",
        buyer="某客户有限公司", buyer_tax=OWN_TAX_ID,   # 税号说「我方是购方」
        seller="某供应商有限公司", seller_tax=THIRD_TAX_ID,
        lines=[_line("*生产生活服务*房屋租赁", "100.00", "6.00")])

    previews, ready, errors = _preview(db, book, batch, rules)

    assert previews[0]["invoice_type"] == "OUTPUT", previews[0]
    assert ready == 1 and errors == 0, previews[0]["errors"]
    # 依据要标出来：这个方向不是按现在的税号判的。
    assert previews[0]["resolution"]["direction_source"] == "SAVED", \
        previews[0]["resolution"]["direction_source"]


def test_人工指定的方向最优先(db, book, subjects, admin_user):
    """人工指定的进项/销项，压过自动判定也压过上次判定的。"""
    _config(db, book, subjects)
    rules = _rule(db, book, admin_user, match_type="SELLER", invoice_type="OUTPUT",
                  keyword="某客户有限公司", subject_id=subjects["5001"].id,
                  priority=0, active=True)
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000018", invoice_type="INPUT",
        buyer="某客户有限公司", buyer_tax=THIRD_TAX_ID,
        seller="某供应商有限公司", seller_tax=THIRD_TAX_ID,
        lines=[_line("*生产生活服务*房屋租赁", "100.00", "6.00")])
    db.flush()
    # 人工在预览里指定了 OUTPUT —— 存在这张票上次落库的覆盖项里
    # （``payload.resolution.overrides``，见 :func:`_persisted_overrides`）。
    batch.invoices[0].payload = {
        **(batch.invoices[0].payload or {}),
        "resolution": {"overrides": {"invoice_type": "OUTPUT"}},
    }

    previews, _, _ = _preview(db, book, batch, rules)

    assert previews[0]["invoice_type"] == "OUTPUT", previews[0]
    assert previews[0]["resolution"]["direction_source"] == "MANUAL", \
        previews[0]["resolution"]["direction_source"]


# ------------------------------------------ 六、同名往来科目：规则没配也能配上


def _named_account(db, book, name, *, code="6051", direction="CREDIT"):
    """在账套的科目表里建一个与对方单位**同名**的损益末级科目。

    生产上客户科目就是这样一个客户一个科目（500101xx），规则是另一遍手抄
    的活 —— 用户常先建了科目、忘了配规则。
    """
    from app.models import Subject

    subject = Subject(book_id=book.id, year=book.start_year, code=code, name=name,
                      category="PROFIT", direction=direction, is_leaf=True,
                      active=True, level=1, sort_no=0)
    db.add(subject)
    db.flush()
    return subject


def test_规则没配但账套有同名往来科目_也配得上(db, book, subjects, admin_user):
    """销项票的对方（购方）与账套里一个收入类科目**同名** ⇒ 用那个科目。

    没有规则、也不该报「没有命中科目规则」—— 科目早就建好了，只是规则没配。
    """
    _config(db, book, subjects)
    subject = _named_account(db, book, "某客户有限公司")
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000020",
        buyer="某客户有限公司", buyer_tax=OTHER_TAX_ID,
        seller=book.company_name, seller_tax=OWN_TAX_ID,
        lines=[_line("*生产生活服务*房屋租赁", "100.00", "6.00")])

    previews, ready, errors = _preview(db, book, batch, [])

    assert previews[0]["invoice_type"] == "OUTPUT", previews[0]
    assert ready == 1 and errors == 0, previews[0]["errors"]
    line = previews[0]["resolution"]["line_resolution"][0]
    assert line["subject_id"] == subject.id, line
    assert line["reason"] == "同名往来科目", line


def test_同名往来科目_方向对不上就不配(db, book, subjects, admin_user):
    """销项票只找**收入类**（贷方）的同名科目。

    对方恰好与一个**费用类**科目同名时不许拿它顶 —— 销项记到费用科目上，
    方向就是反的。
    """
    _config(db, book, subjects)
    _named_account(db, book, "某客户有限公司", code="6052", direction="DEBIT")
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000021",
        buyer="某客户有限公司", buyer_tax=OTHER_TAX_ID,
        seller=book.company_name, seller_tax=OWN_TAX_ID,
        lines=[_line("*生产生活服务*房屋租赁", "100.00", "6.00")])

    previews, _, errors = _preview(db, book, batch, [])

    assert errors == 1, previews[0]["errors"]
    assert any("没有命中科目规则" in e for e in previews[0]["errors"]), previews[0]["errors"]
    # 这一行没配上科目（分录不齐，整张票被标红，不会生成凭证）。
    assert previews[0]["resolution"]["line_resolution"][0]["subject_id"] is None


def test_同名往来科目_一个名字对两个编码_不猜(db, book, subjects, admin_user):
    """同一个名字对着**两个编码**是真歧义（两个科目重名），不猜，等用户配规则。"""
    _config(db, book, subjects)
    _named_account(db, book, "某客户有限公司", code="6051")
    _named_account(db, book, "某客户有限公司", code="6052")
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000022",
        buyer="某客户有限公司", buyer_tax=OTHER_TAX_ID,
        seller=book.company_name, seller_tax=OWN_TAX_ID,
        lines=[_line("*生产生活服务*房屋租赁", "100.00", "6.00")])

    previews, _, errors = _preview(db, book, batch, [])

    assert errors == 1, previews[0]["errors"]
    # 认不准就不配：这一行没有科目，整张票标红，不会乱记到其中一个上去。
    assert previews[0]["resolution"]["line_resolution"][0]["subject_id"] is None


def test_同名往来科目_认同税号的别名(db, book, subjects, admin_user):
    """同一个税号印过两个名字，科目按其中一个名字建的 —— 另一个名字也配得上。

    别名表按**税号**建（见 :func:`_counterparty_aliases`），名字相近但税号
    不同的单位不会互相污染。
    """
    _config(db, book, subjects)
    subject = _named_account(db, book, "福建嗨嗨信息科技有限公司")
    # 历史发票：同一个税号，科目里那个名字。
    _make_record(db, book, invoice_no="24417000000090000023",
                 buyer="福建嗨嗨信息科技有限公司", buyer_tax=HAIHI_TAX_ID,
                 seller=book.company_name, seller_tax=OWN_TAX_ID,
                 lines=[_line("*技术服务*服务费", "100.00", "6.00")])
    db.flush()
    # 待测发票：同一个税号，**另一个**名字。
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000024",
        buyer="漳州嗨嗨信息科技有限公司", buyer_tax=HAIHI_TAX_ID,
        seller=book.company_name, seller_tax=OWN_TAX_ID,
        lines=[_line("*技术服务*服务费", "100.00", "6.00")])

    previews, ready, errors = _preview(db, book, batch, [])

    assert ready == 1 and errors == 0, previews[0]["errors"]
    assert previews[0]["resolution"]["line_resolution"][0]["subject_id"] == subject.id


# ----------------------------------- 七、回归：上一次的「猜」不算数 / 税号带空格


def test_上次是猜的_现在有事实能判就用事实(db, book, subjects, admin_user):
    """上一次是**对方角色推断**出来的方向，这一次税号能判了 ⇒ 用税号判的。

    反过来的话：用户把「单位税号」填对了，方向却因为上一次猜错的结论一直
    沿用下去 —— 填对了也救不回来。
    """
    # 销项兜底科目：这张票的项目名没有规则，靠兜底走完分录（测的是方向）。
    _config(db, book, subjects, output_fallback_subject_id=subjects["5001"].id)
    batch, record = _make_record(
        db, book, invoice_no="24417000000090000025", invoice_type="INPUT",
        buyer="某客户有限公司", buyer_tax=OTHER_TAX_ID,
        seller=book.company_name, seller_tax=OWN_TAX_ID,
        lines=[_line("*生产生活服务*房屋租赁", "100.00", "6.00")])
    # 上一次预览留下的是**猜**的方向（COUNTERPARTY）。
    record.payload = {**record.payload,
                      "resolution": {"direction_source": "COUNTERPARTY"}}
    db.flush()

    previews, ready, errors = _preview(db, book, batch, [])

    assert previews[0]["invoice_type"] == "OUTPUT", previews[0]
    assert previews[0]["resolution"]["direction_source"] == "TAX_ID", \
        previews[0]["resolution"]["direction_source"]
    assert ready == 1 and errors == 0, previews[0]["errors"]


def test_我方名字命中规则关键词_不拿它反推方向(db, book, subjects, admin_user):
    """规则关键词命中**我方**单位名时，不许拿这条规则反推对方是谁。

    「测试公司」是我方名字的一部分，票面卖方的名字也带它（印成了另一个
    全称）。若把这条规则当成「卖方是供应商」，销项票会被推成进项 —— 方向反。
    排掉我方那条规则之后两边都看不出来，结果是**不猜**（UNKNOWN）。
    """
    _config(db, book, subjects)
    # 规则关键词是我方单位名的一部分；它指向费用科目 ⇒ 会被当成「供应商」。
    rules = _rule(db, book, admin_user, match_type="SELLER", invoice_type="BOTH",
                  keyword="测试公司", subject_id=subjects["560201"].id,
                  priority=0, active=True)
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000026",
        buyer="某客户有限公司", buyer_tax=OTHER_TAX_ID,
        seller="测试公司集团有限公司", seller_tax=OTHER_TAX_ID,
        lines=[_line("*生产生活服务*房屋租赁", "100.00", "6.00")])

    previews, _, _ = _preview(db, book, batch, rules)

    assert previews[0]["invoice_type"] == "UNKNOWN", previews[0]
    assert any("无法根据账套税号判断进项/销项" in e for e in previews[0]["errors"]), \
        previews[0]["errors"]


def test_税号里带空格_照样认得出(db, book, subjects, admin_user):
    """配置里税号写成 ``91350626 MADY3CR617``（中间一个空格）也要认。

    「几个税号」只按标点切 —— 按空白切会把一个税号切成两个碎片，谁都配不上，
    整批卡在「无法根据账套税号判断进项/销项」上。
    """
    _config(db, book, subjects, taxpayer_id="91350626 MADY3CR617")
    batch, _record = _make_record(
        db, book, invoice_no="24417000000090000027",
        buyer="某客户有限公司", buyer_tax=OTHER_TAX_ID,
        seller="福建嗨嗨信息科技有限公司", seller_tax=HAIHI_TAX_ID,
        lines=[_line("*生产生活服务*房屋租赁", "100.00", "6.00")])

    previews, ready, errors = _preview(db, book, batch, [])

    assert previews[0]["invoice_type"] == "OUTPUT", previews[0]
    assert previews[0]["resolution"]["direction_source"] == "TAX_ID", \
        previews[0]["resolution"]["direction_source"]
