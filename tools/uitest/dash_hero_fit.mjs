/**
 * Hero 大数字「一行装下」的验收探针。
 *
 *   node dash_hero_fit.mjs
 *
 * 前置：后端 8000、前端 5173 都在跑（本机 admin/123456）。
 *
 * 真实账套的累计利润够短，量不出缩字号那条路 —— 所以往 DOM 里塞一个
 * 十二位数的金额，再改一次视口宽度逼 ResizeObserver 重算：
 * 不塞长数字，「放不下就缩」这段代码一次都不会执行。
 */
import { chromium } from 'playwright'

const OUT = '/Volumes/KIOXIA/home/Documents/ChatGPT/财务记账系统/.shots'
const LONG = '-1,342,392,456.78'
const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1539, height: 954 } })
const sleep = (ms) => page.waitForTimeout(ms)
let fail = 0
const ok = (cond, label, extra = '') => {
  if (!cond) fail++
  console.log(`${cond ? '✓' : '✗'} ${label}${extra ? '  ' + extra : ''}`)
}

await page.goto('http://127.0.0.1:5173', { waitUntil: 'networkidle' })
if (await page.locator('input[type=password]').count()) {
  await page.locator('input').nth(0).fill('admin')
  await page.locator('input').nth(1).fill('123456')
  await page.click('button:has-text("登录")')
  await page.waitForSelector('.sidebar', { timeout: 20000 })
  await sleep(1500)
}
await page.goto('http://127.0.0.1:5173/#/dashboard', { waitUntil: 'networkidle' })
await sleep(3000)

/** 行数：Range 包住整段内容，每一行文字给一个矩形 */
const lines = (sel) => page.locator(sel).evaluate((el) => {
  const r = document.createRange()
  r.selectNodeContents(el)
  return new Set([...r.getClientRects()].map((x) => Math.round(x.top))).size
})
const box = (sel) => page.locator(sel).evaluate((el) => ({
  w: el.clientWidth,
  sw: el.scrollWidth,
  fs: parseFloat(getComputedStyle(el).fontSize),
  text: el.textContent.trim(),
}))
const shrink = async () => {   // 改视口宽度，逼 ResizeObserver 重算
  // 必须是 900：1500/1200 时卡片宽度仍是 283px（没变），ResizeObserver 不响；
  // 900 会换列，卡片 283 → 978，再回 1539 才是真正的一次「宽度变了」。
  await page.setViewportSize({ width: 900, height: 954 })
  await sleep(500)
  await page.setViewportSize({ width: 1539, height: 954 })
  await sleep(500)
}
/** 结构与组件一致：负号在 .hero-sign 里，数字是紧跟着的文本节点 */
const setHero = (txt) => page.locator('.hero-value').evaluate((el, t) => {
  el.querySelector('.hero-sign').textContent = t.startsWith('-') ? '-' : ''
  el.lastChild.textContent = t.replace(/^-/, '')
}, txt)

// ---- 真实数据 ----
const real = await box('.hero-value')
ok(real.text.length > 0, 'Hero 有金额', real.text)
ok(await lines('.hero-value') === 1, '真实金额一行')
ok(real.sw <= real.w + 1, '真实金额没溢出', `${real.sw} ≤ ${real.w}`)

// ---- 塞十二位数 ----
await setHero(LONG)
await shrink()
const big = await box('.hero-value')
ok(big.text === LONG, '已换成十二位数', big.text)
ok(big.fs < real.fs, '字号自动缩小了', `${real.fs}px → ${big.fs}px`)
ok(await lines('.hero-value') === 1, '缩完仍然一行')
ok(big.sw <= big.w + 1, '缩完没有溢出', `${big.sw} ≤ ${big.w}`)

await page.locator('.card.hero').screenshot({ path: `${OUT}/dash-hero-fit.png` })

// ---- 换回短数字，字号要弹回去（不能一次缩了就一直小）----
await setHero('-1,342.67')
await shrink()
const back = await box('.hero-value')
ok(back.fs === real.fs, '换回短数字字号弹回', `${back.fs}px`)

await browser.close()
console.log(fail ? `\n${fail} 条不过` : '\n全过')
process.exit(fail ? 1 : 0)
