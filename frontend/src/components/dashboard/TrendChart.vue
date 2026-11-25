<script setup>
/**
 * 月度收支趋势：收入、费用与**利润**三条折线，**同一条 y 轴**。
 *
 * 为什么不用双轴：收入与费用是同一量纲（元），双轴会把两条线的相对
 * 高低变成两个刻度的巧合，看着像有相关性。同轴才能直接比长短。
 *
 * 为什么折线用直线段：平滑贝塞尔会在两点之间过冲，造出数据里没有的值
 * （从 10 万掉到 8 万分那一段，曲线可能先冲到 12 万）。账上的每个像素
 * 都得能指回一个数。
 *
 * **没有凭证的月份断线，不落到 0。** 一条线从 30 万直插到 0，
 * 读者读到的是「生意垮了」，而真相可能只是这个月还没录凭证。
 *
 * 利润线（收入 − 费用）会跑到零线下面，所以 **y 轴必须留出负区**，
 * 且零线要画出来 —— 否则「哪几个月在亏」根本看不出来。
 */
import { computed, ref } from 'vue'
import {
  niceScale, axisAmount, polylinePath, nearestIndex, toNumber,
} from '@/utils/chartScale'
import { usePlotWidth } from '@/composables/usePlotWidth'
import { INCOME, EXPENSE, PROFIT, TREND_SERIES } from './colors'
import { cnPeriod, reportNumber } from '@/utils/format'

const props = defineProps({
  /** [{ period, month, income, expense, net, has_vouchers }]，金额是字符串 */
  months: { type: Array, required: true },
})

// **画布就是量出来的那几百个 CSS 像素**（1 用户单位 = 1 像素，见 usePlotWidth）。
// 以前写死 720 再靠 `width: 100%` 拉到卡片宽度（约 643px），整张图被缩到
// 0.89 倍 —— 1× 屏上刻度字不到 10px、细线不到 1px，看着发糊。
// 高度仍按 720:262 的比例走，铺满卡片的样子与改动前一致。
const wrapRef = ref(null)
const W = usePlotWidth(wrapRef, 720)
const H = computed(() => Math.round((W.value * 262) / 720))
const PAD = { top: 18, right: 20, bottom: 34, left: 60 }
const plotW = computed(() => W.value - PAD.left - PAD.right)
const plotH = computed(() => H.value - PAD.top - PAD.bottom)

// 系列（顺序、名称、颜色）由 colors.js 统一给 —— 图例在卡片标题行，
// 那边的父组件用的是同一份，改一处就够。
const SERIES = TREND_SERIES

const n = computed(() => props.months.length)

const scale = computed(() => {
  // **利润也要参与定标**：利润线会跑到零线下面，y 轴不留负区它就画到框外。
  const values = props.months.flatMap((m) => [
    toNumber(m.income), toNumber(m.expense), toNumber(m.net),
  ])
  const lo = Math.min(0, ...values)
  const hi = Math.max(0, ...values)
  return niceScale(lo, hi, 4)
})

const xAt = (i) => n.value <= 1
  ? PAD.left + plotW.value / 2
  : PAD.left + (i * plotW.value) / (n.value - 1)

const yAt = (v) => {
  const { min, max } = scale.value
  const span = max - min || 1
  return PAD.top + plotH.value * (1 - (v - min) / span)
}

/** 每个月份的数据点（含未记账的，用于 tooltip 说明）。 */
const points = computed(() => props.months.map((m, i) => ({
  x: xAt(i),
  month: m.month,
  period: m.period,
  has_vouchers: m.has_vouchers,
  income: toNumber(m.income),
  expense: toNumber(m.expense),
  net: toNumber(m.net),
  // **显示用后端给的那份字符串**：两位小数，是口径的一部分。
  // 拿数字去显示会掉尾零（13248.40 → 13248.4），与数据表对不上。
  incomeText: m.income,
  expenseText: m.expense,
  netText: m.net,
  yIncome: yAt(toNumber(m.income)),
  yExpense: yAt(toNumber(m.expense)),
  yNet: yAt(toNumber(m.net)),
})))

/** 连续有凭证的月份各成一段 —— 段与段之间**断线**，不跨越空档连过去。 */
const segments = computed(() => {
  const out = []
  let cur = []
  for (const p of points.value) {
    if (!p.has_vouchers) {
      if (cur.length) out.push(cur)
      cur = []
      continue
    }
    cur.push(p)
  }
  if (cur.length) out.push(cur)
  return out
})

const linePaths = computed(() => segments.value.map((seg) => ({
  points: seg,
  income: polylinePath(seg.map((p) => ({ x: p.x, y: p.yIncome }))),
  expense: polylinePath(seg.map((p) => ({ x: p.x, y: p.yExpense }))),
  net: polylinePath(seg.map((p) => ({ x: p.x, y: p.yNet }))),
})))

/** 只给最后一个有数的点直接标数值 —— 每个点都标就没人看了。 */
const lastPosted = computed(() => {
  const withVouchers = points.value.filter((p) => p.has_vouchers)
  return withVouchers.length ? withVouchers[withVouchers.length - 1] : null
})

const gridLines = computed(() => scale.value.ticks.map((t) => ({
  value: t,
  y: yAt(t),
  label: axisAmount(t),
})))

const zeroY = computed(() => yAt(0))
/** 只有出现负数（利润为负）时，零线才值得单独画一条。 */
const hasNegative = computed(() => scale.value.min < 0)

// ---- 交互：十字准线 + 提示框 ----
const svgRef = ref(null)
const hover = ref(null)

function onMove(e) {
  const el = svgRef.value
  if (!el || !props.months.length) return
  const rect = el.getBoundingClientRect()
  // 指针的 x 换算回 viewBox 坐标：rect 宽对应 W。
  const x = ((e.clientX - rect.left) / rect.width) * W.value
  const withVouchers = points.value.filter((p) => p.has_vouchers)
  const idx = nearestIndex(withVouchers, x)
  if (idx === null) { hover.value = null; return }
  hover.value = { ...withVouchers[idx], cx: rect.left + (withVouchers[idx].x / W.value) * rect.width,
    top: rect.top }
}

function onLeave() { hover.value = null }

/** 提示框相对图表容器的位置（容器是 position:relative）。 */
const tipStyle = computed(() => {
  if (!hover.value) return {}
  const el = svgRef.value
  if (!el) return {}
  const wrap = el.parentElement.getBoundingClientRect()
  const x = hover.value.cx - wrap.left
  // 贴边时改成**靠边对齐**。一直居中会让浮层有一半跑到容器外，
  // 而绝对定位的可用宽度就是「left 到容器右边界」——
  // 一旦不够，「收入」两个字被压成「收」「入」各占一行。
  const TIP_W = 172
  let transform = 'translateX(-50%)'
  if (x + TIP_W / 2 > wrap.width) transform = 'translateX(-100%)'
  else if (x - TIP_W / 2 < 0) transform = 'translateX(0)'
  return {
    left: `${x}px`,
    top: '8px',
    transform,
  }
})

/** 金额显示：两位小数加千分位（后端给的就是两位小数字符串）。 */
// 金额文字走**权威那份**（utils/format.js 的 reportNumber）：带千分位、
// 全程按字符串处理，一个浮点都不经过。后端给的就是两位小数字符串。
const money = (v) => reportNumber(v)
</script>

<template>
  <div class="trend">
    <div ref="wrapRef" class="plot-wrap">
      <svg
        ref="svgRef"
        :viewBox="`0 0 ${W} ${H}`"
        class="plot"
        role="img"
        aria-label="月度收入、费用与利润趋势"
        @pointermove="onMove"
        @pointerleave="onLeave"
      >
        <!-- 网格线：一档宽的实线，退到数字后面 -->
        <g class="grid">
          <line
            v-for="g in gridLines" :key="`g${g.value}`"
            :x1="PAD.left" :x2="W - PAD.right"
            :y1="g.y" :y2="g.y"
          />
        </g>
        <!-- 零线：利润有负值时，亏损月份就落在它下面 -->
        <line v-if="hasNegative" class="baseline" :x1="PAD.left" :x2="W - PAD.right"
          :y1="zeroY" :y2="zeroY" />

        <!-- y 轴刻度 -->
        <text
          v-for="g in gridLines" :key="`t${g.value}`"
          class="tick tick-y" :x="PAD.left - 10" :y="g.y + 4" text-anchor="end"
        >{{ g.label }}</text>

        <!-- 折线：按段画，空档处断开 -->
        <g v-for="(seg, si) in linePaths" :key="`s${si}`">
          <path
            v-for="s in SERIES" :key="s.key"
            class="line" :d="seg[s.key]" :stroke="s.color"
            pathLength="1"
          />
        </g>

        <!-- 末点：8px 圆点 + 2px 表面色描边环 -->
        <g v-if="lastPosted">
          <circle :cx="lastPosted.x" :cy="lastPosted.yIncome" r="4" :fill="INCOME" class="dot" />
          <circle :cx="lastPosted.x" :cy="lastPosted.yExpense" r="4" :fill="EXPENSE" class="dot" />
          <circle :cx="lastPosted.x" :cy="lastPosted.yNet" r="4" :fill="PROFIT" class="dot" />
        </g>

        <!-- 十字准线 -->
        <line
          v-if="hover" class="crosshair"
          :x1="hover.x" :x2="hover.x" :y1="PAD.top" :y2="H - PAD.bottom"
        />
        <circle
          v-if="hover" :cx="hover.x" :cy="hover.yIncome" r="4.5" :fill="INCOME" class="dot"
        />
        <circle
          v-if="hover" :cx="hover.x" :cy="hover.yExpense" r="4.5" :fill="EXPENSE" class="dot"
        />
        <circle
          v-if="hover" :cx="hover.x" :cy="hover.yNet" r="4.5" :fill="PROFIT" class="dot"
        />

        <!-- x 轴：月份 -->
        <text
          v-for="(p, i) in points" :key="`x${i}`"
          class="tick tick-x" :x="p.x" :y="H - PAD.bottom + 18" text-anchor="middle"
        >{{ p.month }}月</text>
      </svg>

      <!-- 提示框：值在前、系列名在后（读者手里已经有系列，要的是数） -->
      <div v-if="hover" class="tip" :style="tipStyle">
        <div class="tip-head">{{ cnPeriod(hover.period) }}<span v-if="!hover.has_vouchers" class="tip-muted"> · 无已记账凭证</span></div>
        <div class="tip-row">
          <i class="line-key" :style="{ '--k': INCOME }" />
          <span class="tip-label">收入</span>
          <strong>{{ money(hover.incomeText) }}</strong>
        </div>
        <div class="tip-row">
          <i class="line-key" :style="{ '--k': EXPENSE }" />
          <span class="tip-label">费用</span>
          <strong>{{ money(hover.expenseText) }}</strong>
        </div>
        <div class="tip-row">
          <i class="line-key" :style="{ '--k': PROFIT }" />
          <span class="tip-label">利润</span>
          <strong :class="hover.net > 0 ? 'gain' : hover.net < 0 ? 'loss' : ''">{{ money(hover.netText) }}</strong>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.trend { --ink: var(--cwq-text); --muted: var(--cwq-text-secondary); --grid: var(--cwq-border-subtle); --axis: var(--cwq-border); }
/* 颜色走 CSS 变量：同一条线在图例、浮层、画布里必须是同一个色。
   高度 3px 与画布里的线宽 2.5px 配平（图例粗一线更清楚）。 */
.line-key { display: inline-block; width: 14px; height: 3px; border-radius: 2px; background: var(--k); }
.plot-wrap { position: relative; }
.plot { width: 100%; height: auto; display: block; overflow: visible; }
.grid line { stroke: var(--grid); stroke-width: 1; }
.baseline { stroke: var(--axis); stroke-width: 1; }
.tick { fill: var(--muted); font-size: var(--cwq-font-xs); font-variant-numeric: tabular-nums; }
.line {
  fill: none;
  /* 2.5px 而不是 2px：趋势线本来就细，1px 在高分屏上只剩一个像素点，
     2.5px 才读得出「这是一条线」。色值那边已经过了 1.4.11 的 3:1
     （橙 --cwq-data-profit 对白底 3.56:1），不用再靠加粗补对比度 ——
     改色会作废 colors.js 里那份 ΔE 校验，加宽不会。图例色块同宽，
     图例与线的粗细得一致。 */
  stroke-width: 2.5;
  stroke-linejoin: round;
  stroke-linecap: round;
  stroke-dasharray: 1;
  stroke-dashoffset: 1;
  animation: draw 900ms cubic-bezier(.22,.61,.36,1) forwards;
}
.dot { stroke: var(--cwq-surface); stroke-width: 2; }
.crosshair { stroke: var(--axis); stroke-width: 1; }
@keyframes draw { to { stroke-dashoffset: 0; } }
@media (prefers-reduced-motion: reduce) {
  .line { animation: none; stroke-dashoffset: 0; }
}
.tip {
  position: absolute;
  transform: translateX(-50%);
  min-width: 132px;
  /* 整块不许折行：折行会把「收入」压成竖排（见 tipStyle 的边界对齐） */
  white-space: nowrap;
  padding: 8px 10px;
  background: var(--cwq-surface);
  border: 1px solid var(--cwq-border-subtle);
  border-radius: 8px;
  box-shadow: 0 8px 24px rgba(27, 44, 72, .1);
  pointer-events: none;
  font-size: var(--cwq-font-sm);
}
.tip-head { font-size: var(--cwq-font-xs); color: var(--muted); margin-bottom: 4px; }
.tip-muted { color: var(--cwq-p-amber-600); }
.tip-row { display: flex; align-items: center; gap: 6px; line-height: 1.7; }
/* 数字右对齐：读者比的是数，标签在左、数在右边缘齐。
   给一个最小宽度是让三行的**小数点也对齐**（tabular-nums 等宽数字，
   宽度一样小数点才在一条竖线上）。 */
.tip-row strong {
  color: var(--ink); font-weight: 600; font-variant-numeric: tabular-nums;
  margin-left: auto; min-width: 84px; text-align: right;
}
/* 利润：红是赚、绿是亏。**数字带真实符号**（亏损是负数）——
   符号说的是「这个数是多少」，颜色说的是「这数是好是坏」，两件事。 */
.tip-row strong.gain { color: v-bind(INCOME); }
.tip-row strong.loss { color: v-bind(EXPENSE); }
/* 标签不参与压缩：金额长了也不能把「收入」挤成竖排 */
.tip-label { color: var(--muted); flex: 0 0 auto; white-space: nowrap; }
</style>
