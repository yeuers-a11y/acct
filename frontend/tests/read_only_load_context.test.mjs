/**
 * 只读加载页的账套（与月份）快照：审计日志与工作台。
 *
 * 两页都已接 useLatestLoad 的代次守卫，但入口直接读 store.bookId：
 * 在途切账套、或工作台切月份/年份时，旧响应回来仍会落进当前页面——
 * 代次只挡「同一实例连点」的先后，挡不住「条件已变但没有新一趟」的那一趟。
 * 与科目树/报表列表同一口径：入口固定账套（工作台再加年度与月份），
 * 回来时逐项核对才落页。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const AUDIT = fs.readFileSync(
  new URL('../src/views/system/AuditLog.vue', import.meta.url), 'utf8')
const DASH = fs.readFileSync(
  new URL('../src/views/dashboard/DashboardView.vue', import.meta.url), 'utf8')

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

/** 复刻 useLatestLoad 的代次口径：只有最新一趟认账，过期回 STALE。 */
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

console.log('== 审计日志账套快照 ==')

function makeAuditHarness(handlers = {}) {
  const calls = { logs: [] }
  const state = {
    logs: { value: [{ id: 'prev' }] },
    store: { bookId: 7 },
    api: {
      auditLogs(bookId, limit) {
        calls.logs.push([bookId, limit])
        return (handlers.auditLogs || (async () => [{ id: 'fresh' }]))(bookId, limit)
      },
    },
  }
  const latest = makeLatestLoad()
  const load = new Function('deps', `
    const { store, logs, api, run, isStale } = deps
    ${grabFn('load', AUDIT)}
    return load
  `)({ ...state, run: latest.run, isStale: latest.isStale })
  return { ...state, calls, load }
}

await test('审计日志在途切账套后，旧日志不落进新账套表格', async () => {
  const gate = deferred()
  const page = makeAuditHarness({ auditLogs: () => gate.promise })
  const running = page.load()
  page.store.bookId = 8
  gate.resolve([{ id: 'old-book' }])
  await running
  assert.deepEqual(page.logs.value, [{ id: 'prev' }])
  assert.deepEqual(page.calls.logs, [[7, 200]])
})

await test('审计日志上下文未变时照常回填，失败保留旧表', async () => {
  const page = makeAuditHarness()
  await page.load()
  assert.deepEqual(page.logs.value, [{ id: 'fresh' }])

  const failed = makeAuditHarness({
    auditLogs: async () => { throw new Error('500') },
  })
  await failed.load()
  assert.deepEqual(failed.logs.value, [{ id: 'prev' }])
})

console.log('')
console.log('== 工作台账套/年份/月份快照 ==')

function makeDashHarness(handlers = {}) {
  const calls = { overviews: [] }
  const state = {
    data: { value: { marker: 'prev' } },
    store: { bookId: 7, currentYear: 2026 },
    periodCode: { value: '2026-03' },
    api: {
      overview(bookId, params) {
        calls.overviews.push([bookId, params])
        return (handlers.overview || (async () => ({ marker: 'fresh' })))(bookId, params)
      },
    },
  }
  const latest = makeLatestLoad()
  const load = new Function('deps', `
    const { store, data, periodCode, api, run, isStale } = deps
    ${grabFn('load', DASH)}
    return load
  `)({ ...state, run: latest.run, isStale: latest.isStale })
  return { ...state, calls, load }
}

await test('工作台在途切账套后，旧概览不落页', async () => {
  const gate = deferred()
  const page = makeDashHarness({ overview: () => gate.promise })
  const running = page.load()
  page.store.bookId = 8
  gate.resolve({ marker: 'old-book' })
  await running
  assert.deepEqual(page.data.value, { marker: 'prev' })
  assert.equal(page.calls.overviews[0][0], 7)
})

await test('工作台在途切月份或切年份后，旧概览不落页', async () => {
  const gateA = deferred()
  const byMonth = makeDashHarness({ overview: () => gateA.promise })
  const runA = byMonth.load()
  byMonth.periodCode.value = '2026-04'
  gateA.resolve({ marker: 'march' })
  await runA
  assert.deepEqual(byMonth.data.value, { marker: 'prev' })

  const gateB = deferred()
  const byYear = makeDashHarness({ overview: () => gateB.promise })
  const runB = byYear.load()
  byYear.store.currentYear = 2027
  gateB.resolve({ marker: 'y2026' })
  await runB
  assert.deepEqual(byYear.data.value, { marker: 'prev' })
})

await test('工作台上下文未变时照常回填，请求带入口的年度与月份', async () => {
  const page = makeDashHarness()
  await page.load()
  assert.deepEqual(page.data.value, { marker: 'fresh' })
  assert.deepEqual(page.calls.overviews, [[7, { year: 2026, period: '2026-03' }]])
})

console.log('')
console.log('== 源码契约 ==')

await test('两页入口固定账套，工作台再固定年度与月份', () => {
  const auditBody = grabFn('load', AUDIT)
  assert.match(auditBody, /const bookId = store\.bookId/)
  assert.match(auditBody, /api\.auditLogs\(bookId, 200\)/)
  assert.match(auditBody, /store\.bookId !== bookId/)
  const dashBody = grabFn('load', DASH)
  assert.match(dashBody, /const bookId = store\.bookId/)
  assert.match(dashBody, /const year = store\.currentYear/)
  assert.match(dashBody, /const period = periodCode\.value/)
  assert.match(dashBody, /api\.overview\(bookId, \{/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
