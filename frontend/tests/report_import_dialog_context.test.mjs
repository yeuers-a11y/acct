/**
 * 报表模板导入弹窗的解析与确认上下文。
 *
 * 解析按文件顺序逐个读取并匹配当前账套科目，确认时把勾选、名称与科目映射
 * 拼成 documents 发出。两趟都必须固定入口账套与文件批次：等待期间切换
 * 账套、关闭/重选或重置后，旧预览不能落进新账套的预览步，旧确认也不能
 * 把新账套的列表刷新或页面推进到完成步。弹窗卸载后则不再继续解析后续文件，
 * 也不再推进旧步骤、发起通知或弹原账套导入提示。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/components/ReportImportDialog.vue', import.meta.url), 'utf8')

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

function previewFor(name, fingerprint) {
  return {
    document: {
      name,
      source: { fingerprint, format: 'rep' },
      issues: [],
      cells: [],
      rows: [],
      cols: [],
    },
    subjects: [{ code: '1001', matched: true }],
    ok: true,
  }
}

function makeFile(uid, name) {
  return {
    uid,
    raw: { name },
    preview: null,
    error: '',
    selected: true,
    parsing: false,
    duplicate: '',
    subjectMapping: {},
  }
}

function makeHarness(handlers = {}) {
  const calls = {
    previews: [], imports: [], successes: [], warnings: [],
    updates: [], imported: [], pushes: [],
  }
  const state = {
    step: { value: 0 },
    files: { value: [] },
    busy: { value: false },
    activeUid: { value: null },
    previewTab: { value: 'structure' },
    onlyMissing: { value: false },
    acceptedWarnings: { value: false },
    parseProgress: { value: 0 },
    created: { value: [] },
    store: { bookId: 7 },
    uploadRef: { value: null },
    router: {
      push(location) { calls.pushes.push(location) },
    },
    ElMessage: {
      success: (text) => calls.successes.push(text),
      warning: (text) => calls.warnings.push(text),
    },
    emit(name, payload) {
      if (name === 'update:modelValue') calls.updates.push(payload)
      if (name === 'imported') calls.imported.push(payload)
    },
    api: {
      previewTemplateImport: async (file, bookId) => {
        calls.previews.push([file.name, bookId])
        return (handlers.preview || (async () => previewFor(file.name, `fp-${file.name}`)))(
          file, bookId)
      },
      importTemplates(documents, bookId, acceptWarnings) {
        calls.imports.push({ documents, bookId, acceptWarnings })
        return (handlers.import || (async () => ({
          created: documents.map((doc, index) => ({ id: index + 1, name: doc.name })),
        })))(documents, bookId, acceptWarnings)
      },
    },
  }
  // parsedFiles / selectedFiles / canImport 在真实组件里是 computed：
  // files 一变就立刻重算。用 defineProperty 的 value getter 复刻这一即时性，
  // grab 出来的函数体读 .value 时拿到的永远是最新派生值。
  const parsedFiles = {}
  Object.defineProperty(parsedFiles, 'value', {
    get: () => state.files.value.filter((file) => file.preview),
  })
  const selectedFiles = {}
  Object.defineProperty(selectedFiles, 'value', {
    get: () => state.files.value.filter(
      (file) => file.selected && !file.duplicate && !file.preview?.existing),
  })
  const canImport = {}
  Object.defineProperty(canImport, 'value', {
    get: () => selectedFiles.value.length > 0
      && selectedFiles.value.every((file) => file.preview.document.name.trim())
      && (!selectedFiles.value.reduce((sum, file) => sum
        + file.preview.subjects.filter((s) => !file.subjectMapping[s.code] && !s.matched).length
        + file.preview.document.issues.length, 0) || state.acceptedWarnings.value),
  })
  Object.assign(state, { parsedFiles, selectedFiles, canImport })
  const functions = new Function('deps', `
    const {
      step, files, busy, activeUid, previewTab, onlyMissing, acceptedWarnings,
      parseProgress, created, parsedFiles, selectedFiles, canImport,
      store, uploadRef, router, api, ElMessage, emit,
    } = deps
    let alive = true
    let importSeq = 0
    ${['addFile', 'removeFile', 'parseFiles', 'commit', 'backToFiles', 'close', 'openReport', 'reset'].map(grabFn).join('\n')}
    return {
      addFile, removeFile, parseFiles, commit, backToFiles, close, openReport, reset,
      unmount() { alive = false },
    }
  `)(state)
  return { ...state, calls, functions }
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

console.log('== 报表导入解析上下文 ==')

await test('解析中切换账套后旧预览不落页、不进预览步，忙碌态由原趟释放', async () => {
  const gate = deferred()
  const page = makeHarness({ preview: () => gate.promise })
  page.files.value = [makeFile(1, '甲.rep'), makeFile(2, '乙.rep')]
  const running = page.functions.parseFiles()
  assert.equal(page.busy.value, true)
  assert.deepEqual(page.calls.previews, [['甲.rep', 7]])
  assert.equal(await page.functions.parseFiles(), false)
  assert.equal(await page.functions.commit(), false)
  assert.equal(page.functions.close(), false)
  assert.equal(page.functions.backToFiles(), false)

  page.store.bookId = 8
  gate.resolve(previewFor('甲.rep', 'fp-a'))
  assert.equal(await running, false)
  assert.equal(page.files.value[0].preview, null)
  assert.equal(page.files.value[1].preview, null)
  assert.equal(page.step.value, 0)
  assert.equal(page.busy.value, false)
  assert.equal(page.calls.previews.length, 1)
})

await test('解析成功按入口账套逐个回填，重复指纹只留第一份可勾选', async () => {
  const page = makeHarness()
  page.files.value = [makeFile(1, '甲.rep'), makeFile(2, '乙.rep'), makeFile(3, '丙.rep')]
  const duplicate = page.functions.parseFiles()
  assert.equal(await duplicate, true)
  assert.deepEqual(page.calls.previews, [['甲.rep', 7], ['乙.rep', 7], ['丙.rep', 7]])
  assert.equal(page.step.value, 1)
  assert.equal(page.activeUid.value, 1)
  assert.equal(page.parseProgress.value, 3)
  assert.equal(page.busy.value, false)
  assert.deepEqual(page.files.value.map((f) => f.subjectMapping), [
    { '1001': '1001' }, { '1001': '1001' }, { '1001': '1001' },
  ])
})

await test('解析失败留在上传步写清原因，下一趟可重新解析', async () => {
  let attempts = 0
  const page = makeHarness({
    preview: async (file) => {
      attempts++
      if (attempts === 1) throw { response: { data: { detail: '文件损坏' } } }
      return previewFor(file.name, `fp-${file.name}`)
    },
  })
  page.files.value = [makeFile(1, '甲.rep')]
  assert.equal(await page.functions.parseFiles(), true)
  assert.equal(page.step.value, 0)
  assert.equal(page.files.value[0].error, '文件损坏')
  assert.equal(page.busy.value, false)

  assert.equal(await page.functions.parseFiles(), true)
  assert.equal(page.step.value, 1)
  assert.equal(page.files.value[0].error, '')
})

console.log('')
console.log('== 报表导入确认上下文 ==')

await test('确认固定入口 documents 与账套，等待期间改勾选不改已发请求', async () => {
  const gate = deferred()
  const page = makeHarness({ import: () => gate.promise })
  const file = makeFile(1, '甲.rep')
  file.preview = previewFor('甲.rep', 'fp-a')
  file.subjectMapping = { '1001': '1002' }
  page.files.value = [file]
  page.step.value = 1
  page.acceptedWarnings.value = true

  const running = page.functions.commit()
  assert.equal(page.busy.value, true)
  assert.equal(await page.functions.commit(), false)
  file.selected = false
  file.preview.document.name = '后来改的名字'
  gate.resolve({ created: [{ id: 9, name: '甲.rep' }] })
  assert.equal(await running, true)
  assert.equal(page.calls.imports.length, 1)
  assert.equal(page.calls.imports[0].bookId, 7)
  assert.equal(page.calls.imports[0].acceptWarnings, true)
  assert.equal(page.calls.imports[0].documents[0].name, '甲.rep')
  assert.deepEqual(page.calls.imports[0].documents[0].subject_mapping, { '1001': '1002' })
  assert.deepEqual(page.calls.imported, [[{ id: 9, name: '甲.rep' }]])
  assert.equal(page.step.value, 2)
  assert.equal(page.busy.value, false)
})

await test('确认在途切换账套后只汇报原账套结果，不推进完成步也不刷新新列表', async () => {
  const gate = deferred()
  const page = makeHarness({ import: () => gate.promise })
  const file = makeFile(1, '甲.rep')
  file.preview = previewFor('甲.rep', 'fp-a')
  file.subjectMapping = { '1001': '1001' }
  page.files.value = [file]
  page.step.value = 1

  const running = page.functions.commit()
  page.store.bookId = 8
  gate.resolve({ created: [{ id: 9, name: '甲.rep' }] })
  assert.equal(await running, false)
  assert.deepEqual(page.calls.successes, ['已导入原账套的 1 张报表模板'])
  assert.equal(page.calls.imported.length, 0)
  assert.equal(page.step.value, 1)
  assert.deepEqual(page.created.value, [])
  assert.equal(page.busy.value, false)
})

await test('关闭、重选与打开报表在忙碌时让路，空闲时作废在途并重置', async () => {
  const gate = deferred()
  const page = makeHarness({ preview: () => gate.promise })
  page.files.value = [makeFile(1, '甲.rep'), makeFile(2, '乙.rep')]
  const running = page.functions.parseFiles()
  assert.equal(page.functions.close(), false)
  assert.equal(page.calls.updates.length, 0)
  assert.equal(page.functions.backToFiles(), false)
  assert.equal(page.functions.openReport(42), false)
  assert.equal(page.calls.pushes.length, 0)
  page.functions.reset()
  assert.equal(page.files.value.length, 2)
  page.functions.addFile({ uid: 3, raw: { name: '丙.rep', size: 10 } })
  assert.equal(page.files.value.length, 2)
  page.functions.removeFile(1)
  assert.equal(page.files.value.length, 2)

  gate.resolve(previewFor('甲.rep', 'fp-a'))
  // 两份文件用同一 deferred 返回：解析整趟跑完（入口代次未失效）计 true。
  assert.equal(await running, true)
  assert.equal(page.busy.value, false)

  assert.equal(page.functions.close(), true)
  assert.deepEqual(page.calls.updates, [false])
  assert.equal(page.functions.openReport(42), true)
  assert.deepEqual(page.calls.pushes, ['/reports/42'])
  page.functions.reset()
  assert.equal(page.files.value.length, 0)
  assert.equal(page.step.value, 0)
})

console.log('')
console.log('== 离页后的解析与确认 ==')

await test('解析请求在途离页，后续文件不再解析也不回填旧页', async () => {
  const gate = deferred()
  const page = makeHarness({ preview: () => gate.promise })
  page.files.value = [makeFile(1, '甲.rep'), makeFile(2, '乙.rep')]
  const running = page.functions.parseFiles()
  assert.deepEqual(page.calls.previews, [['甲.rep', 7]])

  page.functions.unmount()
  gate.resolve(previewFor('甲.rep', 'fp-a'))
  await running

  assert.deepEqual(page.calls.previews, [['甲.rep', 7]])
  assert.equal(page.files.value[0].preview, null)
  assert.equal(page.files.value[1].preview, null)
  assert.equal(page.parseProgress.value, 0)
  assert.equal(page.step.value, 0)
  assert.equal(page.busy.value, false)
})

await test('确认请求在途离页，不推进完成步也不通知旧父级', async () => {
  const gate = deferred()
  const page = makeHarness({ import: () => gate.promise })
  const file = makeFile(1, '甲.rep')
  file.preview = previewFor('甲.rep', 'fp-a')
  page.files.value = [file]
  page.step.value = 1
  const running = page.functions.commit()

  page.functions.unmount()
  gate.resolve({ created: [{ id: 9, name: '甲.rep' }] })
  assert.equal(await running, false)

  assert.deepEqual(page.calls.successes, [])
  assert.deepEqual(page.calls.imported, [])
  assert.deepEqual(page.created.value, [])
  assert.equal(page.step.value, 1)
  assert.equal(page.busy.value, false)
})

await test('确认离页后原账套才回包，不再向其他页面提示导入成功', async () => {
  const gate = deferred()
  const page = makeHarness({ import: () => gate.promise })
  const file = makeFile(1, '甲.rep')
  file.preview = previewFor('甲.rep', 'fp-a')
  page.files.value = [file]
  page.step.value = 1
  const running = page.functions.commit()

  page.functions.unmount()
  page.store.bookId = 8
  gate.resolve({ created: [{ id: 9, name: '甲.rep' }] })
  await running

  assert.deepEqual(page.calls.successes, [])
  assert.deepEqual(page.calls.imported, [])
  assert.equal(page.step.value, 1)
})

await test('报表导入弹窗卸载时关闭存活标记', () => {
  assert.match(PAGE, /import \{[^}]*onBeforeUnmount[^}]*\} from 'vue'/)
  assert.match(PAGE, /onBeforeUnmount\(\(\) => \{\s*alive = false\s*\}\)/)
})

console.log('')
console.log('== 模板控件的忙碌禁用 ==')

await test('预览步勾选、映射与文件切换在忙碌时禁用，关闭按钮认 busy', () => {
  assert.match(PAGE, /:close-on-press-escape="!busy"/)
  assert.match(PAGE, /:show-close="!busy"/)
  assert.match(PAGE, /type="button" :disabled="busy" @click="activeUid = file\.uid"/)
  assert.match(PAGE, /v-model="file\.selected" :disabled="busy"/)
  assert.match(PAGE, /v-model="onlyMissing" :disabled="busy"/)
  assert.match(PAGE, /v-model="activeFile\.subjectMapping\[row\.code\]"[^>]*:disabled="busy"/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
