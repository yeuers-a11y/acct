/**
 * 报表设计写操作的上下文边界。
 *
 * 结构删除、模板改名与模板删除都不能在确认框之后重新读取当前报表；
 * 公式保存和结构变更也不能同时进行。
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

const HELPERS = [
  'currentReportSelection',
  'sameReportSelection',
].map((name) => grabFn(name, SRC)).join('\n')

function buildFunctions(names, deps) {
  return new Function('deps', `
    let viewAlive = true
    const {
      structureBusy, savingCells, templateMetaBusy,
      reportWriteBusy, templateId, template, allTemplates, store,
      dirty, ready, api, ElMessage, ElMessageBox,
      router, visibleTemplates, dirtyKeysReset, load,
      labelWriteChains = new Map(),
    } = deps
    ${HELPERS}
    ${names.map((name) => grabFn(name, SRC)).join('\n')}
    return { ${names.join(', ')} }
  `)(deps)
}

async function waitUntil(predicate, message) {
  for (let attempt = 0; attempt < 20; attempt++) {
    if (predicate()) return
    await new Promise((resolve) => setImmediate(resolve))
  }
  assert.fail(message)
}

function ref(value) {
  return { value }
}

function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function sharedState(overrides = {}) {
  const structureBusy = ref(false)
  const savingCells = ref(false)
  const templateMetaBusy = ref(false)
  const templateId = ref(11)
  const template = ref({ id: 11, name: '原报表', is_builtin: false })
  const allTemplates = ref([template.value, { id: 12, name: '另一张' }])
  const store = { canWrite: true, bookId: 7, periodId: 202612 }
  const calls = {
    addRows: [], deleteRows: [], addCols: [], deleteCols: [],
    saves: [], updates: [], deletes: [], templateLists: [], loads: [],
    messages: [], warnings: [], routes: [], resets: 0,
  }
  const api = {
    addRow(...args) { calls.addRows.push(args); return Promise.resolve({}) },
    deleteRow(...args) { calls.deleteRows.push(args); return Promise.resolve({}) },
    addCol(...args) { calls.addCols.push(args); return Promise.resolve({}) },
    deleteCol(...args) { calls.deleteCols.push(args); return Promise.resolve({}) },
    updateTemplate(...args) { calls.updates.push(args); return Promise.resolve({}) },
    deleteTemplate(...args) { calls.deletes.push(args); return Promise.resolve({}) },
    templates(...args) { calls.templateLists.push(args); return Promise.resolve([]) },
    saveCells(...args) { calls.saves.push(args); return Promise.resolve({}) },
  }
  const ElMessage = {
    success(message) { calls.messages.push(message) },
    warning(message) { calls.warnings.push(message) },
    info(message) { calls.messages.push(message) },
  }
  const ElMessageBox = {
    confirm() { return Promise.resolve() },
    prompt() { return Promise.resolve({ value: '' }) },
    alert() { return Promise.resolve() },
  }
  const router = { replace(path) { calls.routes.push(path) } }
  const reportWriteBusy = {
    get value() {
      return structureBusy.value || savingCells.value || templateMetaBusy.value
    },
  }
  const state = {
    structureBusy, savingCells, templateMetaBusy, reportWriteBusy,
    templateId, template, allTemplates, store, calls,
    dirty: {}, ready: true, api, ElMessage, ElMessageBox,
    router, visibleTemplates: (items) => items,
    dirtyKeysReset() { calls.resets++ },
    async load() { calls.loads.push([templateId.value, store.bookId]) },
  }
  return Object.assign(state, overrides)
}

function addStructureFunctions(state) {
  return buildFunctions([
    'withStructureBusy', 'insertRow', 'removeRow',
    'insertCol', 'removeCol',
  ], state)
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

console.log('== 确认后的上下文 ==')

await test('删行确认后已切模板，不把删除带到另一张报表', async () => {
  const gate = deferred()
  const state = sharedState({
    ElMessageBox: {
      confirm() {
        state.calls.confirms = (state.calls.confirms || 0) + 1
        return gate.promise
      },
    },
  })
  const { removeRow } = addStructureFunctions(state)
  const running = removeRow({ label: '旧行', row_no: 5 })
  await waitUntil(() => state.calls.confirms === 1, '没有打开删行确认框')

  state.templateId.value = 12
  state.template.value = state.allTemplates.value[1]
  gate.resolve()
  await running

  assert.equal(state.calls.deleteRows.length, 0)
  assert.match(state.calls.warnings.join('\n'), /报表已切换/)
  assert.equal(state.structureBusy.value, false)
})

await test('改名提示框期间已切模板，不改另一张报表', async () => {
  const gate = deferred()
  const state = sharedState({
    ElMessageBox: {
      prompt() { return gate.promise },
    },
  })
  const { renameTemplate } = buildFunctions(['renameTemplate'], state)
  const running = renameTemplate()
  await Promise.resolve()

  state.templateId.value = 12
  state.template.value = state.allTemplates.value[1]
  gate.resolve({ value: '新名字' })
  await running

  assert.equal(state.calls.updates.length, 0)
  assert.match(state.calls.warnings.join('\n'), /报表已切换/)
  assert.equal(state.templateMetaBusy.value, false)
})

await test('删除确认后已切模板，不删除新选中的报表', async () => {
  const gate = deferred()
  const state = sharedState({
    ElMessageBox: { confirm: () => gate.promise },
  })
  const { deleteCurrentTemplate } = buildFunctions(['deleteCurrentTemplate'], state)
  const running = deleteCurrentTemplate()
  await Promise.resolve()

  state.templateId.value = 12
  state.template.value = state.allTemplates.value[1]
  gate.resolve()
  await running

  assert.equal(state.calls.deletes.length, 0)
  assert.match(state.calls.warnings.join('\n'), /报表已切换/)
})

console.log('\n== 请求在途换页面 ==')

await test('插行响应晚回时不刷新已经切到的另一张报表', async () => {
  const addGate = deferred()
  const state = sharedState()
  state.api = {
    ...state.api,
    addRow(...args) {
      state.calls.addRows.push(args)
      return addGate.promise
    },
  }
  const { insertRow } = addStructureFunctions(state)
  const running = insertRow(4)
  await waitUntil(() => state.calls.addRows.length === 1, '没有发出插行请求')

  state.templateId.value = 12
  state.template.value = state.allTemplates.value[1]
  addGate.resolve({})
  await running

  assert.deepEqual(state.calls.addRows[0].slice(1), [
    { row_no: 4, label: '新项目' }, 7,
  ])
  assert.equal(state.calls.loads.length, 0)
  assert.match(state.calls.messages.join('\n'), /原报表插入/)
})

await test('删报表请求在途切到同账套另一张，不抢回选择也不重载', async () => {
  const deleteGate = deferred()
  const listGate = deferred()
  const state = sharedState()
  state.api = {
    ...state.api,
    deleteTemplate(...args) {
      state.calls.deletes.push(args)
      return deleteGate.promise
    },
    templates(...args) {
      state.calls.templateLists.push(args)
      return listGate.promise
    },
  }
  const { deleteCurrentTemplate } = buildFunctions(['deleteCurrentTemplate'], state)
  const running = deleteCurrentTemplate()
  await waitUntil(() => state.calls.deletes.length === 1, '没有发出删报表请求')

  state.templateId.value = 12
  state.template.value = state.allTemplates.value[1]
  deleteGate.resolve({})
  await waitUntil(() => state.calls.templateLists.length === 1, '没有刷新报表列表')
  listGate.resolve([{ id: 12, name: '另一张' }, { id: 13, name: '后续报表' }])
  await running

  assert.equal(state.templateId.value, 12)
  assert.equal(state.calls.routes.length, 0)
  assert.equal(state.calls.loads.length, 0)
  assert.equal(state.calls.resets, 0)
})

console.log('\n== 报表写操作互斥 ==')

await test('结构操作在途时，公式保存不会同时发出', async () => {
  const state = sharedState({
    dirty: { '1:1': '公式' },
  })
  const { saveAll } = buildFunctions(['saveAll'], state)
  state.structureBusy.value = true

  await saveAll()
  assert.equal(state.calls.saves.length, 0)

  let ran = false
  const { withStructureBusy } = buildFunctions(['withStructureBusy'], state)
  await withStructureBusy(() => { ran = true })
  assert.equal(ran, false)
})

await test('公式保存在途时，插删行列入口直接拒绝', async () => {
  const state = sharedState()
  state.savingCells.value = true
  const { withStructureBusy } = buildFunctions(['withStructureBusy'], state)

  let ran = false
  await withStructureBusy(() => { ran = true })
  assert.equal(ran, false)
  assert.equal(state.structureBusy.value, false)
})

await test('行样式写入在途时，结构操作与第二次样式点击都不会发出', async () => {
  const gate = deferred()
  const updates = []
  const state = sharedState()
  state.api = {
    ...state.api,
    updateRow(...args) {
      updates.push(args)
      return gate.promise
    },
  }
  const { toggleRow, insertRow } = buildFunctions([
    'withStructureBusy', 'toggleRow', 'insertRow',
  ], state)

  const saving = toggleRow({ row_no: 5, indent: 0 }, 'indent', 1)
  assert.equal(state.reportWriteBusy.value, true)
  await insertRow(2)
  await toggleRow({ row_no: 5, indent: 1 }, 'bold')

  assert.equal(state.calls.addRows.length, 0, '在途时仍发出了插行请求')
  assert.equal(updates.length, 1, '同一行样式被重复提交')
  assert.deepEqual(updates[0], [11, 5, { indent: 1 }, 7])

  gate.resolve({})
  await saving
  assert.equal(state.reportWriteBusy.value, false)
  assert.equal(state.calls.loads.length, 1)
})

await test('行样式写入失败后释放共用的写锁', async () => {
  const gate = deferred()
  const state = sharedState()
  state.api = {
    ...state.api,
    updateRow: () => gate.promise,
  }
  const { toggleRow } = buildFunctions(['withStructureBusy', 'toggleRow'], state)

  const saving = toggleRow({ row_no: 5, bold: false }, 'bold')
  gate.reject(new Error('保存失败'))
  await assert.rejects(saving, /保存失败/)

  assert.equal(state.structureBusy.value, false)
  assert.equal(state.reportWriteBusy.value, false)
})

await test('结构操作先等待在途的项目名与列名写入', async () => {
  const gate = deferred()
  const state = sharedState()
  state.labelWriteChains = new Map([['row-label', gate.promise]])
  const { withStructureBusy } = buildFunctions(['withStructureBusy'], state)
  let ran = false

  const running = withStructureBusy(() => { ran = true })
  await Promise.resolve()
  assert.equal(ran, false, '名称写入尚未完成就改了行号')
  assert.equal(state.structureBusy.value, true)

  gate.resolve()
  await running
  assert.equal(ran, true)
  assert.equal(state.structureBusy.value, false)
})

await test('行样式按钮在共用写锁期间全部禁用', () => {
  const clicks = [...SRC.matchAll(/@click="toggleRow\(/g)]
  assert.equal(clicks.length, 4)
  for (const click of clicks) {
    const start = SRC.lastIndexOf('<el-button', click.index)
    assert.match(SRC.slice(start, click.index), /:disabled="reportWriteBusy/)
  }
})

await test('列口径写入在途时，插删列与第二次口径选择都不会发出', async () => {
  const gate = deferred()
  const changes = []
  const state = sharedState()
  state.api = {
    ...state.api,
    updateCol(...args) {
      changes.push(args)
      return gate.promise
    },
  }
  const { changeColKind, insertCol } = buildFunctions([
    'withStructureBusy', 'changeColKind', 'insertCol',
  ], state)
  const col = { col_no: 2, kind: 'TEXT' }

  const saving = changeColKind(col, 'CURRENCY')
  assert.equal(state.reportWriteBusy.value, true)
  await insertCol(2)
  await changeColKind(col, 'PERCENT')

  assert.equal(state.calls.addCols.length, 0, '在途时仍发出了插列请求')
  assert.equal(changes.length, 1, '同一列口径被重复提交')
  assert.deepEqual(changes[0], [11, 2, { kind: 'CURRENCY' }, 7])

  gate.resolve({})
  await saving
  assert.equal(col.kind, 'CURRENCY')
  assert.equal(state.reportWriteBusy.value, false)
  assert.equal(state.calls.loads.length, 1)
})

await test('列口径被拒后的错误提示未关，写锁也不提前释放', async () => {
  const alertGate = deferred()
  const state = sharedState()
  let alerts = 0
  state.api = {
    ...state.api,
    updateCol: () => Promise.reject(new Error('口径不一致')),
  }
  state.ElMessageBox = {
    ...state.ElMessageBox,
    alert() {
      alerts++
      return alertGate.promise
    },
  }
  const { changeColKind, insertCol } = buildFunctions([
    'withStructureBusy', 'changeColKind', 'insertCol',
  ], state)
  const col = { col_no: 2, kind: 'TEXT' }

  const saving = changeColKind(col, 'CURRENCY')
  await waitUntil(() => alerts === 1, '没有打开口径失败提示')
  await insertCol(2)
  assert.equal(state.calls.addCols.length, 0)
  assert.equal(state.reportWriteBusy.value, true)
  assert.equal(col.kind, 'TEXT')

  alertGate.resolve()
  await saving
  assert.equal(state.reportWriteBusy.value, false)
  assert.equal(col.kind, 'TEXT')
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  report_write_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
