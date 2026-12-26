<template>
  <el-dialog
    :model-value="modelValue"
    title="关联已有凭证"
    width="820px"
    append-to-body
    :close-on-click-modal="!linking"
    :close-on-press-escape="!linking"
    :show-close="!linking"
    @update:model-value="(v) => emit('update:modelValue', v)"
  >
    <!-- 发票摘要：用户要核对的是「这张票」和「那张凭证」是不是同一笔 -->
    <div v-if="invoice" class="link-invoice">
      <div class="link-invoice-main">
        <span class="link-invoice-no">{{ invoice.invoice_no || '无发票号' }}</span>
        <el-tag v-if="invoiceTypeText" size="small" effect="plain">{{ invoiceTypeText }}</el-tag>
        <span class="muted">{{ invoice.issue_date || '无开票日期' }}</span>
        <span class="link-invoice-party" :title="party">{{ party || '对方未知' }}</span>
      </div>
      <div class="link-invoice-amount">
        价税合计 <strong>{{ invoiceTotal }}</strong>
      </div>
    </div>

    <div class="link-filter">
      <el-input
        v-model="query.keyword"
        placeholder="凭证号 / 摘要，回车查询"
        clearable
        @keyup.enter="onSearchEnter"
      />
      <el-input-number
        v-model="query.amount"
        class="amt-input"
        :controls="false"
        :precision="2"
        :value-on-clear="null"
        placeholder="分录金额"
        @keyup.enter="onSearchEnter"
      />
      <el-date-picker
        v-model="query.dates"
        type="daterange"
        value-format="YYYY-MM-DD"
        range-separator="—"
        start-placeholder="开始日期"
        end-placeholder="结束日期"
        clearable
        style="width: 240px"
        @change="search"
      />
      <el-button @click="reset">重置</el-button>
    </div>

    <el-alert
      v-if="loadError"
      type="error"
      :closable="false"
      show-icon
      class="link-alert"
      :title="`加载失败：${loadError}。请检查网络后重试。`"
    />

    <el-table
      v-loading="loading"
      :data="rows"
      size="small"
      border
      highlight-current-row
      max-height="360"
      @row-click="pickRow"
    >
      <el-table-column label="" width="42" align="center">
        <template #default="{ row }">
          <el-radio
            :model-value="selectedId"
            :value="row.id"
            :disabled="!selectable(row)"
            @update:model-value="selectedId = row.id"
          >&nbsp;</el-radio>
        </template>
      </el-table-column>
      <el-table-column prop="voucher_date" label="日期" width="100" />
      <el-table-column prop="voucher_no" label="凭证号" width="90" />
      <el-table-column label="摘要" min-width="180" show-overflow-tooltip>
        <template #default="{ row }">{{ firstSummary(row) }}</template>
      </el-table-column>
      <el-table-column label="借方合计" width="110" align="right">
        <template #default="{ row }"><span class="money">{{ reportNumber(row.total_debit) }}</span></template>
      </el-table-column>
      <el-table-column label="状态" width="74" align="center">
        <template #default="{ row }">
          <el-tag size="small" :type="row.status === 'POSTED' ? 'success' : 'warning'">
            {{ row.status === 'POSTED' ? '已记账' : '未记账' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="来源" width="78" align="center">
        <template #default="{ row }">
          <el-tag size="small" effect="plain" :type="sourceTag(row.source)">
            {{ sourceText(row.source) }}
          </el-tag>
        </template>
      </el-table-column>
      <template #empty><span class="muted">当前条件下没有凭证</span></template>
    </el-table>

    <div class="link-pager">
      <el-pagination
        layout="total, prev, pager, next"
        :total="total"
        :current-page="query.page"
        :page-size="query.page_size"
        @current-change="(p) => { query.page = p; load() }"
      />
    </div>

    <template #footer>
      <span v-if="selected" class="link-selected">
        已选凭证：{{ selected.voucher_no }}（{{ selected.voucher_date }}，{{ firstSummary(selected) || '无摘要' }}）
      </span>
      <el-button :disabled="linking" @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :loading="linking" :disabled="!selected" @click="confirm">
        关联所选凭证
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import * as invoiceApi from '@/api/invoice'
import * as voucherApi from '@/api/voucher'
import { failureText } from '@/utils/errorText'
import { reportNumber } from '@/utils/format'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  bookId: { type: Number, default: 0 },
  /** 发票行（检索页或批次页的记录，字段略有差异，下面按两边共有的取）。 */
  invoice: { type: Object, default: null },
})
const emit = defineEmits(['update:modelValue', 'linked'])

const rows = ref([])
const total = ref(0)
const loading = ref(false)
const loadError = ref('')
const selectedId = ref(null)
const linking = ref(false)
const query = reactive({
  keyword: '',
  amount: null,
  dates: null,
  page: 1,
  page_size: 10,
})
let loadSeq = 0

const SOURCE_TEXT = { MANUAL: '手工', IMPORT: '导入', INVOICE: '发票生成', CARRY_FORWARD: '结转' }
const sourceText = (v) => SOURCE_TEXT[v] || v || '—'
const sourceTag = (v) => (v === 'INVOICE' ? 'info' : v === 'CARRY_FORWARD' ? 'warning' : 'success')
// 系统按发票生成 / 结转的凭证不能再关联其他发票（后端同样拦）。
const selectable = (row) => row.source !== 'INVOICE' && row.source !== 'CARRY_FORWARD'

const invoiceTypeText = computed(() => (
  { INPUT: '进项', OUTPUT: '销项' }[props.invoice?.invoice_type] || ''
))
const party = computed(() => {
  const inv = props.invoice || {}
  if (inv.counterparty) return inv.counterparty
  const meta = inv.meta || {}
  return (inv.invoice_type === 'OUTPUT' ? meta.buyer_name : meta.seller_name) || ''
})
const invoiceTotal = computed(() => {
  const inv = props.invoice || {}
  const raw = inv.total_incl_tax || inv.resolution?.total || inv.meta?.total_incl_tax || ''
  return raw ? reportNumber(raw) : ''
})
const selected = computed(() => rows.value.find((row) => row.id === selectedId.value) || null)

function firstSummary(row) {
  const entries = Array.isArray(row?.entries) ? row.entries : []
  return entries.map((e) => e.summary).find((s) => s && s.trim()) || row?.remark || ''
}

function monthRange(issueDate) {
  const m = /^(\d{4})-(\d{2})/.exec(String(issueDate || ''))
  if (!m) return null
  const year = Number(m[1])
  const month = Number(m[2])
  const start = `${m[1]}-${m[2]}-01`
  const endDay = new Date(year, month, 0).getDate()
  return [start, `${m[1]}-${m[2]}-${String(endDay).padStart(2, '0')}`]
}

function params() {
  const p = { page: query.page, page_size: query.page_size, sort: 'date_desc' }
  if (query.keyword) p.keyword = query.keyword
  if (query.amount != null) {
    p.min_amount = query.amount
    p.max_amount = query.amount
  }
  if (Array.isArray(query.dates) && query.dates.length === 2) {
    p.date_from = query.dates[0]
    p.date_to = query.dates[1]
  }
  return p
}

async function load() {
  const bookId = props.bookId
  if (!bookId) return
  const seq = ++loadSeq
  loading.value = true
  loadError.value = ''
  try {
    const data = await voucherApi.queryVouchersForLink(bookId, params())
    if (seq !== loadSeq || props.bookId !== bookId) return
    rows.value = data.items || []
    total.value = data.total || 0
    if (!rows.value.some((row) => row.id === selectedId.value)) selectedId.value = null
  } catch (err) {
    if (seq !== loadSeq || props.bookId !== bookId) return
    loadError.value = failureText(err, '加载失败')
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

function onSearchEnter(e) {
  if (e?.isComposing || e?.keyCode === 229) return
  search()
}

function search() {
  query.page = 1
  load()
}

function reset() {
  query.keyword = ''
  query.amount = null
  query.dates = monthRange(props.invoice?.issue_date)
  query.page = 1
  load()
}

function pickRow(row) {
  if (selectable(row)) selectedId.value = row.id
}

async function confirm() {
  const voucher = selected.value
  const invoice = props.invoice
  if (!voucher || !invoice || linking.value) return
  const bookId = props.bookId
  linking.value = true
  try {
    const result = await invoiceApi.linkRecordVoucher(bookId, invoice.id, voucher.id)
    if (props.bookId !== bookId) return
    ElMessage.success(`已关联到凭证 ${result.voucher_no}`)
    emit('linked', result)
  } catch {
    // 失败提示由请求拦截器按后端 detail 弹出
  } finally {
    linking.value = false
  }
}

watch(
  () => props.modelValue,
  (open) => {
    if (!open) return
    // 重新打开弹窗时先清掉上一张发票的凭证列表与报错，避免加载慢或失败时残留旧行误选。
    rows.value = []
    total.value = 0
    loadError.value = ''
    selectedId.value = null
    query.keyword = ''
    query.amount = null
    query.dates = monthRange(props.invoice?.issue_date)
    query.page = 1
    load()
  },
  // 该弹窗以 defineAsyncComponent 异步加载，首次打开挂载时 modelValue 可能已为 true。
  { immediate: true },
)
</script>

<style scoped>
.link-invoice { display: flex; align-items: center; justify-content: space-between; gap: 16px; padding: 10px 12px; margin-bottom: 12px; background: #f7f9fc; border: 1px solid #e8edf5; border-radius: 6px; }
.link-invoice-main { display: flex; align-items: center; gap: 10px; min-width: 0; }
.link-invoice-no { font-weight: 600; font-variant-numeric: tabular-nums; }
.link-invoice-party { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: #475467; font-size: 12.5px; }
.link-invoice-amount { flex: none; color: #667085; font-size: 12.5px; }
.link-invoice-amount strong { margin-left: 4px; color: #1f2329; font-size: 14px; font-variant-numeric: tabular-nums; }
.link-filter { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; }
.link-filter :deep(.el-input) { flex: 1 1 180px; width: auto; }
.link-filter :deep(.el-input-number) { flex: 0 0 110px; width: 110px; }
.link-alert { margin-bottom: 10px; }
.link-pager { display: flex; justify-content: flex-end; margin-top: 10px; }
.link-selected { float: left; max-width: 440px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: #667085; font-size: 12px; line-height: 32px; }
</style>
