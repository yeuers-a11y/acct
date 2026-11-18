import assert from 'node:assert/strict'
import queryCache from '../src/data/queryCache.js'
import { serializeQueryKey } from '../src/data/queryKeys.js'

const waitFor = (predicate, timeout = 500) => new Promise((resolve, reject) => {
  const started = Date.now()
  const tick = () => {
    if (predicate()) return resolve()
    if (Date.now() - started > timeout) return reject(new Error('condition timed out'))
    setTimeout(tick, 0)
  }
  tick()
})

queryCache._resetForTests()

assert.notEqual(
  serializeQueryKey(['v1', 'voucher-list', 1, 7, 11, { page: 1 }]),
  serializeQueryKey(['v1', 'voucher-list', 2, 7, 11, { page: 1 }]),
  'different users must not share a query key'
)
assert.notEqual(
  serializeQueryKey(['v1', 'voucher-list', 1, 7, 11, { page: 1 }]),
  serializeQueryKey(['v1', 'voucher-list', 1, 8, 11, { page: 1 }]),
  'different books must not share a query key'
)
assert.equal(
  serializeQueryKey(['v1', 'voucher-list', 1, 7, 11, { b: 2, a: 1 }]),
  serializeQueryKey(['v1', 'voucher-list', 1, 7, 11, { a: 1, b: 2 }]),
  'query parameters are normalized before serialization'
)

const key = ['v1', 'voucher-list', 11, 7, 202601, { page: 1 }]
let calls = 0
let release
const pending = new Promise((resolve) => { release = resolve })
const query = async () => {
  calls += 1
  await pending
  return { rows: [calls] }
}

const first = queryCache.fetch(key, query, {
  profile: 'list', tags: ['vouchers'], scope: 'book'
})
const second = queryCache.fetch(key, query, {
  profile: 'list', tags: ['vouchers'], scope: 'book'
})
assert.strictEqual(first, second, 'concurrent callers must receive the same promise')
assert.equal(calls, 0, 'query starts on the microtask boundary')
release()
assert.deepEqual(await first, { rows: [1] })
assert.equal(calls, 1, 'same-key concurrent calls must make one request')
assert.deepEqual(queryCache.peek(key)?.data, { rows: [1] })

const events = []
const stop = queryCache.subscribe(key, (event) => events.push(event.type))
let refreshed = 0
queryCache.fetch(key, async () => ({ rows: [++refreshed + 1] }), {
  profile: 'list', tags: ['vouchers', 'book:7'], scope: 'book'
})
await waitFor(() => queryCache.peek(key)?.data?.rows?.[0] === 2)
queryCache.invalidate({ scope: 'book', bookId: 7, tags: ['vouchers'] })
// **作废不重放**（2026-11-08）：旧数据留着给正在渲染的页面用，等下一次真的
// 去读时才回网络。原来这里会顺势把 entry.query 重发一遍，一次保存就重放
// 会话里所有命中查询 —— 生产实测 59 次写放大了 769 条整本账聚合。
assert.deepEqual(queryCache.peek(key)?.data, { rows: [2] }, '作废不该丢掉最后一屏可用数据')
assert.equal(queryCache.peek(key).invalidated, true, '作废必须打上标记')
assert.equal(events.filter((type) => type === 'success').length, 1,
  '作废本身不该发起请求 —— 重放就是请求放大的来源')

const third = await queryCache.fetch(key, async () => ({ rows: [3] }), {
  profile: 'list', tags: ['vouchers', 'book:7'], scope: 'book'
})
assert.deepEqual(third, { rows: [3] })
assert.deepEqual(queryCache.peek(key)?.data, { rows: [3] })
assert.equal(queryCache.peek(key).stale, true, 'staleTime 0 requires each completed read to revalidate')
assert.equal(queryCache.peek(key).invalidated, false, 'a fresh response is not invalidated')
assert.ok(events.includes('fetching'), 'refresh emits a fetching event')
stop()

const racedKey = ['v1', 'voucher-list', 11, 7, 202601, { page: 2 }]
let releaseOld
const oldRequest = queryCache.fetch(racedKey, () => new Promise((resolve) => { releaseOld = resolve }), {
  profile: 'list', tags: ['vouchers', 'book:7'], scope: 'book'
})
await waitFor(() => typeof releaseOld === 'function')
queryCache.invalidate({ scope: 'book', bookId: 7, tags: ['vouchers'] })
await queryCache.fetch(racedKey, async () => ({ rows: ['after-write'] }), {
  profile: 'list', tags: ['vouchers', 'book:7'], scope: 'book'
})
releaseOld({ rows: ['before-write'] })
await oldRequest
assert.deepEqual(queryCache.peek(racedKey)?.data, { rows: ['after-write'] },
  'an in-flight pre-write response must not repopulate an invalidated cache entry')

const old = queryCache.peek(key)?.data
await assert.rejects(() => queryCache.fetch(key, async () => { throw new Error('offline') }, {
  profile: 'list', tags: ['vouchers'], scope: 'book'
}))
assert.deepEqual(queryCache.peek(key)?.data, old, 'refresh failure retains the last usable data')

// **在途被作废的那一趟，也必须通知「这一趟结束了」**（2026-11-18）。
//
// 以前这里是**静默结算**：版本号对不上就直接 return，既不发 success 也不发
// error。于是「等这一趟结束」的监听方（换页骨架屏的 pendingInitialQueries）
// 永远等不到终止事件 → 骨架屏永久停住 → 那一页点不动。
//
// 修法：多发一个 'settled'（这一趟结束了，但结果被作废丢弃了）。
const settledKey = ['v1', 'voucher-list', 11, 7, 202601, { page: 3 }]
const settledEvents = []
const stopSettled = queryCache.subscribe(settledKey, (event) => settledEvents.push(event.type))
let releaseSettled
const settledRequest = queryCache.fetch(settledKey,
  () => new Promise((resolve) => { releaseSettled = resolve }),
  { profile: 'list', tags: ['vouchers', 'book:7'], scope: 'book' })
await waitFor(() => typeof releaseSettled === 'function')
queryCache.invalidate({ scope: 'book', bookId: 7, tags: ['vouchers'] })
releaseSettled({ rows: ['stale'] })
await settledRequest
assert.ok(settledEvents.includes('settled'),
  '在途被作废的那一趟没有发终止事件 —— 等它结束的一方会永远等下去')
assert.ok(!settledEvents.includes('success'),
  '作废掉的结果不能当成「最新值」通知出去')
stopSettled()

// **失败的那一支也要发终止事件**（2026-11-18）：请求在途时被作废、随后又
// 失败（超时/断网），走的 .catch 分支。那里同样是静默结算的老毛病 ——
// 只补了成功那一处的话，这个 bug 会在另一条分支原样复现。
const failKey = ['v1', 'voucher-list', 11, 7, 202601, { page: 4 }]
const failEvents = []
const stopFail = queryCache.subscribe(failKey, (event) => failEvents.push(event.type))
let rejectFail
const failing = queryCache.fetch(failKey,
  () => new Promise((_resolve, reject) => { rejectFail = reject }),
  { profile: 'list', tags: ['vouchers', 'book:7'], scope: 'book' })
await waitFor(() => typeof rejectFail === 'function')
queryCache.invalidate({ scope: 'book', bookId: 7, tags: ['vouchers'] })
rejectFail(new Error('timeout'))
await assert.rejects(() => failing)
assert.ok(failEvents.includes('settled'),
  '在途被作废、随后又失败的那一趟没有发终止事件 —— 等它结束的一方会永远等下去')
stopFail()

queryCache._resetForTests()
console.log('query cache tests passed')
