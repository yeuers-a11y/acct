/**
 * MCP 密钥页的列表加载、生成与删除上下文。
 *
 * 连续刷新只允许最后一趟写列表和错误态；生成与删除都会改变密钥集合，
 * 确认框和请求在途时必须互斥。删除固定在发起时锁定目标 id，取消确认
 * 正常释放状态，成功后才用新列表刷新。离页后晚到的读取、生成、删除与
 * 复制结果都不能再改旧页或弹提示，文件夹里的操作也不能继续串下去。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/ExternalExtensionsView.vue', import.meta.url), 'utf8')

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

function makeLoadHarness(listMyTokens) {
  const state = {
    mcpTokens: { value: [{ id: 1, name: '旧' }] },
    loadingTokens: { value: false },
    loadError: { value: '' },
  }
  const functions = new Function('deps', `
    const { mcpTokens, loadingTokens, loadError, mcpApi } = deps
    let alive = true
    let tokenLoadSeq = 0
    ${grabFn('loadTokens')}
    return { loadTokens, unmount() { alive = false } }
  `)({
    ...state,
    mcpApi: { listMyTokens },
  })
  return { ...state, loadTokens: functions.loadTokens, unmount: functions.unmount }
}

function makeActionHarness({
  create = async () => ({ token: 'new-token' }),
  remove = async () => ({}),
  confirm = async () => true,
  loadTokens = async () => {},
} = {}) {
  const calls = {
    creates: [], removes: [], confirms: 0, loads: 0,
    successes: [], errors: [], warnings: [],
  }
  const state = {
    mcpForm: { name: '  自动  ', current_password: '当前密码' },
    creating: { value: false },
    deletingId: { value: null },
    createVisible: { value: true },
    plainVisible: { value: false },
    plainToken: { value: '' },
    agentPrompt: { value: '' },
    ElMessage: {
      success: (text) => calls.successes.push(text),
      error: (text) => calls.errors.push(text),
      warning: (text) => calls.warnings.push(text),
    },
    ElMessageBox: {
      confirm(...args) {
        calls.confirms += 1
        return confirm(...args)
      },
    },
    mcpApi: {
      createMyToken(payload) {
        calls.creates.push(payload)
        return create(payload)
      },
      deleteMyToken(id) {
        calls.removes.push(id)
        return remove(id)
      },
    },
    configurePrompt: (token) => `配置 ${token}`,
    loadTokens() {
      calls.loads += 1
      return loadTokens()
    },
  }
  const functions = new Function('deps', `
    const {
      mcpForm, creating, deletingId, createVisible, plainVisible, plainToken,
      agentPrompt, ElMessage, ElMessageBox, mcpApi, configurePrompt, loadTokens,
    } = deps
    let alive = true
    ${['createToken', 'deleteOne', 'copyText'].map(grabFn).join('\n')}
    return {
      createToken, deleteOne, copyText,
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

console.log('== 密钥列表加载 ==')

await test('连续刷新时旧成功与旧失败都不能覆盖最后一趟', async () => {
  const oldReply = deferred()
  const newReply = deferred()
  let call = 0
  const page = makeLoadHarness(() => (call++ === 0 ? oldReply.promise : newReply.promise))
  const oldRun = page.loadTokens()
  const newRun = page.loadTokens()

  newReply.resolve([{ id: 2, name: '新' }])
  await newRun
  assert.deepEqual(page.mcpTokens.value, [{ id: 2, name: '新' }])
  assert.equal(page.loadingTokens.value, false)

  oldReply.resolve([{ id: 1, name: '旧' }])
  await oldRun
  assert.deepEqual(page.mcpTokens.value, [{ id: 2, name: '新' }])

  const failReply = deferred()
  const successReply = deferred()
  let secondCall = 0
  const second = makeLoadHarness(() => (
    secondCall++ === 0 ? failReply.promise : successReply.promise))
  const failing = second.loadTokens()
  const succeeding = second.loadTokens()
  successReply.resolve([{ id: 3, name: '有效' }])
  await succeeding
  failReply.reject(new Error('旧失败'))
  await failing
  assert.equal(second.loadError.value, '')
  assert.deepEqual(second.mcpTokens.value, [{ id: 3, name: '有效' }])
})

console.log('== 生成与删除 ==')

await test('生成连点只提交一次，成功后展示唯一一次明文并刷新列表', async () => {
  const reply = deferred()
  const page = makeActionHarness({ create: () => reply.promise })
  const first = page.functions.createToken()
  const second = page.functions.createToken()
  assert.equal(page.calls.creates.length, 1)
  assert.deepEqual(page.calls.creates[0], {
    name: '自动',
    current_password: '当前密码',
  })
  assert.equal(page.creating.value, true)

  reply.resolve({ token: 'only-once' })
  await Promise.all([first, second])
  assert.equal(page.creating.value, false)
  assert.equal(page.createVisible.value, false)
  assert.equal(page.plainToken.value, 'only-once')
  assert.equal(page.agentPrompt.value, '配置 only-once')
  assert.equal(page.plainVisible.value, true)
  assert.equal(page.calls.loads, 1)
})

await test('删除确认连点只弹一次，取消后释放锁且不发请求', async () => {
  const answer = deferred()
  const page = makeActionHarness({ confirm: () => answer.promise })
  const row = { id: 9, name: '旧密钥' }
  const first = page.functions.deleteOne(row)
  const second = page.functions.deleteOne(row)
  assert.equal(page.calls.confirms, 1)
  assert.equal(page.deletingId.value, 9)
  answer.reject(new Error('cancel'))
  await Promise.all([first, second])
  assert.equal(page.calls.removes.length, 0)
  assert.equal(page.deletingId.value, null)
})

await test('删除固定发起时的密钥 id，确认期间列表对象变化也不改目标', async () => {
  const answer = deferred()
  const reply = deferred()
  const page = makeActionHarness({
    confirm: () => answer.promise,
    remove: () => reply.promise,
  })
  const row = { id: 9, name: '旧密钥' }
  const running = page.functions.deleteOne(row)
  row.id = 10
  answer.resolve(true)
  await Promise.resolve()
  await Promise.resolve()
  assert.deepEqual(page.calls.removes, [9])

  reply.resolve({})
  await running
  assert.equal(page.calls.loads, 1)
  assert.equal(page.calls.successes.includes('已删除'), true)
  assert.equal(page.deletingId.value, null)
})

console.log('== 离页后的读取、生成与删除 ==')

await test('列表请求在途离页，晚到成功和失败都不回填旧页', async () => {
  const success = deferred()
  const page = makeLoadHarness(() => success.promise)
  const loading = page.loadTokens()
  assert.equal(page.loadingTokens.value, true)

  page.unmount()
  success.resolve([{ id: 2, name: '新密钥' }])
  await loading

  assert.deepEqual(page.mcpTokens.value, [{ id: 1, name: '旧' }])
  assert.equal(page.loadError.value, '')
  assert.equal(page.loadingTokens.value, false)

  const failReply = deferred()
  const failing = makeLoadHarness(() => failReply.promise)
  const failedRun = failing.loadTokens()
  failing.unmount()
  failReply.reject(new Error('离页后失败'))
  await failedRun

  assert.deepEqual(failing.mcpTokens.value, [{ id: 1, name: '旧' }])
  assert.equal(failing.loadError.value, '')
  assert.equal(failing.loadingTokens.value, false)
})

await test('生成请求在途离页，不再关闭旧框、展示密钥或刷新', async () => {
  const reply = deferred()
  const page = makeActionHarness({ create: () => reply.promise })
  const running = page.functions.createToken()
  assert.equal(page.calls.creates.length, 1)

  page.functions.unmount()
  reply.resolve({ token: 'late-secret' })
  await running

  assert.equal(page.createVisible.value, true)
  assert.equal(page.plainVisible.value, false)
  assert.equal(page.plainToken.value, '')
  assert.equal(page.agentPrompt.value, '')
  assert.equal(page.calls.loads, 0)
})

await test('删除确认期间离页，确认后不再提交删除', async () => {
  const answer = deferred()
  const page = makeActionHarness({ confirm: () => answer.promise })
  const running = page.functions.deleteOne({ id: 9, name: '旧密钥' })
  assert.equal(page.calls.confirms, 1)

  page.functions.unmount()
  answer.resolve(true)
  await running

  assert.equal(page.calls.removes.length, 0)
  assert.equal(page.calls.successes.length, 0)
  assert.equal(page.calls.loads, 0)
})

await test('删除请求在途离页，不再提示或刷新', async () => {
  const reply = deferred()
  const page = makeActionHarness({
    confirm: async () => true,
    remove: () => reply.promise,
  })
  const running = page.functions.deleteOne({ id: 9, name: '旧密钥' })
  await Promise.resolve()
  assert.deepEqual(page.calls.removes, [9])

  page.functions.unmount()
  reply.resolve({})
  await running

  assert.equal(page.calls.successes.length, 0)
  assert.equal(page.calls.loads, 0)
})

await test('离页后剪贴板晚到，不再弹成功或手动复制提示', async () => {
  const clipboard = deferred()
  const page = makeActionHarness()
  page.navigator = { clipboard: { writeText: () => clipboard.promise } }
  const mounting = new Function('deps', `
    const { navigator, ElMessage } = deps
    let alive = true
    ${grabFn('copyText')}
    return { copyText, unmount() { alive = false } }
  `)(page)
  const running = mounting.copyText('secret', '已复制')
  mounting.unmount()
  clipboard.resolve()
  await running

  assert.equal(page.calls.successes.length, 0)
  assert.equal(page.calls.warnings.length, 0)
})

await test('外部拓展页卸载时关闭存活标记', () => {
  assert.match(PAGE, /import \{[^}]*onBeforeUnmount[^}]*\} from 'vue'/)
  assert.match(PAGE, /onBeforeUnmount\(\(\) => \{\s*alive = false\s*\}\)/)
})

await test('生成与删除入口在操作期间禁用', () => {
  assert.match(PAGE, /:disabled="creating \|\| deletingId !== null"/)
  assert.match(PAGE, /:disabled="deletingId !== null \|\| creating"/)
  assert.match(PAGE, /:disabled="creating"[\s\S]{0,80}@click="createToken"/)
})

await test('生成密钥提交期间冻结遮罩、Esc、右上角与取消入口', () => {
  const dialog = (PAGE.match(/<el-dialog(?=\s)[^>]*createVisible[^>]*>/) || [''])[0]
  assert.match(dialog, /:close-on-click-modal="!creating"/)
  assert.match(dialog, /:close-on-press-escape="!creating"/)
  assert.match(dialog, /:show-close="!creating"/)
  assert.match(PAGE, /<el-button :disabled="creating" @click="createVisible = false">取消<\/el-button>/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
