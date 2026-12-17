/**
 * 凭证批量导入的页面上下文。
 *
 * 上传解析出的批次与当前账套绑定。确认入库或丢弃期间如果账套已经切换，
 * 旧批次不能写到新账套，旧响应也不能改写当前页面或抢回导入历史。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/views/voucher/VoucherImport.vue', import.meta.url), 'utf8')

function grabFn(name, source) {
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
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

async function waitUntil(predicate, message) {
  for (let attempt = 0; attempt < 20; attempt++) {
    if (predicate()) return
    await new Promise((resolve) => setImmediate(resolve))
  }
  assert.fail(message)
}

function makeHarness() {
  const requests = {
    upload: deferred(),
    commit: deferred(),
    discard: deferred(),
    history: deferred(),
    confirm: deferred(),
  }
  const calls = {
    uploads: [], commits: [], discards: [], historyLists: [],
    confirms: [], errors: [], warnings: [], successes: [],
    resets: 0,
  }
  const store = { bookId: 7 }
  const state = {
    store,
    step: { value: 1 },
    file: { value: { raw: 'chosen-file' } },
    result: {
      value: {
        batch_id: 'batch-1',
        vouchers: [],
        total: 1,
        ok_count: 1,
        error_count: 0,
      },
    },
    done: { value: 0 },
    renumbered: { value: [] },
    uploading: { value: false },
    committing: { value: false },
    discarding: { value: false },
    history: { value: [] },
    droppedLines: { value: [] },
  }
  const voucherApi = {
    uploadImport(...args) {
      calls.uploads.push(args)
      return requests.upload.promise
    },
    commitImport(...args) {
      calls.commits.push(args)
      return requests.commit.promise
    },
    discardImport(...args) {
      calls.discards.push(args)
      return requests.discard.promise
    },
    listImports(...args) {
      calls.historyLists.push(args)
      return requests.history.promise
    },
  }
  const functions = new Function('deps', `
    const {
      store, step, file, result, done, renumbered,
      uploading, committing, discarding, history, droppedLines,
      voucherApi, ElMessage, ElMessageBox,
      runHistoryLoad, isHistoryStale,
    } = deps
    let alive = true
    ${grabFn('upload', SRC)}
    ${grabFn('onFile', SRC)}
    ${grabFn('commit', SRC)}
    ${grabFn('discard', SRC)}
    ${grabFn('reset', SRC)}
    ${grabFn('loadHistory', SRC)}
    return {
      upload, onFile, commit, discard, reset, loadHistory,
      unmount() { alive = false },
    }
  `)({
    ...state,
    voucherApi,
    ElMessage: {
      error(message) { calls.errors.push(message) },
      warning(message) { calls.warnings.push(message) },
      success(message) { calls.successes.push(message) },
    },
    ElMessageBox: {
      confirm(...args) {
        calls.confirms.push(args)
        return requests.confirm.promise
      },
    },
    runHistoryLoad: (task) => task(),
    isHistoryStale: () => false,
  })
  return { ...functions, ...state, calls, requests }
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

console.log('== 上传与确认 ==')

await test('上传解析期间切账套，旧批次不进入新页面', async () => {
  const harness = makeHarness()
  const uploading = harness.upload()
  await harness.upload()
  assert.equal(harness.calls.uploads.length, 1)

  harness.store.bookId = 8
  harness.requests.upload.resolve({
    batch_id: 'old-batch', vouchers: [], total: 1, ok_count: 1, error_count: 0,
  })
  await uploading

  assert.equal(harness.step.value, 1)
  assert.equal(harness.result.value.batch_id, 'batch-1')
  assert.equal(harness.uploading.value, false)
})

await test('解析请求在途时不能另选文件来错配旧预览', () => {
  assert.match(SRC, /<el-upload[\s\S]{0,180}:disabled="uploading"[\s\S]{0,100}:on-change="onFile"/)
  const harness = makeHarness()
  harness.step.value = 0
  harness.uploading.value = true
  const original = { name: '旧文件.xlsx' }
  harness.file.value = original

  harness.onFile({ raw: { name: '新文件.xlsx' } })

  assert.equal(harness.file.value, original)
})

await test('部分导入确认期间切账套，不把旧批次提交到新账套', async () => {
  const harness = makeHarness()
  harness.result.value.error_count = 1
  harness.result.value.ok_count = 2
  const committing = harness.commit()
  await waitUntil(() => harness.calls.confirms.length === 1, '没有打开部分导入确认')
  await harness.commit()
  assert.equal(harness.calls.confirms.length, 1)

  harness.store.bookId = 8
  harness.requests.confirm.resolve()
  await committing

  assert.equal(harness.calls.commits.length, 0)
  assert.match(harness.calls.warnings.join('\n'), /未导入原批次/)
  assert.equal(harness.committing.value, false)
})

await test('取消部分导入确认后释放锁', async () => {
  const harness = makeHarness()
  harness.result.value.error_count = 1
  const committing = harness.commit()
  await waitUntil(() => harness.calls.confirms.length === 1, '没有打开部分导入确认')
  harness.requests.confirm.reject(new Error('cancel'))
  await committing

  assert.equal(harness.calls.commits.length, 0)
  assert.equal(harness.committing.value, false)
})

await test('确认入库请求期间切账套，只完成原账套导入', async () => {
  const harness = makeHarness()
  const committing = harness.commit()
  await waitUntil(() => harness.calls.commits.length === 1, '没有发出确认入库')
  await harness.commit()
  assert.equal(harness.calls.commits.length, 1)

  harness.store.bookId = 8
  harness.requests.commit.resolve({ created: 3, renumbered: [] })
  await committing

  assert.deepEqual(harness.calls.commits[0], [7, 'batch-1'])
  assert.equal(harness.step.value, 1)
  assert.equal(harness.done.value, 0)
  assert.equal(harness.calls.historyLists.length, 0)
  assert.match(harness.calls.successes.join('\n'), /原账套/)
  assert.equal(harness.committing.value, false)
})

await test('账套未切换时入库成功仍进入结果页并刷新历史', async () => {
  const harness = makeHarness()
  const committing = harness.commit()
  await waitUntil(() => harness.calls.commits.length === 1, '没有发出确认入库')
  harness.requests.commit.resolve({ created: 4, renumbered: [{ from: 1, to: 2 }] })
  await waitUntil(() => harness.calls.historyLists.length === 1, '入库后没有刷新历史')
  harness.requests.history.resolve([])
  await committing

  assert.equal(harness.step.value, 2)
  assert.equal(harness.done.value, 4)
  assert.deepEqual(harness.renumbered.value, [{ from: 1, to: 2 }])
  assert.equal(harness.committing.value, false)
})

console.log('\n== 丢弃与历史 ==')

await test('丢弃响应晚回不重置已经切到的另一本账', async () => {
  const harness = makeHarness()
  const discarding = harness.discard()
  await waitUntil(() => harness.calls.discards.length === 1, '没有发出丢弃')
  await harness.discard()
  assert.equal(harness.calls.discards.length, 1)

  harness.store.bookId = 8
  harness.step.value = 2
  harness.requests.discard.resolve()
  await discarding

  assert.deepEqual(harness.calls.discards[0], [7, 'batch-1'])
  assert.equal(harness.step.value, 2)
  assert.equal(harness.result.value.batch_id, 'batch-1')
  assert.match(harness.calls.successes.join('\n'), /原账套/)
  assert.equal(harness.discarding.value, false)
})

await test('旧账套历史晚回，不覆盖已经换好的新历史', async () => {
  const harness = makeHarness()
  const loading = harness.loadHistory()
  harness.store.bookId = 8
  harness.history.value = [{ id: 'new-history' }]
  harness.requests.history.resolve([{ id: 'old-history' }])
  await loading

  assert.deepEqual(harness.history.value, [{ id: 'new-history' }])
  assert.deepEqual(harness.calls.historyLists[0], [7])
})

console.log('\n== 离页后的导入写入与加载 ==')

await test('上传解析请求在途离页，不落旧结果也不提示', async () => {
  const harness = makeHarness()
  harness.step.value = 0
  const uploading = harness.upload()
  await waitUntil(() => harness.calls.uploads.length === 1, '没有发出上传解析')

  harness.unmount()
  harness.requests.upload.resolve({
    batch_id: 'later-batch', vouchers: [], total: 1, ok_count: 1, error_count: 0,
  })
  await uploading

  assert.equal(harness.step.value, 0)
  assert.equal(harness.result.value.batch_id, 'batch-1')
  assert.equal(harness.calls.errors.length, 0)
  assert.equal(harness.uploading.value, false)
})

await test('部分导入确认期间离页，不提交旧批次', async () => {
  const harness = makeHarness()
  harness.result.value.error_count = 1
  harness.requests.history.resolve([])
  const committing = harness.commit()
  await waitUntil(() => harness.calls.confirms.length === 1, '没有打开部分导入确认')

  harness.unmount()
  harness.requests.confirm.resolve()
  await new Promise((resolve) => setImmediate(resolve))
  harness.requests.commit.resolve({ created: 1, renumbered: [] })
  await committing

  assert.equal(harness.calls.commits.length, 0)
  assert.equal(harness.calls.warnings.length, 0)
  assert.equal(harness.step.value, 1)
  assert.equal(harness.committing.value, false)
})

await test('确认入库请求在途离页，不落结果也不刷新历史', async () => {
  const harness = makeHarness()
  harness.requests.history.resolve([])
  const committing = harness.commit()
  await waitUntil(() => harness.calls.commits.length === 1, '没有发出确认入库')

  harness.unmount()
  harness.requests.commit.resolve({ created: 4, renumbered: [{ from: 1, to: 2 }] })
  await committing

  assert.equal(harness.step.value, 1)
  assert.equal(harness.done.value, 0)
  assert.equal(harness.calls.historyLists.length, 0)
  assert.equal(harness.calls.successes.length, 0)
  assert.equal(harness.committing.value, false)
})

await test('丢弃请求在途离页，不重置旧批次也不提示', async () => {
  const harness = makeHarness()
  harness.step.value = 2
  harness.requests.history.resolve([])
  const discarding = harness.discard()
  await waitUntil(() => harness.calls.discards.length === 1, '没有发出丢弃批次')

  harness.unmount()
  harness.requests.discard.resolve()
  await discarding

  assert.equal(harness.step.value, 2)
  assert.equal(harness.result.value.batch_id, 'batch-1')
  assert.equal(harness.file.value.raw, 'chosen-file')
  assert.equal(harness.calls.historyLists.length, 0)
  assert.equal(harness.calls.successes.length, 0)
  assert.equal(harness.discarding.value, false)
})

await test('导入历史请求在途离页，不回填旧页也不提示', async () => {
  const harness = makeHarness()
  const loading = harness.loadHistory()
  await waitUntil(() => harness.calls.historyLists.length === 1, '没有发出历史加载')

  harness.unmount()
  harness.requests.history.resolve([{ id: 'old-history' }])
  await loading

  assert.deepEqual(harness.history.value, [])
  assert.equal(harness.calls.errors.length, 0)
})

await test('凭证导入页卸载时关闭存活标记', () => {
  assert.match(SRC, /onBeforeUnmount\(\(\) => \{\s*alive = false\s*\}\)/)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  voucher_import_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
