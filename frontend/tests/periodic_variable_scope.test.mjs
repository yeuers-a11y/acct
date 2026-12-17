import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/periodic/page.js', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(SRC)
  if (!match) return ''
  const open = SRC.indexOf('{', SRC.indexOf('(', match.index))
  let depth = 0
  let quote = null
  for (let index = open; index < SRC.length; index++) {
    const char = SRC[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue }
    if (char === '{') depth++
    else if (char === '}' && --depth === 0) return SRC.slice(match.index, index + 1)
  }
  throw new Error(`${name} 的函数体没配平`)
}

function grabAsyncArrow(name) {
  const start = SRC.indexOf(`const ${name} =`)
  assert.notEqual(start, -1, `源码里找不到 const ${name} =`)
  const open = SRC.indexOf('{', SRC.indexOf('=>', start))
  let depth = 0
  let quote = null
  for (let index = open; index < SRC.length; index++) {
    const char = SRC[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue }
    if (char === '{') depth++
    else if (char === '}' && --depth === 0) return SRC.slice(start, index + 1)
  }
  throw new Error(`${name} 的函数体没配平`)
}

function grabMonthWatchCallback() {
  const marker = 'host.watch([() => year.value, () => month.value], () => {'
  const start = SRC.indexOf(marker)
  assert.notEqual(start, -1, '找不到记账月份变量监听')
  const open = SRC.indexOf('{', start)
  let depth = 0
  let quote = null
  for (let index = open; index < SRC.length; index++) {
    const char = SRC[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue }
    if (char === '{') depth++
    else if (char === '}' && --depth === 0) {
      return `function() ${SRC.slice(open, index + 1)}`
    }
  }
  throw new Error('记账月份变量监听回调没配平')
}

function deferred() {
  let resolve
  const promise = new Promise((done) => { resolve = done })
  return { promise, resolve }
}

function makePage(entries, previews = {}) {
  const requests = []
  const gates = []
  const varCatalog = { value: [] }
  const varPreviews = { value: { ...previews } }
  const varCarets = { value: {} }
  const varTargetIndex = { value: 0 }
  const year = { value: 2026 }
  const month = { value: 12 }
  const draft = {
    value: {
      id: null,
      name: '当前规则',
      day_of_month: 10,
      entries: entries.map(entry => ({ direction: 'DEBIT', code: '', ...entry })),
    },
  }
  const blank = () => ({
    id: null,
    name: '',
    day_of_month: 31,
    entries: [
      { code: '', direction: 'DEBIT', summary: '', amount: '' },
      { code: '', direction: 'CREDIT', summary: '', amount: '' },
    ],
  })
  const blankEntry = direction => ({ code: '', direction, summary: '', amount: '' })
  const varSeq = {}
  const timers = new Map()
  let nextTimer = 1

  const factory = new Function('deps', `
    let alive = true
    let varTimer = null
    const {
      host, draft, year, month, varCatalog, varPreviews, varCarets, varTargetIndex,
      entryVarTarget, varTarget, entrySummary,
      editingId, tab, message, errorText, blankRule, blankEntry,
      setTimeout, clearTimeout,
    } = deps
    const varSeq = {}
    ${grabAsyncArrow('loadVariables')}
    ${grabAsyncArrow('refreshVariables')}
    ${grabAsyncArrow('scheduleVariables')}
    ${grabFn('refreshDraftVariables')}
    ${grabFn('resetVariablePreviewState')}
    ${grabFn('editRule')}
    ${grabFn('resetDraft')}
    ${grabFn('dropEntry')}
    const onMonthChange = ${grabMonthWatchCallback()}
    return {
      loadVariables,
      editRule,
      resetDraft,
      dropEntry,
      onMonthChange,
    }
  `)
  const page = factory({
    host: {
      api: {
        post(url, payload) {
          const gate = deferred()
          requests.push({ url, payload })
          gates.push(gate)
          return gate.promise
        },
      },
    },
    draft,
    year,
    month,
    varCatalog,
    varPreviews,
    varCarets,
    varTargetIndex,
    entryVarTarget: index => ({ key: 'entry:' + index, index }),
    varTarget: () => ({ key: 'entry:' + varTargetIndex.value, index: varTargetIndex.value }),
    entrySummary: index => String(draft.value.entries[index]?.summary || ''),
    editingId: { value: null },
    tab: { value: 'rules' },
    message: { value: '' },
    errorText: error => error?.message || '操作失败',
    blankRule: blank,
    blankEntry,
    setTimeout(callback, ms) {
      const id = nextTimer++
      timers.set(id, { callback, ms })
      return id
    },
    clearTimeout(id) { timers.delete(id) },
  })

  return {
    ...page,
    draft,
    varCatalog,
    varPreviews,
    varCarets,
    varTargetIndex,
    requests,
    gateAt(index) {
      assert.ok(gates[index], `第 ${index + 1} 个变量请求尚未发出`)
      return gates[index]
    },
  }
}

let pass = 0
let fail = 0
async function test(name, fn) {
  try {
    await fn()
    console.log('  OK   ' + name)
    pass++
  } catch (error) {
    console.log('  FAIL ' + name + '\n       ' + String(error.message).split('\n')[0])
    fail++
  }
}

console.log('== 周期记账：摘要变量预览跟随当前草稿 ==')

await test('编辑另一条规则：清掉上一条预览，按新摘要重取', () => {
  const page = makePage(
    [{ summary: '旧规则摘要' }],
    { 'entry:0': { text: '旧规则解析结果', unknown: [] } },
  )
  page.varTargetIndex.value = 1
  page.editRule({
    id: 9,
    name: '新规则',
    day_of_month: 5,
    entries: [{ code: '1001', direction: 'DEBIT', summary: '新规则 {本月}', amount: '10' }],
    remark: '',
    attachments: 0,
    enabled: true,
    start_label: '2026-01',
    end_label: '',
    note: '',
  })

  assert.equal(page.varPreviews.value['entry:0'], undefined)
  assert.equal(page.varTargetIndex.value, 0)
  assert.equal(page.requests.length, 1)
  assert.equal(page.requests[0].payload.template, '新规则 {本月}')
})

await test('重置草稿后旧请求晚回：不再把上一条预览写回来', async () => {
  const page = makePage([{ summary: '旧规则 {本月}' }])
  const running = page.loadVariables({ key: 'entry:0' }, '旧规则 {本月}')
  page.resetDraft()
  page.gateAt(0).resolve({
    variables: [],
    resolved: '旧规则解析结果',
    unknown: [],
  })
  await running

  assert.equal(page.varPreviews.value['entry:0'], undefined)
  assert.equal(page.varTargetIndex.value, 0)
})

await test('删除前面的分录：不沿用错位预览，并按新序号重取', () => {
  const page = makePage(
    [
      { summary: '第一条' },
      { summary: '第二条 {本月}' },
      { summary: '第三条 {上月}' },
    ],
    {
      'entry:1': { text: '第二条旧解析', unknown: [] },
      'entry:2': { text: '第三条旧解析', unknown: [] },
    },
  )
  page.varTargetIndex.value = 2
  page.dropEntry(0)

  assert.deepEqual(page.varPreviews.value, {})
  assert.equal(page.varTargetIndex.value, 1)
  assert.equal(page.requests.length, 2)
  assert.deepEqual(
    page.requests.map(item => item.payload.template).sort(),
    ['第二条 {本月}', '第三条 {上月}'].sort(),
  )
})

await test('记账月份改变：所有带变量的分录都重新解析，不只刷新当前一条', () => {
  const page = makePage([
    { summary: '当前普通摘要' },
    { summary: '租金 {本月}' },
    { summary: '服务费 {上月}' },
  ])
  page.onMonthChange()

  assert.deepEqual(
    page.requests.map(item => item.payload.template).sort(),
    ['当前普通摘要', '服务费 {上月}', '租金 {本月}'].sort(),
  )
})

await test('预取结果只属于当前分录：旧代次晚回不覆盖已重置的目标', async () => {
  const page = makePage([
    { summary: '第一条 {本月}' },
    { summary: '第二条 {本月}' },
  ])
  const running = page.loadVariables({ key: 'entry:0' }, '第一条 {本月}')
  page.varTargetIndex.value = 1
  page.dropEntry(0)
  page.gateAt(0).resolve({
    variables: [],
    resolved: '旧的第一条结果',
    unknown: [],
  })
  await running

  assert.equal(page.varPreviews.value['entry:0'], undefined)
})

await test('删除当前分录之前的一行：目标与光标继续跟着原分录', () => {
  const page = makePage([
    { summary: '第一条' },
    { summary: '第二条' },
    { summary: '第三条 {本月}' },
    { summary: '第四条 {上月}' },
  ])
  page.varTargetIndex.value = 2
  page.varCarets.value = { 'entry:1': 1, 'entry:2': 3, 'entry:3': 5 }

  page.dropEntry(1)

  assert.equal(page.varTargetIndex.value, 1)
  assert.deepEqual(page.varCarets.value, { 'entry:1': 3, 'entry:2': 5 })
})

await test('切换到另一条规则：清掉上一条规则各自的光标位置', () => {
  const page = makePage([{ summary: '旧规则 {本月}' }])
  page.varCarets.value = { 'entry:0': 4 }

  page.editRule({
    id: 10,
    name: '新规则',
    day_of_month: 5,
    entries: [{ code: '1001', direction: 'DEBIT', summary: '新规则 {本月}', amount: '10' }],
    remark: '',
    attachments: 0,
    enabled: true,
    start_label: '2026-01',
    end_label: '',
    note: '',
  })

  assert.deepEqual(page.varCarets.value, {})
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  periodic_variable_scope: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
