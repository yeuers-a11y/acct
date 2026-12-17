/**
 * 账套管理打开初始化向导的上下文。
 *
 * 连续点两本账套时，较早的 loadInit 晚回不能让已经被替换或关闭的向导
 * 重新弹出；离开页面后的请求返回也不能再改当前弹窗状态。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/book/BookManager.vue', import.meta.url), 'utf8')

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
  const calls = { init: [] }
  const initVisible = { value: false }
  const initBookId = { value: 0 }
  const years = { 7: 2026, 8: 2027 }
  const store = {
    yearOfBook(bookId) {
      return years[bookId] || 0
    },
    loadInit(bookId, year) {
      calls.init.push([bookId, year])
      return (handlers.load || (async () => ({})))(bookId, year)
    },
  }
  const functions = new Function('deps', `
    let initOpenSeq = 0
    let viewAlive = true
    const { initVisible, initBookId, store } = deps
    ${grabFn('openInit')}
    return {
      openInit,
      unmount() {
        viewAlive = false
        initOpenSeq += 1
      },
    }
  `)({ initVisible, initBookId, store })
  return { ...functions, calls, initVisible, initBookId, store, years }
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

console.log('== 打开初始化向导 ==')

await test('正常拉完状态后按点击的那本账打开向导', async () => {
  const page = makeHarness()
  await page.openInit({ id: 7 })

  assert.deepEqual(page.calls.init, [[7, 2026]])
  assert.equal(page.initBookId.value, 7)
  assert.equal(page.initVisible.value, true)
})

await test('连续点两本账套后，先发的请求晚回不会重新打开已关闭的向导', async () => {
  const first = deferred()
  const second = deferred()
  let call = 0
  const page = makeHarness({
    load: () => (call++ === 0 ? first.promise : second.promise),
  })
  const openingFirst = page.openInit({ id: 7 })
  const openingSecond = page.openInit({ id: 8 })

  second.resolve({})
  await openingSecond
  assert.equal(page.initBookId.value, 8)
  assert.equal(page.initVisible.value, true)

  page.initVisible.value = false
  first.resolve({})
  await openingFirst
  assert.equal(page.initBookId.value, 8)
  assert.equal(page.initVisible.value, false)
})

await test('请求在途离开页面，返回后不再打开向导', async () => {
  const reply = deferred()
  const page = makeHarness({ load: () => reply.promise })
  const running = page.openInit({ id: 7 })

  page.unmount()
  reply.resolve({})
  await running

  assert.equal(page.initVisible.value, false)
})

await test('入口时的账套和年度固定用于状态请求，不随后面列表变化改目标', async () => {
  const reply = deferred()
  const page = makeHarness({ load: () => reply.promise })
  const running = page.openInit({ id: 7 })

  page.years[7] = 2030
  reply.resolve({})
  await running

  assert.deepEqual(page.calls.init, [[7, 2026]])
  assert.equal(page.initBookId.value, 7)
})

await test('页面卸载时同时让请求序号失效', () => {
  assert.match(
    PAGE,
    /onBeforeUnmount\(\(\) => \{\n  viewAlive = false\n  initOpenSeq \+= 1/
  )
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  book_manager_init_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
