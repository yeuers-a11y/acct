<script setup>
/**
 * 迷你柱：一个数就是一个形状（5 年的年度利润、近 12 个月的趋势）。
 *
 * 放在指标卡里讲「形状」，不占版面 —— 它不承担读数，
 * 只承担「这几根越来越高了」这件事。所以：
 * 只标**最后一根**的值，其余靠下面的文字。
 *
 * **悬停浮层自己做，不用 SVG 的 `<title>`。**
 * 原生 title 是浏览器画的浮层：**悬停约半秒才冒出来**，样式也不受控
 * （还常常盖住旁边的字）。这里换成自己的浮层 —— 指针一进来就出，
 * 跟页面上其它图（趋势图、月度利润柱）是同一套做法。
 *
 * 柱子只有 8px 宽，指不准 —— 所以另铺一层 14px 的透明命中区，
 * 让「指到格子」就算指到这根柱。
 */
import { computed, ref } from 'vue'
import { INCOME, EXPENSE } from './colors'

const props = defineProps({
  /** [{ label, value }]，value 是数字（已转好） */
  items: { type: Array, required: true },
  height: { type: Number, default: 40 },
  /** 正负分色；不开就统一用 accent */
  diverging: { type: Boolean, default: true },
  accent: { type: String, default: INCOME },
})

const GAP = 6
const BAR_W = 8

const W = computed(() => Math.max(48, props.items.length * (BAR_W + GAP) - GAP))
const H = computed(() => props.height)

const scale = computed(() => {
  const vals = props.items.map((i) => Number(i.value) || 0)
  const lo = Math.min(0, ...vals)
  const hi = Math.max(0, ...vals)
  return { lo, hi, span: hi - lo || 1 }
})

const zeroY = computed(() => {
  const { lo, span } = scale.value
  const pad = 3
  const plotH = H.value - pad * 2
  return pad + plotH * (1 - (0 - lo) / span)
})

const bars = computed(() => props.items.map((it, i) => {
  const v = Number(it.value) || 0
  const { lo, span } = scale.value
  const pad = 3
  const plotH = H.value - pad * 2
  const y = pad + plotH * (1 - (v - lo) / span)
  const zero = zeroY.value
  return {
    ...it,
    v,
    x: i * (BAR_W + GAP),
    y: Math.min(y, zero),
    h: Math.max(1.5, Math.abs(zero - y)),
    fill: props.diverging ? (v >= 0 ? props.accent : EXPENSE) : props.accent,
  }
}))

// ---- 悬停浮层 ----
const svgRef = ref(null)
const hover = ref(null)

const hoverBar = computed(() => (hover.value === null ? null : bars.value[hover.value]))
</script>

<template>
  <div class="spark-wrap">
    <svg
      ref="svgRef"
      :viewBox="`0 0 ${W} ${H}`" :width="W" :height="H" class="spark"
      role="img" :aria-label="items.map((i) => `${i.label} ${i.text ?? i.value}`).join('，')"
      @pointerleave="hover = null"
    >
      <line class="zero" x1="0" :x2="W" :y1="zeroY" :y2="zeroY" />
      <rect
        v-for="(b, i) in bars" :key="i"
        :x="b.x" :y="b.y" :width="BAR_W" :height="b.h" :fill="b.fill"
        rx="2" class="bar" :class="{ on: hover === i }"
      />
      <!-- 命中区：比柱子宽一格，指到格子就算指到这根柱 -->
      <rect
        v-for="(b, i) in bars" :key="`hit${i}`"
        class="hit" :x="Math.max(0, b.x - GAP / 2)" y="0" :width="BAR_W + GAP" :height="H"
        @pointerenter="hover = i" @pointerleave="hover = null"
      />
    </svg>

    <div v-if="hoverBar" class="tip">
      <div class="tip-head">{{ hoverBar.label }}</div>
      <div class="tip-row">
        <strong :class="hoverBar.v >= 0 ? 'gain' : 'loss'">{{ hoverBar.text ?? hoverBar.v }}</strong>
      </div>
    </div>
  </div>
</template>

<style scoped>
.spark-wrap { position: relative; display: inline-block; }
.spark { display: block; overflow: visible; }
.zero { stroke: var(--cwq-border); stroke-width: 1; }
.bar { opacity: .92; }
.bar.on { opacity: 1; }
.hit { fill: var(--cwq-text); fill-opacity: 0; }
.tip {
  /* 浮层贴在柱区**右边**：迷你柱在 Hero 卡片最下面，上面就是大数字与
     净利率，往上冒会盖住那些字；右边本来就是空白。 */
  position: absolute; left: calc(100% + 10px); top: 0;
  white-space: nowrap; padding: 6px 9px;
  background: var(--cwq-surface); border: 1px solid var(--cwq-border-subtle); border-radius: 7px;
  box-shadow: 0 8px 24px rgba(27, 44, 72, .12);
  pointer-events: none; font-size: var(--cwq-font-xs); z-index: 3;
}
.tip-head { font-size: var(--cwq-font-xs); color: var(--cwq-text-secondary); margin-bottom: 2px; }
.tip-row { display: flex; align-items: center; gap: 6px; }
/* 利润：红是盈、绿是亏（与柱子的分色一致） */
.tip-row strong { font-weight: 600; font-variant-numeric: tabular-nums; }
.tip-row strong.gain { color: v-bind(INCOME); }
.tip-row strong.loss { color: v-bind(EXPENSE); }
</style>
