/**
 * 连续添加科目（用户 2026-11-08 批注）：
 * 「有时候要连续添加科目，所以点击确定之后要自动顺位到下一个编码，等待我继续添加」。
 *
 * 三件事各钉一处：
 *  ① **接号算法**（utils/subjectCode.js）—— 从真源码里跑，跟页面用的是同一份。
 *  ② **弹窗行为**（SubjectFormDialog.vue）—— 连续模式保存后不关窗、顺位、清名称。
 *  ③ **科目表页接上了这个模式**（SubjectTree.vue），并且保存后重载树。
 *
 * 凭证页**不能**开这个模式：那边建完一个科目就该选中它、关窗。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const DIALOG = fs.readFileSync(
  new URL('../src/components/SubjectFormDialog.vue', import.meta.url), 'utf8')
const TREE_PAGE = fs.readFileSync(
  new URL('../src/views/subject/SubjectTree.vue', import.meta.url), 'utf8')
const VOUCHER_PAGE = fs.readFileSync(
  new URL('../src/views/voucher/VoucherEdit.vue', import.meta.url), 'utf8')

// 真的那份 utils —— 测的是页面上真在用的那段代码，不是抄一份等价物
const { createServer } = await import('vite')
const vite = await createServer({
  root: ROOT, logLevel: 'error', server: { middlewareMode: true }
})
const { nextSiblingCode } = await vite.ssrLoadModule('/src/utils/subjectCode.js')
await vite.close()

let pass = 0, fail = 0
const tests = []
const t = (name, fn) => tests.push([name, fn])

const parent1101 = { id: 2, code: '1101', name: '短期投资', level: 2 }

console.log('== 一、接号：同级最大的那个号加一 ==')

t('1101 底下建了 110111 → 下一个是 110112', () => {
  assert.equal(
    nextSiblingCode(parent1101, [{ code: '110110' }, { code: '110111' }], '110111'),
    '110112')
})

t('跳号建的也不撞号（建了 110105，110110 还在）', () => {
  assert.equal(
    nextSiblingCode(parent1101, [{ code: '110110' }, { code: '110111' }], '110105'),
    '110112',
    '按「刚建好的 + 1」会接成 110106 —— 那一号可能早就有了')
})

t('一级科目也接得上（1001 → 1002）', () => {
  assert.equal(nextSiblingCode(null, [{ code: '1001' }], '1001'), '1002')
  assert.equal(nextSiblingCode(null, [{ code: '1001' }, { code: '1002' }], '1002'), '1003',
    '1002 还在，下一个空号是 1003')
})

t('末段排满了就接不了（110199 → 110200 越了位）', () => {
  assert.equal(nextSiblingCode(parent1101, [{ code: '110199' }], '110199'), '',
    '越位的号接上去会被服务端拒 —— 接不了就该让人自己敲')
})

t('编码不是数字（人自己敲的怪号）接不了', () => {
  assert.equal(nextSiblingCode(parent1101, [{ code: '110110' }], 'abc'), '')
})

console.log('')
console.log('== 二、弹窗：连续模式保存后不关窗 ==')

t('弹窗有「连续添加」这个开关，默认关着', () => {
  assert.match(DIALOG, /continuous:\s*\{\s*type:\s*Boolean,\s*default:\s*false\s*\}/,
    '弹窗没有 continuous 开关 —— 凭证页会被连着建')
})

t('关窗只发生在「不是连续模式」那一支里', () => {
  const hits = DIALOG.match(/visible\.value = false/g) || []
  assert.equal(hits.length, 1, '关窗的动作不止一处 —— 有一处漏在连续模式之外了')
  assert.match(DIALOG, /if \(!props\.continuous\) \{\s*visible\.value = false/,
    '连续模式也会关窗 —— 人接不上着建下一个')
})

t('保存后编码顺位到下一个、名称清空', () => {
  assert.match(DIALOG, /form\.code = nextSiblingCode\(/, '没有按新号接下一个编码')
  assert.match(DIALOG, /form\.name = ''/, '名称没清空 —— 下一次建的是上一个的名字')
})

t('接上了就把光标放回名称格，等着人接着敲', () => {
  assert.match(DIALOG, /form\.code \? nameInputEl\.value : codeInputEl\.value/, 
    '保存后没把光标放回该填的格子')
})

console.log('')
console.log('== 三、科目表页开着连续模式，凭证页不开 ==')

t('科目表页传了 continuous，且保存后重载树', () => {
  const tag = TREE_PAGE.match(/<SubjectFormDialog[^>]*>/)?.[0] || ''
  assert.match(tag, /\bcontinuous\b/, '科目表页没开连续添加 —— 一次只能建一个')
  // 保存后走 onSubjectsChanged（作废本地副本 + 通知别的页面 + 重载树）——
  // 它内部会调 load()，效果与直接 @saved="load" 一样，另多两件事。
  assert.match(tag, /@saved="onSubjectsChanged\(\)"/, '保存后不重载树 —— 新科目不出现在表里，接号也接不上')
  const fn = TREE_PAGE.match(/async function onSubjectsChanged\([^)]*\)[\s\S]*?\n}/)?.[0] || ''
  assert.match(fn, /await load\(\)/, 'onSubjectsChanged 里没有重载树')
})

t('凭证页没开连续模式（那边建完就该选中它、关窗）', () => {
  const tag = VOUCHER_PAGE.match(/<SubjectFormDialog[^>]*>/)?.[0] || ''
  assert.ok(tag, '凭证页找不到新增科目弹窗')
  assert.ok(!/\bcontinuous\b/.test(tag), '凭证页也开了连续添加 —— 建完不关窗，凭证没法接着录')
})

for (const [name, fn] of tests) {
  try {
    fn()
    pass += 1
    console.log(`  OK   ${name}`)
  } catch (e) {
    fail += 1
    console.log(`  FAIL ${name}`)
    console.log(`       ${e.message}`)
  }
}
console.log(`\n通过 ${pass} / 失败 ${fail}`)
if (fail) process.exitCode = 1
