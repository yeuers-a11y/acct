<template>
  <div class="page flow-page">
    <div class="flow-head">
      <div>
        <h2>流水对账</h2>
      </div>
      <div class="flow-head-actions">
        <el-button :disabled="exportDialog.exporting" @click="openExportDialog">
          <el-icon><Download /></el-icon>导出资金线
        </el-button>
        <el-button :loading="loading || loadingRows || loadingSuspicious" @click="refreshCurrent">
          <el-icon><Refresh /></el-icon>刷新
        </el-button>
      </div>
    </div>

    <div
      v-if="fundIssueRows.length"
      class="flow-fund-issues"
      :class="{ 'is-broken': fundIssueCounts.broken }"
      role="alert"
    >
      <div class="flow-fund-issues__head">
        <div>
          <strong>
            资金线
            <template v-if="fundIssueCounts.broken && fundIssueCounts.unverifiable">
              有 {{ fundIssueCounts.broken }} 处余额断点，{{ fundIssueCounts.unverifiable }} 处无法校验
            </template>
            <template v-else-if="fundIssueCounts.broken">
              有 {{ fundIssueCounts.broken }} 处余额断点
            </template>
            <template v-else>
              有 {{ fundIssueCounts.unverifiable }} 处无法校验
            </template>
          </strong>
          <span class="small">
            已定位到账户、来源文件和原行号；系统不会自动补行或改余额。
          </span>
        </div>
        <el-button link type="primary" @click="fundIssuesOpen = !fundIssuesOpen">
          {{ fundIssuesOpen ? '收起明细' : '查看明细' }}
        </el-button>
      </div>
      <div v-if="fundIssuesOpen" class="flow-fund-issues__list">
        <button
          v-for="(issue, index) in fundIssueRows"
          :key="`${issue.account_subject_id}-${issue.kind}-${issue.statement_id}-${issue.row_id}-${index}`"
          type="button"
          class="flow-fund-issue"
          :disabled="!issue.statement_id"
          @click="openFundIssue(issue)"
        >
          <div class="flow-fund-issue__title">
            <span class="flow-fund-issue__kind">{{ fundIssueKindText(issue.kind) }}</span>
            <strong>{{ issue.account_code }} {{ issue.account_name }}</strong>
            <span class="small">
              {{ issue.statement_filename || '账户整体' }}
              <template v-if="issue.seq"> · 第 {{ issue.seq }} 行</template>
            </span>
            <span v-if="issue.difference" class="flow-fund-issue__diff">
              差额 {{ money(issue.difference) }}
            </span>
          </div>
          <div class="flow-fund-issue__message">{{ issue.message }}</div>
        </button>
      </div>
    </div>

    <el-tabs v-model="tab" class="flow-tabs" @tab-change="onTabChange">
      <!-- ============================================================ 对账单 -->
      <el-tab-pane label="对账单" name="statements">
        <el-card shadow="never" class="flow-upload-card">
          <template #header>
            <div class="section-head">
              <span>上传对账单</span>
            </div>
          </template>
          <el-form :model="uploadForm" label-width="92px" class="flow-upload-form">
            <!-- **gutter 只能是数字。**
                 原来这里写的是 ``:gutter="'0 28'"``（想表达「横向 0、纵向 28」），
                 而 el-row 的 gutter 只认 Number —— 传字符串会算出 NaN，
                 margin 变成 ``NaNpx`` 被浏览器丢掉，于是**两栏贴着、窄屏上也没有
                 28px 的竖间距**，控制台还一直报 prop 类型错。
                 横向不要间距就写 0，纵向的间距由下面的 CSS 给。 -->
            <!-- **三样东西一行**：资产科目、对账单、「上传并解析」。
                 原来「上传并解析」自己占一行、摆在下面 —— 一步操作被拆成
                 两行看，用户得再往下扫一眼才找得到主按钮。

                 而它**必须紧挨着「选择文件」**（用户批注：「上传按钮隔那么远
                 干嘛」）：挑完文件紧接着就是「解析」，中间隔着几百像素的
                 空地，两个动作看着不像连着的。所以两个按钮**同属「对账单」
                 那一栏** —— 不另起一栏：另起一栏就得再吃一次 label 的缩进，
                 中间那段空白又回来了。 -->
            <el-row :gutter="0" class="flow-upload-row">
              <el-col :xs="24" :sm="10">
                <el-form-item label="资产科目">
                  <el-select
                    v-model="uploadForm.account_subject_id"
                    :disabled="!store.canWrite || uploading"
                    filterable clearable :persistent="false"
                    placeholder="这份流水记到哪个账户"
                  >
                    <el-option
                      v-for="s in cashSubjects"
                      :key="s.id"
                      :label="subjectLabel(s)"
                      :value="s.id"
                    />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :xs="24" :sm="14">
                <el-form-item label="对账单" class="flow-upload-file">
                  <el-upload
                    :auto-upload="false"
                    :show-file-list="false"
                    accept=".xls,.xlsx,.csv,.html,.htm,.pdf"
                    :disabled="!store.canWrite || uploading"
                    :on-change="onFile"
                  >
                    <el-button :disabled="!store.canWrite || uploading">
                      <el-icon><Upload /></el-icon>选择文件
                    </el-button>
                  </el-upload>
                  <el-button
                    type="primary"
                    :disabled="!store.canWrite || !canUpload || statementBusy"
                    :loading="uploading"
                    @click="doUpload"
                  >
                    <el-icon><Check /></el-icon>上传并解析
                  </el-button>
                  <span
                    v-if="pickedFile"
                    class="muted picked"
                    :title="pickedFile.name"
                  >{{ pickedFile.name }}</span>
                </el-form-item>
              </el-col>
            </el-row>
          </el-form>
        </el-card>

        <el-card shadow="never">
          <template #header>
            <div class="section-head">
              <span>对账单台账</span>
              <span class="muted">
                「差额」= 对账单期末余额 − 账面余额（含未记账）；
                差额能被未入账流水解释时，下面会写清楚
              </span>
            </div>
          </template>
          <!-- **共享卡上的对账单**：同一个银行账户在别的账套传过一次，
               这一页直接引用，不再传第二遍（用户 2026-11-16 的口径）。
               只读 —— 归属与核对在共享卡对账里做，这一页不替它制证。 -->
          <div v-if="visibleSharedStatements.length" class="flow-shared-statements">
            <div class="muted small">
              这些对账单属于共享卡，已由别的账套上传，本账套直接引用（只读）：
            </div>
            <div
              v-for="s in visibleSharedStatements"
              :key="`${s.shared_card.id}-${s.filename}-${s.period_start}`"
              class="flow-shared-statement"
            >
              <el-tag size="small" type="info" effect="plain">
                共享卡 · {{ s.shared_card.name }}
              </el-tag>
              <span>{{ s.filename }}</span>
              <span class="muted small">
                {{ s.period_start || '?' }} ~ {{ s.period_end || '?' }} ·
                {{ s.row_count }} 行 · 收 {{ money(s.income_total) }} / 付 {{ money(s.expense_total) }}
              </span>
              <el-button link type="primary" size="small" @click="openSharedCard">
                去共享卡对账
              </el-button>
            </div>
          </div>
          <el-table :data="visibleStatements" v-loading="loading">            <!-- **空态用插槽**：这个文案是**动态**的（「还没上传过」与
                 「这个期间还没有」两句话），写死成字符串就说不了第二种。 -->
            <template #empty>
              <div class="flow-empty-period">
                <span class="muted">{{ statementsEmptyText }}</span>
                <!-- **别的期间还有**：不是没有对账单，是不在这个月 ——
                     不说清楚、又不给条路，用户只会以为功能坏了。
                     （生产实测就是这个错位：顶栏停在 2026 年 2 月，
                     账上的对账单是 9 月的。） -->
                <div v-if="otherPeriods.length" class="flow-empty-other">
                  <span class="muted small">别的期间还有：</span>
                  <el-button
                    v-for="p in otherPeriods"
                    :key="`${p.year}-${p.month}`"
                    link
                    type="primary"
                    size="small"
                    @click="jumpToPeriod(p)"
                  >
                    {{ p.label }}（{{ p.count }} 份）
                  </el-button>
                </div>
              </div>
            </template>
            <el-table-column label="文件" min-width="200">
              <template #default="{ row }">
                <div>{{ row.filename }}</div>
                <!-- **期间**：原来它自己占一列（用户批注「期间不要单独一列
                     显示了，弄到文件列去」）。 -->
                <div class="muted small">
                  {{ row.period_start || '—' }} ~ {{ row.period_end || '—' }}
                </div>
                <!-- **账户**：原来它也自己占一列（用户批注「这一列去掉」）。
                     一并挪到文件列下面 —— 不占列，但也别把「这份对账单绑在
                     哪个账户上」弄丢了：那是判断这堆流水属于谁的前提。
                     户名（从银行对账单里解析出来的）也留着。 -->
                <div class="muted small">
                  {{ row.account_subject_code }} {{ row.account_subject_name }}
                  <template v-if="row.account_name || row.account_no">
                    · {{ row.account_name || row.account_no }}
                  </template>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="收支合计" width="180" align="right">
              <template #default="{ row }">
                <div class="money">收 {{ money(row.income_total) }}</div>
                <div class="money">付 {{ money(row.expense_total) }}</div>
              </template>
            </el-table-column>
            <el-table-column label="期末余额" width="120" align="right">
              <template #default="{ row }"><span class="money">{{ money(row.closing_balance) }}</span></template>
            </el-table-column>
            <el-table-column label="账面余额" width="120" align="right">
              <template #default="{ row }">
                <span v-if="row.reconcile?.available" class="money">{{ money(row.reconcile.book_balance) }}</span>
                <span v-else class="muted">—</span>
              </template>
            </el-table-column>
            <el-table-column label="差额" width="150" align="right">
              <template #default="{ row }">
                <span v-if="row.reconcile?.available" class="money" :class="diffClass(row.reconcile)">
                  {{ money(row.reconcile.difference) }}
                </span>
                <span v-else class="muted small">{{ row.reconcile?.reason || '—' }}</span>
              </template>
            </el-table-column>
            <el-table-column label="状态" width="150">
              <template #default="{ row }">
                <el-tag :type="parseType(row.parse_status)" size="small">
                  {{ parseText(row.parse_status) }}
                </el-tag>
                <div v-if="row.pending_count" class="muted small">
                  {{ row.pending_count }} 行待确认科目
                </div>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="230" fixed="right">
              <template #default="{ row }">
                <el-button link type="primary" @click="openRows(row)">查看流水</el-button>
                <el-button link type="primary"
                           :disabled="!store.canWrite || statementBusy"
                           @click="doReparse(row)">
                  重新解析
                </el-button>
                <el-button
                  link type="primary"
                  :disabled="downloadingStatementId !== null"
                  :loading="downloadingStatementId === row.id"
                  @click="doDownload(row)"
                >
                  下载原件
                </el-button>
                <el-button link type="danger"
                           :disabled="!store.canWrite || statementBusy"
                           @click="doDelete(row)">
                  删除
                </el-button>
              </template>
            </el-table-column>
          </el-table>
        </el-card>

        <!-- 解析诊断 -->
        <el-card v-if="current" shadow="never" class="flow-diag-card">
          <template #header>
            <div class="section-head">
              <span>解析诊断 · {{ current.filename }}</span>
              <span class="muted">
                认错了列不要紧：在这里手工指定一次，并「记住这个格式」，
                下次同一家银行的文件自动套用
              </span>
            </div>
          </template>
          <div class="diag-grid">
            <div><span class="muted">容器</span> {{ current.container_label }}</div>
            <div>
              <span class="muted">表头行</span>
              {{ current.diagnosis?.header_row != null ? `第 ${current.diagnosis.header_row + 1} 行` : '—' }}
            </div>
            <div><span class="muted">指纹</span> {{ current.diagnosis?.fingerprint || '—' }}</div>
            <div><span class="muted">解析</span> {{ parseText(current.parse_status) }}</div>
          </div>
          <div v-if="current.parse_message" class="diag-notes">
            <div v-for="(note, i) in noteList" :key="i" class="diag-note">{{ note }}</div>
          </div>
          <div class="diag-mapping">
            <span class="muted">列映射</span>
            <el-tag v-for="(col, field) in current.diagnosis?.column_mapping || {}"
                    :key="field" size="small" class="mapping-tag">
              {{ fieldLabel(field) }} = 第 {{ Number(col) + 1 }} 列
            </el-tag>
          </div>

          <el-collapse v-model="diagPanels" class="diag-collapse">
            <el-collapse-item name="grid" title="网格预览（前 20 行）与手工指定列">
              <el-table :data="gridRows" size="small" border>
                <el-table-column type="index" width="46" />
                <el-table-column
                  v-for="(col, index) in gridColumns"
                  :key="index"
                  min-width="136"
                >
                  <template #header>
                    <!-- 列映射属于整列，放在表头只渲染 1 个下拉框，避免 20 行重复渲染上百个联动下拉。 -->
                    <div class="grid-col-head">
                      <span>第 {{ index + 1 }} 列</span>
                      <el-select
                        v-model="manualMapping[index]"
                        size="small"
                        placeholder="（不认）"
                        clearable
                        class="mapping-select"
                      >
                        <el-option
                          v-for="f in FIELD_OPTIONS"
                          :key="f.value"
                          :label="f.label"
                          :value="f.value"
                        />
                      </el-select>
                    </div>
                  </template>
                  <template #default="{ row }">
                    <div class="grid-cell" :title="row[index]">{{ row[index] }}</div>
                  </template>
                </el-table-column>
              </el-table>
              <div class="diag-actions">
                <el-button
                  type="primary"
                  :disabled="!store.canWrite || !manualMappingCount || statementBusy"
                  :loading="reparsing"
                  @click="applyManualMapping"
                >
                  按指定重新解析
                </el-button>
                <el-button
                  :disabled="!store.canWrite || !manualMappingCount || statementBusy"
                  :loading="savingProfile"
                  @click="rememberFormat"
                >
                  记住这个格式
                </el-button>
                <span class="muted small">
                  手工指定的列会**整体替换**自动映射，不做逐字段合并
                </span>
              </div>
            </el-collapse-item>
            <el-collapse-item name="profiles" title="已记住的格式画像">
              <el-table :data="profiles" size="small" empty-text="还没有记住任何格式">
                <el-table-column label="指纹" prop="fingerprint" width="200" />
                <el-table-column label="列映射" min-width="320">
                  <template #default="{ row }">
                    <el-tag
                      v-for="(col, field) in row.column_mapping"
                      :key="field"
                      size="small"
                      class="mapping-tag"
                    >
                      {{ fieldLabel(field) }} = 第 {{ Number(col) + 1 }} 列
                    </el-tag>
                  </template>
                </el-table-column>
                <el-table-column label="命中" width="80" prop="hit_count" />
                <el-table-column label="操作" width="80">
                  <template #default="{ row }">
                    <el-button link type="danger"
                               :loading="deletingProfileId === row.id"
                               :disabled="!store.canWrite || statementBusy"
                               @click="doDeleteProfile(row)">
                      删除
                    </el-button>
                  </template>
                </el-table-column>
              </el-table>
            </el-collapse-item>
          </el-collapse>
        </el-card>
      </el-tab-pane>

      <!-- ============================================================ 科目规则 -->
      <!-- 名字就「科目规则」：这一页管的是「按关键词定对方科目」，
           前面那个「流水」是废话 —— 页签叫「流水对账」已经交代了上下文。 -->
      <el-tab-pane label="科目规则" name="rules">
        <!-- **账套级摘要模板已下线（2026-10-28）** —— 用户原话：「完全使用
             内置口径就可以了，不要让用户更改」。

             摘要模板是**一个要学语法的东西**（占位符、渲染规则），而它真正
             解决的问题很小 —— 让摘要写成什么样。放在账套级，意味着每个账套
             都要有人先学会这套语法才敢用；大部分账套一句都不需要改。

             **规则级模板留着** —— 那是「这一类流水（运费、工资）要用另一种
             说法」的表达方式，与关键词规则放在一起才对得上语境。 -->
        <el-card shadow="never">
          <template #header>
            <div class="section-head">
              <span>科目规则</span>
              <!-- **说明里只讲「这页干什么」**（2026-10-28 用户批注去掉
                   「每条规则可以单独设摘要模板（盖过内置口径）」那一句）：
                   规则级模板这件事在下面那张表单里明明白白摆着，
                   再在标题上写一遍只是多一行字。 -->
              <span class="muted">
                按摘要 / 用途 / 对方户名里的关键词定对方科目；
                优先级大的赢，同级取更长的关键词。
                每条规则只对它所属的那张卡生效。
              </span>
            </div>
          </template>
          <el-form :inline="true" :model="ruleForm" class="flow-rule-form">
            <el-form-item label="卡">
              <el-select
                v-model="ruleForm.account_subject_code"
                filterable clearable :persistent="false"
                placeholder="这条规则管哪张卡"
                style="width: 200px"
              >
                <el-option
                  v-for="s in leafCashSubjects"
                  :key="s.code"
                  :label="subjectLabel(s)"
                  :value="s.code"
                />
              </el-select>
            </el-form-item>
            <el-form-item label="匹配列">
              <el-select v-model="ruleForm.match_field" style="width: 120px">
                <el-option label="摘要" value="SUMMARY" />
                <el-option label="用途" value="PURPOSE" />
                <el-option label="对方户名" value="CP_NAME" />
              </el-select>
            </el-form-item>
            <el-form-item label="关键词">
              <el-input v-model="ruleForm.keyword" placeholder="如：运费" style="width: 160px" />
            </el-form-item>
            <el-form-item label="对方科目">
              <el-select v-model="ruleForm.subject_id" filterable clearable :persistent="false" style="width: 220px">
                <el-option v-for="s in subjects" :key="s.id" :label="subjectLabel(s)" :value="s.id" />
              </el-select>
            </el-form-item>
            <el-form-item label="优先级">
              <el-input-number v-model="ruleForm.priority" :step="1" style="width: 110px" />
            </el-form-item>
            <el-form-item label="摘要模板">
              <el-input
                v-model="ruleForm.summary_template"
                placeholder="留空使用默认规则"
                style="width: 200px"
              />
            </el-form-item>
            <el-form-item>
              <el-button type="primary" :disabled="!store.canWrite || deletingRuleId !== null"
                         :loading="savingRule" @click="saveRule">
                {{ editingRuleId ? '保存修改' : '新增规则' }}
              </el-button>
              <!-- **编辑中给一条退路**：不然点完「保存修改」之后，
                   表单还摆着刚才那条内容，看不出是「还在改」还是「忘了保存」。 -->
              <el-button v-if="editingRuleId"
                         :disabled="!store.canWrite || savingRule || deletingRuleId !== null"
                         @click="cancelEditRule">
                取消
              </el-button>
            </el-form-item>
          </el-form>
          <!-- **正在改哪一条**（编辑态才出现） -->
          <div v-if="editingRuleId" class="flow-rule-editing">
            正在修改规则「{{ editingRuleKeyword }}」—— 改完点「保存修改」，不想改了点「取消」。
          </div>
          <!-- 新增规则的模板：占位符能点、还有预览（不然用户看不懂） -->
          <div class="flow-template-help">
            <span class="muted small">点一下插入：</span>
            <el-tag
              v-for="field in SUMMARY_TEMPLATE_FIELDS"
              :key="field"
              size="small"
              effect="plain"
              class="flow-placeholder-tag"
              @click="insertPlaceholder(ruleForm.summary_template, field)"
            >
              {{ '{' + field + '}' }}
            </el-tag>
            <span class="muted small">示例：</span>
            <el-tag
              v-for="ex in SUMMARY_TEMPLATE_EXAMPLES"
              :key="ex.label"
              size="small"
              type="info"
              effect="plain"
              class="flow-placeholder-tag"
              @click="ruleForm.summary_template = ex.template"
            >
              {{ ex.label }}
            </el-tag>
          </div>
          <div class="flow-template-preview">
            <span class="muted small">{{ previewLabel }}</span>
            <span class="flow-template-preview-text">{{ rulePreviewText }}</span>
            <div class="flow-template-values muted small">
              那一行的值：{{ previewValuesText }}
            </div>
          </div>

          <div class="flow-rule-filter">
            <span class="muted">只看这张卡：</span>
            <el-select
              v-model="ruleFilterAccount"
              filterable clearable :persistent="false"
              placeholder="全部卡"
              style="width: 220px"
            >
              <el-option
                v-for="s in leafCashSubjects"
                :key="s.code"
                :label="subjectLabel(s)"
                :value="s.code"
              />
            </el-select>
            <span class="muted small">
              规则只对它所属的那张卡生效 —— 别的卡的流水不会被它命中。
            </span>
          </div>
          <el-table :data="rules" empty-text="还没有规则 —— 没有规则的流水会标成「待确认」">
            <el-table-column label="卡" width="180">
              <template #default="{ row }">
                <span v-if="row.account_subject_code">
                  {{ row.account_subject_code }} {{ row.account_subject_name }}
                </span>
                <el-tag v-else type="warning" size="small">未指定账户（不生效）</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="匹配列" width="110">
              <template #default="{ row }">{{ row.match_label }}</template>
            </el-table-column>
            <el-table-column label="关键词" prop="keyword" min-width="140" />
            <el-table-column label="对方科目" min-width="180">
              <template #default="{ row }">{{ row.subject_code }} {{ row.subject_name }}</template>
            </el-table-column>
            <el-table-column label="摘要模板" min-width="220">
              <template #default="{ row }">
                <!-- **纯文本，不是输入框**（2026-10-28 用户批注：
                     「又不能改，不要用输入框，不然还以为能在这里输入内容呢」）。

                     那个行内输入框绑的是 ``@change`` —— **失焦就写库**，
                     写没写成功只有一条 toast 才知道；它看起来能改、其实是个
                     暗改入口。摆个会骗人的框，不如把值摆出来：要改就点
                     「编辑」，改的动作都在上面那张表单里明处发生。 -->
                <span v-if="row.summary_template">{{ row.summary_template }}</span>
                <span v-else class="muted">默认规则</span>
                <!-- **已保存的规则不再逐行给预览。**
                     预览是**写模板时**才需要的东西：模板长什么样，得当场看着
                     一行流水才知道。规则存下来之后，用途是在凭证上（那张凭证的
                     摘要是什么样子），一行一格地铺开预览只会把表格撑得又高又乱，
                     真正要盯的几行反而被淹了。
                     所以：**新增规则时预览一下**（上面那块），存完就干净了。 -->
              </template>
            </el-table-column>
            <el-table-column label="优先级" prop="priority" width="80" />
            <el-table-column label="启用" width="80">
              <template #default="{ row }">{{ row.active ? '是' : '否' }}</template>
            </el-table-column>
            <el-table-column label="操作" width="140">
              <template #default="{ row }">
                <!-- **编辑走上面那张表单**（2026-10-28）：表格只负责「看」，
                     改的动作有明确的入口 —— 点「编辑」把那条规则调进表单，
                     占位符、示例、预览都还在那儿。 -->
                <el-button link type="primary"
                           :disabled="!store.canWrite || savingRule || deletingRuleId !== null"
                           @click="startEditRule(row)">
                  编辑
                </el-button>
                <el-button link type="danger"
                           :loading="deletingRuleId === row.id"
                           :disabled="!store.canWrite || savingRule || deletingRuleId !== null"
                           @click="doDeleteRule(row)">
                  删除
                </el-button>
              </template>
            </el-table-column>
          </el-table>
        </el-card>
      </el-tab-pane>

      <!-- ============================================================ 流水明细 -->
      <el-tab-pane label="流水明细" name="rows">
        <el-card shadow="never">
          <template #header>
            <div class="section-head">
              <span>流水明细</span>
            </div>
          </template>
          <div class="flow-rows-toolbar">
            <el-select v-model="activeStatementId" placeholder="选择对账单" class="flow-select" @change="loadRows">
              <el-option
                v-for="s in visibleStatements"
                :key="s.id"
                :label="`${s.filename}（${s.period_start || '?'} ~ ${s.period_end || '?'}）`"
                :value="s.id"
              />
            </el-select>
            <el-button :disabled="!activeStatementId" :loading="loadingRows" @click="loadRows">
              <el-icon><Refresh /></el-icon>刷新流水
            </el-button>
            <el-button
              type="primary"
              :disabled="!store.canWrite || !canCommit(plan) || statementBusy"
              :loading="committing"
              @click="doCommit"
            >
              生成流水凭证
            </el-button>
            <span v-if="plan" class="muted">
              可生成 {{ plan.candidate_count }} 条
              <template v-if="plan.pending_count">，待确认科目 {{ plan.pending_count }} 条</template>
              <template v-if="plan.unknown_count">，待确认方向 {{ plan.unknown_count }} 条</template>
              <!-- **待复核要报个数**：那些行必须人来判（「是同一笔 / 不是同一笔」），
                   不能混进「可生成」里顺手记两遍。它们的状态与两颗判定按钮都在
                   展开块里 —— 表里行一多（或每页调到 200 行以上、默认只摊开
                   前 100 行），不报个数就等于把活藏起来了。 -->
              <template v-if="plan.review_count">，待复核 {{ plan.review_count }} 条</template>
            </span>
            <!-- **账上已有同一笔、只是记错了账户**：这几行要提醒用户，
                 否则用户根本不知道有笔钱记错了地方。
                 （这些行有对应分录、不在默认展开范围内，所以这里只报个数，
                 不再做「点我展开」的动作。） -->
            <el-tag
              v-if="reclassifyCount"
              type="warning"
              effect="plain"
            >
              账上已有对应分录 {{ reclassifyCount }} 行
            </el-tag>
          </div>

          <el-table
            :data="pageRows"
            v-loading="loadingRows"
            size="small"
            class="flow-rows-table"
            empty-text="先选一份对账单"
            row-key="id"
            :expand-row-keys="expandedRowIds"
            :row-class-name="fundRowClass"
            @expand-change="onExpandChange"
          >
            <!-- 「对账信息」：**往下展开**，不是往右加列。
                 早先那版是加 4 个列（方向/对方科目/状态/操作），列一多表格就被
                 撑宽 → 出现**左右滑动条**，而这张表在窄屏上本来就挤 —— 于是
                 用户得一边横拖一边看，改起来很难受。
                 改成展开行后**列数恒定**，表格宽度不变，横向永远不会溢出。

                 **默认展开的是「还有活要干的行」**（方向未定、对方科目待确认、
                 还没入账）；**已入账的、被发票占用的默认收起** —— 那些行的
                 对账信息看一眼就够了，全摊开反而把要处理的那几行淹了。
                 用户手动开过的行留着（用户开过就说明他在看）。

                 **不能用 ``:default-expand-all``**：它是「全展或全不展」，
                 没有「哪些行展」这一说。要按行控制就得用
                 ``row-key`` + ``:expand-row-keys``。

                 **展开箭头一直都在**：曾经前面还挂一个「对账信息」勾选开关，
                 不勾就没有箭头 —— 于是「不看对账信息的人」和「要改对账信息的人」
                 看到的是**两张不同的表**。用户原话：「去掉勾选对账信息的开关」。
                 现在只剩一个动作：点行首箭头，往下展开/收起。 -->
            <el-table-column type="expand" width="42">
              <template #default="{ row }">
                <!-- **这一段是「第几行」的身份**（2026-10-30 用户批注：
                     「展开的和没展开的，行与行之间的分隔不够明显，总是会出现
                     看错的情况」）。

                     展开块里全是方向/科目/状态，**看不出它属于哪一行** ——
                     两行都展开时两块长得一模一样，人就把上一行的东西
                     看成了下一行的。所以**每块都把自己的身份写在最上面**：
                     序号、日期、收支、金额 —— 一眼就知道这一块说的是哪一行。

                     这不是装饰：**「看错」的下场是往错的行上填科目**。 -->
                <div class="flow-extra">
                  <div class="flow-extra-head">
                    <span class="flow-extra-seq">#{{ row.seq }}</span>
                    <span class="flow-extra-when">{{ row.tx_date || '—' }}</span>
                    <span class="flow-extra-kind">
                      {{ row.direction === 'IN' ? '收入'
                        : row.direction === 'OUT' ? '支出' : '方向未定' }}
                    </span>
                    <span class="flow-extra-amt">{{ money(row.amount) }}</span>
                    <span class="flow-extra-sum">{{ row.summary || '—' }}</span>
                  </div>
                  <div class="flow-extra-items">
                    <div class="flow-extra-item">
                      <span class="flow-extra-label">方向</span>
                      <el-tag
                        v-if="row.direction !== 'UNKNOWN'"
                        size="small"
                        :type="row.direction === 'IN' ? 'success' : 'warning'"
                      >
                        {{ row.direction === 'IN' ? '收入' : '支出' }}
                      </el-tag>
                      <el-select
                        v-else
                        :model-value="row.direction"
                        size="small"
                        placeholder="指定方向"
                        class="flow-direction"
                        :loading="directionBusy.has(row.id)"
                        :disabled="!store.canWrite || statementStructureBusy || rowWriteBusy(row.id)"
                        @change="(v) => doSetDirection(row, v)"
                      >
                        <el-option label="收入" value="IN" />
                        <el-option label="支出" value="OUT" />
                      </el-select>
                    </div>
                    <div class="flow-extra-item">
                      <span class="flow-extra-label">对方科目</span>
                      <div v-if="row.plan_subjects?.length" class="flow-plan">
                        <!-- **key 用序号，不用科目 id** —— 同一个科目在一行里可以
                             出现多次（2026-10-29 起不再限制），用科目 id 当 key
                             会撞车（Vue 会报重复 key，渲染也会错位）。 -->
                        <el-tag
                          v-for="(item, index) in row.plan_subjects"
                          :key="index"
                          size="small"
                          type="info"
                          effect="plain"
                          class="flow-plan-tag"
                        >
                          {{ planSubjectText(item) }}
                        </el-tag>
                      </div>
                      <span v-else class="muted small">待确认</span>
                      <!-- **已入账的对方科目由凭证定死** —— 所以那颗按钮是灰的。
                           这句话不再摆在界面上（2026-10-28 用户要求去掉）：
                           一行行都挂着一句警告，看着像出了事，其实只是
                           「这一行已经制过证了」。 -->
                      <el-button
                        link
                        type="primary"
                        size="small"
                        :disabled="!canEditPlanSubject(row) || statementStructureBusy || rowWriteBusy(row.id)"
                        @click="openPlan(row)"
                      >
                        {{ row.plan_subjects?.length ? '调整' : '指定' }}
                      </el-button>
                    </div>
                    <div class="flow-extra-item">
                      <span class="flow-extra-label">状态</span>
                      <el-tag size="small" :type="stateType(row.voucher_state)">
                        {{ stateText(row.voucher_state) }}
                      </el-tag>
                      <el-button
                        v-if="row.reclassify_candidates?.length"
                        link
                        type="warning"
                        size="small"
                        :disabled="!store.canWrite || statementStructureBusy || rowWriteBusy(row.id)"
                        @click="openReclassify(row)"
                      >
                        可改科目
                      </el-button>
                    </div>
                    <!-- **待复核**（2026-10-29 加）：账上有同一笔，但日期对不上。
                         要用户判「是同一笔」还是「不是同一笔」——
                         机器替人认定的话，认错就是钱记两遍。
                         **这一行不在可制证清单里**，所以也不会被
                         「生成流水凭证」顺手记一遍。 -->
                    <div v-if="row.voucher_state === 'REVIEW'" class="flow-review">
                      <div class="flow-warn small">
                        ⚠ {{ reviewCandidateText(row) }} —— 请确认是不是同一笔。
                      </div>
                      <div class="flow-review-actions">
                        <el-button
                          link
                          type="primary"
                          size="small"
                          :disabled="!store.canWrite || statementStructureBusy || rowWriteBusy(row.id)"
                          @click="doConfirmReview(row)"
                        >
                          是同一笔，标为已入账
                        </el-button>
                        <el-button
                          link
                          type="warning"
                          size="small"
                          :disabled="!store.canWrite || statementStructureBusy || rowWriteBusy(row.id)"
                          @click="doDismissReview(row)"
                        >
                          不是同一笔
                        </el-button>
                      </div>
                    </div>
                    <div class="flow-extra-item">
                      <span class="flow-extra-label">操作</span>
                      <el-button
                        link
                        type="danger"
                        :disabled="!store.canWrite || statementStructureBusy || !canToggleIgnore(row) || rowWriteBusy(row.id)"
                        @click="doIgnore(row)"
                      >
                        {{ row.status === 'IGNORED' ? '恢复' : '忽略' }}
                      </el-button>
                    </div>
                  </div>
                </div>
              </template>
            </el-table-column>

            <!-- 默认列：只有对账单上解析出来的那些 -->
            <el-table-column label="#" width="46" prop="seq" />
            <el-table-column label="日期" width="96">
              <template #default="{ row }">{{ row.tx_date || '—' }}</template>
            </el-table-column>
            <el-table-column label="摘要" min-width="150" show-overflow-tooltip>
              <template #default="{ row }">{{ row.summary || '—' }}</template>
            </el-table-column>
            <el-table-column label="用途" min-width="120" show-overflow-tooltip>
              <template #default="{ row }">{{ row.purpose || '—' }}</template>
            </el-table-column>
            <el-table-column label="对方户名" min-width="130" show-overflow-tooltip>
              <template #default="{ row }">{{ row.counterparty_name || '—' }}</template>
            </el-table-column>
            <el-table-column label="收入" width="104" align="right">
              <template #default="{ row }">
                <span v-if="row.direction === 'IN'">{{ money(row.amount) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="支出" width="104" align="right">
              <template #default="{ row }">
                <span v-if="row.direction === 'OUT'">{{ money(row.amount) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="余额" width="104" align="right">
              <template #default="{ row }">{{ money(row.balance) }}</template>
            </el-table-column>
          </el-table>

          <!-- **分页**（2026-11-18）：这张表没有虚拟滚动，一次渲染几千行会把
               浏览器主线程占死（整窗点不动）。一次摆一页，「共 N 条」把
               总量说清楚 —— 没有把行藏起来。 -->
          <div class="flow-rows-pager no-print">
            <el-pagination
              layout="total, sizes, prev, pager, next"
              :total="rows.length"
              :page-sizes="ROW_PAGE_SIZES"
              v-model:current-page="rowPage"
              v-model:page-size="rowPageSize"
            />
          </div>
        </el-card>
      </el-tab-pane>

      <!-- ========================================================== 存疑凭证 -->
      <!-- 流水对账的**另一半**。

           流水明细页那条路：「对账单上有、账上没有」→ 生成凭证。
           这一页这条路：「账上有、对账单上没有」→ 那是**错账** ——
           钱记在了不该记的地方，或者根本不该记。

           **按对账单分组**：一份对账单 = 一个账户 + 一段期间，
           期间就是判定的那把尺子 —— 离开它就说不清「这一笔凭什么可疑」。
           -->
      <el-tab-pane label="存疑凭证" name="suspicious">
        <el-card shadow="never" v-loading="loadingSuspicious">
          <template #header>
            <div class="section-head">
              <span>存疑凭证</span>
              <span class="muted">
                账上有、对账单里找不到对应流水的那些凭证 —— 多半是账户或金额记错了
              </span>
            </div>
          </template>

          <div class="flow-suspicious-summary muted small">
            <template v-if="suspiciousTotal">
              共 <b>{{ suspiciousTotal }}</b> 张存疑凭证。
            </template>
            <template v-else>
              {{ suspiciousNoCountText }}
            </template>
            <!-- **邻期的分录不判定，但要说个数** —— 用户看得见「那几个月还有
                 几笔没说法」，而不是以为它们不存在。 -->
            <span v-if="suspiciousNearCount">
              另有 {{ suspiciousNearCount }} 条邻期分录未判定（那几个月还没有对账单）。
            </span>
            <span v-if="suspiciousInternalCount">
              另有 {{ suspiciousInternalCount }} 张内部转账（钱在自家账户之间挪，不算错账）。
            </span>
          </div>

          <!-- **空态用插槽**：文案是**动态**的（「这个期间没有」与
               「压根没有对账单」两句话），写死成字符串就说不了第一种。 -->
          <el-empty
            v-if="!suspiciousRows.length"
            :description="suspiciousEmptyText"
          >
            <!-- **别的期间还有**：不是没有存疑凭证，是不在这个月 ——
                 不说清楚、又不给条路，用户只会以为功能坏了。 -->
            <div v-if="suspiciousOtherPeriods.length" class="flow-empty-other">
              <span class="muted small">别的期间还有：</span>
              <el-button
                v-for="p in suspiciousOtherPeriods"
                :key="`${p.year}-${p.month}`"
                link
                type="primary"
                size="small"
                @click="jumpToPeriod(p)"
              >
                {{ p.label }}（{{ p.count }} 张）
              </el-button>
            </div>
          </el-empty>
          <el-table
            v-else
            :data="suspiciousRows"
            class="flow-suspicious-table"
            size="small"
          >
            <el-table-column label="凭证号" width="100">
              <template #default="{ row }">{{ row.voucher_no }}</template>
            </el-table-column>
            <el-table-column label="日期" width="105">
              <template #default="{ row }">{{ row.voucher_date }}</template>
            </el-table-column>
            <el-table-column label="摘要" min-width="150" show-overflow-tooltip>
              <template #default="{ row }">{{ row.summary || '—' }}</template>
            </el-table-column>
            <el-table-column label="金额" width="130" align="right">
              <template #default="{ row }">{{ money(row.amount) }}</template>
            </el-table-column>
            <el-table-column label="为什么可疑" min-width="260">
              <template #default="{ row }">
                <!-- **只说结论**（2026-10-28 用户定的口径）：按金额没匹配到
                     就是存疑，一句话说清「对账单里没找到这笔流水」就行。
                     不要拿「前后有一笔流水、金额对不上」那种近似解释去替换它 ——
                     读起来像「差一点就匹配上了」，会让人以为只是日期差了几天，
                     于是去改日期而不是改金额。 -->
                <div>{{ row.reason }}</div>
                <!-- **账户与期间**：原来那列（「对账单」）去掉了，但「这笔钱
                     记在哪个账户、属于哪份对账单」是判断存疑的前提 ——
                     挪到这一格里，不占一列，也丢不了信息。
                     **账户一行、期间一行**（2026-10-28 用户批注）：挤在一行
                     时这一格会自己折行，读起来「账户…· 期间」黏在一起。 -->
                <div class="muted small">
                  {{ row.account_code }} {{ row.account_name }}
                </div>
                <div class="muted small">{{ row.period_text }}</div>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="150">
              <template #default="{ row }">
                <el-button link type="primary" size="small" @click="openVoucher(row.voucher_id)">
                  修改凭证
                </el-button>
              </template>
            </el-table-column>
          </el-table>
        </el-card>
      </el-tab-pane>
    </el-tabs>

    <!-- ======================================================== 资金线导出 -->
    <el-dialog v-model="exportDialog.open" title="导出资金线" width="560px"
               :close-on-click-modal="!exportDialog.exporting"
               :close-on-press-escape="!exportDialog.exporting"
               :show-close="!exportDialog.exporting">
      <el-form label-width="88px">
        <el-form-item label="银行账户">
          <el-select
            v-model="exportDialog.account_subject_id"
            :disabled="exportDialog.exporting"
            filterable clearable :persistent="false"
            placeholder="选择 1002 末级账户"
            class="flow-export-account"
          >
            <el-option
              v-for="s in leafCashSubjects"
              :key="s.id"
              :label="subjectLabel(s)"
              :value="s.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="日期范围">
          <el-date-picker
            v-model="exportDialog.range"
            :disabled="exportDialog.exporting"
            type="daterange"
            value-format="YYYY-MM-DD"
            range-separator="至"
            start-placeholder="全部已上传"
            end-placeholder="全部已上传"
            class="flow-export-range"
          />
        </el-form-item>
      </el-form>
      <div class="muted small">
        导出「资金流水」一张表；明细不预写匹配结论。
        日期留空表示该账户全部已上传对账单。
      </div>
      <template #footer>
        <el-button :disabled="exportDialog.exporting" @click="exportDialog.open = false">取消</el-button>
        <el-button
          type="primary"
          :disabled="!exportDialog.account_subject_id || exportDialog.exporting"
          :loading="exportDialog.exporting"
          @click="doExportFundLine"
        >
          导出 Excel
        </el-button>
      </template>
    </el-dialog>

    <!-- ======================================================== 对方科目 -->
    <el-dialog v-model="planDialog.open" title="对方科目" width="640px"
               :close-on-click-modal="!savingPlan" :close-on-press-escape="!savingPlan"
               :show-close="!savingPlan">
      <div class="muted small">
        一笔流水可能对应好几个科目（房租 + 押金、货款 + 运费）。
        各个科目的金额加起来要等于流水金额
        <strong>{{ money(planDialog.row?.amount) }}</strong>，否则凭证会不平衡。
        <br />
        <strong>每个科目的凭证摘要各写各的</strong>：框里那句是
        <strong>按规则算出来的</strong>（规则级模板 → 内置口径），
        改了就用你写的；没改就还是它。留空 = 交回规则去算。
      </div>
      <div v-for="(item, index) in planDialog.items" :key="index" class="flow-plan-row">
        <div class="flow-plan-line">
          <el-select
            v-model="item.subject_id"
            filterable clearable :persistent="false"
            :disabled="savingPlan"
            placeholder="选科目"
            class="flow-plan-select"
            @change="onPlanSubjectChange(item)"
          >
            <el-option
              v-for="s in subjects"
              :key="s.id"
              :label="subjectLabel(s)"
              :value="s.id"
            />
          </el-select>
          <el-input-number
            v-model="item.amount"
            :disabled="savingPlan"
            :min="0"
            :step="100"
            :precision="2"
            :controls="false"
            class="flow-plan-amount"
          />
          <el-button link type="danger" :disabled="savingPlan"
                     @click="removePlanItem(index)">删</el-button>
        </div>
        <!-- **摘要跟着这个科目走** —— 不是整张凭证一句。
             一笔拆成「业务招待费 + 房屋租赁费」时，这两个科目该写的话
             本来就不一样（「招待客户」「办公室房租」），一句话管不住。 -->
        <div class="flow-plan-summary">
          <span class="flow-extra-label">凭证摘要</span>
          <el-input
            v-model="item.summary"
            :disabled="savingPlan"
            placeholder="留空 = 按规则/模板自动生成"
            clearable
            @input="item.summaryTouched = true"
            @clear="item.summaryTouched = true"
          />
          <el-tag
            v-if="item.summary && item.summary !== item.defaultSummary"
            size="small"
            type="warning"
            effect="plain"
          >
            人工
          </el-tag>
        </div>
      </div>
      <el-button link type="primary" :disabled="savingPlan"
                 @click="addPlanItem">+ 再加一个科目</el-button>
      <div class="flow-plan-total" :class="planTotalOk ? 'is-ok' : 'is-bad'">
        合计 {{ planTotalText }} / 流水金额 {{ money(planDialog.row?.amount) }}
        <span v-if="!planTotalOk"> —— 差 {{ planTotalDiffText }}</span>
      </div>
      <template #footer>
        <el-button :disabled="savingPlan" @click="planDialog.open = false">取消</el-button>
        <el-button
          type="primary"
          :disabled="!planTotalOk || savingPlan"
          :loading="savingPlan"
          @click="savePlan"
        >
          保存
        </el-button>
      </template>
    </el-dialog>

    <!-- ======================================================== 改科目 -->
    <el-dialog v-model="reclassifyDialog.open" title="账上已有同一笔分录" width="640px"
               :close-on-click-modal="!reclassifying"
               :close-on-press-escape="!reclassifying" :show-close="!reclassifying">
      <div class="muted small">
        账上已经有一笔记在别的账户上的分录，可能就是这一笔钱。
        确认后把它的**账户那一侧**改成这个账户（{{ accountLabel }}），
        对方侧不动 —— 对方侧该记成什么科目，流水这一侧判不出来。
        <br />
        日期差得比较远的（跨月入账是常事）会标出来，**确认是不是同一笔**再改。
      </div>
      <div
        v-for="item in reclassifyDialog.row?.reclassify_candidates || []"
        :key="item.entry_id"
        class="flow-reclassify-item"
      >
        <div class="flow-reclassify-text">
          <div>{{ reclassifyCandidateText(item) }}</div>
          <div class="muted small">
            {{ item.summary || '（无摘要）' }} · 凭证日期 {{ item.voucher_date }}
          </div>
          <div v-if="isCrossPeriod(item)" class="flow-warn small">
            ⚠ {{ reclassifyCrossPeriodText(item) }}
          </div>
          <div v-if="item.block_reason" class="flow-warn small">{{ item.block_reason }}</div>
        </div>
        <el-button
          type="primary"
          size="small"
          :disabled="!item.changeable || !store.canWrite || reclassifying"
          :loading="reclassifying"
          @click="doReclassify(item)"
        >
          改成 {{ accountLabel }}
        </el-button>
      </div>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Check, Download, Refresh, Upload } from '@element-plus/icons-vue'
import * as api from '@/api/bankstatement'
import * as subjectApi from '@/api/subject'
import { downloadFile } from '@/api/print'
import { useLatestLoad } from '@/composables/useLatestLoad'
import { reportNumber } from '@/utils/format'
import {
  FIELD_OPTIONS, canCommit, canEditPlanSubject, canToggleIgnore, defaultExpandedRowIds,
  diffClass,
  fieldLabel,
  isCrossPeriod, planSubjectCents, planSubjectSummary,
  planSubjectText, planTotalDiff, planTotalMatches, reclassifyCandidateText,
  reclassifyCrossPeriodConfirm, reclassifyCrossPeriodText, reclassifyRowCount,
  fundLineExportParams, fundLineIssueCounts as countFundLineIssues,
  fundLineIssueRows,
  renderSummary, settlementSourceText, settlementSourceType,
  bankAccountSubjects,
  statementsInPeriod, statementsOtherPeriods,
  suspiciousCounts, suspiciousOtherPeriods as suspiciousOtherPeriodsOf,
  suspiciousNoCountText as suspiciousNoCountTextOf,
  suspiciousRows as suspiciousRowsOf,
  reviewCandidateText, reviewDismissConfirm, reviewVoucherLabel,
  toColumnMapping, unknownTemplateFields, voucherStateText, voucherStateType,
  summaryTemplateValuesText,
  SUMMARY_TEMPLATE_EXAMPLES, SUMMARY_TEMPLATE_FIELDS,
} from './flow_state'
import { useSessionStore } from '@/stores/session'

const store = useSessionStore()
const router = useRouter()
const route = useRoute()
let alive = true

onBeforeUnmount(() => {
  alive = false
})

/** 这一页的四个页签（合法值）。 */
const TAB_NAMES = ['statements', 'rows', 'rules', 'suspicious']

/**
 * **当前页签：记在路由的 query 里**（`?tab=suspicious`）。
 *
 * **为什么不能只记在组件里**（2026-10-28 用户批注）：
 * 「存疑凭证」那页每行给一条路 ——「修改凭证」跳到凭证页去改。改完回到
 * 流水对账，**页签又回到默认的「对账单」** —— 要改十几张就得来回切十几次。
 *
 * 组件里的变量救不了这个：跳走时组件被卸载，变量没了。
 * **query 还在地址栏里** —— 浏览器后退、从侧栏重新点进来、刷新页面，
 * 全都回到你刚才那一页。侧栏那个页签条目也带着这个 query
 * （`stores/tabs.js` 记的是带 query 的 `full`），所以从侧栏点回来也一样。
 *
 * **不认识的页签名一律回落到「对账单」** —— 地址栏是人能改的，
 * 塞个 `?tab=abc` 不该把页面弄成空白。
 */
const tab = ref(initialTab())

function initialTab() {
  const raw = route?.query?.tab
  const name = Array.isArray(raw) ? raw[0] : raw
  return TAB_NAMES.includes(name) ? name : 'statements'
}

/** 把当前页签写进地址栏。 */
function rememberTab(name) {
  if (route.query.tab === name) return
  router.replace({ query: { ...route.query, tab: name } })
}

const statements = ref([])
//: 共享卡上已有的对账单（**只引用、只读**）。A 账套传过一次，B 账套这一页
//: 就看得见，不需要再传第二遍 —— 清单由后端按「本账在用的卡」拼出来。
const sharedStatements = ref([])
const subjects = ref([])
const fundIssues = ref({ accounts: [], total: 0, broken_total: 0 })
const fundIssuesOpen = ref(true)
const highlightRowId = ref(null)
const rules = ref([])

/** 账套下的**全部**规则（不受「只看这张卡」影响）。 */
const allRules = ref([])
const profiles = ref([])
const rows = ref([])
const plan = ref(null)
const current = ref(null)
const activeStatementId = ref(null)

/**
 * 流水明细表**分页**。
 *
 * **为什么要分页**（2026-11-18 用户报：exe 端偶发卡住，整个窗口点不动，
 * 只有 Ctrl+Shift+R 强制刷新才恢复）：这张表**没有虚拟滚动** ——
 * el-table 会把每一行都渲染成真实的 DOM 节点。一份刚导入的对账单
 * 可能几千行，而「还有活要干的行」默认是摊开的（每摊开一行就是几十个
 * 节点：方向下拉、对方科目、状态、按钮）。全渲染出来就是几十万个节点，
 * **浏览器主线程被占死** —— 表现就是整窗点不动。
 *
 * 所以表里**一次只摆一页**：默认 100 行，最多 500 行。
 * **分页器上写着「共 N 条」** —— 没有把行藏起来，翻页就能看完。
 *
 * 是**前端分页**：数据本来就整份拉回来了（``api.listRows`` 一次给全），
 * 这里只是不让浏览器一次渲染那么多。
 */
const rowPage = ref(1)
const rowPageSize = ref(100)
const ROW_PAGE_SIZES = [50, 100, 200, 500]

/** 这一页要渲染的那些行。 */
const pageRows = computed(() => {
  const start = (rowPage.value - 1) * rowPageSize.value
  return rows.value.slice(start, start + rowPageSize.value)
})

/** 行数变少时（生成凭证后）也别停在不存在的页码上。 */
watch(() => rows.value.length, (n) => {
  const maxPage = Math.max(1, Math.ceil(n / rowPageSize.value))
  if (rowPage.value > maxPage) rowPage.value = maxPage
})

/**
 * **当前期间里的那些对账单**（2026-10-28 用户批注：「根据这里选中的期间，
 * 来显示对账单」）。
 *
 * 顶栏的年 + 月就是这一页的筛选条件 —— 别处的页面（凭证、账簿）都跟着
 * 顶栏走，流水对账不能例外：顶着「2026 年 2 月」却满屏 9 月的对账单，
 * 用户会以为自己看错了地方。
 *
 * 期间没定下来（`currentPeriod` 还没有）时**不过滤** —— 那不是「这个月
 * 没有对账单」，那是「还不知道要看哪个月」。
 */
const visibleStatements = computed(() => statementsInPeriod(
  statements.value,
  store.currentPeriod?.year,
  store.currentPeriod?.month,
))

/** 共享卡上的对账单：同样只显示当前期间的那些。 */
const visibleSharedStatements = computed(() => statementsInPeriod(
  sharedStatements.value,
  store.currentPeriod?.year,
  store.currentPeriod?.month,
))

/**
 * 空态文案要分两种：**一个对账单都没有**（还没上传过）与
 * **有但都不在这个期间**（顶栏选的是别的月）—— 后者说「还没上传过」
 * 会让用户以为东西丢了。
 *
 * 后面那个**要把期间写出来**：用户顶栏停在 2 月、账上只有 9 月的对账单，
 * 页面空着 —— 不说清楚是哪个期间，用户只会以为功能坏了。
 */
const statementsEmptyText = computed(() => {
  if (!statements.value.length) return '还没有上传过对账单'
  const year = store.currentPeriod?.year
  const month = store.currentPeriod?.month
  return year && month
    ? `${year} 年 ${month} 月还没有对账单`
    : '这个期间还没有对账单'
})

/**
 * **别的期间还有哪些对账单** —— 空态里给一条路，别让用户以为东西丢了。
 */
const otherPeriods = computed(() => statementsOtherPeriods(
  statements.value,
  store.currentPeriod?.year,
  store.currentPeriod?.month,
))

/**
 * **存疑凭证**：账上有、对账单里找不到对应流水的那些凭证。
 *
 * **懒加载**：它要扫一遍账上所有银行账户分录，而用户未必会去看它
 * （大多数时候根本没有存疑凭证）—— 每次进来都查一遍是白查。
 */
const suspicious = ref(null)

/** 存疑凭证是懒加载的 —— 加载完之前不许说「没有存疑凭证」（那是句假话）。 */
const {
  loading: loadingSuspicious,
  run: runSuspiciousLoad,
  isStale: isSuspiciousStale,
} = useLatestLoad('bank/suspicious')

const {
  loading,
  run: runAllLoad,
  isStale: isAllLoadStale,
} = useLatestLoad('bank/all')
/** 只认最新一趟：连点两份对账单时，先发后到的旧清单/旧流水不许写回（F61）。 */
const rowsLoad = useLatestLoad('bank/rows')
const planLoad = useLatestLoad('bank/plan')
// **模板里的 loading 必须是顶层 ref**（2026-11-09 修）。
//
// `rowsLoad.loading` 是「普通对象里的 Ref」—— Vue 在模板里**只解包顶层
// 绑定**的 ref，嵌在普通对象里的不解包。于是传进 `:loading` / `v-loading`
// 的不是布尔值而是那个 Ref 对象，**永远为真**：表格的加载遮罩撤不掉、
// 「刷新流水」按钮永远转圈（还是 disabled，点不动）。数据其实早就到了，
// 用户看着的却是一张永远在加载的表。
//
// 全站其余页面都是解构用的（`const { loading, run, isStale } = useLatestLoad(...)`），
// 这一页原来写成对象再取 `.loading` —— 全站独一份，也是唯一的破口。
const loadingRows = rowsLoad.loading
const uploading = ref(false)
const downloadingStatementId = ref(null)
const reparsing = ref(false)
const deletingStatementId = ref(null)
const committing = ref(false)
const savingRule = ref(false)
const deletingRuleId = ref(null)
const savingProfile = ref(false)
const deletingProfileId = ref(null)
/** 正在指定方向的流水行，防止同一行连续选择造成两笔请求乱序覆盖。 */
const directionBusy = ref(new Set())
const savingPlan = ref(false)
const reclassifying = ref(false)
/** 正在人工判断的行，忽略与两种复核结论共用，避免同一行互相覆盖。 */
const rowDecisionBusy = ref(new Set())
const statementStructureBusy = computed(() => (
  committing.value || uploading.value || reparsing.value || deletingStatementId.value !== null
  || savingProfile.value
  || deletingProfileId.value !== null
))
const statementBusy = computed(() => (
  statementStructureBusy.value
  || directionBusy.value.size > 0
  || rowDecisionBusy.value.size > 0
  || savingPlan.value
  || reclassifying.value
))
const pickedFile = ref(null)
const diagPanels = ref([])
const manualMapping = reactive({})

/**
 * 「对账信息」栏：**往下展开**（不是往右加列）。
 *
 * 方向、对方科目、状态这三样是**对账时每行都要看**的东西 —— 让用户一格格点
 * 行首箭头才看得见，等于把主要工作藏起来了。所以默认摊开；嫌占地方就用
 * 行首箭头收起。表格本身仍然只显示对账单上解析出来的内容（日期、摘要、
 * 用途、对方户名、收入、支出、余额）作为行首那一条。
 *
 * **为什么不加列**：加了列表格就被撑宽，窄屏上会冒出**左右滑动条** ——
 * 一边横拖一边看，账对起来很难受。改成展开行后列数恒定，横向不会溢出。
 *
 * **没有开关**：展开箭头一直都在（曾经过来是「勾上『对账信息』才出现箭头」，
 * 那样「不看对账信息的人」和「要改对账信息的人」看到的是两张不同的表）。
 * 现在只剩一个动作：点行首箭头，往下展开/收起。
 *
 * **默认摊开的是「还有活要干的行」**（见
 * :func:`flow_state.defaultExpandedRowIds`）：已入账的、被发票占用的
 * 默认收起 —— 那些行的对账信息看一眼就够，全摊开反而把要处理的那几行淹了。
 */

/**
 * **用户手动开过 / 关过的行**（行 id → true / false）。
 *
 * **为什么单独记一份**：``:expand-row-keys`` 一变，el-table 会把展开状态
 * **整个换成**那批 key（``setExpandRowKeys`` 是赋值，不是合并）。而数据每
 * 换一次（刷新流水、忽略一行、生成凭证）那个数组都会重算 —— 不记这一份，
 * 用户刚点开的行就被弹回去了。
 *
 * 记的是**用户的意愿**，不是「当前状态」：开了记 true，关了记 false。
 * 没记过的行按默认来（还有活 → 摊开；已办完 → 收起）。
 */
const rowExpandOverrides = ref(new Map())

/**
 * 换了对账单就回到第一页（不然会停在一个不存在的页码上）。
 *
 * 连带清掉「用户手动开过/关过」的记录：上一份对账单的行 id 跟这一份的
 * 不一样 —— 留着只是白占地方。
 */
watch(activeStatementId, () => {
  rowPage.value = 1
  rowExpandOverrides.value = new Map()
})

/**
 * 当前要展开的行 id —— 绑到 el-table 的 ``:expand-row-keys``。
 *
 * **判据与用户意愿都算进去**：默认摊开的是「还有活要干的行」，用户手动
 * 开过/关过的以用户为准。
 *
 * **只看当前这一页**（``pageRows``）：表里一次只摆一页，展开的也就只能是
 * 这一页里的那些行。
 */
const expandedRowIds = computed(() => {
  const base = new Set(defaultExpandedRowIds(pageRows.value))
  const overrides = rowExpandOverrides.value
  const out = []
  for (const row of pageRows.value) {
    const override = overrides.get(row.id)
    const expanded = override !== undefined ? override : base.has(row.id)
    if (expanded) out.push(row.id)
  }
  return out
})

/**
 * 用户点了行首箭头。
 *
 * **只记用户的动作，不改展开数组本身** —— 展开数组一变，el-table 就把
 * 状态整个换掉，那正是我们要避开的事。
 *
 * @param {object} row 被点的那一行
 * @param {Array} expandedRows 现在展开着的行
 */
function onExpandChange(row, expandedRows) {
  if (!row || row.id === undefined || row.id === null) return
  const isOpen = (expandedRows || []).some((item) => item && item.id === row.id)
  const next = new Map(rowExpandOverrides.value)
  next.set(row.id, isOpen)
  rowExpandOverrides.value = next
}

/** 对方科目编辑弹窗。 */
const planDialog = reactive({
  open: false,
  row: null,
  /**
   * 每一个对方科目一行：`subject_id` + `amount` + **它自己的摘要**。
   *
   * 摘要挂在**每一项**上，不是整个弹窗一个 —— 凭证上每条分录的摘要本来
   * 就是各自独立的字段（见 ``flow_state.planSubjectSummary``）。
   */
  items: [],
})
/** 改科目弹窗。 */
const reclassifyDialog = reactive({ open: false, row: null })

const uploadForm = reactive({ account_subject_id: null })
const exportDialog = reactive({
  open: false,
  account_subject_id: null,
  range: null,
  exporting: false,
})
const ruleForm = reactive({
  account_subject_code: '', match_field: 'SUMMARY', keyword: '',
  subject_id: null, priority: 0, active: true, summary_template: '',
})

/** 表格上「只看这张卡」的筛选。空 = 全部卡都看。 */
const ruleFilterAccount = ref('')

/** 按「只看这张卡」筛一遍 —— 表格摆的是它。 */
function applyRuleFilter() {
  const list = allRules.value || []
  rules.value = ruleFilterAccount.value
    ? list.filter((r) => r.account_subject_code === ruleFilterAccount.value)
    : list
}

watch(ruleFilterAccount, () => {
  applyRuleFilter()
})

/**
 * **正在编辑的规则**（空 = 新增模式）。
 *
 * **为什么编辑要走这张表单，而不是在表格里摆个输入框**（2026-10-28 用户批注：
 * 「又不能改，不要用输入框，不然还以为能在这里输入内容呢」）：
 * 那个行内输入框绑的是 ``@change`` —— **失焦就写库**，而且写没写成功
 * 只有一条 toast 才知道；它看起来能改、其实是个暗改入口。摆个纯文本 +
 * 「编辑」按钮之后，改的动作都在明处：占位符、示例、预览都还在。
 */
const editingRuleId = ref(null)
/** 编辑中那条规则的关键词（提示语里要写出来，让人知道在改哪一条）。 */
const editingRuleKeyword = ref('')

/** 表单清空成「新增」的样子。 */
function resetRuleForm() {
  ruleForm.account_subject_code = ''
  ruleForm.match_field = 'SUMMARY'
  ruleForm.keyword = ''
  ruleForm.subject_id = null
  ruleForm.priority = 0
  ruleForm.active = true
  ruleForm.summary_template = ''
}

/**
 * 开始改一条规则：把上面那张表单调成**编辑态**。
 *
 * **要点是把表单滚到看得见的地方** —— 点了「编辑」却看不到表单，
 * 等于没反应。
 */
function startEditRule(row) {
  editingRuleId.value = row.id
  editingRuleKeyword.value = row.keyword
  ruleForm.account_subject_code = row.account_subject_code || ''
  ruleForm.match_field = row.match_field
  ruleForm.keyword = row.keyword
  ruleForm.subject_id = row.subject_id
  ruleForm.priority = row.priority
  ruleForm.summary_template = row.summary_template || ''
  const form = document.querySelector('.flow-rule-form')
  if (form?.scrollIntoView) form.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

/** 放弃修改，回到「新增」模式。 */
function cancelEditRule() {
  editingRuleId.value = null
  editingRuleKeyword.value = ''
  resetRuleForm()
}

/**
 * 把占位符插到模板里（接到末尾）。
 *
 * **为什么做成能点的**：占位符是中文的（「{对方户名}」），手打既慢又容易打错，
 * 而「看不懂」正是这个功能最大的问题 —— 能点一下就有的东西，不该让人背。
 *
 * **只有规则级模板了**（2026-10-28 账套级模板下线）—— 所以不必再问
 * 「插到哪一份」。
 */
function insertPlaceholder(current, field) {
  ruleForm.summary_template = `${current || ''}{${field}}`
}

/**
 * 预览拿哪一行流水渲染：**当前这份对账单的第一行**。
 *
 * 预览的作用是让人**看懂模板怎么拼**，不是预告「这条流水最后会生成什么摘要」
 * —— 那个得等真的制了凭证才说得准。
 */
const previewRow = computed(() => rows.value[0] || null)

/** 预览那句说明：**要说清楚拿哪一行渲染的**，否则用户会以为那就是结果。 */
const previewLabel = computed(() => {
  const row = previewRow.value
  if (!row) return '先选一份对账单，下面的预览才有内容'
  return `预览（用第 ${row.seq} 行流水演示模板效果）：`
})

/** 新增规则里那个模板的预览。 */
const rulePreviewText = computed(
  () => renderSummary(ruleForm.summary_template, previewRow.value))

/**
 * 预览那一行的**各个字段的值**。
 *
 * 只给渲染结果是不够的：模板渲染为空时后端会退回内置口径（用途优先、摘要
 * 兜底），预览显示的也就是内置口径那个结果 —— 只看结果，用户会把「摘要」
 * 误当成「用途」。把字段值摆出来，一眼就看得明白。
 */
const previewValuesText = computed(
  () => (previewRow.value ? summaryTemplateValuesText(previewRow.value) : ''))

const subjectLabel = (s) => `${s.code} ${s.name}${s.active === false ? '（停用）' : ''}`

/**
 * **可绑定的账户**：只有 1002 银行存款（含它的明细科目）。
 *
 * **与后端同一个判据**（`backend/app/bankstatement/caliber.py`）：
 * 1001 库存现金（抽屉里的现金）与 1012 其他货币资金（支付宝/微信的备付金）
 * 都不是银行账户 —— 网银导出的对账单对不上它们。后端也按同一份口径拒，
 * 两边各判一次的话，迟早出现「界面选不了、接口却收下」。
 */
const cashSubjects = computed(() => bankAccountSubjects(subjects.value)
  .filter((s) => s.active !== false))
const leafCashSubjects = computed(() => bankAccountSubjects(subjects.value)
  .filter((s) => s.is_leaf))
const fundIssueRows = computed(() => fundLineIssueRows(fundIssues.value))
const fundIssueCounts = computed(() => countFundLineIssues(fundIssueRows.value))

const canUpload = computed(() => !!pickedFile.value && !!uploadForm.account_subject_id)

/** 有多少行「账上可能已有同一笔、只是记错了账户」。 */
const reclassifyCount = computed(() => reclassifyRowCount(rows.value))

const FUND_ISSUE_LABELS = {
  BALANCE_GAP: '余额断点',
  OPENING_MISMATCH: '期初不符',
  CLOSING_MISMATCH: '期末不符',
  BOUNDARY_GAP: '跨文件余额断点',
  MISSING_BALANCE: '缺余额',
  INCOMPLETE_ROW: '流水不完整',
  AMBIGUOUS_OVERLAP: '重复待判',
  AMBIGUOUS_ORDER: '顺序待判',
  ACCOUNT_CONFLICT: '账号冲突',
  PARSE_INCOMPLETE: '解析不全',
  SOURCE_CONFLICT: '来源冲突',
}
const fundIssueKindText = (kind) => FUND_ISSUE_LABELS[kind] || kind

function fundRowClass({ row }) {
  return row?.id === highlightRowId.value ? 'fund-line-issue-row' : ''
}

async function openFundIssue(issue) {
  if (!alive || !issue?.statement_id) return
  const statement = statements.value.find((s) => s.id === issue.statement_id)
  if (!statement) {
    ElMessage.warning('这条异常对应的对账单已不在当前列表里')
    return
  }
  if (!visibleStatements.value.some((s) => s.id === statement.id)) {
    await switchToStatementPeriod(statement)
    if (!alive) return
  }
  highlightRowId.value = issue.row_id
  await openRows(statement)
  if (!alive) return
  // **翻到那一行所在的那一页**（2026-11-18 加了分页之后）：不然高亮的那行
  // 在别的页上，用户点了看着像「没反应」。
  //
  // shortcut: 只解决「同一期间内」的这一跳。跨期间时 switchToStatementPeriod
  // 会改期，而 MainLayout 的 viewKey 含 periodId —— 整页重挂，这一跳和高亮
  // 都落在被丢弃的旧实例上（那个老毛病本来就有）。等要治它时，把「要定位
  // 哪一行」存进路由或仓库里，跨重挂传过去。
  const index = rows.value.findIndex((r) => r.id === issue.row_id)
  if (index >= 0) rowPage.value = Math.floor(index / rowPageSize.value) + 1
  await nextTick()
}

function openExportDialog() {
  if (exportDialog.exporting) return
  const activeId = activeStatement.value?.account_subject_id
  exportDialog.account_subject_id = leafCashSubjects.value.some((s) => s.id === activeId)
    ? activeId
    : (exportDialog.account_subject_id || leafCashSubjects.value[0]?.id || null)
  exportDialog.range = null
  exportDialog.open = true
}

async function doExportFundLine() {
  if (!alive || exportDialog.exporting
    || !store.bookId
    || !exportDialog.account_subject_id) return
  const bookId = store.bookId
  const accountSubjectId = exportDialog.account_subject_id
  const range = Array.isArray(exportDialog.range)
    ? [...exportDialog.range]
    : exportDialog.range
  const rangeKey = JSON.stringify(range)
  const subject = leafCashSubjects.value.find(
    (s) => s.id === accountSubjectId)
  const params = fundLineExportParams(accountSubjectId, range)
  const bookName = store.currentBook?.name
  const filename = [bookName, subject?.name || subject?.code]
    .filter(Boolean).join('-') + '.xlsx'
  exportDialog.exporting = true
  try {
    const exported = await downloadFile(
      `/books/${bookId}/bank-statements/fund-line.xlsx`,
      params,
      filename,
    )
    if (!alive) return
    const stillSame = exported
      && store.bookId === bookId
      && exportDialog.open
      && exportDialog.account_subject_id === accountSubjectId
      && JSON.stringify(exportDialog.range) === rangeKey
    if (stillSame) exportDialog.open = false
  } catch {
    if (alive) ElMessage.error('导出失败')
  } finally {
    exportDialog.exporting = false
  }
}

/** 当前这份对账单。 */
const activeStatement = computed(
  () => statements.value.find((s) => s.id === activeStatementId.value) || null)

/** 改科目的目标账户（这份对账单绑定的那个）。 */
const accountLabel = computed(() => {
  const s = activeStatement.value
  if (!s) return '本账户'
  return [s.account_subject_code, s.account_subject_name].filter(Boolean).join(' ')
})

/** 对方科目的合计与流水金额是否一致。 */
const planTotalOk = computed(() => {
  const row = planDialog.row
  if (!row) return false
  if (!planDialog.items.length) return false
  if (planDialog.items.some((item) => !item.subject_id)) return false
  return planTotalMatches(planDialog.items, row.amount)
})

const planTotalText = computed(
  () => money((planSubjectCents(planDialog.items) / 100).toFixed(2)))

const planTotalDiffText = computed(() => {
  const diff = Math.abs(planTotalDiff(planDialog.items, planDialog.row?.amount))
  return money((diff / 100).toFixed(2))
})

/**
 * 金额显示：**走 ``utils/format`` 的 ``reportNumber``**，
 * 不在这里另写一份格式化。
 *
 * ``reportNumber`` 处理的是后端给来的十进制字符串（它给的就是两位小数的
 * 字符串），全程按字符串处理，一个浮点都不经过 —— 18 位整数在双精度里
 * 已经不是原来那个数了。这里若自己用 ``toLocaleString`` 走一遍 Number，
 * 同一个金额在流水页与凭证页就会显示成两个数。
 */
const money = (v) => {
  if (v === '' || v === null || v === undefined) return '—'
  const text = reportNumber(v)
  return text === '' ? '—' : text
}

const parseText = (v) => ({ OK: '解析正常', PARTIAL: '解析有疑点', FAILED: '解析失败' }[v] || v || '—')
const parseType = (v) => ({ OK: 'success', PARTIAL: 'warning', FAILED: 'danger' }[v] || 'info')

const stateText = voucherStateText
const stateType = voucherStateType

/** 跳到共享卡对账 —— 这一页只引用卡上的对账单，归属与核对在那边做。 */
const openSharedCard = () => router.push('/sharedcard')

const noteList = computed(() => {
  const notes = current.value?.diagnosis?.notes || []
  const msg = current.value?.parse_message
  if (msg && !notes.includes(msg)) return [msg, ...notes]
  return notes
})

const gridRows = computed(() => current.value?.diagnosis?.grid_preview || [])
const gridColumns = computed(() => {
  const rows = gridRows.value
  const width = rows.reduce((max, r) => Math.max(max, r.length), 0)
  return Array.from({ length: width }, (_, i) => i)
})

const manualMappingCount = computed(() => Object.keys(manualMapping).filter(
  (k) => manualMapping[k],
).length)

async function refreshCurrent() {
  await loadAll()
  if (!alive) return
  // 停在流水明细或存疑凭证页签时点顶栏刷新，同步重拉当前页签数据，避免体感按钮失效。
  if (tab.value === 'rows' && activeStatementId.value) {
    await loadRows()
  } else if (tab.value === 'suspicious') {
    await loadSuspicious()
  }
}

async function loadAll() {
  const bookId = store.bookId
  const year = store.currentYear
  if (!alive || !bookId) return
  try {
    const loaded = await runAllLoad(() => Promise.all([
      api.listStatements(bookId),
      subjectApi.subjectFlat(bookId, {
        year, include_inactive: true,
      }),
      api.listRules(bookId),
      api.listProfiles(bookId),
      api.listFundLineIssues(bookId),
    ]))
    if (!alive || isAllLoadStale(loaded)
      || store.bookId !== bookId
      || store.currentYear !== year) return
    const [list, flat, ruleList, profileList, issueData] = loaded
    // **共享卡上的对账单只引用、不并入本账套台账**：它没有宿主侧的 id，
    // 也不能在这一页制证 / 删除。混进 statements 会让「选对账单」拿到
    // 一个空 id，所以这里就分开存。
    statements.value = (list || []).filter((s) => s.source !== 'shared_card')
    sharedStatements.value = (list || []).filter((s) => s.source === 'shared_card')
    subjects.value = flat || []
    allRules.value = ruleList || []
    applyRuleFilter()
    profiles.value = profileList || []
    fundIssues.value = issueData || { accounts: [], total: 0, broken_total: 0 }
    if (current.value) {
      const again = statements.value.find((s) => s.id === current.value.id)
      if (again) current.value = again
    }
  } catch (e) {
    if (!alive || store.bookId !== bookId || store.currentYear !== year) return
    ElMessage.error(e?.response?.data?.detail || '加载失败')
  }
}

/**
 * 存疑凭证清单（**摊平成一张表**）。
 *
 * 后端按**对账单**分组返回（一份对账单 = 一个账户 + 一段期间，
 * 期间就是判定的那把尺子）；界面上把它们摊平成一张表、每行带上账户与期间 ——
 * 那样一眼能扫完，又不会把「哪个账户」丢在折叠层里。
 */
const suspiciousRows = computed(() => suspiciousRowsOf(
  suspicious.value?.groups,
  store.currentPeriod?.year,
  store.currentPeriod?.month,
))

/**
 * 顶上的三个数：**只数页面上摆着的那些**。
 *
 * **不许直接用后端给的总数** —— 后端数的是全账套（所有对账单分组），
 * 而列表已经按顶栏期间过滤过了。拿全账套的总数配一张过滤过的表，
 * 界面上就是「共 1 张存疑凭证」配一张空表。
 */
const suspiciousCountsOf = computed(() => suspiciousCounts(
  suspicious.value?.groups,
  store.currentPeriod?.year,
  store.currentPeriod?.month,
))

/** 一共几张存疑凭证。 */
const suspiciousTotal = computed(() => suspiciousCountsOf.value.total)

/** 邻期未判定的分录数 —— **要说出来**，否则用户以为那些分录不存在。 */
const suspiciousNearCount = computed(
  () => suspiciousCountsOf.value.near)

/**
 * **计数行为 0 时该说的那句**（2026-10-28 上线后自查补的）。
 *
 * 原来这里写死「没有存疑凭证。」—— **不带任何期间限定**：
 * 用户顶栏停在 5 月读到它，会以为**整本账**都没有存疑凭证，
 * 而不是「这个月没有」。而空态那句（「2026 年 5 月没有存疑凭证」）
 * 是带期间的 —— **同一屏上两句话，一句带期间一句不带**。
 *
 * 非空的那句（「共 N 张存疑凭证。」）不用带：表就摆在下面，一目了然。
 */
const suspiciousNoCountText = computed(() => suspiciousNoCountTextOf(
  store.currentPeriod?.year,
  store.currentPeriod?.month,
))

/** 内部转账的张数 —— 单独拎出来，免得用户以为漏了。 */
const suspiciousInternalCount = computed(
  () => suspiciousCountsOf.value.internal)

/**
 * **空态文案**：跟台账一样分两种。
 *
 * * 「没有存疑凭证 —— 账上每一笔银行账户分录都能在流水里找到对应的行」
 *   —— 这是**全账套**的话（没有对账单时压根没判过）；
 * * 「2026 年 5 月没有存疑凭证」
 *   —— 这个期间确实没有。**要把期间写出来**：用户顶栏停在 5 月、账上只有
 *   9 月的对账单时，页面空着，不说清楚是哪个期间，用户只会以为功能坏了。
 */
const suspiciousEmptyText = computed(() => {
  const groups = suspicious.value?.groups || []
  const year = store.currentPeriod?.year
  const month = store.currentPeriod?.month
  if (!groups.length) {
    return '没有存疑凭证 —— 账上每一笔银行账户分录都能在流水里找到对应的行'
  }
  return year && month
    ? `${year} 年 ${month} 月没有存疑凭证`
    : '这个期间没有存疑凭证'
})

/**
 * **别的期间还有几张存疑凭证** —— 空态里给一条路，别让用户以为东西丢了。
 *
 * 跟台账那个「别的期间还有 N 份」是同一个用法：顶栏停在 5 月、9 月才有
 * 存疑凭证时，页面空着 —— 不说清楚、又不给条路，用户只会以为功能坏了。
 */
const suspiciousOtherPeriods = computed(() => suspiciousOtherPeriodsOf(
  suspicious.value?.groups,
  store.currentPeriod?.year,
  store.currentPeriod?.month,
))

async function loadSuspicious() {
  const bookId = store.bookId
  if (!alive) return
  try {
    const data = await runSuspiciousLoad(
      () => api.getSuspiciousVouchers(bookId))
    if (!alive || isSuspiciousStale(data) || store.bookId !== bookId) return
    suspicious.value = data
  } catch (e) {
    if (!alive || store.bookId !== bookId) return
    ElMessage.error(e?.response?.data?.detail || '加载存疑凭证失败')
  }
}

/**
 * 切页签。
 *
 * **存疑凭证那一页懒加载**（见 ``suspicious`` 那条注释）。
 *
 * 切到「流水明细」时：如果已经选好了对账单（见 ``visibleStatements`` 那个
 * watch，它会替用户选好这个期间的第一份），把流水拉出来 —— 否则用户
 * 看到的是一张空表，还以为这个期间没有流水。
 */
function onTabChange(name) {
  if (name === 'suspicious') loadSuspicious()
  if (name === 'rows' && activeStatementId.value) loadRows()
  // **记住这一页**（见 tab 那个注释）—— 跳去改凭证再回来，还在同一页。
  rememberTab(name)
}

/**
 * 顶栏换了会计期间 → 这一页要跟着换。
 *
 * **当前选中的那份不在新期间里，就换到新期间的第一份**（并把流水拉出来）。
 * 留着上一份，用户会拿着 9 月的流水去看 2 月 —— 或者更糟：下拉里选不中，
 * 页面却还留着上一份的行。
 */
watch(visibleStatements, async (list) => {
  if (!list.length) {
    activeStatementId.value = null
    rows.value = []
    plan.value = null
    return
  }
  if (activeStatementId.value && list.some((s) => s.id === activeStatementId.value)) return
  activeStatementId.value = list[0].id
  if (tab.value === 'rows') await loadRows()
})

/**
 * 去改那张凭证。
 *
 * **这一页只负责「指出问题」，不负责「改」** —— 错账的改法各不相同
 * （改账户、改金额、删凭证），写死一种改法只会改错。给一条路：直接跳到
 * 那张凭证去改。
 */
function openVoucher(id) {
  router.push({ name: 'voucher-edit', params: { id } })
}

/*
 * **规则模板没有行内编辑了**（2026-10-28 用户批注）：
 * 原来表格里是一个输入框（失焦即写库），看着能改、其实是个暗改入口
 * （写没写成功只有一条 toast 才知道），而读的人会以为那只是个能看的地方。
 * 改模板现在走上面那张表单：点表格里的「编辑」→ 模板进表单 → 「保存修改」。
 */

function onFile(file) {
  if (uploading.value || !store.canWrite) return
  pickedFile.value = file.raw
}

/**
 * 把顶栏的会计期间切到某份对账单所属的那个月。
 *
 * **为什么需要它**：这一页的对账单列表跟着顶栏的期间走，而顶栏的期间
 * 是**会计期间**（账套开了哪些月）—— 对账单是哪个月，是从文件里解析出来
 * 的。用户上传一份 9 月的对账单，顶栏却停在 2 月，那它就落在筛选之外。
 *
 * 切不过去的情况只有一种：账套里压根没开那个月。这时候说清楚去哪儿开，
 * 别让用户以为上传失败了。
 *
 * @returns {Promise<boolean>} 有没有切成功
 */
async function switchToStatementPeriod(statement) {
  const ps = statement?.period_start
  if (!ps) return false
  const [year, month] = String(ps).split('-').map(Number)
  if (!year || !month) return false
  return goToPeriod(year, month)
}

/**
 * 把顶栏的会计期间切到某个年月。
 *
 * 切不过去的情况只有一种：账套里压根没开那个月。这时候说清楚去哪儿开，
 * 别让用户以为上传失败了、或者以为功能坏了。
 *
 * @returns {boolean} 有没有切成功
 */
function goToPeriod(year, month) {
  const period = (store.periods || []).find(
    (p) => p.year === year && p.month === month)
  if (!period) {
    ElMessage.warning(
      `${year} 年 ${month} 月不是账套里的会计期间 —— `
      + '请先在「期末结账」里开这个月。')
    return false
  }
  if (store.periodId !== period.id) store.setPeriod(period.id)
  return true
}

/** 空态里的「切到那个期间」。 */
function jumpToPeriod(p) {
  goToPeriod(p.year, p.month)
}

async function doUpload() {
  if (!alive || uploading.value || statementBusy.value
    || !store.canWrite || !canUpload.value) return
  const bookId = store.bookId
  const periodId = store.periodId
  const file = pickedFile.value
  const accountSubjectId = uploadForm.account_subject_id
  if (!bookId || !file || !accountSubjectId) return
  uploading.value = true
  try {
    const created = await api.uploadStatement(
      bookId, file, accountSubjectId)
    if (!alive) return
    if (store.bookId !== bookId || store.periodId !== periodId) {
      const scope = store.bookId === bookId ? '原对账单' : '原账套的对账单'
      if (created.duplicates_ignored) {
        ElMessage.info(`${scope}已传过，重复流水已忽略`)
      } else {
        ElMessage.success(`${scope}已解析 ${created.row_count || 0} 行`)
      }
      return
    }
    if (pickedFile.value === file) pickedFile.value = null
    if (uploadForm.account_subject_id === accountSubjectId) {
      uploadForm.account_subject_id = null
    }
    await loadAll()
    if (!alive || store.bookId !== bookId || store.periodId !== periodId) return
    current.value = statements.value.find((s) => s.id === created.id) || null
    resetManualMapping()
    // **这份对账单不在顶栏选中的期间里** → 把顶栏切到它所属的期间。
    //
    // 不切的话，它刚上传完就从列表里「消失」了（列表按期间过滤），
    // 用户会以为没上传成功 —— 东西明明在库里，却看不见。
    if (current.value && !visibleStatements.value.some((s) => s.id === current.value.id)) {
      await switchToStatementPeriod(current.value)
      if (!alive || store.bookId !== bookId) return
    }
    // **重复上传不再报错**：同一份对账单再传一次，账上已有的行直接忽略。
    if (created.duplicates_ignored) {
      const fresh = created.rows_received - created.duplicates_ignored
      ElMessage.info(
        fresh
          ? `忽略 ${created.duplicates_ignored} 行重复流水，补入 ${fresh} 行`
          : `这份对账单已经传过了（${created.rows_received} 行都在账上），重复的流水已忽略`)
    } else {
      ElMessage.success(`已解析 ${created.row_count} 行`)
    }
    // **科目属于共享卡时把结果说出来**：用户要能确认「B 账套和卡都看得到
    // 这份流水了」，而不是自己去别的页面翻。
    if (created.shared_card) {
      const card = created.shared_card
      if (card.synced) ElMessage.success(card.message || `已登记到共享卡「${card.name}」`)
      else ElMessage.warning(card.message || '这份对账单没有登记到共享卡')
    }
    tab.value = 'statements'
  } catch (e) {
    if (alive) {
      const detail = e?.response?.data?.detail || '上传失败'
      ElMessage.error(store.bookId === bookId ? detail : `原账套上传失败：${detail}`)
    }
  } finally {
    uploading.value = false
  }
}

async function openRows(statement) {
  if (!statement) return
  current.value = statement
  activeStatementId.value = statement.id
  tab.value = 'rows'
  await loadRows()
}

/**
 * 拉一份对账单的流水行，以及「可制证清单」。
 *
 * **两件事要分开失败**（2026-10-28 修只读账号的假错误时改的）：
 *
 * 流水行是这一页的主体 —— 它挂了才叫「加载流水失败」。
 *
 * 「可制证清单」（``planVouchers``）是**制证用**的东西，而那个接口**会写库**
 * （它要持久化去重标记），所以后端给它挂了写权限。于是 VIEWER 一打开
 * 「流水明细」就必然吃一个 403 —— **而流水行其实好好地显示出来了**。
 * 原来两个请求写在同一个 ``try`` 里，那个 403 把整段 catch 带走，
 * 弹出一条「当前账套为只读权限」：用户看着满屏正常的流水，却被告诫自己
 * 没权限 —— 假错误。
 *
 * 现在的做法：
 *
 * 1. **只读账号压根不调它**（``store.canWrite`` 为假就跳过）——
 *    省一趟往返，也不产生那个 403，控制台干净；
 * 2. 万一还是 403（权限判断与服务端不一致、角色刚被改过），**单独降级**：
 *    ``plan`` 置空、不弹错。**拿不到可制证清单，不等于整页加载失败。**
 */
async function loadRows() {
  const bookId = store.bookId
  const statementId = activeStatementId.value
  if (!alive || !bookId || !statementId) return
  // **先算清单，再拉流水**（2026-10-30 改的顺序）。
  //
  // **为什么顺序要紧**：`planVouchers` 不只是给一份清单 —— 它**重算配对并
  // 把结果落库**（每一行的状态、待复核时对着哪张凭证，都存在库里）。
  // 流水行那张表读的就是库里的这些字段。**先拉流水再算清单**，拿到的
  // 是**上一次**算出来的状态：判「不是同一笔」之后那一行已经放行了，
  // 但它可能还有下一张同额的凭证要问 —— 界面上却看不见那个候选，
  // 用户会以为「判完就没了」。
  //
  // **清单失败不许连累流水行**：它挂了就挂在这一块（见 :func:`loadPlan`）。
  await loadPlan()
  if (!alive) return
  try {
    const data = await rowsLoad.run(() => api.listRows(bookId, statementId))
    // 过期的一趟（后一次 loadRows 已接手）或对账单已经换人：都不写。
    if (!alive
      || rowsLoad.isStale(data)
      || store.bookId !== bookId
      || activeStatementId.value !== statementId) return
    rows.value = data
  } catch (e) {
    if (!alive
      || store.bookId !== bookId || activeStatementId.value !== statementId) return
    ElMessage.error(e?.response?.data?.detail || '加载流水失败')
  }
}

/** 「可制证清单」：只读账号拿不到也不需要（它是制证用的）。 */
async function loadPlan() {
  const bookId = store.bookId
  const statementId = activeStatementId.value
  if (!alive || !bookId || !statementId) return
  if (!store.canWrite) {
    plan.value = null
    return
  }
  try {
    const data = await planLoad.run(
      () => api.planVouchers(bookId, statementId))
    if (!alive
      || planLoad.isStale(data)
      || store.bookId !== bookId
      || activeStatementId.value !== statementId) return
    plan.value = data
  } catch (e) {
    if (!alive
      || store.bookId !== bookId || activeStatementId.value !== statementId) return
    // **静默降级**：拿不到清单只是「这一页少一块」，不是「页面坏了」。
    // 真出别的错（比如 500），让它照常报出来 —— 别把真错一起吞掉。
    const status = e?.response?.status
    if (status !== 403) {
      ElMessage.error(e?.response?.data?.detail || '加载可制证清单失败')
    }
    plan.value = null
  }
}

function currentBankContext() {
  return { bookId: store.bookId, statementId: activeStatementId.value }
}

function sameBankContext(context) {
  return store.bookId === context.bookId
    && activeStatementId.value === context.statementId
}

async function doReparse(statement) {
  if (!alive || statementBusy.value) return
  const bookId = store.bookId
  const selectedStatementId = activeStatementId.value
  reparsing.value = true
  try {
    try {
      await ElMessageBox.confirm(
        '重新解析会按最新的规则重跑一遍（已生成凭证的行不会被重建）。继续？',
        '重新解析', { type: 'warning' })
    } catch {
      return
    }
    if (!alive) return
    if (store.bookId !== bookId) {
      ElMessage.warning('账套已切换，未重新解析原对账单')
      return
    }
    const updated = await api.reparse(bookId, statement.id, {})
    if (!alive) return
    if (store.bookId !== bookId) {
      ElMessage.success('已重新解析原账套的对账单')
      return
    }
    await loadAll()
    if (!alive || store.bookId !== bookId) return
    if (activeStatementId.value !== selectedStatementId) {
      ElMessage.success('已重新解析原对账单')
      return
    }
    current.value = statements.value.find((s) => s.id === updated.id) || current.value
    resetManualMapping()
    ElMessage.success('已重新解析')
  } catch (e) {
    if (alive) {
      ElMessage.error(store.bookId === bookId
        ? (e?.response?.data?.detail || '重新解析失败')
        : `原账套重新解析失败：${e?.response?.data?.detail || '请稍后重试'}`)
    }
  } finally {
    reparsing.value = false
  }
}

async function doDownload(statement) {
  if (!alive || !statement || downloadingStatementId.value !== null) return
  const bookId = store.bookId
  if (!bookId) return
  downloadingStatementId.value = statement.id
  try {
    await api.downloadOriginal(bookId, statement.id, statement.filename)
  } catch (e) {
    if (alive) {
      const detail = e?.message || '下载失败'
      ElMessage.error(store.bookId === bookId ? detail : `原账套下载失败：${detail}`)
    }
  } finally {
    if (downloadingStatementId.value === statement.id) {
      downloadingStatementId.value = null
    }
  }
}

async function doDelete(statement) {
  if (!alive || statementBusy.value) return
  const bookId = store.bookId
  deletingStatementId.value = statement.id
  try {
    try {
      await ElMessageBox.confirm(
        `删除「${statement.filename}」？它解析出来的流水会一起删掉。`,
        '删除对账单', { type: 'warning' })
    } catch {
      return
    }
    if (!alive) return
    if (store.bookId !== bookId) {
      ElMessage.warning('账套已切换，未删除原对账单')
      return
    }
    await api.deleteStatement(bookId, statement.id)
    if (!alive) return
    if (store.bookId !== bookId) {
      ElMessage.success('已删除原账套的对账单')
      return
    }
    if (current.value?.id === statement.id) current.value = null
    await loadAll()
    if (!alive) return
    ElMessage.success(store.bookId === bookId ? '已删除' : '已删除原账套的对账单')
  } catch (e) {
    if (alive) {
      ElMessage.error(store.bookId === bookId
        ? (e?.response?.data?.detail || '删除失败')
        : `原账套删除失败：${e?.response?.data?.detail || '请稍后重试'}`)
    }
  } finally {
    deletingStatementId.value = null
  }
}

async function doSetDirection(row, direction) {
  if (!alive || statementStructureBusy.value
    || rowWriteBusy(row.id) || !store.canWrite) return false
  const context = currentBankContext()
  directionBusy.value = new Set(directionBusy.value).add(row.id)
  try {
    await api.setRowDirection(context.bookId, row.id, direction)
    if (!alive) return false
    if (!sameBankContext(context)) return false
    await loadRows()
    if (!alive) return false
    return sameBankContext(context)
  } catch (e) {
    if (alive && sameBankContext(context)) {
      ElMessage.error(e?.response?.data?.detail || '指定方向失败')
    }
    return false
  } finally {
    const pending = new Set(directionBusy.value)
    pending.delete(row.id)
    directionBusy.value = pending
  }
}

/** 同一流水行的全部人工写入共用一把行锁；不同行仍可并行。 */
function rowWriteBusy(rowId) {
  return directionBusy.value.has(rowId)
    || rowDecisionBusy.value.has(rowId)
    || (savingPlan.value && planDialog.row?.id === rowId)
    || (reclassifying.value && reclassifyDialog.row?.id === rowId)
}

/**
 * 打开「对方科目」弹窗。
 *
 * **一行流水可以有好几个对方科目**，所以弹窗里是一张可增删的小表：
 * 每一行一个科目 + 一份金额 + **一句自己的凭证摘要**。
 */
function openPlan(row) {
  if (statementStructureBusy.value) return
  planDialog.row = row
  // **摘要框默认带上「按规则算出来的那句」** —— 用户先看见「不改会是什么」，
  // 要改再改。（人工写过的优先；后端给的两样都在这里。）
  const defaultSummary = (row.default_summary || '').trim()
  const items = (row.plan_subjects || []).map((item) => ({
    subject_id: item.subject_id,
    amount: Number(item.amount) || 0,
    summary: planSubjectSummary(item) || defaultSummary,
    defaultSummary,
    /**
     * **用户动过这个框没有。**
     *
     * 没动过 → 保存时**不带** summary → 后端继续按规则算。
     * 动了 → 把框里的字存成这个科目的人工摘要。
     *
     * **为什么不直接每次都存**：没碰过它的科目如果也被存下来，规则改了
     * 之后它们就不跟着变了 —— 而用户根本没碰过它们，凭什么被冻住。
     */
    summaryTouched: false,
  }))
  planDialog.items = items.length
    ? items
    : [{
      subject_id: null,
      amount: Number(row.amount) || 0,
      summary: defaultSummary,
      defaultSummary,
      summaryTouched: false,
    }]
  planDialog.open = true
}

function addPlanItem() {
  const defaultSummary = (planDialog.row?.default_summary || '').trim()
  planDialog.items.push({
    subject_id: null,
    amount: 0,
    summary: defaultSummary,
    defaultSummary,
    summaryTouched: false,
  })
}

function removePlanItem(index) {
  planDialog.items.splice(index, 1)
}

/**
 * **换了科目，摘要就回到默认。**
 *
 * 摘要**跟着科目走** —— 后端那条规则是「同一个科目上那句人工摘要才跟着
 * 走，换了科目就不带走」（``_write_plan_subjects``）。所以换了科目之后，
 * 框里若还留着上一个科目的话，那句话**根本不会被存下来** ——
 * 而界面上还显示着它，等于「显示的没生效」。
 *
 * 让界面与存储对齐：换科目 → 框里回到「按规则算出来的那句」，
 * 并且标记成**没动过**（于是保存时不带 summary，由规则说了算）。
 * 想留着自己那句话的用户，改完科目再重打一遍就是了。
 */
function onPlanSubjectChange(item) {
  item.summary = item.defaultSummary
  item.summaryTouched = false
}

async function savePlan() {
  const row = planDialog.row
  if (!alive || !row || !planTotalOk.value || savingPlan.value
    || statementStructureBusy.value || rowWriteBusy(row.id)) return
  const context = currentBankContext()
  const items = planDialog.items.map((item) => ({ ...item }))
  savingPlan.value = true
  try {
    const payload = {
      plan_subjects: items.map((item) => {
        const entry = {
          subject_id: item.subject_id,
          amount: String(item.amount),
        }
        // **只有用户动过这个科目的摘要框才带 summary** —— 没动过的继续
        // 跟着规则走（规则改了要跟着变）。带空字符串 = 「交回规则去算」。
        if (item.summaryTouched) {
          entry.summary = (item.summary || '').trim()
        }
        return entry
      }),
    }
    await api.patchRow(context.bookId, row.id, payload)
    if (!alive) return
    const stillHere = sameBankContext(context) && planDialog.row?.id === row.id
    if (!stillHere) {
      ElMessage.success('已保存原对账单的对方科目')
      return
    }
    planDialog.open = false
    await loadRows()
    if (!alive || !sameBankContext(context)) return
    ElMessage.success('已保存对方科目')
  } catch (e) {
    if (alive) {
      const detail = e?.response?.data?.detail || '保存对方科目失败'
      ElMessage.error(sameBankContext(context) ? detail : `原对账单保存失败：${detail}`)
    }
  } finally {
    savingPlan.value = false
  }
}

/** 打开「改科目」弹窗：账上可能与这一行是同一笔的分录。 */
function openReclassify(row) {
  if (statementStructureBusy.value) return
  reclassifyDialog.row = row
  reclassifyDialog.open = true
}

async function doReclassify(item) {
  const row = reclassifyDialog.row
  if (!alive || !row || reclassifying.value
    || statementStructureBusy.value || rowWriteBusy(row.id)) return
  const context = currentBankContext()
  const entryId = item?.entry_id
  if (!entryId) return
  reclassifying.value = true
  try {
    // **跨期的要多问一句。** 日期差得多也可能压根不是另一笔钱 —— 不问就改，
    // 等于把不相干的一笔银行账户分录挪了科目，那比「没匹配到」糟得多：
    // 错的是账，不是「没提示」。
    if (isCrossPeriod(item)) {
      try {
        await ElMessageBox.confirm(
          reclassifyCrossPeriodConfirm(item),
          '请确认是不是同一笔',
          {
            type: 'warning',
            confirmButtonText: '是同一笔，改科目',
            cancelButtonText: '再想想',
          },
        )
      } catch {
        return   // 用户点了「再想想」—— 什么都不做
      }
      if (!alive) return
      if (!sameBankContext(context)) {
        ElMessage.warning('对账单已切换，未改挂原流水')
        return
      }
    }
    const result = await api.reclassifyRow(context.bookId, row.id, entryId)
    if (!alive) return
    const stillHere = sameBankContext(context) && reclassifyDialog.row?.id === row.id
    if (!stillHere) {
      ElMessage.success(`已把原对账单的 ${result.from_subject.code} 改成 ${result.to_subject.code}`)
      return
    }
    reclassifyDialog.open = false
    await loadRows()
    if (!alive || !sameBankContext(context)) return
    await loadAll()
    if (!alive || !sameBankContext(context)) return
    ElMessage.success(
      `已把 ${result.from_subject.code} 改成 ${result.to_subject.code}，这条流水算已入账`)
  } catch (e) {
    if (alive) {
      const detail = e?.response?.data?.detail || '改科目失败'
      ElMessage.error(sameBankContext(context) ? detail : `原对账单改科目失败：${detail}`)
    }
  } finally {
    reclassifying.value = false
  }
}

async function doIgnore(row) {
  if (!alive || !row || statementStructureBusy.value || rowWriteBusy(row.id)) return
  const context = currentBankContext()
  const next = row.status === 'IGNORED' ? 'OPEN' : 'IGNORED'
  rowDecisionBusy.value = new Set(rowDecisionBusy.value).add(row.id)
  try {
    await api.patchRow(context.bookId, row.id, { status: next })
    if (!alive) return
    if (!sameBankContext(context)) return
    await loadRows()
  } catch (e) {
    if (alive && sameBankContext(context)) {
      ElMessage.error(e?.response?.data?.detail || '操作失败')
    }
  } finally {
    const pending = new Set(rowDecisionBusy.value)
    pending.delete(row.id)
    rowDecisionBusy.value = pending
  }
}

/**
 * **人工复核：判「是同一笔」** → 挂上那张凭证，这一行变成「已入账」。
 *
 * **为什么要有这一步**：账上有同一笔（金额相等、方向对应），但日期对不上
 * —— 常见的是账上记发票日期、对账单记实际支付日期，差个十来天。
 * 机器不敢替人认定（认错了就是钱记两遍），所以报出来让人点一下。
 */
async function doConfirmReview(row) {
  if (!alive) return
  const candidate = row?.review_candidate
  if (!candidate) {
    ElMessage.error('这一行没有待复核的候选凭证 —— 请刷新后重试')
    return
  }
  if (statementStructureBusy.value || rowWriteBusy(row.id)) return
  const context = currentBankContext()
  rowDecisionBusy.value = new Set(rowDecisionBusy.value).add(row.id)
  try {
    await api.confirmRowReview(context.bookId, row.id, candidate.voucher_id)
    if (!alive) return
    if (!sameBankContext(context)) {
      ElMessage.success('已确认原对账单的复核')
      return
    }
    await loadRows()
    if (!alive || !sameBankContext(context)) return
    ElMessage.success('已标为已入账')
  } catch (e) {
    if (alive && sameBankContext(context)) {
      ElMessage.error(e?.response?.data?.detail || '操作失败')
    }
  } finally {
    const pending = new Set(rowDecisionBusy.value)
    pending.delete(row.id)
    rowDecisionBusy.value = pending
  }
}

/**
 * **人工复核：判「不是同一笔」** → 放行，这一行回到「可制证」。
 *
 * **要点一次确认**：判完之后照它生成凭证就会把这笔钱记两遍 ——
 * 判错方向的代价太大，所以这一步要用户明确点头。
 */
async function doDismissReview(row) {
  if (!alive) return
  const candidate = row?.review_candidate
  if (!candidate) {
    ElMessage.error('这一行没有待复核的候选凭证 —— 请刷新后重试')
    return
  }
  if (statementStructureBusy.value || rowWriteBusy(row.id)) return
  const context = currentBankContext()
  rowDecisionBusy.value = new Set(rowDecisionBusy.value).add(row.id)
  try {
    await ElMessageBox.confirm(reviewDismissConfirm(row), '不是同一笔？', {
      type: 'warning',
    })
  } catch {
    const pending = new Set(rowDecisionBusy.value)
    pending.delete(row.id)
    rowDecisionBusy.value = pending
    return   // 用户点了「再想想」—— 什么都不做
  }
  try {
    if (!alive) return
    if (!sameBankContext(context)) {
      ElMessage.warning('对账单已切换，未排除原复核')
      return
    }
    await api.dismissRowReview(context.bookId, row.id, candidate.voucher_id)
    if (!alive) return
    if (!sameBankContext(context)) {
      ElMessage.success('已处理原对账单的复核')
      return
    }
    await loadRows()
    if (!alive || !sameBankContext(context)) return
    // **说清楚是哪一张被排除了** —— 判过的东西不许再冒出来（用户要能看见
    // 「我刚点的那个确实没再回来」）。
    ElMessage.success(`已排除${reviewVoucherLabel(candidate) || '那张凭证'}，这一行可以正常制证了`)
  } catch (e) {
    if (alive && sameBankContext(context)) {
      ElMessage.error(e?.response?.data?.detail || '操作失败')
    }
  } finally {
    const pending = new Set(rowDecisionBusy.value)
    pending.delete(row.id)
    rowDecisionBusy.value = pending
  }
}

async function doCommit() {
  const bookId = store.bookId
  const statementId = activeStatementId.value
  if (!alive || !bookId || !statementId || committing.value || statementBusy.value) return
  committing.value = true
  try {
    let result
    try {
      result = await api.commitVouchers(bookId, statementId)
    } catch (e) {
      if (alive) ElMessage.error(e?.response?.data?.detail || '生成凭证失败')
      return
    }
    if (!alive) return
    const failed = result.failures?.length || 0
    if (failed) {
      ElMessage.warning(`生成了 ${result.created_count} 张凭证，${failed} 条没生成（见流水明细里的原因）`)
    } else {
      ElMessage.success(`生成了 ${result.created_count} 张凭证`)
    }
    // 请求已经成功，但用户可能已经切去另一份对账单或另一本账；旧页面的刷新
    // 不能落到新页面上，更不能把新页面刚拿到的清单抹掉。
    if (store.bookId !== bookId || activeStatementId.value !== statementId) return
    // 服务端已经处理过这一份计划。刷新慢或失败时先撤掉可提交清单，
    // 否则旧按钮还能再点一次，用户会以为刚才没有生成成功。
    plan.value = null
    try {
      await loadRows()
      if (!alive
        || store.bookId !== bookId || activeStatementId.value !== statementId) return
      await loadAll()
    } catch {
      if (alive && store.bookId === bookId && activeStatementId.value === statementId) {
        ElMessage.warning('凭证已生成，但页面刷新失败，请手动刷新')
      }
    }
  } finally {
    committing.value = false
  }
}

async function saveRule() {
  if (!alive || savingRule.value || deletingRuleId.value) return
  if (!ruleForm.account_subject_code) {
    ElMessage.warning('先选这张卡 —— 规则只对它管的那张卡生效')
    return
  }
  if (!ruleForm.keyword || !ruleForm.subject_id) {
    ElMessage.warning('关键词与对方科目都要填')
    return
  }
  // **占位符写错当场说** —— 后端也会拒，但那是提交之后的事了。
  const unknown = unknownTemplateFields(ruleForm.summary_template)
  if (unknown.length) {
    ElMessage.warning(`占位符 {${unknown.join('} {')} } 不认识`)
    return
  }
  savingRule.value = true
  const bookId = store.bookId
  const editing = editingRuleId.value
  // **只发表单上有的字段**：``active`` 不在表单里（表格只显示它），
  // 发了就会把一条被停用的规则**偷偷改回启用**。
  const payload = {
    account_subject_code: ruleForm.account_subject_code,
    match_field: ruleForm.match_field,
    keyword: ruleForm.keyword,
    subject_id: ruleForm.subject_id,
    priority: ruleForm.priority,
    summary_template: ruleForm.summary_template,
  }
  try {
    if (editing) {
      await api.updateRule(bookId, editing, payload)
    } else {
      await api.createRule(bookId, { ...payload, active: true })
    }
    if (!alive) return
    if (store.bookId !== bookId) {
      ElMessage.success(editing ? '已保存原账套的规则修改' : '已在原账套新增规则')
      return
    }
    editingRuleId.value = null
    editingRuleKeyword.value = ''
    resetRuleForm()
    await loadAll()
    if (!alive || store.bookId !== bookId) return
    ElMessage.success(editing ? '已保存这条规则' : '已新增规则')
  } catch (e) {
    if (alive) {
      const detail = e?.response?.data?.detail || (editing ? '保存规则失败' : '新增规则失败')
      ElMessage.error(store.bookId === bookId ? detail : `原账套规则保存失败：${detail}`)
    }
  } finally {
    savingRule.value = false
  }
}

async function doDeleteRule(row) {
  if (!alive || savingRule.value || deletingRuleId.value) return
  const bookId = store.bookId
  deletingRuleId.value = row.id
  try {
    await api.deleteRule(bookId, row.id)
    if (!alive) return
    if (store.bookId !== bookId) {
      ElMessage.success('已删除原账套的规则')
      return
    }
    // **正在编辑的就是这一条** → 表单得回到「新增」的样子，
    // 不然下一次点「保存修改」会 PATCH 一条已经不存在的规则。
    if (editingRuleId.value === row.id) cancelEditRule()
    await loadAll()
  } catch (e) {
    if (alive) {
      const detail = e?.response?.data?.detail || '删除规则失败'
      ElMessage.error(store.bookId === bookId ? detail : `原账套删除规则失败：${detail}`)
    }
  } finally {
    deletingRuleId.value = null
  }
}

async function doDeleteProfile(row) {
  if (!alive || statementBusy.value) return
  const bookId = store.bookId
  deletingProfileId.value = row.id
  try {
    await api.deleteProfile(bookId, row.id)
    if (!alive) return
    if (store.bookId !== bookId) {
      ElMessage.success('已删除原账套的格式画像')
      return
    }
    await loadAll()
  } catch (e) {
    if (alive) {
      const detail = e?.response?.data?.detail || '删除格式失败'
      ElMessage.error(store.bookId === bookId ? detail : `原账套删除格式失败：${detail}`)
    }
  } finally {
    deletingProfileId.value = null
  }
}

function resetManualMapping() {
  Object.keys(manualMapping).forEach((k) => { delete manualMapping[k] })
}

async function applyManualMapping() {
  if (!alive || !current.value || statementBusy.value) return
  const bookId = store.bookId
  const statementId = current.value.id
  const selectedStatementId = activeStatementId.value
  const mapping = toColumnMapping(manualMapping)
  reparsing.value = true
  try {
    const updated = await api.reparse(bookId, statementId, {
      column_mapping: mapping,
    })
    if (!alive) return
    if (store.bookId !== bookId) {
      ElMessage.success('已按指定列重新解析原账套的对账单')
      return
    }
    await loadAll()
    if (!alive || store.bookId !== bookId) return
    if (activeStatementId.value !== selectedStatementId) {
      ElMessage.success('已按指定列重新解析原对账单')
      return
    }
    current.value = statements.value.find((s) => s.id === updated.id) || current.value
    ElMessage.success('已按指定的列重新解析')
  } catch (e) {
    if (alive) {
      ElMessage.error(store.bookId === bookId
        ? (e?.response?.data?.detail || '重新解析失败')
        : `原账套重新解析失败：${e?.response?.data?.detail || '请稍后重试'}`)
    }
  } finally {
    reparsing.value = false
  }
}

async function rememberFormat() {
  if (!alive || !current.value || statementBusy.value) return
  const bookId = store.bookId
  const fingerprint = current.value.diagnosis?.fingerprint
  const mapping = toColumnMapping(manualMapping)
  savingProfile.value = true
  try {
    await api.saveProfile(bookId, {
      fingerprint,
      column_mapping: mapping,
    })
    if (!alive) return
    if (store.bookId !== bookId) {
      ElMessage.success('已记住原账套的格式')
      return
    }
    await loadAll()
    if (!alive || store.bookId !== bookId) return
    ElMessage.success('已记住这个格式')
  } catch (e) {
    if (alive) {
      const detail = e?.response?.data?.detail || '保存格式失败'
      ElMessage.error(store.bookId === bookId ? detail : `原账套保存格式失败：${detail}`)
    }
  } finally {
    savingProfile.value = false
  }
}

onMounted(async () => {
  await loadAll()
  if (!alive) return
  // **带着 ?tab=suspicious 进来的**（从凭证页改完回来、或刷新页面）：
  // 存疑凭证是**懒加载**的 —— 只把页签选上不会有数据，得自己拉一次。
  if (tab.value === 'suspicious') loadSuspicious()
})
</script>

<style scoped>
.flow-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 12px;
}
.flow-head h2 { margin: 0 0 4px; font-size: 20px; }
.flow-head p { margin: 0; color: var(--el-text-color-secondary); max-width: 760px; line-height: 1.6; }
 .flow-head-actions { display: flex; gap: 8px; flex-wrap: wrap; }
.flow-head-actions .el-button + .el-button { margin-left: 0; }
.flow-fund-issues {
  margin-bottom: 12px;
  border: 1px solid var(--el-color-warning-light-5);
  border-left: 4px solid var(--el-color-warning);
  border-radius: 6px;
  background: var(--el-color-warning-light-9);
  padding: 12px 14px;
}
.flow-fund-issues.is-broken {
  border-color: var(--el-color-danger-light-5);
  border-left-color: var(--el-color-danger);
  background: var(--el-color-danger-light-9);
}
.flow-fund-issues__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}
.flow-fund-issues__head > div { display: flex; flex-direction: column; gap: 4px; }
.flow-fund-issues__list { margin-top: 10px; display: flex; flex-direction: column; gap: 6px; }
.flow-fund-issue {
  display: block;
  width: 100%;
  text-align: left;
  padding: 9px 10px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 5px;
  background: #fff;
  color: inherit;
  font: inherit;
  cursor: pointer;
}
.flow-fund-issue:hover:not(:disabled) { border-color: var(--el-color-primary); }
.flow-fund-issue:disabled { cursor: default; opacity: 1; }
.flow-fund-issue__title {
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
}
.flow-fund-issue__kind {
  flex: none;
  padding: 1px 6px;
  border-radius: 3px;
  background: var(--el-color-warning-light-8);
  color: var(--el-color-warning-dark-2);
  font-size: 12px;
}
.is-broken .flow-fund-issue__kind {
  background: var(--el-color-danger-light-8);
  color: var(--el-color-danger-dark-2);
}
.flow-fund-issue__diff { margin-left: auto; color: var(--el-color-danger); font-weight: 600; }
.flow-fund-issue__message { margin-top: 4px; font-size: 12px; line-height: 1.6; }
:deep(.el-table__row.fund-line-issue-row > td) {
  background: var(--el-color-danger-light-9) !important;
}
.flow-export-account, .flow-export-range { width: 100%; }
.section-head {
  display: flex;
  align-items: baseline;
  gap: 12px;
  flex-wrap: wrap;
}
.section-head .muted { color: var(--el-text-color-secondary); font-size: 12px; }
.muted { color: var(--el-text-color-secondary); }
.small { font-size: 12px; }
/* 已选文件名：显示在「上传并解析」旁边。
   **宁可换行，也不缩成半个字** —— flex 子项默认会缩（缩到只剩几个像素），
   所以这里显式 ``flex: none``：名字放得下就跟在按钮后面，
   放不下就换到按钮下面一行（左边跟「选择文件」对齐，见下面的 gap）。
   换行后仍然**不许把卡片撑宽**：超出容器就截断（省略号 + title 提示）。 */
.picked {
  font-size: 12px;
  flex: none;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 「选择文件」「上传并解析」与文件名之间 12px；换行时上下留 4px。
   间距**只由这里说了算** —— Element Plus 会给相邻按钮 12px 左边距，
   再叠一个 gap 就变成 24px 了。 */
.flow-upload-file :deep(.el-form-item__content) { gap: 4px 12px; }
.flow-upload-form { max-width: 900px; }
/* 窄屏上这几个字段会**上下叠起来**（xs=24）—— 叠起来时得留点竖间距，
   否则「资产科目」和「对账单」贴成一片。宽屏并排时不加这个间距。 */
.flow-upload-row :deep(.el-col) { margin-bottom: 18px; }
@media (min-width: 768px) {
  .flow-upload-row :deep(.el-col) { margin-bottom: 0; }
}
/* 这一栏里的按钮不许被挤扁 —— 文件名该截断就截断，
   按钮是主操作，尺寸必须稳。 */
.flow-upload-file :deep(.el-button) { flex: none; }
.flow-rows-toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}
/* 分页器靠右（与台账那几页一致）。 */
.flow-rows-pager { display: flex; justify-content: flex-end; margin-top: 12px; }
.flow-select { width: 340px; }
.flow-direction { width: 92px; }
.flow-subject { width: 200px; }

/* 流水明细表要**紧凑**：一行流水一眼能扫过去，而不是一屏放不了十行。 */
.flow-rows-table :deep(.el-table__cell) { padding: 4px 0; }
.flow-rows-table :deep(.cell) { line-height: 1.5; }

/* 「对账信息」是**展开行**（往下展开），不是往右加的列 —— 所以列数恒定，
   横向不会溢出，也就不会有左右滑动条。
   展开行里的内容横向并排，窄了自动换行；换行是往下换，绝不撑宽表格。

   **展开块是一张「卡」**（2026-10-30 用户批注：「展开的和没展开的，行与行
   之间的分隔不够明显，总是会出现看错的情况」）。原来它是一整条灰底，
   灰底跟下一行之间的那条线**分不清是行的边界还是块的边界** —— 两行都展开
   时两块一模一样，人就把上一行的东西看成了下一行的。

   于是改成：**灰底只当底衬，里面放一张白卡** —— 卡与卡之间隔着灰底，
   边界一眼就看得见；卡自己的左边缘还有一道竖线，**指着它上面那一行**。 */
.flow-extra {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 10px;
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-lighter);
  border-left: 3px solid var(--el-color-primary);
  border-radius: 4px;
}
/* **这一块属于哪一行** —— 序号、日期、收支、金额写在最上面。
   看错的下场是**往错的行上填科目**，所以这一行不能省。 */
.flow-extra-head {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 4px 10px;
  padding-bottom: 5px;
  border-bottom: 1px dashed var(--el-border-color-lighter);
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.flow-extra-seq {
  font-weight: 600;
  font-size: 13px;
  color: var(--el-text-color-primary);
}
.flow-extra-amt {
  font-weight: 600;
  color: var(--el-text-color-primary);
}
.flow-extra-sum {
  color: var(--el-text-color-regular);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 240px;
}
.flow-extra-items {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 28px;
}
.flow-extra-item {
  display: flex;
  align-items: center;
  /* 换行是**往下**换 —— 对方科目那一格可能有好几个科目标签，
     不许它把这一行撑宽（撑宽就又是左右滑动条）。 */
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}
.flow-extra-label {
  color: var(--el-text-color-secondary);
  font-size: 12px;
  flex: 0 0 auto;
}
/* 展开块与**上一行**之间也要有一道线** —— 不然「这一块是谁的」还是悬着。 */
.flow-rows-table :deep(.el-table__expanded-cell) {
  padding: 4px 12px 10px 46px;
  background: var(--el-fill-color-lighter);
  border-top: 1px solid var(--el-border-color-lighter);
  border-bottom: 1px solid var(--el-border-color);
}

/* 对方科目：一行可以有好几个，用标签平铺。 */
.flow-plan { display: flex; flex-wrap: wrap; gap: 4px; margin-bottom: 2px; }
.flow-plan-tag { font-size: 12px; }

/* 摘要模板：占位符 / 示例 / 预览
   ------------------------------------------------------------------
   **这一块是给「看不懂模板」这件事用的** —— 所以占位符能点、示例能套、
   预览能看到真东西长什么样。三样缺一样，用户就只能猜。 */

/* **正在改哪一条规则**（编辑态才出现）——
   一行小字，但少了它就看不出「这张表单现在是在改哪一条」。 */
.flow-rule-editing {
  margin: 0 0 8px;
  font-size: 12px;
  color: var(--el-color-warning-dark-2);
}
.flow-template-help {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 8px;
}
.flow-placeholder-tag {
  cursor: pointer;
  user-select: none;
}
.flow-placeholder-tag:hover { opacity: 0.75; }
.flow-template-preview {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
  margin-top: 8px;
  padding: 6px 10px;
  border-radius: 4px;
  background: var(--el-fill-color-lighter);
  min-height: 28px;
}
.flow-template-preview-text {
  font-size: 13px;
  color: var(--el-text-color-primary);
  word-break: break-all;
}
.flow-template-values {
  width: 100%;
  word-break: break-all;
  line-height: 1.6;
}

/* 对方科目编辑弹窗：一行 = 科目 + 金额 + 删。 */
/* 一个对方科目 = 一块：上面一行（科目 + 金额 + 删），下面一行（它自己的摘要）。 */
.flow-plan-row {
  margin-bottom: 12px;
  padding: 10px 12px 4px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 4px;
}
.flow-plan-line {
  display: flex;
  align-items: center;
  gap: 8px;
}
/* 凭证摘要：**跟着这个科目走** —— 不是整张凭证一句。 */
.flow-plan-summary {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 8px 0 6px;
}
.flow-plan-summary .flow-extra-label {
  flex: 0 0 auto;
  margin: 0;
}
.flow-plan-summary :deep(.el-input) { flex: 1 1 auto; }
/* 展开行里「科目 → 摘要」的对应关系。 */
.flow-plan-summary-row {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  line-height: 1.8;
}
.flow-plan-summary-subject {
  color: var(--el-text-color-regular);
}
.flow-plan-select { flex: 1 1 auto; min-width: 200px; }
.flow-plan-amount { flex: 0 0 140px; }
.flow-plan-total {
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px solid var(--el-border-color-lighter);
  font-size: 13px;
}
.flow-plan-total.is-ok { color: var(--el-color-success); }
.flow-plan-total.is-bad { color: var(--el-color-danger); }

/* 改科目弹窗：一行一条候选。 */
.flow-reclassify-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 0;
  border-bottom: 1px solid var(--el-border-color-lighter);
}
.flow-reclassify-text { min-width: 0; }
.flow-warn { color: var(--el-color-warning-dark-2); }
/* **待复核**那一块：一张浅黄的底，把「要人来判」这件事说清楚。 */
.flow-review {
  margin-top: 6px;
  padding: 6px 10px;
  background: var(--el-color-warning-light-9);
  border: 1px solid var(--el-color-warning-light-7);
  border-radius: 4px;
}
.flow-review-actions { margin-top: 2px; }

/* 存疑凭证那一页顶上的那行统计。 */
.flow-suspicious-summary {
  margin-bottom: 10px;
  line-height: 1.6;
}

/* 台账空态：「这个期间还没有」下面那行「别的期间还有 …」。 */
.flow-empty-period {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
}
.flow-empty-other {
  display: flex;
  align-items: center;
  gap: 2px;
  flex-wrap: wrap;
  justify-content: center;
}

.diag-grid {
  display: flex;
  gap: 24px;
  flex-wrap: wrap;
  margin-bottom: 10px;
  font-size: 13px;
}
.diag-notes { margin: 8px 0; }
.diag-note {
  font-size: 13px;
  color: var(--el-color-warning-dark-2);
  line-height: 1.7;
}
.diag-mapping { margin: 10px 0; display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
.mapping-tag { margin-right: 4px; }
.diag-collapse { margin-top: 8px; }
.grid-col-head { display: flex; flex-direction: column; gap: 4px; }
.grid-cell {
  font-size: 12px;
  color: var(--el-text-color-regular);
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mapping-select { width: 100%; margin-top: 4px; }
.diag-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 12px;
  flex-wrap: wrap;
}
.diff-ok { color: var(--el-color-success); }
.diff-warn { color: var(--el-color-warning); }
.diff-bad { color: var(--el-color-danger); }

/* 共享卡上已有的对账单：只引用、只读，摆在台账上面一眼能看到。 */
.flow-shared-statements {
  margin-bottom: 12px;
  padding: 8px 10px;
  border-left: 3px solid var(--el-color-info);
  background: var(--el-color-info-light-9);
}
.flow-shared-statement {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 6px;
}
</style>
