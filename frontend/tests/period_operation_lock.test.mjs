/**
 * 期末页四类写操作共用同一块确认弹窗与写入锁。
 *
 * 入口防重必须发生在第一个 await 之前：结账前的凭证体检、反结账影响范围
 * 预览和年度结转确认都在等待接口或用户，旧实现此时再点另一个入口会覆盖
 * 共享确认框的 resolver，或在请求在途时穿插第二条期间写请求。
 */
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
  const promise = new Promise((done) => { resolve = done })
  return { promise, resolve }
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

function makeStack() {
  const store = {
    bookId: 1,
    periodId: 10,
    currentYear: 2026,
    currentPeriod: { id: 10, code: '2026-01', version: 3 },
    loadPeriods: async () => {},
    setYear() {},
  }
  const operating = { value: false }
  const carrying = { value: false }
  const yearEnding = { value: false }
  const savingProfit = { value: false }
  const savingRetained = { value: false }
  const calls = { check: 0, preview: 0, close: 0, unclose: 0, yearEnd: 0 }
  const functions = new Function('deps', `
    let alive = true
    const {
      store, operating, carrying, yearEnding, savingProfit, savingRetained,
      prevBlocked, prevPeriod, carryInfo,
      ask, voucherPeriodCheck, closePeriodWithVersion, uncloseWithVersion,
      handlePeriodError, submitYearEnd, api, loadCarryInfo, ElMessage, failureText,
      fmt, Switch, Lock, Calendar, Unlock,
    } = deps
    ${['doCarry', 'doClose', 'previewUnclose', 'doYearEnd']
    .map((name) => grabFn(name)).join('\n')}
    return { doCarry, doClose, previewUnclose, doYearEnd }
  `)({
    store,
    operating,
    carrying,
    yearEnding,
    savingProfit,
    savingRetained,
    prevBlocked: { value: false },
    prevPeriod: { value: { code: '2025-12' } },
    carryInfo: { value: { has: false, vouchers: [] } },
    ask: async () => false,
    voucherPeriodCheck: async () => ({ clean: true, blocking: [] }),
    closePeriodWithVersion: async () => {
      calls.close++
      return { auto_closed_periods: [], auto_posted: 0 }
    },
    uncloseWithVersion: async () => {
      calls.unclose++
      return { periods: [], unposted_vouchers: 0 }
    },
    handlePeriodError: async () => {},
    submitYearEnd: async () => {
      calls.yearEnd++
      return null
    },
    api: {
      carryForward: async () => { throw new Error('不应提交') },
      unclosePreview: async () => {
        calls.preview++
        throw new Error('不应请求')
      },
    },
    loadCarryInfo: async () => {},
    ElMessage: { info() {}, warning() {}, error() {}, success() {} },
    failureText: (_error, fallback) => fallback,
    fmt: String,
    Switch: Symbol('Switch'),
    Lock: Symbol('Lock'),
    Calendar: Symbol('Calendar'),
    Unlock: Symbol('Unlock'),
  })
  return {
    store, operating, carrying, yearEnding, savingProfit, savingRetained,
    calls, functions, ask: null,
  }
}

console.log('== 入口锁在第一个 await 之前生效 ==')

await test('结账体检在途时连点只体检一次，取消确认后释放锁', async () => {
  const stack = makeStack()
  const check = deferred()
  let asks = 0
  const doClose = new Function('deps', `
    let alive = true
    const {
      store, operating, voucherPeriodCheck, ask, closePeriodWithVersion,
      handlePeriodError, ElMessage, Lock,
    } = deps
    ${grabFn('doClose')}
    return doClose
  `)({
    store: stack.store,
    operating: stack.operating,
    voucherPeriodCheck: () => {
      stack.calls.check++
      return check.promise
    },
    ask: async () => {
      asks++
      return false
    },
    closePeriodWithVersion: async () => {
      stack.calls.close++
      return {}
    },
    handlePeriodError: async () => {},
    ElMessage: { warning() {}, error() {}, success() {} },
    Lock: Symbol('Lock'),
  })

  const first = doClose()
  const second = doClose()
  assert.equal(stack.calls.check, 1)
  assert.equal(stack.operating.value, true)
  check.resolve({ clean: true, blocking: [] })
  await Promise.all([first, second])

  assert.equal(asks, 1)
  assert.equal(stack.calls.close, 0)
  assert.equal(stack.operating.value, false)
})

await test('反结账范围预览在途时连点只请求一次', async () => {
  const stack = makeStack()
  const preview = deferred()
  const previewUnclose = new Function('deps', `
    let alive = true
    const {
      store, operating, api, ask, uncloseWithVersion, handlePeriodError,
      ElMessage, Unlock,
    } = deps
    ${grabFn('previewUnclose')}
    return previewUnclose
  `)({
    store: stack.store,
    operating: stack.operating,
    api: {
      unclosePreview: () => {
        stack.calls.preview++
        return preview.promise
      },
    },
    ask: async () => false,
    uncloseWithVersion: async () => {
      stack.calls.unclose++
      return {}
    },
    handlePeriodError: async () => {},
    ElMessage: { warning() {}, info() {}, success() {} },
    Unlock: Symbol('Unlock'),
  })

  const first = previewUnclose()
  const second = previewUnclose()
  assert.equal(stack.calls.preview, 1)
  preview.resolve({ periods: [] })
  await Promise.all([first, second])

  assert.equal(stack.calls.unclose, 0)
  assert.equal(stack.operating.value, false)
})

await test('年度结转确认框打开时连点不会开启第二个确认会话', async () => {
  const stack = makeStack()
  const answer = deferred()
  let asks = 0
  const doYearEnd = new Function('deps', `
    let alive = true
    const {
      store, operating, savingProfit, savingRetained, yearEnding, ask,
      submitYearEnd, ElMessage, failureText, fmt, Calendar,
    } = deps
    ${grabFn('doYearEnd')}
    return doYearEnd
  `)({
    store: stack.store,
    operating: stack.operating,
    savingProfit: stack.savingProfit,
    savingRetained: stack.savingRetained,
    yearEnding: stack.yearEnding,
    ask: () => {
      asks++
      return answer.promise
    },
    submitYearEnd: async () => {
      stack.calls.yearEnd++
      return null
    },
    ElMessage: { warning() {}, error() {}, success() {} },
    failureText: (_error, fallback) => fallback,
    fmt: String,
    Calendar: Symbol('Calendar'),
  })

  const first = doYearEnd()
  const second = doYearEnd()
  assert.equal(asks, 1)
  assert.equal(stack.operating.value, true)
  answer.resolve(false)
  await Promise.all([first, second])

  assert.equal(stack.calls.yearEnd, 0)
  assert.equal(stack.yearEnding.value, false)
  assert.equal(stack.operating.value, false)
})

await test('任一目的科目设定在途时，年度结转入口不得开始', async () => {
  for (const busyName of ['savingProfit', 'savingRetained']) {
    const stack = makeStack()
    const flags = {
      savingProfit: { value: busyName === 'savingProfit' },
      savingRetained: { value: busyName === 'savingRetained' },
    }
    const calls = { ask: 0, submit: 0 }
    const doYearEnd = new Function('deps', `
      let alive = true
      const {
        store, operating, savingProfit, savingRetained, yearEnding,
        ask, submitYearEnd, ElMessage, failureText, fmt, Calendar,
      } = deps
      ${grabFn('doYearEnd')}
      return doYearEnd
    `)({
      store: stack.store,
      operating: stack.operating,
      savingProfit: flags.savingProfit,
      savingRetained: flags.savingRetained,
      yearEnding: stack.yearEnding,
      ask: () => {
        calls.ask++
        return Promise.resolve(false)
      },
      submitYearEnd: () => {
        calls.submit++
        return Promise.resolve(null)
      },
      ElMessage: { warning() {}, error() {}, success() {} },
      failureText: (_error, fallback) => fallback,
      fmt: String,
      Calendar: Symbol('Calendar'),
    })

    await doYearEnd()
    assert.equal(calls.ask, 0, `${busyName} 在途时仍打开了年度结转确认`)
    assert.equal(calls.submit, 0, `${busyName} 在途时仍提交了年度结转`)
    assert.equal(stack.operating.value, false)
  }

  const at = PANEL.indexOf('@click="doYearEnd"')
  const button = PANEL.slice(PANEL.lastIndexOf('<el-button', at), at)
  assert.match(button, /savingProfit/)
  assert.match(button, /savingRetained/)
})

await test('四类入口按钮与目的科目下拉在期间操作期间统一禁用', () => {
  for (const action of ['doCarry', 'doClose', 'previewUnclose', 'doYearEnd']) {
    const at = PANEL.indexOf(`@click="${action}"`)
    assert.ok(at > 0, `找不到 ${action} 的按钮`)
    const button = PANEL.slice(PANEL.lastIndexOf('<el-button', at), at)
    assert.match(button, /operating/, `${action} 按钮没有受统一写入锁保护`)
  }
  assert.match(PANEL, /:disabled="!store\.canWrite \|\| operating \|\| savingProfit"[\s\S]{0,180}@change="onProfitChange"/)
  assert.match(PANEL, /:disabled="!store\.canWrite \|\| operating \|\| savingRetained"[\s\S]{0,180}@change="onRetainedChange"/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
