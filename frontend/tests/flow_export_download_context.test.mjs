/**
 * 流水对账的资金线导出与原件下载。
 *
 * 导出要防重、固定账套/账户/日期范围，失败时保留弹窗；原件下载同时只能
 * 有一趟在途，切账套后的旧失败不能冒充新页面提示。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const VIEW = fs.readFileSync(
  new URL('../src/views/bank/FlowReconciliation.vue', import.meta.url), 'utf8')
const PRINT = fs.readFileSync(
  new URL('../src/api/print.js', import.meta.url), 'utf8')
const { fundLineExportParams } = await import(
  '../src/views/bank/flow_state.js')

function grabFn(name, source = VIEW) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(source)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const open = source.indexOf('{', source.indexOf('(', match.index))
  assert.notEqual(open, -1, `${name} 没有函数体`)
  let depth = 0
  let quote = null
  for (let index = open; index < source.length; index++) {
    const char = source[index]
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
    if (char === '}' && --depth === 0) return source.slice(match.index, index + 1)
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

function makeDownloadFile(options = {}) {
  const calls = { saveBlob: [], errors: [] }
  const source = /export async function downloadFile[\s\S]*?\n}/.exec(PRINT)
  assert.ok(source, 'print.js 里找不到 downloadFile')
  const downloadFile = new Function('deps', `
    const { http, blobDetail, ElMessage, saveBlob, filenameOf } = deps
    ${source[0].replace(/^export\s+/, '')}
    return downloadFile
  `)({
    http: {
      get: options.get || (async () => ({
        headers: { 'content-type': 'application/octet-stream' },
        data: 'book-bytes',
      })),
    },
    blobDetail: options.blobDetail || (async () => null),
    ElMessage: {
      error(message) { calls.errors.push(message) },
    },
    saveBlob: (data, name) => calls.saveBlob.push([data, name]),
    filenameOf: () => null,
  })
  return { downloadFile, calls }
}

function makeExportPage(options = {}) {
  const calls = { downloads: [], errors: [] }
  const state = {
    store: { bookId: 7, currentBook: { name: '甲账套' } },
    exportDialog: {
      open: true,
      account_subject_id: 31,
      range: ['2026-01-01', '2026-01-31'],
      exporting: false,
    },
    leafCashSubjects: {
      value: [{ id: 31, name: '基本户', code: '100201' }, { id: 32, name: '一般户' }],
    },
    activeStatement: { value: { account_subject_id: 31 } },
  }
  const downloadFile = async (...args) => {
    calls.downloads.push(args)
    return options.download ? options.download(...args) : true
  }
  const functions = new Function('deps', `
    const {
      store, exportDialog, leafCashSubjects, activeStatement,
      fundLineExportParams, downloadFile, ElMessage,
    } = deps
    let alive = true
    ${grabFn('openExportDialog')}
    ${grabFn('doExportFundLine')}
    return {
      openExportDialog, doExportFundLine,
      unmount() { alive = false },
    }
  `)({
    ...state,
    fundLineExportParams,
    downloadFile,
    ElMessage: {
      error(message) { calls.errors.push(message) },
    },
  })
  return { ...state, ...functions, calls }
}

function makeOriginalDownloadPage(options = {}) {
  const calls = { downloads: [], errors: [] }
  const state = {
    store: { bookId: 7 },
    downloadingStatementId: { value: null },
  }
  const api = {
    downloadOriginal(...args) {
      calls.downloads.push(args)
      return options.download ? options.download(...args) : Promise.resolve()
    },
  }
  const lifecycle = new Function('deps', `
    const { store, downloadingStatementId, api, ElMessage } = deps
    let alive = true
    ${grabFn('doDownload')}
    return {
      doDownload,
      unmount() { alive = false },
    }
  `)({
    ...state,
    api,
    ElMessage: {
      error(message) { calls.errors.push(message) },
    },
  })
  return { ...state, ...lifecycle, calls }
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

console.log('== 带鉴权下载的成败返回值 ==')

await test('下载成功返回 true 并触发保存', async () => {
  const page = makeDownloadFile()
  assert.equal(await page.downloadFile('/x.xlsx', {}, '导出.xlsx'), true)
  assert.deepEqual(page.calls.saveBlob, [['book-bytes', '导出.xlsx']])
})

await test('HTTP 失败提示后返回 false，调用方能保留弹窗', async () => {
  const page = makeDownloadFile({
    get: async () => { throw { response: {} } },
    blobDetail: async () => '没有可导出的流水',
  })
  assert.equal(await page.downloadFile('/x.xlsx', {}, '导出.xlsx'), false)
  assert.deepEqual(page.calls.errors, ['没有可导出的流水'])
  assert.equal(page.calls.saveBlob.length, 0)
})

await test('接口返回 JSON 说明时提示并返回 false', async () => {
  const page = makeDownloadFile({
    get: async () => ({
      headers: { 'content-type': 'application/json' },
      data: new Blob(['{}']),
    }),
    blobDetail: async () => '账户没有流水',
  })
  assert.equal(await page.downloadFile('/x.xlsx', {}, '导出.xlsx'), false)
  assert.deepEqual(page.calls.errors, ['账户没有流水'])
  assert.equal(page.calls.saveBlob.length, 0)
})

console.log('\n== 资金线导出 ==')

await test('连点导出只发一次，成功后按入口快照关闭弹窗', async () => {
  const reply = deferred()
  const page = makeExportPage({ download: () => reply.promise })
  const first = page.doExportFundLine()
  const second = page.doExportFundLine()
  await second

  assert.equal(page.calls.downloads.length, 1)
  assert.equal(page.exportDialog.exporting, true)
  assert.deepEqual(page.calls.downloads[0], [
    '/books/7/bank-statements/fund-line.xlsx',
    {
      account_subject_id: 31,
      from_date: '2026-01-01',
      to_date: '2026-01-31',
    },
    '甲账套-基本户.xlsx',
  ])

  reply.resolve(true)
  await first
  assert.equal(page.exportDialog.open, false)
  assert.equal(page.exportDialog.exporting, false)
})

await test('导出在途切账套、改账户或改日期，旧结果不关闭当前弹窗', async () => {
  for (const mutate of [
    (page) => { page.store.bookId = 8 },
    (page) => { page.exportDialog.account_subject_id = 32 },
    (page) => { page.exportDialog.range = ['2026-02-01', '2026-02-28'] },
  ]) {
    const reply = deferred()
    const page = makeExportPage({ download: () => reply.promise })
    const running = page.doExportFundLine()
    await waitUntil(() => page.calls.downloads.length === 1, '没有发出导出请求')
    mutate(page)
    reply.resolve(true)
    await running
    assert.equal(page.exportDialog.open, true)
    assert.equal(page.exportDialog.exporting, false)
  }
})

await test('导出失败或异常时保留弹窗，并释放导出状态', async () => {
  const failed = makeExportPage({ download: async () => false })
  await failed.doExportFundLine()
  assert.equal(failed.exportDialog.open, true)
  assert.equal(failed.exportDialog.exporting, false)

  const thrown = makeExportPage({
    download: async () => { throw new Error('保存失败') },
  })
  await thrown.doExportFundLine()
  assert.equal(thrown.exportDialog.open, true)
  assert.equal(thrown.exportDialog.exporting, false)
  assert.deepEqual(thrown.calls.errors, ['导出失败'])
})

await test('导出请求在途离页，不关闭旧弹窗也不提示', async () => {
  const reply = deferred()
  const page = makeExportPage({ download: () => reply.promise })
  const running = page.doExportFundLine()
  await waitUntil(() => page.calls.downloads.length === 1, '没有发出导出请求')

  page.unmount()
  reply.resolve(true)
  await running

  assert.equal(page.exportDialog.open, true)
  assert.equal(page.exportDialog.exporting, false)
  assert.equal(page.calls.errors.length, 0)
})

await test('无账套/无账户/在途时不发导出，在途不能重开弹窗', async () => {
  const page = makeExportPage()
  page.exportDialog.exporting = true
  page.exportDialog.account_subject_id = 32
  page.openExportDialog()
  assert.equal(page.exportDialog.account_subject_id, 32)
  await page.doExportFundLine()
  assert.equal(page.calls.downloads.length, 0)

  page.exportDialog.exporting = false
  page.exportDialog.account_subject_id = null
  await page.doExportFundLine()
  assert.equal(page.calls.downloads.length, 0)

  page.exportDialog.account_subject_id = 31
  page.store.bookId = null
  await page.doExportFundLine()
  assert.equal(page.calls.downloads.length, 0)
})

console.log('\n== 下载对账单原件 ==')

await test('原件下载在途只发一次，完成后释放下载态', async () => {
  const reply = deferred()
  const page = makeOriginalDownloadPage({ download: () => reply.promise })
  const first = page.doDownload({ id: 5, filename: '银行.xlsx' })
  const second = page.doDownload({ id: 6, filename: '另一份.xlsx' })
  await second
  assert.equal(page.calls.downloads.length, 1)
  assert.deepEqual(page.calls.downloads[0], [7, 5, '银行.xlsx'])
  assert.equal(page.downloadingStatementId.value, 5)

  reply.resolve()
  await first
  assert.equal(page.downloadingStatementId.value, null)
})

await test('原件下载等待切账套，旧失败按原账套提示并释放状态', async () => {
  const reply = deferred()
  const page = makeOriginalDownloadPage({ download: () => reply.promise })
  const running = page.doDownload({ id: 5, filename: '银行.xlsx' })
  await waitUntil(() => page.calls.downloads.length === 1, '没有发出下载请求')
  page.store.bookId = 8
  reply.reject(new Error('文件已丢失'))
  await running

  assert.deepEqual(page.calls.errors, ['原账套下载失败：文件已丢失'])
  assert.equal(page.downloadingStatementId.value, null)
})

await test('原件下载当前账套失败直接提示，空目标不发请求', async () => {
  const page = makeOriginalDownloadPage({
    download: async () => { throw new Error('无权限') },
  })
  await page.doDownload({ id: 5, filename: '银行.xlsx' })
  assert.deepEqual(page.calls.errors, ['无权限'])

  await page.doDownload(null)
  page.store.bookId = null
  await page.doDownload({ id: 5, filename: '银行.xlsx' })
  assert.equal(page.calls.downloads.length, 1)
})

await test('原件下载请求在途离页，不显示旧失败也不改旧状态', async () => {
  const reply = deferred()
  const page = makeOriginalDownloadPage({ download: () => reply.promise })
  const running = page.doDownload({ id: 5, filename: '银行.xlsx' })
  await waitUntil(() => page.calls.downloads.length === 1, '没有发出原件下载')

  page.unmount()
  reply.reject(new Error('文件已丢失'))
  await running

  assert.deepEqual(page.calls.errors, [])
  assert.equal(page.downloadingStatementId.value, null)
})

await test('模板在导出/下载在途时禁用相关入口', () => {
  assert.match(VIEW, /<el-button :disabled="exportDialog\.exporting" @click="openExportDialog">/)
  assert.match(VIEW, /v-model="exportDialog\.account_subject_id"[\s\S]{0,80}:disabled="exportDialog\.exporting"/)
  assert.match(VIEW, /v-model="exportDialog\.range"[\s\S]{0,80}:disabled="exportDialog\.exporting"/)
  assert.match(VIEW, /:disabled="!exportDialog\.account_subject_id \|\| exportDialog\.exporting"/)
  assert.match(VIEW, /:disabled="downloadingStatementId !== null"/)
  assert.match(VIEW, /:loading="downloadingStatementId === row\.id"/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
