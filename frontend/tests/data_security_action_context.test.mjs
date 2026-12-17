/**
 * 数据安全页的配置写操作与备份轮询上下文。
 *
 * 保存、测试连接、清除密钥和立即备份共用同一份配置；确认框或请求在途时
 * 不得重复进入。取消确认必须正常返回，不能留下未处理 rejection；备份轮询
 * 离页要停，旧轮次晚到的回调也不能停掉新轮次。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/system/DataSecurity.vue', import.meta.url), 'utf8')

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

function makePageHarness({
  confirm = async () => true,
  getConfig = async () => ({}),
  saveConfig = async () => ({}),
  testConnection = async () => ({ message: '连接正常' }),
  triggerBackup = async () => ({ message: '已开始' }),
} = {}) {
  const calls = { confirms: 0, saves: [], tests: 0, triggers: 0, polls: 0 }
  const state = {
    actionBusy: { value: false },
    loadingConfig: { value: false },
    saving: { value: false },
    testing: { value: false },
    running: { value: false },
    form: {
      endpoint: 'oss-cn-hangzhou.aliyuncs.com',
      bucket: 'bucket',
      prefix: 'acct-backup',
      enabled: true,
      include_system: true,
      keep_daily_days: 30,
      keep_weekly_days: 365,
      access_key_id_set: true,
      access_key_secret_set: true,
      keep_days: { daily: 30, weekly: 365 },
    },
    akIdInput: { value: 'new-id' },
    akSecretInput: { value: 'new-secret' },
    ElMessage: {
      success() {},
      warning() {},
      error() {},
    },
    ElMessageBox: {
      confirm(...args) {
        calls.confirms += 1
        return confirm(...args)
      },
    },
    api: {
      getBackupConfig() {
        return getConfig()
      },
      saveBackupConfig(payload) {
        calls.saves.push(payload)
        return saveConfig(payload)
      },
      testBackupConnection() {
        calls.tests += 1
        return testConnection()
      },
      triggerBackup() {
        calls.triggers += 1
        return triggerBackup()
      },
    },
  }

  const functions = new Function('deps', `
    const {
      actionBusy, loadingConfig, saving, testing, running, form, akIdInput, akSecretInput,
      ElMessage, ElMessageBox, api, poll,
    } = deps
    ${['applySavedConfig', 'loadConfig', 'persistConfig', 'save', 'testConnection', 'clearKey', 'runNow']
    .map((name) => grabFn(name)).join('\n')}
    return { loadConfig, persistConfig, save, testConnection, clearKey, runNow }
  `)({
    ...state,
    poll() { calls.polls += 1 },
  })
  return { ...state, calls, functions }
}

function makeRunsHarness(handlers = {}) {
  const calls = { runs: 0 }
  const state = {
    runs: { value: [] },
    loadingRuns: { value: false },
    api: {
      getBackupRuns(limit) {
        calls.runs += 1
        assert.equal(limit, 100)
        return (handlers.runs || (async () => []))(calls.runs)
      },
    },
  }
  const functions = new Function('deps', `
    const { runs, loadingRuns, api } = deps
    let runsSeq = 0
    ${grabFn('loadRuns')}
    return { loadRuns }
  `)(state)
  return { ...state, calls, functions }
}

function makePollHarness(loadRuns) {
  const intervals = new Map()
  let nextId = 1
  const fakeSetInterval = (callback) => {
    const id = nextId++
    intervals.set(id, callback)
    return id
  }
  const fakeClearInterval = (id) => intervals.delete(id)
  const functions = new Function('setInterval', 'clearInterval', 'loadRuns', `
    let timer = null
    let pollGeneration = 0
    ${grabFn('stopPolling')}
    ${grabFn('poll')}
    return {
      poll,
      stopPolling,
      timer: () => timer,
    }
  `)(fakeSetInterval, fakeClearInterval, loadRuns)
  return { ...functions, intervals }
}

console.log('== 配置写操作共用入口锁 ==')

await test('首次读取配置期间锁住写入口与表单，读完或失败后释放', async () => {
  const reply = deferred()
  const page = makePageHarness({ getConfig: () => reply.promise })
  const loading = page.functions.loadConfig()

  assert.equal(page.actionBusy.value, true)
  assert.equal(page.loadingConfig.value, true)
  assert.equal(await page.functions.save(), false)
  await page.functions.testConnection()
  await page.functions.clearKey()
  await page.functions.runNow()
  assert.equal(page.calls.saves.length, 0)
  assert.equal(page.calls.tests, 0)
  assert.equal(page.calls.confirms, 0)
  assert.equal(page.calls.triggers, 0)

  reply.resolve({ endpoint: 'oss.example.com', keep_days: { daily: 7, weekly: 70 } })
  assert.equal(await loading, true)
  assert.equal(page.form.endpoint, 'oss.example.com')
  assert.equal(page.form.keep_daily_days, 7)
  assert.equal(page.actionBusy.value, false)
  assert.equal(page.loadingConfig.value, false)

  const failed = makePageHarness({
    getConfig: async () => { throw new Error('读取失败') },
  })
  assert.equal(await failed.functions.loadConfig(), false)
  assert.equal(failed.actionBusy.value, false)
  assert.equal(failed.loadingConfig.value, false)
})

await test('保存连点只提交一次，成功后同步服务端保留天数并清掉密钥输入', async () => {
  const reply = deferred()
  const page = makePageHarness({ saveConfig: () => reply.promise })
  const first = page.functions.save()
  const second = page.functions.save()
  assert.equal(page.calls.saves.length, 1)
  assert.equal(await second, false)
  assert.equal(page.actionBusy.value, true)

  reply.resolve({
    access_key_id_set: true,
    access_key_secret_set: true,
    keep_days: { daily: 7, weekly: 70 },
  })
  assert.equal(await first, true)
  assert.equal(page.actionBusy.value, false)
  assert.equal(page.form.keep_daily_days, 7)
  assert.equal(page.form.keep_weekly_days, 70)
  assert.equal(page.akIdInput.value, '')
  assert.equal(page.akSecretInput.value, '')
})

await test('测试连接在保存期间再次点击只保存并测试一次', async () => {
  const saveReply = deferred()
  const testReply = deferred()
  const page = makePageHarness({
    saveConfig: () => saveReply.promise,
    testConnection: () => testReply.promise,
  })

  const first = page.functions.testConnection()
  const second = page.functions.testConnection()
  assert.equal(page.calls.saves.length, 1)
  assert.equal(page.calls.tests, 0)
  saveReply.resolve({ keep_days: { daily: 30, weekly: 365 } })
  await Promise.resolve()
  await Promise.resolve()
  assert.equal(page.calls.tests, 1)
  testReply.resolve({ message: '连接正常' })
  await Promise.all([first, second])

  assert.equal(page.actionBusy.value, false)
  assert.equal(page.saving.value, false)
  assert.equal(page.testing.value, false)
})

await test('清除密钥先锁住确认框，取消时正常返回且不发请求', async () => {
  const answer = deferred()
  const page = makePageHarness({ confirm: () => answer.promise })
  const first = page.functions.clearKey()
  const second = page.functions.clearKey()
  assert.equal(page.calls.confirms, 1)
  assert.equal(page.actionBusy.value, true)
  answer.reject(new Error('cancel'))
  await Promise.all([first, second])

  assert.equal(page.calls.saves.length, 0)
  assert.equal(page.actionBusy.value, false)
})

await test('立即备份取消不触发任务，确认后连点也只触发一次', async () => {
  const cancelAnswer = deferred()
  const cancelled = makePageHarness({ confirm: () => cancelAnswer.promise })
  const cancelFirst = cancelled.functions.runNow()
  const cancelSecond = cancelled.functions.runNow()
  assert.equal(cancelled.calls.confirms, 1)
  cancelAnswer.reject(new Error('cancel'))
  await Promise.all([cancelFirst, cancelSecond])
  assert.equal(cancelled.calls.triggers, 0)
  assert.equal(cancelled.calls.polls, 0)

  const answer = deferred()
  const page = makePageHarness({ confirm: () => answer.promise })
  const first = page.functions.runNow()
  const second = page.functions.runNow()
  assert.equal(page.calls.confirms, 1)
  answer.resolve(true)
  await Promise.all([first, second])
  assert.equal(page.calls.triggers, 1)
  assert.equal(page.calls.polls, 1)
  assert.equal(page.actionBusy.value, false)
  assert.equal(page.running.value, false)
})

console.log('== 备份记录刷新 ==')

await test('两次刷新逆序返回，只保留后发请求且旧响应不提前关闭加载态', async () => {
  const oldReply = deferred()
  const newReply = deferred()
  const page = makeRunsHarness({
    runs: (call) => (call === 1 ? oldReply.promise : newReply.promise),
  })

  const oldLoad = page.functions.loadRuns()
  const newLoad = page.functions.loadRuns()
  assert.equal(page.loadingRuns.value, true)

  oldReply.resolve([{ run_id: 'old' }])
  assert.equal(await oldLoad, false)
  assert.deepEqual(page.runs.value, [])
  assert.equal(page.loadingRuns.value, true)

  newReply.resolve([{ run_id: 'new' }])
  assert.equal(await newLoad, true)
  assert.deepEqual(page.runs.value, [{ run_id: 'new' }])
  assert.equal(page.loadingRuns.value, false)
})

console.log('== 备份轮询 ==')

await test('旧轮次在途时开启新一轮，旧回调不能停掉新定时器', async () => {
  const pending = deferred()
  let calls = 0
  const poller = makePollHarness(() => {
    calls += 1
    return calls === 40 ? pending.promise : Promise.resolve()
  })
  poller.poll()
  const oldId = poller.timer()
  const oldCallback = poller.intervals.get(oldId)
  for (let index = 0; index < 39; index++) await oldCallback()

  const oldLast = oldCallback()
  poller.poll()
  const newId = poller.timer()
  assert.notEqual(newId, oldId)
  assert.equal(poller.intervals.has(oldId), false)
  assert.equal(poller.intervals.has(newId), true)

  pending.resolve()
  await oldLast
  assert.equal(poller.intervals.has(newId), true, '旧回调把新轮次的定时器停掉了')
  poller.stopPolling()
  assert.equal(poller.intervals.size, 0)
})

await test('四类按钮均受入口锁保护，离页停止轮询', () => {
  for (const action of ['save', 'testConnection', 'clearKey', 'runNow']) {
    const at = PAGE.indexOf(`@click="${action}"`)
    assert.ok(at > 0, `找不到 ${action} 的按钮`)
    const tag = PAGE.slice(PAGE.lastIndexOf('<el-button', at), at)
    assert.match(tag, /:disabled="actionBusy"/, `${action} 没有受入口锁保护`)
  }
  assert.match(PAGE, /onBeforeUnmount\(stopPolling\)/)
})

await test('配置保存期间，两张配置表单的全部输入都禁用', () => {
  const forms = [...PAGE.matchAll(/<el-form(?=\s)[^>]*>/g)]
  assert.equal(forms.length, 2)
  for (const form of forms) {
    assert.match(form[0], /:disabled="saving \|\| loadingConfig"/)
  }
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
