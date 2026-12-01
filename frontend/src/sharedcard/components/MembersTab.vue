<template>
  <div class="mb-tab">
    <!-- 顶部操作栏 -->
    <div class="mb-toolbar">
      <div class="mb-toolbar-info">
        <h3>成员账套与科目</h3>
        <span class="mb-hint">登记共用这张卡的成员账套及承载它的现金科目；无对账单也可导出账面明细账。</span>
      </div>

      <div class="mb-toolbar-actions">
        <el-button
          v-if="totalConflicts > 0"
          type="danger"
          plain
          @click="emit('go-conflicts')"
        >
          查看 {{ totalConflicts }} 笔归属冲突
        </el-button>
        <el-button
          plain
          :disabled="!hasTransactions || busy"
          @click="emit('open-export', 'flow')"
        >
          <el-icon><Download /></el-icon>
          导出流水明细
        </el-button>
        <el-button
          type="primary"
          plain
          :disabled="!members.length || busy"
          @click="emit('open-export', 'ledger')"
        >
          <el-icon><Download /></el-icon>
          导出账面明细账
        </el-button>
      </div>
    </div>

    <!-- 所有人可见 -->
    <div class="mb-card mb-visibility">
      <div class="mb-visibility-main">
        <div class="mb-visibility-text">
          <strong>所有人可见</strong>
          <span class="mb-hint">
            {{ isOwner
              ? '打开后，拥有这张卡全部成员账套的其他用户也能查看这张共享卡（只读）。默认关闭。'
              : '这张共享卡由其他人创建并开放了查看权限，你只能查看，不能修改。' }}
          </span>
        </div>
        <el-switch
          v-if="isOwner"
          :model-value="Boolean(card.visible_to_all)"
          :loading="busy"
          :disabled="busy"
          active-text="开启"
          inactive-text="关闭"
          @change="onToggleVisible"
        />
        <el-tag v-else size="small" type="info" effect="plain">只读</el-tag>
      </div>
    </div>

    <!-- 成员表 -->
    <div class="mb-card">
      <el-table :data="memberRows" style="width: 100%">
        <el-table-column label="成员账套" min-width="200">
          <template #default="{ row }">
            <div class="mb-book-cell">
              <span class="mb-book-dot" :style="{ background: tone(row.book_id).color }"></span>
              <span class="mb-book-name">{{ row.book_name }}</span>
            </div>
          </template>
        </el-table-column>

        <el-table-column label="现金科目" min-width="220">
          <template #default="{ row }">
            <span class="num mb-code">{{ row.subject_code }}</span>
            <span class="mb-sname">{{ row.subject_name }}</span>
          </template>
        </el-table-column>

        <el-table-column label="旧归属记录" width="110" align="right">
          <template #default="{ row }">
            <span class="num">{{ row.evidenceCount }}</span>
          </template>
        </el-table-column>

        <el-table-column label="状态" width="140">
          <template #default="{ row }">
            <el-tag v-if="row.conflictCount > 0" size="small" type="danger" effect="light">
              {{ row.conflictCount }} 笔冲突
            </el-tag>
            <el-tag v-else size="small" type="success" effect="light">
              已登记
            </el-tag>
          </template>
        </el-table-column>

        <el-table-column label="操作" width="180" align="right">
          <template #default="{ row }">
            <el-button
              v-if="hasWorkspace"
              link
              type="primary"
              size="small"
              @click="emit('filter-book', row.book_id)"
            >
              查看分录
            </el-button>
            <el-popconfirm
              v-if="isOwner"
              title="移除该成员账套后，工作台将不再读取此账套的该科目分录，确认移除？"
              confirm-button-text="移除"
              cancel-button-text="取消"
              width="260"
              @confirm="emit('remove-member', row.id)"
            >
              <template #reference>
                <el-button link type="danger" size="small" :disabled="busy">
                  移除
                </el-button>
              </template>
            </el-popconfirm>
          </template>
        </el-table-column>

        <template #empty>
          <div class="mb-empty">
            还没有登记成员账套。请在下方添加至少一个成员账套及对应的现金科目。
          </div>
        </template>
      </el-table>
    </div>

    <!-- 添加成员账套 -->
    <div v-if="isOwner" class="mb-card mb-add-card">
      <div class="mb-add-head">
        <strong>添加成员账套</strong>
        <span class="mb-hint">仅列出允许承载共享卡的科目（{{ allowedRoots.join(' / ') }}）</span>
      </div>

      <div class="mb-add-row">
        <el-select
          v-model="form.book_id"
          filterable
          placeholder="请选择账套"
          style="width: 260px"
          @change="form.subject_code = ''"
        >
          <el-option
            v-for="b in catalogBooks"
            :key="b.id"
            :label="b.name + (b.can_write ? '' : '（只读）')"
            :value="b.id"
          />
        </el-select>

        <el-select
          v-model="form.subject_code"
          filterable
          :disabled="!form.book_id"
          :placeholder="form.book_id ? '请选择现金科目' : '请先选择账套'"
          style="flex: 1; min-width: 240px"
        >
          <el-option
            v-for="s in availableSubjects"
            :key="s.code"
            :label="`${s.code} ${s.name}`"
            :value="s.code"
          />
        </el-select>

        <el-button
          type="primary"
          :loading="busy"
          :disabled="!form.book_id || !form.subject_code || busy"
          @click="submitAdd"
        >
          <el-icon><Plus /></el-icon>
          添加成员
        </el-button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, reactive } from 'vue'
import { Download, Plus } from '@element-plus/icons-vue'
import { bookTone } from '../model'

const props = defineProps({
  card: { type: Object, required: true },
  workspace: { type: Object, default: null },
  catalogBooks: { type: Array, default: () => [] },
  busy: { type: Boolean, default: false },
  isOwner: { type: Boolean, default: true },
})

const emit = defineEmits([
  'add-member',
  'remove-member',
  'open-export',
  'filter-book',
  'go-conflicts',
  'toggle-visible',
])

const form = reactive({
  book_id: '',
  subject_code: '',
})

const members = computed(() => props.card.members || [])
const transactions = computed(() => props.workspace?.transactions || [])
const hasTransactions = computed(() => Boolean(transactions.value.length))
const hasWorkspace = computed(() => Boolean(props.workspace && !props.workspace.empty))

const allowedRoots = computed(() => {
  const roots = props.card.cash_prefixes || []
  return roots.length ? roots : ['1001', '1002']
})

const availableSubjects = computed(() => {
  const book = (props.catalogBooks || []).find(b => Number(b.id) === Number(form.book_id))
  if (!book) return []
  return (book.subjects || []).filter(s => allowedRoots.value.includes(s.root_code))
})

const memberRows = computed(() =>
  members.value.map(m => {
    const evidenceCount = transactions.value.reduce(
      (n, t) => n + (t.allocation_evidence || []).filter(a => Number(a.book_id) === Number(m.book_id)).length,
      0,
    )
    const conflictCount = transactions.value.filter(
      t => t.ownership === 'CONFLICT'
        && (t.allocation_evidence || []).some(a => Number(a.book_id) === Number(m.book_id)),
    ).length
    return { ...m, evidenceCount, conflictCount }
  }),
)

const totalConflicts = computed(() =>
  transactions.value.filter(t => t.ownership === 'CONFLICT').length,
)

function tone(bookId) {
  return bookTone(bookId, members.value)
}

function submitAdd() {
  if (!form.book_id || !form.subject_code) return
  emit('add-member', {
    book_id: Number(form.book_id),
    subject_code: form.subject_code,
    onDone: () => {
      form.book_id = ''
      form.subject_code = ''
    },
  })
}

function onToggleVisible(value) {
  emit('toggle-visible', Boolean(value))
}
</script>

<style scoped>
.mb-tab {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.mb-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 12px 16px;
  background: #fff;
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: var(--cwq-radius-md, 10px);
  box-shadow: var(--cwq-shadow-xs);
}

.mb-toolbar-info h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 650;
  color: var(--cwq-chrome-strong, #1f2733);
}

.mb-hint {
  display: inline-block;
  margin-top: 2px;
  font-size: 12px;
  color: var(--cwq-muted, #909399);
}

.mb-toolbar-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.mb-card {
  background: #fff;
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: var(--cwq-radius-md, 10px);
  box-shadow: var(--cwq-shadow-sm);
  overflow: hidden;
}

.mb-visibility {
  padding: 14px 16px;
}

.mb-visibility-main {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.mb-visibility-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.mb-visibility-text strong {
  font-size: 14px;
  color: var(--cwq-chrome-strong, #1f2733);
}

.mb-book-cell {
  display: flex;
  align-items: center;
  gap: 8px;
}

.mb-book-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex: 0 0 auto;
}

.mb-book-name {
  font-weight: 600;
  color: var(--cwq-chrome-strong, #1f2733);
}

.mb-code {
  color: var(--cwq-chrome-text, #5b6472);
  margin-right: 6px;
}

.mb-sname {
  color: var(--cwq-chrome-strong, #1f2733);
}

.mb-empty {
  padding: 24px 12px;
  color: var(--cwq-muted, #909399);
}

.mb-add-card {
  padding: 14px 16px;
}

.mb-add-head {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.mb-add-head strong {
  font-size: 14px;
  color: var(--cwq-chrome-strong, #1f2733);
}

.mb-add-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
</style>
