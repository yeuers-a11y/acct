# 财务记账系统

> 面向中小企业财务人员的在线会计系统。
>
> 一套账从期初建账、凭证记账、月末结转损益、期末结账，一路走到总账、明细账、资产负债表与利润表，全链路在同一个系统里闭环；在此之上提供受信任插件扩展，以及给外部 AI 用的 MCP 财务数据服务（查询只读；改账走待审提案，免验证的账务动作直接执行；报表模板可直接改）。

---

## 目录

- [它能做什么](#一它能做什么)
- [技术架构](#二技术架构)
- [快速开始](#三快速开始)
- [常用命令](#四常用命令)
- [仓库结构](#五仓库结构)
- [HTTP API](#六http-api)
- [配置](#七配置)
- [插件系统](#八插件系统)
- [MCP 财务数据服务](#九mcp-财务数据服务)
- [计划任务](#十计划任务)
- [测试](#十一测试)
- [CI](#十二ci)
- [部署](#十三部署)
- [桌面客户端](#十四桌面客户端)
- [文档索引](#十五文档索引)

---

## 一、它能做什么

### 会计主线

系统以 **(账套, 会计年度)** 为记账单位，而不是笼统的「一个账」。同一个账套的科目表按年度各有一份，跨年要年度结转，期初余额在启用和结转两处落地。

| 环节 | 能做什么 |
| --- | --- |
| **建账** | 新建账套、设定启用年月、生成全年会计期间、安装科目表 |
| **期初** | 手工录入期初余额，或从用友 U8 / 畅捷通导出的 `.xls` 导入 |
| **凭证** | 增删改查、记账 / 反记账、批量删除、拆分、导入 Excel、发票批量录入 |
| **整理** | 按规则批量整理凭证（两阶段 plan / apply，先看方案再落库） |
| **结账** | 结转损益 → 结账、反结账（支持批量）、年度结转 |
| **账簿** | 科目余额表、总账、明细账、试算平衡 |
| **报表** | 资产负债表、利润表模板 + 自定义模板设计与公式编辑 |

**结转损益**是这套系统里最讲究的一处：

- 「哪些科目参与结转」只有一份定义（`app/accounting/periods.py`），结转和结平校验共用它。写成两份的直接后果是 —— 本年利润一旦被标成结转科目，那个期间就永远结不了账。
- 只有损益类科目能结转，且**永远排除本年利润** —— 它是结转的目的科目，不是被结转的对象。
- 每个损益科目都能单独关掉结转（`carry_forward`），允许「故意不结转」。
- 本年利润科目可以手工指定，不靠编码去猜。

**年度结转**把本年期末余额按**科目编码**搬到下一年（编码是跨年度唯一稳定的对应关系，id 跨年根本不是一回事）。所以新年度里同一编码**改了科目名**（内容已经不同了）时，结转会**先停下来问一次** —— 把「哪个编码、从什么名字、改成了什么名字、要搬多少钱」摆成一张并排对照表，人确认了才继续。这种错系统自己查不出来：借贷仍然平衡、期初连续性也过、报表照样出得来。

### 数据进账

| 来源 | 方式 |
| --- | --- |
| Excel 凭证 | `.xlsx` 导入，上限 20MB / 5000 张凭证 |
| 期初余额 | 手工录入，或用友 U8 / 畅捷通 `.xls` 导入 |
| 报表模板 | 用友 UFO 5.10 / 8.00 的 `.rep` / `.rbk` 模板迁移 |
| 发票 | PDF 批量上传 → 文本层提取（可选 OCR）→ 字段解析 → 生成凭证草稿 |
| 银行对账单 | Excel / 网页版 / CSV / PDF 上传 → 流水行 → 一张流水一张凭证；命中流水的发票自动切到对应银行账户 |
| 插件 | 插件自己的导入通道，走宿主统一的上传与审批流程 |

### 流水对账

- **是什么**：与「发票导入」**同级**的独立功能（侧栏：填制凭证 / 发票导入 / 流水对账 / 期末结账）。
- **上传什么**：网银导出的对账单 —— `.xls` / `.xlsx` / 网页版表格 / CSV / PDF 都认，
  **按文件内容识别格式，不看扩展名**（这一批真实样例里就有三份扩展名是假的）。
- **绑账户**：一份对账单绑定一个现金科目（1002 下面的子科目，一账户一份）。
- **两件事**：① 流水按规则生成凭证（一张流水一张凭证）；② 发票按「金额 + 收支方向」
  命中流水后，结算科目自动跟到那个账户上 —— 命中不到就回落到「自动制证配置」里的科目并说明原因。
- **对账**：对账单期末余额 vs 账面余额（含未记账），差额用「未入账流水净额」解释。
- **认不出来的格式**：页面上手工指定各列是什么，当场重解析；确认后「记住这个格式」，
  下次同一家银行的文件自动套用。

### 报表与打印

- **报表**：内置资产负债表、利润表；支持模板复制、改行列、改公式、手工改单元格、导出 Excel。
- **公式引擎**：手写的递归下降解析器，**刻意不用 `eval`** —— 报表公式来自用户输入，`eval` 在这里等于一个可执行注入面。
- **打印**：HTML + CSS 渲染，屏幕预览即打印结果。导出 `.html` 与 `.xlsx` 两条通道，共用同一份「账簿 → 打印行」适配与合计/试算逻辑。PDF 走浏览器「另存为 PDF」，服务器上不维护字体包和排版引擎。

### 平台能力

| 能力 | 说明 |
| --- | --- |
| **多账套隔离** | 用户按账套授权，角色分 OWNER / ACCOUNTANT / VIEWER，写操作统一在 `require_book_write` 处拦截 |
| **审计日志** | 关键操作全量留痕，管理员可查 |
| **登录防护** | 账号渐进锁定（前两轮 5 → 10 秒**递增延迟**，第 3 轮起转入**分钟级硬锁**：30 → 40 → 50 …，上限 `LOGIN_LOCK_MAX_MINUTES`）+ IP 节流 + 可信代理解析 |
| **登录状态不限时** | 登录令牌没有到期时间（`ACCESS_TOKEN_MINUTES=0`）：只由**登出**（单枚吊销）、**改口令/停用**（账号级撤销）、**密钥轮换**三者终结 —— 见 ARCHITECTURE.md §9.9 |
| **二次验证** | 管理员邮箱 MFA：验证、轮询、重发、重新认证 |
| **数据安全** | 账套数据导出 → gzip → SHA256 → 阿里云 OSS，按日/周档位保留。制品的**静态加密由 OSS 服务端加密（SSE）承担**（桶上的默认加密规则，2026-10-26 起本项目不再在客户端加密）；SHA256 只是**校验和**，不提供机密性。**发票 PDF 与对账单原件也进备份**：它们按内容寻址存在一个原件池里（`{prefix}/blobs/{sha256}`），同一份原件一辈子只占一份空间 —— 备份跑多少次都不涨 OSS 额度 |
| **邮件通知** | SMTP 事件通知，带发送频率限制 |
| **计划任务** | 外部 cron 驱动，租约领取 + 咨询锁，支持插件注册自己的周期任务 |
| **插件扩展** | 受信任插件：自带后端接口、前端页面、数据表、账套级配置、hook、定时任务 |
| **MCP 服务** | 14 个查询工具 + 3 个提案工具 + 2 个报表工具 + 2 个对账关联工具（共 21 个）；要身份验证的动作 AI 不能替人确认，免身份验证的账务动作由它直接执行；报表模板改动直接落库（不生成提案） |

---

## 二、技术架构

| 层 | 选型 |
| --- | --- |
| 前端 | Vue 3.5 + Vite 6 + Element Plus 2.9 + Pinia 2 + vue-router 4（hash 模式） |
| 后端 | FastAPI + SQLAlchemy 2.0 声明式（`Mapped[]`）+ Pydantic Settings |
| 数据库 | PostgreSQL 16 + Alembic（35 个迁移版本） |
| 认证 | JWT Bearer + `pbkdf2_sha256` 口令散列 + 可选管理员 MFA |
| 插件 | 自研 SDK（`API_VERSION = 1.2.0`），Ed25519 全包签名 |
| AI 集成 | MCP 2.3（Streamable HTTP，查询 + 待审提案） |
| 桌面端 | PyInstaller 打包的 Windows 壳，零第三方运行时依赖 |

### 两个值得知道的设计决定

**账簿聚合只有一份实现。** `app/ledger/engine.py` 是全系统唯一的账簿引擎，抽象成三个原语：期初、借方累计、贷方累计，期末 = 期初 + 借 − 贷。余额表、总账、明细账、试算平衡、报表取数全部从这里出，所以这几种账不可能互相打架。

**报表取数有两个口径，差异恰好是结转凭证。** `for_ledger` 与 `for_report` 刻意分开 —— 结转损益生成的凭证是系统生成的，不属于用户的日常业务，所以在报表口径里要剔掉，否则利润表会被自己的结转凭证算两次。

---

## 三、快速开始

### 环境要求

| 依赖 | 版本 |
| --- | --- |
| Python | 3.11+ |
| Node.js | 22+ |
| PostgreSQL | 16 |
| Docker | 需要（本地跑数据库容器 `cwq-pg`） |

### 拉起开发环境

```bash
# 1) 后端依赖
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
cd ..

# 2) 准备配置
cp .env.example backend/.env
#    至少把 DATABASE_URL 指到本地 PostgreSQL，
#    并把 JWT_SECRET 换成一个真实随机值

# 3) 建表 + 护栏 + 内置报表 + 演示数据
cd backend
.venv/bin/python scripts/init_db.py --reset
cd ..

# 4) 起环境（数据库 + 后端 :8000 + 前端 :5173）
./dev.sh
```

打开 <http://127.0.0.1:5173>。

`init_db.py` 会播种两个账号：`admin`（管理员）与 `zhangsan`（普通用户），密码均为 `123456`。**上线前必须改掉。**

想先看一份填满数据的账套（1~11 月已结转已结账、12 月未结转未结账，正好可以上手试结转损益 → 结账 → 年度结转）：

```bash
cd backend && .venv/bin/python scripts/seed_demo.py
```

### 关于 `dev.sh`

四个子命令：

```bash
./dev.sh          # 启动（默认）
./dev.sh stop     # 停掉
./dev.sh status   # 看状态（真的发请求，不靠 pid 文件猜）
./dev.sh doctor   # 诊断并修复「端口在监听但没人应答」
```

几个刻意为之的行为：

- **预检在进程起来之前。** schema 版本对不上、数据库连不上，直接报错退出，不留一个「端口在监听但没人应答」的僵尸进程。
- **启动成功以探到应答为准。** 探不到就清理、返回非零，绝不打印「好了」。
- **停是 TERM → 等 → KILL 整个进程组。** uvicorn `--reload` 的 reloader 父进程阻塞在 `os_waitpid` 时，单发 SIGTERM 杀不掉。
- **开了插件就不热重载。** `PLUGIN_ENABLED` 为真时改走 `scripts/start_server.py`（supervisor），因为插件的 worker 屏障依赖启动代号，`--reload` 每次重载都换 worker，屏障永远凑不齐。改后端代码就 `./dev.sh stop && ./dev.sh`。

---

## 四、常用命令

### 后端

```bash
cd backend

# 全量测试（xdist 并行，默认 -n 6）
.venv/bin/pytest

# 只跑改动相关的用例
.venv/bin/python scripts/test_changed.py

# 数据库迁移
.venv/bin/alembic upgrade head

# 启动（开发）
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload --reload-dir app

# 启动（多 worker，与生产同构）
.venv/bin/python scripts/start_server.py --host 127.0.0.1 --port 8000 --workers 2
```

### 前端

```bash
cd frontend

npm run dev      # 开发服务器 :5173（/api 代理到 :8000）
npm run build    # 构建到 dist/
npm run preview  # 预览构建产物
npm test         # node --test tests/*.test.mjs
```

### 其他

```bash
# 插件状态检查（等待 worker 屏障）
cd backend && .venv/bin/python scripts/plugin_status.py --wait 30

# 计划任务看门狗
cd backend && .venv/bin/python scripts/scheduler_watchdog.py

# 账套数据备份到阿里云 OSS
cd backend && .venv/bin/python scripts/backup_to_oss.py

# 从 OSS 下载的归档恢复（数据库；原件一并从 OSS 原件池取回）
cd backend && .venv/bin/python scripts/backup_to_oss.py --restore /tmp/book-1-20261001.json.gz

# 只补回原件（发票 PDF、对账单），不动数据库
cd backend && .venv/bin/python scripts/backup_to_oss.py --restore-files /tmp/book-1-20261001.json.gz
```

### 审计修复的取证命令

2026-10-25 那次审计的修复状态**不靠文档说了算**，靠这几条命令（退出码即结论）：

```bash
# ① 审计报告 §7 路线图 50 项：逐项找代码证据，找不到就是 FAIL
#    退出码：0 全过 / 1 有项目 FAIL（这一条已经接进 CI 的 backend job）
python3 tools/audit_roadmap_check.py

# ② 插件沙箱的四条复核主张：不成立 = 0；--mutate 加跑变异证明
#    （把防线改回旧行为，确认对应用例会红）
python3 tools/audit_plugin_sandbox_recheck.py --mutate

# ③ 上线前的存量数据体检（**只读**，读 .env 里那个库）
#    退出码：0 通过 / 2 阻断（重复分录行号，不能上线）/ 3 提示 / 1 体检自己没跑成
cd backend && .venv/bin/python scripts/data_health_check.py
```

---

## 五、仓库结构

```
.
├── backend/                  FastAPI 后端
│   ├── app/
│   │   ├── api/              路由层（13 个 router + schemas）
│   │   ├── accounting/       会计业务服务（凭证、期间、年度、初始化、整理、导入）
│   │   ├── ledger/           账簿聚合引擎与查询
│   │   ├── reports/          报表公式引擎、求值、模板导入
│   │   ├── printing/         打印模板、Excel 生成、预览适配
│   │   ├── invoice/          发票解析、OCR、存储
│   │   ├── bankstatement/    银行对账单解析（容器 / 网格 / 语义三层）、台账、流水制证
│   │   ├── plugins/          插件加载、安装、签名、权限、hook、worker
│   │   ├── mcp/              MCP 查询与待审提案工具
│   │   ├── scheduler/        计划任务调度
│   │   ├── backup/           备份、保留策略、OSS 客户端
│   │   ├── notify/           邮件通知与 MFA
│   │   ├── seed/             内置报表、用友 422 科目表、凭证号
│   │   ├── models/           SQLAlchemy 模型
│   │   └── core/             配置、数据库、鉴权、锁定、schema 版本、审计
│   ├── migrations/           Alembic 迁移（41 版）
│   ├── scripts/              初始化、播种、备份、预检、supervisor、插件工具
│   └── tests/                pytest 用例
├── frontend/                 Vue 3 前端
│   └── src/
│       ├── views/            页面组件
│       ├── components/       通用组件（含打印相关）
│       ├── router/           路由与导航结构
│       ├── stores/           Pinia（session / tabs）
│       ├── composables/      组合式逻辑
│       ├── api/              接口封装
│       ├── utils/            金额、纸张、打印模板、拼音搜索等
│       └── plugins/          插件前端运行时
├── plugins/                  内置插件源码（民宿报销的源码仍在库外）
│   ├── com.cwq.periodic/     周期记账
│   └── com.cwq.sharedcard/   共享卡对账
├── deploy/                   发布脚本、systemd 单元、nginx 配置、CDN 部署指南
├── tools/
│   ├── uitest/               Playwright 一次性 UI 探测脚本（不是回归测试）
│   └── desktop-shell/        Windows 桌面壳
├── docs/                     插件文档、模板导入样例
├── dev.sh                    开发环境一键脚本
└── ARCHITECTURE.md           架构说明（细节级，长文档）
```

---

## 六、HTTP API

所有业务接口以 `/api` 为前缀，用 JWT Bearer 认证。`{book_id}` 是账套 ID。

| 前缀 | 业务域 |
| --- | --- |
| `/api/auth` | 登录、注册、`/me`、改密码、MFA（verify / poll / resend / reauth） |
| `/api/system` | 用户与账套授权、审计日志、MFA、登录防护、注册开关、OCR、邮件通知、备份、计划任务 |
| `/api/system/mcp-tokens` | MCP 令牌签发 / 轮换 / 吊销 |
| `/api/system/plugins`、`/api/plugins/*` | 插件安装、启用、升级、卸载、用户授权、清单与资产 |
| `/api/books` | 账套、初始化、期初余额、期间、结转损益、结账 / 反结账、年度结转 |
| `/api/books/{book_id}/subjects` | 科目树、扁平列表、常用科目、增改删、科目导入 |
| `/api/books/{book_id}/vouchers` | 凭证增删改查、记账 / 反记账、批量删除、整理、导入、拆分、期间检查 |
| `/api/books/{book_id}/invoices` | 发票配置与规则、批次上传 / 预览 / 提交 / 作废 |
| `/api/books/{book_id}/bank-statements` | 对账单上传 / 重新解析 / 流水行 / 制证计划与提交 / 余额核对 / 原件下载 |
| `/api/books/{book_id}/bank-statement-rules`、`…-profiles` | 流水科目规则、格式画像 |
| `/api/books/{book_id}/ledger` | 余额表、总账、明细账、凭证余额 |
| `/api/books/{book_id}/print` | 打印模板、凭证 / 余额表 / 总账 / 明细账 / 报表的 `.html` 与 `.xlsx`、预览 |
| `/api/reports` | 报表模板、设计与渲染、单元格、行列增删改、复制、模板导入 |
| `/api/scheduler/tick` | 外部 cron 触发入口（HMAC 密钥校验） |
| `/api/mcp` | MCP 查询与提案服务（Streamable HTTP，stateless；无确认工具） |
| `/api/books/{id}/mcp-proposals` | 本人提案列表、双栏详情、Web 密码确认及驳回 |
| `/api/health`、`/api/ready` | 存活 / 就绪探针 |

**接口文档在生产环境默认关闭** —— `/openapi.json` 不是一张无害的静态图，它是一份完整的路由表加每个字段的约束，等于主动告诉未授权方「这个系统有哪些入口、各自要什么」。开发环境可用 `/docs` 查看。

`/api/health` 只证明进程活着，不碰数据库；`/api/ready` 才会真查库并校验 schema 版本。

---

## 七、配置

配置来自环境变量与 `backend/.env`，完整清单见 `.env.example`（125 个键）。按类别摘录：

| 类别 | 关键变量 |
| --- | --- |
| 运行环境 | `APP_ENV`（dev / prod）、`LOG_LEVEL`、`DATABASE_URL`、`DB_POOL_*` |
| 认证 | `JWT_SECRET`、`JWT_ALGORITHM`、`ACCESS_TOKEN_MINUTES`（0 = 登录状态不限时）、`ADMIN_TOKEN_MINUTES` |
| 登录防护 | `LOGIN_MAX_FAILURES`、`LOGIN_LOCK_MINUTES`、`LOGIN_LOCK_MAX_MINUTES`、`LOGIN_IP_*`、`TRUSTED_PROXIES` |
| 插件 | `PLUGIN_ENABLED`、`PLUGIN_ROOT`、`PLUGIN_TRUSTED_KEYS`、`PLUGIN_REVOKED_KEYS`、`PLUGIN_MAX_*`、`PLUGIN_LEASE_SECONDS`、`PLUGIN_ISOLATION` |
| 导入与发票 | `IMPORT_MAX_BYTES`、`IMPORT_MAX_VOUCHERS`、`INVOICE_STORAGE_DIR`、`INVOICE_OCR_*` |
| 通知与 MFA | `SMTP_*`、`NOTIFY_*`、`ADMIN_MFA_*` |
| 备份 | `OSS_*`、`BACKUP_ENABLED`、`BACKUP_KEEP_DAILY_DAYS`、`BACKUP_KEEP_WEEKLY_DAYS` |
| MCP | `MCP_ENABLED`、`MCP_MAX_PAGE_SIZE`、`MCP_MAX_RANGE_MONTHS`、`MCP_MAX_CALLS_PER_HOUR`、`MCP_WRITE_PROPOSALS_ENABLED`、`MCP_ACCOUNTING_PROPOSALS_ENABLED`、`MCP_REPORT_WRITES_ENABLED`、`MCP_REVIEW_BASE_URL` |
| 跨源（动静分离） | `CORS_ALLOW_ORIGINS`（**默认空 = 不开 CORS**；只有前端与 API 不同源时才配） |

生产环境的配置校验是 **fail-closed**：缺关键项或仍在用默认密钥就拒绝启动。开发环境用 `APP_ENV=dev` 跳过。

`DATABASE_URL` 一律由应用自己的 settings 读取 —— `alembic.ini` 里**故意不写** `sqlalchemy.url`。写死一份就多出一个可能和实际配置对不上的地方，而「迁移打在哪个库上」对不上，破坏性变更打错库的后果无法挽回。

---

## 八、插件系统

### 契约

当前公开契约为 **SDK 1.2.0 / CWP 1**。

| 部件 | 必需 | 用途 |
| --- | --- | --- |
| `plugin.json` | 是 | 声明身份、兼容的 SDK 版本、权限、入口、菜单、数据表 |
| `backend/main.py` | 是 | 导出 `register(registrar, ctx)`，注册自己的接口与 hook |
| `frontend/index.js` | 否 | 导出接收 `host` 的组件工厂 |
| `migrations/versions/*.py` | 按需 | 创建或升级自己的数据表 |
| `frontend/style.css` 等 | 按需 | 前端静态资源，必须随包签名 |

源码目录用于开发，`.cwp` 是上传格式。签名工具根据源目录生成文件清单与签名字段，**源目录里的 `plugin.json` 不要手工填 `files` 和 `signature`**。

### 权限

10 项白名单：`ledger:read`、`book:read`、`book:write`、`subject:read`、`voucher:write`、`plugin_data:rw`、`audit:write`、`settings:rw`、`upload:read`、`import:rw`。

插件不复制宿主的登录逻辑，也不直接操作宿主数据库 —— 它拿到的 `ctx` 是一个窄 SDK：只返回已序列化的结果，复用宿主的账套、角色与凭证护栏。过滤 DSL 不允许拼 SQL。

数据表名强制 `plugin_<hash>_` 前缀，`scope` 分 `book`（账套级）与 `global`。

### 安装与信任

`.cwp` 包必须通过 Ed25519 签名，签名密钥在 `PLUGIN_TRUSTED_KEYS` 里。安装时**与加载时**各做一次静态扫描（import 白名单 + 能力面判定），**插件不能引入 `mcp` / `fastmcp`** —— MCP 是主应用内建模块，不是插件形态。

> **信任边界要说清楚（别把签名当成了"代码无害"的证明）。**
>
> 签名只证明「这个包来自持有 trusted key 的一方」，**不证明包内代码无害** —— 所以静态扫描是独立的第二道闸，它拒掉的是「拿到宿主能力」的写法：非白名单模块、内建能力名（`eval` / `exec` / `open` / `__import__`，**换别名同样拒**）、双下划线名字（`__builtins__` / `__loader__` / `__spec__` / `__dict__` 等，它们能把内建能力重新拿回来）。
>
> 但扫描**不是沙箱**：插件代码在宿主 worker 进程内执行，没有进程隔离。**插件被攻陷或供应链投毒时，它能读到的就是宿主能读到的一切**（含 `.env` 里的凭据）。因此「只安装管理员信任的插件」是这套机制的前提，静态扫描是**防手滑**的那一层，不是**防投毒**的那一层。

多 worker 部署下插件有 **worker 屏障**：所有 worker 必须携带同一个启动代号就绪，缺一个就 fail-closed（503）。主服务活着不代表插件可用。

### Hook 与任务

- **Hook**：目前只有 `on_period_close`（期间结账后触发）。
- **任务**：`plugin.json` 的 `tasks` 支持 `interval` 与 `cron` 两种调度。

### 内置插件

| 插件 | 版本 | 源码入库 | 做什么 |
| --- | --- | --- | --- |
| `com.cwq.periodic` 周期记账 | 1.6.0 | 是 | 为每个账套维护每月固定支出的规则（日期、分录、科目、摘要、金额），按月生成凭证。可手动执行；宿主每日扫描当月自动生成，结账时补记漏掉的月份。**另含跨期摊销计划**：一笔总额分 N 期，每期一张摊销凭证，期数与尾差自动算清，已摊金额从台账现算 |
| `com.cwq.sharedcard` 共享卡对账 | 2.9.11 | 是 | 一张卡被多个账套共用时的对账：接续多份对账单得到银行侧连续资金线，按各成员账套登记科目连出账面侧逐笔余额，候选匹配后由人确认归属；**允许容缺对应**，两侧差额不等也能先连，差额原因随组保存并在核对记录里显示；**容缺只标记流水侧已对上，账面那头的凭证继续留在待核对列表**，补到的流水接回原来那一组、差额随之缩小；同额重复分录逐条保留真实 ID（摘要不同也按行号各发一个），净额调账组单独标注；**支持不选流水的账面互抵**（一借一贷、借贷合计相等）；**分录侧按净额算**——民宿调账分录可与真实付款同组、反向抵掉一部分，银行只认领差额。**卡归创建它的账号所有**；两条线与候选经 MCP 开放给 AI 查（只读）；**没有对账单的卡也能按期间直接导出账面明细账，MCP 也读得到它的账面明细账**；导出流水明细与流水对账页共用同一份资金线工作簿；流水与凭证的关联（已记录的人工核对组，一对多、多对多）可经 MCP 双向查询；同一份对账单可以再传，重复流水按行忽略，卡上已有这一期就只留一份 |
| `com.cwq.reimburse` 民宿报销 | 1.4.0 | 否（只在开发机工作区） | 上传门店报销明细工作簿，按表页名关联账套、关键词映射科目，整批生成凭证。科目规则全账套共用一份，少数账套科目不一样时可单独覆盖；贷方摘要与凭证备注取规则页的「摘要模板」 |

**交付方式对三个插件都一样**：「本机源码 → 私有密钥签名 → `.cwp` 上传生产」。
签名私钥不在仓库里，仓库里那份源码**不能**替代签名构件去发布。

**为什么两个插件的源码进了仓库**：原先整目录被 gitignore 排除，理由是「宿主构建、
测试、CI、部署与文档都不引用该目录」—— 这句话后来不成立了：后端与前端的插件
用例、以及 CI 里那场浏览器演练，都在**真实插件源码**上跑，而源码缺失时它们是
**整段跳过**的（干净 checkout 也就是 CI 里等于零覆盖）。入库把这片覆盖补回来。

共享卡的 `backend/main.py` 与 `frontend/index.js` 是**构建产物**（由
`tools/build_sharedcard_plugin.py` 组装），连同生成物一起入库；漂移由 CI 那道
「构建产物与入库版本逐字一致」的闸门挡住。

---

## 九、MCP 财务数据服务

挂载在 `/api/mcp`，Streamable HTTP（stateless），供外部 AI agent 查账及提出待审修改。

**原查询保持只读。要身份验证的修改只能提交提案，不能由 AI 执行**：用户必须打开本站审核链接，以本人 Web 身份核对双栏预览并重新输入当前密码，确认后才保存为未记账凭证。**免身份验证的账务动作（记账/反记账、结转损益、结账/反结账等）由 AI 直接执行并落库**，回执带 `executed_directly=true`，没有审核链接。**提案能力默认全开**：不再按密钥开关，界面上也没有这两个开关；真正拦住提案的是服务端总开关与轮换宽限期。

| 分组 | 工具 |
| --- | --- |
| 导航 | `list_books`、`list_periods`、`find_subjects`、`accounting_context` |
| 明细 | `search_vouchers`、`ledger_balance`、`list_fund_sources`（`book_id` 必填）、`get_fund_line` |
| 分析 | `income_expense_trend`、`render_report` |
| 共享卡账面 | `get_shared_card_ledger_line`（银行侧用 `get_fund_line`，两侧由 agent 自己逐笔比） |
| 共享卡关联 | `get_shared_card_voucher_links`（已记录的人工核对组：一条关联可含多笔流水、多张凭证）、`link_shared_card_vouchers`（建立关联）、`unlink_shared_card_vouchers`（撤销整组关联，改关系就先撤后建）；两者默认关，`MCP_SHAREDCARD_WRITES_ENABLED` 打开 |
| 普通账户账面 | `get_account_ledger_line`（与共享卡账面侧同一套字段，余额带符号 `book_balance`） |
| 提案与账务变更 | `propose_voucher_changes`、`propose_accounting_changes`、`get_change_proposal` |
| 报表模板 | `get_report_design`（读结构：行、列、取数口径、每格公式、结构指纹）、`modify_report`（改属性/行列/公式、增删复制模板） |

管理员可在 `/api/system/mcp-tokens` 签发、轮换和吊销令牌；本人在“外部拓展”管理自己的密钥。有调用频次上限、单次最大页数、最大查询月数、语句超时，并记录审计日志。

受控写入的启用条件：配置 `MCP_WRITE_PROPOSALS_ENABLED=true` 与可信的 `MCP_REVIEW_BASE_URL`（生产使用 HTTPS）。**报表模板是另一条独立的写路径**：它不走提案、不需要二次审批，由 `MCP_REPORT_WRITES_ENABLED=true` 单独放开（默认关），另要令牌是本人当前那枚、且持有人在目标账套是 OWNER 或管理员；账套已收起时一律拒绝。首期每张提案只属于一个账套、一个会计年度（年度内可跨月；只给单月则只覆盖那一期），最多 500 个动作、5000 条分录，30 分钟有效；整批保存或整批回滚。链接可以重复查看，但确认、驳回或到期后不能再执行；链接不代替登录授权。来源令牌停用、吊销、轮换或权限撤回会阻止旧待审提案执行。关闭全局开关同时停止新提案与待审确认，不反向撤销已确认的业务。

修改前用 `search_vouchers` 查那批未记账凭证（默认已含未记账；用 `status=UNPOSTED` 确认它仍未记账）并带上完整分录（`include_entries=true`），携带返回的 `version` 提案；超时必须使用原 `idempotency_key` 恢复，不换键重做。`get_change_proposal` 用于查询状态和正式回执，不是继续执行入口。任意 SQL 不在开放范围（凭证日期可在同一年度内改到另一个月，跨月时按目标期间重发号）。设计及验收契约见 [MCP 受控写入方案](docs/MCP受控写入方案_20261114.md)。

**第二阶段：账务变更（`propose_accounting_changes`）。** 删除凭证、科目维护、记账/反记账、凭证整理、结转损益、结账/反结账。服务端按动作判定是否要身份验证：**要验证的**（删除凭证、有余额的科目改名、距今超两个月的整理）生成待审提案，本人复核当前密码后才落库；**免验证的**（记账/反记账、结转损益、结账/反结账、科目创建/删除、无余额的科目改名、科目改编码、两个月以内的整理）**当场直接执行并落库**，回执里 `executed_directly=true`，**不给审核链接**。服务端总闸 `MCP_ACCOUNTING_PROPOSALS_ENABLED`（默认关闭）管这一档，令牌侧不再单独开关。

工具返回面向 agent 做了瘦身：`search_vouchers` 默认只给凭证头和合计（看分录时传
`include_entries=true`），`ledger_balance` 可按
科目过滤和分页。`render_report` 默认紧凑：只给有值的单元格，列名与列口径在顶层
`columns[]` 里声明一次（不再逐格重复），隐藏行不返回（要全部单元格传
`include_empty=true`、要隐藏行传 `include_hidden=true`、要公式传 `include_formula=true`）。
**默认口径含未记账凭证**：取凭证金额的四个工具（`search_vouchers`、
`ledger_balance`、`income_expense_trend`、`render_report`）默认**已记账与未记账都读** ——
当期通常还没结账，未记账凭证是常态，一次调用就该拿到完整事实，不必再补传参数
重来一次；逐笔返回的凭证（`search_vouchers` 的 `items[]`）带 `status="UNPOSTED"`，
余额、趋势、报表是聚合结果，账状态看 `coverage` —— 回答用户时要说明「有凭证，但还没记账」。
要只看已记账传 `include_unposted=false`。
「钱到底付出去没有」由 agent 用 `search_vouchers` 的分录（带 `counterparty_cash`）
自己判：对方是现金类科目才是付了，对方是负债类只是计提，**对方是损益类（内部抵消）
或权益类（结转）则不是付款依据**，`counterparty_cash=false` 不等于没付。
**含未记账的余额与报表是「预计口径」** —— 那些凭证记上账（或被改、被删）后数会变，
notes 里会写明「预计余额 / 草稿口径的预计报表」，别当定稿引用。
**报表有质量闸**：模板引用了本科目表没有的科目、资产负债表不平且差额不是未结转损益、
利润表净利润与同口径收支趋势对不上，这三种情况**直接报错、不给可能错的数字**；
确实要拿降级结果时传 `allow_degraded=true`，返回体带 `quality=DEGRADED` 与
`checks`（差多少、缺哪几个科目）。资产负债表的右半侧行名在 `rows[].right_label`、
列归属在 `columns[].side`（LEFT 资产侧 / RIGHT 负债权益侧）。
`income_expense_trend` 的同比只比**同月区间**，比较的两段区间写在 `yoy_basis` 里。
`search_vouchers` 的显式日期区间**超出本次年度窗口直接报错**
（不会被悄悄夹窄成「0 条」），`group_by` 的分组默认按 |净额| 降序取前
`group_limit`（默认 50）组、可用 `group_page` 翻页，而 `group_total` 与
`group_totals` 始终是**全部分组**的合计。`ledger_balance` 传
`group_by_period=true` 可一次拿到窗口内每一期的期初/借方/贷方/期末。
`list_fund_sources` 必须传 `book_id`：只列**这一本账**的资金卡 —— 启用中的 1002 末级
银行科目（无对账单的标记 `has_statement=false`，不再从账户清单消失），以及「这本账是它的
**启用**成员」的跨账套共享卡；命中后 `members` 完整列出全部启用成员（不裁剪），
`member_book_count` 也按启用成员计，停用成员既不命中也不展示。`book_id` 没有访问权限时
报 `forbidden`，**不返回空列表**（空列表会被读成「这本账没有资金卡」）。
科目名与所属年度明确返回。
`get_fund_line` 按资金卡返回跨对账单的连续资金线，可用 `order=desc` 查最近交易；
分页或倒序不改变全范围余额链。资金线合并可证明的重复来源，并把余额断点与无法校验项
定位到来源文件、原行号和差额。流水 `POSTED` 仅表示已关联凭证，不代表凭证已记账。
`get_shared_card_ledger_line` 读共享卡的**账面侧**（各成员账套登记科目上的逐笔分录
与逐期余额）—— 它**不必先上传对账单**：没有对账单时期间来自各账套自己的会计期间，
返回体标 `bank_available=false`，`notes[]` 说明银行侧是空的。
`get_account_ledger_line` 读**普通账户**的账面侧：与共享卡账面侧**同一套行字段**
（逐笔 + 每笔之后的余额、逐期期初/借方/贷方/期末），余额带符号（借正贷负）。
普通账户没有人工核对组，`reconciled` 恒为 `false` —— 它只说明此刻不在任何有效组里，
与两侧余额是否相等、凭证是否记账都无关，也不等于从未核对过；`id` 同样恒为 `null`
（宿主明细账不暴露分录主键）。银行侧继续用 `get_fund_line`。
`income_expense_trend` 与 `render_report` 可传 `book_ids` 一次查多本账：
`book_id` 仍是**锚点**，顶层就是锚点那本的数，附加账套逐个放在 `books[]` 里
（各自 `status` / `coverage` / `error`）。**不提供跨账套合计** —— 没有抵消口径的
汇总会把内部往来重复计数，需要集团口径请先在账上做抵消。
报表跨账套要求 `period_code` 与内置 `template_code`（账套内的 `period_id` /
`template_id` 各本各不相同，跨账套传它们会直接报错）；`book_ids` 只作用于它涉及的
附加账套，列表去重后只剩锚点时就按单账套处理，返回体与不传完全一致。
共享卡能力未部署或不支持时返回中文 `not_supported`，不暴露内部插件版本要求；
业务错误同时以结构化回执和相同 JSON 文本返回，兼容只读文本的客户端。
账套有自定义报表模板时，`accounting_context.templates` 会把它排在内置模板前面，
并优先返回自定义模板的 `template_id`。

MCP SDK **定版安装**（`mcp==2.3.0`），不写 `>=` —— 它的传输、工具注册方式与错误语义在 2.x 与 1.x 之间不兼容，而 MCP 的出参是给 AI agent 读的，行为漂移的表现是「agent 某天开始答错」，没有报错、没有堆栈。

### 给 agent 用的 MCP 说明

MCP 服务连接时会直接提供工具选择、参数契约、数据口径和错误处理说明；查询结果还会
携带 `caliber`、`notes[]` 和 `coverage`。Agent 应先读这些字段，再把“已付”“还没记账”
等内部状态翻译成用户听得懂的业务结论。口径说明跟随服务实现更新，不再依赖单独维护的
项目级 Skill。

工具说明**只有一个来源**：工具函数的 docstring。注册时若另传一份说明，SDK 会按
“显式参数优先”静默覆盖它——工具照常工作，但模型拿到的是残缺说明（不报错，只说错话）。
所以注册处的说明与 docstring 不一致时服务**启动即失败**，并由
`tests/test_mcp_tool_descriptions.py` 钉住：说明不能退化成占位句，最容易说错话的
几个口径点（计提不等于付款、金额筛的是单条分录、跨年科目是两个 id、余额方向按符号
判定）必须留在说明里。

---

## 十、计划任务

由外部 cron 每分钟调 `/api/scheduler/tick` 驱动（HMAC 触发密钥校验，成功返回 202）。

领取机制：租约领取（默认 600 秒）+ PostgreSQL 咨询锁，保证同一任务不会被多个进程重复执行。

内置系统任务：

| 任务 | 调度 | 做什么 |
| --- | --- | --- |
| `oss_backup` | `47 3 * * *` | 逐账套导出 → gzip → SHA256 → 传 OSS → 按档位清理。单账套失败不阻断，全灭则非零退出 |
| `plugin_import_cleanup` | 每 60 分钟 | 清理过期的插件导入批次 |

插件任务由各自的 `plugin.json` 声明，宿主按当前有效授权逐用户执行。

看门狗 `scripts/scheduler_watchdog.py` 每 15 分钟检查任务是否漏跑，异常时告警邮件。

---

## 十一、测试

### 后端

```bash
cd backend
.venv/bin/pytest                        # 全量，xdist 并行
.venv/bin/python scripts/test_changed.py # 只跑改动相关的
```

`pytest.ini` 默认 `-n 6` 并行，全量基线约 60~80 秒、2500+ 用例。

**测试库护栏**是这套测试的地基：`conftest.py` 会对测试库执行 `DROP SCHEMA public CASCADE`，`tests/test_test_db_guardrail.py` 是专门盯这层护栏本身的用例。CI 里显式断言护栏用例是 `PASSED` 而不是 `SKIPPED`，并断言收集到的用例数不低于 900 —— 谁想用 `-k` 悄悄把范围收窄，这一步会先红。

### 前端

```bash
cd frontend && npm test
```

用 Node 内置 test runner（`node --test`），没有 vitest / jest。覆盖金额格、账簿、插件、路由、标签页、打印等。

### UI 探测

`tools/uitest/` 下约 40 个 Playwright 脚本（`ui_voucher.mjs`、`ui_print_tpl.mjs`、`plugin_e2e.mjs` 等）用于看真实界面状态。**它们是一次性探针，不是回归测试，不进 CI。** 正式前端回归测试在 `frontend/tests/`。

---

## 十二、CI

`.github/workflows/ci.yml` 六条 job：

| Job | 内容 |
| --- | --- |
| `backend` | 全量 pytest（PostgreSQL 16 服务 + 真实 `pg_dump` / `psql`） |
| `frontend` | `node --test` 与 `vite build` |
| `docker` | 镜像必须真的构建得出来，且 `alembic.ini` / `migrations/` 在镜像里 |
| `deploy` | 发布脚本沙箱演练 |
| `plugin-browser` | 生产构建 / CSP、签名安装、两个 worker 重启、用户授权闭环 |
| `build-artifacts` | 出部署产物，依赖上面全部成功 |

`pg_dump` 必须与 `postgres:16` 同主版本，否则转储会带版本特有参数 —— CI 里显式装了 `postgresql-client-16` 并校验 `pg_dump` / `psql` 的实际版本。

`.github/workflows/desktop-shell.yml` 单独跑桌面壳：单元测试在 ubuntu（几十秒出结果），Windows 构建与真跑 exe 在 `windows-latest`。PyInstaller 的失败方式很安静 —— 它不报错，产出一个「双击没反应」的 exe，所以必须真跑。

---

## 十三、部署

### 架构

```
浏览器 / 桌面壳
      │
   nginx (TLS、限流、静态前端)
      │
   systemd: cwq-api.service  →  FastAPI (gunicorn/uvicorn workers)
      │                              │
   PostgreSQL 16            阿里云 OSS（账套备份）

动静分离后（可选，见「动静分离与 CDN 部署」）：
浏览器 → CDN（/assets/*，带哈希的 JS/CSS）→ 源站（入口 HTML + /api/）
```

### 发布铁律

`deploy/deploy.sh` 的六条：

1. **先验证再切流量** —— 产物取不到就不重启。
2. **备份上一版**，回滚是改回来，不是重新编译。
3. **表结构变更只由 Alembic 负责**，迁移前必须先备份数据库。
4. **备份失败就不迁移。**
5. **依赖与迁移的依据必须是这一版代码**，不是上一版留在现网的文件。
6. **切换必须原子，被打断必须能退回去** —— 换产物是一次 rename，全程有 trap。

生产机**不再当构建机**。CI 的 `build-artifacts` job 出产物，生产机只取产物 → 解包 → 装依赖 → 迁移 → 切产物 → 重启 → 探活。原来的「生产机跑 pytest + pnpm build」是发版尖峰里最重的一步，还要求生产机常驻 Node.js / pnpm / pytest 三套只为发版存在的工具链。

### 部署目标机：**只有一台**

本项目**只在 `43.138.178.174` 上部署**（Debian 13 + nginx 1.31.9 + PG 16.16，
应用根 `/www/wwwroot/acct.xins.live`）。

历史上部署过三台机：`8.155.171.57`（宝塔，与 tax/work/ai 等 9 个子域共用）、
`110.42.44.53`（`/opt/cwq` 布局，与 19+ 站点共用）、
以及现在的 `43.138.178.174`。**前两台已于 2026-10-24 清理完毕** ——
代码、数据库、systemd 单元、nginx 站点配置、调度 tick、`cwq` 系统用户全部移除，
两台机上本项目的其余站点**照常服务，未受影响**。

> **为什么必须只有一台**：两台机同时跑着这个项目时，两个库各自推进、
> 调度任务被领两遍，数据分叉之后无论回滚到哪台都是错的。
> 「旧机已经清干净」解决不了「有人又往旧机上发一次版」。

所以 `deploy/deploy.sh` 里有一道**目标机守卫**（`check_deploy_target`），
在发布开始前就核对本机身份，对不上直接退出：

| 判据 | 说明 |
| --- | --- |
| `/etc/cwq-deploy-target` | 目标机上的授权标记文件，内容是本机被授权的 IP（现为 `43.138.178.174`）。**「谁是生产机」写在目标机自己的磁盘上**，换机器时改这一个文件即可 |
| 下线主机名单 | `8.155.171.57` / `110.42.44.53`。**这一条永远先查** —— 授权不能推翻禁令，防止把标记文件拷到老机上就放行 |
| 内置名单 | 没有标记文件时，只有出口 IP 是 `43.138.178.174` 才放行 |

判据用**公网出口 IP**（不是 hostname、不是网卡地址）：云主机普遍是 NAT 布局，
网卡上只有内网地址（当前生产机是 `10.1.0.15`），而它对外的身份是弹性公网 IP。

沙箱演练可以用 `CWQ_ALLOW_ANY_HOST=1 deploy.sh` 跳过检查 ——
**生产环境不要设这个变量**。

### systemd 单元

| 单元 | 职责 |
| --- | --- |
| `cwq-api.service` | FastAPI 主服务，走 `scripts/start_server.py` supervisor |
| `cwq-deploy.service` | 发布 |
| `cwq-backup.service` / `.timer` | 数据库定时备份 |
| `cwq-oss-backup.service` / `.timer` | 账套数据 → 阿里云 OSS |
| `cwq-scheduler-watchdog.service` / `.timer` | 计划任务漏跑检查与告警 |

### nginx

- `cwq.conf` —— upstream + keepalive、`/api/` 与 `/api/mcp` 反代、前端静态目录、`/api/scheduler/tick` 独立限流。
- `acct.xins.live.conf` —— 生产站点 server_name、ACME 证书、限流。
- 两份都带 **ESA 回源双向校验（mTLS）** 的配置：信任 ESA 根证书
  （`/etc/nginx/ssl/esa/esa-client-ca.pem`）、校验客户端证书，并把
  `$ssl_client_verify` 记进访问日志。切换强制/过渡态用
  `deploy/esa-mtls.sh`（服务器上是 `/usr/local/sbin/cwq-esa-mtls.sh`）。
  详见 [`deploy/esa-mtls.md`](deploy/esa-mtls.md)。

### 动静分离与 CDN 部署

带宽紧张的小服务器上，**流量的大头不是业务数据，是前端静态资源**：
首屏要拉一个 ~300 KB 的入口 JS 和 ~57 KB 的 CSS（未压缩；gzip 后约 110 KB + 20 KB），
再叠上一堆按需加载的页面 chunk。把这一坨挪到 CDN，源站就只剩「一个 1.5 KB 的
入口 HTML + 业务 JSON」—— 那才是小带宽服务器扛得住的量。

仓库里已经为这件事准备好了三样东西：

| 准备 | 在哪 | 作用 |
| --- | --- | --- |
| 静态资源带长缓存 | `deploy/nginx/*.conf` 的 `location /assets/` | `Cache-Control: public, max-age=31536000, immutable` |
| 入口页与运行时配置**不缓存** | 同上，`location /` 与 `location = /runtime-config.js` | `Cache-Control: no-cache` —— 改了立刻生效 |
| 静态资源带跨源头 | 同上 | `Access-Control-Allow-Origin: *` |

加上**资源文件名带内容哈希**（`index-CUpwOnfx.js`），缓存一年不会出错，
**发布后也不需要刷新 CDN 缓存**：新 HTML 指向的是新文件名。

#### 形态一：Cloudflare 这类反向代理（推荐）

```
浏览器 ──HTTPS──▶ CDN 边缘
                   ├─ /assets/*   命中边缘缓存（不回源）
                   └─ 其它         回源 ──▶ nginx ──▶ FastAPI / 静态目录
```

**URL 不变**（还是 `https://acct.example.com/assets/xxx.js`），CDN 是反向
代理，按路径决定缓不缓存。所以**不用改任何前端代码、不用开 CORS** ——
页面与 API 仍然同源。

要做的事：

1. 域名接入 CDN，**SSL 模式选 `Full (strict)`**（`Flexible` 下源站只听
   443，回源会被拒 → 525/522）。
2. **安全组只放行 CDN 的网段**（`cloudflare.com/ips-v4`、`ips-v6`）——
   不然谁都能绕过 CDN 直接打源站，带宽照样吃满。
3. **装 nginx 的真实 IP 还原配置**（否则登录节流按 CDN 边缘 IP 分桶，
   审计日志里也全是 CDN 地址，**且不报错**）：

   ```bash
   cp deploy/nginx/cwq-cloudflare-realip.conf /etc/nginx/cwq-include/
   nginx -t && nginx -s reload
   ```

4. **配 Cache Rule**（Caching → Cache Rules；多条命中时**靠后的一条赢**，
   这几条互斥，顺序随意）：
   - `/api/*` → **Bypass cache**（缓存住业务响应 = 把一个人的数据发给另一个人；
     这一条同时挡住了插件资产被缓存一年，以及 `.xlsx` 导出被缓存 120 分钟）；
   - `/runtime-config.js` → **Bypass cache**（它决定「API 在哪」，
     缓存住了就是「改了配置不生效」）；
   - `/assets/*` → **Eligible for cache**，Edge TTL 选「有 cache-control 就按它来，
     没有就不缓存」。

   > 表达式写 `starts_with(http.request.uri.path, "/api/")`，或
   > `http.request.uri.path wildcard "/api/*"`；正则形式
   > `http.request.uri.path matches "^/api/"` **仅 Business / Enterprise 套餐可用**。
   >
   > Edge TTL 选「**遵循源站的 Cache-Control**」是不够的：它管的是「缓存多久」，
   > 管不了「哪些 URL 有资格被缓存」，而且源站没给 `Cache-Control` 时它会回落到
   > 「200 响应缓存 120 分钟」。逐项说明见 [`deploy/cloudflare.md`](deploy/cloudflare.md) 第 4 节。
5. **关掉 Rocket Loader 与 Auto Minify**（前者会改写 `<script>` 标签，
   本项目是 ES module；后者会重新压缩产物，与 CSP 对不上时浏览器直接拒绝执行）。
6. 发布后自检：

   ```bash
   bash deploy/verify_cdn.sh https://acct.example.com
   ```

**已知限制**：CDN 的回源读超时是 **125 秒**（免费/专业/商业版改不了），
超了就是 524。报表导出、MCP 的 SSE 长连接要留意（MCP 建议走 DNS-only
子域）。上传上限免费版 100 MB —— 本系统发票批量上传上限 50 MB，够用。

完整步骤、必关开关与排障对照表见 **[`deploy/cloudflare.md`](deploy/cloudflare.md)**。

#### 形态一之变体：阿里云 ESA（生产在用）

生产 `acct.xins.live` 现在前置是**阿里云 ESA**（响应头 `server: ESA`、
`via: ens-cache20.*`、`x-site-cache-status`；`deploy/verify_cdn.sh` 三家都认）。

ESA 比上面那套多两件事：

1. **回源双向校验（mTLS）** —— ESA 回源时带上自己的客户端证书，源站验签。
   源站侧已就位（`/etc/nginx/ssl/esa/esa-client-ca.pem` +
   `ssl_verify_client`），控制台侧开关与切换步骤见
   **[`deploy/esa-mtls.md`](deploy/esa-mtls.md)**。
2. **真实 IP 还原要单独装** —— ESA 的回源网段**不是静态公开列表**，得从
   控制台「安全防护 → 源站防护」复制出来，再用
   `deploy/esa-realip-update.sh` 生成并安装。不装的话登录节流会按 ESA
   边缘节点分桶（**且不报错**）—— 详见 [`deploy/esa-mtls.md`](deploy/esa-mtls.md) 第 6 节。

#### 形态二：静态资源放到另一个 CDN 域名

页面在源站、资源在 CDN 域名时，资源的 URL 就成了**跨域**的。于是需要两样
额外的东西：

- **运行时配置**：告诉前端「API 在哪」「资源在哪」。这两个值**不能烤进
  构建产物**（CI 每个 commit 只构建一份产物，要能装到不同环境），所以走
  `dist/runtime-config.js`（一个 `window.__CWQ_RUNTIME__`），**发布时**由
  发布脚本写进去：

  ```bash
  CWQ_ASSET_BASE=https://cdn.example.com/   # 静态资源基址
  CWQ_ORIGIN=https://acct.example.com       # 源站（配置脚本从这儿取）
  ```

  产物里的 `index.html` 会被改成指向 CDN。**不配这两个变量就是原来的同源
  部署，行为逐字不变。**

- **后端 CORS**（页面与 API 不同源时才需要）：

  ```bash
  CORS_ALLOW_ORIGINS=https://cdn.example.com
  ```

  **不要带结尾斜杠** —— 浏览器的 `Origin` 头没有斜杠，带了就永远匹配不上，
  而且不报错（症状是「配了白名单还是跨源失败」）。不配就是**不开 CORS**
  （默认行为）。

  后端会暴露 `Content-Disposition` 响应头 —— 不然跨域时导出文件名会全变成
  「导出.xlsx」（后端给的好名字被丢掉，且不报错）。

跨域加载 **ES module 一律走 CORS 校验**（浏览器没有「不校验」的选项），
所以 CDN 上的静态资源必须带 `Access-Control-Allow-Origin`。
实在加不了响应头的 CDN，可以用 `VITE_FORMAT=iife` 构建成普通脚本
（普通脚本默认不走 CORS 校验，代价是不能代码分割，首屏多下一些代码）。

#### 形态二之生产实例：acct 直连（2026-11-21 起）

生产现在的形态是：**`acct.xins.live` 直连源站**（DNS 的 A 记录，不过 CDN），
页面、`/api/*`、`/downloads/` 与静态资源全部同源。`cdn.xins.live` 的 vhost
（`deploy/nginx/cdn.xins.live.conf`）已经就位、只发 `/assets/`，但**当前没有
启用**（`.deploy.env` 里是 `CWQ_ASSET_BASE=/`）。

**为什么要把 acct 摘出 CDN**：2026-11-21 实测，经 ESA 回源的 **POST** 有
~5–8% 直接 522（`proxy-status: esa; error=connection_timeout`），而 GET 会被
ESA 自动重试，所以看起来「只有 MCP 偶尔挂」—— MCP 的工具调用全是 POST。
直连源站 60/60 全部到达、最慢 0.23 秒。

**为什么静态也没留在 CDN 上**（同一天晚上试过、已回退）：源站按
`Accept-Encoding` 发预压缩的 br 变体，所以响应带 `Vary: Accept-Encoding`。
ESA 对这个组合的处理是 **`x-site-cache-status: BYPASS`** —— 不缓存、每次都回源。
实测（同一份资源、只改请求头）：

| 请求的 Accept-Encoding | 结果 |
| --- | --- |
| `identity` | 200 + `Access-Control-Allow-Origin: *`，之后 `MISS → HIT`（缓存住了） |
| `gzip, deflate, br, zstd`（**浏览器都这么发**） | 522，`BYPASS` |

也就是说浏览器打过来的每一个 chunk 都在走「边缘 → 源站」那一跳，实测
25%（5/20 强制回源）拿 522；入口 chunk 挂一次就是白屏。所以静态也回到同源：
`CWQ_ASSET_BASE=/`，`acct.xins.live/assets/*` 直接由源站 nginx 发。

**要让 cdn.xins.live 真正可用**，得让它不再回源到这台机器：
把 ESA 里 `cdn.xins.live` 的源站改成 OSS bucket，发布时带 `CWQ_CDN_UPLOAD=1`
（见下一节）。ESA → OSS 是同云内网，不存在跨境那一跳；OSS 也不回
`Vary: Accept-Encoding`。改完再把 `.deploy.env` 的 `CWQ_ASSET_BASE` 换回
`https://cdn.xins.live/` 重发一次即可，vhost 与 CSP 都已经备好了。

**切换顺序**（顺序错了页面会白屏）：

1. 先把 `cdn.xins.live` 在 ESA 里接好、源站装好这份 vhost 并 `nginx -t` 通过；
2. 用 `CWQ_ASSET_BASE=https://cdn.xins.live/` 发布一次前端，**用真实浏览器**
   确认页面与资源都正常（`curl` 正常不代表浏览器正常 —— 见上面那张表）；
3. **最后**再把 `acct.xins.live` 的 DNS 从 CDN 改成直连源站的 A 记录。

回退：第 2 步用 `CWQ_ASSET_BASE=/` 重发一次即可，vhost 留着无害。
注意入口页里的资源地址是**绝对前缀**：从 CDN 换回同源时，
`emit_frontend_runtime.py` 只会给 `/assets/...` 加前缀、不会剥前缀，
所以要把 `index.html` 里的 `https://cdn.xins.live/assets/` 换回 `/assets/`
（或干脆重发一次产物）。


#### 静态资源托管在 OSS（源站一个字节都不出）

```bash
CWQ_CDN_UPLOAD=1   # 发布时把 dist/assets/ 传到 OSS
```

配合 CDN 以 OSS 为源站，源站连静态资源都不存。
需要 `OSS_ENDPOINT` / `OSS_ACCESS_KEY_ID` / `OSS_ACCESS_KEY_SECRET` / `OSS_BUCKET`
（与后端备份用的是同一套凭据）。**注意 OSS bucket 要配 CORS 规则**
（允许 GET/HEAD、来源 `*`），否则 CDN 取到的资源浏览器一样不认。

不用这个开关也完全可以：多数形态用「CDN 回源」就行，源站每个文件每个 CDN
节点只回源一次，带宽已经省下来了。

---
## 十四、桌面客户端

`tools/desktop-shell/` 把线上站点包成一个独立窗口的 Windows 程序（`CWQ.exe`）。

| 是 | 不是 |
| --- | --- |
| 一个 exe，双击打开线上站点 | 桌面版（不带离线数据） |
| 后端、数据库、部署全在服务器上 | 改了前端逻辑的东西 |
| 线上站点更新了，壳里的内容跟着更新 | 需要用户自己装浏览器的安装包 |
| 零运行时第三方依赖（只用标准库） | 一个需要长期维护的分支 |

它**不碰业务代码**，`backend/` 和 `frontend/` 一行都不用改。详见 [`tools/desktop-shell/README.md`](tools/desktop-shell/README.md)。

---

## 十五、文档索引

| 文档 | 内容 |
| --- | --- |
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | 架构细节（很长，按模块逐层展开） |
| [`deploy/cloudflare.md`](deploy/cloudflare.md) | **部署到 CDN（Cloudflare 形态）**：缓存规则、必关开关、真实 IP 还原、已知限制 |
| [`deploy/esa-mtls.md`](deploy/esa-mtls.md) | **阿里云 ESA 回源双向校验（mTLS）**：源站侧配置、控制台步骤、切换与回滚、真实 IP 还原、实测结论 |
| [`docs/plugin-overview.md`](docs/plugin-overview.md) | 插件开发总览与快速开始 |
| [`docs/plugin-spec.md`](docs/plugin-spec.md) | 插件清单、权限、运行时参考 |
| [`docs/plugin-guide.md`](docs/plugin-guide.md) | 插件开发指南 |
| [`docs/plugin-data.md`](docs/plugin-data.md) | 插件数据与表约定 |
| [`docs/plugin-risk.md`](docs/plugin-risk.md) | 插件安全模型与风险 |
| [`docs/plugin-verification.md`](docs/plugin-verification.md) | 签名与验证 |
| [`docs/plugin-troubleshooting.md`](docs/plugin-troubleshooting.md) | 插件排障 |
| [`docs/plugin-roadmap.md`](docs/plugin-roadmap.md) | 插件路线图 |
| [`tools/desktop-shell/README.md`](tools/desktop-shell/README.md) | 桌面壳说明 |
| [`tools/uitest/README.md`](tools/uitest/README.md) | UI 探测脚本说明 |
