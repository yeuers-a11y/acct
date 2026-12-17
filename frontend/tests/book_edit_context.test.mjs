/**
 * 账套编辑弹窗的异步边界。
 *
 * 详情请求晚回不能把刚打开的另一个账套表单改掉；保存响应也不能关闭
 * 用户后来打开的另一份账套编辑框。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/views/book/BookManager.vue', import.meta.url), 'utf8')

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
  const promise = new Promise((res) => { resolve = res })
  return { promise, resolve }
}

function makeHarness(handlers = {}) {
  let requestSequence = 0
  let latestRequest = 0
  const STALE = Symbol('stale')
  const pendingDetails = []
  const pendingSaves = []
  const calls = {
    gets: [], updates: [], listLoads: [], messages: [],
    success: [], warning: [], error: [],
  }
  const editVisible = { value: false }
  const editTarget = { value: null }
  const editForm = { company_name: '', name: '', aliases: '', subject_code_rule: '4-2-2-2' }
  const usedLevel = { value: 2 }
  const editDetailLoading = { value: false }
  const saving = { value: false }
  const api = {
    getBook(id) {
      calls.gets.push(id)
      const request = deferred()
      pendingDetails.push({ id, ...request })
      return request.promise
    },
    updateBook(...args) {
      calls.updates.push(args)
      const request = deferred()
      pendingSaves.push(request)
      return request.promise
    },
  }
  const functions = new Function('deps', `
    let viewAlive = true
    const {
      editVisible, editTarget, editForm, usedLevel,
      editDetailLoading, saving, api, store,
      runEditDetail, isEditDetailStale, ElMessage,
    } = deps
    ${grabFn('openEdit', SRC)}
    ${grabFn('submitEdit', SRC)}
    return {
      openEdit,
      submitEdit,
      unmount() { viewAlive = false },
    }
  `)({
    editVisible,
    editTarget,
    editForm,
    usedLevel,
    editDetailLoading,
    saving,
    api,
    store: {
      async loadBooks() {
        calls.listLoads.push(true)
        return handlers.loadBooks ? handlers.loadBooks() : undefined
      },
    },
    runEditDetail(task) {
      const mine = ++requestSequence
      latestRequest = mine
      return task().then((value) => mine === latestRequest ? value : STALE)
    },
    isEditDetailStale: (value) => value === STALE,
    ElMessage: {
      success(message) { calls.success.push(message); calls.messages.push(message) },
      warning(message) { calls.warning.push(message); calls.messages.push(message) },
      error(message) { calls.error.push(message); calls.messages.push(message) },
    },
  })
  return {
    ...functions,
    ...{
      editVisible, editTarget, editForm, usedLevel,
      editDetailLoading, saving, calls, pendingDetails, pendingSaves,
    },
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

console.log('== 账套详情回填 ==')

await test('先打开的账套晚回，不覆盖刚切到的另一本账', async () => {
  const harness = makeHarness()
  const first = harness.openEdit({ id: 1, company_name: '甲公司', name: '主账' })
  const second = harness.openEdit({ id: 2, company_name: '乙公司', name: '副账' })

  harness.pendingDetails[0].resolve({
    id: 1, aliases: '甲的别名', subject_code_rule: '4-3-3', subject_max_level: 4,
  })
  await first
  assert.equal(harness.editTarget.value.id, 2)
  assert.equal(harness.editForm.company_name, '乙公司')
  assert.equal(harness.editForm.aliases, '')
  assert.equal(harness.usedLevel.value, 2)

  harness.pendingDetails[1].resolve({
    id: 2, aliases: '乙的别名', subject_code_rule: '4-2-2', subject_max_level: 3,
  })
  await second
  assert.equal(harness.editTarget.value.id, 2)
  assert.equal(harness.editForm.aliases, '乙的别名')
  assert.equal(harness.usedLevel.value, 3)
})

await test('同一账套重新打开后，前一趟详情不能冲掉新输入', async () => {
  const harness = makeHarness()
  const first = harness.openEdit({ id: 1, company_name: '甲公司', name: '主账' })
  const second = harness.openEdit({ id: 1, company_name: '甲公司', name: '主账' })
  harness.editForm.aliases = '刚输入的新别名'

  harness.pendingDetails[0].resolve({
    id: 1, aliases: '旧详情', subject_code_rule: '4-3-3', subject_max_level: 4,
  })
  await first
  assert.equal(harness.editForm.aliases, '刚输入的新别名')
  assert.equal(harness.usedLevel.value, 2)

  harness.pendingDetails[1].resolve({
    id: 1, aliases: '最新详情', subject_code_rule: '4-2-2', subject_max_level: 3,
  })
  await second
  assert.equal(harness.editForm.aliases, '最新详情')
})

await test('关闭弹窗后详情才回来，不重新写回已关闭的表单', async () => {
  const harness = makeHarness()
  const opening = harness.openEdit({ id: 1, company_name: '甲公司', name: '主账' })
  harness.editVisible.value = false
  harness.pendingDetails[0].resolve({
    id: 1, aliases: '迟到别名', subject_code_rule: '4-3-3', subject_max_level: 4,
  })
  await opening

  assert.equal(harness.editForm.aliases, '')
  assert.equal(harness.usedLevel.value, 2)
})

console.log('\n== 账套保存 ==')

await test('详情还在加载时不能提交半份表单', async () => {
  const harness = makeHarness()
  const opening = harness.openEdit({ id: 1, company_name: '甲公司', name: '主账' })
  harness.editDetailLoading.value = true

  await harness.submitEdit()
  assert.equal(harness.calls.updates.length, 0)

  harness.editVisible.value = false
  harness.pendingDetails[0].resolve({
    id: 1, aliases: '', subject_code_rule: '4-2-2-2', subject_max_level: 2,
  })
  await opening
})

await test('连续点击保存只提交一次', async () => {
  const harness = makeHarness()
  const opening = harness.openEdit({ id: 1, company_name: '甲公司', name: '主账' })
  harness.pendingDetails[0].resolve({
    id: 1, aliases: '', subject_code_rule: '4-2-2-2', subject_max_level: 2,
  })
  await opening

  const first = harness.submitEdit()
  await harness.submitEdit()
  assert.equal(harness.calls.updates.length, 1)
  harness.pendingSaves[0].resolve({ deleted: false })
  await first
  assert.equal(harness.saving.value, false)
})

await test('保存响应晚回时不关闭后来打开的另一本账套', async () => {
  const harness = makeHarness()
  const opening = harness.openEdit({ id: 1, company_name: '甲公司', name: '主账' })
  harness.pendingDetails[0].resolve({
    id: 1, aliases: '', subject_code_rule: '4-2-2-2', subject_max_level: 2,
  })
  await opening

  const saving = harness.submitEdit()
  const nextOpening = harness.openEdit({ id: 2, company_name: '乙公司', name: '副账' })
  harness.pendingSaves[0].resolve({ deleted: false })
  await saving
  harness.pendingDetails[1].resolve({
    id: 2, aliases: '', subject_code_rule: '4-2-2-2', subject_max_level: 2,
  })
  await nextOpening

  assert.equal(harness.editVisible.value, true)
  assert.equal(harness.editTarget.value.id, 2)
  assert.match(harness.calls.messages.join('\n'), /原账套已保存/)
})

await test('保存成功但列表刷新失败时，不报保存失败并关掉已完成弹窗', async () => {
  const harness = makeHarness({
    loadBooks: async () => { throw new Error('列表刷新失败') },
  })
  const opening = harness.openEdit({ id: 1, company_name: '甲公司', name: '主账' })
  harness.pendingDetails[0].resolve({
    id: 1, aliases: '', subject_code_rule: '4-2-2-2', subject_max_level: 2,
  })
  await opening

  const saving = harness.submitEdit()
  harness.pendingSaves[0].resolve({ deleted: false })
  await saving

  assert.equal(harness.calls.updates.length, 1)
  assert.equal(harness.editVisible.value, false)
  assert.deepEqual(harness.calls.error, [])
  assert.match(harness.calls.warning.join('\n'), /账套已保存，但列表刷新失败/)
})

await test('保存响应在页面离开后才回来，不再弹成功或失败提示', async () => {
  const harness = makeHarness()
  const opening = harness.openEdit({ id: 1, company_name: '甲公司', name: '主账' })
  harness.pendingDetails[0].resolve({
    id: 1, aliases: '', subject_code_rule: '4-2-2-2', subject_max_level: 2,
  })
  await opening

  const saving = harness.submitEdit()
  harness.unmount()
  harness.pendingSaves[0].resolve({ deleted: false })
  await saving

  assert.deepEqual(harness.calls.messages, [])
  assert.equal(harness.saving.value, false)
})

await test('保存已在刷新列表时离开页面，刷新失败也不弹迟到提示', async () => {
  let rejectList
  const list = new Promise((_, reject) => { rejectList = reject })
  const harness = makeHarness({ loadBooks: () => list })
  const opening = harness.openEdit({ id: 1, company_name: '甲公司', name: '主账' })
  harness.pendingDetails[0].resolve({
    id: 1, aliases: '', subject_code_rule: '4-2-2-2', subject_max_level: 2,
  })
  await opening

  const saving = harness.submitEdit()
  harness.pendingSaves[0].resolve({ deleted: false })
  await new Promise((resolve) => setImmediate(resolve))
  harness.unmount()
  rejectList(new Error('列表刷新失败'))
  await saving

  assert.deepEqual(harness.calls.messages, [])
  assert.equal(harness.saving.value, false)
})

await test('新建与编辑账套保存时冻结表单和全部关闭入口', () => {
  for (const title of ['新建账套', '编辑账套']) {
    const titleAt = SRC.indexOf(`title="${title}"`)
    assert.ok(titleAt > 0, `找不到${title}弹窗`)
    const dialogStart = SRC.lastIndexOf('<el-dialog', titleAt)
    const dialogHead = SRC.slice(dialogStart, SRC.indexOf('>', titleAt) + 1)
    assert.match(dialogHead, /:close-on-click-modal="!saving"/)
    assert.match(dialogHead, /:close-on-press-escape="!saving"/)
    assert.match(dialogHead, /:show-close="!saving"/)

    const formStart = SRC.indexOf('<el-form', titleAt)
    const formHead = SRC.slice(formStart, SRC.indexOf('>', formStart) + 1)
    assert.match(formHead, /:disabled="saving"/)

    const dialogEnd = SRC.indexOf('</el-dialog>', formStart)
    const buttons = SRC.slice(dialogStart, dialogEnd)
    assert.match(buttons, /:disabled="saving"[^>]*>(关闭|取消)</)
  }
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  book_edit_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
