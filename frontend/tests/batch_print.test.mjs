/**
 * 「批量打印」页面的三段纯逻辑（年度 / 该年的期间 / 勾选的凭证张数）。
 *
 * 顺带盯住**页面的接线**：页面必须把勾到的期间按 `period_ids` 传给打印接口 ——
 * 漏了它，勾几个月都只印当前那一个期间（而且界面看不出差别）。
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'
import { invoiceTotal, periodsOfYear, voucherTotal, yearsOfPeriods } from '../src/utils/batchPrint.js'

const PERIODS = [
  { id: 1, year: 2026, month: 1, ord: 1, code: '2026-01', vouchers: 12, invoice_pages: 0 },
  { id: 2, year: 2026, month: 2, ord: 2, code: '2026-02', vouchers: 8, invoice_pages: 5 },
  { id: 3, year: 2026, month: 3, ord: 3, code: '2026-03', vouchers: 0, invoice_pages: 0 },
  { id: 4, year: 2025, month: 12, ord: 0, code: '2025-12', vouchers: 5, invoice_pages: 210 },
]

test('年度从新到旧排，重复的年份只留一个', () => {
  assert.deepEqual(yearsOfPeriods(PERIODS), [2026, 2025])
  assert.deepEqual(yearsOfPeriods([]), [])
})

test('只给这一年的期间，按账套内的先后排', () => {
  assert.deepEqual(periodsOfYear(PERIODS, 2026).map((p) => p.id), [1, 2, 3])
  assert.deepEqual(periodsOfYear(PERIODS, 2025).map((p) => p.id), [4])
  assert.deepEqual(periodsOfYear(PERIODS, 2027), [])
})

test('勾了哪几个期间，就合计哪几个期间的凭证张数', () => {
  assert.equal(voucherTotal(PERIODS, [1, 3]), 12)
  assert.equal(voucherTotal(PERIODS, [1, 2, 3]), 20)
  assert.equal(voucherTotal(PERIODS, []), 0)
  // 没勾的期间不许算进去
  assert.equal(voucherTotal(PERIODS, [2]), 8)
})

test('勾了哪几个期间，就合计哪几个期间带出的发票页数', () => {
  // 发票页数由后端按 payload.page_span 算好随期间下发，前端只做合计 ——
  // 打开预览之前要拿它拦「超过 200 张」那道闸。
  assert.equal(invoiceTotal(PERIODS, [2]), 5)
  assert.equal(invoiceTotal(PERIODS, [1, 2]), 5)
  assert.equal(invoiceTotal(PERIODS, [1, 2, 4]), 215)
  assert.equal(invoiceTotal(PERIODS, []), 0)
})

test('页面把勾到的期间按 period_ids 传给打印接口', () => {
  const src = fs.readFileSync(
    fileURLToPath(new URL('../src/views/print/BatchPrint.vue', import.meta.url)), 'utf8')
  assert.match(src, /period_ids:\s*printScope\.value\.join\(','\)/,
    '页面没有把勾选的期间传给打印接口')
  assert.match(src, /print\/vouchers\.html/, '打印接口路径不对')
  // 发票页数要在**打开预览之前**交给弹窗拦上限（用户 2026-11-22）。
  assert.match(src, /:invoice-pages="printInvoicePages"/,
    '页面没有把所选期间的发票页数交给打印弹窗')
})
