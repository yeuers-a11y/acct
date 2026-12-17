/**
 * 批量打印入口的点击快照、防重与账套隔离。
 *
 * 打印范围必须固定为用户点击那一刻的勾选；异步刷新期间继续改勾选、
 * 连点按钮或切换账套，都不能改变这一趟的范围，也不能把旧账套的窗口打开。
 * 离页后不再打开旧打印窗口、继续读写旧页或回填旧账套的发票上限。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { invoiceTotal } from '../src/utils/batchPrint.js'

const PAGE = fs.readFileSync(
  new URL('../src/views/print/BatchPrint.vue', import.meta.url), 'utf8')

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

const PERIODS = [
  { id: 1, year: 2026, month: 1, locked: false, vouchers: 5, invoice_pages: 3 },
  { id: 2, year: 2026, month: 2, locked: false, vouchers: 4, invoice_pages: 7 },
]

function makeHarness({ loadPeriods } = {}) {
  const calls = { opens: 0 }
  const state = {
    opening: { value: false },
    store: {
      bookId: 7,
      periods: PERIODS,
      async loadPeriods() {
        calls.opens += 1
        await (loadPeriods || (async () => {}))()
      },
    },
    selected: { value: [1] },
    printScope: { value: [] },
    printInvoicePages: { value: 0 },
    printVisible: { value: false },
    refreshPeriods: async () => {
      try { await state.store.loadPeriods() } catch { /* 沿用已有期间 */ }
    },
    invoiceTotal,
  }
  const functions = new Function('deps', `
    const {
      opening, store, selected, printScope, printInvoicePages, printVisible,
      refreshPeriods, invoiceTotal,
    } = deps
    let alive = true
    ${grabFn('openPrint')}
    return {
      openPrint,
      unmount() { alive = false },
    }
  `)(state)
  return { ...state, calls, functions }
}

function makeLimitHarness({ templateMeta = async () => ({}) } = {}) {
  const state = {
    invoiceLimit: { value: 200 },
    store: { bookId: 7 },
    templateMeta,
  }
  const functions = new Function('deps', `
    const { invoiceLimit, store, templateMeta } = deps
    let alive = true
    ${grabFn('loadInvoiceLimit')}
    return {
      loadInvoiceLimit,
      unmount() { alive = false },
    }
  `)(state)
  return { ...state, functions }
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

console.log('== 批量打印点击上下文 ==')

await test('范围固定在点击那一刻，刷新期间改勾选不影响本次打印', async () => {
  const reply = deferred()
  const page = makeHarness({ loadPeriods: () => reply.promise })
  const running = page.functions.openPrint()
  const second = page.functions.openPrint()
  assert.equal(page.calls.opens, 1)
  assert.equal(page.opening.value, true)
  assert.equal(await second, false)

  page.selected.value = [2]
  reply.resolve()
  assert.equal(await running, true)
  assert.deepEqual(page.printScope.value, [1])
  assert.equal(page.printInvoicePages.value, 3)
  assert.equal(page.printVisible.value, true)
  assert.equal(page.opening.value, false)
})

await test('刷新期间切换账套，旧账套不打开打印窗口', async () => {
  const reply = deferred()
  const page = makeHarness({ loadPeriods: () => reply.promise })
  const running = page.functions.openPrint()
  page.store.bookId = 8
  reply.resolve()
  assert.equal(await running, false)
  assert.equal(page.printVisible.value, false)
  assert.deepEqual(page.printScope.value, [])
  assert.equal(page.opening.value, false)
})

await test('刷新失败仍按已持有的期间打开，并释放入口', async () => {
  const page = makeHarness({
    loadPeriods: async () => { throw new Error('periods unavailable') },
  })
  assert.equal(await page.functions.openPrint(), true)
  assert.deepEqual(page.printScope.value, [1])
  assert.equal(page.printInvoicePages.value, 3)
  assert.equal(page.printVisible.value, true)
  assert.equal(page.opening.value, false)
})

await test('刷新期间离页后不打开旧打印窗口', async () => {
  const reply = deferred()
  const page = makeHarness({ loadPeriods: () => reply.promise })
  const running = page.functions.openPrint()
  assert.equal(page.opening.value, true)

  page.functions.unmount()
  reply.resolve()
  assert.equal(await running, false)

  assert.equal(page.printVisible.value, false)
  assert.deepEqual(page.printScope.value, [])
  assert.equal(page.printInvoicePages.value, 0)
  assert.equal(page.opening.value, false)
})

await test('发票上限请求在途离页，不回填旧页', async () => {
  const reply = deferred()
  const page = makeLimitHarness({ templateMeta: () => reply.promise })
  const running = page.functions.loadInvoiceLimit()

  page.functions.unmount()
  reply.resolve({ invoice_page_limit: 500 })
  await running

  assert.equal(page.invoiceLimit.value, 200)
})

await test('发票上限请求在途切换账套，不把旧账套上限写进新账套', async () => {
  const reply = deferred()
  const page = makeLimitHarness({ templateMeta: () => reply.promise })
  const running = page.functions.loadInvoiceLimit()
  page.store.bookId = 8

  reply.resolve({ invoice_page_limit: 500 })
  await running

  assert.equal(page.invoiceLimit.value, 200)
})

await test('批量打印页卸载时关闭存活标记', () => {
  assert.match(PAGE, /import \{[^}]*onBeforeUnmount[^}]*\} from 'vue'/)
  assert.match(PAGE, /onBeforeUnmount\(\(\) => \{\s*alive = false\s*\}\)/)
})

await test('打印按钮在打开流程中显示加载态并禁止连点', () => {
  const at = PAGE.indexOf('@click="openPrint"')
  assert.ok(at > 0, '找不到打印按钮')
  const button = PAGE.slice(PAGE.lastIndexOf('<el-button', at), at)
  assert.match(button, /:loading="opening"/)
  assert.match(button, /:disabled="!selected\.length \|\| opening"/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
