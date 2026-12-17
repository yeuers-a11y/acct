/**
 * 发票上传与后台解析轮询的账套上下文。
 *
 * upload() 之前没有重入锁与账套快照：双击会重复提交同一批文件；
 * 等待期间切账套后仍把原批次写进新页面并启动轮询。pollBatch() 每跳
 * 都重新读 store.bookId，在途切账套后下一跳会拿新账套去查旧批次号。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const VIEW = fs.readFileSync(
  new URL('../src/views/voucher/InvoiceImport.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(VIEW)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const openParen = VIEW.indexOf('(', match.index)
  let pdepth = 0
  let closeParen = -1
  for (let i = openParen; i < VIEW.length; i++) {
    if (VIEW[i] === '(') pdepth++
    else if (VIEW[i] === ')' && --pdepth === 0) { closeParen = i; break }
  }
  assert.ok(closeParen > 0, `${name} 的参数列表没配平`)
  const open = VIEW.indexOf('{', closeParen)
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

function makeUploadHarness(handlers = {}) {
  const calls = { uploads: [], polls: [], loads: 0, successes: [], cleared: 0 }
  const state = {
    uploading: { value: false },
    files: { value: [{ name: 'a.pdf', size: 1 }, { name: 'b.pdf', size: 2 }] },
    skipped: { value: ['x.jpg'] },
    store: { bookId: 7, canWrite: true },
    batch: { value: null },
    invoiceApi: {
      uploadBatch(bookId, files) {
        calls.uploads.push([bookId, files.map((f) => f.name)])
        return (handlers.upload || (async () => ({ id: 55, status: 'PARSING' })))(
          bookId, files)
      },
    },
  }
  const load = new Function('deps', `
    const { uploading, files, skipped, store, batch, invoiceApi,
      ElMessage, startBatchPolling, loadAll, clearFiles } = deps
    let uploadSeq = 0
    let viewAlive = true
    ${grabFn('upload')}
    return { upload, unmount() { viewAlive = false } }
  `)({
    ...state,
    ElMessage: { success: (text) => calls.successes.push(text) },
    startBatchPolling: (id) => calls.polls.push(id),
    loadAll: async () => { calls.loads++ },
    clearFiles: () => { calls.cleared++; state.files.value = []; state.skipped.value = [] },
  })
  return { ...state, calls, upload: load.upload, unmount: load.unmount }
}

console.log('== 发票上传上下文 ==')

await test('上传在途连点只发一趟，结束后恢复', async () => {
  const gate = deferred()
  const page = makeUploadHarness({ upload: () => gate.promise })
  const running = page.upload()
  assert.equal(page.uploading.value, true)
  assert.equal(await page.upload(), false)
  assert.equal(page.calls.uploads.length, 1)
  gate.resolve({ id: 55, status: 'PARSING' })
  assert.equal(await running, true)
  assert.equal(page.uploading.value, false)
  assert.deepEqual(page.calls.polls, [55])
  assert.equal(page.calls.loads, 1)
  assert.equal(page.batch.value.id, 55)
})

await test('上传在途又选入新文件：只清已上传的那批，保留新选的', async () => {
  const gate = deferred()
  const page = makeUploadHarness({ upload: () => gate.promise })
  const original = page.files.value.slice()
  const running = page.upload()
  const extra = { name: 'c.pdf', size: 3 }
  page.files.value = [...page.files.value, extra]
  gate.resolve({ id: 55, status: 'PARSING' })
  assert.equal(await running, true)
  assert.deepEqual(page.files.value, [extra])
  assert.deepEqual(page.skipped.value, ['x.jpg'])
  assert.deepEqual(page.calls.uploads[0], [7, ['a.pdf', 'b.pdf']])
  assert.ok(original.length === 2)
})

await test('上传在途切账套：只提示原账套，不写批次、不启轮询、不刷新新账套', async () => {
  const gate = deferred()
  const page = makeUploadHarness({ upload: () => gate.promise })
  const running = page.upload()
  page.store.bookId = 8
  gate.resolve({ id: 55, status: 'PARSING' })
  assert.equal(await running, false)
  assert.equal(page.batch.value, null)
  assert.equal(page.calls.polls.length, 0)
  assert.equal(page.calls.loads, 0)
  assert.equal(page.calls.successes.includes('原账套已上传，正在后台解析'), true)
  assert.equal(page.uploading.value, false)
})

await test('上传请求在途离开页面，成功返回也不写旧页或启动轮询', async () => {
  const gate = deferred()
  const page = makeUploadHarness({ upload: () => gate.promise })
  const running = page.upload()
  page.unmount()
  gate.resolve({ id: 55, status: 'PARSING' })

  assert.equal(await running, false)
  assert.equal(page.batch.value, null)
  assert.equal(page.calls.polls.length, 0)
  assert.equal(page.calls.loads, 0)
  assert.deepEqual(page.calls.successes, [])
})

await test('没有文件或只读账号不发上传请求', async () => {
  const empty = makeUploadHarness()
  empty.files.value = []
  assert.equal(await empty.upload(), false)
  assert.equal(empty.calls.uploads.length, 0)

  const readonly = makeUploadHarness()
  readonly.store.canWrite = false
  assert.equal(await readonly.upload(), false)
  assert.equal(readonly.calls.uploads.length, 0)
})

console.log('')
console.log('== 后台解析轮询上下文 ==')

function makePollHarness(handlers = {}) {
  const calls = { gets: [], timers: [], loads: 0, errors: [], successes: [], warnings: [] }
  const state = {
    store: { bookId: 7 },
    batch: { value: { id: 55 } },
    invoiceApi: {
      getBatch(bookId, id) {
        calls.gets.push([bookId, id])
        return (handlers.getBatch || (async () => ({ id, status: 'PARSING' })))(
          bookId, id)
      },
    },
  }
  const timers = new Map()
  let nextTimer = 1
  const deps = {
    ...state,
    ElMessage: {
      error: (text) => calls.errors.push(text),
      success: (text) => calls.successes.push(text),
      warning: (text) => calls.warnings.push(text),
    },
    loadAll: async () => { calls.loads++ },
    setTimeout: (fn, ms) => {
      const id = nextTimer++
      timers.set(id, { fn, ms })
      calls.timers.push({ ms })
      return id
    },
    clearTimeout: (id) => { timers.delete(id) },
  }
  const out = new Function('deps', `
    const { store, batch, invoiceApi, ElMessage, loadAll, setTimeout, clearTimeout } = deps
    let batchPollTimer = null
    let pollingBatchId = null
    let viewAlive = true
    ${grabFn('stopBatchPolling')}
    ${grabFn('pollBatch')}
    return {
      pollBatch, stopBatchPolling,
      startPolling: (id) => { pollingBatchId = id },
      pollingId: () => pollingBatchId,
      unmount() { viewAlive = false },
    }
  `)(deps)
  return { ...state, calls, timers, ...out }
}

await test('轮询在途切账套：不写批次、停止轮询、不再排下一跳', async () => {
  const gate = deferred()
  const page = makePollHarness({ getBatch: () => gate.promise })
  page.startPolling(55)
  const running = page.pollBatch(55)
  page.store.bookId = 8
  gate.resolve({ id: 55, status: 'PARSING' })
  assert.equal(await running, false)
  assert.deepEqual(page.calls.gets, [[7, 55]])
  assert.equal(page.pollingId(), null)
  assert.equal(page.calls.timers.length, 0)
})

await test('轮询请求在途离开页面，返回后不再写批次或续拨定时器', async () => {
  const gate = deferred()
  const page = makePollHarness({ getBatch: () => gate.promise })
  page.startPolling(55)
  const running = page.pollBatch(55)
  page.unmount()
  gate.resolve({ id: 55, status: 'PENDING', total: 9 })

  assert.equal(await running, false)
  assert.equal(page.batch.value.total, undefined)
  assert.equal(page.batch.value.id, 55)
  assert.equal(page.pollingId(), null)
  assert.equal(page.calls.timers.length, 0)
})

await test('解析中按 1.5 秒续拨，解析完成刷新列表并提示张数', async () => {
  let replies = [
    async () => ({ id: 55, status: 'PARSING' }),
    async () => ({ id: 55, status: 'PENDING', total: 3, error_count: 1 }),
  ]
  let call = 0
  const page = makePollHarness({ getBatch: () => replies[call++]() })
  page.startPolling(55)
  assert.equal(await page.pollBatch(55), true)
  assert.equal(page.pollingId(), 55)
  assert.deepEqual(page.calls.timers, [{ ms: 1500 }])
  assert.equal(page.calls.loads, 0)

  assert.equal(await page.pollBatch(55), true)
  assert.equal(page.pollingId(), null)
  assert.equal(page.calls.loads, 1)
  assert.deepEqual(page.calls.successes, ['解析完成：3 张发票'])
  assert.deepEqual(page.calls.warnings, ['1 张需要核对后才能确认'])
})

await test('失败后 2 秒重排；解析失败给出服务端原因并停止', async () => {
  let call = 0
  const page = makePollHarness({
    getBatch: async () => {
      if (call++ === 0) throw new Error('network')
      return { id: 55, status: 'FAILED', message: 'PDF 损坏' }
    },
  })
  page.startPolling(55)
  assert.equal(await page.pollBatch(55), false)
  assert.equal(page.pollingId(), 55)
  assert.deepEqual(page.calls.timers, [{ ms: 2000 }])

  assert.equal(await page.pollBatch(55), true)
  assert.equal(page.pollingId(), null)
  assert.deepEqual(page.calls.errors, ['PDF 损坏'])
})

await test('非当前轮询的批次不发请求', async () => {
  const page = makePollHarness()
  page.startPolling(99)
  assert.equal(await page.pollBatch(55), false)
  assert.equal(page.calls.gets.length, 0)
})

console.log('')
console.log('== 打开批次 ==')

function makeLoadBatchHarness(handlers = {}) {
  const calls = { gets: [], polls: [], recalcs: 0 }
  const batch = { value: null }
  const tab = { value: 'batches' }
  const previewing = { value: false }
  const store = { bookId: 7 }
  const out = new Function('deps', `
    const { batch, tab, previewing, store, invoiceApi,
      stopBatchPolling, startBatchPolling, autoRecalculate } = deps
    let previewSeq = 0
    let batchLoadSeq = 0
    let viewAlive = true
    ${grabFn('loadBatch')}
    return { loadBatch, unmount() { viewAlive = false } }
  `)({
    batch,
    tab,
    previewing,
    store,
    invoiceApi: {
      getBatch(bookId, batchId) {
        calls.gets.push([bookId, batchId])
        return (handlers.getBatch || (async () => ({ id: batchId, status: 'PARSING' })))()
      },
    },
    stopBatchPolling() {},
    startBatchPolling(id) { calls.polls.push(id) },
    autoRecalculate: async () => { calls.recalcs++ },
  })
  return { ...out, calls, batch, tab, previewing, store }
}

await test('打开批次的请求在途离开页面，返回后不写批次也不启动轮询', async () => {
  const gate = deferred()
  const page = makeLoadBatchHarness({ getBatch: () => gate.promise })
  const opening = page.loadBatch({ id: 55 })
  page.unmount()
  gate.resolve({ id: 55, status: 'PARSING' })
  await opening

  assert.equal(page.batch.value, null)
  assert.equal(page.tab.value, 'batches')
  assert.deepEqual(page.calls.polls, [])
  assert.equal(page.calls.recalcs, 0)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
