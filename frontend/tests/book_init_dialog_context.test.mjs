/**
 * 初始化向导的刷新、写操作与跳转上下文。
 *
 * 刷新、沿用标准科目表、跳过期初导入、科目导入后回刷和跳转期初页都作用于
 * 同一份目标账套与年度。入口必须共用同一把锁，请求必须固定点击时的账套、
 * 年度与当前 init；等待期间切上下文后，旧响应只能完成原账套写入，不能把
 * 成功提示或跳转落到新上下文。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/components/BookInitDialog.vue', import.meta.url), 'utf8')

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
  const calls = {
    loads: [], keeps: [], skips: [], subjectsImported: 0,
    confirms: 0, successes: [], errors: [], updates: [],
    marks: [], setBooks: [], pushes: [],
  }
  const currentInit = { book_id: 7, year: 2026, subjects_ready: false }
  const state = {
    targetId: { value: 7 },
    year: { value: 2026 },
    init: { value: currentInit },
    footerAction: { value: 'next' },
    canKeep: { value: true },
    keeping: { value: false },
    skipping: { value: false },
    navigating: { value: false },
    actionBusy: { value: false },
    importVisible: { value: false },
    visible: { value: true },
    FOOTER_DONE: { value: 'done' },
    FOOTER_OPENINGS: { value: 'openings' },
    store: {
      bookId: 7,
      loadInit(bookId, currentYear) {
        calls.loads.push([bookId, currentYear])
        return (handlers.loadInit || (async () => ({ book_id: bookId, year: currentYear })))(
          bookId, currentYear)
      },
      markInit(bookId, value) {
        calls.marks.push([bookId, value])
        if (handlers.markInit) return handlers.markInit(bookId, value)
      },
      async setBook(bookId) {
        calls.setBooks.push(bookId)
        await (handlers.setBook || (async () => {}))(bookId)
      },
    },
    router: {
      async push(location) {
        calls.pushes.push(location)
        await (handlers.push || (async () => {}))(location)
      },
    },
    api: {
      keepChartSubjects(bookId, currentYear) {
        calls.keeps.push([bookId, currentYear])
        return (handlers.keep || (async () => ({ init: { book_id: bookId, year: currentYear } })))(
          bookId, currentYear)
      },
      skipOpenings(bookId, currentYear) {
        calls.skips.push([bookId, currentYear])
        return (handlers.skip || (async () => ({ init: { book_id: bookId, year: currentYear } })))(
          bookId, currentYear)
      },
    },
    ElMessage: {
      success: (text) => calls.successes.push(text),
      error: (text) => calls.errors.push(text),
    },
    ElMessageBox: {
      confirm(...args) {
        calls.confirms += 1
        return (handlers.confirm || (async () => true))(...args)
      },
    },
    emit(name, payload) {
      if (name === 'updated') calls.updates.push(payload)
    },
  }
  const functions = new Function('deps', `
    const {
      targetId, year, init, footerAction, canKeep, keeping, skipping,
      navigating, actionBusy, importVisible, visible, FOOTER_DONE,
      FOOTER_OPENINGS, store, router, api, ElMessage, ElMessageBox, emit,
    } = deps
    let alive = true
    let refreshSeq = 0
    ${['refresh', 'beforeClose', 'onFooterClick', 'close', 'reset', 'keepChart',
      'onSubjectsImported', 'skipOpenings', 'goOpenings'].map(grabFn).join('\n')}
    return {
      refresh, beforeClose, onFooterClick, close, reset, keepChart, onSubjectsImported,
      skipOpenings, goOpenings, unmount() { alive = false },
    }
  `)(state)
  return { ...state, calls, functions, currentInit }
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

console.log('== 初始化向导动作上下文 ==')

await test('刷新在途时所有写入口都让路，结束后恢复且只发一趟读取', async () => {
  const reply = deferred()
  const page = makeHarness({ loadInit: () => reply.promise })
  const running = page.functions.refresh()
  assert.deepEqual(page.calls.loads, [[7, 2026]])
  assert.equal(page.actionBusy.value, true)

  assert.equal(await page.functions.keepChart(), false)
  assert.equal(await page.functions.skipOpenings(), false)
  assert.equal(await page.functions.goOpenings(), false)
  assert.equal(await page.functions.onSubjectsImported(), false)
  assert.equal(page.functions.close(), false)
  assert.equal(page.calls.keeps.length, 0)
  assert.equal(page.calls.skips.length, 0)
  assert.equal(page.calls.confirms, 0)
  assert.equal(page.calls.setBooks.length, 0)
  assert.equal(page.calls.pushes.length, 0)

  reply.resolve({ book_id: 7, year: 2026 })
  assert.equal(await running, true)
  assert.equal(page.actionBusy.value, false)
  assert.equal(page.calls.loads.length, 1)
})

await test('忙碌期间不能从关闭入口离开，完成后恢复关闭', async () => {
  const reply = deferred()
  const page = makeHarness({ loadInit: () => reply.promise })
  const running = page.functions.refresh()
  let closed = 0
  page.functions.beforeClose(() => { closed += 1 })
  assert.equal(closed, 0)

  reply.resolve({ book_id: 7, year: 2026 })
  await running
  page.functions.beforeClose(() => { closed += 1 })
  assert.equal(closed, 1)
  assert.equal(page.actionBusy.value, false)
})

await test('关闭重开后旧读取晚回，不能释放新读取的入口锁', async () => {
  const oldReply = deferred()
  const newReply = deferred()
  let loads = 0
  const page = makeHarness({
    loadInit: () => (++loads === 1 ? oldReply.promise : newReply.promise),
  })
  const oldRun = page.functions.refresh()
  page.functions.reset()
  const newRun = page.functions.refresh()
  assert.equal(page.actionBusy.value, true)

  oldReply.resolve({ book_id: 7, year: 2026 })
  assert.equal(await oldRun, false)
  assert.equal(page.actionBusy.value, true)
  assert.equal(await page.functions.keepChart(), false)

  newReply.resolve({ book_id: 7, year: 2026 })
  assert.equal(await newRun, true)
  assert.equal(page.actionBusy.value, false)
})

await test('沿用科目表固定目标并在成功后回写，失败同样释放状态', async () => {
  const reply = deferred()
  const page = makeHarness({ keep: () => reply.promise })
  const running = page.functions.keepChart()
  const duplicate = page.functions.keepChart()
  assert.deepEqual(page.calls.keeps, [[7, 2026]])
  assert.equal(page.keeping.value, true)
  assert.equal(await duplicate, false)

  reply.resolve({ init: { book_id: 7, year: 2026, subjects_ready: true } })
  assert.equal(await running, true)
  assert.deepEqual(page.calls.marks, [[7, { book_id: 7, year: 2026, subjects_ready: true }]])
  assert.deepEqual(page.calls.updates, [{ book_id: 7, year: 2026, subjects_ready: true }])
  assert.equal(page.calls.successes.includes('已沿用系统标准科目表'), true)
  assert.equal(page.keeping.value, false)
  assert.equal(page.actionBusy.value, false)

  const failed = makeHarness({
    keep: async () => { throw new Error('backend rejected') },
  })
  assert.equal(await failed.functions.keepChart(), false)
  assert.equal(failed.calls.errors.includes('操作失败'), true)
  assert.equal(failed.keeping.value, false)
  assert.equal(failed.actionBusy.value, false)
})

await test('沿用科目表回包已切上下文时只更新原账套，不向新上下文弹成功或发 updated', async () => {
  const reply = deferred()
  const page = makeHarness({ keep: () => reply.promise })
  const running = page.functions.keepChart()
  page.targetId.value = 8
  page.year.value = 2027
  reply.resolve({ init: { book_id: 7, year: 2026, subjects_ready: true } })

  assert.equal(await running, true)
  assert.deepEqual(page.calls.marks, [[7, { book_id: 7, year: 2026, subjects_ready: true }]])
  assert.deepEqual(page.calls.updates, [])
  assert.equal(page.calls.successes.length, 0)
  assert.equal(page.keeping.value, false)
  assert.equal(page.actionBusy.value, false)
})

await test('跳过无期初在确认前上锁，确认期间切账套不再发请求', async () => {
  const answer = deferred()
  const page = makeHarness({ confirm: () => answer.promise })
  const running = page.functions.skipOpenings()
  assert.equal(page.calls.confirms, 1)
  assert.equal(page.actionBusy.value, true)
  assert.equal(await page.functions.keepChart(), false)

  page.targetId.value = 8
  answer.resolve(true)
  assert.equal(await running, false)
  assert.equal(page.calls.skips.length, 0)
  assert.equal(page.skipping.value, false)
  assert.equal(page.actionBusy.value, false)

  const failed = makeHarness({
    skip: async () => { throw new Error('backend rejected') },
  })
  assert.equal(await failed.functions.skipOpenings(), false)
  assert.equal(failed.calls.skips.length, 1)
  assert.equal(failed.skipping.value, false)
  assert.equal(failed.actionBusy.value, false)
})

await test('跳过无期初回包已切上下文时只更新原账套，不向新上下文弹成功或发 updated', async () => {
  const answer = deferred()
  const reply = deferred()
  const page = makeHarness({
    confirm: () => answer.promise,
    skip: () => reply.promise,
  })
  const running = page.functions.skipOpenings()
  answer.resolve(true)
  await Promise.resolve()
  assert.equal(page.calls.skips.length, 1)

  page.targetId.value = 8
  page.year.value = 2027
  reply.resolve({ init: { book_id: 7, year: 2026, openings_ready: true } })

  assert.equal(await running, true)
  assert.deepEqual(page.calls.marks, [[7, { book_id: 7, year: 2026, openings_ready: true }]])
  assert.deepEqual(page.calls.updates, [])
  assert.equal(page.calls.successes.length, 0)
  assert.equal(page.skipping.value, false)
  assert.equal(page.actionBusy.value, false)
})

await test('卸载后确认无期初不得继续发请求，请求中卸载也不得回写或弹提示', async () => {
  const answer = deferred()
  const page = makeHarness({ confirm: () => answer.promise })
  const running = page.functions.skipOpenings()
  page.functions.unmount()
  answer.resolve(true)
  assert.equal(await running, false)
  assert.equal(page.calls.skips.length, 0)
  assert.equal(page.calls.marks.length, 0)
  assert.equal(page.calls.successes.length, 0)
  assert.equal(page.actionBusy.value, false)

  const reply = deferred()
  const sent = makeHarness({ skip: () => reply.promise })
  const request = sent.functions.skipOpenings()
  await Promise.resolve()
  assert.equal(sent.calls.skips.length, 1)
  sent.functions.unmount()
  reply.resolve({ init: { book_id: 7, year: 2026, openings_ready: true } })
  assert.equal(await request, false)
  assert.equal(sent.calls.marks.length, 0)
  assert.equal(sent.calls.updates.length, 0)
  assert.equal(sent.calls.successes.length, 0)
  assert.equal(sent.actionBusy.value, false)
})

await test('沿用科目表请求中卸载不得回写或弹提示', async () => {
  const reply = deferred()
  const page = makeHarness({ keep: () => reply.promise })
  const running = page.functions.keepChart()
  page.functions.unmount()
  reply.resolve({ init: { book_id: 7, year: 2026, subjects_ready: true } })

  assert.equal(await running, false)
  assert.equal(page.calls.marks.length, 0)
  assert.equal(page.calls.updates.length, 0)
  assert.equal(page.calls.successes.length, 0)
  assert.equal(page.keeping.value, false)
  assert.equal(page.actionBusy.value, false)
})

await test('跳转期初页固定账套、年度与 init，切账套等待后不再关向导或跳转', async () => {
  const page = makeHarness()
  assert.equal(await page.functions.goOpenings(), true)
  assert.deepEqual(page.calls.marks, [[7, page.currentInit]])
  assert.deepEqual(page.calls.updates, [page.currentInit])
  assert.deepEqual(page.calls.pushes, [{ path: '/openings', query: { import: '1' } }])
  assert.equal(page.visible.value, false)
  assert.equal(page.navigating.value, false)
  assert.equal(page.actionBusy.value, false)

  const switching = deferred()
  const switched = makeHarness({ setBook: () => switching.promise })
  switched.store.bookId = 8
  const running = switched.functions.goOpenings()
  assert.deepEqual(switched.calls.setBooks, [7])
  switched.targetId.value = 8
  switching.resolve()
  assert.equal(await running, false)
  assert.equal(switched.calls.pushes.length, 0)
  assert.equal(switched.calls.updates.length, 0)
  assert.equal(switched.visible.value, true)
  assert.equal(switched.navigating.value, false)
  assert.equal(switched.actionBusy.value, false)
})

await test('跳转期初页等待切账套时卸载，不得关向导、发 updated 或导航', async () => {
  const switching = deferred()
  const page = makeHarness({ setBook: () => switching.promise })
  page.store.bookId = 8
  const running = page.functions.goOpenings()
  assert.deepEqual(page.calls.setBooks, [7])
  page.functions.unmount()
  switching.resolve()

  assert.equal(await running, false)
  assert.equal(page.calls.pushes.length, 0)
  assert.equal(page.calls.updates.length, 0)
  assert.equal(page.visible.value, true)
  assert.equal(page.navigating.value, false)
  assert.equal(page.actionBusy.value, false)
})

await test('科目导入完成只回刷点击时的目标，刷新失败不误发 updated', async () => {
  const page = makeHarness()
  assert.equal(await page.functions.onSubjectsImported(), true)
  assert.deepEqual(page.calls.loads, [[7, 2026]])
  assert.deepEqual(page.calls.updates, [page.currentInit])

  const failed = makeHarness({ loadInit: async () => null })
  assert.equal(await failed.functions.onSubjectsImported(), false)
  assert.equal(failed.calls.updates.length, 0)
  assert.equal(failed.actionBusy.value, false)
})

await test('模板控件在统一入口锁下禁用，写按钮显示各自加载态', () => {
  assert.match(PAGE, /:before-close="beforeClose"/)
  assert.match(PAGE, /:disabled="!canImport \|\| actionBusy"/)
  assert.match(PAGE, /<el-button :loading="keeping" :disabled="!canKeep \|\| actionBusy"/)
  assert.match(PAGE, /<el-button type="primary" :loading="navigating" :disabled="actionBusy" @click="goOpenings">/)
  assert.match(PAGE, /<el-button :loading="skipping" :disabled="actionBusy" @click="skipOpenings">/)
  assert.match(PAGE, /<el-button v-if="!allDone" :disabled="actionBusy" @click="close">/)
  assert.match(PAGE, /:disabled="!subjectsDone \|\| actionBusy" @click="onFooterClick"/)
  assert.match(PAGE, /onBeforeUnmount\(\(\) => \{\s*alive = false\s*\}\)/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
