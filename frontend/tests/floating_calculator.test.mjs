/**
 * 可拖动财会计算器（FloatingCalculator）与纯运算/定位工具函数测试。
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  applyCalcInput,
  applyHistoryValue,
  clampCalcPosition,
  computeDecimal,
  createCalcState,
  defaultCalcPosition,
  formatCalcDisplay,
  toChineseAmount,
} from '../src/utils/wingsCalc.js'

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const read = (p) => fs.readFileSync(path.resolve(ROOT, p), 'utf8')

function runKeys(tokens) {
  let s = createCalcState()
  for (const t of tokens) {
    s = applyCalcInput(s, t)
  }
  return s
}

test('computeDecimal 与计算器状态机：高精度十进制四则运算', () => {
  assert.equal(computeDecimal('0.1', '+', '0.2').value, '0.3')
  assert.equal(computeDecimal('19.99', '*', '3').value, '59.97')
  assert.equal(computeDecimal('100.1', '-', '0.1').value, '100')
  assert.equal(computeDecimal('10', '/', '3').value, '3.333333')
  assert.equal(computeDecimal('1', '/', '8').value, '0.125')

  const divZero = computeDecimal('50', '/', '0')
  assert.equal(divZero.ok, false)
  assert.equal(divZero.error, '除数不能为 0')

  const chained = runKeys(['1', '0', '+', '5', '+', '3', '='])
  assert.equal(chained.display, '18')
  assert.equal(chained.history.length, 1)
  assert.equal(chained.history[0].result, '18')

  const pctAdd = runKeys(['2', '0', '0', '+', '1', '0', 'PERCENT', '='])
  assert.equal(pctAdd.display, '220')
  const pctSolo = runKeys(['5', '0', 'PERCENT'])
  assert.equal(pctSolo.display, '0.5')

  const neg = runKeys(['1', '2', 'NEGATE', 'BACKSPACE'])
  assert.equal(neg.display, '-1')
  const backToZero = applyCalcInput(neg, 'BACKSPACE')
  assert.equal(backToZero.display, '0')
  assert.equal(backToZero.overwrite, true)

  let s = createCalcState()
  for (let i = 1; i <= 7; i++) {
    s = applyCalcInput(s, String(i))
    s = applyCalcInput(s, '+')
    s = applyCalcInput(s, '1')
    s = applyCalcInput(s, '=')
  }
  assert.equal(s.history.length, 5)
  assert.equal(s.history[0].result, '8')
  const reused = applyHistoryValue(s, s.history[2].result)
  assert.equal(reused.display, '6')

  // 点运算符后主屏清空等待第二个数，不重复显示第一个操作数
  const afterOp = runKeys(['1', '6', '3', '0', '/'])
  assert.equal(afterOp.display, '')
  assert.equal(afterOp.expression, '1,630 ÷')
  assert.equal(afterOp.accumulator, '1630')

  // 刚点完运算符直接按 = 不触发 1630 / 1630
  const eqAfterOp = applyCalcInput(afterOp, '=')
  assert.equal(eqAfterOp.display, '')
  assert.equal(eqAfterOp.history.length, 0)

  // 刚点完运算符可以切换运算符：1630 / -> * 2 = 3260
  const switchedOp = runKeys(['1', '6', '3', '0', '/', '*', '2', '='])
  assert.equal(switchedOp.display, '3260')
  assert.equal(switchedOp.expression, '1,630 × 2 =')

  // 刚点完运算符按退格：撤销运算符并恢复原数
  const undoOp = applyCalcInput(afterOp, 'BACKSPACE')
  assert.equal(undoOp.display, '1630')
  assert.equal(undoOp.pendingOp, null)
  assert.equal(undoOp.expression, '')

  // 历史记录可作为第二个操作数直接回填
  const waitSecond = runKeys(['1', '0', '0', '+'])
  const filledSecond = applyHistoryValue(waitSecond, '50')
  const computed = applyCalcInput(filledSecond, '=')
  assert.equal(computed.display, '150')
})

test('computeDecimal 在高精度左操作数下仍按完整商四舍五入', () => {
  assert.equal(computeDecimal('0.000000500', '/', '1').value, '0.000001')
  assert.equal(computeDecimal('0.000001500', '/', '1').value, '0.000002')
  assert.equal(computeDecimal('-0.000000500', '/', '1').value, '-0.000001')
})

test('formatCalcDisplay：千分位与小数输入态保留', () => {
  assert.equal(formatCalcDisplay(''), '')
  assert.equal(formatCalcDisplay('0'), '0')
  assert.equal(formatCalcDisplay('1234567.89'), '1,234,567.89')
  assert.equal(formatCalcDisplay('-9876.50'), '-9,876.50')
  assert.equal(formatCalcDisplay('1234.'), '1,234.')
})

test('算出即自动复制：状态机标出「这一步新算出了什么」', () => {
  // '=' 得出的结果带在 lastResult 上
  const eq = runKeys(['1', '8', '+', '2', '='])
  assert.equal(eq.display, '20')
  assert.equal(eq.lastResult, '20')

  // lastResult 只在「产生结果的那一帧」存在：下一个按键就被清掉
  const after = applyCalcInput(eq, '3')
  assert.equal(after.lastResult, '')

  // 连算中途算出的结果也算（1630 ÷ 2 → 815）
  const chained = runKeys(['1', '6', '3', '0', '/', '2', '+'])
  assert.equal(chained.lastResult, '815')
  assert.equal(chained.accumulator, '815')

  // 百分比也是算出来的结果
  const pct = runKeys(['5', '0', 'PERCENT'])
  assert.equal(pct.lastResult, '0.5')

  // 算不出来的那一步不给结果（也就不会去复制一个错数）
  const bad = runKeys(['5', '0', '/', '0', '='])
  assert.equal(bad.error, '除数不能为 0')
  assert.equal(bad.lastResult, '')

  // 清零把结果标记一并清掉
  const cleared = applyCalcInput(eq, 'C')
  assert.equal(cleared.lastResult, '')
})

test('toChineseAmount：标准人民币大写转换与边界检查', () => {
  assert.equal(toChineseAmount('0'), '零元整')
  assert.equal(toChineseAmount('100'), '壹佰元整')
  assert.equal(toChineseAmount('1005.08'), '壹仟零伍元零角捌分')
  assert.equal(toChineseAmount('1234.5'), '壹仟贰佰叁拾肆元伍角整')
  assert.equal(toChineseAmount('-50.25'), '负伍拾元贰角伍分')
  assert.equal(toChineseAmount('100000000'), '壹亿元整')
  assert.equal(toChineseAmount('101000000'), '壹亿零壹佰万元整')
  assert.equal(toChineseAmount('100005000'), '壹亿零伍仟元整')
  assert.equal(toChineseAmount('0.08'), '零元零角捌分')
  assert.equal(toChineseAmount('1000000000000'), '')
  assert.equal(toChineseAmount('abc'), '')
})

test('clampCalcPosition 与 defaultCalcPosition：拖动不越界且默认贴近主界面右上外侧', () => {
  // 越过左上角与右下角时收敛到安全边距内
  assert.deepEqual(clampCalcPosition(-50, -20, 264, 380, 1600, 900, 8), { x: 8, y: 8 })
  assert.deepEqual(clampCalcPosition(2000, 1200, 264, 380, 1600, 900, 8), { x: 1328, y: 512 })
  assert.deepEqual(clampCalcPosition(120.4, 240.6, 264, 380, 1600, 900, 8), { x: 120, y: 241 })

  // 默认紧邻居中 1280px 主壳层右上外侧（top: 68, 距右边缘 12px）
  assert.deepEqual(defaultCalcPosition(264, 380, 1920, 1080, 12), { x: 1612, y: 68 })
  assert.deepEqual(defaultCalcPosition(264, 380, 2560, 1440, 12), { x: 1932, y: 68 })
  assert.deepEqual(defaultCalcPosition(264, 380, 1603, 992, 12), { x: 1327, y: 68 })
  // 视口极小时仍收敛到 margin
  assert.deepEqual(defaultCalcPosition(264, 380, 200, 300, 8), { x: 8, y: 8 })
})

test('结构护栏：仅保留可拖动计算器，移除其余小工具且不污染打印与全局键盘', () => {
  const layout = read('src/layouts/MainLayout.vue')
  const calcCmp = read('src/components/FloatingCalculator.vue')

  assert.match(layout, /import FloatingCalculator from '@\/components\/FloatingCalculator\.vue'/)
  assert.match(layout, /<FloatingCalculator\s*\/>/)
  assert.doesNotMatch(layout, /WideWings/)

  assert.match(calcCmp, /class="cwq-calc-host no-print"/)
  assert.match(calcCmp, /@pointerdown="onDragStart"/)
  assert.match(calcCmp, /@keydown="onCalcKeydown"/)
  assert.match(calcCmp, /@media \(prefers-reduced-motion: reduce\)/)
  assert.doesNotMatch(calcCmp, /window\.addEventListener\(\s*['"]keydown['"]/)
  assert.doesNotMatch(calcCmp, /每日财会签|专注计时|随手便签/)
})

test('结构护栏：算出即自动复制，不再保留手动「复制」按钮与开关', () => {
  const calcCmp = read('src/components/FloatingCalculator.vue')

  // 自动复制：结果一出来就写剪贴板
  assert.match(calcCmp, /next\.lastResult/)
  assert.match(calcCmp, /copyText\(next\.lastResult, 'num'\)/)

  // 手动「复制」按钮已经去掉（自动复制之后它就是多余的）
  assert.doesNotMatch(calcCmp, /copyCalcValue/)
  assert.doesNotMatch(calcCmp, />复制</)

  // 自动复制没有开关：常开，不给「关掉」这条路
  assert.doesNotMatch(calcCmp, /autoCopy/)
  assert.doesNotMatch(calcCmp, /算出后自动复制/)

  // 标题就是「计算器」
  assert.match(calcCmp, /<span class="cwq-calc-title">计算器<\/span>/)
  assert.doesNotMatch(calcCmp, /财会计算器/)
})
