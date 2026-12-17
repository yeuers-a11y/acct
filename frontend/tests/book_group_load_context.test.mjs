/**
 * 账套分组刷新的上下文与并发。
 *
 * 分组刷新会与分组写入、多次刷新和登出交错；只有最新一趟且仍属于当前
 * 上下文的响应才能回填，写入成功也要作废写入期间发出的旧刷新。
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

await test('先发后到的旧分组刷新不能覆盖新清单', async () => {
  const store = fresh()
  const first = deferred()
  const second = deferred()
  const realGet = http.get
  let call = 0
  http.get = () => (call++ === 0 ? first : second).promise
  try {
    const oldLoad = store.loadBookGroups()
    const newLoad = store.loadBookGroups()
    second.resolve({ data: [{ id: 2, name: '新组' }] })
    await newLoad
    assert.deepEqual(store.bookGroups, [{ id: 2, name: '新组' }])

    first.resolve({ data: [{ id: 1, name: '旧组' }] })
    await oldLoad
    assert.deepEqual(store.bookGroups, [{ id: 2, name: '新组' }])
  } finally {
    http.get = realGet
  }
})

await test('改名前的旧刷新晚回，不能让旧组名盖回来', async () => {
  const store = fresh()
  store.bookGroups = [{ id: 1, name: '旧名' }]
  const refresh = deferred()
  const rename = deferred()
  const realGet = http.get
  const realPut = http.put
  http.get = () => refresh.promise
  http.put = () => rename.promise
  try {
    const loading = store.loadBookGroups()
    const renaming = store.renameBookGroup(1, '新名')
    rename.resolve({ data: { id: 1, name: '新名' } })
    await renaming
    assert.deepEqual(store.bookGroups, [{ id: 1, name: '新名' }])

    refresh.resolve({ data: [{ id: 1, name: '旧名' }] })
    await loading
    assert.deepEqual(store.bookGroups, [{ id: 1, name: '新名' }])
  } finally {
    http.get = realGet
    http.put = realPut
  }
})

await test('改名期间新起的刷新，也不能在写入成功后盖掉结果', async () => {
  const store = fresh()
  store.bookGroups = [{ id: 1, name: '旧名' }]
  const rename = deferred()
  const refresh = deferred()
  const realGet = http.get
  const realPut = http.put
  http.put = () => rename.promise
  http.get = () => refresh.promise
  try {
    const renaming = store.renameBookGroup(1, '新名')
    const loading = store.loadBookGroups()
    rename.resolve({ data: { id: 1, name: '新名' } })
    await renaming

    refresh.resolve({ data: [{ id: 1, name: '旧名' }] })
    await loading
    assert.deepEqual(store.bookGroups, [{ id: 1, name: '新名' }])
  } finally {
    http.get = realGet
    http.put = realPut
  }
})

await test('登出后旧分组刷新不得写回下一位用户', async () => {
  const store = fresh()
  const refresh = deferred()
  const realGet = http.get
  http.get = () => refresh.promise
  try {
    const loading = store.loadBookGroups()
    store.clearLocal()
    assert.deepEqual(store.bookGroups, [])

    refresh.resolve({ data: [{ id: 1, name: '上一位用户的分组' }] })
    await loading
    assert.deepEqual(store.bookGroups, [])
  } finally {
    http.get = realGet
  }
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  book_group_load_context: ${pass} passed, ${fail} failed`)
await vite.close()
process.exit(fail === 0 ? 0 : 1)
