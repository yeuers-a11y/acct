<template>
  <div class="page sc-page" data-testid="sharedcard">
    <!-- ==================== 视图 A：共享卡列表 ==================== -->
    <template v-if="view === 'cards'">
      <div class="page-head">
        <div class="sc-head-left">
          <h2 class="page-title">共享卡对账</h2>
          <span class="sc-count-pill num">{{ cards.length }} 张卡</span>
        </div>
        <div class="sc-head-actions">
          <el-button :loading="cardsState === 'loading'" @click="loadCards">
            <el-icon><Refresh /></el-icon>
            刷新
          </el-button>
          <el-button type="primary" @click="createDialogOpen = true">
            <el-icon><Plus /></el-icon>
            新建共享卡
          </el-button>
        </div>
      </div>

      <PageSkeleton v-if="cardsState === 'loading' && !cards.length" />

      <el-alert
        v-else-if="cardsState === 'error'"
        type="error"
        show-icon
        :closable="false"
        title="共享卡列表读取失败"
        class="sc-alert"
      >
        <template #default>
          <el-button size="small" type="danger" plain @click="loadCards">重试</el-button>
        </template>
      </el-alert>

      <div v-else-if="!cards.length" class="sc-empty-box">
        <el-empty description="还没有登记共享卡。当一张银行卡由多个账套共用时，可在此登记并建立连续资金对账。" :image-size="76">
          <el-button type="primary" @click="createDialogOpen = true">
            <el-icon><Plus /></el-icon>
            新建第一张共享卡
          </el-button>
        </el-empty>
      </div>

      <section v-else class="sc-card-grid" data-testid="sc-cards" aria-label="共享卡列表">
        <article
          v-for="item in cards"
          :key="item.id"
          class="sc-tile"
          tabindex="0"
          role="button"
          @click="openCard(item.id)"
          @keydown.enter="openCard(item.id)"
        >
          <div class="sc-tile-head">
            <div class="sc-tile-ident">
              <span class="sc-tile-icon" aria-hidden="true">
                <el-icon><CreditCard /></el-icon>
              </span>
              <div class="sc-tile-titles">
                <strong class="sc-tile-name">{{ item.name }}</strong>
                <span class="sc-tile-sub">
                  {{ [item.bank_name, item.account_no ? `尾号 ${item.account_no}` : ''].filter(Boolean).join(' · ') || '未登记银行信息' }}
                </span>
              </div>
            </div>

            <div class="sc-tile-ops" @click.stop @keydown.stop>
              <el-popconfirm
                v-if="item.is_owner"
                title="删除将连同成员账套、对账单与流水一起清除，确认删除？"
                confirm-button-text="确认删除"
                cancel-button-text="取消"
                width="260"
                @confirm="removeCard(item.id)"
              >
                <template #reference>
                  <el-button
                    circle
                    size="small"
                    text
                    type="danger"
                    aria-label="删除共享卡"
                    @click.stop
                  >
                    <el-icon><Delete /></el-icon>
                  </el-button>
                </template>
              </el-popconfirm>
              <el-tag v-else size="small" type="info" effect="plain">只读</el-tag>
            </div>
          </div>

          <div class="sc-tile-metrics">
            <div class="sc-tile-kv">
              <span>成员账套</span>
              <strong class="num">{{ (item.members || []).length }} 个</strong>
            </div>
            <div v-if="item.summary?.period_end" class="sc-tile-kv">
              <span>期末余额</span>
              <strong class="num">{{ money(item.summary.closing_balance) }}</strong>
            </div>
          </div>

          <div class="sc-tile-foot">
            <span class="sc-tile-enter">
              进入工作台 <el-icon><ArrowRight /></el-icon>
            </span>
          </div>
        </article>
      </section>

      <!-- 新建共享卡弹窗 -->
      <el-dialog v-model="createDialogOpen" title="新建共享卡" width="460px" destroy-on-close
                 :close-on-click-modal="!busy" :close-on-press-escape="!busy" :show-close="!busy">
        <el-form label-width="88px" :disabled="busy" @submit.prevent="submitCreateCard">
          <el-form-item label="卡片名称" required>
            <el-input v-model="newCard.name" placeholder="例如：基本户" />
          </el-form-item>
          <el-form-item label="开户银行">
            <el-input v-model="newCard.bank_name" placeholder="例如：招商银行" />
          </el-form-item>
          <el-form-item label="账号尾号">
            <el-input v-model="newCard.account_no" placeholder="例如：0411" />
          </el-form-item>
        </el-form>
        <template #footer>
          <el-button :disabled="busy" @click="createDialogOpen = false">取消</el-button>
          <el-button
            type="primary"
            :loading="busy"
            :disabled="!newCard.name.trim() || busy"
            @click="submitCreateCard"
          >
            创建共享卡
          </el-button>
        </template>
      </el-dialog>
    </template>

    <!-- ==================== 视图 B：单卡工作区 ==================== -->
    <template v-else-if="card">
      <div class="sc-ws-shell" data-testid="sc-card-detail">
        <!-- 统一白卡头 + 4 个下划线页签 -->
        <header class="sc-ws-header">
          <div class="sc-ws-top">
            <div class="sc-ws-ident">
              <el-button plain size="small" @click="backToCards">
                <el-icon><ArrowLeft /></el-icon>
                返回列表
              </el-button>
              <span class="sc-ws-badge" aria-hidden="true">
                <el-icon><CreditCard /></el-icon>
              </span>
              <div class="sc-ws-titles">
                <div class="sc-ws-name-row">
                  <h2>{{ card.name }}</h2>
                  <span class="sc-ws-meta">
                    {{ [card.bank_name, card.account_no ? `尾号 ${card.account_no}` : '', `${(card.members || []).length} 个成员账套`].filter(Boolean).join(' · ') }}
                  </span>
                  <el-tag v-if="!isOwner" size="small" type="info" effect="plain">只读共享</el-tag>
                </div>
              </div>
            </div>

            <div class="sc-ws-actions">
              <el-dropdown trigger="click" @command="openExport">
                <el-button plain>
                  <el-icon><Download /></el-icon>
                  导出明细
                </el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="ledger">导出账面明细账</el-dropdown-item>
                    <el-dropdown-item command="flow" :disabled="!hasBankData">导出银行流水明细</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>

              <el-upload
                v-if="isOwner"
                :auto-upload="false"
                :show-file-list="false"
                accept=".xlsx,.xls,.csv,.pdf"
                :disabled="busy"
                :on-change="onTopUpload"
              >
                <el-button type="primary" :loading="busy">
                  <el-icon><Upload /></el-icon>
                  导入对账单
                </el-button>
              </el-upload>

              <el-button
                circle
                plain
                title="刷新工作台"
                :loading="workspaceLoading || busy"
                @click="reloadCurrentCard"
              >
                <el-icon><Refresh /></el-icon>
              </el-button>
            </div>
          </div>

          <nav class="sc-ws-tabs" aria-label="共享卡导航">
            <button
              type="button"
              class="sc-ws-tab"
              :class="{ 'is-active': activeTab === 'work' }"
              @click="activeTab = 'work'"
            >
              <span>对账工作台</span>
              <span v-if="hasBankData" class="sc-tab-badge num">{{ pendingBankCount }}</span>
            </button>
            <button
              type="button"
              class="sc-ws-tab"
              :class="{ 'is-active': activeTab === 'links' }"
              @click="activeTab = 'links'"
            >
              <span>关联对照</span>
              <span v-if="hasWorkspaceData" class="sc-tab-badge is-blue num">{{ activeGroupsEnriched.length }}</span>
            </button>
            <button
              type="button"
              class="sc-ws-tab"
              :class="{ 'is-active': activeTab === 'members' }"
              @click="activeTab = 'members'"
            >
              <span>成员账套</span>
              <span class="sc-tab-badge num">{{ (card.members || []).length }}</span>
            </button>
            <button
              type="button"
              class="sc-ws-tab"
              :class="{ 'is-active': activeTab === 'statements' }"
              @click="activeTab = 'statements'"
            >
              <span>对账单原件</span>
              <span class="sc-tab-badge num">{{ statements.length }}</span>
            </button>
          </nav>
        </header>

        <!-- 主体内容区 -->
        <main class="sc-ws-body">
          <PageSkeleton v-if="workspaceLoading && !workspace && (activeTab === 'work' || activeTab === 'links')" />

          <el-alert
            v-else-if="workspaceError && (activeTab === 'work' || activeTab === 'links')"
            type="error"
            show-icon
            :closable="false"
            :title="workspaceError"
          >
            <template #default>
              <el-button size="small" plain @click="loadWorkspace(card.id)">重新读取</el-button>
            </template>
          </el-alert>

          <div
            v-else-if="(!workspace || workspace.empty) && (activeTab === 'work' || activeTab === 'links')"
            class="sc-empty-box"
          >
            <el-empty
              description="这张卡还没有银行流水，所以对账工作台和关联对照暂为空。登记成员账套后可直接导出账面明细账，或上传银行对账单开始对账。"
              :image-size="76"
            >
              <div class="sc-empty-actions">
                <el-button v-if="isOwner" @click="activeTab = 'members'">登记成员账套</el-button>
                <el-button :disabled="!(card.members || []).length" @click="openExport('ledger')">
                  导出账面明细账
                </el-button>
                <el-button v-if="isOwner" type="primary" @click="activeTab = 'statements'">导入对账单</el-button>
              </div>
            </el-empty>
          </div>

          <WorkBenchTab
            v-else-if="activeTab === 'work' && hasWorkspaceData"
            :workspace="workspace"
            :busy="busy"
            :readonly="!isOwner"
            :preset-filter="workPreset"
            @confirm-reconciliation="onConfirmReconciliation"
            @preview-voucher="openVoucherPreview"
            @inspect-tx="openTxDetail"
            @export-view="onExportView"
            @go-links="onGoLinks"
            @consume-preset="workPreset = null"
          />

          <LinksCompareTab
            v-else-if="activeTab === 'links' && hasWorkspaceData"
            :active-groups="activeGroupsEnriched"
            :revoked-groups="revokedGroupsEnriched"
            :books="workspace.books || []"
            :bank-months="workspaceBankMonths"
            :ledger-months="workspaceLedgerMonths"
            :can-write-books="workspace.can_write_books || []"
            :initial-bank-month="linksInitialMonth"
            :busy="busy"
            :readonly="!isOwner"
            @preview-voucher="openVoucherPreview"
            @inspect-tx="openTxDetail"
            @revoke="onRevokeGroup"
            @topup-group="onTopupGroup"
            @merge-groups="onMergeGroups"
            @update-group-note="onUpdateGroupNote"
            @go-work="activeTab = 'work'"
          />

          <MembersTab
            v-else-if="activeTab === 'members'"
            :card="card"
            :workspace="workspace"
            :catalog-books="catalog.books || []"
            :busy="busy"
            :is-owner="isOwner"
            @add-member="onAddMember"
            @remove-member="onRemoveMember"
            @open-export="openExport"
            @filter-book="onFilterBook"
            @go-conflicts="onGoConflicts"
            @toggle-visible="onToggleVisible"
          />

          <StatementsTab
            v-else-if="activeTab === 'statements'"
            :statements="statements"
            :state="statementsState"
            :loading="statementsState === 'loading'"
            :busy="busy"
            :readonly="!isOwner"
            @upload="onUploadStatement"
          />
        </main>
      </div>

      <!-- 凭证完整预览抽屉 -->
      <VoucherPreviewDrawer
        v-model="voucherDrawer.open"
        :book-id="voucherDrawer.bookId"
        :book-name="voucherDrawer.bookName"
        :voucher-id="voucherDrawer.voucherId"
        :voucher-no="voucherDrawer.voucherNo"
        :highlight-entry-id="voucherDrawer.entryId"
        :fallback-entry="voucherDrawer.fallbackEntry"
        :related-groups="voucherRelatedGroups"
        :books="workspace?.books || card.members || []"
        :can-write-books="workspace?.can_write_books || []"
        :readonly="!isOwner"
        :busy="busy"
        @inspect-tx="onInspectTxFromVoucher"
        @update-group-note="onUpdateGroupNote"
      />

      <!-- 银行流水来源与归属抽屉 -->
      <TxDetailDrawer
        v-model="txDrawer.open"
        :tx="activeInspectTx"
        :group="activeInspectGroup"
        :books="workspace?.books || []"
        :can-write-books="workspace?.can_write_books || []"
        :readonly="!isOwner"
        :busy="busy"
        @preview-voucher="openVoucherPreview"
        @update-group-note="onUpdateGroupNote"
      />

      <!-- 期间导出弹窗 -->
      <ExportDialog
        v-model="exportDialog.open"
        :kind="exportDialog.kind"
        :months="exportDialog.months"
        :default-from="exportDialog.from"
        :default-to="exportDialog.to"
        :loading="exportDialog.loading"
        @confirm="onConfirmExport"
      />
    </template>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import {
  ArrowLeft,
  ArrowRight,
  CreditCard,
  Delete,
  Download,
  Plus,
  Refresh,
  Upload,
} from '@element-plus/icons-vue'
import PageSkeleton from '@/components/PageSkeleton.vue'
import { downloadXlsxResponse, extractApiError, sharedcardClient } from './api'
import {
  enrichReconciliationGroups,
  money,
  resolveExportDefaultMonths,
} from './model'
import ExportDialog from './components/ExportDialog.vue'
import LinksCompareTab from './components/LinksCompareTab.vue'
import MembersTab from './components/MembersTab.vue'
import StatementsTab from './components/StatementsTab.vue'
import TxDetailDrawer from './components/TxDetailDrawer.vue'
import VoucherPreviewDrawer from './components/VoucherPreviewDrawer.vue'
import WorkBenchTab from './components/WorkBenchTab.vue'

const api = sharedcardClient()

const view = ref('cards') // 'cards' | 'detail'
const activeTab = ref('work') // 'work' | 'links' | 'members' | 'statements'
const busy = ref(false)
let cardOpenSeq = 0
let cardsLoadSeq = 0
let workspaceLoadSeq = 0
let statementsLoadSeq = 0
let alive = true

const catalog = ref({ books: [] })
const cards = ref([])
const cardsState = ref('loading')

const card = ref(null)
const statements = ref([])
const statementsState = ref('loading')
const workspace = ref(null)
const workspaceLoading = ref(false)
const workspaceError = ref('')

const createDialogOpen = ref(false)
const newCard = reactive({ name: '', bank_name: '', account_no: '' })

const workPreset = ref(null)
const linksInitialMonth = ref('')

const voucherDrawer = reactive({
  open: false,
  bookId: null,
  bookName: '',
  voucherId: null,
  voucherNo: '',
  entryId: null,
  fallbackEntry: null,
})

const txDrawer = reactive({
  open: false,
  txId: '',
})

const exportDialog = reactive({
  open: false,
  kind: 'ledger',
  months: [],
  from: '',
  to: '',
  loading: false,
})

const hasWorkspaceData = computed(() => Boolean(workspace.value && !workspace.value.empty))
const hasBankData = computed(() => Boolean(hasWorkspaceData.value && (workspace.value?.transactions || []).length > 0))
const isOwner = computed(() => Boolean(card.value?.is_owner))

const txMap = computed(() => new Map((workspace.value?.transactions || []).map(t => [t.id, t])))
const entryMap = computed(() => new Map((workspace.value?.entries || []).map(e => [e.id, e])))
const bookMap = computed(() => new Map((workspace.value?.books || []).map(b => [b.id, b])))

const activeGroupsEnriched = computed(() =>
  enrichReconciliationGroups(workspace.value?.groups || [], {
    txMap: txMap.value,
    entryMap: entryMap.value,
    bookMap: bookMap.value,
    active: true,
  }),
)

const revokedGroupsEnriched = computed(() =>
  enrichReconciliationGroups(
    (workspace.value?.history || []).filter(g => !g.active),
    {
      txMap: txMap.value,
      entryMap: entryMap.value,
      bookMap: bookMap.value,
      active: false,
    },
  ),
)

const pendingBankCount = computed(() => {
  const reconciled = new Set()
  for (const g of workspace.value?.groups || []) {
    for (const id of g.bank || []) reconciled.add(id)
  }
  return (workspace.value?.transactions || []).filter(t => !reconciled.has(t.id)).length
})

const workspaceBankMonths = computed(() =>
  (workspace.value?.months || []).map(m => m.month),
)

const workspaceLedgerMonths = computed(() =>
  (workspace.value?.ledger?.months || []).map(m => m.month),
)

const activeInspectTx = computed(() =>
  txDrawer.txId ? txMap.value.get(txDrawer.txId) || null : null,
)

const activeInspectGroup = computed(() =>
  txDrawer.txId
    ? activeGroupsEnriched.value.find(g => (g.bank || []).includes(txDrawer.txId)) || null
    : null,
)

const voucherRelatedGroups = computed(() => {
  if (!voucherDrawer.bookId || !voucherDrawer.voucherId) return []
  return activeGroupsEnriched.value.filter(g =>
    g.entryItems.some(
      e => Number(e.book_id) === Number(voucherDrawer.bookId)
        && Number(e.voucher_id) === Number(voucherDrawer.voucherId),
    ),
  )
})

function cardStillOpen(cardId) {
  return Boolean(card.value && Number(card.value.id) === Number(cardId))
}

async function loadCatalog() {
  try {
    const loaded = await api.get('/catalog')
    if (!alive) return
    catalog.value = loaded
  } catch (err) {
    if (alive) ElMessage.error(extractApiError(err, '账套目录读取失败'))
  }
}

async function loadCards() {
  if (!alive) return
  const seq = ++cardsLoadSeq
  cardsState.value = 'loading'
  try {
    const res = await api.get('/cards')
    if (!alive || seq !== cardsLoadSeq) return
    cards.value = res.cards || []
    cardsState.value = 'ready'
  } catch (err) {
    if (!alive || seq !== cardsLoadSeq) return
    cardsState.value = 'error'
    ElMessage.error(extractApiError(err, '共享卡列表读取失败'))
  }
}

async function loadStatements(cardId) {
  if (!alive) return
  const seq = ++statementsLoadSeq
  statementsState.value = 'loading'
  try {
    const res = await api.get(`/cards/${cardId}/statements`)
    if (!alive || seq !== statementsLoadSeq || !cardStillOpen(cardId)) return
    statements.value = res.statements || []
    statementsState.value = 'ready'
  } catch (err) {
    if (!alive || seq !== statementsLoadSeq || !cardStillOpen(cardId)) return
    statementsState.value = 'error'
    ElMessage.error(extractApiError(err, '对账单列表读取失败'))
  }
}

async function loadWorkspace(cardId) {
  if (!alive) return
  const seq = ++workspaceLoadSeq
  workspaceLoading.value = true
  workspaceError.value = ''
  try {
    const result = await api.get(`/cards/${cardId}/workspace`)
    if (!alive || seq !== workspaceLoadSeq || !cardStillOpen(cardId)) return
    workspace.value = result
  } catch (err) {
    if (!alive || seq !== workspaceLoadSeq || !cardStillOpen(cardId)) return
    workspaceError.value = extractApiError(err, '工作台数据读取失败')
  } finally {
    if (alive && seq === workspaceLoadSeq && cardStillOpen(cardId)) workspaceLoading.value = false
  }
}

async function openCard(id, keepTab = false) {
  if (!alive) return
  const seq = ++cardOpenSeq
  workspaceLoadSeq++
  statementsLoadSeq++
  view.value = 'detail'
  if (!keepTab) {
    activeTab.value = 'work'
    workPreset.value = null
    linksInitialMonth.value = ''
  }
  workspaceLoading.value = false
  workspaceError.value = ''
  workspace.value = null
  statements.value = []
  statementsState.value = 'loading'
  try {
    const loaded = await api.get(`/cards/${id}`)
    if (!alive || seq !== cardOpenSeq || view.value !== 'detail') return
    card.value = loaded
  } catch (err) {
    if (!alive || seq !== cardOpenSeq || view.value !== 'detail') return
    ElMessage.error(extractApiError(err, '共享卡读取失败'))
    view.value = 'cards'
    return
  }
  await Promise.all([loadWorkspace(id), loadStatements(id)])
}

async function reloadCurrentCard() {
  if (!card.value) return
  await openCard(card.value.id, true)
}

async function backToCards() {
  cardOpenSeq++
  view.value = 'cards'
  card.value = null
  workspace.value = null
  await loadCards()
}

async function submitCreateCard() {
  if (!alive || busy.value || !newCard.name.trim()) return
  busy.value = true
  try {
    await api.post('/cards', {
      name: newCard.name.trim(),
      bank_name: newCard.bank_name.trim(),
      account_no: newCard.account_no.trim(),
    })
    if (!alive) return
    newCard.name = ''
    newCard.bank_name = ''
    newCard.account_no = ''
    createDialogOpen.value = false
    ElMessage.success('共享卡已创建')
    await loadCards()
  } catch (err) {
    if (alive) ElMessage.error(extractApiError(err))
  } finally {
    if (alive) busy.value = false
  }
}

async function removeCard(id) {
  if (!alive || busy.value) return
  busy.value = true
  try {
    await api.delete(`/cards/${id}`)
    if (!alive) return
    ElMessage.success('共享卡已删除')
    await loadCards()
  } catch (err) {
    if (alive) ElMessage.error(extractApiError(err))
  } finally {
    if (alive) busy.value = false
  }
}

async function onAddMember({ book_id, subject_code, onDone }) {
  if (!alive || busy.value || !card.value) return
  const cardId = card.value.id
  busy.value = true
  try {
    await api.post(`/cards/${cardId}/members`, { book_id, subject_code })
    if (!alive) return
    ElMessage.success('成员账套已添加')
    if (cardStillOpen(cardId)) {
      onDone?.()
      await reloadCurrentCard()
    }
  } catch (err) {
    if (alive) ElMessage.error(extractApiError(err))
  } finally {
    if (alive) busy.value = false
  }
}

async function onRemoveMember(memberId) {
  if (!alive || busy.value || !card.value) return
  const cardId = card.value.id
  busy.value = true
  try {
    await api.delete(`/cards/${cardId}/members/${memberId}`)
    if (!alive) return
    ElMessage.success('成员账套已移除')
    if (cardStillOpen(cardId)) await reloadCurrentCard()
  } catch (err) {
    if (alive) ElMessage.error(extractApiError(err))
  } finally {
    if (alive) busy.value = false
  }
}

async function onToggleVisible(visible) {
  if (!alive || busy.value || !card.value || !isOwner.value) return
  const cardId = card.value.id
  busy.value = true
  try {
    const res = await api.patch(`/cards/${cardId}`, { visible_to_all: visible })
    if (!alive) return
    if (cardStillOpen(cardId)) card.value = { ...card.value, ...(res.card || {}) }
    cards.value = cards.value.map(item =>
      Number(item.id) === Number(cardId)
        ? { ...item, visible_to_all: visible }
        : item,
    )
    ElMessage.success(visible ? '已开放给拥有全部成员账套的用户查看' : '已关闭所有人可见')
  } catch (err) {
    if (alive) ElMessage.error(extractApiError(err))
  } finally {
    if (alive) busy.value = false
  }
}

async function onUploadStatement(file) {
  if (!alive || busy.value || !card.value || !file) return
  const cardId = card.value.id
  busy.value = true
  try {
    const res = await api.upload(`/cards/${cardId}/statements`, file)
    if (!alive) return
    if ((res.diagnosis || []).length) {
      ElMessage.warning(`原件已接收，请在「对账单原件」查看解析诊断：${res.diagnosis.join('；')}`)
    } else if (res.duplicate) {
      ElMessage.info(`这份对账单已上传过（${res.rows_received} 行均已在卡上），重复流水已忽略。`)
    } else if (res.via_ocr) {
      ElMessage.warning('对账单已上传并经 OCR 识别，请核对关键金额。')
    } else {
      ElMessage.success('对账单已导入并更新连续资金线')
    }
    if (cardStillOpen(cardId)) await reloadCurrentCard()
  } catch (err) {
    if (alive) ElMessage.error(extractApiError(err))
  } finally {
    if (alive) busy.value = false
  }
}

function onTopUpload(uploadFile) {
  if (uploadFile?.raw) void onUploadStatement(uploadFile.raw)
}

async function onConfirmReconciliation({ payload, message, onDone }) {
  if (!alive || busy.value || !card.value) return
  const cardId = card.value.id
  busy.value = true
  try {
    const result = await api.post(`/cards/${cardId}/reconciliations`, payload)
    if (!alive || !cardStillOpen(cardId)) return
    const group = result && result.group
    if (group && workspace.value) {
      const replaced = new Set((result.replaced_group_ids || []).map(Number))
      const archived = Array.isArray(result.archived_groups) ? result.archived_groups : []
      const nextGroups = [
        ...(workspace.value.groups || []).filter(
          g => Number(g.id) !== Number(group.id) && !replaced.has(Number(g.id)),
        ),
        group,
      ]
      const nextHistory = archived.length
        ? [
            ...(workspace.value.history || []).filter(g => !replaced.has(Number(g.id))),
            ...archived,
          ]
        : workspace.value.history || []
      workspace.value = {
        ...workspace.value,
        groups: nextGroups,
        history: nextHistory,
      }
    } else {
      await loadWorkspace(cardId)
      if (!alive || !cardStillOpen(cardId)) return
    }
    onDone?.()
    ElMessage.success(message || '核对关系已保存')
  } catch (err) {
    if (alive) {
      ElMessage.error(extractApiError(err))
      if (cardStillOpen(cardId)) await loadWorkspace(cardId)
    }
  } finally {
    if (alive) busy.value = false
  }
}

async function onMergeGroups({ merge_group_ids, note, verdict, onDone }) {
  const message = verdict?.offset
    ? '容缺组已合并并借贷抵平（账面互抵）。'
    : verdict?.diff === 0
      ? '容缺组已合并并核平。'
      : '已合并为更大的容缺核对组。'
  await onConfirmReconciliation({
    payload: {
      merge_group_ids,
      bank: [],
      entries: [],
      bank_snapshot: [],
      entry_snapshot: [],
      note: note || '',
    },
    message,
    onDone,
  })
}

async function onUpdateGroupNote({ groupId, note, onDone }) {
  if (!alive || busy.value || !card.value || !isOwner.value) return
  const cardId = card.value.id
  busy.value = true
  try {
    const cleaned = String(note ?? '').trim()
    const result = await api.patch(`/cards/${cardId}/reconciliations/${groupId}`, {
      note: cleaned,
    })
    if (!alive || !cardStillOpen(cardId)) return
    const savedNote = typeof result?.group?.note === 'string'
      ? result.group.note
      : cleaned
    if (workspace.value) {
      const nextGroups = (workspace.value.groups || []).map(g =>
        Number(g.id) === Number(groupId) ? { ...g, note: savedNote } : g,
      )
      const nextHistory = (workspace.value.history || []).map(g =>
        Number(g.id) === Number(groupId) ? { ...g, note: savedNote } : g,
      )
      workspace.value = {
        ...workspace.value,
        groups: nextGroups,
        history: nextHistory,
      }
    } else {
      await loadWorkspace(cardId)
      if (!alive || !cardStillOpen(cardId)) return
    }
    onDone?.()
    ElMessage.success(savedNote ? '说明已保存' : '说明已删除')
  } catch (err) {
    if (alive) {
      ElMessage.error(extractApiError(err))
      if (cardStillOpen(cardId)) await loadWorkspace(cardId)
    }
  } finally {
    if (alive) busy.value = false
  }
}

async function onRevokeGroup(groupId) {
  if (!alive || busy.value || !card.value) return
  const cardId = card.value.id
  busy.value = true
  try {
    const result = await api.delete(`/cards/${cardId}/reconciliations/${groupId}`)
    if (!alive || !cardStillOpen(cardId)) return
    const revokedGroup = result && result.group
    if (workspace.value) {
      const nextGroups = (workspace.value.groups || []).filter(g => Number(g.id) !== Number(groupId))
      const nextHistory = revokedGroup
        ? [...(workspace.value.history || []).filter(g => Number(g.id) !== Number(revokedGroup.id)), revokedGroup]
        : workspace.value.history || []
      workspace.value = {
        ...workspace.value,
        groups: nextGroups,
        history: nextHistory,
      }
    } else {
      await loadWorkspace(cardId)
      if (!alive || !cardStillOpen(cardId)) return
    }
    ElMessage.success('已撤销关联，两侧恢复待核对')
  } catch (err) {
    if (alive) {
      ElMessage.error(extractApiError(err))
      if (cardStillOpen(cardId)) await loadWorkspace(cardId)
    }
  } finally {
    if (alive) busy.value = false
  }
}

function openVoucherPreview(entry) {
  if (!entry) return
  voucherDrawer.bookId = entry.book_id
  voucherDrawer.bookName = entry.book_name || bookMap.value.get(entry.book_id)?.name || ''
  voucherDrawer.voucherId = entry.voucher_id
  voucherDrawer.voucherNo = entry.voucher_no || ''
  voucherDrawer.entryId = entry.id
  voucherDrawer.fallbackEntry = entry
  voucherDrawer.open = true
}

function openTxDetail(txId) {
  if (!txId) return
  txDrawer.txId = txId
  txDrawer.open = true
}

function onInspectTxFromVoucher(txId) {
  voucherDrawer.open = false
  openTxDetail(txId)
}

function onGoLinks(bankMonth) {
  linksInitialMonth.value = bankMonth || ''
  activeTab.value = 'links'
}

function onTopupGroup(group) {
  workPreset.value = { kind: 'topup', group, ts: Date.now() }
  activeTab.value = 'work'
}

function onFilterBook(bookId) {
  workPreset.value = { kind: 'book', bookId, ts: Date.now() }
  activeTab.value = 'work'
}

function onGoConflicts() {
  workPreset.value = { kind: 'conflicts', ts: Date.now() }
  activeTab.value = 'work'
}

function openExport(kind) {
  const choices = kind === 'flow'
    ? workspaceBankMonths.value
    : (workspaceLedgerMonths.value.length ? workspaceLedgerMonths.value : (card.value?.ledger_months || []))
  const picked = kind === 'flow'
    ? [choices.at(-1)]
    : resolveExportDefaultMonths(workspace.value?.imports || [])
  const valid = picked.filter(m => choices.includes(m))
  const fallback = choices.at(-1) || ''
  exportDialog.kind = kind
  exportDialog.months = choices
  exportDialog.from = valid[0] || fallback
  exportDialog.to = valid.at(-1) || fallback
  exportDialog.open = true
}

async function onConfirmExport(monthsList) {
  if (!alive || exportDialog.loading || !card.value || !monthsList?.length) return
  const cardId = card.value.id
  exportDialog.loading = true
  try {
    const isFlow = exportDialog.kind === 'flow'
    const endpoint = isFlow ? `/cards/${cardId}/flow-export` : `/cards/${cardId}/ledger-export`
    const fallback = isFlow ? '共享卡流水明细.xlsx' : '共享卡账面明细账.xlsx'
    const label = isFlow ? '银行流水明细' : '账面明细账'
    const body = await api.get(endpoint, { months: monthsList.join(',') })
    const notes = downloadXlsxResponse(body, fallback)
    if (!alive) return
    if (cardStillOpen(cardId)) exportDialog.open = false
    if (notes.length) ElMessage.warning(notes.join('；'))
    else ElMessage.success(`已导出${label}`)
  } catch (err) {
    if (alive) ElMessage.error(extractApiError(err))
  } finally {
    if (alive) exportDialog.loading = false
  }
}

async function onExportView({ kind, ids, label }) {
  if (!alive || busy.value || !card.value || !ids?.length) return
  const cardId = card.value.id
  busy.value = true
  try {
    const body = await api.post(`/cards/${cardId}/export-view`, { kind, ids })
    downloadXlsxResponse(body, '共享卡筛选导出.xlsx')
    if (!alive) return
    ElMessage.success(`已导出 ${label} ${ids.length} 笔`)
  } catch (err) {
    if (alive) ElMessage.error(extractApiError(err))
  } finally {
    if (alive) busy.value = false
  }
}

onBeforeUnmount(() => {
  alive = false
  cardOpenSeq += 1
  cardsLoadSeq += 1
  workspaceLoadSeq += 1
  statementsLoadSeq += 1
})

onMounted(async () => {
  await Promise.all([loadCatalog(), loadCards()])
})
</script>

<style scoped>
.sc-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.sc-head-left {
  display: flex;
  align-items: center;
  gap: 10px;
}

.sc-count-pill {
  padding: 2px 9px;
  border-radius: 999px;
  background: var(--cwq-tabbar, #f2f4f7);
  color: var(--cwq-chrome-text, #5b6472);
  font-size: 12px;
  font-weight: 600;
}

.sc-head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.sc-alert {
  margin-bottom: 8px;
}

.sc-empty-box {
  background: #fff;
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: var(--cwq-radius-md, 10px);
  box-shadow: var(--cwq-shadow-sm);
  padding: 36px 20px;
}

.sc-empty-actions {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  flex-wrap: wrap;
}

/* 卡列表网格 */
.sc-card-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(310px, 1fr));
  gap: 14px;
}

.sc-tile {
  display: flex;
  flex-direction: column;
  background: #fff;
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: var(--cwq-radius-md, 10px);
  box-shadow: var(--cwq-shadow-sm);
  overflow: hidden;
  cursor: pointer;
  transition: border-color 0.16s ease, box-shadow 0.16s ease, transform 0.14s ease;
}

.sc-tile:hover {
  border-color: var(--cwq-primary, #2563eb);
  box-shadow: var(--cwq-shadow-md);
  transform: translateY(-1px);
}

.sc-tile:focus-visible {
  outline: 2px solid var(--cwq-primary, #2563eb);
  outline-offset: 2px;
}

.sc-tile-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 14px 16px 12px;
  border-bottom: 1px solid var(--cwq-hairline, #e8ebf0);
  background: linear-gradient(180deg, #fafbfd 0%, #ffffff 100%);
}

.sc-tile-ident {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.sc-tile-icon,
.sc-ws-badge {
  display: inline-grid;
  place-items: center;
  width: 34px;
  height: 34px;
  border-radius: 9px;
  background: #eff6ff;
  color: var(--cwq-primary, #2563eb);
  font-size: 17px;
  flex: 0 0 auto;
}

.sc-tile-titles {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.sc-tile-name {
  font-size: 15px;
  font-weight: 650;
  color: var(--cwq-chrome-strong, #1f2733);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sc-tile-sub {
  margin-top: 2px;
  font-size: 12px;
  color: var(--cwq-muted, #909399);
}

.sc-tile-ops {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: 0 0 auto;
}

.sc-tile-metrics {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px 14px;
  padding: 14px 16px;
  flex: 1;
}

.sc-tile-kv span {
  display: block;
  font-size: 11.5px;
  color: var(--cwq-muted, #909399);
}

.sc-tile-kv strong {
  display: block;
  margin-top: 2px;
  font-size: 13px;
  font-weight: 600;
  color: var(--cwq-chrome-strong, #1f2733);
}

.sc-tile-foot {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  padding: 9px 16px;
  border-top: 1px solid var(--cwq-hairline, #e8ebf0);
  background: var(--cwq-surface-subtle, #f7f8fa);
}

.sc-tile-enter {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--cwq-primary, #2563eb);
}

/* 单卡工作区外壳 */
.sc-ws-shell {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.sc-ws-header {
  background: #fff;
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: var(--cwq-radius-md, 10px);
  box-shadow: var(--cwq-shadow-sm);
  overflow: hidden;
}

.sc-ws-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 12px 16px;
}

.sc-ws-ident {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  flex-wrap: wrap;
}

.sc-ws-titles {
  min-width: 0;
}

.sc-ws-name-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}

.sc-ws-name-row h2 {
  margin: 0;
  font-size: 17px;
  font-weight: 650;
  color: var(--cwq-chrome-strong, #1f2733);
}

.sc-ws-meta {
  font-size: 12.5px;
  color: var(--cwq-muted, #909399);
}

.sc-ws-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.sc-ws-tabs {
  display: flex;
  align-items: center;
  gap: 24px;
  padding: 0 18px;
  border-top: 1px solid var(--cwq-hairline, #e8ebf0);
  background: #fafbfd;
}

.sc-ws-tab {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 10px 2px;
  border: 0;
  background: transparent;
  font-size: 13.5px;
  font-weight: 500;
  color: var(--cwq-chrome-text, #5b6472);
  cursor: pointer;
  transition: color 0.14s ease;
}

.sc-ws-tab:hover {
  color: var(--cwq-chrome-strong, #1f2733);
}

.sc-ws-tab.is-active {
  color: var(--cwq-primary, #2563eb);
  font-weight: 650;
}

.sc-ws-tab.is-active::after {
  content: '';
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  height: 2.5px;
  border-radius: 3px 3px 0 0;
  background: var(--cwq-primary, #2563eb);
}

.sc-tab-badge {
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--cwq-tabbar, #f2f4f7);
  color: var(--cwq-chrome-text, #5b6472);
  font-size: 11px;
  font-weight: 600;
}

.sc-tab-badge.is-blue {
  background: #eff6ff;
  color: #1d4ed8;
}

.sc-ws-body {
  min-width: 0;
}
</style>
