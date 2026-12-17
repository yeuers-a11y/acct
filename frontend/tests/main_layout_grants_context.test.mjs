/**
 * 侧栏功能授权刷新的上下文。
 *
 * 窗口聚焦、授权变更事件与切回页面可能连续触发授权查询；先发后到的
 * 旧响应不得把刚撤销的菜单重新放出来，同一次查询的两项结果仍各自回填。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/layouts/MainLayout.vue', import.meta.url), 'utf8')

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
  const promise = new Promise((done, fail) => {
    resolve = done
    reject = fail
  })
  return { promise, resolve, reject }
}

async function flush() {
  for (let index = 0; index < 4; index++) {
    await Promise.resolve()
  }
}

function makeHarness() {
  const calls = { shared: [], periodic: [] }
  const grants = { value: { sharedcard: false, periodic: false } }
  const factory = new Function(
    'grants', 'sharedcardAccess', 'periodicAccess', `
      let grantsLoadSeq = 0
      ${grabFn('loadGrants', SRC)}
      return {
        loadGrants,
        invalidate() { grantsLoadSeq += 1 },
      }
    `,
  )
  const page = factory(
    grants,
    () => {
      const gate = deferred()
      calls.shared.push(gate)
      return gate.promise
    },
    () => {
      const gate = deferred()
      calls.periodic.push(gate)
      return gate.promise
    },
  )
  return { ...page, grants, calls }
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

await test('旧授权响应晚回，不能恢复已经撤销的菜单', async () => {
  const page = makeHarness()
  page.loadGrants()
  page.loadGrants()

  page.calls.shared[1].resolve({ granted: false })
  page.calls.periodic[1].resolve({ granted: false })
  await flush()
  assert.deepEqual(page.grants.value, { sharedcard: false, periodic: false })

  page.calls.shared[0].resolve({ granted: true })
  page.calls.periodic[0].resolve({ granted: true })
  await flush()
  assert.deepEqual(page.grants.value, { sharedcard: false, periodic: false })
})

await test('同一次授权查询的两项先后返回，仍可分别回填', async () => {
  const page = makeHarness()
  page.loadGrants()

  page.calls.shared[0].resolve({ granted: true })
  await flush()
  assert.deepEqual(page.grants.value, { sharedcard: true, periodic: false })

  page.calls.periodic[0].resolve({ granted: true })
  await flush()
  assert.deepEqual(page.grants.value, { sharedcard: true, periodic: true })
})

await test('布局卸载会作废在途授权响应并移除变更监听', async () => {
  const page = makeHarness()
  page.loadGrants()
  page.invalidate()
  page.calls.shared[0].resolve({ granted: true })
  page.calls.periodic[0].resolve({ granted: true })
  await flush()
  assert.deepEqual(page.grants.value, { sharedcard: false, periodic: false })

  assert.match(SRC, /onUnmounted\(\(\) => \{[\s\S]*?grantsLoadSeq \+= 1/)
  assert.match(
    SRC,
    /window\.removeEventListener\(GRANTS_CHANGED_EVENT, loadGrants\)/,
  )
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  main_layout_grants_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
