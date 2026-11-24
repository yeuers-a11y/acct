/**
 * 「自动制证配置」自动保存的验收探针。
 *
 *   node invoice_autosave.mjs
 *
 * 前置：后端 8000、前端 5173 都在跑（本机 admin/123456）。
 *
 * 验两件事：
 *
 * 1. **正常一趟**：改一个字段 → 400ms 防抖后**真的发一次 PUT**（不是只改界面）；
 *    界面上出现「已保存」，刷新后服务端的值确实变了；探针自己把值改回去
 *    （跑完账套里的配置跟跑之前一样）。
 *
 * 2. **请求在飞时又改了**：把 PUT 的**响应**压住 0.9 秒（请求照常到服务端），
 *    在这窗口里再改一次 —— 第一次那个响应回来时**不能**把新改的值盖回去，
 *    也不能把旧值再存一遍。压住响应是唯一能让这条竞态稳定复现的办法：
 *    本机太快，不压就撞不上。
 *
 * 用真实键盘事件（page.fill 会派发 input 事件）—— 之前用
 * 「原生 setter + 手动派发 input」的写法测过一次，v-model 没吃到，
 * 探针自己先坏了，害得以为功能没实现。
 */
import { chromium } from 'playwright'

const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1539, height: 954 } })
const sleep = (ms) => page.waitForTimeout(ms)
let fail = 0
const ok = (cond, label, extra = '') => {
  if (!cond) fail++
  console.log(`${cond ? '✓' : '✗'} ${label}${extra ? '  ' + extra : ''}`)
}

const puts = []
page.on('request', (req) => {
  if (req.method() === 'PUT' && req.url().includes('/invoices/config')) {
    puts.push(req.url().replace(/^https?:\/\/[^/]+/, ''))
  }
})
const errors = []
page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()) })

/** 把 PUT 的响应压住 —— 请求照常到服务端，只是回来得晚。 */
let delayPut = 0
await page.route('**/invoices/config', async (route) => {
  const req = route.request()
  if (req.method() !== 'PUT') return route.continue()
  const response = await route.fetch()
  if (delayPut) await sleep(delayPut)
  await route.fulfill({ response })
})

await page.goto('http://127.0.0.1:5173', { waitUntil: 'networkidle' })
if (await page.locator('input[type=password]').count()) {
  await page.locator('input').nth(0).fill('admin')
  await page.locator('input').nth(1).fill('123456')
  await page.click('button:has-text("登录")')
  await page.waitForSelector('.sidebar', { timeout: 20000 })
  await sleep(1500)
}
await page.goto('http://127.0.0.1:5173/#/vouchers/invoices', { waitUntil: 'networkidle' })
await page.waitForSelector('.invoice-config-form input', { timeout: 20000 })
await sleep(1500)

const tax = page.locator('.invoice-config-form input[placeholder="请填写"]')
const original = await tax.inputValue()
console.log(`原值：${JSON.stringify(original)}`)

// ---- 1. 正常一趟 ----
const TEST = '91420100TEST'
await tax.fill(TEST)
await sleep(1200)
ok(puts.length === 1, '改一次税号 → 恰好一次 PUT', `puts=${puts.length} ${puts.join(' ')}`)

const stateText = (await page.locator('.config-state').count())
  ? (await page.locator('.config-state').textContent()).trim()
  : '(没有状态文字)'
ok(stateText.includes('已保存'), '界面显示「已保存」', stateText)

await page.reload({ waitUntil: 'networkidle' })
await page.waitForSelector('.invoice-config-form input', { timeout: 20000 })
await sleep(1500)
const afterReload = await page.locator('.invoice-config-form input[placeholder="请填写"]').inputValue()
ok(afterReload === TEST, '刷新后服务端存住了新值', `${afterReload}`)

// ---- 2. 请求在飞时又改了 ----
puts.length = 0
delayPut = 250
// 等「请求真的发出去了」这个事件，而不是睡固定毫秒 —— 睡的话碰上机器慢一点
// 就错过窗口，这条竞态就白测了。
const putSeen = new Promise((resolve) => {
  const h = (req) => {
    if (req.method() === 'PUT' && req.url().includes('/invoices/config')) {
      page.off('request', h)
      resolve()
    }
  }
  page.on('request', h)
})
await page.locator('.invoice-config-form input[placeholder="请填写"]').fill('AAA')
await putSeen                                  // 请求刚发出，响应还压着
await page.locator('.invoice-config-form input[placeholder="请填写"]').fill('BBB')
await sleep(2500)                             // 响应回来 + 补存那一趟
const shown = await page.locator('.invoice-config-form input[placeholder="请填写"]').inputValue()
ok(shown === 'BBB', '在飞期间改的值没被响应盖回去', `输入框显示 ${shown}`)
ok(puts.length === 2, '补存了一趟（先 AAA 后 BBB）', `puts=${puts.length}`)
await page.reload({ waitUntil: 'networkidle' })
await page.waitForSelector('.invoice-config-form input', { timeout: 20000 })
await sleep(1500)
const raced = await page.locator('.invoice-config-form input[placeholder="请填写"]').inputValue()
ok(raced === 'BBB', '服务端最后落的是 BBB（不是被盖回去的 AAA）', `${raced}`)
delayPut = 0

// ---- 3. 改回去：探针不许把账套留在脏状态 ----
await page.locator('.invoice-config-form input[placeholder="请填写"]').fill(original)
await sleep(1200)
await page.reload({ waitUntil: 'networkidle' })
await page.waitForSelector('.invoice-config-form input', { timeout: 20000 })
await sleep(1500)
const restored = await page.locator('.invoice-config-form input[placeholder="请填写"]').inputValue()
ok(restored === original, '账套已还原成原值', `${restored}`)

if (errors.length) console.log(`控制台报错 ${errors.length} 条：\n  ` + errors.slice(0, 5).join('\n  '))
await browser.close()
console.log(fail ? `\n${fail} 项不通过` : '\n全部通过')
process.exit(fail ? 1 : 0)
