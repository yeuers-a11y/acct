/**
 * 明细账这一页的**本地缓存**（localStorage，跨刷新存活）。
 *
 * ## 为什么要有它
 *
 * 用户 2026-11-23：「明细账页面是高频使用页面，现在每一次进入都要刷新，
 * 而且会丢失已经填写好的筛选条件。离开了这个页面再进来又是恢复到了初始状态，
 * 很不不好用。我要求，这个页面不自动刷新，单次查询的数据信息缓存到本地，
 * 只有变更筛选条件、或手动点击收起侧边栏旁边的刷新按钮时，才向后端请求最新的数据
 * （这也要求浏览器的网页刷新也不能破坏本地缓存，不能刷新页面触发访问后端数据）」。
 *
 * 所以这里存三样东西：
 *   · **条件** —— 上一组筛选条件（从侧栏进来时地址栏上是没有的，得有地方接着用）；
 *   · **科目树** —— 进页面不再拉一次科目表；
 *   · **数据** —— 一次查询的结果，按「账套 + 这一组条件」分键。
 *
 * ## 与内存里那份 queryCache 的分工
 *
 * ``data/queryCache.js`` 是**内存**的（刷新页面就没了），而且它的读取侧
 * 永远回网络（``staleTime`` 全是 0，从来不作读源）。这一份是**落盘**的，
 * 专门给「进页面不该发请求」这件事用。
 *
 * ## 边界：本地副本会旧
 *
 * 用户点顶栏那个刷新按钮时，这一册的**数据与科目树**要作废
 * （**条件留着** —— 刷的是数据，不是人填的筛选条件）。作废的口子是
 * ``invalidateBook()``；壳层只发信号（``utils/manualRefreshEvent.js``），
 * 作废哪一份由页面自己决定。
 */

import { localVersion } from './localVersion'

/** 存盘的那一把钥匙。版本号变了就整份作废（格式改了就别读旧的）。 */
const STORAGE_KEY = 'cwq_ledger_v1'
const VERSION = 1

/** 单条查询结果的上限：超过就不落盘（localStorage 一般只有 5MB，别把它撑爆）。 */
const MAX_ENTRY_CHARS = 2_500_000
/** 一册最多留几条查询结果：留最近的，多的从最旧的开始扔。 */
const MAX_ENTRIES_PER_BOOK = 4
/** 整份缓存的体积上限。 */
const MAX_TOTAL_CHARS = 4_000_000

function storage() {
  try {
    // 隐私模式/禁用存储的浏览器里取 localStorage 本身就会抛。
    return typeof localStorage !== 'undefined' ? localStorage : null
  } catch {
    return null
  }
}

function emptyState() {
  return { version: VERSION, conditions: {}, trees: {}, data: {} }
}

function readState() {
  const s = storage()
  if (!s) return emptyState()
  try {
    const parsed = JSON.parse(s.getItem(STORAGE_KEY) || 'null')
    if (!parsed || parsed.version !== VERSION) return emptyState()
    return {
      version: VERSION,
      conditions: parsed.conditions && typeof parsed.conditions === 'object' ? parsed.conditions : {},
      trees: parsed.trees && typeof parsed.trees === 'object' ? parsed.trees : {},
      data: parsed.data && typeof parsed.data === 'object' ? parsed.data : {},
    }
  } catch {
    // 存坏了就当没有：这一页退回「每次都取」，不能因为缓存坏了就打不开页面。
    return emptyState()
  }
}

function writeState(state) {
  const s = storage()
  if (!s) return false
  try {
    s.setItem(STORAGE_KEY, JSON.stringify(state))
    return true
  } catch {
    // 配额满了：从最旧的一条开始扔，扔到装得下为止。
    // 全扔光还装不下就算了 —— 这一页退回「每次都取」，不能因为存不下就报错。
    const oldest = Object.entries(state.data)
      .sort((a, b) => (a[1]?.savedAt || 0) - (b[1]?.savedAt || 0))
    for (const [key] of oldest) {
      delete state.data[key]
      try {
        s.setItem(STORAGE_KEY, JSON.stringify(state))
        return true
      } catch { /* 继续扔 */ }
    }
    return false
  }
}

/** 一册留最近的几条，整份别超过体积上限：多出来的从最旧的开始扔。 */
function prune(state, bookId) {
  const mine = Object.entries(state.data).filter(([, e]) => e?.bookId === bookId)
  if (mine.length > MAX_ENTRIES_PER_BOOK) {
    mine.sort((a, b) => (a[1]?.savedAt || 0) - (b[1]?.savedAt || 0))
    for (const [key] of mine.slice(0, mine.length - MAX_ENTRIES_PER_BOOK)) delete state.data[key]
  }
  const oldest = Object.entries(state.data)
    .sort((a, b) => (a[1]?.savedAt || 0) - (b[1]?.savedAt || 0))
  let size = JSON.stringify(state).length
  for (const [key] of oldest) {
    if (size <= MAX_TOTAL_CHARS) break
    delete state.data[key]
    size = JSON.stringify(state).length
  }
}

export const ledgerCache = {
  /**
   * 这一册用户上次填的那一组条件。
   *
   * **按年度各存一份，外加一份「最近用过的」**：
   *   · 这一年有自己的条件，就用它（用户在 2026 与 2027 之间来回换，
   *     两边的筛选条件不该互相顶掉）；
   *   · 这一年还没有，就用最近用过的那份顶上 —— 但期间是**跨年不通用的**
   *     （2026-10 在 2027 的期间表里根本不存在），所以那份里带了年份，
   *     由页面自己决定哪些能取（见 applySavedConditions）。
   */
  readConditions(bookId, year) {
    const bucket = readState().conditions[bookId]
    if (!bucket || typeof bucket !== 'object') return null
    if (year !== undefined && year !== null && bucket[year]) return bucket[year]
    return bucket.latest || null
  },

  writeConditions(bookId, year, conditions) {
    const state = readState()
    const bucket = state.conditions[bookId] && typeof state.conditions[bookId] === 'object'
      ? state.conditions[bookId]
      : (state.conditions[bookId] = {})
    if (year !== undefined && year !== null) bucket[year] = conditions
    bucket.latest = conditions
    writeState(state)
  },

  /**
   * 科目树：摊平的一张表（每行带 parent_id）。
   *
   * **存法换过了**：老版本存的是光秃秃的数组，现在存 `{ rows, savedAt }`。
   * 老形状一律**当作没有**（返回 null）—— 宁可多发一趟请求，也不能拿一份
   * 「结构已经变了」的树去渲染。
   *
   * 为什么非得换：科目表是会变的（新建科目、改挂父级），而这一份是**快照**。
   * 快照与现表对不上时，用户看到的筛选栏就是一份旧账 —— 在明细账里填一个
   * 刚建出来的科目编码，搜不到；展开一个上级，下级是旧的（用户 2026-11-23 报）。
   * 换形状 = 老快照一次性作废；往后靠「科目表改了就作废」那条路保持新鲜
   * （见 views/subject/SubjectTree.vue 与 views/ledger/DetailLedger.vue）。
   */
  readTree(bookId, year) {
    const t = readState().trees[`${bookId}:${year}`]
    if (!t || !Array.isArray(t.rows)) return null
    return t.rows
  },

  writeTree(bookId, year, rows) {
    const state = readState()
    state.trees[`${bookId}:${year}`] = { rows, savedAt: Date.now() }
    writeState(state)
  },

  /**
   * 一次查询的结果。
   * @returns {{savedAt:number, payload:any}|null} 没有就 null
   */
  readData(key) {
    const e = readState().data[key]
    if (!e || !e.payload) return null
    // **版本对不上就当没有**：账动过了（记了凭证、改了期初、改了科目），
    // 这一份数就是改之前的 —— 拿着它上屏，用户看到的还是改之前的账，
    // 却以为凭证没记上（用户 2026-11-23：明细账该因凭证变动而自动刷新）。
    //
    // 版本是**本地计数器**（data/localVersion.js）：同一个浏览器里任何一处
    // 写操作都会把它顶上去，零请求。
    if (e.version !== localVersion()) return null
    return { savedAt: e.savedAt, payload: e.payload }
  },

  /**
   * 存一次查询的结果。
   *
   * 太大就不存：宁可这一页每次都去后端取，也不能把 localStorage 撑爆 ——
   * 撑爆了整站都写不进去（同一个源）。
   */
  writeData(bookId, key, payload) {
    let text
    try {
      text = JSON.stringify(payload)
    } catch {
      return false
    }
    if (!text || text.length > MAX_ENTRY_CHARS) return false
    const state = readState()
    // 记下这份数是**第几版**时取的 —— 读的时候要对得上（见 readData）。
    state.data[key] = { bookId, savedAt: Date.now(), version: localVersion(), payload }
    prune(state, bookId)
    return writeState(state)
  },

  /**
   * 手动刷新：这一册的**数据与科目树**作废。
   *
   * **条件留着** —— 刷的是数据，不是人填的筛选条件；把条件一起扔掉的话，
   * 刷完还得重填一遍（用户 2026-11-23 明确要保留筛选条件）。
   */
  invalidateBook(bookId) {
    const state = readState()
    for (const [key, entry] of Object.entries(state.data)) {
      if (entry?.bookId === bookId) delete state.data[key]
    }
    for (const key of Object.keys(state.trees)) {
      if (key.startsWith(`${bookId}:`)) delete state.trees[key]
    }
    writeState(state)
  },

  /**
   * 登出：整份清掉。
   *
   * **这一份是「这个人的账」**：条件、科目树、查询结果都是上一个用户留下的。
   * 下一个在同一台机器登录的人不该接着看它 —— 与令牌、账套、期间
   * 那一批一个道理（见 stores/session.js::clearLocal）。
   */
  clearAll() {
    const s = storage()
    if (!s) return
    try {
      s.removeItem(STORAGE_KEY)
    } catch { /* 清不掉就算了：读的时候存坏了当没有 */ }
  },
}

export default ledgerCache
