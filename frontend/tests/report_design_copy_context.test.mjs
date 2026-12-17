/**
 * 进入报表设计模式前复制内置报表的上下文边界。
 *
 * fork 或随后刷新模板列表的请求在途时，如果用户切了报表、账套或离开页面，
 * 旧响应不能抢回当前选择、改写地址，也不能覆盖新账套的模板列表。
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

function makeHarness(handlers = {}) {
  const calls = { forks: [], templates: [], routes: [], loads: [], visible: [] }
  const templateId = ref(11)
  const store = { bookId: 7 }
  const allTemplates = ref([{ id: 11, name: '内置报表' }, { id: 13, name: '另一张' }])
  const designMode = ref(false)
  const fitMode = ref(false)
  const editing = ref(null)
  const api = {
    forkTemplate(...args) {
      calls.forks.push(args)
      return (handlers.fork || (async () => ({ id: 12 })))(...args)
    },
    templates(...args) {
      calls.templates.push(args)
      return (handlers.templates || (async () => [{ id: 12, name: '私有副本' }]))(...args)
    },
  }
  const router = { replace(path) { calls.routes.push(path) } }
  const visibleTemplates = (items, selected) => {
    calls.visible.push([items, selected])
    return items
  }
  const functions = new Function('deps', `
    let viewAlive = true
    const {
      templateId, store, allTemplates, designMode, fitMode, editing,
      api, router, visibleTemplates, onDesignToggle,
    } = deps
    ${[
      'currentReportSelection', 'sameReportSelection',
      'reportCopyContext', 'sameReportCopyContext',
      'ensureOwnCopy', 'toggleDesignMode',
    ].map(grabFn).join('\n')}
    return {
      ensureOwnCopy,
      toggleDesignMode,
      unmount() { viewAlive = false },
    }
  `)({
    templateId,
    store,
    allTemplates,
    designMode,
    fitMode,
    editing,
    api,
    router,
    visibleTemplates,
    onDesignToggle() {
      calls.loads.push({
        designMode: designMode.value,
        templateId: templateId.value,
      })
    },
  })
  return {
    ...functions,
    templateId,
    store,
    allTemplates,
    designMode,
    fitMode,
    editing,
    calls,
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

console.log('== 复制当前报表 ==')

await test('fork 成功后切换到私有副本并刷新本账套列表', async () => {
  const page = makeHarness()
  assert.equal(await page.ensureOwnCopy(), true)

  assert.deepEqual(page.calls.forks, [[11, 7]])
  assert.equal(page.templateId.value, 12)
  assert.deepEqual(page.calls.routes, ['/reports/12'])
  assert.deepEqual(page.calls.templates, [[7]])
  assert.equal(page.calls.visible.at(-1)[1], 12)
})

await test('本来就是私有副本时不再刷新列表', async () => {
  const page = makeHarness({ fork: async () => ({ id: 11 }) })
  assert.equal(await page.ensureOwnCopy(), true)

  assert.equal(page.templateId.value, 11)
  assert.equal(page.calls.templates.length, 0)
  assert.equal(page.calls.routes.length, 0)
})

await test('fork 期间已切到另一张报表，不抢回选择也不改模板列表', async () => {
  const reply = deferred()
  const page = makeHarness({ fork: () => reply.promise })
  const running = page.ensureOwnCopy()

  page.templateId.value = 13
  reply.resolve({ id: 12 })
  assert.equal(await running, false)

  assert.equal(page.templateId.value, 13)
  assert.equal(page.calls.templates.length, 0)
  assert.equal(page.calls.routes.length, 0)
})

await test('fork 期间已切账套，不把原账套副本带到新账套', async () => {
  const reply = deferred()
  const page = makeHarness({ fork: () => reply.promise })
  const running = page.ensureOwnCopy()

  page.store.bookId = 8
  reply.resolve({ id: 12 })
  assert.equal(await running, false)

  assert.equal(page.templateId.value, 11)
  assert.equal(page.calls.templates.length, 0)
  assert.equal(page.calls.routes.length, 0)
})

for (const [label, leave] of [
  ['切换报表', (page) => { page.templateId.value = 13 }],
  ['切换账套', (page) => { page.store.bookId = 8 }],
]) {
  await test(`模板列表等待期间${label}，旧响应不能覆盖新页面列表`, async () => {
    const reply = deferred()
    const page = makeHarness({ templates: () => reply.promise })
    const original = page.allTemplates.value
    const running = page.ensureOwnCopy()
    await waitUntil(() => page.calls.templates.length === 1, '没有发出模板列表请求')
    leave(page)
    reply.resolve([{ id: 12, name: '私有副本' }])
    assert.equal(await running, false)

    assert.equal(page.allTemplates.value, original)
  })
}

await test('fork 返回前页面已卸载，不改当前选择、地址或列表', async () => {
  const reply = deferred()
  const page = makeHarness({ fork: () => reply.promise })
  const running = page.ensureOwnCopy()

  page.unmount()
  reply.resolve({ id: 12 })
  assert.equal(await running, false)

  assert.equal(page.templateId.value, 11)
  assert.equal(page.calls.templates.length, 0)
  assert.equal(page.calls.routes.length, 0)
})

await test('模板列表返回前页面已卸载，不写回本地列表', async () => {
  const reply = deferred()
  const page = makeHarness({ templates: () => reply.promise })
  const original = page.allTemplates.value
  const running = page.ensureOwnCopy()

  page.unmount()
  reply.resolve([{ id: 12, name: '私有副本' }])
  assert.equal(await running, false)

  assert.equal(page.allTemplates.value, original)
})

console.log('\n== 设计模式入口 ==')

await test('复制成功后进入设计模式并重读新副本', async () => {
  const page = makeHarness()
  await page.toggleDesignMode()

  assert.equal(page.designMode.value, true)
  assert.deepEqual(page.calls.loads, [{ designMode: true, templateId: 12 }])
})

await test('fork 失败仍退回查看模式，不重读也不能误进设计态', async () => {
  const page = makeHarness({ fork: async () => { throw new Error('500') } })
  await page.toggleDesignMode()

  assert.equal(page.designMode.value, false)
  assert.equal(page.calls.loads.length, 0)
})

await test('fork 期间切走时不留在设计模式，也不重读新报表', async () => {
  const reply = deferred()
  const page = makeHarness({ fork: () => reply.promise })
  const running = page.toggleDesignMode()

  page.templateId.value = 13
  reply.resolve({ id: 12 })
  await running

  assert.equal(page.designMode.value, false)
  assert.equal(page.templateId.value, 13)
  assert.equal(page.calls.loads.length, 0)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  report_design_copy_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
