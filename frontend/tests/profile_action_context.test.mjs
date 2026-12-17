/**
 * 个人资料页的姓名保存与修改密码上下文。
 *
 * 两个入口都要防止连点重复提交；密码请求提交时固定三项输入。请求在途若已
 * 切换账号/退出，旧响应不得改新会话资料，也不得弹出旧账号的提示、登出或
 * 跳转。离页后姓名只更新共享会话、不改旧页输入或提示；密码仍须清本地会话
 * 并回登录页，但不再弹旧页提醒。保存期间对应表单控件同步禁用，避免响应
 * 覆盖刚输入的新值。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/ProfileView.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(PAGE)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const open = PAGE.indexOf('{', PAGE.indexOf('(', match.index))
  let depth = 0
  let quote = null
  for (let index = open; index < PAGE.length; index++) {
    const char = PAGE[index]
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
    if (char === '}' && --depth === 0) return PAGE.slice(match.index, index + 1)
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

function makeHarness(handlers = {}) {
  const calls = {
    profile: [], password: [], applies: [], alerts: 0,
    logouts: [], pushes: [], successes: [], errors: [],
  }
  const state = {
    profile: { real_name: '旧名' },
    pwd: { current_password: '', new_password: '', confirm: '' },
    savingName: { value: false },
    savingPwd: { value: false },
    store: {
      user: { id: 1, username: 'me', real_name: '旧名' },
      applyProfile(data) {
        calls.applies.push(data)
        this.user = { ...this.user, ...data }
      },
      logout(options) {
        calls.logouts.push(options)
        this.user = null
      },
    },
    authApi: {
      updateProfile(payload) {
        calls.profile.push(payload)
        return (handlers.profile || (async () => payload))(payload)
      },
      changePassword(payload) {
        calls.password.push(payload)
        return (handlers.password || (async () => ({})))(payload)
      },
    },
    ElMessage: {
      success: (text) => calls.successes.push(text),
      error: (text) => calls.errors.push(text),
    },
    ElMessageBox: {
      alert(...args) {
        calls.alerts += 1
        return (handlers.alert || (async () => 'confirm'))(...args)
      },
    },
    router: { push: (target) => calls.pushes.push(target) },
  }
  const functions = new Function('deps', `
    const {
      profile, pwd, savingName, savingPwd, store, authApi, ElMessage,
      ElMessageBox, router,
    } = deps
    let alive = true
    ${['saveName', 'savePassword'].map(grabFn).join('\n')}
    return {
      saveName, savePassword,
      unmount() { alive = false },
    }
  `)(state)
  return { ...state, calls, functions }
}

let pass = 0
let fail = 0
async function test(name, fn) {
  try {
    await fn()
    console.log(`  OK   ${name}`)
    pass++
  } catch (error) {
    console.log(`  FAIL ${name}: ${error.message}`)
    fail++
  }
}

console.log('== 姓名保存 ==')

await test('回车与按钮连点只提交一次，成功后写回服务端姓名', async () => {
  const reply = deferred()
  const page = makeHarness({ profile: () => reply.promise })
  page.profile.real_name = '  新名  '
  const first = page.functions.saveName()
  const second = page.functions.saveName()
  assert.deepEqual(page.calls.profile, [{ real_name: '新名' }])
  assert.equal(page.savingName.value, true)
  reply.resolve({ real_name: '新名' })
  await Promise.all([first, second])

  assert.deepEqual(page.calls.applies, [{ real_name: '新名' }])
  assert.equal(page.profile.real_name, '新名')
  assert.equal(page.savingName.value, false)
  assert.equal(page.calls.successes.includes('姓名已保存'), true)
})

await test('姓名请求晚回时已换账号，不写新会话也不弹旧账号提示', async () => {
  const reply = deferred()
  const page = makeHarness({ profile: () => reply.promise })
  const running = page.functions.saveName()
  page.store.user = { id: 2, username: 'other', real_name: '乙' }
  reply.resolve({ real_name: '新名' })
  await running

  assert.deepEqual(page.calls.applies, [])
  assert.deepEqual(page.calls.successes, [])
  assert.deepEqual(page.calls.errors, [])
  assert.equal(page.savingName.value, false)
})

console.log('== 修改密码 ==')

await test('两次新密码不一致时直接拦住，不进入保存态', async () => {
  const page = makeHarness()
  page.pwd.new_password = '123456'
  page.pwd.confirm = '654321'
  await page.functions.savePassword()
  assert.equal(page.calls.password.length, 0)
  assert.equal(page.savingPwd.value, false)
  assert.match(page.calls.errors.join('\n'), /不一致/)
})

await test('修改密码连点只提交一次，提交内容在点击时固定', async () => {
  const reply = deferred()
  const page = makeHarness({ password: () => reply.promise })
  Object.assign(page.pwd, {
    current_password: 'old-pass', new_password: 'new-pass', confirm: 'new-pass',
  })
  const first = page.functions.savePassword()
  const second = page.functions.savePassword()
  page.pwd.current_password = 'changed'
  page.pwd.new_password = 'changed'
  page.pwd.confirm = 'changed'

  assert.deepEqual(page.calls.password, [{
    current_password: 'old-pass',
    new_password: 'new-pass',
  }])
  assert.equal(page.savingPwd.value, true)
  reply.resolve({})
  await Promise.all([first, second])

  assert.equal(page.calls.alerts, 1)
  assert.deepEqual(page.calls.logouts, [{ remote: false }])
  assert.deepEqual(page.calls.pushes, ['/login'])
  assert.equal(page.savingPwd.value, false)
  assert.deepEqual(page.pwd, {
    current_password: '',
    new_password: '',
    confirm: '',
  })
})

await test('密码请求晚回时已换账号，不弹提示、不登出当前用户', async () => {
  const reply = deferred()
  const page = makeHarness({ password: () => reply.promise })
  Object.assign(page.pwd, {
    current_password: 'old-pass', new_password: 'new-pass', confirm: 'new-pass',
  })
  const running = page.functions.savePassword()
  page.store.user = { id: 2, username: 'other', real_name: '乙' }
  reply.resolve({})
  await running

  assert.equal(page.calls.alerts, 0)
  assert.deepEqual(page.calls.logouts, [])
  assert.deepEqual(page.calls.pushes, [])
  assert.deepEqual(page.calls.errors, [])
  assert.equal(page.savingPwd.value, false)
})

console.log('== 离页后的资料保存 ==')

await test('姓名请求在途离页，只更新共享会话不改旧页输入或提示', async () => {
  const reply = deferred()
  const page = makeHarness({ profile: () => reply.promise })
  page.profile.real_name = '  新名  '
  const running = page.functions.saveName()
  page.profile.real_name = '离页时的页面值'

  page.functions.unmount()
  reply.resolve({ real_name: '新名' })
  await running

  assert.deepEqual(page.calls.applies, [{ real_name: '新名' }])
  assert.equal(page.profile.real_name, '离页时的页面值')
  assert.deepEqual(page.calls.successes, [])
  assert.deepEqual(page.calls.errors, [])
  assert.equal(page.savingName.value, false)
})

await test('姓名请求离页后才失败，不向新页面弹错误提示', async () => {
  const reply = deferred()
  const page = makeHarness({ profile: () => reply.promise })
  page.profile.real_name = '新名'
  const running = page.functions.saveName()

  page.functions.unmount()
  reply.reject(new Error('保存失败'))
  await running

  assert.deepEqual(page.calls.successes, [])
  assert.deepEqual(page.calls.errors, [])
  assert.equal(page.savingName.value, false)
})

await test('修改密码成功时已离页，不弹旧页提醒但仍退出并回登录页', async () => {
  const reply = deferred()
  const page = makeHarness({ password: () => reply.promise })
  Object.assign(page.pwd, {
    current_password: 'old-pass', new_password: 'new-pass', confirm: 'new-pass',
  })
  const running = page.functions.savePassword()

  page.functions.unmount()
  reply.resolve({})
  await running

  assert.equal(page.calls.alerts, 0)
  assert.deepEqual(page.calls.logouts, [{ remote: false }])
  assert.deepEqual(page.calls.pushes, ['/login'])
  assert.deepEqual(page.calls.errors, [])
  assert.equal(page.savingPwd.value, false)
})

await test('修改密码请求离页后才失败，不再弹旧密码错误提示', async () => {
  const reply = deferred()
  const page = makeHarness({ password: () => reply.promise })
  Object.assign(page.pwd, {
    current_password: 'old-pass', new_password: 'new-pass', confirm: 'new-pass',
  })
  const running = page.functions.savePassword()

  page.functions.unmount()
  reply.reject(new Error('修改失败'))
  await running

  assert.equal(page.calls.alerts, 0)
  assert.deepEqual(page.calls.logouts, [])
  assert.deepEqual(page.calls.pushes, [])
  assert.deepEqual(page.calls.errors, [])
  assert.equal(page.savingPwd.value, false)
})

await test('个人资料页卸载时关闭存活标记', () => {
  assert.match(PAGE, /import \{[^}]*onBeforeUnmount[^}]*\} from 'vue'/)
  assert.match(PAGE, /onBeforeUnmount\(\(\) => \{\s*alive = false\s*\}\)/)
})

await test('保存期间对应输入框和按钮同步禁用', () => {
  assert.match(PAGE, /v-model="profile\.real_name"[\s\S]{0,140}:disabled="savingName"/)
  assert.match(PAGE, /:loading="savingName" :disabled="savingName"/)
  assert.equal((PAGE.match(/:disabled="savingPwd"/g) || []).length, 4,
    '三个密码输入框与修改密码按钮都应禁用')
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
