/**
 * 启动上下文 bootstrap 的会话归属：
 * 登出、换令牌或被作废的旧响应都不得恢复上一位用户的账套。
 */
import { createServer } from 'vite'
import assert from 'node:assert/strict'

globalThis.localStorage = {
  _m: {},
  getItem(key) { return this._m[key] ?? null },
  setItem(key, value) { this._m[key] = String(value) },
  removeItem(key) { delete this._m[key] },
}
globalThis.location = { hash: '#/books' }

const vite = await createServer({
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

function payload(userId, bookId) {
  return {
    user: { id: userId, username: `user${userId}`, is_admin: userId === 1 },
    books: [{ id: bookId, name: `账套${bookId}`, latest_year: 2026 }],
    groups: [],
    periods: [{ id: bookId * 10, book_id: bookId, code: '2026-01' }],
    selected_book_id: bookId,
    selected_period_id: bookId * 10,
  }
}

let pass = 0
let fail = 0
async function test(name, fn) {
  try {
    await fn()
    console.log('  OK   ' + name)
    pass++
  } catch (error) {
    console.log('  FAIL ' + name + '\n       ' + String(error.message).split('\n')[0])
    fail++
  }
}

function fresh() {
  const pinia = createPinia()
  setActivePinia(pinia)
  localStorage._m = {}
  const store = useSessionStore()
  store.$reset()
  return store
}

await test('登出后旧的 bootstrap 成功回包不得恢复上一人的账套', async () => {
  const gate = deferred()
  const realGet = http.get
  http.get = () => gate.promise
  const store = fresh()
  store.applyToken({ access_token: 'tok-old', user: { id: 1, username: 'old' } })
  try {
    const booting = store.bootstrap()
    await store.logout({ remote: false })
    gate.resolve({ data: payload(1, 11) })
    const result = await booting

    assert.equal(result, null)
    assert.equal(store.user, null)
    assert.deepEqual(store.books, [])
    assert.equal(store.booksLoaded, false)
    assert.equal(store.contextStatus, 'idle')
  } finally {
    http.get = realGet
  }
})

await test('换令牌后新会话另起 bootstrap，旧响应不得覆盖新账套', async () => {
  const first = deferred()
  const second = deferred()
  let calls = 0
  const realGet = http.get
  http.get = () => (++calls === 1 ? first.promise : second.promise)
  const store = fresh()
  store.applyToken({ access_token: 'tok-old', user: { id: 1, username: 'old' } })
  try {
    const older = store.bootstrap()
    store.applyToken({ access_token: 'tok-new', user: { id: 2, username: 'new' } })
    const newer = store.bootstrap()
    assert.equal(calls, 2, '新令牌复用了旧会话的 bootstrap 请求')

    second.resolve({ data: payload(2, 22) })
    await newer
    assert.equal(store.user.id, 2)
    assert.deepEqual(store.books.map((book) => book.id), [22])

    first.resolve({ data: payload(1, 11) })
    const stale = await older
    assert.equal(stale, null)
    assert.equal(store.user.id, 2, '旧 bootstrap 盖回了上一人的用户')
    assert.deepEqual(store.books.map((book) => book.id), [22], '旧 bootstrap 盖回了上一人的账套')
  } finally {
    http.get = realGet
  }
})

await test('登出后旧的 bootstrap 失败不得把已清理上下文标成错误', async () => {
  const gate = deferred()
  const realGet = http.get
  http.get = () => gate.promise
  const store = fresh()
  store.applyToken({ access_token: 'tok-old', user: { id: 1, username: 'old' } })
  try {
    const booting = store.bootstrap()
    store.clearLocal()
    gate.reject(new Error('network'))
    const result = await booting

    assert.equal(result, null)
    assert.equal(store.contextStatus, 'idle')
    assert.equal(store.booksLoaded, false)
  } finally {
    http.get = realGet
  }
})

await test('同一会话并发 bootstrap 仍共享一趟请求', async () => {
  const gate = deferred()
  let calls = 0
  const realGet = http.get
  http.get = () => {
    calls++
    return gate.promise
  }
  const store = fresh()
  store.applyToken({ access_token: 'tok-same', user: { id: 3, username: 'same' } })
  try {
    const first = store.bootstrap()
    const second = store.bootstrap()
    assert.equal(calls, 1)
    gate.resolve({ data: payload(3, 33) })
    const [a, b] = await Promise.all([first, second])
    assert.equal(a.user.id, 3)
    assert.equal(b.user.id, 3)
    assert.deepEqual(store.books.map((book) => book.id), [33])
  } finally {
    http.get = realGet
  }
})

await test('启动期间用户切账套，旧回包不得把账套与期间拨回去', async () => {
  const gate = deferred()
  const realGet = http.get
  http.get = (url) => {
    if (url === '/bootstrap') return gate.promise
    if (url === '/books/12/periods') {
      return Promise.resolve({
        data: [{ id: 122, book_id: 12, code: '2026-01', locked: false }],
      })
    }
    return Promise.resolve({ data: [] })
  }
  const store = fresh()
  store.applyToken({ access_token: 'tok', user: { id: 1, username: 'boss' } })
  store.books = [
    { id: 11, name: '账套11', latest_year: 2026 },
    { id: 12, name: '账套12', latest_year: 2026 },
  ]
  store.bookId = 11
  store.periods = [{ id: 111, book_id: 11, code: '2026-01', locked: false }]
  store.periodId = 111
  store.periodsBookId = 11
  store.booksLoaded = true
  store.contextStatus = 'ready'
  try {
    const booting = store.bootstrap()
    await store.setBook(12)
    assert.equal(store.bookId, 12)
    assert.equal(store.periodId, 122)

    gate.resolve({
      data: {
        ...payload(1, 11),
        selected_period_id: 111,
      },
    })
    const result = await booting
    assert.equal(store.bookId, 12, '旧 bootstrap 把账套拨回 11 了')
    assert.equal(store.periodId, 122, '旧 bootstrap 把期间拨回 11 的期间了')
    assert.equal(store.periodsBookId, 12)
    assert.deepEqual(store.periods.map((period) => period.id), [122])
    assert.equal(store.contextStatus, 'ready')
    assert.equal(result, null)
  } finally {
    http.get = realGet
  }
})

await test('启动期间用户改期间，旧回包不得把顶栏期间拨回去', async () => {
  const gate = deferred()
  const realGet = http.get
  http.get = () => gate.promise
  const store = fresh()
  store.applyToken({ access_token: 'tok', user: { id: 1, username: 'boss' } })
  store.books = [{ id: 11, name: '账套11', latest_year: 2026 }]
  store.bookId = 11
  store.periods = [
    { id: 111, book_id: 11, code: '2026-01', locked: false },
    { id: 112, book_id: 11, code: '2026-02', locked: false },
  ]
  store.periodId = 111
  store.periodsBookId = 11
  store.booksLoaded = true
  store.contextStatus = 'ready'
  try {
    const booting = store.bootstrap()
    store.setPeriod(112)
    gate.resolve({
      data: {
        ...payload(1, 11),
        selected_period_id: 111,
      },
    })
    const result = await booting
    assert.equal(store.periodId, 112, '旧 bootstrap 把用户刚选的期间拨回 111 了')
    assert.equal(store.bookId, 11)
    assert.equal(store.contextStatus, 'ready')
    assert.equal(result, null)
  } finally {
    http.get = realGet
  }
})

console.log(`\n通过 ${pass} / 失败 ${fail}`)
await vite.close()
process.exit(fail === 0 ? 0 : 1)
