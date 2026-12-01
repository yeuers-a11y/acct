<template>
  <div class="links-tab">
    <!-- 顶部汇总与快捷筛查带 -->
    <div class="links-summary-bar">
      <div class="links-stats">
        <span class="links-stat-pill is-primary">
          生效关联 <strong class="num">{{ activeGroups.length }}</strong> 组
        </span>
        <span class="links-stat-pill">
          覆盖银行 <strong class="num">{{ totalBankCount }}</strong> 笔
        </span>
        <span class="links-stat-pill">
          覆盖分录 <strong class="num">{{ totalEntryCount }}</strong> 笔
        </span>
      </div>

      <div class="links-quick-filters">
        <button
          v-if="partialCount > 0"
          type="button"
          class="quick-chip is-amber"
          :class="{ 'is-on': filters.status === 'partial' }"
          @click="toggleStatus('partial')"
        >
          容缺未平 <strong class="num">{{ partialCount }}</strong>
        </button>
        <button
          v-if="staleCount > 0"
          type="button"
          class="quick-chip is-red"
          :class="{ 'is-on': filters.status === 'stale' }"
          @click="toggleStatus('stale')"
        >
          来源变化待复核 <strong class="num">{{ staleCount }}</strong>
        </button>
        <button
          v-if="revokedGroups.length > 0"
          type="button"
          class="quick-chip is-muted"
          :class="{ 'is-on': filters.status === 'revoked' }"
          @click="toggleStatus('revoked')"
        >
          已撤销历史 <strong class="num">{{ revokedGroups.length }}</strong>
        </button>
      </div>
    </div>

    <!-- 一体化筛选条 -->
    <div class="links-filter-card">
      <el-input
        v-model="filters.query"
        clearable
        placeholder="按凭证号（如 记-12）、摘要、对方户名、金额或原因查找…"
        class="links-search"
      >
        <template #prefix>
          <el-icon><Search /></el-icon>
        </template>
      </el-input>

      <el-select v-model="filters.bookId" class="links-select" placeholder="全部账套">
        <el-option label="全部账套" value="ALL" />
        <el-option v-for="b in books" :key="b.id" :label="b.name" :value="String(b.id)" />
      </el-select>

      <el-select v-model="filters.bankMonth" clearable class="links-select-sm" placeholder="银行月份">
        <el-option label="全部银行月" value="" />
        <el-option v-for="m in bankMonths" :key="m" :label="m" :value="m" />
      </el-select>

      <el-select v-model="filters.ledgerMonth" clearable class="links-select-sm" placeholder="账面期间">
        <el-option label="全部账面期" value="" />
        <el-option v-for="m in ledgerMonths" :key="m" :label="m" :value="m" />
      </el-select>

      <el-select v-model="filters.status" class="links-select-sm">
        <el-option label="全部生效" value="all_active" />
        <el-option label="已核平" value="balanced" />
        <el-option label="净额调账" value="mixed" />
        <el-option label="容缺未平" value="partial" />
        <el-option label="账面互抵" value="offset" />
        <el-option label="来源变化" value="stale" />
        <el-option label="已撤销历史" value="revoked" />
      </el-select>

      <el-button
        v-if="hasActiveFilter"
        link
        type="primary"
        @click="resetFilters"
      >
        重置
      </el-button>
    </div>

    <!-- 容缺组合并操作条（选中 1 个以上容缺未平组时展示） -->
    <div v-if="selectedMergeGroups.length > 0" class="links-merge-bar">
      <div class="links-merge-info">
        <strong>已选 {{ selectedMergeGroups.length }} 个容缺组</strong>
        <span class="links-merge-msg">{{ mergeVerdict.text }}</span>
      </div>
      <div class="links-merge-actions">
        <el-input
          v-if="selectedMergeGroups.length >= 2 && mergeVerdict.needsNote"
          v-model="mergeNote"
          size="small"
          :placeholder="mergeVerdict.inheritedNote ? '可选：合并后容缺原因（留空沿用原组原因）' : '请写明合并后的容缺原因'"
          class="links-merge-input"
        />
        <el-button size="small" link @click="clearMergeSelection">清空</el-button>
        <el-button
          size="small"
          type="warning"
          :loading="busy"
          :disabled="!mergeVerdict.ok || busy || readonly"
          @click="submitMergeGroups"
        >
          {{ mergeButtonText }}
        </el-button>
      </div>
    </div>

    <!-- 结果列表 -->
    <div v-if="!filtered.length" class="links-empty">
      <el-empty
        :description="activeGroups.length ? '当前筛选条件下没有匹配的关联记录' : '还没有已保存的核对关系，可在「对账工作台」配对确认。'"
        :image-size="64"
      >
        <el-button v-if="hasActiveFilter" @click="resetFilters">清除筛选条件</el-button>
        <el-button v-else type="primary" @click="emit('go-work')">前往对账工作台</el-button>
      </el-empty>
    </div>

    <div v-else class="pair-list">
      <article
        v-for="g in pagedGroups"
        :key="`${g.active ? 'a' : 'r'}-${g.id}`"
        class="pair-card"
        :class="[`is-${g.kind}`, { 'is-merge-picked': selectedMergeIds.has(g.id) }]"
      >
        <!-- 卡片顶栏 -->
        <header class="pair-head">
          <div class="pair-head-left">
            <input
              v-if="canMergeCard(g)"
              type="checkbox"
              class="pair-merge-check"
              :checked="selectedMergeIds.has(g.id)"
              :title="'勾选以合并容缺组'"
              :aria-label="`勾选容缺组 #${g.id} 用于合并`"
              @change="toggleMergePick(g.id)"
            />
            <el-tag size="small" :type="statusTagType(g)" effect="light">
              {{ statusTagText(g) }}
            </el-tag>
            <span class="pair-scale num">
              {{ g.bankItems.length }} 笔流水 ↔ {{ g.entryItems.length }} 笔分录
            </span>

            <!-- 跨账套分账徽标 -->
            <div class="pair-books">
              <span
                v-for="b in g.books"
                :key="b.book_id"
                class="pair-book-pill"
                :style="pillStyle(b.book_id)"
              >
                {{ b.name }}
                <template v-if="g.books.length > 1 && b.amount_cents !== null">
                  <strong class="num"> {{ cash(b.amount_cents) }}</strong>
                </template>
              </span>
            </div>

            <span v-if="g.note" class="pair-note-wrap">
              <span class="pair-note" :title="g.note">
                说明：{{ g.note }}
              </span>
              <template v-if="canEditNote(g) && editingNoteGroupId !== g.id">
                <el-button size="small" link type="primary" :disabled="busy" @click="startEditNote(g)">
                  修改
                </el-button>
                <el-popconfirm
                  title="确认删除这条说明？"
                  confirm-button-text="确认删除"
                  cancel-button-text="取消"
                  width="200"
                  @confirm="clearNote(g)"
                >
                  <template #reference>
                    <el-button size="small" link type="danger" :disabled="busy">
                      删除
                    </el-button>
                  </template>
                </el-popconfirm>
              </template>
            </span>
            <el-button
              v-else-if="canEditNote(g) && editingNoteGroupId !== g.id"
              size="small"
              link
              type="primary"
              :disabled="busy"
              @click="startEditNote(g)"
            >
              + 添加说明
            </el-button>
          </div>

          <div class="pair-head-right">
            <div class="pair-totals num">
              <template v-if="g.kind === 'offset'">
                借贷互抵 <strong>{{ cash(g.entry_amount_cents) }}</strong>
              </template>
              <template v-else-if="g.kind === 'mixed' && !g.entryItems.length">
                收支互抵 <strong>{{ cash(g.bankItems.filter(t => t.direction === 'IN').reduce((n, t) => n + (t.amount_cents || 0), 0)) }}</strong>
              </template>
              <template v-else-if="g.gap !== 0">
                银行 <strong>{{ cash(g.amount_cents) }}</strong>
                <span class="pair-sep">/</span>
                账面 <strong>{{ cash(g.entry_amount_cents) }}</strong>
                <span class="pair-diff">差 {{ cash(g.gap) }}</span>
              </template>
              <template v-else-if="g.kind === 'mixed'">
                净额 <strong>{{ cash(g.amount_cents) }}</strong>
              </template>
              <template v-else>
                合计 <strong>{{ cash(g.amount_cents) }}</strong>
              </template>
            </div>

            <span class="pair-date num" title="核对保存日期">
              {{ formatDate(g.created_at) }}
            </span>

            <el-button
              v-if="g.active && g.kind === 'partial' && canRevokeGroup(g) && !readonly"
              size="small"
              type="warning"
              plain
              @click="emit('topup-group', g)"
            >
              去补流水
            </el-button>

            <el-popconfirm
              v-if="g.active && canRevokeGroup(g) && !readonly"
              title="撤销后两侧恢复待核对，原件与凭证均保留，确认撤销？"
              confirm-button-text="确认撤销"
              cancel-button-text="取消"
              width="260"
              @confirm="emit('revoke', g.id)"
            >
              <template #reference>
                <el-button size="small" link type="danger" :disabled="busy">
                  撤销关联
                </el-button>
              </template>
            </el-popconfirm>
          </div>
        </header>

        <!-- 核对组说明行内编辑器 -->
        <div v-if="editingNoteGroupId === g.id" class="pair-note-editor">
          <el-input
            v-model="editingNoteDraft"
            type="textarea"
            :autosize="{ minRows: 2, maxRows: 4 }"
            maxlength="500"
            show-word-limit
            placeholder="填写核对说明或容缺原因（留空保存即删除说明）"
          />
          <div class="pair-note-editor-actions">
            <el-button size="small" :disabled="busy" @click="cancelEditNote">取消</el-button>
            <el-popconfirm
              v-if="g.note"
              title="确认删除这条说明？"
              confirm-button-text="确认删除"
              cancel-button-text="取消"
              width="200"
              @confirm="clearNote(g)"
            >
              <template #reference>
                <el-button size="small" type="danger" plain :disabled="busy">
                  删除说明
                </el-button>
              </template>
            </el-popconfirm>
            <el-button
              size="small"
              type="primary"
              :loading="busy"
              :disabled="busy || !isNoteDirty(g)"
              @click="saveEditNote(g)"
            >
              保存说明
            </el-button>
          </div>
        </div>

        <!-- 左右对称对照区 -->
        <div class="pair-body">
          <!-- 左：银行流水 -->
          <div class="pair-side pair-bank">
            <div class="pair-side-title">
              <span>银行流水</span>
              <span class="num">{{ g.bankItems.length }} 笔</span>
            </div>
            <div v-if="!g.bankItems.length" class="pair-side-empty">
              {{ g.kind === 'offset' ? '无银行流水（账面内部借贷互抵）' : '暂无银行流水（账面容缺占位，待补流水）' }}
            </div>
            <div v-else class="pair-rows">
              <div
                v-for="tx in g.bankItems"
                :key="tx.id"
                class="pair-row pair-row-clickable"
                @click="emit('inspect-tx', tx.id)"
              >
                <div class="pair-row-main">
                  <div class="pair-row-top">
                    <span class="pair-row-date num">{{ tx.tx_date }} {{ tx.tx_time }}</span>
                    <strong class="pair-row-title">
                      {{ tx.counterparty || tx.purpose || tx.summary || '银行交易' }}
                    </strong>
                    <span v-if="tx.sources?.length > 1" class="pair-source-badge">
                      {{ tx.sources.length }} 份原件
                    </span>
                  </div>
                  <div class="pair-row-sub">
                    {{ [tx.purpose, tx.summary].filter(Boolean).join(' · ') || '点击查看原始对账单来源' }}
                  </div>
                </div>
                <div class="pair-row-amt num">
                  <strong :class="tx.direction === 'IN' ? 'is-in' : 'is-out'">
                    {{ tx.direction === 'IN' ? '+' : '−' }}{{ cash(tx.amount_cents) }}
                  </strong>
                  <span v-if="tx.balance_cents !== null" class="pair-row-bal">
                    余额 {{ cash(tx.balance_cents) }}
                  </span>
                </div>
              </div>
            </div>
          </div>

          <!-- 中：连接桥 -->
          <div class="pair-bridge" aria-hidden="true">
            <span class="pair-bridge-line"></span>
            <span class="pair-bridge-icon" :class="`is-${g.kind}`">
              <el-icon v-if="g.kind === 'stale'"><Warning /></el-icon>
              <el-icon v-else-if="g.kind === 'offset'"><Switch /></el-icon>
              <el-icon v-else><Connection /></el-icon>
            </span>
            <span class="pair-bridge-line"></span>
          </div>

          <!-- 右：账面凭证 -->
          <div class="pair-side pair-ledger">
            <div class="pair-side-title">
              <span>账面凭证</span>
              <span class="num">{{ g.entryItems.length }} 笔</span>
            </div>
            <div v-if="!g.entryItems.length" class="pair-side-empty">
              无账面凭证（银行流水收支互抵）
            </div>
            <div v-else class="pair-rows">
              <div
                v-for="e in g.entryItems"
                :key="e.id"
                class="pair-row"
              >
                <div class="pair-row-main">
                  <div class="pair-row-top">
                    <span class="pair-mini-book" :style="pillStyle(e.book_id)">
                      {{ e.book_name }}
                    </span>
                    <el-button
                      v-if="e.voucher_id"
                      link
                      type="primary"
                      class="pair-vno-link num"
                      @click="emit('preview-voucher', e)"
                    >
                      {{ e.voucher_no || `凭证 #${e.voucher_id}` }}
                    </el-button>
                    <span v-else class="num">{{ e.voucher_no || '—' }}</span>
                    <span class="pair-row-date num">{{ e.voucher_date }}</span>
                    <el-tag
                      v-if="e.voucher_status && e.voucher_status !== 'POSTED'"
                      size="small"
                      type="warning"
                      effect="plain"
                    >
                      未记账
                    </el-tag>
                    <el-tag v-if="e.missingLive" size="small" type="danger" effect="plain">
                      分录已变动
                    </el-tag>
                  </div>
                  <div class="pair-row-sub">
                    <span class="num">{{ e.subject_code }}</span>
                    <span v-if="e.subject_name"> {{ e.subject_name }}</span>
                    <span> · {{ e.summary || '无摘要' }}</span>
                  </div>
                </div>
                <div class="pair-row-amt num">
                  <strong :class="e.direction === 'DEBIT' ? 'is-in' : 'is-out'">
                    {{ e.direction === 'DEBIT' ? '借 +' : '贷 −' }}{{ cash(e.amount_cents) }}
                  </strong>
                  <span v-if="e.book_balance_cents !== null" class="pair-row-bal">
                    本账 {{ cash(e.book_balance_cents) }}
                  </span>
                </div>
              </div>
            </div>
          </div>
        </div>
      </article>

      <!-- 底部分页 -->
      <div class="links-pager">
        <span class="links-pager-info num">
          共 {{ filtered.length }} 组关联（当前展示 {{ pagedGroups.length }} 组）
        </span>
        <div class="links-pager-controls">
          <el-select v-model="pageSize" size="small" style="width: 108px">
            <el-option label="每页 20 组" :value="20" />
            <el-option label="每页 50 组" :value="50" />
            <el-option label="全部显示" :value="9999" />
          </el-select>
          <el-pagination
            v-if="pageSize < 9999 && filtered.length > pageSize"
            v-model:current-page="currentPage"
            :page-size="pageSize"
            :total="filtered.length"
            layout="prev, pager, next"
            background
            small
          />
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { Connection, Search, Switch, Warning } from '@element-plus/icons-vue'
import { formatDate } from '@/utils/datetime'
import { bookTone, canWriteReconciliationGroup, cash, evaluateMergeGroups, filterReconciliationGroups } from '../model'

const props = defineProps({
  activeGroups: { type: Array, default: () => [] },
  revokedGroups: { type: Array, default: () => [] },
  books: { type: Array, default: () => [] },
  bankMonths: { type: Array, default: () => [] },
  ledgerMonths: { type: Array, default: () => [] },
  canWriteBooks: { type: Array, default: () => [] },
  initialBankMonth: { type: String, default: '' },
  busy: { type: Boolean, default: false },
  readonly: { type: Boolean, default: false },
})

const emit = defineEmits([
  'preview-voucher',
  'inspect-tx',
  'revoke',
  'topup-group',
  'merge-groups',
  'update-group-note',
  'go-work',
])

const filters = reactive({
  query: '',
  bookId: 'ALL',
  bankMonth: props.initialBankMonth || '',
  ledgerMonth: '',
  status: 'all_active',
})

watch(
  () => props.initialBankMonth,
  val => {
    if (val !== undefined) filters.bankMonth = val
  },
)

const pageSize = ref(20)
const currentPage = ref(1)
const selectedMergeIds = ref(new Set())
const mergeNote = ref('')
const editingNoteGroupId = ref(null)
const editingNoteDraft = ref('')

const bookMap = computed(() => new Map((props.books || []).map(b => [b.id, b])))

const allGroups = computed(() => [...props.activeGroups, ...props.revokedGroups])

const totalBankCount = computed(() =>
  props.activeGroups.reduce((n, g) => n + g.bankItems.length, 0),
)
const totalEntryCount = computed(() =>
  props.activeGroups.reduce((n, g) => n + g.entryItems.length, 0),
)
const partialCount = computed(() =>
  props.activeGroups.filter(g => g.kind === 'partial').length,
)
const mergeablePartialCount = computed(() =>
  props.activeGroups.filter(g => g.active && g.kind === 'partial' && canRevokeGroup(g)).length,
)
const staleCount = computed(() =>
  props.activeGroups.filter(g => g.kind === 'stale').length,
)

const selectedMergeGroups = computed(() =>
  props.activeGroups.filter(g => selectedMergeIds.value.has(g.id) && g.active && g.kind === 'partial'),
)

const mergeVerdict = computed(() =>
  evaluateMergeGroups({
    groups: selectedMergeGroups.value,
    canWriteBooks: props.canWriteBooks || [],
    bookMap: bookMap.value,
    diffNote: mergeNote.value,
  }),
)

const mergeButtonText = computed(() => {
  if (mergeVerdict.value.offset) return '合并为账面互抵'
  if (mergeVerdict.value.diff === 0 && mergeVerdict.value.ok) return '合并并核平'
  return '合并为更大容缺组'
})

watch(
  () => props.activeGroups,
  groups => {
    const validIds = new Set((groups || []).filter(g => g.active && g.kind === 'partial').map(g => g.id))
    const next = new Set([...selectedMergeIds.value].filter(id => validIds.has(id)))
    if (next.size !== selectedMergeIds.value.size) selectedMergeIds.value = next
    if (editingNoteGroupId.value !== null) {
      const stillActive = (groups || []).some(g => g.active && g.id === editingNoteGroupId.value)
      if (!stillActive) cancelEditNote()
    }
  },
)

function canMergeCard(g) {
  return mergeablePartialCount.value >= 2 && g.active && g.kind === 'partial' && canRevokeGroup(g)
}

function toggleMergePick(id) {
  const next = new Set(selectedMergeIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  selectedMergeIds.value = next
}

function clearMergeSelection() {
  selectedMergeIds.value = new Set()
  mergeNote.value = ''
}

function submitMergeGroups() {
  if (props.readonly) return
  if (!mergeVerdict.value.ok || selectedMergeGroups.value.length < 2) return
  emit('merge-groups', {
    merge_group_ids: selectedMergeGroups.value.map(g => g.id),
    note: mergeNote.value.trim(),
    verdict: mergeVerdict.value,
    onDone: () => { clearMergeSelection() },
  })
}

const filtered = computed(() => filterReconciliationGroups(allGroups.value, filters))

watch(
  () => [filters.query, filters.bookId, filters.bankMonth, filters.ledgerMonth, filters.status, pageSize.value],
  () => { currentPage.value = 1 },
)

const pagedGroups = computed(() => {
  if (pageSize.value >= 9999) return filtered.value
  const start = (currentPage.value - 1) * pageSize.value
  return filtered.value.slice(start, start + pageSize.value)
})

const hasActiveFilter = computed(() =>
  Boolean(
    filters.query
    || filters.bookId !== 'ALL'
    || filters.bankMonth
    || filters.ledgerMonth
    || filters.status !== 'all_active',
  ),
)

function resetFilters() {
  filters.query = ''
  filters.bookId = 'ALL'
  filters.bankMonth = ''
  filters.ledgerMonth = ''
  filters.status = 'all_active'
}

function toggleStatus(target) {
  filters.status = filters.status === target ? 'all_active' : target
}

function pillStyle(bookId) {
  const tone = bookTone(bookId, props.books)
  return { background: tone.bg, color: tone.color, borderColor: tone.border }
}

function canRevokeGroup(g) {
  return canWriteReconciliationGroup(g, props.canWriteBooks)
}

function canEditNote(g) {
  return Boolean(g?.active && !props.readonly && canRevokeGroup(g))
}

function startEditNote(g) {
  editingNoteGroupId.value = g.id
  editingNoteDraft.value = String(g.note || '')
}

function cancelEditNote() {
  editingNoteGroupId.value = null
  editingNoteDraft.value = ''
}

function isNoteDirty(g) {
  return editingNoteDraft.value.trim() !== String(g.note || '').trim()
}

function saveEditNote(g) {
  if (!canEditNote(g) || props.busy) return
  emit('update-group-note', {
    groupId: g.id,
    note: editingNoteDraft.value.trim(),
    onDone: () => { cancelEditNote() },
  })
}

function clearNote(g) {
  if (!canEditNote(g) || props.busy) return
  emit('update-group-note', {
    groupId: g.id,
    note: '',
    onDone: () => {
      if (editingNoteGroupId.value === g.id) cancelEditNote()
    },
  })
}

function statusTagType(g) {
  if (!g.active) return 'info'
  if (g.kind === 'stale') return 'danger'
  if (g.kind === 'partial' || g.kind === 'mixed') return 'warning'
  if (g.kind === 'offset') return ''
  return 'success'
}

function statusTagText(g) {
  if (!g.active) return '已撤销'
  if (g.kind === 'stale') return '来源变化待复核'
  if (g.kind === 'partial') return '容缺未平'
  if (g.kind === 'offset') return '账面互抵'
  if (g.kind === 'mixed') return '净额调账'
  return '已核平'
}
</script>

<style scoped>
.links-tab {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.links-summary-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.links-stats {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.links-stat-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 11px;
  border-radius: 999px;
  background: #fff;
  border: 1px solid var(--cwq-border, #e4e7ed);
  font-size: 12.5px;
  color: var(--cwq-chrome-text, #5b6472);
}

.links-stat-pill.is-primary {
  background: #eff6ff;
  border-color: #bfdbfe;
  color: #1d4ed8;
}

.links-quick-filters {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.quick-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 11px;
  border-radius: 999px;
  border: 1px solid var(--cwq-border, #e4e7ed);
  background: #fff;
  font-size: 12.5px;
  cursor: pointer;
  transition: all 0.14s ease;
}

.quick-chip.is-amber {
  color: #b45309;
  border-color: #fde68a;
  background: #fffbeb;
}

.quick-chip.is-amber.is-on {
  background: #d97706;
  border-color: #d97706;
  color: #fff;
}

.quick-chip.is-red {
  color: #b91c1c;
  border-color: #fecaca;
  background: #fef2f2;
}

.quick-chip.is-red.is-on {
  background: #dc2626;
  border-color: #dc2626;
  color: #fff;
}

.quick-chip.is-muted {
  color: var(--cwq-chrome-text, #5b6472);
}

.quick-chip.is-muted.is-on {
  background: #475569;
  border-color: #475569;
  color: #fff;
}

.links-filter-card {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 10px 12px;
  background: #fff;
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: var(--cwq-radius-md, 10px);
  box-shadow: var(--cwq-shadow-xs);
}

.links-search {
  flex: 1 1 260px;
  min-width: 220px;
}

.links-select {
  width: 170px;
}

.links-select-sm {
  width: 124px;
}

.links-empty {
  background: #fff;
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: var(--cwq-radius-md, 10px);
  padding: 28px 16px;
}

.links-merge-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 10px 14px;
  background: #fffbeb;
  border: 1px solid #fcd34d;
  border-radius: var(--cwq-radius-md, 10px);
}

.links-merge-info {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 13px;
  color: #92400e;
}

.links-merge-msg {
  font-size: 12.5px;
  color: #78350f;
}

.links-merge-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.links-merge-input {
  width: 240px;
}

.pair-merge-check {
  width: 15px;
  height: 15px;
  accent-color: #d97706;
  cursor: pointer;
}

.pair-card.is-merge-picked {
  border-color: #f59e0b;
  box-shadow: 0 0 0 2px rgba(245, 158, 11, 0.18);
}

.pair-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.pair-card {
  background: #fff;
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-left: 4px solid var(--cwq-ok, #16a34a);
  border-radius: var(--cwq-radius-md, 10px);
  box-shadow: var(--cwq-shadow-xs);
  overflow: hidden;
  transition: border-color 0.16s ease, box-shadow 0.16s ease;
}

.pair-card:hover {
  box-shadow: var(--cwq-shadow-sm);
}

.pair-card.is-partial,
.pair-card.is-mixed {
  border-left-color: var(--cwq-warn, #d97706);
}

.pair-card.is-offset {
  border-left-color: var(--cwq-primary, #2563eb);
}

.pair-card.is-stale {
  border-left-color: var(--cwq-danger, #dc2626);
}

.pair-card.is-revoked {
  border-left-color: #94a3b8;
  opacity: 0.78;
}

.pair-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding: 9px 14px;
  background: var(--cwq-surface-subtle, #f7f8fa);
  border-bottom: 1px solid var(--cwq-hairline, #e8ebf0);
}

.pair-head-left,
.pair-head-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.pair-scale {
  font-size: 12px;
  color: var(--cwq-chrome-text, #5b6472);
  font-weight: 500;
}

.pair-books {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
}

.pair-book-pill,
.pair-mini-book {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 1px 7px;
  border-radius: 999px;
  border: 1px solid transparent;
  font-size: 11.5px;
  font-weight: 600;
}

.pair-note-wrap {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.pair-note {
  font-size: 12px;
  color: #b45309;
  background: #fffbeb;
  border: 1px solid #fde68a;
  padding: 1px 7px;
  border-radius: 6px;
  max-width: 260px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.pair-note-editor {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 14px;
  background: #fffbeb;
  border-bottom: 1px solid #fde68a;
}

.pair-note-editor-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}

.pair-totals {
  font-size: 12.5px;
  color: var(--cwq-chrome-text, #5b6472);
}

.pair-totals strong {
  color: var(--cwq-chrome-strong, #1f2733);
}

.pair-sep {
  margin: 0 4px;
  color: var(--cwq-muted, #909399);
}

.pair-diff {
  margin-left: 6px;
  color: #b45309;
  font-weight: 600;
}

.pair-date {
  font-size: 12px;
  color: var(--cwq-muted, #909399);
}

.pair-body {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 36px minmax(0, 1fr);
  align-items: stretch;
}

.pair-side {
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.pair-side-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 14px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--cwq-muted, #909399);
  border-bottom: 1px dashed var(--cwq-hairline, #e8ebf0);
}

.pair-side-empty {
  padding: 18px 14px;
  font-size: 12.5px;
  color: var(--cwq-muted, #909399);
  text-align: center;
}

.pair-rows {
  display: flex;
  flex-direction: column;
}

.pair-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 9px 14px;
  border-bottom: 1px solid var(--cwq-hairline, #e8ebf0);
  transition: background-color 0.14s ease;
}

.pair-row:last-child {
  border-bottom: 0;
}

.pair-row-clickable {
  cursor: pointer;
}

.pair-row-clickable:hover {
  background: var(--cwq-surface-tint, #f2f7ff);
}

.pair-row-main {
  min-width: 0;
  flex: 1;
}

.pair-row-top {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.pair-row-date {
  font-size: 11.5px;
  color: var(--cwq-muted, #909399);
}

.pair-row-title {
  font-size: 12.5px;
  color: var(--cwq-chrome-strong, #1f2733);
  overflow-wrap: anywhere;
}

.pair-source-badge {
  padding: 0 6px;
  border-radius: 999px;
  background: var(--cwq-tabbar, #f2f4f7);
  color: var(--cwq-chrome-text, #5b6472);
  font-size: 11px;
}

.pair-vno-link {
  padding: 0;
  height: auto;
  font-weight: 650;
  font-size: 12.5px;
}

.pair-row-sub {
  margin-top: 3px;
  font-size: 12px;
  color: var(--cwq-muted, #909399);
  overflow-wrap: anywhere;
}

.pair-row-amt {
  flex: 0 0 auto;
  text-align: right;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.pair-row-amt strong {
  font-size: 13px;
}

.pair-row-amt .is-in {
  color: var(--cwq-ok, #16a34a);
}

.pair-row-amt .is-out {
  color: var(--cwq-chrome-strong, #1f2733);
}

.pair-row-bal {
  font-size: 11px;
  color: var(--cwq-muted, #909399);
}

.pair-bridge {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  background: #fafbfd;
  border-left: 1px solid var(--cwq-hairline, #e8ebf0);
  border-right: 1px solid var(--cwq-hairline, #e8ebf0);
}

.pair-bridge-line {
  flex: 1;
  width: 1px;
  background: var(--cwq-border, #e4e7ed);
}

.pair-bridge-icon {
  display: inline-grid;
  place-items: center;
  width: 24px;
  height: 24px;
  border-radius: 50%;
  background: #dcfce7;
  color: #15803d;
  font-size: 13px;
  margin: 4px 0;
}

.pair-bridge-icon.is-partial,
.pair-bridge-icon.is-mixed {
  background: #fef3c7;
  color: #b45309;
}

.pair-bridge-icon.is-offset {
  background: #dbeafe;
  color: #1d4ed8;
}

.pair-bridge-icon.is-stale {
  background: #fee2e2;
  color: #b91c1c;
}

.pair-bridge-icon.is-revoked {
  background: #e2e8f0;
  color: #475569;
}

.links-pager {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding: 10px 14px;
  background: #fff;
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: var(--cwq-radius-md, 10px);
}

.links-pager-info {
  font-size: 12.5px;
  color: var(--cwq-muted, #909399);
}

.links-pager-controls {
  display: flex;
  align-items: center;
  gap: 10px;
}

@media (max-width: 820px) {
  .pair-body {
    grid-template-columns: minmax(0, 1fr);
  }
  .pair-bridge {
    display: none;
  }
}
</style>
