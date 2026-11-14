/**
 * 提案状态在页面上的说法。
 *
 * **列表页与审核页共用这一份**：两个页面各写一份文案，迟早会出现「列表说
 * 待确认、审核页说等你确认」这种同页不同词，用户会以为是两回事。
 *
 * **为什么不用后端的状态名**（PENDING/APPLIED/...）：那是给程序看的分支名，
 * 不是给人看的话。页面上只说「等你确认」「已保存」。
 */
export const PROPOSAL_STATUS = {
  PENDING: '等你确认',
  APPLIED: '已保存',
  REJECTED: '已驳回',
  STALE: '已失效',
  EXPIRED: '已过期',
  REVOKED: '已撤销',
}

/**
 * 状态 → 给人看的一句话。认不出来的状态一律显示「—」，不猜。
 *
 * ``direct`` 是「这一份是 AI 直接执行的」（服务端判定免身份验证，没等人
 * 确认就落库了）。它与「本人确认后保存」是两回事，页面上要分得开 ——
 * 说成同一句「已保存」，用户会以为自己也确认过。
 */
export function proposalStatusText(status, direct = false) {
  const s = String(status || '').toUpperCase()
  if (s === 'APPLIED' && direct) return 'AI 已直接执行'
  return PROPOSAL_STATUS[s] || '—'
}

/** Element Plus 的 el-tag 类型。 */
export function proposalStatusTag(status) {
  const s = String(status || '').toUpperCase()
  if (s === 'PENDING') return 'warning'
  if (s === 'APPLIED') return 'success'
  return 'info'
}
