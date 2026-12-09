/**
 * 功能文档的示例截图 —— 一次性探针（不是回归测试，不进 CI）。
 *
 *   node tools/uitest/doc_shots.mjs
 *
 * 跑之前要有两样东西：
 *   1. 开发环境在跑（./dev.sh）；
 *   2. 本地开发库里有造好的示例账套（backend/scripts/seed_doc_demo.py）。
 *
 * 登录不走界面：管理员登录要邮箱二次验证，脚本总不能去点邮件里的链接。
 * 令牌由 `backend/scripts/doc_session_token.py` 用**同一条签发函数**签出来，
 * 直接塞进 localStorage（前端读的就是 `cwq_token`）。
 */
import { chromium } from 'playwright'
import { execFileSync } from 'node:child_process'

const ROOT = '/Volumes/KIOXIA/home/Documents/ChatGPT/财务记账系统'
const OUT = ROOT + '/frontend/public/docs'
const BASE = 'http://127.0.0.1:5173'
const W = 1600
const H = 1000

const token = execFileSync(
  ROOT + '/backend/.venv/bin/python',
  [ROOT + '/backend/scripts/doc_session_token.py', 'docdemo'],
  { encoding: 'utf-8' }
).trim()

const browser = await chromium.launch()
// **令牌在页面脚本之前写进去**（addInitScript）：前端 store 初始化时就把
// localStorage 里的令牌读进内存了 —— 页面加载完再写，store 不会知道，
// 路由守卫会照旧把人送回登录页。
const ctx = await browser.newContext({ viewport: { width: W, height: H } })
await ctx.addInitScript(t => { localStorage.setItem('cwq_token', t) }, token)
const page = await ctx.newPage()
const errs = []
page.on('pageerror', e => errs.push('pageerror: ' + e.message))
page.on('console', m => { if (m.type() === 'error') errs.push('console: ' + m.text()) })

// 令牌必须在**应用加载之前**写进去：store 初始化时就把 token 从
// localStorage 读进内存了，登录后再写，store 不会知道。
const sleep = ms => page.waitForTimeout(ms)

/** 切到某页并等它画完。 */
async function goto(hash, name, wait = 2600) {
  await page.goto(BASE + '/#' + hash, { waitUntil: 'domcontentloaded' })
  await sleep(wait)
  await page.screenshot({ path: `${OUT}/${name}.png` })
  console.log('✓', name)
}

/** 表格/卡片类页面：等到骨架消失再截，免得截到一片 loading。 */
async function gotoReady(hash, name, selector, wait = 3000) {
  await page.goto(BASE + '/#' + hash, { waitUntil: 'domcontentloaded' })
  await page.waitForSelector(selector, { timeout: 20000 }).catch(() => {})
  await sleep(wait)
  await page.screenshot({ path: `${OUT}/${name}.png` })
  console.log('✓', name)
}

await page.goto(BASE + '/#/books', { waitUntil: 'domcontentloaded' })
await page.waitForSelector('.book-tile', { timeout: 25000 })
await sleep(2000)
await page.screenshot({ path: OUT + '/01-账套管理.png' })
console.log('✓ 01-账套管理')

await gotoReady('/subjects', '02-科目表', '.el-table__row')
await gotoReady('/openings', '03-期初余额', '.grid tr')
await gotoReady('/vouchers', '04-填制凭证', '.el-table__row')
await gotoReady('/vouchers/new', '05-新增凭证', '.amount-grid, .el-table__row', 3200)
await gotoReady('/periods', '06-期末结账', '.ops .tile')
await gotoReady('/dashboard', '07-数据看板', '.page, .dash')
await gotoReady('/detail-ledger', '08-明细账', '.el-table__row', 3400)
await gotoReady('/balance', '09-科目余额表', '.el-table__row', 3200)
await gotoReady('/general-ledger', '10-总账', '.el-table__row', 3200)
await gotoReady('/reports', '11-报表列表', '.el-table__row')

// 报表详情：先问接口要一张内置报表的 id
await page.goto(BASE + '/#/reports', { waitUntil: 'domcontentloaded' })
await sleep(1500)
const tplId = await page.evaluate(async () => {
  const r = await fetch('/api/reports/templates?book_id=' + localStorage.getItem('cwq_book'), {
    headers: { Authorization: 'Bearer ' + localStorage.getItem('cwq_token') }
  })
  const j = await r.json()
  const list = Array.isArray(j) ? j : (j.items || [])
  const t = list.find(x => x.type === 'BALANCE_SHEET') || list[0]
  return t ? t.id : null
})
if (tplId) {
  await gotoReady('/reports/' + tplId, '12-资产负债表', '.el-table__row, .report-sheet', 3600)
}

await gotoReady('/vouchers/organize', '13-整理凭证', '.page', 2600)
await gotoReady('/vouchers/import', '14-凭证导入', '.page', 2200)
await gotoReady('/vouchers/invoices', '15-发票导入', '.page', 2600)
await gotoReady('/vouchers/reconciliation', '16-流水对账', '.page', 3000)
await gotoReady('/print-templates', '17-打印模板', '.page', 3000)
await gotoReady('/batch-print', '18-批量打印', '.page', 2600)
await gotoReady('/sharedcard', '19-共享卡对账', '.sc-tile', 3000)
if (await page.locator('.sc-tile').count()) {
  await page.locator('.sc-tile').first().click()
  await sleep(3600)
  await page.screenshot({ path: OUT + '/19b-共享卡工作台.png' })
  console.log('✓ 19b-共享卡工作台')
}
await gotoReady('/periodic', '20-周期记账', '.page', 3200)
const planTab = page.getByRole('tab', { name: '试算与记账' })
if (await planTab.count()) {
  await planTab.click()
  await sleep(2600)
  await page.screenshot({ path: OUT + '/20b-周期记账试算.png' })
  console.log('✓ 20b-周期记账试算')
}
await gotoReady('/tax-declaration', '21-税务申报比对', '.page', 3000)
// **系统管理那一块不截图**：文档是给做账的人看的，那些页面（用户与授权、
// 操作日志、备份、邮件、二次验证……）是运维与管理员的事，写进说明书只会
// 让人以为日常记账要用它们。截图账号本身也只是普通会计，压根进不去。
await gotoReady('/external-extensions', '29-外部拓展', '.page', 2200)
await gotoReady('/profile', '30-个人资料', '.page', 2200)

console.log('错误：', errs.length ? errs.slice(0, 20) : '无')
await browser.close()
