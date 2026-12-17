/**
 * 期初余额的账套/年度上下文。
 *
 * 这一页的保存是整年替换。等待确认或请求响应时如果账套、年度已经改变，
 * 旧页面既不能把旧加载写进新上下文，也不能把旧行保存到新账套。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/views/book/OpeningBalance.vue', import.meta.url), 'utf8')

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

function makeLoadHarness() {
  const request = deferred()
  let stale = false
  const calls = { gets: [], errors: [], routes: [] }
  const store = { bookId: 7, currentYear: 2026 }
  const data = { value: { year: 2026, marker: 'old', subjects: [] } }
  const loadError = { value: '' }
  const api = {
    getOpenings(...args) {
      calls.gets.push(args)
      return request.promise
    },
  }
  const load = new Function('deps', `
    let loadedContext = deps.loadedContext
    const {
      store, data, amounts, sides, drafts, dirty,
      loadError, router, api, run, isStale, ElMessage,
    } = deps
    ${grabFn('clearData', SRC)}
    ${grabFn('load', SRC)}
    return load
  `)({
    loadedContext: { bookId: 7, year: 2026 },
    store,
    data,
    amounts: {},
    sides: {},
    drafts: {},
    dirty: { value: false },
    loadError,
    router: { push(path) { calls.routes.push(path) } },
    api,
    run: (task) => task(),
    isStale: () => stale,
    ElMessage: { error(message) { calls.errors.push(message) } },
  })
  return {
    calls, store, data, loadError, load,
    resolve: (value) => request.resolve(value),
    reject: (error) => request.reject(error),
    setStale: () => { stale = true },
  }
}

function makeSaveHarness({
  subjects = [],
  storedCount = 0,
} = {}) {
  const request = deferred()
  const confirm = deferred()
  const calls = {
    sets: [], confirms: [], init: [], loads: [],
    successes: [], warnings: [], errors: [],
  }
  const saving = { value: false }
  const store = {
    bookId: 7,
    currentYear: 2026,
    markInit(bookId, init) { calls.init.push([bookId, init]) },
  }
  const data = { value: { year: 2026, subjects } }
  const api = {
    setOpenings(...args) {
      calls.sets.push(args)
      return request.promise
    },
  }
  const save = new Function('deps', `
    let loadedContext = deps.loadedContext
    const {
      saving, store, data, balanced, diffTag, storedCount,
      api, ElMessage, ElMessageBox, load,
    } = deps
    const amountOf = (row) => row.__amount || 0n
    const signedText = (row) => row.__signed || '0'
    ${grabFn('save', SRC)}
    return save
  `)({
    loadedContext: { bookId: 7, year: 2026 },
    saving,
    store,
    data,
    balanced: { value: true },
    diffTag: { value: '' },
    storedCount: { value: storedCount },
    api,
    ElMessage: {
      success(message) { calls.successes.push(message) },
      warning(message) { calls.warnings.push(message) },
      error(message) { calls.errors.push(message) },
    },
    ElMessageBox: {
      confirm(...args) {
        calls.confirms.push(args)
        return confirm.promise
      },
    },
    async load() { calls.loads.push([store.bookId, store.currentYear]) },
  })
  return {
    calls, saving, store, data, save,
    resolveConfirm: () => confirm.resolve(),
    rejectConfirm: () => confirm.reject(new Error('cancel')),
    resolveSave: (value) => request.resolve(value),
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

console.log('== 期初加载 ==')

for (const [label, mutate] of [
  ['账套', (harness) => { harness.store.bookId = 8 }],
  ['年度', (harness) => { harness.store.currentYear = 2027 }],
]) {
  await test(`请求期间切换${label}，旧期初不能落到当前页面`, async () => {
    const harness = makeLoadHarness()
    const loading = harness.load()
    mutate(harness)
    harness.data.value = { year: harness.store.currentYear, marker: 'new-page', subjects: [] }
    harness.resolve({
      year: 2026,
      editable: true,
      reason: '',
      subjects: [{ id: 1, amount: '10' }],
    })
    await loading

    assert.equal(harness.data.value.marker, 'new-page')
    assert.deepEqual(harness.calls.gets, [[7, 2026]])
  })
}

await test('通用守卫认定结果过期后，不写当前页面', async () => {
  const harness = makeLoadHarness()
  const loading = harness.load()
  harness.setStale()
  harness.resolve({ year: 2026, editable: true, subjects: [] })
  await loading

  assert.deepEqual(harness.data.value.subjects, [])
  assert.deepEqual(harness.calls.gets, [[7, 2026]])
})

await test('旧请求失败晚回，不清掉已经换好的新页面', async () => {
  const harness = makeLoadHarness()
  const loading = harness.load()
  harness.store.bookId = 8
  harness.data.value = { year: 2026, marker: 'new-page', subjects: [] }
  harness.reject(new Error('旧账套请求超时'))
  await loading

  assert.equal(harness.data.value.marker, 'new-page')
  assert.equal(harness.calls.errors.length, 0)
})

console.log('\n== 期初保存 ==')

await test('空表清空确认期间切换年度，不把清空带到另一年', async () => {
  const harness = makeSaveHarness({ storedCount: 3 })
  const saving = harness.save()
  await waitUntil(() => harness.calls.confirms.length === 1, '没有打开清空确认')
  await harness.save()
  assert.equal(harness.calls.confirms.length, 1)

  harness.store.currentYear = 2027
  harness.resolveConfirm()
  await saving

  assert.equal(harness.calls.sets.length, 0)
  assert.match(harness.calls.warnings.join('\n'), /未保存原期初余额/)
  assert.equal(harness.saving.value, false)
})

await test('取消清空确认后释放保存锁，允许重新检查', async () => {
  const harness = makeSaveHarness({ storedCount: 3 })
  const saving = harness.save()
  await waitUntil(() => harness.calls.confirms.length === 1, '没有打开清空确认')
  harness.rejectConfirm()
  await saving

  assert.equal(harness.calls.sets.length, 0)
  assert.equal(harness.saving.value, false)
})

await test('保存请求期间切换账套，只完成原账套写入且不刷新新页面', async () => {
  const harness = makeSaveHarness({
    subjects: [{ id: 1, is_leaf: true, __amount: 10n, __signed: '10.00' }],
  })
  const saving = harness.save()
  await waitUntil(() => harness.calls.sets.length === 1, '没有发出期初保存')

  harness.store.bookId = 8
  harness.resolveSave({ init: { year: 2026, openings_ready: true } })
  await saving

  assert.deepEqual(harness.calls.sets[0], [
    7, [{ subject_id: 1, amount: '10.00' }], 2026,
  ])
  assert.equal(harness.calls.init[0][0], 7)
  assert.equal(harness.calls.loads.length, 0)
  assert.match(harness.calls.successes.join('\n'), /原账套/)
  assert.equal(harness.saving.value, false)
})

console.log('\n== 保存期间的编辑 ==')

await test('保存期间金额与方向事件都不能再改草稿', async () => {
  const amounts = {}
  const drafts = {}
  const sides = { 1: '借' }
  const data = { value: { editable: true } }
  let sanitizeCalls = 0
  const { typeAmount, flip } = new Function('deps', `
    const {
      saving, data, amounts, drafts, sides, ElMessage,
      sanitizeAmountDetailed, amountInputText,
    } = deps
    ${grabFn('typeAmount', SRC)}
    ${grabFn('flip', SRC)}
    return { typeAmount, flip }
  `)({
    saving: { value: true },
    data,
    amounts,
    drafts,
    sides,
    ElMessage: { error() {}, warning() {} },
    sanitizeAmountDetailed() {
      sanitizeCalls++
      return { value: '999', notices: [] }
    },
    amountInputText: (typed) => typed,
  })

  typeAmount({ id: 1, is_leaf: true, code: '1001', name: '库存现金' }, '999')
  flip({ id: 1, is_leaf: true })

  assert.equal(sanitizeCalls, 0)
  assert.deepEqual(amounts, {})
  assert.deepEqual(drafts, {})
  assert.equal(sides[1], '借')
})

await test('保存期间导入回调直接拒绝，不覆盖正在保存的快照', async () => {
  const warnings = []
  const applyImport = new Function('deps', `
    const { saving, ElMessage } = deps
    ${grabFn('applyImport', SRC)}
    return applyImport
  `)({
    saving: { value: true },
    ElMessage: {
      warning(message) { warnings.push(message) },
      error() {},
      success() {},
    },
  })

  applyImport({ rows: [{ subject_id: 1, signed: '999' }], year: 2026 })
  assert.match(warnings.join('\n'), /期初余额正在保存/)
})

await test('金额输入、方向标签与导入按钮都在保存期间禁用', () => {
  assert.match(SRC, /v-if="s\.is_leaf"[\s\S]{0,160}:disabled="!data\.editable \|\| saving"/)
  assert.match(SRC, /:disabled="initBlocking \|\| saving" @click="importVisible = true"/)
  assert.match(SRC, /:class="\{ flip: s\.is_leaf, 'is-disabled': s\.is_leaf && saving \}"/)
  assert.match(grabFn('flip', SRC), /if \(saving\.value/)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  opening_balance_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
