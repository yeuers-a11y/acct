import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/LoginView.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(PAGE)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const start = match.index
  const open = PAGE.indexOf('{', PAGE.indexOf('(', start))
  let depth = 0
  let quote = null
  for (let index = open; index < PAGE.length; index++) {
    const char = PAGE[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue }
    if (char === '{') depth++
    else if (char === '}' && --depth === 0) return PAGE.slice(start, index + 1)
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

function makeHarness(handlers = {}) {
  const busy = { value: false }
  const polling = { value: false }
  const resending = { value: false }
  const username = { value: 'admin' }
  const password = { value: 'secret' }
  const tab = { value: 'login' }
  const reg = { username: '', password: '', confirm: '' }
  const messages = []
  const navigations = []
  const calls = { login: 0, poll: 0, resend: 0, register: 0 }
  const store = {
    login() {
      calls.login++
      return (handlers.login || (async () => ({})))()
    },
    pollMfa() {
      calls.poll++
      return (handlers.poll || (async () => ({ status: 'PENDING' })))()
    },
    resendMfa() {
      calls.resend++
      return (handlers.resend || (async () => ({ ok: true })))()
    },
  }
  const factory = new Function('deps', `
    let alive = true
    const {
      busy, polling, resending, username, password, tab, reg,
      store, authApi, router, ElMessage, afterLoginPath, err,
      PHONE_RE, PASSWORD_MIN,
    } = deps
    ${['submitLogin', 'submitPoll', 'submitResend', 'submitRegister'].map(grabFn).join('\n')}
    return {
      submitLogin,
      submitPoll,
      submitResend,
      submitRegister,
      unmount() { alive = false },
    }
  `)({
    busy,
    polling,
    resending,
    username,
    password,
    tab,
    reg,
    store,
    authApi: {
      register() {
        calls.register++
        return (handlers.register || (async () => ({})))()
      },
    },
    router: { push(path) { navigations.push(path) } },
    ElMessage: {
      warning: (text) => messages.push(['warning', text]),
      error: (text) => messages.push(['error', text]),
      success: (text) => messages.push(['success', text]),
      info: (text) => messages.push(['info', text]),
    },
    afterLoginPath: () => '/books/1',
    err: (error, fallback) => error?.response?.data?.detail || fallback,
    PHONE_RE: /^1[3-9]\d{9}$/,
    PASSWORD_MIN: 6,
  })
  return {
    ...factory,
    busy,
    polling,
    resending,
    username,
    password,
    tab,
    reg,
    messages,
    navigations,
    calls,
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

console.log('== 登录页卸载：迟到回执不再跳转、提示或改表单 ==')

await test('登录成功晚回：不再把已离开的页面跳去工作台', async () => {
  const gate = deferred()
  const page = makeHarness({ login: () => gate.promise })
  const running = page.submitLogin()
  page.unmount()
  gate.resolve({})
  await running
  assert.equal(page.navigations.length, 0)
  assert.equal(page.messages.length, 0)
})

await test('登录失败晚回：不再给旧页面弹错误', async () => {
  const gate = deferred()
  const page = makeHarness({ login: () => gate.promise })
  const running = page.submitLogin()
  page.unmount()
  gate.reject(new Error('登录失败'))
  await running
  assert.equal(page.messages.length, 0)
})

await test('MFA 验证成功晚回：不再提示或跳转', async () => {
  const gate = deferred()
  const page = makeHarness({ poll: () => gate.promise })
  const running = page.submitPoll()
  page.unmount()
  gate.resolve({ status: 'VERIFIED' })
  await running
  assert.equal(page.messages.length, 0)
  assert.equal(page.navigations.length, 0)
})

await test('重发成功晚回：不再给旧页面弹提示', async () => {
  const gate = deferred()
  const page = makeHarness({ resend: () => gate.promise })
  const running = page.submitResend()
  page.unmount()
  gate.resolve({ ok: true })
  await running
  assert.equal(page.messages.length, 0)
})

await test('注册成功晚回：不再提示、清表单或切回登录页', async () => {
  const gate = deferred()
  const page = makeHarness({ register: () => gate.promise })
  page.tab.value = 'register'
  Object.assign(page.reg, {
    username: '13800138000',
    password: '123456',
    confirm: '123456',
  })
  const running = page.submitRegister()
  page.unmount()
  gate.resolve({})
  await running
  assert.equal(page.messages.length, 0)
  assert.equal(page.tab.value, 'register')
  assert.equal(page.reg.username, '13800138000')
})

await test('公开配置晚回：不再改写已卸载页面的注册开关', () => {
  const fetchConfig = PAGE.match(/onMounted\(async \(\) => \{[\s\S]*?\n\}\)/)
  assert.ok(fetchConfig, '找不到读取公开配置的 onMounted')
  assert.match(fetchConfig[0], /await authApi\.publicConfig\(\)[\s\S]*?if \(!alive\) return/)
})

await test('计时器与卸载钩子：停止心跳并阻断排队回调', () => {
  assert.match(PAGE, /setInterval\(\(\) => \{\s*if \(!alive\) return\s+now\.value = Date\.now\(\)/)
  const unmount = PAGE.match(/onUnmounted\(\(\) => \{[\s\S]*?\n\}\)/)
  assert.ok(unmount, '找不到登录页的卸载钩子')
  assert.match(unmount[0], /alive = false/)
  assert.match(unmount[0], /clearInterval\(ticker\)/)
})

console.log(`OK  login_view_unmount_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
