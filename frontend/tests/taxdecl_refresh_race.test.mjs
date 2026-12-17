/**
 * 税务申报比对页的加载守卫。
 *
 * 上传、保存科目设置、切账套与首次进入都会触发 refresh；它们可以并发在途。
 * 先发后回的旧响应不能把当前账套的差异清单覆盖掉。
 */
import { createServer } from 'vite'
import test, { after } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const VIEW = fs.readFileSync(
  new URL('../src/views/tax/TaxDeclarationView.vue', import.meta.url), 'utf8')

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

const REFRESH_SRC = grabFn('refresh')
const LOAD_SETTINGS_SRC = grabFn('loadSettings')
const SAVE_SETTINGS_SRC = grabFn('saveSettings')
const FOLDER_UPLOAD_SRC = grabFn('onFolderPicked')
const REMOVE_SRC = grabFn('doRemove')

function deferred() {
  let resolve
  const promise = new Promise(done => { resolve = done })
  return { promise, resolve }
}

function harness(listDeclarations, compareBook) {
  const latest = useLatestLoad('taxdecl/refresh-test')
  const deps = {
    store: { bookId: 1 },
    declarations: { value: [] },
    result: { value: { rows: [], notices: [], book_name: '' } },
    loaded: { value: false },
    loadError: latest.error,
    loading: latest.loading,
    run: latest.run,
    isStale: latest.isStale,
    invalidate: latest.invalidate,
    errorText: (_error, fallback) => fallback,
    listDeclarations,
    compareBook,
  }
  const refresh = new Function('deps', `
    const {
      store, declarations, result, loaded, loadError, loading,
      run, isStale, invalidate, errorText, listDeclarations, compareBook,
    } = deps
    ${REFRESH_SRC}
    return refresh
  `)(deps)
  return { ...deps, refresh }
}

test('refresh 接入 useLatestLoad，旧响应不能覆盖新账套', async () => {
  assert.match(VIEW, /useLatestLoad\('taxdecl\/refresh'\)/)
  assert.match(REFRESH_SRC, /await run\(/)
  assert.match(REFRESH_SRC, /if \(isStale\(settled\)\) return/)

  const oldLists = deferred()
  const oldCompare = deferred()
  const newLists = deferred()
  const newCompare = deferred()
  const page = harness(
    (bookId) => (bookId === 1 ? oldLists.promise : newLists.promise),
    (bookId) => (bookId === 1 ? oldCompare.promise : newCompare.promise),
  )

  const oldRun = page.refresh()
  page.store.bookId = 2
  const newRun = page.refresh()

  newLists.resolve({ items: [{ id: 2 }] })
  newCompare.resolve({ rows: [{ item: '新账套' }], notices: [], book_name: 'B' })
  await newRun
  assert.deepEqual(page.declarations.value, [{ id: 2 }])
  assert.equal(page.result.value.book_name, 'B')

  oldLists.resolve({ items: [{ id: 1 }] })
  oldCompare.resolve({ rows: [{ item: '旧账套' }], notices: [], book_name: 'A' })
  await oldRun

  assert.deepEqual(page.declarations.value, [{ id: 2 }])
  assert.equal(page.result.value.book_name, 'B')
  assert.equal(page.loaded.value, true)
  assert.equal(page.loading.value, false)
})

function settingsHarness(getAccountSettings) {
  const latest = useLatestLoad('taxdecl/settings-test')
  const deps = {
    store: { bookId: 1 },
    settingsYear: { value: 2024 },
    settingsPayload: { value: {} },
    settingsDraft: { value: [] },
    subjectTreeYear: { value: null },
    subjectOptions: { value: [] },
    settingsLoading: latest.loading,
    runSettingsLoad: latest.run,
    isSettingsStale: latest.isStale,
    invalidateSettings: latest.invalidate,
    getAccountSettings,
    loadSubjectOptions: async (_bookId, year) => ({ year, items: [] }),
    buildSettingsDraft: (payload) => payload.items,
  }
  const loadSettings = new Function('deps', `
    const {
      store, settingsYear, settingsPayload, settingsDraft, subjectTreeYear,
      subjectOptions, settingsLoading, runSettingsLoad, isSettingsStale,
      invalidateSettings, getAccountSettings, loadSubjectOptions,
      buildSettingsDraft,
    } = deps
    ${LOAD_SETTINGS_SRC}
    return loadSettings
  `)(deps)
  return { ...deps, loadSettings }
}

test('科目设置连续切年后，旧年度响应不能覆盖当前草稿', async () => {
  assert.match(VIEW, /useLatestLoad\('taxdecl\/settings'\)/)
  assert.match(LOAD_SETTINGS_SRC, /await runSettingsLoad\(/)
  assert.match(LOAD_SETTINGS_SRC, /if \(isSettingsStale\(loadedSettings\)\) return/)

  const oldYear = deferred()
  const newYear = deferred()
  const page = settingsHarness(
    (bookId, year) => (bookId === 1 && year === 2024 ? oldYear.promise : newYear.promise),
  )
  const oldRun = page.loadSettings()
  page.settingsYear.value = 2025
  const newRun = page.loadSettings()

  newYear.resolve({ year: 2025, years: [2024, 2025], items: ['2025'] })
  await newRun
  assert.deepEqual(page.settingsDraft.value, ['2025'])

  oldYear.resolve({ year: 2024, years: [2024, 2025], items: ['2024'] })
  await oldRun
  assert.deepEqual(page.settingsDraft.value, ['2025'])
  assert.equal(page.settingsPayload.value.year, 2025)
})

test('批量上传与确认删除固定发起时的账套，中途换账套不串账', () => {
  assert.match(FOLDER_UPLOAD_SRC, /const bookId = store\.bookId/)
  assert.match(FOLDER_UPLOAD_SRC, /uploadDeclaration\(bookId, file\)/)
  assert.doesNotMatch(FOLDER_UPLOAD_SRC, /uploadDeclaration\(store\.bookId/)
  assert.match(REMOVE_SRC, /const bookId = store\.bookId/)
  assert.match(REMOVE_SRC, /const declarationId = row\.id/)
  assert.match(REMOVE_SRC, /if \(store\.bookId !== bookId\) return/)
  assert.match(REMOVE_SRC, /removeDeclaration\(bookId, declarationId\)/)
  assert.doesNotMatch(REMOVE_SRC, /removeDeclaration\(store\.bookId/)
})

test('科目设置加载期间禁止把上一档草稿保存到新年度', () => {
  assert.match(VIEW, /:disabled="settingsLoading \|\| !settingsChanged \|\| savingSettings"/)
  assert.match(SAVE_SETTINGS_SRC, /if \(settingsLoading\.value \|\| savingSettings\.value\) return/)
})
