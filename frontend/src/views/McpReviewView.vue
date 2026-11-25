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
          <!-- 只有「又有新增又有修改」时才值得再说一遍：全是修改时，
               标题里的「要改 N 张凭证」已经说完了一切。 -->
          <p v-if="count.create && count.update" class="brief-count">{{ countText }}</p>

          <div class="brief-block">
            <span class="brief-label">AI 为什么这么改</span>
            <p class="brief-reason">{{ proposal.reason || '（没有写）' }}</p>
          </div>

          <p v-if="checkLine" class="brief-check" :class="checkLine.ok ? 'ok' : 'bad'">
            {{ checkLine.ok ? '✓' : '✗' }} {{ checkLine.text }}
          </p>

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

        <!-- 首期：凭证新增/修改 —— 老的分录对照表原样保留。 -->
        <template v-if="!accounting">
        <section v-for="(op, index) in ops" :key="index" class="paper-block">
          <div class="op-head">
            <h2>{{ op.title }}</h2>
            <span v-if="!op.create && op.changedCount" class="op-changed">改了 {{ op.changedCount }} 处</span>
            <span v-if="op.orderChanged" class="op-changed">分录顺序调整</span>
            <span class="op-sub">{{ opSubtitle(op) }}</span>
            <!-- 借贷平跟着标题一行、推到最右（用户 2026-11-14 让挪上来的），
                 不再单占表格下面那行。 -->
            <p class="balance-note" :class="{ bad: !op.total.balanced }">
              {{ op.total.balanced ? '✓ 借贷平' : '✗ 借贷不平，请不要确认' }}
            </p>
          </div>
          <div class="compare">
            <div class="compare-head">
              <div class="cell">{{ beforeLabel }}</div>
              <div class="cell">{{ afterLabel }}</div>
            </div>

            <div v-if="op.create" class="compare-row">
              <div class="cell before muted">这张凭证还不存在</div>
              <div class="cell after">{{ applied ? '已新增这张凭证' : terminal ? '原拟新增这张凭证' : '确认后新增这张凭证' }}</div>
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

            <div v-for="row in op.rows" :key="row.index"
                 class="compare-row" :class="[`is-${row.state}`, { quiet: row.state === 'same' }]">
              <div class="cell before">
                <template v-if="row.before">
                  <span class="mini-lines entry-lines">
                    <span class="line-main">
                      <span class="dir">{{ row.before.dir }}</span>
                      <span class="subject">{{ row.before.subject }}</span>
                      <span class="amount" :class="{ red: row.before.red }">{{ row.before.amount }} 元</span>
                      <span v-if="row.before.summary" class="line-sub">{{ row.before.summary }}</span>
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
                      <span v-if="row.after.summary || row.summaryChanged" class="line-sub">
                        {{ row.after.summary || '（摘要已清空）' }}
                        <em v-if="row.summaryChanged" class="chip">变了</em>
                      </span>
                    </span>
                  </span>
                </template>
                <span v-else class="muted">{{ applied ? '这一行已删除' : terminal ? '原拟删除这一行' : '这一行会被删掉' }}</span>
              </div>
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
                  <span class="amount strong">{{ op.total.after ? `${op.total.after} 元` : '—' }}</span>
                  <span v-if="op.total.changed" class="delta">{{ op.total.delta }} 元</span>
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
            <span class="result-total">合计 {{ row.totals.debit }} 元</span>
          </div>
        </section>

      </div>

      <footer class="review-actions">
        <p class="action-hint">{{ actionHint }}</p>
        <!-- 提案有终态了（已保存/已驳回）就只剩一句说明：再摆两个点不动的按钮
             会让人以为还能操作。 -->
        <div v-if="!terminal" class="action-buttons">
          <el-button :disabled="busy || verifying" :loading="busy && rejecting"
                     @click="askReject">
            不用改
          </el-button>
          <el-button v-if="staleDetected || stateUnknown" :loading="loading" @click="load">重新加载</el-button>
          <el-button type="primary" :disabled="!canConfirm" @click="openConfirm">
            {{ confirmButtonText }}
          </el-button>
        </div>
      </footer>
    </template>

    <el-dialog v-model="confirmVisible" :title="confirmDialogTitle" width="440px"
               :close-on-click-modal="false" @closed="password = ''">
      <ul class="confirm-list">
        <li>你要确认的改动：{{ confirmSummary }}。</li>
        <li>确认之后：{{ confirmEffect }}，你的账从这一刻才改动。</li>
      </ul>
      <!-- 要不要复核当前密码由服务端决定（提案里冻结着）。免密码的动作
           **照样要本人点确认** —— 不自动提交，也没有第二个人的闸。 -->
      <template v-if="requiresPassword">
        <p class="confirm-password">请输入你的当前密码（只核对这一次，不会保存）</p>
        <el-input v-model="password" type="password" show-password autocomplete="current-password"
                  placeholder="当前密码" @keyup.enter="doConfirm" />
      </template>
      <p v-else class="confirm-password">
        这次不用再输密码 —— 但仍要你本人点「确认保存」才会写进账里。
      </p>
      <template #footer>
        <el-button :disabled="busy" @click="confirmVisible = false">再想想</el-button>
        <el-button type="primary" :loading="busy"
                   :disabled="!canConfirm || (requiresPassword && !password)" @click="doConfirm">
          确认保存
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { blockedSummary, useProposalReview } from '@/composables/useProposalReview'
import { plainVoucher, proposalCounts, voucherTotals } from '@/utils/proposalDiff'
import {
  actionSummary, isAccountingProposal, plainActions, plainResults,
} from '@/utils/proposalActions'
import { proposalStatusText } from '@/utils/proposalStatus'

const route = useRoute()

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
  load, confirm, reject, start, stop,
} = review

/**
 * 换一张提案（页内点「其他提案」跳过去）。
 *
 * **组件不会因为路由参数变化而重建** —— 不盯着参数就会一直显示上一张，
 * 甚至拿上一张的摘要去确认。盯上了就重新加载那张。
 */
watch(
  () => [String(route.params?.id || ''), String(route.query?.book_id || '')],
  () => {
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
const rejecting = ref(false)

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
const countText = computed(() => {
  const c = count.value
  if (!c.total) return '—'
  const parts = []
  if (c.create) parts.push(`新增 ${c.create} 张`)
  if (c.update) parts.push(`修改 ${c.update} 张`)
  return parts.join(' · ')
})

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
  // 年度提案：period_code 是四位年份，实际覆盖的月份在 periods 里。
  if (/^\d{4}$/.test(code)) {
    const months = (proposal.value?.periods || []).length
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

const resultRows = computed(() => {
  const result = Array.isArray(proposal.value?.result) ? proposal.value.result : []
  return result.map((snapshot) => ({
    voucher_no: snapshot?.voucher_no,
    voucher_date: snapshot?.voucher_date,
    status: snapshot?.status,
    totals: voucherTotals(snapshot),
  }))
})

/** 一句话交代这张凭证是什么：日期 · 凭证号。 */
function opSubtitle(op) {
  const date = cnDate(op.date)
  // 跨月改日期时后端不冻结新凭证号（要等目标期间重排），此时没有号可显示。
  const no = op.create ? '保存时按正常规则自动排号'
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
  if (!canConfirm.value) return
  password.value = ''
  confirmVisible.value = true
}

async function doConfirm() {
  if (busy.value || verifying.value) return
  if (requiresPassword.value && !password.value) return ElMessage.warning('请输入当前密码')
  const path = route.fullPath
  // 免密码的动作照样要本人点这一下 —— 只是不替服务端「顺手」递一个空密码。
  const result = await confirm(requiresPassword.value ? password.value : '')
  if (path !== route.fullPath || result.reason === 'retargeted') return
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
    // 结果不明：不重发，页面继续核实；**按钮不锁死** ——
    // 锁死就是两颗灰按钮，页面看着像死了，而「不明」本来就不是「不能操作」。
    confirmVisible.value = false
    ElMessage.warning('没能确认刚才那一下有没有保存成功。页面会自己继续查，也可以重新加载后再点一次确认（服务端不会重复执行）。')
    return
  }
  if (result.reason === 'not-applied') {
    // 核实完了：提案到了终态，但**不是已保存** —— 账一个数都没动。
    confirmVisible.value = false
    ElMessage.warning('没有保存成：这张提案已经结束，你的账一个数都没动。')
    return
  }
  // rejected：服务端明确拒绝，红字已由拦截器弹出；留在对话框外方便看清页面状态
  confirmVisible.value = false
}

async function askReject() {
  if (terminal.value || busy.value || verifying.value) return
  const path = route.fullPath
  try {
    await ElMessageBox.confirm(
      '驳回后这张提案就作废了，你的账一个数都不会动。确定不用改吗？',
      '确定不用改吗',
      { type: 'warning', confirmButtonText: '确定不用改', cancelButtonText: '再看看' },
    )
  } catch {
    return
  }
  if (path !== route.fullPath) return
  rejecting.value = true
  try {
    const result = await reject()
    if (path !== route.fullPath || result.reason === 'retargeted') return
    if (result.ok) ElMessage.success('已驳回，你的账没有任何改动')
  } catch {
    // 拦截器统一发声
  } finally {
    if (path === route.fullPath) rejecting.value = false
  }
}

onMounted(() => {
  if (!bookId.value || !proposalId.value) return
  start()
  void load()
})
onUnmounted(stop)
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
.review-heading h1 { margin: 0; font-size: var(--cwq-font-xl); line-height: 1.4; letter-spacing: -0.01em; }
.review-sub { margin: 5px 0 0; color: var(--cwq-muted); font-size: var(--cwq-font-base); }
.review-side { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.review-badge {
  font-size: var(--cwq-font-sm);
  line-height: 1;
  padding: 6px 10px;
  border-radius: 999px;
  font-weight: 600;
}
.review-badge.is-wait { background: var(--cwq-warn-soft); color: var(--cwq-p-amber-700); }
.review-badge.is-applied { background: var(--cwq-p-green-100); color: var(--cwq-p-green-600); }
.review-badge.is-off { background: var(--cwq-surface-sunken); color: var(--cwq-text-secondary); }
.review-remain { font-size: var(--cwq-font-sm); color: var(--cwq-muted); white-space: nowrap; }
.review-remain.warn { color: var(--cwq-warn); font-weight: 600; }
.review-back {
  padding: 7px 11px;
  border: 1px solid var(--cwq-border);
  border-radius: 6px;
  color: var(--cwq-text-secondary);
  background: var(--cwq-surface);
  font-size: var(--cwq-font-base);
  text-decoration: none;
}
.review-back:hover { border-color: var(--cwq-p-blue-200); }

/* ---------------- 「会发生什么」 ---------------- */
.review-hero {
  border-radius: 10px;
  padding: 16px 18px 14px;
  margin-bottom: 14px;
  border: 1px solid transparent;
  border-left: 3px solid var(--cwq-primary);
}
.review-hero.is-wait { background: var(--cwq-surface-brand); border-color: var(--cwq-surface-brand); border-left-color: var(--cwq-primary); }
.hero-title { margin: 0; font-size: var(--cwq-font-lg); font-weight: 700; }
.review-hero.is-wait .hero-title { color: var(--cwq-primary-hover); }
.hero-desc { margin: 6px 0 0; font-size: var(--cwq-font-base); line-height: 1.7; color: var(--cwq-text-secondary); }

.review-notices { display: flex; flex-direction: column; gap: 8px; margin-bottom: 12px; }
.review-loading, .review-error { margin-bottom: 12px; }
.review-error p { margin: 0 0 10px; }

/* ---------------- 一张连续的纸面 ---------------- */
.review-paper {
  background: var(--cwq-surface);
  border: 1px solid var(--cwq-border);
  border-radius: 10px;
  overflow: hidden;
}
.paper-block { padding: 18px 20px; }
/* 从第二块起，标题上下各留一样的白：上面那道分隔线到标题 11px，
   标题到对照表也是 11px（用户 2026-11-14 指出的）。 */
.paper-block + .paper-block { border-top: 1px solid var(--cwq-border-subtle); padding-top: 10px; }

/* ---------------- 摘要 ---------------- */
.brief-title { margin: 0; font-size: var(--cwq-font-lg); }
.brief-count { margin: 4px 0 0; font-size: var(--cwq-font-base); color: var(--cwq-muted); }
.brief-block { margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--cwq-border-subtle); }
.brief-label { font-size: var(--cwq-font-base); color: var(--cwq-muted); }
.brief-reason {
  margin: 4px 0 0;
  padding-left: 10px;
  border-left: 2px solid var(--cwq-border);
  font-size: var(--cwq-font-md);
  line-height: 1.8;
}
.brief-check { margin: 12px 0 0; font-size: var(--cwq-font-base); }
.brief-check.ok { color: var(--cwq-ok); }
.brief-check.bad { color: var(--cwq-danger); }

/* ---------------- 对照表 ---------------- */
.op-head {
  display: flex;
  /* 标题、徽章、日期按基线排的时候，带底色的小徽章会歪下去一两个像素
     —— 改成上下居中，三样才对得齐（用户 2026-11-14 指出的）。 */
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 11px;
}
.op-head h2 { margin: 0; font-size: var(--cwq-font-md); }
.op-changed {
  font-size: var(--cwq-font-xs);
  font-weight: 600;
  color: var(--cwq-p-amber-700);
  background: var(--cwq-warn-soft);
  border-radius: 4px;
  padding: 2px 7px;
}
.op-sub { font-size: var(--cwq-font-sm); color: var(--cwq-muted); }
.op-remark { margin: 0 0 10px; font-size: var(--cwq-font-base); color: var(--cwq-muted); }

.compare { border: 1px solid var(--cwq-border); border-radius: 8px; overflow: hidden; }
.compare-head,
.compare-row { display: grid; grid-template-columns: 1fr 1fr; }
.compare-head .cell {
  background: var(--cwq-surface-sunken);
  font-weight: 600;
  font-size: var(--cwq-font-sm);
  color: var(--cwq-text-secondary);
  letter-spacing: 0.02em;
}
.compare-row { border-top: 1px solid var(--cwq-border-subtle); }
.compare-row.quiet .subject { color: var(--cwq-text-secondary); }
.compare-row.is-changed .cell.after { box-shadow: inset 3px 0 0 var(--cwq-data-profit); }
.compare-row.is-added .cell.after { box-shadow: inset 3px 0 0 var(--cwq-ok); background: var(--cwq-ok-soft); }
.compare-row.is-removed .cell.before { box-shadow: inset 3px 0 0 var(--cwq-danger); background: var(--cwq-danger-soft); }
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
.cell.after { border-left: 1px solid var(--cwq-border-subtle); }
.line-label { font-size: var(--cwq-font-sm); color: var(--cwq-muted); }
/* 凭证号·日期一行，合计靠这行的右边（用户 2026-11-14 定的）。 */
.line-head { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; }
.line-total { font-size: var(--cwq-font-base); }
/* 合计一行：标签与金额同一行、上下居中，标签不再是灰色小字（用户 2026-11-14 定的）。 */
.total-line { align-items: center; }
.total-label { font-size: var(--cwq-font-md); }
.line-text { font-size: var(--cwq-font-base); line-height: 1.7; white-space: pre-wrap; word-break: break-word; }
.line-main { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; }
.subject { font-size: var(--cwq-font-md); }
.dir {
  font-size: var(--cwq-font-xs);
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--cwq-surface-sunken);
  color: var(--cwq-text-secondary);
}
.amount {
  margin-left: auto;
  font-variant-numeric: tabular-nums;
  font-size: var(--cwq-font-md);
  white-space: nowrap;
}
.amount.strong { font-weight: 700; font-size: var(--cwq-font-md); }
.amount.red { color: var(--cwq-danger); }
.delta {
  font-size: var(--cwq-font-sm);
  font-weight: 600;
  color: var(--cwq-p-amber-600);
  background: var(--cwq-warn-soft);
  border-radius: 4px;
  padding: 1px 6px;
  white-space: nowrap;
}
.line-sub { font-size: var(--cwq-font-sm); color: var(--cwq-text-secondary); line-height: 1.6; white-space: pre-wrap; word-break: break-word; }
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
  font-size: var(--cwq-font-xs);
  padding: 0 5px;
  border-radius: 3px;
  background: var(--cwq-warn-soft);
  color: var(--cwq-p-amber-700);
  margin-left: 4px;
  /* 「变了」只有两个字，摘要一长就被折成「变/了」两行（用户 2026-11-14 指出的）。 */
  white-space: nowrap;
  display: inline-block;
}
.compare-total { background: var(--cwq-surface-sunken); }
.compare-total .amount { font-weight: 600; }
.compare-total.is-changed .cell.after { box-shadow: inset 3px 0 0 var(--cwq-data-profit); }
/* 已经挪进标题那一行：margin-left:auto 推到最右，上下由 op-head 的 align-items 居中。 */
.balance-note { margin: 0 0 0 auto; font-size: var(--cwq-font-sm); color: var(--cwq-ok); }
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
.mini-list { font-size: var(--cwq-font-base); }
.mini-list li { display: flex; flex-direction: column; gap: 1px; }
.mini-lines { margin: 4px 0 0; display: flex; flex-direction: column; gap: 4px; font-size: var(--cwq-font-base); }
/* 首期那一栏里也用它画一条分录：格子里已经有 3px 间距，别再叠 4px。 */
.cell > .mini-lines { margin: 0; }
/* 空清单的兜底文案：与说明文字同一档，不要跟着页面 16px 基准放大。 */
.cell .muted { font-size: var(--cwq-font-sm); }
.op-note { margin: 8px 0 0; font-size: var(--cwq-font-sm); color: var(--cwq-muted); line-height: 1.7; }

/* ---------------- 执行结果 ---------------- */
.result-row {
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
  align-items: baseline;
  padding: 7px 0;
  border-top: 1px solid var(--cwq-border-subtle);
  font-size: var(--cwq-font-base);
}
.result-no { font-weight: 600; min-width: 70px; }
.result-total { font-variant-numeric: tabular-nums; }

/* ---------------- 底部操作 ---------------- */
.review-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  flex-wrap: wrap;
  margin-top: 12px;
  padding: 14px 16px;
  background: var(--cwq-surface);
  border: 1px solid var(--cwq-border);
  border-radius: 10px;
  position: sticky;
  bottom: 0;
  box-shadow: 0 -2px 12px rgba(15, 23, 42, 0.06);
}
.action-hint { margin: 0; font-size: var(--cwq-font-sm); line-height: 1.7; color: var(--cwq-muted); flex: 1 1 320px; }
.action-buttons { display: flex; gap: 8px; flex-wrap: wrap; }
.action-buttons :deep(.el-button + .el-button) { margin-left: 0; }

.confirm-list { margin: 0 0 10px; padding-left: 18px; font-size: var(--cwq-font-base); line-height: 1.9; color: var(--cwq-text-secondary); }
.confirm-password { margin: 0 0 8px; font-size: var(--cwq-font-base); color: var(--cwq-muted); }

@media (max-width: 720px) {
  .review-page { padding: 16px 10px 88px; }
  .review-side { width: 100%; justify-content: space-between; }
  .action-buttons { width: 100%; }
  .action-buttons :deep(.el-button) { flex: 1; }
}
</style>
