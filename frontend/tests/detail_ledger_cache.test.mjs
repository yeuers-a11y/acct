/**
 * 明细账这一页的**本地副本**（用户 2026-11-23）。
 *
 * 「明细账页面是高频使用页面，现在每一次进入都要刷新，而且会丢失已经填写好的
 *   筛选条件。离开了这个页面再进来又是恢复到了初始状态，很不好用。我要求，
 *   这个页面不自动刷新，单次查询的数据信息缓存到本地，只有变更筛选条件、
 *   或手动点击收起侧边栏旁边的刷新按钮时，才向后端请求最新的数据
 *   （这也要求浏览器的网页刷新也不能破坏本地缓存，不能刷新页面触发访问后端数据）」。
 *
 * 两半都要钉住：
 *   1. **副本本身**（data/ledgerCache.js，线上那份源码）—— 存什么、怎么分键、
 *      什么时候作废；
 *   2. **页面接上了它** —— 源码级断言，防止哪天又写回「进页面就发请求」。
 */
import { createServer } from 'vite'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('../', import.meta.url))

// localStorage 在 Node 里没有（Node 22 的 webstorage 还是实验特性）——
// 这一份模块就靠它活着，所以先给一个最小的替身。
class FakeStorage {
  constructor() { this.map = new Map() }
  getItem(k) { return this.map.has(k) ? this.map.get(k) : null }
  setItem(k, v) { this.map.set(k, String(v)) }
  removeItem(k) { this.map.delete(k) }
  clear() { this.map.clear() }
}
globalThis.localStorage = new FakeStorage()

const vite = await createServer({
  root: ROOT, logLevel: 'error', server: { middlewareMode: true },
})
const { ledgerCache } = await vite.ssrLoadModule('/src/data/ledgerCache.js')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}

const CONDITIONS = {
  subject: '1001', subFrom: '', subTo: '', from: '2026-10', to: '2026-10',
  unposted: true, pageSize: 50, page: 1, year: 2026,
}

console.log('== 条件：这一册各存一份 ==')

t('写进去读出来是同一份', () => {
  ledgerCache.writeConditions(7, 2026, CONDITIONS)
  assert.deepEqual(ledgerCache.readConditions(7, 2026), CONDITIONS)
})

t('换个账套读不到（不串册）', () => {
  assert.equal(ledgerCache.readConditions(8, 2026), null)
})

t('换年份：拿得到最近那一份，但**带着年份**（期间能不能取由页面定）', () => {
  // 期间是跨年不通用的：2026-10 在 2027 的期间表里不存在。
  // 所以换年后拿到的这份带着 year，页面自己决定哪些能取。
  const got = ledgerCache.readConditions(7, 2025)
  assert.ok(got, '换年连一份都拿不到 —— 换年后连科目都保不住')
  assert.equal(got.year, 2026, '没带着年份 —— 页面分不出这份是别的年的')
})

t('换年写的那份，各自存着（来回换年不互相顶掉）', () => {
  ledgerCache.writeConditions(7, 2027, { ...CONDITIONS, year: 2027, subject: '2202' })
  assert.equal(ledgerCache.readConditions(7, 2027).subject, '2202')
  assert.equal(ledgerCache.readConditions(7, 2026).subject, '1001')
})

console.log('')
console.log('== 数据：按「账套 + 这一组条件」分键 ==')

t('写进去读出来是同一份', () => {
  ledgerCache.writeData(7, 'k1', { rows: [{ a: 1 }] })
  const hit = ledgerCache.readData('k1')
  assert.deepEqual(hit.payload.rows, [{ a: 1 }])
  assert.ok(hit.savedAt > 0, '没记下取数时间')
})

t('键不一样就不串', () => {
  assert.equal(ledgerCache.readData('k2'), null)
})

t('没存过的键读出来是 null（不是 undefined）', () => {
  assert.equal(ledgerCache.readData('从来没有过的键'), null)
})

console.log('')
console.log('== 手动刷新：作废数据与科目树，留着条件 ==')

t('作废这一册的数据', () => {
  ledgerCache.writeData(7, 'k1', { rows: [] })
  ledgerCache.writeData(7, 'k3', { rows: [] })
  ledgerCache.invalidateBook(7)
  assert.equal(ledgerCache.readData('k1'), null)
  assert.equal(ledgerCache.readData('k3'), null)
})

t('别册的数据不动', () => {
  ledgerCache.writeData(8, 'other', { rows: [] })
  ledgerCache.invalidateBook(7)
  assert.ok(ledgerCache.readData('other'), '别册的数据被连带作废了')
})

t('条件留着 —— 刷的是数据，不是人填的筛选条件', () => {
  ledgerCache.writeConditions(7, 2026, CONDITIONS)
  ledgerCache.invalidateBook(7)
  assert.deepEqual(ledgerCache.readConditions(7, 2026), CONDITIONS)
})

t('科目树也作废（有人新加了科目，这一页要看得见）', () => {
  ledgerCache.writeTree(7, 2026, [{ id: 1, code: '1001' }])
  ledgerCache.writeTree(8, 2026, [{ id: 2, code: '1002' }])
  ledgerCache.invalidateBook(7)
  assert.equal(ledgerCache.readTree(7, 2026), null)
  assert.ok(ledgerCache.readTree(8, 2026), '别册的科目树被连带作废了')
})

console.log('')
console.log('== 登出：整份清掉（那是「这个人的账」）==')

t('登出后条件、数据、科目树都读不到', () => {
  ledgerCache.writeConditions(7, 2026, CONDITIONS)
  ledgerCache.writeData(7, 'k9', { rows: [] })
  ledgerCache.writeTree(7, 2026, [{ id: 1, code: '1001' }])
  ledgerCache.clearAll()
  assert.equal(ledgerCache.readConditions(7, 2026), null)
  assert.equal(ledgerCache.readData('k9'), null)
  assert.equal(ledgerCache.readTree(7, 2026), null)
})

t('别册的也不留 —— 登出清的是整份，不是「当前那一册」', () => {
  ledgerCache.writeConditions(8, 2026, CONDITIONS)
  ledgerCache.clearAll()
  assert.equal(ledgerCache.readConditions(8, 2026), null)
})

console.log('')
console.log('== 存不下的时候怎么办 ==')

t('太大的那一条不落盘（不能把 localStorage 撑爆）', () => {
  const huge = { rows: 'x'.repeat(3_000_000) }
  assert.equal(ledgerCache.writeData(7, 'huge', huge), false)
  assert.equal(ledgerCache.readData('huge'), null)
})

t('一册只留最近的几条，多的从最旧的开始扔', () => {
  for (let i = 0; i < 8; i++) ledgerCache.writeData(7, `p${i}`, { rows: [] })
  const keys = ['p0', 'p1', 'p2', 'p3', 'p4', 'p5', 'p6', 'p7']
  const alive = keys.filter((k) => ledgerCache.readData(k))
  assert.ok(alive.length <= 4, `留了 ${alive.length} 条（上限 4）`)
  assert.ok(ledgerCache.readData('p7'), '最新的一条被扔了')
})

t('存坏了就当没有 —— 不能因为缓存坏了就打不开页面', () => {
  globalThis.localStorage.setItem('cwq_ledger_v1', '{这不是 JSON')
  assert.equal(ledgerCache.readConditions(7, 2026), null)
  assert.equal(ledgerCache.readData('k1'), null)
})

console.log('')
console.log('== 页面接上了这份副本 ==')

const DETAIL = fs.readFileSync(
  new URL('../src/views/ledger/DetailLedger.vue', import.meta.url), 'utf8')
const MAIN_LAYOUT = fs.readFileSync(
  new URL('../src/layouts/MainLayout.vue', import.meta.url), 'utf8')
const SESSION = fs.readFileSync(
  new URL('../src/stores/session.js', import.meta.url), 'utf8')
const MOUNT = DETAIL.slice(
  DETAIL.indexOf('onMounted(async () => {'), DETAIL.indexOf('onUnmounted('))
const ENSURE_START = DETAIL.indexOf('async function ensureData(')
const ENSURE = DETAIL.slice(ENSURE_START, DETAIL.indexOf('\n}', ENSURE_START))
const STORE_WATCH = DETAIL.slice(
  DETAIL.indexOf('watch(() => [store.bookId, store.currentYear, store.periods.length]'))

t('进页面走「先看本地副本」那条路', () => {
  assert.match(MOUNT, /await ensureData\(\)/, '进页面没有走 ensureData')
  // ensureData 里：先读本地，命中就直接上屏；没有才问后端
  const readAt = ENSURE.indexOf('ledgerCache.readData(')
  const loadAt = ENSURE.indexOf('await load()')
  assert.ok(readAt >= 0, 'ensureData 没读本地副本')
  assert.ok(loadAt >= 0, 'ensureData 没有问后端的那条路')
  assert.ok(readAt < loadAt, '先取数后读副本 —— 顺序反了，进页面照样发请求')
})

t('「账套/期间到位」那条 watch 也走 ensureData（不是无条件 load）', () => {
  // 这一条 watch 在浏览器刷新之后也会响一次（bootstrap 把快照里的期间换成
  // 权威的那份）。无条件 load 的话，F5 之后照样发一趟请求 ——
  // 那正是用户 2026-11-23 点名要改掉的「每次进页面都要刷新」。
  const body = STORE_WATCH.slice(0, STORE_WATCH.indexOf('\n})'))
  assert.match(body, /await ensureData\(\)/, '那条 watch 不是走 ensureData')
  assert.ok(!/\n\s*load\(\)\n/.test(body), '那条 watch 里还有一句无条件 load()')
})

t('取回来的数要落一份本地（下次进页面才有副本）', () => {
  assert.match(DETAIL, /ledgerCache\.writeData\(/)
})

t('科目树也走本地（进页面不拉科目表）', () => {
  assert.match(DETAIL, /ledgerCache\.readTree\(/)
  assert.match(DETAIL, /ledgerCache\.writeTree\(/)
})

t('条件从本地补上（从侧栏进来时地址栏是空的）', () => {
  assert.match(DETAIL, /ledgerCache\.readConditions\(/)
  assert.match(DETAIL, /applySavedConditions\(got\)/)
})

t('条件写进本地（在复原之后才写，别把默认值顶掉用户那组）', () => {
  assert.match(DETAIL, /conditionsArmed\.value = true/)
  assert.match(DETAIL, /ledgerCache\.writeConditions\(/)
})

t('页头上标出「这是本地副本」', () => {
  assert.match(DETAIL, /cachedAt/)
})

t('顶栏那个刷新按钮：壳层发信号，页面自己作废本地副本', () => {
  assert.match(MAIN_LAYOUT, /notifyManualRefresh\(\)/)
  assert.match(DETAIL, /MANUAL_REFRESH_EVENT/)
  assert.match(DETAIL, /ledgerCache\.invalidateBook\(/)
})

t('点刷新时把在途那一趟也作废（旧数不许写回本地副本）', () => {
  // 在途那一趟取的是「点刷新之前」的数。它要是比新那一趟回来得晚，
  // 就会把旧数写回副本 —— 用户点了刷新，下次进页面看到的还是旧的。
  const handler = DETAIL.slice(
    DETAIL.indexOf('function onManualRefresh('),
    DETAIL.indexOf('/** 起止必须落在顶栏那个年份里'))
  assert.match(handler, /invalidate\(\)/, '在途那一趟没作废')
  assert.ok(handler.indexOf('invalidate()') < handler.indexOf('ledgerCache.invalidateBook('),
    '先作废副本、后作废在途那一趟 —— 中间它就把旧数写回去了')
})

t('这一页不再订「切回前台重取」（那等于每次进页面都刷一遍）', () => {
  assert.ok(!DETAIL.includes('useForegroundRefresh('), '又订上切回前台重取了')
  // 说明：这一页订的是「**账上的数变了**」那一条事件（凭证变了要跟得上，
  // 用户 2026-11-23 明确要求的）。「切回前台就重取」那条由壳层按路由白名单
  // 派，明细账不在名单里 —— 切回前台不会把这一页刷一遍。
})

t('键在发请求时就算好（不是响应回来之后才算）', () => {
  // **为什么**：这一趟在路上的工夫，顶栏可能换了期间、科目可能换了。
  // 回来之后再算键，等于把**旧条件**的数写进**新条件**的键下 —— 下次进这一页，
  // 筛选条件与表里的数对不上，界面上却看不出哪里不对。
  const LOAD = DETAIL.slice(
    DETAIL.indexOf('async function load('), DETAIL.indexOf('async function ensureData('))
  const keyAt = LOAD.indexOf('const key = cacheKey()')
  const reqAt = LOAD.indexOf('await run(')
  const guardAt = LOAD.indexOf('if (key !== cacheKey()) return')
  const writeAt = LOAD.indexOf('ledgerCache.writeData(store.bookId, key, d)')
  assert.ok(keyAt >= 0, '请求前没算键')
  assert.ok(keyAt < reqAt, '键是响应回来之后才算的 —— 条件在途中变了就写错键')
  assert.ok(guardAt > reqAt, '条件在途中变了也没挡住')
  assert.ok(writeAt > guardAt, '落盘用的不是请求时那个键')
})

t('登出把这份副本清掉（那是「这个人的账」）', () => {
  assert.match(SESSION, /ledgerCache\.clearAll\(\)/)
})

await vite.close()

console.log('')
console.log(`${pass} passed, ${fail} failed`)
if (fail) process.exit(1)
