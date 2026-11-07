# 凭证导入与插件业务 · 整改结果

- 组 key：`plugins`
- 工作区：`.claude/worktrees/sad-lalande-9a47f1`（基线 `34c4e69`），**未提交、未推送、未改分支**。
- 本组负责：F14、F15、F16、F20、F40、F41、F42、F43、F73、F74、F75、F76；
  另向 MCP 组（F47）提供**共享卡链异常的字段契约**（见 §4）。
- **本阶段禁跑数据库用例**：所有连库的回归用例都已写好并用 `pytest.mark.skip`
  明确标成「本阶段不跑数据库用例（待最终串行收口统一跑）」，留给最终串行收口时统一执行。
  纯函数/静态用例在本阶段已实跑，结果见 §3。

| 编号 | 严重度 | 状态 | 一句话 |
|---|---|---|---|
| F14 | P2 | 已改待验证 | 提交失败的逐张明细不再被丢（回执 + 批次消息都带「第几行、凭证号、原因」） |
| F15 | P2 | 已改待验证 | 「日期逐行重复、凭证号留空」的表不再被拆成 N 张单边凭证 |
| F16 | P2 | 已改待验证 | 导入后当场体检并提示「断号 / 混用凭证字」，不再等到结账才炸 |
| F20 | P3 | 已改待验证 | 提交时按「科目编码 + 年度」重解科目，暂存期间覆盖科目表不再整批作废 |
| F40 | P2 | 已改待验证 | `ctx.voucher_create` 不再调 API 层的 `create()`（原来必 500） |
| F41 | P2 | 已改待验证 | 插件建凭证不再采信 `voucher_no` / `insert_after`（日期序**刻意不查**，见 §2.5） |
| F42 | P3 | 已改待验证 | 民宿报销插件源码入库，用例从「跳过」改成「硬失败」 |
| F43 | P3 | 已改待验证 | 新增 `statement:delete` 能力；上传/重解析/删除都回收 `shared/` 原件 |
| F73 | P2 | 已改待验证 | 周期记账按**目标年度**解析科目，不再拿「当前在记的那一年」 |
| F74 | P2 | 已改待验证 | 结账钩子与定时任务不再吞掉失败（抛错 → HOOK_EXECUTION_FAILED / 调度 FAILED） |
| F75 | P2 | 已改待验证 | 单账套视图按该账套投影取金额与结论（不再取合计口径、分当元） |
| F76 | P2 | 已改待验证 | 执行台账按页读全 / 按月收窄，最近月份不再读不到 |
| F47 | P2 | 契约已给出（实现归 MCP 组） | 链异常带 `message` 与定位字段，条数保留全量 |

---

## 1. 缺陷与实际变更

### 1.1 F14 · 失败明细被整包丢弃

- **缺陷**：`backend/app/api/vouchers.py:752` 只把 `result["message"]`（一句
  「N 张凭证导入失败，已整体回滚」）回给客户端并写进 `import_batch.message`；
  `importer.commit` 攒好的 `result["failed"]`（行号 / 凭证号 / 人话原因）整包丢掉。
- **变更**：
  - `backend/app/accounting/importer.py:888` 新增 `_failed_line()`（把一条明细说成人话）；
  - `backend/app/accounting/importer.py:941` 失败分支的 `message` 带上前 5 条明细（超出加省略号）；
  - `backend/app/api/vouchers.py:752-756` 失败时 `HTTPException(400, {"message": ..., "failed": [...]})`。
- **接口契约变化**：失败回执的 `detail` 由**字符串**变成 **对象**
  `{"message": str, "failed": [{line, voucher_no, error}]}`。
  前端 `frontend/src/api/client.js:209` 取 `detail.message`（对象分支已支持），
  `frontend/src/views/voucher/VoucherImport.vue` 走全局提示，**无需改动**；
  成功路径的返回体不变（多一个 `warnings` 字段，见 F16）。

### 1.2 F15 · 「接上一张」的判据

- **缺陷**：`importer.py` 的 `same_as_current` 要求日期**与**凭证号同时重复，
  于是「日期列逐行重复、凭证号列留空交给系统自动编号」的表每一行都被拆成一张
  单边凭证，预览里每张都挂「借贷不平衡：借 X / 贷 0」——把排版问题说成了金额问题，
  `ok_count=0` 时「确认导入」按钮置灰，用户提交不了。
- **变更**：`backend/app/accounting/importer.py:401` 新增纯函数
  `_continues_voucher(current, row_date, row_no)`，判据两条：
  序时账（日期+凭证号都相同）、自动编号表（**当前这张没有凭证号**且日期相同）；
  调用点 `:602`。模块 docstring 与 `_looks_like_journal` 的 docstring 一并更正
  （原文断言「这种写法今天是可以正常导入的」，与实现相反）。
- **取舍**：同一天的两张自动编号凭证在行内容上分不开（表格里没有哪一列能分），
  这种表取更常见的「同一张凭证的多行」。被并成一张的那种表**本来也导不进去**
  （每张只有一行，必然借贷不平衡），所以没有损失一条本来能用的路径。

### 1.3 F16 · 导入的凭证号会把期间锁死

- **缺陷**：导入的凭证号原样入库，服务层只挡「号已存在」，**挡不住断号与凭证字混用**；
  `organize.check_period` 随后判「断号 N 个」「混用了多个凭证字」，
  `assert_tidy` 把该期判为 blocking —— 该期间既不能记账也不能结账，错误要到月底才炸。
- **变更**：`backend/app/accounting/importer.py:859` 新增 `_tidy_warnings()`，
  对**这次导入涉及的期间**跑一次 `organize.check_period`，把 blocking 项写进
  `result["message"]` 与 `result["warnings"]`（`:976`）。体检放在提交**之后** ——
  要看得见这一批写进去之后的样子。

### 1.4 F20 · 暂存与确认之间科目表一改就整批作废

- **缺陷**：`payload` 存的是科目 **id**，而科目表覆盖导入是「删旧建新」，id 全变；
  提交时按 id 找 → 「科目不存在或已停用」→ 整批回滚、0 张入库，且错误信息不可见。
- **变更**：`backend/app/accounting/importer.py:826` 新增 `_resolve_entries()`，
  提交时按 payload 里的 `subject_code` + **这一张凭证所属年度**重新解析科目；
  找不到才报错（说清「科目表被覆盖过或科目已停用，请重新上传该文件」）。
  科目缓存按年度复用（一次导入最多查两个年度）。

### 1.5 F40 / F41 · 插件建凭证这条路

- **F40 缺陷**：`public_api.py` 的 `voucher_create` 调 API 层的 `create()`，
  而它的 `request` / `response` 是**无默认值的必填位置参数** → `TypeError` → 500，
  这条对外宣告可用的能力 100% 不可用。
- **F41 缺陷**：`voucher_batch_create` 把 `voucher_no` / `insert_after` 原样透传，
  插件可以指定凭证字（「银0001」）与插入位；REST 新增与导入批次两条路都堵了，
  插件 SDK 这条没堵。
- **变更**：
  - `backend/app/plugins/public_api.py:339` 新增模块级 `_plugin_voucher(db, book, user, raw, label)`
    —— 插件建凭证的**唯一**实现：直接调 `app.accounting.vouchers.create_voucher`，
    `voucher_no=None` / `insert_after_id=None`（与 `plugins/imports.py:119` 同一口径），
    客户端传了这两个字段就 400 拒掉；
  - `:1024` `voucher_create` 改走该实现 + `_serialize`（不再调 API 层）；
  - `:1038` `voucher_batch_create` 逐张走同一实现，错误信息带「第 N 张」，
    服务层失败时补「整批已回滚」。
- **决策假设（日期序刻意不查）**：审计给的修复建议有两个（「补 `enforce_date_order`」
  或「按 imports.py 的口径校验后拒绝」），本组取后者：`enforce_date_order` 会把
  **合法的补记**挡掉 —— 周期记账插件给一个已有月份新增规则时，那张凭证天然早于本期
  已有凭证；同一月里两条规则（如房租 25 号、物业费 5 号）也会撞上。服务层 docstring
  对导入路径也是同一口径（「日期来自 Excel，是原始单据的日期，不该由这里拦下
  （整批导入会被卡死）」）。**若收口时要补这条**，需要同时把周期记账插件的执行顺序
  按凭证日期排序（属本组文件，但不在本轮发现清单内，故未动）。

### 1.6 F42 · 民宿报销插件源码不入库

- **缺陷**：`plugins/com.cwq.reimburse/` 被 `.gitignore` 的 `/plugins/*` 排除，
  `test_plugin_reimburse.py` 用 `pytest.mark.skipif` 整份跳过 ——
  干净 checkout（=CI）里 11 条用例全 skip、退出码 0，覆盖等于零而 CI 全绿。
- **变更**：
  - 源码入库：`plugins/com.cwq.reimburse/{plugin.json, backend/main.py,
    frontend/index.js, frontend/style.css, migrations/versions/0001_config.py}`
    （从开发机工作区原样复制；**未发现密钥/凭据/环境文件**，静态扫描 0 findings）；
  - `.gitignore:135` 加 `!/plugins/com.cwq.reimburse/`，并更正 `:113` 那段
    「仍在库外」的注释；
  - `backend/tests/test_plugin_reimburse.py:26-33` 改成与另两个插件一致的
    **模块级 `pytest.fail`**（源码不在就是仓库坏了，不许跳过）；
  - `backend/tests/test_plugin_sandbox.py:451` 把报销插件加进
    `TRACKED_PLUGIN_SOURCES`；`backend/tests/test_plugin_security_scan.py:173`
    把它从 `tracked=False` 改成 `True`（缺失即硬失败）。

### 1.7 F43 · 对账单原件只增不减

- **缺陷**：`statement:parse` 每次都往 `data/statements/shared/` 落一份原件；
  重解析再多留一份完整副本；删除对账单/删除整张卡都不删原件；全仓没有回收点。
- **变更（宿主侧）**：
  - `backend/app/plugins/public_api.py:709` 新增 `statement_delete(relative_path, *, book_id=None)`：
    **三道门** —— ① 权限位 `statement:delete` 才暴露；② 路径必须严格是
    `shared/<32 位小写 hex>.(xlsx|xls|html|csv|pdf|bin)`（账套目录里的宿主原件不归插件删）；
    ③ 必须点名一本当前用户能访问的账套（`get_my_book`）。只删磁盘原件，不碰业务表；
  - `backend/app/plugins/manifest.py:50` 权限白名单加 `statement:delete`；
  - `backend/app/plugins/ctx_surface.py:52` 序列化登记表加 `statement.delete: json`
    （覆盖性测试 `test_plugin_sdk_rules.py:80` 要求登记表不多不少地盖住每一个叶子方法）；
  - `backend/app/plugins/public_api.py:1338` 暴露面按权限挂 `statement.delete`。
- **变更（插件侧）**：`plugins/com.cwq.sharedcard/backend/main.py:3471` 新增
  `_delete_original(ctx, relative_path, book_id)`：只把**自己台账里记着的路径**原样交回去
  （不拼路径、不收外部输入），老宿主没有这条能力时保留文件（不静默删台账之外的东西），
  删除失败只记审计（`statement_original_cleanup_failed`）、不让已完成的行处理回滚。
  挂载点：`:1472`（上传后续步骤失败 → 收回刚落的原件）、`:1643`（重解析失败 → 收回新原件）、
  `:1647`（重解析成功 → 回收旧原件）、`:1678`（删对账单）、`:1271`（删整张卡）。
  `plugins/com.cwq.sharedcard/plugin.json:17` 声明 `statement:delete` 权限。

### 1.8 F73 · 周期记账按哪一年的科目表解析

- **缺陷**：`ctx.subject_read(book_id)` 不传年度 → 取的是「账套当前在记的那一年」。
  补记往年、或新年度还没有任何凭证时生成跨年首月，拿到的 id 属于别的年度，
  凭证会被宿主按目标期间年度挡下来 —— 那个月永远生成不了。
- **变更**：`plugins/com.cwq.periodic/backend/main.py:399` `_resolve_subjects(ctx, book_id, rules, year)`
  显式传年度；`:563` `_plan` 把目标年月传下去。

### 1.9 F74 · 钩子与定时任务把失败吞掉

- **缺陷**：`_execute` 把逐条失败放进返回值，但只有手动执行会显示它们；
  结账钩子与每日定时任务都当成功 —— 凭证没生成、页面无记录、调度记录还是 SUCCESS。
- **变更**（`plugins/com.cwq.periodic/backend/main.py`）：
  - `:845` `on_period_close`：`ctx.period_list(book_id)` 读出**已锁定**的月份并跳过
    （锁着的月份宿主必然拒绝，试了只会多一条没有出路的失败）；
    把 `_execute` 的 `failed` / `problems` 攒起来，**抛 `RuntimeError`** ——
    宿主对钩子异常的既定处理是记日志并写 `HOOK_EXECUTION_FAILED` 审计；
  - `:898` `monthly_posting`：同样把 `failed` / `problems` 攒进 `errors`，
    末尾统一抛出（调度记录落 FAILED 与原因，已记好的凭证不回滚）。

### 1.10 F75 · 单账套视图取的是合计口径

- **缺陷**（`plugins/com.cwq.sharedcard/backend/main.py:3691` `_ledger_line_view`）：
  只看一本账时，顶层四个金额（期初/借方/贷方/期末）**永远是 null** ——
  它们只在「全部成员账套都齐」时才填，而金额本来就写在每个期间的 `books` 里；
  另外 `book_balance` / `aggregate_balance` 用 `_money()` 当元处理**分**，金额放大 100 倍。
- **变更**：`wanted_book` 分支按该账套在 `item["books"]` 里的值投影取值
  （`money(book_item["opening_cents"|"debit_cents"|"credit_cents"|"closing_cents"])`），
  `complete` 取该账套的 `valid`，`coverage/expected` 固定为 1，
  `missing` / `unopened` 只报这一本；链异常按 `issue["book_id"]` 过滤，
  单账套摘要（`chain_ok` / `issue_count` / 期初 / 期末 / 借方 / 贷方 / `scope_opening`）
  在该账套口径上重算；余额一律走 `money()`（分 → 元）。
  顺带修掉一处同类错误：`scope_opening` 曾把**已经是分**的 `amount_cents` 再当元换算。

### 1.11 F76 · 执行台账只读得到最早 500 行

- **缺陷**：`ctx.data.read(..., limit=500)` 固定读最早一页。规则一多、月份一长
  （200 条规则约 3 个月就过 500 行），最近月份就读不到 —— 页面缺最近的「执行记录」、
  `undo_run` 说记录不存在、`_plan` 看不到「本月已记账」，该月于是又被判成可生成并撞唯一约束。
- **变更**（`plugins/com.cwq.periodic/backend/main.py`）：
  - `:505` 新增 `_read_runs(ctx, book_id, *, where=None, order_by="id")` 按页读全；
  - `:524` `_runs_of(..., year=, month=)` 目标月份明确时把年月放进 `where`（直接收窄到那一期）；
  - `:752` `list_rules` 改读**最近 500 行**（`order_by="id desc"`）；
  - `:792` `delete_rule` 按 `rule_id` 过滤读全；`:827` `undo_run` 按主键精确读；
  - `_missing_months` 改用 `_read_runs` 读全。

---

## 2. 未在本组文件内、但需要收口时一并处理的

| 位置 | 需要做什么 | 为什么不在本组改 |
|---|---|---|
| `README.md:400`、`ARCHITECTURE.md:7767` | 民宿报销那两行的「否（只在开发机工作区）/ 仍跳过」要改成「已入库」 | 文档不在本组所有权清单内 |
| `.github/workflows/ci.yml:621` | `git ls-files plugins/com.cwq.periodic plugins/com.cwq.sharedcard` 可加 `plugins/com.cwq.reimburse` | ci.yml 是禁改文件 |
| `backend/app/plugins/__init__.py` | 若要把 `statement:delete` 标成 **SDK 1.6.0** 的新能力，需升 `API_VERSION` 并同步前端文档页（`frontend/src/views/docs/DocsView.vue:6` 写着「SDK 1.5.0」） | 前端与 SDK 版本表不在本组清单内；本次按「新增可选能力、老宿主优雅降级」处理，未升版本 |
| 发布顺序 | 共享卡插件现在声明了 `statement:delete`：**比本次更早的宿主装这个插件会被权限白名单挡下**（「插件的权限或 hook 不在白名单中」）。按本仓既定纪律**先更宿主、再装插件**即可 | 本组不掌握发布节奏 |
| `backend/app/mcp/tools/detail.py` | F47 的适配（见 §4） | MCP 组所有权 |
| `backend/app/plugins/imports.py:119` | 导入批次那条路本来就拒 `voucher_no`/`insert_after`，本组**没有动它** | 不在本组清单内 |

---

## 3. 测试命令与真实结果

### 3.1 本阶段实跑（纯函数 / 静态，**不连数据库**）

本仓库的 `backend/tests/conftest.py` 有一个 session 级 autouse 夹具会
`CREATE DATABASE` + 跑迁移 + 收尾 `DROP SCHEMA`。本阶段禁跑连库用例与
建/清测试库，所以**没有在 `backend/tests/` 下直接跑 pytest**，
而是把纯函数用例复制到仓库外的临时目录（`/tmp/cwq_repo/backend/tests/`，
`plugins/` 软链到工作区），在那里跑 —— 那里**没有 conftest**，因此不会建库：

```bash
cd /tmp/cwq_repo/backend/tests && \
PYTHONPATH="<worktree>/backend:/tmp/cwq_repo/backend" \
APP_ENV=test DATABASE_URL="postgresql+psycopg://cwq:cwq@localhost:15432/cwq_test" \
JWT_SECRET=test-secret \
/Volumes/KIOXIA/home/Documents/ChatGPT/财务记账系统/backend/.venv/bin/python \
  -m pytest -q --tb=short -p no:cacheprovider . -k "not real_plugin"
```

→ **50 passed / 6 skipped / 2 deselected**（6 个 skip 全是本轮显式标注「未运行」的连库用例；
2 个 deselected 是民宿报销那两条连库端到端用例）。

分文件：

| 文件 | 结果 |
|---|---|
| `backend/tests/test_voucher_import_findings.py`（新） | **10 passed / 3 skipped** |
| `backend/tests/test_plugin_voucher_api.py`（新） | **6 passed / 2 skipped** |
| `backend/tests/test_plugin_statement_delete.py`（新） | **8 passed / 1 skipped** |
| `backend/tests/test_plugin_periodic_findings.py`（新） | **7 passed** |
| `backend/tests/test_plugin_sharedcard_findings.py`（新） | **10 passed** |
| `backend/tests/test_plugin_reimburse.py`（改） | **9 passed**（2 条连库端到端 deselected） |

另有两条**非 pytest** 的静态/功能检查（都在仓库外用 `python -` 跑的）：

```bash
# 民宿报销插件的静态扫描（app.plugins.security.scan_file）
→ scanned files: 2 / with findings: 0
```

### 3.2 新增用例覆盖的触发点

| 用例 | 覆盖的原始触发 |
|---|---|
| `test_voucher_import_findings.py::test_日期逐行重复且凭证号留空_算接上一张` | F15 旧实现要求凭证号也重复 → 这条在旧实现下**失败** |
| `test_voucher_import_findings.py::test_提交时按编码重新解析科目_不认暂存时的旧id` | F20 旧实现直接用 payload 里的 subject_id → 这条在旧实现下**失败** |
| `test_voucher_import_findings.py::test_失败明细带上行号凭证号与原因` | F14 旧实现没有失败明细 |
| `test_plugin_voucher_api.py::test_插件面不再调API层的create` | F40 旧实现有 `from app.api.vouchers import create` → 这条在旧实现下**失败** |
| `test_plugin_voucher_api.py::test_不许指定凭证号` / `test_不许指定插入位置` | F41 旧实现原样透传 → 这条在旧实现下**失败** |
| `test_plugin_statement_delete.py::test_只认shared下的uuid文件` | F43 新能力不许任意路径删除 |
| `test_plugin_periodic_findings.py::test_科目按目标年度解析而不是当前年度` | F73 旧实现不传年度 → 这条在旧实现下**失败** |
| `test_plugin_periodic_findings.py::test_台账超过500行_按页读全` | F76 旧实现只读一页 → 这条在旧实现下**失败** |
| `test_plugin_periodic_findings.py::test_结账钩子失败_抛出而不是静默` | F74 旧实现不抛 → 这条在旧实现下**失败** |
| `test_plugin_sharedcard_findings.py::test_单账套视图的金额取这一本账的` | F75 旧实现取顶层 null → 这条在旧实现下**失败** |
| `test_plugin_sharedcard_findings.py::test_单账套视图的余额是元不是分` | F75 旧实现把分当元 → 放大 100 倍 → 这条在旧实现下**失败** |
| `test_plugin_sharedcard_findings.py::test_链异常带人话与定位字段` | F47 旧实现没有 `message`/`tx_date`/`month`/`book_id` |

### 3.3 已写好、**本阶段未运行**的连库回归用例（留给最终串行收口）

全部用 `@pytest.mark.skip(reason="本阶段不跑数据库用例（待最终串行收口统一跑）")` 显式标注：

| 用例 | 验什么 |
|---|---|
| `test_voucher_import_findings.py::test_提交失败时回执带逐张明细` | F14：400 的 `detail.failed` 有行号与原因，`import_batch.message` 里也有 |
| `test_voucher_import_findings.py::test_导入的凭证字与已有凭证混用_当场提示` | F16：提交成功但 `message` 里出现「混用」/「断号」 |
| `test_voucher_import_findings.py::test_暂存期间科目表被覆盖_提交仍按编码找到科目` | F20：删旧科目、按同编码重建（id 全变）后提交仍成功 |
| `test_plugin_voucher_api.py::test_插件建一张真凭证` | F40：`ctx.voucher_create` 走网关真的建出一张凭证 |
| `test_plugin_voucher_api.py::test_插件批量建凭证不许带凭证号` | F41：批量带 `voucher_no` → 400 |
| `test_plugin_statement_delete.py::test_插件通过网关删掉自己落下的原件` | F43：能力挂在插件面上，删掉 `shared/` 原件 |
| `test_plugin_reimburse.py::test_real_plugin_*`（原有 2 条） | F42：真实插件装进宿主走 HTTP（原来在 CI 里是 skip） |

### 3.4 没跑的检查

- **没有跑全量 pytest**（本阶段禁跑连库用例与建/清测试库）；也**没有跑**
  `test_plugin_sharedcard.py` / `test_plugin_periodic.py` / `test_plugin_public_api.py`
  这些既有连库文件 —— 它们在本组改动后是否仍全绿，收口时必须重跑。
- **没有跑前端测试**：本组没有改前端文件。
- **没有验证** CI 那道「插件源码已入库，且构建产物没有漂移」闸门在加上报销插件后是否仍成立
  （`ci.yml` 是禁改文件，收口时需人工确认 `git ls-files plugins/` 三份都在）。

---

## 4. F47 · 给 MCP 组的链异常字段契约

共享卡插件回传的资金线链异常（`GET /cards/{id}/fund-line` 的 `chain.issues`）
现在**每条都带**下面这些字段（MCP 侧按此适配即可）：

| 字段 | 类型 | 说明 |
|---|---|---|
| `kind` | str | **原样保留**插件给的异常类型（`balance_gap` / `incomplete_bank_fields` / `ambiguous_order` / `identity_conflict` …） |
| `message` | str | **中文人话**，可直接展示；模板见 `plugins/com.cwq.sharedcard/backend/main.py:3546`（`CHAIN_ISSUE_MESSAGES`），认不出的类型给「资金线存在一处未识别的异常（kind）」 |
| `transaction` | str \| null | 交易 id（`tx-N`）；**能定位时给出**，定位不到就是 `null`（不猜） |
| `tx_date` | str | 该交易的银行日期 `YYYY-MM-DD`；取不到就是空串 |
| `month` | str | `tx_date` 的前 7 位 `YYYY-MM`；取不到就是空串 |
| `book_id` | int \| null | 该交易归属的账套；取不到就是 `null` |
| 其余原始字段 | — | `previous_balance` / `next_before_balance` / `difference` / `rows` / `transactions` … **一个都不丢** |

条数：`chain.issue_count` 是**全量条数**（不是 `issues` 数组的长度），
`issues` 数组仍只回前 50 条 —— MCP 侧现有的
`issue_total = int(chain.get("issue_count") or len(chain_issues))` 口径是对的，别改。

MCP 侧适配要点（`backend/app/mcp/tools/detail.py`，**MCP 组所有权，本组未改**）：

1. `_shared_issue_message()` 已经**优先**用 `issue["message"]` —— 插件给了 message 就不用再拼；
2. `_shared_issue_view()` 的 `tx_date` 取 `row.tx_date or issue.tx_date` ——
   插件现在直接给了 `tx_date`，交易不在当前页时也能定位；
3. `kind` 仍走 `fundline._CHAIN_BREAK_KINDS` / `_UNVERIFIABLE_KINDS` 两份权威集合，
   **不要另建一份清单**（插件回传的是小写，MCP 侧 `upper()` 一次）；
4. 若要在 `FundLineIssue` 里露出 `month` / `book_id`，需要给
   `backend/app/mcp/schemas.py:696` 加字段并同步 `detail.py` 的映射 ——
   这两处属于 MCP 组，本组只提供契约。

---

## 5. 未覆盖与风险

- **F41 的日期序没堵**（见 §1.5 的决策假设）：插件仍可造出「号序与日期不同向」的凭证，
  那种期间在月底「整理凭证」之前不能记账/结账。补这条要连带改周期记账插件的执行顺序。
- **F16 的体检是提示不是拦截**：导入本身仍然成功（审计的建议就是「明确提示」而不是拒绝），
  用户看到提示后要么改号、要么跑「整理凭证」。
- **F43 的回收依赖插件台账里的 `file_path`**：历史数据里若有 `file_path` 为空或不是
  `shared/` 开头的行（老版本落下的），那些原件**不会被回收** —— 本次没有做一次性清理任务
  （审计的「宿主侧按账套/插件归属回收 shared/ 孤儿原件」那半条未做：它要扫描全库，
  属于需要单独设计的运维任务，不在最小完整修复内）。
- **F42 的源码是开发机工作区的原样副本**：没有逐字比对「开发机上是否还有更新的未入库版本」，
  收口时若开发机还有改动，需要再同步一次。签名私钥仍不在仓库里 —— 仓库这份源码**不能**
  替代签名构件去发布。
- 所有连库回归都**未运行**：本组改动（F14 的回执形状、F16 的体检、F20 的重解科目、
  F40/F41 的建凭证路径、F43 的原件回收）都还没有在真实数据库上跑过一遍，
  **收口时必须先跑完 §3.3 那批**，再跑既有连库文件（`test_plugin_sharedcard.py`、
  `test_plugin_periodic.py`、`test_plugin_public_api.py`、`test_vouchers.py`、
  `test_import_limits.py`）。
