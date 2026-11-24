/**
 * Hero 大数字必须**一行**显示。
 *
 * 这是金额，不是说明文字：折行后「-」孤零零留在上一行，读起来像另一个数，
 * 也容易被当成「两笔」。所以 `white-space: nowrap` 钉死一行，
 * 放不下时由 fitHero() 按宽度缩字号。
 *
 * 最容易回退的一步是有人嫌字小、把 nowrap 换回 `word-break: break-all` ——
 * 那样几位数都不会溢出，看着「更整齐」，只是会在数字中间断开。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const VIEW = fileURLToPath(
  new URL('../src/views/dashboard/DashboardView.vue', import.meta.url))
const src = fs.readFileSync(VIEW, 'utf8')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}

const block = src.match(/\.hero-value\s*\{([\s\S]*?)\}/)?.[1] ?? ''

t('hero 大数字不折行', () => {
  assert.match(block, /white-space:\s*nowrap/, '.hero-value 会折行')
  assert.doesNotMatch(block, /word-break/, 'break-all 会把金额从中间劈开')
})

t('模板上挂了 heroEl', () => {
  assert.match(src, /ref="heroEl"[^>]*class="hero-value"/, '没挂 ref 就量不到宽度')
})

t('放不下时按宽度缩字号', () => {
  assert.match(src, /el\.style\.fontSize = `\$\{Math\.floor\(HERO_FONT \* el\.clientWidth \/ need\)\}px`/,
                '没有按「可用宽 ÷ 需要宽」缩字号')
  // 换数、换卡片宽度都要重新量，否则换个月份又溢出
  assert.match(src, /watch\(heroProfit, fitHero/, '换月份换数后没重新量')
  assert.match(src, /new ResizeObserver\(fitHero\)/, '窗口/侧栏改宽度后没重新量')
})

console.log(`\n${pass} passed, ${fail} failed`)
process.exit(fail ? 1 : 0)
