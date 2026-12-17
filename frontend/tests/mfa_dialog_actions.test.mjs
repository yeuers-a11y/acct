/**
 * 邮箱二次验证弹窗的发送、轮询与重发互斥。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const DIALOG = fs.readFileSync(
  new URL('../src/components/MfaReauthDialog.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(DIALOG)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const open = DIALOG.indexOf('{', DIALOG.indexOf('(', match.index))
  let depth = 0
  let quote = null
  for (let index = open; index < DIALOG.length; index++) {
    const char = DIALOG[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') {
      quote = char
      continue
    }
    if (char === '{') depth++
    if (char === '}' && --depth === 0) return DIALOG.slice(match.index, index + 1)
  }
  throw new Error(`${name} 的函数体没配平`)
}

function deferred() {
  let resolve
  let reject
  const promise = new Promise((done, fail) => {
    resolve = done
    reject = fail
  })
  return { promise, resolve, reject }
}

function ref(value) {
  return { value }
}

function makeHarness(handlers = {}) {
  const calls = { starts: 0, polls: 0, resends: 0, finished: 0 }
  const messages = []
  const state = {
    busy: ref(false),
    polling: ref(false),
    resending: ref(false),
    visible: ref(true),
    localError: ref(''),
  }
  const store = {
    startMfaReauth() {
      calls.starts++
      return (handlers.start || (async () => ({})))()
    },
    pollMfaReauth() {
      calls.polls++
      return (handlers.poll || (async () => ({ status: 'PENDING' })))()
    },
    resendMfaReauth() {
      calls.resends++
      return (handlers.resend || (async () => ({ ok: true })))()
    },
    finishMfaReauth() {
      calls.finished++
      return true
    },
  }
  const functions = new Function('deps', `
    let alive = true
    const {
      busy, polling, resending, visible, localError,
      store, ElMessage, pickErrorText,
    } = deps
    ${['send', 'poll', 'resend'].map(grabFn).join('\n')}
    return {
      send,
      poll,
      resend,
      unmount() { alive = false },
    }
  `)({
    ...state,
    store,
    ElMessage: {
      success: (message) => messages.push(['success', message]),
      warning: (message) => messages.push(['warning', message]),
    },
    pickErrorText: (error, fallback) => error?.message || fallback,
  })
  return { ...functions, ...state, calls, messages }
}

let pass = 0
let fail = 0
async function test(name, fn) {
  try {
    await fn()
    console.log(`  OK   ${name}`)
    pass++
  } catch (error) {
    console.log(`  FAIL ${name}\n       ${String(error.message).split('\n')[0]}`)
    fail++
  }
}

await test('发送邮件在途再次触发只发一趟，完成后释放入口锁', async () => {
  const gate = deferred()
  const page = makeHarness({ start: () => gate.promise })

  const first = page.send()
  await page.send()
  assert.equal(page.calls.starts, 1)
  assert.equal(page.busy.value, true)

  gate.resolve({})
  await first
  assert.equal(page.busy.value, false)

  await page.send()
  assert.equal(page.calls.starts, 2)
})

await test('发送失败后释放锁并允许重试', async () => {
  let attempt = 0
  const page = makeHarness({
    start: async () => {
      if (attempt++ === 0) throw new Error('发送失败')
      return {}
    },
  })

  await page.send()
  assert.equal(page.busy.value, false)
  assert.match(page.localError.value, /发送失败/)

  await page.send()
  assert.equal(page.calls.starts, 2)
})

await test('重发邮件在途再次触发只发一趟，完成后释放入口锁', async () => {
  const gate = deferred()
  const page = makeHarness({ resend: () => gate.promise })

  const first = page.resend()
  await page.resend()
  assert.equal(page.calls.resends, 1)
  assert.equal(page.resending.value, true)

  gate.resolve({ ok: true })
  await first
  assert.equal(page.resending.value, false)
})

await test('轮询与重发互斥，不会拿新旧挑战同时请求', async () => {
  const page = makeHarness()

  page.polling.value = true
  await page.resend()
  assert.equal(page.calls.resends, 0)

  page.polling.value = false
  page.resending.value = true
  await page.poll(true)
  assert.equal(page.calls.polls, 0)
})

await test('重发期间按钮与轮询同步禁用，取消入口仍保持可用', () => {
  const poll = (DIALOG.match(/<el-button v-else type="primary"[\s\S]*?<\/el-button>/) || [''])[0]
  assert.match(poll, /:disabled="polling \|\| resending"/)
  const resend = (DIALOG.match(/<el-button\s+v-if="phase !== 'idle'"[\s\S]*?<\/el-button>/) || [''])[0]
  assert.match(resend, /:disabled="resendWait > 0 \|\| polling \|\| resending"/)
  assert.match(DIALOG, /<el-button :disabled="busy" @click="cancel">取消该操作<\/el-button>/)
})

console.log('')
console.log('== 离页后的发送、轮询与重发 ==')

await test('发送请求在途离页：晚到失败不再回填旧窗口错误', async () => {
  const gate = deferred()
  const page = makeHarness({ start: () => gate.promise })
  const running = page.send()
  page.unmount()
  gate.reject(new Error('晚到失败'))
  await running
  assert.equal(page.localError.value, '')
})

await test('轮询在途离页：晚到成功不再裁决旧流程或提示', async () => {
  const gate = deferred()
  const page = makeHarness({ poll: () => gate.promise })
  const running = page.poll(false)
  page.unmount()
  gate.resolve({ status: 'VERIFIED' })
  await running
  assert.equal(page.calls.finished, 0, '离页后仍替旧弹窗裁决了流程')
  assert.equal(page.visible.value, true, '离页后仍改写了旧弹窗状态')
  assert.equal(page.messages.length, 0, '离页后仍弹出了验证成功')
})

await test('轮询在途离页：晚到失败不再写旧窗口错误', async () => {
  const gate = deferred()
  const page = makeHarness({ poll: () => gate.promise })
  const running = page.poll(true)
  page.unmount()
  gate.reject(new Error('网络失败'))
  await running
  assert.equal(page.localError.value, '')
})

await test('重发请求在途离页：晚到失败不再写旧窗口错误', async () => {
  const gate = deferred()
  const page = makeHarness({ resend: () => gate.promise })
  const running = page.resend()
  page.unmount()
  gate.reject(new Error('重发失败'))
  await running
  assert.equal(page.localError.value, '')
})

await test('卸载钩子标记失活并停掉倒计时', () => {
  const unmount = DIALOG.match(/onUnmounted\(\(\) => \{[\s\S]*?\n\}\)/)
  assert.ok(unmount, 'onUnmounted 里没有本弹窗的生命周期处理')
  assert.match(unmount[0], /alive = false/)
  assert.match(unmount[0], /stopTimer\(\)/)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  mfa_dialog_actions: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
