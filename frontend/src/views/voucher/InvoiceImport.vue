<template>
  <div class="page invoice-page">
    <div class="invoice-head">
      <div>
        <h2>发票导入</h2>
        <p>解析电子发票后，按科目规则生成未记账凭证。确认前可逐张核对，原始 PDF 会保留在批次中。</p>
      </div>
      <div class="invoice-head-actions">
        <el-button @click="loadAll">
          <el-icon><Refresh /></el-icon>刷新
        </el-button>
        <el-button v-if="batch" @click="newBatch">{{ store.canWrite ? '新建批次' : '返回列表' }}</el-button>
      </div>
    </div>

    <el-tabs v-model="tab" class="invoice-tabs">
      <el-tab-pane label="发票批次" name="batches">
        <!--
          配置与上传并成一行两列（用户 2026-11-24）：上传那块只有「拖放 +
          选文件夹 + 上传」三件事，占满整屏宽度看着空。左边宽一点：配置卡
          里是 2 列 × 3 行表单，等宽会把输入框压得太窄。批次打开时上传卡
          不在，配置卡独占整行。
        -->
        <el-row :gutter="14" class="invoice-top-row">
          <el-col :xs="24" :md="batch ? 24 : 14">
            <el-card shadow="never" class="invoice-config-card">
              <template #header>
                <div class="section-head">
                  <span>自动制证配置</span>
                  <span class="config-head-side">
                    <!-- 自动保存的状态（用户 2026-11-24：去掉「保存配置」按钮，改成填完就存） -->
                    <span v-if="configState.text" class="config-state" :class="configState.cls">{{ configState.text }}</span>
                    <span class="muted">税号判断进项/销项；没命中规则的项目按进项借方、销项贷方兜底</span>
                  </span>
                </div>
              </template>
              <!--
                两列栅格，不是 inline 表单。inline 下标签宽度跟着文字走 ——
                「本单位税号」五个字、「销项税额」四个字，两行的输入框起点就对不齐；
                换行之后按钮又落在第二行飘着，整块看着是散的。固定 label-width 加
                两列，输入框自然成一条线。
              -->
              <!--
                标签一律四个字（单位税号 / 销项税额 / 进项贷方 / 销项借方 /
                进项借方 / 销项贷方）。

                label-width 88px：四个字 56px + 标签自身右边距 12px = 68px，
                剩下的 20px 正好抵掉卡片右边缘的 20px 内边距 —— 左边那一长条
                （标签列）跟右边那条留白看着一样宽，不至于「左边空一大片」
                （用户 2026-11-25）。

                88 而不是 68：68 是「标签刚好贴住输入框」，看着挤；88 留了
                20px 余量，输入框正好 183px（用户 2026-11-25 实测要的宽度）。
              -->
              <el-form :model="config" label-width="88px" class="invoice-config-form">
                <el-row :gutter="28">
                  <el-col :xs="24" :sm="12">
                    <el-form-item label="单位税号">
                      <el-input v-model="config.taxpayer_id" :disabled="!store.canWrite || !configReady" placeholder="请填写" />
                    </el-form-item>
                  </el-col>
                  <el-col :xs="24" :sm="12">
                    <el-form-item label="销项税额">
                      <el-select v-model="config.output_tax_subject_id" :disabled="!store.canWrite || !configReady" filterable clearable :persistent="false">
                        <el-option v-for="s in subjects" :key="s.id" :label="subjectLabel(s)" :value="s.id" />
                      </el-select>
                    </el-form-item>
                  </el-col>
                  <el-col :xs="24" :sm="12">
                    <el-form-item label="进项贷方">
                      <el-select v-model="config.input_credit_subject_id" :disabled="!store.canWrite || !configReady" filterable clearable :persistent="false">
                        <el-option v-for="s in subjects" :key="s.id" :label="subjectLabel(s)" :value="s.id" />
                      </el-select>
                    </el-form-item>
                  </el-col>
                  <el-col :xs="24" :sm="12">
                    <el-form-item label="销项借方">
                      <el-select v-model="config.output_debit_subject_id" :disabled="!store.canWrite || !configReady" filterable clearable :persistent="false">
                        <el-option v-for="s in subjects" :key="s.id" :label="subjectLabel(s)" :value="s.id" />
                      </el-select>
                    </el-form-item>
                  </el-col>
                  <!--
                    兜底科目：没命中任何科目规则的发票项目落到这里。
                    分进项/销项两个 —— 进项票的借方（成本费用）、销项票的贷方（收入），
                    混用必有一边记错。留空 = 不兜底（配不出来的项目仍然报错）。

                    标签叫**进项借方 / 销项贷方**（用户 2026-11-24）而不是「兜底」：
                    跟上面那两栏「进项贷方 / 销项借方」凑成一张 进项·销项 × 借·贷 的
                    四格表 —— 四个科目各管票的一侧，一眼看得出填哪个。
                  -->
                  <el-col :xs="24" :sm="12">
                    <el-form-item label="进项借方">
                      <el-select v-model="config.input_fallback_subject_id" :disabled="!store.canWrite || !configReady" filterable clearable :persistent="false">
                        <el-option v-for="s in subjects" :key="s.id" :label="subjectLabel(s)" :value="s.id" />
                      </el-select>
                    </el-form-item>
                  </el-col>
                  <el-col :xs="24" :sm="12">
                    <el-form-item label="销项贷方">
                      <el-select v-model="config.output_fallback_subject_id" :disabled="!store.canWrite || !configReady" filterable clearable :persistent="false">
                        <el-option v-for="s in subjects" :key="s.id" :label="subjectLabel(s)" :value="s.id" />
                      </el-select>
                    </el-form-item>
                  </el-col>
                </el-row>
                <!--
                  「保存配置」按钮去掉（用户 2026-11-24）：改成填完自动存。
                  状态写在卡头右侧（保存中…/已保存/保存失败）。
                -->
              </el-form>

            </el-card>
          </el-col>

          <el-col v-if="!batch" :xs="24" :md="10">
            <el-card shadow="never" class="invoice-upload-card">
              <template #header>
                <div class="section-head">
                  <span>上传电子发票</span>
                  <span class="muted">合并好的 PDF 也行（每页一张发票）</span>
                </div>
              </template>
              <!--
                拖放自己接，不用 el-upload 的。
                `dataTransfer.files` 在拖进来的是**文件夹**时是空的，只有
                `webkitGetAsEntry` 能递归出里面的文件（见 invoice_upload.js）。
                capture + stop 是为了在事件到达拖拽框之前截住它 —— 否则同一批文件
                会被这里和 el-upload 各收一遍，列表里出现重复行。
                dragover 不拦：让 el-upload 继续负责那个高亮反馈。
              -->
              <div class="upload-drop" @drop.capture.stop.prevent="onDrop">
                <el-upload
                  drag multiple :auto-upload="false" :show-file-list="false" accept=".pdf"
                  :disabled="!store.canWrite" :on-change="onFile"
                >
                  <el-icon class="el-icon--upload"><Upload /></el-icon>
                  <div class="el-upload__text">把 PDF（或整个文件夹）拖到此处，或<em>点击选择文件</em></div>
                </el-upload>
              </div>
              <!--
                「选择文件夹」那一行去掉（用户 2026-11-24）：整行去掉的是
                按钮、隐藏的目录 input 与常驻的上限提示。文件夹照样能选 ——
                拖放区自己接 `webkitGetAsEntry`，「把 PDF（或整个文件夹）
                拖到此处」那句话已经说了；上限超了当场有提示（见 addFiles），
                不必一直摆在那儿。
              -->
              <div v-if="files.length" class="picked-list">
                <div class="picked-head">
                  <span>已选 {{ files.length }} 个 PDF，合计 {{ humanBytes(totalBytes) }}</span>
                  <el-button link type="primary" :disabled="!store.canWrite" @click="clearFiles">清空</el-button>
                </div>
                <div class="picked-scroll">
                  <div v-for="(item, index) in files" :key="itemKey(item, index)" class="picked-row">
                    <span class="picked-name" :title="item.webkitRelativePath || item.name">{{ item.name }}</span>
                    <span class="muted">{{ humanBytes(item.size) }}</span>
                    <el-button link :disabled="!store.canWrite" @click="removeFile(index)">移除</el-button>
                  </div>
                </div>
                <div v-if="skipped.length" class="skipped-note">
                  {{ skipNote(skipped) }}
                </div>
              </div>
              <div class="upload-footer">
                <span class="muted">{{ files.length ? '' : '尚未选择文件' }}</span>
                <!--
                  按钮**不转圈**：用户 2026-11-03 批注 —— 一直转圈会让人以为还得
                  等。解析在后台跑，上传请求一回来就报成功，忙碌状态只用一句
                  「上传中…」表示，按钮不会看起来卡住。
                -->
                <el-button type="primary" :disabled="!files.length || !store.canWrite || uploading" @click="upload">
                  <el-icon><Upload /></el-icon>{{ uploading ? '上传中…' : '上传' }}{{ files.length > 1 ? `（${files.length} 个文件）` : '' }}
                </el-button>
              </div>

            </el-card>
          </el-col>
        </el-row>
        <!--
          处理历史按**顶栏选中的会计期间**展示（用户 2026-11-17 批注：不再
          全量展示）。口径是「这批票是几月的票」—— 按**开票日期**归期，
          不是按上传时间：10 月的票 11 月中才传是常事，按上传月算的话
          10 月那一屏一屏都看不到它，用户会以为没传上来（2026-11-17 线上
          实测就是这个毛病）。一张票都没有日期的批次才退回按上传时间归期。
          别的期间的历史到右上角切。
        -->
        <el-card v-if="!batch" shadow="never" class="invoice-history-card">
          <template #header>
            <span>处理历史<span v-if="periodLabel" class="muted"> · {{ periodLabel }}</span></span>
          </template>
          <el-empty v-if="!history.length"
                    :description="periodLabel
                      ? '本会计期间没有发票批次；别的期间的可在右上角切到对应会计期间查看'
                      : '还没有上传记录'" />
          <el-table v-else :data="history" size="small" border @row-click="loadBatch">
            <el-table-column prop="filename" label="文件" min-width="220" show-overflow-tooltip />
            <el-table-column label="时间" width="180"><template #default="{ row }">{{ formatDateTime(row.created_at) }}</template></el-table-column>
            <el-table-column label="状态" width="110">
              <template #default="{ row }"><el-tag size="small" :type="batchType(row.status)">{{ batchText(row.status) }}</el-tag></template>
            </el-table-column>
            <el-table-column prop="total" label="发票" width="75" align="center" />
            <el-table-column prop="committed_count" label="已入账" width="105" align="center" />
            <el-table-column prop="message" label="备注" min-width="220" show-overflow-tooltip />
          </el-table>
        </el-card>
      </el-tab-pane>

      <!--
        发票检索（用户 2026-11-01 要的）：批次页只管**当前打开的那一批**。
        用户拿着一张纸质发票、或收到一条「那张票入账了吗」的消息时，
        不知道它在哪一批里 —— 找一张票要翻十几个批次的「处理历史」。
        这一页是**跨批次**的检索，条件与口径见 InvoiceSearch.vue。
      -->
      <el-tab-pane label="发票检索" name="search">
        <InvoiceSearch />
      </el-tab-pane>

      <el-tab-pane label="科目规则" name="rules">
        <el-card shadow="never">
          <template #header>
            <div class="section-head">
              <span>供应商 / 项目科目规则</span>
              <div class="section-head-actions">
                <!--
                  入口只有一个按钮（用户 2026-11-18 要的）：原来分开的
                  「新建科目」收进「新增规则」里。本会计期间的批次里**还有
                  匹配不上规则的发票**时，它开「新建科目与规则」那个弹窗 ——
                  照着票把科目和规则一起定下来，不用来回跑两趟；一张都
                  不剩时，它开原来手工加一条规则那个弹窗。
                -->
                <el-button type="primary" :disabled="!store.canWrite || ruleMutationBusy" @click="openRuleEntry">
                  <el-icon><Plus /></el-icon>新增规则
                </el-button>
              </div>
            </div>
          </template>
          <el-table :data="rules" size="small" border>
            <el-table-column label="匹配对象" width="110">
              <template #default="{ row }">{{ row.match_type === 'SELLER' ? '供应商/客户' : '项目名称' }}</template>
            </el-table-column>
            <el-table-column label="发票类型" width="100">
              <template #default="{ row }">{{ invoiceTypeText(row.invoice_type) }}</template>
            </el-table-column>
            <el-table-column prop="keyword" label="关键词" min-width="180" show-overflow-tooltip />
            <el-table-column label="科目" min-width="210">
              <template #default="{ row }">{{ row.subject_code }} {{ row.subject_name }}</template>
            </el-table-column>
            <el-table-column prop="priority" label="优先级" width="85" align="center" />
            <el-table-column label="状态" width="85" align="center">
              <template #default="{ row }"><el-tag size="small" :type="row.active ? 'success' : 'info'">{{ row.active ? '启用' : '停用' }}</el-tag></template>
            </el-table-column>
            <el-table-column label="操作" width="110" fixed="right">
              <template #default="{ row }">
                <el-button link type="danger" :loading="deletingRuleId === row.id"
                           :disabled="!store.canWrite || ruleMutationBusy"
                           @click="removeRule(row)">删除</el-button>
              </template>
            </el-table-column>
          </el-table>
          <el-empty v-if="!rules.length" description="还没有规则，请先新增供应商或项目关键词规则" />
        </el-card>
      </el-tab-pane>
    </el-tabs>

    <template v-if="batch">
      <el-card shadow="never" class="invoice-result-card">
        <template #header>
          <div class="section-head">
            <div class="result-title">
              <span>{{ batch.filename }}</span>
              <el-tag v-if="batch.ocr_used" size="small" type="warning">OCR API 兜底</el-tag>
            </div>
            <div class="result-actions">
              <!--
                只看还没入账的那些，**默认就是开着的**。

                一批几十张票，生成过一轮之后剩下的那几张淹在一堆「已生成」
                里，翻半天找不着 —— 未入账的那批才是待办清单。默认开着，
                打开这个页面看到的就是「还剩多少要做」，不用每次先点一下
                开关才看到正事。

                口径是「这张发票有没有凭证」，不是「状态是什么」：被点了忽略
                的票也没入账，它留在列表里 —— 用户就是靠这张列表把它取消
                忽略、补生成凭证的。
              -->
              <!--
                按钮**不做成主按钮**：这一排里只有「确认生成」是主操作，
                开关要是也染成主色，两个蓝按钮并排，谁是正事就说不清了。
                开关的状态由旁边那一句说明。
              -->
              <el-button v-if="batch.status !== 'PARSING' && batch.status !== 'FAILED'" @click="onlyUnbooked = !onlyUnbooked">
                {{ onlyUnbooked ? '显示全部发票' : '只显示未入账发票' }}
              </el-button>
              <!--
                「当前显示未入账 N 张」与「已加载 N 份对账单…」这两句提示
                **去掉了**（用户 2026-10-29 批注）。

                它们各自解释的是一件**界面上已经看得见的事**：张数在上面的
                概要里写着「共 N 张发票，N 张可生成，N 张已入账」；对账单
                那句解释的是「点一下重算会重新匹配结算科目」—— 而现在
                **打开批次就自动重算**了，那句提示就过期了。

                留着它们的坏处是：两段灰字挤在按钮中间，占掉的是
                「确认生成 N 张凭证」那个主操作的位置，而那才是正事。
              -->
              <el-button v-if="batch.status !== 'PARSING' && batch.status !== 'FAILED'" :disabled="!store.canWrite || batchMutationBusy" :loading="previewing" @click="recalculate">重新计算预览</el-button>
              <!--
                已生成过的批次不能作废：凭证已经在账上了，作废批次删记录、
                删原件，却不会把那几张凭证撤下来 —— 账上留着、记录没了，
                更难查。所以这里直接不让点。
              -->
              <el-button v-if="batch.status !== 'PARSING'" type="danger" plain
                         :disabled="!store.canWrite || batch.status === 'COMMITTED' || batchMutationBusy"
                         :loading="discarding" @click="discard">作废批次</el-button>
              <el-button v-if="batch.status !== 'PARSING' && batch.status !== 'FAILED'" type="primary" :disabled="!store.canWrite || batch.error_count > 0 || !batch.ready_count || batchMutationBusy" :loading="committing" @click="commit">
                确认生成 {{ batch.ready_count || 0 }} 张凭证
              </el-button>
            </div>
          </div>
        </template>
        <el-alert v-if="batch.status === 'PARSING'" type="info" :closable="false" show-icon class="mb"
                  title="正在后台解析。文件已保存，可以离开本页；完成后回到处理历史打开即可。" />
        <el-alert v-else-if="batch.status === 'FAILED'" type="error" :closable="false" show-icon class="mb"
                  :title="batchSummaryTitle" />
        <!--
          「导出异常明细」摆在概要条**右边的空白里**。

          为什么不在卡片头部那排按钮旁边：那一排是「重新计算预览 / 作废批次 /
          确认生成」—— 三个都是**会改数据**的动作。导出是**只读**的，
          混进去容易被当成第四个动作点下去。

          el-alert 的内容区默认按内容宽度排（不撑满），按钮就靠不到右边 ——
          所以下面把内容区撑满，让这一行自己把按钮推到右边。
        -->
        <el-alert v-else
          :type="batch.error_count ? 'error' : 'success'" :closable="false" show-icon class="mb alert-summary"
        >
          <template #title>
            <div class="alert-summary-row">
              <span>{{ batchSummaryTitle }}</span>
              <el-button size="small" :loading="exporting" :disabled="!unbookedCount"
                         @click="exportExceptionDetail">导出异常明细</el-button>
            </div>
          </template>
        </el-alert>
        <el-alert v-if="batch.error_count" type="warning" :closable="false" show-icon class="mb"
                  title="请展开红色发票，修正类型或科目后点击「重新计算预览」；所有异常消除后才能确认。" />
        <el-alert v-if="batch.error_count" type="info" :closable="false" show-icon class="mb"
                  title="合并件里的封面、装订页、重复扫描页都不是发票：展开该行点「忽略这张」，它不会生成凭证，也不再算异常。" />
        <!--
          「可能重复记账」的整批提醒。

          为什么单独一条顶在表上面：这批票默认全部展开，几十张票摊开之后
          「哪几张有提示」要靠扫那一列 —— 而**漏掉一张就是重复记一次账**。
          顶上这一条先告诉用户「这批里有 N 张要核对」，剩下的细节才在行里。
        -->
        <el-alert v-if="duplicateCount" type="warning" :closable="false" show-icon class="mb"
                  :title="`本批有 ${duplicateCount} 张发票在开票当月的账上已经有同额分录，可能是手工已经记过账。展开对应那张核对一下，确认不是同一笔再生成凭证。`" />

        <!--
          默认全部展开（default-expand-all）：这个表的价值就是「一眼看到每张发票
          分了哪些项目、进了哪个科目」，默认收起等于把最该看的东西藏起来，
          每次都要点 23 次箭头才看得全。
          手动收起某一行仍然有效 —— 它只在数据换新（重新计算预览）时重置。
        -->
        <el-table v-if="batch.status !== 'PARSING' && batch.status !== 'FAILED'" :data="visibleInvoices" size="small" border row-key="id" default-expand-all :row-class-name="invoiceRowClass">
          <!--
            整批都已入账的时候，开了筛选的表就是空的 —— 空表本身不说明
            「没有了」还是「筛掉了」，所以这里把话讲全：都入账了，点一下
            就能看全部。
          -->
          <template #empty>
            <div class="invoice-empty">{{ emptyHint }}</div>
          </template>
          <el-table-column type="expand">
            <template #default="{ row }">
              <div class="invoice-detail">
                <!--
                  已被点名忽略的行只留「说明 + 取消忽略」。
                  还摊着一排科目下拉和一张空的明细表，看着像「这张还要填」，
                  而它已经不参与生成凭证了 —— 控件摆在那里只会误导。
                -->
                <div v-if="isIgnored(row)" class="ignored-note">
                  <span>已忽略：这一页不参与生成凭证，也不计为异常；确认时自动跳过。</span>
                  <el-button size="small" :disabled="!store.canWrite || batchMutationBusy"
                             :loading="ignoringId === row.id" @click="toggleIgnored(row)">取消忽略</el-button>
                </div>
                <!--
                  「只显示未入账发票」开着的时候，**被忽略的那几张也要摊开票面
                  明细** —— 它们同样没入账，正是要人工二次核对的那一批。

                  只摊**票面内容**（项目、金额、税额、税率）：被忽略的票还没
                  分科目、没算凭证，摊「入账科目」和「凭证预览」是摊两样还没
                  发生的事；真要入账，点「取消忽略」再「重新计算预览」，那边
                  的科目下拉和凭证预览就都出来了。

                  这里用**原生表格**而不是 el-table：一个批次几十张被忽略的，
                  每张再挂一个 el-table，组件开销会翻倍 —— 上一版把这张表
                  从 47900 个 DOM 节点降到 14372，靠的就是别让组件堆起来。
                -->
                <table v-if="isIgnored(row) && onlyUnbooked" class="ignored-line-table">
                  <thead>
                    <tr>
                      <th class="idx">#</th>
                      <th>发票项目</th>
                      <th class="num">不含税金额</th>
                      <th class="num">税额</th>
                      <th class="mid">税率</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="(line, index) in row.lines" :key="index">
                      <td class="idx">{{ index + 1 }}</td>
                      <td>{{ lineName(line) }}</td>
                      <td class="num">{{ lineAmount(row, index) }}</td>
                      <td class="num">{{ line.tax }}</td>
                      <td class="mid">{{ line.tax_rate }}</td>
                    </tr>
                  </tbody>
                </table>
                <!--
                  这里用**显式的 v-if**而不是 v-else。

                  上一版在这张原生表格后面挂了一个 v-else，结果 v-else 认的
                  是**紧挨着的那张表格**，不是原来那段「已忽略」提示 ——
                  v-else 认的是相邻元素，中间插了东西就认错。被忽略的行在
                  开关关着时反而摊出了整排科目下拉。
                -->
                <template v-if="!isIgnored(row)">
                <!--
                  已入账（已生成）的发票：**这一排控件一个都不能用**。
                  服务端对已生成的记录直接跳过重算，overrides 一律不生效 ——
                  改发票类型、改结算科目、点「忽略这张」，点了都不会发生。

                  那就不摆。摆一排按了没反应的控件，用户只会以为系统坏了。
                -->
                <div v-if="!isCommitted(row)" class="detail-toolbar">
                  <el-form inline size="small" class="detail-toolbar-form">
                    <el-form-item label="发票类型">
                      <el-select :model-value="invoiceTypeFor(row)" :disabled="!store.canWrite || batchMutationBusy" style="width: 74px" @update:model-value="(v) => setInvoiceType(row, v)">
                        <el-option label="进项" value="INPUT" /><el-option label="销项" value="OUTPUT" />
                      </el-select>
                      <!--
                        方向**凭什么判的**：按税号、按名称都是「板上钉钉」的，
                        不必标出来。只有**按对方单位科目推断**出来的方向要标 ——
                        那是从「对方在这个账套里是客户还是供应商」倒推的，
                        用户得一眼看见它不是按自家税号判的，判错了才改得动。
                      -->
                      <el-tag
                        v-if="directionSourceBadge(row)"
                        size="small"
                        :type="directionSourceType(row)"
                        class="settlement-badge"
                        :title="directionSourceHint(row)"
                      >{{ directionSourceText(row) }}</el-tag>
                    </el-form-item>
                    <el-form-item label="税额科目" v-if="invoiceTypeFor(row) === 'OUTPUT'">
                      <!--
                        persistent=false：下拉里的选项**只在展开时才创建**。
                        Element Plus 的 el-select 默认 persistent=true ——
                        那一大堆 el-option 组件在**下拉关着的时候就已经渲染好了**
                        （只是用 v-show 藏起来）。几十张发票全部展开时，
                        「科目下拉数 × 科目表行数」个组件一次性堆出来，
                        就是这个页面卡成这样的原因。
                      -->
                      <el-select :model-value="taxSubjectFor(row)" :disabled="!store.canWrite || batchMutationBusy" filterable :persistent="false" style="width: 128px" @update:model-value="(v) => setTaxSubject(row, v)">
                        <el-option v-for="s in subjects" :key="s.id" :label="subjectLabel(s)" :value="s.id" />
                      </el-select>
                    </el-form-item>
                    <!--
                      「税额」这一格**只放一句短的**。

                      这一排要一行放得下（右边紧跟着「忽略这张 / 重新解析」，
                      挤出去按钮就看不全）。原来那句「不单列，并入第一条
                      明细行」有 13 个字，占掉大半个身位 —— 「不单列」
                      从「这里没有下拉框」就能看出来，说出来是多余的。
                    -->
                    <el-form-item v-else label="税额">
                      <span class="muted">并入第一条明细行</span>
                    </el-form-item>
                    <el-form-item label="结算科目">
                      <el-select :model-value="settlementSubjectFor(row)" :disabled="!store.canWrite || batchMutationBusy" filterable :persistent="false" style="width: 142px" @update:model-value="(v) => setSettlementSubject(row, v)">
                        <el-option v-for="s in subjects" :key="s.id" :label="subjectLabel(s)" :value="s.id" />
                      </el-select>
                      <!--
                        结算科目**从哪来**：人工指定 / 对账单识别 / 配置科目。

                        不标出来的话，用户看到科目被自动改过却不知道为什么 ——
                        而这个科目决定的是钱记到哪个银行账户上，改错了要到
                        对不上账时才发现。徽标把这件事摆到明面上。
                      -->
                      <el-tag
                        v-if="settlementSource(row)"
                        size="small"
                        :type="settlementSourceType(row)"
                        class="settlement-badge"
                      >{{ settlementSourceText(row) }}</el-tag>
                    </el-form-item>
                    <!--
                      「入账时间」：这张票记到哪一天。

                      默认是**开票时间** —— 跟过去完全一样（制证时凭证日期
                      就是开票日期）。手工改了就按改的来：跨月收付款时，
                      账要记在钱动的那天，凭证日期跟着走。

                      日期选择器**只在选了「自定义日期」时才出现**：
                      el-date-picker 的日历面板是常驻渲染的（关着也在
                      DOM 里），几十张发票全部展开时，一堆日历会一起堆
                      出来 —— 这个页面卡过一次，教训记在上面的
                      「persistent=false」注释里。
                    -->
                    <el-form-item label="入账时间">
                      <el-select
                        v-if="bookDateMode(row) !== 'CUSTOM'"
                        :model-value="bookDateMode(row)"
                        :disabled="!store.canWrite || batchMutationBusy"
                        :persistent="false" style="width: 92px"
                        @update:model-value="(v) => setBookDateMode(row, v)"
                      >
                        <el-option label="开票时间" value="ISSUE" />
                        <el-option label="自定义日期" value="CUSTOM" />
                      </el-select>
                      <!--
                        自定义日期时，日期选择器**顶替**那个下拉，不跟它并排。

                        原因：这一排本来就挤（发票类型、税额说明、结算科目、
                        按钮都在），并排放不下 —— 顶替之后这一项的宽度不变，
                        右边的按钮不会被挤出屏幕。

                        清空（×）就是回到「开票时间」。
                      -->
                      <el-date-picker
                        v-else
                        :model-value="bookDateValue(row)"
                        type="date" value-format="YYYY-MM-DD" clearable
                        :disabled="!store.canWrite || batchMutationBusy"
                        style="width: 120px"
                        @update:model-value="(v) => setBookDate(row, v)"
                      />
                    </el-form-item>
                    <!--
                      没有标签：原来那个「这张」是个从两栏布局里剩下的残骸 ——
                      「发票类型 / 税额 / 结算科目 / 这张」读起来像四件并列的事，
                      其实最后那栏只是这一张发票的操作按钮。
                      去掉标签后按钮组自己右对齐，位置比原来更靠边。
                    -->
                    <el-form-item class="row-actions">
                      <!-- 手工先记了账、后来才补传的发票：关联到已有凭证，不再生成重复凭证 -->
                      <el-button size="small" :disabled="!store.canWrite || batchMutationBusy"
                                 @click="openLink(row)">关联凭证</el-button>
                      <el-button size="small" :disabled="!store.canWrite || batchMutationBusy"
                                 :loading="ignoringId === row.id" @click="toggleIgnored(row)">忽略这张</el-button>
                      <!--
                        只有**有问题**的发票才给这个按钮：解析成功的发票重跑一遍
                        不会变好，而按钮一多就分不清哪个是真需要点的。
                      -->
                      <el-button
                        v-if="row.errors?.length"
                        size="small" type="warning" plain
                        :loading="reparsingId === row.id" :disabled="!store.canWrite || batchMutationBusy"
                        @click="reparse(row)"
                      >重新解析</el-button>
                    </el-form-item>
                  </el-form>
                </div>
                <!-- 已入账的发票：说清楚挂的是哪张凭证；手工关联的可以取消关联 -->
                <div v-if="isCommitted(row) && row.voucher_id" class="linked-voucher">
                  <span>
                    {{ row.voucher_source === 'INVOICE' ? '已生成凭证' : '已关联凭证' }}：
                    <strong>{{ row.voucher_no || ('#' + row.voucher_id) }}</strong>
                  </span>
                  <el-button
                    v-if="row.voucher_source !== 'INVOICE'"
                    link type="danger" size="small"
                    :loading="unlinkingId === row.id"
                    :disabled="!store.canWrite || batchMutationBusy"
                    @click="unlinkVoucher(row)"
                  >取消关联</el-button>
                </div>
                <!--
                  结算科目的来源说明：命中了哪条流水、命中的是哪个账户，
                  或者为什么没命中（多账户同额 / 没有对账单）。
                -->
                <div v-if="settlementNote(row)" class="settlement-note">
                  <el-icon><InfoFilled /></el-icon>{{ settlementNote(row) }}
                </div>
                <!--
                  「可能重复记账」：这张发票的金额，在它开票**那个月**的账上
                  已经有同额同向的分录了 —— 常见于「手工先记了账，后来才把
                  票传上来导入」，再生成一张凭证就把同一笔钱记了两遍。

                  **只提示，不拦**：发票号码才是这张票的唯一身份，金额相同
                  不代表是同一笔（管理费每月同额，两张票不是重复）。所以
                  这里把命中的是哪张凭证、哪条分录说清楚，让用户自己判断。

                  放在结算科目说明的下面：两件事都是「这笔钱为什么记到这个
                  科目上」，摆在一起用户不用满屏找。
                -->
                <div v-if="duplicateWarningText(row)" class="duplicate-warning">
                  <el-icon><WarningFilled /></el-icon>
                  <div>
                    <div class="duplicate-warning-title">{{ duplicateWarningText(row) }}</div>
                    <div class="muted">系统不拦，核对后再确认生成。</div>
                  </div>
                </div>
                <div v-if="row.errors?.length" class="invoice-errors">
                  <div v-for="error in row.errors" :key="error">{{ error }}</div>
                </div>
                <el-table :data="row.lines" size="small" border class="line-table">
                  <el-table-column type="index" label="#" width="48" />
                  <!--
                    显示 display_name（发票上印的项目名，不含粘在后面的规格型号/
                    数量），规则仍按 name 匹配 —— 见 text_parser 的说明。
                  -->
                  <el-table-column label="发票项目" min-width="260" show-overflow-tooltip>
                    <template #default="{ row: line }">{{ lineName(line) }}</template>
                  </el-table-column>
                  <!--
                    金额显示的是**实际入账**的那个数（resolution.line_amounts），
                    不是 payload 里的原数 —— 两者可能差在最后一项上那几分钱
                    （为了和发票合计对齐）。显示原数会让人以为凭证算错了。
                  -->
                  <el-table-column label="不含税金额" width="120" align="right">
                    <template #default="{ row: line, $index }">{{ lineAmount(row, $index) }}</template>
                  </el-table-column>
                  <el-table-column prop="tax" label="税额" width="100" align="right" />
                  <el-table-column prop="tax_rate" label="税率" width="80" align="center" />
                  <el-table-column label="入账科目" min-width="230">
                    <!--
                      注意这里的 ``row``：外层展开列的参数是发票记录，
                      内层 ``{ row: line }`` 只是把内层的行改名成了 line，
                      所以 ``row`` 仍然是**那张发票**（不是发票里的某一行）。
                    -->
                    <template #default="{ row: line, $index }">
                      <!--
                        一格里的东西排成一行：下拉**填满整格**（用户
                        2026-11-02 批注：「右边空着干啥」），「兜底」标记
                        跟在右边 —— 有标记时下拉让出标记的位置，两样东西
                        仍然同一行，不会挤成两行字。
                      -->
                      <div class="subject-cell">
                        <!--
                          已入账的发票改不了科目了（服务端跳过重算），
                          摆个下拉框只会让人以为还能改 —— 直接显示
                          「编码 名称」，这一格保持只读。
                        -->
                        <span v-if="isCommitted(row)" class="subject-text">{{ lineSubjectText(row, $index) }}</span>
                        <el-select v-else :model-value="lineSubjectFor(row, $index)" :disabled="!store.canWrite" filterable clearable :persistent="false" @update:model-value="(v) => setLineSubject(row, $index, v)">
                          <el-option v-for="s in subjects" :key="s.id" :label="subjectLabel(s)" :value="s.id" />
                        </el-select>
                        <!--
                          落到兜底科目的行要标出来：它是「先记着、等人核对」，
                          不是「已经对了」。不标出来的话，界面上看不出哪几行是
                          系统替用户猜的。
                        -->
                        <el-tag v-if="isFallbackLine(row, $index)" size="small" type="warning" class="fallback-tag">兜底</el-tag>
                        <!--
                          规则没配、但账套里有个**同名**的往来科目时，
                          系统拿那个科目顶上（对方单位名与科目名一字不差）。
                          这不是规则命中 —— 标出来，用户才知道这个科目是
                          系统替他找的，不对就自己改。
                        -->
                        <el-tag
                          v-if="isNamedAccountLine(row, $index)"
                          size="small"
                          type="info"
                          class="fallback-tag"
                          title="没命中科目规则：这个科目是按对方单位名在账套里找到的同名往来科目"
                        >同名科目</el-tag>
                      </div>
                    </template>
                  </el-table-column>
                </el-table>
                <div class="rounding-note" v-if="row.resolution?.rounding">
                  已有一项按发票合计调整 {{ row.resolution.rounding }}，各项目金额之和与发票金额一致。
                </div>
                <div class="entry-preview" v-if="row.resolution?.entries?.length">
                  <span class="muted">凭证预览：</span>
                  <span v-for="(entry, index) in row.resolution.entries" :key="index" class="entry-chip">
                    {{ entry.direction === 'DEBIT' ? '借' : '贷' }} {{ entrySubjectText(entry) }} {{ entry.amount }}
                    <span v-if="entry.summary" class="entry-summary">{{ entry.summary }}</span>
                  </span>
                </div>
                <!--
                  净额抵成 0 的项目（整额折扣）**不进凭证**：0 金额的分录
                  存不进去，存进去也是一行查不出是哪张票的 0。
                  要说清楚，否则用户看见「凭证预览」里没有这一项，
                  会以为系统漏记了。
                -->
                <div class="zero-note" v-if="row.resolution?.zero_lines?.length">
                  有 {{ row.resolution.zero_lines.length }} 项折扣后净额为 0，未生成分录。
                </div>
                </template>
              </div>
            </template>
          </el-table-column>
          <!-- 分页票（一张发票拆成几页印）合成后跨多页，显示成「1-3」而不是「1」 -->
          <el-table-column prop="page_index" label="页码" width="80" align="center">
            <template #default="{ row }">{{ pageLabel(row) }}</template>
          </el-table-column>
          <el-table-column v-if="batch.sources?.length > 1" prop="source_file" label="来源文件" min-width="170" show-overflow-tooltip />
          <el-table-column prop="invoice_no" label="发票号码" min-width="190" />
          <el-table-column prop="issue_date" label="开票日期" width="120" />
          <el-table-column label="类型" width="85" align="center"><template #default="{ row }">{{ invoiceTypeText(row.invoice_type) }}</template></el-table-column>
          <!--
            状态那一列还要挂一个「可能重复记账」的标签。

            为什么摊在这一列而不是只写在展开行里：这批票默认**全部展开**，
            但用户点的是行、扫的是列 —— 一个「这里有笔账可能记重了」的提示
            藏在几十行展开内容里，等于没有提示。标签在列上，一眼就扫到。
          -->
          <el-table-column label="状态" width="150" align="center">
            <template #default="{ row }">
              <div class="status-cell">
                <el-tag size="small" :type="invoiceStatusTag(row.status)">{{ invoiceStatusText(row.status) }}</el-tag>
                <el-tag v-if="duplicateWarningMatches(row).length" size="small" type="warning">{{ DUPLICATE_WARNING_LABEL }}</el-tag>
              </div>
            </template>
          </el-table-column>
          <el-table-column label="价税合计" width="120" align="right"><template #default="{ row }"><span class="money">{{ reportNumber(row.resolution?.total || row.meta?.total_incl_tax || '') }}</span></template></el-table-column>
        </el-table>
      </el-card>
    </template>

    <el-dialog v-model="ruleVisible" title="新增发票科目规则" width="520px"
               :close-on-click-modal="!savingRule" :close-on-press-escape="!savingRule"
               :show-close="!savingRule">
      <el-form :model="ruleForm" label-width="90px" :disabled="savingRule">
        <el-form-item label="匹配对象"><el-radio-group v-model="ruleForm.match_type"><el-radio value="SELLER">供应商/客户</el-radio><el-radio value="ITEM">项目名称</el-radio></el-radio-group></el-form-item>
        <el-form-item label="发票类型"><el-select v-model="ruleForm.invoice_type" style="width: 200px"><el-option label="进项和销项" value="BOTH" /><el-option label="仅进项" value="INPUT" /><el-option label="仅销项" value="OUTPUT" /></el-select></el-form-item>
        <el-form-item label="关键词"><el-input v-model="ruleForm.keyword" placeholder="如：办公用品、某某科技有限公司" /></el-form-item>
        <el-form-item label="入账科目"><el-select v-model="ruleForm.subject_id" filterable :persistent="false" style="width: 100%"><el-option v-for="s in subjects" :key="s.id" :label="subjectLabel(s)" :value="s.id" /></el-select></el-form-item>
        <el-form-item label="优先级"><el-input-number v-model="ruleForm.priority" :min="-1000" :max="1000" /></el-form-item>
      </el-form>
      <template #footer><el-button :disabled="savingRule" @click="ruleVisible = false">取消</el-button><el-button type="primary" :loading="savingRule" :disabled="savingRule" @click="createRule">保存</el-button></template>
    </el-dialog>

    <!--
      「新建科目」：**一张发票一行**，按所选匹配对象决定要配几条规则。

      按「供应商/客户」匹配时，一条规则覆盖这张票的**所有**项目 —— 这时整张票
      只该有一条规则，不是有几个项目就填几个下拉；按「项目名称」匹配时反过来，
      一个项目一条。两种都摆在同一行里，切一下就换过来，不用逐项再改一遍。
    -->
    <el-dialog v-model="quickVisible" width="min(960px, 94vw)" top="5vh" class="quick-dialog"
               :close-on-click-modal="false" :close-on-press-escape="!quickSaving"
               :show-close="!quickSaving">
      <template #header>
        <div class="quick-head">
          <span class="quick-title">新建科目与规则</span>
          <span class="quick-sub">{{ quickRows.length }} 张发票未匹配到规则<template v-if="periodLabel"> · {{ periodLabel }}</template></span>
        </div>
      </template>
      <div v-loading="quickSaving" class="quick-list">
        <section v-for="row in quickRows" :key="row.record_id" class="quick-card">
          <header class="quick-card-head">
            <span class="quick-invoice-no">{{ row.invoice_no || '无发票号' }}</span>
            <el-tag size="small" effect="plain" :type="row.invoice_type === 'INPUT' ? 'warning' : 'success'">
              {{ row.invoice_type === 'INPUT' ? '进项' : '销项' }}
            </el-tag>
            <span class="quick-party" :title="row.party">{{ row.party || '对方未知' }}</span>
            <span class="quick-badge">{{ row.items.length }} 项待配置</span>
          </header>
          <div class="quick-card-body">
            <el-radio-group v-model="row.match_type" size="small" :disabled="quickSaving" @change="switchMatchType(row)">
              <el-radio-button value="ITEM">按项目名称</el-radio-button>
              <el-radio-button value="SELLER">按供应商/客户</el-radio-button>
            </el-radio-group>
            <div v-if="row.match_type === 'SELLER'" class="quick-rule-row">
              <!-- 与「项目名称」那一列同宽，两种模式的行才对得齐；覆盖了哪些项目看 title -->
              <span class="quick-item-name quick-item-all" :title="row.items.map(i => i.name).join('、')">整票 {{ row.items.length }} 项</span>
              <el-input v-model="row.keyword" size="small" :disabled="quickSaving" placeholder="关键词" />
              <el-select v-model="row.subject_id" size="small" :disabled="quickSaving" filterable :persistent="false" placeholder="入账科目">
                <el-option v-for="s in subjects" :key="s.id" :label="subjectLabel(s)" :value="s.id" />
              </el-select>
              <el-button link type="primary" size="small" :disabled="quickSaving" @click="openQuickSubject(row)">
                <el-icon><Plus /></el-icon>新建科目
              </el-button>
            </div>
            <div v-else class="quick-rule-list">
              <div v-for="(item, index) in row.items" :key="index" class="quick-rule-row">
                <span class="quick-item-name" :title="item.name">{{ item.name }}</span>
                <el-input v-model="item.keyword" size="small" :disabled="quickSaving" placeholder="关键词" />
                <el-select v-model="item.subject_id" size="small" :disabled="quickSaving" filterable :persistent="false" placeholder="入账科目">
                  <el-option v-for="s in subjects" :key="s.id" :label="subjectLabel(s)" :value="s.id" />
                </el-select>
                <el-button link type="primary" size="small" :disabled="quickSaving" @click="openQuickSubject(item)">
                  <el-icon><Plus /></el-icon>新建科目
                </el-button>
              </div>
            </div>
          </div>
        </section>
      </div>
      <template #footer>
        <div class="quick-foot">
          <span class="quick-note">共 {{ quickRows.length }} 张发票未匹配</span>
          <div class="quick-foot-actions">
            <!--
              合并成同一个入口后，手工加一条规则的路不能断：未匹配的票只
              是眼下这几张，用户也可能要给将来同类的票先配好规则。
            -->
            <el-button link type="primary" :disabled="quickSaving" @click="openRule">手工新增规则</el-button>
            <el-button :disabled="quickSaving" @click="quickVisible = false">取消</el-button>
            <el-button type="primary" :loading="quickSaving" :disabled="quickSaving" @click="saveQuickRules">保存</el-button>
          </div>
        </div>
      </template>
    </el-dialog>

    <!-- 关联已有凭证（手工录的凭证）：批次页与检索页共用同一个弹窗 -->
    <InvoiceVoucherLinkDialog
      v-model="linkVisible"
      :book-id="store.bookId"
      :invoice="linkTarget"
      @linked="onLinked"
    />

    <!-- 新建科目复用科目表页那个弹窗：选上级、编码按规则接号、类别方向跟上级走 -->
    <SubjectFormDialog v-model="quickSubjectVisible" :tree="subjectTree" :year="subjectYear"
                       :preset-name="quickSubjectPreset" @saved="onQuickSubjectSaved" />
  </div>
</template>

<script setup>
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { InfoFilled, Plus, Refresh, Upload, WarningFilled } from '@element-plus/icons-vue'
import * as invoiceApi from '@/api/invoice'
import * as subjectApi from '@/api/subject'
import SubjectFormDialog from '@/components/SubjectFormDialog.vue'
const InvoiceVoucherLinkDialog = defineAsyncComponent(
  () => import('@/components/InvoiceVoucherLinkDialog.vue'))
import {
  DEFAULT_UPLOAD_LIMITS, DUPLICATE_WARNING_LABEL, duplicateWarningCount, duplicateWarningMatches,
  duplicateWarningText, filesFromDataTransfer, humanBytes, invoiceStatusTag, invoiceStatusText,
  isCommittedRow, isIgnoredRow, partitionFiles, skipNote,
} from './invoice_upload'
import InvoiceSearch from './InvoiceSearch.vue'
import { useLatestLoad } from '@/composables/useLatestLoad'
import { formatDateTime } from '@/utils/datetime'
import { reportNumber } from '@/utils/format'
import { useSessionStore } from '@/stores/session'

const store = useSessionStore()
const { run: runPageLoad, isStale: isPageLoadStale, invalidate: invalidatePageLoad } =
  useLatestLoad('invoice/page')
const tab = ref('batches')
const subjects = ref([])
const rules = ref([])
const history = ref([])
const batch = ref(null)
const files = ref([])
const skipped = ref([])
// 上限由后端给（/invoices/limits）。兜底值只是让接口没回来之前界面也有个数，
// 不能当成契约 —— 真超了后端会拒，兜底值偏小的话只是提前少选几个文件。
const uploadLimits = ref({ ...DEFAULT_UPLOAD_LIMITS })
const totalBytes = computed(() => files.value.reduce((sum, file) => sum + (file.size || 0), 0))
const uploading = ref(false)
const committing = ref(false)
const discarding = ref(false)
const previewing = ref(false)
// 正在导出异常明细（按钮上的转圈）。导出会下载一个文件，
// 用户等的是文件，所以按钮得给个「在动」的反馈。按账套和批次记，
// 切到别的批次时不能拿原批次的下载冒充当前批次还在处理。
const exportingBatchKeys = ref(new Set())
const exportKey = (bookId, batchId) => `${bookId}:${batchId}`
const exporting = computed(() => {
  const current = batch.value
  if (!store.bookId || !current?.id) return false
  return exportingBatchKeys.value.has(exportKey(store.bookId, current.id))
})
// 正在重新解析的那一张（按钮上的 loading）。用 id 而不是布尔量 ——
// 一批几十张发票，哪一张转圈要能看出来。
const reparsingId = ref(null)
// 正在点名忽略/取消忽略的那一行。用来挡重复点击，也是按钮上的转圈。
const ignoringId = ref(null)
// 正在保存「入账时间」的那一行。用来挡重复点击（一行只让改一次）。
const savingDateId = ref(null)
// 正在取消「发票—已有凭证」关联的那一行。
const unlinkingId = ref(null)
// 关联已有凭证弹窗
const linkVisible = ref(false)
const linkTarget = ref(null)
const batchMutationBusy = computed(() => (
  committing.value
  || discarding.value
  || previewing.value
  || ignoringId.value !== null
  || reparsingId.value !== null
  || savingDateId.value !== null
  || unlinkingId.value !== null
))
const savingRule = ref(false)
const deletingRuleId = ref(null)
// 兜底科目也在这里：saveConfig 整个 config 提交，少一个字段就等于把那一项清空。
const config = reactive({
  taxpayer_id: '',
  output_tax_subject_id: null,
  input_credit_subject_id: null,
  output_debit_subject_id: null,
  input_fallback_subject_id: null,
  output_fallback_subject_id: null,
})

// ---- 自动制证配置：填完就存（用户 2026-11-24，页面上不留「保存配置」按钮） ----
//
// 六个字段共用一个保存口：改了就存，文本输入防抖 400ms（打字过程中不发请求），
// 下拉选中也跟着走同一条路（多等 0.4 秒而已，换来一套代码）。
//
// 四件容易写错的事：
// 1. **回填不是改动**：loadAll 把后端的数据填回表单 —— 这会触发 watch，照着
//    就存等于凭空写一遍。判据是「表单现在的值 == 已知与服务端一致的值」
//    （knownConfig 快照），不是标志位：watch 是异步的，标志位等不到它。
//    **反过来也成立**：表单与基线不同 = 有待存的改动，回填时不能拿服务端的
//    旧值盖掉它（用户会以为刚敲的字被吃了）。
// 2. **请求会乱序**：改完 A 立刻改 B，A 的响应后到会把 B 的新值盖回去。
//    所以响应**一律不回填表单** —— 基线只认「刚发出去的那份」；表单与基线
//    还不同就说明期间又改了，落地后接着存一次。
// 3. **换账套**：请求要打给**改动发生时**那本账。定时器晚到 0.4 秒时
//    store.bookId 可能已经换成别的账了，所以账套在调度那一刻就记下。
// 4. **读不到配置就不许存**：表单里是空默认值，存回去等于清空用户配好的科目。
const CONFIG_KEYS = [
  'taxpayer_id', 'output_tax_subject_id', 'input_credit_subject_id',
  'output_debit_subject_id', 'input_fallback_subject_id', 'output_fallback_subject_id',
]
// 表单刚回填完之前不许触发保存
const configReady = ref(false)
const configState = reactive({ text: '', cls: '' })
// 已知与服务端一致的那份值（快照字符串）。表单与它不同 = 用户改了。
let knownConfig = ''
// 与 knownConfig 对应的服务端版本号；还没配过（无配置行）时是 null，保存发 0。
let configVersion = null
let configTimer = null
let configSaving = false
// 在途的保存请求。loadAll 读配置前先等它落地，免得 GET 拿到提交前的旧值。
let configInFlight = null
// 上一次失败的那份内容：同样的内容不自动重试，期间又改过才值得再存。
let failedConfig = null
// 版本冲突（别的页签/设备/人先存过）：不再自动保存，等用户刷新页面。
let configConflict = false
// 改动发生时的那本账。定时器晚到时 store.bookId 可能已经换成别的账了。
let pendingBookId = null

function configSnapshot(src = config) {
  return JSON.stringify(CONFIG_KEYS.map((k) => src[k] ?? null))
}

/** 有没有还没落库的改动：表单与基线不同就是。 */
function configHasPending() {
  return configSnapshot() !== knownConfig
}

function scheduleConfigSave() {
  if (configConflict) return
  if (!configReady.value || !store.canWrite) return
  if (!configHasPending()) return       // 回填/回写，不是用户改的
  pendingBookId = store.bookId
  clearTimeout(configTimer)
  configTimer = setTimeout(flushConfigSave, 400)
}

async function flushConfigSave(afterUnmount = false) {
  clearTimeout(configTimer)
  configTimer = null
  if (!afterUnmount && (!configReady.value || !store.canWrite)) return
  if (configConflict) return            // 冲突后不自动覆盖，等用户刷新
  if (configSaving) return              // 在飞：它落地后会再看一眼（见 finally）
  const bookId = pendingBookId || store.bookId
  const sent = configSnapshot()         // 这一次发出去的是哪一份
  if (sent === knownConfig) return      // 没有待存的
  const payload = Object.fromEntries(CONFIG_KEYS.map((k) => [k, config[k] ?? null]))
  // 带上读到的版本号：别的页签/设备在这期间存过就回 409，不静默覆盖。
  const request = invoiceApi.saveConfig(bookId, { ...payload, expected_version: configVersion ?? 0 })
  configInFlight = request
  configSaving = true
  configState.text = '保存中…'
  configState.cls = 'saving'
  let ok = false
  try {
    const saved = await request
    ok = true
    failedConfig = null
    // 基线认「刚发出去的那份」：后端会 trim 税号，拿响应回填会把用户正在
    // 输入的内容改掉（所以响应一律不回填表单）。
    knownConfig = sent
    if (saved && typeof saved.version === 'number') configVersion = saved.version
    configState.text = '已保存'
    configState.cls = 'saved'
  } catch (err) {
    // **红字只弹一次**：http 拦截器（api/client.js）已经按后端给的 detail
    // 弹过了，这里再弹就是两条一模一样的消息。存失败**不回滚表单**：
    // 用户填的东西还在，改一下再存即可。
    failedConfig = sent
    if (err?.response?.status === 409) {
      // 别的页签/设备/人先存过：手里这份是旧快照，整包覆盖会把人家刚改的
      // 字段写回旧值。停下来，等用户刷新拿到最新配置再改。
      configConflict = true
      configState.text = '配置已在其他页面修改，请刷新页面'
      configState.cls = 'error'
    } else {
      configState.text = '保存失败'
      configState.cls = 'error'
    }
  } finally {
    if (configInFlight === request) configInFlight = null
    configSaving = false
    // 成功之后再看一眼：期间又改了（表单与基线仍不同）就接着存。
    // 失败**不自动重试同样的内容**（再发一次还是同样的错），但期间又改了
    // 新内容就不能吞掉 —— 那是用户的下一笔修改，重新排队再存。
    if (ok && configHasPending()) flushConfigSave(!configReady.value)
    else if (!ok && !configConflict && configHasPending() && configSnapshot() !== failedConfig) {
      if (configReady.value) scheduleConfigSave()
      else if (!viewAlive) flushConfigSave(true)
    }
  }
}

// 刷新、关标签页不走 Vue 的 onBeforeUnmount —— 最后 0.4 秒的输入还在防抖
// 定时器里，普通 axios 也会随页面销毁被掐断。pagehide 里用 keepalive 的
// fetch 把最新一份发出去（PUT 是幂等的，同一份内容重发没有副作用）。
function flushConfigOnPageHide() {
  clearTimeout(configTimer)
  configTimer = null
  if (configConflict || !configReady.value || !store.canWrite) return
  const sent = configSnapshot()
  // 没有待存改动、也没有会被页面销毁掐断的在途请求：什么都不用发。
  if (sent === knownConfig && !configSaving) return
  const bookId = pendingBookId || store.bookId
  if (!bookId) return
  const payload = Object.fromEntries(CONFIG_KEYS.map((k) => [k, config[k] ?? null]))
  invoiceApi.saveConfigOnLeave(bookId, { ...payload, expected_version: configVersion ?? 0 })
}

// 切到后台/切页签时防抖定时器会被浏览器节流，顺手把待存的改动发掉。
function onVisibilityChange() {
  if (document.visibilityState === 'hidden') flushConfigSave()
}

watch(config, scheduleConfigSave, { deep: true })
const overrides = reactive({})
const ruleVisible = ref(false)
const ruleForm = reactive({ match_type: 'SELLER', invoice_type: 'BOTH', keyword: '', subject_id: null, priority: 0, active: true })

/**
 * 本会计期间的批次里**匹配不到规则**的发票（「新增规则」入口分流的数据源）。
 *
 * 期间归属按票的开票日期（服务端口径）：10 月的票 11 月中才传，在 10 月
 * 那一屏也要看见它。
 *
 * 按当前规则现算，不读上次预览的落库结论 —— 规则刚配好的发票不会再被
 * 列出来。空着就走手工加一条规则那个弹窗。
 */
const unmatchedRows = ref([])
let unmatchedSeq = 0
const quickVisible = ref(false)
const quickRows = ref([])
const quickSaving = ref(false)
const ruleMutationBusy = computed(() => (
  savingRule.value || quickSaving.value || deletingRuleId.value !== null
))
// 正在为哪一行建科目（弹窗保存后要把新科目填回这一行）。
const quickSubjectRow = ref(null)
const quickSubjectVisible = ref(false)
// 建科目时把这一行的关键词当名称预填好（项目名/供应商名），不用再抄一遍
const quickSubjectPreset = ref('')
// 科目树按需拉：只有点「新建科目」才需要它，平时那一下白拉。
const subjectTree = ref([])
let subjectTreeContext = ''
let quickSubjectSeq = 0
const periodLabel = computed(() => {
  const period = store.currentPeriod
  return period ? `${period.year} 年 ${period.month} 月` : ''
})
const periodParams = computed(() => {
  const period = store.currentPeriod
  return period ? { year: period.year, month: period.month } : undefined
})
// 新科目落在**当前会计年度**的科目表上：规则按编码跨年搬，建在这一年
// 与科目表页面的默认口径一致。
const subjectYear = computed(() => store.currentPeriod?.year || store.currentYear || 0)

const subjectLabel = (s) => `${s.code} ${s.name}`

/**
 * 结算科目的来源。
 *
 * 三种：MANUAL 人工指定 / STATEMENT 对账单识别 / CONFIG 自动制证配置。
 * **界面上必须标出来** —— 结算科目决定钱记到哪个银行账户，
 * 「这个科目为什么跟我配的不一样」是用户第一个会问的问题。
 */
const settlementSource = (row) => row?.resolution?.settlement_source || ''
const settlementSourceText = (row) => ({
  MANUAL: '人工指定',
  STATEMENT: '对账单识别',
  CONFIG: '配置科目',
}[settlementSource(row)] || settlementSource(row))
const settlementSourceType = (row) => ({
  MANUAL: 'info',
  STATEMENT: 'success',
  CONFIG: 'warning',
}[settlementSource(row)] || 'info')
const settlementNote = (row) => row?.resolution?.settlement_note || ''

/**
 * 进项/销项**凭什么判出来的**。
 *
 * MANUAL 人工指定 / TAX_ID 按税号 / NAME 按单位名称 /
 * COUNTERPARTY 按对方单位科目推断 / SAVED 沿用上次判定。
 *
 * 只有「按对方单位科目推断」与「沿用上次判定」要摆到界面上 ——
 * 按自家税号判的是板上钉钉的，标出来只是噪声；而推断出来的方向用户
 * 得一眼看见它不是按税号判的。
 */
const directionSource = (row) => row?.resolution?.direction_source || ''
const DIRECTION_SOURCE_TEXT = {
  COUNTERPARTY: '科目推断',
  SAVED: '沿用上次',
}
const directionSourceBadge = (row) => Boolean(DIRECTION_SOURCE_TEXT[directionSource(row)])
const directionSourceText = (row) => DIRECTION_SOURCE_TEXT[directionSource(row)] || ''
const directionSourceType = (row) => (directionSource(row) === 'SAVED' ? 'info' : 'warning')
const directionSourceHint = (row) => (directionSource(row) === 'SAVED'
  ? '这张票的方向是上次判定留下的 —— 按现在的单位税号或单位名已经判不出（或者判出来的不一样）。不对就改成正确的。'
  : '方向不是按本方税号判的，是按对方单位在本账套里的往来科目推断的 —— 不对就改成正确的。')

const invoiceTypeText = (v) => ({ INPUT: '进项', OUTPUT: '销项', BOTH: '进项和销项', UNKNOWN: '未判断' }[v] || v || '未判断')
const itemKey = (file, index) => `${file.name}|${file.size}|${file.lastModified || index}`
// 分页票跨了几页就显示成「起-止」；普通单页发票仍显示一个页码。
const pageLabel = (row) => {
  const span = Number(row.page_span || 1)
  const first = Number(row.page_index || 0) + 1
  return span > 1 ? `${first}-${first + span - 1}` : String(first)
}
// 一句话把「几张可生成 / 几张有问题 / 几张被忽略」讲全 —— 少了「已忽略」这一项
// 的话，被合并进来的封面页会让人以为批次比预想的多。
// 「只显示未入账发票」：开着的时候，表里只剩**还没生成凭证**的那些。
//
// 默认**开着**（用户 2026-10-26 要求）：这个页面是「还剩多少票要入账」
// 的待办清单，默认把已入账的藏起来，打开就看到正事。已入账的那些并没有
// 消失 —— 点「显示全部发票」随时能翻出来，数目也会在旁边讲清楚。
//
// 口径是「有没有凭证」，不是「状态是什么」：一张被点了忽略的发票也没
// 入账，它该留在列表里 —— 用户就是靠这个列表把它取消忽略、补生成凭证的。
const onlyUnbooked = ref(true)
const allInvoices = computed(() => batch.value?.invoices || [])
// 这一批**还没入账**的那些。判据只写这一处，下面三样都由它算出来：
// **有没有凭证**，不是状态写的什么 —— 凭证被删掉时状态还停在 COMMITTED，
// 那张票其实已经不在账上了。与后端导出（app/invoice/export.py）、
// service.status_counts 是同一个判据。
const unbookedRows = computed(() => allInvoices.value.filter(row => !row.voucher_id))
const visibleInvoices = computed(() => onlyUnbooked.value ? unbookedRows.value : allInvoices.value)
// 被筛掉的那几张（已生成凭证的）—— 用来把「藏了多少」讲清楚。
const bookedCount = computed(() => allInvoices.value.length - unbookedRows.value.length)
// 这一批**还没入账**的张数 —— 导出异常明细导的就是它们。
const unbookedCount = computed(() => unbookedRows.value.length)
// 空表时要讲清楚是「筛掉了」还是「本来就没有」—— 空表本身不说明任何事。
const emptyHint = computed(() => {
  if (onlyUnbooked.value && bookedCount.value) {
    return `这批 ${bookedCount.value} 张发票都已入账 —— 点「显示全部发票」看全部记录。`
  }
  return '这个批次还没有发票记录。'
})
// 这一批里有几张要提示「可能重复记账」。
//
// 概要那一行与顶上那条提醒都要用它 —— 只在一处说的话，用户扫一眼概要
// 就过去了，没看见那条提醒。
const duplicateCount = computed(() => duplicateWarningCount(allInvoices.value))
const batchSummaryTitle = computed(() => {
  const current = batch.value
  if (!current) return ''
  if (current.status === 'PARSING') return '正在后台解析，可以离开本页'
  if (current.status === 'FAILED') return current.message || '解析失败，请重新上传'
  const parts = [`共 ${current.total} 张发票`]
  if (current.ready_count) parts.push(`${current.ready_count} 张可生成`)
  // 已入账的张数要讲出来：补生成（取消忽略后再确认）之后，
  // 用户得知道这一批到底生成了多少张，别把两轮加起来算重了。
  if (current.committed_count) parts.push(`${current.committed_count} 张已入账`)
  if (current.error_count) parts.push(`${current.error_count} 张有问题`)
  if (current.ignored_count) parts.push(`${current.ignored_count} 张已忽略`)
  // 「可能重复记账」也要讲出来 —— 它是**这一批最该被人看到的一句话**：
  // 这几张票的金额在同月账上已经有分录了，再生成一张就把钱记两遍。
  if (duplicateCount.value) parts.push(`${duplicateCount.value} 张可能重复记账`)
  return parts.join('，')
})
const batchText = (v) => ({ PARSING: '解析中', FAILED: '解析失败', PENDING: '待确认', COMMITTED: '已生成', DISCARDED: '已作废' }[v] || v)
const batchType = (v) => ({ PARSING: 'info', FAILED: 'danger', PENDING: 'warning', COMMITTED: 'success', DISCARDED: 'info' }[v] || '')

// 选文件、拖文件、选文件夹都汇到这一处：追加、去重、挑出 PDF，
// 非 PDF 进 skipped（会被提示出来，不无声消失）。
function addFiles(list) {
  const { pdfs, skipped: ignored } = partitionFiles(list)
  if (ignored.length) skipped.value = [...new Set([...skipped.value, ...ignored])]
  files.value = [...files.value, ...pdfs]
  const { maxFiles, maxTotalBytes } = uploadLimits.value
  if (files.value.length > maxFiles) {
    ElMessage.warning(`一次最多上传 ${maxFiles} 个文件，多出来的没有加入`)
    files.value = files.value.slice(0, maxFiles)
  }
  if (totalBytes.value > maxTotalBytes) {
    ElMessage.warning(`已选文件合计 ${humanBytes(totalBytes.value)}，超过单次上限 ${humanBytes(maxTotalBytes)}，请先移除几个`)
  }
  return files.value.length
}
function onFile(_value, list) { addFiles(list.map((item) => item.raw || item)) }
async function onDrop(event) {
  const picked = await filesFromDataTransfer(event.dataTransfer)
  if (picked.length) addFiles(picked)
}
function removeFile(index) { files.value.splice(index, 1) }
function clearFiles() { files.value = []; skipped.value = [] }
function ensureOverride(row) {
  if (!overrides[row.id]) overrides[row.id] = { line_subjects: {} }
  overrides[row.id].line_subjects ||= {}
  return overrides[row.id]
}
function invoiceTypeFor(row) { return overrides[row.id]?.invoice_type || row.invoice_type || 'UNKNOWN' }
function lineSubjectFor(row, index) {
  return overrides[row.id]?.line_subjects?.[String(index)] ?? row.resolution?.line_resolution?.[index]?.subject_id ?? null
}
function taxSubjectFor(row) {
  // 进项不单列税额（小微企业不做进项抵扣），只有销项才需要税额科目。
  if (invoiceTypeFor(row) !== 'OUTPUT') return null
  return overrides[row.id]?.tax_subject_id || config.output_tax_subject_id
}
function settlementSubjectFor(row) {
  const input = invoiceTypeFor(row) === 'INPUT'
  const manual = overrides[row.id]?.settlement_subject_id
  if (manual) return manual
  const resolution = row.resolution
  const effectiveType = invoiceTypeFor(row)
  if (resolution && (!resolution.invoice_type || resolution.invoice_type === effectiveType)) {
    const direction = input ? 'CREDIT' : 'DEBIT'
    const entry = resolution.entries?.find((item) => item.direction === direction)
    if (entry?.subject_id) return entry.subject_id
  }
  return input ? config.input_credit_subject_id : config.output_debit_subject_id
}
/**
 * 「入账时间」：默认开票时间，人工改过就按改的来。
 *
 * 覆盖项里存两样：``book_date_mode``（ISSUE / CUSTOM）与 ``book_date``
 * （自定义时那一天）。ISSUE 时 ``book_date`` 存**空串**而不是删掉 ——
 * 服务端把落库的覆盖项与新传的合并（落库的垫底），删键是删不掉的。
 */
const bookDateMode = (row) => overrides[row.id]?.book_date_mode || row.resolution?.book_date_mode || 'ISSUE'
const bookDateValue = (row) => overrides[row.id]?.book_date ?? row.resolution?.book_date ?? row.issue_date ?? ''

async function setBookDateMode(row, mode) {
  if (batchMutationBusy.value || !store.canWrite) return
  const override = ensureOverride(row)
  override.book_date_mode = mode
  if (mode === 'ISSUE') override.book_date = ''
  else if (!override.book_date) override.book_date = bookDateValue(row) || row.issue_date || ''
  await saveBookDate(row)
}
async function setBookDate(row, value) {
  if (batchMutationBusy.value || !store.canWrite) return
  const override = ensureOverride(row)
  if (!value) {
    // 清空了就是回到「开票时间」—— 那个下拉会重新出现。
    override.book_date_mode = 'ISSUE'
    override.book_date = ''
  } else {
    override.book_date_mode = 'CUSTOM'
    override.book_date = value
  }
  await saveBookDate(row)
}
/**
 * 改完「入账时间」，**立刻落库**。
 *
 * 与「忽略这张」同一个道理：改入账时间是用户**已经做好的决定** ——
 * 改完就该按新日期生成凭证，不能还等用户再点一次「重新计算预览」。
 * 服务端只重算这一张（别的记录上还没确认的改动不跟着落库）。
 */
async function saveBookDate(row) {
  if (batchMutationBusy.value || !store.bookId || !batch.value?.id) return
  const bookId = store.bookId
  const batchId = batch.value.id
  const payload = overridePayload()
  savingDateId.value = row.id
  try {
    const payloadAfterSave = await invoiceApi.previewRecord(bookId, batchId, row.id, payload)
    if (store.bookId !== bookId || batch.value?.id !== batchId) {
      ElMessage.success('原批次的入账时间已保存')
      return
    }
    mergeBatchPayload(payloadAfterSave)
  } catch (err) {
    const detail = err?.response?.data?.detail || '入账时间保存失败'
    ElMessage.error(store.bookId === bookId && batch.value?.id === batchId
      ? detail : `原批次：${detail}`)
  } finally {
    if (savingDateId.value === row.id) savingDateId.value = null
  }
}
// ---- 关联已有凭证 --------------------------------------------------------
function openLink(row) {
  if (!store.canWrite || batchMutationBusy.value) return
  linkTarget.value = row
  linkVisible.value = true
}

/** 关联成功后整批重新取一次：这一张变成已入账，批次的计数与按钮都要跟着变。 */
async function onLinked(result) {
  linkVisible.value = false
  const bookId = store.bookId
  const batchId = batch.value?.id
  if (!bookId || !batchId) return
  try {
    const updated = await invoiceApi.getBatch(bookId, batchId)
    if (store.bookId === bookId && batch.value?.id === batchId) mergeBatchPayload(updated)
  } catch {
    ElMessage.warning(`已关联到凭证 ${result.voucher_no}，但批次刷新失败；请刷新页面后查看最新状态`)
  }
}

async function unlinkVoucher(row) {
  if (!store.canWrite || batchMutationBusy.value || !batch.value?.id) return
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
  const batchId = batch.value.id
  unlinkingId.value = row.id
  let unlinked = false
  try {
    await invoiceApi.unlinkRecordVoucher(bookId, row.id)
    unlinked = true
    const updated = await invoiceApi.getBatch(bookId, batchId)
    if (store.bookId !== bookId || batch.value?.id !== batchId) return
    mergeBatchPayload(updated)
    ElMessage.success('已取消关联，发票回到「可生成」')
  } catch {
    // 取消失败时请求拦截器已按后端 detail 弹过；成功但刷新失败要单独说
    if (unlinked) ElMessage.warning('已取消关联，但批次刷新失败；请刷新页面后查看最新状态')
  } finally {
    if (unlinkingId.value === row.id) unlinkingId.value = null
  }
}

function setInvoiceType(row, value) {
  if (batchMutationBusy.value) return
  ensureOverride(row).invoice_type = value
}
function setTaxSubject(row, value) {
  if (batchMutationBusy.value) return
  ensureOverride(row).tax_subject_id = value
}
function setSettlementSubject(row, value) {
  if (batchMutationBusy.value) return
  ensureOverride(row).settlement_subject_id = value
}
function setLineSubject(row, index, value) { ensureOverride(row).line_subjects[String(index)] = value }
function invoiceRowClass({ row }) { return row.status === 'REJECTED' ? 'invoice-row-bad' : '' }
// 发票上印的项目名：display_name 是干净的（规格型号/数量没粘进来），没有就退回 name。
function lineName(line) { return line?.display_name || line?.name || '' }
// 这行是不是落到了兜底科目上（服务端算的，不是前端猜的）。
function isFallbackLine(row, index) { return row.resolution?.line_resolution?.[index]?.fallback === true }
// 这行是不是「没命中规则、按对方单位名找到的同名往来科目」（服务端算的）。
function isNamedAccountLine(row, index) {
  return row.resolution?.line_resolution?.[index]?.reason === '同名往来科目'
}
// 科目 id → 「编码 名称」。
//
// 服务端返回的 resolution 里已经带了编码和名称；这里再兜一层，
// 是因为科目表按年度各有一份（同一套编码、两套 id），跨年度时前端
// 手里的科目表可能对不上 —— 对不上就只显示 id，不编一个名字上去。
function subjectText(id) {
  if (id === null || id === undefined || id === '') return ''
  const hit = subjects.value.find(item => item.id === id)
  return hit ? subjectLabel(hit) : `科目 #${id}`
}
// 某一行最终记到了哪个科目（已入账的发票只能显示结果，不能改）。
function lineSubjectText(row, index) {
  const item = row.resolution?.line_resolution?.[index]
  if (!item) return ''
  if (item.subject_code) return `${item.subject_code} ${item.subject_name || ''}`.trim()
  return subjectText(item.subject_id)
}
// 凭证预览里那条分录的科目：服务端给了就用服务端的，没给再查本地科目表。
function entrySubjectText(entry) {
  if (entry?.subject_code) return `${entry.subject_code} ${entry.subject_name || ''}`.trim()
  return subjectText(entry?.subject_id)
}
// 这一行**实际入账**的金额：服务端算好的（含与发票合计对齐的那几分钱）。
function lineAmount(row, index) {
  const effective = row.resolution?.line_amounts?.[String(index)]
  return effective ?? row.lines?.[index]?.amount ?? ''
}

async function loadAll() {
  if (!store.bookId) return
  // 在途的配置保存先落地再读：GET 若赶在 PUT 提交前返回旧值，会把刚存的
  // 字段回填成旧值，基线（knownConfig / configVersion）也跟着回到旧版，
  // 之后随便再改一下就把旧值整包写回去。
  while (configInFlight) {
    try { await configInFlight } catch { /* 失败由保存流程自己处理 */ }
  }
  const bookId = store.bookId
  const subjectYearValue = subjectYear.value
  const params = periodParams.value
  const activeTab = tab.value
  const unmatchedSeqAtStart = ++unmatchedSeq
  // **表单里有还没落库的改动时，回填会把它盖掉**（用户会以为刚敲的字被
  // 吃了）。首次回填之前 configReady 还是 false，那时谈不上「改动」。
  const hadConfig = configReady.value
  const keepEdits = hadConfig && configHasPending()
  // 回填期间不许触发自动保存（表单里的值还没跟服务端对齐）
  configReady.value = false
  let cfg, flat, ruleRows, batches, limits, misses
  try {
    const loaded = await runPageLoad(() => Promise.all([
      invoiceApi.getConfig(bookId),
      // **年度必带**：科目表每个年度各有一份（后端迁移 0032）
      subjectApi.subjectFlat(bookId, { year: subjectYearValue }),
      invoiceApi.listRules(bookId),
      // 处理历史只给**本会计期间相关**的那批，别的期间到右上角切
      invoiceApi.listBatches(bookId, params),
      invoiceApi.getLimits(bookId).catch(() => null),
      // 期间还没定下来时没有「本期」，也就谈不上「本期未匹配」。
      // 只在**科目规则**这一页要它：这份清单要把本期批次的发票逐行重算一遍，
      // 进来就要看一眼上传页面的人不必付这份开销。
      params && activeTab === 'rules'
        ? invoiceApi.unmatchedInvoices(bookId, params) : [],
    ]))
    if (isPageLoadStale(loaded)) return
    ;[cfg, flat, ruleRows, batches, limits, misses] = loaded
  } catch (err) {
    // **读不到服务端那份配置就不许自动保存**：表单里是空默认值，存回去
    // 等于清空用户配好的科目。也不能一声不吭 —— 卡头那行字写下来，
    // 不然用户改什么都没反应，只当是已经存好了。
    configState.text = '配置没读到，改动暂不保存'
    configState.cls = 'error'
    throw err
  }
  if (limits) uploadLimits.value = { maxFiles: limits.max_files, maxTotalBytes: limits.max_total_bytes }
  // 发起加载时还没有改动，不代表响应回来时用户没开始输入。落地前再判一次，
  // 避免把等待期间的新草稿盖回服务端旧值。
  const preserveEdits = hadConfig && configHasPending()
  if (!keepEdits && !preserveEdits) {
    Object.assign(config, cfg)
    // 基线 = 现在这份（与后端一致）。之后表单与它不同，才是用户改了。
    knownConfig = configSnapshot()
    configVersion = typeof cfg?.version === 'number' ? cfg.version : null
    configConflict = false
  }
  configReady.value = true
  // 刚才那趟没把用户的改动盖掉的话，改动还欠着一趟 —— 补上。
  if (configHasPending()) scheduleConfigSave()
  // 读回来了，之前那句「没读到」就不该再挂着。
  if (configState.cls === 'error') { configState.text = ''; configState.cls = '' }
  subjects.value = flat
  rules.value = ruleRows
  history.value = batches
  if (activeTab === tab.value && unmatchedSeqAtStart === unmatchedSeq) {
    unmatchedRows.value = misses || []
  }
}
let batchPollTimer = null
let pollingBatchId = null
let uploadSeq = 0
let viewAlive = true

function stopBatchPolling() {
  clearTimeout(batchPollTimer)
  batchPollTimer = null
  pollingBatchId = null
}

/**
 * 后台解析完成前只轮询批次详情，不阻塞页面，也不让用户干等。
 *
 * getBatch 必须跳过前端 GET 缓存；否则第一趟「解析中」会一直被当成最新状态。
 */
async function pollBatch(id) {
  if (!viewAlive) return false
  if (pollingBatchId !== id) return false
  const bookId = store.bookId
  if (!bookId) { stopBatchPolling(); return false }
  let latest
  try {
    latest = await invoiceApi.getBatch(bookId, id)
  } catch (err) {
    if (!viewAlive || store.bookId !== bookId) { stopBatchPolling(); return false }
    if (pollingBatchId === id) batchPollTimer = setTimeout(() => pollBatch(id), 2000)
    return false
  }
  // 在途切了账套：这趟查的是原账套的批次，不能再写进当前页、也不能续拨，
  // 否则下一跳会拿新账套的 id 去查旧批次的号。
  if (!viewAlive || store.bookId !== bookId) { stopBatchPolling(); return false }
  if (pollingBatchId !== id || batch.value?.id !== id) return false
  batch.value = latest
  if (latest.status === 'PARSING') {
    batchPollTimer = setTimeout(() => pollBatch(id), 1500)
    return true
  }
  stopBatchPolling()
  await loadAll()
  if (latest.status === 'FAILED') {
    ElMessage.error(latest.message || '发票解析失败，请重新上传')
    return true
  }
  ElMessage.success(`解析完成：${latest.total} 张发票`)
  if (latest.ignored_count) ElMessage.warning(`其中 ${latest.ignored_count} 张被忽略`)
  if (latest.error_count) ElMessage.warning(`${latest.error_count} 张需要核对后才能确认`)
  return true
}

function startBatchPolling(id) {
  if (!viewAlive) return
  stopBatchPolling()
  pollingBatchId = id
  void pollBatch(id)
}

async function upload() {
  if (uploading.value || !files.value.length || !store.canWrite) return false
  const bookId = store.bookId
  if (!bookId) return false
  const uploadFiles = files.value.slice()
  const seq = ++uploadSeq
  uploading.value = true
  let uploaded
  try {
    uploaded = await invoiceApi.uploadBatch(bookId, uploadFiles)
  } finally { if (seq === uploadSeq) uploading.value = false }
  if (!viewAlive) return false
  // 等待期间切了账套：这次上传属于原账套，不把批次写进新账套的页面。
  if (seq !== uploadSeq || store.bookId !== bookId) {
    if (store.bookId !== bookId) ElMessage.success('原账套已上传，正在后台解析')
    return false
  }
  batch.value = uploaded
  // 上传期间可能又拖进来新文件：只清掉已经上传的那些，别把新选的也一并清掉。
  const leftover = files.value.filter((item) => !uploadFiles.includes(item))
  files.value = leftover
  if (!leftover.length) skipped.value = []
  // 上传一成功就报成功 —— 解析在后台跑，别让用户盯着按钮以为还得等
  // （用户 2026-11-03 批注）。列表刷新放最后，不占着按钮。
  ElMessage.success('上传成功，正在后台解析')
  startBatchPolling(batch.value.id)
  await loadAll()
  return true
}
/**
 * 打开批次页就**自动重新计算一次**（用户 2026-10-29 要求）。
 *
 * 为什么要有这一步：结算科目是按「金额 + 收支方向」去对账单流水上认的，
 * 而对账单是**后来**才传进来的 —— 批次刚传完时还没有流水可认，结算科目
 * 只能回落到配置里那个。以前要用户自己点一次「重新计算预览」才认得出来，
 * 于是「打开批次 → 看到科目不对 → 想起来要点重算」成了每次的固定动作。
 *
 * 自动算过之后，页面上看到的就是最终会记到哪个科目上。
 *
 * **人工改过的科目不会被冲掉**：服务端把「落库的覆盖项」与「这次传进来的」
 * 合并（见后端 ``app/invoice/service.py`` 的 ``_override``），落库的垫底、
 * 新的盖上。刷新页面后前端手上是空的，靠的正是落库那份。
 *
 * 算不出来就**不吭声**：批次已作废时服务端会拒绝重算，那是正常状态，
 * 不该弹一个红条。
 */
async function autoRecalculate() {
  const current = batch.value
  if (!current) return
  // 解析中/失败/已作废的批次不能重算 —— 跳过，别去撞那个必然失败的请求。
  if (['PARSING', 'FAILED', 'DISCARDED'].includes(current.status)) return
  const seq = ++previewSeq
  const bookId = store.bookId
  const batchId = current.id
  previewing.value = true
  try {
    const payload = await invoiceApi.previewBatch(bookId, batchId, overridePayload())
    // **回来的可能是另一个批次的** —— 用户在等这一趟的时候又点开了别的批次。
    //
    // 「打开就自动重算」让这个竞态比从前容易撞上：以前要用户点按钮才会发请求，
    // 现在连开两个批次就有两趟请求在路上。晚到的那一趟若照合，会把
    // **另一个批次**的计数盖到当前批次上（张数、可生成数全乱）。
    //
    // 认批次靠 id（`current.id` 此刻还在手上）。id 对不上就**丢掉这一趟** ——
    // 它算的是那个批次，不该贴在这儿；用户真要看它，再点开一次就是了。
    if (!viewAlive || seq !== previewSeq
        || store.bookId !== bookId || batch.value?.id !== batchId) return
    mergeBatchPayload(payload)
  } catch (err) {
    // 重算失败不挡着页面：批次详情已经显示出来了，用户照样能看能改。
    // 真有硬伤（比如科目被停用）时，服务端会在「有问题」那一格里报出来。
  } finally {
    if (seq === previewSeq) previewing.value = false
  }
}
let previewSeq = 0
let batchLoadSeq = 0
async function loadBatch(row) {
  const seq = ++batchLoadSeq
  const bookId = store.bookId
  const batchId = row.id || row
  ++previewSeq
  previewing.value = false
  stopBatchPolling()
  const loaded = await invoiceApi.getBatch(bookId, batchId)
  if (!viewAlive || seq !== batchLoadSeq || store.bookId !== bookId) return
  batch.value = loaded
  tab.value = 'batches'
  if (batch.value.status === 'PARSING') {
    startBatchPolling(batch.value.id)
    return
  }
  if (batch.value.status === 'FAILED') return
  await autoRecalculate()
}
function newBatch() {
  ++batchLoadSeq
  ++previewSeq
  previewing.value = false
  stopBatchPolling()
  batch.value = null
  clearFiles()
  Object.keys(overrides).forEach(key => delete overrides[key])
}
function isIgnored(row) { return isIgnoredRow(row, overrides) }
// 已入账（已生成）的发票：服务端跳过重算，这一行**没有可执行的操作**。
function isCommitted(row) { return isCommittedRow(row) }
function overridePayload() { return JSON.parse(JSON.stringify(overrides)) }

/**
 * 把服务端算完的这一批**就地**合并进当前批次。
 *
 * 为什么不整批换掉：整批换掉 → el-table 的 data 变成新数组 →
 * ``default-expand-all`` 重新摊开几十张票（那一堆 DOM 节点就是页面卡
 * 的原因）。用户点「忽略这张」想看的就是这张的说明，换完它却给收起来了。
 *
 * 计数、状态这些整体换；发票行按 id 换 —— 展开状态留着。
 */
function mergeBatchPayload(payload) {
  const current = batch.value
  if (!current) { batch.value = payload; return }
  const { invoices, ...rest } = payload
  Object.assign(current, rest)
  const fresh = new Map((invoices || []).map(row => [row.id, row]))
  for (const row of current.invoices || []) {
    const updated = fresh.get(row.id)
    if (updated) Object.assign(row, updated)
  }
}

/**
 * 点名忽略（或取消忽略）一张发票，**立刻落库**。
 *
 * 以前这一步只是翻一个本地标记：状态那一列还停在「可生成」/「有问题」，
 * 用户得再点一次「重新计算预览」才看得出改没改成。而忽略是用户**已经
 * 做好**的决定 —— 合并件里的封面页、装订页、重复扫描页，一眼就知道不是
 * 发票，不该逼着人再点一次才能看到结果。
 *
 * 落库失败要把本地意图收回来：界面显示的状态不能和库里对不上。
 */
async function toggleIgnored(row) {
  if (batchMutationBusy.value || !store.bookId || !batch.value?.id) return
  const bookId = store.bookId
  const batchId = batch.value.id
  const next = !isIgnored(row)
  const had = Object.prototype.hasOwnProperty.call(overrides[row.id] || {}, 'ignored')
  const before = overrides[row.id]?.ignored
  ensureOverride(row).ignored = next
  const payload = overridePayload()
  ignoringId.value = row.id
  try {
    const updated = await invoiceApi.setRecordIgnored(
      bookId, batchId, row.id, next, payload)
    if (store.bookId !== bookId || batch.value?.id !== batchId) {
      ElMessage.success(next ? '已在原批次忽略这张发票' : '已在原批次取消忽略')
      return
    }
    mergeBatchPayload(updated)
    ElMessage.success(next ? '已忽略这张发票' : '已取消忽略')
  } catch (err) {
    const same = store.bookId === bookId && batch.value?.id === batchId
    if (same) {
      if (had) overrides[row.id].ignored = before
      else delete overrides[row.id].ignored
    }
    const detail = err?.response?.data?.detail || (next ? '忽略失败' : '取消忽略失败')
    // 仍在原批次且已有后端 detail 时，全局拦截器已提示过，不重复弹红字。
    if (!same || !err?.response?.data?.detail) {
      ElMessage.error(same ? detail : `原批次：${detail}`)
    }
  } finally {
    if (ignoringId.value === row.id) ignoringId.value = null
  }
}
async function recalculate() {
  if (batchMutationBusy.value || !store.bookId || !batch.value?.id) return
  const seq = ++previewSeq
  const bookId = store.bookId
  const batchId = batch.value.id
  const payload = overridePayload()
  previewing.value = true
  try {
    const updated = await invoiceApi.previewBatch(bookId, batchId, payload)
    if (seq !== previewSeq || store.bookId !== bookId || batch.value?.id !== batchId) {
      ElMessage.success('原批次的预览已重新计算')
      return
    }
    batch.value = updated
    ElMessage.success('预览已重新计算')
  } finally {
    if (seq === previewSeq) previewing.value = false
  }
}
// 导出这一批还没入账的发票明细（未入账、异常、可能重复记账、已忽略）。
// 走带鉴权的下载（api/print.js 的 downloadFile），错误提示由它弹。
async function exportExceptionDetail() {
  const bookId = store.bookId
  const batchId = batch.value?.id
  if (!bookId || !batchId) return false
  const key = exportKey(bookId, batchId)
  if (exportingBatchKeys.value.has(key)) return false
  exportingBatchKeys.value = new Set(exportingBatchKeys.value).add(key)
  try {
    return await invoiceApi.exportExceptions(bookId, batchId)
  } finally {
    const pending = new Set(exportingBatchKeys.value)
    pending.delete(key)
    exportingBatchKeys.value = pending
  }
}
async function reparse(row) {
  if (batchMutationBusy.value || !store.bookId || !batch.value?.id) return
  const bookId = store.bookId
  const batchId = batch.value.id
  const payload = overridePayload()
  reparsingId.value = row.id
  try {
    const updated = await invoiceApi.reparseRecord(bookId, batchId, row.id, payload)
    const stillBad = updated.error_count
    if (store.bookId !== bookId || batch.value?.id !== batchId) {
      ElMessage.success(stillBad ? '原批次已重新解析，仍有发票需要核对' : '原批次已重新解析')
      return
    }
    batch.value = updated
    if (stillBad) ElMessage.warning('已重新解析，仍有发票需要核对')
    else ElMessage.success('重新解析完成')
  } catch (err) {
    const detail = err?.response?.data?.detail || '重新解析失败'
    ElMessage.error(store.bookId === bookId && batch.value?.id === batchId
      ? detail : `原批次：${detail}`)
  } finally {
    if (reparsingId.value === row.id) reparsingId.value = null
  }
}
async function commit() {
  const bookId = store.bookId
  const current = batch.value
  if (!bookId || !current || batchMutationBusy.value) return
  const batchId = current.id
  committing.value = true
  try {
    try {
      await ElMessageBox.confirm(
        `确认根据 ${current.ready_count} 张发票生成未记账凭证吗？生成后仍可在凭证页面修改。`,
        '确认生成凭证', { type: 'warning' },
      )
    } catch {
      return
    }
    if (store.bookId !== bookId || batch.value?.id !== batchId) return
    try {
      await invoiceApi.commitBatch(bookId, batchId)
    } catch {
      return
    }
    ElMessage.success('凭证已生成')
    if (store.bookId === bookId && batch.value?.id === batchId) batch.value = null
    if (store.bookId === bookId) {
      try {
        await loadAll()
      } catch {
        ElMessage.warning('凭证已生成，但批次列表刷新失败；请刷新页面后查看最新状态')
      }
    }
  } finally {
    committing.value = false
  }
}
async function discard() {
  const bookId = store.bookId
  const current = batch.value
  if (!bookId || !current || batchMutationBusy.value) return
  const batchId = current.id
  discarding.value = true
  try {
    try {
      await ElMessageBox.confirm(
        '作废后本批次不会生成凭证，<strong>发票记录与原始 PDF 会一并删除</strong>（不保留原文件），省下磁盘空间。历史里仍能看到这批曾经传过。确认作废吗？',
        '作废批次', { type: 'warning', dangerouslyUseHTMLString: true })
    } catch {
      return
    }
    if (store.bookId !== bookId || batch.value?.id !== batchId) return
    stopBatchPolling()
    try {
      await invoiceApi.discardBatch(bookId, batchId)
    } catch {
      return
    }
    ElMessage.success('批次已作废')
    if (store.bookId === bookId && batch.value?.id === batchId) newBatch()
    if (store.bookId === bookId) {
      try {
        await loadAll()
      } catch {
        ElMessage.warning('批次已作废，但列表刷新失败；请刷新页面后查看最新状态')
      }
    }
  } finally {
    discarding.value = false
  }
}
/**
 * 「新增规则」的唯一入口（用户 2026-11-18 要的）。
 *
 * 本期还有匹配不上规则的发票 → 走「新建科目与规则」那个弹窗，照着票把
 * 科目和规则一起定下来；一张都不剩 → 走手工加一条规则那个弹窗。
 */
function openRuleEntry() {
  if (ruleMutationBusy.value) return
  if (unmatchedRows.value.length) openQuickCreate()
  else openRule()
}
function openRule() {
  if (ruleMutationBusy.value) return
  Object.assign(ruleForm, { match_type: 'SELLER', invoice_type: 'BOTH', keyword: '', subject_id: null, priority: 0, active: true })
  ruleVisible.value = true
}

function rulePageContext(bookId = store.bookId, params = periodParams.value) {
  return {
    bookId,
    year: Number(params?.year) || 0,
    month: Number(params?.month) || 0,
    tab: tab.value,
  }
}

function sameRulePageContext(context) {
  const params = periodParams.value
  return !!context
    && store.bookId === context.bookId
    && tab.value === context.tab
    && (Number(params?.year) || 0) === context.year
    && (Number(params?.month) || 0) === context.month
}

async function createRule() {
  if (ruleMutationBusy.value) return
  if (!ruleForm.keyword.trim() || !ruleForm.subject_id) { ElMessage.warning('请填写关键词并选择科目'); return }
  const context = rulePageContext()
  if (!context.bookId || context.tab !== 'rules') return
  savingRule.value = true
  try {
    await invoiceApi.createRule(context.bookId, { ...ruleForm })
    if (!sameRulePageContext(context)) {
      ElMessage.success('规则已在原账套保存')
      return
    }
    const ruleRows = await invoiceApi.listRules(context.bookId)
    if (!sameRulePageContext(context)) {
      ElMessage.success('规则已在原账套保存')
      return
    }
    rules.value = ruleRows
    // 手工建一条规则也会让未匹配清单变旧 —— 入口开哪个弹窗看的是它
    await refreshUnmatched(context)
    if (!sameRulePageContext(context)) {
      ElMessage.success('规则已在原账套保存')
      return
    }
    ruleVisible.value = false
    ElMessage.success('规则已保存')
  } finally { savingRule.value = false }
}
async function removeRule(row) {
  if (ruleMutationBusy.value) return
  const context = rulePageContext()
  if (!context.bookId || context.tab !== 'rules') return
  deletingRuleId.value = row.id
  try {
    try {
      await ElMessageBox.confirm(`确认删除规则「${row.keyword}」吗？`, '删除规则', { type: 'warning' })
    } catch {
      return
    }
    if (!sameRulePageContext(context)) {
      ElMessage.warning('账套、期间或页签已切换，未删除原规则')
      return
    }
    await invoiceApi.deleteRule(context.bookId, row.id)
    if (!sameRulePageContext(context)) {
      ElMessage.success('原账套的规则已删除')
      return
    }
    const ruleRows = await invoiceApi.listRules(context.bookId)
    if (!sameRulePageContext(context)) {
      ElMessage.success('原账套的规则已删除')
      return
    }
    rules.value = ruleRows
    await refreshUnmatched(context)
    if (!sameRulePageContext(context)) ElMessage.success('原账套的规则已删除')
  } finally {
    if (deletingRuleId.value === row.id) deletingRuleId.value = null
  }
}

/** 本会计期间还没配上规则的发票，「新增规则」入口与快速弹窗都看它。 */
async function refreshUnmatched(context = rulePageContext()) {
  const seq = ++unmatchedSeq
  if (!context.bookId || !context.year || !context.month || context.tab !== 'rules') {
    if (sameRulePageContext(context) && context.tab === 'rules') unmatchedRows.value = []
    return false
  }
  const rows = await invoiceApi.unmatchedInvoices(context.bookId, {
    year: context.year,
    month: context.month,
  })
  if (seq !== unmatchedSeq || !sameRulePageContext(context)) return false
  unmatchedRows.value = rows
  return true
}

/**
 * 「新建科目」弹窗：**一张发票一行**。
 *
 * 服务端按「规则的匹配对象」给条目：进项一个项目一条、销项一张票一条。
 * 这里按发票归拢是因为**切到「供应商/客户」之后整张票只有一条规则** ——
 * 一个项目一行的话，用户得把同一张票的每一行都改一遍，而它们共用同一条
 * 规则（关键词就是对方单位名），改重复了还会撞出多条一样的规则。
 */
function openQuickCreate() {
  const groups = new Map()
  for (const row of unmatchedRows.value) {
    let group = groups.get(row.record_id)
    if (!group) {
      group = {
        record_id: row.record_id, batch_id: row.batch_id,
        invoice_no: row.invoice_no, invoice_type: row.invoice_type, party: row.party,
        match_type: row.match_type,
        keyword: row.match_type === 'SELLER' ? row.party : '',
        subject_id: null,
        items: [],
      }
      groups.set(row.record_id, group)
      // 销项默认按供应商/客户：项目名只为「切到项目名称」时用，服务端一起给了
      if (row.invoice_type === 'OUTPUT') {
        group.items = (row.item_names || []).map((name) => ({ name, keyword: name, subject_id: null }))
      }
    }
    if (row.invoice_type === 'INPUT') {
      group.items.push({
        line_index: row.line_index, name: row.item_name || row.keyword,
        keyword: row.keyword, subject_id: null,
      })
    }
  }
  quickRows.value = [...groups.values()]
  quickVisible.value = true
}

/**
 * 切换匹配对象。
 *
 * 切到「供应商/客户」：整张票一条规则，关键词换成对方单位名；
 * 切回「项目名称」：每个项目各自的框还在（用户填过的不清掉）。
 */
function switchMatchType(row) {
  if (row.match_type === 'SELLER') row.keyword = row.party || ''
}

async function openQuickSubject(target) {
  const context = rulePageContext()
  if (!context.bookId || !context.year || context.tab !== 'rules') return
  const seq = ++quickSubjectSeq
  const treeContext = `${context.bookId}:${context.year}`
  if (subjectTreeContext !== treeContext) {
    const tree = await subjectApi.subjectTree(context.bookId, { year: context.year })
    if (seq !== quickSubjectSeq || !sameRulePageContext(context)) return
    subjectTree.value = tree
    subjectTreeContext = treeContext
  }
  if (seq !== quickSubjectSeq || !sameRulePageContext(context)) return
  quickSubjectRow.value = target
  // 科目名照关键词预填：那串字本来就是这张票要入账的东西
  quickSubjectPreset.value = String(target.keyword || '').trim()
  quickSubjectVisible.value = true
}

/** 科目弹窗保存后把新科目填回那一行 —— 不用再回头在下拉里找一遍。 */
function onQuickSubjectSaved(created) {
  const target = quickSubjectRow.value
  const stillPresent = target && quickRows.value.some((group) => (
    group === target || (Array.isArray(group.items) && group.items.includes(target))
  ))
  if (!stillPresent) {
    quickSubjectVisible.value = false
    return
  }
  if (!subjects.value.some((s) => s.id === created.id)) subjects.value.push({ ...created })
  target.subject_id = created.id
  quickSubjectVisible.value = false
}

/**
 * 保存：按所选匹配对象把每张发票摊成规则。
 *
 * * 供应商/客户 —— 一张票**一条**规则，关键词就是对方单位名；
 * * 项目名称 —— 一个项目一条，没选科目的小项跳过（它下次还会留在清单里，
 *   不替用户猜一个科目）。
 *
 * 关键词相同的只建一条（同一个供应商的几张票不该建出几条一样的规则）。
 * 规则是一条条提交的，失败的那几条点名出来，已经建好的不回滚。
 */
async function saveQuickRules() {
  if (ruleMutationBusy.value) return
  const context = rulePageContext()
  if (!context.bookId || !context.year || !context.month || context.tab !== 'rules') return
  const groups = quickRows.value
  if (!groups.length) return
  const incomplete = groups.find((group) => (group.match_type === 'SELLER'
    ? (!String(group.keyword || '').trim() || !group.subject_id)
    : group.items.some((item) => item.subject_id && !String(item.keyword || '').trim())))
  if (incomplete) {
    ElMessage.warning(`「${incomplete.party || incomplete.invoice_no || '这张票'}」的规则还没填完`)
    return
  }
  const pending = []
  let skipped = 0
  for (const group of groups) {
    if (group.match_type === 'SELLER') {
      pending.push({
        batch_id: group.batch_id, invoice_no: group.invoice_no,
        match_type: 'SELLER', invoice_type: group.invoice_type,
        keyword: String(group.keyword).trim(), subject_id: group.subject_id,
      })
      continue
    }
    for (const item of group.items) {
      if (!item.subject_id) { skipped += 1; continue }
      pending.push({
        batch_id: group.batch_id, invoice_no: group.invoice_no,
        match_type: 'ITEM', invoice_type: group.invoice_type,
        keyword: String(item.keyword).trim(), subject_id: item.subject_id,
      })
    }
  }
  if (!pending.length) { ElMessage.warning('还没有可以保存的规则'); return }
  quickSaving.value = true
  const created = []
  const failed = []
  const seen = new Set()
  try {
    for (const rule of pending) {
      const key = `${rule.match_type}|${rule.invoice_type}|${rule.keyword}`
      if (seen.has(key)) continue
      seen.add(key)
      try {
        await invoiceApi.createRule(context.bookId, {
          match_type: rule.match_type, invoice_type: rule.invoice_type,
          keyword: rule.keyword, subject_id: rule.subject_id, priority: 0, active: true,
        })
        created.push(rule)
      } catch (error) {
        failed.push(`${rule.invoice_no || rule.keyword}：${error.response?.data?.detail || '保存失败'}`)
      }
    }
    if (created.length) {
      if (sameRulePageContext(context)) {
        const ruleRows = await invoiceApi.listRules(context.bookId)
        if (sameRulePageContext(context)) rules.value = ruleRows
      }
      // 新规则要**当场生效**：相关批次重算一遍，兜底标记才会消失、
      // 未匹配清单也才会跟着收起来。重算失败不影响规则已经建好。
      for (const id of new Set(created.map((rule) => rule.batch_id))) {
        // 正开着的那个批次带上本地还没落库的人工改动，别让一次重算把它们冲掉
        const local = sameRulePageContext(context) && batch.value?.id === id
          ? { ...overrides } : {}
        try {
          await invoiceApi.previewBatch(context.bookId, id, local)
        } catch { /* 规则已保存，重算可以再来一次 */ }
      }
      if (sameRulePageContext(context)) {
        await refreshUnmatched(context)
        if (sameRulePageContext(context)) {
          const batches = await invoiceApi.listBatches(context.bookId, {
            year: context.year,
            month: context.month,
          })
          if (sameRulePageContext(context)) history.value = batches
        }
      }
    }
  } finally {
    quickSaving.value = false
  }
  if (!sameRulePageContext(context)) {
    if (failed.length) {
      ElMessage.error(`原账套有 ${failed.length} 条规则没建成：${failed.slice(0, 3).join('；')}`)
    } else {
      const tail = skipped ? `；另有 ${skipped} 条未配科目，仍留在原清单里` : ''
      ElMessage.success(`原账套已建 ${seen.size} 条规则${tail}`)
    }
    return
  }
  quickVisible.value = false
  if (failed.length) {
    ElMessage.error(`有 ${failed.length} 条规则没建成：${failed.slice(0, 3).join('；')}`)
    return
  }
  const tail = skipped ? `；另有 ${skipped} 条未配科目，仍留在清单里` : ''
  ElMessage.success(`已建 ${seen.size} 条规则${tail}`)
}

// 顶栏换会计期间 → 处理历史与未匹配清单都要跟着换。本页不随期间重挂，
// 不监听的话，用户切了期间看到的还是上一个月的那一屏。
watch(() => [store.currentPeriod?.year, store.currentPeriod?.month], () => { loadAll() })
// 未匹配清单只在科目规则这一页拉；切过来的时候补一次，按钮才对得上现状。
watch(tab, (value) => {
  if (value !== 'rules') {
    unmatchedSeq += 1
    unmatchedRows.value = []
    return
  }
  refreshUnmatched().catch(() => {})
})

onMounted(() => {
  window.addEventListener('pagehide', flushConfigOnPageHide)
  document.addEventListener('visibilitychange', onVisibilityChange)
  loadAll()
})
onBeforeUnmount(() => {
  window.removeEventListener('pagehide', flushConfigOnPageHide)
  document.removeEventListener('visibilitychange', onVisibilityChange)
  viewAlive = false
  ++batchLoadSeq
  ++previewSeq
  unmatchedSeq += 1
  stopBatchPolling()
  invalidatePageLoad()
  // 最后 0.4 秒的输入还没发出去：补一趟 —— 但要打给**改动发生时**那本账
  // （换账套时整页重挂，那时 store.bookId 已经是新的了；发错账会把旧账套的
  // 税号写进新账套）。pendingBookId 就是为这件事记的。
  clearTimeout(configTimer)
  configTimer = null
  flushConfigSave(true)
  // 卸载之后回来的响应一律不写。
  configReady.value = false
})
</script>

<style scoped>
.invoice-page { padding: 22px 24px 36px; }
.invoice-head, .section-head, .upload-footer, .result-actions, .result-title { display: flex; align-items: center; }
.invoice-head { justify-content: space-between; gap: 18px; margin-bottom: 14px; }
.invoice-head h2 { margin: 0; color: var(--cwq-chrome-strong); font-size: 22px; font-weight: 600; }
.invoice-head p { margin: 6px 0 0; color: var(--cwq-muted); font-size: 13px; }
.invoice-head-actions, .result-actions { gap: 8px; }
.invoice-tabs :deep(.el-tabs__content) { overflow: visible; }
/* 概要条右边的「导出异常明细」按钮。
   el-alert 的内容区默认按内容宽度排（不撑满），按钮就靠不到右边 ——
   先把内容区撑满，标题那一行再自己把按钮推到右边。 */
.alert-summary :deep(.el-alert__content) { flex: 1; }
.alert-summary :deep(.el-alert__title) { width: 100%; }
.alert-summary-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.invoice-history-card, .invoice-result-card { margin-bottom: 14px; }
/* 两张卡在栅格行里：底边距交给**行**。卡是 height:100%（跟左边等高），
   边距留在卡上就会被行高吃光 —— 行与「处理历史」之间一点缝都没有。 */
.invoice-top-row { margin-bottom: 14px; }
/* 配置与上传并成一行两列：两张卡**一样高**。行高由较高的那张定，另一张被拉齐，
   多出来的高度给它的弹性区 —— 拖放区本来就可长可短，比在卡里留一块空白强。
   这样以后任一边的内容变了（提示换行、多一个字段），两边仍自动等高。 */
.invoice-top-row :deep(.el-card) { height: 100%; display: flex; flex-direction: column; }
.invoice-top-row :deep(.el-card__body) { flex: 1; display: flex; flex-direction: column; }
.upload-drop { flex: 1; display: flex; flex-direction: column; }
.upload-drop > div,
.upload-drop :deep(.el-upload),
.upload-drop :deep(.el-upload-dragger) { flex: 1; display: flex; flex-direction: column; }
.upload-drop :deep(.el-upload-dragger) { justify-content: center; }
/* .el-upload 自带 align-items: center —— 拖放框就不撑满卡宽，右侧空一截 */
.upload-drop :deep(.el-upload) { align-items: stretch; }
.section-head { justify-content: space-between; gap: 14px; font-weight: 600; }
.section-head .muted { font-size: 12px; font-weight: 400; }
/* 自动保存的状态：写在卡头右侧（保存中… / 已保存 / 保存失败）。
   失败用红字，其余灰字 —— 平时不抢注意力，出事了才一眼看见。 */
.config-head-side { display: flex; align-items: center; gap: 12px; }
.config-state { font-size: 12px; font-weight: 400; color: var(--cwq-muted); white-space: nowrap; }
.config-state.error { color: #d93025; }
/* 控件铺满各自列宽，两列的输入框左边缘才对得齐。inline + 固定 width 是靠像素
   凑的，改一处宽度就散；交给栅格之后不再依赖字面标签有几个字。 */
.invoice-config-form { max-width: 900px; margin-bottom: 0; display: flex; flex-direction: column; flex: 1; }
/*
  卡片被拉成与上传卡等高之后，多出来的高度**均分到行与行之间**：
  不分的话全堆在最后一行下面 —— 上留白 20px、下留白 53px，看着像表单
  没写完（用户 2026-11-24：「重新分配一下上下左右留白区域」）。
  现在四边都是卡片自带的 20px，行距在 16px 之上均分多余高度。
*/
.invoice-config-form :deep(.el-row) { flex: 1; align-content: space-between; row-gap: 16px; }
.invoice-config-form :deep(.el-form-item) { margin-bottom: 0; }
.invoice-config-form :deep(.el-select),
.invoice-config-form :deep(.el-input) { width: 100%; }
/*
  框里的**字区**要放得下整串税号：18 位统一社会信用代码在 14px Arial 下约
  156px，element 默认左右各 11px 内边距——183px 的框只剩 161px 字区，
  光标停在末尾时最后一个字符就被切掉一点（用户 2026-11-25：「正好把一个
  字符遮住了」）。两边收到 8px，字区 167px，还剩 11px 余量；下拉框同理，
  文字区从 134px 变成 147px。
  shortcut: 再长的值（超过 18 位）仍会被切，那时该改框宽而不是继续收内边距。
*/
.invoice-config-form :deep(.el-input__wrapper),
.invoice-config-form :deep(.el-select__wrapper) { padding-left: 8px; padding-right: 8px; }
/* 拖放区收矮：卡挤到右半列之后，67px 的上传箭头 + 上下 40px 的外边距把
   「拖放」撑成一个空旷的大盒子。箭头缩到 34px、外边距归零。 */
.invoice-upload-card :deep(.el-upload-dragger) {
  padding: 14px 0;
  align-items: center;
  gap: 12px;
  text-align: center;
  border-radius: 10px;
  background: #fafbfc;
  border-color: #e4e7ed;
  transition: border-color .16s ease, background-color .16s ease;
}
.invoice-upload-card :deep(.el-upload-dragger:hover) {
  border-color: var(--el-color-primary);
  background: #f4f8ff;
}
.invoice-upload-card :deep(.el-upload-dragger .el-icon--upload) {
  font-size: 22px;
  width: 52px; height: 52px;
  margin: 0;
  border-radius: 50%;
  background: #eef2f7;
  color: #98a2b3;
}
.invoice-upload-card :deep(.el-upload__text) { color: #606266; }
/* 选中的文件多到几十份时不给它无限长高：内部滚动，标题与上传按钮留在原位。 */
.picked-list { margin-top: 10px; border: 1px solid #e4e7ed; border-radius: 8px; background: #fafbfc; overflow: hidden; }
.picked-head { display: flex; align-items: center; justify-content: space-between; padding: 7px 12px; border-bottom: 1px solid #e4e7ed; font-size: 12px; font-weight: 500; color: #475467; }
.picked-scroll { max-height: 180px; overflow-y: auto; }
.picked-row { display: flex; align-items: center; gap: 10px; padding: 4px 10px; font-size: 12px; }
.picked-row .muted { font-size: 12px; }
.picked-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.skipped-note { padding: 6px 10px; border-top: 1px dashed #e4e7ed; color: #8a6d1f; font-size: 12px; }
.upload-footer { justify-content: space-between; margin-top: 14px; }
/* 已入账的行里，「入账科目」是只读文字，不是下拉框 */
.subject-text { color: #303133; font-size: 12px; }
.ignored-note { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 8px 10px; background: #f4f5f7; color: #475467; font-size: 12px; }
.result-title { gap: 10px; }
/* 筛选提示：紧挨着开关，小字灰 —— 别跟按钮抢注意力。 */
.result-hint { font-size: 12px; white-space: nowrap; }
.invoice-empty { color: var(--el-text-color-secondary); padding: 8px 0; }
.mb { margin-bottom: 12px; }
/* 规则卡片右上角两枚按钮：新建科目在左，新增规则在右 */
.section-head-actions { display: flex; align-items: center; gap: 8px; }
/* 新建科目弹窗：一张发票一张卡片，匹配方式在上、规则在下。
   提示语一律不摆（用户 2026-11-17：「整个页面提示要少」）—— 控件自己说清楚。 */
.quick-dialog { border-radius: 12px; box-shadow: 0 18px 48px rgba(15, 23, 42, 0.16); overflow: hidden; }
.quick-dialog :deep(.el-dialog__header) { padding: 16px 20px 12px; border-bottom: 1px solid #edf0f4; margin-right: 0; }
.quick-dialog :deep(.el-dialog__body) { padding: 14px 20px 4px; }
.quick-dialog :deep(.el-dialog__footer) { padding: 10px 20px 16px; }
.quick-head { display: flex; align-items: baseline; gap: 10px; }
.quick-title { font-size: 16px; font-weight: 600; color: var(--cwq-chrome-strong); }
.quick-sub { font-size: 12px; color: var(--cwq-muted); }
.quick-list { display: flex; flex-direction: column; gap: 10px; max-height: 62vh; overflow-y: auto; padding-right: 4px; }
.quick-card { border: 1px solid #e8ecf2; border-radius: 10px; background: #fff; }
.quick-card-head { display: flex; align-items: center; gap: 8px; padding: 9px 14px; border-bottom: 1px solid #f1f3f6; }
.quick-invoice-no { font-size: 13px; font-weight: 600; color: #1f2329; font-variant-numeric: tabular-nums; }
.quick-party { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12.5px; color: #475467; }
.quick-badge { flex: none; padding: 1px 9px; border-radius: 999px; background: #f4f6f8; color: #7a8494; font-size: 12px; }
.quick-card-body { display: flex; flex-direction: column; gap: 10px; padding: 12px 14px 14px; }
/* 规则行按列对齐：「项目名称 / 关键词 / 入账科目 / 新建科目」，两种匹配方式同一套列宽 */
.quick-rule-row { display: grid; grid-template-columns: 210px 190px minmax(0, 1fr) auto; align-items: center; gap: 8px; }
.quick-rule-list .quick-rule-row + .quick-rule-row { margin-top: 8px; }
.quick-rule-row :deep(.el-select),
.quick-rule-row :deep(.el-input) { width: 100%; }
.quick-item-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 13px; font-weight: 500; color: #344054; }
/* 供应商/客户整票一条规则：这一列写「整票 N 项」，不摆项目名 */
.quick-item-all { color: #667085; font-weight: 400; }
/* 页脚：说明在左、按钮在右；不再用 float 跟按钮抢同一条基线 */
.quick-foot { display: flex; align-items: center; justify-content: space-between; gap: 16px; }
.quick-note { flex: 1 1 auto; min-width: 0; font-size: 12px; line-height: 1.6; color: var(--cwq-muted); }
.quick-foot-actions { flex: none; display: flex; gap: 8px; }
.invoice-detail { padding: 2px 10px 12px 44px; }
/* 这一排**只占一行**（用户 2026-11-02 批注：「怎么搞到第二行去了」）。

 * 放不下的时候不能靠换行解决 —— 换行会把右边的「忽略这张 / 重新解析」
 * 挤到第二行去。宁可把这一排的内容压紧一点（见「税额」那一格的说明、
 * 「入账时间」用下拉而不是两个控件并排），也要让按钮**一行里看全**。
 */
.detail-toolbar { overflow-x: auto; padding: 4px 0 8px; border-bottom: 1px solid #edf0f4; }
.detail-toolbar :deep(.detail-toolbar-form) { display: flex; flex-wrap: nowrap; align-items: center; width: max-content; min-width: 100%; gap: 4px; }
.detail-toolbar :deep(.el-form-item) { flex: 0 0 auto; margin: 0; }
.detail-toolbar :deep(.el-form-item__label) { width: 52px; padding-right: 4px; white-space: nowrap; }
.detail-toolbar :deep(.el-form-item__content) { display: flex; min-width: 0; align-items: center; gap: 4px; }
/* 去掉「这张」那个标签之后，按钮组自己站到这一行的最右边 —— 它是这一张
   发票的操作，不是跟「发票类型 / 税额 / 结算科目」并列的一项。 */
.detail-toolbar :deep(.el-form-item.row-actions) { margin-left: auto; margin-right: 0; }
.detail-toolbar :deep(.el-form-item.row-actions .el-form-item__content) { gap: 8px; }
.linked-voucher { display: flex; align-items: center; gap: 10px; padding: 6px 0 8px; color: #475467; font-size: 12.5px; }
.linked-voucher strong { color: #1f2329; font-variant-numeric: tabular-nums; }
.invoice-errors { margin: 10px 0; padding: 8px 10px; border-left: 3px solid #d93025; background: #fff5f4; color: #b42318; font-size: 12px; line-height: 1.8; }
.line-table { margin-top: 8px; }
/* 被忽略的发票摊出来的票面明细。见上面的说明：为什么不用 el-table。 */
.ignored-line-table { margin-top: 8px; width: 100%; border-collapse: collapse; font-size: 12px; }
.ignored-line-table th, .ignored-line-table td { border: 1px solid #ebeef5; padding: 5px 8px; text-align: left; }
.ignored-line-table th { background: #f5f7fa; font-weight: 600; color: #606266; }
.ignored-line-table .idx { width: 48px; }
.ignored-line-table .num { text-align: right; }
.ignored-line-table .mid { text-align: center; }
.entry-preview { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; align-items: center; font-size: 12px; }
.entry-summary { color: #667085; }
.rounding-note { margin-top: 8px; font-size: 12px; color: #b45309; }
.zero-note { margin-top: 6px; font-size: 12px; color: #667085; }
/* 「入账科目」这一格：下拉填满整格，「兜底」标记跟在右边（同一行）。 */
.subject-cell { display: flex; align-items: center; gap: 6px; width: 100%; }
.subject-cell .el-select { flex: 1 1 0; min-width: 0; }
.subject-cell .subject-text { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
/* 「兜底」标记不许被压扁 —— 挤的是下拉，不是它。 */
.subject-cell .fallback-tag { flex: 0 0 auto; }
.entry-chip { padding: 4px 7px; border: 1px solid #dfe6ef; background: #f8fafc; color: #344054; }
:deep(.invoice-row-bad) { background: #fff5f4; }
@media (max-width: 900px) {
  .invoice-head { align-items: flex-start; flex-direction: column; }
  .section-head { align-items: flex-start; flex-direction: column; }
  .result-actions { width: 100%; flex-wrap: wrap; }
  .invoice-detail { padding-left: 8px; }
}
.settlement-badge { margin-left: 0; }
.settlement-note {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
  padding: 2px 0 8px;
}
/* 状态那一列：状态标签与「可能重复记账」标签上下排。
   挤在一行的话两样字都读不清（列宽 150 放不下 6 个字加 3 个字）。 */
.status-cell { display: flex; flex-direction: column; align-items: center; gap: 4px; }
/* 「可能重复记账」那一块：橙色左边框，跟红框的异常区分开 ——
   异常是「这张有问题」，这一条是「你确认一下」。 */
.duplicate-warning {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  margin: 4px 0 10px;
  padding: 8px 10px;
  border-left: 3px solid #e6a23c;
  background: #fdf6ec;
  color: #b45309;
  font-size: 12px;
  line-height: 1.8;
}
.duplicate-warning-title { font-weight: 600; }
.duplicate-warning .muted { color: #b45309; opacity: 0.85; }
</style>
