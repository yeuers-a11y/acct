# accounting · 期末结转与科目体系（F01、F02、F03、F04、F05、F13、F17、F18、F19、F50、F66、F67、F77）

- 工作区：`/Volumes/KIOXIA/home/Documents/ChatGPT/财务记账系统/.claude/worktrees/sad-lalande-9a47f1`
- 组 key：`accounting`（结转 / 科目 / 账套删除 / 期初导入）
- 编号：F01、F02、F03、F04、F05、F13、F17、F18、F19、F50、F66、F67、F77（共 13 项）
- 基线：`34c4e69`（未提交、未推送、未建分支、未发 PR）
- 本阶段禁止任何会连接数据库的测试或测试库初始化/清理；`backend/tests/conftest.py` 的 `_test_database`
  是 session 级 autouse 夹具（建库 + `DROP SCHEMA public CASCADE`），因此
  **纯函数用例用 `--noconftest` 跑，DB 用例一律只写不跑**，留收口阶段在安全隔离后串行执行。
- 未修改（他人所有权，本组未触碰）：`backend/tests/test_subject_year_code_subtree.py`、
  `backend/app/accounting/importer.py`、`backend/app/api/vouchers.py`、`backend/app/ledger/queries.py`、
  `项目审查报告_2026-11-07.md`、`docs/整改台账_2026-11-07.md`、`docs/整改分工_2026-11-07.md`、
  其他组结果文件。工作区里这些文件的改动属于并行组。

---

## 一、测试命令与真实结果

### 1. 已运行（不连数据库）

```bash
cd backend
PYTHONPATH=. /…/backend/.venv/bin/python -m pytest --noconftest -o addopts="" -q \
  tests/test_accounting_remediation_2026_11_07.py
```

结果：**7 passed，12 errors**（0.57s）。

- 7 passed = 纯函数用例：F13（2）、F19（2）、F66、F67、F04。
- 12 errors = 12 个**需要数据库**的用例，在 `--noconftest` 下拿不到 `db`/`client`/`auth` 夹具而报
  fixture error。**这不是失败，也不是通过** —— 它们本阶段按约定不执行，
  逐条清单见下 §三。

```bash
cd backend
/…/backend/.venv/bin/python -m py_compile \
  app/accounting/periods.py app/accounting/book_deletion.py app/accounting/subject_importer.py \
  app/accounting/initialization.py app/accounting/opening_importer.py app/api/books.py \
  app/api/subjects.py app/ledger/engine.py app/core/config.py \
  tests/test_accounting_remediation_2026_11_07.py tests/test_year_end_subject_change.py
```

结果：**COMPILE_OK**（无输出即成功）。

```bash
cd frontend
ln -s /…/财务记账系统/frontend/node_modules node_modules   # 工作区没有 node_modules
node --test tests/*.test.mjs
rm -f node_modules                                          # 跑完立刻拆掉，不留痕
```

结果：**tests 323 / pass 318 / fail 5**。

5 条失败全部在 `frontend/tests/test_reviewfix_money_format.test.mjs`，断言的是
`frontend/src/components/OpeningImportDialog.vue` 里的 `const money = …` 写法。
该文件**不在本组所有权内**，工作区里是并行组（F59，报表组）正在改的中间态
（`git diff --stat` 显示 5 insertions / 4 deletions），本组未改动它，也未替它改测试。
本组前端用例 `frontend/tests/year_end_subject_change.test.mjs` 在这 318 条通过之内。

```bash
cd frontend
node tests/check_syntax.mjs
```

结果：**语法自检通过：237 个文件**（src、tests、scripts 下的 .js / .mjs 与 .vue 脚本段）。

### 2. 已写、本阶段未运行（需要数据库，收口阶段串行执行）

全部在 `backend/tests/test_accounting_remediation_2026_11_07.py`，文件内每条都标注了
`（连库 · 本阶段未执行）`：

| 用例 | 覆盖 |
|---|---|
| `test_F01_重新结转12月不删年度结转凭证` | F01 |
| `test_F01_重新结转后年度结转凭证仍然认得出来` | F01（含签名链重签） |
| `test_F03_年度结转第二次执行按删除后的余额重算` | F03 |
| `test_F05_导入的结转凭证单列出来` | F05 |
| `test_F02_有流水对账单的账套也删得掉` | F02 |
| `test_F17_发票规则引用着科目时不能覆盖导入` | F17 |
| `test_F18_非末级科目一律拒绝写期初` | F18（接口层） |
| `test_F18_父级自身的零快照不再把期初压成零` | F18（引擎层） |
| `test_F67_接口层拒绝带空白的科目编码` | F67（接口层） |
| `test_F50_删除账套的审计快照记着是哪条路径` | F50 |
| `test_F77_确认必须绑定新名字` | F77 |
| `test_F77_改了第三个名字之后旧确认失效` | F77 |

---

## 二、逐编号状态

### F01 · P1 · 已改待验证

- 变更：`backend/app/accounting/periods.py:1074`（新增 `_MONTH_END_CARRY_FORWARD_SUFFIXES`）、
  `backend/app/accounting/periods.py:1185-1204`（`carry_forward_profit` 里的 `existing` 过滤）。
  「重新结转损益」现在**只认本期的两张月末凭证**（remark 形如 `{期间码} 结转损益（收入类）` /
  `结转损益（成本费用类）`），不再把年度结转写的那张「结转本年利润」一起删掉 ——
  那张归 `year_end_carry` 自己管，删了不重建，本年利润会重新挂上全年利润、
  未分配利润归零，而借贷仍然平、全程无报错。
- 连带必须一起改的地方（否则新缺陷）：签名链。月末凭证是年度结转凭证的**前一张**，
  删掉它链就断了，年度结转凭证下一次验签失败 → 被判成「来源不明的结转凭证」，
  次年年度结转直接报错停下。所以加了
  `backend/app/accounting/periods.py:1077-1093`（`_resign_carry_forward`）与
  `backend/app/accounting/periods.py:1123-1130 + 1143-1145`（`_drop_carry_forward` 里
  **删之前**先记下「同期间、非本次要删、验过是系统生成的」那些，删完按当前链重签）。
  只重签本来就验得过凭证，不给伪造的凭证开口子。
- 回归：`test_F01_重新结转12月不删年度结转凭证`、
  `test_F01_重新结转后年度结转凭证仍然认得出来`（**已写未跑**）。
- 未覆盖/风险：签名链重签是本组自行发现并一并修掉的连带缺陷；
  「删除年度结转凭证」这条路径（年度结转重跑时删自己那张）走的是 `_drop_carry_forward`，
  同样会重签链上的幸存者 —— 逻辑共用，但本阶段没有 DB 用例单独钉住这条路径。

### F02 · P1 · 已改待验证

- 变更：`backend/app/accounting/book_deletion.py:88`（导入 `BankStatement` / `BankStatementRule`）、
  `backend/app/accounting/book_deletion.py:339-343`（删 `PeriodOpening` **之前**先删
  `BankStatementRule` 与 `BankStatement`；`bank_statement` 的 CASCADE 会带走
  `bank_statement_row` / `bank_statement_row_subject`）、
  `backend/app/accounting/book_deletion.py:24-29`（模块说明补上三条 RESTRICT 依赖）。
- 原因：`bank_statement*.subject_id` 是指向 `subject` 的 RESTRICT 外键，
  账套删不掉 → 用户只能卡在这里，账面却已经删了一半。
- 回归：`test_F02_有流水对账单的账套也删得掉`（**已写未跑**）。
- 未覆盖/风险：删除顺序依赖 `bank_statement` 的 ON DELETE CASCADE 把 row / row_subject 带走，
  这一条本阶段没有连库核实级联是否齐全；若某张子表没有 CASCADE，收口阶段跑该用例会暴露。

### F03 · P1 · 已改待验证

- 变更：`backend/app/accounting/periods.py:1750-1820`（`year_end_carry` 的本年利润冲平段）。
  顺序改成：**先**找 12 月里已有的年度结转凭证（`stale`）→ **再**算余额 →
  `if bal != ZERO or stale:` 才解锁 12 月 → 删掉 `stale` → **换一个新引擎重算**余额 →
  `bal != ZERO` 才建凭证；余额恰好归零时把解锁过的期间**关回去**（`elif unlocked_for_carry`）。
- 两个原因：① 旧代码先按「含旧凭证」的余额算 amt、再删旧凭证，amt 少算一笔，
  本年利润冲不平、未分配利润错位，而借贷仍平衡；② `LedgerEngine` 实例内记忆化，
  删凭证前构造的实例拿到的仍是旧数，必须新建引擎重算。
- 回归：`test_F03_年度结转第二次执行按删除后的余额重算`（**已写未跑**）。
- 未覆盖/风险：「删旧凭证后余额恰好归零 → 关回去」这条分支没有单独用例；
  它只在结转完本年利润恰好被抹平时才会走到。

### F04 · P1 · 已改待验证

- 变更：
  - `backend/app/core/config.py:183-200`：新增 `carry_forward_signature_secret` 与
    `carry_forward_signature_previous_secret`（**默认留空**）。
  - `backend/app/accounting/periods.py:848-855`（`_derive_signature_key`）、
    `:857-882`（`_signature_key`：优先专用密钥，留空则与旧版逐字一致）、
    `:884-905`（`_accepted_signature_keys`：当前 + 兼容旧 + 轮换前一把）、
    `:920-937`（`_carry_forward_token` 增加 `key` 形参，只给验签用）、
    `:1052-1058`（`_is_system_carry_forward` 改成逐把密钥比对）。
  - `.env.example:161-168`：两项的用途与轮换顺序（注释，不给默认密钥值）。
- 设计（不替换新默认密钥，不作废存量签名）：
  1. **默认留空 = 与旧版逐字相同**（仍从 `JWT_SECRET` 派生），升级不需要任何动作，
     存量结转凭证的签名继续有效。
  2. 要轮换 `JWT_SECRET` 时，**先把当前 `JWT_SECRET` 的值原样写进
     `CARRY_FORWARD_SIGNATURE_SECRET`** —— 派生算法逐字相同，存量签名立刻继续有效，
     此后 `JWT_SECRET` 再怎么换都不影响结转。
  3. 轮换专用密钥本身时，把旧值放进 `CARRY_FORWARD_SIGNATURE_PREVIOUS_SECRET`；
     等各期重新结转（新凭证用当前密钥重签）后再清掉旧值。
  4. 密钥只从服务端配置取，**不写入数据库、不输出到日志/接口/错误信息**。
- 回归：`test_F04_专用密钥与旧JWT密钥同时被接受`（**已跑，通过**）：设置专用密钥后，
  旧 `JWT_SECRET` 派生的签名与新密钥派生的签名都能验过。
- 未覆盖/风险：`PREVIOUS` 那一档（第三把密钥）没有单跑用例；
  生产环境实际轮换仍需人工按上面三步做，本组无法替运维执行。

### F05 · P1 · 已改待验证

- 变更：`backend/app/accounting/periods.py:793-836`（`carry_forward_status`）：
  查询从「只看 `source == "CARRY_FORWARD"`」改成 `svc_organize.carry_forward_clause()`
  （与 `organize.is_carry_forward` 同一份判据：来源标记 + remark/分录摘要），
  结果拆成 `system_vouchers`（系统生成、重新结转会删掉）与 `imported_vouchers`
  （导入或手工写的，不归「重新结转」管，需人工处理）。
  `vouchers` 保持原义（**只列系统生成的那几张**），确认框据此点名要删的凭证；
  `posted` 也按系统生成的那几张算。
- 同步的直接消费者（任务要求「加了区分字段要同步直接消费者」）：
  - `frontend/src/views/period/PeriodPanel.vue:27-34`：状态条显示系统结转凭证，
    另有导入的用单独一行提示「另有导入的 X、Y，需手工处理」。
  - `frontend/src/views/period/PeriodPanel.vue:208-209` 与 `:578`：默认状态补上
    `system_vouchers` / `imported_vouchers` 两个空数组，避免解构出 undefined。
- 回归：`test_F05_导入的结转凭证单列出来`（**已写未跑**）。
- 未覆盖/风险：前端那条提示只在本组自己的 `PeriodPanel.vue` 里；
  其它界面（MCP、报表）用的是 `organize` 自己的判据，本组未改。

### F13 · P1 · 已修复且已验证

- 变更：`backend/app/accounting/subject_importer.py:286-374`（`_check_prefix_categories`）。
  原来的检查只覆盖「按首位推出来的类别」，**用户自己填的 `category` 不参与核对** ——
  于是整段 `1xxx` 资产科目被标成 `PROFIT` 也能导入，月末结转会把资产科目的余额
  当成损益冲掉。现在**独立地再复核一遍 `category == "PROFIT"` 的行**：
  首位不在标准表里、或首位对应的标准类别不是损益 → 报错。
- 旧准则兼容：复核只针对 `category == "PROFIT"` 且首位在标准表里的行 ——
  旧准则把损益类放在 `6xxx`（首位不在标准表），不会被误伤。
- 回归：`test_F13_整段1xxx被标成损益类时报错`、
  `test_F13_旧准则的6xxx损益类不误伤`（**已跑，通过**）。

### F17 · P2 · 已改待验证

- 变更：
  - `backend/app/accounting/initialization.py:62-201`（`subject_import_state`）：
    新增目标年度的引用计数 —— `InvoiceConfig` 的 5 个科目列、`InvoiceRule`、
    `BankStatement`、`BankStatementRule`、`BankStatementRowSubject`；
    `can_overwrite` 增加 `invoice_refs == 0 and bank_refs == 0`。
  - `backend/app/api/subjects.py:207-229`（`_import_blockers`）：把拦截原因按
    凭证/分录/发票配置/发票科目规则/资金线对账单/流水科目规则/流水对方科目
    分条列名；`:277`、`:338`（预览的 `blocked_reason` 与导入时的 409 文案）共用它。
- 原因：科目表被覆盖导入时，原来只检查凭证/分录引用，
  发票配置与资金线对账单仍指着旧科目 → 覆盖后它们的指向变成「另一年的科目」或悬空。
- 回归：`test_F17_发票规则引用着科目时不能覆盖导入`（**已写未跑**）。
- 未覆盖/风险：**残留不一致** —— `init_states.can_import_subjects`（初始化向导那一步）
  仍然只数凭证与分录，不数发票/资金线引用。它与 `subject_import_state.can_overwrite`
  两个口径不一致：向导说「可以导入」，接口会回 409。本组的文件所有权覆盖不到
  向导那一步的计算口径，**留给收口阶段决定**：要么把 `can_import_subjects` 对齐，
  要么在向导里直接提示「有发票/资金线引用会被挡住」。这是本次唯一没做完的口径尾巴。

### F18 · P2 · 已改待验证

- 变更（两处，缺一不可）：
  - `backend/app/api/books.py:988-993`：写期初时，**非末级科目一律拒绝**
    （原来只在「金额非 0 且非末级」时才拒绝，金额为 0 的父科目照写不误，
    写进去的期初在汇总时被当成父级自己的数）。
  - `backend/app/ledger/engine.py:637-655`（`_roll_up_openings.subtree_total`）：
    **自身快照是 0 且有下级时按「无快照」算**（`own_row != ZERO or not subs`）。
    原来「有快照就是 0」会把父级的 0 加到下级合计上，把整棵子树的期初压成 0。
    引擎侧同时把「零快照」与「没有快照」分开处理，docstring 里写明了这条口径
    （`backend/app/ledger/engine.py:605`）。
- 回归：`test_F18_非末级科目一律拒绝写期初`、
  `test_F18_父级自身的零快照不再把期初压成零`（**均已写未跑**）。
- 未覆盖/风险：引擎那处改动影响所有期初汇总（包括历史年度已录的期初），
  数值口径变了；本阶段没有连库跑过任何报表/期初相关回归，收口阶段需连带跑
  报表组与账簿相关用例确认没有口径漂移。

### F19 · P2 · 已修复且已验证

- 变更：`backend/app/accounting/opening_importer.py`：
  - `:420-522`（`_parse_ufida_rows`）：用友余额表**没有「方向」列**，
    方向由值所在的列决定。以前用「借方列 > 0 且贷方列 == 0」来判方向，
    红字（负数）余额两边都成立 → **整行被当成空行丢掉**，用户的负数期初静默消失。
    现在按「有借方值 / 有贷方值」判断，有值就保留，并记 `display_side`
    （借方为正 → `借`，否则 → `贷`），金额按符号带出。
  - `:431-437`、`:415`、`:623-632`：被跳过的行现在**带上行号与科目编码/名称**
    （`skipped_rows`，最多 200 条），预览里能看出「哪一行没进来、为什么」。
    `_parse_ufida_rows` 的返回值从 3 元组改成 4 元组，`parse_opening_rows` 与
    `_summarize` 同步跟上（`skipped_rows=None` 默认值，老调用方不受影响）。
- 回归：`test_F19_负数余额行不再被当成空行丢掉`、
  `test_F19_被跳过的行要带上行号与科目`（**已跑，通过**）。

### F50 · P2 · 已改待验证

- 报告给的是两条路：加 UI 二次确认，或**写进管理员文档 + 审计**。
  按任务要求「若既有用户设计明确说不提示，就不要推翻产品决定」，
  本组走的是**文档 + 审计**这一支：保留名「删除」触发的是**立即物理删除、
  没有二次确认、没有回收站、没有撤销** —— 这是产品既有决定，本组不改行为。
- 变更：
  - `backend/app/accounting/book_deletion.py:301-307`：删除前的审计快照里加上
    `"trigger"`（触发来源：`RENAME_TO_DELETION` / 收回授权等），
    事后能分得清「这本账是怎么没的」。
  - `ARCHITECTURE.md:9009`（§11.7.13 下新增「管理员须知：保留名与误操作风险（审查 F50）」）：
    写明保留名是什么、误删即物理删除且无法撤销、动手前应做的检查、
    以及「谁能触发」这条闸门。
- 回归：`test_F50_删除账套的审计快照记着是哪条路径`（**已写未跑**）。
- 未覆盖/风险：审计里的 `trigger` 依赖 `delete_book(..., trigger=...)` 的调用方传值，
  本组只改了 `book_deletion.py` 内的那一处快照构造；**其它调用方**（若有绕过 `delete_book`
  直接删账套的路径）不在本组文件内，收口阶段可核一遍是否都走了这条。

### F66 · P2 · 已修复且已验证

- 变更：`backend/app/core/config.py:934-937`（`persistent_escape_hatches`）：
  比对前先归一键名 —— 去掉 dotenv 的 `export ` 前缀、去首尾空白、转大写。
  pydantic-settings 认小写键、也认 `export KEY=value` 的写法；原来只认全大写裸键，
  于是这两种写法「闸门开了但看不见」：既不阻断、也不列进 problems。
- 回归：`test_F66_小写与export前缀的键名一样算逃生口`（**已跑，通过**）。

### F67 · P2 · 已修复且已验证

- 变更：`backend/app/api/subjects.py:35-45`（新增 `_normalize_code`）：
  去首尾空白；空编码报「科目编码不能为空」；**含内部空白报「科目编码不能包含空白」**。
  `create_subject`（`:511` 起）与 `update_subject`（`:868`）都用它，
  报错文案、存在性检查、`_assert_no_own_balance` 的动作名、`_reject_carry_forward`
  与实际入库的 `code` 全部用同一个归一化后的值，不会出现「检查用一套、写入用另一套」。
- 与 F77 的关系：F77 的确认协议用 `\t` 分隔 `(编码, 新名字)`，
  正是靠「编码不允许含空白」才不会出现分隔歧义。
- 回归：`test_F67_科目编码去掉首尾空白但拒绝内部空白`（**已跑，通过**）；
  `test_F67_接口层拒绝带空白的科目编码`（**已写未跑**，接口层）。

### F77 · P2 · 已改待验证

- 变更：`backend/app/accounting/periods.py:1903-1924`（`year_end_carry` 的确认校验）：
  确认键从「只有科目编码」改成 **`(编码, 新名字)`**。旧协议只比编码时，
  同一个编码在两次点击之间被改成第三个名字，旧确认照样放行 —— 钱搬到用户没看过的
  科目上，借贷仍然平、系统自检不报错。现在协议是每个元素 `"<code>\t<new_name>"`，
  **只传编码的旧客户端不再放行**（那等于没有绑定名字）。
- 同步的直接消费者：
  - `frontend/src/views/period/PeriodPanel.vue:762`：
    `codes = (data.subject_changes || []).map(c => \`${c.code}\t${c.new_name || ''}\`)`。
  - `frontend/src/api/book.js:117-120`：注释写清 `(code, new_name)` 协议。
  - `frontend/tests/year_end_subject_change.test.mjs:61`：断言同步改成新协议（**已跑，通过**）。
  - `backend/tests/test_year_end_subject_change.py`：5 处确认调用点改成 `"1002\t其他货币资金"`
    之类的形式，docstring 第 5 条改成「(编码, 新名字)」。
  - `backend/tests/test_book_year_isolation.py:407`：`confirmed_subject_codes=["1002\t银行存款（次年自定义）"]`。
- 回归：`test_F77_确认必须绑定新名字`、`test_F77_改了第三个名字之后旧确认失效`（**已写未跑**）。
- 未覆盖/风险：**前端与后端的协议必须同时上线**。后端已不放行「只传编码」的旧请求，
  若前端版本没跟上，用户会看到 409 反复弹确认框。本组已同步了本组名下的前端文件，
  但**跨组/其他调用方**（若有别的客户端调 `POST /api/books/{id}/year-end`）不在本组边界。

---

## 三、留给收口阶段的事

1. **12 个 DB 回归用例全部未跑**（清单见 §一.2）。跑之前先做安全隔离，
   且**不得与其他组并发重置共享的 `cwq_test`**。
2. **F17 的口径尾巴**：初始化向导的 `init_states.can_import_subjects` 仍只数凭证/分录，
   与 `subject_import_state.can_overwrite` 不一致。修它要动向导那一步的计算口径
   （不在本组文件所有权内）。
3. **F18 的引擎改动影响面**：期初汇总口径变了，报表/账簿相关回归需要连带跑一遍。
4. **F77 的前后端协议必须同批上线**：后端不再接受只传编码的旧确认。
5. **F50 的 `trigger` 覆盖面**：`delete_book` 之外的删账套路径需要核一遍。

## 四、明确没有做的事

- 没有替换结转签名密钥的默认值（F04 走的是「专用密钥 + 兼容旧密钥 + 轮换前一把」，
  默认留空时与旧版逐字相同），没有作废任何存量签名。
- 没有推翻「保留名『删除』即物理删除、不做 UI 二次确认」这个产品决定（F50 走文档 + 审计）。
- 没有改 `init_states.can_import_subjects`（F17 的口径尾巴）、没有动
  `backend/tests/test_subject_year_code_subtree.py`、`backend/app/accounting/importer.py`、
  `backend/app/api/vouchers.py`、`backend/app/ledger/queries.py`。
- 没有新增数据库迁移、没有操作生产数据、没有读 `.env` 的任何秘密值、没有输出密钥。
- 没有提交、没有推送、没有切分支、没有建 PR、没有发布。
