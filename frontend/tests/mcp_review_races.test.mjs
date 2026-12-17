/**
 * MCP 受控写入：审核页的**异步竞态**回归测试。
 *
 * 钉住的是「迟到的响应不能写给新目标」：
 *   · 确认前的权威状态已是 APPLIED —— 不 POST，按已保存处理；
 *   · 确认 / 驳回 / 结果不明核实期间换了提案 —— 迟到的响应整趟作废（含 A→B→A）；
 *   · 旧目标的 finally 不能清掉新目标的 busy；
 *   · 终态不被时间误判成过期；机器状态换成大白话；
 *   · busy / 正在核实时，重复确认/驳回在方法边界拦住。
 *
 * 与 mcp_review.test.mjs 同一套零依赖做法：vite ssrLoadModule 加载真实源码。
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
const { useProposalReview, blockedSummary } =
  await vite.ssrLoadModule('/src/composables/useProposalReview.js')
const { onBookChanged } = await vite.ssrLoadModule('/src/utils/bookChangeBroadcast.js')
const { http } = await vite.ssrLoadModule('/src/api/client.js')

let pass = 0
let fail = 0
const t = async (name, fn) => {
  try { await fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}
const wait = (ms = 0) => new Promise((resolve) => setTimeout(resolve, ms))
async function until(check, label = '条件') {
  const started = Date.now()
  while (!check()) {
    if (Date.now() - started > 1500) throw new Error(`等不到：${label}`)
    await wait(1)
  }
}
function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

// ---------------------------------------------------------------- 测试数据

const future = () => new Date(Date.now() + 30 * 60 * 1000).toISOString()
const past = () => new Date(Date.now() - 60 * 1000).toISOString()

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
  created_at: '2026-11-14T02:00:00+00:00',
  expires_at: future(),
  reason: '用户要求把金额改成 1200',
  operations: [],
  result: [],
  error: null,
  similar_proposals: [],
  ...over,
})

const DETAIL = '/books/12/mcp-proposals/abcdefgh'
const OTHER = '/books/12/mcp-proposals/zzzzzzzz'
const CONFIRM = `${DETAIL}/confirm`
const REJECT = `${DETAIL}/reject`
const OTHER_CONFIRM = `${OTHER}/confirm`
const OTHER_REJECT = `${OTHER}/reject`
const BOOK13 = '/books/13/mcp-proposals/abcdefgh'
const BOOK13_CONFIRM = `${BOOK13}/confirm`

/**
 * 假 http：handler 可以返回 Promise（用来把响应卡在半路）。
 * 未声明的接口直接 404，任何意外请求都会让测试炸出来。
 */
function stubHttp(routes) {
  const calls = []
  const realGet = http.get
  const realPost = http.post
  const handle = (method, url, body) => {
    calls.push({ method, url, body })
    const handler = routes[`${method} ${url}`]
    if (!handler) {
      return Promise.reject(Object.assign(new Error(`未预期的接口：${method} ${url}`), {
        response: { status: 404, data: { detail: '未预期的接口' } },
      }))
    }
    return Promise.resolve()
      .then(() => handler(body, calls))
      .then((out) => {
        if (out && out.__error) throw out.__error
        return { data: out, status: 200, statusText: 'OK', headers: {} }
      })
  }
  http.get = (url) => handle('GET', url, null)
  http.post = (url, body) => handle('POST', url, body)
  return {
    calls,
    count(method, url) { return calls.filter((c) => c.method === method && c.url === url).length },
    restore() { http.get = realGet; http.post = realPost },
  }
}

function freshReview(options = {}) {
  return useProposalReview(12, 'abcdefgh', {
    pollMs: 60_000,
    recoverAttempts: 1,
    recoverWaitMs: 0,
    ...options,
  })
}

// ---------------------------------------------------------------- 确认前已是 APPLIED

console.log('== 确认前重验：权威状态已经执行 ==')

await t('确认前已是 APPLIED：不 POST，按「已保存」处理并通知这本账', async () => {
  let current = proposal()
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => current,
    [`POST ${CONFIRM}`]: () => { throw new Error('已执行还发了确认请求') },
  })
  const seen = []
  const off = onBookChanged((payload) => seen.push(payload))
  const review = freshReview()
  try {
    await review.load()
    current = proposal({ status: 'APPLIED', can_confirm: false, result: [{ voucher_no: '记0012' }] })
    const result = await review.confirm('pw')
    assert.equal(result.ok, true, '已执行却说没保存')
    assert.equal(result.recovered, true)
    assert.equal(stub.count('POST', CONFIRM), 0)
    assert.equal(review.terminal.value, true)
    assert.equal(review.proposal.value.result.length, 1)
    await wait(40)
    assert.ok(seen.some((p) => p.bookId === 12), '没有通知这本账的缓存作废')
  } finally { off(); stub.restore(); review.stop() }
})

// ---------------------------------------------------------------- 换目标后的迟到响应

console.log('')
console.log('== 换目标：迟到的确认 / 驳回 / 核实响应 ==')

await t('确认期间换提案：迟到的确认响应不能写进新提案', async () => {
  const gate = deferred()
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(),
    [`GET ${OTHER}`]: () => proposal({ id: 'zzzzzzzz', preview_digest: 'digest-2' }),
    [`POST ${CONFIRM}`]: () => gate.promise.then(() => proposal({
      status: 'APPLIED', can_confirm: false, result: [{ voucher_no: '记0012' }],
    })),
  })
  const review = freshReview()
  try {
    await review.load()
    const pending = review.confirm('pw')
    await until(() => stub.count('POST', CONFIRM) === 1, '确认请求发出')
    await review.retarget(12, 'zzzzzzzz')
    gate.resolve()
    const result = await pending
    assert.equal(result.ok, false)
    assert.equal(result.reason, 'retargeted')
    assert.equal(review.proposal.value.id, 'zzzzzzzz', '旧提案的执行回执盖到了新提案上')
    assert.equal(review.status.value, 'PENDING')
    assert.equal(review.busy.value, false)
  } finally { stub.restore(); review.stop() }
})

await t('A→B→A：回到同一张后，旧响应仍然作废（不能只比目标 key）', async () => {
  const gate = deferred()
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(), // 回到 A 时服务端仍是待审
    [`GET ${OTHER}`]: () => proposal({ id: 'zzzzzzzz', preview_digest: 'digest-2' }),
    [`POST ${CONFIRM}`]: () => gate.promise.then(() => proposal({
      status: 'APPLIED', can_confirm: false, result: [{ voucher_no: '记0012' }],
    })),
  })
  const review = freshReview()
  try {
    await review.load()
    const pending = review.confirm('pw')
    await until(() => stub.count('POST', CONFIRM) === 1, '确认请求发出')
    await review.retarget(12, 'zzzzzzzz')
    await review.retarget(12, 'abcdefgh')
    gate.resolve()
    const result = await pending
    assert.equal(result.ok, false)
    assert.equal(result.reason, 'retargeted')
    assert.equal(review.proposal.value.id, 'abcdefgh')
    assert.equal(review.status.value, 'PENDING', 'A→B→A 之后旧回执还是把页面改成了 APPLIED')
  } finally { stub.restore(); review.stop() }
})

await t('驳回期间换提案：迟到的驳回响应不能把新提案标成已驳回', async () => {
  const gate = deferred()
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(),
    [`GET ${OTHER}`]: () => proposal({ id: 'zzzzzzzz', preview_digest: 'digest-2' }),
    [`POST ${REJECT}`]: () => gate.promise.then(() => proposal({
      status: 'REJECTED', can_confirm: false,
    })),
  })
  const review = freshReview()
  try {
    await review.load()
    const pending = review.reject()
    await until(() => stub.count('POST', REJECT) === 1, '驳回请求发出')
    await review.retarget(12, 'zzzzzzzz')
    gate.resolve()
    const result = await pending
    assert.equal(result.ok, false)
    assert.equal(result.reason, 'retargeted')
    assert.equal(review.proposal.value.id, 'zzzzzzzz')
    assert.equal(review.status.value, 'PENDING', '新提案被旧驳回回执改成了 REJECTED')
    assert.equal(review.busy.value, false)
  } finally { stub.restore(); review.stop() }
})

await t('结果不明后换提案：旧核实只问旧提案，不清新提案的 busy', async () => {
  const gate = deferred()
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(),
    [`GET ${OTHER}`]: () => proposal({ id: 'zzzzzzzz', preview_digest: 'digest-2' }),
    [`POST ${CONFIRM}`]: () => ({ __error: new Error('Network Error') }),
    [`POST ${OTHER_CONFIRM}`]: () => gate.promise.then(() => proposal({
      id: 'zzzzzzzz', preview_digest: 'digest-2',
      status: 'APPLIED', can_confirm: false, result: [{ voucher_no: '记0013' }],
    })),
  })
  const review = freshReview({ recoverAttempts: 3, recoverWaitMs: 25 })
  try {
    await review.load()
    const oldConfirm = review.confirm('pw')
    await until(() => review.verifying.value, '进入「正在核实」')
    await review.retarget(12, 'zzzzzzzz')
    const newConfirm = review.confirm('pw2')
    await until(() => stub.count('POST', OTHER_CONFIRM) === 1, '新提案的确认发出')
    const getsAfterStart = stub.count('GET', OTHER)

    // 旧核实按配置要跑 75ms；等过这个窗口，它必须已经作废且没碰新提案。
    await wait(150)
    assert.equal(stub.count('GET', OTHER), getsAfterStart, '旧核实去轮询了新提案')
    assert.equal(review.busy.value, true, '旧核实的 finally 清掉了新提案的 busy')
    assert.equal(review.proposal.value.id, 'zzzzzzzz')
    assert.equal(review.status.value, 'PENDING')

    gate.resolve()
    const freshResult = await newConfirm
    assert.equal(freshResult.ok, true)
    const staleResult = await oldConfirm
    assert.equal(staleResult.reason, 'retargeted')
  } finally { stub.restore(); review.stop() }
})

await t('结果不明但核实到 APPLIED：通知发起账套，也不重发', async () => {
  let status = 'PENDING'
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal({ status, can_confirm: status === 'PENDING' }),
    [`POST ${CONFIRM}`]: () => {
      status = 'APPLIED' // 服务端其实执行了，只是响应没回来
      return { __error: new Error('Network Error') }
    },
  })
  const seen = []
  const off = onBookChanged((payload) => seen.push(payload))
  const review = freshReview({ recoverAttempts: 2, recoverWaitMs: 0 })
  try {
    await review.load()
    const result = await review.confirm('pw')
    assert.equal(result.ok, true)
    assert.equal(result.recovered, true)
    assert.equal(stub.count('POST', CONFIRM), 1, '核实成功后又重发了一次')
    await wait(40)
    assert.ok(seen.some((p) => p.bookId === 12), '真实成功没有通知 —— 别的标签页还停在旧数上')
  } finally { off(); stub.restore(); review.stop() }
})

await t('迟到的状态校验响应不能覆盖新提案，也不点亮新提案的失效标记', async () => {
  const gate = deferred()
  let detailCalls = 0
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => {
      detailCalls += 1
      // 第一趟是初始加载；第二趟是切回前台的状态校验，卡住后再换目标。
      if (detailCalls === 1) return proposal()
      return gate.promise.then(() => proposal({ preview_digest: 'digest-changed' }))
    },
    [`GET ${OTHER}`]: () => proposal({ id: 'zzzzzzzz', preview_digest: 'digest-2' }),
  })
  const review = freshReview()
  try {
    await review.load()
    review.start()
    window.dispatchEvent(new Event('focus'))
    await until(() => detailCalls === 2, '状态校验发出')
    await review.retarget(12, 'zzzzzzzz')
    gate.resolve()
    await wait(20)
    assert.equal(review.proposal.value.id, 'zzzzzzzz')
    assert.equal(review.proposal.value.preview_digest, 'digest-2')
    assert.equal(review.staleDetected.value, false, '旧目标的状态校验点亮了新目标的失效标记')
  } finally { stub.restore(); review.stop() }
})

await t('无效账套/提案号：只清页面，不 load、不轮询、不发请求', async () => {
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(),
  })
  const review = freshReview()
  try {
    await review.retarget(0, 'abcdefgh')
    await review.retarget(-1, 'abcdefgh')
    await review.retarget(12, 'short')
    await review.retarget(12, 'bad/id')
    assert.equal(review.proposal.value, null)
    assert.equal(stub.calls.length, 0, '无效目标仍然发了请求')
    review.start()
    window.dispatchEvent(new Event('focus'))
    await wait(20)
    assert.equal(stub.calls.length, 0, '轮询对无效目标发了请求')
    assert.equal((await review.confirm('pw')).reason, 'missing')
    assert.equal(stub.calls.length, 0, '无效目标上的确认发了请求')

    // 换回合法目标才加载。
    await review.retarget(12, 'abcdefgh')
    assert.equal(review.proposal.value.id, 'abcdefgh')
    assert.equal(stub.count('GET', DETAIL), 1)
  } finally { stub.restore(); review.stop() }
})

// ---------------------------------------------------------------- 通知的账套

console.log('')
console.log('== 通知：按这一趟操作的账套 ==')

await t('换到另一本账后确认：通知 13，不是创建时的 12', async () => {
  const stub = stubHttp({
    [`GET ${BOOK13}`]: () => proposal({ book_id: 13 }),
    [`POST ${BOOK13_CONFIRM}`]: () => proposal({
      book_id: 13, status: 'APPLIED', can_confirm: false, result: [{ voucher_no: '记0014' }],
    }),
  })
  const seen = []
  const off = onBookChanged((payload) => seen.push(payload))
  const review = freshReview()
  try {
    await review.retarget(13, 'abcdefgh')
    const result = await review.confirm('pw')
    assert.equal(result.ok, true)
    await wait(40)
    assert.ok(seen.some((p) => p.bookId === 13), '没有通知当前账套')
    assert.equal(seen.some((p) => p.bookId === 12), false, '通知了创建时的旧账套')
  } finally { off(); stub.restore(); review.stop() }
})

await t('确认响应迟到但写入已成功：通知发起账套，不通知新账套', async () => {
  const gate = deferred()
  const other13 = '/books/13/mcp-proposals/zzzzzzzz'
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(),
    [`GET ${other13}`]: () => proposal({ id: 'zzzzzzzz', book_id: 13, preview_digest: 'digest-2' }),
    [`POST ${CONFIRM}`]: () => gate.promise.then(() => proposal({
      status: 'APPLIED', can_confirm: false, result: [{ voucher_no: '记0015' }],
    })),
  })
  const seen = []
  const off = onBookChanged((payload) => seen.push(payload))
  const review = freshReview()
  try {
    await review.load()
    const pending = review.confirm('pw')
    await until(() => stub.count('POST', CONFIRM) === 1, '确认请求发出')
    await review.retarget(13, 'zzzzzzzz')
    gate.resolve()
    const result = await pending
    assert.equal(result.reason, 'retargeted')
    assert.equal(review.proposal.value.book_id, 13)
    assert.equal(review.status.value, 'PENDING', '旧回执盖到了新账套的提案上')
    await wait(40)
    assert.ok(seen.some((p) => p.bookId === 12), '写入已成功却没通知发起账套')
    assert.equal(seen.some((p) => p.bookId === 13), false, '通知成了新账套')
  } finally { off(); stub.restore(); review.stop() }
})

await t('驳回成功：通知发起账套，列表能跟着同步', async () => {
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(),
    [`POST ${REJECT}`]: () => proposal({ status: 'REJECTED', can_confirm: false }),
  })
  const seen = []
  const off = onBookChanged((payload) => seen.push(payload))
  const review = freshReview()
  try {
    await review.load()
    const result = await review.reject()
    assert.equal(result.ok, true)
    await wait(40)
    assert.ok(seen.some((p) => p.bookId === 12), '驳回后没有通知账套')
  } finally { off(); stub.restore(); review.stop() }
})

// ---------------------------------------------------------------- 过期

console.log('')
console.log('== 过期：终态不按时间误判 ==')

await t('APPLIED / REJECTED / STALE / REVOKED 过了时间也不算「过期」', async () => {
  for (const status of ['APPLIED', 'REJECTED', 'STALE', 'REVOKED']) {
    const stub = stubHttp({
      [`GET ${DETAIL}`]: () => proposal({
        status, can_confirm: false, expires_at: past(), blocked_reason: `提案状态为 ${status}`,
      }),
    })
    const review = freshReview()
    try {
      await review.load()
      assert.equal(review.terminal.value, true, `${status} 不是终态`)
      assert.equal(review.expired.value, false, `${status} 被误判成过期（已保存的会被说没落库）`)
    } finally { stub.restore(); review.stop() }
  }
})

await t('还能确认的提案过了时间才算过期；不认识的终态也照实处理', async () => {
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal({ expires_at: past() }),
  })
  const review = freshReview()
  try {
    await review.load()
    assert.equal(review.terminal.value, false)
    assert.equal(review.expired.value, true)
    assert.equal(review.canConfirm.value, false)
  } finally { stub.restore(); review.stop() }

  const unknown = stubHttp({
    [`GET ${DETAIL}`]: () => proposal({ status: 'SOMETHING', can_confirm: false, expires_at: past() }),
  })
  const other = freshReview()
  try {
    await other.load()
    assert.equal(other.terminal.value, false, '未知状态被当成终态')
    assert.equal(other.expired.value, true, '未知状态过期没反映出来')
  } finally { unknown.restore(); other.stop() }
})

// ---------------------------------------------------------------- 阻塞文案

console.log('')
console.log('== 阻塞文案：机器状态换成大白话 ==')

await t('STALE / REVOKED / EXPIRED 的机器状态不再原样显示', () => {
  const cases = [
    ['STALE', '提案状态为 STALE', /账上的内容已经变了/],
    ['REVOKED', '提案状态为 REVOKED', /来源已失效/],
    ['EXPIRED', '提案状态为 EXPIRED', /已经过期/],
  ]
  for (const [status, blocked_reason, expected] of cases) {
    const text = blockedSummary(proposal({ status, can_confirm: false, blocked_reason }))
    assert.match(text, expected, `${status} 没有换成大白话`)
    assert.doesNotMatch(text, /[A-Z]{3,}/, `${status} 的英文状态原样漏到了页面上`)
  }
})

await t('服务端已经给了人话就留着；已执行 / 已驳回不报阻塞', () => {
  assert.equal(
    blockedSummary(proposal({ status: 'STALE', can_confirm: false, blocked_reason: '原凭证内容已变化' })),
    '原凭证内容已变化',
  )
  assert.equal(blockedSummary(proposal({ status: 'APPLIED', can_confirm: false, blocked_reason: '提案状态为 APPLIED' })), '')
  assert.equal(blockedSummary(proposal({ status: 'REJECTED', can_confirm: false, blocked_reason: '提案状态为 REJECTED' })), '')
})

// ---------------------------------------------------------------- 方法边界去重

console.log('')
console.log('== 方法边界：重复确认 / 驳回 ==')

await t('确认在途时，第二次确认和驳回都回 busy，且不补发请求', async () => {
  const gate = deferred()
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(),
    [`POST ${CONFIRM}`]: () => gate.promise.then(() => proposal({ status: 'APPLIED', can_confirm: false })),
  })
  const review = freshReview()
  try {
    await review.load()
    const first = review.confirm('pw')
    await until(() => review.busy.value && stub.count('POST', CONFIRM) === 1, '确认在途')
    assert.equal((await review.confirm('pw2')).reason, 'busy')
    assert.equal((await review.reject()).reason, 'busy')
    assert.equal(stub.count('POST', CONFIRM), 1, '重复确认又发了一次请求')
    assert.equal(stub.count('POST', REJECT), 0)
    gate.resolve()
    assert.equal((await first).ok, true)
  } finally { stub.restore(); review.stop() }
})

await t('结果不明、正在核实时，再点确认也回 busy，不重发', async () => {
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(),
    [`POST ${CONFIRM}`]: () => ({ __error: new Error('Network Error') }),
  })
  const review = freshReview({ recoverAttempts: 2, recoverWaitMs: 30 })
  try {
    await review.load()
    const first = review.confirm('pw')
    await until(() => review.verifying.value, '进入「正在核实」')
    assert.equal((await review.confirm('pw2')).reason, 'busy')
    assert.equal((await review.reject()).reason, 'busy')
    assert.equal(stub.count('POST', CONFIRM), 1, '核实时又发了一次确认')
    assert.equal((await first).reason, 'unknown')
  } finally { stub.restore(); review.stop() }
})

console.log('')
console.log('== 状态轮询与审核动作交错 ==')

await t('确认前发出的轮询晚回，不能把已执行提案改回待审', async () => {
  const quiet = deferred()
  let gets = 0
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => {
      gets += 1
      return gets === 2 ? quiet.promise : proposal()
    },
    [`POST ${CONFIRM}`]: () => proposal({
      status: 'APPLIED', can_confirm: false, result: [{ voucher_no: '记0012' }],
    }),
  })
  const review = freshReview()
  try {
    await review.load()
    review.start()
    window.dispatchEvent(new Event('focus'))
    await until(() => gets === 2, '聚合状态轮询发出')

    const result = await review.confirm('pw')
    assert.equal(result.ok, true)
    assert.equal(review.status.value, 'APPLIED')

    quiet.resolve(proposal())
    await wait(30)
    assert.equal(review.status.value, 'APPLIED', '旧轮询把已执行提案改回了待审')
    assert.equal(review.canConfirm.value, false, '已执行提案被旧轮询重新点亮确认')
  } finally { stub.restore(); review.stop() }
})

await t('两次状态轮询乱序返回，旧回包不能覆盖新回包', async () => {
  const first = deferred()
  const second = deferred()
  let gets = 0
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => {
      gets += 1
      if (gets === 2) return first.promise
      if (gets === 3) return second.promise
      return proposal()
    },
  })
  const review = freshReview()
  try {
    await review.load()
    review.start()
    window.dispatchEvent(new Event('focus'))
    window.dispatchEvent(new Event('focus'))
    await until(() => gets === 3, '两趟状态轮询都发出')

    second.resolve(proposal({
      status: 'REJECTED', can_confirm: false, blocked_reason: '已驳回',
    }))
    await wait(20)
    assert.equal(review.status.value, 'REJECTED')

    first.resolve(proposal())
    await wait(20)
    assert.equal(review.status.value, 'REJECTED', '先发的旧轮询覆盖了后发的新状态')
  } finally { stub.restore(); review.stop() }
})

console.log('')
console.log('== 审核页卸载：迟到回包与核实循环 ==')

await t('卸载后确认前重验晚回：不再发确认，也不改旧页', async () => {
  const gate = deferred()
  let gets = 0
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => {
      gets += 1
      return gets === 2 ? gate.promise : proposal()
    },
    [`POST ${CONFIRM}`]: () => proposal({ status: 'APPLIED', can_confirm: false }),
  })
  const review = freshReview()
  try {
    await review.load()
    const pending = review.confirm('pw')
    await until(() => gets === 2, '确认前重验发出')
    review.dispose()
    gate.resolve(proposal())
    const result = await pending
    assert.equal(result.reason, 'retargeted')
    assert.equal(stub.count('POST', CONFIRM), 0, '离页后仍把确认请求发出去了')
    assert.equal(review.status.value, 'PENDING')
    assert.equal(review.staleDetected.value, false)
  } finally { stub.restore(); review.stop() }
})

await t('确认请求在途卸载：晚到回执不能把旧页改成已执行', async () => {
  const gate = deferred()
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(),
    [`POST ${CONFIRM}`]: () => gate.promise.then(() => proposal({
      status: 'APPLIED', can_confirm: false, result: [{ voucher_no: '记0012' }],
    })),
  })
  const review = freshReview()
  try {
    await review.load()
    const pending = review.confirm('pw')
    await until(() => stub.count('POST', CONFIRM) === 1, '确认请求发出')
    review.dispose()
    gate.resolve()
    const result = await pending
    assert.equal(result.reason, 'retargeted')
    assert.equal(review.status.value, 'PENDING')
    assert.equal(review.terminal.value, false, '离页后的回执仍改写了旧实例')
  } finally { stub.restore(); review.stop() }
})

await t('结果不明核实期间卸载：停止后续查询，也不再写「没核实到」', async () => {
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(),
    [`POST ${CONFIRM}`]: () => ({ __error: new Error('Network Error') }),
  })
  const review = freshReview({ recoverAttempts: 3, recoverWaitMs: 20 })
  try {
    await review.load()
    const pending = review.confirm('pw')
    await until(() => review.verifying.value, '进入结果核实')
    review.dispose()
    const getsAfterStop = stub.count('GET', DETAIL)
    await wait(80)
    assert.equal(stub.count('GET', DETAIL), getsAfterStop, '离页后核实循环仍在查状态')
    assert.equal(review.stateUnknown.value, false, '离页后仍把旧实例写成了状态未知')
    assert.equal((await pending).reason, 'retargeted')
  } finally { stub.restore(); review.stop() }
})

await t('驳回请求在途卸载：晚到回执不能把旧页标成已驳回', async () => {
  const gate = deferred()
  const stub = stubHttp({
    [`GET ${DETAIL}`]: () => proposal(),
    [`POST ${REJECT}`]: () => gate.promise.then(() => proposal({
      status: 'REJECTED', can_confirm: false,
    })),
  })
  const review = freshReview()
  try {
    await review.load()
    const pending = review.reject()
    await until(() => stub.count('POST', REJECT) === 1, '驳回请求发出')
    review.dispose()
    gate.resolve()
    const result = await pending
    assert.equal(result.reason, 'retargeted')
    assert.equal(review.status.value, 'PENDING')
    assert.equal(review.terminal.value, false, '离页后的驳回回执仍改写了旧实例')
  } finally { stub.restore(); review.stop() }
})

console.log('')
console.log(`通过 ${pass} / 失败 ${fail}`)
await vite.close()
process.exit(fail === 0 ? 0 : 1)
