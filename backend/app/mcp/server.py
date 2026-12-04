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
费用怎么变」这类会计问题；另外有三个**写入**入口：改**账务数据**走「改账」
一节（受控写入），改**报表模板**走「改报表」一节，把共享卡的流水与凭证
**关联**起来走「对账关联」一节（写的是核对记录，不是凭证）。

## 读什么

* **用户语焉不详（没说哪本账、哪一年、或不知道关键词/金额在科目、凭证摘要、银行流水还是发票里）时，首选 `global_search`**：
  一次调用横跨全部有权限的活跃账套（支持空格多词 AND、自动识别 `2#712` / `2#712黄晓楠` 等混合标识联合匹配科目全路径与摘要、纯数字自动按绝对值反查金额、原生跨年日期范围），
  直接给出按「账套×年度」分布的 `book_hits[]`、命中分录最常落脚的 `touched_subjects[]`（含完整 `path` 与 `subject_id`，即使关键词只写在摘要里也能直接定位科目）与各维度 Top-N 预览及 `next_steps[]`，定位后再用下方专业工具精查；
* **先摸清在哪本账、哪一期、哪个科目**：`list_books`（有哪些账套、各自在记哪一年、
  初始化到哪一步、账套口径备忘 `accounting_notes`）→ `list_periods`（这本账有哪些期间、哪些已结账）→
  `find_subjects`（按编码/完整路径找科目，每个科目均返回 `path`，支持 `path_prefix` / `parent_code` / `max_level`，`code_prefix` 默认父级优先，**只要末级就传 `only_leaf=true`**）→
  `accounting_context`（这本账的科目、期间、口径备忘与报表模板一览）；
* 凭证明细与科目余额；
* **「钱到底付出去没有」要自己推**：`search_vouchers` 的每条分录带
  `counterparty_cash`（对方是不是现金类科目，判据是编码前缀 1001/1002/1012）。
  对方是现金类 ⇒ 钱付了；对方是负债类（2 类，如应付账款）⇒ 只计提没付。
  **对方是损益类或权益类 ⇒ 这条不是付款依据**：损益类对方多半是内部抵消
  （内部管理费、内部租赁一类：两边账上同时记收入与费用），权益类对方是
  结转本年利润 —— 两者都只动账面、不动钱，既不能当成「钱付出去了」，
  也不能当成「计提了还没付」。`counterparty_cash=false` **不等于没付**，
  它只说明对方不是现金类；到底是计提、内部抵消还是结转，看对方科目的类别。
  凭证 `status=UNPOSTED` ⇒ 有凭证但没记账；一条都没有 ⇒ 这个期间没有记录。
  **付款金额按凭证合计**：一张凭证上同科目可能有好几条分录（电费 3 笔 +
  水费 2 笔），只取「其中一条」会差一个数量级；
* **资金卡**（普通账套银行账户按单成员卡处理，跨账套卡按共享卡处理）的银行资金线
  与账面资金线（`list_fund_sources` / `get_fund_line` /
  `get_shared_card_ledger_line` / `get_account_ledger_line`），以及共享卡上
  **流水与凭证的关联**（`get_shared_card_voucher_links`）；
* 收支趋势与内置报表（资产负债表 / 利润表）。传 `book_ids` 可以一次看**多本账**
  （`book_id` 仍是锚点）：结果是**逐账套**的，在 `books[]` 里；顶层字段仍只属于
  锚点那本。**这两个工具都不给跨账套合计** —— 各账套的期间覆盖与科目表年度不同，
  把它们的数相加不是任何已定义的口径，不要当集团数报出去。报表跨账套要传
  共同的 `period_code` 与**内置** `template_code`（`template_id` / `period_id`
  是账套内的 id，跨账套会被拒绝）。

## 不读什么

* **不提供任意 SQL 或原始表达式入口**。
* `get_fund_line` 只读**银行侧**；普通账户的**账面侧**用 `get_account_ledger_line`
  （逐笔分录 + 每一笔之后的余额，与共享卡账面侧同一套字段与 `reconciled` 口径）。
  没有对账单时 `notes[]` 会说明银行侧是空的 —— 那时只有「账上那一本」，
  没有可对的对象。AI 不修改匹配或凭证。
* **共享卡的账面侧**用 `get_shared_card_ledger_line`：它读各成员账套登记科目上的
  逐笔分录，**不必先上传对账单** —— 没有对账单时 `notes[]` 会说明银行侧是空的，
  那时只有「账上那一本」，没有可对的对象。

## 改账：免验证的直接做，要验证的给人看

`propose_voucher_changes` 把「想改什么」提交成一张**待人工审核**的提案（支持在同一份提案里
合并新增、修改、删除未记账凭证，支持跨年批量与历史日期补录）—— 它**一定**要本人复核密码确认才落库。

`propose_accounting_changes` 提交删除凭证、科目维护、记账/反记账（回执直接附带最新 `version`）、
整理（支持多期间批量）、结转损益、结账/反结账。**返回有两种结局，由服务端按密码策略决定，不是
agent 能选的**：

* **免身份验证的动作**（记账/反记账、结转损益、结账/反结账、科目创建/删除、
  **无余额的科目改名、科目改编码**、距今不超过 2 个月的整理）
  **当场执行并落库**：返回 `status=APPLIED`、
  `executed_directly=true` 与逐动作回执，**没有审核链接，也不需要用户确认**；
* **需要身份验证的动作**（删除凭证、有余额的科目改名、距今超过 2 个月的整理）
  只生成待审提案：返回 `status=PENDING` 与 `review_url`，业务数据**一个数
  都没变**。

`get_change_proposal` 传 `proposal_id` 查单张提案状态与回执，不传则列出本人近期/待审提案摘要。

所以**对用户说话要分两种**：

* 拿到 `executed_directly=true`：**账已经改了**。照回执说「已记账」「已结转」
  「已结账」，不要再说什么「等你确认」；
* 拿到 `status=PENDING`：业务数据**一个数都没变**。把 `review_url` 给用户，
  说「已生成待审核方案，账务数据尚未修改」。

`propose_voucher_changes` 确认后保存的是**未记账**凭证 —— **不等于已记账**，
也不会触发任何付款。

提案超时时用**同一个** `idempotency_key` 重试（拿到的是同一张提案／同一份
回执）；**不要换键重造一批** —— 换键会被当成另一批业务，真的会落两次。

## 改报表：直接做，不需要二次审批

报表模板就是「这本账怎么算账」的定义 —— 哪些行、哪些列、每一格取什么数。
`get_report_design` 读它的结构，`modify_report` 改它。

* **改完直接落库，不需要二次审批**（报表改动本来就不需要身份验证）——
  业务数据已经变了，**没有审核链接**，也不需要用户确认。照回执说「已经改好」。
* **改之前先读一次 `get_report_design`**：行号与列号要以读到的为准，
  公式里的引用用的就是它们。
* **内置报表的原版改之前会自动复制一份到本账套**（写时复制）—— 改的是
  副本，别的账套看到的还是原版；回执里 `forked=true` 就是这个意思。
* **一批动作在同一个事务里**：有一条不过，整批都不生效。
* **`expected_digests` 是乐观锁**：把你读到的 `structure_digest` 带过去，
  服务端会比对 —— 你读完之后有人改过这张表，就整批拒绝，不会盖掉人家的改动。
* 插删行列时**公式里的引用会自动跟着改**；被删行/列的引用按 0 处理，
  不会静默指向相邻的行。回执里 `formulas_shifted` 是被改写的公式条数。

## 对账关联：直接做，写的是核对记录

`link_shared_card_vouchers` 把流水与凭证**关联**成一条核对记录 —— 就是人在
「流水对账」页点「确认核对」的同一件事。**当场写入、不需要二次确认**；它写的是
插件的核对组，**不是凭证、也不动账上的数**。`unlink_shared_card_vouchers` 撤销
一整条关联（同样的开关、同样当场生效）—— **要改关联关系就撤销后重建**：
撤销的是整组，组里的流水与分录回到「待核对」，凭证一个都不动。

* 一组可以含多笔流水、多笔分录（一对多、多对多），`tx_ids` + `entry_ids` 一起给；
* 两侧合计不等时**必须在 `note` 里写容缺原因**，否则整组被拒；
* `tx_ids` 留空、只给分录时：借贷合计相等是**账面互抵**；借贷净额不为零且写明
  `note` 容缺原因时，是**账面侧容缺核对**（先把一批凭证建到同一核对组，后续补流水）；
* 多个已有容缺组可传 `merge_group_ids` 原子合并为一个更大的核对组（可同时并入新流水/新分录，合并后可核平也可继续容缺）；
* 校验与页面同一套：方向、归属冲突、既有凭证、已被别的组占用、来源在操作
  期间变化 —— 任何一条不过就整组不写入，不会有半组；
* 建完用 `get_shared_card_voucher_links` 回查再向用户复述；撤完照回执里的
  `bank_ids` / `entry_ids` 说清撤掉的是哪一组。

## 口径（每个返回体都带 `caliber` 与 `notes[]`，请一并读）

* 金额单位是**元**，两位小数，以**字符串**承载（避免浮点误差），并带
  `currency: "CNY"`。
* 负数是**红字**（冲销），不是负数金额。
* 默认**已记账与未记账都读**（`status="POSTED"` 与 `status="UNPOSTED"`）。
  当期通常还没结账，未记账凭证是常态 —— 一次调用就该拿到完整事实，
  不必先拿一个缺一半的口径、发现不对再补传参数重来一次。要只看已记账
  传 `include_unposted=false`。逐笔返回的凭证（`search_vouchers` 的
  `items[]`）与共享卡 / 普通账户的账面行带 `status="UNPOSTED"` /
  `posted=false`；余额、趋势、报表是聚合结果，不逐格标账状态 ——
  那里看 `coverage`。所涉数据含未记账时，回答用户要说清「有凭证，但还没记账」。
  已结账的期间没有未记账凭证（结账会先把它们记上），两种口径在那里无差别。
* 损益类取数用**报表口径**（排除结转凭证），余额类用**账簿口径**（含结转）。
  两个口径的差额恰是结转凭证金额，返回体的 `notes[]` 会写明差多少。
* 「今年」指**这个账套当前在记的那一个会计年度**，不是服务器日历年。
* 科目表每个会计年度各有一份：同一编码在不同年度是**两行、两个 id**。
  跨年请按 `year` 显式指定，不要把**上一年**的科目 id 传进来 —— 传了会被挡下
  （`bad_request`，错误里直接说明该 id 属于哪一年），不会静默返回空。

## 期间与日期参数：几套写法，别互相串

| 工具 | 期间参数 | 日期参数 |
|---|---|---|
| `ledger_balance` / `monthly_detail` / `get_account_ledger_line` | `period_code`（`YYYY-MM`）；区间另加 `from_period_code` | 无 |
| `search_vouchers` | `period_code`（可选，`YYYY-MM`；一次只查一个会计年度） | `date_from` / `date_to`（`YYYY-MM-DD`） |
| `get_fund_line` | `month`（仅共享卡） | `from_date` / `to_date`（普通账户，`YYYY-MM-DD`，**词序与上面相反**） |
| `get_shared_card_ledger_line` | `month`（`YYYY-MM`） | 无 |
| `get_shared_card_voucher_links` | `month`（`YYYY-MM`，按**流水**月份筛） | 无 |

**传错参数名会直接返回 `bad_request` 并提示正确参数名**，不再静默忽略（例如给共享卡传
`period_code` 会提示改用 `month`，给共享卡传 `include_unposted` 会明确拒绝——共享卡
账面线恒含未记账，行上 `posted=false` 自行判断）。

## 看到 0 之前，先看 `coverage`

凡**取凭证金额**的返回体（`search_vouchers` / `ledger_balance` /
`monthly_detail` / `income_expense_trend` / `render_report` /
`get_account_ledger_line`）都带一个 `coverage` 块，
**读数之前先读它**：

| 字段 | 含义 |
|---|---|
| `posting` | 本次取数的记账口径（`POSTED_ONLY` / `POSTED_AND_UNPOSTED` / `UNPOSTED_ONLY`；默认 `POSTED_AND_UNPOSTED`） |
| `posted_vouchers` / `unposted_vouchers` | 区间内已记账 / 未记账的凭证张数（**按期间统计**，不随科目 / 关键字过滤收窄：默认口径下 `unposted_vouchers > 0` 说明这个区间里有草稿，但不一定都在本次结果里） |
| `excluded_unposted_vouchers` | **因口径被排除**的未记账凭证张数（默认口径下恒为 0；>0 说明这次显式要求了只看已记账） |
| `excluded_posted_vouchers` | 只查未记账时，**因口径被排除**的已记账凭证张数 |
| `completeness` | `FULL`（没有因记账状态排除任何一边 —— **默认口径下不等于这些凭证都已入账**）/ `PARTIAL`（有凭证但任一侧被记账状态口径排除）/ `NONE`（区间内**一张凭证都没有**） |

**`completeness` 为 `NONE` 时的 0 是「这个区间没有业务」，不是「算错了」**；
为 `PARTIAL` 时说明**有一边的凭证没算进来** —— 缺的是未记账还是已记账，看
`excluded_unposted_vouchers` / `excluded_posted_vouchers` 哪一个是正的：
显式只看已记账（`include_unposted=false` 或 `status=POSTED`）缺的是**还没记账**的
那部分；显式只看未记账（`status=UNPOSTED`）缺的是**已记账**的那部分。
同比（`yoy`）在收入或费用某一侧为 0、且**这一年还有未记账凭证**（或有被排除的
一侧）时**只屏蔽该侧**，而不是给它一个由记账状态造出来的 `-100%`；另一侧仍按实际数计算。

## 回答用户时：口径要用大白话讲

**只回答用户直接问的那一项**：单值问题用 1～2 句话直接给结论，**不要画表**；仅在
用户问多项、多期或明确要求明细/对比时，才用 Markdown 表格或图表。**严禁主动附带**：
用户未问的其他款项（如问某项押金/费用时，不提其他押金、违约金或无关往来）、同科目
其他主体余额、你的后台排查/拆分过程，以及任何“另外/需要提醒的是/顺带说明”的延伸
内容。不要在回复中提到字段名、状态值、id 等内部参数。

**口径与限制仅在必要时补一句**：结合本次结果里的 `notes[]` 和 `coverage` 判断，
**仅当所问结果本身不完整、被截断，或该数字本身含未记账凭证/存在影响结论的口径差异时**，
才用大白话补一句提醒；**其他情况一律不补**（例如区间内有未记账凭证但所查科目/记录
本身不含未记账，或同科目下还有其他租户/主体的余额，都不要提）。需要提醒时按下面口径说：

* 有未记账凭证被排除且影响该数字：说「还有 N 张凭证没记账，下面的数暂时不完整」，
  不要只说 `PARTIAL` 或 `excluded_unposted_vouchers`。
* 所问数字本身含未记账凭证（或聚合结果无法排除未记账影响）：补一句「含未记账凭证」
  或「这个区间里有 N 张凭证还没记账，可能影响该数字」—— 别把没记账的数说成「已经
  入账」，也别因为没记账就把它整个丢掉；若已核实所查科目/记录本身不含未记账，不必提。
* 区间没有凭证：说「这个期间没有查到凭证」，不要把它扩大成「从来没发生过」。
* 没找到已记账的付款：说「没找到已经记账的付款记录」，不要断言「没付过」。
* 只有计提、没有现金类对方科目：说「记了应付，还没有查到钱付出去」。
* 有凭证但尚未记账：说「有凭证，但还没记账，暂时不能按已记账的付款算」。
* 报表数与余额数因结转不同（且涉及对比或差异说明）：说明一个是报表展示口径、
  一个是账上余额口径，并点明差异来自结转；不要把差异直接说成错误。
* 报表被质量闸拦下（`constraint_violation`）：用大白话说明**差多少、缺哪几个科目**
  （`error.detail.checks` 里有），并说清「这张表不可信」；**不要**绕过闸门改口径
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

* `truncated` 说明哪一组被截掉了 —— **内联的只是前 N 条，不是全部**；
  `returned` 也可能是 **0**：那表示服务端设成「大结果只给链接」，一条明细都没内联；
  `field` 可能是 `items[0].entries` 这样的嵌套路径，表示凭证还在、但该张分录被截；
  预览按实际序列化字节收敛，`returned=0` 不代表查询没有数据；
* 同时看 `paging.returned`（本次**内联**了几条）与 `paging.page_size_effective`
  （**实际页长**）：两者不等只说明被截成了预览，不说明页长变小、也不说明
  后面没有页了 —— 翻页按 `page_size_effective` 算；
  **`paging.truncated=true` 表示这一页的明细被截了**（`has_more=false` 只说没有
  下一页，不说这一页拿全了）；
  需要逐笔核对时，把链接交给用户打开下载完整 JSON；
* 链接**短期有效**（默认 15 分钟），过期就没了；要重新取就再调一次工具；
* 链接是临时凭据：只给用户本人，不要贴到公开地方；
* 回答用户时要说清「结果较多，完整数据在链接里（短期有效）」；`returned` 不是 0 时
  补一句「只显示了前 N 行」，不要拿预览当全量去下结论（尤其不要据此说「总共就这些」）。

## 出错时怎么读

出错返回的 `structuredContent` **是一份统一结构的回执**
（所以它一定带 `caliber` 与 `notes[]`），错误本身在 `error` 里：

```json
{"caliber": "error", "notes": ["..."], "error": {"code": "bad_request", "message": "...", "detail": {...}}}
```

* `error.code` 给分支用：`unauthorized` / `forbidden` / `bad_request` /
  `not_found` / `constraint_violation` / `query_timeout` / `rate_limited` /
  `internal_error` / `not_supported`；
* 业务错误同时放在 `content` 的 JSON 文本中；只读文本的客户端也能解析同一份回执。
* `error.message` 是中文、可直接读；
* `error.detail` 是原始异常的摘要 —— **出错先看它**，不要只猜 `code`。

## 几个容易问错的口径

* `income_expense_trend` 的 `granularity` 支持 `month` / `quarter` / `year`；
  非法值会回 `bad_request` 并列出合法取值。**同比只比同月区间**（本年有数的
  那几个月 vs 上一年同样的那几个月），比较的两段区间在 `yoy_basis` 里；
  没有共同的月份就不给数字。
* `search_vouchers` 的 `status` **不传**时按 `include_unposted` 决定
  （默认两者都读）；**显式传了以你传的为准** —— `status=POSTED` 只看已记账，
  `status=UNPOSTED` 只看未记账，`status=ALL` 全部。
* `search_vouchers` 的 `group_by="summary"` 可以一次拿到「按摘要汇总」，
  `exclude_carry_forward=true` 可以把结转凭证剔掉（结转凭证会把损益余额
  重复计入）。它默认只返回凭证头和合计；需要逐条分录时传
  `include_entries=true`。分组默认 `group_scope="voucher"`（命中凭证的全部分录，
  含对侧）；只要命中分录一侧的金额时传 `group_scope="match_only"`，它与
  `entries_filter` 独立。`entries_filter="match_only"` 时用
  `items[].entries_complete` 判断分录是否完整；`include_counterparty=true`
  另给同凭证反向科目的 `counterparty_totals` 汇总，不是逐条核销或付款证明。
* `search_vouchers` **默认一次只查一个会计年度**：显式 `date_from`/`date_to`
  超出该年度窗口会回 `bad_request`（不会被悄悄夹窄成「0 条」，那会被读成
  「系统里没有数据」）；跨年请显式传 `years=[2025,2026]` 或 `all_years=true`
  （仍受单次跨月上限约束），或改用 `global_search`。分组默认按 |净额| 降序取
  前 `group_limit`（默认 50）组，翻页用 `group_page`；`group_total` 与
  `group_totals` 始终是**全部分组**的合计。
* `search_vouchers` 的每一张凭证都带 `version`（乐观锁令牌）与 `attachments`
  （附单据张数）。要**修改**一张未记账凭证时：先用 `status=UNPOSTED`
  （或 `include_unposted=true`）配 `include_entries=true` 把整张凭证查全，
  再把它的 `version` 原样带进提案的 `expected_version` —— 带了旧值会被拒，
  **不会**按当前值重新解释。
* `search_vouchers` 的 `keyword` **只搜凭证文字**（支持空格多词 AND）；按科目名找请用
  `subject_keyword`（命中父科目也会展开到末级）；拿不准词在科目还是摘要里时用
  `any_keyword`（同时搜凭证文字与科目名/编码）。`min_amount`/`max_amount`
  筛的是**单条分录**，按**整张凭证合计**反查请用 `voucher_total_min`/`voucher_total_max`；
  要同时命中红字负数请传 `match_abs_amount=true`。返回 0 条时请先看 `hints[]`
  （服务端会自动探测其他年度/其他账套/科目名/银行流水/红字线索）。
* `exclude_carry_forward` **同名不同默认**：`monthly_detail` 默认 **true**（剔结转），
  `search_vouchers` / `ledger_balance` 默认 **false**（含结转）—— 同一件事两种口径，
  统计损益时两者会差出一个结转金额。查损益科目请**显式**传
  `exclude_carry_forward=true`。
* **「POSTED」有两个意思**：凭证的 `status=POSTED` 是**已记账**；资金流水行上的
  `status=POSTED`（`get_fund_line`）是**这条流水已关联到某张凭证**，
  **与凭证记没记账无关**。两个词别混。
* `render_report` **默认紧凑**：只返回有值的单元格，列名与列口径在顶层
  `columns[]` 里声明一次（单元格里只有 `col_no` 与值），隐藏行不返回 ——
  要全部单元格传 `include_empty=true`，要隐藏行传 `include_hidden=true`，
  要公式传 `include_formula=true`。
* `render_report` **有质量闸**：模板引用了本科目表里没有的科目、科目**类别**与
  模板用法矛盾、资产负债表不平且差额不是未结转损益、利润表净利润与同口径收支
  趋势对不上 —— 这四种情况
  **直接报错，不返回可能错的数字**（错误回执的 `error.detail` 里带
  `quality=DEGRADED`、`checks` 与原因）。确实要拿降级结果时传
  `allow_degraded=true`，返回体带 `quality=DEGRADED` 与 `checks`。
  资产负债表右半侧的行名在 `rows[].right_label`，列归属在 `columns[].side`
  （`LEFT` 资产侧 / `RIGHT` 负债和所有者权益侧）。
  报表模板先从 `accounting_context.templates` 取：`builtin=false` 是用户模板，
  有自定义模板时优先传它的 `template_id`，同 code 时它已顶替内置模板。
* `ledger_balance` **默认只返回有余额或发生额的科目行**（全 0 的科目不返回，
  必要时传 `include_zero=true`）；每行带 `subject_id`，可以直接拿去
  `search_vouchers` / `get_account_ledger_line`，不用再按科目编码换 id。
  损益类行带 `contains_carry_forward`：已结账月份的借贷方**含结转**，
  统计收入/费用时传 `exclude_carry_forward=true` 把它剔掉。
  要「某月某科目前缀下的逐笔明细表」用 `monthly_detail`
  （`code_prefix="5602"` + `period_code`），一次就能拿到科目、日期、凭证号、
  摘要与借贷金额，不必按科目逐个查明细账。
* `ledger_balance` 给区间（`from_period_code` + `period_code`）时，
  **期初 = 起始期自己的期初**（= 上一期期末），与单期查询同一口径；
  可按 `subject_ids` / `keyword` / `code_prefix` / `code_prefixes`（如 `['1001','1002','1012']`
  一次查全货币资金）过滤并用 `page` / `page_size` 翻页；传 `book_ids` 可逐本查多账套余额
  （须传共同 `period_code`，结果在 `books[]`，**不给跨账套合计**）。
  传 `group_by_period=true` 可一次拿到窗口内**每一期**的期初/借方/贷方/期末
  （`period_rows`），数字与单独查那一期逐字一致；期数与科目数有上限，
  超出回 `bad_request`。
* `find_subjects` 也支持不传 `book_id` 跨全部活跃账套查找科目，每个科目带完整层级路径 `path`，
  支持跨父子级 `keyword`（如 `'押金 2号 712'` 或 `'2#712'`）、`path_prefix`、`parent_code`、`max_level`，
  传 `include_balance=true` 可一次附带每个命中科目的最新期末余额与借贷方向。
* **共户明细科目（按铺位/房号/部门/公共户建树）**：同一末级科目可能混有历史租户或多名往来主体，
  **末级科目余额 ≠ 单户余额**。查具体某人押金或欠款时，不要直接把末级科目期末余额报成单户余额，
  应调 `get_account_ledger_line(subject_code=..., from_period_code="earliest", keyword=人名, include_counterparty=true)`
  按分录摘要拆分核对（`summary` 与行上 `book_balance` 为全科目余额，`filtered_summary` / `filtered_balance` 为命中摘要的发生净额与滚动净额；
  `periods_mode` 默认 `auto`，拆户自动省去全口径 `periods`、普通查询只输出有发生额的月份，需完整逐月传 `periods_mode="full"`；
  大明细可配 `format="tsv"` / `fields` 精简返回体）。
* **复合凭证查明细优先用 `entries_filter="match_only"`**：多租户/多笔合并的大凭证默认 `entries_filter="all"` 会返回大量无关分录并触发 artifact；
  同时若分录标了 `counterparty_cash_ambiguous=true`（多借多贷且对侧同时含现金与非现金科目），`counterparty_cash` 为整张凭证级判定，请结合摘要确认实际收付款。
* **账套口径备忘（`accounting_notes`）由 AI 自主维护**：`list_books`、`accounting_context` 与 `global_search` 会返回账套专属口径备忘（如铺位口语对应关系、共户拆户约定），遇到时必须遵循。当你在查账中经事实核实、或用户明确确认了某本账的长期口径约定时，可调用 `update_book_notes` 直接更新落库（不动账务数据、无需审批；先读原值合并后写回，并带上 `expected_previous`）。**不要自动生成草稿，不要写入一次性余额数字或未经核实的猜测**。

## 资金卡：一个普通账户或一张跨账套卡

用户有多个账套、用的是**同一张银行卡**时，对账单只有**一份**，而各家账上
各记了一部分。共享卡工具组给的就是这件事需要的两条线：

* `list_fund_sources` —— 列出**指定账套**（`book_id` 必填）可用的资金卡：这本账启用中的 1002 末级银行科目是单成员资金卡，即使未导入对账单也列出（`has_statement=false`）；共享卡只列「这本账是它的**启用**成员」的卡，命中后 `members` 完整列出全部启用成员（不裁剪），`member_book_count` 也按启用成员计。`book_id` 没有访问权限时直接报错，不返回空列表。
* `get_fund_line` —— **银行侧**：普通账户与跨账套共享卡统一从这里查，多份对账单重叠的同一笔交易已经合并成一笔，按银行时间排列；查最近一笔传 `order="desc", page_size=1`，交易后余额仍按完整正序资金线算。`status=POSTED` 仅指流水已关联凭证，不代表凭证已记账；账号为空表示来源未提供。
  普通账户可传 `row_status="OPEN"` 或非空数组（OPEN / POSTED / IGNORED / REVIEW），
  不传或 null 不筛选；重复值去重，非法值报错。先合并来源再筛选、最后分页：
  `rows` 与分页 `total` 只含匹配交易，`summary`、`issues` 和余额仍为完整日期范围。
  合并交易沿用首个非空来源状态，各来源状态保留在 `sources[]`；OPEN 或无关联
  不能证明账上未从其他入口制证。共享卡及科目自动改道到共享卡时不支持该筛选，
  指定便报错，不会静默忽略。
* `get_shared_card_ledger_line` —— **账面侧**：仅共享卡，各成员账套登记科目上的逐笔
  分录，带每笔之后该科目在本账的余额与逐期的期初/借方/贷方/期末。
  将 `shared_card:<id>` 中的卡 id 传给 `card_id`，不传普通账户 source_id。
* `get_shared_card_voucher_links` —— **流水 ↔ 凭证的关联**：**已经记下来的**
  人工核对组，一条关联可以连着好几笔流水与好几张凭证（一对多、多对多，
  不是一笔配一张）。按流水查传 `tx_id`（`get_fund_line` 的 rows[].id），
  按凭证查传 `voucher_id`（`search_vouchers` 的 items[].voucher_id）或
  `book_id` + `voucher_no`。**不给候选**：没有关联不等于账上没有凭证，
  账上有什么用账面侧看。普通账户不经这个工具 —— `get_fund_line` 的行上带
  `matched_voucher_id`。
* `link_shared_card_vouchers` —— **建立**一条这样的关联（写核对记录，不是
  凭证、不动账上的数）：`tx_ids`（`get_fund_line` 的 rows[].id）+
  `entry_ids`（`get_shared_card_ledger_line` 的 rows[].id），一组可多笔流水、
  多笔分录；两侧合计不等时**必须**在 `note` 里写容缺原因；`tx_ids` 留空时借贷相等为
  账面互抵，借贷不等且写明 `note` 原因时为账面侧容缺核对（后续可传 `group_id` 补流水）。当场写入、不需要二次确认，校验与页面同一套（方向、归属冲突、
  占用、来源变化，任何一条不过就整组不写入）。开关没打开时会被拒。
* `unlink_shared_card_vouchers` —— **撤销**一条关联（`group_id` 取自
  `get_shared_card_voucher_links` 的 `links[].id`）：撤的是**整组**，
  组里的流水与分录回到「待核对」，凭证一个都不动。要改关联关系就撤销后
  重建；同一个开关。
两种共享卡资金线的 `reconciled` 仅表示该笔当前进入有效人工核对组，
不是余额相等或凭证已记账的标志；false 不证明历史上从未核对。
对账就是拿这两条线自己逐笔比：银行有账上没有、账上有银行没有、归属到哪本账。
宿主**不**提供候选配对，也不替你算两侧差额 —— 那些是结论，不是事实；
**人已经确认并记下来的关联**（`get_shared_card_voucher_links`）是事实，可以直接引用。

**三条必须记住的口径**：

1. **两侧不能直接相减**。银行侧是这张卡的流水；账面侧是各成员账套**登记
   科目**的合计 —— 登记科目里可能还有现金等不属于这张卡的业务，两边的区间
   与口径都不同。算出来的差只是**待查的线索**，不是账实差错的结论。
2. **「银行有、账上没有」不等于漏记**。那笔钱可能记在登记范围之外的科目上，
   也可能压根不是业务支出。
3. **跨账套共享卡归创建它的账号所有**。看不到别人的卡；工具返回空列表就是真的
   没有这张卡。

这几段读的是**插件**算出来的那两条线（口径只有一份），不是另算一遍。
功能未部署、未启用或版本不支持时返回中文 `not_supported`，请联系管理员；
账号没有权限时仍返回权限错误。不要把不可用或无权限读成「没有共享卡」。

## 账号可见性

你看到的账套范围＝令牌绑定那个用户被授权的账套范围。用户的权限变了
（撤授权、停用、换角色），你这边**下一次调用就变**，不需要重启也不需要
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
    """递归移除 Pydantic JSON Schema 里冗余的 title 键，减少 tools/list 体积。"""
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


def _unknown_args_message(tool_name: str, unknown: list[str],
                          allowed: set[str]) -> str:
    hints: list[str] = []
    for key in unknown:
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


class AcctMCPServer(MCPServer):
    """不对外发布 ``outputSchema``、拦截未知参数并中文化顶层校验错误的 MCP 服务端。"""

    async def list_tools(self):
        tools = await super().list_tools()
        for tool in tools:
            tool.output_schema = None
            if isinstance(tool.input_schema, dict):
                _strip_schema_titles(tool.input_schema)
        return tools

    async def call_tool(self, name: str, arguments: dict, context=None):
        from mcp.server.mcpserver.exceptions import ToolError
        from pydantic import ValidationError

        from app.mcp.errors import McpBadRequest, _format_validation_error
        from app.mcp.tools.base import _output_model_of

        tool = self._tool_manager.get_tool(name)
        if tool is not None and isinstance(arguments, dict):
            props = (tool.parameters or {}).get("properties")
            if isinstance(props, dict):
                allowed = set(props.keys())
                unknown = sorted(k for k in arguments if k not in allowed)
                if unknown:
                    msg = _unknown_args_message(name, unknown, allowed)
                    return McpBadRequest(msg).to_result(_output_model_of(tool.fn))

        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as exc:
            if isinstance(exc.__cause__, ValidationError):
                friendly = _format_validation_error(exc.__cause__)
                raise ToolError(friendly) from exc.__cause__
            raise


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
