/**
 * 当前用户资料刷新只允许写回仍在进行的当前会话：
 * 乱序回包、登出、换令牌与资料修改都不能被旧 /me 响应覆盖。
 */
import { createServer } from 'vite'
import assert from 'node:assert/strict'

globalThis.localStorage = {
  _m: {},
  getItem(key) { return this._m[key] ?? null },
  setItem(key, value) { this._m[key] = String(value) },
  removeItem(key) { delete this._m[key] },
}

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
  store.token = 'tok-current'
  store.user = { id: 1, username: 'user1', real_name: '旧姓名' }
  localStorage.setItem('cwq_token', 'tok-current')
  localStorage.setItem('cwq_user', JSON.stringify(store.user))
  return store
}

await test('两次资料刷新乱序返回，旧响应不得覆盖新姓名', async () => {
  const first = deferred()
  const second = deferred()
  let calls = 0
  const realGet = http.get
  http.get = () => (++calls === 1 ? first.promise : second.promise)
  const store = fresh()
  try {
    const older = store.refreshMe()
    const newer = store.refreshMe()

    second.resolve({ data: { id: 1, username: 'user1', real_name: '新姓名' } })
    await newer
    first.resolve({ data: { id: 1, username: 'user1', real_name: '旧姓名' } })
    await older

    assert.equal(store.user.real_name, '新姓名')
    assert.equal(JSON.parse(localStorage.getItem('cwq_user')).real_name, '新姓名')
  } finally {
    http.get = realGet
  }
})

await test('登出后在途资料回包不得恢复上一位用户', async () => {
  const gate = deferred()
  const realGet = http.get
  http.get = () => gate.promise
  const store = fresh()
  try {
    const refreshing = store.refreshMe()
    await store.logout({ remote: false })
    gate.resolve({ data: { id: 1, username: 'user1', real_name: '旧姓名' } })
    await refreshing

    assert.equal(store.user, null)
    assert.equal(localStorage.getItem('cwq_user'), null)
  } finally {
    http.get = realGet
  }
})

await test('旧资料请求失败不得登出随后换到的新会话', async () => {
  const gate = deferred()
  const realGet = http.get
  http.get = () => gate.promise
  const store = fresh()
  try {
    const refreshing = store.refreshMe()
    store.applyToken({
      access_token: 'tok-next',
      user: { id: 2, username: 'user2', real_name: '另一位' },
    })
    gate.reject(new Error('旧令牌已失效'))
    await refreshing

    assert.equal(store.token, 'tok-next')
    assert.equal(store.user.id, 2)
    assert.equal(localStorage.getItem('cwq_token'), 'tok-next')
  } finally {
    http.get = realGet
  }
})

await test('资料刚改完，先前发出的 /me 回包不得把姓名改回去', async () => {
  const gate = deferred()
  const realGet = http.get
  http.get = () => gate.promise
  const store = fresh()
  try {
    const refreshing = store.refreshMe()
    store.applyProfile({ real_name: '刚改的新姓名' })
    gate.resolve({ data: { id: 1, username: 'user1', real_name: '旧姓名' } })
    await refreshing

    assert.equal(store.user.real_name, '刚改的新姓名')
    assert.equal(JSON.parse(localStorage.getItem('cwq_user')).real_name, '刚改的新姓名')
  } finally {
    http.get = realGet
  }
})

console.log(`\n通过 ${pass} / 失败 ${fail}`)
await vite.close()
process.exit(fail === 0 ? 0 : 1)
