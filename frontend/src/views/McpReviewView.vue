<template>
  <!-- 顶层独立路由（不经过 MainLayout）：审核页**不依赖全局账套选择器**，
       也不改变用户原工作页的账套。链接上的 book_id 只定位对象，不是授权。

       这一页是给**不熟会计的人**看的：用词按会计的说法（借贷平、凭证号），
       要补的是**解释**，不是把术语换成大白话；主视图只回答三件事 ——
       AI 想改什么、哪些数字会变、我点了会发生什么；
       提案号、预览指纹、科目编码这类「参数」一概不上页。

       版式：**一张连续的纸面**（不是四张同款圆角卡）——区与区之间用细横线
       分层，靠留白与横线分节，不靠卡片边界。 -->
  <div class="review-page">
    <header class="review-top">
      <div class="review-heading">
        <h1>AI 要改你的账</h1>
        <p v-if="proposal" class="review-sub">账套：{{ bookLabel }}<template v-if="periodLabel"> · {{ periodLabel }}</template></p>
      </div>
      <div class="review-side">
        <template v-if="proposal">
          <span class="review-badge" :class="statusClass">{{ statusText }}</span>
          <span v-if="remainText" class="review-remain" :class="{ warn: isExpiringSoon }">{{ remainText }}</span>
        </template>
        <el-button v-if="applied && bookId" size="small" type="primary" plain @click="goToBookVouchers">
          查看凭证
        </el-button>
        <router-link class="review-back" to="/books">返回系统</router-link>
      </div>
    </header>

    <p v-if="!bookId || !proposalId" class="review-error">
      审核链接不完整，请重新打开 AI 给你的审核链接。
    </p>

    <div v-else-if="!proposal && loading" class="review-loading">
      <el-skeleton :rows="5" animated />
    </div>

    <div v-else-if="!proposal && loadError" class="review-error">
      <p>{{ loadError }}</p>
      <el-button @click="load">重试</el-button>
    </div>

    <template v-else-if="proposal">
      <!-- 「会发生什么」：几句话，一眼看懂点下去会发生什么。**只在待确认时出现** ——
           终态顶栏已经有状态、「系统核对」那一行也说了结局，再来一块横幅只是重复。 -->
      <section v-if="!terminal" class="review-hero is-wait">
        <p class="hero-title">这还只是一条建议</p>
        <p class="hero-desc">
          <!-- **状态没核实到时不能说「只是建议」**：刚才那一下可能已经落库了，
               说「还没改动」是对一次高危写操作说假话。 -->
          <template v-if="stateUnknown">刚才那一下的结果还没核实到，先弄清楚账上改没改。</template>
          <template v-else>AI 只是提了个建议，经过你确认后才会改动。</template>
        </p>
      </section>

      <div v-if="unknownAction || staleDetected || stateUnknown || expired || systemBlocked || verifying || errorText || loadError"
           class="review-notices">
        <el-alert v-if="unknownAction" type="error" :closable="false" show-icon
          title="这份提案里有本页不认识的改动"
          description="不能确认 —— 这一页没法把它讲清楚。请让 AI 重新提交一份。"/>
        <el-alert v-else-if="staleDetected" type="error" :closable="false" show-icon
          title="这份预览已经过期"
          description="账上内容在这期间变了，你看到的已经不是将要保存的内容。点下面的「重新加载」重新看一遍。" />
        <!-- **排在「过期」前面**：没核实到与确定作废是**相反**的结论。
             先说「过期了，让 AI 重新提一次」会让人认定什么都没发生 ——
             而刚才那一下可能已经落库了。 -->
        <el-alert v-else-if="stateUnknown" type="warning" :closable="false" show-icon
          title="刚才那一下的结果没核实到"
          description="可能提交发出去了没收到回执，也可能只是没查到状态 —— 账上到底改没改，以服务端为准。页面会自己继续查；你也可以点「重新加载」重新看一遍再决定。再点一次确认不会把同一张提案执行两遍。" />
        <el-alert v-else-if="expired" type="warning" :closable="false" show-icon
          title="这张提案已经过期"
          description="超过 30 分钟没有确认就作废了。让 AI 重新提一次就行。" />
        <el-alert v-else-if="systemBlocked" type="warning" :closable="false" show-icon
          :title="`现在不能确认：${systemBlocked}`" />
        <el-alert v-if="errorText" type="error" :closable="false" show-icon
          title="保存没有成功" :description="errorText" />
        <!-- 页面已经有提案时，加载失败也要说一声：否则点「重新加载」像没反应。 -->
        <el-alert v-if="loadError && proposal" type="error" :closable="false" show-icon
          title="没能重新加载" :description="loadError" />
        <el-alert v-if="verifying" type="warning" :closable="false" show-icon
          title="正在核实有没有保存成功"
          description="先别重复点，页面会自己去查结果。" />
      </div>

      <div class="review-paper">
        <section class="paper-block">
          <h2 class="brief-title">{{ briefTitle }}</h2>
          <!-- 有多种动作类型（或含删除）时列出明细计数。 -->
          <p v-if="showCountLine" class="brief-count">{{ countText }}</p>

          <div class="brief-block">
            <span class="brief-label">AI 为什么这么改</span>
            <p class="brief-reason">{{ proposal.reason || '（没有写）' }}</p>
          </div>

          <p v-if="checkLine" class="brief-check" :class="checkLine.ok ? 'ok' : 'bad'">
            {{ checkLine.ok ? '✓' : '✗' }} {{ checkLine.text }}
          </p>

          <p v-for="(warn, wi) in orderWarnings" :key="`ow-${wi}`" class="brief-warn">
            ⚠ {{ warn }}
          </p>

        </section>

        <!-- 大提案导航工具栏（多月或 4 张以上凭证时出现）：按月筛选、只看变动行、一键折叠。 -->
        <section v-if="showFilterBar" class="paper-block review-toolbar">
          <div v-if="availablePeriods.length > 1" class="toolbar-periods">
            <button type="button" class="period-pill" :class="{ active: activePeriod === 'ALL' }"
                    @click="activePeriod = 'ALL'">
              全部（{{ ops.length }}）
            </button>
            <button v-for="p in availablePeriods" :key="p.code" type="button"
                    class="period-pill" :class="{ active: activePeriod === p.code }"
                    @click="activePeriod = p.code">
              {{ p.code }}（{{ p.count }}）
            </button>
          </div>
          <div class="toolbar-controls">
            <label v-if="count.update > 0" class="toolbar-toggle">
              <input v-model="onlyChangedRows" type="checkbox" />
              <span>只看有变动的分录</span>
            </label>
            <button type="button" class="toolbar-btn" @click="toggleAllCollapsed">
              {{ allVisibleCollapsed ? '全部展开' : '全部折叠' }}
            </button>
          </div>
        </section>

        <!-- 第二阶段的动作：各按各的业务内容左右对照。**不套凭证分录那张表** ——
             删凭证看的是释放了什么，改科目看的是年度与前后值，整理看的是旧号新号。 -->
        <section v-for="(op, index) in actionOps" :key="`acc-${index}`" class="paper-block">
          <div class="op-head">
            <h2>{{ op.title }}</h2>
            <span v-if="op.subtitle" class="op-sub">{{ op.subtitle }}</span>
          </div>

          <div class="compare">
            <div class="compare-head">
              <div class="cell">{{ beforeLabel }}</div>
              <div class="cell">{{ afterLabel }}</div>
            </div>

            <div v-for="(r, i) in op.rows" :key="i" class="compare-row" :class="{ 'is-changed': r.changed }">
              <div v-for="(side, si) in [r.left, r.right]" :key="si" class="cell" :class="si === 0 ? 'before' : 'after'">
                <span v-if="side.label || side.total" class="line-head">
                  <span v-if="side.label" class="line-label">{{ side.label }}</span>
                  <span v-if="side.total" class="line-total">{{ side.total }}</span>
                </span>
                <span v-if="side.text" class="line-text">{{ side.text }}</span>
                <span v-if="side.sub" class="line-sub">{{ side.sub }}</span>
                <ul v-if="side.items && side.items.length" class="mini-list">
                  <li v-for="(item, j) in side.items" :key="j">
                    <span class="line-main">{{ item.main }}</span>
                    <span v-if="item.sub" class="line-sub">{{ item.sub }}</span>
                  </li>
                </ul>
                <span v-if="side.lines && side.lines.length" class="mini-lines">
                  <span v-for="(line, j) in side.lines" :key="j" class="line-main">
                    <span class="subject">{{ line.subject }}</span>
                    <span class="dir">{{ line.dir }}</span>
                    <span class="amount" :class="{ red: line.red }">{{ line.amount }} 元</span>
                    <span v-if="line.summary" class="line-sub">{{ line.summary }}</span>
                  </span>
                </span>
                <span v-if="side.empty" class="muted">{{ side.empty }}</span>
              </div>
            </div>
          </div>

          <p v-for="(note, i) in op.notes" :key="i" class="op-note">{{ note }}</p>
        </section>

        <!-- 首期：凭证新增/修改/删除 —— 老的分录对照表扩展支持删除与大提案折叠筛选。 -->
        <template v-if="!accounting">
        <section v-for="{ op, index } in visibleOps" :key="index" class="paper-block">
          <div class="op-head" :class="{ 'is-collapsible': ops.length > 1 }"
               @click="ops.length > 1 && toggleCollapsed(index)">
            <h2>{{ op.title }}</h2>
            <span v-if="op.remove" class="op-removed">将删除</span>
            <span v-if="!op.create && !op.remove && op.changedCount" class="op-changed">改了 {{ op.changedCount }} 处</span>
            <span v-if="op.orderChanged" class="op-changed">分录顺序调整</span>
            <span class="op-sub">{{ opSubtitle(op) }}</span>
            <p v-if="!op.remove" class="balance-note" :class="{ bad: !op.total.balanced }">
              {{ op.total.balanced ? '✓ 借贷平' : '✗ 借贷不平，请不要确认' }}
            </p>
            <span v-if="ops.length > 1" class="op-fold-hint">{{ isCollapsed(index) ? '展开' : '收起' }}</span>
          </div>
          <div v-show="!isCollapsed(index)" class="compare">
            <div class="compare-head">
              <div class="cell">{{ beforeLabel }}</div>
              <div class="cell">{{ afterLabel }}</div>
            </div>

            <div v-if="op.create" class="compare-row">
              <div class="cell before muted">这张凭证还不存在</div>
              <div class="cell after">{{ applied ? '已新增这张凭证' : terminal ? '原拟新增这张凭证' : '确认后新增这张凭证' }}</div>
            </div>

            <div v-if="op.remove" class="compare-row is-removed">
              <div class="cell before">原凭证（将整张删除）</div>
              <div class="cell after muted">{{ applied ? '这张凭证已被删除' : terminal ? '原拟删除这张凭证' : '确认后这张凭证将被删除' }}</div>
            </div>

            <!-- AI 能改的头字段只有日期/备注这两个；哪个真变了就显哪一个 ——
                 没变的字段不上页，改了的字段绝不能藏起来（藏了就等于让人确认没看过的内容）。 -->
            <div v-if="op.dateChanged" class="compare-row is-changed">
              <div class="cell before">
                <span class="line-label">日期</span>
                <span class="line-text">{{ cnDate(op.dateBefore) }}</span>
              </div>
              <div class="cell after">
                <span class="line-label">日期</span>
                <span class="line-text">{{ cnDate(op.date) }}</span>
              </div>
            </div>

            <div v-if="op.remark.changed" class="compare-row is-changed">
              <div class="cell before">
                <span class="line-label">备注</span>
                <span class="line-text">{{ op.remark.before || '（空）' }}</span>
              </div>
              <div class="cell after">
                <span class="line-label">备注</span>
                <span class="line-text">{{ op.remark.after || '（空）' }}</span>
              </div>
            </div>

            <div v-for="row in displayRows(op)" :key="row.index"
                 class="compare-row" :class="[`is-${row.state}`, { quiet: row.state === 'same' }]">
              <div class="cell before">
                <template v-if="row.before">
                  <span class="mini-lines entry-lines">
                    <span class="line-main">
                      <span class="dir">{{ row.before.dir }}</span>
                      <span class="subject">{{ row.before.subject }}</span>
                      <span class="amount" :class="{ red: row.before.red }">{{ row.before.amount }} 元</span>
                      <span v-if="row.before.summary || row.before.auxText" class="line-sub">
                        {{ row.before.summary }}<template v-if="row.before.summary && row.before.auxText"> · </template><template v-if="row.before.auxText">辅助：{{ row.before.auxText }}</template>
                      </span>
                    </span>
                  </span>
                </template>
                <span v-else class="muted">没有这一行</span>
              </div>
              <div class="cell after">
                <template v-if="row.after">
                  <span class="mini-lines entry-lines">
                    <span class="line-main">
                      <!-- 每一处变化都要有**文字**标记，不能只靠左边那条颜色：
                           科目换了名字、金额改了数、摘要改了几个字，都长得很像。 -->
                      <span class="dir">{{ row.after.dir }}<em v-if="row.directionChanged" class="chip">方向变更</em></span>
                      <span class="subject">{{ row.after.subject }}<em v-if="row.subjectChanged" class="chip">换了科目</em></span>
                      <span class="amount" :class="{ red: row.after.red, strong: row.amountChanged }">{{ row.after.amount }} 元</span>
                      <!-- 金额的变化量挂在金额下面一行，不跟金额挤在一行（用户 2026-11-14 定的）。 -->
                      <span v-if="row.amountChanged || row.delta" class="amount-change">
                        <em v-if="row.amountChanged" class="chip">变了</em>
                        <span v-if="row.delta" class="delta">{{ row.delta }} 元</span>
                      </span>
                      <span v-if="row.after.summary || row.summaryChanged || row.after.auxText || row.auxChanged" class="line-sub">
                        {{ row.after.summary || (row.summaryChanged ? '（摘要已清空）' : '') }}
                        <em v-if="row.summaryChanged" class="chip">变了</em>
                        <template v-if="row.after.auxText || row.auxChanged">
                          <template v-if="row.after.summary || row.summaryChanged"> · </template>
                          辅助：{{ row.after.auxText || '（已清空）' }}
                          <em v-if="row.auxChanged" class="chip">辅助变更</em>
                        </template>
                      </span>
                    </span>
                  </span>
                </template>
                <span v-else class="muted">{{ applied ? '这一行已删除' : terminal ? '原拟删除这一行' : '这一行会被删掉' }}</span>
              </div>
            </div>

            <div v-if="hiddenSameCount(op) > 0" class="compare-row hidden-same-row">
              <div class="cell before muted">已折叠 {{ hiddenSameCount(op) }} 条未变分录</div>
              <div class="cell after muted">取消勾选「只看有变动的分录」可查看全部</div>
            </div>

            <div class="compare-row compare-total" :class="{ 'is-changed': op.total.changed }">
              <div class="cell before">
                <span class="line-main total-line">
                  <span class="total-label">合计</span>
                  <span class="amount">{{ op.total.before ? `${op.total.before} 元` : '—' }}</span>
                </span>
              </div>
              <div class="cell after">
                <span class="line-main total-line">
                  <span class="total-label">合计</span>
                  <span class="amount strong">{{ op.remove ? '已删除' : (op.total.after ? `${op.total.after} 元` : '—') }}</span>
                  <span v-if="op.total.changed && op.total.delta" class="delta">{{ op.total.delta }} 元</span>
                </span>
              </div>
            </div>
          </div>
        </section>
        </template>

        <!-- 执行回执：首期是凭证快照，第二阶段是「做了什么」的一句话。 -->
        <section v-if="accounting && actionResults.length" class="paper-block">
          <h2 class="brief-title">已经执行完</h2>
          <div v-for="(row, i) in actionResults" :key="i" class="result-row">
            <span>{{ row.text }}</span>
          </div>
        </section>

        <section v-else-if="resultRows.length" class="paper-block">
          <h2 class="brief-title">已经保存成这几张凭证</h2>
          <div v-for="(row, i) in resultRows" :key="i" class="result-row">
            <span class="result-no">{{ row.voucher_no || '—' }}</span>
            <span>{{ cnDate(row.voucher_date) }}</span>
            <span v-if="row.deleted" class="result-deleted">已删除（原合计 {{ row.totals.debit || '—' }} 元）</span>
            <span v-else class="result-total">合计 {{ row.totals.debit }} 元</span>
          </div>
        </section>

      </div>

      <footer class="review-actions">
        <div v-if="footerAlertText" class="footer-alert" role="alert">
          {{ footerAlertText }}
        </div>
        <div class="footer-bar">
          <p class="action-hint">{{ actionHint }}</p>
          <!-- 提案有终态了（已保存/已驳回）就只剩一句说明：再摆两个点不动的按钮
               会让人以为还能操作。 -->
          <div v-if="!terminal" class="action-buttons">
            <el-button :disabled="busy || verifying || rejecting" :loading="rejecting"
                       @click="askReject">
              不用改
            </el-button>
            <el-button v-if="staleDetected || stateUnknown" :loading="loading" @click="load">重新加载</el-button>
            <el-button type="primary" :disabled="!canConfirm || busy || verifying || rejecting"
                       @click="openConfirm">
              {{ confirmButtonText }}
            </el-button>
          </div>
          <div v-else-if="applied && bookId" class="action-buttons">
            <el-button type="primary" plain @click="goToBookVouchers">去这本账看凭证</el-button>
          </div>
        </div>
      </footer>
    </template>

    <el-dialog v-model="confirmVisible" :title="confirmDialogTitle" width="440px"
               :close-on-click-modal="false"
               :close-on-press-escape="!busy && !verifying"
               :show-close="!busy && !verifying"
               @opened="onConfirmOpened" @closed="onConfirmClosed">
      <ul class="confirm-list">
        <li>你要确认的改动：{{ confirmSummary }}。</li>
        <li>确认之后：{{ confirmEffect }}，你的账从这一刻才改动。</li>
      </ul>
      <el-alert v-if="confirmError" type="error" :closable="false" show-icon
                :title="confirmError" class="confirm-error" />
      <!-- 要不要复核当前密码由服务端决定（提案里冻结着）。免密码的动作
           **照样要本人点确认** —— 不自动提交，也没有第二个人的闸。 -->
      <template v-if="requiresPassword">
        <p class="confirm-password">请输入你的当前密码（只核对这一次，不会保存）</p>
        <el-input ref="passwordInputRef" v-model="password" type="password" show-password
                  :disabled="busy || verifying"
                  autocomplete="current-password" placeholder="当前密码" @keyup.enter="doConfirm" />
      </template>
      <p v-else class="confirm-password">
        这次不用再输密码 —— 但仍要你本人点「确认保存」才会写进账里。
      </p>
      <template #footer>
        <el-button :disabled="busy || verifying" @click="confirmVisible = false">再想想</el-button>
        <el-button type="primary" :loading="busy"
                   :disabled="!canConfirm || busy || verifying || (requiresPassword && !password)"
                   @click="doConfirm">
          确认保存
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { blockedSummary, useProposalReview } from '@/composables/useProposalReview'
import { useSessionStore } from '@/stores/session'
import { plainVoucher, proposalCounts, voucherTotals } from '@/utils/proposalDiff'
import {
  actionSummary, isAccountingProposal, plainActions, plainResults,
} from '@/utils/proposalActions'
import { proposalStatusText } from '@/utils/proposalStatus'

const route = useRoute()
const router = useRouter()
const sessionStore = useSessionStore()

/** 路径里的 book_id：只接受正整数；缺了就是一条不完整的链接。 */
const bookId = ref((() => {
  const n = Number(route.query?.book_id)
  return Number.isInteger(n) && n > 0 ? n : 0
})())
/** 提案号只接受 URL 安全字符，挡住把路径拼歪的输入（真正的校验在服务端）。 */
const proposalId = ref((() => {
  const raw = String(route.params?.id || '')
  return /^[A-Za-z0-9_-]{1,128}$/.test(raw) ? raw : ''
})())

const review = useProposalReview(bookId.value, proposalId.value)
const {
  proposal, loading, loadError, busy, verifying, staleDetected, stateUnknown,
  terminal, expired, remainingMs, canConfirm, requiresPassword, unknownAction,
  load, confirm, reject, start, dispose,
} = review
let alive = true

/**
 * 换一张提案（页内点「其他提案」跳过去）。
 *
 * **组件不会因为路由参数变化而重建** —— 不盯着参数就会一直显示上一张，
 * 甚至拿上一张的摘要去确认。盯上了就重新加载那张。
 */
watch(
  () => [String(route.params?.id || ''), String(route.query?.book_id || '')],
  () => {
    if (!alive) return
    const n = Number(route.query?.book_id)
    const nextBookId = Number.isInteger(n) && n > 0 ? n : 0
    const raw = String(route.params?.id || '')
    const nextId = /^[A-Za-z0-9_-]{1,128}$/.test(raw) ? raw : ''
    password.value = ''
    confirmVisible.value = false
    rejecting.value = false
    bookId.value = nextBookId
    proposalId.value = nextId
    void review.retarget(nextBookId, nextId)
  },
)

const password = ref('')
const confirmVisible = ref(false)
const confirmError = ref('')
const passwordInputRef = ref(null)
const rejecting = ref(false)
const activePeriod = ref('ALL')
const onlyChangedRows = ref(false)
const collapsedSet = ref(new Set())

const statusText = computed(() => proposalStatusText(
  proposal.value?.status, proposal.value?.executed_directly))
const applied = computed(() => String(proposal.value?.status || '').toUpperCase() === 'APPLIED')
const statusClass = computed(() => {
  const s = String(proposal.value?.status || '').toUpperCase()
  if (s === 'PENDING') return 'is-wait'
  if (s === 'APPLIED') return 'is-applied'
  return 'is-off'
})

const remainText = computed(() => {
  if (terminal.value) return ''   // 终态谈「还剩几分钟」没有意义
  if (remainingMs.value === null) return ''
  if (remainingMs.value <= 0) return '已经过期，不能确认了'
  const minutes = Math.max(1, Math.ceil(remainingMs.value / 60000))
  return `还剩 ${minutes} 分钟`
})
const isExpiringSoon = computed(() => remainingMs.value !== null && remainingMs.value > 0 && remainingMs.value <= 5 * 60000)

const count = computed(() => proposalCounts(proposal.value))
const showCountLine = computed(() => {
  const c = count.value
  const kinds = [c.create, c.update, c.delete].filter((n) => n > 0).length
  return kinds > 1 || (c.delete > 0 && !accounting.value)
})
const countText = computed(() => {
  const c = count.value
  if (!c.total) return '—'
  const parts = []
  if (c.create) parts.push(`新增 ${c.create} 张`)
  if (c.update) parts.push(`修改 ${c.update} 张`)
  if (c.delete) parts.push(`删除 ${c.delete} 张`)
  return parts.join(' · ')
})
const orderWarnings = computed(() => (
  Array.isArray(proposal.value?.order_warnings) ? proposal.value.order_warnings : []
))

/**
 * 第二阶段（账务变更）提案：**不套凭证分录那张表**。
 *
 * 删凭证要看到「释放了什么」，改科目要看到「所属年度与前后值」，记账要看到
 * 「每张凭证现在什么状态」，整理要看到「旧号→新号」，结账要看到「连带哪几个
 * 期间」—— 各按各的业务内容左右对照。
 */
const accounting = computed(() => isAccountingProposal(proposal.value))
// 首期提案走下面那张老的分录对照表；这一组只画第二阶段的动作 ——
// 否则首期的 update_voucher 会在这里落成一行「这一条改动本页不认识」。
const actionOps = computed(() => (accounting.value ? plainActions(proposal.value) : []))
const actionResults = computed(() => plainResults(proposal.value))
const actionSummaryText = computed(() => actionSummary(proposal.value))

const briefTitle = computed(() => {
  if (accounting.value) return actionSummaryText.value.title
  const c = count.value
  const applied = String(proposal.value?.status || '').toUpperCase() === 'APPLIED'
  if (!c.total) return applied ? '已经保存好了' : '这次 AI 要改几张凭证'
  return applied ? `这次已经改好 ${c.total} 张凭证` : `这次 AI 要改 ${c.total} 张凭证`
})

const bookLabel = computed(() => proposal.value?.book_name || '未知账套')
const periodLabel = computed(() => {
  const code = String(proposal.value?.period_code || '')
  const months = (proposal.value?.periods || []).length
  // 跨年提案：2024~2026
  const crossYear = /^(\d{4})~(\d{4})$/.exec(code)
  if (crossYear) {
    return `${crossYear[1]}–${crossYear[2]} 年度${months ? `（${months} 个月）` : ''}的账`
  }
  // 同年多月：2026-06~08
  const sameYearSpan = /^(\d{4})-(\d{2})~(\d{2})$/.exec(code)
  if (sameYearSpan) {
    return `${sameYearSpan[1]}年${Number(sameYearSpan[2])}月–${Number(sameYearSpan[3])}月的账`
  }
  // 跨年多月：2025-12~26-02
  const crossMonthSpan = /^(\d{4})-(\d{2})~(\d{2})-(\d{2})$/.exec(code)
  if (crossMonthSpan) {
    return `${crossMonthSpan[1]}年${Number(crossMonthSpan[2])}月–20${crossMonthSpan[3]}年${Number(crossMonthSpan[4])}月的账`
  }
  // 年度提案：period_code 是四位年份，实际覆盖的月份在 periods 里。
  if (/^\d{4}$/.test(code)) {
    return `${code} 年度${months ? `（${months} 个月）` : ''}的账`
  }
  const text = cnPeriod(code)
  return text ? `${text}的账` : ''
})

const actionHint = computed(() => {
  if (terminal.value) {
    // 直接执行的那一份**从来没有人确认过** —— 说「不能确认也不能驳回」会让人
    // 以为自己漏掉了什么。
    if (proposal.value?.executed_directly) {
      return '这张改动已经由 AI 直接执行并落库了，没有待你确认的步骤。'
    }
    return `这张提案已经结束（${statusText.value}），不能再确认或驳回。`
  }
  if (staleDetected.value) return '账上内容变了。请先点「重新加载」，重新看一遍再决定。'
  if (stateUnknown.value) return '刚才那一下的结果还没核实到。可以点「重新加载」重新看一遍再决定。'
  if (accounting.value) return '确认后这次改动才会写进账里。选「不用改」你的账一个数都不会动。'
  return '确认后凭证才会存进去。选「不用改」你的账一个数都不会动。'
})

const confirmButtonText = computed(() => (
  accounting.value ? actionSummaryText.value.confirm : `就这样改，保存 ${count.value.total} 张凭证`
))
const confirmDialogTitle = computed(() => (accounting.value ? '确认这次改动？' : '确认保存这条修改？'))
const confirmSummary = computed(() => (
  accounting.value ? actionSummaryText.value.title : `${count.value.total} 张凭证`
))
const confirmEffect = computed(() => (
  accounting.value ? actionSummaryText.value.effect : '凭证才会真的存进去'
))

const systemBlocked = computed(() => blockedSummary(proposal.value))

/**
 * 系统核对结论那一行。
 *
 * **已保存 / 已驳回不是「没通过」**：那两种是正常结局，说成「✗ 系统没通过」
 * 会让人以为这次改动没落库。所以只有真的被挡住时才出 ✗。
 */
const checkLine = computed(() => {
  const status = String(proposal.value?.status || '').toUpperCase()
  if (status === 'APPLIED') {
    // 直接执行的那一份**没有人确认过**，说成「按你确认的」是撒谎。
    return proposal.value?.executed_directly
      ? { ok: true, text: 'AI 已直接执行并保存好了（这一步不需要你确认）' }
      : { ok: true, text: '已经按你确认的保存好了' }
  }
  if (status === 'REJECTED') return { ok: true, text: '已驳回，你的账没有任何改动' }
  // 能确认时**不再说一句「系统已经替你核对过，可以保存」**（用户 2026-11-14 定的）：
  // 按钮就在下面，能点就是能存；真要说不的时候下面那几个分支才出声。
  if (proposal.value?.can_confirm) return null
  if (terminal.value) return { ok: true, text: systemBlocked.value || '这张提案已经结束，不会再改动任何账务数据' }
  if (systemBlocked.value) return { ok: false, text: `现在不能确认：${systemBlocked.value}` }
  return { ok: false, text: '现在不能确认' }
})

/** 对照表两栏的标题：执行前后要换词 —— 执行后「现在」那一栏已经过时了。 */
const beforeLabel = computed(() => (
  String(proposal.value?.status || '').toUpperCase() === 'APPLIED' ? '原来' : '现在'
))
const afterLabel = computed(() => {
  const status = String(proposal.value?.status || '').toUpperCase()
  if (status === 'APPLIED') return '已保存'
  if (terminal.value) return '本来会改成'
  return '确认后'
})

const errorText = computed(() => {
  const error = proposal.value?.error
  if (!error) return ''
  if (typeof error === 'string') return error
  return error.message || error.code || '执行失败'
})

// ---- 「给人看」的对照表数据源 ----
const ops = computed(() => (proposal.value?.operations || []).map(plainVoucher))

const availablePeriods = computed(() => {
  const map = new Map()
  for (const op of ops.value) {
    if (!op.periodCode) continue
    map.set(op.periodCode, (map.get(op.periodCode) || 0) + 1)
  }
  return [...map.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([code, n]) => ({ code, count: n }))
})

const showFilterBar = computed(() => !accounting.value
  && (availablePeriods.value.length > 1 || ops.value.length >= 4))

const visibleOps = computed(() => {
  const items = ops.value.map((op, index) => ({ op, index }))
  if (activePeriod.value === 'ALL') return items
  return items.filter(({ op }) => op.periodCode === activePeriod.value)
})

const allVisibleCollapsed = computed(() => visibleOps.value.length > 0
  && visibleOps.value.every(({ index }) => collapsedSet.value.has(index)))

function isCollapsed(index) {
  return collapsedSet.value.has(index)
}

function toggleCollapsed(index) {
  const next = new Set(collapsedSet.value)
  if (next.has(index)) next.delete(index)
  else next.add(index)
  collapsedSet.value = next
}

function toggleAllCollapsed() {
  const next = new Set(collapsedSet.value)
  if (allVisibleCollapsed.value) {
    for (const { index } of visibleOps.value) next.delete(index)
  } else {
    for (const { index } of visibleOps.value) next.add(index)
  }
  collapsedSet.value = next
}

function displayRows(op) {
  if (!onlyChangedRows.value || op.create || op.remove) return op.rows
  const changed = op.rows.filter((row) => row.state !== 'same')
  return changed.length ? changed : op.rows
}

function hiddenSameCount(op) {
  if (!onlyChangedRows.value || op.create || op.remove) return 0
  const shown = displayRows(op).length
  return Math.max(0, op.rows.length - shown)
}

const footerAlertText = computed(() => {
  if (unknownAction.value) return '这份提案里有本页不认识的改动，不能确认。'
  if (staleDetected.value) return '账上内容变了，预览已失效，请点「重新加载」。'
  if (stateUnknown.value) return '刚才那一下的结果还没核实到，请点「重新加载」确认。'
  if (expired.value) return '这张提案已经过期，请让 AI 重新提交。'
  if (errorText.value) return `保存没有成功：${errorText.value}`
  if (systemBlocked.value && !terminal.value) return `现在不能确认：${systemBlocked.value}`
  return ''
})

watch(() => proposal.value?.id, () => {
  activePeriod.value = 'ALL'
  onlyChangedRows.value = false
  collapsedSet.value = new Set()
})

const resultRows = computed(() => {
  const result = Array.isArray(proposal.value?.result) ? proposal.value.result : []
  return result.map((snapshot) => ({
    voucher_no: snapshot?.voucher_no,
    voucher_date: snapshot?.voucher_date,
    status: snapshot?.status,
    deleted: Boolean(snapshot?.deleted || snapshot?.action === 'delete_voucher'),
    totals: voucherTotals(snapshot),
  }))
})

async function goToBookVouchers() {
  if (!bookId.value) return
  try {
    await sessionStore.setBook(bookId.value)
  } catch {
    // 切换账套失败时仍回列表页
  }
  void router.push('/vouchers')
}

/** 一句话交代这张凭证是什么：日期 · 凭证号。 */
function opSubtitle(op) {
  const date = cnDate(op.date)
  const no = op.create ? '保存时按正常规则自动排号'
    : op.remove ? (op.voucherNo || '')
      : (op.voucherNo || '改到目标月份后按该期间重新排号')
  return [date, no].filter(Boolean).join(' · ')
}

/** `2026-11-20` → `2026年11月20日`；认不出来就原样显示。 */
function cnDate(text) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(text || ''))
  return m ? `${m[1]}年${Number(m[2])}月${Number(m[3])}日` : String(text || '')
}

/** `2026-11` → `2026年11月`。 */
function cnPeriod(text) {
  const m = /^(\d{4})-(\d{2})$/.exec(String(text || ''))
  return m ? `${m[1]}年${Number(m[2])}月` : String(text || '')
}

function openConfirm() {
  if (!canConfirm.value || busy.value || verifying.value || rejecting.value) return
  password.value = ''
  confirmError.value = ''
  confirmVisible.value = true
}

function onConfirmOpened() {
  if (requiresPassword.value) {
    void nextTick(() => {
      if (alive && confirmVisible.value) passwordInputRef.value?.focus?.()
    })
  }
}

function onConfirmClosed() {
  password.value = ''
  confirmError.value = ''
}

async function doConfirm() {
  if (!alive || busy.value || verifying.value || rejecting.value) return
  if (requiresPassword.value && !password.value) return ElMessage.warning('请输入当前密码')
  confirmError.value = ''
  const path = route.fullPath
  // 免密码的动作照样要本人点这一下 —— 只是不替服务端「顺手」递一个空密码。
  const result = await confirm(requiresPassword.value ? password.value : '')
  if (!alive || path !== route.fullPath || result.reason === 'retargeted') return
  if (result.reason === 'busy') return
  password.value = ''
  if (result.ok) {
    confirmVisible.value = false
    ElMessage.success(result.recovered
      ? (accounting.value ? '执行结果已核实：改动已生效' : '执行结果已核实：凭证已保存')
      : (accounting.value ? '改动已生效' : '凭证已保存'))
    return
  }
  if (result.reason === 'password') {
    ElMessage.warning('请输入当前密码')
    return
  }
  if (result.reason === 'unknown-action') {
    confirmVisible.value = false
    ElMessage.warning('这份提案里有本页不认识的改动，不能确认。请让 AI 重新提交一份。')
    return
  }
  if (result.reason === 'stale') {
    confirmVisible.value = false
    ElMessage.warning('预览已失效或当前无法核实状态。请重新加载后查看最新结果。')
    return
  }
  if (result.reason === 'unknown') {
    confirmVisible.value = false
    ElMessage.warning('没能确认刚才那一下有没有保存成功。页面会自己继续查，也可以重新加载后再点一次确认（服务端不会重复执行）。')
    return
  }
  if (result.reason === 'not-applied') {
    confirmVisible.value = false
    ElMessage.warning('没有保存成：这张提案已经结束，你的账一个数都没动。')
    return
  }
  // rejected：若提案本身仍可确认（如输错当前密码），留在弹窗内重输并聚焦密码框，
  // 不把弹窗关掉让人重头点一次；仅当提案已失效或不可确认时关闭弹窗。
  if (!terminal.value && canConfirm.value) {
    confirmError.value = result.error?.response?.data?.detail
      || result.error?.message
      || '确认未通过，请检查后重试'
    if (requiresPassword.value) {
      void nextTick(() => {
        if (alive && confirmVisible.value) passwordInputRef.value?.focus?.()
      })
    }
    return
  }
  confirmVisible.value = false
}

async function askReject() {
  if (!alive || terminal.value || busy.value || verifying.value || rejecting.value) return
  const path = route.fullPath
  rejecting.value = true
  try {
    try {
      await ElMessageBox.confirm(
        '驳回后这张提案就作废了，你的账一个数都不会动。确定不用改吗？',
        '确定不用改吗',
        { type: 'warning', confirmButtonText: '确定不用改', cancelButtonText: '再看看' },
      )
    } catch {
      return
    }
    if (!alive || path !== route.fullPath) return
    const result = await reject()
    if (!alive || path !== route.fullPath || result.reason === 'retargeted') return
    if (result.ok) ElMessage.success('已驳回，你的账没有任何改动')
  } catch {
    // 拦截器统一发声
  } finally {
    if (alive && path === route.fullPath) rejecting.value = false
  }
}

onMounted(() => {
  if (!bookId.value || !proposalId.value) return
  start()
  void load()
})
onUnmounted(() => {
  alive = false
  dispose()
})
</script>

<style scoped>
.review-page {
  max-width: 820px;
  margin: 0 auto;
  padding: 24px 16px 96px;
}

/* ---------------- 顶部 ---------------- */
.review-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  margin-bottom: 16px;
}
.review-heading h1 { margin: 0; font-size: 22px; line-height: 1.4; letter-spacing: -0.01em; }
.review-sub { margin: 5px 0 0; color: var(--cwq-muted); font-size: 13px; }
.review-side { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.review-badge {
  font-size: 12px;
  line-height: 1;
  padding: 6px 10px;
  border-radius: 999px;
  font-weight: 600;
}
.review-badge.is-wait { background: #fef3c7; color: #92400e; }
.review-badge.is-applied { background: #dcfce7; color: #15803d; }
.review-badge.is-off { background: #f1f5f9; color: #64748b; }
.review-remain { font-size: 12px; color: var(--cwq-muted); white-space: nowrap; }
.review-remain.warn { color: var(--cwq-warn); font-weight: 600; }
.review-back {
  padding: 7px 11px;
  border: 1px solid var(--cwq-border);
  border-radius: 6px;
  color: #4567aa;
  background: #fff;
  font-size: 13px;
  text-decoration: none;
}
.review-back:hover { border-color: #9db4e5; }

/* ---------------- 「会发生什么」 ---------------- */
.review-hero {
  border-radius: 10px;
  padding: 16px 18px 14px;
  margin-bottom: 14px;
  border: 1px solid transparent;
  border-left: 3px solid var(--cwq-primary);
}
.review-hero.is-wait { background: #f5f8ff; border-color: #dbe7ff; border-left-color: var(--cwq-primary); }
.hero-title { margin: 0; font-size: 16px; font-weight: 700; }
.review-hero.is-wait .hero-title { color: #1d4ed8; }
.hero-desc { margin: 6px 0 0; font-size: 13px; line-height: 1.7; color: #475569; }

.review-notices { display: flex; flex-direction: column; gap: 8px; margin-bottom: 12px; }
.review-loading, .review-error { margin-bottom: 12px; }
.review-error p { margin: 0 0 10px; }

/* ---------------- 一张连续的纸面 ---------------- */
.review-paper {
  background: #fff;
  border: 1px solid var(--cwq-border);
  border-radius: 10px;
  overflow: hidden;
}
.paper-block { padding: 18px 20px; }
/* 从第二块起，标题上下各留一样的白：上面那道分隔线到标题 11px，
   标题到对照表也是 11px（用户 2026-11-14 指出的）。 */
.paper-block + .paper-block { border-top: 1px solid #f1f5f9; padding-top: 10px; }

/* ---------------- 摘要 ---------------- */
.brief-title { margin: 0; font-size: 16px; }
.brief-count { margin: 4px 0 0; font-size: 13px; color: var(--cwq-muted); }
.brief-block { margin-top: 14px; padding-top: 12px; border-top: 1px solid #f1f5f9; }
.brief-label { font-size: 13px; color: var(--cwq-muted); }
.brief-reason {
  margin: 4px 0 0;
  padding-left: 10px;
  border-left: 2px solid var(--cwq-border);
  font-size: 14px;
  line-height: 1.8;
}
.brief-check { margin: 12px 0 0; font-size: 13px; }
.brief-check.ok { color: var(--cwq-ok); }
.brief-check.bad { color: var(--cwq-danger); }
.brief-warn { margin: 8px 0 0; font-size: 12px; color: #b45309; line-height: 1.6; }

/* ---------------- 大提案筛选与折叠栏 ---------------- */
.review-toolbar {
  display: flex;
  flex-direction: column;
  gap: 10px;
  background: #f8fafc;
  padding-top: 12px !important;
  padding-bottom: 12px !important;
}
.toolbar-periods { display: flex; flex-wrap: wrap; gap: 6px; }
.period-pill {
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid var(--cwq-border);
  background: #fff;
  color: #475569;
  font-size: 12px;
  cursor: pointer;
}
.period-pill.active {
  background: var(--cwq-primary);
  border-color: var(--cwq-primary);
  color: #fff;
  font-weight: 600;
}
.toolbar-controls {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.toolbar-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: #475569;
  cursor: pointer;
}
.toolbar-btn {
  padding: 4px 10px;
  border: 1px solid var(--cwq-border);
  border-radius: 6px;
  background: #fff;
  color: #475569;
  font-size: 12px;
  cursor: pointer;
}
.toolbar-btn:hover { border-color: #9db4e5; color: #1d4ed8; }

/* ---------------- 对照表 ---------------- */
.op-head {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 11px;
}
.op-head.is-collapsible { cursor: pointer; user-select: none; }
.op-head h2 { margin: 0; font-size: 15px; }
.op-removed {
  font-size: 11px;
  font-weight: 600;
  color: #b91c1c;
  background: #fee2e2;
  border-radius: 4px;
  padding: 2px 7px;
}
.op-fold-hint {
  font-size: 12px;
  color: #64748b;
  margin-left: 4px;
}
.hidden-same-row .cell { padding-top: 7px; padding-bottom: 7px; background: #fafbfc; }
.result-deleted { color: #b91c1c; font-size: 13px; }
.op-changed {
  font-size: 11px;
  font-weight: 600;
  color: #92400e;
  background: #fef3c7;
  border-radius: 4px;
  padding: 2px 7px;
}
.op-sub { font-size: 12px; color: var(--cwq-muted); }
.op-remark { margin: 0 0 10px; font-size: 13px; color: var(--cwq-muted); }

.compare { border: 1px solid var(--cwq-border); border-radius: 8px; overflow: hidden; }
.compare-head,
.compare-row { display: grid; grid-template-columns: 1fr 1fr; }
.compare-head .cell {
  background: #f8fafc;
  font-weight: 600;
  font-size: 12px;
  color: #64748b;
  letter-spacing: 0.02em;
}
.compare-row { border-top: 1px solid #f1f5f9; }
.compare-row.quiet .subject { color: #64748b; }
.compare-row.is-changed .cell.after { box-shadow: inset 3px 0 0 #f59e0b; }
.compare-row.is-added .cell.after { box-shadow: inset 3px 0 0 #16a34a; background: #f0fdf4; }
.compare-row.is-removed .cell.before { box-shadow: inset 3px 0 0 #dc2626; background: #fef2f2; }
.cell {
  padding: 10px 12px;
  min-width: 0;
  display: flex;
  flex-direction: column;
  /* 两侧行高不一样时（一边一张凭证、一边三行说明），短的那边居中，
     不要贴着上沿留一段空白。 */
  justify-content: center;
  gap: 3px;
}
.cell.after { border-left: 1px solid #f1f5f9; }
.line-label { font-size: 12px; color: var(--cwq-muted); }
/* 凭证号·日期一行，合计靠这行的右边（用户 2026-11-14 定的）。 */
.line-head { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; }
.line-total { font-size: 13px; }
/* 合计一行：标签与金额同一行、上下居中，标签不再是灰色小字（用户 2026-11-14 定的）。 */
.total-line { align-items: center; }
.total-label { font-size: 14px; }
.line-text { font-size: 13px; line-height: 1.7; white-space: pre-wrap; word-break: break-word; }
.line-main { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; }
.subject { font-size: 14px; }
.dir {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 4px;
  background: #f1f5f9;
  color: #475569;
}
.amount {
  margin-left: auto;
  font-variant-numeric: tabular-nums;
  font-size: 14px;
  white-space: nowrap;
}
.amount.strong { font-weight: 700; font-size: 15px; }
.amount.red { color: var(--cwq-danger); }
.delta {
  font-size: 12px;
  font-weight: 600;
  color: #b45309;
  background: #fef3c7;
  border-radius: 4px;
  padding: 1px 6px;
  white-space: nowrap;
}
.line-sub { font-size: 12px; color: #64748b; line-height: 1.6; white-space: pre-wrap; word-break: break-word; }
/* 账务提案的一条分录（版式按用户 2026-11-14 的批注）：
   最左边方向徽章，右边科目名 + 紧贴它下面的摘要，最右金额整块上下居中。 */
.mini-lines .line-main {
  display: grid;
  grid-template-columns: auto 1fr auto;
  column-gap: 8px;
  row-gap: 0;
  align-items: baseline;
}
.mini-lines .line-main > .dir { grid-area: 1 / 1 / 3 / 2; align-self: center; }
.mini-lines .line-main > .subject { grid-area: 1 / 2; }
.mini-lines .line-main > .amount { grid-area: 1 / 3 / 3 / 4; align-self: center; justify-self: end; margin-left: 0; }
.mini-lines .line-main > .line-sub { grid-area: 2 / 2 / 3 / 3; line-height: 1.35; }
/* 首期那一栏：金额与科目同一行 —— 它下面还压着摘要和变化量两行，
   再上下居中就会跟变化量叠在一起（用户 2026-11-14 指出的）。 */
.entry-lines .line-main > .amount { grid-area: 1 / 3 / 2 / 4; }
/* 金额的变化量（「变了」+ 差额）挂在金额下面一行，不跟金额挤在一行。 */
.mini-lines .line-main > .amount-change {
  grid-area: 2 / 3 / 3 / 4;
  justify-self: end;
  display: flex;
  align-items: center;
  gap: 6px;
}
.chip {
  font-style: normal;
  font-size: 11px;
  padding: 0 5px;
  border-radius: 3px;
  background: #fef3c7;
  color: #92400e;
  margin-left: 4px;
  /* 「变了」只有两个字，摘要一长就被折成「变/了」两行（用户 2026-11-14 指出的）。 */
  white-space: nowrap;
  display: inline-block;
}
.compare-total { background: #fafbfc; }
.compare-total .amount { font-weight: 600; }
.compare-total.is-changed .cell.after { box-shadow: inset 3px 0 0 #f59e0b; }
/* 已经挪进标题那一行：margin-left:auto 推到最右，上下由 op-head 的 align-items 居中。 */
.balance-note { margin: 0 0 0 auto; font-size: 12px; color: var(--cwq-ok); }
.balance-note.bad { color: var(--cwq-danger); font-weight: 600; }

/* 第二阶段的动作清单：凭证清单、科目清单、期间链 */
.mini-list {
  margin: 4px 0 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.mini-list { font-size: 13px; }
.mini-list li { display: flex; flex-direction: column; gap: 1px; }
.mini-lines { margin: 4px 0 0; display: flex; flex-direction: column; gap: 4px; font-size: 13px; }
/* 首期那一栏里也用它画一条分录：格子里已经有 3px 间距，别再叠 4px。 */
.cell > .mini-lines { margin: 0; }
/* 空清单的兜底文案：与说明文字同一档，不要跟着页面 16px 基准放大。 */
.cell .muted { font-size: 12px; }
.op-note { margin: 8px 0 0; font-size: 12px; color: var(--cwq-muted); line-height: 1.7; }

/* ---------------- 执行结果 ---------------- */
.result-row {
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
  align-items: baseline;
  padding: 7px 0;
  border-top: 1px solid #f1f5f9;
  font-size: 13px;
}
.result-no { font-weight: 600; min-width: 70px; }
.result-total { font-variant-numeric: tabular-nums; }

/* ---------------- 底部操作 ---------------- */
.review-actions {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-top: 12px;
  padding: 14px 16px;
  background: #fff;
  border: 1px solid var(--cwq-border);
  border-radius: 10px;
  position: sticky;
  bottom: 0;
  box-shadow: 0 -2px 12px rgba(15, 23, 42, 0.06);
}
.footer-alert {
  padding: 8px 12px;
  border-radius: 6px;
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #b91c1c;
  font-size: 12px;
  line-height: 1.5;
}
.footer-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  flex-wrap: wrap;
}
.action-hint { margin: 0; font-size: 12px; line-height: 1.7; color: var(--cwq-muted); flex: 1 1 320px; }
.action-buttons { display: flex; gap: 8px; flex-wrap: wrap; }
.action-buttons :deep(.el-button + .el-button) { margin-left: 0; }

.confirm-list { margin: 0 0 10px; padding-left: 18px; font-size: 13px; line-height: 1.9; color: #475569; }
.confirm-error { margin-bottom: 10px; }
.confirm-password { margin: 0 0 8px; font-size: 13px; color: var(--cwq-muted); }

@media (max-width: 720px) {
  .review-page { padding: 16px 10px 88px; }
  .review-side { width: 100%; justify-content: space-between; }
  .action-buttons { width: 100%; }
  .action-buttons :deep(.el-button) { flex: 1; }
}
</style>
