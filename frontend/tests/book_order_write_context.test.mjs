/**
 * 账套磁贴排序的并发与卸载边界。
 *
 * 排序接口是整份顺序覆盖写：上一趟未完成前不能再叠下一趟；
 * 失败只在当前列表仍是这一趟的乐观顺序时回退，不能盖掉后来的布局变化。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/book/BookManager.vue', import.meta.url), 'utf8')
const ORDER_UTIL = fs.readFileSync(
  new URL('../src/utils/bookOrder.js', import.meta.url), 'utf8')

function grabFn(name, source = PAGE) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(source)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const open = source.indexOf('{', source.indexOf('(', match.index))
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
  const promise = new Promise((done, fail) => {
    resolve = done
    reject = fail
  })
  return { promise, resolve, reject }
}

function makeHarness(handlers = {}) {
  const restoreOrder = new Function(`
    ${grabFn('restoreOrder', ORDER_UTIL)}
    return restoreOrder
  `)()
  const calls = { saves: [], errors: [] }
  const store = { books: [{ id: 1 }, { id: 2 }, { id: 3 }] }
  const api = {
    saveBookOrder(ids, movedId) {
      calls.saves.push([ids, movedId])
      return (handlers.saveBookOrder || (async () => ({})))(ids, movedId)
    },
  }
  const page = new Function('deps', `
    let viewAlive = true
    let rollback = null
    let landed = false
    const { ref, store, api, ElMessage,
      groupScope, mergeScope, moveBy, moveDelta, dropInto,
      orderIds, restoreOrder, sameOrder } = deps
    const dragId = ref(0)
    const orderSaving = ref(false)
    ${grabFn('onDragStart')}
    ${grabFn('onDrop')}
    ${grabFn('onDragEnd')}
    ${grabFn('onTileKeydown')}
    return {
      dragId, orderSaving, onDragStart, onDrop, onDragEnd, onTileKeydown,
      unmount() { viewAlive = false },
    }
  `)({
    ref: (value) => ({ value }),
    store,
    api,
    ElMessage: { error(message) { calls.errors.push(message) } },
    groupScope: (books) => ({ members: books }),
    mergeScope: (_books, _scope, members) => members.slice(),
    moveBy: (books, id, delta) => {
      const from = books.findIndex((book) => book.id === id)
      const to = from + delta
      if (from < 0 || to < 0 || to >= books.length) return null
      const next = books.slice()
      ;[next[from], next[to]] = [next[to], next[from]]
      return next
    },
    moveDelta: (event) => event.altKey && event.key === 'ArrowUp' ? -1 : 0,
    dropInto: () => null,
    orderIds: (books) => books.map((book) => book.id),
    restoreOrder,
    sameOrder: (left, right) => String(left.map((book) => book.id))
      === String(right.map((book) => book.id)),
  })
  return { ...page, calls, store }
}

function dragEvent() {
  return {
    dataTransfer: {
      setData() {},
      set effectAllowed(_value) {},
    },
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

await test('排序保存期间键盘快捷键不再叠加第二笔覆盖写', async () => {
  const save = deferred()
  const page = makeHarness({ saveBookOrder: () => save.promise })
  page.onDragStart({ id: 2 }, dragEvent())
  page.store.books = [{ id: 2 }, { id: 1 }, { id: 3 }]
  const dropping = page.onDrop()
  assert.equal(page.orderSaving.value, true)

  page.onTileKeydown({ id: 2 }, { key: 'ArrowUp', altKey: true, preventDefault() {} })
  assert.deepEqual(page.store.books.map((book) => book.id), [2, 1, 3])
  assert.equal(page.calls.saves.length, 1)

  save.resolve({})
  await dropping
  assert.equal(page.orderSaving.value, false)
})

await test('排序保存期间不能再开始新的拖动', async () => {
  const save = deferred()
  const page = makeHarness({ saveBookOrder: () => save.promise })
  page.onDragStart({ id: 2 }, dragEvent())
  page.store.books = [{ id: 2 }, { id: 1 }, { id: 3 }]
  const dropping = page.onDrop()

  let prevented = false
  page.onDragStart({ id: 1 }, { ...dragEvent(), preventDefault() { prevented = true } })
  assert.equal(prevented, true)
  assert.equal(page.dragId.value, 0)

  save.resolve({})
  await dropping
})

await test('排序失败且顺序未变时恢复到拖动前', async () => {
  const page = makeHarness({ saveBookOrder: async () => { throw new Error('失败') } })
  page.onDragStart({ id: 2 }, dragEvent())
  page.store.books = [{ id: 2 }, { id: 1 }, { id: 3 }]
  await page.onDrop()

  assert.deepEqual(page.store.books.map((book) => book.id), [1, 2, 3])
  assert.match(page.calls.errors[0], /已还原/)
})

await test('排序失败前列表已被别的布局变化改写，不拿旧快照覆盖', async () => {
  const save = deferred()
  const page = makeHarness({ saveBookOrder: () => save.promise })
  page.onDragStart({ id: 2 }, dragEvent())
  page.store.books = [{ id: 2 }, { id: 1 }, { id: 3 }]
  const dropping = page.onDrop()

  page.store.books = [{ id: 3 }, { id: 2 }, { id: 1 }]
  save.reject(new Error('失败'))
  await dropping

  assert.deepEqual(page.store.books.map((book) => book.id), [3, 2, 1])
  assert.match(page.calls.errors[0], /列表已变化/)
})

await test('排序失败前只是换了分组，恢复顺序时保留新分组', async () => {
  const save = deferred()
  const page = makeHarness({ saveBookOrder: () => save.promise })
  page.onDragStart({ id: 2 }, dragEvent())
  page.store.books = [{ id: 2 }, { id: 1 }, { id: 3 }]
  const dropping = page.onDrop()

  page.store.books = [
    { id: 2, group_id: 8 }, { id: 1 }, { id: 3 },
  ]
  save.reject(new Error('失败'))
  await dropping

  assert.deepEqual(page.store.books.map((book) => book.id), [1, 2, 3])
  assert.equal(page.store.books.find((book) => book.id === 2).group_id, 8)
})

await test('离开页面后排序失败只恢复仍匹配的共享顺序，不向新页面弹错', async () => {
  const save = deferred()
  const page = makeHarness({ saveBookOrder: () => save.promise })
  page.onDragStart({ id: 2 }, dragEvent())
  page.store.books = [{ id: 2 }, { id: 1 }, { id: 3 }]
  const dropping = page.onDrop()

  page.unmount()
  save.reject(new Error('失败'))
  await dropping

  assert.deepEqual(page.store.books.map((book) => book.id), [1, 2, 3])
  assert.deepEqual(page.calls.errors, [])
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  book_order_write_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
