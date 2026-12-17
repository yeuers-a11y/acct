/**
 * 报表写操作离开页面后的上下文失效。
 *
 * 确认框或接口可以先于用户切页存在；页面已经卸载后，旧操作即使服务端
 * 完成，也不能再跳地址、重载旧实例、写本地列表或提示当前页面。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/report/ReportView.vue', import.meta.url), 'utf8')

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

const CONTEXT_HELPERS = [
  'currentReportSelection',
  'sameReportSelection',
].map(grabFn).join('\n')

function deferred() {
  let resolve
  let reject
  const promise = new Promise((done, fail) => {
    resolve = done
    reject = fail
  })
  return { promise, resolve, reject }
}

function ref(value) {
  return { value }
}

async function waitUntil(predicate, message) {
  for (let attempt = 0; attempt < 20; attempt++) {
    if (predicate()) return
    await new Promise((resolve) => setImmediate(resolve))
  }
  assert.fail(message)
}

function makeDeleteHarness(handlers = {}) {
  const calls = {
    deletes: [], templates: [], routes: [], loads: [],
    resets: 0, successes: [], warnings: [],
  }
  const templateId = ref(11)
  const template = ref({ id: 11, name: '原报表', is_builtin: false })
  const allTemplates = ref([template.value, { id: 12, name: '另一张' }])
  const templateMetaBusy = ref(false)
  const reportWriteBusy = { get value() { return templateMetaBusy.value } }
  const store = { bookId: 7, periodId: 202612, canWrite: true }
  const api = {
    deleteTemplate(...args) {
      calls.deletes.push(args)
      return (handlers.delete || (async () => ({})))(...args)
    },
    templates(...args) {
      calls.templates.push(args)
      return (handlers.templates || (async () => []))(...args)
    },
  }
  const ElMessageBox = {
    confirm(...args) {
      return (handlers.confirm || (async () => true))(...args)
    },
  }
  const ElMessage = {
    success(message) { calls.successes.push(message) },
    warning(message) { calls.warnings.push(message) },
  }
  const functions = new Function('deps', `
    let viewAlive = true
    const {
      templateId, template, allTemplates, templateMetaBusy, reportWriteBusy,
      store, api, ElMessageBox, ElMessage, router, visibleTemplates,
      dirtyKeysReset, load,
    } = deps
    ${CONTEXT_HELPERS}
    ${grabFn('deleteCurrentTemplate')}
    return {
      deleteCurrentTemplate,
      currentReportSelection,
      sameReportSelection,
      unmount() { viewAlive = false },
    }
  `)({
    templateId,
    template,
    allTemplates,
    templateMetaBusy,
    reportWriteBusy,
    store,
    api,
    ElMessageBox,
    ElMessage,
    router: { replace(path) { calls.routes.push(path) } },
    visibleTemplates: (items) => items,
    dirtyKeysReset() { calls.resets += 1 },
    async load() { calls.loads.push(templateId.value) },
  })
  return {
    ...functions,
    calls,
    templateId,
    template,
    allTemplates,
    templateMetaBusy,
    store,
  }
}

function makeSaveHarness(handlers = {}) {
  const save = deferred()
  const calls = { saves: [], loads: [], successes: [], alerts: [] }
  const savingCells = ref(false)
  const reportWriteBusy = { get value() { return savingCells.value } }
  const store = { bookId: 7 }
  const templateId = ref(11)
  const dirty = { '1:1': '公式' }
  const api = {
    saveCells(...args) {
      calls.saves.push(args)
      return (handlers.save || (() => save.promise))(...args)
    },
  }
  const ElMessage = {
    info() {},
    success(message) { calls.successes.push(message) },
  }
  const ElMessageBox = {
    alert(...args) { calls.alerts.push(args); return Promise.resolve() },
  }
  const functions = new Function('deps', `
    let viewAlive = true
    const {
      savingCells, reportWriteBusy, store, templateId, dirty, api,
      ElMessage, ElMessageBox, load,
    } = deps
    ${grabFn('dirtyKeysReset')}
    ${CONTEXT_HELPERS}
    ${grabFn('saveAll')}
    return {
      saveAll,
      unmount() { viewAlive = false },
    }
  `)({
    savingCells,
    reportWriteBusy,
    store,
    templateId,
    dirty,
    api,
    ElMessage,
    ElMessageBox,
    async load(keepDirty) { calls.loads.push(keepDirty) },
  })
  return {
    ...functions,
    calls,
    dirty,
    savingCells,
    store,
    templateId,
    resolveSave: (value) => save.resolve(value),
    rejectSave: (error) => save.reject(error),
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

console.log('== 统一上下文 ==')

await test('页面卸载后当前报表上下文立即失效', async () => {
  const page = makeDeleteHarness()
  const context = page.currentReportSelection()
  assert.equal(context.alive, true)
  assert.equal(page.sameReportSelection(context), true)
  page.unmount()

  assert.equal(page.sameReportSelection(context), false)
})

console.log('\n== 删除报表 ==')

await test('删除确认期间离开页面，确认后不再发删除请求', async () => {
  const answer = deferred()
  let confirms = 0
  const page = makeDeleteHarness({
    confirm: () => {
      confirms += 1
      return answer.promise
    },
  })
  const running = page.deleteCurrentTemplate()
  await waitUntil(() => confirms === 1, '没有打开删除确认框')
  page.unmount()
  answer.resolve(true)
  await running

  assert.equal(page.calls.deletes.length, 0)
  assert.equal(page.templateMetaBusy.value, false)
})

await test('删除请求在途离开页面，响应回来后不再刷新列表或跳地址', async () => {
  const reply = deferred()
  const page = makeDeleteHarness({ delete: () => reply.promise })
  const running = page.deleteCurrentTemplate()
  await waitUntil(() => page.calls.deletes.length === 1, '没有发出删除请求')

  page.unmount()
  reply.resolve({})
  await running

  assert.deepEqual(page.calls.deletes, [[11, 7]])
  assert.equal(page.calls.templates.length, 0)
  assert.equal(page.calls.routes.length, 0)
  assert.equal(page.calls.loads.length, 0)
  assert.equal(page.templateMetaBusy.value, false)
})

await test('删除后的模板列表等待期间离开页面，旧列表不再写回', async () => {
  const reply = deferred()
  const page = makeDeleteHarness({ templates: () => reply.promise })
  const running = page.deleteCurrentTemplate()
  await waitUntil(() => page.calls.templates.length === 1, '没有刷新模板列表')

  page.unmount()
  reply.resolve([{ id: 12, name: '另一张' }])
  await running

  assert.equal(page.calls.routes.length, 0)
  assert.equal(page.calls.loads.length, 0)
  assert.equal(page.calls.resets, 0)
  assert.equal(page.templateMetaBusy.value, false)
})

await test('删除后的模板列表失败晚回，不再把用户送去报表列表', async () => {
  const reply = deferred()
  const page = makeDeleteHarness({ templates: () => reply.promise })
  const running = page.deleteCurrentTemplate()
  await waitUntil(() => page.calls.templates.length === 1, '没有刷新模板列表')

  page.unmount()
  reply.reject(new Error('500'))
  await running

  assert.equal(page.calls.routes.length, 0)
  assert.equal(page.calls.successes.length, 0)
})

console.log('\n== 公式保存 ==')

await test('公式保存成功后页面已卸载，不清改动也不重载旧实例', async () => {
  const page = makeSaveHarness()
  const running = page.saveAll()
  await waitUntil(() => page.calls.saves.length === 1, '没有发出公式保存')

  page.unmount()
  page.resolveSave({})
  await running

  assert.deepEqual(page.dirty, { '1:1': '公式' })
  assert.equal(page.calls.loads.length, 0)
  assert.equal(page.calls.successes.length, 0)
  assert.equal(page.savingCells.value, false)
})

await test('公式保存失败后页面已卸载，不弹旧报表的失败框', async () => {
  const page = makeSaveHarness({
    save: () => Promise.reject({ response: { data: { detail: '旧错误' } } }),
  })
  const running = page.saveAll()
  page.unmount()
  await running

  assert.equal(page.calls.alerts.length, 0)
  assert.deepEqual(page.dirty, { '1:1': '公式' })
  assert.equal(page.savingCells.value, false)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  report_write_unmount_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
