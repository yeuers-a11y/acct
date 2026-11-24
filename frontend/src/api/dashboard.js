import { getLatest } from './client'

/**
 * 工作台：账套经营数据的一屏汇总（只读）。
 *
 * 走 getLatest：工作台有「切年度 / 切科目层级」这类连点，同 key 的上一趟
 * 直接 abort，省掉白跑的往返。另一半靠 composables/useLatestLoad.js 的
 * 代次守卫 —— 两道防线配对使用，缺一不可（见 api/ledger.js 的说明）。
 *
 * 路径里必须带 `/books/{id}`：api/client.js 靠路径里的账套号给查询缓存
 * 打 `book:{id}` 作用域，切账套自动换键。
 */
export const overview = (bookId, params) =>
  getLatest('dashboard/overview', `/books/${bookId}/dashboard`, params)
