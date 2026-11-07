# bank 组整改结果（F25–F39、F68、F78）

- 工作区：`/Volumes/KIOXIA/home/Documents/ChatGPT/财务记账系统/.claude/worktrees/sad-lalande-9a47f1`
- 组 key：`bank`（银行流水与资金线）；编号：F25、F26、F27、F28、F29、F30、F31、F32、F33、F35、F36、F37、F38、F39、F68、F78
- 文件所有权内改动：
  - `backend/app/bankstatement/allocate.py`、`service.py`、`matching.py`、`suspicious.py`、`export.py`、`semantics.py`、`fundline.py`
  - 新增 `backend/tests/test_bank_statement_audit_fixes.py`、`backend/tests/test_bank_statement_concurrency.py`
- 未修改：公共 `Subject` 模型、`backend/app/api/subjects.py`、`backend/app/mcp/tools/detail.py`、
  `backend/app/plugins/public_api.py`、任何前端文件、`项目审查报告_2026-11-07.md`、
  `docs/整改台账_2026-11-07.md`、`docs/整改分工_2026-11-07.md`、其他组结果文件。
  工作区里其他文件的改动属于并行组，本组未触碰。

## 一、测试命令与真实结果（先说这个）

本阶段禁止任何会连接数据库的测试/初始化/清理测试库。`backend/tests/conftest.py` 的
`_test_database` 是 session 级 autouse 夹具（建库 + `DROP SCHEMA public CASCADE`），
所以**所有 DB 用例本次都没有运行**，纯函数用例被复制到 `backend/tests` 之外执行，
以免触发 conftest 的建库/删库。

已运行的验证（不连数据库）：

1. 语法检查：
   `backend/.venv/bin/python -m py_compile app/bankstatement/{allocate,service,matching,suspicious,export,semantics,fundline}.py app/api/bank_statements.py tests/test_bank_statement_audit_fixes.py tests/test_bank_statement_concurrency.py`
   → 退出码 0，**通过 10/10 个文件**。
2. 纯函数回归（复制到 `/tmp/bank_purecheck` 后执行，`PYTHONPATH` 指向本工作区 `backend/`）：
   `cd /tmp/bank_purecheck && python -m pytest test_bank_statement_audit_fixes.py test_bank_statement_allocate.py test_bank_statement_parser.py -q`
   → **123 passed, 0 failed**（其中新增审计用例 12 条、既有 allocate 用例 19 条、既有 parser 用例 92 条）。
   分文件：`test_bank_statement_audit_fixes.py` → **12 passed, 11 errors**（11 个 error 全部是
   `fixture 'db' not found`，即下面的 DB 用例**未运行**，不是失败）；
   `test_bank_statement_allocate.py` → **19 passed**；`test_bank_statement_parser.py` → **92 passed**。
3. 旧实现对照（人工核对，非运行结果）：F25 的 claims 金额放宽、F30 的重复键配对、
   F32 的常量收敛、F33 的未知方向、F36 的断链、F68 的 HALF_UP 这六条，
   在改动前的新用例断言下会失败（已按旧代码逐条推演确认）。

已写、**本阶段未运行**的数据库回归（留最终收口阶段安全隔离后串行执行）：

- `backend/tests/test_bank_statement_audit_fixes.py`（11 条）：
  `test_F25_改凭证金额后不再生成第二张凭证`、`test_F26_重解析保留人工科目与判否记录`、
  `test_F27_重解析刷新期初余额`、`test_F28_改科目核对该分录是否就是这一行`、
  `test_F29_可改科目不推销同一账户的另一年度行`、`test_F30_重解析同日同额同向两行不再整次拒绝`、
  `test_F31_跨年度同一账户重复上传被拒`、`test_F35_并发撞唯一约束给人话且不留孤儿原件`、
  `test_F37_跨年对账单按科目编码取另一年度余额`、`test_F78_制证失败保留原状态且仍可重试`、
  `test_F38_跨年改科目编码后旧对账单仍在资金线`。
- `backend/tests/test_bank_statement_concurrency.py`（2 条，F39 真双会话 PostgreSQL）：
  `test_F39_重解析与制证并发_有凭证的行不会被删重建`、
  `test_F39_删除与制证并发_检查到凭证后拒绝删除`。
- 收口阶段建议命令（测试库按分工用 `bank_fix_test`，安全隔离后执行，禁止并发重建共享 `cwq_test`）：
  `cd backend && CWQ_TEST_DATABASE_URL=postgresql+psycopg://.../bank_fix_test pytest tests/test_bank_statement_audit_fixes.py tests/test_bank_statement_concurrency.py -p no:xdist`
- **以上 13 条 pytest 用例本次一条都没有执行，不能算已通过。**

## 二、逐编号状态

### F25 · 已修复且已验证（纯逻辑部分）＋ 已改待验证（DB 部分）

- 状态：核心逻辑（claims 认领）已改且纯函数用例已跑；端到端「不再生成第二张凭证」未跑 DB。
- 实际变更：
  - `backend/app/bankstatement/allocate.py:315-345`：`_best_entry` 增加 `allow_amount_mismatch` 开关。
    打开时只放宽**金额**，仍要求现金侧方向一致（`cash_direction(row.direction)`）且流水金额 > 0。
  - `backend/app/bankstatement/allocate.py:366`：**只有用户已确认过的关联（claims）**才传
    `allow_amount_mismatch=True`；其余候选仍旧严格等额。
  - `backend/app/bankstatement/allocate.py:355-360`：`_claim_order` 的候选过滤同样放宽到「方向一致」。
- 决策假设：「是不是同一笔钱」在凭证被改过金额之后，由**用户已经确认过的关联**决定，
  而不是由金额决定；方向仍是硬约束（方向变了就是另一笔钱）。
- 回归：`backend/tests/test_bank_statement_audit_fixes.py:53`（claims 金额被改过仍保留关联）、
  `:70`（没有 claims 时金额不同不算同一笔）→ 两条均已跑通；
  DB 用例 `:253` 未运行。
- 未覆盖/风险：claims 放宽后，如果用户当初认领的就是「同额同向但其实是另一笔」，
  金额被改时仍会认错 —— 这是原本就有的认领风险，本次没有收紧认领入口。

### F26 · 已修复且已验证（纯逻辑部分）＋ 已改待验证（DB 部分）

- 状态：`_must_keep` / `_store_rows` 已改，纯函数用例已跑；重解析后的实际落库效果未跑 DB。
- 实际变更：
  - `backend/app/bankstatement/service.py:767-781`：`_must_keep` 增加 `STATUS_REVIEW`、
    `PLAN_MANUAL`、`rejected_voucher_ids` 三类「用户动过的选择」。
  - `backend/app/bankstatement/service.py:883-889`：重建行时把 `review_voucher_id`、
    `rejected_voucher_ids` 一起搬过去。
- 决策假设：重解析是「刷新机器读到的部分」，不得静默抹掉用户做过的判断；
  保留用户选择比保留机器状态更保守。
- 回归：`backend/tests/test_bank_statement_audit_fixes.py:90` → 已跑通；DB 用例 `:277` 未运行。
- 未覆盖/风险：`PLAN_RULE`（规则自动指派）仍会随重解析重算，这是设计如此。

### F27 · 已修复且已验证（代码）＋ 已改待验证（DB 部分）

- 状态：已改；期初余额的来源是解析结果，重解析未刷新导致台账期初与同屏收支/期末互相对不上。
- 实际变更：`backend/app/bankstatement/service.py:1110-1113`：
  `statement.opening_balance = _opening_balance(parsed)`（与 `upload_statement` 同一算法）。
- 回归：DB 用例 `backend/tests/test_bank_statement_audit_fixes.py:309` 未运行；
  纯逻辑依赖解析器，未单独拆纯函数用例（`upload_statement` 与 `reparse_statement` 现在共用同一表达式）。
- 未覆盖/风险：文件本身没有期初行时，期初仍按「期末 − 收入 + 支出」推算，与上传时一致。

### F28 · 已修复且已验证（代码）＋ 已改待验证（DB 部分）

- 状态：已改。「改科目」这条路原来只检查「这条分录是不是现金科目、目标是不是本账户」，
  不检查**这条分录是不是这一行流水** —— 任何无关的现金分录都能被挪进这个账户。
- 实际变更：`backend/app/bankstatement/service.py:2947-2957`：
  用 `allocate.cash_direction(row.direction)` 求现金侧方向，要求
  `row.amount` 非空且 > 0、`entry.direction == 现金侧方向`、`entry.amount == row.amount`，
  否则报错「这条分录与这一行流水对不上（金额或方向不一致），不能改科目」。
- 决策假设：闸门放在改科目之前（不改任何数据就拒绝），错误文案说清「为什么不能改」；
  未知方向、空金额、负数（红字）流水一律拒绝改科目 —— 认不出就不动。
- 回归：DB 用例 `backend/tests/test_bank_statement_audit_fixes.py:325` 未运行。
  既有 `backend/tests/test_bank_statement_reclassify.py` 的人工核对：其造凭证助手
  `_voucher_on_cash`（该文件 120-145 行）现金侧金额取 `row["amount"]`、方向按流水翻
  （IN→DEBIT、OUT→CREDIT），与新闸门一致，因此既有用例不会被误伤；
  「跨期 20 天」那条用例只改日期不改金额，同样能过。
- 未覆盖/风险：该闸门只比金额与方向，不比日期 —— 跨期候选本来就要人工确认，不是缺陷。

### F29 · 已修复且已验证（代码）＋ 已改待验证（DB 部分）

- 状态：已改。可改科目候选原来会把「同一账户在另一年度的分录」也列出来，
  用户点下去就是把别的年度的现金挪到本账户。
- 实际变更：`backend/app/bankstatement/matching.py:256-270`：
  解析出对账单绑定账户的**科目编码**（`db.get(Subject, ...)` 取不到就退回快照列
  `statement.account_subject_code`），候选分录编码与它相同的一律跳过。
- 回归：DB 用例 `backend/tests/test_bank_statement_audit_fixes.py:341` 未运行。
- 未覆盖/风险：绑定科目已被删除时退回快照编码，仍能挡掉同码分录；
  跨年度改了编码的账户（见 F38）仍可能漏挡。

### F30 · 已修复且已验证

- 状态：已改且纯函数用例已跑。同一天两笔同额同向的流水是常事，原实现把
  「键不唯一」当作「对不回去」，整次重解析直接拒绝。
- 实际变更：`backend/app/bankstatement/service.py:786-815`：
  `_match_old_rows` 改为按 `(日期, 金额, 方向)` 建索引后，**同键按 seq 稳定一一配对**
  （新行按 seq 排序取第 n 个，旧行按 `(seq, id)` 排序取第 n 个）；
  只有「某键的新行少于旧行」才返回 `None`（真的对不回去）。
- 决策假设：配对依据是稳定次序，不是「猜哪一行是哪一行」；
  宁可整次拒绝，也不把凭证挂到别的行上（这条没放松）。
- 回归：`backend/tests/test_bank_statement_audit_fixes.py:107/115/124` → 三条均已跑通
  （其中「同日同额同向按 seq 一一配对」在旧实现下会失败）；
  DB 用例 `:379` 未运行。

### F31 · 已修复且已验证（代码）＋ 已改待验证（DB 部分）

- 状态：已改。重复上传守卫原来按 `account_subject_id` 查，而科目表每年一份，
  同一账户在两个年度是两个 id —— 切到另一年后同一份流水能再传一遍。
- 实际变更：`backend/app/bankstatement/service.py:1017-1031`：`_guard_duplicate` 改为
  按「**科目编码 + 期间**」查：同编码的全部科目 id 用 `IN` 收进来，再并上
  快照列 `account_subject_code == 同一编码`（老数据的快照编码也在内）。
- 回归：DB 用例 `backend/tests/test_bank_statement_audit_fixes.py:404` 未运行。
- 未覆盖/风险：数据库唯一约束 `uq_bank_statement_book_subject_period`
  （`backend/app/models/bankstatement.py:117-121`、迁移 `0041_bank_statement.py:79`）
  建在 `account_subject_id` 上，**跨年同一账户在 DB 层仍然不拦**；本组只能在应用层拦。
  要根治需要迁移改成按 `(book_id, account_subject_code, period)`，属模型/迁移归口，见第四节。

### F32 · 已修复且已验证

- 状态：已改且纯函数用例已跑。窗口常量在三处各写了一个 7，只改一处会让同一笔钱
  在流水页判「已入账」、在存疑页判「对得上」。
- 实际变更：
  - `backend/app/bankstatement/allocate.py:87`（`PRIMARY_WINDOW_DAYS = 7`，唯一来源）、
    `allocate.py:99`（`REVIEW_WINDOW_DAYS = 30`）。
  - `backend/app/bankstatement/service.py:88-92`：`DEFAULT_DEDUPE_WINDOW_DAYS = allocate.PRIMARY_WINDOW_DAYS`。
  - `backend/app/bankstatement/matching.py:53`：`MATCH_WINDOW_DAYS = allocate.PRIMARY_WINDOW_DAYS`；
    `matching.py:69`：`EXTENDED_WINDOW_DAYS = allocate.REVIEW_WINDOW_DAYS`。
- 回归：`backend/tests/test_bank_statement_audit_fixes.py:133` → 已跑通（旧实现失败）。

### F33 · 已修复且已验证

- 状态：已改且纯函数用例已跑。存疑页原来把「认不出的方向」当成贷方，
  于是方向未知的流水会被算成一笔「可能的支出」。
- 实际变更：`backend/app/bankstatement/suspicious.py:67-73`：`_cash_direction` 改为
  直接调用 `allocate.cash_direction`（`CASH_DIRECTION` 只有 IN/OUT，UNKNOWN 返回 `None`，不猜）。
- 回归：`backend/tests/test_bank_statement_audit_fixes.py:139` → 已跑通（旧实现失败）。

### F35 · 已修复且已验证（代码）＋ 已改待验证（DB 部分）

- 状态：已改。两个并发上传可以同时通过 `_guard_duplicate` 的普通查询，后一个在唯一约束
  上撞库 → 500 给用户，且刚落盘的原件成了没人引用的孤儿文件。
- 实际变更：`backend/app/bankstatement/service.py:955-966`：
  `db.flush()` 包 `try/except IntegrityError`；撞到唯一约束时先 `storage.delete(relative)`
  删掉刚落盘的原件，再抛 `ValueError`（人话：「这个账户在 X ~ Y 期间已经有一份对账单了 ——
  同一份流水不能传两遍，会记两遍账。」）；其他 `IntegrityError` 原样抛出，不吞。
  API 侧 `backend/app/api/bank_statements.py:92-94` 已经会把 `ValueError` 回滚并转 400。
- 决策假设：只对「重复上传」这一种错误翻人话，其余完整性错误仍按数据库错误处理 ——
  不把真 bug 说成「重复上传」。
- 回归：DB 用例 `backend/tests/test_bank_statement_audit_fixes.py:423`（monkeypatch 掉
  `_guard_duplicate` 制造真撞库）未运行。
- 未覆盖/风险：两个并发上传都过了 `_guard_duplicate` 时，后一个的原件先落盘再删 ——
  磁盘上短暂出现过该文件，属可接受的窗口。

### F36 · 已修复且已验证

- 状态：已改且纯函数用例已跑。导出时「方向/金额/余额」不完整的那一行之后，
  前端/导出仍拿这一行的余额往下算，于是下一行被无端标红（真正无法校验的是那一行）。
- 实际变更：`backend/app/bankstatement/export.py:101-118`：
  方向不是 IN/OUT、或金额/余额为空时**断链**（`previous_balance = None`），
  并删掉了循环末尾那条无条件 `previous_balance = balance`（它把断链又接回去了）。
- 决策假设：断链规则与资金线 `fundline._chain_checks` 保持同一条口径（同一处逻辑，两处表现）。
- 回归：`backend/tests/test_bank_statement_audit_fixes.py:180`（断链后不标红）、
  `:202`（真的对不上仍标红）→ 两条均已跑通（第一条在旧实现下会失败）。

### F37 · 已修复且已验证（代码）＋ 已改待验证（DB 部分）

- 状态：已改。跨年对账原来直接把上传那年的科目 id 传给另一年度的账簿引擎，
  取到 0 并报一个假差额。
- 实际变更：`backend/app/bankstatement/service.py:3037`（去掉 `subject_id = statement.account_subject_id`）、
  `:3054-3068`：按科目编码把科目搬到对账单期间所在的那一年
  （复用既有的 `_remap_subjects`，与 `_account_entries` / `_voucher_covers` 同一把尺子）；
  该年度没有这个科目时返回「不可核对 + 原因」，不报假差额。
- 回归：DB 用例 `backend/tests/test_bank_statement_audit_fixes.py:441` 未运行。
- 未覆盖/风险：科目编码在期间所在年度被改过时，跨年搬运会找不到（返回「无法核对」，
  而不是假差额）—— 这是「宁可说不知道」的取舍。

### F38 · 已修复且已验证（代码）＋ 已改待验证（DB 部分）

- 状态：已改。某年度没有发生额时用户可以改科目编码，改完之后按新码查不到往年那行，
  旧对账单会从资金线整份消失。
- 实际变更：
  - `backend/app/bankstatement/fundline.py:202-206`：新增 `_parent_code`（取上级的编码）。
  - `backend/app/bankstatement/fundline.py:209-240`：`_account_aliases` 在「同编码」之外，
    再为编码没覆盖到的年度找「**同一上级编码 + 同名**」的科目行；
    同名多行时**不并**（认不出是哪一本账就宁可不猜）。
  - `backend/app/bankstatement/fundline.py:251-256`：`_load_scope` 的对账单过滤同时接受
    当前编码与历史编码（改过码的账户，旧对账单的快照列还是旧码）。
  - `backend/app/bankstatement/fundline.py:680-688`：`all_issues` 按别名集合去重，
    同一账户不会因为多年度别名被报两次。
- 决策假设：跨年度的身份以「编码」为主、「同名 + 同上级编码」为退路；
  退路命中多个候选时不做匹配（宁可漏报也不把两个账户的流水混成一条线）。
- 回归：DB 用例 `backend/tests/test_bank_statement_audit_fixes.py:499` 未运行。
- 未覆盖/风险：同名且同上级、跨年改码的账户仍会漏（材料里没有稳定的跨年账户标识）；
  若要在根上解决，需要科目侧提供稳定身份（见第四节）。

### F39 · 已改待验证（DB 用例已写，本阶段禁止连库，未运行）

- 状态：已改；**验证未完成**。重解析与删除原来都不加锁，与 `commit_vouchers` 的
  「先锁流水行、再改」不是同一把锁、同一顺序。
- 实际变更：
  - `backend/app/bankstatement/service.py:1077-1083`：`reparse_statement` 先
    `SELECT ... FOR UPDATE` 锁住整份对账单的流水行，**锁内**再读旧行、算 `keep`；
    解析放到锁之前（不占着锁做 IO）。
  - `backend/app/bankstatement/service.py:1134-1139`：`delete_statement` 在判断
    「有没有凭证」之前同样先锁住流水行。
  - 锁顺序统一为「流水行 → 计划/凭证」，与 `commit_vouchers` 一致。
- 决策假设：与 `commit_vouchers` 同序取锁，避免交叉死锁；
  重解析先解析后加锁（锁持有时间尽量短），代价是解析结果可能与锁内读到的旧行不同源 ——
  但重解析本来就是「用文件重新覆盖」，以文件为准。
- 回归：`backend/tests/test_bank_statement_concurrency.py` 两条**真双会话 PostgreSQL** 用例
  （会话 A `SELECT ... FOR UPDATE` 持锁不提交，会话 B 调 `reparse_statement` /
  `delete_statement`，断言 B 会等待、A 提交后 B 能看到 A 挂上的凭证 / 拒绝删除）。
  **这两条本次未运行**（阶段禁止连接数据库），因此 F39 的状态是「已改待验证」，
  验证结论留给最终收口阶段。SQLite 或纯 mock 不能替代这两条用例。
- 未覆盖/风险：锁只覆盖 `bank_statement_row`；若别的路径先锁对账单头再锁行，
  仍可能交叉（当前代码里没有这种路径）。另外本组未在生产上验证过该竞态。

### F68 · 已修复且已验证

- 状态：已改且纯函数用例已跑。金额键在几处各算各的：`"3984.0"` 与 `"3984.00"`
  会漏配（凭空多出「存疑凭证」）；流水侧与凭证侧的舍入口径不一致（HALF_UP vs HALF_EVEN）
  会让 0.005 这类金额对不上。
- 实际变更：
  - `backend/app/bankstatement/matching.py:248-268`：候选分桶的键改用
    `allocate.amount_key(...)`（与「已入账」那条路同一把尺子），流水侧同理。
  - `backend/app/bankstatement/suspicious.py:57-64`：`_amount_key` 直接转调
    `allocate.amount_key`（空值/非法值返回 `""`，不抛异常）。
  - `backend/app/bankstatement/suspicious.py:67-73`：方向口径统一到 `allocate.cash_direction`。
  - `backend/app/bankstatement/semantics.py:145-181`：`parse_amount` 改用
    `app.accounting.util.money`（HALF_UP；拒 NaN/Infinity/超限；解析不出来返回 `None`）。
- 决策假设：金额键与舍入都复用既有权威实现（`allocate.amount_key`、
  `app.accounting.util.money`），不再各写一份；红字（负数）保持负数，
  空金额保持 `None`（不变成 0）。
- 回归：`backend/tests/test_bank_statement_audit_fixes.py:145`（金额键复用权威实现、空金额不抛）、
  `:152`（流水金额与凭证入库同一舍入口径）→ 两条均已跑通（后者在旧实现下会失败）；
  既有 parser 用例 92 条全部仍通过（舍入口径改动没有打破既有解析行为）。
- 未覆盖/风险：`parse_amount` 改用 HALF_UP 后，极少数边界金额（正好 x.xx5）的解析结果
  与改动前可能差 1 分；既有 92 条 parser 用例没有覆盖到这类值。

### F78 · 已修复且已验证（代码）＋ 已改待验证（DB 部分）

- 状态：已改。制证失败原来把 `plan_status` 改成 `PENDING`（对方科目待确认），
  而这一行其实有科目、只是这次没生成成功；反结账后重试时它还会被 PENDING 排除掉，
  永远不再重试。
- 实际变更：`backend/app/bankstatement/service.py:2800-2818`：
  - 失败时**不改 `plan_status`**（保留失败前的状态），原因只追加到 `row.problems`
    （`制证失败：<原因>`）；
  - 成功时把上一次的「制证失败：…」从 `problems` 里去掉（否则界面会对着
    一张已经生成好的凭证说「制证失败」）。
- 决策假设：失败原因是**行上的诊断信息**，不是状态；状态只表达「有没有科目、能不能制」。
- 回归：DB 用例 `backend/tests/test_bank_statement_audit_fixes.py:471`（失败保留原状态、
  且仍能重试）未运行。
- 未覆盖/风险：行级的 `problems` **目前前端没有渲染**
  （`frontend/src/views/bank/FlowReconciliation.vue` 只用了制证结果里的 `failures` 条数），
  所以「失败原因」用户暂时只能在接口返回里看到 —— 需要前端组补一行文案，见第四节。

## 三、未覆盖与风险（汇总）

1. **13 条 DB 用例一条都没跑**（11 条在 `test_bank_statement_audit_fixes.py`，
   2 条在 `test_bank_statement_concurrency.py`）。本阶段禁止连库，不能算已通过。
   收口阶段必须在安全隔离后串行执行。
2. **F39 的并发结论只有代码推理，没有运行结论**：真双会话用例已写好但未跑，
   在它跑通之前，F39 只能算「已改待验证」。
3. **F38 的跨年身份是启发式**（「同名 + 同上级编码」），同名多行时不匹配 ——
   会漏报（少一条资金线），不会把两个账户混成一条线。
4. **F31 只在应用层拦**：DB 唯一约束建在 `account_subject_id` 上，跨年同账户仍可能落库
   （绕过 `upload_statement` 的直接写库路径不在本组范围）。
5. **F78 的失败原因前端看不到**（前端不在本组范围）。
6. **F68 的舍入口径改动**改了极端边界金额的解析结果（x.xx5），既有 parser 用例未覆盖这类值。
7. 本组未动公共 `Subject` 模型与 `api/subjects.py`，跨年账户身份只能靠现有列推导，
   没有引入新的稳定标识。

## 四、需要别的组 / 最终收口做的事

1. **最终收口阶段**：串行执行本组的 DB 用例（命令见第一节），特别是
   `tests/test_bank_statement_concurrency.py` 的两条真双会话用例 —— F39 的结论必须由它们给出。
2. **迁移 / 模型归口**（不在本组范围）：若要根治 F31，唯一约束需要改成
   `(book_id, account_subject_code, period_start, period_end)`
   （现定义见 `backend/app/models/bankstatement.py:117-121`、
   `backend/migrations/versions/0041_bank_statement.py:79`）。
3. **科目 / 会计组**：F38 要根治，需要科目侧提供稳定的跨年账户身份
   （例如改码时保留旧码映射，或在 `Subject` 上加稳定的账户标识）；
   本组只能按现有列做「同名 + 同上级编码」的兜底。
4. **前端组**：F78 的行级 `problems` 目前没有渲染位置
   （`frontend/src/views/bank/FlowReconciliation.vue`），需要补一行失败原因文案。
5. **API 契约**：本组未改任何公开请求/响应结构；`commit-vouchers` 的返回体
   （`created` / `failures`）与上传接口的错误语义未变，新增的只是重复上传时多了一句人话。
