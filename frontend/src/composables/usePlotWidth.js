/**
 * 图表画布的宽度：量容器，让 **1 个用户单位 = 1 个 CSS 像素**。
 *
 * 为什么要量：写死一个 viewBox（如 360）再加 `width: 100%`，SVG 就会被整体
 * 缩放到容器宽度。缩放在 2× 屏上只是略微发虚；在 1× 屏（1080p 笔记本就是
 * 这种）上，11px 的刻度字被画成 9px、1px 的网格线被画成 0.82px，整张图
 * 糊成一片 —— 用户 2026-11-24 在另一台电脑上看到的就是这个。
 *
 * 页面在数据没到齐时是 `visibility: hidden`（styles/main.css 的
 * `.route-page.is-pending`）—— 那**不是** `display: none`，布局尺寸照样在，
 * 所以照样能量。
 *
 * 量到 0（还没挂上、或者容器被折没了）时**保留上一次的数**，不要写 0：
 * 宽 0 会让每个坐标都变成 NaN。
 */
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { plotWidth } from '@/utils/chartScale'

export function usePlotWidth(elRef, fallback = 360) {
  const width = ref(fallback)
  let ro = null

  const measure = () => {
    const el = elRef.value
    if (!el || !el.clientWidth) return
    width.value = plotWidth(el.clientWidth)
  }

  onMounted(() => {
    measure()
    if (typeof ResizeObserver === 'undefined' || !elRef.value) return
    // 窗口缩放、侧栏折叠、卡片换列都会改宽度；不订这个就会一直按旧宽度画。
    ro = new ResizeObserver(measure)
    ro.observe(elRef.value)
  })
  onBeforeUnmount(() => {
    if (ro) ro.disconnect()
    ro = null
  })

  return width
}
