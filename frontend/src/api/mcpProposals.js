/**
 * MCP 受控写入的 Web 侧接口：**本人**查看、确认、驳回 AI 提案。
 *
 * 与 `api/mcp.js`（密钥管理）分开放，是因为这一路的语义不同：
 *   · 这里的每个请求都是**当前登录账号的 Web 身份**发的，令牌（`mcp_...`）
 *     在这里没有位置 —— 服务端也只认 Web 会话；
 *   · 确认 / 驳回的响应是「预览快照 + 执行回执」，**不能进应用级缓存**
 *     （详情必须 no-store，否则刷新页面看到的可能是上一份预览）。
 *
 * 提案能力开关（`PATCH /mcp-tokens/{id}/proposal-permission`）在 `api/mcp.js`
 * —— 它属于密钥管理那一半，这里不重复定义。
 *
 * **路径里的 book_id 不是权限事实**：服务端会断言它与提案行的账套一致，
 * 前端照样把它带上，是因为提案接口本来就是账套路径下的资源。
 */
import { http } from './client'

/**
 * 本人待审提案列表（按账套）。
 *
 * `cache: false`：提案状态会随确认/驳回/过期而变，这是一条「打开就要看现在」
 * 的读，`no-store` 服务端已经声明，前端也不进应用级缓存。
 */
export const listProposals = (bookId) =>
  http.get(`/books/${bookId}/mcp-proposals`, { cache: false }).then((r) => r.data)

/**
 * 单张提案详情：双栏规范快照、摘要、当前可执行性。
 *
 * @param {number} bookId
 * @param {string} proposalId
 * @param {{silent?: boolean}} [options] 后台轮询用 silent：失败了不弹全局红字，
 *        由页面自己按「不可确认」显示。
 */
export const getProposal = (bookId, proposalId, options = {}) =>
  http.get(`/books/${bookId}/mcp-proposals/${proposalId}`, {
    cache: false,
    silent: Boolean(options.silent),
  }).then((r) => r.data)

/**
 * 确认执行。**请求体里没有修改载荷** —— 只有「人看过的那份预览摘要」和
 * 本次密码复核所需的口令；服务端按冻结的提案执行。
 *
 * 密码只走这一趟 HTTPS 请求，不落任何本地存储。
 */
export const confirmProposal = (bookId, proposalId, payload) =>
  http.post(`/books/${bookId}/mcp-proposals/${proposalId}/confirm`, payload)
    .then((r) => r.data)

/** 驳回（不改业务数据）。与确认竞争同一把状态锁。 */
export const rejectProposal = (bookId, proposalId, payload) =>
  http.post(`/books/${bookId}/mcp-proposals/${proposalId}/reject`, payload)
    .then((r) => r.data)
