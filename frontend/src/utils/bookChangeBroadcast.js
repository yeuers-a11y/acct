/**
 * 「这本账的数据变了」跨标签页通知。
 *
 * 审核页确认成功后，本浏览器里的其他标签页应当尽快取到新数，但不能把账目
 * 全文搬来搬去 —— 只传 **账套 + 变更原因 + 时间**，各页自己按既有机制重取。
 *
 * 两条通道，任一条到就算到：
 *   · ``BroadcastChannel``：现代浏览器都有；同源其他标签页立刻收到；
 *   · ``storage`` 事件：BroadcastChannel 不可用时的兜底（写一个 localStorage
 *     键，其他标签页的 storage 事件会响）。两条通道都开时同一条通知会到两次，
 *     按 ``at`` 去重。
 *
 * **这不能覆盖「别的浏览器/别的用户」**：那条路靠服务端版本轮询
 * （见 composables/useDataVersionWatch.js），这里不假装有推送。
 */

export const BOOK_CHANGE_CHANNEL = 'cwq:book-change'
export const BOOK_CHANGE_STORAGE_KEY = 'cwq:book-change:last'
/**
 * 外部变更事件：只读页 / 报表页据此**原地重取**，不重挂页面、不丢稿。
 *
 * 壳层曾把它显示成一条顶部提示条（用户 2026-11-17 要求去掉），事件本身保留 ——
 * 报表页（ReportList / ReportView）订着它自取数据。
 */
export const EXTERNAL_CHANGE_EVENT = 'cwq:external-change'

/**
 * 「科目表变了」专用事件。
 *
 * **为什么不用 ``EXTERNAL_CHANGE_EVENT``**：那一条是「账上的数变了」，
 * 凭证一写就响。明细账那一页订它，就等于每记一张凭证都去重拉一次 ——
 * 违背用户 2026-11-23 定的规矩（这页不自动刷新）。
 *
 * 科目表是另一回事：它变了，这一页手里的**科目树**就是旧账 ——
 * 筛选栏里搜不到刚建出来的科目，展开一个上级，下级也是旧的。
 * 所以单独一条路，只在科目表真的动了的时候响。
 */
export const SUBJECT_CHANGED_EVENT = 'cwq:subject-changed'

let outChannel = null
function broadcastChannel() {
  if (outChannel) return outChannel
  if (typeof BroadcastChannel !== 'function') return null
  try {
    outChannel = new BroadcastChannel(BOOK_CHANGE_CHANNEL)
    // Node（测试）里不 unref 的话，这条常开通道会把进程钉住；浏览器没有这个方法。
    outChannel.unref?.()
  } catch {
    outChannel = null
  }
  return outChannel
}

/**
 * 通知其他标签页：这本账的数据变了。
 *
 * @param {number} bookId
 * @param {string} [reason] 变更来源（``mcp-proposal`` 等），只给人看
 */
export function notifyBookChanged(bookId, reason = '') {
  const id = Number(bookId) || 0
  if (!id) return
  const payload = { bookId: id, reason: String(reason || ''), at: Date.now() }
  const channel = broadcastChannel()
  if (channel) {
    try { channel.postMessage(payload) } catch { /* 通道坏了还有 storage */ }
  }
  try {
    // 值每次都变（at 变了），否则写入同一个字符串时 storage 事件不会触发。
    localStorage.setItem(BOOK_CHANGE_STORAGE_KEY, JSON.stringify(payload))
  } catch { /* 隐私模式/配额满：别的标签页下一轮版本轮询仍会补上 */ }
}

/**
 * 订阅「这本账的数据变了」。
 *
 * @param {(payload:{bookId:number,reason:string,at:number}) => void} handler
 * @returns {() => void} 退订
 */
export function onBookChanged(handler) {
  let lastAt = 0
  const deliver = (payload) => {
    if (!payload || !Number(payload.bookId)) return
    const at = Number(payload.at) || 0
    // 两条通道会各送一次同一条消息，按 at 去重。
    if (at && at === lastAt) return
    lastAt = at || Date.now()
    try { handler(payload) } catch { /* 一个订阅者坏了不影响别的 */ }
  }

  let channel = null
  if (typeof BroadcastChannel === 'function') {
    try {
      channel = new BroadcastChannel(BOOK_CHANGE_CHANNEL)
      channel.onmessage = (event) => deliver(event?.data)
    } catch {
      channel = null
    }
  }

  const onStorage = (event) => {
    if (event?.key !== BOOK_CHANGE_STORAGE_KEY || !event.newValue) return
    try { deliver(JSON.parse(event.newValue)) } catch { /* 不是我们的格式就忽略 */ }
  }
  const listenable = typeof window !== 'undefined' && typeof window.addEventListener === 'function'
  if (listenable) window.addEventListener('storage', onStorage)

  return () => {
    try { channel?.close() } catch { /* 已关 */ }
    if (listenable) window.removeEventListener('storage', onStorage)
  }
}
