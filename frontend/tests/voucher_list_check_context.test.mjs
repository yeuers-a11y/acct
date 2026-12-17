/**
 * 凭证列表断号体检的账套/期间上下文与独立代次。
 *
 * 体检固定查顶栏期间、不跟筛选走，与主列表是两趟查询：主列表的代次守卫
 * 管不着它。此前体检直接读 store.bookId/periodId 并裸写 check，顶栏连点
 * 时旧体检后回会把新期间的断号提示盖掉，切账套后旧失败还会清新体检。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/voucher/VoucherList.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(PAGE)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const open = PAGE.indexOf('{', PAGE.indexOf('(', match.index))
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

/** 复刻 useLatestLoad 的代次口径：只有最新一趟认账，过期回 STALE。 */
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
  return {
    run,
    isStale: (value) => value === STALE,
    invalidate: () => { seq++ },
  }
}

function makeHarness(handlers = {}) {
  const calls = { checks: [] }
  const state = {
    check: { value: null },
    store: { bookId: 7, periodId: 101, canWrite: true },
    api: {
      voucherPeriodCheck(bookId, periodId) {
        calls.checks.push([bookId, periodId])
        return (handlers.check || (async () => ({ period: '2026-01', gaps: [] })))(bookId, periodId)
      },
    },
  }
  const latest = makeLatestLoad()
  const deps = {
    ...state,
    runCheck: latest.run,
    isCheckStale: latest.isStale,
    invalidateCheck: latest.invalidate,
  }
  const loadCheck = new Function('deps', `
    const { check, store, api, runCheck, isCheckStale, invalidateCheck } = deps
    ${grabFn('loadCheck')}
    return loadCheck
  `)(deps)
  return { ...deps, calls, loadCheck }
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

console.log('== 凭证列表体检上下文 ==')

await test('同期间连点体检时，先发后到的旧响应不能覆盖新结果', async () => {
  const oldReply = deferred()
  const newReply = deferred()
  let call = 0
  const page = makeHarness({
    check: () => (call++ === 0 ? oldReply.promise : newReply.promise),
  })
  const oldRun = page.loadCheck()
  const newRun = page.loadCheck()
  assert.deepEqual(page.calls.checks, [[7, 101], [7, 101]])
  newReply.resolve({ period: '2026-01', gaps: ['0002'] })
  await newRun
  oldReply.resolve({ period: '2026-01', gaps: [] })
  await oldRun
  assert.deepEqual(page.check.value.gaps, ['0002'])
})

await test('体检在途切换期间后，旧响应不落页也不被误认成新期间结果', async () => {
  const gate = deferred()
  const page = makeHarness({ check: () => gate.promise })
  const running = page.loadCheck()
  page.store.periodId = 102
  gate.resolve({ period: '2026-01', gaps: ['0003'] })
  await running
  assert.equal(page.check.value, null)
})

await test('体检在途切换账套后，旧失败不清空新账套已回填的体检', async () => {
  const oldReply = deferred()
  const page = makeHarness({
    check: (bookId) => (bookId === 7
      ? oldReply.promise
      : Promise.resolve({ period: '2026-01', gaps: ['0005'] })),
  })
  const oldRun = page.loadCheck()
  page.store.bookId = 8
  await page.loadCheck()
  assert.deepEqual(page.check.value.gaps, ['0005'])
  oldReply.reject(new Error('old book failed'))
  await oldRun
  assert.deepEqual(page.check.value.gaps, ['0005'])
})

await test('无期间或只读时不发体检请求，并作废在途旧体检', async () => {
  const gate = deferred()
  const page = makeHarness({ check: () => gate.promise })
  const running = page.loadCheck()
  page.store.periodId = 0
  await page.loadCheck()
  assert.equal(page.check.value, null)
  gate.resolve({ period: '2026-01', gaps: ['0009'] })
  await running
  assert.equal(page.check.value, null)
  assert.equal(page.calls.checks.length, 1)

  const readonly = makeHarness()
  readonly.store.canWrite = false
  await readonly.loadCheck()
  assert.equal(readonly.calls.checks.length, 0)
  assert.equal(readonly.check.value, null)
})

await test('当前上下文的体检失败仍清空提示，成功后照常回填', async () => {
  const failed = makeHarness({
    check: async () => { throw new Error('500') },
  })
  failed.check.value = { period: '2026-01', gaps: ['old'] }
  await failed.loadCheck()
  assert.equal(failed.check.value, null)

  const ok = makeHarness({
    check: async () => ({ period: '2026-01', gaps: ['0002'], time_out_of_order: [] }),
  })
  await ok.loadCheck()
  assert.deepEqual(ok.calls.checks, [[7, 101]])
  assert.deepEqual(ok.check.value.gaps, ['0002'])
})

console.log('')
console.log('== 接入点源码契约 ==')

await test('体检走独立守卫槽位并固定入口账套与期间', () => {
  assert.match(PAGE, /useLatestLoad\('voucher\/list-check'\)/)
  assert.match(PAGE, /const bookId = store\.bookId[\s\S]{0,120}?const periodId = store\.periodId/)
  assert.match(PAGE, /api\.voucherPeriodCheck\(bookId, periodId\)/)
  assert.match(PAGE, /isCheckStale\(r\) \|\| store\.bookId !== bookId \|\| store\.periodId !== periodId/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
