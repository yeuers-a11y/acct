"""MCP 工具出参公共外壳与通用结构。"""
from __future__ import annotations
from typing import Any, Optional, Union
from pydantic import BaseModel, ConfigDict, Field

CURRENCY = "CNY"


class ArtifactCut(BaseModel):
    """哪一组被截成了预览。"""

    model_config = ConfigDict(extra="allow")

    field: str = Field(description="被截断的字段名，如 items")
    returned: int = Field(
        description="内联给了几条；**0 = 一条都没内联**（服务端设成只给链接）")
    total: int = Field(description="实际共有几条（其余的只在文件里）")

class ArtifactFile(BaseModel):
    """完整结果的文件链接。

    **只在返回体过大时出现**（见 ``app/mcp/artifacts.py``）：此时若干列表被
    截成预览，完整 JSON 在这条链接里。链接是短期有效的临时凭据。
    """

    model_config = ConfigDict(extra="allow")

    artifact_id: Optional[str] = Field(
        default=None, description="产物 id，可传给 read_artifact(artifact_id=...) 分页/过滤读取完整数据")
    url: str = Field(description="完整结果的下载链接（JSON，短期有效）")
    expires_at: str = Field(description="链接失效时间（UTC，ISO 8601）")
    bytes: int = Field(description="完整结果的大小（字节）")
    format: str = Field(default="json", description="文件格式")
    truncated: list[ArtifactCut] = Field(
        default_factory=list,
        description="被截掉的字段：内联只有前 N 条（returned=0 表示一条都没内联），"
                    "其余全在文件里")

class Paging(BaseModel):
    """一次分页调用的**自描述**：这一页本来装多少、实际内联了多少、后面还有没有。

    **为什么要有它。** ``page_size`` 是「本页本来能装多少」，不是「这次给了
    几条」：返回体过大时内联列表会被截成前 N 条预览（见 ``artifact``）。
    只给一个页长时，调用方会把「内联 20 条」当成「页长 20」，按它算翻页
    次数就会多算好几倍，甚至以为还有十几页没取。
    """

    model_config = ConfigDict(extra="allow")

    page: int = Field(description="当前页号（从 1 起）")
    page_size_requested: int = Field(
        description="调用方请求的每页条数（没传时为服务端默认，通常是 50）")
    page_size_effective: int = Field(
        description="服务端**实际采用**的页长（超过上限会被夹住，见 capped_by）。"
                    "**翻页请按它算**，不要按 returned")
    returned: int = Field(
        description="**本次内联返回了几条**。返回体过大被截成预览时会小于页长 —— "
                    "那说明完整数据在 artifact 里，不说明后面没有数据")
    total: int = Field(description="过滤后的总条数（不是本页条数）")
    has_more: bool = Field(
        description="按 page_size_effective 翻页，后面还有没有下一页")
    truncated: bool = Field(
        default=False,
        description="**本页的明细被截了**：完整数据在 artifact.url 里（可能一条"
                    "都没内联，returned 就是 0）。为 false 表示这一页是全量。"
                    "**has_more=false 不代表这一页拿全了** —— 那是说没有下一页")
    capped_by: Optional[str] = Field(
        default=None,
        description="页长被夹住的原因；null = 没被夹。max_page_size = 超过服务端上限"
                    "（page_size_effective 就是上限）")

class McpResult(BaseModel):
    """所有工具出参的公共外壳。

    ``caliber`` 与 ``notes`` 是**每个工具都有**的两项 —— 前者说「这份数在
    哪个口径下」，后者用人话解释「这个口径意味着什么」。agent 靠这两项
    判断手里的数能不能直接念给用户听。
    """

    model_config = ConfigDict(extra="allow")

    caliber: str = Field(description="口径标识：这个数是在哪套口径下取出来的")
    notes: list[str] = Field(
        default_factory=list,
        description="口径说明（人话）：agent 要靠它判断这个数能怎么用",
    )
    currency: str = Field(
        default=CURRENCY,
        description="金额单位：人民币元（两位小数，以字符串承载，避免浮点误差）",
    )
    #: 出错的结构化回执。**成功时恒为 null**。
    #:
    #: 为什么要把它**声明**在出参模型里（而不是只在出错时才塞进字典）：
    #: 出参模型是运行时校验与 ``structuredContent`` 的唯一契约（outputSchema
    #: 自 2026-11-18 起不再随 ``tools/list`` 发布，见 ``server.py`` 的
    #: ``AcctMCPServer``）；出错时回的那个结构体也必须符合本模型 —— 必填
    #: 字段补上类型对得上的占位值，错误本身放在 ``error`` 里。退回
    #: ``{code, message}`` 会让按模型对账的客户端与测试直接判不合规。
    error: Optional[dict[str, Any]] = Field(
        default=None,
        description=("出错的结构化回执：{code, message, detail}；成功时为 null。"
                     "detail 放原始异常的摘要，让「为什么出错」在回执里就看得见。"),
    )
    #: 完整结果的文件链接。**只在返回体过大时非 null** —— 那时列表字段只给了
    #: 前若干条预览（见 ``truncated``），其余可以打开链接下载。
    artifact: Optional["ArtifactFile"] = Field(
        default=None,
        description=("完整结果的文件链接：**只在返回体过大时出现**。出现时说明"
                     "列表字段被截（见 truncated：前 N 条，或一条都不内联），"
                     "完整数据在 url 里，链接短期有效。为 null 表示这次就是全量。"),
    )

class _Row(BaseModel):
    """行级模型的公共配置。"""

    model_config = ConfigDict(extra="allow")

class Coverage(_Row):
    """本次统计实际覆盖了多少凭证与期间。

    **这个块存在是为了让「0」不再歧义。**

    一个工具返回「本期收入 0.00」时，看 ``coverage`` 就能区分：

    * ``completeness == "NONE"`` ⇒ 这个区间确实一张凭证都没有（没有业务）；
    * ``completeness == "FULL"`` ⇒ 区间内有凭证（按全部凭证统一口径统计，不区分已记账/未记账）。
    """

    vouchers: int = Field(
        default=0,
        description="区间内的凭证总张数（按期间统计，不随科目 / 关键字过滤收窄）")
    periods_with_data: int = Field(default=0, description="有凭证的期间数")
    periods_total: int = Field(default=0, description="期间总数")
    completeness: str = Field(
        default="FULL",
        description="覆盖度：FULL 区间内有凭证 / NONE 区间内一张凭证都没有")

class SubjectRef(_Row):
    """科目的紧凑引用（付款类工具里出现）。"""

    id: int = Field(description="科目 id（**年度专属**，跨年不通用）")
    code: str = Field(description="科目编码")
    name: str = Field(description="科目名")
    category: str = Field(description="科目类别英文码：ASSET / LIABILITY / EQUITY / COST / PROFIT")
    direction: str = Field(description="科目自然方向：DEBIT 借 / CREDIT 贷")

class ReportTemplateRef(_Row):
    """报表模板。"""

    id: int = Field(description="模板 id")
    code: str = Field(description="模板编码，如 INCOME_SHEET")
    name: str = Field(description="模板名")
    type: str = Field(description="报表类型")
    builtin: bool = Field(description="是否内置基线")
