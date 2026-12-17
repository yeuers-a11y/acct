/**
 * 发票异常明细导出的并发上下文。
 *
 * 导出按账套与批次单独记 loading；切到别的批次后可独立导出，
 * 旧批次结束也不能清掉当前批次的进度。同一批次重复触发只发一次。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/voucher/InvoiceImport.vue', import.meta.url), 'utf8')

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

function makeHarness() {
  const calls = []
  const store = { bookId: 7 }
  const batch = { value: { id: 'A' } }
  const ref = (value) => ({ value })
  const computed = (getter) => ({ get value() { return getter() } })
  const invoiceApi = {
    exportExceptions(...args) {
      calls.push(args)
      return (makeHarness.handler || (async () => true))(...args)
    },
  }
  const state = PAGE.match(
    /const exportingBatchKeys = [\s\S]*?(?=\n\/\/ 正在重新解析)/)[0]
  const page = new Function('deps', `
    const { ref, computed, store, batch, invoiceApi } = deps
    ${state}
    ${grabFn('exportExceptionDetail')}
    return { exporting, exportExceptionDetail, exportingBatchKeys }
  `)({ ref, computed, store, batch, invoiceApi })
  return { ...page, calls, store, batch }
}

let pass = 0
let fail = 0
async function test(name, fn) {
  try {
    makeHarness.handler = null
    await fn()
    console.log(`  OK   ${name}`)
    pass++
  } catch (error) {
    console.log(`  FAIL ${name}\n       ${String(error.message).split('\n')[0]}`)
    fail++
  }
}

await test('切到另一批次后按当前批次显示导出状态', async () => {
  const first = deferred()
  const second = deferred()
  makeHarness.handler = () => first.promise
  const page = makeHarness()
  const firstExport = page.exportExceptionDetail()
  assert.equal(page.exporting.value, true)

  page.batch.value = { id: 'B' }
  assert.equal(page.exporting.value, false)
  makeHarness.handler = () => second.promise
  const secondExport = page.exportExceptionDetail()
  assert.equal(page.exporting.value, true)

  first.resolve(true)
  await firstExport
  assert.equal(page.exporting.value, true, '原批次结束清掉了新批次的进度')
  second.resolve(true)
  await secondExport
  assert.equal(page.exporting.value, false)
  assert.deepEqual(page.calls, [[7, 'A'], [7, 'B']])
})

await test('同一批次导出在途时重复触发只发一次', async () => {
  const pending = deferred()
  makeHarness.handler = () => pending.promise
  const page = makeHarness()

  const first = page.exportExceptionDetail()
  assert.equal(await page.exportExceptionDetail(), false)
  assert.equal(page.calls.length, 1)

  pending.resolve(true)
  assert.equal(await first, true)
})

await test('不同账套中相同的批次号互不冒充', async () => {
  const first = deferred()
  const second = deferred()
  makeHarness.handler = () => first.promise
  const page = makeHarness()
  const firstExport = page.exportExceptionDetail()

  page.store.bookId = 8
  assert.equal(page.exporting.value, false)
  makeHarness.handler = () => second.promise
  const secondExport = page.exportExceptionDetail()

  first.resolve(true)
  await firstExport
  assert.equal(page.exporting.value, true)
  second.resolve(true)
  await secondExport
  assert.deepEqual(page.calls, [[7, 'A'], [8, 'A']])
})

await test('导出失败也会清掉对应批次的进度', async () => {
  makeHarness.handler = async () => { throw new Error('失败') }
  const page = makeHarness()

  await assert.rejects(page.exportExceptionDetail(), /失败/)
  assert.equal(page.exporting.value, false)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  invoice_export_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
