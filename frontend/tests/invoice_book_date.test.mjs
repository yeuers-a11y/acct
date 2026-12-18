/**
 * 「入账时间」：这张票记到哪一天。
 *
 * 默认是**开票时间** —— 跟过去完全一样（制证时凭证日期就是开票日期）。
 * 手工改了就按改的来：跨月收付款时，账要记在钱动的那天。
 *
 * 盯三件事：
 *
 *  ① 控件摆在结算科目后面、忽略按钮前面（用户 2026-11-02 批注的位置）；
 *  ② 默认就是开票时间 —— 不点什么就是它；
 *  ③ 改完**立刻落库**（跟「忽略这张」同一个道理）：改完就该按新日期
 *     生成凭证，不能还要再点一次「重新计算预览」才知道改没改成。
 *
 * 服务端那半边（凭证日期真的按入账时间走、坏日期只标红这一张）由后端
 * 用例盯着：backend/tests/test_invoice_book_date.py。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const VIEW = fs.readFileSync(
  new URL('../src/views/voucher/InvoiceImport.vue', import.meta.url), 'utf8')
const API = fs.readFileSync(
  new URL('../src/api/invoice.js', import.meta.url), 'utf8')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK  ', name); pass++ }
  catch (e) { console.log('  FAIL', name, '—', e.message); fail++ }
}

/** 取出某个函数的源码（连前面的 async 一起）。 */
function fnSource(name) {
  const start = VIEW.indexOf(`function ${name}`)
  assert.notEqual(start, -1, `找不到 ${name}`)
  const async = VIEW.slice(Math.max(0, start - 6), start) === 'async '
  const from = async ? start - 6 : start
  const rest = VIEW.slice(from)
  const end = rest.indexOf('\n}\n')
  return rest.slice(0, end + 2)
}

console.log('== 入账时间：默认开票时间，改了立刻生效 ==')

t('展开行里有「入账时间」这个控件', () => {
  assert.match(VIEW, /label="入账时间"/)
})

t('摆在结算科目之后、忽略按钮之前', () => {
  const settlement = VIEW.indexOf('label="结算科目"')
  const bookDate = VIEW.indexOf('label="入账时间"')
  const ignore = VIEW.indexOf('忽略这张</el-button>')
  assert.ok(settlement > -1 && bookDate > settlement && ignore > bookDate,
    '入账时间要在结算科目之后、忽略这张之前')
})

t('默认是开票时间', () => {
  const m = VIEW.match(/const bookDateMode = \(row\) =>[^\n]*/)
  assert.ok(m, '找不到 bookDateMode')
  assert.match(m[0], /'ISSUE'/)
  assert.match(m[0], /row\.resolution\?\.book_date_mode/)
})

t('下拉里有「开票时间」与「自定义日期」两个选择', () => {
  assert.match(VIEW, /value="ISSUE"/)
  assert.match(VIEW, /value="CUSTOM"/)
  assert.match(VIEW, /开票时间/)
})

t('日期选择器只在自定义时才出现（el-date-picker 的日历是常驻渲染的）', () => {
  // 下拉在「不是自定义」时出现，日期选择器是它的 v-else —— 两者不并排。
  const seg = VIEW.slice(VIEW.indexOf('label="入账时间"'), VIEW.indexOf('label="入账时间"') + 1600)
  assert.match(seg, /v-if="bookDateMode\(row\) !== 'CUSTOM'"/)
  assert.match(seg, /<el-date-picker[\s\S]{0,80}?v-else/)
})

t('改完会调接口落库（只重算这一张）', () => {
  const src = fnSource('saveBookDate')
  assert.match(src, /await invoiceApi\.previewRecord\(/)
  assert.match(src, /overridePayload\(\)/)
  assert.match(src, /const payloadAfterSave = await invoiceApi\.previewRecord\(/)
  assert.match(src, /mergeBatchPayload\(payloadAfterSave\)/)
})

t('落库失败要报出来 —— 界面不能和库里对不上', () => {
  const src = fnSource('saveBookDate')
  assert.match(src, /catch/)
  assert.match(src, /ElMessage\.error/)
})

t('接口客户端有 previewRecord，路由是 records/{id}/preview', () => {
  assert.match(API, /export const previewRecord/)
  assert.match(API, /records\/\$\{recordId\}\/preview/)
})

t('切回开票时间时把日期存成空串（删键删不掉的）', () => {
  const src = fnSource('setBookDateMode')
  assert.match(src, /book_date_mode = mode/)
  assert.match(src, /mode === 'ISSUE'/)
  assert.match(src, /book_date = ''/)
})

t('入账时间保存期间，二次事件先被挡在本地覆盖之前', () => {
  for (const name of ['setBookDateMode', 'setBookDate']) {
    const src = fnSource(name)
    const guard = src.indexOf('batchMutationBusy.value')
    const mutate = src.indexOf('ensureOverride(row)')
    assert.ok(guard >= 0 && guard < mutate, `${name} 在检查保存锁之前就改了界面状态`)
    assert.match(src, /!store\.canWrite/)
  }
  // 批级变更锁必须把「这张正在保存」算进去，否则两道判据会漏掉它
  assert.match(VIEW, /const batchMutationBusy = computed\(\(\) => \([\s\S]{0,300}?savingDateId\.value !== null/)
})

console.log(fail === 0 ? '\n全部通过' : `\n${fail} 条没过`)
process.exit(fail === 0 ? 0 : 1)

t('「入账科目」的下拉填满整格，「兜底」标记还在同一行', () => {
  assert.match(VIEW, /class="subject-cell"/)
  assert.match(VIEW, /\.subject-cell \.el-select \{ flex: 1 1 0; min-width: 0; \}/)
  // 下拉不再写死宽度（写死就会在右边留一块空白）
  assert.doesNotMatch(VIEW, /style="width: 160px"/)
})
