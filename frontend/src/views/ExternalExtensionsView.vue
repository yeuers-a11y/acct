<template>
  <div class="page external-page">
    <div class="page-head">
      <div>
        <h2 class="page-title">外部拓展</h2>
        <p class="page-subtitle">供外部 AI agent 连接财务数据的 MCP 密钥</p>
      </div>
      <div class="actions">
        <el-button text :loading="loadingTokens" @click="loadTokens">刷新</el-button>
        <el-button type="primary" :disabled="creating || deletingId !== null" @click="openCreate">生成密钥</el-button>
      </div>
    </div>

    <div class="card key-card" v-loading="loadingTokens">
      <!-- 读失败**不能**渲染成「还没有 MCP 密钥」：那会让管理员以为密钥丢了，
           再生成一把，而旧的那把仍在生效。保留上次数据，并在卡片顶上明说失败。 -->
      <el-alert v-if="loadError" type="error" :closable="false" show-icon class="mb"
                :title="`密钥列表加载失败：${loadError}。请检查网络后重试。`" />
      <el-table v-if="tokenRows.length" :data="tokenRows" size="default" class="token-table">
        <el-table-column prop="name" label="用途" width="180" show-overflow-tooltip />
        <!-- 不再有「凭证提案 / 账务变更提案」两个开关：每枚密钥默认都能提提案
             （用户 2026-11-14 定的），真正拦提案的是服务端总开关与宽限期。 -->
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
            <el-button link type="danger" :loading="deletingId === row.id"
                       :disabled="deletingId !== null || creating"
                       @click="deleteOne(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>

      <template v-else-if="!loadError">
        <el-empty v-if="!loadingTokens" description="还没有 MCP 密钥" :image-size="64" />
      </template>
    </div>

    <el-dialog v-model="createVisible" title="生成 MCP 密钥" width="460px"
               :close-on-click-modal="!creating" :close-on-press-escape="!creating"
               :show-close="!creating">
      <el-form :model="mcpForm" label-width="88px" @submit.prevent="createToken">
        <el-form-item label="用途">
          <el-input
            v-model="mcpForm.name"
            maxlength="64"
            :disabled="creating"
          />
        </el-form-item>
        <el-form-item label="当前密码">
          <el-input
            v-model="mcpForm.current_password"
            type="password"
            show-password
            autocomplete="current-password"
            :disabled="creating"
            @keyup.enter="createToken"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button :disabled="creating" @click="createVisible = false">取消</el-button>
        <el-button type="primary" :loading="creating" :disabled="creating" @click="createToken">生成</el-button>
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
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as mcpApi from '@/api/mcp'
import { toApiUrl } from '@/config'
import { normalizeTokenList } from '@/utils/mcpTokenList'
import { formatDateTime } from '@/utils/datetime'

const mcpTokens = ref([])
const loadingTokens = ref(false)
/** 最近一次加载失败的说明（空串 = 没失败）。失败与「空列表」必须区分开。 */
const loadError = ref('')
const createVisible = ref(false)
const creating = ref(false)
const deletingId = ref(null)
const plainVisible = ref(false)
const plainToken = ref('')
const agentPrompt = ref('')
const mcpForm = reactive({ name: '', current_password: '' })

let alive = true
onBeforeUnmount(() => {
  alive = false
})

let tokenLoadSeq = 0
async function loadTokens() {
  if (!alive) return
  const seq = ++tokenLoadSeq
  loadingTokens.value = true
  try {
    const data = await mcpApi.listMyTokens()
    if (!alive || seq !== tokenLoadSeq) return
    mcpTokens.value = data
    loadError.value = ''
  } catch (e) {
    if (!alive || seq !== tokenLoadSeq) return
    // 拦截器已经弹过红字；这里保留旧列表并留下可长久阅读的失败态，
    // **不清空** mcpTokens —— 清空就等于告诉用户「你一把密钥都没有」。
    loadError.value = e?.response?.data?.detail || e?.message || '加载失败'
  } finally {
    if (seq === tokenLoadSeq) loadingTokens.value = false
  }
}

/**
 * 列表回执的两种形状（老形状是数组）在 `utils/mcpTokenList.js` 里归一，
 * 这里只做取值 —— 页面与测试看的是同一份规则。
 */
const tokenList = computed(() => normalizeTokenList(mcpTokens.value))
const tokenRows = computed(() => tokenList.value.items)
function openCreate() {
  if (creating.value || deletingId.value !== null) return
  mcpForm.name = ''
  mcpForm.current_password = ''
  createVisible.value = true
}

async function createToken() {
  if (!alive || creating.value) return
  const name = (mcpForm.name || '').trim()
  if (!name) {
    ElMessage.error('请填写密钥用途')
    return
  }
  if (!mcpForm.current_password) {
    ElMessage.error('请输入当前密码')
    return
  }
  creating.value = true
  try {
    const data = await mcpApi.createMyToken({
      name,
      current_password: mcpForm.current_password,
    })
    if (!alive) return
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
  if (!alive) return
  try {
    await navigator.clipboard.writeText(value)
    if (!alive) return
    ElMessage.success(successText)
  } catch (e) {
    if (!alive) return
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
  if (!alive || deletingId.value !== null || creating.value) return
  const tokenId = row.id
  deletingId.value = tokenId
  try {
    try {
      await ElMessageBox.confirm(
        `删除「${row.name}」之后，用它的 agent 立刻就连不上了，这一条记录也找不回来。确定删除吗？`,
        '删除 MCP 密钥',
        { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
      )
    } catch (e) {
      return
    }
    if (!alive) return
    try {
      await mcpApi.deleteMyToken(tokenId)
      if (!alive) return
      ElMessage.success('已删除')
      await loadTokens()
    } catch (e) {
      // 文案由拦截器统一发。
    }
  } finally {
    if (deletingId.value === tokenId) deletingId.value = null
  }
}

onMounted(() => {
  void loadTokens()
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
@media (max-width: 720px) {
  .page-head { flex-direction: column; }
  .actions { width: 100%; }
  .key-card { padding: 4px 14px; }
}
</style>
