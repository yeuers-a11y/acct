/**
 * 「这本账在别处变了」时执行一段动作（通常是自己重取数据）。
 *
 * 只读列表页订的是「切回前台」那套事件（壳层按白名单派发）；报表页可能是
 * **正在编辑公式的设计模式**，不能进那份白名单，于是单独订这一条：
 * 数据真的变了才重取，而且页面**不重挂**（草稿由页面自己保留）。
 *
 * 来源：同浏览器其他标签页的 BroadcastChannel/storage 通知，以及跨浏览器的
 * 最小版本轮询（composables/useDataVersionWatch.js）—— 两者都派这个事件。
 */
import { onMounted, onUnmounted } from 'vue'
import { EXTERNAL_CHANGE_EVENT } from '@/utils/bookChangeBroadcast'

export function useExternalChange(fn) {
  const handler = (event) => fn(event?.detail || {})
  onMounted(() => window.addEventListener(EXTERNAL_CHANGE_EVENT, handler))
  onUnmounted(() => window.removeEventListener(EXTERNAL_CHANGE_EVENT, handler))
}

export default useExternalChange
