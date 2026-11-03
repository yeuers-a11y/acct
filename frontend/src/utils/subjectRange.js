/**
 * 明细账「子科目范围」的两端：怎么分组、怎么对齐。
 *
 * 用户 2026-11-03 批注：「明细账子科目只支持到2级科目，那我想查更详细的
 * 范围怎么办？要更细一些，每一级子科目都要可选，但是起始和截止要处于同一级。」
 *
 * 以前这一栏只列所选科目的**直接下级** —— 要看三级科目只能先把「科目」
 * 切到那个二级科目去，父科目一换，整本账的上下文跟着变了。现在每一级
 * 都在下拉里，而**两端必须落在同一支**（同一个上级科目 ⇒ 同一级）。
 *
 * 科目表是**摊平**的（每行带 parent_id，顺序是先序遍历），树在这里现搭 ——
 * 接口返回的树里没有 parent_id，凑不出「同一个上级科目」这个判断。
 */

/**
 * 范围下拉的分组：按**上级科目**分组，组内就是同一级。
 *
 * 组的顺序 = 科目表顺序（摊平表是先序遍历，直接从 parent_id 攒出来就是
 * 编码顺序）；组名是那个上级科目的名字 —— 有了它，同名的下级科目
 * （两个银行账户都叫「基本户」）也分得清。
 *
 * @param {Array} subjects 摊平的科目表（每行带 parent_id）
 * @param {number} rootId 所选科目的 id
 * @returns {Array<{id:number,name:string,items:Array}>} 分组
 */
export function buildRangeGroups(subjects, rootId) {
  const kids = new Map()
  for (const s of subjects || []) {
    if (s.parent_id == null) continue
    if (!kids.has(s.parent_id)) kids.set(s.parent_id, [])
    kids.get(s.parent_id).push(s)
  }
  const groups = []
  const walk = (node) => {
    const children = kids.get(node.id) || []
    if (!children.length) return
    groups.push({ id: node.id, name: node.name, items: children })
    children.forEach(walk)
  }
  const root = (subjects || []).find((s) => s.id === rootId)
  if (root) walk(root)
  return groups
}

/**
 * 两端对齐：**同一支**，且不倒置。
 *
 * 用户动了哪一头，另一头就跟过去 —— 跨支的区间后端直接 400（用户
 * 2026-11-03：起始和截止要处于同一级），屏幕上让它先动起来比弹一条
 * 红提示有用。
 *
 * @param {Array} subjects 摊平的科目表
 * @param {Array} groups buildRangeGroups 的结果
 * @param {number} fromId 起始科目 id
 * @param {number} toId 结束科目 id
 * @param {'from'|'to'} changed 用户刚动的是哪一头
 * @returns {{fromId:number,toId:number}} 对齐后的两端
 */
export function alignRangeEnds(subjects, groups, fromId, toId, changed) {
  const byId = new Map((subjects || []).map((s) => [s.id, s]))
  const from = byId.get(fromId)
  const to = byId.get(toId)
  if (!from || !to) return { fromId, toId }
  // 跨支：把另一头拉到刚动的那一支上
  if (from.parent_id !== to.parent_id) {
    return changed === 'from' ? { fromId, toId: from.id } : { fromId: to.id, toId }
  }
  const items = (groups || []).find((g) => g.id === from.parent_id)?.items || []
  const start = items.findIndex((s) => s.id === from.id)
  const end = items.findIndex((s) => s.id === to.id)
  // 倒置：把另一头带过去（与「起止倒置时另一头跟上来」是同一个做法）
  if (start > end) {
    return changed === 'from' ? { fromId, toId: from.id } : { fromId: to.id, toId }
  }
  return { fromId, toId }
}
