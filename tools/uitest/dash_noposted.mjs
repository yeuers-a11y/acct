/**
 * 验证「无已记账凭证」的期间行：金额给「—」，旁边标出「无已记账凭证」。
 *
 * 本机这批账套没有「中间某月没凭证」的实例（只有末尾未录的，被后端截掉），
 * 所以用请求拦截把第三个月的 posted 改成 false，渲染出那一行来验收。
 *
 *   node dash_noposted.mjs
 */
import { chromium } from 'playwright'

const OUT = '/Volumes/KIOXIA/home/Documents/ChatGPT/财务记账系统/.shots'
const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1539, height: 954 } })
const errs = []
page.on('pageerror', (e) => errs.push('pageerror: ' + e.message))

await page.route('**/api/books/*/dashboard*', async (route) => {
  const res = await route.fetch()
  const body = await res.json()
  const m = body.months?.[2]
  if (m) m.has_vouchers = false
  await route.fulfill({ response: res, json: body })
})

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

const rows = await page.evaluate(() => [...document.querySelectorAll('.table-card .el-table__body tr')]
  .map((tr) => {
    const tds = [...tr.querySelectorAll('td')].map((td) => td.innerText.trim().replace(/\n/g, ' '))
    return { period: tds[0], income: tds[1], expense: tds[2], net: tds[3] }
  }))
console.log('表格行:')
for (const r of rows) console.log('  ', JSON.stringify(r))

const bad = rows.filter((r) => r.period.includes('无已记账凭证'))
const ok = bad.length === 1
  && bad[0].income === '—' && bad[0].expense === '—' && bad[0].net === '—'
console.log(ok ? '✓ 无已记账凭证行：金额是「—」，旁边有标记' : '✗ 无已记账凭证行不对')
console.log('列数:', await page.locator('.table-card .el-table__header th').count(), '（应为 4：期间/收入/费用/利润）')

await page.locator('.table-card').scrollIntoViewIfNeeded()
await page.locator('.table-card').screenshot({ path: OUT + '/dash-noposted.png' })
console.log('错误:', errs.length ? errs : '无')
await browser.close()
process.exit(ok ? 0 : 1)
