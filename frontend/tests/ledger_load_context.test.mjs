/**
 * 科目余额表与总账加载的账套/区间快照。
 *
 * 两页都已接 useLatestLoad 的代次守卫，但入口直接读 store.bookId 与
 * 当前的期间/科目：代次只挡同一实例连点的先后，挡不住「条件已变、
 * 但没有新一趟」的那一趟。在途切账套、切月份或改科目后，旧响应
 * 仍会落进当前表格，出现「表里的数对不上顶栏期间/科目」。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const BALANCE = fs.readFileSync(
  new URL('../src/views/ledger/BalanceSheet.vue', import.meta.url), 'utf8')
const GENERAL = fs.readFileSync(
  new URL('../src/views/ledger/GeneralLedger.vue', import.meta.url), 'utf8')

function grabFn(name, source) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(source)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const openParen = source.indexOf('(', match.index)
  let pdepth = 0
  let closeParen = -1
  for (let i = openParen; i < source.length; i++) {
    if (source[i] === '(') pdepth++
    else if (source[i] === ')' && --pdepth === 0) { closeParen = i; break }
  }
  assert.ok(closeParen > 0, `${name} 的参数列表没配平`)
  const open = source.indexOf('{', closeParen)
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
  const promise = new Promise((done, fail) => {
    resolve = done
    reject = fail
  })
  return { promise, resolve, reject }
}

const STALE = Symbol('stale')
function makeLatestLoad() {
  let seq = 0
  const run = async (task) => {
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

console.log('== 科目余额表快照 ==')

function makeBalanceHarness(handlers = {}) {
  const calls = { balances: [] }
  const state = {
    data: { value: { marker: 'prev' } },
    store: { bookId: 7, periodsReady: true },
    periodId: { value: 101 },
    fromId: { value: 100 },
    isRange: { value: false },
    includeUnposted: { value: true },
    api: {
      balance(bookId, params) {
        calls.balances.push([bookId, params])
        return (handlers.balance || (async () => ({ marker: 'fresh' })))(bookId, params)
      },
    },
  }
  const latest = makeLatestLoad()
  const load = new Function('deps', `
    const { store, data, periodId, fromId, isRange, includeUnposted, api, run, isStale } = deps
    ${grabFn('load', BALANCE)}
    return load
  `)({ ...state, run: latest.run, isStale: latest.isStale })
  return { ...state, calls, load }
}

await test('余额表在途切账套后旧响应不落页', async () => {
  const gate = deferred()
  const page = makeBalanceHarness({ balance: () => gate.promise })
  const running = page.load()
  page.store.bookId = 8
  gate.resolve({ marker: 'old-book' })
  await running
  assert.deepEqual(page.data.value, { marker: 'prev' })
  assert.equal(page.calls.balances[0][0], 7)
  assert.deepEqual(page.calls.balances[0][1], { period_id: 101, include_unposted: true })
})

await test('余额表在途切期间、切区间模式或改未记账开关都不落页', async () => {
  const gateA = deferred()
  const byPeriod = makeBalanceHarness({ balance: () => gateA.promise })
  const runA = byPeriod.load()
  byPeriod.periodId.value = 102
  gateA.resolve({ marker: 'jan' })
  await runA
  assert.deepEqual(byPeriod.data.value, { marker: 'prev' })

  const gateB = deferred()
  const byRange = makeBalanceHarness({ balance: () => gateB.promise })
  byRange.isRange.value = true
  const runB = byRange.load()
  byRange.fromId.value = 99
  gateB.resolve({ marker: 'range-old' })
  await runB
  assert.deepEqual(byRange.data.value, { marker: 'prev' })
  assert.deepEqual(byRange.calls.balances[0][1],
    { period_id: 101, from_period_id: 100, include_unposted: true })

  const gateC = deferred()
  const byUnposted = makeBalanceHarness({ balance: () => gateC.promise })
  const runC = byUnposted.load()
  byUnposted.includeUnposted.value = false
  gateC.resolve({ marker: 'with-unposted' })
  await runC
  assert.deepEqual(byUnposted.data.value, { marker: 'prev' })
})

await test('余额表上下文未变时照常回填', async () => {
  const page = makeBalanceHarness()
  await page.load()
  assert.deepEqual(page.data.value, { marker: 'fresh' })
})

console.log('')
console.log('== 总账快照 ==')

function makeGeneralHarness(handlers = {}) {
  const calls = { generals: [] }
  const state = {
    data: { value: { marker: 'prev' } },
    subjectCode: { value: '1001' },
    dataBookId: { value: 0 },
    store: { bookId: 7, periodsReady: true },
    yearPeriods: { value: [{ id: 100 }, { id: 101 }] },
    fromId: { value: 100 },
    toId: { value: 101 },
    includeUnposted: { value: true },
    page: { value: 1 },
    pageSize: { value: 20 },
    api: {
      general(bookId, params) {
        calls.generals.push([bookId, params])
        return (handlers.general || (async () => ({
          rows: [], subjects: [], subject: { code: '1001' },
        })))(bookId, params)
      },
    },
    idOfCode: (code) => (code === '1001' ? 11 : 22),
  }
  const latest = makeLatestLoad()
  const load = new Function('deps', `
    const { store, data, subjectCode, dataBookId, yearPeriods, fromId, toId,
      includeUnposted, page, pageSize, api, run, isStale, idOfCode } = deps
    ${grabFn('load', GENERAL)}
    return load
  `)({ ...state, run: latest.run, isStale: latest.isStale })
  return { ...state, calls, load }
}

await test('总账在途切账套后旧响应不落页、不更新科目账本标记', async () => {
  const gate = deferred()
  const page = makeGeneralHarness({ general: () => gate.promise })
  const running = page.load()
  page.store.bookId = 8
  gate.resolve({ rows: [], subjects: [], subject: { code: '1001' } })
  await running
  assert.deepEqual(page.data.value, { marker: 'prev' })
  assert.equal(page.dataBookId.value, 0)
  assert.equal(page.calls.generals[0][0], 7)
})

await test('总账在途改期间或改科目都不落页', async () => {
  const gateA = deferred()
  const byPeriod = makeGeneralHarness({ general: () => gateA.promise })
  const runA = byPeriod.load()
  byPeriod.toId.value = 100
  gateA.resolve({ rows: [], subjects: [], subject: { code: '1001' } })
  await runA
  assert.deepEqual(byPeriod.data.value, { marker: 'prev' })

  const gateB = deferred()
  const bySubject = makeGeneralHarness({ general: () => gateB.promise })
  const runB = bySubject.load()
  bySubject.subjectCode.value = '1002'
  gateB.resolve({ rows: [], subjects: [], subject: { code: '1001' } })
  await runB
  assert.deepEqual(bySubject.data.value, { marker: 'prev' })
  assert.equal(bySubject.dataBookId.value, 0)
})

await test('总账上下文未变时照常回填并落账本标记', async () => {
  const page = makeGeneralHarness()
  await page.load()
  assert.equal(page.dataBookId.value, 7)
  assert.deepEqual(page.data.value.rows, [])
  assert.equal(page.subjectCode.value, '1001')
  assert.deepEqual(page.calls.generals[0][1], {
    subject_id: 11, from_period_id: 100, period_id: 101, include_unposted: true,
  })
})

console.log('')
console.log('== 源码契约 ==')

await test('两页入口固定账套与区间，核对在回填之前', () => {
  const balBody = grabFn('load', BALANCE)
  assert.match(balBody, /const bookId = store\.bookId/)
  assert.match(balBody, /api\.balance\(bookId, \{/)
  assert.match(balBody, /periodId\.value !== toPeriodId/)
  const genBody = grabFn('load', GENERAL)
  assert.match(genBody, /const bookId = store\.bookId/)
  assert.match(genBody, /api\.general\(bookId, \{/)
  assert.match(genBody, /subjectCode\.value !== want/)
  // 落标记用的是入口账套，不是回来时的当前账套
  assert.match(genBody, /dataBookId\.value = bookId/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
