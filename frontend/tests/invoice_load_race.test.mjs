/**
 * 发票导入页的全量回填守卫。
 *
 * 本页不随会计期间重挂；连续切期间会并发发出多次 loadAll。先发后回的旧期间
 * 响应如果继续写状态，就会把当前期间的配置、规则和批次全部换回去。
 */
import { createServer } from 'vite'
import test, { after } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const VIEW = fs.readFileSync(
  new URL('../src/views/voucher/InvoiceImport.vue', import.meta.url), 'utf8')

const server = await createServer({
  root: ROOT, logLevel: 'error',
  server: { middlewareMode: true },
  optimizeDeps: { noDiscovery: true, include: [] },
})
const { useLatestLoad } = await server.ssrLoadModule('/src/composables/useLatestLoad.js')
after(() => server.close())

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(VIEW)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const start = match.index
  let index = VIEW.indexOf('(', start)
  let depth = 0
  for (; index < VIEW.length; index++) {
    if (VIEW[index] === '(') depth++
    else if (VIEW[index] === ')' && --depth === 0) break
  }
  index = VIEW.indexOf('{', index)
  depth = 0
  for (; index < VIEW.length; index++) {
    if (VIEW[index] === '{') depth++
    else if (VIEW[index] === '}' && --depth === 0) break
  }
  const source = VIEW.slice(start, index + 1)
  assert.ok(source.endsWith('}'), `${name} 的函数体没有配平`)
  return source
}

const LOAD_ALL_SRC = grabFn('loadAll')
const COMMIT_SRC = grabFn('commit')
const DISCARD_SRC = grabFn('discard')

function deferred() {
  let resolve
  const promise = new Promise(done => { resolve = done })
  return { promise, resolve }
}

function harness(listBatches) {
  const latest = useLatestLoad('invoice/page-test')
  const deps = {
    store: { bookId: 1 },
    configReady: { value: true },
    configHasPending: () => false,
    config: {},
    configState: { text: '', cls: '' },
    configSnapshot: () => '',
    scheduleConfigSave: () => {},
    uploadLimits: { value: {} },
    subjects: { value: [] },
    rules: { value: [] },
    history: { value: [] },
    unmatchedRows: { value: [] },
    subjectYear: { value: 2026 },
    periodParams: { value: { id: 1, year: 2026, month: 1 } },
    tab: { value: 'batches' },
    runPageLoad: latest.run,
    isPageLoadStale: latest.isStale,
    invoiceApi: {
      getConfig: async () => ({ taxpayer_id: 'A' }),
      listRules: async () => [],
      listBatches,
      getLimits: async () => null,
      unmatchedInvoices: async () => [],
    },
    subjectApi: {
      subjectFlat: async () => [],
    },
  }
  const loadAll = new Function('deps', `
    const {
      store, configReady, configHasPending, config, configState, configSnapshot,
      scheduleConfigSave, uploadLimits, subjects, rules, history, unmatchedRows,
      subjectYear, periodParams, tab, runPageLoad, isPageLoadStale,
      invoiceApi, subjectApi,
    } = deps
    let knownConfig = null
    let configVersion = null
    let configConflict = false
    let configInFlight = null
    let unmatchedSeq = 0
    ${LOAD_ALL_SRC}
    return loadAll
  `)(deps)
  return { ...deps, loadAll }
}

test('连续切期间时，先发后回的旧期间响应不能覆盖当前批次', async () => {
  assert.match(VIEW, /useLatestLoad\('invoice\/page'\)/)
  assert.match(LOAD_ALL_SRC, /const loaded = await runPageLoad\(/)
  assert.match(LOAD_ALL_SRC, /if \(isPageLoadStale\(loaded\)\) return/)
  assert.match(VIEW, /invalidatePageLoad\(\)/)

  const oldPeriod = deferred()
  const newPeriod = deferred()
  const page = harness(
    (_bookId, params) => (params.id === 1 ? oldPeriod.promise : newPeriod.promise),
  )
  page.configReady.value = false

  const oldRun = page.loadAll()
  page.periodParams.value = { id: 2, year: 2026, month: 2 }
  const newRun = page.loadAll()

  newPeriod.resolve([{ id: 'new-period' }])
  await newRun
  assert.deepEqual(page.history.value, [{ id: 'new-period' }])
  assert.equal(page.configReady.value, true)

  oldPeriod.resolve([{ id: 'old-period' }])
  await oldRun
  assert.deepEqual(page.history.value, [{ id: 'new-period' }])
  assert.equal(page.configReady.value, true)
})

test('标签切换前发出的旧回填不覆盖新标签的未匹配清单', () => {
  assert.match(
    LOAD_ALL_SRC,
    /if \(activeTab === tab\.value && unmatchedSeqAtStart === unmatchedSeq\) \{\s*unmatchedRows\.value = misses \|\| \[\]/
  )
})

function commitHarness({ confirm, commitBatch, loadAll }) {
  const said = { success: [], warning: [], error: [] }
  const committing = { value: false }
  const discarding = { value: false }
  const previewing = { value: false }
  const ignoringId = { value: null }
  const reparsingId = { value: null }
  const savingDateId = { value: null }
  const batchMutationBusy = {
    get value() {
      return committing.value || discarding.value || previewing.value
        || ignoringId.value !== null || reparsingId.value !== null
        || savingDateId.value !== null
    },
  }
  const deps = {
    store: { bookId: 1 },
    batch: { value: { id: 10, ready_count: 2 } },
    committing,
    batchMutationBusy,
    invoiceApi: { commitBatch },
    loadAll,
    ElMessageBox: { confirm },
    ElMessage: {
      success: text => said.success.push(text),
      warning: text => said.warning.push(text),
      error: text => said.error.push(text),
    },
  }
  const commit = new Function('deps', `
    const {
      store, batch, committing, batchMutationBusy, invoiceApi, loadAll,
      ElMessageBox, ElMessage,
    } = deps
    ${COMMIT_SRC}
    return commit
  `)(deps)
  return { ...deps, said, commit }
}

test('确认生成期间换账套，点确认后不再提交旧批次', async () => {
  const answer = deferred()
  let calls = 0
  const page = commitHarness({
    confirm: () => answer.promise,
    commitBatch: async () => { calls++ },
    loadAll: async () => {},
  })

  const request = page.commit()
  page.store.bookId = 2
  answer.resolve()
  await request

  assert.equal(calls, 0)
  assert.equal(page.committing.value, false)
})

test('确认框打开时再点确认不重复弹窗，也不重复提交', async () => {
  const answer = deferred()
  let confirms = 0
  let calls = 0
  const page = commitHarness({
    confirm: () => {
      confirms++
      return answer.promise
    },
    commitBatch: async () => { calls++ },
    loadAll: async () => {},
  })

  const first = page.commit()
  const second = page.commit()
  assert.equal(confirms, 1)
  assert.equal(page.committing.value, true)

  answer.resolve()
  await Promise.all([first, second])
  assert.equal(calls, 1)
  assert.equal(page.committing.value, false)
})

test('凭证已生成但列表刷新失败时，清掉已完成批次并单独警告', async () => {
  const page = commitHarness({
    confirm: async () => {},
    commitBatch: async () => {},
    loadAll: async () => { throw new Error('refresh failed') },
  })

  await page.commit()

  assert.equal(page.batch.value, null)
  assert.equal(page.said.success.length, 1)
  assert.equal(page.said.error.length, 0)
  assert.match(page.said.warning[0], /凭证已生成，但批次列表刷新失败/)
  assert.equal(page.committing.value, false)
})

test('作废也固定发起账套与批次，并在服务端成功后先清本地批次再刷新', () => {
  assert.match(DISCARD_SRC, /const bookId = store\.bookId/)
  assert.match(DISCARD_SRC, /const batchId = current\.id/)
  assert.match(DISCARD_SRC, /store\.bookId !== bookId \|\| batch\.value\?\.id !== batchId/)
  assert.match(DISCARD_SRC, /invoiceApi\.discardBatch\(bookId, batchId\)/)
  assert.match(DISCARD_SRC, /newBatch\(\)[\s\S]*await loadAll\(\)/)
  assert.match(DISCARD_SRC, /批次已作废，但列表刷新失败/)
})
