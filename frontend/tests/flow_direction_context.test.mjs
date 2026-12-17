/**
 * 流水行人工指定方向的并发上下文。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/bank/FlowReconciliation.vue', import.meta.url), 'utf8')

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
  const calls = { writes: [], rowLoads: 0, errors: [] }
  const store = { bookId: 7, canWrite: true }
  const activeStatementId = { value: 21 }
  const rowDecisionBusy = { value: new Set() }
  const savingPlan = { value: false }
  const planDialog = { row: null }
  const reclassifying = { value: false }
  const reclassifyDialog = { row: null }
  const api = {
    setRowDirection(...args) {
      calls.writes.push(args)
      return (handlers.write || (async () => ({})))(...args)
    },
  }
  const page = new Function('deps', `
    const {
      ref, store, activeStatementId, statementStructureBusy,
      rowDecisionBusy, savingPlan, planDialog, reclassifying, reclassifyDialog,
      api, ElMessage, loadRows,
    } = deps
    let alive = true
    const directionBusy = ref(new Set())
    ${grabFn('currentBankContext')}
    ${grabFn('sameBankContext')}
    ${grabFn('rowWriteBusy')}
    ${grabFn('doSetDirection')}
    return {
      doSetDirection, directionBusy, statementStructureBusy, rowDecisionBusy,
      savingPlan, planDialog, reclassifying, reclassifyDialog,
      unmount() { alive = false },
    }
  `)({
    ref: (value) => ({ value }),
    store,
    activeStatementId,
    statementStructureBusy: { value: false },
    rowDecisionBusy,
    savingPlan,
    planDialog,
    reclassifying,
    reclassifyDialog,
    api,
    ElMessage: { error(message) { calls.errors.push(message) } },
    loadRows: async () => { calls.rowLoads++ },
  })
  return { ...page, calls, store, activeStatementId }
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

await test('同一行方向请求在途时第二次选择不再发请求', async () => {
  const gate = deferred()
  const page = makeHarness({ write: () => gate.promise })
  const row = { id: 33 }
  const first = page.doSetDirection(row, 'IN')
  assert.equal(page.directionBusy.value.has(33), true)

  assert.equal(await page.doSetDirection(row, 'OUT'), false)
  assert.equal(page.calls.writes.length, 1)

  gate.resolve({})
  assert.equal(await first, true)
  assert.equal(page.directionBusy.value.has(33), false)
})

await test('不同行可以同时指定方向，互不挡住', async () => {
  const firstGate = deferred()
  const secondGate = deferred()
  let count = 0
  const page = makeHarness({
    write: () => (count++ === 0 ? firstGate.promise : secondGate.promise),
  })
  const first = page.doSetDirection({ id: 33 }, 'IN')
  const second = page.doSetDirection({ id: 34 }, 'OUT')
  assert.deepEqual([...page.directionBusy.value].sort(), [33, 34])
  assert.equal(page.calls.writes.length, 2)

  firstGate.resolve({})
  secondGate.resolve({})
  await Promise.all([first, second])
  assert.equal(page.directionBusy.value.size, 0)
})

await test('方向保存期间切走对账单，不再刷新新对账单', async () => {
  const gate = deferred()
  const page = makeHarness({ write: () => gate.promise })
  const running = page.doSetDirection({ id: 33 }, 'IN')
  page.activeStatementId.value = 22
  gate.resolve({})

  assert.equal(await running, false)
  assert.equal(page.calls.rowLoads, 0)
  assert.equal(page.directionBusy.value.size, 0)
})

await test('方向请求在途离页，不刷新旧页也不提示', async () => {
  const gate = deferred()
  const page = makeHarness({ write: () => gate.promise })
  const running = page.doSetDirection({ id: 33 }, 'IN')

  page.unmount()
  gate.resolve({})

  assert.equal(await running, false)
  assert.equal(page.calls.rowLoads, 0)
  assert.equal(page.calls.errors.length, 0)
  assert.equal(page.directionBusy.value.size, 0)
})

await test('指定方向失败后释放该行，并可在原上下文重试', async () => {
  let count = 0
  const page = makeHarness({
    write: async () => {
      if (count++ === 0) throw new Error('失败')
      return {}
    },
  })
  assert.equal(await page.doSetDirection({ id: 33 }, 'IN'), false)
  assert.equal(page.directionBusy.value.size, 0)
  assert.equal(page.calls.errors.length, 1)

  assert.equal(await page.doSetDirection({ id: 33 }, 'OUT'), true)
  assert.deepEqual(page.calls.writes.map((args) => args[2]), ['IN', 'OUT'])
})

await test('生成、解析或删除对账单在途时不指定方向', async () => {
  const page = makeHarness()
  page.statementStructureBusy.value = true

  assert.equal(await page.doSetDirection({ id: 33 }, 'IN'), false)
  assert.equal(page.calls.writes.length, 0)
  assert.equal(page.directionBusy.value.size, 0)
})

await test('同一行人工判断在途时不指定方向，别的行仍可并发', async () => {
  const page = makeHarness()
  page.rowDecisionBusy.value = new Set([33])

  assert.equal(await page.doSetDirection({ id: 33 }, 'IN'), false)
  assert.equal(page.calls.writes.length, 0)

  const allowed = page.doSetDirection({ id: 34 }, 'OUT')
  assert.equal(page.calls.writes.length, 1)
  await allowed
})

await test('方向下拉在对应行保存期间禁用并显示加载态', () => {
  const at = PAGE.indexOf('@change="(v) => doSetDirection')
  assert.ok(at > 0, '找不到方向下拉')
  const start = PAGE.lastIndexOf('<el-select', at)
  const select = PAGE.slice(start, PAGE.indexOf('</el-select>', at))
  assert.match(select, /:loading="directionBusy\.has\(row\.id\)"/)
  assert.match(
    select,
    /:disabled="!store\.canWrite \|\| statementStructureBusy \|\| rowWriteBusy\(row\.id\)"/,
  )
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  flow_direction_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
