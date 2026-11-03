/**
 * 明细账「子科目范围」能框到**任意一级**（用户 2026-11-03 批注）。
 *
 *   「明细账子科目只支持到2级科目，那我想查更详细的范围怎么办？
 *     要更细一些，每一级子科目都要可选，但是起始和截止要处于同一级」
 *
 * 两半都要钉住：
 *   1. **口径**（utils/subjectRange.js，线上那份源码）—— 分组按上级科目，
 *      两端必须落在同一支；
 *   2. **页面接上了它** —— 源码级断言，防止哪天又写回「只列直接下级」。
 */
import { createServer } from 'vite'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const vite = await createServer({
  root: ROOT, logLevel: 'error', server: { middlewareMode: true },
})
const { buildRangeGroups, alignRangeEnds } = await vite.ssrLoadModule('/src/utils/subjectRange.js')

const DETAIL = fs.readFileSync(
  new URL('../src/views/ledger/DetailLedger.vue', import.meta.url), 'utf8')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}

/** 一棵三层树：1101 → 110101 → 11010101/02，1101 → 110102。 */
const TREE = [
  { id: 1, code: '1101', name: '短期投资', parent_id: null },
  { id: 2, code: '110101', name: '股票', parent_id: 1 },
  { id: 3, code: '11010101', name: '甲', parent_id: 2 },
  { id: 4, code: '11010102', name: '乙', parent_id: 2 },
  { id: 5, code: '110102', name: '债券', parent_id: 1 },
]

console.log('== 分组：每一级都能选 ==')

t('下拉按上级科目分组，三级科目也在里面', () => {
  const groups = buildRangeGroups(TREE, 1)
  assert.equal(groups.length, 2, '应当有「1101」「110101」两组')
  assert.deepEqual(groups[0].items.map((s) => s.code), ['110101', '110102'])
  assert.deepEqual(groups[1].items.map((s) => s.code), ['11010101', '11010102'])
  assert.equal(groups[1].name, '股票')
})

t('组名就是上级科目的名字 —— 同名的下级也分得清', () => {
  const groups = buildRangeGroups(TREE, 1)
  assert.deepEqual(groups.map((g) => g.name), ['短期投资', '股票'])
})

t('换一个科目，分组跟着换', () => {
  const groups = buildRangeGroups(TREE, 2)
  assert.equal(groups.length, 1)
  assert.deepEqual(groups[0].items.map((s) => s.code), ['11010101', '11010102'])
})

console.log('')
console.log('== 两端必须同一支 ==')

t('跨支时另一头跟到刚动的那一支', () => {
  const groups = buildRangeGroups(TREE, 1)
  // 起始动了：从二级（110101）挪到三级（11010101）—— 截止必须跟过去
  const fixed = alignRangeEnds(TREE, groups, 3, 2, 'from')
  assert.equal(fixed.fromId, 3)
  assert.equal(fixed.toId, 3, '截止应当跟到同一支')
  // 反过来动截止也一样
  const back = alignRangeEnds(TREE, groups, 2, 3, 'to')
  assert.equal(back.fromId, 3)
  assert.equal(back.toId, 3)
})

t('同一支里倒置时另一头跟上来', () => {
  const groups = buildRangeGroups(TREE, 1)
  const fixed = alignRangeEnds(TREE, groups, 4, 3, 'from')
  assert.equal(fixed.fromId, 4)
  assert.equal(fixed.toId, 4)
})

t('同一支、正序时两端不动', () => {
  const groups = buildRangeGroups(TREE, 1)
  const fixed = alignRangeEnds(TREE, groups, 3, 4, 'from')
  assert.equal(fixed.fromId, 3)
  assert.equal(fixed.toId, 4)
})

console.log('')
console.log('== 页面接上了这份口径 ==')

t('两个下拉都按组列选项', () => {
  const groups = (DETAIL.match(/<el-option-group v-for="g in rangeGroups"/g) || []).length
  assert.equal(groups, 2, '起止两个下拉都应当用 el-option-group')
})

t('页面用的是工具里的分组与对齐', () => {
  assert.match(DETAIL, /import \{ alignRangeEnds, buildRangeGroups \} from '@\/utils\/subjectRange'/)
  assert.match(DETAIL, /buildRangeGroups\(subjects\.value, subjectId\.value\)/)
})

t('页面不再只列直接下级', () => {
  assert.ok(!/selectedSubject\.value\?\.children \|\| \[\]/.test(DETAIL),
    '还在用「直接下级」当范围选项')
})

t('起止科目仍随「综合账」一起发给后端与打印', () => {
  assert.match(DETAIL, /from_subject_id: isComprehensive\.value/)
  assert.match(DETAIL, /to_subject_id: isComprehensive\.value/)
})

await vite.close()

console.log('')
console.log(`${pass} passed, ${fail} failed`)
if (fail) process.exit(1)
