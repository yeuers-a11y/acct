"""周期记账：每月固定支出按规则自动生成凭证。

**它从前是一个插件**（``plugins/com.cwq.periodic/backend/main.py``）：业务代码
一行没改地搬进宿主，改的只有三处 —— 上下文（:class:`app.periodic.ctx.Ctx`）、
表名（``periodic_*``）、以及触发路径的接线（结账钩子与系统定时任务）。

三条触发路径共用同一套幂等引擎：
- 宿主定时任务 ``monthly_posting``（每日 07:17 北京时间，扫全部账套的当月到期规则）；
- 页面手动执行（用户点「记账」，可指定月份补记）；
- on_period_close 结账钩子补记**尚未锁定**的漏月（已锁月份写不进去）。

宿主把定时任务**按用户**调用：每个 active 且持有未撤销插件授权的账号各调一次，
``task.scope`` 恒为 ``per_user``。因此同一本账可能被多个用户各跑一遍，本插件靠
台账的业务唯一键（而不是 ``task.idempotency_key``）挡住重复 —— 幂等键只保证
同一用户同一次运行不重放，跨用户重复记账要靠业务键，这也是宿主规范明确要求
的。任务按**至少一次**语义执行：进程崩溃后租约过期重领，连已经成功的用户也会
再调一次，所以幂等不能依赖「只会被调一次」。

**每条规则每个自然月最多成功记账一次**，这是本插件最硬的约束，由两层闸门保证：

1. 执行前先查台账。命中就把这条规则算作「已记账」直接跳过，不进凭证流程。
2. 台账表 ``(book_id, rule_id, period_year, period_month)`` 上有唯一约束。
   第一层是「先查后写」，两个触发器在同一时刻命中同一条规则时仍可能双双通过
   检查；真正挡住的是这一层 —— 第二条插入会被数据库拒绝，凭证不会重复生成。

因此手动执行、定时任务与结账钩子可以同时开着：先跑哪个都只记一次，后跑的会
看到「本月已记账」而跳过。

凭证一律由宿主创建（voucher_batch_create），插件不碰凭证表，也就不涉及过账、
编号和反记账这些必须由宿主护栏守住的规则。生成的凭证是 UNPOSTED，由用户照常
记账 —— 自动过账会跳过「上一期是否已结账」「号段是否整齐」这些宿主校验，
在这些前提不成立时把凭证写进不该写的期间。

**跨期摊销**（本插件的第二件事）是同一套引擎的另一种用法：一笔总额分 N 期，
每期一张摊销凭证。摊销有自己的计划表与台账表（摊销有总额、期数、尾差这些
语义，固定支出没有，混在一张表里迟早读错），但**幂等的做法完全一样** ——
台账唯一约束 + 先占台账再建凭证，两边共用 :func:`_claim_and_create`。
"""

import re
from datetime import date, datetime, timedelta
from decimal import Decimal, DecimalException
from typing import Annotated

from app.accounting.subject_code_locks import lock_subject_code_configuration
from app.core.money import MONEY_ROUNDING

from fastapi import Depends, HTTPException, Path, Query

from app.core.business_time import business_today
from app.core import warnlog
from app.core.deps import DB_INT_MAX
from app.periodic.ctx import Ctx, ctx_dep

#: 周期记账路由由运行期注册器挂载：路径/查询参数声明数据库整数范围，
#: 越界值在进入处理函数前直接返回 422，避免进 ORM 查询后变成 500。
#: 请求体里的编号（更新时的 id、筛选列表）在服务入口用 :func:`_db_id` 校验。
DbPathId = Annotated[int, Path(ge=1, le=DB_INT_MAX)]
DbQueryId = Annotated[int, Query(ge=1, le=DB_INT_MAX)]

RULE_TABLE = "periodic_rule"
RUN_TABLE = "periodic_run"
AMORT_PLAN_TABLE = "periodic_amort_plan"
AMORT_RUN_TABLE = "periodic_amort_run"
MARK = "cwq_periodic"
RULES_VERSION = "periodic-v1"

START_LABEL_RE = re.compile(r"(\d{4})-(\d{1,2})")

PERIODIC_YEAR_MIN = 1970
PERIODIC_YEAR_MAX = 2999

MAX_RULES = 200
MAX_PLANS = 100
MAX_PERIODS = 120
MAX_ENTRIES = 20
ENTRY_SUMMARY_MAX = 256
REMARK_MAX = 120
MAX_AMOUNT = Decimal("1000000000")


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------

def _text(value):
    if value is None:
        return ""
    return str(value).replace("\n", " ").replace("\r", " ").strip()


def _money(value):
    return str(Decimal(value).quantize(Decimal("0.01"), rounding=MONEY_ROUNDING))


def _decimal(value):
    """把用户输入的金额读成两位小数的 Decimal；非法输入直接报错，不猜。"""
    if isinstance(value, bool):
        raise HTTPException(422, "金额格式不正确")
    if isinstance(value, (int, float, Decimal)):
        try:
            raw = Decimal(str(value))
        except (DecimalException, ValueError):
            raise HTTPException(422, "金额格式不正确")
    else:
        text = _text(value).replace(",", "").replace("，", "").replace("¥", "").replace("￥", "")
        text = text.replace("元", "").strip()
        if not text:
            raise HTTPException(422, "金额不能为空")
        try:
            raw = Decimal(text)
        except (DecimalException, ValueError):
            raise HTTPException(422, "金额「%s」不是有效数字" % text[:20])
    if not raw.is_finite():
        raise HTTPException(422, "金额必须是有限数字")
    if raw <= 0:
        raise HTTPException(422, "金额必须大于 0（费用支出为正数，方向由分录借贷决定）")
    if raw >= MAX_AMOUNT:
        raise HTTPException(422, "金额过大")
    try:
        rounded = raw.quantize(Decimal("0.01"), rounding=MONEY_ROUNDING)
    except (DecimalException, OverflowError):
        raise HTTPException(422, "金额过大")
    if raw != rounded:
        raise HTTPException(422, "金额最多两位小数")
    return raw


def _stored_amount(value):
    """读取历史台账里的金额文本；坏值按零处理，不把整页带成 500。"""
    try:
        raw = Decimal(_text(value) or "0")
    except (DecimalException, ValueError):
        return Decimal("0")
    if not raw.is_finite() or raw >= MAX_AMOUNT or raw <= -MAX_AMOUNT:
        return Decimal("0")
    return raw


def _fail(message, status=422):
    raise HTTPException(status, message)


def _db_id(value, label: str = "编号") -> int:
    """把编号收在数据库 INTEGER 范围内。

    路由层的路径/查询参数已由 FastAPI 校验；请求体里的编号（更新主键、
    试算/执行的筛选列表）不经过 FastAPI 标量校验，需要在服务入口收口，
    避免超范围整数进入 ORM 条件后触发 PostgreSQL 22003。
    """
    if isinstance(value, bool):
        _fail("%s无效。" % label)
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        _fail("%s无效。" % label)
    if not 1 <= number <= DB_INT_MAX:
        _fail("%s超出有效范围。" % label)
    return number


def _id_list(value, message: str):
    """校验可选的编号筛选列表；缺省返回 ``None``。"""
    if value is None:
        return None
    if not isinstance(value, list) or any(
            isinstance(item, bool) or not isinstance(item, int)
            or not 1 <= item <= DB_INT_MAX for item in value):
        _fail(message)
    return value


def _sort_no(value) -> int:
    """把展示排序号收进数据库 INTEGER 范围；非法值回到默认次序 0。"""
    try:
        number = int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(-DB_INT_MAX - 1, min(number, DB_INT_MAX))


def _period_label(year, month):
    return "%d年%d月" % (year, month)


def _month_end(year, month):
    """当月最后一天：2 月按闰年判定，4/6/9/11 月 30 天。"""
    if month == 12:
        return date(year, 12, 31)
    return date(year, month + 1, 1) - timedelta(days=1)


def _resolve_day(year, month, day):
    """把「每月第 N 天」落到具体日期。

    31 号在 2 月、30 号在 2 月都不存在。这里取当月最后一天，而不是跳过这个月：
    规则写的是「每月都记」，用户写 31 号时期待的是 2 月也有一笔（对 28 天的月份
    而言就是月末那天）。跳过会让 2 月静默漏记，而漏记比日期偏移更难发现。
    """
    last = _month_end(year, month)
    if day >= last.day:
        return last
    return date(year, month, day)


def _today():
    return business_today()


def _shift_month(year, month, delta):
    """年月平移，跨年自动进位。delta 为负表示往前推。"""
    index = (year * 12 + (month - 1)) + delta
    return index // 12, index % 12 + 1


def _year_month(payload):
    """目标年月。缺省是当前月 —— 页面不选月份时，执行的就是「这个月」。"""
    today = _today()
    raw_year, raw_month = payload.get("year"), payload.get("month")
    try:
        year = int(raw_year) if raw_year not in (None, "") else today.year
        month = int(raw_month) if raw_month not in (None, "") else today.month
    except (TypeError, ValueError, OverflowError):
        _fail("年月格式不正确")
    if not 1 <= month <= 12:
        _fail("月份要在 1 到 12 之间")
    if not PERIODIC_YEAR_MIN <= year <= PERIODIC_YEAR_MAX:
        _fail("年份超出合理范围")
    return year, month


# --------------------------------------------------------------------------
# 摘要与附言里的变量
# --------------------------------------------------------------------------

# 写法是 ``{名字}``，和报销插件的 ``{sheet}`` / ``{title}`` 一套习惯。
#
# **变量按「记账月份」算，不按「今天」算。** 3 月去补记 2 月的凭证时，``{上月}``
# 指的是 2 月的上一个月（1 月），不是 3 月的上一个月 —— 变量跟着这张凭证要记的
# 那个月走。同一条规则 4 月才被补记，摘要必须和当初 3 月自动生成的那张一模一样，
# 否则补出来的凭证和自动生成的那张对不上，账自然也对不上。
TOKEN_RE = re.compile(r"\{([^{}]{1,40})\}")

# 月份基准：名字、相对记账月份的偏移、说明
MONTH_BASES = (
    ("本月", 0, "记账的当月"),
    ("上月", -1, "记账当月的上一个月"),
    ("下月", 1, "记账当月的下一个月"),
    ("上上月", -2, "记账当月的上两个月"),
)

# 年份基准：名字、相对记账年份的偏移、说明
YEAR_BASES = (
    ("本年", 0, "记账的当年"),
    ("去年", -1, "记账的上一年"),
    ("明年", 1, "记账的下一年"),
)


def _ymd(value):
    """紧凑日期 YYYYMMDD。

    不用 ``strftime``：它跟着平台与区域设置走，容器里换个 locale 就可能写出
    别的格式，而凭证摘要是要拿去对账的。
    """
    return "%04d%02d%02d" % (value.year, value.month, value.day)


def _variable_catalog(year, month, rule=None, voucher_date=None, name_label="规则名"):
    """变量表：名字、取值、说明。

    **这份表是变量的唯一来源** —— 取值、页面给用户看的清单、模板解析全都从它
    派生，不另写一份。清单和解析一旦分成两处，迟早会对不上：对不上的那一份
    是在替用户改账。

    ``name_label`` 决定「名称」这个变量叫什么：周期规则叫「规则名」，摊销计划
    叫「计划名」。默认值保持原样，既有页面不受影响。
    """
    items = []
    for base, delta, desc in MONTH_BASES:
        base_year, base_month = _shift_month(year, month, delta)
        start = date(base_year, base_month, 1)
        end = _month_end(base_year, base_month)
        items.append({"name": base, "value": "%04d%02d" % (base_year, base_month),
                      "desc": desc + "（紧凑年月）"})
        items.append({"name": base + "起", "value": _ymd(start), "desc": desc + "第一天"})
        items.append({"name": base + "止", "value": _ymd(end), "desc": desc + "最后一天"})
        items.append({"name": base + "区间", "value": "%s-%s" % (_ymd(start), _ymd(end)),
                      "desc": desc + "完整区间"})
    for base, delta, desc in YEAR_BASES:
        base_year = year + delta
        items.append({"name": base, "value": "%04d" % base_year, "desc": desc + "（年）"})
        items.append({"name": base + "起", "value": "%04d0101" % base_year, "desc": desc + "第一天"})
        items.append({"name": base + "止", "value": "%04d1231" % base_year, "desc": desc + "最后一天"})
        items.append({"name": base + "区间", "value": "%04d0101-%04d1231" % (base_year, base_year),
                      "desc": desc + "完整区间"})
    items.append({"name": "期间", "value": _period_label(year, month), "desc": "记账月份的文字写法"})
    prev_year, prev_month = _shift_month(year, month, -1)
    items.append({"name": "上月期间", "value": _period_label(prev_year, prev_month),
                  "desc": "记账月份上个月的文字写法"})
    if voucher_date is not None:
        items.append({"name": "凭证日期", "value": voucher_date.isoformat(), "desc": "这张凭证的日期"})
        items.append({"name": "凭证年月日", "value": _ymd(voucher_date), "desc": "凭证日期的紧凑写法"})
    if rule is not None:
        items.append({"name": name_label, "value": _text(rule.get("name")),
                      "desc": "这条" + name_label.rstrip("名") + "的名称"})
    return items


def _resolve_template(template, values):
    """把模板里的 ``{变量}`` 换成实际取值。

    未知变量**原样留着**：把用户写的字面括号吃掉、或整条摘要退化成兜底文本，
    都是在替他改账。返回 (替换后的文本, 未知变量名列表)，让页面把「这里可能
    写错了」说出来，而不是让错误悄悄进凭证。
    """
    unknown = []

    def replace(match):
        name = match.group(1).strip()
        if name in values:
            return values[name]
        unknown.append(name)
        return match.group(0)

    return TOKEN_RE.sub(replace, _text(template)), unknown


# --------------------------------------------------------------------------
# 规则读取与规整
# --------------------------------------------------------------------------

def _clean_entry(raw, problems):
    """规整一条分录模板。

    存科目**编码**而非 id：规则要跨账套复用，执行时才按当前账套的科目表解析。
    """
    if not isinstance(raw, dict):
        return None
    code = _text(raw.get("code"))
    direction = _text(raw.get("direction")).upper()
    if direction not in ("DEBIT", "CREDIT"):
        problems.append("每条分录都要选择借方或贷方")
        return None
    if not code:
        problems.append("每条分录都要选择科目")
        return None
    try:
        amount = _decimal(raw.get("amount"))
    except HTTPException as exc:
        problems.append("分录「%s」%s" % (code, exc.detail))
        return None
    return {"code": code, "direction": direction, "amount": _money(amount),
            "summary": _text(raw.get("summary"))[:ENTRY_SUMMARY_MAX]}


def _clean_entries(raw):
    """收敛分录模板，并在保存时就验借贷平衡。

    借贷合计相等放在这里而不是等执行时才报错：规则是用户自己一次填完的，
    保存时告诉他「借方 3000、贷方 2500，差 500」，比等到下月自动记账跑起来
    才在执行记录里看到一行失败要好得多。
    """
    if not isinstance(raw, list) or not raw:
        _fail("每条规则至少要一条分录")
    if len(raw) > MAX_ENTRIES:
        _fail("一条规则最多 %d 条分录" % MAX_ENTRIES)
    problems = []
    entries = [entry for entry in (_clean_entry(item, problems) for item in raw) if entry]
    if problems:
        _fail(problems[0])
    debits = [entry for entry in entries if entry["direction"] == "DEBIT"]
    credits = [entry for entry in entries if entry["direction"] == "CREDIT"]
    if not debits:
        _fail("分录里至少要有一条借方")
    if not credits:
        _fail("分录里至少要有一条贷方")
    debit = sum(Decimal(entry["amount"]) for entry in debits)
    credit = sum(Decimal(entry["amount"]) for entry in credits)
    if debit != credit:
        _fail("借方合计 %s 与贷方合计 %s 不相等，差 %s，请调整金额后再保存"
              % (_money(debit), _money(credit), _money(abs(debit - credit))))
    return entries


def _entries_of(row):
    """从规则行读取分录模板，容错历史 JSON 里的标量与非对象元素。"""
    raw = row.get("entries") if isinstance(row, dict) else None
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _clean_rule(payload, existing=None):
    """把前端提交收敛成一条完整规则。existing 用于编辑时保留 id 之外的全部字段。"""
    if not isinstance(payload, dict):
        _fail("规则内容不合法")
    name = _text(payload.get("name"))[:120]
    if not name:
        _fail("请填写规则名称")
    day = payload.get("day_of_month")
    try:
        day = int(day)
    except (TypeError, ValueError, OverflowError):
        _fail("请填写凭证日期（每月 1 到 31 号）")
    if not 1 <= day <= 31:
        _fail("凭证日期要在每月 1 到 31 号之间")
    entries = _clean_entries(payload.get("entries"))
    # 规则上仍留一个「金额」：它是借方合计，即这张凭证的总额，列表页和执行台账
    # 按它展示。来源改成由分录算出来，页面上不再单独填，避免两处数字对不上。
    amount = sum(Decimal(entry["amount"]) for entry in entries if entry["direction"] == "DEBIT")
    remark = _text(payload.get("remark"))[:REMARK_MAX]
    attachments = payload.get("attachments")
    if not isinstance(attachments, int) or isinstance(attachments, bool):
        attachments = 1
    attachments = max(0, min(attachments, 99))
    enabled = payload.get("enabled") is not False

    start_label = _label(payload.get("start_label"), "起始年月")
    if not start_label:
        # 必填：没有起始年月的规则「从什么时候开始记」永远是猜的 ——
        # 补记时既不敢往前推、也没法说清这条规则到底覆盖到哪一段。
        _fail("请填写起始年月（这条规则从哪个月开始记）")
    end_label = _label(payload.get("end_label"), "结束年月")
    if end_label and end_label < start_label:
        _fail("结束年月不能早于起始年月")
    return {
        "name": name,
        "day_of_month": day,
        "amount": _money(amount),
        "entries": entries,
        "remark": remark,
        "attachments": attachments,
        "enabled": enabled,
        "start_label": start_label,
        "end_label": end_label,
        "note": _text(payload.get("note"))[:200],
        "sort_no": _sort_no(payload.get("sort_no")),
    }


def _label(raw, title):
    """规整成 YYYY-MM；空值表示不限。写错格式直接报错，不静默忽略 ——
    一个被静默忽略的起始年月会让规则悄悄少记几个月。"""
    text = _text(raw).replace("/", "-").replace("年", "-").replace("月", "")
    text = text.strip().strip("-")
    if not text:
        return ""
    match = START_LABEL_RE.fullmatch(text)
    if not match:
        _fail("%s请用 YYYY-MM 格式，例如 2026-01" % title)
    year, month = int(match.group(1)), int(match.group(2))
    if not 1 <= month <= 12:
        _fail("%s的月份要在 1 到 12 之间" % title)
    if not PERIODIC_YEAR_MIN <= year <= PERIODIC_YEAR_MAX:
        _fail("%s的年份要在 %s 到 %s 之间"
              % (title, PERIODIC_YEAR_MIN, PERIODIC_YEAR_MAX))
    return "%04d-%02d" % (year, month)


def _rules_of(ctx, book_id):
    rows = ctx.data.read(RULE_TABLE, book_id=book_id, limit=MAX_RULES + 1)
    return sorted(rows, key=lambda row: (row.get("sort_no") or 0, row.get("id") or 0))


def _rule_row(ctx, book_id, rule_id):
    for row in ctx.data.read(RULE_TABLE, book_id=book_id, limit=MAX_RULES + 1):
        if row.get("id") == rule_id:
            return row
    return None


def _rule_active(row, year, month):
    """规则是否覆盖该年月。区间为空表示不限。

    比较用 YYYY-MM 字符串：定长零填充的年月串字典序即时间序，比拆成整数比较
    更不容易写错，也不会因为闰年之类的边界搞反。
    """
    if row.get("enabled") is False:
        return False
    label = "%04d-%02d" % (year, month)
    start = _text(row.get("start_label"))
    end = _text(row.get("end_label"))
    if start and label < start:
        return False
    if end and label > end:
        return False
    return True


# --------------------------------------------------------------------------
# 凭证构造
# --------------------------------------------------------------------------

def _resolve_codes(ctx, book_id, codes, year):
    """把一批科目编码换成**目标年度**科目表的 subject_id。

    **年度必须显式传**（F73）：科目表每个年度各有一份，同一个编码在 2026 和
    2027 是两行、两个 id。宿主不传年度时取的是「账套当前在记的那一年」，
    补记往年、或在新年度还没有任何凭证时生成跨年首月，拿到的 id 属于别的
    年度，凭证会被宿主按目标期间年度挡下来，那个月永远生成不了。

    同一编码只报一次问题，并区分「不存在」「已停用」「不是末级」：只说「找不到」
    的话，用户不知道该去建科目还是去启用它。

    **规则与摊销共用这一把尺子** —— 两边对「科目能不能记账」的判断必须是同一条，
    否则同一件事在两个入口给出两种结论。
    """
    wanted = []
    for raw in codes:
        code = _text(raw)
        if code and code not in wanted:
            wanted.append(code)
    read_codes = getattr(ctx, "subject_read_codes", None)
    rows = (read_codes(book_id, year, wanted) if read_codes is not None
            else ctx.subject_read(book_id, year))
    index = {_text(subject["code"]): subject for subject in rows}
    resolved, problems = {}, []
    for code in wanted:
        subject = index.get(code)
        label = "%s %s" % (code, _text(subject.get("name"))) if subject else code
        if subject is None:
            problems.append("科目编码 %s 在本账套不存在" % code)
            continue
        if not subject.get("active"):
            problems.append("科目 %s 已停用，不能记账" % label)
            continue
        if not subject.get("is_leaf"):
            problems.append("科目 %s 不是末级科目，不能记账" % label)
            continue
        resolved[code] = subject["id"]
    return resolved, problems


def _resolve_subjects(ctx, book_id, rules, year):
    """规则里的科目编码批量解析（走 :func:`_resolve_codes` 那把尺子）。"""
    codes = []
    for row in rules:
        for entry in _entries_of(row):
            codes.append(entry.get("code"))
    return _resolve_codes(ctx, book_id, codes, year)


def _build_draft(ctx, row, resolved, year, month):
    """把一条规则展开成目标月份的凭证草稿。

    每条分录带自己的金额和摘要，方向由规则模板决定：借方是费用，贷方是付款
    账户。凭证日期取规则里「每月第 N 天」在该月的实际日期。

    摘要的兜底值由 auto_summary 一处算出来给两处用：凭证抬头和每条分录都拿
    它。这样「留空时摘要长什么样」只有一个答案，不会出现抬头带月份、分录
    不带月份的对不上 —— 分录摘要是要进明细账摘要列的，核对时对不上很扎眼。

    摘要与附言里的 ``{变量}`` 在这里才展开：变量跟着**这张凭证要记的月份**
    走，所以同一条规则在哪个月被补记，出来的摘要都一样。

    返回 (草稿, 问题, 提醒)。草稿是**纯粹的凭证载荷** —— 提醒不混进去，
    免得依赖宿主「忽略多余字段」这种隐含行为。
    """
    day = int(row.get("day_of_month") or 1)
    when = _resolve_day(year, month, day)
    auto_summary = "%s %s" % (_period_label(year, month), _text(row.get("name")))
    values = {item["name"]: item["value"]
              for item in _variable_catalog(year, month, row, when)}
    warnings = []
    entries = []
    for entry in _entries_of(row):
        code = _text(entry.get("code"))
        subject_id = resolved.get(code)
        if subject_id is None:
            continue
        try:
            amount = _decimal(entry.get("amount"))
        except HTTPException:
            return None, "分录「%s」没有有效金额，请重新编辑这条规则" % (code or "未命名"), []
        summary, unknown = _resolve_template(entry.get("summary"), values)
        if unknown:
            warnings.append("分录「%s」的摘要里 {%s} 不是已知变量，会原样写进凭证"
                            % (code, unknown[0]))
        entries.append({
            "subject_id": subject_id,
            "direction": entry.get("direction"),
            "amount": _money(amount),
            # 展开后的文本可能比存进去的长（一个变量替换掉一串字符），所以
            # 截断要落在展开之后。
            "summary": (summary or auto_summary)[:ENTRY_SUMMARY_MAX],
            "aux_ref": {MARK: {"rule": _text(row.get("name")), "period": _period_label(year, month)}},
        })
    if not entries:
        return None, "分录的科目都没有解析成功", []
    debit = sum(Decimal(item["amount"]) for item in entries if item["direction"] == "DEBIT")
    credit = sum(Decimal(item["amount"]) for item in entries if item["direction"] == "CREDIT")
    if debit != credit:
        # 保存时已经验过一次平衡，走到这里说明有分录的科目在别的账套解析不出来，
        # 被 _resolve_subjects 丢掉了 —— 少一条分录余额就对不上了。
        return None, "借方合计 %s 与贷方合计 %s 不相等" % (_money(debit), _money(credit)), []
    remark, unknown = _resolve_template(row.get("remark"), values)
    if unknown:
        warnings.append("附言里 {%s} 不是已知变量，会原样写进凭证" % unknown[0])
    return {
        "voucher_date": when.isoformat(),
        "remark": (remark or auto_summary)[:REMARK_MAX],
        "attachments": int(row.get("attachments") or 0),
        "entries": entries,
    }, "", warnings


# --------------------------------------------------------------------------
# 执行引擎
# --------------------------------------------------------------------------

RUN_PAGE = 500


def _read_runs(ctx, book_id, *, where=None, order_by="id", table=RUN_TABLE):
    """读执行台账，**按页读全**（宿主 ``data.read`` 单次上限 500 行）。

    F76：固定 ``limit=500`` 只读得到最早 500 行。规则一多、月份一长（200 条
    规则约 3 个月就过 500 行），最近月份的记录就读不到 —— 页面缺最近的
    「执行记录」、``undo_run`` 说记录不存在、``_plan`` 看不到「本月已记账」，
    该月于是又被判成可生成并撞唯一约束。目标月份明确时由调用方把年月放进
    ``where``，把读取量直接收窄到那一期；需要全量时这里按 id 顺序翻页读全。

    ``table`` 让摊销台账走同一段读取逻辑 —— 两张台账的行数特征一样（按月增长），
    各写一份翻页逻辑，迟早一份忘了翻页。
    """
    rows, offset = [], 0
    while True:
        page = ctx.data.read(table, book_id=book_id, limit=RUN_PAGE,
                             offset=offset, where=where, order_by=order_by)
        rows.extend(page)
        if len(page) < RUN_PAGE:
            return rows
        offset += len(page)


def _runs_of(ctx, book_id, rule_ids=None, *, year=None, month=None):
    """读执行台账，返回 ``{(规则, 年, 月): 行}``。

    幂等的判断键是 **(规则, 年, 月)** 而不是期间序号：插件读不到宿主的 period
    表，拿不到可靠的 period_ord，而年月是用户自己指定、宿主校验过必然存在的
    东西。用年月做键，跨年度、账套起始年不同的情形下都不会错判。

    给了 ``year``/``month`` 就只读目标月份的行（F76）：一个月最多
    ``MAX_RULES`` 行，不会因为账套历史台账超过 500 行而漏掉本月记录。
    """
    where = {"period_year": int(year), "period_month": int(month)} \
        if year is not None and month is not None else None
    rows = _read_runs(ctx, book_id, where=where)
    if rule_ids is not None:
        wanted = set(rule_ids)
        rows = [row for row in rows if row.get("rule_id") in wanted]
    return {(row.get("rule_id"), int(row.get("period_year") or 0), int(row.get("period_month") or 0)): row
            for row in rows}


def _plan(ctx, book_id, year, month, only=None, include_done=False,
          log_warnings=True):
    """算出这个月该生成哪些凭证，返回 (计划, 跳过的规则, 问题)。

    这里不碰任何宿主数据，只做规则判断，所以页面可以在生成前先给人看一遍。

    这里**没有**「未到记账日就不记」的闸门。规则里的「每月第几天」只决定**凭证
    日期写成哪天**，不决定什么时候生成这张凭证：租约定在 25 号交，1 号就该把
    11 月这张凭证准备好（日期仍写 11-25），而不是拖到 25 号才生成。手工记账、
    定时任务、结账补记三条路因此是同一个口径 —— 差在哪个月该补，就补哪个。
    """
    return _plan_rule_rows(
        ctx, book_id, _rules_of(ctx, book_id), year, month,
        only=only, include_done=include_done, log_warnings=log_warnings,
    )


def _plan_rule_rows(ctx, book_id, rules, year, month, only=None,
                    include_done=False, log_warnings=True):
    """用给定的规则行构造计划；锁后复验只传刚锁住的那一行。"""
    if only:
        wanted = set(only)
        rules = [row for row in rules if row.get("id") in wanted]
    if not rules:
        return [], [], ["这个账套还没有周期规则"]
    active = [row for row in rules if _rule_active(row, year, month)]
    if not active:
        return [], [], ["没有规则覆盖 %s（检查规则的启用状态和起止年月）" % _period_label(year, month)]
    runs = _runs_of(ctx, book_id, [row.get("id") for row in active], year=year, month=month)
    resolved, problems = _resolve_subjects(ctx, book_id, active, year)
    plan, skipped = [], []
    for row in active:
        key = (row.get("id"), year, month)
        draft, problem, warnings = _build_draft(ctx, row, resolved, year, month)
        if draft is None:
            skipped.append({"id": row.get("id"), "name": _text(row.get("name")), "reason": problem})
            continue
        record = runs.get(key)
        if record is not None and not include_done:
            skipped.append({"id": row.get("id"), "name": _text(row.get("name")),
                            "reason": "%s 已记账（凭证号 %s）" % (_period_label(year, month),
                                                     _text(record.get("voucher_no")) or "未知"),
                            "done": True, "run_id": record.get("id")})
            continue
        plan.append({"rule": row, "draft": draft, "run": record, "warnings": warnings})
        # 这一条规则的告警**用户看得见**（页面上一行黄字），也要留痕 ——
        # 它不影响生成结果（变量原样写进凭证），所以属于「莫名其妙但没影响」
        # 的那一类。
        if log_warnings:
            for warning in warnings:
                warnlog.log_notice_safe(
                    kind="周期记账告警",
                    detail=warning,
                    source="后端",
                    book=book_id,
                    trigger=f"周期规则「{_text(row.get('name'))}」{year}-{month} 试算",
                )
    return plan, skipped, problems


def _missing_months(ctx, book_id, today, until=None, max_months=4):
    """算出每条规则还缺哪些月份，返回 [(规则 id, 年, 月), ...]。

    两条触发路径（定时任务、结账钩子）共用这一个口径，避免两边的补记范围各说
    各话。最要紧的一条：**缺口只从「上一次记账之后」找**。

    从没记过账、也没填起始年月的规则只补当月（``until`` 覆盖到当月时）。凭空
    往前推月份补房租比不补危险得多 —— 用户刚配好规则就让系统一次生成四个月
    凭证，这四张都得手工删掉。而用户填了起始年月（"2026-08" 起）就说明他确实
    要这几个月，从那个月补起才对。

    ``until`` 是补记的上界。定时任务传到当月；结账钩子传到**上一个月** ——
    刚封的那个月已经锁了，往它上面写只会得到一条「已结账，不能记账」的失败
    记录，而当月尚未到期或尚未记账本来就该由每日任务去管，不该由结账动作触发。

    回补上限是 4 个月（当月 + 往前 3 个）。停用半年后再打开，系统不该一口气
    生成半年的凭证；没补上的那几个月会在执行记录里看到，页面手动指定月份补。
    """
    done_by_rule = {}
    # F76：台账可能超过 500 行 —— 只读最早一页会把最近记过的月份当成「没记」，
    # 于是重复生成、撞唯一约束。这里按页读全。
    for row in _read_runs(ctx, book_id):
        done_by_rule.setdefault(row.get("rule_id"), set()).add(
            (int(row.get("period_year") or 0), int(row.get("period_month") or 0)))
    this_month = (today.year, today.month)
    limit = until or this_month
    missing = []
    for row in _rules_of(ctx, book_id):
        if row.get("enabled") is False:
            continue
        rule_id = row.get("id")
        done = done_by_rule.get(rule_id) or set()
        pending = []
        if done:
            cursor = max(done)
        else:
            parsed = START_LABEL_RE.fullmatch(_text(row.get("start_label")))
            if parsed is None:
                # 从没记过账，又没说从哪个月开始：只做当月，不猜。
                if limit >= this_month and _rule_active(row, *this_month):
                    pending.append(this_month)
                missing.extend((rule_id, year, month) for year, month in pending)
                continue
            cursor = (int(parsed.group(1)), int(parsed.group(2)))
            if cursor <= limit and _rule_active(row, cursor[0], cursor[1]):
                # 用户声明的起始月本身就要记（此前一直没记，这本身就是缺口）。
                pending.append(cursor)
        while len(pending) < max_months:
            year, month = _shift_month(cursor[0], cursor[1], 1)
            if (year, month) > limit:
                break
            cursor = (year, month)
            if (year, month) in done:
                continue
            if not _rule_active(row, year, month):
                break
            pending.append((year, month))
        missing.extend((rule_id, year, month) for year, month in pending)
    return missing


def _claim_and_create(ctx, book_id, table, claim_values, draft, lookup):
    """**先占台账，再建凭证** —— 幂等能真正生效的那一步。

    台账上的唯一约束就是闸门。如果先建凭证后写台账，两个触发器（定时任务与手动
    执行）在同一刻命中同一条时，双方都可能在对方写入之前通过「查台账」，结果记
    两遍账。改成先插台账之后，第二个执行者会在这里撞唯一约束失败，被当成「本期
    已记」跳过，凭证流程根本不会走到。

    这条唯一约束同时挡住了**跨用户重复**：宿主按用户逐个调用任务时，多个账号
    会对同一本账各跑一遍，只有第一个真正生成凭证，其余都被它挡在外面。

    占位成功后再调宿主建凭证；建失败就把占位删掉，让这一期还能重试 —— 否则
    一条配置写错的规则会把这一期永久「占住」，改好了也记不上。

    **周期规则与跨期摊销共用这一段。** 幂等是本插件唯一的记账入口，两边各写
    一份必然走偏 —— 而「摊销被记了两次」是那种事后很难看出来的错。

    返回 (状态, 明细)：
    - ``"created"`` —— 明细是 {"voucher_id":…, "voucher_no":…}；
    - ``"taken"`` —— 这一期已经记过，明细是 {"run_id":…, "voucher_no":…}；
    - ``"failed"`` —— 明细是失败原因（文字）。
    """
    try:
        claimed = ctx.data.insert(table, claim_values, book_id=book_id,
                                  commit=False)
    except Exception:
        # 唯一约束冲突 = 这一期已经有执行者了。读回那一行，把凭证号报给用户，
        # 免得页面上只显示一句没有指向的「失败」。
        record = lookup()
        if record is not None:
            return "taken", {"run_id": record.get("id"),
                             "voucher_no": _text(record.get("voucher_no"))}
        return "failed", "占用本期记账名额失败，请稍后重试"
    # 占位、建凭证、回填执行结果必须在**同一个事务**里。分开提交时，进程
    # 若恰好在前两次提交之间退出，台账已经落库而凭证从未生成；重试又会被
    # 唯一约束当成「本期已记」，这一期费用就永久漏掉。唯一约束仍负责挡并发：
    # 后到事务会等先到事务提交，然后撞约束并读回那条完整台账。
    try:
        vouchers = ctx.voucher_batch_create(book_id, [draft], commit=False)
        voucher = vouchers[0] if vouchers else {}
        ctx.data.update(table, claimed["id"], {
            "voucher_id": voucher.get("id"),
            "voucher_no": _text(voucher.get("voucher_no")),
        }, book_id=book_id, commit=False)
        ctx.db.commit()
    except Exception as exc:
        ctx.db.rollback()
        if isinstance(exc, HTTPException):
            return "failed", _detail(exc)
        if isinstance(exc, (ValueError, ArithmeticError)):
            return "failed", str(exc)[:200]
        return "failed", ("本期记账未落库，可稍后重试：%s"
                          % (str(exc)[:120] or exc.__class__.__name__))
    return "created", {"voucher_id": voucher.get("id"),
                       "voucher_no": _text(voucher.get("voucher_no"))}


def _execute(ctx, book_id, year, month, only, trigger):
    """执行计划里的规则，每条规则每月至多成功一次。

    顺序是**先占台账，再建凭证**，这是幂等能真正生效的关键：

    台账的 ``(book_id, rule_id, period_year, period_month)`` 唯一约束就是闸门。
    如果先建凭证后写台账，两个触发器（定时任务与手动执行）在同一刻命中同一条
    规则时，双方都可能在对方写入之前通过「查台账」，结果记两遍账。改成先插台账
    之后，第二个执行者会在这里撞唯一约束失败，被当成「本月已记」跳过，凭证
    流程根本不会走到。

    这条唯一约束同时挡住了**跨用户重复**：宿主按用户逐个调用任务时，多个账号
    会对同一本账各跑一遍，只有第一个真正生成凭证，其余都被它挡在外面。

    占位成功后再调宿主建凭证；建失败就把占位删掉，让这个月还能重试 —— 否则
    一条配置写错的规则会把这个月永久「占住」，改好了也记不上。
    """
    plan, skipped, problems = _plan(
        ctx, book_id, year, month, only, log_warnings=False)
    created, failed = [], []
    if problems:
        return {"created": created, "skipped": skipped, "failed": failed, "problems": problems}
    for initial in plan:
        rule_id = initial["rule"].get("id")
        # 删除规则会沿外键级联删掉执行台账。只靠子表外键挡不住“删除先
        # 检查空台账、执行随后提交、删除再等待并级联”的顺序，那会留下凭证
        # 却清空该月已记账凭据，使下一次任务重复生成。执行与删除必须在
        # 规则行上共用一把锁，执行还要在锁后按当前规则重新构造草稿。
        row = ctx.data.lock(RULE_TABLE, rule_id, book_id=book_id)
        if row is None:
            skipped.append({"id": rule_id, "name": _text(initial["rule"].get("name")),
                            "reason": "规则不存在，可能已被删除"})
            continue
        current, current_skipped, current_problems = _plan_rule_rows(
            ctx, book_id, [row], year, month, only=[rule_id])
        skipped.extend(current_skipped)
        if current_problems:
            failed.append({"id": rule_id, "name": _text(row.get("name")),
                           "reason": "；".join(current_problems)[:200]})
            continue
        if not current:
            continue
        item = current[0]
        row, draft = item["rule"], item["draft"]
        rule_id = row.get("id")
        status, detail = _claim_and_create(
            ctx, book_id, RUN_TABLE, {
                "rule_id": rule_id,
                "period_year": year,
                "period_month": month,
                "voucher_id": None,
                "voucher_no": "",
                "voucher_date": draft["voucher_date"],
                "amount": row.get("amount"),
                "trigger": trigger,
                "remark": "%s %s %s" % (_period_label(year, month), _text(row.get("name")), trigger),
            }, draft,
            lookup=lambda: _runs_of(ctx, book_id, [rule_id], year=year,
                                     month=month).get((rule_id, year, month)))
        if status == "taken":
            skipped.append({"id": rule_id, "name": _text(row.get("name")),
                            "reason": "%s 已记账（凭证号 %s）" % (_period_label(year, month),
                                                     detail.get("voucher_no") or "生成中"),
                            "done": True, "run_id": detail.get("run_id")})
        elif status == "failed":
            failed.append({"id": rule_id, "name": _text(row.get("name")), "reason": detail})
        else:
            created.append({"id": rule_id, "name": _text(row.get("name")),
                            "voucher_no": detail.get("voucher_no"),
                            "voucher_id": detail.get("voucher_id"),
                            "amount": row.get("amount"), "voucher_date": draft["voucher_date"]})
    if created:
        ctx.audit_write("period_run", book_id=book_id)
    return {"created": created, "skipped": skipped, "failed": failed, "problems": problems}


def _detail(exc):
    """把宿主的错误还原成人能读的一句话。

    不用 ``getattr`` 取 detail：插件包的静态扫描把反射类调用列为不允许，
    写在这里会让整个包在安装阶段被拒。HTTPException 一定有 detail，所以按
    类型分支既安全又直白。
    """
    if isinstance(exc, HTTPException):
        detail = exc.detail
        if isinstance(detail, str):
            return detail[:200]
        if isinstance(detail, dict):
            return (_text(detail.get("message")) or "宿主拒绝了这次记账")[:200]
    return str(exc)[:200]


# --------------------------------------------------------------------------
# 跨期摊销
# --------------------------------------------------------------------------
#
# 一笔总额分 N 期，每期一张摊销凭证。
#
# **每期金额是 (总额, 期数, 期号) 的纯函数**，不依赖「已经摊了多少」——
# 于是漏掉中间一期（那个月结账了、没补记）也不会把后面的期数带偏：尾差永远
# 落在最后一期，而漏掉的那一期对应的份额原样留在长期待摊费用上，等反结账后
# 补记。
#
#     总额 100 元分 3 期 → 33.33 / 33.33 / 33.34
#
# **已摊不另存一份**：它是台账金额的和。存两份就一定会有一份是错的 —— 而错的
# 那一份会算出错的摊销金额，直接把账做错。页面上现算。


def _amort_total(row):
    """计划的总额。金额存字符串，这里读成 Decimal。"""
    return _stored_amount(row.get("total_amount"))


def _amort_periods(row):
    """计划分几期摊完。"""
    try:
        return max(0, int(row.get("period_count") or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _amort_start(row):
    """计划的起始年月 (年, 月)。摊销的时间表由它定死。"""
    parsed = START_LABEL_RE.fullmatch(_text(row.get("start_label")))
    if parsed is None:
        return None
    return int(parsed.group(1)), int(parsed.group(2))


def _amort_period_no(start, year, month):
    """目标月份是第几期。0 表示还没到起始月。"""
    return (year * 12 + (month - 1)) - (start[0] * 12 + (start[1] - 1)) + 1


def _amort_month_of(start, index):
    """第 index 期摊在哪个月。"""
    return _shift_month(start[0], start[1], index - 1)


def _amort_amount(total, periods, index):
    """第 index 期摊多少。返回 None 表示这一期不存在。

    **按分平分**：总额 100 元分 3 期是 33.33 / 33.33 / 33.34，多出的那一分落在
    最后一期 —— 用户期待的就是这个，而不是甩到中间那期。

    不能写成「前 N-1 期各摊 总额/期数 四舍五入到分，最后一期补齐」，那样总会有
    期数被摊成 0 元甚至负数：0.06 元分 4 期时每期是 0.02（0.015 进位），最后一期
    成了 0.00；1.50 元分 100 期时最后一期是 -0.48。宿主的闸门只拦「金额为 0 的
    分录」，红字不是 0 —— 负数的最后一期会被静默写进凭证。
    """
    if periods < 1 or index < 1 or index > periods:
        return None
    cents = int(total.quantize(Decimal("0.01"), rounding=MONEY_ROUNDING) * 100)
    base, extra = divmod(cents, periods)
    return Decimal(base + (1 if index > periods - extra else 0)) / 100


def _clean_plan(payload):
    """把前端提交收敛成一条完整的摊销计划。"""
    if not isinstance(payload, dict):
        _fail("计划内容不合法")
    name = _text(payload.get("name"))[:120]
    if not name:
        _fail("请填写计划名称")
    total = _decimal(payload.get("total_amount"))
    try:
        periods = int(payload.get("period_count"))
    except (TypeError, ValueError, OverflowError):
        _fail("请填写摊销期数")
    if not 1 <= periods <= MAX_PERIODS:
        _fail("摊销期数要在 1 到 %d 之间" % MAX_PERIODS)
    if total < Decimal("0.01") * periods:
        # 每期至少一分钱：否则会出现「摊 0 元」的凭证，而那期照样占一个名额。
        _fail("总额 %s 元不够分 %d 期：每期至少 0.01 元" % (_money(total), periods))
    start_label = _label(payload.get("start_label"), "起始年月")
    if not start_label:
        _fail("请填写起始年月（第一期摊在哪个月）")
    try:
        day = int(payload.get("day_of_month"))
    except (TypeError, ValueError, OverflowError):
        _fail("请填写凭证日期（每月 1 到 31 号）")
    if not 1 <= day <= 31:
        _fail("凭证日期要在每月 1 到 31 号之间")
    debit_code = _text(payload.get("debit_code"))[:32]
    credit_code = _text(payload.get("credit_code"))[:32]
    if not debit_code or not credit_code:
        _fail("请选择借方科目与贷方科目")
    if debit_code == credit_code:
        _fail("借方科目与贷方科目不能是同一个")
    attachments = payload.get("attachments")
    if not isinstance(attachments, int) or isinstance(attachments, bool):
        attachments = 1
    attachments = max(0, min(attachments, 99))
    sort_no = _sort_no(payload.get("sort_no"))
    return {
        "name": name,
        "total_amount": _money(total),
        "period_count": periods,
        "start_label": start_label,
        "day_of_month": day,
        "debit_code": debit_code,
        "credit_code": credit_code,
        "summary": _text(payload.get("summary"))[:ENTRY_SUMMARY_MAX],
        "remark": _text(payload.get("remark"))[:REMARK_MAX],
        "attachments": attachments,
        "enabled": payload.get("enabled") is not False,
        "note": _text(payload.get("note"))[:200],
        "sort_no": sort_no,
    }


def _plans_of(ctx, book_id):
    rows = ctx.data.read(AMORT_PLAN_TABLE, book_id=book_id, limit=MAX_PLANS + 1)
    return sorted(rows, key=lambda row: (row.get("sort_no") or 0, row.get("id") or 0))


def _plan_row(ctx, book_id, plan_id):
    for row in ctx.data.read(AMORT_PLAN_TABLE, book_id=book_id, limit=MAX_PLANS + 1):
        if row.get("id") == plan_id:
            return row
    return None


def _amort_runs(ctx, book_id, plan_ids=None, *, year=None, month=None):
    """读摊销台账。给了年/月就只读那一期（台账行数会随月份增长）。"""
    where = {"period_year": int(year), "period_month": int(month)} \
        if year is not None and month is not None else None
    rows = _read_runs(ctx, book_id, where=where, table=AMORT_RUN_TABLE)
    if plan_ids is not None:
        wanted = set(plan_ids)
        rows = [row for row in rows if row.get("plan_id") in wanted]
    return rows


def _amort_run_row(ctx, book_id, plan_id, year, month):
    """按业务键精确读一行台账（幂等冲突后要拿凭证号回报用户）。"""
    rows = ctx.data.read(AMORT_RUN_TABLE, book_id=book_id, limit=1,
                         where={"plan_id": int(plan_id), "period_year": int(year),
                                "period_month": int(month)})
    return rows[0] if rows else None


def _build_amort_draft(ctx, plan, resolved, year, month, amount):
    """把一条摊销计划展开成目标月份的凭证草稿。

    **两条分录**：借方是当期摊销的费用，贷方是把待摊/长期待摊转销掉。两条金额
    相同，所以借贷必然平 —— 不需要像规则那样校验平不平。
    """
    day = int(plan.get("day_of_month") or 1)
    when = _resolve_day(year, month, day)
    auto_summary = "%s %s" % (_period_label(year, month), _text(plan.get("name")))
    values = {item["name"]: item["value"]
              for item in _variable_catalog(year, month, plan, when, "计划名")}
    warnings, entries = [], []
    for code, direction in ((_text(plan.get("debit_code")), "DEBIT"),
                            (_text(plan.get("credit_code")), "CREDIT")):
        subject_id = resolved.get(code)
        if subject_id is None:
            return None, "科目 %s 没有解析成功（不存在、已停用或不是末级）" % (code or "未选择"), []
        summary, unknown = _resolve_template(plan.get("summary"), values)
        if unknown:
            warnings.append("摘要里 {%s} 不是已知变量，会原样写进凭证" % unknown[0])
        entries.append({
            "subject_id": subject_id,
            "direction": direction,
            "amount": _money(amount),
            "summary": (summary or auto_summary)[:ENTRY_SUMMARY_MAX],
            # aux_ref 记下「这是哪条计划的第几期」：将来要查「这笔摊销从哪来」，
            # 或者要按计划撤账时，凭证本身带着线索。
            "aux_ref": {MARK: {"plan": _text(plan.get("name")),
                               "period": _period_label(year, month)}},
        })
    remark, unknown = _resolve_template(plan.get("remark"), values)
    if unknown:
        warnings.append("附言里 {%s} 不是已知变量，会原样写进凭证" % unknown[0])
    return {
        "voucher_date": when.isoformat(),
        "remark": (remark or auto_summary)[:REMARK_MAX],
        "attachments": int(plan.get("attachments") or 0),
        "entries": entries,
    }, "", warnings


def _amort_plan(ctx, book_id, year, month, only=None, include_done=False):
    """算出这个月该摊哪些计划，返回 (计划, 跳过的, 问题)。

    与规则那边的 ``_plan`` 是一套口径：**先查台账，命中就算已摊过**，页面因此
    能在生成之前先给人看一遍。
    """
    return _amort_plan_rows(
        ctx, book_id, _plans_of(ctx, book_id), year, month,
        only=only, include_done=include_done,
    )


def _amort_plan_rows(ctx, book_id, plans, year, month, only=None,
                     include_done=False):
    """用给定的计划行构造摊销方案；锁后复验只传刚锁住的那一行。"""
    if only:
        wanted = set(only)
        plans = [row for row in plans if row.get("id") in wanted]
    if not plans:
        return [], [], ["这个账套还没有摊销计划"]
    rows = _amort_runs(ctx, book_id, [row.get("id") for row in plans], year=year, month=month)
    done = {(int(row.get("plan_id") or 0), int(row.get("period_year") or 0),
             int(row.get("period_month") or 0)): row for row in rows}
    codes = []
    for row in plans:
        codes.append(row.get("debit_code"))
        codes.append(row.get("credit_code"))
    resolved, problems = _resolve_codes(ctx, book_id, codes, year)
    plan, skipped = [], []
    for row in plans:
        if row.get("enabled") is False:
            continue
        start = _amort_start(row)
        periods = _amort_periods(row)
        if start is None or periods < 1:
            skipped.append({"id": row.get("id"), "name": _text(row.get("name")),
                            "reason": "计划缺少起始年月或期数"})
            continue
        index = _amort_period_no(start, year, month)
        if index < 1 or index > periods:
            # 还没到起始月，或已经摊完 —— 都不是错误，页面上看计划状态就够。
            continue
        amount = _amort_amount(_amort_total(row), periods, index)
        record = done.get((row.get("id"), year, month))
        if record is not None and not include_done:
            skipped.append({"id": row.get("id"), "name": _text(row.get("name")),
                            "reason": "%s 已摊销（凭证号 %s）"
                                      % (_period_label(year, month),
                                         _text(record.get("voucher_no")) or "生成中"),
                            "done": True, "run_id": record.get("id")})
            continue
        draft, problem, warnings = _build_amort_draft(ctx, row, resolved, year, month, amount)
        if draft is None:
            skipped.append({"id": row.get("id"), "name": _text(row.get("name")), "reason": problem})
            continue
        plan.append({"plan": row, "draft": draft, "run": record, "warnings": warnings,
                     "index": index, "amount": _money(amount)})
    return plan, skipped, problems


def _execute_amort(ctx, book_id, year, month, only, trigger):
    """执行这个月的摊销。每条计划每一期至多成功一次。

    幂等与规则那边**完全同一套**：先占台账再建凭证（见 :func:`_claim_and_create`）。
    """
    plan, skipped, problems = _amort_plan(ctx, book_id, year, month, only)
    created, failed = [], []
    if problems:
        return {"created": created, "skipped": skipped, "failed": failed, "problems": problems}
    for initial in plan:
        plan_id = initial["plan"].get("id")
        # 台账外键只会锁住计划的被引用列，挡不住并发修改总额、期数或科目。
        # “已有台账就不能改这些字段”的检查必须与执行占住同一行，并在锁后
        # 重新读取计划、构造草稿；否则更新可以先通过空台账检查，再让正在
        # 执行的旧计划落下一张与修改后计划不一致的凭证。
        row = ctx.data.lock(AMORT_PLAN_TABLE, plan_id, book_id=book_id)
        if row is None:
            skipped.append({"id": plan_id, "name": _text(initial["plan"].get("name")),
                            "reason": "摊销计划不存在，可能已被删除"})
            continue
        current, current_skipped, current_problems = _amort_plan_rows(
            ctx, book_id, [row], year, month, only=[plan_id])
        skipped.extend(current_skipped)
        if current_problems:
            failed.append({"id": plan_id, "name": _text(row.get("name")),
                           "reason": "；".join(current_problems)[:200]})
            continue
        if not current:
            continue
        item = current[0]
        row, draft = item["plan"], item["draft"]
        status, detail = _claim_and_create(
            ctx, book_id, AMORT_RUN_TABLE, {
                "plan_id": plan_id,
                "period_year": year,
                "period_month": month,
                "voucher_id": None,
                "voucher_no": "",
                "voucher_date": draft["voucher_date"],
                "amount": item["amount"],
                "trigger": trigger,
                "remark": "%s %s %s" % (_period_label(year, month), _text(row.get("name")), trigger),
            }, draft,
            lookup=lambda: _amort_run_row(ctx, book_id, plan_id, year, month))
        if status == "taken":
            skipped.append({"id": plan_id, "name": _text(row.get("name")),
                            "reason": "%s 已摊销（凭证号 %s）"
                                      % (_period_label(year, month),
                                         detail.get("voucher_no") or "生成中"),
                            "done": True, "run_id": detail.get("run_id")})
        elif status == "failed":
            failed.append({"id": plan_id, "name": _text(row.get("name")), "reason": detail})
        else:
            created.append({"id": plan_id, "name": _text(row.get("name")),
                            "voucher_no": detail.get("voucher_no"),
                            "voucher_id": detail.get("voucher_id"),
                            "amount": item["amount"], "voucher_date": draft["voucher_date"],
                            "index": item["index"]})
    if created:
        ctx.audit_write("amort_run", book_id=book_id)
    return {"created": created, "skipped": skipped, "failed": failed, "problems": problems}


def _locked_months(ctx, book_id):
    """这本账里已经结账（锁定）的月份集合 {(年, 月)}。

    锁定月份写不进凭证 —— 宿主必然拒绝。插件碰到它只能跳过：不是错误，是
    「这个月封了，等用户反结账」。
    """
    return {(int(row.get("year") or 0), int(row.get("month") or 0))
            for row in ctx.period_list(book_id) if row.get("locked")}


def _amort_missing(ctx, book_id, today, until=None, max_periods=4, locked=()):
    """算出每条计划还缺哪几期，返回 [(计划 id, 年, 月), ...]。

    **摊销的时间表是定死的**：第 k 期就是「起始年月 + k-1 个月」。所以「缺哪几期」
    是算出来的，不是「上次记到哪儿往后接」—— 漏掉的那一期始终留在待摊清单里，
    反结账后补记的就是它。

    回补上限与周期规则一致（一次最多 4 期）：刚配好计划就一次生成半年凭证，
    那几张都得手工删掉。已结账的月份由 ``locked`` 传进来、**在计入额度之前就
    跳过**：先取满 4 期再让调用方过滤，连着 4 个已锁月份就能把后面的月份永远
    挡在门外 —— 那笔费用一直摊不出去，页面上还看不出为什么。
    """
    plans = _plans_of(ctx, book_id)
    if not plans:
        return []
    locked = set(locked)
    done = {}
    for row in _read_runs(ctx, book_id, table=AMORT_RUN_TABLE):
        done.setdefault(int(row.get("plan_id") or 0), set()).add(
            (int(row.get("period_year") or 0), int(row.get("period_month") or 0)))
    limit = until or (today.year, today.month)
    missing = []
    for plan in plans:
        if plan.get("enabled") is False:
            continue
        start = _amort_start(plan)
        periods = _amort_periods(plan)
        if start is None or periods < 1:
            continue
        plan_id = plan.get("id")
        seen = done.get(plan_id) or set()
        pending = []
        for index in range(1, periods + 1):
            year, month = _amort_month_of(start, index)
            if (year, month) > limit:
                break
            if (year, month) in seen or (year, month) in locked:
                continue
            pending.append((year, month))
            if len(pending) >= max_periods:
                break
        missing.extend((plan_id, year, month) for year, month in pending)
    return missing


# --------------------------------------------------------------------------
# 注册
# --------------------------------------------------------------------------

def register(registrar):
    def chart(book_id: DbQueryId, ctx: Ctx = Depends(ctx_dep)):
        book_id = _db_id(book_id, "账套编号")
        ctx.book_read(book_id)
        return ctx.subject_read(book_id)

    def list_rules(book_id: DbQueryId, ctx: Ctx = Depends(ctx_dep)):
        """规则 + 执行台账。前端一次拿全，切账套不再发第二个请求。

        台账只回**最近 500 行**（按 id 倒序）：固定读最早 500 行时，行数一过
        500 最近月份就从页面上消失（F76）。需要整月记录时另有按月查询的路径。
        """
        book_id = _db_id(book_id, "账套编号")
        ctx.book_read(book_id)
        rows = _rules_of(ctx, book_id)
        runs = ctx.data.read(RUN_TABLE, book_id=book_id, limit=500, order_by="id desc")
        return {
            "rules": [_present(row) for row in rows],
            "runs": [_present_run(row) for row in runs],
            "max_rules": MAX_RULES,
        }

    def save_rule(book_id: DbQueryId, payload: dict,
                  ctx: Ctx = Depends(ctx_dep)):
        """新增或更新一条规则。写入 book 级表，需要账套写权限。"""
        book_id = _db_id(book_id, "账套编号")
        ctx.book_write(book_id)
        ident = payload.get("id")
        cleaned = _clean_rule(payload)
        # 规则按科目编码保存：与科目改码共用一把锁，免得改码查完引用后
        # 这里又把旧码写进来（两边都成功，规则从此指向不存在的编码）。
        lock_subject_code_configuration(ctx.db, book_id)
        if ident is None:
            rows = _rules_of(ctx, book_id)
            if len(rows) >= MAX_RULES:
                _fail("一个账套最多 %d 条周期规则" % MAX_RULES)
            if any(_text(row.get("name")) == cleaned["name"] for row in rows):
                _fail("这个账套已经有同名规则「%s」" % cleaned["name"])
            created = ctx.data.insert(RULE_TABLE, cleaned, book_id=book_id)
            ctx.audit_write("rule_created", book_id=book_id)
            return _present(created)
        ident = _db_id(ident, "规则编号")
        row = ctx.data.lock(RULE_TABLE, ident, book_id=book_id)
        if row is None:
            _fail("规则不存在，可能已被删除")
        for other in _rules_of(ctx, book_id):
            if other.get("id") != ident and _text(other.get("name")) == cleaned["name"]:
                _fail("这个账套已经有同名规则「%s」" % cleaned["name"])
        changed = ctx.data.update(RULE_TABLE, ident, cleaned, book_id=book_id)
        ctx.audit_write("rule_updated", book_id=book_id)
        return _present({**row, **cleaned, "id": ident, "updated": changed.get("updated")})

    def delete_rule(book_id: DbQueryId, rule_id: DbPathId,
                    ctx: Ctx = Depends(ctx_dep)):
        book_id = _db_id(book_id, "账套编号")
        rule_id = _db_id(rule_id, "规则编号")
        ctx.book_write(book_id)
        row = ctx.data.lock(RULE_TABLE, rule_id, book_id=book_id)
        if row is None:
            _fail("规则不存在")
        runs = _read_runs(ctx, book_id, where={"rule_id": rule_id})
        if runs:
            _fail("这条规则已经在 %d 个月记过账，先在「执行记录」里撤销对应记录再删除"
                  % len({(item.get("period_year"), item.get("period_month")) for item in runs}))
        ctx.data.delete(RULE_TABLE, rule_id, book_id=book_id)
        ctx.audit_write("rule_deleted", book_id=book_id)
        return {"deleted": 1, "name": _text(row.get("name"))}

    def preview(book_id: DbQueryId, payload: dict,
                ctx: Ctx = Depends(ctx_dep)):
        """试算：只算不记。页面在执行前先让人看清楚这个月要生成什么。"""
        book_id = _db_id(book_id, "账套编号")
        ctx.book_read(book_id)
        year, month = _year_month(payload)
        only = _id_list(payload.get("rule_ids"), "规则筛选参数不合法")
        plan, skipped, problems = _plan(ctx, book_id, year, month, only=only)
        return {
            "year": year, "month": month,
            "plans": [_present_plan(item) for item in plan],
            "skipped": skipped, "problems": problems,
        }

    def run(book_id: DbQueryId, payload: dict,
            ctx: Ctx = Depends(ctx_dep)):
        """手动执行。目标月份默认取当前月，可显式指定以补记之前的月份。"""
        book_id = _db_id(book_id, "账套编号")
        ctx.book_write(book_id)
        year, month = _year_month(payload)
        only = _id_list(payload.get("rule_ids"), "规则筛选参数不合法")
        result = _execute(ctx, book_id, year, month, only, "manual")
        result.update(year=year, month=month)
        return result

    def undo_run(book_id: DbQueryId, run_id: DbPathId,
                 ctx: Ctx = Depends(ctx_dep)):
        """撤销一条执行记录。

        只删台账，**不动凭证**：凭证是账务事实，插件无权删。删完台账后这个月会
        重新变成「可生成」，用户可以在凭证页自己决定那张凭证去留。
        """
        book_id = _db_id(book_id, "账套编号")
        run_id = _db_id(run_id, "执行记录编号")
        ctx.book_write(book_id)
        # 按主键精确读：固定 limit=500 时，行数一多最近那条就找不到（F76）。
        found = ctx.data.read(RUN_TABLE, book_id=book_id, limit=1, where={"id": run_id})
        target = found[0] if found else None
        if target is None:
            _fail("执行记录不存在")
        ctx.data.delete(RUN_TABLE, run_id, book_id=book_id)
        ctx.audit_write("run_undone", book_id=book_id)
        return {"deleted": 1, "rule_id": target.get("rule_id"),
                "voucher_no": _text(target.get("voucher_no"))}

    # ------------------------------------------------------------ 跨期摊销

    def list_plans(book_id: DbQueryId, ctx: Ctx = Depends(ctx_dep)):
        """摊销计划 + 摊销台账，并带上算出来的摊销状态。

        状态（总额 / 已摊 / 剩余 / 下一期）是**现算**的：已摊金额是台账金额的
        和，页面上看到的数不会与台账对不上。
        """
        book_id = _db_id(book_id, "账套编号")
        ctx.book_read(book_id)
        rows = _plans_of(ctx, book_id)
        runs = _read_runs(ctx, book_id, order_by="id desc", table=AMORT_RUN_TABLE)
        by_plan = {}
        for row in runs:
            by_plan.setdefault(row.get("plan_id"), []).append(row)
        locked = _locked_months(ctx, book_id)
        return {
            "plans": [_present_amort(row, by_plan.get(row.get("id")) or [], locked)
                      for row in rows],
            "runs": [_present_amort_run(row) for row in runs[:500]],
            "max_plans": MAX_PLANS,
        }

    def save_plan(book_id: DbQueryId, payload: dict,
                  ctx: Ctx = Depends(ctx_dep)):
        """新增或更新一条摊销计划。"""
        book_id = _db_id(book_id, "账套编号")
        ctx.book_write(book_id)
        ident = payload.get("id")
        cleaned = _clean_plan(payload)
        lock_subject_code_configuration(ctx.db, book_id)
        if ident is None:
            rows = _plans_of(ctx, book_id)
            if len(rows) >= MAX_PLANS:
                _fail("一个账套最多 %d 条摊销计划" % MAX_PLANS)
            if any(_text(row.get("name")) == cleaned["name"] for row in rows):
                _fail("这个账套已经有同名计划「%s」" % cleaned["name"])
            created = ctx.data.insert(AMORT_PLAN_TABLE, cleaned, book_id=book_id)
            ctx.audit_write("amort_plan_created", book_id=book_id)
            return _present_amort(created, [], set())
        ident = _db_id(ident, "计划编号")
        row = ctx.data.lock(AMORT_PLAN_TABLE, ident, book_id=book_id)
        if row is None:
            _fail("计划不存在，可能已被删除")
        for other in _plans_of(ctx, book_id):
            if other.get("id") != ident and _text(other.get("name")) == cleaned["name"]:
                _fail("这个账套已经有同名计划「%s」" % cleaned["name"])
        # 已经摊过就不能再改「这笔钱怎么分」：每期金额是按（总额、期数、期号）算的，
        # 改总额或期数会让已经摊出去的那几期与计划对不上，账上剩下多少也说不清。
        runs = _amort_runs(ctx, book_id, [ident])
        if runs:
            frozen = [label for key, label in (
                ("total_amount", "摊销总额"), ("period_count", "摊销期数"),
                ("start_label", "起始年月"), ("debit_code", "借方科目"),
                ("credit_code", "贷方科目")) if _text(row.get(key)) != _text(cleaned[key])]
            if frozen:
                _fail("这条计划已经摊过 %d 期，%s不能再改 —— 改了已摊的金额就对不上总额。"
                      "要改请先到「摊销记录」里把记录撤销。"
                      % (len(runs), "、".join(frozen)))
        ctx.data.update(AMORT_PLAN_TABLE, ident, cleaned, book_id=book_id)
        ctx.audit_write("amort_plan_updated", book_id=book_id)
        return _present_amort({**row, **cleaned, "id": ident}, [], set())

    def delete_plan(book_id: DbQueryId, plan_id: DbPathId,
                    ctx: Ctx = Depends(ctx_dep)):
        book_id = _db_id(book_id, "账套编号")
        plan_id = _db_id(plan_id, "计划编号")
        ctx.book_write(book_id)
        row = ctx.data.lock(AMORT_PLAN_TABLE, plan_id, book_id=book_id)
        if row is None:
            _fail("计划不存在")
        runs = _amort_runs(ctx, book_id, [plan_id])
        if runs:
            _fail("这条计划已经摊过 %d 期，先在「摊销记录」里撤销对应记录再删除"
                  % len(runs))
        ctx.data.delete(AMORT_PLAN_TABLE, plan_id, book_id=book_id)
        ctx.audit_write("amort_plan_deleted", book_id=book_id)
        return {"deleted": 1, "name": _text(row.get("name"))}

    def amort_preview(book_id: DbQueryId, payload: dict,
                      ctx: Ctx = Depends(ctx_dep)):
        """试算：这个月该摊哪些计划。只算不记。"""
        book_id = _db_id(book_id, "账套编号")
        ctx.book_read(book_id)
        year, month = _year_month(payload)
        only = _id_list(payload.get("plan_ids"), "计划筛选参数不合法")
        plan, skipped, problems = _amort_plan(ctx, book_id, year, month,
                                               only=only)
        return {
            "year": year, "month": month,
            "plans": [_present_amort_plan(item) for item in plan],
            "skipped": skipped, "problems": problems,
        }

    def amort_run(book_id: DbQueryId, payload: dict,
                  ctx: Ctx = Depends(ctx_dep)):
        """手动执行摊销。目标月份默认当前月，可显式指定以补记之前的月份。"""
        book_id = _db_id(book_id, "账套编号")
        ctx.book_write(book_id)
        year, month = _year_month(payload)
        only = _id_list(payload.get("plan_ids"), "计划筛选参数不合法")
        result = _execute_amort(ctx, book_id, year, month, only, "manual")
        result.update(year=year, month=month)
        return result

    def amort_undo(book_id: DbQueryId, run_id: DbPathId,
                   ctx: Ctx = Depends(ctx_dep)):
        """撤销一条摊销记录。

        只删台账，**不动凭证**：凭证是账务事实，插件无权删。删掉台账后这一期会
        重新变成「可摊」，用户可以在凭证页自己决定那张凭证去留。
        """
        book_id = _db_id(book_id, "账套编号")
        run_id = _db_id(run_id, "摊销记录编号")
        ctx.book_write(book_id)
        found = ctx.data.read(AMORT_RUN_TABLE, book_id=book_id, limit=1, where={"id": run_id})
        target = found[0] if found else None
        if target is None:
            _fail("摊销记录不存在")
        ctx.data.delete(AMORT_RUN_TABLE, run_id, book_id=book_id)
        ctx.audit_write("amort_run_undone", book_id=book_id)
        return {"deleted": 1, "plan_id": target.get("plan_id"),
                "voucher_no": _text(target.get("voucher_no"))}

    def variables(payload: dict, ctx: Ctx = Depends(ctx_dep)):
        """变量表 + 模板解析：给页面的变量选择器和实时预览用。

        纯计算，不碰任何宿主数据。它把「变量有哪些、各是多少」和「这段模板
        解析出来是什么」放在同一次响应里 —— 页面上的清单和实际写进凭证的
        文本来自同一处，不会出现清单写着 20260331、凭证里却是别的日子。
        """
        year, month = _year_month(payload)
        template = _text(payload.get("template"))
        rule_name = _text(payload.get("rule_name"))
        voucher_date = None
        raw_day = payload.get("day_of_month")
        if raw_day not in (None, ""):
            try:
                day = int(raw_day)
            except (TypeError, ValueError, OverflowError):
                _fail("凭证日期格式不正确")
            if not 1 <= day <= 31:
                _fail("凭证日期要在每月 1 到 31 号之间")
            voucher_date = _resolve_day(year, month, day)
        catalog = _variable_catalog(year, month,
                                     {"name": rule_name} if rule_name else None,
                                     voucher_date)
        values = {item["name"]: item["value"] for item in catalog}
        resolved, unknown = _resolve_template(template, values)
        return {
            "year": year,
            "month": month,
            "variables": catalog,
            "resolved": resolved,
            "unknown": unknown,
        }

    registrar.get("/chart", chart)
    registrar.get("/rules", list_rules)
    registrar.post("/rules", save_rule)
    registrar.post("/rules/{rule_id}/delete", delete_rule)
    registrar.get("/plans", list_plans)
    registrar.post("/plans", save_plan)
    registrar.post("/plans/{plan_id}/delete", delete_plan)
    registrar.post("/amort/preview", amort_preview)
    registrar.post("/amort/run", amort_run)
    registrar.post("/amort/runs/{run_id}/undo", amort_undo)
    registrar.post("/variables", variables)
    registrar.post("/preview", preview)
    registrar.post("/run", run)
    registrar.post("/runs/{run_id}/undo", undo_run)
    # 结账钩子与每日任务**不再由这里注册**：它们是宿主的流程（见
    # ``app/plugins/hooks.py`` 与 ``app/scheduler/service.py`` 的
    # ``periodic_monthly_posting``），走的是本模块那两个模块级函数。


# --------------------------------------------------------------------------
# 展示
# --------------------------------------------------------------------------

def _present(row):
    """规则回给前端时统一成普通 dict，避免 datetime 之类过不了 JSON。"""
    if row is None:
        return None
    return {
        "id": row.get("id"),
        "book_id": row.get("book_id"),
        "name": _text(row.get("name")),
        "day_of_month": int(row.get("day_of_month") or 1),
        "amount": _text(row.get("amount")) or "0.00",
        "entries": _entries_of(row),
        "remark": _text(row.get("remark")),
        "attachments": int(row.get("attachments") or 0),
        "enabled": row.get("enabled") is not False,
        "start_label": _text(row.get("start_label")),
        "end_label": _text(row.get("end_label")),
        "note": _text(row.get("note")),
        "sort_no": int(row.get("sort_no") or 0),
    }


def _present_run(row):
    return {
        "id": row.get("id"),
        "rule_id": row.get("rule_id"),
        "period_year": int(row.get("period_year") or 0),
        "period_label": _period_label(int(row.get("period_year") or 0), int(row.get("period_month") or 0)),
        "voucher_id": row.get("voucher_id"),
        "voucher_no": _text(row.get("voucher_no")),
        "voucher_date": _text(row.get("voucher_date")),
        "amount": _text(row.get("amount")) or "0.00",
        "trigger": _text(row.get("trigger")),
        "remark": _text(row.get("remark")),
    }


def _present_plan(item):
    rule, draft = item["rule"], item["draft"]
    debit = sum(Decimal(entry["amount"]) for entry in draft["entries"] if entry["direction"] == "DEBIT")
    # 分录要带上**科目编码和摘要**：试算页要让人一眼看到「这条摘要最后会写成
    # 什么」，这是变量写对没写对的唯一现场。编码从规则模板按序号取 —— 草稿
    # 里的分录与规则里的分录是同一顺序（解析不出来的科目在更早一步就整条
    # 规则报错，不会走到这里只剩一条）。
    template_entries = _entries_of(rule)
    entries = []
    for index, entry in enumerate(draft["entries"]):
        source = template_entries[index] if index < len(template_entries) else {}
        entries.append({"direction": entry["direction"], "amount": entry["amount"],
                        "summary": entry["summary"], "subject_id": entry["subject_id"],
                        "code": _text(source.get("code"))})
    return {
        "rule_id": rule.get("id"),
        "name": _text(rule.get("name")),
        "day_of_month": int(rule.get("day_of_month") or 1),
        # 金额取草稿里的借方合计，而不是规则行上的 amount：规则行的值是保存时
        # 算好的，这里按当下分录算一次，编辑到一半的规则也能显示真实合计。
        "amount": _money(debit),
        "voucher_date": draft["voucher_date"],
        "remark": draft["remark"],
        "debit_total": _money(debit),
        "entries": entries,
        # 变量名写错时说的话：试算页会显示它，记账时摘要里也会留着那个原样的
        # {xxx}，用户一眼能看出是自己写错了变量名。
        "warnings": item.get("warnings") or [],
        "already_done": item.get("run") is not None,
    }


def _present_amort(plan, rows, locked=()):
    """摊销计划 + **现算的摊销状态**。

    已摊金额是台账金额的和 —— 不另存一份，所以这里显示的数与台账永远一致。
    「下一期」是**还没摊的第一期**（按期号算，不是按台账行数）：中间漏掉一期
    （那个月结账了）时，它会留在待摊清单里等反结账后补记，而不是被后面的期
    顶掉。
    """
    total = _amort_total(plan)
    periods = _amort_periods(plan)
    start = _amort_start(plan)
    done = {(int(row.get("period_year") or 0), int(row.get("period_month") or 0))
            for row in rows}
    amortized = sum((_stored_amount(row.get("amount")) for row in rows), Decimal("0"))
    missing = []
    if start is not None and periods >= 1:
        for index in range(1, periods + 1):
            year, month = _amort_month_of(start, index)
            if (year, month) in done:
                continue
            missing.append({"index": index, "year": year, "month": month,
                            "label": _period_label(year, month),
                            "amount": _money(_amort_amount(total, periods, index)),
                            "locked": (year, month) in locked})
    today = _today()
    if plan.get("enabled") is False:
        status = "停用"
    elif start is None or periods < 1:
        status = "配置不全"
    elif not missing:
        status = "已摊完"
    elif (start[0], start[1]) > (today.year, today.month):
        status = "未开始"
    else:
        status = "进行中"
    return {
        "id": plan.get("id"),
        "book_id": plan.get("book_id"),
        "name": _text(plan.get("name")),
        "total_amount": _money(total),
        "period_count": periods,
        "start_label": _text(plan.get("start_label")),
        "day_of_month": int(plan.get("day_of_month") or 1),
        "debit_code": _text(plan.get("debit_code")),
        "credit_code": _text(plan.get("credit_code")),
        "summary": _text(plan.get("summary")),
        "remark": _text(plan.get("remark")),
        "attachments": int(plan.get("attachments") or 0),
        "enabled": plan.get("enabled") is not False,
        "note": _text(plan.get("note")),
        "sort_no": int(plan.get("sort_no") or 0),
        # —— 算出来的状态 ——
        "status": status,
        "amortized": _money(amortized),
        "amortized_periods": len(done),
        "remaining": _money(total - amortized),
        "missing_count": len(missing),
        # 待摊清单最多给 12 期：一条 120 期的计划在开始前会缺 120 期，全列出来
        # 页面没法看。剩下的看 missing_count。
        "missing": missing[:12],
        "next": missing[0] if missing else None,
    }


def _present_amort_run(row):
    return {
        "id": row.get("id"),
        "plan_id": row.get("plan_id"),
        "period_year": int(row.get("period_year") or 0),
        "period_label": _period_label(int(row.get("period_year") or 0),
                                      int(row.get("period_month") or 0)),
        "voucher_id": row.get("voucher_id"),
        "voucher_no": _text(row.get("voucher_no")),
        "voucher_date": _text(row.get("voucher_date")),
        "amount": _text(row.get("amount")) or "0.00",
        "trigger": _text(row.get("trigger")),
        "remark": _text(row.get("remark")),
    }


def _present_amort_plan(item):
    """试算页里的一条摊销：这一期摊多少、摊在哪天、两条分录是什么。"""
    plan, draft = item["plan"], item["draft"]
    entries = []
    for entry in draft["entries"]:
        entries.append({"direction": entry["direction"], "amount": entry["amount"],
                        "summary": entry["summary"], "subject_id": entry["subject_id"],
                        "code": _text(plan.get("debit_code")) if entry["direction"] == "DEBIT"
                        else _text(plan.get("credit_code"))})
    return {
        "plan_id": plan.get("id"),
        "name": _text(plan.get("name")),
        "index": item.get("index"),
        "amount": item.get("amount"),
        "voucher_date": draft["voucher_date"],
        "remark": draft["remark"],
        "entries": entries,
        "warnings": item.get("warnings") or [],
        "already_done": item.get("run") is not None,
    }


# 触发路径一：结账钩子。宿主在**顶层事务真正提交之后**才调它 —— 这条时序
# 不能变，2026-10-26 的生产自锁就是把钩子放在保存点释放时跑出来的。
def on_period_close(event: dict, ctx: Ctx) -> None:
    """结账后补记漏掉的月份。

    三个前提决定这里能做什么、不能做什么：

    1. 结账事件在**期间锁定之后**才发出（宿主先 ``p.locked = True`` 再发
       事件），所以刚被封的那个月以及链上更早的月份都已经不能记账了。
       补记对象只能是**尚未锁定**的月份（通常是「关一个旧月份时，它之后
       到上个月之间还开着的那几期」）——已经锁定的月份在这里直接跳过，
       留给用户反结账或在页面上手动指定月份处理。
    2. 钩子事件只带 ``period_id``，插件读不到宿主的 period 表，也拿不到该
       期间的年月与序号。所以补哪些月份完全由**台账本身**决定（见
       ``_missing_months``），年月直接存在台账行上，不用去猜账套的起始年。
    3. 失败**不再吞掉**（F74）：``_execute`` 把每一条失败放进返回值，这里
       统一转成 ``RuntimeError``。宿主对钩子异常的既定处理是记日志并写
       ``HOOK_EXECUTION_FAILED`` 审计 —— 用户/运维查得到是哪条规则、哪个
       月份没记上。不要再说「失败原因落在规则的失败列表里」：执行台账只有
       成功行，失败行在重试前会被删掉。
    """
    book_id = event.get("book_id")
    if not book_id:
        return
    try:
        ctx.book_write(book_id)
    except HTTPException:
        # 结账人不一定有该账套的写权限；钩子失败不能连累结账（宿主已把
        # 钩子包在 try 里，这里只是不再重复抛一次）。
        return
    today = _today()
    # 只补到**上个月**：刚封的期间已经锁了，写进去必然被宿主拒绝；当月缺没
    # 缺的，留给每日任务 —— 它在当月第一次跑的时候就会把当月补上。
    year, month = _shift_month(today.year, today.month, -1)
    # 结账动作会把 ord <= 目标期间 的整条链上锁。锁上的月份不尝试 ——
    # 宿主必然拒绝，报出来的只会是一条没有出路的失败。
    locked = _locked_months(ctx, book_id)
    failed = []
    for rule_id, gap_year, gap_month in _missing_months(ctx, book_id, today,
                                                         until=(year, month)):
        if (gap_year, gap_month) in locked:
            continue
        result = _execute(ctx, book_id, gap_year, gap_month, [rule_id], "catchup")
        for item in result.get("failed") or []:
            failed.append("%s 规则「%s」：%s" % (
                _period_label(gap_year, gap_month),
                _text(item.get("name")) or item.get("id"),
                _text(item.get("reason")) or "凭证没有生成"))
        for problem in result.get("problems") or []:
            failed.append("%s：%s" % (_period_label(gap_year, gap_month), _text(problem)))
    # 摊销也要补：结账前漏掉的期数在这里补上。**只补尚未锁定的月份** ——
    # 锁上的月份写不进去，而摊销的时间表是定死的，那一期会一直留在待摊
    # 清单里，等用户反结账后补记。
    for plan_id, gap_year, gap_month in _amort_missing(ctx, book_id, today,
                                                       until=(year, month),
                                                       locked=locked):
        result = _execute_amort(ctx, book_id, gap_year, gap_month, [plan_id], "catchup")
        for item in result.get("failed") or []:
            failed.append("%s 计划「%s」：%s" % (
                _period_label(gap_year, gap_month),
                _text(item.get("name")) or item.get("id"),
                _text(item.get("reason")) or "凭证没有生成"))
        for problem in result.get("problems") or []:
            failed.append("%s：%s" % (_period_label(gap_year, gap_month), _text(problem)))
    if failed:
        # 钩子不能静默失败：宿主会记 HOOK_EXECUTION_FAILED 审计。
        raise RuntimeError("；".join(failed[:5]))


# 触发路径二：宿主定时任务（每天 07:17 北京时间）。**按用户逐个调用** ——
# 每个持有周期记账授权、且仍启用的账号各跑一次，凭台账唯一键挡重复。
def monthly_posting(ctx: Ctx) -> None:
    """宿主定时任务：每天 07:17（北京时间）扫一次，把当月缺的规则补上。

    任务的触发时间与规则里的凭证日期**无关**。凭证日期填 31 号的规则，在
    当月 1 号这次扫描就会生成，日期照填的写（11 月没有 31 号就落到 11-30）。
    之所以每天扫而不是每月一次，是为了让停机几天后恢复时能靠幂等闸门逐日
    补齐，而不是整月漏掉。一天一次的成本只是几十行台账查询。

    宿主把这个函数**按用户**调用（``periodic_access`` 里每个仍启用、未撤销
    的账号各一次，见 ``app/scheduler/service.py``）。``ctx`` 只看得到**当前
    这个用户**有权访问的账套，写凭证也以他的身份落审计 —— 没有、也不该有一
    个统一的「执行身份」。

    多个人能访问同一本账时，他们都会跑到这条规则；真正挡住重复的是台账的
    业务唯一键，不是宿主的 ``idempotency_key``（那个只保证同一用户同一次
    运行不重放）。而且任务是**至少一次**语义：进程崩溃、租约过期重领时，
    连已经成功的用户也会再被调一次，所以这里不能假设「只会被调一次」。

    为什么按天扫而不是每月一次：规则自带「每月第 N 天」，按天扫才能在各自
    的记账日当天记上；停机后恢复也能靠幂等闸门逐日补齐。一天一次的成本只是
    几十行台账查询。

    目标月份取业务时区的**今天**，而不是这次触发的时间点：任务延迟或停机
    恢复时触发时间停在过期的那一次，用它会把「今天」算成过去，而今天恰恰是
    规则该记账的日子。

    只处理当前用户有写权限的账套 —— 只有只读权限的账号在这里直接跳过，不会
    把整次运行记成失败。
    """
    today = _today()
    errors = []
    for book in ctx.book_list():
        if not book.get("can_write"):
            continue
        book_id = book["id"]
        try:
            ctx.book_write(book_id)
        except HTTPException:
            continue
        label = (_text(book.get("company_name")) or _text(book.get("name")) or book_id)
        try:
            pending = _missing_months(ctx, book_id, today)
        except Exception as exc:
            errors.append("%s：%s" % (label, _detail(exc)))
            continue
        for rule_id, year, month in pending:
            try:
                # 不按记账日设闸门：任务每天跑，当月缺哪个月就补哪个月，凭证
                # 日期仍按规则里的「每月第几天」写。选了 31 号的规则在 11 月
                # 1 号就会生成，日期落在 11-30（11 月没有 31 号）。
                result = _execute(ctx, book_id, year, month, [rule_id], "scheduled")
            except Exception as exc:
                # 一本账的一个月出错不该连累其余月份和其余账套：这里攒起来，
                # 最后统一抛出，宿主会在运行记录里留下 FAILED 和原因，
                # 已经记好的凭证不回滚。
                errors.append("%s %s：%s" % (label, _period_label(year, month), _detail(exc)))
                continue
            # F74：``_execute`` 把逐条失败放进返回值，而三个调用方里只有
            # 手动执行会把它们显示出来。自动任务必须**如实失败** —— 否则
            # 凭证没生成、页面无记录、调度记录还是 SUCCESS，用户以为账已记好。
            for item in result.get("failed") or []:
                errors.append("%s %s：规则「%s」%s" % (
                    label, _period_label(year, month),
                    _text(item.get("name")) or item.get("id"),
                    _text(item.get("reason")) or "凭证没有生成"))
            for problem in result.get("problems") or []:
                errors.append("%s %s：%s" % (label, _period_label(year, month),
                                             _text(problem)))
        # 摊销：时间表是定死的（第 k 期 = 起始年月 + k-1 个月），所以「缺哪
        # 几期」是算出来的。**已结账的月份跳过，不算失败** —— 那个月本来
        # 就写不进去，那一期会留在待摊清单里等用户反结账后补记；把它算成
        # 失败只会让每天的任务都是红的。
        try:
            locked = _locked_months(ctx, book_id)
            amort_pending = _amort_missing(ctx, book_id, today, locked=locked)
        except Exception as exc:
            errors.append("%s：%s" % (label, _detail(exc)))
            amort_pending = []
        for plan_id, gap_year, gap_month in amort_pending:
            try:
                result = _execute_amort(ctx, book_id, gap_year, gap_month,
                                        [plan_id], "scheduled")
            except Exception as exc:
                errors.append("%s %s：%s" % (label, _period_label(gap_year, gap_month),
                                             _detail(exc)))
                continue
            for item in result.get("failed") or []:
                errors.append("%s %s：计划「%s」%s" % (
                    label, _period_label(gap_year, gap_month),
                    _text(item.get("name")) or item.get("id"),
                    _text(item.get("reason")) or "凭证没有生成"))
            for problem in result.get("problems") or []:
                errors.append("%s %s：%s" % (label, _period_label(gap_year, gap_month),
                                             _text(problem)))
    if errors:
        raise RuntimeError("；".join(errors[:5]))
