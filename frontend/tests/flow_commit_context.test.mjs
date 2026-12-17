/**
 * 流水对账「生成流水凭证」的提交上下文与重复提交窗口。
 *
 * 生成接口成功后，如果页面刷新慢或失败，旧的可制证清单不能继续提供提交按钮；
 * 请求在途时切换账套或对账单，旧结果也不能刷新到当前页面。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import test from 'node:test'

const VIEW = fs.readFileSync(
  new URL('../src/views/bank/FlowReconciliation.vue', import.meta.url), 'utf8')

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

const COMMIT_SRC = grabFn('doCommit')

function deferred() {
  let resolve
  const promise = new Promise((done) => { resolve = done })
  return { promise, resolve }
}

function harness(over = {}) {
  const calls = { commit: [], rows: 0, all: 0 }
  const said = { success: [], warning: [], error: [] }
  const deps = {
    store: { bookId: 1 },
    activeStatementId: { value: 10 },
    committing: { value: false },
    statementBusy: { value: false },
    plan: { value: { candidate_count: 2 } },
    api: {
      commitVouchers: async (bookId, statementId) => {
        calls.commit.push({ bookId, statementId })
        return { created_count: 2, failures: [] }
      },
    },
    loadRows: async () => { calls.rows++ },
    loadAll: async () => { calls.all++ },
    ElMessage: {
      success: (text) => said.success.push(text),
      warning: (text) => said.warning.push(text),
      error: (text) => said.error.push(text),
    },
    ...over,
  }
  const doCommit = new Function('deps', `
    const {
      store, activeStatementId, committing, statementBusy, plan, api,
      loadRows, loadAll, ElMessage,
    } = deps
    let alive = true
    ${COMMIT_SRC}
    return {
      doCommit,
      unmount() { alive = false },
    }
  `)(deps)
  return { ...deps, ...doCommit, calls, said }
}

test('连续点击生成按钮只发一次提交', async () => {
  const reply = deferred()
  const calls = []
  const page = harness({
    api: {
      commitVouchers: (bookId, statementId) => {
        calls.push({ bookId, statementId })
        return reply.promise
      },
    },
  })

  const first = page.doCommit()
  const second = page.doCommit()
  assert.equal(page.committing.value, true)
  assert.equal(calls.length, 1)

  reply.resolve({ created_count: 2, failures: [] })
  await Promise.all([first, second])
  assert.equal(calls.length, 1)
  assert.equal(page.committing.value, false)
  assert.equal(page.plan.value, null)
})

test('生成请求在途换账套或对账单，成功后不刷新当前页面', async () => {
  const started = deferred()
  const reply = deferred()
  const calls = []
  const page = harness({
    api: {
      commitVouchers: (bookId, statementId) => {
        calls.push({ bookId, statementId })
        started.resolve()
        return reply.promise
      },
    },
  })

  const request = page.doCommit()
  await started.promise
  page.store.bookId = 2
  page.activeStatementId.value = 20
  const newPlan = { candidate_count: 1 }
  page.plan.value = newPlan
  reply.resolve({ created_count: 2, failures: [] })
  await request

  assert.deepEqual(calls, [{ bookId: 1, statementId: 10 }])
  assert.equal(page.calls.rows, 0)
  assert.equal(page.calls.all, 0)
  assert.equal(page.plan.value, newPlan)
  assert.equal(page.committing.value, false)
})

test('生成请求在途离页，不提示也不刷新旧页面', async () => {
  const started = deferred()
  const reply = deferred()
  const calls = []
  const page = harness({
    api: {
      commitVouchers: (bookId, statementId) => {
        calls.push({ bookId, statementId })
        started.resolve()
        return reply.promise
      },
    },
  })

  const request = page.doCommit()
  await started.promise
  page.unmount()
  reply.resolve({ created_count: 2, failures: [] })
  await request

  assert.deepEqual(calls, [{ bookId: 1, statementId: 10 }])
  assert.equal(page.calls.rows, 0)
  assert.equal(page.calls.all, 0)
  assert.equal(page.plan.value.candidate_count, 2)
  assert.equal(page.said.success.length, 0)
  assert.equal(page.said.warning.length, 0)
  assert.equal(page.said.error.length, 0)
  assert.equal(page.committing.value, false)
})

test('服务端已生成但页面刷新失败，先撤掉旧计划并单独提示刷新', async () => {
  const page = harness({
    loadRows: async () => {
      page.calls.rows++
      throw new Error('refresh failed')
    },
  })

  await page.doCommit()

  assert.equal(page.plan.value, null)
  assert.equal(page.said.success.length, 1)
  assert.equal(page.said.warning.length, 1)
  assert.match(page.said.warning[0], /凭证已生成，但页面刷新失败/)
  assert.deepEqual(page.said.error, [])
  assert.equal(page.committing.value, false)
})

test('生成请求本身失败时保留当前计划并允许重试', async () => {
  const page = harness({
    api: {
      commitVouchers: async () => {
        throw { response: { data: { detail: '生成失败' } } }
      },
    },
  })

  await page.doCommit()

  assert.equal(page.plan.value.candidate_count, 2)
  assert.deepEqual(page.said.error, ['生成失败'])
  assert.equal(page.calls.rows, 0)
  assert.equal(page.calls.all, 0)
  assert.equal(page.committing.value, false)
})

test('人工改行或保存对方科目仍在途时不开始生成', async () => {
  const page = harness()
  page.statementBusy.value = true

  await page.doCommit()

  assert.equal(page.calls.commit.length, 0)
  assert.equal(page.committing.value, false)
  assert.equal(page.plan.value.candidate_count, 2)
})

test('生成入口在整份对账单写入期间禁用', () => {
  assert.match(
    VIEW,
    /:disabled="!store\.canWrite \|\| !canCommit\(plan\) \|\| statementBusy"[\s\S]*?@click="doCommit"/,
  )
})
