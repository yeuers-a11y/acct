<template>
  <div class="page report-list-page">
    <div class="page-head report-head">
      <div>
        <h2 class="page-title">报表</h2>
        <p class="page-subtitle">查看或设计账套报表、新建自定义报表，或把其他系统的报表模板迁移进来继续使用。</p>
      </div>
      <div class="report-head-actions">
        <el-button type="primary" :disabled="!store.canWrite || !store.bookId" @click="openCreateDialog">
          <el-icon><Plus /></el-icon>
          新建报表
        </el-button>
        <el-button :disabled="!store.canWrite || !store.bookId" @click="showImport = true">
          <el-icon><Upload /></el-icon>
          导入模板
        </el-button>
      </div>
    </div>

    <el-alert v-if="loadError" type="error" :closable="false" show-icon style="margin-bottom: 12px">
      <template #title>
        <div class="alert-row">
          <span>加载失败：{{ loadError }}。请检查网络后重试。</span>
          <el-button size="small" type="danger" plain @click="load">重试</el-button>
        </div>
      </template>
    </el-alert>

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
              <el-tag v-else-if="row.code?.startsWith('CUSTOM_')" size="small" effect="plain" type="primary">自定义</el-tag>
              <span>{{ typeName(row.type) }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="340" align="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openReport(row)">打开</el-button>
            <el-button link type="primary"
                       :disabled="!store.canWrite || renamingId !== null || removingId !== null"
                       @click="openCopyDialog(row)">
              <el-icon><DocumentCopy /></el-icon>复制
            </el-button>
            <el-button link type="primary"
                       :disabled="!store.canWrite || renamingId !== null || removingId !== null"
                       :loading="renamingId === row.id" @click="renameTemplate(row)">
              <el-icon><EditPen /></el-icon>重命名
            </el-button>
            <el-button link type="danger"
                       :disabled="!store.canWrite || row.is_builtin || renamingId !== null || removingId !== null"
                       :loading="removingId === row.id"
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
    <ReportTemplateDialog
      v-model="templateDialog.visible"
      :mode="templateDialog.mode"
      :source="templateDialog.source"
      :templates="templates"
      @created="onTemplateCreated"
    />
  </div>
</template>

<script setup>
import { onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useExternalChange } from '@/composables/useExternalChange'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Delete, DocumentCopy, EditPen, Plus, Upload } from '@element-plus/icons-vue'
import * as api from '@/api/report'
import { useSessionStore } from '@/stores/session'
import ReportImportDialog from '@/components/ReportImportDialog.vue'
import ReportTemplateDialog from '@/components/ReportTemplateDialog.vue'
import { visibleTemplates } from '@/utils/reportTemplates'
import { useLatestLoad } from '@/composables/useLatestLoad'

const templates = ref([])
const { loading, error: loadError, run, isStale, invalidate } = useLatestLoad('report/list')
const showImport = ref(false)
const templateDialog = reactive({
  visible: false,
  mode: 'create',
  source: null,
})
const renamingId = ref(null)
const removingId = ref(null)
const store = useSessionStore()
const router = useRouter()
let alive = true

onBeforeUnmount(() => {
  alive = false
  invalidate()
})

const typeName = type => ({
  BALANCE_SHEET: '资产负债表',
  INCOME_SHEET: '利润表',
  CUSTOM: '自定义报表',
}[type] || '报表')

async function load() {
  if (!alive) return
  const bookId = store.bookId
  if (!bookId) return
  try {
    // 导入了自家的模板后，同类的内置模板不再列出来（口径以导入的为准）
    const items = await run(() => api.templates(bookId))
    if (!alive || isStale(items) || store.bookId !== bookId) return
    templates.value = visibleTemplates(items)
  } catch {
    // 真错由请求拦截器提示；页面上保留上一份可读列表，不换成空表。
  }
}

function openReport(row) {
  router.push(`/reports/${row.id}`)
}

function openCreateDialog() {
  templateDialog.mode = 'create'
  templateDialog.source = null
  templateDialog.visible = true
}

function openCopyDialog(row) {
  templateDialog.mode = 'copy'
  templateDialog.source = row
  templateDialog.visible = true
}

async function onTemplateCreated({ template: created, openAfter, enterDesign }) {
  if (!alive) return
  if (openAfter && created?.id) {
    router.push(enterDesign ? `/reports/${created.id}?design=1` : `/reports/${created.id}`)
    return
  }
  await load()
}

async function renameTemplate(row) {
  if (!alive || !store.canWrite || renamingId.value !== null || removingId.value !== null) return
  const bookId = store.bookId
  if (!bookId) return
  const templateId = row.id
  const oldName = row.name
  renamingId.value = templateId
  try {
    const result = await ElMessageBox.prompt('输入新的报表名称', '重命名报表', {
      inputValue: oldName,
      confirmButtonText: '保存',
      cancelButtonText: '取消',
      inputValidator: value => value.trim() ? true : '报表名称不能为空',
    }).catch(() => null)
    const name = result?.value?.trim()
    if (!name || name === oldName) return
    if (!alive) return
    if (store.bookId !== bookId) {
      ElMessage.warning('账套已切换，原报表未改名')
      return
    }
    await api.updateTemplate(templateId, { name }, bookId)
    if (!alive) return
    if (store.bookId === bookId) {
      templates.value = templates.value.map((item) =>
        (item.id === templateId ? { ...item, name } : item))
    }
    ElMessage.success(store.bookId === bookId ? '报表名称已更新' : '已重命名原账套的报表')
  } catch {
    // 接口失败由请求拦截器展示原因。
  } finally {
    renamingId.value = null
  }
}

async function removeTemplate(row) {
  if (!alive || !store.canWrite || row.is_builtin
    || renamingId.value !== null || removingId.value !== null) return
  const bookId = store.bookId
  if (!bookId) return
  removingId.value = row.id
  try {
    const confirmed = await ElMessageBox.confirm(
      `确定删除「${row.name}」？删除后该报表的行、列和公式都会一并删除。`,
      '删除报表', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
    ).then(() => true).catch(() => false)
    if (!confirmed) return
    if (!alive) return
    if (store.bookId !== bookId) {
      ElMessage.warning('账套已切换，原报表未删除')
      return
    }
    await api.deleteTemplate(row.id, bookId)
    if (!alive) return
    if (store.bookId !== bookId) {
      ElMessage.success('已删除原账套的报表')
      return
    }
    await load()
    if (store.bookId === bookId) ElMessage.success('报表已删除')
  } catch {
    // 接口失败由请求拦截器展示原因。
  } finally {
    removingId.value = null
  }
}

onMounted(load)
// 别处改了这本账：只读列表原地重取，不重挂页面（别的账套变了不重取）。
useExternalChange((detail) => {
  if (!detail.bookId || Number(detail.bookId) === Number(store.bookId)) void load()
})
</script>

<style scoped>
.report-head { align-items: flex-start; gap: 16px; }
.alert-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
:deep(.el-alert__content) { flex: 1; }
.page-subtitle { margin: 6px 0 0; color: #8b98aa; font-size: 12.5px; line-height: 1.5; }
.report-head-actions { display: flex; align-items: center; gap: 8px; margin-top: 1px; flex-wrap: wrap; }
.report-head-actions :deep(.el-icon) { margin-right: 5px; }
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
.report-meta { display: flex; align-items: center; gap: 7px; margin-top: 7px; color: #9aa5b5; font-size: 11.5px; flex-wrap: wrap; }
.report-meta :deep(.el-tag) { height: 20px; line-height: 18px; }
</style>
