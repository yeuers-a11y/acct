/**
 * 「别的浏览器 / 别的用户改了这本账」的最小版本轮询。
 *
 * 同浏览器的其他标签页走 BroadcastChannel/storage（见 utils/bookChangeBroadcast.js），
 * **跨设备没有那条路** —— 这里用一个小版本号补上：只问「这本账的数据版本变没变」，
 * 不变就什么也不做；变了才作废缓存并让当前只读页原地重取。
 *
 * **不承诺实时**：轮询有间隔，最长这么久之后页面才会自己更新。版本不明时
 * （接口还没上）轮询直接停掉，不刷错误、也不假装已核验。
 *
 * 端点契约（后端需补的最小端点）：
 *   `GET /api/books/{book_id}/data-version` → `{ "book_id": 12, "data_version": 123 }`
 * 版本源沿用 `book.data_version` / `period_data_version`（凭证写会顶后者）。
 * 返回 404/501 视为「还没有这个端点」：本页停用轮询。
 */
import { onMounted, onUnmounted } from 'vue'
import { http } from '@/api/client'
import queryCache from '@/data/queryCache'
import { EXTERNAL_CHANGE_EVENT } from '@/utils/bookChangeBroadcast'
import { FOREGROUND_REFRESH_EVENT } from './useForegroundRefresh'

export const DATA_VERSION_INTERVAL_MS = 30000

export const dataVersionPath = (bookId) => `/books/${bookId}/data-version`

export function useDataVersionWatch(getBookId, options = {}) {
  const intervalMs = options.intervalMs ?? DATA_VERSION_INTERVAL_MS
  const enabled = options.enabled || (() => true)
  let timer = null
  let lastVersion = null
  /** 端点不存在/不可用 —— 停掉轮询，别每 30 秒撞一次 404。 */
  let unavailable = false

  async function check() {
    const bookId = Number(getBookId()) || 0
    if (!bookId || unavailable || !enabled()) return
    if (typeof document !== 'undefined' && document.hidden) return
    let version
    try {
      const response = await http.get(dataVersionPath(bookId), { cache: false, silent: true })
      const data = response?.data || {}
      version = data.data_version ?? data.version
    } catch (error) {
      const status = error?.response?.status
      if (status === 404 || status === 501) unavailable = true
      return
    }
    if (version === null || version === undefined) {
      unavailable = true
      return
    }
    const current = String(version)
    if (lastVersion !== null && current !== lastVersion) {
      queryCache.invalidate({ scope: 'book', bookId })
      if (typeof window !== 'undefined') {
        window.dispatchEvent(new CustomEvent(FOREGROUND_REFRESH_EVENT))
        window.dispatchEvent(new CustomEvent(EXTERNAL_CHANGE_EVENT, { detail: { bookId } }))
      }
    }
    lastVersion = current
  }

  onMounted(() => {
    void check()
    timer = setInterval(check, intervalMs)
    timer?.unref?.()
  })
  onUnmounted(() => {
    if (timer) clearInterval(timer)
    timer = null
  })

  return { check }
}

export default useDataVersionWatch
