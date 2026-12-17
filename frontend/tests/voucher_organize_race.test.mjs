/**
 * 整理凭证页的账套、期间与策略守卫。
 *
 * 体检、方案预览和最终执行都跨异步边界。确认框或请求在途时切换顶栏上下文，
 * 旧结果既不能覆盖新页面，也不能拿旧方案去改新账套或新期间。
 */
import { createServer } from 'vite'
import test, { after } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const VIEW = fs.readFileSync(
  new URL('../src/views/voucher/VoucherOrganize.vue', import.meta.url), 'utf8')

const server = await createServer({
  root: ROOT, logLevel: 'error',
  server: { middlewareMode: true },
  optimizeDeps: { noDiscovery: true, include: [] },
})
const { useLatestLoad } = await server.ssrLoadModule('/src/composables/useLatestLoad.js')
after(() => server.close())

function matchBracket(src, start, open, close) {
  let depth = 0
  let quote = null
  let index = start
  while (index < src.length) {
    const char = src[index]
    if (quote) {
      if (char === '\\') {
        index += 2
        continue
      }
      if (char === quote) quote = null
      index++
      continue
    }
    if (char === '/' && src[index + 1] === '/') {
      const newline = src.indexOf('\n', index)
      index = newline === -1 ? src.length : newline
      continue
    }
    if (char === '/' && src[index + 1] === '*') {
      const end = src.indexOf('*/', index + 2)
      index = end === -1 ? src.length : end + 2
      continue
    }
    if (char === "'" || char === '"' || char === '`') {
      quote = char
      index++
      continue
    }
    if (char === open) depth++
    else if (char === close && --depth === 0) return index
    index++
  }
  return -1
}

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(VIEW)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const start = match.index
  const parameterEnd = matchBracket(VIEW, VIEW.indexOf('(', start), '(', ')')
  const bodyStart = VIEW.indexOf('{', parameterEnd)
  const bodyEnd = matchBracket(VIEW, bodyStart, '{', '}')
  assert.ok(parameterEnd !== -1 && bodyStart !== -1 && bodyEnd !== -1,
    `${name} 的函数体没有配平`)
  return VIEW.slice(start, bodyEnd + 1)
}

const FUNCTIONS = [
  'currentContext',
  'sameContext',
  'samePlanContext',
  'payload',
  'clearPlan',
  'loadCheck',
  'loadPlan',
  'preview',
  'apply',
].map(grabFn).join('\n')

function deferred() {
  let resolve
  const promise = new Promise((done) => { resolve = done })
  return { promise, resolve }
}

function harness(over = {}) {
  const checkGuard = useLatestLoad('voucher/organize-check-test')
  const previewGuard = useLatestLoad('voucher/organize-preview-test')
  const store = { bookId: 1, periodId: 11 }
  const check = { value: { __state: 'ok', time_out_of_order: [] } }
  const checkFailed = { value: false }
  const strategy = { value: 'SORT_DATE' }
  const renumBlocked = {
    get value() {
      return checkFailed.value
        || check.value?.__state !== 'ok'
        || (check.value?.time_out_of_order || []).length > 0
    },
  }
  const said = { success: [], warning: [], error: [] }
  const deps = {
    store,
    check,
    checkFailed,
    strategy,
    renumBlocked,
    loading: previewGuard.loading,
    applying: { value: false },
    plan: { value: null },
    planContext: { value: null },
    runCheck: checkGuard.run,
    isCheckStale: checkGuard.isStale,
    invalidateCheck: checkGuard.invalidate,
    runPreview: previewGuard.run,
    isPreviewStale: previewGuard.isStale,
    invalidatePreview: previewGuard.invalidate,
    voucherApi: {
      voucherPeriodCheck: async () => ({ time_out_of_order: [] }),
      organizePreview: async () => ({ total_changed: 0, total_gaps: 0 }),
      organize: async () => ({ total_changed: 0 }),
    },
    ElMessageBox: { confirm: async () => true },
    ElMessage: {
      success: (text) => said.success.push(text),
      warning: (text) => said.warning.push(text),
      error: (text) => said.error.push(text),
    },
    ...over,
  }
  const page = new Function('deps', `
    const {
      store, check, checkFailed, strategy, renumBlocked, loading, applying,
      plan, planContext, runCheck, isCheckStale, invalidateCheck,
      runPreview, isPreviewStale, invalidatePreview, voucherApi,
      ElMessageBox, ElMessage,
    } = deps
    let alive = true
    ${FUNCTIONS}
    return {
      currentContext, sameContext, samePlanContext, payload, clearPlan,
      loadCheck, loadPlan, preview, apply,
      unmount() { alive = false },
    }
  `)(deps)
  return { ...deps, ...page, said }
}

test('体检响应并发时，旧账套结果不能覆盖当前账套', async () => {
  assert.match(VIEW, /useLatestLoad\('voucher\/organize-check'\)/)
  assert.match(grabFn('loadCheck'), /await runCheck\(/)
  assert.match(grabFn('loadCheck'), /if \(isCheckStale\(result\) \|\| !sameContext\(context\)\) return/)

  const oldReply = deferred()
  const newReply = deferred()
  const page = harness({
    voucherApi: {
      voucherPeriodCheck: (bookId) => bookId === 1 ? oldReply.promise : newReply.promise,
      organizePreview: async () => ({}),
      organize: async () => ({}),
    },
  })

  const oldRun = page.loadCheck()
  page.store.bookId = 2
  const newRun = page.loadCheck()
  newReply.resolve({ time_out_of_order: [], scope: '新账套' })
  await newRun
  oldReply.resolve({ time_out_of_order: [{ voucher_no: 1 }], scope: '旧账套' })
  await oldRun

  assert.equal(page.check.value.scope, '新账套')
  assert.deepEqual(page.check.value.time_out_of_order, [])
  assert.equal(page.checkFailed.value, false)
})

test('方案预览先发后回时，旧期间方案不能覆盖当前期间', async () => {
  assert.match(VIEW, /useLatestLoad\('voucher\/organize-preview'\)/)
  assert.match(grabFn('loadPlan'), /await runPreview\(/)
  assert.match(grabFn('loadPlan'), /if \(isPreviewStale\(next\) \|\| !samePlanContext\(context\)\) return false/)

  const oldReply = deferred()
  const newReply = deferred()
  const page = harness({
    voucherApi: {
      voucherPeriodCheck: async () => ({ time_out_of_order: [] }),
      organizePreview: (_bookId, body) =>
        body.period_id === 11 ? oldReply.promise : newReply.promise,
      organize: async () => ({}),
    },
  })

  const oldRun = page.preview()
  page.store.periodId = 12
  const newRun = page.preview()
  newReply.resolve({ periods: [{ period: '2026-02' }], total_changed: 2, total_gaps: 0 })
  await newRun
  oldReply.resolve({ periods: [{ period: '2026-01' }], total_changed: 9, total_gaps: 0 })
  await oldRun

  assert.equal(page.plan.value.periods[0].period, '2026-02')
  assert.deepEqual(page.planContext.value, {
    bookId: 1,
    periodId: 12,
    strategy: 'SORT_DATE',
  })
})

test('切换整理策略会作废旧方案，旧预览返回后也不能重新露出确认按钮', async () => {
  assert.match(VIEW, /watch\(strategy, clearPlan\)/)

  const reply = deferred()
  const page = harness({
    voucherApi: {
      voucherPeriodCheck: async () => ({ time_out_of_order: [] }),
      organizePreview: () => reply.promise,
      organize: async () => ({}),
    },
  })

  const request = page.preview()
  assert.equal(page.loading.value, true)
  page.strategy.value = 'RENUM'
  page.clearPlan()
  assert.equal(page.loading.value, false, '换策略作废旧预览后仍卡在加载状态')
  reply.resolve({ total_changed: 3, total_gaps: 0 })
  await request

  assert.equal(page.plan.value, null)
  assert.equal(page.planContext.value, null)
})

test('确认框打开期间换账套，确认后不执行旧方案', async () => {
  const confirm = deferred()
  let organizeCalls = 0
  const page = harness({
    plan: { value: { total_changed: 2 } },
    planContext: { value: { bookId: 1, periodId: 11, strategy: 'SORT_DATE' } },
    voucherApi: {
      voucherPeriodCheck: async () => ({ time_out_of_order: [] }),
      organizePreview: async () => ({}),
      organize: async () => {
        organizeCalls++
        return { total_changed: 2 }
      },
    },
    ElMessageBox: { confirm: () => confirm.promise },
  })

  const request = page.apply()
  page.store.bookId = 2
  confirm.resolve(true)
  await request

  assert.equal(organizeCalls, 0)
  assert.equal(page.plan.value, null)
  assert.equal(page.planContext.value, null)
  assert.equal(page.applying.value, false)
})

test('确认框打开时再次点确认执行，不重复弹窗也不重复整理', async () => {
  const confirm = deferred()
  let confirmCalls = 0
  let organizeCalls = 0
  const page = harness({
    plan: { value: { total_changed: 2 } },
    planContext: { value: { bookId: 1, periodId: 11, strategy: 'SORT_DATE' } },
    voucherApi: {
      voucherPeriodCheck: async () => ({ time_out_of_order: [] }),
      organizePreview: async () => ({ total_changed: 0, total_gaps: 0 }),
      organize: async () => {
        organizeCalls++
        return { total_changed: 2 }
      },
    },
    ElMessageBox: {
      confirm: () => {
        confirmCalls++
        return confirm.promise
      },
    },
  })

  const first = page.apply()
  const second = page.apply()
  assert.equal(confirmCalls, 1)
  assert.equal(page.applying.value, true)

  confirm.resolve(true)
  await Promise.all([first, second])
  assert.equal(organizeCalls, 1)
  assert.equal(page.applying.value, false)
})

test('整理请求在途换账套，仍向发起账套落库且不刷新新账套方案', async () => {
  const started = deferred()
  const reply = deferred()
  const organizeCalls = []
  let previewCalls = 0
  const page = harness({
    plan: { value: { total_changed: 2 } },
    planContext: { value: { bookId: 1, periodId: 11, strategy: 'SORT_DATE' } },
    voucherApi: {
      voucherPeriodCheck: async () => ({ time_out_of_order: [] }),
      organizePreview: async () => {
        previewCalls++
        return { total_changed: 0, total_gaps: 0 }
      },
      organize: (bookId, body) => {
        organizeCalls.push({ bookId, body })
        started.resolve()
        return reply.promise
      },
    },
  })

  const request = page.apply()
  await started.promise
  page.store.bookId = 2
  reply.resolve({ total_changed: 2 })
  await request

  assert.deepEqual(organizeCalls, [{
    bookId: 1,
    body: { period_id: 11, strategy: 'SORT_DATE' },
  }])
  assert.equal(previewCalls, 0)
  assert.equal(page.plan.value, null)
  assert.equal(page.planContext.value, null)
  assert.equal(page.said.success.length, 1)
})

test('整理落库后方案刷新失败，不恢复旧方案为可提交状态', async () => {
  const organizeCalls = []
  const page = harness({
    plan: { value: { total_changed: 2 } },
    planContext: { value: { bookId: 1, periodId: 11, strategy: 'SORT_DATE' } },
    voucherApi: {
      voucherPeriodCheck: async () => ({ time_out_of_order: [] }),
      organizePreview: async () => { throw new Error('refresh failed') },
      organize: async (bookId, body) => {
        organizeCalls.push({ bookId, body })
        return { total_changed: 2 }
      },
    },
  })

  await page.apply()

  assert.deepEqual(organizeCalls, [{
    bookId: 1,
    body: { period_id: 11, strategy: 'SORT_DATE' },
  }])
  assert.equal(page.plan.value, null)
  assert.equal(page.planContext.value, null)
  assert.equal(page.applying.value, false)
  assert.equal(page.said.success.length, 1)
  assert.equal(page.said.warning.length, 1)
  assert.match(page.said.warning[0], /已整理 2 张凭证，但最新方案刷新失败/)
})

test('确认框打开期间离页，不再执行整理', async () => {
  const confirm = deferred()
  let organizeCalls = 0
  const page = harness({
    plan: { value: { total_changed: 2 } },
    planContext: { value: { bookId: 1, periodId: 11, strategy: 'SORT_DATE' } },
    voucherApi: {
      voucherPeriodCheck: async () => ({ time_out_of_order: [] }),
      organizePreview: async () => ({ total_changed: 0, total_gaps: 0 }),
      organize: async () => {
        organizeCalls++
        return { total_changed: 2 }
      },
    },
    ElMessageBox: { confirm: () => confirm.promise },
  })

  const request = page.apply()
  page.unmount()
  confirm.resolve(true)
  await request

  assert.equal(organizeCalls, 0)
  assert.equal(page.plan.value.total_changed, 2)
  assert.equal(page.said.success.length, 0)
  assert.equal(page.applying.value, false)
})

test('整理请求在途离页，不提示也不刷新旧方案', async () => {
  const started = deferred()
  const reply = deferred()
  let previewCalls = 0
  const page = harness({
    plan: { value: { total_changed: 2 } },
    planContext: { value: { bookId: 1, periodId: 11, strategy: 'SORT_DATE' } },
    voucherApi: {
      voucherPeriodCheck: async () => ({ time_out_of_order: [] }),
      organizePreview: async () => {
        previewCalls++
        return { total_changed: 0, total_gaps: 0 }
      },
      organize: () => {
        started.resolve()
        return reply.promise
      },
    },
  })

  const request = page.apply()
  await started.promise
  page.unmount()
  reply.resolve({ total_changed: 2 })
  await request

  assert.equal(previewCalls, 0)
  assert.equal(page.plan.value.total_changed, 2)
  assert.equal(page.said.success.length, 0)
  assert.equal(page.said.warning.length, 0)
  assert.equal(page.applying.value, false)
})

test('体检请求在途离页，不回填旧页状态', async () => {
  const reply = deferred()
  const initial = { __state: 'ok', time_out_of_order: [] }
  const page = harness({
    check: { value: initial },
    voucherApi: {
      voucherPeriodCheck: () => reply.promise,
      organizePreview: async () => ({}),
      organize: async () => ({}),
    },
  })

  const loading = page.loadCheck()
  const beforeUnmount = page.check.value
  page.unmount()
  reply.resolve({ time_out_of_order: [], scope: '离页后返回' })
  await loading

  assert.equal(page.check.value, beforeUnmount)
  assert.equal(page.checkFailed.value, false)
})

test('方案预览请求在途离页，不落旧方案也不提示', async () => {
  const reply = deferred()
  let previewCalls = 0
  const page = harness({
    voucherApi: {
      voucherPeriodCheck: async () => ({ time_out_of_order: [] }),
      organizePreview: () => {
        previewCalls++
        return reply.promise
      },
      organize: async () => ({}),
    },
  })

  const running = page.preview()
  page.unmount()
  reply.resolve({ total_changed: 3, total_gaps: 0 })
  await running

  assert.equal(previewCalls, 1)
  assert.equal(page.plan.value, null)
  assert.equal(page.planContext.value, null)
  assert.equal(page.said.success.length, 0)
  assert.equal(page.said.warning.length, 0)
})

test('整理凭证页卸载时关闭存活标记', () => {
  assert.match(VIEW, /onBeforeUnmount\(\(\) => \{\s*alive = false\s*\}\)/)
})
