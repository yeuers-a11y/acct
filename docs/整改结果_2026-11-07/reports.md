# reports · 报表求值与打印（F06–F12、F63）

- 组 key：`reports`，组名「报表求值与打印」
- 负责编号：**F06、F07、F08、F09、F10、F11、F12、F63**
- 工作区：`.claude/worktrees/sad-lalande-9a47f1`（基线 `34c4e69`），未切分支、未提交、未推送、未建 PR、未碰生产数据。
- 文件边界：`backend/app/reports/*`、`backend/app/api/reports.py`、`backend/app/api/printing.py`、`backend/app/printing/*`、`frontend/src/views/report/ReportView.vue`、报表/打印用例。
- 本阶段**没有连接过数据库**、没有建库/清库、没有跑全量 pytest。所有需要数据库的回归**已写未跑**，交收口阶段在隔离库里串行执行。

---

## 一、测试命令与真实结果

### 1.1 已运行（纯函数 / 静态 / 前端，不连数据库）

```bash
cd backend
PYTHONPATH=. .../backend/.venv/bin/python -m pytest --noconftest -p no:cacheprovider -o addopts="" -q \
  tests/test_report_subject_codes.py \
  tests/test_print_report_notices.py \
  tests/test_print_html_row_gate.py
```

**结果：23 passed，0 failed（0.63s）**，逐文件：

| 文件 | 用例数 | 结果 |
|---|---|---|
| `backend/tests/test_report_subject_codes.py`（新） | 15 | 15 passed |
| `backend/tests/test_print_report_notices.py`（新） | 6 | 6 passed |
| `backend/tests/test_print_html_row_gate.py`（新） | 2 | 2 passed |

`--noconftest` 是有意的：仓内 `backend/tests/conftest.py` 有 session 级 autouse 夹具会建库并 `DROP SCHEMA public CASCADE`，本阶段禁止碰数据库。

```bash
cd frontend && node --test tests/report_route_and_caliber.test.mjs
```

**结果：7 passed，0 failed**（`node --test` 报 1 个测试文件通过，文件内自计数 7 passed / 0 failed）。

```bash
cd frontend && node tests/check_syntax.mjs
```

**结果：237 files passed**。

```bash
cd backend && .../backend/.venv/bin/python -m py_compile \
  app/reports/formula.py app/reports/evaluate.py app/reports/importer.py \
  app/api/reports.py app/api/printing.py app/printing/excel.py app/printing/template.py
```

**结果：COMPILE_OK**（无输出即通过）。

```bash
cd backend && PYTHONPATH=. .../backend/.venv/bin/python - <<'PY'
from app.main import app
sch = app.openapi()
print(sch["paths"]["/api/reports/{template_id}/cells"]["put"]["requestBody"]["content"]["application/json"]["schema"].get("maxItems"))
PY
```

**结果**（真实输出）：

```
save_cells maxItems: 16000
/api/books/{book_id}/print/report.html -> [('include_unposted', False)]
/api/books/{book_id}/print/report.xlsx -> [('include_unposted', False)]
```

这一步只生成 OpenAPI 文档，**不建连接、不建表**。

### 1.2 已写、本阶段未运行（需要 PostgreSQL 测试库，收口阶段执行）

只用 `--collect-only` 确认可收集、可导入，**没有执行任何一个**：

| 文件 | 收集数 | 说明 |
|---|---|---|
| `backend/tests/test_audit_fix_report_fixes.py`（新） | 8 | F06/F07/F10/F11/F12 的端到端回归 |
| `backend/tests/test_audit_fix_report_template_audit.py`（改） | 17 | 既有列口径审计用例，按 F07 调整前置条件 |
| `backend/tests/test_audit_coverage.py`（改） | 13 | 既有覆盖度用例，按 F07 调整「改口径」步骤 |

> 这些用例依赖 `conftest.py` 的 `client / auth / db / book / periods / make_voucher` 夹具，必须由收口代理在**安全隔离的库**里串行跑。本报告**不声称**它们已通过。

---

## 二、逐编号状态

### F06 · P1 · 科目编码提取收成一份 —— 已修复且已验证（纯逻辑）/ 端到端已改待验证

**缺陷**：缺科目提示只认 `科目("编码",…)`，而报表设计器主路径产出的是简写 `("编码","口径")`；指向不存在科目的报表按 0 计算、合计静默少一块，`notices` 里却一句话都没有。同时「从公式里找科目」的判据在 evaluate / importer / 导入映射三处各写一条正则，互不认识，且正则会在字符串字面量里误抓（`IF(A1=1,'科目("9999")',0)` 会被当成一次取数）。

**变更**：

- `backend/app/reports/formula.py:202`（`Token` 增 `start`/`end` 位置）、`:297` `_is_shorthand_subject_open`、`:332` `_scan_tokens`、`:341` `subject_calls`、`:360` `subject_codes`、`:369` `replace_subject_codes`
  —— 用**词法记号**而不是正则判断简写：`(` 后面是字符串记号且有顶层逗号才算一次科目取数（与 `Parser._is_subject_args` 同一判据）。字符串字面量里的 `科目("9999")` 不是记号，不会被提取。
- `backend/app/reports/evaluate.py:39`（改 import）、`:212-224`（`missing_subject_codes` 改用 `subject_codes`）
- `backend/app/reports/importer.py:27,54-56`（本文件的 `subject_codes(cells)` 改为委托共享实现）
- `backend/app/api/reports.py:586`（导入映射从 `re.sub` 改成 `replace_subject_codes(cell.formula, mapping)`，完整/简写两种写法都替换）

**回归**：`backend/tests/test_report_subject_codes.py`（15 例，纯函数，本阶段**已跑 15 passed**）——完整/简写提同一个编码、多科目去重保序、字符串字面量不误抓、`("1001")` 不算取数、词法错时安静返回空、映射替换两种写法且不碰字面量。

**端到端**：`backend/tests/test_audit_fix_report_fixes.py::test_设计器简写公式的缺科目提示真的出现在render里`（**已写未跑**）：简写公式指向 `9999` → render 的 `notices` 里出现 `TEMPLATE_SUBJECTS_MISSING` 且 `codes == ["9999"]`，该格值为 `0.00`。

**未覆盖/风险**：词法能过但括号没闭合的公式（`科目("1001"`）仍能提出编码（有意为之：缺科目提示仍有意义），但它无法通过 `_check_formula` 的语法校验，不会被存进库。`subject_codes` 对超大公式是 O(n)，没有做缓存；报表公式都是短串，未构成风险。

---

### F07 · P2 · 列口径与公式取数口径不一致 —— 已修复且已验证（判据与前端协议）/ 端到端已改待验证

**缺陷**：列上的 `kind` 是「这一列算的是什么」的口径声明，公式里的取数口径是实际口径，两者可以不一致且以前没有任何一处校验 —— 列头写着「已排除结转」，公式取的却是含结转的期末余额，数字与提示对不上。

**决策假设**：选**校验**方案，不自动改写用户公式。理由：任务明确要求「不静默改变用户公式」，而自动把 `("1001","期初余额")` 改写成 `("1001","期末余额")` 正是静默改变用户公式；改口径时自动改这一列的公式同样是。因此做法是**在写库前拦下并说清是哪一格对不上**，让用户自己决定改哪边。

**变更**：

- `backend/app/reports/evaluate.py:96` `KIND_MEASURES`、`:108` `caliber_conflicts(src, kind)`
  —— 把「口径 → 允许的取数口径字面量」做成一张表，`caliber_conflicts` 只看**字面量**口径；`科目("1001",A1)` 这类动态参数保存期判断不了，放行给求值期；`合计(B2:B8)`、`C1-C2` 这类单元格引用不参与判断；`FORMULA` 列什么口径都允许。
- `backend/app/api/reports.py:363-405`（`save_cells`）：在任何写库动作之前，逐条校验「重复坐标 → 400」「语法 → 400」「口径冲突 → 400（报第几行第几列、冲突口径、这一列允许的口径）」。
- `backend/app/api/reports.py:1161-1200`（`update_col`）：改 `kind` 时先扫这一列已有公式，有冲突就 400 并指出行号，**`col.kind` 保持原值**；空列（没有公式）改口径照常允许。
- `frontend/src/views/report/ReportView.vue:514`（`colKindHint` 改成说明「改它不会改已有的公式；两者不一致时保存会被拒绝」）、`:1051`（`changeColKind` 加 `try/catch`：后端拒绝时弹 `ElMessageBox.alert` 显示后端 `detail`，**不写 `col.kind`、不 return 之前改本地状态**）。

**回归**：

- `backend/tests/test_report_subject_codes.py`（纯函数，**已跑通过**）：`caliber_conflicts` 的六种口径判定、单元格引用不参与、动态参数放行、`KIND_MEASURES` 集合完整。
- `frontend/tests/report_route_and_caliber.test.mjs`（**已跑 7 passed**）：`changeColKind` 走 catch → 弹窗 → 在 `return` 之前不改 `col.kind`；`saveAll` 把后端整批拒绝原因摆到人眼前。
- `backend/tests/test_audit_fix_report_fixes.py`（**已写未跑**）：保存口径冲突公式 → 400 且原公式不动；改列口径有冲突 → 400 且 `col.kind` 不动；空列改口径 → 200。

**未覆盖/风险**：口径表 `KIND_MEASURES` 是按当前 `COL_KINDS` 的六种受管口径写的；新增口径时**必须同时补这张表**，否则新口径的列在保存期不拦（不报错，但也不拦得住口径漂移）。用户若确实想要「期末余额列里放期初余额公式」，现在必须先把列口径改成 `BALANCE_OPENING` 或把公式改过来 —— 这是有意的摩擦，不是回归。

---

### F08 · P2 · 打印件与 Excel 导出件必须带口径说明 —— 已修复且已验证

**缺陷**：网页上有「损益列已排除结转凭证」「模板引用的编码不存在」的提示，打印出来 / 导出去的纸上却一个字都没有 —— 结转过的那个月，纸面利润表与总账差一笔结转凭证、缺科目的格子印成 `0.00`，没有任何解释。

**变更**：

- `backend/app/printing/excel.py:1116-1125`：`report_excel` 在错误块之后追加「口径说明：」块，逐条写 `notice["text"]`。走 `_text()`，用户可控文本以 `=` 开头时加前导单引号，不会变成可执行公式。
- `backend/app/printing/template.py:1150` `_notices_html`、`:1169` `render_table_page(..., *, notices=None)`、`:962-963` CSS `.doc-notices`、`:1263` 渲染点（表尾、页脚之前）。文本全部过 `_esc()`，尖括号被转义。
- `backend/app/api/printing.py:1429,1455`（`_render_scope` 的 REPORT 分支）：`evaluate(...)` → `pv.visible_report_payload(...)` → `render_table_page(..., notices=payload.get("notices"))`。

**回归**：`backend/tests/test_print_report_notices.py`（**已跑 6 passed**）：Excel 带出两条提示、没有提示时不凭空加块、提示文本写成纯文本（`'=HYPERLINK…`）；HTML 带出提示块、尖括号被转义（`&lt;script&gt;`、无裸 `<script>alert`）、无提示时不渲染提示块。

**未覆盖/风险**：`notices` 是 `evaluate()` 的数据契约，`visible_report_payload` 用 `{**payload, …}` 透传，已核对未丢字段。Excel 的「口径说明」写在表格**下方**而不是页眉 —— 与 Excel 通道已有的错误块位置一致。若以后新增别的打印范围（总账/明细账）也需要口径说明，需另行传入 `notices`，本轮未做（总账/明细账本来就没有 `evaluate` 的 notices）。

---

### F09 · P2 · HTML 打印的行数闸必须在渲染之前 —— 已修复且已验证

**缺陷**：总账/明细账的 `total_rows` 闸放在整册 `docs` 拼完之后。十几万行的明细账会先拼出几百 MB 的 HTML 字符串，闸才说「超限了」—— 它想防的内存吃光照样发生。

**变更**（`backend/app/api/printing.py`）：

- `:1097-1117` `_render_ledger_book`：第一遍只收行（`sheets` + `total_rows`），**过闸之后**第二遍才开始渲染。
- `:1223-1244` `_render_detail_ledger_book`：`books` 本来就带全部行，先算 `planned`/`total_rows`，**过闸之后**才开始 `render_ledger_book_page`；原来放在渲染之后的闸删掉。
- 两处沿用 Excel 通道同一把尺：`xl.MAX_EXPORT_ROWS`（50 000 行），超限抛 `xl.ExportTooLarge` → HTTP 413（`_print_too_large`）。

**回归**：`backend/tests/test_print_html_row_gate.py`（**已跑 2 passed**）：把取数换成假数据、把 `render_ledger_book_page` 换成记录调用的哨兵 —— 总账/明细账各断言 `ExportTooLarge` 抛出**且** `calls == []`（渲染函数一次都没被调用）。

**未覆盖/风险**：总账通道第一遍仍会把每个科目的行**取进内存**（只是还没拼成 HTML）。要连取数也掐住需要改成流式/分页取数，那是更大的改动，本轮没做；闸的作用从「防拼几百 MB 字符串」降级为「防超量输出」。明细账通道的行本来就一次性取全，本轮未改变其内存特征。

---

### F10 · P2 · 保存公式的入参数量上限 —— 已修复且已验证（接口契约）/ 端到端已改待验证

**缺陷**：`save_cells` 的入参是裸 `list[CellIn]`，没有长度上限。一个请求可以带着几十万条进来，每条一次 SELECT + INSERT，全在同一个事务里把库按住几分钟，并在 `report_cell` 灌进永远不会被渲染的垃圾行。

**变更**：

- `backend/app/api/reports.py:39-40`：`MAX_SAVE_CELLS = 16000` + `SaveCellsIn = Annotated[list[CellIn], Field(max_length=MAX_SAVE_CELLS)]`。
  口径与 `app/reports/import_schema.py` 的 `ImportCell` 列表**完全一致**（同样 16000），不另发明一个数。
- `backend/app/api/reports.py:363`：`save_cells` 的入参改成 `SaveCellsIn`。

**回归**：

- OpenAPI 实测：`save_cells` 请求体 `maxItems: 16000`（见 §1.1）。
- `backend/tests/test_audit_fix_report_fixes.py::test_一次提交超过一万六千格被422拒绝且一行都没写`（**已写未跑**）：16001 条 → 422，且那一格仍不存在。

**未覆盖/风险**：这是**请求体级**校验，超长请求在进业务逻辑前就被 FastAPI/Pydantic 挡掉（422），因此不占事务、不写库。既有调用方（前端设计器 `saveAll`）一次最多提交当前页的改动，远小于 16000，**契约变化不影响既有调用方**。16000 这个数与导入模板一致；若将来导入上限调整，这里要同步。

---

### F11 · P3 · 报表打印/导出要能带未记账凭证 —— 已修复且已验证（契约）/ 端到端已改待验证

**缺陷**：`print_report` / `export_report` 两条报表通道都把 `include_unposted` 写死成 `False`，用户没法在一张纸上同时看「已记账 + 未记账」的口径。

**变更**：

- `backend/app/api/printing.py:1607-1618`（`print_report`）：新增 `include_unposted: bool = Query(False)`，透传给 `_render_scope`。
- `backend/app/api/printing.py:1838-1851`（`export_report`）：同上，透传给 `evaluate`。
- `backend/app/api/printing.py:1429`（`_render_scope` 的 REPORT 分支）：`evaluate(db, report_template_id, book, period, include_unposted)` —— 从写死的 `False` 改成透传。`_render_scope` 本身**早就有** `include_unposted` 形参（凭证/总账/明细账在用），本次只是让报表通道也用上它，没有新增签名项。

**回归**：

- OpenAPI 实测：两条路径都出现 `include_unposted`，默认 `False`（见 §1.1）。
- `backend/tests/test_audit_fix_report_fixes.py::test_报表打印与导出支持include_unposted`（**已写未跑**）：造一条未记账凭证 → 带开关时 HTML 与 xlsx 都出现 `500.00`，不带时都不出现。

**未覆盖/风险**：默认值 `False` 与改动前完全一致，**既有调用方（前端 `printParams` / `downloadFile` 不带这个参数）行为不变**。前端 UI 本轮**没有**加这个开关（任务未要求）；接口已经具备，前端要接随时加一个查询参数即可。

---

### F12 · P2 · 同一请求里的重复坐标 —— 已修复且已验证（判据）/ 端到端已改待验证

**缺陷**：`save_cells` 的 session 是 `autoflush=False`，所以同一个请求里重复提交同一坐标时，循环里的 SELECT **看不到本轮 add 的行** —— 新建时会撞 `uq_report_cell`，改同一格两次时审计的 `before` 会被中间值覆盖（审计留的「改前原公式」不再是改前的）。

**变更**（`backend/app/api/reports.py:363-420`）：

- **写入前**用 `seen: set[tuple[int, int]]` 判重复，重复即 400（报「第几行 / 第几列」），**一条都不写**。
- 把「逐条 SELECT」换成**一次性快照查询**：`existing = {(row_no, col_no): cell for cell in <该模板全部格子>}`，再走更新/新增循环。审计 `before` 取自这份快照，因此一定是**改前**的原公式。
- 顺带把 N+1 查询压成 2 条（一次列口径 + 一次格子快照）。

**回归**：

- `backend/tests/test_audit_fix_report_fixes.py::test_同一请求重复坐标被400拒绝_审计before保留原公式`、`::test_重复坐标指向不存在的格也不会半插入`（**已写未跑**）：重复坐标 → 400、原公式不动、`AuditLog.before["r2c3"]` 仍是原公式；指向不存在的格 → 400 且**没有半插入**。

**未覆盖/风险**：重复坐标是**同一请求内**的判据；跨请求覆盖同一格是正常的「保存」语义，仍按最后写入生效并留审计。「一个请求 16000 格 × 全模板格子数」的快照查询在极端模板上是一次性读全表（原来也是逐条查，只是量小），对超大模板的内存占用比原来高一点 —— 换来的是 `before` 正确与请求放大消失，划算。

---

### F63 · P3 · 地址栏换报表时页面要跟着换 —— 已修复且已验证

**缺陷**：`/reports/:id` 是同一个路由，`route.name` + `bookId` + `periodId` 都没变，MainLayout 的 `viewKey` 不变、`router-view` 不重挂。只改 URL（浏览器前进/后退、别的入口跳转）时，页面上仍是原来那张表，而打印（`printParams` 用 `templateId`）与设计模式的写操作都跟着屏幕上的那张走 —— 与地址栏不一致。

**变更**（`frontend/src/views/report/ReportView.vue:1201-1214`）：

```js
watch(() => route.params.templateId, (id) => {
  const n = Number(id || 0)
  if (n === templateId.value) return   // 自己触发的替换不重载 → 不会形成循环
  templateId.value = n
  dirtyKeysReset()
  load()
})
```

- 复用**既有的** `useLatestLoad` 守卫（`load()` 内部 `await run()` + `isStale(res)`），**没有另造一套**防竞态逻辑。
- **没有** `router.replace`，因此不会形成「改路由 → watch → 改路由」的循环。
- `id` 相等时直接 return：`onTemplateChange`（下拉切换）与 `ensureOwnCopy`（复制内置表）都是先改 `templateId.value` 再 `router.replace`，watch 触发时 `n === templateId.value`，不会二次 `load()`。

**回归**：`frontend/tests/report_route_and_caliber.test.mjs`（**已跑 7 passed**）：存在 `route.params.templateId` 的 watch；watch 里有 `Number(id || 0)` 与 `if (n === templateId.value) return`、**不含** `router.replace`；切换时 `dirtyKeysReset()` + `load()`；`load()` 仍走 `run()`/`isStale()`。

**未覆盖/风险**：这是源码级回归（沿用仓内既有写法），**没有跑整页行为测试**（要起前端 dev server + 后端，成本超出本阶段）。`dirtyKeysReset()` 会丢弃未保存的公式改动 —— 这是对的（那些改动属于上一张表），但用户若在「未保存」状态下被外部跳转到另一张表，改动会消失且没有提示；本轮不额外加确认框。

---

## 三、留给收口代理的接口/契约变化

1. `PUT /api/reports/{template_id}/cells` 的请求体**新增 `maxItems: 16000`**（`backend/app/api/reports.py:39-40`）。既有调用方不受影响（前端一次只提交当前页改动）。
2. `GET /api/books/{book_id}/print/report.html` 与 `GET /api/books/{book_id}/print/report.xlsx` **新增可选查询参数 `include_unposted`**（默认 `false`，与改动前行为一致）。前端本轮未接。
3. `render_table_page()` 新增**仅关键字**参数 `notices`（`backend/app/printing/template.py:1169`），不传时页面输出与从前逐字节一致。
4. `app.reports.formula` 新增导出：`subject_calls` / `subject_codes` / `replace_subject_codes`；`app.reports.evaluate` 新增 `KIND_MEASURES` / `caliber_conflicts`。**新增列口径时必须同步 `KIND_MEASURES`**，否则新口径在保存期不拦。

## 四、收口阶段要跑什么

```bash
# 需要 PostgreSQL 测试库；必须串行、隔离库，不要并发重置共享 cwq_test
cd backend
PYTHONPATH=. .../backend/.venv/bin/python -m pytest -p no:cacheprovider -o addopts="" -q \
  tests/test_audit_fix_report_fixes.py \
  tests/test_audit_fix_report_template_audit.py \
  tests/test_audit_coverage.py \
  tests/test_report_subject_codes.py \
  tests/test_print_report_notices.py \
  tests/test_print_html_row_gate.py
```

前三个文件**本阶段只做过 `--collect-only`**（8 + 17 + 13 = 38 个用例可收集），一个都没执行；后三个文件已在本阶段跑过（23 passed）。

## 五、变更文件清单

后端（生产代码）：

- `backend/app/reports/formula.py`
- `backend/app/reports/evaluate.py`
- `backend/app/reports/importer.py`
- `backend/app/api/reports.py`
- `backend/app/api/printing.py`
- `backend/app/printing/excel.py`
- `backend/app/printing/template.py`

前端：

- `frontend/src/views/report/ReportView.vue`

用例：

- `backend/tests/test_report_subject_codes.py`（新）
- `backend/tests/test_print_report_notices.py`（新）
- `backend/tests/test_print_html_row_gate.py`（新）
- `backend/tests/test_audit_fix_report_fixes.py`（新，需库，未跑）
- `backend/tests/test_audit_fix_report_template_audit.py`（改）
- `backend/tests/test_audit_coverage.py`（改）
- `frontend/tests/report_route_and_caliber.test.mjs`（新）

未改动：`项目审查报告_2026-11-07.md`、`docs/整改台账_2026-11-07.md`、`docs/整改分工_2026-11-07.md`、其他组的整改结果文件、`backend/tests/conftest.py`、`backend/pytest.ini`、`requirements*.txt`。
