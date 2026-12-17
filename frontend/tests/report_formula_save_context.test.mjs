/**
 * 报表公式保存的并发边界。
 *
 * 保存请求在途时，用户可能继续改公式、切模板或切账套。旧请求成功以后
 * 既不能清掉新改动，也不能刷新已经切到别的报表的页面。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/views/report/ReportView.vue', import.meta.url), 'utf8')

function grabFn(name, source) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(source)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const open = source.indexOf('{', source.indexOf('(', match.index))
  assert.notEqual(open, -1, `${name} 没有函数体`)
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

const SAVE_ALL_SRC = grabFn('saveAll', SRC)
const LOAD_SRC = grabFn('load', SRC)
const DIRTY_RESET_SRC = grabFn('dirtyKeysReset', SRC)
const CONTEXT_SRC = grabFn('currentReportSelection', SRC)
const SAME_CONTEXT_SRC = grabFn('sameReportSelection', SRC)

function buildSaveAll(deps) {
  return new Function('deps', `
    let viewAlive = true
    const {
      savingCells, reportWriteBusy, store, templateId, dirty, api,
      ElMessage, ElMessageBox, load,
    } = deps
    ${DIRTY_RESET_SRC}
    ${CONTEXT_SRC}
    ${SAME_CONTEXT_SRC}
    ${SAVE_ALL_SRC}
    return saveAll
  `)(deps)
}

function makeSaveHarness({
  dirty = {},
  templateId: initialTemplateId = 11,
  bookId: initialBookId = 7,
  alertPending = false,
  reloadPending = false,
} = {}) {
  let settleSave
  const saveRequest = new Promise((resolve, reject) => {
    settleSave = { resolve, reject }
  })
  let settleAlert = () => {}
  let settleReload = () => {}
  const alertGate = alertPending
    ? new Promise((resolve) => { settleAlert = resolve })
    : Promise.resolve()
  const reloadGate = reloadPending
    ? new Promise((resolve) => { settleReload = resolve })
    : Promise.resolve()
  const calls = { saves: [], alerts: [], successes: [], loads: [] }
  const savingCells = { value: false }
  const reportWriteBusy = { get value() { return savingCells.value } }
  const store = { bookId: initialBookId }
  const templateId = { value: initialTemplateId }
  const api = {
    saveCells(...args) {
      calls.saves.push(args)
      return saveRequest
    },
  }
  const ElMessage = {
    info() {},
    success(message) { calls.successes.push(message) },
  }
  const ElMessageBox = {
    alert(...args) {
      calls.alerts.push(args)
      return alertGate
    },
  }
  async function load(keepDirty) {
    calls.loads.push(keepDirty)
    await reloadGate
  }
  const saveAll = buildSaveAll({
    savingCells, reportWriteBusy, store, templateId, dirty, api,
    ElMessage, ElMessageBox, load,
  })
  return {
    calls, dirty, savingCells, store, templateId, saveAll,
    resolveSave: (value) => settleSave.resolve(value),
    rejectSave: (error) => settleSave.reject(error),
    finishAlert: () => settleAlert(),
    finishReload: () => settleReload(),
  }
}

async function waitUntil(predicate, message) {
  for (let attempt = 0; attempt < 20; attempt++) {
    if (predicate()) return
    await new Promise((resolve) => setImmediate(resolve))
  }
  assert.fail(message)
}

function buildLoad(deps) {
  return new Function('deps', `
    const {
      templateId, store, allTemplates, template, run, api,
      isStale, letterOf, data, designMode, dirty, rememberSavedLabels,
    } = deps
    ${LOAD_SRC}
    return load
  `)(deps)
}

function makeLoadHarness() {
  let settleRender
  const renderRequest = new Promise((resolve) => { settleRender = resolve })
  const calls = { renders: [] }
  const templateId = { value: 11 }
  const store = { bookId: 7, periodId: 202612 }
  const template = { value: null }
  const data = { value: { marker: 'current' } }
  const api = {
    render(...args) {
      calls.renders.push(args)
      return renderRequest
    },
  }
  const load = buildLoad({
    templateId,
    store,
    allTemplates: { value: [{ id: 11, name: '原报表' }] },
    template,
    run: (task) => task(),
    api,
    isStale: () => false,
    letterOf: () => 'A',
    data,
    designMode: { value: true },
    dirty: {},
    rememberSavedLabels() {},
  })
  return {
    calls, templateId, store, template, data, load,
    resolveRender: (result) => settleRender(result),
  }
}

let pass = 0
let fail = 0
async function test(name, fn) {
  try {
    await fn()
    console.log(`  OK   ${name}`)
    pass++
  } catch (error) {
    console.log(`  FAIL ${name}\n       ${String(error.message).split('\n')[0]}`)
    fail++
  }
}

console.log('== 报表公式保存 ==')

await test('保存期间改同一格，成功后新值仍是未保存状态', async () => {
  const harness = makeSaveHarness({ dirty: { '1:1': '旧公式' } })
  const saving = harness.saveAll()
  harness.dirty['1:1'] = '新公式'
  harness.resolveSave()
  await saving

  assert.deepEqual(harness.dirty, { '1:1': '新公式' })
  assert.deepEqual(harness.calls.loads, [true])
  assert.equal(harness.savingCells.value, false)
})

await test('保存期间新增另一格，只清已发送且未变化的旧项', async () => {
  const harness = makeSaveHarness({ dirty: { '1:1': '旧公式' } })
  const saving = harness.saveAll()
  harness.dirty['1:2'] = '另一个公式'
  harness.resolveSave()
  await saving

  assert.deepEqual(harness.dirty, { '1:2': '另一个公式' })
  assert.deepEqual(harness.calls.loads, [true])
})

await test('保存成功后的重载完成前，重复点击不会再写一次', async () => {
  const harness = makeSaveHarness({
    dirty: { '1:1': '旧公式' },
    reloadPending: true,
  })
  const saving = harness.saveAll()
  harness.dirty['1:2'] = '另一个公式'
  harness.resolveSave()
  await waitUntil(
    () => harness.calls.loads.length === 1,
    '保存成功后没有进入重载',
  )

  await harness.saveAll()
  assert.equal(harness.calls.saves.length, 1)
  assert.equal(harness.savingCells.value, true)

  harness.finishReload()
  await saving
  assert.equal(harness.savingCells.value, false)
})

await test('连续点击只发一趟保存请求', async () => {
  const harness = makeSaveHarness({ dirty: { '1:1': '公式' } })
  const first = harness.saveAll()
  const second = harness.saveAll()
  assert.equal(harness.calls.saves.length, 1)

  harness.resolveSave()
  await Promise.all([first, second])
  assert.equal(harness.calls.saves.length, 1)
})

await test('失败弹窗关闭前保持保存锁，且不丢公式', async () => {
  const harness = makeSaveHarness({
    dirty: { '1:1': '错误公式' },
    alertPending: true,
  })
  const saving = harness.saveAll()
  harness.rejectSave({
    response: { data: { detail: '第 1 行第 1 列公式有误' } },
  })
  await waitUntil(
    () => harness.calls.alerts.length === 1,
    '保存失败后没有展示错误原因',
  )

  assert.equal(harness.savingCells.value, true)
  assert.deepEqual(harness.dirty, { '1:1': '错误公式' })
  await harness.saveAll()
  assert.equal(harness.calls.saves.length, 1)

  harness.finishAlert()
  await saving
  assert.equal(harness.savingCells.value, false)
  assert.deepEqual(harness.dirty, { '1:1': '错误公式' })
})

for (const [label, mutate] of [
  ['模板', (harness) => { harness.templateId.value = 12 }],
  ['账套', (harness) => { harness.store.bookId = 8 }],
]) {
  await test(`请求期间切换${label}，旧成功响应不碰当前页`, async () => {
    const harness = makeSaveHarness({ dirty: { '1:1': '原页公式' } })
    const saving = harness.saveAll()
    mutate(harness)
    harness.dirty['2:2'] = '切换后的新公式'
    harness.resolveSave()
    await saving

    assert.deepEqual(harness.dirty, { '1:1': '原页公式', '2:2': '切换后的新公式' })
    assert.deepEqual(harness.calls.loads, [])
  })
}

console.log('\n== 报表渲染上下文 ==')

for (const [label, mutate] of [
  ['模板', (harness) => { harness.templateId.value = 12 }],
  ['账套', (harness) => { harness.store.bookId = 8 }],
  ['期间', (harness) => { harness.store.periodId = 202613 }],
]) {
  await test(`加载期间切换${label}，旧响应不能覆盖当前数据`, async () => {
    const harness = makeLoadHarness()
    const loading = harness.load()
    mutate(harness)
    harness.resolveRender({
      period: '旧期间',
      cols: [{ col_no: 1 }],
      rows: [],
    })
    await loading

    assert.equal(harness.data.value.marker, 'current')
  })
}

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  report_formula_save_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
