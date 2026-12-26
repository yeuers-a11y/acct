<template>
  <!-- 计划任务：系统自带的到点作业（每日备份、每月结转），管理员在这里看。 -->
  <div class="page">
    <div class="heading">
      <div><h2>计划任务</h2><p>到点自动执行的系统作业：现在开还是关、下次什么时候跑、上次跑成了什么样。</p></div>
      <div class="tools"><el-button :loading="refreshing" :disabled="refreshing" @click="refresh">刷新</el-button></div>
    </div>

    <h3 class="section">任务清单</h3>
    <el-table v-loading="loading" :data="tasks" row-key="task_key" class="task-table" empty-text="暂无计划任务">
      <el-table-column label="任务" min-width="235">
        <template #default="{ row }">
          <strong>{{ row.task_name }}</strong>
          <div class="task-key" :title="row.task_key">{{ row.task_key }}</div>
        </template>
      </el-table-column>
      <el-table-column label="执行计划" min-width="190">
        <template #default="{ row }">
          <span>{{ scheduleText(row.schedule) }}</span>
          <div v-if="zoneOf(row.schedule)" class="muted">时区 {{ zoneOf(row.schedule) }}</div>
        </template>
      </el-table-column>
      <el-table-column label="下次执行" width="150">
        <template #default="{ row }">{{ timeText(row.next_run_at) }}<div class="muted">{{ row.enabled ? '' : '已停用，不会执行' }}</div></template>
      </el-table-column>
      <el-table-column label="上次执行" width="150">
        <template #default="{ row }">{{ timeText(row.last_run_at) }}</template>
      </el-table-column>
    </el-table>

    <h3 class="section">执行记录</h3>
    <p class="muted lead">最近 {{ runs.length }} 条，按开始时间倒序。</p>
    <!-- 已有记录时定时轮询静默更新，不再反复拉起全表 loading 遮罩打断阅读。 -->
    <el-table v-loading="runsLoading && !runs.length" :data="runs" row-key="run_id" empty-text="还没有执行记录">
      <el-table-column label="任务" min-width="235">
        <template #default="{ row }"><strong>{{ taskNameOf(row.task_key) }}</strong><div class="task-key" :title="row.task_key">{{ row.task_key }}</div></template>
      </el-table-column>
      <el-table-column label="结果" width="110">
        <template #default="{ row }"><el-tag :type="statusTagType(row.status)" effect="plain">{{ statusLabel(row.status) }}</el-tag></template>
      </el-table-column>
      <el-table-column label="计划时间" width="150"><template #default="{ row }">{{ timeText(row.scheduled_for) }}</template></el-table-column>
      <el-table-column label="开始 / 结束" width="160">
        <template #default="{ row }">{{ timeText(row.started_at) }}<div class="muted">{{ timeText(row.finished_at) }} · 用时 {{ durationText(row) }}</div></template>
      </el-table-column>
      <el-table-column label="说明" min-width="200">
        <template #default="{ row }"><span>{{ row.message || '—' }}</span><div v-if="row.error_code" class="error-code">{{ row.error_code }}</div></template>
      </el-table-column>
    </el-table>
  </div>
</template>

<script setup>
import { ref, onMounted, onUnmounted } from 'vue'
import * as api from '@/api/system'
import { dateTimeMs, formatDateTime, formatDurationMs } from '@/utils/datetime'

const tasks = ref([]), runs = ref([])
const loading = ref(false), runsLoading = ref(false)
const refreshing = ref(false)
let tasksSeq = 0
let runsSeq = 0
let alive = true

const WEEK = { 0: '日', 1: '一', 2: '二', 3: '三', 4: '四', 5: '五', 6: '六', 7: '日' }

const STATUS_LABELS = { SUCCESS: '成功', FAILED: '失败', SKIPPED: '已跳过', RUNNING: '执行中' }
// 未知状态原样显示，不崩也不猜。
const statusLabel = value => STATUS_LABELS[value] || value || '—'
const statusTagType = value => (value === 'SUCCESS' ? 'success' : value === 'FAILED' ? 'danger' : value === 'RUNNING' ? 'warning' : 'info')

// ------------------------------------------------------------------
// 执行计划的中文化
//
// 后端只给结构化字段（cron 五段或 interval 分钟数），页面上要给人看。
// **任何一步认不出来就退回原始 JSON**：这里宁可丑，也不能抛异常把整页带崩。
// ------------------------------------------------------------------
const pad2 = n => String(n).padStart(2, '0')

function weekText(field) {
  return field.split(',').map(part => {
    if (WEEK[part] != null) return `周${WEEK[part]}`
    const range = part.match(/^([0-7])-([0-7])$/)
    if (range) return `周${WEEK[range[1]]}至周${WEEK[range[2]]}`
    const step = part.match(/^\*\/([1-9]\d*)$/)
    if (step) return `每 ${step[1]} 天`
    return null
  }).join('、') || null
}

function dayText(day, month, week) {
  const bits = []
  if (month !== '*') bits.push(`每年 ${month} 月`)
  if (day !== '*') bits.push(`每月 ${day} 号`)
  const w = week === '*' ? null : weekText(week)
  if (w) bits.push(w)
  return bits.join('，') || null
}

/** cron 五段 → 中文短语。认不出返回 null，由调用方降级。 */
function cronText(expression) {
  const parts = String(expression ?? '').trim().split(/\s+/)
  if (parts.length !== 5) return null
  const [minute, hour, day, month, week] = parts
  let when
  if (minute === '*' && hour === '*') when = '每分钟'
  else if (hour === '*') {
    const step = minute.match(/^\*\/([1-9]\d*)$/)
    when = step ? `每 ${step[1]} 分钟` : `每小时第 ${minute} 分钟`
  } else if (/^\d{1,2}$/.test(hour) && /^\d{1,2}$/.test(minute)) {
    const hm = `${pad2(hour)}:${pad2(minute)}`
    when = `每天 ${hm}`
  } else if (/^\d{1,2}-\d{1,2}$/.test(hour) && /^\d{1,2}$/.test(minute)) {
    const [from, to] = hour.split('-')
    when = `每天 ${pad2(from)}:${pad2(minute)} 至 ${pad2(to)}:${pad2(minute)}`
  } else return null
  const days = dayText(day, month, week)
  return days ? `${when}，${days}` : when
}

function scheduleText(schedule) {
  const fallback = () => (schedule == null ? '未登记' : JSON.stringify(schedule))
  if (!schedule || typeof schedule !== 'object') return fallback()
  if (schedule.type === 'cron') return cronText(schedule.expression) || fallback()
  if (schedule.type === 'interval') {
    const m = Number(schedule.minutes)
    return Number.isFinite(m) && m > 0 ? `每 ${m} 分钟` : fallback()
  }
  return fallback()
}

const zoneOf = schedule => (schedule && typeof schedule === 'object' ? schedule.timezone || '' : '')

// ------------------------------------------------------------------
// 时间
// ------------------------------------------------------------------
// 固定显示北京时间，不用 toLocaleString：后者按浏览器时区转换，
// 换个设备打开，同一次执行会显示成另一个时间。
function timeText(iso) {
  return iso ? formatDateTime(iso) : '—'
}

function durationText(row) {
  if (!row?.finished_at || !row?.started_at) return '—'
  const started = dateTimeMs(row.started_at)
  const finished = dateTimeMs(row.finished_at)
  return started === null || finished === null ? '—' : formatDurationMs(finished - started)
}

const taskNameOf = key => String(key || '').split(':').pop() || key || '—'

async function loadTasks() {
  if (!alive || loading.value) return false
  const seq = ++tasksSeq
  loading.value = true
  try {
    const data = await api.schedulerTasks()
    if (!alive || seq !== tasksSeq) return false
    tasks.value = data
    return true
  } catch {
    /* 具体错误由拦截器提示 */
    return false
  }
  finally { if (alive && seq === tasksSeq) loading.value = false }
}

async function loadRuns(force = false) {
  if (!alive || (runsLoading.value && !force)) return false
  const seq = ++runsSeq
  runsLoading.value = true
  try {
    const data = await api.schedulerRuns(50)
    if (!alive || seq !== runsSeq) return false
    runs.value = data
    return true
  } catch {
    /* 具体错误由拦截器提示 */
    return false
  }
  finally { if (alive && seq === runsSeq) runsLoading.value = false }
}

async function refresh() {
  if (!alive || refreshing.value) return false
  refreshing.value = true
  try {
    const [tasksOk, runsOk] = await Promise.all([loadTasks(), loadRuns(true)])
    if (!alive) return false
    return tasksOk && runsOk
  } finally {
    if (alive) refreshing.value = false
  }
}

let timer
onMounted(() => {
  void refresh()
  // 执行记录跟着时间往前走，定时补一次。
  timer = setInterval(() => {
    if (!alive) return
    void loadRuns()
  }, 20000)
})
onUnmounted(() => {
  alive = false
  clearInterval(timer)
  tasksSeq += 1
  runsSeq += 1
})
</script>

<style scoped>
.heading { display: flex; justify-content: space-between; align-items: center; gap: 20px; margin-bottom: 18px; flex-wrap: wrap; }
h2 { margin: 0 0 8px; } p { color: var(--el-text-color-secondary); line-height: 1.7; }
.tools { display: flex; gap: 8px; flex-wrap: wrap; }
.section { margin: 24px 0 10px; font-size: 15px; } .lead { margin: 0 0 12px; }
.task-table { margin-bottom: 4px; }
.muted, .task-key { color: var(--el-text-color-secondary); font-size: 12px; margin-top: 5px; }
.task-key, .error-code { font-family: ui-monospace, monospace; }
.error-code { color: var(--el-color-danger); font-size: 12px; margin-top: 5px; }
</style>
