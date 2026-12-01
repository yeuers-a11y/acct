<template>
  <div class="wb-wrap">
    <!-- 1. 范围与口径控制条 -->
    <section class="wb-scope-card" aria-label="查找范围">
      <div class="wb-scope-main">
        <div class="wb-scope-left">
          <label class="wb-scope-field">
            <span>银行月份</span>
            <el-select
              v-model="bankMonth"
              filterable
              size="default"
              style="width: 176px"
              @change="onScopeChanged"
            >
              <el-option
                :label="`全部月份（${summary.transactions || 0} 笔）`"
                value=""
              />
              <el-option
                v-for="m in workspace.months || []"
                :key="m.month"
                :label="`${m.month}（${m.count} 笔）`"
                :value="m.month"
              />
            </el-select>
          </label>

          <label class="wb-scope-field">
            <span>账面范围</span>
            <el-select
              v-model="policy"
              size="default"
              style="width: 144px"
              @change="onPolicyChanged"
            >
              <el-option label="银行上月" value="previous" />
              <el-option label="银行上月及当月" value="both" />
              <el-option label="银行当月" value="same" />
              <el-option label="自选期间" value="custom" />
            </el-select>
          </label>

          <span class="wb-scope-badge num">{{ ledgerRangeLabel }}</span>
        </div>

        <div class="wb-scope-right">
          <label class="wb-scope-field">
            <span>列表展示</span>
            <el-select v-model="listLimit" size="small" style="width: 98px">
              <el-option label="全部" :value="0" />
              <el-option label="每页 50" :value="50" />
              <el-option label="每页 100" :value="100" />
            </el-select>
          </label>

          <el-button link type="primary" @click="showPeriods = !showPeriods">
            {{ showPeriods ? '收起期间' : '调整期间' }}
          </el-button>
        </div>
      </div>

      <!-- 自定义期间展开栏 -->
      <div v-if="showPeriods" class="wb-periods-drawer">
        <button
          type="button"
          class="wb-period-shift"
          :disabled="periodAtStart"
          aria-label="较早期间"
          @click="shiftPeriodChips(-1)"
        >
          ‹
        </button>
        <div ref="periodChipsRef" class="wb-period-chips" @scroll="syncPeriodButtons">
          <button
            v-for="m in ledgerChoices"
            :key="m"
            type="button"
            class="wb-period-chip num"
            :class="{ 'is-on': ledgerMonths.includes(m) }"
            @click="toggleLedgerPeriod(m)"
          >
            {{ m }}
          </button>
        </div>
        <button
          type="button"
          class="wb-period-shift"
          :disabled="periodAtEnd"
          aria-label="较晚期间"
          @click="shiftPeriodChips(1)"
        >
          ›
        </button>
      </div>
    </section>

    <!-- 2. 对称双资金线汇总卡 -->
    <section class="wb-summary-grid">
      <div class="wb-fund-card">
        <div class="wb-fund-head">
          <div class="wb-fund-title">
            <span class="wb-dot is-bank"></span>
            <strong>银行资金线</strong>
            <el-tag
              v-if="!(workspace.transactions || []).length"
              size="small"
              type="info"
              effect="light"
            >
              暂无银行流水
            </el-tag>
            <el-tag
              v-else-if="bankGaps.length"
              size="small"
              type="danger"
              effect="light"
            >
              衔接断点 {{ bankGaps.length }} 处
            </el-tag>
            <el-tag v-else size="small" type="success" effect="light">
              连续正常
            </el-tag>
          </div>
          <span class="wb-fund-period num">{{ bankMonth || '全部已导入范围' }}</span>
        </div>

        <div class="wb-fund-metrics">
          <div class="wb-metric">
            <span>首笔前余额</span>
            <strong class="num">{{ cash(bankValues.opening) }}</strong>
          </div>
          <div class="wb-metric">
            <span>收入</span>
            <strong class="num is-in">{{ cash(bankValues.debit) }}</strong>
          </div>
          <div class="wb-metric">
            <span>支出</span>
            <strong class="num">{{ cash(bankValues.credit) }}</strong>
          </div>
          <div class="wb-metric">
            <span>末笔后余额</span>
            <strong class="num">{{ cash(bankValues.closing) }}</strong>
          </div>
        </div>

        <div v-if="bankChainDiff !== 0" class="wb-chain-alert" role="alert">
          <div class="wb-chain-alert-head">
            <strong>资金线对不上：差额 {{ cash(bankChainDiff) }}</strong>
            <el-button
              v-if="bankGaps.length"
              link
              type="danger"
              size="small"
              @click="showGapDetail = !showGapDetail"
            >
              {{ showGapDetail ? '收起断点' : `查看 ${bankGaps.length} 处断点` }}
            </el-button>
          </div>
          <div class="wb-chain-alert-sub">
            首笔前余额 + 收入 − 支出 与末笔后余额相差 {{ cash(bankChainDiff) }}，请到「对账单原件」核实。
          </div>
          <div v-if="showGapDetail && bankGaps.length" class="wb-gap-list">
            <div v-for="g in bankGaps" :key="g.tx.id" class="wb-gap-item num">
              <span>{{ g.tx.tx_date }} {{ g.tx.tx_time }}</span>
              <strong class="is-red">差 {{ cash(toCents(g.issue.difference)) }}</strong>
              <span class="muted">
                上笔 {{ cash(toCents(g.issue.previous_balance)) }} → 本笔前 {{ cash(toCents(g.issue.next_before_balance)) }}
              </span>
            </div>
          </div>
        </div>
      </div>

      <div class="wb-fund-card">
        <div class="wb-fund-head">
          <div class="wb-fund-title">
            <span class="wb-dot is-ledger"></span>
            <strong>账面资金线</strong>
          </div>
          <span class="wb-fund-period num">
            {{ lineMonth || '—' }} · {{ ledgerBook === 'ALL' ? '登记科目合计' : bookName(ledgerBook) }}
          </span>
        </div>

        <div class="wb-fund-metrics">
          <div class="wb-metric">
            <span>期初余额</span>
            <strong class="num">{{ cash(ledgerValues?.opening ?? null) }}</strong>
          </div>
          <div class="wb-metric">
            <span>借方增加</span>
            <strong class="num is-in">{{ cash(ledgerValues?.debit ?? null) }}</strong>
          </div>
          <div class="wb-metric">
            <span>贷方减少</span>
            <strong class="num">{{ cash(ledgerValues?.credit ?? null) }}</strong>
          </div>
          <div class="wb-metric">
            <span>期末余额</span>
            <strong class="num">{{ cash(ledgerValues?.closing ?? null) }}</strong>
          </div>
        </div>
      </div>
    </section>

    <!-- 3. 双栏固定表头独立滚动配对区 -->
    <section class="wb-dual-grid">
      <!-- 左栏：待核对银行流水 -->
      <div class="wb-pane">
        <div class="wb-pane-head">
          <div class="wb-pane-title">
            <h3>待核对银行流水</h3>
            <span class="wb-count-pill num">{{ bankRowsAll.length }}</span>
            <button
              v-if="confirmedBankInScope > 0"
              type="button"
              class="wb-link-hint"
              @click="emit('go-links', bankMonth)"
            >
              已核对 {{ confirmedBankInScope }} 笔 · 查看对照 →
            </button>
          </div>
          <div class="wb-pane-actions">
            <el-button
              size="small"
              plain
              :disabled="!bankRowsAll.length || busy"
              @click="emit('export-view', { kind: 'bank', ids: bankRowsAll.map(t => t.id), label: '银行待核对流水' })"
            >
              <el-icon><Download /></el-icon>
              导出
            </el-button>
          </div>
        </div>

        <div class="wb-pane-tools">
          <el-input
            v-model="bankQuery"
            clearable
            size="small"
            placeholder="用途、对方、摘要或金额"
            class="wb-search"
          >
            <template #prefix>
              <el-icon><Search /></el-icon>
            </template>
          </el-input>

          <el-select v-model="direction" size="small" style="width: 96px">
            <el-option label="全部收付" value="ALL" />
            <el-option label="收入" value="IN" />
            <el-option label="支出" value="OUT" />
          </el-select>

          <el-button
            size="small"
            plain
            :title="bankOrder === 'asc' ? '当前时间正序，点击切换倒序' : '当前时间倒序，点击切换正序'"
            @click="bankOrder = bankOrder === 'asc' ? 'desc' : 'asc'"
          >
            <el-icon><Sort /></el-icon>
            {{ bankOrder === 'asc' ? '正序' : '倒序' }}
          </el-button>
        </div>

        <div class="wb-lanes">
          <button
            v-for="item in laneOptions"
            :key="item.key"
            type="button"
            class="wb-lane-pill"
            :class="{
              'is-on': lane === item.key,
              'is-danger': item.danger && item.count > 0,
              'is-ok': item.ok && item.count > 0,
            }"
            @click="lane = item.key"
          >
            <span>{{ item.label }}</span>
            <span class="num">{{ item.count }}</span>
          </button>
        </div>

        <div class="wb-table-scroll">
          <table class="wb-table" aria-label="待核对银行流水">
            <thead>
              <tr>
                <th class="col-pick"></th>
                <th class="col-date">银行日期</th>
                <th>对方 / 用途与归属</th>
                <th class="col-amt num right">金额 / 余额</th>
              </tr>
            </thead>
            <tbody>
              <tr v-if="!visibleBankRows.length">
                <td colspan="4" class="wb-empty-cell">
                  <template v-if="!(workspace.transactions || []).length">
                    暂未导入银行流水；可在右侧勾选凭证做账面互抵或账面容缺核对，待导入流水后再补平。
                  </template>
                  <template v-else>
                    {{ confirmedBankInScope > 0 ? '本范围流水已全部核对，可在「关联对照」查看对应凭证。' : '当前筛选条件没有待核对流水。' }}
                  </template>
                </td>
              </tr>
              <tr
                v-for="tx in visibleBankRows"
                :key="tx.id"
                :class="{
                  'is-selected': selectedBankIds.has(tx.id),
                  'is-exact-match': !selectedBankIds.has(tx.id) && isExactBankMatch(tx),
                  'is-conflict': isOwnerConflict(tx),
                }"
                @click="toggleBank(tx.id)"
              >
                <td class="col-pick" @click.stop>
                  <input
                    type="checkbox"
                    :checked="selectedBankIds.has(tx.id)"
                    :aria-label="`选择银行流水 ${tx.tx_date} ${tx.amount}`"
                    @change="toggleBank(tx.id)"
                  />
                </td>
                <td class="col-date num">
                  <div class="wb-primary-txt">{{ tx.tx_date }}</div>
                  <div class="wb-sub-txt">{{ tx.tx_time }}</div>
                </td>
                <td class="col-main">
                  <div class="wb-row-title-line">
                    <span class="wb-primary-txt">{{ bankTitle(tx) }}</span>
                    <span
                      v-if="isOwnerConflict(tx)"
                      class="wb-mini-tag is-red"
                    >
                      归属冲突
                    </span>
                    <span
                      v-else-if="isExactBankMatch(tx)"
                      class="wb-mini-tag is-green-tag"
                    >
                      {{ currentVerdict.topup || currentVerdict.mergeGroups?.length ? '恰好补平缺口' : '与所选账面等额' }}
                    </span>
                    <span
                      v-else-if="candidateCount(tx) > 0"
                      class="wb-mini-tag is-amber"
                    >
                      {{ candidateCount(tx) === 1 ? '同额候选' : `${candidateCount(tx)} 笔候选` }}
                    </span>
                  </div>
                  <div class="wb-sub-txt">
                    <span v-if="tx.summary">{{ tx.summary }}</span>
                    <span v-if="tx.summary && ownerText(tx) !== '归属待定'"> · </span>
                    <span
                      v-if="ownerText(tx) !== '归属待定'"
                      :class="{ 'is-red': isOwnerConflict(tx) }"
                    >{{ ownerText(tx) }}</span>
                    <button
                      type="button"
                      class="wb-inline-btn"
                      @click.stop="emit('inspect-tx', tx.id)"
                    >
                      溯源
                    </button>
                  </div>
                </td>
                <td class="col-amt num right">
                  <div class="wb-amt-main" :class="tx.direction === 'IN' ? 'is-in' : 'is-out'">
                    {{ tx.direction === 'IN' ? '+' : '−' }}{{ money(tx.amount) }}
                  </div>
                  <div class="wb-sub-txt">余额 {{ money(tx.balance) }}</div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <div v-if="listLimit > 0 && bankRowsAll.length > listLimit" class="wb-pane-pager">
          <span class="num">{{ bankPage * listLimit + 1 }}–{{ Math.min(bankRowsAll.length, (bankPage + 1) * listLimit) }} / {{ bankRowsAll.length }}</span>
          <el-pagination
            :current-page="bankPage + 1"
            :page-size="listLimit"
            :total="bankRowsAll.length"
            layout="prev, pager, next"
            small
            @current-change="p => { bankPage = p - 1 }"
          />
        </div>
      </div>

      <!-- 右栏：待核对账面分录 -->
      <div class="wb-pane">
        <div class="wb-pane-head">
          <div class="wb-pane-title">
            <h3>账面待核对</h3>
            <span class="wb-count-pill num">{{ ledgerRowsAll.length }}</span>
          </div>
          <div class="wb-pane-actions">
            <el-select v-model="ledgerBook" size="small" style="width: 148px" @change="onLedgerBookChanged">
              <el-option label="全部成员账套" value="ALL" />
              <el-option
                v-for="b in workspace.books || []"
                :key="b.id"
                :label="b.name"
                :value="String(b.id)"
              />
            </el-select>
            <el-button
              size="small"
              plain
              :disabled="!ledgerRowsAll.length || busy"
              @click="emit('export-view', { kind: 'entry', ids: ledgerRowsAll.map(e => e.id), label: '账面待核对分录' })"
            >
              <el-icon><Download /></el-icon>
              导出
            </el-button>
          </div>
        </div>

        <div class="wb-pane-tools">
          <el-input
            v-model="ledgerQuery"
            clearable
            size="small"
            placeholder="账面摘要、凭证号或金额"
            class="wb-search"
          >
            <template #prefix>
              <el-icon><Search /></el-icon>
            </template>
          </el-input>

          <button
            v-if="partialEntryCount > 0 || onlyPartial"
            type="button"
            class="wb-lane-pill is-amber"
            :class="{ 'is-on': onlyPartial }"
            @click="onlyPartial = !onlyPartial"
          >
            <span>容缺待补</span>
            <span class="num">{{ partialEntryCount }}</span>
          </button>
        </div>

        <div class="wb-lanes wb-lanes-tip">
          <span class="wb-tip-text">
            {{ pickedBank.length ? `已按所选银行合计 ${cash(bankTargetSigned)} 智能排顶等额分录（含容缺缺口）` : '点击凭证号可在抽屉查看完整借贷分录；勾选容缺分录自动连选同组' }}
          </span>
        </div>

        <div class="wb-table-scroll">
          <table class="wb-table" aria-label="账面待核对分录">
            <thead>
              <tr>
                <th class="col-pick"></th>
                <th class="col-book">账套 / 日期</th>
                <th>凭证 / 摘要</th>
                <th class="col-amt num right">金额 / 本账余额</th>
              </tr>
            </thead>
            <tbody>
              <tr v-if="!visibleLedgerRows.length">
                <td colspan="4" class="wb-empty-cell">
                  当前账面范围内没有待核对分录，可调整上方期间或成员账套筛选。
                </td>
              </tr>
              <tr
                v-for="e in visibleLedgerRows"
                :key="e.id"
                :class="{
                  'is-selected': selectedEntryIds.has(e.id),
                  'is-exact-match': !selectedEntryIds.has(e.id) && isExactSignedMatch(e),
                }"
                @click="toggleEntry(e.id)"
              >
                <td class="col-pick" @click.stop>
                  <input
                    type="checkbox"
                    :checked="selectedEntryIds.has(e.id)"
                    :aria-label="`选择账面分录 ${e.book_name} ${e.voucher_no} ${e.amount}`"
                    @change="toggleEntry(e.id)"
                  />
                </td>
                <td class="col-book">
                  <span class="wb-book-tag" :style="pillStyle(e.book_id)">
                    {{ e.book_name }}
                  </span>
                  <div class="wb-sub-txt num">{{ e.voucher_date }}</div>
                </td>
                <td class="col-main">
                  <div class="wb-row-title-line">
                    <el-button
                      v-if="e.voucher_id"
                      link
                      type="primary"
                      class="wb-vno-btn num"
                      @click.stop="emit('preview-voucher', e)"
                    >
                      {{ e.voucher_no || `凭证 #${e.voucher_id}` }}
                    </el-button>
                    <span v-else class="num wb-primary-txt">{{ e.voucher_no || '—' }}</span>

                    <span class="wb-primary-txt">{{ e.summary || '无摘要' }}</span>

                    <span v-if="e.voucher_status !== 'POSTED'" class="wb-mini-tag is-amber">未记账</span>
                    <span
                      v-if="partialGroupOf(e)"
                      class="wb-mini-tag"
                      :class="partialGroupOf(e).stale ? 'is-red' : 'is-amber'"
                    >
                      {{ partialTagText(partialGroupOf(e)) }}
                    </span>
                  </div>
                  <div class="wb-sub-txt">
                    <span class="num">{{ e.subject_code }}</span>
                    <span v-if="isExactSignedMatch(e)" class="is-green">
                      {{ partialGroupOf(e) ? ' · 恰好补平此容缺组' : ' · 与所选合计等额' }}
                    </span>
                    <span v-else-if="isOppositeSignedMatch(e)" class="is-red"> · 等额但方向相反</span>
                    <span v-if="(candidateSourceCount.get(e.id) || 0) > 1" class="is-red">
                      · {{ candidateSourceCount.get(e.id) }} 笔流水同额
                    </span>
                  </div>
                </td>
                <td class="col-amt num right">
                  <div class="wb-amt-main" :class="e.direction === 'DEBIT' ? 'is-in' : 'is-out'">
                    {{ e.direction === 'DEBIT' ? '借 +' : '贷 −' }}{{ money(e.amount) }}
                  </div>
                  <div class="wb-sub-txt">本账 {{ cash(e.book_balance_cents ?? null) }}</div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <div v-if="listLimit > 0 && ledgerRowsAll.length > listLimit" class="wb-pane-pager">
          <span class="num">{{ entryPage * listLimit + 1 }}–{{ Math.min(ledgerRowsAll.length, (entryPage + 1) * listLimit) }} / {{ ledgerRowsAll.length }}</span>
          <el-pagination
            :current-page="entryPage + 1"
            :page-size="listLimit"
            :total="ledgerRowsAll.length"
            layout="prev, pager, next"
            small
            @current-change="p => { entryPage = p - 1 }"
          />
        </div>
      </div>
    </section>

    <!-- 4. 底部吸底核对条 -->
    <footer
      class="wb-action-bar"
      :class="{ 'is-ready': currentVerdict.ok }"
      aria-label="核对确认栏"
    >
      <div class="wb-action-left">
        <div class="wb-sums">
          <div class="wb-sum-item">
            <span class="wb-sum-label">
              <template v-if="currentVerdict.mergeGroups?.length && currentVerdict.existingBankCount">
                银行合计（原 {{ currentVerdict.existingBankCount }} + 新选 {{ currentVerdict.bank.length }} 笔）
              </template>
              <template v-else>
                银行已选 {{ currentVerdict.bank.length }} 笔
              </template>
            </span>
            <strong class="wb-sum-val num">{{ cash(currentVerdict.bankTotal) }}</strong>
          </div>
          <span class="wb-sum-op">↔</span>
          <div class="wb-sum-item">
            <span class="wb-sum-label">
              <template v-if="currentVerdict.mergeGroups?.length > 1">
                合并 {{ currentVerdict.mergeGroups.length }} 个容缺组（共 {{ currentVerdict.totalEntryCount }} 笔分录）
              </template>
              <template v-else-if="currentVerdict.mergeGroups?.length === 1">
                容缺组 + 新凭证（共 {{ currentVerdict.totalEntryCount }} 笔分录）
              </template>
              <template v-else-if="currentVerdict.topup">
                容缺待补（{{ currentVerdict.entries.length }} 笔分录）
              </template>
              <template v-else>
                账面已选 {{ currentVerdict.entries.length }} 笔
              </template>
            </span>
            <strong class="wb-sum-val num">{{ cash(currentVerdict.entryTotal) }}</strong>
          </div>
          <span class="wb-sum-op">=</span>
          <div class="wb-sum-item">
            <span class="wb-sum-label">
              {{ currentVerdict.mergeGroups?.length ? '合并后差额' : currentVerdict.topup ? '补后差额' : '差额' }}
            </span>
            <strong
              class="wb-sum-val num"
              :class="diffColorClass"
            >
              {{ cash(currentVerdict.diff) }}
            </strong>
          </div>

          <div v-if="currentVerdict.books && currentVerdict.books.length > 1" class="wb-share-pills">
            <span
              v-for="b in currentVerdict.books"
              :key="b.book_id"
              class="wb-book-tag num"
              :style="pillStyle(b.book_id)"
            >
              {{ b.name }} {{ cash(b.amount) }}
            </span>
          </div>
        </div>

        <div class="wb-action-msg" role="status" aria-live="polite">
          {{ verdictDisplayText }}
        </div>
      </div>

      <div class="wb-action-right">
        <el-input
          v-if="needDiffNote"
          v-model="diffNote"
          size="small"
          :placeholder="diffNotePlaceholder"
          class="wb-diff-input"
        />

        <el-popover
          v-if="currentVerdict.bank.length || currentVerdict.entries.length"
          placement="top-end"
          :width="460"
          trigger="click"
        >
          <template #reference>
            <el-button size="small" plain>
              已选明细 ({{ currentVerdict.bank.length + currentVerdict.entries.length }})
            </el-button>
          </template>
          <div class="wb-picked-pop">
            <div class="wb-picked-title">已选项目（跨月 / 跨页均保留）</div>
            <div v-if="topupSummary" class="wb-picked-topup num">
              容缺组原已配银行 {{ cash(topupSummary.oldBankSigned) }} / 组内分录 {{ cash(topupSummary.entrySigned) }} / 待补缺口 {{ cash(topupSummary.gapSigned) }}
            </div>
            <div class="wb-picked-list">
              <div v-for="t in currentVerdict.bank" :key="t.id" class="wb-picked-row">
                <span class="wb-mini-tag is-blue">银行</span>
                <span class="num">{{ t.tx_date }}</span>
                <span class="wb-picked-desc">{{ bankTitle(t) }}</span>
                <strong class="num">{{ t.direction === 'IN' ? '+' : '−' }}{{ money(t.amount) }}</strong>
                <button
                  type="button"
                  class="wb-picked-rm"
                  :aria-label="`取消选择银行流水 ${t.tx_date} ${t.amount}`"
                  @click="toggleBank(t.id)"
                >
                  ×
                </button>
              </div>
              <div v-for="e in currentVerdict.entries" :key="e.id" class="wb-picked-row">
                <span class="wb-mini-tag is-amber">账面</span>
                <span class="num">{{ e.period }} {{ e.voucher_no }}</span>
                <span class="wb-picked-desc">{{ e.book_name }} · {{ e.summary }}</span>
                <strong class="num">{{ e.direction === 'DEBIT' ? '借 +' : '贷 −' }}{{ money(e.amount) }}</strong>
                <button
                  type="button"
                  class="wb-picked-rm"
                  :aria-label="`取消选择账面分录 ${e.voucher_no}`"
                  @click="toggleEntry(e.id)"
                >
                  ×
                </button>
              </div>
            </div>
          </div>
        </el-popover>

        <el-button
          v-if="currentVerdict.bank.length || currentVerdict.entries.length"
          link
          @click="clearSelection"
        >
          清空
        </el-button>

        <el-button
          type="primary"
          :loading="busy"
          :disabled="!currentVerdict.ok || busy || readonly"
          @click="submitConfirm"
        >
          <el-icon><Check /></el-icon>
          {{ confirmButtonText }}
        </el-button>
        </div>
    </footer>
  </div>
</template>

<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { Check, Download, Search, Sort } from '@element-plus/icons-vue'
import {
  bookTone,
  buildBankSnapshot,
  buildEntrySnapshot,
  cash,
  chainGaps,
  computeChainDiff,
  entryTargetSigned,
  evaluateVerdict,
  exactCandidates,
  exactCandidateTargetCount,
  filterPendingBankRows,
  filterPendingLedgerEntries,
  inheritedScope,
  isPartialGroup,
  money,
  ownerConflict,
  ownerOfTx,
  ownershipLabel,
  partialGroupGapSigned,
  previousMonth,
  signedEntry,
  signedTx,
  toCents,
  toggleEntrySelection,
} from '../model'

const props = defineProps({
  workspace: { type: Object, required: true },
  busy: { type: Boolean, default: false },
  readonly: { type: Boolean, default: false },
  presetFilter: { type: Object, default: null }, // { kind: 'book' | 'conflicts' | 'topup', ... }
})

const emit = defineEmits([
  'confirm-reconciliation',
  'preview-voucher',
  'inspect-tx',
  'export-view',
  'go-links',
  'consume-preset',
])

const months = computed(() => (props.workspace.months || []).map(m => m.month))
const ledgerChoices = computed(() => (props.workspace.ledger?.months || []).map(m => m.month))
const summary = computed(() => props.workspace.summary || {})

const txMap = computed(() => new Map((props.workspace.transactions || []).map(t => [t.id, t])))
const entryMap = computed(() => new Map((props.workspace.entries || []).map(e => [e.id, e])))
const bookMap = computed(() => new Map((props.workspace.books || []).map(b => [b.id, b])))

const bankMonth = ref('')
const policy = ref('previous')
const ledgerMonths = ref([])
const lineMonth = ref('')
const ledgerBook = ref('ALL')
const direction = ref('ALL')
const bankOrder = ref('asc')
const lane = ref('pending')
const bankQuery = ref('')
const ledgerQuery = ref('')
const onlyPartial = ref(false)
const listLimit = ref(0) // 0 = 全部展示，固定表头独立滚动
const bankPage = ref(0)
const entryPage = ref(0)
const showPeriods = ref(false)
const showGapDetail = ref(false)
const diffNote = ref('')

const selectedBankIds = ref(new Set())
const selectedEntryIds = ref(new Set())

// 期间横条滚动状态
const periodChipsRef = ref(null)
const periodAtStart = ref(true)
const periodAtEnd = ref(true)

const txGroupMap = computed(() => {
  const map = new Map()
  for (const g of props.workspace.groups || []) {
    for (const id of g.bank || []) map.set(id, g)
  }
  return map
})

const entryGroupMap = computed(() => {
  const map = new Map()
  for (const g of props.workspace.groups || []) {
    for (const id of g.entries || []) map.set(id, g)
  }
  return map
})

const txGroupOf = id => txGroupMap.value.get(id) || null
const entryGroupOf = id => entryGroupMap.value.get(id) || null
const inLedgerScope = e => Boolean(e && ledgerMonths.value.includes(e.period))

function applyScope() {
  if (policy.value !== 'custom') {
    const next = inheritedScope(bankMonth.value, months.value, policy.value)
    ledgerMonths.value = next.length ? next : ledgerChoices.value.slice(-1)
  }
  lineMonth.value = ledgerMonths.value.at(-1) || ledgerChoices.value.at(-1) || ''
  entryPage.value = 0
}

function onScopeChanged() {
  bankPage.value = 0
  applyScope()
}

function onPolicyChanged() {
  applyScope()
}

function onLedgerBookChanged() {
  entryPage.value = 0
}

function toggleLedgerPeriod(m) {
  const next = [...ledgerMonths.value]
  const idx = next.indexOf(m)
  if (idx >= 0) {
    if (next.length === 1) return
    next.splice(idx, 1)
  } else {
    next.push(m)
    next.sort()
  }
  policy.value = 'custom'
  ledgerMonths.value = next
  applyScope()
}

function syncPeriodButtons() {
  const box = periodChipsRef.value
  if (!box) return
  periodAtStart.value = box.scrollTop <= 1
  periodAtEnd.value = box.scrollTop >= box.scrollHeight - box.clientHeight - 1
}

function shiftPeriodChips(dir) {
  const box = periodChipsRef.value
  if (!box) return
  box.scrollBy({ top: dir * 29, behavior: 'smooth' })
  setTimeout(syncPeriodButtons, 200)
}

watch(showPeriods, async open => {
  if (!open) return
  await nextTick()
  const box = periodChipsRef.value
  if (box) {
    box.scrollTop = box.scrollHeight
    syncPeriodButtons()
  }
})

const ledgerRangeLabel = computed(() => {
  if (!ledgerMonths.value.length) return '未选期间'
  if (ledgerMonths.value.length > 3) {
    return `${ledgerMonths.value[0]} 至 ${ledgerMonths.value.at(-1)}`
  }
  return ledgerMonths.value.join('、')
})

// 资金线摘要数据
const bankValues = computed(() => {
  const bank = (props.workspace.months || []).find(m => m.month === bankMonth.value)
  const whole = summary.value
  return {
    opening: toCents(bank ? bank.opening : whole.opening_inferred),
    debit: toCents(bank ? bank.income : whole.income),
    credit: toCents(bank ? bank.expense : whole.expense),
    closing: toCents(bank ? bank.closing : whole.closing_observed),
  }
})

const bankGaps = computed(() => chainGaps(props.workspace.issues, txMap.value, bankMonth.value))
const bankChainDiff = computed(() => computeChainDiff(bankValues.value))

const ledgerValues = computed(() => {
  const period = (props.workspace.ledger?.months || []).find(m => m.month === lineMonth.value)
  if (!period) return null
  if (ledgerBook.value === 'ALL') {
    return {
      opening: toCents(period.opening),
      debit: toCents(period.debit),
      credit: toCents(period.credit),
      closing: toCents(period.closing),
    }
  }
  const b = (period.books || []).find(item => item.book_id === Number(ledgerBook.value))
  return b ? {
    opening: b.opening_cents,
    debit: b.debit_cents,
    credit: b.credit_cents,
    closing: b.closing_cents,
  } : null
})

function bookName(id) {
  return bookMap.value.get(Number(id))?.name || `账套 ${id}`
}

function pillStyle(bookId) {
  const tone = bookTone(bookId, props.workspace.books || [])
  return { background: tone.bg, color: tone.color, borderColor: tone.border }
}

const isOwnerConflict = tx => ownerConflict(tx, null)
const ownerText = tx => ownershipLabel(tx, txGroupOf(tx.id), bookMap.value, null)
const candidateCount = tx => exactCandidateTargetCount(tx, props.workspace.entries, inLedgerScope, entryGroupOf)

const latestNewIds = computed(() => props.workspace.imports?.at(-1)?.new_ids || [])

// 当前范围已核对银行流水数量（引导跳转「关联对照」）
const confirmedBankInScope = computed(() =>
  (props.workspace.transactions || []).filter(
    tx => txGroupOf(tx.id) && (!bankMonth.value || String(tx.tx_date || '').startsWith(bankMonth.value)),
  ).length,
)

const pickedBank = computed(() =>
  [...selectedBankIds.value].map(id => txMap.value.get(id)).filter(Boolean),
)
const pickedEntries = computed(() =>
  [...selectedEntryIds.value].map(id => entryMap.value.get(id)).filter(Boolean),
)

const currentVerdict = computed(() =>
  evaluateVerdict({
    pickedBank: pickedBank.value,
    pickedEntries: pickedEntries.value,
    txGroupOf,
    entryGroupOf,
    canWriteBooks: props.workspace.can_write_books || [],
    bookMap: bookMap.value,
    diffNote: diffNote.value,
    ownerOf: tx => ownerOfTx(tx, txGroupOf(tx.id), null),
    ownerConflictOf: isOwnerConflict,
    txMap: txMap.value,
  }),
)

/**
 * 在已选账面分录（或容缺组）的基础上，银行侧还需要补齐的带符号金额。
 * 用于银行侧自动高亮恰好平账/补平缺口的流水，并支持一键筛出。
 */
const remainingBankNeeded = computed(() => {
  const v = currentVerdict.value
  if (v.mergeGroups?.length) {
    if (v.mergeGroups.some(g => g.stale)) return 0
    return (v.entryTotal || 0) - (v.bankTotal || 0)
  }
  if (v.topup) {
    if (v.topup.stale) return 0
    return partialGroupGapSigned(v.topup) - v.bankTotal
  }
  if (v.entries.length && !v.offset && v.entryTotal !== 0) {
    return v.entryTotal - v.bankTotal
  }
  return 0
})

function isExactBankMatch(tx) {
  if (!remainingBankNeeded.value) return false
  return signedTx(tx) === remainingBankNeeded.value
}

const basePendingBank = computed(() =>
  filterPendingBankRows(props.workspace.transactions, {
    bankMonth: bankMonth.value,
    direction: direction.value,
    query: bankQuery.value,
    lane: 'pending',
    bankOrder: bankOrder.value,
    txGroupOf,
    ownerConflictOf: isOwnerConflict,
    exactCandidatesOf: tx => exactCandidates(tx, props.workspace.entries, inLedgerScope, entryGroupOf),
    ownershipLabelOf: ownerText,
    latestNewIds: latestNewIds.value,
  }),
)

const laneOptions = computed(() => {
  const base = basePendingBank.value
  const list = [
    { key: 'pending', label: '全部待核对', count: base.length },
  ]
  if (remainingBankNeeded.value !== 0) {
    const matchCount = base.filter(t => !selectedBankIds.value.has(t.id) && signedTx(t) === remainingBankNeeded.value).length
    if (matchCount > 0) {
      list.push({
        key: 'match',
        label: currentVerdict.value.topup || currentVerdict.value.mergeGroups?.length ? '恰好补缺' : '等额匹配',
        count: matchCount,
        ok: true,
      })
    }
  }
  list.push({ key: 'candidates', label: '有同额候选', count: base.filter(t => candidateCount(t) > 0).length })
  const conflictCount = base.filter(t => isOwnerConflict(t)).length
  if (conflictCount > 0) {
    list.push({ key: 'conflict', label: '归属冲突', count: conflictCount, danger: true })
  }
  const newSet = new Set(latestNewIds.value)
  const newCount = base.filter(t => newSet.has(t.id)).length
  if (newCount > 0) list.push({ key: 'new', label: '本次新增', count: newCount })
  return list
})

const bankRowsAll = computed(() =>
  filterPendingBankRows(props.workspace.transactions, {
    bankMonth: bankMonth.value,
    direction: direction.value,
    query: bankQuery.value,
    lane: lane.value,
    bankOrder: bankOrder.value,
    txGroupOf,
    ownerConflictOf: isOwnerConflict,
    exactCandidatesOf: tx => exactCandidates(tx, props.workspace.entries, inLedgerScope, entryGroupOf),
    ownershipLabelOf: ownerText,
    latestNewIds: latestNewIds.value,
    matchTargetSigned: remainingBankNeeded.value,
  }),
)

const ledgerRowsAll = computed(() =>
  filterPendingLedgerEntries(props.workspace.entries, {
    inLedgerScope,
    entryGroupOf,
    ledgerBook: ledgerBook.value,
    ledgerQuery: ledgerQuery.value,
    onlyPartial: onlyPartial.value,
    selectedEntryIds: selectedEntryIds.value,
    pickedBank: pickedBank.value,
  }),
)

const partialEntryCount = computed(() =>
  (props.workspace.entries || []).filter(
    e => inLedgerScope(e)
      && isPartialGroup(entryGroupOf(e.id))
      && (ledgerBook.value === 'ALL' || Number(e.book_id) === Number(ledgerBook.value)),
  ).length,
)

// 初始化月份口径
watch(
  () => props.workspace.card?.id,
  () => {
    const latest = months.value.at(-1) || ''
    bankMonth.value = latest
    policy.value = 'previous'
    applyScope()
    selectedBankIds.value = new Set()
    selectedEntryIds.value = new Set()
    diffNote.value = ''
    lane.value = 'pending'
    onlyPartial.value = false
  },
  { immediate: true },
)

// 当后端数据更新（确认/撤销/刷新）时，清理已不存在或已被有效组占用的选中项；
// 若已选容缺组仍然未平，则保持组内全部成员同步选中。
watch(
  () => [props.workspace.groups, props.workspace.transactions, props.workspace.entries],
  () => {
    const nextBank = new Set()
    for (const id of selectedBankIds.value) {
      if (txMap.value.has(id) && !txGroupOf(id)) nextBank.add(id)
    }
    selectedBankIds.value = nextBank

    const nextEntries = new Set()
    for (const id of selectedEntryIds.value) {
      const held = entryGroupOf(id)
      if (!entryMap.value.has(id)) continue
      if (!held) {
        nextEntries.add(id)
      } else if (isPartialGroup(held)) {
        for (const siblingId of held.entries || []) {
          if (entryMap.value.has(siblingId)) nextEntries.add(siblingId)
        }
      }
    }
    selectedEntryIds.value = nextEntries
  },
)

// 处理外部跳转指令（成员账套筛选、冲突筛选、容缺组去补流水），消费后立即通知父级清空，避免切页回来误重放
watch(
  () => props.presetFilter,
  preset => {
    if (!preset) return
    if (preset.kind === 'book') {
      ledgerBook.value = String(preset.bookId || 'ALL')
      ledgerQuery.value = ''
      entryPage.value = 0
    } else if (preset.kind === 'conflicts') {
      bankMonth.value = ''
      direction.value = 'ALL'
      bankQuery.value = ''
      lane.value = 'conflict'
      applyScope()
    } else if (preset.kind === 'topup' && preset.group) {
      const liveGroup = (props.workspace.groups || []).find(item => Number(item.id) === Number(preset.group.id))
      const g = liveGroup || preset.group
      if (isPartialGroup(g)) {
        const periods = g.ledgerPeriods?.length
          ? g.ledgerPeriods
          : [...new Set((g.entry_snapshot || []).map(e => e.period).filter(Boolean))].sort()
        const resolvedPeriods = periods.length
          ? periods
          : [previousMonth(months.value.at(-1) || '')].filter(Boolean)
        policy.value = 'custom'
        ledgerMonths.value = [...resolvedPeriods]
        lineMonth.value = resolvedPeriods.at(-1) || ''
        ledgerBook.value = g.books?.length === 1 ? String(g.books[0].book_id) : 'ALL'
        bankQuery.value = ''
        ledgerQuery.value = ''
        selectedBankIds.value = new Set()
        selectedEntryIds.value = new Set((g.entries || []).filter(id => entryMap.value.has(id)))
        direction.value = (g.diff_cents < 0 && (g.direction === 'IN' || g.direction === 'OUT'))
          ? g.direction
          : 'ALL'
        lane.value = 'pending'
        onlyPartial.value = true
      }
    }
    emit('consume-preset')
  },
  { immediate: true },
)

// 容缺组全部核平后自动退出「仅看容缺」，避免右栏被空筛选锁死
watch(partialEntryCount, count => {
  if (count === 0 && onlyPartial.value) onlyPartial.value = false
})

// 当当前快捷通道因核对完成或取消选择而消失时，自动回到「全部待核对」
watch(laneOptions, options => {
  if (lane.value !== 'pending' && !options.some(item => item.key === lane.value)) {
    lane.value = 'pending'
  }
})

watch([bankRowsAll, listLimit], () => { bankPage.value = 0 })
watch([ledgerRowsAll, listLimit], () => { entryPage.value = 0 })

const visibleBankRows = computed(() => {
  if (!listLimit.value) return bankRowsAll.value
  const start = bankPage.value * listLimit.value
  return bankRowsAll.value.slice(start, start + listLimit.value)
})

const visibleLedgerRows = computed(() => {
  if (!listLimit.value) return ledgerRowsAll.value
  const start = entryPage.value * listLimit.value
  return ledgerRowsAll.value.slice(start, start + listLimit.value)
})

const bankTargetSigned = computed(() =>
  pickedBank.value.reduce((n, t) => n + signedTx(t), 0),
)

const candidateSourceCount = computed(() => {
  const map = new Map()
  for (const tx of props.workspace.transactions || []) {
    if (bankMonth.value && !String(tx.tx_date || '').startsWith(bankMonth.value)) continue
    if (txGroupOf(tx.id)) continue
    for (const e of exactCandidates(tx, props.workspace.entries, inLedgerScope, entryGroupOf)) {
      map.set(e.id, (map.get(e.id) || 0) + 1)
    }
  }
  return map
})

function partialGroupOf(e) {
  const g = entryGroupOf(e.id)
  return isPartialGroup(g) ? g : null
}

function partialTagText(g) {
  if (!g) return ''
  if (g.stale) return '容缺 · 来源已变'
  const countPart = (g.entries?.length || 0) > 1 ? `(${g.entries.length}笔同组)` : ''
  if (!(g.bank?.length)) {
    return `账面容缺${countPart} · 缺 ${cash(Math.abs(g.diff_cents))}`
  }
  const kindPart = g.diff_cents > 0 ? '多' : '缺'
  return `容缺${countPart} · ${kindPart} ${cash(Math.abs(g.diff_cents))}`
}

function isExactSignedMatch(e) {
  if (!bankTargetSigned.value) return false
  const g = partialGroupOf(e)
  if (g?.stale) return false
  return entryTargetSigned(e, g) === bankTargetSigned.value
}

function isOppositeSignedMatch(e) {
  if (!bankTargetSigned.value) return false
  const g = partialGroupOf(e)
  if (g?.stale) return false
  const s = entryTargetSigned(e, g)
  return s !== bankTargetSigned.value && Math.abs(s) === Math.abs(bankTargetSigned.value)
}

function bankTitle(tx) {
  if (tx.purpose && tx.purpose !== '付款' && tx.purpose !== '转账') return tx.purpose
  return tx.counterparty || tx.summary || '银行交易'
}

function toggleBank(id) {
  const next = new Set(selectedBankIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  selectedBankIds.value = next
}

function toggleEntry(id) {
  selectedEntryIds.value = toggleEntrySelection(selectedEntryIds.value, id, {
    entryGroupOf,
    entryMap: entryMap.value,
  })
}

function clearSelection() {
  selectedBankIds.value = new Set()
  selectedEntryIds.value = new Set()
  diffNote.value = ''
}

const hiddenSelectedEntryCount = computed(() => {
  if (!pickedEntries.value.length) return 0
  const visibleIds = new Set(ledgerRowsAll.value.map(e => e.id))
  return pickedEntries.value.filter(e => !visibleIds.has(e.id)).length
})

const verdictDisplayText = computed(() => {
  const v = currentVerdict.value
  if (v.topup && hiddenSelectedEntryCount.value > 0) {
    return `${v.text}（已自动连选同组共 ${v.entries.length} 笔分录，含 ${hiddenSelectedEntryCount.value} 笔在当前筛选外）`
  }
  return v.text
})

const topupSummary = computed(() => {
  const g = currentVerdict.value.topup
  if (!g) return null
  const gapSigned = partialGroupGapSigned(g)
  const oldBankSigned = (g.bank_snapshot || []).reduce((n, t) => n + signedTx(t), 0)
  const entrySigned = (g.entry_snapshot || []).reduce((n, e) => n + signedEntry(e), 0)
  return { oldBankSigned, entrySigned, gapSigned }
})

const needDiffNote = computed(() => Boolean(currentVerdict.value.needsNote))

const diffColorClass = computed(() => {
  const v = currentVerdict.value
  if (!v.entries.length && !v.bankOffset) return ''
  return v.diff === 0 ? 'is-ok' : 'is-bad'
})

const diffNotePlaceholder = computed(() => {
  const v = currentVerdict.value
  if (v.mergeGroups?.length) {
    return v.inheritedNote
      ? '可选：填写合并后的容缺原因（留空沿用原组原因）'
      : '请写明合并后的容缺原因'
  }
  if (v.ledgerPartial) return '请写明容缺原因（如：流水尚未到账，先归组）'
  return '请写明差额原因（如：流水次月才到）'
})

const confirmButtonText = computed(() => {
  const v = currentVerdict.value
  if (v.mergeGroups?.length) {
    if (v.offset) return '合并为账面互抵'
    if (v.diff === 0) return '合并并核平'
    return v.mergeGroups.length > 1 ? '合并为更大容缺组' : '并入容缺组'
  }
  if (v.topup) return '补进容缺组'
  if (v.offset) return '确认账面互抵'
  if (v.ledgerPartial) return '确认账面容缺'
  if (v.bankOffset) return '确认收支互抵'
  return '确认核对'
})

function submitConfirm() {
  if (props.readonly) return
  const v = currentVerdict.value
  if (!v.ok) return
  const payload = {
    bank: v.bank.map(t => t.id),
    entries: v.entries.map(e => e.id),
    bank_snapshot: v.bank.map(buildBankSnapshot),
    entry_snapshot: v.entries.map(buildEntrySnapshot),
    note: diffNote.value.trim(),
  }
  if (v.mergeGroupIds?.length) {
    payload.merge_group_ids = v.mergeGroupIds
  } else if (v.topup) {
    payload.group_id = v.topup.id
  }
  const msg = v.mergeGroupIds?.length
    ? (v.offset
        ? '容缺组已合并并借贷抵平（账面互抵）。'
        : v.diff === 0
          ? '容缺组已合并并核平，已移入「关联对照」。'
          : '已合并为更大的容缺核对组，后续可继续补流水或合并。')
    : v.topup
      ? '流水已补进容缺组。'
      : v.offset
        ? '已保存账面互抵。'
        : v.ledgerPartial
          ? '已保存账面容缺核对组，后续到账后可直接补流水。'
          : v.bankOffset
            ? '已保存银行收支互抵。'
            : v.diff !== 0
              ? '已保存容缺对应，差额与原因已记录。'
              : '核对已保存，已移入「关联对照」。'
  emit('confirm-reconciliation', {
    payload,
    message: msg,
    onDone: () => { clearSelection() },
  })
}
</script>

<style scoped>
.wb-wrap {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.wb-scope-card {
  padding: 10px 14px;
  background: #fff;
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: var(--cwq-radius-md, 10px);
  box-shadow: var(--cwq-shadow-xs);
}

.wb-scope-main {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.wb-scope-left,
.wb-scope-right {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.wb-scope-field {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 12.5px;
  color: var(--cwq-chrome-text, #5b6472);
  white-space: nowrap;
}

.wb-scope-badge {
  padding: 3px 9px;
  border-radius: 999px;
  background: var(--cwq-surface-subtle, #f7f8fa);
  border: 1px solid var(--cwq-hairline, #e8ebf0);
  font-size: 12px;
  font-weight: 600;
  color: var(--cwq-chrome-strong, #1f2733);
}

.wb-periods-drawer {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--cwq-hairline, #e8ebf0);
}

.wb-period-shift {
  flex: 0 0 auto;
  width: 24px;
  height: 24px;
  border-radius: 6px;
  border: 1px solid var(--cwq-border, #e4e7ed);
  background: #fff;
  color: var(--cwq-chrome-text, #5b6472);
  cursor: pointer;
}

.wb-period-shift:disabled {
  opacity: 0.35;
  cursor: not-allowed;
}

.wb-period-chips {
  flex: 1 1 auto;
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  max-height: 53px;
  overflow-y: auto;
  scrollbar-width: none;
}

.wb-period-chips::-webkit-scrollbar {
  display: none;
}

.wb-period-chip {
  height: 24px;
  padding: 0 8px;
  border-radius: 6px;
  border: 1px solid var(--cwq-border, #e4e7ed);
  background: #fff;
  color: var(--cwq-chrome-text, #5b6472);
  font-size: 11.5px;
  cursor: pointer;
}

.wb-period-chip.is-on {
  background: #eff6ff;
  border-color: var(--cwq-primary, #2563eb);
  color: var(--cwq-primary, #2563eb);
  font-weight: 600;
}

.wb-summary-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.wb-fund-card {
  padding: 12px 14px;
  background: #fff;
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: var(--cwq-radius-md, 10px);
  box-shadow: var(--cwq-shadow-xs);
  min-width: 0;
}

.wb-fund-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.wb-fund-title {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 13.5px;
  color: var(--cwq-chrome-strong, #1f2733);
}

.wb-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}

.wb-dot.is-bank {
  background: var(--cwq-primary, #2563eb);
}

.wb-dot.is-ledger {
  background: #0f766e;
}

.wb-fund-period {
  font-size: 12px;
  color: var(--cwq-muted, #909399);
}

.wb-fund-metrics {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
  margin-top: 10px;
}

.wb-metric span {
  display: block;
  font-size: 11.5px;
  color: var(--cwq-muted, #909399);
}

.wb-metric strong {
  display: block;
  margin-top: 2px;
  font-size: 15px;
  font-weight: 600;
  color: var(--cwq-chrome-strong, #1f2733);
  white-space: nowrap;
}

.wb-metric strong.is-in {
  color: var(--cwq-ok, #16a34a);
}

.wb-chain-alert {
  margin-top: 10px;
  padding: 8px 10px;
  border-radius: 8px;
  background: #fef2f2;
  border: 1px solid #fecaca;
  font-size: 12px;
  color: #991b1b;
}

.wb-chain-alert-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.wb-chain-alert-sub {
  margin-top: 2px;
  color: #b91c1c;
}

.wb-gap-list {
  margin-top: 6px;
  padding-top: 6px;
  border-top: 1px dashed #fca5a5;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.wb-gap-item {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

/* 双栏固定表头独立滚动配对区 */
.wb-dual-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.06fr) minmax(0, 1fr);
  gap: 12px;
  align-items: stretch;
}

.wb-pane {
  display: flex;
  flex-direction: column;
  height: clamp(390px, calc(100vh - 380px), 620px);
  min-width: 0;
  background: #fff;
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: var(--cwq-radius-md, 10px);
  box-shadow: var(--cwq-shadow-sm);
  overflow: hidden;
}

.wb-pane-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px 8px;
  border-bottom: 1px solid var(--cwq-hairline, #e8ebf0);
}

.wb-pane-title {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  flex-wrap: wrap;
}

.wb-pane-title h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
  color: var(--cwq-chrome-strong, #1f2733);
}

.wb-count-pill {
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--cwq-tabbar, #f2f4f7);
  color: var(--cwq-chrome-text, #5b6472);
  font-size: 11.5px;
  font-weight: 600;
}

.wb-link-hint {
  border: 0;
  background: transparent;
  padding: 0;
  font-size: 12px;
  color: var(--cwq-primary, #2563eb);
  cursor: pointer;
}

.wb-link-hint:hover {
  text-decoration: underline;
}

.wb-pane-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: 0 0 auto;
}

.wb-pane-tools {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 12px 6px;
}

.wb-search {
  flex: 1 1 auto;
  min-width: 0;
}

.wb-lanes {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 0 12px 8px;
  min-height: 32px;
  border-bottom: 1px solid var(--cwq-hairline, #e8ebf0);
  flex-wrap: wrap;
}

.wb-lanes-tip {
  align-items: center;
}

.wb-tip-text {
  font-size: 12px;
  color: var(--cwq-muted, #909399);
}

.wb-lane-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 8px;
  border-radius: 6px;
  border: 1px solid transparent;
  background: var(--cwq-surface-subtle, #f7f8fa);
  color: var(--cwq-chrome-text, #5b6472);
  font-size: 12px;
  cursor: pointer;
  /* 不许被压窄后换行**：右栏那行里它旁边是搜索框，flex 收缩会把它挤到
     两行（41px 高 vs 搜索框 24px），整行就错位了。 */
  white-space: nowrap;
  flex: 0 0 auto;
}

.wb-lane-pill.is-on {
  background: #eff6ff;
  border-color: #bfdbfe;
  color: #1d4ed8;
  font-weight: 600;
}

.wb-lane-pill.is-danger {
  color: #b91c1c;
  background: #fef2f2;
}

.wb-lane-pill.is-danger.is-on {
  background: #dc2626;
  border-color: #dc2626;
  color: #fff;
}

.wb-lane-pill.is-amber {
  color: #b45309;
  background: #fffbeb;
  border-color: #fde68a;
}

.wb-lane-pill.is-amber.is-on {
  background: #d97706;
  border-color: #d97706;
  color: #fff;
}

.wb-lane-pill.is-ok {
  color: #15803d;
  background: #f0fdf4;
  border-color: #bbf7d0;
}

.wb-lane-pill.is-ok.is-on {
  background: #16a34a;
  border-color: #16a34a;
  color: #fff;
}

.wb-table-scroll {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
}

.wb-table {
  width: 100%;
  border-collapse: collapse;
  table-layout: fixed;
  font-size: 12.5px;
}

.wb-table thead th {
  position: sticky;
  top: 0;
  z-index: 2;
  background: var(--cwq-tabbar, #f2f4f7);
  color: var(--cwq-chrome-text, #5b6472);
  font-weight: 600;
  text-align: left;
  padding: 8px 8px;
  border-bottom: 1px solid var(--cwq-border, #e4e7ed);
}

.wb-table tbody tr {
  cursor: pointer;
  transition: background-color 0.12s ease;
}

.wb-table tbody tr:hover {
  background: #f5f8ff;
}

.wb-table tbody tr.is-selected {
  background: #eff6ff;
}

.wb-table tbody tr.is-exact-match {
  background: #f0fdf4;
}

.wb-table tbody tr.is-conflict td:first-child {
  box-shadow: inset 3px 0 0 var(--cwq-danger, #dc2626);
}

.wb-table td {
  padding: 8px 8px;
  border-bottom: 1px solid var(--cwq-hairline, #e8ebf0);
  vertical-align: middle;
}

.wb-table .right {
  text-align: right;
}

.col-pick {
  width: 34px;
  text-align: center;
}

.col-pick input[type="checkbox"] {
  width: 15px;
  height: 15px;
  accent-color: var(--cwq-primary, #2563eb);
  cursor: pointer;
}

.col-date {
  width: 82px;
  white-space: nowrap;
}

.col-book {
  width: 96px;
}

.col-amt {
  width: 112px;
  white-space: nowrap;
}

.col-main {
  min-width: 0;
  overflow-wrap: anywhere;
}

.wb-primary-txt {
  font-weight: 500;
  color: var(--cwq-chrome-strong, #1f2733);
}

.wb-sub-txt {
  margin-top: 2px;
  font-size: 11px;
  color: var(--cwq-muted, #909399);
  overflow-wrap: anywhere;
}

.wb-row-title-line {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
}

.wb-book-tag {
  display: inline-block;
  max-width: 82px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 1px 6px;
  border-radius: 999px;
  border: 1px solid transparent;
  font-size: 11px;
  font-weight: 600;
}

.wb-vno-btn {
  padding: 0;
  height: auto;
  font-size: 12.5px;
  font-weight: 650;
}

.wb-mini-tag {
  display: inline-flex;
  align-items: center;
  padding: 0 5px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 500;
  white-space: nowrap;
}

.wb-mini-tag.is-amber {
  background: #fffbeb;
  color: #b45309;
}

.wb-mini-tag.is-red {
  background: #fef2f2;
  color: #b91c1c;
}

.wb-mini-tag.is-blue {
  background: #eff6ff;
  color: #1d4ed8;
}

.wb-mini-tag.is-green-tag {
  background: #dcfce7;
  color: #15803d;
}

.wb-inline-btn {
  border: 0;
  background: transparent;
  padding: 0 4px;
  color: var(--cwq-primary, #2563eb);
  font-size: 11px;
  cursor: pointer;
}

.wb-inline-btn:hover {
  text-decoration: underline;
}

.wb-amt-main {
  font-weight: 600;
  font-size: 12.5px;
}

.wb-amt-main.is-in,
.is-green {
  color: var(--cwq-ok, #16a34a);
}

.wb-amt-main.is-out {
  color: var(--cwq-chrome-strong, #1f2733);
}

.is-red {
  color: var(--cwq-danger, #dc2626);
}

.wb-empty-cell {
  padding: 40px 14px;
  text-align: center;
  color: var(--cwq-muted, #909399);
}

.wb-pane-pager {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 12px;
  border-top: 1px solid var(--cwq-hairline, #e8ebf0);
  background: var(--cwq-surface-subtle, #f7f8fa);
  font-size: 12px;
  color: var(--cwq-muted, #909399);
}

/* 底部吸底核对条 */
.wb-action-bar {
  position: sticky;
  bottom: 8px;
  z-index: 15;
  /* 两栏：左边是「已选合计 + 一行提示」，右边是操作按钮组。
     按钮组**整组垂直居中**在卡片的可用高度里 —— 原来提示文字单独占一整行
     铺满卡片宽度，按钮组就被挤在卡片上沿，右下方空出一块，看上去「上下不居中」。 */
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  padding: 12px 16px;
  border-radius: var(--cwq-radius-md, 10px);
  background: rgba(255, 255, 255, 0.96);
  backdrop-filter: blur(8px);
  border: 1px solid var(--cwq-border, #e4e7ed);
  box-shadow: var(--cwq-shadow-md);
  transition: border-color 0.16s ease;
}

.wb-action-bar.is-ready {
  border-color: var(--cwq-primary, #2563eb);
}

.wb-action-left {
  display: flex;
  flex-direction: column;
  min-width: 0;
  flex: 1 1 auto;
}

.wb-sums {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
}

.wb-sum-item {
  display: flex;
  flex-direction: column;
}

.wb-sum-label {
  font-size: 11px;
  color: var(--cwq-muted, #909399);
}

.wb-sum-val {
  font-size: 16px;
  font-weight: 650;
  color: var(--cwq-chrome-strong, #1f2733);
}

.wb-sum-val.is-ok {
  color: var(--cwq-ok, #16a34a);
}

.wb-sum-val.is-bad {
  color: var(--cwq-danger, #dc2626);
}

.wb-sum-op {
  font-size: 15px;
  color: var(--cwq-muted, #909399);
}

.wb-share-pills {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
}

.wb-action-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-left: auto;
  flex: 0 0 auto;
}

.wb-diff-input {
  width: 240px;
}

.wb-action-msg {
  margin-top: 6px;
  font-size: 12px;
  color: var(--cwq-chrome-text, #5b6472);
}

.wb-picked-title {
  font-size: 13px;
  font-weight: 650;
  margin-bottom: 8px;
  color: var(--cwq-chrome-strong, #1f2733);
}

.wb-picked-topup {
  margin-bottom: 8px;
  padding: 6px 8px;
  border-radius: 6px;
  background: #fffbeb;
  border: 1px solid #fde68a;
  font-size: 11.5px;
  color: #b45309;
}

.wb-picked-rm {
  flex: 0 0 auto;
  border: 0;
  background: transparent;
  color: var(--cwq-muted, #909399);
  font-size: 14px;
  line-height: 1;
  padding: 2px 4px;
  border-radius: 4px;
  cursor: pointer;
}

.wb-picked-rm:hover {
  background: #fee2e2;
  color: #dc2626;
}

.wb-picked-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 280px;
  overflow-y: auto;
}

.wb-picked-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  padding-bottom: 6px;
  border-bottom: 1px dashed var(--cwq-hairline, #e8ebf0);
}

.wb-picked-row:last-child {
  border-bottom: 0;
  padding-bottom: 0;
}

.wb-picked-desc {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

@media (max-width: 900px) {
  .wb-summary-grid,
  .wb-dual-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
