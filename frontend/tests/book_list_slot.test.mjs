/**
 * 连点判定与那一批账套的进出。
 *
 * 用 vite 的 ssrLoadModule 直接加载**真实的源码**（零新依赖）。
 */
import { createServer } from 'vite'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

// store 在模块顶层就读 localStorage，必须先装好再加载
globalThis.localStorage = {
  _m: {},
  getItem(k) { return this._m[k] ?? null },
  setItem(k, v) { this._m[k] = String(v) },
  removeItem(k) { delete this._m[k] }
}
globalThis.location = { hash: '#/books' }

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const server = await createServer({
  root: ROOT, logLevel: 'error', server: { middlewareMode: true }
})

const { bookSelectOptions, pushTap, resetTaps } = await server.ssrLoadModule('/src/utils/bookListSlot.js')
const { useSessionStore } = await server.ssrLoadModule('/src/stores/session.js')
const { http } = await server.ssrLoadModule('/src/api/client.js')
const queryCache = (await server.ssrLoadModule('/src/data/queryCache.js')).default
const { createPinia, setActivePinia } = await import('pinia')

const read = (p) => fs.readFileSync(new URL(p, import.meta.url), 'utf8')
const UTIL = read('../src/utils/bookListSlot.js')
const LAYOUT = read('../src/layouts/MainLayout.vue')
const BOOKS = read('../src/views/book/BookManager.vue')
const ROUTER = read('../src/router/index.js')
const SESSION = read('../src/stores/session.js')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}
const ta = async (name, fn) => {
  try { await fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}

// ---------------------------------------------------------------- 假的接口

const calls = []
let books = []
let archived = []
let limits = null

http.get = (url) => {
  calls.push({ method: 'get', url })
  if (String(url).includes('archive-limits')) return Promise.resolve({ data: limits })
  if (String(url).includes('/archived')) return Promise.resolve({ data: archived })
  if (/\/periods/.test(String(url))) return Promise.resolve({ data: [] })
  if (String(url) === '/books') return Promise.resolve({ data: books })
  return Promise.resolve({ data: null })
}
http.post = (url) => {
  calls.push({ method: 'post', url })
  if (String(url).includes('archive-session')) {
    return Promise.resolve({ data: { ok: true, until: new Date(Date.now() + 100000).toISOString() } })
  }
  return Promise.resolve({ data: { ok: true } })
}
http.request = (config) => {
  calls.push({ method: config.method, url: config.url })
  return Promise.resolve({ data: { ok: true, was_open: true, archived_count: 0 } })
}
http.delete = (url) => {
  calls.push({ method: 'delete', url })
  return Promise.resolve({ data: { ok: true } })
}

function fresh(setup = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const s = useSessionStore()
  s.$reset()
  Object.assign(s, setup)
  return s
}

const LIMITS = { tapCount: 3, tapWindowMs: 1000, tapMinGapMs: 60 }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

console.log('== 连点判定 ==')

t('窗口内连点成立', () => {
  let r = pushTap([], 0, LIMITS)
  assert.equal(r.fired, false)
  r = pushTap(r.taps, 200, LIMITS)
  assert.equal(r.fired, false)
  r = pushTap(r.taps, 400, LIMITS)
  assert.equal(r.fired, true)
  assert.deepEqual(r.taps, [], '成立之后计数要清掉')
})

t('窗口外的连点不成立', () => {
  let r = pushTap([], 0, LIMITS)
  r = pushTap(r.taps, 600, LIMITS)
  r = pushTap(r.taps, 1200, LIMITS)
  assert.equal(r.fired, false)
})

t('挨得太近的那一次不算', () => {
  const slow = { ...LIMITS, tapMinGapMs: 200 }
  let r = pushTap([], 0, slow)
  r = pushTap(r.taps, 100, slow)
  assert.deepEqual(r.taps, [0], '挨得太近也记进去了')
  r = pushTap(r.taps, 150, slow)
  assert.deepEqual(r.taps, [0], '挨得太近也记进去了')
  assert.equal(r.fired, false)
})

t('没有阈值就不成立', () => {
  const r = pushTap([], 0, null)
  assert.equal(r.fired, false)
  assert.deepEqual(r.taps, [])
})

t('清零就是空数组', () => {
  assert.deepEqual(resetTaps(), [])
})

t('顶栏补上当前收起账套的名称', () => {
  const hidden = { id: 7, name: '泉州星悦荟商业管理有限公司' }
  const publicBooks = [{ id: 1, name: '公开账套' }]
  assert.deepEqual(
    bookSelectOptions(publicBooks, hidden).map((b) => [b.id, b.name]),
    [[7, '泉州星悦荟商业管理有限公司'], [1, '公开账套']],
  )
  assert.deepEqual(bookSelectOptions(publicBooks, publicBooks[0]), publicBooks, '公开账套不该重复')
})

console.log('')
console.log('== 调用方 ==')

/** 抠出一段源码（按花括号配平）。 */
function blockOf(src, marker) {
  const i = src.indexOf(marker)
  assert.ok(i > 0, '没找到 ' + marker)
  let depth = 0
  let j = src.indexOf('{', i)
  for (; j < src.length; j++) {
    if (src[j] === '{') depth++
    else if (src[j] === '}') { depth--; if (depth === 0) break }
  }
  return src.slice(i, j + 1)
}

const HOME_FN = blockOf(LAYOUT, 'function onHomeClick')
const HOME_SRC = LAYOUT.slice(
  LAYOUT.indexOf('let taps = resetTaps()'),
  LAYOUT.indexOf(HOME_FN) + HOME_FN.length
)

/** 把那一段源码装成一个能点的壳。 */
function homeFor(route, store) {
  const factory = new Function('route', 'router', 'store', 'pushTap', 'resetTaps',
    `${HOME_SRC}\n return { onHomeClick, count: () => taps.length }`)
  return factory(route, { push() {} }, store, pushTap, resetTaps)
}

t('别处的点击清零', () => {
  let opened = 0
  const store = { archiveLimits: LIMITS, openArchivedList() { opened++ } }
  const route = { name: 'vouchers' }
  const home = homeFor(route, store)
  home.onHomeClick()
  assert.equal(opened, 0)
  assert.equal(home.count(), 0)
})

t('别处点一下、再点两下 —— 不成立', async () => {
  let opened = 0
  const store = { archiveLimits: LIMITS, openArchivedList() { opened++ } }
  homeFor({ name: 'vouchers' }, store).onHomeClick()
  const route = { name: 'books' }
  const home = homeFor(route, store)
  home.onHomeClick()
  await sleep(90)
  home.onHomeClick()
  assert.equal(opened, 0, '跨页的点击凑齐了')
})

await ta('同一页上连点三次 —— 成立', async () => {
  let opened = 0
  const store = { archiveLimits: LIMITS, openArchivedList() { opened++ } }
  const home = homeFor({ name: 'books' }, store)
  home.onHomeClick()
  await sleep(90)
  home.onHomeClick()
  await sleep(90)
  home.onHomeClick()
  assert.equal(opened, 1)
})

console.log('')
console.log('== 那一批 ==')

await ta('一本都没有：不发请求', async () => {
  calls.length = 0
  archived = [{ id: 9, role: 'OWNER' }]
  const s = fresh({ archiveCount: 0 })
  const r = await s.openArchivedList()
  assert.equal(r, false)
  assert.equal(calls.length, 0, '发过请求')
  assert.equal(s.archivedMode, false)
  assert.deepEqual(s.archivedBooks, [])
})

await ta('取回来是空的：不留状态', async () => {
  calls.length = 0
  archived = []
  const s = fresh({ archiveCount: 2 })
  const r = await s.openArchivedList()
  assert.equal(r, false)
  assert.equal(s.archivedMode, false)
  assert.deepEqual(s.archivedBooks, [])
})

await ta('取回来有账套：切过去', async () => {
  archived = [{ id: 9, role: 'OWNER' }]
  const s = fresh({ archiveCount: 1 })
  const r = await s.openArchivedList()
  assert.equal(r, true)
  assert.equal(s.archivedMode, true)
  assert.equal(s.archivedBooks.length, 1)
  assert.ok(s.archiveUntil > Date.now())
})

await ta('到期：撤走、清缓存、换账套', async () => {
  const s = fresh({ books: [{ id: 1, role: 'OWNER' }, { id: 2, role: 'OWNER' }], bookId: 2 })
  s.enterArchivedMode([{ id: 2, role: 'OWNER' }, { id: 3, role: 'OWNER' }],
    Date.now() - 1000, 100000)
  await queryCache.fetch('archived-key', () => Promise.resolve({ x: 1 }),
    { scope: 'book', tags: ['book:2'] })
  assert.ok(queryCache.peek('archived-key'), '缓存里没有那条')
  assert.equal(s.checkArchiveSession(), true)
  assert.equal(s.archivedMode, false)
  assert.deepEqual(s.archivedBooks, [])
  assert.equal(s.bookId, 1, '当前账套还指着收着的那本')
  assert.equal(s.archiveExitPending, true, '没有要求回账套列表')
  assert.equal(queryCache.peek('archived-key'), null, '缓存没清')
})

await ta('用到那一本：期限续上', async () => {
  const s = fresh({ archiveCount: 1 })
  s.enterArchivedMode([{ id: 7, role: 'OWNER' }], Date.now() + 50000, 100000)
  const before = s.archiveUntil
  await new Promise((r) => setTimeout(r, 5))
  s.touchArchiveActivity(7)
  assert.ok(s.archiveUntil > before, '期限没续')
  const after = s.archiveUntil
  s.touchArchiveActivity(99)
  assert.equal(s.archiveUntil, after, '跟这一本无关也续了')
})

await ta('切到没收着的那本：会话关掉', async () => {
  calls.length = 0
  const s = fresh({ books: [{ id: 1, role: 'OWNER' }, { id: 9, role: 'OWNER' }], bookId: 9 })
  s.enterArchivedMode([{ id: 9, role: 'OWNER' }], Date.now() + 50000, 100000)
  await s.setBook(1)
  assert.ok(calls.some((c) => c.method === 'delete' && c.url === '/books/archive-session'),
    '会话没关')
  assert.equal(s.archivedMode, false)
  assert.deepEqual(s.archivedBooks, [])
})

await ta('切到收着的那本：会话不关', async () => {
  calls.length = 0
  const s = fresh({ books: [{ id: 1, role: 'OWNER' }], bookId: 1 })
  s.enterArchivedMode([{ id: 9, role: 'OWNER' }], Date.now() + 50000, 100000)
  await s.setBook(9)
  assert.ok(!calls.some((c) => c.method === 'delete'), '会话被关了')
  assert.equal(s.archivedMode, true)
})

await ta('没有会话：不发那条请求', async () => {
  calls.length = 0
  const s = fresh({ books: [{ id: 1, role: 'OWNER' }], bookId: 1 })
  await s.setBook(1)
  assert.ok(!calls.some((c) => c.method === 'delete'), '多发了一条请求')
})

await ta('正看着收着的那本：当前账套认得出它', async () => {
  const s = fresh({ books: [{ id: 1, role: 'OWNER' }], bookId: 9 })
  s.enterArchivedMode([{ id: 9, role: 'OWNER' }], Date.now() + 50000, 100000)
  s.bookId = 9
  assert.equal(s.currentBook?.id, 9, '当前账套认不出它')
  assert.equal(s.canWrite, true)
})

await ta('刷新列表：不清掉正看着的那本', async () => {
  books = [{ id: 1, role: 'OWNER' }]
  const s = fresh({ books: [{ id: 1, role: 'OWNER' }], bookId: 9 })
  s.enterArchivedMode([{ id: 9, role: 'OWNER' }], Date.now() + 50000, 100000)
  s.bookId = 9
  await s.loadBooks()
  assert.equal(s.bookId, 9, '正看着的那本被清掉了')
})

await ta('公开 bootstrap：不把收起态的当前账套顶掉', async () => {
  const s = fresh({
    user: { id: 1 },
    books: [{ id: 1, role: 'OWNER', years: [] }],
    bookId: 9,
    periods: [{ id: 91, year: 2026, month: 1, locked: false }],
    periodId: 91,
    periodsBookId: 9
  })
  s.enterArchivedMode([{ id: 9, role: 'OWNER', years: [] }], Date.now() + 50000, 100000)
  s.applyBootstrap({
    user: { id: 1 },
    books: [{ id: 1, role: 'OWNER', years: [] }],
    periods: [{ id: 11, year: 2026, month: 2, locked: false }],
    selected_book_id: 1,
    selected_period_id: 11,
    archived_count: 1
  })
  assert.equal(s.archivedMode, true)
  assert.equal(s.bookId, 9, '当前账套被公开 bootstrap 顶掉了')
  assert.equal(s.periodId, 91, '当前期间被公开 bootstrap 顶掉了')
})

await ta('收起列表刷新：改名/删除后跟着更新', async () => {
  archived = [{ id: 9, role: 'OWNER' }, { id: 10, role: 'OWNER' }]
  const s = fresh({ books: [{ id: 1, role: 'OWNER' }], bookId: 9 })
  s.enterArchivedMode([{ id: 9, role: 'OWNER' }, { id: 10, role: 'OWNER' }], Date.now() + 50000, 100000)
  await s.refreshArchivedBooks()
  assert.deepEqual(s.archivedBooks.map((b) => b.id), [9, 10])

  archived = [{ id: 10, role: 'OWNER' }]
  await s.refreshArchivedBooks()
  assert.equal(s.bookId, 10, '当前这本被删后没落到下一本')
  assert.equal(s.archivedMode, true)

  archived = []
  await s.refreshArchivedBooks()
  assert.equal(s.archivedMode, false)
  assert.equal(s.bookId, 1, '没有收起账套后没退回公开账')
})

await ta('放回最后一本：当前账套不先跳走', async () => {
  const s = fresh({ books: [{ id: 1, role: 'OWNER' }], bookId: 9 })
  s.enterArchivedMode([{ id: 9, role: 'OWNER' }], Date.now() + 50000, 100000)
  await s.exitArchivedMode({ keepCurrentBook: true })
  assert.equal(s.archivedMode, false)
  assert.equal(s.bookId, 9, '放回的那本还没进公开列表就被切走了')
})

await ta('跟那一本无关的请求：不关会话', async () => {
  calls.length = 0
  const s = fresh({ books: [{ id: 1, role: 'OWNER' }], bookId: 1 })
  s.enterArchivedMode([{ id: 9, role: 'OWNER' }], Date.now() + 50000, 100000)
  s.touchArchiveActivity(1)
  await sleep(5)
  assert.ok(!calls.some((c) => c.method === 'delete'), '会话被关了')
  assert.equal(s.archivedMode, true)
})

await ta('本地到期之后切账：那一头也作废', async () => {
  calls.length = 0
  archived = [{ id: 9, role: 'OWNER' }]
  const s = fresh({ books: [{ id: 1, role: 'OWNER' }], bookId: 9, archiveCount: 1 })
  await s.openArchivedList()
  s.enterArchivedMode([{ id: 9, role: 'OWNER' }], Date.now() - 1000, 100000)
  assert.equal(s.checkArchiveSession(), true)
  assert.equal(s.archivedMode, false)
  calls.length = 0
  await s.setBook(1)
  assert.ok(calls.some((c) => c.method === 'delete' && c.url === '/books/archive-session'),
    '那一头还开着')
})

console.log('')
console.log('== 源码 ==')

t('路由表没多一条', () => {
  assert.doesNotMatch(ROUTER, /archiv/i, '路由表里多了一条')
  assert.match(ROUTER, /name: 'books'/)
})

t('快照里没有收着的那本', async () => {
  const s = fresh({ user: { id: 1 }, books: [{ id: 1 }, { id: 2 }], bookId: 1 })
  s.archivedBooks = [{ id: 2 }]
  s.setPeriod(0)
  const raw = JSON.parse(localStorage.getItem('cwq_context_v1') || 'null')
  assert.ok(raw, '没写快照')
  assert.deepEqual(raw.books.map((b) => b.id), [1])
})

t('界面上不出现那两个词', () => {
  const tpl = (src) => src.slice(src.indexOf('<template>'), src.indexOf('</template>'))
  assert.doesNotMatch(tpl(BOOKS), /隐藏|归档/)
  assert.doesNotMatch(tpl(LAYOUT), /隐藏|归档/)
})

t('放回列表不按写权限藏起来', () => {
  const tpl = BOOKS.slice(BOOKS.indexOf('<template>'), BOOKS.indexOf('</template>'))
  assert.match(tpl, /v-if="store\.archivedMode"\s+class="tile-action restore-book-button"/)
  assert.doesNotMatch(tpl, /canWriteRole\(row\.role\)/)
})

t('收起列表内的编辑与初始化会刷新那一批', () => {
  assert.match(blockOf(BOOKS, 'async function onInitUpdated'), /refreshArchivedBooks/)
  assert.match(blockOf(BOOKS, 'async function submitEdit'), /refreshArchivedBooks/)
  assert.match(blockOf(BOOKS, 'async function restoreBook'), /keepCurrentBook: true/)
})

t('顶栏账套下拉不是只读公开列表', () => {
  // 下拉现在**按组分段**渲染，选项从每一段里取（v-for="b in g.books"）。
  // 收着的那一本仍然由 bookSelectOptions 补进来 —— 它在自己的那一段里
  // 只露个名字（不占序号），换回去的路不能断。
  assert.match(LAYOUT, /v-for="b in g\.books"/)
  assert.match(LAYOUT, /bookSelectOptions\(store\.books, store\.currentBook\)/)
})

t('到期后由布局回账套管理', () => {
  const watcher = blockOf(LAYOUT, 'watch(() => store.archiveExitPending')
  assert.match(watcher, /router\.replace\(\{ name: 'books' \}\)/)
})

/** 源码里的 .js 全文与 .vue 的脚本段。 */
function codeOf(file) {
  const src = fs.readFileSync(file, 'utf8')
  if (!file.endsWith('.vue')) return src
  const a = src.indexOf('<script')
  if (a < 0) return ''
  const b = src.indexOf('>', a) + 1
  const c = src.indexOf('</script>', b)
  return c < 0 ? '' : src.slice(b, c)
}

function walk(dir) {
  const out = []
  for (const name of fs.readdirSync(dir)) {
    const p = join(dir, name)
    if (fs.statSync(p).isDirectory()) out.push(...walk(p))
    else out.push(p)
  }
  return out
}

const SRC_DIR = join(ROOT, 'src')
const CODE_FILES = walk(SRC_DIR).filter((f) => /\.(js|vue)$/.test(f))

t('那几个数字不在源码里', () => {
  const literal = /(?<![\w.])(?:1500|120|600)(?![\w])/
  const feature = [
    join(SRC_DIR, 'utils/bookListSlot.js'),
    join(SRC_DIR, 'api/book.js'),
    join(SRC_DIR, 'api/client.js'),
    join(SRC_DIR, 'stores/session.js'),
    join(SRC_DIR, 'main.js'),
    join(SRC_DIR, 'layouts/MainLayout.vue'),
    join(SRC_DIR, 'views/book/BookManager.vue'),
  ]
  const scope = [...feature, ...walk(join(SRC_DIR, 'utils'))]
  for (const file of scope) {
    assert.doesNotMatch(codeOf(file), literal, file.slice(ROOT.length))
  }
})

t('点几下那个数不在源码里', () => {
  const bound = /(?:tap_?count|tap_?window|tap_?min|session_?seconds)\s*[:=]\s*\d/i
  for (const file of CODE_FILES) {
    assert.doesNotMatch(codeOf(file), bound, file.slice(ROOT.length))
  }
})

t('判定那个文件里只有 0 和 1', () => {
  assert.doesNotMatch(UTIL, /[2-9]/)
})

t('阈值是运行时拿的', () => {
  assert.match(SESSION, /archiveLimits/)
  assert.match(SESSION, /getArchiveLimits/)
})

console.log('')
console.log(fail ? `通过 ${pass} / 失败 ${fail}` : `通过 ${pass} / 失败 0`)
process.exit(fail ? 1 : 0)
