<template>
  <div class="page">
    <el-card shadow="never">
      <template #header>
        <div class="card-head">
          <span class="title">整理凭证</span>
          <span class="hint">
            重新编号前会先给出逐张对照表，确认后再落库。结转损益的凭证固定排在最后两个号。
          </span>
        </div>
      </template>

      <el-form :inline="true" class="toolbar">
        <el-form-item label="方式">
          <el-select v-model="strategy" :disabled="applying" style="width: 210px">
            <el-option label="按日期升序重排并编号" value="SORT_DATE" />
            <!-- 「按当前顺序」的前提是当前顺序本身就对。时序不对还照着当前顺序压紧号，
                 等于把乱的号段固化成整齐的乱 —— 这种月份不给选。
                 **体检没跑成功时也不给选**：那时根本不知道顺序对不对，
                 「不知道」不能当成「没问题」（审计 §3.27）。 -->
            <el-option label="按当前顺序重新编号" value="RENUM" :disabled="renumBlocked" />
          </el-select>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="loading" :disabled="loading || applying" @click="preview">
            <el-icon><Search /></el-icon>&nbsp;查看方案
          </el-button>
          <el-button
            type="success" :disabled="!plan || plan.total_changed === 0 || applying" :loading="applying"
            @click="apply"
          >
            <el-icon><Select /></el-icon>&nbsp;确认执行
          </el-button>
        </el-form-item>
      </el-form>

      <el-alert
        type="warning" :closable="false" show-icon class="mb"
        title="改号会让已经打印出来的纸质凭证与系统对不上。请确认改号方案后再执行。"
      />
      <!-- 体检**在途**：不是「没问题」，是「还不知道」。这一档下不能按当前顺序压号。 -->
      <el-alert
        v-if="checkState === 'loading'" type="info" :closable="false" show-icon class="mb"
        title="正在做「整理就绪」体检（断号与时序）…… 体检结果出来之前不能「按当前顺序重新编号」。"
      />
      <!-- 体检失败：不是「没问题」，是「不知道」。这一档下不能按当前顺序压号。 -->
      <el-alert
        v-if="checkFailed" type="warning" :closable="false" show-icon class="mb"
      >
        <template #title>
          <div class="alert-row">
            <span>「整理就绪」体检没跑成功，不知道这个月的凭证号和日期对不对得上。请先重试体检；在此之前不能「按当前顺序重新编号」。</span>
            <el-button size="small" type="warning" plain @click="loadCheck">重试体检</el-button>
          </div>
        </template>
      </el-alert>
      <el-alert
        v-if="hasOrderIssue" type="error" :closable="false" show-icon class="mb"
        :title="`${check.period} 有凭证号和日期对不上（${orderIssueText}），不能「按当前顺序重新编号」，请改用「按日期升序重排并编号」。整理好之前，这个月也不能记账、不能结账。`"
      />
    </el-card>

    <el-card v-if="plan" shadow="never" class="mt">
      <template #header>
        <div class="card-head">
          <span class="title">整理结果</span>
          <el-tag v-if="plan.total_changed" type="warning">将修改 {{ plan.total_changed }} 张凭证</el-tag>
          <el-tag v-else type="info">无需修改</el-tag>
        </div>
      </template>

      <div v-for="p in plan.periods" :key="p.period_id" class="period-block">
        <div class="period-head">
          <span class="pcode">{{ p.period }}</span>
          <el-tag v-if="p.gaps.length" type="danger" size="small">
            断号 {{ p.gaps.length }} 个：{{ p.gaps.join('、') }}
          </el-tag>
          <el-tag v-else type="success" size="small">号段连续</el-tag>
          <el-tag v-if="p.changed_count" type="warning" size="small">
            {{ p.changed_count }} 张需改号
          </el-tag>
        </div>

        <el-table
          :data="p.changes" size="small" border max-height="420" class="centered"
          :row-class-name="({ row }) => (row.changed ? 'row-changed' : '')"
        >
          <el-table-column label="原凭证号" width="110">
            <template #default="{ row }">
              <span class="mono">{{ row.old_no }}</span>
            </template>
          </el-table-column>
          <el-table-column label="新凭证号" width="110">
            <template #default="{ row }">
              <span :class="row.changed ? 'mono new-no' : 'muted'">{{ row.new_no }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="voucher_date" label="日期" width="110" />
          <el-table-column label="状态" width="90">
            <template #default="{ row }">
              <el-tag size="small" :type="row.status === 'POSTED' ? 'success' : 'info'">
                {{ row.status === 'POSTED' ? '已记账' : '未记账' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="来源" width="110">
            <template #default="{ row }">
              <span :class="row.source === 'CARRY_FORWARD' ? 'carry' : 'muted'">
                {{ sourceLabel(row.source) }}
              </span>
            </template>
          </el-table-column>
          <el-table-column label="变化" width="120">
            <template #default="{ row }">
              <el-tag v-if="row.changed" type="warning" size="small">改号</el-tag>
              <el-tag v-else-if="row.status === 'POSTED'" type="info" size="small">已记账·不改号</el-tag>
              <span v-else class="muted">不变</span>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </el-card>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Search, Select } from '@element-plus/icons-vue'
import * as voucherApi from '@/api/voucher'
import { useLatestLoad } from '@/composables/useLatestLoad'
import { useUrlConditions } from '@/composables/useUrlConditions'
import { useSessionStore } from '@/stores/session'

const store = useSessionStore()
let alive = true

onBeforeUnmount(() => {
  alive = false
})
/** 默认按日期升序：用户点开这个页面多半就是嫌现在的号跟日期对不上 */
const strategy = ref('SORT_DATE')

/**
 * 整理方式 ↔ URL。
 *
 * 标签栏不做 keep-alive：切走再切回来就是组件重建，条件只活在组件里的话，
 * 回来必然是默认值 —— 那就是「查询参数被重置」这个毛病。所以条件住进 URL，
 * 标签栏记的完整地址带着它，回来还是那一种整理方式。
 */
const { restore } = useUrlConditions({
  strategy: { ref: strategy, type: 'str', def: 'SORT_DATE' },
})
const plan = ref(null)
/** 当前方案对应的账套、期间和策略；确认执行时只能使用这一份上下文。 */
const planContext = ref(null)
const {
  run: runCheck,
  isStale: isCheckStale,
  invalidate: invalidateCheck,
} = useLatestLoad('voucher/organize-check')
const {
  loading,
  run: runPreview,
  isStale: isPreviewStale,
  invalidate: invalidatePreview,
} = useLatestLoad('voucher/organize-preview')
const applying = ref(false)
/** 当前范围的「整理就绪」体检：断号 + 时序。决定「按当前顺序重新编号」能不能用。 */
const check = ref(null)
/**
 * 体检**没跑成功**（上一次请求失败了）。
 *
 * 「不知道」不等于「没问题」：以前体检一失败 `check` 就被置成 null，
 * 于是 `outOfOrder` 变 false，「按当前顺序重新编号」被**放开** ——
 * 执行后号码被压紧但仍与日期错位，那个月从此「整理就绪」体检不过，
 * 不能自动记账、也不能结账，而纸质凭证与系统也对不上（审计 §3.27）。
 *
 * 所以体检失败是一个**独立的状态**：这一档下 RENUM 不给用，并且要说话。
 */
const checkFailed = ref(false)
/**
 * 体检**现在是什么状态**：'idle'（还没跑）| 'loading'（在途）| 'failed'（失败）| 'ok'（跑成了）。
 *
 * **只有 'ok' 才允许「按当前顺序重新编号」**（审计 N5）。
 *
 * 为什么不能只看 checkFailed：「体检失败」是一档，「体检还没跑 / 还在跑」
 * 是另一档 —— 后两档也是「不知道时序对不对」，而「不知道」不能当成
 * 「没问题」。以前这两档下 RENUM 是**可选的**，绕过的正是 §3.27 的核心不变量。
 *
 * 状态挂在 check.value.__state 上，而不是另立一个 ref：
 * loadCheck() 里能碰的变量越少越好（少一个就少一处「测的时候忘了喂」的坑）。
 */
const checkState = computed(() => check.value?.__state || 'idle')
/** 时序真的对不上（有凭证号和日期对不上）。 */
const hasOrderIssue = computed(() => (check.value?.time_out_of_order || []).length > 0)
/**
 * 「按当前顺序重新编号」能不能用：体检必须**跑成功过**，而且时序没问题。
 *
 * 名字沿用 outOfOrder，但语义是「这一档下不能按当前顺序压号」——
 * 「不知道」（idle / loading / failed）跟「知道不对」（时序错位）一样都不能压。
 */
const outOfOrder = computed(() => checkState.value !== 'ok' || hasOrderIssue.value)
const renumBlocked = computed(() => checkFailed.value || outOfOrder.value)
const orderIssueText = computed(() =>
  (check.value?.time_out_of_order || [])
    .slice(0, 3)
    .map((i) => `${i.prev_no}(${i.prev_date}) → ${i.voucher_no}(${i.voucher_date})`)
    .join('、'))

/** 「人工填制」比「手工」说清楚是谁记的：这张是人在账套里一笔一笔敲出来的 */
function sourceLabel(s) {
  return { MANUAL: '人工填制', IMPORT: '导入', CARRY_FORWARD: '结转损益' }[s] || s
}

/** 只整理顶栏那个期间。「整个账套」这个范围撤了：
 *  改号是会把已经打印出来的纸质凭证作废重印的操作，横跨十二个月一起改，
 *  没人会在看都没看全的时候点确认。范围还是由顶栏的年月决定。 */
function currentContext() {
  return { bookId: store.bookId, periodId: store.periodId, strategy: strategy.value }
}

function sameContext(context) {
  return context.bookId === store.bookId && context.periodId === store.periodId
}

function samePlanContext(context) {
  return sameContext(context) && context.strategy === strategy.value
}

function payload(context = currentContext()) {
  return { period_id: context.periodId, strategy: context.strategy }
}

/** 清掉当前方案，同时也作废还在路上的预览；旧结果不能再被点成新操作。 */
function clearPlan() {
  plan.value = null
  planContext.value = null
  invalidatePreview()
}

async function loadCheck() {
  if (!alive) return
  const context = currentContext()
  if (!context.bookId || !context.periodId) {
    invalidateCheck()
    check.value = null
    checkFailed.value = false
    return
  }
  // **在途也是一个状态**：这一档下 RENUM 不给用（审计 N5），
  // 页面上要看得见「体检还在跑」，不能让人以为已经查过了。
  check.value = { __state: 'loading' }
  checkFailed.value = false
  try {
    const result = await runCheck(() =>
      voucherApi.voucherPeriodCheck(context.bookId, context.periodId))
    if (!alive) return
    if (isCheckStale(result) || !sameContext(context)) return
    check.value = {
      __state: 'ok',
      ...result
    }
    checkFailed.value = false
  } catch {
    // 账套/期间已经换走时，旧请求失败不能给新范围贴上「体检失败」。
    if (!alive || !sameContext(context)) return
    // 失败**不等于**「没有时序问题」—— 见 checkFailed 的说明。
    check.value = { __state: 'failed' }
    checkFailed.value = true
  }
}

async function loadPlan(context, { announce = true } = {}) {
  if (!alive) return false
  const next = await runPreview(() =>
    voucherApi.organizePreview(context.bookId, payload(context)))
  if (!alive) return false
  if (isPreviewStale(next) || !samePlanContext(context)) return false
  plan.value = next
  planContext.value = context
  if (announce) {
    if (next.total_changed === 0 && next.total_gaps === 0) {
      ElMessage.success('号段连续，无需整理')
    } else if (next.total_gaps > 0 && next.total_changed === 0) {
      ElMessage.warning(`发现 ${next.total_gaps} 个断号`)
    }
  }
  return true
}

async function preview() {
  if (!alive) return
  // 体检没跑成功时，「按当前顺序重新编号」不能执行 ——
  // 选项虽然禁掉了，可 URL 里恢复出来的 strategy 可能已经是 RENUM。
  if (strategy.value === 'RENUM' && renumBlocked.value) {
    // 说得清**为什么**不给整理：还没跑 / 还在跑 / 跑失败了 / 时序真的不对。
    // 「不知道」和「知道不对」是两回事，但都不能压号（见 renumBlocked）。
    const st = check.value?.__state || 'idle'
    ElMessage.warning(st === 'failed'
      ? '体检没跑成功，不知道时序对不对，先重试体检再整理'
      : st === 'loading'
        ? '体检还在跑，等体检结果出来再整理'
        : st === 'idle'
          ? '还没做体检，不知道时序对不对，先等体检结果再整理'
          : '这个月的凭证号和日期对不上，请改用「按日期升序重排并编号」')
    clearPlan()
    return
  }
  const context = currentContext()
  if (!context.bookId || !context.periodId) {
    clearPlan()
    return
  }
  // 新方案返回前不能继续拿上一份方案执行；预览失败后也不该保留旧方案。
  clearPlan()
  await loadPlan(context)
}

// 打开页面先体检一次；换了期间/账套要重测 —— 上个月的结论不能拿来管这个月
onMounted(() => {
  // 整理方式从 URL 复原（标签栏切回来时带着它）
  restore()
  loadCheck()
})
watch(() => [store.bookId, store.periodId], () => {
  clearPlan()
  loadCheck()
})
watch(strategy, clearPlan)

async function apply() {
  if (!alive || applying.value) return
  const context = planContext.value ? { ...planContext.value } : null
  if (!context || !plan.value?.total_changed || !samePlanContext(context)) {
    clearPlan()
    return
  }
  applying.value = true
  try {
    try {
      await ElMessageBox.confirm(
        `将修改 ${plan.value.total_changed} 张凭证的编号。改号后已经打印的纸质凭证会与系统不一致，确定继续吗？`,
        '确认整理凭证',
        { type: 'warning', confirmButtonText: '确认改号', cancelButtonText: '再想想' }
      )
    } catch {
      return
    }
    if (!alive) return
    // 确认框打开期间切换账套、期间或策略，都不能把刚才看到的旧方案提交出去。
    if (!samePlanContext(context)) {
      clearPlan()
      return
    }
    const res = await voucherApi.organize(context.bookId, payload(context))
    if (!alive) return
    ElMessage.success(`已整理 ${res.total_changed} 张凭证`)
    if (planContext.value?.bookId === context.bookId
      && planContext.value?.periodId === context.periodId
      && planContext.value?.strategy === context.strategy) {
      clearPlan()
    }
    // 已成功落库的请求不能因页面上下文已经切走，再把结果带进新页面。
    if (!samePlanContext(context)) return
    // 整理落库后同步刷新顶部时序体检状态，避免旧的时序错乱红条继续挂在页面上。
    void loadCheck()
    try {
      await loadPlan(context)
    } catch {
      if (alive && samePlanContext(context)) {
        ElMessage.warning(`已整理 ${res.total_changed} 张凭证，但最新方案刷新失败，请重新查看方案`)
      }
    }
  } finally {
    applying.value = false
  }
}
</script>

<style scoped>
/* 「范围」撤了之后表单只剩一行，el-form-item 默认那 18px 下边距就在工具条底下
   单独留出一条空白带。表单已经是一行了，外边距换不来任何东西 */
:deep(.toolbar .el-form-item) { margin-bottom: 0; }
.mb { margin-bottom: 12px; }
.alert-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
:deep(.el-alert__content) { flex: 1; }

/* 对照表是要一行一行核的：表头和内容都居中，视线从中间过一遍就能读完一整行 */
:deep(.centered th .cell),
:deep(.centered td .cell) { text-align: center; }
.period-block { margin-bottom: 18px; }
.period-head { display: flex; align-items: center; gap: 10px; margin-bottom: 8px; }
.pcode { font-weight: 600; font-family: ui-monospace, monospace; }
.muted { color: #999; }
.new-no { color: var(--cwq-primary); font-weight: 600; }
/* 结转损益那几张：它们会被排到号段末尾，标出来才看得出「为什么它排在最后」 */
.carry { color: #b88230; font-weight: 600; }
.mono { font-family: ui-monospace, monospace; }
:deep(.row-changed) { background: #fdf6ec; }
</style>
