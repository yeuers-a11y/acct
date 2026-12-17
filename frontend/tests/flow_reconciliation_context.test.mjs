/**
 * 银行流水对账的人工判断上下文。
 *
 * 人工确认、排除候选凭证和改挂科目都会直接改变入账判断。等待确认或请求
 * 返回期间若账套、对账单已经切换，旧操作只能完成原上下文，不能刷新或
 * 改写当前页面。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/views/bank/FlowReconciliation.vue', import.meta.url), 'utf8')

function grabFn(name, source) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(source)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const open = source.indexOf('{', source.indexOf('(', match.index))
  assert.notEqual(open, -1, `${name} 没有函数体`)
  let depth = 0
  let quote = null
  for (let index = open; index < source.length; index++) {
    const char = source[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') {
      quote = char
      continue
    }
    if (char === '{') depth++
    if (char === '}' && --depth === 0) return source.slice(match.index, index + 1)
  }
  throw new Error(`${name} 的函数体没配平`)
}

const HELPERS = [
  'currentBankContext',
  'sameBankContext',
].map((name) => grabFn(name, SRC)).join('\n')

function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

async function waitUntil(predicate, message) {
  for (let attempt = 0; attempt < 20; attempt++) {
    if (predicate()) return
    await new Promise((resolve) => setImmediate(resolve))
  }
  assert.fail(message)
}

function makeActionHarness() {
  const requests = {
    modal: deferred(),
    confirmReview: deferred(),
    dismissReview: deferred(),
    ignore: deferred(),
    reclassify: deferred(),
    reparse: deferred(),
    deleteStatement: deferred(),
  }
  const calls = {
    modals: [], confirmReviews: [], dismissReviews: [],
    ignores: [], reclassifies: [], reparses: [], deletes: [],
    loadsRows: 0, loadsAll: 0, resets: 0,
    successes: [], warnings: [], errors: [],
  }
  const row = { id: 51, review_candidate: { voucher_id: 301 } }
  const state = {
    store: { bookId: 7 },
    activeStatementId: { value: 101 },
    rowDecisionBusy: { value: new Set() },
    directionBusy: { value: new Set() },
    savingPlan: { value: false },
    planDialog: { row: null, items: [], open: true },
    planTotalOk: { value: true },
    statementBusy: { value: false },
    statementStructureBusy: { value: false },
    reclassifying: { value: false },
    reclassifyDialog: { row, open: true },
    reparsing: { value: false },
    deletingStatementId: { value: null },
    current: { value: { id: 101 } },
    statements: { value: [{ id: 101 }] },
    manualMapping: { date: 0 },
  }
  const api = {
    confirmRowReview(...args) {
      calls.confirmReviews.push(args)
      return requests.confirmReview.promise
    },
    dismissRowReview(...args) {
      calls.dismissReviews.push(args)
      return requests.dismissReview.promise
    },
    patchRow(...args) {
      calls.ignores.push(args)
      return requests.ignore.promise
    },
    reclassifyRow(...args) {
      calls.reclassifies.push(args)
      return requests.reclassify.promise
    },
    reparse(...args) {
      calls.reparses.push(args)
      return requests.reparse.promise
    },
    deleteStatement(...args) {
      calls.deletes.push(args)
      return requests.deleteStatement.promise
    },
  }
  const functions = new Function('deps', `
    const {
      store, activeStatementId, rowDecisionBusy, directionBusy,
      savingPlan, planDialog, planTotalOk,
      statementBusy, statementStructureBusy, reclassifying,
      reclassifyDialog, reparsing, deletingStatementId,
      current, statements, api, ElMessage, ElMessageBox,
      manualMapping, toColumnMapping,
      isCrossPeriod, reclassifyCrossPeriodConfirm,
      reviewDismissConfirm, reviewVoucherLabel,
      loadRows, loadAll, resetManualMapping,
    } = deps
    let alive = true
    ${HELPERS}
    ${grabFn('rowWriteBusy', SRC)}
    ${[
      'doReclassify', 'doConfirmReview', 'doDismissReview', 'doIgnore', 'doReparse',
      'doDelete', 'applyManualMapping', 'savePlan',
    ].map((name) => grabFn(name, SRC)).join('\n')}
    return {
      doReclassify, doConfirmReview, doDismissReview, doIgnore, doReparse,
      doDelete, applyManualMapping, savePlan,
      unmount() { alive = false },
    }
  `)({
    ...state,
    api,
    ElMessage: {
      success(message) { calls.successes.push(message) },
      warning(message) { calls.warnings.push(message) },
      error(message) { calls.errors.push(message) },
    },
    ElMessageBox: {
      confirm(...args) {
        calls.modals.push(args)
        return requests.modal.promise
      },
    },
    isCrossPeriod: () => true,
    reclassifyCrossPeriodConfirm: () => '跨期改科目确认',
    reviewDismissConfirm: () => '排除候选凭证确认',
    reviewVoucherLabel: () => '凭证',
    toColumnMapping: (mapping) => ({ ...mapping }),
    async loadRows() { calls.loadsRows++ },
    async loadAll() { calls.loadsAll++ },
    resetManualMapping() { calls.resets++ },
  })
  return { ...functions, ...state, row, calls, requests }
}

function makeRowsHarness() {
  const request = deferred()
  const calls = { listRows: [] }
  const rowsLoad = { run: (task) => task(), isStale: () => false }
  const store = { bookId: 7 }
  const activeStatementId = { value: 101 }
  const rows = { value: { marker: 'current' } }
  const lifecycle = new Function('deps', `
    const {
      store, activeStatementId, rows, rowsLoad,
      api, ElMessage, loadPlan,
    } = deps
    let alive = true
    ${grabFn('loadRows', SRC)}
    return {
      loadRows,
      unmount() { alive = false },
    }
  `)({
    store,
    activeStatementId,
    rows,
    rowsLoad,
    api: {
      listRows(...args) {
        calls.listRows.push(args)
        return request.promise
      },
    },
    ElMessage: { error() {} },
    loadPlan: async () => {},
  })
  return {
    store, activeStatementId, rows, ...lifecycle, calls,
    resolveRows: (value) => request.resolve(value),
  }
}

function makePlanHarness() {
  const request = deferred()
  const calls = { planVouchers: [] }
  const planLoad = { run: (task) => task(), isStale: () => false }
  const store = { bookId: 7, canWrite: true }
  const activeStatementId = { value: 101 }
  const plan = { value: { marker: 'current' } }
  const lifecycle = new Function('deps', `
    const {
      store, activeStatementId, plan, planLoad, api, ElMessage,
    } = deps
    let alive = true
    ${grabFn('loadPlan', SRC)}
    return {
      loadPlan,
      unmount() { alive = false },
    }
  `)({
    store,
    activeStatementId,
    plan,
    planLoad,
    api: {
      planVouchers(...args) {
        calls.planVouchers.push(args)
        return request.promise
      },
    },
    ElMessage: { error() {} },
  })
  return {
    store, activeStatementId, plan, ...lifecycle, calls,
    resolvePlan: (value) => request.resolve(value),
  }
}

let pass = 0
let fail = 0
async function test(name, fn) {
  try {
    await fn()
    console.log(`  OK   ${name}`)
    pass++
  } catch (error) {
    console.log(`  FAIL ${name}\n       ${String(error.message).split('\n')[0]}`)
    fail++
  }
}

console.log('== 人工复核 ==')

await test('确认复核请求晚回时不刷新已经切到的另一份对账单', async () => {
  const harness = makeActionHarness()
  const confirming = harness.doConfirmReview(harness.row)
  await waitUntil(
    () => harness.calls.confirmReviews.length === 1,
    '没有发出确认复核',
  )
  await harness.doConfirmReview(harness.row)
  await harness.doIgnore(harness.row)
  await harness.doDismissReview(harness.row)
  assert.equal(harness.calls.confirmReviews.length, 1)
  assert.equal(harness.calls.ignores.length, 0)
  assert.equal(harness.calls.dismissReviews.length, 0)

  harness.activeStatementId.value = 102
  harness.requests.confirmReview.resolve({})
  await confirming

  assert.deepEqual(harness.calls.confirmReviews[0], [7, 51, 301])
  assert.equal(harness.calls.loadsRows, 0)
  assert.match(harness.calls.successes.join('\n'), /原对账单/)
  assert.equal(harness.rowDecisionBusy.value.has(harness.row.id), false)
})

await test('忽略请求在途时，同行的复核判断与再次忽略都不再发出', async () => {
  const harness = makeActionHarness()
  const ignoring = harness.doIgnore(harness.row)
  await waitUntil(() => harness.calls.ignores.length === 1, '没有发出忽略')

  await harness.doIgnore(harness.row)
  await harness.doConfirmReview(harness.row)
  await harness.doDismissReview(harness.row)

  assert.equal(harness.calls.ignores.length, 1)
  assert.equal(harness.calls.confirmReviews.length, 0)
  assert.equal(harness.calls.dismissReviews.length, 0)
  assert.equal(harness.calls.modals.length, 0)

  harness.requests.ignore.resolve({})
  await ignoring
  assert.equal(harness.rowDecisionBusy.value.size, 0)
})

await test('不同流水可并行判断，先完成的一行不会释放另一行的锁', async () => {
  const harness = makeActionHarness()
  const otherRow = { id: 52, review_candidate: { voucher_id: 302 } }
  const confirming = harness.doConfirmReview(harness.row)
  const ignoring = harness.doIgnore(otherRow)
  await waitUntil(() => harness.calls.confirmReviews.length === 1, '没有发出确认复核')
  await waitUntil(() => harness.calls.ignores.length === 1, '没有发出忽略')

  assert.deepEqual([...harness.rowDecisionBusy.value].sort(), [51, 52])
  harness.requests.ignore.resolve({})
  await ignoring
  assert.deepEqual([...harness.rowDecisionBusy.value], [51])

  harness.requests.confirmReview.resolve({})
  await confirming
  assert.equal(harness.rowDecisionBusy.value.size, 0)
})

await test('生成凭证在途时，人工复核、忽略与改挂都不再发出', async () => {
  const harness = makeActionHarness()
  harness.statementStructureBusy.value = true

  await harness.doConfirmReview(harness.row)
  await harness.doDismissReview(harness.row)
  await harness.doIgnore(harness.row)
  await harness.doReclassify({ entry_id: 801 })

  assert.equal(harness.calls.confirmReviews.length, 0)
  assert.equal(harness.calls.dismissReviews.length, 0)
  assert.equal(harness.calls.ignores.length, 0)
  assert.equal(harness.calls.reclassifies.length, 0)
  assert.equal(harness.calls.modals.length, 0)
  assert.equal(harness.rowDecisionBusy.value.size, 0)
  assert.equal(harness.reclassifying.value, false)
})

await test('同一行指定方向在途时，忽略、复核与改挂都被挡住', async () => {
  const harness = makeActionHarness()
  harness.directionBusy.value = new Set([harness.row.id])

  await harness.doConfirmReview(harness.row)
  await harness.doDismissReview(harness.row)
  await harness.doIgnore(harness.row)
  await harness.doReclassify({ entry_id: 801 })

  assert.equal(harness.calls.confirmReviews.length, 0)
  assert.equal(harness.calls.dismissReviews.length, 0)
  assert.equal(harness.calls.ignores.length, 0)
  assert.equal(harness.calls.reclassifies.length, 0)
  assert.equal(harness.calls.modals.length, 0)
  assert.equal(harness.rowDecisionBusy.value.size, 0)
  assert.equal(harness.reclassifying.value, false)
})

await test('忽略失败后释放该行，并可在原上下文重试', async () => {
  const harness = makeActionHarness()
  harness.requests.ignore.reject(new Error('失败'))
  await harness.doIgnore(harness.row)
  assert.equal(harness.rowDecisionBusy.value.size, 0)
  assert.equal(harness.calls.errors.length, 1)

  harness.requests.ignore = deferred()
  const retrying = harness.doIgnore(harness.row)
  await waitUntil(() => harness.calls.ignores.length === 2, '失败后不能重试忽略')
  harness.requests.ignore.resolve({})
  await retrying
  assert.equal(harness.rowDecisionBusy.value.size, 0)
})

await test('排除复核的确认框期间切对账单，不提交原判断', async () => {
  const harness = makeActionHarness()
  const dismissing = harness.doDismissReview(harness.row)
  await waitUntil(() => harness.calls.modals.length === 1, '没有打开排除确认')

  harness.activeStatementId.value = 102
  harness.requests.modal.resolve()
  await dismissing

  assert.equal(harness.calls.dismissReviews.length, 0)
  assert.match(harness.calls.warnings.join('\n'), /未排除原复核/)
  assert.equal(harness.rowDecisionBusy.value.has(harness.row.id), false)
})

console.log('\n== 改挂科目 ==')

await test('跨期改科目的确认框期间切对账单，不改新流水', async () => {
  const harness = makeActionHarness()
  const changing = harness.doReclassify({ entry_id: 801 })
  await waitUntil(() => harness.calls.modals.length === 1, '没有打开跨期确认')

  harness.activeStatementId.value = 102
  harness.requests.modal.resolve()
  await changing

  assert.equal(harness.calls.reclassifies.length, 0)
  assert.match(harness.calls.warnings.join('\n'), /未改挂/)
  assert.equal(harness.reclassifying.value, false)
})

await test('改挂响应晚回时不关闭后来打开的新弹窗', async () => {
  const harness = makeActionHarness()
  const changing = harness.doReclassify({ entry_id: 801 })
  await waitUntil(() => harness.calls.modals.length === 1, '没有打开跨期确认')
  harness.requests.modal.resolve()
  await waitUntil(
    () => harness.calls.reclassifies.length === 1,
    '没有发出改挂请求',
  )

  harness.activeStatementId.value = 102
  harness.reclassifyDialog.row = { id: 52 }
  harness.reclassifyDialog.open = true
  harness.requests.reclassify.resolve({
    from_subject: { code: '1002' },
    to_subject: { code: '1122' },
  })
  await changing

  assert.deepEqual(harness.calls.reclassifies[0], [7, 51, 801])
  assert.equal(harness.reclassifyDialog.open, true)
  assert.equal(harness.reclassifyDialog.row.id, 52)
  assert.equal(harness.calls.loadsRows, 0)
  assert.equal(harness.calls.loadsAll, 0)
  assert.equal(harness.reclassifying.value, false)
})

await test('对方科目保存与改挂请求期间冻结弹窗关闭和重复入口', () => {
  const plan = (SRC.match(/<el-dialog(?=\s)[^>]*planDialog\.open[^>]*>/) || [''])[0]
  assert.match(plan, /:close-on-click-modal="!savingPlan"/)
  assert.match(plan, /:close-on-press-escape="!savingPlan"/)
  assert.match(plan, /:show-close="!savingPlan"/)
  assert.match(SRC, /<el-button :disabled="savingPlan" @click="planDialog\.open = false">取消<\/el-button>/)
  assert.match(SRC, /:disabled="!planTotalOk \|\| savingPlan"/)
  assert.match(SRC, /:disabled="savingPlan"[\s\S]{0,100}@click="removePlanItem\(index\)"/)
  assert.match(SRC, /<el-button link type="primary" :disabled="savingPlan"[\s\S]{0,100}@click="addPlanItem"/)

  const reclassify = (SRC.match(/<el-dialog(?=\s)[^>]*reclassifyDialog\.open[^>]*>/) || [''])[0]
  assert.match(reclassify, /:close-on-click-modal="!reclassifying"/)
  assert.match(reclassify, /:close-on-press-escape="!reclassifying"/)
  assert.match(reclassify, /:show-close="!reclassifying"/)
  assert.match(SRC, /:disabled="!item\.changeable \|\| !store\.canWrite \|\| reclassifying"/)
})

console.log('\n== 重新解析与流水加载 ==')

await test('行级写入未完成时，重新解析、删除与手动映射都不开始', async () => {
  const harness = makeActionHarness()
  harness.statementBusy.value = true

  await harness.doReparse({ id: 201, filename: '银行.xlsx' })
  await harness.doDelete({ id: 201, filename: '银行.xlsx' })
  await harness.applyManualMapping()

  assert.equal(harness.calls.reparses.length, 0)
  assert.equal(harness.calls.deletes.length, 0)
  assert.equal(harness.calls.modals.length, 0)
  assert.equal(harness.reparsing.value, false)
  assert.equal(harness.deletingStatementId.value, null)
})

await test('重新解析确认期间切账套，不发请求', async () => {
  const harness = makeActionHarness()
  const running = harness.doReparse({ id: 201, filename: '银行.xlsx' })
  await waitUntil(() => harness.calls.modals.length === 1, '没有打开重新解析确认')

  harness.store.bookId = 8
  harness.requests.modal.resolve()
  await running

  assert.equal(harness.calls.reparses.length, 0)
  assert.match(harness.calls.warnings.join('\n'), /未重新解析/)
  assert.equal(harness.reparsing.value, false)
})

await test('删除对账单确认期间切账套，不删除原目标', async () => {
  const harness = makeActionHarness()
  const running = harness.doDelete({ id: 201, filename: '银行.xlsx' })
  await waitUntil(() => harness.calls.modals.length === 1, '没有打开删除确认')

  harness.store.bookId = 8
  harness.requests.modal.resolve()
  await running

  assert.equal(harness.calls.deletes.length, 0)
  assert.match(harness.calls.warnings.join('\n'), /未删除原对账单/)
  assert.equal(harness.deletingStatementId.value, null)
})

await test('重新解析响应晚回时不刷新已经切到的账套', async () => {
  const harness = makeActionHarness()
  const running = harness.doReparse({ id: 201, filename: '银行.xlsx' })
  await waitUntil(() => harness.calls.modals.length === 1, '没有打开重新解析确认')
  harness.requests.modal.resolve()
  await waitUntil(
    () => harness.calls.reparses.length === 1,
    '没有发出重新解析',
  )

  harness.store.bookId = 8
  harness.requests.reparse.resolve({ id: 201 })
  await running

  assert.deepEqual(harness.calls.reparses[0], [7, 201, {}])
  assert.equal(harness.calls.loadsAll, 0)
  assert.match(harness.calls.successes.join('\n'), /原账套/)
  assert.equal(harness.reparsing.value, false)
})

await test('手动列映射晚回时不覆盖已经切到的新账套', async () => {
  const harness = makeActionHarness()
  const running = harness.applyManualMapping()
  await waitUntil(
    () => harness.calls.reparses.length === 1,
    '没有发出手动映射重新解析',
  )

  harness.store.bookId = 8
  harness.requests.reparse.resolve({ id: 101 })
  await running

  assert.equal(harness.calls.loadsAll, 0)
  assert.equal(harness.reparsing.value, false)
  assert.match(harness.calls.successes.join('\n'), /原账套/)
})

console.log('\n== 离页后的确认与写入 ==')

await test('重新解析确认期间离页，不发请求也不刷新旧页', async () => {
  const harness = makeActionHarness()
  const running = harness.doReparse({ id: 201, filename: '银行.xlsx' })
  await waitUntil(() => harness.calls.modals.length === 1, '没有打开重新解析确认')

  harness.unmount()
  harness.requests.modal.resolve()
  await new Promise((resolve) => setImmediate(resolve))
  harness.requests.reparse.resolve({ id: 201 })
  await running

  assert.equal(harness.calls.reparses.length, 0)
  assert.equal(harness.calls.loadsAll, 0)
  assert.equal(harness.calls.warnings.length, 0)
  assert.equal(harness.reparsing.value, false)
})

await test('重新解析请求在途离页，不拉旧列表也不提示', async () => {
  const harness = makeActionHarness()
  const running = harness.doReparse({ id: 201, filename: '银行.xlsx' })
  await waitUntil(() => harness.calls.modals.length === 1, '没有打开重新解析确认')
  harness.requests.modal.resolve()
  await waitUntil(() => harness.calls.reparses.length === 1, '没有发出重新解析')

  harness.unmount()
  harness.requests.reparse.resolve({ id: 201 })
  await running

  assert.equal(harness.calls.loadsAll, 0)
  assert.equal(harness.calls.resets, 0)
  assert.equal(harness.calls.successes.length, 0)
  assert.equal(harness.reparsing.value, false)
})

await test('删除确认期间离页，不删除也不回写旧页', async () => {
  const harness = makeActionHarness()
  const running = harness.doDelete({ id: 201, filename: '银行.xlsx' })
  await waitUntil(() => harness.calls.modals.length === 1, '没有打开删除确认')

  harness.unmount()
  harness.requests.modal.resolve()
  await new Promise((resolve) => setImmediate(resolve))
  harness.requests.deleteStatement.resolve({})
  await running

  assert.equal(harness.calls.deletes.length, 0)
  assert.equal(harness.calls.loadsAll, 0)
  assert.equal(harness.calls.warnings.length, 0)
  assert.equal(harness.deletingStatementId.value, null)
})

await test('删除请求在途离页，不刷新旧页也不提示', async () => {
  const harness = makeActionHarness()
  const running = harness.doDelete({ id: 201, filename: '银行.xlsx' })
  await waitUntil(() => harness.calls.modals.length === 1, '没有打开删除确认')
  harness.requests.modal.resolve()
  await waitUntil(() => harness.calls.deletes.length === 1, '没有发出删除对账单')

  harness.unmount()
  harness.current.value = { id: 201 }
  harness.requests.deleteStatement.resolve({})
  await running

  assert.equal(harness.current.value.id, 201)
  assert.equal(harness.calls.loadsAll, 0)
  assert.equal(harness.calls.successes.length, 0)
  assert.equal(harness.deletingStatementId.value, null)
})

await test('跨期改科目确认期间离页，不改挂也不刷新旧页', async () => {
  const harness = makeActionHarness()
  const running = harness.doReclassify({ entry_id: 801 })
  await waitUntil(() => harness.calls.modals.length === 1, '没有打开跨期改科目确认')

  harness.unmount()
  harness.requests.modal.resolve()
  await new Promise((resolve) => setImmediate(resolve))
  harness.requests.reclassify.resolve({
    from_subject: { code: '1002' },
    to_subject: { code: '1122' },
  })
  await running

  assert.equal(harness.calls.reclassifies.length, 0)
  assert.equal(harness.calls.loadsRows, 0)
  assert.equal(harness.calls.loadsAll, 0)
  assert.equal(harness.calls.warnings.length, 0)
  assert.equal(harness.reclassifying.value, false)
})

await test('改挂请求在途离页，不关闭旧页也不刷新', async () => {
  const harness = makeActionHarness()
  const running = harness.doReclassify({ entry_id: 801 })
  await waitUntil(() => harness.calls.modals.length === 1, '没有打开跨期改科目确认')
  harness.requests.modal.resolve()
  await waitUntil(() => harness.calls.reclassifies.length === 1, '没有发出改挂请求')

  harness.unmount()
  harness.requests.reclassify.resolve({
    from_subject: { code: '1002' },
    to_subject: { code: '1122' },
  })
  await running

  assert.equal(harness.reclassifyDialog.open, true)
  assert.equal(harness.calls.loadsRows, 0)
  assert.equal(harness.calls.loadsAll, 0)
  assert.equal(harness.calls.successes.length, 0)
  assert.equal(harness.reclassifying.value, false)
})

await test('排除复核确认期间离页，不提交也不提示', async () => {
  const harness = makeActionHarness()
  const running = harness.doDismissReview(harness.row)
  await waitUntil(() => harness.calls.modals.length === 1, '没有打开排除复核确认')

  harness.unmount()
  harness.requests.modal.resolve()
  await new Promise((resolve) => setImmediate(resolve))
  harness.requests.dismissReview.resolve({})
  await running

  assert.equal(harness.calls.dismissReviews.length, 0)
  assert.equal(harness.calls.loadsRows, 0)
  assert.equal(harness.calls.warnings.length, 0)
  assert.equal(harness.rowDecisionBusy.value.has(harness.row.id), false)
})

await test('排除复核请求在途离页，不刷新旧页也不提示', async () => {
  const harness = makeActionHarness()
  const running = harness.doDismissReview(harness.row)
  await waitUntil(() => harness.calls.modals.length === 1, '没有打开排除复核确认')
  harness.requests.modal.resolve()
  await waitUntil(() => harness.calls.dismissReviews.length === 1, '没有发出排除复核')

  harness.unmount()
  harness.requests.dismissReview.resolve({})
  await running

  assert.equal(harness.calls.loadsRows, 0)
  assert.equal(harness.calls.successes.length, 0)
  assert.equal(harness.rowDecisionBusy.value.has(harness.row.id), false)
})

await test('流水对账页卸载时关闭存活标记', () => {
  assert.match(SRC, /onBeforeUnmount\(\(\) => \{\s*alive = false\s*\}\)/)
})

await test('确认复核请求在途离页，不刷新旧页也不提示', async () => {
  const harness = makeActionHarness()
  const running = harness.doConfirmReview(harness.row)
  await waitUntil(() => harness.calls.confirmReviews.length === 1, '没有发出确认复核')

  harness.unmount()
  harness.requests.confirmReview.resolve({})
  await running

  assert.equal(harness.calls.loadsRows, 0)
  assert.equal(harness.calls.successes.length, 0)
  assert.equal(harness.rowDecisionBusy.value.has(harness.row.id), false)
})

await test('忽略请求在途离页，不刷新旧页也不提示', async () => {
  const harness = makeActionHarness()
  const running = harness.doIgnore(harness.row)
  await waitUntil(() => harness.calls.ignores.length === 1, '没有发出忽略请求')

  harness.unmount()
  harness.requests.ignore.resolve({})
  await running

  assert.equal(harness.calls.loadsRows, 0)
  assert.equal(harness.calls.errors.length, 0)
  assert.equal(harness.rowDecisionBusy.value.has(harness.row.id), false)
})

await test('手动列映射请求在途离页，不刷新旧页也不提示', async () => {
  const harness = makeActionHarness()
  const running = harness.applyManualMapping()
  await waitUntil(() => harness.calls.reparses.length === 1, '没有发出手动映射重新解析')

  harness.unmount()
  harness.requests.reparse.resolve({ id: 101 })
  await running

  assert.equal(harness.calls.loadsAll, 0)
  assert.equal(harness.calls.successes.length, 0)
  assert.equal(harness.reparsing.value, false)
})

await test('对方科目请求在途离页，不关闭旧弹窗也不刷新', async () => {
  const harness = makeActionHarness()
  harness.planDialog.row = harness.row
  harness.planDialog.items = [{
    subject_id: 55,
    amount: 10,
    summary: '',
    summaryTouched: false,
  }]
  const running = harness.savePlan()
  await waitUntil(() => harness.calls.ignores.length === 1, '没有发出保存对方科目')

  harness.unmount()
  harness.requests.ignore.resolve({})
  await running

  assert.equal(harness.planDialog.open, true)
  assert.equal(harness.calls.loadsRows, 0)
  assert.equal(harness.calls.successes.length, 0)
  assert.equal(harness.savingPlan.value, false)
})

await test('整份对账单写锁覆盖生成、上传、解析、删除、格式画像与全部行级写入', () => {
  const busy = /const statementStructureBusy = computed\(([\s\S]*?)\)\nconst statementBusy = computed\(([\s\S]*?)\)\nconst pickedFile/.exec(SRC)
  assert.ok(busy, '找不到整份对账单写锁计算式')
  for (const marker of [
    'committing.value',
    'uploading.value',
    'reparsing.value',
    'deletingStatementId.value !== null',
    'savingProfile.value',
    'deletingProfileId.value !== null',
  ]) {
    assert.ok(busy[1].includes(marker), `整份对账单写锁漏了 ${marker}`)
  }
  for (const marker of [
    'statementStructureBusy.value',
    'directionBusy.value.size > 0',
    'rowDecisionBusy.value.size > 0',
    'savingPlan.value',
    'reclassifying.value',
  ]) {
    assert.ok(busy[2].includes(marker), `全页写锁漏了 ${marker}`)
  }
})

await test('流水加载期间切账套，旧流水不能覆盖新页面', async () => {
  const harness = makeRowsHarness()
  const loading = harness.loadRows()
  await waitUntil(() => harness.calls.listRows.length === 1, '没有发出流水加载')

  harness.store.bookId = 8
  harness.rows.value = { marker: 'new-page' }
  harness.resolveRows({ marker: 'old-page' })
  await loading

  assert.equal(harness.rows.value.marker, 'new-page')
  assert.deepEqual(harness.calls.listRows[0], [7, 101])
})

await test('流水加载请求在途离页，不覆盖旧页数据', async () => {
  const harness = makeRowsHarness()
  const loading = harness.loadRows()
  await waitUntil(() => harness.calls.listRows.length === 1, '没有发出流水加载')

  harness.unmount()
  harness.resolveRows({ marker: 'old-page' })
  await loading

  assert.equal(harness.rows.value.marker, 'current')
})

await test('可制证清单请求在途离页，不覆盖旧页清单', async () => {
  const harness = makePlanHarness()
  const loading = harness.loadPlan()
  await waitUntil(() => harness.calls.planVouchers.length === 1, '没有发出可制证清单')

  harness.unmount()
  harness.resolvePlan({ marker: 'old-plan' })
  await loading

  assert.equal(harness.plan.value.marker, 'current')
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  flow_reconciliation_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
