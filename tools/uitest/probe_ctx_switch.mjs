// 探针：在凭证页（#/vouchers/{id}）上切账套 / 年度 / 月份，看实际落到哪一页。
// 只读：不点任何写按钮，不改数据。
import { chromium } from 'playwright'

const BASE = 'http://127.0.0.1:5180'
const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1560, height: 980 } })
page.on('pageerror', e => console.log('  pageerror:', e.message))
const sleep = ms => page.waitForTimeout(ms)

await page.goto(BASE, { waitUntil: 'networkidle' })
await page.waitForSelector('input', { timeout: 20000 })
await page.locator('input').nth(0).fill('admin')
await page.locator('input').nth(1).fill('123456')
await page.click('button:has-text("登录")')
await page.waitForSelector('.sidebar .sb-list li', { timeout: 15000 })
await sleep(2000)

// 拿一个真实存在的凭证 id
await page.goto(`${BASE}/#/vouchers`); await sleep(2500)
const firstId = process.env.VOUCHER_ID || '6705'
console.log('列表页取到的凭证 id:', firstId || '(无)')

const selects = () => page.locator('.topbar .el-select')

async function pick(nth, text) {
  await selects().nth(nth).click(); await sleep(700)
  const items = page.locator('.el-select-dropdown__item:visible')
  const n = await items.count()
  for (let i = 0; i < n; i++) {
    const t = (await items.nth(i).textContent() || '').trim()
    if (t.includes(text)) { await items.nth(i).click(); await sleep(2200); return t }
  }
  await page.keyboard.press('Escape')
  return ''
}

async function scenario(label, fn) {
  await page.goto(`${BASE}/#/vouchers/${firstId}`); await sleep(2500)
  const before = page.url()
  await fn()
  await sleep(1500)
  const after = page.url()
  console.log(`${label}\n  before: ${before}\n  after : ${after}\n  跳到列表: ${/#\/vouchers(\?|$)/.test(after)}`)
}

await scenario('【切月份】', async () => {
  const cur = (await selects().nth(2).textContent() || '').trim()
  await selects().nth(2).click(); await sleep(700)
  const items = page.locator('.el-select-dropdown__item:visible')
  const texts = (await items.allTextContents()).map(t => t.trim()).filter(Boolean)
  const target = texts.find(t => t !== cur)
  await page.keyboard.press('Escape')
  if (target) await pick(2, target)
})

await scenario('【切年度】', async () => {
  const cur = (await selects().nth(1).textContent() || '').trim()
  await selects().nth(1).click(); await sleep(700)
  const texts = (await page.locator('.el-select-dropdown__item:visible').allTextContents()).map(t => t.trim()).filter(Boolean)
  const target = texts.find(t => t !== cur)
  await page.keyboard.press('Escape')
  if (target) await pick(1, target)
})

await scenario('【切账套】', async () => {
  await selects().nth(0).click(); await sleep(700)
  const texts = (await page.locator('.el-select-dropdown__item:visible').allTextContents()).map(t => t.trim()).filter(Boolean)
  await page.keyboard.press('Escape')
  console.log('  账套选项:', JSON.stringify(texts))
  if (texts.length > 1) await pick(0, texts[1])
})

await browser.close()
