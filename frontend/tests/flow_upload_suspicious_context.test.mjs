/**
 * 流水对账：上传对账单与存疑凭证加载的上下文守卫。
 *
 * 上传请求在途或刷新途中切换账套/期间，旧结果只能完成原账套写入，
 * 不能清掉新页面选择、切换当前期间或回填旧状态；存疑凭证连点或切账套时
 * 也要由独立代次拦住旧响应与旧失败。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const VIEW = fs.readFileSync(
  new URL('../src/views/bank/FlowReconciliation.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(VIEW)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const open = VIEW.indexOf('{', VIEW.indexOf('(', match.index))
  assert.notEqual(open, -1, `${name} 没有函数体`)
  let depth = 0
  let quote = null
  for (let index = open; index < VIEW.length; index++) {
    const char = VIEW[index]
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
    if (char === '}' && --depth === 0) return VIEW.slice(match.index, index + 1)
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

async function waitUntil(predicate, message) {
  for (let attempt = 0; attempt < 40; attempt++) {
    if (predicate()) return
    await new Promise((resolve) => setImmediate(resolve))
  }
  assert.fail(message)
}

function makeLatestLoad() {
  let seq = 0
  const loading = { value: false }
  const run = async (task) => {
    const mine = ++seq
    loading.value = true
    try {
      const value = await task()
      return mine === seq ? value : null
    } catch (error) {
      if (mine !== seq) return null
      throw error
    } finally {
      if (mine === seq) loading.value = false
    }
  }
  return {
    loading,
    run,
    isStale: (value) => value === null,
    invalidate: () => { seq++; loading.value = false },
  }
}

function makeUploadPage(options = {}) {
  const reply = options.reply || deferred()
  const file = options.file || { name: '银行流水.xlsx' }
  const calls = {
    uploads: [], loadAll: 0, resets: 0, switches: 0,
    successes: [], infos: [], warnings: [], errors: [],
  }
  const state = {
    store: { bookId: 7, periodId: 11, canWrite: true },
    uploading: { value: false },
    statementBusy: { value: false },
    canUpload: { value: true },
    pickedFile: { value: file },
    uploadForm: { account_subject_id: 31 },
    current: { value: { id: 99 } },
    statements: { value: [{ id: 99 }] },
    visibleStatements: { value: [{ id: 99 }] },
    tab: { value: 'rules' },
  }
  const api = {
    uploadStatement(...args) {
      calls.uploads.push(args)
      return options.upload ? options.upload(...args) : reply.promise
    },
  }
  const loadAll = async () => {
    calls.loadAll++
    if (options.loadAll) await options.loadAll()
  }
  const lifecycle = new Function('deps', `
    const {
      store, uploading, statementBusy, canUpload, pickedFile, uploadForm, api,
      ElMessage, loadAll, current, statements, visibleStatements,
      resetManualMapping, switchToStatementPeriod, tab,
    } = deps
    let alive = true
    ${grabFn('doUpload')}
    return {
      doUpload,
      unmount() { alive = false },
    }
  `)({
    ...state,
    api,
    ElMessage: {
      success(message) { calls.successes.push(message) },
      info(message) { calls.infos.push(message) },
      warning(message) { calls.warnings.push(message) },
      error(message) { calls.errors.push(message) },
    },
    loadAll,
    resetManualMapping() { calls.resets++ },
    async switchToStatementPeriod() { calls.switches++ },
  })
  return {
    ...state, api, ...lifecycle, calls, file, reply,
  }
}

function makeSuspiciousPage(handler) {
  const requests = []
  const errors = []
  const latest = makeLatestLoad()
  const state = {
    store: { bookId: 7 },
    suspicious: { value: { groups: ['原存疑凭证'] } },
    loadingSuspicious: latest.loading,
  }
  const api = {
    getSuspiciousVouchers(bookId) {
      requests.push(bookId)
      return handler(bookId)
    },
  }
  const lifecycle = new Function('deps', `
    const {
      store, suspicious, api, runSuspiciousLoad, isSuspiciousStale,
      ElMessage,
    } = deps
    let alive = true
    ${grabFn('loadSuspicious')}
    return {
      loadSuspicious,
      unmount() { alive = false },
    }
  `)({
    ...state,
    api,
    runSuspiciousLoad: latest.run,
    isSuspiciousStale: latest.isStale,
    ElMessage: {
      error(message) { errors.push(message) },
    },
  })
  return {
    ...state, api, ...lifecycle, requests, errors,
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
    console.log(`  FAIL ${name}: ${error.message}`)
    fail++
  }
}

console.log('== 上传对账单 ==')

await test('连点上传只提交一次，成功后才清空当前文件与科目', async () => {
  const reply = deferred()
  const page = makeUploadPage({ reply })

  const first = page.doUpload()
  const second = page.doUpload()
  await second

  assert.equal(page.calls.uploads.length, 1)
  assert.deepEqual(page.calls.uploads[0], [7, page.file, 31])
  assert.equal(page.uploading.value, true)
  assert.equal(page.pickedFile.value, page.file)
  assert.equal(page.uploadForm.account_subject_id, 31)

  page.statements.value = [{ id: 2 }]
  page.visibleStatements.value = [{ id: 2 }]
  reply.resolve({ id: 2, row_count: 5 })
  await first

  assert.equal(page.uploading.value, false)
  assert.equal(page.pickedFile.value, null)
  assert.equal(page.uploadForm.account_subject_id, null)
  assert.equal(page.calls.loadAll, 1)
  assert.equal(page.current.value.id, 2)
  assert.equal(page.calls.resets, 1)
  assert.match(page.calls.successes.join('\n'), /已解析 5 行/)
  assert.equal(page.tab.value, 'statements')
})

await test('上传在途切账套，不刷新也不覆盖新页面状态', async () => {
  const reply = deferred()
  const page = makeUploadPage({ reply })
  const running = page.doUpload()
  await waitUntil(() => page.calls.uploads.length === 1, '没有发出上传请求')

  const newFile = { name: '新账套.xlsx' }
  const newCurrent = { id: 88 }
  page.store.bookId = 8
  page.pickedFile.value = newFile
  page.uploadForm.account_subject_id = 77
  page.current.value = newCurrent
  page.tab.value = 'rows'
  reply.resolve({ id: 2, row_count: 5 })
  await running

  assert.deepEqual(page.calls.uploads[0], [7, page.file, 31])
  assert.equal(page.calls.loadAll, 0)
  assert.equal(page.pickedFile.value, newFile)
  assert.equal(page.uploadForm.account_subject_id, 77)
  assert.equal(page.current.value, newCurrent)
  assert.equal(page.calls.resets, 0)
  assert.equal(page.calls.switches, 0)
  assert.equal(page.tab.value, 'rows')
  assert.match(page.calls.successes.join('\n'), /原账套的对账单已解析 5 行/)
  assert.equal(page.uploading.value, false)
})

await test('上传在途切期间，不抢回当前期间也不清掉新选择', async () => {
  const reply = deferred()
  const page = makeUploadPage({ reply })
  const running = page.doUpload()
  await waitUntil(() => page.calls.uploads.length === 1, '没有发出上传请求')

  page.store.periodId = 12
  page.pickedFile.value = { name: '新期间.xlsx' }
  page.current.value = { id: 77 }
  reply.resolve({ id: 2, row_count: 3 })
  await running

  assert.equal(page.calls.loadAll, 0)
  assert.equal(page.current.value.id, 77)
  assert.equal(page.pickedFile.value.name, '新期间.xlsx')
  assert.equal(page.calls.switches, 0)
  assert.match(page.calls.successes.join('\n'), /原对账单已解析 3 行/)
  assert.equal(page.uploading.value, false)
})

await test('上传成功后刷新途中切账套，旧响应不落 current/手动映射/页签', async () => {
  const reply = deferred()
  const loadAllReply = deferred()
  const page = makeUploadPage({
    reply,
    loadAll: () => loadAllReply.promise,
  })
  const running = page.doUpload()
  await waitUntil(() => page.calls.uploads.length === 1, '没有发出上传请求')
  reply.resolve({ id: 2, row_count: 4 })
  await waitUntil(() => page.calls.loadAll === 1, '没有开始刷新')

  assert.equal(page.pickedFile.value, null)
  assert.equal(page.uploadForm.account_subject_id, null)
  const newCurrent = { id: 66 }
  page.store.bookId = 8
  page.current.value = newCurrent
  loadAllReply.resolve()
  await running

  assert.equal(page.current.value, newCurrent)
  assert.equal(page.calls.resets, 0)
  assert.equal(page.calls.switches, 0)
  assert.equal(page.tab.value, 'rules')
  assert.equal(page.uploading.value, false)
})

await test('上传失败时按请求账套提示并释放重入锁', async () => {
  const reply = deferred()
  const page = makeUploadPage({ reply })
  const running = page.doUpload()
  await waitUntil(() => page.calls.uploads.length === 1, '没有发出上传请求')

  page.store.bookId = 8
  reply.reject({ response: { data: { detail: '解析失败' } } })
  await running

  assert.deepEqual(page.calls.errors, ['原账套上传失败：解析失败'])
  assert.equal(page.uploading.value, false)
  assert.equal(page.calls.loadAll, 0)
})

await test('只读、无账套、缺文件/科目或在途时不发上传', async () => {
  const page = makeUploadPage()
  page.store.canWrite = false
  await page.doUpload()
  assert.equal(page.calls.uploads.length, 0)

  page.store.canWrite = true
  page.store.bookId = null
  await page.doUpload()
  assert.equal(page.calls.uploads.length, 0)

  page.store.bookId = 7
  page.canUpload.value = false
  await page.doUpload()
  assert.equal(page.calls.uploads.length, 0)

  page.canUpload.value = true
  page.pickedFile.value = null
  await page.doUpload()
  assert.equal(page.calls.uploads.length, 0)

  page.pickedFile.value = page.file
  page.uploadForm.account_subject_id = null
  await page.doUpload()
  assert.equal(page.calls.uploads.length, 0)

  page.uploadForm.account_subject_id = 31
  page.uploading.value = true
  await page.doUpload()
  assert.equal(page.calls.uploads.length, 0)
  assert.equal(page.uploading.value, true)
})

await test('行写入或整份对账单操作在途时不开始上传', async () => {
  const page = makeUploadPage()
  page.statementBusy.value = true

  await page.doUpload()

  assert.equal(page.calls.uploads.length, 0)
  assert.equal(page.uploading.value, false)
})

await test('上传在途时模板控件禁用且不接受新文件', () => {
  assert.match(VIEW, /v-model="uploadForm\.account_subject_id"[\s\S]{0,80}:disabled="!store\.canWrite \|\| uploading"/)
  assert.match(VIEW, /:disabled="!store\.canWrite \|\| uploading"[\s\S]{0,80}:on-change="onFile"/)
  assert.match(VIEW, /:disabled="!store\.canWrite \|\| !canUpload \|\| statementBusy"/)
  assert.match(VIEW, /function onFile\(file\) \{\s*if \(uploading\.value \|\| !store\.canWrite\) return/)
})

await test('上传请求在途离页，不刷新、改旧选择或提示', async () => {
  const reply = deferred()
  const page = makeUploadPage({ reply })
  const running = page.doUpload()
  await waitUntil(() => page.calls.uploads.length === 1, '没有发出上传请求')

  page.unmount()
  reply.resolve({ id: 2, row_count: 5 })
  await running

  assert.equal(page.calls.loadAll, 0)
  assert.equal(page.calls.resets, 0)
  assert.equal(page.calls.switches, 0)
  assert.equal(page.pickedFile.value, page.file)
  assert.equal(page.uploadForm.account_subject_id, 31)
  assert.equal(page.current.value.id, 99)
  assert.equal(page.tab.value, 'rules')
  assert.equal(page.calls.successes.length, 0)
  assert.equal(page.calls.infos.length, 0)
  assert.equal(page.uploading.value, false)
})

console.log('\n== 存疑凭证加载 ==')

await test('同账套连拉存疑清单时，先发后到的旧响应不覆盖新结果', async () => {
  const oldReply = deferred()
  const newReply = deferred()
  let call = 0
  const page = makeSuspiciousPage(() => (call++ === 0 ? oldReply.promise : newReply.promise))
  const oldRun = page.loadSuspicious()
  const newRun = page.loadSuspicious()
  assert.deepEqual(page.requests, [7, 7])
  assert.equal(page.loadingSuspicious.value, true)

  newReply.resolve({ groups: ['新结果'] })
  await newRun
  assert.deepEqual(page.suspicious.value.groups, ['新结果'])
  oldReply.resolve({ groups: ['旧结果'] })
  await oldRun

  assert.deepEqual(page.suspicious.value.groups, ['新结果'])
  assert.equal(page.loadingSuspicious.value, false)
})

await test('存疑清单在途切账套，旧响应不覆盖新账套已回填的清单', async () => {
  const oldReply = deferred()
  const newReply = deferred()
  let call = 0
  const page = makeSuspiciousPage(() => (call++ === 0 ? oldReply.promise : newReply.promise))
  const oldRun = page.loadSuspicious()
  page.store.bookId = 8
  const newRun = page.loadSuspicious()
  assert.deepEqual(page.requests, [7, 8])

  newReply.resolve({ groups: ['新账套'] })
  await newRun
  oldReply.resolve({ groups: ['旧账套'] })
  await oldRun

  assert.deepEqual(page.suspicious.value.groups, ['新账套'])
  assert.equal(page.loadingSuspicious.value, false)
})

await test('存疑清单切账套后旧失败不弹错也不清当前状态', async () => {
  const oldReply = deferred()
  const page = makeSuspiciousPage(() => oldReply.promise)
  const running = page.loadSuspicious()
  const current = { groups: ['新页面'] }
  page.store.bookId = 8
  page.suspicious.value = current
  oldReply.reject({ response: { data: { detail: '旧账套失败' } } })
  await running

  assert.equal(page.suspicious.value, current)
  assert.deepEqual(page.errors, [])
  assert.equal(page.loadingSuspicious.value, false)
})

await test('存疑清单当前账套失败仍报错并释放加载态', async () => {
  const reply = deferred()
  const page = makeSuspiciousPage(() => reply.promise)
  const running = page.loadSuspicious()
  assert.equal(page.loadingSuspicious.value, true)
  reply.reject({ response: { data: { detail: '加载存疑凭证失败-detail' } } })
  await running

  assert.deepEqual(page.errors, ['加载存疑凭证失败-detail'])
  assert.equal(page.loadingSuspicious.value, false)
})

await test('存疑清单请求在途离页，不回填旧页也不提示', async () => {
  const reply = deferred()
  const page = makeSuspiciousPage(() => reply.promise)
  const running = page.loadSuspicious()

  page.unmount()
  reply.resolve({ groups: ['离页后返回'] })
  await running

  assert.deepEqual(page.suspicious.value.groups, ['原存疑凭证'])
  assert.deepEqual(page.errors, [])
  assert.equal(page.loadingSuspicious.value, false)
})

await test('存疑清单接入独立守卫并固定入口账套', () => {
  assert.match(VIEW, /useLatestLoad\('bank\/suspicious'\)/)
  assert.match(VIEW, /async function loadSuspicious\(\) \{\s*const bookId = store\.bookId/)
  assert.match(VIEW, /api\.getSuspiciousVouchers\(bookId\)/)
  assert.match(VIEW, /isSuspiciousStale\(data\) \|\| store\.bookId !== bookId/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
