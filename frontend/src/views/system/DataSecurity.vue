<template>
  <div class="page">
    <div class="page-head">
      <h2 class="page-title">数据安全</h2>
      <span class="muted">各账套的数据先压缩再备份到阿里云 OSS，按天/周/月分级保留</span>
    </div>

    <!-- ── 一、能不能备：开关与 OSS 参数 ─────────────────────────── -->
    <div class="card">
      <el-form :model="form" label-width="142px" class="ds-form" :disabled="saving || loadingConfig">
        <el-form-item label="定时备份">
          <el-switch v-model="form.enabled" />
          <span class="muted form-hint">
            关掉之后下面这些参数照旧可用，只是每天定时跑的那一趟不再执行。
          </span>
        </el-form-item>

        <el-form-item label="备份范围">
          <el-switch v-model="form.include_system" />
          <span class="muted form-hint">
            除各账套外，另备一份系统数据（用户、系统参数、全局打印/报表基线）。
            账套授权随各账套的备份一起保存；只恢复系统数据的话，账号都在、授权不在。
          </span>
        </el-form-item>

        <el-form-item label="Endpoint">
          <el-input v-model="form.endpoint" placeholder="oss-cn-hangzhou.aliyuncs.com" />
          <span class="muted form-hint">
            写区域（<code>oss-cn-hangzhou.aliyuncs.com</code>）而不是裸的
            <code>xxx.oss.aliyuncs.com</code>，后者会解析到内网地址。带不带
            <code>https://</code> 都行。
          </span>
        </el-form-item>

        <el-form-item label="Bucket">
          <el-input v-model="form.bucket" placeholder="acct-backup" />
        </el-form-item>

        <el-form-item label="对象前缀">
          <el-input v-model="form.prefix" placeholder="acct-backup" />
          <span class="muted form-hint">
            备份对象放在 Bucket 下的这个前缀里，清理也只碰这一亩地。
          </span>
        </el-form-item>

        <el-form-item label="AccessKey ID">
          <el-input
            v-model="akIdInput" type="password" show-password autocomplete="off"
            :placeholder="form.access_key_id_set ? `已配置 ${form.access_key_id_hint}` : '粘贴 AccessKey ID'"
          />
          <span class="muted form-hint">
            与 Secret 作为一个凭据对，<b>只在写的时候存在</b>，之后读不出来，只能覆盖重填。
          </span>
        </el-form-item>

        <el-form-item label="AccessKey Secret">
          <el-input
            v-model="akSecretInput" type="password" show-password autocomplete="off"
            :placeholder="form.access_key_secret_set ? `已配置 ${form.access_key_secret_hint}` : '粘贴 AccessKey Secret'"
          />
          <el-button v-if="form.access_key_secret_set" link type="danger" :disabled="actionBusy"
                     @click="clearKey">清除</el-button>
          <span class="muted form-hint">
            建议用一个<b>只有上传与读取本前缀</b>权限的 AccessKey —— 备份不需要删除 Bucket 的权限。
          </span>
        </el-form-item>

        <el-form-item>
          <el-button type="primary" :loading="saving" :disabled="actionBusy" @click="save">保存</el-button>
          <el-button :loading="testing" :disabled="actionBusy" @click="testConnection">测试连接</el-button>
          <el-button type="success" :loading="running" :disabled="actionBusy" @click="runNow">立即备份一次</el-button>
        </el-form-item>
      </el-form>
    </div>

    <!-- ── 二、备多久：分级保留 ───────────────────────────────────── -->
    <div class="card">
      <h3 class="card-title">保留策略</h3>
      <p class="muted">
        每天备份一次、每周一次、每月一次；一份产物归到它够格的<b>最高那一档</b>，
        所以月初那次是永久档，不必再为同一天补一份 30 天后会被删掉的日备份。
      </p>
      <el-form :model="form" label-width="142px" class="ds-form keep-form" :disabled="saving || loadingConfig">
        <el-form-item label="天备份">
          <el-input-number v-model="form.keep_daily_days" :min="1" :max="3650" controls-position="right" style="width: 150px" />
          <span class="unit">天</span>
          <span class="muted form-hint">默认 30 天。</span>
        </el-form-item>
        <el-form-item label="周备份">
          <el-input-number v-model="form.keep_weekly_days" :min="1" :max="36500" controls-position="right" style="width: 150px" />
          <span class="unit">天</span>
          <span class="muted form-hint">默认 365 天（一年）。</span>
        </el-form-item>
        <el-form-item label="月备份">
          <el-input value="永久保留" disabled />
          <span class="muted form-hint">
            这一档不可改，也不接受任何清理 —— 代码里没有删它的分支，
            而不是靠一个写很大的天数兜着。
          </span>
        </el-form-item>
      </el-form>
    </div>

    <!-- ── 三、到底备没备上 ───────────────────────────────────────── -->
    <div class="card">
      <div class="card-head">
        <h3 class="card-title">备份记录</h3>
        <div class="card-actions">
          <el-radio-group v-model="scopeFilter" size="small">
            <el-radio-button label="all">全部</el-radio-button>
            <el-radio-button label="success">成功</el-radio-button>
            <el-radio-button label="failed">失败</el-radio-button>
          </el-radio-group>
          <el-button size="small" @click="loadRuns">刷新</el-button>
        </div>
      </div>

      <el-table :data="visibleRuns" border size="small" v-loading="loadingRuns" empty-text="还没有备份记录">
        <el-table-column label="完成时间" width="170">
          <template #default="{ row }">{{ fmtTime(row.finished_at || row.started_at) }}</template>
        </el-table-column>
        <el-table-column label="账套" min-width="180" prop="book_label">
          <template #default="{ row }">
            <el-tag v-if="row.scope === 'SYSTEM'" size="small" type="info">系统</el-tag>
            {{ row.book_label || '—' }}
          </template>
        </el-table-column>
        <el-table-column label="档位" width="90" align="center">
          <template #default="{ row }">
            <el-tag size="small" :type="TIER_TAG[row.tier]">{{ TIER_LABEL[row.tier] }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="结果" width="80" align="center">
          <template #default="{ row }">
            <el-tag size="small" :type="row.status === 'success' ? 'success' : 'danger'">
              {{ row.status === 'success' ? '成功' : '失败' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="行数" width="90" align="right" prop="row_count" />
        <el-table-column label="大小" width="100" align="right">
          <template #default="{ row }">{{ row.size_bytes ? fmtSize(row.size_bytes) : '—' }}</template>
        </el-table-column>
        <el-table-column label="OSS 对象" min-width="280">
          <template #default="{ row }">
            <code v-if="row.oss_key" class="oss-key">{{ row.oss_key }}</code>
            <span v-else class="muted">—</span>
          </template>
        </el-table-column>
        <el-table-column label="说明" min-width="240">
          <template #default="{ row }">
            <span :class="row.status === 'failed' ? 'err' : 'muted'">{{ row.message || '—' }}</span>
          </template>
        </el-table-column>
      </el-table>

      <p class="muted footnote">
        校验和（SHA256）随每条记录一起存着，可在需要时对下载回来的归档做校验。
        <el-button link type="primary" @click="showChecksums = !showChecksums">
          {{ showChecksums ? '收起校验和' : '查看校验和' }}
        </el-button>
      </p>
      <el-table v-if="showChecksums && visibleRuns.length" :data="visibleRuns" size="small" border class="hash-table">
        <el-table-column label="账套" min-width="160" prop="book_label" />
        <el-table-column label="SHA256" min-width="380">
          <template #default="{ row }"><code class="oss-key">{{ row.checksum || '—' }}</code></template>
        </el-table-column>
      </el-table>
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as api from '@/api/system'
import { formatDateTime } from '@/utils/datetime'

const TIER_LABEL = { daily: '天', weekly: '周', monthly: '月' }
const TIER_TAG = { daily: 'info', weekly: 'warning', monthly: 'success' }

let alive = true

const saving = ref(false)
const loadingConfig = ref(false)
const testing = ref(false)
const running = ref(false)
// 保存、测试、清除密钥和立即备份都作用于同一份配置或同一轮后台任务。
// 确认框或请求在途时再进来会重复写、并发测，甚至连点两次「立即备份」。
const actionBusy = ref(false)
const loadingRuns = ref(false)
const runs = ref([])
const scopeFilter = ref('all')
const showChecksums = ref(false)

// AccessKey 只往这两个变量里流，保存完立刻清空，不留在响应式状态里等着被人翻。
const akIdInput = ref('')
const akSecretInput = ref('')

const form = reactive({
  endpoint: '', bucket: '', prefix: 'acct-backup',
  access_key_id_set: false, access_key_id_hint: '',
  access_key_secret_set: false, access_key_secret_hint: '',
  enabled: true, include_system: true,
  keep_daily_days: 30, keep_weekly_days: 365,
})

const visibleRuns = computed(() =>
  scopeFilter.value === 'all' ? runs.value : runs.value.filter((r) => r.status === scopeFilter.value))

// **必须走 formatDateTime，不能自己截断。** 后端把每条连接的会话时区钉在 UTC
// （见 app/core/db.py），接口回来的时间串一律是 UTC。这里要是直接
// `replace('T',' ').slice(0,19)`，显示出来的时间会比实际早 8 小时 ——
// 而计划任务页走的是 formatDateTime（北京时间），于是同一个备份在两个页面上
// 对不上号：计划任务显示「2026-10-25 03:47」，本页显示「2026-10-24 19:47」，
// 看着就像「任务跑了却没产出记录」。
//
// 差的不只是 8 小时，还是**一天**：每日备份的 cron 是北京时间 03:47
// （= UTC 前一天 19:47），所以它在前一页显示 10-25，在本页显示 10-24。
// 照着「成功记录」上的时间去本页找，自然什么都找不到。
const fmtTime = (t) => formatDateTime(t)

function fmtSize(bytes) {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MiB`
}

function applySavedConfig(saved) {
  if (!saved) return
  Object.assign(form, saved)
  if (saved.keep_days) {
    form.keep_daily_days = saved.keep_days.daily
    form.keep_weekly_days = saved.keep_days.weekly
  }
}

async function loadConfig() {
  if (!alive || actionBusy.value) return false
  actionBusy.value = true
  loadingConfig.value = true
  try {
    const saved = await api.getBackupConfig()
    if (!alive) return false
    applySavedConfig(saved)
    return true
  } catch {
    return false
  } finally {
    loadingConfig.value = false
    actionBusy.value = false
  }
}

async function persistConfig() {
  if (!alive) return
  const payload = {
    endpoint: form.endpoint,
    bucket: form.bucket,
    prefix: form.prefix,
    enabled: form.enabled,
    include_system: form.include_system,
    keep_daily_days: form.keep_daily_days,
    keep_weekly_days: form.keep_weekly_days,
  }
  // 两个 AccessKey 留空就是「不改」。后端不接受「空串 = 清空」，
  // 所以这里空值干脆不往上传，天然不会误清已有凭据。
  if (akIdInput.value) payload.access_key_id = akIdInput.value
  if (akSecretInput.value) payload.access_key_secret = akSecretInput.value
  const saved = await api.saveBackupConfig(payload)
  if (!alive) return saved
  applySavedConfig(saved)
  akIdInput.value = ''
  akSecretInput.value = ''
  return saved
}

let runsSeq = 0
async function loadRuns(opts) {
  if (!alive) return false
  const silent = Boolean(opts?.silent)
  const mine = ++runsSeq
  if (!silent) loadingRuns.value = true
  try {
    const next = await api.getBackupRuns(100)
    if (!alive || mine !== runsSeq) return false
    runs.value = next
    return true
  } finally {
    if (mine === runsSeq && !silent) loadingRuns.value = false
  }
}

async function save() {
  if (!alive || actionBusy.value) return false
  actionBusy.value = true
  saving.value = true
  try {
    await persistConfig()
    if (!alive) return false
    ElMessage.success('数据安全配置已保存')
    return true
  } catch {
    return false
  } finally {
    saving.value = false
    actionBusy.value = false
  }
}

async function testConnection() {
  if (!alive || actionBusy.value) return
  actionBusy.value = true
  // 先把当前输入框里的内容存下去再测 —— 否则测的是磁盘上那份旧的，
  // 刚填完就点「测试」却因为用的是旧参数而失败，是最容易把人绕进去的一种。
  try {
    saving.value = true
    try {
      await persistConfig()
      if (!alive) return
      ElMessage.success('数据安全配置已保存')
    } catch {
      return
    } finally {
      saving.value = false
    }
    if (!alive) return
    testing.value = true
    try {
      const r = await api.testBackupConnection()
      if (!alive) return
      ElMessage.success(r.message || '连接正常')
    } catch {
      // 失败文案由全局拦截器给出，入口只负责释放状态。
    } finally {
      testing.value = false
    }
  } finally {
    actionBusy.value = false
  }
}

async function clearKey() {
  if (!alive || actionBusy.value) return
  actionBusy.value = true
  try {
    try {
      await ElMessageBox.confirm(
        '清除后备份会立刻失败（第二天才会被发现）。确定清除 AccessKey 吗？',
        '清除 AccessKey', { type: 'warning', confirmButtonText: '清除', cancelButtonText: '取消' },
      )
    } catch {
      return
    }
    if (!alive) return
    saving.value = true
    try {
      const saved = await api.saveBackupConfig({ clear_access_key: true })
      if (!alive) return
      applySavedConfig(saved)
      akIdInput.value = ''
      akSecretInput.value = ''
      ElMessage.success('AccessKey 已清除')
    } catch {
      // 失败文案由全局拦截器给出。
    } finally {
      saving.value = false
    }
  } finally {
    actionBusy.value = false
  }
}

async function runNow() {
  if (!alive || actionBusy.value) return
  actionBusy.value = true
  try {
    try {
      await ElMessageBox.confirm(
        '现在会为每个账套导出一份压缩快照并上传到 OSS，账套较多时需要几分钟。确定开始吗？',
        '立即备份', { type: 'info', confirmButtonText: '开始', cancelButtonText: '取消' },
      )
    } catch {
      return
    }
    if (!alive) return
    running.value = true
    try {
      const r = await api.triggerBackup()
      if (!alive) return
      ElMessage.success(r.message || '已开始')
      // 备份在后台跑，这张表就是它的进度。轮询几轮就收工 —— 页面开着也不会一直转。
      poll()
    } catch {
      // 失败文案由全局拦截器给出。
    } finally {
      running.value = false
    }
  } finally {
    actionBusy.value = false
  }
}

let timer = null
let pollGeneration = 0
function stopPolling() {
  pollGeneration += 1
  if (timer !== null) {
    clearInterval(timer)
    timer = null
  }
}

function poll() {
  stopPolling()
  const mine = pollGeneration
  let tries = 0
  let inFlight = false
  timer = setInterval(async () => {
    if (inFlight) return
    inFlight = true
    try {
      tries += 1
      // 后台轮询静默更新记录表，避免每 3 秒闪白遮罩打断查看或复制 OSS 路径。
      await loadRuns({ silent: true })
    } catch {
      // 单次轮询失败不终止后续重试，页面仍可手动刷新。
    } finally {
      inFlight = false
    }
    // 最多轮询 40 次（每次 3 秒）。旧轮次即使还有请求在途，也不能停掉新轮次。
    if (mine === pollGeneration && tries >= 40) stopPolling()
  }, 3000)
}

onMounted(() => { void loadConfig(); loadRuns() })
onBeforeUnmount(() => {
  alive = false
  stopPolling()
})
</script>

<style scoped>
.ds-form { max-width: 760px; }
.keep-form { margin-top: 12px; }
.form-hint { margin-left: 12px; font-size: 12px; }
.unit { margin-left: 6px; font-size: 13px; color: #64748b; }
.card-title { margin: 0 0 6px; font-size: 15px; }
.card-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px; }
.card-head .card-title { margin: 0; }
.card-actions { display: flex; gap: 10px; align-items: center; }
.oss-key { font-size: 12px; color: #475569; word-break: break-all; }
.err { color: #dc2626; font-size: 12px; }
.footnote { margin-top: 10px; font-size: 12px; }
.hash-table { margin-top: 8px; }
</style>
