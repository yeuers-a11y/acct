/**
 * 打印模板检查器的编辑体验（2026-12-11 重排）。
 *
 * 纯逻辑在 src/utils/printInspector.js，这里**直接调用**来测；
 * 版面上的几条约定（分段按钮、毫米坐标、占位符标签）对着源码断言。
 *
 *  - 列宽：填多少就是多少，其余列按比例让出，总和始终 100
 *  - 换字段：表头还是默认名才跟着换，用户改过的不动
 *  - 占位符：插在光标处 / 替换选区 / 没有光标时插在末尾
 *  - 位置尺寸：毫米 ↔ 百分比来回不走样
 *  - 页边距：四边一致时一改四变；清空输入框不算改成 0
 *  - 占位符清单与后端填值的键一一对应（多一个，插进去纸上就是空的）
 */
import { createServer } from 'vite'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const server = await createServer({ root: ROOT, logLevel: 'error', server: { middlewareMode: true } })
const U = await server.ssrLoadModule('/src/utils/printInspector.js')
await server.close()

const read = (rel) => fs.readFileSync(new URL(rel, import.meta.url), 'utf8')
const stripComments = (src) => src
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .replace(/<!--[\s\S]*?-->/g, '')
  .replace(/^\s*\/\/.*$/gm, '')
const INSPECTOR = stripComments(read('../src/components/print/TemplateInspector.vue'))
const TOKEN_INPUT = stripComments(read('../src/components/print/TokenInput.vue'))
const BACKEND = read('../../backend/app/printing/template.py')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}
const sum = (cols) => Math.round(cols.reduce((s, c) => s + c.width, 0) * 1000) / 1000
const cols5 = () => [5.8824, 30.5882, 30.5882, 16.4706, 16.4706].map((width, i) => ({ key: 'k' + i, width }))

console.log('== 列宽：填多少就是多少 ==')

t('改一列，这一列就是填的数，其余按原比例分掉剩下的', () => {
  const cols = cols5()
  assert.equal(U.redistributeWidths(cols, 0, 10), true)
  assert.equal(cols[0].width, 10)
  assert.equal(sum(cols), 100)
  // 原来 30.5882 : 16.4706 的比例不变
  assert.ok(Math.abs(cols[1].width / cols[3].width - 30.5882 / 16.4706) < 1e-3)
  assert.equal(cols[1].width, cols[2].width)
})

t('每列至少留 1%：填 100 也给别的列各留 1', () => {
  const cols = cols5()
  U.redistributeWidths(cols, 2, 100)
  assert.equal(cols[2].width, 96)
  assert.equal(sum(cols), 100)
  for (const c of cols) assert.ok(c.width >= 0.99, `有一列被挤到 ${c.width}`)
})

t('其余列原宽全是 0 时平分', () => {
  const cols = [{ width: 50 }, { width: 0 }, { width: 0 }]
  U.redistributeWidths(cols, 0, 40)
  assert.deepEqual(cols.map((c) => c.width), [40, 30, 30])
})

t('只有一列就是 100；清空输入框（null）什么都不动', () => {
  const one = [{ width: 37 }]
  U.redistributeWidths(one, 0, 20)
  assert.equal(one[0].width, 100)
  const cols = cols5()
  const before = JSON.stringify(cols)
  assert.equal(U.redistributeWidths(cols, 1, null), false)
  assert.equal(U.redistributeWidths(cols, 9, 10), false)
  assert.equal(JSON.stringify(cols), before)
})

console.log('== 换字段时的表头 ==')

const CN = { summary: '摘要', subject: '会计科目', debit: '借方金额' }
const kl = (k) => CN[k] || k

t('表头还是默认名（忽略全角空格）→ 跟着换', () => {
  assert.equal(U.labelAfterKeyChange('摘　要', 'summary', 'debit', kl), '借方金额')
  assert.equal(U.labelAfterKeyChange('', 'summary', 'subject', kl), '会计科目')
  assert.equal(U.labelAfterKeyChange('新列', 'summary', 'subject', kl), '会计科目')
})

t('用户自己改过的表头不动', () => {
  assert.equal(U.labelAfterKeyChange('内容说明', 'summary', 'subject', kl), '内容说明')
})

console.log('== 插入占位符 ==')

t('插在光标处，光标落在插入内容之后', () => {
  assert.deepEqual(U.insertToken('页号: -', 4, 4, 'page'), { value: '页号: {page}-', caret: 10 })
})

t('有选区就替换选区', () => {
  assert.deepEqual(U.insertToken('单位: XXX', 4, 7, 'company').value, '单位: {company}')
})

t('没有光标（输入框没拿到过焦点）时插在末尾；越界的位置被夹住', () => {
  assert.equal(U.insertToken('合计', undefined, undefined, 'capital').value, '合计{capital}')
  assert.equal(U.insertToken('ab', 99, 120, 'x').value, 'ab{x}')
  assert.equal(U.insertToken(null, 0, 0, 'x').value, '{x}')
})

console.log('== 位置与尺寸按毫米 ==')

t('百分比 → 毫米 → 百分比，来回不走样', () => {
  const dim = 194   // A4 纵向、左右边距 8mm 的凭证格宽
  assert.equal(U.pctToMm(94, dim), 182.4)
  const pct = U.mmToPct(12, dim)
  assert.equal(U.pctToMm(pct, dim), 12)
})

t('尺寸不合法或输入清空时不改', () => {
  assert.equal(U.mmToPct(12, 0), null)
  assert.equal(U.mmToPct(null, 194), null)
  assert.equal(U.mmToPct('', 194), null)
})

console.log('== 页边距「四边一致」 ==')

t('联动时一改四变，不联动只改一边', () => {
  const m = { top: 10, right: 8, bottom: 10, left: 8 }
  U.applyMargin(m, 'right', 12, true)
  assert.deepEqual(m, { top: 12, right: 12, bottom: 12, left: 12 })
  U.applyMargin(m, 'left', 5, false)
  assert.deepEqual(m, { top: 12, right: 12, bottom: 12, left: 5 })
})

t('清空输入框不算改成 0；超出范围被夹到 0–100', () => {
  const m = { top: 10, right: 10, bottom: 10, left: 10 }
  assert.equal(U.applyMargin(m, 'top', null, true), false)
  assert.equal(m.top, 10)
  U.applyMargin(m, 'top', 250, false)
  assert.equal(m.top, 100)
  U.applyMargin(m, 'top', -3, false)
  assert.equal(m.top, 0)
})

t('载入时按四边是否一样决定按钮初始状态', () => {
  assert.equal(U.marginsEqual({ top: 10, right: 10, bottom: 10, left: 10 }), true)
  assert.equal(U.marginsEqual({ top: 10, right: 8, bottom: 10, left: 8 }), false)
})

console.log('== 占位符清单与后端一致 ==')

const tokenKeys = (name) => {
  const m = INSPECTOR.match(new RegExp(`const ${name} = \\[([\\s\\S]*?)\\n\\]`))
  assert.ok(m, `${name} 没找到`)
  return [...m[1].matchAll(/key: '([^']+)'/g)].map((x) => x[1])
}

t('凭证文本元素的标签 = 后端 _element_values 的键（去掉 title / subtitle）', () => {
  const body = BACKEND.match(/def _element_values[\s\S]*?return \{([\s\S]*?)\n    \}/)[1]
  const backend = [...body.matchAll(/"(\w+)":/g)].map((x) => x[1]).filter((k) => !['title', 'subtitle'].includes(k))
  assert.deepEqual(tokenKeys('TEXT_TOKENS').sort(), backend.sort())
})

t('分页编号标签 = 前端示例渲染认的键', () => {
  const ex = INSPECTOR.match(/\(\{ voucher_no: '记0001号'[\s\S]*?\}\[k\]/)[0]
  const keys = [...ex.matchAll(/(\w+):/g)].map((x) => x[1])
  assert.deepEqual(tokenKeys('SPLIT_TOKENS').sort(), keys.sort())
})

console.log('== 版面约定 ==')

t('方向 / 每页张数 / 对齐用分段按钮，不用下拉', () => {
  assert.match(INSPECTOR, /<el-radio-group v-model="tpl\.orientation" class="seg"/)
  assert.match(INSPECTOR, /<el-radio-group :model-value="slots" class="seg"[^>]*@change="setSlots"/)
  assert.doesNotMatch(INSPECTOR, /<el-select :model-value="slots"/)
  assert.doesNotMatch(INSPECTOR, /<el-option label="左" value="left" \/>/)
})

t('位置与尺寸按毫米输入，存回去仍是百分比', () => {
  assert.match(INSPECTOR, /geomMm\(g\.key\)/)
  assert.match(INSPECTOR, /setGeomMm\(g\.key, v\)/)
  assert.match(INSPECTOR, /mmToPct\(v, geomDim\(key\)\)/)
  assert.doesNotMatch(INSPECTOR, /<span class="lb">X<\/span>/)
})

t('对齐是一排图标按钮，不再是六个文字按钮', () => {
  assert.match(INSPECTOR, /v-for="a in BOX_ALIGNS"/)
  assert.doesNotMatch(INSPECTOR, />水平居中<\/el-button>/)
})

t('列页签是卡片列表，宽度保留一位小数', () => {
  assert.doesNotMatch(INSPECTOR, /<el-table :data="tpl\.columns"/)
  assert.match(INSPECTOR, /class="ccard"/)
  assert.match(INSPECTOR, /setColumnWidth\(i, v\)/)
})

t('格式串都换成 TokenInput（凭证字号格式 / 页码格式 / 文本元素）', () => {
  assert.match(INSPECTOR, /<TokenInput v-model="tpl\.voucher\.split_format" :tokens="SPLIT_TOKENS"/)
  assert.match(INSPECTOR, /<TokenInput v-model="tpl\.footer\.format" :tokens="PAGE_TOKENS"/)
  assert.match(INSPECTOR, /<TokenInput v-model="cur\.text"[\s\S]{0,120}:tokens="TEXT_TOKENS"/)
})

t('点标签时输入框不失焦（mousedown.prevent），光标位置才在', () => {
  assert.match(TOKEN_INPUT, /@mousedown\.prevent/)
  assert.match(TOKEN_INPUT, /insertToken\(props\.modelValue, el\?\.selectionStart, el\?\.selectionEnd, key\)/)
})

console.log(`\n通过 ${pass} / 失败 ${fail}`)
process.exit(fail ? 1 : 0)
