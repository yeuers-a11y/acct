/**
 * 明细账的**屏幕取景**：只留下有发生额的行（用户 2026-11-23 批注）。
 *
 * 综合明细账拉一段跨月区间时，一个父科目下面几十个子科目，每个都排满
 * 期初 + 每月合计 + 累计；其中一大半整段一笔没动，屏幕上就是成百行零。
 *
 * 判据与打印「不打印无发生额科目」**同一口径**（backend/app/api/printing.py
 * ``_ledger_book_is_empty``）：
 *   · 一个科目整块没有借贷发生额、余额也全为零 ⇒ 整块不出现；
 *   · 有发生额、或余额不为零（那笔余额是账上的事实）⇒ 整块留下，
 *     但其中没有发生额的月份，合计/累计两行不出现。
 *   只看借贷两列判「有发生额」：方向与余额是结果，不是发生额。
 *
 * **只给屏幕用**：导出与打印走另一条通道，不经过这里。
 */
export function onlyRowsWithMovement(rows) {
  const moved = (r) => Number(r.debit || 0) !== 0 || Number(r.credit || 0) !== 0
  const out = []
  let i = 0
  while (i < rows.length) {
    // 一个科目的行是连着的（后端逐科目追加）；同 id 的连续段就是一块。
    let j = i + 1
    while (j < rows.length && rows[j].subject_id === rows[i].subject_id) j += 1
    const block = rows.slice(i, j)
    if (block.some(moved) || block.some((r) => Number(r.balance || 0) !== 0)) {
      // 累计行自己的借贷是**年初至今**的数，不是当月的 —— 判「这个月动没动」
      // 要看同一期间的本月合计行，不然动过一次之后每个月都会留一行累计。
      const movedIn = new Map()
      for (const r of block) {
        if (r.kind === 'MONTH_TOTAL') movedIn.set(r.period, moved(r))
      }
      for (const r of block) {
        if (r.kind === 'MONTH_TOTAL' && !moved(r)) continue
        if (r.kind === 'YTD_TOTAL' && movedIn.get(r.period) === false) continue
        out.push(r)
      }
    }
    i = j
  }
  return out
}
