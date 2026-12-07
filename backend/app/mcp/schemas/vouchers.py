"""凭证检索与透视分组出参模型。"""
from __future__ import annotations
from typing import Any, Optional, Union
from pydantic import Field, model_serializer
from app.mcp.schemas.common import Coverage, McpResult, Paging, _Row


class CounterpartyTotal(_Row):
    subject_id: int = Field(description="同凭证对侧科目 id，不代表与命中行一一配对")
    subject_code: str = Field(description="对侧科目编码")
    subject_path: str = Field(description="对侧科目完整路径")
    direction: str = Field(description="对侧方向：DEBIT / CREDIT")
    amount: str = Field(description="同凭证该方向该科目的金额合计，红字保留负号")
    entries: int = Field(description="参与汇总的对侧分录数")
    is_cash: bool = Field(description="该对侧科目是否现金类；不是实际付款结论")

class VoucherEntryRow(_Row):
    """凭证里的一条分录。"""

    subject_id: int = Field(description="科目 id（提案的 entries 用它）")
    subject_code: str = Field(description="科目编码")
    subject_name: str = Field(description="科目名")
    subject_path: Optional[str] = Field(
        default=None, description="完整科目路径（如「应付账款押金 › 云座2号 › 7层 › 712」），多级同名科目靠它消歧")
    direction: str = Field(description="方向：DEBIT 借 / CREDIT 贷")
    amount: str = Field(description="金额（两位小数的字符串；红字带负号）")
    summary: str = Field(description="摘要")
    matched_tokens: list[str] = Field(
        default_factory=list,
        description="这条分录**实际命中了哪几个关键词词元**（entries_filter=match_only 时尤其要看："
                    "match_only 是「任一条件命中」，同一张合并凭证里别的租户的分录也会被带进来）")
    counterparty_cash: bool = Field(
        description="对方是不是现金类科目（编码前缀 1001/1002/1012）：true＝碰到钱；"
                    "false 只说明对方不是现金类 —— 可能是负债类（只计提）、"
                    "损益类（内部抵消，**不是付款依据**）或权益类（结转），"
                    "不能读成「没付」，也不能读成「计提了还没付」")
    counterparty_cash_ambiguous: Optional[bool] = Field(
        default=None,
        description="仅当该凭证为多借多贷复合凭证且对侧同时含现金类与非现金类科目时为 true："
                    "提示 counterparty_cash 按整张凭证判定，请结合分录摘要确认该笔是否实际收付款")
    aux_ref: Optional[dict[str, Any]] = Field(
        default=None,
        description="辅助核算引用（无辅助核算时不输出）；修改带辅助核算的凭证时可原样带回")

    @model_serializer(mode="wrap")
    def _omit_empty_aux(self, handler):
        data = handler(self)
        if not data.get("aux_ref"):
            data.pop("aux_ref", None)
        if not data.get("subject_path"):
            data.pop("subject_path", None)
        if not data.get("counterparty_cash_ambiguous"):
            data.pop("counterparty_cash_ambiguous", None)
        return data

class VoucherRow(_Row):
    """一张凭证。"""

    voucher_id: int = Field(description="凭证 id")
    voucher_no: str = Field(description="凭证号")
    voucher_date: str = Field(description="凭证日期（YYYY-MM-DD）")
    status: str = Field(
        description="锁定状态：POSTED 已锁定（不可直接修改或删除，改删前需先反记账）/ "
                    "UNPOSTED 未锁定（可直接修改或删除）；两者在财务口径上完全等价")
    source: str = Field(description="来源：MANUAL 手工 / CARRY_FORWARD 结转 / …")
    remark: str = Field(description="备注")
    summary_preview: str = Field(
        default="", description="首条非空分录摘要预览（include_entries=false 时便于快速识别凭证内容）")
    entry_count: int = Field(default=0, description="该张凭证的分录总条数")
    attachments: int = Field(default=0, description="附单据张数")
    version: str = Field(
        default="",
        description="乐观锁令牌（**修改这张凭证时必须原样带回**；"
                    "令牌由 accounting.vouchers.version_token 独家生成，"
                    "不要自己拼）")
    period_code: str = Field(description="所属期间（YYYY-MM）")
    total_debit: str = Field(description="借方合计")
    total_credit: str = Field(description="贷方合计")
    entries: list[VoucherEntryRow] = Field(default_factory=list, description="分录明细")
    entries_returned: int = Field(default=0, description="本次实际内联的分录条数")
    entries_complete: bool = Field(default=False, description="是否给齐整张凭证的分录；false 时不得用于整张凭证替换")
    counterparty_totals: Optional[list[CounterpartyTotal]] = Field(
        default=None, description="include_counterparty=true 时提供：输出分录的同凭证反方向科目汇总，非一一核销或付款证明")
    is_carry_forward: bool = Field(
        default=False, description="这是不是损益结转凭证（结转凭证会把损益余额搬到本年利润，聚合时通常要排除）")

    @model_serializer(mode="wrap")
    def _omit_counterparty_totals(self, handler):
        data = handler(self)
        if data.get("counterparty_totals") is None:
            data.pop("counterparty_totals", None)
        return data

class VoucherGroupRow(_Row):
    """按 ``group_by`` 聚合出来的一组。"""

    key: str = Field(description="分组键（摘要 / 科目编码 / 期间 / 借贷方向）")
    label: str = Field(default="", description="分组键的中文名")
    vouchers: int = Field(default=0, description="该组涉及的凭证张数")
    entries: int = Field(default=0, description="该组的分录条数")
    debit: str = Field(default="0.00", description="借方合计（按列求和，负数照减）")
    credit: str = Field(default="0.00", description="贷方合计（按列求和，负数照减）")
    net: str = Field(default="0.00", description="净额（借方 − 贷方）")

class VoucherGroupTotals(_Row):
    """整组的合计（``group_by`` 的透视结果里附带的）。"""

    vouchers: int = Field(default=0, description="涉及的凭证张数")
    entries: int = Field(default=0, description="分录条数")
    debit: str = Field(default="0.00", description="借方合计")
    credit: str = Field(default="0.00", description="贷方合计")
    net: str = Field(default="0.00", description="净额（借方 − 贷方）")

class VoucherMatchedSummary(_Row):
    """命中过滤条件的分录全量聚合摘要（覆盖全部分页，免去模型手工加总）。"""

    vouchers: int = Field(default=0, description="命中的凭证总张数")
    entries: int = Field(default=0, description="命中过滤条件的分录总条数")
    debit: str = Field(default="0.00", description="命中分录借方合计")
    credit: str = Field(default="0.00", description="命中分录贷方合计")
    net: str = Field(default="0.00", description="命中分录净额（借方 − 贷方）")

class SearchVouchersResult(McpResult):
    """``search_vouchers`` 的出参：凭证检索。"""

    coverage: Optional[Coverage] = Field(
        default=None, description="本次统计实际覆盖了多少凭证（解决「静默零值」）")
    carry_forward_excluded: bool = Field(
        default=False,
        description="本次是否剔除了损益结转凭证（= 参数 exclude_carry_forward）；"
                    "false 表示结果**含结转**")

    book_id: int = Field(description="账套 id")
    year: int = Field(description="本次查的是哪一年度")
    summary: Optional[VoucherMatchedSummary] = Field(
        default=None,
        description="命中过滤条件的全量聚合摘要（凭证张数、分录条数、借方/贷方/净额合计）")
    items: list[VoucherRow] = Field(default_factory=list, description="命中的凭证")
    total: int = Field(description="命中的**凭证张数**（不是本页条数；分录条数看 matched_entries）")
    page: int = Field(description="当前页号")
    page_size: int = Field(description="每页条数（超限会被夹住）")
    paging: Optional[Paging] = Field(
        default=None,
        description="分页自描述：请求的页长、实际页长、**本次内联条数**、还有没有下一页。"
                    "翻页按 page_size_effective 算，不要按 returned（返回体过大时"
                    "内联只给前 N 条预览）")
    groups: list[VoucherGroupRow] = Field(
        default_factory=list, description="按 group_by 聚合出来的透视结果（未传 group_by 时为空）")
    group_totals: Optional[VoucherGroupTotals] = Field(
        default=None, description="聚合结果的合计（**覆盖全部分组**，不是本次返回的那几组）")
    group_total: int = Field(
        default=0, description="分组总数（**截断前**的组数；groups 最多返回 group_limit 组）")
    group_page: int = Field(default=1, description="分组当前页号")
    group_limit: int = Field(default=50, description="本次最多返回多少组（上限由服务端夹住）")
    group_scope: str = Field(default="voucher", description="聚合范围：voucher 命中凭证全部分录 / match_only 仅命中分录；不受 entries_filter 影响")
    requested_range: Optional[str] = Field(
        default=None,
        description="调用方**请求**的日期区间（YYYY-MM-DD ~ YYYY-MM-DD）；没传日期时为 null")
    actual_range: Optional[str] = Field(
        default=None,
        description="本次**实际查询**的日期区间。与 requested_range 不一致说明区间被夹过，"
                    "别把两者的差别当成「没有数据」")
    matched_entries: int = Field(
        default=0,
        description="**命中过滤条件的分录条数**（凭证张数看 total —— 两个数不是一回事）。"
                    "凭证是按分录筛的（金额区间、关键字），所以一张凭证里可能有多条分录命中；"
                    "凭证号/备注命中时整张凭证的分录都计入，摘要命中只计命中行")
    years_searched: list[int] = Field(
        default_factory=list,
        description="跨年查询（years / all_years=true）实际覆盖的会计年度列表；单年查询时不输出")
    hints: list[str] = Field(
        default_factory=list,
        description="0 命中时的智能指路建议（如其他年度/其他账套/科目表/银行流水/红字命中线索）；有命中时不输出")

    @model_serializer(mode="wrap")
    def _omit_empty_groups(self, handler):
        """没传 ``group_by`` 时不输出分组那一组键；单年与有命中时不输出多余字段。"""
        data = handler(self)
        # 有合计就说明确实聚合过（只是这一页分组为空），不能连合计一起藏掉。
        if not data.get("groups") and data.get("group_totals") is None:
            for key in ("groups", "group_totals", "group_total",
                        "group_page", "group_limit", "group_scope"):
                data.pop(key, None)
        if not data.get("years_searched"):
            data.pop("years_searched", None)
        if not data.get("hints"):
            data.pop("hints", None)
        return data
