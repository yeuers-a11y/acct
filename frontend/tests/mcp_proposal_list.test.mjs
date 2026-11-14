/**
 * 「待审核的 AI 提案」列表：部分失败、并发换代、自动刷新接线。
 *
 * 用户报的现象：一本账的提案接口抖一下，整个列表就空了/只报一句失败，
 * 而且状态停在打开页面那一刻 —— 别的标签页确认完，这里还得手动点刷新。
 *
 * 钉住三件事：
 *   1. 部分账套失败时，成功账套照常更新，失败账套**保留上次的行**，
 *      并在表上方点名是哪本账失败（不能只在空态分支里说失败）；
 *   2. 切账套/前台连点导致的两趟并发，晚到的旧回执不许覆盖新结果；
 *   3. 前台、同一浏览器账套变更、30 秒可见轮询都接上，卸载时清干净。
 *
 * 判定逻辑跑**页面源码里抠出的 loadProposals**（与 frontend_consistency
 * 的 harness 同一种做法），不复制一份等价实现。
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'

const read = (p) => fs.readFileSync(new URL(p, import.meta.url), 'utf8')
const VIEW = read('../src/views/ExternalExtensionsView.vue')
const LATEST = read('../src/composables/useLatestLoad.js')

/** 最小 ref：这些函数只用到 .value，不需要把整个 Vue 拽进来。 */
const ref = (value) => ({ value })

function isRegexStart(src, k) {
  let j = k - 1
  while (j >= 0 && /\s/.test(src[j])) j--
  if (j < 0) return true
  if ('([{,;=:!&|?+-*%<>~^'.includes(src[j])) return true
  const m = /([A-Za-z_$][\w$]*)$/.exec(src.slice(0, j + 1))
  return !!m && ['return', 'typeof', 'case', 'in', 'of', 'new', 'delete', 'void',
    'instanceof', 'do', 'else', 'yield', 'await'].includes(m[1])
}

/** 配平括号，跳过字符串、注释与正则字面量（照抄 frontend_consistency）。 */
function matchBracket(src, start, open, close) {
  let depth = 0
  let quote = null
  let k = start
  while (k < src.length) {
    const c = src[k]
    if (quote) {
      if (c === '\\') { k += 2; continue }
      if (c === quote) quote = null
      k++
      continue
    }
    if (c === '/' && src[k + 1] === '/') {
      const nl = src.indexOf('\n', k)
      k = nl === -1 ? src.length : nl
      continue
    }
    if (c === '/' && src[k + 1] === '*') {
      const end = src.indexOf('*/', k + 2)
      k = end === -1 ? src.length : end + 2
      continue
    }
    if (c === '/' && isRegexStart(src, k)) {
      k++
      let inClass = false
      while (k < src.length) {
        if (src[k] === '\\') { k += 2; continue }
        if (src[k] === '[') inClass = true
        else if (src[k] === ']') inClass = false
        else if (src[k] === '/' && !inClass) { k++; break }
        else if (src[k] === '\n') break
        k++
      }
      continue
    }
    if (c === "'" || c === '"' || c === '`') { quote = c; k++; continue }
    if (c === open) depth++
    else if (c === close) { depth--; if (depth === 0) return k }
    k++
  }
  return -1
}

function grabFn(name, src) {
  const m = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(src)
  assert.ok(m, `源码里找不到 function ${name}(`)
  const openParen = src.indexOf('(', m.index)
  const closeParen = matchBracket(src, openParen, '(', ')')
  assert.ok(closeParen !== -1, `${name} 的参数表没配平`)
  const bodyStart = src.indexOf('{', closeParen)
  const bodyEnd = matchBracket(src, bodyStart, '{', '}')
  assert.ok(bodyEnd !== -1, `${name} 的函数体没配平`)
  return src.slice(m.index, bodyEnd + 1)
}

/** 真实源码里的换代守卫（只把 ref / isCanceled 两个依赖递进去）。 */
const useLatestLoad = new Function('ref', 'isCanceled', `
  const STALE = Symbol('stale-response')
  ${grabFn('useLatestLoad', LATEST)}
  return useLatestLoad`)(ref, () => false)

function deferred() {
  let resolve
  const promise = new Promise((r) => { resolve = r })
  return { promise, resolve }
}

function harness() {
  const latest = useLatestLoad('test/mcp-proposals')
  const h = {
    proposalsEnabled: ref(true),
    writableBooks: ref([]),
    proposals: ref([]),
    proposalError: ref(''),
    calls: [],
    handler: () => Promise.resolve([]),
  }
  const deps = {
    proposalsEnabled: h.proposalsEnabled,
    writableBooks: h.writableBooks,
    proposals: h.proposals,
    proposalError: h.proposalError,
    runProposals: latest.run,
    proposalsStale: latest.isStale,
    listProposals: (bookId) => {
      h.calls.push(bookId)
      return h.handler(bookId)
    },
  }
  h.loadProposals = new Function('deps', `
    const { proposalsEnabled, writableBooks, proposals, proposalError,
            runProposals, proposalsStale, listProposals } = deps
    ${grabFn('loadProposals', VIEW)}
    return loadProposals`)(deps)
  return h
}

// ---------------------------------------------------------------- 行为

test('部分账套失败：成功账套更新，失败账套保留上次的行，并点名失败账套', async () => {
  const h = harness()
  h.writableBooks.value = [
    { id: 1, name: '甲公司' },
    { id: 2, name: '乙公司' },
  ]
  h.proposals.value = [
    { id: 'a-old', book_id: 1, book_name: '甲公司', created_at: '2026-11-01' },
    { id: 'b-old', book_id: 2, book_name: '乙公司', created_at: '2026-11-02' },
  ]
  h.handler = (bookId) => (bookId === 1
    ? Promise.resolve([{ id: 'a-new', book_id: 1, created_at: '2026-11-03' }])
    : Promise.reject(Object.assign(new Error('boom'), {
      response: { data: { detail: '网络异常' } },
    })))

  await h.loadProposals()

  assert.deepEqual(h.proposals.value.map((row) => row.id), ['a-new', 'b-old'],
    '失败的账套被清空了，或者成功账套没有更新')
  assert.match(h.proposalError.value, /部分加载失败/, '没有说明这是部分失败')
  assert.match(h.proposalError.value, /乙公司/, '没有点名是哪本账失败了')
  assert.match(h.proposalError.value, /网络异常/, '没有带上服务端的失败原因')
  assert.doesNotMatch(h.proposalError.value, /甲公司/, '把成功的账套也报成失败了')
  assert.deepEqual(h.calls, [1, 2])
})

test('全部失败也不清空上次结果，错误条覆盖所有失败账套', async () => {
  const h = harness()
  h.writableBooks.value = [{ id: 1, name: '甲公司' }, { id: 2, name: '乙公司' }]
  h.proposals.value = [{ id: 'old', book_id: 1, book_name: '甲公司' }]
  h.handler = () => Promise.reject(new Error('断网'))

  await h.loadProposals()

  assert.deepEqual(h.proposals.value.map((row) => row.id), ['old'],
    '全失败时把上次成功加载的提案擦掉了')
  assert.match(h.proposalError.value, /甲公司/)
  assert.match(h.proposalError.value, /乙公司/)
  assert.doesNotMatch(h.proposalError.value, /部分/, '全失败不该说成部分失败')
})

test('全成功：上一次的错误条收掉', async () => {
  const h = harness()
  h.writableBooks.value = [{ id: 1, name: '甲公司' }]
  h.proposalError.value = '上一次的失败'
  h.handler = () => Promise.resolve([{ id: 'ok', book_id: 1 }])

  await h.loadProposals()

  assert.deepEqual(h.proposals.value.map((row) => row.id), ['ok'])
  assert.equal(h.proposalError.value, '')
})

test('并发换代：晚到的旧账套回执不许覆盖新账套的结果', async () => {
  const h = harness()
  const first = deferred()
  const second = deferred()
  h.writableBooks.value = [{ id: 1, name: '甲公司' }]
  h.handler = (bookId) => (bookId === 1 ? first.promise : second.promise)

  const p1 = h.loadProposals()
  h.writableBooks.value = [{ id: 2, name: '乙公司' }]
  const p2 = h.loadProposals()

  // 新账套先回，旧账套后回 —— 旧回执是过期的那一趟。
  second.resolve([{ id: 'b', book_id: 2, created_at: '2026-11-02' }])
  await p2
  first.resolve([{ id: 'a', book_id: 1, created_at: '2026-11-03' }])
  await p1

  assert.deepEqual(h.proposals.value.map((row) => row.id), ['b'],
    '旧账套的晚到回执覆盖了新账套的列表')
  assert.equal(h.proposalError.value, '')
})

// ---------------------------------------------------------------- 接线

test('部分失败提示独立挂在表格上方，不是只放在空态分支里', () => {
  const errorAt = VIEW.indexOf('v-if="proposalError"')
  const tableAt = VIEW.indexOf('<el-table v-if="proposals.length"')
  assert.ok(errorAt > 0, '页面上没有独立的失败提示')
  assert.ok(tableAt > errorAt, '失败提示不在表格上方 —— 有数据时看不到它')
  assert.doesNotMatch(VIEW, /v-else-if="proposalError"/,
    '失败提示仍只挂在空态分支上')
})

test('前台 / 本地账套变更 / 30 秒可见轮询都接到列表，卸载时清理', () => {
  assert.match(VIEW, /useLatestLoad\('mcp\/proposals'\)/, '没有接换代守卫')
  assert.match(VIEW, /proposalsStale\(settled\)/, '拿到回执后没检查是不是过期的')
  assert.match(VIEW, /onBookChanged\(/, '没有订阅同一浏览器的账套变更')
  assert.match(VIEW, /window\.addEventListener\('focus'/, '切回前台没有重取')
  assert.match(VIEW, /document\.addEventListener\('visibilitychange'/, '没有处理标签页可见性')
  assert.match(VIEW, /setInterval\(/, '没有待审列表轮询')
  assert.match(VIEW, /30000/, '轮询间隔不是 30 秒')
  assert.match(VIEW, /document\.hidden/, '文档不可见时仍在轮询')
  assert.match(VIEW, /loadProposals\(\{ silent: true \}\)/, '后台重取会亮 loading 挡点击')
  assert.match(VIEW, /clearInterval\(/, '卸载时没有清掉轮询')
  assert.match(VIEW, /stopBookChange\?\.\(\)/, '卸载时没有退订账套变更')
  assert.match(VIEW, /removeEventListener\('focus'/, '卸载时没有摘掉 focus 监听')
  assert.match(VIEW, /removeEventListener\('visibilitychange'/, '卸载时没有摘掉可见性监听')
})
