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
 *   · 过期之后的一趟读拿到的是**新值**（`http.get` 与 `getLatest` 两条路）；
 *   · 过期之后缓存里**确实**是���值（后台那一趟真的跑了）；
 *   · **没过期的时候仍然走缓存** —— 缓存的意义是省往返，
 *     不能为了修「显示过期」把缓存整个关掉。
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

/** `metadata` 档的 staleTime 是 120 秒 —— 往前推两分半就一定过期。 */
const STALE_AFTER = 150_000

console.log('== 过期之后的一趟读必须给界面新值 ==')

await t('getLatest：过期之后拿到的是新值（凭证列表走的就是它）', async () => {
  freshContext()
  const be = stubBackend()
  try {
    const before = await getLatest('voucher/list', '/books/11/vouchers', { page: 1 })
    be.bump()                                   // 服务器上的数据变了
    clock += STALE_AFTER
    const after = await getLatest('voucher/list', '/books/11/vouchers', { page: 1 })
    assert.notEqual(after.version, before.version,
      '过期之后的一趟读还是旧值 —— 界面停在旧数据上，只能手动刷新')
  } finally { be.restore() }
})

await t('http.get：过期之后拿到的是新值', async () => {
  freshContext()
  const be = stubBackend()
  try {
    const before = await http.get('/books/11/vouchers')
    be.bump()
    clock += STALE_AFTER
    const after = await http.get('/books/11/vouchers')
    assert.notEqual(after.data.version, before.data.version,
      '过期之后的一趟读还是旧值 —— 界面停在旧数据上，只能手动刷新')
  } finally { be.restore() }
})

await t('过期之后缓存里存的是新值（下一趟读不再回网络）', async () => {
  freshContext()
  const be = stubBackend()
  try {
    await getLatest('voucher/list', '/books/11/vouchers', { page: 1 })
    be.bump()
    clock += STALE_AFTER
    await getLatest('voucher/list', '/books/11/vouchers', { page: 1 })
    const gets = be.countGets('/books/11/vouchers')
    const again = await getLatest('voucher/list', '/books/11/vouchers', { page: 1 })
    assert.equal(be.countGets('/books/11/vouchers'), gets,
      '过期之后缓存里不是新值 —— 下一趟读拿到的还是旧数据')
    assert.equal(again.version, be.version, '缓存里存的不是新值')
  } finally { be.restore() }
})

console.log('')
console.log('== 分档按「数据种类」，不按 URL 形状 ==')

await t('凭证列表不在「元数据」档：20 秒后的一趟读会回网络', async () => {
  freshContext()
  const be = stubBackend()
  try {
    await http.get('/books/11/vouchers')
    clock += 20_000
    await http.get('/books/11/vouchers')
    assert.equal(be.countGets('/books/11/vouchers'), 2,
      '凭证列表还落在「元数据」档（120 秒）—— 它的旧值能在页面上挂两分钟')
  } finally { be.restore() }
})

console.log('')
console.log('== 没过期的时候仍然走缓存（不能把缓存整个关掉） ==')

await t('没过期：同样的 GET 连着问两次，只发一趟网络请求', async () => {
  freshContext()
  const be = stubBackend()
  try {
    await http.get('/books/11/vouchers')
    await http.get('/books/11/vouchers')
    assert.equal(be.countGets('/books/11/vouchers'), 1,
      '业务端的缓存没了 —— 这个缓存本来是要省往返的')
  } finally { be.restore() }
})

await t('没过期：getLatest 同样只发一趟网络请求', async () => {
  freshContext()
  const be = stubBackend()
  try {
    await getLatest('voucher/list', '/books/11/vouchers', { page: 1 })
    await getLatest('voucher/list', '/books/11/vouchers', { page: 1 })
    assert.equal(be.countGets('/books/11/vouchers'), 1,
      '业务端的缓存没了 —— 这个缓存本来是要省往返的')
  } finally { be.restore() }
})

console.log('')
console.log('== 顶栏那个「刷新当前页」必须真的刷新 ==')

await t('提交凭证后，已打开的凭证列表缓存会自动重取', async () => {
  freshContext()
  const be = stubBackend()
  try {
    await http.get('/books/11/vouchers')
    await http.post('/books/11/vouchers', { x: 1 })
    await waitFor(() => queryCache.peek([
      'v1', 'http-get', 'user:1', 11, null, '/books/11/vouchers', {},
    ])?.data?.version === be.version)
    const gets = be.countGets('/books/11/vouchers')
    const after = await http.get('/books/11/vouchers')
    assert.equal(after.data.version, be.version,
      '提交凭证后缓存没有自动重取，凭证列表仍可能显示旧数据')
    assert.equal(be.countGets('/books/11/vouchers'), gets,
      '缓存已经自动重取，却又重复发起了一趟网络请求')
  } finally { be.restore() }
})

await t('提交科目后，已打开的科目表缓存会自动重取', async () => {
  freshContext()
  const be = stubBackend()
  try {
    await http.get('/books/11/subjects')
    await http.post('/books/11/subjects', { code: '1001', name: '测试科目' })
    await waitFor(() => queryCache.peek([
      'v1', 'http-get', 'user:1', 11, null, '/books/11/subjects', {},
    ])?.data?.version === be.version)
    const gets = be.countGets('/books/11/subjects')
    const after = await http.get('/books/11/subjects')
    assert.equal(after.data.version, be.version,
      '提交科目后缓存没有自动重取，科目表仍可能显示旧数据')
    assert.equal(be.countGets('/books/11/subjects'), gets,
      '科目表缓存已经自动重取，却又重复发起了一趟网络请求')
  } finally { be.restore() }
})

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

await t('「刷新当前页」不碰别的账套', async () => {
  freshContext()
  const be = stubBackend()
  try {
    await http.get('/books/11/vouchers')
    localStorage.setItem('cwq_book', '12')
    await http.get('/books/12/vouchers')
    queryCache.invalidate({ scope: 'book', bookId: 11 })
    const gets = be.countGets('/books/12/vouchers')
    await http.get('/books/12/vouchers')
    assert.equal(be.countGets('/books/12/vouchers'), gets,
      '刷新 11 号账把 12 号账的缓存也作废了 —— 别的账白跑一趟网络')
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
