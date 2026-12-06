"""MCP 服务本体：工具注册表、子应用工厂。

**这一层只做三件事**：建 ``MCPServer``、把工具注册进去、把子应用包成父应用
能挂的一条路由。工具的实现分散在 ``app/mcp/tools/`` 下六个模块里
（导航 / 明细 / 分析 / 资金卡 / 提案 / 报表），各自导出 ``register(server)`` ——
分开是因为它们是六块独立的业务语义，合在一个文件里会有六百行以上的单文件。

**传输方式：Streamable HTTP + stateless。**
生产是 4 worker 多进程（``scripts/start_server.py``）。有状态的 MCP session
会把 ``initialize`` 与后续调用分散到不同 worker 上，于是「刚初始化完就
报 session not found」。``stateless_http=True`` 每次请求独立建传输，规避
这个问题。

**DNS 重绑定防护。**
传输层自带这层防护（校验 ``Host`` / ``Origin`` 头，挡的是「恶意网页把
浏览器指向本机服务」）。配置了 ``MCP_ALLOWED_HOSTS`` 就开，没配就关。

为什么没配时是**关**而不是「只放行 localhost」：这个端点的第一道闸是
**每次请求都校验的 bearer 令牌**，而生产没有 CORS 中间件（跨源读不到
响应、也带不上 ``Authorization`` 头）—— 浏览器侧的 DNS 重绑定拿不到令牌，
读不到任何数据。而 fail-closed 在这里有个更糟的表现：服务看起来装好了，
却把每一个外部 agent 都挡在外面，运维看到的是一个不透明的 421 而不是
一句配置提示。所以选了「没配就关 + 启动时明确告警」，把决定权交回给
运维 —— 要这层防护，配一行环境变量即可。
"""
from __future__ import annotations

import logging
from typing import Optional

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette

from app.core.config import mcp_allowed_host_list, settings

from app.mcp import prompts
from app.mcp.asgi import MCP_INNER_PATH, MCP_PATH, build_mcp_asgi
from app.mcp.tools import analysis, detail, navigation, proposals, reports, search, sharedcard

log = logging.getLogger("cwq")

#: 连上时 agent 看到的说明。**这是 agent 理解口径的第一入口** ——
#: 它拿到的每个数都带着 ``caliber`` 与 ``notes``，而这里解释这两个字段
#: 是什么意思、为什么两次调用同一个问题的答案可能不同。
INSTRUCTIONS = """\
本服务是「财务记账系统」的账套数据接口。外部 AI agent 通过它查询账套，
回答「最近一笔租金是什么时候付出去的」「这个月电费付了吗」「今年收入
费用怎么变」这类会计问题；另外有三个写入入口：改账务数据走「改账」
一节（受控写入），改报表模板走「改报表」一节，把共享卡的流水与凭证
关联起来走「对账关联」一节（写的是核对记录，不是凭证）。

## 读什么

* 用户语焉不详（没说哪本账、哪一年、或不知道关键词/金额在科目、凭证摘要、银行流水还是发票里）时，首选 `global_search`：
  一次调用横跨全部有权限的活跃账套（支持空格多词 AND、自动识别 `2#712` / `2#712黄晓楠` 等混合标识联合匹配科目全路径与摘要、纯数字自动按绝对值反查金额、原生跨年日期范围），
  直接给出按「账套×年度」分布的 `book_hits[]`、命中分录最常落脚的 `touched_subjects[]`（含完整 `path` 与 `subject_id`，即使关键词只写在摘要里也能直接定位科目）与各维度 Top-N 预览及 `next_steps[]`，定位后再用下方专业工具精查；
* 先摸清在哪本账、哪一期、哪个科目：`list_books`（有哪些账套、各自在记哪一年、
  初始化到哪一步、账套口径备忘 `accounting_notes`）→ `list_periods`（这本账有哪些期间、哪些已结账）→
  `find_subjects`（按编码/完整路径找科目，每个科目均返回 `path`，支持 `path_prefix` / `parent_code` / `max_level`，`code_prefix` 默认父级优先，只要末级就传 `only_leaf=true`）→
  `accounting_context`（这本账的科目、期间、口径备忘与报表模板一览）；
* 凭证明细与科目余额；
* 「钱到底付出去没有」要自己推：分录上的 `counterparty_cash` 只说对方是不是
  现金类科目。对方现金类 ⇒ 钱付了；负债类 ⇒ 只计提没付；损益类多半是内部
  抵消、权益类多半是结转本年利润 —— 这两类只动账面、不动钱。`false` 不等于
  没付，判据与例外见 `search_vouchers` 的描述。付款金额按整张凭证里该科目的
  分录合计，只取其中一条会差一个数量级；一条都没有 ⇒ 这个期间没有记录；
* 资金卡（普通账套银行账户按单成员卡处理，跨账套卡按共享卡处理）的银行资金线
  与账面资金线（`list_fund_sources` / `get_fund_line` /
  `get_shared_card_ledger_line` / `get_account_ledger_line`），以及共享卡上
  流水与凭证的关联（`get_shared_card_voucher_links`）；
* 收支趋势与内置报表（资产负债表 / 利润表）。传 `book_ids` 可以一次看多本账
  （`book_id` 仍是锚点）：结果是逐账套的，在 `books[]` 里；顶层字段仍只属于
  锚点那本。这两个工具都不给跨账套合计 —— 各账套的期间覆盖与科目表年度不同，
  把它们的数相加不是任何已定义的口径，不要当集团数报出去。报表跨账套要传
  共同的 `period_code` 与内置 `template_code`（`template_id` / `period_id`
  是账套内的 id，跨账套会被拒绝）。

## 不读什么

* 不提供任意 SQL 或原始表达式入口。
* `get_fund_line` 只读银行侧；普通账户的账面侧用 `get_account_ledger_line`
  （逐笔分录 + 每一笔之后的余额，与共享卡账面侧同一套字段与 `reconciled` 口径）。
  没有对账单时 `notes[]` 会说明银行侧是空的 —— 那时只有「账上那一本」，
  没有可对的对象。AI 不修改匹配或凭证。
* 共享卡的账面侧用 `get_shared_card_ledger_line`：它读各成员账套登记科目上的
  逐笔分录，不必先上传对账单 —— 没有对账单时 `notes[]` 会说明银行侧是空的，
  那时只有「账上那一本」，没有可对的对象。

## 改账：免验证的直接做，要验证的给人看

`propose_voucher_changes` 把「想改什么」提交成一张待人工审核的提案（支持在同一份提案里
合并新增、修改、删除未记账凭证，支持跨年批量与历史日期补录）—— 它一定要本人复核密码确认才落库。

`propose_accounting_changes` 提交删除凭证、科目维护、记账/反记账（回执直接附带最新 `version`）、
整理（支持多期间批量）、结转损益、结账/反结账。返回有两种结局，由服务端按密码策略决定，不是
agent 能选的：

* 免身份验证的动作（记账/反记账、结转损益、结账/反结账、科目创建/删除、
  无余额的科目改名、科目改编码、距今不超过 2 个月的整理）
  当场执行并落库：返回 `status=APPLIED`、
  `executed_directly=true` 与逐动作回执，没有审核链接，也不需要用户确认；
* 需要身份验证的动作（删除凭证、有余额的科目改名、距今超过 2 个月的整理）
  只生成待审提案：返回 `status=PENDING` 与 `review_url`，业务数据一个数
  都没变。

`get_change_proposal` 传 `proposal_id` 查单张提案状态与回执，不传则列出本人近期/待审提案摘要。

所以对用户说话要分两种：

* 拿到 `executed_directly=true`：账已经改了。照回执说「已记账」「已结转」
  「已结账」，不要再说什么「等你确认」；
* 拿到 `status=PENDING`：业务数据一个数都没变。把 `review_url` 给用户，
  说「已生成待审核方案，账务数据尚未修改」。

`propose_voucher_changes` 确认后保存的凭证默认为未锁定状态（可继续修改或删除；
如需防改删可再执行记账），且不会触发任何实际资金付款。

网络中断或结果不明时用同一个 `idempotency_key` 重试：拿到的是同一张提案／
同一份回执，不会落两次；换键会被当成另一批业务，真的会落两次。反过来，
提案已经过期/失效/驳回时同键重试拿回的仍是那张死提案（不可确认）——
要重新提交必须换一把新键，并先把阻塞原因解决掉。

## 改报表：直接做，不需要二次审批

报表模板就是「这本账怎么算账」的定义 —— 哪些行、哪些列、每一格取什么数。
`get_report_design` 读它的结构，`modify_report` 改它。动作清单、字段、公式
改写与乐观锁的口径都在工具描述里，这里只说三件会踩的事：

* 改之前先读一次 `get_report_design`：行号与列号要以读到的为准，
  公式里的引用用的就是它们。
* 内置报表的原版改之前会自动复制一份到本账套（写时复制）—— 改的是
  副本，别的账套看到的还是原版；回执里 `forked=true` 就是这个意思。
* 改完直接落库、没有审核链接（报表改动本来就不需要身份验证）：业务数据
  已经变了，照回执说「已经改好」，不要说「等你确认」。它不幂等 ——
  要防重复提交就把读到的 `structure_digest` 填进 `expected_digests`。

## 对账关联：直接做，写的是核对记录

`link_shared_card_vouchers` 把流水与凭证关联成一条核对记录 —— 就是人在
「流水对账」页点「确认核对」的同一件事。当场写入、不需要二次确认；它写的是
核对组，不是凭证、也不动账上的数。`unlink_shared_card_vouchers` 撤销
一整条关联（同样的开关、同样当场生效）—— 要改关联关系就撤销后重建：
撤销的是整组，组里的流水与分录回到「待核对」，凭证一个都不动。

* 一组可以含多笔流水、多笔分录（一对多、多对多都是常态）；两侧不是等额时
  必须在 `note` 里写容缺原因 —— 差额容许存在，但不许悄悄存在；
* 校验与页面同一套：方向、归属冲突、既有凭证、已被别的组占用、来源在操作
  期间变化 —— 任何一条不过就整组不写入，不会有半组。各动作的完整字段
  （含 `merge_group_ids`、`tx_ids` 留空时的账面互抵/容缺规则）见工具描述；
* 建完用 `get_shared_card_voucher_links` 回查再向用户复述；撤完照回执里的
  `bank_ids` / `entry_ids` 说清撤掉的是哪一组。

## 口径（每个返回体都带 `caliber` 与 `notes[]`，请一并读）

* 金额单位是元，两位小数，以字符串承载（避免浮点误差），并带
  `currency: "CNY"`。
* 负数是红字（冲销），不是负数金额。
* 不区分已记账/未记账财务口径：本系统中凭证的「已记账（`POSTED`）/ 未记账（`UNPOSTED`）」
  仅表示凭证是否已锁定（不可直接修改或删除），在财务意义上完全等价。所有查询、余额、明细、
  趋势、报表与对账工具均统一纳入全部凭证，不再提供 `include_unposted` / `status` / `posted`
  口径筛选，回答用户财务问题时也不要区分或提醒「含未记账凭证」。仅 `search_vouchers` 返回的
  凭证项保留 `status` 字段，用于在修改或删除凭证前判断是否需要先反记账解锁。
* 损益类取数用报表口径（排除结转凭证），余额类用账簿口径（含结转）。
  两个口径的差额恰是结转凭证金额，返回体的 `notes[]` 会写明差多少。
* 「今年」指这个账套当前在记的那一个会计年度，不是服务器日历年。
* 科目表每个会计年度各有一份：同一编码在不同年度是两行、两个 id。
  跨年请按 `year` 显式指定，不要把上一年的科目 id 传进来 —— 传了会被挡下
  （`bad_request`，错误里直接说明该 id 属于哪一年），不会静默返回空。

## 期间与日期参数：几套写法，别互相串

| 工具 | 期间参数 | 日期参数 |
|---|---|---|
| `ledger_balance` / `monthly_detail` / `get_account_ledger_line` | `period_code`（`YYYY-MM`）；区间另加 `from_period_code` | 无 |
| `search_vouchers` | `period_code`（可选，`YYYY-MM`；一次只查一个会计年度） | `date_from` / `date_to`（`YYYY-MM-DD`） |
| `get_fund_line` | `month`（仅共享卡） | `from_date` / `to_date`（普通账户，`YYYY-MM-DD`，词序与上面相反） |
| `get_shared_card_ledger_line` | `month`（`YYYY-MM`） | 无 |
| `get_shared_card_voucher_links` | `month`（`YYYY-MM`，按流水月份筛） | 无 |

传错参数名会直接返回 `bad_request` 并提示正确参数名，不再静默忽略（例如给共享卡传
`period_code` 会提示改用 `month`）。

## 看到 0 之前，先看 `coverage`

凡取凭证金额的返回体（`search_vouchers` / `ledger_balance` /
`monthly_detail` / `income_expense_trend` / `render_report` /
`get_account_ledger_line`）都带一个 `coverage` 块，
读数之前先读它：

| 字段 | 含义 |
|---|---|
| `vouchers` | 区间内的凭证总张数（按期间统计，不随科目 / 关键字过滤收窄） |
| `periods_with_data` / `periods_total` | 有凭证的期间数 / 区间内期间总数 |
| `completeness` | `FULL`（区间内有凭证）/ `NONE`（区间内一张凭证都没有） |

`completeness` 为 `NONE` 时的 0 是「这个区间没有业务」，不是「算错了」。

## 回答用户时：口径要用大白话讲

只回答用户直接问的那一项：单值问题用 1～2 句话直接给结论，不要画表；仅在
用户问多项、多期或明确要求明细/对比时，才用 Markdown 表格或图表。严禁主动附带：
用户未问的其他款项（如问某项押金/费用时，不提其他押金、违约金或无关往来）、同科目
其他主体余额、你的后台排查/拆分过程，以及任何“另外/需要提醒的是/顺带说明”的延伸
内容。不要在回复中提到字段名、状态值、id 等内部参数。

口径与限制仅在必要时补一句：结合本次结果里的 `notes[]` 和 `coverage` 判断，
仅当所问结果本身不完整、被截断，或存在影响结论的口径差异（如结转、跨账套、共户拆分）时，
才用大白话补一句提醒；其他情况一律不补（已记账与未记账在财务口径上完全等价，不要因此补提醒）。需要提醒时按下面口径说：

* 区间没有凭证：说「这个期间没有查到凭证」，不要把它扩大成「从来没发生过」。
* 只有计提、没有现金类对方科目：说「记了应付，还没有查到钱付出去」。
* 报表数与余额数因结转不同（且涉及对比或差异说明）：说明一个是报表展示口径、
  一个是账上余额口径，并点明差异来自结转；不要把差异直接说成错误。
* 报表被质量闸拦下（`constraint_violation`）：用大白话说明差多少、缺哪几个科目
  （`error.detail.checks` 里有），并说清「这张表不可信」；不要绕过闸门改口径
  凑一个能用的数，也不要把 `allow_degraded=true` 拿到的降级结果说成「表已经平了」。

引用的数字、日期、凭证号须与结果一致，不自行改数或补猜。若结果提示不完整或无法判断，
补一句说清限制；需要时再补查，不要把不确定的结果说成确定结论。

## 结果太大时：只内联了前几行，完整数据在链接里

返回体过大时（一页 200 张凭证就有几百 KB），服务端只内联每组前若干行，
另给一个 `artifact` 块：

```json
{"artifact": {"url": "https://…/api/mcp/artifacts/<随机串>", "expires_at": "2026-11-17T08:15:00Z",
              "bytes": 286412, "format": "json",
              "truncated": [{"field": "items", "returned": 20, "total": 200}]}}
```

* `truncated` 说明哪一组被截掉了 —— 内联的只是前 N 条，不是全部；
  `returned` 也可能是 0：那表示服务端设成「大结果只给链接」，一条明细都没内联；
  `field` 可能是 `items[0].entries` 这样的嵌套路径，表示凭证还在、但该张分录被截；
  预览按实际序列化字节收敛，`returned=0` 不代表查询没有数据；
* 同时看 `paging.returned`（本次内联了几条）与 `paging.page_size_effective`
  （实际页长）：两者不等只说明被截成了预览，不说明页长变小、也不说明
  后面没有页了 —— 翻页按 `page_size_effective` 算；
  `paging.truncated=true` 表示这一页的明细被截了（`has_more=false` 只说没有
  下一页，不说这一页拿全了）；
  需要逐笔核对时，把链接交给用户打开下载完整 JSON；
* 链接短期有效（默认 15 分钟），过期就没了；要重新取就再调一次工具；
* 链接是临时凭据：只给用户本人，不要贴到公开地方；
* 回答用户时要说清「结果较多，完整数据在链接里（短期有效）」；`returned` 不是 0 时
  补一句「只显示了前 N 行」，不要拿预览当全量去下结论（尤其不要据此说「总共就这些」）。

## 出错时怎么读

出错返回 `isError=true`。默认紧凑模式下正文直接给出极简回执：

```text
error: bad_request | 中文错误说明
detail: {...}
notes: ...
```

若启用了 JSON 模式或保留了 `structuredContent`，同一份结构化回执为：

```json
{"caliber": "error", "notes": ["..."], "error": {"code": "bad_request", "message": "...", "detail": {...}}}
```

* `error.code` 给分支用：`unauthorized` / `forbidden` / `bad_request` /
  `not_found` / `constraint_violation` / `query_timeout` / `rate_limited` /
  `internal_error` / `not_supported`；
* 未知参数、参数校验失败与工具内部错误均走同一套错误格式；
* `error.message` 是中文、可直接读；
* `error.detail` 是原始异常的摘要 —— 出错先看它，不要只猜 `code`。

## 几个容易问错的口径

* `income_expense_trend` 的同比只比同月区间（本年有数的那几个月 vs 上一年
  同样的那几个月），两段区间在 `yoy_basis` 里；没有共同月份就不给数字。
* `search_vouchers` 的分组默认按 |净额| 降序取前 `group_limit` 组，但
  `group_total` 与 `group_totals` 始终是全部（不过滤、不分页）分组的数。
* `search_vouchers` 默认一次只查一个会计年度：`date_from`/`date_to` 超出该年度
  窗口会回 `bad_request`，不会被悄悄夹窄成「0 条」（那会被读成「系统里没有
  数据」）；跨年传 `years=[2025,2026]` 或 `all_years=true`，或改用 `global_search`。
* 每张凭证带 `version`（乐观锁）：修改或删除凭证前先用 `include_entries=true` 查全，
  若 `status=POSTED`（已锁定）需先走 `propose_accounting_changes` 的 `unpost_vouchers` 解锁，
  再把 `version` 原样带进 `expected_version`；带旧值会被拒，不会按当前值重新解释。
* `keyword` 只搜凭证文字，按科目名找用 `subject_keyword`，拿不准用 `any_keyword`；
  `min_amount`/`max_amount` 筛的是单条分录，按整张凭证合计反查用
  `voucher_total_min`/`voucher_total_max`。返回 0 条时先看 `hints[]`
  （服务端已探测其他年度/账套/科目名/银行流水/红字线索）。
* `exclude_carry_forward` 同名不同默认：`monthly_detail` 默认 true（剔结转），
  `search_vouchers` / `ledger_balance` 默认 false（含结转）—— 同一件事两种口径，
  统计损益时两者会差出一个结转金额。查损益科目请显式传
  `exclude_carry_forward=true`。
* 「POSTED」在资金流水行（`get_fund_line`）上表示这条流水已关联到某张凭证；
  在 `search_vouchers` 凭证项上表示该凭证已锁定（不可直接修改或删除）。
* `render_report` 默认紧凑（只给有值的单元格，列名与列口径在顶层 `columns[]`
  声明一次）；质量闸不过就报错而不给数字（四种情形与 `allow_degraded`
  见工具描述）。资产负债表右半侧的行名在 `rows[].right_label`，列归属在
  `columns[].side`；模板优先用 `accounting_context.templates` 里
  `builtin=false` 的那个 `template_id`。
* `ledger_balance` 默认不返回全 0 的科目行（`include_zero=true` 看全表），
  每行带 `subject_id`，可直接喂给 `search_vouchers` / `get_account_ledger_line`；
  损益类行带 `contains_carry_forward`，统计收入/费用传
  `exclude_carry_forward=true`。给区间（`from_period_code` + `period_code`）时，
  期初 = 起始期自己的期初（= 上一期期末），与单期查询同一口径。
  要「某月某科目前缀下的逐笔明细表」用 `monthly_detail`，不必按科目逐个查。
* `find_subjects` 可不传 `book_id` 跨全部活跃账套查找；每个科目带完整 `path`，
  跨父子级 `keyword`（如 `'2#712'`）、`path_prefix`、`include_balance=true` 都支持。
* 共户明细科目（按铺位/房号/部门/公共户建树）：同一末级科目可能混有历史租户或多名往来主体，
  末级科目余额 ≠ 单户余额。查具体某人押金或欠款时，不要直接把末级科目期末余额报成单户余额，
  应调 `get_account_ledger_line(subject_code=..., from_period_code="earliest", keyword=人名, include_counterparty=true)`
  按分录摘要拆分核对（`summary` 与行上 `book_balance` 为全科目余额，`filtered_summary` / `filtered_balance` 为命中摘要的发生净额与滚动净额；
  `periods_mode` 默认 `auto`，拆户自动省去全口径 `periods`、普通查询只输出有发生额的月份，需完整逐月传 `periods_mode="full"`；
  大明细可配 `format="tsv"` / `fields` 精简返回体）。
* 复合凭证查明细优先用 `entries_filter="match_only"`：多租户/多笔合并的大凭证默认 `entries_filter="all"` 会返回大量无关分录并触发 artifact；
  同时若分录标了 `counterparty_cash_ambiguous=true`（多借多贷且对侧同时含现金与非现金科目），`counterparty_cash` 为整张凭证级判定，请结合摘要确认实际收付款。
* 账套口径备忘（`accounting_notes`）由 AI 自主维护：`list_books`、`accounting_context` 与 `global_search` 会返回账套专属口径备忘（如铺位口语对应关系、共户拆户约定），遇到时必须遵循。当你在查账中经事实核实、或用户明确确认了某本账的长期口径约定时，可调用 `update_book_notes` 直接更新落库（不动账务数据、无需审批；先读原值合并后写回，并带上 `expected_previous`）。不要自动生成草稿，不要写入一次性余额数字或未经核实的猜测。

## 资金卡：一个普通账户或一张跨账套卡

用户有多个账套、用的是同一张银行卡时，对账单只有一份，而各家账上
各记了一部分。共享卡工具组给的就是这件事需要的两条线：

* `list_fund_sources` —— 这本账可用的资金卡：1002 末级银行科目按单成员卡列，
  没有对账单也列（`has_statement=false`）；共享卡只列「这本账是它的启用成员」的，
  命中后 `members` 完整列出全部启用成员（不裁剪）；
* `get_fund_line` —— 银行侧，普通账户与跨账套共享卡统一入口，多份对账单重叠的
  同一笔已经合并成一笔。`status=POSTED` 说明流水已关联凭证；
  `row_status` 只筛 `rows` 与分页 `total`，不动 `summary`、`issues` 与余额
  （先合并来源、再筛选、最后分页）；`OPEN` 或无关联都不能证明账上没从别的入口制证；
* `get_shared_card_ledger_line` —— 共享卡账面侧：各成员账套登记科目上的逐笔分录
  与逐期期初/借方/贷方/期末，不必先有对账单；
* `get_shared_card_voucher_links` / `link_shared_card_vouchers` /
  `unlink_shared_card_vouchers` —— 流水↔凭证的人工核对组（一对多、多对多）：
  只给已经记下来的，不给候选；撤销撤的是整组，凭证一个都不动。字段、状态取值、
  容缺与合并规则见各工具描述。
两种共享卡资金线的 `reconciled` 仅表示该笔当前进入有效人工核对组，
不是余额相等的标志；false 不证明历史上从未核对。
对账就是拿这两条线自己逐笔比：银行有账上没有、账上有银行没有、归属到哪本账。
宿主不提供候选配对，也不替你算两侧差额 —— 那些是结论，不是事实；
人已经确认并记下来的关联（`get_shared_card_voucher_links`）是事实，可以直接引用。

三条必须记住的口径：

1. 两侧不能直接相减。银行侧是这张卡的流水；账面侧是各成员账套登记
   科目的合计 —— 登记科目里可能还有现金等不属于这张卡的业务，两边的区间
   与口径都不同。算出来的差只是待查的线索，不是账实差错的结论。
2. 「银行有、账上没有」不等于漏记。那笔钱可能记在登记范围之外的科目上，
   也可能压根不是业务支出。
3. 跨账套共享卡归创建它的账号所有。看不到别人的卡；工具返回空列表就是真的
   没有这张卡。

这几段读的是宿主自己算出来的那两条线（共享卡表与算式都在宿主里，口径只有
一份），不是另算一遍。
功能未部署、未启用或版本不支持时返回中文 `not_supported`，请联系管理员；
账号没有权限时仍返回权限错误。不要把不可用或无权限读成「没有共享卡」。

## 紧凑响应格式说明

* 工具返回采用紧凑文本：顶层元信息按 `k=v` 以 `|` 分隔排列，子对象按 `块名: k=v ...` 排列；含空格、`=`、`|`、`"`、`]` 或换行的值用 JSON 双引号包裹，保证键值边界无歧义；
* 表格块拆为独立三层结构：`[块名 n=行数]` 声明块名与行数，若存在全表恒定的非核心元属性则另起一行写 `const: k=v ...`，随后是标准 Markdown 管道表（`| 列1 | 列2 |` 表头、`| --- | --- |` 分隔行与数据行；单元格内字面 `\`、`|`、换行分别转义为 `\\`、`\|`、`\n`）；主从嵌套表以 `> | ... |` 标主行、缩进两格标统一列集的子表，空子表显式标 `[子表名 n=0]`；
* 核心标识、结构与业务数据列（如 `find_subjects` 的 `id | code | name | path | level | parent_code` 以及带余额时追加的 `closing | side`，明细/余额表的 `summary` / `direction` / `amount` / `closing` 等）固定留在表格列中，不会因翻页或筛选巧合被提升到 `const:`；
* 所有表格单元格与元数据均直接输出原文（不使用 `@0` / `@1` 跨表别名替换业务文本）；
* `[块名 raw] ... [/块名]` 与 `[块名 tsv] ... [/块名]` 内为未经任何转义的原始文本（如 `accounting_notes`、`previous_notes`、`table`、`period_table`），回写 `expected_previous` 或按制表符解析时按原文读取；
* 列表单元格统一以 `[a,b]` 表示（空列表为 `[]`），嵌套对象/对象数组以标准紧凑 JSON（`{...}` / `[...]`）表示，具有独立业务语义的空值（如 `before=null`、`has_statement=null`、`voucher_id=null`）显式写 `null`；
* 仅以下字段严格等于默认值时省略：`currency=CNY`、`completeness=FULL`、`is_cash=false`、`bank_available=false`；其余字段（含空列表）不按默认省略；
* `notes` 中的 `earliest→YYYY-MM` 表示 `from_period_code='earliest'` 已自动定位到账套首期 `YYYY-MM`；列式压缩块（`rows_compressed` / `periods_compressed` / `period_rows_compressed`）在默认紧凑文本传输层下三档（`none`/`columns`/`full`）均会自动展开为 `[rows]` / `[periods]` / `[period_rows]` 标准 Markdown 管道表，行数守恒核对字段（`total_rows` / `zero_months` / `subjects` / `check`）前置在顶层 `*_counts:` 行，附属表写作 `*_subjects` / `*_zero_runs`（仅 JSON 模式或 artifact JSON 文件保留列式结构）；
* `periods` / `period_rows` 若省略 `opening` 列，首期期初取 `summary.opening`，后续各期期初等于上一期 `closing`；
* 若结果被 artifact 截断、被预览上限截断（如 `global_search` 的 `voucher_total > len(vouchers)`）或仍有下一页（`has_more=true`），返回体末尾会显式输出 `[truncated] ...` 尾注（含已显示条数、总数及完整数据链接或下一页提示）。

### 不同输出形态取值域对照表

| 字段 | 默认紧凑文本（Markdown 管道表） | `format=tsv` 原始块 | JSON 模式 / artifact 文件 |
|---|---|---|---|
| `direction` | `D`（借） / `C`（贷） | `DEBIT` / `CREDIT` | `DEBIT` / `CREDIT` |
| 金额（`amount` / `closing` 等） | 省略小数尾零（`17000`、`10.5`、`0`；`profit_difference` 保持两位小数） | 两位小数字符串（`17000.00`） | 两位小数字符串（`numeric=true` 时为数字） |
| 单元格转义 | `\` → `\\`，`|` → `\|`，换行 → `\n` | 制表符与换行替换为空格 | 标准 JSON 转义 |

向用户转述金额时按两位小数呈现。

### 余额类字段符号约定对照表

| 工具 / 数据块 | 余额字段 | 符号口径 | 方向字段 | 示例（贷方 20000 元） |
|---|---|---|---|---|
| `find_subjects`（`include_balance=true`） | `closing` | 非负绝对值 | `side`（借/贷/平） | `closing=20000 side=贷` |
| `ledger_balance`（`rows`） | `opening` / `closing` | 非负绝对值 | `opening_side` / `side` | `closing=20000 side=贷` |
| `ledger_balance`（`period_rows`） | `opening` / `closing` | 带符号（借正贷负） | `side` | `closing=-20000 side=贷` |
| `get_account_ledger_line`（`summary`） | `opening` / `closing`（另附非负 `closing_abs`） | `closing` 带符号，`closing_abs` 非负 | `side` | `closing=-20000 closing_abs=20000 side=贷` |
| `get_account_ledger_line`（`periods` / `rows`） | `opening` / `closing` / `book_balance` / `aggregate_balance` / `filtered_balance` | 带符号（借正贷负） | 见 `summary.side` | `book_balance=-20000` |
| `get_shared_card_ledger_line` | `opening` / `closing` / `book_balance` / `aggregate_balance` | 带符号（借正贷负） | — | `book_balance=-20000` |

## 账号可见性

你看到的账套范围＝令牌绑定那个用户被授权的账套范围。用户的权限变了
（撤授权、停用、换角色），你这边下一次调用就变，不需要重启也不需要
换令牌。
"""

def transport_security() -> Optional[TransportSecuritySettings]:
    """按配置给出传输层的安全设置。

    配了 ``MCP_ALLOWED_HOSTS`` ⇒ 开启 DNS 重绑定防护，只放行这些 Host；
    没配 ⇒ 关闭（理由见模块 docstring）。
    """
    hosts = mcp_allowed_host_list(settings.mcp_allowed_hosts)
    if not hosts:
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)
    origins = []
    for host in hosts:
        base = host[:-2] if host.endswith(":*") else host
        origins.append(f"http://{base}")
        origins.append(f"https://{base}")
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=origins,
    )


def register_tools(server: MCPServer) -> None:
    """把六个工具模块注册到服务上。

    **幂等**：同一个 server 重复注册不会炸（``add_tool`` 对重名只告警，
    但告警是噪音）。用 server 上的一个标记记住「已经注册过」。
    """
    if getattr(server, "_cwq_tools_registered", False):
        return
    navigation.register(server)
    search.register(server)
    detail.register(server)
    analysis.register(server)
    sharedcard.register(server)
    # 提案类工具（写的是提案元数据，不是业务数据；见 ``tools/proposals.py``）。
    proposals.register(server)
    # 报表模板工具（**直接改业务数据**、不需要二次审批；见 ``tools/reports.py``）。
    reports.register(server)
    # 场景化 Prompts（把高频口语提问固化成标准查账剧本；见 ``app/mcp/prompts.py``）。
    prompts.register(server)
    try:
        server._cwq_tools_registered = True
    except AttributeError:  # pragma: no cover - 防御
        pass


#: 常见参数混用别名提示：不同工具间容易混淆的入参名，拦截未知参数时给出精准纠偏。
_PARAM_HINTS: dict[str, tuple[str, ...]] = {
    "period_code": ("month", "from_period_code", "to_period_code", "date_from"),
    "month": ("period_code", "from_period_code", "date_from"),
    "from_date": ("date_from", "from_period_code", "month"),
    "to_date": ("date_to", "to_period_code", "month"),
    "date_from": ("from_date", "from_period_code", "month"),
    "date_to": ("to_date", "to_period_code", "month"),
    "start_date": ("date_from", "from_date"),
    "end_date": ("date_to", "to_date"),
    "from_period": ("from_period_code", "period_code", "date_from"),
    "to_period": ("to_period_code", "period_code", "date_to"),
    "subject_code": ("exact_code", "code_prefix", "keyword", "subject_id"),
    "source_id": ("card_id", "subject_id"),
    "card_id": ("source_id",),
    "limit": ("page_size",),
    "offset": ("page",),
    "template_id": ("template_code",),
}


def _strip_schema_titles(schema: object) -> None:
    """递归移除 Pydantic JSON Schema 里冗余的 title、2 分支 anyOf[T, null] 与 default: null。"""
    if isinstance(schema, dict):
        schema.pop("title", None)
        props = schema.get("properties")
        if isinstance(props, dict):
            for prop in props.values():
                if isinstance(prop, dict):
                    _strip_schema_titles(prop)
        defs = schema.get("$defs")
        if isinstance(defs, dict):
            for entry in defs.values():
                if isinstance(entry, dict):
                    _strip_schema_titles(entry)
        for key in ("items", "additionalProperties"):
            if isinstance(schema.get(key), dict):
                _strip_schema_titles(schema[key])
        for key in ("anyOf", "oneOf", "allOf"):
            seq = schema.get(key)
            if isinstance(seq, list):
                for item in seq:
                    _strip_schema_titles(item)
        # 折叠 Pydantic 为 Optional[T] 生成的 2 分支 anyOf: [{type: T, ...}, {type: "null"}]，
        # 转为 JSON Schema 2020-12 联合类型 type: [T, "null"] 并去掉冗余 default: null。
        any_of = schema.get("anyOf")
        if isinstance(any_of, list) and len(any_of) == 2:
            null_idx = next(
                (i for i, b in enumerate(any_of)
                 if isinstance(b, dict) and b == {"type": "null"}),
                None,
            )
            if null_idx is not None:
                other = any_of[1 - null_idx]
                if isinstance(other, dict) and isinstance(other.get("type"), str):
                    schema.pop("anyOf", None)
                    for k, v in other.items():
                        if k == "type":
                            schema["type"] = [v, "null"]
                        elif k not in schema:
                            schema[k] = v
                    if "default" in schema and schema["default"] is None:
                        schema.pop("default", None)


_REMOVED_CALIBER_HINTS: dict[str, str] = {
    "include_unposted": "财务口径已统一纳入全部凭证，不再区分已记账/未记账，请省略该参数",
    "posted": "财务口径已统一纳入全部凭证，不再按记账状态筛选，请省略该参数",
}


def _unknown_args_message(tool_name: str, unknown: list[str],
                          allowed: set[str]) -> str:
    hints: list[str] = []
    for key in unknown:
        if key in _REMOVED_CALIBER_HINTS:
            hints.append(f"{key}（{_REMOVED_CALIBER_HINTS[key]}）")
            continue
        if key == "status" and tool_name == "search_vouchers":
            hints.append("status（查询已统一纳入全部凭证，不再按已记账/未记账筛选，请省略该参数）")
            continue
        candidates = [c for c in _PARAM_HINTS.get(key, ()) if c in allowed]
        if candidates:
            hints.append(f"{key}（可改用 {' / '.join(candidates)}）")
        else:
            hints.append(key)
    allowed_str = "、".join(sorted(allowed)) if allowed else "无"
    return (
        f"工具 {tool_name} 不接受未知参数：{'、'.join(hints)}。"
        f"允许的参数：{allowed_str}"
    )


def _hidden_write_tools() -> set[str]:
    """根据当前 HTTP 请求的账号能力与写入开关，决定 ``tools/list`` 应隐藏的写工具集合。

    * 非 HTTP 上下文（例如单测直接调 ``mcp_server.list_tools()``）一律返回空集，
      保证内省与全量 schema 回归测试始终看到全部 23 个工具；
    * 全局只读查询账号（``is_readonly_all_books=True``）自动隐藏全部 6 个写工具，
      减少 ~35 KB 无关 schema 并避免模型误调写入口；
    * ``settings.mcp_hide_disabled_tools=True``（默认开启）时，按各写入开关与
      总闸 ``mcp_proposals_kill_switch`` 隐藏未启用的写工具。
    """
    from app.mcp.asgi import current_request_capability
    from app.mcp.audit import WRITE_TOOLS

    cap = current_request_capability()
    if cap is None:
        return set()
    if cap.get("is_readonly_all_books"):
        return set(WRITE_TOOLS)
    if not getattr(settings, "mcp_hide_disabled_tools", True):
        return set()
    if settings.mcp_proposals_kill_switch:
        return set(WRITE_TOOLS)
    hidden: set[str] = set()
    if not settings.mcp_write_proposals_enabled:
        hidden.add("propose_voucher_changes")
    if not settings.mcp_accounting_proposals_enabled:
        hidden.add("propose_accounting_changes")
    if not settings.mcp_report_writes_enabled:
        hidden.add("modify_report")
    if not settings.mcp_sharedcard_writes_enabled:
        hidden.update({"link_shared_card_vouchers", "unlink_shared_card_vouchers"})
    return hidden


class AcctMCPServer(MCPServer):
    """不对外发布 ``outputSchema``、按能力动态过滤写工具、拦截未知参数并中文化顶层校验错误的 MCP 服务端。"""

    async def list_tools(self):
        hidden = frozenset(_hidden_write_tools())
        cache = getattr(self, "_tools_list_cache", None)
        if cache is None:
            cache = {}
            self._tools_list_cache = cache
        cached = cache.get(hidden)
        if cached is not None:
            return cached
        tools = await super().list_tools()
        visible = []
        for tool in tools:
            if hidden and tool.name in hidden:
                continue
            tool.output_schema = None
            if isinstance(tool.input_schema, dict):
                _strip_schema_titles(tool.input_schema)
            visible.append(tool)
        cache[hidden] = visible
        return visible

    async def call_tool(self, name: str, arguments: dict, context=None):
        from mcp.server.mcpserver.exceptions import ToolError
        from pydantic import ValidationError

        from app.mcp.errors import McpBadRequest, _format_validation_error
        from app.mcp.tools.base import _output_model_of

        is_compact = getattr(settings, "mcp_response_format", "compact") == "compact"
        tool = self._tool_manager.get_tool(name)
        result = None
        if tool is not None and isinstance(arguments, dict):
            props = (tool.parameters or {}).get("properties")
            if isinstance(props, dict):
                allowed = set(props.keys())
                unknown = sorted(k for k in arguments if k not in allowed)
                if unknown:
                    msg = _unknown_args_message(name, unknown, allowed)
                    result = McpBadRequest(msg).to_result(_output_model_of(tool.fn))

        pre_rendered: Optional[str] = None
        if result is None:
            slot = None
            slot_token = None
            if is_compact:
                from app.mcp.compact import bind_compact_slot, reset_compact_slot
                slot, slot_token = bind_compact_slot()
            try:
                result = await super().call_tool(name, arguments, context)
            except ToolError as exc:
                if isinstance(exc.__cause__, ValidationError):
                    friendly = _format_validation_error(exc.__cause__)
                    # 与未知参数走同一条结构化路径：保留 error.code，并统一走出口紧凑中间件。
                    if tool is not None:
                        result = McpBadRequest(friendly).to_result(
                            _output_model_of(tool.fn))
                    else:
                        raise ToolError(friendly) from exc.__cause__
                else:
                    raise
            finally:
                if slot_token is not None:
                    from app.mcp.compact import reset_compact_slot
                    reset_compact_slot(slot_token)
            if slot is not None:
                pre_rendered = slot.get("text")

        if is_compact:
            from app.mcp.compact import apply_compact_response

            result = apply_compact_response(
                result,
                omit_structured=bool(getattr(settings, "mcp_compact_omit_structured", True)),
                pre_rendered=pre_rendered,
            )
        return result


#: 一次服务实例的构造。**每次调用都新建一个。**
#:
#: 为什么不是全局单例：MCP 的 session manager
#: （``StreamableHTTPSessionManager``）**一个实例只能 ``run()`` 一次** ——
#: 第二次进入会抛「can only be called once per instance」。而 lifespan 在
#: 进程里可能跑多次（测试里每个 ``TestClient`` 一次）。
#:
#: 生产不受影响（uvicorn 的 reload 与 ``--workers`` 都是**新进程**，各自
#: 导入一次模块、各自一份实例），但把这件事做成「每次建一套新的」，
#: 测试与生产就是同一条路径 —— 而不是两条路径里只有一条被测过。
def _new_server() -> MCPServer:
    server = AcctMCPServer(
        name="cwq-accounting",
        version="0.1.0",
        instructions=INSTRUCTIONS,
    )
    register_tools(server)
    return server


#: 供内省与测试用的实例（``list_tools()`` 之类）。**业务请求不走它** ——
#: 业务走的是 lifespan 里现建的那一套。
mcp_server: MCPServer = _new_server()


def build_inner_app(server: MCPServer) -> Starlette:
    """MCP 的**子应用**（Starlette）。

    ``stateless_http=True``：每次请求独立建传输，规避多 worker 下会话
    错乱（生产是 4 worker，见 ``scripts/start_server.py``）。

    ``json_response=False``（默认，SSE 回包）：这是 Streamable HTTP 的
    规范主路径，第三方客户端（Claude Desktop / Cherry Studio / Dify）都是
    按它实现的。代价是 nginx 那边要 ``proxy_buffering off``，否则回包被
    缓冲住 —— ``deploy/nginx/cwq.conf`` 已加专用 location。
    """
    return server.streamable_http_app(
        streamable_http_path=MCP_INNER_PATH,
        stateless_http=True,
        json_response=False,
        transport_security=transport_security(),
    )


def build_app(server: Optional[MCPServer] = None) -> tuple[MCPServer, object]:
    """返回 ``(服务实例, 可挂载的 ASGI 应用)``。

    服务实例要留着 —— 它的 ``session_manager.run()`` 必须在父应用的
    lifespan 里进入（Starlette **不会**为被挂载的子应用跑 lifespan，
    少了这一步第一个请求就会报「Task group is not initialized」）。

    **每次调用都新建一套**（见 ``_new_server`` 的说明）：session manager
    一个实例只能 ``run()`` 一次。
    """
    server = server or _new_server()
    inner = build_inner_app(server)
    return server, build_mcp_asgi(inner)


__all__ = [
    "INSTRUCTIONS", "MCP_INNER_PATH", "MCP_PATH", "build_app",
    "build_inner_app", "mcp_server", "register_tools", "transport_security",
]
