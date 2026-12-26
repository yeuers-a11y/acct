/**
 * 发票检索（src/views/voucher/InvoiceSearch.vue）。
 *
 * 用户 2026-11-01 提的：批次页只管当前打开的那一批，找一张票要翻十几个
 * 批次的「处理历史」，翻不到就以为系统里没有这张票。所以加了一页**跨批次**
 * 的检索，按发票号、项目、凭证号、含税金额找票。
 *
 * 这一组盯四件事：
 *  ① 四个条件都在（少一个就是用户提的需求没实现）；
 *  ② 明细默认展开还是收起跟着「有没有填条件」走（用户 2026-11-25）；
 *  ③ 条件栏下面不摆常驻说明条（用户 2026-11-25：「去掉这个」）；
 *  ④ 分页与改条件只认最新一趟（连点时旧响应会把表格换成旧条件的结果）。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const SEARCH = fs.readFileSync(
  new URL('../src/views/voucher/InvoiceSearch.vue', import.meta.url), 'utf8')
const IMPORT = fs.readFileSync(
  new URL('../src/views/voucher/InvoiceImport.vue', import.meta.url), 'utf8')
const API = fs.readFileSync(
  new URL('../src/api/invoice.js', import.meta.url), 'utf8')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK  ', name); pass++ }
  catch (e) { console.log('  FAIL', name, '—', e.message); fail++ }
}

console.log('== 这个标签页挂上了 ==')

t('发票导入页有「发票检索」这个标签页', () => {
  assert.match(IMPORT, /<el-tab-pane label="发票检索" name="search">/)
  assert.match(IMPORT, /<InvoiceSearch \/>/)
})

t('组件是懒加载的：标签页内容单独成文件', () => {
  assert.match(IMPORT, /import InvoiceSearch from '\.\/InvoiceSearch\.vue'/)
})

console.log('== 五个条件都在 ==')

t('发票号、对方单位、项目、凭证号、含税金额各一个输入框', () => {
  assert.match(SEARCH, /v-model="query\.invoice_no"/)
  assert.match(SEARCH, /v-model="query\.counterparty"/)
  assert.match(SEARCH, /v-model="query\.item"/)
  assert.match(SEARCH, /v-model="query\.voucher_no"/)
  assert.match(SEARCH, /v-model="query\.amount"/)
})

t('「对方单位」框夹在发票号与项目名称之间', () => {
  const bar = SEARCH.match(/<div class="search-bar">([\s\S]*?)<\/div>/)
  assert.ok(bar, '找不到条件栏')
  const order = [...bar[1].matchAll(/v-model="query\.(\w+)"/g)].map(m => m[1])
  assert.deepEqual(order, ['invoice_no', 'counterparty', 'item', 'voucher_no', 'amount'])
})

t('条件是回车即查（不摆「查询」按钮）', () => {
  for (const field of ['invoice_no', 'counterparty', 'item', 'voucher_no', 'amount']) {
    assert.match(SEARCH, new RegExp(`v-model="query\\.${field}"[\\s\\S]{0,200}@keyup\\.enter="search"`))
  }
})

t('五个条件一起发给后端', () => {
  const m = SEARCH.match(/function params\(\) \{[\s\S]*?\n\}/)
  assert.ok(m, '找不到 params()')
  for (const key of ['invoice_no', 'counterparty', 'item', 'voucher_no', 'amount']) {
    assert.ok(m[0].includes(`${key}:`), `params 里没有 ${key}`)
  }
})

console.log('== 口径说明不在界面上 ==')

t('条件栏下面不摆常驻说明条（用户 2026-11-25：「去掉这个」）', () => {
  assert.doesNotMatch(SEARCH, /class="muted search-hint"/)
  assert.doesNotMatch(SEARCH, /\.search-hint \{/)
  assert.doesNotMatch(SEARCH, /1234 查不到 12345\.67/)
})

t('「重置」把对方单位也一起清掉', () => {
  const m = SEARCH.match(/function reset\(\) \{[\s\S]*?\n\}/)
  assert.ok(m, '找不到 reset()')
  assert.match(m[0], /query\.counterparty = ''/)
})

console.log('== 条件栏占满整行 ==')

t('输入框弹性占满横向宽度（右边不留一大块空白）', () => {
  assert.match(SEARCH, /\.search-bar :deep\(\.el-input\) \{ flex: 1 1/)
})

console.log('== 列宽 ==')

t('「对方单位」比「凭证号」宽（用户 2026-11-01：对方单位加宽、凭证号收窄）', () => {
  const w = (label) => {
    const m = SEARCH.match(new RegExp(`label="${label}"[^>]*width="(\\d+)"`))
    assert.ok(m, `找不到 ${label} 列的宽度`)
    return Number(m[1])
  }
  assert.ok(w('对方单位') > w('凭证号'), '对方单位应该比凭证号宽')
})

t('「来源批次」用 min-width：它当弹性列，表格才铺满容器（右边不留白带）', () => {
  assert.match(SEARCH, /label="来源批次" min-width="\d+"/)
})

console.log('== 明细默认展开还是收起，取决于有没有填条件 ==')

t('展开状态用 :expand-row-keys 控制（default-expand-all 只有「全展/全不展」两档）', () => {
  const tag = SEARCH.match(/<el-table[^>]*>/)
  assert.ok(tag, '找不到 el-table')
  assert.match(tag[0], /:expand-row-keys="expandedRowIds"/)
  assert.doesNotMatch(tag[0], /default-expand-all/)
})

t('已落地的查询有条件就全展开，没条件就全收起（输入未回车时不抖动）', () => {
  const m = SEARCH.match(/const expandedRowIds = computed\(\(\) => \((.*)\)\)/)
  assert.ok(m, '找不到 expandedRowIds')
  assert.match(m[1], /appliedHasCriteria\.value \? rows\.value\.map\(r => r\.id\) : \[\]/)
  const loadFn = SEARCH.match(/async function load\(\) \{[\s\S]*?\n\}/)
  assert.ok(loadFn, '找不到 load()')
  assert.match(loadFn[0], /appliedHasCriteria\.value = hasSearchCriteria\(request\)/)
})

t('条件判据是五个条件里的任意一个（金额填 0 也算条件）', () => {
  const m = SEARCH.match(/function hasSearchCriteria\(source\) \{[\s\S]*?\n\}/)
  assert.ok(m, '找不到 hasSearchCriteria')
  for (const key of ['invoice_no', 'counterparty', 'item', 'voucher_no', 'amount']) {
    assert.ok(m[0].includes(`source.${key}`), `条件判据里没有 ${key}`)
  }
  assert.match(m[0], /source\.amount != null/)
})

console.log('== 展开行上方没有空白 ==')

t('展开单元格的四周内边距去掉（element-plus 默认 20px 50px）', () => {
  assert.match(SEARCH, /\.el-table__expanded-cell\) \{ padding: 0/)
})

t('票面明细表不再自带顶部外边距', () => {
  assert.doesNotMatch(SEARCH, /\.detail-table \{[^}]*margin-top/)
})

console.log('== 只认最新一趟 ==')

t('用 useLatestLoad 的代次守卫', () => {
  assert.match(SEARCH, /useLatestLoad\('invoice\/search'\)/)
  assert.match(SEARCH, /if \(isStale\(d\) \|\| store\.bookId !== bookId\) return/)
})

t('改了条件回第一页', () => {
  const m = SEARCH.match(/function search\(\) \{[\s\S]*?\n\}/)
  assert.ok(m)
  assert.match(m[0], /query\.page = 1/)
})

t('后端接口是 /invoices/search，且走 getLatest', () => {
  assert.match(API, /getLatest\('invoice\/search', `\/books\/\$\{bookId\}\/invoices\/search`, params\)/)
})

console.log('== 「查看」看的是原件 ==')

t('操作列的按钮叫「查看」，不是「查看批次」', () => {
  assert.match(SEARCH, />查看<\/el-button>/)
  assert.doesNotMatch(SEARCH, /查看批次/)
})

t('「查看」调的是原件接口', () => {
  assert.match(SEARCH, /invoiceApi\.getOriginal\(/)
  assert.match(API, /getOriginal = \(bookId, recordId\) =>/)
  assert.match(API, /invoices\/records\/\$\{recordId\}\/original/)
})

t('原件在弹窗里按图片摆出来（能预览、能放大）', () => {
  assert.match(SEARCH, /<el-dialog[^>]*originalVisible/)
  // **2026-11-01：原件图改成独立 URL**（走浏览器与边缘缓存），
  // 所以放大预览那串是**从页面对象里映射出来的 URL 列表**，
  // 不再是原来那个「页面数组本身就是 URI 列表」的老写法。
  assert.match(SEARCH, /<el-image[\s\S]*?preview-src-list="originalUrls"/)
  assert.match(SEARCH, /originalUrls = computed\(\(\) => originalPages\.value\.map\(page => page\.url\)\)/)
})

t('原件图取不到时有错误态（不再是 data URI 那种「立刻失败」）', () => {
  assert.match(SEARCH, /<template #error>/)
  assert.match(SEARCH, /original-error/)
})

t('原件不进查询缓存（一份几百 KB 的 PNG data URI）', () => {
  assert.match(API, /skipCache: true/)
})

console.log('== 状态文案只有一份 ==')

t('状态文案与标签颜色放在 invoice_upload.js（批次页与检索页共用）', () => {
  const helpers = fs.readFileSync(
    new URL('../src/views/voucher/invoice_upload.js', import.meta.url), 'utf8')
  assert.match(helpers, /export const invoiceStatusText/)
  assert.match(helpers, /export const invoiceStatusTag/)
  // 批次页不再自己抄一份
  assert.match(IMPORT, /invoiceStatusTag, invoiceStatusText/)
  assert.doesNotMatch(IMPORT, /const invoiceStatusText = /)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
