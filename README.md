# 云财务记账系统

面向多账套、跨年度的云端财务记账系统。后端使用 FastAPI + PostgreSQL，前端使用 Vue 3 + Element Plus，覆盖凭证处理、账簿查询、报表设计、打印导出、发票识别、期末结账、数据备份和插件扩展。

系统只有一条核心原则：**唯一事实来源是凭证与分录**。科目余额、总账、明细账、科目余额表、财务报表、打印和 Excel 导出，全部由同一套账簿聚合引擎派生，不存在另一份需要人工核对的余额数据。

---

## 目录

- [1. 功能概览](#1-功能概览)
- [2. 技术架构](#2-技术架构)
- [3. 目录结构](#3-目录结构)
- [4. 本地开发](#4-本地开发)
- [5. 配置说明](#5-配置说明)
- [6. 测试与 CI](#6-测试与-ci)
- [7. 生产部署](#7-生产部署)
- [8. 插件扩展](#8-插件扩展)
- [9. 安全与数据边界](#9-安全与数据边界)
- [10. 文档索引](#10-文档索引)

---

## 1. 功能概览

### 1.1 账套与基础资料

- **多账套**：同一单位可按用途拆分多个账套（如租金账套、管理费账套），账套之间数据隔离，用户按账套授权。
- **跨年度**：一个账套包含多个会计年度。年度结转只向同一账套追加下一年度的 12 个会计期间，不复制账套、不复制科目表。
- **账套初始化**：固定为「先科目、后期初」两步。科目表未确认前不能导入期初余额，避免期初数据挂不到科目上。
- **科目体系**：支持 4-2-2 等逐级编码规则、树形科目、末级控制、停用、常用科目、手工增删改，以及用友科目表 Excel 导入。
- **期初余额**：支持手工录入和 Excel 导入，兼容本系统导出模板与用友「科目余额表」；导入前逐行预览，非末级科目会被拒绝。

### 1.2 凭证处理

- **自动编号**：凭证号由系统按「凭证字 + 四位序号」生成（如 `记0001`），新增、插入、修改均不允许手工改号，期间内唯一。
- **分录录入**：支持回车连续增加分录、借贷方向、红字冲销；数据库层校验借贷平衡、金额非零、科目必须为末级。
- **凭证操作**：新增、修改、删除、批量删除、插入凭证、增加凭证、前后翻页、记账 / 反记账。
- **组合查询**：按期间、日期、状态、来源、凭证号 / 摘要关键字、分录金额区间、科目筛选。
- **整理凭证**：两种模式——补断号（保持顺序压紧编号）或按日期重排后重新编号。先预览差异再执行；已记账凭证的号原样保留，系统结转凭证排在最后。
- **凭证体检**：检查断号、未记账凭证以及期间借贷 / 余额平衡，供列表提醒和记账、结账前的闸门使用。
- **Excel 导入**：支持 `.xlsx` 与旧版 `.xls`，按文件内容而不是后缀分流；兼容用友序时账（每行重复日期与凭证号）。采用「解析暂存 → 逐张预览 → 确认入库 / 作废」三段式，不会边读边写。
- **导入模板**：系统直接提供凭证导入模板下载。

### 1.3 期末处理

- **结转损益**：将损益类科目本期发生额结转到本年利润，生成系统结转凭证；可重复执行，旧系统结转凭证会先被识别并清理。
- **结账**：自动处理未记账凭证，检查未记账、试算平衡与期间完整性，然后锁定期间。关闭第 N 期时，前面尚未结账的期间会一并结账。
- **反结账**：先预览影响范围，再批量解锁；已记账凭证按规则回退。数据库触发器保证已结账期间不可写入。
- **年度结转**：为账套追加下一年度 12 个期间，把本年期末余额结转为下一年年初余额，并处理本年利润结转。要求当年各期已结账。

### 1.4 账簿查询

- **科目余额表**：期初、本期发生、本年累计、期末余额；支持期间区间、科目范围（一级 / 末级 / 全部）以及是否包含未记账凭证；同时返回试算平衡校验结果。
- **总账**：按科目汇总区间期初、区间发生、累计发生和期末余额。
- **明细账**：末级科目逐笔展示；父级科目按科目树汇总，并可展开所选子科目范围。
- **跨年查询**：账簿按账套内连续的期间序号聚合，跨年度区间查询天然连续；「本年累计」在每个年度 1 月重新起算。
- **口径一致**：屏幕、打印和导出共用同一套查询结果。

### 1.5 报表

- **内置报表**：资产负债表、利润表，按《小企业会计准则》版式，使用科目编码取数。
- **报表设计**：可视化增删行列、配置单元格公式、设置取数口径、隐藏行、改名、复制、删除；支持打印预览和 Excel 导出。
- **公式能力**：支持 `科目()`、`合计()` / `SUM()`、`上期()`、`IF()`、`四舍五入()` / `ROUND()`、`ABS()`、`MAX()`、`MIN()`，支持 `A1` 单元格、`A1:B5` 区域与 `$` 锁定引用，以及 `{{本期}}`、`{{上期}}`、`{{年初}}` 期间占位符。
- **写时复制**：内置报表为所有账套共享的只读基线。某账套第一次进入设计模式修改时，系统会先复制一份归属该账套的副本，不影响其他账套。
- **外部模板迁移**：支持导入用友 UFO 5.10 / 8.00 的 `.rep` / `.rbk` 报表模板，仅迁移结构与公式，不导入历史金额。
- **报表口径**：损益类「本期金额 / 本年累计」使用报表口径，排除结转凭证；总账、余额表、打印使用账簿口径，包含结转凭证。两者差额恰好是结转凭证金额，界面会明确标注，不做强行抹平。

### 1.6 打印与导出

- **HTML + CSS 打印**：预览、浏览器打印、另存 PDF 共用同一份 HTML，避免三套渲染结果不一致。
- **模板可配置**：纸型（当前前端统一为 A4）、纵向 / 横向、页边距、标题、副标题、字体、列定义、页眉信息、页脚和页码。
- **模板层级**：系统基线、账套模板、个人私有副本。财务可以自助调整版式，个人改版不会影响同事。
- **打印范围**：记账凭证、总账、明细账、科目余额表、报表。
- **Excel 导出**：凭证、总账、明细账、科目余额表、报表；单次导出最多 50,000 行，超限会明确报错而不是静默截断。

### 1.7 发票导入

- **批量上传**：支持一次上传多个 PDF，或按文件夹批量选择。
- **解析策略**：优先提取 PDF 文本层；文本质量不足时可调用 PaddleOCR 作为兜底（需要配置 OCR API）。
- **结构化结果**：识别购买方、销售方、发票号码、开票日期、项目明细、金额、税额、价税合计，并校验明细金额与价税合计的勾稽关系。
- **自动制证**：按供应商 / 客户名称或发票项目关键词匹配科目规则，生成未记账凭证；确认前可逐张核对和调整。
- **批次与追溯**：批次可查询、预览、提交、作废；原始 PDF 保留在本机 `data/invoices`，发票记录与生成的凭证建立追溯关系。

### 1.8 系统管理

- **用户与授权**：系统管理员可开号、停用、重置口令、分配账套；账套内角色分 `OWNER`、`ACCOUNTANT`、`VIEWER`。
- **操作日志**：记录删除、修改、记账、结账等关键操作，审计快照保留完整凭证内容，仅管理员可查看。
- **数据安全**：账套数据压缩后备份到阿里云 OSS，按日 / 周 / 月分级保留；每次运行（含失败）都会留下记录，包含对象键、字节数、SHA256 和错误信息。
- **计划任务**：应用内调度器负责 OSS 备份、插件导入清理和插件声明的周期任务；也支持外部定时服务通过 tick 接口触发。
- **外部服务配置**：OCR 地址、模型、Token 等可在「系统管理 → 外部服务」中维护，数据库配置优先于环境变量。

### 1.9 插件扩展

- 插件以签名后的 `.cwp` 包安装，可提供后端接口、独立数据表、前端页面、菜单和定时任务。
- 宿主统一负责登录、插件使用权、账套角色、会计校验、文件留存和最终提交；插件只负责自身业务规则。
- 默认关闭，详见 [插件扩展](#8-插件扩展)。

---

## 2. 技术架构

```
┌──────────────────────────────────────────────┐
│ 浏览器                                        │
│ Vue 3 + Vue Router + Pinia + Element Plus     │
└───────────────────┬──────────────────────────┘
                    │ /api  JSON + JWT
┌───────────────────▼──────────────────────────┐
│ FastAPI                                       │
│ 路由层 → 服务层 → 账簿聚合引擎                 │
│ 认证 / 权限 / 校验 / 审计                      │
└───────┬───────────────────────┬──────────────┘
        │                       │
┌───────▼──────────────┐  ┌─────▼────────────────┐
│ PostgreSQL 16         │  │ 本地文件              │
│ 凭证、分录、期间、科目 │  │ data/invoices        │
│ 报表、打印、审计、备份 │  │ data/plugins         │
└───────────────────────┘  └──────────────────────┘
        │
┌───────▼──────────────┐  ┌──────────────────────┐
│ 阿里云 OSS（备份）     │  │ PaddleOCR API（可选） │
└───────────────────────┘  └──────────────────────┘
```

### 2.1 技术栈

| 层 | 技术 |
|---|---|
| 后端框架 | Python 3.11、FastAPI、Uvicorn / Gunicorn |
| 数据访问 | SQLAlchemy 2.x、Alembic |
| 数据库 | PostgreSQL 16 |
| 前端 | Vue 3.5、Vite 6、Vue Router 4、Pinia 2、Element Plus 2 |
| 报表与表格 | 自研公式引擎、openpyxl、xlrd、olefile |
| 发票解析 | pypdfium2、PaddleOCR API（可选） |
| 备份 | 阿里云 OSS SDK（oss2） |
| 插件 | Ed25519 签名、RFC 8785 规范化、croniter |
| 测试 | pytest + pytest-xdist、Node.js `node --test`、Playwright |

### 2.2 核心数据模型

| 表 | 作用 |
|---|---|
| `book` | 账套；记录单位名称、账套名、起始年度、启用月份、科目编码规则、初始化状态 |
| `period` | 会计期间；每个账套每年 12 期，`ord` 在账套内跨年度连续，`locked` 是结账锁 |
| `period_opening` | 期初快照；只存账套启用录入和年度结转写入的「真期初」 |
| `subject` | 科目树；末级科目才能挂分录，支持余额方向、损益结转开关和核算标记 |
| `voucher` / `entry` | 凭证与分录，是系统的唯一事实来源；分录冗余保存 `book_id` / `period_ord` 供账簿聚合 |
| `report_template` / `report_row` / `report_col` / `report_cell` | 可配置报表的结构与公式 |
| `print_template` | 打印模板；支持系统基线、账套模板和个人私有副本 |
| `invoice_*` | 发票批次、发票记录、自动制证配置与科目匹配规则 |
| `audit_log` | 操作审计与凭证快照 |
| `sys_user` / `sys_user_book` | 用户与账套授权 |
| `sys_backup_run` | 每次备份运行记录 |
| `plugin_*` | 插件注册、安装尝试、用户授权、worker 租约、导入批次等 |

### 2.3 数据一致性

- **单一聚合引擎**：总账、明细账、科目余额表、报表和打印都从 `ledger/engine.py` 取数，避免同一口径出现多份实现。
- **期初可推导**：除账套启用和年度结转外，期初余额由上一期期末实时推导；反结账只需解除锁定，数字自然回算。
- **数据库护栏**：PostgreSQL 触发器与约束负责借贷平衡、金额非零、期间锁定、已记账凭证不可随意修改、科目末级完整性、分录冗余列同步等不变量，绕过 API 直接改库也会被拦下。
- **跨请求缓存**：账簿聚合缓存以 `book.data_version` 为键。任何影响聚合的写入都会在同一事务中递增版本号，保证写入后新请求立即读到新数据；缓存只做加速，不承担正确性。
- **迁移唯一入口**：建表、改表只由 Alembic 负责。应用启动时只校验 schema 版本，不执行 DDL；版本不符会拒绝启动并提示执行 `alembic upgrade head`。

---

## 3. 目录结构

```
.
├── backend/
│   ├── app/
│   │   ├── api/              # HTTP 路由：认证、账套、科目、凭证、账簿、报表、打印、发票、系统管理
│   │   ├── accounting/       # 凭证、期间、结转、整理、Excel 导入与账套初始化
│   │   ├── ledger/           # 账簿聚合引擎、查询与跨请求缓存
│   │   ├── reports/          # 报表公式、求值、模板导入
│   │   ├── printing/         # 打印模板、HTML 预览与 Excel 导出
│   │   ├── invoice/          # 发票 PDF 解析、OCR 调用与原件存储
│   │   ├── backup/           # OSS 备份编排、分级保留与恢复
│   │   ├── plugins/          # 插件加载、权限、签名、钩子、worker 与导入
│   │   ├── scheduler/        # 应用级计划任务
│   │   ├── core/             # 配置、数据库、认证、上传限制、schema 校验
│   │   ├── models/           # SQLAlchemy 模型
│   │   └── seed/             # 内置科目表、内置报表、演示数据辅助
│   ├── migrations/           # Alembic 迁移
│   ├── scripts/              # 初始化、演示数据、预检、备份、插件打包等
│   ├── tests/                # 后端测试
│   ├── requirements.txt      # 运行时依赖（人工维护下界）
│   ├── requirements.lock     # 运行时逐包定版
│   ├── requirements-dev.txt  # 开发 / 测试依赖
│   └── requirements-dev.lock # 开发环境逐包定版
├── frontend/
│   ├── src/
│   │   ├── api/              # 后端接口封装
│   │   ├── components/       # 通用组件与金额表格
│   │   ├── composables/      # 组合式函数
│   │   ├── layouts/          # 主布局、标签页、账套与期间选择
│   │   ├── plugins/          # 插件前端运行时
│   │   ├── stores/           # Pinia 状态
│   │   ├── utils/            # 金额、期间、打印、报表模板等工具
│   │   └── views/            # 各业务页面
│   └── tests/                # 前端 Node 测试
├── deploy/
│   ├── deploy.sh             # 生产发布脚本
│   ├── systemd/              # API、备份、发布等 systemd 单元
│   ├── nginx/                # 同源反向代理与安全响应头
│   ├── tests/                # 发布脚本与 dev.sh 的沙箱测试
│   └── tuning.md             # 容量与调优说明
├── docs/                     # 插件开发文档
├── tools/uitest/             # Playwright 浏览器探测脚本
├── .github/workflows/ci.yml  # CI：测试、构建、镜像、发布演练、插件演练
├── dev.sh                    # 本地一键启动 / 停止 / 状态 / 诊断
├── .env.example              # 完整配置示例
└── ARCHITECTURE.md           # 详细设计说明
```

---

## 4. 本地开发

### 4.1 环境要求

| 工具 | 版本建议 | 用途 |
|---|---|---|
| Python | 3.11 | 后端运行时与测试 |
| PostgreSQL | 16 | 数据库；推荐用 Docker 启动 |
| Node.js | 22 或更高 | 前端开发、测试与构建 |
| pnpm | 10 | 前端依赖安装（仓库提交的是 `pnpm-lock.yaml`） |
| Docker | 可选 | 仅用于本地 PostgreSQL |

> `dev.sh` 是 Bash 脚本，建议在 macOS / Linux 或 WSL 中运行。

### 4.2 启动 PostgreSQL

开发环境的默认连接串是 `postgresql+psycopg://cwq:cwq123@127.0.0.1:15432/cwq`，对应一个名为 `cwq-pg` 的容器：

```bash
docker run -d --name cwq-pg \
  -e POSTGRES_USER=cwq \
  -e POSTGRES_PASSWORD=cwq123 \
  -e POSTGRES_DB=cwq \
  -p 15432:5432 \
  -v cwq-pg-data:/var/lib/postgresql/data \
  postgres:16
```

端口使用 15432 是为了避开宿主机上可能已有的 5432 服务。若改用其他端口或已有 PostgreSQL，请同步修改 `backend/.env` 中的 `DATABASE_URL`。

### 4.3 安装后端

```bash
cd backend
python3.11 -m venv .venv
.venv/bin/pip install -r requirements-dev.lock
cp ../.env.example .env
```

编辑 `backend/.env`，至少确认：

```dotenv
APP_ENV=dev
DATABASE_URL=postgresql+psycopg://cwq:cwq123@127.0.0.1:15432/cwq
```

`APP_ENV` 默认是 `prod`。本地开发必须显式设为 `dev` 或 `test`，否则会因默认 JWT 密钥和默认数据库口令被生产配置校验拒绝启动——这是有意的 fail-closed 行为。

### 4.4 初始化数据库与演示数据

```bash
cd backend
.venv/bin/python scripts/init_db.py --reset
```

该命令会执行全部 Alembic 迁移，创建基础用户和两个账套：

- 用户：`admin` / `zhangsan`，初始密码均为 `123456`
- 账套：`紫欣星悦荟 · 租金账套`、`紫欣星悦荟 · 管理费账套`
- 每个账套自动安装标准科目表，并生成 2026 年 12 个会计期间

如果需要一套更完整的演示账，再执行：

```bash
cd backend
.venv/bin/python scripts/seed_demo.py --reset
```

演示账套为「启明物业 2026 年度」：1～11 月已结转损益并结账，12 月已录业务但未结转、未结账，适合体验「结转损益 → 结账 → 年度结转」的完整流程。

> `init_db.py --reset` 会清空数据库 schema；`seed_demo.py --reset` 会删除并重建演示账套。两者都只应在本地开发库使用。

如果不想清空数据库，也可以只执行迁移，再由管理员在界面中建账：

```bash
cd backend
.venv/bin/alembic upgrade head
```

### 4.5 安装前端

```bash
cd frontend
pnpm install --frozen-lockfile
```

### 4.6 启动开发环境

推荐使用仓库根目录的一键脚本：

```bash
./dev.sh
```

它会依次完成：

1. 启动已存在的 `cwq-pg` 容器；
2. 执行 schema / 数据库预检，预检不通过就不启动后端；
3. 启动后端 `http://127.0.0.1:8000`；
4. 启动前端 `http://127.0.0.1:5173`；
5. 真正请求健康检查和就绪探针，确认服务能应答后才打印访问地址。

其他命令：

```bash
./dev.sh status
```

```bash
./dev.sh stop
```

```bash
./dev.sh doctor
```

`doctor` 用于诊断「端口在监听但没人应答」这类假活状态。若启用了插件（`PLUGIN_ENABLED=true`），`dev.sh` 会改用 supervisor 启动器并放弃热重载，以保证多 worker 的插件代次一致；修改后端代码后需要重新执行 `./dev.sh stop && ./dev.sh`。

也可以分别手工启动：

```bash
cd backend
.venv/bin/python scripts/preflight.py
.venv/bin/uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

```bash
cd frontend
npm run dev
```

### 4.7 访问地址

- 前端：`http://127.0.0.1:5173`
- 后端健康检查：`http://127.0.0.1:8000/api/health`
- 后端就绪检查：`http://127.0.0.1:8000/api/ready`
- 接口文档：仅在 `dev` / `test` 环境开放 `/docs` 与 `/openapi.json`，生产环境默认关闭

### 4.8 常用脚本

| 脚本 | 用途 |
|---|---|
| `backend/scripts/preflight.py` | 启动前检查数据库与 schema 版本；退出码 3 = 版本不符，4 = 连不上数据库 |
| `backend/scripts/init_db.py` | 迁移建表 + 基础用户 / 账套 + 标准科目表 |
| `backend/scripts/seed_demo.py` | 生成完整演示账套 |
| `backend/scripts/seed_perf.py` | 生成压测数据 |
| `backend/scripts/db_backup.py` | `pg_dump` 备份与 `--restore` 恢复 |
| `backend/scripts/backup_to_oss.py` | 手动触发 OSS 备份 |
| `backend/scripts/merge_book_years.py` | 将旧模型「一年一个账套」的数据合并为「一个账套多个年度」 |
| `backend/scripts/plugin_package.py` | 生成 Ed25519 密钥、签名 `.cwp` 插件包、校验插件包 |
| `backend/scripts/plugin_status.py` | 检查插件 worker 屏障状态 |
| `backend/scripts/loadtest.py` | 压测脚本 |

---

## 5. 配置说明

所有配置都可通过环境变量覆盖。完整清单、默认值和取舍说明见 [`.env.example`](.env.example)。后端从 `backend/.env` 读取配置，因此本地开发时应把文件放在 `backend/` 目录下。

### 5.1 关键配置

| 变量 | 默认值 | 说明 |
|---|---|---|
| `APP_ENV` | `prod` | 运行环境。`dev` / `test` 跳过生产配置校验；未显式配置时按生产处理 |
| `DATABASE_URL` | `postgresql+psycopg://cwq:cwq123@localhost:15432/cwq` | 数据库连接串 |
| `JWT_SECRET` | 开发默认值 | 生产必须改为随机长串（至少 32 字节），否则拒绝启动 |
| `JWT_ALGORITHM` | `HS256` | 只允许 `HS256` / `HS384` / `HS512` |
| `ACCESS_TOKEN_MINUTES` | `720` | 普通用户令牌有效期 |
| `ADMIN_TOKEN_MINUTES` | `240` | 管理员令牌上限，实际取它与全局值的较小者 |
| `CWQ_API_WORKERS` | `2` | 后端 worker 进程数，生产与开发 supervisor 共用 |
| `DB_POOL_SIZE` / `DB_POOL_MAX_OVERFLOW` / `DB_POOL_TIMEOUT` | `5` / `10` / `30` | 每个进程的连接池参数；实际 PG 连接数为「进程数 ×（池大小 + 溢出）」 |
| `DB_POOL_RECYCLE` | `300` | 连接回收秒数，用于兜住云数据库 / NAT 的空闲断连 |
| `REGISTRATION_ENABLED` | `false` | 自助注册开关；默认关闭，由管理员开号 |
| `TRUSTED_PROXIES` | 空 | 可信反向代理 IP / CIDR。留空时只认 TCP 对端；在 nginx 后面建议设为 `127.0.0.1` |
| `LOG_LEVEL` | `INFO` | 日志级别；生产禁止 `DEBUG` |
| `DB_ECHO` | `false` | SQL 回显；生产禁止开启，避免把凭证金额写进日志 |
| `IMPORT_MAX_BYTES` 等 | 20 MB 等 | Excel 导入容量上限；修改时要同步调整 nginx 的 `client_max_body_size` |
| `INVOICE_MAX_BYTES` / `INVOICE_MAX_TOTAL_BYTES` / `INVOICE_MAX_FILES` | 20 MB / 20 MB / 60 | 发票上传限制 |
| `INVOICE_OCR_API_URL` / `INVOICE_OCR_API_TOKEN` | PaddleOCR 地址 / 空 | OCR 兜底服务；不配置 Token 时仅处理文本型 PDF |
| `OSS_ENDPOINT` / `OSS_ACCESS_KEY_ID` / `OSS_ACCESS_KEY_SECRET` / `OSS_BUCKET` | 空 | 阿里云 OSS 备份凭据；也可在「系统管理 → 数据安全」中配置，数据库配置优先 |
| `BACKUP_ENABLED` / `BACKUP_INCLUDE_SYSTEM` | `true` / `true` | 定时备份开关与是否包含系统级数据 |
| `PLUGIN_ENABLED` | `false` | 插件总开关；生产启用前请阅读插件规范与风险评估 |
| `PLUGIN_TRUSTED_KEYS` | `{}` | `key_id -> Base64 Ed25519 公钥` 的 JSON；不要填私钥 |

### 5.2 生产配置校验

非 `dev` / `test` 环境下，应用启动前会拒绝以下配置：

- `JWT_SECRET` 仍为默认值、长度不足 32 字节或属于常见占位符；
- `JWT_ALGORITHM` 不是 HMAC 白名单中的算法；
- 数据库口令仍是源码默认值；
- 生产环境使用 `DEBUG` 日志级别；
- 生产环境开启 `DB_ECHO`。

校验失败时进程不会启动，并会一次性列出所有问题和修改方法。这一步发生在连接数据库之前，避免「库已经改过、进程才退出」。

---

## 6. 测试与 CI

### 6.1 后端测试

后端测试需要一个**独立的** PostgreSQL 测试库，库名必须以 `_test` 结尾。测试夹具会执行 `DROP SCHEMA public CASCADE`，绝不能指向开发库或生产库。

创建测试库：

```bash
docker exec cwq-pg createdb -U cwq cwq_test
```

运行全量测试：

```bash
cd backend
APP_ENV=test \
CWQ_TEST_DATABASE_URL=postgresql+psycopg://cwq:cwq123@127.0.0.1:15432/cwq_test \
.venv/bin/pytest
```

`pytest.ini` 默认使用 `-n 6` 并行执行，每个 worker 会创建独立的测试库。调试单条用例时可追加 `-n 0` 或 `-p no:xdist`。

### 6.2 前端测试与构建

```bash
cd frontend
npm run test
```

```bash
cd frontend
npm run build
```

### 6.3 CI

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) 包含六类任务：

| Job | 内容 |
|---|---|
| `backend` | 全量 pytest（真实 PostgreSQL + `pg_dump` / `psql`），并断言安全护栏用例确实 PASSED、收集用例数不低于下限 |
| `frontend` | `node --test`、测试文件发现数量校验、`vite build` |
| `docker` | 构建后端镜像，确认 `alembic.ini` 与 `migrations/` 进入镜像 |
| `deploy` | 用沙箱演练发布脚本 `deploy/deploy.sh` |
| `plugin-browser` | 生产构建 / CSP、签名插件安装、双 worker 重启、用户授权闭环 |
| `build-artifacts` | 生成后端 / 前端部署产物；依赖 `backend`、`frontend`、`plugin-browser` 全部成功 |

---

## 7. 生产部署

生产部署走 [`deploy/`](deploy/) 目录，不使用根目录的 `backend/Dockerfile`。该 Dockerfile 只用于开发 / 试验，不是生产方案。

### 7.1 部署形态

```
GitHub Actions
    │ 构建并产出 backend / frontend tar.gz + manifest + SHA256
    ▼
deploy/deploy.sh
    │ 取产物 → 校验 SHA256 → 备份数据库 → 解包到暂存
    │ 安装运行时依赖 → Alembic 迁移 → 切换 release → 重启 systemd → 健康检查
    ▼
systemd: cwq-api.service  →  preflight.py  →  start_server.py (2 workers)
nginx:  同源反向代理 /api 与前端静态文件，TLS 终结
```

发布脚本遵循几条硬规则：

- 产物取不到或校验不通过，不改动现网；
- 表结构变更只由 Alembic 负责，迁移前必须先备份数据库；
- 备份失败就不迁移；
- 依赖与迁移以本次产物里的文件为准，不读上一版残留；
- 上一版保留若干个 release，回滚是切回旧目录，而不是重新构建。

### 7.2 服务器要求

- Linux（推荐 Debian 12 / Ubuntu 24.04）与 systemd；
- PostgreSQL 16；
- Python 3.11 与 `backend/requirements.lock` 中的运行时依赖；
- nginx（需支持 `http2 on`，即 nginx ≥ 1.25.1）；
- `pg_dump` / `psql`（备份与恢复使用）；
- **不需要** Node.js、pnpm 或 pytest。

### 7.3 部署步骤

```bash
sudo deploy/deploy.sh
```

只做检查、不发布：

```bash
sudo deploy/deploy.sh --check-only
```

如果 CI 产物已经下载到本地目录，可以完全绕开 GitHub CLI：

```bash
sudo ARTIFACT_DIR=/path/to/artifacts deploy/deploy.sh
```

### 7.4 关键运维文件

| 文件 | 说明 |
|---|---|
| `deploy/systemd/cwq-api.service` | API 服务；启动前执行 `preflight.py`，worker 数由 `CWQ_API_WORKERS` 控制 |
| `deploy/systemd/cwq-deploy.service` | 发布任务单元 |
| `deploy/systemd/cwq-backup.*` / `cwq-oss-backup.*` | 数据库备份与 OSS 备份定时器 |
| `deploy/nginx/cwq.conf` | 同源反向代理、TLS、安全响应头、上传大小限制 |
| `deploy/tuning.md` | 连接池、worker、文件描述符等容量说明 |

### 7.5 备份与恢复

- 定时备份由应用内调度器执行，默认每天北京时间 03:47 触发 OSS 备份（`system:oss_backup`）。
- 备份按日 / 周 / 月分级：日备保留 30 天，周备保留 365 天，月备永久保留。
- 每次运行都会写入 `sys_backup_run`，失败也留痕；界面上的「数据安全」页读取的就是这张表。
- 数据库级备份 / 恢复使用 `pg_dump` / `psql`：

```bash
cd backend
.venv/bin/python scripts/db_backup.py > backup.sql
```

```bash
cd backend
.venv/bin/python scripts/db_backup.py --restore --file backup.sql
```

恢复前脚本会检查输入是否像真正的 `pg_dump` 输出，并使用单事务执行，避免留下「恢复了一半」的数据库。

---

## 8. 插件扩展

插件系统默认关闭。启用前请阅读：

- [插件开发总览](docs/plugin-overview.md)
- [Manifest、权限与运行时参考](docs/plugin-spec.md)
- [快速开始](docs/plugin-guide.md)
- [插件数据与导入 API](docs/plugin-data.md)
- [插件风险说明](docs/plugin-risk.md)
- [插件验收与排查](docs/plugin-verification.md) / [troubleshooting](docs/plugin-troubleshooting.md)

### 8.1 插件能做什么

- 提供后端 HTTP 接口和前端页面；
- 创建并维护插件自己的数据表；
- 读取当前用户有权访问的账套与科目；
- 接收文件、解析为凭证草稿，由用户确认后整批提交；
- 监听宿主事件（当前支持期末结账）；
- 声明由外部 tick 驱动的周期任务。

### 8.2 权限模型

插件必须在 `plugin.json` 中声明 capability，未声明的能力不会出现在运行上下文中：

`book:read`、`book:write`、`ledger:read`、`subject:read`、`voucher:write`、`plugin_data:rw`、`audit:write`、`settings:rw`、`upload:read`、`import:rw`。

插件授权与账套权限是两层独立判断：管理员决定谁可以使用插件，账套角色决定该用户能读写哪个账套。

### 8.3 打包与安装

生成 Ed25519 密钥：

```bash
cd backend
.venv/bin/python scripts/plugin_package.py keygen \
  --private /secure/plugin-key.pem \
  --key-id local-dev
```

签名插件包：

```bash
cd backend
.venv/bin/python scripts/plugin_package.py build /path/to/plugin-source \
  --private /secure/plugin-key.pem \
  --key-id local-dev \
  --output /path/to/plugin.cwp
```

校验插件包：

```bash
cd backend
.venv/bin/python scripts/plugin_package.py verify /path/to/plugin.cwp \
  --key-id local-dev \
  --public-key <Base64 公钥>
```

安装时由管理员在「系统管理 → 扩展管理」上传 `.cwp`，配置 `PLUGIN_TRUSTED_KEYS` 后重启服务，再授权用户。插件启用后，`dev.sh` 与生产环境都会走 supervisor 启动器。

> 插件是运行在宿主进程内的受信任代码，签名和 SDK 约束用于控制发布来源与误装风险，**不是安全沙箱**。只安装经过内部审阅的插件包。

---

## 9. 安全与数据边界

### 9.1 认证与权限

- 口令使用 PBKDF2-HMAC-SHA256（240,000 次迭代）加随机盐存储。
- JWT 为服务端无状态令牌，但用户表保存 `token_version`；重置口令或停用账号会立即作废该用户此前签发的所有令牌。
- 账套角色采用白名单判定：只有 `OWNER`、`ACCOUNTANT` 可写，`VIEWER` 及任何无法识别的角色值一律按只读处理。
- 管理员可查看全量审计日志；普通会计不可访问。
- 登录失败按账号锁定，同时按来源 IP 做软节流（429 + `Retry-After`），默认不做 IP 硬锁，避免 NAT 环境下误伤整个办公网。

### 9.2 数据库护栏

会计不变量不依赖前端按钮，最终由 PostgreSQL 触发器与约束保证：

- 凭证借贷必须平衡，分录金额不得为 0（负数合法，用于红字冲销）；
- 已结账期间拒绝任何凭证 / 分录写入；
- 已记账凭证不可随意修改或删除；
- 科目必须为末级才能挂分录，科目树不能有环；
- 分录的账套与期间冗余列由触发器维护，不允许自行漂移；
- 错误的角色值无法写入 `sys_user_book`。

### 9.3 敏感数据

- `data/invoices/` 保存发票原件和解析结果，含购销方税号等敏感信息，已被 `.gitignore` 排除。
- `data/plugins/` 保存插件包与插件数据，必须位于持久数据盘；升级主程序不得覆盖或清空。
- 备份产物包含完整账套数据，应按生产数据同等保护；OSS 凭据不要提交到仓库。
- SQL 回显、调试日志、备份口令都可能泄露数据，生产环境已通过启动校验禁止相关配置。

### 9.4 错误与审计

- 每个请求生成或透传 `X-Request-ID`，响应头和日志使用同一个请求号。
- 数据库约束类错误返回可读中文提示；非约束类错误只返回脱敏提示与请求号，详细信息留在服务端日志。
- 登录失败、数据库护栏拒绝、结账 / 反结账、凭证删除和修改等关键路径都会留痕。

---

## 10. 文档索引

| 文档 | 内容 |
|---|---|
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | 详细架构、账务模型、口径约定与设计取舍 |
| [`docs/plugin-overview.md`](docs/plugin-overview.md) | 插件开发总览 |
| [`docs/plugin-spec.md`](docs/plugin-spec.md) | Manifest、capability、运行时与定时任务契约 |
| [`docs/plugin-guide.md`](docs/plugin-guide.md) | 从零创建第一个插件 |
| [`docs/plugin-data.md`](docs/plugin-data.md) | 插件数据表与导入 API |
| [`docs/plugin-risk.md`](docs/plugin-risk.md) | 插件安全边界与风险 |
| [`docs/plugin-verification.md`](docs/plugin-verification.md) | 插件验收流程 |
| [`docs/plugin-troubleshooting.md`](docs/plugin-troubleshooting.md) | 插件常见问题 |
| [`deploy/tuning.md`](deploy/tuning.md) | 部署容量与调优 |
| [`压测基线报告_2026-10-15.md`](压测基线报告_2026-10-15.md) | 性能基线与压测方法 |
| [`项目审计报告_2026-10-17.md`](项目审计报告_2026-10-17.md) | 最近一次项目审计记录 |

---

## 许可证

本仓库未附带开源许可证文件。在获得明确授权前，请勿将代码、数据或备份产物对外分发。
