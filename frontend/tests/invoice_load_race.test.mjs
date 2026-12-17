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
  assert.match(LOAD_ALL_SRC, /if \(activeTab === tab\.value\) unmatchedRows\.value = misses \|\| \[\]/)
})
