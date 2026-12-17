/**
 * 共享卡页面的卡片切换与写操作上下文。
 */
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
    if (char === "'" || char === '"' || char === '`') {
      quote = char
      continue
    }
    if (char === '{') depth++
    if (char === '}' && --depth === 0) return SRC.slice(match.index, index + 1)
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

async function waitUntil(predicate, message) {
  for (let attempt = 0; attempt < 20; attempt++) {
    if (predicate()) return
    await new Promise((resolve) => setImmediate(resolve))
  }
  assert.fail(message)
}

function makeOpenHarness() {
  const calls = { gets: [], errors: [] }
  const gates = new Map()
  const view = { value: 'cards' }
  const card = { value: null }
  const workspace = { value: null }
  const statements = { value: [] }
  const workspaceLoading = { value: false }
  const workspaceError = { value: '' }
  const statementsState = { value: 'loading' }
  const activeTab = { value: 'work' }
  const workPreset = { value: null }
  const linksInitialMonth = { value: '' }
  const api = {
    get(url) {
      calls.gets.push(url)
      const gate = deferred()
      gates.set(url, gate)
      return gate.promise
    },
  }
  const page = new Function('deps', `
    let alive = true
    let cardOpenSeq = 0
    let workspaceLoadSeq = 0
    let statementsLoadSeq = 0
    const {
      view, activeTab, workPreset, linksInitialMonth,
      card, workspace, statements, workspaceLoading, workspaceError,
      statementsState, api, ElMessage,
    } = deps
    ${grabFn('cardStillOpen')}
    ${grabFn('loadStatements')}
    ${grabFn('loadWorkspace')}
    ${grabFn('openCard')}
    return { openCard }
  `)({
    view, activeTab, workPreset, linksInitialMonth,
    card, workspace, statements, workspaceLoading, workspaceError,
    statementsState, api,
    ElMessage: { error(message) { calls.errors.push(message) } },
  })
  return {
    ...page, calls, gates, view, card, workspace, statements,
    workspaceLoading, workspaceError, statementsState,
  }
}

function makeWriteHarness() {
  const calls = { posts: [], patches: [], workspaceLoads: [], successes: [], errors: [] }
  const gate = deferred()
  const card = { value: { id: 1, is_owner: true } }
  const workspace = { value: { groups: [{ id: 10, note: '旧说明' }], history: [] } }
  const busy = { value: false }
  const api = {
    post(...args) {
      calls.posts.push(args)
      return gate.promise
    },
    patch(...args) {
      calls.patches.push(args)
      return gate.promise
    },
  }
  const page = new Function('deps', `
    let alive = true
    const { card, workspace, busy, isOwner, api, ElMessage, loadWorkspace } = deps
    ${grabFn('cardStillOpen')}
    ${grabFn('onConfirmReconciliation')}
    ${grabFn('onUpdateGroupNote')}
    return { onConfirmReconciliation, onUpdateGroupNote }
  `)({
    card, workspace, busy, isOwner: {
      get value() { return Boolean(card.value?.is_owner) },
    }, api, loadWorkspace: async (cardId) => {
      calls.workspaceLoads.push(cardId)
    },
    ElMessage: {
      success(message) { calls.successes.push(message) },
      error(message) { calls.errors.push(message) },
    },
  })
  return { ...page, calls, gate, card, workspace, busy }
}

function makeCardsHarness() {
  const requests = []
  const cards = { value: [] }
  const cardsState = { value: 'loading' }
  const errors = []
  const loadCards = new Function('deps', `
    let alive = true
    let cardsLoadSeq = 0
    const { cards, cardsState, api, ElMessage } = deps
    ${grabFn('loadCards')}
    return loadCards
  `)({
    cards,
    cardsState,
    api: {
      get() {
        const request = deferred()
        requests.push(request)
        return request.promise
      },
    },
    ElMessage: { error(message) { errors.push(message) } },
  })
  return { loadCards, requests, cards, cardsState, errors }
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

await test('连续打开两张卡时，先打开那张晚回不抢走当前卡', async () => {
  const page = makeOpenHarness()
  const openingOne = page.openCard(1)
  const openingTwo = page.openCard(2)

  page.gates.get('/cards/1').resolve({ id: 1, name: '第一张' })
  page.gates.get('/cards/2').resolve({ id: 2, name: '第二张' })
  await waitUntil(
    () => page.calls.gets.includes('/cards/2/workspace'),
    '第二张卡没有开始加载工作台',
  )
  page.gates.get('/cards/2/workspace').resolve({ groups: [] })
  page.gates.get('/cards/2/statements').resolve({ statements: [] })
  await Promise.all([openingOne, openingTwo])

  assert.equal(page.card.value.id, 2)
  assert.equal(page.calls.gets.includes('/cards/1/workspace'), false)
})

await test('核对响应晚回时，不把原卡的分组写进已经切换的新卡', async () => {
  const page = makeWriteHarness()
  const running = page.onConfirmReconciliation({
    payload: { bank: [], entries: [] },
    message: '已保存',
  })
  assert.equal(page.busy.value, true)

  page.card.value = { id: 2, is_owner: true }
  page.workspace.value = { groups: [{ id: 20, note: '新卡' }], history: [] }
  page.gate.resolve({
    group: { id: 10, note: '原卡' },
    replaced_group_ids: [],
    archived_groups: [],
  })
  await running

  assert.deepEqual(page.workspace.value.groups, [{ id: 20, note: '新卡' }])
  assert.equal(page.calls.successes.length, 0)
  assert.equal(page.calls.workspaceLoads.length, 0)
  assert.equal(page.busy.value, false)
})

await test('组说明请求在途时，第二次保存不再发出', async () => {
  const page = makeWriteHarness()
  let done = 0
  const first = page.onUpdateGroupNote({ groupId: 10, note: '新说明', onDone: () => done++ })
  const second = page.onUpdateGroupNote({ groupId: 10, note: '再改一次', onDone: () => done++ })
  await second
  assert.equal(page.calls.patches.length, 1)
  assert.equal(page.busy.value, true)

  page.gate.resolve({ group: { id: 10, note: '新说明' } })
  await first
  assert.equal(done, 1)
  assert.equal(page.workspace.value.groups[0].note, '新说明')
  assert.equal(page.busy.value, false)
})

await test('新建共享卡请求在途时，冻结输入表单和全部关闭入口', () => {
  const dialog = SRC.slice(
    SRC.indexOf('<el-dialog v-model="createDialogOpen"'),
    SRC.indexOf('</el-dialog>', SRC.indexOf('<el-dialog v-model="createDialogOpen"')),
  )
  assert.match(dialog, /:close-on-click-modal="!busy"/)
  assert.match(dialog, /:close-on-press-escape="!busy"/)
  assert.match(dialog, /:show-close="!busy"/)
  assert.match(dialog, /<el-form[^>]*:disabled="busy"/)
  assert.match(dialog, /:disabled="busy"[^>]*>取消</)
})

await test('新建后的卡片列表不被更早发起的刷新响应覆盖', async () => {
  const page = makeCardsHarness()
  const older = page.loadCards()
  const newer = page.loadCards()
  page.requests[1].resolve({ cards: [{ id: 2, name: '新卡' }] })
  await newer
  page.requests[0].resolve({ cards: [{ id: 1, name: '旧列表' }] })
  await older

  assert.deepEqual(page.cards.value, [{ id: 2, name: '新卡' }])
  assert.equal(page.cardsState.value, 'ready')
  assert.equal(page.errors.length, 0)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  sharedcard_context_guard: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
