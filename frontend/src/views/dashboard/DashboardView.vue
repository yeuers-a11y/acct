<script setup>
/**
 * 工作台：一屏看完一本账的经营形状。
 *
 * 页面只负责**摆**，不负责**算** —— 环比、同比、占比、总额全部由后端
 * 算好（backend/app/api/dashboard.py）。前端自己再算一次，同一个数
 * 在看板与报表页就会漂，而账务软件里两个页面上的数对不上是最难查的
 * 那类问题。
 *
 * 口径是**只看已记账**（与余额表、打印、导出一致），损益排除结转。
 * 构成固定按**二级科目** —— 一级往往只有一项占九成，看不出构成。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useSessionStore } from '@/stores/session'
import { useLatestLoad } from '@/composables/useLatestLoad'
import { useForegroundRefresh } from '@/composables/useForegroundRefresh'
import { useExternalChange } from '@/composables/useExternalChange'
import * as api from '@/api/dashboard'
import { cnPeriod, reportNumber } from '@/utils/format'
import TrendChart from '@/components/dashboard/TrendChart.vue'
import NetBars from '@/components/dashboard/NetBars.vue'
import CompositionList from '@/components/dashboard/CompositionList.vue'
import SparkBars from '@/components/dashboard/SparkBars.vue'
import { INCOME, EXPENSE, BALANCE, TREND_SERIES } from '@/components/dashboard/colors'

const store = useSessionStore()

const data = ref(null)

const { loading, error: loadError, run, isStale } = useLatestLoad('dashboard/overview')

/**
 * 顶栏选中的月份（`YYYY-MM`）。整屏的「本期」由它决定 ——
 * 累计、构成、期末都截到它，环比与同比比的是它。
 *
 * 逐月趋势、利润柱与数据表**不受**它影响：那是整年的形状。
 *
 * 账套刚切、期间还没到位时给空（`periodsReady` 是判据）——
 * 拿上一个账套的期间号去查新账套，后端会说「会计期间不存在」。
 */
const periodCode = computed(
  () => (store.periodsReady ? store.currentPeriod?.code : '') || ''
)

async function load(opts) {
  if (!store.bookId) return
  const silent = opts?.silent === true
  const bookId = store.bookId
  const year = store.currentYear
  const period = periodCode.value
  let d
  try {
    d = await run(() => api.overview(bookId, {
      // 跟随顶栏的会计年度；不传时后端取「账套当前在记的那一年」
      ...(year ? { year } : {}),
      // 顶栏选中的月份。后端以它为准（年度也由它定），没选时退回
      // 「本年最后一个有凭证的期间」。
      ...(period ? { period } : {}),
    }), { silent })
  } catch {
    // 加载失败**不是**「没有数据」：两者在页面上长得一模一样。
    // 红字提示由 useLatestLoad 的 error 与顶部的 el-alert 承担。
    return
  }
  // 代次之外再认账套/年份/月份：这一趟是上一组条件的数，回来时顶栏已换，
  // 写进去就是「这一屏的数对不上顶栏选的月份」。
  if (isStale(d) || store.bookId !== bookId
    || store.currentYear !== year || periodCode.value !== period) return
  data.value = d
}

onMounted(() => { load() })
// 顶栏换年/换月/换账套时重取（viewKey 不一定会重挂这一页）
watch(() => store.currentYear, () => load())
watch(() => store.periodId, () => load())
watch(() => store.bookId, () => load())

// 切回前台原地重取：只读页，数据不旧比「少打一个接口」重要。
useForegroundRefresh(() => load({ silent: true }))
// 别的标签页改了账：只认同一本账的通知。
useExternalChange((detail) => {
  if (!detail.bookId || Number(detail.bookId) === Number(store.bookId)) void load({ silent: true })
})

// ---- 展示辅助 ----
/** 后端给的是两位小数字符串，这里只加千分位，不经浮点。 */
const amt = (v) => reportNumber(v)

/** 变化量 → { text, dir }。dir: 1 涨 / -1 跌 / 0 平 / null 无。
 *
 * 入参有两种：百分比字符串（后端 `_pct`），或 `{ text, dir }` 对象
 * （后端 `_net_change` —— 净额负基期时只给「由亏转盈」这类方向词，
 * 百分比在负数分母下方向是反的）。
 */
function delta(v) {
  if (v && typeof v === 'object') return { text: v.text ?? '—', dir: v.dir ?? null }
  if (v === null || v === undefined) return { text: '—', dir: null }
  const n = Number(v)
  if (!Number.isFinite(n)) return { text: '—', dir: null }
  return { text: `${n > 0 ? '+' : ''}${n.toFixed(2)}%`, dir: n > 0 ? 1 : n < 0 ? -1 : 0 }
}

const kpi = computed(() => data.value?.kpi || null)
/**
 * 利润的显示口径：**带真实符号 + 颜色表方向**。
 *
 * 亏损就是负数，「-7,358.70」是这个数本身 —— 别的账表里也是这么写的，
 * 少个负号会让两个数看起来一样。颜色是**另一层**信息：
 * 红是赚、绿是亏（跟柱子的分色一致）。两者不冲突：
 * 符号说的是「这个数是多少」，颜色说的是「这数是好是坏」。
 */
const profitClass = (v) => {
  const n = Number(v)
  if (!Number.isFinite(n) || n === 0) return ''
  return n > 0 ? 'gain' : 'loss'
}
/** 利润金额：带符号（亏损是负数）。空值给空串（与其它数字同一套空态）。 */
const profitAmt = (v) => {
  if (v === undefined || v === null || v === '') return ''
  return amt(Number(v).toFixed(2))
}

/**
 * Hero 的大数字：**负号在数字前面**（-9,793.25）。
 *
 * 不带货币符号 —— 这一屏的四个 KPI 也都是不带符号的纯金额，
 * 符号在这里是多余的一层。
 */
const heroProfit = computed(() => {
  const n = Number(kpi.value?.ytd?.net)
  if (!Number.isFinite(n)) return { sign: '', text: '' }
  return { sign: n < 0 ? '-' : '', text: amt(Math.abs(n).toFixed(2)) }
})

/**
 * 大数字必须**一行**装下。位数一多（-1,342,392.67 就已经占满近 280px 的卡片），
 * 折行后「-」孤零零留在上一行，读起来像另一个数。放不下就缩字号，不折行 ——
 * 这是金额，宁可字小一点，也不能换行或者截掉一位。
 */
const heroEl = ref(null)
const HERO_FONT = 44 // 与 .hero-value 的 font-size 一致
let heroRO = null

function fitHero() {
  const el = heroEl.value
  if (!el) return
  el.style.fontSize = '' // 先回到样式表里的 44px 再量
  const need = el.scrollWidth
  if (!el.clientWidth || need <= el.clientWidth) return
  // 宽度与字号近似成正比，按比例缩一次就到位
  el.style.fontSize = `${Math.floor(HERO_FONT * el.clientWidth / need)}px`
}

// 模板 ref 到位时量一次；卡片宽度会随窗口缩放、侧栏折叠变
watch(heroEl, (el) => {
  if (heroRO) { heroRO.disconnect(); heroRO = null }
  if (!el) return
  fitHero()
  if (typeof ResizeObserver === 'undefined') return
  heroRO = new ResizeObserver(fitHero)
  heroRO.observe(el)
}, { flush: 'post' })

// 换账套/换月份换数，宽度不变但字长了
watch(heroProfit, fitHero, { flush: 'post' })
onBeforeUnmount(() => { if (heroRO) heroRO.disconnect() })

/** 净利率：利润 ÷ 收入。后端没给就现算一次（只为了一个展示用的比值）。
 *
 *  **比值带符号**：-8.72% 与 8.72% 是两个数，去了负号就分不出盈亏。
 */
const margin = computed(() => {
  const y = kpi.value?.ytd
  if (!y) return null
  const inc = Number(y.income)
  if (!inc) return null
  const m = (Number(y.net) / inc) * 100
  return { text: m.toFixed(2), cls: profitClass(m) }
})

/**
 * 迷你柱的数据。**单位是元**（不做换算）：柱子只比大小，比值不受单位影响，
 * 而 tooltip 要念出人话 —— 传千元进去，浮层上就是「2024 年 0.023」。
 *
 * 金额**带符号**：亏损就是负数，跟页面上其它利润数字一个口径。
 * 方向由颜色说（浮层里红是盈、绿是亏），数字只管它自己是多少。
 */
const yearsSpark = computed(() => (data.value?.years_net || []).map((r) => ({
  label: `${r.year} 年`,
  value: Number(r.net),
  text: amt(Number(r.net).toFixed(2)),
})))

/** 迷你柱下方那一行：说明这排柱是哪几年、比的是哪几个月。
 *
 * 区间用后端给的 **实际有数的那个月**（`years_net_through`），不是顶栏选中的
 * 月份 —— 选了 11 月但 11 月还没录凭证时，柱子只算到 10 月，写「1–11 月」
 * 就是把没参与计算的月份说成算进去了。 */
const sparkCaption = computed(() => {
  const ys = data.value?.years_net || []
  const to = data.value?.years_net_through
  if (ys.length < 2 || !to) return ''
  // 一律按「1 月起」说：账套首年从启用月起，前面缺的月份利润按 0 计，
  // 所以这个说法对各年都成立。
  return `${ys[0].year} – ${ys[ys.length - 1].year} 年各年 1-${to} 月利润（红为盈、绿为亏）`
})

/**
 * 资产负债：三条都用橙色，长度按绝对值占最大项的比例。
 *
 * 权益用的是**权益合计**（已结转 + 未结转损益）—— 资产那边含了未结转
 * 的损益，权益这边不算进去，恒等式就会差一块。
 */
const balanceRows = computed(() => {
  const b = data.value?.balance
  if (!b) return []
  const rows = [
    { key: 'assets', name: '资产', value: Number(b.assets) },
    { key: 'liabilities', name: '负债', value: Number(b.liabilities) },
    { key: 'equity', name: '所有者权益', value: Number(b.equity_total ?? b.equity) },
  ]
  const max = Math.max(1, ...rows.map((r) => Math.abs(r.value)))
  return rows.map((r) => ({ ...r, pct: (Math.abs(r.value) / max) * 100 }))
})

/** 尚未结转的损益（末期没结账时不为零）。 */
const unpostedPl = computed(() => {
  const v = data.value?.balance?.unposted_pl
  return v === undefined || v === null ? null : Number(v)
})
</script>

<template>
  <div class="page dash">
    <el-alert
      v-if="loadError" type="error" :closable="false" show-icon
      :title="`加载失败：${loadError}。请检查网络后重试。`"
    />

    <!-- 重取时保持上一帧（降透明度），不闪骨架、不跳版式 -->
    <div v-if="data" class="board" :class="{ refreshing: loading }">
      <!-- Hero：这一屏的结论 -->
      <section class="card hero">
        <div class="eyebrow">本年累计利润</div>
        <div ref="heroEl" class="hero-value" :class="profitClass(kpi?.ytd?.net)">
          <span class="hero-sign">{{ heroProfit.sign }}</span>{{ heroProfit.text }}
        </div>
        <div class="hero-row">
          <!-- 同比必须用**累计对上年同期累计**（ytd.yoy），不能用单月的
               （kpi.yoy）—— 大数字是「本年累计利润」，副行若是本月同比，
               就会出现「盈利 19,452 / 亏损收窄」这种自相矛盾的一行。 -->
          <span v-if="kpi?.ytd?.yoy" class="delta-note">{{ kpi.ytd.yoy.basis }}</span>
          <span v-if="kpi?.ytd?.yoy" class="delta" :class="`d${delta(kpi.ytd.yoy.net).dir ?? 0}`">
            {{ delta(kpi.ytd.yoy.net).text }}
          </span>
        </div>
        <div v-if="margin !== null" class="hero-margin">
          净利率 <strong :class="margin.cls">{{ margin.text }}%</strong>
          <span class="muted">（利润 ÷ 收入）</span>
        </div>
        <div class="hero-spark">
          <SparkBars :items="yearsSpark" :height="42" diverging />
          <div v-if="sparkCaption" class="spark-caption">{{ sparkCaption }}</div>
        </div>
      </section>

      <!-- KPI：主值一律是**完整金额**（151,486.02），不做「15.15 万」这种
           约数 —— 会计要看的是分，不是量级。副行才有说明。 -->
      <section class="kpis">
        <div class="card kpi">
          <div class="kpi-label">本年累计收入</div>
          <div class="kpi-value">{{ amt(kpi?.ytd?.income) }}</div>
          <div class="kpi-sub">
            截至 {{ cnPeriod(kpi?.ytd?.through || kpi?.period) || "—" }}
            <!-- 有数、但凑不出「同月数」的上年对照时不给百分比，原因直接写在
                 卡片上 —— notes 那一份只在接口里，页面不显示。 -->
            <span
              v-if="kpi?.ytd?.yoy" class="delta sm"
              :class="`d${delta(kpi.ytd.yoy.income).dir ?? 0}`"
              :title="kpi.ytd.yoy.basis"
            >同比 {{ delta(kpi.ytd.yoy.income).text }}</span>
            <span v-else-if="kpi?.ytd?.yoy_gap" class="muted">{{ kpi.ytd.yoy_gap }}</span>
          </div>
        </div>
        <div class="card kpi">
          <div class="kpi-label">本年累计费用</div>
          <div class="kpi-value">{{ amt(kpi?.ytd?.expense) }}</div>
          <div class="kpi-sub">
            截至 {{ cnPeriod(kpi?.ytd?.through || kpi?.period) || "—" }}
            <!-- 有数、但凑不出「同月数」的上年对照时不给百分比，原因直接写在
                 卡片上 —— notes 那一份只在接口里，页面不显示。 -->
            <span
              v-if="kpi?.ytd?.yoy" class="delta sm"
              :class="`d${delta(kpi.ytd.yoy.expense).dir ?? 0}`"
              :title="kpi.ytd.yoy.basis"
            >同比 {{ delta(kpi.ytd.yoy.expense).text }}</span>
            <span v-else-if="kpi?.ytd?.yoy_gap" class="muted">{{ kpi.ytd.yoy_gap }}</span>
          </div>
        </div>
        <div class="card kpi">
          <div class="kpi-label">本期收入</div>
          <div class="kpi-value">{{ kpi?.has_vouchers ? amt(kpi?.income) : '—' }}</div>
          <div class="kpi-sub">
            {{ cnPeriod(kpi?.period) }}
            <!-- 环比要说清**跟哪个月比**：没有凭证的月份会被跳过，
                 基数不一定是「上一个月」。1 月的基期在上一年 12 月。 -->
            <template v-if="kpi?.mom">
              <span>环比 {{ cnPeriod(kpi.mom.prev_period) }}</span>
              <span class="delta sm" :class="`d${delta(kpi.mom.income).dir ?? 0}`">
                {{ delta(kpi.mom.income).text }}
              </span>
            </template>
            <span v-else-if="kpi && !kpi.has_vouchers" class="no-posted">无已记账凭证</span>
          </div>
        </div>
        <div class="card kpi">
          <div class="kpi-label">本期费用</div>
          <div class="kpi-value">{{ kpi?.has_vouchers ? amt(kpi?.expense) : '—' }}</div>
          <div class="kpi-sub">
            {{ cnPeriod(kpi?.period) }}
            <template v-if="kpi?.mom">
              <span>环比 {{ cnPeriod(kpi.mom.prev_period) }}</span>
              <span class="delta sm" :class="`d${delta(kpi.mom.expense).dir ?? 0}`">
                {{ delta(kpi.mom.expense).text }}
              </span>
            </template>
            <span v-else-if="kpi && !kpi.has_vouchers" class="no-posted">无已记账凭证</span>
          </div>
        </div>
      </section>

      <!-- 主趋势 -->
      <section class="card span8">
        <div class="card-head">
          <span class="title">月度收支趋势</span>
          <!-- 图例放在标题行右边：图里只留线，说明不占版面 -->
          <span class="legend">
            <span v-for="s in TREND_SERIES" :key="s.key" class="key">
              <i class="line-key" :style="{ '--k': s.color }" />{{ s.label }}
            </span>
          </span>
        </div>
        <TrendChart :months="data.months" />
      </section>

      <!-- 利润 -->
      <section class="card span4 fill-v">
        <div class="card-head">
          <span class="title">月度利润</span>
        </div>
        <NetBars :months="data.months" />
      </section>

      <!-- 构成 4 + 4 + 4 -->
      <section class="card span4">
        <div class="card-head">
          <span class="title">收入构成</span>
          <!-- 区间写出来：不写的话读者只能猜这两个字幕是本月还是全年 -->
          <span v-if="data.breakdown_period" class="hint">{{ data.breakdown_period }}</span>
        </div>
        <CompositionList :data="data.income_breakdown" :color="INCOME" empty="这段时间没有收入发生额" />
      </section>
      <section class="card span4">
        <div class="card-head">
          <span class="title">费用构成</span>
          <span v-if="data.breakdown_period" class="hint">{{ data.breakdown_period }}</span>
        </div>
        <CompositionList :data="data.expense_breakdown" :color="EXPENSE" empty="这段时间没有费用发生额" />
      </section>
      <section class="card span4 fill-v">
        <div class="card-head">
          <span class="title">资产负债</span>
          <span class="hint" v-if="data.balance">{{ cnPeriod(data.balance.period) }} 期末</span>
        </div>
        <template v-if="data.balance">
          <ul class="bal">
            <li v-for="r in balanceRows" :key="r.key" class="bal-row">
              <div class="bal-head">
                <span class="bal-name">{{ r.name }}</span>
                <span class="bal-amt money" :class="{ neg: r.value < 0 }">{{ amt(r.value.toFixed(2)) }}</span>
              </div>
              <span class="bal-track">
                <span
                  class="bal-fill" :style="{ width: r.pct + '%', background: BALANCE }"
                />
              </span>
            </li>
          </ul>
          <div v-if="unpostedPl !== null && unpostedPl !== 0" class="bal-pl">
            其中未结转损益 {{ amt(unpostedPl.toFixed(2)) }}
          </div>
          <div class="bal-check" :class="{ bad: !data.balance.balanced }">
            <template v-if="data.balance.balanced">✓ 资产 = 负债 + 所有者权益（含未结转损益）</template>
            <template v-else>⚠ 资产 ≠ 负债 + 所有者权益，请查账</template>
          </div>
        </template>
        <div v-else class="empty">没有期末数据</div>
      </section>

      <!-- 数据表：图的等价文本，值不只能靠 hover 拿到 -->
      <section class="card span12 table-card">
        <div class="card-head">
          <span class="title">数据表</span>
        </div>
        <el-table :data="data.months" size="small" border style="width:100%">
          <el-table-column label="期间" width="150">
            <template #default="{ row }">
              {{ cnPeriod(row.period) }}
              <!-- 「这一期没凭证」是**数据状态**，不是零：金额列给的是「—」。
                   原来单独一列「凭证」，整列都是「已记」；压进期间这一行，
                   有事的时候才出现，不占版面。 -->
              <span v-if="!row.has_vouchers" class="no-posted">无已记账凭证</span>
            </template>
          </el-table-column>
          <el-table-column label="收入" align="right">
            <template #default="{ row }"><span class="money">{{ row.has_vouchers ? amt(row.income) : '—' }}</span></template>
          </el-table-column>
          <el-table-column label="费用" align="right">
            <template #default="{ row }"><span class="money">{{ row.has_vouchers ? amt(row.expense) : '—' }}</span></template>
          </el-table-column>
          <el-table-column label="利润" align="right">
            <template #default="{ row }">
              <span class="money" :class="profitClass(row.net)">{{ row.has_vouchers ? profitAmt(row.net) : '—' }}</span>
            </template>
          </el-table-column>
        </el-table>
      </section>
    </div>

    <el-empty v-else-if="!loading" description="还没有数据" />
  </div>
</template>

<style scoped>
.dash {
  --ink: #182230;
  --muted: #728094;
  --faint: #9aa5b4;
  --line: #e8edf3;
}

.board {
  /* `1fr` 是 `minmax(auto, 1fr)` 的简写 —— 必须写成 minmax(0, 1fr) 才允许收缩。 */
  display: grid; grid-template-columns: repeat(12, minmax(0, 1fr));
  gap: 14px; transition: opacity .18s ease;
}
/* 重取时保持上一帧，只降透明度 —— 不闪骨架、不跳版式 */
.board.refreshing { opacity: .55; }

.card {
  background: #fff;
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 18px 20px;
  box-shadow: 0 1px 2px rgba(27, 44, 72, .04), 0 8px 24px rgba(27, 44, 72, .05);
  min-width: 0;
  transition: border-color .16s ease, box-shadow .16s ease;
}

.span12 { grid-column: span 12; }
.span8 { grid-column: span 8; }
.span4 { grid-column: span 4; }

/* ---- Hero ---- */
.hero {
  position: relative;
  overflow: hidden;
  grid-column: span 4;
  padding: 24px;
  background: #fff;
  box-shadow: 0 1px 2px rgba(27, 44, 72, .04), 0 12px 32px rgba(27, 44, 72, .07);
  display: flex; flex-direction: column;
}
.eyebrow {
  font-size: 11.5px; font-weight: 650; letter-spacing: .08em;
  color: var(--muted); text-transform: none; margin-bottom: 10px;
}
.hero-value {
  font-size: 44px; font-weight: 650; line-height: 1.05;
  letter-spacing: -.02em; color: var(--ink);
  /* 大数字用比例数字 */
  font-variant-numeric: proportional-nums;
  /* 金额不折行：放不下时由 fitHero() 缩字号（见 script） */
  white-space: nowrap;
}
/* 负号跟数字同色：亏的钱一眼要看出来，不能是灰的 */
.hero-sign { font-weight: 650; }
.hero-row { display: flex; align-items: center; gap: 8px; margin-top: 10px; flex-wrap: wrap; }
.delta-note { font-size: 12px; color: var(--muted); }
.hero-margin { margin-top: 10px; font-size: 13px; color: #5b6472; }
.hero-margin strong { color: var(--ink); font-size: 15px; font-weight: 650; }
/* 盈亏色要压过上面的墨色 —— 净利率是亏的，得一眼看出是亏 */
.hero-margin strong.gain { color: v-bind(INCOME); }
.hero-margin strong.loss { color: v-bind(EXPENSE); }
.hero-spark { margin-top: auto; padding-top: 16px; }
.spark-caption { margin-top: 6px; font-size: 11px; color: var(--faint); }

/* ---- KPI ---- */
.kpis {
  grid-column: span 8;
  display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px;
}
.kpi {
  padding: 18px 20px;
  display: flex; flex-direction: column; justify-content: center;
}
.kpi:hover {
  border-color: #d5dde8;
  box-shadow: 0 4px 16px -4px rgba(27, 44, 72, 0.08);
}
.card.fill-v { display: flex; flex-direction: column; }
.card.fill-v .nets { flex: 1; display: flex; flex-direction: column; justify-content: center; }
.kpi-label { font-size: 12.5px; font-weight: 500; color: var(--muted); margin-bottom: 8px; }
.kpi-value {
  font-size: 25px; font-weight: 650; color: var(--ink); line-height: 1.15;
  font-variant-numeric: tabular-nums; letter-spacing: -.015em;
  white-space: nowrap;
}
.kpi-sub {
  margin-top: 8px; font-size: 11.5px; color: var(--faint);
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
}
.money { font-variant-numeric: tabular-nums; }
/* 利润：红是赚、绿是亏，数字不带负号 */
.gain { color: v-bind(INCOME); }
.loss { color: v-bind(EXPENSE); }
/* 负数是红字 */
.neg { color: v-bind(INCOME); }
/* 涨跌配色按国内惯例：红涨绿跌 */
.d1 {
  color: v-bind(INCOME);
  background: rgba(239, 68, 68, 0.09);
  padding: 2px 7px; border-radius: 999px;
}
.d-1 {
  color: v-bind(EXPENSE);
  background: rgba(13, 148, 136, 0.09);
  padding: 2px 7px; border-radius: 999px;
}
.d0 {
  color: var(--muted);
  background: var(--cwq-surface-hover, #f1f5f9);
  padding: 2px 7px; border-radius: 999px;
}
.delta { font-weight: 600; font-size: 12px; display: inline-flex; align-items: center; }
.delta.sm { font-size: 11px; padding: 1px 6px; }

/* ---- 卡片头 ---- */
.card-head { display: flex; align-items: baseline; gap: 10px; margin-bottom: 14px; }
.legend { display: flex; gap: 16px; margin-left: auto; }
.key { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--muted); }
.line-key { display: inline-block; width: 14px; height: 2.5px; border-radius: 2px; background: var(--k); }
.card-head .title { font-size: 14.5px; font-weight: 650; color: var(--ink); letter-spacing: -.01em; }
.card-head .hint { font-size: 11.5px; color: var(--faint); }

/* ---- 资产负债 ---- */
.bal { list-style: none; margin: 0; padding: 0; }
.bal-row + .bal-row { margin-top: 13px; }
.bal-head { display: flex; align-items: baseline; gap: 8px; }
.bal-name { flex: 1; font-size: 12.5px; font-weight: 500; color: var(--ink); }
.bal-amt { font-size: 12.5px; font-weight: 600; color: var(--ink); white-space: nowrap; }
.bal-amt.neg { color: v-bind(INCOME); }
.bal-track { display: block; height: 7px; margin-top: 5px; border-radius: 999px; background: #f1f4f8; overflow: hidden; }
.bal-fill { display: block; height: 100%; border-radius: 999px; transition: width .5s cubic-bezier(.22,.61,.36,1); }
.bal-check {
  margin-top: 14px;
  font-size: 12px;
  color: var(--ink);
}
.bal-check.bad {
  color: v-bind(INCOME);
  font-weight: 600;
}
.bal-pl { margin-top: 8px; font-size: 11.5px; color: var(--faint); }
.empty { font-size: 12px; color: var(--faint); padding: 18px 0; text-align: center; }
.table-card { grid-column: span 12; }
.no-posted { margin-left: 6px; font-size: 11px; color: #b4451b; }

/* 窄屏：8+4 → 全部单列；4+4+4 → 6+6 */
@media (max-width: 1180px) {
  .hero, .kpis { grid-column: span 12; }
  .span8, .span4 { grid-column: span 12; }
}
@media (prefers-reduced-motion: reduce) {
  .board, .bal-fill { transition: none; }
}
</style>
