/**
 * 创建账套在页面卸载后的返回路径。
 *
 * 账套已经建好可以刷新列表，但不能在后台切走当前账套，
 * 也不能继续弹旧组件的向导或提示。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/book/BookManager.vue', import.meta.url), 'utf8')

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

function makeHarness(handlers = {}) {
  const calls = {
    creates: [], listLoads: 0, markers: [], books: [],
    successes: [], warnings: [], errors: [],
  }
  const form = { company_name: '甲公司', name: '主账', aliases: '', start_month: 1 }
  const saving = { value: false }
  const visible = { value: true }
  const initBookId = { value: 0 }
  const initVisible = { value: false }
  const api = {
    createBook(payload) {
      calls.creates.push(payload)
      return (handlers.createBook || (async () => ({ id: 9, company_name: '甲公司', name: '主账' })))(payload)
    },
  }
  const store = {
    async loadBooks() {
      calls.listLoads++
      return handlers.loadBooks ? handlers.loadBooks() : undefined
    },
    setLastCreatedBook(id) { calls.markers.push(id) },
    async setBook(id) {
      calls.books.push(id)
      return handlers.setBook ? handlers.setBook(id) : undefined
    },
  }
  const page = new Function('deps', `
    let viewAlive = true
    const { saving, form, visible, initBookId, initVisible, api, store, ElMessage } = deps
    ${grabFn('submit')}
    return {
      submit,
      unmount() { viewAlive = false },
    }
  `)({
    saving,
    form,
    visible,
    initBookId,
    initVisible,
    api,
    store,
    ElMessage: {
      success(message) { calls.successes.push(message) },
      warning(message) { calls.warnings.push(message) },
      error(message) { calls.errors.push(message) },
    },
  })
  return {
    ...page, calls, saving, form, visible, initBookId, initVisible,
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

await test('创建请求在途离开页面，只刷新账套列表而不切当前账套', async () => {
  const create = deferred()
  const page = makeHarness({ createBook: () => create.promise })
  const saving = page.submit()
  page.unmount()

  create.resolve({ id: 9, company_name: '甲公司', name: '主账' })
  await saving

  assert.equal(page.calls.listLoads, 1)
  assert.deepEqual(page.calls.markers, [])
  assert.deepEqual(page.calls.books, [])
  assert.equal(page.visible.value, true)
  assert.equal(page.initVisible.value, false)
  assert.deepEqual(page.calls.successes, [])
})

await test('创建后刷新列表期间离开，不再切换当前账套或打开向导', async () => {
  const list = deferred()
  const page = makeHarness({ loadBooks: () => list.promise })
  const saving = page.submit()
  await new Promise((resolve) => setImmediate(resolve))
  assert.deepEqual(page.calls.markers, [9])

  page.unmount()
  list.resolve()
  await saving

  assert.deepEqual(page.calls.books, [])
  assert.equal(page.visible.value, true)
  assert.equal(page.initVisible.value, false)
  assert.deepEqual(page.calls.successes, [])
})

await test('切换新账套期间页面重挂，旧实例不再提示或改向导弹窗', async () => {
  const setBook = deferred()
  const page = makeHarness({ setBook: () => setBook.promise })
  const saving = page.submit()
  await new Promise((resolve) => setImmediate(resolve))
  await new Promise((resolve) => setImmediate(resolve))
  assert.deepEqual(page.calls.books, [9])

  page.unmount()
  setBook.resolve()
  await saving

  assert.equal(page.visible.value, true)
  assert.equal(page.initVisible.value, false)
  assert.deepEqual(page.calls.successes, [])
})

await test('离开页面后才返回的创建错误不再打扰当前页面', async () => {
  const create = deferred()
  const page = makeHarness({ createBook: () => create.promise })
  const saving = page.submit()
  page.unmount()

  create.reject(new Error('创建失败'))
  await saving

  assert.deepEqual(page.calls.errors, [])
  assert.equal(page.saving.value, false)
})

await test('创建成功但列表刷新失败时，不报创建失败并关闭创建弹窗', async () => {
  const page = makeHarness({
    loadBooks: async () => { throw new Error('列表刷新失败') },
  })

  await page.submit()

  assert.equal(page.calls.creates.length, 1)
  assert.equal(page.visible.value, false)
  assert.deepEqual(page.calls.errors, [])
  assert.match(page.calls.warnings.join('\n'), /账套.*已创建，但列表刷新失败/)
  assert.deepEqual(page.calls.books, [])
})

await test('创建成功但切换新账套失败时，不报创建失败并关闭创建弹窗', async () => {
  const page = makeHarness({
    setBook: async () => { throw new Error('期间加载失败') },
  })

  await page.submit()

  assert.equal(page.calls.creates.length, 1)
  assert.equal(page.calls.listLoads, 1)
  assert.equal(page.visible.value, false)
  assert.deepEqual(page.calls.errors, [])
  assert.match(page.calls.warnings.join('\n'), /账套.*已创建，但切换到新账套失败/)
})

await test('创建、刷新并切换都成功时，关闭创建弹窗并打开初始化向导', async () => {
  const page = makeHarness()

  await page.submit()

  assert.deepEqual(page.calls.markers, [9])
  assert.equal(page.calls.listLoads, 1)
  assert.deepEqual(page.calls.books, [9])
  assert.equal(page.visible.value, false)
  assert.equal(page.initBookId.value, 9)
  assert.equal(page.initVisible.value, true)
  assert.match(page.calls.successes.join('\n'), /已创建，标准科目表已装载/)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  book_manager_unmount_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
