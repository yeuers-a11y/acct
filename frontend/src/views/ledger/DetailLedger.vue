<template>
  <div class="page">
    <div class="ledger-toolbar no-print">
      <div class="ledger-toolbar__row">
        <div class="ledger-toolbar__group ledger-toolbar__group--subject">
          <span class="ledger-toolbar__label">科目</span>
          <SubjectPicker v-model="subjectId" class="ledger-subject-picker"
                         :options="subjects" :allow-add="false" :select-parents="true"
                         placeholder="选择科目" @change="onSubjectChange" />
        </div>
        <div v-if="isComprehensive" class="ledger-toolbar__group ledger-toolbar__group--range">
          <span class="ledger-toolbar__label">子科目范围</span>
          <el-select v-model="fromSubjectId" class="ledger-range-select" @change="onFromSubjectChange">
            <el-option-group v-for="g in rangeGroups" :key="g.id" :label="g.name">
              <el-option v-for="s in g.items" :key="s.id" :label="s.name" :value="s.id" />
            </el-option-group>
          </el-select>
          <span class="ledger-toolbar__separator">至</span>
          <el-select v-model="toSubjectId" class="ledger-range-select" @change="onToSubjectChange">
            <el-option-group v-for="g in rangeGroups" :key="g.id" :label="g.name">
              <el-option v-for="s in g.items" :key="s.id" :label="s.name" :value="s.id" />
            </el-option-group>
          </el-select>
        </div>
      </div>
      <div class="ledger-toolbar__row ledger-toolbar__row--period">
        <div class="ledger-toolbar__group">
          <span class="ledger-toolbar__label">会计期间</span>
          <el-select v-model="fromId" class="ledger-period-select" @change="onPeriodChange('from')">
            <el-option v-for="p in yearPeriods" :key="p.id" :label="p.code" :value="p.id" />
          </el-select>
          <span class="ledger-toolbar__separator">至</span>
          <el-select v-model="toId" class="ledger-period-select" @change="onPeriodChange('to')">
            <el-option v-for="p in yearPeriods" :key="p.id" :label="p.code" :value="p.id" />
          </el-select>
        </div>
        <el-checkbox v-model="includeUnposted" label="包含未记账凭证" @change="onFilterChange" />
        <!-- 综合明细账跨月时才有意义（用户 2026-11-23 批注）：没动过的子科目整块收起。
             **只收屏幕**，导出与打印不受它影响 —— 所以它不进请求、不进本地副本的键。 -->
        <el-checkbox v-if="showOnlyMoved" v-model="onlyMoved" label="只显示有发生额"
                     @change="onOnlyMovedChange" />
        <div class="ledger-toolbar__actions">
          <el-button @click="previewHtml">打印预览</el-button>
              <el-button type="primary" :loading="exporting" :disabled="!store.bookId || !toId || exporting" @click="exportXlsx">导出 Excel</el-button>
        </div>
      </div>
    </div>

    <!-- 加载失败**不能**与「没有数据」同形：断网/超时时表格会空着，
         一条提示都没有的话，用户以为这个科目一整年没发生额（审计 §3.25）。 -->
    <el-alert v-if="loadError" type="error" :closable="false" show-icon class="mb"
              :title="`加载失败：${loadError}。请检查网络后重试。`" />

    <div class="card">
      <div class="report-head">
        <h2 class="report-title">明 细 账</h2>
        <div class="report-sub">
          {{ store.currentBook?.name }} · {{ data.subject?.code }} {{ data.subject?.name }}
          <template v-if="data.subject_range">
            · {{ data.subject_range.from.code }} 至 {{ data.subject_range.to.code }}
          </template>
          <template v-if="periodLabel"> · {{ periodLabel }}</template>
          <!-- 这一屏是**本地副本**时标出来：数据可能是几分钟/几天前的，
               用户得知道手上这份不是刚拉的，才知道该不该点顶栏那个刷新。 -->
          <template v-if="cachedAt"> · 缓存于 {{ cachedAtText }}</template>
        </div>
      </div>
      <!-- 明细账是唯一逐笔列凭证的账簿，所以只有它的凭证行能点。
           叶子列都用 min-width：Element Plus 会按最小宽度比例分配剩余空间；
           综合明细账十列最小宽度合计 828px，桌面账页里无需横向滚动。 -->
      <el-table :data="viewRows" border size="small" v-loading="loading"
                :row-class-name="rowClass" @row-click="openVoucher">
        <el-table-column :label="`${store.currentYear}年`" align="center">
          <el-table-column label="月" min-width="36" align="center" prop="month" />
          <el-table-column label="日" min-width="36" align="center" prop="day" />
        </el-table-column>
        <el-table-column label="凭证号" min-width="60">
          <template #default="{ row }">
            <button v-if="row.voucher_id" type="button" class="vno-link"
                    :title="`打开凭证 ${row.voucher_no}`"
                    @click.stop="openVoucher(row)">{{ row.voucher_no }}</button>
          </template>
        </el-table-column>
        <template v-if="data.comprehensive">
          <el-table-column prop="subject_code" label="科目编码" min-width="76" />
          <!-- 科目名有长有短（「银行存款—中国工商银行基本户」这类），
               固定宽度下只能截断。截断成省略号、悬停出全称，
               与全站其它表格一致（见 VoucherList 的摘要列）。 -->
          <el-table-column label="科目名称" min-width="108" prop="subjectText" show-overflow-tooltip />
        </template>
        <el-table-column label="摘要" min-width="156" prop="summary" show-overflow-tooltip />
        <el-table-column label="借方" min-width="104" align="right" prop="debitText" />
        <el-table-column label="贷方" min-width="104" align="right" prop="creditText" />
        <el-table-column label="方向" min-width="44" align="center" prop="direction" />
        <el-table-column label="余额" min-width="104" align="right">
          <template #default="{ row }"><b>{{ row.balanceText }}</b></template>
        </el-table-column>
        <template #empty><span class="muted">{{ emptyText }}</span></template>
      </el-table>

      <div class="ledger-pager no-print">
        <el-pagination
          layout="total, sizes, prev, pager, next"
          :total="totalRows"
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :page-sizes="[20, 50, 100, 200]"
        />
      </div>
    </div>

    <PrintDialog v-model="printVisible" :book-id="store.bookId" :path="printPath"
                 scope="DETAIL_LEDGER" :params="printParams" title="打印明细账"
                 :print-ranges="LEDGER_PRINT_RANGES"
                 v-model:range="printRange" v-model:skip-empty="printSkipEmpty" />
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import * as api from '@/api/ledger'
import * as subjectApi from '@/api/subject'
import { downloadFile } from '@/api/print'
import PrintDialog from '@/components/PrintDialog.vue'
import SubjectPicker from '@/components/SubjectPicker.vue'
import { useLatestLoad } from '@/composables/useLatestLoad'
import { FOREGROUND_REFRESH_EVENT } from '@/composables/useForegroundRefresh'
import { useUrlConditions } from '@/composables/useUrlConditions'
import { ledgerCache } from '@/data/ledgerCache'
import { useSessionStore } from '@/stores/session'
import { formatDateTime } from '@/utils/datetime'
import { reportNumber } from '@/utils/format'
import { MANUAL_REFRESH_EVENT } from '@/utils/manualRefreshEvent'
import { SUBJECT_CHANGED_EVENT } from '@/utils/bookChangeBroadcast'
import {
  LEDGER_PRINT_RANGES, PRINT_RANGE_CURRENT, SKIP_EMPTY_DEFAULT, ledgerPrintParams,
} from '@/utils/ledgerPrint'
import { alignRangeEnds, buildRangeGroups } from '@/utils/subjectRange'
import { onlyRowsWithMovement } from '@/utils/ledgerRows'

const store = useSessionStore()
const route = useRoute()
const router = useRouter()

/** 只有凭证行能点；期初余额、月合计和累计行都是计算行。 */
function clickable(row) { return !!row.voucher_id }
function rowClass({ row }) {
  if (clickable(row)) return 'row-voucher'
  if (row.kind === 'OPENING') return 'row-opening'
  if (row.kind === 'MONTH_TOTAL') return 'row-month-total'
  if (row.kind === 'YTD_TOTAL') return 'row-ytd-total'
  return ''
}
/**
 * 每格都调一次的函数，砍到一处算好。
 *
 *  以前月/日/摘要/借贷/余额/科目名全是模板里的函数调用 —— 一个来回刷新、
 * 一个勾选切换，都要按「行数 × 列数」重算一遍，其中科目名还要现拼全角空格。
 * 现在一次性算成视图行，computed 只在数据或页码真的变了时才重算。
 * 同时按页切片：一页 50 行，别把整段明细一次性铺进 DOM。
 */
const page = ref(1)
const pageSize = ref(50)
/** 屏幕上真正要排的行：「只显示有发生额」打开时先取景（规则见 utils/ledgerRows.js）。 */
const rowsToShow = computed(() => (showOnlyMoved.value && onlyMoved.value
  ? onlyRowsWithMovement(data.value.rows)
  : data.value.rows))
const totalRows = computed(() => rowsToShow.value.length)
const viewRows = computed(() => {
  const base = data.value.subject?.level || 1
  const start = (page.value - 1) * pageSize.value
  return rowsToShow.value.slice(start, start + pageSize.value).map((row) => ({
    ...row,
    month: String(row.voucher_date || row.period || '').slice(5, 7),
    day: row.voucher_date ? String(row.voucher_date).slice(8, 10) : '',
    // 累计行的标签由**后端**给（整年 12 月写「本年累计」，其余写「累　　计」，
    // 与总账同一套规则）。以前这里前端硬写「累　　计」，于是屏幕与纸上
    // 在整年那一行对不上 —— 纸上写本年累计、屏幕写累计。
    summary: row.summary || '',
    debitText: row.debit == null ? '' : reportNumber(row.debit),
    creditText: row.credit == null ? '' : reportNumber(row.credit),
    balanceText: row.balance == null ? '' : reportNumber(row.balance),
    subjectText: `${'　'.repeat(Math.max(0, (row.subject_level || 1) - base))}${row.subject_name || ''}`,
  }))
})
function openVoucher(row) {
  if (!clickable(row)) return
  router.push({ name: 'voucher-edit', params: { id: row.voucher_id } })
}
const subjects = ref([])
const subjectId = ref(null)
const fromSubjectId = ref(null)
const toSubjectId = ref(null)
const fromId = ref(store.periodId)
const toId = ref(store.periodId)
const data = ref({ rows: [] })
const selectedSubject = computed(() => subjects.value.find((s) => s.id === subjectId.value))
/**
 * 范围下拉按**上级科目**分组：组内就是同一级。
 *
 * 以前只列直接下级（用户 2026-11-03 批注：「明细账子科目只支持到2级科目，
 * 那我想查更详细的范围怎么办？要更细一些，每一级子科目都要可选」）——
 * 要看三级科目只能先把「科目」切到那个二级科目去，父科目一换，整本账的
 * 上下文跟着变了。现在每一级都在下拉里，组名就是它们的上级科目。
 */
const rangeGroups = computed(() => buildRangeGroups(subjects.value, subjectId.value))
/** 全部下级（任意层级），按科目表顺序。 */
const rangeSubjects = computed(() => rangeGroups.value.flatMap((g) => g.items))
/** 直接下级 —— 默认范围就是这一段。 */
const childSubjects = computed(() => {
  const root = selectedSubject.value
  if (!root) return []
  return rangeGroups.value.find((g) => g.id === root.id)?.items || []
})
const isComprehensive = computed(() => childSubjects.value.length > 0)
const periodLabel = computed(() => {
  const from = data.value.from_period?.slice(5, 7)
  const to = data.value.to_period?.slice(5, 7)
  if (!from || !to) return ''
  return from === to ? `${from}月` : `${from}月 至 ${to}月`
})
/** 未记账凭证也参与计算 —— 默认开。
 *
 *  月底集中记账之前，账上几乎全是未记账凭证；默认排除的话，
 *  明细账翻过去是「这个月一笔都没有」，看着像账丢了。
 *  真要核已入账的数据时再把这个勾去掉。 */
const includeUnposted = ref(true)

/**
 * 「只显示有发生额」：只在**综合明细账 + 起止跨月**时出现（用户 2026-11-23 批注）。
 *
 *  这种查询一个父科目下面几十个子科目、每人七个月的期初/合计/累计，
 *  其中大半整段一笔没动 —— 一屏里成百行零，真正有数的科目被埋掉。
 *  **纯屏幕取景**：不改变取数、不改变本地副本、不改变导出与打印。
 *  默认打开（用户要求），取消勾选就恢复完整明细。
 */
const showOnlyMoved = computed(() => isComprehensive.value && fromId.value !== toId.value)
const onlyMoved = ref(true)

/** 起止只列**顶栏那个年份**的期间。
 *
 *  列全部年份时，顶栏停在 2027、这个下拉里却能翻出 2026-06 ——
 *  两处对不上，而且翻到别的年份算出来的数跟顶栏说的不是一本账。
 */
const yearPeriods = computed(() => store.periodsOfYear(store.currentYear))

/** 科目编码 ↔ id。 */
function subjectIdOf(code) { return subjects.value.find((s) => s.code === code)?.id ?? null }
function subjectCodeOf(id) { return subjects.value.find((s) => s.id === id)?.code || '' }
/** 期间编码 ↔ id（编码是「2027-01」这种）。 */
function periodIdOf(code) { return yearPeriods.value.find((p) => p.code === code)?.id ?? null }
function periodCodeOf(id) { return yearPeriods.value.find((p) => p.id === id)?.code || '' }

/**
 * 条件 ↔ URL。
 *
 * 标签栏不做 keep-alive：切走再切回来就是组件重建，条件只活在组件里的话，
 * 回来必然是默认值 —— 那就是「查询参数被重置」这个毛病。所以条件住进 URL，
 * 标签栏记的完整地址带着它，回来照常重新取数（数据不旧），用的还是原来那组条件。
 *
 * **URL 里放编码，不放 id。** 科目表每个年度各有一份（后端迁移 0032），
 * 编码跨年度不变，id 每年都换 —— 放 id 的话，换个年度再点回标签就指空了。
 */
const { restore, sync: syncUrlConditions } = useUrlConditions({
  subject: { type: 'str', get: () => subjectCodeOf(subjectId.value), set: (c) => { const id = subjectIdOf(c); if (id) subjectId.value = id } },
  // 子科目范围只有选了父科目才有意义，末级科目上就不带它
  subFrom: { type: 'str', get: () => (isComprehensive.value ? subjectCodeOf(fromSubjectId.value) : ''), set: (c) => { const id = subjectIdOf(c); if (id) fromSubjectId.value = id } },
  subTo: { type: 'str', get: () => (isComprehensive.value ? subjectCodeOf(toSubjectId.value) : ''), set: (c) => { const id = subjectIdOf(c); if (id) toSubjectId.value = id } },
  from: { type: 'str', get: () => periodCodeOf(fromId.value), set: (c) => { const id = periodIdOf(c); if (id) fromId.value = id } },
  to: { type: 'str', get: () => periodCodeOf(toId.value), set: (c) => { const id = periodIdOf(c); if (id) toId.value = id } },
  unposted: { ref: includeUnposted, type: 'bool', def: true },
  // 取景开关也记在地址栏：它决定"看到多少"，跟条件一样得能带回来
  moved: { ref: onlyMoved, type: 'bool', def: true },
})

// ---------------------------------------------------------------------------
// 本地副本：条件、科目树、查询结果（data/ledgerCache.js）
//
// 这一页是高频页，用户 2026-11-23 定的规矩：**进页面不发请求**，
// 数据用本地那份；只有改筛选条件、或者点了顶栏那个刷新按钮，才回后端。
// 「网页刷新也不能破坏本地缓存」—— 所以副本落的是 localStorage，不是内存。
// ---------------------------------------------------------------------------

/** 当前这一组条件（**编码**，跟地址栏上的一致）。 */
function currentConditions() {
  return {
    subject: subjectCodeOf(subjectId.value),
    // 子科目范围只有选了父科目才有意义，末级科目上不带它
    subFrom: isComprehensive.value ? subjectCodeOf(fromSubjectId.value) : '',
    subTo: isComprehensive.value ? subjectCodeOf(toSubjectId.value) : '',
    from: periodCodeOf(fromId.value),
    to: periodCodeOf(toId.value),
    unposted: includeUnposted.value,
    moved: onlyMoved.value,
    pageSize: pageSize.value,
    page: page.value,
  }
}

/**
 * 缓存键：账套 + 这一组条件。
 *
 * **用编码不用 id**：科目表每个年度各有一份，id 每年都换（后端迁移 0032），
 * 编码跨年度不变 —— 用 id 分键的话，换个年度回来就一定落空（取不到也存不进）。
 */
function cacheKey() {
  const c = currentConditions()
  return JSON.stringify([store.bookId, c.subject, c.subFrom, c.subTo, c.from, c.to,
    c.unposted ? '1' : '0'])
}

/** 这一屏的数据是不是本地副本（0 = 刚拉的）。 */
const cachedAt = ref(0)
const cachedAtText = computed(() => (cachedAt.value
  ? formatDateTime(new Date(cachedAt.value).toISOString(), { seconds: false }).slice(5)
  : ''))

/** 条件写进本地。 */
function writeConditions() {
  // **年份要一起存**：期间是跨年不通用的（2026-10 在 2027 的期间表里不存在），
  // 换年后能不能接着用那组期间，看的就是这个年份。
  ledgerCache.writeConditions(store.bookId, store.currentYear,
    { ...currentConditions(), year: store.currentYear })
}

/**
 * 地址栏上**没有**的条件，从本地那份补上。
 *
 * **地址栏优先**：地址栏里带着的是用户（或标签）明确要的那一组；
 * 本地那份只是「上次用过什么」的备忘。用户从侧栏直接进来时地址栏是空的，
 * 这时本地那份才顶上（用户 2026-11-23：「离开了这个页面再进来又是恢复到了初始状态」）。
 *
 * @param {Object} got 地址栏上已经复原出来的那些键
 */
function applySavedConditions(got) {
  const saved = ledgerCache.readConditions(store.bookId, store.currentYear)
  if (!saved) return
  // 期间是**跨年不通用**的：本地那份是另一年留下的，起止期间取不了
  // （2026-10 在 2027 的期间表里根本不存在），就别硬套。
  const sameYear = saved.year === undefined || saved.year === store.currentYear
  if (got.subject === undefined && saved.subject) {
    const id = subjectIdOf(saved.subject)
    if (id) subjectId.value = id
  }
  if (got.subFrom === undefined && saved.subFrom) {
    const id = subjectIdOf(saved.subFrom)
    if (id) fromSubjectId.value = id
  }
  if (got.subTo === undefined && saved.subTo) {
    const id = subjectIdOf(saved.subTo)
    if (id) toSubjectId.value = id
  }
  if (sameYear && got.from === undefined && saved.from) {
    const id = periodIdOf(saved.from)
    if (id) fromId.value = id
  }
  if (sameYear && got.to === undefined && saved.to) {
    const id = periodIdOf(saved.to)
    if (id) toId.value = id
  }
  if (got.unposted === undefined && saved.unposted !== undefined) {
    includeUnposted.value = !!saved.unposted
  }
  if (got.moved === undefined && saved.moved !== undefined) {
    onlyMoved.value = !!saved.moved
  }
  // 每页多少行、翻到第几页：也是「上次那一眼的样子」
  if (saved.pageSize) pageSize.value = saved.pageSize
  if (saved.page) page.value = saved.page
}

/**
 * 条件存进本地：下次从侧栏进来（地址栏上没有条件）能接着用。
 *
 * **复原完成之前不写**（与 useUrlConditions 的 armed 一个道理）：
 * 页面初始化时先给科目塞默认值（1001），那一刻要是照着默认值写下去，
 * 用户上次填的那组条件就被默认值顶掉了 —— 正好把要修的毛病又造一遍。
 */
const conditionsArmed = ref(false)
watch(() => JSON.stringify(currentConditions()), () => {
  if (!conditionsArmed.value) return
  writeConditions()
})

/**
 * 顶栏那个「刷新当前页」按钮（挨着「收起菜单」那个）：本地副本要作废。
 *
 * 壳层只发信号（utils/manualRefreshEvent.js），作废哪一份由这一页自己决定 ——
 * 别的页有别的本地副本，壳层不该知道。作废的是**数据与科目树**；
 * **条件留着** —— 刷的是数据，不是人填的筛选条件。
 */
function onManualRefresh() {
  // **在途的那一趟先作废**：它取的是「点刷新之前」的数，回来要是比新那一趟晚，
  // 就会把旧数写回本地副本 —— 用户点了刷新，下次进页面看到的还是旧的。
  invalidate()
  ledgerCache.invalidateBook(store.bookId)
}

/** 起止必须落在顶栏那个年份里；落空了就回到顶栏当前那一期。
 *
 *  顶栏换年份时原来那个期间 id 不在新列表里，el-select 会显示成空白或裸 id，
 *  传出去就是一个不属于当前年份的下界/上界 —— 页面看着正常，账算的是另一年。 */
function anchorPeriods() {
  const pool = yearPeriods.value
  // **手上这批期间不属于当前账套时，一个都不能用**（见 stores/session.js
  // 里那个同步 watcher：切账套的同一瞬，旧账套的期间就被清掉了）。
  //
  // 「期间池非空」这道闸**不够**：切账套那一瞬，池子里装着的还是**上一本账**
  // 的期间（非空！），照着它发请求，后端按 book_id 一查就 404
  // 「会计期间不存在」—— 2026-11-28 生产实测，用户在页面上看到的就是这条红字。
  if (!store.periodsReady || !pool.length) {
    fromId.value = null
    toId.value = null
    return
  }
  const cur = pool.some((p) => p.id === store.periodId) ? store.periodId : pool[0].id
  if (!pool.some((p) => p.id === fromId.value)) fromId.value = cur
  if (!pool.some((p) => p.id === toId.value)) toId.value = cur
}

/**
 * 这个期间 id 是不是**当前账套**的。
 *
 *  判据是 store 手上那批期间（`periodsReady` 为真时，它就是当前账套的）。
 *  注意别拿 `yearPeriods`（顶栏那个年份的子集）当判据 ——
 * 跨年度的期间也是当前账套的，用子集判会把合法的期间判成「不属于这本账」。
 */
function periodBelongsToBook(id) {
  return store.periods.some((p) => p.id === id)
}

/** 只认最新一趟：期间/科目下拉连点时，旧响应不许覆盖新数据。 */
const { loading, error: loadError, run, isStale, invalidate } =
  useLatestLoad('ledger/detail')

async function load(opts) {
  // **opts 可能是模板传进来的事件对象**（@change="load"），所以按 === true 判。
  const silent = opts?.silent === true
  // **这一页已经不在屏上了**（切走明细账页、切账套重挂、刷新）：
  // 一个查询都不发。发出去也是白发 —— 回来的数写进一个没人看的页面。
  if (!alive) return
  if (!store.bookId || !subjectId.value) return
  // **期间还没到位（切账套那一瞬）就不查** —— 见 anchorPeriods 那段：
  // 手上那批期间可能还是上一本账的，拿它的 id 去查新账套，后端一律 404。
  if (!store.periodsReady) return
  // **科目树还是上一本账的**（换账套时正在重拉）：树里的 id 属于别的账套，
  // 后端会 404「科目不存在」。树没换好之前，一个查询都不发。
  if (subjectsBookId !== store.bookId) return
  // **科目树还是上一年的**：科目表每个年度各有一份，id 每年都换。
  // 顶栏换年份时，**旧的那个页面实例**（重挂前它还活着，见 MainLayout 的
  // viewKey 与 Suspense）手里握着上一年的树，而期间已经是新一年的了 ——
  // 后端拿止期所在年度去校验科目，年份对不上就 404「科目不存在」。
  //
  // 生产实测（2026-11-28）：账套 37、科目 56582（**2024** 年的那张表）
  // 配期间 1273（**2026** 年）→ 404，日志里同一形状出现了 8 组。
  //
  // 换年份一定换期间（store.setYear 走的是 setPeriod），而期间一变
  // viewKey 就变 → 整个页面重挂 → 新实例 onMounted 里按新年度重拉树。
  // 所以这里**只挡不救**：挡住这一个还在路上的旧实例就够了。
  if (subjectsYear !== (Number(store.currentYear) || 0)) return
  // 期间还没灌完就查，后端会拿**它自己默认的那一期**当上下界 ——
  // 请求里压根没有 from/to，回来的数是另一段区间，页面上看着还像那么回事。
  // 与其先显示一个错的再纠正，不如等 store.periods 到位（下面的 watch 会再触发一次）。
  if (!yearPeriods.value.length) return
  // **起止期间必须属于当前账套**：期间是账套的属性。
  // 手上的 id 不是当前账套的期间 —— 拿它去查，后端按 book_id 一查就是
  // 404「会计期间不存在」。
  //
  // 上一道闸（periodsReady / 树是哪本账的）只管**这一瞬的全局状态**，
  // 管不了**这一页自己手里攥着的两个 id**：
  // 组件被卸载后 watch 一起销毁，没人再校正它们；而事件监听还活着
  // （见上面 alive 那段），于是它每 30 秒拿这份陈年的 id 发一趟查询。
  //
  // 生产实测（2026-12-10）：账套 31 的期间 **965** 拿到账套 30 上查，
  // 32 次 404「会计期间不存在」。
  //
  // 落在池子外就**先把条件校正了**（anchorPeriods 会落到当前账套当前那一期），
  // 校正不了（期间还没到位）就这一趟不发 —— 宁可晚一趟，也不能发一趟错的。
  if (!periodBelongsToBook(fromId.value) || !periodBelongsToBook(toId.value)) {
    anchorPeriods()
    if (!periodBelongsToBook(fromId.value) || !periodBelongsToBook(toId.value)) return
  }
  // **键在发请求时就算好**：这一趟回来的时候条件可能已经变了（顶栏换了期间、
  // 科目换了），那时候再算就等于把**旧条件**的数写进**新条件**的键下 ——
  // 下次进这一页，筛选条件与表里的数对不上，界面上却看不出哪里不对。
  const key = cacheKey()
  let d
  try {
    d = await run(() => api.detail(store.bookId, {
      subject_id: subjectId.value, from_period_id: fromId.value, period_id: toId.value,
      from_subject_id: isComprehensive.value ? fromSubjectId.value : undefined,
      to_subject_id: isComprehensive.value ? toSubjectId.value : undefined,
      include_unposted: includeUnposted.value
    }), { silent })
  } catch (e) {
    // 加载失败**不是**「没有数据」：这两件事在页面上长得一模一样。
    // 拦截器已经弹过提示了，这里只要别让它变成一个没人接的 rejection ——
    // 页面上 data 保持原样，顶部由 loadError 挂一条「加载失败」。
    // 以前这里一声不吭：断网/超时后表格空着、零提示，
    // 用户以为这个科目一整年没发生额（审计 §3.25）。
    return
  }
  // 过期的那一趟：条件早就被改掉了，写进去就是「表里的数对不上顶栏的期间」。
  if (isStale(d)) return
  // 条件在途中变了（这一趟是**另一组条件**的数）：不上屏，也不落本地 ——
  // 落下去就等于把旧条件的数存进了新条件的键下。
  if (key !== cacheKey()) return
  applyData(d)
  // 这一份是刚拉回来的，不是缓存 —— 页头上那个「缓存于」标记要收掉。
  cachedAt.value = 0
  // 落一份到本地：下次进这一页（或者按 F5）直接从本地上屏，不发请求。
  ledgerCache.writeData(store.bookId, key, d)
}

/** 把一份数据摆到页面上（取回来的与本地副本走同一条路）。 */
function applyData(d) {
  data.value = d
  // 换到行数更少的区间时，原来那页可能已经不存在了 —— 停在越界的页码上
  // 就是一张空表，看着像「这个期间一笔都没有」。按**屏幕上排出来的行**算。
  const maxPage = Math.max(1, Math.ceil(totalRows.value / pageSize.value))
  if (page.value > maxPage) page.value = maxPage
}

/**
 * 这一屏的数据：**本地有就用本地的，没有才问后端**。
 *
 *  走这条路的只有两处：页面刚挂上、以及「账套/年份/期间到位」之后。
 *  条件没变就别再问后端 —— 用户 2026-11-23 的规矩是「只有变更筛选条件、
 *  或手动点刷新按钮时，才向后端请求最新的数据」。
 *
 *  改筛选条件走的还是 load()（一定要拿最新的那一份）。
 */
/**
 * 取数：**先看本地那份**，没有才问后端。
 *
 * 本地那份是**带版本**的（data/ledgerCache.js + data/localVersion.js）：
 * 账动过了（记了凭证、改了期初、改了科目），版本对不上，这份缓存就不作数 ——
 * 于是「进页面不刷新」与「数据是新的」两件事同时成立。
 *
 * @param {{force?: boolean}} opts force：不顾本地那份，直接问后端
 *   （账在别处变了、这一页已经开着，得把屏上的旧数换掉）。
 */
async function ensureData(opts = {}) {
  // 期间还没灌完就别查（理由见 load 里那段）：这时候算出来的键是错的，
  // 拿它去本地找也是白找 —— 等下面的 watch 再来一趟。
  if (!store.periodsReady || !yearPeriods.value.length) return
  const hit = opts.force ? null : ledgerCache.readData(cacheKey())
  if (hit) {
    applyData(hit.payload)
    cachedAt.value = hit.savedAt
    return
  }
  await load()
}

/** 条件变了就回第一页：停在原来那页会看着像「明细少了」。 */
function onFilterChange() { page.value = 1; load() }

/** 取景开关只动屏幕，不重新取数；页码回到第一页（行数可能少了很多）。 */
function onOnlyMovedChange() { page.value = 1 }

/** 空表时说的话要分得清「没选科目」和「选中的区间确实一笔没有」。 */
const emptyText = computed(() => {
  if (showOnlyMoved.value && onlyMoved.value && data.value.rows.length) {
    return '所选期间内没有发生额'
  }
  if (isComprehensive.value || subjectId.value) return '所选期间内没有数据'
  return '请先选择科目'
})

/**
 * 起止倒置时把另一头一起带过去。
 *
 * 后端对倒置区间直接 400（「起始期间不能晚于结束期间」），屏幕上只剩一条红提示，
 * 表还是上一份数据 —— 用户根本不知道自己刚点的是什么。
 * 用户动的是哪一头，就让哪一头说了算，另一头跟上去。
 * （科目余额表那边是同一套做法，见 BalanceSheet.onFromChange。）
 */
function onPeriodChange(which) {
  const from = yearPeriods.value.find((p) => p.id === fromId.value)
  const to = yearPeriods.value.find((p) => p.id === toId.value)
  if (from && to && from.ord > to.ord) {
    if (which === 'from') toId.value = fromId.value
    else fromId.value = toId.value
  }
  onFilterChange()
}

function resetSubjectRange() {
  fromSubjectId.value = childSubjects.value[0]?.id ?? null
  toSubjectId.value = childSubjects.value.at(-1)?.id ?? null
}

/**
 * 子科目范围只**补位**，不覆盖已经定好的那一段。
 *
 *  用户自己拉过的那一段（从 URL 带回来的）得留着；
 *  不属于当前科目的（换了科目、换了年度）才补回整段。
 */
function alignSubjectRange() {
  const kids = childSubjects.value
  if (!kids.length) { fromSubjectId.value = null; toSubjectId.value = null; return }
  if (!rangeSubjects.value.some((s) => s.id === fromSubjectId.value)) fromSubjectId.value = kids[0].id
  if (!rangeSubjects.value.some((s) => s.id === toSubjectId.value)) toSubjectId.value = kids[kids.length - 1].id
  // URL 里带来的一对可能来自不同的支 —— 两端必须同一级
  const fixed = alignRangeEnds(subjects.value, rangeGroups.value,
    fromSubjectId.value, toSubjectId.value, 'from')
  fromSubjectId.value = fixed.fromId
  toSubjectId.value = fixed.toId
}

function onSubjectChange() {
  resetSubjectRange()
  page.value = 1; load()
}

/**
 * 两端必须**同一支**（同一个上级科目 ⇒ 同一级，用户 2026-11-03 批注）。
 *
 * 用户动了哪一头，另一头就跟到那一支去 —— 与倒置时「带过去」是同一个做法。
 * 跨支的区间后端直接 400，屏幕上让它先动起来比弹一条红提示有用。
 */
function alignRangeEndsHere(changed) {
  const fixed = alignRangeEnds(subjects.value, rangeGroups.value,
    fromSubjectId.value, toSubjectId.value, changed)
  fromSubjectId.value = fixed.fromId
  toSubjectId.value = fixed.toId
}

function onFromSubjectChange() {
  alignRangeEndsHere('from')
  page.value = 1; load()
}

function onToSubjectChange() {
  alignRangeEndsHere('to')
  page.value = 1; load()
}

/**
 * 科目树：先看本地那份，没有才问后端。
 *
 * 摊平时**把 children 扔掉** —— 页面要的是「一张带 parent_id 的平表」，
 * 子树留着只是白占地方（本地那份要落盘）。扔掉之后本地那份与现拉的那份
 * 形状完全一样，页面分不出差别。
 *
 * **换账套时的那一趟要防一手**：拉树要等网络，这中间顶栏可能已经换了账套。
 * 那份树是**旧账套**的 —— 写进当前账套的缓存，就是给后来的自己埋雷
 * （用户 2026-11-23 报的那条：筛选栏里搜不到刚建出来的科目，
 * 展开一个上级，下级也是旧的）。所以请求期间换了账套，这份结果直接扔掉。
 *
 * @param {{keepSelection?: boolean}} opts keepSelection：重拉时**不重置**
 *   当前选中的科目 —— 外部变更（别的标签页改了科目表）触发的重拉，
 *   不能把用户刚选好的筛选条件踢掉。
 * @returns {Promise<boolean>} 树换好了没有。**换没好就不能发查询** ——
 *   树还是上一本账的时候，树里的科目 id 拿去查新账套，后端 404「科目不存在」。
 */
/**
 * 拉树的代次守卫。
 *
 * 同账套同年度连点两次「科目表已变」事件（外部变更 + watch 各来一趟）时，
 * 两趟请求并发：先发的那一趟后到，不仅会把**旧树**写上屏，还会
 * `writeTree` 进本地副本——下次进页面读到的就是这份旧树，
 * 筛选栏里新科目又搜不到（用户 2026-11-23 报的那条原样复活）。
 * 只有最新一趟配落 subjects / subjectsBookId / subjectsYear 与缓存；
 * 过期那一趟什么都不碰，连缓存也不写。
 */
let subjectsSeq = 0

async function loadSubjects(opts = {}) {
  const keepSelection = opts.keepSelection === true
  const seq = ++subjectsSeq
  const bookId = store.bookId
  const year = store.currentYear
  const cached = ledgerCache.readTree(bookId, year)
  if (cached && seq === subjectsSeq) {
    subjects.value = cached
    subjectsBookId = bookId
    subjectsYear = Number(year) || 0
    if (!keepSelection) pickDefaultSubject()
    return true
  }
  // **年度必带**：科目表每个年度各有一份（后端迁移 0032）
  const tree = await subjectApi.subjectTree(
    bookId, { include_inactive: true, year })
  // 拉树这段时间里换了账套：这份树是别的账套的，扔掉（下面的 watch 会重来一次）。
  // 换了年度同样扔——手里那份是上一年的树，落进当年的键就是张冠李戴。
  // 过期那一趟（同账套同年度的旧请求后到）也扔：不写屏、不写缓存。
  if (seq !== subjectsSeq || store.bookId !== bookId || store.currentYear !== year) return false
  const flatten = (nodes, parentId = null) => nodes.flatMap((node) => {
    const { children, ...rest } = node
    const item = { ...rest, parent_id: parentId }
    return [item, ...flatten(children || [], node.id)]
  })
  subjects.value = flatten(tree)
  ledgerCache.writeTree(bookId, year, subjects.value)
  subjectsBookId = bookId
  subjectsYear = Number(year) || 0
  if (!keepSelection) pickDefaultSubject()
  return true
}

/**
 * 科目表变了（别的标签页改了、别的设备改了）：这一页手里的科目树是旧的。
 *
 * 不换的话，筛选栏里搜不到刚建出来的科目，展开一个上级，下级也是旧的 ——
 * 用户 2026-11-23 报的就是这个：「填了具体科目编码，展开不出它的下级」。
 *
 * 换树之后**连数据一起重取**：科目结构变了，父级的汇总口径跟着变
 * （把一条分录挪到另一个分支，上级余额就变了）。
 *
 * 事件来自两处：同一浏览器别的标签页改了科目表（utils/bookChangeBroadcast.js），
 * 以及别的设备改了（composables/useDataVersionWatch.js 的版本轮询）。
 *
 * **订的是「科目表变了」那一条**（SUBJECT_CHANGED_EVENT），不是「账上的数变了」
 * 那一条 —— 记一张凭证就把这一页叫醒，等于违背用户 2026-11-23 定的规矩
 * （这页不自动刷新）。
 */
async function onExternalChange(e) {
  const bookId = Number(e?.detail?.bookId) || 0
  if (bookId && bookId !== store.bookId) return
  ledgerCache.invalidateBook(store.bookId)
  await loadSubjects({ keepSelection: true })
  // 当前那个科目要是没了（被人删了），回到默认 —— 别拿着一个空 id 去查
  if (!subjects.value.some((s) => s.id === subjectId.value)) pickDefaultSubject()
  await ensureData()
}

/**
 * 账上的数变了（别的标签页改了、别的设备改了）：屏上这一份是旧的，换一份。
 *
 * 用户 2026-11-23：「明细账该因凭证变动而自动刷新」——
 * 记完凭证再回来看明细账，看到的还是改之前的数，人会以为凭证没记上。
 *
 * 这一条与「科目表变了」那条是**两件事**：
 * · 科目表变了 → 换的是**科目树**（筛选栏里那棵树）；
 * · 账上的数变了 → 换的是**查询结果**。
 * 两条各走各的，不混。
 *
 * 事件来自：同浏览器别的标签页改了账（utils/bookChangeBroadcast.js）、
 * 别的设备改了（composables/useDataVersionWatch.js 的版本轮询）。
 * 「切回前台就重取」那条不在这儿 —— 明细账不在那个白名单里
 * （切回前台不等于账变了）。
 */
async function onDataChanged(e) {
  const bookId = Number(e?.detail?.bookId) || 0
  if (bookId && bookId !== store.bookId) return
  await ensureData({ force: true })
}

/**
 * 默认落在 **1001 库存现金**。
 *
 * 翻明细账十有八九是先看「钱搁在哪儿」，1001 是这张表的头一条。
 * 以前取的是「第一个启用末级」—— 那取决于科目表怎么排，翻开就看到一个
 * 莫名其妙的末级科目（截图里是 1007），还得先换一趟才看得到账。
 */
function pickDefaultSubject() {
  const preferred = subjects.value.find((s) => s.code === '1001' && s.active)
    ?? subjects.value.find((s) => s.is_leaf && s.active)
    ?? subjects.value[0]
  subjectId.value = preferred?.id ?? null
  resetSubjectRange()
}

/** 科目树是**按账套**的：当前这份 subjects 是哪个账套的。
 *  换账套必须重拉 —— 否则选的是上一本账的科目，明细账查的是外账套的数。 */
let subjectsBookId = 0
/** 科目树是**按年度**的：当前这份 subjects 是哪一年的。
 *  科目表每个会计年度各有一份（后端迁移 0032）—— 2026 的 1001 与 2027 的 1001
 *  是两行不同的记录，id 也不同。拿上一年那棵树里的 id 去查这一年的账，
 *  后端按「止期所在年度」校验科目 → 404「科目不存在」。 */
let subjectsYear = 0

/**
 * 这一页**还活着**吗。
 *
 *  **onMounted 是 async 的**：Vue 不会等它 —— 它返回的那个 promise 没人管。
 *  于是「组件在 await 期间被卸载」是完全可能的：
 *  切账套（viewKey 变 → 整页重挂）、切走明细账页、刷新 —— 都赶得上。
 *
 *  卸载之后 await 那一段**照样往下跑**（JS 的 await 不会因为组件没了就停），
 *  于是后面注册的事件监听挂到了一个**已经没了的组件**上：
 *  onUnmounted 早就跑过，removeEventListener 不会再跑第二次 ——
 *  这个「僵尸实例」从此每 30 秒被版本轮询叫醒一次，
 *  拿着**上一个账套的期间 id** 去查**当前账套**，
 *  后端 404「会计期间不存在」，用户在页面上看到一条红字。
 *
 *  生产实测（2026-12-10，acct.xins.live）：
 *  账套 31 的期间 **965** 被拿到账套 30 上查（科目已是账套 30 的
 *  35311/35372/35377），18:00—19:21 共 32 次 404；
 *  同一时段账套 29 也中过一次（965 → 820 才恢复）。
 *
 *  僵尸实例的 watch 随卸载销毁了 —— 没人再校正期间，
 *  手里那份 965 就一直用着，直到用户把页面刷新掉。
 */
let alive = true

onMounted(async () => {
  // **监听先挂上，而且必须同步挂**：onUnmounted 只在监听已挂上时才摘得掉。
  // 挂在 await 后面的话，组件在这期间被卸载 → onUnmounted 已经跑过 →
  // 这些监听就成了没主的僵尸（见上面 alive 那段）。
  //
  // 顶栏那个刷新按钮：本地副本要作废（条件留着）
  window.addEventListener(MANUAL_REFRESH_EVENT, onManualRefresh)
  // 科目表在别处变了：换一份新的树（见 onExternalChange 的说明）
  window.addEventListener(SUBJECT_CHANGED_EVENT, onExternalChange)
  // 账上的数在别处变了：换一份新的数（见 onDataChanged 的说明）
  window.addEventListener(FOREGROUND_REFRESH_EVENT, onDataChanged)

  toId.value = store.periodId
  anchorPeriods()
  // **subjectsBookId 由 loadSubjects 自己落**（树换好了才落）——
  // 提前落等于告诉页面「树已经是这本账的了」，而它其实还是上一本账的。
  await loadSubjects()
  // 这一步 await 期间组件可能已经被卸载了（切账套重挂、切走页面）。
  // 后面那些动作（复原条件、起请求）都属于一个**不在屏上的页面**了 ——
  // 不做这一步，卸载后仍会把数据写进已经没人看的页面。
  if (!alive) return
  // 条件从 URL 捡回来：标签栏切走再切回来时，标签记的完整地址带着它。
  // 科目 id 要等科目树到位才认得出来，所以这一步排在 loadSubjects 之后。
  const got = restore()
  // 地址栏上没有的那些，从本地那份补上（从侧栏直接进来时地址栏是空的）
  applySavedConditions(got)
  // 期间必须落在顶栏那个年份里（URL 里那份可能是上一年留下的）
  anchorPeriods()
  // 子科目范围跟着复原后的科目走；用户自己拉过的那一段保留
  alignSubjectRange()
  // 条件开始记进本地（复原之前写下去的就是默认值，见 conditionsArmed）
  conditionsArmed.value = true
  writeConditions()
  // 数据：先看本地那份。命中就直接上屏，**一个请求都不发** ——
  // 这一页是高频页，用户 2026-11-23 定的规矩：进页面不刷新。
  await ensureData()
})
onUnmounted(() => {
  // **先把这页判死**：卸载之后 onMounted 的 await 那一段还会往下跑，
  // 它后面做的任何事（发请求、写条件）都不该再发生。
  alive = false
  window.removeEventListener(MANUAL_REFRESH_EVENT, onManualRefresh)
  window.removeEventListener(SUBJECT_CHANGED_EVENT, onExternalChange)
  window.removeEventListener(FOREGROUND_REFRESH_EVENT, onDataChanged)
})
// **单一数据源**：账套 + 顶栏年份 + 该年份的期间数。
//
//  以前是两个 watch：bookId 一个（里面还 await loadSubjects()）、
//  年份/期间数一个。store.setBook() 是「先改 bookId、再 await loadPeriods()
//  灌 periods」，两条依次触发，同一份查询发两趟 —— 这页更重，因为它那条
//  bookId 的 watch 里还夹着一次科目树请求。
//
//  合成一条之后，「换账套要重拉科目树」这条语义一条没丢：靠 subjectsBookId
//  认出这是换账套了才重拉，期间/年份变化不重拉。
//
//  **年份变化为什么不重拉**：换年份一定换期间（store.setYear 走 setPeriod），
//  期间一变 viewKey 就变 → 整页重挂 → 新实例 onMounted 里按新年度重拉树。
//  这个旧实例手里那份上一年的树，load() 里的 subjectsYear 那道闸会挡住
//  （见 load 里那段注释）。
watch(() => [store.bookId, store.currentYear, store.periods.length], async () => {
  if (subjectsBookId !== store.bookId) {
    // 换账套要重拉科目树 —— **树换好之前一个查询都不发**：
    // 树还是上一本账的时候，树里的科目 id 拿去查新账套，后端 404「科目不存在」
    // （2026-11-28 生产实测：切账套那一瞬，页面拿旧账套的科目查新账套）。
    const ok = await loadSubjects()
    if (!ok) return
  }
  // 期间到位后，URL 里的起止期间才恢复得进来（periodIdOf 要在池子里找）。
  // 切账套后整页重挂时，期间被清空过一轮 —— 不补这一句，用户地址栏里
  // 那组起止期间就丢了（页面退回顶栏当前那一期）。
  if (store.periodsReady && yearPeriods.value.length
      && (!fromId.value || !toId.value)) restore()
  anchorPeriods()
  // 换账套时期间多半还在路上（setBook 是先改 bookId 再灌 periods）。
  // 这时 ensureData() 会因为 periodsReady 还是 false 自己返回，等下面那条
  // watch 到位再发真正的那一趟 —— 别在这里把同一份查询发两遍。
  if (!store.periodsReady || !yearPeriods.value.length) return
  // **走 ensureData 而不是 load**：条件没变就别再问后端。
  // 这一条 watch 在「浏览器刷新之后」也会响一次（bootstrap 把快照里的期间
  // 换成权威的那份），无条件 load 的话，F5 之后照样发一趟请求 ——
  // 那正是用户 2026-11-23 点名要改掉的「每次进页面都要刷新」。
  await ensureData()
})

/** 顶栏换了月份，页内起止一起落到那一期，表格随之重查。
 *  顶栏期间也是外层 viewKey 的一部分，页面会重挂；同步写 URL，
 *  免得新组件又从 URL 把旧期间捡回来。 */
watch(() => store.periodId, (id) => {
  if (!id || !yearPeriods.value.some((p) => p.id === id)) return
  fromId.value = id
  toId.value = id
  syncUrlConditions()
}, { flush: 'sync' })

/** 顶栏换期间时 URL 的更新可能比页面重挂晚一步：等 query 真正到位再查一次。 */
watch(() => [route.query.from, route.query.to], ([from, to]) => {
  const fromPeriod = periodIdOf(from)
  const toPeriod = periodIdOf(to)
  if (!fromPeriod || !toPeriod) return
  if (fromPeriod === fromId.value && toPeriod === toId.value) return
  fromId.value = fromPeriod
  toId.value = toPeriod
  onFilterChange()
})

function previewHtml() {
  printVisible.value = true
}

const printVisible = ref(false)
const printPath = computed(() => `/books/${store.bookId}/print/detail-ledger.html`)
/**
 * 打印范围：**本册**是全账套的一级科目、连续打成一册（用友明细账的做法，
 * 与总账同一册结构 —— 用户 2026-10-22 批注 3）；**仅当前科目**只打屏幕上
 * 正在看的那一个。
 *
 * **这个设置住在打印预览弹窗里**（用户 2026-10-22 批注 1、2）：工具栏上
 * 原来那个下拉已经删掉。状态仍然放在这一页 —— 页面上那个「导出 Excel」
 * 要的是同一份范围。
 *
 * **默认是「仅当前科目」**（用户 2026-10-22 批注 4）：明细账是**逐笔**的账，
 * 整册打出来是全账套几百个一级科目、动辄几百页纸；用户走到明细账这一页，
 * 心里要的通常就是屏幕上正在看的那一个科目。总账那边默认仍是「本册」。
 */
const printRange = ref(PRINT_RANGE_CURRENT)
/** 「不打印无发生额科目」，默认打开（用户 2026-10-22 批注 2）。 */
const printSkipEmpty = ref(SKIP_EMPTY_DEFAULT)
/**
 * 打印与导出共用的那份参数（拼装规则见 ``utils/ledgerPrint.js``）。
 *
 * 「仅当前科目」时带上屏幕上的那一个：父科目就带上起止子科目（综合明细账
 * 可以只框其中一段），末级科目就只带它自己。
 */
const printParams = computed(() => ledgerPrintParams({
  range: printRange.value,
  base: {
    period_id: toId.value, from_period_id: fromId.value || undefined,
    include_unposted: includeUnposted.value,
  },
  subject: {
    subject_id: subjectId.value,
    from_subject_id: isComprehensive.value ? fromSubjectId.value : undefined,
    to_subject_id: isComprehensive.value ? toSubjectId.value : undefined,
  },
  skipEmpty: printSkipEmpty.value,
}))

const exporting = ref(false)

async function exportXlsx() {
  if (exporting.value || !store.bookId || !toId.value) return
  exporting.value = true
  try {
    // 导出与打印共用同一份参数：屏幕上是「起始月 ~ 结束月」这一段，
    // 导出也得是这一段 —— 审计第 7.3 节把「明细账导出：区间与页面显示一致」
    // 列为验收项。
    await downloadFile(`/books/${store.bookId}/print/detail-ledger.xlsx`,
      { ...printParams.value }, '明细账.xlsx')
  } finally {
    exporting.value = false
  }
}
</script>

<style scoped>

/* 加载失败横幅与工具条之间的距离（el-alert 默认贴着上面那一块）。 */
.mb { margin-bottom: 12px; }
.ledger-toolbar {
  display: flex;
  flex-direction: column;
  margin-bottom: 12px;
  padding: 0 16px;
  background: var(--cwq-surface, #fff);
  border: 1px solid var(--cwq-border);
  border-radius: var(--cwq-radius-md, 10px);
  box-shadow: var(--cwq-shadow-xs);
}
.ledger-toolbar__row {
  display: flex;
  min-height: 54px;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px 18px;
}
.ledger-toolbar__row + .ledger-toolbar__row {
  border-top: 1px solid var(--cwq-hairline);
}
.ledger-toolbar__group {
  display: flex;
  min-width: 0;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.ledger-toolbar__group--subject { flex: 0 1 380px; }
.ledger-toolbar__group--range { flex: 1 1 500px; }
.ledger-toolbar__label {
  flex: 0 0 auto;
  color: var(--cwq-muted);
  font-size: 12px;
  white-space: nowrap;
}
.ledger-toolbar__separator {
  color: var(--cwq-muted);
  font-size: 12px;
}
.ledger-toolbar__actions {
  display: flex;
  gap: 8px;
  margin-left: auto;
}
.ledger-toolbar :deep(.ledger-subject-picker) {
  box-sizing: border-box;
  flex: 1 1 280px;
  width: 280px;
  height: 32px;
  border: 1px solid var(--el-border-color);
  border-radius: var(--el-border-radius-base);
  background: var(--el-bg-color);
}
.ledger-toolbar :deep(.ledger-subject-picker:focus-within) {
  border-color: var(--el-color-primary);
}
.ledger-toolbar :deep(.ledger-range-select) { width: 185px; }
.ledger-toolbar :deep(.ledger-period-select) { width: 132px; }
.ledger-toolbar :deep(.el-checkbox) { margin-right: 0; }

@media (max-width: 760px) {
  .ledger-toolbar { padding: 0 12px; }
  .ledger-toolbar__group--subject,
  .ledger-toolbar__group--range { flex: 1 1 100%; }
  .ledger-toolbar :deep(.ledger-subject-picker) { flex-basis: 200px; }
  .ledger-toolbar :deep(.ledger-range-select) { flex: 1 1 150px; width: auto; }
  .ledger-toolbar__row--period { padding: 10px 0; }
  .ledger-toolbar__actions { margin-left: auto; }
}

.report-head {
  text-align: center;
  margin-bottom: 14px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--cwq-hairline);
}
.report-title {
  margin: 0 0 6px;
  font-size: 20px;
  font-weight: 700;
  color: var(--cwq-text);
  letter-spacing: 6px;
}
.report-sub { font-size: 12.5px; color: var(--cwq-muted); }
/* 分页靠右，与 VoucherList 一致；no-print 让它不进纸面。 */
.ledger-pager { display: flex; justify-content: flex-end; margin-top: 14px; }

/* 凭证号做成按钮但长得像字 —— 用户要的是「一列凭证号」，
   不是「一列按钮」。 */
.vno-link {
  padding: 0; border: 0; background: none; cursor: pointer;
  font: inherit; font-weight: 500; color: var(--cwq-primary); text-align: left;
  font-variant-numeric: tabular-nums;
}
.vno-link:hover { text-decoration: underline; }
.vno-link:focus-visible { outline: 2px solid var(--cwq-primary); outline-offset: 1px; border-radius: 2px; }

/* 汇总行靠字重区分凭证行，不引入新的颜色编码。 */
:deep(.el-table__row.row-opening > td.el-table__cell),
:deep(.el-table__row.row-month-total > td.el-table__cell),
:deep(.el-table__row.row-ytd-total > td.el-table__cell) {
  font-size: 13px;
  font-weight: 600;
}
:deep(.el-table__row.row-month-total > td.el-table__cell) { background: #f7f9fb; }

/* 整行可点：悬停给一点反馈，不然只有凭证号变蓝，看不出整行都认。 */
:deep(.el-table__row.row-voucher) { cursor: pointer; }
:deep(.el-table__row.row-voucher:hover > td.el-table__cell) { background: #f2f7ff !important; }

/* 印到纸上就没有「能点」这回事了，蓝字只剩浪费墨水和看不清。
   明细账是要归档的账簿，凭证号该是黑字。 */
@media print {
  .vno-link { color: inherit !important; text-decoration: none !important; }
}
</style>
