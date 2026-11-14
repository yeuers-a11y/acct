/**
 * 「本人的 MCP 密钥列表」形状归一。
 *
 * 两种形状都认（后端与 api/mcp.js 是并行改的，页面不能赌是哪一种）：
 *   · 老形状 ``[token, ...]``；
 *   · 新形状 ``{items: [...], proposals_enabled, ...}``。
 *
 * 提案能力位**不再按密钥开关**（用户 2026-11-14 定的），所以这里只管取列表。
 */
export function normalizeTokenList(data) {
  const items = Array.isArray(data)
    ? data
    : (Array.isArray(data?.items) ? data.items : [])
  return { items }
}
