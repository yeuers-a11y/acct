/**
 * 「过期」的一趟读必须把**新值**交给界面。
 *
 * **背景**：应用级缓存（`src/data/queryCache.js` + `src/api/client.js` 里的
 * `http.get` 包装与 `getLatest`）对「刚被写操作作废」的键已经处理对了 ——
 * 作废后的第一趟读回网络，这一条由 `write_then_read.test.mjs` 钉住。
 *
 * 之前**过期（stale）**那一半才是日常最常撞上的路：缓存放久后，
 * 旧值先交给界面，后台刷新结果却没有页面接收，界面一直停在旧值上。
 * 现在过期读会等待新值，写成功后也会主动重取已命中的缓存。
 *
 * 这里守四件事：
 *   · 已完成的业务缓存不作为后续读取的来源；
 *   · **写成功后命中的缓存会被作废，但不会被重放一遍**（2026-11-08 改：
 *     重放是请求放大的来源，见下面那段的注释）；
 *   · 同一趟在途请求仍会被相同调用共享；
 *   · 切回前台时只重取安全的只读页面。
 */
import { createServer } from 'vite'
import assert from 'node:assert/strict'

globalThis.localStorage = {
  _m: {},
  getItem(k) { return this._m[k] ?? null },
  setItem(k, v) { this._m[k] = String(v) },
  removeItem(k) { delete this._m[k] }
}
globalThis.location = { hash: '#/vouchers' }

/** 假时钟：缓存的「放久了没有」靠它推进，不靠真的等两分钟。 */
let clock = Date.now()
const realNow = Date.now
Date.now = () => clock

const vite = await createServer({
  server: { middlewareMode: true }, appType: 'custom', logLevel: 'error'
})
const { http, getLatest } = await vite.ssrLoadModule('/src/api/client.js')
const { default: queryCache } = await vite.ssrLoadModule('/src/data/queryCache.js')

let pass = 0, fail = 0
const t = async (name, fn) => {
  try { await fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + e.message.split('\n')[0]); fail++ }
}
const waitFor = async (predicate, attempts = 50) => {
  for (let i = 0; i < attempts; i += 1) {
    if (predicate()) return
    await new Promise((resolve) => setTimeout(resolve, 0))
  }
  throw new Error('condition timed out')
}

/**
 * 假后端：一个会变的版本号。
 * GET 回当前版本，写操作把版本加一；`bump()` 用来模拟**别人**改了数据
 * （或者时间过去了，服务器上的数据自己变了）—— 这一路没有前端的写操作，
 * 所以前端不会作废缓存，正是「界面停在旧值」最容易发生的情形。
 */
function stubBackend() {
  const calls = []
  let version = 1
  const real = http.defaults.adapter
  http.defaults.adapter = (config) => {
    const method = String(config.method || 'get').toLowerCase()
    calls.push(`${method.toUpperCase()} ${config.url}`)
    if (method === 'get') {
      return Promise.resolve({ data: { version, rows: [{ id: version }] }, status: 200, statusText: 'OK', headers: {}, config })
    }
    version += 1
    return Promise.resolve({ data: { ok: true, version }, status: 200, statusText: 'OK', headers: {}, config })
  }
  return {
    calls,
    bump() { version += 1 },
    get version() { return version },
    countGets(path) { return calls.filter(c => c === `GET ${path}`).length },
    restore() { http.defaults.adapter = real }
  }
}

function freshContext() {
  queryCache._resetForTests()
  localStorage._m = {}
  localStorage.setItem('cwq_token', 'tok-admin')
  localStorage.setItem('cwq_user', JSON.stringify({ id: 1, username: 'admin' }))
  localStorage.setItem('cwq_book', '11')
  clock = realNow()
}

/** 假时钟用于稳定验证时间变化；业务查询 staleTime 当前为 0。 */
const STALE_AFTER = 1

console.log('== 已完成缓存不再命中旧数据 ==')

await t('staleTime 为 0：每次新读取都拿到服务端最新值（getLatest）', async () => {
  freshContext()
  const be = stubBackend()
  try {
    const before = await getLatest('voucher/list', '/books/11/vouchers', { page: 1 })
    be.bump()                                   // 服务器上的数据变了
    clock += STALE_AFTER
    const after = await getLatest('voucher/list', '/books/11/vouchers', { page: 1 })
    assert.notEqual(after.version, before.version,
      'staleTime 为 0 后仍返回旧值')
  } finally { be.restore() }
})

await t('staleTime 为 0：每次新读取都拿到服务端最新值（http.get）', async () => {
  freshContext()
  const be = stubBackend()
  try {
    const before = await http.get('/books/11/vouchers')
    be.bump()
    clock += STALE_AFTER
    const after = await http.get('/books/11/vouchers')
    assert.notEqual(after.data.version, before.data.version,
      'staleTime 为 0 后仍返回旧值')
  } finally { be.restore() }
})

await t('自动重取完成后，下一趟读取会重新校验服务端', async () => {
  freshContext()
  const be = stubBackend()
  try {
    await getLatest('voucher/list', '/books/11/vouchers', { page: 1 })
    be.bump()
    clock += STALE_AFTER
    await getLatest('voucher/list', '/books/11/vouchers', { page: 1 })
    const gets = be.countGets('/books/11/vouchers')
    const again = await getLatest('voucher/list', '/books/11/vouchers', { page: 1 })
    assert.equal(be.countGets('/books/11/vouchers'), gets + 1,
      'staleTime 为 0 后没有重新校验服务端')
    assert.equal(again.version, be.version, '重新校验没有拿到服务端新值')
  } finally { be.restore() }
})

console.log('')
console.log('== 分档按「数据种类」，不按 URL 形状 ==')

await t('凭证列表按 list 档不再保留旧的长窗口', async () => {
  freshContext()
  const be = stubBackend()
  try {
    await http.get('/books/11/vouchers')
    await http.get('/books/11/vouchers')
    assert.equal(be.countGets('/books/11/vouchers'), 2,
      '已完成的凭证列表缓存仍然命中')
  } finally { be.restore() }
})

console.log('')
console.log('== 同时请求仍然去重，但已完成缓存不复用 ==')

await t('同一批并发 GET 只发一趟网络请求', async () => {
  freshContext()
  const be = stubBackend()
  try {
    const [a, b] = await Promise.all([
      http.get('/books/11/vouchers'),
      http.get('/books/11/vouchers'),
    ])
    assert.equal(a.data.version, b.data.version)
    assert.equal(be.countGets('/books/11/vouchers'), 1,
      '同一批并发查询没有共享在途请求')
  } finally { be.restore() }
})

await t('第二批 GET 不复用上一批已完成缓存', async () => {
  freshContext()
  const be = stubBackend()
  try {
    await http.get('/books/11/vouchers')
    await http.get('/books/11/vouchers')
    assert.equal(be.countGets('/books/11/vouchers'), 2,
      'staleTime 为 0 后仍复用已完成缓存')
  } finally { be.restore() }
})

console.log('')
console.log('== 写成功之后：缓存作废，但**不**把旧查询重放一遍 ==')

// **这两条在 2026-11-08 改过断言方向。** 原来断言的是「写完之后缓存自动重取」，
// 而那圈「作废就把每条旧查询原样重发一遍」正是生产上请求放大的来源：
// 一次凭证保存（700ms 防抖）重放会话里攒下的每一条命中查询 ——
// 19:40–20:05 的 1693 条请求里有 769 条 `ledger/voucher-balances`（每条都是
// 一次整本账聚合）就是这么来的，59 次写 × 每次约 22.7 条。
//
// 它换来的「界面是新数」并不来自重放：四个 profile 的 staleTime 全是 0，
// 读取侧永远回网络，而重放写回条目之后没有任何页面读到它。
// 所以现在钉住的是**真正要紧的两件事**：写完之后这条缓存必须被作废
// （在途的旧响应要能被丢弃），以及**下一次真的去读了，拿到的是新数**。

await t('提交凭证后，已打开的凭证列表被作废但不重放', async () => {
  freshContext()
  const be = stubBackend()
  const key = ['v1', 'http-get', 'user:1', 11, null, '/books/11/vouchers', {}]
  try {
    await http.get('/books/11/vouchers')
    await http.post('/books/11/vouchers', { x: 1 })
    assert.equal(queryCache.peek(key)?.invalidated, true,
      '写之后没有作废缓存 —— 写之前在途的旧响应会被当成新数写回去')
    assert.equal(be.countGets('/books/11/vouchers'), 1,
      '写操作把缓存里的旧查询重放了一遍（请求放大又回来了）')
    const after = await http.get('/books/11/vouchers')
    assert.equal(after.data.version, be.version,
      '提交凭证后再读，拿到的还是旧数')
  } finally { be.restore() }
})

await t('提交科目后，已打开的科目表被作废但不重放', async () => {
  freshContext()
  const be = stubBackend()
  const key = ['v1', 'http-get', 'user:1', 11, null, '/books/11/subjects', {}]
  try {
    await http.get('/books/11/subjects')
    await http.post('/books/11/subjects', { code: '1001', name: '测试科目' })
    assert.equal(queryCache.peek(key)?.invalidated, true,
      '写之后没有作废缓存 —— 写之前在途的旧响应会被当成新数写回去')
    assert.equal(be.countGets('/books/11/subjects'), 1,
      '写操作把缓存里的旧查询重放了一遍（请求放大又回来了）')
    const after = await http.get('/books/11/subjects')
    assert.equal(after.data.version, be.version,
      '提交科目后再读，拿到的还是旧数')
  } finally { be.restore() }
})

console.log('')
console.log('== 顶栏那个「刷新当前页」必须真的刷新 ==')

await t('「刷新当前页」作废得到这一册的缓存（以前一条都作废不了）', async () => {
  freshContext()
  const be = stubBackend()
  try {
    await http.get('/books/11/vouchers')
    be.bump()
    // MainLayout.refreshView() 走的就是这一句：不带标签，也不带 key。
    queryCache.invalidate({ scope: 'book', bookId: 11 })
    const after = await http.get('/books/11/vouchers')
    assert.notEqual(after.data.version, 1,
      '「刷新当前页」没作废缓存 —— 页面重挂后读到的还是原来那一屏')
  } finally { be.restore() }
})

await t('刷新 11 号账后只重新验证 11 号缓存，12 号不受影响', async () => {
  freshContext()
  const be = stubBackend()
  try {
    await http.get('/books/11/vouchers')
    localStorage.setItem('cwq_book', '12')
    await http.get('/books/12/vouchers')
    queryCache.invalidate({ scope: 'book', bookId: 11 })
    assert.equal(queryCache.peek([
      'v1', 'http-get', 'user:1', 12, null, '/books/12/vouchers', {},
    ])?.invalidated, false, '刷新 11 号账错误地作废了 12 号缓存')
  } finally { be.restore() }
})

await t('科目写入使期初余额缓存失效', async () => {
  freshContext()
  const be = stubBackend()
  try {
    await http.get('/books/11/openings', { params: { year: 2026 } })
    await http.post('/books/11/subjects', { code: '1001', name: '测试科目' })
    const opening = queryCache.peek([
      'v1', 'http-get', 'user:1', 11, null, '/books/11/openings', { year: 2026 },
    ])
    assert.ok(opening?.invalidated, '科目写入没有失效期初余额缓存')
  } finally { be.restore() }
})

await t('改了本年利润科目，利润表立刻读到新值', async () => {
  freshContext()
  const be = stubBackend()
  try {
    const before = await http.get('/reports/3/render', { params: { book_id: 11 } })
    await http.put('/books/11/years/2024/profit-subject', { code: '6001' })
    const after = await http.get('/reports/3/render', { params: { book_id: 11 } })
    assert.notEqual(after.data.version, before.data.version,
      '改了本年利润科目，利润表还是旧的 —— 作废标签里少了 reports')
  } finally { be.restore() }
})

await t('插件请宿主建了凭证，宿主的凭证列表立刻读到新值', async () => {
  freshContext()
  const be = stubBackend()
  try {
    const before = await http.get('/books/11/vouchers')
    // 扩展直接请宿主制证（ctx.voucher_batch_create），走的是同一个 axios 实例。
    await http.post('/plugins/com.cwq.periodic/run', { book_id: 11 })
    const after = await http.get('/books/11/vouchers')
    assert.notEqual(after.data.version, before.data.version,
      '插件建了凭证，宿主的凭证列表还是旧的 —— /plugins 这条路没进作废范围')
  } finally { be.restore() }
})

console.log('')
console.log(`通过 ${pass} / 失败 ${fail}`)
Date.now = realNow
await vite.close()
process.exit(fail === 0 ? 0 : 1)
