/**
 * 发票检索页的响应上下文。
 *
 * 检索结果只能落到发起时的账套；原件弹窗只认最后一次查看，先发后到的
 * 图片或失败不能覆盖用户后来点开的那张发票。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/views/voucher/InvoiceSearch.vue', import.meta.url), 'utf8')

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

function makeLoadHarness() {
  const requests = [deferred()]
  const calls = { searches: [] }
  const state = {
    store: { bookId: 7 },
    rows: { value: [{ id: 1 }] },
    total: { value: 1 },
    query: { invoice_no: '旧条件', page: 1 },
  }
  const load = new Function('deps', `
    const { store, rows, total, query, invoiceApi, run, isStale, params } = deps
    ${grabFn('load', SRC)}
    return load
  `)({
    ...state,
    invoiceApi: {
      searchRecords(...args) {
        calls.searches.push(args)
        return requests[0].promise
      },
    },
    run: (task) => task(),
    isStale: (value) => value === 'STALE',
    params: () => ({ invoice_no: state.query.invoice_no, page: state.query.page }),
  })
  return { load, ...state, calls, requests }
}

function makeOriginalHarness() {
  const requests = [deferred(), deferred()]
  const calls = { originals: [] }
  const state = {
    store: { bookId: 7 },
    originalId: { value: null },
    originalPages: { value: [] },
    originalLoading: { value: false },
    originalVisible: { value: false },
    originalTitle: { value: '发票原件' },
  }
  const showOriginal = new Function('deps', `
    const {
      store, originalId, originalPages, originalLoading, originalVisible,
      originalTitle, invoiceApi,
    } = deps
    let originalSeq = 0
    ${grabFn('showOriginal', SRC)}
    return showOriginal
  `)({
    ...state,
    invoiceApi: {
      getOriginal(...args) {
        calls.originals.push(args)
        return requests[calls.originals.length - 1].promise
      },
    },
  })
  return { showOriginal, ...state, calls, requests }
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

console.log('== 检索结果 ==')

await test('检索一开始就固定账套与条件，晚改输入不会换请求目标', async () => {
  const harness = makeLoadHarness()
  const loading = harness.load()
  harness.store.bookId = 8
  harness.query.invoice_no = '新条件'
  harness.query.page = 9
  assert.deepEqual(harness.calls.searches[0], [
    7, { invoice_no: '旧条件', page: 1 },
  ])
  harness.requests[0].resolve({ items: [{ id: 2 }], total: 1 })
  await loading
})

await test('旧账套的检索结果晚回时不覆盖已经切换的页面', async () => {
  const harness = makeLoadHarness()
  const loading = harness.load()
  harness.store.bookId = 8
  harness.rows.value = [{ id: 99 }]
  harness.total.value = 9
  harness.requests[0].resolve({ items: [{ id: 2 }], total: 1 })
  await loading
  assert.deepEqual(harness.rows.value, [{ id: 99 }])
  assert.equal(harness.total.value, 9)
})

await test('被较新检索作废的旧结果不写回页面', async () => {
  const harness = makeLoadHarness()
  const loading = harness.load()
  harness.requests[0].resolve('STALE')
  await loading
  assert.deepEqual(harness.rows.value, [{ id: 1 }])
  assert.equal(harness.total.value, 1)
})

console.log('== 发票原件 ==')

await test('连续查看两张发票时，先发后到的旧原件不覆盖后一张', async () => {
  const harness = makeOriginalHarness()
  const first = harness.showOriginal({ id: 101, invoice_no: 'A' })
  const second = harness.showOriginal({ id: 102, invoice_no: 'B' })
  harness.requests[1].resolve({ pages: [{ url: '/b.png' }] })
  await second
  harness.requests[0].resolve({ pages: [{ url: '/a.png' }] })
  await first
  assert.deepEqual(harness.originalPages.value, [{ url: '/b.png' }])
  assert.equal(harness.originalTitle.value, '发票原件 · B')
  assert.equal(harness.originalId.value, null)
  assert.equal(harness.originalLoading.value, false)
})

await test('旧原件请求失败晚回时不清掉后一张的图片和加载状态', async () => {
  const harness = makeOriginalHarness()
  const first = harness.showOriginal({ id: 101, invoice_no: 'A' })
  const second = harness.showOriginal({ id: 102, invoice_no: 'B' })
  harness.requests[1].resolve({ pages: [{ url: '/b.png' }] })
  await second
  harness.requests[0].reject(new Error('旧请求失败'))
  await first
  assert.deepEqual(harness.originalPages.value, [{ url: '/b.png' }])
  assert.equal(harness.originalLoading.value, false)
})

await test('原件请求固定发起时的账套，切走后的晚回不填入当前弹窗', async () => {
  const harness = makeOriginalHarness()
  const loading = harness.showOriginal({ id: 101, invoice_no: 'A' })
  harness.store.bookId = 8
  harness.requests[0].resolve({ pages: [{ url: '/a.png' }] })
  await loading
  assert.deepEqual(harness.calls.originals[0], [7, 101])
  assert.deepEqual(harness.originalPages.value, [])
  assert.equal(harness.originalLoading.value, false)
  assert.equal(harness.originalId.value, null)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
