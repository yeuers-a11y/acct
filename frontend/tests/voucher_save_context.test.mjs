import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/views/voucher/VoucherEdit.vue', import.meta.url), 'utf8')

function grabFn(name, source = SRC) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(source)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const start = match.index
  let depth = 0
  let quote = null
  let cursor = source.indexOf('(', start)
  for (; cursor < source.length; cursor++) {
    const char = source[cursor]
    if (quote) {
      if (char === '\\') { cursor++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue }
    if (char === '(') depth++
    else if (char === ')' && --depth === 0) break
  }
  assert.equal(source[cursor], ')', `${name} 的参数表没配平`)
  const bodyStart = source.indexOf('{', cursor)
  depth = 0
  quote = null
  for (let index = bodyStart; index < source.length; index++) {
    const char = source[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue }
    if (char === '{') depth++
    else if (char === '}' && --depth === 0) return source.slice(start, index + 1)
  }
  throw new Error(`${name} 的函数体没配平`)
}

function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function savePage({ newVoucher = false } = {}) {
  const store = {
    canWrite: true,
    bookId: 1,
    periodId: 5,
    currentYear: 2026,
    periods: [{ id: 5, code: '2026-01' }, { id: 6, code: '2026-02' }],
    createdVoucher: null,
  }
  const formBookId = { value: 1 }
  const voucherId = { value: newVoucher ? 0 : 12 }
  const pageTarget = { value: newVoucher ? 'voucher-new|||' : 'voucher-edit|12||' }
  const voucherPeriod = { value: null }
  const voucherPeriodId = { value: newVoucher ? 0 : 5 }
  const insertCtx = { value: null }
  const lastSaved = { value: '' }
  const failedSig = { value: '' }
  const savedAt = { value: '' }
  const entrySig = { value: 'sig-1' }
  const voucherVersion = { value: 'v1' }
  const versionConflict = { value: false }
  const createKey = { value: '' }
  const saving = { value: false }
  const form = {
    voucher_no: '记0001',
    voucher_date: '2026-01-10',
    attachments: 0,
    remark: '',
    entries: [
      { subject_id: 1, direction: 'DEBIT', amount: '100.00', summary: '' },
      { subject_id: 2, direction: 'CREDIT', amount: '100.00', summary: '' },
    ],
  }
  const said = []
  const historyCalls = []
  const tabsCalls = []
  let neighbourCalls = 0
  let request = deferred()
  const factory = new Function('deps', `
    let viewAlive = true
    let savingPromise = null
    const readonly = deps.readonly
    const posted = deps.posted
    const locked = deps.locked
    const store = deps.store
    const balanced = deps.balanced
    const saving = deps.saving
    const failedSig = deps.failedSig
    const lastSaved = deps.lastSaved
    const savedAt = deps.savedAt
    const voucherId = deps.voucherId
    const formBookId = deps.formBookId
    const voucherPeriod = deps.voucherPeriod
    const voucherPeriodId = deps.voucherPeriodId
    const insertCtx = deps.insertCtx
    const entrySig = deps.entrySig
    const newNonLeafRows = deps.newNonLeafRows
    const form = deps.form
    const payableEntries = deps.payableEntries
    const rowsMissingSubject = deps.rowsMissingSubject
    const centsOf = deps.centsOf
    const centsText = deps.centsText
    const rowProblemText = deps.rowProblemText
    const createKey = deps.createKey
    const voucherVersion = deps.voucherVersion
    const versionConflict = deps.versionConflict
    const newIdempotencyKey = deps.newIdempotencyKey
    const api = deps.api
    const history = deps.history
    const tabs = deps.tabs
    const loadNeighbour = deps.loadNeighbour
    const ElMessage = deps.ElMessage
    const pageTarget = deps.pageTarget
    ${grabFn('pageContext')}
    ${grabFn('samePageContext')}
    ${grabFn('save')}
    return {
      save,
      markUnmounted: () => { viewAlive = false },
    }
  `)
  const functions = factory({
    readonly: { value: false },
    posted: { value: false },
    locked: { value: false },
    store,
    balanced: { value: true },
    saving,
    failedSig,
    lastSaved,
    savedAt,
    voucherId,
    formBookId,
    voucherPeriod,
    voucherPeriodId,
    insertCtx,
    entrySig,
    newNonLeafRows: { value: [] },
    form,
    payableEntries: { value: form.entries },
    rowsMissingSubject: { value: [] },
    centsOf: (value) => Math.round(Number(value) * 100),
    centsText: (cents) => (cents / 100).toFixed(2),
    rowProblemText: (row) => `非末级科目 ${row.subject_id}`,
    createKey,
    voucherVersion,
    versionConflict,
    newIdempotencyKey: () => 'vch-test-key',
    api: {
      createVoucher: (bookId, payload, key) => {
        request.calls = ['create', bookId, key, payload]
        return request.promise
      },
      updateVoucher: (bookId, id, payload) => {
        request.calls = ['update', bookId, id, payload]
        return request.promise
      },
    },
    history: {
      state: null,
      replaceState: (...args) => historyCalls.push(args),
    },
    tabs: { open: (tab) => tabsCalls.push(tab) },
    loadNeighbour: async () => { neighbourCalls++ },
    ElMessage: {
      warning: (message) => said.push(['warning', message]),
      error: (message) => said.push(['error', message]),
      success: (message) => said.push(['success', message]),
    },
    pageTarget,
  })
  return {
    ...functions,
    store,
    formBookId,
    voucherId,
    pageTarget,
    voucherPeriod,
    voucherPeriodId,
    lastSaved,
    failedSig,
    savedAt,
    entrySig,
    voucherVersion,
    versionConflict,
    createKey,
    form,
    said,
    historyCalls,
    tabsCalls,
    neighbourCalls: () => neighbourCalls,
    request: () => request,
    resetRequest: () => { request = deferred() },
  }
}

const savedNew = {
  id: 77,
  period_id: 5,
  version: 'v2',
  voucher_no: '记0077',
}
const savedExisting = {
  id: 12,
  period_id: 5,
  version: 'v2',
  voucher_no: '记0012',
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

console.log('== 新建凭证保存返回 ==')

await test('保存期间切到别的凭证：不改新表单与全局地址/标签', async () => {
  const page = savePage({ newVoucher: true })
  const pending = page.save()
  page.voucherId.value = 15
  page.pageTarget.value = 'voucher-edit|15||'
  page.form.voucher_no = '记0015'
  page.voucherVersion.value = 'v15'
  page.store.createdVoucher = { bookId: 1, id: 15, createKey: 'other' }
  page.request().resolve(savedNew)
  assert.equal(await pending, true)
  assert.equal(page.voucherId.value, 15)
  assert.equal(page.form.voucher_no, '记0015')
  assert.equal(page.voucherVersion.value, 'v15')
  assert.equal(page.store.createdVoucher.id, 15)
  assert.deepEqual(page.historyCalls, [])
  assert.deepEqual(page.tabsCalls, [])
  assert.equal(page.neighbourCalls(), 0)
  assert.equal(page.lastSaved.value, '')
})

await test('保存期间切账套：旧结果不覆盖新账套的记号与表单归属', async () => {
  const page = savePage({ newVoucher: true })
  const pending = page.save()
  page.store.bookId = 2
  page.formBookId.value = 2
  page.store.createdVoucher = { bookId: 2, id: 88, createKey: 'b2' }
  page.request().resolve(savedNew)
  assert.equal(await pending, true)
  assert.equal(page.formBookId.value, 2)
  assert.equal(page.voucherId.value, 0)
  assert.equal(page.store.createdVoucher.id, 88)
  assert.deepEqual(page.historyCalls, [])
  assert.deepEqual(page.tabsCalls, [])
})

await test('同页卸载重挂：仍把已建凭证 id 留给 store 恢复，但不改旧页面', async () => {
  const page = savePage({ newVoucher: true })
  const pending = page.save()
  page.markUnmounted()
  page.request().resolve(savedNew)
  assert.equal(await pending, true)
  assert.equal(page.store.createdVoucher.id, 77)
  assert.equal(page.store.createdVoucher.createKey, 'vch-test-key')
  assert.equal(page.voucherId.value, 0)
  assert.equal(page.formBookId.value, 1)
  assert.deepEqual(page.historyCalls, [])
  assert.deepEqual(page.tabsCalls, [])
  assert.equal(page.neighbourCalls(), 0)
})

await test('当前上下文未变：正常回填 id、版本、号并更新地址栏与标签', async () => {
  const page = savePage({ newVoucher: true })
  const pending = page.save()
  page.request().resolve(savedNew)
  assert.equal(await pending, true)
  assert.equal(page.voucherId.value, 77)
  assert.equal(page.voucherVersion.value, 'v2')
  assert.equal(page.form.voucher_no, '记0077')
  assert.equal(page.formBookId.value, 1)
  assert.equal(page.lastSaved.value, 'sig-1')
  assert.equal(page.store.createdVoucher.id, 77)
  assert.equal(page.historyCalls.length, 1)
  assert.equal(page.historyCalls[0][2], '#/vouchers/77')
  assert.deepEqual(page.tabsCalls, [{ name: 'voucher-new', path: '/vouchers/77' }])
  assert.equal(page.neighbourCalls(), 1)
})

console.log('== 修改老凭证保存返回 ==')

await test('修改期间切凭证：旧响应不改新凭证的令牌、号与保存水位', async () => {
  const page = savePage()
  const pending = page.save()
  page.voucherId.value = 15
  page.pageTarget.value = 'voucher-edit|15||'
  page.voucherVersion.value = 'v15'
  page.form.voucher_no = '记0015'
  page.request().resolve(savedExisting)
  assert.equal(await pending, true)
  assert.equal(page.voucherId.value, 15)
  assert.equal(page.voucherVersion.value, 'v15')
  assert.equal(page.form.voucher_no, '记0015')
  assert.equal(page.lastSaved.value, '')
  assert.equal(page.savedAt.value, '')
  assert.equal(page.neighbourCalls(), 0)
})

await test('修改期间切期间：旧成功不把新页的余额期间改回去', async () => {
  const page = savePage()
  page.voucherPeriodId.value = 5
  const pending = page.save()
  page.store.periodId = 6
  page.voucherPeriodId.value = 6
  page.request().resolve(savedExisting)
  assert.equal(await pending, true)
  assert.equal(page.voucherPeriodId.value, 6)
  assert.equal(page.lastSaved.value, '')
})

await test('旧请求失败时已切走：不带 409 锁死新凭证，也不弹旧警告', async () => {
  const page = savePage()
  const pending = page.save()
  page.voucherId.value = 15
  page.pageTarget.value = 'voucher-edit|15||'
  page.voucherVersion.value = 'v15'
  page.request().reject({ response: { status: 409 } })
  assert.equal(await pending, false)
  assert.equal(page.failedSig.value, '')
  assert.equal(page.versionConflict.value, false)
  assert.deepEqual(page.said, [])
  assert.equal(page.voucherVersion.value, 'v15')
})

await test('当前上下文 409 仍记失败并提示刷新确认', async () => {
  const page = savePage()
  const pending = page.save()
  page.request().reject({ response: { status: 409 } })
  assert.equal(await pending, false)
  assert.equal(page.failedSig.value, 'sig-1')
  assert.equal(page.versionConflict.value, true)
  assert.match(page.said.at(-1)[1], /请刷新页面确认当前内容后再改/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
