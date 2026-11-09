# 发布流水

**这份文件是什么**：每次发布到生产机之后，在这里留一条记录。

**为什么要有它**：2026-11-01 起，产物**在本地出**、GitHub 只做备份存档
（见 ARCHITECTURE §11.19.5）。发布可能完全在本地完成，**这份流水就是唯一
的发布记录** —— 哪一版上了生产、跑了哪些闸门、哪些没跑、留下了什么问题。

**每条记录至少写清三件事**：上了什么（版本 + commit）、跑了哪些闸门（**没跑的
也要写**）、留下了什么已知问题。**没跑的闸门不写，就等于默认它过了** ——
这是这类流水最常见的失真方式。

---

## 2026-11-09 · `97eedf52816f` → 生产机 43.138.178.174（流水对账加载遮罩撤不掉）

**版本**：`97eedf52816f716859937bbb5ca99d9a0dd576f1`（分支 `master`）
**产物**：本地门禁构建，`dist-artifacts/release-97eedf52816f/`；三个归档双端 SHA256 通过，manifest 与完整提交一致。
**发布结果**：第一次启动**失败**（退出码 1，投放前预置的空 `preflight-backup` 目录让脚本首行 `mkdir -m 700` 报「File exists」，脚本在第一行就退出，**未触碰任何服务与数据**）；清掉那个空目录后第二次启动成功，退出码 0，7/7 步；2026-11-09 12:36:58（北京时间）发布完成，日志 `/root/deploy-97eedf52816f.log`。
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261109-123637/`；迁移前 SQL 备份 52,962,156 字节，完整结束标记通过。发布前另留预备份 `/root/cwq-release-97eedf52816f/preflight-backup/database.sql` 52,963,942 字节，SHA256 `27495c687947224ca1b3819f69953baecda71decfe1cfeed7548ef70ca07a04e`。
**schema**：`0051_period_data_version (head)`，本次无迁移，版本未变。
**本次提交**：`97eedf5` 流水对账加载遮罩绑顶层 ref。

### 改了什么

- 用户报「点『查看流水』一直加载」，服务器侧无异常：全部 bank-statements 请求 200、<1 秒、无 5xx、无慢请求、无库锁。问题在前端。
- 根因：`FlowReconciliation.vue` 用 `const rowsLoad = useLatestLoad('bank/rows')`，模板绑 `:loading="rowsLoad.loading"` / `v-loading="rowsLoad.loading"`。**Vue 在模板里只解包顶层绑定的 ref**，嵌在普通对象里的 Ref 不解包 —— 传进 `v-loading` 的是那个 Ref 对象，**永远为真**：表格的加载遮罩撤不掉、「刷新流水」按钮永远转圈（还是 disabled，点不动）。数据其实早就到了。
- 回归由 2026-11-08 的 `95b5df0`（审查整改）引入：那一轮把顶层 ref `loadingRows = ref(false)` 换成了 `rowsLoad.loading`，顺手把这个破口带上了线，昨天已上线。**不是今天这次部署造成的。**
- 修复：新增顶层 ref `const loadingRows = rowsLoad.loading`，模板两处改绑并留原因注释；全站其余页面本来就是解构用的（`const { loading, run, isStale } = useLatestLoad(...)`），这一页是全站独一份的写法。
- 新增回归测试（`frontend/tests/flow_reconciliation.test.mjs`）：断言模板里不得再出现 `xxxLoad.loading` 这类嵌在对象里的 Ref 绑定。
- 纯前端改动；后端代码未动，无数据库迁移，无插件版本变化，生产 `.env` 未动。

### 闸门与产物

| 闸门 | 结果 |
| --- | --- |
| 后端全量 | ✅ 本会话全量 exit 0，无 FAILED/ERROR，未用 `-k`/`-m` 收窄；此后无后端文件改动 |
| 前端测试 | ✅ 329 passed / 0 failed |
| 前端 check / build | ✅ Vite 构建通过，160 文件 Brotli 预压缩 |
| 文档三闸 | ✅ 重建后逐字未变；目录全部命中，段号契约成立 |
| 部署脚本沙箱 | ✅ 242 passed / 0 failed |
| 洁净性与双端SHA256 | ✅ 后端402 / 前端329 / 部署34个归档成员；无AppleDouble、`.DS_Store`、编译缓存 |
| 生产预检 | ✅ 目标机授权标记、运行依赖、42G空间通过 |
| 云端CI / Docker / 插件授权浏览器演练 | 本次未跑，按现行本地门禁流程发布；CI 仍是独立复核，不是发布闸门（ARCHITECTURE §11.19.5） |

### 生产验收

- API `active/running`、`NRestarts=0`、`ExecMainStartTimestamp=12:36:48`；内网与公网 `/api/health`、`/api/ready` 均 ok。
- 公网 `runtime-config.js` 版本为 `97eedf52816f`；后端 378 个文件、前端 324 个文件逐文件字节匹配产物。唯一不同的是 `dist/runtime-config.js`（325 号），它是**部署时按版本与 API 基址重新渲染**的配置（`emit_frontend_runtime.py`），与上一版发布同因，不要求与产物里的构建期模板逐字相同。
- 数据保全：39 行基线（37 项表内容摘要及 2 项金额/平衡检查）发布前后逐项完全一致；84 个业务附件的 SHA256 清单发布前后完全一致。
- schema 仍为 `0051_period_data_version`，`period_data_version` 表在；tick、watchdog、backup 三个 timer 均 active；回退辅助脚本 `deploy/scripts/db_schema_reset.py` 可读。
- 浏览器实测：刷新生产页 → 「查看流水」→ **加载遮罩消失**（全页 0 个遮罩）、流水明细 12 行正常显示、「刷新流水」按钮 `disabled=false` 且无 `is-loading`，再点一次刷新仍正常 —— 这三样在修复前分别是「遮罩不撤」「按钮转圈且点不动」「刷新后照旧卡住」。

### 边界与已知问题

- 首次启动失败是**投放脚本自己的疏漏**，不是产品问题：上传产物时顺手预建了空的 `preflight-backup` 目录，而 `run-deploy.sh` 首行用的是 `mkdir -m 700`（不接受已存在）。脚本在第一行就退出，服务、数据库、定时器全程未动。已 `rmdir` 那个空目录后重跑成功。**下次投放不要再预建这个目录**，或把脚本改成 `mkdir -p -m 700`。
- `verify.sh` 的「产物逐文件字节校验」把 `runtime-config.js` 也算进去，而它必然与产物不同（部署时重新渲染），**在该断言处会报错退出**（上一版发布同样如此）。本次改为逐文件比对并单独列出差异，确认只有这一个文件，其余全部字节一致。`verify.sh` 属本地证据脚本（`dist-artifacts/` 下，不在版本库里），未随本次改动。
- 未做恢复演练、未做并发/压力试验、未在生产写凭证；未以只读冒烟替代这些验证。
- 同类写法（全站独一份的 `xxxLoad.loading`）本次只在流水对账这一页确认；其余页面均为解构用法，未逐页复查。

---

## 2026-11-09 · `8dd061ea9b8e` → 生产机 43.138.178.174（报表 Excel 导出统一版式与文件名）

**版本**：`8dd061ea9b8e550c8440c9f0b90fd96457db4e78`（分支 `master`）
**产物**：本地门禁构建，`dist-artifacts/release-8dd061ea9b8e/`；三个归档双端 SHA256 通过，manifest 与完整提交一致。
**发布结果**：第一次启动成功，退出码 0，7/7 步；2026-11-09 11:34:57（北京时间）发布完成，日志 `/root/deploy-8dd061ea9b8e.log`。
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261109-113438/`；迁移前 SQL 备份 52,723,419 字节，完整结束标记通过。发布前另留预备份 `/root/cwq-release-8dd061ea9b8e/preflight-backup/database.sql` 52,725,205 字节，SHA256 `93b896f96a4599d99addb237722a37033add42e0d87dd5695bc3ea26f52605e0`。
**schema**：`0051_period_data_version (head)`，本次无迁移，版本未变。
**本次两笔提交**：`fb2311e` 补记上一轮发布流水；`8dd061e` 报表 Excel 导出版式与文件名。

### 改了什么

- 报表 Excel 导出（用户 2026-11-09 批注，资产负债表与利润表同一要求）：文件名加**企业名**前缀（`企业名_报表名_期间.xlsx`）。
- 第一行标题改为宋体 22pt 加粗、行高 30；除第一行外每行行高 20、字号 12。表体原先落回 openpyxl 默认的 Calibri 11pt、行高随内容。
- 表尾不再输出「口径说明」段。口径提示（本期结转、模板缺科目）仍在页面告警条与打印预览里，只是导出的 Excel 不再带这段文字。
- 改动在 `app.printing.excel.report_excel` 与 `app/api/printing.py::export_report` 两处；所有报表模板共用这一条导出通道，自定义报表一并生效。
- 生产 `.env` 未动，无数据库迁移，无插件版本变化。

### 闸门与产物

| 闸门 | 结果 |
| --- | --- |
| 后端全量 | ✅ 本会话全量 exit 0，无 FAILED/ERROR，未用 `-k`/`-m` 收窄 |
| 前端测试 | ✅ 329 passed / 0 failed |
| 前端 check / build | ✅ Vite 构建通过，159 文件 Brotli 预压缩 |
| 文档三闸 | ✅ 重建后逐字未变；目录全部命中，段号契约成立 |
| 部署脚本沙箱 | ✅ 242 passed / 0 failed |
| 洁净性与双端SHA256 | ✅ 后端402 / 前端328 / 部署34个归档成员；无AppleDouble、`.DS_Store`、编译缓存 |
| 生产预检 | ✅ 目标机授权标记、运行依赖、42G空间通过 |
| 云端CI / Docker / 插件授权浏览器演练 | 本次未跑，按现行本地门禁流程发布；CI 仍是独立复核，不是发布闸门（ARCHITECTURE §11.19.5） |

### 生产验收

- API `active/running`、`NRestarts=0`、`ExecMainStartTimestamp=11:34:49`；内网与公网 `/api/health`、`/api/ready` 均 ok。
- 公网 `runtime-config.js` 版本为 `8dd061ea9b8e`；后端 378 个文件、前端 323 个文件逐文件字节匹配产物。`runtime-config.js` 是部署时正常渲染的配置，单独核验版本及同源 API/静态资源路径，不要求与产物模板逐字相同。
- 数据保全：39 行基线（37 项表内容摘要及 2 项金额/平衡检查）发布前后逐项完全一致；63 个业务附件的 SHA256 清单发布前后完全一致。18 个账套、20310 张凭证、109346 条分录，借贷各 906975358.92 元，不平衡凭证 0 张。
- schema 仍为 `0051_period_data_version`，`period_data_version` 表在；tick、watchdog、backup 三个 timer 均 active；回退辅助脚本 `deploy/scripts/db_schema_reset.py` 可读。
- 浏览器实测导出：资产负债表文件名为「泉州星悦荟商业管理有限公司_资产负债表_2026-01.xlsx」，标题 22pt/行高 30，其余行行高 20、字号 12，表尾无口径说明；切到利润表导出「…_利润表_2026-01.xlsx」，同样符合。资产总计与负债和所有者权益总计仍相等（1,278,240.10）。

### 边界与已知问题

- 导出的 Excel 不再带口径说明：交出去的文件里不再解释「本期金额已排除结转凭证」「模板引用了不存在的科目」，页面与打印预览仍保留。
- 未做恢复演练、未做并发/压力试验、未在生产写凭证；未以只读冒烟替代这些验证。打印预览（HTML）版式未随本次调整。

---

## 2026-11-09 · `d1be26cc7d00` → 生产机 43.138.178.174（期间分片缓存与连接预算整改）

**版本**：`d1be26cc7d0090247445f9542da6b63fbf40f75c`（分支 `master`）
**产物**：本地门禁构建，`dist-artifacts/release-d1be26cc7d00/`；三个归档双端 SHA256 通过，manifest 与完整提交一致。
**发布结果**：第二次启动成功，退出码 0，7/7 步；2026-11-09 07:57:33（北京时间）发布完成，日志 `/root/deploy-d1be26cc7d00-v2.log`。
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261109-075708/`；迁移前 SQL 备份 52,716,515 字节，完整结束标记通过，SHA256 `8d532ae7a3fc4a036fab492d0390e5e1eef79162a005daf31135ea6ca628b7f8`。
**schema**：`0050_book_archive` → `0051_period_data_version (head)`；新增独立期间计数表和 `book.openings_version`，12 个期间/期初语句级触发器已核对。

### 改了什么

- 发生额缓存按会计期间分片；余额继续逐期滚动。计数独立于 `period` 行，避免共享锁升级死锁；跨期版本漂移时整批取数。
- 去除前端写后对历史查询的无用重放；保留失效标记、在途版本隔离与实际读时回源。
- 生产 `.env` 定点调整：`DB_POOL_MAX_OVERFLOW=10→5`、`DB_POOL_TIMEOUT=30→5`、`LEDGER_CACHE_MOVES_MAXSIZE=4→64`。与配置备份逐字核对，除三项外完全相同。
- 有效连接预算为双 worker ×（5+5）=20，另预留4条，共24 ≤ PG普通角色可用27；未修改PG配置。socket上限保持32。
- 池超时映射503、调度单轮并发上限4、500ms慢请求留痕随本版本启用。

### 闸门与产物

| 闸门 | 结果 |
| --- | --- |
| 后端全量 | ✅ 复用本会话最新全量结果 exit 0；无 FAILED/ERROR，不为统计数量重跑 |
| 前端测试 | ✅ 329 passed / 0 failed |
| 前端 check / build | ✅ 241文件语法自检，Vite构建及159文件Brotli预压缩通过 |
| 文档三闸 | ✅ 目录450标题、44条目录；断链0，章节引用契约通过；无源码diff |
| 部署脚本沙箱 | ✅ 242 passed / 0 failed |
| 洁净性与双端SHA256 | ✅ 后端402 / 前端328 / 部署34个归档成员；无AppleDouble、环境配置、运行数据 |
| 生产预检 | ✅ 目标机授权标记、运行依赖、42G空间通过 |
| 云端CI / Docker / 插件授权浏览器演练 | 本次未跑，按现行本地门禁流程发布；无插件版本变化 |

本地Node为24.22.1，CI声明Node22；本次部署使用通过本地门禁的实际产物，不宣称两种环境构建字节相同。

### 生产验收

- API `active/running`、`NRestarts=0`；内网与公网 `/api/health`、`/api/ready` 均ok。
- 公网及源站运行时版本为 `d1be26cc7d00`；378个后端文件、323个前端静态文件逐文件字节匹配产物。`runtime-config.js` 是部署时正常渲染的配置，单独核验版本及同源API/静态资源路径，不要求与产物模板逐字相同。
- 数据保全：39行基线（37项表内容摘要及2项金额/平衡检查）逐项完全一致；18个账套、20310张凭证、109346条分录，借贷各906975358.92元，不平衡凭证0张。
- 63个银行流水/发票业务附件的SHA256清单发布前后完全一致。
- 浏览器强制重载后，科目余额表可读；福建省泉州紫欣工贸有限公司2026-09包含未记账口径显示借贷各656944.95元，与只读SQL逐分一致；民宿调账2026-01的现金余额103017.23元与发布前界面一致。
- 浏览器所见API请求均为GET（200），无业务写请求，控制台无错误。
- tick、watchdog、backup三个timer均恢复active/enabled；回退辅助脚本 `deploy/scripts/db_schema_reset.py` 可读。

### 发布中止记录及边界

第一次启动在准备阶段退出1：预备份的 `--keep 1` 清理了同目录核验文件 `baseline.sql`，随后读基线报 `No such file or directory`。当时schema仍为0050，未更新环境参数或切换代码，旧API被看门狗拉起。后续把预备份移入专用目录、核验文件改为 `baseline.readonly`，短暂停服期间临时停止tick/watchdog并在成功后恢复，再执行未修改的产物部署脚本。第一次日志保留于 `/root/deploy-d1be26cc7d00.log`，第二次日志及配置备份另行保留。

未在生产写凭证测试缓存失效，未做多人并发/压力试验，未执行恢复演练；不以只读冒烟替代这些验证。此前07:33–08:58整体卡死的线程阻塞原因仍未定位；本次不宣称消除一切卡顿或故障。

---

## 2026-11-08 · `2cd6ad14b6a3` → 生产机 43.138.178.174（金额格首次点击落元/角）

**版本**：`2cd6ad14b6a35a0db32e30f2c3027b147ba55c4b`（分支 `master`）
**组成**：凭证金额格交互修复 `2cd6ad1`；无插件版本变化
**产物**：本地构建，`dist-artifacts/release-2cd6ad14b6a3/`；三个归档本地与生产机 SHA256 均通过，manifest 对应上述完整提交
**发布结果**：成功，退出码 0，7/7 步；日志 `/root/deploy-2cd6ad14b6a3.log`
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261108-191852`（旧后端/前端、迁移前数据库备份）
**schema**：`0050_book_archive (head)`，本次无新增迁移

### 改了什么

- **首次从格外交接进金额格时，鼠标点击不再按 x 定位，统一把光标放到元与角之间**（用户 2026-11-08 批注）。空格子第一个数字仍落元位；已有金额时可直接从角分开始录。
- **已经聚焦后的再次点击保留原行为**：仍按点击位置落到对应数位，拖选/双击选词也不被覆盖。键盘 Tab/↑↓ 的既有落点不变。
- 测试补了“首次点击分支必须先于 x 映射执行”的源码级回归断言。

### 闸门

| 闸门 | 结果 |
| --- | --- |
| 前端 `node --test` | ✅ 329 passed / 0 failed |
| 前端 `npm run check` / `npm run build` | ✅ 语法自检 241 个文件；生产构建通过 |
| 部署沙箱 | ✅ 242 passed / 0 failed |
| 产物洁净性 / SHA256 | ✅ 后端 401 / 前端 329 / 部署 34 个成员；本地与生产机校验通过 |
| 生产预检 `--check-only` | ✅ 目标机授权标记、依赖就绪、磁盘 42G |
| 云端 CI | 未等待终态；按本地门禁发布 |

### 生产验证

- 服务 active；`/api/health`、`/api/ready` 均 ok；`runtime-config.js` 的 `version=2cd6ad14b6a3`，与产物一致；插件 worker 屏障通过。
- 本地真实 Chromium：金额 `1234.56` 首次点最左侧/最右侧都落元/角之间；同一格再次点最左侧按点击位置落到开头；拖选保留。
- 生产登录态：空白金额格从最左侧点入，光标落在元/角之间（界面复核）。
- 发布动作只切代码与前端产物、重启服务；没有写业务数据，数据库迁移前备份已保留。

### 验收边界

- 生产登录态只复核了空白金额格；非空金额的首次点击落点由本地真实浏览器验证，生产与本地跑的是同一份产物（版本哈希一致）。
- 金额格始终允许聚焦后再次点击定位；本次改的只是“未聚焦 → 首次点入”这一下。

---

## 2026-11-08 · `cb43130faf5a` → 生产机 43.138.178.174（账面明细账按时间排 + 整卡余额，插件 2.7.0）

**版本**：`cb43130faf5abc2648606c8f2cd7904c682f1210`（分支 `master`）
**组成**：共享卡账面明细账导出改造 `cb43130`；同批上线插件 `com.cwq.sharedcard` **2.7.0**
**产物**：本地构建，`dist-artifacts/release-cb43130faf5a/`；三个归档本地与生产机 SHA256 均通过，manifest 对应上述完整提交
**发布结果**：成功，退出码 0，7/7 步；日志 `/root/deploy-cb43130faf5a.log`
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261108-174545`（旧后端/前端、迁移前数据库备份）；插件旧包 `/tmp/com.cwq.sharedcard-2.6.0.cwp` 保留
**schema**：`0050_book_archive (head)`，本次无新增迁移；插件迁移 head `0004_owner`

### 改了什么

- **排序改为时间优先**：导出的账面明细账按凭证日期排，同一天再按用户账套列表的次序；原来账套优先。
- **新增「方向」「余额」两列（H / I）**：余额是**整张卡**的滚动余额 —— 各成员账套登记科目期初合计加此前每笔借贷，不是某一本账上科目的余额。账套从较晚期间才启用时，它的期初只从启用月那行起计入，不提前抬高上月余额。
- **取不全就留空**：任一成员账套期间缺、期初缺或读取失败，整列余额留空并在说明里写清原因，不拿缺一本账的数充数。
- 导出弹窗文案、`docs/sharedcard-redesign.md` 与插件版本 2.7.0 同步；后端其余代码与 `5f23607` 相同。

### 闸门

| 闸门 | 结果 |
| --- | --- |
| 后端共享卡导出用例 | ✅ 6 passed（含新增：时间排序 + 整卡余额、后启用账套期初不提前算） |
| 后端全量 `pytest`（`PLUGIN_ENABLED=false`） | ✅ 退出码 0，进度到 100%，无 FAILED / ERROR（本机 pytest 仍不打印收尾计数行） |
| 前端 `node --test` / `check_syntax` / `pnpm run build` | ✅ 测试退出码 0；语法自检 241 个文件；生产构建通过（dist 3.7 MB） |
| 文档重建 / toc / refs / 反向测试 | ✅ 重建后逐字未变；目录全部命中；段号契约成立；反向测试 7 / 7 |
| 部署沙箱 | ✅ 242 passed / 0 failed |
| 产物洁净性 / SHA256 | ✅ 后端 401 / 前端 329 / 部署 34 个成员；本地与生产机校验通过 |
| 插件构建幂等 | ✅ 连续两次构建哈希一致，生成后工作树无差异 |
| 生产预检 `--check-only` | ✅ 依赖就绪、磁盘 42G |
| 插件包验签 | ✅ key_id `acct-prod-2026`，digest `8dff6d4d93954598ff8f89f2b5fe31594422fd1db3a59e464da05b14efc10733`，8 个文件 |
| 云端 CI | 未等待终态；按本地门禁发布 |
| Docker / plugin-browser | 本轮未运行；插件按「停用 → 重启 → 升级 → 启用 → 重启」流程执行 |

### 生产验证

- 服务 active；`/api/health`、`/api/ready` 均 ok；公网首页 301（跳转正常）；`runtime-config.js` 的 `version=cb43130faf5a`，与产物一致。
- 插件 `com.cwq.sharedcard`：**2.7.0 / READY**；两个 worker（`89e77289…`、`bcdf3bbd…`）均 `LOADED`，digest 均为 `8dff6d4d9395`，`desired_revision` 与注册表一致。
- MCP 只读工具（资金卡清单、共享卡账面资金线）调用正常返回；版本结论仍以服务端注册表与 worker 为准。
- 发布动作只做停用 / 升级 / 启用 / 重启，**没有写业务数据**；数据库迁移前备份在 `.releases/20261108-174545/database-before-migration.sql`。

### 验收边界

- 未做登录态浏览器点击验收，也未直接调用带鉴权的导出接口；2.7.0 的余额列正确性以插件集成测试（含新加的排序、后启用账套、余额断言）为准。
- 生产上未实际导出一份多账套、期间齐全的 Excel 做逐行核对；导出走宿主 `export_xlsx`，列与行由插件给定。

### 已知问题 / 限制

- 余额列落在 I，是因为 H 先补了「方向」（沿用宿主明细账列习惯）。若只要余额不要方向，去掉方向列即可，余额随之前移到 H。
- 任一成员账套取不全时整列余额留空是有意为之；「取不全」包括期间缺锚点、期初缺失、成员读取报错。

---

## 2026-11-08 · `5f23607c6b97` → 生产机 43.138.178.174（共享卡复核修复 + 插件 2.6.0 上线）

**版本**：`5f23607c6b97b9c4e178bb42ec22161a436278bf`（分支 `master`）
**组成**：共享卡复核修复 `5f23607`；同批上线插件 `com.cwq.sharedcard` **2.6.0**（含 2.5.0 的账面明细账导出与 2.6.0 的 MCP 账面侧）
**产物**：本地构建，`dist-artifacts/release-5f23607c6b97/`；三个归档本地与生产机 SHA256 均通过，manifest 对应上述完整提交
**发布结果**：成功，退出码 0；日志 `/root/deploy-5f23607c6b97.log`
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261108-170131`（旧后端/前端、迁移前数据库备份）；插件旧包 `/tmp/com.cwq.sharedcard-2.3.2.cwp` 保留
**schema**：`0050_book_archive (head)`，本次无新增迁移；插件迁移 head `0004_owner`

### 改了什么

- **共享卡没有对账单也能读账面明细账**（插件 2.6.0）：MCP 的 `get_shared_card_ledger_line` 走「只读账面侧」，期间改由各成员账套自己的会计期间决定；返回体带 `bank_available`，宿主把它透进结构化出参。
- **复核修复 15 条**（`5f23607`）：非成员账套与期间读失败的报错指对方向、`bank_available` 进 `SharedCardLedgerLineResult`、话术与工具描述同步、测试补强（角分金额、滚余额、期间来源断言、旧插件缺键回归）。
- 前端与后端其余代码与 `3f24016404d0` 相同（本次无业务逻辑变更）。

### 闸门

| 闸门 | 结果 |
| --- | --- |
| 后端全量 `pytest`（`PLUGIN_ENABLED=false`） | ✅ 退出码 0，进度到 100%，无 FAILED / ERROR（本机 pytest 仍不打印收尾计数行） |
| 前端 `node --test` / `npm run check` / `pnpm run build` | ✅ 329 passed / 0 failed；语法自检 241 个文件；生产构建通过（dist 3.7 MB） |
| 文档重建 / toc / refs / 反向测试 | ✅ 重建后逐字未变；目录全部命中；段号契约成立；反向测试 7 / 7 |
| 部署沙箱 | ✅ 242 passed / 0 failed |
| 产物洁净性 / SHA256 | ✅ 后端 401 / 前端 329 / 部署 34 个成员；本地与生产机校验通过 |
| 生产预检 `--check-only` | ✅ 目标机授权标记、依赖就绪、磁盘 42G |
| 插件包验签 | ✅ `plugin_package.py verify` 通过（key_id `acct-prod-2026`，digest `ca144aef254ce61227a4efbcaa426891d66873277fd7dae12d0652948d62117a`） |
| 云端 CI | 未等待终态；按本地门禁发布 |
| Docker / plugin-browser | 本轮未运行；插件安装按既定「停用 → 重启 → 升级 → 启用 → 重启」流程执行 |

### 生产验证

- 服务 active；`/api/health`、`/api/ready` 均 ok；公网 `runtime-config.js` 的 `version=5f23607c6b97`，与产物一致；首页 200。
- 插件 `com.cwq.sharedcard`：**2.6.0 / READY**；两个 worker（`7c064d90…`、`617ffdac…`）均 `LOADED`，digest 均为 `ca144aef…`，`desired_revision` 与注册表一致；升级窗口留下的旧代 `LOADING` 行是过期租约，不影响判定。
- 发布动作只做停用 / 升级 / 启用 / 重启，**没有写业务数据**；插件迁移 head 仍是 `0004_owner`。
- 数据库：迁移前备份 `.releases/20261108-170131/database-before-migration.sql`（200,840 行）；定时备份已启用，最近 `db-2026-11-08.sql` 52,151,976 字节。

### 验收边界

- 未做登录态浏览器点击验收（新前端需用户刷新一次页面）；本机保存的管理员令牌已过期（401），未在生产做带令牌的 MCP / 插件路由调用。
- 生产上目前没有「无对账单」的共享卡可做真实数据验证；2.6.0 的账面明细账路径以本机插件与 MCP 集成用例为准。

### 已知问题 / 限制

- 复核中有 3 条判定不改：带 `month` 的调用仍按全史读取（改口径不是小改）；`book_only` 下 month_gate 的 `previous_month` 是死代码（无输出差异）；多账套期间不一致时标「缺锚点」是保守诚实（那几个月合计确实不可知）。

---

## 2026-11-08 · `3f24016404d0` → 生产机 43.138.178.174（前端缓存收紧：不做旧值命中 + 切回前台重取）

**版本**：`3f24016404d0a5aa20d90aa55ca7dd62a99b4a8a`（推送至 `master`）
**组成**：缓存收紧 `48df088`、写后重取 `768f081`；合并远端 `3835713`（MCP 整改与基线修复，代码已随 `5f554e27` 上线，本次不重复变更）
**产物**：本地构建，`dist-artifacts/cwq-{backend,frontend,deploy}-3f24016404d0.tar.gz`；生产机 `sha256sum --check` 三件全部 OK，manifest 对应上述完整提交
**发布结果**：成功，退出码 0；日志 `/root/deploy-3f24016404d0.log`
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261108-135427`，含旧后端代码、前端产物及迁移前数据库备份
**schema**：仍为 `0050_book_archive (head)`，本次无新增迁移

### 改了什么

- 前端应用级缓存不再把已完成的缓存当读源（`staleTime` 全档 0）：每次新读取都重新校验服务端，同一批并发请求仍共享一趟在途结果；提交成功后命中的缓存自动重取。
- 切回前台（focus / visibilitychange）只重挂凭证列表、资产负债表、总账、明细账、审计日志五个只读页；编辑页不重挂，避免丢掉未保存输入；两个事件按 1 秒去重。
- 科目写入补作废期初余额缓存；`getLatest` 复用条件加缓存代次，跨作废的在途请求不再复用；作废范围收窄为被写的账套。
- `ARCHITECTURE.md` §1.8 与相关注释同步为当前契约。

### 闸门

| 闸门 | 结果 |
| --- | --- |
| 后端全量 `pytest`（`PLUGIN_ENABLED=false`） | ✅ 退出码 0，无 FAILED / ERROR |
| 前端 `node --test` / `npm run check` / `npm run build` | ✅ 324 passed / 0 failed；语法自检 238 个文件；生产构建通过 |
| 文档重建 / toc / refs / 反向测试 | ✅ 重建后逐字未变；目录全部命中；段号契约成立；反向测试 7 / 7 |
| 部署沙箱 | ✅ 242 passed / 0 failed |
| 产物洁净性 / SHA256 | ✅ 后端 / 前端 329 / 部署 34 个成员；本地与生产机校验通过 |
| 生产预检 `--check-only` | ✅ 目标机授权标记、依赖就绪、磁盘 42G |
| 云端 CI | 推送后启动 [42452531855](https://github.com/Xinslive/diy/actions/runs/42452531855)，未等待终态；同分支更早两次 CI 为 failure，未阻塞本次发布，原因待查 |
| Docker / plugin-browser | 本轮未运行；不改插件包、不安装插件 |

### 生产只读验收

- 服务 active、`NRestarts=0`；内部 `/api/health`、`/api/ready` 均 `ok`；公网首页引用 `runtime-config.js`，其中 `version=3f24016404d0`，与本次产物一致；发布后 15 分钟内无错误日志。
- 三个插件已安装启用：periodic 1.5.3、reimburse 1.4.0、sharedcard 2.3.2。
- 业务表行数：18 本账、22933 科目、768 期间、4227 条期初、20285 凭证、109257 分录、615 发票记录、18 份对账单、442 条流水；借贷各 `905893198.32`，平衡。较 `5f554e27` 验收时增加的是这半天的正常业务（+28 科目、+16 期初、+5 凭证、+25 分录），对账单、发票与流水条数不变。
- 备份 `database-before-migration.sql` 52393572 字节，结尾含 `PostgreSQL database dump complete`，SHA256 `0e72cf5087aed83438b8c8957e354cebbe7b0c2899af0d4e9d0e4e7daf37cac5`。本次未做独立恢复演练。

### 验收边界

未做登录态浏览器点击验收（缓存行为由本地定向测试与构建产物版本对账覆盖），未在生产做业务写入。用户侧需刷新一次页面以加载新前端产物。

---

## 2026-11-08 · `5f554e27ccfa` → 生产机 43.138.178.174（MCP 评估整改 + 六项基线回归修复）

**版本**：`5f554e27ccfaaf3e3c358c341dd86038401dfd2b`（推送至 `master`）
**组成**：MCP 整改 `f95601b`、基线修复 `30d0a56`，保留远端 worker 优雅关闭修复 `7be9c03`
**产物**：本地构建，`dist-artifacts/release-5f554e27ccfa/`；三个归档双端 SHA256 校验通过，manifest 对应上述完整提交
**发布结果**：成功，退出码 0；日志 `/root/deploy-5f554e27ccfa.log`
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261108-095630`，含旧后端代码、依赖快照及迁移前数据库备份；失败阶段由发布脚本自动回退代码/前端/依赖，不自动回灌业务库
**schema**：仍为 `0050_book_archive (head)`，本次无新增迁移

### 改了什么

- MCP 报表质量闸、跨年日期拒绝静默截断、真实记账进度、右半侧行名、账户完整性、同月同比、分组分页及紧凑报表；完整契约见 [整改对照](MCP使用者评估整改_20261108.md)。`render_report` 返回形状有破坏性变更，旧客户端需适配。
- 修复只读会话回滚导致跨请求缓存中的 `Period` 过期；来源不明的结转凭证在任何删除前拦截；修正 PDF、期初和插件制证回归的夹具边界，保留原有断言。
- 保留 `--timeout-graceful-shutdown 30`，避免覆盖生产已应用的 worker 回收修复。

### 闸门

| 闸门 | 结果 |
| --- | --- |
| 整合后后端全量，`PLUGIN_ENABLED=false` | 4635 passed / 10 skipped / 0 failed / 0 errors，exit 0；JUnit 与控制台一致 |
| 前端测试 / check / build | 323 passed / 0 failed；语法与生产构建通过。初次缺 `vite`，按 `pnpm-lock.yaml` 安装后重验通过 |
| 文档重建 / toc / refs / 反向测试 | 全通过，反向测试 7 / 7 |
| 部署沙箱 | 242 passed / 0 failed |
| 产物洁净性 / SHA256 | 后端 400、前端 329、部署 34 个成员，双端校验通过 |
| 生产预检 / 存量体检 | 授权目标、磁盘与依赖通过；无重复分录行号、无不洁期间 |
| 云端 CI | 推送后启动 [42436200159](https://github.com/Xinslive/diy/actions/runs/42436200159)，未等待终态；按 ARCHITECTURE §11.19.5 采用本地门禁 |
| Docker / plugin-browser | 本轮未运行；不改插件包、不安装插件，按本地产物发布规程披露边界 |

### 生产只读验收

- 服务 active、`NRestarts=0`；内部 health / ready、公网 health 均正常；三个插件 READY；线上 runtime 版本为 `5f554e27ccfa`，近期错误日志为空，四个 timer 存在。
- 数据、配置与运行文件基线逐项不变：18 本账、22905 科目、768 期间、4211 条期初、20280 凭证、109232 分录、615 发票记录、18 份对账单、442 条流水；借贷各 `904735852.93`，不平衡 0。statements / invoices / plugins 文件数 50 / 13 / 519，逐文件汇总指纹不变；`.env` 指纹与 `600 cwq:cwq` 权限不变。
- 数据备份 `database-before-migration.sql` 为 52162022 字节，结尾含完整 dump 标记，SHA256 为 `22890dd035ccb7de1d46f1f79d26edf722a06777e431b44770b6b9d732801318`。本次未做独立恢复演练。
- 在已安装代码的独立只读进程中复核（数据库事务强制 READ ONLY，不更新令牌、不写审计，不替代 HTTP 鉴权验收）：账套 7、11 的列表与上下文年度进度一致；跨年查询均拒绝；连续两次趋势查询成功。
- 账套 7：2026 年 0 张已记账 / 529 张未记账；2026-09 资产负债表 `quality=OK`、差额 `0.00`、26 个右侧行名。显式含未记账时同比为 `2026-01~2026-09 vs 2025-01~2025-09`；默认仅已记账时全年无发生额，不把它解释成完整经营结果。
- 账套 11：2025 趋势净额 `571686.95`；内置资产负债表因缺科目且差额 `-47961418.85` 被拒，内置利润表因科目表不匹配且净利润差额 `-671686.95` 被拒，均为 `constraint_violation`，不输出不可信报表。

### 验收边界

未做登录态浏览器点击、生产业务写入或 MCP HTTP 令牌链路复测；本地真实 SDK 客户端回归随全量通过。非标准科目表应采用匹配模板，质量闸不会猜测科目映射。旧页面需刷新，新 MCP 契约需客户端重新读取工具定义。

---

## 2026-11-06 · `9ddb41e9169d` → 生产机 43.138.178.174（凭证导入兼容 + 科目搜索回车生效）

**版本**：`9ddb41e9169d6a2d6e47fb5c48467d031cf67dd3`（分支 `master`）
**产物**：本地构建，`dist-artifacts/release-9ddb41e9169d/`；manifest 的 `sha=9ddb41e9169d`，三个归档本地与生产机 SHA256 均通过
**发布结果**：✅ 成功，退出码 0；日志 `/root/deploy-9ddb41e9169d.log`
**发布目录**：`/www/wwwroot/acct.xins.live/.releases/20261106-185907`
**schema**：`0050_book_archive (head)`；未执行数据库迁移

### 改了什么

- **凭证导入兼容记账软件导出格式**：支持「记账日期」「借/贷」「房源」表头；同一日期与凭证号的逐行分录并成一张凭证；写在凭证号列的「合计」行会被识别并跳过。
- **科目表搜索改为回车生效**：输入过程中不改变表格；按回车后才筛选并写入 URL 的 `kw`，清空按钮立即恢复全表。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`） | ✅ 收集 4424 条，退出码 0，无 FAILED / ERROR |
| 前端 `node --test` / `npm run check` / `npm run build` | ✅ 315 passed / 0 failed；语法检查与生产构建通过 |
| 文档三闸（regroup / toc / refs） | ✅ 重建后仅保留本次新增说明；目录全部命中；段号契约成立 |
| 文档契约闸门反向测试 | ✅ 7 / 7 |
| 发布脚本沙箱演练 | ✅ 242 / 242 |
| 产物洁净性与 SHA256 | ✅ 后端 401 / 前端 329 / 发布脚本 34 个成员；本地与生产机校验均通过 |
| 目标机只读体检 `deploy.sh --check-only` | ✅ 通过（授权标记、依赖就绪、磁盘 43G） |
| 云端 CI | ⚠️ 本次以本地闸门为准；提交已推送 GitHub 作备份与独立复核 |

### 生产验证

- `cwq-api` active、`NRestarts=0`；内部与公网 `/api/health` 均返回 200；三个插件均为 `READY`。
- 线上 `runtime-config.js` 版本为 `9ddb41e9169d`；生产 `frontend/dist` 指向 `releases/dist-9ddb41e9169d-20261106-185907`。
- 线上 `SubjectTree-DFxtrP2c.js` 含「填完按回车查询」；浏览器实测输入 `1101` 时表格尚未变化，按回车后 URL 变为 `?kw=1101` 且筛选结果出现，清空后恢复全表，控制台无报错。
- 真实凭证文件只读解析：92 张凭证、375 条分录全部通过，借贷各 `1684206.77`，表尾 1 行合计正确跳过；未在生产账号提交该批凭证。
- 账务与运行时文件基线与发布前逐项相同：18 本账、22,905 个科目、768 个期间、20,112 张凭证、108,555 条分录、615 条发票记录、442 条流水明细；借贷各 `902788847.06`，不平衡 0；运行时 statements / invoices / plugins 文件数分别为 50 / 13 / 519；`.env` MD5 与 `600 cwq:cwq` 权限均未变。
- 迁移前备份 `/www/wwwroot/acct.xins.live/.releases/20261106-185907/database-before-migration.sql`（51,842,557 字节，SHA256 `ad8d64aff351bf5261dae04ed603d5941023b0b791c50a7e86f2710bbfd78e5f`）。

### 已知问题

- 已打开的单页应用仍需刷新一次才会加载本次前端 bundle。
- 凭证文件只验证了解析与科目映射结构，没有在生产账号实际提交；账套缺科目时仍会按原规则在预览中逐项提示。

---

## 2026-11-06 · `8eda0e248af6` → 生产机 43.138.178.174（缺科目按零继续计算 + 报表自动适应宽度）

**版本**：`8eda0e248af6ab3a0bc94cfa8d61d10c3eaf2c9b`（分支 `master`）
**产物**：本地构建，`dist-artifacts/release-8eda0e248af6/`；manifest 的 `sha=8eda0e248af6`，三个归档本地与生产机 SHA256 均通过
**发布结果**：✅ 成功，退出码 0；日志 `/root/deploy-8eda0e248af6.log`
**发布目录**：`/www/wwwroot/acct.xins.live/.releases/20261106-131320`
**schema**：`0050_book_archive (head)`；未执行数据库迁移

### 改了什么

- **模板引用的科目不存在时不再阻塞计算**：`科目("缺失编码", …)` 取 `0` 继续参与公式，依赖它的合计链不再连锁变成 `null`。整表仍给 `TEMPLATE_SUBJECTS_MISSING` 警告并列出缺失编码；除零、未知取数口径等其他公式错误仍照常报错。
- **报表自动适应宽度**：进入报表页面默认启用“适应宽度”；进入设计模式、右侧公式面板压缩画布时再次自动启用，即使之前手动缩放也会重新铺满。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`） | ✅ 收集 4754 条，退出码 0，无 FAILED / ERROR（本地 pytest 未打印收尾计数行） |
| 前端 `node --test` / `npm run check` / `npm run build` | ✅ 315 passed / 0 failed；语法检查与生产构建通过 |
| 文档三闸（regroup / toc / refs） | ✅ 重建后逐字未变；目录全部命中；段号契约成立 |
| 文档契约闸门反向测试 | ✅ 7 / 7 |
| 发布脚本沙箱演练 | ✅ 242 / 242 |
| 产物洁净性与 SHA256 | ✅ 后端 401 / 前端 328 / 发布脚本 34 个成员；本地与生产机校验均通过 |
| 目标机只读体检 `deploy.sh --check-only` | ✅ 通过（授权标记、依赖就绪、磁盘 43G） |
| 云端 CI | ⚠️ 发布时未等待；提交已推送，按现行流程 CI 只作独立复核，不作为本次生产发布闸门 |
| `docker build` | ⚠️ 本次未跑 —— 本地发布流程不跑这道 |

### 生产验证

- `cwq-api` active、`NRestarts=0`；内部 `/api/health`、`/api/ready` 与公网 `/api/health` 均返回 200；三个插件均为 `READY`。
- 线上 `runtime-config.js` 版本为 `8eda0e248af6`；生产 `frontend/dist` 指向 `releases/dist-8eda0e248af6-20261106-131320`。
- 线上 `ReportView-m3jQe_RH.js`、`formula.py`、`evaluate.py` 与本地发布源 SHA256 逐字一致。
- **浏览器实测一（普通进入）**：刷新 `#/reports/17` 后自动显示 `85%`，“适应宽度”按钮高亮，表格右边缘与画布右边缘一致。
- **浏览器实测二（设计模式）**：进入设计模式后画布可用宽从 `996px` 缩到 `652px`，缩放自动从 `85%` 重算为 `56%`，“适应宽度”保持高亮，控制台 0 条错误。
- **真实缺科目只读求值**：`金龙资产负债表`（模板 9，账套 12，期间 2026-12）缺 25 个科目；返回 `TEMPLATE_SUBJECTS_MISSING` 提示，`errors=0`，相关单元格值为 `0.00`，其余已有科目金额照常计算。
- 账务基线与发布前逐项相同：18 本账、17,922 个科目、720 个期间、15,723 张凭证、77,672 条分录、615 条发票记录、442 条流水明细；借贷各 `549650923.88`，不平衡 0。
- 定时器正常：调度 tick、调度看门狗、数据库备份、证书到期检查均启用；离站备份由应用内调度器接管。
- 迁移前备份 `/www/wwwroot/acct.xins.live/.releases/20261106-131320/database-before-migration.sql`（39,735,481 字节，非空）。

### 已知问题

- 设计模式 `56%` 时画布 `scrollWidth=657`、`clientWidth=652`，仍有约 `5px` 横向余量；原因是适应比例按两位小数取整时向上舍入。界面可视上表格仍完整，“适应宽度”已自动生效；若要零横向滚动，需要把适配比例改为向下取整后单独回归。
- 已打开的单页应用仍需刷新一次才会加载本次前端 bundle。
- 本次临时上传目录已移到 `/root/.trash/cwq-release-8eda0e248af6-20261106-131320`（可恢复），发布目录、数据库备份和部署日志保留。

---

## 2026-11-06 · `0ffb7cf0def2` → 生产机 43.138.178.174（切账套时重置报表标签地址）

**版本**：`0ffb7cf0def26116c40e773e2ec7bd0e962ac2bd`（分支 `master`）
**产物**：本地构建，`dist-artifacts/release-0ffb7cf0def2/`；manifest 的 `sha=0ffb7cf0def2`，三个归档本地与生产机 SHA256 均通过
**发布结果**：✅ 成功，退出码 0；日志 `/root/deploy-0ffb7cf0def2.log`
**发布目录**：`/www/wwwroot/acct.xins.live/.releases/20261106-090336`
**schema**：`0050_book_archive (head)`；未执行数据库迁移

### 改了什么

上一版 `fc6e7e2` 只处理了「切换账套时人正停在报表详情页」。还剩一条路：

1. 在 A 账套打开 `/reports/1`；
2. 切到别的页面，再从那里切到 B 账套；
3. 报表标签仍记着 `/reports/1`；
4. 点回报表标签，B 账套不认识 A 的模板 id，于是继续出现「报表模板不存在 / 加载失败」。

修法（`0ffb7cf`）：切账套时，如果报表标签已经存在，就把它的地址重置为 `/reports`；当前正停在报表详情页时仍立即跳转。没有报表标签时不额外创建标签，其他页面切账套行为不变。

新增回归断言覆盖三种情况：报表详情切账套、其他页面切账套但报表标签停在详情、没有报表标签。

### 闸门

| 闸门 | 结果 |
|---|---|
| 前端 `node --test` / `npm run check` / `npm run build` | ✅ 315 passed / 0 failed；语法检查与生产构建通过 |
| 后端全量 pytest | ⚠️ 本轮未重复运行 —— 后端代码未改；同一会话上一版全量为 4412 passed / 10 skipped / 0 failed |
| 文档三闸 | ⚠️ 发布产物前未重跑 —— `ARCHITECTURE.md` 未改；发布记录补充后单独跑 `archdoc-refs` |
| 发布脚本沙箱演练 | ⚠️ 本轮未重复运行 —— `deploy/` 未改；同一会话上一版为 242 / 242 |
| 产物洁净性与 SHA256 | ✅ 后端 401 / 前端 328 / 发布脚本 34 个成员；本地与生产机校验均通过 |
| 目标机只读体检 `deploy.sh --check-only` | ✅ 通过（目标机授权标记、依赖就绪、磁盘 43G） |
| 云端 CI | ⚠️ 发布时未等待；按现行流程 CI 只作独立复核，不作为本次生产发布闸门 |

### 生产验证

- `cwq-api` active、`NRestarts=0`；三个插件均为 `READY`；内部与公网 `/api/health` 均返回 200，首页返回 200。
- 线上 `runtime-config.js` 版本为 `0ffb7cf0def2`；生产 `frontend/dist` 指向 `releases/dist-0ffb7cf0def2-20261106-090336`。
- 线上 `MainLayout-BXeyrttZ.js` 与本地构建产物 SHA256 逐字一致（`a3c9c4a2…911e`）。
- **浏览器实测一**：在「优尚」的 `#/reports/1` 切到「优雅」，地址立即变为 `#/reports`，报表列表正常显示 2 张模板，无 404。
- **浏览器实测二**：先在优尚打开 `#/reports/1`，切到操作日志，再切到优雅；报表标签的持久化地址已变为 `/reports`。点回报表标签进入 `#/reports`，列表正常显示 2 张模板，无「报表模板不存在」提示。
- 账务与运行时文件基线与发布前逐项相同：16 本账、11262 个科目、648 个期间、9752 张凭证、41618 条分录、615 条发票记录、442 条流水明细；借贷各 `425459560.41`，不平衡 0；运行时 statements / invoices / plugins 文件数分别为 50 / 13 / 519。
- 迁移前备份 `/www/wwwroot/acct.xins.live/.releases/20261106-090336/database-before-migration.sql`（25 MB，96497 行，非空）；最近定时备份 `db-2026-11-06.sql`（25,293,477 字节，非空）。

### 已知问题

- 本次临时发布目录 `/root/cwq-release-0ffb7cf0def2` 已移到 `/root/.trash/`（可恢复），发布目录、数据库备份与日志保留。
- 已打开的单页应用仍需刷新一次，才会加载 `0ffb7cf0def2` 的 MainLayout bundle。

---

## 2026-11-06 · `fc6e7e294bb2` → 生产机 43.138.178.174（报表详情切账套后回到报表列表）

**版本**：`fc6e7e294bb2382d9c9cfe4e2ac85cc62713fbe4`（分支 `master`）
**产物**：本地构建，`dist-artifacts/release-fc6e7e294bb2/`；manifest 的 `sha=fc6e7e294bb2`，三个归档本地与生产机 SHA256 均通过
**发布结果**：✅ 成功，退出码 0；日志 `/root/deploy-fc6e7e294bb2.log`
**发布目录**：`/www/wwwroot/acct.xins.live/.releases/20261106-085047`
**schema**：`0050_book_archive (head)`；未执行数据库迁移

### 改了什么

用户报：在具体报表页（如 `#/reports/8`、生产上复现时是 `#/reports/14`）切换其他账套，会提示「报表模板不存在」。

病根是报表模板 id 属于账套上下文，但报表详情页在顶栏切账套后仍保留原 URL 里的模板 id；页面按新账套重新取数时，旧模板在新账套里不存在，于是后端回 404。

修法（`fc6e7e2`）：

- 顶栏 `onBookChange()` 在切换前判断当前路由是否为 `report-view`；是则立即 `router.replace({ name: 'reports' })`。
- 其他页面切账套仍留在原页，只按新账套上下文重载。
- 新增 `frontend/tests/report_book_switch.test.mjs`，钉住「报表详情回列表、其他页面不回列表」两条行为。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`） | ✅ 4412 passed，10 skipped，0 failed（本次后端代码未改） |
| 前端 `node --test` / `npm run check` / `npm run build` | ✅ 315 passed / 0 failed；语法检查与生产构建通过 |
| 文档三闸（regroup / toc / refs） | ✅ 重建后 `ARCHITECTURE.md` 无差异；目录 449 个标题、44 条入口、0 断链；段号契约成立；反向测试 7 / 7 |
| 发布脚本沙箱演练 | ✅ 242 / 242 |
| 产物洁净性与 SHA256 | ✅ 后端 401 / 前端 330 / 发布脚本 34 个成员；本地与生产机校验均通过 |
| 目标机只读体检 `deploy.sh --check-only` | ✅ 通过（目标机授权标记、依赖就绪、磁盘 43G） |
| 云端 CI | ⚠️ 发布时 run `42139675185` 仍在执行；按现行流程 CI 只作独立复核，不作为本次生产发布闸门 |

### 生产验证

- `cwq-api` active、`NRestarts=0`；三个插件均为 `READY`；内部与公网 `/api/health` 均返回 200，首页返回 200。
- 线上 `runtime-config.js` 版本为 `fc6e7e294bb2`；生产 `frontend/dist` 指向 `releases/dist-fc6e7e294bb2-20261106-085047`。
- 线上 `MainLayout-BYd3mg8w.js` 与本地构建产物 SHA256 逐字一致（`9bdd1e0f…f444`），其中包含本次的 `report-view → reports` 分支。
- **浏览器实测**：先刷新加载新版本；从账套「优雅」的 `#/reports/14` 切到「优尚」，地址变为 `#/reports`，报表列表正常显示 2 张模板，没有再出现 404。
- 账务与运行时文件基线与发布前逐项相同：16 本账、11262 个科目、648 个期间、9752 张凭证、41618 条分录、615 条发票记录、442 条流水明细；借贷各 `425459560.41`，不平衡 0；运行时 statements / invoices / plugins 文件数分别为 50 / 13 / 519。
- 迁移前备份 `/www/wwwroot/acct.xins.live/.releases/20261106-085047/database-before-migration.sql`（25 MB，96497 行，非空）；最近定时备份 `db-2026-11-06.sql`（25,293,477 字节，非空）。

### 已知问题

- 本次临时发布目录 `/root/cwq-release-fc6e7e294bb2` 已移到 `/root/.trash/`（可恢复），发布目录、数据库备份与日志保留。
- 已打开的单页应用不会自动换掉内存里的旧 bundle；需要刷新一次页面才能加载本次修复。生产验收就是刷新后执行的。

---

## 2026-11-05 · `d887722dc8a3` → 生产机 43.138.178.174（期末结账一报错弹两个窗 —— 修成只报一次；复制提示回居中）

**版本**：`d887722dc8a314a0ced212a17da33317d3348231`（分支 `master`）
**产物**：本地构建，`dist-artifacts/release-d887722dc8a3/`；manifest 的 `sha=d887722dc8a3`，三个归档本地与生产机 SHA256 均通过
**发布结果**：✅ 成功，退出码 0；日志 `/root/deploy-d887722dc8a3.log`
**发布目录**：`/www/wwwroot/acct.xins.live/.releases/20261105-221716`
**schema**：`0050_book_archive (head)`；未执行数据库迁移

### 改了什么

用户报：「期末结账页面里，一报错就是同时两个弹窗」。病根是**两层都在报错**：

- 全局 http 拦截器（`frontend/src/api/client.js`）默认「谁失败谁出声」—— 请求带着 `detail` 就先弹一条红字；
- 页面自己的 `catch` 又弹一条 —— 于是同一趟失败弹两次。

两条还不一样：500 或断网时一条「服务器出错了（500）」一条「结账失败」；409 时一条红字一条黄字警告，把「别人先动了手、该刷新」说成了「参数错误」—— 审计 P1-06 要求的正是要分开说。

修法（`d887722`）：

- **写接口标 `silent`**：期末结账用到的 6 个写接口（结转损益 / 结账 / 反结账 / 年度结转 / 设本年利润科目 / 设未分配利润科目）在 `frontend/src/api/book.js` 里标 `silent` —— 拦截器闭嘴，由这一页报错，因为只有页面分得清 409 与 400。这几个接口只有这一页在用，闭嘴只影响这一页。
- **读接口不标 `silent`**：那一路的失败由拦截器报，页面不再重复（反结账预览原先还会变成一次没人接的 rejection）。
- **`failureText()`**（`frontend/src/utils/errorText.js` 新增）：后端原话 / 兜底 / 网络中断三种各说各的；`errorText()` 在「后端答了话却没给出可用的话」时改用调用方的兜底，不再甩 axios 的英文机器话；拦截器与页面共用同一份网络/超时文案。
- **复制提示回居中**（`frontend/src/composables/useCellSelection.js`）：去掉 `placement: 'top-left'`，回到默认的顶部居中。它当初被挪到左上角的理由（悬停暂停自动关闭 + 压住顶部按钮）已经不成立 —— 全站消息提示都不吃鼠标（`.el-message { pointer-events: none }`）。

**验证**：浏览器实测前后对照（拦截结账接口制造失败）—— 修复前 400 与 409 各弹 **2 个**窗、复制提示左边缘 16px；修复后各弹 **1 个**窗、提示中心 750 = 视口中心。新增 `frontend/tests/period_error_once.test.mjs`（12 项）把这个口径钉住。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`） | ✅ 退出码 0，无 FAILED / ERROR（本次后端代码一字未动；收集 4752 条用例） |
| 前端 `node --test` / `npm run build` | ✅ 314 passed / 0 failed；生产构建通过 |
| 文档三闸（regroup / toc / refs） | ✅ 重建后逐字未变；目录全部命中；段号契约成立 |
| 发布脚本沙箱演练 | ✅ 242 / 242 |
| 产物洁净性与 SHA256 | ✅ 后端 401 / 前端 329 / 发布脚本 34 个成员；本地与生产机校验均通过 |
| 目标机只读体检 `deploy.sh --check-only` | ✅ 通过（目标机授权标记、依赖已就绪、磁盘 43G） |
| 云端 CI | ✅ 全绿 —— run `42044068339` 七个 job 全部 success（含后端全量、「构建可部署产物」）。被发布的 `d887722` 那次（run `42042031493`）因随后 push 发布记录触发并发取消，只跑完 5 个 job；两份提交只差一个发布记录文件，缺的「后端全量」与「构建可部署产物」已在 `42044068339` 上跑完并通过。云端 CI 按现行流程只是备份存档，不作为本次发布的闸门 |
| `docker build` 镜像构建 | ✅ 云端 CI job「镜像能构建且迁移文件在镜像里」通过（本地发布流程不跑这道） |

### 生产验证

- `cwq-api` active、`NRestarts=0`；三个插件均为 `READY`；`/api/health` 应答正常。
- 公网 `https://acct.xins.live/api/health` 返回 200，首页返回 200；线上 `runtime-config.js` 的版本是 `d887722dc8a3`；生产 `frontend/dist` 指向 `releases/dist-d887722dc8a3-20261105-221716`。
- **线上产物逐字核对**：`dist/index.html` 与抽检的 4 个 js 分片（`PeriodPanel-WVP2Kkzl.js`、`index-B9XHzCl6.js`、`index-BCQH8WPd.js`、`index-BiLM4c2B.js`）本地与生产机 SHA256 全部相同。
- **这次修复确实在线上**：`top-left` 在 `dist/assets/*.js` 里只剩 **1 处**（上一版是 2 处），那一处是 Element Plus 自带的 placement 选项数组 `["top","top-left","top-right",…]` —— 复制提示已回到默认居中；`silent:!0` 在线上 bundle 里 16 处（其中含这 6 个期末结账写接口）。
- **账务基线与发布前逐项相同**：16 本账、11262 个科目、648 个期间、9752 张凭证、41618 条分录；借贷各 `425459560.41`，不平衡 0。
- 迁移前备份 `/www/wwwroot/acct.xins.live/.releases/20261105-221716/database-before-migration.sql`（25,290,975 字节，非空）；最近定时备份 `db-2026-11-05.sql`（24,812,892 字节，非空）。

### 已知问题

- **生产账号密码与本地不同**：本地开发库的 `admin/123456` 在生产上回 401（只试了一次，没有重试 —— 免得撞登录 IP 限流），所以**没有**在生产界面上实测「一次只弹一个窗」与「复制提示居中」这两项；改用产物逐字核对 + bundle 标记计数作为证据（见上）。要补生产上的浏览器实测，用生产账号再走一遍即可。
- **云端 CI 的并发取消**：被发布的 `d887722` 那次 run 因随后 push 发布记录触发并发取消，缺的两个 job 已在后一次 run（`42044068339`）上跑完并通过 —— 与上一版发布同样的情形。
- 本次临时发布目录 `/root/cwq-release-d887722dc8a3` 与运行脚本已移出发布路径到 `/root/.trash/`（可恢复）—— 与上一版同样处理；生产机上还留着历次发布的临时目录，本次未动。
- 本次没有业务逻辑变更，后端代码与 `deploy/` 一个字没动，账务基线与发布前逐项相同。

---

## 2026-11-05 · `a82e77f16419` → 生产机 43.138.178.174（公开文档页 SDK 版本口径对齐 1.5.0 + 补 1.5.0 跨账套一次读）

**版本**：`a82e77f1641904d99648e972b08f317e3de640f7`（分支 `master`）
**产物**：本地构建，`dist-artifacts/release-a82e77f16419/`；manifest 的 `sha=a82e77f16419`，三个归档本地与生产机 SHA256 均通过
**发布结果**：✅ 成功，退出码 0；日志 `/root/deploy-a82e77f16419.log`
**发布目录**：`/www/wwwroot/acct.xins.live/.releases/20261105-190915`
**schema**：`0050_book_archive (head)`；未执行数据库迁移

### 改了什么

公开文档页 `https://acct.xins.live/#/docs` 的正文取自仓库 `docs/`（前端 `@docs` 别名，构建期渲染成 HTML）。线上展示还停在 SDK 1.1.0 / 1.2.0 / 1.4.0 三代口径，而宿主 `API_VERSION` 早已是 **1.5.0**（`backend/app/plugins/__init__.py`）。逐条与实现比对后改了两处提交（`9773c87` + `a82e77f`）：

- **版本口径**：页面头部 kicker 写 1.1.0、总览与指引写 1.2.0、规范写 1.4.0 —— 三处都不是当前契约，统一到 1.5.0；两个示例插件的 `api_version` 也从 `>=1.0.0`（宿主根本不认 1.0.0）与 `>=1.1.0` 对齐到 `>=1.5.0 <2.0.0`。
- **1.5.0 的新能力一个字都没有**：`ctx.data.read` / `data.count(across_books=True)` 跨账套一次读 —— 插件作者只能去读实现才知道它存在。规范补一节：范围由宿主用 `UserBook` 子查询定死（插件改不掉）、四条边界（与 `book_id` 互斥、不可用于写、用户表与全局表都拒绝）、以及为什么不允许跨账套写。
- **定时任务的 api_version 口径与实现不符**：文档写「必须包含 1.2.0」，而 `manifest.py` 比的是 `API_VERSION` —— 实际要求是「区间覆盖宿主当前版本」。照原文写闭区间 `>=1.2.0 <1.3.0` 会被 `INCOMPATIBLE_API` 挡下。
- **column_mapping 方向写反**：代码里是 `dict[str, int]`，键是归一化字段名（`DATE` / `AMOUNT` / `IN` / `OUT` …）、值是列号，规范写的是「列序号 → 字段名」。
- **共享卡的卡表作用域已改**：现在是 `scope="user"`（归创建它的账号所有，写它不要求管理员），指引里还写着「全局表，只有管理员能写」。
- **规范字段表的旧示例**（`a82e77f`）：字段表写「例如 `>=1.1.0 <2.0.0`」而快速开始的模板已改成 `>=1.5.0 <2.0.0` —— 同一页给出两个答案，统一到后者。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`） | ✅ 退出码 0，无 FAILED / ERROR（本次后端代码一字未动，与上一版同一份） |
| 前端 `node --test` / `npm run build` | ✅ 313 passed / 0 failed；生产构建通过 |
| 文档三闸（regroup / toc / refs） | ✅ 重建后逐字未变；目录全部命中；段号契约成立 |
| 发布脚本沙箱演练 | ✅ 242 / 242 |
| 产物洁净性与 SHA256 | ✅ 后端 401 / 前端 328 / 发布脚本 34 个成员；本地与生产机校验均通过 |
| 目标机只读体检 `deploy.sh --check-only` | ✅ 通过（目标机授权标记、依赖已就绪、磁盘 43G） |
| 云端 CI | ⚠️ **本次未跑** —— 两个提交未推送 origin；按 §11.19.5，云端 CI 只是备份存档，不作为发布闸门 |
| `docker build` 镜像构建 | ⚠️ **本次未跑** —— 本地发布流程不跑这道 |

### 生产验证

- `cwq-api` active、`NRestarts=0`；三个插件均为 `READY`；`/api/health` 应答正常。
- 公网首页返回 200，线上 `index.html` 引用的 `index-D2YzS8aM.js` 与本次构建产物逐字一致；文档页分片为 `DocsView-Dwcoa3gJ.js`。
- 线上 `runtime-config.js` 的版本是 `a82e77f16419`；生产 `frontend/dist` 指向 `releases/dist-a82e77f16419-20261105-190915`。
- **线上文档页实测**（抓 `DocsView-Dwcoa3gJ.js` 逐串计数）：「SDK 1.5.0」9 处、「across_books」9 处、「字段名 → 列序号」1 处、「>=1.5.0 <2.0.0」5 处；旧串「SDK 1.1.0」「SDK 1.2.0 / CWP 1」「SDK 1.4.0 / CWP 1」「列序号 → 字段名」「>=1.1.0 <2.0.0」**计数全为 0**。
- **浏览器实测渲染**：页面头部已是「SDK 1.5.0 · CWP 1」；新章节「跨账套一次读：across_books」的标题、代码块、四条边界表格、UserBook 说明全部正常渲染。
- 账务基线与发布前逐项相同：16 本账、11260 个科目、648 个期间、9714 张凭证、41320 条分录；借贷各 `424983756.60`，不平衡 0。
- 迁移前备份 `/www/wwwroot/acct.xins.live/.releases/20261105-190915/database-before-migration.sql`（24,861,629 字节，非空）。

### 已知问题

- **两个提交未推送 origin**：GitHub 按现行流程只是备份存档，不影响本次发布；需要同步到远端时再单独推。
- 本次临时发布目录 `/root/cwq-release-a82e77f16419` 与 `-script` 已移出发布路径到 `/root/.trash/`（可恢复）——本地发版环境的安全网关拦下远端 `rm -rf`，与上一版同样处理。生产机上还留着历次发布的临时目录，本次未动。
- 本次没有业务逻辑变更，宿主代码与 `deploy/` 一个字没动，账务基线与发布前逐项相同。

---

## 2026-11-05 · `f236e0770a4d` → 生产机 43.138.178.174（MCP 跨年科目 id 文案更正 + 共享卡构建源回同步）

**版本**：`f236e0770a4d0fa578868a610ad4944d36cc8ad7`（分支 `master`）
**产物**：本地构建，`dist-artifacts/release-f236e0770a4d/`；manifest 的 `sha=f236e0770a4d`，三个归档本地与生产机 SHA256 均通过
**发布结果**：✅ 成功，退出码 0；日志 `/root/deploy-f236e0770a4d.log`
**发布目录**：`/www/wwwroot/acct.xins.live/.releases/20261105-183533`
**schema**：`0050_book_archive (head)`；未执行数据库迁移

### 改了什么

本次带上生产的是两个提交（`99bfeff` 的「工具说明只认 docstring」已在上一版 `e55d469` 里上线）：

- **跨年科目 id 混用的文案更正**（`79ce59a`，5 个文件）：线上实测发现，拿错年度的科目 id 去查时，四个工具（`search_vouchers` / `latest_payment` / `check_period_payments` / `ledger_balance`）**一律回 `bad_request`** 并指出该 id 属于哪一年；而代码里五处文案还停在「改成报错之前」的说法 —— 其中 `find_subjects` 的 `notes[]` 是 **agent 每次查科目都会读到的**，原文「混用不会报错，只会静默返回空」等于告诉 agent「传错年度不会出事」，agent 于是不会去校验自己手里的 id。现已改为「会被挡下（回 bad_request 并指出该 id 属于哪一年）」。`ARCHITECTURE.md §11.15` 早就写着「跨年科目 id 混用回 400，不回空结果」，是 docstring 与 notes 没跟上实现。
- **共享卡插件的构建源回同步**（`f236e07`，1 个文件）：`cfe7f90` 手改了入库的插件产物 `plugins/com.cwq.sharedcard/backend/main.py`（给 `_fund_line_view` 加了 `raw_row_count` / `statement_count` / `merged_source_count` 与 `members`），**却没同步构建源** `tools/sharedcard_live.py`。两个后果：① CI 那道「构建产物与入库版本逐字一致」的闸门**从 `cfe7f90` 起一直红**，`build-artifacts` 因此 skipped，发布取不到 CI 产物；② 插件一旦被重新构建，那三个计数字段与 `members` 就会**消失**，而 MCP 侧的 `FundLineSummary` 出参正依赖它们（`cfe7f90` 重构的正是这条）。本次把那 11 行同步回构建源 —— 入库产物本来就是对的那一份，一字未动。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`） | ✅ 退出码 0，无 FAILED / ERROR |
| 前端 `node --test` / `npm run build` | ✅ 313 passed / 0 failed；生产构建通过 |
| 文档三闸（regroup / toc / refs） | ✅ 重建后逐字未变；目录全部命中；段号契约成立 |
| 发布脚本沙箱演练 | ✅ 242 / 242 |
| 产物洁净性与 SHA256 | ✅ 后端 401 / 前端 328 / 发布脚本 34 个成员；本地与生产机校验均通过 |
| 目标机只读体检 `deploy.sh --check-only` | ✅ 通过（目标机授权标记、依赖已就绪、磁盘 43G） |
| 云端 CI | ✅ 全绿 —— run `42013568887` 七个 job 全部 success（含后端全量、「构建可部署产物」，以及**「签名插件安装与授权浏览器演练」自 `cfe7f90` 起第一次转绿**）。被发布的 `f236e07` 那次（run `42010226809`）因随后 push 发布记录触发并发取消，只跑完 5 个 job；两份提交只差一个发布记录文件，缺的三个 job 已在 `42013568887` 上跑完并通过 |
| `docker build` 镜像构建 | ✅ 云端 CI job「镜像能构建且迁移文件在镜像里」通过（本地发布流程不跑这道） |

### 生产验证

- `cwq-api` active、`NRestarts=0`；三个插件均为 `READY`；`/api/health` 应答正常。
- 公网 `https://acct.xins.live/api/health` 返回 200，首页返回 200；线上 `index.html` 引用的 `index-C0VZBPUS.js` 与 `index-B1LOxGjN.css` 都在本次构建产物里。
- 线上 `runtime-config.js` 里的版本是 `f236e0770a4d`；生产 `frontend/dist` 指向 `releases/dist-f236e0770a4d-20261105-183533`。
- 生产代码与本地提交逐字一致：`app/mcp/server.py`、`app/mcp/caliber.py`、`app/mcp/tools/analysis.py`、`app/mcp/tools/detail.py`、`app/mcp/tools/navigation.py` 五个文件 SHA256 全部相同。
- **线上 MCP 实测**：`tools/list` 15 个工具、说明总字数 3188（与本地逐字一致）；`find_subjects` 的 `notes[]` 已是「拿错年度的 id 去查会被挡下（回 bad_request 并指出该 id 属于哪一年）」；跨年 id 混用实测仍正确回 `bad_request`。
- 账务基线与发布前逐项相同：16 本账、11260 个科目、648 个期间、9714 张凭证、41320 条分录；借贷各 `424983756.60`，不平衡 0。
- 迁移前备份 `/www/wwwroot/acct.xins.live/.releases/20261105-183533/database-before-migration.sql`（24,860,416 字节，非空）；最近定时备份 `db-2026-11-05.sql`（24,812,892 字节，非空）。

### 已知问题

- **临时发布目录未直接删除**：`/root/cwq-release-f236e0770a4d` 已移出发布路径到 `/root/.trash/cwq-release-f236e0770a4d`（可恢复）。本地发版环境的安全网关拦下了远端 `rm -rf`，故没有直接删；下次清理生产机临时目录时一并处理。
- 本次没有业务逻辑变更，账务基线与发布前逐项相同。

---

## 2026-11-05 · `e55d469ac1fc` → 生产机 43.138.178.174（年度结转的科目改名二次确认）

**版本**：`e55d469ac1fc8e16bcfccfaffb71f7ca02d59017`（分支 `master`）
**产物**：本地构建，`dist-artifacts/release-e55d469ac1fc/`；manifest 的 `sha=e55d469ac1fc`，三个归档本地与生产机 SHA256 均通过
**发布结果**：✅ 成功，退出码 0；日志 `/root/deploy-e55d469ac1fc.log`
**发布目录**：`/www/wwwroot/acct.xins.live/.releases/20261105-180144`
**schema**：`0050_book_archive (head)`；未执行数据库迁移

### 改了什么

- **年度结转的「同名不同义」闸门**：同一编码在新年度改了科目名、而期末余额非零时，结转**先停下来**把差异清单摆出来，用户确认后才继续搬。原先是直接按编码搬走 —— 而这类错**系统自己查不出来**（借贷仍然平衡、期初连续性也过、报表照样出得来）。
- 后端新增 `detect_subject_name_changes()` 与异常 `SubjectChangeConfirmRequired`；路由层回 **409 + 结构化清单**（`requires_confirmation` / `subject_changes`），确认按科目编码**精确到条**（`confirmed_subject_codes`），两次点击之间清单若变了就重新再问一次。
- 前端新增 `SubjectChangeDialog.vue`：并排对照表（编码｜本年科目｜次年科目｜要搬的余额），确认后带清单重提，取消不算错误。
- 余额为零的改名**不拦**；写法差异（全角括号/空格/英文大小写）归一化后**不算改名**。
- 改名结转在审计里留痕（`audit_log.after.subject_changes`）。
- 既有 `test_book_year_isolation.py::test_年度结转不覆盖新年度已有科目的设置` 本就把 1002 改名成「银行存款（次年自定义）」且有余额 —— 正是新机制要拦的场景，已显式带上确认。
- ARCHITECTURE.md 新增「科目名变了要问一次」一节；README 补记年度结转按编码对应这件事。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`） | ✅ 4422 项（4412 passed / 10 skipped），退出码 0，无 FAILED / ERROR |
| 前端 `npm test` / `npm run check` / `npm run build` | ✅ 313 passed / 0 failed；语法自检 231 个文件；生产构建通过 |
| 文档三闸（regroup / toc / refs） | ✅ 重建后逐字未变；目录全部命中；段号契约成立 |
| §7 路线图终审 | ✅ 51 / 51 |
| 发布脚本沙箱演练 | ✅ 242 / 242 |
| 产物洁净性与 SHA256 | ✅ 后端 401 / 前端 328 / 发布脚本 34 个成员；本地和生产机校验均通过 |
| 云端 CI | ⚠️ 本次按本地出产物流程发布，未等待云端 CI 作为闸门 |
| `docker build` 镜像构建 | ⚠️ 本次未跑（离线环境装不了依赖） |

### 生产验证

- `cwq-api` active、`NRestarts=0`；`/api/health` 返回 200；三个插件均为 `READY`。
- 公网 `https://acct.xins.live/api/health` 返回 200，首页返回 200；线上 `index.html` 引用的 `index-C0VZBPUS.js` 与 `index-B1LOxGjN.css` 正是本次构建产物。
- 线上 `runtime-config.js` 里的版本是 `e55d469ac1fc`（发布脚本自己核过版本对账）。
- 生产 `frontend/dist` 指向 `releases/dist-e55d469ac1fc-20261105-180144`。
- 生产代码与本地提交逐字一致：`app/accounting/periods.py`、`app/api/books.py`、`app/api/schemas.py` 三个文件 SHA256 全部相同。
- 账务基线与上一版逐项相同：16 本账、11260 个科目、648 个期间、9714 张凭证、41320 条分录；借贷各 `424983756.60`，不平衡 0。
- 迁移前备份 `/www/wwwroot/acct.xins.live/.releases/20261105-180144/database-before-migration.sql`（24,834,891 字节，非空）。
- 临时发布目录 `/root/cwq-release-e55d469ac1fc` 已清理；发布目录、数据库备份与日志保留。

### 已知问题

- **生产机部署需显式给 `APP_DIR=/www/wwwroot/acct.xins.live` 与 `CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`**：现网应用根不是脚本默认的 `/opt/cwq`，不给 `APP_DIR` 时 `--check-only` 会报「后端依赖缺失」并指向不存在的 `/opt/cwq`。这与 2026-11-04、2026-11-05 两次同一处，沿用即可。
- **本次改动会给「年度结转」加一道人工确认**：新年度科目表里凡有**同名不同码**且**余额非零**的科目，结转都会先弹一张差异对照表。这是刻意的 —— 那类错账系统自己查不出来。库里若已有跨年改名的科目，第一次结转会需要人确认一次。

---

## 2026-11-05 · `cfe7f90a555d` → 生产机 43.138.178.174（MCP 资金线取数来源统一）

**版本**：`cfe7f90a555d49216e19eb69f373dc36cdce8fc2`（分支 `master`）
**产物**：本地构建，`dist-artifacts/release-cfe7f90a555d/`；manifest 的 `sha=cfe7f90a555d`，三个归档本地与生产机 SHA256 均通过
**发布结果**：✅ 成功，退出码 0；日志 `/root/deploy-cfe7f90a555d.log`
**发布目录**：`/www/wwwroot/acct.xins.live/.releases/20261105-170213`
**schema**：`0050_book_archive (head)`；未执行数据库迁移

### 改了什么

- MCP 资金线取数来源统一：原先 `detail` 与 `sharedcard` 两条路径各自维护一套来源与口径，现合并为同一份共享实现。
- `backend/app/mcp/schemas.py` 收敛资金线相关的入参/出参结构，两个工具的返回口径一致。
- `backend/app/mcp/tools/detail.py` 承接共享的资金线实现（+192/-60 行），`sharedcard` 侧移除重复实现（+6/-152 行）。
- `backend/app/mcp/errors.py`、`server.py` 与 `backend/app/plugins/call.py` 同步调整错误与调用链。
- 插件 `com.cwq.sharedcard` 的 `backend/main.py` 跟随改动对齐（+8/-5 行）。
- README 补记 MCP 资金线工具的口径说明。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`） | ✅ 收集 4406 项，两轮全量运行退出码 0，无 FAILED / ERROR |
| 前端 `npm test` / `npm run check` / `npm run build` | ✅ 312 passed / 0 failed；语法自检 230 个文件；生产构建通过 |
| 文档三闸（regroup / toc / refs） | ✅ 重建后逐字未变；目录 447 标题 0 断链；段号契约成立（引用点 922 处全解） |
| 发布脚本沙箱演练 | ✅ 242 / 242 |
| 产物洁净性与 SHA256 | ✅ 后端 401 / 前端 329 / 发布脚本 34 个成员；本地和生产机校验均通过 |
| 目标机只读体检 `deploy.sh --check-only` | ✅ 通过（目标机授权标记、依赖已就绪、磁盘 43G） |
| 云端 CI | ⚠️ 本次按本地出产物流程发布，未等待云端 CI 作为闸门 |
| `docker build` 镜像构建 | ⚠️ 本次未跑（离线环境装不了依赖） |

### 生产验证

- `cwq-api` active、`NRestarts=0`；`/api/health` 返回 200；三个插件均为 `READY`。
- 公网 `https://acct.xins.live/api/health` 返回 200，首页返回 200；线上 `index.html` 引用的 `index-xuyCKaYe.js` 与 `index-B1LOxGjN.css` 正是本次构建产物。
- 生产 `frontend/dist` 指向 `releases/dist-cfe7f90a555d-20261105-170213`。
- 生产代码与本地提交逐字一致：`app/mcp/tools/detail.py`、`app/mcp/schemas.py`、`app/mcp/server.py`、`app/plugins/call.py` 四个文件 SHA256 全部相同。
- 发布前后账务基线逐项相同：16 本账、11260 个科目、648 个期间、9714 张凭证、41320 条分录；借贷各 `424983756.60`，不平衡 0。
- 迁移前备份 `/www/wwwroot/acct.xins.live/.releases/20261105-170213/database-before-migration.sql`（24,834,288 字节）；最近定时备份 `db-2026-11-05.sql`（24,812,892 字节，非空）。
- 临时发布目录 `/root/cwq-release-cfe7f90a555d` 已清理；发布目录、数据库备份与日志保留。

### 已知问题

- **发布时出现「回退辅助脚本没装上」警告**：属误报 —— `install` 的源与目标是同一个文件（`deploy/scripts/db_schema_reset.py`），报错后脚本仍在。事后核对生产机该文件存在，且 SHA256 与仓库版本一致（`3317c7472faa4d8…`），回退路径可用。本次无待执行迁移，也未触发回退。
- **生产机部署需显式给 `APP_DIR=/www/wwwroot/acct.xins.live` 与 `CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`**：现网应用根不是脚本默认的 `/opt/cwq`，不给 `APP_DIR` 时 `--check-only` 会报「后端依赖缺失」并指向不存在的 `/opt/cwq`。这与 2026-11-04 那次同一处，沿用即可。

---

## 2026-11-04 · `8f05bf694c40` → 生产机 43.138.178.174（资金线列宽、MCP 口径与前端交互合并发布）

**版本**：`8f05bf694c401961167abec286512dfcce2f8a31`（分支 `master`）
**产物**：本地构建，`dist-artifacts/release-8f05bf694c40/`；manifest 的 `sha=8f05bf694c40`，五份文件本地与生产机 SHA256 均通过
**发布结果**：✅ 成功，退出码 0；日志 `/root/deploy-8f05bf694c40.log`
**发布目录**：`/www/wwwroot/acct.xins.live/.releases/20261104-205119`
**schema**：`0050_book_archive (head)`；未执行数据库迁移

### 改了什么

- 资金流水 Excel 的“对方户名”列按实际内容自动扩宽，中文字符按双宽计算；本批真实数据最长 21 个汉字，列宽由 20 调整为 44。
- 保留资金流水 Excel 的单表、收入/支出分列、实际首末日期范围、隐藏未识别账号和余额断点标红口径。
- MCP 覆盖度区分被排除的已记账/未记账凭证；同比按收入/费用两侧分别屏蔽未记账口径造成的假零值。
- 报表与科目余额表覆盖到数字实际依赖的期间；结转凭证统一使用共享判据；最近付款按不晚于查询日的最近期间取数。
- 凭证检索修正科目/金额的凭证级筛选和命中分录计数；未记账凭证文案按凭证去重；期间计数改为单次聚合。
- 前端消息提示不拦截鼠标并自动关闭；切账套后不再误报上一本账，普通失效深链仍提示。
- 本次按用户要求，将工作区中的资金线导出、MCP/报表和前端交互改动合并为一个提交发布。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`） | ✅ 收集 4392 项，退出码 0 |
| 前端 `npm test` / `npm run check` / `npm run build` | ✅ 312 passed / 0 failed；语法检查与生产构建通过 |
| 文档三闸 | ✅ 通过 |
| 发布脚本沙箱演练 | ✅ 242 / 242 |
| 产物洁净性与 SHA256 | ✅ 后端 399 / 前端 328 / 发布脚本 34 个成员；本地和生产机校验均通过 |
| 云端 CI | ⚠️ 本次按本地出产物流程发布，未等待云端 CI 作为闸门 |

### 生产验证

- `cwq-api` active、`NRestarts=0`；`/api/health` 返回 200；三个插件均为 `READY`。
- 生产 `frontend/dist` 指向 `releases/dist-8f05bf694c40-20261104-205119`。
- 生产 `backend/app/bankstatement/export.py` 与本地提交 SHA256 一致：`8cf8fdc59d7602bab95f0331cb7fb219d240b79fe0630e8ff2aee841b21673dc`。
- 从生产接口实际导出 `福建省泉州紫欣工贸有限公司-兴业银行泉州泉秀支行-20260101-20260926.xlsx`：仅“资金流水”一表、10 列、收入/支出分列；“对方户名”列宽为 44，最长内容渲染宽度为 42 + 2 字符内边距，完整容纳。
- 发布前后账务基线逐项相同：16 本账、11260 个科目、648 个期间、9715 张凭证、41337 条分录；借贷各 `424998078.39`，不平衡 0。
- 迁移前备份 `/www/wwwroot/acct.xins.live/.releases/20261104-205119/database-before-migration.sql`（`600`、24,810,396 字节）；最近定时备份 `db-2026-11-04.sql`（24,729,264 字节）。
- 临时发布目录 `/root/cwq-release-8f05bf694c40` 已清理；发布目录、数据库备份与日志保留。

---

## 2026-11-04 · `fb96dc4f5743` → 生产机 43.138.178.174（资金流水 Excel 导出口径调整）

**版本**：`fb96dc4f57438ddca41b473e85b39cb0886ee608`（分支 `master`）
**产物**：本地构建，`dist-artifacts/release-fb96dc4f5743/`；manifest 的 `sha=fb96dc4f5743`，三份归档本地与生产机 SHA256 均通过
**发布结果**：✅ 成功，退出码 0；日志 `/root/deploy-fb96dc4f5743.log`
**发布目录**：`/www/wwwroot/acct.xins.live/.releases/20261104-194712`
**schema**：`0050_book_archive (head)`；未执行数据库迁移

### 改了什么

- 资金流水 Excel 只保留「资金流水」一张表，不再导出「账面分录」。
- 「方向 + 金额」改为「收入」「支出」两列，收支金额不再混在同一列。
- 范围按实际首笔至末笔日期显示为 `YYYYMMDD-YYYYMMDD`，不再显示筛选边界或 `BROKEN` 状态。
- 银行账号未识别时隐藏该元数据项。
- 当前余额不等于上一条余额加收入减支出时，整行填充淡红色；首笔、缺余额或缺金额时不误标。
- 文件名改为「账套名-银行名-流水起止日期.xlsx」，银行名未识别时改用科目名。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`） | ✅ 退出码 0，100% |
| 前端 `npm test` / `npm run check` / `npm run build` | ✅ 全部退出码 0 |
| 发布脚本沙箱演练 | ✅ 242 / 242 |
| 架构文档锚点、段号契约与反向测试 | ✅ 全部通过 |
| 产物洁净性 | ✅ 后端 399 / 前端 329 / 发布脚本 34 个成员；无 AppleDouble / `.DS_Store` / 编译缓存 |
| 云端 CI（run `41822835065`） | ⚠️ 后端 job 在 15 分钟上限处被 GitHub 取消（`canceled`，不是断言失败，进度约 84%）；其余 5 个 job 均绿。本次按 §11.19.5 使用已通过的本地全量发布产物，未把云端 CI 当作发布闸门 |

### 生产验证

- `cwq-api` active、`NRestarts=0`；`/api/health` 返回 200；三个插件均为 `READY`。
- 生产 `frontend/dist` 指向 `releases/dist-fb96dc4f5743-20261104-194712`。
- 生产后端 `export.py`、`bank_statements.py`、`fundline.py` 与本地提交 SHA256 逐项一致。
- 从生产页面实际下载导出文件，文件名为 `福建省泉州紫欣工贸有限公司-兴业银行泉州泉秀支行-20260101-20260926.xlsx`；回读确认只有「资金流水」一表、10 列、收入/支出分列、范围正确，银行账号项已隐藏。
- 本次真实数据余额链没有断点，导出文件中没有误标红行；断点整行标红路径由回归测试覆盖。
- 发布前后账务基线逐项相同：16 本账、11260 个科目、648 个期间、9717 张凭证、41375 条分录；借贷各 `425046219.10`，不平衡 0；银行对账单 18 份、流水 442 行。
- 运行时文件数量不变：statements 50 / invoices 13 / plugins 519。
- 发布前独立备份 `/www/wwwroot/acct.xins.live/backups/pre-deploy-fb96dc4f5743.dump`（`600`、24,785,709 字节）；部署脚本另生成迁移前备份 `database-before-migration.sql`（95,277 行）。
- 临时目录 `/root/cwq-release-fb96dc4f5743` 已清理；发布目录、数据库备份与日志保留。

---

## 2026-11-04 · `0f93c75c3bc4` → 生产机 43.138.178.174（修复倒序对账单资金线误报）

**版本**：`0f93c75c3bc47320c0b08f5df5434ea1a5f3ce34`（分支 `master`）
**产物**：本地构建，`dist-artifacts/release-0f93c75c3bc4/`；manifest 的 `sha=0f93c75c3bc4`
**发布结果**：✅ 成功，退出码 0；日志 `/root/deploy-0f93c75c3bc4.log`
**发布目录**：`/www/wwwroot/acct.xins.live/.releases/20261104-190712`
**schema**：`0050_book_archive (head)`；未执行数据库迁移

### 改了什么

- 兴业银行 PDF 按时间倒序导出：原文件第 1 行是最新一笔、最后一行是最早一笔。原实现把 `seq=1` 当时间首笔，导致每份对账单误报「期初不符」和「期末不符」。
- 资金线改为按实际时序识别每份对账单的首笔和末笔；原文件行号、来源定位和流水顺序不变，不改金额、状态、匹配结果或数据库数据。
- 新增倒序对账单回归测试。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest | ✅ 4368 passed / 10 skipped |
| 前端测试 | ✅ 316 passed / 0 failed |
| 前端 `npm run check` | ✅ 通过 |
| 前端 `npm run build` | ✅ 通过 |

### 生产验证

- 用生产真实原件 `_slxsa90.pdf` 核对：第 1 行为 `2026-01-15`，最后一行为 `2026-01-01`；文件期初 `74,915.62`、期末 `496,627.84` 与余额链一致。
- 生产 `fundline.py` 与本地发布版本 SHA256 一致：`54b0f0247d46f808b4b652c3ce4b2f8d451061e0d46b55eb672ed029457cfb40`。
- book `11` 重算后异常从 18 条降为 0 条；`100201` 资金线为 `OK`，135 笔、9 份对账单，期末 `76,311.16`。
- 线上「资金线有 18 处不连续」提示已消失，使用「福建省泉州紫欣工贸有限公司」页面复核正常。

---

## 2026-11-04 · `31e4d8a2dae9` → 生产机 43.138.178.174（资金线、明细账自适应与复制提示）

**版本**：`31e4d8a2dae9164ed8421a27fd8943073e1a9878`（分支 `master`）
**产物**：本地构建，`dist-artifacts/release-31e4d8a2dae9/`；manifest 的 `sha=31e4d8a2dae9`，三份归档本地与生产机 SHA256 均通过
**发布结果**：✅ 成功，退出码 0（`/root/deploy-31e4d8a2dae9.exit`），日志 `/root/deploy-31e4d8a2dae9.log`
**发布目录**：`/www/wwwroot/acct.xins.live/.releases/20261104-183219`
**schema**：`0050_book_archive (head)`

### 改了什么

- 资金线：流水对账页增加余额断点定位和 Excel 导出；REST 增加资金线断点与导出接口；MCP 增加只读 `get_fund_line`，停用账户的历史资金线也可导出。
- 明细账：顶栏切换月份后，页内起止期间同步；重挂时防止旧 URL 参数回灌；列宽按可用宽度自适应，综合明细账桌面账页不再需要横向滚动。
- 凭证：复制提示移到左上角，避免遮挡表格操作区。

### 闸门

| 闸门 | 结果 |
|---|---|
| 前端测试 | ✅ 在 `31e4d8a` 上通过：316 passed / 0 failed |
| 前端 build | ✅ 在 `31e4d8a` 上通过 |
| 后端全量 pytest（本地，`PLUGIN_ENABLED=false`） | ✅ 在 `6610591` 上通过，退出码 0；之后的 `31e4d8a` 只改前端 |
| 资金线 / MCP 定向后端测试 | ✅ 通过 |
| 发布脚本沙箱演练 | ✅ 242 / 242 通过 |
| 架构文档锚点、段号契约 | ✅ 通过 |
| 路线图终审 | ✅ 51 / 51 通过 |
| 产物洁净性与 SHA256 | ✅ 后端 399 / 前端 328 / 发布脚本 34 个成员；本地和生产机校验均通过 |
| 云端 CI | ⚠️ 未作为发布闸门；本次未等待 CI 结果，只保留作后期参考 |

### 生产验证

- `cwq-api` active；`https://acct.xins.live/api/health` 返回 200；未认证 `/api/mcp` 返回 401。
- 运行时版本为 `31e4d8a2dae9`；`frontend/dist` 指向 `releases/dist-31e4d8a2dae9-20261104-183219`。
- 生产后端存在 `get_fund_line` 及资金线断点/导出路由；抽查的 `mcp/tools/detail.py`、`api/bank_statements.py` 与本地同版本文件 SHA256 一致。
- 生产前端包包含「导出资金线」「已复制」及复制提示样式。
- 三个插件均为 `READY`；发布后数据库备份、定时备份、日志轮转和 journald 上限检查通过。

---

## 2026-11-04 · `82af223742f7` → 生产机 43.138.178.174（一键配置提示词恢复为纯配置项）

**版本**：`82af223742f7`（分支 `master`，提交 `82af223742f7`）
**发布结果**：✅ 成功，退出码 0（`/root/deploy-82af223742f7.exit`），日志 `/root/deploy-82af223742f7.log`
**schema**：未变，仍是 `0050_book_archive (head)`

### 改了什么

- 一键配置提示词只保留名称、传输方式、URL、请求头四个配置项，不再附加大白话或隐藏内部参数的使用说明。
- MCP `tools/list` 工具描述中的回答引导保留不变，因此 Hermes 刷新/重连后仍能收到。

### 闸门

| 闸门 | 结果 |
|---|---|
| 前端测试 | ✅ 316 passed / 0 failed |
| 前端 `pnpm run check` | ✅ 230 个文件通过 |
| 前端 build | ✅ 通过 |
| 产物洁净性与 SHA256 | ✅ 后端 397 / 前端 328 / 发布脚本 34 个成员；本地和生产机校验均通过 |
| 后端全量 pytest | ⚠️ 本次未重跑；仅改前端提示词，后端代码与上一版相同 |

### 生产验证

- 发布目录 `/www/wwwroot/acct.xins.live/.releases/20261104-164526`；运行时版本为 `82af223742f7`。
- 生产前端包中的一键提示词仅包含四个配置项，不含回答方式说明；`/api/health` 返回 200。

---

## 2026-11-04 · `8f75b3150ca5` → 生产机 43.138.178.174（MCP 工具描述加入大白话回答引导）

**版本**：`8f75b3150ca5`（分支 `master`，提交 `8f75b3150ca5da865c6b102079678f7a3e0d0876`）
**产物**：本地构建，`dist-artifacts/release-8f75b3150ca5/`；三份归档本地与生产机 SHA256 均通过
**发布结果**：✅ 成功，退出码 0（`/root/deploy-8f75b3150ca5.exit`），日志 `/root/deploy-8f75b3150ca5.log`
**schema**：未变，仍是 `0050_book_archive (head)`

### 改了什么

- 已知 Hermes 会丢弃 `initialize.instructions`；将回答方式引导移入每个 `tools/list` 工具描述，使不依赖 optional instructions 的客户端也能收到。
- 引导要求先给业务结论，再用大白话解释范围和限制；金额、日期、凭证号照结果引用，不把字段名、状态值或 id 等内部参数原样发给用户。
- 生成密钥后的配置提示词也加入同一份精简引导。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（本地，`PLUGIN_ENABLED=false`） | ✅ 全量通过，退出码 0 |
| 前端测试 | ✅ 316 passed / 0 failed |
| 前端 `pnpm run check` | ✅ 230 个文件通过 |
| 前端 build | ✅ 通过 |
| 产物洁净性与 SHA256 | ✅ 后端 397 / 前端 329 / 发布脚本 34 个成员；本地和生产机校验均通过 |

### 生产验证

- 发布目录 `/www/wwwroot/acct.xins.live/.releases/20261104-163939`；运行时版本为 `8f75b3150ca5`。
- `https://acct.xins.live/api/health` 返回 200；未认证 `/api/mcp` 返回 401。
- 生产 MCP `tools/list` 共 10 个工具，10 个描述均包含大白话回答引导；生产前端提示词也包含同一要求。

### 已知问题 / 限制

- 未在 Hermes 客户端内重新建立连接复测；Hermes 需要刷新或重连 MCP 后才会重新拉取更新后的 `tools/list`。

---

## 2026-11-04 · `c649424488e0` → 生产机 43.138.178.174（MCP 配置名称改为 finance-data）

**版本**：`c649424488e0`（分支 `master`，提交 `c649424488e022ef9deea58a775cabd70b59960c`）
**产物**：本地构建，`dist-artifacts/release-c649424488e0/`；三份归档本地与生产机 SHA256 均通过
**发布结果**：✅ 成功，退出码 0（`/root/deploy-c649424488e0.exit`），日志 `/root/deploy-c649424488e0.log`
**schema**：未变，仍是 `0050_book_archive (head)`

### 改了什么

- 生成密钥后的 MCP 配置提示词名称由「财务数据」改为 `finance-data`，其他字段不变；同步更新测试断言。

### 闸门

| 闸门 | 结果 |
|---|---|
| 前端测试 | ✅ 316 passed / 0 failed |
| 前端 `pnpm run check` | ✅ 230 个文件通过 |
| 前端 build | ✅ 通过 |
| 产物洁净性与 SHA256 | ✅ 后端 397 / 前端 328 / 发布脚本 34 个成员；本地和生产机校验均通过 |
| 后端全量 pytest / 发布脚本沙箱演练 | ⚠️ 本次未重跑；仅改前端提示词，后端与 `deploy/` 均未变，上一版已全量通过 |

### 生产验证

- 发布目录 `/www/wwwroot/acct.xins.live/.releases/20261104-162313`；前端切换到
  `releases/dist-c649424488e0-20261104-162313`，运行时版本为 `c649424488e0`。
- `https://acct.xins.live/api/health` 返回 200；生产包中提示词已包含 `名称：finance-data`。

---

## 2026-11-04 · `4f0b9260c619` → 生产机 43.138.178.174（资料页拆分外部拓展，精简 MCP 配置提示）

**版本**：`4f0b9260c619`（分支 `master`，提交 `4f0b9260c6195eb079bac75448140f476123ec2f`）
**产物**：本地构建，`dist-artifacts/release-4f0b9260c619/`；三份归档在本地与生产机均通过 SHA256 校验，manifest 的 SHA / ref / commit 一致
**发布结果**：✅ 成功，退出码 0（`/root/deploy-4f0b9260c619.exit`），日志 `/root/deploy-4f0b9260c619.log`
**schema**：未变，仍是 `0050_book_archive (head)`；迁移前数据库备份在 `.releases/20261104-161438/` 下

### 改了什么

- 个人资料页收窄为两张紧凑设置卡；MCP 密钥管理拆到独立「外部拓展」页，账号菜单顺序为「个人资料 / 外部拓展 / 退出登录」。
- 外部拓展列表只保留「用途 / 最后使用 / 操作」，移除「状态」「可读账套」「全部删除」；外部拓展标签刷新后仍保留。
- 生成密钥后的配置提示词改为精简版，名称使用「财务数据」，不再附带额外连接验证或安全说明；MCP 地址按当前部署生成。
- 生产 `apiBase` 显式为 `https://acct.xins.live/api`，对应 MCP 地址为 `https://acct.xins.live/api/mcp`。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（本地，`PLUGIN_ENABLED=false`） | ✅ 全量通过，退出码 0 |
| 前端测试 | ✅ 316 passed / 0 failed |
| 前端 `pnpm run check` | ✅ 230 个文件通过 |
| 前端 build | ✅ 通过 |
| 文档三闸 | ✅ 目录、编号、引用全部通过 |
| 发布脚本沙箱演练 `bash deploy/tests/test_deploy.sh` | ✅ 242 / 242 |
| 产物洁净性与 SHA256 | ✅ 后端 397 / 前端 328 / 发布脚本 34 个成员；本地和生产机校验均通过 |
| GitHub Actions | ⚠️ 未作为发布闸门；本次按本地构建发布流程执行 |

### 生产验证

- 发布目录 `/www/wwwroot/acct.xins.live/.releases/20261104-161438`；前端切换到
  `releases/dist-4f0b9260c619-20261104-161438`，`runtime-config.js` 版本为 `4f0b9260c619`。
- `https://acct.xins.live/api/health` 返回 200；未认证 `/api/mcp` 返回 401，符合预期。
- 生产运行时配置为 `apiBase=https://acct.xins.live/api`、`assetBase=/`；`cwq-api` active。
- 生产前端构建中已确认配置提示词开头为「请帮我把这个加入到你当前的 MCP 配置：」，且不再包含已删除的尾注。

### 已知问题 / 限制

- 未创建生产 MCP 密钥，也未用生产密钥发起带鉴权的业务查询；仅验证服务端点、运行时配置和生产构建内容。

---

## 2026-11-04 · `98b4e8cd83d5` → 生产机 43.138.178.174（移除过期项目 Skill，将口径说明内置到 MCP）

**版本**：`98b4e8cd83d5`（分支 `master`，提交 `98b4e8cd83d578620bdc3e7b08f9449f24af980f`）
**产物**：本地构建，`dist-artifacts/release-98b4e8cd83d5/`；三份归档在本地与生产机均通过 SHA256 校验，manifest 的 SHA / ref / commit 一致
**发布结果**：✅ 成功，退出码 0（`/root/deploy-98b4e8cd83d5.exit`），日志 `/root/deploy-98b4e8cd83d5.log`
**schema**：未变，仍是 `0050_book_archive (head)`；迁移前数据库备份由发布脚本保留在 `.releases/` 下

### 改了什么

- 把旧说明中“口径要用大白话讲”的原则写入 MCP `instructions`：先说业务结论，再用用户听得懂的话解释范围；区分没查到付款、应付未付、未记账和期间无记录；明确结转口径差异，并要求金额、日期、凭证号以工具结果为准。
- 删除仓库里的 `.minimax/skills/cwq-accounting-mcp/`，README 改为说明 agent 从 MCP 服务本身获取使用和口径说明。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（本地，`PLUGIN_ENABLED=false`） | ✅ 100% 完成，退出码 0 |
| 前端测试 | ✅ 309 passed / 0 failed |
| 前端 `pnpm run check` | ✅ 229 个文件通过 |
| 前端 build | ✅ 通过 |
| 文档引用测试 `node --test tools/archdoc-refs.test.mjs` | ✅ 7 / 7 |
| 发布脚本沙箱演练 `bash deploy/tests/test_deploy.sh` | ✅ 242 / 242 |
| 产物洁净性与 SHA256 | ✅ 后端 397 / 前端 324 / 发布脚本 34 个成员；本地和生产机校验均通过 |
| 生产机 `--check-only` | ✅ 授权标记、目录、依赖与磁盘空间正常 |
| GitHub Actions | ⚠️ 未作为发布闸门；本次按本地构建发布流程执行 |

### 生产验证

- 发布目录 `/www/wwwroot/acct.xins.live/.releases/20261104-152329`；前端切换到
  `releases/dist-98b4e8cd83d5-20261104-152329`，`runtime-config.js` 版本为 `98b4e8cd83d5`。
- `cwq-api` active，`NRestarts=0`；公网和本机 `/api/health`、`/api/ready` 均返回 200；
  `periodic` / `reimburse` / `sharedcard` 均为 READY。
- 生产 MCP `server.py` 的 SHA256 与发布源一致；回退辅助脚本在发布后的应用目录存在。
- `alembic current` 为 `0050_book_archive (head)`。无需数据库迁移。
- 未使用生产 MCP 令牌做带权限的业务查询验收，也未创建临时令牌或写入业务数据。

### 已知问题 / 限制

- 发布启动器目录只解出了 `deploy.sh`，导致脚本早期提示回退辅助脚本未预装。正式归档包含该脚本，发布后随 `deploy/` 同步到应用目录且文件存在；本次没有待执行迁移，也没有触发回退。后续发布应在启动器目录一并解出 `deploy/scripts/`，让迁移前回退辅助脚本也可用。

---

## 2026-11-03 · `69a976235836` → 生产机 43.138.178.174（年度结转：新年度缺科目时按编码补齐）

**版本**：`69a976235836`（分支 `master`，提交 `69a976235836b304fb3e08d7c4d135cf4704a16d`）
**产物**：GitHub Actions `41623633253`（CI 构建后下载并校验；后端 396 / 前端 324 / 发布 34 个成员）
**发布结果**：✅ 成功，退出码 0（`/root/deploy-69a976235836.exit`），日志 `/root/deploy-69a976235836.log`
**schema**：未变，仍是 `0050_book_archive (head)`；迁移前备份 `.releases/20261103-192023/database-before-migration.sql`（24,658,159 字节）

### 改了什么

用户回头改往年账时会在旧年度新增或恢复科目。原来的年度结转只在「新年度还没有
科目表」时整份复制，新年度已有科目表就一个字不动 —— 旧年度后来补的科目在新年度
找不到，余额非零时整笔结转被拒，只能先手工建科目。

`copy_chart` 改成**补齐源年度有、目标年度缺的编码**：

- 同编码科目已存在就保留，用户在新年度改过的名称、方向、启停状态不覆盖；
- 新补的科目父指针按编码重连到目标年度那一行；
- 目标年度原本的末级科目一旦接上缺失的下级，同步把 `is_leaf` 置为非末级，
  否则期初/凭证校验会把它当成可记账明细。

结转流程改为无条件调用 `copy_chart` 补齐；补齐后仍有余额搬不过去才拒绝并列出差异。
测试从「编码对不上就拒绝」改成「缺编码自动补齐、已有设置不被覆盖、期初按编码承接」。

### 闸门

| 闸门 | 结果 |
|---|---|
| CI `41623633253` | ✅ 全部 7 个 job 通过 |
| 后端全量 pytest（CI） | ✅ **4206 passed / 136 skipped / 0 failed** |
| 前端测试 + 构建（CI） | ✅ **309 tests**（290 pass / 19 skip / 0 fail）；`npm run check` 229 个文件；build 成功 |
| 文档三闸（CI） | ✅ 目录链接 44 条、断链 0；段号契约全部命中 |
| 发布脚本沙箱演练（CI） | ✅ 通过 |
| 产物洁净性 | ✅ 无 AppleDouble / `.DS_Store` / `__pycache__`，`SHA256SUMS` 本地与生产机各校验一遍都通过 |
| 产物一致性 | ✅ `manifest.txt`：`sha=69a976235836`、`ref=master`、`commit` 与本次发布一致 |
| 发布前 `--check-only` 预演 | ✅ 通过（依赖、锁文件、磁盘 43G 正常），退出码 0 |

### 发布过程

发布脚本 7 步全部跑完（19:20:23 → 19:20:48，退出码 0）。发布目录
`/www/wwwroot/acct.xins.live/.releases/20261103-192023`，前端 `frontend/dist` →
`releases/dist-69a976235836-20261103-192023`，`runtime-config.js` 版本 `69a976235836`。

### 生产验证

- `cwq-api` active，`NRestarts=0`；内网与公网 `/api/health` 都是 200
- 2 个改动的后端文件（`app/accounting/periods.py`、`app/accounting/years.py`）在
  生产机的 sha256 与提交逐个一致
- `alembic current` = `0050_book_archive (head)`
- 三个插件 `periodic` / `reimburse` / `sharedcard` 均为 **READY**（发布后体检自带）
- 四个定时器在跑；磁盘剩余 43G
- 账务基线发版前后**逐项相同**：16 本账、11259 个科目、648 个期间、9698 张凭证、
  41441 条分录；借贷各 `424909522.71`，不平衡凭证 0；`archived=0`、
  `archive_hits=1`、`archive_at` 非空 1；发票批次 20 个，`PARSING` 0、`FAILED` 0

### 已知问题 / 限制

- 生产上**没有真的跑一次年度结转**：结转会写新年度科目、期间、期初与凭证，属于
  业务写入，验收要求不污染生产数据。这条路由 305 条年度/期间/结转/期初相关测试
  覆盖（其中 `test_book_year_isolation.py` 的两条直接钉本次行为），部署后的代码也
  逐个 sha256 核对过；真实结转的第一次验证要等下一次正常年度结账。
- 本次没有写入任何账簿数据。

---

## 2026-11-03 · `cde822ecf44c` → 生产机 43.138.178.174（发票合并挪进后台 + 科目面板分类复位）

**版本**：`cde822ecf44c`（分支 `master`，提交 `cde822ecf44c49235afca1f024da429482c68cf8`；含前一条 `cce4c54`）
**产物**：GitHub Actions `41621257316`（CI 构建后下载并校验；后端 396 / 前端 324 / 发布 34 个成员）
**发布结果**：✅ 成功，退出码 0（`/root/deploy-cde822ecf44c.exit`），日志 `/root/deploy-cde822ecf44c.log`
**schema**：未变，仍是 `0050_book_archive (head)`；迁移前备份 `.releases/20261103-185449/database-before-migration.sql`（24,660,960 字节）

### 改了什么

这一版装了两条：

1. **合并 PDF 也挪进后台任务**（`cde822e`，用户 2026-11-03 要求「彻底消除上传后的
   被迫等待时间」）。原先解析进了后台，合并还留在上传请求里：几十份 PDF 合成一份
   要几十秒，按钮一直转圈。现在上传请求只做落盘 + 建批次行就返回；多份文件先各自
   改成 `batch_{id}_srcN.pdf`，「原文件名 ↔ 暂存文件」写进一份小清单
   （`storage.write_sources`），后台任务 `process_batch` 照单合并、算页码来源、
   删清单与源文件，再解析、预览。合并结果先落库，解析失败时 `_mark_batch_failed`
   靠它找到并删掉原件。源文件在四条路上都清：合并完、合并失败、批次作废、
   服务重启收尾（`fail_interrupted_parses`）。
2. **科目面板每次打开都回到「全部」分类**（`cce4c54`，用户报的现象：第一行选了
   「负债」，点「增加凭证」接着记下一张，第一行还留在「负债」）。根因是同一条
   路由记录不重挂、分录行按下标做 key，`SubjectPicker` 是同一个实例。两条复位：
   开面板时（仅当面板原来收着）与这一格科目被清空时。

### 闸门

| 闸门 | 结果 |
|---|---|
| CI `41621257316` | ✅ 全部 7 个 job 通过 |
| 后端全量 pytest（CI） | ✅ **4205 passed / 136 skipped / 0 failed** |
| 前端测试 + 构建（CI） | ✅ **309 tests**（290 pass / 19 skip / 0 fail）；`npm run check` 229 个文件；build 成功 |
| 文档三闸（CI） | ✅ 目录链接 44 条、断链 0；段号契约全部命中 |
| 发布脚本沙箱演练（CI） | ✅ 通过 |
| 产物洁净性 | ✅ 无 AppleDouble / `.DS_Store` / `__pycache__`，`SHA256SUMS` 本地与生产机各校验一遍都通过 |
| 产物一致性 | ✅ `manifest.txt`：`sha=cde822ecf44c`、`ref=master`、`commit` 与本次发布一致 |
| 发布前 `--check-only` 预演 | ✅ 通过（依赖、锁文件、磁盘 43G 正常），退出码 0 |

### 发布过程

发布脚本 7 步全部跑完（18:54:49 → 18:55:14，退出码 0）。发布目录
`/www/wwwroot/acct.xins.live/.releases/20261103-185449`，前端 `frontend/dist` →
`releases/dist-cde822ecf44c-20261103-185449`，`runtime-config.js` 版本 `cde822ecf44c`。

### 生产验证

- `cwq-api` active，`NRestarts=0`；内网与公网 `/api/health` 都是 200
- 3 个改动的后端文件（`app/api/invoices.py`、`app/invoice/service.py`、
  `app/invoice/storage.py`）在生产机的 sha256 与提交逐个一致
- `alembic current` = `0050_book_archive (head)`
- 三个插件 `periodic` / `reimburse` / `sharedcard` 均为 **READY**（发布后体检自带）
- 四个定时器在跑；磁盘剩余 43G
- 账务基线发版前后**逐项相同**：16 本账、11259 个科目、648 个期间、9696 张凭证、
  41437 条分录；借贷各 `424867522.71`，不平衡凭证 0；`archived=0`、
  `archive_hits=1`、`archive_at` 非空 1；发票批次 20 个，`PARSING` 0、`FAILED` 0

### 已知问题 / 限制

- **没有在生产真的传一次多份 PDF** 去走「上传 → 后台合并 → 后台解析」：那会写批次与
  发票记录，验收要求是不污染生产数据。合并挪进后台这条路由新的单测
  （登记阶段只有源文件与清单，合并件要等后台任务跑完才出现）+ 现有 24 条上传接口
  测试覆盖，部署后的代码也逐个 sha256 核对过；真实链路的第一次验证要等下一次
  正常业务上传。
- 后台任务随进程消失：合并或解析到一半重启，遗留的 `PARSING` 批次会被
  `fail_interrupted_parses()` 标成 `FAILED`，源文件与清单一起清掉，用户需要重新上传。
- 本次没有写入任何账簿数据。

---

## 2026-11-03 · `8e8be6285c32` → 生产机 43.138.178.174（发票上传按钮：改成「上传」，成功即提示）

**版本**：`8e8be6285c32`（分支 `master`，提交 `8e8be6285c327495caaf248fe698ea001f1bae66`）
**产物**：GitHub Actions `41614888651`（CI 构建后下载并校验；后端 396 / 前端 325 / 发布 34 个成员）
**发布结果**：✅ 成功，退出码 0（`/root/deploy-8e8be6285c32.exit`），日志 `/root/deploy-8e8be6285c32.log`
**schema**：未变，仍是 `0050_book_archive (head)`；迁移前备份 `.releases/20261103-181331/database-before-migration.sql`（24,605,618 字节）

### 改了什么

纯前端一处界面（用户 2026-11-03 在生产页上批注）：

- 上传按钮文案从「上传并在后台解析」改成「上传」；
- 按钮**不再转圈**（去掉 `:loading="uploading"`），上传期间是禁用态 + 一句「上传中…」；
- 上传请求一返回就弹「上传成功，正在后台解析」，列表刷新挪到提示之后，
  不再占着按钮 —— 原来要先等 `loadAll()` 走完才提示，用户看着按钮像卡住了。

新增两条源码契约测试：按钮不得带 `:loading`、不得再出现旧文案；成功提示必须在
列表刷新之前。

### 闸门

| 闸门 | 结果 |
|---|---|
| CI `41614888651` | ✅ 全部 7 个 job 通过 |
| 后端全量 pytest（CI） | ✅ **4204 passed / 136 skipped / 0 failed**（本次没动后端） |
| 前端测试 + 构建（CI） | ✅ **305 tests**（286 pass / 19 skip / 0 fail）；`npm run check` 228 个文件；build 成功 |
| 文档三闸（CI） | ✅ 目录链接 44 条、断链 0；段号契约全部命中 |
| 发布脚本沙箱演练（CI） | ✅ 通过 |
| 产物洁净性 | ✅ 无 AppleDouble / `.DS_Store` / `__pycache__`，`SHA256SUMS` 本地与生产机各校验一遍都通过 |
| 产物一致性 | ✅ `manifest.txt`：`sha=8e8be6285c32`、`ref=master`、`commit` 与本次发布一致 |
| 发布前 `--check-only` 预演 | ✅ **这次真的跑到了**（包装脚本改成透传 `"$@"`）：依赖、锁文件、磁盘 43G 全部正常，退出码 0 |

### 发布过程

发布脚本 7 步全部跑完（18:13:31 → 18:13:56，退出码 0）：1/7 取 CI 产物 →
2/7 备份当前版本 → 3/7 解包新代码并按这一版的锁文件装依赖 → 4/7 备份数据库并执行迁移 →
5/7 切换代码与前端产物 → 6/7 重启服务 → 7/7 发布后体检。

发布目录 `/www/wwwroot/acct.xins.live/.releases/20261103-181331`，前端
`frontend/dist` → `releases/dist-8e8be6285c32-20261103-181331`，
`runtime-config.js` 版本 `8e8be6285c32`。

### 生产验证

- `cwq-api` active，`NRestarts=0`；内网与公网 `/api/health` 都是 200
- 4 个后端文件的 sha256 与提交逐个一致（本次后端没改，只是重新落了一遍）
- `alembic current` = `0050_book_archive (head)`
- 插件 `periodic` / `reimburse` / `sharedcard` 均为 **READY**（发布后体检自带这条检查）
- 四个定时器（scheduler-tick / scheduler-watchdog / backup / cert-expiry-check）都在跑；磁盘剩余 43G
- 账务基线：`books 16` / `subjects 11117` / `periods 636` / `archived 0` /
  `archive_hits 1` / `archive_at 非空 1` / 借贷相等 / 不平衡凭证 0；发票批次 20 个，
  `PARSING` 0、`FAILED` 0
- **两次快照之间唯一的差异是用户自己录了一张凭证**：voucher 10241「记0004」，
  18:13:26 由 `admin` 录入，借贷各 +10,000（凭证 9684→9685、分录 41413→41415、
  借贷各 424825852.87→424835852.87）。发布本身不写账务数据，发布后的第二份快照
  与第一份逐行相同，说明账没被发布动过
- 生产浏览器验收：重新加载 `acct.xins.live/#/vouchers/invoices`，按钮文案已是
  **「上传」**（不再是「上传并在后台解析」），不再是转圈的加载态；线上产物里
  搜得到新文案「上传成功，正在后台解析」，搜不到旧文案

### 已知问题 / 限制

- **没有在生产真的传一次文件**：那会写批次与发票记录。成功提示的时机与
  「上传中…」的禁用态由源码契约测试覆盖，线上只核对了文案与按钮形态。
- 上传请求本身仍然要等服务器落盘并合并 PDF（大文件几十秒），这段时间按钮是
  「上传中…」的禁用态，**不再是转圈**；要彻底消除这段等待，得把合并也挪到
  后台任务里 —— 这次没做。
- 本次没有写入任何账簿数据。

---

## 2026-11-03 · `afb9be85039b` → 生产机 43.138.178.174（发票批量上传：后台异步解析）

**版本**：`afb9be85039b`（分支 `master`，提交 `afb9be85039ba850e0c620d305696f3ec7315e5e`）
**产物**：GitHub Actions `41595724496`（CI 构建后下载并校验；后端 396 / 前端 325 / 发布 34 个成员）
**发布结果**：✅ 成功，退出码 0，7/7 步骤全部跑完（**这次没有落盘的发布日志文件**，见「已知问题」）
**schema**：未变，仍是 `0050_book_archive (head)`；迁移前备份 `.releases/20261103-154123/database-before-migration.sql`（24,463,363 字节）

### 改了什么

批量上传发票原来在 HTTP 请求里同步解析：几十上百页 PDF 的文字提取 + OCR +
判重全在请求里跑完，前端只能转圈等。这次把它改成后台异步：

- `POST /invoices/batches` 只负责把 PDF 合并成 `batch_{id}.pdf`、把批次写成
  `PARSING` 就返回；真正的解析由 FastAPI 后台任务 `service.process_batch` 在
  **独立数据库会话**里跑，失败写成 `FAILED`（原因放 `batch.message`）。
- 解析任务用 PostgreSQL advisory lock 防重复执行；服务启动时
  `service.fail_interrupted_parses()` 只收尾**没有活动锁**的遗留 `PARSING` 批次，
  不会跟正在跑的批次抢。
- 前端改成轮询批次详情（`GET /invoices/batches/{id}`，跳过 GET 缓存），解析中 /
  失败 / 可作废都有界面反馈，用户可以离开页面。

### 闸门

| 闸门 | 结果 |
|---|---|
| CI `41595724496` | ✅ 全部 7 个 job 通过 |
| 后端全量 pytest（CI） | ✅ **4204 passed / 136 skipped / 0 failed** |
| 前端测试 + 构建（CI） | ✅ **305 tests**（286 pass / 19 skip / 0 fail）；`npm run check` 228 个文件；build 成功 |
| 文档三闸（CI） | ✅ 目录链接 44 条、断链 0；段号契约全部命中 |
| 发布脚本沙箱演练（CI） | ✅ 通过 |
| 产物洁净性 | ✅ 无 AppleDouble / `.DS_Store` / `__pycache__`，`SHA256SUMS` 本地与生产机各校验一遍都通过 |
| 产物一致性 | ✅ `manifest.txt`：`sha=afb9be85039b`、`ref=master`、`commit` 与本次发布一致 |

### 发布过程

发布脚本 7 步全部跑完（退出码 0）：1/7 取 CI 产物 → 2/7 备份当前版本 →
3/7 解包新代码并按这一版的锁文件装依赖 → 4/7 备份数据库并执行迁移 →
5/7 切换代码与前端产物 → 6/7 重启服务 → 7/7 发布后体检。

发布目录 `/www/wwwroot/acct.xins.live/.releases/20261103-154123`，前端
`frontend/dist` → `releases/dist-afb9be85039b-20261103-154123`，
`runtime-config.js` 版本 `afb9be85039b`。

### 生产验证

- `cwq-api` active，`NRestarts=0`，重启后日志里没有 Traceback/ERROR；内网与公网
  `/api/health` 都是 200
- 4 个改动的后端文件（`app/api/invoices.py`、`app/invoice/service.py`、`app/main.py`、
  `app/models/invoice.py`）在生产机的 sha256 与提交逐个一致
- `alembic current` = `0050_book_archive (head)`
- 插件 `periodic 1.5.3` / `reimburse 1.4.0` / `sharedcard 2.3.2` 均为 **READY**
- 四个定时器（scheduler-tick / scheduler-watchdog / backup / cert-expiry-check）都在跑
- 磁盘剩余 43G；`cwq-api` 内存约 310MB（`MemoryCurrent` ≈ 331MB），两个 worker RSS 各约 180MB
- 发版前后账务基线**逐项相同**：15 本账、10836 个科目、612 个期间、9659 张凭证、
  41380 条分录；借贷各 `424836122.66`，不平衡凭证 0；`archived=0`、`archive_hits=1`、
  `archive_at` 非空 1、活动归档会话 0
- 发票批次：共 18 个（`COMMITTED` 9 / `DISCARDED` 6 / `PENDING` 3），
  **`PARSING` 0、`FAILED` 0**，没有卡住的批次
- 生产代码行为验收（只读）：把生产机上 11 个真实批次 PDF 直接交给生产代码
  `app.invoice.parser.parse_pdf_with_fallback` 跑，合计 **594 张发票全部解析成功**，
  全部走文本层（没有触发 OCR），单批 0.1~0.5 秒，无 parse_warning。
  脚本在 `/tmp` 下运行（`PYTHONDONTWRITEBYTECODE=1`），**不落库、不打印发票号**，
  临时文件已删除

### 已知问题 / 限制

- **没有在生产上跑一次真实的「上传 → 异步解析 → 制证」**：那会往生产库写批次和发票
  记录，验收要求是不污染生产数据。异步链路这次只验到「生产代码能正确解析真实
  PDF」这一层，上传接口、后台任务、轮询、作废这四段由 CI 的接口测试 + 并发测试覆盖，
  真实链路的第一次验证要等下一次正常业务上传。
- **计划中的 `--check-only` 预演没有生效**：包装脚本 `/root/run-deploy-afb9be85039b.sh`
  没有透传参数，命令直接执行了完整发布。发布本身仍按同一套 7 步闸门全跑完，
  没有跳过任何一步，退出码 0；但「先空跑一遍看看」这个预演实际上没发生。
- **这次没有生成 `/root/deploy-afb9be85039b.log` / `.exit`**：发布是在会话里前台执行
  的，输出留在当次终端里，机器上没有留底。往后的发布都应该把标准输出重定向到
  `/root/deploy-<sha>.log`。
- 后台解析任务随进程消失：服务重启时没有活动锁的 `PARSING` 批次会被标成
  `FAILED`，用户需要重新上传；大批量发票解析到一半重启会白跑一次。
- 本次没有写入任何账簿数据。

---

## 2026-11-03 · `1b9f1e0d3bcd` → 生产机 43.138.178.174（收起账套：顶栏显示账套名称）

**版本**：`1b9f1e0d3bcd`（分支 `master`，提交 `1b9f1e0d3bcda00397e841a035c5308e27943a03`）
**产物**：GitHub Actions `41592947422`（CI 构建后下载并校验；后端 396 / 前端 325 / 发布 34 个成员）
**发布结果**：✅ 成功，退出码 0（`/root/deploy-1b9f1e0d3bcd.exit`），日志 `/root/deploy-1b9f1e0d3bcd.log`
**schema**：未变，仍是 `0050_book_archive (head)`；迁移前备份 `.releases/20261103-151815/database-before-migration.sql`

### 修复

生产反馈：正查看收起账套时，顶栏账套下拉只显示裸 id（如 `7`），没有账套名。根因是下拉只渲染公开的 `store.books`，而当前收起账套只在 `store.archivedBooks` 里，`el-select` 找不到对应 option 的 label。

修复方式：把当前 `store.currentBook` 作为**唯一一个临时选项**并入顶栏下拉；已经在公开列表里就不重复。公开 `books` 列表和后端可见性不变。

做了两层测试：

- 纯函数：公开账套不重复，收起账套补到第一位且带名称；
- 源码契约：`MainLayout.vue` 的 option 来源必须是 `topBookOptions`，不能退回只读 `store.books`。

### 闸门

| 闸门 | 结果 |
|---|---|
| CI `41592947422` | ✅ 全部 7 个 job 通过 |
| 后端全量 pytest（CI） | ✅ **4202 passed / 136 skipped / 0 failed** |
| 前端测试 + 构建（CI） | ✅ **304 tests**（285 pass / 19 skip / 0 fail）；`npm run check` 227 个文件；build 成功 |
| 文档三闸（CI） | ✅ 目录 44 条、断链 0；51 项路线图终审通过 |
| 发布脚本沙箱演练 | ✅ CI 通过；本地专项前面已跑过 |
| 产物洁净性 | ✅ 无 AppleDouble / `.DS_Store` / 缓存，校验和自洽 |

### 生产验证

- `frontend/dist` → `releases/dist-1b9f1e0d3bcd-20261103-151815`；`runtime-config.js` 版本为 `1b9f1e0d3bcd`
- `cwq-api` active，`NRestarts=0`；`/api/health` 正常；三个插件均为 **READY**
- `alembic current` = `0050_book_archive (head)`
- 发版前后账务基线相同：15 本账、10836 个科目、612 个期间、9659 张凭证、41380 条分录；借贷各 `424836122.66`，不平衡 0
- 发版前后的收起状态也保持原样：`archived=0`、`archive_hits=1`、`archive_at` 非空 1、活动归档会话 1
- 生产浏览器打开 `/books`：12 本公开账套正常显示，顶栏账套名正常显示为「金龙」；新版资源版本正确
- 本次没有写入任何账簿数据

### 已知问题 / 限制

- 生产当前没有处于 archived 状态的账套，因此没有为了验收再制造一条归档记录；收起账套名称的显示由专项测试直接覆盖。
- “隐藏”仍是界面层语义，不是安全边界；专用归档路由仍可被开发者工具枚举。

---

## 2026-11-03 · `e329b1543258` → 生产机 43.138.178.174（收起账套：上下文不变量与退出收尾）

**版本**：`e329b1543258`（分支 `master`，提交 `e329b1543258c2b11c6138ba3ddeae05c54c26e9`）
**产物**：GitHub Actions `41589809054`（`cwq-deploy-e329b1543258c2b11c6138ba3ddeae05c54c26e9`，CI 构建后下载并校验）
**发布结果**：✅ 成功，退出码 0（`/root/deploy-e329b1543258.exit`），日志 `/root/deploy-e329b1543258.log`
**schema**：**未变** —— 仍是 `0050_book_archive (head)`。发布脚本仍先备份数据库：`.releases/20261103-144847/database-before-migration.sql`（24M）

### 审查与修复

这轮审查 `faf5f4c`、`d095a38` 两笔收起机制提交，修掉 4 个会在真实使用中暴露的问题：

| 问题 | 修复 |
|---|---|
| 公开 `/api/bootstrap` 会把正在查看的收起账套和期间顶回公开账套 | 收起态下只刷新公开 `books`、归档数量与用户信息，保留当前 `bookId/periodId` |
| 会话到期或 403 后只换了 `bookId`，用户仍停在旧数据路由 | `archiveExitPending` 驱动 `MainLayout` 关闭当前数据页标签并 `replace` 到账套管理 |
| VIEWER 能看到收起账套但看不到「放回列表」 | 「放回列表」只按收起态显示，不再按写权限过滤（它只改自己的显示状态） |
| 收起列表内改名、删除、初始化后只刷新公开列表 | 重新拉 `/api/books/archived`；当前账套被删时落到下一本，没有剩余则退出收起态 |

另外补了 `tools/uitest/serve_dist.mjs` 的静态路径逃逸校验，并在 `ARCHITECTURE.md` 写明收起态的四条上下文不变量。回归测试集中在 `frontend/tests/book_list_slot.test.mjs`。

### 闸门

| 闸门 | 结果 |
|---|---|
| CI `41589809054` | ✅ 全部 7 个 job 通过 |
| 后端全量 pytest（CI） | ✅ 收集 **4338** 条；**4202 passed / 136 skipped / 0 failed** |
| 前端测试 + 构建（CI） | ✅ 304 tests（285 passed / 19 skipped / 0 failed）；`npm run check` 227 个文件；build 成功 |
| 文档三闸（CI） | ✅ 目录 44 条、断链 0；段号反向测试 7/7 |
| 发布脚本沙箱演练（本地） | ✅ **242 / 242**；CI 同 job 通过 |
| Docker 构建（CI） | ✅ 通过，迁移文件在镜像内 |
| 插件安装与授权浏览器演练（CI） | ✅ 通过 |
| 产物洁净性 | ✅ 后端 396 / 前端 326 / 发布 34 个成员；无 AppleDouble、缓存或校验和异常 |
| 目标机只读体检 `deploy.sh --check-only` | ✅ 通过（授权标记、依赖、磁盘 43G） |
| 生产发布 | ✅ 7/7 步完成，退出码 0 |

### 生产验证

- 发布目录：`/www/wwwroot/acct.xins.live/.releases/20261103-144847`；
  `frontend/dist` → `releases/dist-e329b1543258-20261103-144847`；
  `runtime-config.js` 版本为 `e329b1543258`
- `cwq-api` active，`NRestarts=0`；`/api/health` 正常；插件 `periodic` / `reimburse` / `sharedcard` 均为 **READY**
- `alembic current` = `0050_book_archive (head)`
- 发版前后账务基线**逐字相同**：15 本账、10836 个科目、612 个期间、9659 张凭证、41380 条分录；
  借贷合计各 `424836122.66`，不平衡凭证 0
- 发布前后收起状态未变：`archived=0`、`archive_hits=0`、`archive_at` 非空 0、活动归档会话 0
- 生产浏览器实测：`https://acct.xins.live/#/books` 正常打开并显示当前用户的 12 本公开账套；未出现「隐藏/归档」字样
- 本次没有写入任何账簿数据，也没有为了测试而收起真实账套

### 已知问题 / 限制

- **“隐藏”仍是界面层语义，不是安全边界。** `/api/books/archived`、`/api/books/archive-session` 等专用路由可被开发者工具枚举；任何本来就有该账套授权的用户，仍可主动开会话查看。它挡的是误触和日常干扰，不挡有意访问。
- 本次生产只验证了发布后页面与数据状态；**没有在真实账套上执行“收起 → 到期 → 放回”全链路**，以免改动生产排序/归档状态。该链路由前端专项测试、后端全量测试和 d095 发布时的生产演练覆盖。

---

## 2026-11-03 · `d095a3825a84` → 生产机 43.138.178.174（账套：可按人收起，收起的那批另走一条查看通道）

**版本**：`d095a3825a84`（分支 `master`，提交 `d095a3825a84bab0f4d3d90c2452534cbd9787e3`）
**产物**：本地出（`dist-artifacts/release-d095a3825a84/`，五个文件；打包时 `COPYFILE_DISABLE=1`）
**发布结果**：✅ 成功，退出码 0（`/root/deploy-d095a3825a84.exit`），日志 `/root/deploy-d095a3825a84.log`
**schema**：**变了** —— `0049_bank_statement_review_set` → `0050_book_archive`（head）。
迁移前已备份：`.releases/20261103-120853/database-before-migration.sql`

### 上了什么

| 内容 | 提交 |
|---|---|
| 账套可按人**收起**：收起的账套从 `GET /api/books`、`/api/bootstrap`、`/auth/me` 里真的消失（服务端省略，不是前端过滤）；要看得凭一条有时限的会话，会话没开或已过期则数据接口回 403 + 机器可读 code，前端据此静默退回公开列表 | `faf5f4c` |
| 前端：收起的那批走单独一条查看路径，空闲一段时间自动退回；切到没收着的账时那条会话就地作废 | `d095a38` |

计数与归属判定放在服务端（`app/accounting/archive.py`）：归属由客户端上报、服务端按位移独立核对
（一次拖拽会让区间内每本的下标都变，按下标数会把好几本一次性刷进来）；计数与排序落库同事务，
存不住就不计数。作用域是「这一行」—— 状态挂在 `sys_user_book` 上，别人的账套列表不受影响。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（本地，`PLUGIN_ENABLED=false`） | ✅ 退出码 0，**4338 条 / 0 失败 / 0 错误 / 10 跳过** |
| 前端 `node --test` | ✅ **304 tests / 304 passed / 0 failed** |
| 前端 `npm run build` | ✅ 通过 |
| 前端 `npm run check` | ✅ 通过，227 个文件 |
| 文档三闸（regroup / toc / refs + refs 用例） | ✅ 全绿：regroup 后 ARCHITECTURE.md 逐字未变；目录 0 断链；段号契约成立；refs 用例 7 passed |
| 发布脚本沙箱演练 `deploy/tests/test_deploy.sh` | ✅ **242 / 242** |
| 产物洁净性 `tools/check-artifact-clean.py` | ✅ 无 AppleDouble / `.DS_Store` / 编译缓存；manifest 与校验和自洽（后端 396 / 前端 325 / 发布 34 个成员） |
| 产物校验和（本地 + 目标机各一次） | ✅ 三个 tarball 全 OK |
| 目标机只读体检 `deploy.sh --check-only` | ✅ 通过（目标机授权标记、依赖就绪、磁盘 43G） |
| `docker build` | ⚠️ **本次未跑** —— 离线环境装不了依赖；不影响本次发布（产物不走镜像） |
| CI 全量 workflow | ⚠️ **本次未作为闸门** —— 2026-11-01 起产物在本地出，CI 是独立复核，不阻塞发布 |
| 生产浏览器实测 | ✅ 见下 |

### 生产验证

- 发布目录：`/www/wwwroot/acct.xins.live/.releases/20261103-120853`；
  `frontend/dist` → `releases/dist-d095a3825a84-20261103-120853`；
  `runtime-config.js` 版本为 `d095a3825a84`
- `cwq-api` active，`NRestarts=0`，`/api/health` 正常；
  插件 `periodic` / `reimburse` / `sharedcard` 均为 READY
- `alembic current` = `0050_book_archive (head)`；四个新列
  （`sys_user_book.archived` / `archive_hits` / `archive_at`、`sys_user.archive_until`）都在
- 发版前后账务基线**逐字相同**：15 本账、10836 个科目、612 个期间、9659 张凭证、41380 条分录；
  借贷合计各 `424836122.66`，不平衡凭证 0；凭证状态 `POSTED 7947 / UNPOSTED 1712`
- **接口层**（管理令牌，测试后已删除令牌文件）：
  - 阈值下发 → `{"tap_count":3,"tap_window_ms":1500,"tap_min_gap_ms":120,"session_seconds":600}`
  - 无会话读那一批 → 403 `{"detail":{"code":"ARCHIVE_SESSION_EXPIRED"}}`；开会话 → 200；关会话 → 再读又 403
  - 触发链路：连续 5 次排序提交 → 第 5 次 `archived_count=1` → 默认列表 12 → 11 本且不含它 →
    开会话后那一批里有它 → 关会话后访问它 → 403（同一个 code）
- **浏览器实测**（用户自己的登录会话，in-app browser）：
  - 账套管理页显示 **11 个账套**（收起的那个不在里面）—— 服务端省略在真实界面上生效
  - 连点「回到首页」后进入那一批：**1 个账套**、**排序提示消失**（拖拽已停用）、每本带「放回列表」
  - 点「放回列表」→ 回到 **12 个账套**、排序提示恢复
- 测试期间**没有写任何账**（只读页面 + 排序与归档标记，全部已还原）
- 测试后已还原：磁贴顺序逐字回到 `[12, 7, 15, 13, 14, 11, 16, 17, 24, 27, 26, 28]`；
  归档列表为空；`archived` / `archive_hits` / `archive_at` 三个列全部清零
- 临时目录 `/root/cwq-release-d095a3825a84` 已清理；发布目录、备份、日志保留

### 已知问题 / 限制

- **仓库已从 public 改为 private**（用户 2026-11-03 决定）。在转私有之前推上去的两个 commit
  （共享卡 2.3.2 与一批探针脚本）曾经有一段时间是公开可见的 —— 它们与本机制无关。
- **MCP 整体豁免**（用户明确决定）：MCP 服务与个人资料页的 MCP 令牌卡片**一行未改**，
  收起的账套对 MCP 仍然完全可见。这条是划出的边界，不是 bug。
- **打印图片接口无鉴权**（已知例外，本次不改）：`GET /api/print/invoices/{batch_id}/{name}`
  不做账套授权校验。它泄露的是**已知 URL 对应的图片**、不是账套清单，与本机制的威胁模型不重合；
  加鉴权会打死打印功能（图片由 `<img>` 加载，带不了 Authorization 头）。
- **连点手势无法用浏览器自动化复现**：浏览器工具每一次点击的运行时开销约 550ms，
  加上模型往返，三次点击落在 1.5 秒窗口之外；反过来一次 `triple_click` 的三次点击间隔远小于
  120ms 的最小间隔，**按设计就要被忽略**（它挡的是操作系统级的误触多击）。本次生产实测是
  手工节奏点出来的；判定逻辑本身由前端单测逐条钉住（窗口 / 最小间隔 / 跨页清零 / 空列表无动作）。
- **`reports.py` 的 11 个写端点走手工 `UserBook` 查询**，不经 `deps.py::_link_or_403` ——
  本次已单独补上闸门，但这是一处**结构性缺口**：以后再有端点走手工查询，同样要记得补。

---

## 2026-11-03 · `c04a3796de6c` → 生产机 43.138.178.174（明细账：子科目范围可框到任意一级，起止必须同级）

**版本**：`c04a3796de6c`（分支 `master`，提交 `c04a3796de6c1ea5ec5a0732a9ccfb1d1f47b2ff`）
**产物**：本地出（`dist-artifacts/release-c04a3796de6c/`，五个文件；打包时 `COPYFILE_DISABLE=1`）
**发布结果**：✅ 成功，退出码 0（`/root/deploy-c04a3796de6c.exit`），日志 `/root/deploy-c04a3796de6c.log`
**schema**：未变（`0049_bank_statement_review_set`，head）—— 这次**没有一条新迁移**

### 上了什么

| 内容 | 提交 |
|---|---|
| 明细账「子科目范围」**可框到任意一级**：每一级子科目都在下拉里（按上级科目分组），起止两端必须落在同一支；框到第三级时，中间那层的小计仍留在树上，范围外的兄弟与期初一个都不进来 | `d28da76` |
| 顺带修掉一条 CI 演练断言（插件资产的缓存口径跟回源站口径）—— **不进产物**（`tools/` 不在三个 tarball 里）、不改产品行为 | `c04a379` |

用户 2026-11-03 批注：「明细账子科目只支持到2级科目，那我想查更详细的范围怎么办？要更细一些，每一级子科目都要可选，但是起始和截止要处于同一级。」

以前这一栏只列所选科目的**直接下级**：要看三级科目只能先把「科目」切到那个二级科目去，父科目一换，整本账的上下文跟着变了。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（本地，干净 worktree @c04a379，`PLUGIN_ENABLED=false`） | ✅ 退出码 0（`-q` 与 pytest.ini 里的 `-q` 叠成 `-qq`，所以没打印计数行；计数以 CI 那次为准） |
| 后端全量 pytest（CI run 41556536438，同一提交） | ✅ 4179 passed / 121 skipped / 0 failed |
| 前端 `node --test`（同一提交） | ✅ 303 tests / 284 passed / 19 skipped / 0 failed |
| 前端 `npm run check` | ✅ 通过，225 个文件 |
| 前端 `npm run build` | ✅ 通过（产物里的 `index-CFZksQzh.js` 与本地构建逐字同名） |
| 文档三闸（regroup / toc / refs + refs 用例） | ✅ 全绿：regroup 后 ARCHITECTURE.md 逐字未变；目录 0 断链；段号契约成立；refs 用例 7 passed |
| 发布脚本沙箱演练 `deploy/tests/test_deploy.sh` | ✅ 242 / 242 |
| 产物洁净性 `tools/check-artifact-clean.py` | ✅ 无 AppleDouble / `.DS_Store` / 编译缓存；manifest 与校验和自洽（后端 394 / 前端 324 / 发布 34 个成员） |
| CI 全量 workflow（run 41556536438） | ⚠️ **6 / 7 绿**：`build-artifacts` **假红** —— `OUT="dist-artifacts"` 只写在「打包产物」那一步的 shell 里，每个 `run:` 是独立的 shell，于是下一步的 `$OUT` 是空的，洁净性检查查的是**仓库根目录**，报「❌ . 里没有 .tar.gz」。本次产物按 §11.19.5 **本地出**，不受影响；这个红灯随后单独修（见「已知问题」） |
| 生产浏览器实测 | ✅ 见下 |

### 生产验证

- 发布目录：`/www/wwwroot/acct.xins.live/.releases/20261103-092752`；
  `frontend/dist` → `releases/dist-c04a3796de6c-20261103-092752`；
  `runtime-config.js` 版本为 `c04a3796de6c`
- `cwq-api` active，`NRestarts=0`，`/api/health` 正常；
  插件 `periodic` / `reimburse` / `sharedcard` 均为 READY
- 发版前后账务基线**逐字相同**：15 本账、10836 个科目、612 个期间、9659 张凭证、41380 条分录；
  借贷合计各 `424836122.66`，不平衡凭证 0；凭证状态 `POSTED 7947 / UNPOSTED 1712`
- 发版前库备份：`.releases/20261103-092752/database-before-migration.sql`（24,275,964 字节）
- **生产浏览器实测**（用户自己的登录会话，in-app browser）：
  - 账套「泉州星悦荟商业管理有限公司」→ 科目 `5001 主营业务收入` → 子科目范围下拉**同时列出两级与三级**
    （4 个分组：`主营业务收入` 4 项 / `物业管理费` 52 项 / `停车场收费` 1 项 / `场地租赁费` 1 项，共 58 项 = 全部下级）
  - 起始挑三级「一八供应链（泉州丰泽）有限公司」→ 截止**自动跟到同一支**（50010103 至 50010103），
    后端没有 400，URL 带回 `subFrom=50010103&subTo=50010103`
  - 截止改成同组另一个三级「深圳市易仓科技有限公司」→ 页眉 `50010103 至 50010105`，
    表里只有 `5001` / `500101` / `50010103` / `50010104` / `50010105`，
    **范围外的兄弟一个都没进来**：父科目累计显示 `20,750.50`，
    而 500101 全部三级的合计是 `157,603.97` —— 差的 `136,853.47` 正是范围外那些
  - 测试期间**没有写任何账**（只读页面）
  - 控制台零报错；测试完把页面还原成用户原来的 `1002 银行存款`
- 临时目录 `/root/cwq-release-c04a3796de6c` 已清理；发布目录、备份、日志保留

### 已知问题 / 限制

- **CI 的 `build-artifacts` job 假红**（2026-11-03 查清）：`$OUT` 的作用域问题，
  上面的产物洁净性检查因此**从来没有在 CI 上真正查过产物**（它查的是仓库根目录，
  永远没有 tar.gz，所以永远是红的）。修法是工具侧的小改动（把 `OUT` 提到 job 级 `env:`，
  并让洁净性工具的空参数落回文档里写明的默认目录），**不进产物、不影响这一版**，
  修完另起一次提交。
- 这一版**没有**验证到「四级科目」：生产库里最深的是四级的（book 11 有 578 个四级科目），
  但那本账的 `1002` 下面只有两级，没法在同一棵树上框到四级；
  三级的路径已经验证过，四级走的是同一段代码（`buildRangeGroups` 递归）。
- 本地跑后端全量要显式 `PLUGIN_ENABLED=false`（本机 `backend/.env` 里是 `true`，
  会让所有要起 app 的用例在 lifespan 里报 `INVALID_WORKER_CONFIGURATION`）—— 与本次改动无关。

## 2026-11-02 · `43b88618efe6` → 生产机 43.138.178.174（凭证：删除键守小数模式 + 填制页换期间跳凭证列表）

**版本**：`43b88618efe6`（分支 `master`，提交 `43b88618efe6521082b9452496f6d1bae30f35ef`）
**产物**：本地出（`dist-artifacts/release-43b88618efe6/`，五个文件；打包时 `COPYFILE_DISABLE=1`）
**发布结果**：✅ 成功，退出码 0（`/root/deploy-43b88618efe6.exit`），日志 `/root/deploy-43b88618efe6.log`
**schema**：未变（`0049_bank_statement_review_set`，head）—— 这次**没有一条新迁移**

### 上了什么

| 内容 | 提交 |
|---|---|
| 金额格的删除键（退格 ⌫ 与前删 Delete）**都**守小数模式：光标压在角位那一头时**只删十分位那一位**，小数点留着、**还留在小数模式里**；再按一次才退出（连小数位一起抹掉） | `43b8861` |
| 填制凭证页（`voucher-new` / `voucher-edit`）换期间 → **直接跳到该期间的凭证列表**；别的页（账簿、报表、科目表…）照旧留在原页 | `43b8861` |

上一版（`190b510`）只把「要按两次才退出小数模式」做在**前删键**（Delete）上。退格（macOS 的 ⌫，人嘴里的「删除键」）走的是老规矩「小数点前那一下连小数位一起抹掉」：`0.35` 按一下退格直接变 `0`，小数模式当场退出 —— 这就是用户 2026-11-02 第二次报「还是没有防退出机制，随随便便就退出小数输入模式」的原因。

顺带修掉退格在角位那头的另一个坑：浏览器默认删的是**光标前头**那一位 —— 那是小数点，`200.00` 会变成 `20000`（金额凭空大一百倍）。现在那一位是**明确删掉角位的数字**，点不丢。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（本地，`-n 6`） | ✅ 退出码 0：4295 passed / 10 skipped / 0 failed（跑的是**当前工作区**，还带着上一轮共享卡 2.3.2 的未提交 WIP；`43b8861` 只动前端与 tools，后端代码与 `6ef2741` 之后逐字相同） |
| 前端 `node --test`（同一提交） | ✅ 302 passed / 0 failed / 0 skipped |
| 前端 `npm run check` | ✅ 通过，223 个文件 |
| 前端 `npm run build` | ✅ 通过 |
| 文档三闸（regroup / toc / refs + refs 用例） | ✅ 全绿 |
| 发布脚本沙箱演练 `deploy/tests/test_deploy.sh` | ✅ 242 / 242 |
| `tools/uitest/ui_voucher.mjs`（本地浏览器） | ✅ 新增 8 条断言全过；剩余失败项与**改动前基线完全一致**（科目树数据差异 + 自动保存，属本机环境性失败） |
| 变异验证 | ✅ 把 AmountGrid 的改动 stash 掉重跑，新断言失败（`Backspace … 实际 "0"，期望 "0.5"`）→ 断言真的钉住了这个 bug |
| CI 全量 workflow / `plugin-browser` job | ⚠️ **未跑**（本地闸门全过，GitHub 侧没有本次的绿灯记录） |
| 生产浏览器实测 | ✅ 见下 |

### 生产验证

- 发布目录：`/www/wwwroot/acct.xins.live/.releases/20261102-230111`；
  `frontend/dist` → `releases/dist-43b88618efe6-20261102-230111`；
  `runtime-config.js` 版本为 `43b88618efe6`
- `cwq-api` active，`NRestarts=0`，`/api/health` 正常；
  插件 `periodic` / `reimburse` / `sharedcard` 均为 READY
- **生产浏览器实测**（用户自己的登录会话，in-app browser）：
  - `0.35` + 光标在角位 → ⌫ → **`0.5`**（十分位删掉、小数点还在、模式还在）→ 再 ⌫ → **`0`**（退出模式）
  - `0.35` → **点角位那一格**（光标落到 3）→ ⌫ → **`0.5`** → 再 ⌫ → **`0`**
  - 敲 `.` + `35` → 光标回到角位 → ⌫ → **`0.5`** → 再 ⌫ → **`0`**
  - 填制凭证页顶栏「9 月」→ 选「1 月」→ **路由跳到 `#/vouchers`**，列表按 **2026-01** 列出（记0026…记0008）；
    再从列表页把月份切回「9 月」，**留在列表页没乱跳**（只在填制页跳）
  - 测试期间**没有写任何账**：只在借方格里敲数、没选科目，自动保存被「第 N 行还差会计科目」挡在写库之前
- 发版前后账务基线逐字相同：15 本账、10836 个科目、612 个期间、9528 张凭证、40939 条分录；
  借贷合计各 `422009193.30`，不平衡凭证 0；凭证状态 `POSTED 7947 / UNPOSTED 1581`
- 发版前库备份：`.releases/20261102-230111/database-before-migration.sql`
  （24,097,126 字节，`db_backup.err` 为空）
- 临时目录 `/root/cwq-release-43b88618efe6`（连同上一版的 `/root/cwq-release-190b51080b42`）已清理；
  发布目录、备份、日志和回滚材料保留
- 生产新资源：`MainLayout-CEw2XJoe.js`、`VoucherEdit-BNVAexZh.js`（与本地产物一致）；
  旧 bundle 里的 19 条 `Object prototype may only be an Object or null` 是**旧代码**的 ElMessage bug，
  新 bundle 零报错

### 已知问题 / 限制

- 「金额超位：小数只到分」提示**不再弹**（用户明确要求去掉），超出的位数**静默丢弃**：
  小数位是「两位一格的窗口」，敲满再敲顶掉最前面那一位。
- **粘贴小数不享受「从后往前顶」**（有意为之）：粘 `0.3567` 得 `0.35` —— 粘的人要的是截断，不是覆盖。
  键盘接着敲才是从后往前顶。
- 中间**插入**的数字仍按插入语义（插进去的那一位得留住），不是从后往前顶。
- 角分两位是**显示时补出来的 `00`**，框里未必有那个小数点 —— 所以点角分那一段才会「armed」进小数模式。
- 后端 pytest 在本机要显式注入 supervisor 的三个环境变量
  （`CWQ_PLUGIN_GENERATION` / `CWQ_PLUGIN_STARTED_AT` / `CWQ_PLUGIN_EXPECTED_WORKERS`），
  否则本机 `.env` 里的 `PLUGIN_ENABLED=true` 会让**所有**要起 app 的用例在 lifespan 里报错
  （`INVALID_WORKER_CONFIGURATION`）—— 与本次改动无关，是本机 `.env` 与 CI 的差别。

## 2026-11-02 · `190b51080b42` → 生产机 43.138.178.174（凭证：金额格小数位改成「两位一格的窗口」+ 发票「入账时间」）

**版本**：`190b51080b42`（分支 `master`，提交 `190b51080b42ced50cb65d5c1db7457f7dafb824`）
**产物**：本地出（`dist-artifacts/release-190b51080b42/`，五个文件；打包时 `COPYFILE_DISABLE=1`）
**发布结果**：✅ 成功，退出码 0（`/root/deploy-190b51080b42.exit`），日志 `/root/deploy-190b51080b42.log`
**schema**：未变（`0049_bank_statement_review_set`，head）—— 这次**没有一条新迁移**

### 上了什么

这一版上了三个提交（`c43d5009f7dc` 之后、这一版之前攒下的）：

| 内容 | 提交 |
|---|---|
| 金额格的**小数位改成「两位一格的窗口」**：末尾接着敲时从后往前顶（敲 `0.3567` 得 `0.67`，不是 `0.35`）；点角分那一段、或敲「.」，立刻进小数模式，下一个数字直接落角位；小数模式里按删除键先删角位那一位、**还留在模式里**，再按一次才退出 | `190b510` |
| 发票预览的摊开行里加「**入账时间**」：默认就是开票时间（与过去完全一样）；改成自定义日期后，凭证日期、判重期间、科目搬过去的年度一起跟着走；只重算这一张；日期落在没开立或已结账的期间里只标红这一张、不整批回滚 | `6ef2741` |
| 顺带修掉一个把整条输入打断的老 bug：Element Plus 的 `ElMessage.warning(text, opts)` 第二个参数是 Vue 的 appContext（不是选项），传对象进去会在挂载时抛「Object prototype may only be an Object or null」—— **金额格的超位提示从来没弹出来过**，而且第三次小数位一敲，整个 `onInput` 被这条报错打断，值都改不动 | `190b510` |

### 闸门

| 闸门 | 结果 |
|---|---|
| 前端 `node --test`（同一提交） | ✅ 通过 |
| 前端 `npm run check` + `npm run build` | ✅ 通过 |
| 文档三闸 | ✅ 全绿 |
| 发布脚本沙箱演练 `deploy/tests/test_deploy.sh` | ✅ 242 / 242 |
| `tools/uitest/ui_voucher.mjs`（本地浏览器） | ✅ 新增断言全过 |
| 后端全量 pytest（同一提交，含 `6ef2741` 的 `test_invoice_book_date.py`） | ✅ 退出码 0 |
| CI 全量 workflow | ⚠️ **未跑** |
| 生产浏览器实测 | ✅ 见下 |

### 生产验证

- 发布目录：`/www/wwwroot/acct.xins.live/.releases/20261102-222632`；
  `frontend/dist` → `releases/dist-190b51080b42-20261102-222632`
- `cwq-api` active，`NRestarts=0`，`/api/health` 正常；
  插件 `periodic` / `reimburse` / `sharedcard` 均为 READY
- **生产浏览器实测**：小数从后往前覆盖（`0.3567` → `0.67`）、点角分直接进小数、敲「.」立即进小数、
  不再弹「金额超位：小数只到分」、不再自动补 0 把数翻十倍
- 发版前后账务基线逐字相同：15 本账、10836 个科目、612 个期间、9528 张凭证、40939 条分录；
  借贷合计各 `422009193.30`，不平衡凭证 0；凭证状态 `POSTED 7947 / UNPOSTED 1581`
- 发版前库备份：`.releases/20261102-222632/database-before-migration.sql`
  （24,096,709 字节，`db_backup.err` 为空）
- 临时目录 `/root/cwq-release-190b51080b42` 已清理（与 `43b88618efe6` 那一版一起清的）

### 已知问题 / 限制

- **「删除键要按两次才退出小数模式」当时只做在前删键（Delete）上**，退格（macOS 的 ⌫）没做 ——
  用户当场就报了「还是没有防退出机制」，`43b88618efe6` 那一版补上（退格与前删同一件事）。
- 那一版之后「小数位被顶掉」是从后往前**顶**（敲满再敲顶掉最前面那一位），
  但**粘贴**小数仍按截断 —— 这是有意留的取舍，不是漏做。
- 本次**没有**在生产浏览器里实测发票「入账时间」那条（用户没提，生产数据也没动）。

## 2026-11-02 · 修订版表格再次覆盖生产核对关系（560 组）

**输入**：`/Volumes/KIOXIA/home/Downloads/周宇翔_凭证级对账单_修订版.xlsx`
（md5 `a101e7039c2f6a797178a3ce9fc2e495`，383,244 字节，12:34 更新）
**上一版**：`~/Documents/周宇翔_凭证级对账单_修订版.xlsx`
（md5 `e1ff3fc4b783818c5e7135fcd3b90c48`，402,433 字节）—— **用户更新了关联数据**
**结果**：✅ 成功。**撤销 1 组 / 新建 4 组 / 失败 0**
**插件**：未动，仍是 2.3.2（digest `f811be57e9f4…`）—— **本次只改数据，不发版**

### 怎么做的

表格 → 生产组件的映射（本地重算，不靠记忆）：

| 映射 | 规则 | 命中率 |
|---|---|---|
| 银行流水 | (收付时间, 方向, 原始流水金额) | **1436 / 1436**，且键在 2153 笔里唯一 |
| 账面分录 | (账套, 凭证期间, 凭证号, 方向, 金额=凭证金额) | 604 组**全部唯一命中**（初判有 221 组歧义，按金额消解后归零） |

分组三类，**每类都用生产现状交叉验证过**：

- **普通组**：一条分录 + 若干流水，金额闭合。
- **季付组**：同一笔流水分摊给多条分录（表里「分摊份数」> 1），合成一组。
- **跨账套组**：优尚侧流水是毛额，差额归另一本账 —— 按表里「差额构成」sheet 的
  说明解析出差额账套，再在生产上按 (账套, 方向, 金额=差额) 唯一找到那条分录补进去。
  本次补录 **10 组**（小酒馆 4,000 / 8,600 / 3,500 / … ），与生产既有跨账套组完全同构。

**比对结果**：表重建 **560 组** vs 生产 **557 组** → **完全一致 556**、
**需撤销 1**、**需新建 4**（另 1 项金额不闭合，已剔除，见下）。

### 改了什么

**撤销 1 组**（优尚 2026-07 记0001《7月收入》13,095.41，9 笔流水）——
这组里有一笔放错了月份。

| 新组 | 账面 | 流水 |
|---|---|---|
| 优尚 2026-07 记0001《7月收入》13,095.41 | entry 27764 | 9 笔，含 **2026-08-09 16:01:54 陈\* 5,000**（顶替原来那笔） |
| 优尚 2026-06 记0001《6月收入》7,681.33 | entry 27725 | 3 笔，含 **2026-07-11 18:56:52 陈\* 5,000**（挪过来了） |
| 优尚 2026-09 记0004《9月租金》8,800 | entry 27874 | 2026-09-13 吴加\* 汇款汇出 |
| 优漫 2026-09 记0003《9月租金》4,800 | entry 26377 | 2026-09-21 陈章\* 转账 |

前两笔是**同一笔 5,000 的月份归位**（表里「同额循环分录时序倒置」那一类修订）：
原来记在 7 月收入，现在按「当月付当月」归到 6 月收入。后两笔是表里**新增的 9 月租金配对**
（8 月那三笔「账面已补记」的租金本来就在生产上，本次没动）。

### 生产复核

- 注册表仍是 2.3.2 / `f811be57e9f4…` / `desired_enabled=t`；当前 generation `3430c5b0…`
  两个 worker `LOADED`、摘要唯一；`/api/health` 200
- `recon` 表：GROUP **560** / HISTORY **674** / CLAIM **2,026** / OWNER 1
- 工作台模型：**560 组生效、`stale` 0**，覆盖 **1392 笔银行流水 / 612 条分录**、
  合计 **7,222,998.02**
- **逐组复核**：把生产现状与表重建结果逐组比对 —— **完全一致 560，表多出 0、生产多出 0**
- 浏览器实测（生产页）：
  - `2026-09-13 吴加* 汇款汇出 −8,800` → 已核对 · **优尚**（单账套组只写那一本）
  - `2026-07-11 陈* 汇款汇入 +5,000` → 已核对 · **优尚**，详情「已连接的账面资金线」
    = **优尚 · 2026-06-30 记0001 · 7,681.33《6月收入》**（月份归位生效）
- 表里「月度收入差额待确认」的五张凭证（优境 2026-07、优漫 2026-07/08、
  非常城市 2026-07/08）**表自己就没配对**，生产上保持未核对 —— 与表一致

### 剔除的那一项（仍未决）

**非常城市 2025-02-05 季付 62,300**：表里只分摊 2 个月 **41,600**（2025-01 无对应凭证），
账面 41,600 ≠ 银行 62,300，**差 20,700 不闭合**，插件也会拒绝成组。
按既定口径（不擅自放宽容差）**继续空挂**，与上一版一致。

⚠️ 表自身两处口径打架：「差额构成」写「只分摊 2 个月 41,600」，
「待确认清单」写「拆 3 个月、分摊合计 62,400、与整笔差 100.00 作尾差」。
**这两条不能同时成立**，仍需用户定口径。

### 同期的其他操作（都不是本次发布带上去的）

`audit_log` 里 11:50 之后有 **19 条** `admin / plugin.event`（11:56 一条、12:20 十三条、
12:48 五条）：

| 时间 | 动作 | 判定 |
|---|---|---|
| 11:56:15 | 新建 1 组（阮玉\* −4,000 ↔ 优雅《9月租金》4,000） | **用户本人**操作，保留 |
| 12:20:04–12:20:27 | 13 条事件，净效果：生效组 **569 → 557**（**撤销 12 组**） | **用户本人**操作；新表里这 12 组也已不存在，与表格一致 |
| 12:48:47–12:48:51 | **本次数据操作**：撤销 1 + 新建 4 | 本次发布流水记录的就是这 5 条 |
| — | 移除**金龙**成员账套（卡片头「成员账套」由 10 → 9） | **用户本人**操作；金龙相关组早在 11-01 就已撤销，本次表里也没有金龙 |

### 闸门

| 闸门 | 结果 |
|---|---|
| 表格映射自检 | ✅ 1436/1436 行唯一命中，604 个分录组无歧义 |
| 金额闭合自检 | ✅ 建组前逐组校验 bank 合计 == entries 合计，不闭合的剔除（1 项） |
| 生产执行 | ✅ 撤销 1 / 新建 4 / **失败 0**（每组约 0.5s） |
| 逐组复核 | ✅ 生产 560 组与表重建 560 组**完全一致**（多出/缺失均为 0） |
| `stale` | ✅ 0 |
| 浏览器 UI 级实测 | ✅ 见上（归属显示 + 月份归位） |
| 插件版本 | ✅ **未发版**，仍是 2.3.2；本次无代码改动 |
| 回归测试 | ⚠️ **未跑**（本次没改代码，不需要；2.3.2 的 93 项用例仍是上次的结果） |
| 后端全量 pytest / 前端全量 / CI | ⚠️ **未跑**（同上，2.3.2 那轮已标注） |

### 已知问题 / 限制

- **62,300 季付那 20,700 仍未决**（见上）。表里两种口径互斥，需要用户定。
- 表里 8 条「低置信度配对」全是 **2026-05/06/07 的租金**，本次**未改动**（早已在生产上）；
  它们的问题是「窗口内同额同向候选 ≥4 笔，逐笔归属不具排他性」，表建议取租金收据/银行回单确认。
- 生产 `/tmp` 新增本次用的两个脚本：`/tmp/sharedcard_plan_20261102.json`（执行计划）、
  `/tmp/check_owner_export.py`（归属列校验）、`/tmp/dump_model.py`（模型导出）—— **未删**。
- 本地新增的重建脚本在 `.run/sharedcard-redesign/`（`rebuild_plan.py` / `diff_plan.py`），
  **未纳入版本控制**（`.run/` 是本地产物目录）。

## 2026-11-02 · 工作区未提交 → 生产机 43.138.178.174（共享卡 2.3.2 归属按核对组分账显示）

**版本**：共享卡插件 `2.3.2`（本地工作区改动，**本次尚未提交 / 未推送**）
**产物**：`output/plugins/com.cwq.sharedcard-2.3.2.cwp`（113,406 字节，plugin_digest `f811be57e9f4e963468a41d480abb6e154822225b84fcb17bb8083aec666f80a`）
**发布结果**：✅ 成功；`cwq-api` active，`/api/health` 200
**schema**：无新迁移（**只改显示层**，不动模型）

### 上了什么

用户 2026-11-02 在生产页定的口径：**跨账套的核对组，归属按组分账显示**（原先只显示
「落点那本账」，把另一本账记进去的那一份说没了）；单账套的组归属就是那一本；其余行不动。

| 内容 | 落点 |
|---|---|
| 新增 `groupOwnership(tx)`：组内账套数 > 1 且都有分账金额时，拼成「优尚 1,690.44 + 小酒馆 638.00」；只有一本时只给账套名 | `tools/sharedcard-preview.html` |
| `ownershipLabel` 改成箭头函数：已进组走 `groupOwnership(tx)`，未进组仍走 `state.owners` / `tx.owner_book_id` | 同上 |
| 流水详情新增一行**「本组归属」**，显示该行所在组的分账归属 | 同上 |
| 后端 `_owner_label(tx, group, names)`：多账套组拼「名 金额 + 名 金额」，单账套组只给账套名 | `tools/sharedcard_live.py` |
| 导出的银行侧「归属账套」列改用该函数（**与页面同口径**） | 同上 |
| 版本升 `2.3.2` | `tools/build_sharedcard_plugin.py` |

**边界（刻意没做）**：

- **只改显示层**。模型里的 `ownership` / `owner_book_id`、泳道计数、summary 计数
  一个没动；`ownerOf()` 也没动 —— `verdict()` 的归属一致性校验依赖它。
- **没进核对组的行维持原样**（「归属待定」/ 人工归属）。核对关系不顺手接管人工归属：
  否则「人工指定归属」这件事就没有意义了（用户 2026-11-02 认可的口径）。

### 闸门

| 闸门 | 结果 |
|---|---|
| 共享卡后端用例 `tests/test_plugin_sharedcard.py` | ✅ **93 passed**（新增 4 条：`test_归属显示按跨账套组分账来`、`test_已连接组在流水上标明分账归属`、`test_导出的归属账套按跨账套组分账显示`、`test_导出的归属账套对单账套组只写那一本`；版本断言改 `2.3.2`） |
| 投影单测 `tools/tests/test_sharedcard_redesign.py` | ✅ 20 passed |
| 前端 `node --test frontend/tests/sharedcard_plugin.test.mjs` | ✅ 5 passed |
| 构建幂等 | ✅ 连跑两次产物 sha256 全同（`e06551c8e197dca114d3a4c962f2020289cc2a81ebffbfb4c9a3fa6859e24b27`） |
| 包验签 | ✅ `plugin_package.py verify` 通过（key_id `acct-prod-2026`） |
| 生产安装 | ✅ 停用 → 重启（旧 worker 退出）→ 升级 → 启用 → 重启；当前 generation `3430c5b0…` 两个 worker `LOADED`、摘要唯一且为 `f811be57…` |
| 浏览器 UI 级实测 | ✅ 见下 |
| 后端全量 pytest | ⚠️ **未跑**（只跑了共享卡模块、投影单测与前端用例） |
| 前端全量 `node --test` / `npm run build` | ⚠️ **未跑** |
| CI / `deploy/tests/test_deploy.sh` / `plugin-browser` | ⚠️ **未跑** |
| `tools/tests/sharedcard_live_ui.test.mjs` / `sharedcard_preview.test.mjs` | ⚠️ **未跑**（是带参数的 playwright CLI 脚本，不是 `node --test` 用例；`live_ui` 还要本地宿主起得来）——**不能算通过** |

**浏览器实测（生产页，真实数据）**：

| 场景 | 行 | 页面「核对 / 归属」 | 详情「本组归属」 |
|---|---|---|---|
| 跨账套组 | 2025-10-09 06:24:15 优尚别院 +319.52 | 优尚 1,690.44 + 小酒馆 638.00 | 优尚 1,690.44 + 小酒馆 638.00 |
| 单账套组 | 2026-09-15 查志* −18,423.10 | 非常城市 | 非常城市 |
| 未进组 | 2026-09-02 上海** +82.45 | 归属待定 | —（无组） |

跨账套那条的「已连接的账面资金线」也对上了：**优尚 · 2025-09-30 记0001 · 1,690.44**
与 **小酒馆 · 2025-09-01 记0001 · 638.00** —— 与页面上显示的分账金额一致。

导出回归：点「导出这 1 笔」→ `POST /cards/3/export-view` **200**，页面提示
「已导出 银行交易 1 笔（当前筛选结果）。」

生产侧直接调 `export-view` 读 xlsx 的**「归属账套」列**（`/tmp/check_owner_export.py`）：

| 组的分账 | 导出的「归属账套」列 |
|---|---|
| 跨账套组 `[{book 15, 1028571}, {book 28, 400000}]` | **优尚 10285.71 + 小酒馆 4000.00**（5 行银行流水全同） |
| 单账套组 `[{book 12, 200000}]` | **金龙**（只写账套名，不带金额） |

### 生产复核

- 注册表：2.3.2 / digest `f811be57e9f4…` / `desired_enabled=t`
- `plugin_worker_runtime` 当前 generation `3430c5b002c9…`：**2 个 `LOADED`**、摘要唯一
- `/api/health` 200
- **核对数据未受影响**：2.3.2 发布过程只做停用 / 安装 / 启用 / 重启，**没有写任何业务数据**。
  发布完成后实测 `recon` 表 GROUP 569 / HISTORY 670 / CLAIM 2,042 / OWNER 1，
  工作台模型 **569 组生效、`stale` 0**
- 全部月份泳道计数（**2.3.2 上实测**）：全部 **2153** / 有候选 148 / 待核对 **754** /
  归属冲突 0 / 已核对 **1399**。
  与 2.3.1 记录的「待核对 755 / 已核对 1398」**差 1 行** —— **原因已查明**：
  2026-11-02 **11:56:15 用户本人在生产页手工确认了第 569 组**
  （阮玉* 2026-09-01 10:40:07 汇款汇出 −4,000.00 ↔ 优雅「9月租金」贷方 4,000.00，
  2 条银行来源行 + 1 条分录 entry 29082，业务自洽）。
  证据：`audit_log` 同时刻有一条 `admin / plugin.event`（11:56:15.263591），
  且 11:52 与 12:01 另有该账号的 MFA 二次验证与账套权限授予记录 —— 这些**都不是本次
  发布动作**（发布全程只走 `plugin.disable/upgrade/enable`）。
  **该组是用户的操作，本次没有撤销、没有改动它。**

### 执行中踩到的

- **月份下拉是「可搜索组合框」，点开再点选项会丢状态**：直接 `click` 组合框再点
  选项，组合框的 value 会变空、搜索后表格变成「0 笔」。改成**先在输入框里打年份月份
  （下拉会实时过滤出唯一选项）再点那个选项**才稳。这是浏览器操作姿势问题，
  **不是插件 bug**。
- 顺带确认：构建脚本 `tools/build_sharedcard_plugin.py:118` 会把「本页核对」替换成
  「人工核对」，所以生产页显示的是「优尚 1,690.44 + 小酒馆 638.00 · 人工核对」，
  而源文件里写的是「本页核对」——**看线上文案时别以为改错了**。

### 已知问题 / 限制

- 导出后的文件仍**没有落到 `~/Downloads`**（Electron 临时目录里也找不到）。接口 200、
  页面提示已导出，Blob → `<a download>` 的代码路径已执行；**宿主是否把文件落到磁盘，
  不在插件可控范围内，这条自 2.3.0 起仍未验证**。
- 生产 `/tmp` 下的**旧包副本**已移到 `/tmp/.recycle-20261102/`（可恢复，未真删）：
  2.2.0 / 2.3.0 / 2.3.1 三个；**2.3.2 的副本保留**在 `/tmp`（当前线上版本，留作回滚）。
  `/tmp` 下的**临时脚本**（`plugin_toggle.py` / `sharedcard_*.py` / `verify_export*.py` /
  `check_books.py` 等）**仍在，未删** —— 2.3.3 之类的下一次升级还要用 `plugin_toggle.py`，
  且这些脚本跨了很多次发布，重建成本大于留着。
- 仍有两笔待用户决定的缺口（**本次未处理**）：
  - 非常城市 2026-08-05 一笔 20,800 —— 修订版表格没给这笔配对；
  - 非常城市 2025-02-05 那笔 62,300 季付只分摊了 41,600，**差 20,700 未分摊**。
    按表自身口径保留为未核对，没擅自放宽容差。

## 2026-11-02 · 工作区未提交 → 生产机 43.138.178.174（共享卡 2.3.1 泳道「待核对」涵盖付款）

**版本**：共享卡插件 `2.3.1`（本地工作区改动，**本次尚未提交 / 未推送**）
**产物**：`output/plugins/com.cwq.sharedcard-2.3.1.cwp`（112,663 字节，plugin_digest `a13226c5cc950b3c6964d094d4a128064c3e9b939ca03859d5fd52be3db4fefa`）
**发布结果**：✅ 成功；`cwq-api` active，`/api/health` 200
**schema**：无新迁移（纯前端筛选口径改动）

### 上了什么

用户在生产页标注：「改成待核对，把付款也纳入进来，不能只显示收款」。

| 内容 | 落点 |
|---|---|
| 泳道「收款待核对」改名为**「待核对」** | `tools/sharedcard-preview.html` |
| 该泳道**不再只挑收入**：付款（支出）也纳入 | 同上 |
| 泳道 key 从 `receipts` 改成 `pending`（key 只作内部状态，不进存档） | 同上 |
| 计数口径 = **所有没有核对组的行**（不再按方向筛） | 同上 |
| 版本升 `2.3.1` | `tools/build_sharedcard_plugin.py` |

**为什么这么改**：泳道表示的是**状态**（待核对 / 已核对），方向这件事另有「收付方向」
下拉（全部收付 / 收入 / 支出）管。原来的「收款待核对」把状态和方向挤进一个按钮 ——
于是「哪些还没对上」在页面上只能看一半：账上那笔还没核的**支出根本不出现**，
工作台里查不出来。

### 闸门

| 闸门 | 结果 |
|---|---|
| 共享卡后端用例 `tests/test_plugin_sharedcard.py` | ✅ **89 passed**（新增 1 条页面口径用例：`test_待核对泳道涵盖付款`） |
| 投影单测 `tools/tests/test_sharedcard_redesign.py` | ✅ 20 passed |
| 前端 `node --test frontend/tests/sharedcard_plugin.test.mjs` | ✅ 5 passed |
| 构建幂等 | ✅ 连跑两次，`main.py` / `index.js` / `plugin.json` 三个 sha256 全同 |
| 包验签 | ✅ `plugin_package.py verify` 通过（key_id `acct-prod-2026`） |
| 生产安装 | ✅ 停用 → 重启（旧 worker 退出）→ 升级 → 启用 → 重启；当前 generation 两个 worker `LOADED`、摘要唯一且为 `a13226c5…` |
| 浏览器 UI 级实测 | ✅ 见下 |
| 后端全量 pytest | ⚠️ **未跑**（只跑了共享卡模块与投影单测） |
| 前端全量 `node --test` / `npm run build` | ⚠️ **未跑** |
| CI / `deploy/tests/test_deploy.sh` / `plugin-browser` | ⚠️ **未跑** |

**浏览器实测的三个数**（生产页）：

| 口径 | 旧泳道「收款待核对」 | 新泳道「待核对」 | 校验 |
|---|---|---|---|
| 2026-09 | 41 | **44** | 全部 66 − 已核对 22 = 44 ✓ |
| 全部月份 | 498 | **755** | 全部 2153 − 已核对 1398 = 755 ✓ |

点进「待核对」泳道，表格第一行就是一笔**付款**（`2026-09-01 10:40:07 阮玉* 汇款汇出
−4,000.00`，旧泳道里根本不会出现）。导出按钮跟着变成「导出这 755 笔」，点击
`POST /cards/3/export-view` 返回 200 —— 2.3.0 的导出功能在改了泳道之后仍然正常。

### 生产复核

- 注册表：2.3.1 / digest `a13226c5…` / `desired_enabled=t`
- `plugin_worker_runtime` 当前 generation：**2 个 `LOADED`、0 个 `LOADING`、摘要唯一**
- `/api/health` 200
- **核对数据未受影响**：`recon` 表 GROUP 568 / HISTORY 669 / CLAIM 2,039 / OWNER 1；
  工作台模型 568 组、`stale` 0
- 2.3.0 的导出回归通过：已核对银行行带出「金龙 2025-04 记0011 2000.00」、账面行带出
  「2025-03-19 21:21:55 支出 2000.00」、跨账套行带出「优尚 10285.71；小酒馆 4000.00」

### 执行中踩到的

- **包上传后属主不对，`install` 报 `PermissionError`**：`scp` 上去的包是 `root:root 600`，
  而部署脚本以 `cwq` 用户跑，读不了那个文件。改成 `chown cwq:cwq` + `chmod 640` 后正常。
- **`tools/tests/sharedcard_live_ui.test.mjs` 与 `tools/tests/sharedcard_preview.test.mjs`
  不是 `node --test` 用例**，是带参数的 CLI 脚本（playwright 驱动，要传 preview.html 与
  model.json）。用 `node --test tools/tests/*.mjs` 一把跑会因缺参数而失败 —— 这**不是**
  回归，是用法不对。这两个脚本本次**未跑**（`live_ui` 还需要本地宿主服务起得来），
  **不能算通过**。

### 已知问题 / 限制

- 「待核对」这条泳道现在基本等于「全部 − 已核对」，范围很大；想只看某一方向，得用
  「收付方向」下拉收窄。
- 浏览器里点导出，文件仍**没有落到 `~/Downloads`**（Electron 临时目录里也找不到）。
  接口 200、页面提示已导出，Blob → `<a download>` 的代码路径已执行；**宿主是否把文件
  落到磁盘，不在插件可控范围内，这条仍未验证**。
- 生产 `/tmp` 下的临时脚本与包副本仍未删 —— 清理动作被本机权限闸门挡下。

## 2026-11-02 · 工作区未提交 → 生产机 43.138.178.174（共享卡 2.3.0 工作台导出按钮）

**版本**：共享卡插件 `2.3.0`（本地工作区改动，**本次尚未提交 / 未推送**）
**产物**：`output/plugins/com.cwq.sharedcard-2.3.0.cwp`（112,336 字节，plugin_digest `a11767733ed3c141da8eb00dd2b5ce06d5b76abc543af293e1236aa38b573612`）
**发布结果**：✅ 成功；`cwq-api` active，`/api/health` 200
**schema**：无新迁移（插件自有表结构不变；导出只读，不落新表）

### 上了什么

用户在生产页标注：**工作台「银行交易」与「账面待核对」两个分页栏的笔数统计旁各加一个导出按钮**，
让人能把对应数据导出来。2.3.0 起：

| 内容 | 落点 |
|---|---|
| 新增 `POST /cards/{card_id}/export-view`，payload `{kind:"bank"｜"entry", ids:[...]}`；**只认 id**，服务器按自己的账重算这些行再导，金额、余额、核对状态一律以服务器为准 | `tools/sharedcard_live.py` |
| `pagination()` 增加 `exportAction` 参数，分页栏渲染「导出这 N 笔」；两表分别接 `bank-export` / `entry-export` | `tools/sharedcard-preview.html` |
| 线上事件 `exportView(kind,ids,label)`：POST 拿 `content_base64` → Blob → `<a download>` 下载 | `tools/build_sharedcard_plugin.py` |

**导的是「当前筛选后的全部行」，不是这一页的 8 行** —— 分页只是看的方式，导 8 行没有用处；
按钮文案带笔数，避免和「1—8 / 66 笔」那个分页计数混淆。

导出内容：

| 侧 | 列数 | 列 |
|---|---|---|
| 银行交易 | 13 | 银行日期 / 时间 / 方向 / 金额 / 交易后余额 / 对方户名 / 用途 / 摘要 / 来源份数 / 归属账套 / 核对状态 / 核对金额 / 对应凭证 |
| 账面分录 | 12 | 账套 / 凭证日期 / 凭证号 / 账面期间 / 科目 / 摘要 / 方向 / 金额 / 凭证状态 / 核对状态 / 核对金额 / 对应银行流水 |

文件名 `%s_银行交易_%d笔.xlsx` / `%s_账面分录_%d笔.xlsx`（卡名 + 实际导出行数）。

### 过程中修掉的两个真 bug

1. **金额放大 100 倍**：把已经是「分」的 `amount_cents` 又过了一遍 `cents()`。第一版导出的
   12,000.00 实际是 1,200,000.00。
2. **`group_label` 对银行快照套用了凭证字段**：拆成 `voucher_label`（给「对应凭证」列）与
   `bank_label`（给「对应银行流水」列），否则银行行会带上凭证号、账面行会带上银行时间。

两个都补了用例守着。

### 闸门

| 闸门 | 结果 |
|---|---|
| 共享卡后端用例 `tests/test_plugin_sharedcard.py` | ✅ **88 passed**（新增 5 条导出用例；`-k "导出"` 单独跑 10 passed） |
| 前端 `node --test frontend/tests/sharedcard_plugin.test.mjs` | ✅ 5 passed |
| 投影单测 `tools/tests/test_sharedcard_redesign.py` | ✅ 20 passed |
| 构建幂等 | ✅ 连跑两次，产物 sha256 全同 |
| 包验签 | ✅ `plugin_package.py verify` 通过（key_id `acct-prod-2026`） |
| 生产安装 | ✅ 停用 → 重启（旧 worker 退出）→ 升级 → 启用 → 重启；两个 worker 的 `plugin_digest` 均为 `a117677…` |
| 生产接口级验证 | ✅ 银行导出 13 列表头 / 50 行、账面导出 12 列表头 / 50 行；全量银行导出 2153 行成功；已核对行带出对侧信息（银行行带出「金龙 2025-04 记0011 2000.00」，账面行带出「2025-03-19 21:21:55 支出 2000.00」）；跨账套行带出「优尚 10285.71 / 小酒馆 4000.00」 |
| 浏览器 UI 级实测 | ✅ 两个按钮可见、位置在笔数统计同一行；点击后 `POST /cards/3/export-view` 200，页面提示「已导出 银行交易 66 笔（当前筛选结果）。」「已导出 账面分录 19 笔（当前筛选结果）。」 |
| 后端全量 pytest | ⚠️ **未跑**（只跑了共享卡模块与投影单测） |
| 前端全量 `node --test` / `npm run build` | ⚠️ **未跑** |
| CI / `deploy/tests/test_deploy.sh` / `plugin-browser` | ⚠️ **未跑** |

### 生产复核

- 注册表：2.3.0 / digest `a117677…` / `desired_enabled=t`；`plugin_worker_runtime` 两条 `LOADED`，包摘要一致
- `/api/health` 200
- **核对数据未受影响**：导出只读；导入后复核仍是 568 组生效、`stale` 0
- 临时脚本与中间文件留在生产 `/tmp`（`plugin_toggle.py`、`verify_export.py`、`verify_export2.py`、
  `sharedcard_refresh_stale.py`、包副本等）—— 清理动作被本机权限闸门挡下，**未删**；下次登录可自行清理

### 已知问题 / 限制

- **导出行数跟着筛选走**：跳转月份、账面查找范围、收付方向、搜索词、泳道都会影响导出范围。
  生产页默认落在 2026-09，所以按钮上写的是当前范围的笔数（实测 66 / 19），不是整卡的 2153 / 665。
  要导整卡需先把筛选放开 —— 这是设计如此（导出「当前这张表」），但用户第一次点可能预期是全量。
- **浏览器实测时下载文件没有落到 `~/Downloads`**：内置浏览器（FilePanel）的下载由宿主接管，
  在 `~/Downloads` 与 Electron 临时目录里都没找到落地的 xlsx。接口返回 200、页面提示已导出，
  前端 Blob → `<a download>` 的代码路径已执行；**宿主是否把文件落到磁盘，不在插件可控范围内，
  这一条未验证**。接口级验证里产出的 xlsx 是在服务器侧直接落盘后逐列校验的。
- 插件宿主注册表的 `runtime_status` 字段仍显示 `PENDING_RESTART`（历史遗留口径），
  以 `plugin_worker_runtime` 的两条 `LOADED` + 包摘要一致为准。

## 2026-11-02 · 修订版表格覆盖生产核对关系（568 组）

**输入**：`/Volumes/KIOXIA/home/Documents/周宇翔_凭证级对账单_修订版.xlsx`
（md5 `e1ff3fc4b783818c5e7135fcd3b90c48`，402,433 字节）
**动作**：按修订版表格覆盖生产（`acct.xins.live`，共享卡「周宇翔」#3）的核对关系；**未改代码、未发版**
**结果**：✅ 生产 568 组与表内 568 组**逐组一致**（按「银行交易集合 + 分录集合」比对，0 多 0 少）

### 表格相对上一版的变化

文件从 365KB 涨到 402KB：新增一页「2026-07、08 收入核对」，把 2026-07 / 08 的账并进来；
重解了两个租金序列；改成源表锚定法（按「收付时间 + 方向 + 原始流水金额」在银行侧去重，
按「账套 + 凭证号 + 凭证日期 + 凭证金额」在凭证侧唯一匹配，再用并查集把行与凭证连成组件，
一个组件就是一个核对组）。

### 变更方式

| | 数量 |
|---|---|
| 保持不变 | 537 组 |
| 撤销 | **0 组** |
| 新建 | **31 组** |

纯增量 —— 与上一版相比没有任何组需要撤销。映射 569 个组件全部成功，568 组可成组；
唯一不成组的就是下面那笔 62,300（两侧不等）。

### 生产复核

- 工作台模型：**568 组合法、`stale` 0**；覆盖 1,398 行流水、620 条分录；核对金额合计 **7,277,435.06**
- `plugin_275b391c351a_recon`：GROUP 568 / HISTORY 669 / CLAIM 2,039 / OWNER 1，无孤儿 CLAIM
- `cwq-api` active、`/api/health` 200

### 途中刷掉的 17 个 stale

导入前拉快照时发现 17 组是 stale，**全部是优境（book 24）**，原因是凭证从 `UNPOSTED` 变成了
`POSTED`（插件签名里含 `voucher_status`）。这**不是本次导入造成的** —— 导入前 10:29 的快照里
就已经是 17/537。处理办法是「撤销 + 用当前快照重新确认」，刷新签名，不改插件行为。刷完 `stale` 归零。

### 未跑 / 没做的

- 本次是**数据操作**，没有改代码，也没有新增用例
- 没有在浏览器里逐组点开核对（用工作台模型 + 数据库计数做的比对）

## 2026-11-02 · 修订版表格覆盖生产核对关系（537 组）

**输入**：`/Volumes/KIOXIA/home/Downloads/周宇翔_凭证级对账单_修订版.xlsx`
**动作**：按修订版表格覆盖生产（`acct.xins.live`，共享卡「周宇翔」#3）的核对关系；**未改代码、未发版**
**结果**：✅ 生产 537 组与表内 537 组**逐组一致**（按「银行交易集合 + 分录集合」比对，0 多 0 少）

### 变更方式

先**撤销**表里已不存在或已改归属的组，再**新建**新增/改归属的组 —— 顺序不能反，占用是原子的。

| | 数量 |
|---|---|
| 保持不变 | 500 组 |
| 撤销 | 18 组 |
| 新建 | 37 组 |

37 个新建里 **32 个是多凭证组**：18 组是「一笔季付租金 ↔ 三个月凭证」
（18,000 / 26,400 / 16,500 / 62,400 这类），12 组是同月两笔收入各一张凭证，
2 组是同月三张凭证。另有 5 组是单凭证的月份错位调整（4,000 / 6,000 / 8,800 / 20,800 租金链）。

### 生产复核

- 工作台模型：537 组合法、`stale` 0；覆盖 1,308 行流水、589 条分录；核对金额合计 **6,840,423.10**
- 金额对得上表：表内流水合计 6,882,023.10 − 41,600（未导入的季付分摊）= 6,840,423.10；
  也等于表内凭证合计 6,833,800.98 − 41,600 + 刷单差 48,222.12 = 6,840,423.10
- `recon` 表：GROUP 537 / HISTORY 621 / CLAIM 1,905 / OWNER 1，无孤儿 CLAIM
- `cwq-api` active、`/api/health` 200

### 一处没有导入（表里自己就标了）

**非常城市 2025-02-05 一笔 62,300 的季付租金**：表里只分摊了 2025-02、2025-03 两个月
（20,800 × 2 = 41,600），《差额构成》第 11 行写着「季付未分摊 20,700 —— 账面租金序列自
2025-02 起，1 月无对应凭证」。两侧不等，插件不能成组，因此这一行流水与
「非常城市 2025-02 记0005、2025-03 记0004」两张凭证**仍是未核对**。

### 执行中发现的事

今早 **07:43** 生产里已有人新建过 2 个核对组（非常城市 2026-08-05 等）。第一次比对用的是
昨晚的模型快照，因此有 2 个新建请求返回 409「已被另一核对组占用」。重新拉取现状后补做
「撤销 2 + 新建 2」，最终集合仍与修订版逐组一致 —— 这两组的归属以**修订版表格**为准。

### 未跑的闸门

- 本次是**数据操作**，没有改代码，也没有新增用例；共享卡后端用例仍是 2.2.0 那轮的 82 项
- 没有在浏览器里逐组点开核对（用工作台模型 + 数据库计数做的比对）

## 2026-11-02 · 工作区未提交 → 生产机 43.138.178.174（共享卡 2.2.0 跨账套核对 + 516 组导入）

**版本**：共享卡插件 `2.2.0`（本地工作区改动，**本次尚未提交 / 未推送**）
**产物**：`output/plugins/com.cwq.sharedcard-2.2.0.cwp`（109,846 字节，plugin_digest `7b81361475a74e54baf0d163a3e2405da7e9476f23e9fd107ad81d931d74d2fb`）
**发布结果**：✅ 成功；`cwq-api` active，`/api/health` 200，nginx 无 5xx
**schema**：无新迁移（插件自有表结构不变；`books` 只进 `payload` JSON）

### 上了什么

用户在生产页提出：**一笔银行流水可以对应多个凭证，凭证不限制账套，只要能等额**。
原来「一个核对组只能归到一本账」把这类配对挡在门外（优尚的美团结算里含着小酒馆的刷单收入，
两侧合计相等却无法录入）。2.2.0 起：

| 内容 | 落点 |
|---|---|
| `confirm` 允许一组含多本账的凭证；只保留「等额 + 同向 + 未占用」三条硬约束 | `tools/sharedcard_live.py` |
| 组里写 `books: [{book_id, amount_cents}]`，按金额从大到小；组本身落在金额最大的那本账上（表按账套分范围、占用行按账套级联） | 同上 |
| 工作台/核对记录页显示「优尚 + 小酒馆」与分账金额；老记录没有 `books` 时从分录快照反推，不改写历史 | `tools/sharedcard_live.py`、`tools/sharedcard-preview.html`、构建脚本 |
| 成员删除保护扩展到「这本账出现在任一生效组的 `books` 里」 | 构建脚本注入段 |

随后把《共享卡对账情况.xlsx》里剩下的 **10 组「毛额口径（含刷单）」** 导入生产：
优尚净额（4,201.96 / 10,285.71 / 6,157.70 / 8,993.26 / 10,026.00 / 16,863.22 / 6,916.64 / 4,012.75 / 7,000.34 / 1,690.44）
+ 小酒馆刷单额（971 / 4,000 / 3,500 / 8,600 / 7,990.82 / 3,419 / 5,506 / 4,203.30 / 9,394 / 638），合计 48,222.12。

### 闸门

| 闸门 | 结果 |
|---|---|
| 共享卡后端用例 `tests/test_plugin_sharedcard.py` | ✅ **82 passed**（新增 4 条跨账套用例 + 1 条页面口径用例） |
| 投影单测 `tools/tests/test_sharedcard_redesign.py` | ✅ 20 passed |
| 前端 `node --test frontend/tests/sharedcard_plugin.test.mjs` | ✅ 5 passed |
| 构建幂等 | ✅ 连跑两次，`main.py` / `index.js` / `plugin.json` 三个 sha256 全同 |
| 包验签 | ✅ `plugin_package.py verify` 通过（key_id `acct-prod-2026`） |
| 生产安装 | ✅ 停用 → 重启（旧 worker 退出）→ 升级 → 启用 → 重启；两个 worker 的 `plugin_digest` 均为 `7b81361…` |
| 后端全量 pytest | ⚠️ **未跑**（只跑了共享卡模块与投影单测） |
| 前端全量 `node --test` / `npm run build` | ⚠️ **未跑** |
| CI / `deploy/tests/test_deploy.sh` / `plugin-browser` | ⚠️ **未跑** |
| 浏览器端实测 | ⚠️ **未做**（没有生产登录态；以工作台模型与接口数据为准） |

### 生产复核

- 工作台模型：**516 组生效、`stale` 0、归属冲突 0**；历史 582 条（其中 1 条是导入前的撤销冒烟）
- 覆盖：表格 516 张凭证、1,287 行流水**全部建立核对关系**；银行占用行 1,295（8 笔交易各含两份重叠来源）、分录占用 526
- 多账套组 10 个，`books` 两侧金额相加均等于银行侧；其中 2 组的落点在小酒馆（该组刷单额大于净额）
- `plugin_275b391c351a_recon`：GROUP 516 / HISTORY 582 / CLAIM 1,821 / OWNER 1，无孤儿 CLAIM
- `audit_log`：本次 10 条 `plugin.event`（导入前另有 508 条）
- 工作台整卡加载 1.7 s（与导入 506 组后的 1.7 s 相同）；500 行对账单仍 `stale` 0
- 临时脚本与中间文件留在生产 `/tmp`（`sharedcard_dump.py`、`sharedcard_import_multi.py`、`sharedcard_gross_plan.json`、包副本等）—— 清理动作被本机权限闸门挡下，**未删**；下次登录可自行清理

### 已知问题 / 限制

- **余额对照仍按「归属表（alloc）」算**：多账套核对组只解决「哪些流水与哪些凭证对上了」，
  不参与 `balance` 的「归属到该账套的流水净额」。这 39 行现在没有归属、也**不能**再人工指定
  （`assign` 会以「已有核对关系」挡住）—— 余额页会把它们列在未归属里。
- 组的落点是金额最大的那本账：`book_id` 仍是一本。撤销只需要落点那本账的写权限；
  另一本账的写权限在确认时校验。
- 宿主注册表的 `runtime_status` 字段仍显示 `PENDING_RESTART`（历史遗留的口径），
  以 `plugin_worker_runtime` 的两条 `LOADED` + 包摘要一致为准。
- 插件 2.1.17 的 `export_flow` 本次一并上线（此前安装但未重启，从未真正加载过）。

## 2026-11-01 · `c43d5009f7dc` → 生产机 43.138.178.174（科目排序 + 共享卡流水导出）

**版本**：`c43d5009f7dc`（分支 `master`，提交 `c43d5009f7dca2b94b63f4ce314ab3e10d8fb19f`）
**产物**：本地出（`dist-artifacts/release-c43d5009f7dc/`，五个文件；打包时 `COPYFILE_DISABLE=1`）
**发布结果**：✅ 成功，退出码 0，日志 `/root/deploy-c43d5009f7dc.log`
**schema**：未变（`0049_bank_statement_review_set`，head）—— 这次**没有一条新迁移**

### 上了什么

用户 2026-11-01 在生产页报的两件事，装在同一个发布里：

| 内容 | 提交 |
|---|---|
| 新建 `1134` 等科目时不再因为 `sort_no=0` 排到同级最上方；科目树、综合明细账和子科目范围统一按编码数字升序，非数字编码随后按字典序 | `887f295` |
| 共享卡成员账套页恢复「导出流水明细」，按银行月份选择期间，导出整卡连续资金线；共享卡插件升到 `2.1.17` | `c43d500` |

科目的库表结构没有改，也没有批量改历史 `sort_no`：排序键改为从编码派生，避免修显示时动账务数据。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（本地，不收窄） | ✅ 退出码 0 |
| 后端全量 pytest（CI，同一提交） | ✅ `4160 passed, 121 skipped`，覆盖率 88% |
| 前端 `node --test`（同一提交） | ✅ 301 条：282 passed / 19 skipped / 0 failed |
| 前端 `npm run check` + `npm run build` | ✅ 通过，产物生成 |
| 文档三闸（regroup / toc / refs） | ✅ 全绿 |
| 发布脚本沙箱演练 `deploy/tests/test_deploy.sh` | ✅ 242 / 242 |
| `docker` job（CI） | ✅ 通过，迁移文件在镜像里 |
| 产物洁净性与 SHA-256 | ✅ 无 AppleDouble / `.DS_Store` / 编译缓存；`SHA256SUMS` 校验通过 |
| 共享卡 2.1.17 可重复构建 | ✅ 连续两次哈希一致：`b87fdf1510b67940d1d069260b1f6b7d085058224bceb5d4fecf2430a917792b` |
| `plugin-browser` job（CI） | ❌ 红；见下「已知问题」 |
| `build-artifacts` job（CI） | ⚠️ 因上一项失败而跳过；本次生产用的是已逐项校验的本地出产物 |

### 生产验证

- 发布目录：`/www/wwwroot/acct.xins.live/.releases/20261101-220903`
- `frontend/dist` → `releases/dist-c43d5009f7dc-20261101-220903`；
  `runtime-config.js` 版本为 `c43d5009f7dc`
- `cwq-api` active，`NRestarts=0`，`/api/health` 正常；
  插件 `periodic 1.5.3` / `reimburse 1.4.0` / `sharedcard 2.1.17` 均为 READY
- 生产后端文件哈希与本地产物一致
- 发版前后账务基线逐字相同：15 本账、9756 个科目、8880 张凭证、38478 条分录；
  借贷合计各 `406886487.27`，不平衡凭证 0；凭证状态 `UNPOSTED 1309 / POSTED 7571`
- 科目表在生产浏览器实测：筛选 `113` 后，`1134` 按编码数字顺序就位；
  截图 `subject-code-order.png`
- 共享卡在生产浏览器实测：成员账套页显示「查看归属冲突 / 导出流水明细 /
  导出账面明细账 / 管理成员」，流水导出弹窗正常；
  截图 `sharedcard-export-dialog.png`
- 实际导出 `周宇翔_流水明细_2026-09.xlsx`：sheet「流水明细」，11 列、66 行，
  日期为 `2026-09-01` 至 `2026-09-30`，同时包含收入和支出，来源份数为 1 或 2；
  浏览器控制台无报错
- 发版前库备份：`.releases/20261101-220903/database-before-migration.sql`
  （21,239,573 字节，`db_backup.err` 为空）
- 临时目录 `/root/cwq-release-c43d5009f7dc` 已清理；发布目录、备份、日志和回滚材料保留

### 已知问题 / 限制

- CI `plugin-browser` 的断言期望资源响应头含 `immutable`，实际为
  `private, no-store`（`tools/uitest/plugin_e2e.mjs:323`）。这是响应头契约不一致，
  不是本次科目排序或共享卡导出失败；因此 **CI 本次并非全绿**。
- 同一原因让 `build-artifacts` job 被跳过，GitHub 侧没有本次的可部署产物；
  生产发布使用的是上述本地产物。

## 2026-11-01 · `9f95b8ea464c` → 生产机 43.138.178.174（凭证：增加凭证 + 跨期插入）

**版本**：`9f95b8ea464c`（分支 `master`，提交 `9f95b8ea464c82ab4a39d85074b3eeea3780e8d6`）
**产物**：本地出（`dist-artifacts/`，五个文件），打包命令与 CI 逐字相同（`COPYFILE_DISABLE=1`）
**发布结果**：✅ 成功，退出码 0，日志 `/root/deploy-9f95b8ea464c.log`
**schema**：未变（`0049_bank_statement_review_set`，head）—— 这次**没有一条新迁移**

### 上了什么

用户 2026-11-01 在生产页上连着报的两件事，一次提交一起修：

| 内容 | 提交 |
|---|---|
| 点「增加凭证」后，上一张填的内容出现在新凭证上 → 换凭证先把上一张的痕迹抹干净 | `9f95b8e` |
| 插入的凭证改到别的期间不再被「只能插在同一个会计期间里」挡下来 | `9f95b8e` |

**第一件的根因**：「增加凭证 / 插入凭证」跳的是**同一条路由记录**（`voucher-new`），
只是 query 变了（`?after=&position=`），而 MainLayout 的 `viewKey` 里没有 query ——
组件**不会重挂**，于是凭证页那个只盯着 `route.params.id` 的 watcher 根本不触发，
`load()` 不跑，上一张的分录、幂等键、乐观锁令牌全留在新凭证上。
改法：新增 `pageTarget`（路由名 + `params.id` + 参照凭证），watcher 改盯它；
换了一张凭证就 `resetForm()` 并清掉 `store.createdVoucher`。

**第二件的根因**：插入位（占参照的号、后面的号整体顺位）是**期间内**的说法，
跨期没有「插在谁前面」这回事。原来的硬拒把「做本月凭证时顺手做一张别的月份的
凭证」这个正当用法挡在门外。改法：后端在参照凭证不属于目标期时**把插入位作废**
（这一张当它自己那一期的一张普通凭证，号由那一期自己发，参照那期的号原封不动）；
前端在日期离开参照那一期时把凭证号换成那一期该发的号。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（本地，不收窄） | ✅ 退出码 0（`backend/.venv/bin/python -m pytest tests/ -q -n 3`） |
| 后端全量 pytest（CI，同一提交） | ✅ 收集 4279 条（下限 2000）、护栏 11+44 条真的 PASSED、覆盖率 88.30%（下限 88.0%） |
| 前端 `node --test` | ✅ 301 pass / 0 fail（新增 9 条钉住这次的插入位上下文） |
| 前端 `npm run check` + `npm run build` | ✅ 222 个文件语法自检通过；dist 真的生成了 |
| 文档三闸（regroup / toc / refs） | ✅ 全绿，regroup 重建后逐字未变 |
| 发布脚本沙箱演练 `deploy/tests/test_deploy.sh` | ✅ 242 / 242 |
| 产物洁净性 `tools/check-artifact-clean.py` | ✅ 无 AppleDouble / `.DS_Store` / 编译缓存；`sha256sum --check` 本地与生产机各一次都 OK |
| `docker` job | ⚠️ **本次未跑** —— 离线环境装不了依赖（与前几次一致） |
| `plugin-browser` job（CI） | ❌ **红的，与本次改动无关** —— 见下「已知问题」 |

### 生产验证

- `cwq-api` active、`/api/health` 200、插件三个全 READY
- `frontend/dist` → `releases/dist-9f95b8ea464c-20261101-183327`，
  `runtime-config.js` 里是 `9f95b8ea464c`（直连与公网 CDN 都取到了）
- 现网后端代码里就是新逻辑（`grep` 命中「插入位（占参照的号…」）
- **两个报的问题都在生产浏览器里实测过**（另开的后台标签页，没占用户那个）：

  | 做什么 | 生产上看到 |
  |---|---|
  | 打开 记0002（2025-03，991.07 两行）→ 点「增加凭证」 | 新凭证**整张是空的**：金额栏全空、页面上找不到 `991.07`；凭证号 `记0003`（参照+1）、日期沿用 2025-03-01 |
  | 把日期改成 2025-11-01（另一个期间） | 凭证号从 `记0003` 变成 **`记0001`**（2025-11 自己该发的号），**没有任何报错** |

- 数据抽查：凭证 8783 张 / 账套 15 个 / 期间 552 个；发版前库备份
  `.releases/20261101-183327/database-before-migration.sql`（21 MB，`db_backup.err` 为空）
- 回滚材料留在 `.releases/20261101-183327/`（artifact + backend + dist + 库备份）

### 已知问题 / 限制

- **CI 的 `plugin-browser` job 红的**（`tools/uitest/plugin_e2e.mjs:323` 断言
  资源响应的 `cache-control` 里有 `immutable`）。根因是**断言过期了**：
  后端早就把插件资产的 `Cache-Control` 从 `public, max-age=31536000, immutable`
  改成 `private, no-store`（`backend/app/plugins/api.py:509` ——
  那个 URL 里带一张有到期时间的票据，`immutable` 一年是错的），断言没跟着改。
  **这一版没修**：它跟凭证没关系，且上一版（`61fde07`，只改文档）就已经红了 ——
  属于既有问题，不是这次发布带上去的。副作用是 CI 的 `build-artifacts` job
  被跳过；**产物本来就在本地出**（§11.19.5），不挡发布。
- **跨期那张的号落在目标期末尾**：日期比那期最后一张还早时，那个月会判「时序不对」——
  月底「整理凭证」按日期重排就是。这次**没有**改「整理凭证」的逻辑。
- **生产上只验到「不报错 + 号换对了」**：跨期保存那一下（POST）没在生产上跑 ——
  那会在小酒馆 2025-11 落一张真的凭证（记0001）。同一条后端路径在本地对着真的
  PostgreSQL 验过（`insert_after=6705` + `voucher_date=2026-11-15` → 201，
  号落在 2026-11 那期，参照那张仍是记0005；验完已删）。
- 「增加凭证」在**凭证还没落库**时点没反应（`addVoucher()` 要求 `voucherId`）——
  原有毛病，这次没动。

## 2026-11-01 · `4ee69f0` → 生产机 43.138.178.174（共享卡插件 2.1.16）

**版本**：共享卡插件 `2.1.16`（提交 `4ee69f0`，前端弹窗）
**产物**：本地出（`output/plugins/com.cwq.sharedcard-2.1.16.cwp`，sha256 `69c96117…`），
由 `acct-prod-2026` 私钥签名，`plugin_digest` = `60ec3d0495ab6485…`，离线验签通过
**发布结果**：✅ 成功，退出码 0，日志 `/root/plugin-upgrade-4ee69f0.log`
**宿主代码**：一个字没动 —— 这一版只换插件包，**没有跑 `deploy/deploy.sh`**，
`/www/wwwroot/acct.xins.live` 下的应用代码与前端产物与上一版逐字相同

### 上了什么

用户在生产页批注：「导出账面明细账」改成**弹窗**，在弹窗里设导出期间再导出。

| 内容 | 提交 |
|---|---|
| 「导出账面明细账」先弹窗，起始/截止期间两个下拉，确认了才导 | `4ee69f0` |

**后端接口没动**：`export_ledger(card_id, stmt_id=None, months=None)` 早就收
`months`，只是前端一直没传。装的包里 `backend/main.py` 与生产上的 2.1.15
**sha256 逐字相同**（`6f3eff32…`）—— 这一版确实是纯前端。

**默认口径一个字没变**：弹窗预填的月份 = 原来一点就导的那几个月（最新一份对账单
声明的匹配月份，生产上是 2026-08）。生产上导出的文件名仍是
`周宇翔_账面明细账_2026-08.xlsx`，与改动前一致。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端插件用例 `tests/test_plugin_sharedcard.py` | ✅ 77 项全过（含新增 `test_导出账面明细账按指定期间`：`months` 说了算，不传时仍是原默认口径） |
| 投影单测 `tools/tests/test_sharedcard_redesign.py` | ✅ 20 项通过 |
| 前端 Playwright `tools/tests/sharedcard_export_dialog.test.mjs` | ✅ 跑的是**构建产物**：弹窗默认、`months` 带上、起止颠倒不导、没有账面期间时说清为什么 |
| 构建幂等 | ✅ 连跑两次产物逐字相同（`python3 tools/build_sharedcard_plugin.py`） |
| 签名 | ✅ Ed25519 / `acct-prod-2026`，生产 `PLUGIN_TRUSTED_KEYS` 认同一公钥 |
| **后端全量 pytest** | ⚠️ **本次未跑** —— 后端与上一版逐字相同（插件包里的 `backend/main.py` sha256 未变），这一版只动插件前端 |
| **CI / 插件打包 job** | ⚠️ **本次未跑** —— 产物按新规在本地出，CI 只作独立复核 |

### 发布执行

- 生产发布已获明确授权。链子与上一版一样：**停用 → 重启（等旧 worker 真退出）→
  升级 → 启用 → 再重启**。少一步都不行：旧 worker 还拿着旧包在跑时升级，
  两个版本会同时在跑。
- 升级前 `desired_enabled` 已经是 `False`（上一次发布收尾时停用后没再启用，
  worker 仍在跑旧包）—— 这次发布把它带回「期望：启用」。
- 安装 attempt `a2217f879e044fcb8b306d15bc369139`，变更前备份在
  `data/plugins/.backups/a2217f87…/`（16 本账 + system 全量导出）。

### 生产验证

- `plugin_status`：三个插件全部 **READY**；两个 worker 都 LOADED，摘要与
  `desired_revision` 一致且都是新摘要 `60ec3d0495ab6485…`
- `/api/health` 200
- 插件表发布前后行数不变：card 1 / member 7 / rule 0 / stmt 30 / row 2189 /
  alloc 138 / recon 192
- **界面在生产浏览器里实测过**（不是「本地验的」）：
  - 扩展管理页显示 `com.cwq.sharedcard · 2.1.16`、状态「可用」
  - 成员账套页点「导出账面明细账」→ 弹窗起，**起始期间 2026-08 / 截止期间 2026-08**
  - 选 2026-07 至 2026-09 后导出，浏览器实际发出的请求是
    `GET /api/plugins/com.cwq.sharedcard/cards/3/ledger-export?months=2026-07,2026-08,2026-09`
    （CDP 抓到的请求 URL），页面回「已导出账面明细账。」
  - 控制台无报错

### 已知问题 / 限制

- 弹窗没有 Esc 关闭、没有焦点陷阱：键盘只能 Tab 到那两个下拉与两个按钮。
- 期间用**起止区间**：区间内**账上有数**的那几个月才传（中间空着的月份不传，
  免得变成「账套没有这个期间」的一串提醒）。后端那条路由按**首尾期间连读**，
  所以传的是一个连续区间。
- 服务器临时包与辅助脚本已清理（连上一版留下的四个只读探针脚本一并清了）；
  保留发布日志、退出码与安装期备份目录。

## 2026-11-01 · `29c74c70e911` → 生产机 43.138.178.174

**版本**：`29c74c70e911`（分支 `master`）
**产物**：本地出（`dist-artifacts/`，五个文件），打包命令与 CI 逐字相同
**发布结果**：✅ 成功，退出码 0，日志 `/root/deploy-29c74c70e911.log`

### 上了什么

用户 2026-11-01 在生产页上连着提了三条，全是**版面**（后端一个字没动）：

| 内容 | 提交 |
|---|---|
| 摊开的票面明细**两侧**的空白也去掉（上一版只去掉了上下） | `29c74c7` |
| 表格**右边那条白带**去掉：表格按列宽之和摆，容器比它宽就空一条 | `29c74c7` |
| 「对方单位」列加宽 120 → 160，「凭证号」列收窄 92 → 72 | `29c74c7` |

**白带是怎么来的**：十列全是定死的 `width`，加起来 948，比容器 970 窄 ——
element-plus 就把表格按 948 摆（`table-layout` 里 `bodyWidth = bodyMinWidth`），
剩下 22px 就空在那儿。把「来源批次」从 `width` 改成 `min-width`，
它就成了**弹性列**：多出来的宽度全给它，表格正好铺满容器，窗口怎么变都不留白带。

### 闸门

| 闸门 | 结果 |
|---|---|
| 前端 `node --test` + `vite build` | ✅ 292 pass / 0 fail，dist 2.6 MB（新增 3 条断言钉住这次的列宽与弹性列） |
| 后端全量 pytest | ⚠️ **本次未跑** —— **后端与上一版逐字相同**（`3de86ab` 的全量刚跑过：退出码 0、4380 条、10 跳过）。这一版只动前端的样式与列宽，不重跑全量 |
| 文档三闸（regroup / toc / refs） | ✅ 全绿，regroup 重建后逐字未变（这一版没改 `ARCHITECTURE.md`：纯版面，没有新的业务口径） |
| 发布脚本沙箱演练 `deploy/tests/test_deploy.sh` | ⚠️ **本次未跑** —— `deploy/` 一个字没动（产物里那份与现网跑的那份 sha256 相同，发布脚本自己比对过） |
| 产物洁净性 `tools/check-artifact-clean.py` | ✅ 无 AppleDouble / `.DS_Store` / 编译缓存 |
| `docker` job / `plugin-browser` job / CI 本身 | ⚠️ **本次未跑** —— 离线环境跑不了；产物按新规在本地出，CI 只作独立复核 |

### 生产验证

- `cwq-api` active，`/api/health` 200，插件三个全 READY
- `frontend/dist` → `releases/dist-29c74c70e911-20261101-153957`，**线上跑的就是这一版**
- **线上取到的产物里就是改后的样子**（`curl` 生产站的静态资源逐条比对）：

  | 看什么 | 生产上取到的 |
  |---|---|
  | 展开单元格内边距 | `el-table__expanded-cell{padding:0}` |
  | 对方单位列 | `width:"160"` |
  | 凭证号列 | `width:"72"` |
  | 来源批次列 | `min-width:"96"`（弹性列） |

- **版面实测在本地做的**（Playwright，1539×954，与生产同宽、同代码、本地库有 41 张真发票）：
  表格宽 **970 = 容器宽**，右边那条白带 **0px**；摊开的明细表 **969px**，
  **左右不留白**（内边距 `0px`），右侧那一端也没被固定的「操作」列盖住
  （固定表格里不渲染展开行）；控制台无报错。
  **说明**：这次**没能在生产浏览器里截图** —— 用户占着那个标签页，代理侧取不到它
  （`browser.user is unavailable`）。生产上的确认是「产物 + 健康检查 + 资源内容比对」，
  版面细节以上面的本地实测为准。

### 已知问题 / 限制

- 列宽余量只剩 **10px**（十列合计 960，容器 970）：窗口比这一屏再窄 10px 就出横向
  滚动条（老底线是 948，只多让出 12px）。
- 「对方单位」160px 放得下十二个字；更长的单位名仍然截断，靠悬停提示看全名。

## 2026-11-01 · `3de86ab16311` → 生产机 43.138.178.174

**版本**：`3de86ab16311f84cb0491d5318fb3d59c19cc0eb`（分支 `master`）
**产物**：本地出（`dist-artifacts/`，五个文件），打包命令与 CI 逐字相同
**发布结果**：✅ 成功，退出码 0，日志 `/root/deploy-3de86ab16311.log`

### 上了什么

| 内容 | 提交 |
|---|---|
| 发票检索页加**「对方单位」**条件（发票号与项目名称之间） | `3de86ab` |
| 检索条件栏**占满整行**（原来右边空一大块） | `3de86ab` |
| 摊开的票面明细**去掉上方空白**（element-plus 默认给展开单元格 20px 50px） | `3de86ab` |

**对方单位这一条的口径**：与表格里那一列**同一个值** —— 进项看销方、销项看购方
（`app/invoice.service.counterparty`）。搜本方名字**不命中**：否则用户会看到
「列里写着某某公司，搜某某公司却搜不到」，比没有这个条件更糟。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest | ✅ 退出码 0，进度行到 100%（4380 条，10 跳过，零失败；**本地 pytest 没打印收尾计数行**，数是按进度行数出来的） |
| 前端 `node --test` + `vite build` | ✅ 292 pass / 0 fail，dist 2.6 MB |
| 文档三闸（regroup / toc / refs） | ✅ 全绿，regroup 重建后逐字未变 |
| 发布脚本沙箱演练 `deploy/tests/test_deploy.sh` | ✅ 242 条断言全过 |
| 产物洁净性 `tools/check-artifact-clean.py` | ✅ 无 AppleDouble / `.DS_Store` / 编译缓存 |
| 产物与 CI 等价（打包命令逐字相同） | ✅ 同一段命令，`sha256sum --check` 本地与目标机各过一遍 |
| `docker` job | ⚠️ **本次未跑** —— 构建要联网装依赖，离线环境跑不了 |
| `plugin-browser` job | ⚠️ **本次未跑** —— 验的是插件的构建与授权闭环，插件不在本次产物里（走管理页单独安装） |
| CI 本身 | ⚠️ **未跑** —— 产物按新规在本地出，CI 只作独立复核 |

### 生产验证

- `cwq-api` active，`/api/health` 200，插件三个全 READY
- `frontend/dist` → `releases/dist-3de86ab16311-20261101-152551`，**线上跑的就是这一版**
- **界面实测**（浏览器打开 https://acct.xins.live，已登录）：
  - 「对方单位」输入框在**发票号与项目名称之间**；条件栏**占满整行**；
  - 摊开的票面明细**紧贴上一行**，上方没有空白；
  - **对方单位这一条真的能筛**：填「江鸿」→ **共 1 条**（26352000002246942626，
    2026-09-29，销项，泉州江鸿跨境电商有限公司，8588.00，记0037）——
    与表格「对方单位」列显示的值对得上；
  - 控制台 **0 条 error/warn**；
- **未执行任何新迁移**（schema 版本仍是 `0049_bank_statement_review_set`）
- 定时备份已启用，最近一次备份产物 `db-2026-11-01.sql`（20,693,703 字节，非空 ✅）

### 已知问题 / 限制

- 条件栏改成弹性宽度后，**窄屏会换行**（原来固定 170px 也会换行，行为不变）；
  每个输入框保底 120px，再窄就横向滚动。
- 展开行的**左右 50px 内边距留着** —— 明细表要对齐「发票号」列，也避开右侧固定的
  「操作」列；这次只去掉上下那 26px。
- GitHub 推送（纯存档，不影响生产）本次未做。

## 2026-11-01 · `777cddfa666e` → 生产机 43.138.178.174

**版本**：`777cddfa666eb07a16d9009d940c7d3d831be208`（分支 `master`）
**产物**：本地出（`dist-artifacts/`，五个文件），CI 打包命令与本地逐字相同
**发布结果**：✅ 成功，退出码 0，日志 `/root/deploy-777cddfa666e.log`

### 上了什么

| 内容 | 提交 |
|---|---|
| 打印模板「基础模板」设为出厂默认（仓库 + 本地库 + 生产库三处一致） | `1304afc` |
| 打印弹窗标签「打印顺序优化」→「顺序优化」（只改文案）；发票打印默认打开 | `b3b297e` |
| 发票打印 150 → 300 DPI + 24 MiB 字节闸 + **灰度渲染**（不降清晰度） | `0cf1aaa` |
| 生产机 2 GB 主机内存上限（640M/768M）+ 1 GB swap | `e8381f9` |
| 发布流程改为本地出产物，GitHub 只做存档 | `6b3b8e8` `8a8be2f` |
| 打包剔除 AppleDouble + 产物洁净性检查 | `e848e39` `777cddf` |

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest | ✅ 4259 passed / 0 failed / 10 skipped |
| 前端 `node --test` + `vite build` | ✅ 292 pass / 0 fail，dist 2.6 MB |
| 文档三闸（regroup / toc / refs） | ✅ 全绿，regroup 重建后逐字未变 |
| 发布脚本沙箱演练 `deploy/tests/test_deploy.sh` | ✅ 242 条断言全过 |
| 产物洁净性 `tools/check-artifact-clean.py` | ✅ 无 AppleDouble / `.DS_Store` / 编译缓存 |
| 产物与 CI 等价（解包后内容逐字节比对） | ✅ 三份 tarball 内容指纹一致 |
| `docker` job | ⚠️ **本次未跑** —— 构建要联网装依赖，离线环境跑不了 |
| `plugin-browser` job | ⚠️ **本次未跑** —— 验的是插件的构建与授权闭环，插件不在本次产物里（走管理页单独安装） |
| CI 本身 | ⚠️ **未跑** —— 发布当天 GitHub 不可达（代理 1082 未监听）。CI 仍会跑，但按新规它只是独立复核，不阻塞发布 |

### 生产验证

- `cwq-api` active，`/api/health` 200，插件三个全 READY
- `runtime-config.js` 含 `777cddfa666e`，`frontend/dist` → `releases/dist-777cddfa666e-20261101-125101`
- 现网 `app/invoice/print_pages.py` 与产物内那份 sha256 一致（`0deecd5f…`）
- **灰度渲染在生产实测**（同一张 64 页真票 `batch_12.pdf` 第 1 页，300 DPI）：

  | | 灰度（现网路径） | 真彩（同参数对照） |
  |---|---|---|
  | 只比渲染 | 21 ms | 29 ms |
  | 完整流程（渲染 + 切行 + PNG 编码） | **56 ms** | 112 ms |
  | PNG 字节 | **126,278** | 322,532 |
  | PNG 头 | 2481×1654 / 位深 8 / **颜色类型 0（灰度）** | 2481×1654 / 位深 8 / 颜色类型 2 |

  → 完整流程快 **50%**，体积小 **61%**。
- **生产界面实测**（浏览器打开 https://acct.xins.live，已登录）：

  - 控制台 **0 条 error/warn**；
  - 打印弹窗三项**实测值**（label 的 `for` 与控件 `id` 一一对应，不是靠位置猜的）：
    打印模板 = **基础模板（默认）**；顺序优化 `aria-checked="true"`（开）；
    倒序打印 `aria-checked="false"`（关）；发票打印 `aria-checked="true"`（**开**）；
  - 预览里**发票原件真的渲染出来了**（记0030 下方接着电子发票：二维码 + 发票号
    26352000002246942626 + 印章）；
  - **请求参数直接印证默认值**（nginx access.log）：
    `?period_id=341&voucher_ids=6752&template_id=9&orientation=portrait&print_order=optimized&reverse=false&print_invoices=true`
    —— `template_id=9` 是基础模板、`print_order=optimized` 是顺序优化开、
    `reverse=false` 是倒序关、**`print_invoices=true` 是发票打印默认开**；
  - **响应体积**（同一台 nginx 的 access.log）：

    | 预览请求 | 响应体 |
    |---|---|
    | `voucher_ids=1881`（该凭证没挂发票） | 4,594 字节 |
    | `voucher_ids=6752`（挂 1 张发票） | 160,831 字节 |

    差值 156,237 字节 ≈ 一张 300 DPI 灰度发票页的 base64；同样一张若仍是真彩，
    约 430 KB —— **差了近 3 倍**。

- schema 版本 `0049_bank_statement_review_set`（head）—— **本次未执行任何新迁移**
- 生产库打印模板默认值：VOUCHER scope = **基础模板**（#9 全局 + #10 user 10）

### 这次踩的坑（都已在仓库里修掉并留了闸门）

1. **文档段号契约红**：新增 §11.19.5 没登记进 `tools/archdoc-sections.json`，
   且小节标题的日期尾注被手写重了（regroup 会把标题里的尾注归位到正文首行，
   与正文里手写的那份重复）。`node tools/archdoc-refs.mjs --update` 登记 + 删掉
   重复的那一行即可。
2. **本地出的产物在生产上解不开**（发布第一次死在第 4 步）：
   macOS 的 bsdtar 会给带 xattr 的文件**自动生成 AppleDouble 伴随文件**（`._xxx`）
   并写进归档，Linux 的 GNU tar 会把它们**当普通文件解出来** ——
   `migrations/versions/` 下多出 259 个 `._*.py`，alembic 当迁移脚本加载，
   撞上 NUL 字节，报 `source code string cannot contain null bytes`。
   **本地自己查不出来**（bsdtar 读回归档时自动剥离它们，`tar -tzf` 是干净的），
   所以加了 `tools/check-artifact-clean.py`（用 Python `tarfile`，忠实列成员）。
   修法是 `COPYFILE_DISABLE=1` ——**`--exclude='._*'` 排不掉**，因为那些成员是
   打包时从 xattr **动态合成**的虚拟成员，根本不经过 exclude 匹配。

### 已知问题 / 限制

- 灰度渲染后**发票图没有颜色**。分辨率不变（300 DPI），只是 RGB → 8 位灰度。
- SWAP 已配好（1 G，`vm.swappiness=10`）但**没做压力实测** —— 没有制造内存压力去验证
  它真的接住了。
- 打印预览每次切开关仍会**重拉整份 HTML**（打印预览本来就是整页结构，这是已知取舍）。
- GitHub 推送因代理未监听**仍未完成**，待网络恢复后补 `git push origin master`（纯存档，不影响生产）。
