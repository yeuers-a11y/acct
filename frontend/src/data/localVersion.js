/**
 * 「本地这一本账变到第几版了」—— 一个**本地计数器**。
 *
 * **为什么需要它**：明细账那一页把查询结果存在本地（用户 2026-11-23 定的规矩：
 * 进页面不刷新）。可账是在变的 —— 记一张凭证、改一张期初、改一条科目，
 * 缓存里那份数就成了旧的。用户看到的还是改之前的数，却以为账没记上。
 *
 * **它怎么起作用**：每一次写操作成功后，这里 +1；缓存里那份数记着它是第几版
 * 写的。读的时候一对 —— 版本对不上，这份缓存就是旧的，不作数（重取）。
 *
 * **为什么不问服务器**：问一次就多一个请求，而明细账那一页的要求正是
 * 「进页面不刷新」。本地计数器**零请求**（localStorage 里一个小整数）。
 *
 * **它管不到的那部分**：别的设备、别的浏览器改的账 —— 那边靠服务端的版本
 * 轮询（composables/useDataVersionWatch.js）通知本页重取。
 * 本机这边（同一个浏览器的任何一个标签页）改的，本计数器立刻就知道。
 */

const KEY = 'cwq_data_version_v1'

function storage() {
  try {
    return typeof localStorage !== 'undefined' ? localStorage : null
  } catch {
    return null
  }
}

/** 现在是第几版。取不到就当 0（没有缓存对得上，等于都要重取）。 */
export function localVersion() {
  const s = storage()
  if (!s) return 0
  const n = Number(s.getItem(KEY))
  return Number.isFinite(n) ? n : 0
}

/**
 * 账变了：版本 +1。
 *
 * 幂等不重要，**够用**才重要：同一个浏览器里多个标签页各写各的，
 * 谁先谁后都无所谓 —— 只要「动过账」这件事被记下来就行。
 */
export function bumpLocalVersion() {
  const s = storage()
  if (!s) return
  try {
    s.setItem(KEY, String(localVersion() + 1))
  } catch {
    // 隐私模式/配额满：存不进去就算了 —— 那时缓存本来就写不进去，
    // 每次都会重取，不会拿着旧数骗人。
  }
}

export default { localVersion, bumpLocalVersion }
