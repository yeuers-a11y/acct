<template>
  <el-drawer
    :model-value="modelValue"
    size="620px"
    destroy-on-close
    class="sc-voucher-drawer"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <template #header>
      <div class="vd-head">
        <span
          class="vd-book-pill"
          :style="{ background: tone.bg, color: tone.color, borderColor: tone.border }"
        >
          {{ bookName || `账套 ${bookId}` }}
        </span>
        <strong class="vd-no">{{ voucher?.voucher_no || voucherNo || '凭证预览' }}</strong>
        <el-tag
          v-if="statusLabel"
          size="small"
          :type="isPosted ? 'success' : 'warning'"
          effect="light"
        >
          {{ statusLabel }}
        </el-tag>
        <span class="vd-date num">{{ voucher?.voucher_date || fallbackEntry?.voucher_date || '' }}</span>
      </div>
    </template>

    <div v-loading="loading" class="vd-body">
      <el-alert
        v-if="loadError"
        type="warning"
        :closable="false"
        show-icon
        :title="loadError"
        class="vd-alert"
      />

      <!-- 凭证基本信息条 -->
      <div v-if="voucher" class="vd-meta-bar">
        <div class="vd-meta-item">
          <span class="vd-meta-label">凭证字号</span>
          <strong class="num">{{ voucher.voucher_no }}</strong>
        </div>
        <div class="vd-meta-item">
          <span class="vd-meta-label">凭证日期</span>
          <strong class="num">{{ voucher.voucher_date }}</strong>
        </div>
        <div class="vd-meta-item">
          <span class="vd-meta-label">附单据</span>
          <strong class="num">{{ voucher.attachments ?? 0 }} 张</strong>
        </div>
        <div v-if="voucher.remark" class="vd-meta-item vd-meta-remark">
          <span class="vd-meta-label">备注</span>
          <span>{{ voucher.remark }}</span>
        </div>
      </div>

      <!-- 标准会计分录表 -->
      <section class="vd-section">
        <div class="vd-section-head">
          <h4>凭证分录</h4>
          <span v-if="highlightEntryId" class="vd-section-hint">蓝色高亮为本共享卡关联分录</span>
        </div>

        <div class="vd-table-wrap">
          <table class="vd-table">
            <thead>
              <tr>
                <th>摘要</th>
                <th>会计科目</th>
                <th class="num right">借方金额</th>
                <th class="num right">贷方金额</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="row in displayEntries"
                :key="row.id || `${row.line_no}-${row.subject_code}`"
                :class="{ 'is-highlight': isHighlightedRow(row) }"
              >
                <td class="vd-summary">
                  <span>{{ row.summary || '—' }}</span>
                  <span v-if="isHighlightedRow(row)" class="vd-card-tag">本卡分录</span>
                </td>
                <td class="vd-subject">
                  <span class="vd-code num">{{ row.subject_code }}</span>
                  <span class="vd-sname">{{ row.subject_name }}</span>
                </td>
                <td class="num right vd-amt">
                  {{ row.direction === 'DEBIT' ? money(row.amount) : '' }}
                </td>
                <td class="num right vd-amt">
                  {{ row.direction === 'CREDIT' ? money(row.amount) : '' }}
                </td>
              </tr>
            </tbody>
            <tfoot>
              <tr>
                <td colspan="2" class="vd-total-label">合计</td>
                <td class="num right vd-total-val">{{ totalDebit }}</td>
                <td class="num right vd-total-val">{{ totalCredit }}</td>
              </tr>
            </tfoot>
          </table>
        </div>
      </section>

      <!-- 本凭证关联的银行流水 -->
      <section class="vd-section">
        <div class="vd-section-head">
          <h4>本卡关联的银行流水</h4>
          <span class="vd-section-hint">
            {{ relatedGroups.length ? `共 ${relatedGroups.length} 组核对关系` : '尚未关联银行流水' }}
          </span>
        </div>

        <div v-if="!relatedGroups.length" class="vd-empty-links">
          这张凭证目前还没有在当前共享卡建立核对关系。
        </div>

        <div v-else class="vd-link-groups">
          <div
            v-for="group in relatedGroups"
            :key="group.id"
            class="vd-link-group"
          >
            <div class="vd-link-group-head">
              <div class="vd-link-group-badges">
                <el-tag
                  size="small"
                  :type="groupTagType(group)"
                  effect="light"
                >
                  {{ groupKindLabel(group) }}
                </el-tag>
                <span class="vd-group-scale">
                  {{ group.bankItems.length }} 笔流水 ↔ {{ group.entryItems.length }} 笔分录
                </span>
              </div>
              <span class="vd-group-sum num">
                银行 {{ cash(group.amount_cents) }} / 账面 {{ cash(group.entry_amount_cents) }}
              </span>
            </div>

            <div v-if="editingNoteGroupId === group.id" class="vd-group-note-editor">
              <el-input
                v-model="editingNoteDraft"
                type="textarea"
                :autosize="{ minRows: 2, maxRows: 4 }"
                maxlength="500"
                show-word-limit
                placeholder="填写核对说明或容缺原因（留空保存即删除说明）"
              />
              <div class="vd-group-note-editor-actions">
                <el-button size="small" :disabled="busy" @click="cancelEditNote">取消</el-button>
                <el-popconfirm
                  v-if="group.note"
                  title="确认删除这条说明？"
                  confirm-button-text="确认删除"
                  cancel-button-text="取消"
                  width="200"
                  @confirm="clearGroupNote(group)"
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
                  :disabled="busy || !isNoteDirty(group)"
                  @click="saveGroupNote(group)"
                >
                  保存说明
                </el-button>
              </div>
            </div>
            <div v-else-if="group.note" class="vd-group-note">
              <span class="vd-group-note-text">说明：{{ group.note }}</span>
              <span v-if="canEditGroupNote(group)" class="vd-group-note-ops">
                <el-button size="small" link type="primary" :disabled="busy" @click="startEditNote(group)">
                  修改
                </el-button>
                <el-popconfirm
                  title="确认删除这条说明？"
                  confirm-button-text="确认删除"
                  cancel-button-text="取消"
                  width="200"
                  @confirm="clearGroupNote(group)"
                >
                  <template #reference>
                    <el-button size="small" link type="danger" :disabled="busy">
                      删除
                    </el-button>
                  </template>
                </el-popconfirm>
              </span>
            </div>
            <div v-else-if="canEditGroupNote(group)" class="vd-group-note-empty">
              <span>暂无说明</span>
              <el-button size="small" link type="primary" :disabled="busy" @click="startEditNote(group)">
                + 添加说明
              </el-button>
            </div>

            <div v-if="!group.bankItems.length" class="vd-offset-tip">
              {{ group.kind === 'offset' ? '账面借贷互抵组，无银行流水。' : '账面容缺组，暂无银行流水（待后续补流水）。' }}
            </div>

            <div v-else class="vd-bank-list">
              <button
                v-for="tx in group.bankItems"
                :key="tx.id"
                type="button"
                class="vd-bank-row"
                @click="emit('inspect-tx', tx.id)"
              >
                <div class="vd-bank-main">
                  <div class="vd-bank-top">
                    <span class="vd-bank-date num">{{ tx.tx_date }} {{ tx.tx_time }}</span>
                    <strong class="vd-bank-title">{{ tx.counterparty || tx.purpose || tx.summary || '银行流水' }}</strong>
                  </div>
                  <div class="vd-bank-sub">
                    <span>{{ tx.purpose && tx.counterparty ? `${tx.purpose} · ` : '' }}{{ tx.summary || '无银行摘要' }}</span>
                    <span v-if="tx.sources?.length" class="vd-source-pill">
                      {{ tx.sources.length }} 份对账单
                    </span>
                  </div>
                </div>
                <div class="vd-bank-right">
                  <strong class="num" :class="tx.direction === 'IN' ? 'is-in' : 'is-out'">
                    {{ tx.direction === 'IN' ? '+' : '−' }}{{ cash(tx.amount_cents) }}
                  </strong>
                  <span class="vd-bank-bal num">余额 {{ cash(tx.balance_cents) }}</span>
                </div>
              </button>
            </div>
          </div>
        </div>
      </section>
    </div>
  </el-drawer>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { extractApiError, fetchVoucherDetail } from '../api'
import { bookTone, canWriteReconciliationGroup, cash, money } from '../model'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  bookId: { type: [Number, String], default: null },
  bookName: { type: String, default: '' },
  voucherId: { type: [Number, String], default: null },
  voucherNo: { type: String, default: '' },
  highlightEntryId: { type: [Number, String], default: null },
  fallbackEntry: { type: Object, default: null },
  relatedGroups: { type: Array, default: () => [] },
  books: { type: Array, default: () => [] },
  canWriteBooks: { type: Array, default: () => [] },
  readonly: { type: Boolean, default: false },
  busy: { type: Boolean, default: false },
})

const emit = defineEmits(['update:modelValue', 'inspect-tx', 'update-group-note'])

const loading = ref(false)
const loadError = ref('')
const voucher = ref(null)
const editingNoteGroupId = ref(null)
const editingNoteDraft = ref('')
let alive = true
let reqSeq = 0

const tone = computed(() => bookTone(props.bookId, props.books))

async function loadDetail() {
  if (!alive) return
  const seq = ++reqSeq
  voucher.value = null
  loadError.value = ''
  if (!props.modelValue || !props.bookId || !props.voucherId) return
  loading.value = true
  try {
    const data = await fetchVoucherDetail(Number(props.bookId), Number(props.voucherId))
    if (!alive || seq !== reqSeq) return
    voucher.value = data
  } catch (err) {
    if (!alive || seq !== reqSeq) return
    loadError.value = `完整凭证读取失败（${extractApiError(err)}），当前显示共享卡分录快照。`
  } finally {
    if (alive && seq === reqSeq) loading.value = false
  }
}

watch(
  () => [props.modelValue, props.bookId, props.voucherId],
  () => {
    editingNoteGroupId.value = null
    editingNoteDraft.value = ''
    loadDetail()
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  alive = false
  reqSeq += 1
})

function canEditGroupNote(group) {
  return !props.readonly && group?.active !== false && canWriteReconciliationGroup(group, props.canWriteBooks)
}

function startEditNote(group) {
  editingNoteGroupId.value = group.id
  editingNoteDraft.value = String(group.note || '')
}

function cancelEditNote() {
  editingNoteGroupId.value = null
  editingNoteDraft.value = ''
}

function isNoteDirty(group) {
  return editingNoteDraft.value.trim() !== String(group.note || '').trim()
}

function saveGroupNote(group) {
  if (!canEditGroupNote(group) || props.busy) return
  emit('update-group-note', {
    groupId: group.id,
    note: editingNoteDraft.value.trim(),
    onDone: () => { cancelEditNote() },
  })
}

function clearGroupNote(group) {
  if (!canEditGroupNote(group) || props.busy) return
  emit('update-group-note', {
    groupId: group.id,
    note: '',
    onDone: () => {
      if (editingNoteGroupId.value === group.id) cancelEditNote()
    },
  })
}

const isPosted = computed(() => {
  const status = voucher.value?.status || props.fallbackEntry?.voucher_status
  return status === 'POSTED'
})

const statusLabel = computed(() => {
  const status = voucher.value?.status || props.fallbackEntry?.voucher_status
  if (!status) return ''
  return status === 'POSTED' ? '已记账' : '未记账'
})

const displayEntries = computed(() => {
  if (voucher.value?.entries?.length) return voucher.value.entries
  if (props.fallbackEntry) {
    return [{
      id: props.fallbackEntry.id,
      line_no: 1,
      subject_code: props.fallbackEntry.subject_code,
      subject_name: props.fallbackEntry.subject_name || '',
      direction: props.fallbackEntry.direction,
      amount: props.fallbackEntry.amount ?? (
        Number.isSafeInteger(props.fallbackEntry.amount_cents)
          ? (props.fallbackEntry.amount_cents / 100).toFixed(2)
          : ''
      ),
      summary: props.fallbackEntry.summary,
    }]
  }
  return []
})

const totalDebit = computed(() => {
  if (voucher.value?.total_debit !== undefined) return money(voucher.value.total_debit)
  const dr = displayEntries.value
    .filter(e => e.direction === 'DEBIT')
    .reduce((sum, e) => sum + Math.round(Number(e.amount || 0) * 100), 0)
  return cash(dr)
})

const totalCredit = computed(() => {
  if (voucher.value?.total_credit !== undefined) return money(voucher.value.total_credit)
  const cr = displayEntries.value
    .filter(e => e.direction === 'CREDIT')
    .reduce((sum, e) => sum + Math.round(Number(e.amount || 0) * 100), 0)
  return cash(cr)
})

function isHighlightedRow(row) {
  if (props.highlightEntryId && Number(row.id) === Number(props.highlightEntryId)) return true
  if (props.fallbackEntry && !props.highlightEntryId) {
    return row.subject_code === props.fallbackEntry.subject_code
      && row.direction === props.fallbackEntry.direction
  }
  return false
}

function groupTagType(g) {
  if (g.kind === 'partial' || g.kind === 'mixed') return 'warning'
  if (g.kind === 'offset') return 'info'
  return 'success'
}

function groupKindLabel(g) {
  if (g.kind === 'partial') return `容缺 · 差额 ${cash(g.gap)}`
  if (g.kind === 'offset') return '账面互抵'
  if (g.kind === 'mixed') return '净额调账'
  return '已核平'
}
</script>

<style scoped>
.vd-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.vd-book-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid transparent;
  font-size: 12px;
  font-weight: 600;
}

.vd-no {
  font-size: 16px;
  color: var(--cwq-chrome-strong, #1f2733);
}

.vd-date {
  margin-left: auto;
  color: var(--cwq-muted, #909399);
  font-size: 12.5px;
}

.vd-body {
  display: flex;
  flex-direction: column;
  gap: 18px;
  min-height: 200px;
}

.vd-alert {
  margin-bottom: 2px;
}

.vd-meta-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 14px 20px;
  padding: 12px 14px;
  border-radius: 10px;
  background: var(--cwq-surface-subtle, #f7f8fa);
  border: 1px solid var(--cwq-hairline, #e8ebf0);
}

.vd-meta-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 13px;
}

.vd-meta-remark {
  flex: 1 1 100%;
}

.vd-meta-label {
  font-size: 11.5px;
  color: var(--cwq-muted, #909399);
}

.vd-section-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  margin-bottom: 8px;
}

.vd-section-head h4 {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
  color: var(--cwq-chrome-strong, #1f2733);
}

.vd-section-hint {
  font-size: 12px;
  color: var(--cwq-muted, #909399);
}

.vd-table-wrap {
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: 10px;
  overflow: hidden;
  background: #fff;
}

.vd-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}

.vd-table th {
  background: var(--cwq-tabbar, #f2f4f7);
  color: var(--cwq-chrome-text, #5b6472);
  font-weight: 600;
  text-align: left;
  padding: 9px 10px;
  border-bottom: 1px solid var(--cwq-border, #e4e7ed);
}

.vd-table td {
  padding: 9px 10px;
  border-bottom: 1px solid var(--cwq-hairline, #e8ebf0);
  vertical-align: middle;
}

.vd-table tbody tr.is-highlight {
  background: #eff6ff;
  box-shadow: inset 3px 0 0 var(--cwq-primary, #2563eb);
}

.vd-table tfoot td {
  background: var(--cwq-surface-subtle, #f7f8fa);
  border-bottom: 0;
  font-weight: 650;
  padding: 9px 10px;
}

.vd-table .right {
  text-align: right;
  white-space: nowrap;
}

.vd-summary {
  max-width: 180px;
  overflow-wrap: anywhere;
}

.vd-card-tag {
  display: inline-block;
  margin-left: 6px;
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  background: #dbeafe;
  color: #1d4ed8;
}

.vd-subject {
  min-width: 150px;
}

.vd-code {
  color: var(--cwq-chrome-text, #5b6472);
  margin-right: 6px;
  font-weight: 500;
}

.vd-sname {
  color: var(--cwq-chrome-strong, #1f2733);
}

.vd-amt {
  min-width: 96px;
  color: var(--cwq-chrome-strong, #1f2733);
}

.vd-total-label {
  color: var(--cwq-chrome-text, #5b6472);
}

.vd-total-val {
  color: var(--cwq-chrome-strong, #1f2733);
}

.vd-empty-links {
  padding: 20px;
  border-radius: 10px;
  border: 1px dashed var(--cwq-border, #e4e7ed);
  text-align: center;
  color: var(--cwq-muted, #909399);
  font-size: 13px;
}

.vd-link-groups {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.vd-link-group {
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: 10px;
  background: #fff;
  overflow: hidden;
}

.vd-link-group-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 9px 12px;
  background: var(--cwq-surface-subtle, #f7f8fa);
  border-bottom: 1px solid var(--cwq-hairline, #e8ebf0);
}

.vd-link-group-badges {
  display: flex;
  align-items: center;
  gap: 8px;
}

.vd-group-scale {
  font-size: 12px;
  color: var(--cwq-muted, #909399);
}

.vd-group-sum {
  font-size: 12px;
  color: var(--cwq-chrome-text, #5b6472);
}

.vd-group-note {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 7px 12px;
  font-size: 12px;
  color: #b45309;
  background: #fffbeb;
  border-bottom: 1px solid #fde68a;
}

.vd-group-note-text {
  flex: 1;
  min-width: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  line-height: 1.5;
}

.vd-group-note-ops {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.vd-group-note-empty {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 12px;
  font-size: 12px;
  color: var(--cwq-muted, #909399);
  background: #fcfcfd;
  border-bottom: 1px solid var(--cwq-hairline, #e8ebf0);
}

.vd-group-note-editor {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  background: #fffbeb;
  border-bottom: 1px solid #fde68a;
}

.vd-group-note-editor-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}

.vd-offset-tip {
  padding: 12px;
  font-size: 12.5px;
  color: var(--cwq-muted, #909399);
}

.vd-bank-list {
  display: flex;
  flex-direction: column;
}

.vd-bank-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  text-align: left;
  border: 0;
  border-bottom: 1px solid var(--cwq-hairline, #e8ebf0);
  background: #fff;
  padding: 10px 12px;
  cursor: pointer;
  transition: background-color 0.14s ease;
}

.vd-bank-row:last-child {
  border-bottom: 0;
}

.vd-bank-row:hover {
  background: var(--cwq-surface-tint, #f2f7ff);
}

.vd-bank-main {
  min-width: 0;
  flex: 1;
}

.vd-bank-top {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.vd-bank-date {
  font-size: 12px;
  color: var(--cwq-muted, #909399);
}

.vd-bank-title {
  font-size: 13px;
  color: var(--cwq-chrome-strong, #1f2733);
}

.vd-bank-sub {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 3px;
  font-size: 12px;
  color: var(--cwq-muted, #909399);
  overflow-wrap: anywhere;
}

.vd-source-pill {
  flex: 0 0 auto;
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--cwq-tabbar, #f2f4f7);
  color: var(--cwq-chrome-text, #5b6472);
  font-size: 11px;
}

.vd-bank-right {
  flex: 0 0 auto;
  text-align: right;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.vd-bank-right strong {
  font-size: 13.5px;
}

.vd-bank-right .is-in {
  color: var(--cwq-ok, #16a34a);
}

.vd-bank-right .is-out {
  color: var(--cwq-chrome-strong, #1f2733);
}

.vd-bank-bal {
  font-size: 11.5px;
  color: var(--cwq-muted, #909399);
}
</style>
