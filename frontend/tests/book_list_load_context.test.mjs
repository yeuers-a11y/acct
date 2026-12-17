/**
 * 账套列表加载的上下文与并发。
 *
 * 列表请求可能先发后到，也可能与换组、归档或登出交错；只有仍属于最新
 * 上下文的响应才能回填账套列表。
 */
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

globalThis.localStorage = {
  _m: {},
  getItem(key) { return this._m[key] ?? null },
  setItem(key, value) { this._m[key] = String(value) },
  removeItem(key) { delete this._m[key] },
}
globalThis.location = { hash: '#/books' }

const vite = await createServer({
  root: fileURLToPath(new URL('../', import.meta.url)),
  server: { middlewareMode: true }, appType: 'custom', logLevel: 'error',
})
const { useSessionStore } = await vite.ssrLoadModule('/src/stores/session.js')
const { http } = await vite.ssrLoadModule('/src/api/client.js')
const { setActivePinia, createPinia } = await import('pinia')

function deferred() {
  let resolve
  let reject
  const promise = new Promise((done, fail) => {
    resolve = done
    reject = fail
  })
  return { promise, resolve, reject }
}

function fresh() {
  setActivePinia(createPinia())
  const store = useSessionStore()
  store.$reset()
  return store
}

function book(id, groupId = null, internal = false) {
  return {
    id, name: `账套${id}`, company_name: '公司',
    group_id: groupId, internal_group: internal,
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

await test('先发后到的旧账套列表不能覆盖新一趟结果', async () => {
  const store = fresh()
  const first = deferred()
  const second = deferred()
  const realGet = http.get
  let listCall = 0
  http.get = (url) => {
    if (url === '/books') return (listCall++ === 0 ? first : second).promise
    return Promise.resolve({ data: [] })
  }
  try {
    const oldLoad = store.loadBooks()
    const newLoad = store.loadBooks()
    second.resolve({ data: [book(2)] })
    await newLoad
    assert.deepEqual(store.books.map((row) => row.id), [2])

    first.resolve({ data: [book(1)] })
    await oldLoad
    assert.deepEqual(store.books.map((row) => row.id), [2])
  } finally {
    http.get = realGet
  }
})

await test('换组在途时新起的列表刷新，不能在写入成功后恢复旧分组', async () => {
  const store = fresh()
  store.books = [book(1)]
  store.bookId = 1
  const moving = deferred()
  const refresh = deferred()
  const realGet = http.get
  const realPut = http.put
  http.put = () => moving.promise
  http.get = (url) => {
    if (url === '/books') return refresh.promise
    return Promise.resolve({ data: [] })
  }
  try {
    const saving = store.setBookGroup(1, 4)
    const loading = store.loadBooks()
    moving.resolve({ data: { group_id: 4 } })
    await saving
    assert.equal(store.books[0].group_id, 4)

    refresh.resolve({ data: [book(1, null)] })
    await loading
    assert.equal(store.books[0].group_id, 4)
  } finally {
    http.get = realGet
    http.put = realPut
  }
})

await test('登出后旧账套列表不得写回下一位用户', async () => {
  const store = fresh()
  const refresh = deferred()
  const realGet = http.get
  http.get = (url) => {
    if (url === '/books') return refresh.promise
    return Promise.resolve({ data: [] })
  }
  try {
    const loading = store.loadBooks()
    store.clearLocal()
    assert.deepEqual(store.books, [])

    refresh.resolve({ data: [book(1)] })
    await loading
    assert.deepEqual(store.books, [])
    assert.equal(store.booksLoaded, false)
  } finally {
    http.get = realGet
  }
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  book_list_load_context: ${pass} passed, ${fail} failed`)
await vite.close()
process.exit(fail === 0 ? 0 : 1)
