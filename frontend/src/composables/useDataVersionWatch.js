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
import ledgerCache from '@/data/ledgerCache'
import { EXTERNAL_CHANGE_EVENT, SUBJECT_CHANGED_EVENT } from '@/utils/bookChangeBroadcast'
import { FOREGROUND_REFRESH_EVENT } from './useForegroundRefresh'

export const DATA_VERSION_INTERVAL_MS = 30000

export const dataVersionPath = (bookId) => `/books/${bookId}/data-version`

export function useDataVersionWatch(getBookId, options = {}) {
  const intervalMs = options.intervalMs ?? DATA_VERSION_INTERVAL_MS
  const enabled = options.enabled || (() => true)
  let timer = null
  let requestSeq = 0
  const lastVersionByBook = new Map()
  /** 科目表自己那一份版本号（只有科目/期间的写会顶它）。 */
  const lastSubjectVersionByBook = new Map()
  /** 端点不存在/不可用 —— 停掉轮询，别每 30 秒撞一次 404。 */
  let unavailable = false

  async function check() {
    const bookId = Number(getBookId()) || 0
    if (!bookId || unavailable || !enabled()) return
    if (typeof document !== 'undefined' && document.hidden) return
    const requestId = ++requestSeq
    let version
    let subjectVersion = null
    try {
      const response = await http.get(dataVersionPath(bookId), { cache: false, silent: true })
      if (requestId !== requestSeq || (Number(getBookId()) || 0) !== bookId) return
      const data = response?.data || {}
      version = data.data_version ?? data.version
      subjectVersion = data.subject_version ?? null
    } catch (error) {
      if (requestId !== requestSeq || (Number(getBookId()) || 0) !== bookId) return
      const status = error?.response?.status
      if (status === 404 || status === 501) unavailable = true
      return
    }
    if (version === null || version === undefined) {
      unavailable = true
      return
    }
    const current = String(version)
    const lastVersion = lastVersionByBook.get(bookId)
    if (lastVersion !== undefined && current !== lastVersion) {
      queryCache.invalidate({ scope: 'book', bookId })
      if (typeof window !== 'undefined') {
        window.dispatchEvent(new CustomEvent(FOREGROUND_REFRESH_EVENT))
        window.dispatchEvent(new CustomEvent(EXTERNAL_CHANGE_EVENT, { detail: { bookId } }))
      }
    }
    // **科目表变了**：明细账那一页手里的科目树是旧的 ——
    // 筛选栏里搜不到刚建出来的科目，展开一个上级，下级也是旧的
    // （用户 2026-11-23 报的那条）。换一份新的，并作废本地那份副本。
    const currentSubject = subjectVersion === null ? null : String(subjectVersion)
    const lastSubjectVersion = lastSubjectVersionByBook.get(bookId)
    if (currentSubject !== null && lastSubjectVersion !== undefined
        && currentSubject !== lastSubjectVersion) {
      ledgerCache.invalidateBook(bookId)
      if (typeof window !== 'undefined') {
        window.dispatchEvent(new CustomEvent(SUBJECT_CHANGED_EVENT, { detail: { bookId } }))
      }
    }
    lastVersionByBook.set(bookId, current)
    if (currentSubject !== null) lastSubjectVersionByBook.set(bookId, currentSubject)
  }

  onMounted(() => {
    void check()
    timer = setInterval(check, intervalMs)
    timer?.unref?.()
  })
  onUnmounted(() => {
    requestSeq += 1
    if (timer) clearInterval(timer)
    timer = null
  })

  return { check }
}

export default useDataVersionWatch
