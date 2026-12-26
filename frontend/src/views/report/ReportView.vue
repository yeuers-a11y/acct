<template>
  <div class="page report-page" :class="{ 'is-designing': designMode, 'is-picking': !!pickTarget }">
    <div class="toolbar report-toolbar no-print">
      <div class="report-toolbar-copy">
        <span class="toolbar-kicker">报表中心</span>
        <strong>{{ template?.name || '报表' }}</strong>
        <span class="toolbar-context">{{ store.currentBook?.name }} · {{ data.period || '未选择期间' }}</span>
      </div>
      <div class="report-toolbar-actions">
        <el-select :model-value="templateId" class="template-select" :disabled="reportWriteBusy"
                   @change="handleTemplateChange">
          <el-option v-for="t in allTemplates" :key="t.id" :label="t.name" :value="t.id" />
        </el-select>
        <el-button class="toolbar-button" :type="designMode ? 'primary' : 'default'"
                   :disabled="!designMode && (!store.canWrite || reportWriteBusy)"
                   @click="handleDesignModeClick">
          <el-icon><Tools /></el-icon>{{ designMode ? '退出设计' : '设计报表' }}
        </el-button>
        <el-button
          v-if="designMode" type="success" class="toolbar-button save-button"
          :loading="savingCells" :disabled="(!dirtyCount && !hasUnappliedDraft) || reportWriteBusy"
          @click="handleSaveClick"
        >
          <el-icon><CircleCheckFilled /></el-icon>保存<template v-if="pendingSaveCount"> {{ pendingSaveCount }}</template>
        </el-button>
        <el-dropdown trigger="click" :disabled="reportWriteBusy" @command="onTemplateCommand">
          <el-button class="toolbar-button" :disabled="reportWriteBusy">
            <el-icon><MoreFilled /></el-icon>模板操作
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="copy" :disabled="!store.canWrite || !template">
                <el-icon><DocumentCopy /></el-icon>复制一份留底
              </el-dropdown-item>
              <el-dropdown-item command="create" :disabled="!store.canWrite">
                <el-icon><Plus /></el-icon>新建自定义报表
              </el-dropdown-item>
              <el-dropdown-item divided command="rename" :disabled="!store.canWrite || !template">
                <el-icon><EditPen /></el-icon>重命名当前报表
              </el-dropdown-item>
              <el-dropdown-item command="delete"
                                :disabled="!store.canWrite || !template || template?.is_builtin">
                <el-icon><Delete /></el-icon>{{ template?.is_builtin ? '内置报表不可删除' : '删除当前报表' }}
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <el-button class="toolbar-button" @click="previewHtml"><el-icon><Reading /></el-icon>预览打印</el-button>
        <el-button class="toolbar-button" :loading="exporting" :disabled="!store.bookId || !templateId || !store.periodId || exporting" @click="exportXlsx"><el-icon><Download /></el-icon>导出 Excel</el-button>
      </div>
    </div>

    <div v-if="designMode" class="design-strip no-print">
      <div class="design-strip-mark"><el-icon><MagicStick /></el-icon></div>
      <div class="design-strip-copy">
        <strong>报表可视化设计</strong>
        <span>点击金额格配公式，点击项目名、行次或列头可在右侧调整双栏样式与列宽；改动公式后点击「保存」统一生效</span>
      </div>
      <div class="design-strip-tools">
        <div class="view-mode-switch" role="group" aria-label="单元格显示方式">
          <button type="button" class="mode-pill" :class="{ active: !showFormulas }" @click="showFormulas = false">
            显示金额
          </button>
          <button type="button" class="mode-pill" :class="{ active: showFormulas }" @click="showFormulas = true">
            显示公式
          </button>
        </div>
        <el-tag v-if="hiddenRowCount" type="info" effect="plain">{{ hiddenRowCount }} 行已隐藏</el-tag>
        <el-tag v-if="pendingSaveCount" type="warning" effect="plain">{{ pendingSaveCount }} 处未保存</el-tag>
      </div>
    </div>

    <div v-if="designMode && pickTarget" class="pick-banner no-print">
      <el-icon><Aim /></el-icon>
      <span>{{ pickBannerText }}</span>
      <el-button size="small" text type="primary" @click="cancelPick">完成 / 取消 (Esc)</el-button>
    </div>

    <!-- 加载失败**不能**与「没有数据」同形：断网/超时时表里空着，
         一条提示都没有的话，用户以为这个月的报表本来就是空的
         （审计 N3 / §3.25）。 -->
    <el-alert v-if="loadError" type="error" :closable="false" show-icon class="mb no-print"
              :title="`加载失败：${loadError}。请检查网络后重试。`" />

    <div class="card">
      <div class="report-head">
        <h2 class="report-title">{{ template?.name }}</h2>
        <div class="report-sub">
          {{ store.currentBook?.name }} · 期间 {{ data.period }}
          <span v-if="hiddenRowCount" class="muted">（{{ hiddenRowCount }} 行已隐藏，仅设计模式可见）</span>
        </div>
      </div>

      <!-- 口径提示（后端 notices，唯一的数据契约见 reports/evaluate.py）：
           本期真的结转过才可能出现。「这个数和总账为什么不一样」——
           用户自己能看懂这句话，就不必来问「是不是算错了」。
           README 开头「不存在某个报表和总账对不上」靠的就是**可对账**，不是靠它们相等。 -->
      <el-alert v-for="(n, i) in data.notices || []" :key="i"
                :type="noticeType(n)" :closable="false" class="mb no-print">
        <div>{{ n.text }}</div>
        <div v-if="n.amount" class="notice-sub">
          本期结转凭证借方合计 <b class="money">{{ reportNumber(n.amount) }}</b>
          <template v-if="n.cols?.length">
            ；下列{{ colNameOf(n.cols) }}列按**排除结转凭证**的口径取数
          </template>
        </div>
      </el-alert>

      <el-alert v-if="data.errors?.length" type="error" :closable="false" class="mb">
        <div v-for="(e, i) in data.errors" :key="i">{{ e }}</div>
      </el-alert>

      <!-- 显示口径（后端 display_scale 字段，唯一的数据契约见
           reports/evaluate.py 的返回结构）。
           这一行字是「口径」在界面上的落点：审计 §3.26 要求「导出 quantize
           到两位**并在界面注明**」—— 屏幕与文件既然是同一个数，就得让人
           知道它们**该**是同一个数。
           它刻意只是一行小字、不做成告警条：口径是常驻事实，不是「本期出了
           什么特殊情况」—— 那种才走 notices。 -->
      <p v-if="data.display_scale?.note" class="report-scale-note no-print">
        {{ data.display_scale.note }}
      </p>

      <div class="report-workspace" :class="{ 'has-inspector': designMode && inspectorOpen }">
        <div class="report-canvas">
          <div class="canvas-toolbar no-print">
            <span class="canvas-title"><el-icon><TrendCharts /></el-icon>报表数据</span>
            <span v-if="designMode && referencedAddrs.size" class="canvas-hint ref-hint">
              已高亮 {{ referencedAddrs.size }} 个引用来源格
            </span>
            <span v-else-if="designMode" class="canvas-hint">点击金额单元格配置取数，点表头或行名调样式</span>
            <span v-else class="canvas-hint">{{ visibleRows.length }} 行 · {{ data.cols.length }} 列</span>
            <!-- 缩放：报表动辄几十列几百行，设计模式还要在表头塞列名输入框和口径
                 下拉，挤在卡片里只能横着拖着看。做法与「打印模板」的舞台一致 ——
                 表格按自然尺寸排版，外层整体缩放：进入页面自动适应宽度，
                 想读数字再手动放大。 -->
            <div class="zoom-tools">
              <el-button v-if="designMode && !inspectorOpen" size="small" plain type="primary"
                         @click="inspectorOpen = true">
                展开设计面板
              </el-button>
              <el-button-group size="small">
                <el-button :disabled="scale <= MIN_SCALE" title="缩小" @click="zoomBy(-0.1)">
                  <el-icon><ZoomOut /></el-icon>
                </el-button>
                <el-button class="zoom-label"
                           :title="fitMode ? '适应宽度中，点一下回到 100%' : '点一下回到 100%'"
                           @click="resetZoom">{{ Math.round(scale * 100) }}%</el-button>
                <el-button :disabled="scale >= MAX_SCALE" title="放大" @click="zoomBy(0.1)">
                  <el-icon><ZoomIn /></el-icon>
                </el-button>
              </el-button-group>
              <el-tooltip content="适应宽度：整张表缩到一屏看全" placement="bottom">
                <el-button size="small" :type="fitMode ? 'primary' : ''" @click="fitToWidth">
                  <el-icon><FullScreen /></el-icon>&nbsp;适应宽度
                </el-button>
              </el-tooltip>
            </div>
          </div>
          <!-- 唯一的滚动容器。内层为什么还要再套两层，见脚本里的注释：
               transform 不改变布局盒，只缩放的话滚动范围会按未缩放的尺寸算 ——
               缩到 50% 右边空一大片，放到 200% 底部被截断。 -->
          <div ref="scrollHost" class="table-scroll" @wheel="onWheel">
            <div class="canvas-box" :style="canvasBoxStyle">
              <div ref="zoomLayer" class="canvas-zoom" :style="zoomLayerStyle">
                <table ref="tableEl" class="report-table" v-loading="loading"
                       :style="{ minWidth: `${tableMinWidth}px` }">
        <thead>
          <tr>
            <th class="c-gutter no-print" v-if="designMode">行</th>
            <!-- 列头整体由 data.cols 驱动，不再「一个项目列 + 若干数值列」——
                 会小企01表是左右双栏 8 列，两个 STATIC（资产 / 负债和所有者权益）
                 加两个 LINE_NO。表头和表体必须是同一份顺序，
                 否则两边各数各的，整列数字错位。
                 STATIC 的表头就是列自己的 label，所以这里不再写死「项目」。 -->
            <th v-for="c in data.cols" :key="c.col_no" class="c-head"
                :class="{ 'is-active-col': designMode && activeColNo === c.col_no, 'is-fixed-col': isFixedCol(c) }"
                :style="{ width: `${c.width}px` }"
                :title="colTitle(c)"
                @click="designMode && selectColumn(c)">
              <!-- 下面三样（插删列按钮 / 列字母 / 取数口径下拉）都只在设计模式出现。
                   `no-print` 只管**打印时**不输出，屏幕上照样显示 —— 于是查看模式下
                   一张干干净净的报表，表头上却浮着八个 ⊕ ✕ 和 A~H，点错了还会真的
                   去改模板。它们是设计工具，不是报表的一部分，所以要看它们
                   就得先开设计模式。 -->
              <div v-if="designMode" class="head-edit no-print" @click.stop>
                <span class="addr">{{ c.letter }}</span>
                <span class="head-edit-spacer" />
                <el-button v-if="c.col_no > 1" link size="small" :disabled="reportWriteBusy" :title="`在 ${c.letter} 列左侧插入一列`" @click="insertCol(c.col_no)">⊕</el-button>
                <el-button link size="small" :disabled="reportWriteBusy" :title="`在 ${c.letter} 列右侧插入一列`" @click="insertCol(c.col_no + 1)">＋</el-button>
                <el-button v-if="!isFixedCol(c)" link size="small" type="danger" :disabled="reportWriteBusy" :title="`删除 ${c.letter} 列`" @click="removeCol(c)">✕</el-button>
              </div>
              <!-- 必须是 v-model，不能退成 :model-value。el-input 每次 input
                   之后都会用 props.modelValue 回填输入框（Element Plus
                   handleInput 末尾的 setNativeInputValue），modelValue 不跟着
                   手走的话，刚打进去的字会被立刻还原成旧值 —— 表现就是「打不进
                   字」。而 v-model 会先把新值写回 c.label，所以 renameCol 那边
                   不能再拿入参跟 c.label 比相等。 -->
              <el-input v-if="designMode" v-model="c.label" size="small" class="col-label"
                        :disabled="reportWriteBusy"
                        @focus="selectColumn(c)"
                        @change="renameCol(c, $event)" />
              <template v-else>{{ c.label }}</template>
              <!-- 口径说明不再挂角标（用户批注：表头上不要「不含结转」这个标签）。
                   口径本身没变：损益列走**报表口径**（排除结转凭证），与总账 /
                   科目余额表那个「含结转」的账簿口径差的就是结转凭证。
                   这句话改由两处承担 ——
                     · 列头 title（colTitle）：鼠标悬停可见，不占版面；
                     · 表头下方的 notices（后端口径）：本期真的结转过时明确说明。
                   角标太抢眼，用户看到的是一排标签，不是报表。 -->
              <div v-if="designMode" class="col-meta no-print" :class="{ 'is-fixed-kind': isFixedCol(c) }" @click.stop>
                <el-select v-if="designMode" :model-value="c.kind" size="small" :title="colKindHint(c)"
                           :disabled="reportWriteBusy"
                           @change="changeColKind(c, $event)">
                  <el-option v-for="o in colKindOptions(c)" :key="o.k" :label="o.v" :value="o.k"
                             :disabled="o.disabled" />
                </el-select>
              </div>
            </th>
            <th class="c-gutter c-gutter-end no-print" v-if="designMode">
              <div class="end-actions">
                <el-button link size="small" title="在末尾加一列" :disabled="reportWriteBusy"
                           @click="insertCol(lastColNo + 1)">＋列</el-button>
                <el-button link size="small" title="在末尾加一行" :disabled="reportWriteBusy"
                           @click="insertRow(lastRowNo + 1)">＋行</el-button>
              </div>
            </th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="!visibleRows.length" class="empty-row">
            <td :colspan="data.cols.length + (designMode ? 2 : 0)">
              <div class="empty-canvas-guide">
                <strong>{{ designMode ? '这是一张空白报表，先搭出第一行和金额列吧' : '这张报表还没有配置项目行' }}</strong>
                <span v-if="designMode">添加项目行与金额列后，点击金额单元格即可在右侧可视化配置取数公式。</span>
                <div v-if="designMode" class="empty-canvas-actions">
                  <el-button type="primary" size="small" :disabled="reportWriteBusy"
                             @click="insertRow(lastRowNo + 1)">＋ 添加第一行</el-button>
                  <el-button v-if="!hasNumericCol" size="small" :disabled="reportWriteBusy"
                             @click="insertCol(lastColNo + 1)">＋ 添加金额列</el-button>
                </div>
              </div>
            </td>
          </tr>
          <tr v-for="row in visibleRows" :key="row.row_no"
              :class="[rowClass(row), { 'is-active-row': designMode && activeRowNo === row.row_no }]">
            <td v-if="designMode" class="c-gutter no-print" @click="selectRowMeta(row, 0)">
              <div class="gutter">
                <span class="addr">{{ row.row_no }}</span>
                <div class="gutter-actions" @click.stop>
                  <el-button link size="small" title="在上面插入一行" :disabled="reportWriteBusy" @click="insertRow(row.row_no)">⊕</el-button>
                  <el-button link size="small" title="删除本行" :disabled="reportWriteBusy" @click="removeRow(row)">✕</el-button>
                  <el-button link size="small" :title="row.bold ? '取消左栏加粗' : '左栏加粗'" :disabled="reportWriteBusy"
                             :type="row.bold ? 'primary' : ''" @click="toggleRow(row, 'bold')">B</el-button>
                  <el-button link size="small" :title="row.hidden ? '取消隐藏' : '隐藏（不参与打印）'" :disabled="reportWriteBusy"
                             :type="row.hidden ? 'warning' : ''" @click="toggleRow(row, 'hidden')">◉</el-button>
                  <el-button link size="small" title="减少左栏缩进" :disabled="reportWriteBusy || row.indent === 0"
                             @click="toggleRow(row, 'indent', -1)">⇤</el-button>
                  <el-button link size="small" title="增加左栏缩进" :disabled="reportWriteBusy" @click="toggleRow(row, 'indent', +1)">⇥</el-button>
                </div>
              </div>
            </td>
            <template v-for="it in rowCells(row)" :key="it.col.col_no">
              <!-- STATIC：项目名。左右各一个 STATIC，靠出现次序分左右：
                   第 1 个读 row.label/indent/bold，第 2 个读 row.style 里的
                   label_right/indent_right/bold_right（后端没有右栏专用的列）。 -->
              <td v-if="it.col.kind === 'STATIC'" class="c-label"
                  :class="[cellClass(row, it), { b: labelBold(row, it.side), 'is-style-focus': designMode && activeRowNo === row.row_no && activeSide === it.side }]"
                  :style="{ width: `${it.col.width}px`, paddingLeft: `${8 + labelIndent(row, it.side) * 16}px` }"
                  @click="designMode && selectRowMeta(row, it.side, it.col)">
                <!-- 左右两栏的项目名存在两个地方：左栏是 row.label，右栏塞在
                     row.style.label_right（后端没有「右栏标题」这个独立字段）。
                     v-model 只能绑一条固定路径，而这里两栏共用同一个输入框，
                     所以拆成「input 时写回本地、change 时落库」两步 —— 少了
                     第一步，el-input 会用旧 modelValue 把新字还原掉。 -->
                <el-input v-if="designMode" :model-value="labelText(row, it.side)"
                          size="small" class="row-label" :disabled="reportWriteBusy"
                          @focus="selectRowMeta(row, it.side, it.col)"
                          @update:model-value="draftSideLabel(row, it.side, $event)"
                          @change="saveSideLabel(row, it.side, $event)" />
                <!-- 右栏标题存在 row.style 里，保存时只更新 label_right，保留行次、缩进、加粗等配置。 -->
                <template v-else>{{ labelText(row, it.side) }}</template>
              </td>
              <!-- LINE_NO：法定行次。STATIC / LINE_NO 属于后端的 NON_FORMULA_KINDS，
                   evaluate() 给它们的 value 恒为 null，内容不在 cells 里，全在 row.style 上。 -->
              <td v-else-if="it.col.kind === 'LINE_NO'" class="c-line"
                  :class="[cellClass(row, it), { editable: designMode }]"
                  :style="{ width: `${it.col.width}px` }"
                  :title="designMode ? '点击在右侧编辑行次与样式' : ''"
                  @click="designMode && selectRowMeta(row, it.side, it.col, true)">
                {{ lineNoOf(row, it.side) }}
              </td>
              <td v-else
                  class="c-num"
                  :class="[
                    cellClass(row, it),
                    {
                      editable: designMode,
                      selected: isEditingCell(row, it.cell),
                      'is-referenced': designMode && referencedAddrs.has(it.cell.addr),
                      'is-pickable': designMode && !!pickTarget,
                      'showing-formula': designMode && showFormulas,
                      error: it.cell.error,
                      dirty: isDirty(row.row_no, it.cell.col_no),
                    },
                  ]"
                  :style="{ width: `${it.col.width}px` }"
                  :title="cellHoverTitle(row, it)"
                  @click="designMode && onCellClick(row, it.cell, it)">
                <span v-if="it.cell.error" class="tag-bad" :title="it.cell.error">!</span>
                <!-- 单元格地址（C1 / D2…）：点格子改公式时要知道自己在哪一格。
                   同样只在设计模式出现 —— 一屏几十个 C1 C2 压在数字上方，
                   看表的人根本不需要，还会把金额读错。 -->
                <span v-if="designMode && it.cell.addr" class="addr no-print">{{ it.cell.addr }}</span>
                <span v-if="designMode && showFormulas" class="cell-formula-text">
                  {{ cellEffectiveFormula(row.row_no, it.cell) || '—' }}
                </span>
                <span v-else class="cell-value-text">
                  {{ it.cell.value !== null && it.cell.value !== undefined ? reportNumber(it.cell.value) : '' }}
                </span>
              </td>
            </template>
            <td v-if="designMode" class="c-gutter c-gutter-end no-print" />
          </tr>
        </tbody>
                </table>
              </div>
            </div>
          </div>
        </div>

        <aside v-if="designMode && inspectorOpen" class="formula-inspector no-print">
          <div class="inspector-tabs">
            <button type="button" class="inspector-tab" :class="{ active: inspectorTab === 'formula' }"
                    @click="inspectorTab = 'formula'">
              <el-icon><MagicStick /></el-icon>公式配置
            </button>
            <button type="button" class="inspector-tab" :class="{ active: inspectorTab === 'style' }"
                    @click="inspectorTab = 'style'">
              <el-icon><Grid /></el-icon>行列样式
            </button>
          </div>

          <template v-if="inspectorTab === 'formula'">
            <div v-if="editing" class="inspector-content">
              <div class="inspector-head">
                <div class="inspector-head-copy">
                  <span class="inspector-kicker">公式编辑器</span>
                  <h3>
                    <span class="cell-badge">{{ editing.addr }}</span>
                    <span class="head-row-label">{{ editing.rowLabel || `第 ${editing.rowNo} 行` }}</span>
                  </h3>
                  <p>
                    {{ editing.colLabel }}（{{ colKindLabel(editing.colKind) }}）·
                    当前值 {{ editing.value !== null && editing.value !== undefined ? reportNumber(editing.value) : '（空）' }}
                  </p>
                </div>
                <div class="inspector-tags">
                  <el-tag v-if="hasUnappliedDraft" size="small" type="primary" effect="plain">待应用</el-tag>
                  <el-tag v-else-if="isDirty(editing.rowNo, editing.colNo)" size="small" type="warning" effect="plain">待保存</el-tag>
                </div>
              </div>

              <el-alert v-if="editing.error" type="error" :closable="false" show-icon class="cell-error-alert"
                        :title="`计算异常：${editing.error}`" />

              <div class="builder-modes">
                <button v-for="mode in BUILDER_TYPES" :key="mode.key" type="button" class="builder-mode"
                        :class="{ active: builderType === mode.key }" @click="switchBuilderMode(mode.key)">
                  <el-icon><component :is="mode.icon" /></el-icon>
                  <span>{{ mode.label }}</span>
                </button>
              </div>

              <div class="builder-body">
                <!-- 1. 多科目加减取数（含期间选择与列口径自动适配） -->
                <div v-if="builderType === 'subject'" class="builder-form">
                  <div class="builder-intro">
                    支持单科目或多科目加减；选上级科目会自动汇总下级末级
                  </div>
                  <div v-if="editingAllowedMeasures" class="col-rule-tip">
                    当前列口径要求：<b>{{ editingAllowedMeasures.join(' / ') }}</b>
                  </div>
                  <div class="chain-list">
                    <div v-for="(item, idx) in builder.subjectItems" :key="idx" class="chain-card">
                      <div class="chain-card-top">
                        <div class="sign-toggle" role="group" aria-label="加减符号">
                          <button type="button" class="sign-btn" :class="{ active: item.sign !== '-' }"
                                  title="加项" @click="item.sign = '+'">+</button>
                          <button type="button" class="sign-btn is-minus" :class="{ active: item.sign === '-' }"
                                  title="减项（如累计折旧）" @click="item.sign = '-'">−</button>
                        </div>
                        <el-select v-model="item.code" filterable clearable size="small"
                                   class="chain-subject-select" placeholder="搜索科目编码或名称">
                          <el-option v-for="s in subjectOptions" :key="s.code" :label="subjectLabel(s)" :value="s.code" />
                        </el-select>
                        <el-button v-if="builder.subjectItems.length > 1" link type="danger" size="small"
                                   title="移除该科目" @click="removeSubjectItem(idx)">
                          <el-icon><Close /></el-icon>
                        </el-button>
                      </div>
                      <div class="chain-card-bottom">
                        <el-select v-model="item.measure" size="small" class="chain-measure">
                          <el-option
                            v-for="m in MEASURE_OPTIONS"
                            :key="m.value"
                            :label="measureOptionLabel(m.value)"
                            :value="m.value"
                          />
                        </el-select>
                        <el-select v-model="item.period" size="small" class="chain-period">
                          <el-option v-for="p in PERIOD_OPTIONS" :key="p.value" :label="p.label" :value="p.value" />
                        </el-select>
                      </div>
                    </div>
                  </div>
                  <el-button size="small" plain type="primary" class="add-item-btn" @click="addSubjectItem">
                    <el-icon><Plus /></el-icon>添加加减科目
                  </el-button>
                </div>

                <!-- 2. 区域合计 -->
                <div v-else-if="builderType === 'sum'" class="builder-form">
                  <div class="builder-intro">把一段连续单元格相加，可点右侧准星直接在表里点选</div>
                  <label class="builder-label">开始单元格</label>
                  <div class="pick-input-row">
                    <el-select v-model="builder.rangeStart" filterable clearable class="builder-input" placeholder="如 C2">
                      <el-option v-for="a in addressOptions" :key="`start-${a.addr}`" :label="addressLabel(a)" :value="a.addr" />
                    </el-select>
                    <el-button size="small" :type="isPicking('rangeStart') ? 'primary' : 'default'"
                               title="在表格中点击选择开始单元格" @click="startPick('rangeStart')">
                      <el-icon><Aim /></el-icon>
                    </el-button>
                  </div>
                  <label class="builder-label">结束单元格</label>
                  <div class="pick-input-row">
                    <el-select v-model="builder.rangeEnd" filterable clearable class="builder-input" placeholder="如 C15">
                      <el-option v-for="a in addressOptions" :key="`end-${a.addr}`" :label="addressLabel(a)" :value="a.addr" />
                    </el-select>
                    <el-button size="small" :type="isPicking('rangeEnd') ? 'primary' : 'default'"
                               title="在表格中点击选择结束单元格" @click="startPick('rangeEnd')">
                      <el-icon><Aim /></el-icon>
                    </el-button>
                  </div>
                </div>

                <!-- 3. 单元格引用 / 多格加减 / 两格乘除 -->
                <div v-else-if="builderType === 'cells'" class="builder-form">
                  <div class="submode-switch">
                    <button type="button" class="submode-btn" :class="{ active: builder.cellsSubMode === 'addsub' }"
                            @click="builder.cellsSubMode = 'addsub'">引用 / 多格加减</button>
                    <button type="button" class="submode-btn" :class="{ active: builder.cellsSubMode === 'muldiv' }"
                            @click="builder.cellsSubMode = 'muldiv'">两格乘除</button>
                  </div>

                  <template v-if="builder.cellsSubMode === 'addsub'">
                    <div class="builder-intro">支持单格引用或任意多格加减（如流动资产合计、营业利润）</div>
                    <div class="chain-list">
                      <div v-for="(item, idx) in builder.cellItems" :key="idx" class="cell-chain-row">
                        <div class="sign-toggle" role="group" aria-label="加减符号">
                          <button type="button" class="sign-btn" :class="{ active: item.sign !== '-' }"
                                  @click="item.sign = '+'">+</button>
                          <button type="button" class="sign-btn is-minus" :class="{ active: item.sign === '-' }"
                                  @click="item.sign = '-'">−</button>
                        </div>
                        <el-select v-model="item.addr" filterable clearable size="small"
                                   class="cell-chain-select" placeholder="选择单元格">
                          <el-option v-for="a in addressOptions" :key="`cell-${idx}-${a.addr}`"
                                     :label="addressLabel(a)" :value="a.addr" />
                        </el-select>
                        <el-button size="small" :type="isPicking('cellItem', idx) ? 'primary' : 'default'"
                                   title="在表格中点选此格" @click="startPick('cellItem', idx)">
                          <el-icon><Aim /></el-icon>
                        </el-button>
                        <el-button v-if="builder.cellItems.length > 1" link type="danger" size="small"
                                   title="移除" @click="removeCellItem(idx)">
                          <el-icon><Close /></el-icon>
                        </el-button>
                      </div>
                    </div>
                    <div class="chain-action-row">
                      <el-button size="small" plain @click="addCellItem">
                        <el-icon><Plus /></el-icon>加一项
                      </el-button>
                      <el-button size="small" :type="isPicking('appendCell') ? 'primary' : 'default'" plain
                                 @click="toggleAppendCellPick">
                        <el-icon><Aim /></el-icon>{{ isPicking('appendCell') ? '停止连续点选' : '点表连续追加' }}
                      </el-button>
                    </div>
                  </template>

                  <template v-else>
                    <div class="builder-intro">对两个单元格做乘法或除法运算</div>
                    <div class="math-row">
                      <el-select v-model="builder.leftRef" filterable clearable placeholder="左边">
                        <el-option v-for="a in addressOptions" :key="`left-${a.addr}`" :label="addressLabel(a)" :value="a.addr" />
                      </el-select>
                      <el-select v-model="builder.operator" class="operator-select">
                        <el-option value="*" label="×" />
                        <el-option value="/" label="÷" />
                      </el-select>
                      <el-select v-model="builder.rightRef" filterable clearable placeholder="右边">
                        <el-option v-for="a in addressOptions" :key="`right-${a.addr}`" :label="addressLabel(a)" :value="a.addr" />
                      </el-select>
                    </div>
                    <div class="chain-action-row">
                      <el-button size="small" :type="isPicking('leftRef') ? 'primary' : 'default'"
                                 @click="startPick('leftRef')"><el-icon><Aim /></el-icon>点选左格</el-button>
                      <el-button size="small" :type="isPicking('rightRef') ? 'primary' : 'default'"
                                 @click="startPick('rightRef')"><el-icon><Aim /></el-icon>点选右格</el-button>
                    </div>
                  </template>
                </div>

                <!-- 4. 条件判断 -->
                <div v-else-if="builderType === 'condition'" class="builder-form">
                  <div class="builder-intro">根据金额是否满足条件，返回不同结果</div>
                  <label class="builder-label">判断单元格</label>
                  <div class="pick-input-row">
                    <el-select v-model="builder.conditionRef" filterable clearable class="builder-input" placeholder="如 C20">
                      <el-option v-for="a in addressOptions" :key="`condition-${a.addr}`" :label="addressLabel(a)" :value="a.addr" />
                    </el-select>
                    <el-button size="small" :type="isPicking('conditionRef') ? 'primary' : 'default'"
                               title="在表格中点击选择判断单元格" @click="startPick('conditionRef')">
                      <el-icon><Aim /></el-icon>
                    </el-button>
                  </div>
                  <div class="condition-row">
                    <el-select v-model="builder.conditionOp" class="condition-op">
                      <el-option v-for="op in CONDITION_OPTIONS" :key="op.value" :label="op.label" :value="op.value" />
                    </el-select>
                    <el-input v-model="builder.conditionValue" placeholder="比较值，如 0" />
                  </div>
                  <div class="condition-row">
                    <span class="condition-label">满足时</span>
                    <el-input v-model="builder.whenTrue" placeholder="单元格地址或数字" />
                  </div>
                  <div class="condition-row">
                    <span class="condition-label">不满足时</span>
                    <el-input v-model="builder.whenFalse" placeholder="单元格地址或数字" />
                  </div>
                </div>

                <!-- 5. 高级公式（带快捷插入工具条） -->
                <div v-else class="builder-form">
                  <div class="builder-intro">保留完整公式语法，可借助下方工具快速插入科目、单元格和函数</div>
                  <div class="advanced-quick-bar">
                    <el-select v-model="quickInsertSubject" filterable clearable size="small"
                               class="quick-subject-select" placeholder="选择科目快速插入"
                               @change="insertQuickSubject">
                      <el-option v-for="s in subjectOptions" :key="s.code" :label="subjectLabel(s)" :value="s.code" />
                    </el-select>
                    <el-button size="small" :type="isPicking('advanced') ? 'primary' : 'default'"
                               title="在表格中点击插入单元格坐标" @click="startPick('advanced')">
                      <el-icon><Aim /></el-icon>点表插格
                    </el-button>
                  </div>
                  <div class="fn-chips">
                    <button v-for="chip in QUICK_SNIPPETS" :key="chip.label" type="button" class="fn-chip"
                            @click="appendAdvancedSnippet(chip.snippet)">{{ chip.label }}</button>
                  </div>
                  <el-input v-model="builder.advancedFormula" type="textarea" :rows="5"
                            placeholder="例如：四舍五入(C20,2)" />
                  <div class="fn-list compact">
                    <div class="fn-title">常用写法</div>
                    <div v-for="f in FN_HELP" :key="f.sig" class="fn"><code>{{ f.sig }}</code><span>{{ f.desc }}</span></div>
                  </div>
                </div>

                <div class="formula-preview">
                  <div class="preview-header">
                    <span class="preview-label">公式预览</span>
                    <span v-if="builtFormula" class="preview-len">{{ builtFormula.length }} 字符</span>
                  </div>
                  <div class="preview-copy">{{ formulaReadableSummary }}</div>
                  <code>{{ builtFormula || '请补全上面的选项' }}</code>
                  <div v-for="(issue, idx) in formulaIssues" :key="idx"
                       class="preview-issue" :class="`is-${issue.level}`">
                    {{ issue.text }}
                  </div>
                </div>
              </div>

              <div class="inspector-actions">
                <!-- 收起面板是「关于这块面板本身」的操作，和「改这一格」不是一回事，
                     所以摆在左边；右边两个按钮继续管当前格子的改动。
                     收起之后画布就铺满整行了（见 report-workspace 的列宽），
                     想调回来点任意金额单元格即可，面板会自己出来。 -->
                <el-button text class="inspector-toggle" @click="inspectorOpen = false">
                  <el-icon><ArrowRight /></el-icon>收起面板
                </el-button>
                <span class="spacer" />
                <el-button text @click="clearFormula" :disabled="!editing?.formula && !isDirty(editing?.rowNo, editing?.colNo)">清空公式</el-button>
                <el-button type="primary" :disabled="!builtFormula || hasFormulaSyntaxError" @click="applyFormula">应用修改</el-button>
              </div>
            </div>
            <div v-else class="inspector-empty">
              <div class="empty-icon"><el-icon><EditPen /></el-icon></div>
              <strong>选择一个金额单元格</strong>
              <span>支持多科目加减、年初期间、多格加减与点表拾取</span>
              <el-button text class="inspector-toggle" @click="inspectorOpen = false">
                <el-icon><ArrowRight /></el-icon>收起面板
              </el-button>
            </div>
          </template>

          <!-- 行列样式页签：补齐双栏右栏样式、法定行次、底纹类型、列宽与结构编辑 -->
          <template v-else>
            <div class="inspector-content style-panel">
              <section v-if="activeRow" class="style-section">
                <div class="style-section-head">
                  <div>
                    <span class="inspector-kicker">当前行设置</span>
                    <h4>第 {{ activeRow.row_no }} 行</h4>
                  </div>
                  <div v-if="isDualColumn" class="side-switch" role="group" aria-label="双栏侧切换">
                    <button type="button" class="side-btn" :class="{ active: activeSide === 0 }"
                            @click="activeSide = 0">左栏</button>
                    <button type="button" class="side-btn" :class="{ active: activeSide === 1 }"
                            @click="activeSide = 1">右栏</button>
                  </div>
                </div>

                <div class="style-grid">
                  <label class="builder-label">{{ isDualColumn ? (activeSide ? '右栏项目名' : '左栏项目名') : '项目名' }}</label>
                  <el-input
                    size="small"
                    :model-value="labelText(activeRow, activeSide)"
                    :disabled="reportWriteBusy"
                    @update:model-value="draftSideLabel(activeRow, activeSide, $event)"
                    @change="saveSideLabel(activeRow, activeSide, $event)"
                  />

                  <div class="style-two-col">
                    <div>
                      <label class="builder-label">缩进层级（0~6）</label>
                      <el-input-number
                        size="small"
                        :model-value="labelIndent(activeRow, activeSide)"
                        :min="0" :max="6"
                        :disabled="reportWriteBusy"
                        class="full-width"
                        @change="updateActiveRowSide('indent', $event)"
                      />
                    </div>
                    <div v-if="hasLineNoCol">
                      <label class="builder-label">{{ isDualColumn ? (activeSide ? '右栏行次' : '左栏行次') : '行次' }}</label>
                      <el-input
                        size="small"
                        v-model="lineNoDraft"
                        placeholder="留空不显示"
                        :disabled="reportWriteBusy"
                        @change="saveActiveRowLineNo"
                      />
                    </div>
                  </div>

                  <label class="builder-label">单元格底纹 / 性质</label>
                  <el-select size="small" :model-value="activeSideKind" :disabled="reportWriteBusy"
                             class="full-width" @change="updateActiveRowSide('kind', $event)">
                    <el-option value="ITEM" label="普通项目（白底）" />
                    <el-option value="SHADE" label="段标题 / 总计（灰底）" />
                    <el-option value="HEAD" label="段标题（无底纹）" />
                    <el-option value="CHECK" label="平衡校验行（浅绿底）" />
                  </el-select>

                  <div class="style-switches">
                    <el-checkbox :model-value="labelBold(activeRow, activeSide)" :disabled="reportWriteBusy"
                                 @change="updateActiveRowSide('bold', $event)">
                      {{ isDualColumn ? (activeSide ? '右栏项目加粗' : '左栏项目加粗') : '整行加粗' }}
                    </el-checkbox>
                    <el-checkbox :model-value="!!activeRow.hidden" :disabled="reportWriteBusy"
                                 @change="updateActiveRowHidden($event)">
                      隐藏该行（不参与查看和打印）
                    </el-checkbox>
                  </div>

                  <div class="style-row-actions">
                    <el-button size="small" :disabled="reportWriteBusy" @click="insertRow(activeRow.row_no)">
                      上方插行
                    </el-button>
                    <el-button size="small" :disabled="reportWriteBusy" @click="insertRow(activeRow.row_no + 1)">
                      下方插行
                    </el-button>
                    <el-button size="small" type="danger" plain :disabled="reportWriteBusy"
                               @click="removeRow(activeRow)">
                      删本行
                    </el-button>
                  </div>
                </div>
              </section>
              <div v-else class="style-placeholder">
                点击表格中的任意行，可在此调整左/右栏项目名、缩进、行次与底纹
              </div>

              <section v-if="activeCol" class="style-section">
                <div class="style-section-head">
                  <div>
                    <span class="inspector-kicker">当前列设置</span>
                    <h4>{{ activeCol.letter }} 列 · {{ activeCol.label }}</h4>
                  </div>
                  <el-tag size="small" effect="plain" type="info">{{ colKindLabel(activeCol.kind) }}</el-tag>
                </div>

                <div class="style-grid">
                  <label class="builder-label">列宽（60~600 px）</label>
                  <div class="width-control">
                    <el-input-number
                      size="small"
                      v-model="colWidthDraft"
                      :min="60" :max="600" :step="10"
                      :disabled="reportWriteBusy"
                      @change="saveActiveColWidth"
                    />
                    <div class="width-presets">
                      <button v-for="w in [90, 120, 160, 220]" :key="w" type="button"
                              class="width-chip" :class="{ active: Number(activeCol.width) === w }"
                              :disabled="reportWriteBusy" @click="applyColWidthPreset(w)">{{ w }}</button>
                    </div>
                  </div>

                  <div class="style-row-actions">
                    <el-button v-if="activeCol.col_no > 1" size="small" :disabled="reportWriteBusy"
                               @click="insertCol(activeCol.col_no)">左侧插列</el-button>
                    <el-button size="small" :disabled="reportWriteBusy"
                               @click="insertCol(activeCol.col_no + 1)">右侧插列</el-button>
                    <el-button v-if="!isFixedCol(activeCol)" size="small" type="danger" plain
                               :disabled="reportWriteBusy" @click="removeCol(activeCol)">删本列</el-button>
                  </div>
                </div>
              </section>

              <div class="inspector-actions">
                <el-button text class="inspector-toggle" @click="inspectorOpen = false">
                  <el-icon><ArrowRight /></el-icon>收起面板
                </el-button>
                <span class="spacer" />
              </div>
            </div>
          </template>
        </aside>
      </div>
    </div>

    <!-- 新建 / 复制报表模板弹窗 -->
    <ReportTemplateDialog
      v-model="templateDialog.visible"
      :mode="templateDialog.mode"
      :source="templateDialog.source"
      :templates="allTemplates"
      @created="onTemplateCreated"
    />

    <!-- 打印不直接出纸：先弹窗选模板和纸型、看预览，确认了才打 -->
    <PrintDialog
      v-model="printVisible"
      :book-id="store.bookId"
      :path="printPath"
      scope="REPORT"
      :params="printParams"
      title="打印财务报表"
    />
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useExternalChange } from '@/composables/useExternalChange'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Aim, ArrowRight, CircleCheckFilled, Close, DataAnalysis, Delete,
  DocumentCopy, Download, EditPen, FullScreen, Grid, MagicStick,
  MoreFilled, Operation, Plus, Reading, Tools, TrendCharts, ZoomIn, ZoomOut,
} from '@element-plus/icons-vue'
import * as api from '@/api/report'
import * as subjectApi from '@/api/subject'
import { downloadFile } from '@/api/print'
import PrintDialog from '@/components/PrintDialog.vue'
import ReportTemplateDialog from '@/components/ReportTemplateDialog.vue'
import { useLatestLoad } from '@/composables/useLatestLoad'
import { useSessionStore } from '@/stores/session'
import { reportNumber } from '@/utils/format'
import { visibleTemplates } from '@/utils/reportTemplates'
import { MAX_SCALE, MIN_SCALE, clampScale, fitScale, naturalWidth } from '@/utils/canvasZoom'
import {
  MEASURE_OPTIONS,
  PERIOD_OPTIONS,
  allowedMeasuresForKind,
  buildFormulaFromState,
  checkFormulaIssues,
  createEmptyBuilderState,
  defaultSubjectSpecForKind,
  describeFormula,
  extractReferencedAddrs,
  parseFormulaToBuilder,
} from '@/utils/reportFormulaBuilder'

const store = useSessionStore()
const route = useRoute()
const router = useRouter()

const allTemplates = ref([])
const templateId = ref(Number(route.params.templateId || 0))
const template = ref(null)
const data = ref({ rows: [], cols: [], errors: [] })
/** 只认最新一趟：期间/模板切换时，旧响应不许覆盖新数据（见 composables/useLatestLoad）。 */
const { loading, error: loadError, run, isStale } = useLatestLoad('report/render')
const designMode = ref(false)
/** 公式面板默认展开（收起是为了给画布让宽度），点金额单元格会自动展开回来。 */
const inspectorOpen = ref(true)
const inspectorTab = ref('formula')
const showFormulas = ref(false)
const editing = ref(null)
const dirty = reactive({})
const subjectOptions = ref([])
/** 上级科目取的是它下面所有末级的和，和末级不是一回事，标出来免得选错。 */
const subjectLabel = (s) => (s.is_leaf === false ? `${s.code} · ${s.name} · 上级` : `${s.code} · ${s.name}`)
const subjectMap = computed(() => new Map(subjectOptions.value.map((s) => [s.code, s])))

const CONDITION_OPTIONS = [
  { value: '>', label: '大于' }, { value: '>=', label: '大于等于' },
  { value: '=', label: '等于' }, { value: '<=', label: '小于等于' },
  { value: '<', label: '小于' }, { value: '<>', label: '不等于' },
]
const BUILDER_TYPES = [
  { key: 'subject', label: '取科目', icon: DataAnalysis },
  { key: 'sum', label: '合计范围', icon: Operation },
  { key: 'cells', label: '单元格计算', icon: MagicStick },
  { key: 'condition', label: '条件判断', icon: CircleCheckFilled },
  { key: 'advanced', label: '高级公式', icon: EditPen },
]
const QUICK_SNIPPETS = [
  { label: '合计(:)', snippet: '合计(C2:C10)' },
  { label: 'IF(,,)', snippet: 'IF(C10>0,C10,0)' },
  { label: '四舍五入(,2)', snippet: '四舍五入(C10,2)' },
  { label: 'ABS()', snippet: 'ABS(C10)' },
  { label: 'MAX(,)', snippet: 'MAX(C10,0)' },
]
const builderType = ref('subject')
const builder = reactive(createEmptyBuilderState('FORMULA'))
const quickInsertSubject = ref('')

// 画布点选单元格拾取目标：{ field, index?, continuous? } | null
const pickTarget = ref(null)
// 当前选中行 / 栏 / 列（用于行列高亮与右侧「行列样式」面板）
const activeRowNo = ref(null)
const activeColNo = ref(null)
const activeSide = ref(0)
const lineNoDraft = ref('')
const colWidthDraft = ref(120)

const templateDialog = reactive({
  visible: false,
  mode: 'create',
  source: null,
})

/* ── 口径标注（审计 P1-15 的前端一半）─────────────────────────────
 * 账簿引擎有两个**刻意不同**的取数口径：for_ledger（含结转凭证，
 * 总账 / 科目余额表 / 打印导出用它）与 for_report（损益取数排除结转凭证，
 * 否则月度结转之后损益类本期净额恒为 0）。差额**恰好是结转凭证金额**。
 *
 * 这不是 bug，但必须让人看得见：后端已经把信号发过来了
 * （cols[].excludes_carry_forward / notices / carry_forward_period_amount），
 * 这一段只负责把它们**说出来**。没有它，README 开头那句
 * 「不存在某个报表和总账对不上」在界面上是查证的 —— 用户只会得出
 * 「这个报表算错了」的结论。
 *
 * 说法放在哪里：表头上那个「不含结转」角标已按用户批注撤掉（表头挂一排
 * 标签，看表的人先看到标签、看不到报表）。口径改由两处承担 ——
 * 列头 title（悬停可见）与表头下方的 notices（本期真结转过时明说）。 */
const COL_CALIBER_HINT = '本期金额（不含结转损益）：这一列按损益口径取数，'
  + '已排除本期结转凭证。与总账 / 科目余额表的差额 = 本期结转凭证金额，不是算错。'

const noticeType = (n) => (n.level === 'error' ? 'error' : n.level === 'warning' ? 'warning' : 'info')
/** 「本期金额 / 本年累计」这种列名，提示里好让人一眼对上号 */
const colNameOf = (colNos = []) =>
  data.value.cols.filter((c) => colNos.includes(c.col_no)).map((c) => `「${c.label}」`).join('、')
/** 列头 title：损益口径的那几列，说清楚它跟账簿差在哪（悬停可见） */
const colTitle = (c) => (c.excludes_carry_forward ? `${c.label}｜${COL_CALIBER_HINT}` : '')

const lastRowNo = computed(() => Math.max(0, ...data.value.rows.map((r) => r.row_no)))
const lastColNo = computed(() => Math.max(1, ...data.value.cols.map((c) => c.col_no)))

/** 列号 -> 字母（A=1, B=2 …）。公式里写的就是这个，界面上必须看得见。 */
function letterOf(colNo) {
  let n = colNo, s = ''
  while (n > 0) { const r = (n - 1) % 26; s = String.fromCharCode(65 + r) + s; n = Math.floor((n - 1) / 26) }
  return s
}

const COL_KINDS = {
  FORMULA: '按单元格公式',
  BALANCE_CLOSING: '期末余额',
  BALANCE_OPENING: '年初余额',
  PERIOD_AMOUNT: '本期金额',
  YTD_AMOUNT: '本年累计',
  PERIOD_DEBIT: '本期借方',
  PERIOD_CREDIT: '本期贷方'
}
/** STATIC / LINE_NO 是报表形态的一部分、不是取数口径：后端 update_col 的
 *  COL_KINDS 里没有它们，改成这两种 kind 会被 400 挡掉。
 *  但列已经是这两种时，下拉必须显示得出中文名，否则 el-select 只能显示
 *  英文原文。所以补一个**禁用**选项：看得见、选不动。 */
const COL_KINDS_FIXED = { STATIC: '项目名（固定）', LINE_NO: '行次（固定）' }
function colKindOptions(col) {
  const opts = Object.entries(COL_KINDS).map(([k, v]) => ({ k, v, disabled: false }))
  if (COL_KINDS_FIXED[col.kind]) opts.push({ k: col.kind, v: COL_KINDS_FIXED[col.kind], disabled: true })
  return opts
}
const colKindLabel = (kind) => COL_KINDS[kind] || COL_KINDS_FIXED[kind] || kind || '按单元格公式'

const KIND_STATIC = 'STATIC'
const KIND_LINE_NO = 'LINE_NO'
const isFixedCol = (col) => col?.kind === KIND_STATIC || col?.kind === KIND_LINE_NO
const hasNumericCol = computed(() => data.value.cols.some((c) => !isFixedCol(c)))
const isDualColumn = computed(() => data.value.cols.filter((c) => c.kind === KIND_STATIC).length >= 2)
const hasLineNoCol = computed(() => data.value.cols.some((c) => c.kind === KIND_LINE_NO))

/**
 * 口径下拉旁边的说明。
 *
 *  「项目名（固定）」这个措辞会被读成「整列锁死」，而用户想改的恰恰是这一列
 *  的名字 —— 于是去找哪里能改、没找到，就以为不能改。与其让人自己试出来，
 *  不如把「哪部分能改」直接说清楚：列名在上面那个输入框、每一行的项目名在
 *  表体里，两处都能改。
 */
function colKindHint(col) {
  if (col.kind === KIND_STATIC) {
    return '项目名列是报表的「形态」而不是取数口径，所以口径改不了它。列名在上面那个输入框、每一行的项目名在表体的输入框里，都能改。'
  }
  if (col.kind === KIND_LINE_NO) {
    return '行次列是报表的「形态」，填法定行次，口径改不了。列名在上面那个输入框里能改。'
  }
  // 改 kind 只改「这一列声明算什么」，不会改已有公式里的取数口径（审计 F07：
  // 悄悄改用户公式比拒绝更糟）。两者不一致时后端会整批拒绝并说明是哪一格。
  return '这一列取数用的口径。改它不会改这一列已有的公式；两者不一致时保存会被拒绝，请先把公式改成同一口径。项目名与行次不在其中，它们是报表形态，填项目与法定行次。'
}

/** 表头和表体共用的列清单，顺序与 data.cols 完全一致。
 * side 表示「这是左栏还是右栏」：STATIC / LINE_NO 在双栏表里各出现两次，
 * 靠**出现次序**分左右而不是靠 col_no —— 设计模式里插删列会改 col_no，
 * 写死列号迟早把「负债和所有者权益」画到「资产」那一侧去。 */
const colLayout = computed(() => {
  let s = 0, l = 0
  return data.value.cols.map((col) => {
    if (col.kind === KIND_STATIC) return { col, side: s++ }
    if (col.kind === KIND_LINE_NO) return { col, side: l++ }
    return { col, side: s > 1 ? 1 : 0 }
  })
})

// 设计模式要看得到隐藏行（否则没法取消隐藏），查看模式则不显示
const hiddenRowCount = computed(() => data.value.rows.filter((r) => r.hidden).length)
const visibleRows = computed(() =>
  designMode.value ? data.value.rows : data.value.rows.filter((r) => !r.hidden))

/** 一行按列顺序摊平：每个列位置都带 { col, side, cell }，
 * 数值格的 cell 额外挂上地址（B5）和脏键，供点开改公式与「已保存」角标用。 */
function rowCells(row) {
  const byNo = new Map(row.cells.map((c) => [c.col_no, c]))
  return colLayout.value.map(({ col, side }) => {
    const src = byNo.get(col.col_no)
    const numeric = col.kind !== KIND_STATIC && col.kind !== KIND_LINE_NO
    return {
      col,
      side,
      cell: src
        ? { ...src, addr: numeric ? letterOf(col.col_no) + row.row_no : '',
            dirtyKey: `${row.row_no}:${col.col_no}` }
        : { col_no: col.col_no, label: col.label, value: null, formula: '', error: '',
            addr: numeric ? letterOf(col.col_no) + row.row_no : '',
            dirtyKey: `${row.row_no}:${col.col_no}` }
    }
  })
}

// 右栏（负债和所有者权益那半）的项目名、行次、缩进、加粗都只存在于 row.style
const labelText = (row, side) => (side ? row.style?.label_right : row.label) ?? ''
const labelIndent = (row, side) => (side ? row.style?.indent_right || 0 : row.indent || 0)
const labelBold = (row, side) => (side ? !!row.style?.bold_right : !!row.bold)
const lineNoOf = (row, side) => (side ? row.style?.line_right : row.style?.line_left) ?? ''

/** 这一「半」的行性质。资产负债表的同一行两侧常常不同性质：第 16 行左边是
 * 「流动资产合计」（要加粗压灰），右边是「递延收益」（普通项目）。
 * 后端因此把 kind 拆成了 kind_left / kind_right，只在两半都是同一个性质时才
 * 沿用行级的 style.kind（利润表那类单栏模板就是这种）。 */
const sideKind = (row, side) => row.style?.[side ? 'kind_right' : 'kind_left'] || row.style?.kind || ''

/** 一整行空掉的半边不参与行性质的着色 —— 资产负债表右半到「负债和所有者权益
 * 总计」就结束了，下面几行右半全是空格子，不挡一下就会跟着左半一起压灰。 */
const sideFilled = (row, side) => (side
  ? !!(row.style?.label_right) || row.style?.line_right != null
  : !!row.label || row.style?.line_left != null)

/** 逐格着色，而不是整行一个类。段标题 / 合计的观感只覆盖它自己那一半，
 * 与打印渲染器（printing/template.py 的 td.section / td.total）同一个口径。 */
const sideClass = (row, side) => {
  if (!sideFilled(row, side)) return ''
  const kind = sideKind(row, side)
  // 官方模板只有 7 个灰格（四个段标题 + 负债合计 / 资产总计 /
  // 负债和所有者权益（或股东权益）总计），表体通篇没有粗体。
  return kind === 'SHADE' ? 'is-shade' : kind === 'CHECK' ? 'is-check' : ''
}

const rowClass = (row) => ({
  bold: !!row.bold,
  'is-hidden': !!row.hidden
})

/** 该格所属那一半的行性质类。gutter（行号/操作按钮）不属于任何一半，不着色。 */
const cellClass = (row, it) => sideClass(row, it.side)

const isDirty = (rowNo, colNo) => dirty[`${rowNo}:${colNo}`] !== undefined
const dirtyCount = computed(() => Object.keys(dirty).length)

const cellEffectiveFormula = (rowNo, cell) => {
  const key = `${rowNo}:${cell.col_no}`
  return dirty[key] !== undefined ? dirty[key] : (cell.formula || '')
}

const FN_HELP = [
  { sig: '("1001","期末余额")', desc: '取科目余额/发生额，上级科目会加总它下面所有末级；可带第 3 参数 {{年初}} / {{上期}} / {{年末}}' },
  { sig: '合计(B2:B8)', desc: '单元格区域求和' },
  { sig: 'IF(B10>0,B10,0)', desc: '条件判断' },
  { sig: '四舍五入(B10,2)', desc: '四舍五入到指定位数' },
  { sig: 'B9+B16', desc: '单元格加减；支持 + - * / 与比较运算' },
]

const addressOptions = computed(() => {
  const out = []
  for (const row of data.value.rows) {
    for (const it of rowCells(row)) {
      if (!it.cell.addr) continue
      out.push({ addr: it.cell.addr, value: it.cell.value, rowLabel: labelText(row, it.side), colLabel: it.col.label })
    }
  }
  return out
})
const addrMap = computed(() => new Map(addressOptions.value.map((a) => [a.addr, a])))
const addressLabel = (a) => `${a.addr} · ${a.rowLabel || '未命名'}${a.value !== null && a.value !== undefined ? ` · ${reportNumber(a.value)}` : ''}`

const builtFormula = computed(() => buildFormulaFromState(builderType.value, builder))
const editingAllowedMeasures = computed(() => allowedMeasuresForKind(editing.value?.colKind))
const measureOptionLabel = (measure) => {
  const allowed = editingAllowedMeasures.value
  if (!allowed) return measure
  return allowed.includes(measure) ? `${measure}（符合本列口径）` : measure
}
const formulaIssues = computed(() => checkFormulaIssues(builtFormula.value, editing.value?.colKind))
const hasFormulaSyntaxError = computed(() => formulaIssues.value.some((i) => i.level === 'error'))
const formulaReadableSummary = computed(() =>
  describeFormula(builtFormula.value, { subjectMap: subjectMap.value, addrMap: addrMap.value }))

/** 当前正在编辑的格子是否已有合法但尚未点「应用修改」的草稿。 */
const hasUnappliedDraft = computed(() => {
  if (!designMode.value || !editing.value) return false
  const next = builtFormula.value
  if (!next || hasFormulaSyntaxError.value) return false
  return next !== String(editing.value.formula || '').trim()
})
const pendingSaveCount = computed(() => {
  if (!hasUnappliedDraft.value || !editing.value) return dirtyCount.value
  return isDirty(editing.value.rowNo, editing.value.colNo) ? dirtyCount.value : dirtyCount.value + 1
})

/** 当前正在编辑公式引用到的所有单元格地址，用于在画布上实时高亮。 */
const referencedAddrs = computed(() => {
  if (!designMode.value || !editing.value) return new Set()
  const src = builtFormula.value || editing.value.formula || ''
  return new Set(extractReferencedAddrs(src))
})

function cellHoverTitle(row, it) {
  const f = cellEffectiveFormula(row.row_no, it.cell)
  if (it.cell.error) return `计算异常：${it.cell.error}${f ? `\n公式：${f}` : ''}`
  if (!f) return designMode.value ? '点击配置公式' : ''
  if (!designMode.value) return f
  const summary = describeFormula(f, { subjectMap: subjectMap.value, addrMap: addrMap.value })
  return `${summary}\n公式：${f}`
}

const activeRow = computed(() => data.value.rows.find((r) => r.row_no === activeRowNo.value) || null)
const activeCol = computed(() => data.value.cols.find((c) => c.col_no === activeColNo.value) || null)
const activeSideKind = computed(() => {
  if (!activeRow.value) return 'ITEM'
  return sideKind(activeRow.value, activeSide.value) || 'ITEM'
})

watch([activeRow, activeSide], ([row, side]) => {
  lineNoDraft.value = row ? String(lineNoOf(row, side) ?? '') : ''
})
watch(activeCol, (col) => {
  colWidthDraft.value = Number(col?.width) || 120
})

function onDesignToggle() {
  if (designMode.value) load()
}

/**
 * 进设计模式前，把「要改的那张表」变成本账套自己的一份。
 *
 * 系统内置的资产负债表/利润表是**所有账套共用的原版**（后端 `book_id` 为
 * 空），直接改会立刻扩散到别的账套 —— 那正是「报表应该跟账套绑定」要避免的。
 * 所以点「设计报表」时先调 fork：要改内置表就复制一份到本账套，改那份。
 * 已经在本账套的报表后端原样返回同一个 id，不会重复复制。
 *
 * **URL 必须跟着换**。`/reports/:id` 是同一个路由，`router-view` 不会重新
 * 挂载，只改 `templateId` 的话地址栏还指着原版；用户刷新一下就回到没改过
 * 的原版上，看上去就是「改动没保存」。换掉地址栏，刷新才是同一个东西。
 */
async function ensureOwnCopy(context = reportCopyContext()) {
  if (!context.templateId
      || !context.bookId
      || !sameReportCopyContext(context)) return false
  const forked = await api.forkTemplate(context.templateId, context.bookId)
  if (!sameReportCopyContext(context)) return false
  if (forked.id === context.templateId) return true
  const forkedContext = { ...context, templateId: forked.id }
  templateId.value = forked.id
  router.replace(`/reports/${forked.id}`)
  // 列表里那条也要换成副本：基线和副本同 code 并存时，列表按「副本优先」
  // 去重，不重取的话下拉里那一项会变回基线。
  const items = await api.templates(context.bookId)
  if (!sameReportCopyContext(forkedContext)) return false
  allTemplates.value = visibleTemplates(items, forked.id)
  return true
}

async function toggleDesignMode() {
  const entering = !designMode.value
  // 右侧公式面板一出现，画布会立刻变窄；设计模式必须重新铺满，
  // 不能因为用户之前手动缩放过就留着横向裁切。
  if (entering) fitMode.value = true
  designMode.value = entering
  if (!entering) {
    editing.value = null
    onDesignToggle()
    return
  }
  try {
    if (!await ensureOwnCopy()) {
      designMode.value = false
      return
    }
  } catch {
    // fork 失败就不进设计模式：进去了改的每一格都会被后端拒（基线只读），
    // 用户看到的是「打得进去、存不住」。不如一开始就不开。
    designMode.value = false
    return
  }
  onDesignToggle()
}

/** 退出设计或切表前若有未保存公式，先二次确认，避免改了一半被无声清空。 */
async function confirmDiscardUnsaved(actionLabel = '继续操作') {
  const count = pendingSaveCount.value
  if (!count) return true
  return ElMessageBox.confirm(
    `还有 ${count} 处公式修改尚未保存，确定放弃这些修改并${actionLabel}吗？`,
    '有未保存的公式',
    { type: 'warning', confirmButtonText: '放弃修改', cancelButtonText: '留下保存' }
  ).then(() => true).catch(() => false)
}

async function handleDesignModeClick() {
  if (designMode.value) {
    if (!await confirmDiscardUnsaved('退出设计模式')) return
    cancelPick()
    showFormulas.value = false
    dirtyKeysReset()
  }
  await toggleDesignMode()
}

function resetDesignSelection() {
  cancelPick()
  editing.value = null
  activeRowNo.value = null
  activeColNo.value = null
}

async function handleTemplateChange(id) {
  if (id === templateId.value) return
  if (!await confirmDiscardUnsaved('切换报表')) return
  resetDesignSelection()
  templateId.value = id
  onTemplateChange(id)
}

function handleSaveClick() {
  // 顶栏直接点「保存」时，若当前正在编辑的格已有合法改动但用户忘了先点「应用修改」，
  // 自动替它落入待保存区再一起提交，免得少存最后一格。
  if (hasUnappliedDraft.value && editing.value) {
    dirty[`${editing.value.rowNo}:${editing.value.colNo}`] = builtFormula.value
    editing.value.formula = builtFormula.value
  }
  return saveAll()
}

function onTemplateCommand(command) {
  if (command === 'copy') {
    if (!template.value) return
    templateDialog.mode = 'copy'
    templateDialog.source = template.value
    templateDialog.visible = true
    return
  }
  if (command === 'create') {
    templateDialog.mode = 'create'
    templateDialog.source = null
    templateDialog.visible = true
    return
  }
  if (command === 'rename') {
    void renameTemplate()
    return
  }
  if (command === 'delete') {
    void deleteCurrentTemplate()
  }
}

async function onTemplateCreated({ template: created, openAfter, enterDesign }) {
  const bookId = store.bookId
  if (!bookId || !viewAlive) return
  try {
    const items = await api.templates(bookId)
    if (!viewAlive || store.bookId !== bookId) return
    allTemplates.value = visibleTemplates(items, created?.id || templateId.value)
  } catch {
    // 列表刷新失败不阻塞打开新表
  }
  if (openAfter && created?.id) {
    cancelPick()
    editing.value = null
    dirtyKeysReset()
    templateId.value = created.id
    router.replace(enterDesign ? `/reports/${created.id}?design=1` : `/reports/${created.id}`)
    await load()
    if (enterDesign && !designMode.value && viewAlive) {
      await toggleDesignMode()
    }
  }
}

// ------------------------------------------------------------------ 画布缩放

/* 报表能到几十列几百行，设计模式还要在表头塞列名输入框和口径下拉。塞在卡片
 * 里就只能横着拖着看，一半内容在屏幕外 —— 也就是用户说的「挤压」。
 *
 * 做法照搬「打印模板」的舞台：表格按**自然尺寸**排版，外层整体缩放。
 *
 * 关键在两层结构。transform 不改变布局盒 —— 只给表格加 transform 的话，
 * 滚动容器仍按**未缩放**的尺寸算可滚范围，缩到 50% 时右边空出一大片，
 * 放大到 200% 时底部会被截断。所以：
 *
 *   .table-scroll   唯一的滚动容器
 *     .canvas-box   按「缩放后」的尺寸占位（宽度和高度都乘 scale）
 *       .canvas-zoom  绝对定位，固定按自然宽度排版，transform 在这里
 *         table.report-table
 *
 * .canvas-zoom 的宽度必须是**未缩放的可用宽度**，表格才能维持今天的排版
 * 结果 —— 不然缩放一次表格就重排一次，字会跟着折行，量出来的高度也跟着跳。
 *
 * 而 .canvas-box 的宽高取自 table 自己的 offsetWidth/offsetHeight：表格
 * 内容比容器宽时（设计模式就是如此）offsetWidth 才是真实的内容宽度，用容器
 * 宽度占位会把溢出部分裁掉，横向滚动就没了。offsetWidth 不受 transform
 * 影响，所以缩放中读到的一直是自然尺寸。 */
const scrollHost = ref(null)
const zoomLayer = ref(null)
const tableEl = ref(null)
const scale = ref(1)
/** 进入页面即适应宽度；手动缩放后退出，再点按钮可重新跟随容器。 */
const fitMode = ref(true)
/** 滚动容器的可用宽度（扣掉内边距），也就是表格按 100% 排版时的宽度 */
const availW = ref(0)
/** 表格未缩放时的真实尺寸，用来做缩放后的占位 */
const tableBox = reactive({ w: 0, h: 0 })

/**
 * 表格的自然宽度下限：各列模板自带的列宽之和。
 * 规则和「为什么非有不可」都写在 canvasZoom.js 的 naturalWidth 上。
 */
const tableMinWidth = computed(() => naturalWidth(data.value.cols))

const canvasBoxStyle = computed(() => {
  // 还没量到就交回给常规流：宁可一帧没缩放，也不要先塌成 0 高度
  if (!tableBox.w) return {}
  // 宽度和高度都向上取整并留 1px 余量：canvas-box 是 overflow:hidden，
  // 而缩放后的边界常常落在半个像素上，四舍五入到下界会啃掉表格最后一根线。
  return {
    width: `${Math.ceil(tableBox.w * scale.value)}px`,
    height: `${Math.ceil(tableBox.h * scale.value) + 1}px`,
  }
})
const zoomLayerStyle = computed(() => ({
  width: `${availW.value}px`,
  transform: `scale(${scale.value})`,
}))

/** 滚动容器扣掉自身内边距后的可用宽度。 */
function hostAvailWidth() {
  const h = scrollHost.value
  if (!h) return 0
  const cs = getComputedStyle(h)
  return Math.max(0, h.clientWidth - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0))
}

/**
 * 量一次画布。
 *
 * 宽度变了要**等 DOM 真的更新完再量第二遍**。层宽是由 availW 决定的，而 Vue
 * 更新 DOM 是异步的：改完 availW 就直接量表，量到的还是上一版布局 —— 收起
 * 公式面板后画布变宽，按旧宽度算出的缩放比会大到 130% 还不止，而且因为
 * availW 之后不再变化，永远不会再被纠正回来。
 */
function measure() {
  const table = tableEl.value
  if (!table) return
  const w = hostAvailWidth()
  if (w !== availW.value) {
    availW.value = w
    nextTick(measure)
    return
  }
  if (table.offsetWidth !== tableBox.w) tableBox.w = table.offsetWidth
  if (table.offsetHeight !== tableBox.h) tableBox.h = table.offsetHeight
  // 适应宽度是「一直铺满」而不是「量一次就定死」：窗口缩放、面板收起、
  // 甚至某一列内容变长导致自然宽度变了，都得跟着重算。
  if (fitMode.value) fitToWidth()
}

function fitToWidth() {
  // 分母是表格自己的内容宽。用容器宽当分母的话，表格一铺满比值就是 1，
  // 这个按钮点了永远停在 100%，看着「能用」其实什么也没做。
  const next = fitScale(hostAvailWidth(), tableEl.value?.offsetWidth || 0)
  if (next === null) return          // 量不出来就保持原档，别写个 1 进去
  fitMode.value = true
  scale.value = next
}

function zoomBy(d) {
  fitMode.value = false
  scale.value = clampScale(scale.value + d)
}

function resetZoom() {
  fitMode.value = false
  scale.value = 1
}

/** Ctrl/⌘ + 滚轮：和打印预览一个手势习惯，捏着滚轮直接缩放画布。 */
function onWheel(e) {
  if (!e.ctrlKey && !e.metaKey) return
  e.preventDefault()
  fitMode.value = false
  scale.value = clampScale(scale.value + (e.deltaY < 0 ? 0.1 : -0.1))
}

function onKeydown(e) {
  if (e.key === 'Escape' && pickTarget.value) {
    cancelPick()
  }
}

function onBeforeUnload(e) {
  if (pendingSaveCount.value > 0) {
    e.preventDefault()
    e.returnValue = ''
  }
}

let canvasRO = null
onMounted(() => {
  measure()
  window.addEventListener('keydown', onKeydown)
  window.addEventListener('beforeunload', onBeforeUnload)
  if (typeof ResizeObserver === 'undefined') return
  canvasRO = new ResizeObserver(() => measure())
  // 容器宽度变了要重算；表格高度变了要重算占位。少观察一个都会留下
  // 「窗口拉大了表还是那么宽」「加了行下面被截掉」这种半截状态。
  if (scrollHost.value) canvasRO.observe(scrollHost.value)
  if (zoomLayer.value) canvasRO.observe(zoomLayer.value)
})
onBeforeUnmount(() => {
  viewAlive = false
  canvasRO?.disconnect()
  canvasRO = null
  window.removeEventListener('keydown', onKeydown)
  window.removeEventListener('beforeunload', onBeforeUnload)
})

onBeforeRouteLeave(async () => {
  if (!pendingSaveCount.value) return true
  return confirmDiscardUnsaved('离开当前报表')
})

/** 换模板、切设计模式、行高变化都会改表格尺寸，量一次。
 *  flush:'post' 保证量的时候 DOM 已经更新完 —— 否则量到的还是上一版的表。 */
watch([data, designMode, showFormulas], () => measure(), { flush: 'post' })

// ------------------------------------------------------------------ 单元格与公式拾取

const pickBannerText = computed(() => {
  const t = pickTarget.value
  if (!t) return ''
  if (t.field === 'appendCell') return '连续点选模式：依次点击表格中的金额格将其加入加减链，完成后点右侧取消或按 Esc'
  if (t.field === 'rangeStart') return '请在表格中点击作为「开始单元格」的金额格'
  if (t.field === 'rangeEnd') return '请在表格中点击作为「结束单元格」的金额格'
  if (t.field === 'advanced') return '请在表格中点击要插入到高级公式中的金额格'
  return '请在表格中点击要引用的金额单元格（按 Esc 取消）'
})

function startPick(field, index = null, continuous = false) {
  if (isPicking(field, index)) {
    cancelPick()
    return
  }
  pickTarget.value = { field, index, continuous }
}

function toggleAppendCellPick() {
  if (isPicking('appendCell')) {
    cancelPick()
  } else {
    pickTarget.value = { field: 'appendCell', index: null, continuous: true }
  }
}

function isPicking(field, index = null) {
  return !!pickTarget.value
    && pickTarget.value.field === field
    && (index === null || pickTarget.value.index === index)
}

function cancelPick() {
  pickTarget.value = null
}

function applyPickedAddr(addr) {
  const target = pickTarget.value
  if (!target || !addr) return
  if (target.field === 'rangeStart') {
    builder.rangeStart = addr
  } else if (target.field === 'rangeEnd') {
    builder.rangeEnd = addr
  } else if (target.field === 'leftRef') {
    builder.leftRef = addr
  } else if (target.field === 'rightRef') {
    builder.rightRef = addr
  } else if (target.field === 'conditionRef') {
    builder.conditionRef = addr
  } else if (target.field === 'cellItem' && target.index !== null && builder.cellItems[target.index]) {
    builder.cellItems[target.index].addr = addr
  } else if (target.field === 'appendCell') {
    const firstEmpty = builder.cellItems.find((item) => !item.addr)
    if (firstEmpty) {
      firstEmpty.addr = addr
    } else {
      builder.cellItems.push({ sign: '+', addr })
    }
  } else if (target.field === 'advanced') {
    const cur = builder.advancedFormula.trim()
    builder.advancedFormula = cur ? `${cur}+${addr}` : addr
  }
  if (!target.continuous) cancelPick()
}

function onCellClick(row, cell, item) {
  // 面板收着的时候点单元格，等于明确表示「我要改这一格」，顺手把它带出来 ——
  // 不然用户会以为点不动。
  inspectorOpen.value = true
  if (pickTarget.value) {
    if (editing.value && row.row_no === editing.value.rowNo && cell.col_no === editing.value.colNo) {
      ElMessage.warning('不能引用单元格自身，请选择其他金额格')
      return
    }
    applyPickedAddr(cell.addr)
    return
  }

  // 切换到新格前，如果上一格有合法但忘点「应用修改」的草稿，自动暂存到 dirty 防止白改。
  if (editing.value
      && (editing.value.rowNo !== row.row_no || editing.value.colNo !== cell.col_no)
      && hasUnappliedDraft.value) {
    const prevKey = `${editing.value.rowNo}:${editing.value.colNo}`
    dirty[prevKey] = builtFormula.value
    ElMessage.info(`已暂存 ${editing.value.addr} 的公式修改，别忘了点击顶部「保存」`)
  }

  activeRowNo.value = row.row_no
  activeColNo.value = item.col.col_no
  activeSide.value = item.side
  inspectorTab.value = 'formula'
  editing.value = {
    row, rowNo: row.row_no, colNo: cell.col_no, rowLabel: labelText(row, item.side),
    colLabel: item.col.label, colKind: item.col.kind, label: cell.label, addr: cell.addr,
    value: cell.value, error: cell.error || '',
    formula: dirty[cell.dirtyKey] ?? cell.formula ?? '',
  }
  loadBuilderFromFormula(editing.value.formula, item.col.kind)
}

function selectRowMeta(row, side, col = null, openStyleTab = false) {
  activeRowNo.value = row.row_no
  activeSide.value = side
  if (col) activeColNo.value = col.col_no
  if (openStyleTab) {
    inspectorOpen.value = true
    inspectorTab.value = 'style'
  }
}

function selectColumn(col) {
  activeColNo.value = col.col_no
  inspectorOpen.value = true
  inspectorTab.value = 'style'
}

function applyFormula() {
  if (!editing.value || !builtFormula.value || hasFormulaSyntaxError.value) return
  dirty[editing.value.rowNo + ':' + editing.value.colNo] = builtFormula.value
  editing.value.formula = builtFormula.value
  load(true)
}

function clearFormula() {
  if (!editing.value) return
  dirty[editing.value.rowNo + ':' + editing.value.colNo] = ''
  editing.value.formula = ''
  loadBuilderFromFormula('', editing.value.colKind)
  load(true)
}

function isEditingCell(row, cell) {
  return !!editing.value && editing.value.rowNo === row.row_no && editing.value.colNo === cell.col_no
}

function resetBuilder(colKind = 'FORMULA') {
  Object.assign(builder, createEmptyBuilderState(colKind))
}

function loadBuilderFromFormula(formula, colKind = 'FORMULA') {
  cancelPick()
  const parsed = parseFormulaToBuilder(formula, colKind)
  builderType.value = parsed.mode
  Object.assign(builder, parsed.state)
}

function switchBuilderMode(nextMode) {
  if (builderType.value === nextMode) return
  cancelPick()
  // 从可视化模式切到高级公式时，把当前已拼出的公式带过去，便于在其基础上微调。
  if (nextMode === 'advanced' && builtFormula.value) {
    builder.advancedFormula = builtFormula.value
  } else if (nextMode === 'subject' && !builder.subjectItems.length) {
    const spec = defaultSubjectSpecForKind(editing.value?.colKind)
    builder.subjectItems.push({ sign: '+', code: '', measure: spec.measure, period: spec.period })
  } else if (nextMode === 'cells' && !builder.cellItems.length) {
    builder.cellItems.push({ sign: '+', addr: '' })
  }
  builderType.value = nextMode
}

function addSubjectItem() {
  const spec = defaultSubjectSpecForKind(editing.value?.colKind)
  const last = builder.subjectItems[builder.subjectItems.length - 1]
  builder.subjectItems.push({
    sign: '+',
    code: '',
    measure: last?.measure || spec.measure,
    period: last?.period || spec.period,
  })
}

function removeSubjectItem(idx) {
  if (builder.subjectItems.length <= 1) return
  builder.subjectItems.splice(idx, 1)
}

function addCellItem() {
  builder.cellItems.push({ sign: '+', addr: '' })
}

function removeCellItem(idx) {
  if (builder.cellItems.length <= 1) return
  builder.cellItems.splice(idx, 1)
}

function insertQuickSubject(code) {
  if (!code) return
  const spec = defaultSubjectSpecForKind(editing.value?.colKind)
  const piece = spec.period === '{{本期}}'
    ? `("${code}","${spec.measure}")`
    : `("${code}","${spec.measure}",${spec.period})`
  const cur = builder.advancedFormula.trim()
  builder.advancedFormula = cur ? `${cur}+${piece}` : piece
  quickInsertSubject.value = ''
}

function appendAdvancedSnippet(snippet) {
  const cur = builder.advancedFormula.trim()
  builder.advancedFormula = cur ? `${cur}+${snippet}` : snippet
}

let viewAlive = true

function currentReportSelection() {
  return {
    templateId: templateId.value,
    bookId: store.bookId,
    alive: viewAlive,
  }
}

function sameReportSelection(context) {
  return !!context
    && context.alive
    && viewAlive
    && templateId.value === context.templateId
    && store.bookId === context.bookId
}

function reportCopyContext() {
  return currentReportSelection()
}

function sameReportCopyContext(context) {
  return sameReportSelection(context)
}

const savedLabelValues = new WeakMap()
const labelWriteChains = new Map()
const labelWriteSequence = new Map()

function rememberSavedLabels(reportData) {
  for (const col of reportData.cols || []) {
    savedLabelValues.set(col, { ...savedLabelValues.get(col), label: col.label })
  }
  for (const row of reportData.rows || []) {
    savedLabelValues.set(row, {
      ...savedLabelValues.get(row),
      label: row.label,
      rightLabel: row.style?.label_right ?? '',
    })
  }
}

function enqueueLabelWrite(key, task) {
  const seq = (labelWriteSequence.get(key) || 0) + 1
  labelWriteSequence.set(key, seq)
  const previous = labelWriteChains.get(key) || Promise.resolve()
  const current = previous.catch(() => {}).then(() => task(seq))
  labelWriteChains.set(key, current)
  return current.finally(() => {
    if (labelWriteChains.get(key) === current) labelWriteChains.delete(key)
  })
}

async function saveAll() {
  if (reportWriteBusy.value) return
  const context = currentReportSelection()
  const bookId = context.bookId
  const savedTemplateId = context.templateId
  const sent = Object.entries(dirty).map(([key, formula]) => ({
    key,
    formula,
  }))
  const cells = sent.map(({ key, formula }) => {
    const [row_no, col_no] = key.split(':').map(Number)
    return { row_no, col_no, formula }
  })
  if (!cells.length) return ElMessage.info('没有改动')
  savingCells.value = true
  try {
    try {
      await api.saveCells(savedTemplateId, cells, bookId)
    } catch (e) {
      if (!sameReportSelection(context)) return
      // **公式语法错现在后端当场 400**（以前是 200 存进去、等渲染时某一格蹦红字）。
      // 这里必须把 detail 摆到人眼前：整批被拒了，一格都没存，
      // 而「没存」只有一句话说不清 —— 到底是哪个格子、哪一处写法不对。
      // 改动一律保留（不 reset），人改完再点一次保存即可。
      const detail = e?.response?.data?.detail
      const lines = Array.isArray(detail)
        ? detail.map((d) => d.msg || String(d))
        : [typeof detail === 'string' ? detail : '保存失败（未改动数据库）']
      await ElMessageBox.alert(
        lines.join('\n'), '公式没存进去', { type: 'error', confirmButtonText: '知道了' }
      ).catch(() => {})
      return
    }
    const samePage = sameReportSelection(context)
    if (!samePage) {
      if (viewAlive) ElMessage.success('已保存原报表的公式')
      return
    }
    ElMessage.success('公式已保存')
    for (const item of sent) {
      // 请求在途时同一个格子又改了，不能拿保存前的旧值覆盖新的未保存内容。
      if (dirty[item.key] === item.formula) delete dirty[item.key]
    }
    const remaining = Object.keys(dirty).length > 0
    if (!remaining) dirtyKeysReset()
    await load(remaining)
  } finally {
    savingCells.value = false
  }
}

function dirtyKeysReset() {
  Object.keys(dirty).forEach((k) => delete dirty[k])
}

// ------------------------------------------------------------------ 行操作

/**
 * 设计模式的**结构操作**在途守卫。
 *
 * 双击「＋行」→ 两次 `POST /reports/{id}/rows` → 同一个 `row_no` 位置插进两行；
 * 双击某行的「✕」→ 第一次删掉第 N 行，第二次请求**仍然带 row_no=N** →
 * 删掉的是**上移后落到 N 的另一行**（用户根本没打算删的那一行）。
 *
 * 这四个动作（插行/删行/插列/删列）都是「改结构 → 重新 load」的整段，
 * 段与段之间不能重叠，所以共用**一个** busy 就够。
 */
const structureBusy = ref(false)
const savingCells = ref(false)
const templateMetaBusy = ref(false)
const reportWriteBusy = computed(() => (
  structureBusy.value || savingCells.value || templateMetaBusy.value
))

/** 结构操作的统一入口：同一时刻只允许一段在途。 */
async function withStructureBusy(fn) {
  if (reportWriteBusy.value) return
  structureBusy.value = true
  try {
    await Promise.all([...labelWriteChains.values()])
    await fn()
  } finally {
    structureBusy.value = false
  }
}

async function insertRow(at) {
  await withStructureBusy(async () => {
    const context = currentReportSelection()
    await api.addRow(context.templateId, { row_no: at, label: '新项目' }, context.bookId)
    if (!sameReportSelection(context)) {
      ElMessage.success('已在原报表插入，当前页面已切换')
      return
    }
    await load()
    ElMessage.success(`已在第 ${at} 行插入，下方公式引用已自动顺延`)
  })
}

async function removeRow(row) {
  await withStructureBusy(async () => {
    const context = currentReportSelection()
    const confirmed = await ElMessageBox.confirm(
      `删除「${row.label}」这一行？下方行的公式引用会自动上收，相关单元格公式也会一起删除。`,
      '删除行', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
    ).then(() => true).catch(() => false)
    if (!confirmed) return
    if (!sameReportSelection(context)) {
      ElMessage.warning('报表已切换，未删除原报表的行')
      return
    }
    const r = await api.deleteRow(context.templateId, row.row_no, context.bookId)
    if (!sameReportSelection(context)) {
      ElMessage.success('已删除原报表的行，当前页面已切换')
      return
    }
    await load()
    ElMessage.success(`已删除，${r.formulas_shifted} 处引用已同步修正`)
  })
}

// 项目名输入框的两步：打字时先写回本地，失焦时再落库。
//
// 为什么不能合成一步（v-model + change 里直接存）：v-model 已经把新值写进了
// row.label，change 里再拿入参跟 labelText(row, side) 比「变了没有」，两个值
// 永远相等，请求就一次也发不出去 —— 看上去改了，一刷新又变回去。落库这一层
// 因此不再做相等判断：原生 change 事件本身就是「用户确实改过」的判据，改了
// 又改回来多发一次幂等 PATCH 无所谓。

/** 打字途中：把新值写回 row 本体，让 el-input 的 modelValue 跟得上手。 */
function draftSideLabel(row, side, value) {
  if (side === 0) { row.label = value; return }
  row.style = { ...(row.style || {}), label_right: value }
}

/** 失焦：落库。右栏整份 style 一起提交（draftSideLabel 已经在它上面改好了
 *  label_right），行次、缩进、加粗这些同行样式原样带回，不会被抹掉。 */
async function saveSideLabel(row, side, label) {
  const context = currentReportSelection()
  const rowNo = row.row_no
  const key = `row:${context.templateId}:${context.bookId}:${rowNo}:${side}`
  const style = side ? { ...(row.style || {}), label_right: label } : null
  await enqueueLabelWrite(key, async (seq) => {
    // 排队期间报表重载、结构变动或页面离开后，旧对象和旧行号不能再拿来提交。
    if (!sameReportSelection(context)
        || !(data.value.rows || []).includes(row)
        || row.row_no !== rowNo) return
    try {
      if (side === 0) {
        await api.updateRow(context.templateId, rowNo, { label }, context.bookId)
      } else {
        await api.updateRow(context.templateId, rowNo, { style }, context.bookId)
      }
      const saved = savedLabelValues.get(row) || {}
      savedLabelValues.set(row, side === 0
        ? { ...saved, label }
        : { ...saved, rightLabel: label })
    } catch {
      if (!sameReportSelection(context)
          || !(data.value.rows || []).includes(row)
          || seq !== labelWriteSequence.get(key)) return
      const saved = savedLabelValues.get(row) || {}
      if (side === 0) {
        // 请求在途时用户可能已经在输入下一版但还没失焦；失败不能吃掉新草稿。
        if (row.label === label) row.label = saved.label ?? ''
      } else if ((row.style?.label_right ?? '') === label) {
        row.style = { ...(row.style || {}), label_right: saved.rightLabel ?? '' }
      }
    }
  })
}

async function toggleRow(row, field, delta = null) {
  await withStructureBusy(async () => {
    const context = currentReportSelection()
    const payload = {}
    if (field === 'indent') payload.indent = Math.max(0, (row.indent || 0) + delta)
    else payload[field] = !row[field]
    await api.updateRow(context.templateId, row.row_no, payload, context.bookId)
    if (!sameReportSelection(context)) return
    await load()
  })
}

/** 右侧样式面板：独立维护左栏 / 右栏的缩进、加粗与底纹类型。 */
async function updateActiveRowSide(field, value) {
  const row = activeRow.value
  if (!row) return
  const side = activeSide.value
  await withStructureBusy(async () => {
    const context = currentReportSelection()
    const payload = {}
    if (field === 'indent') {
      const clamped = Math.max(0, Math.min(6, Number(value) || 0))
      if (side === 0) payload.indent = clamped
      else payload.style = { ...(row.style || {}), indent_right: clamped }
    } else if (field === 'bold') {
      const flag = !!value
      if (side === 0) payload.bold = flag
      else payload.style = { ...(row.style || {}), bold_right: flag }
    } else if (field === 'kind') {
      const nextStyle = { ...(row.style || {}) }
      if (isDualColumn.value) {
        nextStyle[side ? 'kind_right' : 'kind_left'] = value
      } else {
        nextStyle.kind = value
        nextStyle.kind_left = value
      }
      payload.style = nextStyle
    }
    await api.updateRow(context.templateId, row.row_no, payload, context.bookId)
    if (!sameReportSelection(context)) return
    await load(true)
  })
}

async function updateActiveRowHidden(hidden) {
  const row = activeRow.value
  if (!row) return
  await withStructureBusy(async () => {
    const context = currentReportSelection()
    await api.updateRow(context.templateId, row.row_no, { hidden: !!hidden }, context.bookId)
    if (!sameReportSelection(context)) return
    await load(true)
  })
}

async function saveActiveRowLineNo() {
  const row = activeRow.value
  if (!row) return
  const side = activeSide.value
  const raw = String(lineNoDraft.value ?? '').trim()
  const key = side ? 'line_right' : 'line_left'
  const nextStyle = { ...(row.style || {}) }
  if (!raw) {
    delete nextStyle[key]
  } else {
    nextStyle[key] = /^\d+$/.test(raw) ? Number(raw) : raw
  }
  await withStructureBusy(async () => {
    const context = currentReportSelection()
    await api.updateRow(context.templateId, row.row_no, { style: nextStyle }, context.bookId)
    if (!sameReportSelection(context)) return
    await load(true)
  })
}

// ------------------------------------------------------------------ 列操作

async function insertCol(at) {
  await withStructureBusy(async () => {
    const context = currentReportSelection()
    const r = await api.addCol(context.templateId, { col_no: at, label: '新列' }, context.bookId)
    if (!sameReportSelection(context)) {
      ElMessage.success('已在原报表插入，当前页面已切换')
      return
    }
    await load()
    ElMessage.success(`已插入 ${r.letter} 列，${r.formulas_shifted} 处引用已自动改写`)
  })
}

async function removeCol(col) {
  await withStructureBusy(async () => {
    const context = currentReportSelection()
    const confirmed = await ElMessageBox.confirm(
      `删除「${col.label}」(${col.letter}) 整列？本列所有单元格公式会一并删除，引用它的公式会自动前移。`,
      '删除列', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
    ).then(() => true).catch(() => false)
    if (!confirmed) return
    if (!sameReportSelection(context)) {
      ElMessage.warning('报表已切换，未删除原报表的列')
      return
    }
    const r = await api.deleteCol(context.templateId, col.col_no, context.bookId)
    if (!sameReportSelection(context)) {
      ElMessage.success('已删除原报表的列，当前页面已切换')
      return
    }
    await load()
    ElMessage.success(`已删除，${r.formulas_shifted} 处引用已同步修正`)
  })
}

// 同 draftSideLabel 上方那段：v-model 已经把新值写进 c.label，这里再跟入参比
// 相等就永远成立，所以直接存。列名是 STATIC 列唯一可改的东西，这一路堵住
// 的话，用户在表头输入框里怎么打都存不下来。
async function renameCol(col, label) {
  const context = currentReportSelection()
  const colNo = col.col_no
  const key = `col:${context.templateId}:${context.bookId}:${colNo}`
  await enqueueLabelWrite(key, async (seq) => {
    if (!sameReportSelection(context)
        || !(data.value.cols || []).includes(col)
        || col.col_no !== colNo) return
    try {
      await api.updateCol(context.templateId, colNo, { label }, context.bookId)
      const saved = savedLabelValues.get(col) || {}
      savedLabelValues.set(col, { ...saved, label })
    } catch {
      if (!sameReportSelection(context)
          || !(data.value.cols || []).includes(col)
          || seq !== labelWriteSequence.get(key)) return
      const saved = savedLabelValues.get(col) || {}
      if (col.label === label) col.label = saved.label ?? ''
    }
  })
}

async function changeColKind(col, kind) {
  if (kind === col.kind) return
  await withStructureBusy(async () => {
    const context = currentReportSelection()
    try {
      await api.updateCol(context.templateId, col.col_no, { kind }, context.bookId)
    } catch (e) {
      if (!sameReportSelection(context)) return
      // 后端会拒绝「口径声明与这一列公式实际取数口径不一致」的修改（审计 F07）。
      // 整条 PATCH 没写库，界面上必须把原因说清并保持原口径 —— 悄悄弹个红字
      // 就走，用户会以为改成功了，而列头提示与数字仍然对不上。
      const detail = e?.response?.data?.detail
      await ElMessageBox.alert(
        typeof detail === 'string' ? detail : '这一列的口径没有改动（未写入数据库）。',
        '口径没有改成', { type: 'error', confirmButtonText: '知道了' }
      ).catch(() => {})
      return
    }
    col.kind = kind
    if (!sameReportSelection(context)) return
    await load()
  })
}

async function saveActiveColWidth(width) {
  const col = activeCol.value
  if (!col) return
  const clamped = Math.max(60, Math.min(600, Math.round(Number(width) || 120)))
  colWidthDraft.value = clamped
  await withStructureBusy(async () => {
    const context = currentReportSelection()
    await api.updateCol(context.templateId, col.col_no, { width: clamped }, context.bookId)
    if (!sameReportSelection(context)) return
    col.width = clamped
    await load(true)
  })
}

function applyColWidthPreset(width) {
  colWidthDraft.value = width
  void saveActiveColWidth(width)
}

async function renameTemplate() {
  if (!template.value || !store.canWrite || reportWriteBusy.value) return
  const context = currentReportSelection()
  const target = template.value
  const originalName = target.name
  templateMetaBusy.value = true
  try {
    const result = await ElMessageBox.prompt('输入新的报表名称', '重命名报表', {
      inputValue: originalName,
      confirmButtonText: '保存',
      cancelButtonText: '取消',
      inputValidator: (value) => value.trim() ? true : '报表名称不能为空',
    }).catch(() => null)
    const name = result?.value?.trim()
    if (!name || name === originalName) return
    if (!sameReportSelection(context)) {
      ElMessage.warning('报表已切换，未重命名原报表')
      return
    }
    await api.updateTemplate(context.templateId, { name }, context.bookId)
    if (!viewAlive) return
    target.name = name
    const item = allTemplates.value.find((t) => t.id === context.templateId)
    if (item) item.name = name
    ElMessage.success(sameReportSelection(context) ? '报表名称已更新' : '已重命名原报表')
  } finally {
    templateMetaBusy.value = false
  }
}

async function deleteCurrentTemplate() {
  if (!template.value || !store.canWrite || reportWriteBusy.value) return
  if (template.value.is_builtin) {
    ElMessage.warning('内置报表不能删除')
    return
  }
  const context = currentReportSelection()
  const target = template.value
  templateMetaBusy.value = true
  try {
    const confirmed = await ElMessageBox.confirm(
      `确定删除「${target.name}」？删除后该报表的行、列和公式都会一并删除。`,
      '删除报表', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
    ).then(() => true).catch(() => false)
    if (!confirmed) return
    if (!sameReportSelection(context)) {
      ElMessage.warning('报表已切换，未删除原报表')
      return
    }
    await api.deleteTemplate(context.templateId, context.bookId)
    if (!viewAlive) return
    if (store.bookId === context.bookId) {
      allTemplates.value = allTemplates.value.filter((t) => t.id !== context.templateId)
    }
    if (store.bookId !== context.bookId) {
      ElMessage.success('已删除原报表')
      return
    }

    // 重新算可见性：删掉的若是该类型唯一一张自有模板，内置模板会重新露出来，
    // 直接拿接口原样跳转就可能跳到一张已经被藏起来的表。
    let visible
    try {
      visible = visibleTemplates(await api.templates(context.bookId))
    } catch {
      if (!viewAlive) return
      if (templateId.value === context.templateId) router.replace('/reports')
      ElMessage.success('报表已删除，列表刷新失败，请重新进入')
      return
    }
    if (!viewAlive) return
    if (store.bookId !== context.bookId) {
      ElMessage.success('已删除原报表')
      return
    }
    allTemplates.value = visible
    ElMessage.success('报表已删除')
    if (!visible.length) {
      router.replace('/reports')
      return
    }
    if (templateId.value !== context.templateId && visible.some((t) => t.id === templateId.value)) {
      return
    }
    // 光换 URL 不够：/reports/:id 是同一个路由，router-view 不会重新挂载，
    // templateId 会停在已删掉的那张上，页面一直显示一张后端已经删了的报表。
    resetDesignSelection()
    templateId.value = visible[0].id
    router.replace(`/reports/${templateId.value}`)
    dirtyKeysReset()
    load()
  } finally {
    templateMetaBusy.value = false
  }
}

// ------------------------------------------------------------------ 数据

async function load(keepDirty = false) {
  const context = {
    templateId: templateId.value,
    bookId: store.bookId,
    periodId: store.periodId,
  }
  if (!context.templateId || !context.bookId || !context.periodId) return
  const tpl = allTemplates.value.find((t) => t.id === context.templateId)
  template.value = tpl
  // 只认最新一趟：期间/模板切换时，旧响应不许覆盖新数据。
  let res
  try {
    res = await run(() => api.render(context.templateId, {
      book_id: context.bookId, period_id: context.periodId,
      // 报表口径：**含未记账凭证**（2026-12-08 用户拍板，与总账/明细账/
      // 科目余额表三页一致）。显式写出来而不是靠后端默认值 ——
      // 口径是这一页的数据契约，不能靠「后端默认值恰好是它」。
      include_unposted: true
    }))
  } catch {
    // 加载失败**不是**「没有数据」：这两件事在页面上长得一模一样。
    // 以前这里一声不吭：run() 把真错照原样往外抛，这里没人接 →
    // 变成一个没人管的 promise rejection，表里空着、零提示，
    // 用户以为这个月的报表本来就是空的（审计 N3 / §3.25）。
    //
    // 拦截器已经弹过提示了，这里只要**接住这个错**：表里的旧数据保持原样，
    // 顶部由 loadError 挂一条「加载失败」。
    return
  }
  // 过期的那一趟：条件早就被改掉了，写进去就是「表里的数对不上顶栏的期间」。
  if (isStale(res)
    || templateId.value !== context.templateId
    || store.bookId !== context.bookId
    || store.periodId !== context.periodId) return
  // 列字母挂在列上，行编辑按钮要用
  res.cols = res.cols.map((c) => ({ ...c, letter: letterOf(c.col_no) }))
  data.value = res
  rememberSavedLabels(res)
  if (designMode.value && keepDirty) {
    for (const row of res.rows) {
      // 键必须用 cell.col_no（1 基），跟 onCellClick 存进去的一致。
      // 用数组下标 ci（0 基）会永远匹配不上，编辑中的公式就"丢了"
      row.cells.forEach((cell) => {
        const key = `${row.row_no}:${cell.col_no}`
        if (dirty[key] !== undefined) {
          cell.formula = dirty[key]
          cell.value = '（待保存后重算）'
        }
      })
    }
  }
}

function onTemplateChange(id) {
  router.replace(`/reports/${id}`)
  dirtyKeysReset()
  load()
}

// 别处改了这本账：**原地重取**，并保留正在改的公式（keepDirty=true）——
// 报表页可能是编辑中的设计模式，重挂整页会把没保存的公式冲掉。
useExternalChange((detail) => {
  if (!detail.bookId || Number(detail.bookId) === Number(store.bookId)) void load(true)
})
const printVisible = ref(false)
const printPath = computed(() => `/books/${store.bookId}/print/report.html`)
/**
 * report.html 的 template_id 是**报表**模板（哪张表、哪些行），不是版式；
 * 用户选的打印版式由 PrintDialog 自己按 print_template_id 送过去 ——
 * 这里两个都塞的话，后端只会看到一个。
 */
const printParams = computed(() => ({
  template_id: templateId.value, period_id: store.periodId,
  // 与屏幕同一口径：屏幕上是什么数，纸上就是什么数。
  include_unposted: true,
}))

function previewHtml() {
  printVisible.value = true
}
const exporting = ref(false)

async function exportXlsx() {
  if (exporting.value || !store.bookId || !templateId.value || !store.periodId) return
  exporting.value = true
  try {
    await downloadFile(`/books/${store.bookId}/print/report.xlsx`,
      { template_id: templateId.value, period_id: store.periodId,
        include_unposted: true }, '报表.xlsx')
  } finally {
    exporting.value = false
  }
}

onMounted(async () => {
  // keepId：按 URL 直接打开一张已被隐藏的内置报表时，下拉里仍要留着它，
  // 否则 load() 按 id 查模板会查不到，页面标题和「是否内置」全成空。
  try {
    const nextTemplates = visibleTemplates(await api.templates(store.bookId), templateId.value)
    if (!viewAlive) return
    allTemplates.value = nextTemplates
  } catch (e) {
    if (!viewAlive) return
    loadError.value = e?.response?.data?.detail || e?.message || '报表模板加载失败'
    return
  }
  if (store.bookId) {
    // **年度必带**：科目表每个年度各有一份（后端迁移 0032）
    subjectOptions.value = await subjectApi.subjectFlat(
      store.bookId, { include_parents: true, year: store.currentYear }).catch(() => [])
    if (!viewAlive) return
  }
  if (!templateId.value && allTemplates.value.length) templateId.value = allTemplates.value[0].id
  await load()
  // 从列表新建报表后带 ?design=1 跳转过来时，自动进入设计模式减少一次点击。
  if (route.query.design === '1' && store.canWrite && !designMode.value && viewAlive) {
    await toggleDesignMode()
  }
})
watch(() => store.bookId, async (bookId) => {
  if (bookId) {
    subjectOptions.value = await subjectApi.subjectFlat(
      bookId, { include_parents: true, year: store.currentYear }).catch(() => [])
  }
  load()
})
watch(() => store.periodId, () => load())
// 地址栏 / 标签指向另一张报表时跟着换（审计 F63）。
//
// `/reports/:id` 是同一个路由，route.name + bookId + periodId 都没变，
// MainLayout 的 viewKey 不变、router-view 不重挂：以前只改 URL 时页面上
// 仍是原来那张表，而打印（printParams 用 templateId）与设计模式的写操作
// 都跟着屏幕上的那张走，与地址栏不一致。load() 内部走 useLatestLoad，
// 旧响应会被 isStale 丢掉，这里不另造一套守卫。
watch(() => route.params.templateId, (id) => {
  const n = Number(id || 0)
  if (n === templateId.value) return
  // 同路由切换报表时清空右侧设计面板的选中格/行列，避免残留上一张表的编辑态。
  resetDesignSelection()
  templateId.value = n
  dirtyKeysReset()
  load()
})
</script>
<style scoped>
.report-page { --report-ink: #182230; --report-muted: #728094; --report-line: #dce3ec; --report-blue: #2563eb; }
.report-toolbar { gap: 10px; align-items: center; padding: 10px 14px; border: 1px solid #dfe5ee; box-shadow: 0 2px 10px rgba(27, 44, 72, .04); }
.report-toolbar-copy { display: flex; align-items: baseline; gap: 10px; min-width: 190px; color: var(--report-ink); }
.report-toolbar-actions { display: flex; align-items: center; justify-content: flex-end; gap: 8px; margin-left: auto; flex-wrap: wrap; }
.toolbar-kicker { color: var(--report-blue); font-size: 11px; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; }
.toolbar-context { color: var(--report-muted); font-size: 12px; }
.template-select { width: 170px; }
.toolbar-button { white-space: nowrap; }
.toolbar-button .el-icon { margin-right: 5px; }
.save-button { min-width: 82px; }

.design-strip { display: flex; align-items: center; gap: 10px; margin: 0 0 12px; padding: 10px 14px; color: #244168; background: #eef5ff; border: 1px solid #d7e6ff; border-radius: 7px; flex-wrap: wrap; }
.design-strip-mark { display: flex; align-items: center; justify-content: center; width: 28px; height: 28px; color: #fff; background: var(--report-blue); border-radius: 6px; flex: none; }
.design-strip-copy { display: grid; gap: 2px; min-width: 0; }
.design-strip-copy strong { font-size: 13px; }
.design-strip-copy span { font-size: 12px; color: #5b708f; }
.design-strip-tools { display: flex; align-items: center; gap: 8px; margin-left: auto; flex-wrap: wrap; }
.view-mode-switch { display: inline-flex; padding: 2px; border-radius: 6px; background: #dce9ff; border: 1px solid #c6dcff; }
.mode-pill { border: 0; background: transparent; color: #3b577d; font: inherit; font-size: 12px; padding: 4px 10px; border-radius: 4px; cursor: pointer; transition: background-color .15s ease, color .15s ease; }
.mode-pill.active { background: #fff; color: var(--report-blue); font-weight: 650; box-shadow: 0 1px 3px rgba(27, 44, 72, .08); }

.pick-banner { display: flex; align-items: center; gap: 8px; margin: 0 0 12px; padding: 8px 12px; border-radius: 6px; background: #ecfdf5; border: 1px solid #a7f3d0; color: #065f46; font-size: 12.5px; }
.pick-banner .el-icon { font-size: 16px; color: #059669; }
.pick-banner .el-button { margin-left: auto; }

.report-card { padding: 18px; border-color: #dfe5ee; box-shadow: 0 6px 20px rgba(27, 44, 72, .04); }
.report-head { text-align: center; margin: 0 0 18px; }
.report-heading-eyebrow { color: var(--report-blue); font-size: 11px; font-weight: 700; letter-spacing: .14em; }
.report-title { margin: 4px 0 5px; color: var(--report-ink); font-size: 20px; letter-spacing: 5px; }
.report-sub { font-size: 12px; color: var(--report-muted); }
.report-notices { display: grid; gap: 8px; margin: 0 0 12px; }
.notice-item { margin: 0 !important; }

.report-workspace { display: grid; grid-template-columns: minmax(0, 1fr); gap: 14px; align-items: start; }
.report-workspace.has-inspector { grid-template-columns: minmax(0, 1fr) 360px; }
.report-canvas { min-width: 0; border: 1px solid #e2e8f0; border-radius: 8px; overflow: hidden; background: #fff; }
.canvas-toolbar { display: flex; align-items: center; gap: 8px; min-height: 38px; padding: 0 12px; border-bottom: 1px solid #e8edf3; background: #fbfcfe; }
.canvas-title { display: inline-flex; align-items: center; gap: 6px; color: var(--report-ink); font-weight: 650; font-size: 12px; }
.canvas-title .el-icon { color: var(--report-blue); }
.canvas-hint { color: var(--report-muted); font-size: 11.5px; }
.canvas-hint::before { content: '·'; margin-right: 7px; color: #b4bdc9; }
.canvas-hint.ref-hint { color: #047857; font-weight: 600; }
/* 缩放控件靠右，和「打印模板」舞台上的那组是同一套图标与手感 */
.zoom-tools { display: flex; align-items: center; gap: 8px; margin-left: auto; }
.zoom-tools :deep(.el-button-group .el-button) { padding: 6px 9px; }
.zoom-label { min-width: 62px; font-variant-numeric: tabular-nums; }

/* 唯一的滚动容器：整张表按自然尺寸排版，外层 canvas-box 按缩放后的尺寸占位，
   内层 canvas-zoom 负责 transform。脚本里的注释讲了为什么必须分这两层。 */
.table-scroll { overflow: auto; }
.canvas-box { position: relative; overflow: hidden; min-height: 120px; }
.canvas-zoom { position: absolute; top: 0; left: 0; transform-origin: top left; }

.report-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.report-table th, .report-table td { border: 1px solid var(--report-line); padding: 7px 8px; }
.report-table th { background: #f7f9fc; color: #4d5a6d; font-weight: 650; text-align: center; }
.report-table thead th { height: 46px; }
.report-table th.is-active-col { background: #eaf2ff; color: var(--report-blue); }
.report-table tr.is-active-row > td.c-gutter { background: #eaf2ff; }
.report-table tr.is-active-row > td.c-gutter .addr { color: var(--report-blue); font-weight: 700; }
.report-table td.c-num { position: relative; text-align: right; font-variant-numeric: tabular-nums; }
.report-page.is-designing .report-table td.c-num { padding-top: 15px; }
.report-table td.c-num.showing-formula { text-align: left; }
.cell-formula-text { display: block; max-width: 240px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-family: ui-monospace, monospace; font-size: 11px; color: #355070; }
.cell-value-text { display: inline-block; }

.report-table td.c-label { text-align: left; white-space: nowrap; }
.report-table td.c-label.is-style-focus { background: #f3f7ff; }
/* 行次列：法定编号，居中弱化，别跟项目名抢眼 */
.report-table td.c-line { text-align: center; color: var(--cwq-muted); font-variant-numeric: tabular-nums; }
/* 右栏项目名单独加粗（tr.bold 只由行级 row.bold 决定，管不到右栏） */
.report-table td.c-label.b { font-weight: 700; }
.report-table tr.bold td { font-weight: 700; }
/* 段标题 / 合计 / 平衡校验都挂在**单元格**上，不是整行一个类：
   资产负债表同一行两侧性质不同（第 16 行左边「流动资产合计」要压灰，
   右边「递延收益」是普通项目），挂到 tr 上会把右半一起染色。
   与打印渲染器（printing/template.py 的 td.section / td.total）同一口径。 */
.report-table td.is-shade.c-label { background: #eef1f5; color: #354154; }
/* 平衡校验行：不是法定行次，但它不为 0 就说明账不平，淡淡提一下。
   它的项目名是一整句诊断（「资产总计 − 负债和所有者权益总计，应为 0」），
   不许折行的话会把整张表撑宽。 */
.report-table td.is-check.c-label, .report-table td.is-check.c-num { background: #f1faf5; }
.report-table td.is-check.c-label { white-space: normal; }
.report-table td.editable { cursor: cell; }
.report-table td.editable:hover { background: #eff6ff; outline: 1px dashed var(--report-blue); outline-offset: -1px; }
.report-table td.is-pickable { cursor: crosshair !important; }
.report-table td.is-pickable:hover { background: #ecfdf5 !important; outline: 2px dashed #059669 !important; outline-offset: -2px; }
.report-table td.is-referenced { background: #ecfdf5 !important; outline: 1.5px dashed #10b981; outline-offset: -1.5px; }
.report-table td.selected { background: #e7f0ff !important; outline: 2px solid var(--report-blue); outline-offset: -2px; }
.report-table td.error { background: #fef2f2; color: var(--cwq-danger); }
.report-table td.dirty { background: #fff8e6; }
.report-table tr.is-hidden td { opacity: .45; }
.tag-bad { display: inline-flex; align-items: center; justify-content: center; width: 15px; height: 15px; margin-right: 4px; border-radius: 50%; background: #ef4444; color: #fff; font-size: 10px; font-weight: 700; vertical-align: text-bottom; }

/* 地址角标：设计模式下放在右上角，避免和长金额混在一起 */
.addr {
  font-size: 10px; color: var(--cwq-muted); font-weight: 500;
  font-variant-numeric: tabular-nums;
}
td.c-num .addr { position: absolute; top: 2px; right: 5px; line-height: 1; opacity: .78; pointer-events: none; }

/* 列头的增删按钮走常规流：绝对定位会被 label 输入框压住，点不到也看不见 */
.report-table th.c-head { vertical-align: top; }
/* 查看模式下表头里只剩列名 —— 要**上下居中**，不能吊在格子上沿。
   thead th 固定 46px、内容只有一行 16px，vertical-align: top 会把列名
   顶到 7px 内边距那一线，下面空出十几像素，看着像没对齐。
   设计模式的表头要堆 ⊕✕ 按钮、列名输入框、列字母、口径下拉，只能从上往下排，
   那边继续 top。 */
.report-page:not(.is-designing) .report-table th.c-head { vertical-align: middle; }
.head-edit { display: flex; align-items: center; gap: 2px; margin-bottom: 4px; }
.head-edit-spacer { flex: 1; }
.col-label { width: 100%; }
.col-meta { margin-top: 4px; }
.col-meta :deep(.el-select) { width: 100%; }
.col-meta.is-fixed-kind :deep(.el-select__wrapper) { background: #f2f5f9; box-shadow: none; color: #7c8797; }

.notice-sub { margin-top: 4px; font-size: 12px; }
/* 显示口径说明（一行小字，不是告警）：口径是常驻事实，不是「本期出了什么
   特殊情况」—— 那种才走 notices（见上面的注释）。 */
.report-scale-note { margin: 0 0 12px; font-size: 12px; color: var(--el-text-color-secondary); }
.notice-sub .money { font-variant-numeric: tabular-nums; }

th.c-gutter, td.c-gutter { background: #fbfbfc; width: 1%; white-space: nowrap; }
.c-gutter-end { padding: 4px 6px !important; }
.end-actions { display: flex; align-items: center; gap: 4px; }
.gutter { display: flex; align-items: center; gap: 3px; }
.gutter .addr { min-width: 20px; text-align: center; }
.gutter-actions { display: inline-flex; align-items: center; opacity: .52; transition: opacity .15s ease; }
.report-table tr:hover .gutter-actions,
.report-table tr.is-active-row .gutter-actions { opacity: 1; }
.row-label { width: 100%; }

.empty-row td { padding: 0 !important; border: 0 !important; }
.empty-canvas-guide { display: grid; justify-items: center; gap: 8px; padding: 44px 20px; color: #5b697d; text-align: center; background: #fbfcfe; }
.empty-canvas-guide strong { color: var(--report-ink); font-size: 14px; }
.empty-canvas-guide span { font-size: 12px; color: var(--report-muted); }
.empty-canvas-actions { display: flex; gap: 8px; margin-top: 6px; }

.formula-inspector { position: sticky; top: 12px; min-width: 0; max-height: calc(100vh - 150px); overflow: auto; border: 1px solid #dfe5ee; border-radius: 8px; background: #fff; box-shadow: 0 6px 20px rgba(27, 44, 72, .07); }
.inspector-tabs { display: grid; grid-template-columns: 1fr 1fr; border-bottom: 1px solid #e7edf5; background: #f8fafd; }
.inspector-tab { display: inline-flex; align-items: center; justify-content: center; gap: 6px; height: 40px; border: 0; border-bottom: 2px solid transparent; background: transparent; color: #64748b; font: inherit; font-size: 12.5px; font-weight: 600; cursor: pointer; transition: color .15s ease, border-color .15s ease, background-color .15s ease; }
.inspector-tab:hover { color: var(--report-blue); }
.inspector-tab.active { color: var(--report-blue); border-bottom-color: var(--report-blue); background: #fff; }

.inspector-content { padding: 15px; }
.inspector-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; padding-bottom: 12px; border-bottom: 1px solid #edf0f4; }
.inspector-head-copy { min-width: 0; }
.inspector-kicker { display: block; margin-bottom: 4px; color: var(--report-blue); font-size: 11px; font-weight: 700; letter-spacing: .06em; }
.inspector-head h3 { display: flex; align-items: center; gap: 7px; margin: 0; color: var(--report-ink); font-size: 14.5px; }
.head-row-label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.inspector-head p { margin: 5px 0 0; color: var(--report-muted); font-size: 11.5px; line-height: 1.4; }
.inspector-tags { display: flex; flex-direction: column; align-items: flex-end; gap: 4px; flex: none; }
.cell-badge { display: inline-flex; align-items: center; height: 22px; padding: 0 7px; color: var(--report-blue); background: #edf4ff; border-radius: 4px; font-family: ui-monospace, monospace; font-size: 11px; font-weight: 700; flex: none; }
.cell-error-alert { margin-top: 10px; }

.builder-modes { display: grid; grid-template-columns: repeat(5, 1fr); gap: 5px; padding: 12px 0; border-bottom: 1px solid #edf0f4; }
.builder-mode { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 4px; min-height: 52px; padding: 5px 2px; color: #657286; background: #f8fafc; border: 1px solid #e5eaf1; border-radius: 6px; cursor: pointer; font: inherit; font-size: 11px; transition: border-color .15s ease, background-color .15s ease, color .15s ease; }
.builder-mode .el-icon { font-size: 15px; }
.builder-mode:hover { color: var(--report-blue); border-color: #b9d0fb; background: #f3f7ff; }
.builder-mode.active { color: var(--report-blue); border-color: #8eb3f4; background: #edf4ff; font-weight: 650; }
.builder-body { padding-top: 12px; }
.builder-form { display: grid; gap: 8px; }
.builder-intro { color: #465469; font-size: 12px; line-height: 1.45; font-weight: 600; }
.col-rule-tip { padding: 5px 8px; border-radius: 5px; background: #f4f8ff; color: #365580; font-size: 11.5px; }
.builder-label { margin-top: 2px; color: #6b7788; font-size: 11.5px; font-weight: 500; }
.builder-input, .full-width { width: 100%; }

.chain-list { display: grid; gap: 8px; }
.chain-card { display: grid; gap: 6px; padding: 8px; border: 1px solid #e4eaf2; border-radius: 6px; background: #fbfcfe; }
.chain-card-top { display: flex; align-items: center; gap: 6px; }
.chain-subject-select { flex: 1; min-width: 0; }
.chain-card-bottom { display: grid; grid-template-columns: 1fr 112px; gap: 6px; }
.sign-toggle { display: inline-flex; border: 1px solid #d7e0ec; border-radius: 5px; overflow: hidden; flex: none; background: #fff; }
.sign-btn { width: 24px; height: 24px; border: 0; background: transparent; color: #64748b; font-weight: 700; font-size: 13px; cursor: pointer; line-height: 1; }
.sign-btn.active { background: #2563eb; color: #fff; }
.sign-btn.is-minus.active { background: #dc2626; color: #fff; }
.add-item-btn { width: 100%; border-style: dashed; }

.pick-input-row { display: flex; align-items: center; gap: 6px; }
.submode-switch { display: grid; grid-template-columns: 1fr 1fr; gap: 4px; padding: 3px; border-radius: 6px; background: #f1f5f9; }
.submode-btn { border: 0; border-radius: 4px; padding: 5px 8px; background: transparent; color: #5b697d; font: inherit; font-size: 11.5px; font-weight: 600; cursor: pointer; }
.submode-btn.active { background: #fff; color: var(--report-blue); box-shadow: 0 1px 3px rgba(27, 44, 72, .08); }
.cell-chain-row { display: flex; align-items: center; gap: 5px; }
.cell-chain-select { flex: 1; min-width: 0; }
.chain-action-row { display: flex; gap: 6px; flex-wrap: wrap; }

.math-row { display: grid; grid-template-columns: minmax(0, 1fr) 48px minmax(0, 1fr); gap: 5px; }
.operator-select :deep(.el-input__wrapper) { padding: 0 7px; }
.condition-row { display: flex; align-items: center; gap: 6px; }
.condition-op { width: 112px; flex: 0 0 112px; }
.condition-label { width: 52px; color: #7c8797; font-size: 11.5px; flex: 0 0 52px; }

.advanced-quick-bar { display: flex; align-items: center; gap: 6px; }
.quick-subject-select { flex: 1; min-width: 0; }
.fn-chips { display: flex; flex-wrap: wrap; gap: 5px; }
.fn-chip { padding: 3px 8px; border: 1px solid #dbe4f0; border-radius: 999px; background: #f8fafc; color: #365580; font-family: ui-monospace, monospace; font-size: 11px; cursor: pointer; }
.fn-chip:hover { border-color: #93c5fd; background: #eff6ff; color: var(--report-blue); }

.formula-preview { display: grid; gap: 6px; margin-top: 14px; padding: 10px; border: 1px solid #dce7f8; border-radius: 6px; background: #f7faff; }
.preview-header { display: flex; align-items: center; justify-content: space-between; }
.preview-label { color: var(--report-blue); font-size: 11px; font-weight: 700; }
.preview-len { color: #8c9aae; font-size: 10.5px; }
.preview-copy { color: #3d4f66; font-size: 11.5px; line-height: 1.45; }
.formula-preview code { display: block; overflow-wrap: anywhere; padding: 6px 8px; border-radius: 4px; background: #fff; border: 1px solid #e3ecfa; color: #244168; font-size: 11px; line-height: 1.5; }
.preview-issue { padding: 5px 8px; border-radius: 4px; font-size: 11.5px; line-height: 1.45; }
.preview-issue.is-warning { background: #fffbeb; border: 1px solid #fde68a; color: #92400e; }
.preview-issue.is-error { background: #fef2f2; border: 1px solid #fecaca; color: #b91c1c; }

.inspector-actions { display: flex; align-items: center; gap: 6px; margin-top: 14px; padding-top: 12px; border-top: 1px solid #edf0f4; }
/* 全局的 .spacer 只认 .toolbar / .topbar，这里得自己撑开，否则三个按钮会挤在左边 */
.inspector-actions .spacer { flex: 1; }
.inspector-toggle { flex: none; color: var(--report-muted); }
.inspector-toggle .el-icon { margin-right: 4px; }
.inspector-empty { display: grid; justify-items: center; gap: 8px; padding: 56px 24px; color: var(--report-muted); text-align: center; }
.inspector-empty strong { color: #465469; font-size: 13px; }
.inspector-empty span { font-size: 11.5px; line-height: 1.5; }
.empty-icon { display: flex; align-items: center; justify-content: center; width: 42px; height: 42px; color: var(--report-blue); background: #edf4ff; border-radius: 50%; font-size: 20px; }

.style-panel { display: grid; gap: 16px; }
.style-section { display: grid; gap: 10px; padding-bottom: 14px; border-bottom: 1px solid #edf0f4; }
.style-section:last-of-type { border-bottom: 0; padding-bottom: 0; }
.style-section-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; }
.style-section-head h4 { margin: 0; color: var(--report-ink); font-size: 14px; }
.side-switch { display: inline-flex; padding: 2px; border-radius: 6px; background: #f1f5f9; }
.side-btn { border: 0; border-radius: 4px; padding: 3px 10px; background: transparent; color: #64748b; font: inherit; font-size: 11.5px; font-weight: 600; cursor: pointer; }
.side-btn.active { background: #fff; color: var(--report-blue); box-shadow: 0 1px 2px rgba(27, 44, 72, .08); }
.style-grid { display: grid; gap: 8px; }
.style-two-col { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.style-switches { display: grid; gap: 4px; padding-top: 2px; }
.style-row-actions { display: flex; gap: 6px; flex-wrap: wrap; padding-top: 2px; }
.style-placeholder { padding: 18px 12px; border-radius: 6px; background: #f8fafc; color: var(--report-muted); font-size: 12px; text-align: center; line-height: 1.5; }
.width-control { display: grid; gap: 6px; }
.width-presets { display: flex; gap: 6px; }
.width-chip { padding: 3px 9px; border: 1px solid #dbe4f0; border-radius: 5px; background: #f8fafc; color: #475569; font-size: 11.5px; cursor: pointer; }
.width-chip.active { border-color: var(--report-blue); background: #eff6ff; color: var(--report-blue); font-weight: 600; }

.fn-list { margin-top: 12px; max-height: 220px; overflow: auto; font-size: 12px; }
.fn-list.compact { max-height: 180px; margin-top: 8px; padding-top: 8px; border-top: 1px solid #edf0f4; }
.fn-title { font-weight: 600; margin-bottom: 4px; color: var(--cwq-muted); }
.fn { display: flex; gap: 10px; padding: 3px 0; align-items: baseline; }
.fn code { background: #f3f4f6; padding: 1px 5px; border-radius: 3px; white-space: nowrap; }
.fn span { color: var(--cwq-muted); }
.fn-list.compact .fn { display: grid; grid-template-columns: 1fr; gap: 4px; align-items: start; padding: 6px 0; border-bottom: 1px solid #f0f2f5; line-height: 1.45; }
.fn-list.compact .fn:last-child { border-bottom: none; }
.fn-list.compact .fn code { min-width: 0; white-space: normal; overflow-wrap: anywhere; line-height: 1.45; }
.fn-list.compact .fn span { min-width: 0; overflow-wrap: anywhere; }
.mb { margin-bottom: 12px; }

@media (max-width: 1180px) {
  .report-toolbar-copy { min-width: 170px; }
  .report-toolbar { flex-wrap: wrap; }
  .report-toolbar-actions { margin-left: auto; }
  .report-workspace.has-inspector { grid-template-columns: minmax(0, 1fr) 320px; }
}
@media (max-width: 900px) {
  .report-workspace.has-inspector { grid-template-columns: 1fr; }
  .formula-inspector { position: static; max-height: none; }
  .report-toolbar-copy { width: 100%; margin-right: 0; }
  .template-select { flex: 1; min-width: 140px; }
  .canvas-toolbar { flex-wrap: wrap; padding: 6px 12px; }
  .zoom-tools { margin-left: auto; }
}

/* 缩放只服务于屏幕。真出纸走的是后端那份打印模板（点「预览打印」），
   但万一路人直接对这个页面按 Ctrl+P，也不能把当前档位的缩放带进纸里 ——
   缩到 60% 的一整版资产负债表，打出来是看不清的。 */
@media print {
  .canvas-zoom { transform: none !important; width: auto !important; }
  .canvas-box { width: auto !important; height: auto !important; min-height: 0; overflow: visible; }
  .table-scroll { overflow: visible !important; }
}
</style>
