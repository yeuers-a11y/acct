/**
 * 明细账科目树拉取的代次守卫。
 *
 * 同账套同年度连着两趟拉树（外部变更事件 + watch、或连点刷新）时，
 * 先发后到那一趟既不许把旧树写上屏，也不许写进本地副本——
 * 写进副本的话，下次进页面读到的仍是旧树，筛选栏里新科目搜不到
 * （用户 2026-11-23 报的那条）。切账套/切年度的旧树同样不落。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/ledger/DetailLedger.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(PAGE)
  assert.ok(match, `源码里找不到 function ${name}(`)
  // 参数列表里带默认值对象（opts = {}）时，第一个 '{' 是默认值的，不是函数体。
  const openParen = PAGE.indexOf('(', match.index)
  let pdepth = 0
  let closeParen = -1
  for (let i = openParen; i < PAGE.length; i++) {
    if (PAGE[i] === '(') pdepth++
    else if (PAGE[i] === ')' && --pdepth === 0) { closeParen = i; break }
  }
  assert.ok(closeParen > 0, `${name} 的参数列表没配平`)
  const open = PAGE.indexOf('{', closeParen)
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

function treeOf(code) {
  return [{ id: 1, code, name: code, parent_id: null, children: [] }]
}

function makeHarness(handlers = {}) {
  const calls = { trees: [], writes: [], reads: [] }
  const state = {
    subjects: { value: [] },
    store: { bookId: 7, currentYear: 2026 },
    subjectApi: {
      subjectTree(bookId, params) {
        calls.trees.push([bookId, params.year])
        return (handlers.tree || (async () => treeOf('1001')))(bookId, params)
      },
    },
    ledgerCache: {
      readTree(bookId, year) {
        calls.reads.push([bookId, year])
        return handlers.cachedTree ? handlers.cachedTree(bookId, year) : null
      },
      writeTree(bookId, year, rows) {
        calls.writes.push([bookId, year, rows.map((r) => r.code)])
      },
    },
    pickDefaultSubject() { calls.picks = (calls.picks || 0) + 1 },
    subjectsBookId: 0,
    subjectsYear: 0,
  }
  const loadSubjects = new Function('deps', `
    const { store, subjects, subjectApi, ledgerCache, pickDefaultSubject } = deps
    let subjectsBookId = deps.subjectsBookId
    let subjectsYear = deps.subjectsYear
    let subjectsSeq = 0
    ${grabFn('loadSubjects')}
    return {
      loadSubjects,
      snapshot: () => ({ subjectsBookId, subjectsYear }),
    }
  `)(state)
  return { ...state, calls, ...loadSubjects }
}

let pass = 0
let fail = 0
async function test(name, fn) {
  try {
    await fn()
    console.log(`  OK   ${name}`)
    pass++
  } catch (error) {
    console.log(`  FAIL ${name}: ${error.message}`)
    fail++
  }
}

console.log('== 明细账科目树代次 ==')

await test('同账套同年度两趟拉树，先发后到不覆盖新树、不写缓存', async () => {
  const oldReply = deferred()
  const newReply = deferred()
  let call = 0
  const page = makeHarness({
    tree: () => (call++ === 0 ? oldReply.promise : newReply.promise),
  })
  const oldRun = page.loadSubjects()
  const newRun = page.loadSubjects()
  assert.deepEqual(page.calls.trees, [[7, 2026], [7, 2026]])
  newReply.resolve(treeOf('1002'))
  assert.equal(await newRun, true)
  oldReply.resolve(treeOf('1001'))
  assert.equal(await oldRun, false)
  assert.deepEqual(page.subjects.value.map((r) => r.code), ['1002'])
  assert.deepEqual(page.calls.writes, [[7, 2026, ['1002']]])
  assert.deepEqual(page.snapshot(), { subjectsBookId: 7, subjectsYear: 2026 })
})

await test('拉树期间切账套，旧树不落屏不写缓存', async () => {
  const gate = deferred()
  const page = makeHarness({ tree: () => gate.promise })
  const running = page.loadSubjects()
  page.store.bookId = 8
  gate.resolve(treeOf('1001'))
  assert.equal(await running, false)
  assert.deepEqual(page.subjects.value, [])
  assert.deepEqual(page.calls.writes, [])
  assert.deepEqual(page.snapshot(), { subjectsBookId: 0, subjectsYear: 0 })
})

await test('拉树期间切年度，旧树不落进新年度的键', async () => {
  const gate = deferred()
  const page = makeHarness({ tree: () => gate.promise })
  const running = page.loadSubjects()
  page.store.currentYear = 2027
  gate.resolve(treeOf('1001'))
  assert.equal(await running, false)
  assert.deepEqual(page.subjects.value, [])
  assert.deepEqual(page.calls.writes, [])
})

await test('本地树命中时直接上屏不发请求；keepSelection 时不重置科目', async () => {
  const page = makeHarness({
    cachedTree: () => [{ id: 5, code: '1005', name: '现金', parent_id: null }],
  })
  assert.equal(await page.loadSubjects({ keepSelection: true }), true)
  assert.equal(page.calls.trees.length, 0)
  assert.deepEqual(page.subjects.value.map((r) => r.code), ['1005'])
  assert.deepEqual(page.snapshot(), { subjectsBookId: 7, subjectsYear: 2026 })
  assert.equal(page.calls.picks || 0, 0)

  const fresh = makeHarness({ cachedTree: () => [{ id: 5, code: '1005' }] })
  assert.equal(await fresh.loadSubjects(), true)
  assert.equal(fresh.calls.picks, 1)
})

await test('整趟成功：摊平、写缓存、落账套与年度标记', async () => {
  const page = makeHarness({
    tree: async () => ([{
      id: 1, code: '1001', name: '库存现金',
      children: [{ id: 2, code: '100101', name: '人民币', children: [] }],
    }]),
  })
  assert.equal(await page.loadSubjects(), true)
  assert.deepEqual(page.subjects.value.map((r) => [r.code, r.parent_id]), [
    ['1001', null], ['100101', 1],
  ])
  assert.deepEqual(page.calls.writes, [[7, 2026, ['1001', '100101']]])
  assert.deepEqual(page.snapshot(), { subjectsBookId: 7, subjectsYear: 2026 })
})

console.log('')
console.log('== 接入点源码契约 ==')

await test('loadSubjects 带代次且过期那一趟什么都不碰', () => {
  assert.match(PAGE, /let subjectsSeq = 0/)
  const body = grabFn('loadSubjects')
  assert.match(body, /const seq = \+\+subjectsSeq/)
  assert.match(body, /seq !== subjectsSeq \|\| store\.bookId !== bookId \|\| store\.currentYear !== year/)
  // 过期判断必须在写 subjects / writeTree 之前
  const guard = body.indexOf('seq !== subjectsSeq')
  const write = body.indexOf('ledgerCache.writeTree')
  assert.ok(guard > 0 && write > guard, '代次判断不在写缓存之前')
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
