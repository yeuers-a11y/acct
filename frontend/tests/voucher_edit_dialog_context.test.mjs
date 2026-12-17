import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/views/voucher/VoucherEdit.vue', import.meta.url), 'utf8')

function grabFn(name, source = SRC) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(source)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const start = match.index
  let depth = 0
  let quote = null
  let cursor = source.indexOf('(', start)
  for (; cursor < source.length; cursor++) {
    const char = source[cursor]
    if (quote) {
      if (char === '\\') { cursor++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue }
    if (char === '(') depth++
    else if (char === ')' && --depth === 0) break
  }
  assert.equal(source[cursor], ')', `${name} 的参数表没配平`)
  const bodyStart = source.indexOf('{', cursor)
  assert.notEqual(bodyStart, -1, `${name} 没有函数体`)
  depth = 0
  quote = null
  for (let index = bodyStart; index < source.length; index++) {
    const char = source[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue }
    if (char === '{') depth++
    else if (char === '}' && --depth === 0) return source.slice(start, index + 1)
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

function splitPage() {
  const store = { bookId: 1, periodId: 5, currentYear: 2026 }
  const voucherId = { value: 7 }
  const pageTarget = { value: 'voucher-edit|7||' }
  const splitVisible = { value: false }
  const canSplit = { value: true }
  const said = []
  const calls = { split: [], load: 0, neighbour: 0 }
  let flush = deferred()
  let splitRequest = deferred()
  let flushCalls = 0
  const factory = new Function('deps', `
    let viewAlive = true
    let openingSplit = false
    let splitting = false
    const canSplit = deps.canSplit
    const flushIfDirty = deps.flushIfDirty
    const splitVisible = deps.splitVisible
    const store = deps.store
    const voucherId = deps.voucherId
    const pageTarget = deps.pageTarget
    const api = deps.api
    const load = deps.load
    const loadNeighbour = deps.loadNeighbour
    const ElMessage = deps.ElMessage
    ${grabFn('pageContext')}
    ${grabFn('samePageContext')}
    ${grabFn('openSplit')}
    ${grabFn('onSplit')}
    return {
      openSplit,
      onSplit,
      markUnmounted: () => { viewAlive = false },
    }
  `)
  const fns = factory({
    canSplit,
    splitVisible,
    store,
    voucherId,
    pageTarget,
    flushIfDirty: () => {
      flushCalls++
      return flush.promise
    },
    api: {
      splitVoucher: (...args) => {
        calls.split.push(args)
        return splitRequest.promise
      },
    },
    load: async () => { calls.load++ },
    loadNeighbour: async () => { calls.neighbour++ },
    ElMessage: {
      success: (message) => said.push(['success', message]),
      warning: (message) => said.push(['warning', message]),
    },
  })
  return {
    ...fns,
    store,
    voucherId,
    pageTarget,
    splitVisible,
    canSplit,
    said,
    calls,
    resolveFlush: (value = true) => flush.resolve(value),
    resetFlush: () => { flush = deferred() },
    resolveSplit: (value) => splitRequest.resolve(value),
    rejectSplit: (error) => splitRequest.reject(error),
    resetSplit: () => { splitRequest = deferred() },
    flushCalls: () => flushCalls,
  }
}

function subjectPage() {
  const store = { bookId: 1, periodId: 5, currentYear: 2026 }
  const voucherId = { value: 7 }
  const pageTarget = { value: 'voucher-edit|7||' }
  const form = {
    entries: [
      { subject_id: null, direction: 'DEBIT', amount: '10.00' },
      { subject_id: null, direction: 'CREDIT', amount: '10.00' },
    ],
  }
  const activeRow = { value: null }
  const subjectCreateOpen = { value: false }
  const subjectCreateRow = { value: 0 }
  const subjectCreateTarget = { value: null }
  const subjectCreateContext = { value: null }
  const subjectCreateYear = { value: 0 }
  const subjectYear = { value: 2026 }
  const subjectPreset = { value: '' }
  const subjectContextCode = { value: '' }
  const readonly = { value: false }
  const loadedYears = []
  let loadSubjects = async (year) => { loadedYears.push(year) }
  let viewAlive = true
  const factory = new Function('deps', `
    let viewAlive = true
    const readonly = deps.readonly
    const store = deps.store
    const voucherId = deps.voucherId
    const pageTarget = deps.pageTarget
    const form = deps.form
    const activeRow = deps.activeRow
    const subjectCreateOpen = deps.subjectCreateOpen
    const subjectCreateRow = deps.subjectCreateRow
    const subjectCreateTarget = deps.subjectCreateTarget
    const subjectCreateContext = deps.subjectCreateContext
    const subjectCreateYear = deps.subjectCreateYear
    const subjectYear = deps.subjectYear
    const subjectPreset = deps.subjectPreset
    const subjectContextCode = deps.subjectContextCode
    let loadSubjects = deps.loadSubjects
    ${grabFn('pageContext')}
    ${grabFn('samePageContext')}
    ${grabFn('openSubjectCreate')}
    ${grabFn('onSubjectCreated')}
    return {
      openSubjectCreate,
      onSubjectCreated,
      setLoadSubjects: (fn) => { loadSubjects = fn },
      markUnmounted: () => { viewAlive = false },
    }
  `)
  const fns = factory({
    readonly,
    store,
    voucherId,
    pageTarget,
    form,
    activeRow,
    subjectCreateOpen,
    subjectCreateRow,
    subjectCreateTarget,
    subjectCreateContext,
    subjectCreateYear,
    subjectYear,
    subjectPreset,
    subjectContextCode,
    loadSubjects,
  })
  return {
    ...fns,
    store,
    voucherId,
    pageTarget,
    form,
    activeRow,
    subjectCreateOpen,
    subjectCreateRow,
    subjectCreateTarget,
    subjectCreateContext,
    subjectCreateYear,
    subjectYear,
    readonly,
    loadedYears,
    setLoadSubjects: fns.setLoadSubjects,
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

console.log('== 拆分弹窗入口 ==')

await test('flush 在途重复点击只发起一趟', async () => {
  const page = splitPage()
  const first = page.openSplit()
  const second = page.openSplit()
  assert.equal(page.flushCalls(), 1)
  page.resolveFlush(true)
  await Promise.all([first, second])
  assert.equal(page.splitVisible.value, true)
})

await test('flush 期间切凭证/账套，旧入口不再打开新页弹窗', async () => {
  for (const mutate of [
    (page) => { page.voucherId.value = 8; page.pageTarget.value = 'voucher-edit|8||' },
    (page) => { page.store.bookId = 2 },
    (page) => { page.store.periodId = 6 },
  ]) {
    const page = splitPage()
    const pending = page.openSplit()
    mutate(page)
    page.resolveFlush(true)
    await pending
    assert.equal(page.splitVisible.value, false)
  }
})

await test('flush 失败且已切走时，旧警告不弹到新上下文', async () => {
  const page = splitPage()
  const pending = page.openSplit()
  page.store.bookId = 2
  page.resolveFlush(false)
  await pending
  assert.equal(page.splitVisible.value, false)
  assert.deepEqual(page.said, [])
})

await test('组件卸载后 flush 回来也不打开页面弹窗', async () => {
  const page = splitPage()
  const pending = page.openSplit()
  page.markUnmounted()
  page.resolveFlush(true)
  await pending
  assert.equal(page.splitVisible.value, false)
})

console.log('== 拆分提交 ==')

await test('当前上下文拆分成功：关弹窗并重载、刷新前后张', async () => {
  const page = splitPage()
  page.splitVisible.value = true
  let done = 0
  const pending = page.onSplit({ at_line: 1, done: () => { done++ } })
  page.resolveSplit({
    original: { voucher_no: '记0001' },
    created: { voucher_no: '记0002', entries: [1, 2] },
  })
  await pending
  assert.deepEqual(page.calls.split, [[1, 7, { at_line: 1 }]])
  assert.equal(page.splitVisible.value, false)
  assert.equal(page.calls.load, 1)
  assert.equal(page.calls.neighbour, 1)
  assert.equal(done, 1)
  assert.match(page.said.at(-1)[1], /记0001.*记0002/)
})

await test('请求在途切凭证：旧拆分不关新弹窗、不刷新新页', async () => {
  const page = splitPage()
  page.splitVisible.value = true
  let done = 0
  const pending = page.onSplit({ at_line: 1, done: () => { done++ } })
  page.voucherId.value = 8
  page.pageTarget.value = 'voucher-edit|8||'
  page.splitVisible.value = true
  page.resolveSplit({
    original: { voucher_no: '记0001' },
    created: { voucher_no: '记0002', entries: [1, 2] },
  })
  await pending
  assert.equal(page.splitVisible.value, true, '旧响应把新凭证的弹窗关了')
  assert.equal(page.calls.load, 0)
  assert.equal(page.calls.neighbour, 0)
  assert.equal(done, 1)
  assert.match(page.said.at(-1)[1], /^原凭证已拆分/)
})

await test('请求在途切账套/卸载：不重载当前页，只提示原凭证结果', async () => {
  for (const mutate of [
    (page) => { page.store.bookId = 2 },
    (page) => { page.markUnmounted() },
  ]) {
    const page = splitPage()
    const pending = page.onSplit({ at_line: 1 })
    mutate(page)
    page.resolveSplit({
      original: { voucher_no: '记0001' },
      created: { voucher_no: '记0002', entries: [1] },
    })
    await pending
    assert.equal(page.calls.load, 0)
    assert.equal(page.calls.neighbour, 0)
    assert.match(page.said.at(-1)[1], /原凭证已拆分/)
  }
})

await test('拆分在途重复确认只发一趟，失败后释放锁可重试', async () => {
  const page = splitPage()
  let done = 0
  const first = page.onSplit({ at_line: 1, done: () => { done++ } })
  const second = page.onSplit({ at_line: 1, done: () => { done++ } })
  assert.equal(page.calls.split.length, 1)
  page.rejectSplit(new Error('500'))
  await Promise.all([first, second])
  assert.equal(done, 2)
  page.resetSplit()
  const retry = page.onSplit({ at_line: 2, done: () => { done++ } })
  assert.equal(page.calls.split.length, 2)
  page.resolveSplit({
    original: { voucher_no: '记0001' },
    created: { voucher_no: '记0002', entries: [1] },
  })
  await retry
  assert.equal(done, 3)
})

console.log('== 新增科目弹窗 ==')

await test('新增科目成功只回填发起时那一行', async () => {
  const page = subjectPage()
  page.openSubjectCreate(1, { keyword: '1122', code: '1122' })
  assert.equal(page.subjectCreateOpen.value, true)
  await page.onSubjectCreated({ id: 99 })
  assert.equal(page.form.entries[1].subject_id, 99)
  assert.equal(page.activeRow.value, page.form.entries[1])
  assert.deepEqual(page.loadedYears, [2026])
})

await test('弹窗保存期间切凭证/账套：不用旧结果刷新或回填新页', async () => {
  for (const mutate of [
    (page) => { page.voucherId.value = 8; page.pageTarget.value = 'voucher-edit|8||' },
    (page) => { page.store.bookId = 2 },
  ]) {
    const page = subjectPage()
    page.openSubjectCreate(0, {})
    mutate(page)
    await page.onSubjectCreated({ id: 99 })
    assert.deepEqual(page.loadedYears, [])
    assert.equal(page.form.entries[0].subject_id, null)
  }
})

await test('分录整表已换或目标行已删：不把科目写回同下标的新行', async () => {
  const page = subjectPage()
  page.openSubjectCreate(0, {})
  page.form.entries = [
    { subject_id: null, amount: '20.00' },
    { subject_id: null, amount: '20.00' },
  ]
  await page.onSubjectCreated({ id: 99 })
  assert.equal(page.form.entries[0].subject_id, null)
  assert.deepEqual(page.loadedYears, [])
})

await test('科目表加载期间切走：晚回不写新行', async () => {
  const page = subjectPage()
  const loading = deferred()
  page.setLoadSubjects(async (year) => {
    page.loadedYears.push(year)
    await loading.promise
  })
  page.openSubjectCreate(0, {})
  const pending = page.onSubjectCreated({ id: 99 })
  page.voucherId.value = 8
  page.pageTarget.value = 'voucher-edit|8||'
  loading.resolve()
  await pending
  assert.equal(page.form.entries[0].subject_id, null)
})

await test('固定打开时的科目年度，不被之后年度变化带偏', async () => {
  const page = subjectPage()
  page.openSubjectCreate(0, {})
  page.subjectYear.value = 2027
  await page.onSubjectCreated({ id: 99 })
  assert.deepEqual(page.loadedYears, [2026])
  assert.equal(page.form.entries[0].subject_id, 99)
})

await test('只读、缺行不打开弹窗；卸载后不写回', async () => {
  const page = subjectPage()
  page.readonly.value = true
  page.openSubjectCreate(0, {})
  assert.equal(page.subjectCreateOpen.value, false)
  page.readonly.value = false
  page.openSubjectCreate(9, {})
  assert.equal(page.subjectCreateOpen.value, false)
  page.openSubjectCreate(0, {})
  page.markUnmounted()
  await page.onSubjectCreated({ id: 99 })
  assert.equal(page.form.entries[0].subject_id, null)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
