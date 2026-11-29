/**
 * 共享卡对账：业务逻辑与关联对照筛选核心单测。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

const model = await import('../src/sharedcard/model.js')

test('月份标签：年补四位、月补两位', () => {
  const { monthLabel } = model
  assert.equal(monthLabel(2026, 8), '2026-08')
  assert.equal(monthLabel(2026, 12), '2026-12')
  assert.equal(monthLabel(2026, 1), '2026-01')
  assert.equal(monthLabel(999, 3), '0999-03')
})

test('候选月份：前后各三个月，跨年也对得上', () => {
  const { monthChoices } = model
  assert.deepEqual(monthChoices('2026-09', 3), [
    '2026-06', '2026-07', '2026-08', '2026-09', '2026-10', '2026-11', '2026-12',
  ])
  assert.deepEqual(monthChoices('2026-12', 3), [
    '2026-09', '2026-10', '2026-11', '2026-12', '2027-01', '2027-02', '2027-03',
  ])
  assert.deepEqual(monthChoices('2026-01', 3), [
    '2025-10', '2025-11', '2025-12', '2026-01', '2026-02', '2026-03', '2026-04',
  ])
  assert.deepEqual(monthChoices('', 3), [])
})

test('勾选月份：勾上就加上，勾掉就减去', () => {
  const { toggleMonth } = model
  assert.deepEqual(toggleMonth(['2026-09'], '2026-08'), ['2026-08', '2026-09'])
  assert.deepEqual(toggleMonth(['2026-08', '2026-09'], '2026-09'), ['2026-08'])
  assert.deepEqual(toggleMonth(['2026-09'], '2026-09'), [])
})

test('勾选月份：结果始终按时间排序', () => {
  const { toggleMonth } = model
  assert.deepEqual(toggleMonth(['2026-10'], '2026-09'), ['2026-09', '2026-10'])
  assert.deepEqual(toggleMonth(['2026-08'], '2026-11'), ['2026-08', '2026-11'])
})

test('金额：千分位与差额符号', () => {
  const { money, diffClass } = model
  assert.equal(money('100007401.00'), '100,007,401.00')
  assert.equal(money('-1234.5'), '-1,234.5')
  assert.equal(money(''), '—')
  assert.equal(diffClass('-1.00'), 'sc-danger')
  assert.equal(diffClass('0.00'), 'sc-ok')
  assert.equal(diffClass('12.00'), 'sc-warn')
})

test('导出期间：起止之间的月份（闭区间）', () => {
  const { monthsInRange } = model
  const months = ['2026-07', '2026-08', '2026-09', '2026-10']
  assert.deepEqual(monthsInRange(months, '2026-08', '2026-09'), ['2026-08', '2026-09'])
  assert.deepEqual(monthsInRange(months, '2026-09', '2026-09'), ['2026-09'])
  assert.deepEqual(monthsInRange(['2026-09'], '2026-08', '2026-09'), ['2026-09'])
})

test('导出期间：没选出区间就是空', () => {
  const { monthsInRange } = model
  const months = ['2026-08', '2026-09']
  assert.deepEqual(monthsInRange(months, '', '2026-09'), [])
  assert.deepEqual(monthsInRange(months, '2026-08', ''), [])
  assert.deepEqual(monthsInRange(months, '2026-09', '2026-08'), [])
})

test('核对判定：等额核平、容缺原因拦截、容缺补流水、账面互抵与方向校验', () => {
  const { evaluateVerdict } = model
  const bookMap = new Map([
    [1, { id: 1, name: '甲账套' }],
    [2, { id: 2, name: '乙账套' }],
  ])
  const txIn = { id: 'tx-1', direction: 'IN', amount_cents: 10000, owner_book_id: 1, ownership: 'MANUAL' }
  const txOut = { id: 'tx-2', direction: 'OUT', amount_cents: 10000, owner_book_id: 1, ownership: 'MANUAL' }
  const txConflict = { id: 'tx-3', direction: 'IN', amount_cents: 10000, owner_book_id: null, ownership: 'CONFLICT' }
  const entryDebit = { id: 101, book_id: 1, direction: 'DEBIT', amount_cents: 10000, reference_ok: true, period: '2026-08' }
  const entryDebitBig = { id: 102, book_id: 1, direction: 'DEBIT', amount_cents: 15000, reference_ok: true, period: '2026-08' }
  const entryCredit = { id: 103, book_id: 2, direction: 'CREDIT', amount_cents: 10000, reference_ok: true, period: '2026-08' }

  const baseCtx = {
    txGroupOf: () => null,
    entryGroupOf: () => null,
    canWriteBooks: [1, 2],
    inLedgerScope: () => true,
    bookMap,
    ownerOf: t => t.owner_book_id,
    ownerConflictOf: t => t.ownership === 'CONFLICT',
  }

  // 等额核平
  const okRes = evaluateVerdict({ ...baseCtx, pickedBank: [txIn], pickedEntries: [entryDebit] })
  assert.equal(okRes.ok, true)
  assert.equal(okRes.diff, 0)

  // 方向相反被拦截
  const oppRes = evaluateVerdict({ ...baseCtx, pickedBank: [txOut], pickedEntries: [entryDebit] })
  assert.equal(oppRes.ok, false)
  assert.match(oppRes.text, /方向相反/)

  // 归属冲突被拦截
  const conflictRes = evaluateVerdict({ ...baseCtx, pickedBank: [txConflict], pickedEntries: [entryDebit] })
  assert.equal(conflictRes.ok, false)
  assert.match(conflictRes.text, /归属冲突/)

  // 容缺未填原因被拦截，填写后放行
  const gapNoNote = evaluateVerdict({ ...baseCtx, pickedBank: [txIn], pickedEntries: [entryDebitBig], diffNote: '' })
  assert.equal(gapNoNote.ok, false)
  assert.match(gapNoNote.text, /差额原因/)
  const gapWithNote = evaluateVerdict({ ...baseCtx, pickedBank: [txIn], pickedEntries: [entryDebitBig], diffNote: '次月到账' })
  assert.equal(gapWithNote.ok, true)
  assert.equal(gapWithNote.diff, -5000)

  // 容缺组补流水
  const partialGroup = { id: 9, direction: 'IN', diff_cents: -5000 }
  const txTopup = { id: 'tx-4', direction: 'IN', amount_cents: 5000, owner_book_id: 1, ownership: 'MANUAL' }
  const topupRes = evaluateVerdict({
    ...baseCtx,
    entryGroupOf: id => (id === 102 ? partialGroup : null),
    pickedBank: [txTopup],
    pickedEntries: [entryDebitBig],
  })
  assert.equal(topupRes.ok, true)
  assert.equal(topupRes.diff, 0)
  assert.equal(topupRes.topup.id, 9)

  // 账面互抵（不选流水，一借一贷等额）
  const offsetRes = evaluateVerdict({
    ...baseCtx,
    pickedBank: [],
    pickedEntries: [entryDebit, entryCredit],
  })
  assert.equal(offsetRes.ok, true)
  assert.equal(offsetRes.offset, true)

  // 收支混合净额抵平：IN 100 + OUT 40 = +60 ↔ DEBIT 60
  const txOutSmall = { id: 'tx-out-s', direction: 'OUT', amount_cents: 4000, owner_book_id: 1, ownership: 'MANUAL' }
  const entryDebit60 = { id: 104, book_id: 1, direction: 'DEBIT', amount_cents: 6000, reference_ok: true, period: '2026-08' }
  const mixedRes = evaluateVerdict({
    ...baseCtx,
    pickedBank: [txIn, txOutSmall],
    pickedEntries: [entryDebit60],
  })
  assert.equal(mixedRes.ok, true)
  assert.equal(mixedRes.mixed, true)
  assert.equal(mixedRes.diff, 0)

  // 收支混合但净额与分录方向相反仍被拦截
  const entryCredit60 = { id: 105, book_id: 1, direction: 'CREDIT', amount_cents: 6000, reference_ok: true, period: '2026-08' }
  const mixedOppRes = evaluateVerdict({
    ...baseCtx,
    pickedBank: [txIn, txOutSmall],
    pickedEntries: [entryCredit60],
  })
  assert.equal(mixedOppRes.ok, false)
  assert.match(mixedOppRes.text, /方向相反/)

  // 银行收支等额自平（不选分录）
  const bankOffsetRes = evaluateVerdict({
    ...baseCtx,
    pickedBank: [txIn, txOut],
    pickedEntries: [],
  })
  assert.equal(bankOffsetRes.ok, true)
  assert.equal(bankOffsetRes.bankOffset, true)
  assert.equal(bankOffsetRes.diff, 0)

  // 多付容缺组补入反向退款流水（有快照精确算净额）
  const overpaidGroup = {
    id: 10,
    direction: 'OUT',
    diff_cents: 4000,
    books: [{ book_id: 1, amount_cents: 6000 }],
    bank_snapshot: [{ id: 'tx-2', direction: 'OUT', amount_cents: 10000 }],
    entry_snapshot: [{ id: 105, book_id: 1, direction: 'CREDIT', amount_cents: 6000 }],
  }
  const txRefund40 = { id: 'tx-in-40', direction: 'IN', amount_cents: 4000, owner_book_id: 1, ownership: 'MANUAL' }
  const refundTopupRes = evaluateVerdict({
    ...baseCtx,
    entryGroupOf: id => (id === 105 ? overpaidGroup : null),
    pickedBank: [txRefund40],
    pickedEntries: [entryCredit60],
  })
  assert.equal(refundTopupRes.ok, true)
  assert.equal(refundTopupRes.diff, 0)

  // 补入反向流水导致净额与账面方向相反被拦截
  const txBigIn = { id: 'tx-in-big', direction: 'IN', amount_cents: 20000, owner_book_id: 1, ownership: 'MANUAL' }
  const badTopupRes = evaluateVerdict({
    ...baseCtx,
    entryGroupOf: id => (id === 105 ? overpaidGroup : null),
    pickedBank: [txBigIn],
    pickedEntries: [entryCredit60],
  })
  assert.equal(badTopupRes.ok, false)
  assert.match(badTopupRes.text, /方向相反/)
})

test('关联对照：按凭证号、金额（忽略千分位逗号）、摘要及状态筛选', () => {
  const { enrichReconciliationGroups, filterReconciliationGroups } = model
  const bookMap = new Map([
    [1, { id: 1, name: '优尚账套' }],
    [2, { id: 2, name: '小酒馆账套' }],
  ])
  const txMap = new Map([
    ['tx-1', {
      id: 'tx-1',
      tx_date: '2026-09-02',
      tx_time: '09:10:00',
      direction: 'IN',
      amount_cents: 1428571,
      balance_cents: 5000000,
      counterparty: '美团点评结算',
      purpose: '门店营业款',
      summary: '9月结算',
      sources: [{ statement_id: 1, filename: '招行9月.xlsx', seq: 12 }],
    }],
  ])
  const entryMap = new Map([
    [501, {
      id: 501,
      book_id: 1,
      book_name: '优尚账套',
      voucher_id: 88,
      voucher_no: '记-12',
      voucher_date: '2026-08-31',
      period: '2026-08',
      subject_code: '100201',
      subject_name: '招行基本户',
      summary: '确认8月美团收入',
      direction: 'DEBIT',
      amount_cents: 1028571,
      voucher_status: 'POSTED',
    }],
    [502, {
      id: 502,
      book_id: 2,
      book_name: '小酒馆账套',
      voucher_id: 19,
      voucher_no: '记-5',
      voucher_date: '2026-08-31',
      period: '2026-08',
      subject_code: '100202',
      subject_name: '招行基本户',
      summary: '代收酒馆营业款',
      direction: 'DEBIT',
      amount_cents: 400000,
      voucher_status: 'POSTED',
    }],
  ])

  const groups = [
    {
      id: 1,
      active: true,
      stale: false,
      direction: 'IN',
      amount_cents: 1428571,
      entry_amount_cents: 1428571,
      diff_cents: 0,
      books: [
        { book_id: 1, amount_cents: 1028571 },
        { book_id: 2, amount_cents: 400000 },
      ],
      bank: ['tx-1'],
      entries: [501, 502],
      bank_snapshot: [{ id: 'tx-1', tx_date: '2026-09-02', direction: 'IN', amount_cents: 1428571 }],
      entry_snapshot: [
        { id: 501, book_id: 1, voucher_id: 88, voucher_no: '记-12', period: '2026-08', amount_cents: 1028571, direction: 'DEBIT' },
        { id: 502, book_id: 2, voucher_id: 19, voucher_no: '记-5', period: '2026-08', amount_cents: 400000, direction: 'DEBIT' },
      ],
      created_at: '2026-09-05T02:00:00Z',
    },
    {
      id: 2,
      active: true,
      stale: false,
      direction: 'OFFSET',
      amount_cents: 0,
      entry_amount_cents: 50000,
      diff_cents: 0,
      books: [{ book_id: 1, amount_cents: 50000 }],
      bank: [],
      entries: [503],
      bank_snapshot: [],
      entry_snapshot: [{ id: 503, book_id: 1, voucher_id: 90, voucher_no: '记-15', period: '2026-08', amount_cents: 50000, direction: 'DEBIT', summary: '内部调账' }],
      created_at: '2026-09-06T02:00:00Z',
    },
  ]

  const enriched = enrichReconciliationGroups(groups, { txMap, entryMap, bookMap, active: true })
  assert.equal(enriched[0].kind, 'balanced')
  assert.equal(enriched[1].kind, 'offset')

  // 按凭证号反查
  assert.equal(filterReconciliationGroups(enriched, { query: '记-12' }).length, 1)
  assert.equal(filterReconciliationGroups(enriched, { query: '记-12' })[0].id, 1)

  // 按金额（不带逗号）反查
  assert.equal(filterReconciliationGroups(enriched, { query: '14285.71' }).length, 1)

  // 按银行对方反查
  assert.equal(filterReconciliationGroups(enriched, { query: '美团点评' }).length, 1)

  // 按账套筛选
  assert.equal(filterReconciliationGroups(enriched, { bookId: '2' }).length, 1)
  assert.equal(filterReconciliationGroups(enriched, { bookId: '1' }).length, 2)

  // 按状态筛选账面互抵
  assert.equal(filterReconciliationGroups(enriched, { status: 'offset' }).length, 1)
  assert.equal(filterReconciliationGroups(enriched, { status: 'offset' })[0].id, 2)

  // MIXED 组（含收支混选及银行自平）富化与状态筛选
  const mixedGroups = [
    {
      id: 3,
      active: true,
      stale: false,
      direction: 'MIXED',
      amount_cents: 0,
      entry_amount_cents: 0,
      diff_cents: 0,
      books: [],
      book_id: 1,
      bank: ['tx-in', 'tx-out'],
      entries: [],
      bank_snapshot: [
        { id: 'tx-in', tx_date: '2026-09-02', direction: 'IN', amount_cents: 50000 },
        { id: 'tx-out', tx_date: '2026-09-03', direction: 'OUT', amount_cents: 50000 },
      ],
      entry_snapshot: [],
      created_at: '2026-09-07T02:00:00Z',
    },
  ]
  const mixedEnriched = enrichReconciliationGroups(mixedGroups, { bookMap, active: true })
  assert.equal(mixedEnriched[0].kind, 'mixed')
  assert.equal(filterReconciliationGroups(mixedEnriched, { status: 'mixed' }).length, 1)
})

test('工作台银行列表只返回待核对流水，不混入已核对组', () => {
  const { filterPendingBankRows } = model
  const txs = [
    { id: 'tx-1', tx_date: '2026-09-01', direction: 'IN', amount_cents: 1000, amount: '10.00', counterparty: '甲' },
    { id: 'tx-2', tx_date: '2026-09-02', direction: 'OUT', amount_cents: 2000, amount: '20.00', counterparty: '乙' },
  ]
  const res = filterPendingBankRows(txs, {
    txGroupOf: id => (id === 'tx-1' ? { id: 1 } : null),
  })
  assert.deepEqual(res.map(t => t.id), ['tx-2'])
})

test('连续资金线断点识别与差额计算', () => {
  const { chainGaps, computeChainDiff } = model
  const txMap = new Map([
    ['tx-10', { id: 'tx-10', tx_date: '2026-09-05', tx_time: '10:00:00' }],
    ['tx-11', { id: 'tx-11', tx_date: '2026-10-01', tx_time: '09:00:00' }],
  ])
  const issues = [
    { kind: 'balance_gap', transaction: 'tx-10', difference: '100.00' },
    { kind: 'balance_gap', transaction: 'tx-11', difference: '-50.00' },
  ]
  assert.equal(chainGaps(issues, txMap, '2026-09').length, 1)
  assert.equal(chainGaps(issues, txMap, '').length, 2)
  assert.equal(computeChainDiff({ opening: 1000, debit: 500, credit: 200, closing: 1400 }), 100)
})
