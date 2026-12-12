<template>
  <!--
    打印模板设计器的**左栏属性检查器**。

    分工约定（和页面主体是分开的，写在这儿免得后面有人改串）：
    - 本组件只管「表单输入 + 列表增删排序」，所有字段都**就地 mutate** props.tpl，
      绝不整体替换 tpl —— 父组件保存、脏标记、撤销都持有同一个对象引用。
    - 新增元素由父组件执行：id 要全局唯一，还要顺带把脏标记点起来，
      所以这里只 emit('add-element', type) 这个意图，不自己造元素。
    - 任何写操作都 emit('change')，父组件自己防抖刷预览；本组件不碰预览。

    版面约定（2026-12-11 重排）：
    - 短控件（开关、小数字、分段按钮）用 .row —— 标签在左、控件在右，一行一项；
      长控件（文字、格式串、下拉）用 .fl —— 标签在上、控件占满整行。
      原来所有项一律「标签在上」，一个开关也要占两行，左栏总是要滚。
    - 二选一 / 三选一用分段按钮（.seg），不用下拉：选项一眼看全，少点一下。
    - 格式串用 TokenInput：聚焦时下面出一排中文占位符，点一下插入，
      不再靠一段常驻灰字教人背 {xxx} 的拼写。
  -->
  <div ref="root" class="ti">
    <el-tabs v-model="tab" stretch>
      <!-- ══════════════════════════════ 页面 ══════════════════════════════ -->
      <el-tab-pane label="页面" name="page">
        <div class="ti-page">
          <section class="sec">
            <h4 class="sec-t">纸张</h4>
            <div class="f1">
              <div class="fl">
                <span class="lb">模板方向</span>
                <el-radio-group v-model="tpl.orientation" class="seg" size="small" :disabled="ro" @change="commit">
                  <el-radio-button value="portrait"><el-icon><IconPortrait /></el-icon>纵向</el-radio-button>
                  <el-radio-button value="landscape"><el-icon><IconLandscape /></el-icon>横向</el-radio-button>
                </el-radio-group>
              </div>
              <!-- 一页几张凭证只在凭证模板里有意义；账簿报表放这句是噪音。 -->
              <div v-if="isVoucher" class="fl">
                <span class="lb">每页凭证数</span>
                <el-radio-group :model-value="slots" class="seg" size="small" :disabled="ro" @change="setSlots">
                  <el-radio-button v-for="n in SLOTS_OPTIONS" :key="n" :value="n">
                    <el-icon><component :is="n === 1 ? IconSlots1 : IconSlots2" /></el-icon>每页 {{ n }} 张
                  </el-radio-button>
                </el-radio-group>
              </div>
            </div>
          </section>

          <section class="sec">
            <h4 class="sec-t">
              页边距<span class="unit">mm</span>
              <span class="spacer" />
              <!-- 四边一致：改任意一边，另外三边跟着变。多数人要的就是一圈一样宽。 -->
              <button type="button" class="link-btn" :class="{ on: marginLinked }" :disabled="ro"
                      :aria-pressed="marginLinked" title="打开后改任意一边，四边一起变"
                      @click="toggleMarginLink">
                <el-icon><IconLink /></el-icon>四边一致
              </button>
            </h4>
            <!-- 四个输入框围着一张小纸摆：上在上、左在左 —— 看位置就知道哪个框管哪条边，
                 不用再读「上边 / 右边 / 下边 / 左边」四个标签去对。 -->
            <div class="mbox">
              <div v-for="side in SIDES" :key="side" :class="['mb-in', 'mb-' + side]">
                <el-input-number :model-value="tpl.margins[side]" :min="0" :max="100" :step="1"
                                 size="small" :controls="false" :disabled="ro"
                                 :aria-label="SIDE_CN[side] + '边距'" @change="(v) => setMargin(side, v)" />
                <span class="mb-lb">{{ SIDE_CN[side] }}</span>
              </div>
              <div class="mb-paper" :class="{ land: tpl.orientation === 'landscape' }" aria-hidden="true">
                <div class="mb-content" :style="marginPreviewStyle" />
              </div>
            </div>
            <!-- 「可以直接在预览的纸边上拖」这句话不在这里再摆一遍：页面工具栏
                 的「边距」按钮上已经写着怎么拖，两处说同一件事只是多占一行。 -->
          </section>

          <!-- 凭证的字号跟着每个元素走（元素属性里有 font_size），
               这里只留字体名；正文字号仅非凭证显示 -->
          <section class="sec">
            <h4 class="sec-t">字体</h4>
            <!-- 「锁定字体」：把字体本身也钉死。
                 模板里的字体名（宋体…）是**系统字体** —— Windows 上是 SimSun，
                 macOS 上回退成 Songti SC，字宽、空格宽度、字形都不一样，
                 同一份模板换个环境印出来就变样（用户 2026-10-30：「不想换个
                 环境样式就变化」）。
                 打开这一项，打印页改用随应用发布的那一份字体，所有设备渲染的
                 是同一份字节。
                 **默认值分范围**：凭证范围默认关（用户 2026-10-30 明确说过
                 「不要影响凭证纸专用，这是我好不容易调出来的」）；
                 总账 / 明细账 / 科目余额表的**基线**默认开（用户 2026-10-31：
                 「把总账、明细账、科目余额表的基线模板的锁定字体开关设置成
                 打开」）—— 那三张是要拿给外部看的正式账簿与正式表。
                 开关能进也能退：这一项关掉就回到系统字体。
                 开关放在字体名前面：它决定了下面那一项是「下拉可选」还是「固定一份」。 -->
            <div class="f1">
              <div class="row">
                <el-tooltip placement="top" :trigger="['hover', 'focus']"
                            content="锁定后所有设备都用同一份字体（思源宋体），不再跟随系统字体 —— 换台机器印出来一模一样。">
                  <span class="lb help" tabindex="0">锁定字体</span>
                </el-tooltip>
                <el-switch v-model="embedOn" size="small" :disabled="ro" @change="commit" />
              </div>
              <div class="row">
                <span class="lb">字体</span>
                <!-- 锁定字体打开时，纸上用的是内嵌的那一份（后端把内嵌字体排在
                     字体栈最前面，见 template.py::_font_stack），模板里的字体名
                     只在内嵌字体没加载上时才兜底。
                     摆一个禁用掉的下拉不如不摆：只报真正生效的那一份。 -->
                <el-tooltip v-if="embedOn" placement="top" :trigger="['hover', 'focus']"
                            :content="`锁定时纸上用的是内嵌的思源宋体；模板里存的「${tpl.font.family}」只在内嵌字体没加载上时兜底。要换字体，先关掉「锁定字体」。`">
                  <span class="lb-v help" tabindex="0">思源宋体（锁定）</span>
                </el-tooltip>
                <el-select v-else v-model="tpl.font.family" size="small" class="ctl" :disabled="ro"
                           @change="commit">
                  <el-option v-for="f in fontOptions" :key="f" :label="f" :value="f" />
                </el-select>
              </div>
              <div v-if="!isVoucher" class="row">
                <span class="lb">字号（pt）</span>
                <!-- 下限由父组件给（minFontSize）：总账 / 明细账是 12pt，
                     别的范围还是 6pt。设计器不许填出后端会抬走的值 ——
                     填 9pt、存下去、加载时变 12pt，用户只会以为界面在骗人。 -->
                <el-input-number v-model="tpl.font.size" :min="minFontSize" :max="24" :step="0.5"
                                 size="small" class="ctl num" controls-position="right" :disabled="ro" @change="commit" />
              </div>
            </div>
          </section>

          <template v-if="!isVoucher">
            <!-- data-field 是给「在预览纸上直接点区块」用的锚点：
                 点纸上的标题，页面就滚到这里并聚焦对应输入框。 -->
            <section class="sec" data-field="title">
              <h4 class="sec-t">标题</h4>
              <div class="f1">
                <!-- 报表的主标题**不由模板说了算**：打印与预览都会把标题换成
                     报表模板自己的名字（后端 api/printing.py 的 REPORT 分支
                     `tpl["title"] = {..., "text": rtpl.name}`）。这里摆一个
                     填了也不生效的输入框，用户只会以为界面坏了 —— 报表范围
                     直接不摆这一项。字号与字形仍然归模板管。 -->
                <div v-if="!isReport" class="fl">
                  <span class="lb">主标题</span>
                  <el-input v-model="tpl.title.text" size="small" :disabled="ro"
                            @input="touch" @change="commit" />
                </div>
                <div class="row">
                  <span class="lb">字号（pt）</span>
                  <el-input-number v-model="tpl.title.size" :min="minTitleSize" :max="40"
                                   size="small" class="ctl num" controls-position="right" :disabled="ro" @change="commit" />
                </div>
                <div class="row">
                  <span class="lb">加粗</span>
                  <el-switch v-model="tpl.title.bold" size="small" :disabled="ro" @change="commit" />
                </div>
                <div class="fl" data-field="subtitle">
                  <span class="lb">副标题</span>
                  <el-input v-model="tpl.subtitle.text" size="small" placeholder="留空则显示期间"
                            :disabled="ro" @input="touch" @change="commit" />
                </div>
              </div>
            </section>

            <!-- 页眉页脚这一组**只对走通用表格渲染器的那两个范围有意义**
                 （科目余额表 / 报表 —— 后端 template.py 里只有 render_table_page
                 调 _meta_html / _footer_html）：
                   · 总账 / 明细账走的是账簿渲染器，页眉页脚由「账簿版式」那一节
                     管（那是另一套字段：ledger_book.*），摆在这里的是一组
                     **改了没任何效果**的框；
                   · 凭证的页眉页脚是画布上的元素（visible 开关管），这里那套
                     meta/footer 同样不参与。
                 同样是「同一件事两处能改、纸上出来还是旧的」那类毛病，
                 所以按范围只留一处。 -->
            <section v-if="isTableScope" class="sec" data-field="meta">
              <h4 class="sec-t">页眉页脚</h4>
              <div class="f1">
                <!-- 页眉显示项只摆**真能印出东西**的那几个：后端 _meta_html
                     只在 ctx 里有值时才输出，而这两种纸的 ctx 只有
                     company / book / period 三个键（pv.context(db, book, period)）——
                     制单/审核/出纳/凭证字号/日期/附单据/备注在这两张纸上永远
                     是空的，勾了也不会印出任何东西。 -->
                <div class="fl">
                  <span class="lb">页眉显示项</span>
                  <el-checkbox-group v-model="metaOn" :disabled="ro" @change="commit">
                    <el-checkbox v-for="key in META_SHOWN" :key="key" :value="key">{{ META_CN[key] }}</el-checkbox>
                  </el-checkbox-group>
                </div>
                <div class="fl" data-field="footer">
                  <span class="lb">页脚文字</span>
                  <el-input v-model="tpl.footer.text" size="small" placeholder="自定义页脚文字"
                            :disabled="ro" @input="touch" @change="commit" />
                </div>
                <div class="row">
                  <span class="lb">显示页码</span>
                  <el-switch v-model="tpl.footer.show_page_no" size="small" :disabled="ro" @change="commit" />
                </div>
                <div class="fl">
                  <span class="lb">页码格式</span>
                  <!-- 不显示页码时格式串不参与渲染（后端 _footer_html 只在
                       show_page_no 为真时才用它），跟着置灰，别让人对着一个
                       不生效的输入框琢磨格式。 -->
                  <TokenInput v-model="tpl.footer.format" :tokens="PAGE_TOKENS" :disabled="ro || !tpl.footer.show_page_no"
                              @input="touch" @change="commit" />
                </div>
              </div>
            </section>
          </template>

          <!-- ══════════════════════════ 账簿版式 ══════════════════════════
               总账、明细账与科目余额表的页眉页脚不走通用那套（meta / footer）——
               账簿的页眉是「标题 + 右上角账簿信息 + 页号 + 本币名称」，页脚是
               「核算单位 / 制表 / 打印日期」三段。这几段都在这里设，
               别的地方不重复摆控件。
               原来七个输入框一字排开；现在按纸上的位置分成「页眉 / 页脚 / 行」三组，
               页脚三段就叫「左 / 中 / 右」，与纸上的位置一一对应。 -->
          <section v-if="hasLedgerBook" class="sec" data-field="ledger-book">
            <h4 class="sec-t">账簿版式</h4>
            <div class="grp">
              <div class="grp-t">页眉</div>
              <div class="f1">
                <div class="fl">
                  <span class="lb">本币名称</span>
                  <el-input v-model="lb.currency_name" size="small" :disabled="ro"
                            @input="touch" @change="commit" />
                </div>
                <div class="fl">
                  <span class="lb">右上角标记</span>
                  <TokenInput v-model="lb.book_label" :tokens="LEDGER_TOKENS" placeholder="留空则不印"
                              :disabled="ro" @input="touch" @change="commit" />
                </div>
                <div class="fl">
                  <span class="lb">科目标题</span>
                  <TokenInput v-model="lb.subject_caption" :tokens="LEDGER_TOKENS" :disabled="ro"
                              @input="touch" @change="commit" />
                </div>
                <div class="fl">
                  <span class="lb">页号格式</span>
                  <TokenInput v-model="lb.page_label" :tokens="LEDGER_PAGE_TOKENS" :disabled="ro"
                              @input="touch" @change="commit" />
                </div>
              </div>
            </div>
            <div class="grp">
              <div class="grp-t">页脚</div>
              <div class="f1">
                <div class="fl">
                  <span class="lb">左段</span>
                  <TokenInput v-model="lb.footer_left" :tokens="LEDGER_TOKENS" :disabled="ro"
                              @input="touch" @change="commit" />
                </div>
                <div class="fl">
                  <span class="lb">中段</span>
                  <TokenInput v-model="lb.footer_center" :tokens="LEDGER_TOKENS" :disabled="ro"
                              @input="touch" @change="commit" />
                </div>
                <div class="fl">
                  <span class="lb">右段</span>
                  <TokenInput v-model="lb.footer_right" :tokens="LEDGER_TOKENS" :disabled="ro"
                              @input="touch" @change="commit" />
                </div>
              </div>
            </div>
            <div class="grp">
              <div class="grp-t">行</div>
              <div class="f1">
                <div class="row">
                  <el-tooltip placement="top" :trigger="['hover', 'focus']"
                              content="纸面按字号与边距放不下这么多行时，实际每页会少几行。">
                    <span class="lb help" tabindex="0">每页行数（上限）</span>
                  </el-tooltip>
                  <el-input-number v-model="lb.rows_per_page" :min="1" :max="100" :step="1"
                                   size="small" class="ctl num" controls-position="right" :disabled="ro" @change="commit" />
                </div>
                <div class="row">
                  <span class="lb">行高（mm）</span>
                  <el-input-number v-model="lb.row_height_mm" :min="3" :max="20" :step="0.5"
                                   size="small" class="ctl num" controls-position="right" :disabled="ro" @change="commit" />
                </div>
              </div>
              <!-- 「不打印无发生额科目」**不在模板里**：它是**这一次打印**的开关，
                   住在打印预览弹窗左栏、默认打开（用户 2026-10-22 批注 2）。
                   模板里再摆一份，同一个设置就有两个地方能改 —— 改了一处、
                   另一处不动，纸上出来的是旧值。后端 validate_template
                   也会把老模板里存的那份 skip_empty 清掉。 -->
            </div>
          </section>

          <section v-if="!isVoucher" class="sec" data-field="table">
            <h4 class="sec-t">表格</h4>
            <div class="f1">
              <!-- 凭证的表格框线是**元素自己的**开关（元素属性里的「框线」），
                   这里是账簿与余额表/报表的整表框线。 -->
              <div class="row">
                <span class="lb">边框</span>
                <el-switch v-model="tpl.body.border" size="small" :disabled="ro" @change="commit" />
              </div>
              <!-- 「重复表头」只对**会跨页的长表格**有意义：余额表/报表是一张
                   连续的长表，翻页时靠 table-header-group 重复表头。凭证的表
                   固定装在槽位里、账簿每页都是一张独立的表（自带两行表头），
                   两者都不会跨页续排 —— 摆出来就是一个改了没反应的开关。 -->
              <div v-if="isTableScope" class="row">
                <span class="lb">重复表头</span>
                <el-switch v-model="tpl.body.repeat_header" size="small" :disabled="ro" @change="commit" />
              </div>
            </div>
          </section>

          <section v-if="isVoucher" class="sec">
            <h4 class="sec-t">分页编号</h4>
            <div class="f1">
              <!-- 每页分录行数是**整份模板**的分页口径（voucher.rows_per_page），
                   不是某个表格元素的属性 —— 放在元素属性里，没选中表格时就找不到，
                   选中了也像是只管那一张表。 -->
              <div class="row">
                <span class="lb">每页分录行数</span>
                <el-input-number :model-value="rowCount" :min="1" :max="5" :step="1"
                                 size="small" class="ctl num" controls-position="right" :disabled="ro" @change="setRows" />
              </div>
              <div class="fl">
                <span class="lb">凭证字号格式</span>
                <TokenInput v-model="tpl.voucher.split_format" :tokens="SPLIT_TOKENS" :disabled="ro"
                            @input="touch" @change="commit" />
              </div>
            </div>
            <!-- 以前这里是一段四行的灰字，先讲规则再列占位符。规则用一个活例子就讲清了；
                 占位符改成输入框下的可点标签（TokenInput），不用再背。 -->
            <div class="example">
              <span class="ex-k">一张 12 行的凭证拆成 {{ pages }} 张，第 1 张印作</span>
              <b class="ex-v">{{ splitExample }}</b>
              <span class="ex-k">不拆的凭证印作 001/001</span>
            </div>
          </section>
        </div>
      </el-tab-pane>

      <!-- ══════════════════════════════ 元素 ══════════════════════════════ -->
      <el-tab-pane v-if="isVoucher" label="元素" name="elements">
        <div class="ti-elements">
          <section class="sec">
            <h4 class="sec-t">添加控件</h4>
            <!-- 新增本身交给父组件（唯一 id + 脏标记），这里只发意图 -->
            <div class="pal">
              <button v-for="b in PALETTE" :key="b.key" type="button" class="pal-btn"
                      :disabled="ro" @click="emit('add-element', b.key)">
                <el-icon><component :is="b.icon" /></el-icon>{{ b.label }}
              </button>
            </div>
          </section>

          <section class="sec">
            <h4 class="sec-t">元素<span class="cnt">{{ elements.length }}</span></h4>
            <!-- 列表限高、自己滚：元素一多，属性区就被推到屏幕外，
                 在纸上点了一个框还得往下找它的属性。 -->
            <ul v-if="elements.length" class="elist">
              <li v-for="(el, i) in elements" :key="el.id"
                  :class="{ on: el.id === selectedId, off: !isVisible(el) }"
                  @click="emit('select', el.id)">
                <el-icon class="etype"><component :is="TYPE_ICON[el.type] || Document" /></el-icon>
                <span class="ename">{{ elementName(el) }}</span>
                <span class="eops">
                  <el-button link :icon="isVisible(el) ? View : Hide" :title="isVisible(el) ? '隐藏' : '显示'"
                             :class="{ keep: !isVisible(el) }"
                             :disabled="ro" @click.stop="toggleVisible(el)" />
                  <el-button link :icon="Top" title="上移（叠放次序）" :disabled="ro || i === 0"
                             @click.stop="moveElement(i, -1)" />
                  <el-button link :icon="Bottom" title="下移（叠放次序）" :disabled="ro || i === elements.length - 1"
                             @click.stop="moveElement(i, 1)" />
                  <el-button link type="danger" :icon="Delete" title="删除"
                             :disabled="ro" @click.stop="removeElement(i)" />
                </span>
              </li>
            </ul>
            <p v-else class="tip">还没有控件，从上面挑一个加进来。</p>
          </section>

          <section ref="propsSec" class="sec props">
            <h4 class="sec-t">
              属性
              <template v-if="cur">
                <span class="cur-name">{{ elementName(cur) }}</span>
                <span class="cnt">{{ TYPE_CN[cur.type] }}</span>
              </template>
            </h4>
            <template v-if="cur">
              <!-- ── 文本 ── -->
              <template v-if="cur.type === 'text'">
                <div class="f1">
                  <div class="fl">
                    <span class="lb">内容字段</span>
                    <el-select v-model="cur.bind" size="small" filterable
                               :disabled="ro" @change="onBindChange">
                      <el-option v-for="f in FIELDS" :key="f.value" :label="f.label" :value="f.value" />
                    </el-select>
                  </div>
                  <div class="fl">
                    <span class="lb">文字</span>
                    <TokenInput v-model="cur.text" type="textarea" :autosize="{ minRows: 2, maxRows: 5 }"
                                :tokens="TEXT_TOKENS" :disabled="ro" placeholder="直接输入，点下面的标签插入数据"
                                @input="touch" @change="commit" />
                  </div>
                  <div class="row">
                    <span class="lb">字号（pt）</span>
                    <el-input-number v-model="cur.font_size" :min="6" :max="40" :step="1"
                                     size="small" class="ctl num" controls-position="right" :disabled="ro" @change="commit" />
                  </div>
                  <div class="row">
                    <span class="lb">对齐</span>
                    <el-radio-group v-model="cur.align" class="seg seg-icon" size="small" :disabled="ro" @change="commit">
                      <el-radio-button v-for="a in TEXT_ALIGNS" :key="a.value" :value="a.value" :title="a.label">
                        <el-icon><component :is="a.icon" /></el-icon>
                      </el-radio-button>
                    </el-radio-group>
                  </div>
                  <div class="row">
                    <span class="lb">加粗</span>
                    <el-switch v-model="cur.bold" size="small" :disabled="ro" @change="commit" />
                  </div>
                  <!-- 拆页后只在尾页出现。合计大写默认开着：一张凭证拆成几张之后
                       只有最后一张是完整的，每张都印合计会让人以为是整张凭证的合计。 -->
                  <div class="row">
                    <el-tooltip placement="top" :trigger="['hover', 'focus']"
                                content="一张凭证超过每页行数拆成几张时，这一项只印在最后一张上。">
                      <span class="lb help" tabindex="0">仅在尾页显示</span>
                    </el-tooltip>
                    <el-switch v-model="lastPageOnly" size="small" :disabled="ro" />
                  </div>
                </div>
              </template>

              <!-- ── 表格 ── -->
              <template v-if="cur.type === 'table'">
                <div class="f1">
                  <div class="row">
                    <el-tooltip placement="top" :trigger="['hover', 'focus']"
                                content="分录行与合计行等高；改行高等于改表格高度（最多 5 行）。">
                      <span class="lb help" tabindex="0">分录行高（mm）</span>
                    </el-tooltip>
                    <el-input-number :model-value="Math.round(rowMm * 10) / 10" :min="3" :max="60" :step="0.5"
                                     size="small" class="ctl num" controls-position="right" :disabled="ro"
                                     @change="setRowMm" />
                  </div>
                  <div class="row">
                    <span class="lb">显示表头</span>
                    <el-switch :model-value="cur.show_header !== false" size="small" :disabled="ro"
                               @change="setShowHeader" />
                  </div>
                  <div class="row">
                    <el-tooltip placement="top" :trigger="['hover', 'focus']"
                                content="表头高度只在表格内部重新分配；不显示表头时，这部分高度全部分给分录行。">
                      <span class="lb help" tabindex="0">列头高（mm）</span>
                    </el-tooltip>
                    <el-input-number :model-value="Math.round(headerMm * 10) / 10" :min="0" :max="60" :step="0.5"
                                     size="small" class="ctl num" controls-position="right"
                                     :disabled="ro || cur.show_header === false"
                                     @change="setHeaderMm" />
                  </div>
                  <!-- 表格的这个开关管的是框线，不是显不显示：表格要是能被整个藏掉，
                       「显示/隐藏」就得挪到元素列表去，那儿已经有了。 -->
                  <div class="row">
                    <span class="lb">框线</span>
                    <el-switch :model-value="cur.border !== false" size="small" :disabled="ro"
                               @change="setBorder" />
                  </div>
                  <div class="row">
                    <span class="lb">合计文字</span>
                    <el-input v-model="totalLabel" size="small" class="ctl" maxlength="8" :disabled="ro"
                              @input="touch" @change="commit" />
                  </div>
                </div>
                <!-- 列宽**不在这里设**：它归「列」页签（那张表管全部列的字段、
                     表头、宽度、对齐与顺序），改完还会直接在预览纸上拖列分隔线。
                     这里再摆一份，两处改的是同一个字段，迟早对不上。
                     给一个直达按钮，省得人去找。 -->
                <button type="button" class="goto" @click="tab = 'columns'">
                  编辑表格列（字段、表头、宽度）<el-icon><ArrowRight /></el-icon>
                </button>
              </template>

              <!-- ── 线条 / 矩形 ── -->
              <template v-if="cur.type === 'line' || cur.type === 'rectangle'">
                <div class="f1">
                  <div class="row">
                    <span class="lb">线宽（mm）</span>
                    <el-input-number :model-value="cur.line_width ?? 0.3" :min="0.1" :max="3" :step="0.1"
                                     size="small" class="ctl num" controls-position="right" :disabled="ro" @change="setLineWidth" />
                  </div>
                  <div class="row">
                    <span class="lb">线型</span>
                    <el-radio-group :model-value="cur.line_style || 'solid'" class="seg" size="small" :disabled="ro"
                                    @change="setLineStyle">
                      <el-radio-button value="solid">实线</el-radio-button>
                      <el-radio-button value="dashed">虚线</el-radio-button>
                      <el-radio-button value="dotted">点线</el-radio-button>
                    </el-radio-group>
                  </div>
                </div>
              </template>

              <!-- ── 位置与尺寸 ──
                   模板里存的是「占凭证格的百分比」，但人在纸上想的是毫米：
                   「标题离上边 6mm」比「Y = 3.4%」好懂得多。这里按毫米显示与输入，
                   换算用 slotMm（与画布、后端同一套槽位尺寸），存回去仍是百分比。 -->
              <div class="grp">
                <div class="grp-t">位置与尺寸<span class="unit">mm · 从凭证格左上角量起</span></div>
                <div class="geo">
                  <label v-for="g in GEOM" :key="g.key" class="geo-in">
                    <span class="geo-k">{{ g.label }}</span>
                    <el-input-number :model-value="geomMm(g.key)" :min="0" :step="0.5" :precision="1"
                                     size="small" :controls="false" :disabled="ro || (g.key === 'h' && cur.type === 'line')"
                                     @change="(v) => setGeomMm(g.key, v)" />
                  </label>
                </div>
                <div class="align-bar" role="toolbar" aria-label="在凭证格内对齐">
                  <button v-for="a in BOX_ALIGNS" :key="a.key" type="button" class="ab"
                          :class="{ gap: a.gap }" :title="a.label" :aria-label="a.label" :disabled="ro"
                          @click="a.h ? alignH(a.h) : alignV(a.v)">
                    <el-icon><component :is="a.icon" /></el-icon>
                  </button>
                </div>
              </div>
              <!-- **元素自己的显隐只在列表里做**（那只眼睛）—— 属性区再摆
                   一个同样的开关，两处改的是同一个字段，用户得先想「该改哪边」。
                   删除同理：列表里每个元素后面都有删除按钮，属性区不必再摆一份。 -->
            </template>
            <p v-else class="tip">在纸上点一个控件，或在上面的列表里选一个，这里调它的属性。</p>
          </section>
        </div>
      </el-tab-pane>

      <!-- ══════════════════════════════ 列 ══════════════════════════════ -->
      <!-- 报表的列**不由模板说了算**：打印/预览时后端按报表模板自己的列重新生成
           并整份覆盖（api/printing.py 的 REPORT 分支 `tpl["columns"] = [...]`）。
           在这里改列，存下去也印不出来 —— 报表范围不摆这个页签。 -->
      <el-tab-pane v-if="!isReport" label="列" name="columns">
        <div class="ti-columns">
          <!-- 列宽一览：一条按比例切开的横条，各列占多宽一眼看得出；点一段跳到那一列。
               原来是一列「5.8824」这样的四位小数，读不出谁宽谁窄。 -->
          <div class="wbar" aria-hidden="true">
            <span v-for="(c, i) in tpl.columns" :key="i" class="wseg" :class="{ on: i === focusCol }"
                  :style="{ flexGrow: Math.max(0.5, Number(c.width) || 0) }" :title="`${c.label || keyLabel(c.key)} · ${fmtPct(c.width)}%`"
                  @click="focusColumn(i)">{{ c.label || keyLabel(c.key) }}</span>
          </div>

          <!-- 一列一张小卡片：300px 宽的左栏放不下五列的表格（原来「对齐」那列被挤出去，
               要横向滚动才看得见）。卡片竖着排，每项都看得全。 -->
          <ol class="clist">
            <li v-for="(row, i) in tpl.columns" :key="i" :ref="(el) => (colRefs[i] = el)" class="ccard"
                :class="{ on: i === focusCol }" @focusin="focusCol = i">
              <div class="cc-head">
                <span class="cc-no">{{ i + 1 }}</span>
                <el-input v-model="row.label" size="small" class="cc-label" placeholder="表头文字" :disabled="ro"
                          @input="touch" @change="commit" />
                <span class="cc-ops">
                  <el-button link :icon="Top" title="左移" :disabled="ro || i === 0"
                             @click="moveColumn(i, -1)" />
                  <el-button link :icon="Bottom" title="右移" :disabled="ro || i === tpl.columns.length - 1"
                             @click="moveColumn(i, 1)" />
                  <!-- 至少留一列，否则模板是非法的（后端 validate_template 会拒收） -->
                  <el-button link type="danger" :icon="Delete" title="删除" :disabled="ro || tpl.columns.length <= 1"
                             @click="removeColumn(i)" />
                </span>
              </div>
              <div class="cc-body">
                <div class="cc-f cc-key">
                  <span class="lb">字段</span>
                  <!-- 下拉显示中文名，原始键名放在右侧小字 —— 以前下拉里只有
                       line_no / summary，得翻到下面的「可用字段」对照表才知道是什么。 -->
                  <el-select :model-value="row.key" size="small" filterable :disabled="ro"
                             @change="(k) => setColumnKey(row, k)">
                    <el-option v-for="k in columnKeys" :key="k" :label="keyLabel(k)" :value="k">
                      <span>{{ keyLabel(k) }}</span><span class="opt-key">{{ k }}</span>
                    </el-option>
                  </el-select>
                </div>
                <label class="cc-f cc-w">
                  <span class="lb">宽度 %</span>
                  <el-input-number :model-value="Math.round((Number(row.width) || 0) * 10) / 10" :min="1" :max="95" :step="1"
                                   :precision="1" size="small" :controls="false" :disabled="ro"
                                   @change="(v) => setColumnWidth(i, v)" />
                </label>
                <div class="cc-f cc-a">
                  <span class="lb">对齐</span>
                  <el-radio-group v-model="row.align" class="seg seg-icon" size="small" :disabled="ro" @change="commit">
                    <el-radio-button v-for="a in TEXT_ALIGNS" :key="a.value" :value="a.value" :title="a.label">
                      <el-icon><component :is="a.icon" /></el-icon>
                    </el-radio-button>
                  </el-radio-group>
                </div>
              </div>
            </li>
          </ol>

          <el-button class="add-col" size="small" :icon="Plus" :disabled="ro" @click="addColumn">添加列</el-button>
          <p class="tip">改一列的宽度，其余各列按比例让出或补上，总宽始终 100%。凭证的列分隔线也可以直接在纸上拖。</p>
        </div>
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { ArrowRight, Delete, Document, Hide, Minus, Plus, Top, Bottom, Tickets, View, Crop } from '@element-plus/icons-vue'
import TokenInput from '@/components/print/TokenInput.vue'
import {
  IconAlignBottom, IconAlignHCenter, IconAlignLeft, IconAlignRight, IconAlignTop, IconAlignVMiddle,
  IconLandscape, IconLink, IconPortrait, IconSlots1, IconSlots2,
  IconTextCenter, IconTextLeft, IconTextRight,
} from '@/components/print/printIcons'
import { SLOTS_OPTIONS, slotGapMm, slotsPerPage } from '@/utils/paper'
import {
  applyMargin, labelAfterKeyChange, marginsEqual, mmToPct, pctToMm, redistributeWidths,
} from '@/utils/printInspector'

const props = defineProps({
  activeTab: { type: String, default: 'page' },
  /** 草稿模板，就地 mutate。父组件保证永远是完整骨架，所以模板里可以放心写 tpl.margins.top。 */
  tpl: { type: Object, required: true },
  /** 打印范围。同一份检查器要按范围收起那些「这一档根本没有效果」的控件。 */
  scope: { type: String, default: 'VOUCHER' },
  isVoucher: { type: Boolean, default: false },
  /** 正文字号下限（pt）。总账 / 明细账是 12（用户 2026-10-23），
   *  别的范围留 6 —— 与后端 template.py 的区间一一对应。 */
  minFontSize: { type: Number, default: 6 },
  /** 当前选中的凭证元素 id，可为 null。id 的生成在父组件，本组件只读。 */
  selectedId: { type: String, default: null },
  canWrite: { type: Boolean, default: true },
  /** [{ key, w, h }]，w/h 毫米，来自后端 meta.papers（经 utils/paper 收敛）。 */
  paperOptions: { type: Array, default: () => [] },
})
const emit = defineEmits(['update:activeTab', 'change', 'select', 'add-element'])

/** 标题字号的下限：不得低于正文的下限，但也不低于通用的 8pt。 */
const minTitleSize = computed(() => Math.max(8, props.minFontSize))
/** 报表：主标题与列都由后端按报表模板说话，模板里这两项改不出效果。 */
const isReport = computed(() => props.scope === 'REPORT')
/** 这一档能选的列字段（按范围给，理由见 COLUMN_KEYS_BY_SCOPE 的说明）。
 *  **已有列里那些不在本档清单内的键照样列出来** —— 老模板可能存着从别的范围
 *  留下来的键，不列出来下拉框就会显示成空值，用户以为列坏了。 */
const columnKeys = computed(() => {
  const base = COLUMN_KEYS_BY_SCOPE[props.scope] || []
  const extra = (props.tpl.columns || []).map((c) => c.key)
    .filter((k) => k && !base.includes(k))
  return [...base, ...new Set(extra)]
})

/**
 * 「锁定字体」开关。
 *
 * **旧模板没有 ``font.embed`` 这个字段**（它是后加的），所以读的时候按
 * 「没有就是关」处理 —— 不能因为字段缺失就把开关显示成开。
 * 关掉时把 ``embed_font`` 一起删掉：模板里留着一个用不上的字体键，
 * 以后再加字体时它就会变成「上次选过的那一份」，与用户的心意不符。
 */
const embedOn = computed({
  get: () => !!props.tpl.font?.embed,
  set: (v) => {
    props.tpl.font.embed = v
    if (!v) delete props.tpl.font.embed_font
  },
})

/** A4 的毫米尺寸。meta 没加载出来时 slotMm 也得有尺寸可用。 */
const PAPER_SPEC = { A4: { w: 210, h: 297 } }

const SIDES = ['top', 'right', 'bottom', 'left']
const SIDE_CN = { top: '上', right: '右', bottom: '下', left: '左' }
const META_CN = {
  company: '单位', book: '账套', period: '期间', accountant: '制单',
  checker: '审核', cashier: '出纳', voucher_no: '凭证号', date: '日期',
  attachments: '附单据', remark: '备注',
}
/**
 * 页眉显示项里**只有这三个能印出东西**。
 *
 * 后端 `_meta_html` 只在上下文里有值时才输出，而余额表 / 报表的上下文只有
 * company / book / period 三个键（`pv.context(db, book, period)`，见
 * `api/printing.py`）—— 制单 / 审核 / 出纳 / 凭证字号 / 日期 / 附单据 / 备注
 * 在这两张纸上永远是空的，勾了也不会印出来。
 * 摆出来就是七个「勾了没反应」的框。
 *
 * （`META_CN` 仍留着完整的一份：`ensure()` 按它补齐老模板缺的键。）
 */
const META_SHOWN = ['company', 'book', 'period']

/**
 * 字段说明与可选列：**按范围给**。
 *
 * 每一档的行数据里只有那几个键（凭证分录是 5 个、账簿是 8 个、余额表是
 * 科目那几列），把别的范围的键也摆进下拉框，选中之后那一列永远是空的 ——
 * 用户得自己试出来「这个键这里没用」。按范围给，下拉框里每一项都印得出东西。
 */
const FIELD_DOC = [
  {
    title: '凭证分录',
    scopes: ['VOUCHER'],
    items: [
      { key: 'line_no', desc: '分录行号' },
      { key: 'summary', desc: '摘要' },
      { key: 'subject', desc: '会计科目（编码 + 名称）' },
      { key: 'debit', desc: '借方金额' },
      { key: 'credit', desc: '贷方金额' },
    ],
  },
  {
    title: '账簿通用',
    scopes: ['LEDGER', 'DETAIL_LEDGER'],
    items: [
      { key: 'month', desc: '月份' },
      { key: 'day', desc: '日期' },
      { key: 'voucher_no', desc: '凭证字号' },
      { key: 'summary', desc: '摘要' },
      { key: 'debit', desc: '借方金额' },
      { key: 'credit', desc: '贷方金额' },
      { key: 'direction', desc: '借贷方向' },
      { key: 'balance', desc: '该科目余额' },
    ],
  },
  {
    title: '科目余额表',
    scopes: ['BALANCE'],
    items: [
      { key: 'code', desc: '科目编码' },
      { key: 'name', desc: '科目名称' },
      { key: 'level', desc: '科目级次' },
      { key: 'opening_direction', desc: '期初方向' },
      { key: 'opening', desc: '期初余额' },
      { key: 'opening_debit', desc: '期初借方' },
      { key: 'opening_credit', desc: '期初贷方' },
      { key: 'period_debit', desc: '本期借方发生额' },
      { key: 'period_credit', desc: '本期贷方发生额' },
      { key: 'ytd_debit', desc: '本年借方累计' },
      { key: 'ytd_credit', desc: '本年贷方累计' },
      { key: 'closing_direction', desc: '期末方向' },
      { key: 'closing', desc: '期末余额' },
      { key: 'closing_debit', desc: '期末借方' },
      { key: 'closing_credit', desc: '期末贷方' },
    ],
  },
]
/** 这一档能选的列字段。报表不在其中 —— 它的列由后端按报表模板生成。 */
const COLUMN_KEYS_BY_SCOPE = {
  VOUCHER: ['line_no', 'summary', 'subject', 'debit', 'credit'],
  LEDGER: ['month', 'day', 'voucher_no', 'summary', 'debit', 'credit', 'direction', 'balance'],
  DETAIL_LEDGER: ['month', 'day', 'voucher_no', 'summary', 'debit', 'credit', 'direction', 'balance'],
  BALANCE: ['code', 'name', 'level', 'opening_direction', 'opening',
    'opening_debit', 'opening_credit', 'period_debit', 'period_credit',
    'ytd_debit', 'ytd_credit', 'closing_direction', 'closing',
    'closing_debit', 'closing_credit'],
}

/**
 * 列字段的中文名：从 FIELD_DOC 的说明里取，去掉括号里的补充说明
 * （「会计科目（编码 + 名称）」→「会计科目」）。
 * 列下拉与列宽横条都显示中文名 —— 原来下拉里只有 line_no / summary 这样的键名，
 * 得对着页签底部的「可用字段」对照表才知道是什么，那张表因此也不需要了。
 */
const KEY_CN = {}
for (const g of FIELD_DOC) {
  for (const it of g.items) if (!(it.key in KEY_CN)) KEY_CN[it.key] = it.desc.replace(/（[^）]*）/g, '')
}
const keyLabel = (k) => KEY_CN[k] || k
const fmtPct = (v) => (Math.round((Number(v) || 0) * 10) / 10).toFixed(1)

/**
 * 各处格式串能插入的占位符（TokenInput 的标签）。**必须与后端填值的键一一对应**：
 *  - TEXT_TOKENS  ↔ template.py::_element_values（凭证文本元素）
 *  - SPLIT_TOKENS ↔ split_format 的渲染（凭证字号分页编号）
 *  - LEDGER_TOKENS ↔ 账簿页眉页脚（render_ledger_book_page 经 _ledger_book_text 填 ctx）；
 *    {page} / {pages} 只在「页号格式」里替换，所以只有 LEDGER_PAGE_TOKENS 带它们
 *  - PAGE_TOKENS  ↔ _footer_html 的页码格式
 * 多列一个后端不认的键，用户点了插进去，纸上就是空的。
 */
const TEXT_TOKENS = [
  { key: 'company', label: '单位' }, { key: 'book', label: '账套' }, { key: 'period', label: '期间' },
  { key: 'voucher_no', label: '凭证字号' }, { key: 'date', label: '日期' },
  { key: 'attachments', label: '附单据' }, { key: 'accountant', label: '制单' },
  { key: 'checker', label: '审核' }, { key: 'cashier', label: '出纳' }, { key: 'remark', label: '备注' },
  { key: 'capital', label: '合计大写' }, { key: 'page', label: '页码' }, { key: 'total', label: '总页数' },
]
const SPLIT_TOKENS = [
  { key: 'voucher_no', label: '凭证字号' }, { key: 'page', label: '本张页码' }, { key: 'pages', label: '总张数' },
  { key: 'first', label: '起始行' }, { key: 'last', label: '结束行' }, { key: 'lines', label: '总行数' },
]
const LEDGER_TOKENS = [
  { key: 'company', label: '单位' }, { key: 'preparer', label: '制表人' }, { key: 'print_date', label: '打印日期' },
  { key: 'subject', label: '科目名' }, { key: 'subject_code', label: '科目编码' },
]
const LEDGER_PAGE_TOKENS = [...LEDGER_TOKENS, { key: 'page', label: '页码' }, { key: 'pages', label: '总页数' }]
const PAGE_TOKENS = [{ key: 'page', label: '页码' }, { key: 'total', label: '总页数' }]

const TEXT_ALIGNS = [
  { value: 'left', label: '左对齐', icon: IconTextLeft },
  { value: 'center', label: '居中', icon: IconTextCenter },
  { value: 'right', label: '右对齐', icon: IconTextRight },
]
/** 元素在凭证格内的六种对齐，一排图标按钮（原来是六个文字按钮折成两行）。 */
const BOX_ALIGNS = [
  { key: 'l', h: 'left', label: '靠左', icon: IconAlignLeft },
  { key: 'hc', h: 'center', label: '水平居中', icon: IconAlignHCenter },
  { key: 'r', h: 'right', label: '靠右', icon: IconAlignRight },
  { key: 't', v: 'top', label: '靠上', icon: IconAlignTop, gap: true },
  { key: 'vm', v: 'middle', label: '垂直居中', icon: IconAlignVMiddle },
  { key: 'b', v: 'bottom', label: '靠下', icon: IconAlignBottom },
]
const GEOM = [
  { key: 'x', label: '距左' }, { key: 'y', label: '距上' },
  { key: 'w', label: '宽' }, { key: 'h', label: '高' },
]

const PALETTE = [
  { key: 'text', label: '文本', icon: Document },
  { key: 'table', label: '表格', icon: Tickets },
  { key: 'line', label: '线条', icon: Minus },
  { key: 'rectangle', label: '矩形', icon: Crop },
]
const TYPE_CN = { text: '文本', table: '表格', line: '线条', rectangle: '矩形' }
const TYPE_ICON = { text: Document, table: Tickets, line: Minus, rectangle: Crop }
/**
 * 文本控件能绑的字段 —— **与后端 `template.py::ELEMENT_BINDS` 是同一份**。
 *
 * 后端不认的绑定会在载入时被归一成 ``custom``：所以这里多摆的
 * ``page`` / ``total`` 其实永远绑不上（页码走页脚元素文字里的
 * ``{page}`` / ``{total}`` 占位符，不需要、也不能作为绑定）；
 * 而标题 / 副标题 / 页脚三个默认元素本来就绑着这三个值，漏了它们
 * 下拉框对这三个元素显示空白。
 */
const FIELDS = [
  { value: 'title', label: '标题' }, { value: 'subtitle', label: '副标题' },
  { value: 'company', label: '单位' }, { value: 'book', label: '账套' },
  { value: 'period', label: '期间' }, { value: 'voucher_no', label: '凭证字号' },
  { value: 'date', label: '日期' }, { value: 'attachments', label: '附单据' },
  { value: 'accountant', label: '制单' }, { value: 'checker', label: '审核' },
  { value: 'cashier', label: '出纳' }, { value: 'remark', label: '备注' },
  { value: 'capital', label: '合计大写' }, { value: 'footer', label: '页脚' },
  { value: 'custom', label: '自定义' },
]
const FIELD_CN = Object.fromEntries(FIELDS.map((f) => [f.value, f.label]))

/**
 * 字体只能从白名单里选 —— **后端 `template.py::FONT_FAMILIES` 的子集**：
 * 白名单外的名字在载入时会被**静默**换成宋体，自由输入就成了「填了 A、
 * 纸上出来 B」。这里只摆给人看的语种名；SimSun / SimHei 这类与中文名
 * 同体的别名不单列（后端拼字体栈时本来就把 SimSun 接在后面），
 * 模板里已经存着别名的话会补进选项，不会显示成空值。
 */
const FONT_FAMILIES = ['宋体', '黑体', '楷体', '仿宋', '微软雅黑',
  'Arial', 'Times New Roman', 'serif', 'sans-serif', 'monospace']
const fontOptions = computed(() => {
  const cur = props.tpl?.font?.family
  return cur && !FONT_FAMILIES.includes(cur) ? [...FONT_FAMILIES, cur] : FONT_FAMILIES
})

/** 表头占表格高度的比例，与后端 VOUCHER_HEAD_PCT 保持一致；
 *  不一致的话这里算出的行高和打印出来的对不上。 */
const HEAD_PCT = 14

const root = ref(null)
const propsSec = ref(null)
/** 只读态：所有写控件禁用，但仍照常显示 —— 用户得看得见自己这份版式长什么样 */
const ro = computed(() => !props.canWrite)

const tab = computed({
  get: () => props.activeTab,
  set: (v) => emit('update:activeTab', v),
})
// 切到非凭证范围时「元素」页签不存在（元素是凭证专属结构），
// 停在一个不存在的页签上会显示一片空白，悄悄退回收面板页。
watch(() => props.isVoucher, (v) => { if (!v && props.activeTab === 'elements') tab.value = 'page' })
// 报表范围没有「列」页签（列由后端按报表模板生成），同理退回收面板页。
watch(() => props.scope, (v) => { if (v === 'REPORT' && props.activeTab === 'columns') tab.value = 'page' })

const elements = computed(() => props.tpl.elements || [])
const cur = computed(() => elements.value.find((e) => e.id === props.selectedId) || null)

/**
 * 账簿版式（总账 / 明细账 / 科目余额表）的那一组配置。
 *
 * 模板里有没有 ``ledger_book`` 就是「这是不是账簿范围」的唯一判据 ——
 * 后端给这三个范围的默认模板都带它，凭证/报表都不带，
 * 而已保存的老模板载入时也会被后端 merge_defaults 补上。
 */
const hasLedgerBook = computed(() => !!props.tpl.ledger_book)
/**
 * 走通用表格渲染器的那个范围：报表。
 *
 * 页眉页脚（meta / footer）与「重复表头」只对它有意义 ——
 * 后端 `template.py` 里只有 `render_table_page` 调 `_meta_html` / `_footer_html`，
 * 总账明细账与科目余额表走的是 `render_ledger_book_page`（页眉页脚由
 * `ledger_book.*` 管），凭证走的是元素层（显隐由元素的 visible 管）。
 */
const isTableScope = computed(() => !props.isVoucher && !hasLedgerBook.value)
/** 账簿版式的那块配置本身（就地 mutate，不整体替换 tpl）。 */
const lb = computed(() => props.tpl.ledger_book || {})
const rowCount = computed(() => {
  const raw = (props.tpl.voucher || {}).rows_per_page
  return Math.max(1, Math.min(5, Number(raw) || 5))
})
const rowCountTip = computed(() => rowCount.value)
const pages = computed(() => Math.ceil(12 / (rowCount.value || 5)))

/** 用一张 12 行的凭证当例子，把分页编号格式串渲染成看得懂的样子。 */
const splitExample = computed(() => {
  const fmt = props.tpl?.voucher?.split_format || '{voucher_no} - {page}/{pages}'
  const total = pages.value
  const width = Math.max(3, String(total).length)
  const z = (n) => String(n).padStart(width, '0')
  return fmt.replace(/\{(\w+)\}/g, (_, k) =>
    ({ voucher_no: '记0001号', page: z(1), pages: z(total),
       first: z(1), last: z(rowCount.value), lines: z(12) }[k] ?? ''))
})

// ------------------------------------------------------------------ 改动通知
/**
 * 两种提交：文字类输入每敲一下就 touch（父组件自己防抖刷预览），
 * 结构性改动（加列、换纸型、调行高）走 commit，顺手做一次归一化。
 * 只读态直接吞掉 —— 控件本来就禁用了，这里是兜底。
 */
function touch() {
  if (!props.canWrite) return
  emit('change')
}
function commit() {
  if (!props.canWrite) return
  ensure()
  normalizeWidths()
  emit('change')
}
function round(n) { return Math.round(n * 10000) / 10000 }
function clamp(n, lo, hi) { return Math.round(Math.max(lo, Math.min(hi, n || 0)) * 10) / 10 }

/** 老模板可能整个子对象都没有（写进去之前它是省掉的），先补齐再改。 */
function ensure() {
  const t = props.tpl
  if (!Array.isArray(t.elements)) t.elements = []
  if (!t.voucher) t.voucher = { rows_per_page: 5, split_number: true, fill_rows: true }
  // meta 的 10 个显示项缺键时按「不显示」补。凭证范围不补 ——
  // 凭证的显隐归元素自己的 visible（老模板里的 meta 开关在载入时就折进 visible 了），
  // 这时候再按缺键补一遍 false，等于凭空关掉一堆用户明明看得见的东西。
  if (!props.isVoucher) {
    if (!t.meta) t.meta = {}
    for (const k of Object.keys(META_CN)) if (!(k in t.meta)) t.meta[k] = false
  }
}

/** 列宽是百分比，改完必须重新摊到 100%，否则打印出来总宽就对不上（后端也这么做一遍）。 */
function normalizeWidths() {
  const cols = props.tpl.columns || []
  const total = cols.reduce((s, c) => s + (Number(c.width) || 0), 0) || 1
  cols.forEach((c) => { c.width = round((Number(c.width) || 0) / total * 100) })
}

// ------------------------------------------------------------------ 页边距
/**
 * 「四边一致」：打开时改任意一边，四边一起变。
 * 不存进模板 —— 它只是一种输入方式；载入模板时按「四边是否本来就一样」决定初始状态。
 */
const marginLinked = ref(false)
watch(() => props.tpl, (t) => { marginLinked.value = marginsEqual(t?.margins) }, { immediate: true })

function setMargin(side, v) {
  if (!props.tpl.margins) props.tpl.margins = {}
  if (applyMargin(props.tpl.margins, side, v, marginLinked.value)) commit()
}
/** 打开联动时以「上边」为准把四边拉齐 —— 按钮按下去纸上立刻看得见效果。 */
function toggleMarginLink() {
  marginLinked.value = !marginLinked.value
  if (marginLinked.value) setMargin('top', props.tpl.margins?.top ?? 10)
}
/** 中间那张小纸：内容区按真实比例缩进，边距改大改小一眼看得出。 */
const marginPreviewStyle = computed(() => {
  const land = props.tpl.orientation === 'landscape'
  const w = land ? 297 : 210
  const h = land ? 210 : 297
  const m = props.tpl.margins || {}
  const pct = (v, d) => Math.min(45, (Number(v) || 0) / d * 100) + '%'
  return { left: pct(m.left, w), right: pct(m.right, w), top: pct(m.top, h), bottom: pct(m.bottom, h) }
})

function setSlots(n) {
  // 改「一页几张」要同时落到 voucher.slots_per_page —— 渲染层只读这一个字段
  // （slotMm 的毫米换算也跟着它走），写到别处等于改了没改。
  props.tpl.voucher = { ...(props.tpl.voucher || {}), slots_per_page: n }
  commit()
}

/** meta 存的是 {key: true/false}，复选组要的是「勾了哪些 key」。 */
const metaOn = computed({
  get: () => Object.keys(props.tpl?.meta || {}).filter((k) => props.tpl.meta[k]),
  set: (keys) => {
    for (const k of Object.keys(props.tpl.meta || {})) props.tpl.meta[k] = keys.includes(k)
  },
})

// ------------------------------------------------------------------ 列
function moveColumn(i, d) {
  const arr = props.tpl.columns
  const j = i + d
  if (j < 0 || j >= arr.length) return
  ;[arr[i], arr[j]] = [arr[j], arr[i]]
  commit()
}
/** 新列默认取一个还没用上的字段，表头跟着填中文名 —— 不再是一列「summary / 新列」。 */
function addColumn() {
  const used = new Set((props.tpl.columns || []).map((c) => c.key))
  const key = columnKeys.value.find((k) => !used.has(k)) || columnKeys.value[0] || 'summary'
  props.tpl.columns.push({ key, label: keyLabel(key), width: 10, align: 'left', indent: 0 })
  focusCol.value = props.tpl.columns.length - 1
  commit()
}
/** 换字段：表头还是默认名就跟着换（规则见 utils/printInspector.js::labelAfterKeyChange）。 */
function setColumnKey(row, key) {
  row.label = labelAfterKeyChange(row.label, row.key, key, keyLabel)
  row.key = key
  commit()
}
/** 改一列的宽度：填多少就是多少，其余列按比例让出（utils/printInspector.js::redistributeWidths）。 */
function setColumnWidth(i, v) {
  if (redistributeWidths(props.tpl.columns, i, v)) commit()
}
/** 列卡片的焦点：横条上点一段 → 滚到那张卡片，并高亮横条上对应的那一段。 */
const focusCol = ref(-1)
const colRefs = []
function focusColumn(i) {
  focusCol.value = i
  nextTick(() => {
    const card = colRefs[i]
    scrollIntoInspector(card)
    card?.querySelector('input')?.focus({ preventScroll: true })
  })
}

/**
 * 只滚动检查器自己。scrollIntoView 会把外层隐藏溢出的区域也滚走，连纸面都偏移
 * （PrintTemplate.vue::focusHotspot 吃过这个亏）。已经整块看得见时不动。
 */
function scrollIntoInspector(el) {
  const box = root.value
  if (!el || !box) return
  const t = el.getBoundingClientRect()
  const v = box.getBoundingClientRect()
  if (t.top >= v.top && t.top + Math.min(t.height, 160) <= v.bottom) return
  box.scrollTo({ top: box.scrollTop + t.top - v.top - 8, behavior: 'smooth' })
}
function removeColumn(i) {
  if (props.tpl.columns.length <= 1) return   // 至少留一列，否则模板是非法的
  props.tpl.columns.splice(i, 1)
  commit()
}

// ------------------------------------------------------------------ 元素列表
const NAME_BY_ID = { title: '标题', subtitle: '副标题', footer: '页脚', table: '分录表格' }
function elementName(el) {
  if (NAME_BY_ID[el.id]) return NAME_BY_ID[el.id]
  if (el.type === 'table') return '分录表格'
  if (el.type === 'line') return '线条'
  if (el.type === 'rectangle') return '矩形'
  if (el.bind && el.bind !== 'custom') return FIELD_CN[el.bind] || el.bind
  return (el.text || '文本').slice(0, 8)
}
/** 老数据没有 visible 字段，后端也是按「有就看得见」处理，这里保持一致。 */
function isVisible(el) { return el.visible !== false }
function toggleVisible(el) { el.visible = !isVisible(el); commit() }
function moveElement(i, d) {
  const arr = elements.value
  const j = i + d
  if (j < 0 || j >= arr.length) return
  ;[arr[i], arr[j]] = [arr[j], arr[i]]
  commit()
}
/**
 * 删除就地 splice。父组件自己持有的 selectedId 会因此指向一个不存在的元素，
 * cur 取不到就退化成 null、属性区显示引导文案 —— 不在这儿 emit 一个没在契约里的
 * remove 事件，免得父组件多一套要维护的同步逻辑。
 */
function removeElement(i) {
  const arr = elements.value
  if (i < 0 || i >= arr.length) return
  arr.splice(i, 1)
  commit()
}

// ------------------------------------------------------------------ 元素属性
function onBindChange(bind) {
  // 换字段时把占位符一起换掉，否则文字里会留着上一个字段的 {…}。
  const def = { title: '记 账 凭 证', subtitle: '{subtitle}',
                voucher_no: '凭证字号：{voucher_no}', date: '日期：{date}', remark: '备注：{remark}',
                company: '单位：{company}', book: '账套：{book}', period: '期间：{period}',
                attachments: '附单据：{attachments}', capital: '合计大写：{capital}',
                footer: '第 {page} 页　共 {total} 页' }[bind]
  if (def) cur.value.text = def
  else if (bind === 'custom') cur.value.text = '自定义文字'
  commit()
}

/** 老模板里没有这个字段，按绑定字段给默认值 —— 与后端 validate_template 同一套规则。 */
const lastPageOnly = computed({
  get: () => cur.value?.last_page_only ?? (cur.value?.bind === 'capital'),
  set: (v) => { if (cur.value) { cur.value.last_page_only = !!v; commit() } },
})
const totalLabel = computed({
  get: () => cur.value?.total_label ?? '合　计',
  set: (v) => { if (cur.value) { cur.value.total_label = String(v ?? ''); commit() } },
})

/**
 * 坐标和尺寸互为约束：改了 x 就不能超出右边界。两个一起夹，不去记是哪一项被改的。
 * 精度保留到 0.01%：属性区按毫米输入，0.1% 的步长在 A4 宽度上是 0.2mm，
 * 填 12.0mm 回车变 11.8mm 会让人以为输入框不听话。
 */
function clampGeom(n, lo, hi) { return Math.round(Math.max(lo, Math.min(hi, Number(n) || 0)) * 100) / 100 }
function commitGeom() {
  const el = cur.value
  if (!el) return
  el.x = clampGeom(el.x, 0, 100 - (Number(el.w) || 0))
  el.y = clampGeom(el.y, 0, 100 - (Number(el.h) || 0))
  el.w = clampGeom(el.w, 1, 100 - el.x)
  el.h = clampGeom(el.h, 1, 100 - el.y)
  commit()
}
/** x / w 按凭证格的宽换算，y / h 按高换算（slotMm 与画布、后端是同一套槽位尺寸）。 */
function geomDim(key) { return key === 'x' || key === 'w' ? slotMm.value.w : slotMm.value.h }
function geomMm(key) { return cur.value ? pctToMm(cur.value[key], geomDim(key)) : 0 }
function setGeomMm(key, v) {
  const pct = mmToPct(v, geomDim(key))
  if (!cur.value || pct === null) return
  cur.value[key] = pct
  commitGeom()
}

/** 在纸上点了一个控件 → 属性区若在屏幕外，把它滚进来。 */
watch(() => props.selectedId, (id) => {
  if (!id || props.activeTab !== 'elements') return
  nextTick(() => scrollIntoInspector(propsSec.value))
})
function alignH(pos) {
  if (!cur.value) return
  cur.value.x = pos === 'left' ? 0 : pos === 'right' ? 100 - cur.value.w : (100 - cur.value.w) / 2
  commit()
}
function alignV(pos) {
  if (!cur.value) return
  cur.value.y = pos === 'top' ? 0 : pos === 'bottom' ? 100 - cur.value.h : (100 - cur.value.h) / 2
  commit()
}
function setBorder(v) { if (cur.value) { cur.value.border = !!v; commit() } }
/** 线条/矩形的线宽线型。老模板没这两个字段，按 0.3mm 实线处理。 */
function setLineWidth(v) {
  const n = Number(v)
  if (cur.value) { cur.value.line_width = Math.min(3, Math.max(0.1, n || 0.3)); commit() }
}
function setLineStyle(v) { if (cur.value) { cur.value.line_style = v || 'solid'; commit() } }

// ------------------------------------------------------------------ 表格毫米换算
/**
 * 一页几张凭证由模板自己说（``voucher.slots_per_page``），缺省 2 ——
 * 与后端 ``validate_template`` 取同一个缺省，见 utils/paper.js::slotsPerPage。
 */
const slots = computed(() => slotsPerPage(props.tpl))
const slotMm = computed(() => {
  // 纸型恒为 A4；paperOptions 为空时（比如 meta 还没回来）退回 A4 尺寸，
  // 不能让 slotMm 变成 NaN —— 毫米换算一旦出 NaN，整张凭证的元素高度全废。
  const spec = props.paperOptions.find((p) => p.key === props.tpl.paper) || PAPER_SPEC.A4
  const pw = spec?.w || 210
  const ph = spec?.h || 297
  const land = props.tpl.orientation === 'landscape'
  const w = land ? ph : pw
  const h = land ? pw : ph
  const m = props.tpl.margins || {}
  const cw = w - (Number(m.left) || 0) - (Number(m.right) || 0)
  const ch = h - (Number(m.top) || 0) - (Number(m.bottom) || 0)
  // **槽位尺寸与「放几张」无关。** 「每页一张」= 两张里去掉一张，不是把剩下
  // 那张拉到整页高：行高是从槽位高度反推的（rowMm），槽位一变高行高跟着变，
  // 一张凭证就被纵向抻开，而模板里一个坐标都没改过。这里恒按两张算。
  // 两格之间的缝 = 两侧页边距之和，与后端 .voucher-sheet 的 gap 同一个算法
  const gap = slotGapMm(m, props.tpl.orientation)
  return land ? { w: (cw - gap) / 2, h: ch, gap } : { w: cw, h: (ch - gap) / 2, gap }
})
/**
 * 分录行高（mm）不是独立配置项，而是由表格元素的高度反推出来的 ——
 * 两者必须是同一个数，存两份必然会打架。
 * 表头有没有、占多高也是模板的一部分，所以按**元素**算而不是按全局算：
 * 一张凭证上摆两个表格，各自定义表头高度时才对得上。
 */
function headPctOf(el) {
  if (!el || el.show_header === false) return 0
  const v = Number(el.header_height)
  return Number.isFinite(v) && v >= 0 ? clamp(v, 0, 100) : HEAD_PCT
}
function rowPctOf(el) { return (100 - headPctOf(el)) / (rowCount.value + 1) }
/** 表格元素占槽位多高（mm）—— 毫米和百分比之间就靠它换算。 */
function tableMm(el) { return slotMm.value.h * (Number(el?.h) || 0) / 100 }
const rowMm = computed(() => (cur.value ? tableMm(cur.value) * rowPctOf(cur.value) / 100 : 0))
const headerMm = computed(() => (cur.value ? tableMm(cur.value) * headPctOf(cur.value) / 100 : 0))

function setRowMm(mm) {
  const c = cur.value
  const v = Number(mm)
  if (!c || c.type !== 'table' || !(v > 0)) return
  // 行 mm = 槽位高 × 元素高% × 行占比%，反解出元素高度百分比
  c.h = clamp((v * 10000) / (slotMm.value.h * rowPctOf(c)), 5, 100 - c.y)
  commit()
}
/**
 * 列头高度是「占表格高度的比例」，改它只在这张表格内部重新分配 ——
 * 表格本身不缩放，所以不会把别的元素挤出槽位，分录行会自动补上差的那截。
 */
function setHeaderMm(mm) {
  const c = cur.value
  const v = Number(mm)
  const tableH = tableMm(c)
  if (!c || c.type !== 'table' || !(v >= 0) || !(tableH > 0)) return
  c.header_height = clamp((v * 100) / tableH, 0, 100)
  commit()
}
function setShowHeader(v) { if (cur.value) { cur.value.show_header = !!v; commit() } }
function setRows(v) {
  const n = Math.round(Number(v))
  if (!n || n < 1) return
  ensure()
  props.tpl.voucher.rows_per_page = clamp(n, 1, 5)
  commit()
}
</script>

<style scoped>
.ti {
  height: 100%;
  min-width: 0;          /* 300px 的左栏里，长文本必须能被压断而不是把整栏撑开 */
  overflow: auto;
  padding: 4px 12px 20px;
  font-size: 13px;
  color: var(--cwq-text);
}
.ti :deep(.el-tabs__header) { margin-bottom: 12px; }
.ti :deep(.el-tabs__item) { font-size: 13px; }
.ti :deep(.el-input-number),
.ti :deep(.el-select) { width: 100%; }
.ti :deep(.el-input-number .el-input__inner) { text-align: left; }
/* 左栏窄，Element 默认的 25px 内容下边距会把折叠项撑得很散 */
.ti :deep(.el-collapse-item__header) { height: 34px; line-height: 34px; font-size: 13px; }
.ti :deep(.el-collapse-item__content) { padding-bottom: 10px; }
.ti :deep(.el-table .cell) { padding: 0 4px; }
.ti :deep(.el-table th.el-table__cell > .cell) { padding: 3px 4px; }

.sec { margin-bottom: 18px; }
/* 分区用小标题，不用一堆分割线 —— 300px 宽的栏里分割线太多就成了筛子 */
.sec-t {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0 0 9px;
  font-size: 12px;
  font-weight: 600;
  color: var(--cwq-muted);
  letter-spacing: .5px;
}
.sec-t::before {
  content: '';
  width: 3px;
  height: 11px;
  border-radius: 2px;
  background: var(--cwq-primary);
  opacity: .5;
}
/* 元素页的「属性」小标题嵌在表单中间，给它留出上边距 */
.ti-elements .sec > .sec-t:not(:first-child) { margin-top: 16px; }
.cnt {
  min-width: 16px;
  padding: 0 5px;
  border-radius: 8px;
  background: var(--cwq-chrome-2, #f7f8fa);
  font-size: 11px;
  font-weight: 400;
  text-align: center;
}

.f { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 10px; }
/* ── 分段按钮（方向 / 每页张数 / 对齐 / 线型）──────────────────
   两个 46px 的小块缩在左边缘、右边空一大片，本身就像没画完。
   更要紧的是 Element 默认边框 #dcdfe6 太浅，紧贴白底时左边那截线几乎看不见，
   读起来就是「框线显示不全」。这里换成一个看得见外框的轨道：各格等分填满，
   左边那道线由轨道自身的边框画出来，不再依赖那一格自己的 1px 边框。 */
.seg {
  display: flex !important;
  width: 100%;
  gap: 2px;
  padding: 2px;
  background: #f2f4f7;
  border: 1px solid #d3d9e2;
  border-radius: 7px;
}
.seg :deep(.el-radio-button) { flex: 1 1 0; min-width: 0; }
.seg :deep(.el-radio-button__inner) {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  width: 100%;
  padding: 5px 6px;
  border: 0 !important;
  border-radius: 5px !important;
  box-shadow: none !important;
  background: transparent;
  transition: background .15s, color .15s;
}
.seg :deep(.el-radio-button.is-active .el-radio-button__inner) {
  background: #fff;
  color: var(--cwq-chrome-active, #2563eb);
  box-shadow: 0 1px 2px rgba(15, 23, 42, .10) !important;
}
.seg :deep(.el-radio-button.is-disabled .el-radio-button__inner) { color: var(--cwq-muted); }
.seg :deep(.el-icon) { font-size: 14px; }
/* 只放图标的分段（对齐）：不撑满整行，三格紧凑地靠右 */
.seg.seg-icon { width: auto; }
.seg.seg-icon :deep(.el-radio-button) { flex: 0 0 auto; }
.seg.seg-icon :deep(.el-radio-button__inner) { width: 30px; padding: 4px 0; }

.f1 { display: grid; gap: 8px; }
.fl { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
/* 一行一项：标签在左、控件在右。开关、小数字、图标分段都用这个 —— 一项只占一行。 */
.row { display: flex; align-items: center; justify-content: space-between; gap: 10px; min-height: 26px; min-width: 0; }
.row > .lb { flex: 1 1 auto; min-width: 0; font-size: 12.5px; color: var(--cwq-text); }
.row > .ctl { flex: 0 0 132px; width: 132px; }
.row > .ctl.num { flex-basis: 104px; width: 104px; }
.row > .lb-v { text-align: right; }
.spacer { flex: 1; }
.unit { font-weight: 400; font-size: 11px; color: var(--cwq-muted); letter-spacing: 0; }
/* 小组：一节里再按纸上的位置分几组（账簿版式的页眉 / 页脚 / 行，元素的位置与尺寸） */
.grp { margin-top: 12px; }
.grp:first-of-type { margin-top: 0; }
.grp-t {
  display: flex;
  align-items: baseline;
  gap: 6px;
  margin: 0 0 7px;
  padding-bottom: 4px;
  border-bottom: 1px dashed var(--cwq-border, #e4e7ed);
  font-size: 12px;
  font-weight: 600;
  color: var(--cwq-text);
}
.lb { font-size: 12px; color: var(--cwq-muted); }
/* 带 hover 说明的标签：给个「这里有解释」的光标，键盘也能 Tab 到（tabindex=0）。
   没有这个提示，就只能靠人正好把鼠标停在字上才看得见说明。 */
.lb[tabindex], .lb-v[tabindex] { cursor: help; }
.help { text-decoration: underline dotted var(--cwq-muted); text-underline-offset: 3px; }
/* 纸型只有一个值，按可编辑控件的尺寸摆出来，标签和控件左边缘才对得齐。 */
.lb-v { font-size: 13px; line-height: 24px; color: var(--cwq-text); }
.w-full { width: 100%; }
.ops { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 8px; }
.tip {
  margin: 6px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--cwq-muted);
  overflow-wrap: anywhere;     /* {page} 这种长占位符不换行会横向撑破左栏 */
}
/* 分页编号的活例子：一眼看出格式串印出来是什么样 */
.example {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-top: 8px;
  padding: 8px 10px;
  border-radius: 6px;
  background: var(--cwq-chrome-2, #f7f8fa);
  font-size: 12px;
}
.ex-k { color: var(--cwq-muted); }
.ex-v { font-size: 14px; color: var(--cwq-primary); letter-spacing: .3px; }

/* ── 页边距：四个框围着一张小纸 ── */
.link-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  height: 22px;
  padding: 0 7px;
  border: 1px solid var(--cwq-border, #dcdfe6);
  border-radius: 11px;
  background: #fff;
  font-size: 11.5px;
  font-weight: 400;
  color: var(--cwq-muted);
  cursor: pointer;
  letter-spacing: 0;
}
.link-btn.on { border-color: var(--cwq-primary); color: var(--cwq-primary); background: #f0f5ff; }
.link-btn:disabled { opacity: .5; cursor: not-allowed; }
.mbox {
  display: grid;
  grid-template-columns: 1fr auto 1fr;
  grid-template-areas: ". top ." "left paper right" ". bottom .";
  align-items: center;
  justify-items: center;
  gap: 6px 8px;
}
.mb-in { display: flex; align-items: center; gap: 4px; }
.mb-in :deep(.el-input-number) { width: 58px; }
.mb-in :deep(.el-input__inner) { text-align: center !important; }
.mb-lb { font-size: 11px; color: var(--cwq-muted); }
.mb-top { grid-area: top; }
.mb-bottom { grid-area: bottom; }
.mb-left { grid-area: left; justify-self: end; flex-direction: row-reverse; }
.mb-right { grid-area: right; justify-self: start; }
.mb-paper {
  grid-area: paper;
  position: relative;
  width: 46px;
  height: 64px;
  border: 1px solid #c9d1dc;
  border-radius: 2px;
  background: #fff;
  box-shadow: 0 1px 3px rgba(15, 23, 42, .08);
  transition: width .2s, height .2s;
}
.mb-paper.land { width: 64px; height: 46px; }
.mb-content {
  position: absolute;
  border: 1px dashed var(--cwq-primary, #409eff);
  background: rgba(64, 158, 255, .08);
  transition: all .2s;
}
.tip code {
  padding: 0 3px;
  border-radius: 3px;
  background: var(--cwq-chrome-2, #f7f8fa);
  font-size: 11px;
}
.ro-type { font-size: 13px; color: var(--cwq-muted); }

/* 控件调色板：四个一排，图标 + 文字 */
.pal { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 6px; }
.pal-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 3px;
  height: 30px;
  padding: 0 4px;
  border: 1px solid var(--cwq-border);
  border-radius: 6px;
  background: #fff;
  font-size: 12px;
  color: var(--cwq-text);
  cursor: pointer;
  transition: border-color .15s, color .15s, background .15s;
}
.pal-btn:hover:not(:disabled) { border-color: var(--cwq-primary); color: var(--cwq-primary); background: #f5f8ff; }
.pal-btn:disabled { opacity: .5; cursor: not-allowed; }

/* 「编辑表格列」直达按钮 */
.goto {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  margin-top: 10px;
  padding: 7px 10px;
  border: 1px solid var(--cwq-border);
  border-radius: 6px;
  background: #fff;
  font-size: 12.5px;
  color: var(--cwq-text);
  cursor: pointer;
}
.goto:hover { border-color: var(--cwq-primary); color: var(--cwq-primary); }

/* 位置与尺寸：四个毫米框一排两个，下面一条对齐图标 */
.geo { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px 10px; }
.geo-in { display: flex; align-items: center; gap: 6px; min-width: 0; }
.geo-k { flex: 0 0 28px; font-size: 12px; color: var(--cwq-muted); }
.geo-in :deep(.el-input-number) { flex: 1; min-width: 0; }
.align-bar { display: flex; gap: 2px; margin-top: 8px; padding: 2px; border: 1px solid #d3d9e2; border-radius: 7px; background: #f2f4f7; }
.ab {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  height: 26px;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--cwq-text);
  font-size: 15px;
  cursor: pointer;
}
.ab.gap { margin-left: 6px; position: relative; }
.ab.gap::before { content: ''; position: absolute; left: -4px; top: 5px; bottom: 5px; width: 1px; background: #d3d9e2; }
.ab:hover:not(:disabled) { background: #fff; color: var(--cwq-primary); box-shadow: 0 1px 2px rgba(15, 23, 42, .10); }
.ab:disabled { opacity: .45; cursor: not-allowed; }

/* 元素列表 */
.elist { max-height: 228px; margin: 0; padding: 0; list-style: none; border: 1px solid var(--cwq-border); border-radius: 6px; overflow: auto; }
.elist li {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 3px 6px 3px 8px;
  border-bottom: 1px solid var(--cwq-border);
  cursor: pointer;
  transition: background .15s;
}
.elist li:last-child { border-bottom: 0; }
.elist li:hover { background: var(--cwq-chrome-2, #f7f8fa); }
.elist li.on { background: #e7efff; }
.elist li.on:hover { background: #e7efff; }
/* 隐藏掉的元素：名字划掉，一眼看出「这块版式上有，但它不印」 */
.elist li.off .ename { color: var(--cwq-muted); text-decoration: line-through; }
.ename { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.etype { flex: 0 0 auto; color: var(--cwq-muted); font-size: 13px; }
.elist li.on .etype { color: var(--cwq-primary); }
/* 操作按钮平时收起，鼠标移上去或选中时才出现 —— 六行 × 四个图标常驻，列表就是一片图标。
   隐藏掉的元素那只「闭眼」常驻，一眼看得出哪些不印。 */
.eops { display: flex; flex: 0 0 auto; align-items: center; }
.eops :deep(.el-button) { margin-left: 0; padding: 2px 4px; opacity: 0; transition: opacity .12s; }
.eops :deep(.el-button.keep),
.elist li:hover .eops :deep(.el-button),
.elist li.on .eops :deep(.el-button),
.elist li:focus-within .eops :deep(.el-button) { opacity: 1; }
@media (hover: none) { .eops :deep(.el-button) { opacity: 1; } }
.cur-name { color: var(--cwq-text); font-weight: 600; letter-spacing: 0; }

/* ── 列页 ── */
.wbar {
  display: flex;
  gap: 2px;
  height: 26px;
  margin-bottom: 10px;
  padding: 2px;
  border: 1px solid #d3d9e2;
  border-radius: 6px;
  background: #f2f4f7;
}
.wseg {
  flex: 1 1 0;
  min-width: 0;
  overflow: hidden;
  padding: 0 3px;
  border-radius: 4px;
  background: #fff;
  font-size: 11px;
  line-height: 20px;
  text-align: center;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--cwq-muted);
  cursor: pointer;
  box-shadow: 0 1px 1px rgba(15, 23, 42, .06);
}
.wseg.on { background: var(--cwq-primary, #409eff); color: #fff; }
.clist { display: flex; flex-direction: column; gap: 8px; margin: 0; padding: 0; list-style: none; }
.ccard {
  padding: 8px 8px 9px;
  border: 1px solid var(--cwq-border);
  border-radius: 8px;
  background: #fff;
  transition: border-color .15s, box-shadow .15s;
}
.ccard.on { border-color: var(--cwq-primary); box-shadow: 0 0 0 2px rgba(64, 158, 255, .12); }
.cc-head { display: flex; align-items: center; gap: 6px; }
.cc-no {
  flex: 0 0 18px;
  height: 18px;
  border-radius: 9px;
  background: var(--cwq-chrome-2, #f2f4f7);
  font-size: 11px;
  line-height: 18px;
  text-align: center;
  color: var(--cwq-muted);
}
.cc-label { flex: 1; min-width: 0; }
.cc-ops { display: flex; flex: 0 0 auto; }
.cc-ops :deep(.el-button) { margin-left: 0; padding: 2px 3px; }
.cc-body {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 64px;
  grid-template-areas: "key w" "a a";
  gap: 6px 8px;
  margin-top: 7px;
  padding-left: 24px;
}
.cc-f { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.cc-f .lb { font-size: 11px; }
.cc-key { grid-area: key; }
.cc-w { grid-area: w; }
.cc-a { grid-area: a; flex-direction: row; align-items: center; justify-content: space-between; }
.cc-w :deep(.el-input-number) { width: 100%; }
.opt-key { float: right; margin-left: 12px; font-size: 11px; color: var(--cwq-muted); }
.add-col { width: 100%; margin: 10px 0 6px; }
</style>
