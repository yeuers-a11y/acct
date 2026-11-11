"""Bundle reviewed preview layout and live adapter into the self-contained plugin.

Never embeds snapshot/business data. Existing management and export APIs survive.
"""
from pathlib import Path
import json
import re

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/com.cwq.sharedcard"
MARKER = "\n# === Shared-card continuity bundle ===\n"
FRONT_MARKER = "\n// === Shared-card continuity bundle ===\n"


def build():
    main = PLUGIN / "backend/main.py"
    legacy = main.read_text().split(MARKER)[0]
    if '    register_workspace(registrar, ctx)' not in legacy:
        legacy += '\n    register_workspace(registrar, ctx)\n'
    # Protect source mutations while a group still occupies its bank evidence.
    for name in ('reparse_statement', 'delete_statement'):
        start = legacy.index('    def ' + name + '(')
        end = legacy.find('\n    def ', start + 1)
        if end < 0:
            end = len(legacy)
        block = legacy[start:end]
        needle = '        stmt = _stmt(ctx, stmt_id, books)\n'
        if '_protect_statement_matches(ctx, stmt, books)' not in block:
            block = block.replace(needle, needle + '        _protect_statement_matches(ctx, stmt, books)\n', 1)
        legacy = legacy[:start] + block + legacy[end:]
    for name in ('delete_card', 'delete_member', 'assign'):
        start = legacy.index('    def ' + name + '(')
        end = legacy.find('\n    def ', start + 1)
        if end < 0:
            end = len(legacy)
        block = legacy[start:end]
        if name == 'delete_card' and '_recon_rows(ctx, card_id, books)' not in block:
            block = block.replace('        books = _books(ctx)\n', '        books = _books(ctx)\n        if _recon_rows(ctx, card_id, books):\n            _fail("这张卡已有核对或归属历史，请保留卡片及原始证据。", 409)\n', 1)
        if name == 'delete_member' and '_recon_rows(ctx, card_id, books)' not in block:
            block = block.replace('                ctx.data.delete(MEMBER_TABLE,', '                if int(item["card_id"]) != int(card_id):\n                    _fail("这个成员不属于这张卡。", 404)\n                if any(r["kind"] == "GROUP" and (r["book_id"] == book["id"] or book["id"] in [share.get("book_id") for share in (r.get("payload") or {}).get("books") or []]) for r in _recon_rows(ctx, card_id, books)):\n                    _fail("这本账仍有有效核对组，请先核实并撤销关联。", 409)\n                ctx.data.delete(MEMBER_TABLE,', 1)
        if name == 'assign' and '所选交易已有核对关系' not in block:
            block = block.replace('        wanted = {int(item) for item in row_ids}\n', '        wanted = {int(item) for item in row_ids}\n        if any(r["kind"] == "CLAIM" and r.get("bank_row_id") in wanted for r in _recon_rows(ctx, stmt["card_id"], books)):\n            _fail("所选交易已有核对关系，请先在工作台撤销。", 409)\n', 1)
        legacy = legacy[:start] + block + legacy[end:]
    # 流水行翻页**按主键读、按 seq 排**（2026-11-01）。
    #
    # ``seq`` 只在**一份对账单内**唯一。一次读几十份对账单时，同一个 ``seq``
    # 有几十行并列，并列行的先后由数据库决定 —— 同样的查询两次可以给出不同
    # 顺序，于是 ``offset/limit`` 翻页会**重复读到某些行、又漏掉另一些**。
    # 一进一出正好抵消，行数不变，看着「行数对得上」，实际拿到的是一份
    # **有重复、有缺失**的表：资金线的收入/支出因此对不上，余额链断在断点上。
    #
    # 生产实测（兴业银行那张卡，30 份对账单、2189 行）：按 ``seq`` 翻页读出
    # 2189 行，其中 **13 行重复、13 行漏掉**；改按主键翻页，2189 行不多不少，
    # 重复与漏掉都是 0。
    #
    # 宿主那边也补了主键兜底排序键（``_order_clauses``），两边都做：这一边
    # 让插件在**老宿主**上也稳，宿主那一边护住所有插件。
    #
    # 次序仍在 Python 里按 ``seq`` 排（``sort_key``），模型看到的顺序与从前一致。
    ROW_PAGE_NOTE = (
        "    # **翻页按主键读、按 ``seq`` 排**（2026-11-01）：``seq`` 只在**一份对账单内**\n"
        "    # 唯一，一次读几十份时同一个 ``seq`` 有几十行并列，并列行的次序由数据库\n"
        "    # 决定 —— 两次查询可以给出不同顺序，``offset/limit`` 翻页于是重复读到某些行、\n"
        "    # 又漏掉另一些（行数不变，看着「行数对得上」，实际有重复也有缺失）。\n"
        "    # 生产实测：30 份对账单 2189 行，按 ``seq`` 翻页 13 行重复、13 行漏掉。\n"
        "    # 次序仍在 Python 里按 ``seq`` 排，模型看到的顺序与从前一致。\n"
    )
    # 注释插在**两个函数之前**（它讲的是这两个函数合起来的事）。
    #
    # 判据必须扫**整段 legacy**：注释是插在 ``def`` **前面**的，而下面那个
    # 循环只看「def 到下一个 def」之间的块 —— 永远扫不到它，于是**每跑一次
    # 构建就多插一份**。踩过一次：连跑两遍构建，注释在文件里堆到 8 份。
    # 构建脚本必须是幂等的：跑两遍，输出必须逐字相同。
    if '翻页按主键读' not in legacy:
        start = legacy.index('def _stmt_rows(')
        legacy = legacy[:start] + ROW_PAGE_NOTE + legacy[start:]
    for name in ('_stmt_rows', '_stmt_rows_many'):
        start = legacy.index('def ' + name + '(')
        end = legacy.find('\ndef ', start + 1)
        if end < 0:
            end = len(legacy)
        block = legacy[start:end]
        if 'order_by="seq"' in block:
            block = block.replace('order_by="seq"', 'order_by="id"')
        legacy = legacy[:start] + block + legacy[end:]
    projection = (ROOT / 'tools/sharedcard_redesign.py').read_text()
    projection = projection[projection.index('def cents('):projection.index('\ndef write_private(')]
    adapter = (ROOT / 'tools/sharedcard_live.py').read_text()
    main.write_text(legacy + MARKER + 'from collections import defaultdict, Counter\nfrom datetime import time\nimport re\n' + projection + '\n' + adapter)

    template = (ROOT / 'tools/sharedcard-preview.html').read_text()
    html, rest = template.split('<style>', 1)
    css, rest = rest.split('</style>', 1)
    script = rest.split('<script>')[1].split('</script>')[0]
    combo = (ROOT / 'tools/sharedcard-period-combobox.js').read_text().replace('export function', 'function', 1)
    old_combo_start = script.index('/** Bounded, searchable controls.')
    old_combo_end = script.index('  function render() {', old_combo_start)
    script = script[:old_combo_start] + combo + '\n' + script[old_combo_end:]
    script = script.replace('(() => {', '', 1).rsplit('})();', 1)[0]
    script = script.replace("  const root = document.getElementById('shared-card-v2');\n  const D = JSON.parse(document.getElementById('shared-card-v2-data').textContent);", "  const root = container.querySelector('#shared-card-v2');")
    script = script.replace("const ledgerChoices = [...new Set([...months,...months.map(previousMonth)])].sort();", "const ledgerChoices = D.ledger.months.map(m=>m.month);")
    script = script.replace('const latestMonth =', 'let latestMonth =')
    script = script.replace("groups:[],owners:new Map()", "groups:D.groups||[],owners:new Map()")
    # Capture financial writes before the old demonstration event handler.
    script = script.replace("  root.addEventListener('click',event=>{", LIVE_EVENTS + "\n  root.addEventListener('click',event=>{", 1)
    start = script.index('  restore(window.openai?')
    script = script[:start] + '\n  render();\n'
    # Replace every demonstration write with the live capture handlers; guard
    # against accidental fallthrough if an unsupported action is introduced.
    script = re.sub(r"    else if\(action==='confirm'\).*?\n    else if\(action==='page'\)", "    else if(action==='confirm'||action==='revoke'||action==='resolve-owner')return;\n    else if(action==='page')", script, flags=re.S)
    script = re.sub(r"    if\(target.dataset.ownerTx\).*?\n    if\(target.dataset.bankPick\)", "    if(target.dataset.ownerTx)return;\n    if(target.dataset.bankPick)", script, flags=re.S)
    # No stale hardcoded production facts or preview-only copy in the live UI.
    script = re.sub(r'  function renderImport\(\).*?\n(?=/\*\* Bounded, searchable controls\.)', '', script, flags=re.S)
    script = script.replace('    renderImport();', '    root.querySelector(\'#scv-import\').replaceChildren();')
    script = script.replace("'请核实后选择':'归属待定'", "'请核实后选择':'归属待定'")
    script = script.replace('原归属证据保留；更改仅在本页演示', '确认后保存；原归属证据保留')
    script = script.replace('本页指定 / 更改归属', '指定 / 更改归属')
    script = script.replace('本页核对', '人工核对').replace('本页指定', '人工指定')
    script = script.replace('本页已核对', '已核对').replace('确认核对（本页）', '确认核对')
    script = script.replace('本页已关联核对组', '已关联核对组')
    script = script.replace("if(txGroup(tx.id))return", "if(txGroup(tx.id)?.stale)return '<span class=\"scv-tag scv-tag-red\">关联变更待复核</span>';if(txGroup(tx.id))return", 1)
    # 「分录必须有唯一标识 / 每本账都要有写权限」这道校验**写在模板里**了
    # （2.2.0 起支持跨账套核对，判据变成「组内每一本账都可写」，
    # 不再是「页面上第一个分录那本账可写」）—— 不再在构建时注入。
    script = script.replace("${D.books.map(b=>`<option value=\"${b.id}\"${ownerOf(tx)===b.id?' selected':''}>", "${D.books.filter(b=>D.can_write_books.includes(b.id)).map(b=>`<option value=\"${b.id}\"${ownerOf(tx)===b.id?' selected':''}>")
    script = script.replace('当前期间没有可演示的月度收入分录', '当前期间没有可用的月度收入分录')
    script = script.replace('账面线目前汇总 8 个登记账套的 1001 科目', '账面线汇总当前成员账套的登记科目')
    script = script.replace('当前登记的是 1001 库存现金，可能包含现金等非本卡业务。“待删除”和“优境”均在范围内，不能把登记科目余额合计直接当成这张卡的应有余额。', '登记科目可能包含现金等非本卡业务；成员范围应逐一核实，登记科目合计不能直接当作本卡应有余额。')
    script = script.replace('查看7笔归属冲突', '查看归属冲突')
    script = script.replace('“待删除”仍登记在卡下，7 笔交易同时留有它与“优境”的归属。这里保留原记录，需核实范围及逐笔归属。', '历史归属证据完整保留；同一交易存在多本账认领时，先核实归属再确认核对。')
    script = script.replace('生产快照 ${D.captured_at.slice(0,10)} ${D.captured_at.slice(11,16)}（北京时间）', '实时读取 ${new Date(D.captured_at).toLocaleString(\'zh-CN\', {hour12:false})}')
    begin = script.index('  function groupBankDate(g)')
    end = script.index('\n  function workPane()')
    script = script[:begin] + RECORDS_PANE + script[end:]
    html = html.replace('<span class="scv-preview-tag">流程预览</span>', '<span class="scv-preview-tag">2.0 连续资金线</span>')
    html = html.replace('确认与撤销仅在本页演示', '核对关系持久保存 · 原件与凭证可追溯')
    css = css.replace('var(--scv-panel,#fff)', 'var(--scv-surface,#fff)').replace('var(--scv-border,#d8dde5)', 'var(--scv-line,#d8dde5)')
    css += '\n#shared-card-v2{overflow:visible}#shared-card-v2[aria-busy=true]{opacity:.7;pointer-events:none}#shared-card-v2 .scv-appbar{display:none}\n'
    css += '#shared-card-v2 .scv-root-message{padding:24px}\n'
    front = PLUGIN / 'frontend/index.js'
    legacy_front = (PLUGIN / 'frontend/management.js').read_text()
    # **不再给外层加那条页签条**（2026-10-31）：详情页顶栏整条去掉了 ——
    # 卡名在工作区标题下面已经写着，页签在工作区自己的导航里也有一份，
    # 两排导航并排摆着只会让人分不清各自管什么。外层只保留 cardTab 作为
    # 「工作区 / 管理成员 / 管理原件」这三屏之间的内部开关。
    legacy_front = legacy_front.replace("const cardTab = host.ref('statements')", "const cardTab = host.ref('flow')")
    legacy_front = legacy_front.replace("const keepTab = same ? cardTab.value : 'statements'", "const keepTab = same ? cardTab.value : 'flow'")
    legacy_front = legacy_front.replace("  const h = host.h", "  const h = host.h\n  const Workspace = sharedCardWorkspace(host)", 1)
    for selector in ('scv-content',):
        needle = "root.querySelector('#" + selector + "').innerHTML="
        line_start = script.index(needle)
        line_end = script.index(';\n', line_start)
        expression = script[line_start + len(needle):line_end]
        script = script[:line_start] + "sharedCardSafeReplace(root.querySelector('#" + selector + "')," + expression + ')' + script[line_end:]
    safe_dom = (ROOT / 'tools/sharedcard_safe_dom.js').read_text()
    entry = legacy_front + FRONT_MARKER + safe_dom + '\n' + WORKSPACE_COMPONENT + '\nexport function mountSharedCardTimeline(container, D, host, manage) {\n  sharedCardSafeReplace(container, ' + json.dumps(html, ensure_ascii=False) + ');\n' + script + '\n}\n'
    front.write_text(entry)
    style = PLUGIN / 'frontend/style.css'
    # **前缀要 rstrip** —— 否则每跑一次构建，标记前面就多一个空行：
    # ``split(MARKER)[0]`` 拿到的是「标记之前的内容」，它末尾已经含着
    # 上一轮写入时补的那个换行，再补一个就成了两个 —— 跑几次多几行。
    # 后果不是难看：同一个版本号会打出**字节不同**的包，说不清哪一份被批准过。
    # 判据：连跑两次，产物必须逐字相同。
    old_style = style.read_text().split('/* === Shared-card continuity bundle === */')[0].rstrip('\n')
    style.write_text(old_style + '\n\n/* === Shared-card continuity bundle === */\n' + css)
    manifest_path = PLUGIN / 'plugin.json'
    manifest = json.loads(manifest_path.read_text())
    # 2.3.2：**归属跟着核对组分账显示**（2026-11-02，用户定口径）——
    # 跨账套的组，一段到账同时落在几本账上；只显示「落点那本账」会把另一本账
    # 记进去的那一份说没看见。现在按组里的分账显示「优尚 10,285.71 + 小酒馆
    # 4,000.00」，单账套的组（季付那一类）显示那一本；**没进核对组的行不动**。
    # 页面与导出的「归属账套」列用同一口径。
    # 2.3.1：泳道「收款待核对」改成**「待核对」，付款也纳入**（2026-11-02，用户批注）——
    # 原来这条泳道只筛收入方向，「哪些还没对上」在页面上只能看一半：账上还没核的
    # 支出根本不出现。泳道表示**状态**不是方向，方向另有「收付方向」下拉管。
    # 2.3.0：工作台两张表各加一个**导出按钮**（2026-11-02，用户批注）——
    # 按钮就放在「1—8 / 2153 笔」那个笔数统计边上，导的是**当前筛选后的
    # 全部行**（不是这一页的 8 行）。页面只送 id，服务器按自己的账重算这些行
    # 再导 —— 金额、余额、核对状态一律以服务器为准。
    # 2.2.0：**一个核对组可以落多本账**（2026-11-01，用户批注）——
    # 共享卡被多本账共用时，一段银行到账可能同时对应两本账的凭证
    # （门店 A 的美团结算里含着门店 B 的刷单收入）。原来「一组只能归一本账」
    # 把这种配对挡在门外：两侧合计明明相等，却说「不能跨账套拆分」。
    # 现在只剩等额与同向两条硬约束，组里用 ``books`` 记下各账套分到多少；
    # 组本身仍落一本账（金额最大那本）—— 表按账套分范围、占用行按账套级联。
    # 2.1.17：在「导出账面明细账」旁补回「导出流水明细」（2026-11-01，用户批注）——
    # 导出整卡连续银行线；期间按银行月份选，重叠来源沿用资金线口径合并。
    # 2.1.16：「导出账面明细账」改成**弹窗里设导出期间**（2026-11-01，用户批注）——
    # 原来一点就导，导的是哪几个月由后端默认（最新一份对账单的匹配月份）说了算；
    # 现在先弹出起始/截止期间两个下拉，选完再导。
    # 弹窗的默认值**跟原来的默认口径一致**（最新一份对账单声明的匹配月份，
    # 没声明就用它自己覆盖的月份）—— 默认导出的内容一个字没变。
    # **必须升版本** —— 宿主只接受「更高版本」的升级，同版本重装会被
    # DOWNGRADE_OR_REPLAY_REJECTED 挡掉。
    # 2.1.15：查找范围那一块的收尾（2026-11-01，用户批注）——
    # 左右切换按钮相对**可见的两行区域**上下居中（原先吊在第一行上沿，
    # 看着像掉队的一行）；期间按钮条**默认停在最新的一端** ——
    # 三十来个期间正序排着，默认停在顶部时最新的 2026-09 藏在最后一屏，
    # 要按右按钮才看得见，「最新」该在眼前；手动翻过的位置记住，不把人拽回去。
    # 2.1.14：查找范围那一块按用户批注改（2026-11-01）——
    # 「账面查找范围」只有 4 个固定项，却做成了能打字的组合框、还提示
    # 「输入年份 / 月份搜索」：点开就骗人。改成**只读**，不给搜索提示。
    # 「查找账面期间」的搜索框删掉 —— 下面三十来个期间按钮一眼就看到了，
    # 搜索框是多余的。期间按钮改成**最多显示两行**，左右各放一个切换按钮，
    # 多出来的按按钮才看得到（原先铺三四行，把下面的资金线挤出屏幕）。
    # 「银行日期与凭证日期并列保留；调整范围只影响查找，不改账期。」这行提示删掉。
    # 2.1.13：构建卫生（2026-11-01）——
    # 「翻页按主键读」的注释**归位到 _stmt_rows / _stmt_rows_many 之前**
    # （它讲的是这两个函数合起来的事，原来插在两者中间，读起来像是只讲后一个），
    # 同时修掉构建脚本**不幂等**：判据原先只看「def 到下一个 def」之间的块，
    # 扫不到插在 def 前面的注释，于是每跑一次构建就多插一份 —— 连跑两遍，
    # 注释在源文件里堆到 8 份。
    # 功能与界面都没变；这一版是为了让**本地预览的包与将来发上生产的包逐字一致**
    # （同版本、不同字节说不清哪一份被批准过）。
    # 2.1.12：月份栏重排（2026-11-01，按用户批注）——
    # 去掉横排的月份按钮条（14 个月挤一行，右边几个被容器截断），
    # 只留「跳转月份」下拉、笔数搬进选项文字；
    # 再把「跳转月份」并进「账面查找范围」那一块，两个下拉并排成一行，
    # 读作一个整体（仍是两个下拉 —— 口径那栏是策略，合并不了）。
    # 2.1.11：月份栏去掉那条横排的月份按钮条（2026-11-01，按用户批注）——
    # 14 个月挤成一行，右边几个被容器截断（截图里「26.09」只露出一半），
    # 点不着的月份等于没有。现在只留「跳转月份」下拉，笔数搬进选项文字。
    # 2.1.10：资金线**自己把差额和断点说出来**（2026-11-01）——
    # 生产上「首笔前 + 收入 − 支出 ≠ 末笔后」（差额 92,674.65），
    # 页面上只有四个数字，没有任何提示，用户只能自己按计算器。
    # 现在资金线下方直接标出差额、断点处数，并可展开看断在哪一笔。
    # 2.1.9：工作台按用户意见调整版面（去掉顶部摘要条与「原始资料」那一页、
    # 两条资金线与搜索栏互换位置、勾选不再置顶、工作台上的「查看归属冲突」
    # 跳转与「汇总收入核对」按钮、查找框与收付方向挪进「银行交易」栏头、
    # 左右两块面板对齐），「对账单明细」那一页整页去掉，
    # 「导出账面明细账」挪到「成员账套」那一页；
    # 栏头里的控件改为垂直居中，左右两栏表头上方那一行统一 45px 高，
    # 两边表头横向对齐。
    # **必须升版本** —— 宿主只接受「更高版本」的升级，同版本重装会被
    # DOWNGRADE_OR_REPLAY_REJECTED 挡掉。
    # 2.4.0：**共享卡归创建它的账号所有**（2026-11-05，用户定口径）——
    # 卡表从「全局表」改成「用户作用域表」：宿主在写入时把归属盖成当前
    # 用户、读取时只给他自己的行，插件改不了。于是「只有建卡的人能看见
    # 这张卡」是**权限边界**，不是界面上的一个下拉框；建卡也不再需要管理员
    # （全局表那条「写入要管理员」的规矩是给公司层面的配置定的）。
    # 存量卡在迁移里归给系统里第一个管理员（老卡本来就是管理员建的）。
    # 同时新增三条**只读**路由（银行资金线 / 账面资金线 / 候选匹配），
    # 供宿主的 MCP 工具调用 —— AI 对账要拿到的就是这两条线，口径只有一份。
    # 2.6.0：**没有对账单的卡，MCP 也读得到账面明细账**（2026-11-08，用户提的）——
    # 「账面侧资金线」这条只读路由原来挂在工作台模型上，而工作台模型没有银行
    # 流水就整片算不出来（``empty``）—— 于是 AI 那条路同样被挡在上传对账单
    # 之前。现在：
    #   * 工作台模型多一个「只读账面侧」的口子：银行侧没有流水时，期间改由
    #     **各成员账套自己的会计期间**决定，账面那条线照读；
    #   * 读出来的结果带 ``bank_available`` —— 这张卡还没上传对账单时它是
    #     False，不给这个标志，AI 会把「读到账面侧」当成「两边对过了」。
    # 2.5.0：**没有对账单的卡也能导账面明细账**（2026-11-08，用户提的）——
    # 原来「导出账面明细账」只长在工作区里，而工作区模型没有对账单就整个
    # 渲染不出来（后端返回 ``empty``）—— 于是「把某几本账的某几个科目连起来
    # 形成账面明细账」这件事**被卡在上传对账单那一步**，还没法跳过。
    # 现在：
    #   * 卡片详情带上 ``ledger_months`` —— 各成员账套**自己**的会计期间，
    #     所以没有对账单也有月份可选（月份不再只能来自对账单）；
    #   * 「成员账套」那一页直接有「导出账面明细账」：选起止期间就导，
    #     不经过工作区，也就不经过对账单；
    #   * 工作区空态分成两颗按钮：「登记成员账套」与「导入对账单」——
    #     原来那颗「导入原件 / 登记成员」其实只会把人送去上传对账单。
    # 对账本身仍然要有银行流水 —— 没有对账单就没有可对的一侧，那条没改。
    # **必须升版本** —— 宿主只接受「更高版本」的升级，同版本重装会被
    # DOWNGRADE_OR_REPLAY_REJECTED 挡掉。
    # 2.7.0：**账面明细账导出按时间排、加方向与余额**（2026-11-08，用户提的）——
    # 原来外层循环按账套，导出来一本账一段、日期跳着走，拿着对账单核不顺手；
    # 现在按凭证日期排，同一天再按用户账套列表的次序。
    # 另加 H 列「方向」、I 列「余额」：余额是**整张卡**的滚动余额（各成员
    # 账套登记科目期初合计 + 此前每笔借贷），不是某一本账上科目的余额；
    # 有账套取不全时余额列留空并在说明里讲清，不拿缺一本账的数充数。
    # **必须升版本** —— 宿主只接受「更高版本」的升级，同版本重装会被
    # DOWNGRADE_OR_REPLAY_REJECTED 挡掉。
    # 2.8.0：**导出流水明细与流水对账页的资金线同版式**（2026-11-11，用户提的）——
    # 原来那一份走通用表格导出，方向与金额混在一列，还带「归属账套」「来源份数」
    # 两列共享卡特有的列 —— 跟流水对账页导出的资金线不是同一张表，收件人拿到
    # 两份文件得自己对口径。现在改成复用宿主那份资金线工作簿生成器：收入 / 支出
    # 分列、标题说明、对方账号、余额断行标红全部同源。
    # **必须升版本** —— 宿主只接受「更高版本」的升级，同版本重装会被
    # DOWNGRADE_OR_REPLAY_REJECTED 挡掉。
    manifest['version'] = '2.8.0'
    # **2.1.0 起要用宿主 SDK 1.5.0**（跨账套一次读）。装到旧宿主上会被
    # 宿主在**安装时**按区间挡掉，并说清「请先更新宿主」—— 比装上了却
    # 一路报 TypeError 好。
    manifest['api_version'] = '>=1.5.0 <2.0.0'
    manifest['description'] = '以银行卡为主线接续原始对账单，保留交叠来源；账面按宿主账簿引擎连接跨期余额与逐笔凭证。支持跨月、跨账套的多笔同向等额人工核对（一组可含多本账的凭证）、原子占用与撤销、归属冲突复核、限高可搜索月份选择，以及按期间导出账面明细账和整卡流水明细；没有对账单的卡也能直接按期间导出账面明细账，MCP 也读得到它的账面明细账。工作台两张表可一键导出当前筛选结果。核对记录单独成页；单账套核对只算那一本账；跨账套一次读，读的次数不再随账套数涨。共享卡归创建它的账号所有，只有本人能看见与改动。银行资金线、账面资金线与候选匹配可经 MCP 供 AI 对账。只对账，不制证。'
    if not any(t['name'] == 'plugin_275b391c351a_recon' for t in manifest['tables']):
        manifest['tables'].append({'name': 'plugin_275b391c351a_recon', 'schema': 'public', 'scope': 'book'})
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')


WORKSPACE_COMPONENT = r'''
function sharedCardWorkspace(host) {
  return { name:'SharedCardContinuity', props:['cardId','onManage'], setup(props) {
    const model=host.ref(null), error=host.ref('');let mounted=null, disposed=false;
    host.onMounted(async()=>{try{const result=await host.api.get(`/cards/${props.cardId}/workspace`);if(!disposed)model.value=result;}catch(e){if(!disposed)error.value=String(e?.message||e);}});
    host.onUnmounted(()=>{disposed=true;mounted=null;});
    return ()=> error.value?host.h('div',{role:'alert',class:'sc-notice sc-notice-danger'},[error.value,host.h('button',{class:'sc-btn',onClick:()=>props.onManage('files')},'管理原始资料')]):!model.value?host.h('p',{role:'status'},'正在连接银行与账面资金线…'):model.value.empty?host.h('div',{class:'sc-empty'},['这张卡还没有银行流水，所以对账工作台是空的。',host.h('p',{class:'sc-hint'},'对账要对银行流水，没有对账单就无从谈起；但「账面明细账」取的是账上那一本，登记好成员账套就能导。'),host.h('button',{class:'sc-btn',onClick:()=>props.onManage('members')},'登记成员账套'),host.h('button',{class:'sc-btn',onClick:()=>props.onManage('files')},'导入对账单')]):host.h('div',{ref:node=>{if(node&&mounted!==node){mounted=node;mountSharedCardTimeline(node,model.value,host,(kind,id)=>props.onManage(kind,id));}}});
  }};
}
'''

RECORDS_PANE = r'''
  function groupBankDate(g){const snaps=(g.bank_snapshot||[]).map(t=>t.tx_date).filter(Boolean).sort();if(snaps.length)return snaps[0];return (g.bank||[]).map(id=>txMap.get(id)?.tx_date).filter(Boolean).sort()[0]||'';}
  function groupPeriods(g){const snaps=[...new Set((g.entry_snapshot||[]).map(e=>e.period).filter(Boolean))];if(snaps.length)return snaps.join('、');return [...new Set((g.entries||[]).map(id=>entryMap.get(id)?.period).filter(Boolean))].join('、');}
  function groupBooks(g){const list=(Array.isArray(g.books)?g.books:[]).filter(b=>b&&Number.isSafeInteger(b.book_id)).map(b=>({book_id:b.book_id,name:bookMap.get(b.book_id)?.name||String(b.book_id),amount_cents:Number.isSafeInteger(b.amount_cents)?b.amount_cents:null}));if(list.length)return list;return [{book_id:g.book_id,name:bookMap.get(g.book_id)?.name||String(g.book_id),amount_cents:Number.isSafeInteger(g.amount_cents)?g.amount_cents:null}];}
  function groupRow(g,canRevoke){const can=Array.isArray(D.can_write_books),locked=can&&!D.can_write_books.includes(g.book_id),books=groupBooks(g);return `<div class="scv-group"><span>${books.map(b=>esc(b.name)).join(' + ')} · ${(g.bank||[]).length} 笔银行 ↔ ${(g.entries||[]).length} 笔账面 <span class="scv-tag ${g.stale?'scv-tag-red':'scv-tag-green'}">${g.stale?'来源已变化，待复核':'合计 '+cash(g.amount_cents)}</span><span class="scv-subline">${books.length>1?'分账 '+books.map(b=>esc(b.name)+' '+cash(b.amount_cents)).join(' · ')+' · ':''}${esc((g.created_at||'').slice(0,10))} · 银行 ${esc(groupBankDate(g))} · 账面 ${esc(groupPeriods(g))}</span></span>${canRevoke?button('撤销本组','revoke',`data-group="${g.id}"`,locked):''}</div>`;}
  function recordsPane() {const active=state.groups||[],revoked=(D.history||[]).filter(g=>!g.active);
    const bank=active.reduce((n,g)=>n+(g.bank||[]).length,0),entries=active.reduce((n,g)=>n+(g.entries||[]).length,0);
    return `<div class="scv-toolbar"><div><h2>已保存的核对记录</h2><p class="scv-subline">银行交易与账面分录的连接关系 · 跨月关联 · 刷新后保留</p></div><span class="scv-small scv-muted">${active.length} 组生效 · 覆盖 ${bank} 笔银行 / ${entries} 笔账面</span></div><section class="scv-panel" aria-label="生效中的核对组"><div class="scv-panel-head"><h2>生效中</h2><span class="scv-small scv-muted">撤销后两侧恢复待核对，原始资料与凭证保留</span></div>${active.length?active.map(g=>groupRow(g,true)).join(''):'<div class="scv-panel-body"><div class="scv-empty">还没有保存过核对记录。在「对账工作台」核实两侧对应关系后确认，这里会留下可追溯的记录。</div></div>'}</section>${revoked.length?`<section class="scv-panel" style="margin-top:12px" aria-label="已撤销的核对组"><div class="scv-panel-head"><h2>已撤销</h2><span class="scv-small scv-muted">原始资料与凭证保留</span></div>${revoked.map(g=>groupRow(g,false)).join('')}</section>`:''}`;}
'''

LIVE_EVENTS = r'''
  let writing=false;
  const bankSnapshot=t=>Object.fromEntries(['id','card_id','tx_date','tx_time','direction','amount_cents','balance_cents'].map(k=>[k,t[k]??null]));
  const entrySnapshot=e=>Object.fromEntries(['id','book_id','voucher_id','voucher_no','voucher_date','period','subject_code','amount_cents','direction','summary','voucher_status'].map(k=>[k,e[k]??null]));
  async function refreshLive() {
    const fresh=await host.api.get(`/cards/${D.card.id}/workspace`);
    if(fresh.empty){manage('files');return;}
    Object.keys(D).forEach(k=>delete D[k]);Object.assign(D,fresh);
    txMap.clear();D.transactions.forEach(t=>txMap.set(t.id,t));entryMap.clear();D.entries.forEach(e=>entryMap.set(e.id,e));
    bookMap.clear();D.books.forEach(b=>bookMap.set(b.id,b));importMap.clear();D.imports.forEach(f=>importMap.set(f.id,f));
    months.splice(0,months.length,...D.months.map(m=>m.month));ledgerChoices.splice(0,ledgerChoices.length,...D.ledger.months.map(m=>m.month));latestMonth=months.at(-1);
    state.groups=D.groups||[];state.owners.clear();
    for(const id of state.selectedBank)if(!txMap.has(id)||txGroup(id))state.selectedBank.delete(id);
    for(const id of state.selectedEntries)if(!entryMap.has(id)||entryGroup(id))state.selectedEntries.delete(id);
  }
  // 写完之后**不再重拉整个工作台** —— 那份要 0.9 MB、一次往返一秒多，
  // 而「确认核对」本来就已经在服务器上算过一次工作台了。服务器把这一组
  // 原样交回来，页面直接打补丁，省掉整整一次往返。
  function patchGroups(groups){D.groups=groups||[];state.groups=D.groups;}
  function patchHistory(group){if(!group)return;D.history=[...(D.history||[]).filter(g=>Number(g.id)!==Number(group.id)),group];}
  async function liveWrite(operation, message, patch) {
    if(writing)return;writing=true;root.setAttribute('aria-busy','true');
    try{const result=await operation();if(patch){patch(result);}else{await refreshLive();}setMessage(message);}
    catch(error){try{await refreshLive();}catch{}setMessage(String(error?.message||error),true);}
    finally{writing=false;root.removeAttribute('aria-busy');render();}
  }
  function saveOwner(id, book) {if(book)return liveWrite(()=>host.api.post(`/cards/${D.card.id}/ownership`,{tx_id:id,book_id:Number(book)}),'归属已保存；原有归属证据完整保留。');}
  // **两个卡级导出**：账面明细账走宿主明细账；流水明细走整卡连续银行线。
  // 期间都在弹窗里设（2026-11-01，用户批注），``months`` 传逗号分隔的月份。
  // 文件是宿主生成的真 xlsx（插件沙箱只能读、不能造 xlsx），这里拿到的是
  // base64，转成 Blob 交给浏览器下载。
  async function downloadExport(path,months,fallback,label){
    try{
      const body=await host.api.get(path,months?{months}:undefined);
      const binary=atob(body.content_base64||'');
      const bytes=new Uint8Array(binary.length);
      for(let index=0;index<binary.length;index++)bytes[index]=binary.charCodeAt(index);
      const blob=new Blob([bytes],{type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'});
      const url=URL.createObjectURL(blob);
      const link=document.createElement('a');link.href=url;link.download=body.filename||fallback;
      document.body.appendChild(link);link.click();link.remove();URL.revokeObjectURL(url);
      // **有话要说就说在下载之后**：某本账缺期间、某个科目不存在 ——
      // 这些话不能只藏在文件里。
      const notes=body.notes||[];
      setMessage(notes.length?notes.join('\n'):`已导出${label}。`,notes.length>0);
      render();
    }catch(error){setMessage(String(error?.message||error),true);render();}
  }
  function exportLedger(months){return downloadExport(`/cards/${D.card.id}/ledger-export`,months,'共享卡账面明细账.xlsx','账面明细账');}
  function exportFlow(months){return downloadExport(`/cards/${D.card.id}/flow-export`,months,'共享卡流水明细.xlsx','流水明细');}
  // **导出工作台当前那张表**：分页栏上的「导出这 N 笔」。
  //
  // 页面只送**筛选后的 id 列表**，服务器按自己的账重算这些行再导 ——
  // 金额、余额、核对状态一律以服务器为准。导的是**筛选后的全部行**，
  // 不是这一页的 8 行：分页只是看的方式，导 8 行没有用处。
  async function exportView(kind,ids,label){
    try{
      const body=await host.api.post(`/cards/${D.card.id}/export-view`,{kind,ids});
      const binary=atob(body.content_base64||'');
      const bytes=new Uint8Array(binary.length);
      for(let index=0;index<binary.length;index++)bytes[index]=binary.charCodeAt(index);
      const blob=new Blob([bytes],{type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'});
      const url=URL.createObjectURL(blob);
      const link=document.createElement('a');link.href=url;link.download=body.filename||'共享卡导出.xlsx';
      document.body.appendChild(link);link.click();link.remove();URL.revokeObjectURL(url);
      setMessage(`已导出 ${label} ${ids.length} 笔（当前筛选结果）。`);
    }catch(error){setMessage(String(error?.message||error),true);}
    render();
  }
  root.addEventListener('change',event=>{if(event.target.dataset.ownerTx){event.stopImmediatePropagation();saveOwner(event.target.dataset.ownerTx,event.target.value);}},true);
  root.addEventListener('click',event=>{
    const control=event.target.closest('[data-action]');if(!control||control.disabled)return;
    const action=control.dataset.action;
    if(!['confirm','revoke','resolve-owner','import','export-open','flow-export-open','export-cancel','export-confirm','bank-export','entry-export','back','manage-files','manage-members'].includes(action))return;
    event.stopImmediatePropagation();event.preventDefault();
    if(action==='back'){manage('back');return;}
    if(action==='manage-files'){manage('files');return;}
    if(action==='manage-members'){manage('members');return;}
    if(action==='resolve-owner'){saveOwner(control.dataset.id,control.dataset.book);return;}
    if(action==='confirm'){
      const v=verdict();if(!v.ok){setMessage(v.text,true);render();return;}
      liveWrite(()=>host.api.post(`/cards/${D.card.id}/reconciliations`,{bank:v.bank.map(t=>t.id),entries:v.entries.map(e=>e.id),bank_snapshot:v.bank.map(bankSnapshot),entry_snapshot:v.entries.map(entrySnapshot)}),'核对组已保存；银行交易与账面分录已连接。',
        result=>{const group=result&&result.group;if(!group)return;patchGroups([...(D.groups||[]),group]);state.selectedBank.clear();state.selectedEntries.clear();});
    }else if(action==='revoke')liveWrite(()=>host.api.delete(`/cards/${D.card.id}/reconciliations/${control.dataset.group}`),'关联已撤销；两侧恢复待核对，原始资料和确认历史保留。',
        result=>{const id=Number(control.dataset.group);patchGroups((D.groups||[]).filter(g=>Number(g.id)!==id));patchHistory(result&&result.group);});
    else if(action==='export-open'||action==='flow-export-open'){
      openExport(action==='flow-export-open'?'flow':'ledger');render();
      // 焦点挪进弹窗：不然焦点掉回页面顶上，键盘走不到那两个下拉。
      root.querySelector('.scv-modal-panel')?.focus();return;}
    else if(action==='export-cancel'){state.exportOpen=false;render();return;}
    else if(action==='bank-export'){exportView('bank',bankRows().map(t=>t.id),'银行交易');return;}
    else if(action==='entry-export'){exportView('entry',availableEntries().map(e=>e.id),'账面分录');return;}
    else if(action==='export-confirm'){
      const from=state.exportFrom,to=state.exportTo,kind=state.exportKind;
      if(!from||!to){setMessage(kind==='flow'?'没有可导出的银行流水期间。':'没有可导出的账面期间。',true);render();return;}
      if(from>to){setMessage('起始期间不能晚于截止期间。',true);render();return;}
      // **只传这个出口有数据的那几个月**：另一个出口的月份不能混进来。
      const months=exportChoices().filter(m=>m>=from&&m<=to);
      state.exportOpen=false;render();
      (kind==='flow'?exportFlow:exportLedger)(months.join(','));return;}
    else if(action==='import'){
      const input=document.createElement('input');input.type='file';input.accept='.xlsx,.xls,.csv,.pdf';
      input.addEventListener('change',()=>{const file=input.files?.[0];if(file)liveWrite(async()=>{const result=await host.api.upload(`/cards/${D.card.id}/statements`,file);if((result.diagnosis||[]).length)throw new Error('原件已接收，请在原始资料核实解析诊断：'+result.diagnosis.join('；'));},'对账单已导入，资金线和原件来源已更新。');});input.click();
    }
  },true);
'''


if __name__ == '__main__':
    build()
