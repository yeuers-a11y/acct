// 「增加凭证」之后新凭证上留着上一张的内容 —— 复现与验收探针。
//
// 两条都验（都是 2026-11-01 用户报的）：
//   1. 点「增加凭证」后，新凭证上摆着的还是上一张填的内容 → 修好后是空的，
//      号是参照号 +1，日期沿用参照凭证。
//   2. 日期改到别的期间 → 不该被拒；号换成那一期该发的。
//
// **写接口一律拦下来**（记一笔再伪造回包），所以不会往真账里塞凭证。
// 参照凭证从凭证列表里现取（不写死 id），换账套也不会失效。
//
//   node tools/uitest/ui_voucher_add_stale.mjs
import { chromium } from 'playwright'

const BASE = 'http://127.0.0.1:5173'
const BOOK = '金龙'
const fails = []
const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1560, height: 980 } })
page.on('pageerror', e => fails.push('pageerror: ' + e.message))
const sleep = ms => page.waitForTimeout(ms)
const rows = () => page.locator('.vg-row:not(.vg-head):not(.vg-total)')
async function check(name, got, want) {
  const ok = JSON.stringify(got) === JSON.stringify(want)
  console.log(ok ? '✓' : '✗', name, ok ? '' : `— 实际 ${JSON.stringify(got)}，期望 ${JSON.stringify(want)}`)
  if (!ok) fails.push(`${name}: ${JSON.stringify(got)} != ${JSON.stringify(want)}`)
}
const writes = []
await page.route('**/api/books/*/vouchers**', async (route) => {
  const req = route.request()
  const url = req.url()
  if (url.includes('/neighbour')) {
    return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ prev_id: null, next_id: null }) })
  }
  if (req.method() === 'GET') return route.continue()
  writes.push({ method: req.method(), body: JSON.parse(req.postData() || '{}') })
  await route.fulfill({
    status: req.method() === 'POST' ? 201 : 200,
    contentType: 'application/json',
    body: JSON.stringify({
      id: anchor.id, voucher_no: anchor.no, voucher_date: anchor.date, status: 'UNPOSTED',
      remark: '', attachments: 0, period_id: 0, total_debit: '0', total_credit: '0',
      entries: []
    })
  })
})
async function pickSubject(i, kw) {
  await rows().nth(i).locator('.sp-input').click(); await sleep(400)
  await page.keyboard.type(kw); await sleep(650)
  await page.keyboard.press('Enter'); await sleep(350)
}
/** 凭证号 +1（「记0005」→「记0006」）。 */
const bump = (no) => no.replace(/(\d+)$/, (_, d) => String(Number(d) + 1).padStart(d.length, '0'))

await page.goto(BASE, { waitUntil: 'networkidle' })
await page.locator('input').nth(0).fill('admin')
await page.locator('input').nth(1).fill('123456')
await page.click('button:has-text("登录")')
await page.waitForSelector('.sidebar .sb-list li', { timeout: 15000 })
await sleep(1800)
await page.locator('.topbar .el-select').first().click(); await sleep(800)
await page.locator('.el-select-dropdown__item:visible', { hasText: BOOK }).first().click()
await sleep(1800)

// ---- 参照凭证：凭证列表里现取第一张（不写死 id）
await page.goto(`${BASE}/#/vouchers`); await sleep(2500)
await page.locator('.el-table__body tr').first().dblclick(); await sleep(2500)
const anchor = {
  id: Number(page.url().split('/').pop()),
  no: await page.locator('.toolbar input').first().inputValue(),
  date: await page.locator('.toolbar input').nth(1).inputValue(),
}
console.log('   参照凭证：', JSON.stringify(anchor))
if (!anchor.id || !/^\d{4}-\d{2}-\d{2}$/.test(anchor.date)) {
  console.log('✗ 没打开一张凭证，探针到此为止')
  await browser.close()
  process.exit(1)
}

// ---- 新开一张，填平 → 自动保存建出来（写接口被拦下，库里不落东西）
await page.goto(`${BASE}/#/vouchers/new`); await sleep(2000)
await pickSubject(0, 'kcxj')
await rows().nth(0).locator('.td-amt.d .amt').click(); await sleep(250)
await page.keyboard.type('100'); await sleep(250)
await pickSubject(1, '5111')
await rows().nth(1).locator('.td-amt.c .amt').click(); await sleep(250)
await page.keyboard.type('100'); await sleep(2500)
await check('自动保存建出来了（POST 发出过）', writes.some(w => w.method === 'POST'), true)
await check('地址栏换成了 /vouchers/{id}', page.url().endsWith(`#/vouchers/${anchor.id}`), true)
const filled = {
  sum: await rows().nth(0).locator('.td-sum textarea').inputValue(),
  amt: await rows().nth(0).locator('.td-amt.d .amt-input').inputValue(),
}
console.log('   填好的那张：', JSON.stringify(filled))

// ---- 点「增加凭证」
await page.click('button:has-text("增加凭证")'); await sleep(2500)
console.log('   新页地址：', page.url())
const after = {
  sum: await rows().nth(0).locator('.td-sum textarea').inputValue(),
  subj: await rows().nth(0).locator('.td-subj').innerText(),
  amt: await rows().nth(0).locator('.td-amt.d .amt-input').inputValue(),
}
console.log('   新凭证第一行：', JSON.stringify(after))
await check('新凭证是空的（不带着上一张的内容）',
  after.sum === '' && after.amt === '' && after.subj === '', true)
await check('新凭证拿的是参照号 +1',
  await page.locator('.toolbar input').first().inputValue(), bump(anchor.no))
await check('日期沿用参照凭证',
  await page.locator('.toolbar input').nth(1).inputValue(), anchor.date)

// ---- 日期改到别的期间：插入位作废，号换成那一期该发的
const [y, m] = anchor.date.split('-').map(Number)
const ny = m === 12 ? y + 1 : y
const nm = m === 12 ? 1 : m + 1
const otherDate = `${ny}-${String(nm).padStart(2, '0')}-15`
const other = await page.evaluate(async ({ name, y, m }) => {
  const token = localStorage.getItem('cwq_token')
  const h = { Authorization: 'Bearer ' + token }
  const books = await (await fetch('/api/books', { headers: h })).json()
  const book = books.find(b => b.company_name === name)
  const periods = await (await fetch(`/api/books/${book.id}/periods`, { headers: h })).json()
  const period = periods.find(p => p.year === y && p.month === m)
  if (!period) return null
  const next = await (await fetch(
    `/api/books/${book.id}/vouchers/next?period_id=${period.id}`, { headers: h })).json()
  return { periodId: period.id, nextNo: next.voucher_no, locked: !!period.locked }
}, { name: BOOK, y: ny, m: nm })
if (!other) {
  console.log('✗ 那个期间不在账套里，跳过改期这一段')
} else {
  console.log('   目标期间：', JSON.stringify(other))
  const dateInput = page.locator('.toolbar input').nth(1)
  await dateInput.click(); await sleep(400)
  await dateInput.fill(otherDate); await sleep(300)
  await page.keyboard.press('Enter'); await sleep(2000)
  await check('日期改到 ' + otherDate,
    await page.locator('.toolbar input').nth(1).inputValue(), otherDate)
  await check('号换成那一期该发的',
    await page.locator('.toolbar input').first().inputValue(), other.nextNo)

  // 填平它 → 保存时带的日期就是新那一期的
  await pickSubject(0, 'kcxj')
  await rows().nth(0).locator('.td-amt.d .amt').click(); await sleep(250)
  await page.keyboard.type('100'); await sleep(250)
  await pickSubject(1, '5111')
  await rows().nth(1).locator('.td-amt.c .amt').click(); await sleep(250)
  await page.keyboard.type('100'); await sleep(2500)
  const posted = writes.filter(w => w.method === 'POST').pop()
  console.log('   保存请求：', JSON.stringify(posted?.body))
  await check('保存时带的日期是新那一期的', posted?.body?.voucher_date, otherDate)
  await check('保存时仍带着参照凭证（跨期的插入位由后端作废）', posted?.body?.insert_after, anchor.id)
}

await browser.close()
console.log('\n' + (fails.length ? `✗ ${fails.length} 项没过：\n  - ` + fails.join('\n  - ') : '✓ 全部通过'))
process.exit(fails.length ? 1 : 0)
