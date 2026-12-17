<template>
  <div class="page">
    <div class="page-head">
      <div class="head-left">
        <h2 class="page-title">批量打印</h2>
        <span class="muted">勾几个月的会计期间，一次印完这些期间的记账凭证。</span>
      </div>
      <el-button type="primary" :loading="opening" :disabled="!selected.length || opening" @click="openPrint">
        打印所选凭证（{{ selected.length }} 个月）
      </el-button>
    </div>

    <div class="card">
      <div class="card-head">
        <span class="title">会计期间</span>
        <span class="hint" :class="{ bad: overInvoiceLimit }">
          已选 {{ selected.length }} 个月 · {{ voucherCount }} 张凭证
          <template v-if="invoiceCount"> · {{ invoiceCount }} 张发票</template>
        </span>
      </div>

      <!-- 超限提示前置到**点打印之前**：以前要等预览加载完、服务端把整批
           凭证都过了一遍才回一句「超过 200 张」。这里直接按期间列表算。
           仍允许打开弹窗 —— 关掉「发票打印」就能继续印凭证，那条出口得留着。 -->
      <!-- **整句写在一行里**：模板里的换行会被折成一个空格，句子中间就多出
           「张， 请少选」这种缝。 -->
      <p v-if="overInvoiceLimit" class="limit-warn">
        所选期间带 {{ invoiceCount }} 张发票，超过单次上限 {{ invoiceLimit }} 张，请少选几个月，或在打印弹窗里关闭「发票打印」。
      </p>

      <!-- 年度切换做成几枚按钮：一年就一两次的事，少一次下拉框的点击 -->
      <div class="years">
        <button v-for="y in years" :key="y" type="button"
                class="year" :class="{ on: y === year }" @click="year = y">
          {{ y }} 年
        </button>
        <span class="spacer" />
        <el-button size="small" :disabled="!yearPeriods.length" @click="selectYearPeriods">
          全选本年度
        </el-button>
        <el-button size="small" :disabled="!selected.length" @click="selected = []">清空</el-button>
      </div>

      <!-- 12 个月铺满一屏：勾哪几个月要印，扫一眼就知道 -->
      <div class="months">
        <button v-for="p in yearPeriods" :key="p.id" type="button"
                class="month" :class="{ on: selected.includes(p.id) }"
                :aria-pressed="selected.includes(p.id)"
                @click="toggle(p.id)">
          <span class="m-top">
            <span class="m-code">{{ p.code }}</span>
            <el-icon v-if="selected.includes(p.id)" class="m-pick"><Check /></el-icon>
          </span>
          <span class="m-stat" :class="{ empty: !p.vouchers }">
            {{ p.vouchers ? `${p.vouchers} 张凭证` : '无凭证' }}
            <template v-if="p.invoice_pages">· {{ p.invoice_pages }} 张发票</template>
          </span>
          <span class="m-state" :class="p.locked ? 'ok' : 'idle'">
            <el-icon><component :is="p.locked ? Lock : Clock" /></el-icon>
            {{ p.locked ? '已结账' : '未结账' }}
          </span>
        </button>
        <p v-if="!yearPeriods.length" class="muted months-empty">这一年还没有会计期间</p>
      </div>

      <div class="legend muted">
        <span><i class="dot pick" />已勾选</span>
        <span><i class="dot ok" />已结账</span>
        <span><i class="dot idle" />未结账</span>
      </div>
    </div>

    <!-- 打印不直接出纸：先弹窗选模板和纸型、看预览，确认了才打 -->
    <PrintDialog
      v-model="printVisible"
      :book-id="store.bookId"
      :path="printPath"
      scope="VOUCHER"
      :params="printParams"
      :invoice-pages="printInvoicePages"
      title="批量打印记账凭证"
    />
  </div>
</template>

<script setup>
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Check, Clock, Lock } from '@element-plus/icons-vue'
import { useSessionStore } from '@/stores/session'
import { invoiceTotal, periodsOfYear, voucherTotal, yearsOfPeriods } from '@/utils/batchPrint'
import { templateMeta } from '@/api/print'

const store = useSessionStore()
const PrintDialog = defineAsyncComponent(() => import('@/components/PrintDialog.vue'))
let alive = true
onBeforeUnmount(() => {
  alive = false
})

/** 有会计期间的年度，从新到旧。 */
const years = computed(() => yearsOfPeriods(store.periods))
const year = ref(store.currentYear || 0)
watch(years, (list) => {
  if (!list.length || list.includes(year.value)) return
  year.value = list.includes(store.currentYear) ? store.currentYear : list[0]
}, { immediate: true })

/** 这一年的期间，按账套内的先后排。 */
const yearPeriods = computed(() => periodsOfYear(store.periods, year.value))

/** 勾选的期间 id。跨年度累加 —— 数量摆在页首，勾了什么一目了然。 */
const selected = ref([])
const voucherCount = computed(() => voucherTotal(store.periods, selected.value))
const invoiceCount = computed(() => invoiceTotal(store.periods, selected.value))

/** 单次最多带多少张发票页（后端下发；拿不到时按后端的同一个默认值兜底）。 */
const invoiceLimit = ref(200)
const overInvoiceLimit = computed(() =>
  invoiceCount.value > 0 && invoiceCount.value > invoiceLimit.value)

/**
 * 期间列表是 bootstrap 快照；发票导入、删凭证都不会刷新它。
 * 这一步没做，页首那个「会带 N 张发票」就可能是旧的 —— 拿旧数拦人比不拦更糟
 * （用户被挡住，却找不到是哪个月超的）。打开页面与真的去打印时各刷一次。
 */
async function refreshPeriods() {
  try { await store.loadPeriods() } catch { /* 拉不到就按手上这份算，打印时服务端还有一道闸 */ }
}

async function loadInvoiceLimit() {
  if (!alive) return
  const bookId = store.bookId
  try {
    const meta = await templateMeta(bookId)
    if (alive && store.bookId === bookId && Number(meta?.invoice_page_limit) > 0) {
      invoiceLimit.value = Number(meta.invoice_page_limit)
    }
  } catch { /* 拿不到就按 200 兜底 */ }
}

onMounted(() => {
  void refreshPeriods()
  void loadInvoiceLimit()
})

function toggle(id) {
  const at = selected.value.indexOf(id)
  if (at >= 0) selected.value.splice(at, 1)
  else selected.value.push(id)
}

function selectYearPeriods() {
  const ids = yearPeriods.value.map((p) => p.id)
  selected.value = [...new Set([...selected.value, ...ids])]
}

const printVisible = ref(false)
const opening = ref(false)
const printPath = computed(() => `/books/${store.bookId}/print/vouchers.html`)
/**
 * 打印范围在**点按钮的那一刻**定格（`printScope`），而不是一直跟着 `selected` 走：
 * `PrintDialog` 盯着 `params` 变就重画预览 —— 勾选在弹窗开着的时候变了，
 * 屏幕上预览的那几页与最后印出来的那叠就不是同一批了。
 */
const printScope = ref([])
/** 这次打印会带出的发票页数 —— 与范围一起在点按钮那一刻定格。 */
const printInvoicePages = ref(0)
const printParams = computed(() => ({ period_ids: printScope.value.join(',') }))

async function openPrint() {
  if (!alive || opening.value || !selected.value.length) return false
  const bookId = store.bookId
  const scope = [...selected.value]
  if (!bookId || !scope.length) return false
  opening.value = true
  try {
    // 先拉一次最新期间：发票数与凭证数都从这里来，拿旧的数拦人或放行都不对。
    await refreshPeriods()
    if (!alive || store.bookId !== bookId) return false
    printScope.value = scope
    printInvoicePages.value = invoiceTotal(store.periods, scope)
    printVisible.value = true
    return true
  } finally {
    opening.value = false
  }
}
</script>

<style scoped>
.head-left {
  display: flex;
  align-items: baseline;
  gap: 12px;
  flex-wrap: wrap;
}

/* ---- 年度切换 ---- */
.hint.bad { color: #d03050; font-weight: 600; }
.limit-warn {
  margin: 10px 0 0;
  padding: 8px 12px;
  border-radius: 6px;
  background: #fef0f0;
  color: #d03050;
  font-size: 13px;
  line-height: 1.6;
}
.years {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin: 14px 0 0;
}
.years .spacer { flex: 1; }

.year {
  appearance: none;
  font: inherit;
  cursor: pointer;
  padding: 6px 14px;
  border-radius: 999px;
  border: 1px solid var(--cwq-border);
  background: #fff;
  color: var(--cwq-text);
  font-variant-numeric: tabular-nums;
  transition: border-color .15s, background-color .15s, color .15s;
}
.year:hover { border-color: #c3cad6; }
.year:focus-visible { outline: 2px solid var(--cwq-primary); outline-offset: 1px; }
.year.on {
  border-color: var(--cwq-primary);
  background: #eef4ff;
  color: #1d4ed8;
  font-weight: 600;
}

/* ---- 月份宫格 ---- */
.months {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 14px;
  margin: 16px 0 4px;
}
@media (max-width: 1280px) { .months { grid-template-columns: repeat(3, 1fr); } }
@media (max-width: 720px)  { .months { grid-template-columns: repeat(2, 1fr); } }

.month {
  appearance: none;
  font: inherit;
  text-align: left;
  cursor: pointer;
  padding: 14px 16px;
  min-height: 104px;
  border-radius: 8px;
  border: 1px solid var(--cwq-border);
  background: #fff;
  display: flex;
  flex-direction: column;
  gap: 6px;
  justify-content: space-between;
  transition: border-color .15s, box-shadow .15s, background-color .15s;
}
.month:hover { border-color: #c3cad6; }
.month:focus-visible { outline: 2px solid var(--cwq-primary); outline-offset: 1px; }

.m-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.m-code {
  font-size: 16px;
  font-weight: 650;
  letter-spacing: -0.01em;
  font-variant-numeric: tabular-nums;
}
.m-pick { color: var(--cwq-primary); font-size: 16px; }
.m-stat { font-size: 13px; color: var(--cwq-text); font-variant-numeric: tabular-nums; }
.m-stat.empty { color: var(--cwq-muted); }

.m-state {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
.m-state.ok { color: #15803d; }
.m-state.idle { color: var(--cwq-muted); }

.month.on {
  border-color: var(--cwq-primary);
  background: #f4f8ff;
  box-shadow: 0 0 0 2px rgba(37, 99, 235, .16);
}

.months-empty { grid-column: 1 / -1; padding: 22px 0; text-align: center; }

/* ---- 图例：格子里出现的每种状态，这里都有一份 ---- */
.legend {
  display: flex;
  gap: 18px;
  flex-wrap: wrap;
  font-size: 12px;
  padding-top: 12px;
  margin-top: 12px;
  border-top: 1px solid var(--cwq-border);
}
.legend i {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  margin-right: 5px;
  vertical-align: middle;
}
.dot.pick { background: var(--cwq-primary); }
.dot.ok   { background: var(--cwq-ok); }
.dot.idle { background: #d5d8dd; }
</style>
