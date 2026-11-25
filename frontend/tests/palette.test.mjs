/**
 * 看板三色的护栏。
 *
 * ## 为什么要有这个测试
 *
 * 收入=红、费用=绿、利润=橙，这套色板 2026-11-24 定过一次，
 * 当时的结论只写在注释里：「两两 CVD ΔE ≥ 8、普通视觉 ΔE ≥ 15、
 * 三色对比度均 ≥ 3:1」。
 *
 * **校验脚本没进仓库**，所以那句结论没人能复核。2026-11-25 一测就发现
 * 它本身是错的：橙 #f59e0b 对白底只有 2.15:1，够不着 3:1；
 * 收入 #ef4444 与费用 #0d9488 也都只有 3.7:1 —— 而看板上的
 * 涨跌数字、净利率只有 12–14px，那是不合格的**文字**对比度。
 * 红↔橙在蓝色盲下 ΔE 也只有 6.6。
 *
 * 所以把校验做成测试：脚本在 `tools/palette_check.mjs`，
 * 这里断言「当前值仍然全过」。以后有人改色板又忘了跑校验，
 * CI 会拦下来，而不是等到有人眯着眼睛看屏幕才发现看不清。
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  checkPalette, readDashboardPalette, readDarkPalette, resolveToken, contrast, parseHex,
} from '../tools/palette_check.mjs'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const TOKENS = fs.readFileSync(path.join(HERE, '..', 'src', 'styles', 'tokens.css'), 'utf8')

test('亮色三色：对比度与色觉障碍都达标', () => {
  const { labels, hexes } = readDashboardPalette(TOKENS)
  assert.ok(hexes.every(Boolean), `tokens.css 里取不到三色：${hexes.join(' ')}`)
  const r = checkPalette(labels, hexes, '#ffffff')
  assert.deepEqual(r.failures, [], `看板三色不合格：\n  ${r.failures.join('\n  ')}`)
})

test('暗色三色：对比度与色觉障碍都达标', () => {
  const dark = readDarkPalette(TOKENS)
  assert.ok(dark, 'tokens.css 里没有暗色段')
  assert.ok(dark.hexes.every(Boolean), `暗色段里取不到三色：${dark.hexes.join(' ')}`)
  const r = checkPalette(dark.labels, dark.hexes, dark.bg || '#202836')
  assert.deepEqual(r.failures, [], `暗色三色不合格：\n  ${r.failures.join('\n  ')}`)
})

test('当文字用的那两个色，够 WCAG 的 4.5:1', () => {
  // 收入、费用在看板上是**文字**（涨跌数字、净利率，12–14px），
  // 不是图形。图形档 3:1 不够 —— 这是上一版调色板翻车的地方。
  const white = parseHex('#ffffff')
  for (const name of ['--cwq-data-income', '--cwq-data-expense']) {
    const hex = resolveToken(TOKENS, name)
    assert.ok(hex, `取不到 ${name}`)
    const ratio = contrast(parseHex(hex), white)
    assert.ok(ratio >= 4.5,
      `${name} (${hex}) 对白底只有 ${ratio.toFixed(2)}:1 —— 当文字用不够 4.5:1`)
  }
})

test('账务色不与状态色共用同一个原始色值', () => {
  /** 取令牌声明里 var() 指向的那个原始色值名。 */
  const resolvesTo = (token) => {
    const m = TOKENS.match(new RegExp(`${token}:\\s*var\\((--cwq-[\\w-]+)\\)`))
    return m ? m[1] : null
  }
  const income = resolvesTo('--cwq-data-income')
  const danger = resolvesTo('--cwq-danger')
  const expense = resolvesTo('--cwq-data-expense')
  const ok = resolvesTo('--cwq-ok')

  // 事故（2026-11-25）：收入色被指向了危险红的 --cwq-p-red-500，
  // 看板那三个已校验的 ΔE 就此作废，而构建与测试全绿 —— 没有任何东西会报错。
  assert.notEqual(income, danger,
    '收入色与危险色共用同一个原始色值 —— 改危险色会顺手改掉收入色')
  assert.notEqual(expense, ok,
    '费用色与成功色共用同一个原始色值 —— 「亏损」会被读成「通过」')
  // 利润色也不能撞上警告色：那个橙要是变成警告琥珀，
  // 「利润线」和「这行有警告」就长得一样了。
  assert.notEqual(resolvesTo('--cwq-data-profit'), resolvesTo('--cwq-warn'),
    '利润色与警告色共用同一个原始色值')
})
