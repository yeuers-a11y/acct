/**
 * 期初余额导入弹窗的解析与确认上下文。
 *
 * 解析、重解析和确认必须固定发起时的账套、年度、文件与预览；换文件、
 * 切账套或关弹窗后，旧响应不能覆盖新预览，确认也不能把新账套的数据发出。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/components/OpeningImportDialog.vue', import.meta.url), 'utf8')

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

function makeHarness(handlers = {}) {
  const calls = { parses: [], confirms: 0, imports: [], errors: [] }
  const state = {
    step: { value: 'pick' },
    file: { value: { name: '甲.xlsx' } },
    fileName: { value: '甲.xlsx' },
    basis: { value: 'opening' },
    parsing: { value: false },
    reparsing: { value: false },
    confirming: { value: false },
    moreErrors: { value: false },
    result: { value: { rows: [], errors: [], balanced: false } },
    canConfirm: { value: true },
    balanced: { value: false },
    diff: { value: 100n },
    store: { bookId: 7, currentYear: 2026 },
    ElMessage: {
      error: (text) => calls.errors.push(text),
      warning: (text) => calls.errors.push(text),
    },
    ElMessageBox: {
      confirm(...args) {
        calls.confirms += 1
        return (handlers.confirm || (async () => true))(...args)
      },
    },
    api: {
      parseOpenings(bookId, formData, basis, year) {
        calls.parses.push({ bookId, basis, year, file: formData.get('file') })
        return (handlers.parse || (async () => ({})))(bookId, formData, basis, year)
      },
    },
    moneyText: (value) => String(value),
    emit: (name, payload) => {
      if (name === 'imported') calls.imports.push(payload)
    },
  }
  const functions = new Function('deps', `
    const {
      step, file, fileName, basis, parsing, reparsing, confirming, moreErrors,
      result, canConfirm, balanced, diff, store, ElMessage, ElMessageBox, api,
      moneyText, emit,
    } = deps
    let alive = true
    let parseSeq = 0
    ${['invalidateParse', 'onPick', 'parseFile', 'doParse', 'reparse', 'confirm', 'beforeClose', 'reset'].map(grabFn).join('\n')}
    return {
      invalidateParse, onPick, parseFile, doParse, reparse,
      confirm, beforeClose, reset, unmount() { alive = false },
    }
  `)(state)
  return { ...state, calls, functions }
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

console.log('== 期初导入解析上下文 ==')

await test('解析连点只发一趟，并在途切账套后旧结果不落页', async () => {
  const reply = deferred()
  const page = makeHarness({ parse: () => reply.promise })
  const first = page.functions.doParse()
  const second = page.functions.doParse()
  assert.equal(page.calls.parses.length, 1)
  assert.deepEqual(page.calls.parses[0], {
    bookId: 7, basis: 'opening', year: 2026, file: '[object Object]',
  })
  assert.equal(await second, false)

  page.store.bookId = 8
  reply.resolve({ rows: [{ code: '1001' }], matched: 1 })
  assert.equal(await first, false)
  assert.equal(page.step.value, 'pick')
  assert.deepEqual(page.result.value.rows, [])
  assert.equal(page.parsing.value, false)
})

await test('重解析期间选了新文件，旧重解析不能覆盖新文件解析', async () => {
  const oldReply = deferred()
  const newReply = deferred()
  let call = 0
  const page = makeHarness({
    parse: () => (call++ === 0 ? oldReply.promise : newReply.promise),
  })
  page.step.value = 'preview'
  page.result.value = { rows: [{ code: 'old' }], matched: 1, basis: 'opening' }
  const reparsing = page.functions.reparse('closing')
  const duplicate = page.functions.reparse('closing')
  assert.equal(await duplicate, false)
  assert.equal(page.calls.parses.length, 1)
  assert.equal(page.calls.parses[0].basis, 'closing')

  page.functions.onPick({ raw: { name: '乙.xlsx' }, name: '乙.xlsx' })
  const parsing = page.functions.doParse()
  assert.equal(page.calls.parses.length, 2)

  newReply.resolve({ rows: [{ code: 'new-file' }], matched: 1 })
  assert.equal(await parsing, true)
  oldReply.resolve({ rows: [{ code: 'old-reparse' }], matched: 1 })
  assert.equal(await reparsing, false)
  assert.deepEqual(page.result.value.rows, [{ code: 'new-file' }])
  assert.equal(page.reparsing.value, false)
  assert.equal(page.parsing.value, false)
})

await test('确认弹框等待期间切年份或账套，不把旧预览导入到新上下文', async () => {
  const answer = deferred()
  const page = makeHarness({ confirm: () => answer.promise })
  page.step.value = 'preview'
  const preview = { rows: [{ code: '1001' }], matched: 1, balanced: false }
  page.result.value = preview
  const running = page.functions.confirm()
  const duplicate = page.functions.confirm()
  assert.equal(page.calls.confirms, 1)
  assert.equal(await duplicate, false)

  page.store.currentYear = 2027
  answer.resolve()
  assert.equal(await running, false)
  assert.equal(page.calls.imports.length, 0)
  assert.equal(page.step.value, 'preview')
  assert.equal(page.confirming.value, false)
})

await test('确认成功只发出点击时固定的预览，并进入完成态', async () => {
  const page = makeHarness()
  const preview = { rows: [{ code: '1001' }], matched: 1, balanced: false }
  page.step.value = 'preview'
  page.result.value = preview
  assert.equal(await page.functions.confirm(), true)
  assert.equal(page.calls.imports.length, 1)
  assert.equal(page.calls.imports[0], preview)
  assert.equal(page.step.value, 'done')
  assert.equal(page.confirming.value, false)
})

await test('确认等待期间不能换文件，确认框关闭入口被写锁挡住', async () => {
  const answer = deferred()
  const page = makeHarness({ confirm: () => answer.promise })
  page.step.value = 'preview'
  const preview = { rows: [{ code: '1001' }], matched: 1, balanced: false }
  page.result.value = preview
  const original = page.file.value
  const running = page.functions.confirm()

  page.functions.onPick({ raw: { name: '乙.xlsx' }, name: '乙.xlsx' })
  let closed = false
  page.functions.beforeClose(() => { closed = true })
  assert.equal(page.file.value, original)
  assert.equal(closed, false)

  answer.resolve()
  await running
  page.confirming.value = false
  page.functions.beforeClose(() => { closed = true })
  assert.equal(closed, true)
})

await test('确认在途时冻结弹窗关闭、取消与重复确认入口', () => {
  const dialog = (PAGE.match(/<el-dialog(?=\s)[^>]*>/) || [''])[0]
  assert.match(dialog, /:close-on-press-escape="!confirming"/)
  assert.match(dialog, /:show-close="!confirming"/)
  assert.match(dialog, /:before-close="beforeClose"/)
  assert.match(PAGE, /<el-button :disabled="confirming" @click="visible = false">取消<\/el-button>/)
  assert.match(PAGE, /:disabled="!canConfirm \|\| confirming" :loading="confirming" @click="confirm"/)
})

await test('关弹窗重置会作废在途解析', async () => {
  const reply = deferred()
  const page = makeHarness({ parse: () => reply.promise })
  const running = page.functions.doParse()
  page.functions.reset()
  reply.resolve({ rows: [{ code: 'late' }], matched: 1 })
  assert.equal(await running, false)
  assert.equal(page.step.value, 'pick')
  assert.equal(page.file.value, null)
  assert.deepEqual(page.result.value.rows, [])
})

await test('解析失败回包在切账套或离页后不再向当前页面弹旧错误', async () => {
  const switchedReply = deferred()
  const switched = makeHarness({ parse: () => switchedReply.promise })
  const switchedRun = switched.functions.doParse()
  switched.store.bookId = 8
  switchedReply.reject(new Error('old book failed'))
  assert.equal(await switchedRun, false)
  assert.equal(switched.calls.errors.length, 0)
  assert.equal(switched.parsing.value, false)

  const leftReply = deferred()
  const left = makeHarness({ parse: () => leftReply.promise })
  const leftRun = left.functions.doParse()
  left.functions.unmount()
  leftReply.reject(new Error('left page failed'))
  assert.equal(await leftRun, false)
  assert.equal(left.calls.errors.length, 0)
  assert.equal(left.parsing.value, false)
})

await test('重解析失败回包在离页后不再弹旧错误', async () => {
  const reply = deferred()
  const page = makeHarness({ parse: () => reply.promise })
  page.step.value = 'preview'
  page.result.value = { rows: [{ code: 'old' }], matched: 1, basis: 'opening' }
  const running = page.functions.reparse('closing')
  page.functions.unmount()
  reply.reject(new Error('left page reparsing failed'))

  assert.equal(await running, false)
  assert.equal(page.calls.errors.length, 0)
  assert.equal(page.reparsing.value, false)
})

await test('解析成功回包在离页后不再回填步骤与预览', async () => {
  const reply = deferred()
  const page = makeHarness({ parse: () => reply.promise })
  const running = page.functions.doParse()
  page.functions.unmount()
  reply.resolve({ rows: [{ code: 'late' }], matched: 1 })

  assert.equal(await running, false)
  assert.equal(page.step.value, 'pick')
  assert.deepEqual(page.result.value.rows, [])
  assert.equal(page.parsing.value, false)
})

await test('借贷不平确认框等待期间卸载，不再把预览交给已卸载页面', async () => {
  const answer = deferred()
  const page = makeHarness({ confirm: () => answer.promise })
  page.step.value = 'preview'
  const preview = { rows: [{ code: '1001' }], matched: 1, balanced: false }
  page.result.value = preview
  const running = page.functions.confirm()
  page.functions.unmount()
  answer.resolve()

  assert.equal(await running, false)
  assert.equal(page.calls.imports.length, 0)
  assert.equal(page.step.value, 'preview')
  assert.equal(page.confirming.value, false)
})

await test('组件卸载钩子会停止迟到回包副作用', () => {
  assert.match(PAGE, /onBeforeUnmount\(\(\) => \{\s*alive = false\s*\}\)/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
