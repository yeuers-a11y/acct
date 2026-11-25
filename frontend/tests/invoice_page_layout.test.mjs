/**
 * 发票页这批界面改动（用户 2026-11-24）。
 *
 * 都是「看着办」的决定，代码里留不住理由，所以在这里钉住：
 *
 *  ① 「自动制证配置」和「上传电子发票」**一行两列**（原先上下两块，占一屏）；
 *  ② 两张卡片**一样高**（右边的上传框比左边高一截，看着不齐）；
 *  ③ 「选择文件夹」那一行**去掉** —— 拖拽上传已经够了，再摆一个入口反而
 *     让人以为必须用它；
 *  ④ 输入框占位文案：税号「请填写」，下拉沿用 element 默认的「请选择」；
 *  ⑤ 发票检索默认 **20 条/页**（50 条一屏看不完，翻页还得回头找）。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const IMPORT = fs.readFileSync(
  new URL('../src/views/voucher/InvoiceImport.vue', import.meta.url), 'utf8')
const SEARCH = fs.readFileSync(
  new URL('../src/views/voucher/InvoiceSearch.vue', import.meta.url), 'utf8')

/** 注释里提到某个词 ≠ 界面上有它（跟 flow_reconciliation.test.mjs 同一把尺）。 */
const stripComments = (text) => text
  .replace(/<!--[\s\S]*?-->/g, '')
  .replace(/\/\*[\s\S]*?\*\//g, '')
const CODE = stripComments(IMPORT)

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK  ', name); pass++ }
  catch (e) { console.log('  FAIL', name, '—', e.message); fail++ }
}

console.log('== 一行两列 ==')

t('配置卡与上传卡在同一行里', () => {
  assert.match(CODE, /<el-row[^>]*class="invoice-top-row"/, '没有包一行的 el-row')
  // 这一段里还套着配置卡自己的 el-row（表单两列），所以按「下一张卡」截断，
  // 不能按第一个 </el-row> 截。
  const row = CODE.slice(CODE.indexOf('class="invoice-top-row"'), CODE.indexOf('class="invoice-history-card"'))
  assert.match(row, /invoice-config-card/, '配置卡不在这一行')
  assert.match(row, /invoice-upload-card/, '上传卡不在这一行')
  assert.match(row, /:md="batch \? 24 : 14"[\s\S]*?:md="10"/, '不是 14/10 两列')
})

t('两张卡片一样高', () => {
  // 高度靠 flex 链传下去：卡片 100% → 卡片体 flex:1 → 上传区 flex:1 → 拖拽框 flex:1。
  assert.match(CODE, /\.invoice-top-row :deep\(\.el-card\) \{[^}]*height:\s*100%/, '卡片没撑满行高')
  assert.match(CODE, /\.invoice-top-row :deep\(\.el-card__body\) \{[^}]*flex:\s*1/, '卡片体没吃下多余高度')
  assert.match(CODE, /\.upload-drop :deep\(\.el-upload-dragger\) \{[^}]*flex:\s*1/, '拖拽框没吃下多余高度')
  // element 的 .el-upload 是 align-items:center，不改它拖拽框会被压扁
  assert.match(CODE, /\.upload-drop :deep\(\.el-upload\) \{[^}]*align-items:\s*stretch/, '拖拽框没撑开')
})

t('卡片多出来的高度分给行与行之间，不堆在下面', () => {
  // 卡片被拉成与上传卡等高，那多出来的高度要**均分到行距**：
  // 全堆在最后一行下面就是上留白 20px、下留白 53px，看着像表单没写完
  // （用户 2026-11-24：「重新分配一下上下左右留白区域」）。
  assert.match(CODE, /\.invoice-config-form :deep\(\.el-row\) \{[^}]*align-content:\s*space-between/,
               '行距没有均分多余高度')
  assert.match(CODE, /\.invoice-config-form :deep\(\.el-form-item\) \{[^}]*margin-bottom:\s*0/,
               '最后一行还挂着下边距')
})

console.log('== 配置卡的标签列宽度 ==')

t('label-width 88px：输入框正好 183px（用户 2026-11-25 实测要的宽度）', () => {
  // 两列各 271px（配置卡 584px − 卡内边距 40px），标签列 88px → 输入框 183px。
  // 92px 时左边那一长条（标签列）比卡片右边缘的 20px 留白宽太多，看着不协调。
  assert.match(CODE, /<el-form[^>]*:model="config"[^>]*label-width="88px"/, 'label-width 不是 88px')
})

t('框内左右内边距收到 8px：18 位税号才放得下（默认 11px 会切掉最后一字）', () => {
  assert.match(
    CODE,
    /\.invoice-config-form :deep\(\.el-input__wrapper\),\s*\n\.invoice-config-form :deep\(\.el-select__wrapper\) \{[^}]*padding-left:\s*8px[^}]*padding-right:\s*8px/,
    '内边距没收成 8px',
  )
})

console.log('== 去掉「选择文件夹」那一行 ==')
t('文件夹入口没了', () => {
  assert.doesNotMatch(CODE, /选择文件夹/, '还有「选择文件夹」')
  assert.doesNotMatch(CODE, /webkitdirectory/, '还有目录选择输入框')
  assert.doesNotMatch(CODE, /最多 300 个/, '还有「最多 300 个」的说明')
})

console.log('== 占位文案 ==')

t('税号是「请填写」', () => {
  assert.match(CODE, /v-model="config\.taxpayer_id"[^>]*placeholder="请填写"/, '税号不是「请填写」')
})

t('下拉不自己写占位（沿用 element 默认的「请选择」）', () => {
  const card = CODE.slice(CODE.indexOf('invoice-config-card'), CODE.indexOf('</el-card>', CODE.indexOf('invoice-config-card')))
  const selects = [...card.matchAll(/<el-select[^>]*>/g)].map((m) => m[0])
  assert.ok(selects.length >= 5, `只找到 ${selects.length} 个下拉`)
  for (const s of selects) {
    assert.doesNotMatch(s, /placeholder=/, `下拉自带了占位：${s}`)
  }
})

console.log('== 发票检索默认 20 条/页 ==')

t('page_size 起始值是 20', () => {
  assert.match(SEARCH, /page_size:\s*20\b/, '默认不是 20 条/页')
  assert.doesNotMatch(SEARCH, /page_size:\s*50\b/, '默认还是 50 条/页')
})

console.log(`\n${pass} passed, ${fail} failed`)
process.exit(fail ? 1 : 0)
