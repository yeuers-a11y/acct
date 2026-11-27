<template>
  <div class="page report-list-page">
    <div class="page-head report-head">
      <div>
        <h2 class="page-title">报表</h2>
        <p class="page-subtitle">查看账套报表，或把其他系统的报表模板迁移进来继续使用。</p>
      </div>
      <el-button type="primary" :disabled="!store.canWrite || !store.bookId" @click="showImport = true">
        <el-icon><Upload /></el-icon>
        导入模板
      </el-button>
    </div>

    <div class="card report-card">
      <div class="section-heading">
        <div>
          <h3>报表模板</h3>
        </div>
        <span class="template-count">{{ templates.length }} 张</span>
      </div>

      <el-table v-loading="loading" :data="templates" border class="report-table">
        <el-table-column label="报表名称" min-width="280">
          <template #default="{ row }">
            <router-link :to="`/reports/${row.id}`" class="report-name">{{ row.name }}</router-link>
            <div class="report-meta">
              <el-tag v-if="row.is_builtin" size="small" effect="plain" type="info">内置</el-tag>
              <el-tag v-else-if="row.code?.startsWith('IMPORTED_')" size="small" effect="plain" type="success">已导入</el-tag>
              <span>{{ typeName(row.type) }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="280" align="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openReport(row)">打开</el-button>
            <el-button link type="primary" :disabled="!store.canWrite" @click="renameTemplate(row)">
              <el-icon><EditPen /></el-icon>重命名
            </el-button>
            <el-button link type="danger" :disabled="!store.canWrite || row.is_builtin"
                       :title="row.is_builtin ? '内置报表不能删除' : '删除报表'" @click="removeTemplate(row)">
              <el-icon><Delete /></el-icon>删除
            </el-button>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty description="还没有报表模板" />
        </template>
      </el-table>
    </div>

    <ReportImportDialog v-model="showImport" @imported="load" />
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { useExternalChange } from '@/composables/useExternalChange'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Delete, EditPen, Upload } from '@element-plus/icons-vue'
import * as api from '@/api/report'
import { useSessionStore } from '@/stores/session'
import ReportImportDialog from '@/components/ReportImportDialog.vue'
import { visibleTemplates } from '@/utils/reportTemplates'

const templates = ref([])
const loading = ref(false)
const showImport = ref(false)
const store = useSessionStore()
const router = useRouter()

const typeName = type => ({
  BALANCE_SHEET: '资产负债表',
  INCOME_SHEET: '利润表',
  CUSTOM: '自定义报表',
}[type] || '报表')

async function load() {
  loading.value = true
  try {
    // 导入了自家的模板后，同类的内置模板不再列出来（口径以导入的为准）
    templates.value = visibleTemplates(await api.templates(store.bookId))
  } finally {
    loading.value = false
  }
}

function openReport(row) {
  router.push(`/reports/${row.id}`)
}

async function renameTemplate(row) {
  if (!store.canWrite) return
  const result = await ElMessageBox.prompt('输入新的报表名称', '重命名报表', {
    inputValue: row.name,
    confirmButtonText: '保存',
    cancelButtonText: '取消',
    inputValidator: value => value.trim() ? true : '报表名称不能为空',
  }).catch(() => null)
  const name = result?.value?.trim()
  if (!name || name === row.name) return
  await api.updateTemplate(row.id, { name }, store.bookId)
  row.name = name
  ElMessage.success('报表名称已更新')
}

async function removeTemplate(row) {
  if (!store.canWrite || row.is_builtin) return
  const confirmed = await ElMessageBox.confirm(
    `确定删除「${row.name}」？删除后该报表的行、列和公式都会一并删除。`,
    '删除报表', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
  ).then(() => true).catch(() => false)
  if (!confirmed) return
  await api.deleteTemplate(row.id, store.bookId)
  await load()
  ElMessage.success('报表已删除')
}

onMounted(load)
// 别处改了这本账：只读列表原地重取，不重挂页面（别的账套变了不重取）。
useExternalChange((detail) => {
  if (!detail.bookId || Number(detail.bookId) === Number(store.bookId)) void load()
})
</script>

<style scoped>
.report-head { align-items: flex-start; }
.page-subtitle { margin: 6px 0 0; color: #8b98aa; font-size: 12.5px; line-height: 1.5; }
.report-head > .el-button { margin-top: 1px; }
.report-head > .el-button :deep(.el-icon) { margin-right: 5px; }
.report-card { padding: 18px 20px; border-radius: 12px; }
.section-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 20px; margin-bottom: 14px; }
.section-heading h3 { margin: 0; color: #33435a; font-size: 15px; font-weight: 650; }
.template-count {
  padding: 2px 9px;
  border-radius: 999px;
  background: #f4f6f9;
  color: #8c9aae;
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
}
.report-name { color: var(--cwq-primary); text-decoration: none; font-weight: 600; }
.report-name:hover { text-decoration: underline; }
.report-meta { display: flex; align-items: center; gap: 7px; margin-top: 7px; color: #9aa5b5; font-size: 11.5px; }
.report-meta :deep(.el-tag) { height: 20px; line-height: 18px; }
</style>
