/**
 * 发票批次页行级写操作与重算的上下文。
 *
 * 日期、忽略、重新解析、重算和历史批次加载都必须固定发起时的账套/批次；
 * 晚到的旧响应不能覆盖后来打开的批次，也不能改当前批次的汇总。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/views/voucher/InvoiceImport.vue', import.meta.url), 'utf8')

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

function makeRowHarness() {
  const requests = {
    dates: [deferred(), deferred()],
    ignores: [deferred(), deferred()],
    reparses: [deferred(), deferred()],
    previews: [deferred(), deferred()],
  }
  const calls = {
    dates: [], ignores: [], reparses: [], previews: [],
    merges: [], successes: [], warnings: [], errors: [],
  }
  const state = {
    store: { bookId: 7 },
    batch: { value: { id: 501, status: 'READY', error_count: 0, total: 2, invoices: [] } },
    overrides: {},
    savingDateId: { value: null },
    ignoringId: { value: null },
    reparsingId: { value: null },
    previewing: { value: false },
    ElMessage: {
      success(message) { calls.successes.push(message) },
      warning(message) { calls.warnings.push(message) },
      error(message) { calls.errors.push(message) },
    },
    overridePayload: () => JSON.parse(JSON.stringify(state.overrides)),
    ensureOverride(row) {
      if (!state.overrides[row.id]) state.overrides[row.id] = {}
      return state.overrides[row.id]
    },
    isIgnored: (row) => !!state.overrides[row.id]?.ignored,
    mergeBatchPayload(payload) { calls.merges.push(payload) },
  }
  state.batchMutationBusy = {
    get value() {
      return state.previewing.value
        || state.ignoringId.value !== null
        || state.reparsingId.value !== null
        || state.savingDateId.value !== null
    },
  }
  const functions = new Function('deps', `
    const {
      store, batch, overrides, savingDateId, ignoringId, reparsingId, previewing,
      batchMutationBusy, ElMessage, overridePayload, ensureOverride, isIgnored, mergeBatchPayload,
      invoiceApi,
    } = deps
    let previewSeq = 0
    let viewAlive = true
    ${[
      'saveBookDate', 'toggleIgnored', 'reparse', 'recalculate', 'autoRecalculate',
    ].map((name) => grabFn(name, SRC)).join('\n')}
    return { saveBookDate, toggleIgnored, reparse, recalculate, autoRecalculate }
  `)({
    ...state,
    invoiceApi: {
      previewRecord(...args) {
        calls.dates.push(args)
        return requests.dates[calls.dates.length - 1].promise
      },
      setRecordIgnored(...args) {
        calls.ignores.push(args)
        return requests.ignores[calls.ignores.length - 1].promise
      },
      reparseRecord(...args) {
        calls.reparses.push(args)
        return requests.reparses[calls.reparses.length - 1].promise
      },
      previewBatch(...args) {
        calls.previews.push(args)
        return requests.previews[calls.previews.length - 1].promise
      },
    },
  })
  return { ...functions, ...state, calls, requests }
}

function makeLoadBatchHarness() {
  const requests = [deferred(), deferred()]
  const calls = { asks: [], recalculates: [] }
  const state = {
    store: { bookId: 7 },
    batch: { value: null },
    tab: { value: 'upload' },
    previewing: { value: false },
  }
  const functions = new Function('deps', `
    const {
      store, batch, tab, previewing, invoiceApi,
      stopBatchPolling, startBatchPolling, autoRecalculate,
    } = deps
    let previewSeq = 0
    let batchLoadSeq = 0
    let viewAlive = true
    ${grabFn('loadBatch', SRC)}
    return { loadBatch }
  `)({
    ...state,
    invoiceApi: {
      getBatch(...args) {
        calls.asks.push(args)
        return requests[calls.asks.length - 1].promise
      },
    },
    stopBatchPolling() {},
    startBatchPolling() {},
    async autoRecalculate() { calls.recalculates.push(state.batch.value?.id) },
  })
  return { ...functions, ...state, calls, requests }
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

console.log('== 入账日期与忽略 ==')

await test('入账日期保存期间再操作别的行只发一趟，晚回切批次不合并', async () => {
  const harness = makeRowHarness()
  const first = harness.saveBookDate({ id: 101 })
  const second = harness.saveBookDate({ id: 102 })
  assert.equal(harness.calls.dates.length, 1)
  harness.batch.value = { id: 502, status: 'READY', error_count: 0, invoices: [] }
  harness.requests.dates[0].resolve({ id: 501, total: 1 })
  await Promise.all([first, second])
  assert.equal(harness.calls.merges.length, 0)
  assert.equal(harness.savingDateId.value, null)
  assert.match(harness.calls.successes.join('\n'), /原批次/)
})

await test('忽略请求在途再次点击只发一趟，晚回切批次不合并', async () => {
  const harness = makeRowHarness()
  const row = { id: 101 }
  const first = harness.toggleIgnored(row)
  const second = harness.toggleIgnored(row)
  assert.equal(harness.calls.ignores.length, 1)
  assert.equal(harness.overrides[101].ignored, true)
  harness.batch.value = { id: 502, status: 'READY', error_count: 0, invoices: [] }
  harness.requests.ignores[0].resolve({ id: 501, invoices: [] })
  await Promise.all([first, second])
  assert.equal(harness.calls.merges.length, 0)
  assert.equal(harness.ignoringId.value, null)
  assert.match(harness.calls.successes.join('\n'), /原批次/)
})

await test('忽略请求晚回失败时，不把失败回滚到后来的批次', async () => {
  const harness = makeRowHarness()
  const running = harness.toggleIgnored({ id: 101 })
  harness.batch.value = { id: 502, status: 'READY', error_count: 0, invoices: [] }
  harness.overrides[201] = { ignored: true }
  harness.requests.ignores[0].reject({ response: { data: { detail: '原记录失败' } } })
  await running
  assert.equal(harness.overrides[201].ignored, true)
  assert.equal(harness.overrides[101].ignored, true)
  assert.match(harness.calls.errors.join('\n'), /原批次/)
})

console.log('== 重解析与重算 ==')

await test('重新解析在途重复点击只发一趟，晚回切批次不替换当前批次', async () => {
  const harness = makeRowHarness()
  const first = harness.reparse({ id: 101 })
  const second = harness.reparse({ id: 102 })
  assert.equal(harness.calls.reparses.length, 1)
  harness.batch.value = { id: 502, status: 'READY', error_count: 0, invoices: [] }
  harness.requests.reparses[0].resolve({ id: 501, error_count: 1 })
  await Promise.all([first, second])
  assert.equal(harness.batch.value.id, 502)
  assert.equal(harness.reparsingId.value, null)
  assert.match(harness.calls.successes.join('\n'), /原批次/)
})

await test('手动重算在途重复点击只发一趟，切批次后旧结果不替换当前批次', async () => {
  const harness = makeRowHarness()
  const first = harness.recalculate()
  const second = harness.recalculate()
  assert.equal(harness.calls.previews.length, 1)
  harness.batch.value = { id: 502, status: 'READY', error_count: 0, invoices: [] }
  harness.requests.previews[0].resolve({ id: 501, total: 1 })
  await Promise.all([first, second])
  assert.equal(harness.batch.value.id, 502)
  assert.equal(harness.previewing.value, false)
  assert.match(harness.calls.successes.join('\n'), /原批次/)
})

await test('自动重算晚回切批次时不把旧汇总合并进新批次', async () => {
  const harness = makeRowHarness()
  const running = harness.autoRecalculate()
  harness.batch.value = { id: 502, status: 'READY', error_count: 0, invoices: [] }
  harness.requests.previews[0].resolve({ id: 501, total: 1 })
  await running
  assert.equal(harness.calls.merges.length, 0)
  assert.equal(harness.previewing.value, false)
})

console.log('== 历史批次打开 ==')

await test('连续打开两个批次时，先发后到的旧批次不覆盖后打开的那个', async () => {
  const harness = makeLoadBatchHarness()
  const first = harness.loadBatch({ id: 501 })
  const second = harness.loadBatch({ id: 502 })
  harness.requests[1].resolve({ id: 502, status: 'READY', error_count: 0, invoices: [] })
  await second
  harness.requests[0].resolve({ id: 501, status: 'READY', error_count: 0, invoices: [] })
  await first
  assert.equal(harness.batch.value.id, 502)
  assert.deepEqual(harness.calls.asks, [[7, 501], [7, 502]])
  assert.deepEqual(harness.calls.recalculates, [502])
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
