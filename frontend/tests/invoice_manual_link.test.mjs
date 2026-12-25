/**
 * 把发票关联到已存在的凭证（手工录的凭证，不是按发票生成的）。
 *
 * 这一组盯住界面上的三个入口：
 *  ① 检索页：未入账发票给「关联凭证」，手工关联的给「取消关联」；
 *  ② 批次页：未入账发票给「关联凭证」，已关联的显示凭证号与「取消关联」；
 *  ③ 共用弹窗：只列凭证、默认按月筛、系统生成/结转凭证不可选，确认调关联接口。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const SEARCH = fs.readFileSync(
  new URL('../src/views/voucher/InvoiceSearch.vue', import.meta.url), 'utf8')
const IMPORT = fs.readFileSync(
  new URL('../src/views/voucher/InvoiceImport.vue', import.meta.url), 'utf8')
const DIALOG = fs.readFileSync(
  new URL('../src/components/InvoiceVoucherLinkDialog.vue', import.meta.url), 'utf8')
const INVOICE_API = fs.readFileSync(
  new URL('../src/api/invoice.js', import.meta.url), 'utf8')
const VOUCHER_API = fs.readFileSync(
  new URL('../src/api/voucher.js', import.meta.url), 'utf8')
const HELPERS = fs.readFileSync(
  new URL('../src/views/voucher/invoice_upload.js', import.meta.url), 'utf8')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK  ', name); pass++ }
  catch (e) { console.log('  FAIL', name, '—', e.message); fail++ }
}

console.log('== 接口 ==')

t('关联/取消关联走发票记录下的 voucher 接口', () => {
  assert.match(INVOICE_API, /export const linkRecordVoucher = \(bookId, recordId, voucherId\)/)
  assert.match(INVOICE_API, /invoices\/records\/\$\{recordId\}\/voucher`/)
  assert.match(INVOICE_API, /\{ voucher_id: voucherId \}/)
  assert.match(INVOICE_API, /export const unlinkRecordVoucher = \(bookId, recordId\)/)
  assert.match(INVOICE_API, /http\.delete\(`\/books\/\$\{bookId\}\/invoices\/records\/\$\{recordId\}\/voucher`\)/)
})

t('挑凭证的列表走独立的 getLatest 槽位，不抢凭证列表页', () => {
  assert.match(VOUCHER_API, /export const queryVouchersForLink = \(bookId, params\) =>/)
  assert.match(VOUCHER_API, /getLatest\('voucher\/link-picker', `\/books\/\$\{bookId\}\/vouchers`, params\)/)
})

console.log('== 共用弹窗 ==')

t('弹窗展示发票摘要与价税合计，方便和凭证核对', () => {
  assert.match(DIALOG, /link-invoice-no/)
  assert.match(DIALOG, /价税合计/)
  assert.match(DIALOG, /invoiceTotal/)
})

t('默认按发票开票月份筛凭证，条件可清空重置', () => {
  assert.match(DIALOG, /function monthRange\(issueDate\)/)
  assert.match(DIALOG, /query\.dates = monthRange\(props\.invoice\?\.issue_date\)/)
  assert.match(DIALOG, /p\.date_from = query\.dates\[0\]/)
  assert.match(DIALOG, /p\.date_to = query\.dates\[1\]/)
  assert.match(DIALOG, /function reset\(\)/)
})

t('支持按凭证号/摘要与分录金额精确筛', () => {
  assert.match(DIALOG, /if \(query\.keyword\) p\.keyword = query\.keyword/)
  assert.match(DIALOG, /p\.min_amount = query\.amount/)
  assert.match(DIALOG, /p\.max_amount = query\.amount/)
})

t('系统按发票生成与结转的凭证不可选', () => {
  assert.match(DIALOG, /const selectable = \(row\) => row\.source !== 'INVOICE' && row\.source !== 'CARRY_FORWARD'/)
  assert.match(DIALOG, /:disabled="!selectable\(row\)"/)
})

t('确认关联调关联接口并把结果交给页面刷新', () => {
  assert.match(DIALOG, /invoiceApi\.linkRecordVoucher\(bookId, invoice\.id, voucher\.id\)/)
  assert.match(DIALOG, /emit\('linked', result\)/)
})

console.log('== 检索页 ==')

t('未入账的发票给「关联凭证」，手工关联的给「取消关联」', () => {
  assert.match(SEARCH, /!row\.voucher_id && row\.status !== 'IGNORED'[\s\S]{0,120}>关联凭证<\/el-button>/)
  assert.match(SEARCH, /row\.voucher_id && row\.voucher_source !== 'INVOICE'[\s\S]{0,200}>取消关联<\/el-button>/)
})

t('检索页挂上关联弹窗，关联成功后重新加载列表', () => {
  assert.match(SEARCH, /<InvoiceVoucherLinkDialog/)
  assert.match(SEARCH, /async function onLinked\(\) \{[\s\S]*?linkVisible\.value = false[\s\S]*?await load\(\)/)
})

t('取消关联前要确认，调取消接口后重新加载', () => {
  assert.match(SEARCH, /async function unlinkVoucher\(row\)/)
  assert.match(SEARCH, /ElMessageBox\.confirm\(/)
  assert.match(SEARCH, /invoiceApi\.unlinkRecordVoucher\(bookId, row\.id\)/)
})

console.log('== 批次页 ==')

t('未入账的发票行有「关联凭证」按钮', () => {
  assert.match(IMPORT, /@click="openLink\(row\)">关联凭证<\/el-button>/)
})

t('已入账行显示凭证号：手工关联的才给「取消关联」', () => {
  assert.match(IMPORT, /class="linked-voucher"/)
  assert.match(IMPORT, /已关联凭证/)
  assert.match(IMPORT, /row\.voucher_source !== 'INVOICE'[\s\S]{0,260}>取消关联<\/el-button>/)
})

t('批次页挂上同一弹窗，关联/取消后重新取整批并合并', () => {
  assert.match(IMPORT, /<InvoiceVoucherLinkDialog/)
  assert.match(IMPORT, /async function onLinked\(result\) \{[\s\S]*?invoiceApi\.getBatch\(bookId, batchId\)[\s\S]*?mergeBatchPayload\(updated\)/)
  assert.match(IMPORT, /invoiceApi\.unlinkRecordVoucher\(bookId, row\.id\)/)
})

console.log('== 状态文案 ==')

t('COMMITTED 统一叫「已入账」（手工关联的凭证不是按发票生成的）', () => {
  assert.match(HELPERS, /COMMITTED: '已入账'/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
