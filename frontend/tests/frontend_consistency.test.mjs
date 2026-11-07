/**
 * 前端一致性与测试护栏（审查 F51 / F59 / F60 / F61 / F62 / F64）。
 *
 * 这些缺陷的共同点是「判据写在了错误的地方」：角色比较各自一份、差额走浮点、
 * 删除锁定看顶栏而不是这一行、并发旧响应覆盖新数据、金额走 Number、
 * 读失败伪装成空列表。所以这里既跑**线上源码里的函数**（抠出来执行），
 * 也守住「只有一个权威实现」这类结构规则。
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { normalizeRole, isWritableRole } from '../src/utils/roles.js'

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const read = (p) => fs.readFileSync(path.resolve(ROOT, p), 'utf8')
/** 最小 ref：这些函数只用到 .value，不需要把整个 Vue 拽进来。 */
const ref = (value) => ({ value })
const tick = () => new Promise((resolve) => setImmediate(resolve))

function deferred() {
  let resolve
  const promise = new Promise((r) => { resolve = r })
  return { promise, resolve }
}

/**
 * 配平括号，跳过字符串、注释与正则字面量。
 *
 * 照抄 tests/test_recheck_load_failure.test.mjs 里那份 —— .vue 的函数体里
 * 有 `` `模板 ${x}` ``、有 ``/^\/plugins\//`` 这种正则，按字符数数括号会腰斩。
 */
function isRegexStart(src, k) {
  let j = k - 1
  while (j >= 0 && /\s/.test(src[j])) j--
  if (j < 0) return true
  if ('([{,;=:!&|?+-*%<>~^'.includes(src[j])) return true
  const m = /([A-Za-z_$][\w$]*)$/.exec(src.slice(0, j + 1))
  return !!m && ['return', 'typeof', 'case', 'in', 'of', 'new', 'delete', 'void',
    'instanceof', 'do', 'else', 'yield', 'await'].includes(m[1])
}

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

function walk(dir) {
  const out = []
  for (const name of fs.readdirSync(dir)) {
    const p = path.join(dir, name)
    if (fs.statSync(p).isDirectory()) out.push(...walk(p))
    else if (/\.(js|vue)$/.test(name)) out.push(p)
  }
  return out
}

// ---------------------------------------------------------------- F51

test('F51 角色归一口径与后端 normalize_role 一致', () => {
  assert.equal(normalizeRole('owner'), 'OWNER')
  assert.equal(normalizeRole(' OWNER '), 'OWNER')
  assert.equal(normalizeRole(null), '')
  assert.equal(isWritableRole('accountant '), true)
  assert.equal(isWritableRole('OWNER'), true)
  assert.equal(isWritableRole('viewer'), false)
  assert.equal(isWritableRole(undefined), false)
})

test('F51 三处角色判据都走同一个 helper，没有第二份归一化', () => {
  const src = path.join(ROOT, 'src')
  const offenders = []
  for (const file of walk(src)) {
    const rel = path.relative(ROOT, file)
    if (rel === 'src/utils/roles.js') continue
    const text = fs.readFileSync(file, 'utf8')
    if (/WRITABLE_ROLES\s*=\s*\[/.test(text)) offenders.push(`${rel}: 重复定义 WRITABLE_ROLES`)
    // 只认可执行代码里的内联归一；注释里的反面教材不算。
    const code = text
      .replace(/\/\*[\s\S]*?\*\//g, '')
      .replace(/<!--[\s\S]*?-->/g, '')
      .replace(/^\s*\/\/.*$/gm, '')
    if (/String\([^)]*\.role[^)]*\)\s*\.trim\(\)\s*\.toUpperCase\(\)/i.test(code)) {
      offenders.push(`${rel}: 又写了一份角色归一化`)
    }
  }
  assert.deepEqual(offenders, [], offenders.join('\n'))

  const session = read('src/stores/session.js')
  const print = read('src/utils/printTemplate.js')
  const runtime = read('src/plugins/runtime.js')
  assert.match(session, /import \{ isWritableRole \} from '@\/utils\/roles'/,
    'session.js 没有从 utils/roles 引入判据')
  assert.match(print, /import \{ isWritableRole, normalizeRole \} from '\.\/roles\.js'/,
    'printTemplate.js 没有从 utils/roles 引入判据')
  assert.match(runtime, /import \{ isWritableRole \} from '@\/utils\/roles'/,
    'runtime.js 没有从 utils/roles 引入判据')
  assert.match(session, /canWrite: \(s\) => !!s\.currentBook && isWritableRole\(s\.currentBook\.role\)/)
  assert.match(print, /normalizeRole\(ctx\.role\) === 'OWNER'/)
  assert.match(runtime, /canWrite: isWritableRole\(book\.role\)/)
})

// ---------------------------------------------------------------- F60

test('F60 删除锁定看这一行自己的期间，不是顶栏期间', () => {
  const LIST = read('src/views/voucher/VoucherList.vue')
  const fn = new Function('store',
    `${grabFn('isLocked', LIST)}; return isLocked`)
  const store = {
    currentPeriod: { id: 2, locked: false },
    periods: [{ id: 1, locked: true }, { id: 2, locked: false }],
  }
  const isLocked = fn(store)

  // 顶栏停在已结账的 1 月，但这一行属于未结账的 2 月 → 不能被灰掉。
  store.currentPeriod = { id: 1, locked: true }
  assert.equal(isLocked({ status: 'UNPOSTED', period_id: 2 }), false,
    '顶栏的已结账把别的月份的行一起锁死了')
  // 顶栏停在未结账的 2 月，但这一行属于已结账的 1 月 → 必须锁。
  store.currentPeriod = { id: 2, locked: false }
  assert.equal(isLocked({ status: 'UNPOSTED', period_id: 1 }), true,
    '已结账月份的行按钮还是亮的，点下去才被后端拒绝')
  // 已记账凭证永远锁。
  assert.equal(isLocked({ status: 'POSTED', period_id: 2 }), true)
  // 认不出这一行的期间（期间还没加载完）时才退回顶栏。
  store.currentPeriod = { id: 1, locked: true }
  assert.equal(isLocked({ status: 'UNPOSTED', period_id: 99 }), true)
})

// ---------------------------------------------------------------- F61

function flowHarness() {
  const VIEW = read('src/views/bank/FlowReconciliation.vue')
  const LATEST = read('src/composables/useLatestLoad.js')
  const latestFactory = new Function('ref', 'isCanceled', `
    const STALE = Symbol('stale-response')
    ${grabFn('useLatestLoad', LATEST)}
    return useLatestLoad`)
  const makeLatest = latestFactory(ref, () => false)
  const deps = {
    activeStatementId: ref(null),
    rows: ref([]),
    plan: ref(null),
    store: { bookId: 7, canWrite: true },
    ElMessage: { error: (m) => deps.said.push(m) },
    api: {},
    rowsLoad: makeLatest('bank/rows'),
    planLoad: makeLatest('bank/plan'),
    said: [],
  }
  const factory = new Function('deps', `
    const { activeStatementId, rows, plan, store, ElMessage, api,
            rowsLoad, planLoad } = deps
    ${grabFn('loadPlan', VIEW)}
    ${grabFn('loadRows', VIEW)}
    return { loadRows, loadPlan }`)
  return { ...deps, ...factory(deps) }
}

test('F61 并发两趟 loadRows：先发后到的旧清单/旧流水不许写回', async () => {
  const h = flowHarness()
  const planA = deferred()
  const planB = deferred()
  const rowsA = deferred()
  const rowsB = deferred()
  h.api.planVouchers = (_book, id) => (id === 1 ? planA.promise : planB.promise)
  h.api.listRows = (_book, id) => (id === 1 ? rowsA.promise : rowsB.promise)

  h.activeStatementId.value = 1
  const runA = h.loadRows()
  await tick()
  assert.equal(h.plan.value, null)

  h.activeStatementId.value = 2
  const runB = h.loadRows()
  await tick()

  planB.resolve({ id: 2, candidate_count: 2 })
  await tick()
  rowsB.resolve([{ id: 2 }])
  await runB
  assert.deepEqual(h.plan.value, { id: 2, candidate_count: 2 })
  assert.deepEqual(h.rows.value, [{ id: 2 }])

  // 第一份对账单的响应**最后才回来** —— 旧实现会在这里覆盖掉新数据。
  planA.resolve({ id: 1, candidate_count: 99 })
  await tick()
  rowsA.resolve([{ id: 1 }])
  await runA
  assert.deepEqual(h.plan.value, { id: 2, candidate_count: 2 },
    '上一份对账单的 plan 覆盖了当前这一份 —— 按钮会按错的清单亮/灰')
  assert.deepEqual(h.rows.value, [{ id: 2 }],
    '上一份对账单的流水覆盖了当前这一份')
})

// ---------------------------------------------------------------- F62

test('F62 账簿四视图的金额都改用 reportNumber，不再走 fmt(Number)', () => {
  for (const rel of [
    'src/views/ledger/BalanceSheet.vue',
    'src/views/ledger/DetailLedger.vue',
    'src/views/ledger/GeneralLedger.vue',
    'src/views/voucher/VoucherList.vue',
  ]) {
    const text = read(rel)
    assert.match(text, /import \{ reportNumber \} from '@\/utils\/format'/,
      `${rel} 没改用 reportNumber`)
    assert.doesNotMatch(text, /\bfmt\s*\(/, `${rel} 里还残留 fmt( —— 走 Number 会丢精度`)
  }
})

// ---------------------------------------------------------------- F64

function tokenHarness(api) {
  const VIEW = read('src/views/ExternalExtensionsView.vue')
  const deps = {
    mcpTokens: ref([{ id: 9, name: '旧密钥' }]),
    loadingTokens: ref(false),
    loadError: ref(''),
    mcpApi: api,
  }
  const fn = new Function('deps', `
    const { mcpTokens, loadingTokens, loadError, mcpApi } = deps
    ${grabFn('loadTokens', VIEW)}
    return loadTokens`)(deps)
  return { ...deps, loadTokens: fn }
}

test('F64 密钥列表加载失败：保留旧数据 + 显式错误，不伪装空列表', async () => {
  const h = tokenHarness({
    listMyTokens: async () => { throw new Error('网络异常') },
  })
  await h.loadTokens()
  assert.deepEqual(h.mcpTokens.value, [{ id: 9, name: '旧密钥' }],
    '失败把密钥列表清空了 —— 页面会显示「还没有 MCP 密钥」这句假话')
  assert.equal(h.loadError.value, '网络异常')
  assert.equal(h.loadingTokens.value, false)

  const ok = tokenHarness({ listMyTokens: async () => [{ id: 2, name: '新' }] })
  await ok.loadTokens()
  assert.deepEqual(ok.mcpTokens.value, [{ id: 2, name: '新' }])
  assert.equal(ok.loadError.value, '', '成功之后失败横幅要收掉')

  const view = read('src/views/ExternalExtensionsView.vue')
  assert.match(view, /v-if="loadError"/, '页面上没有持久的失败提示')
  assert.match(view, /v-else-if="!loadError"/,
    '失败时仍然渲染「还没有 MCP 密钥」空态')
})
