/**
 * 报表模板列表的加载与写操作上下文。
 *
 * 列表只接受发起账套的最新结果；改名、删除在确认框期间切账套必须中止，
 * 请求已发出则只完成原账套写入，不刷新或污染当前页面。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/views/report/ReportList.vue', import.meta.url), 'utf8')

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

function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

async function waitUntil(predicate, message) {
  for (let attempt = 0; attempt < 20; attempt++) {
    if (predicate()) return
    await new Promise((resolve) => setImmediate(resolve))
  }
  assert.fail(message)
}

const STALE = Symbol('stale')

function makeHarness() {
  const requests = {
    lists: [deferred(), deferred()],
    prompts: [deferred(), deferred()],
    writes: [deferred(), deferred()],
  }
  const calls = {
    lists: [], updates: [], deletes: [], prompts: 0, confirms: 0,
    successes: [], warnings: [], loads: 0,
  }
  const state = {
    store: { bookId: 7, canWrite: true },
    templates: { value: [{ id: 101, name: '当前报表' }] },
    renamingId: { value: null },
    removingId: { value: null },
    visibleTemplates: (items) => items,
    ElMessage: {
      success(message) { calls.successes.push(message) },
      warning(message) { calls.warnings.push(message) },
    },
  }
  let seq = 0
  const run = (task) => {
    const mine = ++seq
    return task().then((value) => (mine === seq ? value : STALE))
  }
  const api = {
    templates(...args) {
      calls.lists.push(args)
      return requests.lists[calls.lists.length - 1].promise
    },
    updateTemplate(...args) {
      calls.updates.push(args)
      return requests.writes[calls.updates.length - 1].promise
    },
    deleteTemplate(...args) {
      calls.deletes.push(args)
      return requests.writes[calls.deletes.length - 1].promise
    },
  }
  const ElMessageBox = {
    prompt() {
      calls.prompts++
      return requests.prompts[calls.prompts - 1].promise
    },
    confirm() {
      calls.confirms++
      return requests.prompts[calls.confirms - 1].promise
    },
  }
  const functions = new Function('deps', `
    const {
      store, templates, renamingId, removingId, visibleTemplates,
      api, ElMessage, ElMessageBox, run, isStale,
    } = deps
    let alive = true
    ${['load', 'renameTemplate', 'removeTemplate'].map((name) => grabFn(name, SRC)).join('\n')}
    return {
      load, renameTemplate, removeTemplate,
      unmount() { alive = false },
    }
  `)({
    ...state,
    run,
    isStale: (value) => value === STALE,
    api,
    ElMessageBox,
  })
  return { ...functions, ...state, calls, requests }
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

console.log('== 列表加载 ==')

await test('旧账套的模板列表晚回时不覆盖已经切换的新页面', async () => {
  const harness = makeHarness()
  const loading = harness.load()
  harness.store.bookId = 8
  harness.requests.lists[0].resolve([{ id: 1, name: '旧账套' }])
  await loading
  assert.deepEqual(harness.calls.lists[0], [7])
  assert.equal(harness.templates.value[0].name, '当前报表')
})

await test('连续刷新模板列表时只采纳最后一趟', async () => {
  const harness = makeHarness()
  const old = harness.load()
  const fresh = harness.load()
  harness.requests.lists[1].resolve([{ id: 2, name: '新列表' }])
  await fresh
  harness.requests.lists[0].resolve([{ id: 1, name: '旧列表' }])
  await old
  assert.deepEqual(harness.templates.value, [{ id: 2, name: '新列表' }])
})

console.log('== 重命名 ==')

await test('确认改名期间切账套时不提交原确认', async () => {
  const harness = makeHarness()
  const running = harness.renameTemplate({ id: 101, name: '旧名字' })
  await Promise.resolve()
  harness.store.bookId = 8
  harness.requests.prompts[0].resolve({ value: '新名字' })
  await running
  assert.equal(harness.calls.updates.length, 0)
  assert.equal(harness.renamingId.value, null)
  assert.match(harness.calls.warnings.join('\n'), /账套已切换/)
})

await test('改名请求在途切账套时仍写原账套，但不动当前列表', async () => {
  const harness = makeHarness()
  const row = { id: 101, name: '旧名字' }
  const running = harness.renameTemplate(row)
  await waitUntil(() => harness.calls.prompts === 1, '没有打开改名框')
  harness.requests.prompts[0].resolve({ value: '新名字' })
  await waitUntil(() => harness.calls.updates.length === 1, '没有发出改名请求')
  harness.store.bookId = 8
  harness.requests.writes[0].resolve({})
  await running
  assert.deepEqual(harness.calls.updates[0], [101, { name: '新名字' }, 7])
  assert.equal(row.name, '旧名字')
  assert.equal(harness.renamingId.value, null)
})

await test('改名确认等待期间离页，不再提交改名请求', async () => {
  const harness = makeHarness()
  const running = harness.renameTemplate({ id: 101, name: '旧名字' })
  await waitUntil(() => harness.calls.prompts === 1, '没有打开改名框')
  harness.unmount()
  harness.requests.prompts[0].resolve({ value: '新名字' })
  await new Promise((resolve) => setImmediate(resolve))
  if (harness.calls.updates.length > 0) {
    harness.requests.writes[harness.calls.updates.length - 1].resolve({})
  }
  await running

  assert.equal(harness.calls.updates.length, 0)
  assert.equal(harness.renamingId.value, null)
})

await test('改名请求离页后不再更新列表或提示', async () => {
  const harness = makeHarness()
  const row = { id: 101, name: '旧名字' }
  const running = harness.renameTemplate(row)
  await waitUntil(() => harness.calls.prompts === 1, '没有打开改名框')
  harness.requests.prompts[0].resolve({ value: '新名字' })
  await waitUntil(() => harness.calls.updates.length === 1, '没有发出改名请求')
  harness.unmount()
  harness.requests.writes[0].resolve({})
  await running

  assert.equal(harness.templates.value[0].name, '当前报表')
  assert.equal(harness.calls.successes.length, 0)
  assert.equal(harness.renamingId.value, null)
})

await test('改名期间列表被刷新后，成功结果仍要更新当前行', async () => {
  const harness = makeHarness()
  const row = harness.templates.value[0]
  const running = harness.renameTemplate(row)
  await waitUntil(() => harness.calls.prompts === 1, '没有打开改名框')

  const reloading = harness.load()
  harness.requests.lists[0].resolve([{ id: 101, name: '旧名字' }])
  await reloading
  assert.notEqual(harness.templates.value[0], row, '列表应换成新的行对象')

  harness.requests.prompts[0].resolve({ value: '新名字' })
  await waitUntil(() => harness.calls.updates.length === 1, '没有发出改名请求')
  harness.requests.writes[0].resolve({})
  await running

  assert.equal(harness.templates.value[0].name, '新名字')
  assert.deepEqual(harness.calls.updates[0], [101, { name: '新名字' }, 7])
})

await test('点名框还在时重复点重命名只开一次', async () => {
  const harness = makeHarness()
  const first = harness.renameTemplate({ id: 101, name: '旧名字' })
  await Promise.resolve()
  await harness.renameTemplate({ id: 101, name: '旧名字' })
  assert.equal(harness.calls.prompts, 1)
  harness.requests.prompts[0].resolve(null)
  await first
})

console.log('== 删除 ==')

await test('删除确认期间切账套时不删除原报表', async () => {
  const harness = makeHarness()
  const running = harness.removeTemplate({ id: 101, name: '待删报表' })
  await Promise.resolve()
  harness.store.bookId = 8
  harness.requests.prompts[0].resolve()
  await running
  assert.equal(harness.calls.deletes.length, 0)
  assert.equal(harness.removingId.value, null)
  assert.match(harness.calls.warnings.join('\n'), /账套已切换/)
})

await test('删除请求在途切账套时只完成原账套删除，不刷新新列表', async () => {
  const harness = makeHarness()
  const running = harness.removeTemplate({ id: 101, name: '待删报表' })
  await waitUntil(() => harness.calls.confirms === 1, '没有打开删除确认框')
  harness.requests.prompts[0].resolve()
  await waitUntil(() => harness.calls.deletes.length === 1, '没有发出删除请求')
  harness.store.bookId = 8
  harness.requests.writes[0].resolve()
  await running
  assert.deepEqual(harness.calls.deletes[0], [101, 7])
  assert.equal(harness.calls.lists.length, 0)
  assert.equal(harness.removingId.value, null)
  assert.match(harness.calls.successes.join('\n'), /原账套/)
})

await test('删除确认等待期间离页，不再删除原报表', async () => {
  const harness = makeHarness()
  const running = harness.removeTemplate({ id: 101, name: '待删报表' })
  await waitUntil(() => harness.calls.confirms === 1, '没有打开删除确认框')
  harness.unmount()
  harness.requests.prompts[0].resolve()
  await new Promise((resolve) => setImmediate(resolve))
  if (harness.calls.deletes.length > 0) {
    harness.requests.writes[harness.calls.deletes.length - 1].resolve()
  }
  await new Promise((resolve) => setImmediate(resolve))
  if (harness.calls.lists.length > 0) {
    harness.requests.lists[harness.calls.lists.length - 1].resolve([])
  }
  await running

  assert.equal(harness.calls.deletes.length, 0)
  assert.equal(harness.removingId.value, null)
})

await test('删除请求离页后不再刷新旧列表或提示', async () => {
  const harness = makeHarness()
  const running = harness.removeTemplate({ id: 101, name: '待删报表' })
  await waitUntil(() => harness.calls.confirms === 1, '没有打开删除确认框')
  harness.requests.prompts[0].resolve()
  await waitUntil(() => harness.calls.deletes.length === 1, '没有发出删除请求')
  harness.unmount()
  harness.requests.writes[0].resolve()
  await new Promise((resolve) => setImmediate(resolve))
  if (harness.calls.lists.length > 0) {
    harness.requests.lists[harness.calls.lists.length - 1].resolve([])
  }
  await running

  assert.equal(harness.calls.lists.length, 0)
  assert.equal(harness.calls.successes.length, 0)
  assert.equal(harness.removingId.value, null)
})

await test('删除确认框还在时重复点删除只开一次', async () => {
  const harness = makeHarness()
  const row = { id: 101, name: '待删报表' }
  const first = harness.removeTemplate(row)
  await Promise.resolve()
  await harness.removeTemplate(row)
  assert.equal(harness.calls.confirms, 1)
  harness.requests.prompts[0].resolve()
  await waitUntil(() => harness.calls.deletes.length === 1, '没有发出删除请求')
  harness.requests.writes[0].resolve()
  await waitUntil(() => harness.calls.lists.length === 1, '删除后没有刷新列表')
  harness.requests.lists[0].resolve([])
  await first
})

await test('列表回包在离页后不再写回旧页面', async () => {
  const harness = makeHarness()
  const running = harness.load()
  harness.unmount()
  harness.requests.lists[0].resolve([{ id: 102, name: '晚回列表' }])
  await running

  assert.deepEqual(harness.templates.value, [{ id: 101, name: '当前报表' }])
})

await test('报表列表卸载钩子会停止迟到回包副作用', () => {
  assert.match(SRC, /onBeforeUnmount\(\(\) => \{\s*alive = false\s*invalidate\(\)\s*\}\)/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
