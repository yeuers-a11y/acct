// 精确验证：凭证页（#/vouchers/{id}）上切账套，到底跳没跳、跳的时候有没有报错。
// 只读：不改任何数据。
import { chromium } from 'playwright'

const BASE = process.env.BASE || 'http://127.0.0.1:5180'
const VOUCHER_ID = process.env.VOUCHER_ID || '6705'
const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1560, height: 980 } })
const msgs = []
page.on('pageerror', e => console.log('  pageerror:', e.message))
await page.goto(BASE, { waitUntil: 'networkidle' })
await page.waitForSelector('input', { timeout: 20000 })
await page.locator('input').nth(0).fill('admin')
await page.locator('input').nth(1).fill('123456')
await page.click('button:has-text("登录")')
await page.waitForSelector('.sidebar .sb-list li', { timeout: 15000 })
await page.waitForTimeout(2500)

const selects = () => page.locator('.topbar .el-select')

async function pick(nth, text) {
  await selects().nth(nth).click(); await page.waitForTimeout(700)
  const items = page.locator('.el-select-dropdown__item:visible')
  const n = await items.count()
  for (let i = 0; i < n; i++) {
    const t = (await items.nth(i).textContent() || '').trim()
    if (t.includes(text)) { await items.nth(i).click(); await page.waitForTimeout(2500); return t }
  }
  await page.keyboard.press('Escape')
  return ''
}

// 收集页面上的 ElMessage 弹层文字
async function toastText() {
  return page.evaluate(() => [...document.querySelectorAll('.el-message')]
    .map(e => e.textContent.trim()).join(' | '))
}

async function scenario(label, fn) {
  await page.goto(`${BASE}/#/vouchers/${VOUCHER_ID}`)
  await page.waitForTimeout(2500)
  const before = page.url()
  msgs.length = 0
  await fn()
  await page.waitForTimeout(2500)
  console.log(`${label}`)
  console.log(`  before : ${before}`)
  console.log(`  after  : ${page.url()}`)
  console.log(`  跳到列表: ${/#\/vouchers(\?|$)/.test(page.url())}`)
  console.log(`  弹层    : ${await toastText() || '(无)'}`)
  console.log()
}

await scenario('【切账套】', async () => {
  await selects().nth(0).click(); await page.waitForTimeout(700)
  const texts = (await page.locator('.el-select-dropdown__item:visible').allTextContents()).map(t => t.trim()).filter(Boolean)
  await page.keyboard.press('Escape')
  await pick(0, texts[1])
})

await scenario('【切年度】', async () => {
  const cur = (await selects().nth(1).textContent() || '').trim()
  await selects().nth(1).click(); await page.waitForTimeout(700)
  const texts = (await page.locator('.el-select-dropdown__item:visible').allTextContents()).map(t => t.trim()).filter(Boolean)
  await page.keyboard.press('Escape')
  const target = texts.find(t => t !== cur)
  if (target) await pick(1, target)
})

await scenario('【切月份】', async () => {
  const cur = (await selects().nth(2).textContent() || '').trim()
  await selects().nth(2).click(); await page.waitForTimeout(700)
  const texts = (await page.locator('.el-select-dropdown__item:visible').allTextContents()).map(t => t.trim()).filter(Boolean)
  await page.keyboard.press('Escape')
  const target = texts.find(t => t !== cur)
  if (target) await pick(2, target)
})

await browser.close()
