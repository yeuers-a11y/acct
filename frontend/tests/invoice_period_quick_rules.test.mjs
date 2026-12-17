/**
 * 处理历史按会计期间、以及「新建科目」按钮与弹窗（**线上那份源码**）。
 *
 * 用户 2026-11-17 提了两件事，这里各钉一条：
 *
 *  ① 处理历史不再全量展示，只给**本会计期间**的；
 *  ② 「科目规则」页一个「新增规则」按钮当入口：本期有匹配不上规则的发票
 *     时开「新建科目与规则」那个弹窗，一张都不剩时开手工加一条规则那个
 *     弹窗（用户 2026-11-18 改的，原来分开的「新建科目」按钮收掉了）。
 *
 * 期间归属按**票的开票日期**，不是上传时间 —— 线上实测「10 月的票 11-17
 * 传，顶栏停在 10 月」，按上传月算的话这批票在 10 月一屏都不显示。
 *
 * 开哪个弹窗看的是**服务端现算的未匹配清单**（`unmatchedRows`），不是本
 * 地猜的；切了顶栏期间清单也得跟着换，否则用户看到的是上个月的那一屏。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const VIEW = fs.readFileSync(
  new URL('../src/views/voucher/InvoiceImport.vue', import.meta.url), 'utf8')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK  ', name); pass++ }
  catch (e) { console.log('  FAIL', name, '—', e.message); fail++ }
}

console.log('== 处理历史按会计期间 ==')

t('历史卡片不再要求「有批次」才渲染，空态有交代', () => {
  assert.match(VIEW, /<el-card v-if="!batch"[^>]*class="invoice-history-card"/)
  assert.match(VIEW, /本会计期间没有发票批次/)
})

t('标题上写着当前会计期间', () => {
  assert.match(VIEW, /periodLabel/)
})

t('批次列表带期间参数', () => {
  assert.match(VIEW, /invoiceApi\.listBatches\(bookId, params\)/)
  assert.match(VIEW, /year: period\.year, month: period\.month/)
})

t('顶栏换期间时本页跟着重拉', () => {
  assert.match(VIEW, /watch\(\(\) => \[store\.currentPeriod\?\.year, store\.currentPeriod\?\.month\]/)
})

console.log('== 新增规则入口（一个按钮，两种弹窗） ==')

t('入口只剩一个按钮：不再单摆「新建科目」', () => {
  assert.doesNotMatch(VIEW, /<el-button[^>]*@click="openQuickCreate"/, '新建科目按钮收进新增规则里了')
  assert.match(VIEW, /<el-button type="primary"[^>]*@click="openRuleEntry"/)
})

t('入口一直都在，不靠有没有未匹配发票决定显隐', () => {
  assert.doesNotMatch(VIEW, /v-if="unmatchedRows\.length"/)
})

t('同一个入口按情况开两种弹窗：有未匹配发票走快速建科目', () => {
  const fn = VIEW.slice(VIEW.indexOf('function openRuleEntry'), VIEW.indexOf('function openRule()'))
  assert.match(fn, /unmatchedRows\.value\.length/)
  assert.match(fn, /openQuickCreate\(\)/)
  assert.match(fn, /openRule\(\)/)
})

t('快速弹窗里仍能手工加一条规则（预配将来那些票的路不能断）', () => {
  assert.match(VIEW, /手工新增规则/)
})

t('未匹配清单来自服务端，不是本地猜', () => {
  assert.match(VIEW, /invoiceApi\.unmatchedInvoices\(bookId, params\)/)
  assert.match(VIEW, /async function refreshUnmatched/)
})

t('手工建/删规则后也刷新清单，按钮不会停在旧状态', () => {
  const create = VIEW.slice(VIEW.indexOf('async function createRule'), VIEW.indexOf('async function removeRule'))
  assert.match(create, /refreshUnmatched\(context\)/)
})

console.log('== 新建科目弹窗 ==')

t('弹窗**一张发票一行**（多项目也不摊成多条）', () => {
  assert.match(VIEW, /v-model="quickVisible"/)
  assert.match(VIEW, /:key="row\.record_id"/)
  const open = VIEW.slice(VIEW.indexOf('function openQuickCreate'), VIEW.indexOf('function switchMatchType'))
  assert.match(open, /groups\.get\(row\.record_id\)/, '按发票归拢')
  assert.match(open, /group\.items\.push/, '同一张票的项目挂在它下面')
})

t('匹配对象可切换；切到供应商/客户时关键词是对方单位名', () => {
  assert.match(VIEW, /@change="switchMatchType\(row\)"/)
  const fn = VIEW.slice(VIEW.indexOf('function switchMatchType'))
  assert.match(fn.slice(0, 300), /row\.keyword = row\.party/)
})

t('供应商/客户：整张票只配一条规则，不是每个项目一条', () => {
  const save = VIEW.slice(VIEW.indexOf('async function saveQuickRules'))
  // 这个分支里要先出现 SELLER 的单条规则，再出现按项目循环的 ITEM 分支
  const seller = save.indexOf("group.match_type === 'SELLER'")
  const itemPush = save.indexOf('for (const item of group.items)')
  assert.ok(seller > 0 && itemPush > seller, 'SELLER 分支要单独出一条，ITEM 才逐项')
  assert.match(save.slice(seller, itemPush), /match_type: 'SELLER'/)
})

t('同一张票有多个未匹配项目时，弹窗里能分别看到', () => {
  assert.match(VIEW, /v-for="\(item, index\) in row\.items"/)
  assert.match(VIEW, /v-model="item\.subject_id"/)
})

t('入账科目可检索已有末级科目，也可快捷新建科目', () => {
  assert.match(VIEW, /filterable[^>]*>\s*<el-option v-for="s in subjects"/)
  assert.match(VIEW, /新建科目/)
  assert.doesNotMatch(VIEW, /新建末级科目/, '按钮就叫「新建科目」')
  assert.match(VIEW, /<SubjectFormDialog[^>]*v-model="quickSubjectVisible"/)
})

t('建科目时科目名预填这一行的关键词', () => {
  const open = VIEW.slice(
    VIEW.indexOf('async function openQuickSubject'),
    VIEW.indexOf('function onQuickSubjectSaved')
  )
  assert.match(open, /quickSubjectPreset\.value = String\(target\.keyword/,
    '关键词就是这张票要入账的东西，别再让人抄一遍')
  assert.match(VIEW, /:preset-name="quickSubjectPreset"/, '走只填名称那条路，不当编码/指着已有科目')
  // 科目建好后自动填进这一行的入账科目
  const saved = VIEW.slice(VIEW.indexOf('function onQuickSubjectSaved'))
  assert.match(saved.slice(0, 500), /target\.subject_id = created\.id/)
})

t('科目落当前会计年度', () => {
  const const_ = VIEW.slice(VIEW.indexOf('const subjectYear'))
  assert.match(const_.slice(0, 200), /store\.currentPeriod\?\.year/)
})

t('同一关键词只建一条规则（同一个供应商的几张票会撞上）', () => {
  assert.match(VIEW, /const key = `\$\{rule\.match_type\}\|\$\{rule\.invoice_type\}\|\$\{rule\.keyword\}`/)
  assert.match(VIEW, /seen\.has\(key\)/)
})

t('规则建好后重算相关批次，兜底标记才会消失', () => {
  assert.match(VIEW, /invoiceApi\.previewBatch\(context\.bookId, id, local\)/)
})

t('科目弹窗：只给 presetName 时预填名称，不接管编码与上级', () => {
  const DIALOG = fs.readFileSync(
    new URL('../src/components/SubjectFormDialog.vue', import.meta.url), 'utf8')
  assert.match(DIALOG, /presetName: \{ type: String/, '要有只填名称的入口')
  assert.match(DIALOG, /const typedName = String\(props\.presetName/)
  assert.match(DIALOG, /form\.name = asName \? typed : typedName/, '人敲的还是优先，其次才是预设名称')
})

t('本页不留常驻说明条（用户 2026-11-17：提示要少）', () => {
  assert.doesNotMatch(VIEW, /同一优先级下取更长关键词/, '科目规则卡上的说明条已删')
  assert.doesNotMatch(VIEW, /进项发票默认按「项目名称」匹配/, '弹窗顶部的说明条已删')
})

console.log(`\n${pass} passed, ${fail} failed`)
if (fail) process.exit(1)
