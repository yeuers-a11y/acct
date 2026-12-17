import assert from 'node:assert/strict'
import fs from 'node:fs'

const PANEL = fs.readFileSync(
  new URL('../src/views/period/PeriodPanel.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(PANEL)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const open = PANEL.indexOf('{', PANEL.indexOf('(', match.index))
  let depth = 0
  let quote = null
  for (let index = open; index < PANEL.length; index++) {
    const char = PANEL[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue }
    if (char === '{') depth++
    else if (char === '}' && --depth === 0) return PANEL.slice(match.index, index + 1)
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

function messages(calls) {
  return {
    success: (message) => calls.successes.push(message),
    info: (message) => calls.info.push(message),
    warning: (message) => calls.warnings.push(message),
    error: (message) => calls.errors.push(message),
  }
}

function makeCarryPage() {
  const post = deferred()
  const calls = { successes: [], info: [], warnings: [], errors: [], periods: 0, infoLoads: 0 }
  const store = {
    bookId: 7,
    periodId: 10,
    currentPeriod: { id: 10, code: '2026-01' },
    async loadPeriods() { calls.periods += 1 },
  }
  const functions = new Function('deps', `
    let alive = true
    const {
      store, prevBlocked, prevPeriod, carryInfo, carrying, operating, ask,
      api, loadCarryInfo, ElMessage, failureText, Switch,
    } = deps
    ${grabFn('doCarry')}
    return { doCarry, unmount() { alive = false } }
  `)({
    store,
    prevBlocked: { value: false },
    prevPeriod: { value: null },
    carryInfo: { value: { has: false, vouchers: [] } },
    carrying: { value: false },
    operating: { value: false },
    ask: async () => true,
    api: { carryForward: () => post.promise },
    loadCarryInfo: async () => { calls.infoLoads += 1 },
    ElMessage: messages(calls),
    failureText: (error, fallback) => error?.message || fallback,
    Switch: Symbol('Switch'),
  })
  return { ...functions, store, post, calls }
}

function makeClosePage() {
  const post = deferred()
  const calls = { successes: [], info: [], warnings: [], errors: [], periods: 0, handled: 0 }
  const store = {
    bookId: 7,
    periodId: 10,
    currentPeriod: { id: 10, code: '2026-01', version: 2 },
    async loadPeriods() { calls.periods += 1 },
  }
  const functions = new Function('deps', `
    let alive = true
    const {
      store, operating, voucherPeriodCheck, ask, closePeriodWithVersion,
      handlePeriodError, ElMessage, failureText, Lock,
    } = deps
    ${grabFn('doClose')}
    return { doClose, unmount() { alive = false } }
  `)({
    store,
    operating: { value: false },
    voucherPeriodCheck: async () => ({ clean: true, blocking: [] }),
    ask: async () => true,
    closePeriodWithVersion: () => post.promise,
    handlePeriodError: async () => { calls.handled += 1 },
    ElMessage: messages(calls),
    failureText: (error, fallback) => error?.message || fallback,
    Lock: Symbol('Lock'),
  })
  return { ...functions, store, post, calls }
}

function makeUnclosePage() {
  const post = deferred()
  const calls = { successes: [], info: [], warnings: [], errors: [], periods: 0, handled: 0 }
  const store = {
    bookId: 7,
    periodId: 10,
    currentPeriod: { id: 10, code: '2026-01', version: 2 },
    async loadPeriods() { calls.periods += 1 },
  }
  const functions = new Function('deps', `
    let alive = true
    const {
      store, operating, api, ask, uncloseWithVersion, handlePeriodError,
      ElMessage, failureText, Unlock,
    } = deps
    ${grabFn('previewUnclose')}
    return { previewUnclose, unmount() { alive = false } }
  `)({
    store,
    operating: { value: false },
    api: { unclosePreview: async () => ({ periods: ['2026-01'] }) },
    ask: async () => true,
    uncloseWithVersion: () => post.promise,
    handlePeriodError: async () => { calls.handled += 1 },
    ElMessage: messages(calls),
    failureText: (error, fallback) => error?.message || fallback,
    Unlock: Symbol('Unlock'),
  })
  return { ...functions, store, post, calls }
}

function makeYearEndPage() {
  const post = deferred()
  const calls = { successes: [], info: [], warnings: [], errors: [], books: 0, periods: 0, years: [] }
  const store = {
    bookId: 7,
    currentYear: 2026,
    async loadBooks() { calls.books += 1 },
    async loadPeriods() { calls.periods += 1 },
    setYear(year) { calls.years.push(year) },
  }
  const functions = new Function('deps', `
    let alive = true
    const {
      store, operating, savingProfit, savingRetained, yearEnding, ask,
      submitYearEnd, ElMessage, failureText, fmt, Calendar,
    } = deps
    ${grabFn('doYearEnd')}
    return { doYearEnd, unmount() { alive = false } }
  `)({
    store,
    operating: { value: false },
    savingProfit: { value: false },
    savingRetained: { value: false },
    yearEnding: { value: false },
    ask: async () => true,
    submitYearEnd: () => post.promise,
    ElMessage: messages(calls),
    failureText: (error, fallback) => error?.message || fallback,
    fmt: String,
    Calendar: Symbol('Calendar'),
  })
  return { ...functions, store, post, calls }
}

function makeSubjectPage(kind) {
  const post = deferred()
  const calls = { successes: [], info: [], warnings: [], errors: [] }
  const cap = kind === 'profit' ? 'Profit' : 'Retained'
  const store = kind === 'profit'
    ? { bookId: 7, currentPeriod: { year: 2026 } }
    : { bookId: 7, currentYear: 2026 }
  const value = { value: { setting_code: '' } }
  const formCode = { value: '__auto__' }
  const asked = { value: false }
  const saving = { value: false }
  const functions = new Function('deps', `
    let alive = true
    const {
      store, ${kind}, ${kind}FormCode, ${kind}Asked, operating,
      saving${cap}, api, ElMessage, failureText, AUTO,
    } = deps
    ${grabFn(`on${cap}Change`)}
    return { change: on${cap}Change, unmount() { alive = false } }
  `)({
    store,
    [kind]: value,
    [`${kind}FormCode`]: formCode,
    [`${kind}Asked`]: asked,
    operating: { value: false },
    [`saving${cap}`]: saving,
    api: kind === 'profit'
      ? { setProfitSubject: () => post.promise }
      : { setRetainedSubject: () => post.promise },
    ElMessage: messages(calls),
    failureText: (error, fallback) => error?.message || fallback,
    AUTO: '__auto__',
  })
  return { ...functions, store, post, calls, value, formCode, asked, saving }
}

let pass = 0
let fail = 0
async function test(name, fn) {
  try {
    await fn()
    console.log('  OK   ' + name)
    pass++
  } catch (error) {
    console.log('  FAIL ' + name + '\n       ' + String(error.message).split('\n')[0])
    fail++
  }
}

console.log('== 期末页：离页后的写操作回写与提示 ==')

await test('结转完成时已离页：不刷新旧页、不弹成功提示', async () => {
  const page = makeCarryPage()
  const running = page.doCarry()
  await new Promise((resolve) => setImmediate(resolve))
  page.unmount()
  page.post.resolve({ replaced: false, vouchers: ['记-1'] })
  await running

  assert.equal(page.calls.periods, 0)
  assert.equal(page.calls.infoLoads, 0)
  assert.deepEqual(page.calls.successes, [])
  assert.deepEqual(page.calls.warnings, [])
})

await test('结账完成时已离页：不刷新期间、不弹成功提示', async () => {
  const page = makeClosePage()
  const running = page.doClose()
  await new Promise((resolve) => setImmediate(resolve))
  page.unmount()
  page.post.resolve({ auto_closed_periods: [], auto_posted: 0 })
  await running

  assert.equal(page.calls.periods, 0)
  assert.deepEqual(page.calls.successes, [])
  assert.deepEqual(page.calls.warnings, [])
})

await test('批量反结账完成时已离页：不刷新期间、不弹成功提示', async () => {
  const page = makeUnclosePage()
  const running = page.previewUnclose()
  await new Promise((resolve) => setImmediate(resolve))
  page.unmount()
  page.post.resolve({ periods: ['2026-01'], unposted_vouchers: 2 })
  await running

  assert.equal(page.calls.periods, 0)
  assert.deepEqual(page.calls.successes, [])
  assert.deepEqual(page.calls.warnings, [])
})

await test('年度结转完成时已离页：不刷新账套、不切年度、不弹成功提示', async () => {
  const page = makeYearEndPage()
  const running = page.doYearEnd()
  await new Promise((resolve) => setImmediate(resolve))
  page.unmount()
  page.post.resolve({
    new_year: 2027, first_period: '2027-01', carried_subjects: 20,
  })
  await running

  assert.equal(page.calls.books, 0)
  assert.equal(page.calls.periods, 0)
  assert.deepEqual(page.calls.years, [])
  assert.deepEqual(page.calls.successes, [])
})

await test('本年利润科目晚回时已离页：不回填选择、不弹成功提示', async () => {
  const page = makeSubjectPage('profit')
  const running = page.change('4103')
  page.unmount()
  page.post.resolve({ source: 'setting', setting_code: '4103' })
  await running

  assert.equal(page.value.value.setting_code, '')
  assert.equal(page.formCode.value, '__auto__')
  assert.equal(page.asked.value, false)
  assert.deepEqual(page.calls.successes, [])
})

await test('未分配利润科目晚回时已离页：不回填选择、不弹成功提示', async () => {
  const page = makeSubjectPage('retained')
  const running = page.change('410415')
  page.unmount()
  page.post.resolve({ source: 'setting', setting_code: '410415' })
  await running

  assert.equal(page.value.value.setting_code, '')
  assert.equal(page.formCode.value, '__auto__')
  assert.equal(page.asked.value, false)
  assert.deepEqual(page.calls.successes, [])
})

await test('卸载钩子标记失活', () => {
  const unmount = PANEL.match(/onBeforeUnmount\(\(\) => \{[\s\S]*?\n\}\)/)
  assert.ok(unmount, '找不到期末页的卸载钩子')
  assert.match(unmount[0], /alive = false/)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  period_panel_unmount_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
