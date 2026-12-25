/**
 * 报表可视化公式设计器与新增设计能力的单元测试。
 *
 * 重点守住三件事：
 *   1. 内置资产负债表 / 利润表里最常见的多科目加减、带 {{年初}} 期间、
 *      非连续多格加减，必须被可视化模式双向识别，不退化到高级文本框；
 *   2. 画布引用高亮提取与本地口径/语法预检与后端规则同口径；
 *   3. 空白表结构入口、双栏样式编辑、未保存离页保护及新建/复制弹窗接线完整。
 */
import { createServer } from 'vite'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const server = await createServer({ root: ROOT, logLevel: 'error', server: { middlewareMode: true } })
const fb = await server.ssrLoadModule('/src/utils/reportFormulaBuilder.js')

const VIEW_SRC = fs.readFileSync(new URL('../src/views/report/ReportView.vue', import.meta.url), 'utf8')
const LIST_SRC = fs.readFileSync(new URL('../src/views/report/ReportList.vue', import.meta.url), 'utf8')
const DIALOG_SRC = fs.readFileSync(new URL('../src/components/ReportTemplateDialog.vue', import.meta.url), 'utf8')

let pass = 0
let fail = 0
const t = async (name, fn) => {
  try {
    await fn()
    console.log('  OK   ' + name)
    pass++
  } catch (e) {
    console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0])
    fail++
  }
}

console.log('== 可视化公式双向解析 ==')

await t('多科目加减（货币资金 / 无形资产减项）识别为 subject 模式并无损回拼', () => {
  const liquid = '科目("1001","期末余额",{{本期}})+科目("1002","期末余额",{{本期}})+科目("1012","期末余额",{{本期}})'
  const parsed = fb.parseFormulaToBuilder(liquid, 'BALANCE_CLOSING')
  assert.equal(parsed.mode, 'subject')
  assert.equal(parsed.state.subjectItems.length, 3)
  assert.deepEqual(parsed.state.subjectItems.map((i) => i.code), ['1001', '1002', '1012'])
  assert.equal(
    fb.buildFormulaFromState(parsed.mode, parsed.state),
    '("1001","期末余额")+("1002","期末余额")+("1012","期末余额")',
  )

  const intangible = '科目("1701","期末余额",{{本期}})-科目("1702","期末余额",{{本期}})'
  const p2 = fb.parseFormulaToBuilder(intangible, 'BALANCE_CLOSING')
  assert.equal(p2.mode, 'subject')
  assert.deepEqual(p2.state.subjectItems.map((i) => [i.sign, i.code]), [['+', '1701'], ['-', '1702']])
  assert.equal(
    fb.buildFormulaFromState(p2.mode, p2.state),
    '("1701","期末余额")-("1702","期末余额")',
  )
})

await t('资产负债表年初余额（带 {{年初}} 期间）识别为 subject 模式并保留无引号占位符', () => {
  const opening = '科目("3103","期初余额",{{年初}})+科目("310415","期初余额",{{年初}})'
  const parsed = fb.parseFormulaToBuilder(opening, 'BALANCE_OPENING')
  assert.equal(parsed.mode, 'subject')
  assert.deepEqual(parsed.state.subjectItems, [
    { sign: '+', code: '3103', measure: '期初余额', period: '{{年初}}' },
    { sign: '+', code: '310415', measure: '期初余额', period: '{{年初}}' },
  ])
  assert.equal(
    fb.buildFormulaFromState(parsed.mode, parsed.state),
    '("3103","期初余额",{{年初}})+("310415","期初余额",{{年初}})',
  )
})

await t('含自定义年份期间的公式留在高级模式，绝不悄悄改成 {{本期}}', () => {
  const custom = '科目("1001","期末余额","2025-12")'
  const parsed = fb.parseFormulaToBuilder(custom, 'FORMULA')
  assert.equal(parsed.mode, 'advanced')
  assert.equal(parsed.state.advancedFormula, custom)
})

await t('空单元格按所在列口径自动预填取数项目和期间', () => {
  const openEmpty = fb.parseFormulaToBuilder('', 'BALANCE_OPENING')
  assert.equal(openEmpty.mode, 'subject')
  assert.equal(openEmpty.state.subjectItems[0].measure, '期初余额')
  assert.equal(openEmpty.state.subjectItems[0].period, '{{年初}}')

  const ytdEmpty = fb.parseFormulaToBuilder('', 'YTD_AMOUNT')
  assert.equal(ytdEmpty.state.subjectItems[0].measure, '本年累计')
  assert.equal(ytdEmpty.state.subjectItems[0].period, '{{本期}}')
})

await t('多格加减链（流动资产合计 / 营业利润）与两格乘除均走 cells 模式', () => {
  const opProfit = 'B1-B2-B3-B4-B5-B6+B7'
  const parsed = fb.parseFormulaToBuilder(opProfit, 'PERIOD_AMOUNT')
  assert.equal(parsed.mode, 'cells')
  assert.equal(parsed.state.cellsSubMode, 'addsub')
  assert.equal(parsed.state.cellItems.length, 7)
  assert.equal(fb.buildFormulaFromState(parsed.mode, parsed.state), opProfit)

  const mul = 'C10*D10'
  const pm = fb.parseFormulaToBuilder(mul, 'FORMULA')
  assert.equal(pm.mode, 'cells')
  assert.equal(pm.state.cellsSubMode, 'muldiv')
  assert.equal(fb.buildFormulaFromState(pm.mode, pm.state), mul)
})

await t('区域合计与条件判断双向解析正确', () => {
  const s = fb.parseFormulaToBuilder('SUM($C$2:$C$15)')
  assert.equal(s.mode, 'sum')
  assert.equal(fb.buildFormulaFromState(s.mode, s.state), '合计($C$2:$C$15)')

  const cond = fb.parseFormulaToBuilder('IF(C20>=0,C20,0)')
  assert.equal(cond.mode, 'condition')
  assert.equal(fb.buildFormulaFromState(cond.mode, cond.state), 'IF(C20>=0,C20,0)')
})

console.log('== 引用提取、摘要与口径预检 ==')

await t('extractReferencedAddrs 展开区域、归一化 $ 且忽略字符串字面量', () => {
  const refs = fb.extractReferencedAddrs('合计($C$2:$C$4)+G10+("A1","期末余额")')
  assert.deepEqual(refs.sort(), ['C2', 'C3', 'C4', 'G10'])
})

await t('describeFormula 输出人类可读的科目名与项目名解释', () => {
  const subjectMap = new Map([
    ['1001', { code: '1001', name: '库存现金' }],
    ['1002', { code: '1002', name: '银行存款' }],
  ])
  const text = fb.describeFormula('("1001","期初余额",{{年初}})+("1002","期初余额",{{年初}})', { subjectMap })
  assert.match(text, /1001 库存现金（期初余额·年初）/)
  assert.match(text, /1002 银行存款（期初余额·年初）/)
})

await t('checkFormulaIssues 检出语法未闭合与列口径冲突，且放行借方累计与 FORMULA 列', () => {
  const badSyntax = fb.checkFormulaIssues('合计(C2:C10', 'FORMULA')
  assert.ok(badSyntax.some((i) => i.level === 'error' && /括号/.test(i.text)))

  const badQuote = fb.checkFormulaIssues('("1001,"期末余额")', 'FORMULA')
  assert.ok(badQuote.some((i) => i.level === 'error' && /引号/.test(i.text)))

  const conflict = fb.checkFormulaIssues('("1001","期末余额")', 'YTD_AMOUNT')
  assert.ok(conflict.some((i) => i.level === 'warning' && /本年累计/.test(i.text)))

  // 借方累计不属于任何固定列口径，与后端 evaluate.py::KNOWN_MEASURES 一致不误报
  assert.deepEqual(fb.checkFormulaIssues('("1001","借方累计")', 'YTD_AMOUNT'), [])
  assert.deepEqual(fb.checkFormulaIssues('("1001","期末余额")', 'FORMULA'), [])
})

console.log('== 页面接线与守卫 ==')

await t('空白表与表头：第 1 列不暴露越界左侧插列，末尾提供加列与空白引导', () => {
  assert.match(VIEW_SRC, /v-if="c\.col_no > 1"[\s\S]{0,120}insertCol\(c\.col_no\)/)
  assert.match(VIEW_SRC, /insertCol\(lastColNo \+ 1\)/)
  assert.match(VIEW_SRC, /empty-canvas-guide/)
})

await t('未保存公式受退出设计、切表、离页与关闭标签页保护', () => {
  assert.match(VIEW_SRC, /function confirmDiscardUnsaved\(/)
  assert.match(VIEW_SRC, /onBeforeRouteLeave\(/)
  assert.match(VIEW_SRC, /window\.addEventListener\('beforeunload', onBeforeUnload\)/)
  assert.match(VIEW_SRC, /window\.removeEventListener\('beforeunload', onBeforeUnload\)/)
})

await t('新建与复制报表弹窗已接入列表页与报表详情页，并带账套切换守卫', () => {
  assert.match(LIST_SRC, /ReportTemplateDialog/)
  assert.match(LIST_SRC, /openCreateDialog/)
  assert.match(LIST_SRC, /openCopyDialog/)
  assert.match(VIEW_SRC, /ReportTemplateDialog/)
  assert.match(DIALOG_SRC, /store\.bookId !== bookId/)
  assert.match(DIALOG_SRC, /api\.createTemplate/)
  assert.match(DIALOG_SRC, /api\.copyTemplate/)
})

console.log(`\n通过 ${pass} / 失败 ${fail}`)
await server.close()
process.exit(fail === 0 ? 0 : 1)
