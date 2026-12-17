/**
 * MCP 受控写入：Web 审核侧的前端行为测试。
 *
 * 没装 vitest/jest（理由见 mfa_login.test.mjs），这里用 vite 的 ssrLoadModule
 * 直接加载**真实源码**，零新依赖。
 *
 * 钉住的是行为，不是源码字符串：
 *   · 审核深链接的登录回跳只认本站审核路由（外站 / 别的路由一律拒）；
 *   · 两栏对照的差异、红字、合计（金额全程按整数分，不经浮点）；
 *   · 确认只发「看过的那份摘要 + 当前密码」，预览变了就不发；
 *   · 提交结果不明时**只查不重发**；
 *   · 确认接口成功会作废凭证列表那一路的业务缓存（页面不会停在旧列表）；
 *   · 提案详情不进应用级缓存（GET 必须回网络）。
 */
import { createServer } from 'vite'
import assert from 'node:assert/strict'

globalThis.localStorage = {
  _m: {},
  getItem(k) { return this._m[k] ?? null },
  setItem(k, v) { this._m[k] = String(v) },
  removeItem(k) { delete this._m[k] },
}
globalThis.sessionStorage = {
  _m: {},
  getItem(k) { return this._m[k] ?? null },
  setItem(k, v) { this._m[k] = String(v) },
  removeItem(k) { delete this._m[k] },
}
globalThis.location = { hash: '#/mcp-review/abcdefgh?book_id=12' }
globalThis.window = new EventTarget()

const vite = await createServer({
  server: { middlewareMode: true }, appType: 'custom', logLevel: 'error',
})
const {
  reviewRedirectPath, rememberReviewRedirect, consumeReviewRedirect, afterLoginPath,
} = await vite.ssrLoadModule('/src/utils/reviewRedirect.js')
const {
  compareVoucher, isRedAmount, operationLabel, plainVoucher, proposalCounts, voucherTotals,
} = await vite.ssrLoadModule('/src/utils/proposalDiff.js')
const {
  notifyBookChanged, onBookChanged, BOOK_CHANGE_STORAGE_KEY, EXTERNAL_CHANGE_EVENT,
} = await vite.ssrLoadModule('/src/utils/bookChangeBroadcast.js')
const { useProposalReview, blockedSummary } = await vite.ssrLoadModule('/src/composables/useProposalReview.js')
const { useDataVersionWatch } = await vite.ssrLoadModule('/src/composables/useDataVersionWatch.js')
const { http } = await vite.ssrLoadModule('/src/api/client.js')
const mcpProposals = await vite.ssrLoadModule('/src/api/mcpProposals.js')
const { default: queryCache } = await vite.ssrLoadModule('/src/data/queryCache.js')

let pass = 0
let fail = 0
const t = async (name, fn) => {
  try { await fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}
const wait = (ms = 0) => new Promise((resolve) => setTimeout(resolve, ms))
function deferred() {
  let resolve
  let reject
  const promise = new Promise((done, fail) => {
    resolve = done
    reject = fail
  })
  return { promise, resolve, reject }
}

// ---------------------------------------------------------------- 测试数据

const BASE_ENTRIES = [
  { subject_id: 1, subject_code: '660201', subject_name: '办公费', subject_year: 2026, direction: 'DEBIT', amount: '1000.00', summary: '采购' },
  { subject_id: 2, subject_code: '100201', subject_name: '银行存款', subject_year: 2026, direction: 'CREDIT', amount: '1000.00', summary: '采购' },
]

const snapshot = (over = {}) => ({
  voucher_date: '2026-11-10',
  voucher_no: '记0012',
  status: 'UNPOSTED',
  remark: '办公用品',
  attachments: 1,
  debit: '1000.00',
  credit: '1000.00',
  entries: BASE_ENTRIES.map((entry) => ({ ...entry })),
  ...over,
})

const updateOp = () => ({
  action: 'update_voucher',
  voucher_id: 88,
  before: snapshot(),
  after: snapshot({
    remark: '办公用品（调整）',
    debit: '1200.00',
    credit: '1200.00',
    entries: [
      { ...BASE_ENTRIES[0], amount: '1200.00' },
      { ...BASE_ENTRIES[1], amount: '1200.00' },
    ],
  }),
})

const createOp = () => ({
  action: 'create_voucher',
  voucher_id: null,
  before: null,
  after: snapshot({ voucher_no: null, entries: [{ ...BASE_ENTRIES[0], summary: '新增' }, { ...BASE_ENTRIES[1], summary: '新增' }] }),
})

const proposal = (over = {}) => ({
  id: 'abcdefgh',
  book_id: 12,
  book_name: '示例公司',
  period_code: '2026-11',
  token_name: 'Claude Desktop',
  status: 'PENDING',
  can_confirm: true,
  blocked_reason: '',
  preview_digest: 'digest-1',
  review_url: 'https://acct.example.invalid/#/mcp-review/abcdefgh?book_id=12',
  created_at: '2026-11-14T02:00:00+00:00',
  // 有效期相对「现在」算：写死一个时刻的话，测试过了那个点就自己变红。
  expires_at: new Date(Date.now() + 30 * 60 * 1000).toISOString(),
  reason: '用户要求把金额改成 1200',
  operations: [updateOp()],
  result: [],
  error: null,
  similar_proposals: [],
  ...over,
})

// ---------------------------------------------------------------- 登录回跳

console.log('== 审核深链接：登录回跳 ==')

await t('合法的审核链接归一成站内路径', () => {
  assert.equal(
    reviewRedirectPath('#/mcp-review/abcdefgh?book_id=12'),
    '/mcp-review/abcdefgh?book_id=12',
  )
  assert.equal(reviewRedirectPath('/mcp-review/abcdefgh'), '/mcp-review/abcdefgh')
})

await t('外站地址、别的路由、脏提案号一律拒（open redirect 关死）', () => {
  assert.equal(reviewRedirectPath('https://evil.example/#/mcp-review/abcdefgh?book_id=1'), null)
  assert.equal(reviewRedirectPath('//evil.example/mcp-review/abcdefgh'), null)
  assert.equal(reviewRedirectPath('/vouchers?book_id=1'), null)
  assert.equal(reviewRedirectPath('/mcp-review/../../etc/passwd'), null)
  assert.equal(reviewRedirectPath('/mcp-review/abc'), null, '提案号太短也放过了')
  assert.equal(reviewRedirectPath('/mcp-review/abcdefgh?book_id=0'), null)
  assert.equal(
    reviewRedirectPath('/mcp-review/abcdefgh?book_id=1&next=https://evil.example'),
    null,
    '夹带别的参数 —— 回跳目标又由 URL 决定了',
  )
})

await t('记一次、回一次，用完即清；不是审核页就不记', () => {
  sessionStorage._m = {}
  assert.equal(rememberReviewRedirect('#/mcp-review/abcdefgh?book_id=12'), true)
  assert.equal(consumeReviewRedirect(), '/mcp-review/abcdefgh?book_id=12')
  assert.equal(consumeReviewRedirect(), null, '回跳目标被重复消费了')
  assert.equal(afterLoginPath(), '/books')
  assert.equal(rememberReviewRedirect('#/vouchers'), false)
  assert.equal(afterLoginPath(), '/books')
})

// ---------------------------------------------------------------- 双栏对照

console.log('')
console.log('== 双栏对照：差异 / 红字 / 合计 ==')

await t('新增：左栏明说尚不存在，分录逐行都是“新增”', () => {
  const diff = compareVoucher({ action: 'create_voucher', before: null, after: snapshot() })
  assert.equal(diff.create, true)
  assert.ok(diff.fields.every((field) => field.before === ''), '新增时左栏不该有值')
  assert.ok(diff.entries.every((row) => row.state === 'added'))
  assert.equal(operationLabel({ action: 'create_voucher' }), '新增凭证')
})

await t('修改：变了的字段被标出来，没变的不标', () => {
  const diff = compareVoucher(updateOp())
  const remark = diff.fields.find((field) => field.key === 'remark')
  const date = diff.fields.find((field) => field.key === 'voucher_date')
  assert.equal(remark.changed, true)
  assert.equal(date.changed, false)
  const debitTotal = diff.fields.find((field) => field.key === 'debit_total')
  assert.equal(debitTotal.changed, true)
  assert.equal(debitTotal.after, '1,200.00')
})

await t('分录按行对位：改动的行标出改在哪个字段', () => {
  const diff = compareVoucher(updateOp())
  assert.equal(diff.entries.length, 2)
  assert.deepEqual(diff.entries[0].changedFields, ['金额'])
  assert.equal(diff.entries[0].state, 'changed')
})

await t('分录增删：新增行 / 删除行各有自己的状态', () => {
  const diff = compareVoucher({
    action: 'update_voucher',
    before: snapshot(),
    after: snapshot({ entries: [BASE_ENTRIES[0]] }),
  })
  assert.equal(diff.entries[0].state, 'same')
  assert.equal(diff.entries[1].state, 'removed')
})

await t('红字：负数是红字，正数不是', () => {
  assert.equal(isRedAmount('-1.00'), true)
  assert.equal(isRedAmount('1.00'), false)
  assert.equal(isRedAmount('-0.01'), true)
})

await t('合计按整数分算，18 位金额一个字节都不丢', () => {
  const big = snapshot({
    entries: [
      { ...BASE_ENTRIES[0], amount: '999999999999999999.99' },
      { ...BASE_ENTRIES[1], amount: '999999999999999999.99' },
    ],
  })
  assert.equal(voucherTotals(big).debit, '999,999,999,999,999,999.99')
  const diff = compareVoucher({ action: 'create_voucher', before: null, after: big })
  assert.equal(diff.totals.after.debit, '999,999,999,999,999,999.99')
})

await t('提案计数：新增几张、修改几张、删除几张', () => {
  assert.deepEqual(
    proposalCounts({ operations: [updateOp(), createOp()] }),
    { total: 2, create: 1, update: 1, delete: 0 },
  )
  assert.deepEqual(
    proposalCounts({
      operations: [
        updateOp(),
        createOp(),
        { action: 'delete_voucher', voucher_id: 99, before: snapshot(), after: null },
      ],
    }),
    { total: 3, create: 1, update: 1, delete: 1 },
  )
})

await t('首期凭证提案合并删凭证：左栏原凭证全删，右栏标删除', () => {
  const plain = plainVoucher({
    action: 'delete_voucher',
    voucher_id: 88,
    before: snapshot({ voucher_no: '记0012' }),
    after: null,
  })
  assert.equal(plain.remove, true)
  assert.equal(plain.create, false)
  assert.equal(plain.title, '删除一张凭证')
  assert.equal(plain.periodCode, '2026-11')
  assert.equal(plain.total.before, '1,000.00')
  assert.equal(plain.total.after, '')
  assert.ok(plain.rows.every((row) => row.state === 'removed'))
  assert.equal(operationLabel({ action: 'delete_voucher' }), '删除凭证')
})

await t('辅助核算项（aux_ref）变动会被识别并标出', () => {
  const plain = plainVoucher({
    action: 'update_voucher',
    voucher_id: 88,
    before: snapshot({
      entries: [
        { ...BASE_ENTRIES[0], aux_ref: { customer: '客户A' } },
        BASE_ENTRIES[1],
      ],
    }),
    after: snapshot({
      entries: [
        { ...BASE_ENTRIES[0], aux_ref: { customer: '客户B' } },
        BASE_ENTRIES[1],
      ],
    }),
  })
  assert.equal(plain.rows[0].auxChanged, true)
  assert.equal(plain.rows[0].before.auxText, 'customer: 客户A')
  assert.equal(plain.rows[0].after.auxText, 'customer: 客户B')
  assert.equal(plain.rows[1].auxChanged, false)
  assert.equal(plain.changedCount, 1)
})

console.log('')
console.log('== 「给人看」的口径：借方贷方、差额、借贷平不平 ==')

await t('改成大白话：科目名 + 借方/贷方 + 金额，差额由系统算好', () => {
  const plain = plainVoucher(updateOp())
  assert.equal(plain.title, '修改一张凭证')
  assert.equal(plain.create, false)
  assert.equal(plain.rows.length, 2)
  assert.equal(plain.rows[0].before.subject, '办公费')
  assert.equal(plain.rows[0].before.dir, '借')
  assert.equal(plain.rows[1].after.dir, '贷')
  assert.equal(plain.rows[0].after.amount, '1,200.00')
  assert.equal(plain.rows[0].amountChanged, true)
  assert.equal(plain.rows[0].delta, '+200.00', '差额没算出来 —— 用户要自己做减法')
  assert.deepEqual(
    [plain.rows[0].subjectChanged, plain.rows[0].amountChanged, plain.rows[0].summaryChanged],
    [false, true, false],
    '改在哪一处没标出来 —— 只靠颜色标记，色弱用户读不出来',
  )
  assert.equal(plain.total.before, '1,000.00')
  assert.equal(plain.total.after, '1,200.00')
  assert.equal(plain.total.delta, '+200.00')
  assert.equal(plain.total.balanced, true, '借贷不平却没报出来')
  assert.equal(plain.remark.changed, true)
  assert.equal(plain.changedCount, 3, '改了几处没算对')
})

await t('跨月改日期：确认时才生成的凭证号不算「改了」', () => {
  // 跨月改日期时后端不给新号（确认时按目标期间重发），after.voucher_no 是空的。
  // 那一行页面上根本不展示，不能把它算成一处改动。
  const plain = plainVoucher({
    action: 'update_voucher',
    voucher_id: 88,
    before: snapshot(),
    after: snapshot({ voucher_no: null, voucher_date: '2026-12-02' }),
  })
  assert.equal(plain.voucherNo, '')
  assert.equal(plain.dateChanged, true)
  assert.equal(plain.changedCount, 1, '空凭证号被多算成一处改动了')
})


await t('换了科目：金额没动也要标出来（只靠颜色用户读不出来）', () => {
  const plain = plainVoucher({
    action: 'update_voucher',
    before: snapshot(),
    after: snapshot({
      entries: [
        { ...BASE_ENTRIES[0], subject_id: 9, subject_name: '差旅费' },
        BASE_ENTRIES[1],
      ],
    }),
  })
  assert.equal(plain.rows[0].subjectChanged, true, '换了科目却没标出来')
  assert.equal(plain.rows[0].amountChanged, false)
  assert.equal(plain.rows[0].before.subject, '办公费')
  assert.equal(plain.rows[0].after.subject, '差旅费')
  assert.equal(plain.rows[0].delta, '', '金额没变却给了差额')
})

await t('新增：左栏空、右栏全是新增行；合计照样平', () => {
  const plain = plainVoucher(createOp())
  assert.equal(plain.create, true)
  assert.equal(plain.title, '新增一张凭证')
  assert.equal(plain.total.before, '')
  assert.ok(plain.rows.every((row) => row.state === 'added'))
  assert.equal(plain.total.balanced, true)
})

await t('AI 能改的头字段（日期、备注）变了就得显出来 —— 藏起来等于让人确认没看过的内容', () => {
  const plain = plainVoucher({
    action: 'update_voucher',
    before: snapshot(),
    after: snapshot({ voucher_date: '2026-11-20' }),
  })
  assert.equal(plain.dateChanged, true)
  assert.equal(plain.dateBefore, '2026-11-10')
  assert.equal(plain.date, '2026-11-20')
  const unchanged = plainVoucher(updateOp())
  assert.equal(unchanged.dateChanged, false, '没变的日期不该冒出来')
  assert.equal(unchanged.remark.changed, true)
})

await t('借贷不平：合计那一行要说出来', () => {
  const plain = plainVoucher({
    action: 'update_voucher',
    before: snapshot(),
    after: snapshot({
      debit: '1200.00',
      credit: '1000.00',
      entries: [
        { ...BASE_ENTRIES[0], amount: '1200.00' },
        BASE_ENTRIES[1],
      ],
    }),
  })
  assert.equal(plain.total.balanced, false)
})

await t('分录重排只标顺序，不制造金额变化或差额', () => {
  const before = snapshot({ entries: [
    { ...BASE_ENTRIES[0], amount: '100.00' },
    { ...BASE_ENTRIES[0], subject_id: 3, subject_name: '差旅费', amount: '200.00' },
    { ...BASE_ENTRIES[1], amount: '300.00' },
  ] })
  const plain = plainVoucher({ action: 'update_voucher', before,
    after: { ...before, entries: [before.entries[1], before.entries[0], before.entries[2]] } })
  assert.equal(plain.changedCount, 0)
  assert.equal(plain.orderChanged, true)
  assert.ok(plain.rows.every((r) => r.state === 'same' && !r.delta))
  assert.deepEqual(plain.rows.map((r) => r.after.subject), ['差旅费', '办公费', '银行存款'])
})

await t('删除中间分录并补平贷方，不把差旅费误配成银行存款', () => {
  const before = snapshot({ entries: [
    { ...BASE_ENTRIES[0], amount: '100.00' },
    { ...BASE_ENTRIES[0], subject_id: 3, subject_name: '差旅费', amount: '200.00' },
    { ...BASE_ENTRIES[1], amount: '300.00' },
  ] })
  const plain = plainVoucher({ action: 'update_voucher', before,
    after: { ...before, entries: [before.entries[0], { ...before.entries[2], amount: '100.00' }] } })
  assert.equal(plain.changedCount, 2)
  const bank = plain.rows.find((r) => r.after?.subject === '银行存款')
  assert.equal(bank.before.subject, '银行存款')
  assert.equal(bank.delta, '-200.00')
  assert.equal(plain.rows.find((r) => r.state === 'removed').before.subject, '差旅费')
  assert.equal(plain.total.balanced, true)
})

await t('重复科目的分录不能唯一配对时展示增删，不猜差额', () => {
  const before = snapshot({ entries: [
    { ...BASE_ENTRIES[0], amount: '100.00' },
    { ...BASE_ENTRIES[0], amount: '200.00' },
    { ...BASE_ENTRIES[1], amount: '300.00' },
  ] })
  const after = { ...before, entries: [
    { ...BASE_ENTRIES[0], amount: '300.00' }, before.entries[2],
  ] }
  const plain = plainVoucher({ action: 'update_voucher', before, after })
  assert.ok(plain.rows.filter((r) => r.before?.subject === '办公费' || r.after?.subject === '办公费')
    .every((r) => !r.delta && (r.state === 'added' || r.state === 'removed')))
  assert.equal(plain.rows.filter((r) => r.state === 'removed').length, 2)
  assert.equal(plain.rows.filter((r) => r.state === 'added').length, 1)
})

await t('只改方向与清空摘要也有独立的变化标记', () => {
  const op = { action: 'update_voucher', before: snapshot(), after: snapshot({
    entries: BASE_ENTRIES.map((r) => ({ ...r,
      direction: r.direction === 'DEBIT' ? 'CREDIT' : 'DEBIT', summary: '' })),
  }) }
  const plain = plainVoucher(op)
  assert.ok(plain.rows.every((r) => r.directionChanged && r.summaryChanged && !r.amountChanged && !r.delta))
  assert.equal(plain.total.balanced, true)
  assert.equal(plain.changedCount, 2)
})

await t('附单据张数不上页：快照里有也不显示，也不进修改计数', () => {
  const op = createOp()
  op.after.attachments = 3
  const plain = plainVoucher(op)
  assert.equal(plain.attachments, undefined, '小公司不看张数，这一行不该再出现')
  assert.equal(plain.changedCount, 0)
})

// ---------------------------------------------------------------- 跨标签页

console.log('')
console.log('== 跨标签页通知 ==')

await t('另一条订阅收得到；同一条消息经两条通道只交付一次', async () => {
  const received = []
  const off = onBookChanged((payload) => received.push(payload))
  try {
    notifyBookChanged(12, 'mcp-proposal')
    await wait(40)
    assert.equal(received.length, 1, 'BroadcastChannel 没有送达（或送重了）')
    assert.equal(received[0].bookId, 12)
    // storage 那条通道再送一次同一条消息（at 相同）—— 不该再交付
    const last = localStorage.getItem(BOOK_CHANGE_STORAGE_KEY)
    window.dispatchEvent(Object.assign(new Event('storage'), {
      key: BOOK_CHANGE_STORAGE_KEY, newValue: last,
    }))
    await wait(10)
    assert.equal(received.length, 1, '同一条变更被交付了两次')
  } finally {
    off()
  }
})

// ---------------------------------------------------------------- 审核行为

console.log('')
console.log('== 审核页行为：确认 / 驳回 / 结果不明 ==')

function stubHttp(routes) {
  const calls = []
  const realGet = http.get
  const realPost = http.post
  const reply = (method, url, body) => {
    calls.push({ method, url, body })
    const handler = routes[`${method} ${url}`]
    if (!handler) {
      return Promise.reject(Object.assign(new Error(`未预期的接口：${method} ${url}`), {
        response: { status: 404, data: { detail: '未预期的接口' } },
      }))
    }
    const out = handler(body, calls)
    if (out && out.__error) return Promise.reject(out.__error)
    return Promise.resolve({ data: out, status: 200, statusText: 'OK', headers: {} })
  }
  http.get = (url, config) => reply('GET', url, null)
  http.post = (url, body) => reply('POST', url, body)
  return {
    calls,
    count(method, url) { return calls.filter((c) => c.method === method && c.url === url).length },
    restore() { http.get = realGet; http.post = realPost },
  }
}

const DETAIL = '/books/12/mcp-proposals/abcdefgh'
const CONFIRM = `${DETAIL}/confirm`
const REJECT = `${DETAIL}/reject`

function freshReview(options = {}) {
  return useProposalReview(12, 'abcdefgh', {
    pollMs: 60_000,
    recoverAttempts: 1,
    recoverWaitMs: 0,
    ...options,
  })
}

await t('加载：详情落进页面', async () => {
  const stub = stubHttp({ [`GET ${DETAIL}`]: () => proposal() })
  const review = freshReview({})
  try {
    await review.load()
    assert.equal(review.proposal.value.id, 'abcdefgh')
    assert.equal(review.status.value, 'PENDING')
    assert.equal(review.canConfirm.value, true)
  } finally { stub.restore(); review.stop() }
})

await t('换一张提案：重取那一张，不沿用上一张的摘要', async () => {
  const other = '/books/12/mcp-proposals/zzzzzzzz'
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(),
    [`GET ${other}`]: () => proposal({ id: 'zzzzzzzz', preview_digest: 'digest-2' }),
  })
  const review = freshReview({})
  try {
    await review.load()
    assert.equal(review.proposal.value.id, 'abcdefgh')
    await review.retarget(12, 'zzzzzzzz')
    assert.equal(review.proposal.value.id, 'zzzzzzzz', '还显示着上一张提案')
    assert.equal(review.proposal.value.preview_digest, 'digest-2')
    assert.equal(stub.count('GET', other), 1)
  } finally { stub.restore(); review.stop() }
})

await t('文案：已执行/已驳回不算「系统校验未通过」', () => {
  assert.equal(blockedSummary(proposal()), '', '待审且可确认时不该有阻塞原因')
  assert.equal(
    blockedSummary(proposal({ status: 'APPLIED', can_confirm: false,
      blocked_reason: '提案状态为 APPLIED' })),
    '',
    '已执行是正常结局，不能报成校验失败')
  assert.equal(
    blockedSummary(proposal({ status: 'REJECTED', can_confirm: false,
      blocked_reason: '提案状态为 REJECTED' })),
    '',
    '已驳回是正常结局，不能报成校验失败')
  assert.equal(
    blockedSummary(proposal({ status: 'STALE', can_confirm: false,
      blocked_reason: '原凭证内容已变化' })),
    '原凭证内容已变化',
    '失效是真正的阻塞，原因要留着')
})

await t('确认：只发“看过的那份摘要 + 当前密码”，不带修改载荷', async () => {
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(),
    [`POST ${CONFIRM}`]: () => proposal({ status: 'APPLIED', can_confirm: false, result: [snapshot()] }),
  })
  const review = freshReview({})
  try {
    await review.load()
    const result = await review.confirm('my-password')
    assert.equal(result.ok, true)
    const sent = stub.calls.find((c) => c.method === 'POST')
    assert.equal(sent.url, CONFIRM)
    assert.deepEqual(Object.keys(sent.body).sort(), ['password', 'preview_digest'])
    assert.equal(sent.body.preview_digest, 'digest-1')
    assert.equal(sent.body.password, 'my-password')
    assert.equal(review.terminal.value, true)
    assert.equal(review.canConfirm.value, false, '已执行完的提案还能再确认')
  } finally { stub.restore(); review.stop() }
})

await t('确认前重验：摘要变了就**不发**确认，并亮“原预览已失效”', async () => {
  let digest = 'digest-1'
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal({ preview_digest: digest }),
    [`POST ${CONFIRM}`]: () => proposal({ status: 'APPLIED' }),
  })
  const review = freshReview({})
  try {
    await review.load()
    digest = 'digest-2' // 服务端内容变了（AI 重提 / 别人改了）
    const result = await review.confirm('pw')
    assert.equal(result.ok, false)
    assert.equal(result.reason, 'stale')
    assert.equal(stub.count('POST', CONFIRM), 0, '预览已经变了还把确认发出去了')
    assert.equal(review.staleDetected.value, true)
    assert.equal(review.canConfirm.value, false)
    assert.equal(review.proposal.value.preview_digest, 'digest-1',
      '页面被悄悄换成了没看过的那份预览')
  } finally { stub.restore(); review.stop() }
})

await t('不可确认（例如已被别人驳回）：确认不发请求，状态照实更新', async () => {
  let state = { can_confirm: true, status: 'PENDING' }
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal({ ...state }),
    [`POST ${CONFIRM}`]: () => proposal({ status: 'APPLIED' }),
  })
  const review = freshReview({})
  try {
    await review.load()
    state = { can_confirm: false, status: 'REJECTED' }
    const result = await review.confirm('pw')
    assert.equal(result.ok, false)
    assert.equal(stub.count('POST', CONFIRM), 0)
    assert.equal(review.terminal.value, true)
  } finally { stub.restore(); review.stop() }
})

await t('密码为空：本地就拦住，不发确认', async () => {
  const stub = stubHttp({ [`GET ${DETAIL}`]: () => proposal() })
  const review = freshReview({})
  try {
    await review.load()
    const result = await review.confirm('')
    assert.equal(result.reason, 'password')
    assert.equal(stub.count('POST', CONFIRM), 0)
  } finally { stub.restore(); review.stop() }
})

await t('终态提案：确认与驳回都不再执行', async () => {
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal({ status: 'APPLIED', can_confirm: false }),
    [`POST ${CONFIRM}`]: () => proposal({ status: 'APPLIED' }),
    [`POST ${REJECT}`]: () => proposal({ status: 'REJECTED' }),
  })
  const review = freshReview({})
  try {
    await review.load()
    assert.equal((await review.confirm('pw')).reason, 'terminal')
    assert.equal((await review.reject()).reason, 'terminal')
    assert.equal(stub.count('POST', CONFIRM), 0)
    assert.equal(stub.count('POST', REJECT), 0)
  } finally { stub.restore(); review.stop() }
})

await t('驳回：只带预览摘要，不带密码', async () => {
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(),
    [`POST ${REJECT}`]: () => proposal({ status: 'REJECTED', can_confirm: false }),
  })
  const review = freshReview({})
  try {
    await review.load()
    const result = await review.reject()
    assert.equal(result.ok, true)
    const sent = stub.calls.find((c) => c.method === 'POST')
    assert.deepEqual(sent.body, { preview_digest: 'digest-1' })
    assert.equal(review.terminal.value, true)
  } finally { stub.restore(); review.stop() }
})

await t('结果不明（断网/超时）：只查不重发，并说清「没核实到」', async () => {
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(),
    [`POST ${CONFIRM}`]: () => ({ __error: new Error('Network Error') }),
  })
  const review = freshReview({})
  try {
    await review.load()
    const result = await review.confirm('pw')
    assert.equal(result.ok, false)
    assert.equal(result.reason, 'unknown')
    assert.equal(stub.count('POST', CONFIRM), 1, '结果不明时又发了一次确认')
    assert.ok(stub.count('GET', DETAIL) >= 2, '没有去查权威状态')
    // 短核实用完了还是没结论：**按钮要能再用**。
    // 以前 verifying 一直为真 → 「不用改」「确认保存」两颗全灰，
    // 页面看着像死了，用户除了刷新没别的办法。
    assert.equal(review.verifying.value, false,
      '短核实已经放弃了，页面还锁着 —— 两颗按钮全灰，用户看着像卡死了')
    assert.equal(review.stateUnknown.value, true, '没把「没核实到」摆出来')
    assert.equal(review.canConfirm.value, true, '确认按钮被锁死了')
  } finally { stub.restore(); review.stop() }
})

await t('状态没核实到：摆出「重新加载」的路，页面不是死路', async () => {
  // 页面加载得好好的，**确认前那次状态查询**才断网 —— 压根没走到确认那一步。
  let calls = 0
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => {
      calls += 1
      return calls === 1 ? proposal() : { __error: new Error('Network Error') }
    },
    [`POST ${CONFIRM}`]: () => proposal({ status: 'APPLIED' }),
  })
  const review = freshReview({})
  try {
    await review.load()
    const result = await review.confirm('pw')
    assert.equal(result.ok, false)
    assert.equal(result.reason, 'stale')
    assert.equal(stub.count('POST', CONFIRM), 0, '状态都没核实到就把确认发出去了')
    assert.equal(review.stateUnknown.value, true, '没说清「状态没核实到」')
  } finally { stub.restore(); review.stop() }
})

await t('读到权威状态后，「没核实到」撤掉', async () => {
  // 状态不明之后，下一次权威读取拿到答案 → 那句提示就不该一直挂着。
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(),
    [`POST ${CONFIRM}`]: () => ({ __error: new Error('Network Error') }),
  })
  const review = freshReview({ recoverAttempts: 1, recoverWaitMs: 0 })
  try {
    await review.load()
    await review.confirm('pw')
    assert.equal(review.stateUnknown.value, true)
    await review.load()
    assert.equal(review.stateUnknown.value, false, '已经读到权威状态了，还挂着「没核实到」')
  } finally { stub.restore(); review.stop() }
})

await t('前置查询撞 5xx：同样是**没核实到**（网关没给状态，不是权威答复）', async () => {
  let calls = 0
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => {
      calls += 1
      if (calls === 1) return proposal()
      return { __error: Object.assign(new Error('Bad Gateway'), {
        response: { status: 502, data: { detail: '网关错误' } },
      }) }
    },
    [`POST ${CONFIRM}`]: () => proposal({ status: 'APPLIED' }),
  })
  const review = freshReview({})
  try {
    await review.load()
    const result = await review.confirm('pw')
    assert.equal(result.reason, 'stale')
    assert.equal(stub.count('POST', CONFIRM), 0)
    // 502 有 response，但服务端**并没有给出提案状态** —— 按「有没有 response」
    // 分流就会漏掉这一支，提示又指向一个不存在的按钮。
    assert.equal(review.stateUnknown.value, true, '5xx 被当成了「服务端给了权威答复」')
  } finally { stub.restore(); review.stop() }
})

await t('没核实到之后**再点一次确认**：只查不重发，查出来是已执行就按恢复算', async () => {
  let applied = false
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => (applied
      ? proposal({ status: 'APPLIED', can_confirm: false })
      : proposal()),
    [`POST ${CONFIRM}`]: () => ({ __error: new Error('Network Error') }),
  })
  const review = freshReview({ recoverAttempts: 1, recoverWaitMs: 0 })
  try {
    await review.load()
    await review.confirm('pw')            // 回执丢了
    assert.equal(review.stateUnknown.value, true)
    applied = true                        // 服务端其实执行了
    const again = await review.confirm('pw')   // 人再点一次
    assert.equal(again.ok, true, '已经是已执行了，却没按恢复算')
    assert.equal(again.recovered, true)
    assert.equal(stub.count('POST', CONFIRM), 1, '第二次又发了一次确认请求')
    assert.equal(review.stateUnknown.value, false, '读到权威状态了，「没核实到」还挂着')
  } finally { stub.restore(); review.stop() }
})

await t('没核实到之后**驳回**仍然可用，成功后提示跟着撤掉', async () => {
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(),
    [`POST ${CONFIRM}`]: () => ({ __error: new Error('Network Error') }),
    [`POST ${REJECT}`]: () => proposal({ status: 'REJECTED', can_confirm: false }),
  })
  const review = freshReview({ recoverAttempts: 1, recoverWaitMs: 0 })
  try {
    await review.load()
    await review.confirm('pw')
    assert.equal(review.stateUnknown.value, true)
    const result = await review.reject()
    assert.equal(result.ok, true, '没核实到就把驳回也锁死了')
    assert.equal(review.stateUnknown.value, false)
  } finally { stub.restore(); review.stop() }
})

await t('权威答复「现在不能确认」时，「没核实到」也得撤掉（别盖住真正的原因）', async () => {
  // 先撞一次 5xx（状态没核实到），接着服务端正常回话、只是说这张现在不能确认
  // （比如受控写入被紧急关闭）。那是**有答案**的，「没核实到」不能继续挂着 ——
  // 否则真正的阻塞原因被一条含糊的提示盖住。
  let calls = 0
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => {
      calls += 1
      if (calls === 1) return proposal()
      if (calls === 2) {
        return { __error: Object.assign(new Error('Bad Gateway'), {
          response: { status: 502, data: { detail: '网关错误' } },
        }) }
      }
      return proposal({ status: 'PENDING', can_confirm: false })
    },
    [`POST ${CONFIRM}`]: () => proposal({ status: 'APPLIED' }),
  })
  const review = freshReview({})
  try {
    await review.load()
    await review.confirm('pw')
    assert.equal(review.stateUnknown.value, true)
    await review.confirm('pw')
    assert.equal(review.stateUnknown.value, false, '服务端已经答复了，还挂着「没核实到」')
    assert.equal(stub.count('POST', CONFIRM), 0)
  } finally { stub.restore(); review.stop() }
})

await t('结果不明但查到了已执行：按恢复处理，仍不重发', async () => {
  let status = 'PENDING'
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal({ status, can_confirm: status === 'PENDING' }),
    [`POST ${CONFIRM}`]: () => {
      status = 'APPLIED' // 服务端其实执行了，只是响应没回来
      return { __error: new Error('Network Error') }
    },
  })
  const review = freshReview({ pollMs: 60_000, recoverAttempts: 2, recoverWaitMs: 0 })
  try {
    await review.load()
    const result = await review.confirm('pw')
    assert.equal(result.ok, true)
    assert.equal(result.recovered, true)
    assert.equal(stub.count('POST', CONFIRM), 1)
    assert.equal(review.terminal.value, true)
  } finally { stub.restore(); review.stop() }
})

await t('结果不明但查到了已驳回：**不算**保存成功（账没动）', async () => {
  let status = 'PENDING'
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal({ status, can_confirm: status === 'PENDING' }),
    [`POST ${CONFIRM}`]: () => {
      status = 'REJECTED' // 服务端没执行（别处驳回了），响应没回来
      return { __error: new Error('Network Error') }
    },
  })
  const review = freshReview({ pollMs: 60_000, recoverAttempts: 2, recoverWaitMs: 0 })
  try {
    await review.load()
    const result = await review.confirm('pw')
    assert.equal(result.ok, false, '没保存却说成功 —— 用户会以为账已经改了')
    assert.equal(result.reason, 'not-applied')
    assert.equal(stub.count('POST', CONFIRM), 1)
  } finally { stub.restore(); review.stop() }
})

await t('服务端明确拒绝（409）：把权威状态拉回来，不自动重试', async () => {
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(),
    [`POST ${CONFIRM}`]: () => ({
      __error: Object.assign(new Error('conflict'), {
        response: { status: 409, data: { detail: '预览已失效' } },
      }),
    }),
  })
  const review = freshReview({})
  try {
    await review.load()
    const result = await review.confirm('pw')
    assert.equal(result.ok, false)
    assert.equal(result.reason, 'rejected')
    assert.equal(stub.count('POST', CONFIRM), 1)
  } finally { stub.restore(); review.stop() }
})

await t('切回前台自动重验；停止后不再发请求', async () => {
  const stub = stubHttp({ [`GET ${DETAIL}`]: () => proposal() })
  const review = freshReview({})
  try {
    await review.load()
    const before = stub.count('GET', DETAIL)
    review.start()
    window.dispatchEvent(new Event('focus'))
    await wait(10)
    assert.ok(stub.count('GET', DETAIL) > before, '切回前台没有重验状态')
    review.stop()
    const settled = stub.count('GET', DETAIL)
    window.dispatchEvent(new Event('focus'))
    await wait(10)
    assert.equal(stub.count('GET', DETAIL), settled, '停止之后还在发请求')
  } finally { stub.restore(); review.stop() }
})

await t('401 重登：先把审核页地址记下来，再跳登录页（不会把人丢回账本列表）', async () => {
  sessionStorage._m = {}
  const original = globalThis.location
  globalThis.location = { hash: '#/mcp-review/abcdefgh?book_id=12' }
  const adapter = stubAdapterStatus(401)
  try {
    await http.get('/books/12/mcp-proposals/abcdefgh', { cache: false }).catch(() => {})
    assert.equal(globalThis.location.hash, '#/login', '401 之后没有跳登录页')
    assert.equal(consumeReviewRedirect(), '/mcp-review/abcdefgh?book_id=12',
      '登录后回跳目标丢了 —— 审核链接再也回不去')
  } finally {
    adapter.restore()
    globalThis.location = original
  }
})

console.log('')
console.log('== 缓存：确认后的作废与提案详情不进缓存 ==')

/** 一切请求都回同一个失败状态码（走真实响应拦截器）。 */
function stubAdapterStatus(status) {
  const real = http.defaults.adapter
  http.defaults.adapter = (config) => Promise.reject(Object.assign(new Error('request failed'), {
    config,
    response: { status, statusText: 'Error', headers: {}, data: { detail: 'unauthorized' } },
  }))
  return { restore() { http.defaults.adapter = real } }
}
function freshCacheContext() {
  queryCache._resetForTests()
  localStorage._m = {}
  localStorage.setItem('cwq_token', 'tok-1')
  localStorage.setItem('cwq_user', JSON.stringify({ id: 1, username: 'clerk' }))
  localStorage.setItem('cwq_book', '12')
}

/** 假的 axios 适配器：走**真实的拦截器**（作废逻辑就在那一层）。 */
function stubAdapter() {
  const calls = []
  const real = http.defaults.adapter
  let version = 1
  http.defaults.adapter = (config) => {
    const method = String(config.method || 'get').toUpperCase()
    calls.push({ method, url: config.url })
    if (method === 'GET') {
      return Promise.resolve({
        data: { version, items: [] }, status: 200, statusText: 'OK', headers: {}, config,
      })
    }
    version += 1
    return Promise.resolve({
      data: { ok: true, version }, status: 200, statusText: 'OK', headers: {}, config,
    })
  }
  return {
    calls,
    countGets(url) { return calls.filter((c) => c.method === 'GET' && c.url === url).length },
    restore() { http.defaults.adapter = real },
  }
}

await t('确认成功：按业务标签作废这本账的缓存（凭证列表不会停在旧值）', async () => {
  freshCacheContext()
  const adapter = stubAdapter()
  const realInvalidate = queryCache.invalidate
  const seen = []
  queryCache.invalidate = (options) => {
    seen.push(options)
    return realInvalidate.call(queryCache, options)
  }
  try {
    // 先让凭证列表这一路进一次缓存（标签 vouchers / book:12 就在这一步记下）
    await http.get('/books/12/vouchers')
    await http.post('/books/12/mcp-proposals/abcdefgh/confirm', {
      preview_digest: 'digest-1', password: 'pw',
    })
    const hit = seen.find((options) => Array.isArray(options.tags)
      && options.tags.includes('vouchers') && options.bookId === 12)
    assert.ok(hit, '确认写入之后没有按业务标签作废缓存 —— 页面会停在旧列表上')
    assert.ok(hit.tags.includes('ledger') && hit.tags.includes('reports'),
      '作废标签不全：账簿 / 报表仍会显示旧数')
  } finally {
    queryCache.invalidate = realInvalidate
    adapter.restore()
  }
})

await t('提案详情/列表：每次都回网络（no-store，不进应用级缓存）', async () => {
  freshCacheContext()
  const adapter = stubAdapter()
  const url = '/books/12/mcp-proposals/abcdefgh'
  try {
    await mcpProposals.getProposal(12, 'abcdefgh')
    await mcpProposals.getProposal(12, 'abcdefgh')
    assert.equal(adapter.countGets(url), 2, '提案详情被应用级缓存了 —— 可能拿旧预览去确认')
  } finally { adapter.restore() }
})

// ---------------------------------------------------------------- 版本轮询

console.log('')
console.log('== 跨浏览器：最小版本轮询 ==')

const { createRenderer, ref } = await import('vue')
const nodeOps = {
  insert(child, parent) { (parent.children ||= []).push(child) },
  remove() {},
  createElement: (tag) => ({ tag, children: [] }),
  createText: (text) => ({ text }),
  createComment: (text) => ({ comment: text }),
  setText(node, text) { node.text = text },
  setElementText(node, text) { node.text = text },
  parentNode: (node) => node.parent ?? null,
  nextSibling: () => null,
  querySelector: () => null,
  setScopeId() {},
  patchProp() {},
}
const { createApp } = createRenderer(nodeOps)

/** 挂一个只跑版本轮询的组件，把 check 交出来手动调（测试不等真的 30 秒）。 */
function mountVersionWatch(getBookId, enabled) {
  let api = null
  const app = createApp({
    setup() {
      api = useDataVersionWatch(getBookId, { enabled, intervalMs: 3_600_000 })
      return () => null
    },
  })
  const root = { tag: 'root', children: [] }
  app.mount(root)
  return { api, unmount: () => app.unmount() }
}

await t('版本变了：作废这本账的缓存并派「外部变更」；没变就什么都不做', async () => {
  freshCacheContext()
  let version = 1
  const realGet = http.get
  http.get = () => Promise.resolve({ data: { book_id: 12, data_version: version } })
  const realInvalidate = queryCache.invalidate
  const invalidations = []
  queryCache.invalidate = (options) => { invalidations.push(options) }
  const events = []
  const onEvent = (event) => events.push(event.detail)
  window.addEventListener(EXTERNAL_CHANGE_EVENT, onEvent)
  const mounted = mountVersionWatch(() => 12, () => true)
  try {
    // 挂载本身会先跑一趟（onMounted）；等它落地再手动核对
    await wait(10)
    await mounted.api.check()
    assert.equal(invalidations.length, 0, '版本没变也作废了缓存')

    version = 2
    await mounted.api.check()
    assert.equal(invalidations.length, 1, '版本变了却没有作废缓存')
    assert.equal(invalidations[0].bookId, 12)
    assert.equal(events.length, 1, '没有派「外部变更」事件（页面不会重取）')
    assert.equal(events[0].bookId, 12)
  } finally {
    window.removeEventListener(EXTERNAL_CHANGE_EVENT, onEvent)
    queryCache.invalidate = realInvalidate
    http.get = realGet
    mounted.unmount()
  }
})

await t('端点还没上（404）：只问一次就停掉，不刷错误', async () => {
  let calls = 0
  const realGet = http.get
  http.get = () => {
    calls += 1
    return Promise.reject(Object.assign(new Error('Not Found'), {
      response: { status: 404 },
    }))
  }
  const mounted = mountVersionWatch(() => 12, () => true)
  try {
    // 挂载那一趟先撞 404（把它标成「端点不存在」），之后不该再问
    await wait(10)
    const afterMount = calls
    await mounted.api.check()
    await mounted.api.check()
    assert.equal(calls, afterMount, '404 之后还在每 30 秒撞同一个不存在的接口')
    assert.equal(calls, 1, '挂载那一趟就该只问一次')
  } finally {
    http.get = realGet
    mounted.unmount()
  }
})

await t('换账套后以新账套的首份版本为基线，不把旧版本当变化', async () => {
  freshCacheContext()
  const bookId = ref(12)
  const realGet = http.get
  const realInvalidate = queryCache.invalidate
  const invalidations = []
  http.get = (url) => {
    const id = Number(/\/books\/(\d+)\/data-version/.exec(url)?.[1])
    return Promise.resolve({
      data: { book_id: id, data_version: id === 12 ? 1 : 2 },
    })
  }
  queryCache.invalidate = (options) => { invalidations.push(options) }
  const mounted = mountVersionWatch(() => bookId.value, () => true)
  try {
    await wait(10)
    assert.equal(invalidations.length, 0)

    bookId.value = 13
    await mounted.api.check()
    assert.equal(invalidations.length, 0, '新账套的首份版本被拿来和旧账套比较')

    bookId.value = 12
    await mounted.api.check()
    assert.equal(invalidations.length, 0, '切回原账套时仍拿上一本的基线判变化')
  } finally {
    queryCache.invalidate = realInvalidate
    http.get = realGet
    mounted.unmount()
  }
})

await t('旧账套的版本响应晚回，不得作废新账套并派刷新事件', async () => {
  freshCacheContext()
  const bookId = ref(12)
  const gate = deferred()
  let delayed = false
  const realGet = http.get
  const realInvalidate = queryCache.invalidate
  const invalidations = []
  const events = []
  http.get = (url) => {
    if (url.includes('/books/13/data-version')) {
      delayed = true
      return gate.promise
    }
    return Promise.resolve({ data: { book_id: 12, data_version: 1 } })
  }
  queryCache.invalidate = (options) => { invalidations.push(options) }
  const onEvent = (event) => events.push(event.detail)
  window.addEventListener(EXTERNAL_CHANGE_EVENT, onEvent)
  const mounted = mountVersionWatch(() => bookId.value, () => true)
  try {
    await wait(10)
    bookId.value = 13
    const checking = mounted.api.check()
    assert.equal(delayed, true, '没有发出旧账套的版本请求')

    bookId.value = 14
    gate.resolve({ data: { book_id: 13, data_version: 9 } })
    await checking
    await wait(10)

    assert.equal(invalidations.length, 0, '旧账套响应作废了当前账套的缓存')
    assert.equal(events.length, 0, '旧账套响应让当前页面白刷新了一次')
  } finally {
    window.removeEventListener(EXTERNAL_CHANGE_EVENT, onEvent)
    queryCache.invalidate = realInvalidate
    http.get = realGet
    mounted.unmount()
  }
})

await t('同一账套两次版本查询乱序，旧响应不能再次触发刷新', async () => {
  freshCacheContext()
  const first = deferred()
  const second = deferred()
  let next = 0
  const realGet = http.get
  const realInvalidate = queryCache.invalidate
  const invalidations = []
  http.get = () => Promise.resolve({ data: { book_id: 12, data_version: 1 } })
  queryCache.invalidate = (options) => { invalidations.push(options) }
  const mounted = mountVersionWatch(() => 12, () => true)
  try {
    await wait(10)
    http.get = () => (next++ === 0 ? first.promise : second.promise)
    const older = mounted.api.check()
    const newer = mounted.api.check()

    second.resolve({ data: { book_id: 12, data_version: 3 } })
    await newer
    assert.equal(invalidations.length, 1)

    first.resolve({ data: { book_id: 12, data_version: 2 } })
    await older
    await wait(10)
    assert.equal(invalidations.length, 1, '旧版本回包又触发了一次刷新并倒退基线')
  } finally {
    queryCache.invalidate = realInvalidate
    http.get = realGet
    mounted.unmount()
  }
})

console.log('')
console.log(`通过 ${pass} / 失败 ${fail}`)
await vite.close()
process.exit(fail === 0 ? 0 : 1)
