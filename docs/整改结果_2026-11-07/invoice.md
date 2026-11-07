# invoice 组整改结果（F21–F24）

- 工作区：`/Volumes/KIOXIA/home/Documents/ChatGPT/财务记账系统/.claude/worktrees/sad-lalande-9a47f1`
- 基线 HEAD：`34c4e69`
- 组 key：`invoice`；编号：F21、F22、F23、F24
- 文件所有权内改动：`backend/app/invoice/service.py`、`backend/app/invoice/ocr_client.py`、`backend/tests/test_invoice_reparse.py`、新增 `backend/tests/test_invoice_overrides.py`、新增 `backend/tests/test_invoice_ocr_pages.py`
- 未修改公共 API schemas、报告、台账、分工总表或其他组结果；工作区里其他文件的改动属于并行组，本组未触碰。

## 一、测试命令与真实结果（先说这个）

本阶段禁止任何会连接数据库的测试/初始化清理测试库。`backend/tests/conftest.py` 的
`_test_database` 是 session 级 autouse 夹具（建库 + `DROP SCHEMA public CASCADE`），
所以本阶段**没有运行 pytest**。

已运行的验证（不连数据库）：

1. 语法/导入检查：
   `backend/.venv/bin/python -m py_compile app/invoice/service.py app/invoice/ocr_client.py app/invoice/parser.py tests/test_invoice_ocr_pages.py tests/test_invoice_overrides.py tests/test_invoice_reparse.py`
   → 退出码 0，**通过 6/6 个文件**。
2. 纯函数/带桩回归脚本（直接在 `backend/` 下用项目 venv 执行，等价于新增纯函数用例的断言；
   未走 pytest，因此不会触发 conftest 的建库/删库）：
   - 覆盖：F21 `_override` 持久化+请求值合并与科目 id 收集；F22 落库覆盖项原样迁移；
     F23 空页占位、无空页不变、全空仍报错、OCR 兜底页码按真实页序；
     F24 排除行后 base/tax/total 重算、不排除时不变、票面合计缺失时按剩余行重算、
     排除后进项凭证借贷平衡。
   - 结果：**13 passed, 0 failed**。
3. 对账单 OCR 调用方兼容性（空页占位）：
   `_grid_from_ocr_markdown([""]) is None` / `["", ""] is None` → **通过 2/2**，
   与修改前“空页被跳过”的结论一致。

已写、**未运行**的数据库回归（留收口阶段隔离后串行执行）：

- `backend/tests/test_invoice_overrides.py`（F21：`test_落库的逐项科目重算后仍然有效`；
  F24：`test_排除明细行后按剩余金额记账而不是票面全额`，另含纯函数 `test_排除行后金额税额从票面合计里扣掉`）
- `backend/tests/test_invoice_reparse.py`（F22：`test_重新解析保留上次落库的人工覆盖项`）
- `backend/tests/test_invoice_ocr_pages.py`（F23：纯函数，2 条；本阶段脚本已等价执行通过）
- 收口阶段建议命令（测试库基名按分工：`inv_fix_test`，安全隔离后执行）：
  `cd backend && CWQ_TEST_DATABASE_URL=postgresql+psycopg://.../inv_fix_test pytest tests/test_invoice_overrides.py tests/test_invoice_reparse.py tests/test_invoice_ocr_pages.py -p no:xdist`
- **以上 3 个测试文件本次未运行任何一条 pytest 用例，不能算已通过。**

## 二、逐编号状态

### F21 · 已改待验证

- 状态：代码已修，DB 回归已补，本阶段未运行。
- 实际变更：
  - `backend/app/invoice/service.py:796`：把 `_saved_overrides_by_record(...)` 提到覆盖科目预加载之前。
  - `backend/app/invoice/service.py:803-807`：`override_subject_ids` 同时收集“这次请求的覆盖项”和“落库的覆盖项”，
    统一走 `_subject_ids_in(...)` + `_ensure_leaf_subjects(...)` 预加载；落库项仍是先经
    `_saved_overrides_by_record` 按“本账套 + 启用 + 末级”消毒，不会因历史停用科目拖垮批次。
- 回归：`backend/tests/test_invoice_overrides.py:46`
  - 第一次预览带 `line_subjects` → READY 且落库；第二次**不带覆盖项**重算仍 READY 且科目保持。
  - 旧实现下第二次预览会把落库逐项科目判成“第 1 行指定了无效科目”并 REJECTED（按原报告触发路径推理，未运行 DB 用例验证）。
- 未覆盖/风险：只能验证可用的落库科目；若科目在两次预览之间被停用，仍按既有设计回落规则/配置科目（`_sanitize_saved_override`），不会报错。

### F22 · 已改待验证

- 状态：代码已修，DB 回归已补，本阶段未运行。
- 实际变更：`backend/app/invoice/service.py:2068-2070`
  - `carried` 从“只取本次请求里的覆盖项”改为 `_override(record, overrides, saved.get(record.id))`，
    即**落库的 + 这次传进来的**合并；落库那份先经 `_saved_overrides_by_record` 消毒（不可用科目剔除）。
- 回归：`backend/tests/test_invoice_reparse.py:260`
  - 先带 `invoice_type=OUTPUT` + 逐项科目预览落库，再**不带覆盖项**重新解析，断言新记录仍为 OUTPUT 且逐项科目保留。
  - 旧实现重解析后回退 INPUT、逐项科目丢失（按原报告触发路径推理，未运行 DB 用例验证）。
- 未覆盖/风险：`carried` 仍按行下标迁移；若重新解析出的明细行数变少，越界行下标在预览里自然无效（不在本次范围）。

### F23 · 已修复且已验证（纯函数路径）

- 状态：代码已修；`_markdown_pages` 的页序与全空报错、解析层页码映射均已用不连库脚本验证通过。
- 实际变更：
  - `backend/app/invoice/ocr_client.py:316-330`：页数上限按 **layout（PDF 页）** 计数；没有文字的页
    追加 `""` 占位，列表下标与 PDF 页号一致；全空结果仍报“没有找到页面文本”。
  - `backend/app/invoice/parser.py` 无需改动：OCR 列表已补位后 `enumerate(ocr_pages)` 的下标即真实页号；
    文本层路径本来就一页一条（失败也留空串），两条路基准一致。
- 回归：`backend/tests/test_invoice_ocr_pages.py:27`（空页占位）、`:38`（OCR 兜底页码）；
  已用等价脚本执行：`["第一页", "", "第三页"]`、有文字的页落在 `page_index=1`，**通过**。
  - 旧实现 `_markdown_pages` 返回 `["第一页", "第三页"]`，第二页内容会被记成 `page_index=0`（按原报告机制推理）。
- 调用方核对（重点要求）：
  - `backend/app/invoice/parser.py`（发票）：使用列表下标作页码，补位后正确。
  - `backend/app/bankstatement/service.py::_grid_from_ocr_markdown`（对账单）：逐页处理，空串页被
    `if not found: continue` 与去空行逻辑跳过，输出与修改前一致；已用 `[""]` 验证返回 `None`。
  - 网络访问权限未改动：没有新增 URL、请求或绕行校验。
- 未覆盖/风险：如果 OCR 服务**完全不返回**空白页的 layout（不是返回空文本，而是整页缺失），
  本修复只能处理“layout 存在但 text 为空”的情况；要覆盖那种情况必须额外读 PDF 页数并按页对齐
  （API 没给页码），本次不扩展。

### F24 · 已改待验证

- 状态：代码已修；纯函数口径已用不连库脚本验证，端到端预览回归（需 DB）已补但未运行。
- 实际变更：
  - `backend/app/invoice/service.py:726-756`：新增 `_booked_totals(meta, lines, excluded)`，
    明确“人工排除行不入账”后的金额/税额处理：票面解析出的 `total_excl_tax` / `total_tax` /
    `total_incl_tax` 分别扣掉被排除行的 `amount` / `tax` / `amount+tax`；票面字段缺失（0）时
    仍按剩余行重算；结算分录与税额分录都基于这套合计。
  - `backend/app/invoice/service.py:917`：`_build_preview` 改用 `_booked_totals(...)`。
  - 保留 `exclude_lines` 输入能力（未删除、未静默忽略），只是把“排除后的合计”算对。
- 回归：`backend/tests/test_invoice_overrides.py:73`（纯函数，脚本已过）、`:85`（DB 端到端）。
  - 端到端用例：两张明细 10.00+5.00、税额 0.90、合计 15.90，排除第一行 → base/tax/total
    为 5.00/0.30/5.30，进项凭证借=贷=5.30，READY。
  - 旧实现仍按票面全额 15.90 记结算，明细只剩 5.00 → 差额 10 元报“各项目金额合计不一致”+
    “分录借贷不平”并 REJECTED（按原报告触发路径推理，未运行 DB 用例验证）。
- 决策假设：排除行按“该行原本对票面合计的贡献”扣减。若某张票的票面合计本来就不含该行
  （异常数据），会扣多；此时 `金额校验不一致` 仍会把这张票标红，不会静默写错账。
- 未覆盖/风险：前端没有 `exclude_lines` 入口（与现状一致，仅 API 可达）；全部行被排除时按
  “没有可入账的发票明细 / 发票金额为 0”标红，属预期。

## 三、交接 / 依赖

- 无公共 API schema 变更，无跨组接口需求。
- 唯一交给收口阶段的动作：在安全隔离、串行环境下运行上述 3 个测试文件（含 DB 用例），
  并确认 `test_invoice_ocr_pages.py` 与新纯函数用例全绿。
