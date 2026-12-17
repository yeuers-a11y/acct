/**
 * 税务申报档案的上传、删除与导出入口上下文。
 *
 * 上传、文件夹批量导入、删除共用同一份档案，入口必须互斥；取消删除确认
 * 要正常返回。请求发出后切换账套时，晚回只能完成原账套写入，不能再刷新
 * 新账套页面。导出也要在点击时固定账套、筛选与文件名。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/tax/TaxDeclarationView.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(PAGE)
  assert.ok(match, `源码里找不到 function ${name}(`)
  let parenDepth = 0
  let parenQuote = null
  let open = -1
  for (let index = PAGE.indexOf('(', match.index); index < PAGE.length; index++) {
    const char = PAGE[index]
    if (parenQuote) {
      if (char === '\\') { index++; continue }
      if (char === parenQuote) parenQuote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') {
      parenQuote = char
      continue
    }
    if (char === '(') parenDepth++
    if (char === ')' && --parenDepth === 0) {
      open = PAGE.indexOf('{', index + 1)
      break
    }
  }
  assert.notEqual(open, -1, `${name} 没有函数体`)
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

function makeHarness(handlers = {}) {
  const calls = {
    uploads: [], folders: [], refreshes: 0, confirms: 0,
    removes: [], exports: [], errors: [],
  }
  const state = {
    store: { bookId: 1 },
    declarations: { value: [] },
    result: { value: { book_name: '甲账套' } },
    onlyDiff: { value: true },
    uploading: { value: false },
    exporting: { value: false },
    folderInput: { value: null },
    folderUploading: { value: false },
    folderProgress: { value: '' },
    removingId: { value: null },
    ElMessage: { error: (text) => calls.errors.push(text) },
    ElMessageBox: {
      confirm(...args) {
        calls.confirms += 1
        return (handlers.confirm || (async () => true))(...args)
      },
    },
    uploadDeclaration(bookId, file) {
      calls.uploads.push([bookId, file])
      return (handlers.upload || (async () => ({})))(bookId, file)
    },
    uploadFolder(files, options) {
      calls.folders.push([files, options])
      return (handlers.folder || (async () => ({ failed: [] })))(files, options)
    },
    pickPdfs: (files) => files.filter((file) => /\.pdf$/i.test(file.name || '')),
    refresh: () => {
      calls.refreshes += 1
      return handlers.refresh ? handlers.refresh() : Promise.resolve()
    },
    removeDeclaration(bookId, id) {
      calls.removes.push([bookId, id])
      return (handlers.remove || (async () => ({})))(bookId, id)
    },
    errorText: (_error, fallback) => fallback,
    downloadFile(...args) {
      calls.exports.push(args)
      return (handlers.download || (async () => {}))(...args)
    },
  }

  const functions = new Function('deps', `
    const {
      store, declarations, result, onlyDiff, uploading, exporting, folderInput,
      folderUploading, folderProgress, removingId, ElMessage, ElMessageBox,
      uploadDeclaration, uploadFolder, pickPdfs, refresh, removeDeclaration,
      errorText, downloadFile,
    } = deps
    let alive = true
    ${['doUpload', 'onFolderPicked', 'doRemove', 'doExport']
    .map((name) => grabFn(name)).join('\n')}
    return {
      doUpload, onFolderPicked, doRemove, doExport,
      unmount() { alive = false },
    }
  `)(state)
  return { ...state, calls, functions }
}

function makeSettingsHarness(handlers = {}) {
  const calls = { saves: [], refreshes: 0, successes: [], errors: [] }
  const state = {
    store: { bookId: 1 },
    settingsLoading: { value: false },
    savingSettings: { value: false },
    settingsYear: { value: 2024 },
    settingsDraft: { value: [{ key: 'vat', codes: ['1'], original: ['1'] }] },
    settingsPayload: { value: { marker: 'old' } },
  }
  const lifecycle = new Function('deps', `
    const {
      store, settingsLoading, savingSettings, settingsYear,
      settingsDraft, settingsPayload, saveAccountSettings,
      buildSettingsDraft, changedItems, ElMessage, errorText, refresh,
    } = deps
    let alive = true
    ${grabFn('saveSettings')}
    return {
      saveSettings,
      unmount() { alive = false },
    }
  `)({
    ...state,
    saveAccountSettings: (...args) => {
      calls.saves.push(args)
      return (handlers.save || (async () => ({})))(...args)
    },
    buildSettingsDraft: (payload) => ({ marker: payload.marker }),
    changedItems: () => ({ vat: ['2'] }),
    ElMessage: {
      success: (text) => calls.successes.push(text),
      error: (text) => calls.errors.push(text),
    },
    errorText: (_error, fallback) => fallback,
    refresh: async () => { calls.refreshes++ },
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

console.log('== 上传与删除互斥 ==')

await test('单份上传在途时，文件夹导入和删除都不能进入', async () => {
  const reply = deferred()
  const page = makeHarness({ upload: () => reply.promise })
  const uploading = page.functions.doUpload({ file: { name: '申报表.pdf' } })
  assert.deepEqual(page.calls.uploads.map(([bookId]) => bookId), [1])
  assert.equal(page.uploading.value, true)

  const input = { value: 'x', files: [{ name: 'a.pdf' }] }
  await page.functions.onFolderPicked({ target: input })
  assert.equal(input.value, '')
  assert.equal(page.calls.folders.length, 0)
  await page.functions.doRemove({ id: 11, filename: 'old.pdf' })
  assert.equal(page.calls.confirms, 0)

  page.store.bookId = 2
  reply.resolve({})
  await uploading
  assert.equal(page.calls.refreshes, 0, '原账套上传晚回后刷新了新账套')
  assert.equal(page.uploading.value, false)
})

await test('文件夹上传在途时再次导入只跑一趟，切账套后不刷新新页面', async () => {
  const reply = deferred()
  const page = makeHarness({ folder: () => reply.promise })
  const event = () => ({ target: { value: 'x', files: [{ name: 'a.pdf' }] } })
  const first = page.functions.onFolderPicked(event())
  const second = page.functions.onFolderPicked(event())
  assert.equal(page.calls.folders.length, 1)
  assert.deepEqual(page.calls.folders[0][0].map((file) => file.name), ['a.pdf'])
  assert.equal(page.folderUploading.value, true)

  page.store.bookId = 2
  reply.resolve({ failed: [] })
  await Promise.all([first, second])
  assert.equal(page.calls.refreshes, 0)
  assert.equal(page.folderUploading.value, false)
  assert.equal(page.folderProgress.value, '')
})

await test('删除确认期间连点只弹一次，取消后释放锁且不删档', async () => {
  const answer = deferred()
  const page = makeHarness({ confirm: () => answer.promise })
  const row = { id: 31, filename: '申报表.pdf' }
  const first = page.functions.doRemove(row)
  const second = page.functions.doRemove(row)
  assert.equal(page.calls.confirms, 1)
  assert.equal(page.removingId.value, 31)
  answer.reject(new Error('cancel'))
  await Promise.all([first, second])
  assert.equal(page.calls.removes.length, 0)
  assert.equal(page.removingId.value, null)
})

await test('删除请求固定发起账套与档案，切账套后的失败只提示原账套', async () => {
  const reply = deferred()
  const page = makeHarness({
    confirm: async () => true,
    remove: () => reply.promise,
  })
  const running = page.functions.doRemove({ id: 31, filename: '申报表.pdf' })
  await Promise.resolve()
  assert.deepEqual(page.calls.removes, [[1, 31]])
  page.store.bookId = 2
  reply.reject(new Error('失败'))
  await running
  assert.equal(page.calls.refreshes, 0)
  assert.match(page.calls.errors.join('\n'), /原账套/)
  assert.equal(page.removingId.value, null)
})

console.log('== 导出快照 ==')

await test('导出连点只发一趟，账套、筛选与文件名均在点击时固定', async () => {
  const reply = deferred()
  const page = makeHarness({ download: () => reply.promise })
  page.functions.doExport()
  page.functions.doExport()
  assert.equal(page.calls.exports.length, 1)
  assert.deepEqual(page.calls.exports[0][0], '/taxdecl/export')
  assert.deepEqual(page.calls.exports[0][1], { book_id: 1, only_diff: true })
  assert.equal(page.calls.exports[0][2], '税务申报需核对_甲账套.xlsx')

  page.store.bookId = 2
  page.onlyDiff.value = false
  reply.resolve()
  await Promise.resolve()
  assert.deepEqual(page.calls.exports[0][1], { book_id: 1, only_diff: true })
  assert.equal(page.exporting.value, false)
})

await test('上传、文件夹与删除按钮共享档案忙碌态', () => {
  assert.match(PAGE, /:disabled="uploading \|\| folderUploading \|\| removingId !== null"/)
  assert.match(PAGE, /:disabled="folderUploading \|\| removingId !== null"/)
  assert.match(PAGE, /:disabled="uploading \|\| removingId !== null"/)
  assert.match(PAGE, /:disabled="removingId !== null \|\| uploading \|\| folderUploading"/)
})

console.log('== 离页后的写入与上传 ==')

await test('单份上传请求在途离页，不刷新旧页', async () => {
  const reply = deferred()
  const page = makeHarness({ upload: () => reply.promise })
  const uploading = page.functions.doUpload({ file: { name: '申报表.pdf' } })
  assert.equal(page.calls.uploads.length, 1)

  page.functions.unmount()
  reply.resolve({})
  await uploading

  assert.equal(page.calls.refreshes, 0)
  assert.equal(page.calls.errors.length, 0)
  assert.equal(page.uploading.value, false)
})

await test('文件夹上传在途离页，后续文件不再上传也不刷新', async () => {
  const gate = deferred()
  const files = [{ name: 'a.pdf' }, { name: 'b.pdf' }]
  const page = makeHarness({
    upload: () => gate.promise,
    folder: async (_files, options) => {
      await options.upload(files[0])
      options.onProgress?.(1, files.length)
      try {
        await options.upload(files[1])
      } catch {
        // 模拟批量上传逐份记录失败，不中断剩余流程。
      }
      return { failed: [{ name: 'b.pdf', error: '页面已离开' }] }
    },
  })
  const input = { value: 'x', files }
  const running = page.functions.onFolderPicked({ target: input })
  assert.equal(page.calls.uploads.length, 1)

  page.functions.unmount()
  gate.resolve({})
  await running

  assert.equal(page.calls.uploads.length, 1)
  assert.equal(page.folderProgress.value, '')
  assert.equal(page.calls.refreshes, 0)
  assert.equal(page.folderUploading.value, false)
})

await test('删除确认期间离页，不再删除也不刷新旧页', async () => {
  const confirm = deferred()
  const remove = deferred()
  const page = makeHarness({
    confirm: () => confirm.promise,
    remove: () => remove.promise,
  })
  const running = page.functions.doRemove({ id: 31, filename: '申报表.pdf' })
  assert.equal(page.calls.confirms, 1)

  page.functions.unmount()
  confirm.resolve(true)
  await new Promise((resolve) => setImmediate(resolve))
  remove.resolve({})
  await running

  assert.equal(page.calls.removes.length, 0)
  assert.equal(page.calls.refreshes, 0)
  assert.equal(page.calls.errors.length, 0)
  assert.equal(page.removingId.value, null)
})

await test('删除请求在途离页，不刷新旧页也不提示', async () => {
  const reply = deferred()
  const page = makeHarness({
    confirm: async () => true,
    remove: () => reply.promise,
  })
  const running = page.functions.doRemove({ id: 31, filename: '申报表.pdf' })
  await Promise.resolve()
  assert.equal(page.calls.removes.length, 1)

  page.functions.unmount()
  reply.resolve({})
  await running

  assert.equal(page.calls.refreshes, 0)
  assert.equal(page.calls.errors.length, 0)
  assert.equal(page.removingId.value, null)
})

await test('科目设置保存请求在途离页，不更新草稿也不刷新', async () => {
  const reply = deferred()
  const page = makeSettingsHarness({ save: () => reply.promise })
  const running = page.saveSettings()
  assert.equal(page.calls.saves.length, 1)

  page.unmount()
  reply.resolve({ marker: 'new' })
  await running

  assert.equal(page.settingsPayload.value.marker, 'old')
  assert.equal(page.calls.refreshes, 0)
  assert.equal(page.calls.successes.length, 0)
  assert.equal(page.calls.errors.length, 0)
  assert.equal(page.savingSettings.value, false)
})

await test('税务申报页卸载时关闭存活标记', () => {
  assert.match(PAGE, /onBeforeUnmount\(\(\) => \{\s*alive = false\s*\}\)/)
})

await test('档案上传、批量导入与删除期间冻结抽屉关闭入口', () => {
  assert.match(PAGE, /const archiveBusy = computed\(\(\) => \([\s\S]{0,160}removingId\.value !== null/)
  const drawer = (PAGE.match(/<el-drawer(?=\s)[^>]*archiveOpen[^>]*>/) || [''])[0]
  assert.match(drawer, /:close-on-click-modal="!archiveBusy"/)
  assert.match(drawer, /:close-on-press-escape="!archiveBusy"/)
  assert.match(drawer, /:show-close="!archiveBusy"/)
})

await test('科目设置保存期间冻结抽屉、科目、取消和重复提交', () => {
  const drawer = (PAGE.match(/<el-drawer(?=\s)[^>]*settingsOpen[^>]*>/) || [''])[0]
  assert.match(drawer, /:close-on-click-modal="!savingSettings"/)
  assert.match(drawer, /:close-on-press-escape="!savingSettings"/)
  assert.match(drawer, /:show-close="!savingSettings"/)
  assert.match(PAGE, /<el-select[\s\S]{0,180}:disabled="savingSettings"[\s\S]{0,180}class="card-select"/)
  assert.match(PAGE, /<el-button :disabled="savingSettings" @click="settingsOpen = false">取消<\/el-button>/)
  assert.match(PAGE, /:disabled="settingsLoading \|\| !settingsChanged \|\| savingSettings"/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
