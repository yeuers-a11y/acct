<template>
  <div class="page taxdecl">
    <div class="page-head">
      <h2 class="page-title">税务申报比对</h2>
      <div class="head-actions">
        <el-button @click="openSettings">
          <el-icon><Setting /></el-icon>
          科目设置
        </el-button>
        <el-button @click="openArchive">
          <el-icon><FolderOpened /></el-icon>
          申报表档案
          <span class="count-badge">{{ declarations.length }}</span>
        </el-button>
        <el-button
          type="primary"
          :disabled="!canExport"
          :loading="exporting"
          :title="onlyDiff ? '导出有差额与缺数的行' : ''"
          @click="doExport"
        >
          <el-icon><Download /></el-icon>
          {{ onlyDiff ? '导出核对清单' : '导出全部清单' }}
        </el-button>
      </div>
    </div>

    <!-- 加载失败不能说成「没有数据」：两类 API 分开报，旧结果保留。 -->
    <el-alert
      v-if="loadError"
      class="load-error"
      type="error"
      :closable="false"
      show-icon
      :title="`加载失败：${loadError}`"
    />

    <!-- 结论带：这一页看的是「差多少」，不是「有几张表」。 -->
    <section v-if="loaded" class="card summary">
      <div class="sum-figure" :class="headline.tone">{{ headline.value }}</div>
      <div class="sum-copy">
        <div class="sum-title">
          {{ headline.title }}
          <el-icon v-if="headline.tone === 'ok'" class="sum-ok"><CircleCheck /></el-icon>
        </div>
        <div class="sum-sub">
          <template v-if="summary.rowCount">
            共比对 {{ summary.rowCount }} 项 · {{ summary.periodCount }} 个属期
            <template v-if="summary.gapCount"> · {{ summary.gapCount }} 项缺数</template>
            <template v-if="summary.singleCount"> · {{ summary.singleCount }} 项不参与差额</template>
            · 已归档 {{ summary.declarationCount }} 张表
          </template>
          <template v-else-if="loadError">
            服务端没有返回比对结果，请重试
          </template>
          <template v-else>
            上传 PDF 申报表后，这里会按属期列出与账面的差异
          </template>
        </div>
      </div>
      <div class="sum-side">
        <span v-if="summary.latestUploaded" class="sum-uploaded">
          最近上传 {{ formatDate(summary.latestUploaded) }}
        </span>
      </div>
    </section>

    <!-- 一张连续的工作底稿：属期 → 分组 → 比对行；档案不占正文。 -->
    <section class="card compare">
      <div class="compare-head">
        <div class="compare-title">
          <span class="title">差异清单</span>
          <span v-if="summary.rowCount" class="hint">
            {{ onlyDiff
              ? `${summary.diffCount} 项差额${summary.gapCount ? ` · ${summary.gapCount} 项缺数` : ''}`
              : `共 ${summary.rowCount} 项 · ${summary.diffCount} 项差额${summary.gapCount ? ` · ${summary.gapCount} 项缺数` : ''}` }}
          </span>
        </div>
        <el-switch v-model="onlyDiff" active-text="只看差异" />
      </div>

      <!-- 比对受阻（缺期间、缺季度）常驻；单份 PDF 的解析提示只报条数，
           明细在档案抽屉里逐份看 —— 九行同类灰字不该把差异顶下去。 -->
      <div v-if="noticeInfo.blockers.length || noticeInfo.filingCount" class="notice-bar">
        <div v-for="(text, index) in noticeInfo.blockers" :key="index" class="blocker">
          <el-icon><WarningFilled /></el-icon><span>{{ text }}</span>
        </div>
        <button
          v-if="noticeInfo.filingCount"
          type="button"
          class="notice-link"
          @click="openArchive"
        >
          {{ noticeInfo.filingCount }} 条申报表解析提示，见申报表档案
        </button>
      </div>

      <div v-loading="loading" class="compare-body">
        <template v-if="sections.length">
          <section v-for="period in sections" :key="period.key" class="period">
            <header class="period-head">
              <span class="period-name">{{ period.period }}</span>
              <span
                class="period-badge"
                :class="{ bad: period.diffCount, warn: !period.diffCount && period.gapCount }"
              >{{ periodBadge(period) }}</span>
              <span v-if="period.rowCount > 1" class="period-total">
                共 {{ period.rowCount }} 项
              </span>
            </header>

            <div v-for="group in period.groups" :key="group.name" class="group">
              <div v-if="period.groups.length > 1" class="group-head">
                <span>{{ group.name }}</span>
                <span v-if="group.diffCount || group.gapCount" class="gcount">
                  {{ periodBadge(group) }}
                </span>
              </div>

              <div class="rows">
                <div
                  v-for="(row, index) in group.rows"
                  :key="index"
                  class="crow"
                  :class="rowState(row)"
                >
                  <div class="cell-name">
                    <span class="name">{{ row.item }}</span>
                    <span v-if="row.note" class="note" :title="row.note">{{ row.note }}</span>
                  </div>
                  <div class="cell-amt">
                    <span class="label" :title="row.left_label">{{ row.left_label }}</span>
                    <span class="num">{{ moneyText(row.left) }}</span>
                  </div>
                  <div class="cell-amt">
                    <span class="label" :title="row.right_label">{{ row.right_label }}</span>
                    <span class="num">{{ moneyText(row.right) }}</span>
                  </div>
                  <div class="cell-judge">
                    <span v-if="rowState(row) === 'diff'" class="pill diff">
                      {{ diffSign(row.diff) }}{{ moneyText(row.diff) }}
                    </span>
                    <span v-else-if="rowState(row) === 'gap'" class="pill gap">缺数</span>
                    <span v-else-if="rowState(row) === 'single'" class="single">不参与差额</span>
                    <span v-else class="same">0.00</span>
                  </div>
                </div>
              </div>
            </div>
          </section>
        </template>

        <el-empty v-else-if="!loading" :description="emptyText" :image-size="72">
          <el-button v-if="loadError" @click="refresh">重试</el-button>
          <el-button v-else-if="onlyDiff && summary.rowCount" @click="onlyDiff = false">
            显示全部 {{ summary.rowCount }} 项
          </el-button>
          <el-button v-else-if="store.canWrite" type="primary" @click="openArchive">
            上传申报表
          </el-button>
        </el-empty>
      </div>
    </section>

    <!-- 档案与上传：47 行不再把比对结果推到几屏之外。 -->
    <el-drawer v-model="archiveOpen" size="520px"
               :close-on-click-modal="!archiveBusy"
               :close-on-press-escape="!archiveBusy" :show-close="!archiveBusy">
      <template #header>
        <div class="drawer-head">
          <strong>申报表档案</strong>
          <span class="muted">{{ declarations.length }} 张表</span>
        </div>
      </template>

      <div v-if="store.canWrite" class="archive-tools">
        <el-upload
          :show-file-list="false"
          accept=".pdf"
          :http-request="doUpload"
          :disabled="uploading || folderUploading || removingId !== null"
        >
          <el-button type="primary" :loading="uploading"
                      :disabled="folderUploading || removingId !== null">
            <el-icon><Upload /></el-icon>
            上传申报表
          </el-button>
        </el-upload>
        <input
          ref="folderInput"
          type="file"
          webkitdirectory
          directory
          multiple
          accept=".pdf"
          class="folder-input"
          @change="onFolderPicked"
        >
        <el-button :loading="folderUploading"
                   :disabled="uploading || removingId !== null" @click="pickFolder">
          <el-icon><FolderOpened /></el-icon>
          上传文件夹
        </el-button>
      </div>
      <div v-if="folderProgress" class="progress-text">{{ folderProgress }}</div>
      <el-alert
        v-if="folderFailures.length"
        type="warning"
        show-icon
        class="mb"
        :title="`${folderFailures.length} 份 PDF 未导入`"
        @close="folderFailures = []"
      >
        <ul class="folder-fail-list">
          <li v-for="(item, idx) in folderFailures" :key="idx">{{ item.name }}：{{ item.error }}</li>
        </ul>
      </el-alert>

      <div class="archive-body">
        <template v-if="declarations.length">
          <section v-for="group in archiveYears" :key="group.year" class="archive-year-group">
            <div class="archive-year">
              {{ group.label }}<span>{{ group.rows.length }} 份</span>
            </div>
            <div v-for="row in group.rows" :key="row.id" class="filing">
              <div class="filing-main">
                <div class="filing-top">
                  <span class="filing-period">{{ periodText(row) }}</span>
                  <el-tag size="small" effect="plain" class="form-tag" :class="`form-${row.form}`">
                    {{ formShort(row.form) }}
                  </el-tag>
                  <el-tag v-if="!row.year" size="small" type="info" effect="plain">
                    不参与比对
                  </el-tag>
                  <button
                    v-if="row.warnings.length"
                    type="button"
                    class="warn-chip"
                    @click="showWarnings(row)"
                  >
                    <el-icon><Warning /></el-icon>{{ row.warnings.length }} 处提示
                  </button>
                </div>
                <div class="filing-file" :title="row.filename">{{ row.filename }}</div>
              </div>
              <el-button
                v-if="store.canWrite"
                link
                size="small"
                class="filing-del"
                :loading="removingId === row.id"
                :disabled="removingId !== null || uploading || folderUploading"
                @click="doRemove(row)"
              >删除</el-button>
            </div>
          </section>
        </template>
        <el-empty v-else description="还没有上传过申报表" :image-size="72" />
      </div>
    </el-drawer>

    <el-dialog v-model="warningsOpen" title="解析提示" width="560px" append-to-body>
      <div v-if="warningsOf" class="warn-file">{{ warningsOf.filename }}</div>
      <div class="warn-list">
        <div v-for="(text, index) in warningsOf?.warnings || []" :key="index" class="warn-item">
          {{ text }}
        </div>
      </div>
    </el-dialog>

    <!-- 科目设置：哪一项比对该看哪个科目。写死的编码一换科目表就哑了，
         每本账的科目表是各人自己的 —— 让用户自己设一次。 -->
    <el-drawer v-model="settingsOpen" size="680px" class="settings-drawer"
               :close-on-click-modal="!savingSettings"
               :close-on-press-escape="!savingSettings" :show-close="!savingSettings">
      <template #header>
        <div class="drawer-head">
          <strong>科目设置</strong>
          <span class="muted">账面数按这里设的科目取</span>
        </div>
      </template>

      <!-- 生效范围：科目表每个年度各有一一份，选「所有年度」是通用设置。 -->
      <div class="settings-scope">
        <div class="scope-row">
          <span class="scope-label">生效范围</span>
          <el-select
            :model-value="settingsYear"
            class="scope-select"
            :disabled="savingSettings || settingsLoading"
            @update:model-value="onSettingsYearPick"
          >
            <el-option
              v-for="opt in settingsYearOptions(settingsPayload)"
              :key="opt.value" :label="opt.label" :value="opt.value"
            />
          </el-select>
        </div>
        <p class="scope-note">
          科目表每个年度各有一份，「所有年度」是通用设置。清空一项＝删掉这一档的
          设置，改用上一档（通用 → 默认）。
        </p>
      </div>

      <el-alert
        v-if="settingsError" type="error" :closable="false" show-icon
        :title="settingsError" class="settings-error"
      />

      <!-- 外层表单在只读账号下统一置灰内部科目选择器，同时保留内层 savingSettings 绑定。 -->
      <el-form v-loading="settingsLoading" :disabled="!store.canWrite" class="settings-body">
        <template v-for="group in settingsGroups" :key="group.key">
          <div class="group-title">
            <span class="group-name">{{ group.title }}</span>
            <span class="group-desc">{{ group.desc }}</span>
            <span class="group-count">{{ group.items.length }} 项</span>
          </div>
          <section v-for="item in group.items" :key="item.key" class="setting-card">
            <div class="card-head">
              <span class="card-name">{{ item.name }}</span>
              <span class="card-caliber" :class="item.caliber">
                {{ caliberLabel(item.caliber) }}
              </span>
              <span class="card-source" :class="item.source">
                <i class="dot" />{{ sourceLabel(item.source) }}
              </span>
            </div>
            <el-select
              v-model="item.codes"
              multiple
              filterable
              :disabled="savingSettings"
              placeholder="不选 = 用上一档的科目"
              class="card-select"
            >
              <el-option
                v-for="opt in subjectOptions" :key="opt.code"
                :label="opt.label" :value="opt.code"
              >
                <span class="opt-display">{{ opt.display }}</span>
              </el-option>
            </el-select>
            <p class="card-hint">{{ item.hint }}</p>
            <p v-if="!item.codes.length" class="card-default">
              将使用默认：{{ item.defaultCodes.join('、') || '无' }}
            </p>
          </section>
        </template>
      </el-form>

      <template #footer>
        <div class="settings-foot">
          <span class="foot-note" :class="{ on: settingsChangedCount > 0 }">
            {{ !store.canWrite ? '只读权限，仅可查看' : (settingsChangedCount ? `已改 ${settingsChangedCount} 项` : '尚未改动') }}
          </span>
          <div class="foot-btns">
            <el-button v-if="store.canWrite" :disabled="settingsLoading || savingSettings" @click="resetSettings">
              清空这一档
            </el-button>
            <el-button :disabled="savingSettings" @click="settingsOpen = false">取消</el-button>
            <el-button
              v-if="store.canWrite"
              type="primary"
              :loading="savingSettings"
              :disabled="settingsLoading || !settingsChanged || savingSettings"
              @click="saveSettings"
            >
              保存
            </el-button>
          </div>
        </div>
      </template>
    </el-drawer>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  CircleCheck, Download, FolderOpened, Setting, Upload, Warning, WarningFilled,
} from '@element-plus/icons-vue'
import { useSessionStore } from '@/stores/session'
import { formatDate } from '@/utils/datetime'
import { errorText } from '@/utils/errorText'
import { downloadFile } from '@/api/print'
import { subjectTree } from '@/api/subject'
import { useLatestLoad } from '@/composables/useLatestLoad'
import {
  compareBook, getAccountSettings, listDeclarations, removeDeclaration,
  saveAccountSettings, uploadDeclaration,
} from '@/api/taxdecl'
import { pickPdfs, uploadFolder } from './folder_upload'
import {
  changedItems, compareSections, diffSign, formShort, moneyText, periodBadge,
  periodText, rowState, settingsDraft as buildSettingsDraft, settingsYearOptions,
  settingsGroups as groupSettings, splitNotices,
  subjectOptions as buildSubjectOptions, summarize,
  caliberLabel,
} from './taxdecl_view'

const store = useSessionStore()
let alive = true

onBeforeUnmount(() => {
  alive = false
})

const declarations = ref([])
const result = ref({ rows: [], notices: [], diff_count: 0, book_name: '' })
// 默认只看要核对的：160 行里 102 行相等，先看差额与缺数。缺数不是 0，不能被筛掉。
const onlyDiff = ref(true)
const loaded = ref(false)
const { loading, error: loadError, run, isStale, invalidate } =
  useLatestLoad('taxdecl/refresh')
const archiveOpen = ref(false)
const warningsOpen = ref(false)
const warningsOf = ref(null)
const uploading = ref(false)
const exporting = ref(false)
const folderInput = ref(null)
const folderUploading = ref(false)
const folderProgress = ref('')
const folderFailures = ref([])
const removingId = ref(null)
const archiveBusy = computed(() => (
  uploading.value || folderUploading.value || removingId.value !== null
))
// 科目设置抽屉
const settingsOpen = ref(false)
const settingsPayload = ref({ year: 0, years: [], items: [] })
const settingsDraft = ref([])
const settingsYear = ref(0)
const savingSettings = ref(false)
const subjectOptions = ref([])
const {
  loading: settingsLoading,
  error: settingsError,
  run: runSettingsLoad,
  isStale: isSettingsStale,
  invalidate: invalidateSettings,
} = useLatestLoad('taxdecl/settings')
// 通用档（year=0）没有自己的科目表，选项列表得借用某一本年度的表来显示。
const subjectTreeYear = ref(null)

const canExport = computed(() => result.value.rows.length > 0)
const summary = computed(() => summarize(result.value, declarations.value))
const sections = computed(() => compareSections(result.value.rows, onlyDiff.value))
const noticeInfo = computed(() => splitNotices(result.value.notices))
// 没改过的项不提交：把没动过的项也写一遍，等于把当前生效值固化成
// 「覆盖」，以后改了内置默认也不生效了。
const settingsChangedKeys = computed(() => Object.keys(changedItems(settingsDraft.value)))
const settingsChanged = computed(() => settingsChangedKeys.value.length > 0)
const settingsChangedCount = computed(() => settingsChangedKeys.value.length)
const settingsGroups = computed(() => groupSettings(settingsDraft.value))

/** 结论带的大数字：先报差额，没有差额就报缺数，两者都无才是「对上了」。 */
const headline = computed(() => {
  // 加载失败不等于「没有数据」：别让空态替服务端故障撒谎。
  if (loadError.value && !summary.value.rowCount) {
    return { value: '—', title: '比对结果加载失败', tone: 'empty' }
  }
  if (!summary.value.rowCount) return { value: '—', title: '还没有可比对的申报表', tone: 'empty' }
  if (summary.value.diffCount) {
    return { value: summary.value.diffCount, title: '项差额待核对', tone: 'bad' }
  }
  if (summary.value.gapCount) {
    return { value: summary.value.gapCount, title: '项缺数待补', tone: 'warn' }
  }
  return { value: 0, title: '已比对项无差额', tone: 'ok' }
})

/** 档案按年分组；后端已按年、季倒序，Map 保序即可。 */
const archiveYears = computed(() => {
  const groups = new Map()
  for (const row of declarations.value) {
    const year = row.year || 0
    if (!groups.has(year)) groups.set(year, [])
    groups.get(year).push(row)
  }
  return [...groups.entries()].map(([year, rows]) => ({
    year,
    label: year ? `${year} 年` : '属期不明',
    rows,
  }))
})

const emptyText = computed(() => {
  if (loadError.value && !summary.value.rowCount) return '比对结果没有加载成功'
  if (!summary.value.rowCount) {
    return declarations.value.length
      ? `已归档 ${declarations.value.length} 份，但没有可参与比对的申报表`
      : '还没有上传过申报表'
  }
  if (onlyDiff.value && !summary.value.diffCount && !summary.value.gapCount) {
    return '全部比对项都没有差额'
  }
  return '当前筛选下没有差异'
})

async function refresh() {
  if (!store.bookId) {
    invalidate()
    declarations.value = []
    result.value = { rows: [], notices: [], diff_count: 0, book_name: '' }
    loadError.value = ''
    loaded.value = true
    loading.value = false
    return
  }
  const bookId = store.bookId
  let settled
  try {
    // 档案与比对是两条独立的链路：比对慢/超时不该把档案一起藏掉。
    settled = await run(() => Promise.allSettled([
      listDeclarations(bookId),
      compareBook(bookId),
    ]))
  } catch {
    return
  }
  if (isStale(settled)) return
  const [listResult, compareResult] = settled
  if (listResult.status === 'fulfilled') {
    declarations.value = listResult.value.items || []
  }
  if (compareResult.status === 'fulfilled') {
    result.value = compareResult.value
  }
  const errors = []
  if (listResult.status === 'rejected') {
    errors.push(`申报表档案：${errorText(listResult.reason, '加载失败')}`)
  }
  if (compareResult.status === 'rejected') {
    errors.push(`比对结果：${errorText(compareResult.reason, '加载失败')}`)
  }
  loadError.value = errors.join('；')
  loaded.value = true
}

function openArchive() {
  archiveOpen.value = true
}

function sourceLabel(source) {
  return { year: '本年度', generic: '通用', default: '默认' }[source] || '默认'
}

async function openSettings() {
  settingsOpen.value = true
  await loadSettings()
}

async function loadSettings() {
  const bookId = store.bookId
  const year = settingsYear.value
  if (!bookId) {
    invalidateSettings()
    settingsLoading.value = false
    return
  }
  let loadedSettings
  try {
    loadedSettings = await runSettingsLoad(async () => {
      const payload = await getAccountSettings(bookId, year)
      const options = await loadSubjectOptions(bookId, year, payload)
      return { payload, options }
    })
  } catch (e) {
    return
  }
  if (isSettingsStale(loadedSettings)) return
  settingsPayload.value = loadedSettings.payload
  settingsDraft.value = buildSettingsDraft(loadedSettings.payload)
  subjectTreeYear.value = loadedSettings.options.year
  subjectOptions.value = loadedSettings.options.items
}

/**
 * 科目下拉的选项来源：某一年的科目表。
 *
 * **通用档没有自己的科目表**（year=0），借最近一年那份来显示选项 ——
 * 通用设置本来就意味着「各年共用」，看到哪一年的表都行，能选到就够。
 */
async function loadSubjectOptions(bookId, selectedYear, payload) {
  const years = payload.years || []
  const year = selectedYear !== 0
    ? selectedYear
    : (years.length ? years[years.length - 1] : null)
  if (!year) return { year: null, items: [] }
  try {
    const tree = await subjectTree(bookId, { year, include_inactive: true })
    return { year, items: buildSubjectOptions(tree) }
  } catch (e) {
    return { year, items: [] }
  }
}

async function saveSettings() {
  if (!alive) return
  if (settingsLoading.value || savingSettings.value) return
  const changed = changedItems(settingsDraft.value)
  if (!Object.keys(changed).length) return
  const bookId = store.bookId
  const year = settingsYear.value
  savingSettings.value = true
  try {
    const payload = await saveAccountSettings(bookId, year, changed)
    if (!alive) return
    ElMessage.success('科目设置已保存')
    if (store.bookId === bookId && settingsYear.value === year) {
      settingsPayload.value = payload
      settingsDraft.value = buildSettingsDraft(payload)
    }
    if (store.bookId === bookId) {
      // 设置改了账面数怎么算 —— 比对结果要跟着重算。
      await refresh()
    }
  } catch (e) {
    if (alive) ElMessage.error(errorText(e, '保存失败'))
  } finally {
    savingSettings.value = false
  }
}

async function confirmDiscardSettings(actionLabel) {
  if (!store.canWrite || !settingsChanged.value) return true
  try {
    await ElMessageBox.confirm(
      `科目设置还有 ${settingsChangedCount.value} 项未保存，${actionLabel}后会丢失。确定继续吗？`,
      '科目设置未保存',
      { type: 'warning', confirmButtonText: '放弃修改', cancelButtonText: '留下来保存' }
    )
    return true
  } catch {
    return false
  }
}

async function onSettingsYearPick(nextYear) {
  if (nextYear === settingsYear.value) return
  if (!await confirmDiscardSettings('切换生效年度')) return
  settingsYear.value = nextYear
  await loadSettings()
}

let allowSettingsClose = false
watch(settingsOpen, async (open, prev) => {
  if (open || !prev || allowSettingsClose || savingSettings.value) return
  if (!store.canWrite || !settingsChanged.value) return
  // 任何途径（取消按钮/遮罩/ESC）关闭抽屉且有未保存改动时先保住抽屉并确认。
  settingsOpen.value = true
  if (await confirmDiscardSettings('关闭抽屉')) {
    allowSettingsClose = true
    settingsOpen.value = false
    allowSettingsClose = false
  }
})

/** 全部恢复默认：清空这一档的设置（清空 = 删掉覆盖 = 回内置默认）。 */
function resetSettings() {
  for (const item of settingsDraft.value) item.codes = []
}

function showWarnings(row) {
  warningsOf.value = row
  warningsOpen.value = true
}

async function doUpload({ file }) {
  if (!alive || uploading.value || folderUploading.value || removingId.value !== null) return
  const bookId = store.bookId
  if (!bookId) return
  uploading.value = true
  try {
    await uploadDeclaration(bookId, file)
    if (!alive) return
    // **不弹提示**：上传成没成功，档案列表自己看得见（成功就多一行，
    // 失败就还是原来那些）—— 弹个「已入库」没人看，报错了也没人管。
    if (store.bookId === bookId) await refresh()
  } catch (e) {
    if (alive) console.error('上传申报表失败', e)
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
  if (!alive) return
  const input = event.target
  const files = Array.from(input.files || [])
  input.value = '' // 允许连续选同一个文件夹
  if (uploading.value || folderUploading.value || removingId.value !== null) return
  const bookId = store.bookId
  if (!bookId || !pickPdfs(files).length) {
    if (bookId && typeof ElMessage !== 'undefined') ElMessage.warning('所选文件夹里没有 PDF 文件')
    return
  }
  if (typeof folderFailures !== 'undefined') folderFailures.value = []
  folderUploading.value = true
  try {
    const { failed } = await uploadFolder(files, {
      upload: (file) => {
        if (!alive) return Promise.reject(new Error('页面已离开'))
        return uploadDeclaration(bookId, file)
      },
      onProgress: (done, all) => {
        if (alive) folderProgress.value = `正在上传 ${done}/${all}`
      },
    })
    if (!alive) return
    if (failed.length && typeof folderFailures !== 'undefined') {
      folderFailures.value = failed
    }
    if (store.bookId === bookId) await refresh()
  } finally {
    folderUploading.value = false
    folderProgress.value = ''
  }
}

async function doRemove(row) {
  if (!alive || removingId.value !== null || uploading.value || folderUploading.value) return
  const bookId = store.bookId
  if (!bookId) return
  const declarationId = row.id
  removingId.value = declarationId
  try {
    const duplicated = declarations.value.some((other) => other.id !== row.id
      && other.form === row.form && other.year === row.year && other.quarter === row.quarter)
    try {
      await ElMessageBox.confirm(
        `删除「${row.filename}」的存档？已入库的解析结果会一并删掉，可以重新上传。`
        + (duplicated ? '同一属期同一表型还有另一份，比对只用最近入库的一份。' : ''),
        '删除申报表', { type: 'warning' })
    } catch { return }
    if (!alive) return
    if (store.bookId !== bookId) return
    try {
      await removeDeclaration(bookId, declarationId)
      if (!alive) return
      if (store.bookId === bookId) await refresh()
    } catch (e) {
      if (alive) {
        const detail = errorText(e, '删除失败')
        ElMessage.error(store.bookId === bookId ? detail : `原账套：${detail}`)
      }
    }
  } finally {
    if (removingId.value === declarationId) removingId.value = null
  }
}

async function doExport() {
  if (exporting.value || !store.bookId) return
  const bookId = store.bookId
  const diffOnly = onlyDiff.value
  const bookName = result.value.book_name || '账套'
  exporting.value = true
  try {
    // 导出跟随当前视图：只看需核对时导差额 + 缺数，看全部时导全部。
    await downloadFile('/taxdecl/export', {
      book_id: bookId, only_diff: diffOnly,
    }, `${diffOnly ? '税务申报需核对' : '税务申报比对'}_${bookName}.xlsx`)
  } finally {
    exporting.value = false
  }
}

// 顶栏换账套就整页换数 —— 比对结果只属于当前这本账。
// 先清空再加载：新账套名下不能出现上一本账的行。
watch(() => store.bookId, () => {
  invalidateSettings()
  settingsLoading.value = false
  archiveOpen.value = false
  warningsOpen.value = false
  settingsOpen.value = false
  onlyDiff.value = true
  declarations.value = []
  result.value = { rows: [], notices: [], diff_count: 0, book_name: '' }
  loaded.value = false
  refresh()
})
onMounted(refresh)
</script>

<style scoped>
.taxdecl {
  --ink: #182230;
  --muted: #728094;
  --faint: #9aa5b4;
  --line: #e8edf3;
  --danger: #dc2626;
  --danger-bg: #fef2f2;
  --warn: #b45309;
  --warn-bg: #fffbeb;
}

.head-actions { display: flex; align-items: center; gap: 10px; }
.count-badge {
  margin-left: 5px;
  padding: 0 7px;
  border-radius: 999px;
  background: var(--cwq-surface-hover, #eef1f6);
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.load-error { margin-bottom: 12px; }

/* ---- 结论带 ---- */
.summary {
  display: flex;
  align-items: center;
  gap: 18px;
  margin-bottom: 14px;
  padding: 20px 22px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: #fff;
  box-shadow: 0 1px 2px rgba(27, 44, 72, 0.04), 0 8px 24px rgba(27, 44, 72, 0.05);
}
.sum-figure {
  min-width: 58px;
  text-align: right;
  font-size: 34px;
  font-weight: 650;
  line-height: 1;
  letter-spacing: -0.02em;
  color: var(--ink);
  font-variant-numeric: tabular-nums;
}
.sum-figure.bad { color: var(--danger); }
.sum-figure.warn { color: var(--warn); }
.sum-figure.empty { color: var(--faint); }
.sum-copy { flex: 1; min-width: 0; }
.sum-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 14px;
  font-weight: 600;
  color: var(--ink);
}
.sum-ok { color: var(--cwq-ok, #16a34a); font-size: 18px; }
.sum-sub {
  margin-top: 5px;
  font-size: 12px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}
.sum-side {
  display: flex;
  align-items: center;
  gap: 12px;
  flex: none;
}
.sum-uploaded { font-size: 12px; color: var(--faint); white-space: nowrap; }

/* ---- 工作底稿 ---- */
.compare {
  padding: 0;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: #fff;
  box-shadow: 0 1px 2px rgba(27, 44, 72, 0.04), 0 8px 24px rgba(27, 44, 72, 0.05);
  /* 不能 overflow:hidden：属期表头要 sticky。 */
}
.compare-head {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 16px 22px;
  border-bottom: 1px solid var(--line);
}
.compare-title { display: flex; align-items: baseline; gap: 10px; min-width: 0; }
.compare-title .title { font-size: 15px; font-weight: 650; color: var(--ink); }
.compare-title .hint { font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }
.compare-head .el-switch { margin-left: auto; }

.notice-bar {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 11px 22px;
  border-bottom: 1px solid var(--line);
  background: #fffdf5;
}
.blocker {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  font-size: 14px;
  line-height: 1.6;
  color: var(--warn);
}
.blocker .el-icon { margin-top: 2px; flex: none; }
.notice-link {
  align-self: flex-start;
  padding: 0;
  border: 0;
  background: none;
  color: var(--cwq-primary, #2563eb);
  font-size: 14px;
  cursor: pointer;
}
.notice-link:hover { text-decoration: underline; }

.compare-body { min-height: 220px; }
.period + .period { border-top: 1px solid var(--line); }
.period-head {
  position: sticky;
  top: 0;
  z-index: 2;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 11px 22px;
  background: #fff;
  border-bottom: 1px solid #f0f3f7;
}
.period-name { font-size: 13px; font-weight: 650; color: var(--ink); }
.period-badge {
  padding: 2px 8px;
  border-radius: 999px;
  background: #f2f5f9;
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.period-badge.bad { background: var(--danger-bg); color: var(--danger); }
.period-badge.warn { background: var(--warn-bg); color: var(--warn); }
.period-total { font-size: 11.5px; color: var(--faint); font-variant-numeric: tabular-nums; }

.group-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 9px 22px 5px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--muted);
}
.group-head .gcount { font-weight: 500; color: var(--faint); }

.rows { padding-bottom: 4px; }
.crow {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 180px 180px 160px;
  gap: 16px;
  align-items: center;
  padding: 9px 22px;
  border-top: 1px solid #f6f8fa;
}
.rows .crow:first-child { border-top: 0; }
.crow.diff {
  background: linear-gradient(90deg, rgba(220, 38, 38, 0.045), rgba(220, 38, 38, 0) 55%);
  box-shadow: inset 3px 0 0 var(--danger);
}
.crow.gap {
  background: linear-gradient(90deg, rgba(180, 83, 9, 0.05), rgba(180, 83, 9, 0) 55%);
  box-shadow: inset 3px 0 0 #d97706;
}
.crow.single { background: #fbfcfe; }

.cell-name { min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.cell-name .name { font-size: 13px; font-weight: 500; line-height: 1.4; color: var(--ink); }
.cell-name .note {
  font-size: 11px;
  line-height: 1.4;
  color: var(--faint);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cell-amt {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 2px;
  min-width: 0;
}
.cell-amt .label {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 10.5px;
  line-height: 1.2;
  color: var(--muted);
}
.cell-amt .num {
  font-size: 13px;
  line-height: 1.3;
  color: var(--ink);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.cell-judge { display: flex; justify-content: flex-end; min-width: 0; }
.pill {
  display: inline-flex;
  align-items: center;
  padding: 3px 9px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.pill.diff { color: var(--danger); background: var(--danger-bg); }
.pill.gap { color: var(--warn); background: var(--warn-bg); }
.single { font-size: 11.5px; color: var(--faint); white-space: nowrap; }
.same { font-size: 12px; color: var(--faint); font-variant-numeric: tabular-nums; }

/* ---- 档案抽屉 ---- */
.drawer-head { display: flex; align-items: baseline; gap: 10px; }
.drawer-head strong { font-size: 16px; font-weight: 650; color: var(--ink); }
.drawer-head .muted { font-size: 12px; color: var(--muted); }

/* ---- 科目设置抽屉 ---- */
.settings-scope {
  padding: 12px 14px;
  margin-bottom: 14px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: #f8fafc;
}
.scope-row { display: flex; align-items: center; gap: 12px; }
.scope-label {
  flex: none;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
}
.scope-select { width: 220px; }
.scope-note {
  margin: 8px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--muted);
}
.settings-error { margin: 0 0 12px; }
.settings-body { min-height: 200px; padding-bottom: 4px; }

/* 分组标题：把 13 项分成「算税的」与「算利润的」两堆 —— 两类口径不同，
   混在一起最容易配错。 */
.group-title {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin: 18px 0 10px;
}
.group-title:first-child { margin-top: 0; }
.group-name {
  font-size: 13px;
  font-weight: 650;
  color: var(--ink);
  letter-spacing: 0.01em;
}
.group-desc {
  flex: 1;
  min-width: 0;
  font-size: 11.5px;
  color: var(--faint);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.group-count {
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--cwq-surface-hover, #eef1f6);
  color: var(--muted);
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  flex: none;
}

/* 一项一张卡：白底、圆角、细边 —— 比一条虚线分隔读起来清楚得多。 */
.setting-card {
  padding: 13px 14px 12px;
  margin-bottom: 10px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: #fff;
  box-shadow: 0 1px 2px rgba(27, 44, 72, 0.04);
  transition: border-color .15s ease, box-shadow .15s ease;
}
.setting-card:hover {
  border-color: #dbe3ee;
  box-shadow: 0 2px 10px rgba(27, 44, 72, 0.07);
}
.card-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 9px;
}
.card-name {
  font-size: 13.5px;
  font-weight: 650;
  color: var(--ink);
}
.card-caliber {
  padding: 1px 7px;
  border-radius: 5px;
  font-size: 11px;
  font-weight: 600;
  line-height: 1.6;
}
.card-caliber.accrual {
  background: #fff5e6;
  color: #b45309;
}
.card-caliber.balance {
  background: #e8f5ef;
  color: #167052;
}
.card-caliber.net {
  background: #eef2f8;
  color: #5a6b85;
}
.card-source {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  margin-left: auto;
  font-size: 11.5px;
  color: var(--muted);
}
.card-source .dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #a7b2c2;
}
.card-source.generic .dot { background: #e0a02a; }
.card-source.year .dot { background: #16a34a; }
.card-select { width: 100%; }
.card-hint {
  margin: 8px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--muted);
}
.card-default {
  margin: 5px 0 0;
  font-size: 11.5px;
  color: var(--faint);
  font-variant-numeric: tabular-nums;
}
.settings-foot {
  display: flex;
  align-items: center;
  gap: 12px;
}
.foot-note {
  font-size: 12px;
  color: var(--faint);
  font-variant-numeric: tabular-nums;
}
.foot-note.on { color: var(--cwq-primary, #2563eb); font-weight: 600; }
.foot-btns { display: flex; gap: 10px; margin-left: auto; }
.archive-tools {
  display: flex;
  align-items: center;
  gap: 10px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--line);
}
.folder-input { display: none; }
.progress-text { padding: 8px 0; font-size: 12px; color: var(--muted); }
.folder-fail-list { margin: 4px 0 0; padding-left: 18px; font-size: 12px; line-height: 1.7; }
.archive-body { padding-top: 4px; }
.archive-year-group + .archive-year-group { margin-top: 4px; }
.archive-year {
  position: sticky;
  top: 0;
  z-index: 1;
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 10px 0 6px;
  background: #fff;
  font-size: 12px;
  font-weight: 650;
  color: var(--ink);
}
.archive-year span { font-weight: 400; color: var(--faint); }
.filing {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 8px 0;
  border-top: 1px solid #f3f6f9;
}
.filing-main { flex: 1; min-width: 0; }
.filing-top { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
.filing-period { font-size: 12.5px; font-weight: 600; color: var(--ink); }
.filing-file {
  margin-top: 2px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  color: var(--faint);
}
.form-tag.form-VAT_SME { color: #1d4ed8; background: #eff4ff; border-color: #dbe7ff; }
.form-tag.form-CIT_PREPAY { color: #0f766e; background: #effcf9; border-color: #d5f5ef; }
.form-tag.form-CIT_ANNUAL { color: #7c3aed; background: #f6f2ff; border-color: #e9ddff; }
.warn-chip {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 1px 7px;
  border: 0;
  border-radius: 999px;
  background: var(--warn-bg);
  color: var(--warn);
  font-size: 11px;
  cursor: pointer;
}
.warn-chip:hover { background: #fef3c7; }
.filing-del { flex: none; color: var(--faint); }
.filing-del:hover { color: var(--danger); }

.warn-file { margin-bottom: 10px; font-size: 12px; color: var(--muted); word-break: break-all; }
.warn-item {
  padding: 6px 0;
  border-top: 1px solid #f3f6f9;
  font-size: 13px;
  line-height: 1.6;
  color: var(--ink);
}
</style>
