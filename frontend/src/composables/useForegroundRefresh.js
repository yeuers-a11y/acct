import { onMounted, onUnmounted } from 'vue'

/**
 * 「切回前台，重取一次数据」的事件名。
 *
 * 壳层（MainLayout）在窗口重新拿到焦点 / 标签页重新可见时派发它，
 * 当前这一页自己订阅并重取 —— **不是重挂整页**。
 */
export const FOREGROUND_REFRESH_EVENT = 'cwq:foreground-refresh'

/**
 * 切回前台时重取一次数据。
 *
 * **为什么是「原地重取」而不是「整页重挂」**：重挂是把组件连同 DOM 一起销毁重建
 * —— 表格先空后满、滚动位置与勾选全丢，而用户刚点下去的那一下会被这一重挂吞掉
 * （点一下，整页刷新，动作没发生）。原地重取只换数据：页面还在原地，
 * 点击照常生效，滚动位置也在。
 *
 * **谁派发**：壳层按路由白名单挑过 —— 只有只读列表页会收到这个事件；
 * 编辑页（凭证、期初余额、报表设置）不订，它们的输入不能被刷新冲掉。
 *
 * @param {() => void} fn 重取数据的动作（页面自己的 load）
 */
export function useForegroundRefresh(fn) {
  const handler = () => fn()
  onMounted(() => window.addEventListener(FOREGROUND_REFRESH_EVENT, handler))
  onUnmounted(() => window.removeEventListener(FOREGROUND_REFRESH_EVENT, handler))
}

export default useForegroundRefresh
