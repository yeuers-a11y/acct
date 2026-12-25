# 财务记账系统

> 面向中小企业财务人员的在线会计系统。
>
> 一套账从期初建账、凭证记账、月末结转损益、期末结账，一路走到总账、明细账、资产负债表与利润表，全链路在同一个系统里闭环；在此之上提供共享卡对账与周期记账两个横向能力，以及给外部 AI 用的 MCP 财务数据服务（查询只读；改账走待审提案，免验证的账务动作直接执行；报表模板可直接改）。

---

## 目录

- [它能做什么](#一它能做什么)
- [技术架构](#二技术架构)
- [快速开始](#三快速开始)
- [常用命令](#四常用命令)
- [仓库结构](#五仓库结构)
- [HTTP API](#六http-api)
- [配置](#七配置)
- [MCP 财务数据服务](#八mcp-财务数据服务)
- [计划任务](#九计划任务)
- [测试](#十测试)
- [CI](#十一ci)
- [部署](#十二部署)
- [桌面客户端](#十三桌面客户端)
- [文档索引](#十四文档索引)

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
- **重新结转是三步**：删掉旧的月末结转凭证 → 按「当前顺序」把本期凭证号压紧 → 生成新的结转凭证、发在**本期末尾**。所以结转凭证永远排在当月最后，号段也不会留洞（留洞的月份既不能记账也不能结账）。代价是别的凭证号会往前挪一格 —— 改号清单会摆给用户看，不悄悄改。

**年度结转**把本年期末余额按**科目编码**搬到下一年（编码是跨年度唯一稳定的对应关系，id 跨年根本不是一回事）。所以新年度里同一编码**改了科目名**（内容已经不同了）时，结转会**先停下来问一次** —— 把「哪个编码、从什么名字、改成了什么名字、要搬多少钱」摆成一张并排对照表，人确认了才继续。这种错系统自己查不出来：借贷仍然平衡、期初连续性也过、报表照样出得来。

**年末那笔「结转本年利润」永远是 12 月的最后一张** —— 它是这一年的收尾凭证，从号段末尾往前翻先看到它。年度结转本身（删旧 → 按当前顺序整理凭证号 → 生成新的）与月末结转是同一套机制；事后重做 12 月的月末结转时，新凭证插在它前面、它自己往后挪一格。

### 数据进账

| 来源 | 方式 |
| --- | --- |
| Excel 凭证 | `.xlsx` 导入，上限 20MB / 5000 张凭证；目标月份不必是空的（撞号按该月顺序顺延，改号清单列在结果里） |
| 期初余额 | 手工录入，或用友 U8 / 畅捷通 `.xls` 导入 |
| 报表模板 | 用友 UFO 5.10 / 8.00 的 `.rep` / `.rbk` 模板迁移 |
| 发票 | PDF 批量上传 → 文本层提取（可选 OCR）→ 字段解析 → 生成凭证草稿 |
| 银行对账单 | Excel / 网页版 / CSV / PDF 上传 → 流水行 → 一张流水一张凭证；命中流水的发票自动切到对应银行账户 |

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
| **计划任务** | 外部 cron 驱动，租约领取 + 咨询锁；系统任务含 OSS 备份与周期记账每日扫描 |
| **共享卡对账** | 一个银行账户被多本账共用：银行侧连续资金线 × 各成员账套的账面明细，人工确认后成组核对，允许容缺 |
| **周期记账** | 每个账套的每月固定支出规则与跨期摊销计划，按月生成凭证；结账时补记漏月 |
| **MCP 服务** | MCP v2 架构：20 个精炼工具（15 只读 + 5 写入，含 `global_search` / `get_book_overview` / `query_ledger_detail` / `get_fund_line` / `read_artifact` / `batch_query`）、7 个 `cwq://` MCP Resources/Templates、6 个内置 Prompts；统一参数语法 + 智能 `book` 解析 +「默认即最优解」（零技术格式/压缩旋钮）；要身份验证的动作 AI 不能替人确认，免身份验证的账务动作由它直接执行；报表模板改动与账套备忘直接落库 |

---

## 二、技术架构

| 层 | 选型 |
| --- | --- |
| 前端 | Vue 3.5 + Vite 6 + Element Plus 2.9 + Pinia 2 + vue-router 4（hash 模式） |
| 后端 | FastAPI + SQLAlchemy 2.0 声明式（`Mapped[]`）+ Pydantic Settings |
| 数据库 | PostgreSQL 16 + Alembic（35 个迁移版本） |
| 认证 | JWT Bearer + `pbkdf2_sha256` 口令散列 + 可选管理员 MFA |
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
| cwebp | 发票页图片编码器：Debian `webp`、macOS `brew install webp`。**缺了 `scripts/preflight.py` 直接以退出码 5 拦下**（发票打印出不了图，别的功能照常） |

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

### 让开发库常驻

本地开发库（Postgres 容器 `cwq-pg`）要一直在线、数据不丢，装这一套：

```bash
./deploy/scripts/devdb-install.sh     # 装：数据库保活 + 每日自动备份
./deploy/scripts/devdb-install.sh --uninstall
```

装完的效果：

- 容器被误 `docker stop` 了 → 一分钟内自己回来；
- 容器在跑但数据库不接连接 → 自动重启；
- 每天 03:10 自动 `pg_dump` 一份到 `data/dbbackup/`（不进 git）；
- 机器重启后：OrbStack 登录自启 → Docker 拉起容器 → 保活作业兜底。

后端与前端的常驻不在这一套里（launchd 读不到 `~/Documents` 下的代码，
原因见 `docs/本地开发库持久化_20261206.md`），用 tmux 守护：

```bash
tmux new-session -d -s cwq-dev "bash deploy/scripts/dev-keepalive.sh"
```

它每 30 秒探一次真实应答，探不到就自动跑 `dev.sh doctor` 修。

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
npm run build    # 构建到 dist/（同源基址）
VITE_BASE=https://cdn.xins.live/ npm run build   # 出生产的产物：静态走 CDN
npm run preview  # 预览构建产物
npm test         # node --test tests/*.test.mjs
```

### 其他

```bash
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

# ② 上线前的存量数据体检（**只读**，读 .env 里那个库）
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
│   │   ├── mcp/              MCP 查询与待审提案工具
│   │   ├── scheduler/        计划任务调度
│   │   ├── backup/           备份、保留策略、OSS 客户端
│   │   ├── notify/           邮件通知与 MFA
│   │   ├── seed/             内置报表、用友 422 科目表、凭证号
│   │   ├── models/           SQLAlchemy 模型
│   │   └── core/             配置、数据库、鉴权、锁定、schema 版本、审计
│   ├── migrations/           Alembic 迁移（63 版）
│   ├── scripts/              初始化、播种、备份、预检、supervisor
│   └── tests/                pytest 用例
├── frontend/                 Vue 3 前端
│   └── src/
│       ├── views/            页面组件
│       ├── components/       通用组件（含打印相关）
│       ├── router/           路由与导航结构
│       ├── stores/           Pinia（session / tabs）
│       ├── composables/      组合式逻辑
│       ├── api/              接口封装
│       └── utils/            金额、纸张、打印模板、拼音搜索等
├── deploy/                   发布脚本、systemd 单元、nginx 配置、CDN 部署指南
├── tools/
│   ├── uitest/               Playwright 一次性 UI 探测脚本（不是回归测试）
│   └── desktop-shell/        Windows 桌面壳
├── docs/                     设计文档、路线图与发布流水
├── dev.sh                    开发环境一键脚本
└── ARCHITECTURE.md           架构说明（细节级，长文档）
```

---

## 六、HTTP API

所有业务接口以 `/api` 为前缀，用 JWT Bearer 认证。`{book_id}` 是账套 ID。

| 前缀 | 业务域 |
| --- | --- |
| `/api/auth` | 登录、注册、`/me`、改密码、MFA（verify / poll / resend / reauth） |
| `/api/system` | 用户与账套授权、拓展功能（共享卡 / 周期记账）逐用户授权、审计日志、MFA、登录防护、注册开关、OCR、邮件通知、备份、计划任务 |
| `/api/system/mcp-tokens` | MCP 令牌签发 / 轮换 / 吊销 |
| `/api/books` | 账套、初始化、期初余额、期间、结转损益、结账 / 反结账、年度结转 |
| `/api/books/{book_id}/subjects` | 科目树、扁平列表、常用科目、增改删、科目导入 |
| `/api/books/{book_id}/vouchers` | 凭证增删改查、记账 / 反记账、批量删除、整理、导入、拆分、期间检查 |
| `/api/books/{book_id}/invoices` | 发票配置与规则、批次上传 / 预览 / 提交 / 作废 |
| `/api/books/{book_id}/bank-statements` | 对账单上传 / 重新解析 / 流水行 / 制证计划与提交 / 余额核对 / 原件下载 |
| `/api/books/{book_id}/bank-statement-rules`、`…-profiles` | 流水科目规则（**按卡隔离**：每条规则绑定一张银行账户，不跨卡共享）、格式画像 |
| `/api/books/{book_id}/ledger` | 余额表、总账、明细账、凭证余额 |
| `/api/books/{book_id}/print` | 打印模板、凭证 / 余额表 / 总账 / 明细账 / 报表的 `.html` 与 `.xlsx`、预览 |
| `/api/reports` | 报表模板、设计与渲染、单元格、行列增删改、复制、模板导入 |
| `/api/scheduler/tick` | 外部 cron 触发入口（HMAC 密钥校验） |
| `/api/mcp` | MCP 查询与提案服务（Streamable HTTP，stateless；无确认工具） |
| `/api/books/{id}/mcp-proposals` | 本人提案列表、双栏详情、Web 密码确认及驳回 |
| `/api/sharedcard`、`/api/periodic` | 共享卡对账、周期记账：逐功能授权，未授权的用户一律 404 |
| `/api/health`、`/api/ready` | 存活 / 就绪探针 |

**接口文档在生产环境默认关闭** —— `/openapi.json` 不是一张无害的静态图，它是一份完整的路由表加每个字段的约束，等于主动告诉未授权方「这个系统有哪些入口、各自要什么」。开发环境可用 `/docs` 查看。

`/api/health` 只证明进程活着，不碰数据库；`/api/ready` 才会真查库并校验 schema 版本。

---

## 七、配置

配置来自环境变量与 `backend/.env`，完整清单见 `.env.example`（108 个键）。按类别摘录：

| 类别 | 关键变量 |
| --- | --- |
| 运行环境 | `APP_ENV`（dev / prod）、`LOG_LEVEL`、`DATABASE_URL`、`DB_POOL_*` |
| 认证 | `JWT_SECRET`、`JWT_ALGORITHM`、`ACCESS_TOKEN_MINUTES`（0 = 登录状态不限时）、`ADMIN_TOKEN_MINUTES` |
| 登录防护 | `LOGIN_MAX_FAILURES`、`LOGIN_LOCK_MINUTES`、`LOGIN_LOCK_MAX_MINUTES`、`LOGIN_IP_*`、`TRUSTED_PROXIES` |
| 导入与发票 | `IMPORT_MAX_BYTES`、`IMPORT_MAX_VOUCHERS`、`INVOICE_STORAGE_DIR`、`INVOICE_OCR_*` |
| 通知与 MFA | `SMTP_*`、`NOTIFY_*`、`ADMIN_MFA_*` |
| 备份 | `OSS_*`、`BACKUP_ENABLED`、`BACKUP_KEEP_DAILY_DAYS`、`BACKUP_KEEP_WEEKLY_DAYS` |
| MCP | `MCP_ENABLED`、`MCP_MAX_PAGE_SIZE`、`MCP_MAX_RANGE_MONTHS`、`MCP_MAX_CALLS_PER_HOUR`、`MCP_WRITE_PROPOSALS_ENABLED`、`MCP_ACCOUNTING_PROPOSALS_ENABLED`、`MCP_REPORT_WRITES_ENABLED`、`MCP_SHAREDCARD_WRITES_ENABLED`、`MCP_INVOICE_WRITES_ENABLED`、`MCP_REVIEW_BASE_URL` |
| 跨源（动静分离） | `CORS_ALLOW_ORIGINS`（**默认空 = 不开 CORS**；只有前端与 API 不同源时才配） |

生产环境的配置校验是 **fail-closed**：缺关键项或仍在用默认密钥就拒绝启动。开发环境用 `APP_ENV=dev` 跳过。

`DATABASE_URL` 一律由应用自己的 settings 读取 —— `alembic.ini` 里**故意不写** `sqlalchemy.url`。写死一份就多出一个可能和实际配置对不上的地方，而「迁移打在哪个库上」对不上，破坏性变更打错库的后果无法挽回。

---

## 八、MCP 财务数据服务

挂载在 `/api/mcp`，Streamable HTTP（stateless），供外部 AI agent 查账及提出待审修改。

**原查询保持只读。要身份验证的修改只能提交提案，不能由 AI 执行**：用户必须打开本站审核链接，以本人 Web 身份核对双栏预览并重新输入当前密码，确认后才保存为未记账凭证。**免身份验证的账务动作（记账/反记账、结转损益、结账/反结账等）由 AI 直接执行并落库**，回执带 `executed_directly=true`，没有审核链接。**提案能力默认全开**：不再按密钥开关，界面上也没有这两个开关；真正拦住提案的是服务端总开关与轮换宽限期。

| 分组 | 工具 / 协议能力 |
| --- | --- |
| 全局检索 | `global_search`（不指定 `book` / `year` 也能一次跨账套搜索账套名/别名、科目、凭证、银行流水、发票、资金源；支持多词空格分词 AND、纯数字自动按金额定位，默认跳过已收起账套；不计算跨账套合计） |
| 账套与导航 | `list_books`（支持 `keyword` 模糊搜账套/公司名/别名/备忘，账套较多时自动摘要）、`get_book_overview`（一站式总览：合并上下文、期间/结转/待处理单据与 1002/共享卡资金源清单，支持 `include` 裁剪与 `year` 筛选）、`update_book_notes`（维护长期口径备忘）、`find_subjects`（`book` 可省略跨账套查科目，`include_balance=true` 一次带出期末余额） |
| 凭证与账簿 | `search_vouchers`（支持 `any_keyword`、`match_abs_amount` 红字绝对值、`years`/`all_years` 显式跨年与 0 命中诊断）、`ledger_balance`（支持 `code_prefixes`、`books` 跨账套、`group_by_period=true` 自动折叠连续零发生段）、`query_ledger_detail`（自动分流：传 `subject_code`/`subject_id` 走单科目滚动流水账与共户拆户；传 `code_prefix`/`subject_ids` 走多科目月明细与父级小计）、`manage_invoice_voucher_links`（`action="link"|"unlink"` 把未入账发票关联到已有手工/导入凭证或取消关联，受 `MCP_INVOICE_WRITES_ENABLED` 控制） |
| 银行与共享卡对账 | `get_fund_line`（普通 1002 银行账户与跨账套共享卡统一入口，支持 `book+subject_code` 免查 `source_id`，`side="bank"|"book"|"both"` 一次返回银行流水、账面分录或双侧原始差额对照）、`get_shared_card_links`（查询已确认人工核对组）、`manage_shared_card_links`（`action="link"|"unlink"` 建立/补流水/合并/撤销核对组，受 `MCP_SHAREDCARD_WRITES_ENABLED` 控制） |
| 分析与报表 | `income_expense_trend`（支持 `books` 跨账套与同比分析）、`render_report`（支持 `books` 跨账套与严格质量闸）、`get_report_design`（读模板结构与 `structure_digest`）、`modify_report`（直接修改模板属性/行列/公式） |
| 提案与账务变更 | `propose_voucher_changes`、`propose_accounting_changes`、`get_change_proposal` |
| 效率基础设施 | `read_artifact`（对溢出的大结果文件做 owner 校验的分页切片、关键字 AND 过滤与列投影）、`batch_query`（单轮批量执行 ≤8 条只读查询并隔离单条错误） |
| MCP Resources | 2 个静态资源（`cwq://guide/caliber` 完整口径手册、`cwq://books`）+ 5 个动态模板（`cwq://books/{book_id}/{overview\|notes\|periods\|fund-sources}`、`cwq://artifacts/{artifact_id}`） |
| 内置 Prompts | `locate_anything`、`cash_overview`、`check_payment`、`counterparty_balance`、`boss_monthly_brief`、`reconcile_bank`（6 个 MCP 原生场景 Prompt） |

管理员可在 `/api/system/mcp-tokens` 签发、轮换和吊销令牌；本人在“外部拓展”管理自己的密钥。有调用频次上限、单次最大页数、最大查询月数、语句超时，并记录审计日志。

受控写入的启用条件：配置 `MCP_WRITE_PROPOSALS_ENABLED=true` 与可信的 `MCP_REVIEW_BASE_URL`（生产使用 HTTPS）。**报表模板是另一条独立的写路径**：它不走提案、不需要二次审批，由 `MCP_REPORT_WRITES_ENABLED=true` 单独放开（默认关），另要令牌是本人当前那枚、且持有人在目标账套是 OWNER 或管理员；账套已收起时一律拒绝。首期每张提案只属于一个账套、一个会计年度（年度内可跨月；只给单月则只覆盖那一期），最多 500 个动作、5000 条分录，30 分钟有效；整批保存或整批回滚。链接可以重复查看，但确认、驳回或到期后不能再执行；链接不代替登录授权。来源令牌停用、吊销、轮换或权限撤回会阻止旧待审提案执行。关闭全局开关同时停止新提案与待审确认，不反向撤销已确认的业务。

修改前用 `search_vouchers` 查那批凭证（默认已含全部凭证，不接受 `status` 入参过滤；检查返回项字段 `status=UNPOSTED` 确认其未锁定）并带上完整分录（`include_entries=true`），携带返回的 `version` 提案；超时必须使用原 `idempotency_key` 恢复，不换键重做。`get_change_proposal` 用于查询状态和正式回执，不是继续执行入口。任意 SQL 不在开放范围（凭证日期可在同一年度内改到另一个月，跨月时按目标期间重发号）。设计及验收契约见 [MCP 受控写入方案](docs/MCP受控写入方案_20261114.md)。

**第二阶段：账务变更（`propose_accounting_changes`）。** 删除凭证、科目维护、记账/反记账、凭证整理、结转损益、结账/反结账。服务端按动作判定是否要身份验证：**要验证的**（删除凭证、有余额的科目改名、距今超两个月的整理）生成待审提案，本人复核当前密码后才落库；**免验证的**（记账/反记账、结转损益、结账/反结账、科目创建/删除、无余额的科目改名、科目改编码、两个月以内的整理）**当场直接执行并落库**，回执里 `executed_directly=true`，**不给审核链接**。服务端总闸 `MCP_ACCOUNTING_PROPOSALS_ENABLED`（默认关闭）管这一档，令牌侧不再单独开关。

工具接口遵循**统一参数语法**与**「默认即最优解」**原则：所有单账套工具统一用 `book`（直接接受 ID、账套名、公司名、别名或唯一关键字），时间统一用 `period` / `from_period` / `from_date` / `to_date`，常见历史同义参数名（如 `book_id`、`period_code`、`month`、`date_from`、`source_id`）由网关透明归一；移除了 `compress`、`format`、`numeric`、`periods_mode`、`mode`、`brief` 等非业务技术旋钮，传输层自动输出紧凑高可读文本与管道表。
**统一纳入全部凭证口径**：本系统中已记账（`POSTED`）与未记账（`UNPOSTED`）仅表示凭证是否锁定，财务意义完全等价。所有查询、余额、明细、趋势、报表与对账工具均统一纳入全部凭证（不再提供 `include_unposted`/`posted`/`search_vouchers.status` 筛选）；逐笔返回的凭证（`search_vouchers` 的 `items[]`）仍保留 `status` 供改删前判断是否需先反记账解锁。
「钱到底付出去没有」由 agent 用 `search_vouchers` 的分录（带 `counterparty_cash`）
自己判：对方是现金类科目才是付了，对方是负债类只是计提，**对方是损益类（内部抵消）
或权益类（结转）则不是付款依据**，`counterparty_cash=false` 不等于没付。
**报表有质量闸**：模板引用了本科目表没有的科目、资产负债表不平且差额不是未结转损益、
利润表净利润与同口径收支趋势对不上，这三种情况**直接报错、不给可能错的数字**；
确实要拿降级结果时传 `allow_degraded=true`，返回体带 `quality=DEGRADED` 与
`checks`（差多少、缺哪几个科目）。资产负债表的右半侧行名在 `rows[].right_label`、
列归属在 `columns[].side`（LEFT 资产侧 / RIGHT 负债权益侧）。
`income_expense_trend` 的同比只比**同月区间**，比较的两段区间写在 `yoy_basis` 里。
`search_vouchers` 的显式日期区间**超出本次年度窗口直接报错**
（不会被悄悄夹窄成「0 条」），`group_by` 的分组默认按 |净额| 降序取前
`group_limit`（默认 50）组、可用 `group_page` 翻页，而 `group_total` 与
`group_totals` 始终是**全部分组**的合计。分组范围默认 `group_scope="voucher"`
（命中凭证的全部分录，含对侧）；只要命中科目/金额一侧时传 `group_scope="match_only"`，
摘要/科目/期间/方向四个维度整段在数据库聚合（不再拉回整批凭证，也不受 2000 张
合并上限约束）；只有 `group_by="counterparty"` 需要逐张配对，仍受该上限约束。
`entries_filter="match_only"` 时看 `items[].entries_complete` 判断分录是否完整；
`include_counterparty=true` 给出同凭证反方向科目的 `counterparty_totals` 汇总（非逐条核销或付款证明）。
`global_search` 的 `actions[]` 给出可直接调用的结构化参数：收敛动作是 `global_search`
自己按账套/年度收窄、其余条件**原样重放**（不翻译成 `search_vouchers` 的参数 ——
那会丢掉科目全路径与「单条分录 OR 凭证合计」的金额语义）；另有按 `voucher_id`
精查单张凭证的动作。`find_subjects`
的 `include_balance=true` 只计算本页科目余额。大结果预览按实际序列化字节收敛，
包括嵌套分录；完整数据落盘后可直接调 `read_artifact(artifact_id=...)` 分页切片与关键字过滤，无需手工下载。
`ledger_balance` 传 `group_by_period=true` 可一次拿到窗口内逐期明细（自动折叠连续零发生段）。
`get_book_overview` 一次返回账套上下文、会计期间与资金源清单（`fund_sources[]` 含启用中的 1002 末级银行科目及所属跨账套共享卡），无权访问报 `forbidden`。
`get_fund_line` 统一读取普通银行账户与跨账套共享卡的银行流水（`side="bank"`）、账面分录（`side="book"`）或双侧原始对照（`side="both"`），并支持 `book + subject_code` 直查（普通科目若登记在共享卡上会自动按整张共享卡口径改道）。`order=desc` 不改变全范围余额链，流水 `POSTED` 仅表示已关联凭证，双侧差额仅为待查线索而非错账结论。
`ledger_balance`、`income_expense_trend` 与 `render_report` 可传 `books` 一次查多本账：
`book` 仍是**锚点**，顶层就是锚点那本的数，附加账套逐个放在 `books[]` 里
（各自 `status` / `coverage` / `error`）。**不提供跨账套合计** —— 没有抵消口径的
汇总会把内部往来重复计数，需要集团口径请先在账上做抵消。
报表跨账套要求 `period` 与内置 `template_code`（账套内的 `period_id` /
`template_id` 各本各不相同，跨账套传它们会直接报错）；`books` 只作用于它涉及的
附加账套，列表去重后只剩锚点时就按单账套处理，返回体与不传完全一致。
共享卡数据缺失时返回中文 `not_supported`，不暴露内部实现细节；
业务错误同时以结构化回执和相同紧凑文本返回，兼容只读文本的客户端。
账套有自定义报表模板时，`get_book_overview.templates` 会把它排在内置模板前面，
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

## 九、计划任务

由外部 cron 每分钟调 `/api/scheduler/tick` 驱动（HMAC 触发密钥校验，成功返回 202）。

领取机制：租约领取（默认 600 秒）+ PostgreSQL 咨询锁，保证同一任务不会被多个进程重复执行。

内置系统任务：

| 任务 | 调度 | 做什么 |
| --- | --- | --- |
| `oss_backup` | `47 3 * * *` | 逐账套导出 → gzip → SHA256 → 传 OSS → 按档位清理。单账套失败不阻断，全灭则非零退出 |
| `periodic_monthly_posting` | `17 7 * * *` | 周期记账每日扫描：按规则与摊销计划补生成当月凭证（结账时的漏月由结账流程补记） |

看门狗 `scripts/scheduler_watchdog.py` 每 15 分钟检查任务是否漏跑，异常时告警邮件。

---

## 十、测试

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

用 Node 内置 test runner（`node --test`），没有 vitest / jest。覆盖金额格、账簿、路由、标签页、打印等。

### UI 探测

`tools/uitest/` 下约 50 个 Playwright 脚本（`ui_voucher.mjs`、`ui_print_tpl.mjs` 等）用于看真实界面状态。**它们是一次性探针，不是回归测试，不进 CI。** 正式前端回归测试在 `frontend/tests/`。

---

## 十一、CI

`.github/workflows/ci.yml` 六条 job：

| Job | 内容 |
| --- | --- |
| `backend` | 全量 pytest（PostgreSQL 16 服务 + 真实 `pg_dump` / `psql`） |
| `frontend` | `node --test` 与 `vite build` |
| `docker` | 镜像必须真的构建得出来，且 `alembic.ini` / `migrations/` 在镜像里 |
| `deploy` | 发布脚本沙箱演练 |
| `docs` | 架构文档必须与重建脚本输出一致，目录锚点与段号引用契约成立 |
| `build-artifacts` | 出部署产物，依赖上面全部成功 |

`pg_dump` 必须与 `postgres:16` 同主版本，否则转储会带版本特有参数 —— CI 里显式装了 `postgresql-client-16` 并校验 `pg_dump` / `psql` 的实际版本。

`.github/workflows/desktop-shell.yml` 单独跑桌面壳：单元测试在 ubuntu（几十秒出结果），Windows 构建与真跑 exe 在 `windows-latest`。PyInstaller 的失败方式很安静 —— 它不报错，产出一个「双击没反应」的 exe，所以必须真跑。

---

## 十二、部署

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
     这一条同时挡住了 `.xlsx` 导出被缓存 120 分钟）；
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
页面、`/api/*`、`/downloads/` 全部同源；**静态资源自 2026-11-22 起走
`cdn.xins.live`**（ESA，源站是 OSS 桶 `cdn-acct`）。`cdn.xins.live` 的 vhost
（`deploy/nginx/cdn.xins.live.conf`）只放行三类：`/assets/`、
`/api/print/invoices/`、`/api/print/fonts/`（后两条透传，其余一律 404）。
`.deploy.env` 里 `CWQ_ASSET_BASE=https://cdn.xins.live/`、`CWQ_CDN_UPLOAD=1`；
打印资源走不走由后端的 `PRINT_ASSET_BASE`（`backend/.env`）单独决定。

**静态基址要在构建期定死**：`VITE_BASE=https://cdn.xins.live/ npm run build`。
不这么做的话，`index.html` 会指向 CDN，而 Vite 写进 JS 的 `base` 常量仍是 `/`
—— 动态 chunk 一个个回源站，静态分离只做了一半（2026-11-22 实测 112 个
`/assets/` 请求里 64 个回源）。代价是产物与部署环境绑定：换域名要重新构建。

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

**要让 `/assets/` 也走 cdn.xins.live**，得让它不再回源到这台机器：
把 ESA 里 `cdn.xins.live` 的源站改成 OSS bucket，发布时带 `CWQ_CDN_UPLOAD=1`
（见下一节）。ESA → OSS 是同云内网，不存在跨境那一跳；OSS 也不回
`Vary: Accept-Encoding`。**这一步 2026-11-22 已经做了**（见下）。

（打印那两类不用等这一步：它们的响应不带 `Vary`，源站 vhost 直接转发，
配 `PRINT_ASSET_BASE` 就生效 —— 见 `deploy/nginx/cdn.xins.live.conf` 文件头。）

**2026-11-22 第一次真切：被 CORS 挡了，已退回同源。** 源站换成 OSS、
`CWQ_CDN_UPLOAD=1` 上传都正常，页面也能打开，但**白屏** —— 控制台两条
`No 'Access-Control-Allow-Origin'`：ES module 与跨源 CSS 都要 CORS 校验。
根因是「**上传到 OSS 的对象不带源站 nginx 的 CORS 头**」：字体那两类之所以
一直好使，是因为镜像回源把源站的 `Access-Control-Allow-Origin: *` 一起抓进了
对象；而 `publish_assets.py` 直传的对象只带 `Content-Type`/`Cache-Control`，
CORS 只能配在**桶**上（`PutBucketCors`：GET/HEAD、来源 `*`，已配好）。
配完之后新取的对象就有 ACAO 了，但**在配之前被边缘缓存过的那个入口
chunk 仍然是 HIT 且没有 ACAO** ⇒ 切之前要在 ESA 控制台刷新一次
`/assets/*`（目录刷新），刷新完再切。

**不带 `Origin` 的 `curl` 曾经会把边缘缓存下毒**（2026-11-22、2026-11-23 两次
白屏的根因）：OSS 的 CORS 只在请求带 `Origin` 时才回
`Access-Control-Allow-Origin`；边缘 MISS 时拿到的就是一份**没有 ACAO** 的
响应，然后按 `max-age=31536000` 存一年 —— 之后所有浏览器带 `Origin` 来取，
命中这份，ES module 直接被 CORS 拦掉。

**2026-11-23 已根治**：ESA 上给 `cdn.xins.live` 配了一条响应头规则，对
`/assets/*` **无条件**加 `Access-Control-Allow-Origin: *` —— 谁来抓都不会下毒。
实测（全部**不带** `Origin`）：边缘**新生成**的（`x-site-cache-status: MISS`）
与**缓存命中**的（`HIT`）响应**都带** ACAO ⇒ **命中缓存时规则也生效**，
2026-11-23 被污染过的那两条（`index-P5rCN7mT.js`、`BalanceSheet-D8bij-TO.css`）
现在也带上了 ⇒ **不用清缓存**。核对缓存状态时**仍然建议带**
`-H "Origin: https://acct.xins.live"` —— 要看到与浏览器一致的响应。

> **规则的作用范围**（2026-11-23）：`/assets/*` 与**打印字体**
> （`/api/print/fonts/*`）都在里面 —— 字体那条是当天补的，因为跨源字体取回
> **强制**走 CORS 校验，缺 ACAO 就是「锁定字体静默回退系统字体」（页面不报错，
> 只有控制台一行）。补完实测四种取法**都带、且只有一条** ACAO：HIT 带/不带
> `Origin`、MISS 带/不带 `Origin`（回源那次 OSS 也会加一条，没有变成重复头）。
> **发票图**（`/api/print/invoices/*`）还是 `<img>` 引的，`<img>` 不受 CORS
> 约束，加不加都不影响显示。

**发布时会自动「校正」边缘缓存**（`deploy/scripts/cdn_prewarm.sh`）：上传完
OSS 之后，带 `Origin` 把每个资源在边缘上打一遍，确认它在边缘上**取得到、
ACAO 在、而且真的是那段 JS**。**`.js` 缺 ACAO、取不到、或内容类型不对
（回的是 `text/html` —— 镜像回源把 SPA 首页写进了桶）都会挡住这次发布**
—— 那三种都会白屏，不能带着它上线。边缘整个不可达时只警告、不挡（那是网络
问题，不是「缓存不对」）。

> `Cache-Control: no-cache` **不能**强制边缘回源重填（2026-11-23 实测：
> `age` 不变、还是 HIT、条目没换）。它只是让边缘别直接拿旧缓存凑合。真正能
> 修掉「上一版被污染的条目」的是**控制台刷目录**或那条无条件 ACAO 规则。
> 这一层现在只是**兜底** —— 规则是控制台上的配置，代码管不了，护栏得自己
> 看得见问题。
>
> 这一层也**只管 `/assets/`**（前端产物里的那 170 个文件）。打印字体与发票图
> 是另一条上传路径（`backend/app/cdn/warm.py` 直传进桶），**不在预热范围里**
> —— 它们缺 ACAO 时，只有边缘规则能救。

`deploy/verify_cdn.sh` 现在也带 `Origin` 请求，并且认得
「静态基址在构建期定死」那种绝对地址的入口引用。

**结果（2026-11-22 22:41）**：桶级 CORS 配好、ESA 刷新 `/assets/*` 之后切成功
—— 新标签页控制台零报错，入口与静态资源都从 CDN 取。剩下的那一半（动态 chunk
仍回源）就是构建期基址要解决的问题，见上。

**切换顺序**（顺序错了页面会白屏）：
1. 先把 `cdn.xins.live` 在 ESA 里接好、源站装好这份 vhost 并 `nginx -t` 通过；
2. 用 `CWQ_ASSET_BASE=https://cdn.xins.live/` 发布一次前端，**用真实浏览器**
   确认页面与资源都正常（`curl` 正常不代表浏览器正常 —— 见上面那张表）；
3. **最后**再把 `acct.xins.live` 的 DNS 从 CDN 改成直连源站的 A 记录。

回退：`CWQ_ASSET_BASE=/` 重发一次即可，vhost 留着无害。**但产物是构建期定址的**：
`index.html` 里的 `https://cdn.xins.live/assets/...` 是烤进去的，`CWQ_ASSET_BASE=/`
改不动它 —— 要么重新构建（不传 `VITE_BASE`），要么手工把 `index.html` 里的
CDN 前缀换回 `/`。`emit_frontend_runtime.py` 从不给绝对地址剥前缀。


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
## 十三、桌面客户端

`tools/desktop-shell/` 把线上站点包成一个独立窗口的 Windows 程序（`CWQ.exe`）。

| 是 | 不是 |
| --- | --- |
| 一个 exe，双击打开线上站点 | 桌面版（不带离线数据） |
| 后端、数据库、部署全在服务器上 | 改了前端逻辑的东西 |
| 线上站点更新了，壳里的内容跟着更新 | 需要用户自己装浏览器的安装包 |
| 零运行时第三方依赖（只用标准库） | 一个需要长期维护的分支 |

它**不碰业务代码**，`backend/` 和 `frontend/` 一行都不用改。详见 [`tools/desktop-shell/README.md`](tools/desktop-shell/README.md)。

---

## 十四、文档索引

| 文档 | 内容 |
| --- | --- |
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | 架构细节（很长，按模块逐层展开） |
| [`deploy/cloudflare.md`](deploy/cloudflare.md) | **部署到 CDN（Cloudflare 形态）**：缓存规则、必关开关、真实 IP 还原、已知限制 |
| [`deploy/esa-mtls.md`](deploy/esa-mtls.md) | **阿里云 ESA 回源双向校验（mTLS）**：源站侧配置、控制台步骤、切换与回滚、真实 IP 还原、实测结论 |
| [`tools/desktop-shell/README.md`](tools/desktop-shell/README.md) | 桌面壳说明 |
| [`tools/uitest/README.md`](tools/uitest/README.md) | UI 探测脚本说明 |
