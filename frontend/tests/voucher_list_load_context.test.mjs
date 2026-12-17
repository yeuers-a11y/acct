/**
 * 凭证列表主查询的账套/期间/条件快照。
 *
 * 主查询已接 useLatestLoad 代次守卫，但入口直接读 store.bookId 并在
 * 发请求时才拼 queryParams()：在途切账套、切月份或改页码/排序后，
 * 条件已变但没有新一趟时，旧响应仍会落进表格（页脚与表格对不上）。
 * 与余额表同口径：入口固定账套、期间与参数，回来逐项核对才落表；
 * 页码越界夹回那一趟仍走原有 load() 重取路径。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/voucher/VoucherList.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(PAGE)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const openParen = PAGE.indexOf('(', match.index)
  let pdepth = 0
  let closeParen = -1
  for (let i = openParen; i < PAGE.length; i++) {
    if (PAGE[i] === '(') pdepth++
    else if (PAGE[i] === ')' && --pdepth === 0) { closeParen = i; break }
  }
  assert.ok(closeParen > 0, `${name} 的参数列表没配平`)
  const open = PAGE.indexOf('{', closeParen)
  let depth = 0
  let quote = null
  for (let index = open; index < PAGE.length; index++) {
    const char = PAGE[index]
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
    if (char === '}' && --depth === 0) return PAGE.slice(match.index, index + 1)
  }
  throw new Error(`${name} 的函数体没配平`)
}

function deferred() {
  let resolve
  let reject
  const promise = new Promise((done, fail) => {
    resolve = done
    reject = fail
  })
  return { promise, resolve, reject }
}

const STALE = Symbol('stale')
function makeLatestLoad() {
  let seq = 0
  const run = async (task, opts) => {
    const mine = ++seq
    try {
      const value = await task()
      return mine === seq ? value : STALE
    } catch (error) {
      if (mine !== seq) return STALE
      throw error
    }
  }
  return { run, isStale: (v) => v === STALE }
}

function makeHarness(handlers = {}) {
  const calls = { queries: [] }
  const state = {
    rows: { value: [{ id: 'prev' }] },
    total: { value: 99 },
    query: {
      keyword: '', min_amount: null, max_amount: null, page: 1, page_size: 50,
    },
    sort: { value: 'no_desc' },
    store: { bookId: 7, periodId: 101, periodsReady: true },
    api: {
      queryVouchers(bookId, params) {
        calls.queries.push([bookId, { ...params }])
        return (handlers.query || (async () => ({ items: [{ id: 'fresh' }], total: 1 })))(
          bookId, params)
      },
    },
    hasFilter: { value: false },
    loadCheckState: { calls: 0 },
  }
  const queryParams = () => {
    const p = { ...state.query, sort: state.sort.value }
    if (!state.hasFilter.value) {
      p.from_period_id = state.store.periodId || undefined
      p.to_period_id = state.store.periodId || undefined
    }
    return p
  }
  const loadCheck = () => { state.loadCheckState.calls++ }
  const latest = makeLatestLoad()
  const load = new Function('deps', `
    const { store, rows, total, query, sort, queryParams, api, run, isStale, loadCheck } = deps
    ${grabFn('load')}
    return load
  `)({
    ...state, queryParams, loadCheck, run: latest.run, isStale: latest.isStale,
  })
  return { ...state, calls, load, queryParams, loadCheckState: state.loadCheckState }
}

let pass = 0
let fail = 0
async function test(name, fn) {
  try {
    await fn()
    console.log(`  OK   ${name}`)
    pass++
  } catch (error) {
    console.log(`  FAIL ${name}: ${error.message}`)
    fail++
  }
}

console.log('== 凭证列表主查询快照 ==')

await test('在途切账套后旧响应不落表、不触发体检', async () => {
  const gate = deferred()
  const page = makeHarness({ query: () => gate.promise })
  const running = page.load()
  page.store.bookId = 8
  gate.resolve({ items: [{ id: 'old-book' }], total: 5 })
  await running
  assert.deepEqual(page.rows.value, [{ id: 'prev' }])
  assert.equal(page.total.value, 99)
  assert.equal(page.loadCheckState.calls, 0)
  assert.equal(page.calls.queries[0][0], 7)
})

await test('在途切月份（无筛选时参数里的期间已变）不落表', async () => {
  const gate = deferred()
  const page = makeHarness({ query: () => gate.promise })
  const running = page.load()
  page.store.periodId = 102
  gate.resolve({ items: [{ id: 'jan' }], total: 3 })
  await running
  assert.deepEqual(page.rows.value, [{ id: 'prev' }])
  assert.equal(page.calls.queries[0][1].from_period_id, 101)
})

await test('在途改页码或排序不落表（页脚与表格不脱节）', async () => {
  const gateA = deferred()
  const byPage = makeHarness({ query: () => gateA.promise })
  const runA = byPage.load()
  byPage.query.page = 2
  gateA.resolve({ items: [{ id: 'p1' }], total: 100 })
  await runA
  assert.deepEqual(byPage.rows.value, [{ id: 'prev' }])

  const gateB = deferred()
  const bySort = makeHarness({ query: () => gateB.promise })
  const runB = bySort.load()
  bySort.sort.value = 'no_asc'
  gateB.resolve({ items: [{ id: 'desc' }], total: 100 })
  await runB
  assert.deepEqual(bySort.rows.value, [{ id: 'prev' }])
})

await test('上下文未变时照常落表并触发体检', async () => {
  const page = makeHarness()
  await page.load()
  assert.deepEqual(page.rows.value, [{ id: 'fresh' }])
  assert.equal(page.total.value, 1)
  assert.equal(page.loadCheckState.calls, 1)
  assert.deepEqual(page.calls.queries[0][1], {
    keyword: '', min_amount: null, max_amount: null, page: 1, page_size: 50,
    sort: 'no_desc', from_period_id: 101, to_period_id: 101,
  })
})

await test('页码越界仍夹回并重取（原有路径不被快照挡死）', async () => {
  const replies = [deferred(), deferred()]
  let call = 0
  const page = makeHarness({
    query: () => replies[call++].promise,
  })
  page.query.page = 5
  const running = page.load()
  replies[0].resolve({ items: [], total: 10 })
  // 让出微任务，让 load() 走到夹页那一趟
  for (let i = 0; i < 10; i++) await Promise.resolve()
  assert.equal(page.query.page, 1)
  assert.equal(page.calls.queries.length, 2)
  replies[1].resolve({ items: [{ id: 'p1' }], total: 10 })
  await running
  assert.deepEqual(page.rows.value, [{ id: 'p1' }])
})

console.log('')
console.log('== 源码契约 ==')

await test('入口固定账套、期间与参数，核对在落表之前', () => {
  const body = grabFn('load')
  assert.match(body, /const bookId = store\.bookId/)
  assert.match(body, /const periodId = store\.periodId/)
  assert.match(body, /const params = queryParams\(\)/)
  assert.match(body, /api\.queryVouchers\(bookId, params\)/)
  assert.match(body, /store\.periodId !== periodId/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
