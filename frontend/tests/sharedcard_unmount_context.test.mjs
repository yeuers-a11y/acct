import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/sharedcard/SharedCardView.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(SRC)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const signatureEnd = SRC.indexOf(') {', match.index)
  assert.notEqual(signatureEnd, -1, `${name} 没有函数体`)
  const open = signatureEnd + 2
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

function deferred() {
  let resolve
  let reject
  const promise = new Promise((done, fail) => {
    resolve = done
    reject = fail
  })
  return { promise, resolve, reject }
}

function makeLoadCardsHarness() {
  const gate = deferred()
  const calls = { gets: 0, errors: [] }
  const cards = { value: [] }
  const cardsState = { value: 'loading' }
  const loadCards = new Function('deps', `
    let alive = true
    let cardsLoadSeq = 0
    const { cards, cardsState, api, ElMessage } = deps
    ${grabFn('loadCards')}
    return { loadCards, unmount() { alive = false } }
  `)({
    cards,
    cardsState,
    api: {
      get() {
        calls.gets += 1
        return gate.promise
      },
    },
    ElMessage: { error(message) { calls.errors.push(message) } },
  })
  return { ...loadCards, calls, cards, cardsState, gate }
}

function makeOpenHarness() {
  const gate = deferred()
  const calls = { gets: [], workspace: 0, statements: 0 }
  const view = { value: 'cards' }
  const card = { value: null }
  const load = new Function('deps', `
    let alive = true
    let cardOpenSeq = 0
    let workspaceLoadSeq = 0
    let statementsLoadSeq = 0
    const {
      view, card, activeTab, workPreset, linksInitialMonth,
      workspace, workspaceLoading, workspaceError,
      statements, statementsState, api, ElMessage,
      loadWorkspace, loadStatements,
    } = deps
    ${grabFn('cardStillOpen')}
    ${grabFn('openCard')}
    return { openCard, unmount() { alive = false } }
  `)({
    view,
    card,
    activeTab: { value: 'work' },
    workPreset: { value: null },
    linksInitialMonth: { value: '' },
    workspace: { value: null },
    workspaceLoading: { value: false },
    workspaceError: { value: '' },
    statements: { value: [] },
    statementsState: { value: 'loading' },
    api: {
      get(url) {
        calls.gets.push(url)
        return gate.promise
      },
    },
    ElMessage: { error() {} },
    loadWorkspace() { calls.workspace += 1 },
    loadStatements() { calls.statements += 1 },
  })
  return { ...load, calls, view, card, gate }
}

function makeCreateHarness() {
  const gate = deferred()
  const calls = { posts: 0, loads: 0, successes: [], errors: [] }
  const busy = { value: false }
  const createDialogOpen = { value: true }
  const newCard = { name: '新卡', bank_name: '银行', account_no: '1234' }
  const submitCreateCard = new Function('deps', `
    let alive = true
    const { busy, createDialogOpen, newCard, api, ElMessage, loadCards } = deps
    ${grabFn('submitCreateCard')}
    return { submitCreateCard, unmount() { alive = false } }
  `)({
    busy,
    createDialogOpen,
    newCard,
    api: {
      post() {
        calls.posts += 1
        return gate.promise
      },
    },
    ElMessage: {
      success(message) { calls.successes.push(message) },
      error(message) { calls.errors.push(message) },
    },
    loadCards() { calls.loads += 1 },
  })
  return {
    ...submitCreateCard, calls, busy, createDialogOpen, newCard, gate,
  }
}

function makeReconcileHarness(loadWorkspaceImpl) {
  const gate = deferred()
  const calls = { posts: 0, loads: 0, successes: [], errors: [], done: 0 }
  const card = { value: { id: 7, is_owner: true } }
  const workspace = { value: { groups: [{ id: 1 }], history: [] } }
  const busy = { value: false }
  const save = new Function('deps', `
    let alive = true
    const { busy, card, workspace, api, ElMessage, loadWorkspace } = deps
    ${grabFn('cardStillOpen')}
    ${grabFn('onConfirmReconciliation')}
    return { onConfirmReconciliation, unmount() { alive = false } }
  `)({
    busy,
    card,
    workspace,
    api: {
      post() {
        calls.posts += 1
        return gate.promise
      },
    },
    ElMessage: {
      success(message) { calls.successes.push(message) },
      error(message) { calls.errors.push(message) },
    },
    loadWorkspace(cardId) {
      calls.loads += 1
      return loadWorkspaceImpl?.(cardId)
    },
  })
  return { ...save, calls, card, workspace, busy, gate }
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

console.log('== 共享卡页：离页后的异步回填与提示 ==')

await test('列表晚回或失败时，已离页仍不改旧状态、不弹错误', async () => {
  const page = makeLoadCardsHarness()
  const running = page.loadCards()
  page.unmount()
  page.gate.resolve({ cards: [{ id: 7, name: '旧页面列表' }] })
  await running
  assert.deepEqual(page.cards.value, [])
  assert.deepEqual(page.calls.errors, [])

  const failed = makeLoadCardsHarness()
  const failedRun = failed.loadCards()
  failed.unmount()
  failed.gate.reject(new Error('网络断开'))
  await failedRun
  assert.deepEqual(failed.cards.value, [])
  assert.deepEqual(failed.calls.errors, [])
})

await test('打开卡片等待期间离页：不回填卡片，也不再追发两个子请求', async () => {
  const page = makeOpenHarness()
  const running = page.openCard(7)
  page.unmount()
  page.gate.resolve({ id: 7, name: '旧页面卡片' })
  await running

  assert.equal(page.card.value, null)
  assert.deepEqual(page.calls.gets, ['/cards/7'])
  assert.equal(page.calls.workspace, 0)
  assert.equal(page.calls.statements, 0)
})

await test('新建共享卡晚回时，不清空已离开页面的表单、不提示不刷新', async () => {
  const page = makeCreateHarness()
  const running = page.submitCreateCard()
  page.unmount()
  page.gate.resolve({ id: 8 })
  await running

  assert.equal(page.newCard.name, '新卡')
  assert.equal(page.createDialogOpen.value, true)
  assert.equal(page.calls.loads, 0)
  assert.deepEqual(page.calls.successes, [])
})

await test('核对保存晚回时，不把旧卡分组写回、不调用已卸子面板收尾', async () => {
  const page = makeReconcileHarness()
  const running = page.onConfirmReconciliation({
    payload: { bank: [], entries: [] },
    message: '核对已保存',
    onDone() { page.calls.done += 1 },
  })
  page.unmount()
  page.gate.resolve({
    group: { id: 2 },
    replaced_group_ids: [],
    archived_groups: [],
  })
  await running

  assert.deepEqual(page.workspace.value.groups, [{ id: 1 }])
  assert.equal(page.calls.done, 0)
  assert.deepEqual(page.calls.successes, [])
})

await test('保存后重拉工作台期间离页：晚回后不再调用子面板收尾或提示', async () => {
  const loadGate = deferred()
  const page = makeReconcileHarness(() => loadGate.promise)
  page.workspace.value = null
  const running = page.onConfirmReconciliation({
    payload: { bank: [], entries: [] },
    message: '核对已保存',
    onDone() { page.calls.done += 1 },
  })
  page.gate.resolve({ group: { id: 2 } })
  await new Promise((resolve) => setImmediate(resolve))
  assert.equal(page.calls.loads, 1)

  page.unmount()
  loadGate.resolve({ groups: [] })
  await running

  assert.equal(page.calls.done, 0)
  assert.deepEqual(page.calls.successes, [])
})

await test('卸载钩子标记失活并作废各加载代次', () => {
  const unmount = SRC.match(/onBeforeUnmount\(\(\) => \{[\s\S]*?\n\}\)/)
  assert.ok(unmount, '找不到共享卡页的卸载钩子')
  assert.match(unmount[0], /alive = false/)
  assert.match(unmount[0], /cardOpenSeq \+= 1/)
  assert.match(unmount[0], /cardsLoadSeq \+= 1/)
  assert.match(unmount[0], /workspaceLoadSeq \+= 1/)
  assert.match(unmount[0], /statementsLoadSeq \+= 1/)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  sharedcard_unmount_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
