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

      <!-- 归属证据与指定 -->
      <section class="td-section">
        <div class="td-section-head">
          <h4>账套归属</h4>
          <el-tag v-if="isConflict" size="small" type="danger">多账套归属冲突</el-tag>
        </div>

        <div class="td-owner-card">
          <div v-if="(tx.allocation_evidence || []).length" class="td-evidence-list">
            <div
              v-for="(a, idx) in tx.allocation_evidence"
              :key="`${a.book_id}-${idx}`"
              class="td-evidence-row"
            >
              <span
                class="td-book-pill"
                :style="pillStyle(a.book_id)"
              >
                {{ bookName(a.book_id) }}
              </span>
              <span class="td-evidence-status">
                {{ a.status === 'ALLOCATED' ? '人工指定' : a.status === 'VOUCHER_POSTED' ? '历史已制证' : '初筛认领' }}
              </span>
              <span v-if="a.reason" class="td-evidence-reason">{{ a.reason }}</span>
            </div>
          </div>
          <div v-else class="td-muted-line">原件导入时暂无历史归属记录。</div>

          <div v-if="group" class="td-group-owner">
            <span>核对组归属：</span>
            <strong>{{ groupOwnership(group, bookMap) }}</strong>
          </div>

          <div v-if="isConflict && !locked" class="td-conflict-pick">
            <span class="td-conflict-tip">快速解决冲突：</span>
            <el-button
              v-for="bid in conflictBookIds"
              :key="bid"
              size="small"
              type="primary"
              plain
              :loading="busy"
              @click="emit('save-owner', { txId: tx.id, bookId: bid })"
            >
              归入 {{ bookName(bid) }}
            </el-button>
          </div>

          <div class="td-owner-select-row">
            <span class="td-select-label">指定归属</span>
            <el-select
              :model-value="currentOwner"
              clearable
              filterable
              :disabled="locked || busy"
              placeholder="归属待定"
              style="flex: 1"
              @change="onSelectOwner"
            >
              <el-option
                v-for="b in writableBooks"
                :key="b.id"
                :label="b.name"
                :value="b.id"
              />
            </el-select>
          </div>
          <div v-if="locked" class="td-lock-tip">
            {{ group ? '已建立核对关联，如需修改归属请先在「关联对照」中撤销该组。' : '存在历史制证记录，需先核实既有凭证。' }}
          </div>
        </div>
      </section>

      <!-- 已关联的账面凭证 -->
      <section v-if="group" class="td-section">
        <div class="td-section-head">
          <h4>已关联的账面凭证</h4>
          <span class="td-hint">点击凭证号查看完整分录</span>
        </div>

        <div class="td-linked-list">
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
      </section>
    </div>
  </el-drawer>
</template>

<script setup>
import { computed } from 'vue'
import { bookTone, cash, groupOwnership, money } from '../model'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  tx: { type: Object, default: null },
  group: { type: Object, default: null },
  books: { type: Array, default: () => [] },
  canWriteBooks: { type: Array, default: () => [] },
  busy: { type: Boolean, default: false },
})

const emit = defineEmits(['update:modelValue', 'save-owner', 'preview-voucher'])

const bookMap = computed(() => new Map((props.books || []).map(b => [b.id, b])))

const writableBooks = computed(() =>
  (props.books || []).filter(b => (props.canWriteBooks || []).includes(b.id)),
)

const isConflict = computed(() => props.tx?.ownership === 'CONFLICT')

const locked = computed(() => Boolean(props.group || props.tx?.has_legacy_voucher))

const currentOwner = computed(() => {
  if (props.group?.book_id) return props.group.book_id
  return props.tx?.owner_book_id ?? ''
})

const conflictBookIds = computed(() =>
  [...new Set((props.tx?.allocation_evidence || []).map(a => a.book_id).filter(Boolean))],
)

function bookName(id) {
  return bookMap.value.get(Number(id))?.name || `账套 ${id}`
}

function pillStyle(bookId) {
  const tone = bookTone(bookId, props.books)
  return { background: tone.bg, color: tone.color, borderColor: tone.border }
}

function onSelectOwner(bookId) {
  if (!props.tx || !bookId) return
  emit('save-owner', { txId: props.tx.id, bookId: Number(bookId) })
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
.td-owner-card,
.td-linked-list {
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: 10px;
  background: #fff;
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

.td-owner-card {
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.td-evidence-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.td-evidence-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12.5px;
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

.td-evidence-status {
  color: var(--cwq-chrome-text, #5b6472);
  font-weight: 500;
}

.td-evidence-reason {
  color: var(--cwq-muted, #909399);
  font-size: 12px;
}

.td-muted-line {
  font-size: 12.5px;
  color: var(--cwq-muted, #909399);
}

.td-group-owner {
  font-size: 12.5px;
  color: var(--cwq-chrome-text, #5b6472);
  padding-top: 6px;
  border-top: 1px dashed var(--cwq-hairline, #e8ebf0);
}

.td-conflict-pick {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  padding: 8px 10px;
  border-radius: 8px;
  background: #fef2f2;
  border: 1px solid #fecaca;
}

.td-conflict-tip {
  font-size: 12px;
  color: #b91c1c;
  font-weight: 600;
}

.td-owner-select-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.td-select-label {
  font-size: 12.5px;
  color: var(--cwq-chrome-text, #5b6472);
  white-space: nowrap;
}

.td-lock-tip {
  font-size: 12px;
  color: var(--cwq-muted, #909399);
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
