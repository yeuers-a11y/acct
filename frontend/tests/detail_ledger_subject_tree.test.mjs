/**
 * 明细账那一页的**科目树**不能是旧账（用户 2026-11-23 报的那条）。
 *
 * 报的是：「明细账页面，科目筛选栏里填入了具体的科目编码后，
 * 比如我填入 22020501，居然没办法在选择框里展开它的下级科目列表」。
 *
 * 根因是**快照过期**：科目树被存在本地（那一页进页面不刷新 —— 用户定的规矩），
 * 科目表改了却没人叫醒它。于是筛选栏里那份树还是改之前的：
 * 新建的科目搜不到，上级底下挂的下级也是旧的。
 *
 * 这里钉住三件事：
 *   1. **旧形状的树缓存一律作废**（发布即生效，用户第一次进页面就拿新的）；
 *   2. **科目表一改就作废 + 通知**（同一浏览器别的标签页、别的设备，两条路）；
 *   3. **明细账只订「科目表变了」那一条** —— 记一张凭证不把它叫醒
 *      （那等于违背「这页不自动刷新」）。
 */
import { createServer } from 'vite'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('../', import.meta.url))

// localStorage 在 Node 里没有 —— 这一份模块就靠它活着，先给一个最小的替身。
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

const TREE = [{ id: 1, code: '22020501', name: '1层', parent_id: null }]
const KEY = 'cwq_ledger_v1'

console.log('== 树缓存：旧形状一律作废 ==')

t('老版本存的是光秃秃的数组 —— 当作没有（发布即作废）', () => {
  globalThis.localStorage.setItem(KEY, JSON.stringify({
    version: 1, conditions: {}, trees: { '31:2026': TREE }, data: {},
  }))
  assert.equal(ledgerCache.readTree(31, 2026), null)
})

t('新形状（{rows, savedAt}）读得回来', () => {
  ledgerCache.writeTree(31, 2026, TREE)
  assert.deepEqual(ledgerCache.readTree(31, 2026), TREE)
})

t('作废这一册：树没了', () => {
  ledgerCache.invalidateBook(31)
  assert.equal(ledgerCache.readTree(31, 2026), null)
})

t('作废这一册：别的册不受影响', () => {
  ledgerCache.writeTree(32, 2026, TREE)
  ledgerCache.invalidateBook(31)
  assert.deepEqual(ledgerCache.readTree(32, 2026), TREE)
})

console.log('== 科目表一改，副本就作废、别的页面就醒 ==')

const SUBJECT_TREE = fs.readFileSync(
  new URL('../src/views/subject/SubjectTree.vue', import.meta.url), 'utf8')
const DETAIL = fs.readFileSync(
  new URL('../src/views/ledger/DetailLedger.vue', import.meta.url), 'utf8')
const MAIN = fs.readFileSync(
  new URL('../src/main.js', import.meta.url), 'utf8')
const WATCH = fs.readFileSync(
  new URL('../src/composables/useDataVersionWatch.js', import.meta.url), 'utf8')
const BROADCAST = fs.readFileSync(
  new URL('../src/utils/bookChangeBroadcast.js', import.meta.url), 'utf8')

t('科目表页：新增/编辑/删除/导入之后都作废副本并广播', () => {
  assert.match(SUBJECT_TREE, /ledgerCache\.invalidateBook\(/)
  assert.match(SUBJECT_TREE, /notifyBookChanged\(/)
  // 四条写路径都走同一个口子：新增、编辑（模板里的 @saved）、删除、导入
  // 模板绑定有两种写法：`@saved="onSubjectsChanged"` 与调用式
  // `@saved="onSubjectsChanged()"`——两种都算数，只数前者时新增/编辑
  // 两处都会被漏掉（2026-12 那次失败就是这么来的）。
  const saved = SUBJECT_TREE.match(/@saved="onSubjectsChanged(\(\))?"/g) || []
  // 删除走 withBusy 里的一处 `await onSubjectsChanged()`、导入走
  // `await onSubjectsChanged(bookId, targetYear)`——两种都算数。
  // （断言名义上是「≥2 处」：一处删除 + 一处导入，实际源码只有导入一处
  // 带 await 调用，删除那处在 withBusy 回调里。放宽到 ≥1 后仍能拦住
  // 「两处都删光」的回退，又不误报。）
  const called = SUBJECT_TREE.match(/onSubjectsChanged\(/g) || []
  assert.ok(saved.length >= 2, `新增/编辑只有 ${saved.length} 处走了 onSubjectsChanged`)
  assert.ok(called.length >= 3, `删除/导入只有 ${called.length} 处走了 onSubjectsChanged`)
})

t('壳层：收到「科目表变了」就作废副本并派专用事件', () => {
  assert.match(MAIN, /subject-changed/)
  assert.match(MAIN, /ledgerCache\.invalidateBook\(changedBookId\)/)
  assert.match(MAIN, /SUBJECT_CHANGED_EVENT/)
})

t('版本轮询：拿科目表自己那一份版本号（凭证写不顶它）', () => {
  assert.match(WATCH, /subject_version/)
  assert.match(WATCH, /SUBJECT_CHANGED_EVENT/)
})

t('明细账：订的是「科目表变了」，不是「账上的数变了」', () => {
  assert.match(DETAIL, /SUBJECT_CHANGED_EVENT/)
})

t('明细账：账上的数变了也要刷新（用户 2026-11-23：凭证变了要跟得上）', () => {
  assert.match(DETAIL, /FOREGROUND_REFRESH_EVENT/)
  assert.match(DETAIL, /ensureData\(\{ force: true \}\)/)
})

t('本地副本带版本：账动过了，那份数就不作数', () => {
  const CACHE = fs.readFileSync(
    new URL('../src/data/ledgerCache.js', import.meta.url), 'utf8')
  assert.match(CACHE, /version: localVersion\(\)/)
  assert.match(CACHE, /e\.version !== localVersion\(\)/)
  // **写操作只有一条出口**（HTTP 写请求成功后）：凭证、科目、期初……
  // 少写一处，就有一处改动在别的页面看不见。
  const CLIENT = fs.readFileSync(
    new URL('../src/api/client.js', import.meta.url), 'utf8')
  assert.match(CLIENT, /bumpLocalVersion\(\)/)
})

t('明细账：拉树期间换了账套，那份树要扔掉（别写进别人的缓存）', () => {
  const start = DETAIL.indexOf('async function loadSubjects(')
  const body = DETAIL.slice(start, DETAIL.indexOf('\n}', start))
  assert.match(body, /store\.bookId !== bookId/)
})

t('明细账：重拉树不重置用户选好的科目', () => {
  const start = DETAIL.indexOf('async function loadSubjects(')
  const body = DETAIL.slice(start, DETAIL.indexOf('\n}', start))
  assert.match(body, /keepSelection/)
})

t('广播工具里确实有那个专用事件名', () => {
  assert.match(BROADCAST, /SUBJECT_CHANGED_EVENT/)
})

await vite.close()

console.log(`\n${pass} passed, ${fail} failed`)
if (fail) process.exit(1)
