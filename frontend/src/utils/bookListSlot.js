/**
 * 连点计数的**纯判定**。
 *
 * 边界多，挂进组件就只能靠手点验证 —— 写成纯函数后单测能挨个跑一遍。
 */

/** 从阈值里取一个数，取不到就是 0。 */
const num = (v) => {
  const n = Number(v)
  return Number.isFinite(n) ? n : 0
}

/** 阈值里的一个量。驼峰与下划线两种写法都认。 */
const limitOf = (limits, camel, snake) => {
  if (!limits) return 0
  return num(limits[camel] ?? limits[snake])
}

/** 清空连点记录。 */
export function resetTaps() {
  return []
}

/**
 * 顶栏账套下拉的选项：公开列表 + 当前正在看的收起账套。
 *
 * 收起账套不在公开 books 里，只渲染 books 会让 el-select 把当前值显示成裸 id。
 * 只补当前这一本，不把整批收起账套塞进公开上下文。
 */
export function bookSelectOptions(books, currentBook) {
  const rows = Array.isArray(books) ? books : []
  if (!currentBook || rows.some((b) => b.id === currentBook.id)) return rows
  return [currentBook, ...rows]
}

/**
 * 记一次连点。
 *
 * @param {number[]} taps 已记录的时刻
 * @param {number} now 这一次的时刻
 * @param {object|null} limits { tapCount, tapWindowMs, tapMinGapMs }
 * @returns {{taps: number[], fired: boolean}} 新的记录与是否成立
 */
export function pushTap(taps, now, limits) {
  const count = limitOf(limits, 'tapCount', 'tap_count')
  const span = limitOf(limits, 'tapWindowMs', 'tap_window_ms')
  const minGap = limitOf(limits, 'tapMinGapMs', 'tap_min_gap_ms')
  // 阈值没到手，这一次什么也不做。
  if (!count || !span) return { taps: [], fired: false }

  const list = (Array.isArray(taps) ? taps : []).filter((t) => Number.isFinite(t))
  // 窗口外的记录不再算数。
  const floor = now - span
  const kept = list.filter((t) => t >= floor)
  const last = kept.length ? kept[kept.length - 1] : null
  // 两次挨得太近：这一次不算，也不记。
  if (last != null && now - last < minGap) return { taps: kept, fired: false }
  const next = kept.concat([now])
  if (next.length >= count) return { taps: [], fired: true }
  return { taps: next, fired: false }
}
