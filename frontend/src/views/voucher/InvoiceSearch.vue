<template>
  <div class="invoice-search">
    <el-card shadow="never">
      <template #header>
        <div class="section-head">
          <span>发票检索</span>
          <span class="muted">跨批次找一张发票：发票号、对方单位、项目、凭证号、含税金额，填哪个按哪个筛。</span>
        </div>
      </template>

      <!--
        条件栏。**回车即查**，不摆「查询」按钮 ——
        与凭证列表同一套做法（见 VoucherList.vue 的说明）：多摆一个按钮，
        「条件什么时候算改了」就有两个入口，人很容易只记住一种，
        然后对着没反应的列表以为坏了。
      -->
      <div class="search-bar">
        <el-input v-model="query.invoice_no" placeholder="发票号" clearable @keyup.enter="search" />
        <el-input v-model="query.counterparty" placeholder="对方单位" clearable @keyup.enter="search" />
        <el-input v-model="query.item" placeholder="项目名称" clearable @keyup.enter="search" />
        <el-input v-model="query.voucher_no" placeholder="凭证号" clearable @keyup.enter="search" />
        <el-input-number v-model="query.amount" class="amt-input" :controls="false" :precision="2"
                         :value-on-clear="null" placeholder="含税金额" @keyup.enter="search" />
        <el-button @click="reset">重置</el-button>
      </div>
      <!-- 口径说明（「号码是包含、金额是完全相同」）原本常驻在条件栏下面，
           用户 2026-11-25 要求去掉 —— 一屏里少一块灰字，注意力留给结果本身。 -->

      <!-- 加载失败不能与「没有数据」同形：断网时表格空着，用户会以为真没有发票。 -->
      <el-alert v-if="loadError" type="error" :closable="false" show-icon class="mb"
                :title="`加载失败：${loadError}。请检查网络后重试。`" />

      <!--
        明细**默认展开还是默认收起，取决于有没有填检索条件**（用户 2026-11-25）：

        * **没填条件**：默认收起 —— 一页 20 张票全摊开，页面被明细撑得很长，
          反而看不清「有哪些票」；
        * **填了条件**：默认展开 —— 检索出来就是来核对内容的，收起来等于把
          最该看的东西藏起来，每张都要点一次箭头。

        用 ``:expand-row-keys`` 而不是 ``default-expand-all``：后者只有「全展 /
        全不展」两档，说不了「没条件时收起、有条件时展开」。
        **用户手动收起某一行仍然有效** —— ``expand-row-keys`` 只在数据换新
        （重新检索、翻页）时才重新摊开。
      -->
      <el-table v-loading="loading" :data="rows" size="small" border stripe row-key="id"
                :expand-row-keys="expandedRowIds">
        <el-table-column type="expand">
          <template #default="{ row }">
            <!--
              票面明细用**原生表格**，不用 el-table：展开行里再套一张 el-table，
              组件开销会翻倍（批次页那 62 张发票的 DOM 节点数就是这么降下来的）。
              这里一屏最多几十行，原生表格够用。
            -->
            <table class="detail-table">
              <thead>
                <tr>
                  <th class="idx">#</th>
                  <th>发票项目</th>
                  <th class="num">不含税金额</th>
                  <th class="num">税额</th>
                  <th>入账科目</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(line, index) in row.items" :key="index">
                  <td class="idx">{{ index + 1 }}</td>
                  <td>{{ line.name }}</td>
                  <td class="num">{{ line.amount }}</td>
                  <td class="num">{{ line.tax }}</td>
                  <td>{{ subjectText(line) }}</td>
                </tr>
                <tr v-if="!row.items.length">
                  <td colspan="5" class="muted">这张发票没有解析出明细</td>
                </tr>
              </tbody>
            </table>
          </template>
        </el-table-column>
        <!--
          列宽是**量出来的**：这一屏（1539 宽的窗口、左侧菜单展开）内容区只有
          980px 出头。列宽按各自要显示的最长内容定死，十列加起来不许超过它 ——
          超了就出横向滚动条，「来源批次」被推到看不见的地方，而那一列正是
          「这张票是哪一批的」—— 用户以为系统里没有。

          **「来源批次」用 min-width 而不是 width**：定死宽度的列加起来比容器窄，
          表格右边就会空出**一条白带**（用户 2026-11-01：「还有这个空白区域」）。
          留一列当**弹性列**，多出来的宽度全给它 —— 表格正好铺满容器，窗口怎么
          变都不留白带（宽度不够时才按 min-width 收缩，然后出横向滚动条）。
        -->
        <el-table-column prop="invoice_no" label="发票号" width="180" show-overflow-tooltip />
        <el-table-column prop="issue_date" label="开票日期" width="100" />
        <el-table-column label="类型" width="56" align="center">
          <template #default="{ row }">{{ typeText(row.invoice_type) }}</template>
        </el-table-column>
        <el-table-column prop="counterparty" label="对方单位" width="140" show-overflow-tooltip />
        <el-table-column label="价税合计" width="96" align="right">
          <template #default="{ row }"><span class="money">{{ reportNumber(row.total_incl_tax) }}</span></template>
        </el-table-column>
        <el-table-column label="凭证号" width="72">
          <template #default="{ row }">{{ row.voucher_no || '未入账' }}</template>
        </el-table-column>
        <el-table-column label="状态" width="68" align="center">
          <template #default="{ row }">
            <el-tag size="small" :type="statusTag(row.status)">{{ statusText(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="batch_filename" label="来源批次" min-width="80" show-overflow-tooltip />
        <!--
          「查看」= **看这张票长什么样**（用户 2026-11-01）。
          不是跳去批次页 —— 批次页给的是「这一批有多少张票」，看不出
          「我手里这张是不是它」。这里直接把原件摆出来。
        -->
        <el-table-column label="操作" width="132" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" :loading="originalId === row.id" @click="showOriginal(row)">查看</el-button>
            <!--
              手工录了凭证、后来才传上来的发票：关联到那张已有凭证，
              不再生成一张重复凭证。系统按发票生成的凭证不给「取消关联」，
              撤销要走删凭证（删了发票自动回到可生成）。
            -->
            <el-button
              v-if="store.canWrite && !row.voucher_id && row.status !== 'IGNORED'"
              link type="primary"
              @click="openLink(row)"
            >关联凭证</el-button>
            <el-button
              v-else-if="store.canWrite && row.voucher_id && row.voucher_source !== 'INVOICE'"
              link type="danger"
              :loading="unlinkingId === row.id"
              @click="unlinkVoucher(row)"
            >取消关联</el-button>
          </template>
        </el-table-column>
        <template #empty><span class="muted">没有符合条件的发票</span></template>
      </el-table>

      <div class="pager">
        <el-pagination
          layout="total, sizes, prev, pager, next"
          :total="total"
          v-model:current-page="query.page"
          v-model:page-size="query.page_size"
          :page-sizes="[20, 50, 100]"
          @current-change="load"
          @size-change="onSizeChange"
        />
      </div>
    </el-card>

    <!--
      发票原件。一张票可能**跨几页**（分页票），所以是「几张图」而不是一张 ——
      只给第一页的话，用户看到的半张票反而更看不懂。
      点图片放大（el-image 自带预览），多页之间也能翻。
    -->
    <InvoiceVoucherLinkDialog
      v-model="linkVisible"
      :book-id="store.bookId"
      :invoice="linkTarget"
      @linked="onLinked"
    />

    <el-dialog v-model="originalVisible" :title="originalTitle" width="900px" append-to-body>
      <div v-loading="originalLoading" class="original-body">
        <el-image
          v-for="(page, index) in originalPages"
          :key="page.url"
          :src="page.url"
          :preview-src-list="originalUrls"
          :initial-index="index"
          preview-teleported
          fit="contain"
          class="original-page"
        >
          <!--
            图片取不到时的错误态。以前那张图是 data URI，失败是**立刻**失败；
            现在是独立 URL，失败可能是网络/边缘缓存的问题 ——
            没有错误态的话，界面上就是一片灰，用户不知道是「票坏了」
            还是「没加载出来」。
          -->
          <template #error>
            <div class="original-error">原件图取不到（网络或缓存问题），刷新页面重试。</div>
          </template>
        </el-image>
        <el-empty v-if="!originalLoading && !originalPages.length" description="这张发票没有可显示的原件" />
      </div>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, defineAsyncComponent, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as invoiceApi from '@/api/invoice'
import { invoiceStatusTag, invoiceStatusText } from './invoice_upload'
import { useLatestLoad } from '@/composables/useLatestLoad'
import { useSessionStore } from '@/stores/session'
import { reportNumber } from '@/utils/format'

const InvoiceVoucherLinkDialog = defineAsyncComponent(
  () => import('@/components/InvoiceVoucherLinkDialog.vue'))

const store = useSessionStore()
/**
 * 只认最新一趟：翻页能连点，条件改了也能连点 ——
 * 两趟并发时后发先至，旧响应会把表格换成旧条件的结果
 * （理由见 composables/useLatestLoad.js 的文件头）。
 */
const { loading, error: loadError, run, isStale } = useLatestLoad('invoice/search')

const rows = ref([])
const total = ref(0)
const query = reactive({
  invoice_no: '', counterparty: '', item: '', voucher_no: '', amount: null,
  page: 1, page_size: 20,   // 默认 20 条/页（用户 2026-11-24）：一屏看不完 50 行
})

/**
 * 有没有填检索条件 —— 决定明细默认展开还是默认收起（用户 2026-11-25）。
 *
 * 金额是数字，填 0 也是条件，所以用 `!= null` 判，不能用真值判断。
 * 只认「已回车落地的那次查询参数」，不跟随正在输入中的 query 实时跳变，
 * 避免刚敲一个字还没回车就把当前 20 行全摊开/全收起造成页面剧烈跳动。
 */
function hasSearchCriteria(source) {
  return Boolean(
    source.invoice_no || source.counterparty || source.item || source.voucher_no
    || source.amount != null)
}

const appliedHasCriteria = ref(false)

/**
 * 展开哪些行（绑到 el-table 的 ``:expand-row-keys``）：
 * **已落地的查询带条件就全展开**（检索出来就是来核对内容的），**没条件就全收起**
 * （一屏 20 张票全摊开，页面被明细撑长，反而看不清有哪些票）。
 *
 * 数据换新（重新检索、翻页）时这个数组会重算 → 重新摊开；
 * 用户手动收起某一行不受影响（el-table 只在数组本身变了时才重设展开状态）。
 */
const expandedRowIds = computed(() => (appliedHasCriteria.value ? rows.value.map(r => r.id) : []))

const typeText = (v) => ({ INPUT: '进项', OUTPUT: '销项' }[v] || '未判断')
const statusText = invoiceStatusText
const statusTag = invoiceStatusTag
const subjectText = (line) =>
  (line.subject_code ? `${line.subject_code} ${line.subject_name || ''}`.trim() : '')

function params() {
  return {
    invoice_no: query.invoice_no || undefined,
    counterparty: query.counterparty || undefined,
    item: query.item || undefined,
    voucher_no: query.voucher_no || undefined,
    amount: query.amount ?? undefined,
    page: query.page,
    page_size: query.page_size,
  }
}

// ---- 发票原件 ------------------------------------------------------------
const originalVisible = ref(false)
/** 原件页：``[{url, width, height}]``（2026-11-01 起是 URL，不再是 base64）。 */
const originalPages = ref([])
const originalLoading = ref(false)
const originalId = ref(null)
const originalTitle = ref('发票原件')
/** 放大预览要的是「一串能直接加载的地址」—— el-image 的 preview-src-list 是 URL 列表。 */
const originalUrls = computed(() => originalPages.value.map(page => page.url))
/** 只认最后一次「查看」：连续点两张票时，先发后到的结果不能顶掉后点的那张。 */
let originalSeq = 0

/**
 * 把这张票的原件摆出来。
 *
 * **失败不弹第二遍红字**：拦截器已经按后端给的 detail 弹过了
 * （见 api/client.js 的响应拦截器），这里只把弹窗收成「没有可显示的原件」。
 */
async function showOriginal(row) {
  const seq = ++originalSeq
  const bookId = store.bookId
  originalId.value = row.id
  originalPages.value = []
  originalLoading.value = true
  originalTitle.value = row.invoice_no ? `发票原件 · ${row.invoice_no}` : '发票原件'
  originalVisible.value = true
  try {
    const data = await invoiceApi.getOriginal(bookId, row.id)
    if (seq !== originalSeq || store.bookId !== bookId) return
    originalPages.value = data?.pages || []
  } catch {
    if (seq !== originalSeq || store.bookId !== bookId) return
    originalPages.value = []
  } finally {
    if (seq === originalSeq) {
      originalLoading.value = false
      originalId.value = null
    }
  }
}

// ---- 关联已有凭证 --------------------------------------------------------
const linkVisible = ref(false)
const linkTarget = ref(null)
const unlinkingId = ref(null)

function openLink(row) {
  linkTarget.value = row
  linkVisible.value = true
}

async function onLinked() {
  linkVisible.value = false
  await load()
}

async function unlinkVoucher(row) {
  if (unlinkingId.value !== null) return
  try {
    await ElMessageBox.confirm(
      `取消后这张发票回到「可生成」，可以重新生成凭证。确认取消与凭证 ${row.voucher_no || ''} 的关联？`,
      '取消关联',
      { type: 'warning', confirmButtonText: '取消关联', cancelButtonText: '再想想' },
    )
  } catch {
    return
  }
  const bookId = store.bookId
  unlinkingId.value = row.id
  try {
    await invoiceApi.unlinkRecordVoucher(bookId, row.id)
    if (store.bookId !== bookId) return
    ElMessage.success('已取消关联，发票回到「可生成」')
    await load()
  } catch {
    // 失败提示由请求拦截器按后端 detail 弹出
  } finally {
    if (unlinkingId.value === row.id) unlinkingId.value = null
  }
}

async function load() {
  const bookId = store.bookId
  if (!bookId) return
  const request = params()
  let d
  try {
    d = await run(() => invoiceApi.searchRecords(bookId, request))
  } catch {
    // 加载失败**不是**「没有发票」：这两件事在页面上长得一模一样。
    // run() 把真错照原样往外抛，这里接住它，顶部由 loadError 挂一条提示。
    return
  }
  // 过期的那一趟：结果到了，但条件早被改掉了 —— 不能写进页面。
  if (isStale(d) || store.bookId !== bookId) return
  appliedHasCriteria.value = hasSearchCriteria(request)
  rows.value = d.items || []
  total.value = d.total || 0
}

/** 改了条件就回第一页：停在原来那页会看着像「票少了」。 */
function search() {
  // 保持无形参签名，同时屏蔽中文输入法选词阶段的回车事件。
  const e = arguments[0]
  if (e?.isComposing || e?.keyCode === 229) return
  query.page = 1
  load()
}

function reset() {
  query.invoice_no = ''
  query.counterparty = ''
  query.item = ''
  query.voucher_no = ''
  query.amount = null
  search()
}

/** 改页大小也回第一页：否则新页大小下当前页可能已经不存在了。 */
function onSizeChange() {
  query.page = 1
  load()
}

// 第一次打开这个标签页时才加载 —— 标签页是懒渲染的，没打开就不该发这一趟。
load()
</script>

<style scoped>
.invoice-search { padding-bottom: 4px; }
.section-head { display: flex; align-items: center; justify-content: space-between; gap: 14px; font-weight: 600; }
.section-head .muted { font-size: 12px; font-weight: 400; }
/*
  条件栏：控件高度一致、间距一致，一眼看过去是一排。
  宽度**占满整行** —— 右边空一大块，看着像这块没做完。
*/
.search-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.search-bar :deep(.el-input) { flex: 1 1 150px; width: auto; min-width: 120px; }
.search-bar :deep(.el-input-number) { flex: 1 1 130px; width: auto; }
.search-bar :deep(.el-button) { flex: 0 0 auto; }
/*
  摊开的票面明细**贴着**上一行、**顶到两边**：element-plus 默认给展开单元格
  20px 50px 的内边距 —— 上面那一圈空白看着像表格里多了一行空行，左右那两片
  更是没人要（用户 2026-11-01：「两侧留空白区域做什么」）。
  明细表自己画边线，靠边不影响它跟表格外框对齐。
*/
.invoice-search :deep(.el-table__expanded-cell) { padding: 0; }
/* 摊开的票面明细：原生表格，样式照批次页那张「已忽略明细表」。 */
.detail-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.detail-table th, .detail-table td { border: 1px solid #ebeef5; padding: 5px 8px; text-align: left; }
.detail-table th { background: #f5f7fa; font-weight: 600; color: #606266; }
.detail-table .idx { width: 48px; }
.detail-table .num { text-align: right; }
.pager { display: flex; justify-content: flex-end; margin-top: 12px; }
/* 原件：一张票可能跨几页，图一张一张往下排（看得出是同一张票的几页）。 */
.original-body { display: flex; flex-direction: column; gap: 12px; max-height: 72vh; overflow-y: auto; }
/*
  `flex: 0 0 auto` 是**必须**的：flex 子项默认会被压扁（flex-shrink: 1），
  于是 el-image 那个盒子的高度被压到容器的 72vh，而它自己是 overflow:hidden
  —— 票的下半截被**裁掉**，而且滚动条也救不回来（被裁掉的是盒子，不是页面）。
  不许压扁，滚动条才滚得到整张票。
*/
.original-page { flex: 0 0 auto; width: 100%; background: #f5f7fa; }
.original-error { padding: 32px 16px; color: #909399; font-size: 13px; text-align: center; }
.mb { margin-bottom: 12px; }
</style>
