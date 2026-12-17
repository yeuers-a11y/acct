/**
 * 管理员二次验证设置页的读取与写操作上下文。
 *
 * 刷新、开关与保存作用于同一份配置，入口必须同步互斥；读取失败不能清空
 * 已确认配置，写入失败要回滚开关并释放状态，所有拒绝都必须由函数内部收口。
 * 离页后晚到的读取、保存成功与失败回包都不能再改旧页或弹提示。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/system/MfaSettings.vue', import.meta.url), 'utf8')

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
  const calls = { loads: 0, saves: [], successes: [], errors: [] }
  const state = {
    actionBusy: { value: false },
    loading: { value: false },
    saving: { value: false },
    enabled: { value: false },
    config: {
      value: {
        enabled: false, active: false, grace_minutes: 5,
        smtp_ready: true, recipient_count: 1, recipient_hint: 'a***@example.com',
        channel_error: '',
      },
    },
    ElMessage: {
      success: (text) => calls.successes.push(text),
      error: (text) => calls.errors.push(text),
    },
    api: {
      getMfaConfig() {
        calls.loads += 1
        return (handlers.load || (async () => ({ ...state.config.value })))()
      },
      setMfaConfig(payload) {
        calls.saves.push(payload)
        return (handlers.save || (async () => ({ ...state.config.value, ...payload })))(payload)
      },
    },
    errorText: (_error, fallback) => fallback,
  }
  const functions = new Function('deps', `
    const { actionBusy, loading, saving, enabled, config, ElMessage, api, errorText } = deps
    let alive = true
    ${['load', 'persistEnabled', 'toggle', 'save'].map(grabFn).join('\n')}
    return {
      load, persistEnabled, toggle, save,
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

console.log('== 二次验证配置读写上下文 ==')

await test('刷新在途时开关与保存都不能插入，成功后统一回写并解锁', async () => {
  const reply = deferred()
  const page = makeHarness({ load: () => reply.promise })
  const running = page.functions.load()
  assert.equal(page.calls.loads, 1)
  assert.equal(page.loading.value, true)
  assert.equal(page.actionBusy.value, true)

  await page.functions.toggle(true)
  await page.functions.save()
  assert.equal(page.calls.saves.length, 0)
  assert.equal(page.enabled.value, false, '被拦下的拨动应回到已确认状态')

  reply.resolve({
    enabled: true, active: true, smtp_ready: true, recipient_count: 2,
    recipient_hint: 'b***@example.com', channel_error: '',
  })
  assert.equal(await running, true)
  assert.equal(page.config.value.enabled, true)
  assert.equal(page.config.value.recipient_count, 2)
  assert.equal(page.enabled.value, true)
  assert.equal(page.loading.value, false)
  assert.equal(page.actionBusy.value, false)
})

await test('刷新连点只发一次；读取失败保留原配置并单独提示', async () => {
  const reply = deferred()
  const page = makeHarness({ load: () => reply.promise })
  const first = page.functions.load()
  const second = page.functions.load()
  assert.equal(page.calls.loads, 1)
  assert.equal(await second, false)
  reply.reject(new Error('网络不可用'))
  assert.equal(await first, false)
  assert.equal(page.config.value.smtp_ready, true)
  assert.equal(page.enabled.value, false)
  assert.equal(page.loading.value, false)
  assert.equal(page.actionBusy.value, false)
  assert.equal(page.calls.errors.includes('加载二次验证配置失败'), true)
})

await test('开关连点只保存一次，保存在途时不能再保存', async () => {
  const reply = deferred()
  const page = makeHarness({ save: () => reply.promise })
  const first = page.functions.toggle(true)
  const second = page.functions.toggle(true)
  const third = page.functions.save()
  assert.equal(page.calls.saves.length, 1)
  assert.deepEqual(page.calls.saves[0], { enabled: true })
  assert.equal(page.saving.value, true)
  assert.equal(await second, false)
  assert.equal(await third, false)

  reply.resolve({ ...page.config.value, enabled: true, active: true })
  assert.equal(await first, true)
  assert.equal(page.config.value.enabled, true)
  assert.equal(page.enabled.value, true)
  assert.equal(page.saving.value, false)
  assert.equal(page.actionBusy.value, false)
  assert.equal(page.calls.successes.includes('二次验证已开启'), true)
})

await test('保存期间不能刷新；保存失败回滚到服务端确认值并释放状态', async () => {
  const reply = deferred()
  const page = makeHarness({ save: () => reply.promise })
  page.config.value.enabled = true
  page.config.value.active = true
  page.enabled.value = false
  const running = page.functions.save()
  assert.deepEqual(page.calls.saves[0], { enabled: false })
  assert.equal(await page.functions.load(), false)
  assert.equal(page.calls.loads, 0)

  reply.reject(new Error('需要重新验证'))
  assert.equal(await running, false)
  assert.equal(page.enabled.value, true, '失败后应恢复服务端确认的开启状态')
  assert.equal(page.config.value.enabled, true)
  assert.equal(page.saving.value, false)
  assert.equal(page.actionBusy.value, false)
  assert.equal(page.calls.errors.includes('保存失败'), true)
})

console.log('== 离页后的读取与保存 ==')

await test('配置读取成功或失败在离页后都不回填、不提示', async () => {
  const success = deferred()
  const page = makeHarness({ load: () => success.promise })
  const running = page.functions.load()
  page.functions.unmount()
  success.resolve({ ...page.config.value, enabled: true, recipient_count: 9 })
  await running

  assert.equal(page.config.value.enabled, false)
  assert.equal(page.config.value.recipient_count, 1)
  assert.equal(page.enabled.value, false)
  assert.deepEqual(page.calls.successes, [])
  assert.deepEqual(page.calls.errors, [])
  assert.equal(page.loading.value, false)

  const failure = deferred()
  const failing = makeHarness({ load: () => failure.promise })
  const failingRun = failing.functions.load()
  failing.functions.unmount()
  failure.reject(new Error('加载失败'))
  await failingRun

  assert.equal(failing.config.value.smtp_ready, true)
  assert.deepEqual(failing.calls.successes, [])
  assert.deepEqual(failing.calls.errors, [])
  assert.equal(failing.loading.value, false)
})

await test('开关保存成功在途离页，不改旧配置也不弹成功提示', async () => {
  const reply = deferred()
  const page = makeHarness({ save: () => reply.promise })
  page.enabled.value = true
  const running = page.functions.toggle(true)
  assert.deepEqual(page.calls.saves, [{ enabled: true }])

  page.functions.unmount()
  reply.resolve({ ...page.config.value, enabled: true, active: true })
  await running

  assert.equal(page.config.value.enabled, false)
  assert.equal(page.config.value.active, false)
  assert.deepEqual(page.calls.successes, [])
  assert.deepEqual(page.calls.errors, [])
  assert.equal(page.saving.value, false)
  assert.equal(page.actionBusy.value, false)
})

await test('保存失败在离页后不回滚旧开关也不弹错误提示', async () => {
  const reply = deferred()
  const page = makeHarness({ save: () => reply.promise })
  page.config.value.enabled = true
  page.config.value.active = true
  page.enabled.value = false
  const running = page.functions.save()

  page.functions.unmount()
  reply.reject(new Error('需要重新验证'))
  await running

  assert.equal(page.enabled.value, false)
  assert.deepEqual(page.calls.successes, [])
  assert.deepEqual(page.calls.errors, [])
  assert.equal(page.saving.value, false)
  assert.equal(page.actionBusy.value, false)
})

await test('二次验证设置页卸载时关闭存活标记', () => {
  assert.match(PAGE, /import \{[^}]*onBeforeUnmount[^}]*\} from 'vue'/)
  assert.match(PAGE, /onBeforeUnmount\(\(\) => \{\s*alive = false\s*\}\)/)
})

await test('刷新、开关与保存按钮在统一入口锁下禁用并显示各自加载态', () => {
  const sw = PAGE.slice(PAGE.indexOf('<el-switch'), PAGE.indexOf('/>', PAGE.indexOf('<el-switch')) + 2)
  assert.match(sw, /:loading="saving"/)
  assert.match(sw, /:disabled="!isAdmin \|\| actionBusy"/)

  const saveAt = PAGE.indexOf('@click="save"')
  const saveButton = PAGE.slice(PAGE.lastIndexOf('<el-button', saveAt), saveAt)
  assert.match(saveButton, /:loading="saving"/)
  assert.match(saveButton, /:disabled="!isAdmin \|\| actionBusy"/)

  const loadAt = PAGE.indexOf('@click="load"')
  const loadButton = PAGE.slice(PAGE.lastIndexOf('<el-button', loadAt), loadAt)
  assert.match(loadButton, /:loading="loading"/)
  assert.match(loadButton, /:disabled="!isAdmin \|\| actionBusy"/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
