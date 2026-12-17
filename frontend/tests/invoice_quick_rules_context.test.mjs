/**
 * 发票「新建科目并批量建规则」弹窗的上下文。
 *
 * 批量保存必须把所有请求固定到发起时的账套，不能在逐条等待期间切到别的
 * 账套；新建科目拉取的科目树也只属于发起时的账套与年度。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/voucher/InvoiceImport.vue', import.meta.url), 'utf8')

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

function ref(value) {
  return { value }
}

async function waitUntil(predicate, message) {
  for (let attempt = 0; attempt < 20; attempt++) {
    if (predicate()) return
    await new Promise((resolve) => setImmediate(resolve))
  }
  assert.fail(message)
}

function makeHarness(handlers = {}) {
  const calls = {
    creates: [], lists: [], previews: [], batches: [], unmatched: [],
    trees: [], success: [], warning: [], error: [],
  }
  const store = { bookId: 7, currentPeriod: { year: 2026, month: 12 } }
  const periodParams = {
    get value() {
      const period = store.currentPeriod
      return period ? { year: period.year, month: period.month } : undefined
    },
  }
  const tab = ref('rules')
  const quickRows = ref([
    {
      record_id: 1, batch_id: 501, invoice_no: 'A1', invoice_type: 'INPUT',
      party: '甲供应商', match_type: 'SELLER', keyword: '甲供应商',
      subject_id: 11, items: [],
    },
    {
      record_id: 2, batch_id: 502, invoice_no: 'A2', invoice_type: 'INPUT',
      party: '乙供应商', match_type: 'SELLER', keyword: '乙供应商',
      subject_id: 12, items: [],
    },
  ])
  const quickSaving = ref(false)
  const savingRule = ref(false)
  const deletingRuleId = ref(null)
  const ruleMutationBusy = {
    get value() {
      return savingRule.value || quickSaving.value || deletingRuleId.value !== null
    },
  }
  const quickVisible = ref(true)
  const quickSubjectRow = ref(null)
  const quickSubjectVisible = ref(false)
  const quickSubjectPreset = ref('')
  const subjectTree = ref([])
  const subjects = ref([{ id: 1, code: '1001', name: '库存现金' }])
  const rules = ref([{ id: 1, keyword: '旧规则' }])
  const history = ref([{ id: 99, name: '旧历史' }])
  const unmatchedRows = ref([{ record_id: 3, party: '旧清单' }])
  const batch = ref({ id: 501 })
  const overrides = { 101: { ignored: true } }
  const invoiceApi = {
    createRule(...args) {
      calls.creates.push(args)
      return (handlers.create || (async () => ({})))(...args)
    },
    listRules(...args) {
      calls.lists.push(args)
      return (handlers.list || (async () => [{ id: 2, keyword: '新规则' }]))(...args)
    },
    previewBatch(...args) {
      calls.previews.push(args)
      return (handlers.preview || (async () => ({})))(...args)
    },
    listBatches(...args) {
      calls.batches.push(args)
      return (handlers.batches || (async () => [{ id: 501, name: '新历史' }]))(...args)
    },
    unmatchedInvoices(...args) {
      calls.unmatched.push(args)
      return (handlers.unmatched || (async () => []))(...args)
    },
  }
  const subjectApi = {
    subjectTree(...args) {
      calls.trees.push(args)
      return (handlers.tree || (async () => [{ id: 2, code: '1002', name: '银行存款' }]))(...args)
    },
  }
  const ElMessage = {
    success(message) { calls.success.push(message) },
    warning(message) { calls.warning.push(message) },
    error(message) { calls.error.push(message) },
  }
  const functions = new Function('deps', `
    let unmatchedSeq = 0
    let subjectTreeContext = ''
    let quickSubjectSeq = 0
    const {
      store, periodParams, tab, quickRows, quickSaving, ruleMutationBusy, quickVisible,
      quickSubjectRow, quickSubjectVisible, quickSubjectPreset, subjectTree,
      subjects, rules, history, unmatchedRows, batch, overrides,
      invoiceApi, subjectApi, ElMessage,
    } = deps
    ${[
      'rulePageContext', 'sameRulePageContext', 'refreshUnmatched',
      'openQuickSubject', 'onQuickSubjectSaved', 'saveQuickRules',
    ].map(grabFn).join('\n')}
    return {
      openQuickSubject,
      onQuickSubjectSaved,
      saveQuickRules,
    }
  `)({
    store,
    periodParams,
    tab,
    quickRows,
    quickSaving,
    ruleMutationBusy,
    quickVisible,
    quickSubjectRow,
    quickSubjectVisible,
    quickSubjectPreset,
    subjectTree,
    subjects,
    rules,
    history,
    unmatchedRows,
    batch,
    overrides,
    invoiceApi,
    subjectApi,
    ElMessage,
  })
  return {
    ...functions,
    calls,
    store,
    tab,
    quickRows,
    quickSaving,
    savingRule,
    deletingRuleId,
    ruleMutationBusy,
    quickVisible,
    quickSubjectRow,
    quickSubjectVisible,
    quickSubjectPreset,
    subjectTree,
    subjects,
    rules,
    history,
    unmatchedRows,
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

console.log('== 批量建规则 ==')

await test('当前范围保存后按原账套刷新规则、批次与未匹配清单', async () => {
  const page = makeHarness()
  await page.saveQuickRules()

  assert.deepEqual(page.calls.creates.map((args) => args[0]), [7, 7])
  assert.deepEqual(page.calls.lists, [[7]])
  assert.deepEqual(page.calls.previews, [
    [7, 501, { 101: { ignored: true } }],
    [7, 502, {}],
  ])
  assert.deepEqual(page.calls.unmatched, [[7, { year: 2026, month: 12 }]])
  assert.deepEqual(page.calls.batches, [[7, { year: 2026, month: 12 }]])
  assert.deepEqual(page.rules.value, [{ id: 2, keyword: '新规则' }])
  assert.deepEqual(page.history.value, [{ id: 501, name: '新历史' }])
  assert.equal(page.quickVisible.value, false)
  assert.equal(page.quickSaving.value, false)
  assert.match(page.calls.success.join('\n'), /已建 2 条规则/)
})

await test('逐条建规则期间切账套，剩余规则仍只写原账套且不刷新新页面', async () => {
  const first = deferred()
  let count = 0
  const page = makeHarness({
    create: () => (count++ === 0 ? first.promise : Promise.resolve({})),
  })
  const running = page.saveQuickRules()
  await waitUntil(() => page.calls.creates.length === 1, '没有发出第一条规则')

  page.store.bookId = 8
  page.rules.value = [{ id: 88, keyword: '新账套规则' }]
  page.history.value = [{ id: 88, name: '新账套历史' }]
  first.resolve({})
  await running

  assert.deepEqual(page.calls.creates.map((args) => args[0]), [7, 7])
  assert.deepEqual(page.calls.previews.map((args) => args[0]), [7, 7])
  assert.equal(page.calls.lists.length, 0)
  assert.equal(page.calls.unmatched.length, 0)
  assert.equal(page.calls.batches.length, 0)
  assert.deepEqual(page.rules.value, [{ id: 88, keyword: '新账套规则' }])
  assert.deepEqual(page.history.value, [{ id: 88, name: '新账套历史' }])
  assert.equal(page.quickVisible.value, true)
  assert.match(page.calls.success.join('\n'), /原账套已建 2 条规则/)
  assert.equal(page.quickSaving.value, false)
})

await test('规则列表等待期间切账套，不把原账套列表写回当前页', async () => {
  const reply = deferred()
  const page = makeHarness({ list: () => reply.promise })
  page.quickRows.value = page.quickRows.value.slice(0, 1)
  const running = page.saveQuickRules()
  await waitUntil(() => page.calls.lists.length === 1, '没有刷新规则列表')

  page.store.bookId = 8
  page.rules.value = [{ id: 88, keyword: '新账套规则' }]
  reply.resolve([{ id: 2, keyword: '原账套规则' }])
  await running

  assert.deepEqual(page.rules.value, [{ id: 88, keyword: '新账套规则' }])
  assert.deepEqual(page.calls.previews, [[7, 501, {}]])
  assert.equal(page.calls.unmatched.length, 0)
  assert.equal(page.calls.batches.length, 0)
  assert.equal(page.quickVisible.value, true)
  assert.match(page.calls.success.join('\n'), /原账套已建 1 条规则/)
})

await test('批量保存在途再次触发只发一趟', async () => {
  const page = makeHarness()
  page.quickSaving.value = true
  await page.saveQuickRules()
  assert.equal(page.calls.creates.length, 0)
})

await test('批量建规则期间冻结表单、步骤入口与全部关闭入口', () => {
  const dialog = (PAGE.match(/<el-dialog(?=\s)[^>]*quickVisible[^>]*>/) || [''])[0]
  assert.match(dialog, /:close-on-press-escape="!quickSaving"/)
  assert.match(dialog, /:show-close="!quickSaving"/)
  assert.match(PAGE, /<el-radio-group[^>]*:disabled="quickSaving"/)
  assert.equal((PAGE.match(/<el-input[^>]*:disabled="quickSaving"/g) || []).length, 2)
  assert.equal((PAGE.match(/<el-select[^>]*:disabled="quickSaving"/g) || []).length, 2)
  assert.equal((PAGE.match(/<el-button[^>]*:disabled="quickSaving"[^>]*@click="openQuickSubject/g) || []).length, 2)
  assert.match(PAGE, /:disabled="quickSaving" @click="openRule">手工新增规则/)
  assert.match(PAGE, /:disabled="quickSaving" @click="quickVisible = false">取消/)
  assert.match(PAGE, /:loading="quickSaving" :disabled="quickSaving" @click="saveQuickRules"/)
})

console.log('\n== 新建科目弹窗 ==')

await test('科目树按当前账套和年度拉取，返回后才打开弹窗并预填关键词', async () => {
  const page = makeHarness()
  const target = page.quickRows.value[0]
  await page.openQuickSubject(target)

  assert.deepEqual(page.calls.trees, [[7, { year: 2026 }]])
  assert.deepEqual(page.subjectTree.value, [{ id: 2, code: '1002', name: '银行存款' }])
  assert.equal(page.quickSubjectRow.value, target)
  assert.equal(page.quickSubjectPreset.value, '甲供应商')
  assert.equal(page.quickSubjectVisible.value, true)
})

await test('同账套同年度再次打开复用科目树，不重复请求', async () => {
  const page = makeHarness()
  const target = page.quickRows.value[0]
  await page.openQuickSubject(target)
  page.quickSubjectVisible.value = false
  target.keyword = '第二次关键词'
  await page.openQuickSubject(target)

  assert.equal(page.calls.trees.length, 1)
  assert.equal(page.quickSubjectPreset.value, '第二次关键词')
  assert.equal(page.quickSubjectVisible.value, true)
})

await test('切账套后不复用上一本账的科目树', async () => {
  let call = 0
  const page = makeHarness({
    tree: async () => (++call === 1
      ? [{ id: 1, code: '1001', name: '旧账套存款' }]
      : [{ id: 2, code: '2001', name: '新账套存款' }]),
  })
  await page.openQuickSubject(page.quickRows.value[0])
  page.store.bookId = 8
  await page.openQuickSubject(page.quickRows.value[1])

  assert.deepEqual(page.calls.trees, [[7, { year: 2026 }], [8, { year: 2026 }]])
  assert.deepEqual(page.subjectTree.value, [{ id: 2, code: '2001', name: '新账套存款' }])
})

await test('拉科目树期间切账套，不把旧树写入页面也不打开科目弹窗', async () => {
  const reply = deferred()
  const page = makeHarness({ tree: () => reply.promise })
  const target = page.quickRows.value[0]
  const running = page.openQuickSubject(target)
  await waitUntil(() => page.calls.trees.length === 1, '没有拉取科目树')

  page.store.bookId = 8
  reply.resolve([{ id: 1, code: '1001', name: '旧账套科目' }])
  await running

  assert.deepEqual(page.subjectTree.value, [])
  assert.equal(page.quickSubjectRow.value, null)
  assert.equal(page.quickSubjectVisible.value, false)
  assert.equal(page.quickSubjectPreset.value, '')
})

await test('连点两行新建科目时，先发后到的旧科目树不覆盖后点的那一行', async () => {
  const first = deferred()
  const second = deferred()
  let count = 0
  const page = makeHarness({
    tree: () => (count++ === 0 ? first.promise : second.promise),
  })
  const [rowA, rowB] = page.quickRows.value
  const openingA = page.openQuickSubject(rowA)
  const openingB = page.openQuickSubject(rowB)

  second.resolve([{ id: 2, code: '1002', name: '后点科目树' }])
  await openingB
  first.resolve([{ id: 1, code: '1001', name: '先点科目树' }])
  await openingA

  assert.deepEqual(page.subjectTree.value, [{ id: 2, code: '1002', name: '后点科目树' }])
  assert.equal(page.quickSubjectRow.value, rowB)
  assert.equal(page.quickSubjectVisible.value, true)
})

await test('科目保存后只回填仍属于当前清单的目标行', async () => {
  const page = makeHarness()
  const target = page.quickRows.value[0]
  page.quickSubjectRow.value = target
  page.quickSubjectVisible.value = true
  page.onQuickSubjectSaved({ id: 21, code: '1002', name: '新科目' })

  assert.equal(target.subject_id, 21)
  assert.ok(page.subjects.value.some((item) => item.id === 21))
  assert.equal(page.quickSubjectVisible.value, false)
})

await test('目标行已不在当前清单时不把新科目写进页面', async () => {
  const page = makeHarness()
  const detached = { keyword: '已离开', subject_id: null }
  page.quickSubjectRow.value = detached
  page.quickSubjectVisible.value = true
  page.onQuickSubjectSaved({ id: 21, code: '1002', name: '新科目' })

  assert.equal(detached.subject_id, null)
  assert.equal(page.subjects.value.length, 1)
  assert.equal(page.quickSubjectVisible.value, false)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  invoice_quick_rules_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
