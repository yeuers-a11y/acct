/**
 * 凭证编辑页的加载与卸载上下文。
 *
 * 科目表、余额只许写到发起时的账套、凭证与期间；卸载时即使顶栏已经切到
 * 新账套，也必须先挂出旧表单的补交任务，不能静默丢掉未保存内容。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/views/voucher/VoucherEdit.vue', import.meta.url), 'utf8')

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

function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function makeSubjectHarness() {
  const requests = [deferred(), deferred()]
  const calls = []
  const state = {
    store: { bookId: 7, currentYear: 2026 },
    subjectYear: { value: 0 },
    subjectTree: { value: [] },
    subjects: { value: [] },
  }
  const loadSubjects = new Function('deps', `
    const { store, subjectYear, subjectTree, subjects, subjectApi } = deps
    let subjectSeq = 0
    ${grabFn('loadSubjects', SRC)}
    return loadSubjects
  `)({
    ...state,
    subjectApi: {
      subjectTree(...args) {
        calls.push(args)
        return requests[calls.length - 1].promise
      },
    },
  })
  return { loadSubjects, ...state, calls, requests }
}

function makeBalanceHarness() {
  const requests = [deferred(), deferred()]
  const calls = []
  const state = {
    store: { bookId: 7 },
    voucherId: { value: 101 },
    balancePeriodId: { value: 12 },
    insertCtx: { value: null },
    balances: { value: { 1002: '99.00' } },
  }
  const loadBalances = new Function('deps', `
    const {
      store, voucherId, balancePeriodId, insertCtx, balances, ledgerApi,
    } = deps
    let balanceSeq = 0
    ${grabFn('loadBalances', SRC)}
    return loadBalances
  `)({
    ...state,
    ledgerApi: {
      voucherBalances(...args) {
        calls.push(args)
        return requests[calls.length - 1].promise
      },
    },
  })
  return { loadBalances, ...state, calls, requests }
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

console.log('== 科目表 ==')

await test('科目表响应固定发起时的账套，切走后不填入新账套', async () => {
  const harness = makeSubjectHarness()
  const loading = harness.loadSubjects(2026)
  harness.store.bookId = 8
  harness.requests[0].resolve([{ id: 901, code: '1002', name: '旧账套银行', children: [] }])
  await loading
  assert.deepEqual(harness.calls[0][0], 7)
  assert.deepEqual(harness.subjects.value, [])
  assert.deepEqual(harness.subjectTree.value, [])
})

await test('较新的科目表先回来后，旧的同账套响应不覆盖它', async () => {
  const harness = makeSubjectHarness()
  const old = harness.loadSubjects(2026)
  const fresh = harness.loadSubjects(2027)
  harness.requests[1].resolve([{ id: 902, code: '1002', name: '新年度', children: [] }])
  await fresh
  harness.requests[0].resolve([{ id: 901, code: '1002', name: '旧年度', children: [] }])
  await old
  assert.equal(harness.subjectYear.value, 2027)
  assert.equal(harness.subjects.value[0].name, '新年度')
})

console.log('== 科目余额 ==')

await test('余额请求固定发起时的账套与凭证，切到别的凭证后晚回不写入', async () => {
  const harness = makeBalanceHarness()
  const loading = harness.loadBalances()
  harness.voucherId.value = 202
  harness.requests[0].resolve({ balances: { 1002: '10.00' } })
  await loading
  assert.equal(harness.calls[0][0], 7)
  assert.equal(harness.calls[0][1].voucher_id, 101)
  assert.deepEqual(harness.balances.value, { 1002: '99.00' })
})

await test('余额请求期间切账套后，成功或失败都不碰新账套余额', async () => {
  const success = makeBalanceHarness()
  const loading = success.loadBalances()
  success.store.bookId = 8
  success.requests[0].resolve({ balances: { 1002: '10.00' } })
  await loading
  assert.deepEqual(success.balances.value, { 1002: '99.00' })

  const failed = makeBalanceHarness()
  const failing = failed.loadBalances()
  failed.store.bookId = 8
  failed.requests[0].reject(new Error('旧账套失败'))
  await failing
  assert.deepEqual(failed.balances.value, { 1002: '99.00' })
})

await test('更换期间后，较旧余额响应不覆盖新期间的余额', async () => {
  const harness = makeBalanceHarness()
  const old = harness.loadBalances()
  harness.balancePeriodId.value = 13
  const fresh = harness.loadBalances()
  harness.requests[1].resolve({ balances: { 1002: '20.00' } })
  await fresh
  harness.requests[0].resolve({ balances: { 1002: '10.00' } })
  await old
  assert.deepEqual(harness.balances.value, { 1002: '20.00' })
})

console.log('== 卸载补交 ==')

await test('切换账套导致卸载时，仍把旧表单的补交任务交给下一个页面', async () => {
  const calls = []
  const pending = Promise.resolve(true)
  const flushBeforeUnmount = new Function('deps', `
    const { flushIfDirty, setPendingFlush } = deps
    ${grabFn('flushBeforeUnmount', SRC)}
    return flushBeforeUnmount
  `)({
    flushIfDirty() {
      calls.push('flush')
      return pending
    },
    setPendingFlush(value) {
      calls.push(value)
    },
  })
  flushBeforeUnmount()
  assert.deepEqual(calls, ['flush', pending])
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
