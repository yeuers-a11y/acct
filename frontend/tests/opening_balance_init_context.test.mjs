/**
 * 期初余额页的初始化向导回调上下文。
 *
 * 向导更新后要补拉初始化状态再重读期初表。等待期间如果已经切账套、
 * 换年度、离开页面，或绕一圈又切回原范围，旧回调不能清掉当前页。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/book/OpeningBalance.vue', import.meta.url), 'utf8')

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

function makeHarness(loadInit = async () => ({})) {
  const calls = { init: [], loads: [] }
  const store = {
    bookId: 7,
    currentYear: 2026,
    loadInit(bookId, year) {
      calls.init.push([bookId, year])
      return loadInit(bookId, year)
    },
  }
  const functions = new Function('deps', `
    let viewAlive = true
    let pageContextVersion = 0
    const { store, load } = deps
    ${['pageContext', 'samePageContext', 'invalidatePageContext', 'onInitUpdated']
      .map(grabFn).join('\n')}
    return {
      onInitUpdated,
      invalidatePageContext,
      unmount() {
        viewAlive = false
        invalidatePageContext()
      },
    }
  `)({
    store,
    async load() { calls.loads.push([store.bookId, store.currentYear]) },
  })
  return { ...functions, store, calls }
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

console.log('== 初始化更新后的重读 ==')

await test('向导回传明确范围时，只按该范围刷新并重读当前表格', async () => {
  const page = makeHarness()
  await page.onInitUpdated({ book_id: 7, year: 2026, subjects_ready: true })

  assert.deepEqual(page.calls.init, [[7, 2026]])
  assert.deepEqual(page.calls.loads, [[7, 2026]])
})

await test('旧向导没有带范围时，固定入口处的当前账套和年度', async () => {
  const reply = deferred()
  const page = makeHarness(() => reply.promise)
  const running = page.onInitUpdated({ subjects_ready: true })

  page.store.bookId = 8
  page.store.currentYear = 2027
  page.invalidatePageContext()
  reply.resolve({})
  await running

  assert.deepEqual(page.calls.init, [[7, 2026]])
  assert.equal(page.calls.loads.length, 0)
})

await test('回传范围已不是当前页面时不发请求，也不刷新新页面', async () => {
  const page = makeHarness()
  page.store.bookId = 8
  page.store.currentYear = 2027

  await page.onInitUpdated({ book_id: 7, year: 2026, subjects_ready: true })

  assert.equal(page.calls.init.length, 0)
  assert.equal(page.calls.loads.length, 0)
})

for (const [label, leave] of [
  ['切账套', (page) => { page.store.bookId = 8 }],
  ['换年度', (page) => { page.store.currentYear = 2027 }],
]) {
  await test(`补拉状态期间${label}，旧回调不重读新页面`, async () => {
    const reply = deferred()
    const page = makeHarness(() => reply.promise)
    const running = page.onInitUpdated({ book_id: 7, year: 2026 })
    leave(page)
    page.invalidatePageContext()
    reply.resolve({})
    await running

    assert.deepEqual(page.calls.init, [[7, 2026]])
    assert.equal(page.calls.loads.length, 0)
  })
}

await test('离开后又切回同一账套和年度，旧回调仍不能清掉重新录入的数据', async () => {
  const reply = deferred()
  const page = makeHarness(() => reply.promise)
  const running = page.onInitUpdated({ book_id: 7, year: 2026 })

  page.store.bookId = 8
  page.invalidatePageContext()
  page.store.bookId = 7
  page.invalidatePageContext()
  reply.resolve({})
  await running

  assert.deepEqual(page.calls.init, [[7, 2026]])
  assert.equal(page.calls.loads.length, 0)
})

await test('页面卸载后补拉的初始化状态回来，不再触发重读', async () => {
  const reply = deferred()
  const page = makeHarness(() => reply.promise)
  const running = page.onInitUpdated({ book_id: 7, year: 2026 })

  page.unmount()
  reply.resolve({})
  await running

  assert.equal(page.calls.loads.length, 0)
})

await test('脱离页面后才到达的向导回调直接忽略', async () => {
  const page = makeHarness()
  page.unmount()
  await page.onInitUpdated({ book_id: 7, year: 2026 })

  assert.equal(page.calls.init.length, 0)
  assert.equal(page.calls.loads.length, 0)
})

await test('切换账套和年度的监听都会立即让在途页面上下文失效', () => {
  assert.match(
    PAGE,
    /watch\(\(\) => store\.bookId, \(\) => \{ invalidatePageContext\(\); warnDiscarded\(\); load\(\) \}\)/
  )
  assert.match(
    PAGE,
    /watch\(\(\) => store\.currentYear, \(\) => \{ invalidatePageContext\(\); warnDiscarded\(\); load\(\) \}\)/
  )
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  opening_balance_init_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
