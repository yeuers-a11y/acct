<script setup>
/**
 * 构成排行：横向条，单一色。
 *
 * 用条不用饼：饼只能看「大概一半」，条的能量的是**排序与倍数**
 * （职工薪酬是物业成本的 1.5 倍，一眼看出来）。长度已经表达大小，
 * 颜色只负责身份，所以整个列表**一个颜色**，不给每条换个色。
 *
 * 排第八之后还有科目时，尾巴并成一条灰的「其他（N 项）」——
 * 只列前六名而不说还剩多少，读者会以为前六名就是全部。
 */
import { computed } from 'vue'
import { INCOME } from './colors'
import { reportNumber } from '@/utils/format'

const props = defineProps({
  /** { items: [{ name, amount, share }], count, rest, total } */
  data: { type: Object, required: true },
  color: { type: String, default: INCOME },
  empty: { type: String, default: '本期没有发生额' },
})

const rows = computed(() => {
  const items = props.data?.items || []
  const max = Math.max(1, ...items.map((r) => Math.abs(Number(r.amount) || 0)),
    Math.abs(Number(props.data?.rest) || 0))
  const out = items.map((r) => ({
    key: 's' + r.code,
    name: r.name,
    amount: r.amount,
    share: r.share,
    pct: (Math.abs(Number(r.amount)) / max) * 100,
    muted: false,
  }))
  const restCount = (props.data?.count || 0) - items.length
  if (restCount > 0 && Number(props.data?.rest) !== 0) {
    out.push({
      key: 'rest',
      name: `其他（${restCount} 项）`,
      amount: props.data.rest,
      // 尾巴的占比后端给（按全量算，跟前面几条同一把尺）
      share: props.data.rest_share ?? null,
      pct: (Math.abs(Number(props.data.rest)) / max) * 100,
      muted: true,
    })
  }
  return out
})

// 金额文字走**权威那份**（utils/format.js 的 reportNumber）：带千分位、
// 负号原样保留、全程按字符串处理。
const money = (v) => reportNumber(v)
</script>

<template>
  <div v-if="!rows.length" class="empty">{{ empty }}</div>
  <ul v-else class="list">
    <li v-for="r in rows" :key="r.key" class="row" :class="{ muted: r.muted }">
      <div class="head">
        <span class="name" :title="r.name">{{ r.name }}</span>
        <span class="amount money">{{ money(r.amount) }}</span>
      </div>
      <div class="foot">
        <span class="track">
          <span
            class="fill"
            :style="{ width: r.pct + '%', background: r.muted ? 'var(--cwq-border-strong)' : color }"
          />
        </span>
        <span v-if="r.share !== null" class="share">{{ r.share }}%</span>
      </div>
    </li>
  </ul>
</template>

<style scoped>
.list { list-style: none; margin: 0; padding: 0; }
.row + .row { margin-top: 10px; }
.head { display: flex; align-items: baseline; gap: 8px; }
.name {
  flex: 1; min-width: 0; font-size: var(--cwq-font-base); color: var(--cwq-text);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.muted .name { color: var(--cwq-text-secondary); }
.amount { font-size: var(--cwq-font-base); font-weight: 600; color: var(--cwq-text); white-space: nowrap; }
.muted .amount { color: var(--cwq-text-secondary); font-weight: 500; }
.foot { display: flex; align-items: center; gap: 8px; margin-top: 3px; }
.track { flex: 1; height: 6px; border-radius: 3px; background: var(--cwq-surface-hover); overflow: hidden; }
.fill {
  display: block; height: 100%; border-radius: 3px;
  transition: width .5s cubic-bezier(.22,.61,.36,1);
}
.share { font-size: var(--cwq-font-xs); color: var(--cwq-text-muted); font-variant-numeric: tabular-nums; min-width: 42px; text-align: right; }
.money { font-variant-numeric: tabular-nums; }
.empty { font-size: var(--cwq-font-sm); color: var(--cwq-text-muted); padding: 18px 0; text-align: center; }
@media (prefers-reduced-motion: reduce) { .fill { transition: none; } }
</style>
