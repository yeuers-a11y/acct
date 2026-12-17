/**
 * 科目新增、编辑、覆盖导入与删除的提交上下文。
 *
 * 写操作在途时不能重复提交；确认框或请求期间切换账套/年度/科目后，
 * 只能完成原目标，不能关闭或刷新已经切到的页面。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const FORM = fs.readFileSync(
  new URL('../src/components/SubjectFormDialog.vue', import.meta.url), 'utf8')
const EDIT = fs.readFileSync(
  new URL('../src/components/SubjectEditDialog.vue', import.meta.url), 'utf8')
const IMPORT = fs.readFileSync(
  new URL('../src/components/SubjectImportDialog.vue', import.meta.url), 'utf8')
const TREE = fs.readFileSync(
  new URL('../src/views/subject/SubjectTree.vue', import.meta.url), 'utf8')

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

function makeFormHarness() {
  const requests = [deferred(), deferred()]
  const calls = { creates: [], successes: [], errors: [], saved: 0 }
  const state = {
    store: { bookId: 7, canWrite: true },
    form: {
      parent_id: null, code: '1002', name: '银行存款',
      category: 'ASSET', direction: 'DEBIT',
    },
    props: { continuous: false },
    targetYear: { value: 2026 },
    saving: { value: false },
    visible: { value: true },
    emit() { calls.saved++ },
    ElMessage: {
      success(message) { calls.successes.push(message) },
      warning() {},
      error(message) { calls.errors.push(message) },
    },
  }
  const functions = new Function('deps', `
    const {
      store, form, props, targetYear, saving, visible, emit,
      validateSubjectForm, api, ElMessage,
    } = deps
    let alive = true
    let sessionSeq = 0
    ${grabFn('submit', FORM)}
    return {
      submit,
      invalidateSession() { ++sessionSeq },
      unmount() { alive = false },
      beforeClose: (() => {
        ${grabFn('beforeClose', FORM)}
        return beforeClose
      })(),
    }
  `)({
    ...state,
    validateSubjectForm: () => true,
    api: {
      createSubject(...args) {
        calls.creates.push(args)
        return requests[calls.creates.length - 1].promise
      },
    },
  })
  return { ...functions, ...state, calls, requests }
}

function makeEditHarness() {
  const requests = [deferred()]
  const calls = { updates: [], successes: [], errors: [], saved: 0 }
  const state = {
    store: { bookId: 7, canWrite: true },
    props: { subject: { id: 51 } },
    form: { code: '1002', name: '银行存款' },
    saving: { value: false },
    visible: { value: true },
    emit() { calls.saved++ },
    ElMessage: {
      success(message) { calls.successes.push(message) },
      warning() {},
      error(message) { calls.errors.push(message) },
    },
  }
  const functions = new Function('deps', `
    const { store, props, form, saving, visible, emit, validateSubjectForm, api, ElMessage } = deps
    let alive = true
    let sessionSeq = 0
    ${grabFn('submit', EDIT)}
    return {
      submit,
      invalidateSession() { ++sessionSeq },
      unmount() { alive = false },
      beforeClose: (() => {
        ${grabFn('beforeClose', EDIT)}
        return beforeClose
      })(),
    }
  `)({
    ...state,
    validateSubjectForm: () => true,
    api: {
      updateSubject(...args) {
        calls.updates.push(args)
        return requests[0].promise
      },
    },
  })
  return { ...functions, ...state, calls, requests }
}

function makeImportHarness() {
  const previewGate = deferred()
  const confirmGate = deferred()
  const importGate = deferred()
  const calls = {
    previews: [], imports: [], confirms: 0, emits: 0,
    successes: [], warnings: [],
  }
  const props = { bookId: 7, year: 2026 }
  const file = { value: { name: 'subjects.xlsx' } }
  const result = { value: { ok: true, total: 2, current: { can_overwrite: true, subject_count: 1, year: 2026 } } }
  const state = {
    props,
    store: { bookId: 7 },
    step: { value: 'upload' },
    file,
    result,
    committed: { value: {} },
    previewing: { value: false },
    committing: { value: false },
    emit() { calls.emits++ },
  }
  const targetBookId = { get value() { return Number(props.bookId) || state.store.bookId } }
  const targetYear = { get value() { return Number(props.year) || 0 } }
  const canCommit = {
    get value() {
      return !!file.value && result.value.ok && result.value.current?.can_overwrite
    },
  }
  const functions = new Function('deps', `
    const {
      props, step, file, result, committed, previewing, committing,
      targetBookId, targetYear, canCommit, api, ElMessageBox, ElMessage, emit,
    } = deps
    let alive = true
    let importSeq = 0
    ${['preview', 'beforeClose', 'commit', 'reset'].map((name) => grabFn(name, IMPORT)).join('\n')}
    return { preview, beforeClose, commit, reset, unmount() { alive = false } }
  `)({
    ...state,
    targetBookId,
    targetYear,
    canCommit,
    api: {
      previewSubjectImport(...args) {
        calls.previews.push(args)
        return previewGate.promise
      },
      importSubjects(...args) {
        calls.imports.push(args)
        return importGate.promise
      },
    },
    ElMessageBox: {
      confirm() {
        calls.confirms++
        return confirmGate.promise
      },
    },
    ElMessage: {
      success(message) { calls.successes.push(message) },
      warning(message) { calls.warnings.push(message) },
    },
  })
  return {
    ...functions, ...state, props, targetBookId, targetYear,
    calls, previewGate, confirmGate, importGate,
  }
}

function makeTreeHarness() {
  const deleteGate = deferred()
  const confirmGate = deferred()
  const bookLoadGate = deferred()
  const loadGates = [deferred(), deferred()]
  const calls = {
    deletes: [], loads: 0, invalidated: [], notified: [],
    successes: [], warnings: [], confirms: 0,
  }
  const state = {
    store: {
      bookId: 7,
      canWrite: true,
      loadBooks: () => bookLoadGate.promise,
    },
    year: { value: 2026 },
    tree: { value: [{ id: 99 }] },
    busy: { value: false },
    removingId: { value: null },
    ElMessage: {
      success(message) { calls.successes.push(message) },
      warning(message) { calls.warnings.push(message) },
    },
  }
  let seq = 0
  const STALE = Symbol('stale')
  const functions = new Function('deps', `
    let alive = true
    let loadedContext = null
    const {
      store, year, tree, busy, removingId, ElMessage, ElMessageBox,
      api, run, isStale, ledgerCache, notifyBookChanged,
    } = deps
    ${['load', 'onSubjectsChanged', 'withBusy', 'remove', 'onImported'].map((name) => grabFn(name, TREE)).join('\n')}
    return {
      load, onSubjectsChanged, withBusy, remove, onImported,
      unmount() { alive = false },
    }
  `)({
    ...state,
    ElMessageBox: {
      confirm() {
        calls.confirms++
        return confirmGate.promise
      },
    },
    api: {
      subjectTree(...args) {
        calls.loads++
        return loadGates[calls.loads - 1].promise
      },
      deleteSubject(...args) {
        calls.deletes.push(args)
        return deleteGate.promise
      },
    },
    run: (task) => {
      const mine = ++seq
      return task().then((value) => (mine === seq ? value : STALE))
    },
    isStale: (value) => value === STALE,
    ledgerCache: { invalidateBook(bookId) { calls.invalidated.push(bookId) } },
    notifyBookChanged(bookId) { calls.notified.push(bookId) },
  })
  return {
    ...functions, ...state, calls, confirmGate, deleteGate, bookLoadGate, loadGates,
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

console.log('== 新增与编辑 ==')

await test('新增科目在途时再次回车只发一次请求', async () => {
  const harness = makeFormHarness()
  const first = harness.submit()
  const second = harness.submit()
  assert.equal(harness.calls.creates.length, 1)
  harness.requests[0].resolve({ id: 1, code: '1002', name: '银行存款' })
  await Promise.all([first, second])
})

await test('新增请求晚回时切了账套，不关闭新弹窗也不通知当前列表', async () => {
  const harness = makeFormHarness()
  const running = harness.submit()
  harness.store.bookId = 8
  harness.requests[0].resolve({ id: 1, code: '1002', name: '银行存款' })
  await running
  assert.deepEqual(harness.calls.creates[0].slice(0, 2).map((value) => (
    value && typeof value === 'object' ? value.year : value
  )), [7, 2026])
  assert.equal(harness.visible.value, true)
  assert.equal(harness.calls.saved, 0)
  assert.match(harness.calls.successes.join('\n'), /原账套/)
})

await test('新增弹窗关闭重开同一账套，旧请求不改写新会话表单也不通知', async () => {
  const harness = makeFormHarness()
  const running = harness.submit()
  harness.invalidateSession()
  harness.form.code = '1003'
  harness.form.name = '新会话科目'
  harness.requests[0].resolve({ id: 1, code: '1002', name: '银行存款' })
  await running
  assert.equal(harness.form.code, '1003')
  assert.equal(harness.form.name, '新会话科目')
  assert.equal(harness.calls.saved, 0)
})

await test('编辑科目在途时重复保存只发一次请求', async () => {
  const harness = makeEditHarness()
  const first = harness.submit()
  const second = harness.submit()
  assert.equal(harness.calls.updates.length, 1)
  harness.requests[0].resolve({ code: '1002', name: '银行存款' })
  await Promise.all([first, second])
})

await test('编辑请求晚回时已切换科目，不关闭新弹窗也不发保存通知', async () => {
  const harness = makeEditHarness()
  const running = harness.submit()
  harness.props.subject = { id: 52 }
  harness.requests[0].resolve({ code: '1002', name: '银行存款' })
  await running
  assert.deepEqual(harness.calls.updates[0].slice(0, 2), [7, 51])
  assert.equal(harness.visible.value, true)
  assert.equal(harness.calls.saved, 0)
  assert.match(harness.calls.successes.join('\n'), /原账套/)
})

await test('编辑弹窗关闭重开同一科目，旧请求不关闭新会话也不通知', async () => {
  const harness = makeEditHarness()
  const running = harness.submit()
  harness.invalidateSession()
  harness.requests[0].resolve({ code: '1002', name: '银行存款' })
  await running
  assert.equal(harness.visible.value, true)
  assert.equal(harness.calls.saved, 0)
})

await test('新增请求离页后不再提示成功、关闭弹窗或通知列表', async () => {
  const harness = makeFormHarness()
  const running = harness.submit()
  harness.unmount()
  harness.requests[0].resolve({ id: 1, code: '1002', name: '银行存款' })
  await running

  assert.equal(harness.calls.successes.length, 0)
  assert.equal(harness.calls.saved, 0)
  assert.equal(harness.visible.value, true)
  assert.equal(harness.saving.value, false)
})

await test('连续新增请求离页后不再接号、清名称或通知列表', async () => {
  const harness = makeFormHarness()
  harness.props.continuous = true
  harness.form.name = '银行存款'
  const running = harness.submit()
  harness.unmount()
  harness.requests[0].resolve({ id: 1, code: '1002', name: '银行存款' })
  await running

  assert.equal(harness.form.code, '1002')
  assert.equal(harness.form.name, '银行存款')
  assert.equal(harness.calls.saved, 0)
  assert.equal(harness.calls.successes.length, 0)
})

await test('编辑请求离页后不再提示成功、关闭弹窗或通知列表', async () => {
  const harness = makeEditHarness()
  const running = harness.submit()
  harness.unmount()
  harness.requests[0].resolve({ code: '1002', name: '银行存款' })
  await running

  assert.equal(harness.calls.successes.length, 0)
  assert.equal(harness.calls.saved, 0)
  assert.equal(harness.visible.value, true)
  assert.equal(harness.saving.value, false)
})

await test('新增与编辑失败回包在离页后不再弹兜底错误', async () => {
  for (const harness of [makeFormHarness(), makeEditHarness()]) {
    const running = harness.submit()
    harness.unmount()
    harness.requests[0].reject(new Error('network'))
    await running

    assert.equal(harness.calls.errors.length, 0)
    assert.equal(harness.saving.value, false)
  }
})

await test('科目新增与编辑在途时，取消与关闭入口都被锁住', () => {
  for (const source of [FORM, EDIT]) {
    assert.match(source, /:before-close="beforeClose"/)
    assert.match(source, /<el-button :disabled="saving" @click="visible = false">/)
    assert.match(source, /:loading="saving" :disabled="saving" @click="submit"/)
  }
  for (const harness of [makeFormHarness(), makeEditHarness()]) {
    let closed = 0
    harness.saving.value = true
    harness.beforeClose(() => { closed += 1 })
    assert.equal(closed, 0)
    harness.saving.value = false
    harness.beforeClose(() => { closed += 1 })
    assert.equal(closed, 1)
  }
})

console.log('== 覆盖导入 ==')

await test('预览请求期间切换账套，旧预览不把新向导推进到确认页', async () => {
  const harness = makeImportHarness()
  const running = harness.preview()
  harness.props.bookId = 8
  harness.previewGate.resolve({ ok: true, current: {} })
  await running
  assert.deepEqual(harness.calls.previews[0], [7, harness.file.value, 2026])
  assert.equal(harness.step.value, 'upload')
  assert.equal(harness.previewing.value, false)
})

await test('预览期间关闭重开，旧响应不覆盖新向导', async () => {
  const harness = makeImportHarness()
  const running = harness.preview()
  harness.reset()
  harness.previewGate.resolve({ ok: true, current: { can_overwrite: true } })
  await running
  assert.equal(harness.step.value, 'upload')
  assert.deepEqual(harness.result.value.current, {})
})

await test('覆盖确认框还在时重复点确认只弹一次，换目标后不执行导入', async () => {
  const harness = makeImportHarness()
  harness.step.value = 'preview'
  const first = harness.commit()
  const second = harness.commit()
  assert.equal(harness.calls.confirms, 1)
  harness.props.bookId = 8
  harness.confirmGate.resolve()
  await Promise.all([first, second])
  assert.equal(harness.calls.imports.length, 0)
  assert.equal(harness.committing.value, false)
  assert.match(harness.calls.warnings.join('\n'), /未执行覆盖导入/)
})

await test('覆盖确认与导入期间不能从关闭入口离开，取消后恢复', async () => {
  const harness = makeImportHarness()
  harness.step.value = 'preview'
  const running = harness.commit()
  assert.equal(harness.committing.value, true)
  let closed = 0
  harness.beforeClose(() => { closed += 1 })
  assert.equal(closed, 0)

  harness.confirmGate.reject(new Error('cancel'))
  await running
  harness.beforeClose(() => { closed += 1 })
  assert.equal(closed, 1)
  assert.equal(harness.committing.value, false)
})

await test('覆盖请求在途切换账套时仍写原目标，但不完成或刷新新向导', async () => {
  const harness = makeImportHarness()
  harness.step.value = 'preview'
  const running = harness.commit()
  await waitUntil(() => harness.calls.confirms === 1, '没有打开覆盖确认框')
  harness.confirmGate.resolve()
  await waitUntil(() => harness.calls.imports.length === 1, '没有发出覆盖导入')
  harness.props.bookId = 8
  harness.importGate.resolve({ deleted: 1, created: 2, code_rule: '4-2-2' })
  await running
  assert.deepEqual(harness.calls.imports[0], [7, harness.file.value, 2026])
  assert.notEqual(harness.step.value, 'done')
  assert.equal(harness.calls.emits, 0)
  assert.equal(harness.committing.value, false)
  assert.match(harness.calls.successes.join('\n'), /原账套/)
})

await test('科目导入预览离页后不再推进已卸载弹窗', async () => {
  const harness = makeImportHarness()
  const originalResult = harness.result.value
  const running = harness.preview()
  harness.unmount()
  harness.previewGate.resolve({ ok: true, current: { can_overwrite: true } })
  await running

  assert.equal(harness.step.value, 'upload')
  assert.equal(harness.result.value, originalResult)
  assert.equal(harness.previewing.value, false)
})

await test('覆盖确认框等待期间离页，不再发出删除并覆盖科目的请求', async () => {
  const harness = makeImportHarness()
  harness.step.value = 'preview'
  const running = harness.commit()
  await waitUntil(() => harness.calls.confirms === 1, '没有打开覆盖确认框')
  harness.unmount()
  harness.confirmGate.resolve()
  await new Promise((resolve) => setImmediate(resolve))
  harness.importGate.resolve({ deleted: 1, created: 2, code_rule: '4-2-2' })
  await running

  assert.equal(harness.calls.imports.length, 0)
  assert.equal(harness.step.value, 'preview')
  assert.equal(harness.calls.emits, 0)
  assert.equal(harness.committing.value, false)
})

await test('覆盖导入请求离页后不再进入完成态或通知当前页面', async () => {
  const harness = makeImportHarness()
  harness.step.value = 'preview'
  const running = harness.commit()
  await waitUntil(() => harness.calls.confirms === 1, '没有打开覆盖确认框')
  harness.confirmGate.resolve()
  await waitUntil(() => harness.calls.imports.length === 1, '没有发出覆盖导入')
  harness.unmount()
  harness.importGate.resolve({ deleted: 1, created: 2, code_rule: '4-2-2' })
  await running

  assert.notEqual(harness.step.value, 'done')
  assert.equal(harness.calls.emits, 0)
  assert.equal(harness.committing.value, false)
})

await test('覆盖导入请求离页且目标已变时，不再弹原账套成功提示', async () => {
  const harness = makeImportHarness()
  harness.step.value = 'preview'
  const running = harness.commit()
  await waitUntil(() => harness.calls.confirms === 1, '没有打开覆盖确认框')
  harness.confirmGate.resolve()
  await waitUntil(() => harness.calls.imports.length === 1, '没有发出覆盖导入')
  harness.unmount()
  harness.props.bookId = 8
  harness.importGate.resolve({ deleted: 1, created: 2, code_rule: '4-2-2' })
  await running

  assert.equal(harness.calls.successes.length, 0)
  assert.equal(harness.calls.emits, 0)
  assert.equal(harness.committing.value, false)
})

await test('科目导入弹窗卸载钩子会停止迟到回包副作用', () => {
  assert.match(IMPORT, /onBeforeUnmount\(\(\) => \{\s*alive = false\s*\}\)/)
})

console.log('== 科目树 ==')

await test('旧账套的科目树响应不覆盖新账套的树', async () => {
  const harness = makeTreeHarness()
  const running = harness.load()
  harness.store.bookId = 8
  harness.loadGates[0].resolve([{ id: 1 }])
  await running
  assert.deepEqual(harness.tree.value, [])
})

await test('删除确认期间切换账套时不删原科目', async () => {
  const harness = makeTreeHarness()
  const running = harness.remove({ id: 51, code: '1002', name: '银行存款' })
  await waitUntil(() => harness.calls.confirms === 1, '没有打开删除确认框')
  harness.store.bookId = 8
  harness.confirmGate.resolve()
  await running
  assert.equal(harness.calls.deletes.length, 0)
  assert.equal(harness.busy.value, false)
  assert.match(harness.calls.warnings.join('\n'), /未删除原科目/)
})

await test('删除请求在途切换账套时只完成原账套删除，不刷新新账套', async () => {
  const harness = makeTreeHarness()
  const running = harness.remove({ id: 51, code: '1002', name: '银行存款' })
  await waitUntil(() => harness.calls.confirms === 1, '没有打开删除确认框')
  harness.confirmGate.resolve()
  await waitUntil(() => harness.calls.deletes.length === 1, '没有发出删除请求')
  harness.store.bookId = 8
  harness.deleteGate.resolve()
  await running
  assert.deepEqual(harness.calls.deletes[0], [7, 51])
  assert.deepEqual(harness.calls.invalidated, [7])
  assert.deepEqual(harness.calls.notified, [7])
  assert.equal(harness.calls.loads, 0)
  assert.match(harness.calls.successes.join('\n'), /原账套/)
})

await test('删除确认框等待期间离页，不再发出删除科目请求', async () => {
  const harness = makeTreeHarness()
  const running = harness.remove({ id: 51, code: '1002', name: '银行存款' })
  await waitUntil(() => harness.calls.confirms === 1, '没有打开删除确认框')
  harness.unmount()
  harness.confirmGate.resolve()
  await new Promise((resolve) => setImmediate(resolve))
  harness.deleteGate.resolve()
  await new Promise((resolve) => setImmediate(resolve))
  if (harness.calls.loads > 0) harness.loadGates[0].resolve([])
  await running

  assert.equal(harness.calls.deletes.length, 0)
  assert.equal(harness.busy.value, false)
})

await test('删除请求在途离页后仍作废缓存与通知，但不再刷新旧页面或弹完成提示', async () => {
  const harness = makeTreeHarness()
  const running = harness.remove({ id: 51, code: '1002', name: '银行存款' })
  await waitUntil(() => harness.calls.confirms === 1, '没有打开删除确认框')
  harness.confirmGate.resolve()
  await waitUntil(() => harness.calls.deletes.length === 1, '没有发出删除请求')
  harness.unmount()
  harness.deleteGate.resolve()
  await new Promise((resolve) => setImmediate(resolve))
  if (harness.calls.loads > 0) harness.loadGates[0].resolve([])
  await running

  assert.deepEqual(harness.calls.invalidated, [7])
  assert.deepEqual(harness.calls.notified, [7])
  assert.equal(harness.calls.loads, 0)
  assert.equal(harness.calls.successes.length, 0)
  assert.equal(harness.busy.value, false)
})

await test('科目变更通知在离页后仍作废缓存，但不再向旧页面发树请求', async () => {
  const harness = makeTreeHarness()
  harness.unmount()
  const running = harness.onSubjectsChanged(7, 2026)
  await new Promise((resolve) => setImmediate(resolve))
  if (harness.calls.loads > 0) harness.loadGates[0].resolve([])
  await running

  assert.deepEqual(harness.calls.invalidated, [7])
  assert.deepEqual(harness.calls.notified, [7])
  assert.equal(harness.calls.loads, 0)
})

await test('科目导入完成回调离页后仍同步缓存，但不再刷新或弹旧提示', async () => {
  const harness = makeTreeHarness()
  const running = harness.onImported()
  harness.unmount()
  harness.bookLoadGate.resolve()
  await new Promise((resolve) => setImmediate(resolve))
  if (harness.calls.loads > 0) harness.loadGates[0].resolve([])
  await running

  assert.deepEqual(harness.calls.invalidated, [7])
  assert.deepEqual(harness.calls.notified, [7])
  assert.equal(harness.calls.loads, 0)
  assert.equal(harness.calls.successes.length, 0)
})

await test('科目树页面卸载钩子会作废在途加载并停止后续副作用', () => {
  assert.match(TREE, /onBeforeUnmount\(\(\) => \{\s*alive = false\s*invalidate\(\)\s*\}\)/)
})

await test('覆盖导入确认期间，关闭、取消与返回改文件入口均被禁用', () => {
  assert.match(IMPORT, /:before-close="beforeClose"/)
  assert.match(IMPORT, /v-if="step === 'preview'" :disabled="committing"/)
  assert.match(IMPORT, /v-if="step !== 'done'" :disabled="committing"/)
  assert.match(IMPORT, /:disabled="!canCommit \|\| committing"/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
