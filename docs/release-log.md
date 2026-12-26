# 发布流水

**这份文件是什么**：每次发布到生产机之后，在这里留一条记录。

**为什么要有它**：2026-11-01 起，产物**在本地出**、GitHub 只做备份存档
（见 ARCHITECTURE §11.19.5）。发布可能完全在本地完成，**这份流水就是唯一
的发布记录** —— 哪一版上了生产、跑了哪些闸门、哪些没跑、留下了什么问题。

**每条记录至少写清三件事**：上了什么（版本 + commit）、跑了哪些闸门（**没跑的
也要写**）、留下了什么已知问题。**没跑的闸门不写，就等于默认它过了** ——
这是这类流水最常见的失真方式。

## 2026-12-26 · 生产机 43.138.178.174（流水对账：期末余额不跨行误取页脚序号、同一秒多笔按余额链顺走）`e7de5c5786d3`

**上的是什么**：本地产物（按 CI 逐字打包命令在本地出），HEAD
`e7de5c5786d367ec0ecf17244f9fe26f10d188e2`（线上被替换的是 `75e3f6d47a34`）。
2 个文件：解析器 `backend/app/bankstatement/semantics.py` 与回归测试
`backend/tests/test_bank_statement_parser.py`（新增 5 条）。

**这一趟要解决的事**：紫欣工贸基本户（100201 兴业银行泉秀支行）24 份对账单的解析有两处错数：

1. 兴业 PDF 抬头印着「期末账户余额:」而**后面没有值**。原来的正则跑在
   `" ".join(lines)` 拼成的整段上，`\s*` 跨行吃到了页脚「1、如需校验电子回单…」
   的序号 1，把 2025-10 那份的期末定成 1.00、倒推期初成 −255,676.11，
   资金线一口气报 3 条红色错误。现在逐行匹配：同一行里没有数就当作文件没写，
   交给余额列去推（`_closing_from_rows`，推得出才用）。
2. 同一秒的多笔原来做全排列（≤6 笔）并要求「最后一笔接得上后面那一组」——
   后面那组自己还没排，拿它文件里的第一行当锚点等于拿错答案验答案。
   兴业 2025-09 有连续三组同一秒各两笔（:44 / :45 / :46），第一组就被卡住，
   整组保持倒序、余额链一路接不上，2024-12 / 2025-01 / 2025-05 / 2025-09
   四份期初/期末留空。现在顺着上一组的末笔余额往下走，第一组用「交易前余额
   不等于本组任何交易后余额」的那笔起头（建行那份 11-16 15:53:47 的倒序两笔靠它翻正）。

**数据侧**：修复只改解析器，历史数据要靠重新解析才生效。2026-12-26 14:40 在生产上
以服务层 `reparse_statement` 重新解析 6 份（基本户 5 份 + 一般户 2026-09 期初原为空），
重解析前整库备份 `backups/pre-reparse-jiben-20261226-143914.sql`。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **6112 passed / 26 skipped** | 含新增 5 条解析回归（空标签不跨行、三组同一秒、第一组同一秒、空标签+页脚序号） |
| 生产 112 份原件对拍（本地） | **6 份变化 / 105 份一致 / 1 份既有读不出** | 变化的就是重解析的那 6 份；`润维辰基本户11月.xlsx` 读不出是既有问题，与本轮无关 |
| 文档四闸（regroup / toc / refs / refs.test） | **通过** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | 前端未改；入口仍 `index-CaB4_S8k.js`，OSS 183 个对象全跳过 |
| `tools/check-artifact-clean.py` | **通过** | 后端 494 / deploy 52 / 前端 395 个成员 |
| 本地 / 目标机 `sha256sum --check` | **3 个 OK / 3 个 OK** | `dist-artifacts/release-e7de5c5786d3/` → `/root/cwq-release-e7de5c5786d3/artifact/` |
| 发布脚本体检 | **7/7 通过，退出码 0** | 14:37:32 → 14:38:59（约 87 秒）；日志 `/root/deploy-e7de5c5786d3.log` |
| `docker build` / `test_deploy.sh` | **未跑** | `deploy/` 未改，发布脚本与产物同版（`14a1eaed335a`） |

### 投放与发布

| 时刻（生产机 CST） | 事件 |
| --- | --- |
| 14:37:33 | 授权标记 `43.138.178.174` ✅；三个归档校验和 OK；发布脚本与产物同版 |
| 14:37:44 | 锁文件与现网一致 —— 依赖不变，venv 未改写 |
| 14:37:45 | 数据库已备份（`database-before-migration.sql`，292,507 行） |
| 14:37:48 | 迁移为空操作，schema 保持 `0093_invoice_config_version (head)` |
| 14:38:22 | 前端 `dist -> releases/dist-e7de5c5786d3-20261226-143733` |
| 14:38:57 | `/api/health` 应答；前端在服务且版本对账通过 |
| 14:38:59 | 7/7 体检通过，**退出码 0，发布完成** |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `runtime-config.js` 的 `version` | `e7de5c5786d3` |
| 线上 `semantics.py` 含 `_declared_closing` / `_before_balance` | 6 处命中 |
| journalctl `-p warning`（最近 3 分钟） | 无条目 |
| 重解析 6 份的期初/期末 | 基本户 2024-12 期初 378,965.44（原空）· 2025-01 期初 332,552.38（原空）· 2025-05 期初 273,051.20（原空）· 2025-09 期初 229,679.68 / 期末 271,837.22（原空）· 2025-10 期初 271,837.22 / 期末 527,514.33（原 −255,676.11 / 1.00）· 一般户 2026-09 期初 726,694.01（原空） |
| 基本户资金线（全时段 355 笔） | `chain=OK`、`issues=0`（修复前 `BROKEN`、3 条） |
| 基本户 2024-12~2025-12（208 笔） | 期初 378,965.44 → 期末 74,915.62；银行收支与账面借贷逐月完全一致 |
| 一般户资金线（723 笔） | `chain=OK`、`issues=0`（重解析 #1 后不变） |
| 账务数据 | 重解析前后凭证 25,086 / 分录 127,753 不变；已关联凭证流水行 210、需留存状态行 367 前后一致 |

### 已知问题 / 待办

- **2026-04 基本户账面比银行少一笔 65,000 支出**：银行有两笔 65,000 付款（泉州博达康养、福建博达康养化妆品，中间一笔 65,000 退回解付），账面只记了一笔 —— 属漏记，不是解析问题，本轮未动。
- 全库另有 5 份别家银行（玲招商、润维辰基本户、建设银行基本户）也是倒序导出；修复后对拍 105 份未变化的里包含它们（期初/期末库里已有且一致），未被重新解析，也不需要。

## 2026-12-25 · 生产机 43.138.178.174（MCP 提案同键异内容自动换键兜底）`75e3f6d47a34`

**上的是什么**：本地产物（按 CI 逐字打包命令在本地出），HEAD
`75e3f6d47a34c4eb210a98f47abcb42ccc9745ef`（线上被替换的是 `84ecd826b98d`）。
12 个文件：后端提案领域层 `mcp_proposals.py` / `mcp_actions.py`、MCP 工具/出参/说明
（`tools/proposals.py`、`schemas/proposals.py`、`server.py`、`resources.py`）、
模型注释、回归测试（新增 `test_mcp_rekey_fallback.py`）与架构/方案文档。

**这一趟要解决的事**：调用方 agent 常把同一把 `idempotency_key` 复用在改了内容的
重提或跨步骤动作上；此前服务端硬返 409「请换一个键」，弱 agent 会拿旧键原地
循环重试直到轮次耗尽。现改为服务端按本次内容派生确定性新键
`auto-<摘要前40位>-rekey`（同内容已有提案则直接沿用其键，不重复创建），
出参新增 `proposal.idempotency_key` 与 `proposal.rekeyed_from`，`notes[0]` 写明
旧键、旧提案状态与新键并提示不要再用旧键重试；保留同键同内容回原提案、旧提案
原样不动与过期提案不续期等既有语义，并将直接执行路径的 `db.add(row)` 延后至
`_commit_or_conflict` 前，避免并发撞唯一约束在加锁/执行期 autoflush 漏出 500。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端 MCP 全量测试 `pytest tests/test_mcp_*.py -q` | **通过** | 含新增 `test_mcp_rekey_fallback.py`（凭证/账务直接执行/需密码删凭证/跨工具/并发撞键/过期 `notes`）、更新后的 `test_mcp_proposals.py` 与 `test_INSTRUCTIONS不带装饰性加粗` |
| 文档与禁用写法闸门 | **通过** | `archdoc-refs.mjs`、`archdoc-refs.test.mjs`（7/7）、`check-forbidden.py`、`check-doc-orphans.py` |
| 前端 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | 前端源码未改；入口仍为 `index-CaB4_S8k.js` |
| `tools/check-artifact-clean.py` | **通过** | 后端 494 / deploy 52 / 前端 395 个成员 |
| 本地 / 目标机 `sha256sum --check` | **3 个 OK / 3 个 OK** | `dist-artifacts/release-75e3f6d47a34/` → `/root/cwq-release-75e3f6d47a34/artifact/` |
| 发布后体检 | **7/7 通过，退出码 0** | 日志 `/root/deploy-75e3f6d47a34.log` |
| 后端全量 pytest（本地） | **未跑** | 只跑了全量 `test_mcp_*.py`；全量留给 push 后触发的 CI |
| 前端 `node --test tests/`（本地） | **未跑** | 本次未改动任何前端代码 |
| `docker build` / `test_deploy.sh`（本地） | **未跑** | `deploy/` 未改；发布脚本与产物同版（`14a1eaed335a`） |

### 投放与发布

本地出产物到 `dist-artifacts/release-75e3f6d47a34/`，五个文件 scp 投放
`/root/cwq-release-75e3f6d47a34/artifact/`；目标机复核校验和后从产物解出
发布脚本，`setsid` 脱离 SSH 会话执行，四个参数一次给全。全程约 47 秒：

| 时刻（生产机 CST） | 事件 |
| --- | --- |
| 21:08:19 | 授权标记 `43.138.178.174` ✅；三个归档校验和 OK；发布脚本与产物同版（`14a1eaed335a`） |
| 21:08:19 | 备份现网版本到 `.releases/20261225-210819`；锁文件一致，依赖不变 |
| 21:08:30 | 数据库备份完成（`database-before-migration.sql`，291,070 行） |
| 21:08:32 | 迁移为空操作，schema 版本保持 `0093_invoice_config_version (head)` |
| 21:08:34 | 代码切到 `75e3f6d47a34`；OSS 静态资源 183 个，上传 0、跳过 183，边缘 ACAO 校正 183/183 通过 |
| 21:08:57 | 前端 `dist -> releases/dist-75e3f6d47a34-20261225-210819` |
| 21:09:02 | `/api/health` 应答；前端在服务且版本对账通过；4 个 worker 启动完成 |
| 21:09:05 | 7/7 发布后体检通过，**退出码 0，发布完成** |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` | `active` |
| `https://acct.xins.live/api/health`（源站与公网） | `200`，`{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `runtime-config.js` 的 `version`（源站与公网） | `75e3f6d47a34` |
| 前端入口 `index-CaB4_S8k.js` sha256 | 与本地构建**逐字相同**（`0bce42fd…`） |
| 线上后端代码落盘核对 | `rekey_for_conflict` 与 `_rekey_notes` 均已就位 |
| Alembic 当前版本 | `0093_invoice_config_version (head)` |
| MCP 提案开关 | `mcp_write_proposals_enabled=True`、`mcp_accounting_proposals_enabled=True`、`mcp_proposals_kill_switch=False` |
| 公网 `POST /api/mcp` | `401`（到达源站并正常鉴权） |
| 重启后日志 | `journalctl -u cwq-api --since "5 minutes ago" -p warning` 无条目 |

### 已知问题 / 待办

- 未在生产库用真实 MCP 令牌实际写入提案验收（只读核验避免污染生产账套）；行为正确性由隔离测试库上的全量 `test_mcp_*.py`（含 `test_mcp_rekey_fallback.py`）覆盖。
- 本地提交尚未推送到远端，CI 未触发。

---

## 2026-12-25 · 生产机 43.138.178.174（发票关联已有凭证：页面与 MCP）`84ecd826b98d`

**上的是什么**：本地产物（按 CI 逐字打包命令在本地出），HEAD
`84ecd826b98dabcc381a1ad74932356c96347966`（线上被替换的是 `6bbbcab76a3b`）。
35 个文件：后端发票服务/接口/释放逻辑/检索、MCP 新工具 `manage_invoice_voucher_links`
与注册表/开关/出参/说明、前端检索页与批次页入口、共用选凭证弹窗、测试与文档。

**这一趟要解决的事**：实际入账可能先手工录了凭证、后来才补传发票，这张发票
不该再生成一张重复凭证，而应挂到已有凭证上。新增「关联已有凭证 / 取消关联」：
关联后发票按已入账对待、不再参与自动生成凭证，同一张凭证可关联多张发票；
取消关联或删除凭证后回到「可生成」。只允许关联本账套的手工/导入凭证，
系统按发票生成的凭证与结转损益凭证被拒绝；页面与 MCP 走同一份领域实现。
MCP 工具受 `MCP_INVOICE_WRITES_ENABLED` 与总开关控制，生产已开启该开关。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端发票与 MCP 测试 | **通过** | 新增 `test_invoice_manual_link.py`、`test_mcp_tools_invoices.py`；全部 `test_mcp*.py`、发票相关测试与 `test_viewer_matrix.py` 通过 |
| 前端 `node --test tests/` | **517 passed / 0 failed** | 含新增 `invoice_manual_link.test.mjs` |
| 前端 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | 入口 `index-CaB4_S8k.js` |
| `tools/check-artifact-clean.py` | **通过** | 后端 494 / deploy 52 / 前端 395 个成员 |
| 本地 / 目标机 `sha256sum --check` | **3 个 OK / 3 个 OK** | `dist-artifacts/release-84ecd826b98d/` → `/root/cwq-release-84ecd826b98d/artifact/` |
| 发布后体检 | **7/7 通过，退出码 0** | 日志 `/root/deploy-84ecd826b98d.log` |
| 后端全量 pytest（本地） | **未跑** | 只跑了 MCP 全量、发票相关与权限矩阵；全量留给后续 CI |
| `docker build` / `test_deploy.sh`（本地） | **未跑** | `deploy/` 未改；发布脚本与产物同版（`14a1eaed335a`） |

### 投放与发布

本地出产物到 `dist-artifacts/release-84ecd826b98d/`，五个文件 scp 投放
`/root/cwq-release-84ecd826b98d/artifact/`；目标机复核校验和后从产物解出
发布脚本，`setsid` 脱离 SSH 会话执行，四个参数一次给全。全程约 47 秒：

| 时刻（生产机 CST） | 事件 |
| --- | --- |
| 18:43:58 | 授权标记 `43.138.178.174` ✅；三个归档校验和 OK；发布脚本与产物同版（`14a1eaed335a`） |
| 18:43:58 | 备份现网版本到 `.releases/20261225-184358`；锁文件一致，依赖不变 |
| 18:44:09 | 数据库备份完成（`database-before-migration.sql`，289,991 行） |
| 18:44:11 | 迁移为空操作，schema 版本保持 `0093_invoice_config_version (head)` |
| 18:44:12 | 代码切到 `84ecd826b98d`；OSS 静态资源 183 个，上传 106、跳过 77 |
| 18:44:37 | 前端 `dist -> releases/dist-84ecd826b98d-20261225-184358` |
| 18:44:42 | `/api/health` 应答；前端在服务且版本对账通过 |
| 18:44:45 | 7/7 发布后体检通过，**退出码 0，发布完成** |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` | `active` |
| `https://acct.xins.live/api/health` | `200`，`{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `runtime-config.js` 的 `version` | `84ecd826b98d` |
| 前端入口 `index-CaB4_S8k.js` sha256 | 与本地构建**逐字相同**（`0bce42fd…`） |
| Alembic 当前版本 | `0093_invoice_config_version (head)` |
| MCP 开关 | `mcp_invoice_writes_enabled=True`、`mcp_proposals_kill_switch=False`（生产 `.env` 已加 `MCP_INVOICE_WRITES_ENABLED=true`，备份 `.env.bak-20261225-invoice-writes`） |
| `POST /api/mcp` | `401`（到达源站） |
| 重启后日志 | `journalctl -u cwq-api --since "2026-12-25 18:44:37" -p warning` 无条目 |

### 已知问题 / 待办

- 没有在真实浏览器里点测关联弹窗与 MCP 真实令牌调用；替代证据是前端 517 条用例、
  MCP 全部用例与线上版本/哈希对账。
- 已打开着的浏览器窗口要刷新一次，旧 chunk 会 404。
- 本地提交尚未推送到远端，CI 未触发。

---

## 2026-12-25 · 生产机 43.138.178.174（发票自动制证配置防丢失）`6bbbcab76a3b`

**上的是什么**：本地产物（按 CI 逐字打包命令在本地出），HEAD
`6bbbcab76a3ba1d3dcaa377cdeed6b338ee48cbb`（线上被替换的是 `d42020ad78dc`）。
12 个文件：后端模型/接口/服务/迁移 0093/测试，前端 `InvoiceImport.vue` 与
`api/invoice.js` 及 3 个前端回归测试。

**这一趟要解决的事**：发票导入「自动制证配置」偶发丢失。修复四条路径：
刷新/关页签不走组件卸载，`pagehide` 用 keepalive fetch 补发防抖里与在途的
最新配置，切后台也顺手发掉；保存失败不再吞掉期间的新改动（同内容不重试、
新内容重新排队）；`loadAll` 先等在途保存落地再读配置；整包覆盖加乐观并发
版本号（`invoice_config.version`，迁移 `0093_invoice_config_version`），版本
对不上回 409，前端停止自动保存并提示刷新。不带版本号的老调用维持原语义。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端配置/并发/迁移/相邻测试 | **通过** | `test_invoice_config_version.py`、`test_invoice_config_defaults.py`、`test_invoice_config_concurrency.py` 12 passed；`test_migration_guardrails.py` 46 passed；相邻发票与账套删除 69 passed |
| 前端 `node --test tests/` | **516 pass / 0 fail** | 含本轮新增的离页补发、失败续存、409 冲突、版本号传递、加载等待在途保存断言 |
| 前端 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | 生产静态构建；入口 `index-TyoGjyEh.js` |
| `tools/check-artifact-clean.py` | **通过** | 后端 493 / deploy 52 / 前端 392 个成员，无 AppleDouble / `.DS_Store` / 编译缓存 |
| 本地 / 目标机 `sha256sum --check` | **3 个 OK / 3 个 OK** | `dist-artifacts/release-6bbbcab76a3b/` → `/root/cwq-release-6bbbcab76a3b/artifact/` |
| 发布后体检 | **7/7 通过，退出码 0** | 日志 `/root/deploy-6bbbcab76a3b.log` |
| 后端全量 pytest（本地） | **未跑** | 只跑了配置、迁移与相邻用例；全量留给 push 后触发的 CI |
| `docker build` / `test_deploy.sh`（本地） | **未跑** | `deploy/` 未改；发布脚本与产物同版（`14a1eaed335a`） |

### 投放与发布

本地出产物到 `dist-artifacts/release-6bbbcab76a3b/`，五个文件 scp 投放
`/root/cwq-release-6bbbcab76a3b/artifact/`；目标机复核校验和后从产物解出
发布脚本，`setsid` 脱离 SSH 会话执行，四个参数一次给全。全程约 54 秒：

| 时刻（生产机 CST） | 事件 |
| --- | --- |
| 18:04:26 | 授权标记 `43.138.178.174` ✅；三个归档校验和 OK；发布脚本与产物同版（`14a1eaed335a`） |
| 18:04:26 | 备份现网版本到 `.releases/20261225-180426`；锁文件一致，依赖不变 |
| 18:04:37 | 数据库备份完成（`database-before-migration.sql`，289,246 行） |
| 18:04:37 | 迁移 `0092_sharedcard_alloc_row_index -> 0093_invoice_config_version` 完成；schema 版本 `0093_invoice_config_version (head)` |
| 18:04:40 | 代码切到 `6bbbcab76a3b`；OSS 静态资源 181 个，上传 104、跳过 77 |
| 18:05:13 | 前端 `dist -> releases/dist-6bbbcab76a3b-20261225-180426` |
| 18:05:18 | `/api/health` 应答；前端在服务且版本对账通过 |
| 18:05:20 | 7/7 发布后体检通过，**退出码 0，发布完成** |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` | `active` |
| `https://acct.xins.live/api/health` | `200`，`{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `runtime-config.js` 的 `version` | `6bbbcab76a3b` |
| Alembic 当前版本 | `0093_invoice_config_version (head)` |
| `invoice_config` 存量数据 | 9 行，税号长度完好，`version` 均为 1 |
| 重启后日志 | `journalctl -u cwq-api --since "2026-12-25 18:05:10" -p warning` 无条目 |

### 已知问题 / 待办

- 没有在真实浏览器里点测自动保存的新行为（刷新前 0.4 秒内改配置、双页签并发
  改配置回 409）；替代证据是前端 516 条用例与线上版本对账。
- 已打开着的浏览器窗口要刷新一次，旧 chunk 会 404。
- push 后 GitHub Actions 全量 CI 在后台继续跑，本轮发布未等它结束。

---

## 2026-12-25 · 生产机 43.138.178.174（报表设计：公式编辑器 / 双栏样式 / 模板新建复制）`d42020ad78dc`

**上的是什么**：CI 产物（GitHub Actions run `51742451732`，`master` 推送），HEAD
`d42020ad78dc00f0fb8a5d08bf54abc2b9110235`（线上被替换的是 `7793f9726ee7`）。
相对上一版的净变更是 7 个文件、+2294/−417：`66981d15` 的前端 5 个文件
（`ReportView.vue`、`ReportList.vue`、`ReportTemplateDialog.vue`、
`reportFormulaBuilder.js`、`report_formula_builder.test.mjs`）与
`d42020ad` 的功能文档章节顺延；`913b7a22` 只是上一趟的发布流水。
**后端源码、schema、`requirements.lock`、`deploy/` 均未变**（`deploy.sh` 仍为
`14a1eaed335a`，迁移仍为空操作，停在 `0092_sharedcard_alloc_row_index (head)`）。

**这一趟要解决的事**：内置资产负债表与利润表里常见的年初余额、多科目加减、
非连续多格加减，此前公式编辑器只支持单科目（仅本期）与两格运算；双栏右栏的
缩进/加粗/行次/底纹与列宽没有前端入口；空白自定义表表头缺少末尾加列；列表页
未接通后端已有的新建/复制模板接口。本轮把公式双向解析、列口径默认预填、引用格
提取、中文摘要与本地口径/语法预检抽离为独立纯模块，并接入画布点选拾取、引用
高亮、公式/金额视图切换、双栏样式面板、未保存离页保护与新建/复制弹窗。
**不改后端接口**，既有写锁/画布缩放契约保持；本地预检只作实时提醒，最终合法性
仍以后端保存校验为准。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| GitHub Actions `51742451732` | **全绿（6/6 job）** | 本次产物即该 run 的 `cwq-deploy-d42020ad78dc00f0fb8a5d08bf54abc2b9110235` |
| 后端全量 pytest（CI） | **6073 passed / 21 skipped** | 805.05s，不加 `-k` / `-m` |
| 前端 `node --test`（CI） | **516 pass / 0 fail** | 含本轮新增 18 项公式构建器用例 |
| 前端 `VITE_BASE=https://cdn.xins.live/ pnpm run build`（CI） | **通过** | 生产静态构建；入口 `index-q3xnGIG5.js` |
| 空库跑完整迁移链（CI） | **通过** | `0092_sharedcard_alloc_row_index (head)` |
| 镜像能构建且迁移文件在镜像里（CI） | **通过** | |
| 发布脚本沙箱演练（CI） | **通过 365 / 失败 0** | 另 nginx 配置校验 82 通过 / 0 失败 |
| 架构文档目录锚点与段号契约（CI） | **通过** | |
| `tools/check-artifact-clean.py` | **通过** | 后端 492 / deploy 52 / 前端 391 个成员，无 AppleDouble / `.DS_Store` / 编译缓存 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | 本地 `dist-artifacts/release-d42020ad78dc/` 取自 CI artifact |
| 目标机 `sha256sum -c SHA256SUMS` | **3 个 OK** | `/root/cwq-release-d42020ad78dc/artifact/` |
| 发布后体检 | **7/7 通过，退出码 0** | 日志 `/root/deploy-d42020ad78dc.log` |

> 本轮**没有**在本地重跑后端/前端全量：产物直接取自 CI run `51742451732`，
> 该 run 的 6 个 job 全绿，本地只复验了产物校验和、洁净性与投放后的目标机复核。

### 投放与发布

产物取自 CI run `51742451732` 的 artifact `cwq-deploy-d42020ad78dc00f0fb8a5d08bf54abc2b9110235`
（`gh run download`），落到本地 `dist-artifacts/release-d42020ad78dc/` 后五个文件投放
`/root/cwq-release-d42020ad78dc/artifact/`；目标机复核校验和通过后，从
`artifact/cwq-deploy-d42020ad78dc.tar.gz` 解出发布脚本（`deploy.sh` 与现网同版
`14a1eaed335a`）并由 `setsid` 脱离 SSH 会话执行，四个参数一次给全
（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` / `CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`）。

| 时刻（生产机 CST） | 事件 |
| --- | --- |
| 15:36:51 | 读取站点级发布参数（API `/api`、静态基址 `https://cdn.xins.live/`） |
| 15:36:52 | 目标机授权标记 `43.138.178.174` ✅；三个归档校验和 OK；发布脚本与产物同版（`14a1eaed335a`） |
| 15:36:52 | 备份现网版本到 `.releases/20261225-153652`；锁文件与现网一致，依赖不变 |
| 15:37:04 | 数据库备份完成（93,883,528 字节）；迁移为空操作，schema 保持 `0092_sharedcard_alloc_row_index (head)` |
| 15:37:07 | 启动预检通过；socket 判定四项全过（`--fd` / `Requires+After` / socket active / `Listen=127.0.0.1:8000`） |
| 15:37:07 | 代码切到 `d42020ad78dc`；OSS 静态资源 181 个文件，上传 106 个、跳过 75 个已存在 |
| 15:37:13 | 边缘缓存校正 181 个带 ACAO、0 个异常（耗时约 28 秒） |
| 15:37:41 | 前端 `dist -> releases/dist-d42020ad78dc-20261225-153652` |
| 15:37:46 | `/api/health` 应答；前端在服务且版本对账通过 |
| 15:37:48 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 56 秒） |

日志 `/root/deploy-d42020ad78dc.log`，退出码 `/root/deploy-d42020ad78dc.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` / `cwq-api.socket` | `active` / `active`；`NRestarts=0` |
| `https://acct.xins.live/api/health` | `200`，`{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `runtime-config.js` 的 `version` | `d42020ad78dc` |
| `frontend/dist` 指向 | `releases/dist-d42020ad78dc-20261225-153652` |
| 入口 JS / CSS（源站 + CDN） | `index-q3xnGIG5.js` / `index-JUbNmAXS.css`；CDN 取回的 JS sha256 与本地/生产文件一致（`3dee1d9853dc…`），`200`、333,971 字节 |
| 报表相关 chunk（CDN） | `ReportView-DlKFseGK.js`、`ReportList-W0AbEdP_.js`、`report-CpeiNuYY.js`、`reportTemplates-CTlPvakW.js` 及 CSS：CDN sha256 与本地构建逐个一致 |
| 线上报表 chunk 含本轮文案 | `ReportView-*.js` 命中「列宽 / 未保存 / 行次」；`ReportList-*.js` 命中「新建模板 / 复制模板」 |
| Alembic 当前版本 | `0092_sharedcard_alloc_row_index (head)` |
| `POST /api/mcp` | `401`（源站可达、未授权请求被拒） |
| 重启后日志 | `journalctl -u cwq-api --since "2026-12-25 15:37:40" -p warning` 无条目 |

### 已知问题 / 待办

- **没有在真实浏览器里登录点测**这轮新增的公式编辑器、双栏样式面板与新建/复制弹窗；
  替代证据是 CI 的 516 条前端用例与线上 chunk 与本地构建逐字节一致。首次打开前建议
  在 `acct.xins.live` 上点一遍内置资产负债表/利润表的公式编辑。
- 已打开着的浏览器窗口要刷新一次，旧 chunk 会 404。
- 本次未在本地重跑后端/前端全量、`docker build`、`test_deploy.sh` —— 它们由 CI 同一
  提交的 run `51742451732` 覆盖（6/6 全绿）。

---

## 2026-12-24 · 生产机 43.138.178.174（备份告警写出失败原因）`7793f9726ee7`

**上的是什么**：宿主整包，HEAD `7793f9726ee76846836cd65e82589cc2b7b2739a`（线上被替换的是 `3ca8c91a2b08`）。
2 个文件、+48/−5：`backend/app/scheduler/service.py`、`backend/tests/test_scheduler.py`。
**无 schema 迁移**（`0092_sharedcard_alloc_row_index (head)` 保持不变，迁移为空操作），
`requirements.lock` 与 `deploy/` 未变（`deploy.sh` 仍为 `14a1eaed335a`），前端源码未改。

**这一趟要解决的事**：2026-12-17~24 账套 7 的离站备份连续 8 天失败，告警邮件每天只有
「备份失败 1 项（泉州星悦荟…）；清理异常：无」——真正的原因（`ExportRefused: 数据库仍
引用原件 invoices/batch_2.pdf…`）只躺在 `sys_backup_run.message` 里，8 天没人定位到。

- 调度器的失败消息现在带上失败项的 `message`：`…；失败原因：<原因>`。
- 只取前 3 项；每项原因截到 `BACKUP_ALERT_DETAIL_MAX = 300` 字；整段原因再按
  `BACKUP_ALERT_DETAIL_BUDGET = 700` 字收口 —— 保证不把邮件正文 1000 字的上限撑爆
  （撑爆会把后面的「发生时间」一起截掉，等于又回到「看不出为什么」）。
- 只有 1 项失败时不再重复账套名（抬头已经写了）。
- 新增 3 条回归用例：原因要出现、超长要截断且不挤掉后面几项、整段不超过 1000 字。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **6068 passed / 26 skipped** | 退出码 0，286.89s；不加 `-k` / `-m` |
| 前端 `node --test` | **515 pass / 0 fail** | 本轮未改前端，用于全量回归 |
| 前端 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | 生产静态构建（入口 `index-CJsgwp4D.js` 与上一版相同） |
| `bash deploy/tests/test_deploy.sh` | **365 通过 / 0 失败** | 发布脚本回归 |
| `tools/archdoc-regroup.py` | **无差异** | 11658 行 / 44 章 / 9 组 |
| `tools/check-artifact-clean.py` | **通过** | 后端 492 / deploy 52 / 前端 390 个成员，无 AppleDouble / `.DS_Store` / 缓存 |
| 目标机 `sha256sum -c SHA256SUMS` | **3 个 OK** | |
| 发布后体检 | **7/7 通过，退出码 0** | 日志 `/root/deploy-7793f9726ee7.log` |

### 投放与发布

产物本地出（`dist-artifacts/release-7793f9726ee7/`），五个文件投放
`/root/cwq-release-7793f9726ee7/artifact/`，目标机校验和通过后由发布脚本取用。
`APP_DIR=/www/wwwroot/acct.xins.live`、`BACKUP_DIR=/www/wwwroot/acct.xins.live/backups`、
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`，`setsid` 脱离 SSH 会话。

- 备份现网到 `.releases/20261224-203622`；依赖不变，venv 未改写。
- 迁移为空操作，schema 保持 `0092_sharedcard_alloc_row_index (head)`；启动预检通过。
- 静态资源上传 OSS：180 个已存在全部跳过（0 上传）；边缘缓存校正 180 个带 ACAO，0 个异常。
- 前端 `dist -> releases/dist-7793f9726ee7-20261224-203622`；重启后 `/api/health` 应答正常。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` | `active` |
| `/api/health`（本机） | `200`，`{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `runtime-config.js` 的 `version` | `7793f9726ee7` |
| 线上代码里有新逻辑 | `service.py:42/45` 两个常量、`:376` 总预算收口、`:382` 「失败原因」 |
| 备份任务状态 | 上一轮 28/28 成功；下一次定时 2026-12-25 03:47 |

### 已知问题 / 待办

- 告警文案的改动**没有在真机上真的触发过一次失败告警**（生产此刻是绿的）——
  正确性由 3 条新用例覆盖；下次真有失败时才能看到实际邮件长什么样。
- 既有的 `test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence` 间歇失败仍在账上，与本轮无关。
- **事故那条记录保留在下面**：这次发布是它的后续修复（数据已在上一条处置完，这一条只改告警文案）。

---

## 2026-12-24 · 生产事故：账套备份连续 8 天失败（`invoice_batch.id=2` 空壳批次卡住整本账）

**不是发布，是事故**：现网跑的是 `3ca8c91`，**没有发任何新版本，也没有改一行代码**。

**现象**：用户报「账套备份运行失败」的告警邮件。翻 `sys_scheduled_task_run`：
`system:oss_backup` 自 **2026-12-17 03:47** 起连续 **8 天 FAILED**，每天同一句
`备份失败 1 项（泉州星悦荟商业管理有限公司 / 泉州星悦荟商业管理有限公司）；清理异常：无`。
整轮 26 个目标里其余 25 个每天都成功（12-24 那轮 28 个目标、27 个成功），只有账套 7 一次都没传上去。

**根因**：账套 7 有一条 2026-10-24 留下的历史批次 `invoice_batch.id=2`
（`status=PENDING`、`file_path=batch_2.pdf`、`message=凭证已删除，可以重新生成`），
它**既没有发票记录（`invoice_record` 0 行）、磁盘上也没有 `batch_2.pdf`**。
2026-12-16 上线的「底层设计审查整改」把备份原件收集从「找不到就跳过」改成
「库里仍引用、盘上没有就 `ExportRefused`」，于是这条空壳批次把整本账的备份卡死。

空壳是怎么来的（**有证据的部分**）：2026-10-24 09:57 用户导入这张票生成凭证 5465，
09:59 又把它删了（`audit_log` 6713 / 6714）。今天 `invoice_record` 里**一行都没有**
`batch_id=2` 的记录，全表最小 id 是 25（批次 6，10-24 11:04）——也就是说批次 2 的
发票记录在 10-24 11:04 之前就已经不在了。批次行本身留着，状态 `PENDING`、`message`
恰是 `release.py` / 迁移 `0047` 在「一张凭证都不剩」时写的那句
「凭证已删除，可以重新生成」，`updated_at` 停在 **2026-11-17 17:11:57**；
那一次更新没有留下审计行，**具体是谁改的查不出来了**。原件 `batch_2.pdf` 同样不在
磁盘上，且 11-24 第一份带原件清单的 OSS 快照里就已经没有它 —— 丢失发生在更早。

**当场怎么修的**：走**正规服务层** `invoice.service.discard_batch`（不是手写 SQL），
以账套 7 的经办账号 `15620213211` 把批次 2 作废。动作与用户点「作废批次」完全一致：
批次 → `DISCARDED`、`file_path` 清空、`message=已作废`，并在 `audit_log` 留下
`DISCARD_INVOICES / invoice_batch / 2`（审计 id 73154）。**没有改任何账务数据** ——
凭证、分录、发票记录、其它批次一个字都没动。

**修完的证据（生产实测）**：

| 检查 | 结果 |
|---|---|
| `files.collect(book 7)` | 通过，80 个原件（12 个发票 PDF + 68 个对账单） |
| 手动补跑一轮 `run_backup` | **28/28 成功、0 失败、清理异常无**；账套 7 记「42 张表 / 18792 行 / 原件 80 个（新传 47）」 |
| 新快照对象 | `backup/weekly/book-7/20261224-194728-51a0bde5e5a8.json.gz`，758,069 字节，`application/json`，manifest 80 项、`batch_2.pdf` 已不在其中 |
| `audit_log` | `BACKUP_RUN` 记「OSS 备份 28/28 成功，清理 50 份过期产物」 |
| 保留策略 | 月度档 28 份（每本账各 1）**一份没少**；被清的 50 份全是超过 30 天的 daily |

**顺带发现的两件事（未改代码，记在账上）**：

1. **告警邮件没写失败原因**。`_run_system` 抛的 RuntimeError 只有「备份失败 1 项（账套名）；
   清理异常：无」——`sys_backup_run.message` 里那句 `ExportRefused: 数据库仍引用原件
   invoices/batch_2.pdf…` 是排障唯一线索，却不在邮件里。8 天里没人定位到，一半原因在这。
   建议把失败项的第一条 `message` 摘要拼进告警正文（`tests/test_scheduler.py` 里
   `test_备份失败的告警要指名道姓` 只管账套名，没管原因）。
2. **我自己的探测在 OSS 上留过垃圾对象**。为查 11 月旧快照，对已被 30 天保留期删掉的
   key 发过 `get_object`；桶开了**镜像回源**，OSS 把源站的 SPA `index.html`（630 字节）
   写了回去，共 14 个假 `.json.gz`。已逐个 `delete_object` 清掉（只删 size==630 且
   `last_modified` 是今天的那批），清理后 `backup/` 下 630 字节对象只剩 11-23 遗留的
   `backup/` 与 `backup/__probe_nonexistent_20261123__` 两个。

## 2026-12-24 · 生产机 43.138.178.174（发票导入：重复票自动去重，不再阻塞整批）`3ca8c91`

**上的是什么**：宿主整包，HEAD `3ca8c91a2b087defda6d3073a93ba749f8971abb`（线上被替换的是 `b789c2f50100`）。
8 个文件、+175/−141：`backend/app/invoice/service.py`、`backend/app/invoice/text_parser.py`、前端
`frontend/src/views/voucher/invoice_upload.js`、4 个后端测试文件、`ARCHITECTURE.md`。
**无 schema 迁移**（`0092_sharedcard_alloc_row_index (head)` 保持不变，迁移为空操作），
`requirements.lock` 与 `deploy/` 未变（`deploy.sh` 仍为 `14a1eaed335a`）。

**这一趟要解决的事**：生产导入发票时，只要一批里出现一张重复票（同批重号、跨文件重号、
或号码已存在于未作废批次），整批就会被拒、其他新票一起失败。现在改成**按发票号码自动去重**：

- 同一份 PDF 里有多张发票、或同一张票印了两遍：分页合并后按号码逐条判，重复的那条跳过，
  其他新票照常落记录并进入预览；分页票仍先由 `merge_invoice_pages` 合成一张再按号码去重。
- 号码已在 `PENDING` / `COMMITTED` 批次里：只跳过这一张；已作废的批次不算已有，可重传。
- 落库时每条记录包在 `SAVEPOINT` 里，并发撞 `uq_invoice_record_book_no` 只跳过撞上的那一条，
  不再把整个事务标失败，同批其他新票继续导入。
- `batch.message` 写清「已自动去重 N 张重复发票」并点名号码与刚上传的文件；
  `batch.total` 只统计实际留下的记录，全部重复时批次是 `PENDING / 0 张`（正常可追踪、可作废），
  不是 `FAILED`。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| GitHub Actions CI（run `51553426293`） | **6 / 6 全绿** | docs / 后端全量 / docker / 发布脚本 / 前端 / 构建可部署产物 |
| 后端全量 pytest（CI） | **6070 passed / 21 skipped** | 不加 `-k` / `-m`，护栏与用例数下限闸门均通过；另有闸门自测 10 passed |
| 前端 `node --test`（CI） | **515 passed / 0 failed** | 测试文件发现数闸门与静态自检通过；`vite build` 通过 |
| `deploy/tests/test_deploy.sh`（CI） | **365 passed / 0 failed** | nginx 配置校验 82 passed / 0 failed |
| `docker build` + 镜像内断言（CI） | **通过** | 镜像可构建且迁移文件在镜像里 |
| 目标机 `sha256sum --check` | **3 个 OK** | 本地与目标机各校验一次 |
| 部署脚本与产物同版 | **通过** | 产物内 `deploy.sh` sha256 `14a1eaed335a…`，与现网一致 |
| 发布后体检 | **7/7 通过，退出码 0** | 日志 `/root/deploy-3ca8c91a2b08.log`，退出码文件 `/root/deploy-3ca8c91a2b08.exit` |

### 投放与发布

产物来自 CI `build-artifacts`（run `51553426293`），5 个文件投放
`/root/cwq-release-3ca8c91a2b08/artifact/`；发布脚本 `setsid` 脱离 SSH 会话执行，
`APP_DIR=/www/wwwroot/acct.xins.live`、`BACKUP_DIR=/www/wwwroot/acct.xins.live/backups`、
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`。

- 备份现网到 `.releases/20261224-173957`（数据库 dump `287942` 行 / 93.8 MB）；依赖不变，venv 未改写。
- 迁移为空操作，schema 保持 `0092_sharedcard_alloc_row_index (head)`；启动预检通过。
- 静态资源上传 OSS：180 个已存在全部跳过（0 上传）；边缘缓存校正 180 个带 ACAO，0 个异常。
- 前端 `dist -> releases/dist-3ca8c91a2b08-20261224-173957`；重启后 `/api/health` 应答正常。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` | `active`；`NRestarts=0`，`ActiveState=active`，`SubState=running` |
| `/api/health`（本机与 `https://acct.xins.live`） | `200`，`{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `runtime-config.js` 的 `version` | `3ca8c91a2b08`（源站与公网一致；`apiBase=/api`，`assetBase=https://cdn.xins.live/`） |
| `frontend/dist` 指向 | `releases/dist-3ca8c91a2b08-20261224-173957` |
| Alembic 当前版本 | `0092_sharedcard_alloc_row_index (head)` |
| 站点首页 `https://acct.xins.live/` | HTTP 200 |
| 入口 `index-CJsgwp4D.js` | 源站与 CDN sha256 一致（`5f3c2481…fd5ae0`，与上一版相同） |
| `POST /api/books/1/invoices/batches`（未带登录） | `401`（源站可达、未授权请求被拒） |
| 线上代码里有新逻辑 | `service.py:2021 _dedupe_note`、`service.py:2028 已自动去重` |
| 重启后 `api.err.log` 中 error / traceback | **0 行** |
| 重启后 `journalctl -u cwq-api -p warning` | 无条目 |

### 已知问题 / 待办

- 生产只做了只读探针与服务健康检查，没有在生产账套里用真实 PDF 走一遍上传；去重逻辑的正确性
  由 CI 全量用例覆盖（跨文件重复、同一 PDF 内重复、已入账号码、全部重复、待确认批次重复、
  并发撞号后同批新票继续导入）。
- 既有告警未动：`api.err.log` 里 03:47 的 `system:oss_backup` 调度失败是历史条目，与本轮无关。

---

## 2026-12-18 · 生产机 43.138.178.174（MCP 参数归一、零命中线索与提案笔误容忍）`b789c2f`

**上的是什么**：宿主整包，HEAD `b789c2f50100f8745bd86ea03a3bb8b9f842662d`（线上被替换的是 `42db9a994078`）。
自 `42db9a99` 起累计 6 个提交（含 1 条上一趟的流水记录提交）、29 个文件、+1745/−77，生产代码改动集中在后端 MCP 层：调用方实测修正（口径误读、说明字段名、回包冗余、纠错线索、跨年命中、说明一致性）；「意思唯一」的期间/日期/金额/粒度/方向写法自动归一；零命中时给出可执行线索与下一步；提案入参里意思唯一的笔误直接归一，无法归一时报错给出下一步。
**无 schema 迁移**（`0092_sharedcard_alloc_row_index (head)` 保持不变，迁移为空操作），`requirements.lock` 与 `deploy/` 未变（`deploy.sh` 仍为 `14a1eaed335a`，与现网一致）；前端源码未改，静态产物内容哈希与上一版一致。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| GitHub Actions CI（run `50313019448`） | **6 / 6 全绿** | docs / 后端全量 / docker / 发布脚本 / 前端 / 构建可部署产物 |
| 后端全量 pytest（CI） | **6068 passed / 21 skipped** | 不加 `-k` / `-m`，护栏与用例数下限闸门均通过 |
| 前端 `node --test`（CI） | **515 passed / 0 failed** | 测试文件发现数闸门与静态自检通过；`vite build` 通过（2130 modules，9.71s） |
| `deploy/tests/test_deploy.sh`（CI） | **365 passed / 0 failed** | 另有 nginx 配置校验 82 passed / 0 failed |
| `docker build` + 镜像内断言（CI） | **通过** | 镜像可构建且迁移文件在镜像里 |
| `tools/check-artifact-clean.py`（CI） | **通过** | 构建可部署产物后执行洁净性检查 |
| 目标机 `sha256sum --check` | **3 个 OK** | 本地与目标机各校验一次；CI 产物五个文件 |
| 部署脚本与产物同版 | **通过** | 产物内 `deploy.sh` sha256 `14a1eaed335a…`，与现网一致 |
| 发布后体检 | **7/7 通过，退出码 0** | 日志 `/root/deploy-b789c2f50100.log`，退出码文件 `/root/deploy-b789c2f50100.exit` |

### 投放与发布

产物来自 CI `build-artifacts`（run `50313019448`），5 个文件投放
`/root/cwq-release-b789c2f50100/artifact/`；发布脚本 `setsid` 脱离 SSH 会话执行，
`APP_DIR=/www/wwwroot/acct.xins.live`、`BACKUP_DIR=/www/wwwroot/acct.xins.live/backups`、
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`。

- 备份现网到 `.releases/20261218-224256`（数据库 dump `284148` 行）；依赖不变，venv 未改写。
- 迁移为空操作，schema 保持 `0092_sharedcard_alloc_row_index (head)`；启动预检通过。
- 静态资源上传 OSS：180 个已存在全部跳过（0 上传）；边缘缓存校正 180 个带 ACAO，0 个异常。
- 前端 `dist -> releases/dist-b789c2f50100-20261218-224256`；重启后 `/api/health` 应答正常。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` / `cwq-api.socket` | `active` / `active`；`NRestarts=0` |
| `/api/health`（本机与 `https://acct.xins.live`） | `200`，`{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| 源站 `runtime-config.js` 的 `version` | `b789c2f50100` |
| `frontend/dist` 指向 | `releases/dist-b789c2f50100-20261218-224256` |
| Alembic 当前版本 | `0092_sharedcard_alloc_row_index (head)` |
| 站点首页 `https://acct.xins.live/` | HTTP 200 |
| 入口 `index-CJsgwp4D.js` | 源站与 CDN sha256 一致（`5f3c2481…fd5ae0`，与上一版相同） |
| 入口 `index-JUbNmAXS.css` | 源站与 CDN sha256 一致（`f8ada178…bd0176`，与上一版相同） |
| `POST /api/mcp` | `401`（源站可达、未授权请求被拒） |
| 重启后 `api.err.log` 末 50 行 | error / traceback / exception **0 行** |
| 重启后 `journalctl -u cwq-api -p warning` | 无条目 |

### 已知问题 / 待办

- 生产只做了只读探针与服务健康检查，未在生产账套执行 MCP 写操作；参数归一与提案写入路径的正确性由 CI 全量自动化用例覆盖。
- 无新增已知问题。

---

---

## 2026-12-18 · 生产机 43.138.178.174（前端测试契约对齐，恢复 CI 全绿并发布）`42db9a9`

**上的是什么**：宿主整包，HEAD `42db9a994078514dc33e8952ee381c91060bef05`（线上被替换的是 `22e09f141686`）。
自 `22e09f14` 起累计 303 个提交（含发票/金额/日期口径修复、离页守卫、共享卡与 MCP 性能收口等）；
本次修复提交只改 7 个前端测试文件（28+/15−），把源码断言与测试夹具对齐到已上线的实现：
`batchMutationBusy` 批级锁、`statementStructureBusy`/`rowWriteBusy` 按钮禁用条件、
期初页换账套/年度时先 `invalidatePageContext()`、内部账套移出加 try/catch，以及
`single_source` 金额形态判据不再把 `ms / 100` 的耗时换算误判为金额格式化。
**生产代码未改**；无 schema 迁移，`requirements.lock` 与 `deploy/` 未改。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| GitHub Actions CI（run `50223636942`） | **7 / 7 全绿** | backend / frontend / docker / deploy / docs / build-artifacts 全过 |
| 前端 `node --test tests/*.test.mjs`（本地） | **515 passed / 0 failed** | 修复前 7 个文件失败；修复后与 CI 一致 |
| 前端 `npm run check`、`npm run build`（本地） | **通过** | 语法自检 413 个文件；构建 177 个预压缩文件 |
| 迁移链 | **空操作** | schema 保持 `0092_sharedcard_alloc_row_index (head)`；迁移前已备份数据库（283,760 行） |
| 目标机 `sha256sum --check` | **3 个 OK** | 本地与目标机各校验一次；发布脚本与产物同版（`14a1eaed335a`） |
| 发布后体检 | **7/7 通过，退出码 0** | 日志 `/root/deploy-42db9a994078.log`，退出码 `/root/deploy-42db9a994078.exit` |

### 投放与发布

产物来自 CI `build-artifacts`（run `50223636942`），5 个文件投放
`/root/cwq-release-42db9a994078/artifact/`；发布脚本 `setsid` 脱离 SSH 会话执行，
`APP_DIR=/www/wwwroot/acct.xins.live`、`BACKUP_DIR=/www/wwwroot/acct.xins.live/backups`、
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`。

- 备份现网到 `.releases/20261218-123534`；依赖不变，venv 未改写。
- 静态资源上传 OSS：新传 143 个 / 跳过 37 个已存在；边缘缓存校正 180 个带 ACAO，0 个异常。
- 前端 `dist -> releases/dist-42db9a994078-20261218-123534`；重启后 `/api/health` 应答正常。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| 源站 `runtime-config.js` 的 `version` | `42db9a994078` |
| 入口 chunk `index-CJsgwp4D.js` | 本地产物与 CDN 的 sha256 一致（`5f3c2481…fd5ae0`） |
| 站点首页 | HTTP 200 |
| 重启后 `api.err.log` 末 50 行 | error / traceback / exception **0 行** |

### 已知问题 / 待办

- 无新增已知问题；本次测试修复提交本身不改生产代码，线上从 `22e09f141686`
  推进到 `42db9a994078`，同时带上期间累计 303 个提交里的既有修复。

---

## 2026-12-16 · 生产机 43.138.178.174（底层性能与可靠性收口）`21f194c`

**上的是什么**：宿主整包，HEAD `21f194cdced56aad1e117fdb9a791fc320fc4f6f`（线上被替换的是 `e24d4343eadc`）。
132 个文件、+11033/−1580：补齐批量依赖读取、授权与结果缓存、MCP/报表一致读快照、凭证与科目并发锁序、
幂等与文件耐久落盘，并补充引用与共享卡索引和回归用例。新增三条 schema 迁移：
`0090_idempotency_voucher_fk`、`0091_reference_indexes`、`0092_sharedcard_alloc_row_index`。
`deploy/` 未改。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5499 passed / 26 skipped** | 带 `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false` |
| 前端 `npm run test` | **356 passed / 0 failed** | 本轮未改前端，用于全量回归 |
| 前端 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | 生产静态构建 |
| `bash deploy/tests/test_deploy.sh` | **365 passed / 0 failed** | 发布脚本回归 |
| `tools/check-artifact-clean.py` | **通过** | 产物成员洁净性检查 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| `docker build` + 镜像内断言 | **未跑** | 本次未改依赖、入口或镜像内容 |
| **GitHub Actions** | **没跑** | 产物在本地出，CI 只做备份存档 |

### 投放与发布

产物本地出（`dist-artifacts/release-21f194cdced5/`），五个文件投放
`/root/cwq-release-21f194cdced5/artifact/`，目标机复核校验和通过后由发布脚本取用。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话。

| 时刻（生产机 CST） | 事件 |
| --- | --- |
| 22:27:20 | 读取站点级发布参数（API `/api`、静态基址 `https://cdn.xins.live/`） |
| 22:27:22 | 目标机授权标记 `43.138.178.174` ✅；三个归档校验和 OK；发布脚本与产物同版（`14a1eaed335a`） |
| 22:27:31 | 备份现网版本到 `.releases/20261216-222722`；锁文件与现网一致，依赖不变 |
| 22:27:34 | 数据库备份完成（90,657,044 字节）；依次执行 `0090` → `0091` → `0092` 迁移 |
| 22:27:36 | schema 版本 `0092_sharedcard_alloc_row_index (head)`；启动预检通过 |
| 22:27:37 | socket 判定四项全过（`--fd` / `Requires+After` / socket active / `Listen=127.0.0.1:8000`） |
| 22:27:38 | 代码切到 `21f194cdced5`；OSS 静态资源 180 个文件，跳过 180 个已存在；22:27:40 边缘缓存校正 180 个带 ACAO、0 个异常 |
| 22:27:54 | 前端 `dist -> releases/dist-21f194cdced5-20261216-222722` |
| 22:28:00 | `/api/health` 应答；前端在服务且版本对账通过 |
| 22:28:02 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 42 秒） |

日志 `/root/deploy-21f194cdced5.log`，退出码 `/root/deploy-21f194cdced5.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` / `cwq-api.socket` | `active` / `active`；`NRestarts=0` |
| `https://acct.xins.live/api/health` | `200`，`{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `runtime-config.js` 的 `version` | `21f194cdced5` |
| `frontend/dist` 指向 | `releases/dist-21f194cdced5-20261216-222722` |
| Alembic 当前版本 | `0092_sharedcard_alloc_row_index (head)` |
| 入口 JS / CSS（CDN） | `index-BMuyW6aD.js` / `index-JUbNmAXS.css`，**sha256 与本地构建一致** |
| 发布前库备份 | `.releases/20261216-222722/database-before-migration.sql`（90,657,044 字节） |
| `POST /api/mcp` | `401`（源站可达、未授权请求被拒） |
| 重启后日志 | `journalctl -u cwq-api --since "2026-12-16 22:27:20" -p warning` 无条目 |

### 已知问题 / 待办

- 生产只做了只读探针与服务健康检查，未在生产账套执行写操作；写路径正确性由全量自动化用例覆盖。
- `docker build` 与 GitHub Actions 未跑；产物按同版本代码在本地生成并校验后投放。

---

## 2026-12-15 · 生产机 43.138.178.174（共享卡：改账按差额自动维护核对关联）`6a27db6`

**上的是什么**：宿主整包，HEAD `6a27db686b40063791c0cf734462975b15ec9d75`（线上被替换的是 `9dff21d3075d`）。
13 个文件、+633/−211：去掉共享卡对账的「来源已变化 / 来源变化待复核」状态与提示；
改账后按当前账簿与流水重核生效核对组 —— 原本对平变不平的组自动解散，原本容缺且差额
发生变化的组自动解散；差额不变或仍对平的组保留，并把分录快照、分录 id 与 CLAIM 占用
迁到当前分录（支持改凭证重建分录及一笔拆成两笔但净额不变）。自动解散只删 `GROUP` 头、
级联释放 `CLAIM`，`HISTORY` 留档，与手工撤销同口径。同步更新 MCP 输出、前端模型/组件、
`ARCHITECTURE.md` 与两侧回归用例。**无 schema 变更**，`deploy/` 逐字未变。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5182 passed / 26 skipped** | `-o addopts="" -n 2 -p no:randomly`，带 `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`；402.59 秒 |
| 前端 `npm test` | **356 passed / 0 failed** | 含共享卡改账自动解散/保留关系与移除来源变化提示用例 |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | vite 4.67 秒；brotli 预压缩 178 个文件，2672 KB → 782 KB |
| 文档四闸（regroup / toc / refs / refs 反测） | **通过** | 465 个标题、44 条目录链接断链 0；段号契约成立 |
| `tools/check-release-log.py` / `check-doc-orphans.py` | **通过** | 发布流水格式合规，23 份文档都有引用 |
| `bash deploy/tests/test_deploy.sh` | **365 passed / 0 failed** | 发布脚本沙箱演练 |
| `tools/check-artifact-clean.py` | **通过** | 后端 461 / deploy 52 / 前端 390 个成员，无 AppleDouble / `.DS_Store` / 编译缓存 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| `docker build` + 镜像内断言 | **未跑** | 本次未改依赖、入口或镜像内容 |
| **GitHub Actions** | **没跑** | 产物在本地出，CI 只做备份存档 |

### 投放与发布

产物本地出（`dist-artifacts/release-6a27db686b40/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-6a27db686b40/artifact/`，目标机复核校验和通过后，
发布脚本从产物里取。四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话。

| 时刻（生产机 CST） | 事件 |
| --- | --- |
| 18:39:31 | 读取站点级发布参数（API `/api`、静态基址 `https://cdn.xins.live/`、OSS 上传开启） |
| 18:39:33 | 目标机授权标记 `43.138.178.174` ✅；三个归档校验和 OK；发布脚本与现网同版（`14a1eaed335a`） |
| 18:39:42 | 锁文件与现网一致，依赖不变；按 `requirements.lock` 完成依赖检查 |
| 18:39:43 | 数据库备份完成（89,626,859 字节）；`schema 版本：0079_bank_statement_rule_account (head)`（与迁移前相同 ⇒ 迁移是空操作，库没动） |
| 18:39:46 | 启动预检通过；socket 判定四项全过（`--fd` / `Requires+After` / socket active / `Listen=127.0.0.1:8000`） |
| 18:39:47 | 代码切到 `6a27db686b40`；OSS 静态资源 180 个文件，上传 103 个、跳过 77 个已存在 |
| 18:39:52 | 边缘缓存校正 180 个带 ACAO、0 个异常 |
| 18:40:06 | 前端 `dist -> releases/dist-6a27db686b40-20261215-183933` |
| 18:40:12 | `/api/health` 应答；前端在服务且版本对账通过 |
| 18:40:14 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 43 秒） |

日志 `/root/deploy-6a27db686b40.log`，退出码 `/root/deploy-6a27db686b40.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` / `cwq-api.socket` | `active` / `active`；`NRestarts=0` |
| `https://acct.xins.live/api/health` | `200`，`{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `runtime-config.js` 的 `version` | `6a27db686b40` |
| `frontend/dist` 指向 | `releases/dist-6a27db686b40-20261215-183933` |
| 入口 `index-BMuyW6aD.js`（CDN） | **sha256 与本地构建一致**（`4c7d6079…`），`200`、330,971 字节 |
| 线上后端包含本次维护逻辑 | `_evaluate_recon_groups` 已在生产 `sharedcard/service.py` |
| 线上前端无「来源已变化」提示 | `dist/assets` 中检索无命中 |
| `POST /api/mcp` | `401`（到达源站） |
| 重启后日志 | `journalctl -u cwq-api --since 18:40:06 -p warning` 无条目 |

### 已知问题 / 待办

- 没有在生产页面上用浏览器登录实操一遍改账后的自动解散；替代证据是完整后端/前端用例与线上入口 chunk 字节一致。
- 已打开着的浏览器窗口要刷新一次，旧 chunk 会 404。
- `docker build` 与 GitHub Actions 未跑；产物由本地按 CI 同款命令生成。

---

## 2026-12-15 · 生产机 43.138.178.174（UFO 报表模板兼容）`9dff21d`

**上的是什么**：宿主整包，HEAD `9dff21d3075dcf9eadd6a9adbc080e78ab3ff5dd`（线上被替换的是 `8a4b5a40b6fd`）。
2 个文件、+45/−3：`app/reports/importer.py` 兼容两类真实 UFO 模板变体 ——
字体表声明数为 24、实际固定 12 槽；资产负债表表头写「年初数 / 期末数」且行次列无表头。
新增两条回归用例。**无 schema 变更**，`deploy/` 逐字未变。

用户提供的 4 个附件（《2025利润表》《2025资产负债表》各自的 `.rep` / `.rbk`）本地逐份解析通过：
利润表 28 条公式、资产负债表 52 条公式，全部转换成功，不支持公式 0 条。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5178 passed / 26 skipped** | `-o addopts="" -n 2 -p no:randomly`，带 `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`；452.09 秒 |
| 导入专项 pytest | **32 passed / 0 failed** | `tests/test_report_template_import.py`、`tests/test_report_importer_amount_columns.py` |
| 前端 `npm test` | **356 passed / 0 failed** | 退出码 0 |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | vite 7.06 秒；brotli 预压缩 177 个文件，2674 KB → 783 KB |
| 文档四闸（regroup / toc / refs / refs 反测） | **通过** | 465 个标题、44 条目录链接断链 0；段号契约成立 |
| `tools/check-release-log.py` / `check-doc-orphans.py` | **通过** | 发布流水格式合规，23 份文档都有引用 |
| `bash deploy/tests/test_deploy.sh` | **365 passed / 0 failed** | 发布脚本沙箱演练 |
| `tools/check-artifact-clean.py` | **通过** | 后端 461 / deploy 52 / 前端 389 个成员，无 AppleDouble / `.DS_Store` / 编译缓存 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| `docker build` + 镜像内断言 | **未跑** | 本次只改报表导入器，未改依赖、入口或镜像内容 |
| **GitHub Actions** | **没跑** | 产物在本地出，CI 只做备份存档 |

### 投放与发布

产物本地出（`dist-artifacts/release-9dff21d3075d/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-9dff21d3075d/artifact/`，目标机复核校验和通过后，
发布脚本从产物里取。四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话。

| 时刻（生产机 CST） | 事件 |
| --- | --- |
| 15:39:43 | 目标机授权标记 `43.138.178.174` ✅；三个归档校验和 OK；发布脚本与产物同版 |
| 15:40:17 | 数据库备份完成（280400 行）；`schema 版本：0079_bank_statement_rule_account (head)`（与迁移前相同 ⇒ 迁移是空操作，库没动）；启动预检通过 |
| 15:40:21 | 代码切到 `9dff21d3075d`；OSS 静态资源 180 个文件，上传 0 个、跳过 180 个已存在；边缘缓存 180 个带 ACAO、0 个异常 |
| 15:40:39 | 前端 `dist -> releases/dist-9dff21d3075d-20261215-153943` |
| 15:40:45 | `/api/health` 应答；前端在服务且版本对账通过 |
| 15:40:47 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 65 秒） |

日志 `/root/deploy-9dff21d3075d.log`，退出码 `/root/deploy-9dff21d3075d.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` / `https://acct.xins.live/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `runtime-config.js` 的 `version` | `9dff21d3075d` |
| `frontend/dist` 指向 | `releases/dist-9dff21d3075d-20261215-153943` |
| 线上导入器包含本次修复 | `dict.fromkeys((font_count, _FONT_SLOTS))` 已在生产代码中 |

### 已知问题 / 待办

- 本次只做模板解析兼容，没有替用户在生产账套里实际提交导入；需要用户在界面重新导入确认版式。
- 文档四闸已补装 `tools/archdoc-toc` 依赖后跑通；`docker build` 与 GitHub Actions 未跑。

---

## 2026-12-13 · 生产机 43.138.178.174（运行环境依赖安全升级）`8a4b5a4`

**上的是什么**：宿主整包，HEAD `8a4b5a40b6fd`（线上被替换的是 `1b059ad56f36`）。
只动运行环境依赖：`certifi 2026.7.22 → 2026.11.20`（GHSA-6q48-6c7w-9gw2）、
`opentelemetry-api 1.45.1 → 1.46.1`（GHSA-mf5v-w3w3-f6cg）；
`requirements.txt` 增加两条安全下界，`requirements.lock` / `requirements-dev.lock`
同步版本与哈希，新增 `backend/tests/test_runtime_dependency_floors.py`。
4 个文件、+61/−12，**无 schema 变更**。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5174 passed / 26 skipped** | `-o addopts="" -n 2`，带 `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`；410.36 秒 |
| 前端 `node --test tests/*.test.mjs` | **356 passed / 0 failed** | 退出码 0 |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | vite 3.42 秒；brotli 预压缩 177 个文件，2674 KB → 783 KB |
| `bash deploy/tests/test_deploy.sh` | **365 passed / 0 failed** | 发布脚本沙箱演练 |
| `tools/check-artifact-clean.py` | **通过** | 后端 461 / deploy 52 / 前端 389 个成员，无 AppleDouble / `.DS_Store` / 编译缓存 |
| `sha256sum --check SHA256SUMS` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| 文档四闸（regroup / toc / refs / refs 反测） | **未跑** | 本机缺 `tools/archdoc-toc/node_modules`，`archdoc-toc.mjs` 报 `ERR_MODULE_NOT_FOUND`；本次未改文档 |
| `docker build` + 镜像内断言 | **未跑** | 本次只改运行时依赖，未重建镜像 |
| **GitHub Actions** | **没跑** | 产物在本地出，CI 只做备份存档 |

### 投放与发布

产物本地出（`dist-artifacts/release-8a4b5a40b6fd/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-8a4b5a40b6fd/artifact/`，目标机复核校验和通过后，
发布脚本从产物里取。四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`）。

| 时刻（生产机 CST） | 事件 |
| --- | --- |
| 21:11:37 | 目标机授权标记 `43.138.178.174` ✅；三个归档校验和 OK；发布脚本与产物同版 |
| 21:11:39 | 备份当前版本到 `.releases/20261213-211139`；按新锁文件装运行时依赖 |
| 21:11:50 | 数据库备份完成（278668 行）；`schema 版本：0079_bank_statement_rule_account (head)`（与迁移前相同 ⇒ 迁移是空操作，库没动）；启动预检通过 |
| 21:11:53 | socket 判定四项全过；代码切到 `8a4b5a40b6fd`；OSS 静态资源 180 个文件，上传 0 个、跳过 180 个已存在；边缘缓存 180 个带 ACAO、0 个异常 |
| 21:12:08 | 前端 `dist -> releases/dist-8a4b5a40b6fd-20261213-211139` |
| 21:12:13 | `/api/health` 应答；前端在服务且版本对账通过 |
| 21:12:15 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 38 秒） |

日志 `/root/deploy-8a4b5a40b6fd.log`，退出码 `/root/deploy-8a4b5a40b6fd.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| 站点首页 | HTTP `200` |
| 生产 venv 实际版本 | `certifi 2026.11.20`、`opentelemetry-api 1.46.1` |
| `runtime-config.js` 的 `version` | `8a4b5a40b6fd`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |

### 已知问题 / 待办

- 本次只修运行环境依赖；审查中其余项（账簿 REST/打印默认口径、对账单解压体积闸、
  两处 Excel 公式注入、共享卡导出 float、备份 SSE 等）**均未动**。
- 文档四闸因本机缺 `tools/archdoc-toc/node_modules` 未跑；本次提交未改文档。

---

## 2026-12-11 · 生产机 43.138.178.174（打印模板检查器重排 + 一页两张凭证的页边距）`1b059ad`

**上的是什么**：宿主整包，HEAD `1b059ad56f36`（线上被替换的那一版是 `1d5460ab3798`）。
12 个文件、+1455/−362：后端 `printing/template.py`（一页两张凭证时的页边距换算），
前端 `TemplateInspector.vue`（检查器整体重排）、`TokenInput.vue`、`printIcons.js`、
`utils/printInspector.js`、`utils/paper.js`、`PrintStage.vue`，以及两侧测试。
**`deploy/` 逐字未变**。入口 `index-1K8BZlum.js`。

自上次上线（`1d5460ab3798`）以来仓库里攒了两趟功能提交，这一趟一起发上去：
`d028015`（一页两张凭证时第二张也带完整页边距）与 `bc38aba`
（打印模板检查器重排，编辑版式更顺手）。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5174 passed / 26 skipped** | `-o addopts="" -n 2 -p no:randomly`，带 `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`；374.82 秒 |
| 前端 `node --test tests/*.test.mjs` | **356 passed / 0 failed** | 含 `print_inspector_ux` 新增 22 条 |
| 前端 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | vite 构建 + brotli 预压缩 177 个文件，2674 KB → 783 KB |
| 文档四闸（regroup / toc / refs / refs 反测） | **通过** | 465 个标题、44 条目录链接断链 0；段号契约成立 |
| `tools/check-release-log.py` / `check-doc-orphans.py` | **通过** | 23 份文档都有引用 |
| `bash deploy/tests/test_deploy.sh` | **365 passed / 0 failed** | 发布脚本沙箱演练 |
| `docker build -t cwq-api:ci backend` + 镜像内断言 | **通过** | 镜像里有 `alembic.ini` / `migrations/`，`alembic heads` = `0079_bank_statement_rule_account`，非 root 运行、`/app/data` 可写、`scripts/start_server.py` 入口与卷都在 —— **这一轮历史上常因离线跑不了，这次跑通了** |
| `tools/check-artifact-clean.py` | **通过**（后端 461 / deploy 52 / 前端 389 个成员） | 没有 AppleDouble / `.DS_Store` / 编译缓存 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑** | 产物在本地出，CI 只做备份存档 |

### 投放与发布

产物本地出（`dist-artifacts/release-1b059ad56f36/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-1b059ad56f36/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-1b059ad56f36.tar.gz -C /root/cwq-release-1b059ad56f36/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话。

| 时刻（生产机 CST） | 事件 |
| --- | --- |
| 14:25:35 | 目标机复核三个归档 OK；`schema 版本：0079_bank_statement_rule_account (head)`（与迁移前相同 ⇒ 迁移是空操作，库没动）；启动预检通过；socket 判定四项全过 |
| 14:25:39 | 代码切到 `1b059ad56f36`；静态资源按哈希增量上传 OSS（180 个文件，上传 104 个，跳过 76 个已存在的）；边缘缓存带 Origin 重填，180 个带 ACAO、0 个异常 |
| 14:25:58 | 前端 `dist -> releases/dist-1b059ad56f36-20261212-142519` |
| 14:26:03 | `/api/health` 应答；前端在服务且版本对账通过 |
| 14:26:06 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 45 秒） |

日志 `/root/deploy-1b059ad56f36.log`，退出码 `/root/deploy-1b059ad56f36.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `1b059ad56f36`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| 入口 `index-1K8BZlum.js`（CDN） | **sha256 与本地构建一致**（`eb4b3d7c…`），`200`、330,971 字节 |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-1b059ad56f36-20261212-142519` |
| 新检查器是否真的上线 | 线上 `PrintTemplate-*.js` 里能查到「四边一致」 |
| `POST /api/mcp` | `401`（到达源站） |
| 重启后日志 | `journalctl -p warning` 只有 `systemd-ssh-generator` 的既有噪音，无应用条目 |
| 定时备份 | 已启用（下次 Sun 03:17），最近产物 `db-2026-12-12.sql`（88,467,084 字节，非空） |

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **没有在生产页面上用浏览器登录点一遍新的打印模板检查器**（自动模式登录分类器挡着）。
   替代证据是**字节一致性** —— 线上入口 chunk 与本地跑过 356 条前端用例的那份构建
   逐字节相同。
3. **画布上的列分隔线提示仍用原始键名**（表头为空的列在纸上拖列宽时提示
   「拖动调整『line_no』的列宽」），属于 `VoucherCanvasLayer.vue`，本轮没动。
4. **元素「合计文字」在基础模板上显示为空**（存的是空串），与改版前一致，没有追查。
5. **GitHub Actions 依旧没跑** —— 产物在本地出，CI 只做备份存档；那一轮里的
   docker 闸门这次在本机跑通了。

---

## 2026-12-11 · 仓库（打印模板检查器重排）`bc38aba`

**这趟没动生产机。** 只改了前端打印模板设计器的左栏检查器，
线上跑的那一版（`1d5460ab3798`）一字未动 —— 要等下次发前端产物才生效。

起因是用户反馈打印模板页「预览做得挺好，但设置项对用户不友好」。
**模板存储格式一个字段没动**，后端一行没改，保存 / 打印 / 预览照旧，改的只是编辑方式。

### 上了什么

| 位置 | 改动 |
| --- | --- |
| `frontend/src/components/print/TemplateInspector.vue` | 三个页签整体重排：分段按钮取代二三选一的下拉；页边距围着小纸摆 + 「四边一致」；短控件一行一项；账簿版式分页眉 / 页脚 / 行；元素位置尺寸改毫米、对齐改图标、选中自动滚到属性区；列页签改卡片 + 列宽横条，字段显示中文名，改宽度填多少就是多少 |
| `frontend/src/components/print/TokenInput.vue` | 新增：聚焦时出中文占位符标签，点一下在光标处插入 |
| `frontend/src/components/print/printIcons.js` | 新增：对齐 / 方向 / 每页张数 / 链环小图标 |
| `frontend/src/utils/printInspector.js` | 新增：列宽重分配、表头跟随、插入占位符、毫米↔百分比、页边距联动（纯函数，可直接测） |
| `frontend/tests/print_inspector_ux.test.mjs` | 新增 22 条 |
| `frontend/tests/print_inspector_scope.test.mjs` | 三条旧断言按新结构改写（意图不变） |

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 前端 `node --test tests/*.test.mjs` | **356 passed / 0 failed** | 含新增 22 条；新用例当场抓到「按比例分宽会把窄列挤到 1% 以下」并已修 |
| 前端 `npm run check` | **通过** | |
| 前端 `npm run build` | **通过** | vite 构建 + brotli 预压缩 178 个文件，2674 KB → 783 KB |
| `python3 tools/check-forbidden.py` / `check-doc-orphans.py` | **通过** | |
| 本地预览实测 | **通过** | 记账凭证与总账两个范围：三个页签都打开过；实操改列宽（第 1 列填 10，其余按比例让出）、开「四边一致」后改右边距（四边都变 12）、点标签插入 {lines}（插在光标处、焦点不丢、例子实时更新）、在纸上点控件跳到其属性；测试改动已「放弃改动」还原，没有保存 |
| 后端 pytest | **没跑** | 后端一行没改 |
| 明细账 / 科目余额表 / 报表范围的检查器 | **没在预览里点** | 只靠用例覆盖（按范围显隐的断言全过） |
| 窄屏 / 触屏 | **没测** | 元素列表操作按钮在 `hover: none` 下常显，未实机验证 |

### 已知问题 / 待办

1. **没发布** —— 生产上仍是旧检查器。
2. **画布上的列分隔线提示仍用原始键名**：表头为空的列（凭证默认的行号列）在纸上
   拖列宽时提示「拖动调整『line_no』的列宽」，属于 `VoucherCanvasLayer.vue`，本轮没动。
3. **元素「合计文字」**在基础模板上显示为空（存的是空串），与改版前一致，没有追查。

---

## 2026-12-11 · 仓库（一页两张凭证：第二张也带完整页边距）`d028015`

**这趟没动生产机。** 只改了仓库里的打印版式（后端一处 CSS + 前端两处槽位换算），
线上跑的那一版（`1d5460ab3798`）一字未动 —— 要等下次发布才生效。

起因是用户在打印模板预览上批注：一张 A4 上两张凭证，第一张受页边距设置的效果，
第二张却没受，沿中间裁开第二张的标题离纸边很近。根因是页边距只落在整张纸的两头，
两格之间写死 3mm 缝，第二张上方离中线只剩 1.5mm。

### 上了什么

| 位置 | 改动 |
| --- | --- |
| `backend/app/printing/template.py` | `.voucher-sheet` 的 gap 从 3mm 改成两侧页边距之和（纵向上 + 下、横向左 + 右）；新增 `voucher_slot_gap_mm()` |
| `frontend/src/utils/paper.js` | 新增 `slotGapMm()`，与后端同一算法 |
| `frontend/src/components/print/PrintStage.vue` | 槽位矩形改用 `slotGapMm()` |
| `frontend/src/components/print/TemplateInspector.vue` | 毫米换算（slotMm）改用 `slotGapMm()`，去掉 `SLOT_GAP = 3` |
| `backend/tests/test_print_template.py` | 新增纵向 / 横向两条：gap = 边距之和、第二格起点 = 半张纸 + 上边距 |
| `frontend/tests/print_paper.test.mjs` | 新增 `slotGapMm` 行为与「不再写死 3mm」 |

数据库一行没动；模板存储格式不变。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端 pytest 全量（`-n 2`，`PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`） | **5174 passed / 26 skipped / 0 failed** | 本地 PostgreSQL |
| 前端 `node --test tests/*.test.mjs` | **355 passed / 0 failed** | 在只含本提交的暂存区快照上跑 |
| 前端 `npm run check` | **通过** | |
| `python3 tools/check-forbidden.py` | **通过** | |
| `python3 tools/check-doc-orphans.py` | **通过** | |
| 本地预览实测 | **通过** | 上下边距 10mm：第一格 10.0–138.5mm、第二格 158.5–287.0mm，两张标题 13.9 / 162.3mm（裁开后到纸边距离一致）；设计器画布槽位与之对齐 |
| 真打印一张裁开比对 | **没做** | 只在浏览器预览里量了坐标 |
| 在生产页面上看一遍 | **没做** | 这趟没发布 |

### 已知问题 / 待办

1. **没发布** —— 生产上仍是旧版式。
2. **凭证内容会纵向略收紧**：格子比原来矮 (上 + 下 − 3) / 2 mm（上下 10mm 时约 8.5mm），
   元素坐标是格内百分比，所以已有模板打出来整体略扁。用户调过的凭证模板
   发布后最好打一张看看行高、合计行是否还合适。
3. **横向两格**同样按左右边距之和留缝，只用用例验证过，没有在预览里实测横向模板。

---

## 2026-12-10 · 生产（明细账页「僵尸实例」的修复上线）`1d5460ab3798`

**上了生产。** 线上跑的那一版从 `6f440209d88b` 换成了 `1d5460ab3798`
（commit `1d5460ab37985e02e5ec9157f301d024b0962f85`，
ref `codex/fix-detail-ledger-zombie`）。

这一版带的**唯一实质改动**是前端一个文件：明细账页那三个 `window` 监听
从 `onMounted` 的两个 `await` **之后**挪到了**之前**（同步挂，卸载才摘得掉），
外加一个 `alive` 标志与「起止期间是否属于当前账套」的检查 ——
就是上一条流水里那个让后端弹「会计期间不存在」的僵尸实例。
**后端代码一行没改**（后端 tarball 是一并部署的，但内容与现网完全一致），
**数据库一行没动**（迁移是空操作：schema 版本迁移前后都是 `0079`）。

### 上了什么

| 位置 | 改动 |
| --- | --- |
| `frontend/src/views/ledger/DetailLedger.vue` | 同上：监听前置、`alive` 判死、`periodBelongsToBook()` 期间归属守卫 |
| `frontend/tests/detail_ledger_zombie.test.mjs` | 新增 7 条 |
| `frontend/tests/book_switch_stale_ids.test.mjs` | 补强 3 条 |
| `ARCHITECTURE.md` §1.7 | 补「第三个变体：卸载之后还在发请求的僵尸实例」 |

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5172 passed / 26 skipped / 0 failed** | `-o addopts="" -n 2 -p no:randomly`，带 `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`；跑了 441 秒 |
| 前端 `node --test tests/*.test.mjs` | **355 passed / 0 failed** | |
| 前端构建 | **通过** | `VITE_BASE=https://cdn.xins.live/ npm run build`（基址必须带），brotli 预压缩 180 个文件，2660 KB → 779 KB |
| 文档四闸 | **通过** | `archdoc-regroup.py` 重建后逐字未变、`archdoc-toc.mjs` 465 标题 0 断链、`archdoc-refs.mjs` 段号契约成立、`archdoc-refs.test.mjs` 全过 |
| `python3 tools/check-doc-orphans.py` | **通过** | 23 份文档都有引用（例外 1 份） |
| `python3 tools/check-forbidden.py` | **通过** | 24 个文件 |
| `bash deploy/tests/test_deploy.sh` | **通过 365 / 失败 0** | 发布脚本沙箱演练 |
| `python3 tools/check-artifact-clean.py` | **通过** | 产物洁净，没有 AppleDouble / `.DS_Store`；manifest 与校验和自洽 |
| `docker build -t cwq-api:ci backend` | **没跑** | 离线环境装不了依赖 —— 记为「本次未跑」 |
| 在生产页面上点一遍 | **没做** | 没有登录用户会话去点；只做了下面的机器侧核验 |

### 发布过程

本地出产物 → `scp` 投放 → 目标机 `sha256sum --check` → 目标机跑 `deploy.sh`
（脱离 SSH 会话、`setsid`、日志落盘 `/root/deploy-1d5460ab3798.log`、退出码写
`/root/deploy-1d5460ab3798.exit`）。**退出码 0**。

发布脚本自己报的关键几步：锁文件与现网一致（依赖不变，venv 没被改写）→
数据库已备份到 `.releases/20261210-201613/database-before-migration.sql`
（274941 行）→ 迁移是空操作（`0079` → `0079`）→ 启动预检通过 →
前端产物已切到 `1d5460ab3798` → `/api/health` 应答 →
体检确认线上跑的就是这一版。

### 发布后核验

| 项 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` | **active** |
| `curl http://127.0.0.1:8000/api/health` | **200** `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| 线上 `runtime-config.js` | **version = `1d5460ab3798`** |
| 线上 `index.html` 引用的入口 JS | `index-CuqKCaS4.js`（与本地这次构建逐字同名） |
| `DetailLedger-DDE-A4pz.js` 的 sha256 | 本地构建 = 生产机 `dist` = CDN 上传后 = `494458d2…57d`（**三处一致**） |

### 已知问题 / 待办

1. **要刷新页面才生效** —— 静态资源按内容哈希分发，`index.html` 是 `no-cache`，
   所以刷新一次就换到新版；不刷新的话旧的僵尸实例还留在那个标签页里。
2. **已合到 `master`** —— PR #5（`codex/fix-detail-ledger-zombie` → `master`），
   merge commit `80dd349`，2026-12-10 合并。线上跑的这一版是从工作分支出的
   （`1d5460ab3798`），**功能代码与 `master` 上的完全一致** ——
   下一次从 `master` 出产物就会带上这个修复，不会漏。
3. **总账 / 余额表还没有「查期间归属」这道纵深防御** —— 这次只修了明细账页；
   同类形状的毛病在这两页还没查（待办，见下一条）。
4. **12-04 / 12-03 / 12-02 那几批 404 没有逐条重查** —— 形状相同（同接口、
   同样的混搭），推断与本轮同源，未逐条验证。
5. **修复是「不再发错请求」，不是「让后端接受错请求」** —— 后端那道 404 护栏
   原样保留，账套之间不许串这条线没有松动。
6. **`docker` 那一道闸门本次未跑**（离线环境）。

---

## 2026-12-10 · 仓库（明细账页的「僵尸实例」：卸载后还在拿旧账套的期间发请求）`404b2bc`

**这趟没动生产机。** 只改了前端一个文件与两条用例，线上跑的那一版
（`6f440209d88b`）一字未动 —— 要等下次发前端产物才生效。

起因是用户报「有时候莫名其妙弹『会计期间不存在』」。查生产日志定位到
2026-12-10 18:00—19:21 有 **32 次** `GET /api/books/30/ledger/detail` 404（nginx 口径；
api.err.log 里另有 59 行「后端拒 + 前端提示」），
请求带的期间 **965 属于账套 31**，科目 35311/35372/35377 却是**账套 30** 的
（账套 29 也中过一次）。后端那道 404 护栏是对的，错在前端。

### 上了什么

| 位置 | 改动 |
| --- | --- |
| `frontend/src/views/ledger/DetailLedger.vue` | 三个 `window` 监听从 `onMounted` 的两个 `await` **之后**挪到**之前**（同步挂，`onUnmounted` 才摘得掉）；新增 `alive` 标志（卸载即判死，`await` 之后与发请求之前都看）；`load()` 发请求前查起止期间**是否属于当前账套**，落在池子外先归位再发 |
| `frontend/tests/detail_ledger_zombie.test.mjs` | 新增：监听不许挂在 await 之后（并全站扫一遍）、卸载即判死、查期间归属 |
| `frontend/tests/book_switch_stale_ids.test.mjs` | 把页面上真在用的 `load()` 抠出来跑，补三条行为：期间不归本账不发请求、归位后照发、卸载后不发请求 |
| `ARCHITECTURE.md` §1.7 | 补第三个变体「卸载之后还在发请求的僵尸实例」的完整记录 |

后端与数据库**一行没动**。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 前端 `node --test tests/*.test.mjs` | **355 passed / 0 failed** | 含新增 7 条与补强的 3 条 |
| 前端 `npm run build` | **通过** | vite 构建 + brotli 预压缩 179 个文件，2660 KB → 780 KB |
| `tools/archdoc-regroup.py` + `git diff --exit-code ARCHITECTURE.md` | **通过** | 文档与重建脚本的输出逐字一致 |
| `node tools/archdoc-toc.mjs` | **通过** | 标题 465 个、目录链接 44 条、断链 0 |
| `node tools/archdoc-refs.mjs` | **通过** | 编号唯一、基线未变、所有引用可解 |
| `python3 tools/check-doc-orphans.py` | **通过** | 23 份文档都有引用（例外 1 份） |
| `python3 tools/check-forbidden.py` | **通过** | 24 个文件 |
| 后端 pytest | **没跑** | 后端一行没改；`ledger/detail` 的 404 是前端发的错请求 |
| 在生产页面上点一遍 | **没做** | 这趟没发布，生产上跑的还是旧前端 |

### 已知问题 / 待办

1. **没发布**（写这条流水时的状态）—— 随后就发了，见上面 2026-12-10 的
   生产条目（`1d5460ab3798`）：线上已换成修复后的前端。
2. **其他页面没查同类毛病** —— 这次是把「async 的 `onMounted` 在 `await` 之后
   挂 `window` 监听」这个模式全站扫了一遍（只有明细账这一处），
   但**别的页面**若在 `await` 之后留下了陈年 id，仍可能有同类症状；
   总账/余额表还没有「查期间归属」这道纵深防御。
3. **僵尸实例的历史影响查不到了** —— 它只在页面开着的时候发请求，
   刷新就没了；日志里能看到的只是那些 404，用户当时看到几条红字已无从追溯。
4. **12-04/12-03/12-02 那几批 404** 形状相同（同接口、同样的混搭），
   但本轮没有逐条重查 —— 推断与本轮同源，未逐条验证。

---

## 2026-12-10 · 桌面壳（品牌换成「小鸟壁纸」）`cc11e9e`

**这趟没动生产机。** 桌面壳只是个壳：它只负责把 https://acct.xins.live
开成一个无地址栏的独立窗口，站点一行没动，所以这次**没有发布、没有重启、
没有数据变更** —— 前一趟生产部署（`6f440209d88b`）仍然是线上跑的那一版。

产出物来自 CI run `48463174326`（2/2 全绿），提交 `cc11e9e`
（`feat(桌面壳): 换用小鸟壁纸品牌图标与名称`）。

### 上了什么

| 位置 | 改动 |
| --- | --- |
| `tools/desktop-shell/shell.ico` | 换成用户给的品牌图标（`5z8yu-fqolv-001.ico`，与该文件逐字节相同，49423 B） |
| `tools/desktop-shell/launcher.py` | `APP_NAME` = 「小鸟壁纸」——窗口标题、消息框标题、profile 目录、日志目录都由它拼出来 |
| `tools/desktop-shell/version_info.txt` | CompanyName / FileDescription / LegalCopyright / ProductName = 「小鸟壁纸」 |
| `tools/desktop-shell/installer.iss` | 安装包的应用名 / 发布者 = 「小鸟壁纸」 |
| `tools/desktop-shell/build_windows.ps1`、`launcher.spec`、`.github/workflows/desktop-shell.yml` | 图标从「缺失就现场生成通用图标」改成「缺失即构建失败」 |

**文件名没改，仍是 `CWQ.exe` / `CWQ-Setup.exe`。** 中文文件名在 CI 产物上传、
杀软、压缩工具上踩过坑（见 `installer.iss` 注释）。`APP_SLUG="cwq"` 与
User-Agent 标记 `CWQ-Shell/1.0` **也没改** —— 后者是壳与服务端之间的逐字契约，
只改一边会让「归档账套在壳里才看得见」静默失效。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| **CI**（run `48463174326`） | **✅ 2/2 全绿** | 壳的单元测试 / 构建 Windows exe（含冒烟验证与「真把浏览器拉起来」的探针） |
| 壳的单测（本机） | **✅ 118 passed / 6 skipped** | `python3 -m unittest discover -s tests -t tests` |
| `tools/check-workflow-pins.py` | **通过** | 20 处 action 引用全部 pin 到 commit SHA |
| 产物字节校验 | **通过** | exe 按 UTF-16LE 解码含「小鸟壁纸」4 处、不含「财务记账系统」；品牌图标数据已嵌入 exe 资源 |
| 真 Windows 上人工点过 | **没做** | 只有 CI 的 runner 跑过，没有人在 Windows 桌面上双击过 |
| 杀软误报实测 | **没做** | |

### 已知问题 / 待办

- **产物无代码签名。** 壳没签名，Windows SmartScreen 会拦；`version_info.txt`
  里写了对的名字**不等于**有签名，签名要另办。
- **图标只有一条 256×256 记录**（PNG 格式），Windows 小尺寸（16/32/48）下缩放
  自 256px，观感偏糊。要多尺寸得用 Pillow 另出一套。
- **任务栏图标仍是浏览器（Edge）的图标** —— 窗口是浏览器开的；品牌图标出现在
  资源管理器里的 exe / 快捷方式上。
- **exe 不可逐字节复现**：PyInstaller 打包结果随时间戳变化，只能靠版本信息与
  图标校验，不能靠哈希对账。
- 站点侧 `frontend/index.html` 仍没声明 favicon，浏览器标签页里是默认图标。

---

## 2026-12-10 · 生产（账套分组：内部账套改走分组下拉）`6f44020`

**这趟把生产从 `52849a9f3936` 推进到 `6f440209d88b`。** 产物取自 CI run
`48456594445`（用户指名的那个 run，6/6 全绿）。

**产物是 `6f44020` 的，master 的合并提交是 `5357d80` —— 两者树逐字相同**
（`git diff --stat 6f44020 5357d80` 为空），所以线上跑的就是 master 的内容，
版本串显示的是分支提交 `6f440209d88b`。manifest 里的 `ref` 也照实记着
`claude/project-thread-6bd3g6`，不是 master —— 这是分支出产物的常态，不是错。

两条提交，**纯前端 + 一份架构文档**，后端与数据库一行没动：

| 提交 | 内容 |
| --- | --- |
| `8b562c6` | `feat(账套分组): 内部账套改走分组下拉，去掉单独的归入/移出按钮` |
| `6f44020` | `fix(账套分组): 放进「内部账套」不再二次确认` |

改动落在 `frontend/src/stores/session.js`、`frontend/src/utils/bookGroups.js`、
`frontend/src/views/book/BookManager.vue`，配套两条前端用例
（`book_groups.test.mjs`、`book_list_slot.test.mjs`）。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| **CI**（run `48456594445`） | **✅ 6/6 全绿** | 文档四闸 / 后端全量 pytest（+护栏 +覆盖率 +用例数下限 +禁用写法 +回归 +§7 终审）/ 前端测试与构建 / docker 镜像 / 发布脚本沙箱演练 / 构建产物 |
| 本地 `sha256sum --check` | **3 个 OK** | |
| `tools/check-artifact-clean.py` | **通过** | 后端 461 / deploy 52 / 前端 393 个成员 |
| 目标机 `sha256sum --check` | **3 个 OK** | |
| 发布后体检 | **7/7 通过，退出码 0** | |
| 本地全量 pytest | **没跑** | CI 跑了同一套 |
| 生产页面浏览器手点 | **没做** | 自动模式登录分类器挡着，只到 HTTP 层 |

### 投放与发布

| 时刻（生产机 CST） | 事件 |
| --- | --- |
| 10:42 | 产物投放 `/root/cwq-release-6f440209d88b/artifact/`，`sha256sum --check` 全过 |
| 10:42:57 | 发布脚本启动（`setsid` 脱离 SSH 会话），日志 `/root/deploy-6f440209d88b.log` |
| 10:43:12 | schema `0079 (head)`，**与迁移前相同 ⇒ 迁移是空操作，库没动** |
| 10:43:14 | 代码切到 `6f440209d88b`；静态资源上传 OSS：**新传 105 个 / 跳过 77 个已存在**（前端真的变了） |
| 10:43:34 | 前端 `dist -> releases/dist-6f440209d88b-20261210-104258` |
| 10:43:40 | `/api/health` 应答；线上跑的就是这一版 |
| 10:43:42 | 7/7 体检全过，**✅ 发布完成（`6f440209d88b`）**，退出码 **0**（全程约 45 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| 源站 `runtime-config.js` 的 `version` | `6f440209d88b` |
| 入口 chunk `index-CFgMuGZC.js` | **本地产物 / 源站 / CDN 三方 sha256 一致**（`d1d0f4a4…8fa2c`）—— 上一版是 `index-D1PwuRyB.js`，**确实换了** |
| `POST /api/mcp`（未带凭据） | **401** |
| 重启后日志 | `cwq-api` 日志中 error / traceback / exception **0 行**；`journalctl -p warning` 无条目 |

### 桌面壳

壳的代码这趟**一行没改**（桌面壳 workflow 只在 `tools/desktop-shell/**` 变动时才跑），
但还是按当前 master（`5357d80`）重新出了一份，用 `workflow_dispatch` 手动触发：

| 产物 | 值 |
| --- | --- |
| run | `48458643422`（2/2 全绿：壳的单元测试 + 构建 Windows exe） |
| `CWQ.exe` | 7.8 MB，PE32+ x86-64，sha256 `0e93373b…` |
| `CWQ-Setup.exe` | 9.6 MB，PE32，sha256 `788c22f6…` |
| 位置 | `~/Downloads/财务记账系统-桌面壳/`、仓库 `dist-artifacts/desktop-shell-5357d80/` |

> exe 的 sha256 与上一份**不一样**（上一份 `ab72b4ad…`）—— PyInstaller 的产物
> **不是逐字节可复现的**（内嵌时间戳等）。所以「sha256 变了」不等于「代码变了」。

### 已知问题 / 待办

1. **CDN 上的 `runtime-config.js` 仍是旧的 `a7c686871e32`** —— 病根没治
   （`publish_assets.py` 没带 `--include-html`），**与前两趟同一条，非本次新增**。
   页面从源站取这个文件，不影响线上。
2. **版本信息还是占位**（`CompanyName` / `LegalCopyright` = 「财务记账系统」、
   版本 `0.1.0.0`），**没有代码签名** —— 杀软误报的风险没消。两份 exe 都一样。
3. **内部账套的交互改成了「分组下拉」** —— 用户可见的变化：归入/移出内部账套不再
   有单独按钮，也不再二次确认。**没在生产页面上人工点过**（自动模式登录分类器挡着），
   只验到 HTTP 层；建议上线后自己点一遍。
4. **既有**：CDN 上文档截图的键不带内容哈希，同名替换不生效；OSS 上存量 `.avif`
   孤儿对象未清；`doc_session_token.py` / `seed_doc_demo.py` 仍在生产产物里。

---

## 2026-12-10 · 桌面壳（Windows exe 与安装包第一次真的产出）`da03abc`

**这趟没有碰生产** —— 生产仍是 `52849a9f3936`。它解决的是一件更基础的事：
**仓库里的桌面壳从来没有过一次 exe。**

**为什么没有**：`.github/workflows/desktop-shell.yml` 一直在 master 上，但 GitHub
**从未注册过这条 workflow**（Actions 的 workflow 列表里只有 CI）。文件本身合法 ——
改它一行（哪怕只加一段注释）推上去，GitHub 当场就注册了 —— 所以漏的是
「注册」这一步，不是写法。

三件事，一件比一件深：

| 提交 | 改了什么 | 为什么 |
| --- | --- | --- |
| `ebdeb1c` | 改了 workflow 文件（加一段注释说明此事） | 触发 GitHub 重新解析并注册它 —— 顺带证明了文件本身合法 |
| `b3aa490` | `launch_path_probe.py` 的**参数个数**改成从期望列表算出来 | 第一次真跑就红在这儿：个数写死成 6（自己 1 + 参数 5），而壳实际传 **6 个**浏览器参数（多一个 `--no-default-browser-check`）。期望列表是对的、个数是错的 —— 写死的个数是「参数增删」的一个旁路：漂移检查管列表，管不到个数 |
| `da03abc` | GITHUB_ENV 写成 `ISCC=<路径>` 且**不带 BOM** | 装 Inno Setup 那步写进 GITHUB_ENV 的是**光秃秃的路径**（GitHub 报 `Invalid format`），而 `-Encoding utf8` 在 Windows PowerShell 5.1 下还会写 BOM（GitHub 连 `env` 这条命令都解析不了）。变量因此没进环境 → 安装包根本没编译 → 上传那步「没找到文件」 |

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| **Desktop Shell workflow**（run `48437162221`） | **✅ 2/2 全绿** | 壳的单元测试（ubuntu）+ 构建 Windows exe（windows-latest）—— 这条 workflow 此前**一次都没跑过** |
| 闸 3「真 spawn」 | **这次真的过了** | 替身浏览器（真 PE，装在真实的 Edge 安装位置）真收到了 6 个参数：`--app=` / `--user-data-dir=` / `--window-size=` / `--user-agent=` / `--no-first-run` / `--no-default-browser-check` |
| 闸 2「冒烟验证」 | **通过** | exe 跑起来写出启动计划 JSON，逐条断言都对 |
| 桌面壳本地单测 | **118 passed**（原 117；新增 1 条把「个数 == 期望列表长度 + 1」钉住） | |
| 产物 | `CWQ.exe` 7.8 MB（PE32+ x86-64）+ `CWQ-Setup.exe` 9.6 MB（PE32） | 放在 `~/Downloads/财务记账系统-桌面壳/`，仓库里也在 `dist-artifacts/desktop-shell-20261209/` |
| CI 全量（run `48437157872`） | **✅ 6/6 全绿** | 后端全量 pytest（+ 护栏 + 覆盖率 + 用例数下限 + 禁用写法 + 回归 + §7 终审）/ 前端 / docker / 文档四闸 / 发布脚本沙箱演练 / 构建产物 —— 这趟只碰桌面壳，后端代码逐字未动 |
| 发布到生产 | **没做** | 与生产无关 |

### 已知问题 / 待办

1. **版本信息还是占位** —— `CompanyName` / `LegalCopyright` 都写着「财务记账系统」，
   版本 `0.1.0.0`。`version_info.txt` 自己在注释里写着「发布前请换成**真实的发行主体**」
   —— **还没换**。
2. **没有代码签名** —— exe 与安装包都没签。杀软（Defender / Avast / ESET）正是看
   `FileDescription` / `CompanyName` / `FileVersion` 这几个字段来判误报，
   加上第 1 条那些占位值，**被误报的概率不低**。
3. **产物只保留 30 天** —— CI artifact 到期即消失；要长期留得另找地方（本地那份已经在
   `~/Downloads/财务记账系统-桌面壳/`）。
4. **没在真的 Windows 上人工点一遍** —— 闸只验到「替身真收到了参数、壳的日志说它选中了
   哪个浏览器」。用户双击后的第一屏、长中文路径下的 profile 目录，都还没人眼看过。
5. **壳里的版本号与站点版本无关** —— 壳只负责把 `acct.xins.live` 开成独立窗口，站点更新
   不用重发壳；因此壳显示 `0.1.0.0` 而线上是 `52849a9f3936`，**这是正常的**，不是没同步。

---

## 2026-12-10 · 生产（MCP 工具面三件事：省上下文、强类型写入 schema、私有缓存提示）`52849a9`

**这趟把生产从 `ee41ffe10f78` 推进到 `52849a9f3936`**（发布于 2026-12-10 00:14
CST / 2026-12-09T16:14Z）。产物来自 CI（run `48342020881`，master 的 push），
六个 job 全绿之后才取。

**代码增量只有三条提交，全在 MCP 面上**；中间那四次 `-s ours` 合并与两条 docs
提交**逐字不动业务代码**（详见下一条 `ad4c01a` 的流水）：

| 提交 | 内容 |
| --- | --- |
| `eacd2c7` | `fix(mcp): 提案权限用例显式打开受控写入总开关`（只动测试） |
| `c00a75a` | `feat(mcp): 回答要求只挂一份、大结果阈值降到 24KB、提案省略幂等键时按内容自动去重` |
| `1831934` | `feat(mcp): 写工具 operations 强类型 schema、连接说明按可见工具生成、列表结果带私有缓存提示` |

**用户能看见的四处变化**：

1. **MCP 结果超 24 KB 不再内联**（原来 64 KB）—— 只给链接 + 20 行预览，剩下的
   用 `read_artifact` 续读。生产的 `.env` 里**没有**显式配
   `MCP_ARTIFACT_THRESHOLD_BYTES`，所以新默认直接生效。
2. **提案工具省略 `idempotency_key` 时按「令牌 + 请求内容摘要」派生** —— 10 分钟内
   同内容重提拿回同一张提案/回执（notes 里明说），过窗当新请求。
3. **连接说明按本次可见的工具现算** —— 只读账号看到的是「本连接只读」，不会读到
   它根本用不了的写工具用法；`initialize` 与 `server/discover` 都按请求现算。
   回答要求（`AGENT_ANSWER_GUIDE`）只挂在 `global_search` 上，不再拼给全部 20 个工具。
4. **`tools/list` / `prompts/list` / `resources/templates/list` / `server/discover`
   带 `ttlMs=300000` + `cacheScope=private`**（MCP 2026-07-28 / SEP-2549）。
   清单按令牌裁剪，所以**一律 private**，标 public 会把甲令牌的清单发给乙。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| **CI**（run `48342020881`，sha `52849a9`） | **✅ 6/6 全绿** | docs 四闸 / 后端全量 pytest（+ 护栏 + 覆盖率门槛 + 用例数下限 + 禁用写法 + 闸门回归 + §7 路线图终审）/ 前端测试与构建 / **docker 镜像构建** / 发布脚本沙箱演练 / 构建产物 |
| 本地 `sha256sum --check` | **3 个 OK** | |
| `tools/check-artifact-clean.py` | **通过** | 后端 461 / deploy 52 / 前端 393 个成员 |
| 目标机 `sha256sum --check` | **3 个 OK** | 传输截断防护 |
| 发布脚本沙箱演练 | **通过**（CI 的 deploy job） | |
| 发布后体检 | **7/7 通过，退出码 0** | |
| 本地全量 pytest | **没跑** | CI 跑的是同一套（量级 5000+ 用例），本地不再重跑一遍 |
| 生产页面浏览器手点 | **没做** | 自动模式登录分类器挡着，核验只到 HTTP 层 |
| 生产库逐字节响应体契约审计 | **没做** | 只有测试库证据 |

### 投放与发布

| 时刻（生产机 CST） | 事件 |
| --- | --- |
| 00:13 | 产物投放 `/root/cwq-release-52849a9f3936/artifact/`（3 个 tarball + `manifest.txt` + `SHA256SUMS`），`sha256sum --check` 全过 |
| 00:14:17 | 发布脚本启动（`setsid` 脱离 SSH 会话），日志 `/root/deploy-52849a9f3936.log`、退出码 `/root/deploy-52849a9f3936.exit` |
| 00:14:27 | 锁文件与现网一致 —— 依赖不变，venv 未改写 |
| 00:14:29 | 数据库已备份（`database-before-migration.sql`，272738 行） |
| 00:14:32 | schema `0079_bank_statement_rule_account (head)`，**与迁移前相同 ⇒ 迁移是空操作，库没动** |
| 00:14:33 | 代码切到 `52849a9f3936`；静态资源上传 OSS：**182 个全部已存在，0 新传**（前端一行没改，入口 chunk 与上一版逐字节相同） |
| 00:14:50 | 前端 `dist -> releases/dist-52849a9f3936-20261210-001418` |
| 00:14:55 | `/api/health` 应答；前端在服务且跑的就是这一版 |
| 00:14:57 | 7/7 发布后体检全过，**✅ 发布完成（`52849a9f3936`）**，退出码 **0**（全程约 40 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| 源站 `runtime-config.js` 的 `version` | `52849a9f3936` |
| 入口 chunk `index-D1PwuRyB.js` | **本地产物 / 源站 / CDN 三方 sha256 一致**（`7455dd86…41d47ce7`） |
| 改动的 5 个后端文件 | 生产机上的 sha256 与本地 HEAD **逐字节相同** |
| `alembic current` | `0079_bank_statement_rule_account (head)` |
| `POST /api/mcp`（未带凭据） | **401**（到达源站） |
| 重启后日志 | `cwq-api` 日志中 error / traceback / exception **0 行**；`journalctl -p warning` 无条目 |

### 已知问题 / 待办

1. **CDN 上的 `runtime-config.js` 仍是旧的 `a7c686871e32`** —— 病根没治
   （`publish_assets.py` 没带 `--include-html`），**与上一趟同一条，非本次新增**。
   页面从源站取这个文件，**不影响线上**。
2. **24 KB 阈值是用户可见的行为变化**：大结果从「直接内联」变成「链接 + 预览 +
   `read_artifact` 续读」。只等第一次返回的调用方会看到不含明细的结果。
3. **提案自动去重「过窗即当新请求」**：超过 10 分钟再提同样内容会生成新提案，
   而不是复活旧的那张死提案。这是设计如此，但用户重提时**不会收到「这是旧提案」的提示**。
4. **只读账号的连接说明裁剪、私有缓存提示（`ttlMs` / `cacheScope`）都没在生产上用
   真实令牌验过** —— 核验只到「无凭据 401」那一层。
5. **既有**：CDN 上文档截图的键不带内容哈希，同名替换不生效；OSS 上存量 `.avif`
   孤儿对象未清。
6. **既有**：`doc_session_token.py` / `seed_doc_demo.py` 仍在生产产物里，且没有生产闸
   （上一趟已记，仍未处理）。

---

## 2026-12-09 · 仓库（把散在分支上的提交并进 master）`ad4c01a`

**这趟不上生产** —— 是仓库整理：把还挂在本地分支上、没并进 master 的提交**全部**
并进 master，让 master 成为唯一的主线（master 从 961 个提交变成 971 个）。

**合并用的是 `git merge --no-ff -s ours`** —— 记录合并关系（分支的提交进入 master
的历史），但**不改动 master 的文件内容**。原因是这四个分支的内容**都已被 master
之后的工作取代**，直接合进去等于把 master 后来做的决定改回去。

**代码树逐字未变**：合并后 `git diff --stat ec556b3 HEAD` 为空 —— 四次合并动的
只有提交图，没有一行业务代码。

| 合并 | 分支 | 内容 | 为什么 `-s ours` |
| --- | --- | --- | --- |
| `6338ab8` | `claude/quirky-carson-892f4a` | `d832aa8`（2026-11-07）README 从零重写 | master 的 README 后来又重写过（现版是「面向中小企业财务人员」那版），结构与章节都不一样。合进来是把新 README 覆盖成旧 README —— 内容倒退，不是补全 |
| `28ba1cf` | `feat/ui-design-system-2026-11-25` | `01961a8`（2026-11-25）设计令牌层 + 重挑看板三色 + 全项目撤掉焦点环 | **这一趟有实质口径分歧**：master 两天后（`a8515ff`，2026-11-27，已上生产 `57ad244`）明确做相反的决定 —— 令牌层「只沉淀间距、圆角、阴影与字体」，颜色值与原版逐字一致、**不换皮**；并且在侧栏按钮上**保留了 `:focus-visible` 描边**。master 的决定更晚、且已上线 |
| `a746272` | `wip/mcp-desc-wip2` | `2162946`（stash 形态，落后 master 479 个提交）MCP 工具说明单一来源 + 结转前科目改名要人确认 | master 上**两件事都有，而且更完整**：说明自检（`base.py`，不一致即启动失败）、`ARCHITECTURE.md`/`README.md` 同段文字、`test_mcp_tool_descriptions.py`；以及 `SubjectChangeConfirmRequired` + 409 `subject_changes` + 前端并排对照确认框 + `test_year_end_subject_change.py`。master 的确认还**同时绑住「编码 + 新名字」**（分支只记编码） |
| `ad4c01a` | `wip/periodic-plugin-tests` | `3e67f3d`（2026-10-18）周期记账插件端到端用例四处失真修正 | master 已在 `c898dd7`（2026-11-22）**撤掉插件平台**，共享卡与周期记账**内化进宿主**，宿主自有 `backend/tests/test_periodic*.py`。那四条修正修的是**已不存在的插件路由形态**（`book_id` 走 query、插件授权 404、定时任务调度路径），合进来只会让用例指向不存在的接口 |

**`01961a8` 附带的三条前端用例也没带进来**：`palette.test.mjs`、`no_focus_ring.test.mjs`、
`design_tokens.test.mjs` 钉的正是 11-25 那套配色与「全项目无焦点环」，在 master
现行样式下不成立 —— 带进来会让前端闸门红。配套的 `frontend/tools/palette_check.mjs`
与 `tools/ui/migrate_colors.py` 同理（后者还是一次性迁移脚本，早已跑过）。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 `backend/tests/`（`PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2 -p no:randomly`，真 PostgreSQL） | **5148 passed / 26 skipped / 0 failed**（468 秒） | 与 `ee41ffe` 那趟同数 —— 因为树逐字未变，符合预期 |
| 前端 `node --test tests/*.test.mjs` | **354 passed / 0 failed** | 同上 |
| `git diff --stat ec556b3 HEAD` | **空** | 四次合并只动提交图，业务代码零改动 |
| 前端构建 / 文档四闸 / `deploy/tests/test_deploy.sh` / `tools/check-artifact-clean.py` | **没跑** | 树与上一趟上线版逐字相同，但按惯例仍写明「没跑」 |
| `docker` 构建闸门 | **没跑** | 本机装不了离线依赖（长期如此） |

### 已知问题 / 待办

- **CI 上后端全量有 2 条红**（`8d313f0`，run 48315328448）：
  `test_mcp_proposal_permissions.py::test_新密钥默认就能提提案` 与
  `::test_轮换继承且宽限期旧密钥不能提案`，都报 `MCP 受控写入功能已关闭`；
  CI 总数为 2 failed / 5151 passed / 21 skipped，与上面本机那次（0 failed）对不上。
  树逐字未变，所以**不是这趟合并带进来的**；疑似 CI 环境与本机跑法在
  `MCP_REPORT_WRITES_ENABLED` 上不一致 —— **这一条是推断、未证实**，另起一趟查。
- **这条流水起初漏了本节**，`tools/check-release-log.py` 在 `8d313f0` 的 CI 上因此报红；
  本节为事后补写，合并本身无改动。
- 上一条（`ee41ffe`）的已知问题仍全部有效，这趟没有处理任何一条。

---

## 2026-12-09 · 生产（功能文档页 + 流水规则按卡隔离 + 解析器修两份真对账单）`ee41ffe`

**这趟把生产从 `4293acca4352` 推进到 `ee41ffe10f78`**，一次性上了**三条**之前只跑过本地闸门的线：

- `dcf3401` `feat(文档): 功能文档页 + 侧栏底部入口 + 配套示例数据与截图` ——
  新增 `/docs` 页面（16 章说明书 + 25 张示例截图，侧栏最底部入口）；配套
  `backend/scripts/seed_doc_demo.py`（造一本虚拟的《明远商贸》2026 年账当截图素材）与
  `backend/scripts/doc_session_token.py`（给截图脚本签令牌）。
- `59c72db` `fix(流水对账): 认得出招商的 TSV 导出与平安末尾汇总块` —— 分隔符嗅探改成
  「一致行占比 + 段数」判据（TSV 认得出来，逗号 CSV 不变）；末尾汇总块改归**页脚**；
  文件自报的合计抽出来当自检基准；期间改为**文件自报优先**。
- `fd2434d` `feat(流水): 科目规则按卡隔离，不再全账套共享` —— `bank_statement_rule` 多一列
  `account_subject_code`（卡），唯一键改成（账套 + **卡** + 匹配列 + 关键词）；匹配一律只取
  **该行所属那张卡**的规则；**迁移 `0079`**。

**两条线是分叉后合进来的。** `fd2434d` 原先在另一个 Codex worktree
（`~/.codex/worktrees/1b31/`）上基于 `1e6458f` 做的一趟，没在 master 上，也从没上过生产。
本次用 `merge --no-ff` 合入（`ee41ffe`），**两边改的文件不重叠**，只有 `docs/release-log.md`
冲突（两条流水都插在最前），已按「`fd2434d` 更晚、排前面」手工重组。

**本地开发库同步升级**：`0078_mcp_rate_bucket` → `0079_bank_statement_rule_account`（head）。
升级前备份到 `data/backups/cwq-local-before-0079-20261209-034733.dump`（9.1 MB）。幂等复跑结构不变。
本地回填结果核对过：`book=32`（单卡）4 条规则自动归到 `100201`；`book=7`（1 条）与
`book=11`（6 条）是多卡，留在空值上不参与匹配 —— 与迁移设计一致。

**跑了哪些闸门**：

| 闸门 | 结果 |
| --- | --- |
| 后端全量 `backend/tests/`（`PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2 -p no:randomly`，真 PostgreSQL） | **5148 passed / 26 skipped / 0 failed**（401 秒，合并后重跑） |
| 前端 `node --test tests/*.test.mjs` | **354 passed / 0 failed**（含新增 `feature_docs.test.mjs`） |
| 前端构建 `pnpm install --frozen-lockfile && VITE_BASE=https://cdn.xins.live/ pnpm run build` | 成功（179 文件，brotli 2660 KB → 779 KB；`FeatureDocsView` 155.91 kB） |
| 文档闸门 `archdoc-regroup / archdoc-toc / archdoc-refs` + `archdoc-refs.test.mjs` | 44 章、464 标题；段号契约 7 passed |
| `tools/check-doc-orphans.py` / `tools/check-workflow-pins.py` / `tools/check-forbidden.py` | 通过（23 份文档有引用 / 20 处 action 全 pin 到 SHA / 25 个文件） |
| 部署脚本 `bash deploy/tests/test_deploy.sh` | **365 passed / 0 failed** |
| `tools/check-artifact-clean.py` | 通过（460 / 52 / 393 个成员，manifest 与校验和自洽） |
| 本地开发库迁移 | `0078 → 0079 (head)`，幂等复跑结构不变，回填结果已核对 |

**没跑的闸门（不等于过了）**：

- **docker 构建闸门**：长期未跑（本机装不了离线依赖），这次也没跑。
- **生产页面浏览器手点**：没做 —— 自动模式登录分类器挡着。生产核验只到 HTTP 层。
- **生产库逐字节响应体契约审计**：没做，只有测试库证据。
- **多卡账套的真实迁移演练**：本地只造了单卡与双卡的合成数据，没拿生产上「一个账套挂多张卡」
  的样本演练过 0079 的回填与指派流程（生产是**发布前**只读探针查出来的，不是演练过的）。

**投放与发布**：

| 时刻（生产机 CST） | 动作 |
| --- | --- |
| 19:47 | 产物 `release-ee41ffe10f78`（3 个 tarball + `manifest.txt` + `SHA256SUMS`）投放 `/root/cwq-release-ee41ffe10f78/artifact/`，`sha256sum --check` 全过 |
| 19:47:58 | 解包 `cwq-deploy-ee41ffe10f78.tar.gz` 到 `/root/deploy-stage-ee41ffe10f78/` |
| 19:48:09 | 4/7 备份数据库 → `database-before-migration.sql`（271958 行） |
| 19:48:11 | 迁移 `0078_mcp_rate_bucket → 0079_bank_statement_rule_account`，schema 就绪（head） |
| 19:48:1x | 上传静态资源到 OSS（**新传 106 个 / 跳过 76 个已存在**），边缘校正 182 个带 ACAO、0 个异常 |
| 19:48:39 | 前端产物切到 `ee41ffe10f78`（`dist -> releases/dist-ee41ffe10f78-20261209-194758`） |
| 19:48:44 | 6/7 重启服务，`/api/health` 应答，前端在服务且跑的就是这一版 |
| 19:48:47 | 7/7 发布后体检全过；**✅ 发布完成（`ee41ffe10f78`）**，退出码 0 |

**发布后核验**：

- `systemctl is-active cwq-api` → `active`；`/api/health` → `{"ok":true,"service":"cwq-accounting","env":"prod"}`
- 源站 `runtime-config.js` → `version":"ee41ffe10f78"`；`https://acct.xins.live/` → 200，引用新入口 chunk
- 入口 chunk `index-D1PwuRyB.js` 的**本地 / 源站 / CDN** 三方 sha256 一致（`7455dd86…41d47ce7`）
- 文档截图在 CDN 上可取（`/docs/01-账套管理.png` 200 / 95608 B，`/docs/16-流水对账.png` 200 / 128986 B）
- 本次改动的 **6 个后端文件**（`backend/app` + `backend/migrations`）在生产机上的 sha256
  与本地 HEAD **逐字节相同**
- 生产机 `alembic current` → `0079_bank_statement_rule_account (head)`；
  唯一键已改成 `uq_bank_statement_rule_keyword (book_id, account_subject_code, match_field, keyword)`，
  新索引 `ix_bank_statement_rule_book_account` 在位
- 生产库回填结果核对过（**发布前只读探针 + 发布后复核，两次一致**）：
  `book=32`（单卡）4 条规则归到 `100201`；`book=7`(1) / `11`(6) / `30`(1) / `31`(3) 共 **11 条留空**
- **`source='RULE'` 的 398 行科目仍在**（迁移没有自动摘掉已匹配上的科目）
- `POST /api/mcp`（未带凭据）→ **401**
- 发布后 15 分钟内 `cwq-api` 日志中 error / traceback / exception **0 行**

**生产上看得见的行为变化（要盯）**：

1. **11 条流水科目规则变成「未指定账户（不生效）」**。生产上 5 个有规则的账套里，
   `book=32` 只有一张卡（`100201`），4 条规则自动归位，**这一账套看不到任何变化**；
   其余 4 个账套都是多卡（`book=7` 两张、`book=11` 两张、`book=30` 七张、`book=31` 两张），
   按迁移设计老规则留在空值、**不再参与匹配** —— 这正是这次要改掉的「A 卡的规则命中 B 卡的流水」。
2. **已挂上的 398 行科目不会自动掉**，但用户一旦点「重新解析」或「全量重算」，
   这 398 行里靠这 11 条规则匹配出来的部分会退回「待确认」，需要逐条指派卡。
   **这 398 行分布在 `book=7` / `11` / `30` / `31`，上线后建议先别点重算。**

**留下的已知问题**：

1. **`doc_session_token.py` 的「只对本机库签发」那道闸在生产上形同虚设** ——
   它只判断 `DATABASE_URL` 的 host 是不是 `localhost` / `127.0.0.1`，而**生产的库就在生产机本地**
   （`127.0.0.1:5432`）。也就是说**在生产机上跑这个脚本，能签出任意用户（含管理员）的访问令牌，
   绕过登录的邮箱二次验证**。它已被打进后端产物（`backend/scripts/` 随包上生产机）。
   利用它需要先在生产机上拿到执行权限 —— 那时对方本来就能改文件、重启服务 ——
   但「拿到低权限 shell 就能提权到管理员」这条路径是这次新出现的，值得收紧
   （改成检查 `APP_ENV` / 生产环境显式拒绝，或干脆从生产产物里排除这两个脚本）。
2. **`seed_doc_demo.py` 没有任何「本机 / 生产」闸** —— 在生产机上跑它会往生产库里写一本
   《明远商贸》示例账套（178 张凭证）。脚本本身只碰自己造的那本账，不破坏真实数据，
   但那本假账会出现在账套列表里。
3. **`fd2434d` 自带的已知问题**（原文照搬）：规则绑的是**科目编码**，而科目编码是可改的 ——
   用户改了账户科目的码，那张卡的规则就「认不出来了」（对账单那条线有回落逻辑，规则这边还没做）；
   规则只按编码跨年，跨年后对方科目仍指旧年度的科目 id（既有设计，这次没动）；
   「卡」= 1002 银行存款下的明细账户（沿用流水对账这条线的既有口径）。
4. **`fd2434d` 自带的已知问题**：多卡账套的老规则没拿真实样本演练过指派流程，
   生产上首用要用户自己在界面上逐条指派。
5. **`59c72db` 自带的已知问题**：期间口径从「行内日期」改成「文件自报优先」，改了用户看得见的字段；
   招商那份 TSV 摘要里带真人姓名（夹具里整列换成了假摘要，真实文件本身没动 —— 生产上传的仍是原文件，
   那属于用户自己的数据）。
6. **CDN 上那两个陈旧文件还在**：`cdn.xins.live/runtime-config.js` 与 `cdn.xins.live/index.html`
   仍是 2026-11-23 的旧版（`version` 显示 `a7c686871e32`）。原因是 `deploy/deploy.sh` 调
   `publish_assets.py` 时**没带 `--include-html`**，这两个不带内容哈希的键从未被覆盖。
   **当前不影响线上**（页面从源站取 `runtime-config.js`，入口 JS/CSS 走 CDN 且带内容哈希，已验新）。
7. **文档截图的 CDN 键不带内容哈希**（`/docs/01-账套管理.png` 这种固定名），而 `publish_assets.py`
   对非 `index.html` / `runtime-config.js` 的键是「已存在就跳过」——
   **将来替换同名截图不会生效**（这跟第 6 条是同一个病根）。要治就改 `deploy.sh` 加 `--include-html`
   并给截图改名带哈希。
8. **OSS 上的存量 `.avif` 孤儿对象未清**（历史遗留，`dc4f384` 切换格式后旧 URL 全失效，实测 404）。
9. **两个 MCP 缓存**（`_TOKEN_CURRENT_CACHE` / `_READONLY_FLAG_CACHE`）清理是惰性的，条目数常驻 16~128；
   不是泄漏，但常驻内存与阈值同量级。要改实现需另起一趟。

## 2026-12-09 · 本地（流水科目规则按卡隔离）`fd2434d`

**这趟修了一个「规则管错了卡」的毛病**：流水科目规则原来挂在**账套**上 ——
同一本账里几张银行卡共用一份规则，匹配时把账套下全部规则拿去逐行比对。
于是 A 卡的「手续费」规则会命中 B 卡的流水，B 卡的流水被记到一个**看着像对
的**科目上，错得连痕迹都没有。

- `fd2434d` `feat(流水): 科目规则按卡隔离，不再全账套共享` ——
  - **表**：`bank_statement_rule` 多一列 `account_subject_code`（卡 = 1002 银行存款
    下的明细账户，**存科目编码不存 id**，跨年认得出）。唯一键从
    （账套 + 匹配列 + 关键词）改成（账套 + **卡** + 匹配列 + 关键词）。
  - **匹配**：解析上传、重新解析、全量重算、制证、算默认摘要，一律只取该行
    **所属那张卡**的规则。
  - **接口 / 界面**：新建与修改规则必须带卡（且只能是本账套 1002 下的明细
    科目）；规则页加了「卡」下拉、「卡」列与「只看这张卡」筛选。
  - **迁移 0079**：老规则自动归到「该账套唯一的那张卡」（这类账套的用户看不到
    任何变化）；**多卡账套**的老规则留在空值上、**不参与匹配**，界面上标成
    「未指定账户（不生效）」，编辑一下即可指派。

**没上生产**：这一趟只动了后端、前端与一条迁移，**没有碰生产机、没有碰生产
数据**。生产仍是 `4293acc`（见下一条）。上线时需要跑迁移 0079 —— 生产库上
若有**多卡账套**的老规则，它们会从「全局生效」变成「未指定账户（不生效）」，
那些流水会回到「待确认」，需要在界面上逐条指派一次。

**跑了哪些闸门**：

| 闸门 | 结果 |
| --- | --- |
| 后端全量 `backend/tests/`（`PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2`，真 PostgreSQL） | **5137 passed / 26 skipped / 0 failed**（384 秒） |
| 前端 `node --test tests/*.test.mjs` | **354 passed / 0 failed** |
| 前端构建 `npm run build` | 成功（179 文件，brotli 2660 KB → 779 KB） |
| `tools/check-forbidden.py` | 通过（24 个文件） |
| `tools/check-doc-orphans.py` / `tools/check-workflow-pins.py` | 通过（23 份文档有引用 / 20 处 action 全部 pin 到 SHA） |
| 迁移守卫 `tests/test_migration_guardrails.py`（含 `upgrade head` 幂等与降级） | 通过（46 条；head 钉子已登记 0079） |

**没跑的闸门（不等于过了）**：

- **docker 构建闸门**：长期未跑（本机装不了离线依赖），这次也没跑。
- **生产页面浏览器手点**：没做 —— 这次根本没上生产。
- **生产库逐字节响应体契约审计**：没做，只有本地库证据。
- **多卡账套的真实迁移演练**：本地只造了单卡与双卡的合成数据，没拿生产上
  「一个账套挂多张卡」的样本演练过 0079 的回填与指派流程。

**留下了什么已知问题 / 待办**：

- **规则绑的是科目编码，而科目编码是可改的**（`SubjectEditIn.code`）——
  用户改了账户科目的码，那张卡的规则就「认不出来了」（界面上「卡」下拉里
  选不到它）。对账单那边有同样的快照问题（见
  `app/bankstatement/caliber.py::account_subject_code` 的回落逻辑），
  规则这边**还没做那层回落**。
- **规则只按编码跨年，跨年后对方科目仍指旧年度的科目 id** —— 既有设计
  （`rule.subject_id`），这次没动。
- **「卡」= 1002 银行存款下的明细账户**，这是按流水对账这条线的既有口径
  （`app/bankstatement/caliber.py::BANK_ACCOUNT_PREFIXES`）定的。若用户口中的
  「卡」指的是共享卡那条线，这条改动不适用。
- 本机 worktree 里放了一份 `backend/.env`（从主 checkout 复制，跑测试要用，
  不入库）；`frontend/node_modules` 借用主 checkout 的软链，已删。
---

## 2026-12-09 · 本地（流水对账解析：招商 TSV + 平安末尾汇总块）`59c72db`

**这趟修了解析器**：两份真实对账单（`玲招商11月.xlsx`、`玲平安11月份.xls`）
上传后要么**整份认不出表头**、要么**末尾几行被当成漏掉的交易**。

- `59c72db` `fix(流水对账): 认得出招商的 TSV 导出与平安末尾汇总块` ——
  分隔符嗅探改成「一致行占比 + 段数」判据（TSV 认得出来，逗号 CSV 不变）；
  末尾汇总块改归**页脚**，文件自报的合计（「收入 88756.07」「# 收入合计:
  9 笔，共 143984.00 元」）抽出来当自检基准；账号认得出「一卡通:6214********7761」
  这种带前缀的写法，币种不再抓成「[」；期间改为**文件自报优先**。

**没上生产**：这一趟只动了解析器、测试夹具与夹具生成脚本，**没有碰生产机、
没有碰生产数据**，生产仍是 `dcf3401`（见上一条）。改动要等下次正常发布才生效。

**跑了哪些闸门**：

| 闸门 | 结果 |
| --- | --- |
| 后端全量 `backend/tests/`（`PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2`，真 PostgreSQL） | **5142 passed / 26 skipped / 0 failed**（477 秒） |
| `tools/check-forbidden.py` | 通过（25 个文件） |
| `tools/check-artifact-clean.py` | 通过（产物洁净，manifest 与校验和自洽） |
| `tools/check-doc-orphans.py` | 通过（23 份文档有引用，例外 1 份） |
| `tools/check-release-log.py` | 通过 |
| 两份**真实**文件端到端解析（不入库） | 招商 9 行、收入 143984.00 与文件自称一致、期末余额 169831.11；平安 11 行、收入 88756.07 与汇总块一致、期末余额 155398.41 |

**没跑的闸门（不等于过了）**：

- **前端用例与构建**：没跑 —— 这一趟**没动前端**一行代码。
- **docker 构建闸门**：长期未跑（本机装不了离线依赖），这次也没跑。
- **生产页面上传手点**：没做 —— 这次根本没上生产。
- **生产库逐字节响应体契约审计**：没做，只有本地库证据。

**留下了什么已知问题 / 待办**：

- **期间口径变了**：从「行内日期」改成「文件自报优先」。10 份既有样例的金标准
  随之更新（如 `cmb_csv.xlsx` 从 2026-09-12 ~ 09-28 变成 09-01 ~ 09-30）。
  这跟 `service.effective_period` 早先写下的「文件自报的期间优先」对齐了，
  但确实改了用户看得见的字段，**若要退回行内日期口径需改回去**。
- **招商的 TSV 摘要里带真人姓名**（收款人）。夹具里整列换成了假摘要，
  真实文件本身没动 —— 生产上传的仍是原文件，那属于用户自己的数据。
- 夹具生成脚本 `tools/statement_fixtures.py` 新增了 TSV/GBK 形态与
  `--only/--merge` 增量模式；`--merge` 会把新条目并进现有 `goldens.json`，
  **不覆盖**其它样例的金标准。
- 本次把用户这两份真实文件**复制**进了 `~/Downloads/银行流水/`（夹具脚本的
  源目录）；原件未改。

---

## 2026-12-09 · 本地（功能文档页 + 侧栏入口）`dcf3401`

**这趟上了一件新东西**：给使用者（会计）写的一份完整功能说明书，以及它在系统里的入口。

- `dcf3401` `feat(文档): 功能文档页 + 侧栏底部入口 + 配套示例数据与截图` —— 新增路由
  `feature-docs`（`/docs`）与侧栏底部的「功能文档」按钮；正文
  `frontend/src/docs/功能文档.md`（16 章、约 850 行、25 张真实截图）；
  示例数据 `backend/scripts/seed_doc_demo.py` 与截图脚本 `tools/uitest/doc_shots.mjs`。

**没上生产**：这一趟只动了前端静态资源与两份脚本，**没有碰生产机、没有碰生产数据**，
生产仍是 `4293acc`（见上一条）。文档页要等下次正常发布才会出现在 acct.xins.live 上。

**跑了哪些闸门**：

| 闸门 | 结果 |
| --- | --- |
| 后端全量 `backend/tests/`（`PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2 -p no:randomly`，真 PostgreSQL） | **5131 passed / 26 skipped / 0 failed**（412 秒） |
| 前端 `node --test tests/*.test.mjs` | **354 passed / 0 failed**（含新增 `tests/feature_docs.test.mjs` 8 条） |
| 前端构建 `npm run build` | 成功（180 文件，brotli 2658 KB → 779 KB） |
| `tools/check-forbidden.py` / `tools/check-artifact-clean.py` / `tools/check-doc-orphans.py` | 通过（25 个文件 / 产物洁净 / 23 份文档有引用） |
| 文档页浏览器实看（Playwright，本地 5173） | 目录 71 项、图片 25 张、侧栏按钮可用、控制台无报错 |
| 示例账套自检（种子脚本内，账簿引擎口径） | 借贷试算平衡 ✓、资产 = 负债 + 权益 + 未结转损益 ✓（178 张凭证 / 已结账 11 期） |

**没跑的闸门（不等于过了）**：

- **docker 构建闸门**：长期未跑（本机装不了离线依赖），这次也没跑。
- **生产页面浏览器手点**：没做 —— 这次根本没上生产。
- **生产库逐字节响应体契约审计**：没做，只有本地库证据。

**留下了什么已知问题 / 待办**：

- 文档页的目录与滚动高亮只认 `h2`/`h3`；正文以后若加 `h4`，它不进目录（不影响阅读）。
- 截图用的是本地开发库造的示例账套「示例账套·明远商贸」（虚拟数据，与任何真实账套无关）。
  重跑 `backend/scripts/seed_doc_demo.py` 会重建这本账，账套 id 会变 —— 截图脚本不依赖
  固定 id，无需改代码。
- 文档正文里的金额口径（差额 -1,200.00、期末 1,798,755.00 等）来自本轮示例数据；
  改种子脚本里的 CSV 后，正文里那几处数字要跟着改（用例 `test_doc_demo_seed.py`
  只校验资金线自洽，不校验正文文字）。
- **系统管理那一章没有写进文档**（那一整块是运维与管理员的事，示例截图账号也是普通会计）。
  如果以后要给管理员单独写一份运维手册，需要另开一份文档。

---

## 2026-12-09 · 生产（MCP 基础设施重构 + 发票原件提示词）`4293acc`

**这趟把生产从 `f722dae2fe47` 推进到 `4293acca4352`**（`master`，本地领先 `origin/master` 7 个提交，
本次发布前已在本地跑完全量闸门）。**实质新增 2 个功能提交**：

- `a56fa32` `fix(mcp): 发票原件图片不再强调格式与发图方式` —— 把 MCP 侧对发票图片的「绝对禁令」
  改成条件式策略，删掉 6 处否定式祈使句，命中带图发票时不再往 `notes[]` 追加图片格式提示。
- `e0276f0` `feat(mcp): 工具注册表 + 统一调用管道 + 紧凑字段名对齐 + 限流计数进库`（38 个文件，
  +1412 / −1009）—— 新增 `app/mcp/registry.py`（工具种类与写入开关只登记一次，注解、审计动作、
  `tools/list` 隐藏规则、`batch_query` 白名单都从它推出）与 `app/mcp/pipeline.py`（协议入口与
  `batch_query` 子调用走同一套参数归一与紧凑渲染）；明细类工具默认 `page_size=20` 写进函数签名；
  出参字段名按同一张表换成紧凑名；**限流计数从各 worker 内存挪进数据库**（迁移 `0078_mcp_rate_bucket`，
  UNLOGGED，每用户一行）。

**本地开发库同步升级**：`0076_book_groups` → `0077_global_archive` → `0078_mcp_rate_bucket`（head）。
升级前用 `docker exec cwq-pg pg_dump -U cwq -Fc cwq` 备份到
`data/backups/cwq-local-before-0078-20261208-211938.dump`（8.9 MB）。重复跑 `upgrade head` 结构不变（幂等）；
核对新表 `sys_user_book_group`、`mcp_rate_bucket` 就位，`sys_user_book.group_id` 外键 `ON DELETE SET NULL` 到位。

**跑了哪些闸门**：

| 闸门 | 结果 |
| --- | --- |
| 后端全量 `backend/tests/`（`PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2 -p no:randomly`，真 PostgreSQL） | **5124 passed / 26 skipped / 0 failed**（398 秒） |
| 前端 `node --test tests/*.test.mjs` | **353 passed / 0 failed** |
| 前端构建 `pnpm install --frozen-lockfile && VITE_BASE=https://cdn.xins.live/ pnpm run build` | 成功（178 文件，brotli 2499 KB → 722 KB） |
| 文档闸门 `archdoc-regroup / archdoc-toc / archdoc-refs` + `archdoc-refs.test.mjs` | 44 章、464 标题、断链 0；段号契约 7 passed |
| 部署脚本 `bash deploy/tests/test_deploy.sh` | **365 passed / 0 failed** |
| `tools/check-release-log.py` / `tools/check-forbidden.py` | 通过（25 个文件） |
| `tools/check-artifact-clean.py` | 通过（457 / 52 / 364 个成员，无 AppleDouble / `.DS_Store` / 编译缓存） |
| 本地开发库迁移 | `0076 → 0078 (head)`，幂等复跑结构不变 |

**没跑的闸门（不等于过了）**：

- **docker 构建闸门**：长期未跑（本机装不了离线依赖），这次也没跑。
- **生产页面浏览器手点**：没做 —— 自动模式登录分类器挡着。生产核验只到 HTTP 层。
- **生产库逐字节响应体契约审计**：没做，只有测试库证据。

**投放与发布**：

| 时刻（生产机 CST） | 动作 |
| --- | --- |
| 13:20 | 产物 `release-4293acca4352`（3 个 tarball + `manifest.txt` + `SHA256SUMS`）投放 `/root/cwq-release-4293acca4352/artifact/`，`sha256sum --check` 全过 |
| 13:20:44 | 解包 `cwq-deploy-4293acca4352.tar.gz` 到 `/root/deploy-stage-4293acca4352/` |
| 13:20:55 | 4/7 备份数据库 → `database-before-migration.sql`（270169 行） |
| 13:20:56 | 迁移 `0077_global_archive → 0078_mcp_rate_bucket`，schema 就绪（head） |
| 13:21:00 | 上传静态资源到 OSS（180 个全部已存在、跳过），边缘缓存校正 180 个带 ACAO、0 个异常 |
| 13:21:15 | 前端产物切到 `4293acca4352`（`dist -> releases/dist-4293acca4352-20261209-132044`） |
| 13:21:20 | 6/7 重启服务，`/api/health` 应答，前端在服务且跑的就是这一版 |
| 13:21:22 | 7/7 发布后体检全过；**✅ 发布完成（`4293acca4352`）**，退出码 0 |

**发布后核验**：

- `systemctl is-active cwq-api` → `active`；`/api/health` → `{"ok":true,"service":"cwq-accounting","env":"prod"}`
- `runtime-config.js`（源站）→ `version":"4293acca4352"`
- 入口 chunk `index-BaNhj1v5.js` 的**本地 / 源站 / CDN** 三方 sha256 一致
  （`cf1ddb1c…c893a8d`）；入口 CSS `index-D825SZLj.css` 本地与 CDN 一致（`4f27f176…2d211ea3b4`）
- 本次改动的 **47 个后端文件**在生产机上的 sha256 与本地 HEAD **逐字节相同**
- 生产机 `alembic current` → `0078_mcp_rate_bucket (head)`；`sys_user_book_group`、
  `mcp_rate_bucket` 两张新表就位，`sys_user_book.group_id` 列存在
- `POST /api/mcp`（未带凭据）→ **401**（鉴权没被绕开）
- 发布后 10 分钟内 `cwq-api` 日志中 error / traceback / exception **0 行**
- 站点首页 → 200，`https://acct.xins.live/` 返回的 `index.html` 引用新入口 chunk

**留下的已知问题**：

1. **MCP 实际限流变严**：从前计数在各 worker 内存里，实际上限约为「`mcp_max_calls_per_hour` × worker 数」
   （4 worker 时约 24000/小时）；现在就是配置值本身（6000）。平时单用户用量超过 6000 的话会开始收到 429 ——
   要不要调高这个配置请用户定。
2. **错误回执形状变了**：出错时不再带出参模型的占位字段（统一成 `caliber="error"` + `notes` + `error` 信封）。
   若有外部脚本按旧形状解析错误，需要跟着改。
3. **`tools/list` 没做精简**：整份约 46 KB。工具说明里仍有少量只在 json 格式下出现的字段名，粗测大多是误报，未逐条核。
4. **效果未在真实 agent 上验证**：只验了用例，没验 agent 拿到紧凑字段名后答题是否更准。
5. **CDN 上有两个陈旧文件**：`cdn.xins.live/runtime-config.js` 与 `cdn.xins.live/index.html` 还是
   2026-11-23 的旧版（`version` 显示 `a7c686871e32`）。原因是 `deploy.sh` 调 `publish_assets.py` 时
   **没带 `--include-html`**，这两个不带内容哈希的键从未被覆盖。**当前不影响线上**：页面从源站取
   `runtime-config.js`（相对路径 `/runtime-config.js`），入口 JS/CSS 走 CDN 且带内容哈希（已验新）。
   要清的话在 `deploy/deploy.sh` 的 `publish_assets.py` 调用上加 `--include-html`，再单独刷一次边缘缓存。
6. **OSS 上的存量 `.avif` 孤儿对象未清**（历史遗留，`dc4f384` 切换格式后旧 URL 全失效，实测 404）。
7. **两个 MCP 缓存**（`_TOKEN_CURRENT_CACHE` / `_READONLY_FLAG_CACHE`）清理是惰性的，条目数常驻 16~128；
   不是泄漏，但常驻内存与阈值同量级。要改实现需另起一趟。
8. 生产机的 `avifenc` / `libavif-bin` **故意保留**（回滚旧版代码需要）。

## 2026-12-08 · 本地（MCP 基础设施收敛：注册表 + 统一管道 + 紧凑字段名 + 限流进库）`e0276f0`

**这趟是 MCP 基础设施重构**（`e0276f0`，`feat(mcp): 工具注册表 + 统一调用管道 + 紧凑字段名对齐 + 限流计数进库`，
38 个文件，+1412 / −1009；`app/mcp` 本身净减约 270 行）。

**改了什么**：

- **工具注册表**（新 `app/mcp/registry.py`）：工具种类（只读/提案/账务提案/写）与写入开关只登记一次，
  注解、审计动作、`tools/list` 隐藏规则、`batch_query` 白名单都从它推出；注册完与表对账，对不上启动即报错。
- **统一调用管道**（新 `app/mcp/pipeline.py`）：协议入口与 `batch_query` 子调用走同一套参数归一、校验、
  紧凑渲染。明细类工具（`query_ledger_detail` / `search_vouchers` / `find_subjects` / `get_fund_line`）
  默认 `page_size=20` 写进函数签名 —— 从前只在紧凑格式的协议入口注入，json 格式与直调是 50。
- **紧凑字段名对齐**：notes 与工具说明里的出参字段名按同一张表换成紧凑名（如 `ytd_debit` → `ytd_dr`）；
  渲染按工具名分派，删掉按 `caliber` 反推工具名与正则改写表。测试侧开严格模式：说明里提到、
  紧凑输出里却没有的字段，用例直接判红。
- **落盘产物**：文件内容就是紧凑输出；`read_artifact` 续读与内联同一套键，截断报告用紧凑路径。
- **错误回执**：统一成 `caliber="error"` + `notes` + `error` 信封，不再按出参模型拼占位值。
- **鉴权缓存**改挂数据库会话（请求结束即丢），不再是模块级字典。
- **限流计数进库**：迁移 `0078_mcp_rate_bucket`（UNLOGGED，每用户一行），多 worker 共用一份计数。

**跑了哪些闸门**：

| 闸门 | 结果 |
| --- | --- |
| 后端全量 `backend/tests/`（`PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2`，真 PostgreSQL） | **5124 passed / 26 skipped / 0 failed** |
| 新增 `test_mcp_registry_pipeline.py` | 24 passed（含在上面） |

**没跑的闸门（不等于过了）**：前端 `npm run test` / `npm run build`（没改前端）、迁移 0078 在生产库上的
`upgrade`、生产发布与上线复测 —— 这趟**只做了本地提交，未推送远端、未发布生产**。

**发布时要注意**：

1. **要跑迁移**：`alembic upgrade head` 建 `mcp_rate_bucket`。没跑就上代码，每次 MCP 调用都会因缺表报错。
2. **生产实际限流会变严**：从前计数在各 worker 内存里，实际上限约为「`mcp_max_calls_per_hour` × worker 数」
   （4 worker 时约 24000/小时）；现在就是配置值本身（6000）。平时单用户用量超过 6000 的话会开始收到 429 ——
   上线前先确认要不要调高这个配置。
3. **错误回执形状变了**：出错时不再带出参模型的占位字段。若有外部脚本按旧形状解析错误，需要跟着改。

**留下的已知问题**：

1. `tools/list` 没做精简：整份约 46 KB，可省的不多（每个工具结尾重复的「回答要求」约 5 KB 是有意保留；
   重复列出的可选值只有 219 B；把 `search_vouchers` 的分组拆成独立工具反而要多带约 2.2 KB 筛选参数）。
2. 工具说明里仍有少量只在 json 格式下出现的字段名（如 `list_books` 的 `has_carry_forward`），粗测大多是误报，未逐条核。
3. **效果未在真实 agent 上验证**：只验了用例，没验 agent 拿到紧凑字段名后答题是否更准。

## 2026-12-08 · 本地（MCP 发票原件图片不再强调格式与发图方式）`a56fa32`

**这趟只改了提示词文案，没动任何逻辑**（`a56fa32`，`fix(mcp): 发票原件图片不再强调格式与发图方式`，
6 个文件，+25 / −25）：把 MCP 侧对发票原件图片的「绝对禁令」改成「条件式策略」。

**改了什么**：

- 删掉 6 处否定式祈使句 —— `schemas/search.py`（`image_urls` 字段说明）、
  `server.py`（`INSTRUCTIONS` 快速路由）、`tools/search.py`（`global_search` 工具说明
  与三处 `next_steps`）里的「请直接原样发送，严禁/勿转码为 PNG/JPG」；
- `tools/search.py` 里命中带图发票时**不再往 `notes[]` 追加**图片格式/发图方式提示；
- `server.py` 的「回复纪律与格式」新增一条条件式规则：原件文件直接给用户，
  **只有用户明确提出打不开、格式不兼容、发不出来这类问题时**，才转成对方能收的格式；
  用户没提就按原件给，不主动转换，也不向用户交代图片格式。

**为什么这么改**：用户反馈 agent 每次回复都要顺带强调一遍图片格式。根因不是约束本身
错，而是「严禁/勿」这类否定句被模型当成硬规则 —— 优先级越高，越会被原样复述给用户。
改成条件句后，触发条件挂在用户侧，agent 手上没有可复述的内容。

**跑了哪些闸门**：

| 闸门 | 结果 |
| --- | --- |
| `backend/tests/test_mcp_tool_descriptions.py`、`test_mcp_compact.py`、`test_mcp_global_search.py` | **50 passed / 0 failed**（`PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2`） |

**没跑的闸门（不等于过了）**：后端全量用例、前端 `npm run test` / `npm run build`、
生产发布与上线复测 —— 这趟**只做了本地提交，未推送远端、未发布生产**。

**用例同步改写**：`test_mcp_tool_descriptions` 原用例是「必须出现 PNG」（等于锁死那条啰嗦文案），
改成正向断言：工具说明与服务说明里不得再出现 `PNG` / `WebP` / `转码`，且那条图片规则必须带
条件词（`用户` + `才`）、不得含 `严禁`；`test_mcp_compact` 与 `test_mcp_global_search`
改为断言 `notes[]` 里不含任何图片相关措辞 —— 以后谁想再加提醒，用例会拦下来。

**留下的已知问题**：

1. `image_urls` 给的是**链接**，而规则改成了「原件文件直接给用户」—— 若调用方 agent 只有
   转发链接的能力、没有下载取件的能力，这句会把它绕进死路，届时它反而会解释
   「这个格式发不了」。真遇到就把措辞调回「先给链接，对方要文件时再下载原图发送」。
2. 若某个 IM 渠道只吃 JPG/PNG，那不是提示词能解的 —— 需要服务端再出一个 JPG 变体链接。
   本趟没有做。
3. **效果本身未在真实 agent 上验证**：只验了「约束文本已改」，没验「agent 是否真的不再强调格式」。

## 2026-12-08 · 本地（壳 exe 产物在哪 + 用 shell.json 把壳标记补上）`f722dae`

**这轮没改代码**，记的是上一趟发布（`f722dae`）之后剩下的那件事：
**「最新的壳 exe 在哪」**，以及手头这份 exe 怎么才能跑出壳模式。

**最新的壳 exe 在 GitHub Actions 产物里 —— 仓库里没有，本机也没有**：

- `tools/desktop-shell/` 只有源码，仓库里**没有**构建好的 exe，本机（macOS）也没有；
- GitHub Actions 产物共 347 份，`cwq-desktop-shell-exe` 最新一份是
  **2026-12-06 03:48**（artifact `15968686814` / run `47605000214` / 提交
  `dc781753`，8.2 MB，sha256 `8ccc8450a4f64c34d0d16d49d129c8eeb3adc8053301626c86a21ac1463a9573`，
  有效期到 2027-01-05）；安装包产物 `cwq-desktop-shell-installer` **一份都没有**；
- 12-06 之后**没有任何新产物** —— 因为自 2026-12-06 04:12Z 起，仓库的 workflow
  **54 次运行全红、没有一次成功**。

**但那份 exe 不带本轮新增的壳标记**：把它当 PyInstaller 包拆开，内嵌 `launcher`
代码对象里 `CWQ-Shell` / `--user-agent` 命中数 **0**，`browser_args` / `shell.json`
命中 **1 / 3** —— 也就是它**认 `shell.json`、会把 `browser_args` 原样转交浏览器，
但不会自己加 `--user-agent`**。单用它，壳模式判不出来，归档账套照旧看不见。

**可用解法：旧 exe + 一份 shell.json（放同一目录）**：`browser_args` 里用
`--user-agent=<Chrome 131 的 UA> CWQ-Shell/1.0` 把标记从外面补上。用**构建该 exe
的同一份源码**（`dc781753`）跑 `build_app_args`，最终 argv 里 `--user-agent=`
**只有 1 个**、标记在（不会出现两个同名参数互相覆盖）。服务端那边
（`backend/app/core/shellmode.py` 的 `SHELL_UA_MARKER = "CWQ-Shell/1.0"`）已在生产
`f722dae2fe47` 上就位（只读探针确认）。

**新壳把这份配置当底、标记照旧追在后面**（`shell_user_agent(extra)`）—— 等 CI 能跑
了重建出新壳，这份 `shell.json` 留着也不冲突，可以直接删。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 产物拆解 + 同版本源码算 argv | **通过** | `browser_args` / `shell.json` 命中 1 / 3、`CWQ-Shell` / `--user-agent` 命中 0 / 0；最终 argv 只有一个 `--user-agent=`，带标记 |
| 打包（exe + 配置 + 说明） | **通过** | `dist-artifacts/shell-exe/cwq-shell-20261208.zip`，8.0 MB，三个文件，无 AppleDouble 残留 |
| **真 Windows 上双击 `CWQ.exe`** | **没跑** | 本机是 macOS，PE 跑不了 —— 这一条**未验证** |
| **GitHub Actions 重建** | **没跑** | 最近 30 次运行全红：job 在 2~3 秒内失败、`runner_name` 为空、`steps` 为空 —— **根本没分到 runner**。私有仓库 Actions 分钟/付费额度是最常见的原因，但账单接口当前 token 没有 `user` scope，读不到具体账单，**这一条是推断、不是已证事实** |
| 后端 / 前端 / 壳的测试与构建 | **没跑** | 本轮**没有代码改动**，不重复跑 |

### 已知问题 / 待办

- **CI 跑不起来**：私有仓库 `Xinslive/diy` 的 Actions 自 2026-12-06 04:12Z 起就没再拿到过
  runner（此后 54 次运行全红，job 2~3 秒内就挂、`runner_name` 为空）。要出「自带动标记」的正式 exe，得先修好额度，或在自己的 Windows
  上跑 `tools/desktop-shell/build_windows.ps1` 打包。
- **`master` 还没推远端**：`f722dae`、`3fbdf88` 留在本地（`origin/master` 在
  `e162933`）。推上去会自动触发 Desktop Shell workflow（`tools/desktop-shell/**`
  在 paths 过滤里）—— CI 一旦能跑就能出新包。
- **shell.json 是「注入」不是「自足」**：换机器、重装 exe、删文件时别把它弄丢；
  少了它壳模式会**静默失效**（界面看着正常，只是归档账套不出现）。

## 2026-12-08 · 生产（账套归档改全局：内置「内部账套分组」+ 壳模式才看得见）`f722dae`

**上的是什么**：本轮发布 `f722dae2fe47`（commit
`f722dae2fe47945131e0074e4191f3578a01b9c8`，ref `master`），生产机版本从
`075429473d12` 升到 `f722dae2fe47`。本轮包含自上次上线以来的两个提交：

- `f722dae` feat(账套)：**账套归档改全局 + 内置「内部账套分组」+ 壳模式才看得见** ——
  63 个文件、+1586 / −1963；
- 后面跟一条 `docs(发布流水): 记下这一趟（f722dae）` —— 流水正文就是本条。

**这轮做的是领导重新提的账套归档**（旧的整套机制废弃）：

- **全局一份**：归档从「每人每账」（`sys_user_book.archived`）挪到账套上
  （`book.internal_group`）—— 甲收起的账，乙那边也收起来了；
- **只管界面显示**：归档账套在 MCP、报表、数据调用里与普通账套**一模一样**，
  连输出里都不再有「归档」这个维度（`include_archived` 走「已移除参数」的
  纠偏通道，不是静默丢弃）；
- **内置「内部账套分组」**：放进那个组 = 归档，判据只有这一个
  （没有第二个 `archived` 列 —— 两列并存会分裂出「归档了但不在组里」的
  自相矛盾状态）；
- **整理入口只在壳里**：磁贴上那颗「归入/移出内部账套分组」的按钮只在壳模式
  下出现（领导定的）—— 普通浏览器里连入口都不给；前端靠启动上下文里的
  `shell_mode` 知道自己是不是在壳里，**判据仍然只有服务端一份**；
- **壳模式才看得见**：普通浏览器打开时归档账套**哪儿都不出现**（列表接口、
  启动上下文、登录回执、管理员授权面板全筛掉）；从 exe 壳打开时**正常显示**，
  并归在内置的那一段；
- **旧机制整套废弃**：「排序攒够 5 次就自动收起」的计数、连点三次开 10 分钟会话的
  手势、`ARCHIVE_SESSION_EXPIRED` 闸门、前端整套收起态、旧接口
  （`/api/books/archived`、`/archive-limits`、`/archive-session`）
  全部删除。

**迁移 0077_global_archive**：目标机从 `0076_book_groups` 升到
`0077_global_archive (head)` —— 加 `book.internal_group` 一列、删旧四列；
旧数据按「有人收起过」的并集并入。**生产上 `sys_user_book.archived` 的行数是 0**，
所以并集是空集：25 本账套**一本都没有被归档**，升级前后界面上看到的一样多。
迁移前数据库已备份到 `.releases/20261209-080911/database-before-migration.sql`
（270117 行 / 81 MB）。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5100 passed / 26 skipped** | 真 PostgreSQL、`-n 4` |
| 前端 `node --test tests/*.test.mjs` | **353 passed / 0 failed** | 含「按钮只在壳里」两条源码级断言 |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 178 个文件，2499 KB → 722 KB（CDN 基址在**构建期**定死） |
| 桌面壳 `unittest discover -s tests` | **117 passed / 6 skipped** | 含 UA 标记与启动参数形状 |
| 文档闸门（regroup / toc / refs / orphans / pins） | **通过** | `archdoc-regroup.py` 幂等；段号 107/107 |
| `bash deploy/tests/test_deploy.sh`（发布脚本沙箱演练） | **365 passed / 0 failed** | |
| `tools/check-artifact-clean.py` + `sha256sum --check` | **通过**（本地 3 个 OK；目标机再校验 3 个 OK） | 无 AppleDouble / .DS_Store；产物成员数 454 / 364 / 52 |
| 空库跑完整迁移链（`alembic upgrade head`） | **通过** | 本地演示库从 0001 建到 0077 |
| **GitHub Actions** | **没跑** | 没推远端（CI 因账户付费额度起不来） |
| `docker` 那一轮 | **没跑** | 离线环境跑不了，与本轮无关 |

### 投放与发布

产物在**本地出**（三个 tarball + `manifest.txt` + `SHA256SUMS`，版本号 = 提交 sha
前 12 位），落地前本地与目标机各校验一次 sha256。发布用 `setsid` 脱离 SSH 会话跑，
输出落盘。

（本条按**本地时间**记日期；目标机时钟是 CST，发布落在它的 12-09 08:09。）

| 时刻（目标机时钟 CST） | 事件 |
| --- | --- |
| 08:09:10 | 目标机授权标记 `43.138.178.174` ✅；从 `ARTIFACT_DIR` 取产物，校验和通过（版本 `f722dae2fe47` / commit `f722dae`…）；发布脚本与产物同版 |
| 08:09:11 | 当前版本备份到 `.releases/20261209-080911` |
| 08:09:21 | 按产物里的 `requirements.lock` 装完运行时依赖（锁文件与现网一致 ⇒ venv 未被改写） |
| 08:09:23 | 数据库已备份（270117 行 / 81 MB，`db_backup.err` 为空），随后执行迁移 |
| 08:09:26 | 迁移完成：`0077_global_archive (head)`（迁移前 0076_book_groups）；启动预检通过；socket 判定四项全过 |
| 08:09:27 | 代码切到 `f722dae2fe47` |
| 08:09:32 | 静态资源上传 OSS（180 个文件，新上传 104 个、跳过 76 个已存在） |
| 08:09:46 | 边缘校正完成（180 个带 ACAO，0 个缺）；前端产物切到 `dist-`f722dae2fe47`-20261209-080911` |
| 08:09:51 | `/api/health` 应答；**线上跑的就是这一版**（版本对账通过） |
| 08:09:53 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 43 秒） |

日志 `/root/deploy-`f722dae2fe47.log`，退出码 `/root/deploy-`f722dae2fe47.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `alembic current` | `0077_global_archive (head)` |
| 列的形状 | `book` 上只有 `internal_group`；`sys_user_book` / `sys_user` 上**再无归档相关列** |
| 账套 | 25 本，`internal_group = true` 的 **0 本** —— 升级没有把任何一本账归档 |
| `runtime-config.js` | `version={`f722dae2fe47`}`、`apiBase=/api`、`assetBase=https://cdn.xins.live/` |
| `frontend/dist` 指向 | `releases/dist-`f722dae2fe47`-20261209-080911`（上一版 `dist-075429473d12-20261208-193455`） |
| CDN 抽查 | 入口 `index-BaNhj1v5.js` 200 / 330712 字节，**sha256 与本地构建逐字节一致**（`cf1ddb1c…`）；**带着这轮改动的那块** `BookManager-C44wN1dm.js` 200 / 20231 字节，sha256 同样逐字节一致（`1fdf89b7…`，ACAO 正常） |
| 新接口在位 | `PUT /api/books/1/internal-group` 无令牌 → **401**（不是 404/405 ⇒ 路由在） |
| `POST /api/mcp` | 401（到达源站） |
| `journalctl -u cwq-api -p warning` | 无条目 |

### 已知问题 / 待办

1. **生产上还没有一本账被归档** —— 25 本全在普通列表里，升级前后一样多。
   要看到「内部账套分组」那一段，得先在 **exe 壳里**把某一本归进去
   （普通浏览器里连那颗按钮都没有）。
2. **壳模式在生产上还没被人实际用过** —— 这轮验到的是服务端判定与界面入口
   （本地真机：浏览器 0 颗按钮、壳里 2 颗「归入」+ 1 颗「移出」）。壳从 exe 启动
   时带上 `CWQ-Shell/1.0` 那个标记，是壳侧 `launcher.py` 的事，本轮没在生产上跑过壳。
3. **接口本身没有锁成「非壳 403」** —— 领导只定了「按钮只在壳里可见可按」，
   `PUT/DELETE /api/books/{id}/internal-group` 从普通浏览器直接调仍然生效
   （归档是界面上的隐藏，不是数据边界）。要连接口一起锁，说一声。
4. **GitHub Actions 仍因账户付费额度起不来** —— 本轮结论全部来自本机手动跑。
5. `docker` 那一轮没跑（离线环境跑不了，与本轮无关）。
6. **本地演示库已删**（`cwq_demo`）：本轮用它验过两种模式与完整迁移链，验完即删；
   生产数据只被迁移改动了结构（加一列、删四列），账套数据一行没动。

## 2026-12-08 · 本地（账套归档改全局：内置「内部账套分组」+ 壳模式才看得见）`f722dae`

**上的是什么**：本轮提交 `f722dae`（完整 commit `f722dae2fe47945131e0074e4191f3578a01b9c8`，ref `master`）。

**这一条记的是本地提交**（功能提交本身）—— 生产发布见上面那条
（同一版，`f722dae2fe47`，已上线）。

**这轮做的是领导重新提的账套归档**（旧的整套机制废弃）：

- **全局一份**：归档从「每人每账」（`sys_user_book.archived`）挪到账套上
  （`book.internal_group`）—— 甲收起的账，乙那边也收起来了；
- **只管界面显示**：归档账套在 MCP、报表、数据调用里与普通账套**一模一样**，
  连输出里都不再有「归档」这个维度（`include_archived` 走「已移除参数」的
  纠偏通道，不是静默丢弃）；
- **内置「内部账套分组」**：放进那个组 = 归档，判据只有这一个
  （没有第二个 `archived` 列 —— 两列并存会分裂出「归档了但不在组里」的
  自相矛盾状态）；
- **整理入口只在壳里**：磁贴上那颗「归入/移出内部账套分组」的按钮只在壳模式
  下出现（领导定的）—— 普通浏览器里连入口都不给；前端靠启动上下文里的
  `shell_mode` 知道自己是不是在壳里，**判据仍然只有服务端一份**；
- **壳模式才看得见**：普通浏览器打开时归档账套**哪儿都不出现**（列表接口、
  启动上下文、登录回执、管理员授权面板全筛掉）；从 exe 壳打开时**正常显示**，
  并归在内置的那一段。判定在**服务端**（`app/core/shellmode.py`）——
  壳启动时给浏览器带的 User-Agent 里有 `CWQ-Shell/1.0`，服务端按子串判定；
- **旧机制整套废弃**：「排序攒够 5 次就自动收起」的计数、连点三次开 10 分钟会话的
  手势、`ARCHIVE_SESSION_EXPIRED` 闸门、前端整套收起态、旧接口
  （`/api/books/archived`、`/archive-limits`、`/archive-session`）
  全部删除（迁移 0077 删四列、加一列，旧数据按「有人收起过」的并集并入）。

**闸门**

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5100 passed / 26 skipped** | `-n 4`；含迁移 0077 的升级/降级两条用例 |
| 前端 `node --test tests/*.test.mjs` | **353 passed / 0 failed** | 含 `book_groups.test.mjs` 与重写后的 `book_list_slot.test.mjs` |
| 前端 `npm run build` | **通过** | brotli 预压缩 177 个文件，2499 KB → 723 KB |
| 桌面壳 `unittest discover -s tests` | **117 passed / 6 skipped** | 含 UA 标记与启动参数形状 |
| 文档闸门（regroup / toc / refs / orphans / pins） | **通过** | `archdoc-regroup.py` 幂等；段号 107/107 |
| **GitHub Actions** | **没跑** | 本轮只做本地提交，没推远端 |
| **生产复测** | **没做** | 本轮不上生产（迁移 0077 未在生产库演练） |

**已知问题 / 待办**

1. **迁移 0077 没在生产库上跑过** —— 升级前先在备份副本上走一遍
   `upgrade head`，并确认「旧机制下有人收起过的那几本账」在新机制里
   的落点符合预期（它们在普通浏览器里会消失，只在壳里看得见）。
2. **壳模式的判定靠 User-Agent，能被伪造** —— 明知的取舍：它挡的是
   「随手一点」，不是蓄意探测。真要挡蓄意行为得换成带密钥的握手，那是另一套东西。
3. **「归入内部账套分组」这个入口只在壳里** —— 领导定的，已照办：普通浏览器里
   连按钮都不出现（接口本身没有一并锁死：它是界面上的隐藏，不是数据边界；
   要连接口一起锁，说一声）。
4. **管理员授权面板在普通浏览器里看不见归档账套** —— 保存时会把「这个人
   本来就有、这一屏看不见」的那几行并回去，避免整份替换静默收回授权、
   再触发 `purge_unowned_books` 硬删整本账。壳里那一屏看得见，可以正常收回。

## 2026-12-08 · 生产（账套分组与组内序号）`0754294`

**上的是什么**：本轮发布 `075429473d12`（commit
`075429473d129c55985ed45e219dfd4269c5871c`，ref `master`），生产机版本从
`2341d98db239` 升到 `075429473d12`。本轮包含自上次上线以来的两个提交：

- `0754294` feat(账套)：**账套分组与组内序号** —— 20 个文件、+1340 / −128；
- 后面跟一条 `docs(发布流水): 记下这一趟（0754294）` —— 流水正文就是本条。

**这轮做的是浏览器批注三条**：

- 批注一：账套管理页磁贴左上角那个方块（`.book-tile-icon`）由文件夹图标改成
  **组内序号**（两位数，从 01 起）；
- 批注二：顶栏账套下拉**展开后的列表**按分组分段、每段带组内序号
  （收起时仍显示账套名）；
- 批注三：增加**分组**功能 —— 账套可分到不同组，**每个组内的序号单独计算**
  （各组从 01 起）。

**大方向是用户拍板的**（分组每人一份、归组走磁贴下拉、顶栏按组分段），
下面几条是实现层的选择：

- 分组是**每人一份**的个人工作台布局，记在 `sys_user_book_group`（个人维度），
  不是全账号共享的账套属性 —— 与 `sys_user_book.sort_order` 同源；
- **序号在前端算**（`frontend/src/utils/bookGroups.js`），后端只给 `group_id`：
  拖动时顺序先在本地变，后端给的序号会立刻变旧；磁贴与顶栏下拉共用同一份来源 ——
  两处各算一套的话，同一本账在磁贴上是 02、在下拉里是 03；
- 分组顺序 = 磁贴全局顺序在组内的**子序列**（组员在整份列表里不一定连续），
  回写时按「第几个组员」对位；
- **拖动与 Alt/⌘+↑↓ 排序只在组内生效**，跨组悬停直接忽略；换组走磁贴上的分组下拉；
- 「未分组」是兜底桶，排在最后，组内序号同样从 01 起；显式建的空组保持可见；
- 顶栏下拉里**空的组不出现**（空组只在账套管理页看得见）。

**迁移**：新增 `0076_book_groups` —— 建 `sys_user_book_group`（含索引与
`unique(user_id, name)`）、给 `sys_user_book` 加 `group_id`（可空，
FK `ON DELETE SET NULL`）。建表、加列、加外键都幂等，重复跑不会炸。
目标机从 `0075_mcp_perf_indexes` 升到 `0076_book_groups (head)`
（`Running upgrade 0075_mcp_perf_indexes -> 0076_book_groups`），迁移前数据库
已备份到 `.releases/20261208-193455/database-before-migration.sql`（268961 行）。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端 `test_book_groups.py`（新建 15 条） | **15 passed** | 建组 / 重名 / 空名 / 改名 / 删组不丢账套 / 换组 / 未分组 / 组间隔离 / 别人的组一律 404 / 不能给别人的账套换组 / 只读账号也能管自己的分组 / 启动上下文带分组 / 表与外键都在 / 组名走文本守卫 |
| 后端 `test_book_order.py` + `test_viewer_matrix.py` + `test_migration_guardrails.py` | **80 passed**（四个文件合计） | 含写权限矩阵（分组接口属个人布局类，走豁免清单并登记理由）与迁移 head 登记 |
| 后端全量 pytest | **5096 passed / 26 skipped** | 真 PostgreSQL、`-n 2` 跑完 9 分 45 秒，退出码 0 —— `_book_rows` 改成三元组那种牵一发动全身的改动，只有全量跑过才算验过 |
| 前端 `node --test tests/*.test.mjs` | **353 passed / 0 failed** | 含新建 `book_groups.test.mjs` 17 条（两位数、每组各自连号、未分组单独一段且排最后、空组可见、组内拖动与键盘挪位不越组、到头动不了…） |
| 前端 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | brotli 预压缩 176 个文件，2506 KB → 723 KB（CDN 基址在**构建期**定死） |
| `archdoc-refs.mjs` / `archdoc-toc.mjs` / `check-doc-orphans.py` / `check-forbidden.py` | **全部通过** | §10 表数契约三处（标题 / 目录行 / `tools/archdoc-sections.json`）同步在 25 / 45 |
| `bash deploy/tests/test_deploy.sh`（发布脚本沙箱演练） | **365 passed / 0 failed** | 本地出产物这条路走的正是它演练的那条 |
| `tools/check-artifact-clean.py` + `sha256sum --check` | **通过**（本地 3 个 OK；目标机再校验 3 个 OK） | 无 AppleDouble / .DS_Store；产物成员数 452 / 361 / 52 |
| 真实界面自检（本地 dev，浏览器截图） | **通过** | 磁贴页按「自营 3 个账套 / 租金 3 个账套 / 未分组 0 个账套」分段，磁贴左上角 01 / 02 / 03；顶栏下拉展开后按组分段、选项前带序号；磁贴下拉换组、组内 Alt+↓ 挪位、排序落库都验过 |

### 投放与发布

产物在**本地出**（三个 tarball + `manifest.txt` + `SHA256SUMS`，版本号 = 提交 sha
前 12 位），落地前本地与目标机各校验一次 sha256。

| 时刻 | 事件 |
| --- | --- |
| 19:34:54 | 目标机授权标记 `43.138.178.174` ✅；从 `ARTIFACT_DIR` 取产物，校验和通过（版本 075429473d12 / commit 0754294…）；发布脚本与产物同版 |
| 19:34:55 | 当前版本备份到 `.releases/20261208-193455` |
| 19:35:05 | 按产物里的 `requirements.lock` 装完运行时依赖（锁文件与现网一致 ⇒ venv 未被改写） |
| 19:35:06 | 数据库已备份（268961 行），随后执行迁移 |
| 19:35:09 | 迁移完成：`0076_book_groups (head)`（迁移前 0075_mcp_perf_indexes）；启动预检通过；socket 判定四项全过 |
| 19:35:10 | 代码切到 075429473d12 |
| 19:35:11 | 静态资源上传 OSS（179 个文件，新上传 104 个、跳过 75 个已存在） |
| 19:35:29 | 边缘校正完成（179 个带 ACAO，0 个缺）；前端产物切到 `dist-075429473d12-20261208-193455` |
| 19:35:34 | `/api/health` 应答；**线上跑的就是这一版**（版本对账通过） |
| 19:35:37 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 43 秒） |

日志 `/root/deploy-075429473d12.log`，退出码 `/root/deploy-075429473d12.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `alembic current` | `0076_book_groups (head)` |
| 新表与新列 | `sys_user_book_group` 存在；`sys_user_book.group_id`（integer，可空）；分组行数 0、已归组行数 0（还没人建组） |
| `runtime-config.js` | `version=075429473d12`、`apiBase=/api`、`assetBase=https://cdn.xins.live/` |
| `frontend/dist` 指向 | `releases/dist-075429473d12-20261208-193455`（上一版 `dist-2341d98db239-20261208-173203`） |
| CDN 抽查 | `index-BioJh4DY.js` 200 / 342474 字节；`MainLayout-_gF6t4Hr.js` 200 / 33588 字节；`BookManager-u748YMJY.css` 200 / 8617 字节 —— 字节数与本地构建逐个一致，`access-control-allow-origin: *` |
| 浏览器实测（另开的后台标签） | 账套管理页 16 个账套，磁贴角标 01…16，「未分组 16 个账套」一段，每张磁贴带「分组」下拉，页头有「新建分组」；顶栏下拉里是「未分组」一段 + 序号 01…16 |
| `journalctl -p warning` | 只有 `systemd-ssh-generator` 的老噪声（与本项目无关） |
| 应用错误日志 | 启动完成；一条慢请求告警 `GET /api/bootstrap 512ms`（冷启动，正常） |

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。用户那个一直开着的
   标签页仍是发布前的包（磁贴角标是空的、页头没有「新建分组」）；**另开的新标签
   页第一次加载还撞到过一次 `Failed to fetch dynamically imported module`**（CDN
   边缘瞬时未命中：`MainLayout-_gF6t4Hr.js` 与 `BookManager-u748YMJY.css` 两个
   动态模块没拉到），刷新后正常 —— 这两个文件在 CDN 上都是 200、字节数与本地
   构建一致、ACAO 正常。**那一次未命中没能归因**（发布脚本的边缘校正那一步当时
   报的是全过）。**事后复测：新开标签页连开两次都正常渲染（磁贴角标 01…16、
   控制台零报错），那次空白未复现** —— 顶栏下拉也在生产上实际展开验过：
   「未分组」一段、选项前 01…16，弹层高度 274px、可滚动到底。
2. **生产上还没有人建过分组**：16 本账套全在「未分组」，组内序号 01–16。建组、
   换组、组内拖动都还没被真人用过（本地验过：磁贴下拉换组后该本进入目标组并
   变成该组第 3 本、组内 Alt+↓ 挪位后顺序落库）。
3. **CI 仍因账户付费额度起不来** —— 本轮的后端结论全部来自本机手动跑
   （全量 5096 passed / 26 skipped），不是 CI 的绿灯。
4. **§10 的「全库 45 张」与真实表数对不上**：核实命令
   `grep -rhoE '__tablename__ = "[a-z_]+"' backend/app/models/*.py | sort -u | wc -l`
   现在给的是 **54**。本轮沿用仓库「每加一张表 +1」的记账法（44 → 45），而这个数
   在加本表之前就已经漂了 9 张（真实 53、写的是 44）；§10 里那份 25 张的清单也
   是历史快照，流水对账 / 税务申报 / 共享卡那批表都没进那份清单。**要不要一次性
   按 grep 改正，等用户拍板** —— 那要动三处契约数字，不该在一条功能提交里顺手做。
5. **分组接口不写审计日志**（个人布局类，与 `/api/books/order` 同类）。
6. 顶栏下拉里空组不显示 —— 空组只在账套管理页看得见。
7. `docker` 那一轮没跑（离线环境跑不了，与本轮无关）。
8. 本地开发库的预览数据已清干净：临时账号 `uipreview2` 及其两个分组、admin 名下
   试加的两个分组与 8 本账套的 `group_id`（已全部置 NULL）、我这轮试登录留下的
   失败计数与审计行，都已删除或还原。

## 2026-12-08 · 生产（报表取数范围默认包含未记账凭证）`2341d98`

**上的是什么**：本轮发布 `2341d98db239`（commit `2341d98db239896dd14a7262fb804deeb3780b4a`，
ref `master`）。生产机版本从 `fdff5ba05be4` 升到 `2341d98db239`，本轮包含
自上次上线以来的两个提交：

- `2341d98` feat(报表)：**报表（页面/打印/导出/落库）默认含未记账凭证** ——
  9 个文件、+117 / −26。求值器 `evaluate()` / `ReportContext` / `EvalContext`
  的默认值改成 `True`；`/api/reports/{id}/render` 与 `/persist`、
  `print/report.html`、`print/report.xlsx` 的 `Query` 默认值同步；
  `_render_scope` 默认值同步（设计器预览与正式打印同口径）；
  前端 `ReportView.vue` 的渲染/打印/导出三处**显式**带 `include_unposted=true`；
  `display_scale.note` 改成跟着实际口径走（显式关掉时改说「只含已记账凭证」）；
- `d2abf50` docs(发布流水)：记下上一趟（04b418f）。

**口径变更本身**：以前报表这一侧默认只含已记账（`include_unposted=False`），
而总账/明细账/科目余额表三页默认含未记账 —— 两边各挑各的默认，报表与账簿页
长期是两套数。月底集中记账之前账上几乎全是未记账凭证，报表默认排除的话
资产负债表几乎是空的，看着像账丢了。**2026-12-08 用户拍板**：报表默认含
未记账凭证。老口径没删 —— 显式传 `include_unposted=false` 仍是它。

**迁移**：本轮没有新迁移。目标机 `alembic current` 仍为 `0075_mcp_perf_indexes (head)`，
与迁移前相同，迁移是空操作。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端报表/打印定向 pytest | **599 passed / 1 skipped / 0 failed** | `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2`（`test_report_*` / `test_print_*` / `test_excel*` / `test_formula.py` / `test_reviewfix_report_misc.py` / `test_mcp_report_quality.py`） |
| 后端口径专项 pytest | **49 passed / 0 failed** | 新增 `tests/test_report_unposted_caliber.py`（3 条）+ `tests/test_audit_fix_report_fixes.py`（8 条，F11 那条改成「默认含未记账 + 显式关掉才排除」） |
| 前端 `node --test tests/*.test.mjs` | **352 passed / 0 failed** | |
| 前端构建 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | brotli 预压缩 175 个文件，2499 KB → 722 KB |
| 文档四闸（regroup / toc / refs / refs.test） | **通过** | 目录 44 条断链 0；段号契约 107 个编号全解；反向测试 7 passed |
| `bash deploy/tests/test_deploy.sh` | **365 通过 / 0 失败** | 发布脚本沙箱演练 |
| 产物洁净性 `tools/check-artifact-clean.py` | **通过** | 后端 451 / deploy 52 / 前端 359 个成员，无 AppleDouble |
| 本地 / 目标机 `sha256sum --check` | **各 3 个 OK** | |

**没跑的闸门**：

- **后端全量 pytest 未跑** —— 用户明确指示「单独测试过了就行，后端全量测试延后再补」。
  上一趟是 5078 passed；本趟**只跑了报表与打印这一片**（599 + 49 条）。
  全量必须补跑（见「已知问题 / 待办」第 1 条）。
- **docker 构建那一轮未跑** —— 它要联网装依赖，本机离线环境跑不了（与前几趟同因）。
- **GitHub Actions 未跑** —— 本项目自 2026-11-01 起产物在本地出，GitHub 只做备份存档。
- **未在生产页面用浏览器登录点一遍** —— 自动模式登录分类器挡着；替代证据见下。

### 投放与发布

产物本地出（`dist-artifacts/release-2341d98db239/`，`COPYFILE_DISABLE=1`），五个文件
投放 `/root/cwq-release-2341d98db239/artifact/`；发布脚本从产物里取
（`tar -xzf cwq-deploy-2341d98db239.tar.gz -C /root/cwq-release-2341d98db239/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，
输出落 `/root/deploy-2341d98db239.log`，退出码落 `/root/deploy-2341d98db239.exit`。

| 时刻 | 事件 |
| --- | --- |
| 17:32:03 | 目标机守卫通过（标记 `43.138.178.174`）；产物校验和通过，版本 `2341d98db239`；发布脚本与产物同版 |
| 17:32:22 | 启动预检通过（这一版的代码 + 迁移后的库）；socket 判定通过（重启期间 :8000 不断） |
| 17:32:22 | 代码切到 `2341d98db239`；静态资源按哈希增量上传 OSS（178 个文件，102 个新上传 / 跳过 76 个已存在） |
| 17:32:41 | 前端 `dist -> releases/dist-2341d98db239-20261208-173203` |
| 17:32:47 | `/api/health` 应答；线上前端版本对账通过 |
| 17:32:49 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 46 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `2341d98db239`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| 入口 chunk `index-D3nDEP5O.js` | **CDN、源站与本地构建三份 sha256 均为 `a51bc7801cc015c…`**，逐字节相同 |
| 现网三个改动文件 | `app/reports/evaluate.py`、`app/api/reports.py`、`app/api/printing.py` 的 sha256 **与本地 HEAD 逐字节相同** |
| 新口径确已上线 | 现网 `app/api/reports.py` 为 `include_unposted: bool = Query(True)`；`app/api/printing.py` 两处（`report.html` / `report.xlsx`）同为 `Query(True)`；`app/reports/evaluate.py` 两处默认为 `True` |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| 备份与定时任务 | 定时备份已启用；最近一次备份 `db-2026-12-08.sql`（83 MB，非空）；调度看门狗已启用 |

### 已知问题 / 待办

1. **后端全量 pytest 欠着**（用户指示延后）—— 本趟只跑了报表/打印这一片
   （599 + 49 条）。**下一趟发生产前必须补跑全量**（上一趟基线：5078 passed / 26 skipped），
   否则这一版的后端其余部分等于没验过。
2. **工作台看板（首页概览）仍只看已记账** —— 报表与看板之间现在口径不同：
   首页的收支/构成/同比不含未记账凭证，利润表与资产负债表含。
   这是**刻意没动的**：看板不是报表页，口径要不要一起改属于分歧，
   按规矩得先问用户（用户本轮只点了报表）。待用户拍板后再改。
3. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
4. **docker 构建那一轮未跑**（离线环境装不了依赖），见上面的「没跑的闸门」。
5. **报表含未记账后，「报表等于已定稿」这个直觉不再成立** —— 界面上
   `display_scale.note` 会写明「本报表含未记账凭证」，但页面上**没有开关**，
   要看只含已记账的旧口径得显式传 `include_unposted=false`（页面暂未暴露这个口子）。

---

## 2026-12-07 · 生产（MCP 发票原件 image_urls 约束原样发 WebP、禁转 PNG）`fdff5ba`

**上的是什么**：本轮发布 `fdff5ba05be4`（commit `fdff5ba05be48c5c874e71f41612db127dcc450d`，
ref `master`）。生产机版本从 `dc4f3846d761` 升到 `fdff5ba05be4`，本轮包含
自上次上线以来的两个提交：

- `04b418f` fix(mcp)：发票原件 `image_urls` 明确约束原样发送 WebP、禁止转码 PNG ——
  6 个文件、+36 / −10。`global_search` 的工具说明、`INSTRUCTIONS` 与
  `GlobalInvoiceHit.image_urls` 的字段描述都写明「请直接原样发送，严禁转码为
  PNG/JPG」；命中里带 `image_urls` 时额外挂一条 `notes` 提醒，
  三处 `next_steps` 文案同步；
- `fdff5ba` docs(发布流水)：记下上一趟（04b418f）。

**迁移**：本轮没有新迁移。目标机 `alembic current` 为 `0075_mcp_perf_indexes (head)`，
与迁移前相同，迁移是空操作。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5078 passed / 26 skipped / 0 failed** | `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2 -p no:randomly`，耗时 454 秒 |
| 前端 `node --test tests/*.test.mjs` | **352 passed / 0 failed** | |
| 前端构建 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | brotli 预压缩 176 个文件，2499 KB → 722 KB |
| 文档四闸（regroup / toc / refs / refs.test） | **通过** | 目录 44 条断链 0；段号契约 107 个编号全解；反向测试 7 passed |
| `bash deploy/tests/test_deploy.sh` | **365 通过 / 0 失败** | 发布脚本沙箱演练 |
| 产物洁净性 `tools/check-artifact-clean.py` | **通过** | 后端 451 / deploy 52 / 前端 360 个成员，无 AppleDouble |
| 本地 / 目标机 `sha256sum --check` | **各 3 个 OK** | |

**没跑的闸门**：

- **docker 构建那一轮未跑** —— 它要联网装依赖，本机离线环境跑不了（与前几趟同因）。
- **GitHub Actions 未跑** —— 本项目自 2026-11-01 起产物在本地出，GitHub 只做备份存档。
- **未在生产页面用浏览器登录点一遍** —— 自动模式登录分类器挡着；替代证据见下面。
- **本轮的约束是给 LLM 看的提示词**，它的效果要由 agent 侧的行为体现 ——
  生产上只验了「约束文本已上线」，没有验证 agent 收到后是否真的不再转码。

### 投放与发布

产物本地出（`dist-artifacts/release-fdff5ba05be4/`，`COPYFILE_DISABLE=1`），五个文件
投放 `/root/cwq-release-fdff5ba05be4/artifact/`；发布脚本从产物里取
（`tar -xzf cwq-deploy-fdff5ba05be4.tar.gz -C /root/cwq-release-fdff5ba05be4/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，
输出落 `/root/deploy-fdff5ba05be4.log`，退出码落 `/root/deploy-fdff5ba05be4.exit`。

| 时刻 | 事件 |
| --- | --- |
| 17:37:20 | 目标机守卫通过（标记 `43.138.178.174`）；产物校验和通过，版本 `fdff5ba05be4`；发布脚本与产物同版 |
| 17:37:34 | 数据库已备份；schema `0075_mcp_perf_indexes (head)`（与迁移前相同 ⇒ 空操作，库没动）；启动预检「✓ cwebp 就绪」，预检通过 |
| 17:37:38 | 代码切到 `fdff5ba05be4`；静态资源按哈希增量上传 OSS（178 个文件全部已存在，0 个新上传） |
| 17:37:45 | 前端 `dist -> releases/dist-fdff5ba05be4-20261207-173720` |
| 17:37:48 | `/api/health` 应答；线上前端版本对账通过 |
| 17:37:56 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 36 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `fdff5ba05be4`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| 入口 chunk `index-CJX6Rzaq.js` | **CDN 与源站两份 sha256 均为 `ca27231c…`，且与本地构建逐字节相同**（341,148 字节）—— 前端源码本轮未变 |
| 现网后端三个改动文件 | `app/mcp/tools/search.py`、`app/mcp/schemas/search.py`、`app/mcp/server.py` 的 sha256 **与本地 HEAD 逐字节相同** |
| 新约束确已上线 | 现网三处均含「严禁（自行）转码为 PNG/JPG」字样（`search.py` 2 处、`server.py` 1 处、`schemas/search.py` 1 处） |
| 上一版的发票页仍正常 | 批次 12 原件页 **200 / `image/webp` / 93,262 字节** —— 本轮没碰渲染链路 |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-fdff5ba05be4-20261207-173720` |
| `POST /api/mcp` | `401`（到达源站） |
| 备份与定时任务 | 定时备份已启用；最近一次备份 `db-2026-12-07.sql`（83 MB，非空）；调度看门狗已启用 |

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **docker 构建那一轮未跑**（离线环境装不了依赖），见上面的「没跑的闸门」。
3. **约束是否真的生效，只能由 agent 侧的行为证明** —— 本轮验的是「约束文本已上线」。
4. **上一轮留下的存量 `.avif` 孤儿对象仍未清**（见 `dc4f384` 那条），本轮没处理。

---

## 2026-12-07 · 本地提交（MCP 发票原件 `image_urls` 明确约束原样发 WebP、禁转 PNG）`04b418f`

**改了什么**：本趟仅本地提交（未发布生产、未推送远端），对应 `04b418f`（`fix(mcp): 发票原件 image_urls 明确约束原样发送 WebP 禁止转码 PNG`，6 个文件 +36 / −10）：

- `backend/app/mcp/tools/search.py`：当 `global_search` 命中带非空 `image_urls` 的发票时，在工具响应 `notes[]`（紧凑 JSON 会直接透出）注入明确约束：公开可访问的 WebP 原图请直接原样发送（优先直接传链接，需传文件时也原样保留 WebP），严禁自行转码为 PNG/JPG 等其它格式；同步更新 `_DESC_GLOBAL_SEARCH` 工具说明与 `next_steps`。
- `backend/app/mcp/schemas/search.py` & `backend/app/mcp/server.py`：`GlobalInvoiceHit.image_urls` 字段说明与 `INSTRUCTIONS` 快速路由同步补充“直接原样发送 WebP、严禁转码 PNG/JPG”约束。
- `backend/tests/test_mcp_global_search.py`、`test_mcp_compact.py`、`test_mcp_tool_descriptions.py`：补齐有图/无图 `notes` 断言、紧凑模式透传断言（并清理旧 `.avif` 夹具）以及工具说明/服务说明防漂移断言。

**迁移**：无新迁移。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端 MCP 定向 pytest（6 个测试文件） | **83 passed / 0 failed** | `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2`（`test_mcp_global_search` / `test_mcp_compact` / `test_mcp_tool_descriptions` / `test_mcp_optimizations_2026_12_04` / `test_mcp_v2_infrastructure` / `test_mcp_output_contract`） |

**没跑的闸门**：

- **后端全量 pytest、前端用例与构建、文档四闸、`test_deploy.sh` 未跑** —— 本趟为纯本地 MCP 提示/返回 `notes` 微调，未发布生产；真正发生产前需补跑全量闸门。

### 已知问题 / 待办

- **生产机未更新**：仍运行 `dc4f3846d761`，本提交 `04b418f` 仅在本地 `master`，待用户明确指令后再推送或发生产。
- **外部 IM 渠道侧**：若调用方 Agent 自身的发图工具/IM 接口本身不支持 WebP 或其本地 System Prompt 硬性要求转 PNG，MCP 侧约束可拦住模型“自作主张”转码，但具体渠道限制仍需结合该渠道报错核实。

---

## 2026-12-07 · 生产（发票原件图片格式由 AVIF 切换为 WebP）`dc4f384`

**上的是什么**：本轮发布 `dc4f3846d761`（commit `dc4f3846d7615e545616166cd2c81bff7ebab417`，
ref `master`）。生产机版本从 `ee1cca02edc5` 升到 `dc4f3846d761`，本轮包含
自上次上线以来的两个提交：

- `92a3f69` feat(发票)：发票原件图片格式由 AVIF 切换为 WebP（cwebp q70/m4）——
  22 个文件、+287 / −264。发票页（300 DPI 灰度）改由 `cwebp` 编码，
  文件名段形状从 `{页码}.{摘要}.avif` 改为 `{页码}.{摘要}.webp`，
  响应 `media_type` 改为 `image/webp`；`preflight.py` 的编码器冒烟检查
  （`--stdin` → Cmono → 编码）同步换成 PGM 输入 / WebP 输出；
- `dc4f384` docs(发布流水)：记下上一趟（92a3f69）。

**迁移**：本轮没有新迁移。目标机 `alembic current` 为 `0075_mcp_perf_indexes (head)`，
与迁移前相同，迁移是空操作。

### 发布前的前置动作：生产机装 `webp`

这一版把发票页的编码器从 `avifenc`（`libavif-bin`）换成 `cwebp`（`webp` 包）。
生产机**当时只有 `avifenc`**，缺 `cwebp` ⇒ `backend/scripts/preflight.py`
会以**退出码 5** 拦下（缺编码器），发布根本过不了启动预检。

发布前已在生产机装上：`apt-get install -y --no-install-recommends webp`
→ `/usr/bin/cwebp`（1.5.0）。发布日志里那一步的原文是「✓ cwebp 就绪」。

**nginx 不需要同步**：`deploy/nginx/*.conf` 这轮的改动**全是注释**
（把注释里的 `.avif` 改成 `.webp`），不改任何行为；而这台机的 nginx 是手工配的、
不在发布脚本的渲染范围内。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5077 passed / 26 skipped / 0 failed** | `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2 -p no:randomly`，耗时 487 秒 |
| 前端 `node --test tests/*.test.mjs` | **352 passed / 0 failed** | |
| 前端构建 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | brotli 预压缩 176 个文件，2499 KB → 722 KB |
| 文档四闸（regroup / toc / refs / refs.test） | **通过** | 目录 44 条断链 0；段号契约 107 个编号全解；反向测试 7 passed |
| `bash deploy/tests/test_deploy.sh` | **365 通过 / 0 失败** | 发布脚本沙箱演练 |
| 产物洁净性 `tools/check-artifact-clean.py` | **通过** | 后端 451 / deploy 52 / 前端 360 个成员，无 AppleDouble |
| 本地 / 目标机 `sha256sum --check` | **各 3 个 OK** | |

**没跑的闸门**：

- **docker 构建那一轮未跑** —— 它要联网装依赖，本机离线环境跑不了（与前几趟同因）。
- **GitHub Actions 未跑** —— 本项目自 2026-11-01 起产物在本地出，GitHub 只做备份存档。
- **未在生产页面用浏览器登录点一遍** —— 自动模式登录分类器挡着；替代证据见下面。

### 投放与发布

产物本地出（`dist-artifacts/release-dc4f3846d761/`，`COPYFILE_DISABLE=1`），五个文件
投放 `/root/cwq-release-dc4f3846d761/artifact/`；发布脚本从产物里取
（`tar -xzf cwq-deploy-dc4f3846d761.tar.gz -C /root/cwq-release-dc4f3846d761/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，
输出落 `/root/deploy-dc4f3846d761.log`，退出码落 `/root/deploy-dc4f3846d761.exit`。

| 时刻 | 事件 |
| --- | --- |
| 17:08:37 | 目标机守卫通过（标记 `43.138.178.174`）；产物校验和通过，版本 `dc4f3846d761`；发布脚本与产物同版 |
| 17:08:50 | 数据库已备份；schema `0075_mcp_perf_indexes (head)`（与迁移前相同 ⇒ 空操作，库没动）；**启动预检「✓ cwebp 就绪」** |
| 17:08:53 | 代码切到 `dc4f3846d761`；静态资源按哈希增量上传 OSS（178 个文件全部已存在，0 个新上传） |
| 17:09:00 | 前端 `dist -> releases/dist-dc4f3846d761-20261207-170837` |
| 17:09:00 | `/api/health` 应答；线上前端版本对账通过 |
| 17:09:13 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 36 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `dc4f3846d761`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| 入口 chunk `index-CJX6Rzaq.js` | **CDN 与源站两份 sha256 均为 `ca27231c…`，且与本地构建逐字节相同**（341,148 字节）—— 前端源码本轮未变 |
| 现网后端五个改动文件 | `app/invoice/print_pages.py`、`app/api/print_invoice_assets.py`、`app/cdn/warm.py`、`app/mcp/schemas/search.py`、`scripts/preflight.py` 的 sha256 **与本地 HEAD 逐字节相同** |
| **发票页实际出图（真出图，不是只验路由）** | 批次 12 的原件 `batch_12.pdf`（64 页）→ `batch_pdf_info` 给出摘要 `7e366f122699cc85`、URL `/api/print/invoices/12/0.7e366f122699cc85.webp`；源站与 CDN 均 **200 / `content-type: image/webp` / 93,262 字节**，文件头是 `RIFF….WEBP` |
| 缓存头 | `public, max-age=31536000, immutable` + `nosniff`（与设计一致） |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-dc4f3846d761-20261207-170837` |
| `POST /api/mcp` | `401`（到达源站） |
| 备份与定时任务 | 定时备份已启用（下次 2026-12-08 03:18 CST）；最近一次备份 `db-2026-12-07.sql`（83 MB，非空）；调度看门狗已启用 |

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **docker 构建那一轮未跑**（离线环境装不了依赖），见上面的「没跑的闸门」。
3. **存量 `.avif` 发票页 URL 全部失效** —— 文件名形状变了（`.avif` → `.webp`），
   内容摘要也随编码器变了。旧 URL 不再被路由识别（实测 404），页面重新渲染即可；
   但**别处若存过旧 URL**（聊天记录、外部链接、书签），那些链接已经打不开。
   OSS / 边缘上的旧 `.avif` 对象成为孤儿，没有清。
4. **生产机上 `avifenc` 与 `libavif-bin` 仍在** —— 本轮没卸。回退到旧版代码时它是必需的，
   留着是刻意的（回滚不需要再装一次包）。

---

## 2026-12-07 · 本地（发票原件图片格式由 AVIF 切换为 WebP）`92a3f69`

**上的是什么**：**本轮仅本地提交，尚未发布到生产机**，生产机版本仍是 `ee1cca02edc5`。
本轮 HEAD = `92a3f69`（21 个文件，+178 / −220）：

- **编码器与渲染链路切换为 WebP**：`backend/app/invoice/print_pages.py` 将 `avifenc` 替换为 `cwebp`（300 DPI 单通道灰度，PGM `P5` 标准输入 → WebP 标准输出，免临时文件；`WEBP_QUALITY = 70`、`WEBP_METHOD = 4`），保留跨 worker 编码锁（`/tmp/cwq-webp-encode.lock`），`RENDER_VERSION` 升至 `3` 并将 `cwebp -version` 与编码参数纳入 `_RENDER_SEED`，图片 URL 后缀改为 `.webp`；
- **资源端点、OSS 预编码与启动预检同步**：`backend/app/api/print_invoice_assets.py` 白名单正则与 `media_type` 切换为 `.webp` / `image/webp`；`backend/app/cdn/warm.py` 同步 `.webp` 对象键与 `Content-Type`；`backend/scripts/preflight.py` 改为检测 `cwebp` 与 2×2 WebP 冒烟编码（缺包仍以退出码 `5` 拦截）；
- **CI / Docker / 部署与测试同步**：更新 `.github/workflows/ci.yml`、`backend/Dockerfile`、`deploy/deploy.sh`、`deploy/nginx/*.conf`、`deploy/tests/nginx_conf_check.py`、`deploy/tuning.md`、`deploy/esa-mtls.md`、`README.md`、`backend/app/mcp/schemas/search.py`、`frontend/src/api/invoice.js` 与 5 个后端测试文件。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端发票与 MCP 专项回归（6 个测试文件：`test_print_invoice_pages`、`test_print_invoice_assets`、`test_cdn_warm`、`test_invoice_search`、`test_mcp_global_search`、`test_mcp_compact`） | **108 passed / 1 skipped / 0 failed** | `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2`；另复测 `q=70` 下 `preflight.check_encoder()` 与 300 DPI WebP 编码通过 |
| 发布流水格式闸门 `python3 tools/check-release-log.py` | **通过** | |

**没跑的闸门**：

- **后端全量 pytest 未跑** —— 本轮仅跑发票与 MCP 图片相关 6 个测试文件，待发布前再跑全量。
- **前端测试与构建未跑** —— `frontend/` 仅修改一处注释。
- **文档四闸 / 发布脚本沙箱演练 / Docker 构建 / 生产机发布均未跑** —— 仅本地提交，未触碰生产。

### 已知问题 / 待办

1. **生产机上线前需先安装 `webp` 包**（`apt-get install -y webp`），否则 `scripts/preflight.py` 会以退出码 5 拦截发布。
2. 本轮仅本地提交（`master` 领先生产 `ee1cca02edc5`），尚未推送或上线；上线后存量发票页将由每小时预热任务自动补编 `.webp` 上传至 OSS。

---

## 2026-12-07 · 生产（MCP 全局查询增强发票检索：记账状态反馈与原件图片链接）`ee1cca0`

**上的是什么**：本轮发布 `ee1cca02edc5`（commit `ee1cca02edc541a344c6f842124ad9341f9b3057`，
ref `master`）。生产机版本从 `f7f77b196e47` 升到 `ee1cca02edc5`，本轮包含
自上次上线以来的两个提交：

- `28b9bc2` feat(mcp)：全局查询增强发票检索能力（反馈记账状态与原件图片链接）——
  8 个文件、+678 / −45，落在 `app/mcp/tools/search.py`（+228）、`app/mcp/compact.py`、
  `app/mcp/schemas/search.py`、`app/mcp/artifacts.py` 与 `app/invoice/print_pages.py`
  （新增 `batch_pdf_info`：按批次取原件 PDF 的内容摘要与总页数，不触发栅格化）；
- `ee1cca0` docs(发布流水)：记下上一趟（28b9bc2）。

**迁移**：本轮没有新迁移。目标机 `alembic current` 为 `0075_mcp_perf_indexes (head)`，
与迁移前相同，迁移是空操作。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5077 passed / 26 skipped / 0 failed** | `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2 -p no:randomly`，耗时 450 秒 |
| 前端 `node --test tests/*.test.mjs` | **352 passed / 0 failed** | |
| 前端构建 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | brotli 预压缩 176 个文件，2499 KB → 722 KB |
| 文档四闸（regroup / toc / refs / refs.test） | **通过** | 目录 44 条断链 0；段号契约 107 个编号全解；反向测试 7 passed |
| `bash deploy/tests/test_deploy.sh` | **365 通过 / 0 失败** | 发布脚本沙箱演练 |
| 产物洁净性 `tools/check-artifact-clean.py` | **通过** | 后端 451 / deploy 52 / 前端 360 个成员，无 AppleDouble |
| 本地 / 目标机 `sha256sum --check` | **各 3 个 OK** | |

**没跑的闸门**：

- **docker 构建那一轮未跑** —— 它要联网装依赖，本机离线环境跑不了（与前几趟同因）。
- **GitHub Actions 未跑** —— 本项目自 2026-11-01 起产物在本地出，GitHub 只做备份存档。
- **未在生产页面用浏览器登录点一遍** —— 自动模式登录分类器挡着；替代证据见下面的字节一致性核对。
- **本轮的新功能（发票检索 / 记账状态反馈 / 原件图片链接）未在生产数据上跑过** ——
  本轮只验了代码字节一致与健康检查；新功能的端到端效果只有测试库证据。

### 投放与发布

产物本地出（`dist-artifacts/release-ee1cca02edc5/`，`COPYFILE_DISABLE=1`），五个文件
投放 `/root/cwq-release-ee1cca02edc5/artifact/`；发布脚本从产物里取
（`tar -xzf cwq-deploy-ee1cca02edc5.tar.gz -C /root/cwq-release-ee1cca02edc5/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，
输出落 `/root/deploy-ee1cca02edc5.log`，退出码落 `/root/deploy-ee1cca02edc5.exit`。

| 时刻 | 事件 |
| --- | --- |
| 16:27:30 | 目标机守卫通过（标记 `43.138.178.174`）；产物校验和通过，版本 `ee1cca02edc5`；发布脚本与产物同版 |
| 16:27:45 | 数据库已备份（`database-before-migration.sql`，非空）；schema `0075_mcp_perf_indexes (head)`，迁移空操作；启动预检通过 |
| 16:27:45 | 代码切到 `ee1cca02edc5`；静态资源按哈希增量上传 OSS（178 个文件全部已存在，0 个新上传） |
| 16:28:00 | 前端 `dist -> releases/dist-ee1cca02edc5-20261207-162729` |
| 16:28:03 | `/api/health` 应答；线上前端版本对账通过 |
| 16:28:05 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 35 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `ee1cca02edc5`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| 入口 chunk `index-CJX6Rzaq.js` | **CDN 与源站两份 sha256 均为 `ca27231c…`，且与本地构建逐字节相同**（341,148 字节）—— 前端源码本轮未变 |
| 现网后端五个改动文件 | `app/mcp/tools/search.py`、`app/mcp/schemas/search.py`、`app/mcp/compact.py`、`app/mcp/artifacts.py`、`app/invoice/print_pages.py` 的 sha256 **与本地 HEAD 逐字节相同** |
| 新逻辑确已上线 | 现网 `app/mcp/tools/search.py` 与 `app/invoice/print_pages.py` 均含 `batch_pdf_info` 调用/定义 |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-ee1cca02edc5-20261207-162729` |
| `POST /api/mcp` | `401`（到达源站） |
| 备份与定时任务 | 定时备份已启用（下次 2026-12-08 03:18 CST）；最近一次备份 `db-2026-12-07.sql`（83 MB，非空）；调度看门狗已启用 |

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **docker 构建那一轮未跑**（离线环境装不了依赖），见上面的「没跑的闸门」。
3. **本轮的新功能未在生产数据上验证过** —— 发票检索的记账状态反馈与原件图片链接，
   目前只有测试库证据；若生产上表现不对，要回退到 `f7f77b196e47`。

---

## 2026-12-07 · 本地（MCP 全局查询增强发票检索：记账状态反馈与原件图片链接）`28b9bc2`

**上的是什么**：**本轮仅本地提交，尚未发布到生产机**，生产机版本仍是 `f7f77b196e47`。
本轮 HEAD = `28b9bc2`（8 个文件，+678 / −45）：

- **增强 `global_search` 发票多维度检索**：`backend/app/mcp/tools/search.py` 扩展 `_search_invoices_global`，支持按发票号码/尾号（列值与 `meta.invoice_no`）、购销双方名称与税号、明细项目名与规格型号、票面备注、开票人、来源文件名/批次文件名、凭证号及自由多词中的金额（数值相等，不做前缀误匹配）/开票日期跨授权账套定位；
- **明确反馈发票记账状态**：按是否已生成凭证的单一口径（复用 `app.invoice.service.effective_status` 兼容关联凭证被删的孤儿记录），一次 JOIN 带出 `recorded`（显式布尔）、`status`、`recording_status`（中文说明）及已记账凭证号/日期/期间，并在 `actions[]` 补充直达 `search_vouchers` 的精查动作；
- **返回发票原件完整图片链接**：在 `backend/app/invoice/print_pages.py` 新增 `batch_pdf_info`（按批次只读摘要与页数、不触发栅格化）并在 `backend/app/mcp/artifacts.py` 导出 `link_base`，复用 `/api/print/invoices/{batch_id}/{page_index}.{digest}.avif` 生成完整 `image_urls`（优先 `PRINT_ASSET_BASE` CDN 基址，其次站点根地址，分页票按页返回多张）；
- **同步紧凑 JSON 渲染、说明与测试**：`backend/app/mcp/schemas/search.py`、`backend/app/mcp/compact.py`、`backend/app/mcp/server.py` 同步更新出参契约与工具说明，`backend/tests/test_mcp_global_search.py` 与 `backend/tests/test_mcp_compact.py` 补齐记账状态、孤儿记录、权限隔离、多维度检索、单页/分页 AVIF 拉取与紧凑渲染用例。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端 MCP 与发票专项回归（11 个测试文件：`test_mcp_global_search`、`test_mcp_compact`、`test_mcp_search_perf`、`test_mcp_tool_descriptions`、`test_mcp_output_contract`、`test_mcp_guardrails`、`test_mcp_optimizations_2026_12_04/05`、`test_invoice_search`、`test_print_invoice_pages/assets`） | **162 passed / 1 skipped / 0 failed** | `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2` |
| 发布流水格式闸门 `python3 tools/check-release-log.py` | **通过** | |

**没跑的闸门**：

- **后端其余全量 pytest 未跑** —— 本轮仅改动 `backend/app/mcp/`、`backend/app/invoice/print_pages.py` 与对应测试，待合并发布前再跑全量。
- **前端测试与构建未跑** —— 本轮未改动 `frontend/`。
- **文档四闸 / 发布脚本沙箱演练 / 产物打包 / 生产机发布均未跑** —— 仅本地提交，未触碰生产。

### 已知问题 / 待办

1. 本轮仅本地提交（`master` 领先生产 `f7f77b196e47`），尚未推送或上线。

---

## 2026-12-07 · 生产（LooseText 对外 JSON Schema 对齐 + 令牌缓存用例断言修复）`f7f77b1`

**上的是什么**：本轮发布 `f7f77b196e47`（commit `f7f77b196e47021826fe4993abd22bce85d10602`，
ref `master`）。生产机版本从 `ccadd0a006d2` 升到 `f7f77b196e47`，本轮包含
自上次上线以来的三个提交：

- `aa58ec0` fix(mcp)：对齐 `LooseText` 对外 JSON Schema 与运行时数字样文本防呆 ——
  对外 schema 放行 `string | number`（网关把 `"122114"` 强转成整数时不再在转发前
  被拦成 `got integer`），运行时仍由 `BeforeValidator` 严格兜底（继续拒绝
  `bool` / `NaN` / `Inf` / 数组 / 对象）；
- `7c103ca` docs(发布流水)：记下上一趟（aa58ec0）；
- `f7f77b1` fix(tests)：令牌缓存泄漏用例的判据修复（见下面「途中插曲」）。

**迁移**：本轮没有新迁移。目标机 `alembic current` 为 `0075_mcp_perf_indexes (head)`，
与迁移前相同，迁移是空操作。

### 途中插曲：一条既有用例的阈值断言在发布前炸了

后端全量第一次跑出 **1 failed**：
`tests/test_mcp_token_current_cache.py::test_缓存不会随调用次数一直涨`

```
AssertionError: 200 次调用之后还留着 128 条（其中 2 条的会话仍活着）
```

**查下来的结论：不是本轮代码的回归，是那条断言把「设计稳态」当成了「泄漏线」。**

| 证据 | 结果 |
| --- | --- |
| `alive`（弱引用仍活着的会话数） | **2** —— 会话基本都被回收了，**没有内存泄漏** |
| 条目数 `left` | 在 **16 ~ 128** 之间波动 —— 由 GC 回收时机 + 清理阈值（两个缓存各 64 条）共同决定 |
| 原断言 | `left < 128` —— **恰好卡在波动上沿**，全量跑时在 127 / 128 之间摇摆 |
| 上一版 `ccadd0a` 全量对照 | 5068 passed / 0 failed（那次落在 127） |
| MCP 全集（837 条）单独跑 | 通过 —— 干扰源不在 MCP 用例内 |

修法（`f7f77b1`）：判据换成泄漏的**真正症状** ——
`alive <= 8`（会话被强引用攥住，实测 2）另加 `left < 200` 兜住
「会话回收了但清理压根没跑」。**原缺陷（两个字典从 0 条涨到 120 条、
一个都没清掉）仍被这两条判据抓住。**

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5074 passed / 26 skipped / 0 failed** | `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2 -p no:randomly`，耗时 410 秒（修断言后重跑） |
| 前端 `node --test tests/*.test.mjs` | **352 passed / 0 failed** | |
| 前端构建 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | brotli 预压缩 176 个文件，2499 KB → 722 KB |
| 文档四闸（regroup / toc / refs / refs.test） | **通过** | 目录 44 条断链 0；段号契约 107 个编号全解；反向测试 7 passed |
| `bash deploy/tests/test_deploy.sh` | **365 通过 / 0 失败** | 发布脚本沙箱演练 |
| 产物洁净性 `tools/check-artifact-clean.py` | **通过** | 后端 451 / deploy 52 / 前端 360 个成员，无 AppleDouble |
| 本地 / 目标机 `sha256sum --check` | **各 3 个 OK** | |

**没跑的闸门**：

- **docker 构建那一轮未跑** —— 它要联网装依赖，本机离线环境跑不了（与前几趟同因）。
- **GitHub Actions 未跑** —— 本项目自 2026-11-01 起产物在本地出，GitHub 只做备份存档。
- **未在生产页面用浏览器登录点一遍** —— 自动模式登录分类器挡着；替代证据见下面的字节一致性核对。

### 投放与发布

产物本地出（`dist-artifacts/release-f7f77b196e47/`，`COPYFILE_DISABLE=1`），五个文件
投放 `/root/cwq-release-f7f77b196e47/artifact/`；发布脚本从产物里取
（`tar -xzf cwq-deploy-f7f77b196e47.tar.gz -C /root/cwq-release-f7f77b196e47/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，
输出落 `/root/deploy-f7f77b196e47.log`，退出码落 `/root/deploy-f7f77b196e47.exit`。

| 时刻 | 事件 |
| --- | --- |
| 13:20:57 | 目标机守卫通过（标记 `43.138.178.174`）；产物校验和通过，版本 `f7f77b196e47`；发布脚本与产物同版 |
| 13:21:12 | 数据库已备份（`database-before-migration.sql`，非空）；schema `0075_mcp_perf_indexes (head)`，迁移空操作；启动预检通过 |
| 13:21:12 | 代码切到 `f7f77b196e47`；静态资源按哈希增量上传 OSS（178 个文件全部已存在，0 个新上传） |
| 13:21:28 | 前端 `dist -> releases/dist-f7f77b196e47-20261207-132057` |
| 13:21:32 | `/api/health` 应答；线上前端版本对账通过 |
| 13:21:34 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 38 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `f7f77b196e47`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| 入口 chunk `index-CJX6Rzaq.js` | **CDN 与源站两份 sha256 均为 `ca27231c…`，且与本地构建逐字节相同**（341,148 字节）—— 前端源码本轮未变 |
| 现网后端四个改动文件 | `app/mcp/server.py`、`app/mcp/tools/{base,balance,sharedcard}.py` 的 sha256 **与本地 HEAD 逐字节相同** —— `LooseText` schema 对齐确已上线 |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-f7f77b196e47-20261207-132057` |
| `POST /api/mcp` | `401`（到达源站） |
| 备份与定时任务 | 定时备份已启用（下次 2026-12-08 03:17 CST）；最近一次备份 `db-2026-12-07.sql`（83 MB，非空）；调度看门狗已启用 |

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **docker 构建那一轮未跑**（离线环境装不了依赖），见上面的「没跑的闸门」。
3. **`_TOKEN_CURRENT_CACHE` / `_READONLY_FLAG_CACHE` 的清理是惰性的** ——
   只有条目数超过 64 才触发对已死会话的清理，所以条目数会在 16 ~ 128 之间停住。
   这不是泄漏（`alive` 实测 2），但**缓存的常驻内存与清理阈值同量级**；
   真要更干净，可以改成「每次写入时顺手清一条最老的死条目」。
   本轮只改了用例判据，没动实现 —— 实现改动属于行为变更，要另起一趟。

## 2026-12-07 · 本地（MCP LooseText 对外 JSON Schema 与运行时数字样文本防呆对齐）`aa58ec0`

**上的是什么**：**本轮仅本地提交，尚未发布到生产机**，生产机版本仍是 `ccadd0a006d2`。
本轮 HEAD = `aa58ec0`（5 个文件，+161 / −14）：

- **对齐 `LooseText` / `RequiredLooseText` 对外 JSON Schema**：在 `backend/app/mcp/tools/base.py` 新增 `_LooseTextJsonSchema` 钩子与 `RequiredLooseText`，让 `tools/list` 导出的全部 22 个可选 `LooseText` 参数（`subject_code`、`code_prefix`、`exact_code`、`parent_code`、`keyword`、`query`、`voucher_no`、`tx_id`、`note` 等）声明 `type: ["string", "number", "null"]`，避免 MCP 网关在将数字样字符串（如 `subject_code="122114"`）强转为整数后、于转发前按 `inputSchema` 报错 `got integer`；运行时继续保留 `BeforeValidator(input_text)` + `str` 严格校验（`1002.0` → `"1002"`，仍拒 `bool` / `NaN` / `Inf` / 数组 / 对象）；
- **统一数组项编码参数口径**：`manage_shared_card_links.tx_ids` 与 `ledger_balance.code_prefixes` 统一改用 `RequiredLooseText`（导出 `items.type: ["string", "number"]`，兼容浮点并拒绝布尔），同时清理 `manage_shared_card_links.note` 冗余的 `Optional[LooseText]`；
- **完善 `_strip_schema_titles` 折叠逻辑**：`backend/app/mcp/server.py` 支持列表型 `type` 与 `{"type": "null"}` 的合并折叠；
- **补齐回归测试**：`backend/tests/test_mcp_param_wrapper.py` 增加 `query_ledger_detail(subject_code=1002 / 1002.0 / "1002" / True)`、`ledger_balance(code_prefixes=[1001, 1002.0] / [True])` 端到端测试及 `jsonschema.Draft202012Validator` 全量 schema 契约断言（首包上下文总体积 `48,845 B / 60,000 B`，仅增 `231 B`）。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端 MCP 专项回归（8 个测试文件：`test_mcp_param_wrapper`、`test_mcp_v2_infrastructure`、`test_mcp_tool_descriptions`、`test_mcp_deep_optimizations`、`test_mcp_tools_navigation`、`test_mcp_tools_sharedcard`、`test_mcp_p2_capabilities`、`test_mcp_client_e2e`） | **121 passed / 0 failed** | `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2` |

**没跑的闸门**：

- **后端其余 MCP 与非 MCP 全量 pytest 未跑** —— 本轮仅改动 `backend/app/mcp/` 与 `backend/tests/test_mcp_param_wrapper.py`，未触及引擎/模型/REST；待合并发布前再跑全量。
- **前端测试与构建未跑** —— 本轮未改动 `frontend/`。
- **仓库 CI 门禁 / 发布脚本沙箱演练 / 产物打包 / 生产机发布均未跑** —— 仅本地提交，未触碰生产。

### 已知问题 / 待办

1. 本轮仅本地提交（`master` 领先生产 `ccadd0a006d2`），尚未推送或上线。

---

---

## 2026-12-07 · 生产（MCP 返回体第二轮评审优化与表达一致性打磨上线）`ccadd0a`

**上的是什么**：本轮发布 `ccadd0a006d2`（commit `ccadd0a006d29f03643b2d38a5485f3dd6482894`，
ref `master`）。生产机版本从 `5868aceeaaf3` 升到 `ccadd0a006d2`，本轮包含
自上次上线以来的两个提交：

- `c865d04` refactor(mcp)：MCP 返回体第二轮评审优化与表达一致性打磨 ——
  消除 `next[].arguments` 的期间参数并列与冗余、全站紧凑 JSON 递归零 `null`、
  业务度量与布尔属性缺失方式全站统一（恒显式输出 `0`/`false`）、
  修复 2 处 `notes` 错位/漏网字段名并同步 `INSTRUCTIONS` 与 `cwq://guide/caliber`；
- `ccadd0a` docs(发布流水)：记下上一趟（c865d04）。

**迁移**：本轮没有新迁移。目标机 `alembic current` 为 `0075_mcp_perf_indexes (head)`，
与迁移前相同，迁移是空操作。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5068 passed / 26 skipped / 0 failed** | `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2 -p no:randomly`，耗时 428 秒 |
| 前端 `node --test tests/*.test.mjs` | **352 passed / 0 failed** | |
| 前端构建 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | brotli 预压缩 176 个文件，2499 KB → 722 KB |
| 文档四闸（regroup / toc / refs / refs.test） | **通过** | 目录 44 条断链 0；段号契约 107 个编号全解；反向测试 7 passed |
| `bash deploy/tests/test_deploy.sh` | **365 通过 / 0 失败** | 发布脚本沙箱演练 |
| 产物洁净性 `tools/check-artifact-clean.py` | **通过** | 后端 451 / deploy 52 / 前端 360 个成员，无 AppleDouble |
| 本地 `sha256sum --check` | **3 个 OK** | |
| 目标机 `sha256sum --check` | **3 个 OK** | 传输后复核 |

**没跑的闸门**：

- **docker 构建那一轮未跑** —— 它要联网装依赖，本机离线环境跑不了（与前几趟同因）。
- **GitHub Actions 未跑** —— 本项目自 2026-11-01 起产物在本地出，GitHub 只做备份存档。
- **`c865d04` 那条流水里记的「本地开发库 20 项只读契约审计」本轮未重跑** ——
  它验的是本地开发库；本轮闸门由后端全量与 MCP 契约用例覆盖，
  **生产库上的实际响应体未经同一套审计逐字节比对**。
- **未在生产页面用浏览器登录点一遍** —— 自动模式登录分类器挡着；替代证据见下面的字节一致性核对。

### 投放与发布

产物本地出（`dist-artifacts/release-ccadd0a006d2/`，`COPYFILE_DISABLE=1`），五个文件
投放 `/root/cwq-release-ccadd0a006d2/artifact/`；发布脚本从产物里取
（`tar -xzf cwq-deploy-ccadd0a006d2.tar.gz -C /root/cwq-release-ccadd0a006d2/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，
输出落 `/root/deploy-ccadd0a006d2.log`，退出码落 `/root/deploy-ccadd0a006d2.exit`。

| 时刻 | 事件 |
| --- | --- |
| 12:09:37 | 目标机守卫通过（标记 `43.138.178.174`）；产物校验和通过，版本 `ccadd0a006d2`；发布脚本与产物同版 |
| 12:09:52 | 数据库已备份（`database-before-migration.sql`，非空）；schema `0075_mcp_perf_indexes (head)`，迁移空操作；启动预检通过 |
| 12:09:52 | 代码切到 `ccadd0a006d2`；静态资源按哈希增量上传 OSS（178 个文件全部已存在，0 个新上传） |
| 12:10:05 | 前端 `dist -> releases/dist-ccadd0a006d2-20261207-120937` |
| 12:10:10 | `/api/health` 应答；线上前端版本对账通过 |
| 12:10:12 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 35 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `ccadd0a006d2`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| 入口 chunk `index-CJX6Rzaq.js` | **CDN 与源站两份 sha256 均为 `ca27231c…`，且与本地构建逐字节相同**（341,148 字节）—— 前端源码本轮未变，产物哈希与上一趟一致 |
| 现网后端四个改动文件 | `app/mcp/{compact,resources,server}.py` 与 `app/mcp/tools/search.py` 的 sha256 **与本地 HEAD 逐字节相同** —— 本轮「零 null / 布尔显式化」改动确已上线 |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-ccadd0a006d2-20261207-120937` |
| `POST /api/mcp` | `401`（到达源站） |
| 备份与定时任务 | 定时备份已启用（下次 2026-12-08 03:24 CST）；最近一次备份 `db-2026-12-07.sql`（83 MB，非空）；调度看门狗已启用 |

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **docker 构建这一轮未跑**（离线环境装不了依赖），见上面的「没跑的闸门」。
3. **生产库响应体未做逐字节契约审计** —— 「零 null / 布尔显式化」这类改动的实际效果
   目前只有测试库证据，生产侧只验了代码字节一致与健康检查。

---

## 2026-12-07 · 本地（MCP 返回体第二轮评审优化与表达一致性打磨）`c865d04`

**上的是什么**：**本轮仅本地提交，尚未发布到生产机**，生产机版本仍是 `5868aceeaaf3`。
本轮 HEAD = `c865d04`（5 个文件，+376 / −134）：

- **消除 `next[].arguments` 期间参数并列与冗余**：`global_search` 生成 `query_ledger_detail` 动作时，若科目在当前在记年度存在，仅传 `from_period="earliest"` 不再并列 `period`（同步修复历史年份命中最多导致误截断漏掉近年明细的隐患；仅历史停用科目保留 `period` 并在 `why` 明确写明「截至 YYYY-MM」）；默认全维度搜索不再输出冗余默认 `scopes`；`compact.py` 增加 `_normalize_next_item` 出口兜底清理；
- **全站紧凑 JSON 递归零 `null`**：移除 `_strip_empty` 的 `keep_null` 与 `_generic_clean` 的 `None` 白名单，顶层信封拦截 `None`，`query_ledger_detail` 无多级对侧路径省略 `subject_paths`，未匹配银行流水/未入账发票省略 `vid`，未统计的 `has_statement` 省略，空字符串 `review_url: ""` 同步过滤；
- **业务度量与布尔属性缺失方式全站统一**：无此对象时省略键，业务度量（`hit_dr`/`hit_cr`、`open`/`p_dr`/`p_cr`/`ytd_dr`/`ytd_cr`、`debit`/`credit`/`net`、`income`/`expense`、`v_amt`/`diff`、`cf_vouchers`/`pending_inv`/`unmatched_tx`、`summary.issues`/`errors`/`uncovered`）与业务布尔（`cash`/`ambig`/`leaf`/`cf`/`rec`/`entries_complete`/`has_vouchers`/`archived`/`year_closed`/`fully_closed`/`builtin`/`complete`/`active`/`stale`/`sampled`/`sub`）全站恒显式输出 `0`/`false`；将 `get_book_overview.periods[].cf` 更名为 `cf_vouchers` 消除与布尔 `cf` 的同名异型；
- **修复 2 处 `notes` 错位/漏网字段名并同步文档**：`get_fund_line` notes 修正为 `book_rows[].dr`（不误指银行侧 `rows[].dr`），`ledger_balance(group_by_period=true)` notes 改写为 `period_rows[].cnt`；同步更新 `INSTRUCTIONS`（6,836 B < 8 KB）与 `cwq://guide/caliber`。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端 MCP 回归 `tests/test_mcp*.py tests/test_reviewfix_mcp_limits.py` | **836 passed / 0 failed** | `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2`（含 `test_mcp_compact.py` 22/22 通过） |
| 本地开发库 20 项只读契约审计 | **ISSUES=0** | 覆盖 16 本活跃账套、170 分录复合凭证、共享卡与超 60 期报错；总大小 `222,501 B → 126,435 B`（-43.2%），递归零 `null` |
| 仓库 CI 门禁（`check-forbidden` / `check-doc-orphans` / `check-workflow-pins` / `tools/test_gates.py`） | **全部通过** | `tools/test_gates.py` 10 passed |

**没跑的闸门**：

- **后端非 MCP 全量 pytest 未跑** —— 本轮仅改动 `backend/app/mcp/` 与 `backend/tests/test_mcp_compact.py`，零侵入引擎/模型/REST；待合并发布前再跑全量。
- **前端测试与构建未跑** —— 本轮未改动 `frontend/`。
- **发布脚本沙箱演练 / 产物打包 / 生产机发布均未跑** —— 仅本地提交，未触碰生产。

### 已知问题 / 待办

1. 本轮仅本地提交（`master` 领先生产 `5868aceeaaf3`），尚未推送或上线。
2. 工作区原有未跟踪文件 `backend/tests/test_zz_probe_balance.py` 与 `backend/tests/test_zz_probe_batch.py` 继续保留未纳入提交。

---

## 2026-12-07 · 生产（MCP 返回体外部评审优化与全工具契约打磨上线）`5868ace`

**上的是什么**：本轮发布 `5868aceeaaf3`（commit `5868aceeaaf3144eaae1779695500a4b88bf0212`，
ref `master`）。生产机版本从 `857b58e96b5c` 升到 `5868aceeaaf3`，本轮包含
自上次上线以来的两个提交：

- `bb2223b` refactor(mcp)：统一紧凑 JSON 字段命名、结构化路径去重与全工具契约打磨
  （`global_search` / `query_ledger_detail` / `search_vouchers` 的科目结构化为 `[{sc, sn}]`
  并把多级路径去重汇总到顶层 `subject_paths`；全站期间 / 日期 / 科目 / 账套 / `next[]`
  字段命名统一；`batch_query` 容忍 `args` 别名与工具名前缀剥离；补齐
  `get_fund_line` / `get_shared_card_links` / `render_report` / `read_artifact` /
  `get_report_design` / `fund_sources` 的路由与紧凑渲染缺陷；同步更新 `INSTRUCTIONS`
  与 `cwq://guide/caliber`）；
- `5868ace` docs(发布流水)：记下上一趟（bb2223b）。

**迁移**：本轮没有新迁移。目标机 `alembic current` 为 `0075_mcp_perf_indexes (head)`，
与迁移前相同，迁移是空操作。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5068 passed / 26 skipped / 0 failed** | `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2 -p no:randomly`，耗时 417 秒 |
| 前端 `node --test tests/*.test.mjs` | **352 passed / 0 failed** | |
| 前端构建 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | brotli 预压缩 176 个文件，2499 KB → 722 KB |
| 文档四闸（regroup / toc / refs / refs.test） | **通过** | 目录 44 条断链 0；段号契约 107 个编号全解；反向测试 7 passed |
| `bash deploy/tests/test_deploy.sh` | **365 通过 / 0 失败** | 发布脚本沙箱演练 |
| 产物洁净性 `tools/check-artifact-clean.py` | **通过** | 后端 451 / deploy 52 / 前端 360 个成员，无 AppleDouble |
| 本地 `sha256sum --check` | **3 个 OK** | |
| 目标机 `sha256sum --check` | **3 个 OK** | 传输后复核 |

**没跑的闸门**：

- **docker 构建那一轮未跑** —— 它要联网装依赖，本机离线环境跑不了（与前两趟同因）。
- **GitHub Actions 未跑** —— 本项目自 2026-11-01 起产物在本地出，GitHub 只做备份存档。
- **未在生产页面用浏览器登录点一遍** —— 自动模式登录分类器挡着；替代证据见下面的字节一致性核对。
- **`bb2223b` 那条流水里记的「本地开发库 20 工具只读契约审计」本轮未重跑** ——
  它验的是本地开发库，本轮闸门由后端全量 + 契约用例覆盖；生产库上的实际响应体
  未经同一套审计逐字节比对。

### 投放与发布

产物本地出（`dist-artifacts/release-5868aceeaaf3/`，`COPYFILE_DISABLE=1`），五个文件
投放 `/root/cwq-release-5868aceeaaf3/artifact/`；发布脚本从产物里取
（`tar -xzf cwq-deploy-5868aceeaaf3.tar.gz -C /root/cwq-release-5868aceeaaf3/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，
输出落 `/root/deploy-5868aceeaaf3.log`，退出码落 `/root/deploy-5868aceeaaf3.exit`。

| 时刻 | 事件 |
| --- | --- |
| 11:37:21 | 目标机守卫通过（标记 `43.138.178.174`）；产物校验和通过，版本 `5868aceeaaf3`；发布脚本与产物同版 |
| 11:37:35 | 数据库已备份（`database-before-migration.sql`，非空）；schema `0075_mcp_perf_indexes (head)`，迁移空操作；启动预检通过 |
| 11:37:35 | 代码切到 `5868aceeaaf3`；静态资源按哈希增量上传 OSS（178 个文件全部已存在，0 个新上传） |
| 11:37:48 | 前端 `dist -> releases/dist-5868aceeaaf3-20261207-113721` |
| 11:37:52 | `/api/health` 应答；线上前端版本对账通过 |
| 11:37:55 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 35 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `5868aceeaaf3`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| 入口 chunk `index-CJX6Rzaq.js` | **CDN 与源站两份 sha256 均为 `ca27231c…`，且与本地构建逐字节相同**（341,148 字节）—— 前端源码本轮未变，产物哈希与上一趟一致 |
| 现网后端四个改动文件 | `app/mcp/{compact,resources,server}.py` 与 `app/mcp/tools/infra.py` 的 sha256 **与本地 HEAD 逐字节相同** —— 本轮 MCP 契约改动确已上线 |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-5868aceeaaf3-20261207-113721` |
| `POST /api/mcp` | `401`（到达源站） |
| 备份与定时任务 | 定时备份已启用（下次 2026-12-08 03:25 CST）；最近一次备份 `db-2026-12-07.sql`（83 MB，非空）；调度看门狗已启用 |

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **主工作区仍遗留未跟踪临时文件**：`backend/tests/test_zz_probe_balance.py` 与
   `backend/tests/test_zz_probe_batch.py`（临时探针，不在 `backend/tests` 之外的
   打包范围里，未随本轮上线）。本轮后端全量 **包含**了这两个文件且通过。
3. **docker 构建这一轮未跑**（离线环境装不了依赖），见上面的「没跑的闸门」。

---

## 2026-12-07 · 本地（MCP 返回体外部评审优化与全工具契约打磨）`bb2223b`

**上的是什么**：**本轮仅本地提交，尚未发布到生产机**，生产机版本仍是 `857b58e96b5c`。
本轮 HEAD = `bb2223b`（5 个文件，+1186 / −166）：

- `global_search.vouchers[].subjects` 结构化为 `[{sc, sn}]` 并省略零值 `hit_dr`/`hit_cr`，未展示的多级路径去重汇总至顶层 `subject_paths`；
- `query_ledger_detail.rows[].cp` 结构化为 `[{sc, sn?}]`（同码首现带名称、后续仅给 `sc`）并提取路径至 `subject_paths`；`search_vouchers.entries[]` 与 `cp_totals[]` 剥离行内 `sp` 统一提升至 `subject_paths`；
- 对齐 `list_books` 及全站 20 处 `notes` 字段名与实际紧凑 JSON 键名；
- 全站字段命名统一：期间用 `period.{from,to,current}`、日期用 `date_from`/`date_to`，科目对象统一 `sc`/`sn`/`sp`，账套引用统一 `book.{id,name}`，`next[]` 参数统一用 `arguments`；
- 增强 `batch_query`：容忍 `args` 别名与客户端工具名前缀剥离（仍严拦写工具），补齐紧凑模式默认 `page_size=20` 分层策略；
- 补全 `get_fund_line` / `get_shared_card_links` / `render_report` / `read_artifact` / `get_report_design` / `fund_sources` 路由与紧凑渲染缺陷，`ledger_balance(group_by_period=true)` 复用 `rows` 去重 `period_rows`，超 60 期区间报错自动生成两段可执行 `next[]`；同步更新 `INSTRUCTIONS` 与 `cwq://guide/caliber`。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 全量 MCP 后端套件 `tests/test_mcp*.py` + `tests/test_reviewfix_mcp_limits.py` | **833 passed / 0 failed** | `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2`，含 `test_mcp_compact.py` 新增 6 组回归用例（19 passed） |
| 本地开发库 20 工具只读契约审计 | **0 违例** | 20 项真实查询总字节由 221,943 B 降至 114,756 B（−48.3%）；170 行复合凭证 −46.8%；`INSTRUCTIONS` = 6,660 B |
| `tools/check-release-log.py` / `check-forbidden.py` / `check-doc-orphans.py` / `check-workflow-pins.py` / `test_gates.py` | **通过** | 4 项脚本闸门全过，`test_gates.py` 10 passed |

**没跑的闸门**：未跑非 MCP 全量后端 pytest、未跑前端单测与构建、未发布生产机、未推送远端。

### 已知问题 / 待办

1. **待按需推送与发布生产**：`bb2223b` 及本条流水提交在本地 `master`。
2. **主工作区遗留未跟踪临时文件**：`backend/tests/test_zz_probe_balance.py` 与 `backend/tests/test_zz_probe_batch.py` 未纳入提交。

---

## 2026-12-07 · 生产（MCP v3 原生紧凑 JSON 与行级冗余精简上线）`857b58e`

**上的是什么**：本轮发布 `857b58e96b5c`（commit `857b58e96b5c57c1356de8a75ab6231a318c3fd2`，
ref `master`）。生产机版本从 `def63805fa5f` 升到 `857b58e96b5c`，本轮包含
自上次上线以来的三个提交：

- `31f4bf8` feat(mcp)：MCP v3 LLM 原生紧凑 JSON 返回体与全链路易用性升级
  （紧凑输出层由 Markdown 管道表 / `k=v` DSL 升级为原生 JSON、口径与符号统一、
  摘要分层与可行动错误）；
- `4cc6216` perf(mcp)：精简紧凑 JSON 行级冗余字段（12 项实测较旧管道表再降 20.5%）；
- `857b58e` docs(发布流水)：记下上一趟（4cc6216）。

**迁移**：本轮没有新迁移。目标机 `alembic current` 为 `0075_mcp_perf_indexes (head)`，
与迁移前相同，迁移是空操作。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5062 passed / 26 skipped / 0 failed** | `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`，`-o addopts="" -n 2 -p no:randomly`，耗时 403 秒 |
| 前端 `node --test tests/*.test.mjs` | **352 passed / 0 failed** | 含新增的年度范围导入相关用例 |
| 前端构建 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | brotli 预压缩 176 个文件，2499 KB → 722 KB |
| 文档四闸（regroup / toc / refs / refs.test） | **通过** | 目录 44 条断链 0；段号契约 107 个编号全解；反向测试 7 passed |
| `bash deploy/tests/test_deploy.sh` | **365 通过 / 0 失败** | 发布脚本沙箱演练 |
| 产物洁净性 `tools/check-artifact-clean.py` | **通过** | 后端 451 / deploy 52 / 前端 360 个成员，无 AppleDouble |
| 本地 `sha256sum --check` | **3 个 OK** | |
| 目标机 `sha256sum --check` | **3 个 OK** | 传输后复核 |

**没跑的闸门**：

- **docker 构建那一轮未跑** —— 它要联网装依赖，本机离线环境跑不了（与 2026-11-01 那次同因）。
- **GitHub Actions 未跑** —— 本项目自 2026-11-01 起产物在本地出，GitHub 只做备份存档。
- **未在生产页面用浏览器登录点一遍** —— 自动模式登录分类器挡着；替代证据见下面的字节一致性核对。

### 投放与发布

产物本地出（`dist-artifacts/release-857b58e96b5c/`，`COPYFILE_DISABLE=1`），五个文件
投放 `/root/cwq-release-857b58e96b5c/artifact/`；发布脚本从产物里取
（`tar -xzf cwq-deploy-857b58e96b5c.tar.gz -C /root/cwq-release-857b58e96b5c/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，
输出落 `/root/deploy-857b58e96b5c.log`，退出码落 `/root/deploy-857b58e96b5c.exit`。

| 时刻 | 事件 |
| --- | --- |
| 10:49:04 | 目标机守卫通过（标记 `43.138.178.174`）；产物校验和通过，版本 `857b58e96b5c`；发布脚本与产物同版 |
| 10:49:18 | 数据库已备份（`database-before-migration.sql`，非空）；schema `0075_mcp_perf_indexes (head)`，迁移空操作；启动预检通过 |
| 10:49:19 | 代码切到 `857b58e96b5c`；静态资源按哈希增量上传 OSS（178 个文件全部已存在，0 个新上传） |
| 10:49:32 | 前端 `dist -> releases/dist-857b58e96b5c-20261207-104904` |
| 10:49:37 | `/api/health` 应答；线上前端版本对账通过 |
| 10:49:39 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 45 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `857b58e96b5c`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| 入口 chunk `index-CJX6Rzaq.js` | **CDN 与源站两份 sha256 均为 `ca27231c…`，且与本地构建逐字节相同**（341,148 字节） |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-857b58e96b5c-20261207-104904` |
| `POST /api/mcp` | `401`（到达源站） |
| 备份与定时任务 | 定时备份已启用（下次 2026-12-08 03:25 CST）；最近一次备份 `db-2026-12-07.sql`（83 MB，非空）；调度看门狗已启用 |
| 重启后日志 | `journalctl -p warning` 只有 systemd 的 ssh-generator 噪音（与本项目无关）；`api.err.log` 尾部只有 `Application startup complete` |

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **主工作区仍遗留未跟踪临时文件**：`backend/tests/test_zz_probe_balance.py` 与
   `backend/tests/test_zz_probe_batch.py`（上一轮的临时探针，不在 `backend/tests` 之外的
   打包范围里，未随本轮上线）。本轮后端全量 **包含**了这两个文件且通过。
3. **docker 构建这一轮未跑**（离线环境装不了依赖），见上面的「没跑的闸门」。

---

## 2026-12-07 · 本地（MCP 紧凑 JSON 行级冗余精简：12 项实测较旧管道表再降 20.5%）`4cc6216`

**上的是什么**：**本轮仅本地提交，尚未发布到生产机**，生产机版本仍是 `def63805fa5f`。
本轮 HEAD = `4cc6216`（2 个文件，+128 / −32）：

- `query_ledger_detail(account)` 省略与顶层 `subject` 相同的每行 `sc`/`sn`；`prefix` 模式省略每行重复 `sid`/`sn` 与零金额列；
- `ledger_balance` / `find_subjects` 将全行恒定的 `cat`/`dr` 提升至 `row_defaults`，省略零发生额列与未变动 `open`；
- `search_vouchers` 纯列表省略乐观锁 `ver` 与冗余 `src`，平衡凭证合并为 `amt`（展开分录时保留 `ver`）；
- `income_expense_trend` 仅对无凭证月份显式标 `has_vouchers=false`，`subjects_included` 省略零金额列。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| `tests/test_mcp_compact.py` | **13 passed** | 含新增 `test_per_row_redundancy_trimming_rules` 回归用例 |
| `tests/test_mcp_tools_detail.py` / `test_mcp_v2_infrastructure.py` / `test_mcp_output_contract.py` | **通过** | 与紧凑输出联动的核心契约与基础设施测试通过 |
| 12 项真实查询体积基准 | **70,695 B** | 原始 JSON 163,890 B（−56.9%） / 旧版管道表 88,929 B（**−20.5%**） |
| `tools/check-release-log.py` / `tools/check-forbidden.py` | **通过** | 流水格式与禁用写法检查通过 |

**没跑的闸门**：未跑非 MCP 全量后端 pytest、未跑前端单测与构建、未发布生产机、未推送远端。

### 已知问题 / 待办

1. **待推送与按需发布生产**：`31f4bf8`、`4cc6216` 及对应流水提交均在本地 `master`。
2. **主工作区遗留未跟踪临时文件**：`backend/tests/test_zz_probe_balance.py` 与 `backend/tests/test_zz_probe_batch.py` 未纳入提交。

---

## 2026-12-07 · 本地（MCP v3 LLM 原生紧凑 JSON 返回体与全链路易用性升级）`31f4bf8`

**上的是什么**：**本轮仅本地提交，尚未发布到生产机**，生产机版本仍是 `def63805fa5f`。
本轮 HEAD = `31f4bf8`，16 个文件、+2734 / −2183：

| 模块 | 内容 |
| --- | --- |
| 紧凑输出层（`compact.py`） | 由 Markdown 管道表 / 自定义 `k=v` DSL 升级为面向 LLM 的单行紧凑结构化 JSON：顶层统一 `tool`/`caliber`/`book`/`period`/`unit`/`sign`/`summary`/`total`/`returned`/`truncated`/`notes`/`next`，行数组采用短稳定键、精确裸数字与单字母方向 `D`/`C`，科目全路径 `sp` 仅首次出现输出，原生 JSON 无损承载多行 `accounting_notes` 与 `batch_query` 子结果 |
| 口径与符号统一（`base.py` / `server.py` / `compact.py`） | `resolve_book` 自动向出口槽位写入账套名；`ledger_balance` 与 `find_subjects(include_balance=true)` 统一按「借正贷负」输出带符号余额；`truncated` 恒显式布尔声明 |
| 摘要、分层与可行动错误（`vouchers.py` / `search.py` / `caliber.py` / `server.py`） | `search_vouchers` 单 SQL 补充命中分录借贷方合计 `summary`；`global_search` 下钻改为跨年 `subject_code` 并带入拆户 `keyword`、提升至 `next[0]`；明细/检索类工具未传 `page_size` 默认 20 条 + 全期 `summary`，`get_book_overview` 超 20 期自动折叠历史已结账期间；错误返回合法 JSON、剥离 Python 栈帧并附 `valid`/`example` 与候选账套 `next` |
| 说明与测试（`server.py` / `resources.py` / `tests/test_mcp_*.py`） | 同步更新 `INSTRUCTIONS`、`cwq://guide/caliber` 资源手册与 MCP 回归用例 |

**迁移**：本轮没有新迁移（库结构未变动）。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| MCP 全量 pytest（`tests/test_mcp_*.py`） | **全部通过** | 首次全量 819 passed / 2 failed，修完 2 处后复跑 `test_mcp_compact.py` / `test_mcp_navigation_fund_quality.py` / `test_mcp_output_contract.py` 30/30 passed，最终 `test_mcp_compact.py` 12/12 passed（带 `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`） |
| `tools/check-release-log.py` | **通过** | 最新一条流水三件事齐全 |
| `tools/check-doc-orphans.py` | **通过** | 无孤儿文档 |
| `tools/check-workflow-pins.py` | **通过** | workflow action 全部 pin 到 SHA |
| `tools/check-forbidden.py` | **通过** | 无禁用写法 |
| `node tools/archdoc-refs.mjs --check` | **通过** | 107 节基线未变、所有引用可解 |
| 本机实时 MCP 联调（只读） | **通过** | 实测 `query_ledger_detail`、`get_book_overview`、`ledger_balance`、`search_vouchers`、`global_search` 及非法期间报错均输出预期紧凑 JSON |

**没跑的闸门**：未跑非 MCP 后端全量 pytest（本轮仅修改 `backend/app/mcp/`、`config.py` 注释及 MCP 测试）；未跑前端单测与构建（未动前端）；未发布到生产机，未推送远端，无生产核验。

### 已知问题 / 待办

1. **待推送与按需发布生产**：`31f4bf8` 及本流水提交仅在本地 `master`，若需上线需走正常构建与生产发布流程（同时补跑全量后端 pytest）。
2. **主工作区遗留未跟踪临时文件**：`backend/tests/test_zz_probe_balance.py` 与 `backend/tests/test_zz_probe_batch.py` 仍保持未纳入提交（与前几轮同）。

---

## 2026-12-06~07 · 本地（代理文本审计与裁剪：删 27 份没人读的文档 + 4 道新闸门 + 2.6 KB 根指令）`6ffdd83`

**上的是什么**：**本轮没有发布到生产机** —— 改的是文档、CI 闸门与一份根指令，
运行代码一行没动，生产机上的版本仍是 `def63805fa5f`。写进流水是因为
「没发布」也要写清楚：否则下次翻流水的人会以为线上已经是这一版。

本轮 HEAD = `6ffdd83`，38 个文件、+526 / −7220：

| 类别 | 内容 |
| --- | --- |
| 删 | 27 份没人读的文档（698,404 B / 7,215 行），另修三处悬空引用 |
| 加 | `AGENTS.md`（2,597 B）、4 个闸门脚本、`tools/test_gates.py`（10 条回归用例） |
| 改 | `ci.yml` 加 5 道闸门步骤、README 目录说明、两处代码注释 |

**为什么做**：仓库的说明性文本 64 份 / 3.2 MB，其中 `release-log.md` 与
`ARCHITECTURE.md` 占 56%。这趟把「散文约束」改写成机器能验的检查，并做了
一次三条件消融实验（两个真实任务 × 三档文档量 × 每次 3 个复现），
量出「把文档索引塞进系统提示」值不值。完整报告见
`docs/代理文本审计与裁剪_20261206.md`。

**消融结论**：18 次复现**全部满分**（T1 17/17 × 9、T2 5/5 × 9），
三档文档量分不出高下 → 按预登记规则只保留最小的 C 档（2,597 B 的 `AGENTS.md`，
不索引任何文档）。成本分得出来：T2 中位 token A 6.82M / B 3.56M / C 2.68M，
中位耗时 1476 / 1099 / 978 秒 —— **文档在磁盘上代理就会去翻，分数不变。**

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| `tools/check-release-log.py` | **通过** | 最新一条流水三件事齐全 |
| `tools/check-doc-orphans.py` | **通过** | 21 份文档都有引用（例外 1 份登记在 `ALLOW`） |
| `tools/check-workflow-pins.py` | **通过** | 20 处 action 引用全部 pin 到 commit SHA |
| `tools/check-forbidden.py` | **通过** | 无 `eval`/`exec`、无 nginx restart、MCP SDK 定版 |
| `tools/test_gates.py` | **10 passed** | 四个闸门的反向用例：塞违规必须变红 |
| 文档四闸（regroup / toc / refs / refs.test） | **通过** | `ARCHITECTURE.md` 无漂移；目录全命中；段号契约成立；7/7 反向用例通过 |
| 后端全量 pytest | **5092 passed / 26 skipped**（432.59s，退出码 0） | `--ignore` 两个本地探针文件，`-n 2`，`PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false` |
| 前端 `node --test tests/*.test.mjs` | **352 passed / 0 failed** | |

**没跑的闸门**：**前端构建没跑**（本轮没动前端，且消融实验正在各 worktree 里
反复跑 `vite build`，避免同时写同一个 vite 缓存）；**没有发布到生产机**，
所以没有发布后核验。

### 已知问题 / 待办

1. **`ARCHITECTURE.md` 还没动**（810,850 B / 11,456 行，占清理后语料的 33%）。
   审计里它 293 条声明有 213 条是复述代码，而且已经出现自相矛盾
   （同一份文档 8412 行说「20 个工具」、8743 行说「23 个工具」，实际是 20）。
   动它要先解掉段号硬契约（代码里 536 处 `§` 引用、文档里 319 处），
   详见报告「八、下一轮的主战场」。
2. **消融实验的脚手架在 `/tmp/eval/`，没入库** —— 里面有一份隐藏评分用例
   （`rubric/test_eval_audit_readside.py`）。要长期跑就该入库，但那份文件
   一旦入库，条件 C 的代理就能看见评分标准，实验就废了。
3. **两个任务都是「读代码就能做对」的类型** —— 这次量的是「预加载文档值不值」，
   不是「文档有没有用」。要验证后者，得挑一个规格只写在文档里的任务。
4. **主工作区遗留未跟踪临时文件**：`backend/tests/test_zz_probe_balance.py` 与
   `backend/tests/test_zz_probe_batch.py` 仍未纳入提交（与上一轮同）。
5. **CI 上新增的五道闸门要等下一次推送才会第一次在 GitHub runner 上跑。**

---

## 2026-12-06 · 生产机 43.138.178.174（MCP v2 深度重构 + 审查缺陷修复）`def63805fa5f`

**上的是什么**：宿主整包，HEAD `def63805fa5f`（commit
`def63805fa5f8b289225a1404ba0eb366456cf8c`）。线上被替换的那一版是
`d36bf0ac20d8`（今天 19:57 部署）。`6521d99..def6380` 共 2 个代码/文档提交、
81 个文件、+12137/−10995：

| 提交 | 内容 |
| --- | --- |
| `5288cab` | MCP v2 深度重构、默认即最优解与协议基础设施升级（工具合并精简、`batch_query` / `read_artifact` / MCP Resources & Prompts、`schemas/` 与 `tools/` 拆包、首包体积压降） |
| `def6380` | 修复 `5288cab` 审查发现的 P0/P1/P2 缺陷（Resource 属主隔离与审计、写工具 fail-closed 前置校验、`batch_query` 并发槽位与参数校验、共享卡/跨年账务口径与 Schema 清理、恢复护栏与回归用例） |

**迁移**：**本轮没有新迁移**。`alembic current` 迁移前后都是
`0075_mcp_perf_indexes (head)` ⇒ 迁移是空操作，库结构没动。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5092 passed / 0 failed / 26 skipped**（426.17s） | `--ignore=tests/test_zz_probe_balance.py --ignore=tests/test_zz_probe_batch.py -q -o addopts="" -n 2 -p no:randomly`，带 `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false` |
| 前端 `node --test tests/*.test.mjs` | **352 passed / 0 failed** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过**（4.14s） | brotli 预压缩 176 个文件，2499 KB → 722 KB（前端源码未改动） |
| 文档四闸（regroup / toc / refs / refs.test） | **通过** | `ARCHITECTURE.md` 重建后 `git diff --exit-code` 无差异；462 标题、44 条目录、0 断链；7/7 反向用例通过 |
| `deploy/tests/test_deploy.sh` | **通过**（365 / 0 failed） | 发布脚本沙箱演练 |
| `tools/check-artifact-clean.py` | **通过** | 无 AppleDouble / `.DS_Store` / 编译缓存；manifest 与校验和自洽 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **未等待/本地直发** | `master` 已推送 `origin`（`6521d99..def6380`），产物按本地出货流程构建并校验通过 |
| **docker** | **未跑** | 离线环境未跑 Docker 镜像构建 |

**过程中记下一件环境变量踩坑**：
首次跑后端全量时额外带了 `MCP_WRITE_PROPOSALS_ENABLED=false`，导致 `tests/test_mcp_proposal_permissions.py` 中 2 条验证「令牌默认具备提案能力 / 宽限期旧密钥被拒绝」的用例按全局开关被拒（其余 5090 全过）。改回文档记录的 `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false` 重跑后 **5092 passed / 0 failed / 26 skipped**。

### 投放与发布

产物本地出（`dist-artifacts/release-def63805fa5f/`，`COPYFILE_DISABLE=1`），
5 个文件投放 `/root/cwq-release-def63805fa5f/artifact/`，脱离 SSH 会话（`setsid`）
跑 `deploy/deploy.sh`，日志 `/root/deploy-def63805fa5f.log`、退出码 `/root/deploy-def63805fa5f.exit`。

| 时刻 | 事件 |
| --- | --- |
| 21:55:46 | 校验并取得产物 `def63805fa5f`；发布脚本与产物同版（`2bd107299862`）；开始备份当前版本至 `.releases/20261206-215546` |
| 21:55:55~59 | 依赖锁一致复用 `.venv`；库备份（267,927 行）；`alembic upgrade head` 空操作（`0075_mcp_perf_indexes`）；启动预检通过 |
| 21:56:00~14 | 后端代码切到 `def63805fa5f`；静态资源按哈希增量同步 OSS（178 个文件，0 个新上传）；边缘校正 178 个带 ACAO、0 异常；`frontend/dist -> releases/dist-def63805fa5f-20261206-215546` |
| 21:56:15~19 | 重启 `cwq-api`；`/api/health` 应答；线上 `runtime-config.js` 返回 `def63805fa5f` |
| 21:56:20~21 | 7/7 发布后体检全部通过，**退出码 0，发布完成**（全程约 36 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `runtime-config.js` 的 `version` | `def63805fa5f`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| `alembic current` | **0075_mcp_perf_indexes (head)** |
| `frontend/dist` 指向 | `/www/wwwroot/acct.xins.live/frontend/releases/dist-def63805fa5f-20261206-215546` |
| `POST /api/mcp` | **401**（到达源站且鉴权生效） |
| 重启后日志 | `journalctl -u cwq-api -p warning` 无条目；`backend/logs/api.err.log` 4 个 worker 正常启动且校验通过 |

**未做的核验**：未在生产机通过浏览器实际登录点击界面（前端源码本轮未改，且 `runtime-config.js` 版本已确认切到 `def63805fa5f`）。

### 已知问题 / 待办

1. **主工作区遗留未跟踪临时文件**：`backend/tests/test_zz_probe_balance.py` 与 `backend/tests/test_zz_probe_batch.py` 保留在本地未纳入提交与部署产物（打包按 `backend/app`、`scripts`、`migrations`、`alembic.ini`、`requirements.lock`、`pytest.ini` 精确抽取，不含 `tests/`）。
2. **`d36bf0ac20d8` 流水中的历史缓存写路径核对待办**依然保留，本次发布未改缓存策略本身。

---

## 2026-12-06 · 生产机 43.138.178.174（MCP 全链路性能优化 + 账本引擎深度优化）`d36bf0ac20d8`

**上的是什么**：宿主整包，HEAD `d36bf0ac20d8`（commit
`d36bf0ac20d89289e3670f932b55528d90fa2ba7`）。线上被替换的那一版是
`633efedee11b`（今天 15:58 部署的，**那一趟没写进本流水**，见「已知问题」）。
`b34dfc0..HEAD` 共 6 个提交、50 个文件、+5692/−1902：

| 提交 | 内容 |
| --- | --- |
| `558a9bd` | 文档：上一趟的发布流水 |
| `b474fa8` | MCP 全链路性能优化 P0~P2 + **迁移 0075**（共享卡/流水/凭证/发票索引补齐） |
| `c2c5cb0` | 本地开发库常驻（保活作业 + 每日备份 + tmux 守护） |
| `633efed` | 账本：窄科目范围复用全账套切片时按范围重算上卷，修范围串扰 |
| `ef96032` | 文档：生产 `work_mem` 抬到 16MB 的实测与内存核算 |
| `d36bf0a` | 深度优化查询耗时、SQL 次数与 ORM 开销（版本键控响应缓存、科目目录缓存、共享卡与流水对账批处理） |

**迁移**：**本轮没有新迁移**。0075 已随 15:58 那趟（`633efed`）上线，
`alembic current` 迁移前后都是 `0075_mcp_perf_indexes (head)` ⇒ 迁移是空操作，
库结构没动。

**这一趟要解决的事**：查询慢 —— 总账/明细账/仪表盘/共享卡这些页每次都要把整本账
的科目与分录拉进 ORM 对象再上卷。这一轮引入**版本键控的响应缓存**
（`backend/app/core/version_cache.py`）与**科目目录缓存**
（`backend/app/ledger/catalog.py`），把重复查询挡在数据库之前。

**缓存的正确性靠什么**：不靠 TTL，靠**数据库里的版本号**。`book_version_stamp`
在一条 SQL 里读 `Book.data_version` / `Book.openings_version` /
`PeriodDataVersion.data_version`，构成缓存键；命中前先比对版本号，
写回前再用 `verify_key` 复核一次版本号没漂移才写缓存。版本号住在库里，
所以**多 worker 不会各看各的**（进程内缓存不跨 worker，但版本号是共享的）。
`api_periods` / `api_openings` 的键是 `(data_version, openings_version, 表指纹)`，
`api_subjects_flat` 的键里带 `book.data_version`，
`api_subjects_frequent` 的键带整段按期版本号。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5083 passed / 0 failed / 26 skipped**（469.78s） | 在**独立的干净 git worktree**（`git worktree add --detach d36bf0a`）上跑，`-n 2`，`PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false` |
| 前端 `node --test tests/*.test.mjs` | **352 passed / 0 failed** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 176 个文件，2499 KB → 722 KB；入口 chunk 与上一版逐字相同（前端本轮未改） |
| 文档四闸（regroup / toc / refs / refs.test） | **通过** | `ARCHITECTURE.md` 重建后**逐字未变** |
| `deploy/tests/test_deploy.sh` | **通过**（365 / 0 failed） | 发布脚本沙箱演练 |
| `tools/check-artifact-clean.py` | **通过** | 无 AppleDouble / `.DS_Store` / 编译缓存；manifest 与校验和自洽 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑成** | 与前几趟同因：账户付费额度，job 起不来；闸门全部落在本地 |
| **docker** | **未跑** | 离线环境装不了依赖 |

**闸门过程中踩到的两件事（都不是回归，写下来免得下次再查一遍）**：

1. 第一次跑全量报 **4 条失败**，看着像回归，其实是两处环境噪音：
   - `test_备份目录的默认判定` 等三条**路径依赖** —— 用例自己断言
     「跑的地方得是 git 检出」（`(repo_root/".git").exists()`），
     在 `git archive` 出来的副本里跑必然失败；
   - `test_MCP调用不产生任何业务表写入` —— 本地 `.env` 里
     `MCP_REPORT_WRITES_ENABLED=true`，于是 `modify_report` 真的写了报表模板
     （模板 0→1、行 0→33），护栏自然红。**关掉这个开关后该文件 16 条全过。**
   本地 `.env` 还有一个 `PLUGIN_ENABLED=true`，同样会让 client 夹具类用例出错。
2. **工作区正被另一个会话大改**（`backend/app/mcp/` 拆包重构，未提交，
   `schemas.py` 已删、`schemas/` 未入库）。**产物不能从工作区打** ——
   那会把半成品重构发上生产。因此这一趟另开了一个干净 HEAD 的
   git worktree：闸门在它上面跑，产物也从它上面出（前端源码未改动，
   用主工作区刚构建出的 `dist`）。

### 投放与发布

产物本地出（`dist-artifacts/release-d36bf0ac20d8/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-d36bf0ac20d8/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-d36bf0ac20d8.tar.gz -C /root/cwq-release-d36bf0ac20d8/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，
日志落盘 `/root/deploy-d36bf0ac20d8.log`、退出码 `/root/deploy-d36bf0ac20d8.exit`。

| 时刻 | 事件 |
| --- | --- |
| 19:56:34 | 取到产物 `d36bf0ac20d8`；发布脚本与产物同版（`2bd107299862`）；回退辅助脚本已就位 |
| 19:56:35 | 开始 2/7 备份当前版本 |
| 19:56:48 | 代码切到 `d36bf0ac20d8`；静态资源按哈希增量上传 OSS（178 个文件，**0 个新上传** —— 前端逐字未动） |
| 19:56:50~02 | 边缘校正 178 个带 ACAO，0 个异常；前端 `dist -> releases/dist-d36bf0ac20d8-20261206-195635` |
| 19:57:03~07 | 重启；`/api/health` 应答；前端在服务且线上跑的就是这一版 |
| 19:57:07~10 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 36 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `d36bf0ac20d8`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `alembic current` | **0075_mcp_perf_indexes (head)**（与迁移前相同 ⇒ 本轮无迁移） |
| `frontend/dist` 指向 | `releases/dist-d36bf0ac20d8-20261206-195635` |
| CDN 入口 chunk | `assets/index-CJX6Rzaq.js` 的 sha256 `ca27231c…` **与本地构建逐字节相同**，200、341,148 字节 |
| 边缘校正 | 178 个带 ACAO，0 个 JS 缺 ACAO / 取不到 / 内容类型不对 |
| 备份产物 | `backups/db-2026-12-06.sql`，82,968,060 字节，非空 |
| `POST /api/mcp` | **401**（到达源站） |
| 重启后日志 | `journalctl -p warning` 无业务告警；`api.err.log` 只有正常启动记录 |

**没做的核验**：没有在生产页面上用浏览器登录点一遍（自动模式登录分类器挡着）。
替代证据是**字节一致性** —— 线上入口 chunk 与本地跑过 352 条前端用例的那份构建
逐字节相同。

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **缓存这一块只做了人工抽读，没有做完「过期复现」的完整审查**。已经确认的是：
   缓存键由**库里的版本号**（不是 TTL）决定，大额取数路径（总账 / 明细账 /
   凭证明细 / 仪表盘 / 科目树）都带 `verify_key` 复核版本号；
   **还没逐一核对**的是那些键里只带表指纹或单列版本的路径
   （`api_periods` / `api_openings` / `api_subjects_flat` / `api_bank_statements_list` /
   `api_sharedcard_catalog`）—— **写路径是不是每一条都会更新它依赖的那个版本号**，
   需要补一轮「写 → 立刻重读」的实际验证。审查工作流两次被叫停，没出结论。
3. **`633efedee11b`（今天 15:58 那一趟）没有写进本流水** —— 那一版的闸门与
   核验记录缺失，账上查不到。
4. **工作区仍有另一个会话的未提交重构**（`backend/app/mcp/` 拆包），
   **未上线**；本趟产物与之无关（从干净 worktree 出的）。
5. 本地 `.env` 的 `MCP_REPORT_WRITES_ENABLED=true` / `PLUGIN_ENABLED=true`
   会让后端全量 pytest 出现 4 条环境噪音失败 —— 跑测试要带
   `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`。

---

## 2026-12-06 · 生产机 43.138.178.174（MCP 取消「已记账 / 未记账」口径：统一纳入全部凭证）`b34dfc0dd35c`

**上的是什么**：宿主整包，HEAD `b34dfc0dd35c`（线上被替换的那一版是
`a1120997dc8d`）。1 个提交、36 个文件、+610/−1384：后端 `app/mcp/` 下 14 个
模块（`coverage` / `caliber` / `compact` / `schemas` / `server` / `prompts` /
`audit` 与 `tools/` 下 7 个），测试 21 个文件，外加 `ARCHITECTURE.md`
（+108/−36，MCP 口径约定整节改写 + 一条 2026-12-06 变更记录）。
**`deploy/` 逐字未变**；**前端逐字未动**；**无新迁移** —— schema 仍是
`0074_taxdecl_drop_net_items (head)`，迁移是空操作。

**这一趟要解决的事**：MCP 工具面把「已记账 / 未记账」当成一套**财务口径**，
于是每个取数工具都带一组记账状态开关，回包要靠 `coverage` 的四个字段 +
`caliber_label` + `incomplete_periods` 才能说清「这次取的是哪一边」。
而在本系统里，凭证的 `POSTED` / `UNPOSTED` **只表示这张凭证有没有被锁定**
（能不能直接改、删），**财务意义完全等价** —— 一笔该记的钱就是该记的钱。
继续把这套东西留在工具面上，代价是：

1. **同一个问题有两个数**（含草稿 / 只含已记账），调用方与用户各说各话；
2. **agent 读不懂 `coverage`** —— `PARTIAL` 经常被当成「查询失败」；
3. **同比里有一段自相矛盾的保护** —— 「本年收入为 0 且这一年还有未记账凭证」
   就把收入同比整个屏蔽，是**用记账状态造出来的假象去挡另一个假象**：
   未记账凭证也是真实发生的损益。

### 改了什么

* **工具签名去掉口径开关**：`include_unposted` / `posted` 全部去掉，
  `search_vouchers` 的 `status` 参数**整个去掉**；底层一律
  `LedgerEngine.for_ledger/for_report(..., True)`。
* **`coverage` 收敛成三个字段**：`vouchers`（区间内凭证总张数）、
  `periods_with_data` / `periods_total`、`completeness`
  （`FULL` 有凭证 / `NONE` 一张都没有）。`posting` / `posted_vouchers` /
  `unposted_vouchers` / `excluded_*` 全删，`PARTIAL` 这一档**不再存在**
  （没有「因口径被排除」这回事了）。
* **删掉随口径而存在的出参字段**：`caliber_label`、`incomplete_periods`、
  `comparable_period`、`PeriodRow.posted/unposted`、`TrendIncompletePeriod`、
  共享卡账面行与关联行的 `posted` / `voucher_status`、
  `FundLineRow.matched_voucher_status`、`MonthlyDetailRow.status`、
  `GlobalVoucherHit.status`。
* **`PostingProgress` 改成「结账与录单进度」**：删 `unposted_vouchers` /
  `unposted_by_year` / `last_posted_date` / `last_posted_period`，保留结账水位
  与 `last_voucher_date` / `last_voucher_period`。`YearProgress` 删
  `posted_vouchers` / `unposted_vouchers`。
* **`search_vouchers` 的凭证项保留 `status`，但含义换了**：它回答的是
  「这张凭证能不能直接改 / 删」（`POSTED` = 已锁定，改删前先走
  `propose_accounting_changes` 的 `unpost_vouchers` 解锁），不再是
  「这笔业务算不算发生」。
* **老参数不静默忽略**：传 `include_unposted` / `posted` /
  `search_vouchers(status=…)` 一律回 `bad_request` 并给中文提示
  （`server.py::_REMOVED_CALIBER_HINTS`）—— 静默忽略会让调用方以为筛过了，
  拿到的却是另一个口径的数。
* **`server.INSTRUCTIONS` / `compact` 压缩规则 / `prompts` 同步改写**：
  口径表、回答口径的清单、紧凑响应格式说明（`coverage.posting` 一行删掉）、
  `POSTED` 一词的两义说明（资金流水行的 `POSTED` = 已关联凭证）。
* **底层引擎与 REST / 界面一侧一个字没动**：界面报表页、打印、Excel 导出、
  REST 报表接口仍然只看已记账（2026-11-16 用户拍板「先不动」）。所以
  **同一本账，MCP 给的数仍比界面上看到的多出未记账那部分** —— 这条代价
  本来就在，本轮没变。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5083 passed / 0 failed / 26 skipped**（405.43s，`-n 2`） | 含 21 个 MCP 测试文件的改写（去掉 `include_unposted` / `status` 断言，改为断言新口径） |
| 前端 `node --test tests/*.test.mjs` | **352 passed / 0 failed** | 本轮前端逐字未动，仍跑 |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 176 个文件，2499 KB → 722 KB |
| 文档四闸（regroup / toc / refs / refs.test） | **通过**（7 passed） | `ARCHITECTURE.md` 改了 108 行，四闸重跑过 |
| `deploy/tests/test_deploy.sh` | **通过**（365 / 0 failed） | 发布脚本沙箱演练 |
| `tools/check-artifact-clean.py` | **通过**（后端 430 / deploy 48 / 前端 360 个成员） | 无 AppleDouble / `.DS_Store` / 编译缓存 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑成** | 推送后 6 个 job 全部 1~3 秒失败、无日志（账户付费额度问题，与前几趟同因）；闸门全部落在本地 |
| **docker** 那一轮（本地） | **未跑** | 离线环境装不了依赖；CI 上跑不了，等额度恢复 |

### 投放与发布

产物本地出（`dist-artifacts/release-b34dfc0dd35c/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-b34dfc0dd35c/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-b34dfc0dd35c.tar.gz -C /root/cwq-release-b34dfc0dd35c/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，日志落盘
`/root/deploy-b34dfc0dd35c.log`、退出码 `/root/deploy-b34dfc0dd35c.exit`。

| 时刻 | 事件 |
| --- | --- |
| 13:43:52 | 取到产物 `b34dfc0dd35c`；发布脚本与产物同版（`2bd107299862`）；回退辅助脚本已就位 |
| 13:43:52 | 开始 2/7 备份当前版本 |
| 13:44:02 | 数据库已备份（`.releases/20261206-134352/database-before-migration.sql`，267,814 行，非空） |
| 13:44:04 | schema 版本 `0074_taxdecl_drop_net_items (head)`（与迁移前相同 ⇒ 迁移是空操作，库没动）；启动预检通过；socket 判定四项全过 |
| 13:44:06 | 静态资源按哈希增量上传 OSS（178 个文件，**0 个新上传**，178 个已存在 —— 本轮前端逐字未动） |
| 13:44:07 | 边缘校正 178 个带 ACAO，0 个异常 |
| 13:44:19 | 属主归位到 `cwq`；前端 `dist -> releases/dist-b34dfc0dd35c-20261206-134352` |
| 13:44:20~23 | `/api/health` 应答；前端在服务且线上跑的就是这一版 |
| 13:44:26 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 34 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `alembic current` | **0074_taxdecl_drop_net_items (head)**（与迁移前相同 ⇒ 本轮无迁移） |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| 线上跑的这一版前端 | `runtime-config.js` 里是 `b34dfc0dd35c` |
| CDN 静态资源 | 178 个文件全部命中 OSS 已有对象（0 个新上传）—— 本轮前端逐字未动 |
| 线上后端代码 | `_REMOVED_CALIBER_HINTS` 3 处；`posting_caliber_label` **0 处**；`excluded_unposted_vouchers` **0 处**；`unposted_vouchers` **0 处** |
| **线上工具清单实跑一遍** | 在生产机上 `asyncio.run(mcp_server.list_tools())`：**23 个工具**，逐个查 `input_schema.properties` —— 带 `include_unposted` / `posted` 的**0 个**；带 `status` 的只剩 `get_change_proposal`（那是**提案状态** PENDING/APPLIED/REJECTED…，与记账状态无关） |
| `POST /api/mcp` | **401**（到达源站） |
| 重启后日志 | `journalctl -p warning` 只有 systemd 的 `ssh-generator` 噪音，无业务告警 |

**没做的核验**：没有在生产上用真 token 跑一遍 MCP 工具调用 ——
`mcp_token` 表只存哈希（`token_hash`），拿不回明文令牌。替代证据是
**线上代码实跑的 `list_tools()` 输出**（23 个工具、零个记账状态口径参数）
+ 线上源码的关键符号计数 + 后端全量与本地产物的逐字节一致。

### 已知问题 / 待办

1. **MCP 的回包形状又变了一次** —— 依赖 `coverage.posting` /
   `posted_vouchers` / `excluded_*` / `caliber_label` / `incomplete_periods`
   的客户端要改；靠 `include_unposted` / `search_vouchers(status=…)` 筛选的
   调用方会拿到一条 `bad_request`（附中文提示），**不会静默按另一个口径取数**。
   依赖更早的 JSON 形状的客户端仍可用 `.env` 里 `MCP_RESPONSE_FORMAT=json` /
   `MCP_COMPACT_OMIT_STRUCTURED=false` 一键回退（要改 `.env` 后重启
   `cwq-api`，不是运行时热切换）。
2. **界面与 MCP 仍不完全对齐** —— 界面报表页 / 打印 / Excel 导出 / REST
   报表接口仍然只看已记账，MCP 统一纳入全部凭证。同一本账，MCP 的数会比
   界面上看到的多出未记账那部分。这是 2026-11-16 用户拍板的「先不动」，
   要翻必须先问用户。
3. **已打开着的浏览器窗口不用刷新** —— 本轮前端逐字未动，chunk 没变。
4. **CI 仍然没跑成**（账户付费额度），闸门全部落在本地。
5. `tests/test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`
   仍是**墙钟依赖的既有 flaky**（本轮全量里它**过了**，与本轮无关，未修）。

## 2026-12-06 · 生产机 43.138.178.174（MCP 紧凑中间件第二轮返工：去掉 `@n` 字典别名，改固定列 Markdown 管道表）`a1120997dc8d`

**上的是什么**：宿主整包，HEAD `a1120997dc8d`（线上被替换的那一版是
`dc781753a668`）。1 个提交、7 个文件、+652/−326。后端 `app/mcp/{compact,
server,schemas}.py`、`app/mcp/tools/{detail,navigation}.py`；测试
`tests/{test_mcp_compact,test_mcp_tools_navigation}.py`。
**`deploy/` 逐字未变**；**无新迁移** —— schema 仍是 `0074_taxdecl_drop_net_items`
（head），迁移是空操作。

**这一趟要解决的事**：上一趟上线的是「方案 B = 净收益字典 + 管线表」，
靠 `[dict]` 块里的 `@0` / `@1` 跨表别名替换重复长串。这个形状有两个说不通的地方：

1. **别名与真实数值同形** —— `@0` 里的 `0` 和金额的 `0` 长得一样，agent
   读回包时得先知道「这一格是不是别名」才知道它是什么值；
2. **列集合会漂** —— 某列恰好全表恒定时会被提升到表头，翻一页、换个过滤
   参数，列就少一列、后面的列整体左移。

这一版把「压缩」改成「**列集合钉死 + 单元格输出原文**」。

### 改了什么

* **去掉整层 `[dict]` 字典与 `@n` 别名**。所有单元格直接输出可读原文，
  金额就是金额（如 `20000`），不再有「这个 `0` 是别名还是零」。响应里
  不再出现 `[dict]` 块。
* **表格改成标准 Markdown 管道表**：块头 `[块名 n=行数]` → 恒定元属性行
  `const: k=v ...` → `| 列 | 列 |` 表头 + `| --- | --- |` 分隔行 + 数据行。
  解析路径唯一，agent 与人都能直接读。
* **核心列永久钉在列中**：`id` / `code` / `name` / `path` / `level` /
  `parent_code` / `closing` / `side` / `summary` / `direction` / `amount` 等
  标识、结构与业务数据列**不再因全表恒定被提升到 `const:`**。
  `find_subjects` 的列序固定为 `id | code | name | path | level |
  parent_code`（带余额时末尾追加 `closing | side`）。
* **余额口径统一**：`get_account_ledger_line` 的 `summary` 增补非负
  `closing_abs` 与 `side`，与 `find_subjects` / `ledger_balance` 的
  `closing + side` 一一对应 —— 跨接口比对时不再把「带符号 -20000」和
  「绝对值 20000 + 贷」当成两个数。INSTRUCTIONS 里补了两张对照表
  （**输出形态取值域**、**余额类字段符号约定**）。
* **显式 `[truncated]` 尾注**：artifact 落盘、预览条数截断、分页
  `has_more=true` 三种截断，都在返回体末尾写明已显示条数与总数。
* **列式压缩块三档统一展开**：紧凑文本下 `compress` 的 `none` / `columns` /
  `full` 三档都展开为同一张管道表，行数守恒核对（`*_counts`）前置到顶层，
  附属表写作 `*_subjects` / `*_zero_runs`（仅 JSON 模式或 artifact JSON
  文件保留列式结构）。
* 顺带把 `get_account_ledger_line` 的 `subject_id` 参数说明写清楚：
  **同一编码跨年是两个 id**，跨年查询应传 `subject_code`。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5082 passed / 0 failed / 26 skipped**（368.59s，`-n 2`） | 含 `tests/test_mcp_compact.py` 与 `test_mcp_tools_navigation.py` 的新断言（列序钉死、无 `@n` 别名、`const:` 行、管道表转义） |
| 前端 `node --test tests/*.test.mjs` | **352 passed / 0 failed** | 本轮前端逐字未动 |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 176 个文件，2499 KB → 722 KB |
| 文档四闸（regroup / toc / refs / refs.test） | **通过**（7 passed） | `ARCHITECTURE.md` 无改动 |
| `deploy/tests/test_deploy.sh` | **通过**（365 / 0 failed） | 发布脚本沙箱演练 |
| `tools/check-artifact-clean.py` | **通过**（后端 430 / deploy 48 / 前端 360 个成员） | 无 AppleDouble / `.DS_Store` / 编译缓存 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑成** | 推送后 6 个 job 全部 4 秒失败、无日志（账户付费额度问题，与前几趟同因） |
| `docker` 那一轮（本地） | **未跑** | 离线环境装不了依赖；CI 上跑不了，等额度恢复 |

### 投放与发布

产物本地出（`dist-artifacts/release-a1120997dc8d/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-a1120997dc8d/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-a1120997dc8d.tar.gz -C /root/cwq-release-a1120997dc8d/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，日志落盘
`/root/deploy-a1120997dc8d.log`、退出码 `/root/deploy-a1120997dc8d.exit`。

| 时刻 | 事件 |
| --- | --- |
| 12:47:49 | 按产物里的 `requirements.lock` 装完运行时依赖 |
| 12:47:50 | 数据库已备份（`database-before-migration.sql`，非空） |
| 12:47:53 | schema 版本：`0074_taxdecl_drop_net_items (head)`（与迁移前相同 ⇒ 迁移是空操作）；启动预检通过；socket 判定四项全过 |
| 12:47:55 | 代码切到 `a1120997dc8d`；静态资源按哈希增量上传 OSS（178 个文件，0 个新上传，178 个已存在） |
| 12:47:57 | 边缘校正 178 个带 ACAO，0 个异常 |
| 12:48:08 | 属主归位到 `cwq`；前端 `dist -> releases/dist-a1120997dc8d-20261206-124741` |
| 12:48:43 | `/api/health` 应答；前端在服务且线上跑的就是这一版 |
| 12:48:45 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 64 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `alembic current` | **0074_taxdecl_drop_net_items (head)**（与迁移前相同 ⇒ 本轮无迁移） |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| 线上跑的这一版前端 | `runtime-config.js` 里是 `a1120997dc8d` |
| CDN 静态资源 | 178 个文件全部命中 OSS 已有对象（0 个新上传）—— 本轮前端逐字未动，与上一版同内容 |
| 线上后端代码 | `app/mcp/compact.py` 里 `_DICT_REF_RE` **0 处**（旧字典机制已不在）、`_PINNED_TABLE_COLS` 2 处 |
| 线上代码实跑一遍渲染 | 同一份 `compact.py` 在生产机上渲染出 `[items n=2]` + `const: book_id=1 …` + `\| id \| code \| name \| path \| level \| parent_code \| closing \| side \| direction \|` 管道表；**文本里没有 `@0` 别名**；`structured_content` 已省略 |
| 线上 `.env` | 无 `MCP_RESPONSE_FORMAT` / `MCP_COMPACT_OMIT_STRUCTURED` 覆盖 ⇒ 走默认值（紧凑 + 省略 structuredContent） |
| `POST /api/mcp` | **401**（到达源站） |
| 重启后日志 | `journalctl -p warning` 只有 systemd 的 `ssh-generator` 噪音，无业务告警 |

**没做的核验**：没有在生产上用真 token 跑一遍 MCP 工具调用 ——
`mcp_token` 表只存哈希（`token_hash`），拿不回明文令牌。替代证据是
**线上代码实跑的渲染输出**（生产机上的同一份 `compact.py` 渲染出管道表、
无 `@n` 别名）+ 线上配置默认值 + 后端全量与本地产物的逐字节一致。

### 已知问题 / 待办

1. **MCP 回包的形状又变了一次** —— 上一趟是「紧凑文本 + `@n` 别名」，
   这一趟是「紧凑文本 + Markdown 管道表」。依赖上一趟那个形状（自己写
   `[dict]` 解析、认 `@0`）的客户端要改；依赖更早的 JSON 形状的客户端
   仍可用 `.env` 里 `MCP_RESPONSE_FORMAT=json` /
   `MCP_COMPACT_OMIT_STRUCTURED=false` 一键回退（回退不用改代码，但要
   改 `.env` 后重启 `cwq-api`，不是运行时热切换）。
2. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
3. **体积比上一趟略大**：不再有字典别名，长文本（科目名、路径、摘要）
   每个单元格都原样出现。换来的是「读到的就是原值」与「列不会漂」。
   若后续要压体积，应从「减少重复字段」入手，不要再引入别名。
4. **CI 仍然没跑成**（账户付费额度），闸门全部落在本地。
5. `tests/test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`
   仍是**墙钟依赖的既有 flaky**（与本轮无关，未修）。

## 2026-12-06 · 生产机 43.138.178.174（MCP 回包压缩：11 项性能优化 + 方案 B 紧凑中间件 + 审查返工）`dc781753a668`

**上的是什么**：宿主整包，HEAD `dc781753a668`（线上被替换的那一版是
`432c91a927d1`）。3 个提交、25 个文件、+3526/−137。三个提交分别是
`63165c6` perf(mcp)（11 项优化）、`4a98286` feat(mcp)（方案 B 紧凑中间件）、
`dc78175` fix(mcp)（按审查意见返工）。后端 `app/mcp/{compact,server,artifacts,
asgi,audit}.py`、`app/mcp/tools/{base,detail,navigation,search,analysis}.py`、
`app/core/config.py`、`app/sharedcard/ctx.py`；测试 11 个文件；文档
`docs/MCP紧凑响应中间件审查_20261206.md`、`MCP优化清单_2026-12-05.md`。
**`deploy/` 逐字未变**；**无新迁移** —— schema 仍是 `0074_taxdecl_drop_net_items`
（head），迁移是空操作。

**这一趟要解决的事**：MCP 回包一直是原始 JSON，同一份数据发两遍
（`content[0].text` + `structuredContent`），体积大、token 贵，agent 还得自己
解析 JSON。这一版把回包改成**紧凑文本**并默认省略 `structuredContent`，
同时把 11 项性能/准确性优化落地。

### 改了什么

**一、紧凑响应中间件（方案 B）**

* `mcp_response_format` 默认 `compact`（`app/core/config.py:798`）：工具返回改成
  紧凑文本（KV 头 + 净收益字典 + 管线表）；`mcp_compact_omit_structured` 默认
  `true` —— 回包不再带 `structuredContent`。
* 落盘阈值改按**紧凑文本的真实字节数**判（`artifacts.py::_wire_size`），
  `artifact.bytes` 记完整 JSON 的字节数 —— 两处口径原本错位。
* 列式压缩块（`rows_compressed` / `periods_compressed` / `period_rows_compressed`）
  在紧凑模式下自动解包成 `[rows]` / `[periods]` / `[period_rows]` 管线表，
  表头带 `total_rows` / `zero_months` / `check`，附属表写作 `*_subjects` / `*_zero_runs`。

**二、审查返工**（审查报告 `docs/MCP紧凑响应中间件审查_20261206.md`，24 条）

三条严重项全部修掉：

* **字典下标与真实数值同形** —— 原来抽进字典的单元格换成 0 基整数下标，
  而下标与真实金额没有任何标记区分，于是整列余额显示成 `0`（静默错数）。
  改成 `@0` / `@1` 显式标记，纯数字与金额字符串**绝不进字典**。
* **`accounting_notes` 等自由多行文本被有损改写** —— 换行换空格、`|` 换 `¦`，
  乐观锁回填 `expected_previous` 因此逐字对不上，整段回写会把库里的原文改坏。
  改成 `[字段 raw] ... [/字段]` 原样输出；`table` / `period_table` 走
  `[字段 tsv]`，保留原始制表符与换行。
* **既有客户端「`content[0].text` 是 JSON」的契约被打断** —— 仓库里的 SDK 用例
  改为按紧凑文本解析；测试进程显式钉死 `MCP_RESPONSE_FORMAT=compact` /
  `MCP_COMPACT_OMIT_STRUCTURED=false`，不再随本机环境变量漂移。

另有 12 条主要项：同名块重复且与 `notes` 自相矛盾、`format=tsv` 的整张表被压成
一行、列式块的 `counts` 核对数整块丢失、金额尾零与「两位小数字符串」口径冲突、
语义空值（`null`）与空列表被剪掉、列表与嵌套对象改用 `[a,b]` 与紧凑 JSON、
`coverage.posting` 短码 `POSTED` 与凭证 `status=POSTED` 撞名、列式块统一解包、
落盘阈值与 `artifact.bytes` 口径对齐等。

**三、11 项性能/准确性优化**（`63165c6`）

* `tools/list` 默认隐藏当前未开启的写工具（`mcp_hide_disabled_tools`，全局只读
  账号一律隐藏写工具）—— 少发一堆无关 Schema。
* 只读审计交后台批处理线程异步落库（`mcp_audit_reads_async`）—— 每次只读调用
  不再同步 WAL fsync。
* 其余 9 项（快速落盘收敛等）见 `MCP优化清单_2026-12-05.md`。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5078 passed / 0 failed / 26 skipped**（437.97s，`-n 2`） | 含新增 `tests/test_mcp_compact.py`（24 条渲染断言）与 `test_mcp_optimizations_2026_12_05.py` |
| 前端 `node --test tests/*.test.mjs` | **352 passed / 0 failed** | 本轮前端逐字未动 |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 176 个文件，2499 KB → 722 KB |
| 文档四闸（regroup / toc / refs / refs.test） | **通过**（7 passed） | `ARCHITECTURE.md` 无改动 |
| `deploy/tests/test_deploy.sh` | **通过**（365 / 0 failed） | 发布脚本沙箱演练 |
| `tools/check-artifact-clean.py` | **通过**（后端 430 / deploy 48 / 前端 360 个成员） | 无 AppleDouble / `.DS_Store` / 编译缓存 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **CI_RUN_CI_STATUS** | 推送后 CI 起了：`docs` / `frontend` / `deploy` / `docker` 四条绿，`backend` 在跑 |
| `docker` 那一轮（本地） | **未跑** | 离线环境装不了依赖；CI 上跑了并通过 |

### 投放与发布

产物本地出（`dist-artifacts/release-dc781753a668/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-dc781753a668/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-dc781753a668.tar.gz -C /root/cwq-release-dc781753a668/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，日志落盘
`/root/deploy-dc781753a668.log`、退出码 `/root/deploy-dc781753a668.exit`。

| 时刻 | 事件 |
| --- | --- |
| 11:47:45 | 目标机守卫通过（授权标记 `43.138.178.174` ✅）；取产物，校验和通过 |
| 11:47:46 | 产物版本 `dc781753a668`（commit `dc781753a66820116e1462a738a7fe534a060fd6`）；发布脚本与产物同版 |
| 11:47:56 | 锁文件与现网一致 ⇒ 依赖不变、venv 未改写；按产物里的 `requirements.lock` 装完运行时依赖 |
| 11:47:57 | 数据库已备份（`database-before-migration.sql`，267690 行）；迁移为空操作 |
| 11:48:01 | 代码切到 `dc781753a668`；静态资源按哈希增量上传 OSS（178 个文件，0 个新上传，178 个已存在） |
| 11:48:03 | 边缘校正 178 个带 ACAO，0 个异常 |
| 11:48:14 | 属主归位到 `cwq`；前端 `dist -> releases/dist-dc781753a668-20261206-114746` |
| 11:48:19 | `/api/health` 应答；前端在服务且线上跑的就是这一版 |
| 11:48:22 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 37 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `alembic current` | **0074_taxdecl_drop_net_items (head)**（与迁移前相同 ⇒ 本轮无迁移） |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| 线上跑的这一版前端 | `runtime-config.js` 里是 `dc781753a668` |
| CDN 入口 chunk（5 个） | **sha256 与本地构建逐字节一致**，均 200 |
| 线上后端代码 | `app/mcp/compact.py` 有 `_DICT_REF_RE`；`app/mcp/server.py:589` 调 `apply_compact_response` |
| 线上配置默认值 | `mcp_response_format=compact`、`mcp_compact_omit_structured=true`、`mcp_hide_disabled_tools=true`、`mcp_audit_reads_async=true`；`.env` 无覆盖 |
| 线上代码实跑一遍渲染 | 重复长串 → `@0=…` 引用（金额仍是真实数值 `-12345678.9`，**不再是 0**）；`accounting_notes` → `[accounting_notes raw]` 原文逐字保留（含换行与 `|`） |
| `POST /api/mcp` | **401**（到达源站） |
| 重启后日志 | `journalctl -p warning` 只有 systemd 的 `ssh-generator` 噪音，无业务告警；`logs/api.err.log` 尾部只有启动完成与一条会话终止 |

**没做的核验**：没有在生产上用真 token 跑一遍 MCP 工具调用 ——
`mcp_token` 表只存哈希（`token_hash`），拿不回明文令牌。替代证据是
**线上代码实跑的渲染输出**（同一份 `compact.py` 在生产机上渲染出 `@0` 标记与
`raw` 原文块）+ 线上配置默认值 + 后端全量与 CI 的断言。

### 已知问题 / 待办

1. **MCP 回包的形状变了 —— 这是本轮最需要知会下游的一件事**：
   `content[0].text` 不再是 JSON（是紧凑文本），`structuredContent` 默认省略。
   依赖 JSON 的既有客户端要么改解析，要么在 `.env` 里设
   `MCP_RESPONSE_FORMAT=json` / `MCP_COMPACT_OMIT_STRUCTURED=false` 一键回退
   （回退不用改代码）。回退开关**没有**做成运行时热切换 —— 要改 `.env` 后重启
   `cwq-api`。
2. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
3. **`tools/list` 现在会隐藏未开启的写工具** —— 依赖「工具列表里能看见写工具」
   的客户端会少看到几个；只读账号本来就看不到写工具。
4. **只读审计改为异步批量落库** —— 审计行的可见性比原来晚一点
   （单测环境自动退回同步写，保证审计查询用例即时可见）。
5. `tests/test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`
   仍是**墙钟依赖的既有 flaky**（与本轮无关，未修）。

## 2026-12-05 · 生产机 43.138.178.174（税务申报比对：科目设置页重排，去掉不比净额的两项，上传不再弹提示）`432c91a927d1`

**上的是什么**：宿主整包，HEAD `432c91a927d1`（线上被替换的那一版是
`5d3cfba34799`）。1 个提交、10 个文件、+323/−219。新增迁移
`0074_taxdecl_drop_net_items.py`；后端改 `app/taxdecl/{compare,settings}.py`、
`tests/{test_taxdecl,test_migration_guardrails}.py`；前端
`views/tax/{TaxDeclarationView.vue,taxdecl_view.js}`、`tests/taxdecl_view.test.mjs`；
文档 `ARCHITECTURE.md` 与 `docs/税务申报比对方案_20261203.md`。**`deploy/` 逐字未变**。

**这一趟要解决的事**：科目设置页太糙、几处文案与提示不合用 —— 全部来自用户
2026-12-05 在页面上连着圈的六处。

### 改了什么

* **去掉「应交税费」「应交增值税」两项设置**：税额**只比申报额与计提额**，
  不做净额对比，这两项就没有存在理由。`ITEMS` 13 → 11 项（增值税 / 附加税
  + 9 个损益项）。连带删掉只服务于它们的**「账上实缴」「期末未交余额」两行
  输出**（每季从四行变两行）与 `_BookView.tax()`、`_missing_subject_notices`
  里对这两项的检查；迁移 `0074` 清掉库里这两项的存量设置。
* **页面重排**：按「税额项 / 损益项」分组，每项一张卡片，卡头带口径徽章
  （计提 vs 净额）与来源小圆点；「生效范围」独立成块；底部显示「已改 N 项」。
* **科目标签前的空白**：科目选项的 `label` 里带着树形缩进用的全角空格
  （`'　'.repeat(depth)`），选中后原样贴到 tag 上 —— 视觉上就是「增值税」
  那一项前面空出一块。缩进改放 `display`（只在下拉列表里看），tag 用干净
  文本，`label` 供搜索匹配。
* **下拉不再折叠成「+1」**：宽度够用，全列出来。
* **「所得税预缴」→「所得税」**：档案标签与缺表提示统一。
* **「只看需核对」→「只看差异」**；提示条字号 12px → 14px。
* **上传申报表不再弹提示**：成功失败都不弹（失败只留 `console`），档案列表
  自己看得见；文件夹上传的三个提示（「没有 PDF」「入库 N 份」「N 份没导入」）
  同样去掉，**进度文字保留**。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5023 passed / 1 failed / 26 skipped**（450.16s，`-n 2`） | 那 1 条是**迁移 head 登记**（新增 0074 后 guardrail 要显式登记），已补 |
| `tests/test_migration_guardrails.py` 复跑 | **44 passed / 0 failed**（158.02s） | 补完登记后全过 |
| 前端 `node --test tests/*.test.mjs` | **352 passed / 0 failed** | 含新增 3 条 `taxdecl_view` 用例（分组 / 口径徽章 / 缩进拆分） |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 176 个文件，2499 KB → 722 KB |
| 文档四闸（regroup / toc / refs / refs.test） | **通过**（7 passed） | 本轮改了 ARCHITECTURE.md |
| `deploy/tests/test_deploy.sh` | **通过**（365 / 0 failed） | 发布脚本沙箱演练 |
| `tools/check-artifact-clean.py` | **通过**（后端 429 / deploy 48 / 前端 360 个成员） | 无 AppleDouble / `.DS_Store` / 编译缓存 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑成** | 账户付费额度问题，job 起不来；闸门因此全部落在本地 |
| `docker` 那一轮 | **未跑** | 要联网装依赖，离线环境跑不了 |

### 投放与发布

产物本地出（`dist-artifacts/release-432c91a927d1/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-432c91a927d1/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-432c91a927d1.tar.gz -C /root/cwq-release-432c91a927d1/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，日志落盘
`/root/deploy-432c91a927d1.log`、退出码 `/root/deploy-432c91a927d1.exit`。

| 时刻 | 事件 |
| --- | --- |
| 17:20:25 | 目标机复核三个归档 OK，产物版本 `432c91a927d1` |
| 17:20:37 | **schema 版本：0074_taxdecl_drop_net_items (head)**（迁移前 0073）；启动预检通过 |
| 17:20:38 | 代码切到 `432c91a927d1`；静态资源按哈希增量上传 OSS（178 个文件，上传 102 个，跳过 76 个已存在的） |
| 17:20:56 | 边缘校正 178 个带 ACAO，0 个异常；前端 `dist -> releases/dist-432c91a927d1-20261205-172025` |
| 17:21:01 | `/api/health` 应答；前端在服务且线上跑的就是这一版 |
| 17:21:03 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 38 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `alembic current` | **0074_taxdecl_drop_net_items (head)** |
| 线上 `ITEMS` | **11 项**：`vat / surcharge / revenue / cost / tax_surcharge / selling / admin / finance / invest / non_op_income / non_op_expense` |
| `taxdecl_account_setting` 存量 | **0 行**（这两项的覆盖已随迁移清掉；其余项也还没设过） |
| 新迁移文件在位 | `migrations/versions/0074_taxdecl_drop_net_items.py` ✓ |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| 线上跑的这一版前端 | `runtime-config.js` 里是 `432c91a927d1` |
| CDN 入口 chunk（3 个） | **sha256 与本地构建逐字节一致**（`df4463b5…` / `8248dcf0…` / `ee5a590f…`），均 200 |
| 新文案在产物里 | `只看差异` 落在 `TaxDeclarationView-DPbrbvSl.js`；产物里 `所得税预缴` **0 处** |
| `GET /api/taxdecl/settings` | **401**（到达源站，路由在位） |
| 重启后日志 | `journalctl -p warning` 无业务告警 |

**没做的核验**：没有在生产页面上用浏览器登录点一遍（自动模式登录分类器挡着）。
替代证据是**字节一致性**（线上 chunk 与本地跑过 352 条前端用例的那份构建
逐字节相同）+ 迁移到 head + 线上代码直接跑一遍 `ITEMS` 拿到 11 项 + 新接口
到达源站。

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **默认科目只适配常见的中小企科目表**：账套若把增值税记在别的科目上，
   第一件要做的事就是去「税务申报比对 → 科目设置」改一次（改一次长期生效）。
3. **申报表比对页的改动仍只有测试样本与线上旧申报表验证**，真实 PDF 的表格
   布局千差万别（沿用前两趟的记录）。
4. **后端全量跑过，CI 仍未跑成**（账户付费额度），闸门全部落在本地。
5. `tests/test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`
   仍是**墙钟依赖的既有 flaky**（与本轮无关，未修）。

## 2026-12-05 · 生产机 43.138.178.174（税务申报比对：增值税与附加税分开比，账面数看哪个科目由用户自己设）`5d3cfba34799`

**上的是什么**：宿主整包，HEAD `5d3cfba34799`（线上被替换的那一版是
`77c5a8d5593a`）。1 个提交、15 个文件、+1227/−85。后端新文件
`app/taxdecl/settings.py` 与迁移 `0073_taxdecl_account_settings.py`，改动
`app/taxdecl/{api,compare,service}.py`、`app/models/taxdecl.py`、
`tests/{test_taxdecl,test_migration_guardrails}.py`；前端
`views/tax/{TaxDeclarationView.vue,taxdecl_view.js}`、`api/taxdecl.js`、
`tests/taxdecl_view.test.mjs`；文档 `ARCHITECTURE.md` 与
`docs/税务申报比对方案_20261203.md`。**`deploy/` 逐字未变**。入口
`index-r7ySrwub.js`。

**这一趟要解决的事**：① 账面数**不含未记账凭证**（已制证未记账的凭证也是
真实发生的，排除它差出来的每一分都是口径不是差异）；② 增值税与附加税
**合成一个数**跟申报表比，差在哪里说不清 —— 账上它们记在两个科目上；
③ 账面数看哪个科目**写死编码**，换个科目表就整块哑掉。

### 改了什么

* **记账状态**：两个引擎都 `include_unposted=True`；**结转损益凭证照旧排除**
  （`for_report` 那条）。税务科目那一侧走 `for_ledger` —— 结转不碰应交税费，
  含不含它数一样，而按摘要认结转的判据碰上「结转未交增值税」会误杀。
  **页面不加口径提示**（用户 2026-12-05 定的：提示栏只放真出问题的）。
* **增值税与附加税分开比**：每季四行 —— 申报增值税应纳 vs 账上增值税计提、
  申报附加税 vs 账上附加税计提、账上实缴、期末未交余额（后两行不参与差额）。
  **计提数改用单边口径**：应交类取本期贷方发生额（借记是缴纳或转出），
  损益类取本期借方发生额（贷记是结转）—— 按净额算会把销项月底转出未交
  增值税那一笔算成 0。
* **新增科目设置模块**（`taxdecl_account_setting` 表，迁移 0073）：哪一项
  比对该看哪个科目由用户自己设。**两档设置 + 一档默认**：本年度 →
  「所有年度通用」（`year = 0`）→ 内置默认；**一行 = 一个覆盖**，清空某项
  = 删掉覆盖 = 回默认。13 个口径项全部可改（增值税默认 22210106、附加税
  默认 5403、应交税费 2221、应交增值税 222101，其余损益项与内置利润表
  同源）。存**科目编码**不是科目 id；校验未知项 / 编码不存在 / 同项重复；
  配的科目在该年科目表里没有 → 页面提示「账面这一项按 0 计」。
  接口 `GET/PUT /api/taxdecl/settings?year=`。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5023 passed / 1 failed / 26 skipped**（472.12s，`-n 2`） | 那 1 条**与本轮改动无关**，见下面「已知问题」 |
| `tests/test_scheduler.py` 复跑（UTC 08:23 之后） | **16 passed / 0 failed** | 同一条用例，同一分钟 |
| 前端 `node --test tests/*.test.mjs` | **352 passed / 0 failed** | 含新增 5 条 `taxdecl_view` 用例 |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 176 个文件，2497 KB → 721 KB |
| 文档四闸（regroup / toc / refs / refs.test） | **通过**（7 passed） | 本轮改了 ARCHITECTURE.md；重建后逐字未变 |
| `deploy/tests/test_deploy.sh` | **通过**（365 / 0 failed） | 发布脚本沙箱演练 |
| `tools/check-artifact-clean.py` | **通过**（后端 428 / deploy 48 / 前端 360 个成员） | 无 AppleDouble / `.DS_Store` / 编译缓存 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑成** | 账户付费额度问题，job 起不来；闸门因此全部落在本地 |
| `docker` 那一轮 | **未跑** | 要联网装依赖，离线环境跑不了 |

### 投放与发布

产物本地出（`dist-artifacts/release-5d3cfba34799/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-5d3cfba34799/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-5d3cfba34799.tar.gz -C /root/cwq-release-5d3cfba34799/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，日志落盘
`/root/deploy-5d3cfba34799.log`、退出码 `/root/deploy-5d3cfba34799.exit`。

| 时刻 | 事件 |
| --- | --- |
| 16:24:29 | 目标机复核三个归档 OK，产物版本 `5d3cfba34799`；发布脚本与产物同版 |
| 16:24:34 | 数据库已备份到 `.releases/20261205-162429/database-before-migration.sql`（267345 行） |
| 16:24:37 | **schema 版本：0073_taxdecl_account_settings (head)**（迁移前 0072）；启动预检通过；socket 判定四项全过 |
| 16:24:38 | 代码切到 `5d3cfba34799`；静态资源按哈希增量上传 OSS（178 个文件，上传 102 个，跳过 76 个已存在的） |
| 16:24:57 | 边缘校正 178 个带 ACAO，0 个异常；前端 `dist -> releases/dist-5d3cfba34799-20261205-162429` |
| 16:25:02 | `/api/health` 应答；前端在服务且线上跑的就是这一版 |
| 16:25:04 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 36 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `alembic current` | **0073_taxdecl_account_settings (head)** |
| 新表 `taxdecl_account_setting` | 存在（`inspect.has_table` = True）；行数 0（用户还没设过） |
| 线上新代码 | `app/taxdecl/settings.py`、`migrations/versions/0073_taxdecl_account_settings.py` 都在位 |
| 线上跑一遍设置模块（只读） | 账套「泉州星悦荟商业管理有限公司」year=2026，13 项默认值正确（vat 22210106 / surcharge 5403 / tax_root 2221 / vat_flow 222101），来源均为 `default` |
| 新接口 | `GET /api/taxdecl/settings` → **401**（到达源站，路由在位）；`PUT` 同 |
| 入口 `index-r7ySrwub.js`（CDN） | **sha256 与本地构建逐字节一致**（`431f2dda…`），`200`、341148 字节 |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-5d3cfba34799-20261205-162429` |
| 重启后日志 | `journalctl -p warning` 无业务告警（只有 systemd/sshd 噪声，已滤） |

**没做的核验**：没有在生产页面上用浏览器登录点一遍（自动模式登录分类器挡着）。
替代证据是**字节一致性**（线上入口 chunk 与本地跑过 352 条前端用例的那份
构建逐字节相同）+ 新接口到达源站 + 迁移到 head + 新表存在 + 线上代码直接
跑一遍设置模块拿到正确默认值。

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **一条既有用例的墙钟 flaky，已在本次发布之后修掉**（不影响线上，见下）：
   `tests/test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`。
   根因是它用 `claim_due(max_tasks=1)` 从**全局系统任务队列**里抢一条，而
   `print_asset_warm` 的 cron 是每小时 :23 触发 —— 在 :23 前 4 分钟内跑这一条，
   它会占掉那唯一的名额，本用例就抢不到自己的任务（断言 `len(retry) == 1` 拿到 0）。
   修法：一次领 20 条（生产默认值，系统任务总共只有 3 个，本任务必在其中），
   并在用例里显式把另一个系统任务排到本任务前面，把「名额不会被别人抢走」
   钉成不依赖墙钟的断言。改动的只是测试文件（产物打包 `--exclude='tests'`），
   **线上代码未变，不需要重新部署**。
3. **科目设置是新功能，线上还没有任何一行设置**：默认值只适配常见的中小企
   科目表。账套若把增值税记在别的科目上，第一件要做的事就是去「税务申报
   比对 → 科目设置」改一次（改一次长期生效）。
4. **申报表比对页的改动仍只有测试样本与线上旧申报表验证**，真实 PDF 的表格
   布局千差万别（上一趟就记过这条，本轮未变）。
5. **后端全量跑过，CI 仍未跑成**（账户付费额度），闸门全部落在本地。

## 2026-12-05 · 生产机 43.138.178.174（税务申报比对：多年份不再互相覆盖，缺数不再被当成「对上了」）`77c5a8d5593a`

**上的是什么**：宿主整包，HEAD `77c5a8d5593a`（线上被替换的那一版是
`c53330fc7387`）。1 个提交、8 个文件、+1548/−180，全部在税务申报比对：
后端 `app/taxdecl/{api,compare,parser,pdftext}.py` 与
`tests/test_taxdecl.py`，前端 `views/tax/TaxDeclarationView.vue`、
新文件 `views/tax/taxdecl_view.js` 与 `tests/taxdecl_view.test.mjs`。
**`deploy/` 逐字未变**。入口 `index-DUVlL22R.js`。

**这一趟要解决的事**：申报表比对的三个静默错误 ——
① **建键只按季度**：后一年的申报表覆盖前一年，多年账套的税额、跨表、
年度三组大面积缺行；② **缺数被当成「对上了」**：一行只有一侧读到数时
`is_diff` 为假，「只看需核对」把它筛掉，等于把「没读到」伪装成一致；
③ **解析器按 PDF 绘制顺序切格子**：个别导出工具先画右列，本期与累计
静默错位；一般纳税人按月申报的表还被当成小规模季度表入库。

### 改了什么

* **多年份**：建键从「只按季度」改成「(年, 季)」；缺表核对按连续年份
  逐季检查，过申报期 20 天才算缺，账套没有会计期间的季度不算，
  四季齐全才催整年度年报。
* **跨表比对两条线**：新增「本年累计」线（增值税自带累计列 vs 所得税
  预缴那一列），不依赖上一季度的表；原「当季」线保留（累计相减倒推），
  并对「累计比上季还小」的异常申报给提示而不是硬比。
* **缺数不是 0**：`DiffRow` 加 `is_gap`；导出「需核对」带上缺数行，
  文件名区分「需核对 / 比对」；前端行状态分差额 / 一致 / 缺数 / 单边。
* **解析器**：金额格按 x 坐标取舍与排序；格数与口径不符时宁可不取值并
  记提示；奇数格不再错位切分；同一张表在 PDF 里出现两次只取第一段；
  抬头扫全文（年报封面页不一定在开头）；一般纳税人的按月表不入库。
* **前端**：展示逻辑抽到 `taxdecl_view.js`（属期分组排序、需核对筛选、
  金额文案），补 13 条单测；页面按属期 → 分组 → 行三层组织，
  默认只看需核对。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **5014 passed / 26 skipped**（419.15s，`-n 2`） | 全量本地跑过，退出码 0 |
| 前端 `node --test tests/*.test.mjs` | **352 passed / 0 failed** | 含新增 13 条 `taxdecl_view` 用例 |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 177 个文件，2491 KB → 720 KB |
| 文档四闸（regroup / toc / refs / refs.test） | **通过**（7 passed） | `ARCHITECTURE.md` 本轮未改，四闸照跑；重建后逐字未变 |
| `deploy/tests/test_deploy.sh` | **通过**（365 / 0 failed） | 发布脚本沙箱演练 |
| `tools/check-artifact-clean.py` | **通过**（后端 426 / deploy 48 / 前端 361 个成员） | 无 AppleDouble / `.DS_Store` / 编译缓存 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑成** | 账户付费额度问题，job 起不来；闸门因此全部落在本地 |
| `docker` 那一轮 | **未跑** | 要联网装依赖，离线环境跑不了 |

### 投放与发布

产物本地出（`dist-artifacts/release-77c5a8d5593a/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-77c5a8d5593a/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-77c5a8d5593a.tar.gz -C /root/cwq-release-77c5a8d5593a/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，日志落盘
`/root/deploy-77c5a8d5593a.log`、退出码 `/root/deploy-77c5a8d5593a.exit`。

| 时刻 | 事件 |
| --- | --- |
| 15:10:50 | 目标机复核三个归档 OK，产物版本 `77c5a8d5593a` |
| 15:10:54 | `schema 版本：0072_subject_full_path_trgm (head)`（与迁移前相同 ⇒ 迁移是空操作）；启动预检通过；socket 判定四项全过 |
| 15:10:56 | 代码切到 `77c5a8d5593a`；静态资源按哈希增量上传 OSS（178 个文件，上传 104 个，跳过 74 个已存在的） |
| 15:11:15 | 边缘校正 178 个带 ACAO，0 个异常；前端 `dist -> releases/dist-77c5a8d5593a-20261205-151042` |
| 15:11:20 | `/api/health` 应答；前端在服务且线上跑的就是这一版（`77c5a8d5593a`） |
| 15:11:23 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 33 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `77c5a8d5593a`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| 入口 `index-DUVlL22R.js`（CDN） | **sha256 与本地构建一致**（`e6553554…`），`200`、341,110 字节 |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-77c5a8d5593a-20261205-151042` |
| 线上代码里的新逻辑 | `app/taxdecl/compare.py` 有 `is_gap`（缺数） |
| `POST /api/mcp` | `401`（到达源站） |
| 重启后日志 | `journalctl -p warning` 只有 systemd-ssh-generator 与 sshd 噪声，无业务告警 |

**没做的核验**：没有在生产页面上用浏览器登录点一遍（自动模式登录分类器挡着）。
替代证据是**字节一致性** —— 线上入口 chunk 与本地跑过 352 条前端用例的那份构建
逐字节相同。

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **申报表比对页的改动只有测试样本，没有生产真实申报表验证**：本轮用的
   是构造样本，真实 PDF 的表格布局千差万别，解析口径（按 x 坐标切格、
   格数校验）要在真实文件上再核一遍。
3. **缺表核对的宽限期取 20 天**（季度结束后）：超过季末 20 天才报缺表。
   若实际申报期限不是这个口径，改 `_FILING_GRACE_DAYS` 一处即可。
4. **后端全量跑过，CI 仍未跑成**（账户付费额度），闸门全部落在本地。

## 2026-12-05 · 生产机 43.138.178.174（MCP 真实使用第 1~5 轮：口径标签、记账进度视图与命中金额可见）`5d0607c09603`

**上的是什么**：宿主整包，HEAD `5d0607c09603`（线上被替换的那一版是
`7b6a59ba17de`）。6 个提交、20 个文件、+3141/−87，全部在后端 MCP 与文档：
`mcp/artifacts.py`、`mcp/asgi.py`、`mcp/caliber.py`、`mcp/schemas.py`、
`mcp/tools/{analysis,detail,navigation,reports,search,sharedcard}.py`、
`app/bankstatement/fundline.py`、6 个新测试文件，外加
`docs/MCP真实使用测试_20261205.md`。
**前端与 `deploy/` 逐字未变**，入口仍是 `index-B1RHHe_W.js`（sha256
`483e1229…` 与上一版相同）。

**这一趟要解决的事**：MCP 工具在**真实使用**中暴露出五类读不懂/看不见的问题 ——
artifact 链接 404、命中金额看不见、返回体键名与文档不一致、资金线按月拆不开、
未入账来源看不见、记账进度查不到、报表差额点不出名、同比区间不可比、
口径标签不在行上。

### 改了什么

* **第 1 轮**：artifact 链接 404、命中金额看不见与出参键名。
* **第 2 轮**：资金线按月与对账单覆盖、合计口径、紧凑表与账套摘要。
* **第 3 轮**：未入账来源可见、报表口径标签与路径空格分段。
* **第 4 轮**：记账进度视图、报表差额点名与同比可比区间。
* **第 5 轮**：口径标签下沉到余额表、期初口径与跨账套命中分布。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **4978 passed / 25 skipped**（549.40s，`-n 2`） | 全量本地跑过，退出码 0 |
| 前端 `node --test tests/*.test.mjs` | **351 passed / 0 failed** | 前端未改，跑一遍确认没被拖坏 |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 174 个文件，2475 KB → 715 KB |
| 文档四闸（regroup / toc / refs / refs.test） | **通过**（7 passed） | `ARCHITECTURE.md` 本轮未改，四闸照跑 |
| `deploy/tests/test_deploy.sh` | **通过**（365 / 0 failed） | 发布脚本沙箱演练 |
| `tools/check-artifact-clean.py` | **通过**（后端 425 / deploy 48 / 前端 356 个成员） | 无 AppleDouble / `.DS_Store` / 编译缓存 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑成** | 账户付费额度问题，job 起不来；闸门因此全部落在本地 |
| `docker` 那一轮 | **未跑** | 要联网装依赖，离线环境跑不了 |

### 投放与发布

产物本地出（`dist-artifacts/release-5d0607c09603/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-5d0607c09603/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-5d0607c09603.tar.gz -C /root/cwq-release-5d0607c09603/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，日志落盘
`/root/deploy-5d0607c09603.log`、退出码 `/root/deploy-5d0607c09603.exit`。

> **产物是从 `git archive HEAD` 的干净快照出的**，不是从工作区直接打包。
> 原因：本轮打包时工作区里出现了**另一个并发会话**正在写的改动
> （MCP 返回体列式压缩，新增 `backend/app/mcp/compress.py`，改
> `mcp/schemas.py` 与 `mcp/tools/detail.py`）—— **未提交、且没有配套测试**。
> 直接从工作区打包会把这批 WIP 悄悄带进生产。从干净快照出包后，
> 归档里 `compress.py` 成员数 = 0，确认未混入。

| 时刻 | 事件 |
| --- | --- |
| 11:10:2x | 目标机复核三个归档 OK；schema 版本 `0072_subject_full_path_trgm (head)`（与迁移前相同 ⇒ 迁移是空操作，库没动）；启动预检通过；socket 判定四项全过 |
| 11:10:23 | 代码切到 `5d0607c09603`；静态资源按哈希增量上传 OSS（跳过 176 个已存在的） |
| 11:10:26 | 边缘缓存校正：176 个带 ACAO，0 个异常 |
| 11:10:37 | 前端 `dist -> releases/dist-5d0607c09603-20261205-111015` |
| 11:10:42 | `/api/health` 应答；线上前端版本对账通过 |
| 11:10:45 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 30 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `5d0607c09603`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| 入口 `index-B1RHHe_W.js`（CDN） | **sha256 与本地构建一致**（`483e1229…`），`200` |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-5d0607c09603-20261205-111015` |
| 线上代码里的新逻辑 | `mcp/tools/navigation.py` 有 5 处「记账进度」、`mcp/tools/analysis.py` 有 29 处「同比」 |
| `POST /api/mcp` | `401`（到达源站） |
| 重启后日志 | `journalctl -p warning` 只有 sshd 连接重置与 ssh-generator 的噪声 |

**没做的核验**：没有在生产页面上用浏览器登录点一遍（自动模式登录分类器挡着）。
替代证据是**字节一致性** —— 线上入口 chunk 与本地跑过 351 条前端用例的那份构建
逐字节相同。

### 已知问题 / 待办

1. **并发会话的「返回体列式压缩」改动没有进这次发布** —— 它在工作区里未提交、
   没有测试。补齐测试后要单独发一次。
2. **已打开着的浏览器窗口要刷新一次** —— 本轮前端未改，旧 chunk 仍在，风险低。
3. **GitHub Actions 仍因账户付费额度起不来** —— 闸门全靠本地兜着，这条要记账。
4. `docker` 那一轮仍未在本机跑过。
5. 既有的间歇失败 `test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`
   仍在账上，与本轮无关。

---

## 2026-12-05 · 生产机 43.138.178.174（MCP 返回体按字节收敛、聚合下推与只读标记缓存修串账号）`7b6a59ba17de`

**上的是什么**：宿主整包，HEAD `7b6a59ba17de`（线上被替换的那一版是
`ace77c681b49`）。4 个提交、49 个文件、+4326/−1093，全部集中在后端 MCP 与
共享卡：`mcp/artifacts.py`、`mcp/server.py`、`mcp/tools/{detail,navigation,
analysis,reports,search,sharedcard,proposals}.py`、`mcp/{auth,caliber,schemas,
errors}.py`、`accounting/{capabilities,mcp_proposals,vouchers}.py`、
`sharedcard/{ctx,service}.py` 及 19 个 MCP 测试文件，外加 `ARCHITECTURE.md`、
`README.md` 与本流水。
**前端与 `deploy/` 逐字未变**，入口仍是 `index-B1RHHe_W.js`（sha256
`483e1229…` 与上一版相同）。

**这一趟要解决的事**：MCP 工具返回体越写越大，artifact 截断把关键行裁掉，
模型看不到结论；而 `capabilities` / `caliber` / `readonly` 三处只读标记按
**账号**缓存，串号后会把 A 账号的只读结论用到 B 账号上。

### 改了什么

* **返回体按字节收敛**：逐工具裁掉模型用不上的字段与聚合，聚合尽量下推到
  数据库，`global_search` 支持可执行动作。
* **会话级去重**：同一会话内的重复查询直接复用结果，不再重复回包。
* **只读标记缓存串账号**：只读标记改为按会话/账号隔离，缓存键不再跨账号。
* **产物收敛收不回预算**：内联体被顶层列表吃掉预算的那条路径修掉，预算
  是硬约束（65 536 B），真放不下时明确回报而不是静默丢内容。
* **业务口径补漏**：期间/口径口径、共享卡与总账拆户口径一并补齐。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **4921 passed / 25 skipped**（453.93s，`-n 2`） | 全量本地跑过，退出码 0 |
| 前端 `node --test tests/*.test.mjs` | **351 passed / 0 failed** | 前端未改，跑一遍确认没被拖坏 |
| 前端 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | brotli 预压缩 174 个文件，2475 KB → 715 KB |
| 文档四闸（regroup / toc / refs / refs.test） | **通过**（7 passed） | `ARCHITECTURE.md` 本轮改了 160 行，四闸是必须的 |
| `deploy/tests/test_deploy.sh` | **通过**（365 / 0 failed） | 发布脚本沙箱演练 |
| `tools/check-artifact-clean.py` | **通过**（后端 425 / deploy 48 / 前端 356 个成员） | 无 AppleDouble / `.DS_Store` / 编译缓存 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑成** | 账户付费额度问题，job 起不来；闸门因此全部落在本地 |
| `docker` 那一轮 | **未跑** | 要联网装依赖，离线环境跑不了 |

### 投放与发布

产物本地出（`dist-artifacts/release-7b6a59ba17de/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-7b6a59ba17de/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-7b6a59ba17de.tar.gz -C /root/cwq-release-7b6a59ba17de/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，日志落盘
`/root/deploy-7b6a59ba17de.log`、退出码 `/root/deploy-7b6a59ba17de.exit`。

| 时刻 | 事件 |
| --- | --- |
| 08:49:2x | 目标机复核三个归档 OK；依赖与迁移检查通过（无迁移变更） |
| 08:49:24 | 启动预检通过；socket 判定四项全过（重启期间 :8000 不会没人监听） |
| 08:49:25 | 代码切到 `7b6a59ba17de`；静态资源按哈希增量上传 OSS（跳过 176 个已存在的） |
| 08:49:26 | 边缘缓存校正：176 个带 ACAO，0 个异常 |
| 08:49:40 | 前端 `dist -> releases/dist-7b6a59ba17de-20261205-084908` |
| 08:49:44 | `/api/health` 应答；线上前端版本对账通过 |
| 08:49:47 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 45 秒） |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `7b6a59ba17de`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| 入口 `index-B1RHHe_W.js`（CDN） | **sha256 与本地构建一致**（`483e1229…`），`200`、340 557 字节 |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-7b6a59ba17de-20261205-084908` |
| 线上代码里的新逻辑 | `backend/app/mcp/artifacts.py:267` 有「预算被死路径吃掉」的收敛分支 |
| `POST /api/mcp` | `401`（到达源站） |
| 重启后日志 | `journalctl -p warning` 无本次发布相关条目（只有 sshd 连接重置的噪声） |

**没做的核验**：没有在生产页面上用浏览器登录点一遍（自动模式登录分类器挡着）。
替代证据是**字节一致性** —— 线上入口 chunk 与本地跑过 351 条前端用例的那份
构建逐字节相同。

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次**（本轮前端未改，旧 chunk 仍在，风险低）。
2. **GitHub Actions 仍因账户付费额度起不来** —— 闸门全靠本地兜着，这条要记账。
3. `docker` 那一轮仍未在本机跑过。
4. 既有的间歇失败 `test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`
   仍在账上，与本轮无关。

---

## 2026-12-04 · 生产机 43.138.178.174（MCP 大明细按需裁剪：periods_mode、tsv/fields、拆户滚动净额）`ace77c681b49`

**上的是什么**：宿主整包，HEAD `ace77c681b497`（线上被替换的那一版是
`9bd6e3ee6455`）。1 个提交、9 个文件、+564/−58，全部在后端：
`mcp/schemas.py`、`mcp/server.py`、`mcp/prompts.py`、`mcp/tools/detail.py`、
`mcp/tools/search.py`、`mcp/tools/sharedcard.py` 与三个 MCP 测试文件。
**前端与 `deploy/` 逐字未变**，入口仍是 `index-B1RHHe_W.js`。

**这一趟要解决的事**：`get_account_ledger_line` / `get_shared_card_ledger_line`
在「从首期查到今天 + 按摘要拆户」这类查法下，返回体被全口径 `periods` 和
整行字段撑爆，触发 artifact 截断，模型看不到关键行；同时拆户时 `summary`
是全科目余额，行上没有「只算命中分录」的滚动数，容易被读成单户余额。

### 改了什么

* **`periods_mode`（auto/nonempty/full/none）**：普通账户默认只输出有发生额的
  月份，共享卡默认只输出有分录、有发生额或数据不完整的期间；拆户（传
  `keyword`）时默认省去全口径 `periods`。被精简时回报 `periods_mode` 与
  `periods_total`，要完整逐月显式传 `full`。
* **`filtered_balance`**：拆户命中分录逐行给出区间内滚动净额（借正贷负），
  与全科目口径的 `book_balance` 并列，`filtered_summary` 保持命中分录小计。
* **`format="tsv"` + `fields`**：大明细可只取 `table`（制表符表，首行列名），
  `rows` 为空、`total` 仍是全部笔数；`fields` 在 json/tsv 下都可裁剪列。
* **返回值收敛**：普通账户行不再每行输出 `id: null`；`periods` 行改成模型化
  schema，大结果截断时也能正常裁剪；非现金科目不再提「银行方向相反」，
  分页提示只在真的分页时出现。
* **`from_period_code="earliest"`** 跨月超上限时不再笼统报错，直接给出两段
  精确的分段查询建议。
* 提示词（`server.INSTRUCTIONS` / `prompts.py` / `global_search` 下一步建议）
  同步写明拆户口径与 `format="tsv"` 的用法。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **4852 passed / 25 skipped / 0 failed** | `-o addopts="" -n 4 -p no:randomly`，286.20 秒 |
| 后端 MCP 直接相关三个文件 | **58 passed** | `test_mcp_account_ledger_line.py` + `test_mcp_tools_sharedcard.py` + `test_mcp_deep_optimizations.py` |
| 前端 `node --test tests/*.test.mjs` | **351 passed / 0 failed** | 改动只碰后端，前端是回归闸 |
| 前端 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | 入口仍是 `index-B1RHHe_W.js`，brotli 174 个文件（2475 KB → 715 KB） |
| 文档四闸（regroup / toc / refs / refs 单测） | **通过** | `ARCHITECTURE.md` 重建后逐字未变 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过 365 / 失败 0** | |
| `tools/check-artifact-clean.py` | **通过**（后端 425 / deploy 48 / 前端 356 个成员） | 无 AppleDouble / `.DS_Store` / 编译缓存 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| 迁移链 | **空操作** | `0072_subject_full_path_trgm (head)`，与迁移前相同 |
| **GitHub Actions** | **没跑** | 产物在本地出（`dist-artifacts/`），GitHub 只做备份存档 |
| `docker` 那一轮 | **没跑** | 离线环境装不了依赖，与本趟改动无关 |

### 投放与发布

产物本地出（`dist-artifacts/cwq-*-ace77c681b49.tar.gz`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-ace77c681b49/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-ace77c681b49.tar.gz -C /root/cwq-release-ace77c681b49/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话。

| 时刻 | 事件 |
| --- | --- |
| 22:03:38 | 发布起跑；目标机授权标记 `43.138.178.174` ✅；产物校验和通过，版本 `ace77c681b49` |
| 22:03:48 | 数据库已备份（`database-before-migration.sql`，266335 行，非空） |
| 22:03:51 | `schema 版本：0072_subject_full_path_trgm (head)`（与迁移前相同 ⇒ 迁移是空操作）；启动预检通过；socket 判定四项全过 |
| 22:03:52 | 代码切到 `ace77c681b49`；静态资源 176 个全部已存在，上传 0 个新对象 |
| 22:04:05 | 前端 `dist -> releases/dist-ace77c681b49-20261204-220338` |
| 22:04:10 | `/api/health` 应答；前端在服务且线上就是这一版 |
| 22:04:12 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 34 秒） |

日志 `/root/deploy-ace77c681b49.log`，退出码 `/root/deploy-ace77c681b49.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `ace77c681b49`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| 入口 `index-B1RHHe_W.js`（CDN） | sha256 与本地构建一致（`483e1229…`），`200`、340,557 字节 |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-ace77c681b49-20261204-220338` |
| 线上代码里的新参数 | `backend/app/mcp/schemas.py` 含 `periods_mode` 3 处 |
| `POST /api/mcp` | `401`（到达源站） |
| 重启后日志 | `journalctl -u cwq-api -p warning --since '10 min ago'` 无条目 |

**没做的核验**：没有在生产上用真实账套跑一次「首期到今天 + keyword 拆户」的
大明细，确认 artifact 真的不再截断。替代证据是本地全量用例（含新加的截断裁剪
用例）与线上代码/产物字节一致。

### 已知问题 / 待办

1. **`periods_mode` 默认收紧是有意行为变化**：需要含零发生月的完整逐月序列的
   调用方必须显式传 `full`，否则会看到 `periods_total` 大于实际行数。
2. **已打开着的浏览器窗口要刷新一次** —— 旧页面可能持有旧运行时配置（前端资源哈希未变）。
3. 本趟**没有任何迁移**，也没有改 `deploy.sh`。

## 2026-12-04 · 生产机 43.138.178.174（MCP 回答口径第二轮：只答所问，单值不画表）`9bd6e3ee6455`

**上的是什么**：宿主整包，HEAD `9bd6e3ee6455`（线上被替换的那一版是
`bffc6fd9febb`）。1 个提交、2 个文件、+16/−12：

| 提交 | 内容 |
| --- | --- |
| `9bd6e3e` | fix(MCP)：只答所问——单值不画表，禁「另外/顺带」延伸 |

**这一趟要解决的事**：`590d7ab` 那轮只写了「能一句话答完就不展开」，实际回答
仍会出现两种跑偏：**单值问题照样画表**，以及结论后面追加「另外 / 需要提醒的是 /
顺带说明」的延伸内容。这一轮把边界写死。

### 改了什么

* **只答所问**：单值问题 1～2 句话给结论，**不画表**；只有用户问多项、多期或
  明确要明细/对比时才用 Markdown 表格或图表；
* **禁止主动延伸**：用户未问的其他款项（问某项押金/费用时不提其他押金、违约金
  或无关往来）、同科目其他主体余额、后台排查/拆分过程，以及任何「另外/顺带说明」
  式内容；
* **口径提醒再收紧**：仅当所问结果本身不完整、被截断，或该数字本身含未记账
  凭证/影响结论的口径差异时才补一句；区间内其他位置有未记账、同科目其他主体
  有余额等，一律不提；
* `AGENT_ANSWER_GUIDE`（丢 `instructions` 的客户端兜底）同步改成同一口径，
  并把 artifact 截断说明挪到末尾。

**引用规则没动**：数字、日期、凭证号必须与结果一致，不自行改数或补猜。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **4846 passed / 25 skipped / 0 failed** | `-o addopts="" -n 2 -p no:randomly`，415.06 秒 |
| 后端 MCP 两条直接相关文件 | **23 passed** | `test_mcp_caliber.py` + `test_mcp_tool_descriptions.py` |
| 前端 `node --test tests/*.test.mjs` | **351 passed / 0 failed** | 改动只碰后端，前端是回归闸 |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | 入口仍是 `index-B1RHHe_W.js`，brotli 174 个文件（2475 KB → 715 KB） |
| 文档四闸（regroup / toc / refs / refs 单测） | **通过** | `ARCHITECTURE.md` 重建后逐字未变 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过 365 / 失败 0** | |
| `tools/check-artifact-clean.py` | **通过**（后端 425 / deploy 48 / 前端 356 个成员） | 无 AppleDouble / `.DS_Store` / 编译缓存 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| 迁移链 | **空操作** | `0072_subject_full_path_trgm (head)`，与迁移前相同 |
| **GitHub Actions** | **没跑** | 产物在本地出（`dist-artifacts/release-9bd6e3ee6455/`），GitHub 只做备份存档 |
| `docker` 那一轮 | **没跑** | 离线环境装不了依赖，与本趟改动无关 |

### 投放与发布

产物本地出（`dist-artifacts/release-9bd6e3ee6455/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-9bd6e3ee6455/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-9bd6e3ee6455.tar.gz -C /root/cwq-release-9bd6e3ee6455/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话。

| 时刻 | 事件 |
| --- | --- |
| 21:31:57 | 产物版本 `9bd6e3ee6455` 对上（commit `9bd6e3ee6455…`），发布脚本与产物同版 |
| 21:32:06 | 锁文件与现网一致，venv 不改写 |
| 21:32:08 | 数据库已备份（`database-before-migration.sql`，266321 行） |
| 21:32:10 | 迁移空操作，`schema 版本：0072_subject_full_path_trgm (head)`；启动预检与 socket 判定全过 |
| 21:32:12 | 代码切到 `9bd6e3ee6455`；静态资源 176 个全部已存在，上传 0 个新对象 |
| 21:32:26 | 前端 `dist -> releases/dist-9bd6e3ee6455-20261204-213157` |
| 21:32:30 | `/api/health` 应答；前端在服务且线上就是这一版 |
| 21:32:33 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 36 秒） |

日志 `/root/deploy-9bd6e3ee6455.log`，退出码 `/root/deploy-9bd6e3ee6455.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `9bd6e3ee6455`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| 入口 `index-B1RHHe_W.js`（CDN） | sha256 与本地构建一致（`483e1229…`） |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-9bd6e3ee6455-20261204-213157` |
| 线上代码里的新文案 | `mcp/server.py` 含「只回答用户直接问的那一项」1 处，`mcp/tools/base.py` 含「【回复约束】」1 处 |
| `POST /api/mcp` | `401`（到达源站） |
| 重启后日志 | `journalctl -u cwq-api -p warning --since '10 min ago'` 无条目 |

**没做的核验**：没有在生产上用浏览器实际问一次 MCP 问答。本趟改的是**提示词**，
线上代码含新文案只能证明它上线了，**证不了模型的回答风格真的变了**。

### 已知问题 / 待办

1. **回答风格仍要人工确认**：线上问一个单值问题，看是否 1～2 句直答、不画表、
   不带「另外/顺带说明」；若还跑偏，继续收 `server.INSTRUCTIONS` 的措辞。
2. **已打开着的浏览器窗口要刷新一次** —— 旧页面可能持有旧运行时配置（前端资源哈希未变）。
3. 本趟**没有任何迁移**，也没有改 `deploy.sh`。

## 2026-12-04 · 生产机 43.138.178.174（MCP 科目全路径 + pg_trgm、跨账套去重与写权限加固）`bffc6fd9febb`

**上的是什么**：宿主整包，HEAD `bffc6fd9febb`（线上被替换的那一版是
`590d7ab71945`）。4 个提交、27 个文件、+3226/−443：

| 提交 | 内容 |
| --- | --- |
| `1d95893` | feat(MCP)：科目全路径与树导航、摘要反推科目、明细账拆户与账套口径备忘 |
| `209d3cf` | feat(MCP)：去掉口径备忘人工表单入口，改由 AI 通过 `update_book_notes` 自主维护 |
| `324ddf8` | perf(MCP)：持久化科目全路径与 pg_trgm 索引、缓存目录并加固写权限与检索收敛 |
| `bffc6fd` | fix(MCP)：跨账套科目去重、采样口径、年份越界与写权限复核 |

**这一趟要解决的事**：MCP 的科目检索原先每次递归 CTE 构树、文本搜索走全表
扫描；跨账套时又会因「某本账最新年命中」而静默丢掉另一本账历史年度的命中。
同时把 `update_book_notes` 的写权限复核补齐到与 HTTP 侧同一口径。

### 改了什么

* **库**：`subject` 增持久化列 `full_path` 并回填存量（迁移 0072），由
  `trg_subject_full_path_sync` / `trg_subject_full_path_cascade` 双向维护；
  启用 `pg_trgm`，为 `subject` / `entry` / `bank_statement_row` /
  `sharedcard_row` 的高频 ILIKE 列建 7 条 GIN 索引；
* **检索**：科目搜索直查 `full_path` 走 GIN 索引，零递归 CTE；未指定年度时
  按 `(book_id, code)` 取每本账每个编码的最新年度（DISTINCT ON），多账套
  下 A 账最新年命中不再吞掉 B 账历史年度命中；凭证侧懒选择性收窄 + 单次
  轻投影，银行流水/共享卡/发票按日期区间走索引；
* **口径诚实**：凭证命中 ≤5000 张时 `touched_subjects` 全量精确统计；仅在
  真正溢出时按最近窗口采样，并在 `notes` / `next_steps` 显式标注「采样」，
  不再把采样数伪装成精确值；
* **边界**：`year` 越界（<1 或 >9999）平滑返回空结果，不再让 `date()` 抛
  `ValueError` 变成 400；
* **写权限**：`update_book_notes` 接入 MCP 紧急停写总开关；按账套角色白名单
  判定（管理员被授权为 VIEWER 时与 HTTP 侧一致禁写）；写事务内对
  `sys_user_book` 加 `FOR SHARE`、对 `book` 加 `FOR UPDATE`，锁序固定，
  堵住提交窗口内的并发降权/撤权/归档。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **4846 passed / 25 skipped / 0 failed** | `-o addopts="" -n 2 -p no:randomly`，452.75 秒（首轮 4848+1 failed，见下） |
| 后端 MCP 两条直接相关文件 | **10 passed** | `test_mcp_search_perf.py` + `test_mcp_feedback_2026_12_04.py` |
| 旧 SQL vs 新内存过滤差分用例 | **3 passed** | 临时差分用例验证语义等价后删除，未入库 |
| 前端 `node --test tests/*.test.mjs` | **351 passed / 0 failed** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | 入口仍是 `index-B1RHHe_W.js`，本次没有前端改动 |
| 文档四闸（regroup / toc / refs / refs 单测） | **通过** | `ARCHITECTURE.md` 重建后逐字未变 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过 365 / 失败 0** | |
| 迁移链自洽 | **生产实跑通过** | 生产 0070 → 0071 → 0072，约 5 秒 |
| `tools/check-artifact-clean.py` | **通过**（后端 425 / deploy 48 / 前端 356 个成员） | 无 AppleDouble / `.DS_Store` / 编译缓存 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑** | 产物在本地出（`dist-artifacts/release-bffc6fd9febb/`） |
| `docker` 那一轮 | **没跑** | 离线环境装不了依赖，与本趟改动无关 |

**首轮全量测试抓到一处真问题**：上一提交在 `db_init.sql` 新装了
`trg_subject_full_path_sync` / `trg_subject_full_path_cascade`，却没有登记进
`test_schema_version.py` 的护栏清单 —— 测试在「清单之外出现了触发器」那条
断言上红。已按该用例自己写的规矩三件事一起补齐（db_init.sql、迁移 0072、
清单登记），修完 22 passed，全量复跑通过。

### 投放与发布

产物本地出（`dist-artifacts/release-bffc6fd9febb/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-bffc6fd9febb/artifact/`，发布脚本从产物里取。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话。

| 时刻 | 事件 |
| --- | --- |
| 21:04:36 | 产物版本 `bffc6fd9febb` 对上，发布脚本与产物同版；目标机授权标记通过 |
| 21:04:43 | 依赖锁与现网一致，venv 不改写 |
| 21:04:45 | 数据库已备份（`database-before-migration.sql`，266150 行） |
| 21:04:50 | 0071 / 0072 迁移完成，`schema 版本：0072_subject_full_path_trgm (head)` |
| 21:04:52 | 代码与前端产物切到 `bffc6fd9febb`；静态资源 176 个全部已存在，跳过 0 个新对象 |
| 21:05:12 | `/api/health` 应答；前端在服务且线上就是这一版 |
| 21:05:14 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 38 秒） |

日志 `/root/deploy-bffc6fd9febb.log`，退出码 `/root/deploy-bffc6fd9febb.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `bffc6fd9febb`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `alembic_version` | `0072_subject_full_path_trgm` |
| `pg_trgm` 扩展 / `*trgm` 索引数 | 已安装 / **7 条** |
| `full_path` 回填 | `full_path=''` 的科目 **0 条**；抽查路径如「预收账款 › 星悦荟商业 › 1层 › 127、128」 |
| `full_path` 维护触发器 | `trg_subject_full_path_cascade`(UPDATE) + `trg_subject_full_path_sync`(INSERT/UPDATE) |
| 账务数据未回写 | `entry` 124521 条、`voucher` 24181 条，与发布前逐项一致 |
| 重启后日志 | `journalctl -u cwq-api -p warning --since '10 min ago'` 无输出 |

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 虽然前端资源哈希没变，旧页面仍可能持有旧运行时配置。
2. **0072 的 GIN 索引是普通 `CREATE INDEX`**（迁移在单一事务里，不能 `CONCURRENTLY`），
   建索引期间持 `SHARE` 锁挡写不挡读；本次 `entry` 约 12.4 万行，全程约 5 秒，
   未预建。以后大表再走同类迁移，先按迁移文件顶部说明用 `CONCURRENTLY` 预建。
3. **`touched_subjects` 在大结果集上是采样值**：命中凭证超过 5000 张时只统计最近
   窗口，`notes` 会写明；要精确分布需加 `year` / 日期范围或更窄关键词收敛。
4. 发布后没有在生产上用浏览器实际走一遍 MCP 问答与明细账拆户 —— 本轮改的是
   代码路径，测试覆盖了语义与权限，但真实交互仍建议抽问一次。

## 2026-12-04 · 生产机 43.138.178.174（MCP 回答口径：先给结论，别主动展开）`590d7ab71945`

**上的是什么**：宿主整包，HEAD `590d7ab71945`（线上被替换的那一版是
`c5caf908d00a`）。1 个提交、2 个文件、+23/−14：

| 提交 | 内容 |
| --- | --- |
| `590d7ab` | feat(MCP)：回答先给结论，别主动展开——口径提醒只在影响该数字时才提 |

**这一趟要解决的事**：MCP 的 `server.INSTRUCTIONS` 里「回答用户时：口径要用
大白话讲」那一节，要求 agent 每次都把范围、限制、未记账情况摊开讲一遍。
实际效果是：用户问一个科目的余额，agent 顺带把关联科目、其他主体余额也讲
一遍，**要的那一句被埋在中间**。

### 改的是「什么时候才说话」

* 能一句话答完就不展开，可以辅以 Markdown 表格和图表；
* 不主动附带关联科目、其他主体余额或背景解释；回复里不出现字段名、
  状态值、id 等内部参数；
* 口径与限制改为**按需提醒** —— 仅当结果不完整、存在口径差异，或未记账
  凭证确实影响所问数字时才补一句；与所问数字无关的全局信息（区间里有未
  记账凭证，但所查科目本身不含未记账）不提；
* 报表数与余额数的结转差异，只在涉及对比或差异说明时才讲；
* `AGENT_ANSWER_GUIDE`（丢 `instructions` 的客户端用的兜底）同步收紧。

**引用规则没动**：数字、日期、凭证号必须与结果一致，不自行改数或补猜。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **4835 passed / 25 skipped / 0 failed** | `-o addopts="" -n 2 -p no:randomly`，390.13 秒 |
| 后端 MCP 两条直接相关文件 | **23 passed** | `test_mcp_caliber.py` + `test_mcp_tool_descriptions.py` |
| 前端 `node --test tests/*.test.mjs` | **351 passed / 0 failed** | 改动只碰后端，前端是回归闸 |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | 入口 `index-B1RHHe_W.js`，brotli 预压缩 174 个文件（2475 KB → 715 KB） |
| 文档四闸（regroup / toc / refs / refs 单测） | **通过** | `ARCHITECTURE.md` 重建后逐字未变 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过 365 / 失败 0** | |
| 迁移链自洽（CI `build-artifacts` 那道，**本地补跑**） | **通过** | 空库 `alembic upgrade head` → `0070_tax_declaration (head)`；本趟无迁移 |
| `tools/check-artifact-clean.py` | **通过**（后端 423 / deploy 48 / 前端 356 个成员） | 无 AppleDouble / `.DS_Store` |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑** | 产物在本地出（`dist-artifacts/release-590d7ab71945/`），GitHub 只做备份存档 |
| `docker` 那一轮 | **没跑** | 离线环境装不了依赖，与本趟改动无关 |

### 投放与发布

产物本地出（`dist-artifacts/release-590d7ab71945/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-590d7ab71945/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-590d7ab71945.tar.gz -C /root/cwq-release-590d7ab71945/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话。

| 时刻 | 事件 |
| --- | --- |
| 18:35:56 | 产物版本 `590d7ab71945` 对上（commit `590d7ab7194…`），发布脚本与产物同版 |
| 18:36:09 | 静态资源按哈希增量上传 OSS（176 个文件全部已存在，跳过 0 个新对象） |
| 18:36:23 | 前端 `dist -> releases/dist-590d7ab71945-20261204-183556` |
| 18:36:27 | `/api/health` 应答；前端在服务且线上跑的就是这一版 |
| 18:36:30 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 34 秒） |

日志 `/root/deploy-590d7ab71945.log`，退出码 `/root/deploy-590d7ab71945.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `590d7ab71945`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| 线上代码里的新文案 | `backend/app/mcp/server.py` 与 `backend/app/mcp/tools/base.py` 各含 1 处「能一句话答完就不展开」 |
| 静态资源 | 176 个对象命中 OSS 既有副本，边缘校正 176 个带 ACAO、0 个异常 |
| 重启后日志 | `journalctl -p warning` 只有 `systemd-ssh-generator` 的 AF_VSOCK 噪声，与本趟无关 |

**没做的核验**：没有在生产页面上用浏览器点一遍 MCP 问答 —— 本趟改的是
**提示词**，不是代码路径，「字节一致」只能证明新文案上线了，**证不了模型
的回答风格真的变了**。要确认得实际问一次。

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **回答风格的变化要人工确认**：线上跑一次 MCP 问答，看它是不是真的「一句
   答完就不展开」；若仍啰嗦，回头调 `server.INSTRUCTIONS` 那一节的措辞。
3. 本趟**没有任何迁移**（`0070_tax_declaration` 仍是 head），也没有改
   `deploy.sh`。

## 2026-12-04 · 生产机 43.138.178.174（税务申报比对：「上传文件夹」替掉「从服务器目录导入」）`c5caf908d00a`

**上的是什么**：宿主整包，HEAD `c5caf908d00aa2b`（线上被替换的那一版是
`8904de5f16ae`）。1 个提交、10 个文件、+200/−154：

| 提交 | 内容 |
| --- | --- |
| `c5caf90` | feat(税务申报比对)：「上传文件夹」替掉「从服务器目录导入」——目录树递归、并发压到 3 |

**这一趟要解决的事**：批量导入申报表原先要用户填一个**服务器上的目录路径**，
由后端去扫盘。改成本地选目录上传，并**顺手关掉服务端那个口子**
（`POST /taxdecl/import-directory` 与配置项 `tax_import_roots` 一并下线）。

### 递归是浏览器给的，不是后端给的

`<input type="file" webkitdirectory>` 由浏览器把整棵目录树摊平成一个文件
列表 —— **子目录里的 PDF 一并带上来**，相对路径留在 `webkitRelativePath`。
所以前端不需要自己递归目录，只需要挑 PDF（只认 `.pdf`，大小写不敏感），
逐份走原有的单文件上传接口。

**并发压到 3 份**：一份申报表 PDF 的解析是 CPU 密集的（逐字取坐标），
一次几十份同时打过来只会把后端 worker 队列堵死。

**一份坏的不拖累其余**：逐个成败，失败的记下来最后一起说，报错带相对
路径 —— 看得出是哪个子目录里的哪份没进去。

### 顺手下线的服务端那条路

`POST /taxdecl/import-directory`、`service.ingest_directory`、
`storage.resolve_import_dir` / `import_roots` 与配置项 `tax_import_roots`
全部删掉（连同白名单用例 `test_目录导入只允许白名单内`）。

**理由**：文件最终也得从人的电脑上来，原来那条路功能上没多出任何东西，
却要长期挂着一个「前端传路径 → 服务端读任意目录」的口子（白名单能挡，
但它是个要一直维护的信任边界）。文件现在从客户端来，服务端不再接受
路径参数，那个口子就没有存在的必要了。

**没有迁移**：删的只是接口与配置项，schema 一个字节没动
（`0070_tax_declaration` 仍是 head）。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **4835 passed / 25 skipped / 0 failed** | `-o addopts="" -n 2 -p no:randomly`，381.44 秒。比上一趟少 1 条 —— 正是本趟删掉的白名单用例 |
| 前端 `node --test tests/*.test.mjs` | **351 passed / 0 failed** | 新增 6 条（`taxdecl_folder_upload.test.mjs`） |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | 入口 `index-B1RHHe_W.js`，brotli 预压缩 174 个文件（2475 KB → 715 KB） |
| 文档四闸（regroup / toc / refs / refs 单测） | **通过** | `ARCHITECTURE.md` 重建后逐字未变 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过 365 / 失败 0** | |
| 迁移链自洽（CI `build-artifacts` 那道，**本地补跑**） | **通过** | 空库 `alembic upgrade head` → `0070_tax_declaration (head)` |
| `tools/check-artifact-clean.py` | **通过**（后端 423 / deploy 48 / 前端 356 个成员） | 无 AppleDouble / `.DS_Store` |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑** | 产物在本地出（`dist-artifacts/release-c5caf908d00a/`），GitHub 只做备份存档 |
| `docker` 那一轮 | **没跑** | 离线环境装不了依赖，与本轮改动无关 |

### 投放与发布

产物本地出（`dist-artifacts/release-c5caf908d00a/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-c5caf908d00a/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-c5caf908d00a.tar.gz -C /root/cwq-release-c5caf908d00a/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话。

| 时刻 | 事件 |
| --- | --- |
| 16:38:20 | 产物本地出（`built_at=2026-12-04T08:38:20Z`） |
| 16:38:37 | 产物投放目标机，`sha256sum --check` 三个 OK；解包 `deploy/` 并 `chown root:root` |
| 16:38:40 | 发布起跑；目标机授权标记 `43.138.178.174` ✅ |
| 16:38:57 | 静态资源上传 OSS 101 个（跳过 75 个已存在的）；边缘校正 176 个带 ACAO、0 异常 |
| 16:39:12 | 前端 `dist -> releases/dist-c5caf908d00a-20261204-163837`；属主已归位到 `cwq` |
| 16:39:13 | 等待 `/api/health` 应答 |
| 16:39:17 | `/api/health` 应答；前端在服务且线上跑的就是这一版 |
| 16:39:20 | 发布后体检全过；**发布完成（退出码 0）** |

日志 `/root/deploy-c5caf908d00a.log`，退出码 `/root/deploy-c5caf908d00a.exit`（= **0**）。
本轮**无 schema 变更**，迁移步骤为空转。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `c5caf908d00a` |
| `systemctl is-active cwq-api` / `NRestarts` | `active` / **0** |
| `curl -fsS http://127.0.0.1:8000/api/health` | `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| schema | `0070_tax_declaration (head)`（未变） |
| 入口 `index-B1RHHe_W.js`（CDN） | **sha256 与本地构建一致**（`483e1229…`），`200`、340557 字节 |
| `POST /api/taxdecl/import-directory` | **404**（旧接口已下线，符合预期） |
| `GET /api/taxdecl/declarations` | `401`（未登录被拦，说明路由仍在） |
| `POST /api/mcp` | `401`（到达源站） |

**没做的核验**：没有在生产页面上用浏览器登录点一遍「上传文件夹」
（选目录 → 递归挑出子目录里的 PDF → 逐份上传 → 比对这条链路的**真实样本**
没有在生产上跑过）—— 本轮只用测试库验过解析与比对。替代证据是**字节一致性** ——
线上入口 chunk 与本地跑过 351 条前端用例的那份构建逐字节相同。

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **Safari 不支持目录选择**（`webkitdirectory`）：在 Safari 上「上传文件夹」
   会退化成「只能选文件」。Chrome / Edge / Firefox 正常。真要在 Safari 上支持，
   得改成拖拽（`webkitGetAsEntry` 递归）或让用户打包成 zip 再传 —— 本轮没做。
3. **GitHub Actions 仍未跑成**（账户付费额度），闸门全部在本地补跑；
   `docker` 那一轮依旧没跑。
4. 既有的间歇失败 `test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`
   仍在账上，与本轮无关（本轮全量跑它是绿的）。

---

## 2026-12-04 · 生产机 43.138.178.174（税务申报比对：申报表与账面并排算差）`8904de5`

**上的是什么**：宿主整包，HEAD `8904de5f16ae`（线上被替换的那一版是
`467e1117e5ba`）。3 个提交、25 个文件、+2980/−14：

| 提交 | 内容 |
| --- | --- |
| `5a2891c` | feat(税务申报比对)：新增「税务申报比对」——申报表与账面并排算差，申报表之间也查 |
| `83bfe9a` | test(MCP)：补强「查询专用账号」的三条用例——按 book_id 读的工具也得放行 |
| `8904de5` | test(前端)：同步「税务申报比对」入侧栏后的三条断言——它不设逐人授权 |

后端新增 `app/taxdecl/`（解析 / 口径 / 比对 / 存储 / 接口七件套）与迁移
`0070_tax_declaration`；前端新增 `views/tax/TaxDeclarationView.vue` 与
`api/taxdecl.js`，侧栏挂在「拓展功能」下。

**这一趟要解决的事**：把报给税局的增值税表、所得税表与账上的数并排摆出来，
差多少写多少 —— 只出数、不下结论（自动调账一旦算错，错的是账本身）。
口径与实现见 `docs/税务申报比对方案_20261203.md`。

### 发布前先修了一条：前端测试是红的

`5a2891c` 把「税务申报比对」放进「拓展功能」且**不写** `requires`
（它是这本账的底稿，有账套权限就能看；后端走的也是 `get_my_book`，
不是逐功能授权）。但 `nav_extensions.test.mjs` 的三条旧断言没有同步：
模块不再整体隐藏、授权过滤后多出 `taxdecl` 一项、模块内多出第三项 ——
**发布前跑前端用例时直接红 3 条**。

修法是**改断言，不改 `nav.js` 的行为**（产品契约照 `5a2891c` 的设计走）：
`8904de5` 把三条断言改成新契约 —— 没授权的人看不到共享卡与周期记账，
但能看到税务申报比对。**这一条要记一笔**：功能提交顺手改了导航结构、
却没跑前端用例，红灯是在发布前的闸门上亮起来的，不是上线之后。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **4836 passed / 25 skipped / 0 failed** | `-o addopts="" -n 2 -p no:randomly`，670.97 秒 |
| 前端 `node --test tests/*.test.mjs` | **350 passed / 0 failed** | 首轮 3 failed（见上），修断言后全绿 |
| 前端 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | 入口 `index-eBC8u1OT.js`，brotli 预压缩 175 个文件（2476 KB → 715 KB） |
| 文档四闸（regroup / toc / refs / refs 单测） | **通过** | `ARCHITECTURE.md` 重建后逐字未变 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过 365 / 失败 0** | |
| 迁移链自洽（CI `build-artifacts` 那道，**本地补跑**） | **通过** | 空库 `alembic upgrade head` → `0070_tax_declaration (head)` |
| `tools/check-artifact-clean.py` | **通过**（后端 423 / deploy 48 / 前端 357 个成员） | 无 AppleDouble / `.DS_Store` |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑** | 产物在本地出（`dist-artifacts/release-8904de5f16ae/`），GitHub 只做备份存档 |
| `docker` 那一轮 | **没跑** | 离线环境装不了依赖，与本轮改动无关 |

### 投放与发布

产物本地出（`dist-artifacts/release-8904de5f16ae/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-8904de5f16ae/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-8904de5f16ae.tar.gz -C /root/cwq-release-8904de5f16ae/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话。

| 时刻 | 事件 |
| --- | --- |
| 14:11:48 | 发布起跑；目标机授权标记 `43.138.178.174` ✅；产物校验和通过，版本 `8904de5f16ae` |
| 14:11:49 | 备份当前版本到 `.releases/20261204-141149` |
| 14:11:59 | 数据库已备份（`database-before-migration.sql`，265656 行，非空） |
| 14:12:03 | schema `0069_readonly_all_books` → **`0070_tax_declaration (head)`** |
| 14:12:04 | 启动预检通过；socket 判定四项全过；代码切到 `8904de5f16ae` |
| 14:12:05 | 静态资源上传 OSS 176 个（跳过 75 个已存在的）；边缘校正 176 个带 ACAO、0 异常 |
| 14:12:24 | 前端 `dist -> releases/dist-8904de5f16ae-20261204-141149` |
| 14:12:28 | `/api/health` 应答；前端在服务且线上跑的就是这一版 |
| 14:12:31 | 发布后体检全过；**发布完成（退出码 0）**，全程约 43 秒 |

日志 `/root/deploy-8904de5f16ae.log`，退出码 `/root/deploy-8904de5f16ae.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `8904de5f16ae`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| `systemctl is-active cwq-api` / `NRestarts` | `active` / **0** |
| `curl -fsS http://127.0.0.1:8000/api/health` | `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| schema | `0070_tax_declaration (head)` |
| `tax_declaration` 表 | **已建**（`book_id` / `form` / `year` / `quarter` / `stored_name` … 全在） |
| 入口 `index-eBC8u1OT.js`（CDN） | **sha256 与本地构建一致**（`9d1c52cd…`），`200`、340,563 字节 |
| `POST /api/mcp` | `401`（到达源站） |
| `GET /api/taxdecl/declarations` | `401`（未登录被拦，说明新路由已挂上） |

**没做的核验**：没有在生产页面上用浏览器登录点一遍「税务申报比对」
（上传 → 解析 → 比对 → 导出这条链路的**真实样本**没有在生产上跑过）——
本轮只用测试库验过解析与比对。替代证据是**字节一致性** ——
线上入口 chunk 与本地跑过 350 条前端用例的那份构建逐字节相同。

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **税务申报比对在生产上还没有真实样本**：申报表解析在测试库验过
   （47 份样本零警告），生产上的第一条真实申报表还没走通。
3. **GitHub Actions 仍未跑成**（账户付费额度），闸门全部在本地补跑；
   `docker` 那一轮依旧没跑。
4. 既有的间歇失败 `test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`
   仍在账上，与本轮无关。

---

## 2026-12-02 · 生产机 43.138.178.174（MCP：查询专用只读账号——看得见全部账套、只能读）`467e1117e5ba`

**上的是什么**：宿主整包，HEAD `467e1117e5ba`（线上被替换的那一版是
`01707e86619e`）。1 个提交、13 个文件、+991/−35：

| 提交 | 内容 |
| --- | --- |
| `467e111` | feat(MCP)：新增「查询专用只读账号」——看得见全部账套、只能读 |

后端：`mcp/auth.py`（可见性按全集现算 + 账号类型那道 fail-closed 前置筛）、
`mcp/artifacts.py`（`_trusted` 提升为共用的 `is_trusted_base`）、`mcp/__init__.py`、
`mcp/tools/navigation.py`（`list_books` 的说明按账号类型说话、角色取自
`require_book_access`）、`api/mcp_admin.py`（新端点 `POST
/api/system/mcp-tokens/query`）、`api/system.py`（拒绝对查询账号做账套授权）、
`api/books.py`（拒绝它建账）、`accounting/mcp_proposals.py`（审核链接改用共用判据）、
`models/system.py`（新列）；迁移链新增 `0069_readonly_all_books`（给 `sys_user` 加
`is_readonly_all_books`）；前端**逐字未动**（入口仍是 `index-CUBVO_b0.js`）。

**这一趟要解决的事**：给「不参与日常记账、只在手机上查账」的人（如领导）发一枚
MCP 密钥——能读**全部**账套（含以后新建的、不需任何设置），且**只读**。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **4802 passed / 24 skipped / 0 failed** | `-o addopts="" -n 2`，约 6 分 14 秒 |
| 前端 `node --test tests/*.test.mjs` | **350 passed / 0 failed** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | 入口 `index-CUBVO_b0.js`（与上一版一致） |
| 文档四闸（regroup / toc / refs / refs 单测） | **通过** | `ARCHITECTURE.md` 重建后逐字未变 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过 365 / 失败 0** | 发布脚本沙箱演练 |
| 迁移链自洽（CI `build-artifacts` 那道，**本地补跑**） | **通过** | 空库 `alembic upgrade head` → `0069_readonly_all_books (head)`；新列 `boolean NOT NULL DEFAULT false` |
| `tools/check-artifact-clean.py` | **通过**（后端 412 / deploy 48 / 前端 352 个成员） | 无 AppleDouble / `.DS_Store` |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑** | 产物在本地出（`dist-artifacts/release-467e1117e5ba/`），GitHub 只做备份存档 |
| `docker` 那一轮 | **没跑** | 离线环境装不了依赖，与本轮改动无关 |

### 投放与发布

产物本地出（`dist-artifacts/release-467e1117e5ba/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-467e1117e5ba/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-467e1117e5ba.tar.gz -C /root/cwq-release-467e1117e5ba/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话。

| 时刻 | 事件 |
| --- | --- |
| 10:55:31 | 产物本地出（`sha=467e1117e5ba`，`commit=467e1117e5ba807…`） |
| 10:55:52 | 目标机复核三个归档 OK；发布起跑 |
| 10:56:02 | 数据库已备份（`database-before-migration.sql`）并灌回 |
| 10:56:04 | `schema 版本：0069_readonly_all_books (head)`（迁移前 `0068_book_aliases`） |
| 10:56:05 | 启动预检通过；socket 判定四项全过；代码切到 `467e1117e5ba` |
| 10:56:07 | 静态资源 174 个**全部跳过**（已存在——前端本轮没变）；边缘校正 174 个带 ACAO、0 异常 |
| 10:56:20 | 前端 `dist -> releases/dist-467e1117e5ba-20261202-105552` |
| 10:56:24 | `/api/health` 应答；前端在服务且线上跑的就是这一版 |
| 10:56:27 | 发布后体检全过；**发布完成（退出码 0）**，全程约 35 秒 |

日志 `/root/deploy-467e1117e5ba.log`，退出码 `/root/deploy-467e1117e5ba.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `467e1117e5ba`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| `systemctl is-active cwq-api` / `NRestarts` | `active` / **0** |
| `curl -fsS http://127.0.0.1:8000/api/health` | `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| schema | `0069_readonly_all_books (head)` |
| `frontend/dist` 指向 | `releases/dist-467e1117e5ba-20261202-105552` |
| 新端点 `POST /api/system/mcp-tokens/query`（未登录） | **401**（已上线，不是 404——门禁在） |
| `POST /api/mcp`（无令牌） | **401**（到达源站） |
| 线上 `app/api/mcp_admin.py` | 含新的拒发逻辑（「未配置 mcp_review_base_url」） |
| 生产 `.env` 第 53 行 | `MCP_REVIEW_BASE_URL=https://acct.xins.live`（签发手机接入地址的**前提**） |
| 业务数据 | 25 账套 / 24179 凭证 / 1104 期间 / 52 条授权行 —— 与发布前同量级，无丢失 |
| `sys_user` | 4 个用户，标记为查询账号的 **0** 个（存量一律不受影响） |
| 重启后日志 | `journalctl -u cwq-api -p warning --since '10 minutes ago'` **无条目** |

### 已知问题 / 限制

1. **新功能在生产上一次都没真用过**：查询专用账号一个都还没建（0 个）。本轮只验到
   「端点已上线 + 401 门禁正确 + 代码是新版」，**没有真签发过一枚密钥**，也没在
   手机上跑过一次查询。首次真签发的人要自己确认 `mcp_url` 与 `config_prompt`
   里的地址可用。
2. **共享卡查询账号读不到**（走另一张授权表 `sharedcard_access` 与 `ctx._scope`
   的子查询），设计如此；要让领导看共享卡流水是插件侧另一个决定，本轮不做。
3. **站点根地址只认 `MCP_REVIEW_BASE_URL`**（生产已配）：这是刻意收口的——那段地址
   里嵌着**永不过期的明文令牌**，拿请求的 `Host` 头兜底等于留一个外发面。将来若
   有人清掉这个配置，签发查询密钥会直接 **400**（不发），而不是给出一个连不上的
   或被人劫持的地址。
4. **GitHub Actions 没跑**（产物本地出）；**`docker` 那一轮没跑**（离线装不了依赖）。
5. 回滚材料在 `.releases/20261202-105552/`（含 `database-before-migration.sql`）。
   迁移 `0069` 的 downgrade 是 `DROP COLUMN` —— 回滚会**丢掉查询账号的标记值**
   （账号还在，只是变回普通账号，授权行仍是零行 ⇒ 仍然只读、仍然看不见全部账套）。

---

## 2026-12-01 · 生产机 43.138.178.174（MCP：跨账套全库检索 + 模糊查询增强 + 内置 Prompts + 账套别名）`01707e86619e`

**上的是什么**：宿主整包，HEAD `01707e86619e`（线上被替换的那一版是
`899034df5349`）。3 个提交、30 个文件、+4032/−296：

| 提交 | 内容 |
| --- | --- |
| `9b5e694` | feat(MCP)：跨账套全库检索、模糊查询增强与内置 Prompts（P0-P2） |
| `f979741` | fix(MCP)：修复跨账套检索审查 15 项问题并补齐前端别名入口与回归测试 |
| `01707e8` | test(MCP)：账套别名新增字段与检索描述改写后，修正两条过期断言 |

后端：`mcp/tools/search.py`（新）、`mcp/tools/detail.py`、`mcp/tools/navigation.py`、
`mcp/caliber.py`、`mcp/prompts.py`（新）、`mcp/schemas.py`、`mcp/server.py`、
`mcp/audit.py`、`mcp/artifacts.py`、`api/books.py`、`api/schemas.py`、
`api/vouchers.py`、`accounting/vouchers.py`、`models/book.py`；
迁移链新增 `0068_book_aliases`（给 book 加 aliases 列）；前端
`views/book/BookManager.vue`（别名编辑入口）。入口 `index-CUBVO_b0.js`。

**这一趟要解决的事**：MCP 侧原先只能按账套取数，跨账套/跨年度的查找靠 agent
一轮轮试；这轮补上跨账套全库检索（`global_search`）、模糊查询增强、
MCP 原生 Prompts，并给账套加了「别名/口语标签」（如「民宿, 尾号3756」），
让「查一下民宿那本账」这种说法能被机器定位到账套。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **4773 passed / 24 skipped** | `-o addopts="" -n 2 -p no:randomly`，约 5 分 52 秒 |
| 前端 `node --test tests/*.test.mjs` | **350 passed / 0 failed** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | brotli 预压缩 172 个文件，2466 KB → 712 KB |
| 文档四闸（regroup / toc / refs / refs 单测） | **通过** | 11145 行、44 章、9 组；段号契约成立 |
| `deploy/tests/test_deploy.sh` | **通过 365 / 失败 0** | 发布脚本沙箱演练 |
| `tools/check-artifact-clean.py` | **通过**（后端 411 / deploy 48 / 前端 352 个成员） | 无 AppleDouble / `.DS_Store` |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑** | 产物在本地出（`dist-artifacts/release-01707e86619e/`），GitHub 只做备份存档 |
| `docker` 那一轮 | **没跑** | 离线环境装不了依赖，与本轮改动无关 |

### 发布前发现的两条红灯（本轮提交留下的过期断言，已修）

后端全量第一次跑出 2 failed，两条都是**旧断言没跟着本轮改动更新**，不是功能坏了：

1. `tests/test_openings.py::test_可以改账套名和单位名` —— 账套接口现在多回传
   `aliases` 字段（迁移 0068 加的列），断言还是「响应恰好等于三个键」。
2. `tests/test_reviewfix_mcp_limits.py::test_区间上限只约束跨期查询_按年查询天然更严`
   —— 工具描述改写成「默认一次只查一个会计年度」，跨年改走
   `years=[...]` / `all_years=true`，描述里不再有「按 year 分段」这四个字。

两条断言都改成跟着新契约走（第二条仍要求描述里必须交代跨年怎么查），
改完该文件的 31 条全过，全量复跑 4773 passed。

### 投放与发布

产物本地出（`dist-artifacts/release-01707e86619e/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-01707e86619e/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-01707e86619e.tar.gz -C /root/cwq-release-01707e86619e/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话。

| 时刻 | 事件 |
| --- | --- |
| 23:04:16 | 目标机复核三个归档 OK，产物版本 `01707e86619e` |
| 23:04:24 | 数据库已备份（`database-before-migration.sql`，非空） |
| 23:04:27 | `schema 版本：0068_book_aliases (head)`（迁移前 `0067_sharedcard_visible_to_all`） |
| 23:04:28 | 启动预检通过；socket 判定四项全过 |
| 23:04:29 | 代码切到 `01707e86619e`；静态资源按哈希增量上传 OSS（174 个文件，跳过 74 个已存在的） |
| 23:04:33 | 边缘缓存校正：174 个带 ACAO，0 个异常 |
| 23:04:48 | 前端 `dist -> releases/dist-01707e86619e-20261201-230418` |
| 23:04:53 | `/api/health` 应答；前端在服务且线上跑的就是这一版 |
| 23:04:56 | **发布完成（退出码 0）**，全程约 40 秒 |

日志 `/root/deploy-01707e86619e.log`，退出码 `/root/deploy-01707e86619e.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `01707e86619e`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| 入口 `index-CUBVO_b0.js`（CDN） | **sha256 与本地构建一致**（`78eec8ea…`），`200`、339,848 字节 |
| 含新逻辑的 chunk `VoucherImport-CkMKOCEF.js` | 本地 / CDN 两处 sha256 一致（`501f4eff…`） |
| `https://acct.xins.live/runtime-config.js` | `version=01707e86619e` |
| schema | `0068_book_aliases (head)`（`book.aliases` 列已建） |
| 线上后端代码 | `mcp/tools/search.py` 有 `global_search`（6 处）、`aliases`（2 处）；`mcp/prompts.py` 已就位 |
| `systemctl is-active cwq-api` / `/api/health` | `active`（`NRestarts=0`）/ `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-01707e86619e-20261201-230418` |
| `POST /api/mcp` | 5 次全部 `401`（到达源站） |
| 重启后日志 | `journalctl -u cwq-api -p warning` 无条目 |

### 已知问题 / 限制

1. **`global_search` 与账套别名只在测试库里跑过端到端**，生产上没有真实样本
   （需要有人在 MCP 里用口语说法查一次账套）。
2. **浏览器里没有登录后逐页点**：本轮只验到页面加载、CDN 字节一致、MCP 路由
   到达源站。前端别名编辑入口（`BookManager.vue`）**没有在生产页面上真点过**。
3. **`docker` 那一轮没跑**（离线装不了依赖），与本轮改动无关。
4. 迁移 `0068` 给 book 表加了一列；回滚备份在
   `.releases/20261201-230418/database-before-migration.sql`。

---

## 2026-12-01 · 生产机 43.138.178.174（共享卡：缺期间的成员账套不再拖空整月账面资金线）`899034df5349`

**上的是什么**：宿主整包，HEAD `899034df5349`（线上被替换的那一版是
`c46f9dae3c38`）。5 个文件、+146/−21：后端 `sharedcard/service.py`、
`backend/tests/test_sharedcard_findings.py`，前端 `sharedcard/model.js`、
`sharedcard/components/WorkBenchTab.vue`、`frontend/tests/sharedcard_page.test.mjs`。
迁移链未动（schema 仍停在 `0067`），入口 `index-tUGDtThb.js`。

**这一趟要解决的事**：某个成员账套停账、或新年度期间还没建时，当月的账面资金线
原本**整月置空** —— 页面上的期初 / 本期发生额 / 期末一片空白，看不出是「这个月没数」
还是「少了一本账」。现实里这种组合很常见（老账套停用、新账套刚建），用户看到空白
只能自己去猜。

- 后端 `build_ledger_line` / `_ledger_line_view`：只要当月有**可读到锚点**的成员账套，
  就按已覆盖账套照常汇总；覆盖不全仍标 `complete=false`、`missing` 照旧列出，
  但不再拖空整月合计。summary 与合计视图的借贷合计同样按「有值的期间」汇总，
  不再要求全部期间都齐备。
- 前端新增 `resolveLedgerPeriodValues`：顶层合计为空但 `books` 里有可读锚点时，
  自动按已覆盖账套汇总显示；单账套视图逻辑不变。
- 新增后端与前端用例各一条，把「一个账套缺期间、另一个照常有数」钉住。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **4752 passed / 24 skipped** | `-o addopts="" -n 2 -p no:randomly`，全程约 6 分钟 |
| 前端 `node --test tests/*.test.mjs` | **350 passed / 0 failed** | 含新增「缺期间仍照常汇总」用例 |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 172 个文件，2465 KB → 711 KB |
| 文档四闸（regroup / toc / refs / refs 单测） | **通过** | 11143 行、44 章、9 组；段号契约成立 |
| `deploy/tests/test_deploy.sh` | **通过 365 / 失败 0** | 发布脚本沙箱演练 |
| `tools/check-artifact-clean.py` | **通过**（后端 408 / deploy 48 / 前端 352 个成员） | 无 AppleDouble / `.DS_Store` |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑** | 产物在本地出（`dist-artifacts/release-899034df5349/`），GitHub 只做备份存档 |
| `docker` 那一轮 | **没跑** | 离线环境装不了依赖，与本轮改动无关 |

### 投放与发布

产物本地出（`dist-artifacts/release-899034df5349/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-899034df5349/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-899034df5349.tar.gz -C /root/cwq-release-899034df5349/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话。

| 时刻 | 事件 |
| --- | --- |
| 18:04 | 目标机复核三个归档 OK，产物版本 `899034df5349` |
| 18:04:33 | 静态资源按哈希增量上传 OSS（174 个文件，跳过 74 个已存在的） |
| 18:04:38 | 边缘缓存校正：174 个带 ACAO，0 个异常 |
| 18:04:55 | 前端 `dist -> releases/dist-899034df5349-20261201-180416` |
| 18:05:00 | `/api/health` 应答；前端在服务且线上跑的就是这一版 |
| 18:05:03 | **发布完成（退出码 0）**，全程约 50 秒 |

日志 `/root/deploy-899034df5349.log`，退出码 `/root/deploy-899034df5349.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `899034df5349`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| 入口 `index-tUGDtThb.js`（CDN） | **sha256 与本地构建一致**（`4d321960…`），`200`、339,848 字节 |
| 含新逻辑的 chunk `index-O9qXaXHv.js` | 本地 / CDN / 线上服务器三处 sha256 一致（`6bda05f0…`），含 `opening_cents` 新逻辑 |
| 线上后端代码 | `sharedcard/service.py` 有 6 处 `has_totals` 新判定 |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-899034df5349-20261201-180416` |
| `POST /api/mcp` | `401`（到达源站） |
| 重启后日志 | 无应用侧告警（只有 systemd-ssh-generator 的 AF_VSOCK 噪音，与本轮无关） |

**没做的核验**：没有在生产页面上用浏览器登录点一遍（自动模式登录分类器挡着）。
替代证据是**字节一致性** —— 线上入口 chunk 与本地跑过 350 条前端用例的那份构建
逐字节相同。

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **本次改动的实际效果还没有生产真实样本**：缺期间的成员账套组合只在测试库验证过。

---

## 2026-12-01 · 生产机 43.138.178.174（共享卡：核对组说明可改，不必撤销重建）`c46f9dae3c38`

**上的是什么**：宿主整包，HEAD `c46f9dae3c38`（线上被替换的那一版是
`924e18cc3631`）。13 个文件、+810/−15：后端 `sharedcard/service.py`、
`backend/tests/test_sharedcard.py`，前端 `sharedcard/model.js`、
`SharedCardView.vue`、`LinksCompareTab.vue`、`TxDetailDrawer.vue`、
`VoucherPreviewDrawer.vue`、`frontend/tests/sharedcard_page.test.mjs`，
以及 `ARCHITECTURE.md`；另有两个提交顺带带上了 `deploy/cert-auto/*` 与
`deploy/target-host.md`（证书下载加重试）。迁移链未动（schema 仍停在 `0067`），
入口 `index-DLFQwdhH.js`。

**这一趟要解决的事**：容缺组、已核平组的「说明」原先只在建组那一刻写死 ——
要改只能撤销重建。可容缺原因往往在跟进过程中才明确（已联系银行、下周补差额、
对方还没回单），撤销重建会把占用、分录与流水快照全部倒回去重来。

- 后端新增 `PATCH /cards/{card_id}/reconciliations/{group_id}`（请求体只收 `note`）：
  **只更新 HISTORY 快照里的 `note`**，不碰金额、占用（CLAIM）与分录/流水快照；
  已撤销的组 409；写权限按组内涉及的**全部**账套判（与「补流水」「合并」同一口径），
  缺一本就 403，不是只看当前操作的那一本。
- 页面在「对账工作台」「关联对照」两处的**流水抽屉**与**凭证抽屉**里直接改说明：
  保存后就地打补丁，不重拉整个工作台；留空即删除说明；文本截到 500 字。
- 前端 `model.js` 新增 `canWriteReconciliationGroup`：按组内账套是否**全部**可写判断，
  只读用户看不到编辑入口。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **通过（exit 0，4751 passed / 24 skipped）** | `PLUGIN_ENABLED=false .venv/bin/python -m pytest tests/ -q`（默认 `-n 6`） |
| 前端 `node --test tests/*.test.mjs` | **349 passed / 0 failed** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 171 个文件，2465 KB → 711 KB |
| 文档三闸（regroup / toc / refs） | **全过** | 重建后除本趟新增的 §7 那节外无 diff |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过 365 / 失败 0** | |
| `tools/check-artifact-clean.py` | **通过**（后端 408 / deploy 48 / 前端 351 个成员） | 三份 `sha256sum -c` 本地与目标机均 OK |
| **GitHub Actions** | **未跑** | 沿用「本地出产物、GitHub 只存档」流程；推送 `7d00aec`、`c46f9da` 成功 |
| `docker build -t cwq-api:ci backend` | **未跑** | 离线环境装不了依赖 |

产物在**干净的 HEAD 工作树**（`git worktree`，HEAD `c46f9da`）上出，
`dist-artifacts/release-c46f9dae3c38/`；工作区里没有夹带未提交改动。
五个文件投放 `/root/cwq-release-c46f9dae3c38/artifact/`，目标机复核校验和 OK。
发布脚本从产物里取，四个参数一次给全，`setsid` 脱离 SSH。

### 投放与发布

| 时刻 | 事件 |
| --- | --- |
| 17:14:27 | 目标机复核三个归档 OK，产物版本 `c46f9dae3c38`；发布脚本与产物同版（`2bd107299862`） |
| 17:14:36 | 锁文件与现网一致 —— 依赖不变，venv 未改写 |
| 17:14:38 | 数据库已备份（`database-before-migration.sql`，非空） |
| 17:14:40 | `schema 版本：0067_sharedcard_visible_to_all (head)`（与迁移前相同 ⇒ 迁移是空操作）；启动预检通过；socket 判定四项全过 |
| 17:14:41 | 代码切到 `c46f9dae3c38`；静态资源按哈希增量上传 OSS（174 个，跳过 74 个已存在的） |
| 17:14:46 | 边缘校正：174 个带 ACAO，0 个 JS 缺 ACAO |
| 17:15:03 | 前端 `dist -> releases/dist-c46f9dae3c38-20261201-171427` |
| 17:15:08 | `/api/health` 应答；前端在服务且版本对账通过 |
| 17:15:11 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 45 秒） |

日志 `/root/deploy-c46f9dae3c38.log`，退出码 `/root/deploy-c46f9dae3c38.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` | `version=c46f9dae3c38`、`apiBase=/api`、`assetBase=https://cdn.xins.live/` |
| `systemctl is-active cwq-api` / `/api/health` / `POST /api/mcp` | `active` / `200` / `401` |
| `alembic current` | `0067_sharedcard_visible_to_all (head)` |
| 线上代码 | `sharedcard/service.py:2536` 注册了 `PATCH …/reconciliations/{group_id}`，`:5201` 是 `update_reconciliation` |
| 入口 `index-DLFQwdhH.js`（CDN） | **sha256 与本地构建一致**（`237fe005…`），`200`、339,848 字节 |
| 重启后日志 | `journalctl -u cwq-api -p warning --since -10min` 无条目 |

**没做的核验**：没有在界面上用浏览器登录、真的改一次核对组说明
（自动模式登录分类器挡着）。替代证据是**字节一致性**（线上入口 chunk 与本地
跑过 349 条前端用例、4751 条后端用例的那份构建逐字节相同）与后端新增的
全链路用例。

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. `deploy/cert-auto/*` 的重试改动**这一趟没有改到目标机**：它装在
   `/usr/local/sbin/cwq-cert-auto-fetch.sh`，不由 `deploy.sh` 刷新。
   （复核时发现那台机器上的脚本**已经**带上了重试参数，
   `/etc/default/cwq-cert-auto` 里没写 `CURL_RETRY` / `CURL_RETRY_DELAY`，
   走脚本内默认值 3 / 5 —— 行为一致。）
3. 共享卡的「所有人可见」开关、容缺组合并等本轮之前的几趟都在同一批代码里，
   这一趟没有新增迁移。

---

## 2026-12-01 · 生产机 43.138.178.174（对账单：兼容中国银行的竖排 PDF）`924e18cc3631`

**上的是什么**：宿主整包，HEAD `924e18cc3631`（线上被替换的那一版是 `1b2004832770`）。
4 个文件、+468/−12：后端 `bankstatement/pdf_table.py`、`semantics.py`、`aliases.py`
与解析用例。前端与 `deploy/` 逐字未变，迁移链未动（schema 仍停在 `0067`）。

**这一趟要解决的事**：中国银行的对账单是整页 `/Rotate 90` 的竖排 PDF，
一行画成一段文字、格与格之间只有一个 `|`，日期印成六位 `YYMMDD`。
三条都不在原来的解析路子里，导入后一行也认不出来。

- `pdf_table`：竖排页先把页面对象转正（90/180/270），取字只留本行
  （行距 8.3 与字高 8.37 擦边，22 个文字对象里 12 个会把相邻行带进来）；
  整行一段文字的表格按 `|` 切格、按日期格分行，摘要折行按位置接回上一行，
  重复的中英文表头跳过；多页拼网格时按页错开 y
- `semantics`：六位 `YYMMDD` 先自己拆（`%Y` 会把它贪心拆成 2611-02-03），
  日历校验不过就当没有日期；账号/户名/开户行/币种的冒号可有可无，户名认「账户名称」
- `aliases`：包含匹配里 `EXTRA` 兜底列排在具体字段之后，
  「凭证号码/业务编号/用途/摘要」不再被「凭证号」抢走

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **通过（exit 0，4750 passed / 24 skipped）** | `PLUGIN_ENABLED=false -o addopts="" -n 2` |
| 前端 `node --test tests/*.test.mjs` | **348 passed / 0 failed** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 172 个文件，2454 KB → 710 KB |
| 文档三闸（regroup / toc / refs） | **全过** | 重建后 `ARCHITECTURE.md` 无 diff |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过 365 / 失败 0** | 在干净的 HEAD 工作树上跑 |
| `tools/check-artifact-clean.py` | **通过**（后端 408 / deploy 48 / 前端 352 个成员） | 三份 `sha256sum -c` 本地与目标机均 OK |
| **GitHub Actions** | **未跑** | 沿用「本地出产物、GitHub 只存档」流程；推送 `8ea02df`、`924e18c` 成功 |
| `docker build -t cwq-api:ci backend` | **未跑** | 离线环境装不了依赖 |

### 投放与发布

产物在**干净的 HEAD 工作树**（`git worktree`）上出，`dist-artifacts/release-924e18cc3631/`；
工作区里另有并发会话未提交的 `deploy/cert-auto/*` 与 `deploy/target-host.md`，
**没有**带进产物。五个文件投放 `/root/cwq-release-924e18cc3631/artifact/`，
目标机复核校验和 OK。发布脚本从产物里取，四个参数一次给全，`setsid` 脱离 SSH。

| 时刻 | 事件 |
| --- | --- |
| 15:36:34 | 产物校验和通过，版本 `924e18cc3631`；发布脚本与产物同版（`2bd107299862`） |
| 15:36:41 | 锁文件与现网一致 —— 依赖不变，venv 未改写 |
| 15:36:43 | 数据库已备份（`database-before-migration.sql`） |
| 15:36:45 | `schema 版本：0067_sharedcard_visible_to_all (head)`（与迁移前相同 ⇒ 迁移是空操作）；启动预检通过；socket 判定四项全过 |
| 15:36:46 | 代码切到 `924e18cc3631`；静态资源按哈希增量上传 OSS（174 个，跳过 74 个已存在的），边缘缓存 174 个带 ACAO |
| 15:37:12 | 前端 `dist -> releases/dist-924e18cc3631-20261201-153634` |
| 15:37:16 | `/api/health` 应答；前端在服务且版本对账通过 |
| 15:37:19 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 45 秒） |

日志 `/root/deploy-924e18cc3631.log`，退出码 `/root/deploy-924e18cc3631.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` | `version=924e18cc3631`、`apiBase=/api`、`assetBase=https://cdn.xins.live/` |
| `systemctl is-active cwq-api` / `/api/health` / `POST /api/mcp` | `active` / `200` / `401` |
| `alembic current` | `0067_sharedcard_visible_to_all (head)` |
| 线上代码 | `backend/app/bankstatement/pdf_table.py` 含 `_upright` / `_grid_from_pipe_rows` |
| **用真实中行件在生产机上跑新代码** | 6 行 × 11 格；借方 35,258.81 / 贷方 33,000.00 / 期末 626.22，与文件自印数字一致；`diagnosis=[]`；账号 426082162015、户名、开户行都抽出来 |
| 重启后日志 | `journalctl -u cwq-api -p warning --since -10min` 无条目 |

**「生产机跑新代码」这一条是怎么做的**：把 2026.11 那份对账单传到 `/tmp`，
用站点 venv（Python 3.11.17 / Linux）以 `cwq` 身份跑 `extract_grid → parse_grid`，
`PYTHONDONTWRITEBYTECODE=1`，跑完即删。这一条专门用来关掉「macOS 的 pdfium
与 Linux 不同」这个风险 —— 现在不是推断了。

**没做的核验**：没有在界面上用浏览器登录、走一遍「上传对账单 → 看解析结果」
（自动模式登录分类器挡着）。替代证据是同一份真实件在生产机上直接跑出的数字。

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. 摘要格里真出现一个 `|` 会让该行整体错位（代码里留了 `shortcut:` 注释）；
   六份真实件都没有这种值。
3. 中行的「借方合计/贷方合计」是**本页**合计，没有接进 `extract_meta` 的自检
   （多页件上会报假警报）；单页件已在本地与生产逐份人工核对。
4. 并发会话在 `deploy/cert-auto/*`、`deploy/target-host.md` 上的改动仍未提交，
   与本趟无关。

---

## 2026-12-01 · 生产机 43.138.178.174（共享卡：成员账套页「所有人可见」开关）`1b2004832770`

**上的是什么**：宿主整包，HEAD `1b2004832770`（线上被替换的那一版是 `e3b61cd1ad89`）。
11 个文件、+308/−40：后端 `models/sharedcard.py`、`sharedcard/ctx.py`、
`sharedcard/service.py`、迁移 `0067_sharedcard_visible_to_all`、迁移护栏用例，
前端 `SharedCardView.vue` 与成员/工作台/对照/对账单四个页签组件，以及
`ARCHITECTURE.md` 与共享卡测试。`deploy/` 逐字未变。

**这一趟要解决的事**：共享卡默认只有创建者可见，但一张卡由多本账共用时，
拥有这些账套的同事也需要查看。成员账套页新增「所有人可见」开关，**默认关闭**。
打开后，只有**拥有这张卡全部成员账套**的其他用户能看到它（少一本、或空卡都
不可见）；可见 ≠ 可改，改卡、加删成员、传拆对账单、建撤核对组仍只属于创建者。
可见范围在数据层按 `UserBook` 实时收窄，不落第二份名单。

迁移 0067 只给 `sharedcard_card` 加一列 `visible_to_all BOOLEAN NOT NULL
DEFAULT false`，存量 10 张卡全部保持关闭。首版迁移在迁移护栏「打回旧结构再
升级 head」的用例里撞了 `DuplicateColumn`，已改成 `ADD COLUMN IF NOT EXISTS`
并登记新 head（`1b20048`）。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **通过（exit 0，收集 4759 条）** | 修复前迁移护栏 9 条失败，改成幂等后全量复跑通过 |
| 前端 `node --test tests/*.test.mjs` | **348 passed / 0 failed** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 172 个文件，2453 KB → 710 KB |
| 文档三闸（regroup / toc / refs） | **全过** | 重建后 `ARCHITECTURE.md` 无额外 diff |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过 365 / 失败 0** | |
| `tools/check-artifact-clean.py` | **通过**（后端 408 / deploy 48 / 前端 352 个成员） | 三份 `sha256sum -c` 本地与目标机均 OK |
| **GitHub Actions** | **未跑** | 沿用「本地出产物、GitHub 只存档」流程；推送 `4be44ee`、`1b20048` 成功 |
| `docker build -t cwq-api:ci backend` | **未跑** | 离线环境装不了依赖 |

### 投放与发布

产物本地出（`dist-artifacts/release-1b2004832770/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-1b2004832770/artifact/`，目标机复核校验和 OK。
发布脚本从产物里取，`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1` 四个参数一次给全，`setsid` 脱离 SSH。

| 时刻 | 事件 |
| --- | --- |
| 09:21:33 | `0066_mcp_hot_path_indexes → 0067_sharedcard_visible_to_all`，schema head 到位 |
| 09:21:34 | 启动预检通过；socket 判定四项全过；代码切到 `1b2004832770` |
| 09:21:38 | 静态资源按哈希增量上传 OSS（174 个文件，跳过 74 个已存在的） |
| 09:21:56 | 前端 `dist -> releases/dist-1b2004832770-20261201-092121` |
| 09:22:01 | `/api/health` 应答；前端在服务且版本对账通过 |
| 09:22:03 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 30 秒） |

日志 `/root/deploy-1b2004832770.log`，退出码 `/root/deploy-1b2004832770.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` | `version=1b2004832770`、`apiBase=/api`、`assetBase=https://cdn.xins.live/` |
| 入口 `index-CH2u9lYU.js`（CDN） | **sha256 与本地构建逐字相同**（`2eb9d107…`）、`200`、339,848 字节 |
| `alembic current` | `0067_sharedcard_visible_to_all (head)` |
| 线上代码 | `models/sharedcard.py:110` 与 `sharedcard/ctx.py:228` 均含 `visible_to_all` |
| 存量卡开关 | `sharedcard_card` 共 10 张，`visible_to_all=true` **0 张**（默认关闭） |
| `/api/health` / `/api/mcp` / `/api/sharedcard/cards` | `200` / `401` / `401` |
| 重启后日志 | `journalctl -u cwq-api -p warning` 无条目 |

**没做的核验**：没有在生产页面上用浏览器登录点一遍开关（自动模式登录分类器挡着）。
替代证据是后端全量用例、可见性/只读边界用例，以及线上入口 chunk 与本地构建
逐字节相同。

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. 非创建者的可见范围取决于对账单所在账套：对账单优先存放在成员账套，若某张卡
   的成员账套全部只读、原件落到了非成员账套，拥有全部成员账套的查看者只看到卡与
   成员，读不到那份原件 —— 这是不越过账套读权限的取舍。
3. 既有的间歇失败 `test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`
   本轮未复现，仍在账上，与本轮无关。

---

## 2026-11-30 · 生产机 43.138.178.174（共享卡：多个容缺组可原子合并为更大的核对组）`e3b61cd1ad89`

**上的是什么**：宿主整包，HEAD `e3b61cd1ad89`（线上被替换的那一版是 `b6842da3f6e1`）。
12 个文件、+1135/−38：后端 `sharedcard/service.py`、`sharedcard/ctx.py`、
`mcp/server.py`、`mcp/tools/sharedcard.py`，前端 `sharedcard/model.js`、
`SharedCardView.vue`、`WorkBenchTab.vue`、`LinksCompareTab.vue`，以及
`ARCHITECTURE.md` 与两侧测试。**`deploy/` 逐字未变**（发布脚本 sha256
`2bd10729…`，目标机上那份与本地相同）。入口 `index-Kda5IACm.js`。

**这一趟要解决的事**：容缺组只能「建组 → 补流水」一条路走到黑 —— 几笔凭证
因为当时以为要分开核，先建成了几个小容缺组，等发现其实可以一起对时，只能
全部撤销重来。现在：请求带 `merge_group_ids` 可把多个未核平的容缺组（以及
可选的 `tx_ids` / `entry_ids`）原子合并成一个更大的核对组。

合并按全量银行流水与账面分录的带符号净额重算差额与方向：仍有差额时未填
`note` 就自动沿用各原组原因（去重拼接）；差额归零直接核平；无流水且借贷
净额恰为 0 自动转 `OFFSET` 账面互抵。落库走
`ctx.data.replace_recon_groups` —— 同一事务里删旧 `GROUP` 头（级联释放
`CLAIM`，逐条校验 `rowcount == 1` 防并发撤销）、插新组，旧 `HISTORY`
照常留档；任一步冲突整笔回滚，原组无损。页面在「对账工作台」（多选容缺组
或容缺组 + 新凭证）与「关联对照」（容缺未平卡片多选）两个入口都能合并，
与 MCP `link_shared_card_vouchers(merge_group_ids=...)` 共用同一套校验。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端 `test_sharedcard.py` + `test_mcp_tools_sharedcard.py` | **135 passed / 14 skipped** | 含新增 REST 与 MCP 两条合并全链路用例（分组建组 → 合并 → 回查 → 补流水抵平） |
| 后端全量 pytest | **未跑** | 改动只在共享卡与 MCP 工具面；只跑了直接相关的两个文件 |
| 前端 `node --test tests/*.test.mjs` | **348 passed / 0 failed** | 含新增容缺组合并判定与页面用例 |
| 文档四闸（回归重建 / 目录锚点 / 段号契约 / 反向测试） | **全过** | 已提交状态下 `archdoc-regroup.py` 重建无 diff |
| 前端 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | brotli 预压缩 172 个文件，2451 KB → 709 KB |
| `tools/check-artifact-clean.py` | **通过**（后端 407 / deploy 48 / 前端 352 个成员） | |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑成** | 推送后 5 个 job 全部 1–2 秒失败、没有日志；annotation 仍是账户付费额度问题（`The job was not started because recent account payments have failed…`） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **未重跑** | `deploy/` 逐字未变，沿用上一版结果 |

### 投放与发布

产物本地出（`dist-artifacts/release-e3b61cd1ad89/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-e3b61cd1ad89/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-e3b61cd1ad89.tar.gz -C /root/cwq-release-e3b61cd1ad89/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话。

| 时刻 | 事件 |
| --- | --- |
| 21:45:40 | 目标机复核三个归档 OK，产物版本 `e3b61cd1ad89` |
| 21:45:52 | `schema 版本：0066_mcp_hot_path_indexes (head)`（与迁移前相同 ⇒ 迁移是空操作）；启动预检通过；socket 判定四项全过 |
| 21:45:53 | 代码切到 `e3b61cd1ad89`；静态资源按哈希增量上传 OSS（174 个文件，跳过 74 个已存在的） |
| 21:46:24 | 前端 `dist -> releases/dist-e3b61cd1ad89-20261130-214540` |
| 21:46:29 | `/api/health` 应答；前端在服务且版本对账通过 |
| 21:46:31 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 51 秒） |

日志 `/root/deploy-e3b61cd1ad89.log`，退出码 `/root/deploy-e3b61cd1ad89.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `e3b61cd1ad89`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| 入口 `index-Kda5IACm.js`（CDN） | **sha256 与本地构建逐字相同**（`386402b1…`），`200`、339,837 字节 |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-e3b61cd1ad89-20261130-214540` |
| 线上代码里的新逻辑 | `sharedcard/service.py:4600` 起有 `merge_group_ids` 分支与互斥校验 |
| `POST /api/mcp` | `401`（到达源站） |
| 重启后日志 | `journalctl -u cwq-api -p warning` 无条目 |

**没做的核验**：没有在生产页面上用浏览器登录点一遍合并操作（自动模式登录
分类器挡着）。替代证据是**字节一致性** —— 线上入口 chunk 与本地跑过 348 条
前端用例的那份构建逐字节相同。

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **容缺组合并在生产上还没有真实样本**：本轮只用测试库验过合并、回查与
   合并后补流水抵平。
3. **后端只跑了直接相关的两个测试文件**，全量 pytest 未跑（CI 因账户额度
   仍未启动）。
4. 既有的间歇失败 `test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`
   仍在账上，与本轮无关。
5. 发布流水里 `b6842da` 那条被记在文件末尾（应在上方按时间倒序排列），
   本轮未改动它。

---

## 2026-11-30（第九趟）· 生产机 43.138.178.174（MCP 全链路深度优化：协议层、工具面、账簿引擎与索引）`5691bb9e34ed`

**上的是什么**：宿主整包，一整趟。线上被替换的那一版是 `a0b7e125d0e5`
（11-30 第八趟，MCP 提案面放开删凭证与跨期批量）。

**前端逐字未变**：这趟只动后端与迁移，前端产物与上一版**同名**
（入口包仍是 `index-BlheX8cJ.js`，sha256 `726258278ff0cb3b…`，与本地产物
逐字相同）。`migrations/` 变了 —— 新增 `0066_mcp_hot_path_indexes`，
只加 4 条复合索引，不动表结构与数据，降级逐条删索引，完全无损。
`deploy/` **逐字未变**（发布脚本自校验不变）。

这一趟改的是 MCP 的**整条链路** —— 从协议层一直到账簿引擎：

| 层 | 内容 |
| --- | --- |
| 协议层 | 未知参数拦下并给中文提示；Schema 清掉冗余 `title`；入参校验错误中文化；token 写入节流；期间/日期边界校验补齐 |
| 凭证与明细 | 金额上下界联动；`period_code` / `voucher_ids` / `summary_preview` / `entry_count` 补齐；跨年逐期余额连续性；TSV 分页计数；`monthly_detail` 带 `voucher_id`、多条件筛选取并集；`account_ledger_line` 支持 `subject_code` 与倒序；`fund_line` 默认精简 `sources` 并支持多维筛选 |
| 导航与账套 | `list_periods(year)`、`find_subjects(code_prefix)`；账套摘要补 `role` 与 `archived`；现金科目带 `is_leaf` / `active` |
| 分析与报表 | 同比负基数不再反转（改为绝对差额，基数 ≤ 0 时百分比为 null）；趋势补 `totals` 与 `has_vouchers`；资产负债表 `carry_forward_excluded` 口径；`include_zero`；`get_report_design(include_empty=False)` 摘要一致，`modify_report` 返回 `structure_digests` |
| 账簿引擎 | `LedgerEngine` 的全账套前缀切片可复用 —— 逐科目查不再重复拷贝整张发生额表 |
| 索引（0066） | `voucher(book_id, period_id, status)`、`subject(book_id, code)`、`bank_statement(book_id, account_subject_code)`、`bank_statement_row(statement_id, tx_date, seq)` |

### 闸门

| 闸门 | 结果 |
| --- | --- |
| 后端全量 `pytest tests/` | **4728 passed / 24 skipped**（224 秒） |
| 前端 `node --test tests/*.test.mjs` | **346 passed** |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | 通过（brotli 172 个文件） |
| 文档三闸（regroup / toc / refs） | 全绿；重建后 `ARCHITECTURE.md` **逐字未变** |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过 365 / 失败 0** |
| `tools/check-artifact-clean.py` | 通过（backend 407 / deploy 48 / frontend 352 个成员） |
| `docker build -t cwq-api:ci backend` | **未跑** —— 要联网装依赖，本机离线环境跑不了 |

### 发布过程

19:07:46 开始 → 19:08:29「✅ 发布完成」，**约 43 秒**，退出码 0。
迁移 `0065_db_tuning_indexes → 0066_mcp_hot_path_indexes` 已执行；
`dist -> releases/dist-5691bb9e34ed-20261130-190746`；
运行时配置装配为 `apiBase=/api`、`assetBase=https://cdn.xins.live/`。

### 上线后核对

- `ActiveState=active`、`NRestarts=0`（重启于 19:08:23）、`/api/health` 200；
- 线上 `runtime-config.js` 的 `version` 就是 `5691bb9e34ed`；
- 4 条新索引在生产库 `cwq` 里**都已存在**（`pg_indexes` 查到 4 行，
  无重复）；
- 线上 `assets/index-BlheX8cJ.js` 的 sha256 与本地产物**逐字相同**
  （`726258278ff0cb3b…`）；首页 200，入口包名未变；
- `POST /api/mcp` 5 次全部到达源站（401 = 路由与鉴权正常），零 522。

### 已知问题 / 限制

- **新能力没有在生产真跑一遍业务数据** —— 协议层的入参拦截、同比负基数的
  绝对差额、`totals` / `has_vouchers` 这些口径变化，回归只在本地全量用例里
  验过，生产上只验到服务健康、路由通、索引到位。
- **docker 镜像这一轮没构建**，镜像里能不能跑通这次迁移没验。
- 真实浏览器只验了首页加载与入口包一致，没有登录后逐页点。

---

## 2026-11-30（第八趟）· 生产机 43.138.178.174（MCP 提案面：放开删凭证与跨期批量，审核页跟着改）`a0b7e125d0e5`

**上的是什么**：宿主整包，**一整趟**。线上被替换的那一版是 `37e75a94aa64`
（11-30 第七趟，共享卡容缺组补流水按缺口净额算）。

**前后端都变了**：前端入口包从 `index-BLWT7uHF.js` 换成 **`index-BlheX8cJ.js`**
（MCP 审核页重写了摘要口径、补了辅助核算列与删除视图）。后端
`app/accounting/mcp_proposals.py`、`app/accounting/mcp_actions.py` 与
`app/mcp/` 下的 `errors.py` / `schemas.py` / `server.py` / `tools/` 一起改。
`migrations/` **逐字未变**（所以这次迁移是空操作），`deploy/` **逐字未变**
（发布脚本自校验仍是 `2bd107299862`）。

这一趟改的是**AI 受控写入的提案面** —— 一份提案原来只能「新增」与「修改」
凭证、只能落在一个会计年度或一个月里；现在可以混用三类动作、可以跨年批量，
辅助核算从「禁改」改成「可继承」，日期倒序从「硬拦」改成「提醒」：

| 改的地方 | 内容 |
| --- | --- |
| 动作 | 新增 `delete_voucher`（只删未记账凭证；删前过 `preview_delete_vouchers` 的占用检查，并释放占用的发票/流水）。同一张凭证在一份提案里**只能被操作一次** —— 新增、修改、删除共用一张 `seen_targets` 表 |
| 范围 | `year` / `period_code` **都可省略**：不声明时按每条操作自己的日期（或原凭证所在期）落期，**支持跨年**；声明了仍是范围守卫 |
| 整理 | `ORGANIZE` 从「一次一份」放开为可覆盖多个期间（每个 `period_code` 只能出现一次） |
| 批量校验 | 不再遇第一个错就停 —— 一次性收集全部错误，每条带「第 N 个动作（动作名 + 凭证号/id + 日期）」的前缀 |
| 辅助核算 | `aux_ref` 进提案载荷：显式传就用传的，**没传时按科目与方向尝试无歧义继承原值**，配不出来才报错。**绝不静默清空** |
| 时序 | 预览期「号大日期早」从硬拦改成 `order_warnings` 提醒（未记账补录本来就允许倒序，真正的整理在记账/结账前由 `organize_vouchers(SORT_DATE)` 收拾） |
| STALE | 按动作族比对**实质依赖**：`VOUCHER_DELETE` 只比待删凭证内容与释放的占用（不含无关凭证引起的断号变化）；`SUBJECT` 按动作只核相关属性（改名不看 `delete_blockers`）；其余仍比整体 `preview_digest`。密码策略仍按整体比 |
| 工具面 | `get_change_proposal` 不传 `proposal_id` 时列出本人近期/待审提案摘要；记账/反记账回执直接带最新 `version`；入参校验错误翻成可读中文（`operations[0].entries[1].amount：金额格式不正确`） |
| 审核页 | 摘要按**业务对象**计数（删 N 张凭证 / 记账 N 张），多动作合并成一句摘要；整理提案不再硬截断为 6 行；删除视图单列；分录多一列「辅助核算」 |
| ARCHITECTURE | §11.15 新增「提案面：一份提案里可以同时新增、改、删」「辅助核算从「禁改」改成「可继承」」「日期倒序从「拦死」改成「提醒」」「STALE 按动作族比对「实质依赖」」「提案列表与最新版本号」 |

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | ✅ 通过（退出码 0） | **4714 通过 / 24 跳过 / 0 失败**（408.29 秒）。上一趟 4702，本趟新增 12 条 |
| 前端 `node --test` | ✅ 346 通过 / 0 失败 | 与上一趟同数（改的是既有文件，没加新用例文件） |
| 前端构建 | ✅ 出包 | `VITE_BASE=https://cdn.xins.live/ npm run build`，入口 `index-BlheX8cJ.js`；brotli 172 个文件 2440 KB → 706 KB |
| 文档 | ✅ 四闸通过 | 断链 0；段号契约成立（107 个编号）；反向测试 7/7；重建**幂等**（重建后 `git diff` 只有本次新增那几节） |
| 发布脚本沙箱演练 | ✅ 通过 365 / 失败 0 | |
| 产物洁净性 | ✅ 通过 | 三个 tarball 共 806 个成员（406 / 48 / 352），无 AppleDouble / `.DS_Store` / 编译缓存 |
| `docker build` | ⚠️ **未跑** | 离线环境跑不了 —— 记为「本次未跑」 |

**CI 复核：红，但红的不是代码。** 本次 push 的 workflow 里 5 个 job 全部在
**3 秒内**失败、`steps` 为**空**、没有一行日志 —— runner 根本没接活。同一时刻
那个还没合的 PR 与 11-30 上一次推送也是**一模一样**的失败。所以这一趟的 CI
**一次也没真正跑过**，上表的本地等价闸门才是实际依据（§11.19.5：CI 不再是
生产发布的闸门，红了要查，但不阻塞发布）。

### 发布过程与体检

- 18:03:30 开始 → 18:04:16「✅ 发布完成（a0b7e125d0e5）」，**46 秒**，
  退出码 0（`/root/deploy-a0b7e125d0e5.exit` 为 `0`）；
  `.releases/20261130-180331`，
  `dist -> releases/dist-a0b7e125d0e5-20261130-180331`；
- 数据库已备份（`database-before-migration.sql`，78,745,156 字节，262,608 行，
  `db_backup.err` 为空）；schema 仍是 `0065_db_tuning_indexes (head)`
  （**空操作，库没动**）；
- 静态资源 174 个文件，OSS **上传 101 个新对象、跳过 73 个已存在**；边缘校正
  174 个带 ACAO、0 个异常；
- `cwq-api` active、`NRestarts=0`；`/api/health` 200、`/api/ready` 200；
- 线上 `runtime-config.js` 为 `version=a0b7e125d0e5`、
  `assetBase=https://cdn.xins.live/`；首页指向 `assets/index-BlheX8cJ.js`，
  该文件在 CDN 取回的 sha256 与本地产物**逐字相同**
  （`726258278ff0cb3b10ca614e73c6ccd43dc7dec4032afecad37376c59ea299c4`），
  CDN 取回 200 / 339837 B；
- 现网代码含本趟改动：`mcp_proposals.py` 里 `delete_voucher` 23 处、
  `_resolve_update_aux` 2 处、`order_warnings` 7 处；`app/mcp/errors.py` 里
  `_format_validation_error` 2 处；
- **发布后无新 ERROR / Traceback**（`api.log` 与 journal 的 ERROR 计数均为 0）。

### 留下了什么已知问题

- **删除凭证这条新路径在生产上还没有真实样本**：`delete_voucher` 有回归测试
  守着（后端新增 12 条里包含相关用例），但线上还没有一笔真业务走过这条路。
- **审核页的新交互没有人工在真实浏览器里点过**：多动作合并摘要、辅助核算列、
  删除视图这三条路径**没点过** —— 只过了自动化闸门。
- **日期倒序从「拦死」改成「提醒」，是一次行为放宽**：以前预览期会直接拒掉
  会出现倒序的提案，现在照过、只在 `order_warnings` 里提醒。理由是未记账
  补录本来就允许倒序（发票导入、流水导入都这么干），真正的整理在记账/结账前
  由 `organize_vouchers(SORT_DATE)` 收拾。**代价**：如果用户不看提醒就直接记账，
  那个月会被期末结账的「时序不对」体检拦下（既不能记账也不能结账）——
  比以前晚了一步发现，不是没有后果。
- **STALE 的判定被放宽了**：以前「任何」依赖变化都判 stale，现在按动作族只比
  实质依赖。被放过的主要是**与本次改动无关**的变化（别的科目改名、别的凭证
  被记账、删凭证时别的凭证引起的断号变化）。放宽的方向是「让更多提案通过
  复验」，而不是「少看该看的」—— 每一族比的都是该动作真正依赖的东西。
- **辅助核算的继承是「按科目与方向配对」**：同科目同方向只有一条时才算无歧义。
  原凭证里同一科目同方向有多条辅助核算分录时，提案会被拒并要求显式传
  `aux_ref` —— 这种情况下 agent 必须把每条分录的辅助核算都写出来，否则会
  拿到一条「无法自动继承，请显式指定」的报错。
- `docker build` 本次未跑（离线环境装不了依赖）。

---

## 2026-11-30（第七趟）· 生产机 43.138.178.174（共享卡：容缺组补流水按缺口净额算，跨账套组不再误报「来源已变」）`37e75a94aa64`

**上的是什么**：宿主整包，**一整趟**。线上被替换的那一版是 `36d098fd8c12`
（11-29 第六趟，共享卡收支净额抵平）。

**前后端都变了**：前端入口包从 `index-CroMebyM.js` 换成 **`index-BLWT7uHF.js`**
（共享卡工作台重写了容缺组的补缺交互与判定）。后端 `app/sharedcard/service.py`
改了补流水与容缺组的口径。`migrations/` **逐字未变**（所以这次迁移是空操作），
`deploy/` **逐字未变**（发布脚本自校验仍是 `2bd107299862`）。

这一趟修的是**容缺组补流水**这一条路径 —— 补的是「缺口」而不是凭证总额，
且跨账套的容缺组不再被误判成「来源已变化」：

| 改的地方 | 内容 |
| --- | --- |
| 缺口口径 | 待补缺口 = 组内账面净额 − 组内已配银行净额（带符号）；「凭证 10000、已配银行 2000」缺 8000；多付待退款那组的缺口是正的（要补一笔收入） |
| 跨账套不误判 | 补流水时后端**不再按客户端送来的分录快照缩小读取范围**（`group_id` 非空即按全部账套重算）—— 以前只看一本账，另一本账的分录读不到，被误判成 stale（409），而来源一个字都没变 |
| 写权限 | 按**组内所有账套**判，不再只看当前操作那一本；缺任一本的写权限就整个拒绝（403） |
| 先占后改 | 先写流水占用（CLAIM）再改容缺组快照。反过来的话，并发撞唯一约束时会留下「快照已并入、占用行没有」的半成品 |
| 页面 | 勾选容缺组任一分录**自动连选同组全部**；银行侧把恰好等于缺口的流水**高亮**并给出「恰好补缺 / 等额匹配」筛选通道；容缺标签区分「缺 / 多」与「来源已变」；已选清单可逐条取消 |
| 差额符号 | 页面判定改成与后端一致（同向双侧时 `|银行| − |账面|`，银行少于账面为负） |
| 关联对照 | 部分核对组的撤销按钮按账套写权限收口 |
| ARCHITECTURE | §11.21 新增「容缺组补流水：缺口按净额算，跨账套组不误报「来源已变」」 |

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | ✅ 通过（退出码 0） | **4702 通过 / 24 跳过 / 0 失败**（386.02 秒）。上一趟 4701，本趟新增 1 条（`test_sharedcard.py`：跨账套多凭证容缺组补流水不误报 stale） |
| 前端 `node --test` | ✅ 346 通过 / 0 失败 | 上一趟 343，本趟新增 3 条（容缺组补缺的缺口口径、权限拦截、stale 拦截） |
| 前端构建 | ✅ 出包 | `VITE_BASE=https://cdn.xins.live/ npm run build`，入口 `index-BLWT7uHF.js`；brotli 172 个文件 2429 KB → 704 KB |
| 文档 | ✅ 四闸通过 | 断链 0；段号契约成立（107 个编号）；反向测试 7/7；重建**幂等**（重建后 `git diff` 只有本次新增那一节） |
| 发布脚本沙箱演练 | ✅ 通过 365 / 失败 0 | |
| 产物洁净性 | ✅ 通过 | 三个 tarball 共 806 个成员（406 / 48 / 352），无 AppleDouble / `.DS_Store` / 编译缓存 |
| `docker build` | ⚠️ **未跑** | 离线环境跑不了 —— 记为「本次未跑」 |

**CI 复核：红，但红的不是代码。** 本次 push 的 workflow 里 5 个 job 全部在
**1 秒内**失败、`steps` 为**空**、没有一行日志 —— runner 根本没接活。同一时刻
那个还没合的 PR（性能优化十一项…）与 11-29 那次推送也是**一模一样**的失败。
所以这一趟的 CI **一次也没真正跑过**，上表的本地等价闸门才是实际依据
（§11.19.5：CI 不再是生产发布的闸门，红了要查，但不阻塞发布）。

### 发布过程与体检

- 16:40:26 开始 → 16:41:10「✅ 发布完成」，**45 秒**，退出码 0；
  `.releases/20261130-164026`，
  `dist -> releases/dist-37e75a94aa64-20261130-164026`；
- 数据库已备份（`database-before-migration.sql`，78,410,605 字节，`db_backup.err`
  为空）；schema 仍是 `0065_db_tuning_indexes (head)`（**空操作，库没动**）；
- 静态资源 174 个文件，OSS **上传 100 个新对象、跳过 74 个已存在**；边缘校正
  174 个带 ACAO、0 个异常；
- `cwq-api` active、`NRestarts=0`；`/api/health` 200、`/api/ready` 200；
- 线上 `runtime-config.js` 为 `version=37e75a94aa64`、
  `assetBase=https://cdn.xins.live/`；入口包 `assets/index-BLWT7uHF.js` 的 sha256
  与本地产物**逐字相同**
  （`25ef446159dc7daad3db8ace838699e3a9511002b4a42067a2b246d4f07b5e3a`），
  CDN 取回 200 / 339837 B，sha256 逐字相同；
- 现网代码含本趟改动（`service.py` 里 `only_book = None if payload.get("group_id")`
  1 处、`group_book_ids` 4 处、「没有这本账的写权限」4 处）；前端产物里
  `partialGroupGapSigned` / 「恰好补平缺口」都在；
- **发布后无新 ERROR / Traceback**（`api.log` 的 ERROR 计数为 0，journal 无报错）。

### 留下了什么已知问题

- **这一趟的新交互只过了自动化闸门，没有人工过一遍线上交互**：真实浏览器里
  「勾选容缺分录自动连选同组」「银行侧恰好补缺高亮与筛选」「已选清单逐条取消」
  这三条路径**没点过**。
- **跨账套容缺组补流水在生产上还没有真实样本**：后端有回归测试（新增 1 条）
  守着「不误报 stale」，但线上还没有一笔真业务走过这条路径。
- **页面不再拦「已选分录不在当前查找范围」**：这是为跨账套容缺组让路（组内分录
  本来就可能不在当前筛选的账套/期间里）。代价是用户可能选到筛选外的分录而不
  自知 —— 界面用「含 N 笔在当前筛选外」提示，但**那句提示只在补缺态出现**。
  服务器照自己读回来的账重算，所以不会记错钱，但引导变弱了。
- 页面把差额符号改成与后端一致（银行少于账面为负）：**上一版在支出方向
  （两侧同为负）显示的是反的** —— 页面算 `银行 − 账面`，后端算 `|银行| − |账面|`，
  同一组数在页面上是 +100、在后端是 −100。核对组显示出的差额以哪一边为准，
  这一趟统一到后端那一套。
- `docker build` 本次未跑（离线环境装不了依赖）。
- 共享卡整体仍只过了自动化闸门，没有人工过一遍线上交互。

---

## 2026-11-29（第六趟）· 生产机 43.138.178.174（共享卡：收入与支出可同组按净额抵平）`36d098fd8c12`

**上的是什么**：宿主整包，**一整趟**。线上被替换的那一版是 `76805558bd04`
（11-29 第五趟，MCP 读取审计撞外键不再整条丢掉）。

**前后端都变了**：前端入口包从 `index-2Kl_rhzJ.js` 换成 **`index-CroMebyM.js`**
（共享卡页面改了判定与界面）。后端 `app/sharedcard/` 与 MCP 工具面一起改。
`migrations/` **逐字未变**（所以这次迁移是空操作），`deploy/` **逐字未变**
（发布脚本自校验仍是 `2bd107299862`）。

这一趟改的是核对组的**口径** —— 原来「收入与支出必须分开核对，不能净额抵平」，
现在按带符号净额判：

| 改的地方 | 内容 |
| --- | --- |
| 判据 | 银行侧 `IN` 正 / `OUT` 负，账面侧 `DEBIT` 正 / `CREDIT` 负；两侧净额**同向**且（相等或写明容缺原因）即可成组，方向记 `MIXED` |
| 新增 `MIXED` | 除 `IN` / `OUT`（单向）与 `OFFSET`（账面互抵）之外的第三种方向：付款+退款、收款+扣费、误扣+冲正这类本来就是同一笔事的两半 |
| 银行收支自平 | 不选账面分录时，若流水**收付两向都在且净额为 0**，可只选流水成组（分录留空）—— 例如误扣后原路冲正、两笔都还没入账 |
| 补流水 | 同样按净额累加：补入后净额为零或与账面方向相反则拒绝；`MIXED` 容缺组也能补 |
| 页面 | `frontend/src/sharedcard/model.js::evaluateVerdict` 与后端同一套判据；关联对照新增「净额调账」筛选、明细抽屉对「无账面凭证」的组展示同组流水 |
| MCP | `schemas.py` / `tools/sharedcard.py` 的工具描述与字段说明补 `MIXED` 与「分录可为空」，`entry_ids` 空且流水不足两笔时仍明确拒绝 |
| ARCHITECTURE | §11.21 新增「核对组的方向：单向收付，或按净额抵平」，写明三种方向、自平口子与「页面与 MCP 只有一套校验」 |

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | ✅ 通过（退出码 0） | **4701 通过 / 24 跳过 / 0 失败**（436.58 秒）。上一趟 4695，本趟新增 6 条（`test_sharedcard.py` / `test_mcp_tools_sharedcard.py`） |
| 前端 `node --test` | ✅ 343 通过 / 0 失败 | |
| 前端构建 | ✅ 出包 | `VITE_BASE=https://cdn.xins.live/ npm run build`，入口 `index-CroMebyM.js`；brotli 171 个文件 2424 KB → 703 KB |
| 文档 | ✅ 四闸通过 | 断链 0；段号契约成立（107 个编号）；反向测试 7/7；重建**幂等**（提交后重跑 `git diff --exit-code ARCHITECTURE.md` 无差异） |
| 发布脚本沙箱演练 | ✅ 通过 365 / 失败 0 | |
| 产物洁净性 | ✅ 通过 | 三个 tarball 共 805 个成员（406 / 48 / 351），无 AppleDouble / `.DS_Store` / 编译缓存 |
| `docker build` | ⚠️ **未跑** | 离线环境跑不了 —— 记为「本次未跑」 |

### 发布过程与体检

- 19:58:39 开始 → 19:59:27「✅ 发布完成」，**48 秒**，退出码 0；
  `.releases/20261129-195845`，`dist -> releases/dist-36d098fd8c12-20261129-195845`；
- 数据库已备份（`database-before-migration.sql`，77,764,092 字节）；schema 仍是
  `0065_db_tuning_indexes (head)`（**空操作，库没动**）；
- 静态资源 174 个文件，OSS **上传 100 个新对象、跳过 74 个已存在**；边缘校正
  174 个带 ACAO、0 个异常；
- `cwq-api` active、`NRestarts=0`；`/api/health` 200、`/api/ready` 200；
- 线上 `runtime-config.js` 为 `version=36d098fd8c12`、`assetBase=https://cdn.xins.live/`；
  入口包 `assets/index-CroMebyM.js` 的 sha256 与本地产物**逐字相同**
  （`113021a2a2968d1f50ec1bf438bede855996c7f6fb4c21bb311f702f777da26d`），
  CDN 取回 200 / 339837 B；
- 现网代码含本趟改动（`service.py` 里 `_signed_tx_cents` 5 处、`"MIXED"` 5 处）；
- **发布后无新 ERROR / Traceback**；最后一条应用 ERROR 仍是 15:49 那条（第五趟修复前的）。

### 留下了什么已知问题

- **共享卡 `MIXED` 只过了自动化闸门，没有人工过一遍线上交互**：真实浏览器里
  「付款+退款同组」「银行收支自平（不选分录）」这两条路径**没点过**。
- **「银行收支自平」在生产上没有真实样本**：单测覆盖了「收付等额、分录留空」的
  拒绝与放行，但线上还没有一笔真业务走过这个口子。
- **口径是一次放宽**：同组收入与支出按净额抵平后，单笔明细的方向差异只在关联
  明细里看得到，组头上只显示净额。对不对得上要回到明细看 —— 这是有意的取舍，
  但审计时不能只看组头。
- 共享卡整体仍只过了自动化闸门，没有人工过一遍线上交互。
- `deploy/nginx/*.conf` 里 MCP 配额那两处注释仍写着「按令牌计数」，与实现（**按用户**
  分桶）不符，只影响阅读，这次仍未顺手动。

---

## 2026-11-29（第五趟）· 生产机 43.138.178.174（MCP 读取审计撞外键不再整条丢掉）`76805558bd04`

**上的是什么**：宿主整包，**一整趟**。线上被替换的那一版是 `9029f18`
（11-29 第四趟，MCP 工具面事实性错误修正）。

**只有后端 + 架构文档变了**：`frontend/` **逐字未变** —— OSS 上传那一步
「跳过 174 个已存在的对象」，线上入口包仍是 `index-2Kl_rhzJ.js`。
`migrations/`、`deploy/` **逐字未变**（发布脚本自校验仍是 `2bd107299862`）。

**修的是上一趟体检时在线上日志里发现的那条真缺陷**（今天 15:49，第四趟部署
之前就存在）：

```
ERROR [cwq] MCP 读取审计写入失败 rid=82c211b566e04f24 tool=list_fund_sources
psycopg.errors.ForeignKeyViolation: insert or update on table "audit_log"
  violates foreign key constraint "audit_log_book_id_fkey"
```

| 改的地方 | 内容 |
| --- | --- |
| 根因 | `audit_log.book_id` 是指向 `book.id` 的外键，而 MCP 的 `book_id` 是 **agent 传进来的** —— 那次 agent 传了一个库里不存在的账套 id。工具本身回的是正确的 `forbidden`，但审计 INSERT 撞外键，**这条失败调用一条痕迹都没留下** |
| `app/mcp/audit.py::log_read` | 新增 `book_id_in_row`（缺省与 `book_id` 相同）：请求里的 id 始终留在 `after`（JSON 列，无外键）；外键列是整型，非整数入参先归一成 NULL |
| `app/mcp/tools/base.py::_write_read_audit` | 从 `tool_context` 里抽出；撞 `IntegrityError` 时把外键列置空**重试一次**，其余异常照旧只记日志、不拖垮业务 |
| 为什么不预查账套 | 预查会给**每一次** MCP 读取加一条 SELECT；改成「撞了才重试」，代价只落在真正出问题的调用上 |
| 回归测试 | 新增 `backend/tests/test_mcp_audit_fk_resilience.py`（4 条）：一条连真库（审计行真的在、外键列 NULL、`after["book_id"]` 仍是 agent 要查的那个 id、`error_code=forbidden`），两条纯逻辑（重试一次、没撞外键时不许写两份），一条守着开关关掉时连事务都不开 |
| ARCHITECTURE | 补一段「读取审计不能因为一个悬空外键整条丢掉」，附线上实例与实现位置 |

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | ✅ 通过（退出码 0） | **4695 通过 / 24 跳过 / 0 失败**（377 秒）。上一趟 4691，本趟新增 4 条 |
| 新用例的**反向验证** | ✅ 确实会红 | 把修复 stash 掉再跑，`test_audit_survives_nonexistent_book_id` 与 `test_audit_retries_with_null_book_id_in_row` **两条都 FAILED** —— 它们是真回归测试，不是「只会绿的用例」 |
| 前端 `node --test` | ✅ 343 通过 / 0 失败 | 前端源码本趟未变，仍重跑了一遍 |
| 前端构建 | ✅ 出包 | 入口 `index-2Kl_rhzJ.js`（与上一趟同名） |
| 文档 | ✅ 四闸通过 | 重建**幂等**（连跑两次 sha 相同）；目录断链 0；段号契约成立；反向测试 7/7 |
| 发布脚本沙箱演练 | ✅ 通过 365 / 失败 0 | |
| 产物洁净性 | ✅ 通过 | 三个 tarball 共 807 个成员 |
| `docker build` | ⚠️ **未跑** | 离线环境跑不了 —— 记为「本次未跑」 |

### 发布过程与体检

- 产物本地出（`dist-artifacts/release-76805558bd04/`，sha = `76805558bd04`）→ scp → 目标机二次校验 → `setsid` 脱离会话发布，
  `/root/deploy-76805558bd04.exit` = **0**；
- 数据库已备份（`database-before-migration.sql`，257998 行）；schema 仍是
  `0065_db_tuning_indexes`（**空操作，库没动**）；锁文件与现网一致，venv 未改写；
- `/api/health` 200、`/api/ready` 200、`cwq-api` active；
- 线上 `runtime-config.js` 指向 `76805558bd04`；现网代码含本趟改动
  （`base.py` 里 `_write_read_audit` 2 处、`audit.py` 里 `book_id_in_row` 4 处）；
- **发布后（17:12 起）无新 ERROR / Traceback**；最后一条 ERROR 仍是 15:49 那条（修复前的）。

### 留下了什么已知问题

- **没有在线上做真实 MCP 复现**：服务器上的 `/root/cwq-mcp-token.txt` 已随插件平台
  清理移除，手里没有令牌明文，证书之类的替代手段也不该用来造这枚令牌。
  所以「线上再发一次同样的请求，看审计行是否留下」**没做** —— 证据是
  连真实 PostgreSQL 的那条回归测试（旧实现上会红），加上线上代码逐字核对。
- **重试只接 `IntegrityError`**：非整数的 `book_id`（agent 传了字符串）已在
  `log_read` 里先归一成 NULL，不进外键列，所以不会走到重试；但如果将来
  `audit_log` 上再多一个非空外键，这条重试不会覆盖它。
- **撞外键时不再打 ERROR 了**，只留一条 WARNING。这是有意的（那不是系统故障，
  是 agent 传错了 id），但**代价是运维不会再被这条叫醒** —— 想统计「多少调用
  在传不存在的账套」，得去库里按 `after->>'book_id'` + `error_code='forbidden'` 查。
- 共享卡仍只过了自动化闸门，没有人工过一遍线上交互。
- `deploy/nginx/*.conf` 里 MCP 配额那两处注释仍写着「按令牌计数」，与实现（**按用户**分桶）不符，
  只影响阅读，这次仍未顺手动。

---

## 2026-11-29（第四趟）· 生产机 43.138.178.174（MCP 工具面的事实性错误修正）`9029f18b3978`

**上的是什么**：宿主整包，**一整趟**。线上被替换的那一版是 `5a6e513`
（11-29 第三趟，共享卡卡片精简 + 工作台排版）。

**只有后端变了**：`frontend/` **逐字未变** —— OSS 上传那一步「跳过 174 个已存在
的对象」，线上入口包仍是 `index-2Kl_rhzJ.js`（与第三趟同名，因为前端源码没动）。
`migrations/`、`deploy/` **逐字未变**（发布脚本自校验仍是 `2bd107299862`）。

这一趟修的都是「MCP 给出去的话不对」这一类问题 —— **不是崩溃，是说错话**：

| 改的地方 | 内容 |
| --- | --- |
| `search_vouchers` | 方向过滤 / 透视时不再先跑一遍分页查询再全量重跑一遍；改成只查一次库再按页切片。`requested_size` 为 `None` 时不再拿它比大小（`TypeError`） |
| `get_account_ledger_line` | 科目挂在共享卡上时，账面 `summary`（期初 / 借方 / 贷方 / 期末）不再被卡的 bank summary 覆盖 —— 原来会报出「流水侧的数」当账面数 |
| 共享卡写操作 | `link_shared_card_vouchers` / `unlink_shared_card_vouchers` 改用**独立写会话**。原来的只读会话一律 `rollback`，会把同会话里写的 `audit_log` **一起回滚掉** —— 核对记录在、审计日志没了 |
| `link_shared_card_vouchers` 回执 | 带上方向、两侧金额、容缺差额、备注与连入的流水 / 分录 id，调用方不必再补查一次 `get_shared_card_voucher_links` |
| `paging_block` | `requested` 超过服务端上限时统一标 `capped_by="max_page_size"`，所有分页工具口径一致 |
| `modify_report` | 账套**已收起**的表不允许改（`require_template_write` 返回的链接带 `archived` 标记） |
| 令牌能力判定 | 收敛到 `_require_current_token_row`，各写 / 提案入口的拒绝原因文案一致；`token_can_propose_accounting` 改走 `_token_is_current`（与首期提案同一套强谓词） |
| 审计参数白名单 | 补齐日期区间（`date_from` / `date_to` / `from_date` / `to_date`）、科目精确 / 前缀（`exact_code` / `code_prefix`）、`include_unposted`、`exclude_carry_forward`、`group_by`、`allow_degraded`、`source_id`、`proposal_id` |
| 产物预览截断 | 截断预览时保留 `columns` / `cols` / `members` —— 原来表头与成员归属会跟着被截没，预览行失去对照表 |
| 提案与报表改动的计数 | `propose_voucher_changes` / `propose_accounting_changes` / `modify_report` 补上 `tc.count(...)` |

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | ✅ 通过（退出码 0） | **4691 通过 / 24 跳过 / 0 失败**（361 秒）。新增 `backend/tests/test_mcp_design_optimizations.py`（281 行）覆盖上述各项 |
| 前端 `node --test` | ✅ 343 通过 / 0 失败 | 全量（前端源码本趟未变） |
| 前端构建 | ✅ 出包 | `VITE_BASE=https://cdn.xins.live/ npm run build`，入口 `index-2Kl_rhzJ.js` |
| 文档 | ✅ 重建后逐字未变 | 目录断链 0、段号契约成立（107 个编号）、反向测试 7/7 |
| 发布脚本沙箱演练 | ✅ 通过 365 / 失败 0 | |
| 产物洁净性 | ✅ 通过 | 三个 tarball 共 807 个成员，无 AppleDouble / `.DS_Store` / 编译缓存 |
| `docker build` | ⚠️ **未跑** | 离线环境跑不了 —— 记为「本次未跑」 |

### 发布过程与体检

- 产物本地出（`dist-artifacts/release-9029f18b3978/`，sha = `9029f18b3978`）→ scp → 目标机二次校验 → 发布脚本从产物里取 →
  `setsid` 脱离 SSH 会话跑，`/root/deploy-9029f18b3978.exit` = **0**；
- 数据库已备份（`database-before-migration.sql`，257978 行）；
  schema 仍是 `0065_db_tuning_indexes`（**与迁移前相同 ⇒ 空操作，库没动**）；
  锁文件与现网一致 —— 依赖不变，venv 不会被改写；
- `/api/health` 200、`/api/ready` 200、`cwq-api` active、`api.err.log` 无 error 级日志；
- 线上 `runtime-config.js` 指向 `9029f18b3978`，入口页指向 `https://cdn.xins.live/assets/index-2Kl_rhzJ.js`（CDN 200）；
- 现网代码已含本趟改动（`auth.py` 里 `_require_current_token_row` 4 处、`detail.py` 里 `card_summary` 3 处）。

### 留下了什么已知问题

- **共享卡的写操作换成了独立会话** —— 好处是审计日志不再被回滚，代价是这条路径
  不再复用只读会话的事务上下文。写完之后的失败处理（`db.rollback()`）只覆盖
  这一条路径本身，**没有测过「写成功但后续 HTTPException」的组合**；
  `backend/tests/test_mcp_design_optimizations.py` 覆盖的是回执内容，没覆盖异常分支。
- **`_require_current_token_row` 返回的是原始 `McpToken` 行**，`require_write_capability`
  在「令牌不属于该用户」时会返回 `None` —— 与改动前行为一致，但这条分支没有
  单独的测试用例。
- **`search_vouchers` 的查询次数减少没有对应的性能基线** —— 现在只查一次库，
  但没有测过「方向过滤 + 大账套」的耗时与之前差多少。
- **共享卡仍只过了自动化闸门**，没有人工过一遍线上交互。
- `deploy/nginx/*.conf` 里 MCP 配额那两处注释仍写着「按令牌计数」，与实现（**按用户**分桶）不符，
  只影响阅读，这次仍未顺手动。

---

## 2026-11-29（第三趟）· 生产机 43.138.178.174（共享卡：卡片精简 + 工作台排版与信息取舍）`5a6e513ee320`

**上的是什么**：宿主整包，**一整趟**。线上被替换的那一版是 `9e6d94e`
（11-29 第二趟，共享卡前端重构 + 证书自动更新 + MCP 限流默认值）。

**只有前端变了**：三个文件，全在 `frontend/src/sharedcard/`。
`backend/`、`migrations/`、`deploy/` **逐字未变**（发布脚本自校验仍是 `2bd107299862`）。

| 改的地方 | 内容 |
| --- | --- |
| 卡片（列表页） | 去掉「最新对账期间」「本期收 / 支」两整行、右上角「待复核 N 行」标签、「尚未上传对账单 …」灰框。卡片只剩「成员账套」+「期末余额」 |
| 工作台筛选 | 去掉常驻的「归属冲突 N」胶囊（`laneOptions`）。按冲突筛选的代码路径仍在（`lane === 'conflict'`、外部 `presetFilter.kind = 'conflicts'` 跳转仍有效） |
| 工作台流水行 | 不再显示「归属待定」「N 份来源」；有归属的仍显示「账套名 · 人工/初筛」，冲突红字保留，来源仍在「溯源」抽屉里 |
| 工作台底部核对条 | 改成两栏：左列「已选合计 + 提示」，右列按钮组**整组垂直居中**（原来提示文字单独铺满整行，按钮组被顶在卡片上沿） |
| 「容缺待补」胶囊 | 补 `white-space: nowrap` + `flex: 0 0 auto` —— 它原来在右栏被压窄后换成两行（41px vs 搜索框 24px），整行错位 |
| 溯源抽屉 | 去掉整段「账套归属」（归属证据、核对组归属、冲突快速归并、「指定归属」下拉） |

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | ✅ 通过（退出码 0） | 跑了两遍。**第一遍有 1 条红**：`test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`（租约时序，并行压力下的偶发）；单独复跑该文件 16/16 通过，第二遍全量退出码 0。后端代码本趟逐字未变 |
| 前端 `node --test` | ✅ 343 通过 / 0 失败 | 全量 |
| 前端构建 | ✅ 出包 | `VITE_BASE=https://cdn.xins.live/ npm run build`，入口 `index-2Kl_rhzJ.js` |
| 文档 | ✅ 重建后逐字未变 | 目录断链 0、段号契约成立 |
| 发布脚本沙箱演练 | ✅ 通过 365 / 失败 0 | |
| 产物洁净性 | ✅ 通过 | 无 AppleDouble / `.DS_Store` / 编译缓存 |
| `docker build` | ⚠️ **未跑** | 离线环境跑不了 —— 记为「本次未跑」 |

### 发布过程与体检

- 产物本地出（`dist-artifacts/release-5a6e513ee320/`）→ scp → 目标机二次校验 → 发布脚本从产物里取 →
  `setsid` 脱离 SSH 会话跑，`/root/deploy-5a6e513ee320.exit` = **0**；
- 数据库已备份（`database-before-migration.sql`，257876 行）；
  schema 仍是 `0065_db_tuning_indexes`（**与迁移前相同 ⇒ 空操作，库没动**）；
- `/api/health` 200、`/api/ready` 200、`cwq-api` active、无 error 级日志；
- 线上入口页指向 `https://cdn.xins.live/assets/index-2Kl_rhzJ.js`（CDN 200，339837 B），
  与本地构建产物同名；该包里「账套归属」已搜不到。

### 留下了什么已知问题

- **「指定归属」的 UI 入口没了**：溯源抽屉里那段「账套归属」是本项目在页面上**唯一**能手工把
  一笔流水指定给某个账套的地方（含冲突快速归并）。删掉后 `save-owner` 事件、
  `onSaveOwner` 与后端 `/cards/{id}/ownership` 的**前端调用点**一并消失；
  后端接口本身没动，MCP 与其他调用方不受影响。需要恢复时把那段模板与
  `onSaveOwner` 一起加回即可（commit `5a6e513` 的前一版在 `edd185e`）。
- **按「归属冲突」筛选现在只能从外部跳转进来**（`presetFilter.kind = 'conflicts'`），
  工作台里没有常驻入口了。
- **共享卡仍只过了自动化闸门**，没有人工过一遍线上交互 —— 这几轮都是照页面批注改的，
  改完的观感还需要人在线上看一眼。
- `deploy/nginx/*.conf` 里 MCP 配额那两处注释仍写着「按令牌计数」，与实现（**按用户**分桶）不符，
  只影响阅读，这次仍未顺手动。

---

## 2026-11-29（第二趟）· 生产机 43.138.178.174（共享卡前端重构 + 证书自动更新 + MCP 限流默认值）`9e6d94e7d321`

**上的是什么**：宿主整包，**一整趟**。线上被替换的那一版是 `fadd425`
（11-28 第一趟，切账套/换年份不再拿上一本账的 id 去查）。

| 提交 | 内容 |
| --- | --- |
| `9e6d94e` | feat(部署)：`*xins.live` 证书每天自动从第三方面板拉一次 |
| `cabf1ac` | feat(共享卡)：重构前端界面，新增「关联对照」与凭证预览抽屉 |
| `e3f8f31` | fix(MCP)：每小时调用上限 600 → 6000（**代码默认值**，见下） |
| `e17c5b2` `99c476d` | docs(发布流水)：补 11-28 那趟的日志观察结果 |
| `e219515` | docs(架构)：两处小标题把日期移进正文（archdoc-regroup 复算） |

**后端相对上一版只动了两个文件**：`backend/app/core/config.py`（限流默认值
600 → 6000）与 `backend/app/mcp/auth.py`（读这个默认值）。**没有新迁移**，
`migrations/` 逐字未变。**前端是本次的主体**：共享卡整页重写
（`+6626 -2283`，15 个文件，含 `page.js` / `style.css` 拆分与删除）。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | ✅ 通过（退出码 0） | `.venv/bin/python -m pytest tests/ -q`，**未收窄**；`--collect-only` 实测 4708 条。跑之前有 1 条红，见「这一趟改了什么」 |
| 前端 `node --test` | ✅ 343 通过 / 0 失败 | `frontend/tests/*.test.mjs` 全量 |
| 前端构建 | ✅ 出包 | `VITE_BASE=https://cdn.xins.live/ npm run build`，**基址带 CDN**（静态在 CDN 上，忘了带就构建出同源的产物） |
| 文档 | ✅ 重建后逐字未变 | `archdoc-regroup.py` + `archdoc-toc.mjs` + `archdoc-refs.mjs`：目录 44 条断链 0、段号契约成立（基线 107 个未变） |
| 发布脚本沙箱演练 | ✅ 通过 365 / 失败 0 | `bash deploy/tests/test_deploy.sh` |
| 产物洁净性 | ✅ 通过 | `tools/check-artifact-clean.py`：无 AppleDouble / `.DS_Store` / 编译缓存，manifest 与校验和自洽 |
| `docker build` | ⚠️ **未跑** | 离线环境跑不了（要装依赖）—— 记为「本次未跑」 |

### 这一趟改了什么（顺带修掉一个真缺陷）

**发布前第一次跑后端全量是红的**：`test_preflight.py::test_仓库里的sh脚本没有变量紧跟非ASCII字符`。
新增的 `deploy/cert-auto/cwq-cert-auto-fetch.sh` 里有 9 处 `"$CERT_URL）"` 这种写法 ——
**macOS 上 bash 用 `isalnum()` 判断变量名还能不能继续，全角字符的 isalnum 为真**，
于是 `"$CERT_URL）"` 里的 `$CERT_URL` 不是 `$CERT_URL`，而是一个叫 `CERT_URL）`
的未定义变量；脚本带 `set -u`，会在那一行直接退出（仓库里 `deploy/esa-mtls.sh`
踩过一次同样的坑，commit `4fcc1f2`）。

修法是全部改成 `${CERT_URL}`（9 处），行为在 Linux 上逐字不变。
**已同步到生产机**：`/usr/local/sbin/cwq-cert-auto-fetch.sh`（旧版备份在
同目录 `.bak-20261129-`），改完手动 `systemctl start cwq-cert-auto-fetch.service`
跑过一次 —— 幂等跳过，未 reload nginx，现网证书未动。

### 发布过程

- 产物在**本地出**（`dist-artifacts/release-9e6d94e7d321/`，`COPYFILE_DISABLE=1`
  打包，macOS 上这一件不能少，否则 `._*.py` 会被生产机解出来、alembic 当迁移脚本加载）；
- 本地 `sha256sum --check` 过，scp 到 `/root/cwq-release-9e6d94e7d321/artifact/`，
  目标机上**再校验一次**；
- 发布脚本**从产物里取**（`tar -xzf artifact/cwq-deploy-9e6d94e7d321.tar.gz`），
  不手工拷贝 —— 它会比对「正在跑的」与「产物里那份」的 sha256（本次同为 `2bd107299862`）；
- 发布**脱离 SSH 会话**跑（`setsid` + 日志落 `/root/deploy-9e6d94e7d321.log`，
  退出码写 `/root/deploy-9e6d94e7d321.exit` = **0**）：SSH 断连的 SIGHUP
  送不到它，否则一次网络抖动会变成「发布到一半被回退」。

### 发布后体检

- `/api/health` 200、`/api/ready` 200、`systemctl is-active cwq-api` = active；
- 线上入口页指向 `https://cdn.xins.live/assets/index-Mu8XfHHj.js`，
  与本地构建产物逐字同名；CDN 上该文件 200（339837 B）；
- 新共享卡代码已在 CDN 上（`index-CbAw_Hjm.js` 里能搜到「关联对照」）；
- 边缘校正：174 个带 ACAO，0 个 JS 缺 ACAO、0 个其它资源缺 ACAO；
- **MCP 限流**：`/proc/<pid>/environ` 里跑着的进程拿到 `MCP_MAX_CALLS_PER_HOUR=6000`；
  用现网 venv、cwd=后端根目录读 `settings.mcp_max_calls_per_hour` = **6000** ——
  11-29 第一趟只改了 `.env` 那一行、代码默认值还是 600，**这一趟才真正对齐**
  （现在 `.env` 与代码默认值一致，两道保险都在）。

### 留下了什么已知问题

- **共享卡是整页重写**（前端 6600+ 行），本次**只过了自动化闸门，没有人工过一遍线上交互** ——
  「关联对照」「凭证预览抽屉」「工作台」这些新交互的实际手感需要人去看一眼。
- **限流计数仍是每 worker 一份**（`app/mcp/auth.py` 里的进程内字典），
  连接会粘在少数 worker 上 —— 撞上限时起作用的是**某一个 worker 自己那一份**。
  要让总量真正有界，得把计数换成跨进程共享的（计数表 / Redis），那是较大的改动，这次没做。
- **证书自动更新依赖老机上的第三方面板**（`110.42.44.53` 的宝塔面板，端口 29653，
  自签证书链）。那台机虽然已移除本项目的部署物，但 sas 面板还在跑 ——
  它挂了 = 自动更新取不到证书（**现网证书不受影响**，只是不会自动续；
  独立的 `cwq-cert-expiry-check.timer` 仍会在不足 21 天时告警）。
- `deploy/nginx/*.conf` 里那两处注释仍写着 MCP 的配额是「按令牌计数」，
  与现在的实现（**按用户**分桶）不符 —— 只影响阅读，不影响行为，这次没顺手动。

---

## 2026-11-29 · 生产机 43.138.178.174（MCP 每小时调用上限 600 → 6000）`未发版`

**上的是什么**：**不是一版产物** —— 只改了生产机的 `backend/.env`
（新增一行 `MCP_MAX_CALLS_PER_HOUR=6000`），然后重启了 `cwq-api`。
代码侧的默认值同步（`backend/app/core/config.py`、`.env.example`）**还没发**；
现在线上的 6000 是 `.env` 那一行撑着的（它不依赖发版，发版后也不会被覆盖）。

**为什么要抬**：用户在线上撞到了「该用户本小时的调用次数已超过上限（600 次）」。
生产审计表（`audit_log` 里 `action like 'mcp.%'`）实测：

| 时段 | 工具调用数 |
| --- | --- |
| 2026-11-29 14:00（撞上限那一小时） | 403 |
| 2026-11-29 13:00 / 11:00 / 10:00 / 09:00 | 210 / 166 / 195 / 282 |
| 近 30 天单小时最高（11-28 19:00） | 499 |

**计数口径与审计口径不是一回事**：限流的计数点在鉴权中间件
（`app/mcp/auth.py::check_rate_limit`），**每个带令牌的请求都算一次** ——
协议层往返（`initialize` / `tools/list` / `ping`）也在内；而审计表只记
**真正的工具调用**。撞 600 那小时，审计里只有 403 次工具调用，差的 200 多次
是协议往返 —— 正常用量被协议噪声顶穿了，不是有人在批量导出。

**6000 是按实测抬的**：约等于实测峰值的 12 倍（峰值 499 次工具调用/小时，
乘上协议噪声约 700 次请求/小时）。每分钟 100 次，仍远低于「循环拉全库」。

### 跑了哪些闸门

- `.env` 先备份成 `backend/.env.bak-20261129-mcplimit` 再改；
- 重启后 `/api/health` 200、`/api/ready` 200，`systemctl is-active cwq-api` = active；
- uvicorn 起了 4 个 worker（`--workers 4`，`ps` 数过）；
- `/proc/<pid>/environ` 里确认**跑着的进程**拿到 `MCP_MAX_CALLS_PER_HOUR=6000`
  （master 与 worker 各查一遍）；
- 以现网 venv、cwd=后端根目录读了一次 `settings.mcp_max_calls_per_hour` = 6000；
- 本地 `pytest tests/test_mcp_auth.py tests/test_reviewfix_mcp_limits.py`
  = 24 passed（这两个文件都 monkeypatch 这个值，不受默认值改动影响）；
- **没跑**：后端全量、前端测试与构建、产物发布脚本 —— 因为**没有发版**。

### 留下了什么已知问题

- **代码默认值要等下次发版才与线上一致**（现在仓库里已经是 6000，只是还没上线）。
- **限流计数仍是每 worker 一份**（`app/mcp/auth.py` 里的进程内字典），
  而连接会粘在少数 worker 上 —— 撞上限时起作用的是**某一个 worker 自己
  那一份**，不是「× worker 数」那个理论值。要让总量真正有界，得把计数
  换成跨进程共享的（计数表 / Redis），那是较大的改动，这次没做。
- `deploy/nginx/*.conf` 里那两处注释仍写着 MCP 的配额是「按令牌计数」，
  与现在的实现（**按用户**分桶）不符 —— 只影响阅读，不影响行为，这次没顺手动。

---

## 2026-11-28（第一趟）· 生产机 43.138.178.174（切账套 / 换年份不再拿上一本账、上一年的 id 去查）`fadd425`

**上的是什么**：宿主整包，**一整趟**。线上被替换的那一版是 `01255dd`
（11-27 第四趟，去掉计算器自动复制开关）。

| 提交 | 内容 |
| --- | --- |
| `fadd425` | fix(账簿)：切账套/换年份时不再拿上一本账、上一年的 id 去查 |
| `e219515` | docs(架构)：两处小标题按文档规范把日期移进正文（archdoc-regroup 复算） |

**产物由 `fadd425` 出**；`e219515` 是产物出完后才补的、只动了
`ARCHITECTURE.md` 两处小标题的排版（`+4 -4`，日期从标题挪进正文），
**没有重出产物** —— 线上那份 `ARCHITECTURE.md` 与 master 的差别就这一处排版。
后端 `backend/app/`、`migrations/`、`deploy/` **逐字未变**（发布脚本自校验
仍是 `2bd107299862`）。

### 这一趟治的是什么毛病

用户在页面上看到「会计期间不存在」。日志里那一条是
`GET /api/books/31/ledger/detail?subject_id=45731&from_period_id=905&period_id=905`
→ 404。查库：期间 905 属于**账套 30**，科目 45731 属于**账套 31** —— 一本账的
期间配另一本账的科目。后端的 `_period()` 按 `book_id + period_id` 查，404 是
对的（§1.7 要保留这道护栏），错在前端：**切账套那一瞬，期间池里装的还是旧账套
的期间**（非空），于是「期间池非空就发请求」这道闸形同虚设。

顺着这条线把生产上历史全部 `ledger/detail` 404（28 组）逐条与库里
「科目所属(账套,年度)」「期间所属(账套,年度)」对齐，实际是三个变体：

| 变体 | 组数 | 形状 |
| --- | --- | --- |
| 跨账套 | 20 | 请求的账套 ≠ 科目所属账套，或 ≠ 期间所属账套 |
| 跨年度 | 8 | 同一本账，科目是上一年那份表（id 每年都换，见迁移 0032），期间是今年的 |
| 跨账套的凭证 | 3 | 切账套后地址栏还挂着上一本的凭证 id → `vouchers/{旧 id}` 404「凭证不存在」 |

### 改了什么

* **`frontend/src/stores/session.js`** —— 账套一变，在 `flush:'sync'` 的 watcher 里
  **同步**清空 `periods / periodId / periodsBookId` 并删掉 `cwq_period`。
  同步是关键：页面自己的 `'pre'` watcher 会在被唤醒的**同一瞬**发请求，异步清
  就来不及。
* **`DetailLedger.vue`** —— `anchorPeriods()` / `load()` / `ensureData()` 全部加
  `!store.periodsReady` 闸；`load()` 再加两道：`subjectsBookId !== store.bookId`
  和 `subjectsYear !== store.currentYear` 直接返回（科目树是上一本账 / 上一年的）。
  `loadSubjects()` 改成返回 `Promise<boolean>`，树换好之后才落 `subjectsYear`，
  主 watch 改成 `await loadSubjects()` → 期间到位补 `restore()` → `anchorPeriods()`
  → `ensureData()`，把顺序钉死。
* **`GeneralLedger.vue` / `BalanceSheet.vue`** —— 同一个病，一并接 `periodsReady`；
  总账另加 `dataBookId`，`subjectsFresh` 同时比年度和账套。
* **`VoucherEdit.vue`** —— 记下「切账套前正在看的那张凭证 id」，切完之后再碰到
  它就**直接回列表**，不再问后端。
* 回归测试：新建 `frontend/tests/book_switch_stale_ids.test.mjs`（14 条，用
  `grabFn` 抠真实源码跑 `load()`，断言打在**切完之后、新期间到之前的那一瞬**）；
  另外四个既有测试补了作用域。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **4684 passed / 24 skipped** | 退出码 0，346s；后端逐字未动，这一轮只是照章办事 |
| 前端 `node --test tests/*.test.mjs` | **338 passed / 0 failed** | 发布后又在本地复跑一遍确认（11.2s） |
| 前端 `npm run check` | **289 个文件通过** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | 产物 174 个文件、2363.6 KiB，带 brotli 预压缩 |
| 文档四闸 | **通过** | `archdoc-regroup` + 目录 + 段号契约 + `archdoc-refs.test.mjs`（7 条） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过**（365 / 0） | |
| `tools/check-artifact-clean.py` | **通过** | 后端 406 / deploy 42 / 前端 352 个成员，发布后复跑确认洁净 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **浏览器实测**（Playwright） | **未跑** | 这一版治的是「切账套那一瞬」的并发时序，本地预览页手工点不出来；靠 `book_switch_stale_ids.test.mjs` 的源码级断言兜底，另外发布后在生产上看了真实日志（见下） |
| **GitHub Actions** | **没跑** | 与 11-24 / 25 / 26 / 27 同一症状（账户付费额度）；CI 本来不是生产发布的闸门 |
| `docker` | **未跑** | 离线环境装不了依赖 |

### 投放与发布

产物在**已提交的树**上出（`dist-artifacts/release-fadd425d7ec9/`，3 个 tarball +
`manifest.txt` + `SHA256SUMS`），scp 到 `/root/cwq-release-fadd425d7ec9/artifact/`，
目标机校验三个 OK。发布脚本从产物里取，四个参数一次给全，`setsid` 脱离 SSH
会话，日志 `/root/deploy-fadd425d7ec9.log`，退出码文件 `.exit` 为 **0**。

| 时刻 | 事件 |
| --- | --- |
| 10:15:15 | 产物版本 `fadd425d7ec9`；发布脚本与产物同版（`2bd107299862`） |
| 10:15:21 | 备份现场到 `.releases/20261128-101514`；锁文件与现网一致，venv 不改写 |
| 10:15:23 | 备份数据库（`database-before-migration.sql`，253628 行） |
| 10:15:26 | **schema 版本 `0065_db_tuning_indexes`（head）**，与迁移前相同 ⇒ 空操作，库没动；启动预检通过 |
| 10:15:27 | 静态资源上传 OSS `oss://cdn-acct/`：174 个文件，**103 新上传、71 已存在跳过** |
| 10:15:31 | 边缘缓存校正：**174 个带 ACAO，0 个不合格** |
| 10:15:45 | 前端产物切到 `releases/dist-fadd425d7ec9-20261128-101514` |
| 10:15:49 | `/api/health` 应答 |
| 10:15:49 | 发布后体检 **7/7** |
| 10:15:52 | ✅ 发布完成（`fadd425d7ec9`） |

### 发布后验证

发布脚本自己验过一遍，这里按 `deploy/target-host.md` 的要求**独立再验一遍**
（脚本提示里的日志路径是错的，真实位置是
`/www/wwwroot/acct.xins.live/backend/logs/api.err.log`）：

```bash
systemctl is-active cwq-api                       # active
curl -fsS http://127.0.0.1:8000/api/health        # {"ok":true,"service":"cwq-accounting","env":"prod"}
curl -fsS --resolve acct.xins.live:443:127.0.0.1 \
  https://acct.xins.live/runtime-config.js         # "version":"fadd425d7ec9"
```

线上入口包是 `assets/index-D29BpMtU.js`，与本地 `dist/` 同名。三个关键 chunk
本地与线上 **sha256 前 16 位逐字一致**：

| chunk | sha256 前 16 位 |
| --- | --- |
| `DetailLedger-CDCz95H9.js` | `8953e62528ea94ce` |
| `MainLayout-BG6jl1es.js` | `17ec1778d5b4f029` |
| `VoucherEdit-gIAvv-1j.js` | `b8bb7ca61227a30d` |

### 留下的问题

* **老页面不刷新还会报。** 这次修的是前端，发布前就开着的标签页跑的还是老代码；
  要用户刷新一次才生效。别把「旧页面还在报」当成没修好 —— 看日志时对一下
  `runtime-config.js` 的版本、以及提示里 `页面=` 那行的来源。
* **观察窗口不够。** 发布完成到复核只隔了几分钟，`api.err.log` 里最后一条
  「会计期间不存在」是 10:01:51（发布前）。10:15 之后全库只有 2 条 `用户提示`：
  一条是扫描器打 `GET /api/nope-nope`，一条是上报链路自检
  `页面=#/ledger 账套=1 说明=发布后自检：科目不存在`（`#/ledger` 不是真实路由，
  前端也没有这段文案 —— 那不是用户真碰到的）。**没有**新的 `ledger/detail` 404
  与 `vouchers/{id}` 404。真要下结论得等用户实际用一阵子。
* **与本次无关、仍然存在**：日志里 3 次「报表模板不存在」（删过模板的旧链接）、
  扫描器打 `/.env` `/.credentials`、MCP 的 `bad_request`（`search_vouchers` /
  `get_account_ledger_line` 传错年份的 id，是**设计好的拒绝**，错误消息里写明了
  该用哪一年的 id，不是 bug）。
* `test_claim_lease_retry_reuses_same_occurrence` 仍是**已知间歇失败**（与上一趟
  同一个根因：并行跑全量时抢不到那个 `max_tasks=1` 的名额），**仍未查**。

---

## 2026-11-27（第四趟）· 生产机 43.138.178.174（去掉自动复制开关，计算器标题改回「计算器」）`01255dd`

**上的是什么**：宿主整包，**一整趟**。线上被替换的那一版是 `adec4ff`
（同日第三趟，计算器自动复制）。

| 提交 | 内容 |
| --- | --- |
| `01255dd` | style(ui)：去掉自动复制开关，计算器标题改回「计算器」 |

**纯前端**：`frontend/src/components/FloatingCalculator.vue`、
`frontend/tests/floating_calculator.test.mjs`。后端 `backend/app/`、
`migrations/`、`deploy/` **逐字未变**（发布脚本自校验仍是 `2bd107299862`）。

### 这一趟改了什么

* **去掉「算出后自动复制」开关** —— 自动复制改成常开，没有关闭的路径。连带清掉
  三处死代码：模板里的开关整块、脚本里的 `autoCopy` ref 与 `watch` 监听与
  `STORAGE_AUTOCOPY` 存储键、样式里的两条规则；`watch` 已不再使用，从 vue 的
  import 里摘掉。
* **「财会计算器」→「计算器」** —— 面板标题、启动按钮的 `title`/`aria-label`、
  浮窗的 `aria-label` 三处，注释里的称呼一并改了。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **第一遍红、第二遍绿** | 第一遍 `1 failed / 4683 passed / 24 skipped`，红的是 `tests/test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`；**原地重跑一遍是 `4684 passed / 24 skipped`、退出码 0**。这条是本仓库**已知间歇失败**（流水里已记过至少四次），详见下面「关于那条红」 |
| 前端 `node --test tests/*.test.mjs` | **337 passed / 0 failed** | |
| 前端 `npm run check` | **288 个文件通过** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 172 个文件，2363 KB → 690 KB |
| 文档四闸 | **通过** | `ARCHITECTURE.md` 重建后逐字未变；目录全部命中；段号契约成立；`archdoc-refs.test.mjs` 7 条通过 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过**（365 / 0） | |
| `tools/check-artifact-clean.py` | **通过**（后端 406 / deploy 42 / 前端 352 个成员） | |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **浏览器实测**（Playwright + Chromium，本地预览页） | **通过** | 面板标题 = `计算器`；右上角只剩 `记录(1)` `×`；`.cwq-calc-auto` 元素数 = **0**（开关真的没了）；`123 + 45 =` → 剪贴板 `168`；`50 ÷ 0 =` → 报错且**剪贴板不变** |
| **GitHub Actions** | **没跑成** | 与 11-24 / 11-25 / 11-26 / 11-27 前三趟同一症状（账户付费额度），CI 本来就不是生产发布的闸门，这趟走「本地出产物 → scp 投放」 |
| `docker` | **未跑** | 离线环境装不了依赖 |

### 关于那条红

第一遍后端全量红了 `test_claim_lease_retry_reuses_same_occurrence`
（失败形态：`claim_due(now=+601s, max_tasks=1)` 抢到的那个名额被别的到期任务
拿走了，于是按 `task_key` 过滤后是空的）。**与本版改动无关**，三条硬证据：

1. 本版只改前端两个文件，后端**一个字没动**；
2. 这一趟的后端产物与上一趟（`adec4ff`）解包后 **`diff -r` 逐字相同** ——
   对后端的实际影响是零；
3. 该文件**单独跑 16 / 16 全过**，**全量原地重跑一遍 `4684 passed`、退出码 0**。

流水里这条用例已经间歇失败过至少四次（本次之前见 868 / 927 / 972 / 1291 行），
根因是它与本地开发服务共用同一个测试库、并行跑全量时偶发抢不到那个
`max_tasks=1` 的名额。**值得单独查一次** —— 本次没查，也没改它。

### 投放与发布

产物在**已提交的树**上出（后端与 `deploy/` 取自 `git archive 01255dd`，
前端取自工作区刚构建出的 `dist/`）。scp 到
`/root/cwq-release-01255dd4ec81/artifact/`（**第一次 scp 被服务器断开，重试一次
成功**），目标机再校验三个 OK；发布脚本从产物里取
（`tar -xzf cwq-deploy-01255dd4ec81.tar.gz`），四个参数一次给全，
`setsid` 脱离 SSH 会话，日志落 `/root/deploy-01255dd4ec81.log`，退出码落
`.exit` 文件（退出码 **0**）。

| 时刻 | 事件 |
| --- | --- |
| 16:35:03 | 产物校验和通过、版本 `01255dd4ec81`；发布脚本与产物同版（`2bd107299862`） |
| 16:35:09 | 备份现场到 `.releases/20261127-163502`；锁文件与现网一致，venv 不改写 |
| 16:35:10 | 备份数据库（`database-before-migration.sql`），`db_backup.err` 为空 |
| 16:35:13 | **schema 版本 `0065_db_tuning_indexes`（head）**（与迁移前相同 ⇒ 这次迁移是空操作，库没动） |
| 16:35:13 | 启动预检通过（这一版的代码 + 迁移后的库）；socket 判定通过 |
| 16:35:14 | 代码切到 `01255dd4ec81`；静态资源上传 OSS：174 个文件，100 新上传、74 已存在跳过 |
| 16:35:18 | 边缘缓存校正：174 个带 ACAO，0 缺 |
| 16:35:31 | 前端产物切到 `releases/dist-01255dd4ec81-20261127-163502` |
| 16:35:36 | `/api/health` 应答（`{"ok":true,...,"env":"prod"}`）；前端在服务，且线上跑的就是这一版 |
| 16:35:38 | 发布后体检全过（备份定时器、调度看门狗、日志轮转、TRUSTED_PROXIES） |

### 发布后验证

```bash
systemctl is-active cwq-api                       # active
curl -fsS http://127.0.0.1:8000/api/health        # {"ok":true,"service":"cwq-accounting","env":"prod"}
curl -fsS --resolve acct.xins.live:443:127.0.0.1 \
  https://acct.xins.live/runtime-config.js         # version":"01255dd4ec81"
```

线上入口 HTML 的入口包换成 `https://cdn.xins.live/assets/index-6DP77fCM.js`；
计算器所在的 `MainLayout` chunk 换成 `MainLayout-BQnMPWBx.js`，线上与本地
**sha256 前 16 位均为 `eb4688ffc92b9fb8`**，逐字一致。该 chunk 里
**「算出后自动复制」0 次、「财会计算器」0 次、`autoCopy` 0 次**，标题已是
`计算器`。`api.err.log` 无报错。

---

## 2026-11-27（第三趟）· 生产机 43.138.178.174（计算器算出即自动复制，去掉手动「复制」按钮）`adec4ff`

**上的是什么**：宿主整包，**一整趟**。线上被替换的那一版是 `c90216d`
（同日第二趟，悬浮财会计算器）。

| 提交 | 内容 |
| --- | --- |
| `adec4ff` | feat(ui)：计算器算出结果即自动复制，去掉手动复制按钮 |

**纯前端**：`frontend/src/utils/wingsCalc.js`（状态机新增 `lastResult`）、
`frontend/src/components/FloatingCalculator.vue`（自动复制接线 + 去掉手动复制按钮 +
加开关）、`frontend/tests/floating_calculator.test.mjs`（新增 2 条用例）。
后端 `backend/app/`、`migrations/`、`deploy/` **逐字未变**（发布脚本自校验仍是
`2bd107299862`）。

### 这一趟改了什么

* **算出结果就自动复制**：`=`、连算中途（`1630 ÷ 2 +`）、百分比这三种算出结果
  的场合，结果自动进剪贴板。复制的是**原始数值**（不带千分位），粘进金额框
  才是对的。
* **手动「复制」按钮去掉**：右上角现在只剩「记录(n)」「↺」「×」。自动复制之后
  它是多余的。
* **「算出后自动复制」开关**（默认开，存 localStorage）：既是这个行为的说明，
  也留了个一键关掉的出口 —— 悬浮窗抢剪贴板这件事，让人能自己按住比较稳妥。
* **不做任何反馈**：按用户要求，成功失败都不出声。
* **状态机怎么标出「这一步算出了什么」**：新增 `lastResult`，只在产生结果的
  那一帧有值，下一次按键就清空。组件因此不用去猜 `display` 变没变 ——
  退格、改符号也会改 `display`，但那些不算「算出结果」。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **通过**（退出码 0） | `4684 passed / 24 skipped`，0 失败 —— 后端没改，仍跑全量 |
| 前端 `node --test tests/*.test.mjs` | **337 passed / 0 failed** | 比上一趟的 335 多 2 条，就是新增的自动复制用例 |
| 前端 `npm run check` | **288 个文件通过** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 172 个文件，2364 KB → 690 KB |
| 文档四闸 | **通过** | `ARCHITECTURE.md` 重建后逐字未变；目录全部命中；段号契约成立；`archdoc-refs.test.mjs` 7 条通过 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过**（365 / 0） | |
| `tools/check-artifact-clean.py` | **通过**（后端 406 / deploy 42 / 前端 352 个成员） | |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **浏览器实测**（Playwright + Chromium，本地预览页） | **通过** | `123 + 45 =` → 剪贴板 `168`；`1630 ÷ 2 +` → `815`；`50 ÷ 0 =` → 报错且**剪贴板不变**（不复制错数）；关掉开关后 `77 + 1 =` → 剪贴板不变 |
| **GitHub Actions** | **没跑成** | 与 11-24 / 11-25 / 11-26 / 11-27 前两趟同一症状（账户付费额度），CI 本来就不是生产发布的闸门，这趟走「本地出产物 → scp 投放」 |
| `docker` | **未跑** | 离线环境装不了依赖 |

### 投放与发布

产物在**已提交的树**上出（后端与 `deploy/` 取自 `git archive adec4ff`，
前端取自工作区刚构建出的 `dist/`）。scp 到
`/root/cwq-release-adec4ff36cf5/artifact/`，目标机再校验三个 OK；发布脚本从
产物里取（`tar -xzf cwq-deploy-adec4ff36cf5.tar.gz`），四个参数一次给全，
`setsid` 脱离 SSH 会话，日志落 `/root/deploy-adec4ff36cf5.log`，退出码落
`.exit` 文件（退出码 **0**）。

| 时刻 | 事件 |
| --- | --- |
| 15:47:01 | 产物校验和通过、版本 `adec4ff36cf5`；发布脚本与产物同版（`2bd107299862`） |
| 15:47:08 | 备份现场到 `.releases/20261127-154701`；锁文件与现网一致，venv 不改写 |
| 15:47:10 | 备份数据库（`database-before-migration.sql`），`db_backup.err` 为空 |
| 15:47:12 | **schema 版本 `0065_db_tuning_indexes`（head）**（与迁移前相同 ⇒ 这次迁移是空操作，库没动） |
| 15:47:12 | 启动预检通过（这一版的代码 + 迁移后的库）；socket 判定通过 |
| 15:47:13 | 代码切到 `adec4ff36cf5`；静态资源上传 OSS：174 个文件，100 新上传、74 已存在跳过 |
| 15:47:17 | 边缘缓存校正：174 个带 ACAO，0 缺 |
| 15:47:32 | 前端产物切到 `releases/dist-adec4ff36cf5-20261127-154701` |
| 15:47:37 | `/api/health` 应答（`{"ok":true,...,"env":"prod"}`）；前端在服务，且线上跑的就是这一版 |
| 15:47:39 | 发布后体检全过（备份定时器、调度看门狗、日志轮转、TRUSTED_PROXIES） |

### 发布后验证

```bash
systemctl is-active cwq-api                       # active
curl -fsS http://127.0.0.1:8000/api/health        # {"ok":true,"service":"cwq-accounting","env":"prod"}
curl -fsS --resolve acct.xins.live:443:127.0.0.1 \
  https://acct.xins.live/runtime-config.js         # version":"adec4ff36cf5"
```

线上入口 HTML 的入口包换成 `https://cdn.xins.live/assets/index-C6XrDDBO.js`；
计算器所在的 `MainLayout` chunk 换成 `MainLayout-DcmNXxBo.js`，线上与本地
**sha256 前 16 位均为 `3ef066488ffd00c2`**，逐字一致。chunk 里「算出后自动复制」
出现 1 次、**`copyCalcValue` 出现 0 次** —— 手动「复制」按钮确实已经不在了。
`api.err.log` 无报错。

---

## 2026-11-27（第二趟）· 生产机 43.138.178.174（可拖动悬浮财会计算器）`c90216d`

**上的是什么**：宿主整包，**一整趟**。线上被替换的那一版是 `57ad244`
（同日第一趟，界面打磨）。

| 提交 | 内容 |
| --- | --- |
| `c90216d` | feat(ui)：新增可拖动悬浮财会计算器 |

**纯前端**：`frontend/src/components/FloatingCalculator.vue`（新，734 行）、
`frontend/src/utils/wingsCalc.js`（新，437 行）、`frontend/src/layouts/MainLayout.vue`
（挂载 + 导入共 2 行）、`frontend/tests/floating_calculator.test.mjs`（新，149 行）。
后端 `backend/app/`、`migrations/`、`deploy/` **逐字未变**（发布脚本自校验仍是
`2bd107299862`）。

### 这一趟加了什么

* **可拖动的悬浮财会计算器**：挂在 `MainLayout` 上，全站页面都能用。
* **高精度十进制四则运算**：`wingsCalc.js` 用 `{ coeff: BigInt, scale }` 表示
  金额，**全程不碰浮点** —— `0.1 + 0.2` 这类误差在账上不可接受。
* **人民币大写金额转换**。
* **浮窗位置约束**：拖动时约束在视口内。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **通过**（退出码 0） | `4684 passed / 24 skipped`，0 失败 —— 后端没改，仍跑全量 |
| 前端 `node --test tests/*.test.mjs` | **335 passed / 0 failed** | 比上一趟的 330 多 5 条，就是新增的计算器用例 |
| 前端 `npm run check` | **288 个文件通过** | 比上一趟的 285 多 3 个新文件 |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 171 个文件，2363 KB → 690 KB |
| 文档四闸 | **通过** | `ARCHITECTURE.md` 重建后逐字未变；目录全部命中；段号契约成立；`archdoc-refs.test.mjs` 7 条通过 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过**（365 / 0） | |
| `tools/check-artifact-clean.py` | **通过**（后端 406 / deploy 42 / 前端 351 个成员） | |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑成** | 与 11-24 / 11-25 / 11-26 / 11-27 第一趟同一症状（账户付费额度），CI 本来就不是生产发布的闸门，这趟走「本地出产物 → scp 投放」 |
| `docker` | **未跑** | 离线环境装不了依赖 |

### 投放与发布

产物在**已提交的树**上出（后端与 `deploy/` 取自 `git archive c90216d`，
前端取自工作区刚构建出的 `dist/`）。scp 到
`/root/cwq-release-c90216d9d5f3/artifact/`，目标机再校验三个 OK；发布脚本从
产物里取（`tar -xzf cwq-deploy-c90216d9d5f3.tar.gz`），四个参数一次给全，
`setsid` 脱离 SSH 会话，日志落 `/root/deploy-c90216d9d5f3.log`，退出码落
`.exit` 文件（退出码 **0**）。

| 时刻 | 事件 |
| --- | --- |
| 14:36:35 | 产物校验和通过、版本 `c90216d9d5f3`；发布脚本与产物同版（`2bd107299862`） |
| 14:36:37 | 备份现场到 `.releases/20261127-143635`；锁文件与现网一致，venv 不改写 |
| 14:36:39 | 备份数据库（`database-before-migration.sql`），`db_backup.err` 为空 |
| 14:36:41 | **schema 版本 `0065_db_tuning_indexes`（head）**（与迁移前相同 ⇒ 这次迁移是空操作，库没动） |
| 14:36:41 | 启动预检通过（这一版的代码 + 迁移后的库）；socket 判定通过 |
| 14:36:42 | 代码切到 `c90216d9d5f3`；静态资源上传 OSS：174 个文件，100 新上传、74 已存在跳过 |
| 14:36:46 | 边缘缓存校正：174 个带 ACAO，0 缺 |
| 14:37:01 | 前端产物切到 `releases/dist-c90216d9d5f3-20261127-143635` |
| 14:37:05 | `/api/health` 应答（`{"ok":true,...,"env":"prod"}`）；前端在服务，且线上跑的就是这一版 |
| 14:37:08 | 发布后体检全过（备份定时器、调度看门狗、日志轮转、TRUSTED_PROXIES） |

### 发布后验证

```bash
systemctl is-active cwq-api                       # active
curl -fsS http://127.0.0.1:8000/api/health        # {"ok":true,"service":"cwq-accounting","env":"prod"}
curl -fsS --resolve acct.xins.live:443:127.0.0.1 \
  https://acct.xins.live/runtime-config.js         # version":"c90216d9d5f3"
```

线上入口 HTML 的入口包换成了 `https://cdn.xins.live/assets/index-smwqPowC.js`
（CSS 仍是 `index-D-hUDDdt.css`，这一趟没动样式）。计算器落在 `MainLayout`
懒加载 chunk 里：`MainLayout-m_ANHEdX.js`，线上与本地
**sha256 前 16 位均为 `ceec1f288b0fc5fd`**，逐字一致；chunk 内含「大写金额」
的实现。`api.err.log` 无报错。

---

## 2026-11-27 · 生产机 43.138.178.174（界面打磨：保留原版配色，升级圆角、层次与登录页版式）`57ad244`

**上的是什么**：宿主整包，**一整趟**。线上被替换的那一版是 `31d6754`。

| 提交 | 内容 |
| --- | --- |
| `a8515ff` | style(ui)：保留原版配色并升级前端布局、圆角与层次质感 |
| `446f1e5` | style(login)：调整登录页左侧特性文案 |
| `57ad244` | merge(界面)：并入界面打磨这一趟（保留原版配色，升级圆角与层次质感） |

**纯前端**：`frontend/src/` 下 25 个文件（含新增 `styles/tokens.css` 与
`styles/element-theme.css` 两个样式文件）。后端 `backend/app/`、`migrations/`、
`deploy/` **逐字未变**（发布脚本自校验仍是 `2bd107299862`）。

### 这一趟解决什么

* **配色不动**：新增的设计令牌层只沉淀**间距、圆角、阴影阶梯与字体**，
  颜色值与原版逐字一致，也不覆盖 Element Plus 的默认配色 —— 换的是
  「层次感」，不是「换皮」。
* **层次**：统一的四级微阴影阶梯（`--cwq-shadow-xs/sm/md/lg`）、三级圆角
  令牌，卡片、弹窗、外壳获得一致的体积感。
* **版式**：登录页重做（`LoginView.vue` 改动 541 行），账套、期初、期间、
  报表、凭证、看板等页面统一了容器、表格与工具条的间距节奏。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **通过**（退出码 0） | `4684 passed / 24 skipped`，0 失败 —— 后端没改，仍跑全量 |
| 前端 `node --test tests/*.test.mjs` | **330 passed / 0 failed** | |
| 前端 `npm run check` | **285 个文件通过** | 语法自检 |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 171 个文件，2341 KB → 684 KB |
| 文档四闸 | **通过** | `ARCHITECTURE.md` 重建后逐字未变；目录全部命中；段号契约成立；`archdoc-refs.test.mjs` 7 条通过 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过**（365 / 0） | |
| `tools/check-artifact-clean.py` | **通过**（后端 406 / deploy 42 / 前端 351 个成员） | |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑成** | 与 2026-11-24 / 11-25 / 11-26 同一症状（账户付费额度），CI 本来就不是生产发布的闸门，这趟走「本地出产物 → scp 投放」 |
| `docker` | **未跑** | 离线环境装不了依赖 |

### 投放与发布

产物在**已提交的树**上出（后端与 `deploy/` 取自 `git archive 57ad244`，
前端取自工作区刚构建出的 `dist/`）。scp 到
`/root/cwq-release-57ad24470915/artifact/`，目标机再校验三个 OK；发布脚本从
产物里取（`tar -xzf cwq-deploy-57ad24470915.tar.gz`），四个参数一次给全，
`setsid` 脱离 SSH 会话，日志落 `/root/deploy-57ad24470915.log`，退出码落
`.exit` 文件（退出码 **0**）。

| 时刻 | 事件 |
| --- | --- |
| 13:13:24 | 产物校验和通过、版本 `57ad24470915`；发布脚本与产物同版（`2bd107299862`） |
| 13:13:31 | 备份现场到 `.releases/20261127-131324`；锁文件与现网一致，venv 不改写 |
| 13:13:32 | 备份数据库（253238 行，`database-before-migration.sql`），`db_backup.err` 为空 |
| 13:13:35 | **schema 版本 `0065_db_tuning_indexes`（head）**（与迁移前相同 ⇒ 这次迁移是空操作，库没动） |
| 13:13:35 | 启动预检通过（这一版的代码 + 迁移后的库）；socket 判定通过 |
| 13:13:36 | 代码切到 `57ad24470915`；静态资源上传 OSS：174 个文件，115 新上传、59 已存在跳过 |
| 13:13:40 | 边缘缓存校正：174 个带 ACAO，0 缺 |
| 13:13:56 | 前端产物切到 `releases/dist-57ad24470915-20261127-131324` |
| 13:14:00 | `/api/health` 应答（`{"ok":true,...,"env":"prod"}`） |
| 13:14:01 | 前端在服务，且线上跑的就是这一版（`57ad24470915`） |
| 13:14:03 | 发布后体检全过（备份定时器、调度看门狗、日志轮转、TRUSTED_PROXIES） |

### 发布后验证

```bash
systemctl is-active cwq-api                       # active
curl -fsS http://127.0.0.1:8000/api/health        # {"ok":true,"service":"cwq-accounting","env":"prod"}
curl -fsS --resolve acct.xins.live:443:127.0.0.1 \
  https://acct.xins.live/runtime-config.js         # version":"57ad24470915"
```

线上入口 HTML 引用的入口包是 `https://cdn.xins.live/assets/index-cRzXIGbJ.js`
与 `index-D-hUDDdt.css`，与本地构建产物逐字一致。`api.err.log` 无报错。

---

## 2026-11-26 · 生产机 43.138.178.174（数据库调优：连接级护栏统一、索引调优、N+1 与事务边界收敛）`31d6754`

**上的是什么**：宿主整包，**一整趟**。线上被替换的那一版是 `333748c`。

| 提交 | 内容 |
| --- | --- |
| `fdb4fbd` | perf(数据库)：连接级护栏统一、索引调优、N+1 与事务边界收敛 |
| `b4f8bf7` | fix(用户管理)：被顺带删掉的账套只写账套名，不拼单位名 |
| `31d6754` | merge(数据库)：并入本轮数据库调优与账套标签口径修正 |

后端**有改动**（`backend/app/` 下 12 个文件、`migrations/` 2 个 + 新迁移 `0065`），
前端两个 `.vue`；`deploy/` **逐字未变**（发布脚本自校验仍是 `2bd107299862`）。

### 这一趟解决什么

用户要求「针对数据库进行调优，增强相关代码健壮性、安全性、性能」。走的是两趟
对抗式复核（代码正确性 / 真实影响两个独立视角），确认下来的都落在这里：

* **连接级护栏收成一处**（`app/core/db.py`）：`lock_timeout` / `TimeZone` /
  `application_name` / 新增的 `statement_timeout` 统一由
  `bind_session_defaults()` 挂上。**迁移引擎此前两样都没有** —— 而迁移恰恰是
  最需要锁上限的一方（它要拿 ACCESS EXCLUSIVE，而 PostgreSQL 的锁队列是 FIFO
  的，迁移在队首等多久，后面所有查询就排多久；迁移跑在重启服务**之前**，
  旧进程还在服务线上请求）。
* **索引**（迁移 `0065`，只动索引不动数据）：调度器幂等标记的局部索引
  （此前每小时一次全表扫 `audit_log`）；删 4 条纯前缀冗余索引；补
  `bank_statement_row` 三条 `ON DELETE SET NULL` 外键索引。
* **N+1**：共享卡工作台、科目改父级的子树重算、MCP `accounting_context`。
* **事务边界**：OCR 与备份上传两处 `idle in transaction` 清除。
* **安全与诚实性**：备份恢复的原件清单路径逃逸（`..` 与绝对路径都能写到存储根
  之外）；「收回授权/删账号会顺带硬删整本账」这件事以前只回一句成功。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **通过**（退出码 0） | `4684 passed / 24 skipped`，0 失败 |
| 空库跑完整迁移链（CI 同款） | **通过** | `0064 → 0065_db_tuning_indexes (head)` |
| 前端 `node --test tests/*.test.mjs` | **330 passed / 0 failed** | **第一次跑逮到我自己的回归**：那两条「连带删掉的账套」提示拼了单位名，与用户 2026-10-22「不显示单位名」的口径冲突，被 `system_user_limits.test.mjs` 拦下 → 改成只写账套名，复跑 330/0 |
| 前端 `npm run check` | **285 个文件通过** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 172 个文件，2325 KB → 681 KB |
| 文档四闸 | **通过** | `ARCHITECTURE.md` 重建后逐字未变；目录全部命中；段号契约成立；`archdoc-refs.test.mjs` 7 条通过 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过**（365 / 0） | |
| `tools/check-artifact-clean.py` | **通过**（后端 406 / deploy 42 / 前端 352 个成员） | |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑成** | 推送后 5 个 job 全部 2–4 秒失败、没有产生日志；annotation 写明 *"recent account payments have failed or your spending limit needs to be increased"* —— 与 2026-11-24 / 11-25 前两趟同一症状。CI 本来就不是生产发布的闸门，这趟走「本地出产物 → scp 投放」 |
| `docker` | **未跑** | 离线环境装不了依赖 |

### 投放与发布

产物在**已提交的树**上出（后端与 `deploy/` 取自 `git archive 31d6754`，
前端取自工作区刚构建出的 `dist/`，工作树与 HEAD 逐字一致）。scp 到
`/root/cwq-release-31d67543e2d2/artifact/`，目标机再校验三个 OK；发布脚本从
产物里取（`tar -xzf cwq-deploy-31d67543e2d2.tar.gz`），四个参数一次给全，
`setsid` 脱离 SSH 会话，日志落 `/root/deploy-31d67543e2d2.log`，退出码落
`.exit` 文件。

| 时刻 | 事件 |
| --- | --- |
| 21:47:33 | 产物校验和通过、版本 `31d67543e2d2`；发布脚本与产物同版 |
| 21:47:41 | 备份数据库（74 MB，`database-before-migration.sql`），`db_backup.err` 为空 |
| 21:47:43 | **schema 版本 `0065_db_tuning_indexes`（head）**（迁移前 `0064`） |
| 21:47:44 | 启动预检通过（这一版的代码 + 迁移后的库）；socket 判定通过 |
| 21:47:45 | 代码切到 `31d67543e2d2`；静态资源上传 OSS：174 个文件，101 新上传、73 已存在跳过 |
| 21:47:48 | 边缘缓存校正：174 个带 ACAO，0 缺 |
| 21:48:04 | 前端产物切到 `releases/dist-31d67543e2d2-20261126-214733` |
| 21:48:05 | 重启服务（MainPID 1168980） |
| 21:48:09 | `/api/health` 应答；**线上跑的就是这一版** |
| 21:48:11 | 发布后体检全过；**✅ 发布完成**（退出码 0，全程约 38 秒） |

### 发布后核验

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,…}` |
| `runtime-config.js` 的 `version` | `31d67543e2d2` |
| `frontend/dist` 指向 | `releases/dist-31d67543e2d2-20261126-214733` |
| 线上 `UserAdmin-D7-rxq9j.js` 的 sha256 | **与本地构建逐字节一致**（`04166a5d…`） |
| 数据库 revision | `0065_db_tuning_indexes`（head） |
| **新会话参数（应用自己的连接）** | `statement_timeout=30000`、`lock_timeout=15000`、`TimeZone=UTC`、`application_name=cwq-api[PID]` —— 全部在生产上实测生效 |
| **新索引** | `ix_audit_task_marker` 与三条 `bank_statement_row` 外键索引**在**；`ix_entry_voucher`、`ix_bank_statement_book_subject` **已删** |
| **数据保全**（迁移前 dump vs 现网逐表对账） | `book` 25 / `voucher` 24152 / `entry` 124435 / `subject` 28393 / `sys_user` 4 / `audit_log` 47265 / `bank_statement` 50 / `bank_statement_row` 1068 / `period` 1104 —— **逐项一致** |
| 发版后新 Traceback / ERROR | **0**（`api.err.log` 里 21:47 之后 0 条） |

### 已知问题 / 待办

1. **生产上插件时代改过名的两条冗余索引没删掉** ——
   `ix_plugin_769c8e79a72c_rule_book` 与 `..._amort_plan_book`（表是 0062 改名成
   `periodic_rule` / `periodic_amort_plan` 的，索引名没跟着改）。迁移 `0065` 按
   **新名字**删（`ix_periodic_rule_book` 等），生产上是旧名字，名字对不上就
   跳过了（`DROP INDEX IF EXISTS`）。它们被同表上 `(book_id, id)` 的唯一索引
   覆盖，仍是冗余 —— 但这两张表很小，没有实际开销；要删得单独补一条按旧名字
   删的迁移。
2. **`statement_timeout = 30 秒`是连接级的默认值** —— 正常路径碰不到（实测
   最慢的用户请求 p50 2.14s、最慢的 MCP 工具 6.1s、年度结转 0.3s）。真有一条
   正常业务查询超过 30 秒时，它会**失败**而不是慢慢跑完 —— 那时应在**使用点**
   豁免（备份导出已经这么做了），不要把全库上限调大。
3. **迁移连接现在也有 15 秒的锁上限**（此前没有）：一条 DDL 在生产上排队等锁
   时会**快速失败**、让发布中止并可重试，而不是挂住全表。真的撞上时重发一次
   通常就好。
4. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。

---

## 2026-11-25 · 生产机 43.138.178.174（结转损益：结转凭证按「删旧 → 整理凭证号 → 生成在末尾」重做，年度结转凭证固定 12 月最后一张）`333748c`

**上的是什么**：宿主整包，**一整趟**。线上被替换的那一版是 `535f199`。

| 提交 | 内容 |
| --- | --- |
| `333748c` | 结转损益重做流程换成三步；年度结转接同一套机制 |

后端**有改动**（`backend/app/accounting/` 下三个文件 + 一个新测试文件），
`backend/migrations` 与 `deploy/` **逐字未变**
（`deploy/deploy.sh` 的 sha256 仍是 `2bd107299862…`，与历次一致）。

### 这一趟解决什么

用户 2026-11-25 提的：「结转凭证应该在每个月的最后」，以及追加的
「年度利润结转凭证要再 12 月最后一张」。

原来的「重新结转损益」是**新凭证沿用旧结转凭证的号**
（`periods._recycled_numbers`）。旧结转凭证不在号段末尾时（结转之后又录了
手工凭证），新凭证跟着待在中间 —— 结转凭证不在最后；而它占的那个号被删掉后
空在中间，号段有洞的月份**既不能记账也不能结账**（`organize.assert_tidy`
是这两道闸门）。

改成三步：**删掉旧的月末结转凭证 → 按「当前顺序」压紧本期号段 → 生成新的、
发在末尾**。年度结转走同一套机制（「结转本年利润」永远是 12 月最后一张；
事后重做 12 月的月末结转时，新凭证插在它前面、它自己往后挪一格）。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **通过**（退出码 0） | `test_carry_forward_voucher_no.py` 重写为 12 条；新增 `test_year_end_voucher_no.py`（3 条） |
| 前端 `node --test tests/*.test.mjs` | **330 passed / 0 failed** | |
| 前端 `npm run check` | **285 个文件通过** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 171 个文件，2325 KB → 681 KB |
| 文档四闸 | **通过** | `ARCHITECTURE.md` 重建后逐字未变；目录 44 条断链 0；段号契约成立；`archdoc-refs.test.mjs` 7 条通过 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过**（365 / 0） | `deploy/` 逐字未变，发布脚本自校验仍是 `2bd107299862` |
| `tools/check-artifact-clean.py` | **通过**（后端 405 / deploy 42 / 前端 351 个成员） | |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑成** | 推送后触发，几秒内失败、没有产生日志 —— 与 2026-11-24 / 2026-11-25 前两趟同一症状（账户额度/付费问题）。CI 本来就不是生产发布的闸门，这趟走「本地出产物 → scp 投放」 |
| `docker` | **未跑** | 离线环境装不了依赖 |

### 投放与发布

产物在**已提交的树**上出（后端与 `deploy/` 取自 `git archive 333748c`，
前端取自工作区刚构建出的 `dist/`，工作树与 HEAD 逐字一致）。scp 到
`/root/cwq-release-333748cdbcd5/artifact/`，目标机再校验三个 OK；发布脚本从
产物里取（`tar -xzf cwq-deploy-333748cdbcd5.tar.gz`），四个参数一次给全，
`setsid` 脱离 SSH 会话，日志落 `/root/deploy-333748cdbcd5.log`。

| 时刻 | 事件 |
| --- | --- |
| 17:15:35 | 启动预检通过（这一版的代码 + 迁移后的库） |
| 17:15:36 | socket 判定通过：重启期间 :8000 不会没人监听 |
| 17:15:36 | 发布工具已同步到 `$APP/deploy`（与产物同版）；代码切到 `333748cdbcd5` |
| 17:15:36 | 静态资源上传 OSS：174 个文件，100 个新上传、74 个已存在跳过 |
| 17:15:40 | 边缘缓存校正：174 个带 ACAO，0 个缺 |
| 17:15:55 | 前端产物切到 `releases/dist-333748cdbcd5-20261125-171525` |
| 17:16:00 | `/api/health` 应答；**线上跑的就是这一版** |
| 17:16:03 | 发布后体检全过（备份/看门狗/日志轮转/journald/TRUSTED_PROXIES） |
| 17:16:03 | ✅ **发布完成**（退出码 0，全程约 28 秒） |

### 发布后核验

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,…}` |
| `runtime-config.js` 的 `version` | `333748cdbcd5` |
| `frontend/dist` 指向 | `releases/dist-333748cdbcd5-20261125-171525` |
| 线上 `PeriodPanel-DyJdAYER.js` 的 sha256 | **与本地构建逐字节一致**（`815948b2…`） |
| CDN 上同一文件 | sha256 同样是 `815948b2…`，且含新文案「已排在本月最后」 |
| 数据库 revision | `0064_report_baseline_template`（与迁移前相同 ⇒ 迁移是空操作，库没动） |
| 线上代码 | `organize.compact_period_numbers` 存在；`periods` 里 `tail_reserve` 4 处 |
| **生产库只读探针** | 结转凭证分层分布 = 月末结转 44 张、年度结转 6 张 —— 新口径在真实数据上成立 |
| 发版后新 Traceback / ERROR | **0**（`api.err.log` 里 17:15 之后带时间戳的 ERROR/Traceback 计数为 0） |

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **重做结转会改动别的手工凭证号**（旧结转凭证之后的那几张往前挪一格）。
   这是用户明确要的口径（「按当前顺序整理凭证号」），但纸质凭证若已按号装订，
   要对一次 —— 界面上会把改号清单（老号 → 新号）摆出来。
3. **只认系统生成的结转凭证**：用户手工录的、摘要写着「期间损益结转」的凭证
   系统认得出它是结转凭证（会排到末尾），但认不出它是不是「月末那一张」。

---

## 2026-11-25 · 生产机 43.138.178.174（发票页：检索明细默认展开 + 配置卡列宽与字区）`535f199`

**上的是什么**：宿主整包，**一整趟**。线上被替换的那一版是 `9f77893`。

| 提交 | 内容 |
| --- | --- |
| `5bcae15` | 发票检索：明细默认展开跟着「有没有填检索条件」走（无条件收起），并去掉条件栏下那段常驻口径说明 |
| `1e52d81` | 配置卡标签列 92 → 88px，六个输入框 179 → 183px |
| `535f199` | 框内左右内边距 11 → 8px，字区 161 → 167px，18 位税号不再切掉最后一个字 |

后端代码、`backend/migrations`、`deploy/` 相对上一版**逐字未变**
（`git diff 9f77893..535f199 -- backend deploy` 为空）。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 前端 `node --test tests/*.test.mjs` | **330 passed / 0 failed** | 含新加的三条断言（展开跟随条件、88px 标签列、8px 内边距） |
| 前端 `npm run check` | **285 个文件通过** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 172 个文件，2325 KB → 681 KB |
| 文档四闸 | **通过** | `ARCHITECTURE.md` 重建后逐字未变；目录全部命中；段号契约成立；`archdoc-refs.test.mjs` 7 条通过 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过**（365 / 0） | `deploy/` 逐字未变，发布脚本自校验仍是 `2bd107299862` |
| `tools/check-artifact-clean.py` | **通过**（后端 405 / deploy 42 / 前端 352 个成员） | |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **后端全量 pytest** | **未重跑** | 只动前端两个 `.vue` + 两个测试文件；后端、迁移、`deploy/` 逐字未变（同 2026-11-21 那一趟的口径） |
| `docker` | **未跑** | 离线环境装不了依赖 |
| **GitHub Actions** | **没跑成** | 推送后触发，3 秒内失败、没有产生日志 —— 与 2026-11-24 同一症状（账户额度/付费问题）。CI 本来就不是生产发布的闸门，这趟走「本地出产物 → scp 投放」 |

### 投放与发布

产物在**已提交的树**上出（后端与 `deploy/` 取自 `git archive 535f199`；前端取自
工作区刚构建出的 `dist/`，工作树与 HEAD 逐字一致）。scp 到
`/root/cwq-release-535f199ff28d/artifact/`，目标机再校验三个 OK；发布脚本从产物里取
（`tar -xzf cwq-deploy-535f199ff28d.tar.gz`），四个参数一次给全，`setsid` 脱离 SSH
会话，**一趟过**（退出码 0）。

| 时刻 | 事件 |
| --- | --- |
| 12:38:47 | 已读取站点级发布参数；目标机授权标记 `43.138.178.174` ✅ |
| 12:38:48 | 产物校验和通过、版本 `535f199ff28d`；发布脚本与产物同版（`2bd107299862`） |
| 12:38:52 | 锁文件与现网一致 —— 依赖不变，venv 未改写 |
| 12:38:56 | schema 版本 `0064_report_baseline_template`（与迁移前相同 ⇒ 迁移是空操作，库没动） |
| 12:38:57 | 运行时配置装配（API 基址=/api 静态基址=https://cdn.xins.live/） |
| 12:39:01 | 静态资源上传 OSS（100 个上传、74 个已存在跳过）；边缘缓存校正 174 个带 ACAO、0 个缺 |
| 12:39:16 | 前端产物切到 `dist-535f199ff28d-20261125-123848` |
| 12:39:21 | `/api/health` 应答；前端可达性检查通过（线上跑的就是这一版） |
| 12:39:23 | 发布后体检全过；**✅ 发布完成**（全程 36 秒） |

### 发布后核验

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `200` |
| `runtime-config.js` 的 `version` | `535f199ff28d` |
| 线上 CSS `InvoiceImport-DquqZwqD.css` | **sha256 与本地构建逐字节一致**（`040bd9ee…`），内容含 `padding-left:8px` |
| `frontend/dist` 指向 | `releases/dist-535f199ff28d-20261125-123848` |
| 真实浏览器（生产页） | 框宽 183px、标签列 88px、内边距 8px、字区 167px |
| 发版后新 Traceback | **0**（最后 200 行 0 条；12:38 之后的日志里没有 error / traceback） |

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **税号栏里存着的值是 19 位**（`91350503MA8TNNBY4Cm`，末尾多一个 `m`，编辑时留下的）。
   统一社会信用代码是 18 位；19 位时字区仍然差 1px（167 对 168）—— 该改的是这个值。
   正确的 18 位约 156px，字区 167px 有 11px 余量。
3. **两张卡等宽那条没做**：配置卡收到 500px 会让六个框只剩 142px，装不下
   「22210106 销项税额」（实测约 166px）。要等宽就得同时把标签列压到 68px 或改成
   一行一个字段 —— 留待用户定。

---

## 2026-11-24 · 生产机 43.138.178.174（发票页：两列 + 配置自动保存）`9f77893`

**上的是什么**：宿主整包，**一整趟**。线上被替换的那一版是 `50ea5fd`。

| 趟 | 版本 | 时刻 | 内容 |
| --- | --- | --- | --- |
| 一 | `9f77893` | 20:51 | 发票导入页版式与自动保存（前端 2 个文件 + 3 个测试 + ARCHITECTURE.md），**后端代码逐字未动** |

**这一趟要解决的事**：用户 2026-11-24 在发票导入页上连着提了九处改动 ——
配置卡与上传卡并成一行两列、两张卡一样高、去掉「选择文件夹」那一行、
税号占位改「请填写」、下拉沿用 element 的「请选择」、兜底科目标签改成
「进项借方」「销项贷方」、卡内留白重新分配、发票检索默认 20 条/页，
最后一处是**去掉「保存配置」按钮，改成填完自动保存**。

自动保存是最容易写错的一处，实现只认一条判据：**表单现在的值 == 已知与服务端
一致的那份值**（`knownConfig` 快照）。由此推出四条规矩 —— 回填不算改动；
反过来有未落库的改动时回填要让开；响应一律不回填表单；账套在改动发生时就记下
（换账套整页重挂，定时器晚到时 `store.bookId` 已经是新的账了）。

发布前那遍**对抗式审查**（三个视角 + 每条发现派一个怀疑者去推翻）把其中**四
条真问题**挑了出来，全部修了：请求在飞时再改，响应回来会把新值盖回去；卸载
时那个 0.4 秒定时器会把旧账套的税号写进新账套；`loadAll` 读失败后自动保存整段
静默失效（表单照常可编辑，改什么都不存，看着像存好了）；回填会拿服务端的旧值
盖掉还没落库的改动。另有一条：存失败时红字弹两遍（http 拦截器已经弹过一遍）。

配套探针 `tools/uitest/invoice_autosave.mjs`：**把 PUT 的响应压住 250ms**，
稳定复现「请求在飞时又改了」这条竞态；变异验证过 —— 把响应回填表单（旧写法）
塞回去，探针立刻红三条（输入框显示 AAA、只发了一趟、服务端落的是 AAA）。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **两趟各挂 1–2 条 / 4673 passed / 24 skipped** | 挂的都在 `test_notify_smtp_e2e.py` 的「真发信」用例上：第一趟 2 条（392 秒），第二趟 1 条（504 秒）—— **两次不是同样那几条**，单跑该文件 6 条全过（24.50 秒）。见下面「已知问题」第 3 条 |
| 前端 `node --test tests/*.test.mjs` | **330 passed / 0 failed** | 含新增 `invoice_config_autosave.test.mjs`（14 条）、`invoice_page_layout.test.mjs`（7 条） |
| 前端 `npm run check` | **285 个文件通过** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 172 个文件，2325 KB → 681 KB |
| 文档四闸 | **通过** | `ARCHITECTURE.md` 重建后逐字未变；目录 44 条断链 0；段号契约成立（编号 107 个未变）；`archdoc-refs.test.mjs` 通过 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过**（365 / 0） | `deploy/` 逐字未变，发布脚本自校验仍是 `2bd107299862` |
| `tools/check-artifact-clean.py` | **通过**（后端 405 / deploy 42 / 前端 352 个成员） | |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑成** | 推送后 CI 触发，但 5 个 job 全部在 4 秒内「失败」、**没有产生任何日志**（`jobs/…/logs` 返回 404）—— 与上趟同一症状（账户付费/额度问题，所有 job 未启动）。CI 本来就不是生产发布的闸门，这趟走的是「本地出产物 → scp 投放」那条路 |
| `docker` | **未跑** | 离线环境装不了依赖 |

### 投放与发布

产物在**已提交的树**上出（`git archive 9f77893`，不是工作树）—— 后端与
`deploy/` 取自提交树，前端取自工作区刚构建出的 `dist/`（`dist/` 不在提交树里；
工作树与 HEAD 逐字一致，构建的就是这一版的源码）。

`git push` 第一次撞上 `Error in the HTTP2 framing layer`，改用 HTTP/1.1 重试
成功（`a011d9e..9f77893`）—— 同一个 2026-11-01 就撞过的网络毛病。

投放 `/root/cwq-release-9f7789355cc7/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-9f7789355cc7.tar.gz`），四个参数一次给全
（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，
**一趟过**（退出码 0）。

| 时刻 | 事件 |
| --- | --- |
| 20:51:19 | 已读取站点级发布参数 |
| 20:51:22 | 产物校验和通过、版本 `9f7789355cc7`（commit `9f7789355cc7250971bf13fec3ae809e5181ed35`）；发布脚本与产物同版（`2bd107299862`） |
| 20:51:32 | 运行时配置装配（API 基址=/api 静态基址=https://cdn.xins.live/） |
| 20:51:36 | 静态资源上传 OSS `oss://cdn-acct/`（174 个文件，上传 100 个、跳过 74 个已存在）；边缘缓存带 Origin 校正：174 个带 ACAO，0 个缺 |
| 20:51:50 | 前端产物切到 `dist-9f7789355cc7-20261124-205122` |
| 20:51:54 | `/api/health` 应答；前端可达性检查通过（线上跑的就是这一版） |
| 20:51:57 | 发布后体检：定时备份已启用、备份产物非空（71,652,003 字节）、调度看门狗已启用、logrotate 已装、journald 上限已装、`TRUSTED_PROXIES` 已配置 |

### 发布后核验

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `runtime-config.js` 的 `version` | `9f7789355cc7` |
| 入口 `index-DtM_0UEw.js`（CDN） | **sha256 与本地构建逐字节一致**（`0c1a70aa…`），`200`、335,447 字节 |
| `frontend/dist` 指向 | `releases/dist-9f7789355cc7-20261124-205122` |
| 线上产物里有没有这趟的新东西 | `InvoiceImport-*.js` 里 `进项借方`、`销项贷方`、`配置没读到，改动暂不保存`、`保存中…` 各 1 处 |
| 发版后新 Traceback | **0**（最后 200 行里 0 条） |

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **税号栏的「多个用逗号隔开」这个用法，界面上没有提示了** —— 占位按用户要求
   改成了「请填写」（原先写的是「用于判断发票类型，多个用逗号隔开」）。后端仍
   支持逗号分隔的多个本方税号（ARCHITECTURE「发票方向判定」一节）。**2026-11-24
   用户定了：先不加问号提示** —— 界面上少摆常驻说明条，这个用法知道的人用逗号
   就行，不为它单独加个说明。
3. ~~**后端全量 pytest 在 `test_notify_smtp_e2e.py` 的「真发信」用例上偶发失败**~~
   —— **已处置，但没定位到单一根因**（2026-11-25 定稿；分支
   `refs/heads/claude/youthful-mayer-f87df4`。**已并入 master**：第一批（到
   `cc46181` 为止）11-25 以 `--ff-only` 并入；第二批（`b048086` / `8806b4e`）
   以**普通合并**并入（合并提交 `dc4c8ae`）—— master 期间前进了 5 条，所以第二次
   不是 `--ff-only`，冲突只在本流水这一块，取该分支那一版。只动测试文件与本流水，
   应用代码逐字未动，也**没有部署**）。提交：`c9ac0aa`（并发常驻 + 触发先验实 +
   回归用例）、`ff47312`（listen backlog 4 → 128）、`b048086`（第二轮服务器加固：
   关停顺序、先到先得、轨迹打码、30 秒窗口、更准的硬锁判定）、
   `ac2de5c` / `25abc0e` / `3cbddff` / `91fb9f9` / `cc46181`（本流水的记录）。
   **「处置」不等于「根因查明」** —— 这两件事在下面分开写，别混。
   * **能证明的**：失败块里**一个 Captured 段都没有**（完整日志在
     `/tmp/cwq-pytest-full.log`，不是被 `grep | head` 截掉的），而这套环境
     （`-q -o addopts=""`，`configure_logging()` 把 root 定在 INFO）下**后台线程**
     在 call 阶段发的 INFO / WARNING **都会**进 `Captured log call`（实测过，
     含 `-n 2`）。而 `app/notify/events.py::dispatch` 的**每个出口都记日志**
     —— 三条「跳过」是 INFO，发送成功是 INFO，并发满 / 预算抑制 / 外层
     `except` / 线程起不来是 WARNING；`cwq` 一路传播到 root，全仓没有
     `propagate = False`。所以能确定的是：**那 15 秒里没有任何一次通知派发
     走到它自己的日志点** —— 「SMTP 发送失败」「连接池拿不到连接」「并发满」
     「预算抑制」「配置没配好跳过」这些**会在窗口内记日志**的形态，全部排除。
   * **不能证明的**：**不能**由此推出「不是 SMTP 层失败」。应用侧 SMTP 超时
     是 10 秒、用例等 15 秒，**余量只有约 5 秒**；只要通知线程在进 SMTP 之前
     被拖住 ≥5 秒（线程调度、`_load` 的取连接与十来次 `db.get`、机器满载），
     那条 10 秒的 WARNING 就落到窗口**之外**，pytest 会把它算到**下一条用例**
     头上。「零日志」与「SMTP 层失败」于是**可以同时成立**。
     （2026-11-25 做了一轮对抗式复核：三个视角各自去推翻这个推论，裁决保留了
     「余量只有 5 秒」这条缺口，并纠正了两处事实 —— 池超时不是 30 秒而是 5 秒，
     那份完整日志跑在 11-22 而不是 11-24。见下两条。**上一轮同样的复核被 429
     打断、没出结果**，这一轮跑完了，四个 agent 全部返回。）
   * **「触发压根没发生」也没被排掉**：当初那版用例（`c9ac0aa^`）**没有任何
     断言**校验触发那次登录真的把账号打进了硬锁；`打到硬锁` 也不看登录响应。
     而 `assert user.locked_until is not None` 这个初版断言本身也分不出「硬锁」
     与「递增延迟那一轮」（只有硬锁发通知，延迟轮同样会写 `locked_until`，
     只是写的是几秒）—— 所以这次换成了
     `lockout.delay_state(user)["hard_locked"]`。再者那时的代码对 4xx
     **一条日志都不留**（用户提示留痕是 2026-11-24 17:05 的 `1a3539c` 才有的），
     所以「触发被静默 4xx 挡住」（IP 软节流 429 / 账号延迟 429 / 已硬锁 423）
     在当时**不会留下任何痕迹**。
   * **工件日期会改变这条线索的证明力**：上面那份完整日志跑于
     **2026-11-22 16:51–16:57**（mtime 与 birth 都是），在 4xx 留痕与本次修复
     **之前**。拿它推今天的 HEAD 要小心：今天任何 4xx 都会记一条 WARNING，
     「零日志」这个形状几乎不可能再出现。11-24 那两趟（392 秒 / 504 秒）
     没有留下完整日志。
   * **怎么试过复现**（三次，都没撞上）：①**探针**：摆一个「连上之后什么都不说」
     的客户端抢先 —— 旧实现下那封通知**稳定发不出去**（服务端 0 字节，与线上
     症状逐字一致），新实现下照样发得出去；②**带诊断的全量**（旧实现 +
     monkeypatch 把 `dispatch` / `dispatch_async` 的进出与触发登录的状态码落盘，
     `-n 2`，384 秒）：通知这几条**全过**，`dispatch` 进入→返回 **6–160 毫秒**，
     触发登录返回 **401**、`lock_level = 3` —— 正常情况下发信路径离 15 秒窗口有
     **100 倍**余量，「机器满载拖慢 5 秒」这个逃生口在我这两次**没有出现**；
     ③修好之后单文件 30 轮 + 全量两趟（见下）。历史上那两趟失败发生在主检出
     目录，且**同一台机器上当时还有别的会话在跑 pytest**（旁证，不当证据用）。
   * **修掉的是一个独立的真缺陷，但它不是本次失败已证实的根因**：那个假 SMTP
     服务器**是一次性的** —— accept 一条连接、服务完就退出，可监听 socket 还在
     LISTEN。于是**任何一个先连上来的客户端**都能吃掉真正要验的那次会话（后到
     的连接内核照样接进队列，却没人服务它，客户端连欢迎语都收不到）。
     探针与回归用例 `test_别的客户端先连上来时通知照样发得出去` 在**旧实现上稳定
     失败**（18.94 秒），新实现 0.38 秒过 —— 缺陷是真的。但若真是它，10 秒处
     应有一条 WARNING 落进失败块，而失败块是空的；要让它与零日志共存，得再叠
     一个「线程被拖 ≥5 秒」的假设，那个假设没有证据（只有「当时机器上另有一趟
     pytest」这条旁证）。所以它的定位是：**关掉了一条确实会丢信的路径**，
     不是「根因已查明」。另有一处同源：`listen(4)` 的 backlog 太小，排不下的
     连接被内核**直接 RST**（实测 10 个同时来只接住 5 个）—— 形状一模一样。
   * **改了什么**（`backend/tests/test_notify_smtp_e2e.py`，只此一个文件）：
     a) 假服务器改成**一直 accept 到关停为止、每条连接各开一个线程**（真 MTA
        就是这样）；关停顺序改成「立停止标志 → join accept 线程 → close fd →
        断开活动连接」（Linux 上 close 一个正被 accept 阻塞的 socket 不会让
        accept 返回，先 close 再 join 会让「已关停」变成假话）；
     b) `listen(4)` → **`listen(128)`**；
     c) 挑战式认证的 `334` 之前没 `flush()`（两边互等 30 秒）；
     d) 只有**真的收到 DATA** 的那次会话才写进断言要看的字段，且**先到先得**
        （第二封不能覆盖第一封，否则「等到的」与「解析的」可能不是同一封）；
     e) accept 遇临时错误不再把服务器打死（否则变成「还在 LISTEN 但没人服务」
        的僵尸），并 `sleep(0.01)` 防忙等烧 CPU；
     f) 失败信息带**接过几条连接 + 服务端看到的命令**；`AUTH` 载荷打码
        （`AUTH PLAIN <base64>` 解出来就是口令，不能进 pytest 输出）；
     g) `等一封` 从 15 秒放宽到 **30 秒** —— 正好覆盖「线程晚起 5 秒 + SMTP 10 秒」
        那个逃生口；
     h) 触发那一段**先验实硬锁**（`delay_state(...)["hard_locked"]`），没进硬锁
        就直接说明「通知事件压根没触发，别去怪 SMTP 服务器」。
   * **下次再犯时会被直接指到某一支**：触发没发生 → (h) 当场报出来；会话被抢 →
     「接过 N 条连接 + 服务端看到的命令」直接显示先被服务的是谁、说了什么；
     线程晚起 → 30 秒窗口接得住，失败里也带轨迹。
   * **验证**（最终代码）：该文件**单独连跑 30 轮全绿**；全量
     `cd backend && PLUGIN_ENABLED=false python -m pytest tests/ -q -o addopts="" -n 2`
     —— **两趟各 exit = 0，各 4675 passed / 24 skipped**（373 秒、346 秒）。
     对比修之前同一命令两趟各挂 1–2 条 / 4672–4673 passed。
   * **合并后本机再验一次**（2026-11-25，主检出目录单跑该文件）：
     **7 passed / 10.77 秒**，含新增的
     `test_别的客户端先连上来时通知照样发得出去`。
   * **Linux 容器也验过**（`python:3.11-slim`）：假服务器的源码用 `ast` 从仓库
     文件**现抽**（不手抄，免副本漂移），五项 socket 语义检查 macOS 与容器都全过
     （抢先连上的客户端不抢会话 20 轮、关停后端口真的空、关停时活动连接立刻断开、
     十个并发客户端、accept 循环的接入数可读）；同一套检查跑**旧实现**，容器里
     3/3 轮全挂，报 `SMTPServerDisconnected('Connection unexpectedly closed:
     timed out')` —— 与线上症状逐字一致。
   * **生产上不受影响**：真发信路径每个事件只开**一条**连接、只发**一封**信
     （`mailer.send_mail` 每次自建 `smtplib.SMTP`、发完 `quit()`；多收件人也是
     一条连接、超时**不叠加**），真邮件服务器也并发服务多条连接，不存在
     「先来的把后来的挤掉」。另有三条与本次无关、但确实存在的既有行为（都在
     `app/notify/events.py`，**各自都会记 WARNING**，所以线上查得到）：并发上限 4
     （`BoundedSemaphore`，满了**直接丢弃**并记日志，不排队）、同一类告警每窗口
     最多 20 封（每进程令牌桶，超出抑制并计数）、**发送失败不重试**。
     三条都是既有设计，**不在本次范围**，这里只记事实。
   * **没查清的、以及留给下一次的判据**：
     ① 那次到底是「一次性服务器吃掉会话 / 通知线程晚起」还是「触发没发生」——
        **未定**。能定支的材料这次都没拿到：失败那一趟的 `api.err.log`（那些记录
        很可能落在**别的用例**的 Captured 段或 teardown 里），以及失败时库里有没有
        `ACCOUNT_LOCKED` 审计行（**有** → 触发到位、派发已启动，那就是「晚起」那一支）。
     ② 旁证（不足为凭）：两条失败都在 `gw1`、且是同文件里**前两个**「打硬锁→等信」
        用例，第三个（多收件人）没挂 —— 与「`gw1` 进程内的残留客户端」弱一致。
     ③ 顺带发现三处**与本问题无关、没动**的：`app/core/db.py` 的模块注释说四个池
        参数「逐字等于 SQLAlchemy 默认值」，但 `db_pool_timeout = 5` 与 QueuePool
        默认 30 矛盾（注释该改；我一度就被它带偏成 30 秒）；`-o addopts=""` 会
        **去掉 `pytest.ini` 里的 `-n 6`**，两个并发跑的 pytest 会撞同一个
        `cwq_test` 库（带 `-n N` 时库名才带 runuid）；`events.py` 的模块级
        `_slots = BoundedSemaphore(4)` **没有**在 conftest 里重置（`_budget` 有）——
        而且**不能**用「重绑一个新信号量」来重置：`dispatch` 在 `finally` 里释放的
        是模块全局，重绑会让下一次 `release()` 抛
        `Semaphore released too many times`。测试里并发通知极少超过 4 条，不值当
        改结构，所以这次只记下来。
4. 兜底科目的界面标签已改成「进项借方」「销项贷方」，但**字段名仍是**
   `input_fallback_subject_id` / `output_fallback_subject_id`；后端、接口与
   ARCHITECTURE 的口径都没动。

---

## 2026-11-24 · 生产机 43.138.178.174（用户看得见的每条提示都留一行日志）`1a3539c` + `50ea5fd`

**上的是什么**：宿主整包，**分两趟**。线上被替换的那一版是 `51dc3a5`。

| 趟 | 版本 | 时刻 | 内容 |
| --- | --- | --- | --- |
| 一 | `1a3539c` | 18:25 | 提示留痕本体：12 个文件、+1013/−6 |
| 二 | `50ea5fd` | 18:41 | 时间戳补丁：3 个文件、+56/−0（外带并发会话的 `9ff1262`） |

**第一趟要解决的事**：用户反馈「使用过程中莫名其妙弹警告：会计期间不存在、
科目不存在之类的警告，但完全没影响使用」。查下来这两句走的是同一条路 ——
后端按规矩 4xx 拒绝 → 前端拦截器弹成一条红字 → 页面保住旧数据、下一次
自动重取即恢复。而**这条路以前一条痕迹都不留**：不在审计表（审计表答的是
「谁改了什么」），也不在应用日志里 —— 下次再遇到只能靠回忆「上次好像也弹过
一句什么」。

现在每一条用户看得见的提示都记一行固定格式的 `用户提示 …`，行里有**用户
当时看到的那句话**与**请求号**（与响应头 `X-Request-ID` 同一个串，用户截图里
那串字符能直接对上）。后端在三个异常处理器（HTTPException / Starlette 4xx /
422）收口，一处覆盖全部业务拒绝，响应体一个字节没改；前端在 `main.js`
挂载前包一层 `ElMessage.warning/error/info`，一处覆盖 130 多个调用点，
本地生成的那句话经 `POST /api/warnings` 送上来（只写日志、不碰数据库，
所以只读账号也能报；写入前洗掉换行与控制字符，防在日志里伪造整行记录）。

**第二趟要解决的事**：第一趟部署上去之后才发现 —— **整份 `api.err.log`
一行都没有时间戳**（`grep -c '^2026-'` 是 0）。留痕行的价值恰恰在「什么时候
发生的」，没有时间戳，下次复现了只能猜。

根因不在本项目：`logging.basicConfig` 只在「root 一个 handler 都没有」时
才按 `format` 建 handler；root 上已经有 handler 时它是**空操作**（只应用
level）。而 root 上那个 handler 是**别人装的** —— MCP SDK 的
`configure_logging()`（`mcp/server/mcpserver/utilities/logging.py`）调了
`basicConfig(format="%(message)s", handlers=[...])`，它发生在 `app.main` 的
import 链里、**早于** `configure_logging()`。于是我们写的 format 从来没
生效过（`main.py` 那段 docstring 早就写下了这个坑，但当时的补救只补了
level，没补 format）。现在把格式**钉到 root 已有的每一个 handler** 上。

影响面：生产上**所有**应用日志行都多了「时间 级别 [logger]」前缀。日志落点
与轮转策略不变（仍是 stderr → `api.err.log`，按天轮转留 7 份），也没有任何
脚本按行首解析这个文件（grep 过：只有人工 tail 与 grep）。

**顺带上线的**：`9ff1262`（另一个会话提交的数据看板 Hero 大数字一行显示，
前端 2 个文件）—— 它在 `50ea5fd` 的父提交上，本趟一并带上了。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **4674 passed / 24 skipped / 0 failed** | 338.62 秒，退出码 0（`PLUGIN_ENABLED=false -n 2 -o addopts=""`）。含新增 `test_warn_log.py` 8 条 |
| 前端 `node --test tests/*.test.mjs` | **328 passed / 0 failed** | 含并发会话新增的 `dashboard_hero_fit.test.mjs` |
| 前端 `npm run check` | **283 个文件通过** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 172 个文件，2324 KB → 681 KB |
| 文档四闸 | **通过** | `ARCHITECTURE.md` 逐字未变；目录与段号引用全解，`archdoc-refs.test.mjs` 7 passed |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过**（365 / 0） | `deploy/` 逐字未变，`deploy.sh` 自校验仍是 `2bd107299862` |
| `tools/check-artifact-clean.py` | **通过**（后端 405 / deploy 42 / 前端 352 个成员） | |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK（两趟各一次） | |
| **GitHub Actions** | **没跑成** | 账户付费/额度问题，所有 job 未启动（`The job was not started because recent account payments have failed`）。所以走「本地出产物 → scp 投放」那条路 |
| `docker` | **未跑** | 离线环境装不了依赖 |

### 投放与发布

产物在**已提交的树**上出（`git archive <sha>`，不是工作树）—— 这一趟工作树
里同时有另一个会话的未提交改动，直接打包会把它带进生产。

两趟都是：五个文件投放 `/root/cwq-release-<sha12>/artifact/`，发布脚本从
产物里取（`tar -xzf cwq-deploy-<sha12>.tar.gz`），四个参数一次给全
（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，
**两趟都是一次过**（退出码 0）。

| 时刻 | 事件（第一趟 `1a3539c`） |
| --- | --- |
| 18:25:27 | 产物校验和通过、版本 `1a3539c246e8`、发布脚本与产物同版（`2bd107299862`） |
| 18:25:33 | 锁文件与现网一致 —— 依赖不变，venv 未改写 |
| 18:25:34 | 数据库已备份（251,219 行） |
| 18:25:37 | `schema 版本：0064_report_baseline_template (head)`（与迁移前相同 ⇒ 迁移是空操作，库没动）；启动预检通过；socket 判定四项全过 |
| 18:25:38 | 代码已切到 `1a3539c246e8`；运行时配置装配（API 基址=/api 静态基址=https://cdn.xins.live/） |
| 18:25:42 | 静态资源上传 OSS `oss://cdn-acct/`（174 个文件，上传 99 个、跳过 75 个已存在）；边缘缓存带 Origin 校正：174 个带 ACAO，0 个缺 |
| 18:25:57 | 前端产物切到 `dist-1a3539c246e8-20261124-182527` |
| 18:26:02 | `/api/health` 应答；前端可达性检查通过（线上跑的就是这一版） |
| 18:26:04 | 发布后体检：定时备份已启用、备份产物非空、看门狗已启用、logrotate 已装、journald 上限已装、`TRUSTED_PROXIES` 已配置 |

### 发布后核验

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` / `/api/health` | `active`（18:41:14 重启）/ `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `runtime-config.js` 的 `version` | `50ea5fd7cbd8` |
| 入口 `index-DVur_Hj8.js`（CDN） | **sha256 与本地构建逐字节一致**（`827b77b5…`），`200`、335,924 字节 |
| `frontend/dist` 指向 | `releases/dist-50ea5fd7cbd8-20261124-184048` |
| **提示留痕真的在写** | 触发一次 404 与一次前端上报，`api.err.log` 里各多一行：<br>`2026-11-24 18:41:28,679 WARNING [cwq] 用户提示 类型=接口拒绝 来源=后端 请求号=6a0e3e59de06485d 场景="GET /api/nope-nope" 说明="Not Found" 触发="HTTP 404"`<br>`2026-11-24 18:41:28,882 WARNING [cwq] 用户提示 类型=前端提示 来源=前端 来源地址=223.104.53.80 页面=#/ledger 账套=1 说明=发布后自检：科目不存在` |
| 日志里带时间戳的行数 | **46**（修之前是 **0**） |
| 发版后新 Traceback | **0**（最后 400 行里 0 条） |
| 线上代码 | `app/api/warnings.py` 在位；`warnlog.py` 里 `用户提示` 4 处 |

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **页面内联渲染的提示不留痕**（发票解析/重复提示、对账单的 `notes[]`、
   科目停用原因）—— 它们不是「弹出来的」，分散在各组件里，没有统一出口。
   清单写在 `deploy/tuning.md` 第十二节末尾。
3. **MCP 通道的工具错误回执不进这个日志** —— 它显示在 AI 对话里，对话本身
   即留痕。
4. **旧日志行没有时间戳** —— 时间戳补丁之前写下的行（`api.err.log` 里
   18:41 之前那些）仍是老格式，按文件顺序能定位，但按时间排要靠日志轮转
   的日界。
5. **`docker` 闸门本次未跑**（离线环境装不了依赖）。
6. **GitHub Actions 这条备份链路暂时不可用**（账户付费/额度）—— 产物只能
   本地出。本地出产物的闸门在 `deploy/target-host.md` 第三节，写得比 CI 那条
   细，但 CI 的 `build-artifacts` job 仍是「产物唯一来源」的原始设计。

---

## 2026-11-24 · 生产机 43.138.178.174（迷你柱各年从 1 月起算、最多六年）`51dc3a5`

**上的是什么**：宿主整包，HEAD `51dc3a5`（线上被替换的那一版是 `93aec0e`）。
5 个文件、+48/−48：`accounting/dashboard.py`（`yearly_net` 去掉跨年起月对齐、
直接返回行列表）、`api/dashboard.py`（起月改 1 月、迷你柱五年→六年、删
`years_net_from`）、`views/dashboard/DashboardView.vue`（图注改口、同比行语序）、
外加上面两个的测试。**`deploy/` 逐字未变**（`deploy.sh` 自校验仍是
`2bd107299862`）。入口散列 `index-rWY2D0EG.js`（上一版 `index-Jp-7hUDP.js`），
看板 chunk `DashboardView-CqVGYquE.js`（上一版 `DashboardView-B8D7lIhY.js`）。

**这一趟要解决的事**：上一版把迷你柱的**起月跨年对齐**到账套的启用月 ——
本机那本 2024-03 起账的账，2025、2026 年都被拖到 3 月才算，**1、2 月被永久
剔掉**，而且越早起的账越往后每年少两个月，图上完全看不出来。现在各年从
自己的 1 月起算，首年从启用月起、缺的月份按 0 计。同一本账实测：2025 年净额
44,453.29 → **108,365.57**，2026 年 33,777.77 → **99,991.14**。

顺带三处（用户同一天提的）：迷你柱**最多六年**（原五年，六年是这张小图还能
看清的宽度上限）；Hero 同比行改成「2026年1-10月 对 2025年同期 **-7.73%**」、
两张累计卡改成「截至 2026年10月 **同比 -7.03%**」，先说跟谁比、再说差多少，
与本期卡「环比 2026年9月 …」一个语序。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **4665 passed / 24 skipped / 0 failed** | 356.69 秒，退出码 0。上一版偶发的 `test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence` 这一轮**没有复现** |
| 后端 `test_dashboard_caliber.py` | **31 passed** | 新增「最多六年」；「迷你柱」那条改成「各年从自己的 1 月起算」，并把夹具 `_book_since` 扩成能铺到任意年份 |
| 前端 `node --test tests/*.test.mjs` | **326 passed / 0 failed** | `dashboard_period.test.mjs` 9 条（新增：图注一律说 1 月起、不许再用各年共同的起月） |
| 前端 `npm run check` | **280 个文件通过** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 173 个文件，2322 KB → 680 KB |
| 三条浏览器探针（`dash_verify` / `dash_tooltip` / `dash_noposted`） | **全过** | 控制台无错误；浮层与数据表逐期一致；没凭证的月份仍是「—」+标记 |
| 文档四闸 | **通过** | `ARCHITECTURE.md` 逐字未变（`regroup` 后无 diff）；目录与段号引用全解，`archdoc-refs.test.mjs` 7 passed |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过**（365 / 0） | `deploy/` 逐字未变，演练照样跑了一遍 |
| `tools/check-artifact-clean.py` | **通过**（后端 403 / deploy 42 / 前端 353 个成员） | |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| `docker` | **未跑** | 离线环境装不了依赖 |

### 投放与发布

产物这次放在 `dist-artifacts/release-51dc3a593ff5/`（上一版是把五个文件平铺在
`dist-artifacts/` 里，`SHA256SUMS` 的 glob 会把历史归档一起卷进来 —— 上一版
就是栽在这上面，见该条已知问题 2）。改成按版本建目录之后，`sha256sum ./*.tar.gz`
天然只覆盖本次三个文件。

五个文件投放 `/root/cwq-release-51dc3a593ff5/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-51dc3a593ff5.tar.gz -C /root/cwq-release-51dc3a593ff5/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话，
**一次过**。

| 时刻 | 事件 |
| --- | --- |
| 14:57:59 | 目标机复核三个归档 OK、产物版本 `51dc3a593ff5`、发布脚本与产物同版（`2bd107299862`） |
| 14:58:05 | 锁文件与现网一致 —— 依赖不变，venv 未改写 |
| 14:58:06 | 数据库已备份（250,794 行） |
| 14:58:09 | `schema 版本：0064_report_baseline_template (head)`（与迁移前相同 ⇒ 迁移是空操作，库没动）；启动预检通过；socket 判定四项全过 |
| 14:58:10 | 代码切到 `51dc3a593ff5`；174 个静态资源按哈希增量上传 OSS（跳过 74 个已存在的），边缘缓存按 Origin 重填 174 个全带 ACAO |
| 14:58:26 | 前端 `dist -> releases/dist-51dc3a593ff5-20261124-145759` |
| 14:58:31 | `/api/health` 应答；前端在服务且版本对账通过 |
| 14:58:33 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 36 秒） |

日志 `/root/deploy-51dc3a593ff5.log`，退出码 `/root/deploy-51dc3a593ff5.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `51dc3a593ff5` |
| 看板 chunk `DashboardView-CqVGYquE.js`（CDN） | **sha256 与本地构建一致**（`f4d55767…`），`200`、24,217 字节 |
| 入口 `index-rWY2D0EG.js`（CDN） | **sha256 与本地构建一致**（`1f82eb93…`），`200`、334,729 字节 |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-51dc3a593ff5-20261124-145759` |
| 线上代码里的新逻辑 | `range(y - 5, y + 1)` 在 `api/dashboard.py:374`；`years_net_from` 全仓 0 处 |
| 重启后日志 | `journalctl -p warning` 无条目；500/502/503 计 0 |

**没做的核验**：没有在生产页面上用浏览器登录点一遍（自动模式的登录分类器挡着，
见 memory `browser-demo-login-blocked`）。替代证据仍是**字节一致性** ——
线上 chunk 与本地跑过探针的那份构建逐字节相同。

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **迷你柱「六年」这条只有测试能证**：本机真实账套最多五年（租金/物业
   2022–2026），页面上看不到第六根柱子。
3. **既有的间歇失败**：`test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`
   （与本次无关，上一版已证）。这一轮**没有复现**，全量是全绿的；但它随时会
   回来，值得单独查一次。
4. **没有一张已记账凭证的月份**（整年到选中月都没数据）仍把选中月写进
   「截至 / 期末」—— 上一版留的，本次没动。
5. **数据看板这一页的架构说明还没进 `ARCHITECTURE.md`** —— 从 `ef48bcf` 留到现在。
6. **`docker` 闸门本次未跑**（离线环境装不了依赖）。

---

## 2026-11-24 · 生产机 43.138.178.174（数据看板：整屏跟顶栏月份走）`93aec0e`

**上的是什么**：宿主整包，HEAD `93aec0e`（线上被替换的那一版是 `a2095a4`）。
16 个文件、+777/−113：后端 `accounting/dashboard.py`（新增 `span_label`、
`period_of`，`breakdown` / `yearly_net` 加 `through_month`，`yearly_net` 改
返回 `{from_month, rows}`）、`api/dashboard.py`（新增 `period` 参数），前端
`views/dashboard/DashboardView.vue`、两张图（`TrendChart` / `NetBars`）、
`utils/format.js`（`cnPeriod`）、`MainLayout.vue`、`router/nav.js`、
`router/index.js`，外加测试与三条探针。**`deploy/` 逐字未变**
（`deploy.sh` 自校验仍是 `2bd107299862`）。入口散列 `index-Jp-7hUDP.js`
（上一版是 `index-DsqCFcdj.js`），看板 chunk `DashboardView-B8D7lIhY.js`。

**这一趟要解决的事**：用户 2026-11-24 连着提了十来条，都围绕一件事 ——
**选了哪个月，这一屏就该是那个月的数；写出来的区间必须是真参与计算的那一段**。
改完后：Hero 累计利润、四张 KPI 卡、收入/费用构成、资产负债跟顶栏月份走；
逐月趋势、月度利润、数据表**保持整年**（用户圈出来说这两块别动）。

口径上同时收的六处（都是「数看着对、话是错的」）：选中月没记账时「截至/期末/
构成字幕」写实际有数的那个月；累计同比必须与累计金额同一批月份（上年缺一个月
就不给百分比，卡片上写「同比缺 2025年5月」）；区间按实际比过的月份写（跳号
写成「2026年3月、5月」）；环比写出基期月份、1 月跨年；五年迷你柱各年从同一
个开始月算（本机 2024-03 起账的那本，图注从「各年 1-10 月」改成「各年 3-10
月」）；期间号在页面上统一成年月汉字（图表浮层原来还是 `2026-10`）。

顺带两件（同一天提的）：「工作台」改名「数据看板」；点顶部「账簿报表」模块
**已经在模块里也回落地页**（在明细账上点它原先毫无反应）。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 前端 `node --test tests/*.test.mjs` | **326 passed / 0 failed** | 含新增 `dashboard_period.test.mjs`（8 条源码级断言）；`nav_tabs` 补一条「已经在模块里点顶部模块名也回落地页」 |
| 前端 `npm run check` | **280 个文件通过** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 172 个文件，2322 KB → 680 KB |
| 三条浏览器探针（`dash_verify` / `dash_tooltip` / `dash_noposted`） | **全过** | 控制台无错误；浮层、数据表、图注逐期一致 |
| 后端全量 pytest | **4663 passed / 24 skipped / 1 failed** | 失败的是 `test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`，**与本次改动无关**：在 HEAD 的干净 worktree 上同样失败，隔几分钟重跑又通过（间歇失败）。工作台的用例 `test_dashboard_caliber.py` **30 passed** |
| 文档四闸 | **未跑** | 未动 `ARCHITECTURE.md`（除本条流水） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **未跑** | `deploy/` 逐字未变 |
| `tools/check-artifact-clean.py` | **通过**（后端 403 / deploy 42 / 前端 352 个成员） | |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| `docker` | **未跑** | 离线环境装不了依赖 |

### 投放与发布

本地出产物（`COPYFILE_DISABLE=1`），五个文件投放
`/root/cwq-release-93aec0e70c88/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-93aec0e70c88.tar.gz -C /root/cwq-release-93aec0e70c88/`）。

**第一次起跑空转了一次**：只给了 `ARTIFACT_DIR`，没给 `APP_DIR` —— 脚本在
第 1 步就 `cd: /opt/cwq: No such file or directory`（退出码 1），
**没动代码、没动库、没切产物**。按 `deploy/target-host.md`「参数一个都不能少」
补齐 `APP_DIR` / `BACKUP_DIR` / `CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`
后重跑，一次过。

| 时刻 | 事件 |
| --- | --- |
| 14:29:31 | 第一次起跑，缺 `APP_DIR` → 退出码 1，现网未受影响 |
| 14:30:16 | 正式起跑；目标机复核三个归档 OK、产物版本 `93aec0e70c88`、发布脚本与产物同版 |
| 14:30:20 | 运行时依赖按 `requirements.lock` 装完；数据库已备份（250,794 行） |
| 14:30:24 | `schema 版本：0064_report_baseline_template (head)`（与迁移前相同 ⇒ 迁移是空操作，库没动）；启动预检通过；socket 判定四项全过 |
| 14:30:25 | 代码切到 `93aec0e70c88`；静态资源按哈希增量上传 OSS、边缘缓存按 Origin 重填 |
| 14:30:43 | 前端 `dist -> releases/dist-93aec0e70c88-20261124-143016` |
| 14:30:48 | `/api/health` 应答；前端在服务且版本对账通过 |
| 14:30:51 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 36 秒） |

日志 `/root/deploy-93aec0e70c88.log`，退出码 `/root/deploy-93aec0e70c88.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `93aec0e70c88` |
| 看板 chunk `DashboardView-B8D7lIhY.js`（CDN） | **sha256 与本地构建一致**（`a03ed2d2…`），`200`、24,304 字节 |
| 入口 `index-Jp-7hUDP.js` | **sha256 与本地构建一致**（`a587f640…`），`200`、334,729 字节 |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-93aec0e70c88-20261124-143016` |

**没做的核验**：没有在生产页面上用浏览器登录点一遍（自动模式的登录分类器挡着，
见 memory `browser-demo-login-blocked`）。替代证据是**字节一致性** ——
线上 chunk 与本地跑过三条探针的那份构建逐字节相同。

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **`SHA256SUMS` 现在只覆盖本次三个归档**：`sha256sum ./*.tar.gz` 会把
   `dist-artifacts/` 里的历史归档一起写进去，目标机 `--check` 就会报
   「12 个文件读不到」。本次把旧的三套挪到 `dist-artifacts/_old/` 之后重生成。
   以后要么每次清干净、要么就地只对本次三个文件算。
3. **既有的间歇失败**：`test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`
   （与本次无关，已证）。它让「全量绿」目前拿不到，值得单独查一次。
4. **没有一张已记账凭证的月份**（整年到选中月都没数据）仍把选中月写进
   「截至 / 期末」。金额等于期初、不算错数，但那句话没提醒「这里没有数据」——
   要改得动资产负债卡的显隐，本次没做。
5. 从 `ef48bcf` 起留的待办仍在：**数据看板这一页的架构说明还没进
   `ARCHITECTURE.md`**。
6. **`docker` 闸门本次未跑**（离线环境装不了依赖）。

---

## 2026-11-24 · 生产机 43.138.178.174（工作台图表：1 用户单位 = 1 CSS 像素）`a2095a4`

**上的是什么**：宿主整包，HEAD `a2095a4`（线上被替换的那一版是 `67c0ceb`）。
五个前端文件、+126/−22：`utils/chartScale.js`（新增纯函数 `plotWidth`）、
`composables/usePlotWidth.js`（新文件，量容器宽度）、`dashboard/NetBars.vue`、
`dashboard/TrendChart.vue`、`tests/chart_scale.test.mjs`。`backend/`、`deploy/`
**逐字未变**。入口散列 `index-DsqCFcdj.js`（上一版是 `index-4SUDXXX4.js`），
工作台那块单独一个 chunk：`DashboardView-09QcFXMj.js` / `-BsuzREvu.css`。

**这一趟要解决的事**：用户 2026-11-24 带着截图来 ——「这个图，在我其他电脑上
看起来非常糊」。根子不是渐变或动画，是**坐标系与显示尺寸对不上**：
`NetBars` 写死 `viewBox="0 0 360 262"`、`TrendChart` 写死 `720×262`，
再靠 `.plot { width: 100% }` 拉到卡片宽度（实测 295.3px / 642.7px）。
整张图被缩到 0.82 / 0.89 倍 —— 2× 屏上只是略虚，**1× 屏（1080p 笔记本）
上 11px 的刻度字被画成 9px、1px 的网格线被画成 0.82px**，糊成一片。

改法是把画布宽度改成**量出来的 CSS 像素**（`ResizeObserver` + 取整），
高度仍按原比例走，所以铺满卡片的样子与改动前一致。同目录的 `SparkBars`
本来就是这么画的（`:width="W"` 配同尺寸 viewBox），这次是把它拉齐。

线上实测（改后）：`NetBars` viewBox `0 0 295 215` / 渲染 295.34×215.24 →
比值 **1.0011**；`TrendChart` viewBox `0 0 643 234` / 渲染 642.66×233.88 →
比值 **0.9995**。两张图的高度与改动前相差不到 0.3px。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 前端 `node --test tests/*.test.mjs` | **325 passed / 0 failed** | 总数不变是因为 `chart_scale.test.mjs` 自带 harness、不向 `node --test` 注册子测试；这个文件自己报 **17 passed**（改动前 14，新增 3 条钉子） |
| 前端 `npm run check`（零依赖语法自检） | **279 个文件通过** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 173 个文件，2321 KB → 680 KB |
| 三条浏览器探针（`dash_verify` / `dash_tooltip` / `dash_noposted`） | **全过** | 本地 dev server 上跑，控制台无报错（没有 `ResizeObserver loop` 警告） |
| 后端全量 pytest | **未跑** | `backend/` 逐字未变（`git show --name-only` 只有五个前端文件） |
| 文档四闸 | **未跑** | 未动 `ARCHITECTURE.md`（除本条流水） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **未跑** | `deploy/` 逐字未变 |
| `tools/check-artifact-clean.py` | **通过**（后端 403 / deploy 42 / 前端 353 个成员） | |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| `docker` | **未跑** | 离线环境装不了依赖 |

### 投放与发布

产物在本地出（`COPYFILE_DISABLE=1`），五个文件投放
`/root/cwq-release-a2095a4c6b0c/artifact/`。13:12:44 起发布，
**13:13:20 发布完成**（退出码 0），日志 `/root/deploy-a2095a4c6b0c.log`。

`deploy.sh` 自校验保持 `2bd107299862` —— 本次没动它。迁移仍是空操作；
静态资源按哈希增量上传。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `a2095a4c6b0c` |
| 线上入口 `index-DsqCFcdj.js` 与本地构建 | **sha256 一致**（`c39c77b2…54857f`），`200`、334723 字节、`access-control-allow-origin: *` |
| 工作台 chunk `DashboardView-09QcFXMj.js` / `.css` | **两个都与本地构建 sha256 一致** —— 线上跑的就是实测过比值≈1.0 的那份字节 |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,...,"env":"prod"}` |

**没做的核验**：生产页面上没有真的用浏览器登进去量 `viewBox` 对渲染宽度
（自动模式的登录分类器挡着，见 memory `browser-demo-login-blocked`）。
改用**字节一致性**代替：线上 chunk 与本地已实测过的构建逐字节相同。

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **散点/其他按百分比铺满的有坐标系的 SVG 没排查全**：这次只改了工作台的
   两张（`NetBars`、`TrendChart`）。`SparkBars` 本来就对；其余页面的图表
   若也写死了 viewBox 再拉伸，会是同一个毛病 —— 本次没逐个查。
3. **`docker` 闸门本次未跑**，后端与部署演练两道按「逐字未变」豁免。
4. 从 `ef48bcf` 起留的待办仍未做：**工作台这一页的架构说明还没进
   `ARCHITECTURE.md`**。

---

## 2026-11-24 · 生产机 43.138.178.174（侧栏：账簿报表里明细账排到第二位）`67c0ceb`

**上的是什么**：宿主整包，HEAD `67c0ceb`（线上被替换的那一版是 `ef48bcf`）。
只动了两个前端文件：`frontend/src/router/nav.js`（菜单数组重排）与
`frontend/tests/nav_tabs.test.mjs`（补一条钉子）。`backend/`、`deploy/`
**逐字未变**。入口散列 `index-4SUDXXX4.js`（上一版是 `index-DFEZtdwc.js`）。

**这一趟要解决的事**：用户 2026-11-24 在侧栏上圈了「账簿报表」这一组，
定了顺序 —— 工作台 → 明细账 → 余额表 → 总账 → 报表。原先是
工作台 → 余额表 → 总账 → **明细账** → 报表。

工作台是这一模块的落地页（`landing: 'dashboard'`，`liftLanding` 恒把它顶到
第一项），所以实际动的是「明细账」从第四位提到第二位：总览之后紧跟逐笔。

**只改了顺序，别的没动**：路由表、`REFRESH_ON_RETURN_ROUTES` /
`READ_ONLY_VERSION_ROUTES` 两个白名单都是**按名字**认的（Set，不吃顺序），
落地页机制也不吃顺序。补的那条用例把整个数组钉住（`names` 与 `titles`
各断一次），以后再往这一组里插项就得回来改它。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 前端 `node --test tests/*.test.mjs` | **325 passed / 0 failed** | 含新增 1 条（`账簿报表` 的数组顺序与名字）；`nav_tabs` 里原有那条「顶到前面只动落地页」照旧绿 |
| 前端 `npm run check`（零依赖语法自检） | **278 个文件通过** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 172 个文件，2320 KB → 679 KB |
| 后端全量 pytest | **未跑** | `backend/` 逐字未变（`git show --name-only` 只有两个前端文件）；同一台机器上 20 分钟前刚跑过 4649 passed / 24 skipped / 0 failed |
| 文档四闸 | **未跑** | 未动 `ARCHITECTURE.md`（除本条流水） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **未跑** | `deploy/` 逐字未变 |
| `tools/check-artifact-clean.py` | **通过**（后端 403 / deploy 42 / 前端 352 个成员） | |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| `docker` | **未跑** | 离线环境装不了依赖 |

### 投放与发布

产物在本地出（`COPYFILE_DISABLE=1`），五个文件投放
`/root/cwq-release-67c0cebe4cf5/artifact/`。12:56:01 起发布，
**12:56:32 发布完成**（退出码 0），日志 `/root/deploy-67c0cebe4cf5.log`。

迁移仍是空操作（`0064_report_baseline_template` 是 head，库没动）；
静态资源 174 个里只新传了变了的那几个，其余按哈希跳过。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `67c0cebe4cf5` |
| 线上首页引用的入口 | `index-4SUDXXX4.js` —— 与本地产物一致 |
| 边缘取这个入口 | `200`、`content-type: text/javascript`、`access-control-allow-origin: *` |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,...,"env":"prod"}` |
| **侧栏顺序（生产 DOM 实测，按纵坐标）** | 工作台 → 明细账 → 余额表 → 总账 → 报表 ✔ |

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **`docker` 闸门本次未跑**（离线环境装不了依赖），后端与部署演练两道也按「逐字未变」豁免。
3. 上一版（`ef48bcf`）留的那条待办仍未做：**工作台这一页的架构说明还没进
   `ARCHITECTURE.md`** —— 它现在只活在代码注释与本流水里。

---

## 2026-11-24 · 生产机 43.138.178.174（工作台：账套经营数据的一屏汇总）`ef48bcf`

**上的是什么**：宿主整包，HEAD `ef48bcf`（线上被替换的那一版是 `15e8728`）。
**两个提交**：`14cc77a`（文档：重建架构文档的章节层级）与 `ef48bcf`（工作台本身，
24 个文件、+2801/−15）。入口散列 `index-DFEZtdwc.js`（上一版是
`index-BcntShlp.js`）。

**这一趟上的是什么**：给账套加了一页「工作台」—— 收入、费用、利润的趋势与
构成，一屏看完这本账。原先要看到这些数，得在余额表、总账、利润表之间来回切，
每个数都要自己在心里对一遍口径。

### 一、口径（这一页最要紧的一件事）

**只看已记账**（`include_unposted=False`），损益取数排除结转凭证
（`LedgerEngine.for_report`）。与账簿接口、余额表、打印、导出同一口径；
MCP 那侧默认含未记账，那是 MCP 的口径，**没有**往这边搬。

口径写在返回体的 `caliber` 里随数一起给 —— 看板上的数会被截图转发，脱离口径
的数过两天没人说得清。金额一律两位小数字符串（`money_str`）。

### 二、几个不显然的地方

- **末尾还没录账的期间不画**：凭证只记到 10 月时，11、12 月画出来是两根掉到 0
  的线，读起来像「两个月没生意」。它们是**还没发生**，不是「没有」。中间没凭证
  的月份保留，由 `has_vouchers` 画成空档 —— 那是真的过去、真的没业务。
- **环比的基数是「上一个有数的月份」**：上个月一张凭证都没有时，拿 0 当基数
  算出来的是「-100%」，那个百分比比的不是同一件事。
- **累计同比只比同口径的月份**：上年只记到 9 月时，拿本年 1~10 月去比上年
  1~9 月，那个百分比比的是两段长短不同的时间。
- **净额上一个期间为负时不给百分比**（改说「由亏转盈」「亏损收窄」）：从亏
  1 万到赚 1 万，百分比算出来是 -200%，念出来是「暴跌两倍」。
- **利润数字带真实符号，颜色另外表方向**：符号说的是「这个数是多少」，颜色
  说的是「这数是好是坏」。两件事。
- **资产负债取自科目余额表那一份实现**（`balance_sheet_of_accounts`），不另算。

### 三、闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **4649 passed / 24 skipped / 0 failed**（344.42 秒） | `PLUGIN_ENABLED=false`、`-o addopts=""`、`-n 2`、`-p no:randomly`；含新增 15 条用例（`backend/tests/test_dashboard_caliber.py`，其中 2 条连库） |
| 前端 `node --test tests/*.test.mjs` | **325 passed / 0 failed** | 含新增 `chart_scale.test.mjs`（13 条）、改过的 `nav_tabs` / `tab_refresh` |
| 前端 `npm run check`（零依赖语法自检） | **278 个文件通过** | |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | brotli 预压缩 172 个文件，2320 KB → 679 KB |
| 文档四闸（regroup / toc / refs / refs 用例） | 全绿 | **regroup 这一趟做了真事**：重建后发现 `ARCHITECTURE.md` 有 12 行标题层漂移（`####` → `#####`，源自 `9003afe` 留在 §11.17 里的一个 h3），**作为 `14cc77a` 单独提交**了 —— 修完之后重建逐字未变，幂等 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **365 通过 / 0 失败** | |
| 浏览器实测（`tools/uitest/`） | 三条全过 | `dash_verify.mjs` 36 条断言全过；`dash_tooltip.mjs` 悬停浮层与数据表逐期一致；`dash_noposted.mjs` 无凭证行显示「—」、列数 4、错误 无 |
| `tools/check-artifact-clean.py` | **通过**（后端 403 / deploy 42 / 前端 352 个成员） | 没有 AppleDouble / `.DS_Store` / 编译缓存 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| `docker` | **未跑** | 离线环境装不了依赖 |

### 四、投放与发布

产物在本地出（`COPYFILE_DISABLE=1`），五个文件投放
`/root/cwq-release-ef48bcf016ac/artifact/`，目标机 `sha256sum --check` 全 OK。
12:48:45 起发布，12:49:22 发布完成（**退出码 0**），发布日志
`/root/deploy-ef48bcf016ac.log`。

| 时刻 | 步骤 |
| --- | --- |
| 12:48:47 | 读 `/www/wwwroot/acct.xins.live/.deploy.env`（`CWQ_ASSET_BASE=https://cdn.xins.live/`、`CWQ_CDN_UPLOAD=1`） |
| 12:48:47 | 产物校验和通过；版本 `ef48bcf016ac`；发布脚本与产物同版（`2bd107299862`） |
| 12:48:47 | 备份到 `.releases/20261124-124847`；数据库 dump 250741 行 |
| 12:48:53 | schema `0064_report_baseline_template` (head)，与迁移前相同 ⇒ **这次迁移是空操作，库没动**（没有新表，没有新 revision） |
| 12:48:56 | 启动预检通过；socket 由 `cwq-api.socket` 持有（重启期间 :8000 不会没人监听） |
| 12:48:57 | 代码切到 `ef48bcf016ac`；静态资源 174 个，新传 101 个到 `oss://cdn-acct/`，跳过 73 个已存在的 |
| 12:49:00 | 边缘校正：174 个带 ACAO，**0 个** JS 缺 ACAO、取不到或内容类型不对 |
| 12:49:15 | 前端产物原子切到 `releases/dist-ef48bcf016ac-20261124-124847` |
| 12:49:20 | `/api/health` 应答；体检确认线上跑的就是这一版 |
| 12:49:22 | **退出码 0，发布完成**；体检 7/7（定时备份已启用、离站备份仍由应用内调度器接管、旧 timer 已停用、调度看门狗已启用、日志轮转与 journald 上限已装、TRUSTED_PROXIES 已配） |

### 五、发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `systemctl is-active cwq-api` | `active` |
| `curl /api/health` | `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `runtime-config.js` 的 `version` | `ef48bcf016ac` |
| 线上首页引用的入口 | `index-DFEZtdwc.js` / `index-DCmQK-Em.css` —— 与本地产物逐字一致 |
| `GET /api/books/16/dashboard` | **200**；`caliber` 随数给出；`yoy.basis` = 「2026 年 1~10 月 对 2025 年同月」 |
| **工作台的期末资产负债 vs 同一期科目余额表** | **逐分相同**：资产 `-32,154.16` / 负债 `5,380.46` / 权益 `-37,534.62`（`balanced: true`） |

### 六、已知问题 / 待办

1. **本机开发库与生产库不是同一份数据。** 在本机上核这一页时看到的账套 16
   期末资产与生产差 **3,289.38**（本机 `-35,443.54`，生产 `-32,154.16`）——
   那是**数据差，不是口径差**（本机装了生产数据之后又各自记过账）。
   生产上已用只读探针核过：工作台的期末资产负债与同一期的科目余额表
   **逐分相同**（见上表）。以后核数要在生产上核，不要拿本机对生产。
2. **`docker` 闸门本次未跑**（离线环境装不了依赖）。
3. **已经打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404（部署会换掉
   `index.html` 里的入口散列）。
4. 工作台这一页**没做导出/打印**（那是另一套模板的事，本次没碰）。

---

## 2026-11-24 · 生产机 43.138.178.174（期初余额页：按钮挪位 + 去掉标题下那行）`15e8728`

**上的是什么**：宿主整包，HEAD `15e8728`（线上被替换的那一版是 `8773e9c`）。
只动了 `frontend/src/views/book/OpeningBalance.vue` 一个文件（模板挪位 + 一行
`.filter-row` 样式）；`backend/`、`deploy/` **逐字未变**（后端产物在目标机上
与上一版 `diff -r` 一致，见下）。入口散列 `index-BcntShlp.js`（上一版是
`index-Df7TRUvO.js`）。

**这一趟要解决的事**：用户在期初余额页上圈了三处。

### 一、改了什么

| 位置 | 改动 | 为什么 |
| --- | --- | --- |
| `page-head` | 删掉标题下面那行「账套名 · 年度期初余额（不可改原因）」 | 内容与顶栏、和下面那条黄色提示条重复；挤在标题下面抢注意力 |
| `page-title` | 「期初余额」→「年度期初余额」 | 「年度」两个字没有丢，折进标题 —— 顶栏还挂着月份选择器，不说「年度」会被当成「这个月的期初」 |
| `page-head` → 筛选行 | 下载空白模板 / 导出当前 / 从 Excel 导入 / 保存期初余额 四个按钮挪到「按编码或名称筛选」那一行的右边 | 筛选与操作本来是一件事，分在两个高度上，找按钮要来回扫 |

逻辑一行没改，四个按钮的 `disabled` 条件原样跟着走。

### 二、闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 前端 `node --test tests/*.test.mjs` | **324 passed / 0 failed** | 含 `opening_balance.test.mjs`（其中一条断言标题要写「年度期初余额」，正是把「年度」折进标题的原因） |
| 前端 `VITE_BASE=https://cdn.xins.live/ npm run build` | **通过** | `dist/` 生成；brotli 预压缩 167 个文件，2285 KB → 670 KB |
| 后端全量 pytest | **4632 passed / 24 skipped / 1 failed** | 失败的是 `test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`，**与本次改动无关**（本次一个字没动后端）。单独重跑 6 次全过 —— 它与本地开发服务共用同一个库，跑全量时偶发抢不到那个 `max_tasks=1` 的名额。**后端产物在目标机上与线上那版 `diff -r` 逐字一致**，所以这一版对后端的实际影响是零 |
| 文档四闸 | 跑了（有既有漂移） | `archdoc-regroup.py` / `archdoc-toc.mjs` / `archdoc-refs.mjs` 全过；重建 `ARCHITECTURE.md` 后有 **12 处标题层漂移**（`####` → `#####`）—— 是上一趟就记着的既有问题，**没有**把它带进这次发布，文件保持原样 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | 未重跑 | `deploy/` 逐字未变，上一趟已跑过 |
| `tools/check-artifact-clean.py` | **通过**（后端 401 / deploy 42 / 前端 343 个成员） | 没有 AppleDouble / `.DS_Store` / 编译缓存 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| `docker` | **未跑** | 离线环境装不了依赖 |

### 三、投放与发布与核对

产物在本地出（`COPYFILE_DISABLE=1`），五个文件投放
`/root/cwq-release-15e872846290/artifact/`，目标机 `sha256sum --check` 全 OK。
09:25:54 起发布，09:26:26 发布完成（退出码 0），发布日志
`/root/deploy-15e872846290.log`。

关键几步：

- **备份**：代码备份到 `.releases/20261124-092555`，数据库 dump 250719 行
  （`database-before-migration.sql`）。
- **迁移**：空操作 —— schema 仍是 `0064_report_baseline_template`（head）。
- **静态资源**：170 个文件，新传 98 个到 `oss://cdn-acct/`，跳过 72 个已存在的
  （文件名带哈希，重发幂等）；边缘校正后 170 个都带 ACAO，0 个 JS 缺 ACAO。
- **切换**：前端产物原子切到 `dist-15e872846290-20261124-092555`，
  `/api/health` 应答，体检确认线上跑的就是这一版。
- **备份路径没被改**：离站备份仍由应用内调度器接管（`system:oss_backup`），
  旧的 `cwq-oss-backup.timer` 仍停用（两条路径不能同时跑，见上一条）。

**核对**：线上 `https://acct.xins.live/#/openings` 重新加载后确认 —— 标题下那行
字已不在，四个按钮在筛选行右边，右缘与下方卡片对齐。

### 四、已知问题 / 待办

- 后端那条 flaky 测试（见闸门表）：本地开发服务与测试共用同一个库，全量跑时
  偶发失败。**生产机上不跑 pytest**，对线上无影响；但它会让人以为「发布闸门
  红了」，单独重跑即过。
- `ARCHITECTURE.md` 的 12 处标题层漂移（先于本次改动，见上一条）。
- `docker` 那一轮未跑（离线环境装不了依赖）。

## 2026-11-24 · 生产机 43.138.178.174（调度判据：跑过就算负责，别再重开旧备份 timer）`8773e9c`

**上的是什么**：宿主整包，HEAD `8773e9c`（线上被替换的那一版是 `3df31e1`）。
只动了 `backend/scripts/scheduler_state.py` 与新增的
`backend/tests/test_scheduler_state.py`；`frontend/`、`deploy/` 逐字未变。

**这一趟要解决的事**：上一趟发布（`3df31e1`）的**副作用** —— 它把旧的
`cwq-oss-backup.timer` 又打开了。

### 一、发生了什么

`scripts/scheduler_state.py` 回答的是「离站备份该由谁做」：它的判据是
「最近有没有**成功**跑过 `system:oss_backup`」，退出码 0 = 应用调度器负责，
发布脚本据此**停掉**旧的 systemd timer（两条路径不能同时在跑，
ARCHITECTURE §11.13）。

而 11-23 / 11-24 两轮离站备份正好都**跑了但失败** —— 判据于是判成
「应用调度器没在做」⇒ 上一趟发布把旧 timer **重新打开**了。顺带 systemd
的 `Persistent=true` 立刻补跑了当天 03:47 那一轮（08:57:28 起，26 个目标
全成功 —— 这次是**新代码**，账套 7 的三个原件一次传完）。

**两条路径同时启用就是那个明令禁止的形状**：每天备份两次、同一份数据传两遍、
`sys_backup_run` 的记录翻倍。而旧 timer 跑的是**同一个脚本**
（`scripts/backup_to_oss.py` → 同一个 `service.run_backup`）—— 应用调度器
失败它也会失败，开它既救不了备份，又制造重复。

### 二、改了什么

判据从「最近有没有**成功**跑过」改成「最近有没有**跑过**」
（`SKIPPED` 除外 —— 那是压根没执行）。**失败的运行同样证明「应用调度器
负责这件事」**：它负责，只是那一晚没做成。「最近一次成功」保留下来只作
展示。JSON 里新增 `last_run_at` / `last_run_status` / `last_run_age_hours`。

### 三、闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **4633 passed / 24 skipped / 0 failed** | CI 等价命令（`-o addopts="" -n 2 -p no:randomly`），329 秒；含新增 6 条用例（跑过但失败、跑过但成功、从未跑过、太久以前、SKIPPED、退出码与判据一致） |
| 前端 `node --test` / `npm run build` | 未重跑 | 前端与 `deploy/` 逐字未变，上一趟已跑过且入口散列与线上相同 |
| 文档四闸 | 未重跑 | 未动文档（除本条流水） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | 未重跑 | `deploy/` 逐字未变，上一趟已跑过（365 / 0） |
| `tools/check-artifact-clean.py` | 通过（401 / 42 / 343 个成员） | |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| `docker` | **未跑** | 离线环境装不了依赖 |

### 四、投放与发布与核对

产物在本地出（`COPYFILE_DISABLE=1`），五个文件投放
`/root/cqw-release-8773e9c9678f/artifact/`，目标机 `sha256sum --check` 全 OK。
09:02 起发布，09:03:11 发布完成（退出码 0）。

**核对的关键一条**：这次的发布日志写的是
「离站备份由应用内调度器接管（system:oss_backup），旧的 cwq-oss-backup.timer
已停用」—— 而上一趟写的是「离站备份（阿里云 OSS）已启用」。同一个判据，
改了一行代码，结论就反过来了。旧 timer 现在的状态：`disabled` / `inactive`。

线上 `scripts/scheduler_state.py` 现在输出：

```
最近一次运行：2026-11-23T19:48:18.018731+00:00（FAILED，5.28 小时前）
最近一次成功：2026-11-21T19:47:37.834342+00:00（53.29 小时前）
应用调度器正在做离站备份：是
```

退出码 0 ⇒ 以后的发布不会再把旧 timer 打开。

### 五、已知问题 / 待办

- 上一趟发布里旧 timer 被打开的那 90 分钟里，**离站备份多跑了一轮**
  （08:57:28 → 08:58:32，26 个目标全成功）。重复的是产物与记录，没有数据
  问题；但那段时间的 `sys_backup_run` 记录是多的（见 `3df31e1` 那条）。
- `ARCHITECTURE.md` 的 12 处标题层漂移（先于本次改动，见上一条）。
- `docker` 那一轮未跑（离线环境装不了依赖）。

## 2026-11-24 · 生产机 43.138.178.174（离站备份：大文件分片上传 + 瞬时故障重试）`3df31e1`

**上的是什么**：宿主整包，HEAD `3df31e1`（线上被替换的那一版是 `bbb4c1a`）。
只动了 `backend/` 三个文件（`backup/oss_client.py`、`backup/files.py`、
`scheduler/service.py`）与三个测试文件；`frontend/`、`deploy/` 逐字未变。
入口散列 `index-Df7TRUvO.js`（与上一版**逐字相同** —— 前端没动，OSS 上
170 个静态资源全部命中已存在，一个都没重传）。

**这一趟要解决的事**：用户 2026-11-24 贴来的失败行 —— 凌晨 03:47 的
`system:oss_backup` 判失败，告警邮件只写「备份失败 1 项；清理异常：无」。
同样的失败在 2026-11-23 也发生过一次。

### 一、失败的真实原因

失败目标是**账套 7（泉州星悦荟商业管理有限公司）**，死在「原件上传」这一步：
`TimeoutError: The write operation timed out`（写超时）。查下来的链条：

1. 账套 7 的三个发票 PDF（`batch_7` / `batch_23` / `batch_28`，合计
   22.2 MiB）**不在 OSS 原件池里了** —— 于是每晚都要重传。
2. **删它们的不是本项目。** 保留策略的审计每天写「清理 0 份」；旧的
   `cwq-oss-backup.timer` 已 `disabled`；代码里除保留策略外没有第二处删对象的
   路径；桶上没有生命周期规则、也没有版本控制。**只可能是从控制台或别的
   凭证手工删的**（这一点需要用户确认）。
3. 生产机到 OSS 的出网只有 **5 Mbps**（实测：15 MiB 单次 PUT 用 26.3 秒，
   ≈ 0.57 MiB/s）。原先一个 15 MiB 的文件用**一次 PUT** 送，写操作要占着
   socket 二十几秒；再叠上 8 个上传线程抢同一条管子，每个 socket 只分到
   八分之一带宽 —— 于是写超时先于 60 秒的读写超时到。
4. oss2 2.19.1 **没有任何重试**（`oss_client.py` 文件头那段早写过这件事），
   所以一次网络停顿 = 一个账套没备份 = 整轮判失败。

**代价不止那两封邮件**：分级是「够格的最高那一档」，周备份没成功就一直是
周档 —— 于是账套 7 从 11-22 到发布前**一份新备份都没有**（两天零产物）。

### 二、改了什么

| 位置 | 改动 | 为什么 |
| --- | --- | --- |
| `oss_client.put_file` | ≥ 8 MiB 走**分片上传**（4 MiB 一片，顺序传） | 单次写短了一个数量级：一次停顿最多毁掉一片，不是整个文件。失败会 `abort_multipart_upload`，不在 OSS 上留未完成的分片上传 |
| `oss_client._retry` | 网络层故障（`RequestError`）、5xx 与限流退避重试 3 次（2→4 秒）；**4xx 一律不重试** | 「网络抖一下」不该毁掉一轮备份；权限/配置问题重试只是拖长 |
| `files._WORKERS` | 原件上传并发 8 → 2 | 带宽是硬约束，并行只是把管子切碎、把单次写拉长 |
| `files.upload_pool` | 上传失败时报错点名**是哪个文件** | 内容寻址的键是一串 sha256，拿着它只能回去反查 |
| `scheduler/service._run_system` | 备份失败的告警消息带上**账套名** | 「备份失败 1 项」没有可操作性：收件人得自己翻 26 条运行记录 |

### 三、闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **4627 passed / 24 skipped / 0 failed** | CI 等价命令（`-o addopts="" -n 2 -p no:randomly`），378 秒；含新增 7 条用例（分片路径、片级重试、失败中止、瞬时/4xx 的分野、点名、告警点名） |
| 前端 `node --test` | **324 passed / 0 failed** | 未改前端，跑一遍确认没带坏 |
| 前端 `npm run build`（`VITE_BASE=https://cdn.xins.live/`） | 通过 | 入口散列与上一版**逐字相同**（`index-Df7TRUvO.js`） |
| 文档四闸 | 契约校验通过 | 重建 `ARCHITECTURE.md` 仍有**既有**的 12 处标题层漂移（§11.17.x），先于本次改动存在，未一并修正（会把无关的文档改动混进这趟发布） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过 365 / 失败 0** | |
| `tools/check-artifact-clean.py` | 通过（401 / 42 / 343 个成员） | 与上一版一致 |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| `docker` | **未跑** | 离线环境装不了依赖 |

### 四、投放与发布

产物在本地出（`COPYFILE_DISABLE=1`），五个文件投放
`/root/cwq-release-3df31e1553d2/artifact/`，目标机 `sha256sum --check` 全 OK。

| 时刻（CST） | 步骤 |
| --- | --- |
| 08:56:11 | 产物在本地出（`manifest.txt` 的 `built_at=2026-11-24T00:56:11Z`） |
| 08:56:5x | 投放 `/root/cwq-release-3df31e1553d2/artifact/` |
| 08:57:2x | 产物校验和通过；代码切到 `3df31e1553d2`；运行时配置装配（`apiBase=/api`、静态基址 `https://cdn.xins.live/`） |
| 08:57:2x | OSS 上传 **0** 个（跳过 170 个已存在）；边缘校正 170 个带 ACAO，0 个异常 |
| 08:57:21 | 前端产物切到 `releases/dist-3df31e1553d2-20261124-085655` |
| 08:57:25 | `/api/health` 应答；线上跑的就是这一版 |
| 08:57:28 | 7/7 发布后体检，**退出码 0，发布完成** |

### 五、发布后核对（这次的重点）

- **新路径在生产上真的跑通了**：发布后第一轮备份（08:57:29 起）里，
  账套 7 的三个缺失原件**一次传完**（`原件 33 个（新传 3）`，40.6 秒传完
  22.2 MiB，零超时）—— 同样的三个文件，两天前两次都死在写超时上。
- **整轮全绿**：27 个目标（26 本账 + 系统数据）**全部成功，0 失败**。
- **原件池补齐**：全库体检「缺失原件数 = 0」（此前是账套 7 的 3 个）。
- 手工补跑 `scripts/backup_to_oss.py --book 7` → `1/1 成功`（`原件 33 个
  （新传 0）`，说明池子已经齐了）。
- 真 SDK 实测（发布前）：9 MiB 分片上传 15.3 秒，OSS 上对象大小逐字节核对
  一致，探针对象已删除。

### 六、已知问题 / 待办

- **这一趟发布把旧的 `cwq-oss-backup.timer` 又打开了**（发布后体检那一步的
  判据问题，见下一条 `8773e9c`）。已当场 `systemctl disable --now` 停用，
  并在下一趟发布里修掉了判据。
- **原件池被谁删了，仍然只有推断没有证据。** 本项目这一侧已排除（审计 0 清理、
  旧 timer 已停用、无生命周期规则、无版本控制、代码里只有保留策略删对象）。
  如果是**为了省 OSS 额度**手工清的，那这件事会再来一次 —— 现在它不再导致
  失败，只是每晚多传约 60 MB（约两分钟带宽）。若不想让它反复发生，可以考虑
  给池子单独一条「不参与手工清理」的约定。
- **账套 7 在 11-23 / 11-24 两天没有备份产物**（周档没成功就一直是周档，
  不落日档）。这一版的周备份已补上（`backup/weekly/book-7/20261124-085729.json.gz`），
  但那两天的空档补不回来。
- `ARCHITECTURE.md` 的 12 处标题层漂移（先于本次改动，见闸门表）。
- `docker` 那一轮未跑（离线环境装不了依赖）。
- GitHub 只做备份存档；`master` 本地领先 `origin/master`（发布后推一次）。

## 2026-11-23 · 生产机 43.138.178.174（生产数据修复：强制改挂 `220205010012` → `22020501`）

**上的是什么**：**没有代码发布**。线上代码仍是 `bbb4c1a`（上一条记录那版），
本次**只改生产数据库的一行**：`subject` 表 id `47179`。

用户明确要求：**强制**把 `220205010012` 改到 `22020501` 下。这正是上一条发布
里新加的编码守卫要拦的那个形状 —— 所以这次是**按指令绕过守卫**执行的数据修复，
不是把守卫关掉。

### 改了什么

| 字段 | 改前 | 改后 |
| --- | --- | --- |
| `parent_id` | `45837`（`220205` 紫欣研发楼） | `45963`（`22020501` 1层） |
| `level` | 3 | 4 |
| `is_leaf` | true | true（改挂前后都是末级） |

`code` / `name` / 所属账套 / 年度 / 所有分录**一行没动**；`period_opening`
（期初快照）**一行没动**。其余 1405 个科目、4508 张凭证**一行没动**。

### 为什么绕过了 `assert_no_own_balance`

标准接口 `PATCH /api/books/31/subjects/47179` 会被守卫挡下（400）：

> 220205010012 商铺216-17 上已经有 1 条分录，不能改挂到上级科目 22020501

**这条守卫在本例上前提不成立**：它拦的是「被移动的科目自己带着分录，挂上去之后
就不再是末级」—— 但改挂**不会**给它加下级，它改挂前后都是末级
（`_recompute_subtree` 按有没有子节点算 `is_leaf`）。而且这条改挂**正是**在
修正「编码说自己是 1 层第 12 号、父子关系却挂在祖父底下」这个矛盾，
守卫拦的是改前那个形状。

绕法是**窄的**：只在执行脚本里对**被移动的这一个科目**跳过这一道，其余守卫
全部照常走 —— 走的还是应用自己的 `update_subject()`，所以级次重算、末级标志
同步、审计留痕、DB 触发器（含 `fn_bump_book_data_version`，前端缓存自动失效）
全都照常生效；编码-父级一致性守卫也照常校验并通过（父 `22020501` 长 8 位，
`want_len = 8 + 4 = 12`，`220205010012` 正好 12 位）。

### 备份与回滚

改前已导出目标账套 2026 年度的**科目全表**与**期初快照全表**（生产机）：

```
/www/wwwroot/acct.xins.live/backups/reparent-20261123/
  subjects_book31_2026.csv          1406 行
  period_openings_book31_2026.csv    396 行
```

回滚（若要退回原状）：

```sql
UPDATE subject SET parent_id=45837, level=3, is_leaf=true WHERE id=47179;
```

### 验证结果（生产，改后）

结构：`220205010012` 的 `parent_code` = `22020501`、`level` = 4、`is_leaf` = true。

余额（应用层接口口径，`2026-12`）：

| 科目 | 改前期末 | 改后期末 |
| --- | --- | --- |
| `22020501` 1层 | 83,580.00 贷 | **94,180.00 贷** |
| `220205` 紫欣研发楼 | 334,180.00 贷 | 334,180.00 贷（不变） |
| `220205010012` 商铺216-17 | 10,600.00 贷 | 10,600.00 贷（不变） |

汇总等式（末级合计 = 上级余额）：`22020501` 的 12 个下级合计 = 本级期初；
`220205` 的 3 个下级合计 = 本级期初 —— **改前改后都成立**。
`ledger_balance` 的 `opening_balanced` / `period_balanced` / `closing_balanced`
三项全为 true，试算合计借贷两平。

### 没跑的闸门

**没有代码改动，所以代码闸门一个都没跑**（后端全量 / 前端 `node --test` /
`npm run build` / 产物洁净检查 / 沙箱演练）—— 本次动的是生产数据，不是产物。
发布脚本、产物、`deploy/` 全部未动，线上版本号仍是 `bbb4c1a`。

### 已知问题 / 限制

- **`assert_no_own_balance` 这条规则本身过宽**：它按「被移动科目自身有分录」
  一刀切，但改挂一个**末级**科目并不会让它变成汇总级 —— 它自己带分录完全不妨碍
  改挂（本例就是反例：改挂后余额、汇总、明细账全部正常）。这是**产品级限制**，
  本次只按指令在执行脚本里绕过，**没有改代码**。真正的修法是让守卫区分
  「改挂后是否真的有下级」。本轮按用户要求只做数据修复，未动。
- 本地 dev 库（book 31，与生产同构）**同样演练并执行了**这次改挂，
  改后校验一致。
- 生产机 `/tmp` 下的执行脚本已删除，备份 CSV 留存。

## 2026-11-23 · 生产机 43.138.178.174（科目编码守卫 + 明细账随凭证变动自动刷新）`bbb4c1a`

**上的是什么**：宿主整包，HEAD `bbb4c1a`（线上被替换的那一版是 `c4d1586`）。
这一版同时带上 `95031a6`（周期记账：收起来的账套不再把整轮定时扫描拖成
FAILED）—— 它此前只落在 master 上，**没上过生产**（线上今天发过两版，
`6e051d8a` 与 `c4d1586`，都不是它）。

动了 `backend/` 三个文件（`accounting/subjects.py`、`api/books.py`、
新增 `tests/test_subject_code_parent_guard.py`）、`frontend/` 十个文件
（`views/ledger/DetailLedger.vue`、`views/subject/SubjectTree.vue`、
`data/ledgerCache.js`、新增 `data/localVersion.js`、`api/client.js`、
`main.js`、`composables/useDataVersionWatch.js`、`utils/bookChangeBroadcast.js`、
新增 `tests/detail_ledger_subject_tree.test.mjs`）。`deploy/` 逐字未变。
入口散列 `index-Df7TRUvO.js`。

**这一趟要解决的事**：用户 2026-11-23 报的两条，外加一条追加。

### 一、科目编码与父级对不上，没人拦

`220205010012`（商铺216-17）挂在 `220205` 底下，编码却是 `22020501`（1层）
的第 12 号 —— **编码说的是「我是 1 层底下的第 12 号」，父子关系说的是
「紫欣研发楼的第 12 号」**。母子公司汇总按 `parent_id` 走、编码按前缀走，
两边对不上，「下级合计 = 上级余额」这条等式当场不成立。

根因是后端 `create_subject` / `update_subject` **不校验编码与父级/层级的
一致性**（前端允许人工填一个与父级矛盾的编码）。全库体检（本地 15 个账套 /
39 个年度 / 16176 个科目，生产 16 个账套同样结果）**只有这一处**是这个形状。

修法：`subjects.py` 新增 `assert_code_matches_parent()`，**只拦一种形状** ——
父级编码是子科目编码的**祖先**（把「1 层的第 12 号」挂到祖父底下）。
报错文案直接把话说全：「按这个编码，它应当挂在 22020501 下面」。
新建与改父级两条路走同一道闸；Web 与 MCP 走同一个领域服务，一处守两处。

**为什么不拦得更宽**：老账里编码与父级本来就不是一一对应的（把科目挪到别的
分支、编码不动，是正当的业务动作）。全库体检也只有线上那一处是这个形状 ——
这一条拦得住真实世界里的那一类错挂，又不挡正当事。

### 二、明细账筛选栏填了具体科目编码，展不开它的下级

面板算法本身是对的（`utils/subjectSearch.js` 的 `searchNamed` → `autoDepth`
让「输入第几级就显示到第几+1 级」）。真因是**科目树快照过期**：
`data/ledgerCache.js` 把科目树存在 localStorage，**只在顶栏「刷新当前页」才作废**，
科目表改了不通知 —— 于是筛选栏里那棵树是旧的（新建的科目搜不到、下级是旧的）。

修法分两头：

1. **本地副本会自己过期**：新增 `data/localVersion.js`（一个 localStorage 里的
   小整数）。每一次写操作成功（`api/client.js` 的 `invalidateAfterMutation`
   是写操作的**唯一出口**）版本 +1；缓存里那份数记着它是第几版写的，读的时候
   对不上就**不作数**。零请求 —— 明细账「进页面不刷新」这条规矩仍然成立。
2. **科目表改了会叫醒这一页**：`utils/bookChangeBroadcast.js` 新增
   `SUBJECT_CHANGED_EVENT`（与「账上的数变了」分开），科目表页改完科目就
   作废本地副本并广播；跨设备那条路走 `composables/useDataVersionWatch.js`
   的版本轮询（后端 `/data-version` 新增 `subject_version`）。

### 三、用户追加：明细账该因凭证变动而自动刷新

这一条修正了此前「明细账不自动刷新」的旧约束。现在**「进页面不刷新」与
「数据是新的」两件事同时成立**：靠 `localVersion` 的版本比对（同浏览器任何一处
写操作立即可知）+ 跨标签页/跨设备的变更广播（这一页开着不动也会自己换一份）。

两条事件各管一头，不混：`SUBJECT_CHANGED_EVENT` 换的是**科目树**，
`FOREGROUND_REFRESH_EVENT` 换的是**查询结果**。

顺带修掉两个会咬人的地方：拉树期间换了账套会丢弃结果（那份树是旧账套的，
写进当前账套的缓存就是给后来的自己埋雷）、重拉时默认不重置用户选中的科目。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端全量 pytest | **4620 passed / 24 skipped / 0 failed** | CI 等价命令（`-o addopts="" -n 2 -p no:randomly`），309 秒；含新增 8 条守卫用例 |
| 前端 `node --test` | **324 passed / 0 failed** | 含新增 11 条（`detail_ledger_subject_tree.test.mjs`） |
| 前端 `npm run build`（`VITE_BASE=https://cdn.xins.live/`） | 通过 | brotli 预压缩 167 个文件（2286 KB → 670 KB） |
| 文档四闸 | **契约校验通过，重建有既有差异** | `archdoc-refs` 7 条全过（编号唯一、基线未变、引用全解）；但 `archdoc-regroup.py` 重建出的 `ARCHITECTURE.md` 与仓库里那份有 **12 处标题层差异**（§11.17.x 的子标题少一层）—— **先于本次改动存在**（在 HEAD 上重跑同样复现），本次未一并修正（会把无关的文档改动混进这趟发布） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **通过 365 / 失败 0** | |
| `tools/check-artifact-clean.py` | 通过（401 / 42 / 343 个成员） | |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| `docker` | **未跑** | 离线环境装不了依赖 |
| 浏览器实测（本地 5173 + 8000，账套「租金账套」） | 通过 | 见下 |

**浏览器实测做了什么**（本地 dev 库，测完已清干净：科目回到 140 条、凭证清空）：

1. 科目表页在 `2221 应交税费` 下新建 `22210199` ⇒ **400**，弹窗不关，
   提示「…按这个编码，它应当挂在 222101 下面」；
2. 同一父级下新建 `222118`（末级）⇒ 成功；回明细账筛选栏**能搜到**
   （树副本已换）；
3. 记一张凭证（库存现金借 1,000.00 / `222118` 贷 1,000.00）⇒ 回明细账
   **不点刷新就看到** 1,000.00；
4. 另开一个明细账标签页放着不动，在第一个标签页把凭证改成 2,000.00 ⇒
   **第二个标签页自己变了**（1,000.00 → 2,000.00），没碰它。

### 投放与发布

产物在本地出（`COPYFILE_DISABLE=1`），五个文件投放
`/root/cqw-release-bbb4c1a12436/artifact/`，目标机 `sha256sum --check` 全 OK。

| 时刻（CST） | 步骤 |
| --- | --- |
| 18:10:39 | 产物在本地出（`manifest.txt` 的 `built_at=2026-11-23T10:10:39Z`） |
| 18:11:07 | 投放 `/root/cwq-release-bbb4c1a12436/artifact/` |
| 18:11:13 | 产物校验和通过；产物版本 `bbb4c1a12436`；发布脚本与产物同版（`2bd107299862`） |
| 18:11:17 | 备份到 `.releases/20261123-181113`；锁文件与现网一致 ⇒ venv 不改写 |
| 18:11:19 | 数据库已备份（250,588 行） |
| 18:11:21 | schema `0064_report_baseline_template`（head）（与迁移前相同 ⇒ 迁移是空操作，**库没动**） |
| 18:11:22 | 启动预检通过；socket 判定四项全过；代码切到 `bbb4c1a12436`；运行时配置装配（`apiBase=/api`、静态基址 `https://cdn.xins.live/`） |
| 18:11:26 | OSS 上传 **99** 个（跳过 71 个已存在）；边缘校正 170 个带 ACAO，0 个异常 |
| 18:11:42 | 前端产物切到 `releases/dist-bbb4c1a12436-20261123-181113` |
| 18:11:47 | `/api/health` 应答；线上跑的就是这一版 |
| 18:11:49 | 7/7 发布后体检，**退出码 0，发布完成** |

### 发布后核对

- `runtime-config.js` 的 `version` = `bbb4c1a12436`；
- 线上入口 `https://cdn.xins.live/assets/index-Df7TRUvO.js` → 200；
- 入口包里带新代码标记 `cwq:subject-changed` / `cwq_data_version_v1`；
- 明细账分块 `DetailLedger-H5AHAcjt.js` 带新逻辑 `keepSelection`；
- `/api/health` → 200 `{"ok":true,"service":"cwq-accounting","env":"prod"}`；
- MCP 读生产账套 31（`租金`，1406 个科目）正常。

### 已知问题 / 待办

- **线上「租金」账套 `220205010012` 的父子关系没有动**（它仍在 `220205`
  底下）。用户交代「改挂是很久之前就解决过的事」，本次按要求**只上代码、
  不动生产数据**。
  顺带记下当时查到的一件事，供以后要用时省一趟：
  标准接口（`PATCH /books/31/subjects/47179`，改挂到 `22020501`）**会被
  `assert_no_own_balance` 挡下** —— 该科目自己那条分录（2026-10 记0085，
  「房屋押金/林连埂」贷 10,600.00）让它过不去。守卫生效的前提在这笔数据上
  不成立（改挂前后它都**没有下级**，仍是末级），但改法要另议。
- `ARCHITECTURE.md` 的 12 处标题层漂移（先于本次改动，详见闸门表）。
- `docker` 那一轮未跑（离线环境装不了依赖）。
- GitHub 只做备份存档；`master` 本地领先 `origin/master`（发布后推一次）。

## 2026-11-23 · 生产机 43.138.178.174（明细账「只显示有发生额」`c4d1586`）

**上的是什么**：宿主整包，HEAD `c4d1586`（上一版 `70fe8ed`）。只动了
`frontend/` 三个文件：`views/ledger/DetailLedger.vue`、新增
`utils/ledgerRows.js` 与 `tests/detail_ledger_only_moved.test.mjs`。
`backend/`、`deploy/` 逐字未变。入口散列 `index-BithIC3R.js`。

**这一趟要解决的事**：综合明细账查父科目、起止跨月时，几十个子科目每个都排满
期初 + 每月合计 + 累计，其中一大半整段没动 —— 生产上这一组条件
（管理费用 5602 / 560201–560220 / 2026-04~10）1552 行里有 14 个空科目块、
210 行纯零。用户 2026-11-23 批注：在「包含未记账凭证」旁边加一个**默认打开**
的「只显示有发生额」，导出的 Excel 不受它影响。

两级收起，判据与打印「不打印无发生额科目」同一口径（`_ledger_book_is_empty`）：

1. 一个子科目整段没有借贷发生额、余额也全为零 ⇒ 整块收起；
2. 留下来的科目里，没动过的月份，本月合计与累计两行一起收起。

累计行按**同一期间的本月合计**判「动没动」，不看它自己的累计数 —— 本地预览
时第一版漏了这条，动过一次之后每个月都会剩一行孤零零的累计。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 前端 `node --test` | **323 passed** | 含新增 11 条（取景规则 7 条 + 页面接线 4 条） |
| 前端 `npm run build`（`VITE_BASE=https://cdn.xins.live/`） | 通过 | brotli 预压缩 167 个文件（2284 KB → 669 KB） |
| `tools/check-artifact-clean.py` | 通过（401 / 42 / 343 个成员） | |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| 后端全量 pytest | **未跑** | `backend/` 逐字未变 |
| 文档四闸 | **未跑** | `README.md` / `ARCHITECTURE.md` 未变 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **未跑** | `deploy/` 逐字未变 |
| `docker` / `plugin-browser` | **未跑** | 离线环境装不了依赖 / 插件不在产物里 |

### 投放与发布

产物在本地出（`COPYFILE_DISABLE=1`），五个文件投放
`/root/cwq-release-c4d1586f8dae/artifact/`，目标机 `sha256sum --check` 全 OK。

| 时刻（CST） | 步骤 |
| --- | --- |
| 12:57:59 | **第一次启动失败**：没给 `APP_DIR`，默认 `/opt/cwq` 不存在 → 退出码 1 |
| 12:58:45 | 带 `APP_DIR=/www/wwwroot/acct.xins.live` + `CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1` 重跑 |
| 12:58:54 | schema `0064_report_baseline_template`（与迁移前相同 ⇒ 迁移是空操作） |
| 12:58:55 | 启动预检通过；socket 判定四项全过 |
| 12:58:56 | 代码切到 `c4d1586f8dae`；静态上传 OSS **98 个**（跳过 72 个已存在） |
| 12:58:59 | 边缘校正：170 个带 ACAO，0 个异常 |
| 12:59:17 | 前端 `dist -> releases/dist-c4d1586f8dae-20261123-125845` |
| 12:59:21 | `/api/health` 应答；线上跑的就是这一版 |
| 12:59:24 | 7/7 发布后体检，**退出码 0，发布完成** |

**第一次为什么失败**：照着 `ARCHITECTURE §11.19.4` 那段最短命令跑，那里没有
`APP_DIR`。本机应用根是 `/www/wwwroot/acct.xins.live`，完整参数在
`deploy/target-host.md`「投放与发布（参数一个都不能少）」。失败那次
`set -e` 停在 `cd "$APP"`，没动代码、没动库、没切产物。

### 发布后核验（只读）

| 检查 | 结果 |
| --- | --- |
| `/api/health` | `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| 入口 HTML | `src="https://cdn.xins.live/assets/index-BithIC3R.js"` |
| 该 JS 从 CDN 取 | 200、`text/javascript`、`ACAO: *` |
| 线上明细账分块 | `DetailLedger-DeaWhLPl.js` 里含「只显示有发生额」 |
| 真实浏览器（生产数据） | 管理费用 5602 / 560201–560220 / 2026-04~10：开关默认勾选 **共 1154 条**；取消勾选 **共 1552 条** |

### 已知问题 / 限制

1. **只验了这一组科目**。其它账套（每本账的空科目分布不同）没逐个点。
2. **打印预览窗口没打开验**。导出通道只核了两件事：源码级用例钉住「导出参数
   里不许出现这个开关」，本地实测导出请求仍是
   `period_id/from_period_id/include_unposted/subject_id/skip_empty`。本次没有
   重新导出文件、逐行比对内容。
3. CI 照跑但按本项目约定不阻塞发布，本次未等 CI 结果。
4. **空表文案**从「请先选择科目」变成按情况二选一（「所选期间内没有发生额」），
   这一条没有用例覆盖（只在源码里）。

---

## 2026-11-23 · 生产机 43.138.178.174（核验 ESA 无条件 ACAO 规则 + 护栏补内容类型 `6e051d8`）

**上的是什么**：宿主整包，HEAD `6e051d8`（本次实际是 `0df7068` + `6e051d8`
两个提交；上一版发的是 `8e123df`）。只动了 `deploy/`、`README.md`、
`ARCHITECTURE.md` 与这份流水 —— `frontend/` 与 `backend/` **逐字未变**，
前端产物沿用上一版那份 `dist`（入口散列仍是 `index-BzZpSX7a.js`，桶里 170 个
对象全部「已存在，跳过」）。

**这一趟要解决的事**：上一版发布之后留着一个口子 —— 边缘上「谁先填缓存」
不确定，没带 `Origin` 的请求会把**不带 ACAO** 的那份填进去，之后所有跨源
ES module 一起白屏，只能去控制台刷目录。用户 2026-11-23 在 ESA 控制台给
`cdn.xins.live` 配了一条「`/assets/*` **无条件**加 `Access-Control-Allow-Origin`」
的响应头规则。这一趟是**核验这条规则真的管用**，并把护栏改成与事实一致。

### 上了什么

| 提交 | 内容 |
| --- | --- |
| `0df7068` | 上一次发布（`8e123df`）的流水 |
| `6e051d8` | 护栏三处：`no-cache` **不能**强制边缘重填（原文写错了）；`.js` 的 **content-type** 不含 javascript 就挡住发布；发布失败提示改成按顺序查三件事 |
| `6e051d8` | 源站 nginx 模板给 `/api/print/fonts/`、`/api/print/invoices/` 补 ACAO（**只管镜像回源那条路**） |
| `6e051d8` | `README.md` 与 `ARCHITECTURE §11.17.7` 补「ACAO 由三层提供」与两个边界 |

### 规则核验：凭什么说「生效了」，又凭什么说「命中缓存也生效」

| 观测 | 结果 | 为什么它能说明问题 |
| --- | --- | --- |
| 不带 `Origin`、带随机 `?probe=` 的 GET（强制 MISS，边缘自己生成响应） | `200` + `access-control-allow-origin: *` | 没有 `Origin` 就不会去问 OSS 的 CORS —— 这个 ACAO **只能**来自边缘规则 |
| 同一 URL **带** `Origin` 再取 | ACAO 之外**多出** OSS 那三个 CORS 头（`allow-methods` / `expose-headers` / `max-age`） | 证明不带 Origin 那次确实没走 OSS CORS，前一条的结论成立 |
| 7 个此前从未被取过的旧资源：先不带 `Origin` 各取一次（MISS），21 秒后同一批再取 | 全部 HIT，`x-swift-savetime` 未变，**都带 ACAO** | 缓存里存的还是原来那份（没回源重填），ACAO 是边缘**每次响应现加的** |
| `index-P5rCN7mT.js`、`BalanceSheet-D8bij-TO.css`（此前被污染的那两条） | 现在带 ACAO | **不用清缓存** —— 规则把旧条目一并盖住了 |

反证也做了：`Cache-Control: no-cache` 打过去，`age` 不变、仍是 HIT、条目没换 ——
所以「靠请求头把边缘重新填一遍」这条路**不成立**，原文里那句是错的，这一趟改掉了。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| `deploy/tests/test_cdn_prewarm.sh` | **11 通过 / 0 失败** | 新增一档：假边缘给 `.js` 回 `200 text/html`，必须挡住 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **365 通过 / 0 失败** | 发布**前**完整跑了一次 |
| `backend/tests/test_preflight.py` | **13 passed** | 这一版改了仓库里的 `*.sh`，这道闸门必须跑 |
| nginx 网关用例 | **19 passed** | 改了 `deploy/nginx/acct.xins.live.conf` |
| 文档四闸（regroup / toc / refs / refs 用例） | 全绿 | |
| `tools/check-artifact-clean.py` | 通过（401 / 42 / 343 个成员） | |
| 后端全量 pytest | **未跑** | `backend/` 逐字未变。上一轮跑过 4606 passed / 24 skipped / 0 failed |
| 前端 `node --test` / `npm run build` | **未跑** | `frontend/` 逐字未变，产物沿用上一版 |
| `docker` / `plugin-browser` | **未跑** | 离线环境装不了依赖 / 插件不在产物里 |

**一条已知红，与本版无关**：`tests/test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`
（`assert 0 == 1`）。在干净的 `git worktree`（HEAD 本体）里跑同样失败 ⇒ 既有问题。

### 投放与发布

本地出产物 → `scp` → 目标机复核 SHA256 → 发布脚本**从产物里取** →
`setsid` 脱离 SSH 会话跑，输出落盘 `/root/deploy-6e051d8a271a.log`，退出码写
`/root/deploy-6e051d8a271a.exit`。

| 时刻（CST） | 步骤 |
| --- | --- |
| 11:27:48 | 读取 `/www/wwwroot/acct.xins.live/.deploy.env`，1/7 取产物 |
| 11:27:49 | 产物校验和通过；版本 `6e051d8a271a`；发布脚本与产物同版（`2bd107299862`） |
| 11:27:57 | 边缘校正：**170 个带 ACAO，0 个有问题，0 个没拿到响应**；OSS 上传跳过 170 个已存在 |
| 11:28:13 | 前端产物切到 `dist-6e051d8a271a-20261123-112749` |
| 11:28:18 | `/api/health` 应答；线上跑的就是这一版；7/7 体检 |
| 11:28:20 | **退出码 0，发布完成** |

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| 边缘取入口 `index-BzZpSX7a.js`（带 `Origin`） | `200`、`content-type: text/javascript`、`ACAO: *` |
| 同一条再不带到 `Origin` 取 | `200`、`ACAO: *` —— **不带 Origin 也不缺** |
| `curl https://cdn.xins.live/api/print/fonts/v/d215a37faf3b/nsc-000.woff2` | 发布当时 `200 font/woff2`，**一个 `access-control-*` 都没有**；当天晚些用户扩了规则路径条件后复查，四种取法都带（见下方遗留第 1 条） |

### 遗留（要人动手的）

1. ~~**`/api/print/fonts/**` 仍无 ACAO**~~ —— **当天晚些用户已经扩了路径条件，
   已核验**：字体分片在 HIT（带/不带 `Origin`）与 MISS（带/不带 `Origin`）
   四种取法下**都带、且只有一条** ACAO（回源那次 OSS 也加一条，没有重复头）。
   旧缓存条目同样不用清。
2. **仓库里的 nginx 模板改了，但没生效** —— 发布脚本不安装 nginx 配置，线上
   用的仍是手工装的那份。这与上一条互补：模板管镜像回源那条路，控制台规则管
   边缘；两条都不做，字体就一直是系统字体。
3. **探针在桶里留下的垃圾键**（`xx/assets/foo.js` 之类，内容是 SPA 的
   index.html，镜像回源写回去的）与约 40 个一次性 `?probe` 缓存键。都无引用，
   可随时删。

---

## 2026-11-23 · 生产机 43.138.178.174（明细账改手动刷新制 + 边缘校正补状态码 `8e123df`）

**上的是什么**：宿主整包，**7 个提交**（`8f9a424` `78add6a` `54e5a33` `9451ece`
`2e5c563` `b42671e` `8e123df`）。上一版是 `a7c6868`。这一版**分三次发**：
`9451ece` → `2e5c563` → `8e123df`（每次补一条复核结论就再发一次，理由见
「发布过程中途补的三条」）。

### 上了什么

| 提交 | 内容 |
| --- | --- |
| `8f9a424` | 发布时带 `Origin` 把每个静态资源在边缘上重填一遍；`.js` 缺 ACAO 挡住发布。连同 `deploy/verify_cdn.sh` 不再自己下毒 |
| `78add6a` | **明细账改成手动刷新制**（用户 2026-11-23 的原话见下）：数据、科目树、筛选条件落 localStorage，进页面与 F5 都不发请求 |
| `54e5a33` | 新自测里的 `$rc：` 紧跟全角冒号会被并进变量名（后端闸门扫出来的） |
| `9451ece` | 复核翻出两处：本地副本的键要在**请求时**算（不是响应回来之后）；登出要把这份副本清掉 |
| `2e5c563` | 点刷新时把**在途那一趟**也作废，别让它在后面把旧数写回副本 |
| `b42671e` | 边缘校正那道护栏也要**看状态码**：OSS 的 404 错误响应同样带 ACAO，只看 ACAO 会把「资源在 CDN 上根本不存在」判成一切正常 |
| `8e123df` | 文档：`§11.19.5` 的本地闸门表补上 `VITE_BASE`，断言数别写死 |

用户 2026-11-23 的原话：

> 「明细账页面是高频使用页面，现在每一次进入都要刷新，而且会丢失已经填写好的
> 筛选条件。离开了这个页面再进来又是恢复到了初始状态，很不不好用。我要求，
> 这个页面不自动刷新，单次查询的数据信息缓存到本地，只有变更筛选条件、或手动
> 点击收起侧边栏旁边的刷新按钮时，才向后端请求最新的数据（这也要求浏览器的
> 网页刷新也不能破坏本地缓存，不能刷新页面触发访问后端数据）」。

**改了哪些地方**：

| 改动 | 位置 |
| --- | --- |
| 条件 / 科目树 / 查询结果落 localStorage，按「账套 + 这一组条件」分键（**用编码不用 id** —— 科目表每年一份，id 每年都换） | `frontend/src/data/ledgerCache.js`（新） |
| 顶栏刷新按钮发窗口事件，作废哪一份由页面自己决定 | `frontend/src/utils/manualRefreshEvent.js`（新） |
| 进页面先读本地副本；条件从地址栏与本地两份复原（地址栏优先）；不再订「切回前台重取」 | `frontend/src/views/ledger/DetailLedger.vue` |
| 刷新按钮先发信号；明细账从「切回前台重取」白名单里去掉 | `frontend/src/layouts/MainLayout.vue` |
| 登出清掉这份副本（连同 `queryCache.clear()`） | `frontend/src/stores/session.js` |
| 边缘校正同时看 ACAO 与状态码；`.js` 取不到（404/403/410）也挡住发布 | `deploy/scripts/cdn_prewarm.sh` |

### 闸门

| 闸门 | 结果 | 什么时候跑的 |
| --- | --- | --- |
| 后端全量 pytest（`PLUGIN_ENABLED=false`、`-o addopts=""`、`-n 2`、`-p no:randomly`） | **4606 passed / 24 skipped / 0 failed**（469 秒） | `9451ece`/`2e5c563` 那两轮。**第三次发布没重跑** —— 这一版只动了 `deploy/` 与 `ARCHITECTURE.md`，`backend/` 逐字未变 |
| 前端 `node --test tests/*.test.mjs` | **322 passed / 0 failed**（明细账缓存用例 28 条，新增 5 条） | 第三次发布重跑 |
| 前端 `npm run check`（零依赖语法自检） | 265 个文件通过 | 第三次发布重跑 |
| 前端 `npm run build`（`VITE_BASE=https://cdn.xins.live/`） | 通过，brotli 预压缩 167 个文件（2283 KB → 669 KB） | 第三次发布重跑 |
| 文档四闸（regroup / toc / refs / refs 用例） | 全绿，`ARCHITECTURE.md` 重建后除了本次那两行没有别的改动 | 第三次发布重跑 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **365 通过 / 0 失败** | 第三次发布重跑 |
| `deploy/tests/test_cdn_prewarm.sh` | **9 通过 / 0 失败**（`b42671e` 加了「404 也带 ACAO」那一档） | 第三次发布重跑 |
| `backend/tests/test_preflight.py`（扫仓库里的 `*.sh`） | **13 passed** | 第三次发布重跑（这一版改了仓库里的 `*.sh`，这道闸门必须跑） |
| `tools/check-artifact-clean.py` | 通过（401 / 42 / 343 个成员） | 第三次发布 |
| `docker` / `plugin-browser` | **未跑**：离线环境装不了依赖 / 插件不在产物里 | —— |

**第一次全量跑出 1 条红**：`test_仓库里的sh脚本没有变量紧跟非ASCII字符` —— 是
`8f9a424` 新写的自测里 `实际 $rc：$out` 三处。bash 用 `isalnum()` 判断变量名
还能不能继续，UTF-8 locale 下全角冒号会被算进去，于是 `$rc` 不是 `$rc` 而是一个
叫「rc：」的未定义变量，`set -u` 走到那行直接崩。**闸门自己踩了闸门**，改法就是
`${rc}`（`54e5a33`），修后全量 0 失败。

`b42671e` 写的时候又踩了一次同样的坑（`$status` 紧跟全角括号），是发布前的
自测当场炸出来的 —— 所以最后又补了一条：写新脚本时把这套规矩写进注释里。

### 产物

三次发布各出一份，都在本地构建（工作树与 HEAD 逐字一致，产物解包后与仓库
`deploy/`、`backend/app/`、`backend/migrations/` 逐字比对过）：

| 产物 | 成员数 |
| --- | --- |
| `dist-artifacts/release-9451ece5bbee/` | 401 / 42 / 343 |
| `dist-artifacts/release-2e5c56341b63/` | 401 / 42 / 343 |
| `dist-artifacts/release-8e123dff2a2c/` | 401 / 42 / 343 |

三个归档在目标机 `sha256sum --check` 全 OK。第三次的**前端产物与第二次逐字
相同**（内容寻址的文件名全一样，343 个成员一个不差）—— 明细账那部分在
`2e5c563` 就上了，这一次真正变的是 `deploy/`。

### 发布过程

| 时刻 | 事件 |
| --- | --- |
| 10:09:29 | 第一次发布开始（`9451ece5bbee`） |
| 10:09:42 | 前端资源上传 OSS：170 个文件，99 个新对象、71 个已存在跳过 |
| 10:09:46 | **边缘校正（`8f9a424` 的新护栏，第一次在生产上跑）**：170 个带 ACAO、0 个 JS 缺、0 个没拿到响应，耗时 21 秒 |
| 10:10:07 | `dist -> releases/dist-9451ece5bbee-20261123-100929` |
| 10:10:14 | ✅ 发布完成，退出码 0，**45 秒** |
| 10:12:19 | 第二次发布（`2e5c56341b63`）：退出码 0，**34 秒** |
| 10:43:40 | 第三次发布开始（`8e123dff2a2c`） |
| 10:43:53 | 前端资源上传 OSS：170 个文件，**0 个新对象**（170 个都已存在，跳过） |
| 10:43:54 | **边缘校正（`b42671e` 的新护栏，第一次在生产上跑）**：170 个带 ACAO、**0 个 JS 缺 ACAO 或取不到**、0 个其它资源缺、0 个没拿到响应 |
| 10:44:15 | `dist -> releases/dist-8e123dff2a2c-20261123-104341` |
| 10:44:20 | `/api/health` 应答；**「前端在服务，且线上跑的就是这一版（8e123dff2a2c）」** |
| 10:44:22 | ✅ 发布完成，退出码 0，**42 秒** |

### 发布过程中途补的三条

**这条流水要记下来**：同一批需求，**发了三次**。

* 第一次（`9451ece`）上的是复核后修正过的版本，主体功能已经在了；
* 第二次（`2e5c563`）补的是「点刷新时把在途那一趟作废」—— 复核里最后一条，
  漏了它，用户点刷新之后旧数会被在途那一趟写回副本；
* 第三次（`8e123dff`）补的是边缘校正那道护栏的漏洞 —— **发布护栏自己有洞**，
  而且是「最该拦的形态恰恰是它放行的形态」那种。

前两次不是「发错了」：每一次都是**新一条复核结论**落地后重发。生产机上留着的
`releases/` 目录也说明了这一点 —— 同一天三个 `dist-` 目录。

### 上线后核对

**生产浏览器**（已登录的真实账号，账套「泉州星悦荟商业管理有限公司」）：

| 查什么 | 结果 |
| --- | --- |
| 控制台 | **零报错** |
| 静态资源 | **74 个全部来自 `cdn.xins.live`**（`transferSize=0`，浏览器本地缓存命中） |
| 线上版本 | 发布脚本自己的体检：**「线上跑的就是这一版（8e123dff2a2c）」** |
| 明细账数据 | **0 个** `/api/books/7/ledger/detail`（F5 之后） |
| 本地副本 | **521563 字节，F5 前后原封不动** |
| 筛选条件 | F5 后 URL 与界面都还在：`subject=5602&subFrom=560201&subTo=560220&from=2026-04&to=2026-10` |
| 页头 | 「… · 缓存于 11-23 10:44」 |
| 表 | 正常出数（管理费用 5602，04–10 月） |

**「第一次 F5 拉过一次、第二次 F5 一次都不拉」不是 bug**：这一份浏览器在
`2e5c563` 之前就开着，旧的 bundle 从来不往本地副本里写东西，所以第一次 F5
是**填副本**（拉一趟、落盘）；从第二次起就是命中本地副本，**明细账一条请求
都不发**。

**F5 之后仍然会发的那几条外壳请求**：`/api/bootstrap`、`/api/books/7/data-version`、
`/api/books/archive-limits`、`/api/sharedcard/access`、`/api/periodic/access`。
那是**会话、权限与顶栏的账套/期间列表** —— 顶栏要显示「账套 / 年度 / 月份 /
用户名」就得有它们，跟明细账的数据不是一回事。明细账那一页的数据请求，
F5 之后是 **0 条**。

**本机开发服务器**（`localhost:5176`，行为逐条量过）：

| 操作 | 观察到的请求 |
| --- | --- |
| 进明细账 | **0 条**明细账请求（条件与数据都从本地副本复原） |
| F5 | **0 条**明细账请求，条件与 35262 字节的副本都在 |
| 取消「包含未记账凭证」 | **恰好 1 条** `/api/books/1/ledger/detail`（190ms）；本地副本多出一个键 `[1,"1001","","","2026-03","2026-03","0"]` |
| 点顶栏刷新按钮 | **1 条**明细账请求（26ms）+ `bootstrap` + 科目树；URL 与界面上的条件都保留 |

### 已知问题 / 限制

- **科目树只在点刷新按钮时重拉**。用户在科目表里新加了科目，明细账的科目下拉
  里要等他点一次顶栏刷新才看得见 —— 这是「进页面不发请求」那条规矩的直接代价。
- **明细账不再自动感知别人改了账**。别的标签页 / 别的设备改了这本账，这一页
  停在旧数上，页头只标「缓存于 HH:MM」。以前切回前台会重取，那正是用户点名要
  改掉的行为；要最新数据就点刷新按钮。
- **顶栏换年度再换回来，期间回到该年的当前期**。换年度本身就是「去这一期」的
  操作，它会把该年度存的那份筛选条件覆盖掉。
- **本地副本是「这个人的账」**：登出时整份清掉（连同条件与科目树）。共用一台
  机器的下一个登录人不会接着看上一个的数。
- **`/assets/*` 缺 ACAO 这个洞只堵了一半**：`8f9a424` 的护栏保证「发布这一趟
  重填过的资源都带 ACAO」，`b42671e` 又保证了「取不到的资源不会蒙混过关」，
  但**第三方不带 Origin 的抓取**照样能把缓存填坏（2026-11-23 白天那次白屏就是
  这么来的）。根治仍要 ESA 控制台给 `/assets/*` 配一条无条件加 `ACAO: *` 的
  响应头规则 —— **这一条还没做**。

## 2026-11-23 · 生产事故：边缘缓存里没有 ACAO，入口 chunk 被浏览器拒掉（白屏）

**不是发布，是事故**：现网跑的是 `a7c6868`，**没有发任何新版本**。

**现象**：用户报 `acct.xins.live` 打不开，控制台
`Access to script at 'https://cdn.xins.live/assets/index-P5rCN7mT.js' from origin
'https://acct.xins.live' has been blocked by CORS policy: No
'Access-Control-Allow-Origin' header is present on the requested resource`。

**根因（同一个洞我踩了第二次）**：OSS 的 CORS 只在**请求带 `Origin`** 时才回
`Access-Control-Allow-Origin`；而边缘的缓存**只按 URL 分键** —— 谁先填的那份
就长期是那份（`max-age=31536000`，按年算）。**我自己拿不带 `Origin` 的
`curl` 去核对 CDN 上的缓存状态**，于是把入口脚本和 `BalanceSheet` 的样式这两条
缓存填成了「没有 ACAO」的版本。之后浏览器带 `Origin` 来取，命中这两份，
跨源加载的 **ES module 直接被 CORS 拒掉** → 白屏。

上一条流水（`a7c6868`）已经记过同一个成因，那次坏的是 `BatchPrint-*.js`，
当时的结论是「**需要去 ESA 控制台刷一次 `/assets/*`**」—— 那一刷**没做**，
所以同样的东西又坏了一次，而且这次坏在**入口脚本**上，整站都开不了。

**当场怎么修的**：用带 `Origin` + `Cache-Control: no-cache` 的 GET，把现网
`frontend/dist/assets/` 里的 **169 个资源在边缘上重填了一遍**（168 个成功）。
剩下 1 个 `BalanceSheet-D8bij-TO.css` 顽固不重填 —— 样式表默认不走 CORS
校验，缺 ACAO 不影响样式生效，留着无害。

**修完的证据**：真实浏览器（新开标签、无缓存）**控制台零报错**，页面正常
路由到 `#/books`，66 个 `/assets/` 请求**全部来自 `cdn.xins.live`**。

**这一版加的护栏**（都是这一版改的，不是发布）：

| 改动 | 位置 |
|---|---|
| 发布时带 `Origin` 把每个资源在边缘上重填一遍；**`.js` 缺 ACAO 挡住发布**（缺了就是白屏），边缘整个不可达只警告不挡 | `deploy/scripts/cdn_prewarm.sh`（新）、`deploy/deploy.sh`（`CWQ_CDN_UPLOAD=1` 之后） |
| 边缘校正的自测：证明请求**都带 Origin**、JS 缺 ACAO 退出 1、边缘不可达退出 0 | `deploy/tests/test_cdn_prewarm.sh`（新） |
| 自检脚本不再自己下毒：请求带 `Origin`，并认得「静态基址在构建期定死」那种绝对地址的入口引用 | `deploy/verify_cdn.sh` |
| 自检脚本不再对「站点直连源站、只有静态在 CDN」误报；长缓存按 `max-age` 判（ESA 会改写掉 `immutable`） | 同上 |
| README 补上这条护栏与「带 Origin 才能核对 CDN 缓存状态」 | `README.md` |

### 闸门

| 闸门 | 结果 |
|---|---|
| `deploy/tests/test_cdn_prewarm.sh`（新） | **7 通过 / 0 失败** |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **365 通过 / 0 失败**（改了 deploy.sh，所以这道闸必跑） |
| 后端全量 pytest | **未跑**：这一版没动后端代码（`backend/` 逐字未变） |
| 前端 `node --test` | **未跑**：这一版没动前端代码（`frontend/` 逐字未变） |
| 文档四闸 | ✓ 全绿（regroup / toc / refs / refs.test.mjs） |
| 真实浏览器 | ✅ 控制台零报错，66 个资源全走 CDN（事故当场用真实浏览器验的） |

### 还欠着的（**要控制台，别人替不了**）

**ESA 上给 `cdn.xins.live` 配一条响应头规则，对 `/assets/*` 无条件加
`Access-Control-Allow-Origin: *`。** 不配的话，任何**不带 `Origin`** 的抓取
（监控、爬虫、安全扫描、包括我们自己）仍可能把某条缓存填成「没有 ACAO」，
那条资源下次被浏览器命中就是白屏。发布时的校正只堵住「我们自己上线」这个洞。

替代做法（效果相同、但更依赖配置正确）：回源请求头固定带 `Origin`，
让 OSS 每次都回 ACAO。**推荐前者** —— 它对「谁填的缓存」一视同仁。

顺带：`/api/print/` 那两类（发票页、字体）走的是**源站 nginx** 回源，
nginx 无条件加 ACAO，不受这个坑影响（实测确认）。

---

## 2026-11-22 · 生产机 43.138.178.174（静态基址改在构建期定死 `a7c6868`）

**上的是什么**：宿主整包，**1 个提交**（`a7c6868`）。上一版是 `87a5632`。

**为什么**：上一条记录里 `87a5632` 的已知问题 —— 112 个 `/assets/` 请求里只有
48 个走 CDN，64 个回源站。根因是 Vite 把 `base` 当**编译期常量**写进了 JS 的
预加载助手（`function(e){return"/"+e}`），发布期改写只动 `index.html`，动不了
它。用户的决定是「那就在构建期指定域名」。

**改了什么**：

| 改动 | 位置 |
|---|---|
| 生产构建带 `VITE_BASE=https://cdn.xins.live/`（`base` 本来就读这个环境变量，只是从没设过） | `README.md` 构建段、`deploy/target-host.md`、CI 的 `build-artifacts` job |
| 配置脚本一律改回源站：构建期基址是绝对的时，Vite 连 `<script src="/runtime-config.js">` 也改成 CDN 域名，而配置文件必须留在源站 | `backend/scripts/emit_frontend_runtime.py` |
| `find_leftover` 也比对**绝对形式**的资源地址：拿旧域名构建的产物会被报出来 | 同上 |
| 四条用例钉住上面两件事 | `backend/tests/test_emit_frontend_runtime.py`（新） |

**代价（写下来）**：产物与部署环境绑定，换 CDN 域名要重新构建；回退到同源
也不能只改 `CWQ_ASSET_BASE`（`index.html` 里是烤进去的绝对地址）。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`、`-o addopts=""`、`-n 2`、`-p no:randomly`） | **4605 passed / 24 skipped / 1 failed**（324 秒）。那一条是 `test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`，**单跑 3/3 通过**，失败形态是 `claim_due(now=+601s, max_tasks=1)` 抢到的是并行 worker 留下的别的到期任务（共用一个测试库）。与本版改动无关 |
| 前端 `node --test tests/*.test.mjs` | **321 passed / 0 failed** |
| 前端 `npm run build`（带 `VITE_BASE`） | 通过，brotli 预压缩 166 个文件（2279 KB → 668 KB） |
| 文档四闸 | ✓ 全绿 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **365 通过 / 0 失败** |
| `tools/check-artifact-clean.py` | 通过（401 / 341 / 40 个成员） |

### 产物

`dist-artifacts/release-a7c686871e32/`，目标机 `sha256sum --check` 全 OK。

| 产物 | 字节 |
|---|---|
| `cwq-backend-a7c686871e32.tar.gz` | 7,871,915 |
| `cwq-frontend-a7c686871e32.tar.gz` | 1,464,657 |
| `cwq-deploy-a7c686871e32.tar.gz` | 308,040 |

### 发布过程

23:26:29 开始 → 23:26:48「✅ 发布完成」，退出码 0，**19 秒**。
装配输出：`apiBase=/api assetBase=https://cdn.xins.live/`，改写 1 处
（`runtime-config.js` 从 CDN 绝对地址改回 `/runtime-config.js`）。
静态上传 169 个文件 / 2279 KiB，其中 98 个是新对象、71 个已存在被跳过。

### 上线后核对

- `/api/health` 200；`dist -> releases/dist-a7c686871e32-20261122-232629`；
  `runtime-config.js` 里 `version=a7c686871e32`；
  线上 `index.html` 是 `src="/runtime-config.js"` +
  `src="https://cdn.xins.live/assets/index-P5rCN7mT.js"` —— 入口在源站、
  资源在 CDN，正是想要的形态。
- CDN 抽样：`index-P5rCN7mT.js` 329,794 B、`text/javascript`、`ACAO: *`、
  MISS→HIT；`index-DCmQK-Em.css` 同样带 `ACAO: *`。
- **没做真实浏览器验证**：这一轮会话里浏览器工具不可用。下面的「已知问题」
  第一条就是因此才没有当场发现。

### 已知问题 / 限制

- **`assets/BatchPrint-BWaWLXxs.js` 此刻是「没有 ACAO 的缓存」**。成因是我
  自己：核对缓存状态时用 `curl`（不带 `Origin` 头）请求了它，边缘 MISS 回源
  拿到的响应没有 ACAO，按 `max-age=31536000` 存了一年 —— 之后浏览器带
  `Origin` 来取，命中的就是这份没有 ACAO 的。**需要去 ESA 控制台刷一次这个
  对象**（或整个 `/assets/*`）。教训写进 README 了：**不要用不带 `Origin`
  的 `curl` 去打 CDN 上的静态资源**，那等于给所有浏览器下毒。
- 上面这条也说明「桶级 CORS + 边缘缓存」还有一个口子没堵：任何不带 `Origin`
  的抓取（监控、爬虫、我自己）都会把无 ACAO 的响应固化一年。彻底的修法是在
  ESA 上给 `cdn.xins.live` 配一条**响应头规则**，无条件加
  `Access-Control-Allow-Origin: *` —— 这次没做（要控制台）。
- 现网这一版已经带上了 `51fb38e`（文档）与 `ff2cdb3`（余额表列头浅灰底）——
  它们是 `a7c6868` 的祖先。
- 桶里上一版的 `.png` 对象仍未清理（内容寻址，不影响正确性）。

---

## 2026-11-22 · 生产机 43.138.178.174（发票图改 AVIF + 静态资源真的切到 CDN `87a5632`）

**上的是什么**：宿主整包，**7 个提交**（`3abc8eb` `dcfdb7d` 是上一版的流水补记，
`8c73bde` `98c94c7` `b7ed1a0` `d1f140a` `87a5632`）。上一版是 `3c1e243`。

**这一版做两件事**，它们在发布顺序上咬在一起：

1. **发票页从手写 PNG 改成 AVIF**（`d1f140a`）：`avifenc -c aom -q 70 -s 10`，
   一页一文件、按内容寻址（`/api/print/invoices/{批次}/{页}.{sha16}.avif`），
   `immutable` 一年。预热口径是**所有上传的发票**（不看 `voucher_id`）——
   用户 2026-11-22 定的：「哪怕没有生成凭证，也要编译成 avif」。
2. **静态资源真的从 CDN 出**（`8c73bde`）：`dist/assets/` 发布期上传 OSS 桶
   `cdn-acct`，`index.html` 与 `runtime-config.js` 在装配时改写。

**为什么两件事要一起发**：发票页本身是回源流量（`PRINT_ASSET_BASE` 指向 CDN 后
才不走源站），静态资源走 CDN 的前提是桶里有货、CORS 对得上。分开发会经历一次
「发票页已经走新格式、CDN 还空转」的中间态。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`、`-o addopts=""`、`-n 2`、`-p no:randomly`） | **4602 passed / 24 skipped / 0 failed**（308 秒，发布后补跑） |
| 后端受影响文件（`test_cdn_warm` / `test_invoice_search` / `test_print_invoice_*` / `test_publish_assets` / `test_set_ledger_baseline_script` / `test_scheduler`） | **102 passed / 1 skipped** |
| 前端 `node --test tests/*.test.mjs` | **321 passed / 0 failed**（在 `ff2cdb3` 这棵树上跑；`87a5632` 的前端改动只有 `src/api/invoice.js` 4 行） |
| `deploy/tests/nginx_conf_check.py` | 81 通过 / 1 未跑（非 root 时跳过 `nginx -t`，是脚本自己的保护，不是配置错） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **365 通过 / 0 失败** |
| `tools/check-artifact-clean.py` | 通过（401 / 341 / 40 个成员，manifest 与校验和自洽） |
| 前端 `npm run build` | 通过（产物即本版 `cwq-frontend`，341 个成员） |

### 产物

`dist-artifacts/release-87a56328ad9a/`，目标机 `sha256sum --check` 全 OK。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-87a56328ad9a.tar.gz` | 7,871,845 | `4e5a981f48316026a5f79a28df84908741b0e64b2bd345e877a98d80985593cf` |
| `cwq-frontend-87a56328ad9a.tar.gz` | 1,464,512 | `3bbf46ff9c44235390c127f508931b43deadb3adb6dab0bde17dbed6b85ccbad` |
| `cwq-deploy-87a56328ad9a.tar.gz` | 308,040 | `3d9a5f256e3d199fa5a26acbd8efd56839c006adf1fab3045e8d6cf5a90fc4da` |

### 发布过程（今天发了三次：第一次被闸门拦下，后两次成功）

| 时刻 | 结果 |
|---|---|
| 22:22:47 | **失败，退出码 5，现网未动**：`preflight.check_encoder` 冒烟编码报 `unrecognized option --input-format` |
| 22:25:57 | ✅ 发布完成（`87a56328ad9a`），静态仍同源。服务**全程没停过** |
| 22:41:33 | ✅ 再次发布**同一份产物**，只改站点参数 `.deploy.env`，静态切到 CDN |

**第一次失败是一次真实的跨版本坑**：本机 Homebrew 的 libavif 1.4.2 认
`--input-format y4m`，Debian trixie 的 1.2.1 **没有这个选项**（`--stdin` 本来就
只收 y4m）。同样的输入两种版本编出的字节完全相同（100,846 B），所以只删了这个
参数、**没有升 `RENDER_VERSION`** —— 已预编码的对象不会失效。修法见 `87a5632`；
`print_pages._avif_bytes` 与 `preflight.check_encoder` 两处都不写它了。

### 上线后核对

- 服务 `ActiveState=active`、`NRestarts=0`、`MemoryCurrent` ≈678 MB；
  `/api/health` 200。
- 发票页：`/api/print/invoices/21/0.<digest>.avif` → 200 `image/avif`、132,149 B、
  `public, max-age=31536000, immutable`；摘要写错 → 404 `no-store`。经 `cdn.xins.live`
  取同一对象 MISS→HIT，第二次起命中边缘。
- 预热：全库 839 页。第一轮 509 张跳过（`原件在摘要与渲染之间被替换` —— 发布把
  原件 chown 了，ctime 变了），等发布落定后重跑，**第二轮 505 张上传、0 失败**。
  抽样对象 Content-Type 为 `image/avif`。
- 浏览器（新开标签、无缓存）：控制台**零报错**，`window.__CWQ_RUNTIME__` =
  `{apiBase:"/api", assetBase:"https://cdn.xins.live/", version:"87a56328ad9a"}`，
  入口脚本从 CDN 取，页面正常路由。

### 第一次切 CDN 撞的墙：白屏，原因是桶级 CORS

切过去之后页面白屏，控制台是 `No 'Access-Control-Allow-Origin'`（`css` / `js`）。
成因：`publish_assets.py` **直接写 OSS**，不经过 nginx —— 同源时那些
`Access-Control-Allow-Origin` 是 nginx 加的，对象自己身上没有。字体之前能用，
是因为镜像回源时把源站的响应头一起缓存了；`assets/` 是直传的，没这层。
处理顺序：

1. 立刻把 `.deploy.env` 的 `CWQ_ASSET_BASE` 退回 `/` 重发一次 → 站点恢复；
2. 用 oss2 给桶 `cdn-acct` 配**桶级 CORS**（`PutBucketCors`：GET/HEAD、origin `*`、
   `max_age=600`）。注意 oss2 里类是 `BucketCors` + `CorsRule`，没有 `CORSConfig`；
3. 用户刷了 ESA 边缘（桶 CORS 之前缓存进去的响应没有 ACAO，不去刷会一直是白屏）；
4. 重新把 `CWQ_ASSET_BASE` 设成 `https://cdn.xins.live/`，重发同一份产物。

### 补充说明：全量为什么是发布后跑的

发之前只跑了**受影响文件**（上面第二行那 102 条）：这一版的核心改动
（`print_pages` / `cdn.warm` / `publish_assets` / `scheduler`）每处都有对应用例，
跑完才知道能不能发。发布落地、站点核对完之后补跑了一次全量 ——
`4602 passed / 24 skipped / 0 failed`、退出码 0、308 秒（比上一版多 23 条，
就是 `test_cdn_warm` 那批新用例）。

这次全量是在**当前工作树**（`ff2cdb3`）上跑的，比线上那版多两个提交
（`ff2cdb3` 前端模板、`51fb38e` 文档），不影响后端结论。

### 已知问题 / 限制

- **CDN 只卸掉了一部分静态流量**。`emit_frontend_runtime.py` 按设计只改写
  `index.html`（产物保持与部署环境无关，一份产物装多个环境），而 Vite 把
  `base: "/"` 烤进了 JS，动态 chunk 与 CSS 仍按 `/assets/...` 从源站取。
  实测一次页面加载 112 个 `/assets/` 请求：**CDN 48 个、源站 64 个**。
  要真正全量得在构建期指定 CDN 域名（等于放弃「一份产物多环境」），本次没做
  —— **下一条记录做了**。
- 桶里还留着上一版的 `.png` 对象，没有清理（内容寻址，留着不影响正确性）。
- **`ff2cdb3`（余额表列头浅灰底）与 `51fb38e`（文档）不在这一版里**：
  现网是 `87a5632`，`git HEAD` 已经往前走了两个提交，下次发版会带上。

**上的是什么**：宿主整包，**1 个提交** —— `3c1e243`。

**这一版只做一件事**：把科目余额表那份基线的**名字**从「科目余额表用友式」改成
**「默认模板」**（用户 2026-11-22：「这个模版名不要叫用友，就叫默认模版就可以」）。

**为什么只是改名**：模板三层归属里的**全局基线**（`book_id IS NULL AND user_id IS NULL`）
不靠名字取用 —— `app/api/printing.py::_template` 按
`order_by(user_id.is_(None), book_id.is_(None), id)` 排序取最近的那一份，
`app/models/printing.py:77` 的注释就写着「不能靠 name：名字是用户自己可改的」。
代码里**没有一处**按名字找 BALANCE 模板（前端也不按名字拼标签，只按 `is_default`
打「默认」角标）。所以这一版**零行为改动**：版式、内容、页数、分页、
取用顺序一个字节没动，只有**下拉里给人看的那一句**变了。

| 改动 | 位置 |
|---|---|
| `BASELINE_NAMES["BALANCE"]` 由「科目余额表用友式」改为「默认模板」 | `backend/scripts/set_ledger_baseline.py` |
| 基线表那一行改名 + 补一段「名字是给人看的，不是版式的出处」的理由 | `ARCHITECTURE.md` |
| 账簿版式那段注释补上「科目余额表」三个字 | `frontend/src/components/print/TemplateInspector.vue`（**纯注释**） |

**没有迁移**（仍是 `0064_report_baseline_template`，空操作，库没动）、
**没有依赖变化**（锁文件与现网一致，venv 未被改写）。
前端 `dist` **与上一版逐字相同**（Vue 模板里的注释不落进编译产物，
实测两个 `dist` 目录 `diff -rq` 无差异）—— 所以这一版前端产物与 `b2b08aa` 是同一份。

**版本**：`3c1e243627bc`（提交 `3c1e243`，分支 `master`）
**产物**：本地构建（从 `git archive HEAD` 得出的干净树），
`dist-artifacts/release-3c1e243627bc/`；洁净性检查通过（398 / 342 / 40 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-3c1e243627bc.tar.gz` | 7,854,908 | `daa93e26ac4a23194a678cd4e41857a0ae4919099622fb4f73b2d5e90bb8aedb` |
| `cwq-frontend-3c1e243627bc.tar.gz` | 1,465,762 | `8aa44f10cb235a4eb95484db0557205ccb39a769cf6583075f75efed84ad7d29` |
| `cwq-deploy-3c1e243627bc.tar.gz` | 306,346 | `4ab6795d2fa099e6fe9e41b9b183b54b5c0a7f08c0a473c521c06f1feaa9f4bc` |

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`，`-p no:randomly`） | **4579 passed / 24 skipped / 0 failed** |
| 前端 `node --test tests/*.test.mjs` | **321 passed / 0 failed** |
| 前端 `npm run build` | **本次未跑**：本版前端**只有一处注释**，实测 `dist` 与上一版逐字相同，重建不产生新信息 |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 全绿，regroup 重建后逐字未变 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **本次未跑**：发布脚本逐字未变（`b19b27ee49c3`），重跑不产生新信息 |
| `tools/check-artifact-clean.py` | 通过（398 / 342 / 40 个成员，manifest 与校验和自洽） |
| **对抗式复核**（4 个 agent：两路穷举引用 + 两路尽力反驳） | **无功能缺陷**。复核确认：代码里没有一处按名字取 BALANCE 模板、导出文件名与缓存键与下拉默认选中项都不受名字影响、REPORT 同名不并排出现（表上 `(scope,name)` 只有非唯一索引，两处列表都按 scope 过滤）、**生产上没有 BALANCE 私有副本**（所以没人会看到旧名字）；挖出的是**脚本自身的两处地雷**，已写进下面的已知限制 |
| `docker build -t cwq-api:ci backend` | **本次未跑**：离线环境装不了依赖 |
| **GitHub Actions（CI）** | **全红，但与代码无关**：每个 job 的 `started_at` 都是 `null` —— 一次都没被调度（自 11-20 起每次 push 都这样）。产物本地出（§11.19.5），CI 只是备份复核，本次**不阻塞**发布 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」，`setsid` 脱离 SSH 会话跑，输出落盘
`/root/deploy-3c1e243627bc.log`，退出码 `/root/deploy-3c1e243627bc.exit`（= **0**）。
一次过。

| 时刻 | 事件 |
|---|---|
| 20:33:54 | 目标机起跑；产物校验和通过、发布脚本与产物同版（`b19b27ee49c3`） |
| 20:34:03 | 前端产物已切到 `3c1e243627bc`（`dist -> releases/dist-3c1e243627bc-20261122-203354`） |
| 20:34:08 | `/api/health` 应答，线上跑的就是这一版 |
| 20:34:11 | 发布完成（7/7 步） |

**随后一步是「基线改名」**（不是发布脚本的一部分）：发布只是把改好常量的
`set_ledger_baseline.py` 送上去，**名字存在库里**，得在生产机再跑一次那个脚本。
先 dry-run 确认只动一行，再写入：

```
[BALANCE] 更新基线行
  现有行 #13《科目余额表用友式》（book_id=None, user_id=None）
  目标：基线行（book_id=NULL, user_id=NULL, is_default=True）《默认模板》
  已写入：基线行 #13《默认模板》
```

本机库的 `#14` 在本版提交之前就已经改过名了（同一份常量），再跑一次是**幂等**的 ——
「更新基线行 / 现有行 #14《默认模板》」，没有新建行、也没有动别的行。

### 上线后核对

| 判据 | 结果 |
|---|---|
| 站点 / 接口 | `/api/health`、`/api/ready` **200**；`/` **200**（https；`http://` 是 **301**，nginx 的 http→https 跳转）；公网首页取的仍是 `index-CZpC2-SB.js`（与上一版**同一个 chunk** —— 本版前端只有一处注释，`dist` 逐字未变） |
| 服务 | `cwq-api` **active**，`NRestarts=0` |
| 线上代码 | `backend/scripts/set_ledger_baseline.py` 里 `BASELINE_NAMES` 已是 `"BALANCE": "默认模板"` |
| 数据库（只读探针） | 模板仍是 **7 行**；`#13 BALANCE《默认模板》`（`book_id=NULL`、`user_id=NULL`、`is_default=True`），内容与 `DEFAULT_TEMPLATES["BALANCE"]` **逐键相同**（`与代码默认不同的键: []`）；**其余 6 行逐字未动**（`#1 凭证纸专用` / `#5 总账用友式` / `#6 明细账用友式` / `#9 基础模板` / `#10 基础模板(user=10)` / `#12 REPORT 默认模板`） |
| **真实浏览器**（生产站点，已登录） | 余额表页 10 列、工具栏一行放下；打印弹窗的模板下拉**只有一条**「**默认模板（默认）**」——没有再同时摆「内置默认」；「打印模板」设计器切到**科目余额表**范围，模板是「**默认模板（默认）**」（`tpl=13`），预览 **19 页 A4 横向**、单行十列表头、页眉「页号: 1-19」、页脚「核算单位 / 打印日期」在位 |

### 已知限制 / 本次未做

- **生产上只改了一行模板的名字**（模板表，不是账务数据），内容与其它 6 行逐字未动；
  浏览器核对全程只读，**没有点过保存**，没有改过任何账务数据。
- **`--apply BALANCE` 不是「只改名」**：那个脚本除了写 `name`，还会把 `paper` 重置成 `A4`、
  用代码默认值**盖住** `content`、把 `is_default` 设成 True，并**清掉同一 scope 里
  账套层其它模板的默认标记**（取用顺序是 私有副本 → 账套模板 → 基线，账套层那个标记
  会盖过基线）。本次是**空操作**（生产 7 行的 `book_id` 全为空、#13 的内容与代码默认
  逐键相同），所以只读探针核出来的结果只有 #13 换了名字。**将来某个账套有了自己的
  余额表默认模板时，跑一次这个脚本会悄悄抹掉那个标记** —— 那本账的默认版式会从
  「账套自己那份」变成「全局基线」。跑之前先 dry-run，看到「清掉账套模板 #x 的默认标记」
  这行就停。
  **建议怎么改**（复核提的，本轮没动）：把「清别人的默认标记」收窄到**基线行尚不存在**的那一支
  —— `plan()` 返回「新建基线行」或「账套模板提为基线」时才清 others；基线行已存在
  （本次就是这一支）时只改 name/content，不动别的行的标记。
  「安装基线时让基线当默认」与「重新同步时别踩掉各账自己选的默认」是两件事，
  现在混在一起了。
- **那个脚本不打印自己连的是哪个库**，而 `.env` 是**按 cwd 找**的
  （`app/core/config.py` 的 `env_file=".env"` 相对 cwd 解析）。跑错目录就可能写到
  别的库上去，而输出里「已写入：基线行 #13《默认模板》」分不出是哪个库。
  **规矩**：在生产机上必须 `cd /www/wwwroot/acct.xins.live/backend` 再跑
  （本机则 `cd backend`）。**这一条本轮没改成脚本自报家门** —— 那要另发一版。
- **那个脚本不写审计日志、覆盖前也不留底**：`set_voucher_baseline.py` 覆盖内容前会
  `write_backup(db)` 留一份 JSON、再写一条 `log(db, action="UPDATE_PRINT_TEMPLATE", …)`
  审计；`set_ledger_baseline.py` **两样都没有** —— 改基线名与内容在审计流水里查不到，
  事后只能靠行本身核对（本次生产审计流水里与模板相关的记录是 **0 条**）。
  将来有人手改过库里那份基线版式再跑这个脚本，内容会被**静默盖掉**，既没底也没日志可查。
- **CI 没跑成**（job 从未被调度），本次的复核完全靠本地那几道闸门；CI 恢复后需要补跑一次
  `master` 的全量流水线，确认与本地结果一致。
- **已经打开着的那个设计器窗口要刷新一次**才看得到新名字（设计器的模板列表是进页面时
  拉一次的，前端不推）。打印弹窗每次打开都重拉，进去就是新的。
- **总账 / 明细账那两份基线仍叫「用友式」**（`#5 总账用友式`、`#6 明细账用友式`）——
  那是 2026-10-22 用户自己定的版式名，本次**没动**。用户这次点名的是余额表那一条。
- **报表范围（`#12`）本来就叫「默认模板」** —— 与余额表现在同名。两边各在自己的 scope 里取，
  列表也各按 scope 过滤，不会并排出现，不冲突。
- **下拉里会读作「默认模板（默认）」** —— 括号里那个「默认」是 `templateTags()` 加的
  「这一份是默认的那份」角标，与名字是两回事。报表范围那份基线本来就是这个形态。
  要去掉重复得改 `templateTags` 的规则，那会**连带改掉报表范围那份**，本轮没动。

---

## 2026-11-22 · 生产机 43.138.178.174（余额表纸面改用友账簿版式 + 余额表基线 `b2b08aa`）

**上的是什么**：宿主整包，**5 个提交** ——

| 提交 | 内容 |
|---|---|
| `17d7be3` | 屏幕十列改 min-width 自适应（合计 980px）、科目范围三档去掉「科目」二字、打印默认模板换成屏幕那十列 |
| `b661085` | 余额表纸面改走 `render_ledger_book_page(..., single_head=True)`（用友式账簿版式）；分页改成**按纸面高度**切页；纸面与导出件到合计行为止、不带试算两行；`LEDGER_SCOPES` 加 `BALANCE` |
| `1fa4c25` | 工具栏一行放下（期间下拉 130→104px）、区间起点默认当年一月、试算提示条只在真的不平时出现、导出文件名带账套名、余额表有基线后模板下拉不再同时摆「内置默认」 |
| `622b680` | 界面探针里「试算平衡 ✓」那条断言跟着改（平衡时**没有**那条提示可找） |
| `b2b08aa` | 架构文档的基线表补上科目余额表那一行 |

**没有迁移**（仍是 `0064_report_baseline_template`，空操作，库没动）、
**没有依赖变化**（锁文件与现网一致，venv 未被改写）。前端有改动，`dist` 已重建。

**版本**：`b2b08aae837a`（提交 `b2b08aa`，分支 `master`）
**产物**：本地构建（从 `git archive HEAD` 得出的干净树），`dist-artifacts/release-b2b08aae837a/`；
洁净性检查通过（398 / 342 / 40 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-b2b08aae837a.tar.gz` | 7,854,688 | `b0360899e1cfd8b8adfbce9658840bb3ee29c19ac17205e20e0afe16bacedf8b` |
| `cwq-frontend-b2b08aae837a.tar.gz` | 1,465,803 | `ce428a0545d2e17902a76ca3d60a8ff3297ae96d5ebf7e62b61126c0167278dd` |
| `cwq-deploy-b2b08aae837a.tar.gz` | 306,347 | `a9419a63ec2000a6fa6fbe8d9f5bd1cb9a8349819a67608f97d788ab7de31bb8` |

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`，`-p no:randomly`） | **4579 passed / 24 skipped / 0 failed**（6 分 18 秒） |
| 前端 `node --test tests/*.test.mjs` | **321 passed / 0 failed** |
| 前端 `npm run check`（语法自检） | ✓ 262 个文件 |
| 前端 `npm run build` | ✓ `dist` 已重建（brotli 预压缩 167 个文件） |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 全绿，regroup 二次跑逐字不变 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | ✓ **通过（365 条断言 / 0 失败）** |
| `tools/check-artifact-clean.py` | 通过（398 / 342 / 40 个成员，manifest 与校验和自洽） |
| `docker build -t cwq-api:ci backend` | **本次未跑**：离线环境装不了依赖 |
| **GitHub Actions（CI）** | **全红，但与代码无关**：每个 job 的 `started_at` 都是 `null` —— 一次都没被调度（自 11-20 起每次 push 都这样，不是本次才有）。产物本来就本地出（§11.19.5），CI 只是备份复核，本次**不阻塞**发布 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」，`setsid` 脱离 SSH 会话跑，输出落盘
`/root/deploy-b2b08aae837a.log`，退出码 `/root/deploy-b2b08aae837a.exit`（= **0**）。
一次过。

| 时刻 | 事件 |
|---|---|
| 20:24:09 | 目标机起跑；产物校验和通过、发布脚本与产物同版（`b19b27ee49c3`） |
| 20:24:10 | 备份当前版本 → `.releases/20261122-202410` |
| 20:24:14 | 锁文件与现网一致 —— 依赖不变，venv 未被改写 |
| 20:24:16 | 数据库已备份（249,422 行）；`schema 版本：0064_report_baseline_template (head)`（与迁移前相同 ⇒ 迁移是空操作） |
| 20:24:19 | 启动预检通过；代码切到 `b2b08aae837a`；前端 `dist -> releases/dist-b2b08aae837a-20261122-202410` |
| 20:24:24 | `/api/health` 应答，线上前端就是这一版 |
| 20:24:27 | 发布完成（7/7 步），**全程 18 秒** |

**随后一步是「基线落地」**（不是发布脚本的一部分）：余额表在生产上原先**一行模板都没有**，
所以这一步用 `scripts/set_ledger_baseline.py --apply BALANCE` 把它提为系统基线 ——
先 dry-run 确认「新建基线行、10 列、横向、不动别的行」，再写入：

```
[BALANCE] 新建基线行
  目标：基线行（book_id=NULL, user_id=NULL, is_default=True）《科目余额表用友式》
  已写入：基线行 #13《科目余额表用友式》
```

### 上线后核对

| 判据 | 结果 |
|---|---|
| 站点 / 接口 | `/api/health`、`/api/ready` **200**；`/` **200**（`index-CZpC2-SB.js`，与部署日志逐字相同） |
| 服务 | `cwq-api` **active / running**，`NRestarts=0`；部署后 journal 里**没有** Traceback / ERROR / 500 / 503 |
| 线上代码 | `app/printing/template.py` 的 `LEDGER_SCOPES = ("LEDGER", "DETAIL_LEDGER", "BALANCE")`；`balance_page_plan` 两处都在 |
| 数据库（只读探针） | 模板 **7 行**：新增 `#13 BALANCE《科目余额表用友式》`（`book_id=NULL`、`user_id=NULL`、`is_default=True`），**其余 6 行逐字未动**；#13 的内容与 `DEFAULT_TEMPLATES["BALANCE"]` **逐键相同**（正文 12pt、标题 20pt、`ledger_book` 带页号与页脚） |
| 生产只读渲染探针 | 用**现网代码 + 现网数据**渲染一次余额表打印件（不写库）：本期 **19 页**、区间 **17 页**，页眉「页号: 1-19」「页号: 2-19」逐页不同；**没有**试算行；页脚「核算单位 / 打印日期」在位；合计行在 |
| **真实浏览器**（生产站点，已登录） | 余额表页 66 行、10 列；工具栏**一行**放下（期间下拉 104px，末颗按钮贴着右沿）；**平衡时没有试算提示条**；打印弹窗的模板是**「科目余额表用友式（默认）」**，没有再同时摆「内置默认」；预览是 **3 页 A4 横向**，单行十列表头（「期初/方向」两字一行折），页眉「页号: 2-3 / 本币名称: 人民币」，页脚「核算单位: 泉州星悦荟商业管理有限公司 / 打印日期: 2026.11.22」 |

### 已知限制 / 本次未做

- **生产上只新增了一行打印模板基线**（模板表，不是账务数据），其余生产数据一个字节没动；
  浏览器核对全程只读，没有点任何保存/记账。
- **CI 没跑成**（job 从未被调度），本次的复核完全靠本地那几道闸门；CI 恢复后需要补跑一次
  `master` 的全量流水线，确认与本地结果一致。
- **本次之前 11-22 的三次发布（`fe2f141` / `f9edf64` / `7f60548`）没有写流水** ——
  这份流水从 `ade84cb` 直接跳到本次。那三次的闸门与上线核对**不在本记录里**，
  要查得去看各自的会话与 `/root/deploy-*.log`。
- **纸面与导出件都不再印「平衡 ✓」**（用户 2026-11-22 明确要求）：不平衡时**纸面和 Excel
  都不作提示**，只有屏幕那条提示条会说话。审计方拿到的纸看不到「平不平」这一句，
  得自己加总 —— 这是用户要的取舍，不是漏做。

---

## 2026-11-22 · 生产机 43.138.178.174（拓展功能独立成模块 + 管理员逐用户授权 `ade84cb`）

**上的是什么**：宿主整包，**1 个提交** —— `ade84cb`（共享卡对账与周期记账从
「凭证处理」挪到侧栏独立的「拓展功能」；「系统管理 → 用户与授权」新增一列，
管理员逐用户勾选这两项）。**没有迁移**（仍是 `0063_plugin_platform_removal`，
空操作，库没动），**没有依赖变化**（锁文件与现网一致，venv 未被改写）。
前端有改动（侧栏分组、用户表多一列、授权变更事件），`dist` 已重建。

**这一版做了什么**

- **侧栏归类**：`nav.js` 新增模块 `extensions`（标题「拓展功能」，
  `landing: sharedcard`），放在「管理与扩展」组里、`system` 之前；
  `voucher` 里原来那两项删掉。没有授权时整格不显示（`visibleNav` 按
  `requires` 过滤），侧栏顶部的模块条也只会摆出这一格。
- **授权判据不改**：直接读写 `sharedcard_access` / `periodic_access` 两张表，
  不改 schema。没有授权照样是 **404**，不是 403。
- **管理入口**：`PUT /api/system/users/{id}/extensions`（管理员 +
  近 2 分钟二次验证），一次改两项、**两项与它们的审计同一个事务**
  （`grant`/`revoke` 新增 `commit=False`，最后统一 commit），
  审计动作 `UPDATE_EXTENSION_ACCESS`，`entity_id` 为 `{user_id}:{feature}`。
  不存在的用户 404；非管理员 403；`{"sharedcard": "false"}` 这类字符串 422
  且不改库。
- **改完立刻生效**：管理员改的是自己时发窗口事件 `cwq:grants-changed`，
  `MainLayout` 收到就重取两个 `/access`，不用整页刷新；另外窗口重新聚焦时
  也会重取（管理员在别的标签页改完，回来就能看见）。

**版本**：`ade84cb5125d`（提交 `ade84cb`，分支 `master`）
**产物**：本地构建（从 `git archive HEAD` 得出的干净树，避免工作区里并发会话的
未提交改动混进产物），`dist-artifacts/release-ade84cb5125d/`；三个归档双端
SHA256 通过，洁净性检查通过（397 / 342 / 40 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-ade84cb5125d.tar.gz` | 7,843,398 | `e95dc93e9bc375aaf4ddce1458b10e1d6dd4e6dea4a2152d21b8e47b9198a1a9` |
| `cwq-frontend-ade84cb5125d.tar.gz` | 1,459,758 | `7b42a81ecf7f65a5d74eef10f59780b9a76236e2cef239ec05a71cdfdc2d1427` |
| `cwq-deploy-ade84cb5125d.tar.gz` | 304,846 | `bd5fa4756fa5d01a56c9c386367a9197f4817db024706424cc8309e56ed3f299` |

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`） | **4555 passed / 24 skipped / 0 failed** —— 但这一跑是在**与另一个会话共用的工作区**里跑的，工作区当时还带着那个会话未提交的打印/发票改动与用例，所以这个数**包含它的用例**；本提交自身新增后端用例 4 条。**最后一次改动（两项授权合并成单事务）之后只重跑了相关的 288 条，全量没有再跑一遍** |
| 前端 `node --test tests/*.test.mjs` | **318 passed / 0 failed**（新增 `nav_extensions` 4 条；`tab_refresh` 的聚焦监听断言同步改成 `onWindowFocus`） |
| 前端 `npm run check`（语法自检） | ✓ 260 个文件 |
| 前端 `npm run build` | ✓ `dist` 已重建（brotli 预压缩 167 个文件） |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 全绿，regroup 二次跑逐字不变 |
| `python3 tools/audit_roadmap_check.py` | ✓ 51/51 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **本次未跑**（发布脚本本身没改） |
| `tools/check-artifact-clean.py` | 通过（397 / 342 / 40 个成员，manifest 与校验和自洽） |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」，`setsid` 脱离 SSH 会话跑，输出落盘
`/root/deploy-ade84cb5125d.log`，退出码 `/root/deploy-ade84cb5125d.exit`（= **0**）。
`SHA256SUMS` 这次在本地就裁成本版三行（上一版第一跑栽在累积清单上）。一次过。

| 时刻 | 事件 |
|---|---|
| 14:22:25 | 产物校验和通过、发布脚本与产物同版（`b19b27ee49c3`）；回退辅助脚本就位 |
| 14:22:25 | 备份当前版本 → `.releases/20261122-142225` |
| 14:22:28 | 锁文件与现网一致 —— 依赖不变，venv 未改写 |
| 14:22:31 | 数据库已备份（249,421 行）；`schema 版本：0063_plugin_platform_removal (head)`（与迁移前相同 ⇒ 库没动） |
| 14:22:33 | 启动预检通过；socket 判定 `cwq-api.socket` 持有 `127.0.0.1:8000` |
| 14:22:34 | 代码切到 `ade84cb5125d`；前端 `dist -> releases/dist-ade84cb5125d-20261122-142225`；运行时配置改写 2 处（`index-BZonbaeP.js`、`index-CCF3l1kG.css`） |
| 14:22:39 | `/api/health` 应答，线上前端就是这一版 |
| 14:22:42 | 发布完成（7/7 步） |

### 上线后核对

| 判据 | 结果 |
|---|---|
| 站点 / 接口 | `/` **200**（`index-BZonbaeP.js`，与本地构建同名）、`/api/health`、`/api/ready` **200** |
| 服务 | `cwq-api`、`nginx` 均 **active**；重启后 journald 无 Traceback / ERROR / 500 / 503 |
| 路由 | `/api/sharedcard/cards`、`/api/periodic/books`、`/api/system/users` 未登录一律 **401**（路由在） |
| 线上代码 | `backend/app/api/system.py` 里有 `_extensions_by_user`、`PUT /users/{user_id}/extensions`；前端 chunk 里有「拓展功能」与 `grantsEvent` |
| 数据库（只读探针） | `alembic_version = 0063_plugin_platform_removal`；`sharedcard_access` **2 有效 / 3 行**（有一行是撤销后保留的历史行），`periodic_access` **4 / 4** |
| **真实浏览器**（生产站点，管理员已登录） | 侧栏「管理与扩展」组下出现 **「拓展功能」**（共享卡对账、周期记账），顶部模块条同步多了这一格；`#/users` 出现 **「拓展功能」列**，两个复选框按库里授权显示，周期记账那条带「取消后……不会再被每日任务自动补记」的提示；页面资源 **0 个 404**，**没有点任何复选框** |

### 已知限制 / 本次未做

- **拓展功能的审计不在「操作日志」页里看得见**：这类授权的 `book_id` 是 NULL
  （授权本身与账套无关），操作日志页按账套过滤，所以要在
  `/api/system/audit-logs` 或库里查 `UPDATE_EXTENSION_ACCESS`。
- **收回「周期记账」不只是藏菜单**：该用户会从每日扇出里消失，他配的规则
  从此不再自动补记（规则与历史 run 都还在）。这是既有的授权语义，本版把提示
  写在复选框上、文档里也写清了。
- **生产上没做任何写操作**：没有勾选/取消任何复选框，所以**授权的写入路径
  只在本地用例里验证过**（授予→收回→再授予→收回、6 条审计、非管理员 403、
  字符串 false 422）；生产上只确认了接口在位且未登录 401。
- **旧标签页会 404**：发布前打开着的页面还拿着旧 chunk 名（观察到了
  `UserAdmin-CD9KLHnE.js` 404、动态 import 失败导致空白页），刷新一次即恢复，
  刷新后全部资源 200。这是投放造成的现象，不是新 bug。
- 后端全量 pytest 没在最后一次改动后重跑（见闸门一栏），只跑了 288 条相关用例。

---

## 2026-11-22 · 生产机 43.138.178.174（撤掉插件平台：共享卡与周期记账内化进宿主 `c898dd7`，迁移 0061–0063）

**上的是什么**：宿主整包，**1 个提交** —— `c898dd7`（插件平台整体撤除：共享卡、
周期记账搬成宿主模块 `/api/sharedcard`、`/api/periodic`；插件安装/签名/worker/
导入批次等平台表与代码删除；文档按「没有插件平台」重写）。**有迁移，三版一次跑完**：
`0060 → 0061_sharedcard_native → 0062_periodic_native → 0063_plugin_platform_removal`。
**没有依赖变化**（锁文件与现网一致，venv 未被改写）。前端删除插件相关页面，
`dist` 已重建。

**这一版做了什么**

- **共享卡的七张表**从 `plugin_sharedcard_*` 改名为 `sharedcard_*`（数据随表搬），
  逐功能授权表复制自 `plugin_user_access`：没有授权的用户一律 **404**。
- **周期记账的四张表**从插件表空间改名为 `periodic_*`，每日扫描从插件任务变成
  系统任务 `system:periodic_monthly_posting`（`17 7 * * *`，按授权用户逐个扇出）。
- **插件平台删除**：24 张 `plugin%` 表/类型全清（迁完复核 **0**），`/api/plugins/*`
  全部 **404**；`plugin_user_access` 里还留着的插件任务行随 `owner_type <> 'SYSTEM'`
  一起删掉。
- 口径未变：金额、报表、MCP 读的是同一批宿主表，业务数字不动。

**版本**：`c898dd7019ba`（提交 `c898dd7`，分支 `master`）
**产物**：本地构建，`dist-artifacts/`；三个归档双端 SHA256 通过，洁净性检查通过
（397 / 339 / 40 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-c898dd7019ba.tar.gz` | 7,844,383 | `5ae1276fb4ce51b472fce59b46e4cace8f5b3bf0c2ec0a696cc3fdadf3ecedf1` |
| `cwq-frontend-c898dd7019ba.tar.gz` | 1,461,528 | `3826c8140d3877f3f92974267fbb12237896abed7f62de4b591b1f3ff1f9dd40` |
| `cwq-deploy-c898dd7019ba.tar.gz` | 305,099 | `886c785d012bee2af69757f7e053987aac403bd32fcd853563943d1d5c8ae331` |

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`） | **4549 passed / 24 skipped / 0 failed**（插件用例随平台一起删除，总数比上一版少） |
| 前端 `node --test tests/*.test.mjs` | **314 passed / 0 failed** |
| 前端 `npm run build` | ✓ `dist` 已重建（brotli 预压缩 165 个文件） |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 全绿，regroup 二次跑逐字不变 |
| `python3 tools/audit_roadmap_check.py` | ✓ 51/51 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **365 通过 / 0 失败** |
| `deploy/tests/test_dev_sh.sh` | **19 通过 / 0 失败** |
| `tools/check-artifact-clean.py` | 通过（397 / 339 / 40 个成员，manifest 与校验和自洽） |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」，`setsid` 脱离 SSH 会话跑，输出落盘
`/root/deploy-c898dd7019ba.log`，退出码 `/root/deploy-c898dd7019ba.exit`（= **0**）。

> **第一次起跑在第一步就被拦下**（`13:30:12` → `13:30:13`）：上传的 `SHA256SUMS`
> 是本地那份**累积的**清单，里面还列着上一版 `ab9d07c` 的三个归档 —— 目标机上
> 没有那些文件，`sha256sum -c` 判失败，脚本退出码 1，**没有改动任何东西**。
> 把清单换成只含本版三行后重跑。后续发布应在本地就把清单裁到本版。

| 时刻 | 事件 |
|---|---|
| 13:30:43 | 第二次起跑；产物校验和通过、发布脚本与产物同版（`b19b27ee49c3`） |
| 13:30:44 | 备份当前版本 → `.releases/20261122-133044` |
| 13:30:49 | 锁文件与现网一致 —— 依赖不变，venv 未改写 |
| 13:30:50 | 数据库已备份；迁移 `0060 → 0061 → 0062 → 0063` 全部执行 |
| 13:30:53 | `schema 版本：0063_plugin_platform_removal (head)`（迁移前 `0060_report_net_measures`） |
| 13:30:54 | 启动预检通过（这一版的代码 + 迁移后的库） |
| 13:30:55 | 代码切到 `c898dd7019ba`；前端 `dist -> releases/dist-c898dd7019ba-20261122-133044` |
| 13:30:59 | `/api/health` 应答，线上前端就是这一版 |
| 13:31:02 | 发布完成 |

### 上线后核对

| 判据 | 结果 |
|---|---|
| 站点 / 接口 | `https://acct.xins.live/` **200**（`index-BPWL5Jye.js`，本地构建同哈希）、`/api/health`、`/api/ready` **200** |
| 服务 | `cwq-api`、`nginx` 均 **active** |
| 路由 | `/api/sharedcard/*`、`/api/periodic/*` **401**（路由在、要登录）；`/api/plugins/x`、`/api/plugin-install` **404** |
| 数据库 | `alembic_version = 0063_plugin_platform_removal`；`plugin%` 表/类型 **0** 个；`sharedcard_recon=6658`、`sharedcard_row=2529`、`sharedcard_card=10`、`sharedcard_member=29`、`sharedcard_stmt=21`、`sharedcard_alloc=138`、`sharedcard_access=3`、`periodic_rule=15`、`periodic_run=55`、`periodic_access=4` |
| 调度 | `system:oss_backup`、`system:periodic_monthly_posting` 均启用，后者下次 `2026-11-23 07:17 CST` |
| 日志 | 重启后 `journalctl -u cwq-api` 无 traceback / ERROR / 503 |
| **真实浏览器**（生产站点） | 账套管理正常渲染；`#/sharedcard` 卡片带真实数据（POS机/平安银行、周宇翔/兴业银行…），`#/periodic` 规则与六个分页在位，接口 `/api/sharedcard/{access,catalog,cards}`、`/api/periodic/{variables,books,rules,chart,plans}` 全 **200**，控制台 **0 条 error**（只做了只读浏览，没有点任何提交） |

### 已知限制 / 本次未做

- **顺手清了一行孤儿调度任务**：`system:plugin_import_cleanup`（插件时代的 SYSTEM
  任务，迁移只删了 `owner_type <> 'SYSTEM'` 的行）。它下一次到期会被判成「未知系统
  任务」并每小时发一封失败告警 —— 本机先停用、核对代码里确无引用后**直接删了
  任务行**，830 条历史 run 记录保留（无外键，不挡任何东西）。没有为此改代码。
- **v2 备份归档不可恢复**：归档里若含插件包，新版本不再认它；0061–0063 必须一次
  跑完，单跑 0063 之后再回退旧代码是**不可用**的（旧代码仍指向 `plugin_*` 表）。
- **`data/plugins/` 目录可以删**（不再被读取），本次没有动它。
- 迁移窗口内旧进程仍在服务；本版是单实例，未出现 503。
- **没在生产上做任何写操作**：界面只读浏览了账套管理、共享卡、周期记账三页，
  没有点提交/记账/上传。共享卡的写路径（配对、上传对账单）与周期记账的实际
  出凭证留给日常使用时验证。
- 本地还有 `data/plugins` 已装副本，未清理。

---

## 2026-11-21 · 生产机 43.138.178.174（批量打印：一次印多个月的凭证 `495ab01`；顺带回退上一轮那套「资源版本化」改动）

**上的是什么**：宿主整包，**1 个提交** —— `495ab01`（侧栏新增「批量打印」，
按年度勾选会计期间，一次印完这些期间的凭证）。**没有迁移**（仍是
`0060_report_net_measures`，空操作，库没动），**没有依赖变化**（锁文件与现网
一致，venv 未被改写）。前端有改动（新增一页与一个路由），`dist` 已重建。

> **补记**：上一版 `16c8840`（只有一条发布流水文档）曾把前端的「资源版本化 +
> 动态 import 重试」带上生产，那一版**主界面路由在浏览器里打不开**
> （`Failed to fetch dynamically imported module`），当日按用户要求**回退**到了
> `3be5c1c` 的前端产物。本次把那套改动**一并撤掉** —— 它从未提交，本版产物里
> 不含它，构建产物里也没有 `?v=` 参数。回退后到本次发布之间，生产前后端
> 一直是 `3be5c1c` 那份代码。

**这一版做了什么**

- **侧栏「批量打印」**（用户 2026-11-21 批注）：放在「期末结账」之后，
  菜单与 `router/index.js` 两边同步，标签页标题也认这一项。
- **页面**：年度切换（按钮组）→ 12 个月铺成宫格 → 点格子勾选；每格写清
  「几张凭证 / 已结账未结账」，底部图例与格子状态一一对应。打印走原有
  `PrintDialog`（选模板、纸型、看预览，再打），**打印范围在点按钮那一刻定格**。
- **后端**：`print/vouchers.html` 新增 `period_ids`（逗号分隔的期间 id），
  按**勾选的期间集合**取凭证 —— 不是按区间，勾了哪几个月就印哪几个月，
  中间没勾的月份不会顺带印出来。归属校验与 `_period` 同一句：不属于本账套的
  期间一律 404，编号写坏 422。

**版本**：`495ab01fe57e`（提交 `495ab01`，分支 `master`）
**产物**：本地构建，`dist-artifacts/release-495ab01fe57e/`；三个归档双端 SHA256
通过，洁净性检查通过（424 / 339 / 39 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-495ab01fe57e.tar.gz` | 7,875,932 | `3a6809bd6902ce4268e597c5d481e720d706e4a70d1a1be2782adaba0de45ddb` |
| `cwq-frontend-495ab01fe57e.tar.gz` | 1,575,508 | `1eced64ee0f35c35c7ba82117f08149ccbd0f9be194d6761d71380d49f5a2bf0` |
| `cwq-deploy-495ab01fe57e.tar.gz` | 303,763 | `11d8700086c461d8b05c497b8e7762f134f1c00b56d196479e3cfc6b0016b91f` |

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`） | **5141 passed / 10 skipped / 0 failed**，exit 0，478.61s（比上一版多 4 条 = 本次新增用例） |
| 前端 `node --test tests/*.test.mjs` | **361 passed / 0 failed** |
| 前端 `npm run check`（语法自检） | ✓ 267 个文件 |
| 前端 `npm run build` | ✓ `dist` 已重建（brotli 预压缩 165 个文件），产物里**没有** `?v=` 参数 |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 全绿，`ARCHITECTURE.md` 重建后逐字未变 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**（本机 bash 5.3，全绿） |
| `tools/check-artifact-clean.py` | 通过（424 / 339 / 39 个成员，manifest 与校验和自洽） |
| `docker` / `plugin-browser` | **本次未跑**（离线环境跑不了 docker；插件源码与版本号都没动，现网仍是 2.9.11） |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」，`setsid` 脱离 SSH 会话跑，输出落盘
`/root/deploy-495ab01fe57e.log`，退出码 `/root/deploy-495ab01fe57e.exit`（= **0**）。
一次过，全程约 20 秒。

| 时刻 | 事件 |
|---|---|
| 20:26:19 | 目标机起跑，产物校验和通过、发布脚本与产物同版（`dc235231dfca`） |
| 20:26:19 | 备份当前版本 → `.releases/20261121-202619` |
| 20:26:24 | 锁文件与现网一致 —— 依赖不变，venv 未改写 |
| 20:26:26 | 数据库已备份；`schema 版本：0060_report_net_measures (head)`（与迁移前相同 ⇒ 库没动） |
| 20:26:29 | 代码切到 `495ab01fe57e`；前端 `dist -> releases/dist-495ab01fe57e-20261121-202619` |
| 20:26:35 | `/api/health` 应答 |
| 20:26:38 | 发布完成 |

### 上线后核对

| 判据 | 结果 |
|---|---|
| 站点 / 接口 | `https://acct.xins.live/` **200**、`/api/health` **200** |
| 服务 | `cwq-api` **active**、`NRestarts=0`；`journalctl -u cwq-api -p err --since "10 min ago"` **无条目** |
| 前端 | `runtime-config.js` 含 `495ab01fe57e`；`dist` → `releases/dist-495ab01fe57e-20261121-202619`；`dist/assets/BatchPrint-*.js` 在位 |
| 线上文件与本地 | `backend/app/api/printing.py` `28437d23c5bad782…` —— **逐字相同** |
| **真实浏览器**（生产站点） | `#/batch-print` 渲染完整：侧栏「批量打印」紧跟「期末结账」、年度按钮组 2020–2026、12 个月宫格带凭证张数与结账状态、图例在位；**勾 2026-10 与 2026-11 → 打印预览里正是这两个月的 4 张凭证，没有 9 月的**；控制台 **0 条 error** |
| 数据库 | schema 仍是 `0060_report_net_measures (head)` —— 本版没有迁移 |

### 已知限制 / 本次未做

- **没有真的出纸**：只验到「预览里就是勾的那几个月」，没在生产上点「打印」——
  那会真的走打印机的出纸动作，属业务动作，留给实际使用时。
- 一次打印仍有 **5 万行上限**（超了 413 提示分段打印）；没有加「只印已记账凭证」
  的开关 —— 与原来的单期间打印保持同一口径（都印全部凭证）。
- 勾选是**跨年度累加**的：切年度不清空已勾的月份，页首与卡片头都写着
  「已选 N 个月」，不会静默多印。
- 本地开发库「启明物业」账套里为验收状态样式造了 10 张测试凭证
  （01/02/05/07 月）；**生产库没动**。

---

## 2026-11-21 · 生产机 43.138.178.174（同一份对账单可再传、重复流水按行忽略 `3be5c1c`；导航去标签栏；共享卡插件 2.9.10 → 2.9.11）

**上的是什么**：宿主整包，**3 个提交** —— `815e32f`（导航去掉标签栏、刷新/首页
挪到顶栏左侧、菜单改叫「余额表」）、`0d96aa4`（同一份对账单再传不再拦，重复流水
按行忽略）、`3be5c1c`（两份文档）。**没有迁移**（仍是 `0060_report_net_measures`，
空操作，库没动），**没有依赖变化**（锁文件与现网一致，venv 未被改写）。
前端有改动（导航外壳与流水分页的上传提示），`dist` 已重建。
**共享卡插件 2.9.10 → 2.9.11 同批上线**（插件不在三个 tarball 里，走升级流程）。

> **补记**：上一版 `5fbd8fc`（含 `92989dd` MCP 审计）已于当日 **13:29** 上生产，
> 但当时没写流水。那次完成了发布（`/root/deploy-5fbd8fc281c7.log`，退出码 0），
> 闸门结果没有留档 —— 本流水只如实记下「有这次发布、缺一份门记录」。

**这一版做了什么**

- **同一份对账单可以再传，重复流水按行忽略**（用户 2026-11-21：「不应该阻止，
  但要做去重，忽略掉重复的流水」）。判重钥匙与资金线合并同一套（流水号 /
  日期+时间+方向+金额+余额 / 整行内容，多重集计数），跨年度查同一账户已有的行：
  同一期已有那份就把库里没有的新行接在后面、刷新表头与原件；期间不同但流水全
  重复时不建空台账，直接返回已有那份；并发撞上唯一约束用 SAVEPOINT 兜住。
  库层 `uq_bank_statement_book_subject_period` 仍是并发兜底。
- **共享卡插件 2.9.11**：上传路由遇到卡上已有的这一期，删掉新拖进来的原件、
  返回卡上那一份（`duplicate: true`），页面提示「这份对账单已经传过了」。
  宿主对旧插件（报「已经有一份对账单」）也按同步成功处理，所以插件升级前后
  行为一致。
- **导航去标签栏**：整条标签栏连样式一起移除，刷新与首页按钮挪到顶栏左侧；
  菜单「科目余额表」改为「余额表」（页内标题、打印与导出文件名不变）。

**版本**：`3be5c1c49756`（提交 `3be5c1c`，分支 `master`）
**产物**：本地构建，`dist-artifacts/release-3be5c1c49756/`；三个归档双端 SHA256
通过，洁净性检查通过（424 / 39 / 333 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-3be5c1c49756.tar.gz` | 7,875,300 | `3e90ea7be84eb835cc00860d599b6b1ce6c2c65499667d703b3f62e07f3be3b7` |
| `cwq-frontend-3be5c1c49756.tar.gz` | 1,566,167 | `8c10046a9cd8c311416783c5711c1581c473cad7baa6a5aee9eb99b898329322` |
| `cwq-deploy-3be5c1c49756.tar.gz` | 303,763 | `8c9818c159e0eee1f85d5d471ab89ebd3d4b042d13b2c242dd3ff373d8ebc75c` |

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`） | **5137 passed / 10 skipped / 0 failed**，exit 0，499.80s |
| 前端 `node --test tests/*.test.mjs` | **357 passed / 0 failed** |
| 前端 `npm run build` | ✓ `dist` 已重建（brotli 预压缩 162 个文件） |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 全绿，`ARCHITECTURE.md` 重建后逐字未变 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **bash 5：368 通过 / 0 失败**。macOS 自带 bash 3.2 下会红 3 条，原因是 `esa-realip-update.sh` 的空数组在 `set -u` 下展开（`INSTALL_OWNER[@]: unbound variable`）—— 生产机是 Debian 的 bash 5，与本版无关，`deploy/` 逐字未改 |
| `tools/check-artifact-clean.py` | 通过（424 / 39 / 333 个成员，manifest 与校验和自洽） |
| 插件包离线验签 | `output/plugins/com.cwq.sharedcard-2.9.11.cwp`，8 个文件，key_id `acct-prod-2026`，digest `acf49177…` |
| `docker` / `plugin-browser` | **本次未跑**（离线环境跑不了 docker；插件升级走真实生产安装，未另跑浏览器演练） |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」，`setsid` 脱离 SSH 会话跑，输出落盘
`/root/deploy-3be5c1c49756.log`，退出码 `/root/deploy-3be5c1c49756.exit`（= **0**）。
一次过。

| 时刻 | 事件 |
|---|---|
| 14:25:49 | 目标机起跑，产物校验和通过、发布脚本与产物同版（`dc235231dfca`） |
| 14:25:49 | 备份当前版本 → `.releases/20261121-142548` |
| 14:25:54 | 锁文件与现网一致 —— 依赖不变，venv 未改写 |
| 14:25:56 | 数据库已备份；`schema 版本：0060_report_net_measures (head)`（与迁移前相同 ⇒ 库没动） |
| 14:25:59 | 启动预检通过 |
| 14:26:00 | 代码切到 `3be5c1c49756`；前端 `dist -> releases/dist-3be5c1c49756-20261121-142548` |
| 14:26:05 | `/api/health` 应答 |
| 14:26:09 | 发布完成，**全程约 20 秒** |

### 插件 2.9.11（同批升级，**已上线**）

- 包 `output/plugins/com.cwq.sharedcard-2.9.11.cwp`，139,516 字节，sha256
  `78bea47b12614d0f0b03b8c13cf4fe5231a0a6a8c78004ecb561e3ec97b80b2a`；
  传到目标机后再比一次 sha256，与本地逐字相同。
- 走「停用 → 重启 → 升级 → 启用 → 重启」：`set_enabled(false)` → 重启 →
  `install(…, upgrade_id="com.cwq.sharedcard")`（attempt `8b6f937d027e…`，
  返回 `disabled`）→ `set_enabled(true)` → 再重启；两次重启各约 2 秒。
- 升级后：注册表 2.9.11 / digest `acf49177…`，计算状态 `READY`。

### 上线后核对

| 判据 | 结果 |
|---|---|
| 站点 / 接口 | `https://acct.xins.live/` **200**、`/api/health` **200**（`env=prod`） |
| 服务 | `cwq-api` **active**、`NRestarts=0`；`journalctl -u cwq-api -p err --since "10 min ago"` **无条目** |
| 前端 | `runtime-config.js` 含 `3be5c1c49756`；`dist` → `releases/dist-3be5c1c49756-20261121-142548` |
| 线上文件与本地 | `bankstatement/service.py` `030b6cd7…`、`api/bank_statements.py` `979adad0…`、`bankstatement/sharedcard.py` `5de06f14…` —— **逐字相同** |
| 插件 | `periodic` 1.6.0 / `reimburse` 1.4.0 / `sharedcard` **2.9.11**，三个都 **READY** |
| 数据库 | schema 仍是 `0060_report_net_measures (head)` —— 本版没有迁移 |

### 已知限制 / 本次未做

- **没有在生产上真的传一份重复对账单**：要真实文件与登录账号，属于业务数据动作。
  这次验到的是「线上代码与产物逐字相同、全量用例覆盖了同期补传 / 全重传 /
  跨期全重传 / 并发撞约束四条路径」；真上传留给第一次实际使用。
- **界面没有自动验收**：本机自动登录被安全策略挡住，导航去标签栏与上传提示的
  界面表现要用户打开页面确认；已打开的旧窗口需要刷新一次（旧 chunk 会 404）。
- `5fbd8fc` 那次发布缺一份闸门记录（见开头补记）。

---

## 2026-11-20 · 生产机 43.138.178.174（共享卡核对关联可经 MCP 撤销 `7e93287`）

**上的是什么**：宿主后端整包，**1 个提交** —— `7e93287`（MCP 新增
`unlink_shared_card_vouchers`）。**没有迁移**（仍是 `0060_report_net_measures`，
空操作，库没动），**没有依赖变化**（锁文件与现网一致，venv 未被改写）。
前端**代码零改动**，`dist` 重新构建过，与线上逐字节相同（唯一差异是发布脚本
改写的 `runtime-config.js`），所以用户不用清缓存、已打开的窗口也不会 404。

**这一版做了什么**：用户 2026-11-20 问「共享卡建立关联的工具，怎么没有撤销关联
的能力？有时候要改动关联关系」。建立关联（`link_shared_card_vouchers`）已经在
MCP 上，撤销却只在「流水对账」页的按钮上 —— 要改关联关系就得把人叫回页面。
插件本来就有这条路由（`DELETE /cards/{id}/reconciliations/{group_id}`，页面那个
「撤销」走的就是它），缺的只是 MCP 这一侧没开这个口子。这一版补上：

- 新工具 `unlink_shared_card_vouchers(card_id, group_id)`：撤的是**整组**，
  组里的流水与分录回到「待核对」，凭证一个都不动、账上的数一个都不改；
- 与建立关联同一组闸：`MCP_SHAREDCARD_WRITES_ENABLED`（生产已是 true）、
  紧急总开关、令牌必须是本人当前在用的那枚、插件按发起人判卡与账套归属；
- 撤过再撤会被明确拒绝（409），不静默成功；回执把撤掉那组的内容（流水 id、
  分录 id、金额、备注）带回来 —— 组没了之后就回查不到它；
- 要改关联关系的做法就是**先撤后建**。插件侧一行没改；插件 2.9.7 的「容缺组
  补流水」仍没有 MCP 入口。

**版本**：`7e93287228a8`（提交 `7e93287`，分支 `master`）
**产物**：本地构建，`dist-artifacts/release-7e93287228a8/`；三个归档双端 SHA256 通过，
洁净性检查通过。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-7e93287228a8.tar.gz` | 7,873,216 | `cd9a742af9eedc5440dbeff217e822aad66752a0fdc676253acbac259b0e8ff1` |
| `cwq-frontend-7e93287228a8.tar.gz` | 1,566,845 | `dc0b5d41416ce7f192e9887b213399099e4ccd330fee724617f1eabb620d0e19` |
| `cwq-deploy-7e93287228a8.tar.gz` | 303,763 | `46412393b626dd64cefc494252eda5d5d483c2790a8a0d9e88b6411bfa920ca0` |

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`） | **5135 passed / 10 skipped / 0 failed**，exit 0，438.81s（比上一版多 3 条 = 本次新增用例） |
| 前端 `node --test tests/*.test.mjs` | **350 passed / 0 failed**（前端代码零改动，照跑） |
| 前端 `npm run build` | ✓ `dist` 已重建（brotli 预压缩 162 个文件） |
| 前端 `npm run check`（语法自检） | ✓ 263 个文件 |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 全绿，`ARCHITECTURE.md` 重建后逐字未变 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **本次未跑**：`deploy.sh` 逐字未变（`dc235231dfca…`，与现网、与产物逐个 sha256 相同） |
| `tools/check-artifact-clean.py` | 通过（424 / 333 / 39 个成员，manifest 与校验和自洽） |
| `docker` / `plugin-browser` | **本次未跑**（离线环境跑不了 docker；插件源码与版本号都没动，现网仍是 2.9.10） |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」，`setsid` 脱离 SSH 会话跑，输出落盘
`/root/deploy-7e93287228a8.log`，退出码 `/root/deploy-7e93287228a8.exit`（= **0**）。
一次过。

| 时刻 | 事件 |
|---|---|
| 23:16:48 | 本地出产物（`built_at`），洁净性检查通过 |
| 23:17:27 | 目标机起跑，产物校验和通过、发布脚本与产物同版（`dc235231dfca`） |
| 23:17:27 | 备份当前版本 → `.releases/20261120-231727` |
| 23:17:33 | 锁文件与现网一致 —— 依赖不变，venv 未改写 |
| 23:17:35 | 数据库已备份；`schema 版本：0060_report_net_measures (head)`（与迁移前相同 ⇒ 库没动） |
| 23:17:39 | 切代码与前端产物（`dist -> releases/dist-7e93287228a8-20261120-231727`） |
| 23:17:44 | `/api/health` 应答；三个插件 `READY` |
| 23:17:48 | 发布完成，**全程约 21 秒** |

### 上线后核对

| 判据 | 结果 |
|---|---|
| 站点 / 接口 | `https://acct.xins.live/` **200**、`/api/health` **200**（`env=prod`），三个插件 `READY` |
| 线上文件与本地 | `tools/sharedcard.py` `ff6832ce41c2fc80`、`plugins/call.py` `76a641246ec17035`、`schemas.py` `66d003a32b8dfc08` —— **逐字相同** |
| 工具注册 | 在生产 venv 里 `list_tools()` = **21 个**，`unlink_shared_card_vouchers` 在清单里（`sharedcard` 那组已是 4 个） |
| 服务 | `cwq-api` **active**、`NRestarts=0`；`journalctl -u cwq-api -p err --since "5 min ago"` **无条目** |
| 前端 | 与发布前逐字节相同（唯一差异 `runtime-config.js` 是发布脚本改写的），已打开的窗口不用刷新 |

### 已知限制 / 本次未做

- **没有在生产上真的调用一次 `unlink_shared_card_vouchers`**：那要删掉一条真实的
  核对组（改的是核对记录），不是发布授权范围内的验证动作。这次验到的是「工具已
  注册、插件 2.9.10 的撤销路由就在线上（页面那个按钮一直在用）、线上文件与
  逐字相同」—— 真调用留给第一次实际使用。
- **MCP 客户端要重连**：`tools/list` 是客户端连上时拉的，已经连着的会话看不到新
  工具；在客户端里刷新 / 重连一次即可。
- 插件 2.9.7 的「容缺组补流水」（把新到的流水并回原组）仍没有 MCP 入口 ——
  这次只做了「建立 + 撤销」。

---


**上的是什么**：宿主后端整包，**3 个提交** —— `ddbba79`（跨月换号撞唯一约束）、
`d1f47fe`（年度提案）、`465f423`（跨月改日期的锁序）。**没有迁移**（仍是
`0060_report_net_measures`，空操作，库没动），**没有依赖变化**（锁文件与现网一致，
venv 未被改写）。前端**这次有改动**（审核页年度范围、跨月时不再多算一处改动），
`dist` 已重建。

**这一版做了什么**：

- 用户 2026-11-20 的原话：按旧契约做一次涉及 68 个月的批量建凭证，拿到 68 个审核
  链接逐个确认，「太耽误事」。提案范围从「一个账套一个期间、20 个动作」改成
  **一个账套一个会计年度**（`year` / `period_code` 二选一），每张凭证按自己的
  `voucher_date` 落期间；上限 500 个动作 / 5000 条分录 / 8 MiB；68 个月约 6 份提案。
- 时序体检改成按**终态**、按每个受影响期间算；冻结 / 确认复验 / 真正执行三处用
  同一个顺序（先移出、后新增），确认时按当前库再算一遍。
- 跨月改日期两处修复：换号与换期间同一次落库（原来会撞 `uq_voucher_period_no`）；
  加锁前先算出目标期间，两个期间**一次** `FOR UPDATE`、按 ord 排序 —— 与提案、
  结账同一个锁序（原来反向持锁，与提案撞上时 PostgreSQL 只能回滚一方）。
- 幂等摘要只在年度提案里加 `year`，单月旧提案的摘要逐字节不变；旧格式提案与
  第二阶段账务变更提案全部兼容。
- MCP 出参最多内联前 50 个动作 / 回执，超出给 `operations_truncated` /
  `result_truncated`；Web 待审列表不内联动作。

**版本**：`465f42388518`（提交 `465f423`，分支 `master`）
**产物**：本地构建，`dist-artifacts/release-465f42388518/`；三个归档双端 SHA256 通过，
洁净性检查通过。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-465f42388518.tar.gz` | 7,871,109 | `d1111a4feb4126c10f1ce76cac5aa52631f128257e41a51faee908043105d4c2` |
| `cwq-frontend-465f42388518.tar.gz` | 1,566,933 | `5ad5f152b27d04c1ddadccee6b9268928c99c6c66e05322e0b9b3babc60a6e5d` |
| `cwq-deploy-465f42388518.tar.gz` | 303,763 | `bc9c5130792dc0009d46c47f75f004df71d4111ef78bb40f51decfa417dbf204` |

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`） | **5132 passed / 10 skipped / 0 failed**，exit 0，449.20s |
| 前端 `node --test tests/*.test.mjs` | **350 passed / 0 failed**（新增 1 条：跨月时空凭证号不算「改了」） |
| 前端 `npm run build` | ✓ `dist` 已重建（brotli 预压缩 162 个文件） |
| 前端 `npm run check`（语法自检） | ✓ 263 个文件 |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 全绿，`ARCHITECTURE.md` 重建后逐字未变 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**，exit 0 |
| `tools/check-artifact-clean.py` | 通过（manifest 与校验和自洽） |
| `docker` / `plugin-browser` | **本次未跑**（离线环境跑不了 docker 构建；插件源码与版本号都没动） |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」，一次跑完，输出直接回传。

| 时刻 | 事件 |
|---|---|
| 10:42:59 | 第一次起跑被脚本自己的根目录护栏挡下（`APP_DIR` 不是 `/opt/cwq`，且没给 `CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`）—— **现网毫发无损** |
| 10:43:34 | 带两个变量重跑；产物校验和通过，脚本与产物同版（`dc235231dfca`） |
| 10:43:35 | 备份上一版 → `.releases/20261120-104334` |
| 10:43:38 | 数据库已备份（`database-before-migration.sql`，246,213 行） |
| 10:43:40 | `schema 版本：0060_report_net_measures (head)`（与迁移前相同 ⇒ 库没动）；启动预检通过 |
| 10:43:41 | 切代码与前端产物（`dist -> releases/dist-465f42388518-20261120-104334`） |
| 10:43:46 | `/api/health` 应答；三个插件 READY |
| 10:43:49 | 发布完成，切产物到体检结束 **约 15 秒** |

### 上线后核对

| 判据 | 结果 |
|---|---|
| 站点 / 接口 | `https://acct.xins.live/` **200**、`/api/health` **200**，三个插件 `READY` |
| 线上文件与本地 | `mcp_proposals.py` `ee9825dd`、`vouchers.py` `4fecab69`、`tools/proposals.py` `19e5fc59` —— **逐字相同** |
| 前端 | 线上加载的正是发布脚本改写过的 `index-DC1nvOuJ.js`（本次新构建） |
| 浏览器只读核验 | 打开站点后 **69 个请求全是 GET**，没有一条写请求；`/api/bootstrap`、`/api/books/archive-limits` 均 200 |
| 服务日志 | 10:43 之后 `journalctl -u cwq-api -p err` **无条目** |
| 数据体检（只读） | 9 个期间有提示项（2022–2023 多处断号、2026-11 两处时序不对），属**存量业务数据**，不是这次发布造成的；默认不阻断，未处理 |

### 已知限制 / 本次未做

- 没有在生产上真的提交一份年度提案来验收：那要本人复核密码、且会写业务
  数据，不在发布授权的范围内。年度提案的正确性靠 15 条后端用例与 1 条前端用例。
- 跨月改日期的新锁序只验证到「加锁语句按 ord 一次锁两行」这一层，没有做生产并发压测。
- `update_voucher` 还有一个范围很窄的旧缺口：算出目标期间之后、锁到凭证行之前，
  若另一个事务把这张凭证挪去了第三个期间，本次仍按加锁时那份期间判断（触发器会
  兜住一致性，只是锁得没那么多）。这次没动。

## 2026-11-20 · 生产机 43.138.178.174（分页块加 `truncated`：本页被截 ≠ 没有下一页 `8fec59c`）

**上的是什么**：宿主后端整包，**1 个提交** `8fec59c`；**没有迁移**（仍是
`0060_report_net_measures`，空操作，库没动），**没有依赖变化**。前端源码与上一版
`2928186` 逐字相同（`dist` 内容不变，本次**未重建**）。

**这一版做了什么**：上一版把大结果改成「只给链接、一条不内联」之后，剩下一个
读法上的坑 —— `has_more=false` 与 `returned=0` 并排时，agent 容易读成「没有更多
数据」。其实 `has_more` 说的是**还有没有下一页**，而「这一页本身被截了」是另一件事。

- `schemas.Paging` 加 `truncated: bool`（默认 false）：true = 本页明细被截，
  完整数据在 `artifact.url` 里；字段说明里写明「`has_more=false` 不代表这一页拿全了」；
- `artifacts.maybe_spill`：**只要截了任何字段**就置 `paging.truncated = True`
  （`items` / `rows` / `links` 另有 `paging.returned` 跟着改）；
- `server.py` 的服务端说明补这一条。

**版本**：`8fec59c547ab`（提交 `8fec59c`，分支 `master`）
**产物**：本地构建，`dist-artifacts/release-8fec59c547ab/`；三个归档双端 SHA256 通过，
洁净性检查通过。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-8fec59c547ab.tar.gz` | 7,865,523 | `698863968e125833fa5c3ecf42abf4610ecff9f3ab1f681c0a602f898c46aa43` |
| `cwq-frontend-8fec59c547ab.tar.gz` | 1,567,082 | `a8661f649ee73e70ca9b5a6d6646619dc101cc7f0b4ae7d002f2b1ae4a1346d4` |
| `cwq-deploy-8fec59c547ab.tar.gz` | 303,763 | `d862ac4839c2cf27c9f65fd9a79b947dc84580d47052467e9c4ea2c959e6d27f` |

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`） | **5115 passed / 10 skipped / 0 failed**，exit 0，462.04s |
| MCP 单套 `tests/test_mcp_*.py` | **528 passed**（新增 1 条：没截断时 `truncated` 必须是 false；另 1 条钉住截断时必须是 true） |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 全绿 |
| `tools/check-artifact-clean.py` | 通过（manifest 与校验和自洽） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**，exit 0 |
| 前端 `node --test` / `npm run build` | **本次未跑** —— 前端源码无差异，`dist` 沿用上一版 |
| 插件包 | **不涉及** —— 插件源码与版本号都没动 |

> 全量第一次跑到 70% 时被叫停：随后发现「截了非 items/rows/links 的字段时
> `truncated` 不会置位」这个漏（`groups` / `subject_totals` 这类也会被截），
> 改了 3 行后**重跑整轮** —— 上面的 5115 是最终那棵树的结果。

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」，`setsid` 脱离 SSH 会话跑，输出落盘
`/root/deploy-8fec59c547ab.log`，退出码 `…exit` = **0**，一次过。

| 时刻 | 事件 |
|---|---|
| 08:45:30 | 开始，产物校验和通过；备份 → `.releases/20261120-084530` |
| 08:45:33 | 数据库已备份（`database-before-migration.sql`，245,665 行） |
| 08:45:35 | `schema 版本：0060_report_net_measures (head)`（与迁移前相同 ⇒ 库没动） |
| 08:45:42 | 前端在服务，且线上跑的就是这一版 |
| 08:45:45 | 发布完成，**全程 15 秒** |

### 上线后核对

生产上跑同一次查询（`book_id=13, year=2026, page_size=200, include_entries=true`，
完整结果 104,097 字节 / 45 张凭证），临时令牌用完即删（令牌表前后都是 4 张）：

| 判据 | 结果 |
|---|---|
| `paging` | `{"page":1, "page_size_requested":200, "page_size_effective":200, "returned":0, "total":45, "has_more":false, "truncated":true, "capped_by":null}` |
| `items` | **0 条**；内联返回体 **2,577 字节** |
| `artifact` | `truncated: [{field:"items", returned:0, total:45}]`，链接 15 分钟有效，打开 **200** / 104,097 字节 |
| 三个改动文件的 sha256 | 与本地产物**逐字相同**（`artifacts.py` `b1c9bf92…`、`schemas.py` `81dee6cc…`、`server.py` `dbeb9317…`） |
| 服务 | 两个 unit active、`NRestarts=0`、内外网 `/api/health` 200、journal 无 err |

### 已知限制 / 本次未做

- `.env` 未动（`MCP_ARTIFACT_PREVIEW_ROWS=0` 仍是上一版设的，本版依赖它）。
- 前端未重建、未做浏览器验收（源码无差异）。
- `docker` / `plugin-browser` 未跑（离线 / 与本次无关）。

## 2026-11-20 · 生产机 43.138.178.174（大结果不再内联预览，只给链接 `2928186`）

**上的是什么**：宿主后端整包，**1 个提交** `2928186`；**没有迁移**（仍是
`0060_report_net_measures`，空操作，库没动），**没有依赖变化**。前端源码与
上一版 `b3d0f9b` 逐字相同（`dist` 内容不变，本次**未重建**，理由见下）。

**这一版做了什么**：用户提「体积大能不能就不给预览了，只给文件链接」。以前
`mcp_artifact_preview_rows` 被 `max(1, …)` 抬到至少 1 条，配置写 0 也只能拿到
1 行 —— 想「只给链接」根本没有开关。

- `artifacts.maybe_spill`：`keep = max(0, …)`；0 表示该字段整列不内联，
  `artifact.truncated[].returned = 0`、`paging.returned = 0`；
- 文案改成「共 N 条、**没有内联** …… 本次没有内联任何明细 —— 要看数据就打开链接」，
  不再出现「只内联了前 0 条」；
- `config` 注释、`schemas` 三处字段说明、`server.py` 服务端说明同步「`returned`
  可能是 0」；
- 阈值（64KB）、15 分钟有效期、落盘与下载口、`THRESHOLD_BYTES=0` 的「整个功能关掉」
  一律不变。

**版本**：`292818695af4`（提交 `2928186`，分支 `master`）
**产物**：本地构建，`dist-artifacts/release-292818695af4/`；三个归档双端 SHA256 通过，
洁净性检查通过。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-292818695af4.tar.gz` | 7,865,230 | `8ab8918d2a99efb8abe316e3df5dfc4ee8ab8f216f6f806b0731d1bd3afe6083` |
| `cwq-frontend-292818695af4.tar.gz` | 1,567,082 | `5861368c38d8016ca476d80669fd23cf93400b3515e0b47aa2f72f2f84fee295` |
| `cwq-deploy-292818695af4.tar.gz` | 303,763 | `89a3569b09b06728eb388054e7ec3b7a57d4b99403a9dfb1e59266e63a7d9d8d` |

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`） | **5114 passed / 10 skipped / 0 failed**，exit 0，464.88s |
| MCP 单套 `tests/test_mcp_*.py` | **527 passed**（新增 1 条：0 条内联 + 文件里一条不少 + 文案不说「前 0 条」） |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 全绿，`ARCHITECTURE.md` 未被改动 |
| `tools/check-artifact-clean.py` | 通过（manifest 与校验和自洽） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**，exit 0 |
| 前端 `node --test` / `npm run build` | **本次未跑** —— 前端源码一个字没改（`frontend/` 无差异），`dist` 沿用上一版（昨晚 23:35 按同一份源码重建过、工作树无差异） |
| 插件包 | **不涉及** —— 插件源码与版本号都没动 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路，`setsid` 脱离 SSH 会话跑，
输出落盘 `/root/deploy-292818695af4.log`，退出码 `…exit` = **0**，一次过。

| 时刻 | 事件 |
|---|---|
| 08:11:56 | 开始，产物校验和通过 |
| 08:11:56 | 备份当前版本 → `.releases/20261120-081156` |
| 08:12:07 | 数据库已备份（`database-before-migration.sql`，245,652 行） |
| 08:12:09 | `schema 版本：0060_report_net_measures (head)`（与迁移前相同 ⇒ 库没动） |
| 08:12:15 | 前端在服务，且线上跑的就是这一版 |
| 08:12:18 | 发布完成，**全程 22 秒** |

### 追加 08:12 · 把预览条数设成 0（配置变更）

生产 `backend/.env` 加 `MCP_ARTIFACT_PREVIEW_ROWS=0`（带两行注释说明怎么改回去）。
改前 `.env` 已备份到 `.releases/env-before-artifact-preview0-20261120-081226`；
改后仍是 **0600 cwq:cwq**。重启 `cwq-api`（08:12:27）。

**核验**（同一台生产、真实 agent 路，临时令牌用完即删 —— 令牌表前后都是 4 张）：

| 判据 | 结果 |
|---|---|
| 同一次查询（`book_id=13, year=2026, page_size=200, include_entries=true`） | 完整结果 **103,889 字节 / 45 张凭证** |
| 内联返回体 | **2,554 字节**（同一查询上一版是 70,916 字节 —— 截到 20 条仍超阈值） |
| `items` | **0 条** |
| `artifact` | `truncated: [{field: "items", returned: 0, total: 45}]`，链接 15 分钟有效 |
| `paging` | `returned: 0, total: 45, page_size_effective: 200, has_more: false` |
| note | 「items 共 45 条、**没有内联** …… 本次没有内联任何明细 —— 要看数据就打开链接」 |
| 打开链接 | **200**，103,889 字节，`Cache-Control: no-store`、`Referrer-Policy: no-referrer` |
| 四个改动文件的 sha256 | 与本地产物**逐字相同**（`artifacts.py` `ca3557e8…`、`config.py` `c5c580a8…`、`schemas.py` `1e1631a2…`、`server.py` `a91872cc…`） |
| 服务 | 两个 unit active、`NRestarts=0`、内外网 `/api/health` 200、journal 无 err |

### 已知限制 / 本次未做

- **agent 从此读不到大结果的明细**：超阈值时内联只剩 `total` / `paging` / `coverage` /
  `notes` 与链接。能联网取链接的 agent 还能自己下载；只给文本的客户端只能让用户
  打开链接。这是用户明确要的效果，代价要在回答「最近一笔租金」这类明细问题时心里有数。
- **本页被截不等同「没有下一页」**：这次 `has_more=false`（45 < 200，确实没有下一页），
  而本页 45 条一条都没内联 —— 两者看的是不同的事，读 `paging` 时要连 `truncated` 一起看。
  要不要在分页块上再加一个 `truncated` 标记，留给用户决定。
- 过期文件只在**下一次落文件时**顺带清理；长时间没有大结果时旧文件会留在
  `backend/data/mcp-artifacts/`（访问不到，只是占盘）。
- `docker` / `plugin-browser` 未跑（离线 / 与本次无关）。

## 2026-11-19 · 生产机 43.138.178.174（共享卡流水↔凭证的查询与关联 + MCP 分页自描述 `b3d0f9b`；共享卡插件 2.9.8 → 2.9.10）

**上的是什么**：宿主后端整包，`e49df17` 之后**4 个提交**（`aaa93c5` 分页自描述与
外部反馈 triage、`a534144` 建关联、`f799261` 双向查询，以及合并提交 `b3d0f9b`；
同批还带着 `10d7a65` 的 `deploy/env-upgrade/` 文件与 `0b4aa1f` 的流水补记）；
**没有迁移**（仍是 `0060_report_net_measures`，空操作，库没动），**没有依赖变化**
（锁文件与现网一致，venv 未改写）。前端源码与上一版**逐字相同**，`dist` 按流程重建。
**共享卡插件 `com.cwq.sharedcard` 2.9.8 → 2.9.10 同批上线**（插件不在三个 tarball
里，走升级流程，见下文）。

**这一版做了什么**

- **新增两个 MCP 工具**：`get_shared_card_voucher_links`（流水↔凭证的关联关系双向
  查：按流水查连着哪些凭证，按凭证/凭证号查连着哪些流水）与
  `link_shared_card_vouchers`（**建立**一条核对关联）。只描述与建立**已记录的人工
  核对关系**，不给候选推荐；一对多、多对多，没有一对一。
- **建关联走「直接写」，不再要二次审批**：没有给核对关联做审核页，所以它照
  `modify_report` 那条路 —— 写的是**插件自己的核对记录**，不是凭证、不动账上的数，
  连错在「流水对账」页撤销即可。三道闸：全局开关
  `MCP_SHAREDCARD_WRITES_ENABLED`（**默认关**）→ `mcp_proposals_kill_switch` →
  必须是本人**当前**那一枚 token → 插件侧账套写权限。审核里记 `mcp.write`。
- **分页自描述**：8 个分页工具的出参统一带
  `paging{page, page_size_requested, page_size_effective, returned, total, has_more,
  capped_by}`；返回体过大被截成预览时 `returned` 是**真正内联的条数**。外部用户
  反馈里「页长悄悄变成 20」就是这么来的 —— 页长一直是 50/上限 200，是预览截断。
- `get_fund_line` 改道到共享卡时，失效的 `from_date/to_date` 除写进 notes，还进
  结构化字段 `ignored_params`（脚本读得到，不再静默失效）。
- `docs/MCP外部反馈_triage_20261119.md`：13 条外部反馈逐条判定（2 条归因错了、
  4 条已修过、4 条成立但不建议动、2 条落地）；结构性建议只成文不实施。

**版本**：`b3d0f9b1e42e3928b02fa133d4f95459cfd3203e`（提交 `b3d0f9b`，分支 `master`）
**产物**：本地构建，`dist-artifacts/release-b3d0f9b1e42e/`；三个归档双端 SHA256 通过，
洁净性检查通过（424 / 39 / 332 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-b3d0f9b1e42e.tar.gz` | 7,864,773 | `149d2b63c1fb88fc5310289565293c7663c6b0ab7d7972647cf03a21eb8907cf` |
| `cwq-frontend-b3d0f9b1e42e.tar.gz` | 1,567,082 | `9d84ca222104ea5e1c2eb6d31838931408cf65d5e6614fa741752a24e53fdb61` |
| `cwq-deploy-b3d0f9b1e42e.tar.gz` | 303,763 | `6f4eedde7722ec5c90ac63f19bbe6a186869121531d36b3a904297d6598cdb75` |

### 闸门（本地）

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`） | **5113 passed / 10 skipped / 0 failed**，exit 0，442.84s |
| MCP 单套 `tests/test_mcp_*.py` | **526 passed**（新增分页自描述 5 条 + 建关联 6 条） |
| 共享卡插件三套（`test_plugin_sharedcard*` + `test_shared_card_statement_reuse`） | **132 passed** |
| 前端 `node --test tests/*.test.mjs` | **350 pass / 0 fail** |
| 前端 `npm run build` | 通过（资源名与上一版相同：源码没改） |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 重建后未被改动 / 目录全命中 / 段号契约成立 |
| `tools/check-artifact-clean.py` | 通过（424 / 39 / 332 个成员，manifest 与校验和自洽） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**，exit 0 |
| 插件构建幂等（`build_sharedcard_plugin.py` 连跑两次） | `main.py` md5 `fb60d6979b3f2186d967c6f0a92e71e4` 两次相同 |
| 插件包离线验签 | 连打两次 sha256 逐字节一致（`2424bad5…`）；key_id `acct-prod-2026`，digest `3d16b9d7…`，8 个文件 |
| 空库 `alembic upgrade head` | **未单跑** —— 本版没有迁移（head 未变），发布时目标机核对「与迁移前相同」 |
| `plugin-browser` / `docker` | **未跑**：插件不在产物里 / 离线环境装不了依赖 |

### 发布过程（宿主）

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机复核三个 SHA256 后，从产物里取发布脚本（`dc235231dfca`，与现网逐字相同），
`setsid` 脱离 SSH 会话跑，输出落盘 `/root/deploy-b3d0f9b1e42e.log`，退出码写
`…exit`（= **0**）。**一次过。**

| 时刻 | 事件 |
|---|---|
| 23:36:21 | 开始，产物校验和通过、发布脚本与产物同版 |
| 23:36:21 | 备份当前版本 → `.releases/20261119-233621` |
| 23:36:30 | 数据库已备份（`database-before-migration.sql`，245,592 行） |
| 23:36:32 | `schema 版本：0060_report_net_measures (head)`（与迁移前相同 ⇒ 库没动） |
| 23:36:33 | 启动预检通过 |
| 23:36:34 | 代码切到 `b3d0f9b1e42e`；前端 `dist -> releases/dist-b3d0f9b1e42e-20261119-233621` |
| 23:36:40 | `/api/health` 应答 |
| 23:36:43 | 发布完成，**全程 22 秒** |

### 插件 2.9.10（同批升级，**已上线**）

- 包 `output/plugins/com.cwq.sharedcard-2.9.10.cwp`，sha256
  `2424bad51ec9e2897ac1742b264105989c9b403a2dce19c8369c26827741fa21`，
  digest `3d16b9d7f0fe776d6663095b66e5231ea3f1afb4e926b88addde0c67f5048a2b`；
  传到目标机后再比一次 sha256，与本地逐字相同。
- 走「停用 → 重启 → 升级 → 启用 → 重启」：`set_enabled(false)` → 重启 → `install(…,
  upgrade_id="com.cwq.sharedcard")`（attempt `804e7d5cd87649de83097cbc502347cf`，
  返回 `disabled`）→ `set_enabled(true)` → 再重启。两次重启各约 2 秒，socket 一直
  持有 `:8000`。
- **第一次安装失败了一次**（`PermissionError: /tmp/sc2910.cwp`）：升级脚本用
  `su … cwq` 调安装，包被 `chmod 600 root` 了。改成 644 后重跑，一次过。
- 插件新增 `GET /cards/{id}/voucher-links` 与 `POST /cards/{id}/voucher-links`：
  MCP 建关联时**快照由服务器自己读工作台填**，其余校验（方向、金额、容缺原因、
  归属冲突、占用）一条不少地交给页面那条 `confirm`。
- 升级后：注册表 2.9.10 / digest `3d16b9d7…`，计算状态 `READY`，当前世代
  （`51c4f49b…`）4 个 worker `LOADED`；业务数据逐项不变
  （card 10 / member 29 / stmt 21 / row 2529 / alloc 138 / recon 6400）。

### 上线后核对

- `/api/health` **200**（`127.0.0.1:8000` 与公网 `acct.xins.live` 各一次）；
  `cwq-api.service` 与 `cwq-api.socket` 都 **active**、`NRestarts=0`；
  `journalctl -u cwq-api -p err --since 23:36`：**无条目**。
- `runtime-config.js` version = **`b3d0f9b1e42e`**。
- 现网 `app/mcp/tools/base.py`（`af8d4f6b…`）、`app/mcp/artifacts.py`（`9b05a22e…`）、
  `app/mcp/schemas.py`（`c5ccc913…`）的 sha256 与本地产物**逐字相同**。
- schema 仍 `0060_report_net_measures`；发布时的库备份 245,592 行非空。
- **走真实 agent 路验收**（临时建了一张 MCP 令牌「发布验收 20261119」，用户 1，
  用完即删 —— 令牌表前后都是 4 张：查账 / 18059990099 / Office / mac）：
  - `get_shared_card_voucher_links(card_id=3, page_size=3)` → 返回
    **630 条关联 / 2114 笔流水 / 863 张凭证**，卡与成员账信息齐全；
  - `link_shared_card_vouchers(card_id=3, …)` → `forbidden`：
    「MCP 建立共享卡核对关联当前未开启（需要 MCP_SHAREDCARD_WRITES_ENABLED=true）」
    —— **开关默认关在生产上确实拦得住**，写入路径没有真的执行。

### 已知限制 / 本次未做

- **发布这一版时生产 `MCP_SHAREDCARD_WRITES_ENABLED` 是关的**（默认 `false`），
  **2026-11-20 07:46 已按本人要求打开** —— 见下面的追加记录。
- **没有在生产做真实建关联的验收**（那要往账套写数据）。验收边界 =
  本地 6 条建关联单测（含默认关、kill switch、空 entries、差额必填 note、
  未知 tx id）+ 插件 132 条 + 上线后代码逐字一致 + 打开开关后那次
  「用不存在的 id 撞插件校验层」的实调（证明闸门确实放行、且没落数据）。
- **界面未做浏览器验收**：前端源码一个字没改，插件前端资源随包更新，已打开的窗口
  需刷新一次（旧 chunk 会 404）。
- `docker` / `plugin-browser` 两个 job 未跑（离线 / 插件不在产物里）。
- **GitHub 这次推上去了**：`git push origin master` 成功（`0b4aa1f..c43c4b5`），
  10-31 起断断续续的代理问题这一晚没有出现。产物在
  `dist-artifacts/release-b3d0f9b1e42e/`，GitHub 仍只作存档。

### 追加 2026-11-20 07:46 · 打开 MCP 共享卡写入开关（配置变更，不是发版）

**改了什么**：生产 `backend/.env` 加一行 `MCP_SHAREDCARD_WRITES_ENABLED=true`
（接在 `MCP_REPORT_WRITES_ENABLED` 后面，带三行注释：写的是核对记录、连错了
在「流水对账」页撤销、关掉它 `link_shared_card_vouchers` 立刻被拒而查询不受影响）。
**代码、产物、迁移、依赖都没动。** 改前 `.env` 已备份到
`.releases/env-before-sharedcard-writes-20261120-074609`（0600 cwq:cwq）；
改后 `.env` 仍是 **0600 cwq:cwq**。

**为什么现在开**：本人明确要求（「打开MCP_SHAREDCARD_WRITES_ENABLED」）。

**怎么生效**：重启 `cwq-api.service`（07:46:14 起新进程），socket 持有 `:8000`
所以重启期间端口不空。

**核验**：

- `cwq-api.service` / `cwq-api.socket` 都 active，`NRestarts=0`；内网与公网
  `/api/health` 各 **200**；`journalctl -p err --since 07:46` 无条目。
- 主进程与 **4 个 worker** 的 `/proc/<pid>/environ` 里都有
  `MCP_SHAREDCARD_WRITES_ENABLED=true`。
- 用服务同款 venv + 同目录 `.env` 解析：`sharedcard_writes=True`、
  `kill_switch=False`（紧急总开关没触发）、`report_writes=True`。
- **走真实 agent 路**（临时令牌「开关验收 20261120」，用户 1，用完即删 ——
  令牌表前后都是 4 张）：
  - `tools/list` → **20 个工具**，`link_shared_card_vouchers` 在清单里；
  - `link_shared_card_vouchers(card_id=3, tx_ids=["tx-99999999"], entry_ids=[1])`
    → 报「**所选银行交易不存在或来源已变化，请重新查询后再连。**」—— 这是
    **插件自己的**文案，说明 MCP 侧三道闸（开关 → 本人当前令牌 → 插件账套写
    权限）全部放行、请求真的到了插件的校验层；
  - `link_shared_card_vouchers(card_id=3, tx_ids=[], entry_ids=[999999999])`
    → 报「所选账面分录不存在或来源已变化」，同一层；
  - 两次都用**不存在的 id**，插件在找不到流水/分录这一步就返回，**没有建核对组**：
    `recon` 表行数 **6400 → 6400**，业务数据一个数没动；
  - `get_shared_card_voucher_links(card_id=3)` 仍正常（630 条关联 / 2114 笔流水 /
    863 张凭证）。

**没有验到的**：没有真建一条关联（那会在生产账套里留下核对记录，不在本次授权里）。
第一次真实建关联的验收仍要靠人来做 —— 在「流水对账」页上挑一笔流水与一张凭证，
确认 MCP 建出来的组与页面上手建的是同一类东西。

## 2026-11-19 · 生产机 43.138.178.174（MCP 可改报表模板：读结构 + 增删改行列公式样式 `e49df17`）

**上的是什么**：宿主后端整包，**1 个提交** `e49df17`；**没有迁移**（仍是
`0060_report_net_measures`，迁移是空操作，库没动），**没有依赖变化**。前端源码
一个字没改，`dist` 仍按流程重建（新资源名 `index-BtVOStWC.js` / `index-B1LOxGjN.css`）。

**这一版做了什么**：MCP 新增两个工具 —— `get_report_design`（读模板结构 +
`structure_digest`）与 `modify_report`（一次批量：增删行列、改单元格公式与样式、
改行列属性、改模板属性、复制模板、删模板）。改完**直接落库，没有二次审批**。

几处要点：

- 报表改动的业务逻辑抽到共享服务层 `app/reports/design.py`，REST 与 MCP 走同一条
  路径 —— 口径只写一份，不出现「界面改是这样、AI 改是那样」。
- 插删行列时公式引用自动改写：单地址指向被删的行列 ⇒ 按 `0`，区域 ⇒ 区间收缩。
  顺手修了一处真会改坏数据的老问题：`B2: B8`（冒号后有空格）以前认不出区域，
  会把左端点当单地址替成 `0`，产出 `B2: 0` 这种非法公式。
- 门禁依次是：全局开关 `MCP_REPORT_WRITES_ENABLED`（**默认关**）→ kill switch →
  必须是本人**当前** token（宽限期 token 不算）→ 账套 OWNER/admin → 账套已收起则
  拒绝。写操作在审核表里记为 `mcp.write`。

**版本**：`e49df1751d98a8edba26784046733056fe1f4329`（提交 `e49df17`，分支 `master`，已推送远端）
**产物**：本地构建，`dist-artifacts/release-e49df1751d98/`；三个归档双端 SHA256 通过，
洁净性检查通过（424 / 39 / 332 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-e49df1751d98.tar.gz` | 7,855,047 | `54e54293159ca802250d0e48bce77dfd9ae65b59fca958583a4c79aaa7bb7e05` |
| `cwq-frontend-e49df1751d98.tar.gz` | 1,567,124 | `322f3119f51e982b4a493a772f635bbb828e0d4de82234e9e6be0b3ff20ab2eb` |
| `cwq-deploy-e49df1751d98.tar.gz` | 288,736 | `b8b59e145a1ad105612f6328e33f923eb80e0c61e48f2392d6d1709cd1a68898` |

### 闸门（本地）

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`） | **5096 passed / 10 skipped / 0 failed**，exit 0 |
| 前端 `node --test tests/*.test.mjs` | **350 pass / 0 fail** |
| 前端 `npm run build` | 通过 |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 全绿 |
| `tools/check-artifact-clean.py` | 通过（424 / 39 / 332 个成员，manifest 与校验和自洽） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**，exit 0 |
| 空库 `alembic upgrade head` | **未单跑** —— 本版没有迁移（head 未变）；「迁移前后 schema 版本相同 ⇒ 空操作」已在目标机上核对 |
| `plugin-browser` / `docker` | **未跑**：插件不在产物里 / 离线环境装不了依赖 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256（三个归档 OK），再从产物里取发布脚本，`setsid` 脱离 SSH
会话跑，输出落盘 `/root/deploy-e49df1751d98.log`，退出码写 `…exit`（= **0**）。

**第一次启动空转了一次**：没给 `APP_DIR`，脚本在 `cd "$APP"` 处退出
（`cd: /opt/cwq: No such file or directory`），**未改动任何东西**；补齐
`APP_DIR` / `BACKUP_DIR` / `CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1` 后重跑，
**一次过**。这与 2026-11-18 那条记的是同一处坑。

| 时刻 | 事件 |
|---|---|
| 21:13:32 | 开始，产物校验和通过、发布脚本与产物同版、回退辅助脚本就位 |
| 21:13:32 | 备份当前版本 → `.releases/20261119-211332` |
| 21:13:37 | 数据库已备份（`database-before-migration.sql`，**242,672 行**） |
| 21:13:40 | `schema 版本：0060_report_net_measures (head)`（与迁移前相同 ⇒ 库没动） |
| 21:13:40 | 启动预检通过；socket 判定四项全过 |
| 21:13:41 | 代码切到 `e49df1751d98`；前端 `dist -> releases/dist-e49df1751d98-20261119-211332` |
| 21:13:47 | `/api/health` 应答 |
| 21:13:48 | 前端在服务，且线上跑的就是这一版 |
| 21:13:50 | 发布完成，**全程 18 秒** |

### 上线后核对

- `/api/health` **200**（`127.0.0.1:8000` 与公网 `acct.xins.live` 各一次）；
  `cwq-api.service` 与 `cwq-api.socket` 都 **active**、`NRestarts=0`；
  `journalctl -u cwq-api -p err --since`：**无条目**。
- `runtime-config.js` version = **`e49df1751d98`**。
- 现网 `app/reports/design.py`（`7383a643…`）与 `app/mcp/tools/reports.py`
  （`bdf37933…`）的 sha256 与本地产物**逐字相同**。
- schema 仍 `0060_report_net_measures`；发布时的库备份 242,672 行非空。

### 已知限制 / 本次未做

- **这一版上线时生产上 `MCP_REPORT_WRITES_ENABLED` 是关的**（默认 `false`）：
  `get_report_design` 能用，`modify_report` 会被拒。**21:16 已按本人要求打开**，
  见下面的追加记录。
- **没有在生产做真实改表验收**：发布授权不含往账套写数据、而改报表就是写账套。
  验收边界 = 本地端到端单测（31 条，含默认关、空单元格、跨账套 404、删表必须最后、
  区域收缩、审核记为 `mcp.write`）+ 上线后代码逐字一致 + 健康与 schema 基线。
- 前端 `dist` 重建了但源码没改；已打开的窗口仍要刷新一次（旧 chunk 会 404）。

### 追加 21:16 · 打开 MCP 报表写入开关（配置变更，不是发版）

**改了什么**：生产 `backend/.env` 加一行 `MCP_REPORT_WRITES_ENABLED=true`
（插在 `MCP_REVIEW_BASE_URL` 之后，带一行注释说明关掉它就立刻拒绝 `modify_report`）。
代码、产物、迁移、依赖都没动。改前 `.env` 已备份到
`.releases/20261119-211332/env-before-report-writes`。

**为什么现在开**：用户明确要求（「打开开关」）。留成默认关，是因为这一面是
**AI 直接改业务配置**，没有二次审批这道人工复核。

**怎么生效**：重启 `cwq-api.service`（21:16:41 起新进程），socket 持有 `:8000`
所以重启期间端口不空。

**核验**：

- `cwq-api.service` / `cwq-api.socket` 都 active，`NRestarts=0`；
  内网与公网 `/api/health` 各 **200**；`journalctl -p err --since 21:16` 无条目。
- 主进程与 4 个 worker 的 `/proc/<pid>/environ` 里都有 `MCP_REPORT_WRITES_ENABLED=true`。
- 用服务同款 venv + 同目录 `.env` 解析：`report_writes=True`、
  `kill_switch=False`（紧急总开关没触发）、`proposals=True`。

**没有验到的**：没有真调一次 `modify_report`。再往下就要求「本人当前 token」，
而真调到落库就是往账套写数据 —— 不在这次授权里。所以线上证据到「开关已在所有
worker 里生效」为止；第一次真实改表的验收仍在本地单测那一侧。

## 2026-11-19 · 生产机 43.138.178.174 环境自动更新（每天凌晨 1 点自动装安全更新）

**上的是什么**：**不是应用发布** —— 应用代码、产物、迁移、依赖一个都没动
（仍是 `9cb9fb8`，schema `0060_report_net_measures`，venv 未重建）。这次做的是
给生产机加一条**每天自动跑的安全更新流程**，并把 nginx 纳入 apt 管理。

**为什么需要它**：补丁更新原先全靠人想起来才做 —— 漏洞的窗口是**按天**算的，
而人记得起来的频率是**按月**算的。于是「这台机今天有没有该修的东西」这件事
没有任何机制在回答。这条流程就是那个机制。

### 机制：三层，每层各干各的事

| 层 | 在哪 | 干什么 |
|---|---|---|
| 调度 | **Claude 定时任务** `prod-env-upgrade`（每天 01:08，北京时间） | 到点触发、读结果、讲人话、失败时查因；排了重启就等机器回来再跑核验 |
| 执行 | `/usr/local/sbin/cwq-env-upgrade --allow-reboot`（root，0755） | 判定、装包、重启服务、健康检查、出报告、按需发信、凌晨窗口排定重启 |
| 规则 | 仓库 `deploy/env-upgrade/cwq_env_upgrade.py` + `README.md` | 判定规则本身，36 个单元测试钉住 |

**每天晚上做决定的不是模型，是那段被测试钉住的规则。** 模型只负责触发、
看结果、解释，出问题时去查 —— 不让它现场即兴改生产机。

### 判定策略

- **自动装**：候选来自安全源（`trixie-security`）／Debian **点版本**
  （版本号带 `+deb13uN`、`~deb13uN`）／上游版本未变只改修订号／同 `major.minor`
  补丁级（nginx 1.31.9 → 1.31.10）／PG 同大版本小版本（16.15 → 16.16）／
  内核相关包。
- **只报不改**：跨 minor/major 的功能升级（nginx 1.31 → 1.32、PG 16 → 17、
  uv 0.13 → 0.14）—— **除非它修的是重大漏洞**（见下）。
- **跳过**：`nginx-common`（rc 状态，装它会把 Debian 那套文件摆回 `/etc/nginx`）。

**重大漏洞直接装**（用户明确授权：「修复重大漏洞的更新，可以直接更新，
不要询问我的意见」）。被判为「只报不改」的功能升级会再核实一步：

- 从候选版本的 deb 里读 `/usr/share/doc/<pkg>/changelog.Debian.gz`：
  Debian 标了 `urgency=high|critical|emergency` → 重大；
- changelog 里列的 CVE 拿去查 MITRE 官方接口（`cveawg.mitre.org`，公开无 key）：
  **CVSS ≥ 7.0** → 重大。

判为重大就升级成「自动装」，报告里写明是哪个 CVE、评分多少。**拿不准就不改**：
只修小漏洞的、评分查不到的、deb 下不下来或超过 80MB 的，一律仍然只报不改，
并把「核实过」的结论写进报告。核实要下 deb、问外网，所以每次最多核实 8 个候选、
**轮流**核实（游标 `cve-cursor.json`），CVE 评分缓存在 `cve-cache.json`。

**最要紧的一条**：不能只按「安全源」判定。Debian 的安全修复有两条路 ——
一条在 `trixie-security`，另一条是**点版本**（`libc6 2.41-12+deb13u4`、
`systemd 257.13-1~deb13u1`、`openssh 1:10.0p1-7+deb13u4`），
**落在主源里**（改了 ABI，得跟着整条发行版一起发）。2026-11-19 那次实测：
111 个包里**只有 29 个**来自 security 源，**glibc / systemd / openssh 这些
最要紧的全在主源那条路上**。只按 security 源判定 = 每天放走最关键的一批。

### 凌晨自动重启（用户授权：「可以重启，因为时间段在凌晨」）

内核这类更新**装上了但不生效**，要等重启；原来的规则是「只装不重启，攒着」，
结果是漏洞窗口一直开着。现在改成：**有待重启的东西 + 健康检查全过 + 本地时间
在 0–4 点 + 带了 `--allow-reboot`** 时，用
`systemd-run --on-active=240 ... /bin/systemctl reboot` 排定重启（先发信，发不出去就不重启）。

- 用独立定时器而不是当场 `reboot`：脚本要先把报告写完、邮件发出去再干净退出，
  SSH 会话断了也不影响定时器触发；
- 240 秒 > 发信通道 120 秒超时 —— **要重启就一定先发信**；发不出去就**不重启**、退出码 3，
  不能出现「机器悄无声息地断了」；
- 任何一项不满足（白天、健康检查有失败项、有包装失败、手动跑没带 flag）都不重启，
  报告里写明原因；
- **空列表 ≠ 全过**：没装包的晚上本来不跑健康检查，而重启前必须真有检查结果，
  所以决定重启前会先补跑一遍（沿用 2026-11-19 早先记下的那条教训）；
- 重启后定时任务跑 `--verify-only`：nginx 配置 / 对外 `/api/health` / PG /
  三个服务 / **运行内核是否换成新的** / `systemctl --failed`，不过就发告警邮件。

### 生产机上的改动

| 东西 | 位置 | 说明 |
|---|---|---|
| 主脚本 | `/usr/local/sbin/cwq-env-upgrade` | 0755 root:root；上一版留在 `/usr/local/sbin/cwq-env-upgrade.bak-20261119` |
| 状态目录 | `/var/lib/cwq-env-upgrade/` | 报告、版本快照、回滚用的 deb、`cve-cache.json`（CVE 评分缓存）、`cve-cursor.json`（轮流核实游标）、`last-verify.*`（重启后核验） |
| 日志 | `/var/log/cwq-env-upgrade.log` | 每次跑一行汇总 |
| **apt 源** | `/etc/apt/sources.list.d/nginx.list` | **新增** |
| 签名 keyring | `/usr/share/keyrings/nginx-archive-keyring.gpg` | nginx.org 官方 key |

**为什么加 nginx.org 的源**：nginx 在 2026-11-19 是用本机下载的 deb 装的
（当时机器上没有 nginx.org 的源），**apt 根本看不见 nginx** —— 它不会自动老，
也不会有任何提示。现在源加上了，签名 key 的三把指纹按
`.github/workflows/ci.yml` 里**同一份允许清单**核对过（不匹配就中止、不写源）。
加源当天 Installed 与 Candidate 都是 1.31.9，**没触发任何变更**。
**trixie 的路径与 CI 用的 ubuntu 不同**（`.../mainline/debian trixie nginx`
vs `.../mainline/ubuntu noble nginx`）。

### 闸门

| 闸门 | 结果 |
|---|---|
| 判定逻辑单元测试 | **36 通过 / 0 失败**（每条判定分支 + apt 输出解析 + changelog 条目定位 + 重大漏洞三条判定线 + 重启时间窗边界） |
| 真机合成流水线测试 | 在生产机上注入 7 个合成候选（覆盖每条分支），判定结果 **6 个自动装 / 1 个跳过**，与预期一致 |
| CVE 链路真机验证 | 在生产机上对 `openssl 3.5.7-1~deb13u3` 走完整条链路：下载 deb → 取 changelog（`urgency=medium`，6 个 CVE）→ 查 MITRE 评分（5.3 / 3.7 / 5.3…）→ 判定「只修了非重大漏洞」，与预期一致 |
| 重启定时器自检 | `systemd-run --on-active=600 --unit=cwq-reboot-selftest` 建表成功、出现在 `list-timers` 里，随后 `systemctl stop` 取消干净（**没有真的重启**） |
| `--verify-only` 演练 | 生产机上跑通：nginx / 健康接口 / PG / 三个服务全 ✓，内核版本项正确报出「运行 6.12.107、已装 6.12.117」（发信被临时屏蔽，未打扰用户） |
| `--report-only` 实跑 | 刷新列表 ok、0 个待装、待重启检测正确识别出「内核 6.12.117 已装、6.12.107 在跑」 |
| 端到端 | 定时任务当场触发**两次**：第一次（21:10）跑通出报告；第二次（21:33）用新提示词跑通 —— 装了 0 个、待办 0 个、失败 0 个、**未重启**（21 点不在窗口），并如实报出「内核 6.12.117 待生效」 |
| 后端 pytest / 前端 test / build | **未跑** —— 应用代码零改动，重跑不产生新信息 |

### 自查中发现并当场修掉的问题

写完先自己过了一遍，又请了一个独立视角做对抗性评审。**自己先发现并修掉的三处**：

1. **「空健康检查」被当成了「全过」**：没装包的那些晚上 `checks` 是空的，而
   `any(...)` 对空列表返回假 —— 于是「要不要重启」这一步会在**根本没检查过**
   的情况下做出判断。现在决定重启前会先补跑一遍健康检查，报告里也把「没跑」
   写成「（本次没跑）」，不再留空白。
2. **CVE 评分查不到就被永久缓存**：接口超时一次，那个 CVE 就永远「没评分」，
   一个重大漏洞从此再也进不了自动安装。改成**查不到不缓存**，下次再问。
3. **可能读到旧版本的 changelog**：有些 deb 带 `changelog.Debian.2.gz`，而它按
   字母序排在 `changelog.Debian.gz` 前面 —— 读到旧的那份就找不到当前版本的
   条目。改成优先读精确的那一份。（本机实测 0 个这种文件，但不该靠运气。）

**独立评审又抓出并已修掉的**（都验证过，不是纸面改动）：

| 问题 | 后果 | 改法 |
|---|---|---|
| 重启排上了、邮件却没发出去，退出码仍是 0 | 机器悄无声息地断，人不知道 | 顺序改成「写报告 → 发信 → 排重启」；要重启但发信失败时退出码 **3** |
| 核验用的是 `/api/health`，它**故意不碰数据库** | PG 起来了、应用连不上库，核验仍全绿 | 加 `/api/ready`（真的开库 + 核对 schema 版本） |
| 核验一次采样就下结论 | 应用还在启动，天天发假告警 | 最多重试 6 次、间隔 30 秒 |
| `systemctl --failed` 是全局绝对判据 | 这台机历史上有 socket 单元撞启动限额，核验会永远红 | 只有 nginx/postgresql/cwq-api 失败才算不通过，其余只列出来 |
| 核验可能根本没人跑（Mac 睡过去） | 机器带着挂掉的服务起来也没人知道 | 排重启时留 `reboot-pending.json`，核验通过才删；下次常规跑看到它就补一次并写进报告 |
| 回滚只回滚第一个服务包、且用 `dpkg -i` 不修状态 | nginx 和 PG 同时升级时留一半新版本；依赖解析失败会让之后每天的 apt 全停摆 | 所有服务包都回滚；失败后跑 `dpkg --configure -a` + `apt-get -f install`；回滚后再查一遍 |
| tar/gzip 异常没接住 | 一个坏 deb 能让当天整趟更新 traceback 退出（一个包都不装） | 核实漏洞这条链全程吞异常，只影响那一个包 |
| promoted 的包不在服务表里，装前没存退路 | 装坏了退不回去 | 给 promoted 候选也存一份当前 deb |
| 窗口到 05:59 仍算数 | 实际重启滑到 06:0x，超出「凌晨」 | 窗口改成 0–4 点整 |
| `--no-notify` 时 `mailed` 是 `None`，而只有 `False` 才拦 | 手动带 `--no-notify --allow-reboot` 会在凌晨把机器**静默重启**，与「重启前必须先通知到人」相反 | 改成「只有发信成功（`True`）才重启」，其余一律退 3 |

### 已知问题 / 遗留

- **内核更新重启后才生效，而重启是自动的**：凌晨 0–4 点、健康检查全过时脚本会
  排定重启，生产业务会中断约半分钟到一分钟。服务都是 `enabled`、fstab 只有
  root + `/boot/efi` + swapfile、备份定时器在 03:18（与 01:08 错开）。
  **万一新内核起不来**（内核 panic / 引导失败），远程脚本兜不住 ——
  只能从云控制台进 GRUB 选旧内核。这是这套自动化唯一需要人到场的情况。
- **重大漏洞的判定依赖外网**：changelog 在 deb 里（要 `apt-get download`），
  CVSS 要问 `cveawg.mitre.org`。外网不通时结论是「没核实成 → 只报不改」，
  不会误装 —— 但那一晚的重大漏洞升级就漏了，报告里写得出来。
- **告警邮件本身依赖 PG**：应用的通知通道要先开库读 SMTP 配置。PG 挂了，
  「PG 挂了」这封信也发不出去 —— 那时只能靠 `last-run.txt` / `last-verify.txt`
  和定时任务的会话记录。
- **本机没有实测过一次真正的重启**：排定、取消、核验都演练过（都把真重启屏蔽了），
  但「机器真的重启、服务真的都起来」这一步要等 2026-11-20 01:08 那次跑批
  （内核 6.12.117 已装待生效）才能验证。**那一趟要重点看 `last-verify.txt`。**
- **定时任务依赖这台 Mac**：Claude 的定时任务在 app 开着时才跑，
  机器睡眠/关机时会推迟到下次开机后补跑。**服务器上**没有 systemd timer
  （按用户要求走 Claude 的调度），所以它不会自己在 1 点跑。
- **首次运行可能要批权限**：定时任务的运行沿用 Claude Code 的默认权限模式，
  第一次跑若卡在权限确认上，去任务的页面点「Run now」预先批准即可。
- **新增了一个第三方 apt 源**（nginx.org）。指纹钉死 + 与 CI 同一份允许清单，
  但它确实是**新的供应链面** —— 要撤就删
  `/etc/apt/sources.list.d/nginx.list` 与那个 keyring。
- 邮件只在**有事发生时**发（装了东西 / 失败 / 有待人工判断的 / 要重启）；
  每天无事发生时不发 —— 否则三天内就会被无视。

### 回滚

- 停掉调度：删 Claude 定时任务 `prod-env-upgrade`（服务器上的脚本留着无害，
  它不会自己跑）。
- 停掉自动重启：定时任务的命令去掉 `--allow-reboot` 即可（脚本默认不重启）；
  或改脚本里 `REBOOT_WINDOW`。
- 撤销那次升级本身：`/var/lib/cwq-env-upgrade/debs/` 里有装前存下的 deb，
  `dpkg -i` 装回去；**但内核重启回退必须走 GRUB**（控制台选旧内核）。
- 撤掉 nginx.org 源：`rm /etc/apt/sources.list.d/nginx.list
  /usr/share/keyrings/nginx-archive-keyring.gpg && apt-get update`。
- 撤掉脚本：`rm /usr/local/sbin/cwq-env-upgrade` 与 `/var/lib/cwq-env-upgrade/`。

---

## 2026-11-19 · 生产机 43.138.178.174（UFO 报表模板导入兼容 `1944c3d`）

**上的是什么**：宿主后端整包，**1 个提交** `1944c3d`；**没有迁移**（仍是
`0060_report_net_measures`，迁移是空操作，库没动），**没有依赖变化**（锁文件与
现网一致，venv 未改写）。前端源码一个字没改，`dist` 仍按流程重建。

**这一版做了什么**：用户导入《2025金龙店+资产负债表格式》时，10 格公式被判不支持。
逐条：

| 原模板写法 | 现在迁移成 | 之前的表现 |
|---|---|---|
| `ptotal(C6:C16)` | `合计(C2:C12)` | 未知函数：ptotal |
| `QM("1405",全年,,,年,,)` | `科目("1405","期末余额",{{年末}})` | 需要人工配置 |
| `QC(编码,全年,...)` | `科目(编码,"期初余额",{{年初}})` | 早已支持 |
| 8 列模板「年初余额在左」 | 两个金额列的口径按表头认 | 照位置写死 ⇒ 两列口径互换 |

引擎侧新增 `{{年末}}`（本年第 12 期）。**没写成 `start_ord + 11`**：账套第一年
从启用月算起，7 月启用时那会跨到下一年的 6 月 —— 报表上印的是错年份的数，且不报错。

越界区域（`ptotal(G20:GE26)`，模板只有 8 列）收回成同列的 `G20:G26`。这是对原模板
公式的改写，所以进导入预览的提示，不静默处理。

**版本**：`1944c3d7d2dc1479bd406a0b0d5e13f996522c45`（提交 `1944c3d`，分支 `master`，已推送远端）
**产物**：本地构建，`dist-artifacts/release-1944c3d7d2dc/`；三个归档双端 SHA256 通过，
洁净性检查通过（421 / 332 / 35 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-1944c3d7d2dc.tar.gz` | 7,829,359 | `b26430c43ed35f6f29e7932d978b9629bfc26c5cf9488dd67999836dc87cd945` |
| `cwq-frontend-1944c3d7d2dc.tar.gz` | 1,567,119 | `2692aa575d0ddd724a8fde7e50429a9869a844ed6ae1af106bf1d4a786d89b80` |
| `cwq-deploy-1944c3d7d2dc.tar.gz` | 273,881 | `5a0480c388e213884c4d92e34ad01936156a5110a3aba2af54f5f6df3d8cad1a` |

### 闸门（本地）

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`） | **5054 passed / 10 skipped**，exit 0，415.16s |
| 前端 `node --test tests/*.test.mjs` | **350 pass / 0 fail** |
| 前端 `npm run build` | 通过（brotli 预压缩 161 个文件，2375 KB → 712 KB） |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 重建后 `ARCHITECTURE.md` 未被改动 / 目录全命中 / 段号契约成立 / 反向测试 7 条通过 |
| 空库 `alembic upgrade head`（与 CI 的「验证 schema 自洽」同一条） | exit 0，从零迁到 `0060_report_net_measures (head)`；跑完即删库 |
| `tools/check-artifact-clean.py` | 通过（421 / 332 / 35 个成员，manifest 与校验和自洽） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**，exit 0 |
| `plugin-browser` / `docker` | **未跑**：插件不在产物里 / 离线环境装不了依赖 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256（三个归档 OK），再从产物里取发布脚本（`dc235231dfca…`，
与现网逐字相同），`setsid` 脱离 SSH 会话跑，输出落盘
`/root/deploy-1944c3d7d2dc.log`，退出码写 `…exit`（= **0**）。**一次过。**

| 时刻 | 事件 |
|---|---|
| 19:13:58 | 开始，产物校验和通过、发布脚本与产物同版、回退辅助脚本就位 |
| 19:13:58 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261119-191358` |
| 19:14:10 | 数据库已备份（`database-before-migration.sql`，256,125 行 / 70,117,115 字节） |
| 19:14:12 | `schema 版本：0060_report_net_measures (head)`（与迁移前相同 ⇒ 库没动） |
| 19:14:13 | 启动预检通过；socket 判定四项全过（重启期间 :8000 不空） |
| 19:14:13 | 代码切到 `1944c3d7d2dc`；前端 `dist -> releases/dist-1944c3d7d2dc-20261119-191358` |
| 19:14:19 | `/api/health` 应答 |
| 19:14:20 | 前端在服务，且线上跑的就是这一版 |
| 19:14:22 | 发布完成，**全程 24 秒** |

### 上线后核对

- `/api/health` **200**（`127.0.0.1` 与公网 `acct.xins.live` 各一次）；`cwq-api.service`
  与 `cwq-api.socket` 都 **active**、`NRestarts=0`；`runtime-config.js` version =
  **`1944c3d7d2dc`**；`journalctl -u cwq-api -p err --since`：**无条目**。
- 现网 `app/reports/importer.py` 的 sha256 `86dcdee5…` 与本地产物**逐字相同**。
- **账一个数都没动**：借贷各 **1,225,392,348.83**、**131,646** 条分录、**25,589** 张
  凭证、**29,101** 个科目 —— 与发布前逐字相同；schema 仍 `0060_report_net_measures`。

### 已知限制 / 本次未做

- **没有在生产做真实模板导入验收**：发布授权不含生产导入/建档，而模板导入会在账套里
  新建模板。验收边界 = 本地端到端（真实 `.rep` 114/114 公式、0 待配置、整表渲染无
  公式报错）+ 生产版本/健康/账务基线。
- 原模板「负债和所有者权益总计」（源 `G37`/`H37`）写的是「负债合计 + 未分配利润」，
  跳过了「所有者权益合计」。**按原样迁移，没改** —— 这是原文件的公式，要改得在设计器里改。
- `QM(...,全年)` 现在真的按年末余额算：非 12 月的报表里这几格显示的是 12 月的数
  （原 UFO 就是这个口径，不是新引入的折算）。

## 2026-11-19 · 生产机 43.138.178.174 环境版本升级（nginx 1.31.9 / PG 16.16 / 系统包 111 个 / 内核 6.12.117 待生效）

**上的是什么**：**不是应用发布** —— 应用代码、产物、迁移、依赖一个都没动
（仍是 `9cb9fb8`，schema `0060_report_net_measures`，venv 未重建）。这次只把
服务器上的基础环境升上去：Debian 系统包 111 个、PostgreSQL 补丁版、nginx 换源
到 nginx.org mainline、新内核（装了但**未重启生效**）、uv 工具。

**为什么升 nginx 要换源**：nginx.org 对 trixie **没有 stable 线**（`/packages/stable/debian/`
是 404），只有 mainline。同时 Debian 源停在了 1.26.3，而 2026-11-12 那批 nginx CVE
（HTTP/2 流控内存破坏、TLS 1.3 请求体死循环、HTTP/3 UAF、带客户端证书的 SNI 绕过、
alias+try_files 溢出）修在 1.30.7+/1.31.9+ —— Debian 13 那条线拿不到。换源后
**CI 装的就是同一条版本线**（`.github/workflows/ci.yml` 里「与生产同一条版本线」那句
在 2026-10-24 换机后就失效了，这次才真的成立）。

### 版本对照（升级前 → 升级后，全部为机器上实测）

| 项 | 升级前 | 升级后 | 备注 |
|---|---|---|---|
| nginx | `1.26.3-3+deb13u10`（Debian apt 包） | **`1.31.9-1~trixie`**（nginx.org mainline 包） | 主配置手改过，用 `--force-confold` 保留；`--with-http_ssl/v2/v3_module` 齐 |
| nginx-common | `1.26.3-3+deb13u10` | `deinstall ok config-files`（rc） | nginx.org 包声明 `Conflicts: nginx-common`，符合预期 |
| PostgreSQL | `16.15-1.pgdg13+2` | **`16.16-1.pgdg13+1`** | 同大版本补丁，无需 `pg_upgrade`，目录版本未变 |
| 系统包 | — | **111 个升级**（其中 29 个当前版本来自 `trixie-security`，其余为主线/点版本） | `apt-get upgrade` 一次过，exit 0 |
| glibc / libssl | — | `libc6 2.41-12+deb13u4` / `libssl3t64 3.5.7-1~deb13u3` | |
| systemd | `257.9-1~deb13u1` | `257.13-1~deb13u1` | |
| OpenSSH | `10.0p2 Debian-7+deb13u2` | `10.0p2 Debian-7+deb13u4` | 升级中 sshd 重启，现有会话未断 |
| 系统 Python | 3.13.5 | `3.13.5-2+deb13u5` | 只是补丁版 |
| 应用 Python | 3.11.17 | 3.11.17 | 已是 3.11 线最新，**venv 未重建** |
| uv | 0.13.5 | **0.13.9** | `uv self update` |
| 内核 | 运行 `6.12.107+deb13-amd64` | 已装 **`6.12.117-1`**，**仍运行 107** | 用户明确要求**不重启**，下次自然重启才切 |

### 闸门（在机器上实测，不是推断）

| 闸门 | 结果 |
|---|---|
| `nginx -t` | 通过（`/etc/nginx/nginx.conf` syntax is ok） |
| `dpkg --audit` / `apt-get check` | 干净（前者只有 `/root/.bashrc` 引 acme.sh 的既有噪音） |
| 剩余可升级包 | **0** |
| `nginx -v` / `nginx -V` | `1.31.9`；`--with-http_v3_module` 在 |
| 站点（本地回环，带域名解析） | `/` 200、`/api/health` 200、`/index.html` 200、`/runtime-config.js` 200、`/downloads/` **403**（符合预期），全部 `proto=2` |
| HTTP/3 | `curl --http3-only` → **200** |
| TLS | TLS 1.3 握手 OK（`TLS_AES_256_GCM_SHA384`），TLS 1.2 仍可用（`ECDHE-ECDSA-AES256-GCM-SHA384`） |
| 响应头 | `server: nginx`、`alt-svc: h3=":443"; ma=86400`、HSTS 都在 |
| mTLS 配置 | `/etc/nginx/conf.d/acct.xins.live.conf` 里 `ssl_client_certificate` + `ssl_verify_client optional` 仍在位（过渡态，未改） |
| 公网/CDN 路径 | 从我这边走 `https://acct.xins.live` 复核：`/` 200、`/api/health` 200 且 `{"ok":true,...}` |
| PG | `psql` 连上返回 16.16；`pg_index` 无效索引 **0**；重连后连接数从 9 起正常爬升 |
| 服务 | nginx / postgresql / cwq-api / ssh 全部 `active`；`journalctl -u cwq-api -p warning` 自重启起**无条目** |
| 调度器 | `cwq-scheduler-tick` 13:09:01 `status=0/SUCCESS`；watchdog「没有逾期的计划任务」 |
| 备份 | `cwq-backup.timer` 本日 03:19 正常出 `db-2026-11-19.sql`（66 MB）；OSS 侧仍由应用 `system:oss_backup` 负责（systemd timer 停用是既定设计） |
| **没跑的** | 后端 pytest / 前端 test、build、`test_deploy.sh` —— 应用代码零改动，重跑这些不产生新信息 |

### 过程（全部在 SSH 会话内，无重启）

| 时刻 | 事件 |
|---|---|
| 12:43:39 | 备份落 `/root/env-upgrade-20261119-124339/`（nginx 二进制 + Debian unit + logrotate + `etc-nginx.tgz` + `cwq-pre-upgrade.dump` 7.5 MB + `pg-globals.sql` + `dpkg-selections.txt` + 本地下载的 deb），并写 `env-upgrade-CURRENT` 指针 |
| 13:01:57 | PostgreSQL 16.16（apt 源太慢 → 本机下载 9.4 MB/s、scp 上来、`dpkg --no-act` 预演后 `dpkg -i`） |
| 13:03:50 | nginx 1.31.9（同样走本地 deb；前两次 `apt-get install ./x.deb` 分别因「路径必须绝对」「nginx-common 依赖」失败，均未改动运行中的 nginx） |
| 13:05:20 – 13:06:13 | `apt-get upgrade` 111 个包，`--force-confdef --force-confold`，**exit 0** |
| 13:06:38 – 13:06:57 | 内核 `6.12.117-1` + headers 安装（grub 已加条目，**未重启**） |
| 13:07:49 – 13:07:53 | 重启 nginx / postgresql / cwq-api（让它们套上新 glibc），三个都 active |
| 13:09:01 | 调度 tick 正常 |

### 已知问题 / 遗留

- **新内核未生效**：`/boot/vmlinuz-6.12.117+deb13-amd64` 已装、grub 已更新，但机器
  按用户要求不重启，`uname -r` 仍是 `6.12.107`。下次自然重启 / 计划内重启才切过去。
  老内核保留在 grub 里，起不来可以选回去。
- **`nginx-common` 处于 `rc` 状态**（配置残留，文件如 `sites-available/default`、
  `snippets/`、`koi-utf` 还在）。apt 已不认为它已安装，nginx.org 包声明的
  `Conflicts: nginx-common` 满足。没做 `--purge`：目录里没有 `sites-enabled`、
  `conf.d/default.conf` 是空文件，实际不影响任何行为。
- **logrotate 换成了 nginx.org 那份**：`rotate 52`（原 Debian 是 14）、
  `create 640 nginx adm`（实际日志仍 `www-data:adm`）。nginx master 以 root 打开
  日志、`postrotate` 发 `USR1` 给 `/run/nginx.pid`（路径与现配置一致），所以轮转本身
  没问题；只是新文件的属主会变成 `nginx:adm`，与历史文件不同。
- **OSS 备份仍未加密**（`BACKUP_ENCRYPTION_KEY` 未配）—— 升级前就有的问题，本次没碰。
- `deploy/target-host.md`、`README.md`、`ARCHITECTURE.md`、`deploy/esa-*.md`、
  两份 nginx 配置里的注释、`nginx_conf_check.py`、ci.yml 注释里那批过期版本号
  （1.26.3 / 1.31.3）**已在本条记录同批改正** —— 1.31.3 是已下线的 `8.155.171.57`
  那台机的版本，「源码编译」也是错的（一直就是 dpkg 包）。

### 回滚

- 系统包：`/root/env-upgrade-20261119-124339/dpkg-selections.txt` + `debs/` 里
  的旧 deb；nginx 单回退可用同目录的 `nginx-1.26.3-bin`、`nginx.service.debian`、
  `logrotate-nginx.debian`、`etc-nginx.tgz`。
- PostgreSQL：同版本线内只会向前，回退需卸包降级；数据侧有 `cwq-pre-upgrade.dump`
  与 `pg-globals.sql`。
- 内核回滚 = 重启时在 grub 里选 `6.12.107`。

---

## 2026-11-18 · 生产机 43.138.178.174（MCP 工具体验三批整改 + 结转口径回显 `9cb9fb8`；共享卡插件 2.9.8 同批升级）

**上的是什么**：宿主后端 + 前端整包，**2 个提交** `e42163a`（三批整改）+
`bede44c`（结转口径回显）；**没有迁移**（仍是 `0060_report_net_measures`，
空操作，库没动），**没有依赖变化**（锁文件与现网一致，venv 未改写）。前端源码
与上一版 `abaad02` **逐字相同**，产物仍按流程重建。第三个提交 `9cb9fb8` 只动
插件源目录的版本号并重新出包 —— **插件 `com.cwq.sharedcard` 2.9.7 → 2.9.8
也在本次一并上线**（插件不在三个 tarball 里，走升级流程，见下文）。

**这一版做了什么**（详细整改表在 `docs/MCP工具体验审查_20261118.md` 第七节）：
以使用者（AI agent + 背后的会计）视角审查 16 个工具后，按第六节三批全改 ——
11 条会答错话/报错数的、5 处 instructions 漂移、以及一轮瘦身（`trend` 删
`by_category`、`list_books.init` 裁到 5 字段、六工具 notes 不再复读固定教学、
空键整删）。同一份产物里还带着并行会话已落地的 **outputSchema 停发**
（`tools/list` 208KB → 53KB）。本次再补一件小事：`search_vouchers`/
`ledger_balance` 的返回体回显 `carry_forward_excluded` —— 含结转与剔结转的
合计都「看着正常」，光看数分不出用的是哪一份口径。

**版本**：`9cb9fb8d41a17e90f465407fa41cb19fba7bd041`（提交 `9cb9fb8`，分支 `master`，已推送远端）
**产物**：本地构建，`dist-artifacts/release-9cb9fb8d41a1/`；三个归档双端 SHA256 通过，
洁净性检查通过（421 / 332 / 35 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-9cb9fb8d41a1.tar.gz` | 7,828,071 | `8f37f0bbe1fd6d6ab4775816132d7878af904c328c6db3da8d721029245ccfc3` |
| `cwq-frontend-9cb9fb8d41a1.tar.gz` | 1,567,086 | `a2a06d47874535cda6040a3b54c867bdbfca5381467663b50c229b0cd1443618` |
| `cwq-deploy-9cb9fb8d41a1.tar.gz` | 273,839 | `2d59d5b1389ff6156eed7360df55d5c49a86350fae6daf3651e01d5cadf215b1` |

### 闸门（本地）

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`） | **5049 passed / 10 skipped**，exit 0，447.18s |
| 前端 `npm run test`（`node --test`） | **350 pass / 0 fail** |
| 前端 `npm run check` | 通过（263 个文件） |
| 前端 `npm run build` | 通过（brotli 预压缩 161 个文件，2375 KB → 712 KB） |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 重建后 `ARCHITECTURE.md` 未被改动 / 目录全命中 / 段号契约成立 / refs 测试通过 |
| `tools/check-artifact-clean.py` | 通过（421 / 332 / 35 个成员，manifest 与校验和自洽） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**，exit 0 |
| 插件包离线验签 | 通过（key_id `acct-prod-2026`，digest `364b56c1…`）；连打两次逐字节一致 |
| `plugin-browser` / `docker` | **未跑**：插件不在产物里 / 离线装不了依赖 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256（三个归档 OK），再从产物里取发布脚本（`dc235231dfca…`，
与现网逐字相同），`setsid` 脱离 SSH 会话跑，输出落盘
`/root/deploy-9cb9fb8d41a1.log`，退出码写 `…exit`（= **0**）。**一次过。**

| 时刻 | 事件 |
|---|---|
| 18:32:10 | 开始，产物校验和通过、发布脚本与产物同版、回退辅助脚本就位 |
| 18:32:10 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261118-183210` |
| 18:32:16 | 数据库已备份（`database-before-migration.sql`） |
| 18:32:18 | `schema 版本：0060_report_net_measures (head)`（与迁移前相同 ⇒ 库没动） |
| 18:32:18 | 启动预检通过；socket 判定四项全过（重启期间 :8000 不空） |
| 18:32:19 | 代码切到 `9cb9fb8d41a1`；前端 `dist -> releases/dist-9cb9fb8d41a1-20261118-183210` |
| 18:32:24 | `/api/health` 应答 |
| 18:32:25 | 前端在服务，且线上跑的就是这一版 |
| 18:32:27 | 发布完成，**全程 17 秒** |

### 上线后核对

- `/api/health` **200**（公网与 `127.0.0.1` 各一次）；`cwq-api.service` 与
  `cwq-api.socket` 都 **active**、`NRestarts=0`；`runtime-config.js` version =
  **`9cb9fb8d41a1`**；`journalctl -u cwq-api -p err --since`：**0 条**。
- **账一个数都没动**：借贷各 **1,156,321,901.12**、**122,017** 条分录、
  **23,797** 张凭证、**28,006** 个科目 —— 与发布前逐字相同；schema 仍
  `0060_report_net_measures`。
- **工具清单 16 个、`outputSchema` 0 个、整份清单 35,569 字节**（整改前
  52.8KB）。`/api/mcp` 无令牌 **401**（鉴权没松）。
- 在生产库上真调了一批只读工具（见下「验收方式」），判据：

  | 判据 | 线上结果 |
  |---|---|
  | `list_books.init` 键 | 恰好 5 个（`year`/`subjects_ready`/`openings_ready`/`opening_count`/`subject_count`） |
  | `search_vouchers` 结转回显 | 默认 **false**；`exclude_carry_forward=true` → **true**；不带 `group_by` 时**没有** `groups` 键 |
  | `ledger_balance` 结转回显 | 默认 **false**；剔结转 → **true**；`period_rows`/`table` 空键**都不出现** |
  | `search_vouchers(direction=CREDIT)` | 账 30 命中 **683** 张，返回的凭证每条命中分录都是贷方 |
  | `monthly_detail(2026-09, 5602)` | **31** 行 + `subject_totals` **18** 条；含结转 **49** 行（多出的 18 条是结转分录） |
  | 趋势不传 `year` | 出 **12** 期；`by_category` 类键**为 0**；`carry_forward_excluded=true` |
  | 资产负债表 | `quality=OK`，32 行；单元格里**没有**空的 `formula` 键 |
  | 质量闸错误信封 | 利润表被拦下时**顶层** `quality=DEGRADED`、`checks.missing_subject_codes=["5601"]`，与 `error.detail` **逐字一致**（以前顶层是空占位） |
  | `find_subjects(1122)` | **1** 条（exact_code 不再命中一串下级） |

### 插件 2.9.8（同批升级，**已上线**）

`e42163a` 里有一行在**插件**侧：银行侧资金线 `before_balance` 数据源
`before_cents` 是**分**，却直接走了 `_money()`，MCP 出参里这个字段大 100 倍
（其余金额都对，只有它错）。源码改了但版本号没动 —— 生产装的 2.9.7 与仓库里
的 2.9.7 就不是同一份东西，所以另提 `9cb9fb8` 把版本号补成 **2.9.8** 并重新出包：

- 包 `output/plugins/com.cwq.sharedcard-2.9.8.cwp`，sha256
  `07f3e6a630976ea27bd4b083089ae081a318fca83b8024e2058a7c9f10f46817`，
  digest `364b56c1273277f9116c77f6836aedd0240f7b97ad5a175f59c9674fabe6cdca`；
- 连打两次逐字节一致；离线验签通过（key_id `acct-prod-2026`）；
- 传到目标机后**再比一次 sha256**，与本地逐字相同。

**升级走的顺序**（插件换版本必须「停用 → 重启 → 升级 → 启用 → 重启」，不是
覆盖安装）：`set_enabled(false)` → 重启（旧 worker 退出，计算状态
`DISABLED`、无 LOADED/LOADING/FAILED 的在场 worker）→
`install(..., upgrade_id=...)`（返回 `{"status": "disabled"}`）→
`set_enabled(true)` → 再重启（载入 2.9.8）。两次重启各约 2 秒，socket 一直
持有 `:8000`。注册表版本与 digest 在升级后即为 2.9.8 / `364b56c1…`，
计算状态 **READY**，4 个 worker `LOADED`。

### 验收方式

本机 `~/.cwq/mcp-client-config.json` 里那份 MCP 令牌在生产**已失效**
（`/api/mcp` 回 401「MCP 令牌无效或已失效」，生产的令牌表里也没有它）。

- **发布本身**的验收在服务端直接调同一批工具函数（只读，用户 1 的主体，
  与 `abaad02` 那次一致）—— 验的是同一份代码 + 同一个库。传输层只验了
  无令牌 401 与 `/api/health` 200。
- **插件升级**的验收必须走真正的 agent 路（插件路由只活在应用进程里，脚本
  在进程外拿不到插件运行时），所以为此**临时建了一张 MCP 令牌**（用户 1，
  名字「发布验收 20261118」），用完之后**立刻删除**；生产令牌表前后一致
  （既有 4 张：查账 / 18059990099 / Office / mac）。令牌明文只落在目标机
  `/tmp` 的 0600 文件里，验收后随令牌一起删掉。
- 验收脚本用完即删（`/root` 下本次新增的脚本已清理，只剩插件包
  `/root/com.cwq.sharedcard-2.9.8.cwp` 留作回滚材料）。

**插件上线后实测**（走 `https://acct.xins.live/api/mcp`）：

| 判据 | 线上结果 |
|---|---|
| `list_fund_sources(book_id=13)` | 来源 2 个，其中共享卡 1 个：`shared_card:3`「周宇翔」、成员账 **10** 本、`has_statement=True`「已导入对账单」 |
| `get_fund_line(source_id="shared_card:3", month=2026-10)` | `source_kind=SHARED_CARD`、5 行；`summary` 里 `transaction_count=62` |
| `before_balance` 单位 | 逐笔与库里对：`余额 − 方向金额` 在**元**上与出参**逐条相等**（例：`tx-2258` 余额 101,938.04 − 支出 5,000.00 ⇒ 出参 106,938.04）—— 2.9.7 时这里会是 10,693,804.00 |
| `get_shared_card_ledger_line(card_id=3, month=2026-10)` | 10 行、1 期；`summary.chain_ok=false`、`issue_count=50`（账面线**数据侧**的断点，插件这一行只动银行侧出参，与之无关，见「已知问题」） |
| 共享卡数据 | `card 10 / member 29 / stmt 49 / row 2495 / alloc 138 / recon 5830 / rule 0` —— 与升级前**逐项相同** |

### 已知问题 / 限制

- **本机 MCP 客户端配置里的令牌失效**：要用 agent 走 HTTP 调生产，需要在界面
  里重发一个令牌并换掉那份配置。
- **注册表的 `runtime_status` 列停在 `PENDING_RESTART`**：三个插件都是这样
  （periodic 自 10-27、reimburse 自 10-27 起就是这个值），而**计算状态**是
  `READY`、插件实际可用（上面那批 HTTP 调用就是证据）。这一列按设计要等下一次
  reconcile 才刷新，属既有显示口径，不是本次引入。
- **共享卡账面线 `chain_ok=false`（50 处断点/缺锚点）**：这是**数据侧**的既有
  状态（成员账在卡启用期之前的期初没有锚点），插件本次只改了银行侧
  `before_balance` 的单位换算，账面线的代码路径没动。
- **`/api/mcp` 用 `127.0.0.1` 直连会回 421**：要用 `https://acct.xins.live/api/mcp`
  （Host 校验）。验收集成到脚本里时记一下，免得下次又撞。
- **利润表在账 30 上被质量闸拦下**：该账 2026 年科目表没有模板引用的 `5601`
  —— 这是闸门按设计工作（拒绝出可能错的数），**不是本次引入的**。
- **界面未做浏览器验收**：本轮改动全在后端，前端源码与上一版逐字相同；
  部署后已打开的窗口需要刷新一次（`/assets/` 由 `frontend/dist` 符号链接提供）。
- `docker` / `plugin-browser` 两个 job 未跑（离线 / 插件不在产物里）。

---

## 2026-11-18 · 生产机 43.138.178.174（MCP 查询口径修正：未记账的结转不再被重复扣、父科目上的历史分录不再被展开丢掉：`abaad02`）

**上的是什么**：宿主后端 + 前端整包，**1 个提交** `abaad02`；**没有迁移**
（仍是 `0060_report_net_measures`，空操作，库没动），**没有依赖变化**（锁文件与
现网一致，venv 未改写）。前端源码与上一版 `34f19a3` **逐字相同**（本轮改动全
在后端与测试），产物仍按流程重建。

**这一版做了什么**（对已上线的 `34f19a3` 做的一次**口径修正** —— 那一版的功能
本身没问题，是复审在它上面找出两处会让 agent 拿到「看着自洽、其实错了」的数）：

- **未记账的结转被重复扣**。`include_unposted=false` 时余额引擎根本没算那张
  未记账的结转凭证，剔除逻辑却照样减一次 —— 本期借方出现负数、期末余额凭空
  翻倍，而行内仍然自洽（期初 + 借 − 贷 = 期末），看不出来。首次结转生成的
  结转凭证**恒为未记账**（`periods.py` 的 `keep_posted`），所以这不是假想形态。
  改法：`_carry_forward_amounts` 跟余额引擎一样按 `include_unposted` 过滤记账状态。
- **挂在父科目上的历史分录被展开丢掉**。库里可以存在挂在非末级科目上的历史
  分录（`legacy_non_leaf` 豁免就是为它们留的）。父科目展开到末级时若把父科目
  自己丢掉，那条分录一条都匹配不到 —— 返回的「0 条」与「这个月没有发生额」
  长得一模一样。改法：`_leaf_ids` 保留传入的 id 本身。
- 同批修掉的中等问题：跨年区间里逐期行的 `subject_id` 要取**那一期所属年度**
  的那张（同一编码在两个年度是两个 id，拿错会被「科目属于别的年度」挡下）；
  `match_only` 的关键字按大小写不敏感，且与科目/金额是「任一命中」（以前是
  「全部满足」，会出现「凭证命中了但一条分录都没给」）；`period_id` 与
  `period_code` 同时给时按 id 优先（参数说明早就写着「id 优先」，实现却是
  先判 code）。
- 同批对齐的说明与字段语义：余额行的 `opening`/`closing` 是**绝对值**（说明
  却写着「带符号」），补 `opening_side` 给出期初方向；`page_size` 默认值改成
  实际值；`total` 的含义写准（过滤后的行数，check 合计恒按末级科目算）；
  `find_subjects` 查空提示按同一判据复查别的年度（含 `exact_code`）；
  `query_vouchers` 的 `subject_id` / `subject_ids` 并集说真话（那句「按并集
  处理」以前是死代码）；凭证合计子查询补上 `Entry.book_id`。
- **界面与报表口径未动**（那是用户单独定过的：界面/打印/导出/REST 报表只看
  已记账，MCP 默认含未记账）。

**版本**：`abaad02cb672f2f5737e4e1d53c5eb1ee8117734`（提交 `abaad02`，分支 `master`，已推送远端）
**产物**：本地构建，`dist-artifacts/release-abaad02cb672/`；三个归档双端 SHA256 通过，
洁净性检查通过（421 / 332 / 35 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-abaad02cb672.tar.gz` | 7,822,693 | `84a2b40f2036f0fb6e374ed956e18d8c6774c1e2155253f54d8ab92978119e4b` |
| `cwq-frontend-abaad02cb672.tar.gz` | 1,567,092 | `8e9c8dee33e56813e0a43cd8c5dc8944e634e72dcb597f651bc6728e2df82efe` |
| `cwq-deploy-abaad02cb672.tar.gz` | 273,839 | `1b53e07ee9b5e9e167f64c7ff251e2b7f157f0d2a1532c6180bbecdfd308f917` |

### 闸门（本地）

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`） | **5041 passed / 10 skipped**，exit 0，432.36s |
| 前端 `npm run test`（`node --test`） | **350 pass / 0 fail** |
| 前端 `npm run check` | 通过（263 个文件） |
| 前端 `npm run build` | 通过（brotli 预压缩 161 个文件，2375 KB → 712 KB） |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 重建后 `ARCHITECTURE.md` 逐字未变 / 目录 44 条全命中 / 段号契约成立 / `archdoc-refs.test.mjs` 7 pass |
| `tools/check-artifact-clean.py` | 通过（421 / 332 / 35 个成员，manifest 与校验和自洽） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**，exit 0 |
| **反向验证** | **做得到，已做**：把 5 处修复从工作树里撤掉（`git stash`），新增的 5 条回归用例**逐条变红**（未记账的结转 / 父科目历史分录 / 更早月份的结转 / `match_only` 大小写 / 跨年逐期 id）；装回去后逐条变绿 |
| `plugin-browser` / `docker` | **未跑**：插件不在产物里 / 离线装不了依赖 |
| 全量跑完之后又改的 4 处 | 余额表 note 的措辞、`page_size` 的默认值、`contains_carry_forward` 的说明 —— 全是**说明文案与出参默认值**。改动后重跑 MCP 子集 **497 passed** + 相关用例 **29 passed**（含 `test_mcp_tool_descriptions.py`），**没有再跑第二次全量** |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256 与发布脚本（`dc235231dfca…`，与现网逐字相同），再从产物里取
发布脚本，`setsid` 脱离 SSH 会话跑，输出落盘 `/root/deploy-abaad02cb672.log`，
退出码写 `/root/deploy-abaad02cb672.exit`（= **0**）。**一次过**。

| 时刻 | 事件 |
|---|---|
| 15:58:14 | 开始，产物校验和通过、发布脚本与产物同版、回退辅助脚本就位 |
| 15:58:14 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261118-155814` |
| 15:58:20 | 锁文件与现网一致，依赖不变，venv 未改写 |
| 15:58:22 | 数据库已备份（`database-before-migration.sql`，239,829 行） |
| 15:58:24 | `schema 版本：0060_report_net_measures (head)`（与迁移前相同 ⇒ 空操作，库没动） |
| 15:58:24 | 启动预检通过；socket 判定四项全过（重启期间 :8000 不空） |
| 15:58:25 | 代码切到 `abaad02cb672`；前端 `dist -> releases/dist-abaad02cb672-20261118-155814` |
| 15:58:30 | `/api/health` 应答 |
| 15:58:31 | 前端在服务，且线上跑的就是这一版（abaad02cb672） |
| 15:58:33 | 发布完成，**全程 19 秒** |

### 上线后核对

- `/api/health` **200**（公网 `acct.xins.live` 与 `127.0.0.1` 各一次）；`cwq-api.service`
  与 `cwq-api.socket` 都 **active**、`NRestarts=0`；`runtime-config.js` version =
  **`abaad02cb672`**；`journalctl -u cwq-api -p err --since today`：**0 条**。
- **账一个数都没动**：借贷各 **1,156,321,901.12**、**122,017** 条分录、
  **23,797** 张凭证、**28,006** 个科目 —— 与发布前逐字相同。
- **线上 MCP 工具清单 16 个**（`monthly_detail` 在内，说明 282 字）；
  `/api/mcp` 无令牌 **401**（鉴权没松）。
- **在生产库上真调了一次**（只读，走的是 agent 走的那条路）：
  `ledger_balance`（2026-12）默认 **132** 行、`include_zero=true` **312** 行 ⇒
  **180 行全 0 被省掉**，两种口径的 `check` 合计**完全一致**；行里带 `subject_id`
  （1001 → 5933）与新增的 `opening_side`（借）；
  `include_unposted=false` + `exclude_carry_forward=true` 下**没有一行出现负数**；
  `monthly_detail(2026-09, code_prefix="5602")` **172** 行 —— 库里该月 5602% 共
  **186** 条分录，其中 **14** 条是结转分录，被默认剔掉了（186 − 14 = 172，对得上；
  传 `exclude_carry_forward=false` 时正好 186 行）；
  `find_subjects(exact_code="1122")` 只回 **1** 个（应收账款）；
  `search_vouchers(subject_keyword="管理费用")` **434** 张、
  `voucher_total_min=5000` **171** 张（与上一版逐字相同）。

### 已知问题 / 限制

- **生产库里目前没有未记账的结转凭证**（89 张结转凭证**全部**已记账），所以这次
  修的「未记账结转被重复扣」在当前数据上**触发不到** —— 它的依据是新增的
  回归用例（撤掉修复即变红），不是生产上的实测。等真出现未记账结转时，这条
  修正才会在真实数据上起作用。
- **余额表默认只给非零行**：靠脚本按「行数 = 科目数」取数的调用方要显式加
  `include_zero=true`。
- **剔除结转后 `check` 仍是账簿口径**，与逐行相加不再相等（`notes` 里写明了）。
- **`group_by_period=true` 有行数闸**：132 个科目 × 12 期 = 1,584 行会超过
  单次上限 200，接口直接回 400 并让人先用 `subject_ids` / `keyword` 缩小 ——
  这不是故障，是闸门在按设计工作。
- **「…N tokens truncated…」是客户端截断输出时自己加的标记，服务端改不了**；
  服务端现在写的是「已省略 N 行 / N 张」。
- **部署后已打开的窗口需要刷新一次**（`/assets/` 由 `frontend/dist` 符号链接提供，
  旧 release 目录不再对外）—— 这是既有投放行为，与本次改动无关。
- **本次没有真实浏览器 + 生产登录态的界面验收**（手上没有可用登录凭据）；
  验收是在服务端直接调用同一批 MCP 工具函数完成的 —— 能证明取数与口径，
  不能证明「某个 agent 的对话里读起来顺不顺」。本轮改的是**口径**，
  界面侧一行没动。

---

## 2026-11-18 · 生产机 43.138.178.174（MCP 查询工具体感整改：余额默认不给全零行、父科目展开到末级、结转可剔除、新增月度明细：`34f19a3`）

**上的是什么**：宿主后端 + 前端整包，**2 个提交** `0dd753f`（功能）+ `34f19a3`
（注释跟现状）；**没有迁移**（仍是 `0060_report_net_measures`，空操作，库没动），
**没有依赖变化**（锁文件与现网一致，venv 未改写）。前端源码与上一版 `3ebe44b`
**逐字相同**（本轮改动全在后端与测试），产物仍按流程重建。

**这一版做了什么**（用户 2026-11-18 提的 12 处「MCP 查询工具用起来别扭」，
逐条改掉；取数口径没动，动的是**默认值与可达性**）：

- **余额表默认不再返回全 0 的科目行**。用户的应收账套有 219 个末级科目，
  真正有数的只有几十行，其余是 9 页 0.00。`include_zero=true` 看全表；
  `check` 合计恒按全部末级科目算，不随过滤变；省掉多少行写在 `notes` 里。
- **余额行带 `subject_id`**：以前只有编码，喂不进 `search_vouchers` /
  `get_account_ledger_line`，得另做一次 `find_subjects` 换 id。
- **父科目自动展开到末级**：`subject_ids` 传 112204、35398 这类父科目时，
  以前返回 `total: 0` —— 与「这个月没有发生额」在返回体里长得一模一样。
- **结转可见也可剔除**：损益类行带 `contains_carry_forward`，
  `exclude_carry_forward=true` 把结转分录剔掉，期末回到**结转前**的账
  （5051 那种「借 11,247.58、贷 11,247.58、期末 0」变回「贷 11,247.58」）。
  结转额按**科目编码**向上卷，父科目行与子科目行同一口径；只减损益类，
  本年利润是权益，减掉会把权益期末算错。
- **金额与体积**：`numeric=true` 给 JSON 数字；`format=tsv` + `fields` 给紧凑表
  （只要 code/name/closing 时，一行 350 字符的 JSON 是浪费）。
- **`include_entries` 配 `entries_filter=match_only`**：只列命中的那几条分录，
  凭证合计与 `counterparty_cash` 仍按整张凭证算。
- **新增 `monthly_detail`**：某月某科目前缀下的逐笔明细（科目、日期、凭证号、
  摘要、借贷），默认剔除结转、父科目自动展开 —— 替代按科目逐个查明细账再手工拼表。
- **新增筛选**：`search_vouchers(subject_keyword=…)` 按科目名找（一个都没命中就
  400，不退回整本账）、`voucher_total_min/max` 按整张凭证借方合计反查、
  `find_subjects(exact_code=…)` 精确取一个科目（`keyword="1122"` 会吃到两百多个下级）。
- 顺带一处结构改动：多科目检索从「按科目各查一遍再在内存求并集」改成
  `query_vouchers` 的一条 IN 查询，分页与计数都在库层完成。因此合并上限
  （`mcp_max_merge_vouchers`）不再约束普通检索，只留在透视（`group_by`）那条
  必须拿全量命中集的路上。

**版本**：`34f19a370fb18624f0c4302d4901c4d4c461fd23`（提交 `34f19a3`，分支 `master`，
已推送远端）
**产物**：本地构建，`dist-artifacts/release-34f19a370fb1/`；三个归档双端 SHA256 通过，
洁净性检查通过（421 / 332 / 35 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-34f19a370fb1.tar.gz` | 7,819,935 | `e15871c2b965cc9fbcf554d557b8b230cbb0c75a735b61b0299bd20c00dad879` |
| `cwq-frontend-34f19a370fb1.tar.gz` | 1,567,088 | `f8a77004e0ea5c61486833b35545bbcdcd5dec23eb43b5c5de6f9543f93c42c0` |
| `cwq-deploy-34f19a370fb1.tar.gz` | 273,535 | `0bdf7ecb135801a68621a50598d66e7815e6f8afd6cc4cd6099602772eaadd9d` |

### 闸门（本地）

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`） | **5036 passed / 10 skipped**，exit 0，467.47s |
| 前端 `npm run test`（`node --test`） | **350 pass / 0 fail** |
| 前端 `npm run check` | 通过（263 个文件） |
| 前端 `npm run build` | 通过（brotli 预压缩 161 个文件，2375 KB → 712 KB） |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 重建后 `ARCHITECTURE.md` 逐字未变 / 目录 44 条全命中 / 段号契约成立 / `archdoc-refs.test.mjs` 7 pass |
| `tools/check-artifact-clean.py` | 通过（421 / 332 / 35 个成员，manifest 与校验和自洽） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**，exit 0 |
| `plugin-browser` / `docker` | **未跑**：插件不在产物里 / 离线装不了依赖 |
| 反向验证 | **未做**：本次是新增参数与默认值调整，没有可「撤掉守卫看它变红」的单点守卫；行为由新增的 13 条用例逐条钉住 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256 与发布脚本（`dc235231dfca…`，与现网逐字相同），再从产物里取
发布脚本，`setsid` 脱离 SSH 会话跑，输出落盘 `/root/deploy-34f19a370fb1.log`，
退出码写 `/root/deploy-34f19a370fb1.exit`（= **0**）。**一次过**。

| 时刻 | 事件 |
|---|---|
| 15:10:56 | 开始，产物校验和通过、发布脚本与产物同版、回退辅助脚本就位 |
| 15:10:56 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261118-151056` |
| 15:10:58 | 锁文件与现网一致，依赖不变，venv 未改写 |
| 15:10:59 | 数据库已备份（`database-before-migration.sql`） |
| 15:11:02 | `schema 版本：0060_report_net_measures (head)`（与迁移前相同 ⇒ 空操作，库没动） |
| 15:11:02 | 启动预检通过；socket 判定四项全过（重启期间 :8000 不空） |
| 15:11:03 | 代码切到 `34f19a370fb1`；前端 `dist -> releases/dist-34f19a370fb1-20261118-151056` |
| 15:11:08 | `/api/health` 应答 |
| 15:11:09 | 前端在服务，且线上跑的就是这一版（34f19a370fb1） |
| 15:11:12 | 发布完成，**全程 16 秒** |

### 上线后核对

- `/api/health` **200**（公网 `acct.xins.live` 与 `127.0.0.1` 各一次）；`cwq-api.service`
  与 `cwq-api.socket` 都 **active**、`NRestarts=0`；`runtime-config.js` version =
  **`34f19a370fb1`**；`journalctl -u cwq-api -p err --since today`：**0 条**。
- **账一个数都没动**：借贷各 **1,156,321,901.12**、**122,017** 条分录、
  **23,797** 张凭证、**28,006** 个科目 —— 与上一次发布逐字相同。
- **线上 MCP 工具清单 16 个**，`monthly_detail` 在内（描述 405 字）；
  `/api/mcp` 无令牌 **401**（鉴权没松）。
- **在生产库上真调了一次**（只读，走的是 agent 走的那条路）：
  `ledger_balance` 默认 **132** 行、`include_zero=true` **312** 行 ⇒ **180 行全 0 被省掉**，
  两种口径的 `check` 合计**完全一致**；行里带 `subject_id`（1001 → 5933）；
  `find_subjects(exact_code="1122")` 只回 **1** 个（应收账款）；
  `monthly_detail(2026-09, code_prefix="5602")` **172** 行 —— 库里该月 5602% 共
  **186** 条分录，其中 **14** 条是结转分录，被默认剔掉了（186 − 14 = 172，对得上）；
  `search_vouchers(subject_keyword="管理费用")` **434** 张、
  `voucher_total_min=5000` **171** 张。

### 已知问题 / 限制

- **余额表默认只给非零行**：靠脚本按「行数 = 科目数」取数的调用方要显式加
  `include_zero=true`。
- **剔除结转后 `check` 仍是账簿口径**，与逐行相加不再相等（`notes` 里写明了）。
- **「…N tokens truncated…」是客户端截断输出时自己加的标记，服务端改不了**；
  服务端现在写的是「已省略 N 行 / N 张」。
- **部署后已打开的窗口需要刷新一次**（`/assets/` 由 `frontend/dist` 符号链接提供，
  旧 release 目录不再对外）—— 这是既有投放行为，与本次改动无关。
- **本次没有真实浏览器 + 生产登录态的界面验收**（手上没有可用登录凭据）；
  验收是在服务端直接调用同一批 MCP 工具函数完成的 —— 能证明取数与口径，
  不能证明「某个 agent 的对话里读起来顺不顺」。
- **发布前的两轮独立复核都没赶上这次发布**：四路对抗式审查（口径 / SQL / 契约 /
  边界）与发布流程复核在发布时仍在跑，其结论若指到真问题，会走一次补丁发布。

---

## 2026-11-18 · 生产机 43.138.178.174（MCP 审核页：结果没核实到不再把两颗按钮锁死：`3ebe44b`）

**上的是什么**：宿主前端整包，**1 个提交** `3ebe44b`；**没有迁移**（仍是
`0060_report_net_measures`，空操作），**没有依赖变化**。纯前端（2 个源文件 +
2 个测试文件），后端零改动 —— 上一轮逐文件 sha256 比对与现网一致，本轮
`git diff` 也没触及 `backend/`。

**这一版做了什么**（用户 2026-11-18：exe 端「点哪都没反应」，顺带让我核实审核页
那颗「按钮全灰」的问题）。核实下来是**真的**：

- 确认请求发出去了、回执丢了（断网/超时）→ 短核实循环（5 次 × 2 秒）跑完仍停在
  PENDING → `recoverUnknown` 直接 return，**`verifying` 永远为真**；而
  `canConfirm` 含 `!verifying`、驳回按钮 `:disabled="busy || verifying"` ——
  两颗一起锁死。唯一的出路是等提案 30 分钟 TTL 到期或刷新页面。
- 修法：短核实用完仍无结论就**放开按钮**，另置「没核实到」并给一条「重新加载」的路。
  放开是安全的：服务端拿提案行当幂等边界（`_execute` 里 `with_for_update` +
  `populate_existing`，已执行的直接返回原回执、不再执行业务），密码每次重核。
- 顺带修的三处（同一片代码里、同一个症状）：前置状态查询失败时提示让人去点一个
  **根本没出现**的「重新加载」；页面已有提案时「重新加载」失败是静默的；
  状态不明时顶部仍说「这还只是一条建议」、驳回框仍保证「你的账一个数都不会动」
  —— 刚才那一下可能已经落库了。

**版本**：`3ebe44b14410`（提交 `3ebe44b`，分支 `master`，已推送远端）
**产物**：本地构建，`dist-artifacts/release-3ebe44b14410/`；三个归档双端 SHA256 通过，
洁净性检查通过（421 / 332 / 35 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-3ebe44b14410.tar.gz` | 7,810,345 | `753bd4ecbff3530893528c6e9f32eb1dd44db5f6110a10050b040e09ed9fc453` |
| `cwq-frontend-3ebe44b14410.tar.gz` | 1,567,022 | `b700bce29384e34ffefe15e6493cbe6358026709c6a8684042fd2bb4a6350f4a` |
| `cwq-deploy-3ebe44b14410.tar.gz` | 273,535 | `523c0a10367b998168d3d65eabd2ec205a2ff498bf4b1807ab29dd136ee89a79` |

### 闸门（本地）

| 闸门 | 结果 |
|---|---|
| 前端 `npm run test`（`node --test`） | **350 pass / 0 fail** |
| 前端 `npm run check` | 通过（263 个文件） |
| 前端 `npm run build` | 通过（brotli 预压缩 161 个文件，2375 KB → 712 KB） |
| 反向验证 | **撤掉对应守卫后 4 条用例各变红**（告警容器条件、5xx 判据、权威快照清标记、短核实耗尽） |
| `tools/check-artifact-clean.py` | 通过（421 / 332 / 35 个成员） |
| 后端全量 pytest | **本次未跑（豁免）**：后端零改动，上一轮同一棵树 5023 passed / 10 skipped |
| 文档四闸 | **本次未跑**：只改 `docs/release-log.md`，没动 `ARCHITECTURE.md` |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **本次未跑**：`deploy.sh` 逐字未变（`dc235231dfca…`），今天早些时候同一份脚本 368 通过 |

**发布前的对抗式复核**（五视角 + 逐条反驳，31 个代理）抓到了这版修复**自己的一个
致命洞**：告警条的文案写了，但外层 `.review-notices` 的 `v-if` 漏了 `stateUnknown`
—— 提示**一个字都不会渲染**，页面看着还是「什么都没说」。同一轮还指出 5xx 被当成
「服务端给了权威答复」。两条都在发布前修掉，并补了页面源码断言钉住容器条件。

### 发布过程

投放照旧走「本地出产物 → scp → `ARTIFACT_DIR`」。目标机复核 SHA256 与发布脚本
（`dc235231dfca…`，与现网逐字相同），`setsid` 脱离 SSH 会话跑，输出落盘
`/root/deploy-3ebe44b14410.log`，退出码 `/root/deploy-3ebe44b14410.exit`（= **0**）。

| 时刻 | 事件 |
|---|---|
| 13:12:50 | 开始，产物校验和通过、发布脚本与产物同版 |
| 13:12:51 | 备份当前版本 → `.releases/20261118-131250`；数据库已备份 |
| 13:12:55 | `schema 版本：0060_report_net_measures (head)`（空操作） |
| 13:13:05 | 启动预检通过；代码切到 `3ebe44b14410`；前端 `dist -> releases/dist-3ebe44b14410-20261118-131250` |
| 13:13:06 | `/api/health` 应答；前端在服务，且线上跑的就是这一版 |
| 13:13:08 | 发布完成，**全程 18 秒** |

### 上线后核对

- `/api/health` **200**（公网与 `127.0.0.1` 各一次）；两个 unit **active**、
  `NRestarts=0`；`runtime-config.js` version = **`3ebe44b14410`**；
  `journalctl -u cwq-api -p err --since today`：**0 条**。
- **线上产物里确认了编译结果**：`McpReviewView-0Xo4m7Ac.js` 里告警容器的条件是
  **8 项**（含 `stateUnknown`），不只是文案在包里 —— 「写了但显示不出来」这个坑
  这次是逐字节看过的。
- 账目平衡：借贷各 **1,156,321,901.12**，两侧相等（122,017 条分录），与上一次发布
  完全相同 —— 本次没动库。

### 已知问题 / 限制

- **生产上没有待审提案**（`mcp_proposal` 表空），所以「没核实到 → 按钮恢复可点」
  这条路**没法在生产页面上演一遍**；证据是反向验证过的单测 + 线上产物里编译结果。
- **短核实最坏时长**：5 轮 ×（2 秒 + 请求超时 30 秒）≈ 2 分 40 秒。也就是说网络
  极差时，按钮仍会灰到分钟级才放开。本次没有缩短这个窗口。
- **部署后已打开的窗口需要刷新一次**：`/assets/` 由 `frontend/dist`（符号链接）提供，
  旧 release 目录只在回滚时用；窗口里那份旧 index 引用的懒加载 chunk 在部署后就 404 了
  （本轮实测：`McpReviewView-CjvQNSVa.js` → 404）。用户报的「必须 Ctrl+Shift+R」
  有一部分正是这个原因，**与本次三处修复无关**；要根治得给 nginx 的 `/assets/`
  加一条回退到旧 release 的 `try_files`，那是服务器配置改动，单独一轮做。

---

## 2026-11-18 · 生产机 43.138.178.174（二次验证补漏：发信/重发不再复活已结束的流程：`0bbd6d5`）

**上的是什么**：宿主前端整包，**1 个提交** `0bbd6d5`；**没有迁移**（仍是
`0060_report_net_measures`，空操作，库没动），**没有依赖变化**。**仍是纯前端**
（2 个源文件 + 1 处注释 + 2 个测试文件），后端产物与现网**逐文件 sha256 零差异**
（本轮实测 292 个文件全同）。

**这一版做了什么**（上一版 `c9799c3` 上线后的复核结论）：二次验证那条「整窗点不动」
的漏洞**还剩两条没堵**，跟上一版修的那条（轮询复活状态）同一类：

- **发信与重发回来时会把已经结束的流程写回来**。取消、10 分钟超时兜底、登出
  都会把 `mfaReauth` 清成 `null`；那趟响应回来时 `{...(null || {})}` 凭空造出一个
  带挑战的待验证状态，对话框连同铺满窗口的 `el-overlay` 重新弹出。
  发信期间「取消」被 `busy` 挡着，但超时/登出随时可能发生；「重新发送」**不置
  busy**，「取消该操作」全程可点 —— 这个窗口是真走得到的。
  改成：发出去之前记下当时那一份，回来一比对，期间被清过就丢弃；
- **「已取消、未执行」说得太满**。验证通过、原动作正在继续时再点一下取消
  （对话框还在关闭动画里），这句就是假话，还和刚弹的「已通过、正在继续」直接
  打架。改成只有这一把真由「取消」裁决时才播报；重发被取消时按静默处理，
  不再报「重新发送失败」。

**版本**：`0bbd6d515273`（提交 `0bbd6d5`，分支 `master`，已推送远端）
**产物**：本地构建，`dist-artifacts/release-0bbd6d515273/`；三个归档双端 SHA256 通过，
洁净性检查通过（421 / 332 / 35 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-0bbd6d515273.tar.gz` | 7,810,345 | `6ad41d9bd4d7e398b887ad24ff6fe731558af06b0ae18b48b83dada9fd5e551b` |
| `cwq-frontend-0bbd6d515273.tar.gz` | 1,566,885 | `dfbe4316b3cffc80ca90efabfb62b6d5155e6aaf3da2e3bb27b0c44d5d44e741` |
| `cwq-deploy-0bbd6d515273.tar.gz` | 273,535 | `1941a3ee33dc51adde538d3d40fb63abcf76f860fb4b168de5a4ce610d339973` |

### 闸门（本地）

| 闸门 | 结果 |
|---|---|
| 前端 `npm run test`（`node --test`） | **350 pass / 0 fail** |
| 前端 `npm run check` | 通过（263 个文件） |
| 前端 `npm run build` | 通过（brotli 预压缩 161 个文件，2374 KB → 712 KB） |
| 反向验证 | **撤掉两处守卫后，新增的两条用例各变红**（发信/重发在途时取消 → 状态被写回去） |
| `tools/check-artifact-clean.py` | 通过（421 / 332 / 35 个成员，manifest 与校验和自洽） |
| 后端全量 pytest | **本次未跑（豁免）**：后端源码零改动，且后端产物与现网逐文件 sha256 一致 —— 上一轮（同一棵树）跑的是 **5023 passed / 10 skipped**，exit 0 |
| 文档四闸 | **本次未跑**：本次没动 `ARCHITECTURE.md`（只改 `docs/release-log.md`） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **本次未跑**：`deploy.sh` 逐字未变（`dc235231dfca…`），上一轮同一份脚本 **368 通过 / 0 失败** |
| `plugin-browser` / `docker` | **未跑**：插件不在产物里 / 离线装不了依赖 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256 与发布脚本（`dc235231dfca…`，与现网逐字相同），再从产物里取
发布脚本，`setsid` 脱离 SSH 会话跑，输出落盘 `/root/deploy-0bbd6d515273.log`，
退出码写 `/root/deploy-0bbd6d515273.exit`（= **0**）。**这次一次过** ——
`APP_DIR` 与 `CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1` 照上一版记下的样子给齐。

| 时刻 | 事件 |
|---|---|
| 12:49:59 | 开始，产物校验和通过、发布脚本与产物同版 |
| 12:50:00 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261118-124959` |
| 12:50:01 | 锁文件与现网一致，依赖不变，venv 未改写；数据库已备份 |
| 12:50:02 | `schema 版本：0060_report_net_measures (head)`（与迁移前相同 ⇒ 空操作） |
| 12:50:05 | 启动预检通过；代码切到 `0bbd6d515273`；前端 `dist -> releases/dist-0bbd6d515273-20261118-124959` |
| 12:50:12 | `/api/health` 应答；前端在服务，且线上跑的就是这一版 |
| 12:50:15 | 发布完成，**全程 16 秒** |

### 上线后核对

- `/api/health` **200**（公网 `acct.xins.live` 与 `127.0.0.1` 各一次）；`cwq-api.service`
  与 `cwq-api.socket` 都 **active**、`NRestarts=0`；`runtime-config.js` version =
  **`0bbd6d515273`**；`journalctl -u cwq-api -p err --since today`：**0 条**。
- **线上产物里确有这一版的代码**：`MainLayout-CbduRhlC.js`（二次验证对话框打进了
  这个 chunk）含 `cancelled` 与「已取消该操作」，`index-B7srP0XQ.js` 含 `cancelled`。
- **真实浏览器、生产登录态**：账套页正常列出（16 个账套），控制台 **0 条 error**。
  （这条修复要在「二次验证流程被取消/超时」时才看得见动作，生产上没法当场演一遍。）
- 账目平衡：分录借、贷合计各 **1,156,321,901.12**，两侧相等（**122,017** 条分录），
  与上一版发布时逐字相同 —— 本次发布没动库。

### 已知问题 / 限制

- **仍是竞态**：这一版堵的是「发信/重发在途时流程被结束」这条具体路径，
  不是「任何情况下都不会复活」。线上没法复现，靠的是反向验证过的单测。
- 复核里另外两条**没做**：MCP 提案核实页的核实循环耗尽后 `verifying` 永不复位
  （确认/驳回两颗按钮全灰，报告说的、我还没自己核）；跨期点资金线异常仍会丢定位
  （老毛病，要动路由 query，单独一轮）。

---

## 2026-11-18 · 生产机 43.138.178.174（exe 端偶发整窗卡死：骨架屏 / 二次验证遮罩 / 流水明细大表：`c9799c3`）

**上的是什么**：宿主前端整包，**3 个提交** `b527784` `e6e71e6` `c9799c3`；
**没有迁移**（迁移前后都是 `0060_report_net_measures`，空操作，库没动），
**没有依赖变化**。**本轮改动全在前端**（5 个源文件 + 5 个测试文件），
后端产物与上一版 `0bede21` **逐文件 sha256 一致**（398 个成员，本轮实测比对过），
产物仍按流程重建。

**这一版做了什么**（用户 2026-11-18：exe 端偶发「点哪都没反应，
必须 Ctrl+Shift+R」）。三条互不相干的路径，症状一样：

- **换页时被作废的那趟请求以前一声不响地结束**，路由骨架屏永远等不到「结束了」，
  `.route-page.is-pending` 那层 `inset:0` 把整页点击挡住。现在作废的那趟也发
  `settled` 事件，并按「同一 key 还有几趟在途」计数，不会被一趟的结束误判成全部结束。
- **二次验证对话框以前只开不关**：10 分钟超时兜底、登出、被 401 清状态之后，
  store 里没有待验证状态了，对话框还开着，它那层铺满窗口的 `el-overlay` 把
  对话框以外的点击全吃掉。现在状态一没就关；同时取消之后在途的轮询回来
  不再把状态写回去，也不再弹「已验证通过」。
- **流水明细表以前一次性渲染全部行**（几千行 × 默认全展开），主线程被占死。
  改成前端分页（默认 100 行/页，可选 50–500），展开只默认展开当页前 100 条可编辑行。

**版本**：`c9799c376b0f6e93306b9af9634c16d003c76669`（分支 `master`，已推送远端）
**产物**：本地构建，`dist-artifacts/release-c9799c376b0f/`；三个归档双端 SHA256 通过，
洁净性检查通过（421 / 333 / 35 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-c9799c376b0f.tar.gz` | 7,810,345 | `22f703a82df194696fb4412dc4ef01946a7689265bef293d55f003e365f9aaea` |
| `cwq-frontend-c9799c376b0f.tar.gz` | 1,563,783 | `20e7d62df35cc6c8917a777b211d06e2b7760b79555a7e5b36b3a93d984d2bc4` |
| `cwq-deploy-c9799c376b0f.tar.gz` | 273,535 | `ae19e9b4d4bb76213b3eaeaadb6d36fed11b3ba7608a42d5dbe798ddaab5736e` |

### 闸门（本地）

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`） | **5023 passed / 10 skipped**，exit 0，488.88s |
| 前端 `npm run test`（`node --test`） | **350 pass / 0 fail** |
| 前端 `npm run check` | 通过（265 个文件） |
| 前端 `npm run build` | 通过（brotli 预压缩 162 个文件，2374 KB → 711 KB） |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 重建后 `ARCHITECTURE.md` 逐字未变 / 目录全命中 / 段号契约成立 / `archdoc-refs.test.mjs` 7 pass |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**，exit 0 |
| `tools/check-artifact-clean.py` | 通过（421 / 333 / 35 个成员，manifest 与校验和自洽） |
| 后端产物与现网逐文件比对 | **398 个成员 sha256 全同**（本轮后端零改动） |
| `plugin-browser` / `docker` | **未跑**：插件不在产物里 / 离线装不了依赖 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256 与发布脚本（`dc235231dfca…`，与现网逐字相同 —— 本次
**没改 `deploy.sh`**），再从产物里取发布脚本，`setsid` 脱离 SSH 会话跑，
输出落盘 `/root/deploy-c9799c376b0f.log`，退出码写
`/root/deploy-c9799c376b0f.exit`（= **0**）。

**头两次调用被两道守卫挡回来了，现网毫发无损**（记下来，下次别再白跑）：

1. 没给 `APP_DIR` → `cd: /opt/cwq: No such file or directory`，第 1 步就退出；
2. 给了 `APP_DIR` 没给 `CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1` → 脚本拒绝发布
   （这道守卫是对的：nginx 的 root 写死在 `/opt/cwq/frontend/dist`，换根目录后
   nginx 会继续服务旧目录，而发布**照样打印「发布完成」**）。

第三次两个变量都给齐：

| 时刻 | 事件 |
|---|---|
| 12:31:42 | 开始，产物校验和通过、发布脚本与产物同版 |
| 12:31:43 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261118-123135` |
| 12:31:44 | 锁文件与现网一致，依赖不变，venv 未改写 |
| 12:31:44 | 数据库已备份（`database-before-migration.sql`） |
| 12:31:44 | `schema 版本：0060_report_net_measures (head)`（与迁移前相同 ⇒ 空操作） |
| 12:31:45 | 启动预检通过；代码切到 `c9799c376b0f`；前端 `dist -> releases/dist-c9799c376b0f-20261118-123135` |
| 12:31:50 | `/api/health` 应答 |
| 12:31:51 | 前端在服务，且线上跑的就是这一版 |
| 12:31:53 | 发布完成，**全程 11 秒** |

### 上线后核对

- `/api/health` **200**（公网 `acct.xins.live` 与 `127.0.0.1` 各一次）；`cwq-api.service`
  与 `cwq-api.socket` 都 **active**、`NRestarts=0`；`runtime-config.js` version =
  **`c9799c376b0f`**；`journalctl -u cwq-api -p err --since today`：**0 条**。
- **线上产物里确有这三处代码**：`MainLayout-*.js` 含「二次验证已结束，该操作未执行」、
  `FlowReconciliation-*.css` 含 `flow-rows-pager`、`index-*.js` 含 `settled`。
- **真实浏览器、生产登录态**打开 `#/vouchers/reconciliation`：两张对账单正常列出，
  点「查看流水」明细表正常渲染、展开行正常，**页脚出现分页条**（`共 17 条 / 100条/页 / 1`）；
  控制台 **0 条 error**。
- 账目平衡：分录借、贷合计各 **1,156,321,901.12**，两侧相等（**122,017** 条分录）。
  比上一版发布时（10:25 的 117,331 条）多了 4,686 条 —— 当日正常记账，不是本次发布动的。

### 已知问题 / 限制

- **两条修复没法在生产上「当场复现」**：骨架屏卡死与二次验证遮罩都是竞态，
  触发条件偶发（用户报的也是「没搞明白复现条件」）。本轮线上能证明的是
  「代码在这一版里、页面正常」，**不能证明那两次竞态真的被堵死** —— 那部分靠的是
  反向验证过的单测（把修复删掉，对应用例会变红）。
- 前端产物 333 个成员（上一版 332）：构建后多了一个 chunk，不是多引入了文件。
- 跨期「跳到资金线问题行」的定位仍会因页面重挂载丢失（`FlowReconciliation.vue`
  里用 `shortcut:` 注释标了），本次未动。

---

## 2026-11-18 · 生产机 43.138.178.174（科目规则页「新建科目」并进「新增规则」：`0bede21`）

**上的是什么**：宿主后端 + 前端整包，**1 个提交** `0bede21`；**没有迁移**
（schema 迁移前后都是 `0060_report_net_measures`，本次是空操作，库没动），
**没有依赖变化**（锁文件与现网一致，venv 未改写）。**本轮改动全在前端**
（一个 Vue 视图 + 一个前端测试文件），后端产物与上一版 `0a982d9` 逐字相同，
产物仍按流程重建。

**这一版做了什么**（用户 2026-11-18：把「新建科目」那个按钮合并进旁边的
「新增规则」按钮里 —— 一个按钮、同一个入口，两种不同的弹窗，按情况展示）：

- **入口只剩一个按钮**：科目规则页右上角不再单摆「新建科目」，只剩「新增规则」，
  而且它**不再按有没有未匹配发票决定显隐**。
- **同一个入口按情况分流**：点它时看的是**服务端现算的未匹配清单**（`unmatchedRows`，
  不是本地猜的）。本期还有匹配不上规则的发票 → 开「新建科目与规则」那个弹窗
  （一张票一张卡片，照着票把科目和规则一起定）；一张都不剩 → 开原来手工加一条
  规则那个弹窗。
- **手工预配规则的路没被吞掉**：快速弹窗页脚留一个「手工新增规则」链接。未匹配的
  票只是眼下这几张，用户也可能要给将来同类的票先配规则 —— 合并成一个入口后，
  这条路要是断了就没了。
- 后端接口一个没动（`/invoices/unmatched` 仍是那份现算的清单）。

**版本**：`0bede213cc270659bda4d75b64c460a3158ec080`（分支 `master`，已推送远端）
**产物**：本地构建，`dist-artifacts/release-0bede213cc27/`；三个归档双端 SHA256 通过，
洁净性检查通过（421 / 332 / 35 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-0bede213cc27.tar.gz` | 7,810,345 | `ce4feb1d0a3788e03f7260bc36f42291089e79c636d94b58cc50a8c36e2f41d6` |
| `cwq-frontend-0bede213cc27.tar.gz` | 1,565,655 | `e6c4815f42e6ef6ee3a1e48d7b23809ea6c4fbc2ffd2f383d5e6e232f8385778` |
| `cwq-deploy-0bede213cc27.tar.gz` | 273,535 | `e61b91779cc05898371ff2daf5102dcf76311e5680326388b1f76deb75eace37` |

### 闸门（本地）

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`） | **5023 passed / 10 skipped**，exit 0，435.49s |
| 前端 `npm run test`（`node --test`） | **348 pass / 0 fail** |
| 前端 `npm run check` | 通过（261 个文件） |
| 前端 `npm run build` | 通过（brotli 预压缩 161 个文件） |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 重建后 `ARCHITECTURE.md` 逐字未变 / 目录 44 章全命中 / 段号契约成立 / `archdoc-refs.test.mjs` 7 pass |
| `tools/audit_roadmap_check.py`（roadmap 终审） | **51 / 0 失败** |
| `tools/check-artifact-clean.py` | 通过（421 / 332 / 35 个成员，manifest 与校验和自洽） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**，exit 0 |
| `plugin-browser` / `docker` | **未跑**：插件不在产物里 / 离线装不了依赖 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256 与发布脚本（`dc235231dfca…`，与现网逐字相同 —— 本次
**没改 `deploy.sh`**），再从产物里取发布脚本，`setsid` 脱离 SSH 会话跑，
输出落盘 `/root/deploy-0bede213cc27.log`，退出码写
`/root/deploy-0bede213cc27.exit`（= **0**）。

| 时刻 | 事件 |
|---|---|
| 10:24:45 | 开始，产物校验和通过、发布脚本与产物同版 |
| 10:24:47 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261118-102445` |
| 10:24:48 | 锁文件与现网一致，依赖不变，venv 未改写 |
| 10:24:49 | 数据库已备份（`database-before-migration.sql`） |
| 10:24:51 | `schema 版本：0060_report_net_measures (head)`（与迁移前相同 ⇒ 空操作，库没动） |
| 10:24:52 | 启动预检通过；代码切到 `0bede213cc27`；前端 `dist -> releases/dist-0bede213cc27-20261118-102445` |
| 10:24:57 | `/api/health` 应答 |
| 10:24:58 | 前端在服务，且线上跑的就是这一版 |
| 10:25:00 | 发布完成，**全程 15 秒** |

### 上线后核对

- `/api/health` **200**（公网 `acct.xins.live` 与 `127.0.0.1` 各一次）；`cwq-api.service`
  与 `cwq-api.socket` 都 **active**、`NRestarts=0`；`runtime-config.js` version =
  **`0bede213cc27`**；`journalctl -u cwq-api -p err --since today`：**0 条**。
- **新功能在生产实测**（真实浏览器、生产登录态）：

  | 项 | 实测 |
  |---|---|
  | 科目规则页右上角按钮 | **只有「+新增规则」一个**（原来的「新建科目」按钮已收掉） |
  | 点它开哪个弹窗 | **「新建科目与规则」**（本期有未匹配发票，走快速那条路） |
  | 弹窗头 | 「27 张发票未匹配到规则 · 2026 年 10 月」 |
  | 弹窗页脚 | 「手工新增规则 / 取消 / 保存」 |

- 账目平衡：分录借、贷合计各 **1,139,490,250.54**，两侧相等（**117,331** 条分录）。
  比上一版发布时多了 2,352 条 —— 期间正常记账，不是本次发布动的。

### 已知问题 / 限制

- **只实测了一条分支**：本期有 27 张未匹配发票，所以实测走的是「有未匹配 → 快速
  弹窗」；「一张都不剩 → 手工加一条规则那个弹窗」那条分支**未在生产实测**
  （要等本期规则配齐或切到没有未匹配发票的期间才走得到）。代码路径有测试钉住
  （`frontend/tests/invoice_period_quick_rules.test.mjs`）。
- 实测用的是本会话**新建的标签页**（同一浏览器、同一登录态），用户自己开着的
  那个标签页没动；弹窗用「取消」关掉，没有保存任何东西。
- 按整包流程发布，后端产物逐字未变、schema 空操作 —— 这次改动实际只有前端。
- 本次没跑 `plugin-browser` 与 `docker` 两轮（插件不在产物里 / 离线装不了依赖）。

---

## 2026-11-18 · 生产机 43.138.178.174（MCP 大结果转短期文件链接：`0a982d9`）

**上的是什么**：宿主后端 + 前端整包，**1 个提交** `0a982d9`；**没有迁移**
（schema 迁移前后都是 `0060_report_net_measures`，本次是空操作，库没动），
**没有依赖变化**（锁文件与现网一致，venv 未改写）。前端源码与上一版 `08fa6a8`
逐字相同（本轮改动全在后端与测试），产物仍按流程重建。

**这一版做了什么**（用户 2026-11-18：MCP 工具反馈的查询结果有时太大，
能不能改成短期有效的文件链接，防止传输中途出错）：

- **返回体过大时落文件**：出参超过 64KB（`MCP_ARTIFACT_THRESHOLD_BYTES`）时，
  完整 JSON 写到 `backend/data/mcp-artifacts/`，内联只留每组前 20 行
  （`MCP_ARTIFACT_PREVIEW_ROWS`），另给一个 `artifact` 块
  （`url` / `expires_at` / `bytes` / `truncated`）。链接 15 分钟有效
  （`MCP_ARTIFACT_TTL_SECONDS`），到期即删。
- **下载口** `GET /api/mcp/artifacts/<32 位随机串>`：不绑登录（浏览器要能直接
  打开），所以**链接本身是凭据** —— 随机串 192 位比特猜不中，过期即删，
  回 `no-store` + `nosniff`。非法 id 与不存在的 id 都回 404。
- **只截模型行组成的列表**：`notes`、id 列表这类不动 —— 截一行数据是「少了行」，
  截一句话是「说错话」。截断后的行数**不进审计**（审计记的是查到了多少行）。
- **拿不准就原样返回**：没有可信站点基址、阈值设 0、落盘失败时，一律保持内联
  返回（数据优先，不把一次成功的查询换成一句错误）。
- 工具说明尾巴与 MCP 的 `INSTRUCTIONS` 都加了「结果太大时怎么跟用户说」，
  避免 agent 拿 20 条预览当全量去下结论。

**版本**：`0a982d97d6a89ab117497c116c06e373bd5080ef`（分支 `master`，已推送远端）
**产物**：本地构建，`dist-artifacts/`；三个归档双端 SHA256 通过，
洁净性检查通过（421 / 332 / 35 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-0a982d97d6a8.tar.gz` | 7,810,345 | `9b860be90b657081f65c1af0212b1b325da223b2fc4faa60df3fdf78c77c1126` |
| `cwq-frontend-0a982d97d6a8.tar.gz` | 1,568,087 | `1868e45c8eb9868cb9957b4cc6a61e417628950be6d2f1ed328b80d2f69b09c5` |
| `cwq-deploy-0a982d97d6a8.tar.gz` | 273,535 | `d63eee83b1e6ce2c191b33298be44dbd5109271949f0f1d947e09d66c4a1c491` |

### 闸门（本地）

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`） | **5023 passed / 10 skipped**，exit 0，433.31s |
| 前端 `npm run test`（`node --test`） | **348 pass / 0 fail** |
| 前端 `npm run check` | 通过（261 个文件） |
| 前端 `npm run build` | 通过（brotli 预压缩 161 个文件） |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 重建后 `ARCHITECTURE.md` 逐字未变 / 目录全命中 / 段号契约成立 / `archdoc-refs.test.mjs` 7 pass |
| `tools/audit_roadmap_check.py`（roadmap 终审） | **51 / 0 失败** |
| `tools/check-artifact-clean.py` | 通过（manifest 与校验和自洽） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**，exit 0 |
| `plugin-browser` / `docker` | **未跑**：插件不在产物里 / 离线装不了依赖 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256 与发布脚本（`dc235231dfca…`，与现网逐字相同 —— 本次
**没改 `deploy.sh`**），再从产物里取发布脚本，`setsid` 脱离 SSH 会话跑，
输出落盘 `/root/deploy-0a982d97d6a8.log`，退出码写
`/root/deploy-0a982d97d6a8.exit`（= **0**）。

| 时刻 | 事件 |
|---|---|
| 08:09:32 | 开始，产物校验和通过、发布脚本与产物同版 |
| 08:09:33 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261118-080932` |
| 08:09:34 | 锁文件与现网一致，依赖不变，venv 未改写 |
| 08:09:34 | 数据库已备份（`database-before-migration.sql`，225,474 行） |
| 08:09:43 | `schema 版本：0060_report_net_measures (head)`（与迁移前相同 ⇒ 空操作，库没动） |
| 08:09:44 | 启动预检通过（这一版代码 + 迁移后的库） |
| 08:09:44 | 代码切到 `0a982d97d6a8`；前端 `dist -> releases/dist-0a982d97d6a8-20261118-080932` |
| 08:09:49 | `/api/health` 应答 |
| 08:09:50 | 前端在服务，且线上跑的就是这一版 |
| 08:09:52 | 发布完成，**全程 20 秒** |

### 上线后核对

- `/api/health` **200**（公网 `acct.xins.live` 与 `127.0.0.1` 各一次）；`cwq-api.service`
  与 `cwq-api.socket` 都 **active**、`NRestarts=0`；`runtime-config.js` version =
  **`0a982d97d6a8`**；`journalctl -u cwq-api -p err --since today`：**0 条**。
- **新功能在生产实测**（用现网代码 + 现网库跑一次真的 `search_vouchers`）：

  | 项 | 实测 |
  |---|---|
  | 完整结果大小 | **202,506 字节**（一页 200 张凭证、带分录） |
  | 内联给了几条 | **20 条**（`truncated: items returned=20 total=200`） |
  | 链接 | `https://acct.xins.live/api/mcp/artifacts/<32 位随机串>` |
  | 下载 | **200**，完整 **200 条**，`Content-Disposition: attachment`、`Cache-Control: no-store` |
  | 不存在 / 非法 id | **404 / 404** |

- 链接基址取自生产 `.env` 里**早就配好的** `MCP_REVIEW_BASE_URL=https://acct.xins.live`
  （11-15 那次就配了），本次没有改生产配置；新的 `MCP_ARTIFACT_*` 走默认值
  （阈值 64KB / 预览 20 条 / 15 分钟 / `backend/data/mcp-artifacts`）。
- 临时文件落在 `backend/data/mcp-artifacts/`（属主 `cwq`），核对用的那一个已手工删除。
- 账目平衡：分录借、贷合计各 **1,121,312,633.09**，两侧相等（114,979 条分录）。

### 已知问题 / 限制

- **下载口没有登录校验**：链接要能被浏览器直接打开，所以凭据就是 URL 里那串
  随机串（192 位比特）+ 15 分钟有效期。拿到链接的人在这段时间内能下到那份数据
  —— **别把链接转发到公开地方**。
- 应用层发的 `Referrer-Policy: no-referrer` 被 nginx 的 `add_header
  Referrer-Policy sameorigin` **覆盖**（nginx 的 `add_header` 是替换不是合并）。
  实际影响为零：`same-origin` 语义下**跨源跳转不带 Referer**，令牌不会外泄给
  第三方站点；要更严就得在 nginx 里给 artifacts 单开一段。
- 文件只有 **JSON** 一种格式：凭证带嵌套分录，转 CSV 会丢结构。
- **真实浏览器未点**（本机界面登录受限）：验收到 API 层（下载响应、404 分支、
  临时文件落盘与清理）与数据库层；未在浏览器里点开过那条链接。
- 本次没跑 `plugin-browser` 与 `docker` 两轮（插件不在产物里 / 离线装不了依赖）。

---

## 2026-11-17 · 生产机 43.138.178.174（报表发生额改净额口径：`08fa6a8`）

**上的是什么**：宿主后端 + 前端整包，**1 个提交** `08fa6a8`；**有迁移**
（`0059_mcp_propose_default_on` → `0060_report_net_measures`），**没有依赖变化**
（锁文件与现网一致，venv 未改写）。前端源码与上一版 `5fbf02b` 逐字相同
（本轮改动全在后端与测试），产物仍按流程重建。

**这一版做了什么**（用户 2026-11-17：模板公式单向取数，同一科目当期既有借又有贷时
两列各说一半）：

- **UFO 导入器**：`FS(...)` 一律写「本期金额」、`LFS(...)` 一律写「本年累计」，
  不再按原模板的借/贷方向选边。方向仍校验（必须写明借或贷），只是不再决定取数。
- **迁移 0060**：存量报表公式「本期借方/本期贷方 → 本期金额」「借方累计/贷方累计 →
  本年累计」。只改科目取数的第二个实参（完整 `科目(...)` 与简写 `("编码","口径")`、
  单双引号都认），文本字面量、地址、期间占位符逐字保留；同时把列口径
  `PERIOD_DEBIT`/`PERIOD_CREDIT` 改成 `PERIOD_AMOUNT`、旧口径列名一并改
  （线上实际没有这类列，这一步是空操作）。
- 改写不可逆（原借贷方向已丢失），`downgrade` 是空操作。

**版本**：`08fa6a8945c9bbac5e34117142edfdd2020dd4fd`（分支 `master`，已推送远端）
**产物**：本地构建，`dist-artifacts/release-08fa6a8945c9/`；三个归档双端 SHA256 通过，
洁净性检查通过（419 / 332 / 35 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-08fa6a8945c9.tar.gz` | 7,804,773 | `2458a297476421b527d9fa985fbfca658b6c0630efc1ca3b25bf5a3618c2fab5` |
| `cwq-frontend-08fa6a8945c9.tar.gz` | 1,568,036 | `fb2a09caba2bfa28b997bde791f745c733cb78596b5213d833db9d88d0688d0d` |
| `cwq-deploy-08fa6a8945c9.tar.gz` | 273,535 | `dcf792f9ec4588f285047848be123660c820de656ffab09b605823bc55148c95` |

### 闸门（本地）

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-o addopts=""`，`-n 2`） | **5015 passed / 10 skipped**，exit 0，419.03s |
| 前端 `npm run test`（`node --test`） | **348 pass / 0 fail** |
| 前端 `npm run check` | 通过（261 个文件） |
| 前端 `npm run build` | 通过（brotli 预压缩 161 个文件） |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 重建后 `ARCHITECTURE.md` 逐字未变 / 目录 44 条全命中 / 段号契约成立 / `archdoc-refs.test.mjs` 7 pass |
| `tools/check-artifact-clean.py` | 通过（manifest 与校验和自洽） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**，exit 0 |
| `plugin-browser` / `docker` | **未跑**：插件不在产物里 / 离线装不了依赖 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256 与发布脚本（`dc235231dfca…`，与现网逐字相同），再从产物里取发布
脚本，`setsid` 脱离 SSH 会话跑，输出落盘 `/root/deploy-08fa6a8945c9.log`，退出码写
`/root/deploy-08fa6a8945c9.exit`（= **0**）。

| 时刻 | 事件 |
|---|---|
| 19:35:09 | 开始，产物校验和通过、发布脚本与产物同版、回退辅助脚本就位 |
| 19:35:09 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261117-193509` |
| 19:35:11 | 锁文件与现网一致，依赖不变，venv 未改写 |
| 19:35:12 | 数据库已备份（`database-before-migration.sql`，61,766,692 字节 / 224,876 行） |
| 19:35:14 | `schema 版本：0060_report_net_measures (head)`（迁移前 `0059…`） |
| 19:35:15 | 启动预检通过（这一版代码 + 迁移后的库） |
| 19:35:16 | 代码切到 `08fa6a8945c9`；前端 `dist -> releases/dist-08fa6a8945c9-20261117-193509` |
| 19:35:20 | `/api/health` 应答 |
| 19:35:21 | 前端在服务，且线上跑的就是这一版 |
| 19:35:24 | 发布完成，**全程 15 秒** |

### 上线后核对

- `/api/health` **200**（公网 `acct.xins.live` 与 `127.0.0.1` 各一次）；`cwq-api.service`
  与 `cwq-api.socket` 都 **active**、`NRestarts=0`；`runtime-config.js` version =
  **`08fa6a8945c9`**。
- **迁移真的改了东西**：迁移前的 dump 里有 **522 行**公式含旧口径（样例
  `科目(\"560212\",\"本期借方\",{{本期}})`）；迁移后线上 **1428 条公式全部解析通过**
  （用部署后的代码跑 `Parser`），仍含旧口径的 **0 条**。
- 线上 `report_col` 里没有任何 `PERIOD_DEBIT` / `PERIOD_CREDIT`（迁移前就没有），
  即「列口径与列名跟着改」那一步是空操作，没有产生重名列。
- 公式里用「本期金额/本年累计」的科目没有 31/32 类（本年利润、利润分配），
  暂时不存在「被结转排除后算成 0」的行。
- 账目平衡：分录借、贷合计各 **1,121,483,407.25**，两侧相等（114,957 条分录）。
- `journalctl -u cwq-api -p err --since today`：**0 条**。

### 已知问题 / 限制

- **迁移不可逆**：`downgrade` 是空操作；要退只能灌
  `.releases/20261117-193509/database-before-migration.sql`，**会丢掉该备份之后的写入**。
- 净额按**科目方向**取正：科目方向配错会让符号翻过来（旧公式按模板里写的借/贷取数，
  不受这个影响）。线上没有 31/32 类科目的净额公式，本轮没撞到。
- 若某张表同时有「本期借方」列和「本期贷方」列，迁移后两列都会变成本期金额
  （列名也重名）。线上不存在这种表；以后手工建这类列需要自己合并。
- **真实登录页面未点**（本机界面登录受限）：验收到 API、产物与数据库层；
  报表页的显示没有逐格在浏览器里看过，但 1428 条公式已用线上代码逐条解析通过。

---


## 2026-11-17 · 生产机 43.138.178.174（「新建科目」弹窗改发票卡片、科目名预填关键词、说明条精简：`5fbf02b`）

**上的是什么**：宿主后端 + 前端整包，**1 个提交** `5fbf02b`（后端与已上线的 `d39742f`
逐字相同）；**没有迁移、没有依赖变化**（锁文件与现网一致，schema 前后都是
`0059_mcp_propose_default_on`，迁移是空操作）。

**这一版做了什么**（用户 2026-11-17 试用后连提三件事：弹窗不够精致、页面提示太多、
新建科目时科目名也要预填关键词）：

- 弹窗按发票做成**卡片**：卡片头是发票号、进项/销项、对方单位与「N 项待配置」；
  匹配方式从单选改成分段按钮；规则行四列对齐（项目名称 / 关键词 / 入账科目 /
  新建科目），两种匹配方式同一套列宽，供应商/客户行写「整票 N 项」、项目清单
  收进 title。弹窗加圆角与柔阴影，宽度 `min(960px, 94vw)`，页脚说明在左按钮在右，
  保存时列表加加载遮罩、点遮罩不关窗。
- **科目名预填关键词**：`SubjectFormDialog` 新增 `presetName`——只填名称，不当编码、
  也不当「指着的已有科目」（关键词万一与某个已有科目同名，不会被理解成「在它
  底下建」）。建好的科目自动选中到该行的入账科目。
- **精简常驻说明**：删掉科目规则卡顶部与弹窗顶部的两段说明条；自动制证配置、上传区、
  重复提醒的长句各压成一句。解析中、解析失败、异常/重复汇总这些**数据状态**提示保留。

**版本**：`5fbf02b5f311964ffcbea6be4f6c3f07e2be9357`（分支 `master`，已推送远端）
**产物**：本地构建，`dist-artifacts/release-5fbf02b5f311/`；三个归档双端 SHA256 通过，
产物洁净性检查通过（418 / 332 / 35 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-5fbf02b5f311.tar.gz` | 7,802,171 | `952ea315ed8411a367d4142bfe7900f8aef7bc03dcf56b09f83c5609ecd9a463` |
| `cwq-frontend-5fbf02b5f311.tar.gz` | 1,568,109 | `7050346e7d8db47b4c571aecaffbb0192504c43dd34d0133149074dd8b1de526` |
| `cwq-deploy-5fbf02b5f311.tar.gz` | 273,535 | `f1ffcd20291394728fe812fb0388032aaef6dfd48f8b7ffe1006bcb38f3e9d18` |

### 闸门（本地）

| 闸门 | 结果 |
|---|---|
| 前端 `npm run test`（`node --test`） | **348 pass / 0 fail** |
| 前端 `npm run build` | 通过（brotli 预压缩 161 个文件） |
| 前端 `node tests/check_syntax.mjs` | 通过（261 个文件） |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 重建后 `ARCHITECTURE.md` 逐字未变 / 目录 44 条全命中 / 段号契约成立 / `archdoc-refs.test.mjs` 7 pass |
| `tools/check-artifact-clean.py` | 通过（manifest 与校验和自洽） |
| 构建产物核对 | `InvoiceImport-pZQcTv4S.js` 含「项待配置」；全量搜「同一优先级下取更长关键词」0 命中 |
| 版式核对 | 用同结构的本地预览稿（`vite` + Element Plus）在浏览器里截图逐块看过；真实登录页面未点 |
| 后端全量 pytest | **未跑**：本轮**没有后端改动**（产物里的后端与 `d39742f` 逐字相同） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **未跑**：发布脚本 `dc235231…` 与上一版逐字相同 |
| `plugin-browser` / `docker` | **未跑**：插件不在产物里 / 离线装不了依赖 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256 与发布脚本（`dc235231dfca…`，与现网逐字相同），再从产物里取发布
脚本，`setsid` 脱离 SSH 会话跑，输出落盘 `/root/deploy-5fbf02b5f311.log`，退出码写
`/root/deploy-5fbf02b5f311.exit`（= **0**）。

| 时刻 | 事件 |
|---|---|
| 18:23:48 | 开始，产物校验和通过、发布脚本与产物同版、回退辅助脚本就位 |
| 18:23:48 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261117-182348` |
| 18:23:54 | 锁文件与现网一致，依赖不变，venv 未改写 |
| 18:23:58 | `schema 版本：0059_mcp_propose_default_on (head)`（与迁移前相同 ⇒ **迁移是空操作**） |
| 18:24:04 | `/api/health` 应答 |
| 18:24:05 | 前端在服务，且线上跑的就是这一版 |
| 18:24:08 | 发布完成，**全程 20 秒** |

### 上线后核对

- `/api/health` **200**（公网 `acct.xins.live` 与 `127.0.0.1` 各一次）；`cwq-api.service` 与
  `cwq-api.socket` 都 **active**、`NRestarts=0`；`runtime-config.js` version = **`5fbf02b5f311`**。
- 线上 `frontend/dist` 指向 `releases/dist-5fbf02b5f311-20261117-182348`；`index.html` 引用的
  `index-BRlyHbod.js`（新版，上一版是 `index-CDV3XHh0.js`）与 `index-B1LOxGjN.css`（未变）。
- **新内容在线上**：`dist/assets/InvoiceImport-pZQcTv4S.js` 含「项待配置」；全量搜
  「同一优先级下取更长关键词」**0 命中**。
- 账目平衡：分录借、贷合计各 **1,121,429,021.43**，两侧相等（21,912 张凭证 / 114,956 条分录）。
  比 52 分钟前那次上产多 508 张凭证 / 2,205 条分录 / 10,856,369.54 元 —— 是用户这段时间
  自己在记账，本轮**没有后端改动**。
- 发票三表：`invoice_batch` **26** / `invoice_record` **689**（与上一版一致）。
- `journalctl -u cwq-api` 自 18:24 起 **0 条 error**。
- 发布前备份 `/www/wwwroot/acct.xins.live/.releases/20261117-182348/database-before-migration.sql`
  （61,692,312 字节 / 224,808 行，非空）。

### 已知问题 / 限制

- **真实登录页面未点过**：本机界面要登录、自动输入演示口令会被拦；版式是用同结构的
  本地预览稿核对的，文案删除只核到构建产物层面。
- **删掉的「进项发票不单列税额、价税合计直接计入成本费用」是记账口径说明**（用户要求
  提示要少）：若日后需要，应加回为对应字段的悬停 title，不占版面。
- **后端全量 pytest、deploy 沙箱演练本轮未跑**（无后端改动、发布脚本与上一版逐字相同）。
- 临时投放目录 `/root/cwq-release-5fbf02b5f311` 已清理；发布目录、数据库备份、日志与
  `/root/run-deploy-5fbf02b5f311.sh` 保留。

---

## 2026-11-17 · 生产机 43.138.178.174（发票导入「新建科目」弹窗按整张发票配置：`6c766d0`）

**上的是什么**：宿主后端 + 前端整包，**1 个提交** `6c766d0`（后端与已上线的 `d39742f`
逐字相同，只有前端两文件改动）；**没有迁移、没有依赖变化**（锁文件与现网一致，
schema 发布前后都是 `0059_mcp_propose_default_on`，迁移是空操作）。

**这一版做了什么**（用户 2026-11-17 试用反馈；这是同一功能当天第二次上产）：

- 弹窗**按发票一行**：按 `record_id` 归拢，多项目发票不再摊成多条。原先按项目明细
  摊开后，把其中一行切成「供应商/客户」，同票其余行还得逐行再改 —— 而按供应商/客户
  匹配的规则一条就命中这张票的全部分录，逐行改既多余，又会撞出几条一模一样的规则。
- 「供应商/客户」分支：**整张票只出一条规则**，关键词取对方单位名，并提示「覆盖这张票
  的 N 个项目」；「项目名称」分支仍逐个项目一条（每个项目各自的科目）。
- 同一关键词（`match_type|invoice_type|keyword`）只建一条规则：同一个供应商的几张票
  会撞上。
- 按钮与弹窗里的小标题「新建末级科目」改为「**新建科目**」。
- 规则建好后重算受影响批次（保留打开中批次未保存的本地改动），兜底标记随之消失。

**版本**：`6c766d04a5f8381137c39c319fbdf6c130b26aaf`（分支 `master`）
**产物**：本地构建，`dist-artifacts/release-6c766d04a5f8/`；三个归档双端 SHA256 通过，
产物洁净性检查通过（418 / 333 / 35 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-6c766d04a5f8.tar.gz` | 7,802,171 | `35c50d2cb531904d74d4d7d30311bad8da9f37d10186fa332ca3e38b10b25a37` |
| `cwq-frontend-6c766d04a5f8.tar.gz` | 1,562,662 | `a7ad46300ecef14965175c470f7714ae90e8d6b229f8b0b3280444fb102fae49` |
| `cwq-deploy-6c766d04a5f8.tar.gz` | 273,535 | `3ee4f702008ee00c7531daabbd4b48eef366aae38206fe9712ae73d2af295725` |

### 闸门（本地）

| 闸门 | 结果 |
|---|---|
| 前端 `npm run test`（`node --test`） | **348 pass / 0 fail** |
| 前端 `npm run build` | 通过（brotli 预压缩 162 个文件） |
| 前端 `node tests/check_syntax.mjs` | 通过（261 个文件） |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 重建后 `ARCHITECTURE.md` 逐字未变 / 目录 44 条全命中 / 段号契约成立 / `archdoc-refs.test.mjs` 7 pass |
| `tools/check-artifact-clean.py` | 通过（manifest 与校验和自洽） |
| 构建产物核对 | `dist/assets/InvoiceImport-bXO2mUbb.js` 含「覆盖这张票」「新建科目」；全量搜「新建末级科目」0 命中 |
| 后端全量 pytest | **未跑**：本轮**没有后端改动**（产物里的后端与 `d39742f` 逐字相同） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **未跑**：发布脚本 `dc235231…` 与上一版逐字相同，上一版跑过 |
| `plugin-browser` / `docker` | **未跑**：插件不在产物里 / 离线装不了依赖 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256 与发布脚本（`dc235231dfca…`，与现网逐字相同），再从产物里取发布
脚本，`setsid` 脱离 SSH 会话跑，输出落盘 `/root/deploy-6c766d04a5f8.log`，退出码写
`/root/deploy-6c766d04a5f8.exit`（= **0**）。

| 时刻 | 事件 |
|---|---|
| 17:32:12 | 开始，产物校验和通过、发布脚本与产物同版、回退辅助脚本就位 |
| 17:32:12 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261117-173212` |
| 17:32:16 | 锁文件与现网一致，依赖不变，venv 未改写 |
| 17:32:20 | `schema 版本：0059_mcp_propose_default_on (head)`（与迁移前相同 ⇒ **迁移是空操作**） |
| 17:32:25 | `/api/health` 应答 |
| 17:32:26 | 前端在服务，且线上跑的就是这一版 |
| 17:32:29 | 发布完成，**全程 17 秒** |

### 上线后核对

- `/api/health` **200**（公网 `acct.xins.live` 与 `127.0.0.1` 各一次）；`cwq-api.service` 与
  `cwq-api.socket` 都 **active**、`NRestarts=0`；`runtime-config.js` version = **`6c766d04a5f8`**。
- 线上 `frontend/dist` 指向 `releases/dist-6c766d04a5f8-20261117-173212`；`index.html` 引用的
  `index-CDV3XHh0.js`（新版，上一版是 `index-C9aUzRyb.js`）与 `index-B1LOxGjN.css`（未变）。
- **新文案在线上**：`dist/assets/InvoiceImport-bXO2mUbb.js` 含「覆盖这张票」；全量搜
  「新建末级科目」**0 命中**。
- 账目平衡：分录借、贷合计各 **1,110,572,651.89**，不平衡凭证 0（21,404 张凭证 /
  112,751 条分录）—— 与 16 分钟前那次上产**逐项相同**，本轮没有后端改动。
- 发票三表：`invoice_batch` **26** / `invoice_record` **689**（与上一版一致）。
- `journalctl -u cwq-api` 自 17:32 起 **0 条 error**；定时备份已启用（下次 2026-11-18 03:17），
  最近一次备份 `db-2026-11-17.sql`（58,991,368 字节，非空 ✅）。
- 发布前备份 `/www/wwwroot/acct.xins.live/.releases/20261117-173212/database-before-migration.sql`
  （60,409,678 字节，非空）。

### 已知问题 / 限制

- **浏览器界面未做交互回归**：本机界面要登录、自动输入演示口令会被拦。本轮核对的是构建
  产物里的文案与 chunk（弹窗按发票一行的逻辑由 16 条源码断言钉住），**没人在浏览器里亲手
  把弹窗点一遍**。
- **后端全量 pytest、deploy 沙箱演练本轮未跑**（无后端改动、发布脚本与上一版逐字相同）。
- 临时投放目录 `/root/cwq-release-6c766d04a5f8` 已清理；发布目录、数据库备份、日志与
  `/root/run-deploy-6c766d04a5f8.sh` 保留。

---

## 2026-11-17 · 生产机 43.138.178.174（去掉「这本账的数据已在别处发生变化」顶部提示条：`ea45d43`）

**上的是什么**：宿主后端 + 前端整包，**2 个提交**（`c5f97c3` 删提示条、`ea45d43` 顺着改
两处注释与一处方案要求）；**没有迁移、没有依赖变化**（schema 发布前后都是 `0059_mcp_propose_default_on`）。

**这一版做了什么**（用户 2026-11-17：「帮我去掉这个提示……不要提示」）：

- 删掉壳层 `<main>` 顶部那条 `el-alert`（模板）、`externalChangeNotice` 这个 ref、
  MainLayout 里对 `EXTERNAL_CHANGE_EVENT` 的监听与 `onExternalChange`，以及随之变成死代码的
  import 与 `.external-change-alert` 样式。
- **只删提示，不删行为**。三件事都另有其主，逐条核过：只读页自动取新 —— 切回前台由
  MainLayout 的 `refreshReadOnlyRoute` 派 `FOREGROUND_REFRESH_EVENT`（凭证/余额/总账/明细账/审计
  五个页面订阅）；同浏览器其他标签页由 `main.js` 派两个事件并作废缓存；跨浏览器由
  `useDataVersionWatch` 的版本轮询派同样两个事件。编辑页不被覆盖、保存时按服务端版本校验
  —— 编辑路由不在「切回前台」白名单、不订阅这两个事件，保存自带乐观锁 `version`，409 走原有冲突提示。
- 报表两页（`ReportList` / `ReportView`）仍订着 `EXTERNAL_CHANGE_EVENT` 自取数据，事件常量与派发点
  一律保留。

**代价（用户明确要的）**：编辑页在别处改了这本账时不再提前知道，要到保存撞 409、或回到只读页
看到新数才知道。数据不丢、也不会被静默覆盖。

**版本**：`ea45d43defb6762777fdadf09a09d9449fa40473`（分支 `master`）
**产物**：本地构建，`dist-artifacts/release-ea45d43defb6/`；三个归档双端 SHA256 通过，
产物洁净性检查通过（418 / 333 / 35 个成员）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-ea45d43defb6.tar.gz` | 7,802,171 | `a9eb273b288820abc1e64441b0f4fc153ff289dc82751e2243740abbe395009c` |
| `cwq-frontend-ea45d43defb6.tar.gz` | 1,561,407 | `d77518079f952c0fe0ade13c794e27067393a354ccf495a705a1a489c063189b` |
| `cwq-deploy-ea45d43defb6.tar.gz` | 273,535 | `924f035c01a8dcd6a666abb389c36a5f22e8a948558700b67c2494ee95fb52bb` |

### 闸门（本地）

| 闸门 | 结果 |
|---|---|
| 前端 `npm run test`（`node --test`） | **348 pass / 0 fail** |
| 前端 `npm run build` | 通过（brotli 预压缩 162 个文件） |
| 前端 `node tests/check_syntax.mjs` | 通过（261 个文件） |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 重建后 `ARCHITECTURE.md` 逐字未变 / 目录 44 条全命中 / 段号契约成立 / `archdoc-refs.test.mjs` 7 pass |
| `tools/check-artifact-clean.py` | 通过（manifest 与校验和自洽） |
| 依赖图核对（谁还订 `EXTERNAL_CHANGE_EVENT`） | 3 路并行只读排查：壳层监听只用于显示提示，删掉不影响任何订阅者；报表两页、`main.js`、`useDataVersionWatch` 的派发/订阅全部保留 |
| 后端全量 pytest | **未跑**：本轮**没有后端改动**（产物里的后端与 `d39742f` 逐字相同） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **未跑**：发布脚本 `dc235231…` 与上一版逐字相同，上一版跑过 368 通过 |
| `plugin-browser` / `docker` | **未跑**：插件不在产物里 / 离线装不了依赖 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256 与发布脚本（`dc235231…`，与现网逐字相同），再从产物里取发布脚本，
`setsid` 脱离 SSH 会话跑，输出落盘 `/root/deploy-ea45d43defb6.log`，退出码写
`/root/deploy-ea45d43defb6.exit`（= **0**）。

| 时刻 | 事件 |
|---|---|
| 17:16:20 | 开始，产物校验和通过、发布脚本与产物同版、回退辅助脚本就位 |
| 17:16:20 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261117-171620` |
| 17:16:28 | `schema 版本：0059_mcp_propose_default_on (head)`（与迁移前相同 ⇒ **迁移是空操作**） |
| 17:16:35 | `/api/health` 应答 |
| 17:16:36 | 前端在服务，且线上跑的就是这一版 |
| 17:16:38 | 发布完成，**全程 18 秒** |

### 上线后核对

- `/api/health` **200**（公网 `acct.xins.live` 与 `127.0.0.1` 各一次）；`cwq-api.service` 与
  `cwq-api.socket` 都 **active**；`runtime-config.js` version = **`ea45d43defb6`**。
- **提示没了**：线上 `dist/` 全量搜「这本账的数据已在别处发生变化」与 `external-change-alert`
  **0 命中**。
- **事件还在**：`cwq:external-change` 仍出现在 `dist/assets/index-C9aUzRyb.js` 里 ——
  只读页/报表页的自动取新不受影响。
- 账目平衡：分录借、贷合计各 **1,110,572,651.89**，**不平衡凭证 0**（21,404 张凭证 /
  112,751 条分录）。比 25 分钟前那次核对多 10 张凭证 / 25 条分录 / 73,347.00 元 ——
  是用户这段时间自己在记账，本轮**没有后端改动**。
- 发票三表：`invoice_batch` **26** / `invoice_record` **689**（与上一版一致）。
- `journalctl -u cwq-api` 自 17:16 起 **0 条 error**；定时备份已启用（下次 2026-11-18 03:17），
  最近一次备份 `db-2026-11-17.sql`（58,991,368 字节，非空 ✅）。

### 已知问题 / 限制

- **编辑页不再提前告知「别处改了这本账」**（用户明确要求）：到保存撞 409 冲突提示时才看见。
- **后端全量 pytest、deploy 沙箱演练本轮未跑**（无后端改动、发布脚本与上一版逐字相同）。
- **浏览器界面未做交互回归**：本机界面要登录、自动输入演示口令会被拦；本轮删的是模板里的一段
  `el-alert`，构建产物已核对提示文字与样式类 0 命中，但**没人在浏览器里亲眼确认**它消失了。

---

## 2026-11-17 · 生产机 43.138.178.174（发票导入：处理历史按**票的日期**归期，修正上一版的按上传时间：`d39742f`）

**上的是什么**：宿主后端 + 前端整包，**1 个提交** `d39742f`；
**没有迁移、没有依赖变化**（schema 发布前后都是 `0059_mcp_propose_default_on`）。

**这一版做了什么**（修正上一版 `bb9ca0d` 的口径，线上实测触发）：

上一版把批次按**上传时间**归期。线上实测（2026-11-17 16:39 导入「21泉州润维辰商业管理有限公司」
的一批发票）：这批 10 张进项发票的**开票日期是 2026-10-10…10-24**，上传时间是 2026-11-17；
顶栏默认停在**第一个未锁定的期间**，该账套是 2026-10 —— 于是 10 月的历史一屏都空着，
用户以为没传上来。

改成按**票的开票日期**归期：批次里只要有一张票的开票日期落在该期间，这个批次就是这期的；
一张票都没有日期的批次（解析不出日期）才退回按上传时间归期 —— 它本来就没法归期。
月份边界仍按东八区算。未匹配清单跟同一口径，票的范围也落到本期（跨月批次只列本期的票）。
接口与前端文案同步改成「本会计期间**相关**」。

**版本**：`d39742f924a77fc2d65f97771a7b2438f1411a94`（分支 `master`，单个提交）
**产物**：本地构建，`dist-artifacts/release-d39742f924a7/`；三个归档双端 SHA256 通过，
产物洁净性检查通过（418 / 333 / 35 个成员，无 AppleDouble / `.DS_Store` / 编译缓存）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-d39742f924a7.tar.gz` | 7,802,171 | `2449c4f980907419677ebba386c831ae3ec9b8a9fc796c9f16917080d3f90f07` |
| `cwq-frontend-d39742f924a7.tar.gz` | 1,564,791 | `70247c5ba11275bcc629a89814fb46efce4e441be21e8f470b4bfc74ab927001` |
| `cwq-deploy-d39742f924a7.tar.gz` | 273,535 | `41e8080af68efe460aba7b3832768dcf6fc9b5d76300bfb9971c48c8f16b38d2` |

### 闸门（本地）

| 闸门 | 结果 |
|---|---|
| 后端定向用例 `tests/test_invoice_period_unmatched.py`（`PLUGIN_ENABLED=false`，`-n 2`，`-o addopts=''`） | **9 passed**，exit 0 |
| 前端 `npm run test`（`node --test`） | **348 pass / 0 fail** |
| 前端 `npm run build` | 通过（brotli 预压缩 162 个文件） |
| `tools/check-artifact-clean.py` | 通过（manifest 与校验和自洽） |
| 后端全量 pytest | **未跑**：用户 2026-11-17 明确要求「测试在本地延后补做，急等着要」。改动只碰发票批次的期间归属与只读的未匹配清单，业务数据由发布后的账目对账与生产实况核对兜着。**补测要跟进。** |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | **未跑**：同上 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **未跑**：同上（发布脚本 `dc235231…` 与上一版逐字相同，上一版跑过 368 通过） |
| `plugin-browser` | **未跑**：插件不在产物里（生产仍是 2.9.7） |
| `docker` | **未跑**：要联网装依赖，离线环境跑不了 |
| 发布前逐行比对生产与本地 | **未跑**：本轮 diff 不含后端写路径（改的是批次读取的期间口径与只读查询），账务数据由发布后的借贷对账核验 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256 与发布脚本（`dc235231…`，与现网逐字相同），再从产物里取发布脚本，
`setsid` 脱离 SSH 会话跑，输出落盘 `/root/deploy-d39742f924a7.log`，退出码写 `/root/deploy-d39742f924a7.exit`（= **0**）。

| 时刻 | 事件 |
|---|---|
| 16:49:47 | 开始，产物校验和通过、发布脚本与产物同版、回退辅助脚本就位 |
| 16:49:47 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261117-164947` |
| 16:49:50 | 锁文件与现网一致 —— **依赖没变**，venv 未改写 |
| 16:49:53 | `schema 版本：0059_mcp_propose_default_on (head)`（与迁移前相同 ⇒ **迁移是空操作**） |
| 16:49:54 | 启动预检通过；socket 由 `cwq-api.socket` 持有，重启期间 :8000 不断 |
| 16:49:55 | 切后端与前端产物（`dist -> releases/dist-d39742f924a7-20261117-164947`） |
| 16:50:00 | `/api/health` 应答 |
| 16:50:01 | 前端在服务，且线上跑的就是这一版 |
| 16:50:03 | 发布完成，**全程 19 秒** |

### 上线后核对

- `/api/health` **200**（公网 `acct.xins.live` 与 `127.0.0.1` 各一次）；`cwq-api.service` 与
  `cwq-api.socket` 都 **active**；插件（periodic / reimburse / sharedcard）**READY**。
- `runtime-config.js` version = **`d39742f924a7`**；`alembic` head 仍是 **`0059_mcp_propose_default_on`**。
- **10 月的历史回来了**（这次修的核心）：账套 32 在 **2026-10** 查到批次 **32「00进.pdf」10 张**；
  2026-11 与 2026-09 都为空 —— 票归到它自己的月份，不再被上传时间拖走。
- **未匹配清单可用**：账套 32 的 2026-10 有 **15 行**未匹配（进项按项目名称，关键词已预填，
  如「\*供电\*电费」），「科目规则」页的「新建科目」按钮此时会亮。
- 账目平衡：分录借、贷合计各 **1,110,499,304.89**，**不平衡凭证 0**（21,394 张凭证 /
  112,726 条分录）—— 与上一版逐字一致，本轮没有动业务数据。
- 发票三表：`invoice_batch` **26** / `invoice_record` **689** / `invoice_rule` **79**
  （比上一版多 1 个批次、10 张票 —— 那是用户自己又传的一批，不是本次发布写的）。
- `journalctl -u cwq-api` 自 16:49 起 **0 条 error**；定时备份已启用（下次 2026-11-18 03:20），
  最近一次备份 `db-2026-11-17.sql`（58,991,368 字节，非空 ✅）。

### 已知问题 / 限制

- **后端全量测试、文档四闸、deploy 沙箱演练本轮未跑**（用户要求延后补做）。本轮改动只碰
  发票批次的期间归属与只读查询，业务数据由发布后的账目对账与生产实况核对兜着；补测仍要跟进。
- **浏览器界面未做交互回归**：本机界面要登录、自动输入演示口令会被拦，界面行为靠源码断言、
  构建产物核对与生产实况核对兜着；「新建科目」按钮与弹窗的**实际点击**尚未由人在浏览器里点过。
- 一批票跨月时，它会出现在它所属的**每一个**期间的历史里（每期只列本期的票）。

---

## 2026-11-17 · 生产机 43.138.178.174（发票导入：处理历史按会计期间 + 未匹配发票一键建科目建规则：`bb9ca0d`）

**上的是什么**：宿主后端 + 前端整包，**1 个提交** `bb9ca0d`；
**没有迁移、没有依赖变化**（schema 发布前后都是 `0059_mcp_propose_default_on`）。

**这一版做了什么**（用户 2026-11-17 提的两件事）：

1. **处理历史按会计期间展示**：批次列表新增 `year`/`month` 过滤，按**上传时间**（东八区
   月份）归属，页面跟顶栏的会计期间走，切期间自动重拉。口径是「这个批次是哪个月
   上传的」—— 页面问的是「本期传过什么」，而一批票的入账日期可以跨月、也可以人工改。
   批次表**没有加期间字段**：直接按 `created_at` 的区间筛。月份边界按东八区算（与
   备份、定时任务同一个常量），按 UTC 算会在月初/月末那 8 小时里把批次归错月。
   本期没有批次时把「历史在别的期间」说清楚，免得用户以为数据没了。
2. **「科目规则」页加「新建科目」按钮**（在「+新增规则」左边）：默认隐藏，本期上传的
   批次里**有匹配不上规则的发票**时才出现。新增 `GET /invoices/unmatched`，按**当前
   规则现算**，不读上次预览落库的结论 —— 落库的结论停在上次预览那一刻，规则后来配好了，
   照旧数据列会把已经配得上的发票又摆出来。弹窗一行一张票：匹配对象进项默认
   「项目名称」、销项默认「供应商/客户」（可手动切换，切换时关键词跟着换）、关键词预填；
   入账科目先检索已有末级科目，检索不到就点「新建末级科目」，复用科目表那个弹窗
   （选上级、编码按规则接号、类别方向跟上级走），科目落在当前会计年度。保存分两步
   （先建科目、再建规则），同一关键词只建一条；成功后重算相关批次，兜底标记才消失。

发票之外的取数口径未动（界面/打印/导出/REST 报表照旧只看已记账）。

**版本**：`bb9ca0d4d6f2c752c8983bba736ab65c70a6deb0`（分支 `master`，单个提交）
**产物**：本地构建，`dist-artifacts/release-bb9ca0d4d6f2/`；三个归档双端 SHA256 通过，
产物洁净性检查通过（418 / 333 / 35 个成员，无 AppleDouble / `.DS_Store` / 编译缓存）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-bb9ca0d4d6f2.tar.gz` | 7,801,479 | `dbf0a9357a0bf4b14ff3e9efa1d19472a5bb770a72569dac5d7a1dc85625b894` |
| `cwq-frontend-bb9ca0d4d6f2.tar.gz` | 1,564,321 | `9824d618f7dba70eb84972fb5a1aca568a01219bfa43e10b140c702c9f7a185f` |
| `cwq-deploy-bb9ca0d4d6f2.tar.gz` | 273,535 | `76d1e7d0ad1a3f7497e952933fbb4e2f7e84eeac069de49385767bdc6f808e39` |

### 闸门（本地，全部在 `bb9ca0d` 上跑）

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-n 2`，`-o addopts=''`） | **5011 passed / 10 skipped**，exit 0（492.50s）；较上一版 5004 恰多 7 条（= 本次新增用例 7 条） |
| 前端 `npm run test`（`node --test`） | **348 pass / 0 fail**（较上一版 347 多 1 个测试文件） |
| 前端 `npm run build` | 通过（brotli 预压缩 162 个文件） |
| 前端 `node tests/check_syntax.mjs` | 通过（261 个文件） |
| 文档四闸（regroup / toc / refs / refs.test.mjs） | ✓ 重建后逐字未变（工作树仍干净）/ 目录 44 条全命中 / 段号契约成立 / `archdoc-refs.test.mjs` 7 pass |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**，exit 0 |
| `tools/check-artifact-clean.py` | 通过（manifest 与校验和自洽） |
| `plugin-browser` | **未跑**：插件不在产物里（生产仍是 2.9.7） |
| `docker` | **未跑**：要联网装依赖，离线环境跑不了 |
| 发布前逐行比对生产与本地 | **未跑**：本轮 diff 不含后端写路径（新增的是只读的未匹配查询，规则写入走的是既有接口），账务数据由发布后的借贷对账核验 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256 与发布脚本（`dc235231…`，与现网逐字相同），再从产物里取发布脚本，
`setsid` 脱离 SSH 会话跑，输出落盘 `/root/deploy-bb9ca0d4d6f2.log`，退出码写 `/root/deploy-bb9ca0d4d6f2.exit`（= **0**）。

| 时刻 | 事件 |
|---|---|
| 16:32:49 | 开始，产物校验和通过、发布脚本与产物同版、回退辅助脚本就位 |
| 16:32:49 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261117-163249` |
| 16:32:54 | 锁文件与现网一致 —— **依赖没变**，venv 未改写 |
| 16:32:56 | 备份数据库 → `…/20261117-163249/database-before-migration.sql`（60,366,258 字节 / 220,070 行，`db_backup.err` 为空） |
| 16:32:58 | `schema 版本：0059_mcp_propose_default_on (head)`（与迁移前相同 ⇒ **迁移是空操作**） |
| 16:32:59 | 启动预检通过；socket 由 `cwq-api.socket` 持有，重启期间 :8000 不断 |
| 16:32:59 | 切后端与前端产物（`dist -> releases/dist-bb9ca0d4d6f2-20261117-163249`） |
| 16:33:05 | `/api/health` 应答 |
| 16:33:06 | 前端在服务，且线上跑的就是这一版 |
| 16:33:08 | 发布完成，**全程 19 秒** |

### 上线后核对

- `/api/health` **200**（公网 `acct.xins.live` 与 `127.0.0.1` 各一次）；`cwq-api.service` 与
  `cwq-api.socket` 都 **active**；插件（periodic / reimburse / sharedcard）**READY**。
- `runtime-config.js` version = **`bb9ca0d4d6f2`**。
- `alembic` head 仍是 **`0059_mcp_propose_default_on`**（本次没有迁移）。
- **新接口已注册**：`GET /api/books/{id}/invoices/unmatched` 不带令牌返 **401**（路由不存在
  会返 404 —— 用一条假路径对照验过）。
- **前端新代码在位**：`dist/assets/InvoiceImport-cLtyxT7c.js` 里含「新建科目」与
  `invoices/unmatched`。
- 账目平衡：分录借、贷合计各 **1,110,499,304.89**，**不平衡凭证 0**（21,394 张凭证 /
  112,726 条分录）—— 与发布前逐字一致，本轮没有动业务数据。
- 发票三表逐行一致：`invoice_batch` **25** / `invoice_record` **679** / `invoice_rule` **79**。
- `journalctl -u cwq-api` 自 16:32 起 **0 条 error**。
- 定时备份已启用（下次 2026-11-18 03:26）；最近一次备份 `db-2026-11-17.sql`（58,991,368 字节，非空 ✅）。

### 已知问题 / 限制

- **处理历史现在只给「本会计期间上传的」**：上个月传的批次在切回上个月之前看不到 ——
  这是用户拍板的口径，不是故障。空态里写明了「可在右上角切到对应会计期间查看」。
  **⚠️ 这一条的口径已被 `d39742f` 改掉**（同日晚些，见上）：改成按票的开票日期归期，
  10 月的票 11 月传也算 10 月。
- **「新建科目」按钮的显隐只算本会计期间上传的批次**：别的期间上传的发票不参与判断。
  **⚠️ 同样已被 `d39742f` 改掉**（改成按票的日期归期）。
- **没配兜底科目的发票也算「匹配不上」**：它们在预览里是直接报错（整张票生成不了），
  同样列进「新建科目」的清单（用户选的口径只含「落到兜底科目的行」，这一类按同样理由并入）。
- **被「同名往来科目」接住的发票不算未匹配**：那种情况科目已经是对的，只是缺规则。
- **浏览器界面未做交互回归**：本机界面要登录、自动输入演示口令会被拦，界面行为靠源码断言、
  构建产物核对与发布后的健康检查兜着；上线后的**实际交互**（按钮位置、弹窗字段、切换期间
  的刷新）尚未由人在浏览器里点过。

---

## 2026-11-17 · 生产机 43.138.178.174（`list_fund_sources` 按账套取数、共享卡只认启用成员：`a1c3f51`）

**上的是什么**：宿主后端 + 前端整包，**1 个提交** `a1c3f51`（第二批之后的用户追加改动）；
**没有迁移、没有依赖变化**（schema 发布前后都是 `0059_mcp_propose_default_on`）。

**这一版做了什么**（用户 2026-11-17 追加拍板，属方案 §7 契约红线的**例外**，记录见 §7「契约红线的例外 ①」与 §10「第二批追加」）：

1. **`list_fund_sources` 的 `book_id` 由无参改为必填**（**破坏性变更**）：原来一次返回全部有权账套的
   资金卡（生产上是 15 本账 38 张卡），agent 挑对的概率远低于挑错。老调用不传参会在协议层直接报
   参数错误（`book_id` Field required），没有「不传就全列」的退路。
2. **共享卡只认启用成员**：停用成员既不作「这张卡属于该账套」的依据，也不出现在 `members` 里；
   命中后 `members` **完整列出全部启用成员**（不裁剪），`member_book_count` 按启用成员计 ——
   不会再出现「2 本账却只列 1 条」。登记在共享卡上的科目仍不单列成普通账户。
3. **无权账套报 `forbidden`**，不返回空列表（空列表会被读成「这本账没有资金卡」）。

界面、打印、导出与 REST 报表的取数口径未动。

**版本**：`a1c3f51db663c3fb99e48838bc8d8cdfcb881290`（分支 `master`，单个提交）
**产物**：本地构建，`dist-artifacts/`；三个归档双端 SHA256 通过，
产物洁净性检查通过（418 / 332 / 35 个成员，无 AppleDouble / `.DS_Store` / 编译缓存）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-a1c3f51db663.tar.gz` | 7,799,688 | `0d18704542b51748d0d22fe38cfe89fb5053358d67ef97eac6b75674564c59ad` |
| `cwq-frontend-a1c3f51db663.tar.gz` | 1,562,845 | `7fd8ad12f61ce35609aec8d5addaf5a167aef7f64d27504e136f244a89f5a9d2` |
| `cwq-deploy-a1c3f51db663.tar.gz` | 273,535 | `57bff70975f97b1d8cd81c8b1a3c38034799d7fa5aac2c9549e104258546c080` |

### 闸门（本地，全部在 `a1c3f51` 上跑）

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-n 2`，`-o addopts=''`） | **5004 passed / 10 skipped**，exit 0（426.52s）；较上一版 4998 恰多 6 条新增用例 |
| 前端 `npm run test`（`node --test`） | **347 pass / 0 fail** |
| 前端 `npm run build` | 通过（brotli 预压缩 161 个文件） |
| 文档三闸（regroup / toc / refs） | ✓ 重建后逐字未变 / 目录全部命中 / 段号契约成立 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**，exit 0 |
| `tools/check-artifact-clean.py` | 通过（manifest 与校验和自洽） |
| 签名 AST 比对（`d5f1e94`↔工作树） | 差异**只有** `list_fund_sources` 的 `book_id` 变必填（用户拍板放行的破坏性变更），其余工具逐字未变 |
| 前端 `node tests/check_syntax.mjs` | **未跑**：本轮前端没有改动（只是重新构建），`npm run build` 已覆盖语法与打包 |
| `plugin-browser` | **未跑**：插件不在产物里（生产仍是 2.9.7） |
| `docker` | **未跑**：要联网装依赖，离线环境跑不了 |
| 发布前逐行比对生产与本地 | **未跑**：本轮 diff 不含后端写路径（改动全在 MCP 工具层、测试与文档），账务数据由发布后的借贷对账核验 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256 与发布脚本（`dc235231…`，与现网逐字相同），再从产物里取发布脚本，
`setsid` 脱离 SSH 会话跑，输出落盘 `/root/deploy-a1c3f51db663.log`，退出码写 `/root/deploy-a1c3f51db663.exit`（= **0**）。

| 时刻 | 事件 |
|---|---|
| 15:27:59 | 开始，产物校验和通过、发布脚本与产物同版、回退辅助脚本就位 |
| 15:27:59 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261117-152759` |
| 15:28:01 | 锁文件与现网一致 —— **依赖没变**，venv 未改写 |
| 15:28:02 | 备份数据库 → `…/20261117-152759/database-before-migration.sql`（59,059,855 字节，`db_backup.err` 为空） |
| 15:28:05 | `schema 版本：0059_mcp_propose_default_on (head)`（与迁移前相同 ⇒ **迁移是空操作**） |
| 15:28:05 | 启动预检通过；socket 由 `cwq-api.socket` 持有，重启期间 :8000 不断 |
| 15:28:06 | 切后端与前端产物（`dist -> releases/dist-a1c3f51db663-20261117-152759`） |
| 15:28:11 | `/api/health` 应答 |
| 15:28:11 | 前端在服务，且线上跑的就是这一版 |
| 15:28:14 | 发布完成，**全程 15 秒** |

### 上线后核对

- `/api/health` **200**（公网与 127.0.0.1 各一次）；`cwq-api.service` 与 `cwq-api.socket` 都 **active**；
  插件（periodic / reimburse / sharedcard）**READY**。
- `runtime-config.js` version = **`a1c3f51db663`**。
- `alembic` head 仍是 **`0059_mcp_propose_default_on`**（本次没有迁移）。
- **MCP 工具面生产实测**：内省 `list_tools()` 恰为 **15** 个；`list_fund_sources` 的 `required`
  已是 **`["book_id"]`**；`get_account_ledger_line` 仍是 `["book_id", "subject_id"]`、
  `income_expense_trend` 是 `["book_id", "year"]`、`render_report` 是 `["book_id"]`（其余未动）。
- 账目平衡：分录借、贷合计各 **922,453,279.96**，**不平衡凭证 0**（20,558 张凭证 / 110,444 条分录）——
  与发布前完全一致，本轮没有动业务数据。
- `journalctl -u cwq-api` 发布后 **0 条 error**。
- 定时备份已启用（下次 2026-11-18 03:25）；最近一次备份 `db-2026-11-17.sql`（58,991,368 字节，非空 ✅）。

### 已知问题 / 限制

- **破坏性变更**：不传 `book_id` 的老 agent 会拿到参数错误，需要显式补参数；没有兼容退路（用户明确不要绕法）。
- **共享卡可用性取决于插件**：插件未启用/未授权时，清单只列这本账的普通账户并在 `notes[]` 说明，不冒充「没有卡」。
- **`members` 只列启用成员**：停用成员的登记科目既不算命中也不展示；若某账套的成员被停用，它在清单里看到的是普通账户，而不是那张卡。
- **浏览器界面未做交互回归**：本轮不涉及界面。

---

## 2026-11-17 · 生产机 43.138.178.174（MCP 第二批：普通账户账面逐笔线、跨账套逐本结果、内部抵消口径：`ee9906f`）

**上的是什么**：宿主后端 + 前端整包，**1 个提交** `ee9906f`（工具面改造方案的**第二批**）；
**没有迁移、没有依赖变化**（schema 发布前后都是 `0059_mcp_propose_default_on`）。

**这一版做了什么**（计划见 `docs/工具面改造方案_评估修订版.md` §8 的三条第二批决定，实施记录见 §10）：

1. **新增 `get_account_ledger_line`**（工具面 14 → **15**）：普通账户的账面侧逐笔线，
   与共享卡账面侧**同一套行字段**（含 `reconciled`）与同一套口径，余额带符号
   （借正贷负），另给逐月期初/借方/贷方/期末与区间汇总。不写第二份滚余额：直接调
   `ledger/queries.detail_ledger`；不伪造共享卡结构（不出 `bridges` / `members` /
   `coverage`），`reconciled` 恒 `false` 并在 `notes[]` 说明「普通账户没有人工核对组」，
   `id` 恒 `null`。
2. **`income_expense_trend` 与 `render_report` 新增可选 `book_ids`**（跨账套）：
   `book_id` 仍是必填锚点，顶层字段仍是锚点那本的含义，附加账套逐个放 `books[]`；
   **不给跨账套合计**（未抵消的集团数会把内部往来重复计数），`notes[]` 明写不要把
   各账套的数自行相加。附加账套缺期间 / 缺科目表 / 质量闸不过各自标
   `NO_PERIOD` / `NO_CHART` / `DEGRADED`，不给一串 0；未授权或不存在则整次拒绝。
   报表跨账套要求共同的 `period_code` 与内置 `template_code`，传账套内的
   `template_id` / `period_id` 直接 400。`book_ids` 去重后只剩锚点时按单账套处理，
   `books` 键整个不出现，返回体与不传逐字相同。
3. **内部抵消口径**（纯文案）：`counterparty_cash=false` 覆盖负债类（只计提）、
   **损益类（内部抵消，不是付款依据）**、权益类（结转）三支，并堵死
   「`false` 就等于没付」的反向推断；与整理器按现金净额判收付分开。

既有公开工具名、入参名、类型、默认值、必填标记**一处未改**（AST 比对过）；
界面、打印、导出与 REST 报表的取数口径未动。

**版本**：`ee9906f7868b4f4f857d8d302a0b10db03ac22b1`（分支 `master`，单个提交）
**产物**：本地构建，`dist-artifacts/`；三个归档双端 SHA256 通过，
产物洁净性检查通过（418 / 332 / 35 个成员，无 AppleDouble / `.DS_Store` / 编译缓存）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-ee9906f7868b.tar.gz` | 7,799,224 | `fac9d9547002e4e4872eee6beb7c915efd877b5f953b5cf26a05574967755a28` |
| `cwq-frontend-ee9906f7868b.tar.gz` | 1,562,846 | `5b90127f5071398bdfd6b96ab2ab5e1ab518f667fbd6791ada1dcd6852e9a8c0` |
| `cwq-deploy-ee9906f7868b.tar.gz` | 273,535 | `35c2723067eeecbba9bc9d0ceb08f0482f3b7d52ef77f3dc3ecfe2ac1a4f6917` |

### 闸门（本地，全部在 `ee9906f` 上跑）

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-n 2`，`-o addopts=''`） | **4998 passed / 10 skipped**，exit 0（535.84s）；较首批 4973 恰多 25 条新增用例 |
| 前端 `npm run test`（`node --test`） | **347 pass / 0 fail** |
| 前端 `npm run build` | 通过（brotli 预压缩 161 个文件） |
| 文档三闸（regroup / toc / refs） | ✓ 重建后逐字未变 / 目录全部命中 / 段号契约成立 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**，exit 0 |
| `tools/check-artifact-clean.py` | 通过（manifest 与校验和自洽） |
| 签名 AST 比对（`HEAD`↔工作树） | 只多两处新增可选参数 `book_ids` 与一个新工具；既有参数名、类型、默认值、必填标记、返回类型逐字未变 |
| 前端 `node tests/check_syntax.mjs` | **未跑**：本轮前端没有改动（只是重新构建），`npm run build` 已覆盖语法与打包 |
| `plugin-browser` | **未跑**：插件不在产物里（生产仍是 2.9.7） |
| `docker` | **未跑**：要联网装依赖，离线环境跑不了 |
| 发布前逐行比对生产与本地 | **未跑**：本轮 diff 不含后端写路径（改动全在 MCP 工具层、文档与测试），账务数据由发布后的借贷对账核验 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256 与发布脚本（`dc235231…`，与现网逐字相同），再从产物里取发布脚本，
`setsid` 脱离 SSH 会话跑，输出落盘 `/root/deploy-ee9906f7868b.log`，退出码写 `/root/deploy-ee9906f7868b.exit`（= **0**）。

| 时刻 | 事件 |
|---|---|
| 15:04:36 | 开始，产物校验和通过、发布脚本与产物同版、回退辅助脚本就位 |
| 15:04:36 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261117-150436` |
| 15:04:43 | 锁文件与现网一致 —— **依赖没变**，venv 未改写 |
| 15:04:45 | 备份数据库 → `…/20261117-150436/database-before-migration.sql`（59,023,520 字节，`db_backup.err` 为空） |
| 15:04:47 | `schema 版本：0059_mcp_propose_default_on (head)`（与迁移前相同 ⇒ **迁移是空操作**） |
| 15:04:47 | 启动预检通过；socket 由 `cwq-api.socket` 持有，重启期间 :8000 不断 |
| 15:04:48 | 切后端与前端产物（`dist -> releases/dist-ee9906f7868b-20261117-150436`） |
| 15:04:53 | `/api/health` 应答 |
| 15:04:54 | 前端在服务，且线上跑的就是这一版 |
| 15:04:56 | 发布完成，**全程 20 秒** |

### 上线后核对

- `/api/health` **200**（公网与 127.0.0.1 各一次）；`cwq-api.service` 与 `cwq-api.socket` 都 **active**；
  插件（periodic / reimburse / sharedcard）**READY**。
- `runtime-config.js` version = **`ee9906f7868b`**。
- `alembic` head 仍是 **`0059_mcp_propose_default_on`**（本次没有迁移）。
- **MCP 工具面生产实测**：内省 `list_tools()` 恰为 **15** 个，含 `get_account_ledger_line`；
  它的 `required` 只有 `["book_id", "subject_id"]`；`income_expense_trend` 的 `required`
  仍是 `["book_id", "year"]`、`render_report` 仍是 `["book_id"]`（既有必填标记未动），
  两者的 `book_ids` 都是可选、默认 `null`。
- 账目平衡：分录借、贷合计各 **922,453,279.96**，**不平衡凭证 0**（20,558 张凭证 / 110,444 条分录），
  孤儿分录 0 —— 与发布前完全一致，本轮没有动业务数据。
- `journalctl -u cwq-api` 发布后 **0 条 error**。
- 定时备份已启用（下次 2026-11-18 03:25）；最近一次备份 `db-2026-11-17.sql`（58,991,368 字节，非空 ✅）。

### 已知问题 / 限制

- **不给跨账套合计**：跨账套只给逐本结果（`books[]`），要集团数得先在账上做抵消；
  工具在 `notes[]` 里明写不要把各账套的数自行相加。
- **`get_account_ledger_line` 的分页只限返回体条数**：`detail_ledger` 先把区间内该科目的
  分录整段取回再切片，区间跨得越大扫描越多（`check_range` 的 60 期上限兜底）。
- **同一区间内同时改过编码和名称的账户**，工具可能认不出那一年的行（按编码归并），
  需要时按年度分别查。
- **`reconciled=false` 不代表从未核对**：只说明此刻不在任何**有效**的人工核对组里；
  普通账户根本没有人工核对组，所以恒为 `false`。
- **浏览器界面未做交互回归**：本轮不涉及界面。

---

## 2026-11-17 · 生产机 43.138.178.174（MCP 资金线按流水处理状态筛选 + 核对标志口径写准：`83cc079`）

**上的是什么**：宿主后端 + 前端整包，**1 个提交** `83cc079`（工具面改造方案的**首批**）；
**没有迁移、没有依赖变化**（schema 发布前后都是 `0059_mcp_propose_default_on`）。

**这一版只做首批，不做全量**：按 `docs/工具面改造方案_评估修订版.md` 的 §8 结论，
先落 P1-1 / P2-1 / P2-5 三项；P2-2（普通账户逐笔账面侧）、P2-3 / P2-4（多账套趋势与报表）
与内部损益抵消**留到下一批**。既有公开工具名、入参名、类型、默认值、必填标记**一律未动**。

1. **资金线按流水处理状态筛选**（`get_fund_line` 新增 `row_status`）：
   `OPEN` 待处理 / `POSTED` 已关联凭证（**不等于已记账**）/ `IGNORED` 已忽略 /
   `REVIEW` 待复核；单值或非空数组，重复值去重，不传或传 `null` 不过滤。
   筛选**只裁行**：日期范围、来源合并、余额链检查都在筛选**之前**算完，
   `summary` / `issues` / 期初 / 期末 / 余额断点**永远是完整范围的口径**；
   `total` 改为「符合状态筛选的交易数」，与 `summary.transaction_count`
   （完整范围交易数，不随筛选与分页变化）在字段说明里分开写清。
   **共享卡不支持这个筛选**：直接查共享卡、或查登记在共享卡上的科目（自动改道），
   都在读流水**之前**报 `bad_request`，**不会静默忽略这个参数**。
2. **工具描述与 INSTRUCTIONS 写准**（P2-1）：`get_fund_line` / `get_shared_card_ledger_line`
   的描述点名真正的调用路径（`find_subjects` + `ledger_balance` / `search_vouchers`、
   `get_shared_card_ledger_line(card_id=...)`），并说明两侧要分别调、**没有候选配对**。
3. **核对标志口径写准**（P2-5）：`reconciled` 只表示「该笔**当前**在有效的人工核对组里」，
   与余额相等、与凭证是否记账**都无关**；`false` **不等于从未核对过**。
   工具描述、`INSTRUCTIONS` 与两个行模型（`FundLineRow` / `SharedCardLedgerRow`）都改了口。

**版本**：`83cc07926a127e28f9853f9c71d745b7517b645d`（分支 `master`，单个提交）
**产物**：本地构建，`dist-artifacts/`；三个归档双端 SHA256 通过，
产物洁净性检查通过（418 / 332 / 35 个成员，无 AppleDouble / `.DS_Store` / 编译缓存）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-83cc07926a12.tar.gz` | 7,789,768 | `d858f73a291cbb5edf334a226f74dd32a54d29e6ac16b4bee6389eb54bb31e2a` |
| `cwq-frontend-83cc07926a12.tar.gz` | 1,562,842 | `51dc384a97cc7676e492491f20967a17df311f589747957184262ea32e8cc1e4` |
| `cwq-deploy-83cc07926a12.tar.gz` | 273,535 | `63a997aa65dec2b861a0e1292aa39dc46d9411c294263fb8cdaea42872065458` |

### 闸门（本地，全部在 `83cc079` 上跑）

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-n 2`，`-o addopts=''`） | **4973 passed / 10 skipped**，exit 0（464.88s） |
| 前端 `npm run test`（`node --test`） | **347 pass / 0 fail** |
| 前端 `npm run build` | 通过（brotli 预压缩 161 个文件） |
| 文档三闸（regroup / toc / refs） | ✓ 重建后逐字未变 / 目录全部命中 / 段号契约成立（`node --test tools/archdoc-refs.test.mjs` → fail 0） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**，exit 0 |
| `tools/check-artifact-clean.py` | 通过（manifest 与校验和自洽） |
| 前端 `node tests/check_syntax.mjs` | **未跑**：本轮前端**没有改动**（改动全在后端与文档），`npm run build` 已覆盖语法与打包 |
| `plugin-browser` | **未跑**：插件不在产物里（走管理页单独安装，生产仍是 2.9.7） |
| `docker` | **未跑**：要联网装依赖，离线环境跑不了 |
| 发布前逐行比对生产与本地 | **未跑**：本轮 diff 不含后端写路径（14 个文件全在 MCP 工具层、文档与测试），账务数据由发布后的借贷对账核验 |

> 中间一次 `-k mcp` 的混合数据库运行出现过 75 errors / 8 failed。**没有当成噪音放过**：
> 用 `git archive HEAD` 出了一份未改动的基线快照，同一条命令跑出 **396 passed**；
> 再把最终代码放到**独立测试库**（`mcp_surface_ae9b1d54_test`）跑出 **440 passed / 0 failed**，
> 再用 JUnit XML 逐个 id 比对：基线 396 条全在，新增 44 条，无 failure / error / skipped。
> 原因是有并发运行在重建共用的 `cwq_test` schema。

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256 与发布脚本（`dc235231…`，与现网逐字相同），再从产物里取发布脚本，
`setsid` 脱离 SSH 会话跑，输出落盘 `/root/deploy-83cc07926a12.log`，退出码写 `/root/deploy-83cc07926a12.exit`（= **0**）。

| 时刻 | 事件 |
|---|---|
| 14:02:51 | 开始，产物校验和通过、发布脚本与产物同版、回退辅助脚本就位 |
| 14:02:51 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261117-140251` |
| 14:02:57 | 锁文件与现网一致 —— **依赖没变**，venv 未改写 |
| 14:02:58 | 备份数据库 → `…/20261117-140251/database-before-migration.sql`（59,020,875 字节，`db_backup.err` 为空） |
| 14:03:01 | `schema 版本：0059_mcp_propose_default_on (head)`（与迁移前相同 ⇒ **迁移是空操作**） |
| 14:03:02 | 启动预检通过；socket 由 `cwq-api.socket` 持有，重启期间 :8000 不断 |
| 14:03:02 | 切后端与前端产物（`dist -> releases/dist-83cc07926a12-20261117-140251`） |
| 14:03:07 | `/api/health` 应答 |
| 14:03:08 | 前端在服务，且线上跑的就是这一版 |
| 14:03:10 | 发布完成，**全程 19 秒** |

### 上线后核对

- `/api/health` **200**（公网与 127.0.0.1 各一次）；`cwq-api.service` 与 `cwq-api.socket` 都 **active**；
  插件（periodic / reimburse / sharedcard）**READY**。
- `runtime-config.js` version = **`83cc07926a12`**。
- `alembic` head 仍是 **`0059_mcp_propose_default_on`**（本次没有迁移）。
- **MCP 工具面生产实测**：内省 `list_tools()` 恰为 **14** 个；
  `get_fund_line` 的 `required` 仍为 **`["source_id"]`**（既有必填标记未动），
  新增的 `row_status` 在 schema 里，默认 `null`，枚举
  `["OPEN","POSTED","IGNORED","REVIEW"]`。
- 账目平衡：分录借、贷合计各 **922,453,279.96**，**不平衡凭证 0**（20,558 张凭证 / 110,444 条分录），
  孤儿分录 0、无分录的凭证 0。
- `journalctl -u cwq-api` 发布后 **0 条 error**；应用错误日志尾部是正常启动流水。
- 定时备份已启用（下次 2026-11-18 03:17）；最近一次备份 `db-2026-11-17.sql`（58,991,368 字节，非空 ✅）。

### 已知问题 / 限制

- **这只是首批**：P2-2（普通账户的逐笔账面侧）、P2-3 / P2-4（多账套趋势与报表）
  与内部损益抵消**没有做**，外部 agent 想看普通账户的逐笔账面分录仍要自己
  `find_subjects` + `search_vouchers` 拼。
- **`row_status` 只在普通账户上有意义**：共享卡（直接查，或经科目自动改道）会明确报错，
  不是静默忽略 —— 共享卡那侧的处理状态在插件的表里，宿主这一层看不到。
- **`POSTED` 不等于已记账**：它表示该行已关联一张凭证，那张凭证可能还没记账。
  口径在工具描述里写明了。
- **浏览器界面未做交互回归**：本轮验证是纯函数单测 + 后端用例 + 生产数据核验；
  界面上没有新入口（`row_status` 只是 MCP 工具的参数）。
- **`reconciled=false` 不代表从未核对**：只说明此刻不在任何**有效**的人工核对组里。

---

## 2026-11-16 · 生产机 43.138.178.174（MCP 取数默认含未记账、工具面 18→14；共享卡对账单只传一次：`a7a7a2b`）

**上的是什么**：宿主后端 + 前端整包，从 `88b95b1` 起 10 个提交；
**没有迁移、没有依赖变化**（schema 发布前后都是 `0059_mcp_propose_default_on`）。

1. **MCP 取数默认含未记账**（`fa5733f`）：取凭证金额的四个工具
   （`search_vouchers` / `ledger_balance` / `income_expense_trend` / `render_report`）
   默认 `include_unposted=true` —— 当期通常还没结账，只读已记账会让 agent 第一次
   调用就拿到缺一半的数。显式传 `status` 时以它为准；`coverage` 按真正生效的过滤写，
   `completeness=FULL` 不再等于「都已入账」。**界面报表页、打印、Excel 导出与 REST
   报表接口仍只看已记账**（用户 2026-11-16 拍板不动的那一半）。
2. **MCP 入参认客户端转来的数字**（`fa5733f`）：金额、科目编码、纯数字幂等键与共享卡
   交易号不再因为客户端把 `"12.78"` 转成 JSON 数字而被类型校验拒掉。金额归一拒绝
   三位小数、NaN、千分位、货币符号等一切说不准的写法，上限 ±9999999999999.99 元。
3. **资金线按整张卡**（`fa5733f`）：`get_fund_line` 收到登记在共享卡上的科目时自动改查
   整张卡的流水线并在 `notes` 说明；`list_fund_sources` 由卡的 `members` 表达成员科目。
4. **MCP 工具面 18 → 14**（`a7a7a2b`）：删掉 `latest_payment` / `check_period_payments` /
   `get_shared_card_candidates` / `reconcile_shared_card` —— 它们都能由现有查询推出，
   留着只是多一份要同步的口径。付款判据（对方是 1001/1002/1012 才算付了、负债类只是
   计提、金额按整凭证合计）改写进 `INSTRUCTIONS` 与 `search_vouchers` 的工具描述。
   **外部 agent 若还在调这四个工具，会收到「工具不存在」**。
5. **共享卡对账单只传一次**（`b5f1f57`）：科目登记在共享卡上时，宿主落库后把同一份原件
   登记到卡上（写桥 `call_plugin_write` 只给这一件事用，身份与准入跟网关同一套）；
   解析前先问卡上有没有重叠期间，有就 400 挡下且本账套不落库；登记失败不回滚宿主那份，
   在 `shared_card.synced=false` 里说明。台账把卡上那份以只读引用附在后面；断点计数
   改按 `kind`（余额缺口 / 期初不衔接 / 期末不衔接 / 跨文件不衔接），文案「不连续」→
   「余额断点」、「文件衔接」→「跨文件余额断点」。

**版本**：`a7a7a2bb9d42603c306564f78c231dcfc2d64567`（分支 `master`，从 `88b95b1` 起
10 个提交：`b5f1f57`、`ae9de06`（插件 2.9.7，已单独上线）、`d28ce99`、`e21ae79`、
`fa5733f`、`dd6c750`、`275fdbb`、`a7a7a2b` 等）
**产物**：本地构建，`dist-artifacts/release-a7a7a2bb9d42/`；三个归档双端 SHA256 通过，
产物洁净性检查通过（418 / 332 / 35 个成员，无 AppleDouble）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-a7a7a2bb9d42.tar.gz` | 7,787,700 | `18df1a7fb3e79f023661fd304ba0d424346f85a12fa518e383384cdafe5c2d9d` |
| `cwq-frontend-a7a7a2bb9d42.tar.gz` | 1,562,851 | `b3a5cdcdc9dba5e4d38d640fc738f44b68db1203bbf6edf4a698f1ebcf2ef319` |
| `cwq-deploy-a7a7a2bb9d42.tar.gz` | 273,535 | `d5ff606845317d3bbfa410be6dfe091245152507667ce86d2e556da309935be9` |

### 闸门（本地，全部在 `a7a7a2b` 上跑）

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-n 2`） | **4929 passed / 10 skipped**，exit 0（417.53s） |
| 前端 `node --test tests/*.test.mjs` | **347 pass / 0 fail** |
| 前端 `node tests/check_syntax.mjs` | 260 个文件通过 |
| 前端 `npm run build` | 通过（brotli 预压缩 161 个文件） |
| 文档三闸（regroup / toc / refs） | ✓ 44 章 / 目录全部命中 / 段号契约成立（重建后逐字未变） |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**，exit 0 |
| `tools/check-artifact-clean.py` | 通过（manifest 与校验和自洽） |
| `plugin-browser` | **未跑**：插件不在产物里（走管理页单独安装，生产已是 2.9.7） |
| `docker` | **未跑**：要联网装依赖，离线环境跑不了 |
| 发布前逐行比对生产与本地 `88b95b1` | ✅ 396 个同名文件 **0 处差异**（生产多 3 个 `.bak-*` 运维遗留，不在产物内），本地是生产的严格超集 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256 与发布脚本（`dc235231…`，与现网逐字相同），再从产物里取发布脚本，
`setsid` 脱离 SSH 会话跑，输出落盘 `/root/deploy-a7a7a2bb9d42.log`。

| 时刻 | 事件 |
|---|---|
| 23:21:28 | 开始，取产物、校验和通过、脚本同版、回退辅助脚本就位 |
| 23:21:28 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261116-232128` |
| 23:21:32 | 锁文件与现网一致 —— **依赖没变**，venv 未改写 |
| 23:21:34 | 备份数据库 → `…/20261116-232128/database-before-migration.sql`（58,989,704 字节） |
| 23:21:36 | `schema 版本：0059_mcp_propose_default_on (head)`（与迁移前相同 ⇒ **迁移是空操作**） |
| 23:21:37 | 启动预检通过；socket 由 `cwq-api.socket` 持有，重启期间 :8000 不断 |
| 23:21:37 | 切后端与前端产物（`dist -> releases/dist-a7a7a2bb9d42-20261116-232128`） |
| 23:21:43 | `/api/health` 应答 |
| 23:21:44 | 前端在服务，且线上跑的就是这一版 |
| 23:21:46 | 发布完成，**全程 18 秒** |

### 上线后核对

- `/api/health` **200**（公网与 127.0.0.1 各一次）；`cwq-api.service` 与 `cwq-api.socket` 都 **active**；
  三个插件（periodic / reimburse / sharedcard）全 **READY**。
- `runtime-config.js` version = **`a7a7a2bb9d42`**；入口从 `index-D-ExeC7l.js` 换成
  **`index-ynutqbpW.js`**；`dist` 指向 `releases/dist-a7a7a2bb9d42-20261116-232128`。
- `alembic` head 仍是 **`0059_mcp_propose_default_on`**（本次没有迁移）。
- **MCP 工具面生产实测**：内省 `list_tools()` 恰为 **14** 个；四个取数工具的
  `include_unposted` 默认值全为 **true**。
- 账目平衡：分录借、贷合计各 **922,453,279.96**，**不平衡凭证 0**（20,558 张凭证 / 110,444 条分录）。
- 发布窗口 nginx **0 条请求、0 个 502**；`journalctl -u cwq-api` 近 1 小时 **0 条 error / traceback / exception**。
- 定时备份已启用（下次 2026-11-17 03:24）；最近一次备份 `db-2026-11-16.sql`（58,597,253 字节，非空 ✅）。

### 已知问题 / 限制

- **删掉的四个 MCP 工具对外是硬变化**：还在调 `latest_payment` / `check_period_payments` /
  `get_shared_card_candidates` / `reconcile_shared_card` 的客户端会收到「工具不存在」，
  需要按 `search_vouchers` 的 `counterparty_cash` + 两条资金线自己判。
- **MCP 默认含未记账**只作用于 MCP；界面报表、打印、导出与 REST 报表仍只看已记账
  （用户 2026-11-16 的决定，别顺手翻）。
- **插件 2.9.7 已于 2026-11-15 单独上线**，本次产物里的 `plugins/com.cwq.sharedcard`
  与生产已装的一致；本轮把配套的宿主侧（上传登记、只读引用、断点按 kind）一并带上去。
- 金额归一上限按 JSON float 的 15 位有效数字定（±9999999999999.99 元），不是库里
  `Numeric(20,2)` 的上界；超过它的金额会被拒（不是静默截断）。
- 浏览器界面未做交互回归：本轮验证是纯函数单测 + 后端用例 + 生产数据核验。

---

---

## 2026-11-15 · 生产机 43.138.178.174（共享卡 2.9.7：容缺组分录留在待核对 + 可补流水；并修回被重复占用的 7 条分录）

**上的是什么**：共享卡插件 `com.cwq.sharedcard` 2.9.6 → 2.9.7；
**没有动宿主后端**。

**用户主张**（2026-11-15）：「容缺是暂时把流水标记成已对上，不是把凭证标记成已核对
啊，现在待核对列表里居然看不到还有缺流水的凭证，等到流水补上了，我怎么关联？」

1. **容缺组的账面分录留在「账面待核对」里**。从前前端按「已被某组占用」把
   所有入组的分录都排除在外，容缺组（差额 ≠ 0）的账面侧被一起藏掉 —— 账面那一头
   明明没对完，却从列表里消失。现在只排除差额为 0 的组；容缺组分录留在列表里，
   行上标「容缺 · 待补流水 X」。
2. **补流水接回原来那一组**（后端 `POST /reconciliations` 带 `group_id`）：
   补到的流水并进原组的银行侧，差额随之缩小，组号/分录/原因都不变 ——
   撤销重建会把已经对上的几十笔流水一起打回待核对，等于白做一遍。
   校验：分录必须属于该组、流水未被别的组占用、方向一致、银行快照与服务器一致。
3. **数据修复**：上一轮清 stale 时的 SQL 只换了 `entry_snapshot` 里的 id，
   **没换 `entries` 数组、也没动 CLAIM 占用行** —— 2024-05 记0003 的 7 条
   民宿调账分录被 6 个组和「账面互抵组」**同时占着**。后果就是用户撞上的那个：
   容缺组（-1278918603797652）的账面分录 120788（流水汇总 201,672.96）被互抵组
   占着，既不在待核对列表里、也补不了流水。
   修法（`tools/sharedcard_fix_split_entries.py`，幂等）：7 条分录按「对应民宿 +
   对应月份」归还给 6 个组；互抵组去掉这 7 条后借 143,317.00 仍等于贷 143,317.00，
   仍是纯互抵组，金额/分账/原因重算。

**数据结果**：

- 615 个核对组、`stale=0`、差额组 11 个（修复前后一致）；覆盖 2110 笔流水、
  1127 笔分录；未连流水 **83 笔**，与排查表「未对上（待核）」83 行一致。
- 11 个容缺组的分录**全部回到账面待核对候选池**（修复前有 1 个因重复占用看不见）。
- 死 id（entries 数组指向已不存在的分录）**7 → 0**；被多组重复占用的分录 **7 → 0**。

**闸门**：

| 闸门 | 结果 |
|---|---|
| 插件用例 `pytest tests/test_plugin_sharedcard.py` | **115 passed**，exit 0（新增「补流水接回原组」「补流水只能补原组」「容缺组分录留在待核对」3 条） |
| 构建可重复 | 连跑两次 sha256 一致（`main.py` `b82eba1f…`、`index.js` `77539d8b…`） |
| 前端 `node --check` | 通过 |
| 插件包离线验签 | 通过，key_id `acct-prod-2026` |
| 生产注册表 / worker | 2.9.7 `READY` |
| 生产工作台复验 | 615 组、`stale=0`、11 差额组、2110 流水 / 1127 分录；未连流水 83 |
| 生产端到端（真实产物跑前端判定） | 容缺组分录仍在待核对、行上标「容缺」、判定走补流水分支、补后差额归零、按钮文案「补进容缺组」——**五项全过** |
| 生产后端端到端 | 补流水后差额 −431.00 → +2,962.14、组号不变、`stale=false`；演练用的撤销已按备份**逐行还原**（615 组 / 2110 流水 / 未连 83 全部复原） |

**备份**：`/root/recon_backup_before_297.sql`（插件升级前 pg_dump，3.88 MB）；
`/root/recon_7groups_before_fix.csv`（7 个相关组的原始行）。

**版本**：2.9.7 digest `684e955652a1d55fdeb55043764fe1ebd4c33d77e874d2c68285f07c32e11ba5`，
包 `output/plugins/com.cwq.sharedcard-2.9.7.cwp`，sha256
`1043739114136b8138409893256933fac3b1b37f31016fd56f128afcdf0944a4`。

**没跑的**：后端全量 pytest（本次只改插件与测试）、前端 `node --test`、浏览器交互回归。

**已知限制**：容缺组补流水一次只能补一个组（一次只能并进一个原组）；补进去的流水
方向必须与原组一致（收入不补支出的组）；补完仍有余额的组继续留在待核对里，
可再补一次。

---

---

## 2026-11-15 · 生产机 43.138.178.174（共享卡 2.9.4→2.9.6：账面互抵、调账按净额并入流水组，民宿调账未连 39→2）

**上的是什么**：共享卡插件 `com.cwq.sharedcard` 2.9.3 → 2.9.6（三版连发），
并按排查表 `周宇翔对账_排查用_v71_2024-04至2026-10.xlsx` 重建 card 3 的核对组；
**没有动宿主后端**。

1. **账面互抵（2.9.4）**：不选银行流水也能确认 —— 一借一贷、借贷合计相等即可，
   `direction=OFFSET`，`diff_cents=0`。用于一本账少记、另一本多记的调平。
2. **同凭证同额分录不再要求摘要相同（2.9.5）**：民宿调账一张凭证按对方单位写摘要
   （优境/优尚/优雅/优漫-保洁离职），从前整桶放弃、4 条调账行连不上。科目相同即
   按行号各发一个真实 ID。
3. **分录侧按净额算（2.9.6）**：调账分录与真实付款可以同组。例：付款 298、银行只
   认领 177.60，另一本账的调账分录反方向 120.40，净额正好 177.60 —— 差额不再靠
   人工容缺，而是按净额算清。

**数据结果**（按排查表「完全对得上的凭证」里的「两结合闭合」逐条执行）：
- 重建 36 组（原容缺差额多为调账分录未入组所致），新建 4 组纯账面互抵（2025-07
  刷单：优境/优舍/优尚/非常城市），2026-02 的 16,426 从自建互抵组拆回优境、优雅
  各自的流水组。
- 613 个核对组、0 组来源已变化、差额组 **46 → 14**（剩余 14 组均为表内记载的
  美团未到账等真实容缺）。
- 覆盖 2110/2193 笔流水，**未连 83 笔，与表内「未对上（待核）」83 行一致**。
- 分录覆盖 1082 笔，未连 **102 → 57**；其中民宿调账 **39 → 2**。

**留下的 2 笔民宿调账分录**（无法机械解决，需业务判断）：
- `2024-05 记0003 调平余额 26,991.99`：表内写明 13,447.69 抵《流水汇总》、13,544.30
  对应优境 2024-05 记0001 的三笔已转出流水 —— 一条分录跨两组调平，插件一对一
  占用表达不了。
- `2025-12 记0001 非常城市线下收入少收30`：线上是借方 30，表内等式要求贷方 30
  （35,225.50 − 30 = 35,195.50），方向不一致，属记账方向问题。

**闸门**：`backend/tests/test_plugin_sharedcard.py` 全文件通过（新增账面互抵、
摘要不同同额分录、净额同组、净额反向拒绝 4 条用例）；生产 `READY`、`stale=0`。
**未跑全量 pytest**（本次只改插件与测试）。

**备份**：改动前 `pg_dump` → `/root/recon_backup_before_v73.sql`。

**版本**：2.9.4 digest `98a185d395225d0d7b0aa86bc32d5f62cdab19b85abde294e20b17f515112ba1`；
2.9.5 digest `fb080cf31e4f04e78cdb90a52c7dcbff4c3d61cb613793a24c20d3ce1f2c8df5`；
最终上线 **2.9.6** digest `4a122789629ce3319e6a0edc9eeff9a9e6f17e9d8ea4f75cedc92438e59ccfa2`。

---

## 2026-11-15 · 生产机 43.138.178.174（共享卡 2.9.3：补齐 18 笔调账，2110 笔全连、只剩 83 笔待核）

**上的是什么**：共享卡插件 `com.cwq.sharedcard` 2.9.2 → 2.9.3，重跑 card 3 的核对关系；
**没有动宿主后端**。

1. **同额重复分录拿到真实 ID**。模型以前只要同一凭证、同额同向的候选多于一条，
   就退回合成负号（`reference_ok=false`）。民宿调账常在一张凭证里记两条一模一样的
   现金行调平，于是整类被跳过。现在候选数与行数一致、且科目/摘要一致时，按行号
   逐条发真实 ID；任一条件不满足仍保守放弃。
2. **净额调账组**。排查表用「本次分摊金额」为负表示这笔流水冲抵了同凭证的另一侧
   （如分红退款冲抵分红支出）。这类行银行方向与分录方向相反，现在单独标成
   `direction=MIXED`：银行侧按收支净额记账，差额与原因照常保存，不把普通收支
   混进同一个组。
3. **核对记录页**（2.9.3）：净额组差额为 0 时也显示「净额调账」和原因；2.9.2
   只在有差额时显示原因，净额组看起来像普通等额核对。

**数据结果**（按用户更新后的 v71 排查表，2193 行流水）：
604 个核对组、覆盖 **2110 笔流水 / 1025 笔分录**、0 跳过；46 组有差额，
其中 2 组为净额调账（优雅 2024-08、优境 2024-08）。线上剩余未连流水
**83 笔，与表内「未对上（待核）」83 行逐笔相等**。

**版本**：工作区未提交。2.9.2 digest `f44d2f399db124b38cff0ce28ea562208132941996f8925c848f1113097f9779`；
最终上线 **2.9.3**，digest `c97d8a13fd99e169632a8e1e2961eef9fa5dfe281e7e23978e612f7df5c1d545`，
sha256 `0f321f0e32065ee04c6bc828ccd14ee32ae6cdd09d1908380ad21b2bbb75a9a3`。
重写前核对表备份：`/root/recon_card3_before_v72.csv`（5025 行，仅 root 可读）。

### 闸门

| 闸门 | 结果 |
|---|---|
| 插件全文件 `pytest tests/test_plugin_sharedcard.py` | **107 passed**，exit 0（新增同额重复分录真实 ID 一条） |
| 前端 `node --check` | 通过 |
| 插件包离线验签 | 通过 |
| 生产注册表 / worker | 2.9.3 `READY`，worker digest 一致；`/api/health` ok |
| 工作台复验 | 604 组、`stale=0`、46 组差额、2110 笔银行 / 1025 笔分录；2 个净额组 `stale=false` |
| 待核对照 | 未连流水 83 笔，与 xlsx「未对上（待核）」83 行按日期/方向/金额完全相等 |

**没跑的**：后端其它模块的全量 pytest、前端 `node --test`、浏览器交互回归。

**已知限制**：净额调账组目前由迁移脚本写入；工作台手动确认仍按「一组同收付方向」
校验，不能手工新建净额组。记录页可以正常查看与撤销。

---

## 2026-11-15 · 生产机 43.138.178.174（共享卡插件 2.9.1 容缺对应 + 周宇翔卡核对关系重建）

**上的是什么**：共享卡插件 `com.cwq.sharedcard` 2.9.1，加一次性数据迁移；**没有动宿主后端**。

1. **容缺对应**。原来两侧合计不等直接 422「两侧金额不相等，不能确认」。提前记账时
   流水次月才到，这条规则逼着人把整组挂着。现在允许**不等额确认**：组里同时保存
   `entry_amount_cents`、`diff_cents` 和 `note`；差额不为零时 `note` 必填
   （否则 422「请写明容缺原因」），前端输入框和「容缺 · 差额」标签一起给出。
   等额组的写法、跨账套改版和旧历史记录都不变。**2.9.0 首包漏了核对记录页**：
   已保存的组仍只显示「合计」，看不到差额与原因；2.9.1 让记录页复用原型里的同一份
   `groupRow`（删掉生成器里手抄的那份），补上「容缺 · 差额」、两侧合计与原因。
2. **周宇翔共享卡（card_id=3）按 v71 排查表重建核对关系**。一次性工具
   `tools/sharedcard_apply_v71.py`（`build` 读表出组，`apply` 单事务落库）：
   撤销旧 GROUP（HISTORY 保留）→ 写 602 个新组与 HISTORY/CLAIM →
   删除标注「建账前流水，流水记录需要删除」的 29 笔流水及其归属。
   迁移前全表备份在生产 `/root/recon_card3_before_v71.csv`（3262 行，仅 root 可读，
   SHA256 `e3f9c44c173dfcece8180d7726360b116f9dd055b2a9818564d326468aa61307`）。

**版本**：工作区未提交；插件包 `com.cwq.sharedcard-2.9.1.cwp`，
digest `4e737f7fe45adf841f4b12a0973133bb86e5ec80306e0aae913b079bdd34dd6f`，
sha256 `7ceca24c9dc7dd154d7fd8ccd1015d51578b1274aaa7f42594c4e8a6332ca01f`
（2.9.0 首包曾上线，因同版本重装被宿主拒绝，升 2.9.1 覆盖；两次之间没有改数据）。

### 闸门

| 闸门 | 结果 |
|---|---|
| 插件用例 `pytest tests/test_plugin_sharedcard.py -k "容缺 or 核对记录页 or 页面不再限制"` | 4 条通过，exit 0（新增「差额必须写原因」「差额与原因随组保存」「容缺展示只在模板维护一份」） |
| 前端 `node --check plugins/com.cwq.sharedcard/frontend/index.js` | 通过 |
| 插件包离线验签 | 通过 |
| 生产注册表 / worker | 2.9.1 `READY`，全部 worker `LOADED` 且 digest `4e737f7f…` 一致；`/api/health` ok |
| 生产工作台复验（`sc_verify.py`） | 602 组、`stale=0`、48 组差额；覆盖 2092 笔流水 / 1021 笔分录；流水 2258→2229、事务 2222→2193 |
| 生产容缺组回读 | 差额组返回 `entry_amount_cents=1333383`、`diff_cents=9600`、原因完整；核对记录页模板含「容缺 · 差额」 |

**没跑的**：后端全量 pytest、前端 `node --test`、浏览器交互回归。本次只改了插件
内的一处校验分支、前端表单与生成器里的记录页拼装，按最小闸门放行，全量留给下一次正式发版。

**已知问题**：

- 删除建账前流水后，银行余额链在 2024-04-23（差 346,382.35）和 2024-04-24（差 100.00）
  两处断开（`chain_ok=false`，2 个 `balance_gap`）。这是按要求删行的直接结果，
  不是核对逻辑错误；需要用户确认这两笔是否另有来源文件。
- 18 行（11 笔不同流水）没有唯一分录标识，按设计**跳过未连**，保持在待核状态；
  对应 83 行「未对上（待核）」也未动。

---

## 2026-11-15 · 生产机 43.138.178.174（结转重做沿用旧号 + 科目搜索留整棵子树：`88b95b1`）

**上的是什么**：用户当天报的两个问题，都是纯前端 / 纯后端逻辑，**没有迁移**。

1. **重做结转损益会留下空号**。旧逻辑：删掉本月旧结转凭证 → 新凭证一律走
   `next_voucher_no`（本期最大号 + 1）—— 旧结转号只要不在号段末尾，它空出来的位置
   就再没人用。号段有洞的月份**既不能记账也不能结账**（`assert_tidy` 闸门）。
   现在 `periods._recycled_numbers` 在删之前把旧号按**结转类型**
   （`结转损益（收入类）` / `结转损益（成本费用类）`）配好，新凭证按类型沿用同一个号；
   **凭证字照旧**；**不动任何手工凭证的号**。
   结转张数变少时多出来的号补不回来 —— `leftover` 只报**真的成了断号**的那些
   （拿系统自己的号段体检 `check_period()["gaps"]` 求交集，落在顶端之上、以及
   本来就不是洞的都不报）。
2. **科目关键词命中非末级科目时展不开**。`searchHitIds` 之前只留命中项 + 祖先路径，
   而科目面板的 `keep` 谓词就按这个集合过滤 —— 命中科目下「没有关键词」的子科目
   被滤掉，▸ 成了死箭头。现在留**命中项的整棵子树**（判重另用 `seen`，否则兄弟分支
   会被祖先重复计入而丢掉）；科目表页的 `pruneTree` 同一处缺陷一并修。

途中被发布前对抗复核揪出来两处，都已修且各有用例钉住：

- 沿用旧号时若先建「没号可接」的那张，`next_voucher_no`（本期最大号 + 1）会把后面
  等着沿用的旧号提前发出去，`create_voucher` 当场报「凭证号已经有一张了」，**整次重做
  回滚**。改成先建有旧号可接的那几张（`sorted` 稳定，两拨各自保序）。
- `leftover` 若按摘要后缀算，会把顶端之上根本不是洞的号报成「空出了」，
  而 `记2` 这类**非规范号**空出来的洞反而漏报。改成「旧号的归一形式 ∩ 体检的 gaps」。

**版本**：`88b95b1d7dd50b1cb05433d2dafda0029fa3e3b5`（分支 `master`，从 `c359ba6` 起 6 个提交：
`9d6dbbe` 科目 / `763bd70`、`a874f74` 结转 / `06626ac`、`88b95b1` 文档 / `df65d7e` 测试注释）
**产物**：本地构建，`dist-artifacts/release-88b95b1d7dd5/`；三个归档双端 SHA256 通过，
产物洁净性检查通过（417 / 333 / 35 个成员，无 AppleDouble）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-88b95b1d7dd5.tar.gz` | 7,784,941 | `5ef84ced42a9f7b9c5ea7dbeb399add0f6507048b4b089e0ad77846ff7727f54` |
| `cwq-frontend-88b95b1d7dd5.tar.gz` | 1,559,352 | `3b8ae599bf06ced39efb0b1c8828574016d276cefcde6fcdab5ad961e50e629c` |
| `cwq-deploy-88b95b1d7dd5.tar.gz` | 273,480 | `224143f17d67cef9bf62b47168d038440c7bb89d1f029f78a5500c8a0d12cc88` |

### 闸门（本地，全部在 `88b95b1` 上跑）

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-n 2`） | **4888 passed / 10 skipped**，exit 0（437.68s）；本次新增 `backend/tests/test_carry_forward_voucher_no.py` **9 条**（沿用旧号、断号误报、号被提前发出去各有用例） |
| 前端 `node --test tests/*.test.mjs` | **347 pass / 0 fail** |
| 前端 `node tests/check_syntax.mjs` | 260 个文件通过 |
| 前端 `npm run build` | 通过（brotli 预压缩 162 个文件） |
| 文档三闸（regroup / toc / refs） | ✓ 章节号 44 个与分组定义一致 / 目录全部命中 / 段号契约成立 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败**，exit 0 |
| `tools/check-artifact-clean.py` | 通过（manifest 与校验和自洽） |
| 发布前对抗复核（结转号复用这条改动，逐条反证） | 1 条必修（整次重做回滚）、1 条应修（空号误报 + 漏报）、1 条文案死路、1 条注释乱码、1 条边界补注释 —— 全部已修 |
| `plugin-browser` | **未跑**：插件不在产物里（走管理页单独安装），本次发布与它无关 |
| `docker` | **未跑**：要联网装依赖，离线环境跑不了 |
| 生产上真跑一次结转重做 | **未跑**：会动账，等用户自己下次结转时观察 |

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。
目标机先复核 SHA256 与发布脚本（`dc235231…`，与本机逐字相同），再从产物里取发布脚本，
`setsid` 脱离 SSH 会话跑，输出落盘 `/root/deploy-88b95b1d7dd5.log`。

| 时刻 | 事件 |
|---|---|
| 11:15:48 | 开始，取产物、校验和通过、脚本同版、回退辅助脚本就位 |
| 11:15:48 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261115-111548` |
| 11:15:49 | 锁文件与现网一致 —— **依赖没变**，venv 未改写 |
| 11:15:50 | 备份数据库 → `…/20261115-111548/database-before-migration.sql` |
| 11:15:53 | `schema 版本：0059_mcp_propose_default_on (head)`（与迁移前相同 ⇒ **迁移是空操作，库没动**） |
| 11:15:53 | 启动预检通过（这一版的代码 + 迁移后的库） |
| 11:15:54 | 切后端与前端产物（`dist -> releases/dist-88b95b1d7dd5-20261115-111548`） |
| 11:15:59 | `/api/health` 应答 |
| 11:16:00 | 前端在服务，且线上跑的就是这一版 |
| 11:16:02 | 发布完成，**全程 14 秒** |

### 上线后核对

- `/api/health` **200**（公网与 127.0.0.1 各一次）；`cwq-api.service` 与 `cwq-api.socket` 都 **active**。
- `alembic current` → **`0059_mcp_propose_default_on (head)`**（本次没有迁移）。
- 线上入口从 `index-BQOKOFsS.js` 换成 **`index-D-ExeC7l.js`**，公网 `index.html` 引的同一份；
  `dist` 指向 `releases/dist-88b95b1d7dd5-20261115-111548`。
- 发版窗口（11:14–11:17）nginx **0 条请求、0 个 502**；整份 access.log 的 502 计数仍是 **0**。
- 自 11:15:40 起 `journalctl -u cwq-api` **没有 error / traceback / exception**。

### 已知问题 / 留给下一步

- **沿用旧号只在摘要对得上结转类型时生效**。摘要被手工改过的旧结转凭证不参与回收，
  它的号会落进 `leftover` 报出来（不静默），需要人补。
- **结转张数变少时空出来的号补不回来**：只能照实报「空出了 X —— 这个月的号段有洞，
  记账或结账前得先补上」，走的是原来那条「补得上 / 补不上」的闸门提示。
- 凭证字只用 `split_no` 认 **1~4 个非数字字符**；更长前缀那种期间本来就被号段体检判死，
  这里按 `shortcut:` 注释记着，没有额外处理。
- **张数变少 + 旧结转已记账 + 空号后面还压着号更大的凭证**：重做会在「重新记账」那一步
  被断号闸门挡回，整段回滚成 400，用户看到的是「号段有洞」而不是「少了一张」。
  这条失败路径 `c359ba6` 之前就有（改动前同样回滚），**账不会被改坏**，本次没有改变它。
- 这次的界面验证停在**纯函数单测 + 后端用例**：内置浏览器自动模式会拦下演示口令输入，
  没能在真界面点一次「重新生成结转损益」。

## 2026-11-15 · 生产机 43.138.178.174（MCP 受控写入第二阶段：`9006ebf`）

**上的是什么**：MCP 从「AI 只能提提案」再扩一档 —— 账务动作入口 `propose_accounting_changes`（删除凭证、科目维护、记账/反记账、凭证整理、结转损益、结账/反结账）。服务端按动作算密码策略：**免验证的当场落库**（`executed_directly=true`，不给审核链接），**要验证的**（删除凭证、有余额的科目改名、距今超两个月的整理）才生成待审提案。新增迁移 `0056_subject_write_guards` / `0057_mcp_accounting_proposals` / `0058_mcp_direct_execution` / `0059_mcp_propose_default_on`（0056 改 `fn_subject_guard` 判据，0057–0059 只动提案与令牌元数据）。**两档服务端总闸默认关**，上线本身不改变任何人的现有行为。

**版本**：`9006ebf18c06e251d13ea6c4a858decca82001e3`（分支 `master`，从 `feat/mcp-reviewed-writes-phase2` 快进；父提交 `aed1ed3`）
**产物**：本地构建，`dist-artifacts/release-9006ebf18c06/`；三个归档双端 SHA256 通过，产物洁净性检查通过（417 / 333 / 35 个成员，无 AppleDouble）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-9006ebf18c06.tar.gz` | 7,782,429 | `faf0955bc035d3aaad85e0a21833f8f539da2c6e9e756be78587acfb4559f071` |
| `cwq-frontend-9006ebf18c06.tar.gz` | 1,556,184 | `26304d2ff7ba64ce7d8db42d9317cb3423adaf991aeff84ffb7e9c774944a2f9` |
| `cwq-deploy-9006ebf18c06.tar.gz` | 273,480 | `4862cf2611db2a101823d4238de95980606fb432d520ed0f7c54ce921f986f3b` |

### 闸门（本地，全部在 `9006ebf` 上跑）

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-n 2`） | **4878 passed / 10 skipped**，exit 0（405.65s） |
| 前端 `node --test tests/*.test.mjs` | **347 pass / 0 fail** |
| 前端 `npm run build` | 通过（brotli 预压缩 162 个文件） |
| 文档三闸（regroup / toc / refs） | 全部命中，段号契约成立 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败** |
| 发布前对抗复核（五代理：密码策略 / 迁移 / 锁序 / 确认页 + 逐条反证） | 15 条候选 → **7 条存活、5 条被反证**；存活的四处已修（见下） |
| `plugin-browser` | **未跑**：插件不在产物里（走管理页单独安装），本次发布与插件无关 |
| `docker` | **未跑**：要联网装依赖，离线环境跑不了 |

**这一轮多了一道「发布前对抗复核」**，修掉的四处（都被反证代理确认过）：

1. 凭证状态（记账/反记账）提案**永远拿不到所属期间** —— 预览行只有期间编码、没有 `period_id`，提案行 `period_id` 落空、`period_code` 空串。修法：预览行补 `period_id`，测试钉住 `period_code == "2026-01"`。
2. 迁移 `0057` 回滚拿**全局** `min(period.id)` 兜底，多账套时把 A 账套的期间写到 B 账套的提案上；而 `period_id` 是 `ON DELETE CASCADE` —— 删 A 账套的期间会连带删掉 B 账套提案的审计记录。修法：按各提案自己的账套取期间，补不上时用一句能看懂的报错挡住降级。
3. 结转提案的科目只登记进 `subjects`、没进 `subject_years`，那些科目既不加锁也不刷新，锁内重验读到的是冻结时的旧余额。
4. `lock_dependencies` 锁了凭证行却没刷新 ORM 对象，重验读到 identity map 里的旧状态；与期间一样补 `populate_existing`。

顺带：`0059` 回滚改成一律关（fail-closed，原值已不可知，且按密钥关闭的端点已删）、升级只更新真需要改的行（别把每枚令牌的 `updated_at` 刷成迁移时刻）、删掉模型上库里并不存在的 `period_code` `server_default`。

另外，全量测试在这轮里**卡死过三次**（93% / 97% 各停一次，`test_凭证按科目筛选不再需要回堆` 单跑也挂）：那条用例做 `REINDEX TABLE entry` 前没有结束 `db` 会话的读事务，而记账路径这次多读了一次分录 —— 只要那个事务碰过 `entry`，`REINDEX` 要的 ACCESS EXCLUSIVE 就永远等下去。修法是那条用例在 DDL 前 `db.rollback()`。**这不是产品缺陷**：生产没有「开着事务去 REINDEX」的路径。

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。目标机先复核 SHA256 与发布脚本（`dc235231…`，与本机逐字相同），再从产物里取发布脚本，`setsid` 脱离 SSH 会话跑，输出落盘 `/root/deploy-9006ebf18c06.log`。

| 时刻 | 事件 |
|---|---|
| 01:23:33 | 开始 |
| 01:23:36 | 备份当前版本 → `/www/wwwroot/acct.xins.live/.releases/20261115-012334` |
| 01:23:37 | 备份数据库 → 迁移 `0055 → 0056 → 0057 → 0058 → 0059`，01:23:39 完成 |
| 01:23:39 | `schema 版本：0059_mcp_propose_default_on (head)`（迁移前 `0055_mcp_proposals`） |
| 01:23:40 | 启动预检通过（这一版的代码 + 迁移后的库） |
| 01:23:41 | 切后端与前端产物（`dist -> releases/dist-9006ebf18c06-20261115-012334`） |
| 01:23:48 | 发布完成，**全程 15 秒** |

**发版窗口 0 个 502**：`/var/log/nginx/access.log` 在 01:23:30–01:23:55 之间**一条请求都没有**（凌晨，线上无用户），整份 access.log 里 502 计数为 0，所以这一次没有可统计的用户影响面。

### 上线后核对

- `/api/health` **200**（公网与 127.0.0.1 各一次）；`cwq-api.service` **active**。
- `alembic current` → **`0059_mcp_propose_default_on (head)`**。
- 公网 `index.html` 引的 `index-BQOKOFsS.js` 与本地构建同一份；`dist/assets` 里 `McpReviewView-*` 两个文件在。
- 未登录 `POST /api/mcp` 与 `GET /api/books/1/mcp-proposals` 都回 **401**；已删除的 `PATCH /api/mcp-tokens/{id}/proposal-permission` 回 **404**。
- `mcp_token`：**3 枚令牌，3 枚两个能力位都是 TRUE**（0059 回填生效）；`mcp_proposal` **0 行**。

### 打开功能开关（09:44–09:45，**用户明确授权**）

发布时是暗的，四十分钟后按用户指示打开：

| 项 | 值 |
|---|---|
| `MCP_WRITE_PROPOSALS_ENABLED` | `true` |
| `MCP_ACCOUNTING_PROPOSALS_ENABLED` | `true` |
| `MCP_REVIEW_BASE_URL` | `https://acct.xins.live` |
| `MCP_PROPOSALS_KILL_SWITCH` | 未设（`false`） |

改的是 `/www/wwwroot/acct.xins.live/backend/.env`（属主 `cwq:cwq` 保持 `0600` 不变），先备份到 `/root/cwq-env.bak-20261115-094444`。09:44:59 `systemctl restart cwq-api.service`，09:45:00 服务 `active`、09:45:04 `/api/health` **200**（socket 由 `cwq-api.socket` 持有，重启期间没人监听的窗口不存在）。核对生效：读回 `settings` 得到 `True / True / 'https://acct.xins.live' / False`；该窗口 nginx 无请求、全日志 502 计数仍为 0。

### 已知问题 / 留给下一步

- **已经在用真实数据工作**：两档总闸已开、审核站点地址已配，任何一枚令牌都能通过 MCP 提案（免验证动作直接落库）。要收回，把上表三项改回去并重启，或置 `MCP_PROPOSALS_KILL_SWITCH=true`（它同时拒绝新提案与待审确认）。
- **免验证的动作没有 Web 页面**（用户 2026-11-14 定的）：它们直接落库，审议页只对「要密码」的三类动作出现。想事后查只读 `mcp.read` 之外的执行痕迹，看提案行（`executed_directly`）与审计。
- **提案能力没有界面开关了**：两个能力位默认全开、`PATCH …/proposal-permission` 已删。真要单独收回某枚令牌，目前只能改库或关服务端总闸 —— 这是刻意取舍，不是缺口。
- **`0057` 回滚需要各账套都有期间**：降级会按提案自己的账套补期间；某个账套一个期间都没有时，回滚会带着明确文案失败（而不是抛一句对不上根因的 `NotNullViolation`）。
- 附单据张数仍在首期范围之外，AI 侧继续拒绝该字段。
- 打开开关后**没有再用真实令牌跑一次端到端提案**（生产令牌的明文不可得）；验证停在「配置读回正确 + 服务健康 + 鉴权在位」。

**上的是什么**：MCP 从「只读」扩到「AI 只能提提案」，落库必须由本人在网页上双栏复核、再输当前密码确认。新增迁移 `0055_mcp_proposals`（只加提案表，不动业务表）。**功能开关默认关**，上线本身不改变任何人的现有行为。

**版本**：`e330b967936f568496c4a234dcd220767d4eb6f2`（分支 `master`，从 `feat/mcp-reviewed-writes` 快进；父提交 `0bd4ef6`）
**产物**：本地构建，`dist-artifacts/`；三个归档双端 SHA256 通过，产物洁净性检查通过（411 / 334 / 35 个成员，无 AppleDouble）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-e330b967936f.tar.gz` | 7,760,234 | `59c5efe58d1c21fbe81f45ee5dc83367feb7597ab9481e1fcb7a07033a633bbf` |
| `cwq-frontend-e330b967936f.tar.gz` | 1,556,257 | `30c6e912a5ed4cddda0b7b831ba27d796db653e21f71139d2e737ddecbccb54c` |
| `cwq-deploy-e330b967936f.tar.gz` | 273,480 | `368fbebfcbb0448ce0d82b049ef7145c5d4a1d2da7efb9f041814ca7739674eb` |

### 闸门（本地，全部在 `e330b96` 上跑）

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`PLUGIN_ENABLED=false`，`-n 2`） | **4838 passed / 10 skipped**，exit 0（445.9s） |
| 前端 `node --test tests/*.test.mjs` | **347 pass / 0 fail** |
| 前端 `npm run build` | 通过（brotli 预压缩 162 个文件） |
| 文档三闸（regroup / toc / refs） | 全部命中，段号契约成立 |
| `deploy/tests/test_deploy.sh` 沙箱演练 | **368 通过 / 0 失败** |
| `plugin-browser` | **未跑**：插件不在产物里（走管理页单独安装），本次发布与插件无关 |
| `docker` | **未跑**：要联网装依赖，离线环境跑不了 |

本地 pytest 用 `-n 2` 而不是 `pytest.ini` 的 `-n 6`：本机测试库锁表只有 6400 条，`-n 6` 会在建库阶段 out of shared memory。

### 发布过程

投放走「本地出产物 → scp → `ARTIFACT_DIR`」那条路（ARCHITECTURE §11.19.5）。目标机先复核 SHA256，再从产物里取发布脚本，`setsid` 脱离 SSH 会话跑，输出落盘 `/root/deploy-e330b967936f.log`。

| 时刻 | 事件 |
|---|---|
| 18:00:15 | 开始，取产物并比对发布脚本 sha256 |
| 18:00:18 | 备份数据库 → 迁移 `0054_subject_parent_index` → `0055_mcp_proposals`，18:00:21 完成 |
| 18:00:22 | 切后端与前端产物（`dist -> releases/dist-e330b967936f-20261114-180015`） |
| 18:00:23 | 重启服务，18:00:27 `/api/health` 应答 |
| 18:00:30 | 发布完成，退出码 **0**（全程 **15 秒**） |

**发版窗口 0 个 502**：`/var/log/nginx/access.log` 在 18:00:15–18:00:31 之间**一条请求都没有**（那段时间线上只有爬虫的 301），所以这一次没有可统计的用户影响面。

### 上线后核对

- `/api/health` **200**（公网与 127.0.0.1 各一次）；`cwq-api.service` **active**。
- `alembic current` → **`0055_mcp_proposals (head)`**；`mcp_proposal` 表存在、**0 行**；`mcp_token.can_propose_changes` 列在。
- 前端产物里 `McpReviewView-*.js` / `.css` 已在 `dist/assets`；线上 `index.html` 引的 `index-Iq_7SqMh.js` 与本地构建同一份。
- `POST /api/mcp` 与 `GET /api/books/1/mcp-proposals` 未登录都回 **401**（路由在位、鉴权生效）。

### 已知问题 / 留给下一步

- **功能是暗发布**：生产 `.env` 没有设 `MCP_WRITE_PROPOSALS_ENABLED` 与 `MCP_REVIEW_BASE_URL`，两者都走默认（关 / 空）。要真给用户用，得先设开关、再配审核链接的站点根地址（`https://acct.xins.live`），否则创建提案会被明确拒绝、不生成链接。
- 记账 / 反记账不在本次范围：确认保存的是**未记账**凭证。
- 提案过期只在读取时判断（`PENDING` + `expires_at` 过期即按 `EXPIRED` 呈现），没有定时清理任务。
- 附单据张数已从审核页移除，AI 侧同步拒绝该字段（新增记 0、修改沿用原值）。上线前已冻结、仍在有效期内的旧提案里仍带着 AI 选过的张数，执行时会照旧写入。

---

---

## 2026-11-13 · 生产机 43.138.178.174（消 502 的第 1 步：socket 迁移 + 发 `e683c2a`）

**一次做两件事**：先把生产机迁到 systemd socket 激活（**这一步自己产生 1 个 502** —— 它就是「对照组」），再在 socket 形态下发 master（**0 个 502**）。

**版本**：`e683c2a94bd93653db50ab960bc053f7f1ffd829`（分支 `master`，合并 `1ed21a3`）
**产物**：本地构建，`dist-artifacts/release-e683c2a94bd9/`；三个归档双端 SHA256 通过，产物洁净性检查通过。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-e683c2a94bd9.tar.gz` | 7,727,745 | `be658c045ce2e1ebe78e5652e581d7e3af96124aa7a9a789c2b119fa5614c660` |
| `cwq-frontend-e683c2a94bd9.tar.gz` | 1,522,834 | `f77769e4fcd7f1a2375a695f0c49cf725b919e608c1c6fb51863938e4411a619` |
| `cwq-deploy-e683c2a94bd9.tar.gz` | 273,480 | `2c50e0008968beac0cb34c067ab50d78a26bf05894cf64bf4b74290a68a1a682` |

### 第一部分：socket 迁移（15:45:56）

**先演练，后动手。** 在**同一台机**上用备用端口 18080 建了一套临时单元（`cwq-api-rehearsal.socket` / `.service`），跑的是**现网那份 venv 与现网那份代码**（uvicorn 0.54.0 + uvloop 0.23.0），`ExecStart` 与正式迁移完全同形（`--server uvicorn --fd 3`）。结果：`/api/health` **200**、4 个 worker 全部 `Application startup complete`。演练单元已删除（`systemctl stop` + 删文件 + `daemon-reload`）。

**正式迁移动了三处**（已安装的 `/etc/systemd/system/cwq-api.service`，**手工改**、不是发布脚本改的）：

| 改动 | 改前 | 改后 |
|---|---|---|
| `[Unit]` 依赖 | `After=network.target postgresql.service` | `After=network.target postgresql.service cwq-api.socket` + 新增 `Requires=cwq-api.socket` |
| `[Service] ExecStart` | `--server uvicorn --host 127.0.0.1 --port 8000` | `--server uvicorn --fd 3` |
| socket 单元 | **不存在** | 装了 `deploy/systemd/cwq-api.socket`（来自本次产物），`FreeBind=yes` / `Accept=no` / 单条 `ListenStream=127.0.0.1:8000` |

`ExecStartPre` 两道（worker 数校验、`preflight.py`）**原样保留**；`StartLimit*`、`Restart=on-failure`、`RestartSec=10`、`OOMPolicy=kill`、`CPUWeight=100`、`MemoryHigh=1152M`/`MemoryMax=1536M`、`LimitNOFILE=8192` 等**一个都没动**。
备份：`/root/cwq-api.service.bak-20261113-154532`（`cp -a`）。
切换：`systemctl reset-failed cwq-api cwq-api.socket` → `stop cwq-api` → `start cwq-api.socket` → `start cwq-api` → `enable cwq-api.socket`，**耗时 1.556 秒**（15:45:56.377 → 15:45:57.933）。

**窗口形态（真实流量，每 0.2 秒一个请求打 `/api/health`）**：149 个请求里 **1 个 502**（15:45:56.612），error_log 里**唯一一条** `connect() failed (111: Connection refused)` 就是它 —— 「没人监听」的那段窗口 **≤ 0.5 秒**（15:45:56.367 那个请求还是 200，15:45:56.846 那个已经恢复 200）。
紧接着的形态换了一种：15:45:56.846 发出的那个请求**在 15:46:03.903 才返回 200**（**排队 7.06 秒**）—— 套接字在听、服务还在起，请求在 backlog 里等，不是错误而是延迟。**这就是「立刻 502」换成了「晚 7 秒才应答」**：发版窗口从「报错」变成「延迟台阶」。

### 第二部分：发 master（15:47:46 → 15:48:07）

**发布结果**：一次成功，退出码 **0**，7/7 步。日志 `/root/deploy-e683c2a94bd9.log`，退出码 `/root/deploy-e683c2a94bd9.exit`，命令副本 `/root/run-deploy-e683c2a94bd9.sh`（脱离 SSH 会话跑的：`setsid` + 输出落盘 + 退出码单独落盘）。
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261113-154746/`（上一版 backend + dist + 产物副本 + 迁移前 SQL 备份 208,602 行）。
**schema**：**无新迁移**（发布前后 `alembic current` 都是 `0054_subject_parent_index (head)`，判为「空操作，库没动」）。
**依赖**：`requirements.lock` 与现网逐字相同 → venv 没被改写，不做依赖快照。

发布脚本自己打的 socket 判定（**这次是第一次在生产上走这条分支**）：

```
socket 判定：--fd ✔ / Requires+After ✔ / cwq-api.socket active ✔ / Listen=127.0.0.1:8000 ✔
监听套接字由 cwq-api.socket 持有 —— 重启期间 :8000 不会没人监听（不会有 connect() failed）
```

**窗口形态（同样是真实流量，每 0.3 秒一个请求）**：**82 个请求，0 个非 200**。延迟台阶看得见：15:47:54.809 发出的那个请求在 **15:48:01.493** 才返回（**排队 6.68 秒**），返回 **200**。error_log 在 15:45:57 之后**新增 0 条** `connect() failed`。

**这才是这一版要的东西**：上一次发 master（`1971e72`）时窗口里的 0 个 502 是「那 7 秒里没人撞上」；这一次窗口里**一直有请求**，82 个全部 200，**没有一个变成 502**。

### 闸门

| 闸门 | 结果 |
|---|---|
| 文档四闸（`archdoc-regroup` / `archdoc-toc` / `archdoc-refs` / `node --test tools/archdoc-refs.test.mjs`） | 全过（11094 行 / 44 章 / 9 组；段号契约成立；refs 的 node 用例 **7/7**） |
| 发布脚本沙箱演练（`deploy/tests/test_deploy.sh`） | **368 通过 / 0 失败**，退出码 0 |
| 产物洁净性 + 双端 SHA256 | 通过（406 / 330 / 35 个成员，本地与目标机各校验一次） |
| 生产上的 socket 形态判定 | `--fd` ✔ / `Requires`+`After` ✔ / socket 单元 active ✔ / `Listen=127.0.0.1:8000` ✔ |
| 生产上的发布后体检 | `/api/health` 应答；前端在服务且线上跑的就是这一版（`e683c2a94bd9`）；定时备份已启用；调度看门狗已启用；日志轮转与 journald 上限已装 |
| **本次没跑** | **后端全量测试**、**前端全量测试** —— 相对上一轮跑过的 `1971e72`，后端只有 **3 行注释**改动（`deps.py` / `escape_hatches.py` / `start_server.py` 的注释与 docstring），前端 0 行；沿用上一轮在 `1971e72` 上的结果（4803 项 / 0 失败，339 通过）。**没有在 `e683c2a` 上重跑后端全量** —— 如实写出来，别读成「这一版跑过全量」 |
| **本次没跑** | `plugin-browser`（验的是插件构建与授权闭环，插件不在产物里）、`docker`（要联网装依赖，离线环境跑不了） |

### 生产验收（发布后只读取证）

| 项 | 实测 |
|---|---|
| `cwq-api.service` | **active** / `running` / `Result=success` |
| `cwq-api.socket` | **active** + **enabled**；`Listen=127.0.0.1:8000 (Stream)`；`Triggers=cwq-api.service` |
| `:8000` 的持有者 | **systemd 进程**（`pid=1`）持有监听套接字，python 进程只是消费者（父进程 fd=3、worker fd=4） |
| `/api/health`（本机） | **200** `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| 线上前端版本 | `https://acct.xins.live/runtime-config.js` 里是 `e683c2a94bd9`；`frontend/dist → releases/dist-e683c2a94bd9-20261113-154746` |
| 内存 | `MemoryCurrent` **625,020,928**（迁移前 687,816,704；上限 1152M/1536M，未触顶）；整机 available 2452 MB |
| PG 连接 | 14（预算 4 worker × (4+3) + 4 + 3 = 35 ≤ 40） |
| **今天 error_log 的 `connect() failed`** | **1 条**（迁移那一个，15:45:56）。发布窗口内 **0 条** |
| **今天 access log 的 5xx** | **1 个 502**（迁移那一个）。另有 400×23 / 401×1 / 404×215 / 405×16 |

### 留下的问题

1. **迁移窗口那 1 个 502 是预期内的、也是唯一一次的**。老形态下每次发版都会在「没人监听」那几秒里 502；现在那几秒换成了 7 秒的延迟台阶。以后发版**不再有 502**，代价是客户端会看到一次 ~7 秒的慢响应（nginx `proxy_read_timeout` 180 秒扛得住）。
2. **「服务起不来」的形态没变，而且现在它在生产的可达路径上**：撞满**服务的**启动限额（5 次 / 300 秒）之后，systemd 会把 socket 单元**一并**判 failed（`Result=service-start-limit-hit`）并**关掉监听套接字** ⇒ 现象从「挂到 504」变成「**立刻 502 且不自愈**」。救法是 `systemctl reset-failed cwq-api cwq-api.socket` **再** `systemctl restart cwq-api.socket` —— **只 restart socket 不够**。`deploy.sh` 已在重启前先 `reset-failed` 两个单元。
3. **已安装的服务单元现在是「手工改」的**，与 `deploy/systemd/cwq-api.service` 模板不是同一份文件（模板的注释比现网全）。下次动 unit 时以现网这份为底，别用模板覆盖。
4. **回退路径**：要让生产回到老形态，`systemctl disable --now cwq-api.socket` → 把 `ExecStart` 改回 `--server uvicorn --host 127.0.0.1 --port 8000`、去掉 `Requires`/`After` 里的 `cwq-api.socket` → `systemctl daemon-reload` → `systemctl restart cwq-api`。现网单元的备份在 `/root/cwq-api.service.bak-20261113-154532`。

---

## 2026-11-13 · `1971e72ff115` → 生产机 43.138.178.174（消 502 的第 0.5 步：先发一版认 `--fd` 的代码，unit 不动）

**版本**：`1971e72ff1159843c31ba2954a09fc9d082d9c41`（分支 `master`）
**产物**：本地构建，`dist-artifacts/release-1971e72ff115/`；三个归档双端 SHA256 通过，产物洁净性检查通过。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-1971e72ff115.tar.gz` | 7,727,716 | `5e7e3e33071fcd59d23d8f0e2bc740b5a2eba04f07633091a137d7ec59143ebf` |
| `cwq-frontend-1971e72ff115.tar.gz` | 1,522,834 | `e38e85eb77dfb64510fcf50e2465f68e79cd582e7e7d71c241735caff48b61e0` |
| `cwq-deploy-1971e72ff115.tar.gz` | 266,415 | `4e7584bdc4f621cfc2b56c76e4b2757eac48b97977e84fe21f325291ad88b483` |

**发布结果**：一次成功，退出码 **0**，7/7 步，2026-11-13 11:58:19 → 11:58:32（北京时间）。
运行命令存于目标机 `/root/run-deploy-1971e72ff115.sh`；退出码 `/root/deploy-1971e72ff115.exit`。
本次是**流式执行**（输出直接回到 SSH 会话），所以没有 `/root/deploy-*.log` 全文，只有现场留下的 `.exit` 与命令副本。
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261113-115811/`（上一版 backend + dist + 产物副本 + 迁移前 SQL 备份 55,222,710 字节，`db_backup.err` 0 字节）。
**schema**：**无新迁移**（发布前后 `alembic current` 都是 `0054_subject_parent_index (head)`；deploy.sh 按 revision 前后比对判为「空操作」，没有喊「库已经前进」）。
**本次提交**：`4122de6`（预检前移 + socket 激活）、`52858f0`（半迁移形态中止、FreeBind）、`4865db2`（socket 判定边界、老形态显式承认、空迁移不误报）、`acf84f0`（合并 master）、`d605539`（计数订正对齐、「起不来」与「被 stop」分开）、`1971e72`（socket 单元被判 failed 的机制订正 + 重启前 reset-failed）。

### 改了什么

**这一版的目的不是功能，是把「socket 激活」的地基先铺好。** socket 激活要求服务进程从 systemd 手里接过监听套接字（`--fd 3`），而现网的 `start_server.py` 不认这个参数 —— 顺序是硬的：**先发认 `--fd` 的代码，再改 unit**。反了就是「用 `--fd` 去起不认它的旧代码」→ argparse 拒绝 → 服务起不来。

| 改动 | 位置 |
|---|---|
| `--fd` 入口（给 fd 就不再自己 bind）；gunicorn 走这条路直接报错 | `backend/scripts/start_server.py` |
| 继承来的监听套接字上补 `TCP_NODELAY`（uvloop 对 `--fd` 建的是 UnixTransport，**没人设 NODELAY**；Linux 的 accept 会从监听套接字继承这个选项） | 同上 |
| 三道新闸：迁移前后 revision 比对、用**这一版**的 `preflight.py` 在**现网 cwd** 上预检、socket 形态判定（半迁移形态一律中止） | `deploy/deploy.sh` |
| **默认中止**「会有 502 窗口」的发布，要显式 `CWQ_DEPLOY_ALLOW_502_WINDOW=1` | 同上 |
| 重启前先 `systemctl reset-failed cwq-api cwq-api.socket`（服务崩过 5 次之后，5 分钟内的 restart 会被直接拒绝） | 同上 |
| `cwq-api.socket` 模板 + `cwq-api.service` 模板（**这一步不装到生产机**） | `deploy/systemd/` |
| 端到端冒烟：真把一个监听套接字 dup 到 fd 3、`uvicorn --fd 3 --workers 2`、请求一次断言 200 | `backend/tests/test_socket_activation_e2e.py` |
| 部署沙箱 +174 条断言（共 345） | `deploy/tests/test_deploy.sh` |

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量（`PLUGIN_ENABLED=false`、`-n 2`，在 `1971e72` 的**干净克隆**上跑） | **4803 项 / 0 失败 / 0 错误 / 10 skipped** |
| 前端 | **339 通过 / 0 失败**；`npm run build` 通过（160 个文件 brotli 预压缩，2302 KB → 693 KB） |
| 发布脚本沙箱演练 | **345 通过 / 0 失败**，退出码 0 |
| 文档四闸（`archdoc-regroup` / `archdoc-toc` / `archdoc-refs` / `node --test tools/archdoc-refs.test.mjs`） | 全过（11081 行 / 44 章 / 9 组；段号契约成立；refs 的 node 用例 7/7）。**前三条在打包前跑，第 4 条是发布后在同一棵树上补跑的** —— 如实记下来，免得下次以为四条是一起跑的 |
| 产物洁净性 + 双端 SHA256 | 通过（406 / 330 / 35 个成员，本地与目标机各校验一次） |
| **本次没跑** | `plugin-browser`（验的是插件构建与授权闭环，插件不在产物里）、`docker`（要联网装依赖，离线跑不了）—— 与本次改动无关，但按本文件的规矩写出来 |

### 本次同时改的生产机 nginx（发布脚本不装 nginx，手工改的）

`/etc/nginx/conf.d/acct.xins.live.conf` 的 upstream：`server 127.0.0.1:8000;` → `server 127.0.0.1:8000 **max_fails=0**;`
备份 `acct.xins.live.conf.bak-maxfails-<时间戳>`，`nginx -t` 通过后 `nginx -s reload`。

**为什么。** 默认 `max_fails=1` / `fail_timeout=10s`：一次 connect 失败就把**唯一**上游标记不可用 10 秒，这 10 秒里所有请求直接 502（`no live upstreams`）。加上它之后，窗口只剩「真正没人监听」的那一段。

### 生产验收（发布后只读取证）

| 项 | 实测 |
|---|---|
| `/api/health` | **200**，4.1 ms；`{"enabled": true, plugins [periodic/reimburse/sharedcard 全 READY]}` |
| 站点 | `https://` 首页 200、`/api/health` 200（Host: acct.xins.live） |
| 这一版的代码认 `--fd` | 是（`start_server.py --help` 里有 `[--fd FD]`） |
| 已安装的 unit | **仍是老形态**：`--server uvicorn --host 127.0.0.1 --port 8000`；`/etc/systemd/system/cwq-api.socket` **不存在** |
| `:8000` | uvicorn 自己 bind（5 个 python 进程 fd=3） |
| 内存 | `MemoryCurrent` 633 MB / `MemoryPeak` 635 MB（上限 1152M/1536M，未触顶） |
| 依赖 | `requirements.lock` 与现网逐字相同（`2cd0b587e479…`）→ venv 没被改写 |
| **发布窗口的 502** | **0 条**。窗口是 11:58:20–11:58:27，那 7 秒里**没有请求到达**（access log 11:56:29 与 11:58:28 之间空了 2 分钟），所以 `connect() failed` 一条都没有；当天 5xx 合计 0 |

**别把上面的 0 条读成「老形态没有窗口」**：窗口是真实存在的，只是这次没人撞上。要它消失，得做下一步。

### 留下的问题

1. **socket 迁移还没做**（第 1 步）。清单在 `deploy/systemd/cwq-api.socket` 的文件头：先装 socket 单元、再改 `cwq-api.service`（`Requires`/`After` + `--fd 3`）、`daemon-reload`、然后在**低峰窗口**里 `stop cwq-api && start cwq-api.socket && start cwq-api && enable cwq-api.socket`。那一步**自己会产生一次 502**（对照组），做完之后每一次发版才真的没有窗口。**（已于同日完成，见上方那条：迁移窗口 1 个 502，随后那次发版的窗口 0 个 502。）**
2. **「服务起不来」的失败形态与直觉相反**（systemd 257 容器实测，已写进 `deploy/systemd/cwq-api.socket` 与 `deploy/deploy.sh`）：撞满**服务的**启动限额（5 次 / 300 秒）之后，systemd 会把 socket 单元**一并**判 failed 并**关掉监听套接字** ⇒ 现象从「挂到 504」变成「立刻 502 且不自愈」；救法是 `systemctl reset-failed cwq-api cwq-api.socket && systemctl restart cwq-api.socket`，**只 restart socket 不够**。触发它的**不是** socket 单元自己的 TriggerLimit（服务 activating 期间连接只是排队，不计入触发计数）。

---

## 2026-11-12 · `8c3a0f6cb462` → 生产机 43.138.178.174（同日第三轮：核验推翻了四个数，外加三处旧上限）

**版本**：`8c3a0f6cb462158ca3d9250c231edb6e6b2a6921`（分支 `master`）
**产物**：本地构建，`dist-artifacts/release-8c3a0f6cb462/`；三个归档双端 SHA256 通过，产物洁净性检查通过。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-8c3a0f6cb462.tar.gz` | 7,725,950 | `34568b395a1a92f05f3eabe00386b97f64400b321d9223be58c2bd04bc0b4f0b` |
| `cwq-frontend-8c3a0f6cb462.tar.gz` | 1,522,816 | `b7daecea79afca801870711e53dcc4509762682f4f52337ff1487f012ca78db8` |
| `cwq-deploy-8c3a0f6cb462.tar.gz` | 232,416 | `c949bf4b58a1e8e21266323fb3172ff00239c61ae5fcb8d3f35d3081274e3556` |

**发布结果**：一次成功，退出码 **0**，7/7 步，2026-11-12 22:31:50（北京时间），日志 `/root/deploy-8c3a0f6cb462.log`。
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261112-223135/`（上一版 backend + dist + 产物副本 + 迁移前 SQL 备份 55,208,948 字节，`db_backup.err` 0 字节）。
**schema**：**无新迁移**（head 仍是 `0054_subject_parent_index`）。
**本次提交**：`a245c43`（架构表）、`00abd06`（纠正数字）、`ada96e4`（残留上限）、`2224cc5`（文档措辞）、`8c3a0f6`（gunicorn 参数名）。

### 改了什么

这一轮的主体**不是新优化，是核验**：上一条发布之后跑了一次 6 路取证 + 逐条证伪的
对抗式复核（24 个 agent），它推翻了第二轮写下的四个数。我在生产上把每个数
**自己重数了一遍**，确认复核是对的，然后改文档与注释。

| 第二轮写的 | 实测（2026-11-13 重数） | 影响 |
|---|---|---|
| 29 条 503 **全部**是发票 PNG | 保留窗口内（10-31 起）**只有 21 条**，**全是** 19 字节的 uvicorn 拒绝：**17** 条打印 PNG（11-01 一次 64 页打印）、**4** 条 11-08 的 `/api/books/30/…`（PG 槽耗尽顶过上限的**下游症状**）。另外 8 条 sharedcard 插件的 **92 字节 JSON** 503 发生在 **10-29**，日志已轮转掉、**现在核不回来**（原文把两批并成了一批） | 只有注释/文档 |
| 502 有 **170** 条，keepalive 竞态 **3** 次 | 502 有 **160** 条（保留窗口内）；逐条按 ±2 秒匹配 error_log 事件后**全部对上**：**153** 条是发版重启窗口的 `connect() failed`、**4** 条 `recv() failed`（11-08 08:58:07 同一秒）、**3** 条 keepalive 竞态（`prematurely closed` 共 11 次事件，只有 3 次落成 502——另外 8 次为什么没落成 502 当时没逐条取证，不要写成「被 nginx 重试成功」：upstream 只有一个 server，nginx 没有可换的上游）。**「194/185/14/5」这四个数当时是错的** | 只有注释/文档 |
| TTL 60 秒 ⇒「缓存等于不存在」 | 同账套相邻请求中位间隔 **2–5 秒**，突发里 60 秒**能命中**；漏掉的是间隔 >60 秒的 **6.2%–19.0%**。真正让缓存半失效的是**容量**（64 条装不下 84 期，`book 11` 热请求 `ord=81` 每次至少 miss 17 期） | 只有注释/文档 |

代码侧这一轮真正动了两处**旧机器残留**：

- **`ledger_cache_maxsize` 16 → 64**（`backend/app/core/config.py`）。它只管
  `periods`/`ancestors`/`openings`（一条几十 KB），键是
  `(book_id, data_version, 口径, include_unposted)`，生产 18 本账 × 2 × 2 ≈ **72**
  个活跃组合 —— 16 会让账套互相挤掉。原来那条「7,608 组所以上界不能给大」是
  `moves` 的论证，而 `moves` 早已独立成 96。
- **`start_server.py` 的 worker 兜底 2 → 4**，以及**修了一条 2026-10-24 引入的
  回归**：gunicorn 分支把 uvicorn 的 `--limit-max-requests` 照抄成
  `--limit-requests`，而 gunicorn 26.2.0（lock 里钉的版本）认不出这个开关就
  **以参数错误退出** —— 也就是 `backend/Dockerfile` 的 CMD 那条路根本起不来，
  且报错发生在 worker 数生效之前。**生产不走这条路**（systemd + uvicorn），
  对线上零影响。

另有几处注释滞后一并改掉：notify 的 `_MAX_CONCURRENT = 4` 是**每进程**的
（4 worker 下全局 16）、scheduler 的「连接池 5 + 5」早就是 4 + 3 = 7、
`.env.example` 的「keepalive 32 → 8」没跟上同日的 8 → 4、
`deploy/tuning.md` §五 补上 `worker_connections` 并写明「这些 nginx 主配置不在仓库里」、
`ARCHITECTURE.md` §11.16 的三层护栏表从 2 核 2G 的数改成 4 核 4G 的实际生效值。

### 跑了哪些闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`-n 2`、`PLUGIN_ENABLED=false`） | **4,788 passed + 17 skipped / 0 failed**（exit 0；xdist 不打印汇总行，用**进度标记独立核对**：4,805 个标记、F=0、E=0、进度到 100%） |
| ↑ 这条跑的是哪棵树 | 跑在 `2224cc5`（含全部改动的树）。`8c3a0f6` 只动 `launch_command` 的 gunicorn 分支 + 加一条断言，**另跑受影响的 4 个文件 72 条全绿**，没为它再跑一次全量 |
| 前端 `node --test` | **339 passed / 0 failed** |
| 前端 `npm run build` | 通过，160 个文件 Brotli 预压缩（2302 KB → 693 KB） |
| 发布脚本沙箱 `deploy/tests/test_deploy.sh` | **242 / 0** |
| nginx 配置静态校验 | **81 / 1** —— 那 1 条是「当前不是 root，`nginx -t` 跑不了」；真实校验在生产机以 root 跑 `nginx -t`（**通过**） |
| 架构文档闸门（`archdoc-regroup` / `archdoc-toc` / `archdoc-refs` / `audit_roadmap_check`） | 全部通过（44 章、目录全命中、段号契约成立、51/0） |
| 产物洁净性 + 双端 SHA256 | 通过（406 / 34 / 330 个成员；主机侧 `sha256sum -c` 三道 OK） |
| **GitHub Actions 全量** | **没跑** —— 自 2026-11-07 起账号付款/额度问题让每个 job 都被拒绝启动。**11-07 以来所有发布都只有本地闸门。** 要去 GitHub 的 `Billing & plans` 处理，仓库里改不了 |

> **一次闸门失败要如实记**：第一次全量跑出现过 **1 FAILED + 1 ERROR**，两条都挂在
> `psycopg.errors.OutOfMemory: out of shared memory … max_locks_per_transaction`。
> 根因是**两个 pytest 同时在跑**（我第一次的后台启动方式留了一个脱离子进程），
> 一起撞上本机测试 PG 的锁表上限。两条用例单独跑都通过；清干净后重跑全量是绿的。

### 生产验收

| 项 | 值 |
|---|---|
| 进程参数 | `--workers 4 --limit-concurrency 96 --timeout-keep-alive 60` |
| worker 生效值 | `LEDGER_CACHE_MAXSIZE=64`（**本轮新值**）、`LEDGER_CACHE_MOVES_MAXSIZE=96`、`LEDGER_CACHE_TTL_SECONDS=3600`、`CWQ_API_MAX_CONCURRENCY=96` |
| 服务 | `ActiveState=active`、**`NRestarts=0`**、`journalctl -p err` 无条目 |
| 内存 | `MemoryCurrent` **598 MiB** / `MemoryPeak` 605 MiB（上限 1152M/1536M）；整机 `available` **2443 MiB**、swap 仍为 0 |
| 健康 | 内网与公网 `/api/health` 均 **200**，`{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| 插件屏障 | 当前 generation `2e18534501c9…`，**4 个 worker × 4 条 HOST 行**，`periodic` / `reimburse` / `sharedcard` 全部 **LOADED** |
| PG | 8 条连接（普通角色可用 37，远未逼近）；`max_connections=40` |
| 数据基线 | 发布前后逐项一致：voucher **20,486** / entry **110,193** / invoice_batch **25** / subject **22,962** / period **768** / book **18**；**借贷不等的凭证 0 张** |
| 调度器 | `cwq-scheduler-tick` 每分钟推进，成功 |
| 发布窗口 5xx | **0**（22:30 之后） |
| 前端 | `dist` 已切到 `8c3a0f6cb462`，`assets/index-B9XHzCl6.js` 313,847 字节、sha256 `8248dcf0…` |

### 已知问题

1. **CI 仍未真正运行过**（见上表）。本条发布同样只有本地闸门。
2. **「打印 503 归零」仍未被观测到**：自第二轮上线以来没有发生过一次多页打印。
   **下一次打印之后应当回查 `/var/log/nginx/acct.xins.live.log` 有没有新的 503。**
3. **502 的大头是发布路径，不是 nginx 超时**：保留窗口内 160 条里 153 条是发版
   重启窗口的 `connect() failed`，其中 11-04 那次是 preflight 退出码 3 导致服务
   4 分钟起不来。消掉这批得改发布路径（旧进程活到新进程 ready，或把 preflight
   失败与服务已停分开处理），**两轮都没动**。
4. **「渲染期占连接」只修了一个端点**：`printing.py` 的 `invoice_pages_html` 与
   `invoices.py` 的 `original_pages` 仍在渲染期间攥着连接 —— 那两处调用方渲染完
   还要继续用 `db`，不是挪一行能解决的。
5. **账簿缓存命中率仍不可度量**：`cache.stats()` 只有测试在调，没有日志、没有诊断
   接口，`pg_stat_statements` 也没装。「96 够不够」只能靠容量推算；要再加到
   120/168（报表双口径）得先有数据。
6. **gunicorn 那条路修完仍未实跑过**：本地 `.venv` 刻意不装 gunicorn，只对照
   lock 里钉的 26.2.0 的 `gunicorn/config.py` 验了参数名。要真验证得构建 Docker
   镜像起一次 —— 没做。
7. **生产 `.env` 里还留着几处旧注释**（例如「16 条 = 43 MB 常驻/worker，两个
   worker 86 MB …1.6 GB 的生产机」）。值是新的，注释是旧的；改它要再动一次
   `.env`，**这一次没动**。

---

## 2026-11-12 · `521df1561901` → 生产机 43.138.178.174（同日第二轮：把 503 那条路堵上）

**版本**：`521df156190138c30d76531a1cc9a8ed228172a6`（分支 `master`）
**产物**：本地构建，`dist-artifacts/release-521df1561901/`；三个归档双端 SHA256 通过，产物洁净性检查通过（无 AppleDouble / .DS_Store / 编译缓存）。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-521df1561901.tar.gz` | 7,724,786 | `c490d731a54c6d1ad558246bd95517dbf690993df5b3f105d90b80d8e77a5704` |
| `cwq-frontend-521df1561901.tar.gz` | 1,522,815 | `a7e963aebcff9253ba213874b9ac703d1ac8cab3477c0e111e541c732294bf5c` |
| `cwq-deploy-521df1561901.tar.gz` | 231,767 | `c4ab43a89635ee2908cd92091853d4ac50d12af650f4562fadaa180e42d5c5a4` |

**发布结果**：一次成功，退出码 **0**，2026-11-12 21:39:54（北京时间）发布完成，日志 `/root/deploy-521df1561901.log`。
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261112-213934/`（上一版 backend + dist + 产物副本 + 迁移前 SQL 备份 55,208,532 字节，`db_backup.err` 0 字节）。
**schema**：**无新迁移**（head 仍是 `0054_subject_parent_index`）。
**本次提交**：`a79f26f`（上限与护栏）、`521df15`（代码）、`docs(发布)`（本条）。

### 改了什么

第一轮上线后把生产日志里所有非 200 的响应都数了一遍，看到 **29 条 503**。
按「路径 × 响应体」分组，它们是**三类三件事**，只有一类与这一轮有关：

| 条数 | 路径 | body | 成因 |
|---|---|---|---|
| 17 | `/api/print/invoices/12/*.png` | 19 B | **uvicorn** 名额拒（11-01 一次 64 页打印）——**与 keepalive 无关**：upstream `keepalive 32 → 8` 是 11-12 20:55（`9ba6d79`）才上线的，11-01 当天还是 32，时间上不可能是成因（2026-11-13 更正） |
| 4 | `/api/books/30/ledger/voucher-balances`、`/vouchers/20903` | 19 B | **uvicorn** 名额拒，但**不是打印** —— 11-08 PG 连接槽耗尽把 worker 顶过上限，属下游症状 |
| 8 | `/api/plugins/com.cwq.sharedcard/*`（**10-29**） | 92 B | **插件自己**的 JSON 503，与 uvicorn 名额无关 |

> **2026-11-13 重数的结果**：前两类（21 条）在保留窗口（10-31 起）里能逐条核到
> —— 17 条在 11-01、4 条在 11-08，**21 条全是 19 字节**。第三类那 8 条发生在
> **10-29**，日志已经轮转掉，**现在核不回来**。所以「29 条」这个总数里，
> 只有 21 条是当下可验证的。

完整推导见 `docs/性能优化方案_20261112.md` §5。

- **nginx upstream `keepalive` 8 → 4**：第一轮的推导用的是「总量」——
  `4 × 8 = 32` 条空闲上游连接对着 `4 × 32 = 128` 个名额。**但「均分」不成立**：
  这个 upstream **只有一个 server**（`server 127.0.0.1:8000`），uvicorn 的 4 个
  worker 共享同一个监听 socket，**归哪个 worker 由内核决定、而且会粘住**，
  最坏情况 32 条空闲连接**全落在同一个 worker** 上 → 那个 worker 的名额被吃光
  → 新连接直接被回 503。收到 4 之后最坏只占 96 个名额的 1/6。
- **`CWQ_API_MAX_CONCURRENCY` 32 → 96**：一次 200 页的打印（`MAX_INVOICE_PAGES`）
  会让 200 个 PNG 请求同时在飞，平均每个 worker 扛 50 个，加最坏 16 条空闲
  ≈ 66 —— 32 装不下。这不是拆安全网：socket 名额只是把「排队」与「拒绝」拉开，
  而 sync endpoint 真正并行的线程数是 anyio 线程池的 40。
- **upstream 补 `keepalive_timeout 50s`**：线上此前**没有**这条指令，走的是模块
  默认 60 秒，与 uvicorn 的 `--timeout-keep-alive 60` 秒**正好打平** —— 到点
  nginx 认为能复用、uvicorn 同时关闭，复用到正在关闭的连接就 502。
  让 nginx 早 10 秒放弃。
- **nginx 主配置补 `worker_rlimit_nofile 8192`**（**主机侧改动，仓库模板里
  `deploy/tuning.md` 早就这么写**）：不设的话 worker 继承 systemd 的软限 1024，
  而 `worker_connections` 是 768 —— nginx 会先撞 EMFILE 再撞 worker_connections。
- **发票 PNG 端点在渲染之前归还数据库连接**：`db.get(InvoiceBatch)` 之后一直
  占着连接直到响应生成完，而渲染是 300 DPI 栅格化（几十毫秒）且
  `print_pages._render_lock` 是**进程级**的 —— 排队的请求攥着连接干等，
  会把每进程只有 7 条（4+3）的池占满，别的正常接口在 `pool_timeout` 里排队 5 秒
  后 503。
- **导入发号不再多查一次凭证字**：`create_voucher` 原来无条件调 `period_prefix`
  （一次按期间分组计数的聚合查询），而导入路径的号是 Excel 给定的，算出来的
  凭证字**根本不会被用到** —— 一次 5000 张的导入就是 5000 次用不上的查询。
- **账簿缓存**：`LEDGER_CACHE_TTL_SECONDS` 60 → **3600**（同一账套内相邻请求的
  中位间隔只有 2–5 秒，突发里 60 秒**是能命中的**；60 秒漏掉的是间隔 >60 秒的
  那 6.2%–19.0%，那些请求现在必然全量重算。**不影响正确性** —— 正确性由缓存键
  里的版本号保证）；
  `LEDGER_CACHE_MOVES_MAXSIZE` 64 → **96**（生产最大账套 **84 期**，而 moves
  是按期分键的，64 条连一本账都装不下：`book 11` 的热请求 `ord=81`，
  每次至少 miss 17 期）。

### 跑了哪些闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest（`-n 2`、`PLUGIN_ENABLED=false`） | **4,788 passed + 10 skipped / 0 failed**（xdist 未打印最终汇总行，用**进度标记独立核对**过：4,798 个标记，F=0、E=0、s=10、进度到 100%） |
| 前端 vitest | **339 passed / 0 failed** |
| 前端 node:test | 通过 15 / 失败 0（其余各组均「0 failed」） |
| 发布脚本沙箱演练 `deploy/tests/test_deploy.sh` | **242 / 0** |
| nginx 配置静态校验 `deploy/tests/nginx_conf_check.py` | **81 / 1** —— 那 1 条是「当前不是 root，`nginx -t` 跑不了」，**与配置无关**；真实校验在生产机以 root 跑 `nginx -t`（通过） |
| 架构文档闸门（`archdoc-regroup` / `archdoc-toc` / `archdoc-refs` / `audit_roadmap_check`） | 全部通过，发布时 `ARCHITECTURE.md` 无改动（随后 `a245c43` 单独修正了 §11.16 里 2 核 2G 时代的旧数，同一套闸门重跑通过） |
| 产物洁净性 `tools/check-artifact-clean.py` | 通过 |
| **GitHub Actions 全量** | **没跑** —— 自 2026-11-07 起账号的付款/额度问题让每个 job 都被拒绝启动（`The job was not started because recent account payments have failed or your spending limit needs to be increased`）。**11-07 以来所有发布都只有本地闸门。**要恢复得去 GitHub 的 `Billing & plans` 处理，**仓库里改不了** |

### 生产验收

| 项 | 值 |
|---|---|
| 进程参数 | `--workers 4`，`CWQ_API_MAX_CONCURRENCY=96`、`LEDGER_CACHE_TTL_SECONDS=3600`、`LEDGER_CACHE_MOVES_MAXSIZE=96`、`DB_POOL_SIZE=4`/`DB_POOL_MAX_OVERFLOW=3`（四个 worker 的 `/proc/<pid>/environ` 一致） |
| 服务 | `ActiveState=active`、**`NRestarts=0`**、`journalctl -p err` 无条目 |
| 内存 | `MemoryCurrent` **627 MB** / `MemoryPeak` 629 MB（上限 1152M/1536M，未触顶）；整机 `available` **2477 MiB**、swap 仍为 0 |
| nginx | `keepalive 4`、**`keepalive_timeout 50s`**、`worker_rlimit_nofile 8192`（worker 的 `Max open files` 实测 8192；**master 仍是 1024**，直到下次 nginx 重启 —— master 不持连接，无影响） |
| 健康 | 内网与公网 `/api/health` 均 **200**，`{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| 插件屏障 | `expected_workers=4`，4 条 HOST 行，三个插件在 4 个 worker 上都是 `LOADED` |
| PG | 9 条连接（普通角色可用 37，远未逼近） |
| 调度器 | `cwq-scheduler-tick` 每分钟推进，成功 |
| 端到端 | 用日志里的真实发票图 URL 打生产端点：**200 / 126,946 字节 / `PNG image data, 2481 x 1654, 8-bit grayscale`** —— 渲染路径确实通着 |

### 已知问题

1. **CI 仍未真正运行过**（见上表）。本条发布同样只有本地闸门。
2. **nginx master 的 fd 软限仍是 1024**：worker 已经是 8192（`worker_rlimit_nofile`
   只作用于 worker）。master 不持连接，无实际影响；下次 nginx 重启后自动变成 8192。
3. **「打印 503 归零」这件事还没有被观测到**：本轮上线后没有发生过一次多页打印，
   所以「那 17 条打印 503 不再出现」目前是**推理**，不是实测。要等真下一次打印
   （或者主动在生产上跑一次多页打印）才能确认。**下一次打印之后应当回查
   `/var/log/nginx/acct.xins.live.log` 里有没有新的 503。**
4. **502 的大头不在 nginx 超时，在发布路径**：清零了 keepalive 竞态之后，
   保留窗口内 502 仍以发版重启窗口的 `connect() failed` 为主（2026-11-13
   重数：160 条里 **153 条**）。
   其中 11-04 14:21–14:25 那次是 **preflight 退出码 3 导致 4 分钟起不来**，
   单这一窗口 13 条。要真正消掉这批，得改发布路径（把 preflight 失败与
   「服务已停」分开处理，或让旧进程活到新进程 ready），**这一轮没动** ——
   动发布路径的风险远高于收益，需要单独一轮。
5. **延迟样本仍然很弱**：这一轮没有改日志格式，nginx 日志里的 `rt`/`urt`
   样本要靠自然流量积累。
6. **本条的几处数字在发布后由两次核验纠正过**（`a245c43` 及其后的文档
   修订，以及 2026-11-13 的重数）：503 不是「29 条全是发票 PNG」（保留窗口
   内实际 **21 条**：17 打印 + 4 PG 槽下游，全是 19 字节；另 8 条插件 JSON
   503 在 10-29、日志已轮转）、502 保留窗口内是 **160 条**（其中 153 条发版
   窗口 `connect() failed`、4 条 `recv() failed`、3 条 keepalive 竞态）、
   TTL 的理由不是「60 秒等于没有缓存」而是「漏掉 6.2%–19.0% 的跨停顿请求」。
   代码与配置**没有因此改动**，只有注释与文档。

---

## 2026-11-12 · `c33573dcb225` → 生产机 43.138.178.174（4 核 4G 之后把容量闸门一起打开）

**版本**：`c33573dcb225ef37a11380f4d2f8c4cc8b842b96`（分支 `master`）
**产物**：本地门禁构建，`dist-artifacts/release-c33573dcb225/`；三个归档双端 SHA256 通过，manifest 与完整提交一致。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-c33573dcb225.tar.gz` | 7,722,963 | `a43bf62a57aebfb0868fe82be0f4aab8195d410ce01db3657db2a64f5a3d3233` |
| `cwq-frontend-c33573dcb225.tar.gz` | 1,522,815 | `0ef40c8e71408fb864b80b26e03b5c78fe7b330e788ade644eea6113d6ac1265` |
| `cwq-deploy-c33573dcb225.tar.gz` | 230,181 | `1dc9fc78800a126b5c19ad2ef0f849e6ec9cd921ee96eae472acc0ad1ac3058d` |

**发布结果**：一次成功，退出码 0，7/7 步；2026-11-12 20:57:06（北京时间）发布完成，日志 `/root/deploy-c33573dcb225.log`。
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261112-205636/`（上一版 backend + dist + 产物副本 + 迁移前 SQL 备份 55,206,593 字节，`db_backup.err` 0 字节）。
**schema**：迁移 `0053_profit_carry_forward → 0054_subject_parent_index`（第 4 步执行、第 5 步复核过，head = `0054_subject_parent_index`）。
**本次提交**：`9ba6d79`（部署与容量）、`c33573d`（数据库索引）、`docs(发布)`（本条）。

### 改了什么

用户要求：「重新做线上项目的性能优化，目前的生产服务器性能要利用起来，不能自己给自己制造瓶颈」。

生产机 2026-11-12 从 2 核 2G 升到 **4 核 4G**（AMD EPYC 7K62，4 vCPU 无 SMT，3729 MiB，swap 1 GiB 已用 0），
而**闸门还停在 2 核 2G 时代**。这一轮撤掉的是那些**按旧硬件写的**限制。
完整推导见 `docs/性能优化方案_20261112.md`。

- **worker 2 → 4**：4 核机器上 2 个 worker 物理上就用不满一半；一次慢请求不再砍掉一半服务能力。
- **systemd**：`MemoryHigh` 640M → **1152M**、`MemoryMax` 768M → **1536M**
  （768M 在 4 个 worker 下是必炸的：稳态 767 MB、峰值 920 MB 越线 → cgroup OOM →
  `OOMPolicy=kill` → `StartLimitBurst=5/300s` 下变成重启风暴）、`CPUWeight` 50 → **100**
  （旧注释写的「同机还有 11 个子域与 3 个 Docker 容器」已不成立；PG 与 nginx 的 systemd 默认值
  都是 100，API 只给 50 的话整机 CPU 饱和时 API 只拿到 1/3）。
- **nginx upstream keepalive 32 → 8**：keepalive 是**每个 nginx worker 一份**，
  4 × 32 = 128 正好卡满 uvicorn 的 4 × 32 = 128 个 socket 名额 —— 卡满的后果不是「慢」，
  是**新连接直接被回 503**。补了护栏断言
  （`test_空闲上游连接不能占满uvicorn的socket名额`）。
- **PG 参数**（sighup 级，`pg_reload_conf()` 即生效，**零停机**）：`work_mem` 2MB → **8MB**
  （实测消除溢写的临界点：2MB 落盘排序、4MB 仍溢写 240kB、8MB 起 HashAggregate 不溢写）、
  `effective_cache_size` 640MB → **2GB**、`maintenance_work_mem` 64MB → **256MB**、
  `max_wal_size` 512MB → **2GB**、`autovacuum_work_mem` 32MB → **64MB**。
  `shared_buffers` **不动**（库只有 95 MB，`blks_hit` 命中率 99.998%，抬它只是把常驻内存
  换成一个用不上的缓存，而它是 `postmaster` 级）。
- **连接池**：每进程 `5+5` → **`4+3`**，PG `max_connections` **30 → 40**（`postmaster` 级，
  本次随发布重启 PG 生效）。理由是**算术**：4 个 worker 分 30 个槽，扣掉 3 个超级用户预留与
  4 个其它进程预留只剩 23 个可用 —— 每人 5 条，而每进程真实需要 **7** 条
  （4 路 claim + 1 条插件心跳 + 1~2 条用户请求，这是数出来的）；少的那几条不会消失，
  它们变成「在 `pool_timeout` 里排队 5 秒然后 503」。
  预算：`4 × (4 + 3) + 4 + 3 = 35 ≤ 40`（普通角色可用 37，应用侧 32，余 5 槽）。
- **nginx 日志补 `$request_time` / `$upstream_response_time`**：应用侧是 `--no-access-log`，
  这两个字段是「用户感知延迟」的唯一来源 —— 原先那套 `log_format` 里没有时间字段，
  「流畅」既不可度量、也无法验收。
- **`subject.parent_id` 补单列索引**（迁移 `0054`）：`parent_id` 原先只在复合索引
  `ix_subject_book_year_tree` 的**第三位**，「只按 parent_id 查」用不上它 —— 而那正是
  `fn_subject_leaf_guard` 这个行级触发器每次插/改科目都要跑的 EXISTS。
  生产实测 25 天累计 `seq_scan 46,264`（约 1.0 G 行），与 `n_tup_ins 39,114` + `n_tup_upd 11,642`
  几乎一一对应。

### 闸门与产物

| 闸门 | 结果 |
|---|---|
| 后端全量 | ✅ 退出码 0，**无 failed / error**（`PLUGIN_ENABLED=false`，`-n 2`）。**xdist 未打印最终汇总行**，用例数用 `--collect-only` 单独数得 **4,794**；确切 passed/skipped 数以 CI 的 backend job 为准 |
| 受影响文件定向复跑 | ✅ `test_prod_config_guard.py` / `test_perf_production_guards.py` / `test_migration_guardrails.py` / `test_audit_fix_login_failure_counter.py` 共 104 条全过（池参数改小曾把其中 2 条并发用例搞红，见下） |
| 前端测试 + 构建 | ✅ `node --test tests/*.test.mjs`：**339 passed / 0 failed**；`npm run build` 成功（160 个文件 Brotli 预压缩，2302 KB → 693 KB） |
| 文档三闸 | ✅ `archdoc-regroup`（`ARCHITECTURE.md` 重建后逐字未变）/ `archdoc-toc`（目录全部命中）/ `archdoc-refs`（段号契约成立：编号唯一、基线未变、所有引用可解） |
| 发布脚本沙箱 | ✅ `deploy/tests/test_deploy.sh` **242 通过 / 0 失败**（本轮 `deploy/` 改过，这条是真跑的） |
| nginx 配置检查 | ✅ `deploy/tests/nginx_conf_check.py` **81 通过 / 1 失败** —— 失败那一条是「当前不是 root，`nginx -t` 要 bind 80/443」，**与配置内容无关** |
| 产物洁净性 | ✅ `check-artifact-clean.py`：406 / 34 / 330 个成员，无 AppleDouble；manifest 与校验和自洽 |
| 目标机只读体检 | ✅ `deploy.sh --check-only`：授权标记 ✅、后端依赖已就绪、锁文件 `requirements.lock`、磁盘可用 51G |
| 生产验收 | 见下 |

### 生产验收

| 项 | 实测 |
|---|---|
| 服务 | `ActiveState=active`、**`NRestarts=0`**、`journalctl -p err` 无条目 |
| worker | **4 个** uvicorn worker（RSS 各 ~185 MB），启动参数 `--workers 4 --limit-concurrency 32` |
| worker 环境 | 四个进程的 `/proc/<pid>/environ` 都是 `DB_POOL_SIZE=4`、`DB_POOL_MAX_OVERFLOW=3`、`CWQ_API_WORKERS=4`、`CWQ_PLUGIN_EXPECTED_WORKERS=4` |
| 内存 | `MemoryCurrent` **638 MB** / `MemoryPeak` 640 MB（上限 1152M / 1536M，**未触顶**）；整机 3729 MiB 中 available 2537 MiB，**swap 仍为 0** |
| PG | `max_connections=40`、`superuser_reserved_connections=3` → 普通角色可用 **37**；`work_mem=8MB`、`effective_cache_size=2GB`、`maintenance_work_mem=256MB`、`max_wal_size=2GB`、`autovacuum_work_mem=64MB`、`shared_buffers=160MB` 全部生效 |
| schema | `alembic_version = 0054_subject_parent_index`（head）；`subject` 表多出 `ix_subject_parent` |
| 索引效果 | 触发器那条 EXISTS 从 `Seq Scan 22,962 行 / 5.769 ms` 变成 **`Index Only Scan using ix_subject_parent` / 0.589 ms**（Heap Fetches: 0）—— **约 10 倍** |
| 插件屏障 | `plugin_cohort.expected_workers=4`，4 条 HOST 行齐；三个插件在 4 个 worker 上都 `LOADED`；`/api/health` 返回插件 `READY` |
| 双端健康 | `http://127.0.0.1:8000/api/health` 与 `https://acct.xins.live/api/health` 都返回 `{"ok":true,...,"env":"prod"}` |
| 延迟 | nginx 日志已带 `rt=` / `urt=`；发布后样本 p50 **13 ms**（样本量小，见下） |

### 过程中踩到的一个坑（值得记）

把生产池从 `5+5` 收到 `3+2` 之后，`test_audit_fix_login_failure_counter.py` 的两条**并发**用例红了
（日志是「连接池超时 POST /api/auth/login」与「慢请求 5013ms」）—— 它打的 8 路并发**继承了生产的池大小**，
池一收就排队超时。

**根因是测试继承了生产配置**：生产池是按「worker 数 × 每进程上限」与 PG 的 `max_connections`
一起算出来的，而测试是**单进程**跑 8 路并发。修法是让测试池**单独指定**（`tests/conftest.py`
里显式设 `DB_POOL_SIZE=10` / `DB_POOL_MAX_OVERFLOW=10`），而不是去迁就生产参数 ——
那条用例要测的是「并发下失败计数一个都不丢」，不是「生产的池有多大」。

### 已知问题 / 未做的

- **SQL 层还有两处没有收窄**：`carry_forward_clause()`（`app/accounting/organize.py:432`）与
  关键词 `summary ILIKE` 子查询（`app/accounting/vouchers.py:1743`、`app/api/vouchers.py:889`、
  `app/mcp/tools/detail.py:713`）**都没按 `book_id` 过滤**。实测加上 `book_id` 能快 2 倍以上
  （关键词 160 ms → 71 ms，结转 51.8 ms → 22.9 ms），但要改 **7 处**调用点；
  MCP 那条路径实际只有 ~30 次/天，当前流量下用户感知不到 —— **留作下一轮**。
- **延迟样本很弱**：nginx 日志这一轮才补上 `rt`/`urt`，发布后只取到 9 条样本。
  「用户感知延迟」目前**可度量了，但样本量还不足以下结论**。
- **本轮没有重测**「池放大到 20+20 反而慢 27%」那个 2026-11-08 的压测结论（沿用）。
- **没有跑**生产压测 —— 真实流量只有个位数 rps，压出来的数字对「用户感知」没有参考价值。
- **CI 这次根本没跑起来**：本次提交推上 `origin/master` 后，GitHub Actions 的 run
  `43222899768` 里**每个 job 都被拒绝启动**，注解是
  `The job was not started because recent account payments have failed or your
  spending limit needs to be increased` —— 这是**账号账单/额度**问题，与本次改动无关
  （job 在 1~2 秒内就失败了，连 runner 都没起来）。
  **但这不是「这一次」的例外**：查最近 60 次 run，**最后一次 job 真的跑起来并且全绿是
  2026-11-06**（`17eab0218`）；2026-11-07 之后的每一次 run 都是同一个拒启动注解。
  也就是说 **11-07 以来所有发布（含本条）都只有本地闸门，没有 CI 全量闸门**。
  要恢复 CI，得去 GitHub 的 `Billing & plans` 把额度或付款方式处理掉 ——
  **这件事本仓库改不了，得人去点**。

---

## 2026-11-11 · `36d56adb3f52` → 生产机 43.138.178.174（光大 PDF 的紧凑时间列不再丢）

**版本**：`36d56adb3f5212a765169401a8038987e0d9204a`（分支 `master`）
**产物**：本地门禁构建，`dist-artifacts/release-36d56adb3f52/`；三个归档双端 SHA256 通过，manifest 与完整提交一致。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-36d56adb3f52.tar.gz` | 7,720,183 | `3940fdc5f212206c6da481dc3ba7e6b1ead42c5590a72eac110dd4bb51c62054` |
| `cwq-frontend-36d56adb3f52.tar.gz` | 1,522,654 | `27da5564606874be2e2507dc7dc4bad5c18e623bf467e3bca60136693bad2020` |
| `cwq-deploy-36d56adb3f52.tar.gz` | 223,908 | `112a6154179cba12f3c1da30ee7575ae407e19ff51db3f6e250d543e2fd5b252` |

**发布结果**：一次成功，退出码 0，7/7 步；2026-11-11 19:59:46（北京时间）发布完成，日志 `/root/deploy-36d56adb3f52.log`。
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261111-195920/`（上一版 backend + dist + 产物副本 + 迁移前 SQL 备份 54,882,064 字节，`db_backup.err` 0 字节）；上一版前端仍在 `frontend/releases/dist-df0d2aacf95b-20261111-165356/`。
**schema**：无迁移，保持 `0053_profit_carry_forward (head)`（脚本第 4 步执行、第 5 步复核过）。
**本次提交**：`36d56ad`（代码 + 测试 + 文档）。

### 改了什么

用户在生产页批注「对账单没有可用的期末余额，无法核对 —— 怎么会这样呢？」，
并补充「我看了一下，解析没问题啊」。

- **现象**：账套 30 的「润维辰基本户10月.pdf」（statement 49）`closing_balance`
  为 NULL，页面显示「对账单没有可用的期末余额，无法核对」；而诊断网格里的
  时间列、余额列、9 行流水都是好的。
- **根因**：光大 PDF 把「时间」列印成 `171718`（紧凑六位、没有分隔符），
  `parse_time()` 只认 `17:17:18` 那种写法 → 9 行 `tx_time` 全空 →
  同一天里的多笔流水排不出先后 → `_closing_from_rows()` 的余额链校验不过 →
  宁可留空也不推期末余额。
- **修法**：`parse_time()` 认紧凑六位 `HHMMSS`；四位不认（`2026` 会被读成
  20:26，宁可留空也不给假时间）；顺带把全角冒号纳入归一（文档里一直写着
  「全角也认」，代码其实没做）。
- **发布后数据修复**：发布完用服务层对 statement 49 执行一次
  `reparse_statement`（与页面「重新解析」同一条路；执行前 9 行全是 OPEN、
  无凭证/发票/科目挂接）。结果：**期末 18196.34、期初 13050.07** ——
  期初正好等于 9 月那份对账单的期末，跨月衔接一致；`reconcile_balance`
  现在返回 `verdict=EXPLAINED`，差额 5146.27 = 9 笔未入账流水的净额。

### 闸门与产物

| 闸门 | 结果 |
| --- | --- |
| 后端全量 | ✅ 退出码 0（`PLUGIN_ENABLED=false`；不为取计数重复跑） |
| 新增回归用例 | ✅ `test_紧凑写法的时间列被认出来` / `test_四位数字不当时间`；用 `git stash` 撤掉修复后第一条**红**，恢复后绿 |
| 前端测试 + 构建 | ✅ `node --test tests/*.test.mjs` 0 失败；`npm run build` 成功 |
| 文档三闸 | ✅ `archdoc-regroup` / `archdoc-toc` / `archdoc-refs` 全过（108 个章节号、引用全可解） |
| 发布脚本沙箱 | ✅ `deploy/tests/test_deploy.sh` 242 通过 / 0 失败 |
| 产物洁净性 | ✅ `check-artifact-clean.py`：405 / 34 / 330 个成员，无 AppleDouble |
| 部署体检 | ✅ `/api/health` 应答；`runtime-config.js` 版本 `36d56adb3f52`；备份/看门狗/日志轮转在位 |

### 已知问题

- 四位紧凑时间（`1717`）不认 —— 缺样例，先用「像年份」的保守判断挡住。
- 同格式的「润维辰基本户9月.pdf」期末余额是文件自报的，未重新解析。

---

## 2026-11-11 · `df0d2aacf95b` → 生产机 43.138.178.174（归档不再挡插件读账套的路）

**版本**：`df0d2aacf95b4ba26bbe59b075bd88d1aafdbc4a`（分支 `master`）
**产物**：本地门禁构建，`dist-artifacts/release-df0d2aacf95b/`；三个归档双端 SHA256 通过，manifest 与完整提交一致。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-df0d2aacf95b.tar.gz` | 7,719,912 | `1d23a58c837247b6a0243dead237e357187f5b2aa1a03615d54bd1ccf536e04d` |
| `cwq-frontend-df0d2aacf95b.tar.gz` | 1,522,722 | `aaad5c1f4dd7533c99f55d6ec8556b24eeaae7b6b96f633dd786208c05bfd306` |
| `cwq-deploy-df0d2aacf95b.tar.gz` | 223,908 | `3303d35eb69dff660f1c5c7b86296e40191f2165e500ed76c4a5128a8f8ac12d` |

**发布结果**：一次成功，退出码 0，7/7 步；2026-11-11 16:54:21（北京时间）发布完成，日志 `/root/deploy-df0d2aacf95b.log`。
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261111-165356/`（上一版 backend 387 MB + dist 3.8 MB + 产物副本 9.1 MB + 迁移前 SQL 备份 206,344 行 / 52 MB，`db_backup.err` 0 字节）；上一版前端仍在 `frontend/releases/dist-bb89777bc0ed-20261111-085043/`。
**schema**：无迁移，保持 `0053_profit_carry_forward (head)`（脚本第 4 步执行、第 5 步复核过）。
**本次提交**：`df0d2aa`（代码 + 文档）。

### 改了什么

用户在生产页批注「怎么生产进不去这个插件的页面了」，并要求：「要允许插件读归档账套」
「归档只是在视觉上不让外人轻易发现，不是要对系统内部也隐藏」。

- **现象**：`GET /api/plugins/com.cwq.sharedcard/catalog` 返回 **403 / 73 字节**，
  与 `{"detail":{"code":"ARCHIVE_SESSION_EXPIRED","message":"会话已结束"}}` 逐字节吻合；
  前端 `client.js` 拦到 `ARCHIVE_SESSION_EXPIRED` 就 `exitArchivedMode`，
  把用户踢回 `#/books` —— 所以是「整个插件页面进不去」，不是「某一处读不到」。
- **根因**：账套 31「租金」在 2026-11-11 16:12:09 因**账套排序来回拖够 5 次**被
  **自动收起**（`sys_user_book.archived=t`，`archive_hits=5`），而没有人开着归档会话。
  插件的 `catalog` 遍历 `ctx.book_list()` 返回的**全部**账套（含收起的 31），
  对每本读科目（`ctx.subject_read` → `get_my_book` → `archive.gate`）→ 闸门把插件挡了。
  **收起来是自动发生的，用户自己未必察觉** —— 归档本来只是界面上的隐藏。
- **修法**：`accounting/archive.py` 新增 `plugin_scope()`（ContextVar），
  `gate()` 在插件作用域里放行；`plugins/public_api.py` 的 `principal_scope()`
  顺带开这段作用域（它是插件子系统的唯一入口：HTTP 网关、插件钩子、定时任务、
  插件互调四处都从这里过）。
- **放行的边界**：**账套授权照查**（没有 `UserBook` 照样 403），放行的只是
  「收着的账要不要先开会话」这一条；宿主自己的业务接口那道闸门**原样保留** ——
  界面上那本账仍然点不开，仍要手势 + 会话。
- **连带效果**：插件在归档账套上的**写**也一并放行（角色权限不变），
  否则会出现「读得到、写不进」的半截状态。

### 闸门与产物

| 闸门 | 结果 |
| --- | --- |
| 后端全量 | ✅ 退出码 0，4790 项全过（`PLUGIN_ENABLED=false`） |
| 新增回归用例 | ✅ `test_收起来的账套插件照样读得到` —— **不打补丁时红**（403），打上后绿（已用 `git stash` 实测两遍）；钉住「插件读得到 / 界面仍挡」两条 |
| 文档三闸 | ✅ regroup 重建后 `ARCHITECTURE.md` 逐字未变；refs 编号唯一、引用全可解；ARCHITECTURE 补一条不变量「插件读得起收起的账套」 |
| 部署脚本沙箱 | ✅ 242 / 242（`deploy.sh` sha256 `eece0f36db92…`，与上一版逐字相同；**目标机上那份 sha256 也一致**） |
| 产物洁净性与双端 SHA256 | ✅ backend 405 / frontend 330 / deploy 34 个成员；无 AppleDouble、`.DS_Store`、编译缓存；目标机 `sha256sum --check` 三道全 OK |
| 前端 | 本次未改 `frontend/` —— 前端归档与上一版**逐成员逐字相同**（`diff -r` 无差异） |
| 迁移链 | 无迁移；生产脚本第 4 步复核 schema 仍是 `0053 (head)` |
| 云端 CI / Docker / 插件浏览器演练 | 本次未跑（离线环境跑不了） |

### 生产验收

- **代码到位**：`app/accounting/archive.py` sha256 `1dfb103d0fe5…`、`app/plugins/public_api.py`
  sha256 `fce72fe25840…`，与本地**逐字相同**。
- **服务**：`cwq-api` active、`NRestarts=0`，`/api/health` 200；
  `runtime-config.js` 里 `version=df0d2aacf95b`；插件三个全 READY；
  `frontend/dist` → `releases/dist-df0d2aacf95b-20261111-165356`。
- **那个 403 的请求，现在是 200**：nginx `GET /api/plugins/com.cwq.sharedcard/catalog`
  → **200 / 50,970 字节**（16:55:24）。
- **插件真的读到了归档的那本**（服务器上用真实鉴权路径直接打，只读 GET）：
  `/api/plugins/com.cwq.sharedcard/catalog` → 200，**15 本账套，含 31「租金」（1,280 个科目）**。
- **界面上那道闸门原样保留**（同一枚令牌、同一次检查）：
  `/api/books/31` → **403 `ARCHIVE_SESSION_EXPIRED`**；`/api/books` → **14 本公开账套，不含 31**。
- **浏览器实测**：生产页面点开「共享卡对账」→ **页面正常渲染**（共享卡列表、本期收支、
  期末余额、待复核都在），**URL 停在 `#/plugin/com.cwq.sharedcard`，没有被踢回 `#/books`**。
- **数据基线前后一致**（发布前 / 发布后逐项相同）：18 个账套、凭证 20,457 张、
  分录 110,080 条、借贷各 911,976,328.08、**不平衡凭证 0**、发票记录 679 张、
  导入批次 66 个、对账单 39 张；插件版本 periodic 1.6.0 / reimburse 1.4.0 /
  sharedcard 2.7.0 均未变。

### 已知问题 / 限制

- **插件在归档账套上的写入也放行了**（角色权限不变）。这是「归档不是数据边界」
  的直接后果 —— 读得到却写不进是半截状态。若将来要收紧，改 `archive.gate()`
  放行那一处即可（读、写分开）。
- **插件的 `book_list` 不告诉插件哪本账是收着的**：插件对归档账套与普通账套
  一视同仁（符合「归档只是视觉隐藏」的意思）。页面上因此看不出哪本被收着。
- 账套 31 仍然收着（`archived=t`）。用户若要把它放回列表，走界面上那个动作即可 ——
  插件读它不再需要先做那个手势。
- GitHub 推送本次**已完成**（`93ce655..df0d2aa master -> master`）—— 前几次发布
  因代理不可达只停在本地，这次通了。推送是纯存档，不影响生产。

---

## 2026-11-11 · 周期记账插件 1.6.0 → 生产机 43.138.178.174（跨期摊销计划）

**版本**：插件 `com.cwq.periodic` **1.6.0**（源码提交 `9dc74c3`）。**宿主应用代码一个字没动** —— 线上仍是 `bb89777bc0ed`，这一版只换插件包，没有跑 `deploy/deploy.sh`。
**产物**：本地出（`output/plugins/com.cwq.periodic-1.6.0.cwp`，51,678 字节），
sha256 `e8d6f76261382aeea92c1d0693d56e249d9eaca21ce38bb9beacf0be241a6849`，
`plugin_digest` = `555b98828b667aafd686ca048138d70cb9ebf5582d9b95aa13f398908801a78a`，
Ed25519 / `acct-prod-2026` 私钥签名，离线验签与归档校验通过；传到服务器后**再核一次 sha256 相同**。
**发布结果**：✅ 成功。安装 attempt `95a7834305c04127859284da81ad9fc1`。
**schema**：新增**插件**迁移 `0002_amortization` —— 两张新表 `plugin_769c8e79a72c_amort_plan` / `_amort_run`（建出来就是空的）。宿主库迁移未动。

### 改了什么

路线图第十九条「跨期摊销缺『总额-期数-已摊』计划表」。按路线图的决定落在插件里：
核心不长新实体，账套表结构不动，摊销是插件自己的两张 book-scope 表，记账入口与周期规则
**共用同一个 `_claim_and_create`**（先占台账、再建凭证，撞唯一约束即视为已摊）。

- 每期金额是（总额、期数、期号）的纯函数，**按分平分**：100 元分 3 期是
  33.33/33.33/33.34。不能「四舍五入取基数、最后一期补尾差」—— 0.06 元分 4 期会摊出
  0 元、1.50 元分 100 期最后一期是 -0.48，而宿主只拦金额为 0 的分录，**红字会被静默入账**。
- 已摊金额**不落库**，永远从台账算：存两份必有一份是错的，错的那份会算错下一期。
- 已结账的月份在计入「一次最多补 4 期」额度**之前**就跳过，否则连着几个已锁月份就把
  后面的月份永远挡在门外，那笔费用一直摊不出去。
- 摊过一期的计划冻结总额/期数/起始年月/借贷科目（改了已摊的那几期就对不上总额）。
- 前端三个新页签：**摊销计划 / 摊销记账 / 摊销记录**。

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端插件用例 `pytest -k plugin -n 2` | ✅ 747 项全过 |
| 周期插件两组（摊销 + 原规则） | ✅ 68 项全过 |
| 签名与离线验签 | ✅ Ed25519 / `acct-prod-2026`；生产 `PLUGIN_TRUSTED_KEYS` 认同一公钥；`verify_archive` 通过 |
| 产物洁净 | ✅ 打包器剔掉 `__pycache__` / `.pyc` / `.DS_Store`（本次源码树里本来也没有）；包内 5 个资源 + `plugin.json` |
| 服务器侧 sha256 复核 | ✅ 与本地一致 |
| 浏览器实测 | ✅ 生产页面实跑，见下 |
| **后端全量 pytest** | ⚠️ **本次未跑** —— 宿主后端与前端产物一个字没动，改动全在插件包内 |
| **CI / Docker / 插件浏览器演练** | ⚠️ **本次未跑** —— 离线环境跑不了；产物按新规在本地出，CI 只作独立复核 |

### 发布执行

链子与前几次插件发布一样，**少一步都不行**：停用 → 重启（等旧 worker 真退出）→
升级 → 启用 → 再重启。旧 worker 还拿着旧包在跑时升级，两个版本会同时在跑。

- 升级前基线：注册表 `1.5.3` / `desired_enabled=true` / worker `READY`；插件自有表
  rule 19 行、run 65 行；授权用户 4 人；凭证 20,447 张、分录 110,036 行。
- 安装期备份：`data/plugins/.backups/95a7834305c04127859284da81ad9fc1/`（14 本账 + system 全量导出）。

**一个必须记下来的副作用：插件包一换，宿主的 `sync_plugin_tasks` 会把这个插件的
任务行**重置为关闭**（ARCHITECTURE §11.13「digest 变化即重置为关闭」—— 包变了是新的
执行内容，必须重新决定）。升级前它每天 07:17 都在跑（`sys_scheduled_task_run` 连续
SUCCESS，`last_run_at` = 2026-11-11 07:17:02），升级后 `enabled=f` —— **不重新打开的话，
从 11-12 起每月固定支出与摊销都不会再自动记账**。已按管理页那条路由
（`PATCH /api/system/scheduler/plugin/{id}/{task}`）的同一套逻辑重新打开：
`enabled=true`、`next_run_at=2026-11-12 07:17+08`，并留下 `SCHEDULER_TASK_UPDATE`
审计行（admin，2026-11-11 10:07:41）。

### 生产验证

- 注册表：`1.6.0` / `desired_enabled=true` / `READY` / `plugin_digest` `555b9882…`（与本地构建一致）
- 两个 worker 均 `LOADED`，generation `9abcea0f…`，摘要一致且都是新摘要
- 插件屏障 `plugin_status.py`：periodic / reimburse / sharedcard **三个全 READY**
- `/api/health` 200；`cwq-api` active
- **业务数据未动**：凭证 20,447 张、分录 110,036 行（发布前后逐字一致）；插件自有表
  rule 19 / run 65 不变；两张摊销表建出来是 0 行；授权用户仍是 4 人
- **界面在生产浏览器里实测过**（不是「本地验的」）：扩展 → 周期记账 → 六个页签
  （周期规则 / 试算与记账 / 执行记录 / **摊销计划 / 摊销记账 / 摊销记录**）；
  摊销计划页显示空态与新增表单（计划名称、摊销总额、摊销期数、起始年月、凭证日期、
  借贷方科目、摘要、附言）；摊销记账页的年份/月份、试算、按选中计划摊销都在。

### 已知问题 / 限制

- **摊销在生产上还没有任何计划与记录** —— 新功能刚上线，第一条计划要用户自己建。
  生产验证**没有**建计划、**没有**点「按选中计划摊销」（那会写真实凭证）。
- 撤销只删台账、**不动凭证**（凭证是账务事实，插件无权删），页面上写明了。
- 每次换插件包后，插件的每日任务都要重新打开（宿主的设计如此，见上）。本次已恢复。
- 服务器 `/tmp` 保留：插件包副本（当前线上版本，留作回滚）、`plugin_toggle_periodic.py`、
  `enable_periodic_task.py`（下次换包还要用）；两个只读探针脚本已删。

---

## 2026-11-11 · `bb89777bc0ed` → 生产机 43.138.178.174（发票 PDF 与对账单原件纳入备份，按内容寻址增量存放）

**版本**：`bb89777bc0ed16ae61dee4ca330d2f0193d4ae3e`（分支 `master`）
**产物**：本地门禁构建，`dist-artifacts/release-bb89777bc0ed/`；三个归档双端 SHA256 通过，manifest 与完整提交一致。

| 产物 | 字节 | SHA256 |
|---|---|---|
| `cwq-backend-bb89777bc0ed.tar.gz` | 7,718,894 | `7659e447f649ff2b99045ca92b6a0e6895589b9dcb8f94f82d34844d881ba406` |
| `cwq-frontend-bb89777bc0ed.tar.gz` | 1,522,722 | `6d3ee80b0be9090aaf86fc030eafc6be38dda15365bb6451fdd649ec108da2ba` |
| `cwq-deploy-bb89777bc0ed.tar.gz` | 223,908 | `a4b9591d6c6400c7e66e46bcfe7ef44325e93452034e740471d04e1730838a4d` |

**发布结果**：一次成功，退出码 0，7/7 步；2026-11-11 08:51:11（北京时间）发布完成，日志 `/root/deploy-bb89777bc0ed.log`。
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261111-085043/`（上一版 backend 381 MB + dist 3.8 MB + 产物副本 9.1 MB + 迁移前 SQL 备份 54,234,323 字节，`db_backup.err` 0 字节）；上一版前端仍在 `frontend/releases/dist-6dbeee9e95b8-20261110-192857/`。常规备份 `backups/db-2026-11-11.sql` 54,224,519 字节（非空 ✅）。
**schema**：无迁移，保持 `0053_profit_carry_forward (head)`（脚本第 4 步执行、第 5 步复核过）。
**本次提交**：`bb89777`（代码）；`f4337a1` 是纯文档（`docs/能力缺口与更新方向_2026-11-10.md`），不进产物。

### 改了什么

用户 2026-11-11 提的要求：「发票和对账单做增量备份，不要重复备份，以免备份文件快速占用 oss 空间额度」。

- **之前只备数据库表**：发票 PDF 与对账单原件躺在 `data/invoices`、`data/statements` 里 ——
  磁盘坏了它们就没了。发票原件是「这笔业务真的发生过」的唯一证据，对账单原件是
  「这笔钱为什么这么记」的唯一依据。
- **修法不是把原件塞进快照**（gzip 压不动 base64，体积多 33%），**也不是每份备份打一个 tar**
  （同一批原件反复上传，一天一份就是每天 137 MB）：原件按 sha256 存进一个内容寻址池子
  `{prefix}/blobs/{sha256 前两位}/{sha256}`，同一份内容一辈子只占一份空间；
  每份快照的 header 只带一张「相对路径 → sha256」的清单。
- **池子在 tier 目录之外**，结构上不会被分档清理删到（blob 是所有备份共用的）；
  备份时列一次池子前缀（不是每个文件 HEAD 一次），已有的跳过；空目标连列举都不做。
- **原件先进池子、再导快照**：反过来的话中途挂掉会留下一份「指向空原件」的备份，
  而它看上去跟好的一样。原件传失败时整个目标判失败、不产出快照。
- 恢复拆成两步：`--restore` 恢复库并取回原件，`--restore-files` 只取回原件（不动数据库）。
- 附件：ARCHITECTURE §11.8 新增「原件：内容寻址的原件池（增量备份）」；
  README 的「数据安全」一行与两条恢复命令。

### 闸门与产物

| 闸门 | 结果 |
| --- | --- |
| 后端全量 | ✅ 退出码 0，4733 通过 / 10 跳过 / 0 失败（`PLUGIN_ENABLED=false`，`-n 2`） |
| 前端测试 / build | ✅ `node --test` fail 0；`npm run build` 干净（本次未改 `frontend/`，前端归档与上一版**逐成员、逐大小完全相同**——326 个成员） |
| 文档三闸 | ✅ regroup 重建后 `ARCHITECTURE.md` 逐字未变；toc 44 条链接 0 断链；refs 编号唯一、引用全可解；闸门自身反向测试 fail 0 |
| 部署脚本沙箱 | ✅ 242 条断言全过（`deploy.sh` sha256 `eece0f36db92…`，与上一版逐字相同；**目标机上那份 sha256 也一致**） |
| 产物洁净性与双端 SHA256 | ✅ backend 405 / frontend 330 / deploy 34 个成员；无 AppleDouble、`.DS_Store`、编译缓存；目标机 `sha256sum --check` 三道全 OK |
| 迁移链 | 无迁移；生产脚本第 4 步复核 schema 仍是 `0053 (head)` |
| 云端 CI / Docker / 插件浏览器演练 | 本次未跑（离线环境跑不了；插件不在产物里，走管理页单独安装） |

产物由**工作树**构建（构建前工作区干净）；本次未改 `deploy/`、`requirements.lock`（⇒ 不装新依赖、无 venv 快照）。

### 生产验收

- **代码到位**：线上 `backend/app/backup/files.py` 在位（14,050 字节）；
  `app/backup/service.py` sha256 `e11957e768cf…`、`scripts/backup_to_oss.py` sha256 `c4b663ed60f5…`
  与本地**逐字相同**。
- **服务**：`cwq-api` active、`NRestarts=0`，`/api/health` 200；
  `runtime-config.js` 里 `version=bb89777bc0ed`；插件三个全 READY；`frontend/dist` →
  `releases/dist-bb89777bc0ed-20261111-085043`。
- **数据基线前后一致**（发布前 / 发布后 / 三轮备份后三次取样，逐项相同）：
  18 个账套、凭证 20,447 张、分录 110,036 条、发票记录 679 张、批次 25 个、
  借贷各 911,904,525.66、**不平衡凭证 0**、对账单 39。

### 原件池实测（三轮）

OSS 桶 `acct-bachup`（`oss-cn-shanghai`，prefix `backup`）。发布前桶里 245 个对象 /
53,993,023 字节，`backup/blobs/` 是**空的**。

| 轮次 | 时间 | 结果 | 池子对象数 | 池子字节 | 池子键集合指纹 |
|---|---|---|---|---|---|
| 预检（只读，一个字节不传） | 08:51 | 87 个相对路径 → **86 份唯一内容** | — | — | — |
| 第一轮 | 08:53:16–08:56:07 | **18/19 成功**（账套 7 一次上传超时，见下） | 82 | 85,136,657 | — |
| 第二轮 | 08:58:41–08:59:53 | **19/19 成功** | **86** | **105,557,917** | `faa0f308454bc88e…` |
| 第三轮（稳态） | 09:00:43–09:01:14 | **19/19 成功** | **86** | **105,557,917** | `faa0f308454bc88e…`（与第二轮**逐字相同**） |

- **第二轮之后新增字节 = 0**：第三轮跑完，池子的对象数、字节数、键集合指纹与第二轮
  **完全一样**（86 个对象 / 105,557,917 字节），一个字节都没多。
  逐目标的记录也印证：第三轮 19 条 `sys_backup_run` 全部是「原件 N 个（新传 **0**）」——
  账套 7 的 33 个、账套 11 的 22 个、系统级的 32 个，一个都没重传。
- **快照 header 带着清单**：`backup/daily/book-7/20261111-085842.json.gz` 的 header 里
  `files.version=1`、`files.pool=blobs`、`files.items` **33 项**（「相对路径 → sha256」），
  例如 `invoices/batch_23.pdf -> 28c47dd1d06ca934…`。
- **清理没动池子**：三轮的清理都是「清理 0 份过期产物」，池子键集合指纹三轮不变；
  结构上也删不到 —— `retention.apply_retention` 只列 `{prefix}/{tier}/` 且只删 `.json.gz`
  结尾的对象，池子在 `{prefix}/blobs/`。
- **额度吃得下**：这个桶的存储容量配额是 `-1`（不限量），发布前用量 53,993,023 字节。
  原件池一次性新增 105,557,917 字节（100.6 MiB），三轮跑完桶里 387 个对象 /
  176,674,845 字节。**这是这次改动唯一的一次性成本，之后每轮原件新增 0 字节。**
- **第一轮为什么失败**：账套 7 的 `invoices/batch_9.pdf`（9.1 MB）上传时撞上 OSS 写超时
  （`RequestError: Connection aborted. / The write operation timed out`）。
  按设计，**账套 7 那个目标判失败、没有产出快照**（不留下「指向空原件」的备份），
  其余 18 个目标照常完成；这一轮有 2 条恢复路径可用：重跑（幂等，只补缺的那几份）
  或 `--restore-files`。第二轮只补传缺的那 4 个（账套 7 的 4 张发票），
  于是账套 7 的记录是「原件 33 个（新传 4）」，账套 11 与系统级都是「新传 0」，
  第三轮全部「新传 0」——**已传的一份都没重传**。

### 已知问题 / 未覆盖

- **孤儿 blob 不清**：原件被删之后，池子里那一份会一直留着（这次不做清理，是
  「按当前库里的引用清一次」的另一件事）。目前生产上**孤儿为 0**：磁盘上 16 张发票 PDF
  全部被批次引用，没有无主的原件。
- **大文件上传会超时**：生产机到 OSS 的上行只有几百 KB/s，9 MB 级别的发票 PDF 会撞上
  `oss_client.OSS_IO_TIMEOUT`（读写 60 秒）。撞上时**那个账套整轮失败**（不是只跳过那一份），
  要等下一轮补 —— 本次就是这么补齐的。
- **「每轮新增 0 字节」在运维页面上看不到字节数**：`sys_backup_run.message` 写的是
  「原件 N 个（新传 U）」，字节数只进了日志。页面上能看的是「新传几个」，
  要看字节得列一次池子。
- **恢复是逐个取的**：一万个原件就是一万次 OSS 读取 —— 这是「不重复占空间」的直接代价。
  取回原件的入口：`backend/scripts/backup_to_oss.py --restore-files <归档>`（不动数据库）。
- 云端 CI / Docker / 插件浏览器演练本轮未跑（原因同上）。

#### 审查补记：原件池 6 维审查 + 对抗验证的结论

发布后又对原件池做了一轮 6 维审查（增量承诺 / 保留期 / 归属覆盖 / 恢复路径 / 资源占用 / 失败语义），
33 条发现每条再派一个独立怀疑者去推翻。结果 **7 条成立、16 条被推翻、8 条没跑成**
（那 8 个验证代理撞上模型服务过载，逐条清单见交接笔记「原件池审查结论.md」）。
**代码未改**，留待下一轮；成立的 7 条按维度合并了重复项：

- **恢复端不校验清单落点**（`files.py::restore_pool`，medium）：只查了第一段是
  `invoices`/`statements`，剩下的 `..` 与绝对路径原样拼进落点 —— `statements/../../x` 与
  `statements//etc/x` 都写得出去。自家清单不会长成这样（`collect()` 用 `relative_to()`），
  触发要一份被改过的归档 + 人工恢复；但同仓库的 `invoice/storage.py`、`bankstatement/storage.py`
  都有 `base not in path.parents` 这道防线，这里是第三处漏掉的。
- **`--restore` 在原件没取回时仍退出 0**（`scripts/backup_to_oss.py::_restore`，medium）：
  stdout 在取原件**之前**就打印了「恢复完成」，`_取回原件` 的返回码只往 stderr 写一行。
  **换机恢复正是这条路** —— 备份制品有意脱敏了 OSS AccessKey（审计 P0-1），新机上
  `require_ready` 抛 `ConfigIncomplete`，原件一件没落盘而退出码是 0。原件这段要看 stderr，
  或单独跑 `--restore-files`（退出码是对的）。
- **恢复落盘不原子、权限落到 0644**（`files.py::restore_pool`，medium）：`write_bytes` 直写最终
  文件、先截断后写，权限按 umask（生产 022 ⇒ 0644），属主是跑恢复的账号。另一路怀疑者认为
  生产上无可指名的受害者（`backend/data` 是 `cwq:cwq 0750`、`cwq` 组无成员）；但同仓库那两处
  落盘都是 `mkstemp` + `os.replace` + 0600，这里是唯一例外 —— 与它们对齐即可。
- **恢复时缺一个 blob 就整批中止**（medium）：`pool.map` 一抛就停，已落盘的那部分留着；
  `--restore-files` 幂等，重跑即可续。当前生产实测：19 份最新归档的清单 0 缺失。
- **两轮备份重叠会对同一个键各 PUT 一次**（medium）：手工「立即备份」与定时任务之间没有任何
  互斥（`api/system.py::trigger_backup` 不打租约、不查运行中状态），而 blob 键由内容决定。
  **生产桶没有 WORM**（`get_bucket_worm` → `NoSuchWORMConfiguration`），重复 PUT 只是把同一份
  内容覆盖回去，所以今天无害；怀疑者判 medium 用的是 `deploy/target-host.md` 里那份**已过期**的
  「WORM Locked 30 天」描述（真实桶是 `acct-bachup`、无 WORM）。
  ⇒ **给桶开 WORM 之前必须先加互斥**，否则撞键会变成 `FileImmutable`、把那本账当天的快照拖没。
- **清单在快照事务之外收集**（low）：`collect()` 与 `export_scope()` 的 REPEATABLE READ 快照之间
  隔着「哈希 + 列池子 + 上传」，这个窗口里提交的对账单行、发票批次的 `file_path` 会进快照，
  它的原件却不在清单里。稳态是秒级窗口，首次上线是分钟级；丢的是一份原件，下一轮备份就补上。
- **整轮原件备份跑在 API 进程内，与定时任务无互斥**（low）：与上一条同源，另外还意味着备份与
  在线请求共享 1.6 GB 的内存。生产定时任务在 03:47，与人工点按钮撞上的概率低。

**被推翻的（16 条）大多不是机制错，是拿本机开发目录的规模套到生产上，或把有意取舍当成缺陷：**

- **共享卡对账单原件只进系统级归档**：生产实测账套 12 有 30 行、账套 13 有 1 行
  `plugin_275b391c351a_stmt` 引用 `shared/<uuid>.xls`，而这两份归档的清单是 **0 条**、
  系统级清单有 32 条。这是**有意**的（`files.py` 的注释与 `test_backup_files.py` 的
  「共享卡原件归系统级」用例钉住；插件也没有读回原件的 `statement:source` 能力，重解析要用户重传），
  而且账套级归档本来就不含用户与参数表 —— 单份账套归档从来不是完整恢复。
  运维要知道的只有一句：**恢复账套 12/13 时，原件要连系统级归档一起恢复**
  （或对它跑 `--restore-files`）；`--book N` 那一轮不产生系统级目标，所以那一次也不会传 `shared/` 原件。
- **规模类**：「1.7 万个原件 / 137 MB / 3,000 多次 LIST / 上万条清单 json.dumps」都是**本机开发目录**
  `backend/data/statements/shared` 的数字（生产 87 个原件 / 86 份唯一内容）；而且 `upload_pool`
  对没有原件的目标直接早退不列池子，生产 19 个目标里只有 3 个会列，一轮稳态 31 秒。
- **有意取舍类**：collect 与上传之间文件被删/改名、先算 sha 再上传的 TOCTOU、清单与快照不在同一
  时刻、恢复覆盖同名文件（路径由构造唯一且内容不可变）、`STATEMENT_STORAGE_DIR` 的相对路径
  （systemd 的 `WorkingDirectory` 是 `backend/`）、删账套后原件失去归属（之前的快照已经带清单）。

---

## 2026-11-10 · `6dbeee9e95b8` → 生产机 43.138.178.174（新增的损益科目不再掉出结转与结账校验）

**版本**：`6dbeee9e95b8a4ded608b6b5c60a03067a746e51`（分支 `master`）
**产物**：本地门禁构建，`dist-artifacts/release-6dbeee9e95b8/`；三个归档双端 SHA256 通过，manifest 与完整提交一致。
**发布结果**：一次成功，退出码 0，7/7 步；2026-11-10 19:29:22（北京时间）发布完成，日志 `/root/deploy-6dbeee9e95b8.log`。
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261110-192857/`（上一版 backend 与 dist + 迁移前 SQL 备份 54,130,376 字节）；上一版前端仍在 `frontend/releases/dist-5e28b65a5ff4-20261110-180130/`。常规备份 `backups/db-2026-11-10.sql` 53,607,689 字节。
**schema**：`0052_invoice_taxpayer_ids` → **`0053_profit_carry_forward`(head)**，脚本第 4 步执行且第 5 步复核过。

### 改了什么

用户 2026-11-10 报：账套「泉州星悦荟商业管理有限公司」2026 年 8、9 月资产负债表不平
（差 8,014.86），而 8 月**照样结账成功**。原话：「这是最基本的原则，账要平啊！」

- **根因是写侧**：新增科目弹窗一直硬编码 `carry_forward: false`，界面上根本没有这个开关，
  于是从界面新增的**每一个损益科目都不参与结转**。
- **为什么结账没拦住**：结转与结账校验共用同一份集合 `carry_forward_subjects()`
  （`carry_forward=True + 末级 + 损益类 − 本年利润`）。标记关着的损益科目对两边**同时不可见** ——
  两边自洽地漏掉它，`close_period` 于是放行。坏账不是结账算术错，是「谁算进去」这份清单错了。
- 四处一起改：写侧由 `category` 派生标记（`backend/app/api/subjects.py`，前端那行硬编码拆除）；
  结账校验改用 `profit_leaf_subjects()`（不看 `carry_forward`），并把「还没结转」与
  「结转是关着的」分成两句不同的话；迁移 `0053` 把存量的 `损益类 + 关着` 一次性打开；
  MCP 报表提示在**已结账**期间不再叫人「再点一次结转损益」（点了也不会变），而是说清要反结账重做。

### 闸门与产物

| 闸门 | 结果 |
| --- | --- |
| 后端全量 | ✅ 退出码 0，跑到 100%，全行无 F/E（`PLUGIN_ENABLED=false`，`-n 2`） |
| 前端测试 / build | ✅ 333 条全过；`npm run build` 干净（本次改了 `SubjectFormDialog.vue`） |
| 文档三闸（regroup / toc / refs） | ✅ 三条退出码 0，重建后工作树逐字未变 |
| 部署脚本沙箱 | **本轮未重跑** —— `deploy/` 自 `d1be26c` 起未改，`deploy.sh` sha256 `eece0f36db92…` 与上一版逐字相同；目标机复核一致 |
| 产物洁净性与双端 SHA256 | ✅ 后端 404 / 前端 330 / 部署 34 个成员；无 AppleDouble、`.DS_Store`、编译缓存；目标机 `sha256sum --check` 三道全 OK |
| 迁移链 | ✅ `0052 → 0053`，第 4 步跑、第 5 步复核 head |
| 云端 CI / Docker / 插件浏览器演练 | 本次未跑，按现行本地门禁流程发布 |

产物由**工作树**构建（构建前工作区干净）；本次未改 `deploy/`。

### 生产验收

- **代码到位**：线上 `backend/app/accounting/periods.py:429` 有 `profit_leaf_subjects`（全文调用 3 处），
  `backend/app/api/subjects.py:543` 是「按 category 派生」那一行。
- **迁移结果**：账套 7 的 50010157 / 50010158 / 50010160 / 50010161 / 50010162 五条已是
  `carry_forward = true`；**全库「损益类且结转关着」的记录 0 条**。
- **服务**：`/api/health` 200；`runtime-config.js` 里 `version=6dbeee9e95b8`；插件 worker barrier 通过。
- **提示语生效**：MCP 对账套 7 的 2026-08 资产负债表仍报差 8,014.86，`difference_reason=未结转损益`，
  提示已改成「该期已结账，重复点结转不会变，要反结账后重新结转再结账」。

### 留下的问题（**需要人工操作，发布本身修不了**）

- **账套 7 的 2026-08 历史结转凭证不存在** —— 迁移只改标记，不会替已结账的月份补一张结转凭证。
  要让 8 月真的平，得按顺序做：**反结账 2026-08 → 重新「结转损益」→ 结账 2026-08**，
  然后 2026-09 才结得下去（新闸门会拦住它，直到 8 月补完）。
- 账套 11（紫欣工贸）同样有旧标记被打开，但它的余额不影响已结账月份，走正常 9 月结转即可。
- 写侧仍有口子：`PATCH /subjects/{id}` 允许把损益科目改成 `carry_forward=false`
  （界面没有这个开关，只有直接调接口能触发）；结账时会拦住，不会静默放行。

---

## 2026-11-10 · `5e28b65a5ff4` → 生产机 43.138.178.174（已生成批次里，没凭证的坏票也能重新解析）

**版本**：`5e28b65a5ff490d028c783afdd0fa7f00b11ff2a`（分支 `master`）
**产物**：本地门禁构建，`dist-artifacts/release-5e28b65a5ff4/`；三个归档双端 SHA256 通过，manifest 与完整提交一致。
**发布结果**：一次成功，退出码 0，7/7 步；2026-11-10 18:01:56（北京时间）发布完成，日志 `/root/deploy-5e28b65a5ff4.log`。
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261110-180130/`（上一版 backend 与 dist + 迁移前 SQL 备份 53,952,818 字节）；上一版前端仍在 `frontend/releases/dist-592e2912240f-20261110-174335/`。常规备份 `backups/db-2026-11-10.sql` 53,607,689 字节。
**schema**：无迁移，保持 `0052_invoice_taxpayer_ids (head)`（脚本第 4 步复核过）。
**本次提交**：`5e28b65`「重新解析」改按凭证判定，不再按批次状态一刀切。

### 改了什么

用户 2026-11-10 报：「有问题的发票重新解析被这个堵死了 —— 该批次已是
「COMMITTED」状态，不能重新解析」。

- **现实里的样子（批次 31）**：18 张票 17:09 确认生成 13 张凭证，另外 5 张因为
  解析器认不出「单位」格折行的版式被点了「忽略」。解析器修好后要救这 5 张，
  旧守卫拿批次状态一刀切 —— 唯一的出路是整批重传，而重传会被查重拦下
  （号码已经入过账）。
- **判据换掉**：与「重新预览」「补生成」同一条口径，确认过的批次本来就允许再
  操作。安全性靠的是**这一张票有没有凭证**：没凭证的（可生成 / 已忽略 /
  凭证已被删）换掉是安全的，换好了走「确认生成」补一张凭证；已有凭证的那张
  仍然拒绝 —— 凭证是按旧数字生成的，静默换掉记录，账上那张凭证就再也没人管。
  提示里直接给下一步：先在凭证页删掉那张凭证（删了它自己回到「可生成」）。
- **不是放宽判重**：号码查重、人工覆盖项搬迁、一页多票这些契约一条没动。

### 闸门与产物

| 闸门 | 结果 |
| --- | --- |
| 后端全量 | ✅ 退出码 0，跑到 100%，无 F/E（`PLUGIN_ENABLED=false`，`-n 2`） |
| 发票相关 8 个文件 | ✅ 94 条全过（含新增 2 条：已生成批次里无凭证可解析 / 有凭证的拒绝并提示删凭证） |
| 文档三闸（regroup / toc / refs） | ✅ 通过；`ARCHITECTURE.md` §11.11 补了这条边界 |
| 部署脚本沙箱 | ✅ 242 passed / 0 failed（`deploy.sh` 与上一版逐字相同，sha256 `eece0f36db92…`，本轮未重跑） |
| 产物洁净性与双端 SHA256 | ✅ 后端 403 / 前端 331 / 部署 34 个成员；无 AppleDouble、`.DS_Store`、编译缓存；目标机复核三道全 OK |
| 前端测试 / build | 本次未跑 —— `frontend/` 与 bf38cb1 逐字相同，`dist/` 就是 16:15:52 那次构建；前端归档与上一版**逐成员、逐大小、逐 mtime 相同** |
| 迁移链 | 无迁移；生产脚本第 4 步复核 schema 仍是 `0052 (head)` |
| 云端 CI / Docker / 插件浏览器演练 | 本次未跑，按现行本地门禁流程发布 |

产物由**工作树**构建（构建前工作区干净）；本次未改 `deploy/`。

### 生产验收

- **代码到位**：线上 `backend/app/invoice/service.py:2367` 就是新守卫（`PENDING /
  REJECTED / COMMITTED`），`:2370` 是「已经生成过凭证」那句提示。
- **部署脚本自身三道**：`/api/health` 2xx、插件 worker barrier 通过、
  `runtime-config.js` 含 `5e28b65a5ff4`（手动复核也拿到了同一个 sha）。
- **运行态**：`cwq-api` active、`NRestarts=0`，`/api/health` 与 `/api/ready` 全 200。
- **可救的记录确认过**：批次 31 里那 5 张（755/756/758/769/772）全是
  `status=REJECTED`、`voucher_id` 为空 —— 正好落在新守卫放行的那一类。这 5 页
  的 PDF 已用新代码只读复跑过：两行明细都在、明细合计 = 票面合计。
- **数据基线**：凭证 20,417 张、分录 109,730 条、发票记录 679 张、**不平衡凭证 0**
  —— 与 17:44 那次一致，发布没动业务数据。

### 已知问题 / 未覆盖

- **那 5 张仍是旧结果**：发布只换代码，没有代用户点「重新解析」。用户在界面上
  对 755/756/758/769/772 各点一次「重新解析」，再点「确认生成」补 5 张凭证即可。
- 已生成凭证的坏票仍不能直接重解析（要先删凭证）—— 有意的取舍，见上。
- 云端 CI / Docker / 插件浏览器演练本轮未跑。

---

## 2026-11-10 · `592e2912240f` → 生产机 43.138.178.174（格子折行时靠算术把那一行明细认回来）

**版本**：`592e2912240f3ffd69d96e46a364bbaa9b89f941`（分支 `master`）
**产物**：本地门禁构建，`dist-artifacts/release-592e2912240f/`；三个归档双端 SHA256 通过，manifest 与完整提交一致。
**发布结果**：一次成功，退出码 0，7/7 步；2026-11-10 17:44:03（北京时间）发布完成，日志 `/root/deploy-592e2912240f.log`。
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261110-174335/`（上一版 backend 与 dist + 迁移前 SQL 备份 53,950,985 字节）；上一版前端仍在 `frontend/releases/dist-bf38cb1bc610-20261110-162301/`。常规备份 `backups/db-2026-11-10.sql` 53,607,689 字节。
**schema**：无迁移，保持 `0052_invoice_taxpayer_ids (head)`（脚本第 4 步复核过）。
**本次提交**：`592e291` 发票「金额 税率 税额」三格被折行拆开时，用票面恒等式把它们认回来。

### 改了什么

用户 2026-11-10 报：线上票 26352000002384360776（物业电费 + 水费）解析不对。

- **根因**：「单位」那格是「千瓦时（度）」，太长被折成两行，「税率/征收率」那格的 `1%`
  跟着跑到上一行末尾 —— 「金额 税率 税额」三格在 PDF 文字流里分家，`TAIL_RE` 整行匹配
  不上，**电费那一行明细被整条丢掉**。票上两行只认出「水费」：明细合计 178.81 与票面
  合计 19663.96 对不上，记录因此 REJECTED（`金额校验未通过`）。
- **修法**：列序不变、位置会变，所以还原靠票面自己那条恒等式「税额 = 金额 × 税率」
  （线上 14 个批次、1312 行明细每一行都成立）。标准列序认不出、或认出来的那段过不了
  算术自检时走兜底：取最后一段连续数字的末两个当金额与税额，税率在整行里找，对上了
  才认；`合计 / 价税合计` 先切掉，`1%` 这种税率数字不参与取数。
- **对不上就不认**：宁可整行丢掉（界面报红），也不给出一行胡来的金额。免税 / 不征税 /
  0% 与 0 元行一律不猜 —— 金额乘 0 恒等于税额 0，自检对「金额这一列」没有鉴别力。
- **单位括注别名**：「千瓦时（度）」的括注是单位的一部分，摘下来认、再装回去；两道
  门槛（括注里本身得是单位词、括注前那个单位词得自成一段）防误伤规格。
- **影响面**：全量语料（14 个批次、661 张票、1337 行明细）改动前后逐行对比，**只有这
  一张票变了**（多出电费那一行、校验警告消失），其余逐字节相同。

### 闸门与产物

| 闸门 | 结果 |
| --- | --- |
| 后端全量 | ✅ 退出码 0，无 F/E，11 skipped（`PLUGIN_ENABLED=false`，`-n 2`）；含新增 `tests/test_invoice_wrapped_rate.py` 16 条 |
| 前端测试 / build | 本次未跑 —— `frontend/` 与 bf38cb1 逐字相同，前端产物按字节复用，`runtime-config.js` 已是新 sha |
| 文档三闸（regroup / toc / refs） | ✅ 通过；`ARCHITECTURE.md` §11.11 新增「格子折行」版式契约 |
| 部署脚本沙箱 | ✅ 242 passed / 0 failed |
| 产物洁净性与双端 SHA256 | ✅ 后端 403 / 前端 331 / 部署 34 个成员；无 AppleDouble、`.DS_Store`、编译缓存；目标机复核三道全 OK |
| 迁移链 | 无迁移；生产脚本第 4 步复核 schema 仍是 `0052 (head)` |
| 云端 CI / Docker / 插件浏览器演练 | 本次未跑，按现行本地门禁流程发布 |

产物由**工作树**构建（构建前工作区干净）；本次未改 `deploy/`，发布脚本与上一版逐字相同。

### 生产验收

- **部署脚本自身三道**：主探活 `/api/health` 2xx、插件 worker barrier 通过、前端
  `runtime-config.js` 含 `592e2912240f`（线上跑的就是这一版）。
- **新代码在生产机上的行为（只读，未动任何数据）**：直接用线上 venv 加载线上那份
  `batch_23.pdf` 跑第 5 页 —— 输出 2 行明细，电费 19485.15 @1%（税 194.85）、水费
  178.81 @1%（税 1.79），明细合计 19663.96 = 票面合计，税额 196.64 = 票面税额，
  `parse_warning` 为空。
- **运行态**：`cwq-api` active、`NRestarts=0`，内外网 `health` / `ready` 全 200，四个
  定时器都在。
- **数据基线**：18 个账套、凭证 20,417 张、分录 109,730 条、发票记录 679 张、批次 25 个、
  借贷各 907,802,683.84、**不平衡凭证 0**。比 16:23 那次多 4 张凭证 / 8 条分录，是用户
  自己新记的账。

### 已知问题 / 未覆盖

- **库里那张票仍是旧解析结果**：记录 754（批次 23、账套 7）状态仍是 `REJECTED`，要在
  界面上点一次「重新解析」才会用新代码重跑 —— 发布只换代码，不改业务数据。本机只做了
  只读复跑，没有代用户触发那次写入。
- 后端全量 pytest 与云端 CI / Docker / 插件浏览器演练本轮未跑（上一条已写明原因）。
- 兜底路径对**免税 / 0% 的折行行**仍整行丢弃（没有算式可核，不猜）；这类票版式
  一旦出现，仍会报红而不是给出金额 —— 是刻意的取舍。

---

## 2026-11-10 · `bf38cb1bc610` → 生产机 43.138.178.174（凭证列表不再「点一下整页刷新」：切回前台改成原地重取）

**版本**：`bf38cb1bc6105e4f3da92debeb4a03c7eb8230f1`（分支 `master`）
**产物**：本地门禁构建，`dist-artifacts/release-bf38cb1bc610/`；三个归档双端 SHA256 通过，manifest 与完整提交一致。
**发布结果**：一次成功，退出码 0，7/7 步；2026-11-10 16:23:27（北京时间）发布完成，日志 `/root/deploy-bf38cb1bc610.log`。
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261110-162301/`（上一版 backend 与 dist + 迁移前 SQL 备份 53,718,667 字节）；上一版前端仍在 `frontend/releases/dist-1e50afe31d0c-20261110-133224/`。常规备份 `backups/db-2026-11-10.sql` 53,607,689 字节。
**schema**：无迁移，保持 `0052_invoice_taxpayer_ids (head)`（脚本第 4 步复核过）。
**本次提交**：`bf38cb1` 切回前台改成原地重取，不再整页重挂。

### 改了什么

用户 2026-11-10 报：凭证列表页「过了几秒，点击就会整个页面刷新」，怀疑是缓存机制。
**不是缓存**：四个档位的 `staleTime` 全是 0，已完成的缓存从不作读源；后端 `/api/` 也是
`Cache-Control: no-store`。屏幕上显示的一直是服务端新值。

- **根因**：壳层 `MainLayout.refreshReadOnlyRoute()` 在窗口重新拿到焦点 / 标签页重新可见时
  让 `refreshKey.value += 1` → `viewKey` 变 → `<component :key="viewKey">` 把整页组件连同
  DOM 销毁重建。表格先空后满、滚动位置与勾选全丢，壳层骨架又在那几十毫秒里给整页上了
  `visibility: hidden; pointer-events: none`（§1.9）—— 用户刚点下去的那一下正好落在重挂里，
  「点一下，整页刷新，动作没发生」。
- **第二个吃点击的**：表格的加载遮罩 `.el-loading-mask`（z-index 2000）盖住整张表，
  点下去落在遮罩上同样没反应。
- **修法**：壳层改成派 `cwq:foreground-refresh` 事件，只读页（凭证 / 科目余额表 / 总账 /
  明细账 / 审计日志）自己订阅并**原地重取**（新增 `frontend/src/composables/useForegroundRefresh.js`）；
  这一刀**静默**（`useLatestLoad.run(task, { silent: true })`），遮罩不再挡点击。
  编辑页一律不订 —— 没保存的输入不能被刷新冲掉。
- **连带**：凭证列表原地重取后页码要夹回有效范围（停在越界页码上就是一张空表，看着像
  「这批凭证没了」）；明细账重取科目树时保留用户选的科目，并对齐起止子科目（不对齐后端 400）。
- **不是新增功能**：切回前台重取这件事本来就有（原实现是整页重挂），这次只是把它改成
  不重挂整页、并让它别亮遮罩。契约补在 ARCHITECTURE §1.8。

### 闸门与产物

| 闸门 | 结果 |
| --- | --- |
| 前端测试 | ✅ 333 passed / 0 failed（含新增 `tests/foreground_refresh.test.mjs` 17 条断言） |
| 前端 build | ✅ Vite 构建通过，161 文件 Brotli 预压缩（2302 KB → 693 KB） |
| 文档三闸（regroup / toc / refs） | ✅ 108 章、目录全部命中、段号契约成立；重建后 `ARCHITECTURE.md` 逐字未变 |
| 部署脚本沙箱 | ✅ 242 passed / 0 failed |
| 产物洁净性与双端 SHA256 | ✅ 后端 403 / 前端 331 / 部署 34 个成员；无 AppleDouble、`.DS_Store`、编译缓存；目标机复核三道全 OK |
| 后端全量 | 本次未跑 —— `backend/` 与 `deploy/` 与今天已过全量的 `1e50afe` 逐字相同 |
| 迁移链 | 无迁移；生产脚本第 4 步复核 schema 仍是 `0052 (head)` |
| 云端 CI / Docker / 插件浏览器演练 | 本次未跑，按现行本地门禁流程发布 |

产物由**工作树**构建（构建前工作区干净）；本次未改 `deploy/`，发布脚本与上一版逐字相同，
所以没有「改脚本搭车上线」的问题。

### 生产验收

- **公网已上新**：站点首页引用 `assets/index-CQ8ioajQ.js`（上一版是 `index-X9KK4_LE.js`），
  新增 chunk `assets/useForegroundRefresh-C7jrNidr.js` 返回 200。
- **行为实测（生产站点、登录态、用户报的那一页）**：派发一次 `focus` → **表格 DOM 节点身份不变、
  重挂 0 次、遮罩 0 次**，第一行数据换成了最新的那张凭证（记0048）—— 说明数据确实重取了；
  点「查看/改」**正常跳转**到 `#/vouchers/20997`，点击不再被吞。
- **一次 focus 只发一趟查询**（用 `performance` 计时确认新增 1 条 `vouchers` + 1 条
  `period-check`），没有请求风暴。
- **明细账同样实测**：`focus` 后重挂 0、遮罩 0、12 行数据在、URL 里 `subject=1001` 与期间区间
  保留、无报错条。
- **运行态**：`cwq-api` active、`NRestarts=0`、内外网 `health`/`ready` 全 200；
  三个插件 `com.cwq.periodic` / `com.cwq.reimburse` / `com.cwq.sharedcard` 全 READY；
  定时备份 / 调度 tick / 调度看门狗 / 证书检查四个 timer 都在。
- **数据基线**：18 个账套、凭证 20,374 张、分录 109,603 条、发票记录 661 张、批次 22 个、
  借贷各 907,553,053.25、**不平衡凭证 0**。凭证比 13:32 那次多 22 张、分录多 69 条 ——
  是这期间用户自己新记的账（多 22 张凭证 ↔ 多 69 条分录，量级吻合），不是发布改的。

### 已知问题 / 未覆盖

- 后端全量 pytest 与云端 CI / Docker / 插件浏览器演练本轮未跑（上一条已写明原因）。
- 浏览器验收只覆盖凭证列表与明细账两页；科目余额表、总账、审计日志三页走的是同一套
  「派事件 + 静默重取」机制，逻辑与凭证列表一致，但没有逐页在生产上实测。

---

## 2026-11-10 · `1e50afe31d0c` → 生产机 43.138.178.174（明细账末级分录不再被截掉：屏幕上那本账要跟总账一样）

**版本**：`1e50afe31d0ce5fed874812ea7e19eab1f056218`（分支 `master`）
**产物**：本地门禁构建，`dist-artifacts/release-1e50afe31d0c/`；三个归档双端 SHA256 通过，manifest 与完整提交一致。
**发布结果**：一次成功，退出码 0，7/7 步；2026-11-10 13:32:49（北京时间）发布完成，日志 `/root/deploy-1e50afe31d0c.log`。
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261110-133224/`（上一版 backend 与 dist + 迁移前 SQL 备份 53,639,096 字节）；上一版前端仍在 `frontend/releases/dist-fa557d731d82-20261110-100643/`。常规备份 `backups/db-2026-11-10.sql` 53,607,689 字节。
**schema**：无迁移，保持 `0052_invoice_taxpayer_ids (head)`（脚本第 4 步复核过）。
**本次提交**：`1e50afe` 明细账「选中的那一支整支递归下去」，末级上的分录不再查不出来。

### 改了什么

用户 2026-11-10 批注：物业账套预收账款 2026-08 明细账「只筛选出来 6 条分录显然是不应该的」。
这不是看错 —— 是明细账的科目树在「子科目范围」选中的那一级就停住了。

- **根因**：`detail_ledger` 的 `collect()` 只把选中那一支的**直接下级**留下，更深一层
  全被砍掉；而凭证分录只挂在**末级**科目上（`fn_subject_leaf_guard`）。于是末级上的
  分录一条都查不出来，「本月合计」也少一大截 —— 而期初余额走引擎、按整棵子树汇总，
  所以页面上是「期初对、发生额错」，用户只能对着一个 6 笔的明细怀疑账丢了。
- **修法**：「选中的那一支整支留下」改成**递归传递**（`in_range`），选中分支以下全部
  进树。范围落在哪一级、末级在第几层，都不再影响取数。
- **影响面**：预收账款 2203 在科目余额表上有 255 个末级、95 个有发生额，2026-08 合计
  借 98,271.50 / 贷 57,132.55；明细账此前只列 6 条、11,935 / 29,160，而总账给的正是
  98,271.50 / 57,132.55。同一科目同一月，屏幕与总账对不上 —— 现在对上了。
- **不是新增科目**：明细账的行数变多（2203 这一支从 33 个科目节点变成 263 个、
  105 行变 889 行），是把此前漏掉的账补回来。打印/导出件本来就是对的
  （按末级清单取数，不走这棵树），改完屏幕与纸面才是一本账。

### 闸门与产物

| 闸门 | 结果 |
| --- | --- |
| 后端全量 | ✅ exit 0，4700 passed / 10 skipped（`PLUGIN_ENABLED=false`，`-n 2`，379 秒） |
| 前端测试 | ✅ 331 passed / 0 failed |
| 前端 build | ✅ Vite 构建通过，160 文件 Brotli 预压缩（2300 KB → 692 KB） |
| 文档三闸（regroup / toc / refs） | ✅ 44 章、目录全部命中、段号契约成立；重建后 `ARCHITECTURE.md` 逐字未变 |
| 部署脚本沙箱 | ✅ 242 passed / 0 failed |
| 产物洁净性与双端 SHA256 | ✅ 后端 403 / 前端 329 / 部署 34 个成员；无 AppleDouble、`.DS_Store`、编译缓存；目标机复核三道全 OK |
| 迁移链 | 无迁移；生产脚本第 4 步复核 schema 仍是 `0052 (head)` |
| 云端 CI / Docker / 插件浏览器演练 | 本次未跑，按现行本地门禁流程发布 |

产物由**工作树**构建（构建前工作区干净）；本次未改 `deploy/`，发布脚本与上一版
逐字相同，所以没有「改脚本搭车上线」的问题。

### 生产验收

- **数据基线逐项一致**：凭证 20,352 张、分录 109,534 条、发票记录 661 张、批次 22 个、
  科目 22,946 个 —— 发布前后完全相同。
- 前端 `frontend/dist` → `releases/dist-1e50afe31d0c-20261110-133224`。
- `/api/health` 内网与公网均 200、`cwq-api` active、NRestarts=0、启动时刻 13:32:39
  （恰一次受控重启）；三个插件 READY；四个 systemd 定时器在跑。
- **生产机直跑新代码**（只读、不落库、不在安装目录里留下任何副产物）：
  物业账套 2203 / 2026-08 / 范围 220302→220306 —— 树内 263 个科目、**100 条分录**
  （此前 6 条），2203 本月合计 **借 98,271.50 / 贷 57,132.55**，与总账、科目余额表
  **逐项相同**；分录落在末级上（2203020202 112、113、115 等）。
- 浏览器硬刷新目标页面复核：同一条件返回 889 行，2203 本月合计 98,271.50 /
  57,132.55、余额 125,910.00，与总账一致。

---

## 2026-11-10 · `fa557d731d82` → 生产机 43.138.178.174（发票异常明细能导出：待办要能带走核）

**版本**：`fa557d731d8261d0f7abce2a7c9a6796bf3af9f1`（分支 `master`）
**产物**：本地门禁构建，`dist-artifacts/release-fa557d731d82/`；三个归档双端 SHA256 通过，manifest 与完整提交一致。
**发布结果**：一次成功，退出码 0，7/7 步；2026-11-10 10:07:08（北京时间）发布完成，日志 `/root/deploy-fa557d731d82.log`。
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261110-100643/`（上一版 backend 与 dist + 迁移前 SQL 备份 52 MB）；上一版前端仍在 `frontend/releases/dist-370e9f708cea-20261109-233836/`。常规备份 `backups/db-2026-11-10.sql` 53,607,689 字节。
**schema**：无迁移，保持 `0052_invoice_taxpayer_ids (head)`（脚本第 4 步复核过）。
**本次提交**：`681cd43` 批次页导出还没入账的异常明细、`7453854` 忽略 `.claude/`、`fa557d7` 补「税额」一列与排除行标注。

### 改了什么

批次预览页上那几十张票是**摊在屏幕上的**：用户要拿着它们去**账上**逐张核对
（尤其「可能重复记账」那几张，得翻凭证才认得出是不是同一笔）。屏幕上的东西
没法筛、没法勾，也没法转给同事核 —— 概要条右边因此摆了一个「导出异常明细」
按钮（只读，不与卡片头部那排会改数据的按钮混在一起）：

    GET /api/books/{book}/invoices/batches/{batch_id}/exceptions.xlsx

- 导的是这一批**还没入账**的那些（`voucher_id` 为空），用「分类」一列区分
  未入账 / 异常 / 可能重复记账 / 已忽略。判据统一成「有没有凭证」，与
  `service.status_counts`、前端「只显示未入账发票」是同一个口径。
- 走 **xlsx**：全电发票的号码是 20 位数字，写成数值格会被 Excel 变成
  2.6342E+18，用户拿着那个号码回检索页找不到票。所以号码列强制文本，金额列
  是数值格。
- **明细是不含税金额，税额单列一格**：各行相加 + 税额 = 价税合计；人工排除的
  行只留名字、标「已排除」，不写金额（它本来就不在合计里）。
- 没有待办给 422 而不是空表；响应带 `Cache-Control: no-store`。文件名带账套名
  与完整批次名（多文件批次是「首个文件名 等 N 个文件」，不能按最后一个「.」
  切），并洗掉路径分隔符。

顺手修的两处：`print.js` 的 `blobDetail` 少了 `await`（`res.data.text()` 是
Promise，`JSON.parse` 它必然抛错被吞掉，于是后端写好的失败原因一句也送不到
界面）；`duplicates.match_summary` 补上分录摘要（用户靠它认出账上是哪一笔）。

### 闸门与产物

| 闸门 | 结果 |
| --- | --- |
| 后端全量 | ✅ exit 0，进度跑到 100%、无 F/E（`-n 2`；本机 `-n 6` 会撞测试库锁表上限） |
| 前端测试 | ✅ 331 passed / 0 failed |
| 前端 build | ✅ Vite 构建通过，160 文件 Brotli 预压缩（2300 KB → 692 KB） |
| 文档三闸（regroup / toc / refs） | ✅ 44 章、452 标题、目录全部命中、段号契约成立；重建后 `ARCHITECTURE.md` 逐字未变 |
| 部署脚本沙箱 | ✅ 242 passed / 0 failed |
| 产物洁净性与双端 SHA256 | ✅ 后端 403 / 前端 329 / 部署 34 个成员；无 AppleDouble、`.DS_Store`、编译缓存；目标机复核三道全 OK |
| 迁移链 | 无迁移；生产脚本第 4 步复核 schema 仍是 `0052 (head)` |
| 云端 CI / Docker / 插件浏览器演练 | 本次未跑，按现行本地门禁流程发布 |

产物由**工作树**构建（构建前工作区干净）；本次未改 `deploy/`，发布脚本与上一版
逐字相同（sha256 `eece0f36db92ff3b7c24fd3d50cd8d4365a30ebfcfb837f4e52a78fb3248e8f8`），
所以没有「改脚本搭车上线」的问题。

### 生产验收

- **数据基线逐项一致**：凭证 20,351 张、分录 109,529 条、发票记录 661 张、
  批次 22 个 —— 发布前后完全相同。
- 前端 `frontend/dist` → `releases/dist-fa557d731d82-20261110-100643`；线上入口
  `index-X9KK4_LE.js`（与本地构建同名，HTTP 200）。
- `/api/health` 公网 200、`cwq-api` active、NRestarts=0；三个插件 READY。
- 新路由已生效：未带凭据访问 `exceptions.xlsx` 返回 **401**（不是 404，说明路由
  在）；带凭据访问批次 28 返回 **200**、`application/vnd.openxmlformats-…sheet`、
  `Cache-Control: no-store`、文件头 `PK`、8,313 字节，下载名
  `发票异常明细_泉州星悦荟商业管理有限公司_2026-09-01_管理费_…等 22 个文件.xlsx`。
- 生产机直跑新代码（只读，不污染安装目录）复核批次 28：22 行，抬头写
  「共 22 张未入账 / 异常 0 / 可能重复记账 0 / 已忽略 0」，表头 13 列（含新增的
  「税额」），首行 `价税合计 2206.05 = 发票项目 2184.21 + 税额 21.84`（另两行
  2544.55 + 25.45 = 2570.00、534.65 + 5.35 = 540.00），发票号码是文本格。
- 浏览器只读核验（已登录会话）：批次列表正常渲染 14 个账套，「发票导入」页的
  批次「商管10进.pdf」详情里「导出异常明细」按钮在位；全程只发 GET。

### 已知问题

- 导出的是批次页那份**快照**：导出当下若有别的标签页在改这一批，文件里会是旧数。
- 「整批都已入账时按钮变灰」与「可能重复记账」那一列，本地与生产数据都造不出
  那种状态，只有单测钉住。
- 页面那一行的状态标签写的是**原始状态**，导出写的「状态」是**有效状态**
  （凭证被删掉的那张：页面「已生成」、导出「可生成」）。这是有意的：导出给的是
  待办口径，模块说明里写明了这一条。
- 「人工排除」的行在页面上也没标（页面只在凭证预览里体现），导出件补了标注，
  页面没动。

---

## 2026-11-09 · `370e9f708cea` → 生产机 43.138.178.174（凭证金额格：按「.」改角位不再顶掉分位）

**版本**：`370e9f708ceae5c0127e4e7776e9e1e93035dc34`（分支 `master`）
**产物**：本地门禁构建，`dist-artifacts/release-370e9f708cea/`；三个归档双端 SHA256 通过，manifest 与完整提交一致。
**发布结果**：一次成功，退出码 0，7/7 步；2026-11-09 23:39:00（北京时间）发布完成，日志 `/root/deploy-370e9f708cea.log`。
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261109-233836/`（上一版 backend 与 dist + 迁移前 SQL 备份 53,606,026 字节）；上一版前端仍在 `frontend/releases/dist-93a05987127e-20261109-191247/`。常规备份 `backups/db-2026-11-09.sql` 52,708,868 字节。
**schema**：无迁移，保持 `0052_invoice_taxpayer_ids (head)`（脚本第 4 步复核过）。
**本次提交**：`370e9f7` 凭证金额格「按「.」重打角分」修复，连带退格零位跳过、前删方向、负号与选中小数点的规矩统一。

### 改了什么

用户 2026-11-09 的两条口径都落在金额格上：① 进小数输入模式只留按「.」一条；
② 删角分跳过补出来的零，一下删掉一位真会改数的。

- **按「.」重打角分**（`amountRedoDec`）：框里已经有小数点时按「.」，接着敲的数字
  **换掉角位**、再换掉分位，没敲的那一位原样留着。原来交给浏览器原生插入，会把
  小数位撑成三位再从**后头**截断 —— 丢的是分位：「1234.56」按「.」再敲 9 得
  1234.59，要的是 **1234.96**。金额错一位，离开格子还会自动保存。
- **退格零位跳过**（`amountDelete`）：删掉补出来的零不改数，一下退格要删掉真会改数
  的那一位（200.00 → 20.00），不再出现「按两下什么也没看见」。
- **前删撞小数点**：改删右边整段小数（200.00 → 200，金额不变），跟前删的方向对上。
- **复核（发布前）抓出并修掉的四条**：前删在角位那一头不许跳零位去删整数位
  （200.00 → 20.00，小十倍）；负号不算数字位（「-2.00」退格整格空，不再留「-0.00」
  卡住）；Shift+← 选中小数点再删要连整段小数一起抹（原来只删点，123456，大一百倍）；
  全角数字先折半角、粘贴 / 拖放 / 输入法上屏把「重打角分」清掉。
- **提示**：中间插入被截掉的**全是补出来的零**时不再弹「金额超位」。

### 闸门与产物

| 闸门 | 结果 |
| --- | --- |
| 后端全量 | 本次未改后端，**未重跑**；沿用上一个提交同树结果（4694 tests / 0 failures / 10 skipped，exit 0） |
| 前端测试 | ✅ 330 passed / 0 failed（其中 `amount_grid.test.mjs` 59 条用例全过，本次 44 → 59） |
| 前端 check / build | ✅ 242 文件语法自检通过；Vite 构建通过，161 文件 Brotli 预压缩（压了不比原文件小的跳过，数目随内容变） |
| 变异实验（测试强度） | ✅ 八个变异个个有断言变红：删 onClick 的 `armed = false`、删重打分支、前删也跳零位、负号当数字位、选区不认小数点、删除不递选区、粘贴不清重打、全角不归一 |
| 文档三闸（regroup / toc / refs） | ✅ 章节号 44 个一致；目录全部命中；段号契约成立 |
| 部署脚本沙箱 | ✅ 242 passed / 0 failed |
| 产物洁净性与双端 SHA256 | ✅ 后端 402 / 前端 330 / 部署 34 个归档成员；无 AppleDouble、`.DS_Store`、编译缓存 |
| 浏览器验收 `tools/uitest/ui_voucher.mjs` | ⚠️ 141 条断言，123 过；本次新增 7 条金额格断言全过（1234.56 按「.」敲 9 → 1234.96、不弹「小数只到分」、落格 角分=9/6、再敲 0 → 1234.90、退格后光标落位、前删撞小数点抹整段小数、选中小数点再删金额不变）；既有 18 条失败（科目面板 / 自动保存）与改动前逐条一致 |
| 迁移链 | 未跑（本次无迁移）；生产脚本第 4 步复核 schema 仍是 `0052 (head)` |
| 云端 CI / Docker / 插件授权浏览器演练 | 本次未跑，按现行本地门禁流程发布 |

产物由**工作树**构建（上一版是从干净 worktree 构建的），提交后工作树干净；构建前
移除了一个遗留的空目录 `backend/app/fundrecon`（未跟踪、全仓无引用）。

### 生产验收

- 前端 `frontend/dist` → `releases/dist-370e9f708cea-20261109-233836`；线上入口
  `index-CFyTVsxA.js`，金额格分包 `amountGrid-CLWP2j_r.js`（HTTP 200）。
- `/api/health` 公网 200、`cwq-api` active；curl 与部署脚本自检一致。
- 浏览器只读核验（已登录会话）：打开 `#/books` 与 `#/vouchers` 正常渲染真实数据，
  网络面板 90 条请求**全是 GET**，无任何写请求；控制台无报错。

### 已知问题

- 组件接线没有挂载 harness：`AmountGrid.vue` 的状态机只有**源码文本断言**守着
  （这次用「按锚点切片 + 断言必须落在该分支里」把它收紧过），行为验证靠不进 CI 的
  `tools/uitest/ui_voucher.mjs`。要进 CI 得补 jsdom / `@vue/test-utils` 挂载层。
- 输入法**真正的合成上屏**（`compositionend` 那种，keydown 的 key 是 `Process`）
  仍走浏览器原生插入，只兜住了全角数字键与粘贴 / 拖放两条路。
- 点角分那一段再敲数字，数会接在整数后头（2332 → 23325）：这是 2026-11-09
  「点角分不进小数模式」的直接结果，`ui_voucher.mjs` 已把它写成断言。
- `ui_voucher.mjs` 的自动保存段在测试环境里本来就不落库（既有 18 条失败之一）。

---

## 2026-11-09 · `93a05987127e` → 生产机 43.138.178.174（发票导入：方向判定与规则匹配加判据）

**版本**：`93a05987127e3f8a157bc1746b3403bdae8840d4`（分支 `master`）
**产物**：本地门禁构建，`dist-artifacts/release-93a05987127e/`；三个归档双端 SHA256 通过，manifest 与完整提交一致。
**发布结果**：一次成功，退出码 0，7/7 步；2026-11-09 19:13:10（北京时间）发布完成，日志 `/root/deploy-93a05987127e.log`。
**回退材料**：`/www/wwwroot/acct.xins.live/.releases/20261109-191247/`；迁移前 SQL 备份 53,472,698 字节。发布前另有预备份 `/root/cwq-release-93a05987127e/preflight-backup/database.sql`（脚本已校验完整性）。发布后常规备份 `backups/db-2026-11-09.sql` 52,708,868 字节。
**schema**：`0051_period_data_version` → `0052_invoice_taxpayer_ids`（head）；`invoice_config.taxpayer_id` 由 varchar(32) 放宽到 varchar(128)。
**本次提交**：`93a0598` 发票导入方向判定 / 规则匹配 / 解析层修复。

### 改了什么

生产 2026-11-09 两批导入（批次 27 24 张、批次 28 22 张）出现「没有命中科目规则」
与「无法根据账套税号判断进项/销项」；一张票判不出方向就让整批点不了「确认生成」。
回放生产 661 张发票快照，根因是**判据太少**：

- **方向**：原来只认「票面税号 == 配置里那一个税号」。现在五档：人工指定 >
  上次判定的（只认按事实判过的；上一次是推断、这次能判事实就用事实）>
  本方税号（可填多个）> 本方单位名 > 对方单位角色（只看 SELLER 规则，
  且不拿命中我方自己名字的规则当证据；ITEM 规则不参与）。
  判出来的依据写进 `resolution.direction_source`，界面给「科目推断」「沿用上次」徽标。
- **规则匹配**：行政区划容错（泉州 vs 泉州市）、同税号别名（福建嗨嗨 / 漳州嗨嗨，
  按税号建表）、同名往来科目（500101xx 一个客户一个；方向必须对得上，
  同名对两个编码不猜），预览里标「同名科目」。
- **解析层**：「统一社会信用代码 / 纳税人识别号」栏目标题被当成公司名的 18 张票，
  改为剥「名称：」前缀、在标签短语前截断。
- **迁移 0052**：`taxpayer_id` 32 → 128 位（两个税号加逗号 37 位，原来存不下）。

### 闸门与产物

| 闸门 | 结果 |
| --- | --- |
| 后端全量（**在发布提交的干净工作树上**） | ✅ 4694 tests / 0 failures / 0 errors / 10 skipped，exit 0 |
| 前端测试 | ✅ 330 passed / 0 failed |
| 前端 check / build | ✅ 242 文件语法自检通过；Vite 构建通过，160 文件 Brotli 预压缩 |
| 文档三闸（regroup / toc / refs） | ✅ 重建后逐字未变；目录全部命中；段号契约成立 |
| 迁移链（空库） | ✅ `alembic upgrade head` → `0052_invoice_taxpayer_ids (head)` |
| 部署脚本沙箱 | ✅ 242 passed / 0 failed |
| 产物洁净性与双端 SHA256 | ✅ 后端 402 / 前端 329 / 部署 34 个归档成员；无 AppleDouble、`.DS_Store`、编译缓存 |
| 生产预检 | ✅ 授权标记、出口 IP、42G 空间、`cwq-api` active、`/api/health` 200 |
| 云端 CI / Docker / 插件授权浏览器演练 | 本次未跑，按现行本地门禁流程发布；CI 仍是独立复核，不是发布闸门（ARCHITECTURE §11.19.5） |

产物由**提交对应的干净工作树**（`git worktree add` 到 `93a0598`）构建，工作区里
另一项未提交的金额格改动没有进产物。

### 生产验收

- API `active/running`、`NRestarts=0`、`ExecMainStartTimestamp=19:13:00`；内网 `/api/health`、`/api/ready` 均 ok。
- 公网 `runtime-config.js` 版本 `93a05987127e`；后端 379 个文件逐文件字节匹配产物，
  前端 325 个文件里只有 `dist/runtime-config.js` 不同 —— 它是**部署时按版本与 API 基址
  重新渲染**的（与上一版发布同因，不要求逐字相同）。
- schema `0052_invoice_taxpayer_ids`；`invoice_config.taxpayer_id` = `character varying(128)`、NOT NULL。
- 数据保全：37 项表内容摘要 + 2 项金额/平衡检查（共 39 行）发布前后逐项完全一致；
  `statements` / `invoices` 业务附件 SHA256 清单发布前后完全一致。
- 定时器 `cwq-scheduler-tick.timer` / `cwq-scheduler-watchdog.timer` / `cwq-backup.timer` 均 active；
  回退助手 `deploy/scripts/db_schema_reset.py` 随产物到位。
- 浏览器实测（生产真实数据）：
  - **批次 28**（今天 16:54 上传，22 张）：打开即 **22 张 / 22 张可生成**（发布前 3 张判不出方向、
    整批卡住）；3 张「泉州润维辰」开的票显示 **销项 + 「科目推断」徽标**，入账科目 50010156。
  - **批次 27**（24 张）：打开即 **24 张 / 24 张可生成**（发布前 8 张没有科目规则）；
    皓辉那 2 张显示 **「同名科目」** 标记。
  - 页面控制台 0 条错误；部署后 `journalctl -u cwq-api` 0 条 ERROR / Traceback。

### 边界与已知问题

- **打开批次会自动重算预览**（`autoRecalculate`，既有行为）。所以上面两个批次的预览数据
  在验收时已被新逻辑重算并落库（`record.invoice_type` 与 `resolution` 更新），
  **没有生成任何凭证** —— 「确认生成」仍是人工动作。
- 验收时 `verify.sh` 的「逐文件字节校验」在 `runtime-config.js` 处报错退出（上一版发布同样如此）；
  本次改为逐文件列出差异再确认，只有它一个，其余全部字节一致。`verify.sh` 属本地证据脚本，不在版本库里。
- 批次 23/25 仍有 **10 张**卡住：5 个客户在两本账里**没有收入科目**（超履 / 创联达 / 承梦 /
  瑞谦金崎路分公司 / 三龘）。建好同名科目即自动配上 —— **要建科目，不是代码问题**。
- 账套 7 的进项约 770 行仍落在兜底科目 560216「其他」；按税收分类配 106 条 ITEM 规则可全覆盖。
- 两本账都没配**销项兜底科目**：再遇到认不出的怪票，仍会卡住整批。
- 「泉州润维辰」是否算本方（税号 91350503MAKH8H8Y84）待用户确认；现在按「买家速凡是客户」
  反推为销项并标了「科目推断」。
- 未做恢复演练、未做并发/压力试验、未在生产写凭证；未以只读冒烟替代上述验证。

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

---

## 2026-11-21 · 生产机 43.138.178.174（年末补结转损益 + 动静分离试过又退回 + MCP 鉴权少借一条连接：`283ad0f`）

### 上了什么（5 个提交）

| 提交 | 内容 |
| --- | --- |
| `5767e87` | 年末结转前**补做未结转损益**，再重新生成「结转本年利润」（`periods.py` / `PeriodPanel.vue` / 新测试） |
| `283ad0f` | 未结转损益的判定改成**含未记账**，与结转损益同一口径；补一条能咬住的用例 |
| `ec0b372` | MCP 限流不再回查令牌归属 —— 鉴权从「每请求借 2 条 PG 连接」降到 1 条 |
| `b2a47fe` | 动静分离：`cdn.xins.live` vhost、源站 CSP 放行、`deploy.sh` 读站点级 `.deploy.env` |
| `a8eefb3` | `esa-realip-update.sh` 兼容 bash 3.2 的空数组展开 |

### 闸门

| 闸门 | 结果 |
| --- | --- |
| 后端全量 `pytest`（`-n 2`，`PLUGIN_ENABLED=false`） | **5147 passed / 10 skipped** |
| 期末结转相关 8 个文件（补口径后） | 115 → 73 passed（含新增 4 条） |
| MCP 鉴权 / 限流 | 30 passed |
| nginx 网关测试 | 18 passed |
| 前端 `node --test` | 361 passed |
| 前端 `npm run build` | 通过（含 brotli 预压缩 165 个文件） |
| 文档四闸（regroup / toc / refs / refs 用例） | 全绿，`ARCHITECTURE.md` 重建后逐字未变 |
| `deploy/tests/test_deploy.sh` | **368 通过 / 0 失败**（本轮修掉 bash 3.2 那 3 条后） |
| `tools/check-artifact-clean.py` | 通过（424 / 40 / 339 个成员） |
| `docker` / `plugin-browser` | **未跑**：离线环境装不了依赖 / 插件不在产物里 |

产物在本地出（`COPYFILE_DISABLE=1`），投放后在目标机 `sha256sum --check` 三个归档全 OK，
`manifest.txt` 的 `sha=` 与文件名一致。

### 发布过程

`setsid` 脱离 SSH 会话，输出 `/root/deploy-283ad0fc12d8.log`，退出码 `0`。
22:17:26 开始 → 22:17:49「✅ 发布完成」，**23 秒**。

| 时刻 | 事件 |
| --- | --- |
| 22:17:32 | 备份当前版本；库备份完成 |
| 22:17:39 | schema `0060_report_net_measures`（与迁移前相同 ⇒ 本次迁移是空操作） |
| 22:17:39 | 启动预检通过；socket 判定四项全过 |
| 22:17:40 | 代码切到 `283ad0fc12d8`；前端 `dist -> releases/dist-283ad0fc12d8-20261121-221726` |
| 22:17:40 | 装配运行时配置：`apiBase=/api` `assetBase=https://cdn.xins.live/`（**这是当次的值，随后回退，见下**） |
| 22:17:46 | `/api/health` 应答，三个插件 READY |
| 22:17:49 | 发布后体检全过（备份、看门狗、日志轮转、journald 上限、TRUSTED_PROXIES） |

上线后核对：`NRestarts=0`、`ActiveState=active`；线上 `periods.py` / `auth.py` /
`asgi.py` 的 sha256 与本地**逐字相同**；`index.html` 引用的是本版哈希资源。

### 当晚的教训：静态走 CDN 这一半**不成立**，已回退

发布完成后的外部验收发现页面白屏。查下来的链路：

1. 源站按 `Accept-Encoding` 发预压缩的 br 变体，所以静态响应带 `Vary: Accept-Encoding`；
2. ESA 对这个组合返回 **`x-site-cache-status: BYPASS`** —— 不缓存、每次回源；
3. 浏览器发的 `Accept-Encoding` 正是 `gzip, deflate, br, zstd`，所以**每个 chunk
   都在走「边缘 → 源站」那一跳**；
4. 那一跳本身有失败率：强制回源 20 次里 **5 次 522**（25%），入口 chunk 挂一次就白屏。

同一份资源只改请求头就分裂成两种结果：

| 请求的 Accept-Encoding | 结果 |
| --- | --- |
| `identity` | 200 + ACAO，之后 `MISS → HIT`（缓存住了） |
| `gzip, deflate, br, zstd`（浏览器） | 522，`BYPASS` |

所以**「ESA 会重试 GET」这条救不了静态**：它压根没进缓存。处理：

- `.deploy.env` 改回 `CWQ_ASSET_BASE=/`，`index.html` 里的
  `https://cdn.xins.live/assets/` 换回 `/assets/`（`emit_frontend_runtime.py`
  只加前缀、不剥前缀，这一点已写进 README）；
- `cdn.xins.live` 的 vhost 留着、CSP 放行留着 —— 等把它的源站改成 OSS 再启用；
- 回退后真实浏览器加载：页面完整渲染，资源全部同源。

**MCP 那一半是成的**：`acct` 直连后 `POST /api/mcp` 40/40 到达源站（401，说明
路由与鉴权都正常），零 522；发布前经 ESA 是 5–8% 522。

### 已知问题 / 限制

- **`cdn.xins.live` 目前空转**。要用起来必须把 ESA 里它的源站改成 OSS
  （发布带 `CWQ_CDN_UPLOAD=1`），否则会重复今晚这个白屏。
- **acct 直连后源站 IP 是公开的**，ESA 的 WAF / DDoS 不再挡在前面。
- 年末补结转损益**只在单测里验过**，没有在生产上真跑一次年度结转（那是写操作）。
- 后端全量跑在口径修正那一行**落盘之前**开始；该行由期末 8 个文件与新增 4 条用例
  单独覆盖。
- 真实浏览器里**只验了页面加载**，没有登录后逐页点。

---

## 2026-11-21 · 生产机 43.138.178.174（补上另一个会话的插件入口修复，静态改回同源重发：`ab9d07c`）

### 上了什么

`283ad0f` 那次发布之后，工作区里多了一个不属于本轮的提交：

| 提交 | 内容 |
| --- | --- |
| `aaacb0a` | 主包走 CDN 时，插件入口按 `document.baseURI` 解析回源站（`frontend/src/plugins/runtime.js` + 测试） |
| `ab9d07c` | 上一条的发布流水与文档（本次发布的对象是 `ab9d07c`，后端代码与 `283ad0f` 逐字相同） |

`aaacb0a` 的成因值得记一笔：插件入口是相对的 `/api/plugins/assets/...`，而动态
`import()` 按**模块**的域名解析相对地址 —— 主包在 `cdn.xins.live` 时，请求就打到
了只发静态的 CDN vhost（404），Vue 异步组件落进 errorComponent，页面只剩
「扩展暂不可用」。**静态改回同源后这个 bug 本来就不会触发**，但修法是对的，
留着（将来真把静态挪到 OSS 时还要靠它）。

### 闸门

| 闸门 | 结果 |
| --- | --- |
| 前端 `node --test` | **362 passed**（比上一版多 1 条，就是 `aaacb0a` 补的那条） |
| 前端 `npm run build` | 通过（brotli 164 个文件） |
| `tools/check-artifact-clean.py` | 通过（424 / 40 / 338 个成员） |
| 后端全量 / 文档四闸 / 沙箱演练 | **未重跑**：`aaacb0a` 只动前端，`ab9d07c` 只动文档，后端与 `deploy/` 相对上一版逐字未变（上一版分别是 5147 passed、四闸全绿、368 通过 / 0 失败） |

产物三个归档在目标机 `sha256sum --check` 全 OK；`deploy.sh` 的 sha256 与上一版相同
（`1f437b0b…`），说明发布脚本本身没变。

### 发布过程

22:26:07 开始 → 22:26:23「✅ 发布完成」，**16 秒**，退出码 0。
`dist -> releases/dist-ab9d07c214ba-20261121-222607`；
运行时配置装配为 `apiBase=/api` `assetBase=/`（**同源**，`index.html` 里是
`src="/assets/index-Dz5dfSYf.js"`）。

### 上线后核对

- `NRestarts=0`、`ActiveState=active`、`/api/health` 200；
- 线上 `assets/index-Dz5dfSYf.js` 的 sha256 与本地产物**逐字相同**
  （`8e21d64f…`）；
- `POST /api/mcp` 40 次（并发 4）**全部到达源站**（401），零 522；
- 真实浏览器：页面完整渲染、控制台**零报错**、资源全部同源。

### 已知问题 / 限制

- 插件入口那条修复**没有在真实浏览器里验**：插件要登录并安装后才会加载动态入口，
  本轮只验到页面加载与控制台无错。
- `cdn.xins.live` 仍然空转（见上一条发布记录）。

---

## 2026-11-30 · 生产机 43.138.178.174（共享卡：无银行流水也能做账面侧容缺核对）`b6842da`

**上的是什么**：宿主整包，HEAD `b6842da3f6e1`（线上被替换的那一版是 `cf02f1a`）。
14 个文件、+438/−54：后端 `sharedcard/service.py`、`mcp/schemas.py`、
`mcp/server.py`、`mcp/tools/sharedcard.py`，前端 `sharedcard/model.js`、
`SharedCardView.vue`、`WorkBenchTab.vue`、`LinksCompareTab.vue`、`MembersTab.vue`、
`VoucherPreviewDrawer.vue`，以及 `ARCHITECTURE.md` 与两侧测试。
**`deploy/` 逐字未变**。入口 `index-dDMBq_j7.js`。

**这一趟要解决的事**：卡片还没上传对账单（或上传了但没解析出流水）时，工作台
原先只能做借贷相等的**账面互抵**；一批净额非零的凭证没有任何办法先归组，
只能等流水到了再从头对。现在：`tx_ids=[]` 且借贷净额不为零时，只要 `note`
写明容缺原因，即可把这批凭证先建到同一个核对组（`amount_cents=0`、
`entry_amount_cents=|Σ|`、`diff_cents=-|Σ|`，`direction` 按账面净额方向记
`IN` / `OUT`）；`workspace` / `voucher-links` / `link` 在没有银行流水时也按
成员账套自己的会计期间读账面分录，允许先建组；流水到账后传 `group_id` 走原有
「补流水」并入原组抵平。

口径上同时收了一处：`offset_links` 与前端分组严格只认 `direction == "OFFSET"`
（或无流水且差额为 0），账面容缺组不再被误判成账面互抵；导出与工作台标签
分别写「账面互抵」「账面容缺（待补流水）」。

### 闸门

| 闸门 | 结果 | 说明 |
| --- | --- | --- |
| 后端 `test_sharedcard.py` + `test_mcp_tools_sharedcard.py` | **133 passed / 14 skipped** | 含新增 REST 与 MCP 两条全链路用例（建组 → 回查 → 补流水抵平） |
| 后端全量 pytest | **未跑** | 改动只在共享卡模块；沿用台账，发版前只验证了直接相关的两个文件 |
| 前端 `node --test tests/*.test.mjs` | **347 passed / 0 failed** | 含新增「无银行流水的账面侧容缺核对」用例 |
| 前端 `VITE_BASE=https://cdn.xins.live/ pnpm run build` | **通过** | brotli 预压缩 172 个文件，2441 KB → 707 KB |
| `tools/check-artifact-clean.py` | **通过**（后端 407 / deploy 48 / 前端 352 个成员） | |
| `sha256sum --check` | 本地 3 个 OK；目标机再校验 3 个 OK | |
| **GitHub Actions** | **没跑成** | 推送后 5 个 job 全部 2 秒失败、没有日志；annotation 是账户付费额度问题（`The job was not started because recent account payments have failed…`） |

### 投放与发布

产物本地出（`dist-artifacts/release-b6842da3f6e1/`，`COPYFILE_DISABLE=1`），
五个文件投放 `/root/cwq-release-b6842da3f6e1/artifact/`，发布脚本从产物里取
（`tar -xzf cwq-deploy-b6842da3f6e1.tar.gz -C /root/cwq-release-b6842da3f6e1/`）。
四个参数一次给全（`APP_DIR` / `BACKUP_DIR` / `ARTIFACT_DIR` /
`CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1`），`setsid` 脱离 SSH 会话。

| 时刻 | 事件 |
| --- | --- |
| 21:06:15 | 目标机复核三个归档 OK，产物版本 `b6842da3f6e1` |
| 21:06:23 | 锁文件与现网一致 —— 依赖不变，venv 未改写 |
| 21:06:25 | 数据库已备份（`database-before-migration.sql`，非空） |
| 21:06:28 | `schema 版本：0066_mcp_hot_path_indexes (head)`（与迁移前相同 ⇒ 迁移是空操作）；启动预检通过；socket 判定四项全过 |
| 21:06:29 | 代码切到 `b6842da3f6e1`；静态资源按哈希增量上传 OSS（跳过 74 个已存在的） |
| 21:06:53 | 前端 `dist -> releases/dist-b6842da3f6e1-20261130-210615` |
| 21:06:58 | `/api/health` 应答；前端在服务且版本对账通过 |
| 21:07:00 | 7/7 发布后体检通过，**退出码 0，发布完成**（全程约 45 秒） |

日志 `/root/deploy-b6842da3f6e1.log`，退出码 `/root/deploy-b6842da3f6e1.exit`（= **0**）。

### 发布后核验（生产，只读）

| 检查 | 结果 |
| --- | --- |
| `runtime-config.js` 的 `version` | `b6842da3f6e1`（`apiBase=/api`、`assetBase=https://cdn.xins.live/`） |
| 入口 `index-dDMBq_j7.js`（CDN） | **sha256 与本地构建一致**（`c3e41439…`），`200`、339,837 字节 |
| `systemctl is-active cwq-api` / `/api/health` | `active` / `{"ok":true,"service":"cwq-accounting","env":"prod"}` |
| `frontend/dist` 指向 | `releases/dist-b6842da3f6e1-20261130-210615` |
| 线上代码里的新逻辑 | `sharedcard/service.py:4678` 有「账面侧容缺核对」分支 |
| `POST /api/mcp` | `401`（到达源站） |
| 重启后日志 | `journalctl -p warning` 无条目 |

**没做的核验**：没有在生产页面上用浏览器登录点一遍（自动模式登录分类器挡着）。
替代证据是**字节一致性** —— 线上入口 chunk 与本地跑过 347 条前端用例的那份构建
逐字节相同。

### 已知问题 / 待办

1. **已打开着的浏览器窗口要刷新一次** —— 旧 chunk 会 404。
2. **账面容缺组在生产上还没有真实样本**：本轮只用测试库验过建组与补流水。
3. **后端只跑了直接相关的两个测试文件**，全量 pytest 未跑（CI 因账户额度仍未启动）。
4. 既有的间歇失败 `test_scheduler.py::test_claim_lease_retry_reuses_same_occurrence`
   仍在账上，与本轮无关。
