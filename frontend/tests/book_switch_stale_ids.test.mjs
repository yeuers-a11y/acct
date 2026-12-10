/**
 * 切账套时，页面不许拿**上一本账的 id** 去查新账套。
 *
 * ## 生产实测（2026-11-28，acct.xins.live）
 *
 * 用户在页面上看到「会计期间不存在」，后端留痕（api.err.log）：
 *
 *   08:50:31  场景="GET /api/books/31/ledger/detail"  说明=会计期间不存在
 *   nginx: GET /api/books/31/ledger/detail
 *            ?subject_id=45731&from_period_id=905&period_id=905&...
 *
 * 库里一查：**期间 905 属于账套 30**（账套 31 自己那一期是 965），
 * 而科目 45731 属于账套 31 —— 「新账套的科目 + 旧账套的期间」的混搭。
 * 反过来的混搭也出现过：账套 30 + 科目 45731 → 404「科目不存在」。
 *
 * ## 根因
 *
 * 后端**是对的**：`api/ledger.py::_period` 按 `book_id + period_id` 查期间表，
 * 查不到就 404（ARCHITECTURE §1.7：ord 是账套内相对序号，放行跨账套的 id
 * 拿到的是错结果而不是空结果）。
 *
 * 错在前端：账簿三视图当时的守卫只有「期间池非空」这一道 ——
 * 而切账套那一瞬，池子里装着的还是**上一本账**的期间（非空！），闸门形同虚设。
 * store 里其实早就有现成的判据 `periodsReady`（periodsBookId === bookId），
 * 凭证列表与首页都在用，**账簿三视图没接**。
 *
 * ## 三半都要钉住
 *
 *   1. **store**：账套一变，手上这批期间**同步**作废（不等新期间到）。
 *   2. **账簿三视图**：期间没到位（`periodsReady` 为 false）就不发查询；
 *      科目树还是上一本账的，也不发查询。
 *   3. **总账的科目清单**：连**账套**一起校验 —— 光校验年度不够，
 *      两本账同一年时，旧账套的科目 id 照样送得出去。
 *
 * ## 同一根因的另一个变体：**跨年度**（2026-11-28 第二轮）
 *
 * 顶栏换年份时，**旧的那个页面实例**（重挂前它还活着）手里握着上一年的
 * 科目树，而期间已经是新一年的了：
 *
 *   账套 37、科目 56582（**2024** 年的那张表）配期间 1273（**2026** 年）
 *     → GET /api/books/37/ledger/detail → 404「科目不存在」
 *
 * 科目表每个会计年度各有一份（后端迁移 0032）—— 2026 的 1001 与 2027 的 1001
 * 是两行不同的记录，id 也不同。后端按「止期所在年度」校验科目，
 * 年份对不上就是 404。
 */
import { createServer } from 'vite'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('../', import.meta.url))

// store 在模块顶层就读 localStorage —— 先给它一个替身。
globalThis.localStorage = {
  _m: {},
  getItem(k) { return this._m[k] ?? null },
  setItem(k, v) { this._m[k] = String(v) },
  removeItem(k) { delete this._m[k] }
}
globalThis.location = { hash: '#/detail-ledger' }

const vite = await createServer({
  root: ROOT, logLevel: 'error', server: { middlewareMode: true }
})
const { useSessionStore } = await vite.ssrLoadModule('/src/stores/session.js')
const { http } = await vite.ssrLoadModule('/src/api/client.js')
const { setActivePinia, createPinia } = await import('pinia')

let pass = 0, fail = 0
const t = async (name, fn) => {
  try { await fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}

/** 造一个账套的期间（12 个月，ord 从 1 起）。 */
function periodsOf(bookId, startId) {
  return Array.from({ length: 12 }, (_, i) => ({
    id: startId + i, code: `2026-${String(i + 1).padStart(2, '0')}`,
    year: 2026, month: i + 1, ord: i + 1, locked: false
  }))
}

/** 拦下期间接口并**卡住**它 —— 「请求还在路上」正是这个 bug 的现场。 */
function stubPeriods() {
  const real = http.get
  const gates = {}
  http.get = (url, ...rest) => {
    const m = /\/books\/(\d+)\/periods/.exec(url)
    if (m) {
      const id = Number(m[1])
      gates[id] = gates[id] || []
      return new Promise((res) => {
        gates[id].push(() => res({ data: periodsOf(id, id === 6 ? 73 : 1) }))
      })
    }
    return real(url, ...rest)
  }
  return {
    release(bookId) { (gates[bookId] || []).splice(0).forEach((fn) => fn()) },
    restore() { http.get = real }
  }
}

let pinia
function fresh(setup = {}) {
  pinia = createPinia()
  setActivePinia(pinia)
  const s = useSessionStore()
  s.$reset()
  Object.assign(s, setup)
  return s
}

/** 旧账套（6）在 store 里的样子：期间 73~84，当前停在 73。 */
function oldBookState() {
  return { bookId: 6, periodsBookId: 6, periods: periodsOf(6, 73), periodId: 73 }
}

const src = (rel) => fs.readFileSync(new URL(rel, import.meta.url), 'utf8')
const DETAIL = src('../src/views/ledger/DetailLedger.vue')
const GENERAL = src('../src/views/ledger/GeneralLedger.vue')
const BALANCE = src('../src/views/ledger/BalanceSheet.vue')

/** 抠出 `function <name>(...) {...}` 的整段源码（页面上真在用的那段）。 */
function grabFn(name, source) {
  const m = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(source)
  assert.ok(m, `源码里找不到 function ${name}(`)
  const open = source.indexOf('(', m.index)
  let depth = 0, quote = null, k = open
  for (; k < source.length; k++) {
    const c = source[k]
    if (quote) {
      if (c === '\\') { k++; continue }
      if (c === quote) quote = null
      continue
    }
    if (c === "'" || c === '"' || c === '`') { quote = c; continue }
    if (c === '(') depth++
    else if (c === ')') { depth--; if (depth === 0) break }
  }
  const bodyStart = source.indexOf('{', k)
  depth = 0
  quote = null
  for (let j = bodyStart; j < source.length; j++) {
    const c = source[j]
    if (quote) {
      if (c === '\\') { j++; continue }
      if (c === quote) quote = null
      continue
    }
    if (c === "'" || c === '"' || c === '`') { quote = c; continue }
    if (c === '{') depth++
    else if (c === '}') { depth--; if (depth === 0) return source.slice(m.index, j + 1) }
  }
  throw new Error(`${name} 的函数体没配平`)
}

console.log('== 一、store：账套一变，手上这批期间立刻作废 ==')

await t('v-model 先写了 bookId 的那一瞬，旧期间就已经不在手上了', async () => {
  const s = fresh(oldBookState())
  // 顶栏是 v-model="store.bookId"：新账套**先**被写进 store，
  // @change 里再调 setBook —— 进来时 bookId 已经是新的了。
  // 页面正是在「bookId 变了」这一瞬醒来发请求的，所以清理必须是**同步**的。
  s.bookId = 1
  assert.equal(s.periods.length, 0, '旧账套的期间还在手上 —— 页面会拿着它去查新账套')
  assert.equal(s.periodId, 0, '旧账套的 periodId 还挂在 store 上')
  assert.equal(s.periodsBookId, 0, '还认得出手上这批期间属于旧账套')
  assert.equal(s.periodsReady, false, '期间都没到位就说 ready 了')
})

await t('新账套的期间到位后，periodsReady 才为 true', async () => {
  const stub = stubPeriods()
  try {
    const s = fresh(oldBookState())
    s.bookId = 1
    const p = s.setBook(1)
    assert.equal(s.periodsReady, false, '新期间还没到就说 ready 了')
    stub.release(1)
    await p
    assert.equal(s.periodsBookId, 1)
    assert.equal(s.periodsReady, true)
    assert.equal(s.periodId, 1, '新账套的期间没落到位')
    assert.equal(s.periods.every((p) => p.id !== 73), true, '旧账套的期间还在手上')
  } finally { stub.restore() }
})

await t('没切账套时，手上的期间一根都不动', async () => {
  const s = fresh(oldBookState())
  s.periodId = 74
  assert.equal(s.periods.length, 12, '没切账套就把期间清了')
  assert.equal(s.periodId, 74)
  assert.equal(s.periodsReady, true)
})

console.log('== 二、账簿三视图：期间没到位就不发查询 ==')

await t('明细账：取数前先问 periodsReady', () => {
  assert.ok(DETAIL.includes('store.periodsReady'),
    '明细账没接 periodsReady —— 切账套那一瞬它会拿旧期间去查新账套')
})

await t('总账：取数前先问 periodsReady', () => {
  assert.ok(GENERAL.includes('store.periodsReady'),
    '总账没接 periodsReady —— 切账套那一瞬它会拿旧期间去查新账套')
})

await t('余额表：取数前先问 periodsReady', () => {
  assert.ok(BALANCE.includes('store.periodsReady'),
    '余额表没接 periodsReady —— 切账套那一瞬它会拿旧期间去查新账套')
})

await t('三页的「期间归位」也要问 periodsReady（池子里的旧期间一个都不能留）', () => {
  for (const [name, code] of [['明细账', DETAIL], ['总账', GENERAL], ['余额表', BALANCE]]) {
    assert.ok(/!store\.periodsReady\s*\|\|\s*!pool\.length|!pool\.length\s*\|\|\s*!store\.periodsReady/.test(code),
      `${name}的归位没先问 periodsReady —— 旧期间的 id 会被留在下拉里`)
  }
})

console.log('== 三、科目也是按账套走的 ==')

await t('明细账：科目树还是上一本账的，就不发查询', () => {
  assert.ok(DETAIL.includes('subjectsBookId !== store.bookId'),
    '明细账没守「树属于当前账套」这一道 —— 旧账套的科目 id 送出去就是 404')
})

await t('明细账：科目树还是**上一年的**，也不发查询', () => {
  assert.ok(DETAIL.includes('subjectsYear'),
    '明细账没记这份树是哪一年的 —— 科目表每年各有一份，换年份时旧树里的 id 照样送得出去')
})

await t('总账：科目清单要连**账套**一起校验（光看年度不够）', () => {
  assert.ok(GENERAL.includes('dataBookId'),
    '总账没记这份清单是哪本账的 —— 两本账同一年时，旧账套的科目 id 照样送得出去')
})

console.log('== 四、**行为**：从真实源码里抠出 load() 跑一遍 ==')

/**
 * 抠的是**页面上真在用的那段源码**（不是抄一份等价实现）——
 * 抄一份的话，改源码而测试不动，测的就不是同一件事了。
 */
function makeLoad(source, deps) {
  const body = grabFn('load', source.slice(source.indexOf('<script setup>')))
  const factory = new Function('deps', `
    const store = deps.store
    const subjectId = deps.subjectId
    const fromId = deps.fromId
    const toId = deps.toId
    const subjectsBookId = deps.subjectsBookId
    const subjectsYear = deps.subjectsYear
    const yearPeriods = deps.yearPeriods
    const fromSubjectId = deps.fromSubjectId
    const toSubjectId = deps.toSubjectId
    const isComprehensive = deps.isComprehensive
    const includeUnposted = deps.includeUnposted
    const api = deps.api
    const run = deps.run
    const isStale = deps.isStale
    const data = deps.data
    const cacheKey = deps.cacheKey
    const applyData = deps.applyData
    const ledgerCache = deps.ledgerCache
    const cachedAt = deps.cachedAt
    // 2026-12-10 补的三样（明细账 load() 现在还问它们）：
    //   alive —— 这一页是不是还在屏上（卸载后不许再发请求）
    //   periodBelongsToBook —— 这个期间是不是当前账套的
    //   anchorPeriods —— 条件不对时的归位动作
    const alive = deps.alive === undefined ? true : deps.alive
    const anchorPeriods = deps.anchorPeriods || (() => {})
    const periodBelongsToBook = deps.periodBelongsToBook
      || ((id) => (deps.store.periods || []).some((p) => p.id === id))
    ${body}
    return load
  `)
  return factory(deps)
}

/** 造一份能跑的依赖（默认：一切正常）。 */
function loadDeps(over = {}) {
  const base = {
    store: {
      bookId: 7, periodsReady: true, currentYear: 2026,
      // 手上这批期间：当前账套的（判「期间归不归这本账」要用）
      periods: [{ id: 3, code: '2026-11', year: 2026 }],
    },
    subjectId: { value: 11 },
    fromId: { value: 3 },
    toId: { value: 3 },
    subjectsBookId: 7,
    subjectsYear: 2026,
    yearPeriods: { value: [{ id: 3, code: '2026-11', year: 2026 }] },
    fromSubjectId: { value: null },
    toSubjectId: { value: null },
    isComprehensive: { value: false },
    includeUnposted: { value: true },
    api: { detail: async () => ({ rows: [] }), general: async () => ({ rows: [] }), balance: async () => ({ rows: [] }) },
    run: async (task) => task(),
    isStale: () => false,
    data: { value: { rows: [] } },
    cacheKey: () => 'k',
    applyData: () => {},
    ledgerCache: { writeData: () => {} },
    cachedAt: { value: 0 },
    alive: true,
    anchorPeriods: () => {},
  }
  return { ...base, ...over }
}

await t('明细账 load：期间没到位 → 一个请求都不发', async () => {
  let asked = 0
  const deps = loadDeps({
    store: { bookId: 7, periodsReady: false },   // ← 切账套那一瞬
    api: { detail: async () => { asked++; return { rows: [] } } },
  })
  const load = makeLoad(DETAIL, deps)
  await load()
  assert.equal(asked, 0, '期间没到位还发请求 —— 那一刻手上是上一本账的期间')
})

await t('明细账 load：科目树还是上一本账的 → 一个请求都不发', async () => {
  let asked = 0
  const deps = loadDeps({
    subjectsBookId: 6,                          // ← 树还是账套 6 的
    api: { detail: async () => { asked++; return { rows: [] } } },
  })
  const load = makeLoad(DETAIL, deps)
  await load()
  assert.equal(asked, 0, '树还是旧账套的还发请求 —— 旧科目 id 送出去就是 404')
})

await t('明细账 load：科目树还是**上一年的** → 一个请求都不发', async () => {
  let asked = 0
  const deps = loadDeps({
    // ← 树是 2024 那张（顶栏换年份前拉的那份），期间已经是 2026 的了
    subjectsYear: 2024,
    store: { bookId: 7, periodsReady: true, currentYear: 2026 },
    api: { detail: async () => { asked++; return { rows: [] } } },
  })
  const load = makeLoad(DETAIL, deps)
  await load()
  assert.equal(asked, 0,
    '拿上一年的科目 id 查这一年的账 —— 科目表每年各有一份，id 每年都换，后端 404')
})

await t('明细账 load：一切正常时照常发请求（闸门没把正路也堵死）', async () => {
  let asked = 0
  const deps = loadDeps({
    api: { detail: async () => { asked++; return { rows: [] } } },
  })
  const load = makeLoad(DETAIL, deps)
  await load()
  assert.equal(asked, 1, '闸门把正常查询也堵住了')
})

await t('明细账 load：起止期间不是当前账套的 → 这一趟不发', async () => {
  let asked = 0
  let sent = null
  const deps = loadDeps({
    // from/to 是**上一个账套**的期间（账套 31 的 965，当前账套是 30）
    fromId: { value: 965 },
    toId: { value: 965 },
    api: { detail: async (bookId, params) => {
      asked++; sent = params; return { rows: [] }
    } },
  })
  const load = makeLoad(DETAIL, deps)
  await load()
  assert.equal(asked, 0,
    '拿别的账套的期间去查 —— 后端按 book_id 一查就 404「会计期间不存在」')
  assert.equal(sent, null)
})

await t('明细账 load：期间不属于当前账套 → 先归位，再按归位后的条件发', async () => {
  let asked = 0
  let sent = null
  const deps = loadDeps({
    fromId: { value: 965 },
    toId: { value: 965 },
    // 归位动作：把起止期间落到当前账套当前那一期
    anchorPeriods: () => { deps.fromId.value = 3; deps.toId.value = 3 },
    api: { detail: async (bookId, params) => {
      asked++; sent = params; return { rows: [] }
    } },
  })
  const load = makeLoad(DETAIL, deps)
  await load()
  assert.equal(asked, 1, '归位之后这一趟就该照常发')
  assert.equal(sent.from_period_id, 3, '发出去的还是没归位的那个 id')
  assert.equal(sent.period_id, 3)
})

await t('明细账 load：页面已经不在屏上了（卸载后）→ 一个请求都不发', async () => {
  let asked = 0
  const deps = loadDeps({
    alive: false,
    api: { detail: async () => { asked++; return { rows: [] } } },
  })
  const load = makeLoad(DETAIL, deps)
  await load()
  assert.equal(asked, 0,
    '僵尸实例还在发请求 —— 它手里的期间是上一个账套的，后端 404「会计期间不存在」')
})

console.log(`\n${fail ? 'FAIL' : 'PASS'}：${pass} 通过，${fail} 失败`)
await vite.close()
process.exit(fail === 0 ? 0 : 1)
