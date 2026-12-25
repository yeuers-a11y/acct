/**
 * 自动制证配置在加载等待、请求在途与页面卸载交界处的保存语义。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/voucher/InvoiceImport.vue', import.meta.url), 'utf8')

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

const CONSTANTS = `const CONFIG_KEYS = [
  'taxpayer_id', 'output_tax_subject_id', 'input_credit_subject_id',
  'output_debit_subject_id', 'input_fallback_subject_id', 'output_fallback_subject_id',
]`

function makeSaveHarness(handlers = {}) {
  const calls = { saves: [] }
  const store = { bookId: 7, canWrite: true }
  const config = {
    taxpayer_id: '旧税号',
    output_tax_subject_id: 1,
    input_credit_subject_id: 2,
    output_debit_subject_id: 3,
    input_fallback_subject_id: 4,
    output_fallback_subject_id: 5,
  }
  const configReady = { value: true }
  const configState = { text: '', cls: '' }
  const ref = (value) => ({ value })
  const invoiceApi = {
    saveConfig(bookId, payload) {
      calls.saves.push([bookId, payload])
      return (handlers.saveConfig || (async () => ({})))(bookId, payload)
    },
  }
  const page = new Function('deps', `
    const { ref, store, config, configReady, configState, invoiceApi } = deps
    ${CONSTANTS}
    let knownConfig = configSnapshot()
    let configVersion = null
    let configTimer = null
    let configSaving = false
    let configInFlight = null
    let failedConfig = null
    let configConflict = false
    let viewAlive = true
    let pendingBookId = store.bookId
    ${grabFn('configSnapshot')}
    ${grabFn('configHasPending')}
    ${grabFn('scheduleConfigSave')}
    ${grabFn('flushConfigSave')}
    return {
      flushConfigSave,
      scheduleConfigSave,
      markUnmounted() { configReady.value = false; viewAlive = false },
      known() { return knownConfig },
      setVersion(v) { configVersion = v },
      inFlight() { return configInFlight },
      conflict() { return configConflict },
      failed() { return failedConfig },
    }
  `)({ ref, store, config, configReady, configState, invoiceApi })
  return {
    ...page, calls, store, config, configReady, configState,
  }
}

function makeLoadHarness(handlers = {}) {
  const calls = { configs: [], lists: [] }
  let pending = false
  const store = { bookId: 7, canWrite: true }
  const config = {
    taxpayer_id: '当前草稿',
    output_tax_subject_id: null,
    input_credit_subject_id: null,
    output_debit_subject_id: null,
    input_fallback_subject_id: null,
    output_fallback_subject_id: null,
  }
  const configReady = { value: true }
  const configState = { text: '', cls: '' }
  const page = new Function('deps', `
    const {
      store, config, configReady, configState,
      configHasPending, configSnapshot, runPageLoad, isPageLoadStale,
      invoiceApi, subjectApi, subjectYear, periodParams, tab,
      unmatchedRows, uploadLimits, subjects, rules, history,
      scheduleConfigSave,
    } = deps
    let unmatchedSeq = 0
    let configVersion = null
    let configConflict = false
    let configInFlight = null
    ${grabFn('loadAll')}
    return { loadAll, setInFlight(p) { configInFlight = Promise.resolve(p).then(() => { configInFlight = null }) } }
  `)({
    store,
    config,
    configReady,
    configState,
    configHasPending: () => pending,
    configSnapshot: () => '草稿',
    runPageLoad: (task) => task(),
    isPageLoadStale: () => false,
    invoiceApi: {
      getConfig: () => (handlers.getConfig || (async () => ({ taxpayer_id: '服务端旧值' })))(),
      listRules: async () => [],
      listBatches: async () => [],
      getLimits: async () => null,
      unmatchedInvoices: async () => [],
    },
    subjectApi: { subjectFlat: async () => [] },
    subjectYear: { value: 2026 },
    periodParams: { value: undefined },
    tab: { value: 'batches' },
    unmatchedRows: { value: [] },
    uploadLimits: { value: {} },
    subjects: { value: [] },
    rules: { value: [] },
    history: { value: [] },
    scheduleConfigSave() { calls.lists.push('schedule') },
  })
  return {
    loadAll: page.loadAll, calls, store, config, configReady, configState,
    setPending() { pending = true },
    setInFlight(promise) { page.setInFlight(promise) },
  }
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

await test('保存请求在途时又有改动，卸载后仍把最后一版发回原账套', async () => {
  const first = deferred()
  const second = deferred()
  let count = 0
  const page = makeSaveHarness({
    saveConfig: () => (count++ === 0 ? first.promise : second.promise),
  })
  page.config.taxpayer_id = '第一版'
  const savingFirst = page.flushConfigSave()
  page.config.taxpayer_id = '卸载前最后一版'
  page.markUnmounted()
  await page.flushConfigSave()

  first.resolve({})
  await savingFirst
  assert.equal(page.calls.saves.length, 2)
  assert.deepEqual(page.calls.saves[1], [7, {
    taxpayer_id: '卸载前最后一版',
    output_tax_subject_id: 1,
    input_credit_subject_id: 2,
    output_debit_subject_id: 3,
    input_fallback_subject_id: 4,
    output_fallback_subject_id: 5,
    expected_version: 0,
  }])
  second.resolve({})
  await new Promise((resolve) => setImmediate(resolve))
})

await test('卸载补发不被切换后的只读状态挡住', async () => {
  const page = makeSaveHarness()
  page.config.taxpayer_id = '卸载前最后一版'
  page.store.canWrite = false
  await page.flushConfigSave(true)
  assert.equal(page.calls.saves.length, 1)
  assert.equal(page.calls.saves[0][0], 7)
})

await test('配置加载响应落地前再次核对草稿，不覆盖等待期间的新输入', async () => {
  const config = deferred()
  const page = makeLoadHarness({ getConfig: () => config.promise })
  const loading = page.loadAll()
  page.config.taxpayer_id = '加载期间新输入'
  page.setPending()
  config.resolve({ taxpayer_id: '服务端旧值' })
  await loading

  assert.equal(page.config.taxpayer_id, '加载期间新输入')
  assert.deepEqual(page.calls.lists, ['schedule'])
})

await test('配置未读完时六个字段都不可编辑，避免默认空值被当成用户输入', async () => {
  const matches = PAGE.match(/v-model="config\.[^"]+"[^>]*:disabled="([^"]+)"/g) || []
  assert.equal(matches.length, 6)
  for (const input of matches) assert.match(input, /configReady/)
})

await test('保存失败后期间又改的新内容会重新排队，不被失败的那一趟吞掉', async () => {
  const first = deferred()
  let count = 0
  const page = makeSaveHarness({
    saveConfig: () => (count++ === 0 ? first.promise : Promise.resolve({ version: 2 })),
  })
  page.config.taxpayer_id = '第一版'
  const saving = page.flushConfigSave()
  page.config.taxpayer_id = '失败期间的新一版'
  first.reject(new Error('boom'))
  await saving
  // 新内容与失败的那份不同 → 重新排了定时器
  assert.equal(page.failed().includes('第一版'), true)
  assert.equal(page.calls.saves.length, 1)
  // 让 400ms 定时器到点，把新内容发出去
  await new Promise((resolve) => setTimeout(resolve, 450))
  assert.equal(page.calls.saves.length, 2)
  assert.equal(page.calls.saves[1][1].taxpayer_id, '失败期间的新一版')
})

await test('同样的内容失败后不自动重试', async () => {
  const page = makeSaveHarness({
    saveConfig: async () => { throw new Error('boom') },
  })
  page.config.taxpayer_id = '坏内容'
  await page.flushConfigSave()
  assert.equal(page.calls.saves.length, 1)
  await new Promise((resolve) => setTimeout(resolve, 450))
  assert.equal(page.calls.saves.length, 1)
})

await test('版本冲突（409）停止自动保存，不再拿旧快照覆盖', async () => {
  const err = Object.assign(new Error('conflict'), { response: { status: 409 } })
  const page = makeSaveHarness({ saveConfig: async () => { throw err } })
  page.config.taxpayer_id = '旧快照上的修改'
  await page.flushConfigSave()
  assert.equal(page.conflict(), true)
  assert.match(page.configState.text, /刷新页面/)
  page.config.taxpayer_id = '冲突后又改'
  page.scheduleConfigSave()
  await new Promise((resolve) => setTimeout(resolve, 450))
  assert.equal(page.calls.saves.length, 1)
})

await test('保存成功带回新版本号，下一次保存带着它去核对', async () => {
  const page = makeSaveHarness({ saveConfig: async () => ({ version: 5 }) })
  page.config.taxpayer_id = '第一版'
  await page.flushConfigSave()
  assert.equal(page.calls.saves[0][1].expected_version, 0)
  page.config.taxpayer_id = '第二版'
  await page.flushConfigSave()
  assert.equal(page.calls.saves[1][1].expected_version, 5)
})

await test('loadAll 先等在途保存落地再读配置，不拿提交前的旧值回填', async () => {
  const saving = deferred()
  const order = []
  const page = makeLoadHarness({
    getConfig: async () => {
      order.push('get')
      return { taxpayer_id: '服务端最新', version: 3 }
    },
  })
  page.setInFlight(saving.promise.then(() => { order.push('saved') }))
  const loading = page.loadAll()
  await new Promise((resolve) => setImmediate(resolve))
  assert.deepEqual(order, [], '在途保存没落地就去读了配置')
  saving.resolve({})
  await loading
  assert.deepEqual(order, ['saved', 'get'])
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  invoice_config_save_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
