# 外部使用者反馈（2026-11-19）逐条 triage

- **反馈原文**：`MCP工具优化建议_2026-11-19.md`（仓库外，周宇翔民宿勾稽任务）
- **核对基线**：`master` `f799261`（2026-11-19 22:20，含共享卡流水↔凭证关联的**读**接口）
- **核对方式**：逐条对着代码与测试核实，不照单全收。文档写于 11-19，而工具面在
  **11-18、11-19 各做过一轮整改**（参数包装兼容、结转回显、默认含未记账、artifact 自描述），
  不少结论已经过期或归因错了。

## 0. 结论总表

| 编号 | 文档结论 | triage | 本轮动作 |
|---|---|---|---|
| A1 | 没有流水↔凭证关联写接口 | **父会话处理中**（读接口已上，写接口在做） | 不实现；评估写接口要满足的行为 |
| A2 | 已记账凭证无法修改 | **成立**（能力缺失）；「只能自己先查状态绕」不成立 | 说明里补「先反记账再改」的下一步；两段式提案留评估 |
| A3 | 无批量导出/游标，触发 compute_budget_exceeded | **部分成立**（调用量真实；该错误码不是本服务的） | 留评估 |
| B1 | `page_size` 带 `include_entries` 静默降到约 20 | **现象成立、归因不成立**；「schema 没标 max」成立 | 已修：schema 写上限 + 全部分页工具加 `paging` |
| B2 | 共享卡/普通账户参数语义反转 | **已修过**（2026-11-16 起自动改道 + 互斥参数明确报错） | 不改 |
| B3 | 自动改道后 `from_date/to_date` 静默失效 | **部分成立**（notes 已说，但没有结构化字段） | 已修：`ignored_params` |
| B4 | 结转默认值三套 | **成立**；统一默认不建议做 | 只补说明（两个工具写明对面默认相反） |
| B5 | 金额双口径 | 判断成立；**改法不建议做** | 不改（字段名已带口径） |
| B6 | 跨年需分段；越界应夹窄+warning | **不建议做**（夹窄是本项目 11-07 的 P0 事故形态） | 留评估（year 数组） |
| C1 | 凭证头字段名未文档化 | **成立，且比文档写时更成立**（outputSchema 11-18 起不发布） | 已修：说明里给字段字典 |
| C2 | 分页数组路径未文档化 | **成立**（`mp.data` 是客户端包装，不是服务端形状） | 已修：说明里写 `items[]` |
| C3 | artifact 无过期时间/续期 | **已修过**（`expires_at` + `truncated` 都在） | 不改 |
| D1 | 期间参数四种叫法 | **成立**；统一为 `period_code` 不建议做 | 不改（INSTRUCTIONS 已有对照表） |
| D2 | 科目分类三套 | 描述基本成立；**全局映射表不建议做** | 留评估 |

## 1. A 类：写侧

### A1 流水 ↔ 凭证关联写接口 —— 父会话处理中

- **读侧已上线**：`get_shared_card_voucher_links`（`app/mcp/tools/sharedcard.py:273`，master `f799261`）。
  数据源是**已经记下来的人工核对组**，一条关联连着多笔流水与多张凭证
  （`schemas.SharedCardVoucherLink` 的 `bank[]` / `vouchers[]`），两个方向都能查
  （`tx_id` / `voucher_id` / `book_id + voucher_no`），并且**不给候选**。
  这正好覆盖文档 A1 的「多笔流水↔多笔分录、不要候选推荐」两条要求。
- **写侧**（`link_shared_card_vouchers` + 插件 2.9.10 `POST /voucher-links`）不在本分支，
  **本会话不重复实现**。
- 落地时要注意：新增工具会让工具清单 18 → 19，`test_mcp_guardrails.EXPECTED_TOOLS`、
  `test_mcp_tool_descriptions.EXPECTED_TOOLS`、`test_mcp_acceptance`、
  `test_mcp_client_e2e` 四处的清单要同步；写工具要挂 `PROPOSAL_ANNOTATIONS`
  （或按人工确认口径另定），并沿用读侧那句「**没有关联不等于账上没有凭证**」。

### A2 已记账凭证无法修改 —— 成立，但「静默」不成立

- **事实**：`update_voucher` 只接受 `UNPOSTED`，服务端在**提案创建时**就挡下：
  `app/accounting/mcp_proposals.py:480-482` → `凭证 记0001 已记账，不能修改`（`bad_request`）。
  所以「agent 只能自己先查状态再绕」不准确 —— 它提交就会被拒，而且拒得说明原因。
- **缺的**是「下一步怎么办」。本轮已在 `propose_voucher_changes` 的说明里补：
  先走 `propose_accounting_changes` 的 `unpost_vouchers` 反记账，再按重新查到的 `version` 提交修改。
- **两段式提案（文档方案 1）暂不做**：反记账本身是免验证动作、现成可用；把它与「修改 + 重记」
  串成一张提案，等于把「一步改错」变成「三步，中途任何一步失败都要决定回滚语义」，
  而用户在这些中间状态里看到的是**真实的账务事实**（已记账 → 未记账）。评估见 §5.1。

### A3 批量导出 / 游标 —— 部分成立

- **`compute_budget_exceeded` 不是本服务的错误码**：`app/mcp/errors.py` 全是
  `unauthorized / forbidden / bad_request / not_found / constraint_violation / query_timeout /
  rate_limited / internal_error / not_supported`。那是**调用方运行时**的预算闸。
- 真实痛点是「一次拿全量分录要翻很多页」：页长上限 200（`app/core/config.py:625`），
  带分录的一页很容易超 64KB 阈值而被截成 20 条预览。
- 本轮只加了分页自描述（让调用方能准确估算页数），**没有**加游标或批量导出 —— 评估见 §5.2。
- 现状里已存在、可先用的小路：`include_entries=false` 先拿凭证头（体积小一个量级）、
  `ledger_balance(format="tsv")` 拿紧凑表、`monthly_detail(code_prefix=...)` 直接拿「某月某前缀的明细表」。

## 2. B 类：参数与口径

### B1 `page_size` 「降到约 20」 —— 现象成立、归因不成立（已修）

- **没有**「带 `include_entries` 就把页长降到 20」的逻辑：`clamp_page_size`
  （`app/mcp/caliber.py:283`）只按 `mcp_max_page_size=200` 夹。
- 「约 20」的真正来源是 **artifact 预览截断**：返回体超过
  `mcp_artifact_threshold_bytes=65536` 时，列表字段被截成前
  `mcp_artifact_preview_rows=20` 条（`app/mcp/artifacts.py:128`）。
- 文档说的「schema 没标 max、描述没写降级规则」**成立**，已修：
  - `PageSize` 与 `search_vouchers.page_size` 的说明写出上限；
  - 8 个分页工具的出参加 `paging{page, page_size_requested, page_size_effective,
    returned, total, has_more, capped_by}`（`app/mcp/schemas.py::Paging`）；
  - `maybe_spill` 截断后把 `paging.returned` 改成**真正内联的条数**
    （`app/mcp/artifacts.py`），说明里写明「returned < effective 是预览，不是页长变小」。

### B2 共享卡 / 普通账户参数语义反转 —— 已修过

- `account:` 传 `month` → 明确 400（`app/mcp/tools/detail.py:2462`）；
  `shared_card:` 传 `from_date/to_date` → 明确 400（同文件 `:2350`）。两者都不静默。
- **科目登记在共享卡上时，`account:` 会自动改道成整张卡**（`detail.py:2211`、
  调用点 `:2445` 起），agent 不必先调 `list_fund_sources` 判类型 —— 文档「要先判卡类型」
  这条往返已经没有了。
- 拆成两个工具**不建议**：同一件事两份说明、两条审计路径，而卡类型本来就在
  `source_id` 前缀与 `list_fund_sources.kind` 里。

### B3 改道后日期静默失效 —— 部分成立（已修）

- 现状：改道时 `notes[0]` 已经明说「你传的日期范围没有用上」（11-18 那轮加的），
  所以不完全静默；但**脚本读不到**。
- 本轮：`FundLineResult.ignored_params`（没参数被忽略时**不出现这个键**），
  改道时按实际传入逐个列出；测试 `test_mcp_shared_card_redirect.py` 钉住。

### B4 结转三套默认 —— 成立，但不统一

- 事实：`search_vouchers` 默认 `false`（`detail.py:915`）、`ledger_balance` 默认 `false`
  （`:1483`）、`monthly_detail` 默认 `true`（`:1944`）；`income_expense_trend` /
  `render_report` 恒按报表口径剔除。
- **不统一默认**：`monthly_detail` 是「明细表」，把结转分录塞回明细会让表里出现本不该进表的行；
  把前两个改成默认剔除，会改掉既有调用方（以及按账簿口径看余额的人）手里的数。
- 本轮只补说明：`ledger_balance` / `monthly_detail` 的说明都写明「另一个工具默认相反」，
  与 `search_vouchers` 原有的那句对齐；返回体本来就有 `carry_forward_excluded` 回显。

### B5 金额双口径 —— 判断成立，改法不建议

- `min_amount/max_amount` 筛单条分录，`voucher_total_min/max` 筛整张凭证借方合计，
  两者入参说明都写了口径。
- 合并成 `amount_scope` 枚举是**破坏性改名**：现存 agent 调用与外部脚本会同时失效，
  而收益只是「少一个记错的入口」。字段名本身已经写着口径，风险在「漏看」，
  用说明解决即可。

### B6 跨年 —— 不建议把越界改成夹窄

- 现状：`search_vouchers` 一次只查一个会计年度，`date_from/date_to` 越界**直接报错**
  （`detail.py:1081-1091`），错误里写了「按 year 分段」。
- **夹窄 + warning 正是这个项目 2026-11-07 评估的 P0-2 事故形态**：返回 0 条被读成
  「系统里没有数据」。报错文案已经把做法给出来了。
- 「year 传数组」是新能力，评估见 §5.3。

## 3. C 类：返回体自描述

### C1 凭证头字段名 —— 成立，而且比文档写时更成立

- 字段是 `voucher_id / voucher_no / voucher_date / total_debit / total_credit`
  （`schemas.VoucherRow`），文档取 `v.no / v.date / v.total` 当然是 undefined。
- **关键变化**：`outputSchema` 自 2026-11-18 起**不再随 `tools/list` 发布**
  （`app/mcp/server.py:428`，为把 208KB 的工具清单压掉 75%）。字段级长描述不再进
  模型上下文，**字段名只能写在工具说明里**。
- 本轮：`search_vouchers` 说明补了凭证头 + 分录 + 顶层字段清单（`items[]` 路径、`paging`）。

### C2 分页数组路径 —— 成立（`mp.data` 是客户端包装）

- 服务端的结构化回执里数组就在**顶层** `items[]` / `rows[]`；文档里的 `mp.data.items`
  是那个客户端把 `structuredContent` 包了一层之后的位置，不是服务端形状。
- 本轮已在说明里写死 `items[]`，并写清 `total / page / page_size / paging` 都在顶层。

### C3 artifact 过期 —— 已修过

- `ArtifactFile.expires_at`（UTC ISO 8601）、`truncated[]{field, returned, total}` 早就在
  `app/mcp/schemas.py` 里；TTL 默认 900 秒，INSTRUCTIONS「结果太大时」一节写明 15 分钟。
- **续期接口不建议做**：链接是短期一次性凭据，续期接口等于把它变成长期凭据；
  「再调一次工具」本来就是重新取数的正确方式。

## 4. D 类：跨工具语义

### D1 期间参数四种叫法 —— 成立，但不统一

- 现状写在 INSTRUCTIONS 的对照表里（`app/mcp/server.py:160-172`），并且明确警告
  「传错的期间参数会被静默忽略」。
- 不统一为 `period_code`：共享卡的 `month` 是**插件路由参数**、语义是「按流水月份」，
  不是会计期间；改名要同时动 5 个工具、插件路由与所有外部脚本，收益只是记忆量。
- 可选小改（未做）：给共享卡工具加 `period_code` 别名，传了就回一条「这里叫 month」的错。

### D2 科目分类三套 —— 描述基本成立，映射表不建议做

- `find_subjects` / `ledger_balance` 用 5 类枚举；`income_expense_trend` 不用枚举，
  按**自然方向**（贷=收入、借=费用）且在损益类里汇总（`app/mcp/tools/analysis.py:204-235`）；
  `render_report` 按模板公式，模板可由用户改。
- **不做全局映射表**：模板是用户可改的，跨模板/跨账套不存在唯一映射；一张表会变成
  第二套口径，维护成本高于它省下的推断，而且它是「结论表」，与「只给事实」的口径冲突。
- 更小的替代：需要归类时用 `ledger_balance` 的 `category` + `direction` 自己推，
  `income_expense_trend` 的 notes 已写明归属判据。

## 5. 结构性建议（留给用户拍板，本轮未实现）

### 5.1 A2 已记账凭证两段式修改

- **改什么**：服务端允许 `update_voucher` 对 `POSTED` 走「反记账提案 → 修改+重记提案」，
  用同一个 `idempotency_key` 串联。
- **影响**：`mcp_proposals` 的提案生命周期（现在是单段、30 分钟过期）、审核页的呈现
  （中间态必须让用户看到「这张凭证此刻是未记账」）、执行回执的两种结局。
- **迁移**：不需要数据迁移；但提案 `format_version` 要加一档。
- **更小的替代（已做一半）**：错误里给「先 unpost_vouchers 再改」的下一步。
- **风险**：三步里任何一步失败都没有自然的回滚点；反记账期间账上的数会短暂变化。

### 5.2 A3 游标分页 / 批量导出

- **改什么**（三选一）：
  1. `search_vouchers` 加不透明 `next_cursor`（以 `(voucher_date, id)` 为键，避免 offset 在数据变动时错位）；
  2. 新增只读工具 `export_vouchers(book_id, year, include_entries)`，一次给一个账套一个年度的完整分录集
     （走 artifact，不内联）；
  3. `page_size` 上限抬到 500 —— **不建议**：单页体积翻 2.5 倍，artifact 截断会把「一页」变成「20 条预览」，
   调用方反而更难估。
- **影响**：分页语义（`has_more` 与 `total` 在游标下不再可算）、artifact 叠加（游标结果超阈值怎么截）、
  审计计数口径。
- **更小的替代**：已有的 `include_entries=false` + 按需补查；`monthly_detail` 拼明细表。

### 5.3 B6 `year` 传数组

- **改什么**：`search_vouchers(year:[2025,2026])` 内部按年分段、合并分页。
- **影响**：`date_from/date_to` 的越界闸、`coverage` 按年合并、`paging.total` 跨年语义、
  科目 id 的年度校验（同一编码两个 id）。
- **更小的替代**：agent 循环调用（现状），一次一年，paging 已经能准确估页数。

## 6. 本轮改动与验证

- 代码：`app/mcp/schemas.py`（`Paging`、8 个分页出参、`FundLineResult.ignored_params`）、
  `app/mcp/tools/base.py`（`paging_block`、`PageSize` 上限）、`app/mcp/artifacts.py`
  （截断后回写 `paging.returned`）、`app/mcp/tools/detail.py` /
  `navigation.py` / `sharedcard.py`（分页块、`ignored_params`、说明）、
  `app/mcp/tools/proposals.py`（A2 下一步）、`app/mcp/server.py`（INSTRUCTIONS）。
- 测试：新增 `tests/test_mcp_feedback_2026_11_19.py`；扩了
  `test_mcp_artifacts.py`、`test_mcp_shared_card_redirect.py`、`test_mcp_tool_descriptions.py`。
- 口径未动：界面、打印、导出、REST 报表、MCP 的结转默认值都没改。
