// 周期记账页截图：登录 → /#/periodic → 每个页签各一张。
// 用法：node tools/uitest/periodic_design.mjs [输出目录后缀]
import { chromium } from 'playwright'

const OUT = '/Volumes/KIOXIA/home/Documents/ChatGPT/财务记账系统/.shots/periodic' + (process.argv[2] || '')
const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
const errs = []
page.on('pageerror', e => errs.push('pageerror: ' + e.message))
page.on('console', m => { if (m.type() === 'error') errs.push('console: ' + m.text()) })
page.on('response', r => { if (r.status() >= 400) errs.push(r.status() + ' ' + r.request().method() + ' ' + r.url()) })
const sleep = ms => page.waitForTimeout(ms)

await page.goto('http://127.0.0.1:5173', { waitUntil: 'networkidle' })
if (await page.locator('input[type=password]').count()) {
  await page.locator('input').nth(0).fill('admin')
  await page.locator('input').nth(1).fill('123456')
  await page.click('button:has-text("登录")')
  await page.waitForSelector('.shell', { timeout: 20000 })
  await sleep(3000)
}
await page.goto('http://127.0.0.1:5173/#/periodic', { waitUntil: 'networkidle' })
await page.waitForSelector('.pd-root', { timeout: 20000 })
await sleep(1200)
await page.screenshot({ path: OUT + '/01-rules.png', fullPage: true })
const tabs = await page.locator('.pd-tab').allInnerTexts()
for (const [i, label] of tabs.entries()) {
  await page.locator('.pd-tab').nth(i).click()
  await sleep(700)
  // 试算那一页点一下「试算」，摊销记账也一样：结果区是这个页签的主体。
  if (label === '试算与记账' || label === '摊销记账') {
    await page.locator('.pd-toolbar button', { hasText: '试算' }).click()
    await sleep(1200)
  }
  if (label === '周期规则') {
    await page.click('[data-testid=pd-var-bar] button')
    await sleep(500)
  }
  await page.screenshot({ path: OUT + `/tab${i + 1}-${label}.png`, fullPage: true })
  if (label === '周期规则') {
    await page.click('[data-testid=pd-var-bar] button', { timeout: 3000 }).catch(() => {})
  }
}
console.log('页签:', tabs.join(' / '))
console.log('规则行数:', await page.locator('.pd-pane .pd-table tbody tr').count())
console.log('错误:', errs.length ? errs : '无')
await browser.close()
