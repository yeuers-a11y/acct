/**
 * 工作台页的验收探针：截图 + 关键断言。
 *
 *   node dash_verify.mjs
 *
 * 前置：后端 8000、前端 5173 都在跑（本机 admin/123456）。
 * 输出截图到 .shots/dash-*.png。
 */
import { chromium } from 'playwright'

const OUT = '/Volumes/KIOXIA/home/Documents/ChatGPT/财务记账系统/.shots'
const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1539, height: 954 } })
const errs = []
page.on('pageerror', (e) => errs.push('pageerror: ' + e.message))
page.on('console', (m) => { if (m.type() === 'error') errs.push('console: ' + m.text()) })
const sleep = (ms) => page.waitForTimeout(ms)
const RED = 'rgb(239, 68, 68)'      // #ef4444 收入
const GREEN = 'rgb(13, 148, 136)'    // #0d9488 费用
const ORANGE = 'rgb(245, 158, 11)'   // #f59e0b 利润 / 资产负债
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

// ---- 结构 ----
ok((await page.locator('.page-head').count()) === 0, '页头整行已去掉')
ok((await page.locator('.kpi').count()) === 4, 'KPI 四张卡')
const kpiVals = await page.locator('.kpi-value').allInnerTexts()
ok(kpiVals.every((v) => /^\d{1,3}(,\d{3})*\.\d{2}$/.test(v.trim()) || v.trim() === '—'),
  'KPI 主值是完整金额（不用「万」）；没有凭证的期间是「—」', kpiVals.join(' / '))
const subs = await page.locator('.kpi-sub').allInnerTexts()
ok(subs.slice(0, 2).every((s) => s.includes('同比')), '两张累计卡都带同比',
  subs.slice(0, 2).map((s) => s.replace(/\n/g, ' ')).join(' / '))
const heroRow = (await page.locator('.hero-row').innerText()).replace(/\n/g, ' ')
ok(/由亏转盈|由盈转亏|亏损|%/.test(heroRow), 'Hero 同比行', heroRow)
ok((await page.locator('.trend path.line').count()) === 3, '趋势图三条线（收入/费用/利润）')

// ---- 利润：带真实符号（亏损是负号）+ 红绿表盈亏 ----
const profitCells = await page.evaluate(() => [...document.querySelectorAll('.table-card .el-table__body tr')]
  .map((tr) => {
    const tds = [...tr.querySelectorAll('td')]
    const cell = tds[3]?.querySelector('span.money')
    return { text: tds[3]?.innerText.trim() || '', color: cell ? getComputedStyle(cell).color : '' }
  })
  .filter((c) => c.text && c.text !== '—'))
const losses = profitCells.filter((c) => c.color === GREEN)
const gains = profitCells.filter((c) => c.color === RED)
ok(losses.every((c) => c.text.includes('-')), '亏损的利润带负号',
  losses.map((c) => c.text).join(' ') || '本册无亏损期')
ok(gains.every((c) => !c.text.includes('-')), '盈利的利润不带负号',
  gains.map((c) => c.text).join(' '))
ok(losses.length > 0 && gains.length > 0, '红绿两种盈亏都出现',
  `亏 ${losses.length} 期 / 盈 ${gains.length} 期`)
const hero = await page.evaluate(() => {
  const el = document.querySelector('.hero-value')
  return { text: el?.innerText.trim() || '', cls: el?.className || '' }
})
const heroLoss = hero.cls.includes('loss')
ok(heroLoss === hero.text.includes('-'), 'Hero 累计利润的负号跟着盈亏走',
  `${hero.text} [${hero.cls}]`)
const margin = await page.evaluate(() => {
  const el = document.querySelector('.hero-margin strong')
  return { text: el?.innerText.trim() || '', color: el ? getComputedStyle(el).color : '' }
})
ok(/^-?\d/.test(margin.text), '净利率带符号', margin.text)
ok(margin.color === RED || margin.color === GREEN || margin.color === 'rgb(24, 34, 48)',
  '净利率的盈亏色不被墨色压掉', margin.color)
ok((await page.locator('.nets path.bar').count()) > 0, '净额柱已渲染')
ok((await page.locator('.row').count()) > 0, '构成列表有行')
const bal = await page.locator('.bal-check').innerText()
ok(bal.includes('资产'), '资产负债自检', bal.trim())
await page.screenshot({ path: OUT + '/dash-final.png', fullPage: true })

// ---- 红涨绿跌 ----
const colors = await page.evaluate(() => [...document.querySelectorAll('.delta')].map((el) => ({
  text: el.textContent.trim(), color: getComputedStyle(el).color,
})))
for (const c of colors) {
  const up = /^\+\d/.test(c.text)
  const down = /^-\d/.test(c.text)
  if (!up && !down) continue
  ok(c.color === (up ? RED : GREEN), `红涨绿跌 ${c.text}`, c.color)
}

// ---- 配色：收入红、费用绿、资产负债橙 ----
const strokes = await page.evaluate(() => [...document.querySelectorAll('.trend path.line')]
  .map((p) => getComputedStyle(p).stroke))
ok(strokes.includes(RED) && strokes.includes(GREEN) && strokes.includes(ORANGE),
  '趋势线：收入红、费用青绿、利润橙', strokes.join(' '))
const barFills = await page.evaluate(() => [...document.querySelectorAll('.nets path.bar')]
  .map((p) => getComputedStyle(p).fill))
ok(barFills.length > 0 && barFills.every((f) => f === RED || f === GREEN),
  '净额柱：正红负绿', [...new Set(barFills)].join(' '))
const comp = await page.evaluate(() => {
  const card = (t) => [...document.querySelectorAll('.card')]
    .find((c) => c.querySelector('.title')?.textContent.trim() === t)
  const fills = (t) => [...(card(t)?.querySelectorAll('.track .fill') || [])]
    .map((e) => getComputedStyle(e).backgroundColor)
  return {
    income: fills('收入构成'),
    expense: fills('费用构成'),
    balance: [...document.querySelectorAll('.bal-fill')].map((e) => getComputedStyle(e).backgroundColor),
  }
})
// 「其他（N 项）」的尾巴按约定是灰的，不算系列色
const TAIL = 'rgb(201, 210, 222)'
ok(comp.income.length > 0 && comp.income.every((f) => f === RED || f === TAIL), '收入构成条：红', [...new Set(comp.income)].join(' '))
ok(comp.expense.length > 0 && comp.expense.every((f) => f === GREEN || f === TAIL), '费用构成条：绿', [...new Set(comp.expense)].join(' '))
ok(comp.balance.length > 0 && comp.balance.every((f) => f === ORANGE), '资产负债条：橙', [...new Set(comp.balance)].join(' '))

// ---- 构成最多 6 项 + 其他（合计不超过 7 行）----
const compRows = await page.evaluate(() => {
  const card = (t) => [...document.querySelectorAll('.card')]
    .find((c) => c.querySelector('.title')?.textContent.trim() === t)
  const rows = (t) => card(t)?.querySelectorAll('.list .row').length || 0
  const other = (t) => [...(card(t)?.querySelectorAll('.list .row') || [])]
    .filter((r) => r.querySelector('.name')?.textContent.trim().startsWith('其他（')).length
  return { income: rows('收入构成'), expense: rows('费用构成'), expenseOther: other('费用构成') }
})
ok(compRows.income <= 7 && compRows.expense <= 7, '构成最多 7 行（6 项 + 其他）',
  `收入 ${compRows.income} 行 / 费用 ${compRows.expense} 行`)
ok(compRows.expenseOther === 1, '超出的科目并成一条「其他（N 项）」', String(compRows.expenseOther))

// ---- 迷你柱：浮层是自绘的（原生 <title> 要悬停半秒才冒出来）----
ok((await page.locator('.hero-spark svg title').count()) === 0, '迷你柱不用原生 title 浮层')
const sparkBox = await page.locator('.hero-spark .spark').boundingBox()
await page.mouse.move(sparkBox.x + 4, sparkBox.y + sparkBox.height / 2)
await sleep(120)
const sparkTip = await page.locator('.hero-spark .tip').innerText().catch(() => '')
ok(/20\d\d 年/.test(sparkTip) && /,/.test(sparkTip), '迷你柱悬停立刻出浮层', sparkTip.replace(/\n/g, ' '))
await page.mouse.move(0, 0)
await sleep(200)
ok((await page.locator('.hero-spark .tip').count()) === 0, '移开浮层消失')
// 说明行要**写出比的是哪几个月**：各年截到同一个有数的月份，
// 光写「年度利润」会让人以为本年也是整年。
ok(/各年 \d+-\d+ 月利润/.test(await page.locator('.spark-caption').innerText()),
  '迷你柱有说明行（含月份区间）')

// ---- 悬停 ----
const bb = await page.locator('.trend svg.plot').boundingBox()
await page.mouse.move(bb.x + bb.width * 0.7, bb.y + bb.height * 0.55)
await sleep(400)
const tip = await page.locator('.trend .tip').innerText()
// 浮层顶头按年月汉字写（与数据表一致），不再给 ISO 期间号。
ok(/20\d\d年\d{1,2}月/.test(tip) && tip.includes('收入'), '趋势悬停浮层', tip.replace(/\n/g, ' '))
ok((await page.locator('.trend .crosshair').count()) === 1, '十字线')
await page.screenshot({ path: OUT + '/dash-hover.png' })

// ---- 数据表（默认展开）----
const rows = await page.locator('.table-card .el-table__body tr').count()
ok(rows > 0, '数据表默认展开且有行', String(rows))
await page.locator('.table-card').scrollIntoViewIfNeeded()
await page.locator('.table-card').screenshot({ path: OUT + '/dash-table.png' })

// ---- 1280 视口（外壳定宽）----
await page.setViewportSize({ width: 1280, height: 900 })
await sleep(800)
const amt = await page.evaluate(() => {
  const card = [...document.querySelectorAll('.card')].find((c) => c.textContent.includes('资产负债'))
  const a = card?.querySelector('.bal-amt')
  if (!a) return null
  const r = a.getBoundingClientRect()
  return { text: a.textContent, right: Math.round(r.right), vw: window.innerWidth }
})
ok(amt && amt.right <= amt.vw, '1280 视口下资产负债金额在屏内', amt ? `${amt.text} right=${amt.right}/${amt.vw}` : '缺')
await page.screenshot({ path: OUT + '/dash-1280.png', fullPage: true })
await page.setViewportSize({ width: 1539, height: 954 })
await sleep(500)

ok(errs.length === 0, '控制台无错误', errs.join(' | '))
console.log(fail ? `\n${fail} 项未通过` : '\n全部通过')
await browser.close()
process.exit(fail ? 1 : 0)
