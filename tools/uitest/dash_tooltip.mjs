/**
 * 核对趋势图悬停浮层：**标签的月份**与**显示的数值**必须是同一期。
 *
 * 浮层顶头写着一个期间、下面两行是金额 —— 两者一旦错位，
 * 读出来就是「9 月的收入 23,144.59」，而那笔钱其实是 8 月的。
 *
 *   node dash_tooltip.mjs
 */
import { chromium } from 'playwright'

const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1539, height: 954 } })
await page.goto('http://127.0.0.1:5173', { waitUntil: 'networkidle' })
if (await page.locator('input[type=password]').count()) {
  await page.locator('input').nth(0).fill('admin')
  await page.locator('input').nth(1).fill('123456')
  await page.click('button:has-text("登录")')
  await page.waitForSelector('.sidebar', { timeout: 20000 })
  await page.waitForTimeout(1500)
}
await page.goto('http://127.0.0.1:5173/#/dashboard', { waitUntil: 'networkidle' })
await page.waitForTimeout(3000)

// 直接从页面已渲染的数据表取真值（数据表默认展开）
const table = await page.evaluate(() => {
  const rows = [...document.querySelectorAll('.table-card .el-table__body tr')]
  return rows.map((tr) => {
    const tds = [...tr.querySelectorAll('td')].map((td) => td.innerText.trim())
    // 列序：期间 / 收入 / 费用 / 利润
    // 期间列写成「2026年2月」，浮层里是「2026-02」——同一个期间两种写法，
    // 比的时候统一成 ISO，别让格式差异看起来像数值对不上。
    const period = tds[0].replace(/^(\d{4})年(\d{1,2})月.*$/, (_, y, m) => `${y}-${String(m).padStart(2, '0')}`)
    return { period, income: tds[1], expense: tds[2], profit: tds[3] }
  })
})

const box = await page.locator('.trend svg.plot').boundingBox()
let bad = 0
for (const frac of [0.2, 0.35, 0.5, 0.62, 0.7, 0.85, 0.95]) {
  await page.mouse.move(box.x + box.width * frac, box.y + box.height * 0.5)
  await page.waitForTimeout(250)
  const tip = await page.evaluate(() => {
    const t = document.querySelector('.trend .tip')
    if (!t) return null
    const label = t.querySelector('.tip-label')
    return {
      head: t.querySelector('.tip-head')?.textContent?.trim(),
      vals: [...t.querySelectorAll('.tip-row strong')].map((s) => s.textContent.trim()),
      // 「收入」被压成竖排时，这一个字的高度会是单行的三四倍
      labelH: Math.round(label?.getBoundingClientRect().height || 0),
      tipRight: Math.round(t.getBoundingClientRect().right),
      wrapRight: Math.round(t.parentElement.getBoundingClientRect().right),
    }
  })
  if (!tip) { console.log(`${frac}  无浮层`); continue }
  // 浮层顶头是「2026年9月」（年月汉字），数据表那侧已归成 ISO ——
  // 两边都归到 ISO 再比，别让格式差异看起来像数值对不上。
  const period = tip.head.replace(/^(\d{4})年(\d{1,2})月.*$/, (_, y, m) => `${y}-${String(m).padStart(2, '0')}`)
  const row = table.find((r) => r.period === period)
  const want = row
    ? [row.income.replace(/[,¥]/g, ''), row.expense.replace(/[,¥]/g, ''), row.profit.replace(/[,¥]/g, '')]
    : null
  const got = tip.vals.map((v) => v.replace(/[¥,]/g, ''))
  const ok = want && want[0] === got[0] && want[1] === got[1] && want[2] === got[2]
  const oneLine = tip.labelH > 0 && tip.labelH < 22
  const inside = tip.tipRight <= tip.wrapRight + 1
  if (!ok || !oneLine || !inside) bad++
  console.log(`${ok && oneLine && inside ? '✓' : '✗'} ${frac}  ${tip.head} ${got.join('/')}  `
    + `表格 ${period} ${want ? want.join('/') : '?'}  标签高=${tip.labelH} 在框内=${inside}`)
}
console.log(bad ? `\n${bad} 处对不上` : '\n悬停浮层与数据表逐期一致')
await browser.close()
process.exit(bad ? 1 : 0)
