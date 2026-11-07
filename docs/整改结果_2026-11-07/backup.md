# backup · 备份恢复与部署（F52–F58）

基线：`34c4e69`（主会话已核实）。工作区：`.claude/worktrees/sad-lalande-9a47f1`。
本阶段只改代码、补用例并做不写库的验证；所有连接数据库的回归**已写未跑**，留收口阶段在安全隔离后串行执行（本组测试库基名 `bk_fix_test`）。
未提交、未推送、未部署、未操作生产数据。

## 一、测试命令与真实结果

### 已运行（不连数据库）

```bash
cd backend
PYTHONPATH=. /…/backend/.venv/bin/python -m pytest --noconftest -o addopts="" -q \
  tests/test_escape_hatches.py \
  tests/test_maintenance_retention.py::test_环境变量不能把备份保留期降到31天以下 \
  tests/test_maintenance_retention.py::test_备份保留期设零仍然表示不删 \
  tests/test_maintenance_retention.py::test_其他表的覆盖值不受备份下限影响 \
  tests/test_reviewfix_backup_upload.py::test_工作目录只清理自己过期的明文临时文件 \
  tests/test_backup_oss.py::test_clear_access_key_sentinel_does_not_fall_back_to_env
```

结果：**18 passed，0 failed**（0.76s）。`--noconftest` 有意绕开会建库/清库的共享 conftest；这组用例不建立任何数据库连接。

静态检查：

```bash
python -m py_compile 上述改动的 .py 文件            # COMPILE_OK
bash -n deploy/deploy.sh                            # BASH_OK
git rev-parse --abbrev-ref HEAD                     # claude/sad-lalande-9a47f1
git rev-parse --abbrev-current HEAD                 # 复现旧缺陷：输出 "--abbrev-current" + 整串 sha
```

`deploy/tests/test_deploy.sh` 已启动（沙箱、不连库），240 秒内未跑完被终止；**不记为通过**，F56/F57 的验证以上面的定向断言与 `test_escape_hatches.py` 为准。

### 已写、本阶段未运行（需要数据库，收口阶段执行）

- `backend/tests/test_backup_oss.py::test_round_trip_restores_posted_voucher_in_a_locked_period`
- `backend/tests/test_backup_oss.py::test_failed_restore_rolls_back_and_keeps_guard_triggers_enabled`
- `backend/tests/test_backup_oss.py::test_clear_access_key_does_not_fall_back_to_env`
- `backend/tests/test_plugin_backup.py::test_book_archive_excludes_user_scope_tables`
- `backend/tests/test_plugin_backup.py::test_restore_rejects_user_scope_rows_injected_into_a_book_archive`

## 二、逐编号状态

### F52 · P0 · 已改待验证

- 变更：
  - `backend/app/backup/export.py:824-872`：新增 `_RESTORE_GUARD_TRIGGERS`（仅 `voucher.trg_voucher_guard`、`entry.trg_entry_lock_guard`）、`_pg_trigger_exists()` 与 `_guard_triggers_suspended()`。只在恢复事务内 `ALTER TABLE ... DISABLE TRIGGER`，退出时 `ENABLE`；异常时若事务已中止则不掩盖原始异常（回滚会撤销 DISABLE）。
  - `backend/app/backup/export.py:930`：插入循环整体包在该上下文里；恢复结束/回滚后两条具名护栏都保持启用。
- 明确没有：全局关触发器、`session_replication_role`、关闭外键/余额校验/其他护栏。
- 回归：
  - `test_round_trip_restores_posted_voucher_in_a_locked_period`（`backend/tests/test_backup_oss.py:463`）：已记账凭证 + 已结账期间往返，提交后断言 `pg_trigger.tgenabled` 两行均为 `O`。
  - `test_failed_restore_rolls_back_and_keeps_guard_triggers_enabled`（同文件 `:500`）：对着已有数据恢复触发主键冲突 → 回滚 → 两条触发器仍为 `O`。
- 未覆盖/风险：本阶段未跑 DB，无法给出真实通过数；`scripts/backup_to_oss.py::_restore` 仍只捕获 `ExportRefused`，其他数据库异常依旧是裸 traceback + 退出码 1（该文件不在本组文件边界，见交接）。

### F58 · P1 · 已改待验证

- 变更：
  - `backend/app/backup/export.py:604-619`：账套归档只收插件 manifest 中 `scope == "book"` 的表；`user` 作用域表整张不写入账套归档。`global` 继续留在账套归档 —— 既有产品决定，`test_plugin_backup.py::test_global_reference_and_composite_book_fk_closure` 依赖它保证单账套恢复的 FK 闭包。
  - `backend/app/plugins/backup.py:74-78`：恢复只接受 `BOOK`/`SYSTEM` 两档 scope。
  - `backend/app/plugins/backup.py:110-142`：账套归档中出现任何 `user` 作用域插件表（含旧版本整表写入的归档）→ `ExportRefused`，不跳过、不写入；系统归档中的 `user` 行校验 `owner_user_id` 必须是整数或空；系统归档不得携带 `book` 作用域插件行。
- 回归：
  - `test_book_archive_excludes_user_scope_tables`（`backend/tests/test_plugin_backup.py:233`）：两个用户、两本账；断言账套归档无 `user` 表、book 行只属本账；系统归档包含两个用户的 user 行且 book 行全空；删账套后账套归档仍可恢复。
  - `test_restore_rejects_user_scope_rows_injected_into_a_book_archive`（同文件 `:287`）：把其他用户的卡行注入账套归档 → 整份拒绝，库中行数不变。
- 未覆盖/风险：
  - 旧版本导出的账套归档若含 `user` 作用域表，现在会被拒绝（无法确认归属；这是"不能以跳过校验换恢复成功"的直接结果）。OSS 上的历史月度归档如需恢复，需运维决策（用旧版本程序读取，或接受无法恢复用户私有数据）。必须在收口说明中让用户知情。
  - **跨组测试需同步**：`backend/tests/test_plugin_sharedcard.py::test_账套级备份覆盖插件的六张表`（约 `:979-1011`）仍按旧语义断言 `plugin_275b391c351a_card` 在账套归档里并有 1 行。该表在 `plugins/com.cwq.sharedcard/plugin.json:40-44` 已声明 `scope="user"`，本修复后账套归档不再包含它。该文件属 plugins 组，本组未越界修改；需改为「账套归档不含 card 表；系统归档含 card 行」。

### F54 · P2 · 已修复且已验证（纯文件系统用例）

- 变更：
  - `backend/app/backup/service.py:126,136-157`：`_workdir()` 每次解析目录后调用 `_prune_stale_temps()`；只删 `cwq-backup-*.json.gz` 且 mtime 超过 `STALE_TEMP_HOURS = 6` 的文件，`OSError` 逐文件捕获并 warning。
  - `deploy/systemd/cwq-oss-backup.service:16-25`：把「加密 + 上传」「密文文件」改为事实描述：临时制品是明文 gzip，静态加密由 OSS SSE 承担，应用侧下次开跑会清 6 小时以上孤儿。
- 回归：`test_工作目录只清理自己过期的明文临时文件`（`backend/tests/test_reviewfix_backup_upload.py:106`）—— 过期本进程文件被删；新鲜文件（并行备份）与非本进程命名文件保留。已运行通过。
- 未覆盖/风险：测试只覆盖文件系统判断，未覆盖真实 SIGTERM/OOM 现场（不需要数据库，但也不是进程级信号演练）。

### F53 · P3 · 已修复且已验证（纯函数用例）

- 变更：`backend/app/maintenance.py:105`（`Policy.min_days`）、`:123`（`sys_backup_run min_days=31`）、`:145-161`（正数覆盖取 `max(min_days, 值)`；`0` 仍表示"不删"）。
- 回归：`test_环境变量不能把备份保留期降到31天以下`（`:130`）、`test_备份保留期设零仍然表示不删`（`:146`）、`test_其他表的覆盖值不受备份下限影响`（`:153`）。已运行通过。
- 决策假设：保留文档化的 `0 = 不删`（删得更少不会破坏分级），只对正数施加 31 天下限；这是对台账建议 `max(min_days, int(raw))` 的一处有意修订。

### F55 · P3 · 已修复且已验证（生效配置纯函数验证；DB 端点用例待跑）

- 变更：
  - `backend/app/backup/config.py:50`：新增 `CLEARED_ACCESS_KEY = "-"`；`:63-69` 生效配置遇到哨兵返回空串，**不再退回 env**。
  - `backend/app/api/system.py:1161-1167`：`clear_access_key=True` 写哨兵而不是空串。
- 行为：清空后 `_backup_view()` 显示 `access_key_id_set/secret_set = False`，`require_ready()` 明确报「缺少 AccessKey」；不会再表面成功、实际用 `.env` 旧凭据继续上传。
- 回归：`test_clear_access_key_sentinel_does_not_fall_back_to_env`（`backend/tests/test_backup_oss.py:638`，纯函数，已运行通过）；`test_clear_access_key_does_not_fall_back_to_env`（同文件 `:668`，DB 端点，未跑）；既有 `test_clear_access_key_is_explicit` 继续覆盖 UI 语义。
- 未覆盖/风险：未跑 DB；哨兵值 `-` 是一个合法的字符串，若有人手工把 DB 值改成 `-` 也会被视为"已清空"——这是哨兵的预期语义。

### F56 · P3 · 已修复且已验证

- 变更：
  - `backend/app/core/escape_hatches.py:64,83`：把 `ALLOW_DEPLOY_SCRIPT_MISMATCH` 登记进 `DEPLOY_SIDE_ESCAPE_HATCHES`（并说明它为何是逃生口）。
  - `backend/tests/test_escape_hatches.py:152-156`：扫描正则由 `\bCWQ_[A-Z0-9_]+` 扩为 `\b(?:CWQ|ALLOW)_[A-Z0-9_]+`；`:164` 新增显式登记断言。
- 验证：`test_deploy脚本里的每个开关都登记过`、`test_非CWQ前缀的部署侧逃生口也登记过` 均在上述 18 passed 中。
- 边界说明：`backend/app/core/escape_hatches.py` 不在分工文档逐字列出的文件边界内，但 F56 的修复对象就是这份登记表，且全仓检索没有其他组声明该文件；为保证"不是只写计划"，本组做了这一处最小登记并在交接中标注。若收口认为越界，可只保留测试与登记两行。
- `ci.yml` 不需要改：全仓检索确认 CI 没有另一份 `CWQ_` 正则，断言实际在 `test_escape_hatches.py`；分工中的 CI 交接项无落点。

### F57 · P3 · 已修复且已验证

- 变更：`deploy/deploy.sh:800` `git rev-parse --abbrev-current HEAD` → `--abbrev-ref HEAD`。
- 验证：旧命令实测输出 `--abbrev-current` + 整串 sha（与报告一致）；新命令输出 `claude/sad-lalande-9a47f1`。未执行部署。

## 三、决策假设汇总

1. F52 只为两条**具名**护栏触发器让路，恢复事务内 DISABLE/提交前 ENABLE；不使用 `session_replication_role`，不触碰外键、余额校验与其他护栏。异常回滚依赖 PostgreSQL 事务性 DDL 恢复启用状态。
2. F58 采用报告允许的第二种方案：user 作用域表**完全排除出账套归档**（book 归档没有可用的"归档用户"上下文；按成员过滤无法在空库恢复时校验归属，且恶意归档无法拒绝）。global 参考表保留在账套归档（既有测试与单账套 FK 闭包要求）。
3. F55 用非空哨兵压住 env 回退，而不是在响应里加" env 层仍有凭据"的提示；这样清空是**真的生效**，且 API 契约不变。
4. F53 保留 `0 = 不删` 的既有语义，只对正数覆盖施加下限。
5. F54 的 6 小时阈值远大于 systemd 单次 1 小时上限，只可能命中被掐断的孤儿。

## 四、交接 / 需要收口代理处理

1. **跨组测试同步（必须）**：`backend/tests/test_plugin_sharedcard.py::test_账套级备份覆盖插件的六张表`（约 `:979-1011`）需按新的 scope 语义改为「账套归档不含 `plugin_275b391c351a_card`；系统归档含 card 行」。该文件归 plugins 组。
2. `backend/scripts/backup_to_oss.py::_restore`（约 `:219-236`）仍只捕获 `ExportRefused`；数据库异常会裸 traceback + 退出码 1，与脚本头声明的 0/2/3/4 不一致。建议收口或运维组补 `SQLAlchemyError` 捕获（文件不在本组边界）。
3. **旧归档兼容性**：修复前导出的账套归档若包含 user 作用域插件表会被拒绝恢复。需要产品/运维明确：接受拒绝，或保留一台旧版本程序用于读取历史月度归档。
4. 数据库回归统一在收口阶段串行执行（`bk_fix_test` 基名）；本组未运行任何连接数据库的测试，未初始化/清理任何测试库。
