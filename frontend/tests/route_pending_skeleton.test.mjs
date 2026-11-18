/**
 * 换页骨架屏**不许永久停住**。
 *
 * **现象**（2026-11-18 用户报）：exe 端偶发卡住，点任何地方都没反应，
 * 只有 Ctrl+Shift+R 强制刷新才恢复。
 *
 * **机制**：换页时骨架屏等的是「这一页发出的那几趟查询都结束了」。
 * 而 ``data/queryCache.js`` 里有一处**静默结算**：请求在途时被作废
 * （写操作落地、30 秒一次的数据版本轮询、别的标签页改了账），版本号对不上
 * → 直接 return，**既不发 success 也不发 error**。
 *
 * 等这一趟结束的那一方（``MainLayout`` 里的 ``pendingInitialQueries``）于是
 * 永远等不到终止事件 → ``routeDataLoading`` 恒为 true → ``.route-page``
 * 永久 ``is-pending``（visibility:hidden + pointer-events:none）→
 * **那一页点不动**。
 *
 * 本文件跑的是**真代码**：从 ``MainLayout.vue`` 里把那段跟踪逻辑抠出来，
 * 配真的 ``queryCache`` 跑一遍 —— 测的是页面上真在用的那份，不是另写一份
 * 等价物。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import queryCache from '../src/data/queryCache.js'

const MAIN = fs.readFileSync(
  new URL('../src/layouts/MainLayout.vue', import.meta.url), 'utf8')

/** 抠出一个函数（从函数头到它在行首的那个右花括号）。 */
function funcBlock(src, header, what) {
  const a = src.indexOf(header)
  assert.ok(a !== -1, `源码里找不到 ${header}（${what}）`)
  const b = src.indexOf('\n}\n', a)
  assert.ok(b > a, `源码里找不到 ${what} 的结尾`)
  return src.slice(a, b + 3)
}

const SETTLE_BLOCK = funcBlock(MAIN, 'function settleRouteLoad(', '骨架屏的复位')
const BEGIN_BLOCK = funcBlock(MAIN, 'function beginRouteLoad()', '换页的开始')
const TRACK_BLOCK = (() => {
  const a = MAIN.indexOf('const stopQueryTracking = queryCache.subscribeAll')
  assert.ok(a !== -1, '源码里找不到那段「在途查询」的跟踪')
  const b = MAIN.indexOf('\n})\n', a)
  assert.ok(b > a, '源码里找不到那段跟踪的结尾')
  return MAIN.slice(a, b + 4)
})()

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

/** 造一个换页骨架屏的运行环境：状态都是真的，只有界面是假的。 */
function makeEnv() {
  const routeDataLoading = { value: false }
  const store = { contextStatus: 'ready' }
  const syncError = { value: '' }
  const syncErrorKey = { value: '' }
  const factory = new Function(
    'queryCache', 'store', 'routeDataLoading', 'syncError', 'syncErrorKey',
    `
    let routeLoadGeneration = 0
    let routeLoadTimer = null
    // key → 还在路上的**趟数**（同一个 key 可以同时有两趟）
    const pendingInitialQueries = new Map()
    ${SETTLE_BLOCK}
    ${BEGIN_BLOCK}
    ${TRACK_BLOCK}
    return {
      beginRouteLoad,
      pendingInitialQueries,
      routeDataLoading,
      stop: () => stopQueryTracking(),
    }
    `)
  return factory(queryCache, store, routeDataLoading, syncError, syncErrorKey)
}

let pass = 0, fail = 0
const t = async (name, fn) => {
  try { await fn(); console.log('  OK  ', name); pass++ }
  catch (e) { console.log('  FAIL', name, '—', String(e.message).split('\n')[0]); fail++ }
}

console.log('== 骨架屏等的是「在途查询都结束了」 ==')

await t('正常返回：骨架屏撤下来', async () => {
  queryCache._resetForTests()
  const env = makeEnv()
  env.beginRouteLoad()
  assert.equal(env.routeDataLoading.value, true, '换页时骨架屏本该是亮的')
  queryCache.fetch(['/books/1/vouchers'], async () => ({ rows: [] }),
    { tags: ['vouchers', 'book:1'], scope: 'book' })
  await sleep(300)
  assert.equal(env.pendingInitialQueries.size, 0, '这一趟结束了却还挂在「在途」名单里')
  assert.equal(env.routeDataLoading.value, false, '骨架屏没有撤下来')
  env.stop()
})

await t('这一趟报错：骨架屏也要撤下来', async () => {
  queryCache._resetForTests()
  const env = makeEnv()
  env.beginRouteLoad()
  queryCache.fetch(['/books/1/vouchers'], async () => { throw new Error('offline') },
    { tags: ['vouchers', 'book:1'], scope: 'book' }).catch(() => {})
  await sleep(300)
  assert.equal(env.routeDataLoading.value, false, '请求失败了骨架屏还停着 —— 那一页点不动')
  env.stop()
})

console.log('')
console.log('== 在途被作废：这一趟结束了，但不发终止事件就会永久卡住 ==')

await t('在途请求被作废 → 骨架屏撤下来（不再永久停住）', async () => {
  queryCache._resetForTests()
  const env = makeEnv()
  env.beginRouteLoad()

  let release
  const gate = new Promise((resolve) => { release = resolve })
  queryCache.fetch(['/books/1/vouchers', { period_id: 5 }], () => gate,
    { tags: ['vouchers', 'book:1'], scope: 'book' })
  assert.equal(env.pendingInitialQueries.size, 1, '这一趟查询没有被记成「在途」')

  // 写操作落地（或 30 秒一次的数据版本轮询）→ 作废这一册的在途请求。
  queryCache.invalidate({ tags: ['vouchers'], scope: 'book', bookId: 1 })
  release({ rows: [] })          // 这一趟这时才回来
  await sleep(300)

  assert.equal(env.pendingInitialQueries.size, 0,
    '这一趟早就结束了，却还挂在「在途」名单里 —— 骨架屏会永久停住，那一页点不动')
  assert.equal(env.routeDataLoading.value, false, '骨架屏没有撤下来，那一页点不动')
  env.stop()
})

await t('作废的那一趟**不**当成「最新值」通知出去', async () => {
  queryCache._resetForTests()
  const env = makeEnv()
  env.beginRouteLoad()
  const seen = []
  const stop = queryCache.subscribeAll((event) => {
    if (event.key) seen.push(event.type)
  })
  let release
  const gate = new Promise((resolve) => { release = resolve })
  queryCache.fetch(['/books/1/vouchers', { period_id: 6 }], () => gate,
    { tags: ['vouchers', 'book:1'], scope: 'book' })
  queryCache.invalidate({ tags: ['vouchers'], scope: 'book', bookId: 1 })
  release({ rows: [] })
  await sleep(300)
  assert.ok(seen.includes('settled'), '没有发终止事件')
  assert.ok(!seen.includes('success'), '作废掉的结果被当成「最新值」发出去了')
  stop()
  env.stop()
})

await t('同一 key 上旧那趟晚到，不会把新那趟的登记一起销掉', async () => {
  // 「刷新当前页」是「先作废、再重挂」：旧页面那趟还没回来，新页面又对
  // 同一个 key 发了一趟。按 key 记账的话，旧那趟晚到的 settled 会把新那趟
  // 一起销掉 → 骨架屏在数据到齐之前就撤下（慢网络下先空一屏）。
  queryCache._resetForTests()
  const env = makeEnv()
  env.beginRouteLoad()

  let releaseOld
  const oldGate = new Promise((resolve) => { releaseOld = resolve })
  const oldTrip = queryCache.fetch(['/books/1/vouchers'], () => oldGate,
    { tags: ['vouchers', 'book:1'], scope: 'book' })
  queryCache.invalidate({ tags: ['vouchers'], scope: 'book', bookId: 1 })
  let releaseNew
  const newGate = new Promise((resolve) => { releaseNew = resolve })
  const newTrip = queryCache.fetch(['/books/1/vouchers'], () => newGate,
    { tags: ['vouchers', 'book:1'], scope: 'book' })

  assert.equal([...env.pendingInitialQueries.values()][0], 2, '同一个 key 上的两趟没有被分别记上')

  releaseOld({ rows: [] })
  await oldTrip
  await sleep(250)
  assert.equal(env.routeDataLoading.value, true,
    '旧那趟晚到就把骨架屏撤了 —— 新那趟还在路上，页面会先空一屏')

  releaseNew({ rows: [] })
  await newTrip
  await sleep(250)
  assert.equal(env.routeDataLoading.value, false, '两趟都回来了，骨架屏还没撤')
  env.stop()
})

console.log('')
console.log(`通过 ${pass} / 失败 ${fail}`)
process.exit(fail === 0 ? 0 : 1)
