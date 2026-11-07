# 整改结果 · mcp（MCP 令牌与只读工具）

- 组 key：`mcp`
- 编号：F34、F44、F45、F46、F47、F48、F49（7 项）
- 工作区：`.claude/worktrees/sad-lalande-9a47f1`（基线 `34c4e69`）
- 本阶段未提交、未推送、未发布；未连接任何数据库、未初始化/清理测试库。

## 1. 测试命令与真实结果

### 已运行（不连数据库）

```bash
cd backend
PYTHONPATH=. /Volumes/KIOXIA/home/Documents/ChatGPT/财务记账系统/backend/.venv/bin/python \
  -m pytest tests/test_mcp_fix_2026_11_07.py -k pure --noconftest -o addopts='' -q
```

结果：**7 passed, 6 deselected**（0 failed）。

```bash
cd backend
PYTHONPATH=. /Volumes/KIOXIA/home/Documents/ChatGPT/财务记账系统/backend/.venv/bin/python \
  -m pytest tests/test_mcp_fix_2026_11_07.py --noconftest -o addopts='' --collect-only -q
```

结果：**13 tests collected**（含 6 条数据库用例，仅收集，未执行）。

```bash
cd backend
/Volumes/KIOXIA/home/Documents/ChatGPT/财务记账系统/backend/.venv/bin/python \
  -m compileall -q app/mcp app/api/mcp_admin.py tests/test_mcp_fix_2026_11_07.py
```

结果：通过（无输出）。

### 额外运行的相邻纯函数/静态护栏（不连数据库）

```bash
cd backend
PYTHONPATH=. /Volumes/KIOXIA/home/Documents/ChatGPT/财务记账系统/backend/.venv/bin/python \
  -m pytest tests/test_mcp_tool_descriptions.py --noconftest -o addopts='' -q
```

结果：**7 passed**（工具说明未因本次改动漂移）。

```bash
cd backend
PYTHONPATH=. /Volumes/KIOXIA/home/Documents/ChatGPT/财务记账系统/backend/.venv/bin/python \
  -m pytest tests/test_mcp_guardrails.py --noconftest -o addopts='' -q \
  -k '工具清单 or 端点真的挂上 or 启动期自检 or 没有写工具 or 包不引用 or 包不写业务表 or 写入只落在'
```

结果：**7 passed, 6 deselected**（MCP 只读护栏、工具清单、源码写路径扫描均通过）。

> 说明：仓库 `backend/tests/conftest.py` 有 session 级 autouse 夹具会建库/清库，
> 因此本阶段用 `--noconftest` 只执行不依赖数据库夹具的纯函数用例；
> 数据库用例**全部未运行**，不得视为通过。

### 未运行（数据库回归，交最后收口代理）

`backend/tests/test_mcp_fix_2026_11_07.py` 中以下 6 条（需要 `db` / `book` /
`make_voucher` / `client` 夹具，会连测试库）：

1. `test_已吊销令牌轮换被拒不复活`（F44）
2. `test_停用令牌轮换被拒不复活`（F44）
3. `test_最近付款_as_of截止日之后的凭证不参与`（F45）
4. `test_最近付款_as_of覆盖度只统计截止日前的凭证`（F45）
5. `test_工具查询超时后独立会话仍写下读取审计`（F46）
6. `test_资金卡清单按活科目识别_改编码后账户不消失`（F34）

F47 的真实插件链路回归仍由既有 `test_mcp_tools_sharedcard.py` 覆盖（同样未运行）。

## 2. 逐编号结果

| 编号 | 状态 | 实际变更 | 说明 |
|---|---|---|---|
| F34 | 已改待验证 | `backend/app/mcp/tools/detail.py:1916-1928` | `list_fund_sources` 改为按 `bank_statement.account_subject_id == subject.id` 关联活科目，编码从活科目读；不再用上传时的 `account_subject_code` 快照 join。回归：DB 用例（未运行）。 |
| F44 | 已改待验证 | `backend/app/mcp/auth.py:415-437`；`backend/app/api/mcp_admin.py:218-225` | `rotate_token` 先判 `revoked_at is not None or not enabled` ⇒ `ValueError`，再写宽限期；删掉无条件 `enabled=True`。管理端点把 `ValueError` 翻成 400。纯函数回归已通过；HTTP/DB 用例未运行。 |
| F45 | 已改待验证 | `backend/app/mcp/tools/detail.py:1040-1095`、`1133-1151`、`1208-1212`；`backend/app/mcp/coverage.py:70-128` | `_resolve_window` 额外返回 `date_to`（as_of 的日）；`latest_payment` 的凭证查询与 `voucher_coverage` 都按该日期收口，并加一条 as_of 截止说明。纯函数回归已通过；DB 用例未运行。 |
| F46 | 已改待验证 | `backend/app/mcp/tools/base.py:208-260` | `tool_context` 结束先回滚并关闭业务会话（绝不提交业务改动），再用 `SessionLocal.begin()` 独立会话写 `mcp.read` 审计并独立提交。纯函数回归已通过；真实语句超时用例未运行。 |
| F47 | 已改待验证（插件侧待收口） | `backend/app/mcp/tools/detail.py:1642-1729`、`1792-1841` | 共享卡 issues 映射为与普通账户同一个 `FundLineIssue` 形状：`kind` 大写后复用 `fundline._CHAIN_BREAK_KINDS/_UNVERIFIABLE_KINDS` 判定 severity 与计数；`summary.issue_count` 改用插件 `chain["issue_count"]`（完整数）；message 不再是 dict repr，带交易/月份/账套/余额差定位；插件若回传 `message`/`tx_date` 等字段则直接采用。纯函数 + 整段共享卡分支回归已通过；真实插件链路未运行。 || F48 | 已改待验证 | `backend/app/api/mcp_admin.py:71-95` | 删除本地 `_books_of`，`_token_view` 直接调 `mcp_auth.books_of_user(db, user_id)`；删除不再使用的 `Book`/`UserBook` 导入。纯函数委托回归已通过；DB 清单用例未运行。 |
| F49 | 已修复且已验证（纯函数） | `backend/app/mcp/auth.py:151-157` | 限流文案按实际桶键区分：「该用户」/「该令牌」。纯函数用例覆盖两种桶键并全部通过。 |

### 决策与假设

- **F34**：`bank_statement.account_subject_id` 非空且有外键（`ondelete=RESTRICT`），
  所以按 id 关联活科目是完整口径，不需要再用快照码兜底；活科目改到非 1002
  编码时不再列为资金卡，这与 `fundline.account_line` 的产品边界一致。
- **F44**：只允许轮换「当前还能用」的令牌。已吊销（含宽限期内）或 `enabled=False`
  的令牌一律拒绝；旧令牌宽限期语义、用户归属和签发 MFA 闸均未改。代价是
  「连续轮换同一枚旧令牌」不再可行，这正是不让宽限期被反复延长的意图。
- **F45**：`as_of` 的「日」只用于凭证取数/覆盖度的最终日期上限；期间选取仍按
  月粒度，保证「账套最后期间早于 as_of」时仍钳到最近一期。`voucher_coverage`
  的两个可选日期参数默认 `None`，其余调用方行为不变。
- **F46**：工具全部只读，业务会话结束一律回滚；审计独立会话失败只记服务端日志，
  不影响工具回执。审计关闭（`mcp_audit_reads=false`）时连审计会话都不开。
- **F47**：不新建 kind 清单；共享卡插件回传小写 kind，宿主只做 `upper()` 后
  复用 `fundline` 的权威集合。插件只回传前 50 条时，`issue_count` 仍是完整数，
  并在 `notes[]` 明说 `broken_count/unverifiable_count` 只按已回传项统计。
- **F48**：只合并「某人能看哪些账套」这一条查询；`api/books.py` 的
  `_book_rows(..., archived)` 是不同的归档语义，未动。
- **F49**：文案只改措辞，不改计数键与上限。

### 未覆盖与风险

- 本阶段**没有运行任何数据库用例**；上述 6 条 DB 回归与既有 MCP 集成用例
  需由最后收口代理在隔离环境串行执行。
- F47 的真实插件输出尚未在本阶段验证；宿主已兼容「插件补 message/tx_date 等字段」
  与「暂不补、只给 transaction id」两种形态。跨组契约见第 3 节。
- F34 只修 `list_fund_sources` 的账户发现；`fundline.account_line` 的跨年别名
  逻辑未改（不在本组文件边界内，且其行为本身按活科目编码工作）。
- F46 每次工具调用会多开一个短生命周期的审计会话/连接；这是换取「失败也留痕」
  的必要代价，连接在 `with` 结束时归还。
- F44 的守卫在服务层，未来若新增轮换入口也必须走 `mcp_auth.rotate_token`，否则
  仍可绕过（当前仓库唯一调用方是 `api/mcp_admin.py`）。

## 3. F47 跨组契约（交最后收口代理集成）

**宿主现状（已实现，兼容旧插件）：**

- 计数：`summary.issue_count = chain["issue_count"]`（完整数）；`broken_count` /
  `unverifiable_count` 按已回传 issues 的 kind 统计（大写后对照
  `backend/app/bankstatement/fundline.py::_CHAIN_BREAK_KINDS/_UNVERIFIABLE_KINDS`）。
- 定位：优先用 issue 自带字段构造中文 `message`；能按 `transaction` id 在当前页
  `rows` 找到交易时补 `tx_date/tx_time/direction/amount`。
- 已认识的插件字段：`message`、`transaction`、`transactions`、`rows`、`month`、
  `book_id`、`previous_balance`、`next_before_balance`、`difference`、
  `tx_date`、`tx_time`、`direction`、`amount`、`statement_filename`。

**请求插件方（`plugins/com.cwq.sharedcard`）在 `chain.issues[]` 补充：**

- `message`：可直接展示的中文说明（宿主优先采用，不再自行拼）；
- `tx_date` / `tx_time` / `direction` / `amount` / `statement_filename`：
  逐条异常的精确定位（共享卡分页时当前页 `rows` 可能不含该交易）；
- 保持 `kind` 取值与宿主权威集合对齐（`balance_gap` → `BALANCE_GAP`、
  `ambiguous_order` → `AMBIGUOUS_ORDER`；`ledger_*` 类异常若进入该接口，
  需与 `_CHAIN_BREAK_KINDS/_UNVERIFIABLE_KINDS` 对齐或明确由宿主按 warning 处理）。

宿主不需要插件立即改字段：当前实现已能在缺失时回退到 transaction id + 余额差，
不会再把 dict repr 返回给 agent。插件侧变更由收口代理统一集成、联调。
