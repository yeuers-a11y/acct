/**
 * 第二阶段（MCP 账务变更提案）的审核页行为测试。
 *
 * 钉住的是「人确认的到底是不是他要确认的东西」：
 *   · 每个动作按**自己的业务内容**左右对照（不是一律当凭证分录）；
 *   · 密码框由服务端 `requires_password` 决定；**免密码也必须本人点确认**；
 *   · 服务端没带密码字段时按「要密码」处理；不认识的动作**禁确认**；
 *   · 竞态保护（换目标、busy、结果不明只查不重发）在免密码路径上一样在。
 *
 * 与 mcp_review.test.mjs 同一套零依赖做法：vite ssrLoadModule 加载真实源码。
 */
import { createServer } from 'vite'
import assert from 'node:assert/strict'
import fs from 'node:fs'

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
  // 依赖预扫描会在关服那一刻还在跑（关服时它报错退出）。这里关掉它：
  // 测试只用 ssrLoadModule 加载源码，不需要预打包。
  optimizeDeps: { noDiscovery: true },
})
const {
  actionSummary, FAMILY_LABELS, isAccountingProposal, KNOWN_ACTIONS,
  plainAction, plainActions, plainResult, proposalRequiresPassword, unknownActions,
} = await vite.ssrLoadModule('/src/utils/proposalActions.js')
const { useProposalReview } = await vite.ssrLoadModule('/src/composables/useProposalReview.js')
const { http } = await vite.ssrLoadModule('/src/api/client.js')

const VIEW = fs.readFileSync(new URL('../src/views/McpReviewView.vue', import.meta.url), 'utf8')

let pass = 0
let fail = 0
const t = async (name, fn) => {
  try { await fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}

// ---------------------------------------------------------------- 测试数据

const ENTRIES = [
  { subject_id: 1, subject_code: '660201', subject_name: '办公费', subject_year: 2026, direction: 'DEBIT', amount: '1000.00', summary: '采购' },
  { subject_id: 2, subject_code: '100201', subject_name: '银行存款', subject_year: 2026, direction: 'CREDIT', amount: '1000.00', summary: '采购' },
]

const deleteOp = () => ({
  action: 'delete_voucher',
  voucher_id: 88,
  before: {
    vouchers: [{
      id: 88, voucher_no: '记0012', voucher_date: '2026-11-10', status: 'UNPOSTED',
      period_id: 3, version: 'v1',
      snapshot: {
        voucher_date: '2026-11-10', status: 'UNPOSTED', remark: '办公用品',
        entries: ENTRIES.map((e) => ({ ...e })),
      },
      invoice_record_ids: [5], bank_statement_row_ids: [9],
    }],
    invoice_records: [{ id: 5, batch_id: 2, invoice_no: 'INV-001', status: 'RECORDED', voucher_id: 88 }],
    bank_statement_rows: [{ id: 9, tx_date: '2026-11-11', amount: '1000.00', matched_voucher_id: 88, matched_invoice_record_id: null }],
    gap_impact: [],
  },
  after: {
    deleted_voucher_ids: [88],
    released_invoice_record_ids: [5],
    released_bank_statement_row_ids: [9],
    gap_impact_after: [{
      period_id: 3, period: '2026年11月', removed_nos: ['记0012'],
      gaps_after: ['记0013'], fixable: [], stuck: [],
    }],
  },
})

const subjectSnapshot = (over = {}) => ({
  id: 12, code: '660201', name: '办公费', category: 'COST', direction: 'DEBIT',
  parent_id: 3, level: 2, is_leaf: true, carry_forward: false, active: true,
  sort_no: 0, year: 2026, ...over,
})

const renameOp = () => ({
  action: 'rename_subject',
  before: subjectSnapshot(),
  after: subjectSnapshot({ name: '办公用品费' }),
})

const recodeOp = () => ({
  action: 'recode_subject',
  before: subjectSnapshot(),
  after: subjectSnapshot({ code: '660299' }),
})

const createSubjectOp = () => ({
  action: 'create_subject',
  before: null,
  after: subjectSnapshot({ id: null, code: '660299', name: '办公用品费', year: 2026 }),
})

const statusOp = () => ({
  action: 'post_vouchers',
  before: {
    vouchers: [{
      id: 88, voucher_no: '记0012', voucher_date: '2026-11-10', period: '2026-11',
      status: 'UNPOSTED', target_status: 'POSTED', will_change: true,
      total_debit: '1000.00', total_credit: '1000.00',
    }],
  },
  after: {
    target_status: 'POSTED', changed_ids: [88],
    vouchers: [{ id: 88, voucher_no: '记0012', status: 'UNPOSTED', target_status: 'POSTED' }],
  },
})

const organizeOp = () => ({
  action: 'organize_vouchers',
  before: {
    period_id: 3, period: '2026-11',
    changes: [{ voucher_id: 1, old_no: '记02', new_no: '记0002', voucher_date: '2026-11-02', status: 'UNPOSTED', source: 'MANUAL', changed: true }],
    gaps: ['记0007'],
  },
  after: {
    period_id: 3, period: '2026-11', strategy: 'SORT_DATE',
    changes: [{ voucher_id: 1, old_no: '记02', new_no: '记0002', changed: true }],
    changed_count: 1,
  },
})

const carryOp = () => ({
  action: 'carry_forward_profit',
  before: {
    period_id: 3, period: '2026-11', existing_ids: [70],
    existing_vouchers: [{
      id: 70, voucher_no: '记0099', status: 'POSTED', version: 'v1',
      snapshot: { voucher_date: '2026-11-30', status: 'POSTED', remark: '结转损益', entries: [] },
    }],
    removed: ['记0099'], keep_posted: true,
  },
  after: {
    period_id: 3, period: '2026-11',
    profit_subject: { subject_id: 9, code: '4103', name: '本年利润', source: 'AUTO' },
    income: [['6001', '主营业务收入', '12000.00']],
    expense: [['660201', '办公费', '1000.00']],
    // 结转是**两张**凭证：收入类一张、成本费用类一张（与后端 drafts 一致）。
    vouchers: [{
      remark: '2026-11 结转损益（收入类）', voucher_date: '2026-11-30', status: 'POSTED',
      entries: [
        { subject_id: 1, direction: 'DEBIT', amount: '12000.00', summary: '期间损益结转',
          subject_code: '6001', subject_name: '主营业务收入' },
        { subject_id: 9, direction: 'CREDIT', amount: '12000.00', summary: '期间损益结转',
          subject_code: '4103', subject_name: '本年利润' },
      ],
    }, {
      remark: '2026-11 结转损益（成本费用类）', voucher_date: '2026-11-30', status: 'POSTED',
      entries: [
        { subject_id: 9, direction: 'DEBIT', amount: '1000.00', summary: '期间损益结转',
          subject_code: '4103', subject_name: '本年利润' },
        { subject_id: 2, direction: 'CREDIT', amount: '1000.00', summary: '期间损益结转',
          subject_code: '660201', subject_name: '办公费' },
      ],
    }],
    removed: ['记0099'], keep_posted: true,
  },
})

const closeOp = () => ({
  action: 'close_period',
  before: {
    period: '2026-11',
    period_chain: [{
      period_id: 3, period: '2026-11', locked: false, will_lock: true,
      voucher_total: 12, will_auto_post: [{ id: 88, voucher_no: '记0012' }],
    }],
  },
  after: {
    period_id: 3, period: '2026-11', target_status: 'LOCKED', auto_post: true,
    expected_version: 4, will_lock_periods: ['2026-11'], auto_posted_count: 1,
    auto_post_ids: [88],
  },
})

const uncloseOp = () => ({
  action: 'unclose_period',
  before: {
    period: '2026-11', periods: ['2026-11'],
    period_chain: [{
      period_id: 3, period: '2026-11', locked: true, voucher_total: 12,
      will_unpost: [{ id: 88, voucher_no: '记0012', status: 'POSTED' }],
    }],
  },
  after: {
    period_id: 3, period: '2026-11', expected_version: 4,
    will_unlock_periods: ['2026-11'], will_unpost_vouchers: 1, total_vouchers: 12,
    will_unpost_ids: [88],
  },
})

const proposal = (over = {}) => ({
  id: 'abcdefgh',
  book_id: 12,
  book_name: '示例公司',
  period_code: '2026-11',
  action_family: 'VOUCHER_DELETE',
  requires_password: true,
  password_reason: '删除凭证需要复核当前密码',
  token_name: 'Claude Desktop',
  status: 'PENDING',
  can_confirm: true,
  blocked_reason: '',
  preview_digest: 'digest-1',
  created_at: '2026-11-14T02:00:00+00:00',
  expires_at: new Date(Date.now() + 30 * 60 * 1000).toISOString(),
  reason: '这���张单子作废了',
  operations: [deleteOp()],
  result: [],
  error: null,
  ...over,
})

// ---------------------------------------------------------------- 各动作的视图

console.log('== 按动作的左右对照 ==')

await t('删凭证：原凭证（号·日期·分录）在左，右边说删除；不摊发票/流水/凭证号', () => {
  const view = plainAction(deleteOp())
  assert.equal(view.title, '删除一张凭证')
  const voucherRow = view.rows.find((r) => String(r.left.total).includes('1,000.00'))
  assert.ok(voucherRow, '左栏没有原凭证的合计')
  // 合计摆在凭证号·日期那一行的右边（用户 2026-11-14 定的），不单独占一行。
  assert.equal(voucherRow.left.text, '')
  assert.equal(voucherRow.left.lines.length, 2)
  assert.equal(voucherRow.left.lines[0].subject, '办公费')
  assert.equal(voucherRow.left.lines[1].dir, '贷')
  assert.match(voucherRow.right.text, /删除/)

  // 用户 2026-11-14 定的：发票占用、银行流水占用、凭证号影响都不在审核页显示。
  const labels = view.rows.map((r) => r.left.label)
  for (const gone of ['发票占用', '银行流水占用']) {
    assert.ok(!labels.includes(gone), `审核页不该再显示「${gone}」`)
  }
  assert.ok(!labels.some((l) => String(l).includes('凭证号')),
    '审核页不该再显示凭证号影响')
})

await t('删凭证：不重复强调「未记账」流程', () => {
  const view = plainAction(deleteOp())
  const text = JSON.stringify(view)
  assert.doesNotMatch(text, /未记账/, '删除动作的视图里不该反复提未记账')
})

await t('改科目：所属年度与前后值都在页面上（编码是本动作的业务内容）', () => {
  const view = plainAction(renameOp())
  const nameRow = view.rows.find((r) => r.left.label === '科目名称')
  assert.equal(nameRow.left.text, '办公费')
  assert.equal(nameRow.right.text, '办公用品费')
  assert.equal(nameRow.changed, true)
  const yearRow = view.rows.find((r) => r.left.label === '所属年度')
  assert.equal(yearRow.left.text, '2026 年')
  const codeRow = view.rows.find((r) => r.left.label === '科目编码')
  assert.equal(codeRow.left.text, '660201')
})

await t('改编码：前后编码都显示，不藏', () => {
  const view = plainAction(recodeOp())
  const codeRow = view.rows.find((r) => r.left.label === '科目编码')
  assert.equal(codeRow.left.text, '660201')
  assert.equal(codeRow.right.text, '660299')
})

await t('新建科目：左栏说「现在还不存在」，右栏给出年度与前后值', () => {
  const view = plainAction(createSubjectOp())
  assert.equal(view.rows[0].left.empty, '现在还不存在')
  assert.match(view.rows[0].right.text, /660299/)
  assert.match(view.rows[0].right.sub, /2026 年/)
})

await t('记账：每张凭证的号、日期、金额与当前状态在左，目标状态在右', () => {
  const view = plainAction(statusOp())
  const row = view.rows[0]
  assert.match(row.left.label, /记0012/)
  assert.match(row.left.label, /2026年11月10日/)
  assert.match(row.left.total, /1,000.00 元/)
  assert.match(row.left.sub, /现在：未记账/)
  assert.match(row.right.text, /确认后：已记账/)
})

await t('整理：逐张旧号→新号，全部展示不截断，并给出改号张数', () => {
  const view = plainAction(organizeOp())
  const row = view.rows[0]
  assert.equal(row.left.text, '记02')
  assert.equal(row.right.text, '记0002')
  const count = view.rows.find((r) => r.left.label === '改号张数')
  assert.match(count.right.text, /有 1 张的号码会变/)

  // 超过 6 条改号明细时不再被 6 条上限截断（确认人必须看到全量改号）
  const manyChanges = Array.from({ length: 10 }, (_, i) => ({
    voucher_id: i + 1,
    old_no: `记${String(i + 1).padStart(2, '0')}`,
    new_no: `记${String(i + 1).padStart(4, '0')}`,
    voucher_date: `2026-11-${String(i + 1).padStart(2, '0')}`,
    status: 'UNPOSTED',
    source: 'MANUAL',
    changed: true,
  }))
  const bigView = plainAction({
    action: 'organize_vouchers',
    before: { period_id: 3, period: '2026-11', changes: manyChanges, gaps: [] },
    after: { period_id: 3, period: '2026-11', strategy: 'SORT_DATE', changes: manyChanges, changed_count: 10 },
  })
  const mappingRows = bigView.rows.filter((r) => r.left.text && r.right.text && r.left.label !== '改号张数')
  assert.equal(mappingRows.length, 10, '整理明细不该被截断在 6 条')
})

await t('结转损益：新分录与金额在右栏，旧结转凭证在左栏', () => {
  const view = plainAction(carryOp())
  const first = view.rows[0]
  assert.equal(first.left.items[0].main, '记0099')
  // 结转是两张凭证（收入类 / 成本费用类），两张都得在页面上。
  assert.equal(first.right.items.length, 2, '只列了第一张结转凭证')
  assert.match(first.right.items[1].main, /成本费用类/)
  const entries = view.rows[1].right.lines
  assert.equal(entries.length, 4, '两张凭证的分录都要列出来')
  assert.equal(entries[0].subject, '主营业务收入')
  assert.equal(entries[0].dir, '借')
  assert.equal(entries[0].amount, '12,000.00')
  assert.ok(view.notes.some((n) => n.includes('本年利润')))
})

await t('结转科目很多时：最多列 6 个，其余折成一句「还有 N 个科目」', () => {
  const op = carryOp()
  op.after.income = Array.from({ length: 9 }, (_, i) => [`600${i}`, `收入科目 ${i}`, '100.00'])
  const view = plainAction(op)
  const items = view.rows[1].left.items
  assert.equal(items.length, 7)
  assert.match(items[6].main, /还有 4 个科目/)
  assert.equal(view.rows[1].left.empty, '', '有清单时不要再画「没有要结转的损益」')
})

await t('结账：完整期间链与自动记账清单都在页面上', () => {
  const view = plainAction(closeOp())
  const periodRow = view.rows[0]
  assert.match(periodRow.left.label, /2026年11月/)
  assert.equal(periodRow.left.text, '未结账')
  assert.match(periodRow.right.text, /结账/)
  const auto = view.rows[1]
  assert.equal(auto.left.items[0].main, '记0012')
  assert.match(auto.right.text, /1 张凭证会在结账时一起记账/)
})

await t('反结账：期间链 + 退回未记账的凭证清单', () => {
  const view = plainAction(uncloseOp())
  assert.match(view.rows[0].left.text, /已结账/)
  assert.match(view.rows[0].right.text, /解锁/)
  const unpost = view.rows[1]
  assert.equal(unpost.left.items[0].main, '记0012')
  assert.match(unpost.right.text, /1 张凭证会退回未记账/)
})

await t('金额全程按整数分：大金额一分不丢', () => {
  const op = deleteOp()
  op.before.vouchers[0].snapshot.entries[0].amount = '999999999999999999.99'
  const view = plainAction(op)
  assert.match(view.rows[0].left.total, /999,999,999,999,999,999\.99/)
})

console.log('')
console.log('== 密码策略与未知动作 ==')

await t('服务端没带 requires_password：按「要密码」处理（fail-closed）', () => {
  assert.equal(proposalRequiresPassword(proposal({ requires_password: undefined })), true)
  assert.equal(proposalRequiresPassword({}), true)
  assert.equal(proposalRequiresPassword(proposal({ requires_password: false })), false)
})

await t('首期提案按老页面走（不是第二阶段）', () => {
  assert.equal(isAccountingProposal(proposal({ action_family: 'VOUCHER_EDIT' })), false)
  assert.equal(isAccountingProposal({}), false)
  assert.equal(isAccountingProposal(proposal()), true)
})

await t('不认识的动作：列出并禁确认', () => {
  const p = proposal({ operations: [{ action: 'launch_missile', before: null, after: null }] })
  assert.deepEqual(unknownActions(p), ['launch_missile'])
  assert.ok(!KNOWN_ACTIONS.has('launch_missile'))
  const view = plainAction({ action: 'launch_missile' })
  assert.equal(view.rows.length, 0)
})

await t('摘要：按钮与确认框说的是「要做什么」（含多张删凭证/混合科目/多期间整理）', () => {
  const s = actionSummary(proposal())
  assert.match(s.title, /删除 1 张凭证/)
  assert.match(s.confirm, /确认删除这 1 张凭证/)

  // 单个 delete_voucher 动作包含 3 张凭证：标题与按钮应统计 3 张，不能错算成 1 张
  const multiDel = deleteOp()
  multiDel.after.deleted_voucher_ids = [88, 89, 90]
  const sm = actionSummary(proposal({ operations: [multiDel] }))
  assert.match(sm.title, /删除 3 张凭证/)
  assert.match(sm.confirm, /确认删除这 3 张凭证/)

  // 混合 SUBJECT 动作（新建 + 改名）：列出所有动作类型而不是只报第一个
  const mixedSub = actionSummary(proposal({
    action_family: 'SUBJECT',
    operations: [createSubjectOp(), renameOp()],
  }))
  assert.match(mixedSub.title, /新建 1 个科目/)
  assert.match(mixedSub.title, /改名 1 个科目/)
  assert.match(mixedSub.confirm, /确认执行这 2 项改动/)

  // 多期间整理凭证号
  const org2 = organizeOp()
  org2.before.period = '2026-12'
  org2.after.period = '2026-12'
  const multiOrg = actionSummary(proposal({
    action_family: 'ORGANIZE',
    operations: [organizeOp(), org2],
  }))
  assert.match(multiOrg.title, /整理 2 个期间的凭证号/)

  const c = actionSummary(proposal({ operations: [closeOp()], action_family: 'PERIOD_STATUS' }))
  assert.match(c.title, /结账 2026年11月/, '期间在标题里也要按年月说，不能露 2026-11')
})

await t('执行回执是一句话，不塞编号', () => {
  assert.equal(plainResult({ action: 'delete_voucher', deleted_voucher_ids: [88, 89] }), '删除了 2 张凭证')
  assert.equal(plainResult({ action: 'post_vouchers', changed_ids: [88] }), '1 张凭证已记账')
  assert.doesNotMatch(plainResult({ action: 'delete_subject', subject_id: 12 }), /12/)
})

console.log('')
console.log('== 审核动作：免密码 / 要密码 / 未知动作 / 竞态 ==')

const DETAIL = '/books/12/mcp-proposals/abcdefgh'
const CONFIRM = `${DETAIL}/confirm`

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

function freshReview(options = {}) {
  return useProposalReview(12, 'abcdefgh', {
    pollMs: 60_000, recoverAttempts: 1, recoverWaitMs: 0, ...options,
  })
}

await t('要密码的动作：空密码在本地就拦住，不发确认', async () => {
  const stub = stubHttp({ [`GET ${DETAIL}`]: () => proposal() })
  const review = freshReview()
  try {
    await review.load()
    assert.equal(review.requiresPassword.value, true)
    const result = await review.confirm('')
    assert.equal(result.reason, 'password')
    assert.equal(stub.count('POST', CONFIRM), 0)
  } finally { stub.restore(); review.stop() }
})

await t('要密码的动作：确认只发摘要 + 密码', async () => {
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(),
    [`POST ${CONFIRM}`]: () => proposal({ status: 'APPLIED', can_confirm: false }),
  })
  const review = freshReview()
  try {
    await review.load()
    const result = await review.confirm('my-password')
    assert.equal(result.ok, true)
    const sent = stub.calls.find((c) => c.method === 'POST')
    assert.deepEqual(Object.keys(sent.body).sort(), ['password', 'preview_digest'])
    assert.equal(sent.body.password, 'my-password')
  } finally { stub.restore(); review.stop() }
})

await t('免密码的动作：本人点确认就能执行，请求里不夹带密码', async () => {
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal({
      action_family: 'SUBJECT', requires_password: false, password_reason: '',
      operations: [renameOp()],
    }),
    [`POST ${CONFIRM}`]: () => proposal({ status: 'APPLIED', can_confirm: false }),
  })
  const review = freshReview()
  try {
    await review.load()
    assert.equal(review.requiresPassword.value, false)
    const result = await review.confirm('')
    assert.equal(result.ok, true)
    const sent = stub.calls.find((c) => c.method === 'POST')
    assert.deepEqual(Object.keys(sent.body), ['preview_digest'], '免密码也往请求里塞了密码')
    assert.equal(stub.count('POST', CONFIRM), 1)
  } finally { stub.restore(); review.stop() }
})

await t('免密码的动作：页面加载后不会自动确认（必须本人点一下）', async () => {
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal({ requires_password: false }),
    [`POST ${CONFIRM}`]: () => proposal({ status: 'APPLIED', can_confirm: false }),
  })
  const review = freshReview()
  try {
    await review.load()
    assert.equal(stub.count('POST', CONFIRM), 0, '页面自己把确认发出去了')
    assert.equal(review.canConfirm.value, true)
  } finally { stub.restore(); review.stop() }
})

await t('未知动作：按钮点不动，方法边界也拦着（不发请求）', async () => {
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal({
      operations: [{ action: 'launch_missile', before: null, after: null }],
    }),
    [`POST ${CONFIRM}`]: () => proposal({ status: 'APPLIED' }),
  })
  const review = freshReview()
  try {
    await review.load()
    assert.equal(review.unknownAction.value, 'launch_missile')
    assert.equal(review.canConfirm.value, false, '不认识的改动还能确认')
    const result = await review.confirm('pw')
    assert.equal(result.reason, 'unknown-action')
    assert.equal(stub.count('POST', CONFIRM), 0)
  } finally { stub.restore(); review.stop() }
})

await t('免密码 + 换目标：确认发给的是新目标，旧目标的回执整趟作废', async () => {
  const other = '/books/12/mcp-proposals/zzzzzzzz'
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal({ requires_password: false }),
    [`GET ${other}`]: () => proposal({ id: 'zzzzzzzz', requires_password: false, preview_digest: 'digest-2' }),
    [`POST ${other}/confirm`]: () => proposal({ id: 'zzzzzzzz', status: 'APPLIED', can_confirm: false }),
  })
  const review = freshReview()
  try {
    await review.load()
    await review.retarget(12, 'zzzzzzzz')
    assert.equal(review.proposal.value.id, 'zzzzzzzz')
    const result = await review.confirm('')
    assert.equal(result.ok, true)
    assert.equal(stub.count('POST', `${other}/confirm`), 1)
    assert.equal(stub.count('POST', CONFIRM), 0, '确认发给了旧目标')
  } finally { stub.restore(); review.stop() }
})

await t('免密码 + 结果不明：只查不重发', async () => {
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal({ requires_password: false }),
    [`POST ${CONFIRM}`]: () => ({ __error: new Error('Network Error') }),
  })
  const review = freshReview({ pollMs: 60_000, recoverAttempts: 1, recoverWaitMs: 0 })
  try {
    await review.load()
    const result = await review.confirm('')
    assert.equal(result.reason, 'unknown')
    assert.equal(stub.count('POST', CONFIRM), 1, '结果不明时又发了一次确认')
    assert.ok(stub.count('GET', DETAIL) >= 2, '没有去查权威状态')
  } finally { stub.restore(); review.stop() }
})

console.log('')
console.log('== 页面源码：密码框是条件渲染的 ==')

await t('密码框按 requires_password 渲染；免密码也留着「本人点确认」的说明', () => {
  assert.match(VIEW, /v-if="requiresPassword"/, '密码框没有按服务端的要求条件渲染')
  assert.match(VIEW, /这次不用再输密码/, '免密码时没有说明仍要本人点确认')
  assert.match(VIEW, /confirm\(requiresPassword\.value \? password\.value : ''\)/,
    '免密码时仍然把密码递给了服务端')
})

await t('页面不写死「要输密码」的说法（首期那套还在，但第二阶段是条件的）', () => {
  assert.match(VIEW, /confirm\(requiresPassword\.value \? password\.value : ''\)/,
    '免密码时仍然把密码递给了服务端')
  assert.doesNotMatch(VIEW, /要再输一次你的当前密码，才算数/,
    '又出现了写死要密码的说法')
})

console.log('== 页面源码：「没核实到」得真的出现在屏幕上 ==')

await t('告警容器的 v-if 含 stateUnknown（否则里面那条永远不渲染）', () => {
  // 这条是**真出过一次**的：告警条写进了容器里，容器却只看
  // unknownAction/staleDetected/expired/systemBlocked/verifying/errorText。
  // 短核实耗尽时那几个全是假 → 整块不渲染，新提示一个字都不显示，
  // 页面看着还是「什么都没说」。
  const box = VIEW.match(/<div v-if="([^"]*)"\s*\n?\s*class="review-notices"/)
  assert.ok(box, '找不到告警容器')
  assert.match(box[1], /stateUnknown/, '告警容器的条件漏了 stateUnknown —— 里面的提示永远不会显示')
})

await t('「重新加载」在没核实到时也得出现，并且点了有反馈', () => {
  assert.match(VIEW, /v-if="staleDetected \|\| stateUnknown"/,
    '没核实到时没有「重新加载」这颗按钮 —— 提示让人点一个不存在的东西')
  assert.match(VIEW, /v-if="loadError && proposal"/,
    '页面已有提案时，重新加载失败是静默的 —— 点了跟没点一样')
})

await t('审核页体验优化：输错密码不关弹窗、底部吸底错误条、筛选工具栏与跳账套入口', () => {
  assert.match(VIEW, /onConfirmOpened/, '确认弹窗打开后应自动聚焦密码框')
  assert.match(VIEW, /confirmError/, '确认弹窗内应显示密码错误并保持弹窗打开')
  assert.match(VIEW, /class="footer-alert"/, '底部操作条应展示关键错误/失效提醒')
  assert.match(VIEW, /review-toolbar/, '多凭证提案应具备筛选/只看变动/折叠工具栏')
  assert.match(VIEW, /goToBookVouchers/, '确认完成后应提供一键跳往该账套凭证列表的按钮')
})

console.log('== 确认之后的缓存作废与跨标签页 ==')

const { default: queryCache } = await vite.ssrLoadModule('/src/data/queryCache.js')
const { notifyBookChanged, onBookChanged } =
  await vite.ssrLoadModule('/src/utils/bookChangeBroadcast.js')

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

await t('确认之后：期初、凭证表单的科目表、账套/期间上下文都重新取（不挂旧值）', async () => {
  freshCacheContext()
  const adapter = stubAdapter()
  try {
    const urls = ['/books/12/openings', '/books/12/subjects', '/books/12/periods', '/books']
    for (const url of urls) await http.get(url)
    const before = Object.fromEntries(urls.map((url) => [url, adapter.countGets(url)]))
    await http.post('/books/12/mcp-proposals/abcdefgh/confirm', { preview_digest: 'digest-1' })
    for (const url of urls) await http.get(url)
    for (const url of urls) {
      assert.equal(adapter.countGets(url), before[url] + 1, `${url} 这一路还挂着写之前的值`)
    }
  } finally { adapter.restore() }
})

await t('作废标签里带着期初、凭证表单与上下文（科目一改它们就都是旧值）', async () => {
  freshCacheContext()
  const adapter = stubAdapter()
  const realInvalidate = queryCache.invalidate
  const seen = []
  queryCache.invalidate = (options) => {
    seen.push(options)
    return realInvalidate.call(queryCache, options)
  }
  try {
    await http.post('/books/12/mcp-proposals/abcdefgh/confirm', { preview_digest: 'digest-1' })
    const hit = seen.find((options) => Array.isArray(options.tags)
      && options.tags.includes('vouchers') && options.bookId === 12)
    assert.ok(hit, '确认写入之后没有按业务标签作废缓存')
    for (const tag of ['openings', 'voucher-form', 'context']) {
      assert.ok(hit.tags.includes(tag), `作废标签里没有 ${tag}`)
    }
  } finally {
    queryCache.invalidate = realInvalidate
    adapter.restore()
  }
})

await t('确认成功：同浏览器其它标签页收到变更通知（跨标签页那一路）', async () => {
  const received = []
  const off = onBookChanged((payload) => received.push(payload))
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal({ requires_password: false }),
    [`POST ${CONFIRM}`]: () => proposal({ status: 'APPLIED', can_confirm: false }),
  })
  const review = freshReview()
  try {
    await review.load()
    await review.confirm('')
    await new Promise((resolve) => setTimeout(resolve, 30))
    assert.ok(received.some((item) => Number(item.bookId) === 12),
      '别的标签页没收到「这本账变了」的通知 —— 它们会停在旧值上')
  } finally { off(); stub.restore(); review.stop() }
})

await t('确认保存与结果核实期间，弹窗关闭、取消与密码输入全部冻结', () => {
  const dialog = (VIEW.match(/<el-dialog(?=\s)[^>]*confirmVisible[^>]*>/) || [''])[0]
  assert.match(dialog, /:close-on-click-modal="false"/)
  assert.match(dialog, /:close-on-press-escape="!busy && !verifying"/)
  assert.match(dialog, /:show-close="!busy && !verifying"/)
  assert.match(VIEW, /<el-input ref="passwordInputRef"[\s\S]{0,100}:disabled="busy \|\| verifying"/)
  assert.match(VIEW, /<el-button :disabled="busy \|\| verifying" @click="confirmVisible = false">再想想<\/el-button>/)
  assert.match(VIEW, /:disabled="!canConfirm \|\| busy \|\| verifying \|\| \(requiresPassword && !password\)"/)
})

await t('驳回确认框打开前取锁，且期间不能再打开确认保存', () => {
  assert.match(VIEW, /<el-button :disabled="busy \|\| verifying \|\| rejecting" :loading="rejecting"/)
  assert.match(VIEW, /<el-button type="primary" :disabled="!canConfirm \|\| busy \|\| verifying \|\| rejecting"/)
  const ask = VIEW.match(/async function askReject\(\) \{[\s\S]*?\n\}/)
  assert.ok(ask, '源码里找不到 askReject')
  assert.match(ask[0], /busy\.value \|\| verifying\.value \|\| rejecting\.value/)
  assert.match(ask[0], /rejecting\.value = true[\s\S]{0,180}ElMessageBox\.confirm/)
  const open = VIEW.match(/function openConfirm\(\) \{[\s\S]*?\n\}/)
  assert.ok(open, '源码里找不到 openConfirm')
  assert.match(open[0], /busy\.value \|\| verifying\.value \|\| rejecting\.value/)
})

console.log('')
console.log(`通过 ${pass} / 失败 ${fail}`)
await vite.close()
process.exit(fail === 0 ? 0 : 1)
