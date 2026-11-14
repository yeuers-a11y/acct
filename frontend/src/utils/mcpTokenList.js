/**
 * 「本人的 MCP 密钥列表」形状归一。
 *
 * 列表接口在服务端加上「可提出修改」能力位之后，回执要同时带两样东西：
 * 每枚令牌的 ``can_propose_changes``，以及一个顶层的 ``proposals_enabled``
 * （服务端总开关 ``mcp_write_proposals_enabled``；它关着的时候开关一律灰掉）。
 *
 * **两种形状都认**（后端与 api/mcp.js 是并行改的，页面不能赌是哪一种）：
 *   · 老形状 ``[token, ...]``          —— 没有能力位，页面按「服务端未开启」处理；
 *   · 新形状 ``{items:[...], proposals_enabled}``。
 *
 * **拿不准时 fail-closed**：只有真的看到能力位（或明确的顶层布尔）才点亮开关，
 * 否则点一下就是一个不存在的接口。
 */

/**
 * @param {unknown} data listMyTokens() 的回执
 * @returns {{items: object[], proposalsEnabled: boolean}}
 */
export function normalizeTokenList(data) {
  const items = Array.isArray(data)
    ? data
    : (Array.isArray(data?.items) ? data.items : [])
  const explicit = !Array.isArray(data) && typeof data?.proposals_enabled === 'boolean'
    ? data.proposals_enabled
    // 老形状的数组回执里，服务端把总开关放在每枚令牌上（同一个值）。
    : (items.find((token) => token && typeof token.proposals_enabled === 'boolean')
      ?.proposals_enabled ?? null)
  const hasCapabilityField = items.some(
    (token) => token && typeof token.can_propose_changes === 'boolean'
  )
  return {
    items,
    proposalsEnabled: explicit === null ? hasCapabilityField : explicit,
  }
}

/** 这枚令牌现在能不能切换提案能力（吊销 / 宽限期 / 已停用一律不能）。 */
export function canToggleProposalPermission(token) {
  if (!token) return false
  if (token.in_grace) return false
  if (token.enabled === false) return false
  const status = String(token.status || '').toUpperCase()
  return !status || status === 'ACTIVE'
}
