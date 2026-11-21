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
import { periodsOfYear, voucherTotal, yearsOfPeriods } from '../src/utils/batchPrint.js'

const PERIODS = [
  { id: 1, year: 2026, month: 1, ord: 1, code: '2026-01', vouchers: 12 },
  { id: 2, year: 2026, month: 2, ord: 2, code: '2026-02', vouchers: 8 },
  { id: 3, year: 2026, month: 3, ord: 3, code: '2026-03', vouchers: 0 },
  { id: 4, year: 2025, month: 12, ord: 0, code: '2025-12', vouchers: 5 },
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

test('页面把勾到的期间按 period_ids 传给打印接口', () => {
  const src = fs.readFileSync(
    fileURLToPath(new URL('../src/views/print/BatchPrint.vue', import.meta.url)), 'utf8')
  assert.match(src, /period_ids:\s*printScope\.value\.join\(','\)/,
    '页面没有把勾选的期间传给打印接口')
  assert.match(src, /print\/vouchers\.html/, '打印接口路径不对')
})
