/**
 * 「用户点了顶栏那个刷新按钮」的自定义事件名。
 *
 * **为什么需要它**：顶栏那个按钮（挨着「收起菜单」那个）是**刷新当前页**，
 * 壳层（MainLayout）做的是「让这一页重挂」—— 而重挂之后这一页会按自己的
 * 规矩取数。有一类页面**进页面不该发请求**（明细账：数据在本地副本里，
 * 用户 2026-11-23 要求「只有变更筛选条件、或手动点刷新按钮时，才向后端请求」）。
 * 那一页进页面时读的是本地副本，所以「用户点了刷新」这件事必须**传到它耳朵里**，
 * 它才肯把本地副本扔掉、重新取数。
 *
 * **壳层只发信号，不认得哪一页有本地副本** —— 各页的副本格式不一样，
 * 壳层不该知道；作废哪一份由页面自己决定。
 *
 * 与 ``utils/grantsEvent.js`` 同一个写法：窗口级事件，不改 store 的职责。
 */
export const MANUAL_REFRESH_EVENT = 'cwq:manual-refresh'

export function notifyManualRefresh() {
  window.dispatchEvent(new CustomEvent(MANUAL_REFRESH_EVENT))
}
