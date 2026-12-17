import assert from 'node:assert/strict'
import fs from 'node:fs'

const VIEW = fs.readFileSync(
  new URL('../src/views/McpReviewView.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(VIEW)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const start = match.index
  let depth = 0
  let quote = null
  let cursor = VIEW.indexOf('(', start)
  for (; cursor < VIEW.length; cursor++) {
    const char = VIEW[cursor]
    if (quote) {
      if (char === '\\') { cursor++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue }
    if (char === '(') depth++
    else if (char === ')' && --depth === 0) break
  }
  const bodyStart = VIEW.indexOf('{', cursor)
  depth = 0
  quote = null
  for (let index = bodyStart; index < VIEW.length; index++) {
    const char = VIEW[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue }
    if (char === '{') depth++
    else if (char === '}' && --depth === 0) return VIEW.slice(start, index + 1)
  }
  throw new Error(`${name} 的函数体没配平`)
}

function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function harness({ messageResult = () => new Promise(() => {}) } = {}) {
  const busy = { value: false }
  const verifying = { value: false }
  const rejecting = { value: false }
  const requiresPassword = { value: true }
  const password = { value: 'pw' }
  const confirmVisible = { value: true }
  const confirmError = { value: '' }
  const passwordInputRef = { value: { focus() {} } }
  const accounting = { value: false }
  const terminal = { value: false }
  const canConfirm = { value: true }
  const route = { fullPath: '/mcp-review/abcdefgh?book_id=12' }
  const messages = []
  const calls = { confirm: 0, reject: 0 }
  let resolveConfirm
  const confirmGate = new Promise((resolve) => {
    resolveConfirm = resolve
  })
  let resolveReject
  const rejectGate = new Promise((resolve) => {
    resolveReject = resolve
  })
  const factory = new Function('deps', `
    let alive = true
    const busy = deps.busy
    const verifying = deps.verifying
    const rejecting = deps.rejecting
    const requiresPassword = deps.requiresPassword
    const password = deps.password
    const confirmVisible = deps.confirmVisible
    const confirmError = deps.confirmError
    const passwordInputRef = deps.passwordInputRef
    const accounting = deps.accounting
    const terminal = deps.terminal
    const canConfirm = deps.canConfirm
    const route = deps.route
    const ElMessage = deps.ElMessage
    const ElMessageBox = deps.ElMessageBox
    const confirm = deps.confirm
    const reject = deps.reject
    const nextTick = deps.nextTick
    ${grabFn('doConfirm')}
    ${grabFn('askReject')}
    return {
      doConfirm,
      askReject,
      unmount() { alive = false },
    }
  `)
  const fns = factory({
    busy,
    verifying,
    rejecting,
    requiresPassword,
    password,
    confirmVisible,
    confirmError,
    passwordInputRef,
    accounting,
    terminal,
    canConfirm,
    route,
    nextTick: (fn) => { void fn() },
    ElMessage: {
      success: (message) => messages.push(['success', message]),
      warning: (message) => messages.push(['warning', message]),
    },
    ElMessageBox: {
      confirm: () => messageResult(),
    },
    confirm: () => {
      calls.confirm += 1
      return confirmGate
    },
    reject: () => {
      calls.reject += 1
      return rejectGate
    },
  })
  return {
    ...fns,
    busy,
    verifying,
    rejecting,
    requiresPassword,
    password,
    confirmVisible,
    confirmError,
    route,
    messages,
    calls,
    resolveConfirm,
    resolveReject,
  }
}

let pass = 0
let fail = 0
async function test(name, fn) {
  try {
    await fn()
    console.log('  OK   ' + name)
    pass++
  } catch (error) {
    console.log('  FAIL ' + name + '\n       ' + String(error.message).split('\n')[0])
    fail++
  }
}

console.log('== 审核页卸载：迟到回执不再提示或改状态 ==')

await test('确认在途离页：成功回执不再关弹窗或提示', async () => {
  const page = harness()
  page.requiresPassword.value = false
  const running = page.doConfirm()
  assert.equal(page.calls.confirm, 1)
  page.unmount()
  page.resolveConfirm({ ok: true })
  await running
  assert.equal(page.messages.length, 0, '离页后仍弹出了执行结果')
  assert.equal(page.confirmVisible.value, true, '离页后仍改写了旧弹窗状态')
})

await test('确认在途离页：失败回执不再写旧表单错误', async () => {
  const page = harness()
  page.requiresPassword.value = false
  const running = page.doConfirm()
  page.unmount()
  page.resolveConfirm({
    ok: false,
    reason: 'rejected',
    error: { response: { data: { detail: '当前密码不对' } } },
  })
  await running
  assert.equal(page.confirmError.value, '')
  assert.equal(page.messages.length, 0)
})

await test('离页后驳回确认框才返回：不再发驳回请求', async () => {
  const question = deferred()
  const page = harness({
    messageResult: () => question.promise,
  })
  const running = page.askReject()
  page.unmount()
  question.resolve()
  page.resolveReject({ ok: true })
  await running
  assert.equal(page.calls.reject, 0, '离页后仍发出了驳回请求')
  assert.equal(page.messages.length, 0)
})

await test('驳回在途离页：成功回执不再提示或清旧忙碌态', async () => {
  const question = deferred()
  const page = harness({
    messageResult: () => question.promise,
  })
  const running = page.askReject()
  question.resolve()
  await Promise.resolve()
  assert.equal(page.calls.reject, 1)
  page.unmount()
  page.resolveReject({ ok: true })
  await running
  assert.equal(page.messages.length, 0, '离页后仍弹出了驳回成功')
  assert.equal(page.rejecting.value, true, '离页后仍清掉了旧实例的驳回忙碌态')
})

await test('卸载钩子同时停掉组合式函数并标记本页失活', () => {
  const unmount = VIEW.match(/onUnmounted\(\(\) => \{[\s\S]*?\n\}\)/)
  assert.ok(unmount, 'onUnmounted 里没有本页生命周期处理')
  assert.match(unmount[0], /alive = false/)
  assert.match(unmount[0], /dispose\(\)/)
})

console.log(`OK  mcp_review_unmount_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
