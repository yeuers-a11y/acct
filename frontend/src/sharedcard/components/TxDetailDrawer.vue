<template>
  <el-drawer
    :model-value="modelValue"
    size="520px"
    destroy-on-close
    @update:model-value="emit('update:modelValue', $event)"
  >
    <template #header>
      <div class="td-head">
        <strong>流水来源与归属</strong>
        <el-tag v-if="tx" size="small" :type="tx.direction === 'IN' ? 'success' : 'info'" effect="light">
          {{ tx.direction === 'IN' ? '银行收入' : '银行支出' }}
        </el-tag>
        <span v-if="tx" class="td-head-date num">{{ tx.tx_date }} {{ tx.tx_time }}</span>
      </div>
    </template>

    <div v-if="tx" class="td-body">
      <!-- 金额与核心摘要卡 -->
      <div class="td-hero">
        <div class="td-hero-top">
          <div class="td-hero-amount num" :class="tx.direction === 'IN' ? 'is-in' : 'is-out'">
            {{ tx.direction === 'IN' ? '+' : '−' }}{{ money(tx.amount) }}
          </div>
          <div class="td-hero-bal num">
            交易后余额 {{ money(tx.balance) }}
          </div>
        </div>
        <div class="td-kv-grid">
          <div>
            <span class="td-kv-k">对方户名</span>
            <span class="td-kv-v">{{ tx.counterparty || '—' }}</span>
          </div>
          <div>
            <span class="td-kv-k">对方账号</span>
            <span class="td-kv-v num">{{ tx.cp_account || '—' }}</span>
          </div>
          <div class="td-kv-full">
            <span class="td-kv-k">用途 / 摘要</span>
            <span class="td-kv-v">{{ [tx.purpose, tx.summary].filter(Boolean).join(' · ') || '—' }}</span>
          </div>
        </div>
      </div>

      <!-- 原始对账单来源 -->
      <section class="td-section">
        <div class="td-section-head">
          <h4>原始对账单来源</h4>
          <span class="td-hint">共 {{ (tx.sources || []).length }} 份原件命中此笔</span>
        </div>
        <div class="td-source-list">
          <div
            v-for="s in tx.sources || []"
            :key="`${s.statement_id}-${s.row_id}-${s.seq}`"
            class="td-source-item"
          >
            <div class="td-source-main">
              <strong class="td-source-file">{{ s.filename }}</strong>
              <span class="td-source-meta">
                第 {{ s.seq }} 行 · 原件户名 {{ s.counterparty || '—' }}
                <template v-if="s.legacy_match_months"> · 原匹配期间 {{ s.legacy_match_months }}</template>
              </span>
            </div>
            <el-tag size="small" type="info" effect="plain">原件 #{{ s.statement_id }}</el-tag>
          </div>
        </div>
      </section>

      <!-- 已关联的账面凭证 / 银行收支互抵流水 -->
      <section v-if="group" class="td-section">
        <div class="td-section-head">
          <h4>{{ group.entryItems.length ? '已关联的账面凭证' : '同组收支互抵流水' }}</h4>
          <span class="td-hint">
            {{ group.entryItems.length ? '点击凭证号查看完整分录' : '银行收支等额自平，不涉及账面凭证' }}
          </span>
        </div>

        <div v-if="editingNote" class="td-group-note-editor">
          <el-input
            v-model="editingNoteDraft"
            type="textarea"
            :autosize="{ minRows: 2, maxRows: 4 }"
            maxlength="500"
            show-word-limit
            placeholder="填写核对说明或容缺原因（留空保存即删除说明）"
          />
          <div class="td-group-note-editor-actions">
            <el-button size="small" :disabled="busy" @click="cancelEditNote">取消</el-button>
            <el-popconfirm
              v-if="group.note"
              title="确认删除这条说明？"
              confirm-button-text="确认删除"
              cancel-button-text="取消"
              width="200"
              @confirm="clearNote"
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
              :disabled="busy || !isNoteDirty"
              @click="saveNote"
            >
              保存说明
            </el-button>
          </div>
        </div>
        <div v-else-if="group.note" class="td-group-note">
          <span class="td-group-note-text">说明：{{ group.note }}</span>
          <span v-if="canEditNote" class="td-group-note-ops">
            <el-button size="small" link type="primary" :disabled="busy" @click="startEditNote">
              修改
            </el-button>
            <el-popconfirm
              title="确认删除这条说明？"
              confirm-button-text="确认删除"
              cancel-button-text="取消"
              width="200"
              @confirm="clearNote"
            >
              <template #reference>
                <el-button size="small" link type="danger" :disabled="busy">
                  删除
                </el-button>
              </template>
            </el-popconfirm>
          </span>
        </div>
        <div v-else-if="canEditNote" class="td-group-note-empty">
          <span>暂无说明</span>
          <el-button size="small" link type="primary" :disabled="busy" @click="startEditNote">
            + 添加说明
          </el-button>
        </div>

        <div v-if="group.entryItems.length" class="td-linked-list">
          <div
            v-for="entry in group.entryItems"
            :key="entry.id"
            class="td-linked-entry"
          >
            <div class="td-linked-top">
              <span class="td-book-pill" :style="pillStyle(entry.book_id)">
                {{ entry.book_name }}
              </span>
              <el-button
                v-if="entry.voucher_id"
                link
                type="primary"
                class="td-vno-btn num"
                @click="emit('preview-voucher', entry)"
              >
                {{ entry.voucher_no || `凭证 #${entry.voucher_id}` }}
              </el-button>
              <span v-else class="num">{{ entry.voucher_no || '—' }}</span>
              <span class="td-linked-date num">{{ entry.voucher_date }}</span>
              <strong class="td-linked-amt num">
                {{ entry.direction === 'DEBIT' ? '借 +' : '贷 −' }}{{ cash(entry.amount_cents) }}
              </strong>
            </div>
            <div class="td-linked-sub">
              <span>{{ entry.subject_code }} · {{ entry.summary || '无摘要' }}</span>
              <span v-if="entry.book_balance_cents !== null" class="num">
                本账余额 {{ cash(entry.book_balance_cents) }}
              </span>
            </div>
          </div>
        </div>
        <div v-else class="td-linked-list">
          <div
            v-for="peer in group.bankItems"
            :key="peer.id"
            class="td-linked-entry"
          >
            <div class="td-linked-top">
              <span class="td-linked-date num">{{ peer.tx_date }} {{ peer.tx_time }}</span>
              <span class="td-source-file">{{ peer.counterparty || peer.purpose || peer.summary || '银行交易' }}</span>
              <strong class="td-linked-amt num">
                {{ peer.direction === 'IN' ? '+' : '−' }}{{ cash(peer.amount_cents) }}
              </strong>
            </div>
          </div>
        </div>
      </section>
    </div>
  </el-drawer>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { bookTone, canWriteReconciliationGroup, cash, money } from '../model'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  tx: { type: Object, default: null },
  group: { type: Object, default: null },
  books: { type: Array, default: () => [] },
  canWriteBooks: { type: Array, default: () => [] },
  readonly: { type: Boolean, default: false },
  busy: { type: Boolean, default: false },
})

const emit = defineEmits(['update:modelValue', 'preview-voucher', 'update-group-note'])

const editingNote = ref(false)
const editingNoteDraft = ref('')

watch(
  () => [props.modelValue, props.tx?.id, props.group?.id],
  () => {
    editingNote.value = false
    editingNoteDraft.value = ''
  },
)

const canEditNote = computed(() =>
  Boolean(!props.readonly && props.group?.active !== false && canWriteReconciliationGroup(props.group, props.canWriteBooks)),
)

const isNoteDirty = computed(() =>
  editingNoteDraft.value.trim() !== String(props.group?.note || '').trim(),
)

function startEditNote() {
  editingNote.value = true
  editingNoteDraft.value = String(props.group?.note || '')
}

function cancelEditNote() {
  editingNote.value = false
  editingNoteDraft.value = ''
}

function saveNote() {
  if (!canEditNote.value || !props.group || props.busy) return
  emit('update-group-note', {
    groupId: props.group.id,
    note: editingNoteDraft.value.trim(),
    onDone: () => { cancelEditNote() },
  })
}

function clearNote() {
  if (!canEditNote.value || !props.group || props.busy) return
  emit('update-group-note', {
    groupId: props.group.id,
    note: '',
    onDone: () => { cancelEditNote() },
  })
}

function pillStyle(bookId) {
  const tone = bookTone(bookId, props.books)
  return { background: tone.bg, color: tone.color, borderColor: tone.border }
}
</script>

<style scoped>
.td-head {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 15px;
  color: var(--cwq-chrome-strong, #1f2733);
}

.td-head-date {
  margin-left: auto;
  font-size: 12px;
  color: var(--cwq-muted, #909399);
}

.td-body {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.td-hero {
  padding: 14px;
  border-radius: 10px;
  background: linear-gradient(135deg, #f8fafc 0%, #f1f5f9 100%);
  border: 1px solid var(--cwq-border, #e4e7ed);
}

.td-hero-top {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 10px;
  border-bottom: 1px dashed var(--cwq-border, #e4e7ed);
}

.td-hero-amount {
  font-size: 22px;
  font-weight: 650;
}

.td-hero-amount.is-in {
  color: var(--cwq-ok, #16a34a);
}

.td-hero-amount.is-out {
  color: var(--cwq-chrome-strong, #1f2733);
}

.td-hero-bal {
  font-size: 12.5px;
  color: var(--cwq-chrome-text, #5b6472);
}

.td-kv-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px 14px;
  margin-top: 10px;
  font-size: 12.5px;
}

.td-kv-full {
  grid-column: 1 / -1;
}

.td-kv-k {
  display: block;
  font-size: 11px;
  color: var(--cwq-muted, #909399);
  margin-bottom: 2px;
}

.td-kv-v {
  color: var(--cwq-chrome-strong, #1f2733);
  overflow-wrap: anywhere;
}

.td-section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

.td-section-head h4 {
  margin: 0;
  font-size: 13.5px;
  font-weight: 650;
  color: var(--cwq-chrome-strong, #1f2733);
}

.td-hint {
  font-size: 12px;
  color: var(--cwq-muted, #909399);
}

.td-source-list,
.td-linked-list {
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: 10px;
  background: #fff;
}

.td-group-note {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 8px;
  padding: 8px 12px;
  border-radius: 8px;
  font-size: 12px;
  color: #b45309;
  background: #fffbeb;
  border: 1px solid #fde68a;
}

.td-group-note-text {
  flex: 1;
  min-width: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  line-height: 1.5;
}

.td-group-note-ops {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.td-group-note-empty {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
  padding: 6px 12px;
  border-radius: 8px;
  font-size: 12px;
  color: var(--cwq-muted, #909399);
  background: #fcfcfd;
  border: 1px dashed var(--cwq-border, #e4e7ed);
}

.td-group-note-editor {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 8px;
  padding: 10px 12px;
  border-radius: 8px;
  background: #fffbeb;
  border: 1px solid #fde68a;
}

.td-group-note-editor-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}

.td-source-item {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--cwq-hairline, #e8ebf0);
}

.td-source-item:last-child {
  border-bottom: 0;
}

.td-source-main {
  min-width: 0;
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.td-source-file {
  font-size: 13px;
  color: var(--cwq-chrome-strong, #1f2733);
  overflow-wrap: anywhere;
}

.td-source-meta {
  font-size: 12px;
  color: var(--cwq-muted, #909399);
}




.td-book-pill {
  display: inline-flex;
  align-items: center;
  padding: 1px 8px;
  border-radius: 999px;
  border: 1px solid transparent;
  font-size: 11.5px;
  font-weight: 600;
}










.td-linked-entry {
  padding: 10px 12px;
  border-bottom: 1px solid var(--cwq-hairline, #e8ebf0);
}

.td-linked-entry:last-child {
  border-bottom: 0;
}

.td-linked-top {
  display: flex;
  align-items: center;
  gap: 8px;
}

.td-vno-btn {
  padding: 0;
  height: auto;
  font-weight: 650;
}

.td-linked-date {
  font-size: 12px;
  color: var(--cwq-muted, #909399);
}

.td-linked-amt {
  margin-left: auto;
  font-size: 13px;
  color: var(--cwq-chrome-strong, #1f2733);
}

.td-linked-sub {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 4px;
  font-size: 12px;
  color: var(--cwq-muted, #909399);
}
</style>
