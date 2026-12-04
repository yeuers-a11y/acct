<template>
  <div class="page taxdecl">
    <div class="page-head">
      <h2 class="page-title">税务申报比对</h2>
      <div class="head-actions">
        <el-button :disabled="!canExport" :loading="exporting" @click="doExport">
          导出差异清单
        </el-button>
      </div>
    </div>

    <!-- 上传与批量导入：两件平级的事，左边单份、右边整个文件夹。
         都没授权时整条工具栏不出现（只读的人不需要知道按钮在哪）。 -->
    <div v-if="store.canWrite" class="toolbar">
      <el-upload :show-file-list="false" accept=".pdf" :http-request="doUpload"
                 :disabled="uploading">
        <el-button type="primary" :loading="uploading">上传申报表</el-button>
      </el-upload>
      <!-- 目录选择：webkitdirectory 由浏览器把整棵树摊平给我们，
           子目录里的 PDF 一起进来（相对路径留在 file.webkitRelativePath）。 -->
      <input ref="folderInput" type="file" webkitdirectory directory multiple
             accept=".pdf" class="folder-input" @change="onFolderPicked">
      <el-button :loading="folderUploading" @click="pickFolder">上传文件夹</el-button>
      <span class="spacer" />
      <span class="hint">
        {{ folderProgress || '同一份文件重复上传不会入库两次' }}
      </span>
    </div>

    <!-- 申报表清单 -->
    <el-card shadow="never" class="block">
      <div class="card-head">
        <span class="block-title">已存档的申报表</span>
        <span class="plain">{{ declarations.length }} 份</span>
      </div>
      <el-table :data="declarations" size="small" empty-text="还没有上传过申报表">
        <el-table-column label="属期" width="140">
          <template #default="{ row }">{{ periodText(row) }}</template>
        </el-table-column>
        <el-table-column prop="form_name" label="申报表" min-width="240" show-overflow-tooltip />
        <el-table-column prop="filename" label="文件" min-width="200" show-overflow-tooltip />
        <el-table-column label="解析情况" min-width="220">
          <template #default="{ row }">
            <span v-if="row.warnings.length" class="warn-text">
              {{ row.warnings.length }} 处没读到：{{ row.warnings.join('；') }}
            </span>
            <span v-else class="plain">正常</span>
          </template>
        </el-table-column>
        <el-table-column v-if="store.canWrite" label="" width="72" align="right">
          <template #default="{ row }">
            <el-button link type="danger" size="small" @click="doRemove(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <!-- 差异清单 -->
    <el-card shadow="never" class="block">
      <div class="card-head">
        <span class="block-title">申报与账面比对</span>
        <span class="plain">
          共 {{ result.rows.length }} 项，其中 {{ result.diff_count }} 项有差额
        </span>
        <span class="spacer" />
        <el-switch v-model="onlyDiff" active-text="只看有差异" />
      </div>

      <!-- 比对不了的原因（账面没有这一段期间、缺某季度的申报表……）。
           只在有的时候出现 —— 常驻一条说明会变成没人看的灰字。 -->
      <div v-if="result.notices.length" class="notices">
        <div v-for="(text, i) in result.notices" :key="i" class="notice">
          <el-icon><Warning /></el-icon><span>{{ text }}</span>
        </div>
      </div>

      <el-table :data="visibleRows" size="small" :row-class-name="rowClass"
                empty-text="上传申报表后这里会列出差异">
        <el-table-column prop="period" label="期间" width="140" />
        <el-table-column prop="group" label="分组" width="110" />
        <el-table-column prop="item" label="比对项" min-width="260" show-overflow-tooltip />
        <el-table-column label="左边" min-width="150">
          <template #default="{ row }">
            <span class="plain">{{ row.left_label }}</span>
          </template>
        </el-table-column>
        <el-table-column label="金额" width="140" align="right">
          <template #default="{ row }"><span class="num">{{ reportNumber(row.left) }}</span></template>
        </el-table-column>
        <el-table-column label="右边" min-width="150">
          <template #default="{ row }">
            <span class="plain">{{ row.right_label }}</span>
          </template>
        </el-table-column>
        <el-table-column label="金额" width="140" align="right">
          <template #default="{ row }"><span class="num">{{ reportNumber(row.right) }}</span></template>
        </el-table-column>
        <el-table-column label="差额" width="140" align="right">
          <template #default="{ row }">
            <span class="num" :class="{ 'diff-text': row.is_diff }">
              {{ reportNumber(row.diff) }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="说明" min-width="200" show-overflow-tooltip>
          <template #default="{ row }"><span class="plain">{{ row.note }}</span></template>
        </el-table-column>
      </el-table>
    </el-card>

  </div>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Warning } from '@element-plus/icons-vue'
import { useSessionStore } from '@/stores/session'
import { reportNumber } from '@/utils/format'
import { downloadFile } from '@/api/print'
import {
  compareBook, listDeclarations, removeDeclaration, uploadDeclaration,
} from '@/api/taxdecl'
import { pickPdfs, uploadFolder } from './folder_upload'

const store = useSessionStore()

const declarations = ref([])
const result = ref({ rows: [], notices: [], diff_count: 0, book_name: '' })
const onlyDiff = ref(false)
const uploading = ref(false)
const exporting = ref(false)
const folderInput = ref(null)
const folderUploading = ref(false)
const folderProgress = ref('')

// 只读账号不发导出请求也没意义，但有数据就能导；判断只看有没有数。
const canExport = computed(() => result.value.rows.length > 0)

const visibleRows = computed(() =>
  onlyDiff.value ? result.value.rows.filter((r) => r.is_diff) : result.value.rows)

function periodText(row) {
  if (!row.year) return '属期不明'
  return row.quarter ? `${row.year} 年 第 ${row.quarter} 季度` : `${row.year} 年度`
}

function rowClass({ row }) {
  return row.is_diff ? 'is-diff' : ''
}

async function refresh() {
  if (!store.bookId) {
    declarations.value = []
    result.value = { rows: [], notices: [], diff_count: 0, book_name: '' }
    return
  }
  const [list, compared] = await Promise.all([
    listDeclarations(store.bookId),
    compareBook(store.bookId),
  ])
  declarations.value = list.items || []
  result.value = compared
}

async function doUpload({ file }) {
  uploading.value = true
  try {
    await uploadDeclaration(store.bookId, file)
    ElMessage.success('已入库')
    await refresh()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || '上传失败')
  } finally {
    uploading.value = false
  }
}

function pickFolder() {
  folderInput.value?.click()
}

/**
 * 上传一个文件夹里的全部 PDF。
 *
 * **递归是浏览器给的**：`webkitdirectory` 会把整棵目录树摊平成一个文件列表，
 * 子目录里的 PDF 一并带上来（路径留在 `webkitRelativePath`）。
 */
async function onFolderPicked(event) {
  const input = event.target
  const files = Array.from(input.files || [])
  input.value = ''  // 允许连续选同一个文件夹
  if (!pickPdfs(files).length) {
    ElMessage.warning('这个文件夹里没有 PDF')
    return
  }
  folderUploading.value = true
  try {
    const { ok, failed } = await uploadFolder(files, {
      upload: (file) => uploadDeclaration(store.bookId, file),
      onProgress: (done, all) => { folderProgress.value = `正在上传 ${done}/${all}` },
    })
    ElMessage.success(`入库 ${ok} 份`)
    if (failed.length) {
      ElMessage.warning(`${failed.length} 份没导入：` +
        failed.map((f) => `${f.name}（${f.error}）`).join('；'))
    }
    await refresh()
  } finally {
    folderUploading.value = false
    folderProgress.value = ''
  }
}

async function doRemove(row) {
  try {
    await ElMessageBox.confirm(
      `删除「${row.filename}」的存档？已入库的解析结果会一并删掉，可以重新上传。`,
      '删除申报表', { type: 'warning' })
  } catch { return }
  try {
    await removeDeclaration(store.bookId, row.id)
    await refresh()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || '删除失败')
  }
}

async function doExport() {
  exporting.value = true
  try {
    await downloadFile('/taxdecl/export', {
      book_id: store.bookId, only_diff: onlyDiff.value,
    }, '税务申报差异.xlsx')
  } finally {
    exporting.value = false
  }
}

// 顶栏换账套就整页换数 —— 比对结果只属于当前这本账。
watch(() => store.bookId, refresh)
onMounted(refresh)
</script>

<style scoped>
.taxdecl .block { margin-bottom: 14px; }
.taxdecl .block-title { font-weight: 600; }
.taxdecl .head-actions { display: flex; gap: 8px; }
.taxdecl .notices { margin-bottom: 10px; }
.taxdecl .notice {
  display: flex; gap: 6px; align-items: flex-start;
  font-size: 12px; color: var(--cwq-warning-text, #b88230);
  padding: 4px 0;
}
.taxdecl .warn-text { color: var(--cwq-warning-text, #b88230); font-size: 12px; }
.taxdecl .diff-text { color: var(--cwq-danger, #d03050); font-weight: 600; }
.taxdecl .hint { font-size: 12px; color: var(--cwq-muted, #888); }
.taxdecl .folder-input { display: none; }

:deep(.el-table__row.is-diff) { background: var(--cwq-danger-bg, #fff5f5); }
</style>
