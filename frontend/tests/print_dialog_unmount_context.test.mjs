import assert from 'node:assert/strict'
import fs from 'node:fs'

const DIALOG = fs.readFileSync(
  new URL('../src/components/PrintDialog.vue', import.meta.url), 'utf8')
const PRINT_API = fs.readFileSync(
  new URL('../src/api/print.js', import.meta.url), 'utf8')

function grabFn(name, source = DIALOG) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(source)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const open = source.indexOf('{', source.indexOf('(', match.index))
  let depth = 0
  let quote = null
  for (let index = open; index < source.length; index++) {
    const char = source[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue }
    if (char === '{') depth++
    else if (char === '}' && --depth === 0) return source.slice(match.index, index + 1)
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

function makeDialogHarness(waitHandler) {
  const calls = { opens: 0, waits: 0, signals: [] }
  const state = {
    printing: { value: false },
    loading: { value: false },
    error: { value: '' },
    html: { value: '<html>preview</html>' },
    visible: { value: true },
  }
  const functions = new Function('deps', `
    const {
      printing, loading, error, html, visible,
      openPrintWindow, printWindow,
    } = deps
    let printSeq = 0
    let printController = null
    ${grabFn('stopPrint')}
    ${grabFn('doPrint')}
    return { doPrint, stopPrint }
  `)({
    ...state,
    openPrintWindow(doc) {
      calls.opens++
      return { doc }
    },
    printWindow(window, options = {}) {
      const index = calls.waits++
      calls.signals.push(options.signal)
      return waitHandler(window, options, index, calls)
    },
  })
  return { ...state, ...functions, calls }
}

function makeTimers() {
  let nextId = 1
  const active = new Map()
  return {
    setTimeout(callback, ms) {
      const id = nextId++
      active.set(id, { callback, ms })
      return id
    },
    clearTimeout(id) {
      active.delete(id)
    },
    count(ms) {
      return [...active.values()].filter((timer) => timer.ms === ms).length
    },
    run(ms) {
      for (const [id, timer] of [...active]) {
        if (timer.ms !== ms) continue
        active.delete(id)
        timer.callback()
      }
    },
  }
}

function makePrintWindowHarness() {
  const timers = makeTimers()
  const fonts = deferred()
  const images = deferred()
  const calls = { fonts: 0, decode: 0, focus: 0, print: 0 }
  const toasts = []
  const helpers = new Function('setTimeout', 'clearTimeout', `
    ${grabFn('printAbortError', PRINT_API)}
    ${grabFn('waitForPrintWindow', PRINT_API)}
    return { printAbortError, waitForPrintWindow }
  `)(timers.setTimeout, timers.clearTimeout)
  const printWindow = new Function('deps', `
    const {
      fontsReady, decodeImages, ElMessage, setTimeout, clearTimeout,
      PRINT_READY_TIMEOUT_MS, printAbortError, waitForPrintWindow,
    } = deps
    ${grabFn('printWindow', PRINT_API)}
    return printWindow
  `)({
    fontsReady() {
      calls.fonts++
      return fonts.promise
    },
    decodeImages() {
      calls.decode++
      return images.promise
    },
    ElMessage: { error(message) { toasts.push(message) } },
    setTimeout: timers.setTimeout,
    clearTimeout: timers.clearTimeout,
    PRINT_READY_TIMEOUT_MS: 120000,
    printAbortError: helpers.printAbortError,
    waitForPrintWindow: helpers.waitForPrintWindow,
  })
  const target = {
    document: {},
    focus() { calls.focus++ },
    print() { calls.print++ },
  }
  return { printWindow, target, timers, calls, toasts, fonts, images }
}

const settle = () => new Promise((resolve) => setImmediate(resolve))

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

console.log('== 打印弹窗：离页与关闭重开后的打印上下文 ==')

await test('关闭弹窗时中止打印准备并恢复按钮', async () => {
  const gate = deferred()
  const page = makeDialogHarness(() => gate.promise)
  const running = page.doPrint()
  assert.equal(page.printing.value, true)
  assert.equal(page.calls.signals.length, 1)

  page.visible.value = false
  page.stopPrint()
  assert.equal(page.printing.value, false)
  assert.equal(page.calls.signals[0].aborted, true)

  gate.resolve(true)
  await running
  assert.equal(page.visible.value, false)
})

await test('关闭重开：旧打印成功不得关掉新弹窗或释放新打印锁', async () => {
  const gates = [deferred(), deferred()]
  const page = makeDialogHarness((window, options, index) => gates[index].promise)

  const first = page.doPrint()
  page.visible.value = false
  page.stopPrint()
  page.visible.value = true
  const second = page.doPrint()
  assert.equal(page.printing.value, true)

  gates[0].resolve(true)
  await first
  assert.equal(page.visible.value, true)
  assert.equal(page.printing.value, true)

  gates[1].resolve(true)
  await second
  assert.equal(page.visible.value, false)
  assert.equal(page.printing.value, false)
})

await test('卸载钩子作废打印等待并保留预览清理', () => {
  const unmount = DIALOG.match(/onBeforeUnmount\(\(\) => \{[\s\S]*?\n\}\)/)
  assert.ok(unmount, '找不到打印弹窗的卸载钩子')
  assert.match(unmount[0], /stopPreview\(\)/)
  assert.match(unmount[0], /stopPrint\(\)/)
})

await test('关闭弹窗时同时停止预览和打印等待', () => {
  const watch = DIALOG.match(
    /watch\(\(\) => props\.modelValue,[\s\S]*?\n\}\)/)
  assert.ok(watch, '找不到打印弹窗的开关监听')
  assert.match(watch[0], /stopPreview\(\)/)
  assert.match(watch[0], /stopPrint\(\)/)
})

await test('打印准备中止后不再唤起窗口或弹旧错误提示', async () => {
  const page = makePrintWindowHarness()
  const controller = new AbortController()
  const pending = page.printWindow(page.target, { signal: controller.signal })
  page.fonts.resolve()
  page.images.resolve()
  await settle()
  assert.equal(page.timers.count(600), 1)

  controller.abort()
  page.timers.run(600)
  assert.equal(await pending, false)
  assert.equal(page.calls.focus, 0)
  assert.equal(page.calls.print, 0)
  assert.deepEqual(page.toasts, [])
  assert.equal(page.timers.count(120000), 0)
})

await test('正常打印仍等待排版稳定后唤起窗口并清掉超时定时器', async () => {
  const page = makePrintWindowHarness()
  const controller = new AbortController()
  const pending = page.printWindow(page.target, { signal: controller.signal })
  page.fonts.resolve()
  page.images.resolve()
  await settle()
  assert.equal(page.timers.count(120000), 0)
  assert.equal(page.timers.count(600), 1)

  page.timers.run(600)
  await settle()
  assert.equal(await pending, true)
  assert.equal(page.calls.focus, 1)
  assert.equal(page.calls.print, 1)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  print_dialog_unmount_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
