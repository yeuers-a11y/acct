<script setup>
/**
 * 月度利润：正负分色的发散柱，零基线。
 *
 * 用柱不用线：利润有正有负，**「哪些月在亏」要看面积**，柱能把亏损
 * 画在零线下面，折线只会穿过零线、看不出亏了多少。
 *
 * 正红负绿 —— 跟国内惯例一致（红涨绿跌）：正柱是赚，负柱是亏。
 * 这一对作为发散两极过了色觉校验（deutan ΔE 17.2）。
 */
import { computed, ref } from 'vue'
import { niceScale, axisAmount, columnPath, toNumber, nearestIndex } from '@/utils/chartScale'
import { usePlotWidth } from '@/composables/usePlotWidth'
import { INCOME, EXPENSE } from './colors'
import { cnPeriod, reportNumber } from '@/utils/format'

const props = defineProps({
  months: { type: Array, required: true },
})

// **画布就是量出来的那几百个 CSS 像素**（1 用户单位 = 1 像素，见 usePlotWidth）：
// 写死 360 再拉伸的话，1× 屏上刻度字只有 9px、网格线不到 1px，整张图发糊。
// 高度仍按 360:262 的比例走，铺满卡片的样子与改动前一致。
const wrapRef = ref(null)
const W = usePlotWidth(wrapRef, 360)
const H = computed(() => Math.round((W.value * 262) / 360))
const PAD = { top: 18, right: 12, bottom: 34, left: 52 }
const plotW = computed(() => W.value - PAD.left - PAD.right)
const plotH = computed(() => H.value - PAD.top - PAD.bottom)

const scale = computed(() => {
  const values = props.months.filter((m) => m.has_vouchers).map((m) => toNumber(m.net))
  return niceScale(Math.min(0, ...values), Math.max(0, ...values), 4)
})

const yAt = (v) => {
  const { min, max } = scale.value
  const span = max - min || 1
  return PAD.top + plotH.value * (1 - (v - min) / span)
}

const zeroY = computed(() => yAt(0))

const bars = computed(() => {
  const n = props.months.length
  const band = plotW.value / Math.max(1, n)
  // 柱宽封顶 24px，余下的留白 —— 柱子撑满格子会连成一片看不清间隙。
  const w = Math.min(24, Math.max(6, band - 10))
  return props.months.map((m, i) => {
    const cx = PAD.left + band * (i + 0.5)
    const v = toNumber(m.net)
    const y = yAt(v)
    const h = zeroY.value - y
    return {
      ...m,
      cx,
      w,
      net: v,
      // **显示用后端给的那份字符串**：两位小数，是口径的一部分。
      // 拿数字去显示会掉尾零（13248.40 → 13248.4），与数据表对不上。
      netText: m.net,
      // 高度为 0 时不画（柱高 0 的 path 会留一个 4px 圆角的小块）
      d: m.has_vouchers && Math.abs(h) >= 0.5 ? columnPath(cx - w / 2, zeroY.value, w, y - zeroY.value) : '',
      fill: v >= 0 ? INCOME : EXPENSE,
      yTop: Math.min(y, zeroY.value),
      yBottom: Math.max(y, zeroY.value),
    }
  })
})

const gridLines = computed(() => scale.value.ticks.map((t) => ({
  value: t, y: yAt(t), label: axisAmount(t),
})))

const svgRef = ref(null)
const hover = ref(null)

function onMove(e) {
  const el = svgRef.value
  if (!el) return
  const rect = el.getBoundingClientRect()
  const x = ((e.clientX - rect.left) / rect.width) * W.value
  const withVouchers = bars.value.filter((b) => b.has_vouchers)
  const idx = nearestIndex(withVouchers.map((b) => ({ x: b.cx })), x)
  if (idx === null) { hover.value = null; return }
  const b = withVouchers[idx]
  hover.value = { ...b, left: (b.cx / W.value) * rect.width }
}

function onLeave() { hover.value = null }

const tipStyle = computed(() => {
  if (!hover.value) return {}
  const wrap = svgRef.value?.parentElement?.getBoundingClientRect()
  if (!wrap) return {}
  const x = hover.value.left
  // 贴边时靠边对齐：一半浮到容器外，绝对定位的可用宽度就不够，
  // 「利润」会被压成竖排（见 TrendChart 里同一段说明）。
  const TIP_W = 110
  let transform = 'translateX(-50%)'
  if (x + TIP_W / 2 > wrap.width) transform = 'translateX(-100%)'
  else if (x - TIP_W / 2 < 0) transform = 'translateX(0)'
  return { left: `${x}px`, top: '6px', transform }
})

// 金额文字走**权威那份**（utils/format.js 的 reportNumber）：带千分位、
// 全程按字符串处理，一个浮点都不经过。后端给的就是两位小数字符串。
const money = (v) => reportNumber(v)
</script>

<template>
  <div class="nets">
    <div ref="wrapRef" class="plot-wrap">
      <svg
        ref="svgRef" :viewBox="`0 0 ${W} ${H}`" class="plot"
        role="img" aria-label="月度净利润"
        @pointermove="onMove" @pointerleave="onLeave"
      >
        <g class="grid">
          <line
            v-for="g in gridLines" :key="`g${g.value}`"
            :x1="PAD.left" :x2="W - PAD.right" :y1="g.y" :y2="g.y"
          />
        </g>
        <line class="baseline" :x1="PAD.left" :x2="W - PAD.right" :y1="zeroY" :y2="zeroY" />

        <text
          v-for="g in gridLines" :key="`t${g.value}`"
          class="tick tick-y" :x="PAD.left - 8" :y="g.y + 4" text-anchor="end"
        >{{ g.label }}</text>

        <!-- 柱：数据端圆角、基线端方角；2px 表面色描边形成柱间间隙 -->
        <path
          v-for="(b, i) in bars" :key="`b${i}`" v-show="b.d" :d="b.d" :fill="b.fill"
          class="bar" :class="{ on: hover && hover.period === b.period }"
        />

        <text
          v-for="(b, i) in bars" :key="`x${i}`"
          class="tick tick-x" :x="b.cx" :y="H - PAD.bottom + 18" text-anchor="middle"
        >{{ b.month }}月</text>
      </svg>

      <div v-if="hover" class="tip" :style="tipStyle">
        <div class="tip-head">{{ cnPeriod(hover.period) }}</div>
        <!-- 只给数：这张图整张就是「月度利润」，浮层里再写一遍「利润」是废话 -->
        <div class="tip-row">
          <strong :class="hover.net > 0 ? 'gain' : hover.net < 0 ? 'loss' : ''">{{ money(hover.netText) }}</strong>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.nets { --muted: var(--cwq-text-secondary); --grid: var(--cwq-border-subtle); --axis: var(--cwq-border); }
.plot-wrap { position: relative; }
.plot { width: 100%; height: auto; display: block; overflow: visible; }
.grid line { stroke: var(--grid); stroke-width: 1; }
.baseline { stroke: var(--axis); stroke-width: 1; }
.tick { fill: var(--muted); font-size: var(--cwq-font-xs); font-variant-numeric: tabular-nums; }
.bar {
  stroke: var(--cwq-surface);
  stroke-width: 2;
  opacity: 0;
  animation: rise 600ms cubic-bezier(.22,.61,.36,1) forwards;
}
.bar.on { opacity: .82; }
@keyframes rise { from { opacity: 0; transform: translateY(3px); } to { opacity: 1; transform: none; } }
@media (prefers-reduced-motion: reduce) { .bar { animation: none; opacity: 1; } }
.tip {
  position: absolute; transform: translateX(-50%);
  padding: 7px 10px;
  white-space: nowrap;   /* 不许折行 */
  background: var(--cwq-surface); border: 1px solid var(--cwq-border-subtle); border-radius: 8px;
  box-shadow: 0 8px 24px rgba(27, 44, 72, .1);
  pointer-events: none; font-size: var(--cwq-font-sm);
}
.tip-head { font-size: var(--cwq-font-xs); color: var(--muted); margin-bottom: 2px; }
.tip-row { display: flex; align-items: center; gap: 8px; }
/* 数字靠左：这张浮层只有一行，没必要撑出一列对齐 */
.tip-row strong {
  color: var(--ink); font-weight: 600; font-variant-numeric: tabular-nums;
  text-align: left;
}
/* 利润：红是赚、绿是亏。数字带真实符号（亏损是负数）。 */
.tip-row strong.gain { color: v-bind(INCOME); }
.tip-row strong.loss { color: v-bind(EXPENSE); }
</style>
