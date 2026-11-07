/**
 * 角色判据的**唯一**实现（前端）。
 *
 * 后端 `app/core/deps.py::normalize_role` 早就把 `role` 归一成
 * `strip().upper()` 再比；前端原来在 `stores/session.js`、
 * `utils/printTemplate.js`、`plugins/runtime.js` 各写了一份字面量比较，
 * 其中两份不归一。库里存在 `'owner'` / `'OWNER '` 这类历史行时，
 * 同一个合法 OWNER 在界面上被挡、直接调接口却被放行 —— 见审查 F51。
 *
 * 只保留这一份比较口径：其余地方一律 `normalizeRole` / `isWritableRole`。
 * 归一规则必须与后端逐字一致，否则前后端又会在脏数据上分叉。
 */

/** 能写的角色。与后端 `app/api/system.py::ROLES` 的白名单口径一致。 */
export const WRITABLE_ROLES = ['OWNER', 'ACCOUNTANT']

/** 角色归一化：`String(v || '').trim().toUpperCase()`，与后端一致。 */
export function normalizeRole(role) {
  return String(role || '').trim().toUpperCase()
}

/** 这个角色能不能写（白名单，认不得的一律当不能写 —— fail-closed）。 */
export function isWritableRole(role) {
  return WRITABLE_ROLES.includes(normalizeRole(role))
}
