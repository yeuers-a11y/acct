/**
 * 打印模板设计器：**只在某个范围有意义的设置，不许在别的范围摆出来**。
 *
 * 这一组盯的不是渲染（渲染由后端用例守着），而是「页面上摆了、改了却没效果」
 * 的那类设置项 —— 用户看到一排能点的控件，改完纸上什么都不变，只会以为
 * 界面坏了。按范围收起来之后，同一个检查器在任何一档里都只有真能生效的项。
 *
 * 判据全部来自后端源码：
 *   - `_meta_html` / `_footer_html` 只有 `render_table_page` 调 → 只对
 *     科目余额表 / 报表有意义（总账明细账走 render_ledger_book_page，
 *     凭证走元素层）；
 *   - 报表的主标题与列在 `api/printing.py` 的 REPORT 分支被整份覆盖 →
 *     模板里那两项改不出效果；
 *   - 余额表 / 报表的上下文只有 company / book / period → 其余七个页眉项
 *     在这两张纸上永远是空的。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const read = (rel) => fs.readFileSync(new URL(rel, import.meta.url), 'utf8')
const INSPECTOR = read('../src/components/print/TemplateInspector.vue')
const VIEW = read('../src/views/print/PrintTemplate.vue')
const DIALOG = read('../src/components/PrintDialog.vue')
const STAGE = read('../src/components/print/PrintStage.vue')

/** 去掉注释再断言「代码里没有某个写法」—— 解释这个坑的注释本身会命中。 */
const stripComments = (src) => src
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .replace(/<!--[\s\S]*?-->/g, '')
  .replace(/^\s*\/\/.*$/gm, '')

const CODE = stripComments(INSPECTOR)

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}

console.log('== 页面把范围交给检查器 ==')

t('PrintTemplate 把 scope 传给 TemplateInspector', () => {
  // 不传的话 props.scope 永远是缺省的 VOUCHER，下面所有按范围收起的判断
  // 都会静默失效 —— 页面看着正常，其实一条都没生效。
  assert.match(VIEW, /<TemplateInspector[\s\S]{0,400}:scope="scope"/)
})

t('检查器声明了 scope prop', () => {
  assert.match(INSPECTOR, /scope:\s*\{\s*type:\s*String/)
})

console.log('== 页眉页脚：只给通用表格页 ==')

t('页眉页脚整节只在 isTableScope（余额表 / 报表）出现', () => {
  assert.match(CODE, /<section v-if="isTableScope" class="sec" data-field="meta">/)
})

t('页眉显示项只摆 company / book / period', () => {
  // 余额表/报表的 ctx 只有这三个键；其余七项勾了也印不出东西。
  assert.match(CODE, /const META_SHOWN = \['company', 'book', 'period'\]/)
  assert.match(CODE, /v-for="key in META_SHOWN"/)
  assert.doesNotMatch(CODE, /v-for="\(label, key\) in META_CN"/)
})

t('不显示页码时，页码格式跟着置灰', () => {
  assert.match(CODE, /tpl\.footer\.format[\s\S]{0,160}!tpl\.footer\.show_page_no/)
})

console.log('== 重复表头：只给会跨页的长表格 ==')

t('「重复表头」只在 isTableScope 出现', () => {
  assert.match(CODE, /v-if="isTableScope" class="(?:fl|row)">\s*<span class="lb">重复表头/)
})

console.log('== 报表：主标题与列由后端说话 ==')

t('报表范围不摆主标题输入框', () => {
  assert.match(CODE, /v-if="!isReport" class="fl">\s*<span class="lb">主标题/)
})

t('报表范围不摆「列」页签', () => {
  assert.match(CODE, /<el-tab-pane v-if="!isReport" label="列" name="columns">/)
})

t('报表范围下停在「列」页签会自动退回页面页签', () => {
  assert.match(CODE, /watch\(\(\) => props\.scope[\s\S]{0,120}'columns'\)[\s\S]{0,40}'page'/)
})

console.log('== 列字段：按范围给 ==')

t('列字段按范围给，且报表没有可选键', () => {
  assert.match(CODE, /COLUMN_KEYS_BY_SCOPE/)
  assert.match(CODE, /VOUCHER: \['line_no', 'summary', 'subject', 'debit', 'credit'\]/)
  assert.match(CODE, /LEDGER: \[[^\]]*'direction'[^\]]*'balance'\]/)
  assert.doesNotMatch(CODE, /REPORT: \[/)
  // 报表那套 value0..2 早已不是打印列的键（后端按 c1..cN 摊行）。
  assert.doesNotMatch(CODE, /'value0'/)
})

t('列字段下拉显示中文名（不再靠底部的「可用字段」对照表）', () => {
  // 原来下拉里只有 line_no / summary 这样的键名，得对着页签底部的对照表才知道是什么。
  // 现在中文名直接进下拉，对照表随之去掉；中文名仍出自 FIELD_DOC 这一份。
  assert.match(CODE, /for \(const g of FIELD_DOC\)/)
  assert.match(CODE, /v-for="k in columnKeys"[^>]*:label="keyLabel\(k\)"/)
  assert.doesNotMatch(CODE, /v-for="g in fieldGroups"/)
})

console.log('== 元素属性区：同一个动作只留一处 ==')

t('属性区不再重复「显示」开关与「删除该控件」', () => {
  assert.doesNotMatch(CODE, /删除该控件/)
  assert.doesNotMatch(CODE, /setVisible/)
  // 表格自己的「框线」保留（它管的是框线，不是显隐）。
  assert.match(CODE, /<span class="lb">框线<\/span>/)
})

t('属性区不再重复列宽（归「列」页签与纸上拖拽）', () => {
  assert.doesNotMatch(CODE, /class="colw"/)
  assert.doesNotMatch(CODE, /setColWidth/)
})

console.log('== 元素「内容字段」：与后端同一份清单 ==')

t('绑定清单对齐后端 ELEMENT_BINDS', () => {
  // 后端不认 page / total，载入时归一成 custom —— 选了也绑不上；
  // 页码是页脚元素文字里的 {page} / {total} 占位符。
  // title / subtitle / footer 本来就是这三个默认元素的绑定，漏了它们，
  // 下拉框对标题 / 副标题 / 页脚会显示成空白。
  for (const k of ['title', 'subtitle', 'footer']) {
    assert.match(CODE, new RegExp(`value: '${k}'`), `清单里少了 ${k}`)
  }
  assert.doesNotMatch(CODE, /value: 'page'/)
  assert.doesNotMatch(CODE, /value: 'total'/)
})

t('换绑定后标题 / 副标题 / 页脚也有默认文字', () => {
  assert.match(CODE, /title: '记 账 凭 证'/)
  assert.match(CODE, /footer: '第 \{page\} 页/)
})

console.log('== 字体与重复措辞 ==')

t('字体名是白名单下拉，不是自由输入', () => {
  // 白名单外的名字载入时被后端静默换成宋体 —— 自由输入就是「填了 A、印出来 B」。
  assert.match(CODE, /const FONT_FAMILIES = \[/)
  assert.match(CODE, /<el-select[^>]*v-model="tpl.font.family"/)
  assert.doesNotMatch(CODE, /<el-input v-model="tpl.font.family"/)
})

t('锁定字体时不摆改不动的字体框，只报实际生效的那一份', () => {
  // 总账 / 明细账 / 科目余额表的基线模板默认开着锁定 —— 进来第一眼就是个
  // 禁用掉的下拉，界面上还没解释，那就是「摆着改不动的框」。
  assert.match(CODE, /v-if="embedOn"[\s\S]{0,400}思源宋体（锁定）/)
  assert.doesNotMatch(CODE, /:disabled="ro \|\| embedOn"/)
})

t('字体选项都在后端白名单里（不然选了会被静默换成宋体）', () => {
  // 两处各写一份清单，迟早会飘 —— 钉住「前端 ⊆ 后端」。
  const BACKEND = read('../../backend/app/printing/template.py')
  const backendList = BACKEND.match(/FONT_FAMILIES = \(([\s\S]*?)\)/)
  const frontList = CODE.match(/const FONT_FAMILIES = \[([\s\S]*?)\]/)
  assert.ok(backendList && frontList, '两边的字体清单没找到')
  const allowed = [...backendList[1].matchAll(/"([^"]+)"/g)].map((m) => m[1])
  const names = [...frontList[1].matchAll(/'([^']+)'/g)].map((m) => m[1])
  assert.ok(names.length >= 5, `前端字体选项太少：${names.length}`)
  for (const n of names) assert.ok(allowed.includes(n), `前端有、后端不认：${n}`)
})

t('页码不再「标签 + 复选框文字」说两遍', () => {
  assert.match(CODE, /<span class="lb">显示页码<\/span>/)
  assert.doesNotMatch(CODE, />显示页码<\/el-checkbox>/)
})

t('标题加粗不再套一层「字形」标签', () => {
  assert.match(CODE, /<span class="lb">加粗<\/span>/)
  assert.doesNotMatch(CODE, /<span class="lb">字形<\/span>/)
})

t('每页分录行数归「分页编号」，不再藏在表格元素属性里', () => {
  // 它是整份模板的分页口径（voucher.rows_per_page），不是某个表格的属性。
  assert.match(CODE, /<span class="lb">每页分录行数<\/span>/)
  const tableProps = CODE.slice(CODE.indexOf('分录行高（mm）'), CODE.indexOf('列头高（mm）'))
  assert.ok(!/分录行数/.test(tableProps), '表格属性区还在摆全局行数')
})

t('打印弹窗的模板名不再后缀「（A4）」', () => {
  assert.doesNotMatch(DIALOG, /\|\| 'A4'/)
  assert.match(DIALOG, /const templateLabel/)
})

console.log('== 预览工具条：同一个动作只留一个入口 ==')

t('缩放比例是读数，不再是可点的「适应」', () => {
  // 点它与点「适应」是同一个动作（fitToWindow），两个入口摆在一起，
  // 用户得先想「该点哪个」。
  assert.match(STAGE, /<span class="zoom-label"/)
  assert.doesNotMatch(STAGE, /<el-button class="zoom-label"/)
  // 「适应」按钮必须还在（自动化按文本找它）
  assert.match(STAGE, /hasText: '适应'|>适应|适应/)
  assert.match(STAGE, /适应/)
})

t('页码格留着 DOM 形状（自动化按按钮序号翻页）', () => {
  assert.match(STAGE, /class="page-no"/)
  assert.match(STAGE, /\{\{ activePage \}\} \/ \{\{ pageCount \}\}/)
})

console.log('== 左栏不再常驻长说明 ==')

t('页边距那句「可以直接拖」不在左栏常驻', () => {
  // 页面工具栏的「边距」按钮 tooltip 里已经写着怎么拖。
  assert.doesNotMatch(CODE, /也可以直接在右边预览的纸边上拖动/)
})

t('锁定字体的说明挂在 hover 上', () => {
  assert.match(CODE, /锁定后所有设备都用同一份字体/)
  assert.match(CODE, /<el-tooltip[^>]*content="锁定后所有设备都用同一份字体/)
})

t('账簿占位符改成可点的标签，清单一个没少', () => {
  // 原来是一段收在折叠里的灰字清单；现在每个格式输入框聚焦时下面出一排中文标签，
  // 点一下插入。占位符本身还在（页眉页脚里 {print_date} 的唯一参照）。
  for (const ph of ['company', 'preparer', 'print_date', 'subject', 'subject_code', 'page', 'pages']) {
    assert.match(CODE, new RegExp(`key: '${ph}'`), `占位符 ${ph} 不见了`)
  }
  for (const f of ['page_label', 'footer_left', 'footer_center', 'footer_right', 'subject_caption', 'book_label']) {
    assert.match(CODE, new RegExp(`<TokenInput v-model="lb\\.${f}"`), `${f} 没有占位符标签`)
  }
  // {page}/{pages} 只在「页号格式」里替换（template.py 只对 page_label 做 .replace("{page}")），
  // 别的字段不给页码标签，免得插进去印不出来。
  assert.match(CODE, /<TokenInput v-model="lb\.page_label" :tokens="LEDGER_PAGE_TOKENS"/)
  const ledger = CODE.match(/const LEDGER_TOKENS = \[([\s\S]*?)\]/)[1]
  assert.doesNotMatch(ledger, /key: 'page'/)
})

console.log('== 两个「方向」不再同名 ==')

t('检查器叫「模板方向」，打印弹窗叫「本次打印方向」', () => {
  assert.match(CODE, /<span class="lb">模板方向<\/span>/)
  assert.match(DIALOG, /label="本次打印方向"/)
  // 弹窗左栏不许出现「方向只对本次打印生效」这类常驻说明
  assert.ok(!/方向只对本次打印生效/.test(DIALOG.replace(/<!--[\s\S]*?-->/g, '')))
})

t('打印日期的说明挂在 hover 上，不常驻', () => {
  assert.match(DIALOG, /只有模板页脚里带 \{print_date\} 时/)
  assert.match(DIALOG, /<el-tooltip[^>]*content="只有模板页脚里带 \{print_date\}/)
})

t('保存条在未保存时说清「打印用已保存的版本」', () => {
  assert.match(VIEW, /有未保存的改动 · 打印用的是已保存的版本/)
})

console.log('')
console.log(`通过 ${pass} / 失败 ${fail}`)
process.exit(fail ? 1 : 0)
