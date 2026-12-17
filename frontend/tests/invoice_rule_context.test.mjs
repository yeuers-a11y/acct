/**
 * 发票科目规则与未匹配清单的上下文边界。
 *
 * 建/删规则、确认框和清单刷新都必须固定在入口时的账套、期间与规则页签；
 * 晚到的响应不能刷新另一本账，也不能覆盖后来发起的清单结果。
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
    creates: [], deletes: [], lists: [], unmatched: [], confirms: [],
    success: [], warning: [],
  }
  const store = { bookId: 7, currentPeriod: { year: 2026, month: 12 } }
  const tab = ref('rules')
  const savingRule = ref(false)
  const deletingRuleId = ref(null)
  const quickSaving = ref(false)
  const ruleMutationBusy = {
    get value() {
      return savingRule.value || quickSaving.value || deletingRuleId.value !== null
    },
  }
  const ruleVisible = ref(true)
  const ruleForm = {
    match_type: 'SELLER',
    invoice_type: 'BOTH',
    keyword: '甲供应商',
    subject_id: 11,
    priority: 0,
    active: true,
  }
  const rules = ref([{ id: 1, keyword: '旧规则' }])
  const unmatchedRows = ref([{ record_id: 1, party: '甲供应商' }])
  const periodParams = {
    get value() {
      const period = store.currentPeriod
      return period ? { year: period.year, month: period.month } : undefined
    },
  }
  const invoiceApi = {
    createRule(...args) {
      calls.creates.push(args)
      return (handlers.create || (async () => ({})))(...args)
    },
    deleteRule(...args) {
      calls.deletes.push(args)
      return (handlers.delete || (async () => ({})))(...args)
    },
    listRules(...args) {
      calls.lists.push(args)
      return (handlers.list || (async () => [{ id: 2, keyword: '新规则' }]))(...args)
    },
    unmatchedInvoices(...args) {
      calls.unmatched.push(args)
      return (handlers.unmatched || (async () => []))(...args)
    },
  }
  const ElMessage = {
    success(message) { calls.success.push(message) },
    warning(message) { calls.warning.push(message) },
  }
  const ElMessageBox = {
    confirm(...args) {
      calls.confirms.push(args)
      return (handlers.confirm || (async () => {}))(...args)
    },
  }
  const functions = new Function('deps', `
    let unmatchedSeq = 0
    const {
      store, periodParams, tab, savingRule, deletingRuleId, ruleMutationBusy,
      ruleVisible, ruleForm, rules, unmatchedRows, invoiceApi, ElMessage, ElMessageBox,
    } = deps
    ${[
      'rulePageContext', 'sameRulePageContext', 'refreshUnmatched',
      'createRule', 'removeRule',
    ].map(grabFn).join('\n')}
    return { createRule, removeRule, refreshUnmatched }
  `)({
    store,
    periodParams,
    tab,
    savingRule,
    deletingRuleId,
    ruleMutationBusy,
    ruleVisible,
    ruleForm,
    rules,
    unmatchedRows,
    invoiceApi,
    ElMessage,
    ElMessageBox,
  })
  return {
    ...functions,
    calls,
    store,
    tab,
    savingRule,
    deletingRuleId,
    ruleMutationBusy,
    ruleVisible,
    ruleForm,
    rules,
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

console.log('== 手工规则 ==')

await test('当前范围建规则后按原账套拉列表和未匹配清单再关闭弹窗', async () => {
  const page = makeHarness({
    list: async () => [{ id: 2, keyword: '新规则' }],
    unmatched: async () => [{ record_id: 2, party: '乙供应商' }],
  })
  await page.createRule()

  assert.deepEqual(page.calls.creates[0], [7, {
    match_type: 'SELLER',
    invoice_type: 'BOTH',
    keyword: '甲供应商',
    subject_id: 11,
    priority: 0,
    active: true,
  }])
  assert.deepEqual(page.calls.lists, [[7]])
  assert.deepEqual(page.calls.unmatched, [[7, { year: 2026, month: 12 }]])
  assert.deepEqual(page.rules.value, [{ id: 2, keyword: '新规则' }])
  assert.deepEqual(page.unmatchedRows.value, [{ record_id: 2, party: '乙供应商' }])
  assert.equal(page.ruleVisible.value, false)
  assert.match(page.calls.success.join('\n'), /规则已保存/)
  assert.equal(page.savingRule.value, false)
})

await test('建规则请求在途切账套，只完成原账套写入，不刷新或关闭新弹窗', async () => {
  const reply = deferred()
  const page = makeHarness({ create: () => reply.promise })
  const running = page.createRule()
  await waitUntil(() => page.calls.creates.length === 1, '没有发出建规则请求')

  page.store.bookId = 8
  reply.resolve({})
  await running

  assert.deepEqual(page.calls.creates[0].slice(0, 1), [7])
  assert.equal(page.calls.lists.length, 0)
  assert.equal(page.calls.unmatched.length, 0)
  assert.equal(page.ruleVisible.value, true)
  assert.match(page.calls.success.join('\n'), /原账套/)
  assert.equal(page.savingRule.value, false)
})

await test('建规则后列表请求在途切期间，不把旧期间结果写回当前页', async () => {
  const reply = deferred()
  const page = makeHarness({ list: () => reply.promise })
  const running = page.createRule()
  await waitUntil(() => page.calls.lists.length === 1, '没有刷新规则列表')

  page.store.currentPeriod = { year: 2027, month: 1 }
  reply.resolve([{ id: 9, keyword: '旧期间结果' }])
  await running

  assert.deepEqual(page.rules.value, [{ id: 1, keyword: '旧规则' }])
  assert.equal(page.calls.unmatched.length, 0)
  assert.equal(page.ruleVisible.value, true)
  assert.equal(page.savingRule.value, false)
})

await test('保存按钮在途再次触发只发一趟规则请求', async () => {
  const reply = deferred()
  const page = makeHarness({ create: () => reply.promise })
  const first = page.createRule()
  const second = page.createRule()
  assert.equal(page.calls.creates.length, 1)
  reply.resolve({})
  await Promise.all([first, second])
})

await test('规则删除确认框打开前取得写锁，连续点击只弹一次确认框', async () => {
  const answer = deferred()
  const page = makeHarness({ confirm: () => answer.promise })
  const row = { id: 1, keyword: '旧规则' }
  const first = page.removeRule(row)
  const second = page.removeRule(row)

  assert.equal(page.calls.confirms.length, 1)
  assert.equal(page.deletingRuleId.value, 1)
  assert.equal(page.ruleMutationBusy.value, true)
  answer.resolve()
  await Promise.all([first, second])

  assert.equal(page.calls.deletes.length, 1)
  assert.equal(page.deletingRuleId.value, null)
  assert.equal(page.ruleMutationBusy.value, false)
})

await test('规则删除请求在途时禁止同时手工新增规则', async () => {
  const reply = deferred()
  const page = makeHarness({ delete: () => reply.promise })
  const running = page.removeRule({ id: 1, keyword: '旧规则' })
  await waitUntil(() => page.calls.deletes.length === 1, '没有发出删规则请求')

  await page.createRule()
  assert.equal(page.calls.creates.length, 0)
  assert.equal(page.savingRule.value, false)

  reply.resolve({})
  await running
  assert.equal(page.deletingRuleId.value, null)
})

await test('规则删除失败也释放写锁，允许用户重新操作', async () => {
  const page = makeHarness({
    delete: async () => { throw new Error('delete failed') },
  })

  await assert.rejects(
    page.removeRule({ id: 1, keyword: '旧规则' }),
    /delete failed/,
  )
  assert.equal(page.deletingRuleId.value, null)
  assert.equal(page.ruleMutationBusy.value, false)
})

await test('删除确认被取消时静默结束，不发删除请求', async () => {
  const page = makeHarness({
    confirm: async () => { throw new Error('cancel') },
  })
  await page.removeRule({ id: 1, keyword: '旧规则' })

  assert.equal(page.calls.deletes.length, 0)
  assert.equal(page.calls.lists.length, 0)
  assert.equal(page.deletingRuleId.value, null)
  assert.equal(page.ruleMutationBusy.value, false)
})

await test('删除确认期间切账套，确认后不再删除旧规则', async () => {
  const answer = deferred()
  const page = makeHarness({ confirm: () => answer.promise })
  const running = page.removeRule({ id: 1, keyword: '旧规则' })
  await Promise.resolve()

  page.store.bookId = 8
  answer.resolve()
  await running

  assert.equal(page.calls.deletes.length, 0)
  assert.match(page.calls.warning.join('\n'), /未删除原规则/)
})

await test('删除请求在途切账套，不把原账套规则列表写进新页面', async () => {
  const reply = deferred()
  const page = makeHarness({ delete: () => reply.promise })
  const running = page.removeRule({ id: 1, keyword: '旧规则' })
  await waitUntil(() => page.calls.deletes.length === 1, '没有发出删规则请求')
  page.store.bookId = 8
  page.rules.value = [{ id: 99, keyword: '新账套规则' }]
  reply.resolve({})
  await running

  assert.deepEqual(page.calls.deletes[0], [7, 1])
  assert.equal(page.calls.lists.length, 0)
  assert.equal(page.calls.unmatched.length, 0)
  assert.deepEqual(page.rules.value, [{ id: 99, keyword: '新账套规则' }])
  assert.match(page.calls.success.join('\n'), /原账套/)
})

console.log('\n== 未匹配清单 ==')

await test('连续刷新未匹配清单，先发后到的旧结果不能覆盖新结果', async () => {
  const first = deferred()
  const second = deferred()
  let count = 0
  const page = makeHarness({
    unmatched: () => (count++ === 0 ? first.promise : second.promise),
  })
  const oldRun = page.refreshUnmatched()
  const newRun = page.refreshUnmatched()

  second.resolve([{ record_id: 2, party: '新结果' }])
  await newRun
  first.resolve([{ record_id: 1, party: '旧结果' }])
  await oldRun

  assert.deepEqual(page.unmatchedRows.value, [{ record_id: 2, party: '新结果' }])
})

for (const [label, leave] of [
  ['切账套', (page) => { page.store.bookId = 8 }],
  ['换期间', (page) => { page.store.currentPeriod = { year: 2027, month: 1 } }],
  ['切页签', (page) => { page.tab.value = 'batches' }],
]) {
  await test(`未匹配清单在途${label}，旧响应不能写回当前页`, async () => {
    const reply = deferred()
    const page = makeHarness({ unmatched: () => reply.promise })
    const running = page.refreshUnmatched()
    await waitUntil(() => page.calls.unmatched.length === 1, '没有发出未匹配清单请求')

    leave(page)
    reply.resolve([{ record_id: 9, party: '旧页面结果' }])
    assert.equal(await running, false)
    assert.deepEqual(page.unmatchedRows.value, [{ record_id: 1, party: '甲供应商' }])
  })
}

await test('规则页没有当前期间时清空清单且不发请求', async () => {
  const page = makeHarness()
  page.store.currentPeriod = null

  assert.equal(await page.refreshUnmatched(), false)
  assert.equal(page.calls.unmatched.length, 0)
  assert.deepEqual(page.unmatchedRows.value, [])
})

await test('整页回填与独立清单刷新共用代次，旧整页响应不盖新清单', () => {
  assert.match(PAGE, /const unmatchedSeqAtStart = \+\+unmatchedSeq/)
  assert.match(PAGE, /unmatchedSeqAtStart === unmatchedSeq/)
  assert.match(PAGE, /unmatchedSeq \+= 1\n\s+stopBatchPolling\(\)/)
})

await test('手工建规则期间冻结表单、取消和全部关闭入口', () => {
  const dialog = (PAGE.match(/<el-dialog(?=\s)[^>]*ruleVisible[^>]*>/) || [''])[0]
  assert.match(dialog, /:close-on-click-modal="!savingRule"/)
  assert.match(dialog, /:close-on-press-escape="!savingRule"/)
  assert.match(dialog, /:show-close="!savingRule"/)
  assert.match(PAGE, /<el-form :model="ruleForm" label-width="90px" :disabled="savingRule">/)
  assert.match(PAGE, /<el-button :disabled="savingRule" @click="ruleVisible = false">取消<\/el-button>/)
  assert.match(PAGE, /:loading="savingRule" :disabled="savingRule" @click="createRule"/)
})

await test('规则写操作期间禁用新增与删除入口，删除中的行显示加载态', () => {
  assert.match(PAGE, /<el-button type="primary" :disabled="!store\.canWrite \|\| ruleMutationBusy" @click="openRuleEntry">/)
  assert.match(PAGE, /<el-button link type="danger" :loading="deletingRuleId === row\.id"/)
  assert.match(PAGE, /:disabled="!store\.canWrite \|\| ruleMutationBusy"[\s\S]*?@click="removeRule\(row\)"/)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  invoice_rule_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
