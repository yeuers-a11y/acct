/**
 * 科目树换账套/年度时的清空规则。
 *
 * 同一范围刷新失败可以保留上一份树；换到另一本账或另一年度则必须先清空，
 * 否则请求失败后会把旧年度的科目留在新标题下，仍可被编辑或删除。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/subject/SubjectTree.vue', import.meta.url), 'utf8')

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

function makeHarness(handler) {
  const calls = { asks: [] }
  const store = { bookId: 7 }
  const year = { value: 2026 }
  const tree = { value: [] }
  const api = {
    subjectTree(...args) {
      calls.asks.push(args)
      return handler(...args)
    },
  }
  const load = new Function('deps', `
    let alive = true
    let loadedContext = null
    const { store, year, tree, api, run, isStale } = deps
    ${grabFn('load')}
    return load
  `)({
    store,
    year,
    tree,
    api,
    run: (task) => task(),
    isStale: () => false,
  })
  return { load, calls, store, year, tree }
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

console.log('== 科目树范围切换 ==')

await test('同一范围刷新期间保留旧树，成功后换成新结果', async () => {
  const second = deferred()
  let calls = 0
  const page = makeHarness(() => (calls++ === 0
    ? Promise.resolve([{ id: 1, name: '旧树' }])
    : second.promise))
  await page.load()
  assert.deepEqual(page.tree.value, [{ id: 1, name: '旧树' }])

  const reloading = page.load()
  assert.deepEqual(page.tree.value, [{ id: 1, name: '旧树' }])
  second.resolve([{ id: 2, name: '新树' }])
  await reloading
  assert.deepEqual(page.tree.value, [{ id: 2, name: '新树' }])
})

await test('同范围刷新失败时保留旧树，并由顶部错误条说明', async () => {
  let calls = 0
  const page = makeHarness(() => {
    if (calls++ === 0) return Promise.resolve([{ id: 1, name: '仍在的树' }])
    return Promise.reject(new Error('500'))
  })
  await page.load()
  await page.load()

  assert.deepEqual(page.tree.value, [{ id: 1, name: '仍在的树' }])
})

for (const [label, change] of [
  ['换年度', (page) => { page.year.value = 2027 }],
  ['切账套', (page) => { page.store.bookId = 8 }],
]) {
  await test(`${label}一开始就清空旧树，新请求失败也不恢复旧年度科目`, async () => {
    const failure = deferred()
    let calls = 0
    const page = makeHarness(() => (calls++ === 0
      ? Promise.resolve([{ id: 1, name: '旧年度科目' }])
      : failure.promise))
    await page.load()
    change(page)

    const loading = page.load()
    assert.deepEqual(page.tree.value, [])
    failure.reject(new Error('新范围失败'))
    await loading
    assert.deepEqual(page.tree.value, [])
  })
}

await test('连续切年度时，先发后到的旧年度树不能落到当前年度', async () => {
  const oldReply = deferred()
  const newReply = deferred()
  let calls = 0
  const page = makeHarness(() => {
    if (calls++ === 0) return Promise.resolve([{ id: 0, name: '初始树' }])
    return calls === 2 ? oldReply.promise : newReply.promise
  })
  await page.load()
  page.year.value = 2027
  const oldRun = page.load()
  page.year.value = 2028
  const newRun = page.load()

  oldReply.resolve([{ id: 7, name: '2027 树' }])
  await oldRun
  assert.deepEqual(page.tree.value, [])
  newReply.resolve([{ id: 8, name: '2028 树' }])
  await newRun

  assert.deepEqual(page.tree.value, [{ id: 8, name: '2028 树' }])
  assert.deepEqual(page.calls.asks.slice(-2), [
    [7, { year: 2027 }],
    [7, { year: 2028 }],
  ])
})

await test('没有当前账套或年度时清空树且不发请求', async () => {
  let calls = 0
  const page = makeHarness(() => {
    calls += 1
    return Promise.resolve([])
  })
  page.tree.value = [{ id: 1, name: '旧树' }]
  page.store.bookId = 0
  await page.load()

  assert.deepEqual(page.tree.value, [])
  assert.equal(calls, 0)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  subject_tree_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
