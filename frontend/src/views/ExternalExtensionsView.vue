<template>
  <div class="page external-page">
    <div class="page-head">
      <div>
        <h2 class="page-title">外部拓展</h2>
        <p class="page-subtitle">供外部 AI agent 连接财务数据的只读 MCP 密钥</p>
      </div>
      <div class="actions">
        <el-button text :loading="loadingTokens" @click="loadTokens">刷新</el-button>
        <el-button type="primary" @click="openCreate">生成密钥</el-button>
      </div>
    </div>

    <div class="card key-card">
      <!-- 读失败**不能**渲染成「还没有 MCP 密钥」：那会让管理员以为密钥丢了，
           再生成一把，而旧的那把仍在生效。保留上次数据，并在卡片顶上明说失败。 -->
      <el-alert v-if="loadError" type="error" :closable="false" show-icon class="mb"
                :title="`密钥列表加载失败：${loadError}。请检查网络后重试。`" />
      <el-table v-if="tokenRows.length" :data="tokenRows" size="default" class="token-table">
        <el-table-column prop="name" label="用途" width="180" show-overflow-tooltip />
        <!-- 提案能力：**每枚密钥各自一个开关**，与服务端总开关是两件事。
             开关默认关闭；改它必须复核当前密码（后端记账失败次数）。 -->
        <el-table-column label="提案能力" width="150">
          <template #default="{ row }">
            <div v-if="proposalsEnabled" class="perm-cell">
              <el-switch
                :model-value="!!row.can_propose_changes"
                :disabled="!canToggle(row) || permSaving"
                inline-prompt
                active-text="可提案"
                inactive-text="只读"
                @change="(value) => askPermission(row, value)"
              />
              <span v-if="!canToggle(row)" class="muted perm-note">已停用/宽限期，不能提案</span>
            </div>
            <span v-else class="muted">服务端未开启</span>
          </template>
        </el-table-column>
        <el-table-column label="最后使用" min-width="260">
          <template #default="{ row }">
            <span v-if="row.last_used_at" class="time-cell">
              {{ formatDateTime(row.last_used_at) }}
            </span>
            <span v-else class="muted">从未使用</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="64" align="right">
          <template #default="{ row }">
            <el-button link type="danger" @click="deleteOne(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>

      <el-empty v-else-if="!loadError" description="还没有 MCP 密钥" :image-size="64" />
    </div>

    <!-- ------------------------------------------------ 本人待审的 AI 提案 -->
    <!-- 入口在这里而不是只在聊天记录里的链接上：链接会丢、响应会超时。
         列表按**本人有写权限的全部账套**取，不受顶栏当前账套影响 ——
         否则切到另一本账就再也看不到那本账的待审提案了。 -->
    <div class="card proposal-card">
      <div class="card-head">
        <span class="title">待审核的 AI 提案</span>
        <span class="hint">AI 只能提提案；只有你本人登录后确认才会真正写账。</span>
        <span class="spacer" />
        <el-button text :loading="loadingProposals" @click="loadProposals()">刷新</el-button>
      </div>

      <!-- 说明条只挂在失败态上（这一页的既有规矩）；「服务端没开」「没有提案」
           都走空态，不摆常驻提示条。部分账套失败时**仍然显示已取到的表**，
           错误条独立挂在表上方 —— 不能把失败伪装成「没有提案」。 -->
      <div v-if="proposalError" class="proposal-error" role="alert">{{ proposalError }}</div>

      <el-table v-if="proposals.length" :data="proposals" size="default" class="proposal-table">
        <el-table-column prop="book_name" label="账套" min-width="140" show-overflow-tooltip />
        <el-table-column prop="period_code" label="期间" width="100" />
        <el-table-column prop="token_name" label="来源密钥" min-width="130" show-overflow-tooltip />
        <el-table-column label="提案状态" width="110">
          <template #default="{ row }">
            <el-tag :type="proposalStatusTag(row.status)" size="small" effect="light">
              {{ proposalStatusText(row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="创建时间" width="160">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="有效期至" width="160">
          <template #default="{ row }">{{ formatDateTime(row.expires_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="90" align="right">
          <template #default="{ row }">
            <router-link :to="reviewLink(row)">{{ String(row.status || '').toUpperCase() === 'PENDING' ? '去审核' : '查看' }}</router-link>
          </template>
        </el-table-column>
      </el-table>

      <el-empty v-else-if="!proposalsEnabled" description="服务端未开启 AI 受控写入，提案入口暂不可用"
                :image-size="64" />
      <!-- 失败时不渲染「没有待审核的提案」这句假话：红条已经说明失败了。 -->
      <el-empty v-else-if="!proposalError" description="没有待审核的提案" :image-size="64" />
    </div>

    <el-dialog v-model="createVisible" title="生成 MCP 密钥" width="460px">
      <el-form :model="mcpForm" label-width="88px">
        <el-form-item label="用途">
          <el-input
            v-model="mcpForm.name"
            maxlength="64"
          />
        </el-form-item>
        <el-form-item label="当前密码">
          <el-input
            v-model="mcpForm.current_password"
            type="password"
            show-password
            autocomplete="current-password"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createVisible = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="createToken">生成</el-button>
      </template>
    </el-dialog>

    <!-- 提案能力开关要复核当前密码：能力位是**新增的写权限**（AI 可以替你起草
         修改），与生成密钥同一道关；失败计数由后端持久化。 -->
    <el-dialog v-model="permVisible" title="修改提案能力" width="460px" :close-on-click-modal="false">
      <p class="perm-text">
        密钥「{{ permTarget.name }}」：{{ permTarget.enabled
          ? '开启后，使用这枚密钥的 AI 可以提交修改提案（仍必须由你本人在网页确认才会写账）。'
          : '关闭后，这枚密钥恢复为只读，不能再提交提案；已提交的待审提案也不能再执行。' }}
      </p>
      <el-input
        v-model="permPassword"
        type="password"
        show-password
        autocomplete="current-password"
        placeholder="当前密码"
        @keyup.enter="savePermission"
      />
      <template #footer>
        <el-button :disabled="permSaving" @click="permVisible = false">取消</el-button>
        <el-button type="primary" :loading="permSaving" :disabled="!permPassword" @click="savePermission">
          {{ permTarget.enabled ? '开启提案能力' : '关闭提案能力' }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="plainVisible"
      title="密钥已生成"
      width="640px"
      :close-on-click-modal="false"
    >
      <el-input :model-value="plainToken" readonly class="plain-input">
        <template #append>
          <el-button @click="copyToken">复制</el-button>
        </template>
      </el-input>
      <p class="plain-note">
        这是唯一一次显示完整密钥。关掉之后找不回来 —— 服务器上只存着它的摘要。
      </p>
      <div class="prompt-head">
        <span class="prompt-title">配置提示词</span>
        <el-button type="primary" plain @click="copyAgentPrompt">复制提示词</el-button>
      </div>
      <el-input
        :model-value="agentPrompt"
        type="textarea"
        :rows="10"
        readonly
        class="prompt-input"
      />
      <p class="plain-note">
        把这段提示词发给你的 AI agent，它会按当前的 MCP 地址和密钥完成配置。
      </p>
      <template #footer>
        <el-button type="primary" @click="plainVisible = false">我已保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as mcpApi from '@/api/mcp'
import { listProposals } from '@/api/mcpProposals'
import { useLatestLoad } from '@/composables/useLatestLoad'
import { onBookChanged } from '@/utils/bookChangeBroadcast'
import { toApiUrl } from '@/config'
import { useSessionStore } from '@/stores/session'
import { canToggleProposalPermission as canToggle, normalizeTokenList } from '@/utils/mcpTokenList'
import { proposalStatusTag, proposalStatusText } from '@/utils/proposalStatus'
import { formatDateTime } from '@/utils/datetime'
import { isWritableRole } from '@/utils/roles'

const store = useSessionStore()

const mcpTokens = ref([])
const loadingTokens = ref(false)
/** 最近一次加载失败的说明（空串 = 没失败）。失败与「空列表」必须区分开。 */
const loadError = ref('')
const createVisible = ref(false)
const creating = ref(false)
const plainVisible = ref(false)
const plainToken = ref('')
const agentPrompt = ref('')
const mcpForm = reactive({ name: '', current_password: '' })

/** 本人待审提案（按有写权限的全部账套合并）。 */
const proposals = ref([])
/** 失败说明（空串 = 没失败）。失败的账套由它点名，卡片顶上单独显示。 */
const proposalError = ref('')
/** 只认最新一趟：切账套/快速连点前台刷新时，旧回执不许覆盖新结果。 */
const { loading: loadingProposals, run: runProposals, isStale: proposalsStale } =
  useLatestLoad('mcp/proposals')

/** 提案能力开关的密码复核弹窗。 */
const permVisible = ref(false)
const permSaving = ref(false)
const permPassword = ref('')
const permTarget = reactive({ id: 0, name: '', enabled: false })

async function loadTokens() {
  loadingTokens.value = true
  try {
    mcpTokens.value = await mcpApi.listMyTokens()
    loadError.value = ''
  } catch (e) {
    // 拦截器已经弹过红字；这里保留旧列表并留下可长久阅读的失败态，
    // **不清空** mcpTokens —— 清空就等于告诉用户「你一把密钥都没有」。
    loadError.value = e?.response?.data?.detail || e?.message || '加载失败'
  } finally {
    loadingTokens.value = false
  }
}

/**
 * 列表回执的两种形状（老形状是数组）在 `utils/mcpTokenList.js` 里归一，
 * 这里只做取值 —— 页面与测试看的是同一份规则。
 */
const tokenRows = computed(() => normalizeTokenList(mcpTokens.value).items)
/** 服务端总开关（mcp_write_proposals_enabled）；关着时提案相关的入口一律不可用。 */
const proposalsEnabled = computed(() => normalizeTokenList(mcpTokens.value).proposalsEnabled)

/** 本人有**写**权限的账套 —— 提案只可能出现在这些账套里。 */
const writableBooks = computed(() => (store.books || []).filter((b) => isWritableRole(b.role)))

/**
 * 按账套合并当前有写权限的账套。
 *
 * **失败不清空**：某本账这趟没取到，就保留它上次成功加载的行（其它账套照常
 * 更新），并在表上方点名是哪本账失败 —— 一次网络抖动不能让已审/待审的提案
 * 看起来凭空消失。并发那几趟由 useLatestLoad 的换代守卫兜住：只有最新一趟
 * 的回执能写状态，晚到的旧账套结果直接丢掉。
 */
async function loadProposals(options = {}) {
  const silent = Boolean(options?.silent)
  const books = proposalsEnabled.value ? writableBooks.value : []
  const settled = await runProposals(
    () => Promise.allSettled(books.map((book) => listProposals(book.id))),
    { silent },
  )
  if (proposalsStale(settled)) return

  // 按账套留一份旧结果：失败时只回填**这本账**的，不拿别本账的顶替。
  const priorByBook = new Map()
  for (const row of proposals.value) {
    const bookId = Number(row.book_id) || 0
    if (!bookId) continue
    if (!priorByBook.has(bookId)) priorByBook.set(bookId, [])
    priorByBook.get(bookId).push(row)
  }

  const items = []
  const failures = []
  settled.forEach((result, index) => {
    const book = books[index]
    if (result.status === 'fulfilled') {
      const payload = result.value
      const rows = Array.isArray(payload) ? payload : (payload?.items || [])
      for (const row of rows) {
        // 列表里即便没带账套，也按「从哪本账问出来的」补上 —— 链接要它定位。
        items.push({ ...row, book_id: row.book_id ?? book.id })
      }
      return
    }
    items.push(...(priorByBook.get(Number(book.id)) || []))
    failures.push({
      book: book.name || `#${book.id}`,
      message: result.reason?.response?.data?.detail
        || result.reason?.message || '加载失败',
    })
  })
  items.sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || '')))
  proposals.value = items
  proposalError.value = failures.length
    ? `待审提案${failures.length < books.length ? '部分' : ''}加载失败：`
      + failures.map(({ book, message }) => `${book}（${message}）`).join('、')
      + (failures.length < books.length ? '。其余账套的提案照常显示。' : '。')
    : ''
}

// 账套列表（登录后/切换后）或总开关到位时，待审列表跟着取；
// 不等顶栏的当前账套 —— 目标账套由每条提案自己带着。
const proposalsScopeKey = computed(() => writableBooks.value.map((b) => b.id).join(','))
watch([proposalsEnabled, proposalsScopeKey], () => { void loadProposals() })

const PROPOSALS_POLL_MS = 30000
let proposalsTimer = null
let stopBookChange = null
let lastForegroundRefresh = 0

/** 后台重取：不亮 loading、不挡用户已经落在表格上的点击。 */
function refreshProposalsQuietly() {
  if (!proposalsEnabled.value || !writableBooks.value.length) return
  void loadProposals({ silent: true })
}

/** 切回前台重取一次；focus 与 visibilitychange 会前后脚各来一次，按时间窗去重。 */
function onProposalForeground() {
  const now = Date.now()
  if (now - lastForegroundRefresh < 1000) return
  lastForegroundRefresh = now
  refreshProposalsQuietly()
}

function onProposalVisibility() {
  if (!document.hidden) onProposalForeground()
}

function askPermission(token, enabled) {
  if (!proposalsEnabled.value || !canToggle(token)) return
  permTarget.id = token.id
  permTarget.name = token.name
  permTarget.enabled = Boolean(enabled)
  permPassword.value = ''
  permVisible.value = true
}

async function savePermission() {
  if (!permPassword.value) return ElMessage.warning('请输入当前密码')
  permSaving.value = true
  try {
    await mcpApi.setTokenProposalPermission(permTarget.id, {
      enabled: permTarget.enabled,
      password: permPassword.value,
    })
    permVisible.value = false
    ElMessage.success(permTarget.enabled
      ? '已开启：这枚密钥可以提出修改提案'
      : '已关闭：这枚密钥恢复为只读')
    await loadTokens()
  } catch (e) {
    // 文案由拦截器统一发；留在弹窗里方便改密码重试
  } finally {
    permSaving.value = false
    permPassword.value = ''
  }
}

function reviewLink(row) {
  return `/mcp-review/${row.id}?book_id=${row.book_id}`
}

function openCreate() {
  mcpForm.name = ''
  mcpForm.current_password = ''
  createVisible.value = true
}

async function createToken() {
  const name = (mcpForm.name || '').trim()
  if (!name) {
    ElMessage.error('请填写密钥用途')
    return
  }
  creating.value = true
  try {
    const data = await mcpApi.createMyToken({
      name,
      current_password: mcpForm.current_password,
    })
    createVisible.value = false
    plainToken.value = data.token
    agentPrompt.value = configurePrompt(data.token)
    plainVisible.value = true
    await loadTokens()
  } catch (e) {
    // 失败留在生成框，方便修正当前密码后重试。
  } finally {
    creating.value = false
  }
}

async function copyText(value, successText) {
  try {
    await navigator.clipboard.writeText(value)
    ElMessage.success(successText)
  } catch (e) {
    ElMessage.warning('复制不了，请手动选中上面的内容复制')
  }
}

const copyToken = () => copyText(plainToken.value, '已复制密钥')
const copyAgentPrompt = () => copyText(agentPrompt.value, '已复制配置提示词')

function configurePrompt(token) {
  const endpoint = new URL(toApiUrl('/api/mcp'), window.location.origin).href
  return `请帮我把这个加入到你当前的 MCP 配置：

- 名称：finance-data
- 传输方式：Streamable HTTP
- URL：${endpoint}
- 请求头：Authorization: Bearer ${token}`
}

async function deleteOne(row) {
  try {
    await ElMessageBox.confirm(
      `删除「${row.name}」之后，用它的 agent 立刻就连不上了，这一条记录也找不回来。确定删除吗？`,
      '删除 MCP 密钥',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch (e) {
    return
  }
  try {
    await mcpApi.deleteMyToken(row.id)
    ElMessage.success('已删除')
    await loadTokens()
  } catch (e) {
    // 文案由拦截器统一发。
  }
}

onMounted(() => {
  void loadTokens()
  window.addEventListener('focus', onProposalForeground)
  document.addEventListener('visibilitychange', onProposalVisibility)
  // 服务端新提案不会顶业务数据版本（useDataVersionWatch 碰不到），列表自己
  // 轻量补一问；文档不可见时不发请求。
  proposalsTimer = setInterval(() => {
    if (!document.hidden) refreshProposalsQuietly()
  }, PROPOSALS_POLL_MS)
  // Node 里的定时器会把进程钉住；浏览器没有这个方法。
  proposalsTimer?.unref?.()
  // 同一浏览器其它标签页确认/驳回提案或写账：本页是跨账套合并，任何一本
  // 有写权限的账套变了都要重取。直接订广播 —— 壳层那条 EXTERNAL_CHANGE_EVENT
  // 只派给顶栏当前账套，而提案列表不只含当前账套。
  stopBookChange = onBookChanged((payload) => {
    const changed = Number(payload?.bookId) || 0
    if (!changed) return
    if (!writableBooks.value.some((book) => Number(book.id) === changed)) return
    refreshProposalsQuietly()
  })
})

onUnmounted(() => {
  if (proposalsTimer) clearInterval(proposalsTimer)
  proposalsTimer = null
  stopBookChange?.()
  stopBookChange = null
  window.removeEventListener('focus', onProposalForeground)
  document.removeEventListener('visibilitychange', onProposalVisibility)
})
</script>

<style scoped>
.external-page { max-width: 840px; margin: 0 auto; }
.page-head { align-items: flex-start; margin-bottom: 16px; }
.page-subtitle { margin: 5px 0 0; color: var(--cwq-muted); font-size: 13px; }
.actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.actions :deep(.el-button + .el-button) { margin-left: 0; }
.key-card { padding: 4px 22px; border-radius: 8px; box-shadow: 0 1px 4px rgba(30, 48, 80, .04); }
.token-table :deep(.el-table__cell) { padding: 12px 0; }
.time-cell { white-space: nowrap; }
.plain-input { margin-bottom: 10px; }
.plain-note { margin: 0; font-size: 13px; color: #64748b; line-height: 1.6; }
.prompt-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin: 16px 0 8px; }
.prompt-title { font-size: 14px; font-weight: 600; }
.prompt-input { margin-bottom: 8px; }

/* ---- 提案能力开关 / 待审提案 ------------------------------------------ */
.proposal-card { margin-top: 16px; padding: 14px 22px 6px; border-radius: 8px; box-shadow: 0 1px 4px rgba(30, 48, 80, .04); }
.proposal-card .card-head { width: 100%; }
.proposal-card .spacer { flex: 1; }
.proposal-card .hint { flex: 1 1 280px; }
.perm-cell { display: flex; flex-direction: column; gap: 2px; }
.perm-note { font-size: 11px; line-height: 1.4; }
.perm-text { margin: 0 0 12px; line-height: 1.7; font-size: 13px; }
/* 失败提示只挂在失败态上；部分账套失败时表格照常显示，提示在它上方。 */
.proposal-error {
  margin: 0 0 10px; padding: 8px 12px; border-radius: 6px;
  background: #fef2f2; color: #b91c1c; font-size: 13px; line-height: 1.5;
}
.proposal-table :deep(.el-table__cell) { padding: 10px 0; }
@media (max-width: 720px) {
  .page-head { flex-direction: column; }
  .actions { width: 100%; }
  .key-card { padding: 4px 14px; }
}
</style>
