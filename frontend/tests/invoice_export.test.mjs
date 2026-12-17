/**
 * 「导出异常明细」按钮。
 *
 * **这件事要解决什么。**
 *
 * 批次页上那几十张票是摊在页面里的：用户要拿着它们去**账上**逐张核对
 * （尤其「可能重复记账」那几张 —— 要翻凭证才认得出是不是同一笔）。
 * 摊在屏幕上的东西没法筛、没法勾，也没法转给同事核。
 *
 * 按钮摆在**概要提示框右边的空白里**，不与卡片头部那排「会改数据」的
 * 按钮（重新计算预览 / 作废批次 / 确认生成）混在一起 —— 导出是只读的，
 * 混进去容易被当成第四个动作点下去。
 *
 * 导出的内容与口径在 ``backend/app/invoice/export.py``（后端是权威）：
 * 这一批**还没入账**的那些，未入账、异常、可能重复记账、已忽略全都在里面。
 * 这一组盯**前端这一侧**：按钮摆在哪、点了调谁、什么时候不该点。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const VIEW = fs.readFileSync(
  new URL('../src/views/voucher/InvoiceImport.vue', import.meta.url), 'utf8')
const INVOICE_API = fs.readFileSync(
  new URL('../src/api/invoice.js', import.meta.url), 'utf8')
const PRINT_API = fs.readFileSync(
  new URL('../src/api/print.js', import.meta.url), 'utf8')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK  ', name); pass++ }
  catch (e) { console.log('  FAIL', name, '—', e.message); fail++ }
}
/** 异步用例：t() 只跑同步的，异步的要 await 这个。 */
const ta = async (name, fn) => {
  try { await fn(); console.log('  OK  ', name); pass++ }
  catch (e) { console.log('  FAIL', name, '—', e.message); fail++ }
}

/** 概要提示框那一整块（带 alert-summary 类的那个 el-alert）。 */
const alertBlock = () => {
  // **v-else 后面必须跟空白**：页面上还有一个 `<el-alert v-else-if=...>`（解析
  // 失败那一支），只写 `v-else` 会先匹配到它 —— 那就框不住概要提示框了，
  // 「按钮在概要提示框里」这条断言也就证明不了任何事。
  const m = VIEW.match(/<el-alert v-else\s[\s\S]*?<\/el-alert>/)
  assert.ok(m, '找不到概要提示框')
  return m[0]
}

/**
 * 从 print.js 里把 blobDetail 抠出来直接跑。
 *
 * **为什么不用 import**：那个模块 import 的是 './client'（无扩展名），
 * node 直接 import 会找不到 —— vite 的解析规则，node 不认。
 * 抠出来跑跑的是**仓库里那份源码本身**，比正则匹配源码可靠。
 */
const blobDetail = () => {
  const m = PRINT_API.match(/async function blobDetail[\s\S]*?\n}/)
  assert.ok(m, 'print.js 里找不到 blobDetail')
  // eslint-disable-next-line no-new-func
  return new Function(`return (${m[0]})`)()
}

console.log('== 按钮摆在概要提示框右边的空白里 ==')

t('按钮在概要提示框里', () => {
  assert.match(alertBlock(), /导出异常明细/)
})

t('按钮在提示框的标题槽里（不是描述槽）', () => {
  const block = alertBlock()
  assert.match(block, /<template #title>/)
  const title = block.match(/<template #title>[\s\S]*?<\/template>/)
  assert.ok(title, '提示框里没有标题槽')
  assert.match(title[0], /导出异常明细/)
})

t('按钮在标题行的右边（那一行自己把按钮推到右边）', () => {
  assert.match(VIEW, /alert-summary-row/)
  assert.match(VIEW, /\.alert-summary-row \{[^}]*justify-content: space-between/)
})

t('概要的内容区要撑满（不撑满就靠不到右边）', () => {
  assert.match(VIEW, /\.alert-summary :deep\(\.el-alert__content\) \{ flex: 1; \}/)
})

console.log('== 点了它做什么 ==')

t('按钮调的是导出那个动作', () => {
  assert.match(VIEW, /@click="exportExceptionDetail"/)
})

t('那个动作调的是接口层的导出', () => {
  const fn = VIEW.match(/async function exportExceptionDetail\(\)[\s\S]*?\n}/)
  assert.ok(fn, '找不到 exportExceptionDetail')
  assert.match(fn[0], /invoiceApi\.exportExceptions\(bookId, batchId\)/)
})

t('导出走带鉴权的下载（裸链接会 401）', () => {
  assert.match(INVOICE_API, /exportExceptions[\s\S]*downloadFile\(/)
  assert.match(INVOICE_API, /exceptions\.xlsx/)
})

t('导出中按钮要有反馈（转圈）', () => {
  assert.match(VIEW, /:loading="exporting"/)
})

console.log('== 什么时候不该点 ==')

t('没有未入账的发票时按钮是灰的', () => {
  assert.match(VIEW, /:disabled="!unbookedCount"/)
})

t('「未入账」按有没有凭证算，不是按状态', () => {
  // 判据只写一处（unbookedRows），张数由它算出来 —— 同一份文件里再写一遍
  // `!row.voucher_id` 就又有了两个出处。
  assert.match(VIEW, /const unbookedRows = computed\(\(\) => allInvoices\.value\.filter\(row => !row\.voucher_id\)\)/)
  assert.match(VIEW, /const unbookedCount = computed\(\(\) => unbookedRows\.value\.length\)/)
  const rest = VIEW.replace(/const unbookedRows = computed\([^\n]*\n/, '')
  assert.doesNotMatch(rest, /!row\.voucher_id/, '判据在别处又写了一遍')
})

console.log('== 导出失败时，后端那句话要能送到界面上 ==')

await ta('blobDetail 能从 blob 里取出后端的中文说明', async () => {
  const detail = await blobDetail()({
    data: { text: async () => JSON.stringify({ detail: '这一批没有未入账的发票，没有可导出的异常明细' }) },
  })
  assert.equal(detail, '这一批没有未入账的发票，没有可导出的异常明细')
})

await ta('取不到就返回 null（由调用方兜底「导出失败」）', async () => {
  assert.equal(await blobDetail()({ data: { text: async () => 'not json' } }), null)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
