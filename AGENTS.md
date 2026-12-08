# 财务记账系统（acct.xins.live）

自托管的单用户记账系统：FastAPI 后端 + Vue 前端 + PostgreSQL + MCP 工具面。
账套 = 一本账（Book），下辖 12 个期间（Period）、科目表（按年度）、凭证（Voucher）与分录（Entry）。

## 目录

| 路径 | 是什么 |
| --- | --- |
| `backend/app/` | 后端。`accounting/` 凭证与期间、`ledger/` 账簿引擎、`reports/` 报表模板、`mcp/` MCP 工具面、`api/` HTTP 路由、`models/` ORM |
| `backend/tests/` | pytest 用例 |
| `backend/migrations/` | Alembic 迁移 |
| `frontend/src/` | Vue 3 前端；`views/` 按模块分目录 |
| `frontend/tests/` | `node --test` 用例 |
| `deploy/` | 发布脚本、nginx/systemd 配置、生产机运维文档 |
| `tools/` | 文档闸门、审计脚本、桌面壳 |
| `data/` | 运行时数据（原件、插件），不入库 |

## 常用命令

```bash
# 后端用例（必须用 .venv 里的解释器）
cd backend && .venv/bin/python -m pytest -o addopts="" -n 2 tests/test_xxx.py

# 前端用例与构建
cd frontend && npm run test          # node --test tests/*.test.mjs
cd frontend && npm run build
```

后端用例要一个真的 PostgreSQL（conftest 用迁移建库，并有一批用例直接写 SQL 验触发器/约束）——
用 sqlite 跑等于没跑。本机 `-n 6` 会在建库阶段撞共享内存上限，用 `-n 2`。
本机 `.env` 里的 `PLUGIN_ENABLED` / `MCP_REPORT_WRITES_ENABLED` 会让一部分用例 ERROR，
跑测试时带 `PLUGIN_ENABLED=false MCP_REPORT_WRITES_ENABLED=false`。

## 硬约束（读代码看不出来，只能靠人判断）

1. **金额用字符串承载两位小数**，不用 float，不用 Decimal 直接进 JSON。负数是红字（冲销）。
2. **所有取数必须复用账簿引擎**（`backend/app/ledger/engine.py`），不要另写一份聚合 ——
   账簿与报表的口径由它固定，另写就会分裂。
3. **时间戳一律 UTC**，展示层再转本地。
4. **口径分歧先问用户**，不要替用户决定。报表（界面/打印/导出/REST）**默认含未记账凭证**
   （2026-12-08 起，与总账/明细账/科目余额表三页一致；显式传 `include_unposted=false`
   仍是只含已记账）；工作台看板仍只看已记账 —— 要不要一起改，先问用户。
   报表口径与账簿口径的差别（损益排除结转凭证）原样保留，不许"顺手统一"。
5. **不碰生产**：只读探针可以，改生产数据、重启生产机要用户明确授权。
6. **改完写用例**：新逻辑（分支、循环、解析、金额、安全）必须留一条测试。

## 提交

中文 Conventional Commits：`fix(账簿): …`、`feat(mcp): …`、`docs(发布流水): …`。
一个功能提交后面跟一条 `docs(发布流水): 记下这一趟（<sha>）` 的流水提交。
