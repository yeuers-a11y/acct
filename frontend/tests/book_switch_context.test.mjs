/**
 * 账套管理的「进入账套」动作上下文。
 *
 * 切换账套与加载期间是两次异步往返；连续点击、外部切账套或离开页面后，
 * 较早那一次返回不能再改当前年度或补一次导航。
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
  const calls = { setBooks: [], years: [], pushes: [] }
  let currentBook = 0
  const store = {
    get bookId() { return currentBook },
    set bookId(value) { currentBook = value },
    setBook(id) {
      calls.setBooks.push(id)
      currentBook = id
      return (handlers.setBook || (async () => {}))(id)
    },
    setYear(year) { calls.years.push(year) },
  }
  const router = {
    push(path) { calls.pushes.push(path) },
  }
  const page = new Function('deps', `
    let viewAlive = true
    let switchSeq = 0
    const { store, router } = deps
    ${grabFn('switchTo')}
    return {
      switchTo,
      unmount() { viewAlive = false },
      setBookId(value) { store.bookId = value },
    }
  `)({ store, router })
  return { ...page, store, calls }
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

console.log('== 进入账套 ==')

await test('连续进入两本账套，先点的请求晚回不覆盖最后年度或重复导航', async () => {
  const first = deferred()
  const second = deferred()
  let call = 0
  const page = makeHarness({
    setBook: () => (call++ === 0 ? first.promise : second.promise),
  })

  const oldRun = page.switchTo(1, 2026)
  const newRun = page.switchTo(2, 2027)
  assert.deepEqual(page.calls.setBooks, [1, 2])

  second.resolve()
  await newRun
  first.resolve()
  await oldRun

  assert.deepEqual(page.calls.years, [2027])
  assert.deepEqual(page.calls.pushes, ['/vouchers'])
})

await test('同一本账连续选两个年度，先点击的请求晚回不能改掉后选年度', async () => {
  const first = deferred()
  const second = deferred()
  let call = 0
  const page = makeHarness({
    setBook: () => (call++ === 0 ? first.promise : second.promise),
  })

  const oldRun = page.switchTo(7, 2026)
  const newRun = page.switchTo(7, 2027)

  second.resolve()
  await newRun
  first.resolve()
  await oldRun

  assert.deepEqual(page.calls.years, [2027])
  assert.deepEqual(page.calls.pushes, ['/vouchers'])
})

await test('等待期间当前账套被外部切走，旧点击不再改年度或导航', async () => {
  const pending = deferred()
  const page = makeHarness({ setBook: () => pending.promise })

  const running = page.switchTo(1, 2026)
  page.setBookId(2)
  pending.resolve()
  await running

  assert.deepEqual(page.calls.years, [])
  assert.deepEqual(page.calls.pushes, [])
})

await test('离开页面后才返回的切换结果不再改年度或导航', async () => {
  const pending = deferred()
  const page = makeHarness({ setBook: () => pending.promise })

  const running = page.switchTo(1, 2026)
  page.unmount()
  pending.resolve()
  await running

  assert.deepEqual(page.calls.years, [])
  assert.deepEqual(page.calls.pushes, [])
})

await test('最后一次切换失败后，较早的点击也不能再改年度或导航', async () => {
  const first = deferred()
  let call = 0
  const page = makeHarness({
    setBook: () => {
      if (call++ === 0) return first.promise
      return Promise.reject(new Error('期间加载失败'))
    },
  })

  const oldRun = page.switchTo(1, 2026)
  const failedRun = page.switchTo(2, 2027)
  await failedRun
  first.resolve()
  await oldRun

  assert.deepEqual(page.calls.years, [])
  assert.deepEqual(page.calls.pushes, [])
})

await test('最后一次切换成功时按所选年度进入凭证页', async () => {
  const page = makeHarness()

  await page.switchTo(7, 2027)

  assert.deepEqual(page.calls.setBooks, [7])
  assert.deepEqual(page.calls.years, [2027])
  assert.deepEqual(page.calls.pushes, ['/vouchers'])
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  book_switch_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
