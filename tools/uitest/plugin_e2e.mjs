// Reuses the repository's plain Playwright probe pattern, against a temporary DB only.
import { chromium } from 'playwright'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
const [phase, stateFile] = process.argv.slice(2)
const state = JSON.parse(await fs.readFile(stateFile, 'utf8'))
const browser = await chromium.launch({ headless: true })
const output = new URL('../../output/playwright/', import.meta.url)
await fs.mkdir(output, { recursive: true })
const requests = [], errors = []
async function login(username) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } })
  const page = await context.newPage()
  page.on('request', r => { if (r.url().includes('/api/plugins/')) requests.push({ url: r.url(), auth: !!r.headers().authorization }) })
  page.on('pageerror', e => errors.push(e.message))
  const document = await page.goto(state.url + '/#/login')
  await page.getByPlaceholder('账号', { exact: true }).fill(username)
  await page.getByPlaceholder('密码', { exact: true }).fill(state.password)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await page.waitForURL('**/#/books')
  await page.locator('aside.sidebar').waitFor()
  return { context, page, document }
}
async function manager(page) { await page.goto(state.url + '/#/plugins'); await page.getByRole('heading', { name: '扩展管理' }).waitFor() }
function row(page, id) { return page.getByRole('row').filter({ hasText: id }) }
async function grant(page, id, enabled, username = 'plugin-staff') {
  await row(page, id).getByRole('button', { name: '管理用户' }).click()
  const dialog = page.getByRole('dialog').filter({ hasText: '使用授权' })
  await dialog.getByRole('textbox', { name: '搜索可授权用户' }).fill(username)
  await dialog.getByRole('button', { name: '搜索', exact: true }).click()
  const box = dialog.getByRole('checkbox', { name: `授权 ${username}`, exact: true })
  if (await box.isChecked() !== enabled) await box.locator('xpath=ancestor::label').click()
  assert.equal(await box.isChecked(), enabled)
  const saved = page.waitForResponse(r => r.url().endsWith(`/api/system/plugins/${id}/users`) && r.request().method() === 'PUT')
  await dialog.getByRole('button', { name: '保存授权名单' }).click()
  assert.equal((await saved).status(), 200)
  await dialog.waitFor({ state: 'hidden' })
}
// 共享卡场景：单独成一个函数。
//
// **源码入库了**（2026-11-05 起 plugins/com.cwq.sharedcard/ 受 git 追踪）：干净
// checkout 里**一定有**它。于是「源码不在」不再是「本机环境差异」，而是**仓库坏了**
// —— 所以这一段**不再跳过**，缺包时直接失败。
//
// **为什么不再跳过**：这段场景在源码缺失时是整段跳过的 —— CI 依然全绿，而「共享卡
// 能不能真的装上、真的跑通」这件事**一次都没验过**。
async function sharedcardScenario({ admin, staff, state, sharedcard }) {

    // ───────────────────────────────────────── 共享卡对账：一张卡、两个账套、一份对账单
    //
    // 跑的是**仓库里那个真的插件包**（plugins/com.cwq.sharedcard），不是替身。
    // 它守的是共享卡这条主线在真实浏览器里成立：
    // 建卡 → **归属边界** → 传**一份**对账单 → 两本账各认领（同一张卡、科目
    // 编码不同）→ **候选证据在** → **人工指定归属** → 确认核对。
    //
    // **插件不制证**（1.1.0 起）—— 所以这里没有「生成凭证」那一步。
    // **插件也没有归属规则**（1.2.0 起）—— 每一行都人工指定，所以这里
    // 没有「加规则」「按规则归属」那两步。
    //
    // **这一段是 2026-11-05 按新工作台界面重写的**：上一版写的是 2026-10-31
    // 「工作台重排」之前的界面（`sc-statement` / `sc-queue` / `sc-metric` /
    // `sc-tabs` 那套 testid），界面重排后那些 testid **一个都不存在**了。
    // 而插件源码当时不在 git 里 —— CI 一直在**跳过**这一段，于是它烂了
    // 一个星期没人发现（演练截图停在 10-29 21:42，界面重排是 10-31）。
    // **源码入库之后，这一段会真的跑** —— 这才是它该有的状态。

    // ① **建卡的是会计账号，不是管理员**（2.4.0 起：卡归创建它的账号所有，
    //    建卡**不再要管理员** —— 这张表装的是用户自己的数据）。
    //    这一步之后，卡就只属于他一个人了。
    await staff.page.goto(state.url + `/#/plugin/${sharedcard.id}`)
    const sc = staff.page.getByTestId('sharedcard')
    await sc.waitFor()
    await staff.page.getByTestId('sc-cards').waitFor()
    await sc.getByRole('textbox', { name: '卡名', exact: true }).fill('浏览器演练共享卡')
    await sc.getByRole('button', { name: '创建', exact: true }).click()
    await sc.locator('.sc-card-click').filter({ hasText: '浏览器演练共享卡' }).waitFor()
    // 界面上写明这张卡归本人所有（不是「只有管理员能建」那句了）。
    await sc.locator('.sc-hint').filter({ hasText: '这张卡归你所有' }).waitFor()

    // ② **归属边界**：管理员**看得见这个插件**，却**看不见别人建的卡**。
    //    2.4.0 起卡归创建它的账号所有 —— 管理员也不例外。
    //    这条边界必须在**真实浏览器**里成立：后端过滤对了、界面照样可能把
    //    别人的卡列出来。
    await admin.page.goto(state.url + `/#/plugin/${sharedcard.id}`)
    const adminSc = admin.page.getByTestId('sharedcard')
    await adminSc.waitFor()
    await admin.page.getByTestId('sc-cards').waitFor()
    assert.equal(await admin.page.locator('.sc-card-click').count(), 0,
      '管理员在卡列表里看到了别人建的共享卡 —— 归属边界没成立')
    // **管理员闸没了**：界面不再说「只有系统管理员能新建」。
    // （建卡不再要管理员这件事，上面 ① 已经验了 —— 那是**会计账号**建出来的。）
    assert.equal(await admin.page.getByText('只有系统管理员能新建').count(), 0,
      '界面上还留着「只有系统管理员能新建」—— 2.4.0 起建卡不再要管理员')

    // ③ 打开自己的卡 → 工作台。**工作台只有有数据时才挂载**（空卡给的是
    //    「还没有可连接的银行交易」那一屏），所以先传对账单。
    await sc.locator('.sc-card-click').filter({ hasText: '浏览器演练共享卡' }).click()
    // 空卡时工作台**不挂载时间线** —— 它给的是「还没有可连接的银行交易。」，
    // 外加一颗「导入原件 / 登记成员」。从那颗按钮进对账单那一屏。
    // （「管理原始资料」是**读挂了**时才出现的那颗 —— 空不是错。）
    const importEntry = staff.page.getByRole('button', { name: '导入原件 / 登记成员', exact: true })
    await importEntry.waitFor()
    await importEntry.click()
    // ④ 传**唯一一份**对账单（真实民生银行 Excel，5 行）。
    //    **不为它选账套** —— 它是「为这张共享卡上传的」，那个下拉不该在。
    const detail = staff.page.getByTestId('sc-card-detail')
    await detail.waitFor()
    assert.equal(await detail.getByRole('combobox', { name: '替哪本账上传', exact: true }).count(), 0,
      '出现了「替哪本账上传」下拉 —— 对账单不属于任何一本账')
    await detail.locator('input.sc-file-input').setInputFiles(state.statementFixture)
    // **等上传真的落库**：界面在上传完成时写「对账单已上传并解析」。
    //
    // **为什么必须等**：工作台是**挂载时**才去拉那份模型的，而对账单是
    // **上传完**才落库的 —— 不等就切回工作台，工作台拉到的是**上传前**那份
    // 空模型，这一屏于是说「还没有可连接的银行交易」。那是**没读到**，
    // 不是**没有**（插件前端 2026-11-05 补了「上传落地就重拉一次」，
    // 这一步等的是它自己跟上来的那一刻）。
    await staff.page.locator('.sc-notice').filter({ hasText: '对账单已上传并解析' }).waitFor()
    // ⑤ 回到工作台：银行侧 5 笔。
    await detail.getByRole('button', { name: '返回工作台', exact: true }).click()
    const work = staff.page.locator('#shared-card-v2')
    await work.waitFor()
    const bankTable = staff.page.locator('table[aria-label="待核对银行交易"]')
    await bankTable.waitFor()
    await staff.page.waitForFunction(() =>
      document.querySelectorAll('table[aria-label="待核对银行交易"] tbody tr[data-tx]').length === 5)

    // ⑥ 两本账各认领这张卡 —— 同一张卡，科目编码不同。
    //    第一本账记在 1002 银行存款，第二本账记在 **1001 库存现金**：
    //    宿主那条流水对账线只认 1002，共享卡这条线**两个族都认**（插件的独门）。
    //    现金科目下拉**只列一级科目是 1001/1002 的** —— 1012 其他货币资金
    //    之类不该出现在选项里。
    await staff.page.locator('[data-tab="members"]').click()
    await staff.page.locator('[data-action="manage-members"]').click()
    const members = staff.page.getByTestId('sc-card-detail')
    await members.waitFor()
    for (const [bookId, code] of [[state.sharedcardBookId, '1002'], [state.sharedcardOtherBookId, '1001']]) {
      await members.getByRole('combobox', { name: '账套', exact: true }).selectOption(String(bookId))
      const subject = members.getByRole('combobox', { name: '现金科目', exact: true })
      await subject.locator(`option[value="${code}"]`).waitFor({ state: 'attached' })
      // **下拉里不该有非现金族**：1012 其他货币资金的一级科目不是 1001/1002。
      assert.equal(await subject.locator('option[value="1012"]').count(), 0,
        '现金科目下拉里出现了 1012（其他货币资金）—— 它不是 1001/1002 族')
      await subject.selectOption(code)
      await members.getByRole('button', { name: '添加', exact: true }).click()
      await members.locator('.sc-table').filter({ hasText: code }).waitFor()
    }

    // ⑦ **重载一遍再回工作台**：工作台的数据是它挂载时取的那一份，
    //    加完成员不会自动重取 —— 重载保证这一轮验的是**加了成员之后**的线。
    await staff.page.reload()
    await staff.page.getByTestId('sc-cards').waitFor()
    await staff.page.locator('.sc-card-click').filter({ hasText: '浏览器演练共享卡' }).click()
    await staff.page.locator('#shared-card-v2').waitFor()

    // ⑧ **候选要落在「账面查找范围」里**（2.0 工作台的规矩）。
    //    范围默认是「银行上月」，而演练种的那笔账记在**银行当月**
    //    （2026-09-12 代扣个人所得税 9,780，贷 1002 —— 与对账单那一行同一天）。
    //    所以这一屏先把范围切到「银行当月」，候选才会露出来。
    //    **切范围也是这一屏该验的东西**：范围一改，账面侧与候选跟着变。
    //
    //    （这个下拉在界面上被换成了组合框，原生的 select 是藏起来的 ——
    //    所以要用 force 往那个原生 select 上写值，与预览用例同一手法。）
    // **那个原生 select 是藏着的**（界面上换成了组合框），所以等它「attached」
    // 而不是「visible」，写值也要 force —— 与预览用例同一手法。
    const scope = staff.page.locator('[data-field="policy"]')
    await scope.waitFor({ state: 'attached' })
    await scope.selectOption('same', { force: true })
    // ⑨ **泳道**：全部 5 / 有候选 1 / 待核对 5。
    //    「有候选」那一笔是**账上同额同向**的那笔 —— 候选是**证据**，
    //    插件不替用户定归属。
    const lane = async key => {
      const btn = staff.page.locator(`.scv-lane[data-lane="${key}"]`)
      const text = (await btn.innerText()).replace(/\s+/g, '')
      return Number(text.replace(/^[^0-9]+/, ''))
    }
    assert.equal(await lane('all'), 5, '银行侧不是 5 笔')
    assert.equal(await lane('candidates'), 1, '没有认出那一笔账上同额同向的')
    assert.equal(await lane('pending'), 5, '待核对的笔数不对')

    // ⑨ **归属下拉**：检视面板里那个下拉列的是**各成员账套**。
    //    点开那一行的日期 → 检视面板（流水来源与归属）。
    const candidateRow = staff.page.locator('table[aria-label="待核对银行交易"] tbody tr[data-tx]')
      .filter({ hasText: '同额候选' })
    assert.equal(await candidateRow.count(), 1, '「有候选」那一行不在表里')
    await candidateRow.locator('[data-action="inspect"]').first().click()
    const inspector = staff.page.locator('section[aria-label="流水来源与归属"]')
    await inspector.waitFor()
    const ownerSelect = inspector.locator('select[data-owner-tx]')
    await ownerSelect.waitFor()
    // 下拉里列的是**账套名**（选项值才是 id）。
    const optionTexts = await ownerSelect.locator('option').allTextContents()
    for (const bookName of [state.sharedcardBookName, state.sharedcardOtherBookName]) {
      assert.ok(optionTexts.some(text => text.includes(bookName)),
        '归属下拉里没有成员账套 ' + bookName + '：' + optionTexts.join(' / '))
    }

    // ⑩ **人工指定归属**：选一本账 → 归属落到服务端，界面写「人工」。
    //    插件**不替用户猜**，所以这一步必须是人在界面上做的。
    await ownerSelect.selectOption(String(state.sharedcardOtherBookId))
    await staff.page.waitForFunction((bookName) => {
      const rows = [...document.querySelectorAll('table[aria-label="待核对银行交易"] tbody tr[data-tx]')]
      return rows.some(row => row.textContent.includes('人工') && row.textContent.includes(bookName))
    }, state.sharedcardOtherBookName)

    // ⑪ **插件不制证** —— 界面上不该有「生成凭证」这个入口。
    assert.equal(await staff.page.getByText('生成凭证', { exact: true }).count(), 0)

    await staff.page.screenshot({ path: fileURLToPath(new URL('plugin-sharedcard-rows.png', output)), fullPage: true })
    console.log('PASS shared card: card belongs to its creator (admin sees none), one statement across two books with different cash subjects, candidate evidence present, manual ownership, no vouchers')
}
try {
  const admin = await login('plugin-admin')
  await manager(admin.page)
  if (phase === 'install') {
    for (const bundle of state.packages) {
      const response = admin.page.waitForResponse(r => r.url().endsWith('/api/system/plugins/install'))
      await admin.page.locator('input[type=file]').setInputFiles(bundle.path)
      const installed = await response
      assert.equal(installed.status(), 200, await installed.text())
      await row(admin.page, bundle.id).waitFor()
      assert.match(await row(admin.page, bundle.id).innerText(), /等待重启/)
      assert.match(await row(admin.page, bundle.id).innerText(), /0 人/)
      await grant(admin.page, bundle.id, true)
      // 共享卡也授给管理员 —— 不是为了让他建卡（建卡不需要管理员），而是
      // 为了让「管理员看不见别人建的卡」那条边界能在真实浏览器里验。
      if (bundle.id === 'com.cwq.sharedcard') await grant(admin.page, bundle.id, true, 'plugin-admin')
    }
    await admin.page.screenshot({ path: fileURLToPath(new URL('plugin-install.png', output)), fullPage: true })
    console.log('PASS UI install, pending restart, zero initial grants, user search/picker/save')
  } else {
    const normal = state.packages[0], bad = state.packages[1]
    const adminToken = await admin.page.evaluate(() => localStorage.getItem('cwq_token'))
    const adminManifest = await admin.context.request.get(state.url + '/api/plugins/manifest', { headers: { Authorization: `Bearer ${adminToken}` } })
    // 共享卡**一定**打进演练了：它的源码受 git 追踪（2026-11-05 起），
    // 打包那一步缺了就直接失败。所以这里的名单与数量是**写死的**。
    //
    // **为什么不再跟着实际打进的东西走**：源码不入库那阵子，干净 checkout 里
    // 没有它，于是这一段整个不跑、名单与数量也跟着变 —— 写死一个数就会在
    // 少跑场景的那一轮里红，而红的原因与被测的东西无关。
    const sharedcard = state.packages.find(p => p.id === 'com.cwq.sharedcard')
    assert.ok(sharedcard, '共享卡插件没有打进演练 —— 它的源码受 git 追踪，这不该发生')
    // 管理员**默认**拿不到任何插件 —— 授权是显式的，管理员身份不等于授权。
    // 这条线上只显式给管理员授了共享卡，所以管理员的名单里**只有它一个**。
    assert.deepEqual((await adminManifest.json()).plugins.map(p => p.id), ['com.cwq.sharedcard'])
    const staff = await login('plugin-staff')
    const token = await staff.page.evaluate(() => localStorage.getItem('cwq_token'))
    const manifest = await staff.context.request.get(state.url + '/api/plugins/manifest', { headers: { Authorization: `Bearer ${token}` } })
    assert.match(manifest.headers()['cache-control'], /(?:^|,\s*)no-store(?:,|$)/)
    const granted = (await manifest.json()).plugins
    assert.equal(granted.length, 4)
    const assets = granted.find(p => p.id === normal.id)
    // **资产 URL 里带一张短期票据**（backend/app/plugins/security.py::asset_token），
    // 长这样：/api/plugins/assets/<id>/<digest>/frontend/_t/<到期秒>.<签名>/index.js
    //
    // 票据的到期时间是**整秒**（int(time.time()) + 3600），所以**两次 manifest
    // 响应拿到的 URL 会差一个时间戳段** —— 测试自己取的那份 manifest 与页面
    // 取的那份不在同一秒时，URL 就对不上。
    //
    // 2026-10-21 的 CI 就是这么红的：同一行断言连续三轮时绿时红（跨秒就红）。
    // 断言真正要守的性质是「**浏览器以不带 Authorization 的方式**加载插件
    // 代码」（插件代码走 import 静态路径不带令牌，插件数据走 fetch 带令牌），
    // 所以这里把比较基准缩到**与票据无关**的那部分：
    //   前缀 = /api/plugins/assets/<id>/，文件名 = index.js
    const assetPrefix = '/api/plugins/assets/' + assets.id + '/'
    const entryFile = assets.entry.split('/').pop()
    const publicAsset = await browser.newContext()
    const source = await publicAsset.request.get(state.url + assets.entry)
    assert.equal(source.status(), 200)
    // **不可缓存**（2026-11-01 改，源站口径见 backend/app/plugins/api.py）。
    //
    // 这条 URL 里带着一张**有过期时间的票据**，原先那个
    // ``public, max-age=31536000, immutable`` 与它直接矛盾 ——
    // 拿到过一次的人可以在票据过期后继续用缓存里的那份，短期凭据形同虚设。
    // 源站现在发 ``private, no-store``（nginx 的 ``location /api/`` 本来
    // 也把这一段统一成 no-store，所以对外行为没变）。
    //
    // 这条断言原先还在等 ``immutable``，2026-11-01 那次改动只更新了后端
    // 单测（test_plugin_assets.py），漏了这里 —— 于是「签名插件安装与授权
    // 浏览器演练」这一门从那天起一直红，**产物门被它带着跳过**，
    // master 上所有提交都发不出去。
    assert.match(source.headers()['cache-control'], /no-store/)
    assert.ok(!/immutable/.test(source.headers()['cache-control'] || ''),
      `插件资产不该再宣称 immutable：${source.headers()['cache-control']}`)
    assert.equal((await publicAsset.request.get(state.url + `/api/plugins/${normal.id}/notes?book_id=${state.bookId}`)).status(), 401)
    const main = staff.document
    // **在导航之前就把等待挂上**（2026-10-21 修）。
    //
    // 插件入口是用**动态 import()** 加载的（frontend/src/plugins/runtime.js），
    // 那条请求由浏览器发起、不带 Authorization —— 这正是这条断言要守的东西：
    // 插件的**代码**走 <script>/import 静态路径（不携带令牌），
    // 插件的**数据**走 fetch（带令牌）。一旦有人把入口改成用带令牌的
    // fetch 去拉，令牌就会进到资源请求里。
    //
    // 原来是在后面用 ``requests.some(...)`` 去翻**已经记过的数组**：
    // 那条 import 请求到底有没有被记下来，取决于它相对断言的时序 ——
    // 于是同一份代码上一轮 CI 是绿的、下一轮就红了（连续两轮红在
    // plugin_e2e.mjs:84）。改成「先挂等待、再触发」，就不再靠运气。
    // catch 立刻挂上：否则超时时的 rejection 在 await 之前就成了「未处理的
    // promise 拒绝」，而 Node 默认会让进程带着它退出。
    const entryRequest = staff.page.waitForRequest(
      r => new URL(r.url()).pathname.startsWith(assetPrefix) && r.url().endsWith(entryFile)
        && !r.headers().authorization,
      { timeout: 20000 }).catch(() => null)
    await staff.page.goto(state.url + `/#/plugin/${normal.id}`)
    assert.match(main.headers()['content-security-policy'], /script-src 'self';/)
    assert.ok(!main.headers()['content-security-policy'].includes('unsafe-eval'))
    await staff.page.getByTestId('plugin-note').waitFor()
    await staff.page.getByRole('textbox', { name: '工作笔记' }).fill('浏览器签名插件往返验证')
    const created = staff.page.waitForResponse(r => r.url().endsWith(`/api/plugins/${normal.id}/notes`) && r.request().method() === 'POST')
    await staff.page.getByRole('button', { name: '保存笔记' }).click()
    assert.equal((await created).status(), 200)
    await staff.page.getByRole('listitem').filter({ hasText: '浏览器签名插件往返验证' }).waitFor()
    await staff.page.screenshot({ path: fileURLToPath(new URL('plugin-authorized.png', output)), fullPage: true })
    const entryReq = await entryRequest
    assert.ok(entryReq,
      `插件入口资源应当由浏览器以「不带 Authorization」的方式加载；` +
      `实际记录到的请求：${JSON.stringify(requests.map(r => ({ url: r.url, auth: r.auth })))}`)
    assert.ok(requests.some(r => r.url.includes(`/api/plugins/${normal.id}/notes`) && r.auth))
    assert.ok(requests.every(r => !/[?&](token|access_token)=/i.test(r.url)))
    const csv = state.packages[2]
    await staff.page.goto(state.url + `/#/plugin/${csv.id}`)
    await staff.page.getByTestId('csv-voucher').waitFor()
    const styled = () => staff.page.waitForFunction(() => {
      const root = document.querySelector('[data-testid="csv-voucher"]')
      return root && getComputedStyle(root).paddingTop === '24px'
    })
    await styled()
    const target = staff.page.getByRole('combobox', { name: '目标账套', exact: true })
    await target.selectOption(String(state.bookId))
    const debit = staff.page.getByRole('combobox', { name: '借方科目', exact: true })
    await debit.locator('option[value="1001"]').waitFor({ state: 'attached' })
    await debit.selectOption('1001')
    await staff.page.getByRole('combobox', { name: '贷方科目', exact: true }).selectOption({ index: 2 })
    const configSaved = staff.page.waitForResponse(r => r.url().includes('/_host/config/') && r.request().method() === 'PUT')
    await staff.page.getByRole('button', { name: '保存账套配置', exact: true }).click()
    assert.equal((await configSaved).status(), 200)
    await staff.page.getByLabel('上传 CSV 文件', { exact: true }).setInputFiles({ name: 'browser.csv', mimeType: 'text/csv',
      buffer: Buffer.from('date,amount,summary\n2026-03-02,12.50,浏览器第一笔\n2026-03-03,7.25,浏览器第二笔\n') })
    await staff.page.getByRole('button', { name: '上传文件', exact: true }).click()
    await staff.page.getByTestId('csv-state').filter({ hasText: 'UPLOADED' }).waitFor()
    await staff.page.getByRole('button', { name: '解析并生成预览', exact: true }).click()
    await staff.page.getByTestId('csv-state').filter({ hasText: 'PREVIEW_READY' }).waitFor()
    const batchText = await staff.page.getByTestId('csv-state').innerText()
    const batchId = batchText.match(/批次 ([a-f0-9]+)/)[1]
    await staff.page.getByRole('textbox', { name: '金额 1', exact: true }).fill('19.50')
    // 顶部切换到另一账套后，目标和未保存的调整仍留在插件页面。
    await staff.page.locator('.ctx-select').first().click()
    await staff.page.locator('li[role="option"]').filter({ hasText: /^切换演练账套$/ }).click()
    assert.equal(await target.inputValue(), String(state.bookId))
    assert.equal(await staff.page.getByRole('textbox', { name: '金额 1', exact: true }).inputValue(), '19.50')
    const edited = staff.page.waitForResponse(r => r.url().endsWith(`/imports/${batchId}/preview`) && r.request().method() === 'PUT')
    await staff.page.getByRole('button', { name: '保存调整后的预览', exact: true }).click()
    assert.equal((await edited).status(), 200)
    await staff.page.reload()
    await styled()
    await target.selectOption(String(state.bookId))
    await staff.page.getByRole('combobox', { name: '恢复批次', exact: true }).locator(`option[value="${batchId}"]`).waitFor({ state: 'attached' })
    await staff.page.getByRole('combobox', { name: '恢复批次', exact: true }).selectOption(batchId)
    await staff.page.getByTestId('csv-state').filter({ hasText: 'EDITING' }).waitFor()
    assert.equal(await staff.page.getByRole('textbox', { name: '金额 1', exact: true }).inputValue(), '19.50')
    await staff.page.getByRole('button', { name: '确认当前预览', exact: true }).click()
    await staff.page.getByTestId('csv-state').filter({ hasText: 'CONFIRMED' }).waitFor()
    const submitted = staff.page.waitForResponse(r => r.url().endsWith(`/imports/${batchId}/submit`))
    await staff.page.getByRole('button', { name: '整批提交', exact: true }).click()
    const committed = await submitted
    assert.equal(committed.status(), 200, await committed.text())
    const savedBatch = await committed.json()
    assert.equal(savedBatch.book_id, state.bookId)
    assert.equal(savedBatch.result.length, 2)
    await staff.page.getByTestId('csv-result').filter({ hasText: '记0001' }).waitFor()
    await styled()
    await staff.page.screenshot({ path: fileURLToPath(new URL('plugin-csv-submitted.png', output)), fullPage: true })
    const duplicate = await staff.context.request.post(state.url + `/api/plugins/${csv.id}/_host/imports/${batchId}/submit`, {
      headers: { Authorization: `Bearer ${token}` }, data: { revision: savedBatch.revision } })
    assert.deepEqual((await duplicate.json()).result, savedBatch.result)
    // 后续笔记恢复演练继续在原账套操作。
    await staff.page.locator('.ctx-select').first().click()
    await staff.page.locator('li[role="option"]').filter({ hasText: /^插件隔离演练账套$/ }).click()
    console.log('PASS CSV book config, real multipart upload, preview edit, global book switch preserves draft, refresh recovery, manual confirm, atomic submit and idempotent replay')
    // ───────────────────────────────────────── 共享卡对账：一张卡、两个账套、一份对账单
    // 这一段**不再跳过**：源码受 git 追踪，缺包就是「仓库坏了」，该红。
    await sharedcardScenario({ admin, staff, state, sharedcard })
    await staff.page.goto(state.url + `/#/plugin/${normal.id}`)
    await staff.page.getByTestId('plugin-note').waitFor()
    const outsider = await login('plugin-other')
    await outsider.page.goto(state.url + `/#/plugin/${normal.id}`)
    await outsider.page.waitForURL('**/#/books')
    assert.equal(await outsider.page.getByTestId('plugin-note').count(), 0)
    const otherToken = await outsider.page.evaluate(() => localStorage.getItem('cwq_token'))
    const refused = await outsider.context.request.get(state.url + `/api/plugins/${normal.id}/notes?book_id=${state.bookId}`, { headers: { Authorization: `Bearer ${otherToken}` } })
    assert.equal(refused.status(), 404)
    assert.equal((await refused.json()).detail.code, 'PLUGIN_NOT_FOUND_OR_UNAVAILABLE')
    // 管理员页面上一段被导航去看共享卡插件了 —— 授权名单在**扩展管理页**上，
    // 回去再点「管理用户」。
    await manager(admin.page)
    await grant(admin.page, normal.id, false)
    const oldToken = await staff.context.request.get(state.url + `/api/plugins/${normal.id}/notes?book_id=${state.bookId}`, { headers: { Authorization: `Bearer ${token}` } })
    assert.equal(oldToken.status(), 404)
    await staff.page.evaluate(() => window.dispatchEvent(new Event('focus')))
    await staff.page.waitForURL('**/#/books')
    assert.equal(await staff.page.locator(`link[href*="${normal.id}"]`).count(), 0)
    assert.equal(await staff.page.getByTestId('plugin-note').count(), 0)
    const tabs = await staff.page.evaluate(() => localStorage.getItem('cwq_tabs'))
    assert.ok(!tabs?.includes(`plugin:${normal.id}:`))
    await grant(admin.page, normal.id, true)
    await staff.page.goto(state.url + `/#/plugin/${normal.id}`)
    await staff.page.getByRole('listitem').filter({ hasText: '浏览器签名插件往返验证' }).waitFor()
    await staff.page.goto(state.url + `/#/plugin/${bad.id}`)
    await staff.page.getByRole('heading', { name: '扩展暂不可用' }).waitFor()
    await staff.page.screenshot({ path: fileURLToPath(new URL('plugin-fallback.png', output)), fullPage: true })
    await staff.page.goto(state.url + '/#/books')
    await staff.page.locator('aside.sidebar').waitFor()
    assert.ok(errors.every(message => message.includes('expected frontend failure')), errors.join('\n'))
    console.log('PASS native import without Bearer, protected API with Bearer, same-origin CSP, book write/read, unauthorized admin/other, live revoke/regrant, route/tab/style cleanup, failed module fallback')
  }
} catch (error) {
  for (const [index, context] of browser.contexts().entries()) {
    for (const [pageIndex, page] of context.pages().entries()) {
      await page.screenshot({ path: fileURLToPath(new URL(`plugin-failure-${phase}-${index}-${pageIndex}.png`, output)), fullPage: true }).catch(() => {})
    }
  }
  console.error('Browser errors:', errors)
  throw error
} finally { await browser.close() }
