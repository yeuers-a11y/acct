/**
 * 流水页批量数据与规则/格式画像写操作的上下文。
 *
 * 整页加载响应只能落到发起时的账套与年度；规则和格式写操作切走以后
 * 只能完成原账套写入，不能清空或覆盖新页面。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/views/bank/FlowReconciliation.vue', import.meta.url), 'utf8')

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

function makeLoadAllHarness() {
  const requests = Array.from({ length: 6 }, deferred)
  const calls = { statements: [], subjects: [], errors: [] }
  const state = {
    store: { bookId: 7, currentYear: 2026 },
    statements: { value: { marker: 'current-statements' } },
    sharedStatements: { value: [] },
    subjects: { value: { marker: 'current-subjects' } },
    allRules: { value: [] },
    profiles: { value: [] },
    fundIssues: { value: { marker: 'current-issues' } },
    current: { value: { id: 101 } },
  }
  const api = {
    listStatements(...args) {
      calls.statements.push(args)
      return requests[0].promise
    },
    listRules() { return requests[2].promise },
    listProfiles() { return requests[3].promise },
    listFundLineIssues() { return requests[4].promise },
  }
  const subjectApi = {
    subjectFlat(...args) {
      calls.subjects.push(args)
      return requests[1].promise
    },
  }
  const lifecycle = new Function('deps', `
    const {
      store, statements, sharedStatements, subjects,
      allRules, profiles, fundIssues, current,
      api, subjectApi, runAllLoad, isAllLoadStale, ElMessage,
      applyRuleFilter,
    } = deps
    let alive = true
    ${grabFn('loadAll', SRC)}
    return {
      loadAll,
      unmount() { alive = false },
    }
  `)({
    ...state,
    api,
    subjectApi,
    runAllLoad: (task) => task(),
    isAllLoadStale: () => false,
    ElMessage: { error(message) { calls.errors.push(message) } },
    applyRuleFilter() {},
  })
  return {
    ...state, ...lifecycle, calls,
    resolve: (index, value) => requests[index].resolve(value),
    reject: (index, error) => requests[index].reject(error),
  }
}

function makeRuleHarness() {
  const requests = { save: deferred(), remove: deferred() }
  const calls = {
    updates: [], creates: [], deletes: [], profiles: [],
    resets: 0, cancels: 0, loads: 0,
    successes: [], errors: [],
  }
  const savingProfile = { value: false }
  const deletingProfileId = { value: null }
  let statementBusyOverride = false
  const statementBusy = {
    get value() {
      return statementBusyOverride
        || savingProfile.value
        || deletingProfileId.value !== null
    },
    set value(value) {
      statementBusyOverride = Boolean(value)
    },
  }
  const state = {
    store: { bookId: 7 },
    ruleForm: {
      account_subject_code: '1002',
      match_field: 'purpose',
      keyword: '房租',
      subject_id: 55,
      priority: 1,
      summary_template: '{summary}',
    },
    editingRuleId: { value: null },
    editingRuleKeyword: { value: '' },
    savingRule: { value: false },
    deletingRuleId: { value: null },
    savingProfile,
    statementBusy,
    deletingProfileId,
    reparsing: { value: false },
    deletingStatementId: { value: null },
    current: { value: { diagnosis: { fingerprint: 'fp-1' } } },
    manualMapping: { date: 0 },
  }
  const api = {
    updateRule(...args) {
      calls.updates.push(args)
      return requests.save.promise
    },
    createRule(...args) {
      calls.creates.push(args)
      return requests.save.promise
    },
    deleteRule(...args) {
      calls.deletes.push(args)
      return requests.remove.promise
    },
    deleteProfile(...args) {
      calls.deletes.push(args)
      return requests.remove.promise
    },
    saveProfile(...args) {
      calls.profiles.push(args)
      return requests.save.promise
    },
  }
  const functions = new Function('deps', `
    const {
      store, ruleForm, editingRuleId, editingRuleKeyword,
      savingRule, deletingRuleId, savingProfile, statementBusy, deletingProfileId,
      reparsing, deletingStatementId, current, manualMapping,
      api, ElMessage, resetRuleForm, cancelEditRule, loadAll,
      unknownTemplateFields, toColumnMapping,
    } = deps
    let alive = true
    ${[
      'saveRule', 'doDeleteRule', 'doDeleteProfile', 'rememberFormat',
    ].map((name) => grabFn(name, SRC)).join('\n')}
    return {
      saveRule, doDeleteRule, doDeleteProfile, rememberFormat,
      unmount() { alive = false },
    }
  `)({
    ...state,
    api,
    ElMessage: {
      success(message) { calls.successes.push(message) },
      error(message) { calls.errors.push(message) },
      warning() {},
    },
    resetRuleForm() { calls.resets++ },
    cancelEditRule() { calls.cancels++ },
    async loadAll() { calls.loads++ },
    unknownTemplateFields: () => [],
    toColumnMapping: (mapping) => ({ ...mapping }),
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

console.log('== 账单页整页加载 ==')

await test('旧账套的整页响应不覆盖已经切到的新页面', async () => {
  const harness = makeLoadAllHarness()
  const loading = harness.loadAll()
  await waitUntil(
    () => harness.calls.statements.length === 1,
    '没有发出整页加载',
  )

  harness.store.bookId = 8
  harness.store.currentYear = 2027
  harness.statements.value = { marker: 'new-statements' }
  harness.subjects.value = { marker: 'new-subjects' }
  harness.resolve(0, [{ id: 1, source: 'BANK' }])
  harness.resolve(1, [{ id: 2 }])
  harness.resolve(2, [])
  harness.resolve(3, [])
  harness.resolve(4, { accounts: [], total: 0, broken_total: 0 })
  harness.resolve(5, undefined)
  await loading

  assert.deepEqual(harness.statements.value, { marker: 'new-statements' })
  assert.deepEqual(harness.subjects.value, { marker: 'new-subjects' })
  assert.deepEqual(harness.calls.statements[0], [7])
  assert.deepEqual(harness.calls.subjects[0], [7, { year: 2026, include_inactive: true }])
})

await test('旧账套整页加载失败，不给新页面补红字', async () => {
  const harness = makeLoadAllHarness()
  const loading = harness.loadAll()
  await waitUntil(
    () => harness.calls.statements.length === 1,
    '没有发出整页加载',
  )
  harness.store.bookId = 8
  harness.reject(0, new Error('旧账套超时'))
  await loading

  assert.equal(harness.calls.errors.length, 0)
})

await test('整页加载在途离页，不写旧数据也不提示', async () => {
  const harness = makeLoadAllHarness()
  const loading = harness.loadAll()
  await waitUntil(
    () => harness.calls.statements.length === 1,
    '没有发出整页加载',
  )

  harness.unmount()
  harness.resolve(0, [{ id: 1, source: 'BANK' }])
  harness.resolve(1, [{ id: 2 }])
  harness.resolve(2, [])
  harness.resolve(3, [])
  harness.resolve(4, { accounts: [], total: 0, broken_total: 0 })
  await loading

  assert.deepEqual(harness.statements.value, { marker: 'current-statements' })
  assert.deepEqual(harness.subjects.value, { marker: 'current-subjects' })
  assert.deepEqual(harness.fundIssues.value, { marker: 'current-issues' })
  assert.equal(harness.calls.errors.length, 0)
})

console.log('\n== 规则与格式画像 ==')

await test('新增规则期间切账套，不清空已经进入新页面的表单', async () => {
  const harness = makeRuleHarness()
  const saving = harness.saveRule()
  await waitUntil(() => harness.calls.creates.length === 1, '没有发出新增规则')
  await harness.saveRule()
  assert.equal(harness.calls.creates.length, 1)

  harness.store.bookId = 8
  harness.editingRuleId.value = 99
  harness.ruleForm.keyword = '新账套输入'
  harness.requests.save.resolve({})
  await saving

  assert.deepEqual(harness.calls.creates[0].slice(0, 2), [7, {
    account_subject_code: '1002',
    match_field: 'purpose',
    keyword: '房租',
    subject_id: 55,
    priority: 1,
    summary_template: '{summary}',
    active: true,
  }])
  assert.equal(harness.calls.resets, 0)
  assert.equal(harness.calls.loads, 0)
  assert.equal(harness.editingRuleId.value, 99)
  assert.match(harness.calls.successes.join('\n'), /原账套/)
  assert.equal(harness.savingRule.value, false)
})

await test('删除规则响应晚回，不取消新账套中的编辑', async () => {
  const harness = makeRuleHarness()
  harness.editingRuleId.value = 9
  const deleting = harness.doDeleteRule({ id: 9 })
  await waitUntil(() => harness.calls.deletes.length === 1, '没有删除规则')

  harness.store.bookId = 8
  harness.requests.remove.resolve({})
  await deleting

  assert.deepEqual(harness.calls.deletes[0], [7, 9])
  assert.equal(harness.calls.cancels, 0)
  assert.equal(harness.calls.loads, 0)
  assert.equal(harness.deletingRuleId.value, null)
  assert.match(harness.calls.successes.join('\n'), /原账套/)
})

await test('整份对账单写锁在途时，格式画像新增与删除都不发请求', async () => {
  const harness = makeRuleHarness()
  harness.statementBusy.value = true

  await harness.rememberFormat()
  await harness.doDeleteProfile({ id: 31 })

  assert.equal(harness.calls.profiles.length, 0)
  assert.equal(harness.calls.deletes.length, 0)
  assert.equal(harness.savingProfile.value, false)
  assert.equal(harness.deletingProfileId.value, null)
})

await test('记住格式在途时，删除格式画像不再发请求', async () => {
  const harness = makeRuleHarness()
  const saving = harness.rememberFormat()
  await waitUntil(() => harness.calls.profiles.length === 1, '没有保存格式画像')

  await harness.doDeleteProfile({ id: 31 })

  assert.equal(harness.calls.deletes.length, 0)
  assert.equal(harness.deletingProfileId.value, null)
  harness.requests.save.resolve({})
  await saving
  assert.equal(harness.savingProfile.value, false)
})

await test('删除格式画像在途时，记住格式不再发请求', async () => {
  const harness = makeRuleHarness()
  const deleting = harness.doDeleteProfile({ id: 31 })
  await waitUntil(() => harness.calls.deletes.length === 1, '没有删除格式画像')

  await harness.rememberFormat()

  assert.equal(harness.calls.profiles.length, 0)
  assert.equal(harness.savingProfile.value, false)
  harness.requests.remove.resolve({})
  await deleting
  assert.equal(harness.deletingProfileId.value, null)
})

await test('记住格式期间切账套，不刷新当前页且保留固定参数', async () => {
  const harness = makeRuleHarness()
  const saving = harness.rememberFormat()
  await waitUntil(() => harness.calls.profiles.length === 1, '没有保存格式画像')
  harness.store.bookId = 8
  harness.requests.save.resolve({})
  await saving

  assert.deepEqual(harness.calls.profiles[0], [7, {
    fingerprint: 'fp-1',
    column_mapping: { date: 0 },
  }])
  assert.equal(harness.calls.loads, 0)
  assert.equal(harness.savingProfile.value, false)
  assert.match(harness.calls.successes.join('\n'), /原账套/)
})

await test('删除格式画像期间切账套，只删除原账套记录', async () => {
  const harness = makeRuleHarness()
  const deleting = harness.doDeleteProfile({ id: 31 })
  await waitUntil(() => harness.calls.deletes.length === 1, '没有删除格式画像')
  harness.store.bookId = 8
  harness.requests.remove.resolve({})
  await deleting

  assert.deepEqual(harness.calls.deletes[0], [7, 31])
  assert.equal(harness.calls.loads, 0)
  assert.equal(harness.deletingProfileId.value, null)
  assert.match(harness.calls.successes.join('\n'), /原账套/)
})

await test('格式画像按钮服从整份对账单写锁', () => {
  assert.match(
    SRC,
    /:disabled="!store\.canWrite \|\| !manualMappingCount \|\| statementBusy"[\s\S]{0,80}:loading="savingProfile"/,
  )
  assert.match(
    SRC,
    /:disabled="!store\.canWrite \|\| statementBusy"[\s\S]{0,80}@click="doDeleteProfile\(row\)"/,
  )
})

console.log('\n== 离页后的规则与画像写入 ==')

await test('新增规则请求在途离页，不清表单也不刷新旧页', async () => {
  const harness = makeRuleHarness()
  const running = harness.saveRule()
  await waitUntil(() => harness.calls.creates.length === 1, '没有发出新增规则')

  harness.unmount()
  harness.requests.save.resolve({})
  await running

  assert.equal(harness.ruleForm.keyword, '房租')
  assert.equal(harness.calls.resets, 0)
  assert.equal(harness.calls.loads, 0)
  assert.equal(harness.calls.successes.length, 0)
  assert.equal(harness.savingRule.value, false)
})

await test('删除规则请求在途离页，不取消旧编辑也不刷新', async () => {
  const harness = makeRuleHarness()
  harness.editingRuleId.value = 9
  const running = harness.doDeleteRule({ id: 9 })
  await waitUntil(() => harness.calls.deletes.length === 1, '没有删除规则')

  harness.unmount()
  harness.requests.remove.resolve({})
  await running

  assert.equal(harness.calls.cancels, 0)
  assert.equal(harness.calls.loads, 0)
  assert.equal(harness.calls.successes.length, 0)
  assert.equal(harness.deletingRuleId.value, null)
})

await test('删除格式请求在途离页，不刷新旧页也不提示', async () => {
  const harness = makeRuleHarness()
  const running = harness.doDeleteProfile({ id: 31 })
  await waitUntil(() => harness.calls.deletes.length === 1, '没有删除格式画像')

  harness.unmount()
  harness.requests.remove.resolve({})
  await running

  assert.equal(harness.calls.loads, 0)
  assert.equal(harness.calls.successes.length, 0)
  assert.equal(harness.deletingProfileId.value, null)
})

await test('记住格式请求在途离页，不刷新旧页也不提示', async () => {
  const harness = makeRuleHarness()
  const running = harness.rememberFormat()
  await waitUntil(() => harness.calls.profiles.length === 1, '没有保存格式画像')

  harness.unmount()
  harness.requests.save.resolve({})
  await running

  assert.equal(harness.calls.loads, 0)
  assert.equal(harness.calls.successes.length, 0)
  assert.equal(harness.savingProfile.value, false)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  flow_rule_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
