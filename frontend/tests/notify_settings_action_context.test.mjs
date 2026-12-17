/**
 * 邮件通知配置页的保存、测试发送与清除口令上下文。
 *
 * 三类操作共用同一份 SMTP 配置，入口必须互斥；确认或请求在途时不能重复
 * 进入，取消清除口令也要正常返回。保存期间固定表单值与口令，成功后再用
 * 服务端回执回写，并清掉只在内存中流转的口令。离页后晚到的读取、保存、
 * 清除确认和测试发送回包都不能再改旧表单或弹提示。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/system/NotifySettings.vue', import.meta.url), 'utf8')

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
    loads: 0, saves: [], tests: 0, confirms: 0, successes: [], errors: [],
  }
  const state = {
    saving: { value: false },
    testing: { value: false },
    actionBusy: { value: false },
    passwordInput: { value: 'smtp-secret' },
    form: {
      host: 'smtp.example.com', port: 465, username: 'notice@example.com',
      from_address: '', use_ssl: true, use_tls: false, timeout_seconds: 10,
      recipients: 'admin@example.com', recipient_count: 1, enabled: true,
      password_set: true, password_hint: 'cret',
    },
    ElMessage: {
      success: (text) => calls.successes.push(text),
      error: (text) => calls.errors.push(typeof text === 'string' ? text : text?.message),
    },
    ElMessageBox: {
      confirm(...args) {
        calls.confirms += 1
        return (handlers.confirm || (async () => true))(...args)
      },
    },
    api: {
      getNotifyConfig() {
        calls.loads += 1
        return (handlers.load || (async () => ({ ...state.form })))()
      },
      saveNotifyConfig(payload) {
        calls.saves.push(payload)
        return (handlers.save || (async () => ({ ...state.form, ...payload })))(payload)
      },
      testNotify() {
        calls.tests += 1
        return (handlers.test || (async () => ({ recipients: 1 })))()
      },
    },
    errorText: (_error, fallback) => fallback,
  }
  const functions = new Function('deps', `
    const {
      saving, testing, actionBusy, passwordInput, form, ElMessage, ElMessageBox,
      api, errorText,
    } = deps
    let alive = true
    ${['load', 'persistConfig', 'save', 'clearPassword', 'sendTest'].map(grabFn).join('\n')}
    return {
      load, persistConfig, save, clearPassword, sendTest,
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

console.log('== 通知配置写操作 ==')

await test('首次读取持有入口锁，在途时不能保存、测试或清除；失败也会释放', async () => {
  const reply = deferred()
  const page = makeHarness({ load: () => reply.promise })
  const reading = page.functions.load()
  assert.equal(page.actionBusy.value, true)
  assert.equal(await page.functions.save(), false)
  await page.functions.sendTest()
  await page.functions.clearPassword()
  assert.equal(await page.functions.load(), false)
  assert.equal(page.calls.loads, 1)
  assert.equal(page.calls.saves.length, 0)
  assert.equal(page.calls.tests, 0)
  assert.equal(page.calls.confirms, 0)

  reply.resolve({ ...page.form, host: 'smtp.loaded.example.com' })
  assert.equal(await reading, true)
  assert.equal(page.form.host, 'smtp.loaded.example.com')
  assert.equal(page.actionBusy.value, false)

  const failed = makeHarness({
    load: async () => { throw new Error('读取失败') },
  })
  assert.equal(await failed.functions.load(), false)
  assert.equal(failed.actionBusy.value, false)
})

await test('保存连点只提交一次，请求内容固定且成功后清掉口令', async () => {
  const reply = deferred()
  const page = makeHarness({ save: () => reply.promise })
  const first = page.functions.save()
  const second = page.functions.save()
  assert.equal(page.calls.saves.length, 1)
  assert.equal(page.calls.saves[0].password, 'smtp-secret')
  assert.equal(page.calls.saves[0].host, 'smtp.example.com')
  page.form.host = 'changed.example.com'
  page.passwordInput.value = 'changed'
  assert.equal(page.calls.saves[0].host, 'smtp.example.com')

  reply.resolve({
    ...page.form,
    host: 'smtp.example.com',
    password_set: true,
  })
  await Promise.all([first, second])
  assert.equal(page.form.host, 'smtp.example.com')
  assert.equal(page.passwordInput.value, '')
  assert.equal(page.actionBusy.value, false)
  assert.equal(page.saving.value, false)
  assert.equal(page.calls.successes.includes('邮件通知配置已保存'), true)
})

await test('保存在途时测试发送和清除口令都不能穿插', async () => {
  const reply = deferred()
  const page = makeHarness({ save: () => reply.promise })
  const saving = page.functions.save()
  await page.functions.sendTest()
  await page.functions.clearPassword()
  assert.equal(page.calls.tests, 0)
  assert.equal(page.calls.confirms, 0)
  reply.resolve({ ...page.form })
  await saving
})

await test('清除口令确认连点只弹一次，取消后正常返回且不发请求', async () => {
  const answer = deferred()
  const page = makeHarness({ confirm: () => answer.promise })
  const first = page.functions.clearPassword()
  const second = page.functions.clearPassword()
  assert.equal(page.calls.confirms, 1)
  assert.equal(page.actionBusy.value, true)
  answer.reject(new Error('cancel'))
  await Promise.all([first, second])
  assert.equal(page.calls.saves.length, 0)
  assert.equal(page.actionBusy.value, false)

  const okPage = makeHarness({
    confirm: async () => true,
    save: async () => ({ host: 'smtp.example.com', password_set: false }),
  })
  await okPage.functions.clearPassword()
  assert.deepEqual(okPage.calls.saves, [{ clear_password: true }])
  assert.equal(okPage.passwordInput.value, '')
  assert.equal(okPage.form.password_set, false)
})

await test('测试发送连点只发一封，失败也会释放测试与入口状态', async () => {
  const reply = deferred()
  const page = makeHarness({ test: () => reply.promise })
  const first = page.functions.sendTest()
  const second = page.functions.sendTest()
  assert.equal(page.calls.tests, 1)
  assert.equal(page.testing.value, true)
  reply.reject(new Error('SMTP 认证失败'))
  await Promise.all([first, second])
  assert.equal(page.testing.value, false)
  assert.equal(page.actionBusy.value, false)
  assert.match(page.calls.errors.join('\n'), /测试发送失败/)
})

console.log('== 离页后的读取与写操作 ==')

await test('配置读取在途离页，晚到回包不改旧表单', async () => {
  const reply = deferred()
  const page = makeHarness({ load: () => reply.promise })
  const originalHost = page.form.host
  const running = page.functions.load()
  assert.equal(page.actionBusy.value, true)

  page.functions.unmount()
  reply.resolve({ ...page.form, host: 'late.example.com' })
  await running

  assert.equal(page.form.host, originalHost)
  assert.equal(page.actionBusy.value, false)
})

await test('保存请求在途离页，不回写表单、清口令或弹成功提示', async () => {
  const reply = deferred()
  const page = makeHarness({ save: () => reply.promise })
  const originalHost = page.form.host
  const running = page.functions.save()
  assert.equal(page.calls.saves.length, 1)

  page.functions.unmount()
  reply.resolve({
    ...page.form,
    host: 'late.example.com',
    password_set: true,
  })
  await running

  assert.equal(page.form.host, originalHost)
  assert.equal(page.passwordInput.value, 'smtp-secret')
  assert.equal(page.calls.successes.length, 0)
  assert.equal(page.saving.value, false)
  assert.equal(page.actionBusy.value, false)
})

await test('清除口令确认期间离页，确认后不再提交保存', async () => {
  const answer = deferred()
  const page = makeHarness({ confirm: () => answer.promise })
  const running = page.functions.clearPassword()
  assert.equal(page.calls.confirms, 1)

  page.functions.unmount()
  answer.resolve(true)
  await running

  assert.equal(page.calls.saves.length, 0)
  assert.equal(page.passwordInput.value, 'smtp-secret')
  assert.equal(page.calls.successes.length, 0)
})

await test('清除口令请求在途离页，不回写表单、清输入或提示', async () => {
  const reply = deferred()
  const page = makeHarness({
    confirm: async () => true,
    save: () => reply.promise,
  })
  const running = page.functions.clearPassword()
  await Promise.resolve()
  assert.deepEqual(page.calls.saves, [{ clear_password: true }])

  page.functions.unmount()
  reply.resolve({ ...page.form, password_set: false })
  await running

  assert.equal(page.form.password_set, true)
  assert.equal(page.passwordInput.value, 'smtp-secret')
  assert.equal(page.calls.successes.length, 0)
  assert.equal(page.saving.value, false)
})

await test('测试发送成功在途离页，不再弹成功提示', async () => {
  const reply = deferred()
  const page = makeHarness({ test: () => reply.promise })
  const running = page.functions.sendTest()
  assert.equal(page.calls.tests, 1)

  page.functions.unmount()
  reply.resolve({ recipients: 2 })
  await running

  assert.equal(page.calls.successes.length, 0)
  assert.equal(page.testing.value, false)
  assert.equal(page.actionBusy.value, false)
})

await test('测试发送失败在途离页，不再弹诊断提示', async () => {
  const reply = deferred()
  const page = makeHarness({ test: () => reply.promise })
  const running = page.functions.sendTest()

  page.functions.unmount()
  reply.reject(new Error('连接超时'))
  await running

  assert.equal(page.calls.errors.length, 0)
  assert.equal(page.testing.value, false)
  assert.equal(page.actionBusy.value, false)
})

await test('邮件通知页卸载时关闭存活标记', () => {
  assert.match(PAGE, /import \{[^}]*onBeforeUnmount[^}]*\} from 'vue'/)
  assert.match(PAGE, /onBeforeUnmount\(\(\) => \{\s*alive = false\s*\}\)/)
})

await test('表单控件和三个写按钮在操作期间统一禁用', () => {
  assert.match(PAGE, /<el-switch v-model="form\.enabled" :disabled="!isAdmin \|\| actionBusy"/)
  assert.match(PAGE, /v-model="form\.host"[\s\S]{0,60}:disabled="!isAdmin \|\| actionBusy"/)
  for (const action of ['save', 'sendTest', 'clearPassword']) {
    const at = PAGE.indexOf(`@click="${action}"`)
    assert.ok(at > 0, `找不到 ${action} 按钮`)
    const button = PAGE.slice(PAGE.lastIndexOf('<el-button', at), at)
    assert.match(button, /:disabled="!isAdmin \|\| actionBusy"/, `${action} 没有受入口锁保护`)
  }
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
