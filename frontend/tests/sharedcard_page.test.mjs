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

test('容缺组补缺：勾选单张凭证时显示剩余缺口金额而非凭证总额，且支持收入/支出/多付退款', () => {
  const { evaluateVerdict, partialGroupGapSigned } = model
  const bookMap = new Map([[1, { id: 1, name: '甲账套' }]])

  // 场景 1：凭证借方 10000 元，已配银行收入 2000 元，剩余缺口 8000 元
  const entryIn10k = { id: 201, book_id: 1, direction: 'DEBIT', amount_cents: 1000000, reference_ok: true, period: '2026-08' }
  const partialIn = {
    id: 21,
    direction: 'IN',
    diff_cents: -800000,
    books: [{ book_id: 1, amount_cents: 1000000 }],
    entries: [201],
    bank_snapshot: [{ id: 'tx-a', direction: 'IN', amount_cents: 200000 }],
    entry_snapshot: [{ id: 201, book_id: 1, direction: 'DEBIT', amount_cents: 1000000 }],
  }
  assert.equal(partialGroupGapSigned(partialIn), 800000)

  const baseCtx = {
    txGroupOf: () => null,
    entryGroupOf: id => (id === 201 ? partialIn : null),
    canWriteBooks: [1],
    bookMap,
    ownerOf: t => t.owner_book_id,
    ownerConflictOf: t => t.ownership === 'CONFLICT',
  }

  // 仅勾选容缺凭证（尚未选流水）：topup 已进入补缺态，entryTotal 显示缺口 8000（非 10000），diff 显示 -8000
  const beforePick = evaluateVerdict({ ...baseCtx, pickedBank: [], pickedEntries: [entryIn10k] })
  assert.equal(beforePick.ok, false)
  assert.equal(beforePick.topup.id, 21)
  assert.equal(beforePick.entryTotal, 800000)
  assert.equal(beforePick.diff, -800000)
  assert.equal(beforePick.needsNote, false)
  assert.match(beforePick.text, /8,000\.00/)

  // 勾选 8000 补缺流水：entryTotal 仍为 8000，diff 归零
  const txIn8k = { id: 'tx-b', direction: 'IN', amount_cents: 800000, owner_book_id: 1, ownership: 'MANUAL' }
  const afterPick = evaluateVerdict({ ...baseCtx, pickedBank: [txIn8k], pickedEntries: [entryIn10k] })
  assert.equal(afterPick.ok, true)
  assert.equal(afterPick.entryTotal, 800000)
  assert.equal(afterPick.diff, 0)

  // 场景 2：支出方向凭证贷方 10000 元，已配银行支出 2000 元，剩余缺口 -8000 元
  const entryOut10k = { id: 202, book_id: 1, direction: 'CREDIT', amount_cents: 1000000, reference_ok: true, period: '2026-08' }
  const partialOut = {
    id: 22,
    direction: 'OUT',
    diff_cents: -800000,
    books: [{ book_id: 1, amount_cents: 1000000 }],
    entries: [202],
    bank_snapshot: [{ id: 'tx-c', direction: 'OUT', amount_cents: 200000 }],
    entry_snapshot: [{ id: 202, book_id: 1, direction: 'CREDIT', amount_cents: 1000000 }],
  }
  assert.equal(partialGroupGapSigned(partialOut), -800000)
  const outBefore = evaluateVerdict({
    ...baseCtx,
    entryGroupOf: id => (id === 202 ? partialOut : null),
    pickedBank: [],
    pickedEntries: [entryOut10k],
  })
  assert.equal(outBefore.entryTotal, -800000)
  assert.equal(outBefore.diff, -800000)

  // 场景 3：多付容缺组（支出 10000 vs 贷方 6000，多付 +4000），需要补收入退款 +4000
  const overpaid = {
    id: 23,
    direction: 'OUT',
    diff_cents: 400000,
    books: [{ book_id: 1, amount_cents: 600000 }],
    entries: [203],
    bank_snapshot: [{ id: 'tx-d', direction: 'OUT', amount_cents: 1000000 }],
    entry_snapshot: [{ id: 203, book_id: 1, direction: 'CREDIT', amount_cents: 600000 }],
  }
  assert.equal(partialGroupGapSigned(overpaid), 400000)

  // 场景 4：无写权限或 stale 容缺组在前端即被拦截
  const staleGroup = { ...partialIn, stale: true }
  const staleRes = evaluateVerdict({
    ...baseCtx,
    entryGroupOf: id => (id === 201 ? staleGroup : null),
    pickedBank: [txIn8k],
    pickedEntries: [entryIn10k],
  })
  assert.equal(staleRes.ok, false)
  assert.match(staleRes.text, /来源已变化/)

  const noPermRes = evaluateVerdict({
    ...baseCtx,
    canWriteBooks: [],
    pickedBank: [txIn8k],
    pickedEntries: [entryIn10k],
  })
  assert.equal(noPermRes.ok, false)
  assert.match(noPermRes.text, /写权限/)

  // 场景 5：普通支出容缺配对差额符号与后端一致（银行少于账面为负）
  const txOut2k = { id: 'tx-out-2k', direction: 'OUT', amount_cents: 200000, owner_book_id: 1, ownership: 'MANUAL' }
  const normalOutPartial = evaluateVerdict({
    ...baseCtx,
    entryGroupOf: () => null,
    pickedBank: [txOut2k],
    pickedEntries: [entryOut10k],
    diffNote: '',
  })
  assert.equal(normalOutPartial.ok, false)
  assert.equal(normalOutPartial.diff, -800000)
  assert.equal(normalOutPartial.needsNote, true)
})

test('多凭证容缺组：勾选其中一张自动连选组内其余凭证，取消时一并取消', () => {
  const { toggleEntrySelection, evaluateVerdict } = model
  const bookMap = new Map([
    [1, { id: 1, name: '甲账套' }],
    [2, { id: 2, name: '乙账套' }],
  ])
  const e1 = { id: 301, book_id: 1, direction: 'DEBIT', amount_cents: 15000, reference_ok: true, period: '2026-08' }
  const e2 = { id: 302, book_id: 1, direction: 'DEBIT', amount_cents: 35000, reference_ok: true, period: '2026-08' }
  const e3 = { id: 303, book_id: 2, direction: 'DEBIT', amount_cents: 150000, reference_ok: true, period: '2026-07' }
  const normal = { id: 399, book_id: 1, direction: 'DEBIT', amount_cents: 50000, reference_ok: true, period: '2026-08' }

  const entryMap = new Map([e1, e2, e3, normal].map(e => [e.id, e]))
  // 总额 2000 元，已配银行 1000 元，容缺 1000 元
  const multiPartial = {
    id: 31,
    direction: 'IN',
    diff_cents: -100000,
    books: [
      { book_id: 2, amount_cents: 150000 },
      { book_id: 1, amount_cents: 50000 },
    ],
    entries: [301, 302, 303],
    bank_snapshot: [{ id: 'tx-1k', direction: 'IN', amount_cents: 100000 }],
    entry_snapshot: [
      { id: 301, book_id: 1, direction: 'DEBIT', amount_cents: 15000 },
      { id: 302, book_id: 1, direction: 'DEBIT', amount_cents: 35000 },
      { id: 303, book_id: 2, direction: 'DEBIT', amount_cents: 150000 },
    ],
  }
  const entryGroupOf = id => ([301, 302, 303].includes(id) ? multiPartial : null)

  // 只点击金额为 150 元的 e1 -> 自动勾选同组全部 3 张凭证（含跨账套跨月的 e3）
  const afterCheck = toggleEntrySelection(new Set(), 301, { entryGroupOf, entryMap })
  assert.deepEqual([...afterCheck].sort((a, b) => a - b), [301, 302, 303])

  // 核对栏显示的待补金额应为容缺组缺口 1000 元，而非 150 元或 2000 元
  const v = evaluateVerdict({
    pickedBank: [],
    pickedEntries: [...afterCheck].map(id => entryMap.get(id)),
    txGroupOf: () => null,
    entryGroupOf,
    canWriteBooks: [1, 2],
    bookMap,
    ownerOf: t => t.owner_book_id,
    ownerConflictOf: () => false,
  })
  assert.equal(v.topup.id, 31)
  assert.equal(v.entryTotal, 100000)
  assert.equal(v.diff, -100000)

  // 点击组内任意一张（如 e2）取消勾选 -> 同组 3 张一并取消
  const afterUncheck = toggleEntrySelection(afterCheck, 302, { entryGroupOf, entryMap })
  assert.deepEqual([...afterUncheck], [])

  // 若先前已选普通分录，再误点容缺分录后取消 -> 普通分录完好保留
  const withNormal = toggleEntrySelection(new Set([399]), 301, { entryGroupOf, entryMap })
  assert.deepEqual([...withNormal].sort((a, b) => a - b), [301, 302, 303, 399])
  const restoreNormal = toggleEntrySelection(withNormal, 301, { entryGroupOf, entryMap })
  assert.deepEqual([...restoreNormal], [399])
})

test('同额候选与账面排序：排除已核平分录，容缺组按剩余缺口匹配并支持按缺口金额搜索', () => {
  const { exactCandidates, exactCandidateTargetCount, filterPendingLedgerEntries, filterPendingBankRows } = model
  const eSettled = { id: 401, book_id: 1, book_name: '甲', direction: 'DEBIT', amount_cents: 800000, amount: '8000.00', period: '2026-08', voucher_date: '2026-08-01', voucher_no: '记-1', summary: '已核平' }
  const ePartial1 = { id: 402, book_id: 1, book_name: '甲', direction: 'DEBIT', amount_cents: 300000, amount: '3000.00', period: '2026-08', voucher_date: '2026-08-02', voucher_no: '记-2', summary: '容缺A' }
  const ePartial2 = { id: 403, book_id: 1, book_name: '甲', direction: 'DEBIT', amount_cents: 700000, amount: '7000.00', period: '2026-08', voucher_date: '2026-08-03', voucher_no: '记-3', summary: '容缺B' }
  const eOther = { id: 404, book_id: 1, book_name: '甲', direction: 'DEBIT', amount_cents: 500000, amount: '5000.00', period: '2026-08', voucher_date: '2026-08-04', voucher_no: '记-4', summary: '待核对' }

  const settledGroup = { id: 40, direction: 'IN', diff_cents: 0, entries: [401] }
  const partialGroup = {
    id: 41,
    direction: 'IN',
    diff_cents: -800000,
    entries: [402, 403],
    bank_snapshot: [{ id: 'tx-old', direction: 'IN', amount_cents: 200000 }],
    entry_snapshot: [
      { id: 402, book_id: 1, direction: 'DEBIT', amount_cents: 300000 },
      { id: 403, book_id: 1, direction: 'DEBIT', amount_cents: 700000 },
    ],
  }
  const entryGroupOf = id => {
    if (id === 401) return settledGroup
    if (id === 402 || id === 403) return partialGroup
    return null
  }
  const entries = [eSettled, ePartial1, ePartial2, eOther]
  const tx8k = { id: 'tx-8k', tx_date: '2026-09-01', direction: 'IN', amount_cents: 800000, amount: '8000.00' }
  const tx3k = { id: 'tx-3k', tx_date: '2026-09-02', direction: 'IN', amount_cents: 300000, amount: '3000.00' }

  // 已核平分录 eSettled(8000) 不应再算候选；容缺组(总10000、缺8000) 应命中 tx8k 且只计 1 个候选目标
  const matched8k = exactCandidates(tx8k, entries, () => true, entryGroupOf)
  assert.deepEqual(matched8k.map(e => e.id), [402, 403])
  assert.equal(exactCandidateTargetCount(tx8k, entries, () => true, entryGroupOf), 1)

  // tx3k(3000) 不应误匹配 ePartial1（虽然单张面额 3000，但该容缺组缺口是 8000）
  assert.deepEqual(exactCandidates(tx3k, entries, () => true, entryGroupOf), [])

  // 选中 8000 银行流水时，账面列表应把缺口为 8000 的容缺组排到顶部（优于 5000 普通分录）
  const sorted = filterPendingLedgerEntries(entries, {
    inLedgerScope: () => true,
    entryGroupOf,
    pickedBank: [tx8k],
  })
  assert.deepEqual(sorted.map(e => e.id), [402, 403, 404])

  // 在账面搜索框搜缺口金额 8000，应能搜到该容缺组的两笔分录
  const searched = filterPendingLedgerEntries(entries, {
    inLedgerScope: () => true,
    entryGroupOf,
    ledgerQuery: '8000',
  })
  assert.deepEqual(searched.map(e => e.id), [402, 403])

  // 银行侧 match 通道：按目标缺口 +8000 精准筛出 tx8k
  const bankMatched = filterPendingBankRows([tx8k, tx3k], {
    lane: 'match',
    matchTargetSigned: 800000,
  })
  assert.deepEqual(bankMatched.map(t => t.id), ['tx-8k'])
})

test('无银行流水的账面侧容缺核对：建组校验、关联对照分类与后续补流水', () => {
  const {
    evaluateVerdict,
    partialGroupGapSigned,
    enrichReconciliationGroups,
    filterReconciliationGroups,
  } = model
  const bookMap = new Map([
    [1, { id: 1, name: '甲账套' }],
    [2, { id: 2, name: '乙账套' }],
  ])
  const e1 = { id: 601, book_id: 1, direction: 'DEBIT', amount_cents: 300000, reference_ok: true, period: '2026-08', voucher_no: '记-1', summary: '预记A' }
  const e2 = { id: 602, book_id: 2, direction: 'DEBIT', amount_cents: 500000, reference_ok: true, period: '2026-08', voucher_no: '记-2', summary: '预记B' }
  const baseCtx = {
    txGroupOf: () => null,
    entryGroupOf: () => null,
    canWriteBooks: [1, 2],
    bookMap,
    ownerOf: t => t.owner_book_id,
    ownerConflictOf: () => false,
  }

  // 1. 不选银行流水、选两张借方分录：未写原因时拦截并弹出原因输入框
  const noNote = evaluateVerdict({ ...baseCtx, pickedBank: [], pickedEntries: [e1, e2], diffNote: '' })
  assert.equal(noNote.ok, false)
  assert.equal(noNote.ledgerPartial, true)
  assert.equal(noNote.needsNote, true)
  assert.equal(noNote.diff, -800000)
  assert.match(noNote.text, /容缺原因/)

  // 2. 写明原因后放行，显示待补收入 8,000.00
  const withNote = evaluateVerdict({ ...baseCtx, pickedBank: [], pickedEntries: [e1, e2], diffNote: '流水下月才到，先归组' })
  assert.equal(withNote.ok, true)
  assert.equal(withNote.ledgerPartial, true)
  assert.equal(withNote.diff, -800000)
  assert.match(withNote.text, /待补收入 8,000\.00/)

  // 3. 关联对照里 0 流水容缺组必须归类为 partial（不能误判成 offset 账面互抵）
  const ledgerOnlyPartial = {
    id: 61,
    active: true,
    stale: false,
    direction: 'IN',
    amount_cents: 0,
    entry_amount_cents: 800000,
    diff_cents: -800000,
    note: '流水下月才到，先归组',
    books: [
      { book_id: 2, amount_cents: 500000 },
      { book_id: 1, amount_cents: 300000 },
    ],
    bank: [],
    entries: [601, 602],
    bank_snapshot: [],
    entry_snapshot: [
      { id: 601, book_id: 1, direction: 'DEBIT', amount_cents: 300000, period: '2026-08', voucher_no: '记-1' },
      { id: 602, book_id: 2, direction: 'DEBIT', amount_cents: 500000, period: '2026-08', voucher_no: '记-2' },
    ],
  }
  assert.equal(partialGroupGapSigned(ledgerOnlyPartial), 800000)

  const enriched = enrichReconciliationGroups([ledgerOnlyPartial], { bookMap, active: true })
  assert.equal(enriched[0].kind, 'partial')
  assert.equal(filterReconciliationGroups(enriched, { status: 'partial' }).length, 1)
  assert.equal(filterReconciliationGroups(enriched, { status: 'offset' }).length, 0)

  // 4. 对该 0 流水容缺组补流水：反向流水被拦，正向等额流水补平归零
  const txOut = { id: 'tx-out', direction: 'OUT', amount_cents: 800000, owner_book_id: 1, ownership: 'MANUAL' }
  const txIn = { id: 'tx-in', direction: 'IN', amount_cents: 800000, owner_book_id: 1, ownership: 'MANUAL' }
  const topupCtx = {
    ...baseCtx,
    entryGroupOf: id => ([601, 602].includes(id) ? ledgerOnlyPartial : null),
  }
  const badTopup = evaluateVerdict({ ...topupCtx, pickedBank: [txOut], pickedEntries: [e1, e2] })
  assert.equal(badTopup.ok, false)
  assert.match(badTopup.text, /方向相反/)

  const okTopup = evaluateVerdict({ ...topupCtx, pickedBank: [txIn], pickedEntries: [e1, e2] })
  assert.equal(okTopup.ok, true)
  assert.equal(okTopup.topup.id, 61)
  assert.equal(okTopup.diff, 0)
})

test('多容缺组合并：支持合并为更大容缺组、并入新凭证、同步补流水核平及反向转账面互抵', () => {
  const { evaluateVerdict, evaluateMergeGroups } = model
  const bookMap = new Map([
    [1, { id: 1, name: '甲账套' }],
    [2, { id: 2, name: '乙账套' }],
  ])
  const e1 = { id: 701, book_id: 1, direction: 'DEBIT', amount_cents: 500000, reference_ok: true, period: '2026-08' }
  const e2 = { id: 702, book_id: 2, direction: 'DEBIT', amount_cents: 400000, reference_ok: true, period: '2026-08' }
  const eNew = { id: 703, book_id: 1, direction: 'DEBIT', amount_cents: 100000, reference_ok: true, period: '2026-08' }
  const eCr = { id: 704, book_id: 2, direction: 'CREDIT', amount_cents: 400000, reference_ok: true, period: '2026-08' }

  // G1: 已配银行 IN 2000，账面借方 5000，差额 -3000
  const g1 = {
    id: 71,
    direction: 'IN',
    diff_cents: -300000,
    note: '原因1',
    books: [{ book_id: 1, amount_cents: 500000 }],
    entries: [701],
    bank: ['tx-old-1'],
    bank_snapshot: [{ id: 'tx-old-1', direction: 'IN', amount_cents: 200000 }],
    entry_snapshot: [{ id: 701, book_id: 1, direction: 'DEBIT', amount_cents: 500000 }],
  }
  // G2: 无流水账面容缺，账面借方 4000，差额 -4000
  const g2 = {
    id: 72,
    direction: 'IN',
    diff_cents: -400000,
    note: '原因2',
    books: [{ book_id: 2, amount_cents: 400000 }],
    entries: [702],
    bank: [],
    bank_snapshot: [],
    entry_snapshot: [{ id: 702, book_id: 2, direction: 'DEBIT', amount_cents: 400000 }],
  }
  // G3: 无流水账面容缺，账面贷方 4000，差额 -4000
  const g3 = {
    id: 73,
    direction: 'OUT',
    diff_cents: -400000,
    note: '原因3',
    books: [{ book_id: 2, amount_cents: 400000 }],
    entries: [704],
    bank: [],
    bank_snapshot: [],
    entry_snapshot: [{ id: 704, book_id: 2, direction: 'CREDIT', amount_cents: 400000 }],
  }

  const entryGroupOf = id => {
    if (id === 701) return g1
    if (id === 702) return g2
    if (id === 704) return g3
    return null
  }
  const baseCtx = {
    txGroupOf: () => null,
    entryGroupOf,
    canWriteBooks: [1, 2],
    bookMap,
    ownerOf: t => t.owner_book_id,
    ownerConflictOf: () => false,
  }

  // 1. 仅勾选 G1 + G2：合并为更大容缺组（银行 2000 / 账面 9000 / 差额 -7000），自动沿用原组原因即可确认
  const mergedPartial = evaluateVerdict({
    ...baseCtx,
    pickedBank: [],
    pickedEntries: [e1, e2],
    diffNote: '',
  })
  assert.equal(mergedPartial.ok, true)
  assert.deepEqual(mergedPartial.mergeGroupIds, [71, 72])
  assert.equal(mergedPartial.bankTotal, 200000)
  assert.equal(mergedPartial.entryTotal, 900000)
  assert.equal(mergedPartial.diff, -700000)
  assert.equal(mergedPartial.inheritedNote, '原因1；原因2')

  // 2. G1 + G2 + 新凭证 eNew(1000) + 新流水 IN 8000 -> 一步合并并核平（差额 0）
  const txIn8k = { id: 'tx-in-8k', direction: 'IN', amount_cents: 800000, owner_book_id: 1, ownership: 'MANUAL' }
  const mergedSettled = evaluateVerdict({
    ...baseCtx,
    pickedBank: [txIn8k],
    pickedEntries: [e1, e2, eNew],
  })
  assert.equal(mergedSettled.ok, true)
  assert.deepEqual(mergedSettled.mergeGroupIds, [71, 72])
  assert.equal(mergedSettled.diff, 0)
  assert.equal(mergedSettled.totalBankCount, 2)
  assert.equal(mergedSettled.totalEntryCount, 3)

  // 3. 单容缺组 G2 + 新未入组分录 eNew -> 并入扩展为更大账面容缺组（-5000）
  const expanded = evaluateVerdict({
    ...baseCtx,
    pickedBank: [],
    pickedEntries: [e2, eNew],
  })
  assert.equal(expanded.ok, true)
  assert.deepEqual(expanded.mergeGroupIds, [72])
  assert.equal(expanded.diff, -500000)
  assert.equal(expanded.ledgerPartial, true)

  // 4. 反向无流水容缺组 G2(借4000) + G3(贷4000) 合并 -> 自动抵平转为账面互抵 offset
  const toOffset = evaluateMergeGroups({
    groups: [g2, g3],
    canWriteBooks: [1, 2],
    bookMap,
  })
  assert.equal(toOffset.ok, true)
  assert.equal(toOffset.offset, true)
  assert.equal(toOffset.diff, 0)

  // 5. 含 stale 容缺组或无写权限 -> 被拦
  const staleRes = evaluateMergeGroups({
    groups: [{ ...g1, stale: true }, g2],
    canWriteBooks: [1, 2],
    bookMap,
  })
  assert.equal(staleRes.ok, false)
  assert.match(staleRes.text, /来源已变化/)

  const noPermRes = evaluateMergeGroups({
    groups: [g1, g2],
    canWriteBooks: [1],
    bookMap,
  })
  assert.equal(noPermRes.ok, false)
  assert.match(noPermRes.text, /写权限/)
})

test('核对组说明管理：权限校验与关联对照/凭证抽屉/流水抽屉均接入添加修改删除能力', async () => {
  const { readFileSync } = await import('node:fs')
  const { resolve } = await import('node:path')
  const { canWriteReconciliationGroup } = model

  // 1. 跨账套核对组需全部账套可写，单账套与银行收支互抵按落点 book_id 判断
  assert.equal(canWriteReconciliationGroup({ bookIds: new Set([1, 2]) }, [1, 2]), true)
  assert.equal(canWriteReconciliationGroup({ bookIds: new Set([1, 2]) }, [1]), false)
  assert.equal(canWriteReconciliationGroup({ book_id: 3, bookIds: new Set() }, [3]), true)
  assert.equal(canWriteReconciliationGroup({ book_id: 3, bookIds: new Set() }, [1, 2]), false)
  assert.equal(canWriteReconciliationGroup({ book_id: 1 }, []), false)

  // 2. 页面与抽屉组件均已接入说明的添加、修改、删除交互与 PATCH 接口
  const readSrc = rel => readFileSync(resolve(process.cwd(), 'src/sharedcard', rel), 'utf8')
  const viewSrc = readSrc('SharedCardView.vue')
  const linksSrc = readSrc('components/LinksCompareTab.vue')
  const voucherDrawerSrc = readSrc('components/VoucherPreviewDrawer.vue')
  const txDrawerSrc = readSrc('components/TxDetailDrawer.vue')

  assert.match(viewSrc, /api\.patch\(`\/cards\/\$\{card\.value\.id\}\/reconciliations\/\$\{groupId\}`/)
  assert.match(viewSrc, /@update-group-note="onUpdateGroupNote"/)
  for (const [name, src] of [
    ['LinksCompareTab', linksSrc],
    ['VoucherPreviewDrawer', voucherDrawerSrc],
    ['TxDetailDrawer', txDrawerSrc],
  ]) {
    assert.match(src, /update-group-note/, `${name} 应派发 update-group-note 事件`)
    assert.match(src, /添加说明/, `${name} 应提供添加说明入口`)
    assert.match(src, /保存说明/, `${name} 应提供保存说明操作`)
    assert.match(src, /删除/, `${name} 应提供删除说明操作`)
  }
})

test('账面资金线指标解析：部分成员账套缺失期间时仍按已覆盖账套照常汇总显示', () => {
  const { resolveLedgerPeriodValues } = model

  // 1. 后端已直接给出汇总值时原样使用
  assert.deepEqual(
    resolveLedgerPeriodValues({
      month: '2025-01',
      opening: '130.00',
      debit: '10.00',
      credit: '5.00',
      closing: '135.00',
      books: [],
    }, 'ALL'),
    { opening: 13000, debit: 1000, credit: 500, closing: 13500 },
  )

  // 2. 顶层汇总为空但 books 中存在已覆盖账套锚点时，自动按已覆盖账套汇总
  assert.deepEqual(
    resolveLedgerPeriodValues({
      month: '2025-01',
      complete: false,
      opening: null,
      debit: null,
      credit: null,
      closing: null,
      books: [
        { book_id: 1, opening_cents: 10000, debit_cents: 500, credit_cents: 200, closing_cents: 10300 },
        { book_id: 2, opening_cents: 3000, debit_cents: 500, credit_cents: 300, closing_cents: 3200 },
      ],
    }, 'ALL'),
    { opening: 13000, debit: 1000, credit: 500, closing: 13500 },
  )

  // 3. 单账套视图按对应账套取值
  assert.deepEqual(
    resolveLedgerPeriodValues({
      month: '2025-01',
      books: [
        { book_id: 1, opening_cents: 10000, debit_cents: 500, credit_cents: 200, closing_cents: 10300 },
        { book_id: 2, opening_cents: 3000, debit_cents: 500, credit_cents: 300, closing_cents: 3200 },
      ],
    }, '2'),
    { opening: 3000, debit: 500, credit: 300, closing: 3200 },
  )
})
