<template>
  <div class="st-tab">
    <div class="st-toolbar">
      <div class="st-toolbar-info">
        <h3>银行对账单原件</h3>
        <span class="st-hint">
          这张卡所有成员账套共用一份银行原件；相邻月份重叠的流水在工作台自动合并去重并保留全部来源。
        </span>
      </div>

      <el-upload
        v-if="!readonly"
        :auto-upload="false"
        :show-file-list="false"
        accept=".xlsx,.xls,.csv,.pdf"
        :disabled="busy"
        :on-change="onPickFile"
      >
        <el-button type="primary" :loading="busy">
          <el-icon><Upload /></el-icon>
          上传并解析对账单
        </el-button>
      </el-upload>
    </div>

    <div v-loading="loading" class="st-card">
      <el-table :data="statements" style="width: 100%">
        <el-table-column label="覆盖期间" width="190">
          <template #default="{ row }">
            <span class="num">{{ row.period_start || '—' }} ~ {{ row.period_end || '—' }}</span>
          </template>
        </el-table-column>

        <el-table-column label="文件名" min-width="240">
          <template #default="{ row }">
            <div class="st-file-cell">
              <span class="st-filename">{{ row.filename }}</span>
              <el-tag
                v-if="row.via_ocr"
                size="small"
                type="warning"
                effect="plain"
                title="此文件经 OCR 识别，建议核对关键金额"
              >
                OCR
              </el-tag>
              <el-tag
                v-if="row.via_merge"
                size="small"
                type="info"
                effect="plain"
              >
                双路合并
              </el-tag>
            </div>
            <div v-if="(row.diagnosis || []).length" class="st-diag">
              诊断：{{ row.diagnosis.join('；') }}
            </div>
          </template>
        </el-table-column>

        <el-table-column label="行数" width="76" align="right">
          <template #default="{ row }">
            <span class="num">{{ row.row_count }}</span>
          </template>
        </el-table-column>

        <el-table-column label="收入 / 支出" width="210" align="right">
          <template #default="{ row }">
            <span class="num">
              <span class="st-in">{{ money(row.income_total) }}</span>
              <span class="st-sep"> / </span>
              <span>{{ money(row.expense_total) }}</span>
            </span>
          </template>
        </el-table-column>

        <el-table-column label="期末余额" width="130" align="right">
          <template #default="{ row }">
            <strong class="num">{{ money(row.closing_balance) }}</strong>
          </template>
        </el-table-column>

        <el-table-column label="归属 / 待复核" width="120" align="right">
          <template #default="{ row }">
            <span class="num">{{ row.assigned }} / {{ row.pending }}</span>
          </template>
        </el-table-column>

        <template #empty>
          <div class="st-empty">
            {{ state === 'error'
              ? '对账单列表读取失败，请点击右上角刷新重试。'
              : (readonly ? '还没有上传过对账单。' : '还没有上传过对账单，点击上方按钮选择银行对账单文件。') }}
          </div>
        </template>
      </el-table>
    </div>
  </div>
</template>

<script setup>
import { Upload } from '@element-plus/icons-vue'
import { money } from '../model'

defineProps({
  statements: { type: Array, default: () => [] },
  state: { type: String, default: 'ready' }, // loading | ready | error
  loading: { type: Boolean, default: false },
  busy: { type: Boolean, default: false },
  readonly: { type: Boolean, default: false },
})

const emit = defineEmits(['upload'])

function onPickFile(uploadFile) {
  const raw = uploadFile?.raw
  if (raw) emit('upload', raw)
}
</script>

<style scoped>
.st-tab {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.st-toolbar {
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

.st-toolbar-info h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 650;
  color: var(--cwq-chrome-strong, #1f2733);
}

.st-hint {
  display: inline-block;
  margin-top: 2px;
  font-size: 12px;
  color: var(--cwq-muted, #909399);
}

.st-card {
  background: #fff;
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: var(--cwq-radius-md, 10px);
  box-shadow: var(--cwq-shadow-sm);
  overflow: hidden;
}

.st-file-cell {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.st-filename {
  font-weight: 500;
  color: var(--cwq-chrome-strong, #1f2733);
  overflow-wrap: anywhere;
}

.st-diag {
  margin-top: 3px;
  font-size: 11.5px;
  color: #b45309;
}

.st-in {
  color: var(--cwq-ok, #16a34a);
}

.st-sep {
  color: var(--cwq-muted, #909399);
}

.st-empty {
  padding: 28px 14px;
  color: var(--cwq-muted, #909399);
}
</style>
