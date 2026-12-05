/**
 * 税务申报比对页的展示逻辑（src/views/tax/taxdecl_view.js，**线上那份源码**）。
 *
 * 页面可以重排，但「哪一行归到哪一期、哪一组、谁在前」是读者理解差异的
 * 前提；这里用单测把属期/分组顺序与提示分类钉住，避免一次改版把顺序改乱。
 */
import { createServer } from 'vite'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const {
  formShort, periodText, isFilingNotice, splitNotices, compareSections, summarize,
  rowState, diffSign, moneyText, needsAttention, periodBadge,
} = await createServer({
  root: ROOT, logLevel: 'error', server: { middlewareMode: true }
}).then(s => s.ssrLoadModule('/src/views/tax/taxdecl_view.js'))

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}

const row = (over = {}) => ({
  group: '申报与账面', year: 2024, quarter: 1, period: '2024 年第 1 季度',
  item: '增值税申报销售额 / 账面营业收入', left_label: '申报销售额', left: '100.00',
  right_label: '账面营业收入', right: '100.00', diff: '0.00', is_diff: false,
  note: '', ...over,
})

t('属期文案：季度、年度、认不出属期', () => {
  assert.equal(periodText({ year: 2024, quarter: 2 }), '2024 年第 2 季度')
  assert.equal(periodText({ year: 2024, quarter: null }), '2024 年度')
  assert.equal(periodText({ year: 0 }), '属期不明')
})

t('表型短名', () => {
  assert.equal(formShort('VAT_SME'), '增值税')
  assert.equal(formShort('CIT_PREPAY'), '所得税预缴')
  assert.equal(formShort('CIT_ANNUAL'), '所得税年报')
  assert.equal(formShort('UNKNOWN'), '其他')
})

t('提示分两类：PDF 解析提示 vs 比对受阻', () => {
  const parse = '《增值税及附加税费申报表（小规模纳税人适用）》(2020-01-01-2020-03-31-7B4E7F20D1563847CB6817A0600669B9).pdf：「城市维护建设税本期应补（退）税额」这一行没读到金额'
  const blocker = '2021 年缺第 1、2、3、4 季度增值税申报表，年度与季度未对齐'
  assert.equal(isFilingNotice(parse), true)
  assert.equal(isFilingNotice(blocker), false)
  const parts = splitNotices([parse, blocker, parse])
  assert.equal(parts.filingCount, 2)
  assert.deepEqual(parts.blockers, [blocker])
})

t('属期新的在前；同年内年度排在四个季度之后', () => {
  const sections = compareSections([
    row({ year: 2023, quarter: 4, period: '2023 年第 4 季度' }),
    row({ year: 2024, quarter: null, period: '2024 年度' }),
    row({ year: 2024, quarter: 1 }),
    row({ year: 2024, quarter: 4, period: '2024 年第 4 季度' }),
  ])
  assert.deepEqual(sections.map(s => s.period), [
    '2024 年第 4 季度', '2024 年第 1 季度', '2024 年度', '2023 年第 4 季度',
  ])
})

t('分组按固定顺序；数据里没有的组不出现', () => {
  const sections = compareSections([
    row({ group: '表内勾稽', item: '勾稽' }),
    row({ group: '申报与账面', item: '账面' }),
    row({ group: '未知分组', item: '未知' }),
  ])
  assert.deepEqual(sections[0].groups.map(g => g.name), ['申报与账面', '表内勾稽', '未知分组'])
})

t('只看有差异：只留差额行，表头计数仍是全量', () => {
  const rows = [
    row({ is_diff: true, diff: '0.01' }),
    row({ diff: '0.00' }),
    row({ is_diff: true, diff: '-10.00', group: '税额' }),
  ]
  const all = compareSections(rows)
  assert.equal(all[0].rows.length, 3)
  assert.equal(all[0].rowCount, 3)
  assert.equal(all[0].diffCount, 2)
  const diffOnly = compareSections(rows, true)
  assert.equal(diffOnly[0].rows.length, 2)
  assert.equal(diffOnly[0].rowCount, 3)
  assert.equal(diffOnly[0].diffCount, 2)
  assert.deepEqual(diffOnly[0].groups.map(g => g.name), ['申报与账面', '税额'])
})

t('只看有差异：整期都没有差额时，这一期不出现', () => {
  const sections = compareSections([
    row({ year: 2024, quarter: 1 }),
    row({ year: 2023, quarter: 4, period: '2023 年第 4 季度', is_diff: true, diff: '1.00' }),
  ], true)
  assert.deepEqual(sections.map(s => s.period), ['2023 年第 4 季度'])
})

t('只看需核对：缺数行必须留下（is_diff=false 也不等于对上了）', () => {
  const gap = row({ left: null, diff: null, is_diff: false })
  const single = row({ group: '税额', right: null, right_label: '', diff: null, is_diff: false })
  assert.equal(needsAttention(gap), true)
  assert.equal(needsAttention(single), false)
  const sections = compareSections([gap, single], true)
  assert.equal(sections[0].rows.length, 1)
  assert.equal(sections[0].rows[0], gap)
  assert.equal(sections[0].gapCount, 1)
})

t('属期结论：差额 + 缺数并列；都没有才写无差异', () => {
  assert.equal(periodBadge({ diffCount: 3, gapCount: 2 }), '3 项差额 · 2 项缺数')
  assert.equal(periodBadge({ diffCount: 0, gapCount: 2 }), '2 项缺数')
  assert.equal(periodBadge({ diffCount: 0, gapCount: 0 }), '无差异')
})

t('行状态：差额 / 一致 / 缺数 / 单边不参与', () => {
  assert.equal(rowState(row({ is_diff: true, diff: '0.01' })), 'diff')
  assert.equal(rowState(row({ diff: '0.00' })), 'same')
  // 缺的一侧有标签 = 缺数，不能当成 0
  assert.equal(rowState(row({ left: null, left_label: '申报年报' })), 'gap')
  // 两侧都没数也是缺数，不是「一致」
  assert.equal(rowState(row({ left: null, right: null, diff: null })), 'gap')
  // 空的一侧没有标签 = 本来就只算单边（账上实缴、期末未交）
  assert.equal(rowState(row({ right: null, right_label: '' })), 'single')
})

t('差额正号：正数带 +，负号在数字里，零和空不带号', () => {
  assert.equal(diffSign('96.83'), '+')
  assert.equal(diffSign('-96.83'), '')
  assert.equal(diffSign('0.00'), '')
  assert.equal(diffSign(null), '')
})

t('金额文案：补两位小数、千分位、缺数给破折号', () => {
  assert.equal(moneyText('0'), '0.00')
  assert.equal(moneyText('1234.5'), '1,234.50')
  assert.equal(moneyText('-9882.85'), '-9,882.85')
  // 三位精度不截断：账上真有三位的，原样露出
  assert.equal(moneyText('1234.567'), '1,234.567')
  assert.equal(moneyText(null), '—')
  assert.equal(moneyText(''), '—')
  assert.equal(moneyText('——'), '——')
})

t('结论条计数：项数、差异数、属期数、档案数、最近上传', () => {
  const summary = summarize({
    rows: [
      row(),
      row({ period: '2024 年度', quarter: null }),
      row({ period: '2024 年度', quarter: null, left: null, diff: null }),
      row({ group: '税额', period: '2024 年度', quarter: null, right: null, right_label: '', diff: null }),
    ],
    diff_count: 1,
  }, [
    { uploaded_at: '2024-05-01T00:00:00+00:00' },
    { uploaded_at: '2026-12-05T05:19:29+00:00' },
  ])
  assert.equal(summary.rowCount, 4)
  assert.equal(summary.diffCount, 1)
  assert.equal(summary.gapCount, 1)
  assert.equal(summary.singleCount, 1)
  assert.equal(summary.periodCount, 2)
  assert.equal(summary.declarationCount, 2)
  assert.equal(summary.latestUploaded, '2026-12-05T05:19:29+00:00')
})

console.log(`\n${pass} 通过，${fail} 失败`)
// vite 的 dev server 不关，进程不会自己退出 —— 与仓库其它前端用例同一写法。
process.exit(fail ? 1 : 0)
