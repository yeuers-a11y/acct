/**
 * 明细账「只显示有发生额」（用户 2026-11-23 批注）。
 *
 *  综合明细账拉一段跨月区间时，一个父科目下面几十个子科目，每个都排满
 *  期初 + 每月合计 + 累计；其中一大半整段一笔没动 —— 一屏里成百行零。
 *
 *  两半都要钉住：
 *    1. **取景规则**（utils/ledgerRows.js）：整块空的科目收起来；有数的科目里
 *       没动过的月份也收起两行合计；**余额不为零的科目必须留**（与打印
 *       「不打印无发生额科目」同一口径，那笔余额是账上的事实）。
 *    2. **只动屏幕**：导出与打印的参数里不许带上它，取数与本地副本的键也不许变。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { onlyRowsWithMovement } from '../src/utils/ledgerRows.js'

const DETAIL = fs.readFileSync(
  new URL('../src/views/ledger/DetailLedger.vue', import.meta.url), 'utf8')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}

/** 一块科目：期初 + 若干 (合计, 累计)，月份从 2026-01 起排。 */
function block(subjectId, opening, months) {
  const rows = [{ subject_id: subjectId, kind: 'OPENING', debit: 0, credit: 0, balance: opening }]
  months.forEach(([debit, credit, balance], i) => {
    const period = `2026-${String(i + 1).padStart(2, '0')}`
    rows.push({ subject_id: subjectId, kind: 'MONTH_TOTAL', period, debit, credit, balance })
    rows.push({ subject_id: subjectId, kind: 'YTD_TOTAL', period, debit, credit, balance })
  })
  return rows
}
const kinds = (rows) => rows.map((r) => r.kind)
const ids = (rows) => [...new Set(rows.map((r) => r.subject_id))]

console.log('== 取景规则 ==')

t('整块没有发生额、余额也全为零的科目整块收起', () => {
  const rows = [
    ...block(1, 0, [[100, 0, 100]]),
    ...block(2, 0, [[0, 0, 0], [0, 0, 0]]),
  ]
  assert.deepEqual(ids(onlyRowsWithMovement(rows)), [1])
})

t('有发生额的科目留下，没动过的月份合计/累计收起', () => {
  const rows = block(1, 0, [[100, 0, 100], [0, 0, 100]])
  const got = onlyRowsWithMovement(rows)
  assert.deepEqual(kinds(got), ['OPENING', 'MONTH_TOTAL', 'YTD_TOTAL'])
  assert.equal(got[1].debit, 100)
})

t('累计行按「当月有没有发生额」收，不看它自己的累计数', () => {
  // 10 月动了、11 月没动：11 月的累计仍是 800（年初至今），但它不是当月发生额。
  const rows = [
    { subject_id: 1, kind: 'OPENING', period: '2026-09', debit: 0, credit: 0, balance: 0 },
    { subject_id: 1, kind: 'MONTH_TOTAL', period: '2026-10', debit: 100, credit: 100, balance: 0 },
    { subject_id: 1, kind: 'YTD_TOTAL', period: '2026-10', debit: 800, credit: 800, balance: 0 },
    { subject_id: 1, kind: 'MONTH_TOTAL', period: '2026-11', debit: 0, credit: 0, balance: 0 },
    { subject_id: 1, kind: 'YTD_TOTAL', period: '2026-11', debit: 800, credit: 800, balance: 0 },
  ]
  const got = onlyRowsWithMovement(rows)
  assert.deepEqual(got.map((r) => r.period + r.kind),
    ['2026-09OPENING', '2026-10MONTH_TOTAL', '2026-10YTD_TOTAL'])
})

t('无发生额但余额不为零的科目要留（那笔余额是账上的事实）', () => {
  const rows = block(1, 500, [[0, 0, 500], [0, 0, 500]])
  const got = onlyRowsWithMovement(rows)
  assert.deepEqual(kinds(got), ['OPENING'])
  assert.equal(Number(got[0].balance), 500)
})

t('凭证行永远在（有发生额才查得出来）', () => {
  const rows = [
    { subject_id: 1, kind: 'OPENING', debit: 0, credit: 0, balance: 0 },
    { subject_id: 1, kind: 'ENTRY', debit: '30.00', credit: 0, balance: 30 },
    { subject_id: 1, kind: 'MONTH_TOTAL', debit: '30.00', credit: 0, balance: 30 },
    { subject_id: 1, kind: 'YTD_TOTAL', debit: '30.00', credit: 0, balance: 30 },
  ]
  assert.deepEqual(kinds(onlyRowsWithMovement(rows)),
    ['OPENING', 'ENTRY', 'MONTH_TOTAL', 'YTD_TOTAL'])
})

t('金额是字符串也认（接口的 Decimal 序列化成字符串）', () => {
  const rows = [
    { subject_id: 1, kind: 'OPENING', debit: '0.00', credit: '0.00', balance: '0.00' },
    { subject_id: 1, kind: 'MONTH_TOTAL', debit: '0.00', credit: '0.00', balance: '0.00' },
    { subject_id: 1, kind: 'YTD_TOTAL', debit: '0.00', credit: '0.00', balance: '0.00' },
  ]
  assert.deepEqual(onlyRowsWithMovement(rows), [])
})

t('不修改原行数组', () => {
  const rows = block(1, 0, [[0, 0, 0]])
  onlyRowsWithMovement(rows)
  assert.equal(rows.length, 3)
})

console.log('== 页面接线：只动屏幕 ==')

t('开关在、默认打开、只在综合明细账跨月时出现', () => {
  assert.match(DETAIL, /label="只显示有发生额"/)
  assert.match(DETAIL, /const onlyMoved = ref\(true\)/)
  assert.match(DETAIL, /showOnlyMoved = computed\(\(\) => isComprehensive\.value && fromId\.value !== toId\.value\)/)
})

t('分页与总数按取景后的行算', () => {
  assert.match(DETAIL, /const rowsToShow = computed/)
  assert.match(DETAIL, /rowsToShow\.value\.slice/)
  assert.match(DETAIL, /totalRows = computed\(\(\) => rowsToShow\.value\.length\)/)
})

t('取数与本地副本不带它（数据是同一份）', () => {
  assert.ok(!/only_moved/.test(DETAIL), '请求参数里带上了「只显示有发生额」')
  assert.ok(!/c\.moved/.test(DETAIL), '本地副本的键里混进了「只显示有发生额」')
})

t('导出与打印参数不受影响', () => {
  const printPart = DETAIL.slice(DETAIL.indexOf('const printParams = computed'))
  assert.ok(printPart.length > 0)
  assert.ok(!/onlyMoved/.test(printPart), '打印/导出参数里带上了「只显示有发生额」')
})

console.log(fail ? `\n${fail} 条失败` : `\n全部通过（${pass} 条）`)
process.exit(fail ? 1 : 0)
