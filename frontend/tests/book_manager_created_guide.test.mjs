/**
 * 新建账套后的自动初始化向导标记。
 *
 * 标记要跨过一次由切换新账套引起的重挂载，但用户关闭向导后必须消费掉，
 * 否则在同一路由里刷新页面或切换账套时还会再次自动弹出已经搁置的向导。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/book/BookManager.vue', import.meta.url), 'utf8')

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

function makeStore(initial = {}) {
  const calls = { markers: [] }
  const store = {
    books: initial.books || [],
    lastCreatedBookId: initial.lastCreatedBookId || 0,
    currentBook: { id: 9, years: [{ year: 2026 }] },
    currentPeriod: { year: 2026 },
    setLastCreatedBook(id) {
      calls.markers.push(id)
      store.lastCreatedBookId = id
    },
  }
  return { store, calls }
}

function makePage(store) {
  const initVisible = { value: false }
  const initBookId = { value: 0 }
  const picked = {}
  const hasCleanup = /function clearCreatedGuideWhenClosed\s*\(/.test(PAGE)
  const cleanup = hasCleanup
    ? grabFn('clearCreatedGuideWhenClosed')
    : 'function clearCreatedGuideWhenClosed() {}'
  const page = new Function('deps', `
    const { store, initVisible, initBookId, picked } = deps
    ${grabFn('syncBookView')}
    ${cleanup}
    return {
      syncBookView,
      notifyVisible(value) { clearCreatedGuideWhenClosed(value) },
    }
  `)({ store, initVisible, initBookId, picked })
  return { ...page, initVisible, initBookId }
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

console.log('== 新建账套后的自动向导 ==')

await test('关闭自动打开的向导后消费标记，重挂载不再重复弹出', async () => {
  const { store, calls } = makeStore({
    books: [{ id: 9 }], lastCreatedBookId: 9,
  })
  const page = makePage(store)

  page.syncBookView()
  assert.equal(page.initVisible.value, true)
  assert.equal(page.initBookId.value, 9)
  assert.equal(store.lastCreatedBookId, 9, '打开向导时标记不能先被清掉')

  page.notifyVisible(false)
  assert.equal(store.lastCreatedBookId, 0)
  assert.deepEqual(calls.markers, [0])

  const remounted = makePage(store)
  remounted.syncBookView()
  assert.equal(remounted.initVisible.value, false)
  assert.equal(remounted.initBookId.value, 0)
})

await test('标记账套尚未进入列表时保留标记，列表到位后仍能接回向导', async () => {
  const { store } = makeStore({ books: [], lastCreatedBookId: 9 })
  const page = makePage(store)

  page.syncBookView()
  assert.equal(page.initVisible.value, false)
  assert.equal(store.lastCreatedBookId, 9)

  store.books = [{ id: 9 }]
  page.syncBookView()
  assert.equal(page.initVisible.value, true)
  assert.equal(page.initBookId.value, 9)
})

await test('关闭的是另一本账的向导时，不清掉刚建账套的标记', async () => {
  const { store, calls } = makeStore({
    books: [{ id: 8 }, { id: 9 }], lastCreatedBookId: 9,
  })
  const page = makePage(store)
  page.initBookId.value = 8

  page.notifyVisible(false)

  assert.equal(store.lastCreatedBookId, 9)
  assert.deepEqual(calls.markers, [])
})

await test('关闭监听确实绑定在向导可见状态上', () => {
  assert.match(PAGE, /watch\(initVisible, clearCreatedGuideWhenClosed\)/)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  book_manager_created_guide: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
