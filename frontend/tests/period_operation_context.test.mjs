/**
 * 期末写操作返回后的上下文隔离。
 *
 * 结转损益、结账、反结账和年度结转都已在入口固定账套/期间或年度。请求
 * 返回时若用户已经切走，旧结果只能提示原上下文，不能再刷新或切换当前页。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PANEL = fs.readFileSync(
  new URL('../src/views/period/PeriodPanel.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(PANEL)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const open = PANEL.indexOf('{', PANEL.indexOf('(', match.index))
  assert.notEqual(open, -1, `${name} 没有函数体`)
  let depth = 0
  let quote = null
  for (let index = open; index < PANEL.length; index++) {
    const char = PANEL[index]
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
    if (char === '}' && --depth === 0) return PANEL.slice(match.index, index + 1)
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

async function waitUntil(predicate, message) {
  for (let attempt = 0; attempt < 40; attempt++) {
    if (predicate()) return
    await new Promise((resolve) => setImmediate(resolve))
  }
  assert.fail(message)
}

const STALE = Symbol('stale')
function makeLatest() {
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
    invalidate() { seq++ },
  }
}

function failureText(error, fallback) {
  return error?.response?.data?.detail || error?.message || fallback
}

function makeCarryPage() {
  const reply = deferred()
  const calls = {
    carry: [], loadPeriods: 0, loadCarryInfo: 0,
    successes: [], errors: [],
  }
  const store = {
    bookId: 7,
    periodId: 10,
    currentPeriod: { id: 10, code: '2026-01' },
    async loadPeriods() { calls.loadPeriods++ },
  }
  const doCarry = new Function('deps', `
    let alive = true
    const {
      store, prevBlocked, prevPeriod, carryInfo, carrying, operating, ask,
      api, loadCarryInfo, ElMessage, failureText, Switch,
    } = deps
    ${grabFn('doCarry')}
    return doCarry
  `)({
    store,
    prevBlocked: { value: false },
    prevPeriod: { value: { code: '2025-12' } },
    carryInfo: { value: { has: false, vouchers: [] } },
    carrying: { value: false },
    operating: { value: false },
    ask: async () => true,
    api: {
      carryForward(...args) {
        calls.carry.push(args)
        return reply.promise
      },
    },
    loadCarryInfo: async () => { calls.loadCarryInfo++ },
    ElMessage: {
      success: (message) => calls.successes.push(message),
      warning: (message) => calls.warnings?.push(message),
      error: (message) => calls.errors.push(message),
    },
    failureText,
    Switch: Symbol('Switch'),
  })
  return { store, doCarry, calls, reply }
}

function makeClosePage(options = {}) {
  const reply = deferred()
  const calls = {
    asks: 0, closes: [], handleErrors: [], loadPeriods: 0,
    successes: [], warnings: [], errors: [],
  }
  const store = {
    bookId: 7,
    periodId: 10,
    currentPeriod: { id: 10, code: '2026-01', version: 2 },
    async loadPeriods() { calls.loadPeriods++ },
  }
  const operating = { value: false }
  const doClose = new Function('deps', `
    let alive = true
    const {
      store, operating, voucherPeriodCheck, ask, closePeriodWithVersion,
      handlePeriodError, ElMessage, failureText, Lock,
    } = deps
    ${grabFn('doClose')}
    return doClose
  `)({
    store,
    operating,
    voucherPeriodCheck: options.check || (async () => ({ clean: true, blocking: [] })),
    ask: async () => {
      calls.asks++
      return options.ask ? options.ask() : true
    },
    closePeriodWithVersion(...args) {
      calls.closes.push(args)
      return reply.promise
    },
    handlePeriodError: async (...args) => { calls.handleErrors.push(args) },
    ElMessage: {
      success: (message) => calls.successes.push(message),
      warning: (message) => calls.warnings.push(message),
      error: (message) => calls.errors.push(message),
    },
    failureText,
    Lock: Symbol('Lock'),
  })
  return { store, operating, doClose, calls, reply }
}

function makeUnclosePage() {
  const reply = deferred()
  const calls = {
    previews: 0, asks: 0, uncloses: [], handleErrors: [], loadPeriods: 0,
    successes: [], info: [], warnings: [], errors: [],
  }
  const store = {
    bookId: 7,
    periodId: 10,
    currentPeriod: { id: 10, code: '2026-01', version: 2 },
    async loadPeriods() { calls.loadPeriods++ },
  }
  const operating = { value: false }
  const previewUnclose = new Function('deps', `
    let alive = true
    const {
      store, operating, api, ask, uncloseWithVersion, handlePeriodError,
      ElMessage, failureText, Unlock,
    } = deps
    ${grabFn('previewUnclose')}
    return previewUnclose
  `)({
    store,
    operating,
    api: {
      async unclosePreview() {
        calls.previews++
        return { periods: ['2026-01'] }
      },
    },
    ask: async () => {
      calls.asks++
      return true
    },
    uncloseWithVersion(...args) {
      calls.uncloses.push(args)
      return reply.promise
    },
    handlePeriodError: async (...args) => { calls.handleErrors.push(args) },
    ElMessage: {
      success: (message) => calls.successes.push(message),
      info: (message) => calls.info.push(message),
      warning: (message) => calls.warnings.push(message),
      error: (message) => calls.errors.push(message),
    },
    failureText,
    Unlock: Symbol('Unlock'),
  })
  return { store, operating, previewUnclose, calls, reply }
}

function makeYearEndPage() {
  const reply = deferred()
  const calls = {
    asks: 0, submit: [], loadBooks: 0, loadPeriods: 0, setYear: [],
    successes: [], warnings: [], errors: [],
  }
  const store = {
    bookId: 7,
    currentYear: 2026,
    async loadBooks() { calls.loadBooks++ },
    async loadPeriods() { calls.loadPeriods++ },
    setYear(year) { calls.setYear.push(year) },
  }
  const operating = { value: false }
  const yearEnding = { value: false }
  const savingProfit = { value: false }
  const savingRetained = { value: false }
  const doYearEnd = new Function('deps', `
    let alive = true
    const {
      store, operating, savingProfit, savingRetained, yearEnding, ask,
      submitYearEnd, ElMessage, failureText, fmt, Calendar,
    } = deps
    ${grabFn('doYearEnd')}
    return doYearEnd
  `)({
    store,
    operating,
    savingProfit,
    savingRetained,
    yearEnding,
    ask: async () => {
      calls.asks++
      return true
    },
    submitYearEnd(...args) {
      calls.submit.push(args)
      return reply.promise
    },
    ElMessage: {
      success: (message) => calls.successes.push(message),
      warning: (message) => calls.warnings.push(message),
      error: (message) => calls.errors.push(message),
    },
    failureText,
    fmt: String,
    Calendar: Symbol('Calendar'),
  })
  return { store, operating, yearEnding, doYearEnd, calls, reply }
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

console.log('== 结转信息读取 ==')

await test('结转信息同期间乱序，旧响应或旧失败不覆盖新结果', async () => {
  const first = deferred()
  const second = deferred()
  let call = 0
  const latest = makeLatest()
  const store = { bookId: 7, periodId: 10, currentPeriod: { id: 10 } }
  const carryInfo = { value: { marker: 'old' } }
  const loadCarryInfo = new Function('deps', `
    const {
      store, carryInfo, api, EMPTY_CARRY,
      runCarryInfo, isCarryInfoStale, invalidateCarryInfo,
    } = deps
    ${grabFn('loadCarryInfo')}
    return loadCarryInfo
  `)({
    store,
    carryInfo,
    EMPTY_CARRY: { has: false, vouchers: [] },
    api: {
      carryForwardInfo: () => (call++ === 0 ? first.promise : second.promise),
    },
    runCarryInfo: latest.run,
    isCarryInfoStale: latest.isStale,
    invalidateCarryInfo: latest.invalidate,
  })

  const oldRun = loadCarryInfo()
  const newRun = loadCarryInfo()
  second.resolve({ marker: 'new' })
  await newRun
  first.reject(new Error('old failure'))
  await oldRun

  assert.deepEqual(carryInfo.value, { marker: 'new' })
})

console.log('\n== 结转损益 ==')

await test('结转响应前端切换期间，不抢当前页并显示原账套结果', async () => {
  const page = makeCarryPage()
  const running = page.doCarry()
  await waitUntil(() => page.calls.carry.length === 1, '没有发出结转请求')
  page.store.periodId = 11
  page.reply.resolve({ replaced: false, vouchers: ['记-19'] })
  await running

  assert.equal(page.calls.loadPeriods, 0)
  assert.equal(page.calls.loadCarryInfo, 0)
  assert.match(page.calls.successes.join('\n'), /原账套 2026-01 已结转：记-19/)
  assert.equal(page.store.periodId, 11)
})

await test('结转失败时已切账套，错误按原账套提示且不刷新新页', async () => {
  const page = makeCarryPage()
  const running = page.doCarry()
  await waitUntil(() => page.calls.carry.length === 1, '没有发出结转请求')
  page.store.bookId = 8
  page.reply.reject({ response: { data: { detail: '结转冲突' } } })
  await running

  assert.deepEqual(page.calls.errors, ['原账套结转失败：结转冲突'])
  assert.equal(page.calls.loadPeriods, 0)
})

console.log('\n== 结账 ==')

await test('结账响应前切期间，不刷新期间列表且提示原账套', async () => {
  const page = makeClosePage()
  const running = page.doClose()
  await waitUntil(() => page.calls.closes.length === 1, '没有发出结账请求')
  page.store.periodId = 11
  page.reply.resolve({ auto_closed_periods: ['2026-02'], auto_posted: 2 })
  await running

  assert.equal(page.calls.loadPeriods, 0)
  assert.match(page.calls.successes.join('\n'), /原账套的 2026-01 已结账/)
  assert.equal(page.operating.value, false)
})

await test('结账失败时已切账套，不调用期间错误处理也不刷新新页', async () => {
  const page = makeClosePage()
  const running = page.doClose()
  await waitUntil(() => page.calls.closes.length === 1, '没有发出结账请求')
  page.store.bookId = 8
  page.reply.reject({ response: { data: { detail: '版本已过期' } } })
  await running

  assert.equal(page.calls.handleErrors.length, 0)
  assert.equal(page.calls.loadPeriods, 0)
  assert.deepEqual(page.calls.errors, ['原账套结账失败：版本已过期'])
  assert.equal(page.operating.value, false)
})

await test('结账前体检失败时若已切上下文，不再弹确认或提交', async () => {
  const check = deferred()
  let checkCalled = 0
  const page = makeClosePage({
    check: () => {
      checkCalled++
      return check.promise
    },
  })
  const running = page.doClose()
  await waitUntil(() => checkCalled === 1, '没有开始凭证体检')
  page.store.periodId = 11
  check.reject(new Error('体检失败'))
  await running

  assert.equal(page.calls.asks, 0)
  assert.equal(page.calls.closes.length, 0)
  assert.equal(page.operating.value, false)
})

console.log('\n== 批量反结账 ==')

await test('反结账响应前切期间，不刷新新页并提示原账套', async () => {
  const page = makeUnclosePage()
  const running = page.previewUnclose()
  await waitUntil(() => page.calls.uncloses.length === 1, '没有发出反结账请求')
  page.store.periodId = 11
  page.reply.resolve({ periods: ['2026-01'], unposted_vouchers: 3 })
  await running

  assert.equal(page.calls.loadPeriods, 0)
  assert.match(page.calls.successes.join('\n'), /原账套已解锁 1 个期间，3 张凭证转未记账/)
  assert.equal(page.operating.value, false)
})

await test('反结账失败时已切账套，不刷新新页也不走新页错误处理', async () => {
  const page = makeUnclosePage()
  const running = page.previewUnclose()
  await waitUntil(() => page.calls.uncloses.length === 1, '没有发出反结账请求')
  page.store.bookId = 8
  page.reply.reject({ response: { data: { detail: '反结账冲突' } } })
  await running

  assert.equal(page.calls.handleErrors.length, 0)
  assert.equal(page.calls.loadPeriods, 0)
  assert.deepEqual(page.calls.errors, ['原账套反结账失败：反结账冲突'])
  assert.equal(page.operating.value, false)
})

console.log('\n== 年度结转 ==')

await test('年度结转响应前切年度，不刷新列表也不切年', async () => {
  const page = makeYearEndPage()
  const running = page.doYearEnd()
  await waitUntil(() => page.calls.submit.length === 1, '没有提交年度结转')
  page.store.currentYear = 2027
  page.reply.resolve({
    new_year: 2027, first_period: '2027-01', carried_subjects: 3,
    uncarried_profit: [], renumbered: [],
  })
  await running

  assert.equal(page.calls.loadBooks, 0)
  assert.equal(page.calls.loadPeriods, 0)
  assert.deepEqual(page.calls.setYear, [])
  assert.match(page.calls.successes.join('\n'), /原账套的 2026 年已结转到 2027 年/)
  assert.equal(page.operating.value, false)
  assert.equal(page.yearEnding.value, false)
})

await test('年度结转失败时已切账套，按原账套提示并释放状态', async () => {
  const page = makeYearEndPage()
  const running = page.doYearEnd()
  await waitUntil(() => page.calls.submit.length === 1, '没有提交年度结转')
  page.store.bookId = 8
  page.reply.reject({ response: { data: { detail: '年度结转冲突' } } })
  await running

  assert.deepEqual(page.calls.errors, ['原账套年度结转失败：年度结转冲突'])
  assert.equal(page.calls.loadBooks, 0)
  assert.equal(page.operating.value, false)
})

await test('科目改名确认期间切年度，不再重提年度结转', async () => {
  let apiCalls = 0
  const confirm = deferred()
  const store = { bookId: 7, currentYear: 2026 }
  const submitYearEnd = new Function('deps', `
    let alive = true
    const { store, api, askSubjectChanges } = deps
    ${grabFn('submitYearEnd')}
    return submitYearEnd
  `)({
    store,
    api: {
      yearEnd() {
        apiCalls++
        return Promise.reject({
          response: {
            data: {
              requires_confirmation: true,
              subject_changes: [{ code: '1002', new_name: '新名字' }],
            },
          },
        })
      },
    },
    askSubjectChanges: () => confirm.promise,
  })

  const running = submitYearEnd(2026, 7)
  await waitUntil(() => apiCalls === 1, '没有发出第一次年度结转')
  store.currentYear = 2027
  confirm.resolve(true)

  assert.equal(await running, null)
  assert.equal(apiCalls, 1)
})

await test('期间写操作与结转读取都有上下文守卫和原账套提示', () => {
  assert.match(PANEL, /useLatestLoad\('period\/carry-info'\)/)
  assert.match(PANEL, /isCarryInfoStale\(r\)/)
  for (const name of ['doCarry', 'doClose', 'previewUnclose', 'doYearEnd']) {
    const source = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\([\\s\\S]*?\\n}`).exec(PANEL)
    assert.ok(source, `找不到 ${name}`)
    assert.match(source[0], /原账套/)
  }
  assert.match(PANEL, /if \(store\.currentYear !== from\) return null/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
