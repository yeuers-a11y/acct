/**
 * 外部服务配置页的保存与清除令牌上下文。
 *
 * 两个入口共用同一份 OCR 配置，确认或请求在途时必须互斥；取消清除要正常
 * 返回。提交时固定表单与待写令牌，并映射 model_name → model；成功后回写
 * 服务端配置并清掉内存令牌。离页后晚到的读取、保存与清除回包不能再改旧
 * 表单、清输入或弹提示。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/system/OcrSettings.vue', import.meta.url), 'utf8')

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
  const calls = { loads: 0, saves: [], confirms: 0, successes: [], errors: [] }
  const state = {
    saving: { value: false },
    actionBusy: { value: false },
    tokenInput: { value: 'ocr-token' },
    form: {
      api_url: 'https://ocr.example.com/api', model_name: 'PaddleOCR-VL-1.6',
      optional_payload: '{"useDocUnwarping":false}', timeout_seconds: 600,
      poll_seconds: 5, token_set: true, token_hint: 'oken',
    },
    ElMessage: {
      success: (text) => calls.successes.push(text),
      error: (text) => calls.errors.push(text),
    },
    ElMessageBox: {
      confirm(...args) {
        calls.confirms += 1
        return (handlers.confirm || (async () => true))(...args)
      },
    },
    api: {
      getOcrConfig() {
        calls.loads += 1
        return (handlers.load || (async () => ({ ...state.form })))()
      },
      saveOcrConfig(payload) {
        calls.saves.push(payload)
        return (handlers.save || (async () => ({ ...state.form, ...payload })))(payload)
      },
    },
  }
  const functions = new Function('deps', `
    const { saving, actionBusy, tokenInput, form, ElMessage, ElMessageBox, api } = deps
    let alive = true
    ${['load', 'persistConfig', 'save', 'clearToken'].map(grabFn).join('\n')}
    return {
      load, persistConfig, save, clearToken,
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

console.log('== 外部服务配置写操作 ==')

await test('首次读取持有入口锁，在途时不能保存或清除；失败也会释放', async () => {
  const reply = deferred()
  const page = makeHarness({ load: () => reply.promise })
  const reading = page.functions.load()
  assert.equal(page.actionBusy.value, true)
  assert.equal(await page.functions.save(), false)
  await page.functions.clearToken()
  assert.equal(await page.functions.load(), false)
  assert.equal(page.calls.loads, 1)
  assert.equal(page.calls.saves.length, 0)
  assert.equal(page.calls.confirms, 0)

  reply.resolve({ ...page.form, api_url: 'https://loaded.example.com' })
  assert.equal(await reading, true)
  assert.equal(page.form.api_url, 'https://loaded.example.com')
  assert.equal(page.actionBusy.value, false)

  const failed = makeHarness({
    load: async () => { throw new Error('读取失败') },
  })
  assert.equal(await failed.functions.load(), false)
  assert.equal(failed.actionBusy.value, false)
})

await test('保存连点只提交一次，固定表单与令牌并正确映射模型字段', async () => {
  const reply = deferred()
  const page = makeHarness({ save: () => reply.promise })
  const first = page.functions.save()
  const second = page.functions.save()
  assert.equal(page.calls.saves.length, 1)
  assert.deepEqual(page.calls.saves[0], {
    api_url: 'https://ocr.example.com/api',
    model: 'PaddleOCR-VL-1.6',
    timeout_seconds: 600,
    poll_seconds: 5,
    optional_payload: '{"useDocUnwarping":false}',
    api_token: 'ocr-token',
  })

  page.form.api_url = 'https://changed.example.com'
  page.form.model_name = 'changed'
  page.tokenInput.value = 'changed-token'
  assert.equal(page.calls.saves[0].api_url, 'https://ocr.example.com/api')
  reply.resolve({
    api_url: 'https://ocr.example.com/api',
    model_name: 'PaddleOCR-VL-1.6',
    token_set: true,
  })
  await Promise.all([first, second])

  assert.equal(page.form.api_url, 'https://ocr.example.com/api')
  assert.equal(page.form.model_name, 'PaddleOCR-VL-1.6')
  assert.equal(page.tokenInput.value, '')
  assert.equal(page.actionBusy.value, false)
  assert.equal(page.saving.value, false)
  assert.equal(page.calls.successes.includes('外部服务配置已保存'), true)
})

await test('保存在途时不能打开清除令牌确认框', async () => {
  const reply = deferred()
  const page = makeHarness({ save: () => reply.promise })
  const running = page.functions.save()
  await page.functions.clearToken()
  assert.equal(page.calls.confirms, 0)
  assert.equal(page.calls.saves.length, 1)
  reply.resolve({ ...page.form })
  await running
})

await test('清除令牌连点只弹一次，取消后释放锁；成功则回写并清空输入', async () => {
  const answer = deferred()
  const page = makeHarness({ confirm: () => answer.promise })
  const first = page.functions.clearToken()
  const second = page.functions.clearToken()
  assert.equal(page.calls.confirms, 1)
  assert.equal(page.actionBusy.value, true)
  answer.reject(new Error('cancel'))
  await Promise.all([first, second])
  assert.equal(page.calls.saves.length, 0)
  assert.equal(page.actionBusy.value, false)

  const okPage = makeHarness({
    confirm: async () => true,
    save: async () => ({ api_url: 'https://ocr.example.com/api', token_set: false }),
  })
  await okPage.functions.clearToken()
  assert.deepEqual(okPage.calls.saves, [{ clear_token: true }])
  assert.equal(okPage.form.token_set, false)
  assert.equal(okPage.tokenInput.value, '')
  assert.equal(okPage.calls.successes.includes('访问令牌已清除'), true)
})

await test('保存失败只释放状态，不抛出未处理 rejection', async () => {
  const page = makeHarness({ save: async () => { throw new Error('保存失败') } })
  const result = await page.functions.save()
  assert.equal(result, false)
  assert.equal(page.saving.value, false)
  assert.equal(page.actionBusy.value, false)
  assert.equal(page.tokenInput.value, 'ocr-token', '失败后应保留令牌供修正重试')
})

console.log('== 离页后的读取与写操作 ==')

await test('配置读取在途离页，晚到回包不改旧表单', async () => {
  const reply = deferred()
  const page = makeHarness({ load: () => reply.promise })
  const originalUrl = page.form.api_url
  const running = page.functions.load()
  assert.equal(page.actionBusy.value, true)

  page.functions.unmount()
  reply.resolve({ ...page.form, api_url: 'https://late.example.com' })
  await running

  assert.equal(page.form.api_url, originalUrl)
  assert.equal(page.actionBusy.value, false)
})

await test('保存请求在途离页，不回写表单、清令牌或弹成功提示', async () => {
  const reply = deferred()
  const page = makeHarness({ save: () => reply.promise })
  const originalUrl = page.form.api_url
  const running = page.functions.save()
  assert.equal(page.calls.saves.length, 1)

  page.functions.unmount()
  reply.resolve({
    ...page.form,
    api_url: 'https://late.example.com',
    token_set: true,
  })
  await running

  assert.equal(page.form.api_url, originalUrl)
  assert.equal(page.tokenInput.value, 'ocr-token')
  assert.equal(page.calls.successes.length, 0)
  assert.equal(page.saving.value, false)
  assert.equal(page.actionBusy.value, false)
})

await test('清除令牌确认期间离页，确认后不再提交保存', async () => {
  const answer = deferred()
  const page = makeHarness({ confirm: () => answer.promise })
  const running = page.functions.clearToken()
  assert.equal(page.calls.confirms, 1)

  page.functions.unmount()
  answer.resolve(true)
  await running

  assert.equal(page.calls.saves.length, 0)
  assert.equal(page.tokenInput.value, 'ocr-token')
  assert.equal(page.calls.successes.length, 0)
})

await test('清除令牌请求在途离页，不回写表单、清输入或提示', async () => {
  const reply = deferred()
  const page = makeHarness({
    confirm: async () => true,
    save: () => reply.promise,
  })
  const running = page.functions.clearToken()
  await Promise.resolve()
  assert.deepEqual(page.calls.saves, [{ clear_token: true }])

  page.functions.unmount()
  reply.resolve({ ...page.form, token_set: false })
  await running

  assert.equal(page.form.token_set, true)
  assert.equal(page.tokenInput.value, 'ocr-token')
  assert.equal(page.calls.successes.length, 0)
  assert.equal(page.saving.value, false)
})

await test('外部服务设置页卸载时关闭存活标记', () => {
  assert.match(PAGE, /import \{[^}]*onBeforeUnmount[^}]*\} from 'vue'/)
  assert.match(PAGE, /onBeforeUnmount\(\(\) => \{\s*alive = false\s*\}\)/)
})

await test('所有配置控件与两个按钮在操作期间禁用', () => {
  assert.equal((PAGE.match(/:disabled="actionBusy"/g) || []).length, 8,
    '六个配置控件、保存按钮与清除令牌按钮都应禁用')
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
